# -*- coding: utf-8 -*-
"""P0-1 行为锁：看门狗"自愈"不得杀死在飞任务（v1.0.800）。

背景：旧看门狗在 JS 信标静默 45s 后无条件重载页面——重载即掐断全部 SSE，
无人值守长任务（跑课/批审/定时）被一次"自愈"不可恢复地中止，随后自重启
还会 os._exit。自愈本为保护用户，实际杀掉了它要保护的东西。

主判据（行为）：backend._heal_decision 纯函数——
  in_flight=True 且已冻死（silent>=45）→ 恒 "defer_task"（连受控自重启都延后）；
  任务消失后同冻死条件 → 恢复 "heal"（自愈放行）。
辅助判据（接线）：看门狗闭包真实引用决策函数与 agent_task_running
（按项目惯例行为锁为主，文本检查只保证接线没被摘掉）。
"""
import inspect
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import backend as B  # noqa: E402


def test_inflight_task_defers_self_heal():
    """冻死 60s 但有任务在飞 → 延后，绝不重载。"""
    assert B._heal_decision(60.0, True, 0, 3, 9999, 9999, True) == "defer_task"
    # 即便自愈次数已耗尽、距上次告警已久：有任务在飞同样不触发受控自重启
    # （自重启=os._exit，一样杀任务）
    assert B._heal_decision(400.0, True, 3, 3, 9999, 9999, True) == "defer_task"
    # 冻结边缘值 45s 同样受保护
    assert B._heal_decision(45.0, True, 0, 3, 9999, 9999, True) == "defer_task"


def test_no_inflight_restores_old_behavior():
    """无任务在飞时决策与旧口径一致（不因加守卫而改变冻死自愈时序）。"""
    assert B._heal_decision(60.0, True, 0, 3, 9999, 9999, False) == "heal"
    assert B._heal_decision(60.0, True, 2, 3, 130, 9999, False) == "heal"
    # 重载冷却中（<120s）不重复自愈
    assert B._heal_decision(60.0, True, 1, 3, 60, 9999, False) == "wait"


def test_respawn_requires_exhausted_and_idle():
    assert B._heal_decision(400.0, True, 3, 3, 9999, 400, False) == "respawn"
    # 距上次自重启告警 <300s → 冷却
    assert B._heal_decision(400.0, True, 3, 3, 9999, 100, False) == "wait"
    # 自愈次数未耗尽 → 先继续自愈，不自重启
    assert B._heal_decision(400.0, True, 1, 3, 9999, 9999, False) == "heal"


def test_not_frozen_or_invisible_waits():
    assert B._heal_decision(None, True, 0, 3, 0, 0, False) == "wait"   # 从未打信标
    assert B._heal_decision(10.0, True, 0, 3, 9999, 9999, False) == "wait"  # 未冻死
    assert B._heal_decision(60.0, False, 0, 3, 9999, 9999, False) == "wait"  # 窗口隐藏
    # 未冻死时"在飞"不参与判定（本来也不会自愈）
    assert B._heal_decision(10.0, True, 0, 3, 9999, 9999, True) == "wait"


def test_watchdog_closure_wired_to_decision_and_inflight_check():
    """辅助判据（接线）：看门狗闭包必须真实调用决策函数与在飞任务判据。"""
    src = inspect.getsource(B)
    m = re.search(r"def _js_liveness_watchdog.*?threading\.Thread\("
                  r"target=_js_liveness_watchdog", src, re.S)
    assert m, "看门狗闭包被移动/改名——本测试前提失效，请同步更新"
    body = m.group(0)
    assert "_heal_decision(" in body, "看门狗没走单一决策函数（判据又散回去了）"
    assert "_agent_task_running()" in body, "看门狗没问在飞任务（P0-1 回归）"
