# -*- coding: utf-8 -*-
"""v1.0.800（P1-14）行为锁：版本号解析 4 份口径收敛到 core/versioning.py。

锁住事故根因：v1.0.799「版本号无法与当前对比，请人工核对」正是「读 exe 旁
version.py 文件」与「读随 exe 打包的 version 模块」两份口径不一致所致。本文件锁：
  · parse 接受格式 = 旧 4 份实现接受口径的并集（严格 X.Y.Z / 可选 v 前缀 /
    前后空白），并集之外 fail-closed 抛 ValueError（不猜）；
  · cmp 的 -1/0/1 返回口径（与 update_check._cmp_version 一致）；
  · running() 在 sys.frozen=True/False 两态下返回一致且正确的版本串
    （799 事故的直接回归锁）；
  · build.py +1 写回链（parse→patch+1→"X.Y.Z" 形态，不真跑打包）；
  · 各旧入口薄封装回归：返回值与 core.versioning 一致（外部调用方零改动）。
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
_TOOLS = os.path.join(ROOT, "tools")
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)


def _expected_version():
    """磁盘上的真版本串 = version.py 的 __version__（唯一来源）。"""
    with open(os.path.join(ROOT, "version.py"), encoding="utf-8") as f:
        m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', f.read())
    assert m, "version.py 缺 __version__"
    return m.group(1)


# ================= parse：并集证明 + fail-closed =================

@pytest.mark.parametrize("s,expected", [
    ("1.0.799", (1, 0, 799)),        # 严格形态（buildlib / gates / build.py 口径）
    ("v1.0.799", (1, 0, 799)),       # v 前缀（update_check 口径：GitHub tag 形态）
    ("  1.0.799  ", (1, 0, 799)),    # 前后空白（各实现 strip 口径）
    ("\t v1.0.799\n", (1, 0, 799)),
    ("0.0.0", (0, 0, 0)),
    ("10.20.300", (10, 20, 300)),    # 多位分段（数值比较，非字典序）
])
def test_parse_accepts_union_of_legacy_formats(s, expected):
    from core import versioning as cv
    assert cv.parse(s) == expected


@pytest.mark.parametrize("s", [
    "", "   ", None,                       # 空 / 空白 / 非版本输入
    "dev", "v1.0", "1.0", "1,0,799",       # 段数不对 / 非点分
    "1.0.7.9", "1.0.799.x",                # 多段：旧宽松口径会静默丢分量（不猜）
    "1.0.799-rc1", "1.0.799 extra",        # 尾部带非版本内容：不吸收旧前缀匹配口径
    "V1.0.799",                             # 大写 V：各实现均未接受（update_check 只认小写 v）
    "1.0.a", "a.0.1", "1..3",
])
def test_parse_fail_closed_outside_union(s):
    from core import versioning as cv
    with pytest.raises(ValueError):
        cv.parse(s)


# ================= cmp：-1/0/1 口径 =================

def test_cmp_orders_and_accepts_union():
    from core import versioning as cv
    assert cv.cmp("1.0.799", "1.0.799") == 0
    assert cv.cmp("1.0.800", "1.0.799") == 1
    assert cv.cmp("1.0.799", "1.0.800") == -1
    assert cv.cmp("1.0.9", "1.0.10") == -1        # 数值比较：9 < 10（非字典序）
    assert cv.cmp("v1.0.800", "1.0.799") == 1     # v 前缀属并集口径
    assert cv.cmp(" 2.0.0 ", "1.99.99") == 1


def test_cmp_fail_closed_on_garbage():
    from core import versioning as cv
    with pytest.raises(ValueError):
        cv.cmp("dev", "1.0.799")
    with pytest.raises(ValueError):
        cv.cmp("1.0.799", None)


# ================= running()：两态锁（799 直接回归） =================

def test_running_same_in_frozen_and_dev(monkeypatch):
    """799 回归锁：运行中 exe 的真版本来自 version 模块（唯一可信来源）。

    monkeypatch sys.frozen=True/False 不得改变 running() 的返回值——两态必须
    收敛到同一可信来源。若旧「读 exe 旁文件」口径回流（frozen 下 exe 旁无
    version.py → "?"），两态结果会分裂，本条必红。"""
    from core import versioning as cv
    expected = _expected_version()
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert cv.running() == expected
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert cv.running() == expected


def test_running_falls_back_to_version_py_file(monkeypatch):
    """version 模块缺失（防御路径）→ 退回读 version.py 文件（非 frozen 态
    _app_root = 项目根），返回值仍 = 磁盘真版本。"""
    import builtins
    from core import versioning as cv
    real_import = builtins.__import__

    def _no_version(*a, **k):
        if a and a[0] == "version":
            raise ImportError("version 模块缺失（模拟）")
        return real_import(*a, **k)

    monkeypatch.setattr(builtins, "__import__", _no_version)
    # `version` 可能已被其他用例 import 进 sys.modules（from 语句先查 sys.modules），
    # 置 None 让导入机制抛 ImportError——与 __import__ 钩子双保险。
    monkeypatch.setitem(sys.modules, "version", None)
    assert cv.running() == _expected_version()


def test_running_empty_when_both_sources_broken(monkeypatch):
    """模块与文件两条都拿不到 → ""（799 终态兜底：回空串，由调用方处理）。"""
    import builtins
    from core import versioning as cv
    real_import = builtins.__import__

    def _no_version(*a, **k):
        if a and a[0] == "version":
            raise ImportError("无 version（模拟）")
        return real_import(*a, **k)

    monkeypatch.setattr(builtins, "__import__", _no_version)
    monkeypatch.setitem(sys.modules, "version", None)
    monkeypatch.setattr("services.version_store._current_version", lambda: "?")
    assert cv.running() == ""


# ================= build.py +1 写回（不真跑打包） =================

def test_build_plus_one_writeback_chain(tmp_path, monkeypatch):
    """模拟打包时的版本号 +1 写回链：parse → patch+1 → 写回，断言 "1.0.800" 形态。

    VPATH 指 tmp（不碰真实 version.py）；bump_version 内部即
    current_version→next_version(=core.parse+1)→set_version 写回。"""
    from core import versioning as cv
    from buildlib import versioning as bv
    vp = tmp_path / "version.py"
    vp.write_text('__version__ = "1.0.799"\n', encoding="utf-8")
    monkeypatch.setattr(bv, "VPATH", str(vp))

    a, b, c = cv.parse("1.0.799")
    assert "%d.%d.%d" % (a, b, c + 1) == "1.0.800"
    old, new = bv.bump_version()
    assert (old, new) == ("1.0.799", "1.0.800")
    assert re.fullmatch(r"\d+\.\d+\.\d+", new)
    assert '__version__ = "1.0.800"' in vp.read_text(encoding="utf-8")


# ================= 薄封装回归：旧入口与 core 一致 =================

def test_buildlib_versioning_current_matches_core():
    from core import versioning as cv
    from buildlib import versioning as bv
    cur = bv.current_version()
    assert cur == _expected_version(), "旧入口 current_version 口径漂移"
    assert cv.parse(cur)  # 旧入口的输出必须仍是新口径的合法输入


def test_gates_version_tuple_thin_wrapper():
    from core import versioning as cv
    from buildlib import gates as G
    assert G._version_tuple("1.0.799") == (1, 0, 799)
    assert G._version_tuple("v1.0.799") == (1, 0, 799)
    assert G._version_tuple(" 1.0.799 ") == (1, 0, 799)
    assert G._version_tuple("garbage") is None   # 旧口径：解析失败 → None（调用方自理）
    assert G._version_tuple(None) is None
    # 与 core.parse 完全同源（同输入同结果）
    for s in ("1.0.799", "v1.0.799"):
        assert G._version_tuple(s) == cv.parse(s)


def test_gates_review_stale_uses_converged_reading():
    """版本读取调用点冒烟：收敛后 review_version_stale 的当前版本读取仍活着。"""
    from buildlib import gates as G
    from buildlib import versioning as bv
    cur = bv.current_version()
    stale, cur0 = G.review_version_stale(cur)
    assert stale is False and cur0 == cur, "等于当前版本不得判过期"
    a, b, c = (int(x) for x in cur.split("."))
    stale2, _cur2 = G.review_version_stale("%d.%d.%d" % (a, b, max(0, c - 32)))
    assert stale2 is True, "落后 32 版（超宽限 10 版）必须判过期"


def test_version_store_current_matches_core():
    from services import version_store as vs
    assert vs._current_version() == _expected_version()


def test_publish_github_current_matches_core():
    import publish_github as pg
    assert pg._current_version() == _expected_version()


def test_build_version_tuple_thin_wrapper():
    import build as B
    from core import versioning as cv
    assert B._version_tuple("1.0.799") == (1, 0, 799)
    assert B._version_tuple("1.0.799") == cv.parse("1.0.799")
    with pytest.raises(ValueError):
        B._version_tuple("not-a-version")   # 收敛后 fail-closed（旧口径会猜 (,)）
