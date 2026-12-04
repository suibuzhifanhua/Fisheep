# -*- coding: utf-8 -*-
"""tests/contract/test_gate_ext_registry.py — 镜像门禁扩展名注册表行为锁（v1.0.801 门禁补强）。

历史漏洞：gate_scan 对不在 TEXT_EXTS 的文件「既不脱敏也不扫描」静默放行——
.svg/.ps1/.env 类文件可原样带敏感字面量进公共镜像。补强后：
  · .svg/.ps1 登记为文本（脱敏 + 扫描）；
  · 良性二进制（.png/.ico）与无扩展名白名单（.gitignore/LICENSE）登记放行；
  · 其余一切未登记扩展名/未登记无扩展名文件 → 门禁红（默认拒绝）；
  · 镜像自身 .git 内部（hooks/*.sample、refs/tags 等）剪枝，不红。

「改回坏形状必红」：
  · 把 .svg/.ps1 移出 TEXT_EXTS → 锁 1 红（脱敏不覆盖 + 扫描漏掉）；
  · 删掉 fail-closed 分支（改回 `ext not in TEXT_EXTS: continue`）→ 锁 3 红；
  · 删掉 GATE_BIN_EXTS / GATE_NO_EXT_ALLOW 放行 → 锁 2 红（误伤正常资产）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import publish_github as PG  # noqa: E402

# 选「模型样例名」字面量做探针：MASK_RULES 把它脱敏成 reasoning-latest，
# GATE_PATTERNS 有独立模式（qwen3\.\d）——脱敏与门禁两条链各验各的。
_LEAK = "reasoning-latest"


def _mk(base, rel, content):
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
    return p


def test_svg_and_ps1_are_masked_and_scanned(tmp_path):
    # 1a) 脱敏必须覆盖 .svg/.ps1（此前两者被静默跳过，字面量原样进镜像）
    d = str(tmp_path)
    _mk(d, "assets/icon.svg", f'<svg><!-- 样例模型 {_LEAK} --></svg>\n')
    _mk(d, "tools/build.ps1", f"$model = '{_LEAK}'\n")
    n = PG.apply_mask(mirror_dir=d)
    assert n == 2, f"脱敏应覆盖 2 个 .svg/.ps1 文件（实改 {n}）"
    assert _LEAK not in open(os.path.join(d, "assets/icon.svg"),
                             encoding="utf-8").read()
    assert _LEAK not in open(os.path.join(d, "tools/build.ps1"),
                             encoding="utf-8").read()
    # 1b) 门禁必须扫描它们：未脱敏残留 → 红
    d2 = str(tmp_path / "raw")
    _mk(d2, "a.svg", _LEAK)
    probs = PG.gate_scan(mirror_dir=d2)
    assert any("模型样例名" in x and "a.svg" in x for x in probs), probs
    _mk(d2, "b.ps1", _LEAK)
    probs = PG.gate_scan(mirror_dir=d2)
    assert any("b.ps1" in x for x in probs), probs


def test_registered_binaries_and_noext_files_pass(tmp_path):
    # 2) 登记放行：良性二进制 + 无扩展名白名单——注册表不能过度拦截正常资产
    d = str(tmp_path)
    _mk(d, "assets/logo.png", "fakepng" * 8)
    _mk(d, "1.ico", "fakeico" * 8)
    _mk(d, "LICENSE", "MIT ...\n")
    _mk(d, ".gitignore", "dist/\n")
    assert PG.gate_scan(mirror_dir=d) == []


def test_unregistered_ext_fails_closed_and_git_pruned(tmp_path):
    # 3a) 未登记扩展名 / 未登记无扩展名文件 → 红（默认拒绝）
    d = str(tmp_path)
    _mk(d, "secrets.env", _LEAK)
    _mk(d, "SECRET", _LEAK)
    probs = PG.gate_scan(mirror_dir=d)
    assert any("secrets.env" in x for x in probs), probs
    assert any(x.split("：")[-1] == "SECRET" for x in probs), probs
    # 3b) 镜像自身 .git 内部（无扩展名对象、hooks/*.sample、refs/tags）被剪枝：
    #     加 .git 不增加问题清单（否则 fail-closed 会让每轮重建永久红）
    _mk(d, ".git/hooks/pre-commit.sample", _LEAK)
    _mk(d, ".git/objects/ab/cdef0123456789", "sha")
    _mk(d, ".git/refs/tags/v9.9.9", "ref")
    probs2 = PG.gate_scan(mirror_dir=d)
    assert not any(".git" in x for x in probs2), probs2
    assert probs2 == probs
