# -*- coding: utf-8 -*-
"""tests/unit/test_chat_route_trace_order.py — v1.0.803 校验前置行为锁。

锁住的行为（真驱动路由，捕获 run_trace.record 调用，不是 grep 源码）：
  · 主 /api/chat 传非 list messages → 400，且 **record 零调用**（被拒请求不留
    孤立运行轨迹——v1.0.801 hall 路由同款修法：此前 record(chat_start) 先行，
    400 响应的请求在 run_trace 内存缓冲留一条永不落盘的孤立行，后续
    list_runs/flush_all 会把它冲进别处 tmp，制造「runs 目录应为空」假失败）；
  · /api/chat/continue 在无断点 pane 上 → 400，且 record 零调用
    （断点存在性校验前置到 chat_resume 记录之前）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_run_trace(tmp_path, monkeypatch):
    """workspace_root → tmp（run_trace flush 落盘只进本用例 tmp）+ teardown 清内存缓冲。
    （test_deliberation.py 同款隔离先例——防跨文件串扰。）"""
    from core import paths, run_trace as RT
    monkeypatch.setattr(paths, "workspace_root", lambda: str(tmp_path))
    yield
    with RT._write_lock:
        RT._buffers.clear()


def _capture_record(monkeypatch):
    calls = []
    import core.run_trace as rt
    monkeypatch.setattr(rt, "record", lambda ev, **k: calls.append((ev, dict(k))))
    return calls


def test_chat_400_bad_messages_records_nothing(app_client, monkeypatch):
    import backend
    import routes.chat as rc
    calls = _capture_record(monkeypatch)
    with backend.app.test_request_context("/api/chat", method="POST",
                                          json={"pane_id": "p-order-1",
                                                "messages": "not-a-list"}):
        out = rc.api_chat()
    assert out[1] == 400, out
    assert out[0].get_json() == {"ok": False, "error": "messages 应为数组"}
    assert calls == [], f"被 400 拒掉的请求不得 record：{calls}"


def test_chat_continue_400_no_state_records_nothing(app_client, monkeypatch):
    import backend
    import routes.chat as rc
    calls = _capture_record(monkeypatch)
    # pane 无断点（chat_states 空 + workspace_root 已指 tmp、盘上无恢复源）→ 400
    with backend.app.test_request_context("/api/chat/continue", method="POST",
                                          json={"pane_id": "p-no-such-state"}):
        out = rc.api_chat_continue()
    assert out[1] == 400, out
    assert "没有可继续的对话" in str((out[0].get_json() or {}).get("error") or "")
    assert calls == [], f"被 400 拒掉的继续请求不得 record：{calls}"
