# -*- coding: utf-8 -*-
"""v1.0.824：回复浮窗滚动口径 + GetWindowRect 原型声明的回归锁。

两个 bug 都来自「口径不一致」：
  ① _on_wheel 拿**整窗高度**当视口，而 _draw_body 的视口是正文区高度
    （比整窗矮 _HDR_H+_FTR_H+pad≈130 逻辑像素）——正文只比正文区高一两行时
    永远滚不到底；
  ② GetWindowRect 在 _resize 里用了却从未声明 argtypes——HWND 是 64 位指针，
    ctypes 默认按 int 转换有截断风险（quick_input 早已声明并有测试锁）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from desktop import reply_popup as R   # noqa: E402


# ══════ ① 滚动视口口径 ══════
def test_body_view_h_is_body_region_not_window():
    """视口高度必须取 layout 的正文区，不是整窗高度。"""
    w, h = 430, 300
    bx = R.layout(w, h)["body"]
    assert R.body_view_h((w, h)) == bx[3] - bx[1]
    assert R.body_view_h((w, h)) < h, "正文区必然比整窗矮（还有标题行/动作行）"


def test_body_view_h_scales_with_dpi():
    """DPI 变化时正文区高度跟着变（layout 内部乘 k，这里锁同一口径）。

    注意方向：窗口尺寸固定时，DPI 越大标题行/动作行占的越多，正文区反而
    越小——锁「随 DPI 变化」而不是锁「变大」。
    """
    v96 = R.body_view_h((430, 300), 96)
    v144 = R.body_view_h((430, 300), 144)
    assert v144 != v96, "DPI 必须影响正文区高度（layout 乘 k）"
    assert v144 == R.layout(430, 300, 144)["body"][3] - R.layout(430, 300, 144)["body"][1]


def test_on_wheel_uses_body_view_h(monkeypatch):
    """_on_wheel 的源码必须走 body_view_h（防止回退成整窗高度口径）。"""
    import inspect
    src = inspect.getsource(R._on_wheel)
    assert "body_view_h(" in src, "滚轮视口必须与 _draw_body 同源（正文区高度）"
    assert '_win["size"][1]' not in src, "不许再拿整窗高度当视口"


def test_scroll_reaches_bottom_when_content_slightly_taller():
    """正文比正文区高一点点时必须能滚到底（旧口径滚不到最后几行）。"""
    view_h = R.body_view_h((430, 300))
    content_h = view_h + 20          # 只高 20px：一两行
    # 用户一路往下滚一个巨大的偏移，clamp 后应正好停在 content_h - view_h
    off = R.clamp_scroll(10 ** 6, content_h, view_h)
    assert off == content_h - view_h, "滚到底 = content_h - view_h（同口径才成立）"


# ══════ ② GetWindowRect 原型声明 ══════
def test_getwindowrect_proto_declared():
    """_declare_protos 必须声明 GetWindowRect 的 argtypes/restype。

    HWND 是 64 位指针，不声明时 ctypes 按 int 默认转换，高地址句柄会被截断。
    quick_input._declare_u32 早已声明（有测试锁），这里补齐 reply_popup 同款。
    """
    import ctypes
    from ctypes import wintypes

    class _Stub:  # 任意属性都能赋/取（_declare_protos 要给几十个 API 挂原型）
        def __getattr__(self, name):
            val = _Stub()
            object.__setattr__(self, name, val)
            return val
    u, g = _Stub(), _Stub()
    R._declare_protos(u, g, wintypes, ctypes)
    assert list(u.GetWindowRect.argtypes) == [wintypes.HWND, ctypes.c_void_p]
    assert u.GetWindowRect.restype == wintypes.BOOL
