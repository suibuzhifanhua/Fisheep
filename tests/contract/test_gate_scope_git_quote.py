# -*- coding: utf-8 -*-
"""tests/contract/test_gate_scope_git_quote.py — v1.0.800（P2-9）git C 风格引用路径
解码的行为锁。

背景：git 的 core.quotepath（默认开启）对非 ASCII 路径输出形如
`"docs/\\346\\226\\207\\346\\240\\243.md"` 的 C 字符串（外层双引号 + 每个非 ASCII
字节编成三位八进制 + 控制字符用 C 转义）。v1.0.799 及以前的 gate_scope：

  * diff --name-only 行**整行原样**入集合（连引号都不剥）——行尾是 `207.md"`，
    `.endswith(".md")` 恒假 → 改一个中文名的 .md 也让 fast 层判定落回全量；
  * status --porcelain 只 `strip('"')`——八进制转义留在文件名里（白名单匹配碰巧
    能过，但文件名是坏的，css/ 前缀类判定同样会错）。

锁三件事：
  ① `_unquote_git_path` 单元：中文八进制解码 / 非引用直通 / C 转义 / 异常形态
     原样返回（fail-open 到 full 方向安全）；
  ② 行为：伪造 git diff --name-only / status --porcelain 输出（monkeypatch
     subprocess.run），含引用形态中文 .md → classify 判 fast；引用 .py → full；
  ③ 真实 git 仓集成：中文文件名的已跟踪修改 + 未跟踪新增，_git_files 必须解出
     真路径，classify 全链判 fast。
"""
import os
import subprocess

from buildlib import gate_scope

# git 实际会输出的引用形态（core.quotepath=true 默认）：
#   文 = E6 96 87 → \346\226\207，档 = E6 A1 A3 → \346\241\243（每字节三位八进制）
_QUOTED_DOC_MD = '"docs/\\346\\226\\207\\346\\241\\243.md"'
_QUOTED_PY = '"core/\\346\\226\\207\\346\\241\\243.py"'


def _fake_run(stdout_map):
    """构造假的 subprocess.run：按 git 子命令返回预设 stdout。"""
    def fake_run(cmd, *a, **kw):
        sub = cmd[1] if len(cmd) > 1 else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout_map.get(sub, ""),
                                           stderr="")
    return fake_run


# ---------- ① 解码器单元 ----------

class TestUnquoteGitPath:
    def test_chinese_octal_path_decodes_to_utf8(self):
        assert gate_scope._unquote_git_path(_QUOTED_DOC_MD) == "docs/文档.md"

    def test_unquoted_path_passes_through(self):
        assert gate_scope._unquote_git_path("buildlib/gates.py") == "buildlib/gates.py"

    def test_c_escape_newline_decodes(self):
        # 路径里真含换行/反斜杠/引号时 git 用 C 转义（\n / \\ / \"）
        assert gate_scope._unquote_git_path('"a/\\nb.md"') == "a/\nb.md"

    def test_unquoteable_garbage_returns_input(self):
        # 外层带引号但内容不是合法 latin-1/UTF-8 → 原样返回（fail-open：
        # classify 对解不出的形态按原字符串判，未知扩展名自然落 full）
        assert gate_scope._unquote_git_path('"\\xZZbad"') == '"\\xZZbad"'

    def test_old_shape_diff_line_could_not_match_whitelist(self):
        # 锁死旧形态的缺陷本身：不解码的整行（含外层引号 + 八进制）
        # 永远匹配不上 .md 白名单——这正是 P2-9 要修的行为。
        assert not _QUOTED_DOC_MD.lower().endswith(".md")
        assert gate_scope._unquote_git_path(_QUOTED_DOC_MD).endswith(".md")


# ---------- ② 伪造 git 输出的行为锁（旧实现必红、新实现绿） ----------

class TestGitOutputBehavior:
    def test_quoted_chinese_md_diff_goes_fast(self, monkeypatch):
        # 已跟踪的中文 .md 被改 → 出现在 diff --name-only（引用形态）
        monkeypatch.setattr(gate_scope.subprocess, "run", _fake_run(
            {"diff": _QUOTED_DOC_MD + "\n"}))
        scope, files, _why = gate_scope.classify("/nonexistent-base")
        assert scope == "fast", (scope, files, _why)
        assert files == ["docs/文档.md"]

    def test_quoted_chinese_py_goes_full(self, monkeypatch):
        monkeypatch.setattr(gate_scope.subprocess, "run", _fake_run(
            {"diff": _QUOTED_PY + "\n"}))
        scope, _files, _why = gate_scope.classify("/nonexistent-base")
        assert scope == "full"

    def test_porcelain_untracked_chinese_md_goes_fast(self, monkeypatch):
        # 未跟踪中文 .md → 走 status --porcelain 的 ?? 行（同样带引用）
        monkeypatch.setattr(gate_scope.subprocess, "run", _fake_run(
            {"status": '?? ' + _QUOTED_DOC_MD + "\n"}))
        scope, files, _why = gate_scope.classify("/nonexistent-base")
        assert scope == "fast", (scope, files, _why)
        assert files == ["docs/文档.md"]

    def test_porcelain_rename_quoted_takes_new_name(self, monkeypatch):
        # rename 的引用形态：R  旧 -> 新，取新名并解码
        monkeypatch.setattr(gate_scope.subprocess, "run", _fake_run(
            {"status": 'R  ' + _QUOTED_DOC_MD + ' -> "docs/\\346\\226\\207'
                        '\\346\\241\\243\\344\\272\\214.md"\n'}))
        scope, files, _why = gate_scope.classify("/nonexistent-base")
        assert scope == "fast", (scope, files, _why)
        assert files == ["docs/文档二.md"]


# ---------- ③ 真实 git 仓集成 ----------

class TestRealGitRepo:
    def test_chinese_paths_survive_real_git(self, tmp_path):
        r = str(tmp_path / "repo")
        os.makedirs(r)

        def git(*a):
            subprocess.run(["git", *a], cwd=r, check=True,
                           capture_output=True, text=True)

        git("init", "-q")
        git("config", "user.email", "t@t.t")
        git("config", "user.name", "t")
        git("config", "core.quotepath", "true")   # 显式锁定引用行为（不依赖机器默认）
        with open(os.path.join(r, "文档.md"), "w", encoding="utf-8") as f:
            f.write("x\n")
        git("add", "文档.md")
        git("commit", "-qm", "init")

        # ① 已跟踪中文 .md 被改 → diff --name-only HEAD（引用形态）
        with open(os.path.join(r, "文档.md"), "w", encoding="utf-8") as f:
            f.write("x2\n")
        files, err = gate_scope._git_files(r)
        assert err is None
        assert "文档.md" in files, files
        # 未解码的坏形态（八进制/引号残留）不得出现
        assert not any("\\346" in x or '"' in x for x in files), files

        # ② 未跟踪中文 .md → status --porcelain（引用形态）
        with open(os.path.join(r, "新说明.md"), "w", encoding="utf-8") as f:
            f.write("y\n")
        files, err = gate_scope._git_files(r)
        assert err is None
        assert "新说明.md" in files, files

        # ③ 全链：只有中文 .md 改动 → fast（P2-9 验收：md 文件判 fast 层）
        scope, _changed, why = gate_scope.classify(r)
        assert scope == "fast", (scope, _changed, why)


# ---------- ④ v1.0.803：export_tree 的同款病灶（gate_scope 修了、publish 漏修）----------
# 旧实现拿 ls-files 的 C 引用串直接拼路径 → isfile 恒假 → 15 个中文文件名的内部
# 文档被静默吞掉、从未进公开镜像。修复：复用 _unquote_git_path 解码 + PUBLISH_EXCLUDE
# 显式排除表（「不公开」从静默副作用变成有意识的决定）。

import io  # noqa: E402
import sys  # noqa: E402

_TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                      "tools")
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
import publish_github  # noqa: E402


class TestExportTreeQuote:
    def _mk_base(self, tmp_path):
        base = tmp_path / "base"
        (base / "docs").mkdir(parents=True)
        (base / "docs" / "公开文档.md").write_text("pub\n", encoding="utf-8")
        (base / "docs" / "版本历史.md").write_text("internal\n", encoding="utf-8")
        (base / "buildlib" ).mkdir()
        (base / "buildlib" / "x.py").write_text("x=1\n", encoding="utf-8")
        return base

    def test_quoted_chinese_path_is_exported(self, tmp_path, monkeypatch, capsys):
        """C 引用形态的中文文件名必须解码后正常导出（旧实现静默吞掉——必红形态）。"""
        base = self._mk_base(tmp_path)
        quoted = '"docs/\\345\\205\\254\\345\\274\\200\\346\\226\\207\\346\\241\\243.md"'  # 公开文档.md
        monkeypatch.setattr(publish_github, "_git", lambda *a, **kw: quoted + "\n")
        mirror = tmp_path / "mirror"
        n = publish_github.export_tree(base=str(base), mirror_dir=str(mirror))
        assert n == 1, n
        assert (mirror / "docs" / "公开文档.md").read_text(encoding="utf-8") == "pub\n"
        assert not any("\\345" in p for p in map(str, mirror.rglob("*")) if p)

    def test_excluded_internal_doc_never_enters_mirror(self, tmp_path, monkeypatch, capsys):
        """PUBLISH_EXCLUDE 条目（中文文件名的内部文档）解码后必须被跳过且构建日志可见。"""
        base = self._mk_base(tmp_path)
        quoted_pub = '"docs/\\345\\205\\254\\345\\274\\200\\346\\226\\207\\346\\241\\243.md"'
        quoted_int = '"docs/\\347\\211\\210\\346\\234\\254\\345\\216\\206\\345\\217\\262.md"'  # 版本历史.md
        monkeypatch.setattr(publish_github, "_git",
                            lambda *a, **kw: quoted_pub + "\n" + quoted_int + "\n")
        mirror = tmp_path / "mirror"
        n = publish_github.export_tree(base=str(base), mirror_dir=str(mirror))
        assert n == 1, n
        assert not (mirror / "docs" / "版本历史.md").exists()
        out = capsys.readouterr().out
        assert "PUBLISH_EXCLUDE" in out and "docs/版本历史.md" in out

    def test_real_repo_nonascii_tracked_all_registered(self):
        """真实主仓集成：全部非 ASCII tracked 文件必须都在 PUBLISH_EXCLUDE 里——
        未来新增中文文件名的文件会在这里红，逼一个显式的「公开/排除」决定，
        不再出现静默丢文件或静默公开。"""
        r = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files"],
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        nonascii = [ln.strip() for ln in r.stdout.splitlines()
                    if ln.strip() and any(ord(c) > 127 for c in ln)]
        unregistered = [p for p in nonascii if p not in publish_github.PUBLISH_EXCLUDE]
        assert not unregistered, (
            "非 ASCII tracked 文件未登记进 PUBLISH_EXCLUDE（会直接进公开镜像，"
            "不想公开请显式登记）：" + str(unregistered))
        # 反向：排除表里不存在的文件（如已 git rm 的）要清掉，表与现实一致
        tracked = set(ln.strip() for ln in r.stdout.splitlines())
        stale = [p for p in publish_github.PUBLISH_EXCLUDE if p not in tracked]
        assert not stale, f"PUBLISH_EXCLUDE 含已不在 tracked 的条目，请清理：{stale}"
