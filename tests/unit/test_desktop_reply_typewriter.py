# -*- coding: utf-8 -*-
"""v1.0.818：浮窗逐字揭示（打字机）+ 前端流式 raw 同步。

用户原话：
    ①「开 主页面按钮没用 按一下就闪退」→ 见 test_desktop_rehook.py / reply_popup 唤起
    ②「出字不像软件里面一个个出来 而是回答完成以后一下弹出 优化一下」

② 的两层根因与对应修法（本文件覆盖）：
    · 前端 dataset.raw 只在收尾同步 → 浮窗 800ms 轮询一直抓到占位句，
      直到终稿一次性推过去（"答完才弹出"）。→ js/10-chat.js token 分支每 token 同步。
    · 浮窗是原生 GDI 绘制，没有主界面那套 33ms 打字机 tick → 即使拿到增量正文，
      也是一段一段整段画上去。→ desktop/reply_popup.py 补逐字揭示（60ms 一拍）。

纯函数与状态机为主，不依赖真实 Win32。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from desktop import reply_popup as R   # noqa: E402


@pytest.fixture(autouse=True)
def _no_pump_thread(monkeypatch):
    """本文件**不许**有活着的浮窗泵线程。

    show() 末尾会调 _ensure_thread() 起一个 reply-popup 泵线程；那个线程每 60ms
    跑一次 _tick → _advance_reveal()，改的正是本文件要断言的"揭示进度"。
    串行跑全量测试时它会把 shown 抢跑掉 → 断言随机失败（并行跑时又恰好通过，
    更难查）。

    两道防线都要：
      ① monkeypatch 掉 _ensure_thread —— 本文件自己不再起新线程；
      ② 把**别的测试文件**已经起好的线程停掉并 join —— 泵线程是 daemon，
         跨用例存活；它读的是模块级 _state["content"]，本文件刚塞进去的新
         content 会被它立刻推进。
    """
    monkeypatch.setattr(R, "_ensure_thread", lambda: True)
    with R._lock:
        thread = R._state.get("thread")
        old_stop = R._state.get("stop")
        R._state["stop"] = True
    if thread is not None and thread.is_alive():
        thread.join(timeout=3)
    try:
        yield
    finally:
        with R._lock:
            R._state["stop"] = old_stop


def _js(name):
    return open(os.path.join(ROOT, "js", name), encoding="utf-8").read()


def _func_src(name):
    """取 reply_popup.py 里某个顶层函数体（下一个顶层 def 为界）。"""
    src = open(os.path.join(ROOT, "desktop", "reply_popup.py"), encoding="utf-8").read()
    seg = src[src.index("def " + name + "("):]
    nxt = seg.index("\ndef ", 10)
    return seg[:nxt]


# v1.0.823：_tick 因巨型函数棘轮被拆成四段（见 test_desktop_reply_dialog.py 的
# 同名说明）。这些锁盯的是"这一拍做了什么"，必须能跨函数看，所以统一用拼接。
def _tick_path_src():
    """_tick 这条路径上的全部函数体拼起来（按实际执行顺序）。"""
    return "\n".join(_func_src(n) for n in (
        "_tick_show_and_place", "_tick_advance_content", "_tick_repaint", "_tick"))


def _reset():
    """清空浮窗全局状态。

    为什么每个用例都要先清：show() 的"同一轮"判据是**首段用户原话**相同，
    而 _state 是模块级全局——别的测试文件留下的 content 会让本用例的首句
    show() 被判成"同一轮的增量"，揭示进度就不从 0 起了。
    """
    with R._lock:
        R._state["content"] = None
        R._state["scroll"] = 0


# ══════ ① 前端：流式期间就同步 dataset.raw ══════
def test_frontend_syncs_raw_during_streaming():
    """token 分支必须每包同步 dataset.raw——否则浮窗只能等到终稿才有正文。

    v1.0.818 前：dataset.raw 只在 done / aborted / need_continue 分支同步，
    流式过程中它一直是 addMsg 塞的「正在思考」占位句；迷你输入条的浮窗靠
    800ms 轮询抓 dataset.raw 当正文 → 一直抓到占位句 → 直到收尾一次性推全文。
    用户的观感正是"回答完成以后一下弹出"。
    """
    src = _js("10-chat.js")
    seg = src[src.index('else if(j.type==="token"){'):]
    seg = seg[:seg.index('else if(j.type==="tool"){')]
    assert "agentEl.dataset.raw" in seg, "token 分支必须同步 dataset.raw"
    # 同步的必须是**当前已收到的内容**，不是占位句
    assert "stripFinishMark(buf)" in seg, "raw 要存已生成的正文"


def test_frontend_popup_loop_reads_raw():
    """浮窗轮询读的正是 dataset.raw——这条链路是"边答边显示"的唯一入口。"""
    src = _js("12-init.js")
    seg = src[src.index("function __qiLastAgentText("):]
    seg = seg[:seg.index("function __qiPlainText(")]
    assert "dataset.raw" in seg, "浮窗正文来源必须是 dataset.raw"


# ══════ ② 后端：逐字揭示的节奏口径 ══════
def test_reveal_plan_covers_all_text():
    """揭示步长必须能把全文走完（步长 × 拍数 ≥ 总字数），否则正文永远缺尾。"""
    for total in (3, 10, 50, 200, 1000):
        step, ticks = R.reveal_plan(total)
        assert step >= 1, "步长至少 1 字/拍"
        assert step * ticks >= total, "揭示必须能覆盖全文：%d" % total


def test_reveal_plan_draws_tiny_text_at_once():
    """两三个字不值得演 0.4 秒——直接一次画完。"""
    step, ticks = R.reveal_plan(2)
    assert ticks == 0 and step == 2, "极短正文应一次画完"


def test_reveal_plan_speed_is_bounded():
    """揭示时长夹在 [_REVEAL_MIN_DUR, _REVEAL_MAX_DUR] 之间——太快看不见、太慢看不完。"""
    assert R._REVEAL_MIN_DUR <= 0.4 <= R._REVEAL_MAX_DUR
    assert R._REVEAL_MAX_STEP >= 4, "每拍步长太小会让长文拖成慢动作"


def test_reveal_slice_cuts_prefix():
    """揭示只画前缀（已揭示的部分），不画后半截。"""
    assert R.reveal_slice("abcdef", 3) == "abc"
    assert R.reveal_slice("abcdef", 0) == ""
    assert R.reveal_slice("abcdef", 99) == "abcdef"


def test_reveal_visible_len_gives_user_text_fully():
    """用户自己那句必须**完整**显示——它不是生成内容，没道理一个字一个字冒。"""
    turns = [{"role": "user", "text": "你好"},
             {"role": "agent", "text": "答答答"}]
    vis = R._reveal_visible_len(turns, 0)
    assert vis[0] == len("你好"), "用户那句要全给"
    assert vis[1] == 0, "agent 段此刻还没揭示"


def test_reveal_visible_len_fills_agent_segments_in_order():
    """揭示额度按段顺序瓜分（先到先得），不能跳段。"""
    turns = [{"role": "user", "text": "问"},
             {"role": "agent", "text": "AB"},
             {"role": "agent", "text": "CD"}]
    vis = R._reveal_visible_len(turns, 3)
    assert vis[1] == 2 and vis[2] == 1, "额度按段顺序瓜分"


def test_reveal_target_len_skips_placeholder():
    """占位句（正在处理…）不算生成内容——它走动态省略号那一路。"""
    assert R._reveal_target_len([{"role": "agent", "text": "正在处理…"}]) == 0
    assert R._reveal_target_len([{"role": "agent", "text": "正文"}]) == 2


# ══════ ③ 状态机：show() → _tick 推进 ══════
def test_show_starts_reveal_from_zero():
    """新一轮对话从 0 开始逐字揭示。"""
    _reset()
    R.show("Fisheep", turns=[{"role": "user", "text": "问"},
                             {"role": "agent", "text": "一段回答正文"}])
    with R._lock:
        content = R._state.get("content")
    rev = content.get("reveal")
    assert rev and rev["shown"] == 0, "新轮次揭示进度归零"
    assert rev["total"] == len("一段回答正文"), "总字数按正文算"
    R.hide()


def test_show_keeps_reveal_progress_within_same_round():
    """同一轮里正文变长，已揭示的进度要**保留**（接着往下冒，不重新来一遍）。"""
    _reset()
    R.show("Fisheep", turns=[{"role": "user", "text": "问"},
                             {"role": "agent", "text": "ABCD"}])
    with R._lock:
        content = R._state.get("content")
    R._advance_reveal(content)
    R._advance_reveal(content)
    shown_before = content["reveal"]["shown"]
    assert shown_before > 0
    R.show("Fisheep", turns=[{"role": "user", "text": "问"},
                             {"role": "agent", "text": "ABCDEF"}])
    with R._lock:
        content = R._state.get("content")
    assert content["reveal"]["shown"] == shown_before, "同轮增量不重置进度"
    assert content["reveal"]["total"] == 6, "总字数跟到新正文"
    R.hide()


def test_show_resets_reveal_on_new_round():
    """换了用户原话就是新一轮 → 揭示进度归零。"""
    _reset()
    R.show("Fisheep", turns=[{"role": "user", "text": "问"},
                             {"role": "agent", "text": "ABCD"}])
    with R._lock:
        content = R._state.get("content")
    R._advance_reveal(content)
    R.show("Fisheep", turns=[{"role": "user", "text": "另一个问题"},
                             {"role": "agent", "text": "XYZ"}])
    with R._lock:
        content = R._state.get("content")
    assert content["reveal"]["shown"] == 0, "新一轮揭示进度归零"
    R.hide()


def test_advance_reveal_stops_at_total():
    """揭示到底就不再推进（否则 _tick 每拍都在重画，窗口永远安静不下来）。"""
    _reset()
    R.show("Fisheep", turns=[{"role": "user", "text": "问"},
                             {"role": "agent", "text": "ABC"}])
    with R._lock:
        content = R._state.get("content")
    for _ in range(50):
        R._advance_reveal(content)
    assert content["reveal"]["shown"] == content["reveal"]["total"]
    assert R._advance_reveal(content) is False, "到底后不再算变化"
    R.hide()


def test_reveal_state_without_reveal_key_shows_all():
    """没有 reveal 键的 content（托盘气泡等旧路径）直接显示全文，不做揭示。"""
    st = R._reveal_state({"turns": [{"role": "agent", "text": "ABC"}]})
    assert st["shown"] == st["total"] == 3


# ══════ ④ 绘制与重画 ══════
def test_draw_body_slices_by_reveal():
    """绘制层必须按已揭示字数截断——不然逐字揭示白做了。"""
    seg = _func_src("_draw_body")
    assert "reveal_slice" in seg, "绘制要按揭示进度截断"
    assert "_reveal_visible_len" in seg, "要把揭示额度分配到各段"


def test_tick_advances_reveal():
    """_tick 必须推进揭示（每拍 60ms 往前挪一格）。"""
    seg = _tick_path_src()
    assert "_advance_reveal" in seg, "_tick 要推进逐字揭示"


def test_tick_repaints_only_body_region_for_reveal():
    """揭示重画只标正文卡片脏区——整窗重画会让 logo/按钮每秒重画 16 次（闪烁复发）。"""
    seg = _tick_path_src()
    assert "_reveal_dirty_rect" in seg, "揭示要有自己的脏区"
    assert seg.count("InvalidateRect(hwnd, None, False)") == 1, \
        "整窗无效化只许有一处（脏区失败时的兜底）"


def test_reveal_dirty_rect_covers_body():
    """揭示脏区 = 正文卡片矩形（在窗口内、非空）。"""
    R._win["size"] = (430, 300)
    R._win["dpi"] = 96
    rc = R._reveal_dirty_rect(None, {"turns": []})
    assert rc is not None
    l, t, r, b = rc
    assert l < r and t < b, "脏区必须是非空矩形"
    assert 0 <= l and r <= 430 and 0 <= t and b <= 300, "脏区不许越出窗口"


def test_reveal_dirty_rect_degrades_to_none_on_error():
    """布局算不出来时返回 None，调用方退化整窗（不能抛异常）。"""
    old = R._win.get("size")
    try:
        R._win["size"] = ("bad", None)
        assert R._reveal_dirty_rect(None, {"turns": []}) is None
    finally:
        R._win["size"] = old
