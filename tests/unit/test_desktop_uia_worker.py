# -*- coding: utf-8 -*-
"""P2-22（v1.0.800）行为测试：ui_ops 专用 UIA worker 线程 + COM 公寓地基。

覆盖（全部 mock 系统调用，不碰真实桌面/pywinauto/COM）：
- COM 公寓幂等初始化（monkeypatch _co_initialize_ex）与
  接受/拒绝的 HRESULT 语义（S_OK / S_FALSE / RPC_E_CHANGED_MODE /
  RPC_E_TOO_LATE 视为成功，其它 fail-closed）；
- 后端线程亲和断言（_owner_tid：跨线程调用立断，而非旧模块级单例那样
  被多线程静默共享）；
- worker 路径：超时返回结构化错误（不无限等）、busy 快速失败（挂死调用
  未结束前的新提交立即拒绝）、abort 检查点（派发前 + 等待循环内）、
  worker 线程上完成 COM 初始化（tid 断言）、注入后端直连不建 worker、
  worker 异常 → 结构化错误。
worker 线程路径（daemon 线程、无消息泵上的 UIA）的实机冒烟登记
docs/deferred.md D12，不在本文件范围。
"""
import os
import sys
import time
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from desktop import ui_ops   # noqa: E402


@pytest.fixture
def fresh(monkeypatch):
    """清 COM 初始化记录表（测试后还原）+ 复位 worker 单例 + 中性化默认
    abort 探针（避免拉进 agent_tools.dispatch 的重依赖链）。"""
    orig_tids = set(ui_ops._com_inited_tids)
    ui_ops._com_inited_tids.clear()
    monkeypatch.setattr(ui_ops, "_uia_worker", None)
    monkeypatch.setattr(ui_ops, "_default_abort_check", lambda: None)
    yield ui_ops
    ui_ops._com_inited_tids.clear()
    ui_ops._com_inited_tids.update(orig_tids)


class _HrRecorder:
    """_co_initialize_ex 替身：记录调用线程 tid，返回预设 HRESULT。"""

    def __init__(self, hr):
        self.hr = hr
        self.calls = []

    def __call__(self):
        self.calls.append(threading.get_ident())
        return self.hr


# ---------- COM 公寓初始化（P2-22b） ----------


class TestComInit:
    def test_idempotent_per_thread(self, fresh, monkeypatch):
        rec = _HrRecorder(0)
        monkeypatch.setattr(ui_ops, "_co_initialize_ex", rec)
        tid = threading.get_ident()
        ui_ops._init_com_apartment()
        ui_ops._init_com_apartment()
        assert rec.calls == [tid], "同线程第二次调用不应再初始化（幂等）"
        assert tid in ui_ops._com_inited_tids

    @pytest.mark.parametrize("hr", [
        0, 1,                       # S_OK / S_FALSE
        ui_ops._RPC_E_CHANGED_MODE,  # 已被按别的公寓型初始化
        ui_ops._RPC_E_TOO_LATE,      # 公寓已初始化（如 import pywinauto 自身）
    ])
    def test_preinitialized_hr_accepted(self, fresh, monkeypatch, hr):
        rec = _HrRecorder(hr)
        monkeypatch.setattr(ui_ops, "_co_initialize_ex", rec)
        tid = threading.get_ident()
        for _ in range(2):
            ui_ops._com_inited_tids.discard(tid)
            ui_ops._init_com_apartment()   # 均不得抛错
            assert rec.calls and rec.calls[-1] == tid
        assert tid in ui_ops._com_inited_tids

    def test_failing_hr_raises_and_not_marked(self, fresh, monkeypatch):
        e_fail = 0x80004005 - 0x100000000   # E_FAIL（有符号 int32）
        monkeypatch.setattr(ui_ops, "_co_initialize_ex", _HrRecorder(e_fail))
        tid = threading.get_ident()
        with pytest.raises(RuntimeError, match="CoInitializeEx 失败"):
            ui_ops._init_com_apartment()
        assert tid not in ui_ops._com_inited_tids, "失败线程不得标记为已初始化"


def test_cross_thread_backend_call_guard():
    """P2-22a：实例绑定创建线程——跨线程调用立断（而非静默跨公寓共享）。"""
    be = ui_ops.PywinautoBackend.__new__(ui_ops.PywinautoBackend)
    be._owner_tid = -1          # 模拟「在另一线程创建」
    be._desktop = object()
    with pytest.raises(RuntimeError, match="禁止跨线程调用"):
        be.list_windows()


# ---------- 专用 UIA worker 线程（P2-22①②③） ----------


class _BlockingBackend:
    """list_windows / iter_controls 瞬时；invoke 阻塞 block_s 秒（模拟挂死 COM 调用）。"""

    def __init__(self, block_s):
        self.block_s = block_s
        self.calls = []
        self.win = ui_ops.WinInfo(title="记事本", cls="Notepad", pid=4242,
                                  proc="notepad.exe", rect=(0, 0, 800, 600),
                                  handle=object())

    def _ctrl(self):
        return ui_ops.CtrlInfo(type="Button", name="OK", visible=True,
                               enabled=True, rect=(0, 0, 50, 20), handle=object())

    def list_windows(self):
        self.calls.append("list_windows")
        return [self.win]

    def iter_controls(self, win):
        self.calls.append("iter_controls")
        return [self._ctrl()]

    def invoke(self, ctrl):
        self.calls.append("invoke")
        time.sleep(self.block_s)
        return True, "invoke", "OK"


class _SimpleBackend:
    def list_windows(self):
        return []


class _BoomBackend:
    def list_windows(self):
        raise RuntimeError("boom")


def test_timeout_returns_structured_error(fresh, monkeypatch):
    """挂死的 UIA 调用：调用方到点即返回超时错误，不再钉死（P2-22c）。"""
    be = _BlockingBackend(block_s=10.0)
    monkeypatch.setattr(ui_ops, "_get_backend", lambda: be)
    t0 = time.monotonic()
    res = ui_ops.desktop_click("1", "OK", timeout=0.5)
    dt = time.monotonic() - t0
    assert res["ok"] is False
    assert "UIA 调用超时" in res["error"]
    assert dt < 10, "超时应立刻返回，不等挂死调用收尾"
    assert be.calls.count("invoke") == 1, "调用应已派发，只是等待方放弃"


def test_busy_fail_fast_after_timeout(fresh, monkeypatch):
    """超时放弃后 worker 仍忙：新提交立即 busy 失败（不排队堆积）；
    挂死调用完成后恢复正常派发。"""
    be = _BlockingBackend(block_s=1.0)
    monkeypatch.setattr(ui_ops, "_get_backend", lambda: be)
    r1 = ui_ops.desktop_click("1", "OK", timeout=0.3)
    assert r1["ok"] is False and "UIA 调用超时" in r1["error"]
    t0 = time.monotonic()
    r2 = ui_ops.desktop_click("1", "OK", timeout=5)
    assert r2["ok"] is False and "UIA worker 忙" in r2["error"]
    assert time.monotonic() - t0 < 1.0, "busy 应快速失败，不进入等待队列"
    worker = ui_ops._uia_worker
    deadline = time.monotonic() + 10
    while worker is not None and worker._busy is not None \
            and time.monotonic() < deadline:
        time.sleep(0.05)
    assert worker is not None and worker._busy is None, "挂死调用应已结束"
    r3 = ui_ops.desktop_click("1", "OK", timeout=5)
    assert r3["ok"] is True, "worker 空出后调用应成功：%s" % r3


def test_abort_before_dispatch(fresh, monkeypatch):
    """abort 在派发前被检查到：连后端调用都不发生（复用现有 abort 基建）。"""
    be = _BlockingBackend(block_s=10.0)
    monkeypatch.setattr(ui_ops, "_get_backend", lambda: be)
    res = ui_ops.desktop_click("1", "OK", abort_check=lambda: True)
    assert res["ok"] is False
    assert "任务已停止" in res["error"]
    assert be.calls == [], "已停止的任务不应派发任何后端调用"


def test_abort_during_wait(fresh, monkeypatch):
    """等待循环内的 abort 检查点：挂死调用进行中发现停止 → 立即放弃返回。"""
    be = _BlockingBackend(block_s=0.8)
    monkeypatch.setattr(ui_ops, "_get_backend", lambda: be)
    start = time.monotonic()

    def ac():
        return time.monotonic() - start > 0.4

    t0 = time.monotonic()
    res = ui_ops.desktop_click("1", "OK", timeout=30, abort_check=ac)
    dt = time.monotonic() - t0
    assert res["ok"] is False
    assert "任务已停止" in res["error"]
    assert dt < 5, "发现 abort 应立即放弃，不等 30s 超时"


def test_worker_thread_inits_com(fresh, monkeypatch):
    """COM 初始化发生在 worker 线程上（不是调用方线程）——公寓与后端同线程。"""
    rec = _HrRecorder(0)
    monkeypatch.setattr(ui_ops, "_co_initialize_ex", rec)
    monkeypatch.setattr(ui_ops, "_get_backend", lambda: _SimpleBackend())
    res = ui_ops.list_desktop_windows()
    assert res["ok"] is True
    assert len(rec.calls) == 1, "worker 就绪时初始化一次"
    assert rec.calls[0] != threading.get_ident(), "COM 应在 worker 线程初始化"
    assert rec.calls[0] in ui_ops._com_inited_tids


def test_injected_backend_bypasses_worker(fresh):
    """注入后端（测试缝）直连：同步调用、不启动 worker（现有单测缝不变）。"""
    res = ui_ops.list_desktop_windows(backend=_SimpleBackend())
    assert res["ok"] is True and res["count"] == 0
    assert ui_ops._uia_worker is None, "注入后端直连，不应创建 worker"


def test_get_backend_injection_priority(monkeypatch):
    """set_backend 注入 > per-thread 缓存（生产路径）。"""
    fake = object()
    monkeypatch.setattr(ui_ops, "_backend", fake)
    assert ui_ops._get_backend() is fake


def test_worker_exception_structured_error(fresh, monkeypatch):
    """worker 上的后端异常 → 结构化错误串（不裸抛到调用方线程）。"""
    monkeypatch.setattr(ui_ops, "_get_backend", lambda: _BoomBackend())
    res = ui_ops.list_desktop_windows()
    assert res["ok"] is False
    assert "UIA 调用失败" in res["error"] and "boom" in res["error"]
