# -*- coding: utf-8 -*-
"""tests/unit/test_connector_path_guard.py — v1.0.800（P1-10 第 3 项）行为锁。

连接器 path 参数 SSRF 防护：path 只允许相对路径。
  · 含 `://`（URL scheme）→ 拒（file:///etc/passwd、http://10.0.0.1/x）；
  · 路径段为 `..` → 拒（../../x，含中段的 a/../b）；
  · 相对路径（data/foo.csv、/v1/users 这类 API 路由）→ 放行；
  · 拒绝时返回结构与其它校验失败一致（{"ok": False, "error": …}），不发起请求。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import agent_tools.connectors as CT  # noqa: E402


def test_check_rel_path_rejects_url_scheme():
    for bad in ("file:///etc/passwd", "FILE:///%2Fetc%2Fpasswd",
                "http://10.0.0.1/x", "https://internal.corp/x",
                "ftp://169.254.169.254/latest"):
        assert CT._check_rel_path(bad), "必须拒：%s" % bad


def test_check_rel_path_rejects_parent_traversal():
    for bad in ("../../x", "a/../../x", "..\\..\\evil", "foo/.."):
        assert CT._check_rel_path(bad), "必须拒：%s" % bad


def test_check_rel_path_allows_relative():
    for ok in ("", None, "data/foo.csv", "/v1/users", "v1/users?id=1",
               "a..b/c..d"):   # 段内出现 .. 字符不算父目录穿越
        assert CT._check_rel_path(ok) == "", "必须放行：%r" % (ok,)


class _FakeResp:
    status_code = 200
    text = "ok-body"


@pytest.fixture
def fake_requests(monkeypatch):
    """替换 connectors 模块引用的 requests，捕获真实发起的 URL。"""
    calls = []

    class _Fake:
        @staticmethod
        def request(method, url, **kw):
            calls.append((method, url))
            return _FakeResp()

    monkeypatch.setattr(CT, "requests", _Fake())
    return calls


CONN = {"id": "generic-http"}
CC = {"base_url": "https://api.example.com"}


def _run(path, calls, method="GET", connector=None):
    conn = connector or CONN
    return CT.run_connector(conn, CC, {"method": method, "path": path}), calls


def test_ssrf_paths_rejected_with_standard_error_shape(capsys, fake_requests):
    """行为锁：三类恶意 path 均拒，且结构与其它校验失败一致、不发起请求。"""
    for bad in ("file:///etc/passwd", "http://10.0.0.1/x", "../../x"):
        r, calls = _run(bad, fake_requests)
        assert r.get("ok") is False
        assert "error" in r and "path" in r["error"]
        assert calls == [], "被拒 path 不得发起任何 HTTP 请求"
    capsys.readouterr()   # log_event 走缓冲，这里不消费


def test_relative_path_allowed_and_url_spliced(capsys, fake_requests):
    """行为锁：data/foo.csv 放行，拼到 base 上发出；/v1/users 保持前导斜杠。"""
    r, _ = _run("data/foo.csv", fake_requests)
    assert fake_requests == [("GET", "https://api.example.com/data/foo.csv")]
    assert r.get("status") == 200 and r.get("body") == "ok-body"

    fake_requests.clear()
    r2, _ = _run("/v1/users", fake_requests)
    assert fake_requests == [("GET", "https://api.example.com/v1/users")]
    assert r2.get("status") == 200


def test_unknown_connector_still_rejected(fake_requests):
    r, _ = _run("data/x", fake_requests, connector={"id": "nope"})
    assert r.get("ok") is False and "未知连接器" in r["error"]
    assert fake_requests == []


def test_empty_base_does_not_enable_scheme_path(capsys, fake_requests):
    """base 为空（配置缺失/被清空）时，path 会**整体成为**请求目标——
    故带 scheme 的 path 无论 base 是什么都必须在此前被拒（SSRF 口子）。"""
    r = CT.run_connector(CONN, {"base_url": ""},
                         {"method": "GET", "path": "http://10.0.0.1/x"})
    assert r.get("ok") is False and fake_requests == []
    capsys.readouterr()
