# -*- coding: utf-8 -*-
"""tests/unit/test_run_trace_buffering.py — P1-1 行为锁（v1.0.800）。

record() 热路径改内存缓冲：每 FLUSH_BATCH(16) 条 / error / abort 事件 / run 结束时
一次 open/append/close 批量落盘。锁住四条行为：
  · N-1 条 → 盘上无内容；第 N 条 → 盘上可见（批量阈值恰好）；
  · error / abort 事件即时 flush（取证价值，不等批量）；
  · flush 失败保留缓冲，恢复后可补写（不丢事件）；
  · read_run / list_runs 读前落盘（在途事件不丢，既有契约测试全绿的依据）。
runs/ 保留策略（prune_runs）复用 services.retention 口径：归档不删、日历天节流、
days=0/缺省配置 0 = 空操作。
"""
import io
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import run_trace as RT  # noqa: E402
from core import paths  # noqa: E402

_RID = "20261201-120000-cccccccc"
_OLD_RID = "20200101-000000-aaaaaaaa"   # 远早于任何保留窗口的日期前缀


@pytest.fixture
def runs_dir(tmp_path, monkeypatch):
    """runs/ 改道临时目录 + 节流/配置依赖全部中和（默认配置即关闭，双保险）。"""
    import core.config_store as CS
    monkeypatch.setattr(paths, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(RT, "_last_prune_day", None)
    # 真实 config.json 无 backup_retention_days（sec_cfg 默认 0=关）——这里再钉死一层，
    # 防止哪天有人在开发机上把保留打开后，本文件的历史日期 run 被真的归档走。
    monkeypatch.setattr(CS, "load_config",
                        lambda: {"security": {"backup_retention_days": 0}})
    RT._buffers.clear()   # 用例间隔离：上一用例的残留不得冲进本用例的 tmp 目录
    yield str(tmp_path)
    RT._buffers.clear()


def _file_lines(base, rid):
    p = RT.run_path(rid)
    if not os.path.isfile(p):
        return None
    with io.open(p, "r", encoding="utf-8") as f:
        return [ln for ln in f if ln.strip()]


# ---------- 批量阈值：N-1 无盘、第 N 条落盘 ----------

def test_n_minus_1_events_not_on_disk(runs_dir):
    for i in range(RT.FLUSH_BATCH - 1):
        assert RT.record("sse", run_id=_RID, i=i) is True
    assert _file_lines(runs_dir, _RID) is None, "15 条未达阈值不得落盘"
    assert len(RT._buffers[_RID]) == RT.FLUSH_BATCH - 1


def test_nth_event_triggers_batch_flush(runs_dir):
    for i in range(RT.FLUSH_BATCH):
        assert RT.record("sse", run_id=_RID, i=i) is True
    lines = _file_lines(runs_dir, _RID)
    assert lines is not None and len(lines) == RT.FLUSH_BATCH
    assert _RID not in RT._buffers, "落盘成功后缓冲必须清空"
    # 盘上内容可读回且顺序保持
    events = RT.read_run(_RID)
    assert [e.get("i") for e in events] == list(range(RT.FLUSH_BATCH))


def test_batch_boundary_fires_exactly_at_16(runs_dir):
    """反向锁：第 15 条落盘=性能回退（每 token 热路径又变单写）。"""
    for i in range(RT.FLUSH_BATCH - 1):
        RT.record("sse", run_id=_RID, i=i)
    assert not os.path.exists(RT.run_path(_RID))


# ---------- error / abort 即时 flush ----------

def test_error_event_flushes_immediately(runs_dir):
    assert RT.record("sse", run_id=_RID, type="error", code="error") is True
    lines = _file_lines(runs_dir, _RID)
    assert lines is not None and len(lines) == 1, "error 事件必须即时落盘"


def test_aborted_code_flushes_immediately(runs_dir):
    RT.record("sse", run_id=_RID, i=1)          # 先攒一条普通事件
    RT.record("sse", run_id=_RID, code="aborted")
    lines = _file_lines(runs_dir, _RID)
    assert lines is not None and len(lines) == 2, "abort 事件即时 flush 把前序事件一并带出"


def test_ok_false_is_error_event(runs_dir):
    RT.record("run_end", run_id=_RID, ok=False)
    assert _file_lines(runs_dir, _RID) is not None


# ---------- flush 失败保留缓冲、恢复后补写 ----------

def test_flush_failure_keeps_buffer_and_retries(runs_dir, monkeypatch):
    """盘满模拟：批量 flush 失败 → 缓冲全保留 → 恢复后补写、一条不丢。

    v1.0.800 修复（hermetic）：原实现用 `monkeypatch.undo()` 做测试中途还原——它把
    runs_dir fixture 的 workspace_root 桩也一并撤销，恢复阶段直接写进【真实产物库】：
    首次单跑留下 runs/ 残留后，之后单跑/整文件跑必红（`assert lines is None` 撞上
    残留文件），只有混批时恰好借到别的测试文件模块级泄漏的桩才能过。
    现：全程困在 tmp 目录；「恢复」= 重新 setattr 回真实 makedirs（不再 undo），
    测试结束由 fixture 统一还原。同时把失败做成真的——原 `_boom` 窗口内只录 1 条
    （远未达批量阈值），flush 根本不会发生，失败路径实为空模拟（假绿）。"""
    def _boom(*a, **k):
        raise PermissionError("盘满（模拟）")
    monkeypatch.setattr(RT, "_log_failure", lambda m: None)   # 失败留痕不写真实日志
    _real_makedirs = os.makedirs
    monkeypatch.setattr(os, "makedirs", _boom)
    try:
        for i in range(RT.FLUSH_BATCH):   # 第 16 条触发批量 flush，必须失败
            assert RT.record("sse", run_id=_RID, i=i) is True, "record 入缓冲本身不得抛"
        assert RT.flush_run(_RID) == 0, "flush 失败必须返回 0"
    finally:
        # 盘恢复：重新 setattr 回真实 makedirs（LIFO 双还原幂等，测试末 fixture 再还原一次）
        monkeypatch.setattr(os, "makedirs", _real_makedirs)
    assert len(RT._buffers[_RID]) == RT.FLUSH_BATCH, "flush 失败必须整批保留缓冲"
    assert _file_lines(runs_dir, _RID) is None, "flush 失败时一行都不得落盘"
    assert RT.flush_run(_RID) == RT.FLUSH_BATCH, "恢复后保留的缓冲必须补写成功"
    lines = _file_lines(runs_dir, _RID)
    assert lines is not None and len(lines) == RT.FLUSH_BATCH, "失败前的事件必须补写，不丢"
    assert "i\": 0" in lines[0], "补写的第一行必须是失败前录的第一条"


def test_flush_run_returns_count_and_idempotent(runs_dir):
    for i in range(3):
        RT.record("sse", run_id=_RID, i=i)
    assert RT.flush_run(_RID) == 3
    assert RT.flush_run(_RID) == 0, "空缓冲重复 flush 不得产生空文件"


# ---------- 读前落盘（契约兼容：既有 record<16 条后 read_run/list_runs 仍可见） ----------

def test_read_run_flushes_first(runs_dir):
    for i in range(3):
        RT.record("sse", run_id=_RID, i=i)
    events = RT.read_run(_RID)
    assert len(events) == 3, "read_run 必须读前落盘，在途事件不丢"
    assert _RID not in RT._buffers


def test_list_runs_flushes_all(runs_dir):
    for rid in ("20261201-110000-bbbbbbbb", "20261201-120000-cccccccc"):
        RT.record("chat_start", run_id=rid)
    assert RT.list_runs() == ["20261201-120000-cccccccc", "20261201-110000-bbbbbbbb"]


# ---------- prune_runs：runs/ 保留（归档不删、节流、默认关闭） ----------

def test_prune_moves_expired_to_archive(runs_dir):
    d = os.path.join(runs_dir, "runs")
    os.makedirs(d)
    old = os.path.join(d, _OLD_RID + ".jsonl")
    with io.open(old, "w", encoding="utf-8") as f:
        f.write('{"event":"x"}\n')
    rep = RT.prune_runs(days=30, ws_root=runs_dir)
    assert rep["moved"] == [_OLD_RID + ".jsonl"] and not rep["skipped"]
    assert rep["total_bytes"] > 0
    assert not os.path.exists(old), "只移不删：原文件必须已移走"
    arch = os.path.join(runs_dir, "runs归档", "20200101", _OLD_RID + ".jsonl")
    assert os.path.isfile(arch), "归档目录名 = 日期前缀（retention 同构）"


def test_prune_keeps_recent_files(runs_dir):
    d = os.path.join(runs_dir, "runs")
    os.makedirs(d)
    with io.open(os.path.join(d, _RID + ".jsonl"), "w", encoding="utf-8") as f:
        f.write('{"event":"x"}\n')
    rep = RT.prune_runs(days=30, ws_root=runs_dir)
    assert rep["moved"] == []
    assert os.path.isfile(os.path.join(d, _RID + ".jsonl"))


def test_prune_days_zero_is_noop(runs_dir):
    d = os.path.join(runs_dir, "runs")
    os.makedirs(d)
    with io.open(os.path.join(d, _OLD_RID + ".jsonl"), "w", encoding="utf-8") as f:
        f.write('{"event":"x"}\n')
    assert RT.prune_runs(days=0, ws_root=runs_dir)["moved"] == []
    assert os.path.isfile(os.path.join(d, _OLD_RID + ".jsonl")), "0=关：一个字节都不动"


def test_prune_same_name_conflict_skipped(runs_dir):
    d = os.path.join(runs_dir, "runs")
    arch = os.path.join(runs_dir, "runs归档", "20200101")
    os.makedirs(d)
    os.makedirs(arch)
    with io.open(os.path.join(arch, _OLD_RID + ".jsonl"), "w", encoding="utf-8") as f:
        f.write("archive-side\n")
    with io.open(os.path.join(d, _OLD_RID + ".jsonl"), "w", encoding="utf-8") as f:
        f.write("src-side\n")
    rep = RT.prune_runs(days=30, ws_root=runs_dir)
    assert rep["skipped"] == ["20200101/" + _OLD_RID + ".jsonl"]
    assert rep["moved"] == []
    assert os.path.isfile(os.path.join(d, _OLD_RID + ".jsonl")), "冲突时源文件保留"


def test_prune_throttled_once_per_calendar_day(runs_dir):
    d = os.path.join(runs_dir, "runs")
    os.makedirs(d)
    with io.open(os.path.join(d, _OLD_RID + ".jsonl"), "w", encoding="utf-8") as f:
        f.write('{"event":"x"}\n')
    first = RT.prune_runs(days=30, ws_root=runs_dir)
    assert first["moved"], "当天第一次必须执行"
    second = RT.prune_runs(days=30, ws_root=runs_dir)
    assert second == {"moved": [], "skipped": [], "total_bytes": 0}, "日历天节流：当天第二次空操作"


def test_prune_default_days_reads_security_config(runs_dir, monkeypatch):
    import core.config_store as CS
    d = os.path.join(runs_dir, "runs")
    os.makedirs(d)
    with io.open(os.path.join(d, _OLD_RID + ".jsonl"), "w", encoding="utf-8") as f:
        f.write('{"event":"x"}\n')
    monkeypatch.setattr(CS, "load_config", lambda: {"security": {"backup_retention_days": 30}})
    RT._last_prune_day = None
    rep = RT.prune_runs(ws_root=runs_dir)   # days=None → 读配置
    assert rep["moved"] == [_OLD_RID + ".jsonl"], "days 缺省必须读 security.backup_retention_days"


def test_flush_hook_invokes_prune(runs_dir, monkeypatch):
    """挂点锁：flush_run 写成功后触发一次 prune_runs（自动参数、走全局配置口径）。"""
    seen = []
    monkeypatch.setattr(RT, "prune_runs", lambda *a, **k: seen.append((a, k)) or {"moved": [], "skipped": [], "total_bytes": 0})
    for i in range(RT.FLUSH_BATCH):
        RT.record("sse", run_id=_RID, i=i)
    assert len(seen) == 1 and seen[0][0] == () and seen[0][1] == {}, "批量 flush 后必须触发一次 retention 钩子"
