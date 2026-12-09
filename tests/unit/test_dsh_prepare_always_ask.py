# -*- coding: utf-8 -*-
"""tests/unit/test_dsh_prepare_always_ask.py — v1.0.800（P1-10 第 2 项）行为锁。

dsh_prepare（在线等价 `npm install -g`，机器级写入）必须进审批闸门：
  · `_ALWAYS_ASK` 值 True = 凡调用即问（零参数工具没有风险参数可命中）；
  · gate_write_tool：零参数调用恒触发 __approval_needed__（auto 档也要问）；
    后台会话（bg_deny）直接拒绝不挂起；「完全访问」档按既有语义豁免；
  · 既有元组条目回归不受影响（参数命中仍问、未命中不问）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import paths  # noqa: E402
import security_ops as SO  # noqa: E402


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """审计落盘（audit_jsonl 走 paths.workspace_root）改道到 tmp。"""
    monkeypatch.setattr(paths, "workspace_root", lambda: str(tmp_path))
    return str(tmp_path)


CFG_AUTO = {"security": {"permission_level": "auto"}}
CFG_FULL = {"security": {"permission_level": "full"}}


def test_always_ask_table_has_dsh_prepare_true():
    """单一事实源：登记在 _ALWAYS_ASK 表里（值 True），不在别处另起炉灶。"""
    assert SO._ALWAYS_ASK.get("dsh_prepare") is True


def test_always_ask_hit_dsh_prepare_any_args(ws):
    """行为锁①：dsh_prepare 零参数调用恒触发（有参数也一样——它没有参数）。"""
    assert SO._always_ask_hit("dsh_prepare", {}) is True
    assert SO._always_ask_hit("dsh_prepare", {"anything": 1}) is True


def test_gate_dsh_prepare_needs_approval_in_auto_level(ws):
    """auto 档（默认）下 dsh_prepare 也必须先问——挂起等人工批准。"""
    g = SO.gate_write_tool("dsh_prepare", {}, CFG_AUTO,
                           is_read=False, background=False)
    assert isinstance(g, dict) and g.get("__approval_needed__") is True
    assert g.get("tool") == "dsh_prepare"
    # 审批弹窗显示人话标签（npm 全局安装），不能是裸工具名
    assert "dsh" in str(g.get("command", "")) and "npm" in str(g.get("command", ""))
    assert g.get("hash"), "缺 hash 则审批令牌无从签发"


def test_gate_dsh_prepare_background_denied_not_suspended(ws):
    """后台会话（定时任务）无弹窗可点 → 直接拒绝（bg_deny），不挂起。"""
    g = SO.gate_write_tool("dsh_prepare", {}, CFG_AUTO,
                           is_read=False, background=True)
    assert isinstance(g, dict) and g.get("ok") is False
    assert "error" in g
    assert not g.get("__approval_needed__"), "后台不得挂起等一个没人点的弹窗"


def test_gate_dsh_prepare_full_level_exempt(ws):
    """「完全访问」档按既有 ALWAYS_ASK 语义豁免（与 pc_run 等条目同口径）。"""
    assert SO.gate_write_tool("dsh_prepare", {}, CFG_FULL,
                              is_read=False, background=False) is None


def test_tuple_entries_regression_hit_on_arg(ws):
    """既有元组条目回归：参数命中仍问（pc_run 无 command 不问 / 有 command 问）。"""
    assert SO._always_ask_hit("pc_run", {}) is False
    assert SO._always_ask_hit("pc_run", {"command": "dir"}) is True
    assert SO._always_ask_hit("wecom_run_js", {}) is False
    assert SO._always_ask_hit("wecom_run_js", {"expression": "x"}) is True
    assert SO._always_ask_hit("save_file", {"path": "x.txt"}) is False, \
        "普通写工具不在 ALWAYS_ASK，不得被本次改动误纳入"
