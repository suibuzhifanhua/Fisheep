# -*- coding: utf-8 -*-
"""desktop/webview_restore.py — 主窗口从托盘恢复后「一片白」的修复（v1.0.823）

用户报（2026-12-08 19:46）：「在回复浮窗里点一下『回到主界面』就闪退」。

取证结论（实机探针，非推测）：
  · **进程没有崩**。Fisheep 进程从 19:45:17 一直活到探针结束（114 线程、
    Responding=True），Windows 事件日志在 19:46 **没有任何 Application Error /
    WER 记录**。所以「闪退」= 主窗口回来了，但**客户区整块是纯白**，
    看起来像程序闪了一下就没了（浮窗自己收起 + 主窗一片白 = 用户眼里的一次
    「闪退」）。
  · 白屏的真因：Chromium 在窗口长期不可见时，把 WebView2 的**渲染子窗**
    （Chrome_RenderWidgetHostHWND）挪到了**屏幕外**（实测坐标 (32484,32530)）。
    父窗（WinForms 主表单）恢复了可见，但那个渲染子窗还留在屏外 → 父窗客户区
    里什么也没画 → 纯白。
  · 佐证：此时**前端 JS 是活的**——/api/jsbeacon 落盘时间戳落后 0 秒，
    说明 DOM 在跑，只是没画出来。
  · 确定性复现（不靠"等 Chromium 心情"，手动把渲染子窗 MoveWindow 到屏外
    即可 100% 造出白屏），并逐一实测候选修复：
        · 同样尺寸 SetWindowPos + SWP_FRAMECHANGED  → ❌ 仍然白屏
        · 给父窗发 WM_SIZE                        → ❌ 仍然白屏
        · **把停到屏外的渲染子窗挪回父窗客户区**   → ✅ 立即渲染
        · 改 1px 再改回（size nudge）              → ✅ 普通态有效 / ❌ 最大化态无效
    最大化时 nudge 被系统吞掉（最大化窗的尺寸请求被忽略），必须走
    「还原 → nudge → 再最大化」，但那会闪一下。

所以修复口径是：**恢复主窗后，检查 WebView2 渲染子窗是否还在父窗客户区内；
若被停到屏外，就把它挪回去**。这一步与窗口是否最大化无关，两种状态都验证过。

为什么单独一个模块而不是塞进 close_guard：
  close_guard 已经 1500+ 行，且卡着巨型函数棘轮（GIANT_FUNC_BASELINE=28，
  只许降不许升）。本模块是**独立职责**（WebView2 子窗体检 + 修复），
  拆出去既能守住棘轮，也让 close_guard 只管「把窗口叫回来」。

线程模型：
  本模块的函数从**任意线程**调用都安全——只读窗口几何 + MoveWindow，
  不碰 pywebview 对象、不调 evaluate_js（AGENTS.md 6.14 的硬约束）。
"""
import ctypes
from ctypes import wintypes

from core.logging import log_event

# ── Win32 常量 ──
_GWL_STYLE = -16
_WS_MAXIMIZE = 0x01000000
_GWL_WNDPROC = -4

# WebView2（Chromium）的子窗口类名。渲染子窗是真正画内容的那一个。
_RENDER_CLASS = "Chrome_RenderWidgetHostHWND"
_WIDGET_CLASS = "Chrome_WidgetWin_0"

# 判定「子窗在父窗客户区内」时的容差（像素）：Chromium 可能差几像素。
_TOLERANCE = 60

# 挪动渲染子窗时用到的标志
_MOVECHILD = 0x0010          # MoveWindow 的 bRepaint
_REDRAW = 0x0001             # RedrawWindow 的 RDW_INVALIDATE
_UPDATENOW = 0x0100          # RDW_UPDATENOW
_ALLCHILDREN = 0x0080        # RDW_ALLCHILDREN
_ERASE = 0x0004              # RDW_ERASE


def _u32():
    """私有 user32 实例（不碰共享 ctypes.windll，避免与 close_guard 的原型互相覆盖）。"""
    return ctypes.WinDLL("user32", use_last_error=True)


def _declare(u):
    """声明本模块用到的 user32 原型。"""
    u.EnumChildWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    u.EnumChildWindows.restype = wintypes.BOOL
    u.GetClassNameW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
    u.GetClassNameW.restype = ctypes.c_int
    u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u.GetWindowRect.restype = wintypes.BOOL
    u.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u.GetClientRect.restype = wintypes.BOOL
    u.MoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.BOOL]
    u.MoveWindow.restype = wintypes.BOOL
    u.RedrawWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.c_uint]
    u.RedrawWindow.restype = wintypes.BOOL
    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t


def _rect(u, hwnd):
    """取窗口矩形，返回 (l, t, r, b)；取不到返回 None。"""
    r = wintypes.RECT()
    if not u.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right, r.bottom)


def _child_windows(u, parent):
    """枚举父窗的全部子窗：[(hwnd, class_name, rect), ...]。"""
    out = []
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(h, _lp):
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(ctypes.c_void_p(h), cls, 256)
        out.append((int(h), cls.value, _rect(u, int(h))))
        return True

    try:
        u.EnumChildWindows(ctypes.c_void_p(parent), ENUMPROC(_cb), 0)
    except Exception as e:  # noqa: BLE001
        log_event(f"[webview-restore] 枚举子窗失败（跳过修复）：{e}")
        return []
    return out


def find_parked_render(u, parent):
    """找出「被挪到父窗客户区之外」的 WebView2 渲染子窗。

    返回 (hwnd, rect) 或 None。

    判据：类名是 Chrome_RenderWidgetHostHWND，且它的矩形**不在**父窗客户区
    的容差范围内（即 Chromium 把它停到了屏外）。
    找不到任何渲染子窗（比如窗口根本不是 WebView2 宿主）也返回 None——
    调用方据此判断「不需要修」。
    """
    parent_rect = _rect(u, parent)
    if not parent_rect:
        return None
    pl, pt, pr, pb = parent_rect
    for hwnd, cls, rect in _child_windows(u, parent):
        if cls != _RENDER_CLASS or not rect:
            continue
        l, t, r, b = rect
        inside = (pl - _TOLERANCE <= l and pt - _TOLERANCE <= t
                  and r <= pr + _TOLERANCE and b <= pb + _TOLERANCE)
        if not inside:
            return hwnd, rect
    return None


def _nudge_parent(u, parent):
    """对父窗做 size nudge（宽 +1 再改回），让 Chromium 自己重排渲染子窗。

    v1.0.828（用户实测"点开主界面闪退+主界面一片空白"）：真机探针实锤——
    SW_RESTORE 后主窗回到 (26,26,1206,786)，渲染子窗却在 (32068,32114,...)
    屏外 3 万像素；旧修法 MoveWindow 直挪子窗会被 Chromium 挪回去（日志
    13:05:42-13:06:07 拉锯 8 次，挪回→又被停到屏外→再挪回），白屏不解决。

    nudge 的原理：改父窗尺寸触发 WM_SIZE → Chromium 宿主（Chrome_WidgetWin_1）
    收到后按新客户区**自己**重排渲染子窗——它挪的是自己的窗，不会再打架。
    真机实测：nudge 后渲染子窗从 (64136,...) 回到客户区内 (34,57,1198,778)。

    v1.0.823 曾记录"nudge 最大化态无效"——那是「改 1px」被最大化窗吞掉；
    现在的调用序是 SW_RESTORE **之后**（窗口已是普通态），nudge 有效。
    最大化态的兜底：nudge 后复查，仍在屏外就走 MoveWindow 直挪（旧修法）。
    """
    r = wintypes.RECT()
    if not u.GetWindowRect(ctypes.c_void_p(parent), ctypes.byref(r)):
        return False
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return False
    try:
        u.MoveWindow(ctypes.c_void_p(parent), r.left, r.top, w + 1, h, True)
        u.MoveWindow(ctypes.c_void_p(parent), r.left, r.top, w, h, True)
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[webview-restore] 父窗 nudge 失败（走直挪降级）：{e}")
        return False


def restore_parked_webview(parent, allow_nudge=True):
    """把被停到屏外的 WebView2 渲染子窗挪回父窗客户区。

    返回 True=确实修过（原来白屏，现已修复）；False=无需修/修不了。

    v1.0.828 修复序（真机实测，见 _nudge_parent 注释）：
      ① **nudge 父窗优先**——让 Chromium 自己重排，不打架；
      ② 复查：渲染子窗回客户区 → 收工；
      ③ 仍在屏外（nudge 被吞/极端态）→ MoveWindow 直挪子窗（v1.0.823 旧法，
         最大化态实测有效的口径保留）+ RedrawWindow。

    为什么不再只用直挪：直挪与 Chromium 内部布局管理**互相拉锯**（真机日志
    8 连发"挪回窗口"就是它），白屏根本没修好。
    """
    if not parent:
        return False
    try:
        u = _u32()
        _declare(u)
    except Exception as e:  # noqa: BLE001
        log_event(f"[webview-restore] 加载 user32 失败（跳过修复）：{e}")
        return False
    try:
        parked = find_parked_render(u, parent)
        if not parked:
            return False
        hwnd, _rect = parked
        # ① nudge 父窗 → Chromium 自己重排
        if allow_nudge and _nudge_parent(u, parent):
            reparked = find_parked_render(u, parent)
            if not reparked:
                log_event("[webview-restore] 父窗 nudge 已让 Chromium 重排渲染子窗"
                          "（0x%x 回到客户区）" % hwnd)
                return True
        # ③ 降级：直挪子窗（nudge 没救回来）
        cr = wintypes.RECT()
        if not u.GetClientRect(ctypes.c_void_p(parent), ctypes.byref(cr)):
            return False
        ok = bool(u.MoveWindow(ctypes.c_void_p(hwnd), 0, 0,
                               max(1, cr.right), max(1, cr.bottom), _MOVECHILD))
        if not ok:
            log_event("[webview-restore] 渲染子窗挪回失败（主窗可能仍是白屏）")
            return False
        try:
            u.RedrawWindow(ctypes.c_void_p(parent), None, None,
                           _REDRAW | _UPDATENOW | _ALLCHILDREN | _ERASE)
        except Exception as e:  # noqa: BLE001
            log_event(f"[webview-restore] 重绘失败（子窗已挪回）：{e}")
        log_event("[webview-restore] 已把停到屏外的 WebView2 渲染子窗挪回窗口"
                  "（0x%x → 客户区 %dx%d）" % (hwnd, cr.right, cr.bottom))
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[webview-restore] 修复白屏失败（忽略）：{e}")
        return False


def is_maximized(parent):
    """窗口是否处于最大化态（纯读，判定用）。"""
    try:
        u = _u32()
        _declare(u)
        return bool(u.GetWindowLongPtrW(ctypes.c_void_p(parent), _GWL_STYLE)
                    & _WS_MAXIMIZE)
    except Exception:  # noqa: BLE001
        return False


def schedule_recheck(parent, delays=(0.4, 1.2, 3.0, 6.0)):
    """在若干个延迟点复查并修复白屏（守护线程，父窗关闭即结束）。

    为什么不能只在恢复那一刻查一次：Chromium 把渲染子窗停到屏外这件事
    **可能发生在 ShowWindow 之后**（实测：窗口恢复可见后，渲染子窗仍留在
    (32484,32530) 这个屏外坐标）。只在恢复瞬间查，很可能查了个寂寞——那时
    子窗还没被挪走，检查通过，白屏随后才出现。

    v1.0.828：delays 从 (0.4, 1.2) 扩到 (0.4, 1.2, 3.0, 6.0)——真机实测
    Chromium 在恢复后**数秒内**还可能再次把子窗停到屏外（13:05:44 修好、
    13:06:05 又被停走），两轮复查罩不住这个尾巴。第 3/4 轮起 nudge 已试过，
    若仍被停走说明 nudge 与 Chromium 在拉锯，改走直挪（allow_nudge=False）。

    线程是 daemon，且**只做窗口几何读取 + MoveWindow**——不碰 pywebview
    对象、不调 evaluate_js（AGENTS.md 6.14 的硬约束）。
    """
    if not parent:
        return False
    import threading

    def _loop():
        for i, d in enumerate(delays):
            t = threading.Event()
            t.wait(d)
            try:
                # 前两轮 nudge 优先；后两轮（拉锯特征）直挪
                if not restore_parked_webview(parent, allow_nudge=(i < 2)):
                    # 没找到被停到屏外的子窗就再等等；全部干净就收工
                    continue
            except Exception as e:  # noqa: BLE001
                log_event(f"[webview-restore] 延迟复查失败（忽略）：{e}")

    th = threading.Thread(target=_loop, daemon=True, name="webview-restore-recheck")
    th.start()
    return True
