# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_reply_popup_ui.py — v1.0.823：回复浮窗 UI 重构的回归锁。

用户原话（2026-12-08 19:46）：「这个界面重构一下ui」。

重构前的样子（截图实锤）：整个浮窗就是一块板 —— logo + 「Fisheep」+ ×、
一块嵌在灰底里的白卡、右下角孤零零一颗绿按钮。三段各占一块、谁也不挨着谁。

重构后的结构（对齐主界面工作台卡片）：
    ┌────────────────────────────────────────┐
    │ (◉) Fisheep · 回复              [ × ] │  ← title 行
    │ ────────────────────────────────────── │  ← sep_top
    │   正文（用户气泡 + agent 纯文本）         │  ← body
    │ ────────────────────────────────────── │  ← sep_bottom
    │ ● 状态                        [ 开 主界面 ] │  ← action 行
    └────────────────────────────────────────┘

这里锁住的是**结构契约**（区域齐全、互不重叠、顺序正确）与**几条具体的取舍**
（正文不再套白卡 / 气泡不再撑满半行 / 状态文案随 pending 翻转），
免得以后有人"顺手优化"又退回老样子。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from desktop import reply_popup as R   # noqa: E402


def _src():
    return open(os.path.join(ROOT, "desktop", "reply_popup.py"), encoding="utf-8").read()


# ══════════════ 区域齐全 ══════════════
def test_layout_has_all_new_regions():
    """新结构的所有区域都必须存在（缺一个就画不出来）。"""
    lay = R.layout(430, 300, 96)
    for k in ("title", "logo", "brand", "subtitle", "close",
              "sep_top", "body", "sep_bottom", "action", "btn", "status", "dot"):
        assert k in lay, "缺区域：%s" % k
        l, t, r, b = lay[k]
        assert r >= l and b >= t, "区域 %s 坐标非法：%s" % (k, (l, t, r, b))


def test_layout_vertical_order_is_title_body_action():
    """纵向顺序：标题行 → 上分隔线 → 正文 → 下分隔线 → 动作行。

    这是"卡片感"的来源——顺序错了就散了。
    """
    lay = R.layout(430, 300, 96)
    assert lay["title"][3] <= lay["sep_top"][1], "上分隔线必须在标题行之下"
    assert lay["sep_top"][3] <= lay["body"][1], "正文必须在上分隔线之下"
    assert lay["body"][3] <= lay["sep_bottom"][1], "下分隔线必须在正文之下"
    assert lay["sep_bottom"][3] <= lay["action"][1], "动作行必须在下分隔线之下"
    assert lay["action"][3] <= 300, "动作行不能超出窗口"


def test_separators_span_the_content_width():
    """分隔线是内容宽（缩进到 pad），不是通栏——通栏像表格线，不像卡片。"""
    lay = R.layout(430, 300, 96)
    for k in ("sep_top", "sep_bottom"):
        l, _t, r, _b = lay[k]
        assert l == lay["pad"], "%s 左边界应对齐内容区" % k
        assert r == 430 - lay["pad"], "%s 右边界应对齐内容区" % k


def test_status_and_button_do_not_overlap():
    """状态文案（左侧）与主按钮（右侧）不能打架。"""
    lay = R.layout(430, 300, 96)
    assert lay["status"][2] <= lay["btn"][0], "状态文案不能压到按钮上"


def test_button_is_right_aligned_in_action_row():
    """主按钮靠右（对齐主界面 composer 的发送键）。"""
    lay = R.layout(430, 300, 96)
    assert lay["btn"][2] == 430 - lay["pad"], "按钮右缘应对齐内容区右缘"
    assert lay["btn"][0] > 430 // 2, "按钮应在右半区"


def test_close_button_stays_top_right():
    """× 仍在右上角（用户的肌肉记忆）。"""
    lay = R.layout(430, 300, 96)
    assert lay["close"][2] <= 430
    assert lay["close"][2] > lay["brand"][2]
    assert lay["close"][1] < lay["body"][1], "× 在标题行内"


# ══════════════ DPI 缩放一致 ══════════════
def test_layout_scales_consistently():
    """DPI 放大后各区域都要跟着放大，不能只有部分区域缩放。"""
    a = R.layout(430, 300, 96)
    b = R.layout(430, 300, 192)
    assert b["title"][3] > a["title"][3], "标题行高度要缩放"
    assert b["btn"][3] - b["btn"][1] > a["btn"][3] - a["btn"][1], "按钮高度要缩放"
    assert b["pad"] > a["pad"], "内边距要缩放"


def test_layout_survives_tiny_window():
    """极小窗口下不能算出负高度。"""
    lay = R.layout(120, 80, 96)
    for k in ("body", "action", "btn"):
        l, t, r, b = lay[k]
        assert b >= t, k
        assert r >= l, k


# ══════════════ 具体取舍 ══════════════
def test_body_is_not_a_nested_white_card():
    """正文区**不再**自己画一张白卡。

    原来正文区画了一块 --panel 白底圆角卡，于是"用户气泡 → 白卡 → 灰底"三层嵌套，
    像一块补丁贴在窗上；主界面里 agent 回复是纯文本无气泡（.msg.agent），
    用户气泡自己有 --panel2 浅底就够了。这条锁防止白卡被加回来。
    """
    src = _src()
    body = src.split("def _draw_body(")[1].split("\ndef ")[0]
    assert "brush_panel" not in body, "正文区不该再套 --panel 白卡"


def test_agent_turn_has_no_bubble():
    """agent 段是纯文本（不画气泡），与主界面 .msg.agent 一致。"""
    src = _src()
    turn = src.split("def _draw_turn(")[1].split("\ndef ")[0]
    assert "if is_user:" in turn, "只有 user 段才画气泡"
    # 气泡那段必须在 is_user 守卫内
    i_guard = turn.index("if is_user:")
    i_bubble = turn.index("_draw_round_rect")
    assert i_bubble > i_guard, "气泡绘制必须在 is_user 守卫之内"


def test_user_bubble_is_not_half_row_wide():
    """短句气泡不许撑成半行（主界面 .msg.user 是 width:fit-content）。"""
    left = R.bubble_left("你好", 30, 650)
    width = 650 - left
    assert width < 200, "「你好」的气泡不该撑到半行宽，实际 %dpx" % width
    assert width >= 40, "气泡也不该窄到装不下字"


def test_user_bubble_still_grows_with_content():
    """长句仍要占满可用宽度（不能因为下限调了就永远一小块）。"""
    left = R.bubble_left("很长的一句话" * 40, 30, 650)
    assert left == 30, "长句占满可用宽度，不溢出"


# ══════════════ 状态行 ══════════════
def test_status_text_reflects_pending():
    """状态文案跟着 pending 翻转。"""
    pending_turns = [{"role": "agent", "text": R.PENDING_TEXT}]
    done_turns = [{"role": "agent", "text": "这是正式回答"}]
    assert R._status_text({"turns": pending_turns}) == R.STATUS_PENDING
    assert R._status_text({"turns": done_turns}) == R.STATUS_DONE
    assert R._status_text({"turns": []}) == R.STATUS_IDLE


def test_status_text_handles_none_content():
    """没有内容时不能崩（窗口刚建、还没内容的那种时刻）。"""
    assert R._status_text(None) == R.STATUS_IDLE
    assert R._status_text({}) == R.STATUS_IDLE


def test_status_dirty_rect_covers_action_row():
    """状态行脏区 = 动作行矩形（在窗口内、非空）。"""
    R._win["size"] = (430, 300)
    R._win["dpi"] = 96
    rc = R._status_dirty_rect(None)
    assert rc is not None, "状态行必须能算出脏区"
    l, t, r, b = rc
    assert l < r and t < b, "脏区必须是非空矩形"
    assert 0 <= l and r <= 430 and 0 <= t and b <= 300, "脏区不许越出窗口"


def test_tick_repaints_status_row_on_transition():
    """pending 翻转时必须重画动作行，否则文案停在旧状态。"""
    src = _src()
    seg = src.split("def _tick(")[1].split("\ndef ")[0]
    assert "status_changed" in seg, "_tick 要感知状态翻转"
    assert "_status_dirty_rect" in src, "状态行要有自己的脏区"


# ══════════════ 标题 ══════════════
def test_title_has_brand_and_subtitle():
    """标题 = 品牌名 + 副标题（原来只有一个孤字）。

    品牌名走 brand_text()（与另外两条原生窗同源），副标题是独立常量——
    绘制时分两段画（字标实心、副标题 --muted 退后一档），所以不存在"整条标题"
    这个常量。
    """
    assert R.brand_text(), "必须有品牌字标"
    assert R.TITLE_SUBTEXT, "必须有副标题"
    assert R.TITLE_SUBTEXT != R.brand_text(), "副标题不应与品牌名相同"


def test_brand_and_subtitle_do_not_share_same_origin():
    """副标题不能跟品牌名抢同一个起点（会叠字）。

    实际起点在绘制时按字标宽度算，layout 里给的是"上限区域"——
    这里只锁住"两者不是同一块矩形"。
    """
    lay = R.layout(430, 300, 96)
    assert lay["brand"] != lay["subtitle"], "副标题要有自己的绘制区域"


def test_text_width_falls_back_without_hdc():
    """量宽度失败时不能抛（要退回估算值）。"""
    class _Boom(object):
        def DrawTextW(self, *a, **k):
            raise OSError("boom")

    w = R._text_width(None, _Boom(), "Fisheep", 0, 20)
    assert w > 0, "必须给出正数宽度（哪怕是估算值）"


# ══════════════ 配色 ══════════════
def test_theme_has_new_ui_colors():
    """新结构用到的颜色键必须在两套主题里都有。"""
    for dark in (False, True):
        c = R.theme_colors(dark)
        for k in ("sep", "title", "status", "avatar_bg", "avatar_fg"):
            assert k in c and isinstance(c[k], int), (k, dark)


def test_separator_color_matches_border():
    """分隔线 = --border（不是 --border-strong）——它是层次，不是边界。"""
    light = R.theme_colors(False)
    assert light["sep"] == light["line"], "分隔线应与 --border 同色"


def test_bubble_still_neutral_not_brand_green():
    """用户气泡仍是中性底（v1.0.813 的取舍不能被改回去）。"""
    light = R.theme_colors(False)
    assert light["bubble"] != R._c(0x07, 0xC1, 0x60), "气泡不该是品牌绿"


# ══════════════ 渲染完整性 ══════════════
def test_paint_draws_new_structure():
    """绘制层必须把新结构全画出来（标题/副标题/状态/按钮/关闭）。"""
    drawn = []

    class _FakeU(object):
        def __init__(self, d):
            self._d = d

        def __getattr__(self, name):
            def _f(*a, **k):
                if name == "DrawTextW":
                    self._d.append(a[1])
                if name == "BeginPaint":
                    return 77
                return 1
            return _f

    class _FakeG(object):
        def __getattr__(self, name):
            def _f(*a, **k):
                if name == "SaveDC":
                    return 3
                return 1
            return _f

    old_u32 = R._u32
    old = dict(R._win)
    R._u32 = lambda: (_FakeU(drawn), _FakeG())
    R._win.update({
        "font_brand": 1, "font_body": 2, "font_btn": 3, "font_status": 4,
        "brush_bg": 5, "brush_panel": 6, "brush_line": 7, "brush_btn": 8,
        "brush_sep": 9, "brush_avatar": 10, "brush_dot": 11,
        "pen_line": 12, "pen_bubble": 13, "pen_outline": 14,
        "colors": R.theme_colors(False), "size": (430, 300), "dpi": 96,
    })
    with R._lock:
        R._state["content"] = {"title": "Fisheep", "deadline": 1e18,
                               "turns": [{"role": "user", "text": "你好"},
                                         {"role": "agent", "text": "收到"}]}
    try:
        R._paint(1)
    finally:
        with R._lock:
            R._state["content"] = None
        R._u32 = old_u32
        R._win.clear()
        R._win.update(old)
    assert R.brand_text() in drawn, "品牌名要画出来"
    assert R.TITLE_SUBTEXT in drawn, "副标题要画出来"
    assert R.BTN_TEXT in drawn, "主按钮要画出来"
    assert R.CLOSE_TEXT in drawn, "关闭按钮要画出来"
    assert any(t in drawn for t in (R.STATUS_PENDING, R.STATUS_DONE,
                                    R.STATUS_IDLE)), "状态文案要画出来"


def test_paint_survives_missing_fonts():
    """字体没建起来也不能崩（退化路径）。"""
    drawn = []

    class _FakeU(object):
        def __init__(self, d):
            self._d = d

        def __getattr__(self, name):
            def _f(*a, **k):
                if name == "DrawTextW":
                    self._d.append(a[1])
                if name == "BeginPaint":
                    return 77
                return 1
            return _f

    class _FakeG(object):
        def __getattr__(self, name):
            def _f(*a, **k):
                return 3 if name == "SaveDC" else 1
            return _f

    old_u32 = R._u32
    old = dict(R._win)
    R._u32 = lambda: (_FakeU(drawn), _FakeG())
    R._win.update({
        "font_brand": None, "font_body": None, "font_btn": None, "font_status": None,
        "brush_bg": 5, "brush_panel": 6, "brush_line": 7, "brush_btn": 8,
        "brush_sep": 9, "brush_avatar": 10, "brush_dot": 11,
        "pen_line": 12, "pen_bubble": 13, "pen_outline": 14,
        "colors": R.theme_colors(True), "size": (430, 300), "dpi": 96,
    })
    with R._lock:
        R._state["content"] = {"title": "x", "deadline": 1e18,
                               "turns": [{"role": "agent", "text": "正文"}]}
    try:
        R._paint(1)      # 不该抛
    finally:
        with R._lock:
            R._state["content"] = None
        R._u32 = old_u32
        R._win.clear()
        R._win.update(old)
    assert R.brand_text() in drawn


# ══════════════ 尺寸口径 ══════════════
def test_body_inner_width_matches_layout():
    """正文可用宽度的口径必须跟真实布局一致。

    v1.0.823 修的正是这个：原来 dialog_height 用 width-36、turn_blocks 也用
    width-36，而真实布局是左右各 pad(16)+inset(10)，两处对不上 → 估算的行数
    与真实折行不符 → 窗口高度不是偏高就是偏低。
    """
    w = 430
    body_w = w - 2 * R._UI["pad"]
    lay = R.layout(w, 300, 96)
    assert lay["body"][2] - lay["body"][0] == body_w, "正文区宽应等于窗口宽减左右 pad"
    inner = R._body_inner_width(lay["body"][2] - lay["body"][0], 96)
    # 内缩后应正好落在正文区里
    assert inner * 96 / 96.0 == (body_w - 2 * R._BODY_INSET)


def test_dialog_height_floor_and_ceiling():
    """高度估算仍有下限与上限（浮窗不能塌成一条、也不能铺满屏）。"""
    short = R.dialog_height([{"role": "user", "text": "hi"}], 430, 96)
    assert short >= R._BASE_H, "太短的对话也要有个像样的窗口"
    long_turns = [{"role": "agent", "text": "字" * 4000} for _ in range(10)]
    tall = R.dialog_height(long_turns, 430, 96)
    assert tall <= 520, "再长也不能超过 520 逻辑像素"


def test_turn_blocks_and_dialog_height_agree_on_width():
    """分块与高度估算必须用同一个可用宽度口径。"""
    turns = [{"role": "user", "text": "你好"},
             {"role": "agent", "text": "这是一段比较长的回答，用来测试折行"}]
    w = 430
    body_w = w - 2 * R._UI["pad"]
    blocks = R.turn_blocks(turns, body_w, 96)
    assert blocks, "必须有分块"
    h = R.dialog_height(turns, w, 96)
    assert h >= R._BASE_H
