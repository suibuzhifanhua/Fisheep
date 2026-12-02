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
