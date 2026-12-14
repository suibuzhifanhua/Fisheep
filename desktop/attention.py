# -*- coding: utf-8 -*-
"""desktop/attention.py — 「需要你处理」的注意力提醒（v1.0.804）

用户报障（原话）：
    「弹窗需要用户提权或者批准这类操作，软件缩小在任务栏没有提示」

现状：审批弹窗 / ask_user 抉择卡 / 技能安装确认 / 技能源导入确认都只是**网页层**
的 `.modal-veil`。软件被最小化到任务栏（或被托盘隐藏）时，这些弹窗虽然已经挂在
DOM 上，但用户完全看不见，agent 会一直挂在那里等一个没人点的按钮。

本模块提供**一条**注意力通道（不要再在别处另写一份）：
  1. `flash_taskbar()`——任务栏按钮闪烁（FlashWindowEx）。最小化到任务栏时
     Windows 会用橙色闪烁提示；已在前台时它什么都不做（不打扰）。
  2. `ping()`——按「窗口是否在前台可见」决定动作：
       · 可见且前台 → 什么都不做（用户就在看着，弹窗自己会跳出来）
       · 否则 → 任务栏闪烁 + 系统 Toast（点 Toast 不会自动跳转，但足够让人回来）
     全部失败都不抛：提醒是旁路，绝不能因为它把审批流程搞挂。

为什么用 FlashWindowEx 而不是「强行 SetForegroundWindow」：后者会抢焦点，用户
正在别处打字时被硬拽走，且 Windows 前台锁（SetForegroundWindow 限制）下十有八九
只会让任务栏闪一下——那不如直接闪，行为可预期。
"""
import os
import threading
import time

from core.logging import log_event

# ══════ 为什么自己开一份 user32 实例，而不是 ctypes.windll.user32 ══════
# ctypes.windll.user32 是**全进程共享**的模块级对象：在它上面写 `X.argtypes/restype`
# 等于改所有调用方看到的原型，两个线程各写一次就互踩（test_wecom_windows 的
# shared-windll 棘轮就是拦这个）。ctypes.WinDLL("user32") 是**独立实例**，原型只影响
# 本模块，互不干扰——这也是本项目其它新代码的写法。
_user32 = {"dll": None}
_u_lock = threading.Lock()


def _u32():
    """懒加载私有 user32 实例并一次性声明用到的原型（失败返回 None，调用方降级）。"""
    with _u_lock:
        if _user32["dll"] is not None:
            return _user32["dll"]
        try:
            import ctypes
            from ctypes import wintypes
            dll = ctypes.WinDLL("user32", use_last_error=True)
            dll.IsWindowVisible.argtypes = [wintypes.HWND]
            dll.IsWindowVisible.restype = wintypes.BOOL
            dll.GetForegroundWindow.argtypes = []
            dll.GetForegroundWindow.restype = wintypes.HWND
            dll.FlashWindowEx.argtypes = [ctypes.c_void_p]
            dll.FlashWindowEx.restype = wintypes.BOOL
            _user32["dll"] = dll
        except Exception as e:  # noqa: BLE001
            log_event(f"[attention] 加载 user32 失败（提醒降级为仅 Toast）：{e}")
            return None
        return _user32["dll"]

# 同一类提醒的最小间隔：多会话并行时可能同时冒出几个弹窗，不该闪成迪斯科。
_MIN_INTERVAL = 6.0
_last = {"ts": 0.0}
_lock = threading.Lock()


def _main_hwnd():
    """取主窗口句柄（托盘/关闭拦截装好后由 desktop.shell 回填）。
    没装上（极小概率：安装失败）时返回 None——此时只剩 Toast 一条通道。"""
    try:
        from desktop import shell
        return shell._TRAY_SHOW.get("hwnd") or None   # noqa: SLF001（同包内唯一持有者）
    except Exception as e:  # noqa: BLE001
        log_event(f"[attention] 取主窗句柄失败（只发 Toast）：{e}")
        return None


def _is_foreground(hwnd):
    """主窗口当前是否「可见且前台」——前台就不打扰。"""
    try:
        from ctypes import wintypes
        u = _u32()
        if u is None:
            return False
        if not u.IsWindowVisible(wintypes.HWND(hwnd)):
            return False
        return u.GetForegroundWindow() == wintypes.HWND(hwnd)
    except Exception:  # noqa: BLE001
        return False


def flash_taskbar(times=6):
    """任务栏按钮闪烁（不抢焦点）。返回是否真的发出。"""
    hwnd = _main_hwnd()
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND),
                        ("dwFlags", wintypes.DWORD), ("uCount", wintypes.UINT),
                        ("dwTimeout", wintypes.DWORD)]

        # FLASHW_ALL(0x3) = 标题栏 + 任务栏按钮；FLASHW_TIMERNOFG(0xC) = 直到回到前台
        # 组合后：没回前台就一直闪，回前台自动停——正好是「有事等你」的语义。
        FLASHW_ALL, FLASHW_TIMERNOFG = 0x3, 0xC
        fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), wintypes.HWND(hwnd),
                        FLASHW_ALL | FLASHW_TIMERNOFG, int(times), 0)
        u = _u32()
        if u is None:
            return False
        return bool(u.FlashWindowEx(ctypes.byref(fi)))
    except Exception as e:  # noqa: BLE001
        log_event(f"[attention] 任务栏闪烁失败（忽略）：{e}")
        return False


def ping(title, msg, force=False):
    """「需要你处理」提醒的总入口。返回做了什么（便于日志/测试）。

    参数：
      title/msg —— Toast 文案（title 建议「需要你确认」，msg 写一句具体是什么）
      force     —— True 时即使主窗口在前台也发（目前没有调用方需要，留作显式入口）

    行为：窗口在前台可见 → 不动（弹窗自己会跳出来）；否则 → 闪任务栏 + Toast。
    6 秒内的重复提醒合并成一次（多会话并行时会同时冒出几个弹窗）。
    """
    out = {"flashed": False, "toast": False, "skipped": ""}
    if os.name != "nt":
        out["skipped"] = "非 Windows"
        return out
    now = time.monotonic()
    with _lock:
        if not force and now and (now - _last["ts"]) < _MIN_INTERVAL:
            out["skipped"] = "冷却中"
            return out
        _last["ts"] = now
    hwnd = _main_hwnd()
    if hwnd and not force and _is_foreground(hwnd):
        out["skipped"] = "窗口在前台，不打扰"
        return out
    out["flashed"] = flash_taskbar()
    try:
        from core.notify import native_toast
        out["toast"] = bool(native_toast(title or "需要你确认", msg or ""))
    except Exception as e:  # noqa: BLE001
        log_event(f"[attention] Toast 发送失败（忽略）：{e}")
    log_event(f"[attention] 已提醒用户：{title}｜{msg}（闪烁={out['flashed']} Toast={out['toast']}）")
    return out
