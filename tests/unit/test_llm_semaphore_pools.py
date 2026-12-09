# -*- coding: utf-8 -*-
"""tests/unit/test_llm_semaphore_pools.py — P1-5 行为锁（v1.0.800）。

旧实现单一 BoundedSemaphore(3) 前后台共享：后台 LLM 调用（记忆沉淀/相似建议等，
走 _llm_complete）占满后，前台交互流在 acquire 上排队到 90s queue_timeout 报错。
现拆 FG 池（前台，2）+ BG 池（后台入口，1），总并发不变（默认 2+1=3）。锁住：
  · 容量口径：FG=2 / BG=1（默认并发 3；环境变量调 N 时 FG=2、BG=N-2 恒等）；
  · 核心锁：BG 池被占满（1 持有）时，前台仍能拿满 2 个 FG 许可、第 3 个才排队；
  · 池选择只发生在 acquire 侧：background=True→BG 池 / False→FG 池（两条内部通道）；
  · BG 池容量为 0 时回退 FG 池（后台绝不被放成完全不限流）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import llm_client as L  # noqa: E402

_MODEL = {"name": "probe", "model": "probe", "base_url": "http://127.0.0.1:1/v1"}


class _Spy:
    """计数型假信号量：acquire 恒成功，只记录池选择。"""

    def __init__(self):
        self.acquired = 0
        self.released = 0

    def acquire(self, timeout=None):
        self.acquired += 1
        return True

    def release(self):
        self.released += 1


def _pools():
    assert L.LLM_GLOBAL_SEMAPHORE is not None and L.LLM_BG_SEMAPHORE is not None, \
        "测试环境不应把 WECOM_LLM_MAX_CONCURRENCY 调成 ≤0（默认 3 → FG2/BG1）"
    return L.LLM_GLOBAL_SEMAPHORE, L.LLM_BG_SEMAPHORE


# ---------- 容量口径 ----------

def test_pool_sizes_follow_total_conc():
    c = L._LLM_MAX_CONC
    assert L._LLM_FG_CONC == min(2, max(0, c)), "FG 容量 = min(2, N)"
    assert L._LLM_BG_CONC == max(0, c - L._LLM_FG_CONC), "BG 容量 = N - FG（总并发恒等）"
    assert L._LLM_FG_CONC + L._LLM_BG_CONC == max(0, c), "总并发不变"
    if c >= 2:
        assert L._LLM_FG_CONC == 2 and L._LLM_BG_CONC >= 1, "默认口径 FG=2 / BG≥1"


def test_bg_full_fg_still_gets_two():
    """核心行为锁：BG 池满（1 持有）时，前台仍拿得到 2 个许可，第 3 个才拿不到。"""
    fg, bg = _pools()
    assert bg.acquire(timeout=0.2), "BG 池应至少有 1 个许可"
    try:
        assert fg.acquire(timeout=0.2), "BG 满不得阻塞 FG 第 1 个许可"
        assert fg.acquire(timeout=0.2), "BG 满不得阻塞 FG 第 2 个许可"
        assert not fg.acquire(timeout=0.2), "FG 容量 2 用尽后第 3 个必须排队"
    finally:
        for _ in range(2):
            fg.release()
        bg.release()
    assert fg.acquire(timeout=0.2), "释放后许可必须恢复"
    fg.release()


# ---------- 池选择（acquire 侧） ----------

def test_stream_once_selects_bg_pool_when_background(monkeypatch):
    fg_spy, bg_spy = _Spy(), _Spy()
    monkeypatch.setattr(L, "LLM_GLOBAL_SEMAPHORE", fg_spy)
    monkeypatch.setattr(L, "LLM_BG_SEMAPHORE", bg_spy)

    def _body(model, messages, tools=None, response_format=None, poll_abort=None):
        yield ("done", {"text": "ok", "tool_calls": [], "usage": None})

    monkeypatch.setattr(L, "_stream_body", _body)
    list(L._stream_llm_events_once(_MODEL, [{"role": "user", "content": "x"}], background=True))
    assert bg_spy.acquired == 1 and fg_spy.acquired == 0, "background=True 必须 acquire BG 池"
    assert bg_spy.released == 1, "finally 必须释放"

    list(L._stream_llm_events_once(_MODEL, [{"role": "user", "content": "x"}]))
    assert fg_spy.acquired == 1 and bg_spy.acquired == 1, "默认（前台）必须 acquire FG 池"
    assert fg_spy.released == 1


def test_stream_llm_events_passes_background_through(monkeypatch):
    fg_spy, bg_spy = _Spy(), _Spy()
    monkeypatch.setattr(L, "LLM_GLOBAL_SEMAPHORE", fg_spy)
    monkeypatch.setattr(L, "LLM_BG_SEMAPHORE", bg_spy)

    def _body(model, messages, tools=None, response_format=None, poll_abort=None):
        yield ("done", {"text": "ok", "tool_calls": [], "usage": None})

    monkeypatch.setattr(L, "_stream_body", _body)
    list(L.stream_llm_events(_MODEL, [{"role": "user", "content": "x"}], background=True))
    assert bg_spy.acquired == 1 and fg_spy.acquired == 0, "stream_llm_events 必须把 background 透传到 acquire 侧"


def test_ollama_fastpath_selects_pool_by_background(monkeypatch):
    fg_spy, bg_spy = _Spy(), _Spy()
    monkeypatch.setattr(L, "LLM_GLOBAL_SEMAPHORE", fg_spy)
    monkeypatch.setattr(L, "LLM_BG_SEMAPHORE", bg_spy)
    monkeypatch.setattr(L, "_ollama_native_base", lambda m: "http://127.0.0.1:1")
    # 端口 1 必拒连 → 连接阶段失败返回 None，acquire/release 已发生
    L._ollama_think_off_complete(_MODEL, [{"role": "user", "content": "x"}], background=True)
    assert bg_spy.acquired == 1 and fg_spy.acquired == 0, "快速通道 background=True 走 BG 池"
    assert bg_spy.released == 1
    L._ollama_think_off_complete(_MODEL, [{"role": "user", "content": "x"}])
    assert fg_spy.acquired == 1 and bg_spy.acquired == 1, "默认前台走 FG 池"
    assert fg_spy.released == 1


def test_llm_complete_routes_to_bg_pool(monkeypatch):
    """后台入口锁：_llm_complete 两条内部通道（ollama 快速 + 流式回退）都必须 BG，
    全程不得 acquire FG 池。"""
    fg_spy, bg_spy = _Spy(), _Spy()
    monkeypatch.setattr(L, "LLM_GLOBAL_SEMAPHORE", fg_spy)
    monkeypatch.setattr(L, "LLM_BG_SEMAPHORE", bg_spy)
    saw = []

    def _fake_stream(model, messages, response_format=None, poll_abort=None, background=False):
        saw.append(background)
        yield ("done", {"text": "done-text", "tool_calls": [], "usage": None})

    monkeypatch.setattr(L, "stream_llm_events", _fake_stream)
    msgs = [{"role": "user", "content": "x"}]

    # 通道一：disable_thinking=True → Ollama 快速通道（拒连→None）再流式回退
    monkeypatch.setattr(L, "_ollama_native_base", lambda m: "http://127.0.0.1:1")
    assert L._llm_complete(_MODEL, msgs, disable_thinking=True) == "done-text"
    assert bg_spy.acquired == 1 and fg_spy.acquired == 0, "快速通道必须 acquire BG 池"
    assert saw == [True], "流式回退必须 background=True"

    # 通道二：无 disable_thinking → 只有流式回退
    monkeypatch.setattr(L, "_ollama_native_base", lambda m: None)
    assert L._llm_complete(_MODEL, msgs) == "done-text"
    assert saw == [True, True]
    assert fg_spy.acquired == 0, "后台入口全程不得 acquire FG 池"


def test_bg_pool_falls_back_to_fg_when_absent(monkeypatch):
    """BG 池容量 0（并发调成 ≤2）：后台回退 FG 池，绝不放成不限流。"""
    fg_spy, bg_spy = _Spy(), _Spy()
    monkeypatch.setattr(L, "LLM_GLOBAL_SEMAPHORE", fg_spy)
    monkeypatch.setattr(L, "LLM_BG_SEMAPHORE", None)
    assert L._llm_semaphore(background=True) is fg_spy, "BG 缺失时后台回退 FG 池"
    assert L._llm_semaphore(background=False) is fg_spy
    monkeypatch.setattr(L, "LLM_GLOBAL_SEMAPHORE", None)
    assert L._llm_semaphore(background=True) is None and L._llm_semaphore(background=False) is None
