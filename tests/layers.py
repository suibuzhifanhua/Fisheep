# -*- coding: utf-8 -*-
"""tests/layers.py — v1.0.756（评审 P1-2①）测试目录三层布局的**单一事实源**。

按能力域把 tests/ 下的测试文件分到 unit / contract / e2e 三层：

  unit      纯逻辑 / 解析 / 状态机 / 工具函数，不依赖真实外部环境或打包产物
  contract  行为锁：门禁 / 契约 / 棘轮 / 常量一致性 / 前端结构 / 资源一致性
            （「改回坏形状必须变红」的那批，含 FAST_FILES 的 8 个护栏文件）
  e2e       需要真实运行时 / 子进程 / 便携运行时 / 自修复 / HTTP / 打包产物的集成测试

分类规则写在这里而不是散在脚本里：迁移脚本、布局行为锁、打包门禁的
FAST_FILES 都从这里取口径，避免「目录挪了、清单没同步」（v1.0.751 的
10 error 事故形态）。文件不在任何规则里 → unit。

用法：
    from layers import layer_of, LAYERS
    layer_of("test_contract_security_gate.py")   # -> "contract"
"""
import re

LAYERS = ("unit", "contract", "e2e")

# contract：行为锁 / 契约 / 护栏。FAST_FILES 的 8 个文件全部归这一层。
_CONTRACT = (
    r"^test_contract_",
    r"^test_gate_scope\.py$",
    r"^test_build_guard\.py$",
    r"^test_buildlib_units\.py$",
    r"^test_buildlib_more\.py$",
    r"^test_frontend_structure\.py$",
    r"^test_frontend_render\.py$",
    # v1.0.800（P2-1）：原 test_v667_audit_fixes / test_v668_theme_expand /
    # test_v669_theme_full_coverage 三个 vNNN 名已按能力域改名，层归属不变（contract）。
    r"^test_approval_persistence_session_allow\.py$",
    r"^test_theme_engine_expand\.py$",
    r"^test_theme_full_coverage_nav\.py$",
    r"^test_ratchet",
    r"^test_scope",
    r"^test_doc_constants\.py$",
    r"^test_js_load_order\.py$",
    r"^test_esm_",
    r"^test_hiddenimport",
    r"^test_incremental_coverage\.py$",
    r"^test_coverage_gap\.py$",
    r"^test_pc_run_argv\.py$",
    r"^test_approval_dom\.py$",
    r"^test_run_trace\.py$",
    r"^test_profile_bundle",
    r"^test_release_metadata\.py$",
    r"^test_shell_channel_policy\.py$",
    r"^test_sunset_gate\.py$",
    r"^test_migration_guide\.py$",
    r"^test_run_replay\.py$",
    r"^test_layer_layout\.py$",
    r"^test_publish_github_path\.py$",
    r"^test_gates_v10800\.py$",
    r"^test_gate_scope_git_quote\.py$",
    # v1.0.801（门禁补强）：镜像扩展名注册表行为锁（.svg/.ps1 文本化 + 默认拒绝）
    r"^test_gate_ext_registry\.py$",
)

# e2e：真实环境 / 运行时 / 子进程 / 自修复 / 便携组件 / 打包产物
_E2E = (
    r"^test_portable_runtime",
    r"^test_self_repair",
    r"^test_smoke",
    r"^test_packaged",
    r"^test_frozen",
    r"^test_e2e",
    r"^test_integration",
    r"^test_api_auth\.py$",
    r"^test_instance_lock",
    r"^test_daemon",
    r"^test_tray",
    r"^test_close_guard",
    r"^test_component_reminder",
    r"^test_asr\.py$",
)

_CONTRACT_RE = re.compile("|".join(_CONTRACT))
_E2E_RE = re.compile("|".join(_E2E))

# v1.0.800（P2-1）：23 个历史版本号命名测试文件按能力域改名（git mv，内容不动）。
# 「旧名 -> (层, 新名)」映射的**单一事实源**：test_layer_layout.py 的
# 「历史文件保留」锁按本表核对——改名后的文件必须仍在对应层、仍含测试函数，
# 旧名文件不得复现（防回退到版本号命名）。语义与改名前一致：
# 历史断言不许借重命名/重组之名删空。unit 层是默认层，新名不再需要显式规则。
VNNN_RENAMES = {
    "test_v649_assistant_and_skills.py": ("unit", "test_unbound_assistant_skills.py"),
    "test_v650_backend.py": ("unit", "test_f2f6_backend_locks.py"),
    "test_v663_p0.py": ("unit", "test_p0_loopback_path_busy.py"),
    "test_v663_qa_locks.py": ("unit", "test_webpage_cap_batch_cleanup.py"),
    "test_v666_multi_connector.py": ("unit", "test_user_connector_api.py"),
    "test_v667_audit_fixes.py": ("contract", "test_approval_persistence_session_allow.py"),
    "test_v668_theme_expand.py": ("contract", "test_theme_engine_expand.py"),
    "test_v669_theme_full_coverage.py": ("contract", "test_theme_full_coverage_nav.py"),
    "test_v682_watchdog.py": ("unit", "test_service_watchdog.py"),
    "test_v684_jsbeacon.py": ("unit", "test_jsbeacon_and_selfheal.py"),
    "test_v685_beacon_forensics.py": ("unit", "test_beacon_persistence.py"),
    "test_v686_native_selfheal.py": ("unit", "test_selfheal_load_url_devtools.py"),
    "test_v687_cdp_capture.py": ("unit", "test_cdp_stack_capture.py"),
    "test_v688_settings_freeze.py": ("unit", "test_settings_nav_observer.py"),
    "test_v730_cdp_fixes.py": ("unit", "test_cdp_protocol_behaviors.py"),
    "test_v731_cdp_full.py": ("unit", "test_cdp_protocol_full.py"),
    "test_v732_cdp_highlight.py": ("unit", "test_takeover_highlight_border.py"),
    "test_v733_highlight_follow.py": ("unit", "test_highlight_window_follow.py"),
    "test_v734_highlight_state.py": ("unit", "test_highlight_state_options.py"),
    "test_v735_settings_layout.py": ("unit", "test_settings_page_layout.py"),
    "test_v736_leftovers.py": ("unit", "test_log_encoding_pii_scan.py"),
    "test_v737_visual_polish.py": ("unit", "test_visual_polish_contract.py"),
    "test_v738_runtime_layout.py": ("unit", "test_runtime_dir_layout.py"),
}


def layer_of(filename):
    """返回测试文件应归属的层名；未知一律 unit（fail-safe，不丢文件）。"""
    name = filename.split("/")[-1].split("\\")[-1]
    if not (name.startswith("test_") and name.endswith(".py")):
        return None
    if _CONTRACT_RE.search(name):
        return "contract"
    if _E2E_RE.search(name):
        return "e2e"
    return "unit"


def relpath(filename):
    """测试文件在三层布局下的相对路径（相对仓库根）。"""
    return "tests/%s/%s" % (layer_of(filename), filename)


if __name__ == "__main__":
    import collections
    import glob
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    files = [os.path.basename(p) for p in glob.glob(os.path.join(here, "test_*.py"))]
    for p in ("unit", "contract", "e2e"):
        for q in glob.glob(os.path.join(here, p, "test_*.py")):
            files.append(os.path.basename(q))
    c = collections.Counter(layer_of(f) for f in files)
    print("layers:", dict(c), "total:", len(files))
