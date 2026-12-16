# -*- coding: utf-8 -*-
"""tests/unit/test_procstop_behavior.py — v1.0.800 进程/工具域行为锁测试。

全 mock 系统调用断言序列（无真实长 sleep、无真实子进程；taskkill/Popen 均为
记录型假件）：
- P1-6③ pc_run stop：pane 停止信号命中 → taskkill /F /T /PID（参数含 pid）被调
  + 返回结构化 stopped 结果（agent 可感知，不是裸 timeout）；
- P1-6④ pc_run 超时：挂死进程 → 超时后 taskkill /F /T 被调（杀进程树，
  不只 p.kill()）；
- 轮询非忙等：300s 上限内 stop 信号 ≤1s 响应（快轮询粒度、真时钟测响应时长）；
- P2-15：单 pane 停止只关本 pane 的 LLM 连接（其它 pane / 无 scope 的后台
  连接不受影响）；全停（代次 +1）仍全关；无参 + 无停止态 = 旧全关（契约兼容）；
- P2-18：两线程并发 ensure_binding → 拉起恰好一次（Popen 一次、无重复杀、
  不误杀刚拉起的新实例）；
- P2-19：audit_read 3 行含 1 坏行 → 返回 2 条 + 留痕被调；空文件返回 []；
- P2-20：fake LLM 在飞期间 _AUTO_FIX_LOCK 不被持有（另一线程能拿锁读状态）、
  同任务重入被拒、源码写盘无 tmp 残留（tmp+os.replace 原子写）。
"""
import json
import os
import subprocess as sp
import sys
import threading
import time
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WIN = (sys.platform == "win32")
WIN_ONLY = pytest.mark.skipif(not WIN, reason="仅 Windows（pc_run/taskkill 域）")


# ---------- 通用假件：挂死的 Popen + 记录型 taskkill ----------
class _HangPipe(object):
    """挂死进程的管道：readline 阻塞到 killed 事件（安全阀 30s），然后 EOF。"""

    def __init__(self, killed):
        self.killed = killed

    def readline(self):
        self.killed.wait(30)
        return b""


class _FakeProc(object):
    _next_pid = [43000]

    def __init__(self, *a, **k):
        self.pid = _FakeProc._next_pid[0]
        _FakeProc._next_pid[0] += 1
        self.killed = threading.Event()
        self.returncode = None
        self.stdout = _HangPipe(self.killed)
        self.stderr = _HangPipe(self.killed)

    def poll(self):
        if self.killed.is_set():
            self.returncode = 1   # 与真 Popen 一致：poll 置 returncode
            return 1
        return None

    def kill(self):
        self.killed.set()

    def communicate(self, timeout=None):
        raise AssertionError("轮询路径不应再走 communicate 整段阻塞")


def _make_taskkill_recorder(monkeypatch, target_subprocess, kill_procs):
    """记录型 taskkill：断言走 /F /T /PID 语义，成功后把假进程置死（读线程收 EOF）。"""
    calls = []

    def fake_run(cmd, *a, **k):
        calls.append(list(cmd))
        for p in kill_procs:
            p.kill()
        return sp.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(target_subprocess, "run", fake_run)
    return calls


@WIN_ONLY
def test_pc_run_stop_kills_tree_and_reports_stopped(monkeypatch):
    """P1-6③：stop 命中 → taskkill /F /T /PID（含 pid）+ stopped 结构化结果。"""
    import agent_tools.os_ops as OOS
    import agent_tools.dispatch as DISP
    import agent.session as SESSION

    procs = []

    def fake_popen(*a, **k):
        procs.append(_FakeProc(*a, **k))
        return procs[-1]

    monkeypatch.setattr(OOS.subprocess, "Popen", fake_popen)
    calls = _make_taskkill_recorder(monkeypatch, OOS.subprocess, procs)

    DISP.set_current_pane("paneX")
    SESSION._set_abort("paneX", True)
    try:
        r = OOS.pc_run("echo stopme", shell="cmd", cfg={})
    finally:
        SESSION._set_abort("paneX", False)
        DISP.set_current_pane(None)

    assert procs, "Popen 应被调用（假件）"
    pid = procs[0].pid
    assert r.get("stopped") is True, r
    assert r.get("timed_out") is False, "停止不能报成超时（裸 timeout 会让模型误判命令太慢）"
    assert r.get("ok") is False
    assert "note" in r and r["note"]
    # taskkill 恰好一次且带 /F /T /PID <pid>（杀整棵进程树）
    assert len(calls) == 1, calls
    cmd = calls[0]
    assert cmd[0].lower().endswith("taskkill.exe") or cmd[0] == "taskkill"
    assert "/T" in cmd and "/F" in cmd and str(pid) in cmd, cmd
    # 活跃进程表已注销
    assert pid not in OOS._ACTIVE_PROCS


@WIN_ONLY
def test_pc_run_timeout_kills_tree(monkeypatch):
    """P1-6④：超时 → taskkill /F /T /PID 被调（旧实现只 p.kill() 直接子进程）。"""
    import agent_tools.os_ops as OOS
    import agent_tools.dispatch as DISP

    procs = []
    monkeypatch.setattr(OOS.subprocess, "Popen",
                       lambda *a, **k: (procs.append(_FakeProc(*a, **k)) or procs[-1]))
    calls = _make_taskkill_recorder(monkeypatch, OOS.subprocess, procs)
    DISP.set_current_pane(None)   # 无 pane 上下文 → 只走超时保护

    t0 = time.monotonic()
    r = OOS.pc_run("echo hangme", shell="cmd", cfg={}, timeout=5)
    dt = time.monotonic() - t0

    assert procs and r.get("timed_out") is True, r
    assert r.get("stopped") is False
    assert dt < 10, "最小超时 5s + 杀树/等待收尾，不应显著超 10s（旧实现收尾无界）"
    assert len(calls) == 1, calls
    cmd = calls[0]
    assert "/T" in cmd and str(procs[0].pid) in cmd, cmd
    assert procs[0].pid not in OOS._ACTIVE_PROCS


def test_polling_stop_responds_within_1s(monkeypatch):
    """轮询非忙等 + 响应粒度：300s 上限内 stop 信号 ≈1s 内响应（快轮询粒度）。"""
    import agent_tools.os_ops as OOS

    procs = []
    calls = _make_taskkill_recorder(monkeypatch, OOS.subprocess, procs)
    p = _FakeProc()
    procs.append(p)
    start = time.monotonic()

    def hook():
        return (time.monotonic() - start) >= 0.2   # 0.2s 时用户点了停止

    t0 = time.monotonic()
    out_b, err_b, status = OOS._communicate_polling(p, timeout=300,
                                                    stop_hook=hook, poll_interval=0.5)
    dt = time.monotonic() - t0
    assert status == "stopped", status
    assert dt < 1.5, "poll_interval=0.5 时停止响应应 <1.5s（实测 %.3fs）" % dt
    assert len(calls) == 1 and str(p.pid) in calls[0], calls
    assert p.poll() == 1, "收尾应 reap（returncode 可取）"


# ---------- P2-15：LLM 停止作用域收窄 ----------
def test_p2_15_abort_scope_narrowing(monkeypatch):
    import llm_client as LLMC
    import agent.session as SESSION

    monkeypatch.setattr(LLMC, "_clear_http_pool", lambda: None)
    with LLMC._ACTIVE_LOCK:
        LLMC._ACTIVE_RESPONSES.clear()
    with SESSION._abort_lock:
        SESSION._abort_flags.clear()
        SESSION._abort_gen["n"] = 0
    LLMC._LAST_SEEN_ABORT_GEN = 0

    closed = []

    def mksock(tag):
        return types.SimpleNamespace(close=lambda: closed.append(tag))

    sA, sB, sKB = mksock("A"), mksock("B"), mksock("KB")
    try:
        # 场景1：单 pane 停止 → 只关 paneA；paneB 与无 scope 的后台连接（kb 消化）不动
        LLMC._ACTIVE_RESPONSES.add(LLMC._ActiveLLMReq(None, sA, scope="paneA"))
        LLMC._ACTIVE_RESPONSES.add(LLMC._ActiveLLMReq(None, sB, scope="paneB"))
        LLMC._ACTIVE_RESPONSES.add(LLMC._ActiveLLMReq(None, sKB))
        SESSION._set_abort("paneA", True)
        assert LLMC.abort_active_responses() == 1
        assert closed == ["A"], closed

        # 场景2：显式 scope → 只关匹配的连接（不受停止标志影响）
        with LLMC._ACTIVE_LOCK:
            LLMC._ACTIVE_RESPONSES.clear()
        LLMC._ACTIVE_RESPONSES.add(LLMC._ActiveLLMReq(None, sB, scope="paneB"))
        LLMC._ACTIVE_RESPONSES.add(LLMC._ActiveLLMReq(None, sKB, scope="kbBg"))
        assert LLMC.abort_active_responses(scope="paneB") == 1
        assert closed == ["A", "B"], closed

        # 场景3：全停（代次 +1）→ 全关（含后台连接）——prefill 静默中的其它
        # pane 不能只靠软停
        with LLMC._ACTIVE_LOCK:
            LLMC._ACTIVE_RESPONSES.clear()
        LLMC._ACTIVE_RESPONSES.add(LLMC._ActiveLLMReq(None, sKB, scope=None))
        SESSION.request_abort_all()
        assert LLMC.abort_active_responses() == 1
        assert closed == ["A", "B", "KB"], closed

        # 场景4：无参 + 无停止态 = 旧全关语义（契约测试兼容：scopeless 对象也关）
        with LLMC._ACTIVE_LOCK:
            LLMC._ACTIVE_RESPONSES.clear()
        SESSION._set_abort("paneA", False)

        class _Req(object):   # 无 scope 属性（契约测试的塞法）
            def __init__(self, s):
                self.sock = s

        sC = mksock("C")
        LLMC._ACTIVE_RESPONSES.add(_Req(sC))
        LLMC._LAST_SEEN_ABORT_GEN = SESSION.abort_generation()  # 无新全停
        assert LLMC.abort_active_responses() == 1
        assert closed == ["A", "B", "KB", "C"], closed
    finally:
        with LLMC._ACTIVE_LOCK:
            LLMC._ACTIVE_RESPONSES.clear()
        with SESSION._abort_lock:
            SESSION._abort_flags.clear()
            SESSION._abort_gen["n"] = 0
        LLMC._LAST_SEEN_ABORT_GEN = 0


# ---------- P2-18：ensure_binding 并发串行化 ----------
def test_p2_18_concurrent_ensure_binding_single_relaunch(monkeypatch):
    """两线程并发 ensure_binding：拉起恰好一次（Popen 一次、旧进程各杀一次、
    不误杀刚拉起的新实例）；后到线程走「记录即返回」，不二次杀/启。"""
    import bridge.wecom_proc as WP

    state = {"alive": {111, 222}, "launched": 0, "killed": [], "cdp_ready": False}
    slk = threading.Lock()

    def fake_find_all():
        with slk:
            return set(state["alive"])

    def fake_find_pids():
        with slk:
            return sorted(state["alive"])

    def fake_run_hidden(cmd, *a, **k):
        with slk:
            if str(cmd[0]).lower().replace(".exe", "") == "taskkill":
                state["killed"].append(int(cmd[-1]))
                state["alive"].discard(int(cmd[-1]))
        return 0

    def fake_popen(*a, **k):
        with slk:
            state["launched"] += 1
            state["alive"].add(333)
            state["cdp_ready"] = True
        return types.SimpleNamespace(pid=333)

    def fake_cdp_up(port):
        with slk:
            return state["cdp_ready"]

    monkeypatch.setattr(WP, "find_wecom_all_pids", fake_find_all)
    monkeypatch.setattr(WP, "find_wecom_pids", fake_find_pids)
    monkeypatch.setattr(WP, "_run_hidden", fake_run_hidden)
    monkeypatch.setattr(WP.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(WP, "cdp_up", fake_cdp_up)
    monkeypatch.setattr(WP, "_cdp_ws_ok", fake_cdp_up)
    monkeypatch.setattr(WP, "cdp_is_wecom", fake_cdp_up)
    monkeypatch.setattr(WP, "pick_cdp_port", lambda start: (start, "test"))
    monkeypatch.setattr(WP, "list_targets", lambda port: [])
    monkeypatch.setattr(WP, "window_list_summary", lambda port: [])
    monkeypatch.setattr(WP, "_minimize_wecom_when_ready", lambda port: None)

    cfg = {"wecom": {"exe_path": os.path.abspath(__file__), "cdp_port": 9222,
                     "auto_cdp": True, "auto_launch": True}}
    barrier = threading.Barrier(2)
    results = {}

    def worker(name):
        barrier.wait()
        results[name] = WP.ensure_binding(dict(cfg), force=False, allow_kill=True)

    t1 = threading.Thread(target=worker, args=("a",))
    t2 = threading.Thread(target=worker, args=("b",))
    t1.start(); t2.start()
    t1.join(30); t2.join(30)
    assert not t1.is_alive() and not t2.is_alive(), "并发 ensure_binding 挂死（死锁？）"

    assert state["launched"] == 1, "拉起必须恰好一次（旧实现可双 Popen）"
    assert sorted(state["killed"]) == [111, 222], "旧进程各杀一次、不得重复杀"
    assert 333 not in state["killed"], "误杀刚拉起的新实例（旧 pid 判定竞态）"
    assert results["a"]["bound"] is True and results["b"]["bound"] is True, results


# ---------- P2-19：audit_read 坏行跳过 ----------
def test_p2_19_audit_read_skips_bad_lines(monkeypatch, tmp_path):
    import security_ops as SEC

    f = tmp_path / "audit.jsonl"
    f.write_text('{"a": 1}\n{oops 坏行\n{"b": 2}\n', encoding="utf-8")
    monkeypatch.setattr(SEC, "audit_jsonl", lambda: str(f))
    logs = []
    monkeypatch.setattr(SEC, "log_event", lambda msg: logs.append(str(msg)))

    recs = SEC.audit_read(20)
    assert len(recs) == 2, "1 行坏 JSON 不应让整表变空（原病灶）"
    assert recs[0] == {"b": 2} and recs[1] == {"a": 1}, recs   # 最新在前
    assert any("坏行" in m for m in logs), "坏行跳过必须留痕（计数+样本）"

    f2 = tmp_path / "empty.jsonl"
    f2.write_text("", encoding="utf-8")
    monkeypatch.setattr(SEC, "audit_jsonl", lambda: str(f2))
    assert SEC.audit_read(20) == []


# ---------- P2-20：self_repair 锁拆分 ----------
def test_p2_20_lock_not_held_during_llm(monkeypatch, tmp_path):
    import services.self_repair as SR

    SR._CANCEL_EVENT.clear()
    monkeypatch.setattr(SR, "_PROJECT_ROOT", str(tmp_path))
    srcfile = tmp_path / "scratch_mod.py"
    srcfile.write_text("XMARKER = 1\n", encoding="utf-8")
    cfg = {"feature_flags": {"self_auto_fix": True}}
    finding = {"title": "t", "detail": "【文件: scratch_mod.py】常量错误"}

    llm_inflight = threading.Event()
    llm_release = threading.Event()

    def fake_llm(cfg2, messages, on_model=None):
        llm_inflight.set()
        llm_release.wait(5)
        return (json.dumps({"mode": "block", "search": "XMARKER = 1",
                           "replace": "XMARKER = 2"}), "fake-model")

    monkeypatch.setattr(SR, "_llm_complete_with_fallback", fake_llm)
    monkeypatch.setattr(SR, "_run_py_compile_file", lambda p: (True, ""))
    monkeypatch.setattr(SR, "_run_pytest_full", lambda: (True, "ok"))
    monkeypatch.setattr(SR, "_autofix_git_commit", lambda *a, **k: "")
    monkeypatch.setattr(SR, "_stash_backup", lambda p, b: "stashed")
    monkeypatch.setattr(SR, "_write_progress", lambda *a, **k: None)

    def reset_state():
        with SR._AUTO_FIX_LOCK:
            SR._AUTO_FIX_DAY.update({"date": "", "count": 0})
        SR._AUTO_FIX_TASKS.clear()

    reset_state()
    result = {}

    def run_a():
        result["rec"] = SR.attempt_code_fix(dict(finding), cfg)

    try:
        th = threading.Thread(target=run_a)
        th.start()
        assert llm_inflight.wait(5), "线程 A 未进入 LLM 阶段"

        # ① LLM 在飞期间 _AUTO_FIX_LOCK 必须空闲（旧实现整段持锁分钟级）：
        #    日计数短临界区（gate_ok 内部 acquire/release）应在毫秒级完成
        t_lock = time.monotonic()
        ok, _reason = SR._autofix_gate_ok(cfg)
        assert time.monotonic() - t_lock < 2.0, \
            "LLM 在飞期间日计数临界区被阻塞（锁仍分钟级持有，P2-20 病灶未修）"
        assert ok is True
        assert SR._AUTO_FIX_LOCK.acquire(timeout=0.2), "锁应可立即获得"
        SR._AUTO_FIX_LOCK.release()

        # ② 同任务重入被拒（不同线程、同文件同 finding）
        r2 = SR.attempt_code_fix(dict(finding), cfg)
        assert r2["status"] == "rejected" and "另一线程" in r2["detail"], r2

        llm_release.set()
        th.join(20)
        assert not th.is_alive(), "线程 A 未在预期内完成"
        rec = result["rec"]
        assert rec["status"] == "applied", rec
        assert srcfile.read_text(encoding="utf-8") == "XMARKER = 2\n"
        # 原子写：无 tmp 残留（tmp+fsync+os.replace）
        assert not [n for n in os.listdir(str(tmp_path)) if "__autofix_tmp_" in n]
        # 日计数恰消耗一次（重入被拒不消耗）
        with SR._AUTO_FIX_LOCK:
            assert SR._AUTO_FIX_DAY["count"] == 1
        # 任务登记已注销（允许同任务下次再修）
        assert not SR._AUTO_FIX_TASKS
    finally:
        llm_release.set()
        if th.is_alive():
            th.join(10)
        reset_state()
        SR._CANCEL_EVENT.clear()
