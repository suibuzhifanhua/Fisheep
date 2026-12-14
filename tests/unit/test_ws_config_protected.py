# -*- coding: utf-8 -*-
"""tests/unit/test_ws_config_protected.py — v1.0.800（P1-10 第 5 项）行为锁。

产物库/config.json 是应用自身配置的唯一事实源（模型凭据 / command_mode /
protected_paths / 连接器密钥），agent 改写它 = 自改安全策略（零可撤销提权）。
落点口径：security_ops._app_zone_hit 在 workspace 段 catch-all（产物库整段=
正常写入区）之前做**单文件精确命中**——与 系统/断点/日志/组件 四段同构，
不把 workspace 根整体加保护前缀（否则 agent 的日常产出全被拒）。

行为锁：
  · check_paths 对 产物库/config.json 判受保护（写拒）；
  · check_delete 对 产物库/config.json 判 block（删也拒）；
  · 回归锁：产物库/产出/x.txt 等正常写入区**不受**本规则影响（放行）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from core import paths as CP  # noqa: E402
import security_ops as SO  # noqa: E402

CFG = {}


def _p(ws, *parts):
    return os.path.join(ws, *parts)


def test_ws_config_json_is_protected_for_write(tmp_path, monkeypatch):
    ws = str(tmp_path)
    monkeypatch.setattr(CP, "workspace_root", lambda: ws)
    target = _p(ws, "config.json")
    allowed, hit = SO.check_paths([target], CFG)
    assert allowed is False, "产物库/config.json 必须判受保护"
    assert "config.json" in hit, "命中说明应点明被保护的文件：%s" % hit


def test_ws_config_json_is_protected_for_delete(tmp_path, monkeypatch):
    ws = str(tmp_path)
    monkeypatch.setattr(CP, "workspace_root", lambda: ws)
    verdict, reason, _h = SO.check_delete(_p(ws, "config.json"), CFG)
    assert verdict == "block", "删除产物库/config.json 必须 block"
    assert "config.json" in reason


def test_ws_normal_output_files_stay_writable(tmp_path, monkeypatch):
    """回归锁：单文件保护不得外溢成整段保护（否则 agent 日常产出全被拒）。"""
    ws = str(tmp_path)
    monkeypatch.setattr(CP, "workspace_root", lambda: ws)
    for rel in ("产出", "产出/报表"):
        d = _p(ws, *rel.split("/"))
        allowed, _hit = SO.check_paths([os.path.join(d, "x.txt")], CFG)
        assert allowed is True, "正常写入区被误伤：%s" % rel
    # 产物库根本身（非文件）也不该被本规则拒
    allowed, _hit = SO.check_paths([ws], CFG)
    assert allowed is True, "workspace 根不得被 config.json 单文件规则误伤"


def test_sibling_names_not_protected(tmp_path, monkeypatch):
    """精确命中口径：config.json 的'邻居'不保护（不是前缀/子串匹配）。"""
    ws = str(tmp_path)
    monkeypatch.setattr(CP, "workspace_root", lambda: ws)
    allowed, _hit = SO.check_paths([_p(ws, "config.json.bak")], CFG)
    assert allowed is True
    allowed2, _hit2 = SO.check_paths([_p(ws, "myconfig.json")], CFG)
    assert allowed2 is True
