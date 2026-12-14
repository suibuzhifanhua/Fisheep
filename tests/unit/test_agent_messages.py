# -*- coding: utf-8 -*-
"""tests/unit/test_agent_messages.py — P2-13 行为锁（v1.0.800，agent/messages.py 覆盖）。

消息压缩链路的行为口径（全部显式小阈值直打，不依赖生产默认值）：
  · _msg_chars：content + tool_calls.arguments 都要计入（只算 content 会低估）；
  · _high_value_summary：逐工具分支（错误轨 / read_wecom_fields / run_rule_check /
    页面抓取 / read_workspace_file / 其余 → None）；
  · _compress_loop_msgs：空输入 / prev_total 快捷 / 未超阈值 / 中间折叠（前导保留 +
    user 摘要 + 工具名 + 高价值结构化 + 最近一步结果）/ 孤儿 tool 丢弃 /
    无中间段 → 大 tool 直接截断 / 折叠后仍超阈值 → 二次截断 / 摘要 1500 封顶；
  · _shave_tool_results：只动 role=tool、>cap 才截、原消息不得被就地改写。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from agent import messages as AM  # noqa: E402


@pytest.fixture(autouse=True)
def _quiet_log(monkeypatch):
    """压缩路径会打日志——收进记录器，不写真实运行日志。"""
    logs = []
    monkeypatch.setattr(AM, "log_event", lambda m: logs.append(str(m)))
    yield logs


def _u(text, role="user"):
    return {"role": role, "content": text}


def _tc(cid, name, args="{}"):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "function": {"name": name, "arguments": args}}]}


def _tool(cid, content):
    return {"role": "tool", "tool_call_id": cid, "content": content}


# ---------- _msg_chars ----------

def test_msg_chars():
    assert AM._msg_chars({"content": "abc"}) == 3
    assert AM._msg_chars({}) == 0
    assert AM._msg_chars({"content": None}) == 0
    m = {"content": "", "tool_calls": [{"function": {"name": "read", "arguments": '{"a":1}'}}]}
    assert AM._msg_chars(m) == 4 + 7, "工具参数字符必须计入（旧口径只算 content 会低估）"
    assert AM._msg_chars({"tool_calls": [{}]}) == 0, "无 function 段的 tool_call 计 0"


# ---------- _high_value_summary ----------

def test_hv_summary_non_dict_and_error():
    assert AM._high_value_summary("read_wecom_fields", "str") is None
    assert AM._high_value_summary("read_wecom_fields", None) is None
    assert AM._high_value_summary("x", [1, 2]) is None
    assert AM._high_value_summary("read_wecom_fields",
                                  {"ok": False, "error": "boom"}) == "read_wecom_fields: 失败 boom"
    assert AM._high_value_summary("run_rule_check", {"__error__": "e2"}) == "run_rule_check: 失败 e2"


def test_hv_summary_read_wecom_fields():
    obj = {"fields": [
        {"key": "姓名", "count": 3, "snippets": ["张三", "李四", "王五"]},
        {"key": "部门", "count": 1},
        {"key": "手机", "count": 0},
        "bad-entry",
    ], "waited": True, "all_labels": ["姓名", "部门", "手机"]}
    s = AM._high_value_summary("read_wecom_fields", obj)
    assert s.startswith("read_wecom_fields: 字段命中 ")
    assert "姓名=3次【张三 | 李四】" in s, "snippets 保留前两条实际值（审核防失真）"
    assert "部门=1次" in s
    assert "手机=0（未找到）" in s
    assert "（已等待加载）" in s
    assert "页面字段: 姓名、部门、手机" in s
    assert "bad-entry" not in s, "非 dict 字段项跳过不炸"
    # 无 fields 键 → 落空返回 None（走通用截断兜底）
    assert AM._high_value_summary("read_wecom_fields", {"ok": True}) is None
    # 空 fields 列表 → 全部未命中
    s2 = AM._high_value_summary("read_wecom_fields", {"fields": []})
    assert "全部未命中" in s2


def test_hv_summary_run_rule_check():
    s = AM._high_value_summary("run_rule_check",
                               {"result": "pass", "verdict": "全部符合",
                                "hits": ["h1", "h2"], "fails": ["f1", "f2", "f3"]})
    assert s == "run_rule_check: 判定=pass；结论=全部符合；命中=h1、h2；不符项=3"
    assert AM._high_value_summary("run_rule_check", {"result": None}) is None
    assert AM._high_value_summary("run_rule_check", {"result": "pass"}) == "run_rule_check: 判定=pass"


def test_hv_summary_page_and_file():
    t = "T" * 50
    assert AM._high_value_summary("read_wecom_page",
                                  {"title": t, "body_len": 123, "struct": [1, 2]}) \
        == "read_wecom_page: 窗口「" + "T" * 30 + "」正文 123 字符，可交互元素 2 个"
    # 无 body_len 但 body 是 str → 按 body 长度兜底；无 struct → 不报元素数
    assert AM._high_value_summary("capture_wecom_window", {"body": "abcd"}) \
        == "capture_wecom_window: 窗口「」正文 4 字符"
    assert AM._high_value_summary("read_workspace_file",
                                  {"path": "a/b.md", "char_count": 9}) \
        == "read_workspace_file: 文件 a/b.md（9 字符）"
    assert AM._high_value_summary("read_workspace_file", {"filename": "f.txt"}) \
        == "read_workspace_file: 文件 f.txt（0 字符）"
    assert AM._high_value_summary("read_workspace_file", {}) is None
    assert AM._high_value_summary("some_other_tool", {"path": "x"}) is None


# ---------- _compress_loop_msgs ----------

def test_compress_empty_and_prev_total_shortcut():
    msgs, total = AM._compress_loop_msgs([])
    assert msgs == [] and total == 0
    m2 = [_u("短" * 10)]
    r, t = AM._compress_loop_msgs(m2, threshold=100, prev_total=50)
    assert r is m2 and t == 50, "prev_total 未超阈值 → 原样返回（P3-8 省全量求和）"
    m3 = [_u("短" * 10)]
    r, t = AM._compress_loop_msgs(m3, threshold=100)
    assert r is m3 and t == 10, "全量求和未超阈值 → 原样返回"


def test_compress_fold_middle():
    head = _u("原始指令" * 10)
    a1 = _tc("c1", "read_workspace_file")
    mid_user = _u("中间用户补充")
    t1 = _tool("c1", json.dumps({"path": "a.md", "char_count": 999, "content": "x" * 1000}))
    tail = _u("最近的对话", role="assistant")
    msgs = [head, a1, mid_user, t1, tail]
    new, total = AM._compress_loop_msgs(msgs, threshold=400, keep_leading=1, keep_recent=1)
    assert new[0] is head, "最前原始指令必须原文保留"
    assert new[-1] is tail, "最近消息必须原文保留"
    sm = new[1]
    assert sm["role"] == "user" and "压缩" in sm["content"]
    assert "期间用户/系统消息摘要" in sm["content"] and "中间用户补充" in sm["content"]
    assert "期间已执行工具：read_workspace_file" in sm["content"]
    assert "关键结果：read_workspace_file: 文件 a.md（999 字符）" in sm["content"]
    assert "最近一步结果：" in sm["content"]
    assert len(new) == 3
    assert total < 400, "折叠后必须真正减下来：%d" % total


def test_compress_orphan_tool_popped():
    """recent 头部是孤儿 tool（其 assistant 配对落在 leading 边界外）→ 丢弃，不拼无配对头。"""
    head = _u("指令" * 20)
    orphan = _tool("cX", "orphan tool result " * 5)
    msgs = [head, orphan]
    new, _ = AM._compress_loop_msgs(msgs, threshold=50, keep_leading=1, keep_recent=1)
    assert new[0] is head
    assert all(m.get("role") != "tool" for m in new[1:]), "孤儿 tool 不得留在 recent 头部"
    assert len(new) == 2 and new[1]["role"] == "user"
    assert "压缩" in new[1]["content"]


def test_compress_shave_when_no_middle():
    """中间无可压缩段（leading+recent 占满）但总量超阈值 → 直接截断大 tool。"""
    u1 = _u("A" * 60)
    u2 = _u("B" * 60)
    a2 = _tc("c9", "read_wecom_page")
    big = _tool("c9", "y" * 9000)
    msgs = [u1, u2, a2, big]
    new, total = AM._compress_loop_msgs(msgs, threshold=100, keep_leading=2, keep_recent=2)
    tools = [m for m in new if m.get("role") == "tool"]
    assert len(tools) == 1
    c = str(tools[0]["content"])
    assert c.startswith("y" * 4000) and "已截断" in c, "大 tool 结果必须截到 cap + 标注"
    assert big["content"] == "y" * 9000, "原消息不得被就地改写"
    assert total < 10000


def test_compress_second_shave_after_fold():
    """折叠后仍超阈值（前导本身巨大 + recent 里还有大 tool）→ 二次截断。"""
    ubig = _u("Z" * 6000)
    umid = _u("中间")
    a1 = _tc("c1", "read_wecom_page")
    t1 = _tool("c1", "r" * 9000)
    a2 = _tc("c2", "read_wecom_fields")
    t2 = _tool("c2", "s" * 9000)
    b = _u("尾", role="assistant")
    msgs = [ubig, umid, a1, t1, a2, t2, b]
    new, total = AM._compress_loop_msgs(msgs, threshold=8000, keep_leading=1, keep_recent=3)
    folded_tool = [m for m in new if m.get("role") == "tool" and m.get("tool_call_id") == "c2"]
    assert len(folded_tool) == 1
    assert "已截断" in str(folded_tool[0]["content"]), "recent 内的大 tool 必须被二次截断"
    assert t2["content"] == "s" * 9000, "原消息不得被就地改写"
    assert new[0] is ubig
    assert total < 20000


def test_compress_summary_capped_at_1500():
    head = _u("首" * 10)
    names = ["tool_name_%03d_xxx" % i for i in range(100)]
    a1 = {"role": "assistant", "content": "",
          "tool_calls": [{"id": "c%d" % i, "function": {"name": n, "arguments": "{}"}}
                         for i, n in enumerate(names)]}
    tail = _u("尾", role="assistant")
    new, _ = AM._compress_loop_msgs([head, a1, tail], threshold=10, keep_leading=1, keep_recent=1)
    sm = new[1]["content"]
    assert "…" in sm, "超 1500 的摘要必须截断并标注"
    assert len(sm) < 1500 + 120, "摘要段必须被 1500 上限钳住：%d" % len(sm)


# ---------- _shave_tool_results ----------

def test_shave_tool_results():
    big = _tool("c1", "x" * 5000)
    exact = _tool("c2", "y" * 4000)
    chat = _u("z" * 5000)
    out = AM._shave_tool_results([big, exact, chat], threshold=10, cap=4000)
    assert out[0] is not big
    c = str(out[0]["content"])
    assert c.startswith("x" * 4000) and "已截断" in c and "5000" in c
    assert out[0]["tool_call_id"] == "c1", "截断必须保留消息其余字段"
    assert big["content"] == "x" * 5000, "原消息不得被就地改写"
    assert out[1] is exact, "恰好 cap 长度不截（只截 >cap）"
    assert out[2] is chat, "非 tool 消息原样"
    assert AM._shave_tool_results([], 10) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
