# -*- coding: utf-8 -*-
"""tests/unit/test_paths_ws_throttle.py — P1-1 行为锁：产物库 makedirs 节流（v1.0.800）。

旧实现：闸门打开后每次 workspace_root() 都 6× makedirs（根 + 5 个可写子目录，
exist_ok=True 已存在时照样逐个发系统调用）——每 token 热路径上的隐藏 syscall。
新口径「开闸建一次 + 小时级兜底」：
  · 闸门打开 → 建一次并记时间戳；_WS_DIRS_INTERVAL_S(3600s) 内热路径零 makedirs；
  · allow_workspace_creation 用 force=True 绕过节流（开闸瞬间必建成，两态语义不变）；
  · 闸门关闭 → 依旧只回路径、一个目录都不建（v1.0.619 归位时序锁保持）。

v1.0.800 防串扰设计：仓库里若干老测试文件（test_misc_fixes / test_skill_evolve /
test_cdp_targets 等）在**模块级**永久把 core.paths.workspace_root 换成 lambda 且不复
原——批量运行时本文件测试执行时 paths.workspace_root 可能早已被别的桩顶掉。因此：
  · 本文件收集期（早于那些文件执行）捕获真实函数，按 __name__ 判定是否被污染；
  · 被污染时，依赖真实函数的用例 pytest.skip（节流本身用例不受影响）；
  · 节流主逻辑一律直测 _create_workspace_dirs()（模块属性，无人换桩）；
  · fixture 期间把真实 workspace_root 装回、退出时还原原引用，净效果对其他测试为零。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import paths  # noqa: E402

# 收集期捕获真实 workspace_root；若此刻已被老测试的模块级 lambda 顶掉则置 None。
_REAL_WS_ROOT = paths.workspace_root
if getattr(_REAL_WS_ROOT, "__name__", "") != "workspace_root":
    _REAL_WS_ROOT = None

_SKIP_REAL_ROOT = "core.paths.workspace_root 已被其他测试文件的模块级桩顶掉（未复原），无法校验真实函数语义"


@pytest.fixture
def fresh_gate(tmp_path, monkeypatch):
    """全新闸门 + 应用目录改道 tmp（不碰真实 产物库/）。退出时闸门复位回关闭。"""
    paths._reset_workspace_gate_for_tests()
    monkeypatch.setattr(paths, "_app_dir", lambda: str(tmp_path))
    prev_root = paths.workspace_root
    if _REAL_WS_ROOT is not None:
        paths.workspace_root = _REAL_WS_ROOT   # 顶掉可能泄漏的桩，保证用例测的是真函数
    yield paths
    paths.workspace_root = prev_root           # 还原原引用（可能是别的测试的桩，原样还回去）
    paths._reset_workspace_gate_for_tests()


def test_gate_open_100_calls_at_most_one_makedirs_batch(fresh_gate, monkeypatch):
    """行为锁：开闸后热路径 100 次 → makedirs 调用 ≤ 1 批（直测节流单元，不依赖 workspace_root 身份）。"""
    assert fresh_gate.allow_workspace_creation("test-open") is True   # 开闸：force 创建
    calls = []
    real = os.makedirs

    def _count(*a, **k):
        calls.append(a)
        return real(*a, **k)

    monkeypatch.setattr(os, "makedirs", _count)
    for _ in range(100):
        fresh_gate._create_workspace_dirs()
    assert len(calls) <= 1, "节流窗口内热路径必须零 makedirs（实测 0，留 1 的余量）"


def test_first_hot_path_call_after_open_creates_dirs(fresh_gate):
    """开闸（force）已把目录建成；随后的热路径调用不再建，但根路径口径不变。"""
    if _REAL_WS_ROOT is None:
        pytest.skip(_SKIP_REAL_ROOT)
    fresh_gate.allow_workspace_creation("test-open")
    root = fresh_gate.workspace_root()
    assert root == os.path.join(str(fresh_gate._app_dir()), paths.WORKSPACE_NAME)
    for s in fresh_gate._WORKSPACE_SUBS:
        assert os.path.isdir(os.path.join(root, s)), "开闸必须已建成根 + 5 个可写子目录"


def test_hour_fallback_recovers_deleted_dirs(fresh_gate, monkeypatch):
    """小时兜底：用户手工删掉子目录后，时间窗过期的热路径调用必须幂等重建。"""
    fresh_gate.allow_workspace_creation("test-open")
    root = os.path.join(str(fresh_gate._app_dir()), paths.WORKSPACE_NAME)
    os.rmdir(os.path.join(root, "产出"))
    monkeypatch.setattr(paths, "_WS_DIRS_INTERVAL_S", 0.0)   # 时间窗置零 = 已过期
    fresh_gate._create_workspace_dirs()
    assert os.path.isdir(os.path.join(root, "产出")), "窗口过期后必须重建被删子目录"


def test_gate_closed_creates_nothing(fresh_gate, monkeypatch):
    """闸门未开：workspace_root() 只回路径，一个目录都不建（v1.0.619 语义不变）。"""
    if _REAL_WS_ROOT is None:
        pytest.skip(_SKIP_REAL_ROOT)
    calls = []
    real = os.makedirs

    def _count(*a, **k):
        calls.append(a)
        return real(*a, **k)

    monkeypatch.setattr(os, "makedirs", _count)
    root = fresh_gate.workspace_root()
    assert calls == [], "闸门关闭不得触发任何 makedirs"
    assert not os.path.isdir(root)


def test_reset_clears_throttle_timestamp(fresh_gate):
    fresh_gate.allow_workspace_creation("test-open")
    assert fresh_gate._WS_DIRS_CREATED_AT is not None
    fresh_gate._reset_workspace_gate_for_tests()
    assert fresh_gate._WS_DIRS_CREATED_AT is None, "节流时间戳必须随闸态整套复位"
    assert fresh_gate.allow_workspace_creation("test-again") is True, "复位后首次开闸仍是首次"
