# -*- coding: utf-8 -*-
"""tests/unit/test_run_trace_status_index.py — P2-4b 行为锁（v1.0.800）。

core/run_trace.py 的 run 级文件元信息索引（(mtime_ns, size) 失效）：
  · 缓存命中路径零全量重读（fake IO 数 jsonl 读 open 次数）；
  · 失效路径：追加一行后下次列表恰好一次重读，且新事件立即可见；
  · 缺失 run → 全零 meta（不建缓存、不报错）；
  · 容量上限 1024：超限整体清空后再插（无界内存增长回退锁）；
  · 并发安全（读多写少）：列表轮询 × N 与 record 追加并发 → 无异常、
    无挂起，静默后在途事件全部可见（flush 先行语义不丢事件）。

口径：指纹 = (st_mtime_ns, st_size)——flush 追加必增 size，在途 run
无需显式失效；内容详情仍惰性走 read_run，本索引只缓存 summarize 的
七个列表字段（_STATUS_KEYS）。
"""
import io
import json
import os
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import run_trace as RT  # noqa: E402
from core import paths  # noqa: E402

_R1 = "20261201-100000-aaaaaaaa"
_R2 = "20261201-110000-bbbbbbbb"
_R3 = "20261201-120000-cccccccc"


@pytest.fixture
def runs_dir(tmp_path, monkeypatch):
    """runs/ 改道临时目录 + 保留策略钉死（与 test_run_trace_buffering 同构），
    另清 _status_cache 防用例间串味。"""
    import core.config_store as CS
    monkeypatch.setattr(paths, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(RT, "_last_prune_day", None)
    monkeypatch.setattr(CS, "load_config",
                        lambda: {"security": {"backup_retention_days": 0}})
    RT._buffers.clear()
    RT._status_cache.clear()
    yield str(tmp_path)
    RT._buffers.clear()
    RT._status_cache.clear()


def _make_run(rid, n=3):
    """落盘一个已结束的 run（n 条 sse 事件，直接写文件绕开缓冲）。"""
    d = RT.runs_dir()
    os.makedirs(d, exist_ok=True)
    with io.open(RT.run_path(rid), "w", encoding="utf-8") as f:
        for i in range(n):
            f.write(json.dumps({"ts": 1.0 + i, "run_id": rid, "event": "sse", "i": i},
                                ensure_ascii=False) + "\n")


class _IoShim:
    """RT.io 替换：数 jsonl 的读 open（mode 以 r 开头）。写 open 不计——
    失效路径要断言的是「重建恰好一次读」，写是测试自己造的。"""

    def __init__(self, real_io):
        self._real = real_io
        self.n = 0

    def open(self, p, mode="r", *a, **k):
        if mode.startswith("r") and str(p).endswith(".jsonl"):
            self.n += 1
        return self._real.open(p, mode, *a, **k)


def _patch_io(monkeypatch):
    shim = _IoShim(RT.io)
    monkeypatch.setattr(RT, "io", shim)
    return shim


# ---------- 缓存命中：零全量重读 ----------

def test_second_list_zero_rereads(runs_dir, monkeypatch):
    for rid in (_R1, _R2, _R3):
        _make_run(rid)
    shim = _patch_io(monkeypatch)
    first = RT.list_runs_with_status(limit=3)
    assert [x["run_id"] for x in first] == [_R3, _R2, _R1]
    assert all(x["events"] == 3 for x in first)
    n1 = shim.n
    assert n1 == 3, "首次列表必须逐文件读一遍（建索引）：%d" % n1
    second = RT.list_runs_with_status(limit=3)
    assert shim.n == n1, "文件未变的第二次列表必须零磁盘读——指纹命中"
    assert second == first, "命中路径返回值必须与重建路径逐字段一致"


def test_hot_path_repeated_calls_no_reread(runs_dir, monkeypatch):
    """回放页轮询形态：同 limit 反复调，除首次外一次读都没有。"""
    for rid in (_R1, _R2, _R3):
        _make_run(rid, n=5)
    shim = _patch_io(monkeypatch)
    RT.list_runs_with_status(limit=3)
    n1 = shim.n
    for _ in range(10):
        RT.list_runs_with_status(limit=3)
    assert shim.n == n1, "10 次轮询必须一次盘读都不增加"


# ---------- 失效路径：追加即重建 ----------

def test_append_invalidates_exactly_once(runs_dir, monkeypatch):
    for rid in (_R1, _R2, _R3):
        _make_run(rid, n=3)
    shim = _patch_io(monkeypatch)
    first = RT.list_runs_with_status(limit=3)
    n1 = shim.n
    with io.open(RT.run_path(_R2), "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": 9.0, "run_id": _R2, "event": "sse", "i": 3}) + "\n")
    second = RT.list_runs_with_status(limit=3)
    by_rid = {x["run_id"]: x for x in second}
    assert by_rid[_R2]["events"] == 4, "被追加的 run 必须反映新事件"
    assert by_rid[_R1]["events"] == 3 and by_rid[_R3]["events"] == 3, "未变的 run 走缓存"
    assert shim.n == n1 + 1, "恰好一次重读（只重建被追加的那个），不能零（陈旧）或多（乱重建）"


def test_missing_run_returns_zero_meta(runs_dir, monkeypatch):
    shim = _patch_io(monkeypatch)
    m = RT.run_status_meta("20260101-000000-zzzzzzzz")
    assert m["events"] == 0 and m["errors"] == 0 and m["failed"] is False
    assert m["started_at"] is None and m["duration_s"] == 0
    assert shim.n == 0, "缺失文件不得有任何读"
    # 缺失路径不得建缓存项（stat 失败即返回，避免空 meta 占据指纹槽位）
    assert "20260101-000000-zzzzzzzz" not in RT._status_cache


# ---------- 容量上限 ----------

def test_cache_cap_clears_before_insert(runs_dir, monkeypatch):
    _make_run(_R1, n=2)
    for i in range(1025):
        RT._status_cache["%06d" % i] = {"key": (0, 0), "meta": {}}
    RT.list_runs_with_status(limit=1)
    assert len(RT._status_cache) == 1, "超 1024 必须整体清空再插（防无界增长）"
    assert RT._status_cache[_R1]["meta"]["events"] == 2


# ---------- 并发安全（读多写少） ----------

def test_concurrent_list_polling_and_writer(runs_dir):
    """读多写少：3 个列表轮询线程 × 15 次 + 1 个 record 追加线程（16 条触发批量
    flush）。断言无异常、无挂起、静默后在途事件全部可见（读前 flush 语义）。"""
    _make_run(_R1, n=3)
    wrid = "20261201-130000-dddddddd"
    N = 16   # 恰好 FLUSH_BATCH，写入完成即落盘
    errors = []

    def reader():
        try:
            for _ in range(15):
                RT.list_runs_with_status(limit=10)
        except Exception as e:  # noqa: BLE001
            errors.append(("reader", e))

    def writer():
        try:
            for i in range(N):
                assert RT.record("sse", run_id=wrid, i=i) is True
        except Exception as e:  # noqa: BLE001
            errors.append(("writer", e))

    ts = [threading.Thread(target=reader) for _ in range(3)]
    ts.append(threading.Thread(target=writer))
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert all(not t.is_alive() for t in ts), "并发列表/写入挂起（死锁/长阻塞）"
    assert not errors, "并发异常：%r" % (errors[:3],)
    m = RT.run_status_meta(wrid)
    assert m["events"] == N, "静默后写入的 16 条必须全部可见（不丢事件）：%r" % (m,)
    out = RT.list_runs_with_status(limit=10)
    assert wrid in [x["run_id"] for x in out], "新 run 必须在列表可见"


def test_concurrent_first_read_race(runs_dir):
    """纯读并发（含首次建索引竞争）：8 线程同时首读 → 无异常、结果一致。"""
    for rid in (_R1, _R2, _R3):
        _make_run(rid, n=4)
    results, errors = [], []
    lock = threading.Lock()

    def reader():
        try:
            r = RT.list_runs_with_status(limit=3)
            with lock:
                results.append(r)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=reader) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert not errors and all(not t.is_alive() for t in ts), "并发首读异常：%r" % (errors[:3],)
    assert len({json.dumps(r, sort_keys=True) for r in results}) == 1, "8 个并发读必须一致"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
