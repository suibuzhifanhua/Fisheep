# -*- coding: utf-8 -*-
"""tests/unit/test_inflight_run_guard.py — v1.0.800（P1-6 / P2-14）同 pane 在飞互斥行为锁。

锁住的行为（真驱动 api_chat 路由与 _sse_stream，不是 grep 源码）：
  · 同 pane 已有 run 在飞 → 第二个请求 409（带在飞 run_id 与「等待或点停止」提示），
    且 409 路径**不执行** abort 清理/断点删除（seed 的 chat_states 必须原样存活）；
  · 被 409 挡下的请求不影响第一个流（token 照常到达）；异 pane 不受影响；
  · 第一个流收尾后槽位注销 → 同 pane 第三个请求放行（200）；
  · 全局在飞数达 MAX_INFLIGHT_RUNS → 429；
  · 陈旧 run 的晚到回调（GeneratorExit 断连 / _ERR 内部异常）是 no-op：
    不置 abort、不清断点、不误删新 run 的登记；但陈旧 run **自己的** error 事件照发。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent.session as S  # noqa: E402
import agent.sse_stream as SS  # noqa: E402

import backend  # noqa: E402  （conftest 已导入过，这里只是取模块名）
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_run_registry():
    """在用例前后快照/恢复在飞注册表——注册表是模块级全局，前一条用例
    泄漏的槽位（如本文件的 409 用例中途失败）不得污染后续用例的判定。"""
    saved = dict(S._ACTIVE_RUNS)
    yield
    S._ACTIVE_RUNS.clear()
    S._ACTIVE_RUNS.update(saved)


def _sse(obj):
    import json
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _stub_run_trace(monkeypatch):
    """run_trace 是 fail-open 旁路——测试里打桩，避免往真实产物库写 run jsonl。"""
    import core.run_trace as rt
    monkeypatch.setattr(rt, "record", lambda *a, **k: None)
    monkeypatch.setattr(rt, "record_sse", lambda *a, **k: None)
    monkeypatch.setattr(rt, "flush_run", lambda *a, **k: None)
    monkeypatch.setattr(rt, "bind", lambda *a, **k: None)
    monkeypatch.setattr(rt, "unbind", lambda *a, **k: None)


def _fake_agent_loop_factory(monkeypatch):
    """假 agent_loop：吐一个 token + done 就结束（有限流，可消费到收尾）。"""
    import routes.chat as rc

    def _fake(msgs, cfg, **k):
        def g():
            yield _sse({"type": "token", "text": "hi"})
            yield _sse({"type": "done", "summary": {"tool_calls": 0, "elapsed_s": 0.1}})
        return g()

    monkeypatch.setattr(rc, "agent_loop", _fake)


def _api_chat(client, payload, consume=False):
    """在请求上下文里直调 api_chat 路由；consume=True 时把 SSE 流消费到收尾
    （消费会触发 _sse_stream 的 finally → release_run_slot，即真实注销路径）。
    上下文取 backend.app 本体（Flask 2.3+ 的 test client 不再暴露 .app）。"""
    import backend
    import routes.chat as rc
    with backend.app.test_request_context("/api/chat", method="POST", json=payload):
        out = rc.api_chat()
        resp = out[0] if isinstance(out, tuple) else out
        if consume:
            list(resp.response)
        return out


def _code(out):
    return out[1] if isinstance(out, tuple) else out.status_code


def _body(out):
    r = out[0] if isinstance(out, tuple) else out
    return r.get_json()


def test_same_pane_reentry_409_first_stream_unaffected(app_client, monkeypatch):
    client, _cfg = app_client
    _stub_run_trace(monkeypatch)
    _fake_agent_loop_factory(monkeypatch)

    payload = {"pane_id": "pane-guard-1", "run_id": "run-guard-1",
              "messages": [{"role": "user", "content": "第一条"}]}

    out1 = _api_chat(client, payload)
    assert _code(out1) == 200, "第一条请求不应被挡"
    assert S.inflight_run_for("pane-guard-1") == "run-guard-1"

    # 409 路径不得动断点：seed 一条断点，被拒请求后必须原样存活
    S.chat_states["pane-guard-1"] = {"loop_msgs": [], "rounds": 0, "readonly": False,
                                     "model_id": None, "permission_level": "auto",
                                     "thinking": None, "team": False, "ts": 0}
    out2 = _api_chat(client, dict(payload, run_id="run-guard-2"))
    assert _code(out2) == 409, "同 pane 在飞时第二个请求必须 409"
    b2 = _body(out2)
    assert b2.get("run_id") == "run-guard-1", "409 要带在飞 run_id（前端据此提示）"
    assert "停止" in (b2.get("error") or "")
    assert "pane-guard-1" in S.chat_states, "409 路径误清了断点（旧 P1-6 病灶）"

    # 异 pane 不受影响
    out3 = _api_chat(client, dict(payload, pane_id="pane-guard-other",
                                  run_id="run-guard-3"))
    assert _code(out3) == 200

    # 第一个流不受 409 影响：照常消费到收尾
    with backend.app.test_request_context("/api/chat"):
        list(out1.response)
    assert S.inflight_run_for("pane-guard-1") is None, "收尾后槽位未注销"

    # 同 pane 第三个请求：放行（证明 409 只是拒了第二个，不是锁死该 pane）
    out4 = _api_chat(client, dict(payload, run_id="run-guard-4"), consume=True)
    assert _code(out4) == 200
    # 清理异 pane 槽位
    with backend.app.test_request_context("/api/chat"):
        list(out3[0].response if isinstance(out3, tuple) else out3.response)

    S.chat_states.pop("pane-guard-1", None)
    assert S.count_inflight_runs() == 0, "所有流收尾后注册表必须清空"


def test_global_inflight_cap_429(app_client, monkeypatch):
    client, _cfg = app_client
    _stub_run_trace(monkeypatch)
    _fake_agent_loop_factory(monkeypatch)

    baseline = S.count_inflight_runs()
    try:
        # 登记循环在 try 内：中途 assert 失败时 finally 仍会释放已登记的槽位
        for i in range(S.MAX_INFLIGHT_RUNS - baseline):
            st, _cur = S.acquire_run_slot("cap-pane-%d" % i, "cap-run-%d" % i)
            assert st == "ok", "前 %d 个槽位应都能拿到" % (S.MAX_INFLIGHT_RUNS - baseline)
        out = _api_chat(client, {"pane_id": "cap-pane-new", "run_id": "cap-run-new",
                                "messages": [{"role": "user", "content": "x"}]})
        assert _code(out) == 429, "达上限必须 429（waitress 线程池保护）"
        assert "上限" in (_body(out).get("error") or "")
        assert S.acquire_run_slot("cap-pane-x", "cap-run-x") == ("full", None)
    finally:
        for i in range(S.MAX_INFLIGHT_RUNS):
            S.release_run_slot("cap-pane-%d" % i, "cap-run-%d" % i)
    assert S.count_inflight_runs() == baseline


def test_stale_run_disconnect_callback_is_noop(monkeypatch):
    """pane 已被新 run 接管后，陈旧 run 的断连回调（GeneratorExit）不得
    置 abort / 清断点 / 误删新 run 的登记（否则一次晚到回调就误停新任务）。"""
    _stub_run_trace(monkeypatch)
    aborted, dropped = [], []
    monkeypatch.setattr(SS, "_set_abort", lambda pid, v: aborted.append((pid, v)))
    monkeypatch.setattr(SS, "drop_chat_state", lambda pid: dropped.append(pid))

    assert S.acquire_run_slot("pane-stale-1", "run-new") == ("ok", None)
    try:
        def stale():
            yield "data: x\n\n"
            while True:
                yield "data: x\n\n"

        stream = SS._sse_stream(stale(), pane_id="pane-stale-1", run_id="run-old")
        assert next(stream) == "data: x\n\n"
        stream.close()   # 等价 Flask 在客户端断连时关闭旧 run 的响应
        assert aborted == [], f"陈旧 run 置了 abort（会误停新任务）：{aborted}"
        assert dropped == [], f"陈旧 run 清了断点：{dropped}"
        assert S.inflight_run_for("pane-stale-1") == "run-new", \
            "陈旧 run 的晚到注销误删了新 run 的登记"
    finally:
        S.release_run_slot("pane-stale-1", "run-new")


def test_stale_run_err_callback_keeps_own_error_event(monkeypatch):
    """陈旧 run 的内部异常：_ERR 的 abort/清断点仍是 no-op，但本 run 自己的
    error 事件照发（它自己的失败该让用户看到，只是不许碰 pane 状态）。"""
    _stub_run_trace(monkeypatch)
    aborted, dropped = [], []
    monkeypatch.setattr(SS, "_set_abort", lambda pid, v: aborted.append((pid, v)))
    monkeypatch.setattr(SS, "drop_chat_state", lambda pid: dropped.append(pid))

    assert S.acquire_run_slot("pane-stale-2", "run-new2") == ("ok", None)
    try:
        def boom():
            yield "data: y\n\n"
            raise RuntimeError("inner boom")

        stream = SS._sse_stream(boom(), pane_id="pane-stale-2", run_id="run-old2")
        assert next(stream) == "data: y\n\n"
        err_chunk = None
        try:
            while True:
                chunk = next(stream)
                if "error" in chunk:
                    err_chunk = chunk
                    break
        except (RuntimeError, StopIteration):
            pass
        assert err_chunk is not None, "陈旧 run 自己的 error 事件必须照发"
        assert aborted == [], f"陈旧 run 的 _ERR 置了 abort：{aborted}"
        assert dropped == [], f"陈旧 run 的 _ERR 清了断点：{dropped}"
        assert S.inflight_run_for("pane-stale-2") == "run-new2"
    finally:
        S.release_run_slot("pane-stale-2", "run-new2")


def test_release_slot_only_for_matching_run():
    """release 带 run_id 校验：晚到的旧 run 注销不得删掉新 run 的槽位。"""
    assert S.acquire_run_slot("pane-rel-1", "r-new") == ("ok", None)
    try:
        S.release_run_slot("pane-rel-1", "r-stale")
        assert S.inflight_run_for("pane-rel-1") == "r-new", "陈旧注销误删了新 run"
        S.release_run_slot("pane-rel-1", "r-new")
        assert S.inflight_run_for("pane-rel-1") is None
    finally:
        S.release_run_slot("pane-rel-1", "r-new")
