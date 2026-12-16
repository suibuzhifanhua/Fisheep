# -*- coding: utf-8 -*-
"""tests/unit/test_paths_normalize.py — v1.0.800（P2-12）路径归一口径行为测试。

core/paths.py 的两个收敛函数各自一份契约（**不**统一成一个——语义不同）：
  real_path()              真实解析（符号链接/目录联接/UNC 解到真实位置）——
                          只用于同一性/包含判定，结果不得当展示路径或写目标
  norm_path_for_compare()  大小写不敏感比较形态（normcase(abspath()) 复合式）——
                          只用于「是不是同一个路径」比较，不得作读写路径（大小写已改）
  os.path.normpath(...)    纯词法折叠——保持直调，不包函数（见 core/paths.py 口径注释）

本文件断言：
  1. 两函数对大小写变体 / 相对路径 / 绝对路径 / 混合分隔符的行为；
  2. 收敛调用点抽查（真调用）——收敛后行为与收敛前复合式等价：
     ① safe_open._norm（原 realpath(abspath(str())) 复合式 + 包含判定放行/拒绝）
     ② workspace_io._safe_ws_path（产物库包含判定 + 穿越拒绝）
     ③ portable._safe_extract 的 zip-slip 口径（真 zip 越界条目必须中止）
"""
import os
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from core import paths as P   # noqa: E402
from core import portable   # noqa: E402
from core import safe_open   # noqa: E402
import core.workspace_io as WIO   # noqa: E402


def test_real_path_case_variant_and_mixed_sep(tmp_path):
    """real_path：大小写变体 / 混合分隔符都解析到同一真实位置；相对路径与 realpath 同口径。"""
    real = P.real_path(str(tmp_path))
    assert os.path.isabs(real)
    if os.name == "nt":
        # 大小写变体：Windows 大小写不敏感文件系统，realpath 落到同一真实位置
        upper = str(tmp_path).upper()
        assert upper != str(tmp_path)
        assert P.real_path(upper) == real
        # 混合分隔符：正斜杠写法等价
        assert P.real_path(str(tmp_path).replace(os.sep, "/")) == real
    # 相对路径：解析口径与 os.path.realpath 自身行为一致（基于 cwd）
    rel = os.path.relpath(str(tmp_path))
    assert P.real_path(rel) == os.path.realpath(rel)
    # 空串回 cwd（realpath("") 语义）
    assert P.real_path("") == os.path.realpath("")


def test_real_path_resolves_symlink(tmp_path):
    """符号链接必须解到真实位置——这是 real_path 与 norm_path_for_compare 的唯一语义分界。"""
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    try:
        os.symlink(str(real_dir), str(link))
    except (OSError, AttributeError, NotImplementedError):
        return   # 平台不支持符号链接（极罕见）时不硬断——主战场是 Windows 开发机
    assert P.real_path(str(link)) == P.real_path(str(real_dir))


def test_norm_for_compare_case_relative_mixed(tmp_path):
    """norm_path_for_compare：大小写变体/混合分隔符归一到同一比较形态；相对路径绝对化。"""
    a = P.norm_path_for_compare(str(tmp_path))
    assert os.path.isabs(a)
    if os.name == "nt":
        upper = str(tmp_path).upper()
        assert P.norm_path_for_compare(upper) == a
        assert P.norm_path_for_compare(str(tmp_path).replace(os.sep, "/")) == a
        # Windows 上比较形态必须小写——证明它不是读写路径
        assert a == a.lower()
    # 相对路径：与 normcase(abspath()) 复合式同口径
    rel = os.path.join("some", "sub")
    assert P.norm_path_for_compare(rel) == os.path.normcase(os.path.abspath(rel))
    # 空串：回 cwd（与复合式 str(p or "") + abspath 同语义）
    assert P.norm_path_for_compare("") == os.path.normcase(os.path.abspath(""))


def test_converged_callsite_safe_open_norm_and_containment(tmp_path):
    """调用点抽查①：safe_open._norm 收敛后与原复合式逐例等价，且包含判定行为不变。"""
    probe = os.path.join(str(tmp_path), "probe.txt")
    # 收敛后的 _norm 与原散落的 realpath(abspath(str())) 复合式结果一致
    assert safe_open._norm(probe) == os.path.realpath(os.path.abspath(str(probe)))
    assert safe_open._norm("") == os.path.realpath(os.path.abspath(""))
    # 包含判定口径（防穿越语义不漂移）：根内命中 / 根外不命中
    # （不真调 open_path 的放行路径——它会 os.startfile 真打开文件，单测里不许碰）
    rp = safe_open._norm(probe)
    rr = safe_open._norm(str(tmp_path))
    assert rp == rr or rp.startswith(rr + os.sep), "根内目标必须命中包含口径"
    outside = os.path.join(str(tmp_path.parent), "outside.txt")
    out_rp = safe_open._norm(outside)
    assert out_rp != rr and not out_rp.startswith(rr + os.sep), "根外目标不得命中包含口径"
    # 拒绝路径真调（在 startfile 之前早退，无副作用）
    ok, err = safe_open.open_path(outside, roots=[str(tmp_path)], must_exist=False)
    assert ok is False and "不在允许的目录内" in str(err), (ok, err)


def test_converged_callsite_safe_ws_path(monkeypatch, tmp_path):
    """调用点抽查②：workspace_io._safe_ws_path 收敛后，产物库内放行、穿越拒绝。"""
    ws = str(tmp_path / "ws")
    monkeypatch.setattr(P, "workspace_root", lambda: ws)
    # 产物库内：相对段收敛到根内（与手工复合式口径一致）
    out = WIO._safe_ws_path("产出")
    expect = P.real_path(os.path.join(P.real_path(ws), "产出"))
    assert out == expect, (out, expect)
    # 穿越：.. 出根 → 一律 None（写不进去）
    assert WIO._safe_ws_path("..\\escape") is None
    assert WIO._safe_ws_path("../escape") is None
    assert WIO._safe_ws_path("") is None


def test_converged_callsite_portable_zip_slip(tmp_path):
    """调用点抽查③：portable._safe_extract 的 zip-slip 口径（real_path 收敛后行为不变）——
    真 zip 里带越界条目必须中止且不解压；正常条目正常解出。"""
    dest = tmp_path / "dest"
    dest.mkdir()
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(str(bad), "w") as zf:
        zf.writestr("../evil.txt", "x")
    # （用 pytest.raises 而不是 except: pass——后者会被裸 except-pass 棘轮计入）
    with pytest.raises(RuntimeError):
        portable._safe_extract(zipfile.ZipFile(str(bad), "r"), str(dest))
    assert not (dest.parent / "evil.txt").exists(), "越界文件不得解出"
    good = tmp_path / "good.zip"
    with zipfile.ZipFile(str(good), "w") as zf:
        zf.writestr("a.txt", "ok")
    portable._safe_extract(zipfile.ZipFile(str(good), "r"), str(dest))
    assert (dest / "a.txt").exists()
