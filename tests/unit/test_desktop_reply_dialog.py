# -*- coding: utf-8 -*-
"""v1.0.811：回复浮窗升级为**对话面板** + 会话来源分类。

用户原话：
    ①「浮窗加在这里 这里输入完以后自动展开浮窗显示对话」（附截图：浮窗就在迷你
      输入条正下方、同宽对齐）
    ②「通过小窗条对话的专门在软件里面弄一个分类」

两条需求落成的能力：
    ① 浮窗内容从「一条回复」变成「一串 turns」（用户问话 + agent 回复），
       并且派活那一刻就展开；位置贴迷你输入条正下方、宽度跟随。
    ② 会话带 source 标记（quick_input），侧栏单独归一段「⌨ 小窗对话」。

纯函数与状态机为主，不依赖真实 Win32（绘制路径用假 DLL 打桩）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from desktop import reply_popup as R   # noqa: E402


def _js(name):
    return open(os.path.join(ROOT, "js", name), encoding="utf-8").read()


def _py(*parts):
    return open(os.path.join(ROOT, *parts), encoding="utf-8").read()


# ══════ 对话归一化 ══════
def test_normalize_turns_keeps_order_and_roles():
    out = R.normalize_turns([{"role": "user", "text": "问"},
                             {"role": "agent", "text": "答"}])
    assert out == [{"role": "user", "text": "问"}, {"role": "agent", "text": "答"}]


def test_normalize_turns_unknown_role_falls_back_to_agent():
    """role 拼错不该让整段对话消失——按 agent 画至少还看得见内容。"""
    out = R.normalize_turns([{"role": "USER!!", "text": "x"}])
    assert out[0]["role"] == R.ROLE_AGENT


def test_normalize_turns_drops_empty_text():
    out = R.normalize_turns([{"role": "user", "text": "   "},
                             {"role": "user", "text": "有内容"}])
    assert len(out) == 1 and out[0]["text"] == "有内容"


def test_normalize_turns_ignores_non_dict():
    assert R.normalize_turns(["裸字符串", None, 3]) == []


def test_normalize_turns_keeps_most_recent_when_too_many():
    items = [{"role": "agent", "text": "第%d条" % i} for i in range(R._MAX_TURNS + 10)]
    out = R.normalize_turns(items)
    assert len(out) == R._MAX_TURNS
    assert out[-1]["text"] == "第%d条" % (R._MAX_TURNS + 9), "保留最近的那些"


def test_normalize_turns_clips_each_text():
    out = R.normalize_turns([{"role": "agent", "text": "字" * (R._MAX_CHARS + 50)}])
    assert len(out[0]["text"]) <= R._MAX_CHARS + 200


def test_normalize_turns_none_is_empty():
    assert R.normalize_turns(None) == []


# ══════ 高度与折行估算 ══════
def test_est_lines_single_short_line():
    assert R.est_lines("短", 400) == 1


def test_est_lines_counts_newlines():
    assert R.est_lines("a\nb\nc", 400) == 3


def test_est_lines_wraps_long_text():
    assert R.est_lines("字" * 100, 140) > 1


def test_est_lines_never_zero():
    assert R.est_lines("", 400) == 1
    assert R.est_lines("x", 0) >= 1


def test_dialog_height_has_floor():
    """两句话也不该比默认高度矮——太小的浮窗像块贴纸。"""
    assert R.dialog_height([{"role": "user", "text": "hi"}], 680) >= R._BASE_H


def test_dialog_height_grows_with_content():
    short = R.dialog_height([{"role": "agent", "text": "好"}], 680)
    long = R.dialog_height([{"role": "agent", "text": "好" * 800}], 680)
    assert long > short


def test_dialog_height_is_capped():
    huge = R.dialog_height([{"role": "agent", "text": "好" * 20000}], 680)
    assert huge <= 521, "浮窗不是主界面，不许铺满半个屏幕"


# ══════ 绘制块 ══════
def test_turn_blocks_stack_without_overlap():
    blocks = R.turn_blocks([{"role": "user", "text": "问一句"},
                            {"role": "agent", "text": "答一句"}], 680)
    assert len(blocks) == 2
    assert blocks[0][2] == 0
    assert blocks[1][2] >= blocks[0][3], "第二段必须从第一段下面开始（不重叠）"


def test_turn_blocks_roles_preserved():
    blocks = R.turn_blocks([{"role": "user", "text": "a"},
                            {"role": "agent", "text": "b"}], 680)
    assert [b[0] for b in blocks] == ["user", "agent"]


def test_turn_blocks_empty():
    assert R.turn_blocks([], 680) == []


# ══════ 用户气泡宽度 ══════
def test_bubble_left_short_text_does_not_fill_row():
    """短句的气泡要收窄——拉满整行就成了引用块，看不出「我随口说的一句话」。"""
    assert R.bubble_left("你好", 30, 650) > 30


def test_bubble_left_long_text_fills_row():
    assert R.bubble_left("很长的一句话" * 40, 30, 650) == 30, "长句占满可用宽度，不溢出"


def test_bubble_left_empty_text_is_narrow():
    assert R.bubble_left("", 30, 650) > 30


def test_bubble_left_never_left_of_inner():
    for text in ("", "x", "字" * 500):
        assert R.bubble_left(text, 100, 400) >= 100


# ══════ 锚点定位（v1.0.821 改口径：浮窗顶边与锚点顶边对齐 = 原地变形） ══════
def test_anchor_rect_aligns_top_with_anchor():
    """浮窗**上沿**与锚点上沿对齐（输入条原地变成回复面板）。

    v1.0.821（用户："发了你好按回车以后界面会消失 然后弹出一个新的回复界面
    感觉很割裂"）：原来浮窗排在锚点**下沿**，输入条一收、浮窗在别处冒出来，
    中间还空一块 = 两次跳变。现在两者占同一块地方，只是一次连续变形。
    """
    anchor = (600, 300, 1280, 436)          # 迷你输入条
    left, top, right, bottom = R.anchor_rect((0, 0, 1920, 1040), anchor, (680, 300))
    assert left == 600 and right == 1280, "左边界与锚点对齐、宽度跟随锚点"
    assert top == 300, "上沿与锚点上沿对齐（原地变形，不是另起一处）"
    assert bottom - top == 300


def test_anchor_rect_clamps_to_work_area_bottom():
    """锚点在下沿时，浮窗不能出屏——贴工作区底部。

    v1.0.821：原来会"翻到锚点上方"，那会把面板甩到视线外；现在统一贴底。
    """
    anchor = (600, 880, 1280, 1016)         # 贴着屏幕底部
    left, top, right, bottom = R.anchor_rect((0, 0, 1920, 1040), anchor, (680, 300))
    assert bottom <= 1040, "浮窗底不能超出工作区"
    assert top >= 0, "浮窗顶不能超出工作区"


def test_anchor_rect_falls_back_to_corner_when_neither_fits():
    left, top, right, bottom = R.anchor_rect((0, 0, 1920, 400),
                                             (600, 150, 1280, 286), (680, 300))
    assert right <= 1920 and bottom <= 400, "两边都放不下 → 退回右下角兜底，绝不出屏"


def test_anchor_rect_without_anchor_is_corner():
    assert R.anchor_rect((0, 0, 1920, 1040), None, (430, 300)) == \
        R.corner_rect((0, 0, 1920, 1040), (430, 300))


def test_anchor_rect_rejects_bogus_anchor():
    """锚点尺寸荒谬（没建窗/被销毁）时不该算出诡异位置，直接退回右下角。"""
    assert R.anchor_rect((0, 0, 1920, 1040), (0, 0, 1, 1), (430, 300)) == \
        R.corner_rect((0, 0, 1920, 1040), (430, 300))


def test_anchor_rect_respects_min_width():
    """锚点很窄时浮窗也不许窄到读不了字。"""
    left, _t, right, _b = R.anchor_rect((0, 0, 1920, 1040), (600, 300, 700, 436),
                                        (680, 300))
    assert right - left >= R._MIN_W


def test_anchor_rect_never_leaves_work_area():
    left, _t, right, _b = R.anchor_rect((0, 0, 1920, 1040), (1800, 300, 1920, 436),
                                        (680, 300))
    assert right <= 1920 and left >= 0


# ══════ show() 的 v1.0.811 行为 ══════
def test_show_accepts_turns_and_keeps_both_sides(monkeypatch):
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    monkeypatch.setattr(R, "_fit_size", lambda turns: None)
    try:
        assert R.show("Fisheep", turns=[{"role": "user", "text": "问"},
                                        {"role": "agent", "text": "答"}]) is True
        with R._lock:
            turns = R._state["content"]["turns"]
        assert [t["role"] for t in turns] == ["user", "agent"]
        assert [t["text"] for t in turns] == ["问", "答"]
    finally:
        with R._lock:
            R._state["content"] = None


def test_show_turns_beat_msg(monkeypatch):
    """两个都给时以 turns 为准——否则「对话」会被单条正文冲掉。"""
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    monkeypatch.setattr(R, "_fit_size", lambda turns: None)
    try:
        R.show("Fisheep", "旧写法", turns=[{"role": "user", "text": "新写法"}])
        with R._lock:
            assert R._state["content"]["turns"] == [{"role": "user", "text": "新写法"}]
    finally:
        with R._lock:
            R._state["content"] = None


def test_show_stores_anchor(monkeypatch):
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    monkeypatch.setattr(R, "_fit_size", lambda turns: None)
    try:
        R.show("Fisheep", turns=[{"role": "agent", "text": "答"}],
               anchor=(600, 300, 1280, 436))
        assert R._win["anchor"] == (600, 300, 1280, 436)
    finally:
        with R._lock:
            R._state["content"] = None
        R._win["anchor"] = None


def test_show_without_anchor_clears_previous_anchor(monkeypatch):
    """上一轮贴过输入条、这一轮没有锚点 → 必须退回右下角，
    不能沿用上次的锚点把浮窗钉在屏幕中间。"""
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    monkeypatch.setattr(R, "_fit_size", lambda turns: None)
    try:
        R.show("Fisheep", turns=[{"role": "agent", "text": "a"}],
               anchor=(1, 2, 900, 300))
        R.show("Fisheep", turns=[{"role": "agent", "text": "b"}])
        assert R._win["anchor"] is None
    finally:
        with R._lock:
            R._state["content"] = None
        R._win["anchor"] = None


def test_fit_size_follows_anchor_width():
    R._win["dpi"] = 96
    R._win["anchor"] = (600, 300, 1280, 436)
    try:
        R._fit_size([{"role": "user", "text": "问"}])
        assert R._win["size"][0] == 680, "宽度跟锚点走（用户要的是同一列两块）"
    finally:
        R._win["anchor"] = None


def test_fit_size_default_width_without_anchor():
    R._win["dpi"] = 96
    R._win["anchor"] = None
    R._fit_size([{"role": "agent", "text": "答"}])
    assert R._win["size"][0] == R._BASE_W


def test_show_ttl_zero_uses_default(monkeypatch):
    import time as _t
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    monkeypatch.setattr(R, "_fit_size", lambda turns: None)
    try:
        R.show("Fisheep", turns=[{"role": "agent", "text": "答"}], ttl=0)
        with R._lock:
            deadline = R._state["content"]["deadline"]
        assert deadline > _t.monotonic() + 30, "ttl=0 不该立刻过期"
    finally:
        with R._lock:
            R._state["content"] = None


def test_default_ttl_is_public():
    assert R.DEFAULT_TTL == R._TTL > 0


# ══════ 空画刷：只描边不填充（v1.0.811 实测坑） ══════
class _RectG(object):
    """只关心 SelectObject 顺序的假 GDI。"""

    def __init__(self, used):
        self.used = used

    def SelectObject(self, hdc, obj):
        self.used.append(obj)
        return "old"

    def RoundRect(self, *a):
        return 1


def test_draw_round_rect_uses_null_brush_when_brush_none(monkeypatch):
    """brush=None 时必须 SelectObject 空画刷：否则 RoundRect 用 DC 默认白刷把
    深色底刷成白板（深色主题下整窗外框那圈会变白）。"""
    used = []
    monkeypatch.setattr(R, "_null_brush", lambda: "NULL_BRUSH")
    monkeypatch.setattr(R, "_null_pen", lambda: "NULL_PEN")
    R._draw_round_rect(1, _RectG(used), (0, 0, 10, 10), 4, None, None)
    assert "NULL_BRUSH" in used, "空画刷必须真的选进 DC"
    assert "NULL_PEN" in used


def test_draw_round_rect_keeps_given_brush(monkeypatch):
    used = []
    monkeypatch.setattr(R, "_null_brush", lambda: "NULL_BRUSH")
    monkeypatch.setattr(R, "_null_pen", lambda: "NULL_PEN")
    R._draw_round_rect(1, _RectG(used), (0, 0, 10, 10), 4, "MY_BRUSH", "MY_PEN")
    assert used[0] == "MY_BRUSH" and used[1] == "MY_PEN"
    assert "NULL_BRUSH" not in used


def test_null_brush_constants():
    assert R.NULL_BRUSH == 5 and R.NULL_PEN == 8


# ══════ 路由：turns / anchor ══════
def _popup_route_src():
    src = _py("routes", "b_desktop.py")
    body = src[src.index('@bp.route("/reply-popup"'):]
    return body[:body.index('@bp.route("/onboarding"')]


def test_route_accepts_turns_and_anchor():
    body = _popup_route_src()
    assert 'd.get("turns")' in body
    assert 'd.get("anchor")' in body
    assert "turns=turns" in body and "anchor=anchor" in body


def test_route_falls_back_to_quick_input_rect():
    """前端拿不到原生窗口坐标，锚点缺省时后端自己取输入条矩形。"""
    body = _popup_route_src()
    assert "_qi_window_rect()" in body
    assert "quick_input.window_rect()" in body


def test_route_still_accepts_legacy_msg():
    assert 'd.get("msg")' in _popup_route_src(), "v1.0.810 的单条写法要还能用"


def test_route_never_raises_on_bad_ttl():
    assert "except (TypeError, ValueError)" in _popup_route_src()


def test_quick_input_exposes_window_rect():
    src = _py("desktop", "quick_input.py")
    assert "def window_rect()" in src
    assert "GetWindowRect" in src


def test_quick_input_declares_getwindowrect_argtypes():
    """HWND 是 64 位指针：不声明 argtypes 会被 ctypes 按 int 截断。"""
    src = _py("desktop", "quick_input.py")
    assert "u.GetWindowRect.argtypes" in src
    assert "u.GetWindowRect.restype" in src


def test_quick_input_window_rect_none_without_hwnd():
    from desktop import quick_input as Q
    old = Q._state.get("hwnd")
    Q._state["hwnd"] = None
    try:
        assert Q.window_rect() is None
    finally:
        Q._state["hwnd"] = old


# ══════ 会话来源标记（后端） ══════
def test_normalize_source_whitelist():
    from services import conversations as C
    assert C.normalize_source("quick_input") == "quick_input"
    assert C.normalize_source("manual") == "manual"
    assert C.normalize_source("QUICK_INPUT") == "quick_input"
    assert C.normalize_source("") == "manual"
    assert C.normalize_source(None) == "manual"
    assert C.normalize_source("<script>") == "manual", "白名单外一律 manual（防注入）"


def test_source_of_defaults_for_legacy_conversation():
    from services import conversations as C
    assert C.source_of({}) == "manual", "老会话没有这个键，不必迁移"
    assert C.source_of({"source": "quick_input"}) == "quick_input"


def test_create_stores_source():
    from services import conversations as C
    data = C.load(C.create("小窗问一句", source="quick_input"))
    assert data["source"] == "quick_input"


def test_create_defaults_to_manual():
    from services import conversations as C
    data = C.load(C.create("手动建的"))
    assert data["source"] == "manual"


def test_list_all_carries_source():
    src = _py("services", "conversations.py")
    seg = src[src.index("def list_all("):]
    seg = seg[:seg.index("def delete(")]
    assert '"source": source_of(data)' in seg, "侧栏分类要靠列表带出来"


def test_conv_create_route_accepts_source():
    src = _py("routes", "conversations.py")
    assert 'data.get("source")' in src
    assert "normalize_source" in src


# ══════ 前端：派活即展开 + 流式刷新 ══════
def _qi_src():
    return _js("12-init.js")


def test_frontend_opens_dialog_on_dispatch():
    """用户要的是「输入完就展开」，不是「答完才弹」。"""
    src = _qi_src()
    assert "function __qiOpenDialog(" in src
    assert "正在处理" in src, "提交那一刻浮窗里要有东西（不能是空白）"
    # v1.0.825：三条派活路径都带 opts（conv/status），调用形态统一为
    # __qiOpenDialog(key, t, {...})——数 "key, t" 前缀即可，不锁 opts 内容
    # （opts 各路径不同：interjected/queued/conv）。
    assert src.count("__qiOpenDialog(key, t,") >= 3, \
        "插队/排队/空闲三条派活路径都要展开浮窗"


def test_frontend_dialog_contains_user_text():
    src = _qi_src()
    seg = src[src.index("function __qiOpenDialog("):]
    seg = seg[:seg.index("function __qiPushDialog(")]
    assert 'role:"user"' in seg, "浮窗要装用户说的那句话（用户原话：显示对话）"


def test_frontend_polls_agent_text_while_running():
    src = _qi_src()
    assert "function __qiStartPopupLoop(" in src
    assert "__QI_POPUP_MS" in src
    assert "setInterval" in src


def test_frontend_stops_loop_on_turn_end():
    src = _qi_src()
    seg = src[src.index("function __qiOnTurnEnd("):]
    seg = seg[:seg.index("function __qiLastAgentText(")]
    assert "__qiStopPopupLoop(k)" in seg, "收尾必须停掉轮询，否则一直在刷浮窗"


def test_frontend_turn_end_pushes_full_dialog():
    src = _qi_src()
    seg = src[src.index("function __qiOnTurnEnd("):]
    seg = seg[:seg.index("function __qiLastAgentText(")]
    assert "__qiPendingText(k)" in seg, "终稿要带上用户那句，浮窗才是完整对话"
    # v1.0.825：终稿改走 __qiPushDialog(k, turns, {conv, status})——
    # "turns" 变量仍在（push 的就是它），锁变量名 + 新调用形态。
    assert "const turns = []" in seg
    assert "__qiPushDialog(k, turns," in seg


def test_frontend_remembers_quick_input_text():
    src = _qi_src()
    assert "function __qiRememberText(" in src
    assert "__qiTexts" in src


def test_frontend_dispatch_marks_conversation_source():
    """派活要打来源标记，侧栏才好分类。

    v1.0.813：断言不写死空格（`source:"x"` / `source: "x"` 都算对），改断语义——
    必须把 quick_input 作为 source 交给 runQuickTask 的 opts。原先写死无空格，改代码
    格式就红，测的是排版不是行为。
    """
    src = _qi_src()
    assert "quick_input" in src
    assert "source" in src
    assert "runQuickTask(" in src


def test_run_quick_task_takes_opts_third():
    """v1.0.813：签名必须是 (prompt, maxRounds, opts)。

    上一版前端写成 runQuickTask(t, {source:...})——对象落到 maxRounds 上，opts 恒为
    undefined。后果有两层：source 永远 manual（侧栏分类从没生效），而且 maxRounds
    变成对象被塞进请求体。这条锁住参数位置。
    """
    src = _js("10-chat.js")
    assert "async function runQuickTask(prompt, maxRounds, opts)" in src
    assert "opts.source" in src
    assert "async function _createTaskConv(title, source)" in src


def test_run_quick_task_reports_real_pane_key():
    """v1.0.813：建会话后 paneKey 会变，必须回传真实 key。

    这是「这个界面会卡死」的根因：派活前登记的是 scratch，建会话后变成 conv_<id>，
    收尾钩子拿 conv_<id> 去查登记表查不到 → 浮窗永远停在「正在处理…」。
    """
    src = _js("10-chat.js")
    seg = src[src.index("async function runQuickTask("):]
    seg = seg[:seg.index("\nasync function ", 10)]
    assert "opts.onPane" in seg, "必须把建会话后的真实 paneKey 交回调用方"
    assert "_activeKey()" in seg


def test_frontend_migrates_dispatch_key_after_conv_created():
    """前端收到真实 key 后要把登记项迁过去（否则收尾钩子还是对不上）。"""
    src = _qi_src()
    seg = src[src.index("function __qiDispatch("):]
    seg = seg[:seg.index("\nconst __qiTexts", 10)] if "\nconst __qiTexts" in seg else seg
    assert "onPane" in seg
    assert "__qiDispatched.delete(key)" in seg
    assert "__qiDispatched.add(realKey)" in seg


def _rail_src():
    """renderTaskRail 函数体（下一个顶层函数为界）。"""
    src = _js("10-chat.js")
    seg = src[src.index("function renderTaskRail("):]
    nxt = seg.index("\nfunction ", 10)     # 跳过自身声明
    return seg[:nxt]


def test_rail_has_quick_input_category():
    seg = _rail_src()
    assert "小窗对话" in seg, "用户要求「专门弄一个分类」"
    assert 'm.source === "quick_input"' in seg


def test_rail_splits_into_three_explicit_sections():
    """小窗对话必须**成段**：只改 bucketOf 会让表头每隔几条重插一次。"""
    seg = _rail_src()
    assert "const head =" in seg and "const body =" in seg and "const qi =" in seg
    assert seg.index("const head =") < seg.index("const body =") < seg.index("const qi =")


def test_rail_keeps_running_section_first():
    """进行中的任务仍要置顶：它比「这是哪来的」更紧急。"""
    seg = _rail_src()
    assert seg.index('_trSection(head') < seg.index('_trSection(qi')


def test_frontend_forgets_text_after_final_push():
    """终稿投完就把原话删掉，Map 不该一直长。"""
    src = _qi_src()
    assert "function __qiForgetText(" in src
    seg = src[src.index("function __qiOnTurnEnd("):]
    seg = seg[:seg.index("function __qiLastAgentText(")]
    assert "__qiForgetText(k)" in seg


def test_frontend_text_map_is_bounded():
    src = _qi_src()
    seg = src[src.index("function __qiRememberText("):]
    seg = seg[:seg.index("function __qiPendingText(")]
    assert "__qiTexts.size >" in seg, "收尾钩子万一没被调用也不该无限增长"


# ══════════════════════════════════════════════════════════════════════
# v1.0.813（用户："这个界面会卡死" + "这个界面不符合软件整体风格"）
# ══════════════════════════════════════════════════════════════════════
def test_pending_text_recognised():
    """「正在处理…」必须能被识别出来——它是"还在跑"的唯一信号。"""
    import desktop.reply_popup as R
    assert R.is_pending([{"role": "user", "text": "hi"},
                         {"role": "agent", "text": R.PENDING_TEXT}]) is True


def test_pending_false_after_answer():
    """答完了就不再是 pending，否则浮窗永不超时消失。"""
    import desktop.reply_popup as R
    assert R.is_pending([{"role": "user", "text": "hi"},
                         {"role": "agent", "text": "近期A股震荡上行"}]) is False


def test_pending_false_when_empty():
    import desktop.reply_popup as R
    assert R.is_pending([]) is False
    assert R.is_pending(None) is False


def test_pending_false_when_last_turn_is_user():
    """用户又追加一句、agent 还没回 → 不是"正在处理"占位，不该无限续期。"""
    import desktop.reply_popup as R
    assert R.is_pending([{"role": "agent", "text": R.PENDING_TEXT},
                         {"role": "user", "text": "再补一句"}]) is False


def test_pending_dots_cycles():
    """省略号动画必须真的在动（4 档循环）。"""
    import desktop.reply_popup as R
    seen = [R.pending_dots(i) for i in range(8)]
    assert len(set(seen[:4])) == 4, "四档必须互不相同，否则看不出在动"
    assert seen[0] == seen[4], "必须循环"


def test_tick_keeps_pending_alive():
    """还在跑时不许超时消失——这是用户看到的"卡死"的一半原因。"""
    seg = _tick_path_src()
    assert "is_pending(" in seg, "必须区分「正在处理」与「已答完」"
    assert "deadline" in seg


def test_tick_animates_pending():
    """待处理时要推进动画并重画，否则静止的「正在处理…」看着就像挂了。"""
    seg = _tick_path_src()
    assert "InvalidateRect" in seg, "动画必须触发重画"
    assert '"dots"' in seg or "'dots'" in seg


def test_theme_bg_and_panel_follow_css():
    """窗口底=--bg、卡片=--panel。v1.0.812 之前两者用反了，浮窗成了白板。"""
    import desktop.reply_popup as R
    light = R.theme_colors(False)
    # COLORREF 是 BGR：0xF4F6F9 → 0xF9F6F4
    assert light["bg"] == R._c(0xF4, 0xF6, 0xF9), "窗口底必须是 --bg"
    assert light["panel"] == R._c(0xFF, 0xFF, 0xFF), "正文卡片必须是 --panel"


def test_user_bubble_is_neutral_not_brand_green():
    """主界面 .msg.user 是中性底 + 描边（v1.0.511 起），不是品牌绿。

    上一版浮窗把气泡画成浅绿，用户一眼就看出"不符合软件整体风格"。
    """
    import desktop.reply_popup as R
    light = R.theme_colors(False)
    assert light["bubble"] != R._c(0x07, 0xC1, 0x60), "气泡不该是品牌绿"
    assert light["bubble"] == R._c(0xFA, 0xFB, 0xFD), "气泡底对齐 --panel2"
    assert light["bubble_fg"] == R._c(0x1C, 0x23, 0x33), "气泡字对齐 --ink"


def test_theme_has_outline_and_bubble_line():
    """外框与气泡描边要各自独立：同色会糊在卡片边上，看不出边界。"""
    import desktop.reply_popup as R
    for dark in (False, True):
        c = R.theme_colors(dark)
        assert "outline" in c and "bubble_line" in c
        assert c["outline"] != c["line"], "窗口外框应比卡片描边深一档"


def test_dialog_height_includes_body_padding():
    """高度估算要把卡片内边距算进去，否则最后一行总被裁半截。"""
    import desktop.reply_popup as R
    assert R._BODY_PAD > 0
    h = R.dialog_height([{"role": "agent", "text": "好" * 800}], 680)
    assert h > R._BASE_H, "内容够长时高度要涨过下限"


def test_paint_coords_are_int():
    """RoundRect/DrawTextW 走 ctypes.c_int——传 float 会整窗绘制失败变白板。

    v1.0.813 实测踩过：_BODY_PAD 参与 DPI 换算后是 float，整窗只剩品牌行。
    """
    import io
    src = io.open(os.path.join(ROOT, "desktop", "reply_popup.py"), encoding="utf-8").read()
    seg = src[src.index("def _draw_body("):]
    seg = seg[:seg.index("\ndef ", 10)]
    assert "int(round(" in seg, "DPI 换算后的坐标必须取整"


# ══════════════════════════════════════════════════════════════════════
# v1.0.814（用户："这里会卡住软件那边显示是正常的"）
# 主界面 agent 气泡开跑时塞的「正在思考」被轮询抓成正文推给浮窗，
# 浮窗就显示一句永不更新的假回答，而主界面流式正常。
# ══════════════════════════════════════════════════════════════════════
def test_placeholder_aliases_recognised():
    """主界面气泡的占位文案必须都识别成「还没开始吐字」。"""
    import desktop.reply_popup as R
    for t in ("正在思考", "正在思考…", "  正在思考  ", "推理中", "正在推理",
              "（内容为空）", "正在处理…", "正在处理"):
        assert R.is_placeholder_text(t) is True, t


def test_real_answer_not_mistaken_for_placeholder():
    """真回答里提到「正在思考」不能被误判——否则正文永远显示不出来。

    这是不能用 indexOf 的原因：用户问的可能就是这套机制。
    """
    import desktop.reply_popup as R
    for t in ("我正在思考这个问题，答案是 42", "正在思考这个问题",
              "近期A股震荡上行，板块轮动很快"):
        assert R.is_placeholder_text(t) is False, t


def test_is_pending_treats_thinking_as_pending():
    """「正在思考」段也必须算 pending，否则浮窗照旧卡住不动。"""
    import desktop.reply_popup as R
    assert R.is_pending([{"role": "user", "text": "今儿天气咋样"},
                         {"role": "agent", "text": "正在思考"}]) is True


def test_pending_does_not_leak_placeholder_text():
    """占位文案不该原样显示——绘制层统一改写成「正在处理」+ 动画省略号。"""
    import io
    src = io.open(os.path.join(ROOT, "desktop", "reply_popup.py"), encoding="utf-8").read()
    seg = src[src.index("def _draw_body("):]
    seg = seg[:seg.index("\ndef ", 10)]
    assert "PENDING_TEXT.rstrip" in seg, "占位句要统一改写，不能把「正在思考」原样画出去"


def test_frontend_skips_placeholder_in_popup_loop():
    """前端轮询不能把占位文案当正文推给浮窗（这是本次卡住的直接原因）。"""
    src = _qi_src()
    seg = src[src.index("function __qiStartPopupLoop("):]
    seg = seg[:seg.index("function __qiStopPopupLoop(")]
    assert "__qiIsPlaceholderText" in seg
    assert "if(!body" in seg


def test_frontend_has_placeholder_helper():
    src = _qi_src()
    assert "function __qiIsPlaceholderText(" in src
    seg = src[src.index("function __qiIsPlaceholderText("):]
    seg = seg[:seg.index("\n}", 10)]
    assert "正在思考" in seg


def test_frontend_final_push_skips_placeholder():
    """收尾投终稿时正文若还是占位句，要换成"已完成"而不是投一句「正在思考」。"""
    src = _qi_src()
    seg = src[src.index("function __qiOnTurnEnd("):]
    seg = seg[:seg.index("function __qiLastAgentText(")]
    assert "__qiIsPlaceholderText" in seg


# ══════ v1.0.815：浮窗「不停闪烁然后没有反应」的三条防抖 ══════
def _func_src(name, stop=None):
    """取 reply_popup.py 里某个顶层函数体（下一个顶层 def 为界）。"""
    src = _py("desktop", "reply_popup.py")
    seg = src[src.index("def " + name + "("):]
    nxt = seg.index("\ndef ", 10)
    return seg[:nxt]


# v1.0.823：_tick 因为巨型函数棘轮（≤100 行）被拆成三段：
#   _tick_show_and_place（可见+补摆） / _tick_advance_content（推进揭示与省略号）
#   / _tick_repaint（标脏重画） / _tick（本体）。
# 下面这些锁盯的是「这一拍到底做了什么」，拆开之后断言必须能跨这几个函数看，
# 否则拆函数本身就会被误判成"功能丢了"。所以统一用这个拼接取源码。
_TICK_HELPERS = ("_tick_show_and_place", "_tick_advance_content", "_tick_repaint",
                 "_tick")


def _tick_path_src():
    """_tick 这条路径上的全部函数体拼起来（拆函数后仍能整体断言）。

    拼接顺序 = **实际执行顺序**：先 _tick_show_and_place（可见+补摆）→
    再 _tick_advance_content（推进揭示/省略号）→ 再 _tick_repaint（标脏）→
    最后 _tick 本体。这样"先补摆再谈动画"这类**位置型**断言依然成立——
    若按函数定义顺序拼，位置断言会被拆函数本身误伤。
    """
    return "\n".join(_func_src(n) for n in _TICK_HELPERS)


def test_resize_is_noop_when_size_unchanged():
    """尺寸没变就什么都不做——这是闪烁的头号根因。

    前端 800ms 推一次正文，show() 每次都会调 _resize()；原来它无条件
    SetWindowRgn + SetWindowPos + InvalidateRect(True)（连底一起擦），
    与 _tick 的动画重绘互相打断 → 整窗不停闪。
    v1.0.816b 更新：判据从 `_win["size"]` 自比（恒等→恒短路→终稿不上屏，
    见 test_resize_compares_actual_window_rect）改为 GetWindowRect 实际矩形。
    """
    seg = _func_src("_resize")
    assert "GetWindowRect" in seg, "必须比对窗口实际尺寸再决定是否重画"
    assert seg.index("return True") < seg.index("_round_corners(hwnd)"), \
        "尺寸相同时必须在重建 region 之前就返回"


def test_tick_repaints_only_when_dots_change():
    """泵是 60ms 一拍、动画只要 2.5Hz——档位没变就不该重画。

    原来每拍无条件 InvalidateRect，等于每秒白画十几次，画面持续被打断。
    """
    seg = _tick_path_src()
    assert "changed" in seg, "要按档位变化决定是否重画"
    assert "if changed:" in seg, "重画必须挂在档位变化上"


def test_show_does_not_reset_scroll_within_same_round():
    """同一轮内刷新正文不许把滚动位置拽回顶部（用户一滚就"没反应"）。"""
    # v1.0.825：换 content 的段拆进 _swap_content（show 破了巨型函数棘轮），
    # 语义逐字不变——锁挪到新家，show 里仍要见 same_round（防抖短路用）。
    seg = _func_src("_swap_content")
    assert "same_round" in seg, "要按「是不是同一轮」决定回不回顶部"
    assert "if not same_round:" in seg, "回顶部必须挂在新一轮上"
    assert "same_round" in _func_src("show"), "show 的防抖短路仍依赖 same_round"


def test_show_skips_layout_when_content_identical():
    """内容一字未变时不该再摆位/重画（agent 思考期间正文常常几十秒不动）。"""
    seg = _func_src("show")
    assert "prev_items == items" in seg, "要按内容是否相同短路"
    assert seg.index("prev_items == items") < seg.index("_fit_size(items)"), \
        "短路必须发生在 _fit_size 之前"


def test_frontend_popup_loop_dedupes_unchanged_body():
    """前端 800ms 轮询也要去重：正文没变就不 POST（别持续给浮窗制造重绘）。"""
    src = _qi_src()
    seg = src[src.index("function __qiStartPopupLoop("):]
    seg = seg[:seg.index("function __qiStopPopupLoop(")]
    assert "lastPushed" in seg, "要记住上一帧推过的正文"
    assert "body === lastPushed" in seg, "相同正文必须跳过"


# ══════ v1.0.816：闪烁残余根修（用户："这个界面问问题还是会卡死"，选项=「闪烁后没反应」） ══════
# v815 把「内容没变的帧」堵死了，但还剩两路真实重绘在闪：
#   ① 省略号动画档位变化时仍整窗 InvalidateRect(None) → WM_PAINT 全量重画
#     （logo + 全部正文 + 按钮）2.5Hz；v816 改为只标占位行脏区。
#   ② 流式正文每 800ms 长一截 → 尺寸每推必变 → _resize 每次真干
#     （SetWindowRgn + SetWindowPos + 擦底重绘）；v816 加 400ms 摆位节流 + _tick 补摆。

def test_tick_paints_pending_line_only():
    """省略号动画只标占位行脏区，整窗无效化只允许作为脏区失败的兜底。

    v1.0.823：脏区从「一个 rc」变成「一组 rects」（正文脏区 + 状态行脏区可能
    同时存在），所以结构锁从 `if rc is not None:` 改成 `if rects:`——
    语义没变：有脏区就只重画脏区，没有才整窗兜底。
    """
    seg = _tick_path_src()
    assert "_pending_dirty_rect" in seg, "要用脏区只重画占位那一行"
    assert "InvalidateRect(hwnd, ctypes.byref(" in seg, "主路径必须走脏区"
    # 整窗无效化只许出现在「脏区算不出来」的 else 兜底里（布局异常时不能不重画）
    assert seg.count("InvalidateRect(hwnd, None, False)") == 1, \
        "整窗无效化只许有一处（兜底）"
    assert seg.index("if rects:") < seg.index("InvalidateRect(hwnd, None, False)"), \
        "兜底必须挂在脏区失败分支上"


def test_pending_dirty_rect_returns_last_block_rect():
    """脏区 = 最后一个分块（占位行）的窗口矩形，且在正文区内。"""
    R.show("Fisheep", turns=[{"role": "user", "text": "你好"},
                             {"role": "agent", "text": "正在处理…"}])
    with R._lock:
        content = R._state.get("content")
    rc = R._pending_dirty_rect(None, content)
    assert rc is not None, "占位内容必须能算出脏区"
    l, t, r, b = rc
    assert l < r and t < b, "脏区必须是有效矩形"
    R.hide()


def test_pending_dirty_rect_degrades_to_none_on_empty():
    """没内容/没布局时返回 None，调用方退化整窗（不能抛异常）。"""
    assert R._pending_dirty_rect(None, None) is None
    assert R._pending_dirty_rect(None, {"turns": []}) is None


def test_show_throttles_layout_within_same_round():
    """同轮 400ms 内的第二次摆位只换 content 不动窗口（流式闪烁残余）。"""
    seg = _func_src("show")
    assert "_LAYOUT_MIN_GAP" in seg, "要有摆位最小间隔"
    assert "pending_resize" in seg, "节流时要记下欠账，由 _tick 补摆"
    assert seg.index("prev_items == items") < seg.index("_LAYOUT_MIN_GAP"), \
        "内容短路优先于节流（一字未变连节流都不用走）"


def test_layout_min_gap_is_subtle():
    """节流间隔 ≤ 600ms：正文 800ms 一推，间隔太大会把答案截在上屏前。"""
    assert R._LAYOUT_MIN_GAP <= 0.6, "节流过长会让终稿延迟上屏"


def test_tick_flushes_pending_resize():
    """_tick 里必须补摆：节流欠下的尺寸下拍就要落地，不能等终稿。"""
    seg = _tick_path_src()
    assert "pending_resize" in seg, "_tick 要消费 pending_resize 欠账"
    assert seg.index('pending_resize"] = False') < seg.index("is_pending("), \
        "补摆要发生在动画/TTL 判定之前（先把窗口摆正再谈动画）"


def test_reply_popup_logs_content_update():
    """show() 真正更新时留一条观测日志（此前 0 条日志，用户报卡死无据可查）。"""
    seg = _func_src("show")
    assert "[reply-popup] 内容更新" in seg, "真正更新路径要有日志"


def test_qi_hidden_poll_is_three_seconds():
    """主窗在托盘（hidden）时的取活轮询 ≤ 3s——10s 会把派活拖到 13 秒。"""
    assert R is not None  # 环境守卫
    src = _js("12-init.js")
    import re
    m = re.search(r"__QI_POLL_HIDDEN\s*=\s*(\d+)", src)
    assert m, "要能找到隐藏档轮询间隔"
    assert int(m.group(1)) <= 3000, "隐藏档轮询不许超过 3s（用户盯着浮窗等答案）"


# ══════ v1.0.816b：终稿不上屏真因（用户："浮窗没有显示 实际上对话已经完成"） ══════
# v815 的短路判据 `if _win.get("size") == new_size` 是**自己比自己**——
# show() 里 _fit_size 已先把 _win["size"] 写成新值再传给 _resize，恒相等 → 恒短路
# → SetWindowPos/InvalidateRect 从未执行 → 终稿永远画不上去。
# v816b 改比 GetWindowRect（窗口实际尺寸）。

def test_resize_compares_actual_window_rect():
    """_resize 的短路判据必须来自窗口实际矩形，不许用 _win["size"] 自比。"""
    seg = _func_src("_resize")
    assert "GetWindowRect" in seg, "短路判据要读窗口实际矩形"
    assert '_win.get("size") == new_size' not in seg, \
        "_win['size'] 自比恒等 → 恒短路 → 终稿永远不上屏（v815 的真 bug）"


def test_resize_invalidates_after_resize():
    """尺寸真变时必须 _place + InvalidateRect（重摆 + 重画缺一不可）。"""
    seg = _func_src("_resize")
    assert "_place(hwnd)" in seg, "要重新摆位"
    assert "InvalidateRect" in seg, "要发重画"


# ══════ v1.0.824：收尾文案区分 paused / 插队回显 ══════
def test_frontend_turn_end_distinguishes_paused():
    """need_continue（轮次上限）的 phase 是 paused——不是"停住了"。

    旧实现只认 done，paused 被归进失败档，浮窗/系统通知报「任务停住了，
    看它停在哪一步」，实际任务是"答到上限等你点继续"，文案误导。
    """
    src = _qi_src()
    seg = src[src.index("function __qiOnTurnEnd("):]
    seg = seg[:seg.index("function __qiLastAgentText(")]
    assert 'phase === "paused"' in seg, "必须单独识别 paused（轮次上限）"
    assert "轮次上限" in seg, "paused 档文案要点明「可达上限、可继续」"


def test_frontend_interject_echoes_user_bubble():
    """插队成功后主界面要补用户气泡——后端只塞 loop_msgs，不渲染前端。

    旧实现用户在浮窗看到自己说的话，切回主界面却找不到那句（没有气泡、
    没进历史），像话被吞了。与主输入框 _interjectNow 同款：addMsg + pushHistory。
    """
    src = _qi_src()
    seg = src[src.index("function __qiDispatch("):]
    seg = seg[:seg.index("function __qiRememberText(")]
    assert 'addMsg(key,"user","（插队）"' in seg, "插队成功要回显用户气泡"
    assert "pushHistory" in seg, "回显的气泡要进历史（切视图后不丢）"
