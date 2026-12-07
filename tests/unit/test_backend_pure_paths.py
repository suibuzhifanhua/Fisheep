# -*- coding: utf-8 -*-
"""tests/unit/test_backend_pure_paths.py — P2-13 行为锁（v1.0.800，backend.py 覆盖）。

backend.py 可测面（不 mock 整个 Flask app，app 由 conftest 真实装配）：
  · _heal_decision 四向判定矩阵（在飞任务优先 > 自愈耗尽 > 自愈窗口 > 等待）；
  · _webview_debug_args 双开关（env / diagnostics，都关才关，开时必带 Origin 白名单）；
  · JS 信标：_jsbeacon_silent_s / _jsbeacon_persist（含失败只告警一次）/ 读回；
  · /api/ping 最轻契约 + nosniff 全局头；/api/jsbeacon 更新内存态；
  · 静态资源路由（css/js/assets/favicon）：正常 200 + no-store + 路径穿越 404；
  · 首页 / 与 /runs：Set-Cookie 鉴权 token + no-store；
  · _attach_daemon_status：给 /api/status 补 daemons 段（无端点 app 空操作）；
  · handle_exception：/api/* → 500 JSON（error_id 单出口，不回显异常文本）；
    非 api → 纯文本；HTTPException 原样透传；
  · 413：/api 请求体超限 → JSON；非 api → 纯文本；
  · _api_gate：Host 白名单 403 / 无 cookie 401 / 带 token 200 / token 不可用
    fail-closed 503 / 静态资源不查 token；
  · _api_token：闸门未开只存内存 → 开闸补持久化 → 重启读回旧值；
    _persist_token 失败返回 False；
  · _webview_self_heal：CDP 抓栈失败不阻塞原生重载；_auto_respawn 开发态跳过。
"""
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import backend as BE  # noqa: E402
import core.paths as CPATH  # noqa: E402


@pytest.fixture
def be_state(monkeypatch):
    """backend 模块级可变状态复位 + 日志记录器（不写真实运行日志）。"""
    tok, pers = BE._API_TOKEN, BE._TOKEN_PERSISTED
    jb = dict(BE._JSBEACON)
    r = SimpleNamespace(logs=[])
    monkeypatch.setattr(BE, "log_event", lambda m: r.logs.append(str(m)))
    yield r
    BE._API_TOKEN, BE._TOKEN_PERSISTED = tok, pers
    BE._JSBEACON.clear()
    BE._JSBEACON.update(jb)


# ---------- _heal_decision（纯函数四向判定） ----------

def test_heal_decision_matrix():
    hd = BE._heal_decision
    assert hd(None, True, 0, 3, 0, 0, False) == "wait", "从未打信标 → 等待（页面没加载）"
    assert hd(60, False, 0, 3, 0, 0, False) == "wait", "窗口不可见 → 等待"
    assert hd(60, True, 0, 3, 0, 0, True) == "defer_task", "在飞任务优先于一切自愈"
    assert hd(160, True, 3, 3, 10, 400, True) == "defer_task", "在飞优先于 respawn"
    assert hd(160, True, 3, 3, 10, 400, False) == "respawn", "自愈耗尽 + 冷却到位 → 自重启"
    assert hd(160, True, 3, 3, 10, 299, False) == "wait", "告警冷却未到位 → 等待"
    assert hd(60, True, 0, 3, 130, 0, False) == "heal", "冻死 45s+ 且重载冷却 120s+ → 自愈"
    assert hd(44, True, 0, 3, 130, 0, False) == "wait", "未过 45s 冻死线 → 等待"
    assert hd(160, True, 0, 3, 10, 400, False) == "wait", "重载冷却未到位 → 等待"


# ---------- _webview_debug_args ----------

def test_webview_debug_args():
    assert BE._webview_debug_args(env={}, diagnostics=None) == (False, ""), "默认必须关"
    on, args = BE._webview_debug_args(env={"FISHEEP_WEBVIEW_DEBUG_PORT": "9229"})
    assert on is True
    assert "--remote-debugging-port=9229" in args
    assert "--remote-allow-origins=" in args, "开时必须带 Origin 白名单（铁律）"
    on2, args2 = BE._webview_debug_args(env={}, diagnostics={"webview_debug_port": True})
    assert on2 is True and args2 == args
    assert BE._webview_debug_args(env={}, diagnostics={"webview_debug_port": False}) == (False, "")
    assert BE._webview_debug_args(env={}, diagnostics="脏数据") == (False, "")


# ---------- JS 信标 ----------

def test_jsbeacon_state_and_persist(be_state, tmp_path, monkeypatch):
    BE._JSBEACON.update({"last": None, "count": 0, "view": ""})
    assert BE._jsbeacon_silent_s() is None, "从未打信标 → None（前端据此判 JS 冻死）"
    t = time.time() - 1.0
    BE._JSBEACON["last"] = t
    assert BE._jsbeacon_silent_s() == 1.0
    BE._JSBEACON["count"] = 5
    monkeypatch.setattr(CPATH, "workspace_root", lambda: str(tmp_path))
    BE._jsbeacon_persist("知识库")
    p = tmp_path / "系统" / "js_beacon.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d == {"view": "知识库", "ts": t, "count": 5}
    assert BE._read_js_beacon_file() == d, "读回上次实例留下的现场"
    p.unlink()
    assert BE._read_js_beacon_file() is None, "文件不在 → None（首启常态）"

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    BE._jsbeacon_persist("x")   # 不得抛
    assert BE._JSBEACON.get("_persist_warned") is True
    BE._jsbeacon_persist("y")
    assert sum("落盘失败" in m for m in be_state.logs) == 1, "落盘失败只告警一次"


# ---------- /api/ping + 全局安全头 ----------

def test_ping_and_security_headers(app_client, be_state):
    client, _ = app_client
    BE._JSBEACON.update({"last": None, "count": 0, "view": ""})
    r = client.get("/api/ping")
    assert r.status_code == 200
    d = r.get_json()
    assert d["ok"] is True and "ts" in d and d["js_silent_s"] is None
    assert r.headers.get("X-Content-Type-Options") == "nosniff", "after_request 全局 nosniff"


def test_jsbeacon_post_updates_state(app_client, be_state, monkeypatch):
    client, _ = app_client
    BE._JSBEACON.update({"last": None, "count": 0, "view": ""})
    seen = []
    monkeypatch.setattr(BE, "_jsbeacon_persist", lambda view: seen.append(view))
    r = client.post("/api/jsbeacon", json={"view": "知识库"})
    assert r.status_code == 200 and r.get_json() == {"ok": True}
    assert BE._JSBEACON["view"] == "知识库" and BE._JSBEACON["count"] == 1
    assert BE._JSBEACON["last"] is not None
    r2 = client.get("/api/ping")
    assert r2.get_json()["js_last_view"] == "知识库"
    assert r2.get_json()["js_silent_s"] is not None
    client.post("/api/jsbeacon", json={"view": "长" * 60})
    assert len(BE._JSBEACON["view"]) == 40, "view 必须截到 40 字"


# ---------- 静态资源路由 ----------

def test_static_assets(app_client):
    client, _ = app_client
    r = client.get("/css/style.css")
    assert r.status_code == 200
    assert r.headers.get("Content-Type", "").startswith("text/css")
    assert r.headers.get("Cache-Control") == "no-store"
    assert client.get("/css/sub/x.css").status_code == 404, "子目录/穿越 → 404"
    assert client.get("/js/missing.js").status_code == 404
    r2 = client.get("/favicon.png")
    assert r2.status_code == 200 and r2.headers.get("Content-Type", "").startswith("image/png")
    r3 = client.get("/assets/logo_fisheep.svg")
    assert r3.status_code == 200 and r3.headers.get("Content-Type", "").startswith("image/svg+xml")


def test_index_and_runs_pages(app_client, be_state, monkeypatch):
    client, _ = app_client
    tok = "ab" * 32
    monkeypatch.setattr(BE, "_api_token", lambda: tok)
    r = client.get("/")
    assert r.status_code == 200
    setc = r.headers.get("Set-Cookie", "")
    assert "__wc_token=" in setc and "HttpOnly" in setc, "首页必须种鉴权 cookie"
    assert r.headers.get("Cache-Control") == "no-store"
    r2 = client.get("/runs")
    assert r2.status_code == 200 and "text/html" in r2.headers.get("Content-Type", "")
    assert r2.headers.get("Cache-Control") == "no-store"
    assert "__wc_token=" in r2.headers.get("Set-Cookie", "")


# ---------- _attach_daemon_status ----------

def test_attach_daemon_status(be_state):
    from flask import Flask, jsonify
    fa = Flask("test_daemon_attach")

    @fa.route("/api/status")
    def st():
        return jsonify({"up": True})

    BE._attach_daemon_status(fa)
    with fa.test_client() as c:
        d = c.get("/api/status").get_json()
    assert d["up"] is True
    assert isinstance(d.get("daemons"), dict), "必须补 daemons 名册段"
    # 无 /api/status 端点的 app → 空操作不抛
    fb = Flask("test_daemon_noop")
    BE._attach_daemon_status(fb)


# ---------- handle_exception / 413 ----------

def test_handle_exception(be_state):
    from werkzeug.exceptions import HTTPException
    with BE.app.test_request_context("/api/whatever"):
        try:
            raise RuntimeError("boom 内部细节")
        except RuntimeError as e:
            body, code = BE.handle_exception(e)
    assert code == 500
    d = body.get_json()  # /api 分支 body 是 jsonify 响应（Response），需 get_json 解包
    assert d["ok"] is False and d["error"] == "服务器内部错误"
    assert "boom" not in json.dumps(d, ensure_ascii=False), "异常文本不得回显给前端"
    assert len(d["error_id"]) == 8, "error_id 供日志定位"
    with BE.app.test_request_context("/page"):
        try:
            raise RuntimeError("boom")
        except RuntimeError as e:
            out = BE.handle_exception(e)
    assert out == ("Internal Server Error", 500), "非 api 路径回纯文本"
    e404 = HTTPException(404)
    assert BE.handle_exception(e404) is e404, "HTTPException 原样透传（404 语义不变）"


def test_handle_413(app_client, be_state, monkeypatch):
    client, _ = app_client
    monkeypatch.setitem(BE.app.config, "MAX_CONTENT_LENGTH", 10)
    r = client.post("/api/jsbeacon", data="x" * 100, content_type="application/json")
    assert r.status_code == 413
    d = r.get_json()
    assert d["ok"] is False and "过大" in d["error"], "api 超限必须 JSON 提示"
    with BE.app.test_request_context("/boom"):
        body, code = BE._handle_413(None)
    assert (body, code) == ("Payload Too Large", 413), "非 api 路径纯文本"


# ---------- _api_gate（临时开启鉴权） ----------

def test_api_gate_host_and_token(app_client, be_state, monkeypatch):
    client, _ = app_client
    saved = BE._AUTH_DISABLED
    BE._AUTH_DISABLED = False
    try:
        fixed = "ab" * 32
        monkeypatch.setattr(BE, "_api_token", lambda: fixed)
        r = client.get("/api/ping", environ_overrides={"HTTP_HOST": "evil.example"})
        assert r.status_code == 403 and r.get_json()["error"] == "forbidden host"
        r2 = client.get("/api/ping")
        assert r2.status_code == 401 and r2.get_json()["error"] == "unauthorized"
        # werkzeug 3.1：jar 为空时 _add_cookies_to_wsgi 会 pop 掉手工塞的 HTTP_COOKIE，
        # 必须走 set_cookie 入 jar（等价于浏览器收到 Set-Cookie 后的后续请求）
        client.set_cookie("__wc_token", fixed)
        r3 = client.get("/api/ping")
        assert r3.status_code == 200 and r3.get_json()["ok"] is True
        monkeypatch.setattr(BE, "_api_token", lambda: "")
        r4 = client.get("/api/ping")
        assert r4.status_code == 503, "token 不可用 → fail-closed 503（不得放行）"
        r5 = client.get("/favicon.png")
        assert r5.status_code == 200, "静态资源不查 token"
    finally:
        BE._AUTH_DISABLED = saved


# ---------- _api_token / _persist_token ----------

def test_api_token_persistence(tmp_path, monkeypatch, be_state):
    BE._API_TOKEN = None
    BE._TOKEN_PERSISTED = False
    monkeypatch.setattr(CPATH, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(CPATH, "workspace_ready", lambda: False)
    t1 = BE._api_token()
    assert len(t1) == 64 and set(t1) <= set("0123456789abcdef")
    assert not (tmp_path / "系统" / "api_token.txt").exists(), "闸门未开 → 只存内存不建文件"
    monkeypatch.setattr(CPATH, "workspace_ready", lambda: True)
    assert BE._api_token() == t1, "已生成的 token 不得漂移"
    assert (tmp_path / "系统" / "api_token.txt").read_text(encoding="utf-8") == t1, \
        "开闸后必须补持久化"
    # 读回：进程重启（内存清空）后必须读盘上的旧值，界面 cookie 不失效
    BE._API_TOKEN = None
    BE._TOKEN_PERSISTED = False
    t2 = BE._api_token()
    assert t2 == t1 and BE._TOKEN_PERSISTED is True


def test_persist_token_failure_returns_false(tmp_path, monkeypatch, be_state):
    p = str(tmp_path / "子目录" / "api_token.txt")

    def boom(*a, **k):
        raise OSError("no perm")

    monkeypatch.setattr(os, "makedirs", boom)
    assert BE._persist_token(p, "t" * 64) is False, "持久化失败必须返回 False（内存 token 仍可用）"


# ---------- webview 自愈 / 自重启 ----------

def test_webview_self_heal_reload(be_state):
    class Win:
        loaded = None

        def get_current_url(self):
            return "http://127.0.0.1:8787/#view"

        def load_url(self, u):
            Win.loaded = u

    win = Win()
    BE._webview_self_heal(win, None, 1)   # n=1：普通原生重载（CDP 抓栈失败不阻塞）
    assert Win.loaded == "http://127.0.0.1:8787/#view", "当前 URL 在本机 → 原地重载"


def test_auto_respawn_dev_mode_skip(be_state, tmp_path):
    BE._auto_respawn(str(tmp_path))   # 非 frozen（开发态）→ 只留痕，绝不拉新实例
    assert any("开发环境" in m for m in be_state.logs)


# ---------- 迁移处置路由 ----------

def test_migration_resolve_bad_choice(app_client):
    client, _ = app_client
    r = client.post("/api/migration/resolve", json={"choice": "bogus"})
    assert r.status_code == 400 and r.get_json()["ok"] is False
