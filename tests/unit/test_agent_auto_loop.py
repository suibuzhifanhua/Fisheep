# -*- coding: utf-8 -*-
"""tests/unit/test_agent_auto_loop.py — P2-13 行为锁（v1.0.800，agent/auto_loop.py 覆盖）。

_auto_loop_chain（考试无人值守续跑链 + 流式中断自动续跑）的行为口径：
  · PASS / 无 RESULT 标记 / need_continue / abort / allow_fail_restart=False
    → 一律不续跑（agent_loop 零调用）；
  · RESULT: FAIL → 新会话续跑：build_chat_messages(原消息+续跑指令) 重建上下文，
    agent_loop(msgs, cfg, pane_id=) 位置参数 + pane_id 关键字；
  · 续跑上限：max_restarts 次后发「已达上限」token 并停止；
  · 流式中断（code=stream_interrupt / 文本兜底）→ agent_loop(cfg=, pane_id=)
    纯关键字断点续跑（不重建 msgs），至多 2 次；pane 不在 chat_states → 不续；
  · 非中断错误 → 停止；
  · 链结束（任何出口）清理 AUTO_LOOP_STATES[pane]。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import agent.auto_loop as AL  # noqa: E402
from agent import loop as ALOOP  # noqa: E402

PANE = "pane-t1"
CFG = {"cfg": 1}


def sse(t, **f):
    d = {"type": t}
    d.update(f)
    return "data: " + json.dumps(d, ensure_ascii=False) + "\n\n"


class _Rec:
    def __init__(self):
        self.calls = []
        self.script = []
        self.logs = []
        self.build_inputs = []
        self.states = {}


@pytest.fixture
def alc(monkeypatch):
    """隔离：agent_loop 脚本化 / 日志记录 / build_chat_messages 与 abort 打桩。"""
    r = _Rec()

    def fake_loop(*a, **k):
        r.calls.append({"a": a, "k": k})
        i = len(r.calls) - 1
        return r.script[i] if i < len(r.script) else r.script[-1]

    monkeypatch.setattr(ALOOP, "agent_loop", fake_loop)
    monkeypatch.setattr(AL, "log_event", lambda m: r.logs.append(str(m)))
    monkeypatch.setattr(AL, "build_chat_messages",
                        lambda msgs, cfg, port, pick, use_wecom_context=False:
                        r.build_inputs.append(list(msgs)) or ["BUILT"])
    monkeypatch.setattr(AL, "_is_aborted", lambda pane: False)
    monkeypatch.setattr(AL, "chat_states", r.states)
    return r


def _run(alc, first_gen, **kw):
    args = dict(pane_id=PANE, cfg=CFG, port=80, messages=["原始"], pick=None,
                use_wecom_context=False)
    args.update(kw)
    return list(AL._auto_loop_chain(first_gen, **args))


# ---------- 不续跑的出口 ----------

def test_pass_stops(alc):
    alc.script.append([sse("final", text="RESULT: PASS")])
    out = _run(alc, [sse("token", text="hi"), sse("final", text="RESULT: PASS")])
    assert len(out) == 2
    assert alc.calls == [], "PASS 不得开续跑会话"
    assert any("考试通过" in m for m in alc.logs)


def test_no_result_marker_stops_and_cleans(alc):
    AL.AUTO_LOOP_STATES[PANE] = {"restarts": 0}
    out = _run(alc, [sse("token", text="没有标记")])
    assert len(out) == 1 and alc.calls == []
    assert PANE not in AL.AUTO_LOOP_STATES, "链结束（任何出口）必须清理状态"


def test_need_continue_breaks(alc):
    alc.script.append([sse("final", text="RESULT: PASS")])
    out = _run(alc, [sse("token", text="x"), sse("need_continue")])
    assert len(out) == 2 and alc.calls == [], "待人工继续 → 不自动续跑"
    assert any("待人工继续" in m for m in alc.logs)


def test_aborted_stops(alc, monkeypatch):
    monkeypatch.setattr(AL, "_is_aborted", lambda pane: True)
    alc.script.append([sse("final", text="RESULT: PASS")])
    _run(alc, [sse("final", text="RESULT: FAIL")])
    assert alc.calls == [], "abort 后不得开续跑会话"
    assert any("检测到 abort" in m for m in alc.logs)


def test_allow_fail_restart_false(alc):
    _run(alc, [sse("final", text="RESULT: FAIL")], allow_fail_restart=False)
    assert alc.calls == []
    assert any("FAIL 续跑通道按调用方要求关闭" in m for m in alc.logs)


# ---------- FAIL → 续跑 ----------

def test_fail_restarts_then_pass(alc):
    alc.script.append([sse("final", text="RESULT: PASS")])
    out = _run(alc, [sse("final", text="RESULT: FAIL")])
    assert len(alc.calls) == 1
    c = alc.calls[0]
    assert len(c["a"]) == 2, "续跑会话必须 (msgs, cfg) 位置参数"
    assert c["k"] == {"pane_id": PANE}
    assert alc.build_inputs and alc.build_inputs[0][0] == "原始"
    assert alc.build_inputs[0][-1]["content"].startswith("（自动续跑·第 1 次会话）"), \
        "续跑上下文 = 原消息 + 续跑指令（不带旧会话历史）"
    assert out == [sse("final", text="RESULT: FAIL"), sse("final", text="RESULT: PASS")], \
        "续跑会话的 SSE 必须原样透传"


def test_restart_limit(alc):
    # 每个脚本元素必须是「SSE 字符串列表」——agent_loop 返回的是可迭代的生成段
    alc.script.extend([[sse("final", text="RESULT: FAIL")]] * 5)
    out = _run(alc, [sse("final", text="RESULT: FAIL")], max_restarts=2)
    assert len(alc.calls) == 2, "max_restarts=2 → 至多 2 个续跑会话"
    assert any("已达自动续跑上限" in i and "2 次" in i for i in out), \
        "达到上限必须发提示 token 给前端"


# ---------- 流式中断 → 断点续跑 ----------

def test_stream_interrupt_auto_continue(alc):
    alc.states[PANE] = True
    alc.script.append([sse("final", text="RESULT: PASS")])
    out = _run(alc, [sse("token", text="半截"),
                    sse("error", code="stream_interrupt", text="LLM 流式中断")])
    assert len(alc.calls) == 1
    assert alc.calls[0]["a"] == (), "断点续跑不得重建 msgs（走会话恢复路径）"
    assert alc.calls[0]["k"] == {"cfg": CFG, "pane_id": PANE}
    assert any("自动从断点续跑" in m and "1/2" in m for m in alc.logs)
    assert len(out) == 3


def test_stream_interrupt_text_fallback(alc):
    """无结构化 code 的历史事件形态：靠错误文本里的「流式中断」判定。"""
    alc.states[PANE] = True
    alc.script.append([sse("final", text="RESULT: PASS")])
    _run(alc, [sse("error", code=None, text="LLM 流异常中断")])
    assert len(alc.calls) == 1, "文本兜底判定必须生效"


def test_err_continue_limit(alc):
    alc.states[PANE] = True
    alc.script.extend([[sse("error", code="stream_interrupt", text="流式中断")]] * 5)
    out = _run(alc, [sse("error", code="stream_interrupt", text="流式中断")])
    assert len(alc.calls) == 2, "断点续跑至多 2 次（MAX_ERR_CONTINUES）"
    assert len(out) == 3, "初段 + 2 次续跑段 = 3 条错误事件"
    assert any("不可自动续跑" in m for m in alc.logs)


def test_interrupt_without_pane_state_stops(alc):
    alc.script.append([sse("final", text="RESULT: PASS")])
    _run(alc, [sse("error", code="stream_interrupt", text="流式中断")])
    assert alc.calls == [], "pane 不在 chat_states（会话已注销）→ 不续跑"


def test_non_interrupt_error_stops(alc):
    alc.states[PANE] = True
    _run(alc, [sse("error", code="boom", text="段错误")])
    assert alc.calls == []
    assert any("不可自动续跑" in m for m in alc.logs)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


def test_next_prompt_overrides_default(alc):
    """v1.0.832（P4）：next_prompt 注入完全替换默认考试指令——通用层不再硬编码业务语义。"""
    alc.script.append([sse("final", text="RESULT: PASS")])
    out = _run(alc, [sse("final", text="RESULT: FAIL")],
               next_prompt="（自定义续跑·第 {n} 轮）请继续数据清洗任务")
    assert len(alc.calls) == 1, "FAIL 应开 1 个续跑会话"
    got = alc.build_inputs[0][-1]["content"]
    assert got.startswith("（自定义续跑·第 1 轮）"), "next_prompt 必须完全替换默认考试 prompt"
    assert "考试" not in got, "注入场景指令后不得残留考试语义"
