# -*- coding: utf-8 -*-
"""v1.0.800 — 高亮无属主重扫 idle 退避 + 企微 target 短路（P0-2）行为锁。

缺陷背景（已复核证据）：绑定企业微信（主场景）或未绑定时，属主恒为空集
（企微系进程被设计性排除），旧版固定 3s TTL 每 3s 拉起一次 PowerShell
全进程命令行扫描（单次 200-800ms），永久空转回收单核占空比。

本文件锁住修复的行为面（全部行为断言，不 grep 源码文案）：
  1. 企微 target：resolve 入口短路，60s 假时钟内子进程入口 0 次，
     且重扫仍按 3→10→30 退避调度（短路≠停止调度）；
  2. 浏览器 target 无属主：重扫照常调度（子进程照常拉起），
     退避序列 3, 10, 30, 30（零行为变化 + 退避生效）；
  3. 退避封顶后找到属主再丢失：计数清零，下次慢扫回到 3s 首档；
  4. 属主丢失的 2s 快速重扫窗口保留（0.2s 一次），窗口结束后
     退避从 3s 首档重起（快窗扫描不计入退避）；
  5. target 变化：当 tick 立即重扫、退避计数清零、下一档回 3s；
  6. 配置→目标 通道：_read_settings 把 wecom.cdp_target 按
     normalize_target 口径写进 settings 缓存（短路/重置的唯一来源）。

时钟一律走注入的假时钟（monkeypatch H.time），不真 sleep；
子进程入口用计数桩，不真拉 PowerShell。
"""
import pytest

import bridge.highlight as H


class FakeClock:
    """可注入时钟：重扫路径只消费 monotonic()。"""

    def __init__(self, t0=1000.0):
        self.now = t0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _FakeCompleted:
    def __init__(self, stdout):
        self.stdout = stdout


class RunCounter:
    """subprocess.run 的计数桩：只计数，绝不真拉起子进程。"""

    def __init__(self, payload=b"[]"):
        self.payload = payload
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        return _FakeCompleted(self.payload)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    """模块级守护状态逐例隔离 + 窗口层固定桩（假句柄不得创建真实 Win32 窗）。"""
    H._OVERRIDE["enabled"] = None
    monkeypatch.setattr(H, "_IS_WIN32", True)
    monkeypatch.setattr(H, "_ensure_frames", lambda frames: frames)
    monkeypatch.setattr(H, "_bind_owner", lambda frames, hwnd: len(frames))
    with H._STATE_LOCK:
        H._STATE.update({"thread": None, "stop": None, "frames": [],
                         "hwnd": None, "owner_hwnd": None, "port": None,
                         "visible": False, "last_rect": None,
                         "last_rescan": 0.0, "rescan_fast_until": 0.0,
                         "rescan_miss_streak": 0,
                         "last_width": None, "last_move_ts": 0.0,
                         "last_cfg": 0.0, "cfg": {},
                         "last_enabled": False, "last_target": None,
                         "last_error": ""})
    yield
    H._OVERRIDE["enabled"] = None


def _drive_rescan(clock, seconds, step=0.25, port=9222):
    """逐 step 推进时钟，每步调一次 _rescan_owner（守护 tick 的同一入口）。
    返回 did_scan=True 发生的时间点列表。"""
    scans = []
    end = clock.now + seconds
    while clock.now < end - 1e-9:
        with H._STATE_LOCK:
            last = H._STATE["last_rescan"]
        _found, _info, did = H._rescan_owner(port, last)
        if did:
            scans.append(clock.now)
        clock.advance(step)
    return scans


def _gaps(ts):
    return [round(ts[i + 1] - ts[i], 3) for i in range(len(ts) - 1)]


# ---------------------------------------------------------------- 企微短路
def test_wecom_profile_idle_60s_never_spawns_powershell(monkeypatch):
    """P0 主场景：绑企微。假时钟推进 60s——重扫仍发生（短路≠停调度），
    但子进程入口 0 次；且短路扫描同样按 3→10→30 退避（不高频空转）。"""
    clock = FakeClock()
    monkeypatch.setattr(H, "time", clock)
    counter = RunCounter()
    monkeypatch.setattr(H.subprocess, "run", counter)
    with H._STATE_LOCK:
        H._STATE["cfg"] = {"target": "wecom", "port": 9222}
    scans = _drive_rescan(clock, 60.0)
    assert len(scans) >= 4, "企微 target 的重扫调度不该停摆，只该便宜短路"
    assert counter.calls == 0, (
        f"企微按设计无属主，每次重扫必须在 resolve 入口短路，"
        f"实际拉起了 {counter.calls} 次 PowerShell 子进程")
    assert _gaps(scans) == [3.0, 10.0, 30.0], (
        f"短路扫描也应按退避阶梯调度，实际间隔 {_gaps(scans)}")


def test_browser_profile_idle_still_scans_with_same_backoff_ladder(monkeypatch):
    """同一 120s 空转，浏览器 target（edge）回归断言：命令行扫描照常调度
    （子进程照常拉起），且间隔阶梯与企微一致 3, 10, 30, 30——
    「浏览器 target 重扫零变化」+「退避对非企微同样生效」。"""
    clock = FakeClock()
    monkeypatch.setattr(H, "time", clock)
    counter = RunCounter(payload=b"[]")   # WMI 空结果：无带调试端口的属主
    monkeypatch.setattr(H.subprocess, "run", counter)
    with H._STATE_LOCK:
        H._STATE["cfg"] = {"target": "edge", "port": 9222}
    scans = _drive_rescan(clock, 120.0)
    assert len(scans) > 0 and counter.calls == len(scans), (
        "浏览器 target 无属主重扫必须仍走进程命令行扫描")
    assert _gaps(scans) == [3.0, 10.0, 30.0, 30.0, 30.0], (
        f"浏览器 target 的退避阶梯应为 3,10,30,30…，实际 {_gaps(scans)}")


def test_resolve_wecom_target_short_circuits_before_any_scan(monkeypatch):
    """企微 target：resolve 入口短路——零命令行扫描、零窗口枚举
    （PowerShell 在 _cdp_owner_pids 里拉，它零调用则子进程必零）。
    浏览器 target 走完整流程，零变化。"""
    pids_calls, wins_calls = [], []

    def _pids(port):
        pids_calls.append(port)
        return set()

    def _wins(pids):
        wins_calls.append(pids)
        return []

    monkeypatch.setattr(H, "_cdp_owner_pids", _pids)
    monkeypatch.setattr(H, "_visible_windows_for_pids", _wins)

    with H._STATE_LOCK:
        H._STATE["cfg"] = {"target": "wecom"}
    hwnd, info = H.resolve_cdp_owner_hwnd(9222)
    assert hwnd is None
    assert info["pids"] == [] and info["exclude_wecom"] is True
    assert pids_calls == [] and wins_calls == [], (
        "企微 target 绝不该进入进程/窗口扫描")

    # 显式 cfg 参数优先于守护缓存（同一语义）
    hwnd, _info = H.resolve_cdp_owner_hwnd(9222, cfg={"target": "wecom"})
    assert hwnd is None and pids_calls == []

    # 浏览器 target 不短路
    with H._STATE_LOCK:
        H._STATE["cfg"] = {"target": "edge"}
    hwnd, info = H.resolve_cdp_owner_hwnd(9222)
    assert hwnd is None and info["pids"] == []
    assert pids_calls == [9222] and wins_calls == [], (
        "浏览器 target 必须走完整命令行筛选")


def test_read_settings_exposes_current_target(monkeypatch):
    """配置→目标 的唯一通道：wecom.cdp_target 按 normalize_target 口径
    写进 settings 缓存（短路 / 退避重置都只认这一路）。"""
    monkeypatch.setattr(H, "_load_cfg", lambda: {"wecom": {}})
    monkeypatch.setattr(H, "_read_port", lambda cfg: 9222)

    def _reread():
        with H._STATE_LOCK:
            H._STATE["last_cfg"] = 0.0
        return H._read_settings(force=True)

    assert _reread()["target"] == "wecom"      # 旧配置无 cdp_target → 企微（产品默认）
    monkeypatch.setattr(H, "_load_cfg",
                        lambda: {"wecom": {"cdp_target": "chrome"}})
    assert _reread()["target"] == "chrome"
    monkeypatch.setattr(H, "_load_cfg",
                        lambda: {"wecom": {"cdp_target": "MSIE"}})
    assert _reread()["target"] == "wecom"      # 未知目标回落企微（normalize_target 口径）


# ---------------------------------------------------------------- 退避阶梯
def test_backoff_resets_to_3s_when_owner_found(monkeypatch):
    """退避封顶（30s 档）后找到属主、随后又丢失：计数清零，
    下次慢扫回到 3s 首档而不是继续 30s 档。"""
    clock = FakeClock()
    monkeypatch.setattr(H, "time", clock)
    found = {"hwnd": None}

    def _resolve(port, cfg=None):
        return (found["hwnd"],
                {"reason": "ok" if found["hwnd"] else "no owner"})

    monkeypatch.setattr(H, "resolve_cdp_owner_hwnd", _resolve)
    with H._STATE_LOCK:
        H._STATE["cfg"] = {"target": "edge"}

    scans = _drive_rescan(clock, 45.0)          # 0, 3, 13, 43 → 退避爬到封顶
    assert _gaps(scans) == [3.0, 10.0, 30.0]
    found["hwnd"] = 4242
    scans2 = _drive_rescan(clock, 30.0)         # 下一次扫描落在 43+30=73 → 找到
    assert scans2, "退避等待期内应找到属主"
    t_found = scans2[0]
    with H._STATE_LOCK:
        assert H._STATE["rescan_miss_streak"] == 0, "找到属主后计数必须清零"
    found["hwnd"] = None
    scans3 = _drive_rescan(clock, 10.0)         # 下次慢扫应在 t_found+3
    assert scans3 and abs(scans3[0] - (t_found + 3.0)) < 1e-9, (
        f"丢失后再退避必须从 3s 首档重起，实际下次扫描在 "
        f"{round(scans3[0] - t_found, 3)}s")


def test_owner_lost_keeps_fast_rescan_then_backoff_from_3s(monkeypatch):
    """回归：属主丢失（窗口关闭）仍有 2s 快速重扫窗口（0.2s 一次），
    且窗口结束后退避从 3s 首档开始——快速窗口内的扫描不计入退避
    （否则 2s 内 ~10 次 0.2s 扫描会直接把计数顶到 30s 封顶，
    「关掉浏览器马上重开立刻重新框上」的体验就丢了）。"""
    clock = FakeClock()
    monkeypatch.setattr(H, "time", clock)
    monkeypatch.setattr(H, "resolve_cdp_owner_hwnd",
                        lambda port, cfg=None: (None, {"reason": "gone"}))
    with H._STATE_LOCK:
        H._STATE["cfg"] = {"target": "edge"}
        H._STATE["owner_hwnd"] = 4242          # 此前框过窗口
    t0 = clock.now
    # 0.0625s 步进（二进制精确）：0.2s 的快窗节奏落在 0.25s 间隔上
    scans = _drive_rescan(clock, 60.0, step=0.0625)
    fast = [t for t in scans if t < t0 + 2.0]
    slow = [t for t in scans if t >= t0 + 2.0]
    assert len(fast) == 8, (
        f"2s 快速窗口内应保持 ~0.2s 间隔高频重扫（0.0625s 步进驱动下"
        f"落 0.25s 间隔、共 8 次），实际 {len(fast)} 次")
    assert slow, "快速窗口结束后仍应有慢扫"
    assert abs(slow[0] - (fast[-1] + 3.0)) < 1e-9, (
        f"快速窗口结束必须回到 3s 首档，实际 {round(slow[0] - fast[-1], 3)}s")
    # 首档 3s（丢失事件的重置档）之后的首个计次 miss 仍按 ladder[0]=3s 等，
    # 然后 10 → 30 封顶——快窗扫描不顶格，体验不劣化。
    assert _gaps(slow) == [3.0, 10.0, 30.0], (
        f"快速窗口结束后应为 3 → 10 → 30 退避，实际 {_gaps(slow)}")


# ---------------------------------------------------------------- 目标切换
def test_target_change_resets_backoff_and_rescans_immediately(monkeypatch):
    """企微→Edge 换目标：当 tick 立即重扫（不等 30s 封顶档），
    退避计数清零，下一档从 3s 首档开始。"""
    clock = FakeClock()
    monkeypatch.setattr(H, "time", clock)
    resolve_at = []

    def _resolve(port, cfg=None):
        resolve_at.append(clock.now)
        return None, {"reason": "no owner"}

    monkeypatch.setattr(H, "resolve_cdp_owner_hwnd", _resolve)
    cur = {"target": "wecom"}
    monkeypatch.setattr(
        H, "_read_settings",
        lambda force=False: {"enabled": True, "port": 9222, "color": 0,
                             "width": 8, "target": cur["target"]})
    monkeypatch.setattr(H, "_target_valid", lambda hwnd: False)
    monkeypatch.setattr(H, "_show_frames", lambda frames, show: None)
    with H._STATE_LOCK:
        H._STATE["frames"] = [1, 2, 3, 4, 5]
        H._STATE["cfg"] = {"target": "wecom"}   # 守护缓存与 settings 同值

    def _tick_for(seconds):
        end = clock.now + seconds
        while clock.now < end - 1e-9:
            H._sync_tick()
            clock.advance(0.25)

    _tick_for(45.0)                            # 企微阶段：0, 3, 13, 43，退避封顶
    assert _gaps(resolve_at) == [3.0, 10.0, 30.0]
    with H._STATE_LOCK:
        assert H._STATE["rescan_miss_streak"] >= 3

    before = len(resolve_at)
    cur["target"] = "edge"                      # 用户换绑定目标
    H._sync_tick()                              # 当 tick 必须立刻重扫
    assert len(resolve_at) == before + 1, "目标变化必须当 tick 立刻触发重扫"
    with H._STATE_LOCK:
        assert H._STATE["rescan_miss_streak"] == 1, (
            "换目标后退避计数必须从 0 重计（本次 miss 记 1，而非接着旧计数）")
    t_change = resolve_at[-1]
    _tick_for(5.0)
    assert resolve_at[-1] - t_change == 3.0, (
        f"换目标后应从 3s 首档重扫，实际 "
        f"{round(resolve_at[-1] - t_change, 3)}s")
