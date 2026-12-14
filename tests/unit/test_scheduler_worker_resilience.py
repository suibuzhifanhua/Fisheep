# -*- coding: utf-8 -*-
"""tests/unit/test_scheduler_worker_resilience.py — P1-4b 行为锁（v1.0.800）。

两条消费线程（串行 worker + run_now worker）原先**完全裸奔**：任何未捕获异常
（running=True 的 _mark 抛错、except 分支的 _mark 抛错、finally 里 notify 导入抛错）
当场杀死线程，之后到点任务永久无人消费，running 徽标 / _running_flag 永久卡死
（该任务此后到点与手动都判"正在执行"被忽略）。锁住：
  · _mark 抛异常不杀串行 worker：下一个 job 照常被消费，线程存活；
  · except 分支里 _mark 抛异常同样不杀循环；
  · run_now worker：任意环节抛错不外泄、_running_flag 必释放。
"""
import datetime
import os
import sys
import threading
import time
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import services.scheduler as S  # noqa: E402


def _wait_until(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def _push(ids):
    with S._tick_queue_lock:
        for sid in ids:
            S._tick_queue.append({"it": {"id": sid, "name": sid},
                                  "cfg": None, "now": datetime.datetime.now()})
    S._tick_wakeup.set()


@pytest.fixture
def quiet(monkeypatch):
    """中和日志 / 静默模式 / 企微推送 + 清空队列与防重标记，不碰真实外部功能。"""
    import core.config_store as CS
    import services.event_notify as EN
    runs = []
    monkeypatch.setattr(S, "log_event", lambda msg: None)
    monkeypatch.setattr(S, "_run_one",
                        lambda it, cfg: runs.append(it["id"]) or {"text": "t", "status": "ok", "note": ""})
    monkeypatch.setattr(CS, "silent_mode", lambda: True)      # 跳过真实 Toast / 托盘气泡
    monkeypatch.setattr(EN, "notify_event", lambda *a, **k: None)
    S._tick_queue.clear()
    S._running_flag.clear()
    yield runs
    S._tick_queue.clear()
    S._running_flag.clear()


def test_serial_worker_survives_throwing_mark(quiet, monkeypatch):
    """行为锁 A：_mark 恒抛 → 旧实现 worker 死于 job 1；新实现必须消费完 job 2 且线程存活。"""
    marks = []

    def _boom(*a, **k):
        marks.append((a, k))
        raise OSError("盘写失败（模拟）")

    monkeypatch.setattr(S, "_mark", _boom)
    _push(["sidA", "sidB"])
    t = threading.Thread(target=S._serial_worker, daemon=True)
    t.start()
    try:
        # mark(running=True) 抛错 → 任务本体不执行，改数「mark 尝试次数」：
        # 每 job 两次（running=True + 兜底清徽标），两个 job 共 ≥4 次 = 两个 job 都被消费过
        assert _wait_until(lambda: len(marks) >= 4), "mark 抛错后必须继续消费下一个 job"
        assert t.is_alive(), "worker 不得被 _mark 异常杀死"
    finally:
        with S._tick_queue_lock:
            leftover = len(S._tick_queue)
            S._tick_queue.clear()
    assert leftover == 0, "两个 job 必须都被消费掉"


def test_serial_worker_survives_error_branch_mark(quiet, monkeypatch):
    """行为锁 B：_run_one 抛错走 except 分支，该分支里的 _mark(status=error) 再抛
    → 旧实现异常带出 except 杀死 worker；新实现必须继续消费。"""
    calls = []

    def _run_boom(it, cfg):
        calls.append(it["id"])
        raise ValueError("任务执行失败（模拟）")

    def _mark_sel(*a, **k):
        if k.get("status") == "error":
            raise OSError("mark 落盘失败（模拟）")

    monkeypatch.setattr(S, "_run_one", _run_boom)   # 覆盖 quiet 的打桩
    monkeypatch.setattr(S, "_mark", _mark_sel)
    _push(["sidC", "sidD"])
    t = threading.Thread(target=S._serial_worker, daemon=True)
    t.start()
    try:
        assert _wait_until(lambda: len(calls) == 2), "except 分支 mark 抛错不得杀死循环"
        assert t.is_alive()
    finally:
        S._tick_queue.clear()
        S._running_flag.clear()
    assert S._running_flag == set(), "防重标记必须全部释放（finally + 兜底双保险）"


def test_serial_worker_malformed_job_not_fatal(quiet, monkeypatch):
    """行为锁 C：job 结构损坏（缺键）也不得杀死循环——后续 job 照常消费。"""
    with S._tick_queue_lock:
        S._tick_queue.append({"cfg": None, "now": datetime.datetime.now()})   # 缺 "it"
        S._tick_queue.append({"it": {"id": "sidE", "name": "E"},
                              "cfg": None, "now": datetime.datetime.now()})
    S._tick_wakeup.set()
    t = threading.Thread(target=S._serial_worker, daemon=True)
    t.start()
    try:
        assert _wait_until(lambda: len(quiet) == 1), "损坏 job 之后的 job 必须仍被消费"
        assert t.is_alive()
    finally:
        S._tick_queue.clear()


def _run_now_sync(monkeypatch):
    """把 run_now 起的线程换成「只捕获 target 不启动」的假线程，返回 (captured, runs)。"""
    monkeypatch.setattr(S, "list_schedules",
                        lambda: [{"id": "sidN", "name": "N", "prompt": "p",
                                 "cron": "daily 09:00", "enabled": True}])
    runs = []

    def _run_ok(it, cfg):
        runs.append(it["id"])
        return {"text": "t", "status": "ok", "note": ""}

    monkeypatch.setattr(S, "_run_one", _run_ok)
    captured = []

    class _FakeThread:
        def __init__(self, target=None, daemon=None, name=None):
            captured.append(target)

        def start(self):
            pass   # 不真正起线程，测试体里同步执行 worker 主体

    monkeypatch.setattr(S, "threading", types.SimpleNamespace(Thread=_FakeThread))
    return captured, runs


def test_run_now_worker_error_branch_mark_throws(quiet, monkeypatch):
    """行为锁 D1：任务跑完后收尾 _mark(status=ok) 抛错 → except 分支的
    _mark(status=error) 再抛也不得外泄、_running_flag 必释放。
    旧实现：except 分支里的 _mark 裸奔，异常直接带出 worker 主体。"""
    captured, runs = _run_now_sync(monkeypatch)

    def _mark_sel(*a, **k):
        if "status" in k:      # 收尾 mark（ok/error）抛，running=True 的放行
            raise OSError("mark 落盘失败（模拟）")

    monkeypatch.setattr(S, "_mark", _mark_sel)
    assert S.run_now("sidN", cfg=None) is True
    assert len(captured) == 1
    captured[0]()   # 旧实现：这里直接外泄 OSError
    assert runs == ["sidN"], "任务本体必须已执行"
    assert "sidN" not in S._running_flag, "任何路径下 _running_flag 必须释放"


def test_run_now_worker_running_mark_throws_no_leak(quiet, monkeypatch):
    """行为锁 D2：running=True 的 _mark 抛错 → 旧实现 worker 主体直接炸、
    _running_flag 永不释放（此后该任务到点/手动全被判"正在执行"忽略）。
    新实现：不外泄、标记必释放（任务本轮放弃，错误已记日志）。"""
    captured, runs = _run_now_sync(monkeypatch)

    def _boom(*a, **k):
        raise OSError("mark 落盘失败（模拟）")

    monkeypatch.setattr(S, "_mark", _boom)
    assert S.run_now("sidN", cfg=None) is True
    captured[0]()   # 旧实现：mark(running=True) 的 OSError 直接外泄到这里
    assert runs == [], "徽标写不进去时本轮放弃是既定降级（不得静默跑半截）"
    assert "sidN" not in S._running_flag, "任何路径下 _running_flag 必须释放"
