# -*- coding: utf-8 -*-
"""tests/unit/test_backend_lifecycle.py — P2-13 行为锁（v1.0.800，backend.py 生命周期段覆盖）。

覆盖 backend.py 启动/退出编排的可 mock 面（真实装配 app，不 mock 整个 Flask）：
  · _pre_exit_cleanup：logging flush + run_trace flush + 在飞 run 计数 + 杀 pc_run
    进程树 + FATAL 留痕；任一步失败不阻塞退出（留痕继续）；
  · _exit_app：删托盘图标 → 退出清理 → os._exit(0)（托盘删除失败降级留痕）；
  · ensure_single_instance：mutex 全拿到 → 持句柄；任一被占 → 激活既有窗口 +
    toast + 退出清理 + os._exit(0)（activate_existing 失败降级仍 toast）；
  · _admin_watchdog_gate：无标志直接 False；带标志 → 看门狗后 os._exit(0)
    （看门狗异常也照退，不留半死进程）；
  · _admin_watchdog 时间线三结局：端口 3s 稳定 → 成功提前收工；30s 从未出现 →
    「从未执行」toast；进程出现但端口从未起 → 「启动早期崩溃」toast；
  · _serve：waitress 成功即停 / waitress 抛 → 回退 Werkzeug / 全崩 → FATAL + toast
    （toast 再失败也留痕）；
  · ensure_binding_on_start：wecom/浏览器/custom 三分派 + needs_kill 保护 +
    绑定异常降级「未连接」+ 按键合并落盘（绝不整段覆盖）+ _BIND_CACHE 更新；
  · _startup_bind：后台绑定结果/异常都只留日志（不抛）；
  · _tray_loop：托盘启动成功 / 失败降级（应用仍正常）；
  · /api/close_ask(GET) /api/close_ask/choice(POST) /api/show_window(POST)
    关闭确认 HTTP 桥：pending 查询 / 选择回传（异常 500）/ 主窗句柄未就绪 409。
"""
import os
import subprocess
import sys
import time
import urllib.request
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import backend as BE  # noqa: E402
import agent.session as AGS  # noqa: E402
import agent_tools.os_ops as AOS  # noqa: E402
import core.instance_lock as IL  # noqa: E402
import core.notify as core_notify  # noqa: E402
import core.run_trace as CRT  # noqa: E402
import core_utils  # noqa: E402
import desktop.close_guard as DCG  # noqa: E402
import desktop.shell as DSH  # noqa: E402
from core.config_store import APP_PORT  # noqa: E402


@pytest.fixture
def be_state(monkeypatch):
    """backend 日志记录器（不写真实运行日志）+ 单实例句柄复位。"""
    r = SimpleNamespace(logs=[])
    monkeypatch.setattr(BE, "log_event", lambda m: r.logs.append(str(m)))
    old_mutex = BE._SINGLE_MUTEX
    yield r
    BE._SINGLE_MUTEX = old_mutex


@pytest.fixture
def no_sleep(monkeypatch):
    """time.sleep 计数替身（看门狗 30×1s 轮询不得真睡——pytest-timeout 120s 护栏）。
    函数内 `import time as _t` 与模块级 import 同源，patch 一次全生效。"""
    n = SimpleNamespace(count=0)

    def _count(s=None):
        n.count += 1
        return None

    monkeypatch.setattr(time, "sleep", _count)
    yield n


# ---------- _pre_exit_cleanup / _exit_app ----------

def test_pre_exit_cleanup_happy(be_state, monkeypatch):
    monkeypatch.setattr(CRT, "flush_all", lambda: 7)
    monkeypatch.setattr(AOS, "kill_active_proc_trees", lambda reason: [(1234, "pc_run-a")])
    monkeypatch.setattr(AGS, "count_inflight_runs", lambda: 3)
    BE._pre_exit_cleanup("测试退出")
    fatal = [m for m in be_state.logs if "[FATAL]" in m]
    assert len(fatal) == 1, "退出必须留一条 FATAL 日志（os._exit 前最后留痕机会）"
    assert "触发=测试退出" in fatal[0]
    assert "在飞run数=3" in fatal[0]
    assert "run_trace落盘行数=7" in fatal[0]
    assert "1234" in fatal[0], "已杀进程树 pid 必须进 FATAL 日志"


def test_pre_exit_cleanup_step_failures_do_not_block(be_state, monkeypatch):
    def boom_flush():
        raise OSError("disk gone")

    def boom_kill(reason):
        raise RuntimeError("taskkill 失败")

    monkeypatch.setattr(CRT, "flush_all", boom_flush)
    monkeypatch.setattr(AOS, "kill_active_proc_trees", boom_kill)
    monkeypatch.setattr(AGS, "count_inflight_runs", lambda: -1)
    BE._pre_exit_cleanup("异常步退出")   # 不得抛（退出不可能撤销）
    assert any("run_trace flush 失败" in m for m in be_state.logs)
    assert any("杀活跃 pc_run 进程树失败" in m for m in be_state.logs)
    assert any("[FATAL]" in m for m in be_state.logs), "单步失败不得吞掉 FATAL 留痕"


def test_exit_app(be_state, monkeypatch):
    exited, cleaned, tray_rm = [], [], []
    monkeypatch.setattr(BE, "_pre_exit_cleanup", lambda reason: cleaned.append(reason))
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))
    monkeypatch.setattr(DCG, "remove_tray_icon", lambda: tray_rm.append(1))
    BE._exit_app()
    assert exited == [0]
    assert len(cleaned) == 1 and cleaned[0].startswith("正常退出")
    assert tray_rm == [1], "退出前必须删托盘图标（防幽灵图标）"


def test_exit_app_tray_remove_fails(be_state, monkeypatch):
    def boom_tray():
        raise OSError("无托盘线程")

    exited = []
    monkeypatch.setattr(BE, "_pre_exit_cleanup", lambda reason: None)
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))
    monkeypatch.setattr(DCG, "remove_tray_icon", boom_tray)
    BE._exit_app()
    assert exited == [0], "托盘删除失败不得阻塞退出"
    assert any("异常已降级继续" in m for m in be_state.logs)


# ---------- ensure_single_instance ----------

def test_ensure_single_instance_acquires(be_state, monkeypatch):
    seen = []

    def ok_mutex(name, wait_grace=False, **kw):
        seen.append((name, wait_grace))
        return True, "H-%s" % name

    import core.branding as branding
    monkeypatch.setattr(IL, "acquire_single_instance_mutex", ok_mutex)
    BE._SINGLE_MUTEX = None
    BE.ensure_single_instance()
    assert BE._SINGLE_MUTEX == "H-%s" % branding.ALL_MUTEX_NAMES[0]
    assert len(seen) == len(branding.ALL_MUTEX_NAMES), "三代 mutex 全拿（防双实例抢 CDP）"


def test_ensure_single_instance_collision_exits(be_state, monkeypatch):
    exited, toasts, cleaned = [], [], []
    monkeypatch.setattr(IL, "acquire_single_instance_mutex", lambda *a, **k: (False, None))
    monkeypatch.setattr(DCG, "activate_existing", lambda title: True)
    monkeypatch.setattr(core_utils, "native_toast", lambda t, m: toasts.append((t, m)))
    monkeypatch.setattr(BE, "_pre_exit_cleanup", lambda reason: cleaned.append(reason))
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))
    BE.ensure_single_instance()
    assert exited == [0]
    assert toasts and toasts[0][0] == "软件已在运行"
    assert "切换到正在运行的窗口" in toasts[0][1], "激活成功文案"
    assert cleaned and "单实例碰撞" in cleaned[0]


def test_ensure_single_instance_collision_activate_fails(be_state, monkeypatch):
    exited, toasts = [], []

    def boom_activate(title):
        raise OSError("FindWindow 被安全软件拦截")

    monkeypatch.setattr(IL, "acquire_single_instance_mutex", lambda *a, **k: (False, None))
    monkeypatch.setattr(DCG, "activate_existing", boom_activate)
    monkeypatch.setattr(core_utils, "native_toast", lambda t, m: toasts.append((t, m)))
    monkeypatch.setattr(BE, "_pre_exit_cleanup", lambda reason: None)
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))
    BE.ensure_single_instance()
    assert exited == [0]
    assert any("异常已降级继续" in m for m in be_state.logs)
    assert "请从任务栏或托盘打开" in toasts[0][1], "激活失败回退文案"


# ---------- _admin_watchdog_gate ----------

def test_admin_watchdog_gate_no_flag(be_state):
    assert BE._admin_watchdog_gate() is False, "无 --admin-watchdog → 不拦截启动"


def test_admin_watchdog_gate_with_flag(be_state, monkeypatch):
    monkeypatch.setattr(sys, "argv", list(sys.argv) + ["--admin-watchdog"])
    ran, exited = [], []
    monkeypatch.setattr(BE, "_admin_watchdog", lambda: ran.append(1))
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))
    BE._admin_watchdog_gate()
    assert ran == [1] and exited == [0], "看门狗跑完必须 os._exit（不碰单实例锁）"

    exited2 = []
    monkeypatch.setattr(BE, "_admin_watchdog",
                        lambda: (_ for _ in ()).throw(RuntimeError("看门狗炸了")))
    monkeypatch.setattr(os, "_exit", lambda code: exited2.append(code))
    BE._admin_watchdog_gate()
    assert exited2 == [0], "看门狗异常也照退（不留半死进程）"
    assert any("看门狗异常" in m for m in be_state.logs)


# ---------- _admin_watchdog（时间线三结局） ----------

def _watchdog_stubs(monkeypatch, port_up, procs_bytes):
    """urlopen / tasklist / toast 全打桩，只留时间线逻辑本体（sleep 走 no_sleep）。"""
    toasts = []
    if port_up:
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: object())
    else:
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda *a, **k: (_ for _ in ()).throw(
                                ConnectionRefusedError("no")))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: procs_bytes)
    monkeypatch.setattr(core_utils, "native_toast", lambda t, m: toasts.append((t, m)))
    return toasts


def test_admin_watchdog_success_breaks_early(be_state, no_sleep, monkeypatch):
    toasts = _watchdog_stubs(monkeypatch, port_up=True, procs_bytes=b"")
    BE._admin_watchdog()
    assert no_sleep.count == 4, "端口 t=1s 出现 → t=4s 已稳定 3s 提前收工（只睡 4 次）"
    assert any("已存活" in m and "端口 1s 出现" in m for m in be_state.logs)
    assert toasts == [], "成功路径不得弹失败 toast"


def test_admin_watchdog_never_executed(be_state, no_sleep, monkeypatch):
    toasts = _watchdog_stubs(monkeypatch, port_up=False, procs_bytes=b"")
    BE._admin_watchdog()
    assert no_sleep.count == 30, "从未出现 → 完整 30 轮"
    assert any("从未执行" in m for m in be_state.logs)
    assert toasts and toasts[0][0] == "管理员重启失败"
    assert "30 秒" in toasts[0][1]


def test_admin_watchdog_crashed_after_appear(be_state, no_sleep, monkeypatch):
    import core.branding as branding
    ename = branding.ALL_EXE_NAMES[0]
    toasts = _watchdog_stubs(monkeypatch, port_up=False,
                             procs_bytes=(ename + "  1234\r\n").encode("gbk"))
    BE._admin_watchdog()
    assert any("启动早期崩溃" in m for m in be_state.logs)
    assert toasts and "提权实例启动后崩溃" in toasts[0][1]


# ---------- _serve ----------

def _fake_waitress(monkeypatch, serve_fn):
    import types
    mod = types.ModuleType("waitress")
    mod.serve = serve_fn
    monkeypatch.setitem(sys.modules, "waitress", mod)
    return mod


def test_serve_waitress_ok(be_state, monkeypatch):
    calls = []
    _fake_waitress(monkeypatch, lambda app, **kw: calls.append(kw))
    BE._serve()
    assert len(calls) == 1
    assert calls[0]["port"] == APP_PORT and calls[0]["threads"] == 32
    assert calls[0]["host"] == "127.0.0.1"
    assert not any("FATAL" in m for m in be_state.logs), "waitress 正常承载 → 无 FATAL"


def test_serve_fallback_werkzeug(be_state, monkeypatch):
    def serve_boom(app, **kw):
        raise RuntimeError("port busy")

    _fake_waitress(monkeypatch, serve_boom)
    monkeypatch.setattr(BE.app, "run", lambda **kw: None)
    BE._serve()
    assert any("waitress 不可用" in m for m in be_state.logs)
    assert not any("FATAL" in m for m in be_state.logs)


def test_serve_fatal_and_toast(be_state, monkeypatch):
    toasts = []

    def serve_boom(app, **kw):
        raise RuntimeError("port busy")

    _fake_waitress(monkeypatch, serve_boom)

    def run_boom(**kw):
        raise RuntimeError("werkzeug down")

    monkeypatch.setattr(BE.app, "run", run_boom)
    monkeypatch.setattr(core_notify, "native_toast", lambda t, m: toasts.append((t, m)))
    BE._serve()
    assert any("FATAL" in m and "Web 服务线程异常死亡" in m for m in be_state.logs)
    assert toasts and toasts[0][0] == "Web 服务已停止"

    toasts.clear()
    monkeypatch.setattr(core_notify, "native_toast",
                        lambda t, m: (_ for _ in ()).throw(OSError("通知通道炸了")))
    BE._serve()
    assert any("原生通知亦失败" in m for m in be_state.logs), "toast 再失败也留痕"


# ---------- ensure_binding_on_start ----------

@pytest.fixture
def bind_env(app_client, be_state, monkeypatch):
    """ensure_binding_on_start 打桩环境：bridge 探测/绑定函数 + 配置落盘全受控。
    返回 env：env.target 切换目标（wecom/edge/custom），env.toasts/env.updated 取证。"""
    wb = BE.wb
    env = SimpleNamespace(target="wecom", toasts=[], updated=[])
    monkeypatch.setattr(wb, "normalize_target", lambda raw: env.target)
    monkeypatch.setattr(wb, "TARGET_LABELS",
                        {"wecom": "企业微信", "edge": "Edge", "chrome": "Chrome",
                         "custom": "自定义"})
    monkeypatch.setattr(wb, "BROWSERS", ("edge", "chrome"))
    monkeypatch.setattr(wb, "detect_wecom_exe", lambda: "C:\\fake\\wxwork.exe")
    monkeypatch.setattr(wb, "detect_browsers", lambda: {"edge": "C:\\fake\\edge.exe"})
    monkeypatch.setattr(BE, "cdp_port", lambda cfg: 9223)
    # needs_kill 保护 toast 走 core.notify（core_utils 是旧通道，看门狗/单实例走它）
    _toast = lambda t, m: env.toasts.append((t, m))   # noqa: E731
    monkeypatch.setattr(core_utils, "native_toast", _toast)
    monkeypatch.setattr(core_notify, "native_toast", _toast)
    import core.config_store as CS
    monkeypatch.setattr(CS, "update_config", lambda mut: env.updated.append(mut) or True)
    monkeypatch.setattr(CS, "make_bind_merger", lambda cfg: {"merged": cfg})
    # _BIND_CACHE 是跨模块共享 dict：备份/恢复，防污染其它测试
    cache = BE._BIND_CACHE
    saved = dict(cache)
    yield env
    cache.clear()
    cache.update(saved)


def test_ensure_binding_wecom_ok(bind_env, monkeypatch):
    seen = {}

    def ensure(cfg, force=False, allow_kill=False):
        seen["cfg"] = cfg
        seen["force"], seen["allow_kill"] = force, allow_kill
        return {"bound": True, "changed": False, "port": 9223}

    monkeypatch.setattr(BE.wb, "ensure_binding", ensure)
    st = BE.ensure_binding_on_start()
    assert st.get("bound") is True
    assert seen["force"] is False and seen["allow_kill"] is False, \
        "启动自动绑定只探测：force=False allow_kill=False（绝不强杀/重启目标）"
    assert seen["cfg"]["wecom"]["exe_path"] == "C:\\fake\\wxwork.exe", "探测结果先持久化"
    assert bind_env.updated == [{"merged": seen["cfg"]}], "落盘走按键合并（不整段覆盖）"
    assert BE._BIND_CACHE.get("bound") is True, "绑定状态进共享缓存（看板 /api/status 读它）"


def test_ensure_binding_needs_kill_protected(bind_env, monkeypatch):
    monkeypatch.setattr(BE.wb, "ensure_binding",
                        lambda cfg, force=False, allow_kill=False:
                        {"needs_kill": True, "pid": 5, "bound": True})
    st = BE.ensure_binding_on_start()
    assert st["needs_kill"] is True and st["bound"] is False
    assert "未自动重启" in st["reason"] and "重启并绑定" in st["reason"]
    assert bind_env.toasts and "未绑定（不影响其它功能）" in bind_env.toasts[0][0]
    assert bind_env.updated, "needs_kill 分支后仍按键合并落盘"


def test_ensure_binding_exception_degrades(bind_env, be_state, monkeypatch):
    def boom(cfg, force=False, allow_kill=False):
        raise ConnectionError("CDP 连不上")

    monkeypatch.setattr(BE.wb, "ensure_binding", boom)
    st = BE.ensure_binding_on_start()
    # 异常分支重建的 st 无 needs_kill 键（降级「未连接」，不存在待杀目标）
    assert st["bound"] is False and st.get("needs_kill") is None
    assert "自动绑定失败" in st["reason"]
    assert any("自动绑定异常" in m for m in be_state.logs)


def test_ensure_binding_browser_and_custom(bind_env, monkeypatch):
    bind_env.target = "edge"
    monkeypatch.setattr(BE.wb, "ensure_browser_binding",
                        lambda cfg, target, force=False, allow_kill=False,
                        allow_launch=False: {"bound": True, "changed": False,
                                              "port": 9223,
                                              "allow_launch_seen": allow_launch})
    st = BE.ensure_binding_on_start()
    assert st["bound"] is True and st.get("allow_launch_seen") is False, \
        "浏览器启动绑定绝不拉起（allow_launch=False，防被当广告）"
    assert st.get("bound") is True

    bind_env.target = "custom"
    monkeypatch.setattr(BE.wb, "bind_custom_cdp",
                        lambda cfg, port: {"bound": False, "reason": "custom 只记录",
                                           "port_seen": port})
    st2 = BE.ensure_binding_on_start()
    # 端口取 cfg 内 custom_cdp_port/cdp_port，缺失时回退字面量 9222（非 cdp_port()）
    assert st2["bound"] is False and st2.get("port_seen") == 9222


# ---------- _startup_bind / _tray_loop ----------

def test_startup_bind_ok_and_err(be_state, monkeypatch):
    monkeypatch.setattr(BE, "ensure_binding_on_start", lambda: {"bound": True})
    BE._startup_bind()
    assert any(m.startswith("[bind] ") and "bound" in m for m in be_state.logs)

    def boom():
        raise RuntimeError("绑定炸了")

    monkeypatch.setattr(BE, "ensure_binding_on_start", boom)
    BE._startup_bind()   # 不得抛（后台线程不能把异常带出去）
    assert any("后台执行异常" in m for m in be_state.logs)


def _fake_tray(monkeypatch, mod):
    """把假托盘模块同时挂到 sys.modules 和 desktop 包属性上。

    为什么两处都要：`_tray_loop` 里是 `from desktop import tray`——这条语句先
    import desktop 包、再 getattr(desktop, "tray")；属性命中就直接返回，**根本不看
    sys.modules**。全量跑时别的用例早已 import 过真实 desktop.tray，包属性就一直在，
    只 patch sys.modules 完全无效 → 真 pystray 起消息循环把整个测试进程挂死
    （单跑该用例时能过、全量必卡，正是这个顺序差造成的）。
    """
    monkeypatch.setitem(sys.modules, "desktop.tray", mod)
    import desktop
    monkeypatch.setattr(desktop, "tray", mod, raising=False)


def test_tray_loop_ok(be_state, monkeypatch):
    import types
    calls = []
    fake = types.ModuleType("desktop.tray")
    fake.start_tray = lambda *a, **k: calls.append((a, k))
    _fake_tray(monkeypatch, fake)
    BE._tray_loop()
    assert len(calls) == 1
    args, kw = calls[0]
    assert args[0] == BE.VERSION and args[1] is BE._exit_app
    assert "get_show_fn" in kw and "get_toggle_fn" in kw


def test_tray_loop_fail_degrades(be_state, monkeypatch):
    import types
    fake = types.ModuleType("desktop.tray")   # 无 start_tray 属性 → 启动失败
    _fake_tray(monkeypatch, fake)
    BE._tray_loop()   # 不得抛
    assert any("托盘图标启动失败" in m for m in be_state.logs)


# ---------- 关闭确认 HTTP 桥 ----------

def test_close_ask_get_and_choice(app_client, be_state, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(DCG, "close_ask_pending", lambda: True)
    r = client.get("/api/close_ask")
    assert r.status_code == 200 and r.get_json() == {"pending": True}

    seen = []
    monkeypatch.setattr(DCG, "apply_web_choice", lambda m, rem: seen.append((m, rem)))
    r2 = client.post("/api/close_ask/choice", json={"minimize": True, "remember": True})
    assert r2.status_code == 200 and r2.get_json() == {"ok": True}
    assert seen == [(True, True)]

    # 空体 → 缺省 False/False（force+silent 不抛 400）
    seen.clear()
    r3 = client.post("/api/close_ask/choice", data="{}", content_type="application/json")
    assert r3.status_code == 200 and seen == [(False, False)]

    def boom(m, rem):
        raise ValueError("选择态损坏")

    monkeypatch.setattr(DCG, "apply_web_choice", boom)
    r4 = client.post("/api/close_ask/choice", json={"minimize": False})
    assert r4.status_code == 500
    d = r4.get_json()
    assert d["ok"] is False and "选择态损坏" in d["error"]


def test_show_window_route(app_client, be_state, monkeypatch):
    client, _ = app_client
    shown = []
    monkeypatch.setattr(DSH, "_tray_show_fn", lambda: (shown.append(1), lambda: None)[1])
    r = client.post("/api/show_window")
    assert r.status_code == 200 and r.get_json() == {"ok": True}
    assert shown == [1], "必须调用主窗口还原回调"

    monkeypatch.setattr(DSH, "_tray_show_fn", lambda: None)
    r2 = client.post("/api/show_window")
    assert r2.status_code == 409 and "not ready" in r2.get_json()["error"]
