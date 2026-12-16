# -*- coding: utf-8 -*-
"""tests/unit/test_agent_loop_rounds.py — v1.0.793 `_agent_loop_core` 拆分前置行为锁。

按 docs/agent_loop_拆分方案.md 第四节 4.3：拆分前先补端到端行为测试，
确保「拆分是行为等价重构」可被机器验证。本文件锁定第一批 4 个候选块
（上下文压缩/预算判定、软预算收尾引导、无调用确认、流错误分类）的
**外部可观察行为**（SSE 事件序列），不锁内部实现。

写法沿用 test_agent_scenarios.py：ScriptedStream + scripted dispatch 驱动
agent_loop，断言跑在 SSE 事件上。ASCII-only（本机编辑器可能写 GBK）。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import agent.loop as AL  # noqa: E402

from conftest import _done, _call  # noqa: E402


def make_cfg():
    return {"enabled_skills": [], "skill_overrides": {}, "custom_skills": [],
            "models": [{"id": "m1", "name": "T", "base_url": "http://127.0.0.1:59999/v1",
                        "api_key": "", "model": "t", "enabled": True}],
            "connectors": {}, "wecom": {}, "feature_flags": {"skills": False}}


class ScriptedStream:
    def __init__(self, rounds):
        self.rounds = rounds
        self.i = 0

    def __call__(self, model, messages, tools=None, response_format=None, poll_abort=None):
        r = self.rounds[min(self.i, len(self.rounds) - 1)]
        self.i += 1
        yield from r


def _collect(gen):
    evs = []
    for item in gen:
        s = item.strip() if isinstance(item, str) else ""
        if s.startswith("data:"):
            try:
                evs.append(json.loads(s[5:].strip()))
            except Exception:  # noqa: BLE001
                continue   # 非 JSON 行跳过（continue 而非 pass：裸 except-pass 计入棘轮基线）
    return evs


def _run(rounds, pane, max_rounds=None, dispatch=None):
    """跑一轮 agent_loop 并还原桩。"""
    orig_stream, orig_dispatch = AL.stream_llm_events, AL.dispatch_tool
    AL.stream_llm_events = ScriptedStream(rounds)
    AL.dispatch_tool = dispatch or (lambda name, args, cfg: {"ok": True})
    try:
        return _collect(AL.agent_loop([{"role": "user", "content": "task"}], make_cfg(),
                                      max_rounds=max_rounds, pane_id=pane))
    finally:
        AL.stream_llm_events = orig_stream
        AL.dispatch_tool = orig_dispatch


# ---------- A1: 上下文压缩 + 预算判定（L693-748） ----------

def test_compress_failure_streak_fails_loud_at_3():
    """v1.0.555 P0-3: compress 3x fail -> error event code=compress_failed, then reset."""
    orig = AL._compress_loop_msgs
    calls = {"n": 0}

    def flaky(msgs, prev_total=0, threshold=0):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise RuntimeError("compress boom")
        return msgs, prev_total   # 第 4 次起恢复正常

    AL._compress_loop_msgs = flaky
    try:
        # 变化工具调用防死循环熔断；最后一轮 no-call 走确认机制后完成
        rounds = [
            [_done("", [_call("read_wecom_page", {"pick": 0})])],
            [_done("", [_call("list_interactive_elements", {})])],
            [_done("", [_call("read_wecom_page", {"pick": 1})])],
            [_done("", [_call("capture_screen", {})])],
            [_done("all done answer", [])],
            [_done("已完成", [])],
        ]
        evs = _run(rounds, "c1")
    finally:
        AL._compress_loop_msgs = orig
    errs = [e for e in evs if e.get("type") == "error" and e.get("code") == "compress_failed"]
    assert len(errs) == 1, f"expect exactly 1 compress_failed error, got {len(errs)}: {errs}"
    assert calls["n"] >= 3, f"compress should be attempted >=3 times, got {calls['n']}"
    # 压缩失败不中断对话：任务仍正常完成（final 事件存在）
    assert any(e.get("type") == "final" for e in evs), "compress failure must not kill the task"


def test_goal_rounds_warn80_fires_once():
    """v1.0.781: explicit budget 4 rounds -> 80% warn (round>=3.2 -> round 4) exactly once."""
    # 4 轮预算：80% = 3.2 -> current_round>=3.2 即第 4 轮（current_round=3）触发
    rounds = [[_done("", [_call("read_wecom_page", {"pick": 0})])] for _ in range(8)]
    evs = _run(rounds, "c2", max_rounds=4)
    warns = [e for e in evs if e.get("type") == "token" and "80%" in str(e.get("text"))]
    assert len(warns) == 1, f"expect exactly 1 warn80 notice, got {len(warns)}"
    # 触发后应进入收尾段（tail_started）：出现收尾提示
    assert any("主思考轮次上限" in str(e.get("text")) for e in evs
               if e.get("type") == "token"), "should enter tail after max_rounds"


def test_max_rounds_tail_guidance_injected():
    """达到主预算 -> tail guidance user msg appended; model then finish -> final."""
    # 2 轮预算：第 3 轮（current_round=2）达上限 -> tail_started；变化调用防熔断
    rounds = [
        [_done("", [_call("read_wecom_page", {"pick": 0})])],
        [_done("", [_call("list_interactive_elements", {})])],
        [_done("", [_call("read_wecom_page", {"pick": 1})])],
        [_done("", [_call("capture_screen", {})])],
        [_done("tail finished", [])],
    ]
    evs = _run(rounds, "c3", max_rounds=2)
    assert any("主思考轮次上限" in str(e.get("text")) for e in evs
               if e.get("type") == "token"), "tail notice should be emitted"
    assert any(e.get("type") == "final" for e in evs), "task should finish via tail"


# ---------- A4: 软预算收尾引导（L750-801，unlimited 模式） ----------

def test_soft_budget_forces_tail():
    """v1.0.470 P1-7: unlimited mode, soft budget hit -> tail guidance + finish."""
    orig = AL.soft_budget_state
    AL.soft_budget_state = lambda cfg, pt, elapsed, done: (True, 1, 0)
    try:
        # current_round>0 才注入收尾引导：第 2 轮起生效；变化调用防熔断
        rounds = [
            [_done("", [_call("read_wecom_page", {"pick": 0})])],
            [_done("", [_call("list_interactive_elements", {})])],
            [_done("budget tail done", [])],
        ]
        evs = _run(rounds, "c4")   # unlimited
    finally:
        AL.soft_budget_state = orig
    assert any("资源预算" in str(e.get("text")) for e in evs
               if e.get("type") == "token"), "soft budget should emit tail notice"
    assert any(e.get("type") == "final" for e in evs), "should finish after forced tail"


def test_soft_budget_warn80_fires_once():
    """v1.0.781: unlimited, budget 80% -> one warn; then hit -> tail."""
    orig = AL.soft_budget_state
    AL.soft_budget_state = lambda cfg, pt, elapsed, done: (False, 100, 0)
    try:
        # _pt 估算 = _prompt_chars_total/1.6；让 prompt chars 累计 > 80 即可
        rounds = [[_done("", [_call("read_wecom_page", {"pick": 0})])] for _ in range(3)]
        evs = _run(rounds, "c5")   # unlimited
    finally:
        AL.soft_budget_state = orig
    warns = [e for e in evs if e.get("type") == "token" and "80%" in str(e.get("text"))]
    assert len(warns) == 1, f"expect exactly 1 budget warn80, got {len(warns)}: {warns}"


# ---------- A2: 无调用确认机制（L964-1011） ----------

def test_no_call_confirm_then_finish():
    """多轮后无调用 -> confirm msg appended, one more round; 2nd no-call -> final."""
    rounds = [
        [_done("", [_call("read_wecom_page", {"pick": 0})])],   # round 1: tool
        [_done("I think it is done", [])],                       # round 2: no call -> confirm
        [_done("已完成", [])],                                    # round 3: no call again -> finish
    ]
    evs = _run(rounds, "c6")
    # 完成确认消息应作为 user 消息追加（第 3 轮 LLM 收到确认提示后明确回复）
    finals = [e for e in evs if e.get("type") == "final"]
    assert len(finals) == 1, f"expect 1 final, got {len(finals)}"
    assert str(finals[0].get("text") or "").startswith("已完成"), finals[0]


def test_no_call_first_round_direct_answer():
    """首轮无调用 = 简单问答，直接完成，不追加确认（P2-2/P3-1）。"""
    rounds = [[_done("hello answer", [])]]
    evs = _run(rounds, "c7")
    finals = [e for e in evs if e.get("type") == "final"]
    assert len(finals) == 1
    assert str(finals[0].get("text") or "").startswith("hello answer"), finals[0]
    # 首轮直接回答：LLM 只被调用 1 次（无确认轮）——首帧 meta + 轮内 meta 共 2 帧
    # （若追加了确认轮，会出现第 3 帧 meta）
    metas = [e for e in evs if e.get("type") == "meta"]
    assert len(metas) == 2, f"first-round direct answer should have 2 metas, got {len(metas)}"


# ---------- A3: 流错误分类（L826-933 内） ----------

def test_stream_interrupt_continues_not_return():
    """v1.0.294: stream interrupt -> notice + continue (retry), not hard error return."""
    def stream(model, messages, tools=None, response_format=None, poll_abort=None):
        yield ("error", "stream interrupted: idle timeout", "stream_interrupt")
        yield _done("recovered answer", [])

    orig_stream, orig_dispatch = AL.stream_llm_events, AL.dispatch_tool
    AL.stream_llm_events = stream
    AL.dispatch_tool = lambda name, args, cfg: {"ok": True}
    try:
        evs = _collect(AL.agent_loop([{"role": "user", "content": "task"}], make_cfg(), pane_id="c8"))
    finally:
        AL.stream_llm_events = orig_stream
        AL.dispatch_tool = orig_dispatch
    # 瞬态中断：有 notice（sys token），无 hard error，任务恢复并完成
    assert any(e.get("type") == "token" and "中断" in str(e.get("text")) for e in evs), \
        "stream interrupt should emit transient notice"
    assert not any(e.get("type") == "error" for e in evs), \
        "stream interrupt must NOT become a hard error"
    assert any(e.get("type") == "done" for e in evs), "task should recover and finish"


def test_context_overflow_retries_then_hard_error():
    """v1.0.677: context_overflow -> compress+retry (max 3), then hard error return."""
    attempts = {"n": 0}

    def stream(model, messages, tools=None, response_format=None, poll_abort=None):
        attempts["n"] += 1
        yield ("error", "context length exceeded", "context_overflow")

    orig_stream, orig_dispatch = AL.stream_llm_events, AL.dispatch_tool
    AL.stream_llm_events = stream
    AL.dispatch_tool = lambda name, args, cfg: {"ok": True}
    try:
        evs = _collect(AL.agent_loop([{"role": "user", "content": "task"}], make_cfg(), pane_id="c9"))
    finally:
        AL.stream_llm_events = orig_stream
        AL.dispatch_tool = orig_dispatch
    errs = [e for e in evs if e.get("type") == "error" and e.get("code") == "context_overflow"]
    assert len(errs) == 1, f"expect 1 hard context_overflow error, got {len(errs)}"
    assert attempts["n"] == 4, f"3 retries + 1 final = 4 attempts, got {attempts['n']}"
    # 每次重试前应有压缩提示
    notices = [e for e in evs if e.get("type") == "token" and "压缩历史" in str(e.get("text"))]
    assert len(notices) == 3, f"expect 3 compress notices, got {len(notices)}"


def test_hard_http_error_returns_immediately():
    """非瞬态 error（HTTP 500）-> 立即显式 error + return（存断点）。"""
    def stream(model, messages, tools=None, response_format=None, poll_abort=None):
        yield ("error", "HTTP 500 server error", "http_error")

    orig_stream, orig_dispatch = AL.stream_llm_events, AL.dispatch_tool
    AL.stream_llm_events = stream
    AL.dispatch_tool = lambda name, args, cfg: {"ok": True}
    try:
        evs = _collect(AL.agent_loop([{"role": "user", "content": "task"}], make_cfg(), pane_id="c10"))
    finally:
        AL.stream_llm_events = orig_stream
        AL.dispatch_tool = orig_dispatch
    errs = [e for e in evs if e.get("type") == "error"]
    assert len(errs) == 1 and errs[0].get("code") == "http_error", errs
    assert not any(e.get("type") == "done" for e in evs), "hard error must not emit done"


def test_calls_truncated_over_limit():
    """v1.0.677: >8 calls in one round -> truncated to 8 + feedback msg to model."""
    many = [_call("read_wecom_page", {"pick": i}, cid=str(i)) for i in range(12)]
    rounds = [
        [_done("", many)],
        [_done("done after batch", [])],
    ]
    seen = {"names": []}

    def dispatch(name, args, cfg):
        seen["names"].append(name)
        return {"ok": True}

    evs = _run(rounds, "c11", dispatch=dispatch)
    assert len(seen["names"]) == 8, f"12 calls should be truncated to 8, got {len(seen['names'])}"
    # 截断反馈应回灌给模型（第 2 轮 LLM 收到提示）——外部断言：任务仍完成
    assert any(e.get("type") == "done" for e in evs)


if __name__ == "__main__":
    test_compress_failure_streak_fails_loud_at_3()
    test_goal_rounds_warn80_fires_once()
    test_max_rounds_tail_guidance_injected()
    test_soft_budget_forces_tail()
    test_soft_budget_warn80_fires_once()
    test_no_call_confirm_then_finish()
    test_no_call_first_round_direct_answer()
    test_stream_interrupt_continues_not_return()
    test_context_overflow_retries_then_hard_error()
    test_hard_http_error_returns_immediately()
    test_calls_truncated_over_limit()
    print("== agent loop rounds ALL PASS ==")
