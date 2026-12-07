# -*- coding: utf-8 -*-
"""tests/unit/test_profile_bundle_plaintext_guard.py — v1.0.800（P1-10 第 1 项）行为锁。

迁移包导出默认强制口令：
  · 不传口令且未显式 --allow-plaintext → build_bundle 抛 BundleError 拒导，main rc=2 不落文件；
  · 显式 allow_plaintext → 产出 v1 脱敏明文 zip，且 log_event 落一行审计行（可追溯）；
  · 带口令 → 仍走 v2 加密容器，且**不**落明文审计行。

审计行不落真实 companion.log：闸门（workspace_ready）与落盘函数都 patch 到内存捕获——
本锁验证的是"log_event 被以正确文案调用"，真实写盘由 core/logging 既有测试管。
"""
import io
import json
import os
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import paths  # noqa: E402
from core import logging as CLOG  # noqa: E402
from core import profile_bundle as PB  # noqa: E402


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setattr(paths, "workspace_root", lambda: root)
    return root


def _write_config(ws):
    cfg = {"api_token": "SUPER_SECRET_123",
           "models": {"keys": {"openai_api_key": "sk-xxx"}}}
    with io.open(os.path.join(ws, "config.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(cfg, ensure_ascii=False))


@pytest.fixture
def captured_lines(monkeypatch):
    """打开产物库闸门（内存）+ 捕获 _write_log_line，返回捕获列表。"""
    lines = []
    monkeypatch.setattr(paths, "workspace_ready", lambda: True)
    monkeypatch.setattr(CLOG, "_write_log_line",
                        lambda line, log_dir=None: lines.append(line))
    yield lines
    # 复位闸门与早期日志缓冲，避免串味到其它用例
    paths._reset_workspace_gate_for_tests()


def test_build_bundle_without_password_refused(ws, tmp_path):
    """行为锁①：无口令且无逃生口 → 报错拒导，不落任何文件。"""
    _write_config(ws)
    out = str(tmp_path / "bundle.zip")
    with pytest.raises(PB.BundleError) as ei:
        PB.build_bundle(out, password=None)
    assert "--password" in str(ei.value)
    assert "--allow-plaintext" in str(ei.value)
    assert not os.path.exists(out), "拒导时不得落下半成品文件"


def test_build_bundle_allow_plaintext_writes_v1_and_audits(ws, tmp_path, captured_lines):
    """行为锁②：显式逃生口 → 导出成功（v1 脱敏明文 zip）+ 日志含审计行。"""
    _write_config(ws)
    out = str(tmp_path / "bundle.zip")
    m = PB.build_bundle(out, password=None, allow_plaintext=True)
    assert m["format"] == PB.FORMAT
    assert m.get("encrypted") is not True, "逃生口产物仍是 v1 明文包"
    assert zipfile.is_zipfile(out)
    # 审计行必须留下"谁在什么时候放过明文包"的痕迹
    audit_lines = [l for l in captured_lines if "明文迁移包导出" in l]
    assert audit_lines, "明文逃生口使用必须落审计行"
    assert os.path.basename(out) in audit_lines[0]


def test_main_export_without_password_rc2_and_no_file(ws, tmp_path, capsys):
    """行为锁①（CLI 口径）：export 不带口令 → rc=2、打印拒导原因、不落文件。"""
    _write_config(ws)
    out = str(tmp_path / "bundle.zip")
    rc = PB.main(["export", out])
    out_text = capsys.readouterr().out
    assert rc == 2
    assert "✗" in out_text and "--password" in out_text
    assert not os.path.exists(out)


def test_main_export_allow_plaintext_rc0_and_audits(ws, tmp_path, capsys,
                                                    captured_lines):
    """行为锁②（CLI 口径）：--allow-plaintext → rc=0 + 审计行。"""
    _write_config(ws)
    out = str(tmp_path / "bundle.zip")
    rc = PB.main(["export", out, "--allow-plaintext"])
    assert rc == 0
    assert zipfile.is_zipfile(out)
    assert any("明文迁移包导出" in l for l in captured_lines)
    assert "导出" in capsys.readouterr().out


def test_main_export_password_makes_v2_without_plaintext_audit(ws, tmp_path,
                                                               captured_lines):
    """带口令 → v2 加密容器，且不得误落"明文导出"审计行（那是逃生口专属留痕）。"""
    _write_config(ws)
    out = str(tmp_path / "bundle.enc")
    rc = PB.main(["export", out, "--password", "pw-123"])
    assert rc == 0
    raw = io.open(out, "rb").read()
    assert raw.startswith(PB.MAGIC)
    assert not any("明文迁移包导出" in l for l in captured_lines), \
        "加密导出不是明文逃生口，不得写明文审计行"


def test_allow_plaintext_without_password_still_redacts(ws, tmp_path,
                                                        captured_lines):
    """逃生口只解除口令要求，**不解除脱敏**（明文包仍是脱敏明文 zip）。"""
    _write_config(ws)
    out = str(tmp_path / "bundle.zip")
    PB.build_bundle(out, allow_plaintext=True)
    with zipfile.ZipFile(out) as z:
        data = z.read("payload/config.json").decode("utf-8")
    assert "SUPER_SECRET_123" not in data and "sk-xxx" not in data
    assert PB.REDACTED in data
