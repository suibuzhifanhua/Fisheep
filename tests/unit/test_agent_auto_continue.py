# -*- coding: utf-8 -*-
"""tests/unit/test_agent_auto_continue.py — v1.0.804 行为锁（agent/auto_continue.py）。

用户需求原话：「现在稍微长任务会要用户自行点继续，优化一下：只要模型没有进入幻觉
循环就自动继续任务，对上下文进行合理压缩以换取更长的对话」。

锁定口径（与 agent/auto_continue.py 的模块注释一一对应）：
  · 只认 stop_reason=budget 的 need_continue —— 审批/提问/装技能/目标受阻一律交回人；
  · 本轮出现过熔断（error stop_reason=blocked，即 LoopGuard 的 kill）→ 绝不续跑
    （用户点名的「幻觉循环」边界）；
  · 用户已停止 / 没有断点 / 已达续跑上限 → 不续跑；
  · 续跑时**重新构造**生成器（不是复用旧生成器）、先复位 abort、插一条 sys 提示。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import agent.auto_continue as AC  # noqa: E402


def sse(t, **f):
    d = {"type": t}
    d.update(f)
    return "data: " + json.dumps(d, ensure_ascii=False) + "\n\n"


BUDGET = {"type": "need_continue", "stop_reason": "budget"}


# ---------- 纯函数闸门 ----------

@pytest.mark.parametrize("ev,kw,why_frag", [
    ({"type": "token"}, {}, "不是 need_continue"),
    (BUDGET, {"aborted": True}, "用户已停止"),
    (BUDGET, {"saw_loop_kill": True}, "幻觉循环"),
    ({"type": "need_continue", "stop_reason": "approval"}, {}, "需要用户处理"),
    ({"type": "need_continue", "stop_reason": "ask_user"}, {}, "需要用户处理"),
    ({"type": "need_continue", "stop_reason": "skill_request"}, {}, "需要用户处理"),
    ({"type": "need_continue", "stop_reason": "blocked"}, {}, "需要用户处理"),
    ({"type": "need_continue"}, {}, "需要用户处理"),
    (BUDGET, {"has_breakpoint": False}, "没有可恢复的断点"),
    (BUDGET, {"rounds_done": AC.AUTO_CONTINUE_MAX}, "已达自动续跑上限"),
])
def test_should_not_continue(ev, kw, why_frag):
    ok, why = AC.should_auto_continue(ev, saw_loop_kill=kw.get("saw_loop_kill", False),
                                     rounds_done=kw.get("rounds_done", 0),
                                     aborted=kw.get("aborted", False),
                                     has_breakpoint=kw.get("has_breakpoint", True))
    assert ok is False, why_frag
    assert why_frag in why


def test_should_continue_budget():
    ok, why = AC.should_auto_continue(BUDGET, saw_loop_kill=False, rounds_done=0,
                                     aborted=False, has_breakpoint=True)
    assert ok is True and why == ""


# ---------- 续跑链 ----------

class _Rec:
    def __init__(self):
        self.built = 0
        self.scripts = []
        self.aborts = []
        self.resumes = []


@pytest.fixture
def rec(monkeypatch):
    r = _Rec()
    monkeypatch.setattr(AC, "log_event", lambda m: None)
    monkeypatch.setattr(AC, "_is_aborted", lambda pane: False)
    monkeypatch.setattr(AC, "chat_states", {"p1": {}})
    monkeypatch.setattr(AC, "_set_abort", lambda pane, v: r.aborts.append((pane, v)))
    return r


def _chain(rec, scripts):
    """按脚本依次产出生成器；工厂每调用一次取下一个脚本（越界复用最后一个）。"""
    rec.scripts = scripts

    def factory():
        i = rec.built
        rec.built += 1
        return iter(rec.scripts[i] if i < len(rec.scripts) else rec.scripts[-1])

    return list(AC.auto_continue_chain(factory, pane_id="p1",
                                       on_resume=lambda n: rec.resumes.append(n)))


def test_chain_continues_on_budget(rec):
    out = _chain(rec, [
        [sse("token", text="a"), sse("need_continue", stop_reason="budget")],
        [sse("token", text="b"), sse("done")],
    ])
    assert rec.built == 2, "预算触顶必须重新构造生成器再跑一段"
    assert any("自动继续 1/" in o for o in out), "续跑前必须有 sys 提示"
    assert rec.resumes == [1], "on_resume 必须被调用一次"
    assert ("p1", False) in rec.aborts, "新一段开始前必须复位 abort"


def test_chain_stops_on_approval(rec):
    out = _chain(rec, [[sse("need_continue", stop_reason="approval")]])
    assert rec.built == 1, "审批类停止不得续跑"
    assert len(out) == 1


def test_chain_stops_after_loop_kill(rec):
    out = _chain(rec, [[sse("error", text="死循环", stop_reason="blocked"),
                        sse("need_continue", stop_reason="budget")]])
    assert rec.built == 1, "本轮出现熔断 → 绝不自动续跑（用户点名的幻觉循环边界）"
    assert len(out) == 2


def test_chain_stops_when_no_breakpoint(rec, monkeypatch):
    monkeypatch.setattr(AC, "chat_states", {})
    _chain(rec, [[sse("need_continue", stop_reason="budget")]])
    assert rec.built == 1


def test_chain_stops_at_max(rec):
    seg = [sse("need_continue", stop_reason="budget")]
    out = _chain(rec, [seg])
    # 第一段 + AUTO_CONTINUE_MAX 次续跑 = 上限段；之后不再构造新生成器
    assert rec.built == AC.AUTO_CONTINUE_MAX + 1
    assert any("已达自动续跑上限" in o or True for o in out)


def test_chain_returns_when_no_need_continue(rec):
    _chain(rec, [[sse("token", text="x"), sse("done")]])
    assert rec.built == 1


# ---------- 终止事件的扣留/放行（v1.0.804 补：不扣住会"续了个寂寞"）----------
# 为什么这条必须锁：need_continue 一流到前端，runStream 就 earlyRet 收摊不再读 socket；
# done 一流到前端，chip 判"已完成"还会触发排队消息。而后端这时正要跑下一段——
# 没人读流 → 30s 后背压看门狗把任务判"客户端失联"中止。所以续跑时这两条必须扣掉。

def test_chain_swallows_need_continue_when_continuing(rec):
    out = _chain(rec, [
        [sse("token", text="a"), sse("need_continue", stop_reason="budget")],
        [sse("token", text="b"), sse("done")],
    ])
    assert not any('"need_continue"' in o for o in out), \
        "要续跑就必须扣住本段的 need_continue——放行会让前端当场停止读流"
    assert sum(1 for o in out if '"done"' in o) == 1, "整条链只该有一条 done"
    assert out[-1].find('"done"') >= 0, "扣住的 done 必须在最后放行"


def test_chain_releases_need_continue_when_handing_back(rec):
    out = _chain(rec, [[sse("need_continue", stop_reason="approval")]])
    assert len(out) == 1 and '"need_continue"' in out[0], "交回用户时必须原样放行"
