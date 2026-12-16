# -*- coding: utf-8 -*-
"""v1.0.810：回复浮窗（用户："小窗输入以后出现小浮窗界面进行回复  浮窗可以有按钮
转到软件主页面（方便只有简单问题的用户使用没必要直接转到软件）"）。

纯函数与状态机为主，不依赖真实 Win32（绘制路径用假 DLL 打桩）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from desktop import reply_popup as R   # noqa: E402


# ══════ 配色 / 主题 ══════
def test_theme_colors_complete():
    for dark in (False, True):
        c = R.theme_colors(dark)
        for k in ("bg", "line", "fg", "fg_dim", "btn", "btn_fg", "panel",
                  "bubble", "bubble_fg"):
            assert k in c and isinstance(c[k], int), (k, dark)


def test_light_is_light_dark_is_dark():
    def lum(c):
        return ((c & 0xFF) * 0.299 + ((c >> 8) & 0xFF) * 0.587
                + ((c >> 16) & 0xFF) * 0.114)
    assert lum(R.theme_colors(False)["fg"]) < lum(R.theme_colors(False)["bg"])
    assert lum(R.theme_colors(True)["fg"]) > lum(R.theme_colors(True)["bg"])


def test_colorref_bgr_order():
    assert R._c(0x07, 0xC1, 0x60) == 0x60C107


def test_apply_theme_switches_and_reports_change(monkeypatch):
    monkeypatch.setattr(R, "_rebuild_brushes", lambda: True)
    R._win["dark"] = False
    R._win["colors"] = R.theme_colors(False)
    R._win["brush_bg"] = 1
    assert R._apply_theme(True) is True
    assert R._win["colors"]["bg"] == R.theme_colors(True)["bg"]


def test_apply_theme_noop_when_same(monkeypatch):
    monkeypatch.setattr(R, "_rebuild_brushes", lambda: True)
    R._win["dark"] = True
    R._win["colors"] = R.theme_colors(True)
    R._win["brush_bg"] = 1
    assert R._apply_theme(True) is False


def test_theme_source_is_config_ui_dark_mode():
    """两条原生窗必须读同一个主题键（否则切主题只变一部分）。

    v1.0.815：toast_tip.py 已降级为系统通知转发壳（不再自绘窗口），没有配色可切，
    所以从清单里移除——它现在连画刷都不建，留着这条断言只会永远红。
    """
    for mod in ("reply_popup.py", "quick_input.py"):
        src = open(os.path.join(ROOT, "desktop", mod), encoding="utf-8").read()
        assert 'ui.get("dark_mode")' in src, mod


# ══════ 尺寸 / 布局 ══════
def test_scaled_size_grows_with_dpi():
    w96, h96 = R.scaled_size(96)
    w144, h144 = R.scaled_size(144)
    assert w144 > w96 and h144 > h96
    assert (w96, h96) == (R._BASE_W, R._BASE_H)


def test_scaled_size_never_degenerate():
    w, h = R.scaled_size(0)
    assert w > 0 and h > 0


def test_layout_regions_positive_and_ordered():
    lay = R.layout(430, 300, 96)
    for k in ("logo", "brand", "close", "body", "btn"):
        l, t, r, b = lay[k]
        assert r > l and b > t, k
    assert lay["brand"][1] < lay["body"][1] < lay["btn"][1]
    assert lay["logo"][2] <= lay["brand"][0]


def test_layout_close_at_top_right():
    w, h = 430, 300
    lay = R.layout(w, h, 96)
    assert lay["close"][2] <= w and lay["close"][2] > lay["brand"][2]


def test_layout_btn_at_bottom_right():
    w, h = 430, 300
    lay = R.layout(w, h, 96)
    assert lay["btn"][3] <= h
    assert lay["btn"][0] > w // 2, "主按钮应靠右（视觉上是浮窗的动作出口）"


def test_layout_survives_tiny_window():
    """极端尺寸下也不能算出负高度（否则正文区画不出来）。"""
    lay = R.layout(120, 80, 96)
    for k in ("body", "btn"):
        l, t, r, b = lay[k]
        assert b > t, k


def test_layout_scales_with_dpi():
    a = R.layout(*R.scaled_size(96), 96)
    b = R.layout(*R.scaled_size(144), 144)
    assert b["btn"][2] - b["btn"][0] > a["btn"][2] - a["btn"][0]


# ══════ 命中测试 ══════
def test_hit_inside_and_outside():
    rect = (10, 10, 50, 50)
    assert R.hit(rect, 30, 30)
    assert not R.hit(rect, 200, 200)


def test_hit_has_padding():
    """边缘外 3px 仍算点中（20px 的小按钮要求精准戳中是坏交互）。"""
    rect = (10, 10, 50, 50)
    assert R.hit(rect, 7, 30)
    assert R.hit(rect, 53, 30)


def test_close_and_btn_hits_do_not_overlap():
    lay = R.layout(430, 300, 96)
    assert not R.hit(lay["close"], 300, 270)
    assert not R.hit(lay["btn"], 400, 15)


# ══════ 滚动夹紧 ══════
def test_clamp_scroll_no_scroll_when_content_fits():
    assert R.clamp_scroll(120, 100, 300) == 0


def test_clamp_scroll_upper_bound():
    assert R.clamp_scroll(9999, 1000, 300) == 700


def test_clamp_scroll_negative_to_zero():
    assert R.clamp_scroll(-50, 1000, 300) == 0


# ══════ 正文裁剪 ══════
def test_clip_text_short_untouched():
    assert R.clip_text("短回复") == "短回复"


def test_clip_text_long_truncated_with_hint():
    out = R.clip_text("字" * (R._MAX_CHARS + 500))
    assert len(out) < R._MAX_CHARS + 200
    assert "主界面" in out, "截断后要告诉用户去哪儿看全文"


def test_clip_text_empty():
    assert R.clip_text(None) == ""
    assert R.clip_text("   ") == ""


# ══════ 定位 ══════
def test_corner_rect_bottom_right_of_work_area():
    left, top, right, bottom = R.corner_rect((0, 0, 1920, 1040), (430, 300))
    assert right == 1920 - R._MARGIN
    assert bottom == 1040 - R._MARGIN
    assert right - left == 430 and bottom - top == 300


def test_corner_rect_never_negative_on_small_screen():
    left, top, right, bottom = R.corner_rect((0, 0, 300, 200), (430, 300))
    assert left >= 0 and top >= 0


def test_corner_rect_respects_taskbar_on_left():
    left, _t, right, _b = R.corner_rect((60, 0, 1920, 1040), (430, 300))
    assert left >= 60 and right <= 1920


# ══════ 状态机 / 对外入口 ══════
def test_show_rejects_empty_body():
    assert R.show("Fisheep", "") is False
    assert R.show("Fisheep", "   ") is False


def test_show_sets_content_and_deadline(monkeypatch):
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    try:
        assert R.show("Fisheep", "已整理好周报") is True
        with R._lock:
            cur = R._state["content"]
        assert cur["turns"] == [{"role": R.ROLE_AGENT, "text": "已整理好周报"}],             "v1.0.811：单条 msg 归一化成一段 agent（旧调用方不必改）"
        assert cur["deadline"] > 0
        assert R.pending_count() == 1
    finally:
        with R._lock:
            R._state["content"] = None


def test_show_resets_scroll(monkeypatch):
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    try:
        with R._lock:
            R._state["scroll"] = 500
        R.show("Fisheep", "新回复")
        with R._lock:
            assert R._state["scroll"] == 0
    finally:
        with R._lock:
            R._state["content"] = None


def test_show_replaces_previous(monkeypatch):
    """新回复覆盖旧的：浮窗是单条，不该像通知那样排队叠着。"""
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    try:
        R.show("Fisheep", "第一条")
        R.show("Fisheep", "第二条")
        with R._lock:
            assert R._state["content"]["turns"][-1]["text"] == "第二条"
    finally:
        with R._lock:
            R._state["content"] = None


def test_show_clips_long_body(monkeypatch):
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    try:
        R.show("Fisheep", "字" * (R._MAX_CHARS + 100))
        with R._lock:
            assert len(R._state["content"]["turns"][0]["text"]) <= R._MAX_CHARS + 200
    finally:
        with R._lock:
            R._state["content"] = None


def test_show_falls_back_when_thread_fails(monkeypatch):
    monkeypatch.setattr(R, "_ensure_thread", lambda: False)
    called = {}
    monkeypatch.setattr(R, "_fallback_bubble",
                        lambda t, m: called.setdefault("hit", (t, m)) and True)
    assert R.show("Fisheep", "降级也要通知") is False
    assert "hit" in called


def test_show_skips_on_non_windows(monkeypatch):
    monkeypatch.setattr(R.os, "name", "posix")
    assert R.show("Fisheep", "正文") is False


def test_hide_clears_content():
    with R._lock:
        R._state["content"] = {"title": "x", "turns": [{"role": "agent", "text": "y"}],
                               "deadline": 1e18}
        R._state["scroll"] = 300
    R.hide()
    assert R.pending_count() == 0
    with R._lock:
        assert R._state["scroll"] == 0


def test_on_open_main_wakes_then_hides_on_success(monkeypatch):
    """v1.0.824：先唤主窗、成功才收浮窗——失败时浮窗保留（内容不丢）。"""
    order = []
    monkeypatch.setattr(R, "hide", lambda: order.append("hide"))
    monkeypatch.setattr(R, "_wake_main", lambda: order.append("wake") or True)
    R._on_open_main()
    assert order == ["wake", "hide"], "唤起成功才收浮窗（主窗上不留残影）"


def test_on_open_main_keeps_popup_when_wake_fails(monkeypatch):
    """v1.0.824：主窗唤不起来时浮窗必须留在原地——原来先 hide 再唤，
    失败后用户两头落空（浮窗没了、主窗也没起来），回复内容直接丢失。"""
    order = []
    monkeypatch.setattr(R, "hide", lambda: order.append("hide"))
    monkeypatch.setattr(R, "_wake_main", lambda: order.append("wake") or False)
    R._on_open_main()
    assert order == ["wake"], "唤起失败不许 hide（浮窗保留，内容还在）"


# ══════ 绘制（打桩 DLL） ══════
class _FakeU(object):
    def __init__(self, drawn):
        self._drawn = drawn

    def __getattr__(self, name):
        def _f(*a, **k):
            if name == "DrawTextW":
                self._drawn.append(a[1])
            if name == "BeginPaint":
                return 77
            if name == "DrawIconEx":
                return 1
            return 1
        return _f


class _FakeG(object):
    def __getattr__(self, name):
        def _f(*a, **k):
            if name == "SaveDC":
                return 3
            return 1
        return _f


def _stub_win():
    R._win["font_brand"] = 1
    R._win["font_body"] = 2
    R._win["font_btn"] = 3
    R._win["brush_bg"] = 4
    R._win["brush_panel"] = 5
    R._win["brush_line"] = 6
    R._win["brush_btn"] = 7
    R._win["pen_line"] = 8
    R._win["colors"] = R.theme_colors(True)
    R._win["size"] = (430, 300)
    R._win["dpi"] = 96


def test_paint_draws_brand_body_and_button(monkeypatch):
    drawn = []
    monkeypatch.setattr(R, "_u32", lambda: (_FakeU(drawn), _FakeG()))
    _stub_win()
    with R._lock:
        R._state["content"] = {"title": "x", "deadline": 1e18,
                               "turns": [{"role": "agent", "text": "回复正文ABC"}]}
    try:
        R._paint(1)
    finally:
        with R._lock:
            R._state["content"] = None
    assert R.brand_text() in drawn, "品牌字标必须画出来（与另外两条小窗同语言）"
    assert "回复正文ABC" in drawn
    assert R.BTN_TEXT in drawn, "「打开主界面」按钮必须画出来"
    assert R.CLOSE_TEXT in drawn, "关闭按钮必须画出来"


def test_paint_restores_clip_before_button(monkeypatch):
    """裁剪区是 DC 状态：正文裁完必须还原，否则按钮被一起裁掉（v1.0.810 实测坑）。"""
    calls = []

    class _G(_FakeG):
        def __getattr__(self, name):
            def _f(*a, **k):
                if name in ("SaveDC", "RestoreDC", "IntersectClipRect"):
                    calls.append(name)
                if name == "SaveDC":
                    return 3
                return 1
            return _f

    monkeypatch.setattr(R, "_u32", lambda: (_FakeU([]), _G()))
    _stub_win()
    with R._lock:
        R._state["content"] = {"title": "x", "deadline": 1e18,
                               "turns": [{"role": "agent", "text": "正文"}]}
    try:
        R._paint(1)
    finally:
        with R._lock:
            R._state["content"] = None
    assert "SaveDC" in calls and "RestoreDC" in calls
    assert calls.index("RestoreDC") > calls.index("IntersectClipRect")


def test_paint_survives_no_content(monkeypatch):
    drawn = []
    monkeypatch.setattr(R, "_u32", lambda: (_FakeU(drawn), _FakeG()))
    _stub_win()
    with R._lock:
        R._state["content"] = None
    R._paint(1)      # 不该抛
    assert R.brand_text() in drawn


# ══════ 路由 / 前端对接 ══════
def test_route_exists_and_never_500():
    src = open(os.path.join(ROOT, "routes", "b_desktop.py"), encoding="utf-8").read()
    assert '@bp.route("/reply-popup", methods=["POST"])' in src
    body = src[src.index('@bp.route("/reply-popup"'):]
    body = body[:body.index("@bp.route(\"/onboarding\"")]
    assert "reply_popup.show(" in body
    assert '"ok": True' in body, "旁路通道永远返回 200"


def test_frontend_posts_reply_body():
    src = open(os.path.join(ROOT, "js", "12-init.js"), encoding="utf-8").read()
    assert '"/api/reply-popup"' in src
    assert "__qiLastAgentText" in src and "__qiPlainText" in src


def test_frontend_bridge_declares_new_symbols():
    src = open(os.path.join(ROOT, "js", "12-init.js"), encoding="utf-8").read()
    bridge = src[src.index("export {"):]
    for name in ("__qiLastAgentText", "__qiPlainText"):
        assert name in bridge, "%s 必须在 ESM 桥接里登记" % name


def test_plain_text_strips_markdown():
    src = open(os.path.join(ROOT, "js", "12-init.js"), encoding="utf-8").read()
    body = src[src.index("function __qiPlainText"):]
    body = body[:body.index("// 把一句话派出去")]
    for pat in ("```", "\\*\\*", "^#{1,6}"):
        assert pat in body, "markdown 记号要清掉（浮窗是纯文本绘制）：%s" % pat


# ══════ 主题切换联动 ══════
def test_config_dark_mode_notifies_reply_popup():
    # config 域（_mutate_ui 的 dark_mode 分支）仍在 b_admin——v1.0.832 拆分只迁 desktop 路由
    src = open(os.path.join(ROOT, "routes", "b_admin.py"), encoding="utf-8").read()
    head = src[src.index('if "dark_mode" in data'):]
    head = head[:head.index('if "quick_input" in data or')]
    assert "reply_popup" in head, "切主题时回复浮窗也要换色"


def test_no_bare_except_pass_in_module():
    """裸 except-pass 是棘轮项：本模块所有异常都要落日志。"""
    src = open(os.path.join(ROOT, "desktop", "reply_popup.py"), encoding="utf-8").read()
    assert "except Exception:\n        pass" not in src
    assert src.count("except Exception as e:") >= 15


# ══════════════════════════════════════════════════════════════════════
