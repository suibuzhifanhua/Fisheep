# -*- coding: utf-8 -*-
"""tests/unit/test_agent_interject.py — v1.0.804 行为锁（agent/interject.py）。

用户需求原话：「软件正在回答生成中的时候再打字可以进行插队或者排队：插队是马上
发给模型（期间模型不中断），排队是这轮任务做完就安排排队的对话进行」。

本模块只锁「插队信箱」这一半（排队纯前端，见 js/10-chat.js 的 __sendQueue）：
  · push 按序入箱，drain 一次性取走并清空（轮首投喂一次就够，不能重复注入）；
  · 空文本 / 超长 / 无 pane 的边界；
  · 单会话容量上限，防前端异常刷屏把上下文撑爆；
  · drop 用于任务收尾/用户停止/开新对话，必须把没投喂的丢弃（不能漏进下一条任务）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import agent.interject as IJ  # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    IJ._pending.clear()
    yield
    IJ._pending.clear()


def test_push_drain_order():
    assert IJ.push("p", "第一条")[0] is True
    assert IJ.push("p", "第二条")[0] is True
    assert IJ.pending_count("p") == 2
    assert IJ.drain("p") == ["第一条", "第二条"]
    assert IJ.pending_count("p") == 0, "drain 取出即清空，同一批不得二次投喂"
    assert IJ.drain("p") == []


def test_push_rejects_empty_and_missing_pane():
    assert IJ.push("p", "   ")[0] is False
    assert IJ.push("", "hi")[0] is False
    assert IJ.push(None, "hi")[0] is False


def test_push_truncates_long_text():
    ok, _ = IJ.push("p", "字" * (IJ.MAX_TEXT_CHARS + 500))
    assert ok is True
    assert len(IJ.drain("p")[0]) == IJ.MAX_TEXT_CHARS


def test_push_caps_pending():
    for i in range(IJ.MAX_PENDING):
        assert IJ.push("p", "m%d" % i)[0] is True
    ok, why = IJ.push("p", "overflow")
    assert ok is False and "过多" in why
    assert IJ.pending_count("p") == IJ.MAX_PENDING


def test_drop_clears():
    IJ.push("p", "x")
    IJ.drop("p")
    assert IJ.pending_count("p") == 0


def test_panes_are_isolated():
    IJ.push("a", "for-a")
    IJ.push("b", "for-b")
    assert IJ.drain("a") == ["for-a"]
    assert IJ.drain("b") == ["for-b"]
