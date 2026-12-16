# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_toast_tip.py — 弱提醒转发壳（v1.0.805 建，v1.0.815 改）

历史：
  v1.0.805 用户要求「①角落提示条 存在于任务栏上面一点 点击即可唤醒」——那一版
    是本模块自己画一个 Win32 无边框小窗。
  v1.0.815 用户要求「这个通知取消 保留win自带的通知」（截图：自绘小窗与 Windows
    通知中心里堆了 +19 条系统通知同时存在）。于是自绘窗口整体删除，本模块降级为
    **转发壳**：保留同名 API，内部一律转发 `core.notify.native_toast`。

所以这个文件的测试口径也跟着变了：
  · 不再测 corner_rect / 队列 / 泵线程 / 绘制（那些代码已经不存在）；
  · 改测**转发契约**：show 必须真的调 native_toast、开关要能拦住它、force 能绕过、
    任何异常都只能返回 False（提醒是旁路，绝不能抛）；
  · 外加两条**反向锁**：源码里不许再出现自绘窗口的 Win32 调用、不许再 import
    gdi32 —— 这条是为了防止以后有人"顺手"把窗口重新造一遍。
"""
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import desktop   # noqa: E402（patch 子模块要打在包属性上，见下方 _patch_sub）
from desktop import toast_tip as T   # noqa: E402

_SRC = open(os.path.join(ROOT, "desktop", "toast_tip.py"), encoding="utf-8").read()


def _patch_sub(monkeypatch, name, fake):
    """替换 desktop 包的子模块属性。

    为什么不能只 patch sys.modules：`from desktop import close_guard` 的语义是
    「import desktop → getattr(desktop, 'close_guard')」，子模块一旦被 import 过
    就已经挂在包属性上，getattr 命中它、根本不查 sys.modules —— 只改 sys.modules
    等于什么都没改（v1.0.804 修托盘测试时踩过同一个坑）。
    """
    monkeypatch.setattr(desktop, name, fake, raising=False)
    monkeypatch.setitem(sys.modules, "desktop." + name, fake)


def _patch_toast(monkeypatch, fake):
    """把 core.notify 换成假的（转发壳的真实落点）。"""
    mod = types.SimpleNamespace(native_toast=fake)
    monkeypatch.setitem(sys.modules, "core.notify", mod)
    import core
    monkeypatch.setattr(core, "notify", mod, raising=False)


@pytest.fixture(autouse=True)
def _force_windows(monkeypatch):
    """模块里 `if os.name != "nt": return False` 是给非 Windows 的降级；
    测试机就是 Windows，但显式钉住能让 CI/其它平台也跑到转发逻辑。"""
    monkeypatch.setattr(T.os, "name", "nt")


# ══════ 1. 转发契约 ══════
def test_show_forwards_to_native_toast(monkeypatch):
    """show 的唯一职责：把 title/msg 交给 Windows 原生通知。"""
    seen = []
    _patch_toast(monkeypatch, lambda t, m: seen.append((t, m)) or True)
    monkeypatch.setattr(T, "enabled", lambda: True)
    assert T.show("待办有更新", "新增：报销") is True
    assert seen == [("待办有更新", "新增：报销")]


def test_show_returns_false_when_native_toast_fails(monkeypatch):
    """原生通知发送失败 → 返回 False（调用方据此决定要不要走托盘兜底）。"""
    _patch_toast(monkeypatch, lambda t, m: False)
    monkeypatch.setattr(T, "enabled", lambda: True)
    assert T.show("a", "b") is False


def test_show_swallows_exception_and_returns_false(monkeypatch):
    """提醒是旁路：native_toast 炸了也只能返回 False，绝不往上抛。"""
    def _boom(t, m):
        raise RuntimeError("PowerShell 起不来")
    _patch_toast(monkeypatch, _boom)
    monkeypatch.setattr(T, "enabled", lambda: True)
    assert T.show("a", "b") is False


def test_show_truncates_like_route_contract(monkeypatch):
    """标题 60 字、正文 200 字封顶——与路由层同一口径，横幅不至于被撑爆。"""
    seen = []
    _patch_toast(monkeypatch, lambda t, m: seen.append((t, m)) or True)
    monkeypatch.setattr(T, "enabled", lambda: True)
    T.show("T" * 200, "M" * 500)
    assert len(seen[0][0]) == 60 and len(seen[0][1]) == 200


def test_show_ignores_on_click_but_still_sends(monkeypatch):
    """旧调用方会传 on_click（自绘时代点小窗唤主窗）。系统通知带不了自定义回调，
    但**绝不能因此不发送**——那等于静默丢提醒。"""
    seen = []
    _patch_toast(monkeypatch, lambda t, m: seen.append((t, m)) or True)
    monkeypatch.setattr(T, "enabled", lambda: True)
    assert T.show("a", "b", on_click=lambda: None) is True
    assert seen == [("a", "b")]


def test_show_returns_false_on_non_windows(monkeypatch):
    monkeypatch.setattr(T.os, "name", "posix")
    assert T.show("a", "b") is False


# ══════ 2. 总开关（用户："留着当总开关"） ══════
def test_show_respects_switch(monkeypatch):
    """开关关掉 → 一条都不发（连系统通知也不发）。"""
    seen = []
    _patch_toast(monkeypatch, lambda t, m: seen.append((t, m)) or True)
    monkeypatch.setattr(T, "enabled", lambda: False)
    assert T.show("a", "b") is False
    assert seen == []


def test_show_force_bypasses_switch(monkeypatch):
    """force=True（设置页「测试一次」）：开关关着也能发，否则关了就没法排查通道。"""
    seen = []
    _patch_toast(monkeypatch, lambda t, m: seen.append((t, m)) or True)
    monkeypatch.setattr(T, "enabled", lambda: False)
    assert T.show("a", "b", force=True) is True
    assert seen == [("a", "b")]


def test_enabled_defaults_true_when_key_absent(monkeypatch):
    import core.config_store as cs
    monkeypatch.setattr(cs, "load_config", lambda: {"ui": {}})
    assert T.enabled() is True


def test_enabled_false_when_explicitly_off(monkeypatch):
    import core.config_store as cs
    monkeypatch.setattr(cs, "load_config", lambda: {"ui": {"corner_tip": False}})
    assert T.enabled() is False


def test_enabled_true_when_config_has_no_ui_section(monkeypatch):
    import core.config_store as cs
    monkeypatch.setattr(cs, "load_config", lambda: {"wecom": {}})
    assert T.enabled() is True


def test_enabled_fails_open_when_config_unreadable(monkeypatch):
    """读配置炸了按开处理：提醒通道的默认方向应是「尽量提醒」。"""
    import core.config_store as cs

    def _boom():
        raise RuntimeError("config.json 损坏")
    monkeypatch.setattr(cs, "load_config", _boom)
    assert T.enabled() is True


# ══════ 3. 兼容旧接口（调用方一行都不用改） ══════
def test_enqueue_aliases_show(monkeypatch):
    seen = []
    _patch_toast(monkeypatch, lambda t, m: seen.append((t, m)) or True)
    monkeypatch.setattr(T, "enabled", lambda: True)
    assert T.enqueue("a", "b") is True
    assert seen == [("a", "b")]


def test_dismiss_and_stop_are_noops(monkeypatch):
    """转发壳没有窗口/线程可收，两个旧接口必须是安全的空操作。"""
    assert T.dismiss() is False
    assert T.stop() is None


# ══════ 4. 路由 /api/toast-tip（弱提醒入口，语义未变） ══════
def test_route_toast_tip_ok(app_client, monkeypatch):
    """路由把 title/msg 透给 toast_tip.show，永远 200（提醒是旁路）。"""
    client, _cfg = app_client
    seen = []
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=lambda t, m, force=False:
                                     seen.append((t, m)) or True,
                                     enabled=lambda: True))
    r = client.post("/api/toast-tip", json={"title": "待办有更新", "msg": "新增：报销"})
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert r.get_json()["shown"] is True
    assert seen == [("待办有更新", "新增：报销")]


def test_route_toast_tip_defaults(app_client, monkeypatch):
    """body 为空：标题走默认、正文空串，不报 400。"""
    client, _cfg = app_client
    seen = []
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=lambda t, m, force=False:
                                     seen.append((t, m)) or False,
                                     enabled=lambda: True))
    r = client.post("/api/toast-tip", json={})
    assert r.status_code == 200
    assert r.get_json()["shown"] is False
    assert seen and seen[0][0] == "Fisheep"


def test_route_toast_tip_degrades_on_exception(app_client, monkeypatch):
    """show() 抛异常：仍返回 200 + shown=False（前端 fire-and-forget 不该看到错误）。"""
    client, _cfg = app_client

    def _boom(t, m, force=False):
        raise RuntimeError("发送失败")
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=_boom, enabled=lambda: True))
    r = client.post("/api/toast-tip", json={"title": "a", "msg": "b"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["ok"] is True and body["shown"] is False
    assert body["skipped"] == "异常已降级"


def test_route_toast_tip_reports_enabled(app_client, monkeypatch):
    """路由回带 enabled，前端可据此提示用户「开关是关的」。"""
    client, _cfg = app_client
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=lambda t, m, force=False: False,
                                     enabled=lambda: False))
    r = client.post("/api/toast-tip", json={"title": "a", "msg": "b"})
    assert r.status_code == 200
    assert r.get_json()["enabled"] is False


def test_route_toast_tip_passes_force(app_client, monkeypatch):
    seen = []

    def _show(t, m, force=False):
        seen.append(force)
        return True
    client, _cfg = app_client
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=_show, enabled=lambda: True))
    client.post("/api/toast-tip", json={"title": "a", "msg": "b", "force": True})
    client.post("/api/toast-tip", json={"title": "a", "msg": "b"})
    assert seen == [True, False]


# ══════ 5. 开关落盘（POST /api/config 的 corner_tip 分支） ══════
def test_config_writes_corner_tip(app_client):
    """POST /api/config {corner_tip:false} → 落到 config.ui.corner_tip。"""
    import json as _json
    client, cfg = app_client
    r = client.post("/api/config", json={"corner_tip": False})
    assert r.status_code == 200
    saved = _json.loads(cfg.read_text(encoding="utf-8"))
    assert (saved.get("ui") or {}).get("corner_tip") is False


def test_config_writes_corner_tip_true(app_client):
    import json as _json
    client, cfg = app_client
    client.post("/api/config", json={"corner_tip": False})
    client.post("/api/config", json={"corner_tip": True})
    saved = _json.loads(cfg.read_text(encoding="utf-8"))
    assert (saved.get("ui") or {}).get("corner_tip") is True


# ══════ 6. 反向锁：不许把自绘窗口再造回来 ══════
def test_module_no_longer_draws_its_own_window():
    """v1.0.815 用户明确否掉自绘那条通道。这里锁死"不许再长出一个窗口"。

    为什么用源码锁而不是行为锁：真建窗口在 CI 上测不稳（无桌面会话），而"有没有
    Win32 绘图/建窗调用"在源码里是确定的事实。以后谁想加回来，先得删掉这条锁并
    想清楚用户当初为什么否掉它。
    """
    for bad in ("BeginPaint", "CreateWindowExW", "RoundRect", "PeekMessageW",
                "SetWindowRgn", "gdi32"):
        assert bad not in _SRC, f"toast_tip 又出现自绘窗口痕迹：{bad}"


def test_module_forwards_to_core_notify():
    """落点必须是 core.notify.native_toast（全软件统一的那一条系统通知通道）。"""
    assert "from core.notify import native_toast" in _SRC
