# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_wake_main.py — v1.0.818：「开 主界面」唤起主窗链路。

用户原话：「开主页面按钮没用 按一下就闪退」。

实锤根因（不是崩溃，是**唤错了窗**）：
    · 回复浮窗（reply_popup）与迷你输入条（quick_input）都是本进程懒启动的
      WS_POPUP 顶层窗；
    · close_guard 的「隐藏挂点」重挂守护**每秒**挑一次"当前可见的窗"当主窗
      （_find_main_replacement）——用户正看着回复浮窗时它就是可见的，
      于是 vis[0] 命中的是**浮窗**：钩子被挂到浮窗上（浮窗 WNDPROC 被顶 →
      绘制/点击全废，观感就是"闪退"），shell._TRAY_SHOW 也被覆盖成浮窗句柄；
    · 浮窗里的「开 主界面」按钮原本直接读 shell._TRAY_SHOW → 拿到浮窗句柄 →
      ShowWindow(浮窗) → 真主窗始终不出现 → "按钮没用"。

修法：寻窗时**按句柄**排除本软件自建的浮窗（_aux_window_handles +
_is_aux_window），并新增 main_window_hwnd() / show_main_window() 专门解析
真主窗；浮窗按钮改走 close_guard.show_main_window()。

本文件锁这些行为，全 mock Win32，无真实窗口。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import desktop.close_guard as CG   # noqa: E402
from desktop import reply_popup as RP   # noqa: E402


class _FakeUser32(object):
    """记录型 user32：可脚本化窗口可见性/样式/面积。"""

    def __init__(self, windows=None, visible=(), styles=None):
        # windows: [(hwnd, pid, rect)]，rect = (l, t, r, b)
        self.windows = list(windows or [])
        self.visible = set(visible or ())
        self.styles = dict(styles or {})
        self.shown = []          # (hwnd, cmd)
        self.foreground = []     # hwnd

    # --- 枚举 ---
    def GetWindowThreadProcessId(self, hwnd, pidp):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        for h, pid, _r in self.windows:
            if h == v:
                pidp._obj.value = pid   # byref 对象本身没有 .value，要写它指向的 c_ulong
                return 1
        pidp._obj.value = 0
        return 0

    def EnumWindows(self, cb, _lp):
        for h, _pid, _r in self.windows:
            cb(h, 0)
        return 1

    # --- 可见性 / 样式 / 面积 ---
    def GetWindowLongPtrW(self, hwnd, idx):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        style = self.styles.get(v, 0)
        # 可见性判定走的是 GWL_STYLE 的 WS_VISIBLE 位（真实 Win32 也是这样）
        if v in self.visible:
            style |= CG._WS_VISIBLE
        return style

    def GetWindowRect(self, hwnd, rectp):
        import ctypes
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        for h, _pid, r in self.windows:
            if h == v:
                rectp.left, rectp.top, rectp.right, rectp.bottom = r
                return 1
        return 0

    # --- 显示 ---
    def ShowWindow(self, hwnd, cmd):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        self.shown.append((v, cmd))
        return 1

    def SetForegroundWindow(self, hwnd):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        self.foreground.append(v)
        return 1


class _FakeOs(object):
    """只改 getpid 的 os 替身（其余属性透传真实 os）。

    为什么不用 monkeypatch.setattr(CG.os, "getpid", ...)：
    那等于**全局**改掉 os 模块的 getpid —— 测试期间 pytest 自己的采集、
    覆盖率统计等任何走 os.getpid() 的代码都会拿到假值（PID=1），是典型的
    隐性不稳定源。这里只换掉 close_guard 模块里的 os 引用，作用域精确。
    """

    def __init__(self, pid):
        self._real = os
        self._pid = pid

    def getpid(self):
        return self._pid

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture()
def win_env(monkeypatch):
    """把 close_guard 的 Win32 全部换成假实现，并清掉浮窗句柄记录。"""
    u = _FakeUser32()
    monkeypatch.setattr(CG, "user32", u)
    monkeypatch.setattr(CG, "_setup_prototypes", lambda: None)
    monkeypatch.setattr("core_utils.log_event", lambda *a, **k: None)
    saved_dlg = set(CG._DLG_HWNDS)
    CG._DLG_HWNDS.clear()
    yield u
    CG._DLG_HWNDS.clear()
    CG._DLG_HWNDS.update(saved_dlg)


# ══════ 浮窗句柄收集 ══════
def test_aux_handles_collect_popup_and_quick_input(win_env, monkeypatch):
    """浮窗句柄集必须同时收回复浮窗与迷你输入条——两个都是 WS_POPUP 顶层窗。"""
    from desktop import quick_input as QI
    RP._state["hwnd"] = 0xAAAA
    QI._state["hwnd"] = 0xBBBB
    try:
        aux = CG._aux_window_handles()
        assert 0xAAAA in aux, "回复浮窗要排除"
        assert 0xBBBB in aux, "迷你输入条要排除"
    finally:
        RP._state["hwnd"] = None
        QI._state["hwnd"] = None


def test_aux_handles_include_self_built_dialog(win_env):
    """自绘退出对话框也是自建窗，要排除（否则守护会把钩子挂到对话框上）。"""
    CG._DLG_HWNDS.add(0xCCCC)
    assert 0xCCCC in CG._aux_window_handles()


def test_is_aux_window_matches_by_handle(win_env):
    """判定按**句柄**，不按类名——类名后缀每次构建都会变（aec740_r27_ad1）。"""
    aux = {0x1111}
    assert CG._is_aux_window(0x1111, aux) is True
    assert CG._is_aux_window(0x2222, aux) is False


def test_is_aux_window_degrades_to_false_on_error(win_env):
    """判不准时返回 False（当作"不是浮窗"）——宁可多选候选，也不漏掉真主窗。"""

    class _Boom(object):
        def __int__(self):
            raise TypeError("probe: 句柄转不了 int")

    assert CG._is_aux_window(_Boom(), set()) is False


# ══════ 寻窗：排除浮窗 ══════
def test_find_main_replacement_skips_visible_popup(win_env, monkeypatch):
    """核心回归：浮窗可见时，守护挑的"主窗"必须是真主窗，不能是浮窗。

    旧逻辑取 vis[0]——用户正看着浮窗时 vis[0] 就是浮窗 → 钩子挂错 → 闪退。
    """
    popup = 0x2000
    main = 0x1000
    win_env.windows = [(popup, 1, (0, 0, 400, 300)), (main, 1, (0, 0, 1200, 800))]
    win_env.visible = {popup, main}
    monkeypatch.setattr(CG, "os", _FakeOs(1))
    RP._state["hwnd"] = popup
    try:
        got = CG._find_main_replacement()
        assert got != popup, "绝不能把可见的浮窗当成主窗"
        assert got == main, "应挑到真主窗（面积更大）"
    finally:
        RP._state["hwnd"] = None


def test_find_main_replacement_picks_visible_main_over_hidden(win_env, monkeypatch):
    """浮窗被排除后，可见窗优先于隐藏窗（.NET 辅助窗隐藏着）。"""
    hidden = 0x3000
    main = 0x1000
    win_env.windows = [(hidden, 1, (0, 0, 100, 100)), (main, 1, (0, 0, 800, 600))]
    win_env.visible = {main}
    monkeypatch.setattr(CG, "os", _FakeOs(1))
    assert CG._find_main_replacement() == main


# ══════ show_window：最小化要用 SW_RESTORE ══════
def test_show_window_restores_minimized_window(win_env):
    """最小化的主窗：ShowWindow(SW_SHOW) 不会让它可见，必须先 SW_RESTORE。"""
    win_env.styles = {0x1000: CG._WS_MINIMIZE}
    assert CG.show_window(0x1000) is True
    assert win_env.shown == [(0x1000, CG.SW_RESTORE)], "最小化要用 SW_RESTORE"
    assert win_env.foreground == [0x1000], "还要置前"


def test_show_window_plain_show_when_not_minimized(win_env):
    """未最小化：普通显示即可。"""
    win_env.styles = {0x1000: 0}
    assert CG.show_window(0x1000) is True
    assert win_env.shown == [(0x1000, CG.SW_SHOW)]


def test_show_window_returns_false_without_hwnd(win_env):
    """没句柄直接 False（调用方据此降级），不能抛异常。"""
    assert CG.show_window(None) is False
    assert CG.show_window(0) is False
    assert win_env.shown == [], "没句柄不该调 ShowWindow"


# ══════ main_window_hwnd / show_main_window ══════
def test_main_window_hwnd_ignores_tray_record_when_it_is_popup(win_env, monkeypatch):
    """托盘记录被守护污染成浮窗句柄时，必须**不信它**（旧代码就栽在这）。"""
    popup = 0x2000
    main = 0x1000
    win_env.windows = [(popup, 1, (0, 0, 400, 300)), (main, 1, (0, 0, 1200, 800))]
    win_env.visible = {popup, main}
    monkeypatch.setattr(CG, "os", _FakeOs(1))
    RP._state["hwnd"] = popup
    from desktop import shell
    old = shell._TRAY_SHOW.get("hwnd")
    shell._TRAY_SHOW["hwnd"] = popup
    try:
        assert CG.main_window_hwnd() == main
    finally:
        RP._state["hwnd"] = None
        shell._TRAY_SHOW["hwnd"] = old


def test_main_window_hwnd_falls_back_to_tray_when_not_aux(win_env, monkeypatch):
    """枚举不到窗时，可以退到托盘记录——前提是它**不是浮窗**。"""
    win_env.windows = []
    monkeypatch.setattr(CG, "_find_main_replacement", lambda: None)
    from desktop import shell
    old = shell._TRAY_SHOW.get("hwnd")
    shell._TRAY_SHOW["hwnd"] = 0x7777
    try:
        assert CG.main_window_hwnd() == 0x7777
    finally:
        shell._TRAY_SHOW["hwnd"] = old


def test_main_window_hwnd_returns_none_when_tray_record_is_popup(win_env, monkeypatch):
    """托盘记录是浮窗时不能拿来当主窗（会退回"按钮没用"的老坑）。"""
    win_env.windows = []
    monkeypatch.setattr(CG, "_find_main_replacement", lambda: None)
    RP._state["hwnd"] = 0x8888
    from desktop import shell
    old = shell._TRAY_SHOW.get("hwnd")
    shell._TRAY_SHOW["hwnd"] = 0x8888
    try:
        assert CG.main_window_hwnd() is None
    finally:
        RP._state["hwnd"] = None
        shell._TRAY_SHOW["hwnd"] = old


def test_show_main_window_shows_resolved_main(win_env, monkeypatch):
    """show_main_window 必须显示**解析出来的主窗**，且把窗口置前。"""
    win_env.windows = []
    monkeypatch.setattr(CG, "main_window_hwnd", lambda: 0x1000)
    assert CG.show_main_window() is True
    assert win_env.shown == [(0x1000, CG.SW_SHOW)]
    assert win_env.foreground == [0x1000]


def test_show_main_window_reports_false_when_no_main(win_env, monkeypatch):
    """找不到主窗 → 返回 False（浮窗据此走降级链）。"""
    monkeypatch.setattr(CG, "main_window_hwnd", lambda: None)
    assert CG.show_main_window() is False


# ══════ 浮窗按钮侧 ══════
def test_wake_main_prefers_close_guard_resolution(win_env, monkeypatch):
    """「开 主界面」优先走 close_guard.show_main_window()（排除浮窗的那条路）。"""
    calls = []
    monkeypatch.setattr(CG, "show_main_window", lambda: (calls.append("main"), True)[1])
    monkeypatch.setattr(CG, "show_window", lambda h: calls.append(("fallback", h)) or True)
    from desktop import shell
    old = shell._TRAY_SHOW.get("hwnd")
    shell._TRAY_SHOW["hwnd"] = 0x9999
    try:
        assert RP._wake_main() is True
        assert calls == ["main"], "首选 show_main_window，不该走降级"
    finally:
        shell._TRAY_SHOW["hwnd"] = old


def test_wake_main_falls_back_to_tray_record(win_env, monkeypatch):
    """show_main_window 失败时降级到托盘记录（close_guard 内部会校验非浮窗）。"""
    calls = []
    monkeypatch.setattr(CG, "show_main_window", lambda: False)
    monkeypatch.setattr(CG, "show_window", lambda h: calls.append(h) or True)
    from desktop import shell
    old = shell._TRAY_SHOW.get("hwnd")
    shell._TRAY_SHOW["hwnd"] = 0x9999
    try:
        assert RP._wake_main() is True
        assert calls == [0x9999]
    finally:
        shell._TRAY_SHOW["hwnd"] = old


def test_wake_main_returns_false_when_nothing_available(win_env, monkeypatch):
    """什么都找不到 → False（不抛异常，按钮点了没反应也不该崩）。"""
    monkeypatch.setattr(CG, "show_main_window", lambda: False)
    monkeypatch.setattr(CG, "show_window", lambda h: False)
    from desktop import shell
    old = shell._TRAY_SHOW.get("hwnd")
    shell._TRAY_SHOW["hwnd"] = None
    try:
        assert RP._wake_main() is False
    finally:
        shell._TRAY_SHOW["hwnd"] = old
