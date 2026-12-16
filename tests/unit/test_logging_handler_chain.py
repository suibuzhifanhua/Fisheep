# -*- coding: utf-8 -*-
"""tests/unit/test_logging_handler_chain.py — P1-1 行为锁：日志 handler 链（v1.0.800）。

core/logging.py 的 log_event 默认路径改走 stdlib 链：
  MemoryHandler(capacity=0，逐条直通) → RotatingFileHandler(1MB×5，utf-8)。
锁住：
  · 时间戳行格式逐字不变（`YYYY-MM-DD HH:MM:SS [run=<id>] 消息`）；
  · 轮转口径对齐：companion.log → .1 … .5（1MB 触发）；
  · 闸门关闭 → 只进内存缓冲、**零磁盘**（v1.0.619 语义）；开闸补写一行不丢；
  · log_event 是普通函数：pywebview 普通 Thread 直调安全（不依赖 contextvars）。
"""
import io
import os
import re
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import core.logging as L  # noqa: E402
from core import paths, run_trace as _RT  # noqa: E402

_TS_RE = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    """日志目录改道 tmp + 闸门打开（每用例全新目录 → handler 链整体重建）。"""
    d = str(tmp_path / "日志")
    monkeypatch.setattr(paths, "companion_log_dir", lambda: d)
    monkeypatch.setattr(paths, "workspace_ready", lambda: True)
    return d


def _lines(d, name="companion.log"):
    p = os.path.join(d, name)
    if not os.path.isfile(p):
        return None
    with io.open(p, "r", encoding="utf-8") as f:
        return [ln.rstrip("\n") for ln in f if ln.strip()]


def test_log_event_via_handler_chain_writes_line(log_dir):
    L.log_event("[agent] hello-chain")
    lines = _lines(log_dir)
    assert lines is not None, "handler 链必须落盘"
    hit = [ln for ln in lines if ln.endswith("[agent] hello-chain")]
    assert len(hit) == 1
    assert re.match(r"^" + _TS_RE + r" \[agent\] hello-chain$", hit[0]), "时间戳行格式必须逐字保持"


def test_log_event_run_prefix_via_chain(log_dir):
    """[run=<id>] 前缀语义（v1.0.755）在 handler 链下不变。"""
    tok = _RT.bind("probe-800")
    try:
        L.log_event("[agent] with-run")
    finally:
        _RT.unbind(tok)
    lines = _lines(log_dir)
    assert any(re.search(r"^" + _TS_RE + r" \[run=probe-800\] \[agent\] with-run$", ln)
               for ln in lines)


def test_rotation_aligns_1mb_x5(log_dir):
    """轮转口径：写超 1MB → companion.log.1 出现（与旧手工轮转同名）。"""
    big = "x" * 600_000
    L.log_event("[t] " + big)          # ~600KB，未超阈
    L.log_event("[t] " + big)          # 累计 >1MB → RFH 轮转
    assert os.path.isfile(os.path.join(log_dir, "companion.log.1")), \
        "1MB 阈值轮转必须产生 companion.log.1（旧实现同命名）"


def test_gate_closed_buffers_in_memory_no_disk(tmp_path, monkeypatch):
    d = str(tmp_path / "日志")
    monkeypatch.setattr(paths, "companion_log_dir", lambda: d)
    monkeypatch.setattr(paths, "workspace_ready", lambda: False)
    before = L.early_log_count()
    L.log_event("[agent] while-gate-closed")
    assert L.early_log_count() == before + 1, "闸门关闭必须进内存缓冲"
    assert not os.path.exists(os.path.join(d, "companion.log")), "闸门关闭不得落盘"
    # 开闸 + 补写：一行不丢
    monkeypatch.setattr(paths, "workspace_ready", lambda: True)
    n = L.flush_early_logs()
    assert n >= 1
    lines = _lines(d)
    assert lines is not None and any("[agent] while-gate-closed" in ln for ln in lines)


def test_log_event_thread_safe_from_plain_thread(log_dir):
    """pywebview 线程是普通 Thread（不继承 contextvars）——log_event 必须直调安全。"""
    errors = []

    def _worker():
        try:
            for i in range(20):
                L.log_event("[wv] thread-line-%d" % i)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=_worker) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errors == [], "普通 Thread 直调 log_event 不得抛异常（%r）" % errors
    lines = _lines(log_dir)
    assert sum(1 for ln in lines if "[wv] thread-line-" in ln) == 80, "4×20 条一行不丢"
