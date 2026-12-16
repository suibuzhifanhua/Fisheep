# -*- coding: utf-8 -*-
"""tests/unit/test_update_check_cmp_parity.py — v1.0.800（P1-14）版本比较改引用等价性。

update_check._cmp_version / _running_version 已改走 core.versioning 单一事实源。
本文件锁「改引用不改变行为」：
  · 共享域（严格 X.Y.Z / v 前缀 / 前后空白 / 不可解析）：新旧口径结果逐一相同；
  · 有意分叉（留痕）：旧口径的前缀宽松正则对 '1.0.787-rc1' / '1.0.7.9' 这类输入
    会**静默丢弃分量**（即「猜」）——正是要根除的 799 事故同类根因；新口径
    fail-closed 判不可比（None）。这里把两边旧行为与分叉点都断言下来，
    防止将来有人把宽松口径「修」回来。
_running_version 的两态语义等价由既有 tests/unit/test_update_check.py 的
test_running_version_prefers_module_over_file / _falls_back_to_file 覆盖
（打桩点 version.get / builtins.__import__ / version_store 三条路径逐一走通）。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _old_ver_tuple(v):
    """改动前 update_check._ver_tuple 的逐字拷贝（等价性参照基准）。"""
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _old_cmp(a, b):
    ta, tb = _old_ver_tuple(a), _old_ver_tuple(b)
    if not ta or not tb:
        return None
    return (ta > tb) - (ta < tb)


# (a, b, 期望) —— 新旧口径都必须给出相同结果的共享域
PAIRS = [
    ("v1.0.788", "1.0.787", 1),
    ("v1.0.787", "1.0.787", 0),
    ("1.0.787", "v1.0.788", -1),
    (" 1.0.788 ", "1.0.787", 1),    # 前后空白：两侧口径都容忍
    ("1.2.3", "1.10.0", -1),         # 数值序而非字典序
    ("1.10.0", "1.2.3", 1),
    ("1.0.787", "?", None),
    ("?", "1.0.787", None),
    (None, "1.0.787", None),
    ("1.0", "1.0.787", None),
    ("", "1.0.787", None),
]


def test_cmp_parity_on_shared_domain():
    from services.update_check import _cmp_version
    for a, b, expected in PAIRS:
        assert _old_cmp(a, b) == expected, \
            "参照基准自身不对（先修基准）：(%r, %r)" % (a, b)
        assert _cmp_version(a, b) == expected, \
            "改引用后行为变了：(%r, %r) -> %r" % (a, b, _cmp_version(a, b))


def test_intentional_divergence_loose_prefix_inputs():
    """旧宽松前缀 vs 新 fail-closed：分叉点留痕（不许静默改回任一边的行为）。"""
    from services.update_check import _cmp_version
    # 旧口径：前缀匹配把 '1.0.787-rc1' 解析成 (1,0,787)（丢掉 -rc1）
    assert _old_cmp("v1.0.787-rc1", "1.0.787") == 0
    assert _cmp_version("v1.0.787-rc1", "1.0.787") is None, \
        "非 semver 输入必须判不可比（fail-closed），不得静默丢弃分量"
    # 旧口径：'1.0.7.9' 解析成 (1,0,7)——分量被丢，比较的是错数
    assert _old_cmp("1.0.7.9", "1.0.787") == -1
    assert _cmp_version("1.0.7.9", "1.0.787") is None


def test_ver_tuple_still_lenient_by_decision():
    """_ver_tuple 的宽松前缀行为被既有测试锁定（test_update_check.py:32-39）——
    它保留是刻意的（GitHub tag 形态 'v1.0.787' 与存量口径）；本用例只补一条
    「保留 ≠ 被 _cmp_version 复用」的边界确认。"""
    from services.update_check import _ver_tuple
    assert _ver_tuple("v1.0.787-rc1") == (1, 0, 787)   # 宽松前缀行为仍在
    assert _ver_tuple("1.2") is None
