# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_quick_input_win32.py — 迷你输入条的 Win32 层（v1.0.807）

与 test_desktop_quick_input.py 分工：
  · 那边测纯函数层与「任何一步失败都降级不抛」的红线（全部 monkeypatch）；
  · 这边把 Win32 层**真的跑起来**——用 `_FakeU/_FakeG` 驱动窗口过程、绘制、
    定位、提交、消息泵，再用真窗口冒烟一次建窗/绘制/摆位。

为什么要单独一个文件：真窗口用例必须在 Windows 上跑（非 Windows skip），
而纯函数用例在哪个平台都该跑；混在一起会让「Windows 专属」的标记污染全部用例。
"""
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import desktop   # noqa: E402（patch 子模块要打在包属性上）
from desktop import quick_input as Q   # noqa: E402

pytestmark_nt = pytest.mark.skipif(os.name != "nt", reason="Win32 窗口只在 Windows 上可测")


def _patch_sub(monkeypatch, name, fake):
    """替换 desktop 包的子模块属性（`from desktop import X` 走的是包属性）。"""
    monkeypatch.setattr(desktop, name, fake, raising=False)


@pytest.fixture(autouse=True)
def _clean_queue():
    Q.clear()
    yield
    Q.clear()


@pytest.fixture()
def _clean_win():
    """模块级窗口状态复原（真建窗用例会写 _win/_state）。"""
    old_win = dict(Q._win)
    old_state = dict(Q._state)
    yield
    Q._win.clear()
    Q._win.update(old_win)
    Q._state.clear()
    Q._state.update(old_state)


@pytest.fixture()
def _real_u32():
    """确保私有 dll 实例是干净的（其它用例可能 patch 过 _dll）。"""
    old = dict(Q._dll)
    Q._dll["u"] = None
    Q._dll["g"] = None
    yield
    Q._dll.update(old)


class _FakeG(object):
    """够绘制/着色用的假 gdi32（记录调用，便于断言）。"""

    def __init__(self):
        self.calls = []

    def _rec(self, name, *a):
        self.calls.append((name,) + a)
        return 1

    def SetBkMode(self, *a):
        return self._rec("SetBkMode", *a)

    def SetBkColor(self, *a):
        return self._rec("SetBkColor", *a)

    def SetTextColor(self, *a):
        return self._rec("SetTextColor", *a)

    def SelectObject(self, *a):
        return self._rec("SelectObject", *a)

    def CreateSolidBrush(self, *a):
        self._rec("CreateSolidBrush", *a)
        return 111

    def CreateFontW(self, *a):
        return 222

    # v1.0.808：圆角面板/描边笔（_draw_panel 用）
    def CreatePen(self, *a):
        return self._rec("CreatePen", *a)

    def CreateRoundRectRgn(self, *a):
        return self._rec("CreateRoundRectRgn", *a)

    def RoundRect(self, *a):
        return self._rec("RoundRect", *a)

    def DeleteObject(self, *a):
        return 1


class _FakeU(object):
    """够窗口层用的假 user32：记录调用、可配置返回值。"""

    def __init__(self, **cfg):
        self.calls = []
        self.cfg = cfg
        self._next = cfg.get("hwnd", 9001)

    def _rec(self, name, *a):
        self.calls.append((name,) + a)
        return 1

    def names(self):
        return [c[0] for c in self.calls]

    # --- 窗口显隐 / 摆位 ---
    def ShowWindow(self, hwnd, cmd):
        return self._rec("ShowWindow", hwnd, cmd)

    def SetWindowPos(self, hwnd, after, x, y, w, h, flags):
        return self._rec("SetWindowPos", hwnd, after, x, y, w, h, flags)

    def SetLayeredWindowAttributes(self, *a):
        return self._rec("SetLayeredWindowAttributes", *a)

    def SystemParametersInfoW(self, action, p, buf, f):
        if self.cfg.get("no_workarea"):
            return 0
        rc = buf._obj                       # byref(RECT)
        rc.left, rc.top, rc.right, rc.bottom = 0, 0, 1920, 1040
        return self._rec("SystemParametersInfoW", action)

    # --- 焦点 ---
    def GetForegroundWindow(self):
        self._rec("GetForegroundWindow")
        return self.cfg.get("fg", 4242)

    def SetForegroundWindow(self, hwnd):
        return self._rec("SetForegroundWindow", hwnd)

    def SetFocus(self, hwnd):
        self._rec("SetFocus", hwnd)
        return hwnd

    # --- 文本 ---
    def SetWindowTextW(self, hwnd, text):
        return self._rec("SetWindowTextW", hwnd, text)

    def GetWindowTextLengthW(self, hwnd):
        return len(self.cfg.get("text", ""))

    def GetWindowTextW(self, hwnd, buf, n):
        buf.value = self.cfg.get("text", "")
        return len(buf.value)

    def GetKeyState(self, vk):
        return 0x8000 if self.cfg.get("shift") else 0

    # --- 消息 ---
    def SendMessageW(self, *a):
        return self._rec("SendMessageW", *a)

    def SetWindowLongPtrW(self, *a):
        self._rec("SetWindowLongPtrW", *a)
        return 42

    def CallWindowProcW(self, old, hwnd, msg, w, l):
        return self._rec("CallWindowProcW", msg)

    def CreateWindowExW(self, *a):
        self._rec("CreateWindowExW", a[1])
        h = self._next
        self._next += 1
        return h

    def RegisterClassExW(self, *a):
        return self._rec("RegisterClassExW")

    def LoadCursorW(self, *a):
        # v1.0.821：注册窗口类时要设 hCursor（否则悬停显示 IDC_WAIT 加载光标）
        self._rec("LoadCursorW", *a)
        return 32512

    def DefWindowProcW(self, *a):
        self._rec("DefWindowProcW", a[1])
        return 0

    def BeginPaint(self, hwnd, ps):
        self._rec("BeginPaint")
        return 77

    def EndPaint(self, hwnd, ps):
        return self._rec("EndPaint")

    def FillRect(self, *a):
        return self._rec("FillRect")

    def DrawTextW(self, *a):
        return self._rec("DrawTextW", a[1])

    def DestroyWindow(self, *a):
        return self._rec("DestroyWindow", *a)

    def RegisterHotKey(self, *a):
        self._rec("RegisterHotKey", *a)
        return self.cfg.get("hotkey_ok", 1)

    def UnregisterHotKey(self, *a):
        return self._rec("UnregisterHotKey", *a)

    def PostMessageW(self, *a):
        self._rec("PostMessageW", *a)
        return self.cfg.get("post_ok", 1)

    def PeekMessageW(self, *a):
        self._rec("PeekMessageW")
        return 0

    def TranslateMessage(self, *a):
        return self._rec("TranslateMessage")

    def DispatchMessageW(self, *a):
        return self._rec("DispatchMessageW")

    def MsgWaitForMultipleObjects(self, *a):
        self._rec("MsgWaitForMultipleObjects")
        return 0

    # --- v1.0.808：圆角窗口 / 真 logo / 深色 EDIT ---
    def SetWindowRgn(self, hwnd, hrgn, redraw):
        """圆角窗口：region 所有权交给系统，不需要 DeleteObject。"""
        return self._rec("SetWindowRgn", hwnd, hrgn, redraw)

    def LoadImageW(self, inst, path, typ, cx, cy, flags):
        """LR_SHARED 下返回共享 HICON；cfg["no_icon"]=True 模拟图标缺失。"""
        self._rec("LoadImageW", path)
        return 0 if self.cfg.get("no_icon") else 7001

    def DrawIconEx(self, hdc, x, y, icon, w, h, istep, fstep, flags):
        return self._rec("DrawIconEx", icon, x, y, w, h)

    def DestroyIcon(self, icon):
        return self._rec("DestroyIcon", icon)

    def GetDC(self, hwnd):
        self._rec("GetDC")
        return 88

    def ReleaseDC(self, hwnd, hdc):
        return self._rec("ReleaseDC", hdc)

    def InvalidateRect(self, hwnd, rc, erase):
        return self._rec("InvalidateRect", hwnd, erase)

    def GetWindowLongPtrW(self, hwnd, idx):
        self._rec("GetWindowLongPtrW")
        return 43

    def GetSystemMetrics(self, idx):
        self._rec("GetSystemMetrics")
        return 96


def _fake_pair(monkeypatch, **cfg):
    """装好假 u32/gdi32，并同步 _dll（WM_CTLCOLOREDIT 读的是 _dll，不是 _u32）。"""
    fake_u, fake_g = _FakeU(**cfg), _FakeG()
    monkeypatch.setattr(Q, "_u32", lambda: (fake_u, fake_g))
    monkeypatch.setitem(Q._dll, "g", fake_g)
    monkeypatch.setitem(Q._dll, "u", fake_u)
    return fake_u, fake_g


# ══════ 绘制 ══════
def test_paint_noop_when_u32_unavailable(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    Q._paint(1)                     # 不抛


def test_paint_draws_brand_hotkey_and_hint(monkeypatch):
    """v1.0.808 视觉重做：品牌行（Fisheep 字标 + 热键胶囊）+ 底部提示行。

    旧断言是「快速交代一句」标题——该文案已随重做删除（换成 EDIT 内的占位提示，
    画在 EDIT 自己的客户区，不在父窗口 WM_PAINT 里）。
    """
    fake_u, _g = _fake_pair(monkeypatch)
    Q._win.update({"size": Q.scaled_size(96), "font_brand": 1, "font_capsule": 2,
                   "font_hint": 3, "brush_bg": 4, "brush_panel": 5,
                   "brush_line": 6, "pen_line": 7})
    Q._paint(1)
    drawn = [c[1] for c in fake_u.calls if c[0] == "DrawTextW"]
    assert Q.brand_text() in drawn, "品牌字标必须画出来（用户要求有 Fisheep logo 元素）"
    assert Q.hotkey_capsule_text() in drawn, "右上热键胶囊必须画出来"
    assert any("Enter" in str(d) for d in drawn), "底部提示行必须画出来"
    assert "EndPaint" in fake_u.names()


def test_paint_skips_when_beginpaint_fails(monkeypatch):
    class _NoHdc(_FakeU):
        def BeginPaint(self, hwnd, ps):
            return 0
    monkeypatch.setattr(Q, "_u32", lambda: (_NoHdc(), _FakeG()))
    Q._paint(1)                     # 直接返回，不抛


def test_paint_survives_draw_failure(monkeypatch):
    class _BoomG(_FakeG):
        def SetBkMode(self, *a):
            raise RuntimeError("gdi 挂了")
    fake_u = _FakeU()
    monkeypatch.setattr(Q, "_u32", lambda: (fake_u, _BoomG()))
    Q._win["size"] = (640, 110)
    Q._paint(1)                     # 不抛
    assert "EndPaint" in fake_u.names(), "finally 里必须归还 HDC"


# ══════ 定位 ══════
def test_place_noop_when_u32_unavailable(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    Q._place(1)


def test_place_centers_and_shifts_up(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    Q._win["size"] = (640, 110)
    monkeypatch.setattr(Q, "_state", dict(Q._state, edit=5))
    Q._place(1)
    sp = [c for c in fake_u.calls if c[0] == "SetWindowPos"]
    assert sp, "必须调 SetWindowPos 摆位"
    x, y = Q._win["pos"]
    assert x == (1920 - 640) // 2, "水平居中"
    assert y == int((1040 - 110) * 0.32), "垂直略偏上（0.32）"
    assert y < (1040 - 110) // 2, "确实在垂直中线以上"
    # EDIT 子控件也要跟着挪
    assert len(sp) == 2, "父窗口 + 输入框各摆一次"


def test_place_falls_back_when_workarea_unavailable(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch, no_workarea=True)
    Q._win["size"] = (640, 110)
    Q._place(1)
    assert Q._win["pos"] == ((1920 - 640) // 2, int((1080 - 110) * 0.32))


def test_place_survives_setwindowpos_failure(monkeypatch):
    class _Boom(_FakeU):
        def SetWindowPos(self, *a):
            raise RuntimeError("摆位失败")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    Q._win["size"] = (640, 110)
    Q._place(1)                     # 不抛


# ══════ 显示 / 隐藏 ══════
def test_show_false_without_window(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    assert Q._show() is False


def test_show_false_without_hwnd(monkeypatch):
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=None, edit=2))
    assert Q._show() is False


def test_show_clears_box_and_remembers_prev_fg(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch, fg=555)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, edit=2))
    monkeypatch.setattr(Q, "_place", lambda hwnd: None)
    assert Q._show() is True
    names = fake_u.names()
    assert "SetWindowTextW" in names and "SetFocus" in names
    assert ("SetWindowTextW", 2, "") in fake_u.calls, "唤出时清空上次内容"
    assert Q._win["prev_fg"] == 555


def test_show_survives_exception(monkeypatch):
    class _Boom(_FakeU):
        def ShowWindow(self, *a):
            raise RuntimeError("挂了")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, edit=2))
    monkeypatch.setattr(Q, "_place", lambda hwnd: None)
    assert Q._show() is False


def test_hide_restores_previous_foreground(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    Q._win["prev_fg"] = 777
    Q._hide()
    assert ("ShowWindow", 1, Q.SW_HIDE) in fake_u.calls
    assert ("SetForegroundWindow", 777) in fake_u.calls
    assert Q._win["prev_fg"] is None


def test_hide_without_prev_fg_does_not_steal_focus(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    Q._win["prev_fg"] = None
    Q._hide()
    assert "SetForegroundWindow" not in fake_u.names()


def test_hide_noop_without_window(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    Q._hide()


def test_hide_survives_showwindow_failure(monkeypatch):
    class _Boom(_FakeU):
        def ShowWindow(self, *a):
            raise RuntimeError("隐藏失败")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    Q._hide()                       # 不抛


# ══════ 提交 ══════
def test_do_submit_puts_text_in_queue(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch, text="  帮我看下下载夹  ")
    monkeypatch.setattr(Q, "_state", dict(Q._state, edit=2))
    monkeypatch.setattr(Q, "_hide", lambda: None)
    Q._do_submit()
    assert Q.drain() == ["帮我看下下载夹"], "首尾空白要规整掉"


def test_do_submit_clears_box_even_when_blank(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch, text="   ")
    monkeypatch.setattr(Q, "_state", dict(Q._state, edit=2))
    monkeypatch.setattr(Q, "_hide", lambda: None)
    Q._do_submit()
    assert Q.pending_count() == 0
    assert ("SetWindowTextW", 2, "") in fake_u.calls, "空内容也要清空（别让用户以为没发出去）"


def test_do_submit_noop_without_edit(monkeypatch):
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, edit=None))
    Q._do_submit()
    assert Q.pending_count() == 0


def test_do_submit_discards_on_read_failure(monkeypatch):
    class _Boom(_FakeU):
        def GetWindowTextLengthW(self, hwnd):
            raise RuntimeError("读不到")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_state", dict(Q._state, edit=2))
    hidden = []
    monkeypatch.setattr(Q, "_hide", lambda: hidden.append(1))
    Q._do_submit()
    assert Q.pending_count() == 0 and hidden == [1], "读失败要收起窗口，别卡在半开状态"


# ══════ 窗口过程：主窗 ══════
def test_wndproc_paint_and_erase(monkeypatch):
    painted = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_paint", lambda h: painted.append(h))
    assert Q._wndproc(1, Q.WM_PAINT, 0, 0) == 0
    assert painted == [1]
    assert Q._wndproc(1, Q.WM_ERASEBKGND, 0, 0) == 1


def test_wndproc_hotkey_triggers_handler(monkeypatch):
    hits = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_on_hotkey", lambda: hits.append(1))
    Q._wndproc(1, Q.WM_HOTKEY, Q._HK_ID, 0)
    assert hits == [1]


def test_wndproc_ignores_other_hotkey_ids(monkeypatch):
    """别的热键 ID（close_guard 的 1/2）不该被输入条吃掉。"""
    hits = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_on_hotkey", lambda: hits.append(1))
    Q._wndproc(1, Q.WM_HOTKEY, 99, 0)
    assert hits == []


def test_wndproc_rehook_reregisters(monkeypatch):
    hooked = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_register_hotkey", lambda hwnd: hooked.append(hwnd))
    Q._wndproc(1, Q._WM_REHOOK, 0, 0)
    assert hooked == [1]


def test_wndproc_close_hides(monkeypatch):
    hidden = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_hide", lambda: hidden.append(1))
    assert Q._wndproc(1, Q.WM_CLOSE, 0, 0) == 0
    assert hidden == [1]


def test_wndproc_destroy_never_quits(monkeypatch):
    """WM_DESTROY 只返回 0，绝不 PostQuitMessage（会打断宿主泵、进程秒退）。"""
    _fake_pair(monkeypatch)
    assert Q._wndproc(1, Q.WM_DESTROY, 0, 0) == 0


def test_wndproc_delegates_unknown_message(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    called = []
    fake_u.DefWindowProcW = lambda *a: called.append(a[1]) or 0
    Q._wndproc(1, 0x0400, 0, 0)
    assert called == [0x0400]


def test_wndproc_without_u32_returns_zero(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    assert Q._wndproc(1, 0x0400, 0, 0) == 0


# ══════ 窗口过程：EDIT 子类 ══════
def test_edit_enter_submits(monkeypatch):
    submitted = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_do_submit", lambda: submitted.append(1))
    assert Q._edit_wndproc(1, Q.WM_KEYDOWN, Q.VK_RETURN, 0) == 0
    assert submitted == [1]


def test_edit_shift_enter_passes_through(monkeypatch):
    submitted = []
    _fake_pair(monkeypatch, shift=True)
    monkeypatch.setattr(Q, "_do_submit", lambda: submitted.append(1))
    Q._edit_wndproc(1, Q.WM_KEYDOWN, Q.VK_RETURN, 0)
    assert submitted == [], "Shift+Enter 是换行，不能发送"


def test_edit_enter_survives_getkeystate_failure(monkeypatch):
    """拿不到 Shift 状态时按「没按 Shift」处理（宁可发送，也别让回车彻底失灵）。"""
    submitted = []
    fake_u, _g = _fake_pair(monkeypatch)

    def _boom(vk):
        raise RuntimeError("GetKeyState 挂了")
    fake_u.GetKeyState = _boom
    monkeypatch.setattr(Q, "_do_submit", lambda: submitted.append(1))
    Q._edit_wndproc(1, Q.WM_KEYDOWN, Q.VK_RETURN, 0)
    assert submitted == [1]


def test_edit_escape_hides(monkeypatch):
    hidden = []
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_hide", lambda: hidden.append(1))
    assert Q._edit_wndproc(1, Q.WM_KEYDOWN, Q.VK_ESCAPE, 0) == 0
    assert hidden == [1]


def test_edit_other_keys_go_to_old_proc(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    Q._win["edit_oldproc"] = 42
    Q._edit_wndproc(1, Q.WM_KEYDOWN, 0x41, 0)        # 'A'
    assert ("CallWindowProcW", Q.WM_KEYDOWN) in fake_u.calls


def test_edit_getdlgcode_wants_all_keys(monkeypatch):
    _fake_pair(monkeypatch)
    code = Q._edit_wndproc(1, Q.WM_GETDLGCODE, 0, 0)
    assert code & Q.DLGC_WANTALLKEYS and code & Q.DLGC_WANTCHARS


def test_edit_eats_char_return(monkeypatch):
    _fake_pair(monkeypatch)
    assert Q._edit_wndproc(1, Q.WM_CHAR, Q.VK_RETURN, 0) == 0


def test_edit_shift_enter_char_passes_through(monkeypatch):
    """v1.0.824：Shift+Enter 的换行字符要放行到 EDIT（否则换行敲不出来）。

    旧实现在 WM_CHAR 无条件吃掉 VK_RETURN——WM_KEYDOWN 那层放行了 Shift+Enter，
    但 EDIT 收不到 '\r' 就不会换行，提示行写着"Shift+Enter 换行"实际却无效。
    """
    fake_u, _g = _fake_pair(monkeypatch, shift=True)
    Q._win["edit_oldproc"] = 42
    res = Q._edit_wndproc(1, Q.WM_CHAR, Q.VK_RETURN, 0)
    assert res != 0 or ("CallWindowProcW", Q.WM_CHAR) in fake_u.calls, \
        "按着 Shift 的回车字符必须交给原窗口过程（换行）"


def test_edit_plain_enter_char_still_eaten(monkeypatch):
    """没按 Shift 的回车字符照旧吃掉——那是提交动作，不能往输入框里塞换行符。"""
    _fake_pair(monkeypatch, shift=False)
    assert Q._edit_wndproc(1, Q.WM_CHAR, Q.VK_RETURN, 0) == 0


def test_parent_colors_edit_dark(monkeypatch):
    """v1.0.808 修正：WM_CTLCOLOREDIT 是**发给父窗口**的消息，不是发给 EDIT 自己。

    旧实现在 _edit_wndproc 里处理——永远收不到，输入框一直是系统白底（这就是
    用户「界面不好看」的直观来源之一）。现在由父窗口 _wndproc 交给 _paint_edit_bg。
    v1.0.809 起底色/字色随主题走（_col("edit_bg") / _col("fg")），不再取固定常量。
    """
    _fake_u, fake_g = _fake_pair(monkeypatch)
    Q._win["brush_edit"] = 999
    Q._win["dark"] = True
    Q._win["colors"] = Q.theme_colors(True)
    assert Q._paint_edit_bg(5) == 999, "父窗口必须返回深色画刷"
    assert any(c[0] == "SetBkColor" and c[2] == Q.theme_colors(True)["edit_bg"]
               for c in fake_g.calls)
    assert any(c[0] == "SetTextColor" and c[2] == Q.theme_colors(True)["fg"]
               for c in fake_g.calls)


def test_wndproc_routes_ctlcoloredit(monkeypatch):
    """父窗口过程必须接住 WM_CTLCOLOREDIT（接线本身也是契约）。"""
    _fake_u, fake_g = _fake_pair(monkeypatch)
    Q._win["brush_edit"] = 777
    assert Q._wndproc(1, Q.WM_CTLCOLOREDIT, 5, 0) == 777


def test_edit_coloring_failure_falls_through(monkeypatch):
    class _BoomG(_FakeG):
        def SetBkColor(self, *a):
            raise RuntimeError("着色失败")
    monkeypatch.setattr(Q, "_u32", lambda: (_FakeU(), _BoomG()))
    monkeypatch.setitem(Q._dll, "g", _BoomG())
    Q._win["brush_edit"] = 999
    assert Q._paint_edit_bg(5) == 999, "着色失败仍要返回画刷，不能白底"


def test_edit_survives_old_proc_failure(monkeypatch):
    class _Boom(_FakeU):
        def CallWindowProcW(self, *a):
            raise RuntimeError("原过程挂了")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    Q._win["edit_oldproc"] = 42
    assert Q._edit_wndproc(1, 0x0200, 0, 0) == 0


# ══════ 窗口类 / 建窗 ══════
def test_register_class_false_without_wndproc(monkeypatch):
    monkeypatch.setattr(Q, "_WNDPROC", None)
    monkeypatch.setitem(Q._win, "class_done", False)
    assert Q._register_class() is False


def test_register_class_false_without_dll(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    monkeypatch.setitem(Q._win, "class_done", False)
    assert Q._register_class() is False


def test_register_class_idempotent(monkeypatch):
    monkeypatch.setitem(Q._win, "class_done", True)
    assert Q._register_class() is True


def test_register_class_builds_brushes_and_fonts(monkeypatch):
    fake_u, fake_g = _fake_pair(monkeypatch)
    monkeypatch.setitem(Q._win, "class_done", False)
    assert Q._register_class() is True
    assert Q._win["brush_bg"] and Q._win["brush_edit"] and Q._win["brush_accent"]
    assert Q._win["size"] == Q.scaled_size(Q._win["dpi"])
    assert "RegisterClassExW" in fake_u.names()
    # v1.0.821：类必须设 hCursor——否则 Windows 悬停给 IDC_WAIT 加载光标
    assert "LoadCursorW" in fake_u.names(), "注册窗口类必须取 IDC_ARROW"


def test_register_class_passes_arrow_cursor(monkeypatch):
    """传给 LoadCursorW 的必须是 IDC_ARROW（标准箭头）。"""
    fake_u, _fake_g = _fake_pair(monkeypatch)
    monkeypatch.setitem(Q._win, "class_done", False)
    assert Q._register_class() is True
    cur_calls = [c for c in fake_u.calls if c[0] == "LoadCursorW"]
    assert cur_calls, "必须调用 LoadCursorW"
    # 第二个参数是 MAKEINTRESOURCE(32512) 的**原始指针值**（不是字符串）。
    # IDC_ARROW 是 MAKEINTRESOURCE 宏：传 c_wchar_p 会被 ctypes 当字符串指针
    # 去解引用 32512 这个非法地址 → 段错误。所以这里必须拿到整数 32512。
    name = cur_calls[0][-1]
    got = getattr(name, "value", name)
    got = int(got) if not isinstance(got, int) else got
    assert got == Q.IDC_ARROW, \
        "必须用 IDC_ARROW（MAKEINTRESOURCE 原始指针），实际 %r" % (got,)


def test_register_class_survives_exception(monkeypatch):
    class _Boom(_FakeU):
        def RegisterClassExW(self, *a):
            raise RuntimeError("类注册挂了")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setitem(Q._win, "class_done", False)
    assert Q._register_class() is False


def test_create_window_false_without_dll(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    assert Q._create_window() == (None, None)


def test_create_window_returns_no_hwnd_when_creation_fails(monkeypatch):
    class _NoWin(_FakeU):
        def CreateWindowExW(self, *a):
            return 0
    monkeypatch.setattr(Q, "_u32", lambda: (_NoWin(), _FakeG()))
    assert Q._create_window() == (None, None)


def test_create_window_builds_edit_and_subclasses(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    Q._win["size"] = (640, 110)
    Q._win["font_edit"] = 7
    hwnd, edit = Q._create_window()
    assert hwnd and edit and hwnd != edit
    assert ("SendMessageW", edit, Q.WM_SETFONT, 7, 1) in fake_u.calls
    assert Q._win["edit_oldproc"] == 42, "子类化要记住原窗口过程"


def test_create_window_survives_subclass_failure(monkeypatch):
    class _Boom(_FakeU):
        def SetWindowLongPtrW(self, *a):
            raise RuntimeError("子类化失败")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    Q._win["size"] = (640, 110)
    hwnd, edit = Q._create_window()
    assert hwnd and edit, "子类化失败也要把窗口交出来（只是 Enter/Esc 可能不灵）"


def test_create_window_survives_exception(monkeypatch):
    class _Boom(_FakeU):
        def CreateWindowExW(self, *a):
            raise RuntimeError("建窗失败")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    assert Q._create_window() == (None, None)


def test_ct_cast_wraps_pointer(monkeypatch):
    assert Q._ct_cast(Q._EDITPROC) is not None


# ══════ 热键注册 / 重注册 ══════
def test_register_hotkey_false_without_dll(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    assert Q._register_hotkey(1) is False


def test_register_hotkey_false_without_hwnd(monkeypatch):
    _fake_pair(monkeypatch)
    assert Q._register_hotkey(None) is False


def test_register_hotkey_false_when_unparseable(monkeypatch):
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "这不是热键")
    assert Q._register_hotkey(1) is False
    assert Q._state["hotkey_ok"] is False


def test_register_hotkey_true_and_sets_ready(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "Ctrl+Alt+K")
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, ready=False))
    assert Q._register_hotkey(1) is True
    assert Q._state["hotkey_ok"] is True and Q._state["ready"] is True
    assert "RegisterHotKey" in fake_u.names()
    assert Q._win["hotkey"] == "Ctrl+Alt+K"


def test_register_hotkey_false_when_os_refuses(monkeypatch):
    """被别的软件占用时只记日志，返回 False，不把泵线程搞崩。"""
    _fake_pair(monkeypatch, hotkey_ok=0)
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "Ctrl+Alt+K")
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, ready=False))
    assert Q._register_hotkey(1) is False
    assert Q._state["ready"] is False


def test_register_hotkey_survives_unregister_failure(monkeypatch):
    class _Boom(_FakeU):
        def UnregisterHotKey(self, *a):
            raise RuntimeError("卸不掉")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "Ctrl+Alt+K")
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, ready=False))
    assert Q._register_hotkey(1) is True


def test_request_rehook_posts_message(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    assert Q.request_rehook() is True
    assert "PostMessageW" in fake_u.names()


def test_request_rehook_false_without_window(monkeypatch):
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=None))
    assert Q.request_rehook() is False


def test_request_rehook_survives_post_failure(monkeypatch):
    class _Boom(_FakeU):
        def PostMessageW(self, *a):
            raise RuntimeError("投递失败")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    assert Q.request_rehook() is False


# ══════ 消息泵 / 线程 ══════
def test_pump_exits_when_u32_unavailable(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    Q._pump(1)


def test_pump_stops_on_stop_flag(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)

    def _stop_soon(*a):
        Q._state["stop"] = True
        return 0
    fake_u.MsgWaitForMultipleObjects = _stop_soon
    monkeypatch.setattr(Q, "_state", dict(Q._state, stop=False))
    Q._pump(1)
    assert Q._state["stop"] is True


def test_pump_dispatches_pending_messages(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    seen = {"n": 0}

    def _peek(*a):
        if seen["n"] == 0:
            seen["n"] = 1
            return 1
        return 0

    def _wait(*a):
        Q._state["stop"] = True
        return 0
    fake_u.PeekMessageW = _peek
    fake_u.MsgWaitForMultipleObjects = _wait
    monkeypatch.setattr(Q, "_state", dict(Q._state, stop=False))
    Q._pump(1)
    assert "DispatchMessageW" in fake_u.names()


def test_pump_survives_peek_failure(monkeypatch):
    class _Boom(_FakeU):
        def PeekMessageW(self, *a):
            raise RuntimeError("泵挂了")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_state", dict(Q._state, stop=False))
    Q._pump(1)                      # 不抛，直接退出泵


def test_pump_falls_back_to_sleep_when_wait_fails(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    calls = {"n": 0}

    def _wait(*a):
        calls["n"] += 1
        if calls["n"] > 1:
            Q._state["stop"] = True
        raise RuntimeError("等待失败")
    fake_u.MsgWaitForMultipleObjects = _wait
    monkeypatch.setattr(Q, "_state", dict(Q._state, stop=False))
    monkeypatch.setattr(Q.time, "sleep", lambda s: None)
    Q._pump(1)
    assert Q._state["stop"] is True


def test_run_stops_when_class_registration_fails(monkeypatch):
    monkeypatch.setattr(Q, "_register_class", lambda: False)
    Q._run()
    assert Q._state["hwnd"] is None


def test_run_stops_when_window_creation_fails(monkeypatch):
    monkeypatch.setattr(Q, "_register_class", lambda: True)
    monkeypatch.setattr(Q, "_create_window", lambda: (None, None))
    Q._run()
    assert Q._state["hwnd"] is None


def test_run_happy_path_wires_window_and_pump(monkeypatch):
    pumped = []
    monkeypatch.setattr(Q, "_register_class", lambda: True)
    monkeypatch.setattr(Q, "_create_window", lambda: (11, 12))
    monkeypatch.setattr(Q, "_register_hotkey", lambda hwnd: True)
    monkeypatch.setattr(Q, "_pump", lambda hwnd: pumped.append(hwnd))
    Q._run()
    assert pumped == [11]
    # finally 里要清干净，否则退出后再唤出会拿到失效句柄
    assert Q._state["hwnd"] is None and Q._state["edit"] is None
    assert Q._state["ready"] is False


def test_run_survives_exception(monkeypatch):
    def _boom():
        raise RuntimeError("线程体挂了")
    monkeypatch.setattr(Q, "_register_class", _boom)
    Q._run()                        # 不抛


def test_ensure_thread_starts_daemon(monkeypatch):
    started = []

    class _FakeThread(object):
        def __init__(self, target=None, daemon=None, name=None):
            self.daemon, self.name = daemon, name
            started.append(self)

        def start(self):
            pass

        def is_alive(self):
            return False
    monkeypatch.setattr(Q.threading, "Thread", _FakeThread)
    monkeypatch.setattr(Q, "_state", dict(Q._state, thread=None, stop=True))
    assert Q._ensure_thread() is True
    assert started[0].daemon is True and started[0].name == "quick-input"
    assert Q._state["stop"] is False, "重新起线程要清掉旧的停止标记"


def test_ensure_thread_reuses_alive_thread(monkeypatch):
    class _Alive(object):
        def is_alive(self):
            return True
    monkeypatch.setattr(Q, "_state", dict(Q._state, thread=_Alive()))
    assert Q._ensure_thread() is True


def test_ensure_thread_false_when_start_raises(monkeypatch):
    class _Bad(object):
        def __init__(self, **kw):
            pass

        def start(self):
            raise RuntimeError("线程起不来")

        def is_alive(self):
            return False
    monkeypatch.setattr(Q.threading, "Thread", _Bad)
    monkeypatch.setattr(Q, "_state", dict(Q._state, thread=None, stop=False))
    assert Q._ensure_thread() is False


# ══════ 对外入口 ══════
def test_ensure_started_false_when_disabled(monkeypatch):
    monkeypatch.setattr(Q, "enabled", lambda: False)
    assert Q.ensure_started() is False


def test_ensure_started_true_when_thread_starts(monkeypatch):
    monkeypatch.setattr(Q, "enabled", lambda: True)
    monkeypatch.setattr(Q, "_ensure_thread", lambda: True)
    assert Q.ensure_started() is True


def test_start_daemon_returns_thread_object(monkeypatch):
    """名册存活检查要线程对象（返回 bool 会让名册永远显示「无法证实」）。"""
    class _T(object):
        def is_alive(self):
            return True
    th = _T()
    monkeypatch.setattr(Q, "enabled", lambda: True)
    monkeypatch.setattr(Q, "_ensure_thread", lambda: True)
    monkeypatch.setattr(Q, "_state", dict(Q._state, thread=th))
    assert Q.start_daemon() is th


def test_start_daemon_none_when_disabled(monkeypatch):
    monkeypatch.setattr(Q, "enabled", lambda: False)
    assert Q.start_daemon() is None


def test_popup_false_when_thread_cannot_start(monkeypatch):
    monkeypatch.setattr(Q, "_ensure_thread", lambda: False)
    assert Q.popup(force=True) is False


def test_popup_shows_when_forced_while_busy(monkeypatch):
    """force=True 跳过忙保护——用户自己按的「试一下」，不存在抢焦点打断自动化。"""
    monkeypatch.setattr(Q, "_ensure_thread", lambda: True)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    monkeypatch.setattr(Q, "agent_busy", lambda: True)
    shown = []
    monkeypatch.setattr(Q, "_show", lambda: shown.append(1) or True)
    assert Q.popup(force=True) is True
    assert shown == [1]


def test_popup_waits_for_window_to_appear(monkeypatch):
    """线程刚起、窗口还没建好时要等一小会儿，而不是直接返回 False。"""
    monkeypatch.setattr(Q, "_ensure_thread", lambda: True)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=None))
    monkeypatch.setattr(Q.time, "sleep", lambda s: Q._state.update(hwnd=9))
    monkeypatch.setattr(Q, "_show", lambda: True)
    assert Q.popup(force=True) is True


def test_popup_not_forced_while_busy_shows_in_busy_mode(monkeypatch):
    """v1.0.824：忙时 popup 也唤出（busy 模式，不抢焦点），不再只发系统通知。"""
    monkeypatch.setattr(Q, "_ensure_thread", lambda: True)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    monkeypatch.setattr(Q, "agent_busy", lambda: True)
    calls = []
    monkeypatch.setattr(Q, "_show", lambda busy=False: calls.append(busy) or True)
    assert Q.popup(force=False) is True
    assert calls == [True]          # busy=True：唤出但不抢焦点


def test_popup_survives_toast_failure(monkeypatch):
    class _Boom(object):
        @staticmethod
        def show(*a, **kw):
            raise RuntimeError("提示条挂了")
    monkeypatch.setattr(Q, "_ensure_thread", lambda: True)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1))
    monkeypatch.setattr(Q, "agent_busy", lambda: True)
    _patch_sub(monkeypatch, "toast_tip", _Boom)
    assert Q.popup(force=False) is True   # v1.0.824：忙时也唤出（busy 模式）


def test_stop_unregisters_and_destroys(monkeypatch):
    fake_u, _g = _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, ready=True))
    Q.stop()
    assert Q._state["stop"] is True and Q._state["ready"] is False
    assert "UnregisterHotKey" in fake_u.names() and "DestroyWindow" in fake_u.names()


def test_stop_survives_failures(monkeypatch):
    class _Boom(_FakeU):
        def UnregisterHotKey(self, *a):
            raise RuntimeError("卸不掉")

        def DestroyWindow(self, *a):
            raise RuntimeError("销毁不了")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=1, ready=True))
    Q.stop()                        # 不抛


def test_stop_is_safe_without_window(monkeypatch):
    _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=None))
    Q.stop()
    assert Q._state["stop"] is True


# ══════ 真窗口冒烟（Windows 上实跑一次建窗 / 绘制 / 摆位） ══════
@pytestmark_nt
def test_u32_loads_real_prototypes(_real_u32):
    u, g = Q._u32()
    assert u is not None and g is not None
    assert Q._u32() == (u, g), "懒加载只做一次"


@pytestmark_nt
def test_dpi_and_scaled_real(_real_u32):
    dpi = Q._dpi()
    assert isinstance(dpi, int) and dpi >= 96
    w, h = Q.scaled_size(dpi)
    assert w >= Q._BASE_W and h >= Q._BASE_H


@pytestmark_nt
def test_real_window_lifecycle(_real_u32, _clean_win):
    """真建窗 + EDIT 子控件 + 绘制 + 摆位，最后销毁。

    这条是「整条 Win32 链路在真 dll 下确实能跑」的冒烟证据：类注册、CreateWindowExW、
    SetWindowLongPtrW 子类化、BeginPaint/DrawTextW、SetWindowPos 全走真实实现。
    """
    assert Q._register_class() is True
    hwnd, edit = Q._create_window()
    assert hwnd, "CreateWindowExW 应返回有效句柄"
    assert edit, "EDIT 子控件应建出来"
    try:
        Q._state["edit"] = edit
        Q._paint(hwnd)
        Q._place(hwnd)
        x, y = Q._win["pos"]
        assert x >= 0 and y >= 0
        assert Q._win["size"][0] >= Q._BASE_W
    finally:
        u, _g = Q._u32()
        u.DestroyWindow(hwnd)


@pytestmark_nt
def test_real_register_hotkey_round_trip(_real_u32, _clean_win):
    """真窗口上注册一个罕见热键再卸掉——验证 parse_hotkey → RegisterHotKey 口径对得上。"""
    assert Q._register_class() is True
    hwnd, _edit = Q._create_window()
    assert hwnd
    try:
        monkeypatch_target = "Ctrl+Alt+Shift+F9"
        Q._win["hotkey"] = None
        import desktop.quick_input as _qi
        old_spec = _qi.hotkey_spec
        _qi.hotkey_spec = lambda: monkeypatch_target
        try:
            ok = Q._register_hotkey(hwnd)
        finally:
            _qi.hotkey_spec = old_spec
        # 被别的软件占用也可能返回 False——只要求「不抛且状态自洽」
        assert Q._state["hotkey_ok"] is bool(ok)
        assert Q._win["hotkey"] == monkeypatch_target
    finally:
        u, _g = Q._u32()
        u.UnregisterHotKey(hwnd, Q._HK_ID)
        u.DestroyWindow(hwnd)


# ══════ v1.0.809 主题切换即时重画 ══════
def test_apply_theme_invalidates_live_window(monkeypatch):
    """输入条正显示在屏幕上时切主题，必须立即重画（不能等下次唤出）。"""
    fake_u, _g = _fake_pair(monkeypatch)
    monkeypatch.setattr(Q, "_rebuild_brushes", lambda: True)
    monkeypatch.setitem(Q._win, "dark", False)
    monkeypatch.setitem(Q._win, "colors", Q.theme_colors(False))
    monkeypatch.setitem(Q._win, "brush_bg", 1)
    Q._state["hwnd"] = 4321
    Q._state["edit"] = 4322
    try:
        assert Q.apply_theme(True) is True
    finally:
        Q._state["hwnd"] = None
        Q._state["edit"] = None
    assert fake_u.names().count("InvalidateRect") == 2, "父窗口与 EDIT 都要重画"


def test_apply_theme_survives_invalidate_failure(monkeypatch):
    class _Boom(_FakeU):
        def InvalidateRect(self, *a):
            raise RuntimeError("重画挂了")
    monkeypatch.setattr(Q, "_u32", lambda: (_Boom(), _FakeG()))
    monkeypatch.setattr(Q, "_rebuild_brushes", lambda: True)
    monkeypatch.setitem(Q._win, "dark", False)
    monkeypatch.setitem(Q._win, "colors", Q.theme_colors(False))
    monkeypatch.setitem(Q._win, "brush_bg", 1)
    Q._state["hwnd"] = 1
    try:
        assert Q.apply_theme(True) is True     # 不抛
    finally:
        Q._state["hwnd"] = None


def test_register_class_uses_theme_brush(monkeypatch):
    """注册窗口类时必须按当前主题建画刷（否则首次唤出是错的颜色）。"""
    _fake_u, fake_g = _fake_pair(monkeypatch)
    monkeypatch.setitem(Q._win, "class_done", False)
    monkeypatch.setitem(Q._win, "colors", None)
    monkeypatch.setattr(Q, "dark_theme", lambda: True)
    assert Q._register_class() is True
    assert Q._win["colors"]["bg"] == Q.theme_colors(True)["bg"]
    assert any(c[0] == "CreateSolidBrush" and c[1] == Q.theme_colors(True)["bg"]
               for c in fake_g.calls)
