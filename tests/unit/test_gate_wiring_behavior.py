# -*- coding: utf-8 -*-
"""tests/unit/test_gate_wiring_behavior.py — v1.0.800（P0-5）：安全闸门「loop 调用点」行为锁。

背景：AGENTS.md 第八条 #2 原话——"回归测试只 grep 源码里有没有那句错误文案、不验行为"。
test_security_gate.py 的旧锁用 `agent/loop.py` 源码文本子串断言证明闸门接线
（`"gate_write_tool(" in src`、`background= in seg` 等）；它身后的行为红线——
**应被拦的写操作在主循环派发入口真的被拦下**——此前从未真跑过：loop 调用点
哪怕退回只在 ask_every 档算闸门、不再传 background=、或拦截结果被下游分支覆盖，
文本 grep 全绿，写操作却真实执行。

本文件真驱动主循环的单工具派发入口 agent.loop._dispatch_one_tool
（闸门调用点 loop.py:1713 的唯一汇聚处）：dispatch_tool 被桩成记录器，
主判据 = **执行器是否真被调用**：

  · auto 档点「同意」（审批词语义级红线，v1.0.632）→ 挂起待批，执行器零调用；
  · auto 档 run_audit_flow(auto_approve=true)（参数级红线，v1.0.614）→ 挂起，执行器零调用；
  · ask_every 档普通写 → 挂起（老行为不变）；
  · full 档点「同意」→ 闸门豁免，执行器真被调用（豁免语义不被顺手收紧）；
  · readonly（Ask 只问答）→ 直接拒绝、不挂起、不执行（v1.0.590 Ask 洞行为备份）；
  · 后台会话（sched-）auto 档红线写 → 拒绝而非挂起 + 审批入队（锁 background= 接线）；
  · auto 档读类工具 → 不拦截，执行器真被调用（不误伤读）；
  · 断点接线：request_skill 挂起 = 存断点 + 两事件 + 停批（pane 缺失则显式拒绝）。

test_security_gate.py 的原文本锁保留为「接线仍在」辅助断言，本文件是主判据。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent.loop as L            # noqa: E402
import agent.session as S         # noqa: E402
import security_ops as SO         # noqa: E402
from core.result import is_err, err_msg  # noqa: E402


def _sse_type(ev):
    """SSE 字符串 → 事件 type（形态："data: {json}\\n\\n"）。"""
    return json.loads(ev[len("data: "):].strip())["type"]


class _Drive:
    """单工具派发驱动器：把 loop 的 dispatch_tool/log_event/save_state_safe/
    审批入队 桩成记录器，跑完返回 (生成器返回值, SSE 事件列表)。
    test_security_gate.py 的文本锁行为化复用同一驱动（不各写一份桩）。"""

    def __init__(self, monkeypatch):
        self.calls = []      # dispatch_tool（执行器）真实调用记录
        self.saved = []      # save_state_safe 存断点记录
        self._enqueued = []  # approval_queue.add_pending 记录
        monkeypatch.setattr(L, "dispatch_tool", self._fake_dispatch)
        monkeypatch.setattr(L, "log_event", lambda *a, **k: None)
        monkeypatch.setattr(L, "save_state_safe", lambda *a, **k: self.saved.append(a))
        from services import approval_queue as AQ
        monkeypatch.setattr(AQ, "add_pending", self._fake_add_pending)
        monkeypatch.setattr(SO, "audit", lambda *a, **k: None)
        with SO._lock:
            SO._grants.clear()      # 一次性令牌表：防跨测试残留令牌假绿
        with S._allow_lock:
            S._SESSION_ALLOW.clear()  # 会话免审批表（内存）：防跨测试残留放行
        self.st = L._RoundState()
        self.st._prefetch = {}     # 派发入口会 `c["id"] in st._prefetch`，None 会炸

    def _fake_dispatch(self, name, args, cfg):
        self.calls.append((name, dict(args or {})))
        return {"ok": True, "echo": name}

    def _fake_add_pending(self, name, args, **k):
        self._enqueued.append((name, k.get("source")))
        return "q-test-1"

    def run(self, name, args, level="auto", pane_id="pane-gate-b1", readonly=False):
        c = {"id": "call_b1", "name": name, "args": args}
        cfg = {"security": {"permission_level": level}}
        gen = L._dispatch_one_tool(self.st, c, cfg, pane_id, readonly, level,
                                  "m-test", [], [c], None, False, "", None, None)
        events = []
        try:
            while True:
                events.append(next(gen))
        except StopIteration as e:
            return e.value, events


class TestGateWiringBehavior:
    def test_auto_level_approval_word_click_is_suspended(self, monkeypatch):
        """语义级红线（v1.0.632）：auto 档点「同意」必须挂起待批——执行器零调用。
        旧锁只在 loop.py 源码 grep `gate_write_tool(`；调用点若退回只在 ask_every 档
        算闸门，grep 仍绿，而本例转红。"""
        d = _Drive(monkeypatch)
        out, _ = d.run("click_wecom_element", {"target": {"text": "同意"}})
        assert isinstance(out, dict) and out.get("__approval_needed__"), out
        assert d.calls == [], "应被拦的写操作真实执行了（执行器被调用）"

    def test_auto_level_param_gate_run_audit_flow(self, monkeypatch):
        """参数级红线（v1.0.614）：auto 档 run_audit_flow(auto_approve=true) 也要问。"""
        d = _Drive(monkeypatch)
        out, _ = d.run("run_audit_flow", {"flow": "monthly-report", "auto_approve": True})
        assert isinstance(out, dict) and out.get("__approval_needed__"), out
        assert d.calls == []

    def test_ask_every_ordinary_write_still_suspends(self, monkeypatch):
        """「每次询问」档老行为不变：普通写也挂起。"""
        d = _Drive(monkeypatch)
        out, _ = d.run("click_wecom_element", {"target": {"text": "下一题"}}, level="ask_every")
        assert isinstance(out, dict) and out.get("__approval_needed__"), out
        assert d.calls == []

    def test_full_level_exemption_still_dispatches(self, monkeypatch):
        """「完全访问」档语义就是不再问——豁免不能被顺手收紧（执行器应真被调用）。"""
        d = _Drive(monkeypatch)
        out, _ = d.run("click_wecom_element", {"target": {"text": "同意"}}, level="full")
        assert d.calls == [("click_wecom_element", {"target": {"text": "同意"}})], \
            "full 档执行器应被原样调用"
        assert out.get("ok") is True

    def test_readonly_mode_refuses_write(self, monkeypatch):
        """Ask 只问答模式（v1.0.590）：写工具直接拒绝、不挂起、不执行——执行器零调用。
        Ask 洞的行为备份（旧锁 test_misc_fixes::test_modes 只 grep 源码里
        「当前为 Ask（只问答）模式」这句文案，不验行为）。"""
        d = _Drive(monkeypatch)
        out, events = d.run("click_wecom_element", {"target": {"text": "同意"}}, readonly=True)
        assert is_err(out) and "Ask" in err_msg(out), out
        assert d.calls == [], "Ask 模式写操作真实执行了——拦截无效"
        assert not any("approval_request" in e for e in events), "应直接拒绝，不是弹审批窗"

    def test_background_redline_write_is_rejected_and_enqueued(self, monkeypatch):
        """后台会话（sched-）：没有弹窗可点——红线写必须**明确拒绝**而非挂起，并审批入队。
        本例锁 loop.py:1713 的 `background=` 接线——调用点若不再传 background，
        闸门将返回挂起而不是拒绝，本例转红（挂起=静默结束定时任务）。"""
        d = _Drive(monkeypatch)
        out, events = d.run("run_audit_flow", {"flow": "monthly-report", "auto_approve": True},
                           pane_id="sched-bg-1")
        assert is_err(out), out
        assert ("后台" in err_msg(out)) or ("定时" in err_msg(out)), err_msg(out)
        assert d.calls == [], "后台红线写真实执行了"
        assert d._enqueued == [("run_audit_flow", "sched-bg-1")], \
            "后台拒绝应入审批待办（安全中心可见，v1.0.660 B1）"
        assert any("approval_denied" in e for e in events), \
            "拒绝必须发事件（v1.0.616：流上不能零痕迹）"

    def test_auto_level_read_tool_not_gated(self, monkeypatch):
        """读类工具不走闸门：auto 档执行器应真被调用（不误伤读）。"""
        d = _Drive(monkeypatch)
        out, _ = d.run("read_wecom_page", {})
        assert out == {"ok": True, "echo": "read_wecom_page"}, out
        assert d.calls == [("read_wecom_page", {})]


class TestRequestSkillSuspend:
    """断点接线（P0-5 断点续跑域）：request_skill 挂起 = 存断点 + 两事件 + 停批。
    旧锁 test_skill_center::test_loop_suspend 只 grep loop.py 源码里
    `'skill_request'` / `save_state_safe(` 子串——行为主判据在此。"""

    def test_request_skill_saves_breakpoint_and_stops(self, monkeypatch):
        d = _Drive(monkeypatch)
        out, events = d.run("request_skill", {"skill_id": "weekly-report", "reason": "r"},
                           pane_id="pane-skill-1")
        assert out is L._STOP, "request_skill 挂起必须终止本批（等用户选「安装并继续」/「跳过」）"
        assert d.saved and d.saved[0][0] == "pane-skill-1", \
            "挂起前必须存断点（「继续」恢复的唯一路径）"
        assert [_sse_type(e) for e in events] == ["skill_request", "need_continue"], events
        assert d.calls == []

    def test_request_skill_background_degrades_to_refusal(self, monkeypatch):
        """pane_id 缺失（后台任务）没有弹窗可点 → 显式拒绝，不存断点、不挂起。"""
        d = _Drive(monkeypatch)
        out, _ = d.run("request_skill", {"skill_id": "weekly-report", "reason": "r"}, pane_id=None)
        assert is_err(out) and "后台" in err_msg(out), out
        assert d.saved == []
        assert d.calls == []
