# -*- coding: utf-8 -*-
"""tests/unit/test_wecom_page_autoclose.py — v1.0.804 行为锁（收尾自动关企微页）。

用户报障原话：「软件操作企业微信的时候打开了网页，操作以后不会关闭，就会导致开
很多网页」。

此前"关页"完全依赖模型自觉调 close_wecom_page（提示词软约束，漏一次永久多一个
标签）；tucker 只最小化不关闭（它怕关掉用户正在看的页）。本版新增收尾清理
`bridge.close_agent_pages()`，红线与收纳同源：**只关 note_agent_open 登记过的
target_id**，用户自己开的页从不在清单里。

锁定口径：
  · 无登记 → 零动作（不枚举、不关）；
  · 只关登记过的 id；已不在当前列表（用户自己关了）→ 跳过；
  · 保护域（KEEP_URL_MARKS：批审列表/门户/企微文档页）→ 跳过；
  · 当前跟随窗口 → 跳过（别把模型正在读的页抽走）；
  · /json 列表陈旧 → 一条都不关，并把清单放回去等下次；
  · 清单取出即消耗（同一页不会反复关）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import bridge.windows as W      # noqa: E402（targets 的 _w.<name> 动态访问面）
import bridge.targets as T      # noqa: E402


class _Resp:
    def __init__(self, code=200):
        self.status_code = code
        self.text = ""


@pytest.fixture
def rig(monkeypatch):
    """桩：页面列表 / 关页 HTTP / 跟随窗口 / 日志 / 登记清单。"""
    calls = {"closed": [], "pages": [], "follow": None, "stale": False}

    class _Targets(list):
        stale = False

    def fake_list(port=None, **kw):
        t = _Targets(calls["pages"])
        t.stale = calls["stale"]
        return t

    monkeypatch.setattr(W, "list_targets", fake_list)
    monkeypatch.setattr(W, "_pages", lambda tg: list(tg))
    monkeypatch.setattr(W, "_get_auto_pick", lambda: calls["follow"])
    monkeypatch.setattr(W, "_logw", lambda *a, **k: None)

    class _Req:
        @staticmethod
        def get(url, timeout=None):
            calls["closed"].append(url.rsplit("/", 1)[-1])
            return _Resp(200)

    monkeypatch.setattr(W, "requests", _Req)
    # 登记清单：直接操作模块级容器（take/peek 都读它）
    W._agent_pages.clear()
    return calls


def _reg(*ids, url="https://example.com/detail/1"):
    for i in ids:
        W.note_agent_open(None, target_id=i, url=url, why="test")


def test_no_marks_no_action(rig):
    r = T.close_agent_pages(port=1)
    assert r["ok"] is True and r["closed"] == 0
    assert rig["closed"] == [], "没有登记就不许动任何页面"


def test_closes_only_registered(rig):
    rig["pages"] = [{"id": "A", "url": "https://x/detail/1"},
                    {"id": "B", "url": "https://x/detail/2"}]
    _reg("A")
    r = T.close_agent_pages(port=1)
    assert r["closed"] == 1
    assert rig["closed"] == ["A"], "只关登记过的 target，用户自己开的 B 不碰"


def test_skips_gone_pages(rig):
    rig["pages"] = []
    _reg("A")
    r = T.close_agent_pages(port=1)
    assert r["closed"] == 0 and r["skipped"] == 1
    assert rig["closed"] == []


def test_skips_keep_url_marks(rig):
    # 保护域名单由调用方注入（真实值在 bridge.tucker.KEEP_URL_MARKS；
    # 本测试不写死域名，只用一条自定义标记验证"命中即跳过"的判定链）
    rig["pages"] = [{"id": "A", "url": "https://keepme.example/list"}]
    _reg("A", url="https://keepme.example/list")
    r = T.close_agent_pages(port=1, keep_url_marks=("keepme.example",))
    assert r["closed"] == 0 and rig["closed"] == [], "保护域（门户/列表/文档页）不得关闭"


def test_skips_following_page(rig):
    rig["pages"] = [{"id": "A", "url": "https://x/detail/1"}]
    rig["follow"] = 0
    _reg("A")
    r = T.close_agent_pages(port=1)
    assert r["closed"] == 0, "模型正在跟/读的那一页不许关"


def test_stale_list_closes_nothing_and_keeps_marks(rig):
    rig["pages"] = [{"id": "A", "url": "https://x/detail/1"}]
    rig["stale"] = True
    _reg("A")
    r = T.close_agent_pages(port=1)
    assert r["ok"] is False and r["closed"] == 0
    assert [p["id"] for p in W.peek_agent_pages()] == ["A"], "清单必须放回去等下次"


def test_marks_are_consumed(rig):
    rig["pages"] = [{"id": "A", "url": "https://x/detail/1"}]
    _reg("A")
    T.close_agent_pages(port=1)
    assert W.peek_agent_pages() == [], "取出即消耗，同一页不得反复关"


def test_note_agent_open_records_page():
    W._agent_pages.clear()
    W.note_agent_open(None, target_id="Z", url="https://x/1", why="t")
    assert [p["id"] for p in W.peek_agent_pages()] == ["Z"]
    W._agent_pages.clear()


# ══════ v1.0.804 收尾清页的**时机**闸（不是 close_agent_pages 本身，而是谁在何时调它）══════
# 用户报障「操作完不关闭，开一堆网页」，但反过来的误伤同样致命：任务停在
# need_continue（预算触顶/待审批/待回答）时用户点「继续」还要接着操作那些页面，
# 此刻清页等于把用户下一步要点的窗口抽走。以下两条锁住 agent/sse_stream.py 的判据。

def test_is_need_continue_detects_pause_events():
    from agent import sse_stream as SS
    assert SS._is_need_continue('data: {"type": "need_continue", "stop_reason": "budget"}\n\n')
    assert not SS._is_need_continue('data: {"type": "done", "summary": {}}\n\n')
    assert not SS._is_need_continue('data: {"type": "token", "text": "x"}\n\n')
    # 非 SSE 行（心跳注释）与异常输入都不得抛
    assert not SS._is_need_continue(": keepalive\n\n")
    assert not SS._is_need_continue(None)
    assert not SS._is_need_continue('data: {"type": "need_continue"')


def test_sse_stream_keeps_pages_when_paused(monkeypatch):
    """整链停在 need_continue → 收尾**不**清页；正常 done → 清页一次。"""
    from agent import sse_stream as SS
    closed = {"n": 0}
    monkeypatch.setattr(SS, "_close_agent_pages", lambda: closed.__setitem__("n", closed["n"] + 1))

    def _run(items):
        def gen():
            for it in items:
                yield it
        return list(SS._sse_stream(gen(), pane_id=None, run_id=None))

    nc = 'data: {"type": "need_continue", "stop_reason": "budget"}\n\n'
    dn = 'data: {"type": "done", "summary": {}}\n\n'
    _run([nc, dn])
    assert closed["n"] == 0, "停在待用户处理时清页会抽走「继续」要用的窗口"
    _run([dn])
    assert closed["n"] == 1, "正常走完必须清一次"
