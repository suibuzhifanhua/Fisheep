# -*- coding: utf-8 -*-
"""tests/unit/test_usage_stats_cache.py — P2-4a 行为锁（v1.0.800）。

services/usage_stats.py 月度档进程内解析缓存（(mtime_ns, size) 失效）：
  · 缓存命中路径零全量重读（fake IO 计数 jsonl 文件 open 次数）；
  · 失效路径：追加一行后下次读必须反映新数据、且恰好多一次盘读；
  · clear() / 过期月清理 → 缓存作废，不得再读已删文件；
  · 并发安全（读多写少）：多线程聚合 + record_usage 并发追加 →
    无异常、无挂起，静默后总账对得上（不丢记录）。

口径说明：缓存键是 (st_mtime_ns, st_size)——append 使 size 必增，
任何一次写入都立刻失配；读取期间文件被并发追加（stat 前后不稳）
则本轮结果不入缓存（宁可下轮重读，绝不把少尾部的半程快照当新鲜命中）。
"""
import builtins
import json
import os
import sys
import threading
from datetime import date

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from services import usage_stats as US  # noqa: E402


def _today():
    return date.today().strftime("%Y-%m-%d")


def _today_tag():
    return date.today().strftime("%Y%m")


def _rec(day=None, pt=10, ct=5):
    day = day or _today()
    return {"ts": day + "T08:00:00", "date": day, "model": "m1",
            "prompt_tokens": pt, "completion_tokens": ct,
            "total_tokens": pt + ct, "kind": "chat"}


@pytest.fixture
def logdir(tmp_path, monkeypatch):
    d = tmp_path / "logs"
    d.mkdir()
    monkeypatch.setattr(US, "LOG_DIR", str(d))
    # 过期月清理是独立关注点（且会 listdir/删文件）——本文件测缓存，钉掉
    monkeypatch.setattr(US, "_cleanup_done", True)
    US._rec_cache.clear()
    yield d
    US._rec_cache.clear()


def _write_month(d, tag, recs):
    p = os.path.join(str(d), "usage_%s.jsonl" % tag)
    with open(p, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return p


class _OpenCounter:
    """模块级 open 替换：只数 LOG_DIR 下 jsonl 文件的 open 次数（读写都计入）。"""

    def __init__(self):
        self.n = 0
        self._real = open

    def __call__(self, file, mode="r", *a, **k):
        p = file if isinstance(file, str) else getattr(file, "name", "")
        if isinstance(p, str) and p.startswith(str(US.LOG_DIR)) and p.endswith(".jsonl"):
            self.n += 1
        return self._real(file, mode, *a, **k)


def _patch_open(monkeypatch):
    # usage_stats 内 open 是内建名（非模块属性）→ 只能挂 builtins
    c = _OpenCounter()
    monkeypatch.setattr(builtins, "open", c)
    return c


# ---------- 缓存命中：零全量重读 ----------

def test_cache_hit_zero_reread(logdir, monkeypatch):
    _write_month(logdir, _today_tag(), [_rec() for _ in range(50)])
    c = _patch_open(monkeypatch)
    first = US.daily_totals(2)
    assert first[_today()]["requests"] == 50, first
    n1 = c.n
    assert n1 >= 1, "首次读必须落盘建缓存"
    second = US.daily_totals(2)
    assert c.n == n1, "第二次读（文件未变）必须零磁盘读——缓存命中"
    assert second == first
    # 三条聚合路径共用同一份缓存：连续读不增加任何盘读
    s = US.summary(2)
    assert s["totals"]["requests"] == 50
    assert c.n == n1
    g = US.goal_summary(2)
    assert g["totals"]["requests"] == 50
    assert c.n == n1, "summary/goal_summary 不得各自重读月度文件"


def test_cache_hit_across_daily_total_calls(logdir, monkeypatch):
    """/api/chat 预算闸的热路径形态：每请求一次 daily_total()。"""
    _write_month(logdir, _today_tag(), [_rec() for _ in range(10)])
    c = _patch_open(monkeypatch)
    US.daily_total()
    n1 = c.n
    for _ in range(20):
        assert US.daily_total() == 10 * 15   # 10 条 × (10+5)
    assert c.n == n1, "20 次热路径调用必须一次盘读都不增加"


# ---------- 失效路径：追加即重建 ----------

def test_invalidation_on_append(logdir, monkeypatch):
    p = _write_month(logdir, _today_tag(), [_rec() for _ in range(3)])
    c = _patch_open(monkeypatch)
    tot = US.daily_totals(2)[_today()]
    assert tot["requests"] == 3, tot
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(_rec(pt=7, ct=3), ensure_ascii=False) + "\n")
    n_w = c.n   # 追加写本身也计 1 次（计数器口径：LOG_DIR 下 jsonl 的 open）
    tot = US.daily_totals(2)[_today()]
    assert tot["requests"] == 4 and tot["prompt"] == 10 * 3 + 7 and tot["total"] == 15 * 3 + 10, tot
    assert c.n == n_w + 1, "追加后下次读必须恰好一次盘读（重建），不能是零（陈旧）或更多（乱重建）"


def test_clear_drops_cache(logdir, monkeypatch):
    _write_month(logdir, _today_tag(), [_rec()])
    c = _patch_open(monkeypatch)
    assert US.daily_totals(2)[_today()]["requests"] == 1
    rep = US.clear()
    assert rep["removed"] >= 1, rep
    n_c = c.n   # clear 数记录时会读一遍待删文件（其自身开销，与缓存无关）
    assert US.daily_totals(2) == {}, "clear 后必须空（缓存不得冒领已删文件）"
    assert c.n == n_c, "clear 作废缓存后，聚合读不得再触发盘读（文件已删）"


def test_missing_month_returns_empty(logdir, monkeypatch):
    c = _patch_open(monkeypatch)
    assert US.daily_totals(2) == {}
    assert US.summary(2)["totals"]["requests"] == 0
    assert c.n == 0, "无月度文件时零盘读（stat 失败即空，不建缓存项）"


# ---------- 并发安全（读多写少） ----------

def test_concurrent_reads_and_writes(logdir):
    """读多写少：2 个聚合线程 + 1 个 record_usage 追加线程。
    断言：无异常、无挂起、静默后总账对得上（并发追加不丢记录）。"""
    tag = _today_tag()
    os.makedirs(str(logdir), exist_ok=True)
    N_WRITES = 120
    errors = []

    def writer():
        try:
            for _ in range(N_WRITES):
                US.record_usage("m1", {"prompt_tokens": 1, "completion_tokens": 1})
        except Exception as e:  # noqa: BLE001
            errors.append(("writer", e))

    def reader():
        try:
            for _ in range(60):
                US.daily_totals(2)
                US.summary(2)
        except Exception as e:  # noqa: BLE001
            errors.append(("reader", e))

    ts = [threading.Thread(target=writer),
          threading.Thread(target=reader),
          threading.Thread(target=reader)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert all(not t.is_alive() for t in ts), "并发读/写挂起（死锁/长阻塞）"
    assert not errors, "并发读/写异常：%r" % (errors[:3],)
    tot = US.daily_totals(2).get(_today(), {})
    assert tot.get("requests") == N_WRITES, "并发追加后总账必须对得上（不丢记录）：%r" % (tot,)
    assert tot.get("total") == N_WRITES * 2


def test_concurrent_readers_only(logdir, monkeypatch):
    """纯读并发（含首读建缓存的竞争）：多线程同时首读 → 无异常、结果一致。"""
    _write_month(logdir, _today_tag(), [_rec(pt=i + 1) for i in range(40)])
    errors = []
    results = []

    def reader():
        try:
            results.append(US.daily_totals(2)[_today()]["total"])
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=reader) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert not errors and all(not t.is_alive() for t in ts), "并发首读异常：%r" % (errors[:3],)
    assert len(set(results)) == 1, "8 个并发读必须拿到同一份聚合：%r" % (results,)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
