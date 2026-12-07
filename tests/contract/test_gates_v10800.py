# -*- coding: utf-8 -*-
"""tests/contract/test_gates_v10800.py — v1.0.800 构建链门禁行为锁。

以下 v1.0.800 构建链门禁改动各配行为锁（旧形状红、新形状绿）：
  · P2-11a：buildlib 已在 _LINT_TARGETS 扫描范围（报告称「漏 buildlib」对当前
    代码不成立——测试锁住这一事实防再退）+ check_dev_only_imports files 注入：
    引用 tools/ 的假生产文件必红、干净文件绿；
  · P2-11b：F401 棘轮（基线 227，只降不升）：抬高基线红 / 超基线红 /
    平基线绿 / 低于基线绿 + 下调提示 / 既有软口径兼容（单条 F401 ≤ 基线不拦截）；
  · P1-8②：JS 桥接行棘轮（基线 17，只降不升）：抬高基线红；fixture js 目录
    加一条假桥接行红、还原绿（不动真实 js/）；
  · P2-24：README 版本条目检查前移到打包前：本次构建版本缺条目红 /
    已登记版本缺条目红 / 齐了绿 / 无 versions.json 跳过绿 / 坏 JSON fail-closed /
    无 README fail-closed；record_version 失败 fail-closed 接线锁。
P2-2 的 shell 通道行为锁在 test_shell_channel_policy.py（TestGateV10800BehaviorLock）。
"""
import io
import os

import buildlib.gates as G

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _CP:
    """subprocess.CompletedProcess 替身（monkeypatch G.subprocess.run 用）。"""

    def __init__(self, payload):
        self.returncode = 1 if payload else 0
        self.stdout = payload
        self.stderr = b""


# ---------- P2-11a：buildlib 扫描范围 + files 注入 ----------

class TestDevOnlyImportsScope:
    def test_buildlib_in_lint_targets(self):
        assert "buildlib" in G._LINT_TARGETS, \
            "buildlib 被移出门禁扫描范围——「门禁自身」不在闸门里了"

    def test_injected_production_file_importing_tools_is_red(self, tmp_path):
        fp = tmp_path / "prod.py"
        fp.write_text("from tools.check_frontend import check_js_file\n", encoding="utf-8")
        assert G.check_dev_only_imports(files=[str(fp)]) != 0

    def test_injected_clean_file_is_green(self, tmp_path):
        fp = tmp_path / "prod.py"
        fp.write_text("from core import paths\n", encoding="utf-8")
        assert G.check_dev_only_imports(files=[str(fp)]) == 0

    def test_real_tree_zero_violations(self):
        # 基线确认：真实树全量扫描（含 buildlib/tools）0 违规
        assert G.check_dev_only_imports() == 0


# ---------- P2-11b：F401 未用-import 棘轮 ----------

class TestF401Ratchet:
    @staticmethod
    def _f401_lines(n):
        return b"".join(
            ("mod/xx%d.py:1:1: 'os' imported but unused\n" % i).encode("ascii")
            for i in range(n))

    def test_baseline_raise_is_red(self, monkeypatch):
        # 棘轮上界：基线被抬到高于 CEILING → fail-closed
        monkeypatch.setattr(G, "F401_BASELINE", G.F401_BASELINE + 1)
        monkeypatch.setattr(G.subprocess, "run",
                            lambda *a, **k: _CP(self._f401_lines(1)))
        assert G.check_undefined_names() != 0

    def test_growth_is_red(self, monkeypatch, capsys):
        monkeypatch.setattr(G, "F401_BASELINE", 3)
        monkeypatch.setattr(G.subprocess, "run",
                            lambda *a, **k: _CP(self._f401_lines(5)))
        assert G.check_undefined_names() == 2   # 5 条 - 基线 3 = 超出 2
        out = capsys.readouterr().out
        assert "F401" in out and "中止打包" in out, out

    def test_at_baseline_green(self, monkeypatch):
        monkeypatch.setattr(G, "F401_BASELINE", 3)
        monkeypatch.setattr(G.subprocess, "run",
                            lambda *a, **k: _CP(self._f401_lines(3)))
        assert G.check_undefined_names() == 0

    def test_shrink_greens_with_lower_hint(self, monkeypatch, capsys):
        monkeypatch.setattr(G, "F401_BASELINE", 3)
        monkeypatch.setattr(G.subprocess, "run",
                            lambda *a, **k: _CP(self._f401_lines(2)))
        assert G.check_undefined_names() == 0
        assert "建议把 F401_BASELINE 下调到 2" in capsys.readouterr().out

    def test_single_f401_line_still_soft(self, monkeypatch, capsys):
        # 既有软口径（test_build_guard.TestStaticNoise 同款）：单条 F401 ≤ 基线不拦截
        monkeypatch.setattr(G.subprocess, "run",
                            lambda *a, **k: _CP(
                                b"core/paths.py:4:1: 'os' imported but unused\n"))
        assert G.check_undefined_names() == 0
        assert "不拦截" in capsys.readouterr().out


# ---------- P1-8②：JS 桥接块头行棘轮 ----------

class TestJsBridgeRatchet:
    def test_real_tree_at_or_below_baseline(self):
        # 2026-12-01 实测 16 ≤ 基线 17（P1-8③ 10b 拆分 +1 已计入基线）
        assert G.check_js_bridge_ratchet() == 0

    def test_baseline_raise_is_red(self, monkeypatch):
        monkeypatch.setattr(G, "JS_BRIDGE_BASELINE", G.JS_BRIDGE_BASELINE + 1)
        assert G.check_js_bridge_ratchet() != 0

    def test_fake_bridge_line_goes_red(self, tmp_path, monkeypatch, capsys):
        js = tmp_path / "js"
        js.mkdir()
        (js / "99-fake.js").write_text(
            "Object.defineProperties(window, {\n  x: { configurable: true },\n});\n",
            encoding="utf-8")
        monkeypatch.setattr(G, "BASE", str(tmp_path))
        monkeypatch.setattr(G, "JS_BRIDGE_BASELINE", 0)   # 基线 0：加一条桥接即红
        assert G.check_js_bridge_ratchet() == 1
        out = capsys.readouterr().out
        assert "99-fake.js" in out and "中止打包" in out, out

    def test_restore_is_green(self, tmp_path, monkeypatch):
        js = tmp_path / "js"
        js.mkdir()
        (js / "01-core.js").write_text(
            "Object.defineProperties(window, {\n  x: { configurable: true },\n});\n",
            encoding="utf-8")
        monkeypatch.setattr(G, "BASE", str(tmp_path))
        monkeypatch.setattr(G, "JS_BRIDGE_BASELINE", 1)
        assert G.check_js_bridge_ratchet() == 0


# ---------- P2-24：README 版本条目检查（打包前） ----------

class TestReadmeVersionEntry:
    @staticmethod
    def _mk_base(tmp_path, readme, versions):
        """造一棵假根：README.md + 产物库/版本/versions.json（versions=None 不建）。"""
        (tmp_path / "README.md").write_text(readme, encoding="utf-8")
        if versions is not None:
            import json
            vdir = tmp_path / "产物库" / "版本"
            vdir.mkdir(parents=True)
            (vdir / "versions.json").write_text(versions, encoding="utf-8")
        return str(tmp_path)

    def test_building_version_missing_entry_is_red(self, tmp_path, capsys):
        # 旧形状：要构建的 1.0.900 在 README 里没有发版说明（只有 798/797 条目）
        base = self._mk_base(
            tmp_path,
            "# Fisheep\n> **v1.0.899 = 旧条目**\n> **v1.0.898 = 旧条目**\n",
            '[{"version": "1.0.899"}, {"version": "1.0.898"}]')
        assert G.check_readme_version_entry("1.0.900", base=base) == 1
        out = capsys.readouterr().out
        assert "v1.0.900" in out and "中止打包" in out, out

    def test_shipped_version_missing_entry_is_red(self, tmp_path, capsys):
        # 旧形状：本次版本有说明，但已登记的 1.0.898 缺条目（棘轮缺口）
        base = self._mk_base(
            tmp_path,
            "# Fisheep\n> **v1.0.900 = 本次**\n> **v1.0.899 = 上一条目**\n",
            '[{"version": "1.0.899"}, {"version": "1.0.898"}]')
        assert G.check_readme_version_entry("1.0.900", base=base) == 1
        out = capsys.readouterr().out
        assert "v1.0.898" in out, out

    def test_all_entries_present_is_green(self, tmp_path, capsys):
        # 新形状：本次 + 已登记全部有条目
        base = self._mk_base(
            tmp_path,
            "# Fisheep\n> **v1.0.900 = 本次**\n> **v1.0.899 = 上一条目**\n"
            "> **v1.0.898 = 更早条目**\n",
            '[{"version": "1.0.899"}, {"version": "1.0.898"}]')
        assert G.check_readme_version_entry("1.0.900", base=base) == 0

    def test_no_versions_json_skips(self, tmp_path):
        # 本机还没打过包（versions.json 不存在）→ 跳过放行（与 pytest 口径一致）
        base = self._mk_base(tmp_path, "# Fisheep\n> **v1.0.900 = 本次**\n", None)
        assert G.check_readme_version_entry("1.0.900", base=base) == 0

    def test_unreadable_versions_json_fail_closed(self, tmp_path):
        # fail-closed：versions.json 解析失败 → 拦截（不能当不存在放行）
        base = self._mk_base(tmp_path, "# Fisheep\n> **v1.0.900**\n", "{ 坏 JSON")
        assert G.check_readme_version_entry("1.0.900", base=base) != 0

    def test_missing_readme_fail_closed(self, tmp_path):
        # fail-closed：README 不存在 → 拦截
        base = str(tmp_path)
        assert G.check_readme_version_entry("1.0.900", base=base) != 0

    def test_real_tree_shipped_entries_green(self):
        # 真实树：已登记（versions.json）的每个版本 README 都有条目。
        # 不传 version（不要求「本次」版本），只锁已登记版本无缺口这一棘轮。
        assert G.check_readme_version_entry() == 0


# ---------- 接线锁 ----------

class TestBridgeGateWiring:
    def test_gate_is_wired_into_build(self):
        body = io.open(os.path.join(ROOT, "build.py"), encoding="utf-8").read()
        assert '_run_gate("js 桥接行棘轮", check_js_bridge_ratchet' in body
        assert '"check_js_bridge_ratchet"' in body

    def test_readme_entry_gate_wired_pre_package(self):
        # P2-24b：README 版本条目门禁接线在 build.py，且**早于** bump（打包前）。
        body = io.open(os.path.join(ROOT, "build.py"), encoding="utf-8").read()
        assert "_run_gate(\"README 版本条目检查\", lambda: check_readme_version_entry(new)" in body
        assert '"check_readme_version_entry"' in body
        gate = body.index("_run_gate(\"README 版本条目检查\"")
        bump = body.index("old_v, v = _bump_version_with_journal(explicit)")   # main() 调用处
        assert gate < bump, "README 版本条目门禁必须早于版本号 bump（打包前拦截）"


class TestRecordVersionFailClosed:
    def test_record_version_failure_aborts_build(self):
        # P2-24a：record_version 失败不再「警告但继续」——必须置 _build_ok=False
        # 且 return 1（fail-closed），让 finally 回滚版本号、本次构建标红。
        body = io.open(os.path.join(ROOT, "build.py"), encoding="utf-8").read()
        i = body.index("version_store.record_version(note=build_note)")
        # 取 record_version 的 try/except 块（到下一个 publish 段之前）
        j = body.index("# v1.0.748：公共 GitHub 镜像自动更新")
        blk = body[i:j]
        assert "_build_ok = False" in blk, "record_version 失败未置 _build_ok=False → 不会回滚"
        assert "return 1" in blk, "record_version 失败未 return 1 → 构建不标红"
        assert "警告：版本登记失败（不影响本次构建产物）" not in body, \
            "旧的「警告但继续」文案仍在（P2-24a 要求 fail-closed）"
