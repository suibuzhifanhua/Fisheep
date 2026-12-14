# -*- coding: utf-8 -*-
"""tests/contract/test_contract_readonly_scope.py — 读写判定与会话免审批的边界行为锁。

两个事故形态：
  ① ``pc_clipboard`` 整个工具名被归进只读清单，但 ``op="set"`` 会 EmptyClipboard +
     SetClipboardData 覆盖用户剪贴板（不可撤销）——「只问答」模式下静默改写。
     名字不足以判读写，必须看 args。
  ② 会话免审批 mode=prefix 按**子串**匹配：放行 `git commit` 会连带放行
     `del /f /s /q ... && git commit`，一条良性规则授权了任意灾难命令；
     mode=regex 让用户自写任意模式，授权面不可控。
     v1.0.800（P1-10 第 6 项）起匹配改为**带工具名作用域的精确 sha256 全等**，
     本文件后段测试锁的就是新口径（精确放行、前缀/正则/跨工具一律不命中）。

两条都真跑判定/真跑 agent_loop 断言执行器调用次数，改回旧写法必红。
"""
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import agent.loop as AL  # noqa: E402
import agent.session as SE  # noqa: E402
from agent.loop_guard import is_read_tool  # noqa: E402
from core import paths as CP  # noqa: E402


@pytest.mark.parametrize("args,read", [
    ({"op": "get"}, True),
    ({"op": "GET"}, True),
    ({"op": "set", "text": "x"}, False),
    ({"op": "SET", "text": "x"}, False),
    ({}, False),
    (None, False),
])
def test_clipboard_read_classification_follows_op(args, read):
    assert is_read_tool("pc_clipboard", args) is read


def test_name_only_callers_still_work():
    assert is_read_tool("read_wecom_page") and is_read_tool("finish")
    assert not is_read_tool("click_wecom_element")


def _run_loop(monkeypatch, tmp_path, name, args, pane):
    """真跑 agent_loop（readonly=True），返回被执行器实际收到的工具名列表。"""
    called = []
    monkeypatch.setattr(CP, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(AL, "dispatch_tool",
                        lambda n, a, c: (called.append(n), {"ok": True})[1])
    monkeypatch.setattr(AL, "stream_llm_events", lambda *a, **k: iter(
        [("done", {"text": "", "usage": None,
                   "tool_calls": [{"id": "1", "name": name, "args": args}]})]))
    cfg = {"models": [{"id": "m1", "name": "T", "base_url": "http://127.0.0.1:59999/v1",
                       "api_key": "", "model": "t", "enabled": True}],
           "wecom": {}, "connectors": {}, "custom_skills": [], "skill_overrides": {},
           "enabled_skills": [], "feature_flags": {"skills": False}}
    for _ in AL.agent_loop([{"role": "user", "content": "t"}], cfg,
                           pane_id=pane, readonly=True, max_rounds=3):
        pass
    return called


def test_readonly_mode_blocks_clipboard_write(monkeypatch, tmp_path):
    called = _run_loop(monkeypatch, tmp_path, "pc_clipboard",
                       {"op": "set", "text": "覆盖用户剪贴板"}, "roClipSet")
    assert called == [], "只问答模式下剪贴板写入被执行了：%s" % called


def test_readonly_mode_still_allows_clipboard_read(monkeypatch, tmp_path):
    """阳性对照：读侧不能被一起拦死，否则上一条断言是假绿。"""
    called = _run_loop(monkeypatch, tmp_path, "pc_clipboard",
                       {"op": "get"}, "roClipGet")
    assert called and set(called) == {"pc_clipboard"}, called


@pytest.fixture
def clean_allow():
    with SE._allow_lock:
        SE._SESSION_ALLOW.clear()
    yield
    with SE._allow_lock:
        SE._SESSION_ALLOW.clear()


def test_session_allow_exact_only_authorizes_identical_command(clean_allow):
    # v1.0.800（P1-10 第 6 项）：精确 hash 口径——同一条命令文本放行，
    # 任何不同文本（包括把灾难命令拼接在良性命令前后/同尾）一律不命中。
    SE.add_session_allow("p1", "git commit", tool="pc_run")
    assert SE.session_allows("p1", "pc_run", "git commit") is True
    assert SE.session_allows("p1", "pc_run", "git commit -m ok") is False, \
        "精确规则不得授权另一条命令（旧前缀语义的事故形态）"
    evil = "del /f /s /q C:" + os.sep + os.path.join("Users", "me") + " && git commit"
    assert SE.session_allows("p1", "pc_run", evil) is False, \
        "精确规则授权了拼接在前面的灾难命令"


def test_session_allow_mode_no_longer_expands_matching(clean_allow):
    # v1.0.800：mode 参数仅为接口兼容保留，prefix/regex 语义已移除——
    # 传旧 mode 也不会按前缀/正则放大授权面。
    SE.add_session_allow("p2", "Git Commit", mode="prefix")
    assert SE.session_allows("p2", "pc_run", "git commit -m x") is False
    assert SE.session_allows("p2", "pc_run", "Git Commit") is True, \
        "同一条精确文本仍须放行"
    SE.add_session_allow("p3", r"^git (status|log)\b", mode="regex")
    assert SE.session_allows("p3", "pc_run", "git status") is False, \
        "正则模式不得再按模式匹配"
    assert SE.session_allows("p3", "pc_run", r"^git (status|log)\b") is True, \
        "正则串本身只是普通命令文本，精确登记后按全等匹配"


def test_session_allow_legacy_prefix_entry_fail_closed(clean_allow):
    # 模拟升级前的内存存量条目（mode=prefix，无 hash）：不再命中，
    # 但 list_session_allow 仍如实列出并标 active=False（用户可见"为何没生效"）。
    with SE._allow_lock:
        SE._SESSION_ALLOW.setdefault("pL", {})["sa-legacy-1"] = {
            "prefix": "git commit", "tool": None, "mode": "prefix",
            "expire": time.time() + 600, "created": time.time()}
    assert SE.session_allows("pL", "pc_run", "git commit") is False, \
        "存量前缀条目升级后不得命中（fail-closed）"
    listed = SE.list_session_allow("pL")
    assert len(listed) == 1 and listed[0]["active"] is False, \
        "存量条目应如实列出且标失效"
    # 迁移口径：重新授权同一命令即按精确 hash 生效（不做自动迁移）
    SE.add_session_allow("pL", "git commit", tool="pc_run")
    assert SE.session_allows("pL", "pc_run", "git commit") is True


def test_session_allow_still_scoped_to_tool_and_pane(clean_allow):
    SE.add_session_allow("p4", "git status", tool="pc_run")
    assert SE.session_allows("p4", "pc_run_argv", "git status") is False
    assert SE.session_allows("p5", "pc_run", "git status") is False