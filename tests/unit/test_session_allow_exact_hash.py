# -*- coding: utf-8 -*-
"""tests/unit/test_session_allow_exact_hash.py — v1.0.800（P1-10 第 6 项）行为锁。

会话免审批从前缀/正则匹配改为**精确 hash 匹配**（带工具名作用域）：
  · 条目存精确 sha256（小写 hex）：sha256(f"{tool}\\n{command_text}")，
    无工具限定时 tool 取空串；匹配只做全等比较（hash 统一 lowercase 后比）；
  · 前缀/正则语义删除：mode 参数仅为接口兼容保留；
  · 存量 prefix/regex 条目加载后不命中（fail-closed），但列表仍如实列出
    （active=False，前端可见"为何没生效"）；迁移口径=重新授权，不自动迁移；
  · 路由响应字段适配：GET /all 与 GET 单会话都带 active 字段。
"""
import hashlib
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import agent.session as SE  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_allow():
    with SE._allow_lock:
        SE._SESSION_ALLOW.clear()
    yield
    with SE._allow_lock:
        SE._SESSION_ALLOW.clear()


def _stored(pane, rid):
    return SE._SESSION_ALLOW[pane][rid]


def test_hash_formula_tool_scoped_lowercase_hex():
    rid = SE.add_session_allow("p", "git status", tool="pc_run")
    r = _stored("p", rid)
    expect = hashlib.sha256(b"pc_run\ngit status").hexdigest().lower()
    assert r["hash"] == expect, "hash 必须是 sha256(f'{tool}\\n{命令}') 小写 hex"
    assert r["mode"] == "exact"


def test_hash_formula_no_tool_uses_empty_scope():
    rid = SE.add_session_allow("p", "git status")
    r = _stored("p", rid)
    assert r["hash"] == hashlib.sha256(b"\ngit status").hexdigest().lower()


def test_exact_hit_and_same_hex_other_case_still_hits():
    """行为锁：精确 hash 命中放行；同 hash 不同大小写放行（统一 lowercase 比较）。"""
    rid = SE.add_session_allow("p", "git status", tool="pc_run")
    assert SE.session_allows("p", "pc_run", "git status") is True
    # 手工把存储的 hex 写成大写 → 比较前 lowercase，仍命中
    r = _stored("p", rid)
    r["hash"] = r["hash"].upper()
    assert SE.session_allows("p", "pc_run", "git status") is True


def test_prefix_semantics_removed():
    """行为锁：前缀条目不再命中——授权 'git commit' 不等于授权 'git commit -m x'。"""
    SE.add_session_allow("p", "git commit", tool="pc_run")
    assert SE.session_allows("p", "pc_run", "git commit") is True
    assert SE.session_allows("p", "pc_run", "git commit -m ok") is False
    evil = "del /f /s /q C:\\Users\\me && git commit"
    assert SE.session_allows("p", "pc_run", evil) is False


def test_regex_mode_no_longer_compiles_or_matches():
    """mode=regex 仅为接口兼容保留：字符串按**字面命令文本**登记，不做正则匹配。"""
    rid = SE.add_session_allow("p", r"^git (status|log)\b", mode="regex")
    assert SE.session_allows("p", "pc_run", "git status") is False, \
        "正则模式不得按模式匹配"
    assert SE.session_allows("p", "pc_run", r"^git (status|log)\b") is True, \
        "正则串本身作为普通命令文本仍可按精确登记命中"
    assert _stored("p", rid)["mode"] == "exact"


def test_cross_tool_collision_blocked():
    """带工具名作用域：pc_run 的授权不得被 pc_run_argv 的同文本调用吃掉。"""
    SE.add_session_allow("p", "git status", tool="pc_run")
    assert SE.session_allows("p", "pc_run_argv", "git status") is False


def test_no_tool_rule_matches_any_tool_with_same_text():
    """无工具限定=用户显式选"任意工具"：同一条命令文本在任一工具都命中。"""
    SE.add_session_allow("p", "git status")
    assert SE.session_allows("p", "pc_run", "git status") is True
    assert SE.session_allows("p", "pc_run_argv", "git status") is True
    assert SE.session_allows("p", "pc_run", "git status --short") is False


def test_pane_scope_and_expiry_unchanged():
    SE.add_session_allow("p1", "git status", tool="pc_run", ttl=60)
    assert SE.session_allows("p1", "pc_run", "git status") is True
    assert SE.session_allows("p2", "pc_run", "git status") is False, "只在本会话有效"
    r = _stored("p1", list(SE._SESSION_ALLOW["p1"])[0])
    r["expire"] = time.time() - 1
    assert SE.session_allows("p1", "pc_run", "git status") is False, "过期即失效"


def test_dedup_renews_same_rule():
    rid1 = SE.add_session_allow("p", "git status", tool="pc_run")
    with SE._allow_lock:
        exp1 = _stored("p", rid1)["expire"]
    time.sleep(0.01)
    rid2 = SE.add_session_allow("p", "git status", tool="pc_run")
    assert rid1 == rid2, "同文本同工具应续期而不是新增"
    with SE._allow_lock:
        assert _stored("p", rid1)["expire"] > exp1


def test_legacy_prefix_entry_fail_closed_but_listed():
    """行为锁：存量前缀条目加载后不命中，但列表如实列出（active=False）。"""
    with SE._allow_lock:
        SE._SESSION_ALLOW.setdefault("pL", {})["sa-legacy-1"] = {
            "prefix": "git commit", "tool": None, "mode": "prefix",
            "expire": time.time() + 600, "created": time.time()}
    assert SE.session_allows("pL", "pc_run", "git commit") is False, \
        "存量前缀条目不得命中（fail-closed）"
    listed = SE.list_session_allow("pL")
    assert len(listed) == 1 and listed[0]["active"] is False, \
        "存量条目须如实列出并标失效，不静默消失"
    # 迁移口径：重新授权即按精确 hash 生效（不做自动迁移）
    SE.add_session_allow("pL", "git commit", tool="pc_run")
    listed2 = SE.list_session_allow("pL")
    actives = [i for i in listed2 if i["active"]]
    assert len(actives) == 1 and actives[0]["prefix"] == "git commit"
    assert SE.session_allows("pL", "pc_run", "git commit") is True


def test_routes_list_includes_active_field(monkeypatch, app_client):
    """路由响应字段适配：/all 与单会话 GET 都带 active（存量条目前端可见）。"""
    client, _cfg = app_client
    SE.add_session_allow("conv_a", "git commit")
    with SE._allow_lock:
        SE._SESSION_ALLOW.setdefault("conv_a", {})["sa-legacy-9"] = {
            "prefix": "rm -rf /tmp/x", "tool": None, "mode": "prefix",
            "expire": time.time() + 600, "created": time.time()}
    d = client.get("/api/security/session-allow/all").get_json()
    items = {(i["pane_id"], i["prefix"]): i for i in d["items"]}
    assert items[("conv_a", "git commit")]["active"] is True
    assert items[("conv_a", "rm -rf /tmp/x")]["active"] is False, \
        "存量正则/前缀条目在 /all 里必须如实可见"
    d2 = client.get("/api/security/session-allow?pane_id=conv_a").get_json()
    assert all("active" in i for i in d2["items"])


def test_route_add_registers_exact_rule(app_client):
    client, _cfg = app_client
    r = client.post("/api/security/session-allow",
                    json={"pane_id": "conv_x", "prefix": "git status",
                          "tool": "pc_run"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    rid = r.get_json()["id"]
    assert _stored("conv_x", rid)["mode"] == "exact"
    assert SE.session_allows("conv_x", "pc_run", "git status") is True
