# -*- coding: utf-8 -*-
"""tests/unit/test_agent_loop_tools.py — v1.0.795 工具批次拆分前置行为锁。

按 docs/agent_loop_拆分方案.md 与 docs/agent_loop_state.md：拆 `_agent_loop_core`
里 476 行工具批次 for 循环（L1243-1718）前，先锁定其**外部可观察行为**
（SSE 事件序列 + 断点存盘），保证拆分是行为等价重构、改回旧写法必红。

覆盖路径（原 for 循环体内各分支）：
  T1 finish 预提交校验拦截（未读即拒）→ error 事件 + 拒绝文案回灌
  T2 finish 连续 3 次被拒 → 硬终止 stop_reason=blocked
  T3 finish 正常放行 → finished=True + final_answer + 后续工具被终止
  T4 Ask（readonly）模式拦截写工具 → tool_result 含「Ask（只问答）模式」
  T5 read 去重：同内容二次读取 → 瘦身版 + unchanged=True
  T6 产出登记：ok + path 的产出工具 → produced_files 追加 + produced 字段
  T7 死循环熔断：同一写操作连续重复 → guard kill → error 事件终止
  T8 审批挂起：__approval_needed__ → approval_request + need_continue

ASCII-only（本机编辑器 GBK 风险）；except 用 continue（裸 except-pass 计入棘轮）。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import agent.loop as AL  # noqa: E402

from conftest import _done, _call  # noqa: E402
from agent.session import chat_states  # noqa: E402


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
                continue
    return evs


def _run(rounds, pane, dispatch=None, readonly=False):
    orig_stream, orig_dispatch = AL.stream_llm_events, AL.dispatch_tool
    AL.stream_llm_events = ScriptedStream(rounds)
    AL.dispatch_tool = dispatch or (lambda name, args, cfg: {"ok": True})
    try:
        return _collect(AL.agent_loop([{"role": "user", "content": "task"}], make_cfg(),
                                      pane_id=pane, readonly=readonly, notify=False))
    finally:
        AL.stream_llm_events = orig_stream
        AL.dispatch_tool = orig_dispatch


def _kinds(evs):
    return [e.get("type") for e in evs if isinstance(e, dict)]


# ---------- T1: finish 未读即拒 ----------

def test_finish_rejected_when_page_op_without_read():
    """发生过页面操作却从未成功读过页面 → finish 被拦一次（未读即拒护栏）。"""
    # 第 1 轮：点一个页面操作工具（会置 _page_op_seen）
    # 第 2 轮：直接 finish（应被拦，回灌拒绝文案）
    # 第 3 轮：再 finish 仍拦（streak 2）
    # 第 4 轮：直接作答结束
    rounds = [
        [_done("", [_call("click_wecom_element", {"target": "btn"}, "c1")])],
        [_done("", [_call("finish", {"final_answer": "done"}, "c2")])],
        [_done("", [_call("finish", {"final_answer": "done"}, "c3")])],
        [_done("ok", [])],
    ]
    evs = _run(rounds, "p-t1")
    results = [e for e in evs if e.get("type") == "tool_result" and e.get("name") == "finish"]
    assert results, "finish 的 tool_result 事件缺失"
    assert any("没有一次成功的页面读取" in str(r.get("summary", "")) for r in results), \
        "finish 未因「未读即拒」被拦截（护栏失效）"


# ---------- T2: finish 连续 3 次被拒 → 硬终止 ----------

def test_finish_three_rejects_hard_stop():
    """连续 3 次 finish 被预提交校验拦截 → error 事件 stop_reason=blocked。"""
    rounds = [
        [_done("", [_call("click_wecom_element", {"target": "btn"}, "c1")])],
        [_done("", [_call("finish", {"final_answer": "x"}, "c2")])],
        [_done("", [_call("finish", {"final_answer": "x"}, "c3")])],
        [_done("", [_call("finish", {"final_answer": "x"}, "c4")])],
    ]
    evs = _run(rounds, "p-t2")
    errs = [e for e in evs if e.get("type") == "error"]
    assert any(e.get("stop_reason") == "blocked" and "连续 3 次" in str(e.get("text", ""))
               for e in errs), "连续 3 次 finish 被拒未硬终止"


# ---------- T3: finish 正常放行 ----------

def test_finish_ok_terminates_and_records_answer():
    """finish 通过校验 → finished + final_answer；同轮后续工具不再执行。"""
    def disp(name, args, cfg):
        if name == "finish":
            # 真实 finish 工具返回带 __finish__ 标记（主循环据此置 finished + break）
            return {"ok": True, "__finish__": True,
                    "final_answer": args.get("final_answer", "")}
        return {"ok": True}

    rounds = [
        [_done("", [_call("finish", {"final_answer": "任务已完成总结"}, "c1"),
                    _call("click_wecom_element", {"target": "x"}, "c2")])],
    ]
    evs = _run(rounds, "p-t3", dispatch=disp)
    finals = [e for e in evs if e.get("type") == "final"]
    assert finals and "任务已完成总结" in finals[0].get("text", ""), \
        f"finish 放行后 final 事件缺 final_answer: {finals}"
    # 同轮第二个工具（click）不应产生 tool 事件（finish 后终止本轮）
    tool_names = [e.get("name") for e in evs if e.get("type") == "tool"]
    assert "click_wecom_element" not in tool_names, \
        f"finish 后仍执行了本轮剩余工具: {tool_names}"


# ---------- T4: Ask 模式拦截写工具 ----------

def test_ask_mode_blocks_write_tool():
    """readonly（Ask 只问答）模式 → 写工具被拦，回灌「Ask（只问答）模式」文案。"""
    rounds = [
        [_done("", [_call("click_wecom_element", {"target": "btn"}, "c1")])],
        [_done("done", [])],
    ]
    evs = _run(rounds, "p-t4", readonly=True)
    results = [e for e in evs if e.get("type") == "tool_result" and e.get("name") == "click_wecom_element"]
    assert results and "Ask（只问答）模式" in str(results[0].get("summary", "")), \
        f"Ask 模式未拦截写工具: {results}"


# ---------- T5: read 去重 ----------

def test_read_dedup_second_read_slimmed():
    """同一页面内容二次读取 → 第二次返回瘦身版 + unchanged=True。"""
    body = "X" * 5000

    def disp(name, args, cfg):
        return {"ok": True, "body": body}

    rounds = [
        [_done("", [_call("read_wecom_page", {"pick": 0}, "c1")])],
        [_done("", [_call("read_wecom_page", {"pick": 0}, "c2")])],
        [_done("done", [])],
    ]
    evs = _run(rounds, "p-t5", dispatch=disp)
    # 从断点/上下文看：第二次读的 tool_result summary 应含「完全一致」提示
    summaries = [str(e.get("summary", "")) for e in evs
                 if e.get("type") == "tool_result" and e.get("name") == "read_wecom_page"]
    assert any("内容与上一次读取完全一致" in s for s in summaries), \
        f"read 去重未命中（第二次读未瘦身）: {[s[:60] for s in summaries]}"


# ---------- T6: 产出登记 ----------

def test_file_producer_registers_produced_file():
    """ok=True + path 的产出工具 → tool_result 带 produced 字段 + produced_files 追加。"""
    def disp(name, args, cfg):
        return {"ok": True, "path": "C:/tmp/out.docx"}

    rounds = [
        [_done("", [_call("save_file", {"path": "C:/tmp/out.docx", "content": "x"}, "c1")])],
        [_done("done", [])],
    ]
    evs = _run(rounds, "p-t6", dispatch=disp)
    produced = [e for e in evs if e.get("type") == "tool_result" and e.get("produced")]
    assert produced, f"产出文件未登记 produced 字段: {evs}"
    assert produced[0]["produced"] == "C:/tmp/out.docx"


# ---------- T7: 死循环熔断 ----------

def test_loop_guard_kills_repeated_write():
    """同一写操作连续重复（无干预生效）→ guard kill → error 事件终止。"""
    rounds = [
        [_done("", [_call("click_wecom_element", {"target": "same"}, "c%d" % i)])]
        for i in range(1, 8)
    ]
    evs = _run(rounds, "p-t7")
    errs = [e for e in evs if e.get("type") == "error"]
    assert any("死循环" in str(e.get("text", "")) for e in errs), \
        f"重复写操作未触发死循环熔断: {_kinds(evs)}"


# ---------- T8: 审批挂起 ----------

def test_approval_needed_suspends_with_events():
    """工具返回 __approval_needed__ → approval_request + need_continue 事件，并终止本轮。"""
    def disp(name, args, cfg):
        return {"__approval_needed__": True, "hash": "h123", "kind": "write",
                "tool": name, "reason": "需要确认", "command": "rm -rf", "path": ""}

    rounds = [
        [_done("", [_call("pc_run", {"command": "rm -rf /tmp/x"}, "c1")])],
    ]
    evs = _run(rounds, "p-t8", dispatch=disp)
    kinds = _kinds(evs)
    assert "approval_request" in kinds, f"审批挂起未发 approval_request: {kinds}"
    assert "need_continue" in kinds, f"审批挂起未发 need_continue: {kinds}"
