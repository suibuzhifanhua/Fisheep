# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_webview_restore.py — v1.0.823：主窗恢复后「一片白」的修复。

用户原话（2026-12-08 19:46）：「在这个界面的时候 点一下回到主界面就闪退了」。

取证（实机探针，不是推测）：
    · 进程**没有崩**——Fisheep 进程从 19:45:17 一直活着，Windows 事件日志在
      19:46 没有任何 Application Error / WER 记录。「闪退」的观感来自
      「浮窗自己收起 + 主窗恢复后客户区整块纯白」。
    · 白屏真因：Chromium 在窗口长期不可见时，把 WebView2 的**渲染子窗**
      （Chrome_RenderWidgetHostHWND）挪到了**屏幕外**（实测 (32484,32530)）。
      父窗恢复了可见，但渲染子窗还在屏外 → 客户区里什么都没画 → 纯白。
    · 佐证：同时 JS 信标落后 0 秒——DOM 在跑，只是没画出来。
    · 确定性复现：手动把渲染子窗 MoveWindow 到屏外即可 100% 造出白屏。
    · 候选修复实测：
        · 同尺寸 SetWindowPos + SWP_FRAMECHANGED → ❌ 仍白屏
        · 给父窗发 WM_SIZE                        → ❌ 仍白屏
        · **把渲染子窗挪回父窗客户区**             → ✅ 普通态 / 最大化态都有效
        · 改 1px 再改回                            → ✅ 普通态 / ❌ 最大化态无效

本文件锁两件事：
    ① webview_restore 模块的判定与修复逻辑（全 mock，无真实窗口）；
    ② close_guard.show_window 恢复主窗后**必定**调用一次修复 + 延迟复查。
"""
import os
import sys
from ctypes import wintypes

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import desktop.close_guard as CG          # noqa: E402
from desktop import webview_restore as WR   # noqa: E402


# ══════════════ 假 user32 ══════════════
class _FakeU(object):
    """记录型 user32：脚本化子窗树、矩形、MoveWindow 行为。"""

    def __init__(self, parent_rect=(0, 0, 1180, 760), client=(1180, 760),
                 children=None):
        # children: [(hwnd, class_name, rect)]  rect 为屏幕坐标
        self.parent_rect = parent_rect
        self.client = client
        self.children = list(children or [])
        self.moved = []          # (hwnd, x, y, w, h)
        self.redrawn = []

    # --- 子窗枚举 ---
    def EnumChildWindows(self, parent, cb, _lp):
        for h, cls, rect in self.children:
            cb(h, 0)
        return 1

    def GetClassNameW(self, hwnd, buf, n):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        for h, cls, _r in self.children:
            if h == v:
                buf.value = cls[:max(0, n - 1)]
                return len(cls)
        buf.value = ""
        return 0

    def GetWindowRect(self, hwnd, rectp):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        r = self.parent_rect if v == 1 else None
        for h, _cls, cr in self.children:
            if h == v:
                r = cr
                break
        if r is None:
            return 0
        rectp._obj.left, rectp._obj.top, rectp._obj.right, rectp._obj.bottom = r
        return 1

    def GetClientRect(self, hwnd, rectp):
        rectp._obj.left = 0
        rectp._obj.top = 0
        rectp._obj.right = self.client[0]
        rectp._obj.bottom = self.client[1]
        return 1

    def MoveWindow(self, hwnd, x, y, w, h, repaint):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        self.moved.append((v, x, y, w, h))
        # 真的挪：更新子窗矩形
        for i, (ch, _cls, _r) in enumerate(self.children):
            if ch == v:
                self.children[i] = (ch, _cls, (x, y, x + w, y + h))
                break
        return 1

    def RedrawWindow(self, hwnd, _r1, _r2, flags):
        self.redrawn.append((hwnd.value if hasattr(hwnd, "value") else hwnd, flags))
        return 1

    def GetWindowLongPtrW(self, hwnd, _idx):
        return 0


class _Fake(object):
    """_u32() 返回它；_declare() 变成空操作。"""

    def __init__(self):
        self.u = None

    def __call__(self):
        return self.u

    def declare(self, _u):
        return None


# ══════════════ 判定逻辑 ══════════════
def test_find_parked_render_detects_offscreen_child(monkeypatch):
    """渲染子窗被挪到屏外 → 必须被认出来。"""
    u = _FakeU(children=[
        (0x300, "Chrome_WidgetWin_0", (8, 31, 1172, 752)),
        (0x400, "Chrome_RenderWidgetHostHWND", (32484, 32530, 33648, 33251)),
    ])
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    found = WR.find_parked_render(u, 1)
    assert found is not None, "屏外的渲染子窗必须被检出"
    assert found[0] == 0x400


def test_find_parked_render_returns_none_when_inside(monkeypatch):
    """渲染子窗在客户区内 → 不是故障态，不该报。"""
    u = _FakeU(children=[
        (0x300, "Chrome_WidgetWin_0", (8, 31, 1172, 752)),
        (0x400, "Chrome_RenderWidgetHostHWND", (8, 31, 1172, 752)),
    ])
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    assert WR.find_parked_render(u, 1) is None


def test_find_parked_render_ignores_non_render_children(monkeypatch):
    """别的 Chrome 子窗在屏外不算故障（只有渲染子窗才画内容）。"""
    u = _FakeU(children=[
        (0x300, "Chrome_WidgetWin_0", (32484, 32530, 33648, 33251)),
    ])
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    assert WR.find_parked_render(u, 1) is None


# ══════════════ 修复动作 ══════════════
def test_restore_moves_parked_child_back_into_client(monkeypatch):
    """故障态：nudge 救不回时必须把渲染子窗挪回客户区（0,0,w,h）。

    v1.0.828：修复序改为 nudge 优先 → 复查 → 直挪降级。_FakeU 的 nudge
    不会让子窗自己回来（fake 没有 Chromium），所以必走直挪分支——
    moved 里前两条是 nudge 的父窗调用，最后一条才是子窗直挪。
    """
    u = _FakeU(children=[
        (0x400, "Chrome_RenderWidgetHostHWND", (32484, 32530, 33648, 33251)),
    ])
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    assert WR.restore_parked_webview(1) is True
    assert u.moved, "必须发生 MoveWindow"
    # nudge 先行：父窗两次（+1px、改回）
    nudges = [m for m in u.moved if m[0] == 1]
    assert len(nudges) == 2, "nudge 必须先于直挪（父窗 +1px 再改回）"
    # 直挪兜底：子窗挪到客户区左上角铺满
    child_moves = [m for m in u.moved if m[0] == 0x400]
    assert child_moves, "nudge 救不回时必须直挪子窗"
    h, x, y, w, hgt = child_moves[0]
    assert h == 0x400
    assert (x, y) == (0, 0), "挪到客户区左上角"
    assert (w, hgt) == u.client, "尺寸铺满客户区"


def test_restore_nudge_first_when_it_heals(monkeypatch):
    """v1.0.828：nudge 让 Chromium 自己重排成功时，**不**直挪子窗（不打架）。"""
    u = _FakeU(children=[
        (0x400, "Chrome_RenderWidgetHostHWND", (32484, 32530, 33648, 33251)),
    ])
    # nudge 后子窗"被 Chromium 挪回"：在 MoveWindow(父窗) 时模拟重排
    def _fake_move(hwnd, x, y, w, h, repaint):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        u.moved.append((v, x, y, w, h))
        if v == 1:   # 父窗 nudge → Chromium 重排子窗回客户区
            u.children[0] = (0x400, "Chrome_RenderWidgetHostHWND", (0, 0, 1180, 760))
        return 1
    u.MoveWindow = _fake_move
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    assert WR.restore_parked_webview(1) is True
    assert all(m[0] != 0x400 for m in u.moved), \
        "nudge 已救回时不能再直挪子窗（与 Chromium 拉锯的根源）"


def test_restore_does_nothing_when_healthy(monkeypatch):
    """本来就正常 → 不该乱动任何子窗。"""
    u = _FakeU(children=[
        (0x400, "Chrome_RenderWidgetHostHWND", (8, 31, 1172, 752)),
    ])
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    assert WR.restore_parked_webview(1) is False
    assert u.moved == [], "健康状态不该 MoveWindow"


def test_restore_redraws_after_moving(monkeypatch):
    """挪完必须显式重绘，否则子窗回来了仍是一片旧白。"""
    u = _FakeU(children=[
        (0x400, "Chrome_RenderWidgetHostHWND", (32484, 32530, 33648, 33251)),
    ])
    monkeypatch.setattr(WR, "_u32", lambda: u)
    monkeypatch.setattr(WR, "_declare", lambda _u: None)
    WR.restore_parked_webview(1)
    assert u.redrawn, "挪动后必须重绘父窗"


def test_restore_without_parent_is_noop():
    """没句柄直接 False，不能抛。"""
    assert WR.restore_parked_webview(None) is False
    assert WR.restore_parked_webview(0) is False


def test_restore_survives_user32_failure(monkeypatch):
    """user32 加载失败要降级为 False，不能把唤起主窗带崩。"""
    def _boom():
        raise OSError("user32 没了")
    monkeypatch.setattr(WR, "_u32", _boom)
    assert WR.restore_parked_webview(1) is False


# ══════════════ 接线：show_window 之后必定修一次 ══════════════
def test_show_window_repairs_blank_webview(monkeypatch):
    """show_window 恢复主窗后，必须调用一次白屏修复。"""
    calls = []
    monkeypatch.setattr(WR, "restore_parked_webview",
                        lambda h: calls.append(("fix", h)) or True)
    monkeypatch.setattr(WR, "schedule_recheck",
                        lambda h, delays=(0.4, 1.2): calls.append(("recheck", h)) or True)
    # show_window 内部要用的 user32
    monkeypatch.setattr(CG, "user32", _FakeUser32ForShow())
    assert CG.show_window(0x1000) is True
    assert ("fix", 0x1000) in calls, "恢复后必须当场修一次白屏"
    assert ("recheck", 0x1000) in calls, "还要补一层延迟复查"


class _FakeUser32ForShow(object):
    """show_window 用到的 user32 最小实现。"""

    def __init__(self):
        self.shown = []
        self.foreground = []

    def GetWindowLongPtrW(self, hwnd, idx):
        return 0

    def ShowWindow(self, hwnd, cmd):
        self.shown.append((hwnd, cmd))
        return 1

    def SetForegroundWindow(self, hwnd):
        self.foreground.append(hwnd)
        return 1


def test_show_window_repair_failure_does_not_break_wake(monkeypatch):
    """修复白屏失败**不能**影响唤起主窗（白屏也总比窗口不出现强）。"""

    def _boom(hwnd):
        raise RuntimeError("修复炸了")

    monkeypatch.setattr(WR, "restore_parked_webview", _boom)
    monkeypatch.setattr(WR, "schedule_recheck", lambda h, delays=(0.4, 1.2): True)
    monkeypatch.setattr(CG, "user32", _FakeUser32ForShow())
    assert CG.show_window(0x1000) is True, "修复失败也要把主窗叫出来"


def test_show_main_window_also_repairs(monkeypatch):
    """show_main_window（浮窗「开 主界面」走的那条）同样要修。"""
    calls = []
    monkeypatch.setattr(WR, "restore_parked_webview",
                        lambda h: calls.append(h) or True)
    monkeypatch.setattr(WR, "schedule_recheck", lambda h, delays=(0.4, 1.2): True)
    monkeypatch.setattr(CG, "main_window_hwnd", lambda: 0x1000)
    monkeypatch.setattr(CG, "user32", _FakeUser32ForShow())
    assert CG.show_main_window() is True
    assert 0x1000 in calls


# ══════════════ 源码锁：修复必须接在 show_window 里 ══════════════
def test_repair_wired_into_show_window_source():
    """源码锁：show_window 的成功路径里必须有 _repair_blank_webview 调用。

    防止将来有人重构 show_window 时把这行悄悄删掉——删了不会报错，
    只会让「恢复后白屏」悄悄回归（正是本次事故）。
    """
    src = open(CG.__file__, encoding="utf-8").read()
    body = src.split("def show_window(", 1)[1].split("\ndef ", 1)[0]
    assert "_repair_blank_webview" in body, "show_window 必须调用白屏修复"
    assert "_repair_blank_webview(hwnd)" in body, "修复必须传主窗句柄"


def test_repair_helper_is_fault_tolerant():
    """_repair_blank_webview 自身不能抛（它包着 show_window 的成功路径）。"""
    src = open(CG.__file__, encoding="utf-8").read()
    body = src.split("def _repair_blank_webview(", 1)[1].split("\ndef ", 1)[0]
    assert "except Exception" in body, "修复函数必须吞掉所有异常"
