# -*- coding: utf-8 -*-
"""tests/unit/test_partial_round_persist.py — v1.0.800（P1-7）提前终止落库行为锁。

锁住的行为（真驱动 _memory_watch / _stream_body 的终止分支）：
  · 被动终止（GeneratorExit，断点保留）→ 历史里出现 用户消息 + 半截回答，
    agent 内容带「（未答完，可点「继续」）」；终止标记一次性取走（不二次落库）；
  · 异常终止（_ERR 路径，标记 "error"，断点已被清）→ 半截回答带
    「（本轮异常中断）」，**不得**出现「可点「继续」」的承诺；
  · 正常耗尽 → 走原落库路径，无标注、不重复写；
  · 用户主动停文案 = 「已停止（用户中断）」——不含失实的「断点已保存」
    （/chat/abort 设计上清断点，旧文案是失实承诺）。
"""
import json
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent.session as S  # noqa: E402
import llm_client as LC  # noqa: E402

_CFG = {"feature_flags": {"memory": False, "evolve": False}}


def _sse(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _stub_memory_hooks(monkeypatch):
    """remember_async / maybe_distill_async 是正常耗尽路径的异步挂钩——
    打桩成 no-op，防测试线程写真实记忆库/技能库。"""
    import services.memory_ops as MO
    import services.skill_evolve as SE
    monkeypatch.setattr(MO, "remember_async", lambda *a, **k: None)
    monkeypatch.setattr(SE, "maybe_distill_async", lambda *a, **k: None)


def _iso_conv(monkeypatch, tmp_path):
    import services.conversations as CV
    monkeypatch.setattr(CV, "workspace_root", lambda: str(tmp_path))
    return CV


def _driven_close(monkeypatch, tmp_path, run_id, mark):
    """公共驱动：假内层流吐两个 token 后停住（模拟模型还在生成），
    _memory_watch 透传到第二个事件后 close() 触发提前终止落库。
    取两个事件是刻意的：与生产泵语义一致——包装器对事件 N 的累积（feed）
    发生在吐出事件 N+1 的 next() 里，只取一个事件时 buf 还是空的。
    返回会话消息列表。"""
    import routes.chat as rc
    CV = _iso_conv(monkeypatch, tmp_path)
    cid = CV.create("partial")

    def inner():
        yield _sse({"type": "token", "text": "半截回答"})
        yield _sse({"type": "token", "text": ""})
        threading.Event().wait()   # 停住：模拟流被切断时模型未答完

    w = rc._memory_watch(inner(), "用户的问题", _CFG, conv_id=cid, run_id=run_id)
    assert "半截回答" in next(w)
    next(w)
    if mark:
        S.mark_run_terminated(run_id, mark)   # 模拟 _sse_stream 释放 gen 前的标记
    w.close()
    return CV.load(cid)["messages"]


def test_passive_close_persists_partial_with_continue_promise(tmp_path, monkeypatch):
    """被动断连（断点保留）：用户消息 + 半截回答落库，标注可点「继续」。"""
    _stub_memory_hooks(monkeypatch)
    msgs = _driven_close(monkeypatch, tmp_path, "run-pp-1", "passive")
    users = [m for m in msgs if m["role"] == "user"]
    agents = [m for m in msgs if m["role"] == "agent"]
    assert len(users) == 1 and users[0]["content"] == "用户的问题"
    assert len(agents) == 1, "半截回答应恰好落一条（不丢、不重复）"
    assert agents[0]["content"].startswith("半截回答")
    assert agents[0]["content"].endswith("（未答完，可点「继续」）"), \
        "被动终止（断点保留）必须承诺「可点继续」：%r" % agents[0]["content"]
    # 终止标记是一次性的：取走后再查为 None（防两条终止路径重复落库）
    assert S.take_run_termination("run-pp-1") is None


def test_error_termination_uses_abnormal_wording(tmp_path, monkeypatch):
    """_ERR 路径（断点已被清）：异常口径，不许承诺「继续」。"""
    _stub_memory_hooks(monkeypatch)
    msgs = _driven_close(monkeypatch, tmp_path, "run-pp-2", "error")
    users = [m for m in msgs if m["role"] == "user"]
    agents = [m for m in msgs if m["role"] == "agent"]
    assert len(users) == 1 and len(agents) == 1
    assert agents[0]["content"].endswith("（本轮异常中断）")
    assert "可点「继续」" not in agents[0]["content"], \
        "断点已清的异常终止不得承诺「继续」（失实承诺回归）"


def test_normal_exhaustion_unchanged_no_annotation(tmp_path, monkeypatch):
    """正常耗尽：原落库路径不受影响——无标注、不重复写。"""
    _stub_memory_hooks(monkeypatch)
    import routes.chat as rc
    CV = _iso_conv(monkeypatch, tmp_path)
    cid = CV.create("normal")

    def inner():
        yield _sse({"type": "token", "text": "最终答案"})
        yield _sse({"type": "final", "text": "最终答案"})

    list(rc._memory_watch(inner(), "用户的问题3", _CFG, conv_id=cid, run_id="run-pp-3"))
    msgs = CV.load(cid)["messages"]
    users = [m for m in msgs if m["role"] == "user"]
    agents = [m for m in msgs if m["role"] == "agent"]
    assert len(users) == 1 and len(agents) == 1, "正常路径仍只落一条 agent 消息"
    assert agents[0]["content"] == "最终答案", \
        "正常完成不得带半截标注：%r" % agents[0]["content"]


class _FakeResp:
    """requests 流式响应的最小假件：状态 200、iter_lines 立即 EOF。
    无 raw 属性——sock 提取链被 _stream_body 的 try/except 吞成 None（生产同款）。"""
    status_code = 200
    encoding = "utf-8"
    text = ""

    def close(self):
        pass

    def iter_lines(self, decode_unicode=True):
        return iter(())


class _FakeSession:
    def post(self, *a, **k):
        return _FakeResp()


def test_user_abort_wording_makes_no_false_promise(monkeypatch):
    """llm_client 主动停分支文案：「已停止（用户中断）」——
    不含「断点已保存」（/chat/abort 设计清断点，旧文案失实）。"""
    monkeypatch.setattr(LC, "_http_session", lambda: _FakeSession())
    evs = list(LC._stream_body(
        {"name": "t", "model": "m", "base_url": "http://127.0.0.1:9/v1"},
        [{"role": "user", "content": "hi"}],
        poll_abort=lambda: True))
    assert evs, "主动停分支必须 yield 事件"
    _kind, _text, _code = evs[0]
    assert _kind == "error" and _code == "aborted"
    assert _text == "已停止（用户中断）"
    assert "断点已保存" not in _text and "可点「继续」" not in _text
