# -*- coding: utf-8 -*-
"""tests/unit/test_webhook_ssrf_guard.py — v1.0.800（P1-10 第 4 项）行为锁。

设置页 webhook（群机器人地址，本软件会主动 POST 的目标）写入前必须过 SSRF 校验。
校验**复用**项目既有口径 agent_tools.executors._is_safe_public_url（v1.0.660 H5，
与 fetch_webpage/download_file 同一套：http(s) 白名单 + 本机名/关键端口硬拒 +
解析后每个 IP 必须公网）——本文件锁的是"webhook 写入点确实走了这套口径"。

行为锁：
  · 存 http://127.0.0.1:9999/hook → 400 拒，配置不写入；
  · 内网/元数据/非常规 scheme → 400；
  · 公网 https（DNS 解析到公网 IP）→ 200 且 webhook 落配置；
  · 空串=不修改（v1.0.616 语义）→ 200，且不触发任何 DNS 解析。
"""
import json
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PUBLIC_IP = "101.226.64.64"   # 公网测试 IP（不真发请求，getaddrinfo 被桩）


def _fake_getaddrinfo(ip):
    import ipaddress

    def _ga(host, port, *a, **k):
        # IP 字面量按真实解析器行为返回自身（否则 10.x 会被假桩"洗白"成公网 IP）
        try:
            ipaddress.ip_address(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))]
        except ValueError:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    return _ga


def test_loopback_webhook_rejected_400(app_client, monkeypatch):
    client, cfg_path = app_client
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(PUBLIC_IP))
    r = client.post("/api/config",
                    json={"webhook": "http://127.0.0.1:9999/hook"})
    assert r.status_code == 400
    body = r.get_json()
    assert body.get("ok") is False and "安全校验" in body.get("error", "")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert not (data.get("wecom") or {}).get("webhook"), "拒了就不能写入配置"


def test_private_and_reserved_webhooks_rejected_400(app_client, monkeypatch):
    client, cfg_path = app_client
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(PUBLIC_IP))
    for bad in ("http://10.0.0.1/hook",          # 内网 A 段
                "http://192.168.1.1/hook",       # 内网 C 段
                "http://169.254.169.254/latest/meta-data/",   # 云元数据
                "ftp://qyapi.weixin.qq.com/x",   # 非常规 scheme
                "http://[::1]:8787/x"):          # IPv6 回环
        r = client.post("/api/config", json={"webhook": bad})
        assert r.status_code == 400, "必须拒：%s（%s）" % (bad, r.get_json())
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert not (data.get("wecom") or {}).get("webhook")


def test_public_webhook_allowed_and_saved(app_client, monkeypatch):
    """行为锁：https://qyapi.weixin.qq.com/…（解析到公网 IP）→ 200 且落配置。"""
    client, cfg_path = app_client
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(PUBLIC_IP))
    url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc123"
    r = client.post("/api/config", json={"webhook": url})
    assert r.status_code == 200 and r.get_json().get("ok") is True, r.get_json()
    # 配置落盘对敏感字段做 DPAPI 加密（enc:v1:…）——经配置层读回才是明文口径
    import core.config_store as cs
    assert (cs.load_config().get("wecom") or {}).get("webhook") == url


def test_webhook_unresolvable_host_fail_closed(app_client, monkeypatch):
    """域名解析失败按不安全处理（既有口径 fail-closed）→ 400。"""
    client, _cfg = app_client

    def _boom(host, port, *a, **k):
        raise socket.gaierror("name resolution failed (test)")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    r = client.post("/api/config",
                    json={"webhook": "https://unresolvable.example/hook"})
    assert r.status_code == 400


def test_empty_webhook_means_no_change_no_dns(app_client, monkeypatch):
    """空串=不修改（v1.0.616 语义）：200、且不得触发任何 DNS 解析。"""
    client, cfg_path = app_client

    def _forbidden(host, port, *a, **k):
        raise AssertionError("空串 webhook 不修改，不应发生 DNS 解析：%s" % host)

    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)
    r = client.post("/api/config", json={"webhook": ""})
    assert r.status_code == 200
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "webhook" not in (data.get("wecom") or {}), "空串不得改写 webhook"
