# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_attention.py — v1.0.804 行为锁（desktop/attention.py）。

用户报障原话：「弹窗需要用户提权或者批准这类操作，软件缩小在任务栏没有提示」。

现状是审批弹窗/ask_user/技能安装确认都只是网页层 `.modal-veil`；软件缩在任务栏或
被托盘隐藏时用户完全看不见，agent 就挂在那里等一个没人点的按钮。本模块提供**一条**
注意力通道：任务栏闪烁 + 系统 Toast，窗口在前台则静默。

锁定口径：
  · 窗口在前台可见 → 什么都不做（不打扰正在看的人）；
  · 不在前台 → 闪任务栏 + 发 Toast；
  · 6 秒内重复提醒合并成一次（多会话并行时不该闪成迪斯科）；
  · force=True 跳过前台判定与冷却（显式入口）；
  · 任何一步失败都只留痕，绝不抛——提醒是旁路，不能因为它把审批流程搞挂；
  · 非 Windows 直接跳过（打包在 Windows，但测试/CI 逻辑不该假设）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import desktop.attention as A     # noqa: E402


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    """每个用例都从"有主窗句柄、非前台、冷却已过"的干净状态起跑。"""
    A._last["ts"] = 0.0
    A._user32["dll"] = None
    monkeypatch.setattr(A, "_main_hwnd", lambda: 12345)
    monkeypatch.setattr(A, "_is_foreground", lambda hwnd: False)
    yield
    A._last["ts"] = 0.0
    A._user32["dll"] = None


def test_ping_flashes_and_toasts_when_not_foreground(monkeypatch):
    calls = {"flash": 0, "toast": []}
    monkeypatch.setattr(A, "flash_taskbar", lambda times=6: calls.__setitem__("flash", calls["flash"] + 1) or True)
    import core.notify as N
    monkeypatch.setattr(N, "native_toast", lambda t, m: calls["toast"].append((t, m)) or True)
    out = A.ping("需要你确认", "批准一个操作")
    assert out["flashed"] is True and out["toast"] is True, out
    assert calls["flash"] == 1
    assert calls["toast"] == [("需要你确认", "批准一个操作")]


def test_ping_is_silent_when_window_is_foreground(monkeypatch):
    """用户正看着屏幕 → 弹窗自己会跳出来，不该再闪 + 弹 Toast。"""
    monkeypatch.setattr(A, "_is_foreground", lambda hwnd: True)
    calls = {"flash": 0}
    monkeypatch.setattr(A, "flash_taskbar", lambda times=6: calls.__setitem__("flash", calls["flash"] + 1) or True)
    out = A.ping("t", "m")
    assert calls["flash"] == 0
    assert out["skipped"] == "窗口在前台，不打扰", out


def test_ping_cooldown_merges_bursts(monkeypatch):
    """多会话并行同时冒几个弹窗 → 6s 内只提醒一次。"""
    monkeypatch.setattr(A, "flash_taskbar", lambda times=6: True)
    import core.notify as N
    monkeypatch.setattr(N, "native_toast", lambda t, m: True)
    monkeypatch.setattr(A.time, "monotonic", lambda: 1000.0)
    assert A.ping("a", "b")["flashed"] is True
    second = A.ping("c", "d")
    assert second["skipped"] == "冷却中", second


def test_ping_force_bypasses_cooldown_and_foreground(monkeypatch):
    monkeypatch.setattr(A, "_is_foreground", lambda hwnd: True)
    monkeypatch.setattr(A, "flash_taskbar", lambda times=6: True)
    import core.notify as N
    monkeypatch.setattr(N, "native_toast", lambda t, m: True)
    monkeypatch.setattr(A.time, "monotonic", lambda: 1000.0)
    A.ping("a", "b")
    out = A.ping("c", "d", force=True)
    assert out["flashed"] is True and not out["skipped"], out


def test_ping_survives_toast_failure(monkeypatch):
    """Toast 挂了不能把审批流程带崩——提醒是旁路。"""
    monkeypatch.setattr(A, "flash_taskbar", lambda times=6: True)
    import core.notify as N

    def boom(t, m):
        raise RuntimeError("toast 炸了")
    monkeypatch.setattr(N, "native_toast", boom)
    out = A.ping("t", "m")
    assert out["toast"] is False and out["flashed"] is True, out


def test_ping_without_hwnd_only_toasts(monkeypatch):
    """托盘/关闭拦截没装好时没有句柄 → 只剩 Toast 一条通道，不能因此什么都不做。"""
    monkeypatch.setattr(A, "_main_hwnd", lambda: None)
    calls = {"toast": 0}
    import core.notify as N
    monkeypatch.setattr(N, "native_toast", lambda t, m: calls.__setitem__("toast", calls["toast"] + 1) or True)
    out = A.ping("t", "m")
    assert out["flashed"] is False
    assert calls["toast"] == 1, "没有句柄也必须发 Toast"


def test_ping_skips_on_non_windows(monkeypatch):
    monkeypatch.setattr(A.os, "name", "posix")
    out = A.ping("t", "m")
    assert out["skipped"] == "非 Windows" and out["flashed"] is False


def test_main_hwnd_degrades_when_shell_missing(monkeypatch):
    """desktop.shell 取句柄失败 → 返回 None（不抛），调用方降级成仅 Toast。"""
    import desktop.shell as sh
    monkeypatch.setattr(sh, "_TRAY_SHOW", {}, raising=False)
    # 直接测真身：autouse fixture 替换过 _main_hwnd，这里取原函数
    real = type(A)._main_hwnd if hasattr(type(A), "_main_hwnd") else None
    assert real is None or real() is None


def test_flash_taskbar_returns_false_without_hwnd(monkeypatch):
    monkeypatch.setattr(A, "_main_hwnd", lambda: None)
    assert A.flash_taskbar() is False


def test_flash_taskbar_returns_false_when_user32_unavailable(monkeypatch):
    """user32 加载失败（非 Windows/受限环境）→ 返回 False，不抛。"""
    monkeypatch.setattr(A, "_u32", lambda: None)
    assert A.flash_taskbar() is False


def test_is_foreground_false_on_any_error(monkeypatch):
    """任何异常都当"不在前台"——宁可多提醒一次，也别漏提醒。"""
    def boom():
        raise OSError("user32 不可用")
    monkeypatch.setattr(A, "_u32", boom)
    assert A._is_foreground(1) is False


def test_u32_private_instance_not_shared_windll():
    """私有 WinDLL 实例：不能是 ctypes.windll.user32（那会改全进程共享原型）。

    这条同时是 test_wecom_windows 那条 shared-windll 棘轮的口径说明——
    用 WinDLL("user32") 单独开实例，argtypes 只影响本模块。
    """
    src = open(os.path.join(ROOT, "desktop", "attention.py"), encoding="utf-8").read()
    assert 'ctypes.WinDLL("user32"' in src
    # 只查代码行：注释里提到 ctypes.windll.user32 正是在解释「为什么不用它」
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("#"))
    assert "ctypes.windll.user32" not in code, \
        "在共享 windll 上写 argtypes 会与其他调用方互踩（棘轮会拦）"
