# -*- coding: utf-8 -*-
"""tests.contract.test_contract_ci_workflow — v1.0.789

行为锁：`.github/workflows/ci.yml` 必须**真实覆盖** buildlib.gates 的门禁函数，
且引用的每个函数名都存在。

为什么需要这把锁：
  CI 的价值全在「跑的东西和本地门禁是同一套」。一旦有人把 `check_giant_functions`
  从 YAML 里删掉（或改名后忘了同步），CI 会**继续绿**，但棘轮已经不在守了——
  这比没有 CI 更危险：它给人一种"有自动化保障"的错觉。这与项目历史上
  「回归测试只 grep 源码文案、不验行为」那个活了十几个版本的洞是同一种形态。

锁三层：
  ① 存在性——ci.yml 存在且是合法 YAML（不依赖 PyYAML，做最小结构校验）；
  ② 覆盖率——门禁清单里的每个函数名都出现在 ci.yml 中；
  ③ 有效性——这些名字在 buildlib.gates 里**真的可调用**（防止 YAML 写了个
     早已删掉的函数，CI 里 `python -c "gates.xxx()"` 会 AttributeError 但只在
     运行到那一步才暴露）。
"""
import io
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CI_PATH = os.path.join(ROOT, ".github", "workflows", "ci.yml")

# 必须在 CI 里跑的门禁（与 buildlib.gates 的 check_* 一一对应）。
# 不含 check_frontend_structure：它签名是 (force)、内部再 subprocess 调
# tools/check_frontend.py，CI 直接调 CLI 壳（见 ci.yml 的 lint job）。
REQUIRED_GATES = (
    "check_undefined_names",
    "check_dev_only_imports",
    "check_giant_functions",
    "check_silent_pass",
    "check_silent_except",
    "check_dependency_consistency",
    "check_dev_deps",
    "check_shell_channel_policy",
    "check_js_bridge_ratchet",
    "check_readme_version_entry",
)


def _ci_text():
    assert os.path.isfile(CI_PATH), "CI 工作流缺失：%s" % CI_PATH
    return io.open(CI_PATH, encoding="utf-8").read()


def test_ci_file_exists_and_has_three_jobs():
    """三道 job（lint / gates / test）缺一不可——少一道就是少一层保障。"""
    text = _ci_text()
    for job in ("lint:", "gates:", "test:"):
        assert re.search(r"^  %s" % re.escape(job), text, re.M), (
            "ci.yml 缺少 job %r——三道分别守静态检查 / 门禁 / 测试，缺一即漏" % job)


def test_ci_covers_every_required_gate():
    """每个门禁函数名都必须出现在 ci.yml 里。"""
    text = _ci_text()
    missing = [fn for fn in REQUIRED_GATES if fn not in text]
    assert not missing, (
        "ci.yml 未覆盖门禁 %s——删掉一个门禁后 CI 仍会绿，"
        "等于「有自动化的错觉」，比没有 CI 更危险" % missing)


def test_every_gate_name_in_ci_is_callable():
    """ci.yml 引用的门禁名必须在 buildlib.gates 里真的存在且可调用。

    防「函数改名/删除后 YAML 没同步」——那种情况 CI 只在跑到该步才炸，
    而本地 pytest 完全感知不到。

    只取两处真实引用形态，避免把 `tools/check_frontend.py` 这类**路径**当成门禁名：
      · gates 数组里的 `Fn = "check_xxx"`（gates job 的动态分发）
      · 直接调用的 `gates.check_xxx(`（lint job 的 F821）
    """
    import sys
    sys.path.insert(0, ROOT)
    from buildlib import gates
    text = _ci_text()
    names = set(re.findall(r'Fn\s*=\s*"(check_[a-z_]+)"', text))
    names |= set(re.findall(r"gates\.(check_[a-z_]+)\s*\(", text))
    assert names, "ci.yml 里没解析到任何门禁引用（YAML 结构被改坏？）"
    bad = [n for n in names if not callable(getattr(gates, n, None))]
    assert not bad, "ci.yml 引用了 buildlib.gates 里不存在的门禁：%s" % bad


def test_ci_sets_utf8_env():
    """Windows runner 默认 cp936，中文断言/输出会假红（AGENTS.md 第九节硬约定）。"""
    text = _ci_text()
    assert "PYTHONUTF8" in text, (
        "ci.yml 未设 PYTHONUTF8——Windows runner 上中文断言会假红")


def test_ci_uses_the_documented_pytest_command():
    """测试命令必须与 AGENTS.md 第九节一致（-n 8 --dist loadfile）。

    并行不是性能偏好：串行全量在 CI 上会逼近超时，而 `--dist loadfile`
    保证同文件同 worker（fixture 不串扰）——改掉这个组合会引入 flaky。
    """
    text = _ci_text()
    assert "-n 8" in text and "--dist loadfile" in text, (
        "ci.yml 的 pytest 命令不是 AGENTS.md 第九节的 -n 8 --dist loadfile")


def test_xdist_is_pinned_in_dev_requirements():
    """CI 跑 -n 8 依赖 pytest-xdist；它必须钉在 requirements-dev.txt。

    v1.0.789 修的真实问题：xdist 一直只在本地 venv 里「碰巧装着」，
    requirements-dev.txt 没有它——全新环境（含 CI）按文件装完，`-n 8` 直接
    "unrecognized arguments" 硬失败。
    """
    req = io.open(os.path.join(ROOT, "requirements-dev.txt"), encoding="utf-8").read()
    assert re.search(r"^pytest-xdist==", req, re.M), (
        "pytest-xdist 未在 requirements-dev.txt 钉版——CI/新环境的 -n 8 会硬失败")
