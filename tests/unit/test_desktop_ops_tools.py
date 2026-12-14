# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_ops_tools.py — 电脑操控 P0（v1.0.798）：工具接线契约锁。

四层独立、互不替代（方案 §2.3）：
- dispatch.build_agent_tools：feature_flags.desktop_ops 开 → 才注入 6 个 desktop_* 工具；
- executors._desktop_gate：flag 关 → handler 侧兜底拒绝（防旧上下文/技能残留硬调）；
- security_ops._ALWAYS_ASK：写三件套参数级非空 → 逐次审批（auto 档也问，full 档豁免，
  后台会话直接拒绝）；
- loop_guard._EXTRA_READ_TOOLS + registry._PARALLEL_SAFE_TOOLS：只读三件套免审批、可并行。

审计落盘/令牌表按 test_security_gate 同款口径打桩，不写真 产物库/日志/安全审计.jsonl。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import security_ops as SO   # noqa: E402
from core.result import is_err, err_msg   # noqa: E402
from agent_tools import build_agent_tools   # noqa: E402
from agent_tools import dispatch as DP   # noqa: E402
from agent_tools import executors as EX   # noqa: E402
from agent_tools.registry import TOOLS, _PARALLEL_SAFE_TOOLS   # noqa: E402
from agent import loop_guard   # noqa: E402
from desktop import ui_ops   # noqa: E402

DESK = ("desktop_list_windows", "desktop_capture", "desktop_ui_tree",
        "desktop_click", "desktop_type", "desktop_key")
DESK_READ = ("desktop_list_windows", "desktop_capture", "desktop_ui_tree")
DESK_WRITE = ("desktop_click", "desktop_type", "desktop_key")

BASE = {"enabled_skills": None, "skill_overrides": {}, "connectors": {},
        "wecom": {}, "models": [], "judge_model_id": ""}


def _names(tools):
    return {t.get("function", {}).get("name") for t in tools}


def _build(flags):
    # 企微探测走负向缓存（不碰真实 CDP/tasklist）
    DP._wecom_ok_cache["v"] = False
    DP._wecom_ok_cache["ts"] = float("inf")
    return build_agent_tools({**BASE, "feature_flags": flags})


@pytest.fixture(autouse=True)
def _no_audit_write(monkeypatch):
    """同 test_security_gate：审计指向内存、令牌表清空——测试不写真审计文件，
    也读不到上一条测试残留的一次性批准令牌。"""
    rec = []
    monkeypatch.setattr(SO, "audit", lambda *a, **k: rec.append(a))
    with SO._lock:
        SO._grants.clear()
    return rec


class _TinyFake:
    """handler 层测试用的最小后端（只走 list_windows / iter_controls / invoke）。"""

    def __init__(self):
        self.calls = []

    def list_windows(self):
        self.calls.append(("list_windows",))
        from desktop import ui_ops as uo
        return [uo.WinInfo(title="记事本", cls="Notepad", pid=1,
                           proc="notepad.exe", rect=(0, 0, 800, 600), handle=object())]

    def iter_controls(self, win):
        from desktop import ui_ops as uo
        return [uo.CtrlInfo(type="Button", name="保存", visible=True, enabled=True,
                            rect=(10, 10, 90, 40), handle=object())]

    def invoke(self, ctrl):
        self.calls.append(("invoke", ctrl.name))
        return True, "invoke", "UIA Invoke（未动鼠标）"

    def set_value(self, ctrl, text):
        return True, "value", "ok"

    def click_ctrl(self, ctrl):
        return True, "ok"

    def key(self, win, keys):
        return True, "ok"

    def capture(self, win, out_dir):
        return os.path.join(out_dir, "x.png"), 10, 10


@pytest.fixture()
def tiny(monkeypatch):
    b = _TinyFake()
    ui_ops.set_backend(b)
    _real_set_backend = ui_ops.set_backend
    monkeypatch.setattr(ui_ops, "set_backend", lambda x: None)   # 防测试中途被复位
    yield b
    # v1.0.831：teardown 必须用**真函数**复位——上面把 set_backend 桩成了 no-op，
    # 旧写法 ui_ops.set_backend(None) 实际调的是桩，全局 _backend 从未清掉，
    # 泄漏到同进程后续测试（test_desktop_uia_worker 期望走 worker 路径却被
    # 注入后端直连短路，-n 8 loadfile 下偶发 5 连红）。
    _real_set_backend(None)


# ---------------------------------------------------------------- 注入门控
class TestInjection:
    def test_flag_off_injects_nothing(self):
        tools, prompts = _build({})
        assert not _names(tools) & set(DESK), "flag 缺省（关）不得注入 desktop_* 工具"
        assert "【电脑操控】" not in prompts

    def test_flag_on_injects_all_six_with_prompt(self):
        tools, prompts = _build({"desktop_ops": True})
        assert set(DESK) <= _names(tools)
        assert "【电脑操控】" in prompts
        assert "审批" in prompts   # 提示词侧也说清"每次弹审批窗"

    def test_flag_false_explicit_same_as_off(self):
        tools, _ = _build({"desktop_ops": False})
        assert not _names(tools) & set(DESK)


# ---------------------------------------------------------------- handler 兜底
class TestHandlerGate:
    def test_all_six_blocked_when_flag_off(self):
        for name in DESK:
            r = EX._TOOL_HANDLERS[name]({}, {"feature_flags": {}})
            assert r["ok"] is False and "电脑操控未开启" in r["error"], (name, r)

    def test_flag_on_read_tool_runs(self, tiny):
        r = EX._TOOL_HANDLERS["desktop_list_windows"]({},
                                                    {"feature_flags": {"desktop_ops": True}})
        assert r["ok"] is True and r["count"] == 1
        assert ("list_windows",) in tiny.calls

    def test_flag_on_write_tool_runs(self, tiny):
        r = EX._TOOL_HANDLERS["desktop_click"]({"pick": "1", "target": "保存"},
                                               {"feature_flags": {"desktop_ops": True}})
        assert r["ok"] is True and r["mode"] == "invoke"
        assert ("invoke", "保存") in tiny.calls

    def test_flag_on_capture_runs(self, tiny):
        r = EX._TOOL_HANDLERS["desktop_capture"]({"pick": "1"},
                                                {"feature_flags": {"desktop_ops": True}})
        assert r["ok"] is True and r["path"].endswith(".png")


# ---------------------------------------------------------------- 读写口径
class TestReadWriteSplit:
    def test_parallel_safe_has_reads_only(self):
        assert set(DESK_READ) <= set(_PARALLEL_SAFE_TOOLS)
        assert not set(DESK_WRITE) & set(_PARALLEL_SAFE_TOOLS), \
            "写三件套进并行白名单 = 审批形同虚设"

    def test_loop_guard_read_split(self):
        for name in DESK_READ:
            assert loop_guard.is_read_tool(name) is True, name
        for name in DESK_WRITE:
            assert loop_guard.is_read_tool(name) is False, name


# ---------------------------------------------------------------- 逐次审批
class TestAlwaysAsk:
    def test_write_hits_on_nonempty_param(self):
        assert SO._always_ask_hit("desktop_click", {"target": "保存"}) is True
        assert SO._always_ask_hit("desktop_type", {"text": "hello"}) is True
        assert SO._always_ask_hit("desktop_key", {"keys": "enter"}) is True

    def test_write_empty_param_no_hit(self):
        """参数空 = 没写东西，不命中（与 _ALWAYS_ASK 参数级口径一致）。"""
        assert SO._always_ask_hit("desktop_click", {"target": ""}) is False
        assert SO._always_ask_hit("desktop_type", {}) is False
        assert SO._always_ask_hit("desktop_key", {}) is False

    def test_reads_never_in_always_ask(self):
        for name in DESK_READ:
            assert name not in SO._ALWAYS_ASK

    def test_labels_are_readable(self):
        for name in DESK:
            lab = SO.tool_action_label(name, {"target": "保存", "text": "x", "keys": "enter"})
            assert name not in lab, (name, lab)   # 不显示裸工具名
        assert "保存" in SO.tool_action_label("desktop_click", {"target": "保存"})
        assert "x" in SO.tool_action_label("desktop_type", {"target": "t", "text": "x"})
        assert "enter" in SO.tool_action_label("desktop_key", {"keys": "enter"})

    def test_auto_level_asks_for_desktop_writes(self):
        r = SO.gate_write_tool("desktop_click", {"pick": "1", "target": "保存"}, {},
                               level="auto", is_read=False, background=False)
        assert isinstance(r, dict) and r.get("__approval_needed__"), r
        assert r["tool"] == "desktop_click" and "hash" in r

    def test_full_level_is_the_explicit_opt_out(self):
        assert SO.gate_write_tool("desktop_click", {"target": "保存"}, {},
                                  level="full", is_read=False, background=False) is None

    def test_background_session_rejected_not_hung(self):
        r = SO.gate_write_tool("desktop_type", {"pick": "1", "target": "t", "text": "x"}, {},
                               level="auto", is_read=False, background=True)
        assert is_err(r) and not r.get("__approval_needed__")
        assert "后台" in err_msg(r) or "定时" in err_msg(r)

    def test_read_tools_never_gated(self):
        for name in DESK_READ:
            assert SO.gate_write_tool(name, {"pick": "1"}, {}, level="ask_every",
                                       is_read=True, background=False) is None


# ---------------------------------------------------------------- registry 完整性
class TestRegistry:
    def test_all_six_registered_with_handlers(self):
        names = {t["function"]["name"] for t in TOOLS}
        assert set(DESK) <= names
        for name in DESK:
            assert EX._TOOL_HANDLERS.get(name) is not None, name

    def test_write_descriptions_carry_approval_warning(self):
        by = {t["function"]["name"]: t["function"]["description"] for t in TOOLS}
        for name in DESK_WRITE:
            assert "审批" in by[name], (name, by[name])
