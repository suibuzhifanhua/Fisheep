# -*- coding: utf-8 -*-
"""tests/unit/test_update_check_digest.py — P1-2 行为锁（v1.0.800）。

旧实现安装前只校验字节数（_download 的大小预检）：「完整但不对」的文件
（链路被换 / 发版传错包）大小照样过关。现以 GitHub Release 资产的 digest 字段
（"sha256:<hex>"）为准做客户端 SHA256 校验。锁住三条行为：
  · digest 正确 → 通过（继续快照 + staged 换 exe，既有 happy path 不变）；
  · digest 不匹配 → 拒装：删暂存、不快照、不换 exe、错误人话指明 SHA256；
  · digest 缺失 / 格式不对 → fail-closed：拒装 + 引导**手动升级**，
    **绝不**退回"只信大小"放行。
下载打桩为内存字节（不碰网络），其余桩与 test_update_check 的 install 用例同构。
"""
import hashlib
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

_PAYLOAD = b"01234567"
_GOOD_DIGEST = "sha256:" + hashlib.sha256(_PAYLOAD).hexdigest()


def _asset(digest=None, size=8):
    a = {"name": "Fisheep.exe", "url": "https://gh/dl/Fisheep.exe", "size": size}
    if digest is not None:
        a["digest"] = digest
    return a


class _FakeResp:
    """requests.get(stream=True) 的假：支持 with + iter_content（内存字节）。"""

    def __init__(self, payload, code=200):
        self._payload = payload
        self.status_code = code

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        yield self._payload


@pytest.fixture
def env(monkeypatch, tmp_path):
    """install_update 公共桩：查版结果由用例给定；下载=内存字节；快照/换 exe 记录调用。"""
    import requests
    import services.update_check as uc
    import services.version_store as vs
    snaps, swaps = [], []

    def _stage(src, ver):
        swaps.append((src, ver))
        return True, "已替换"

    monkeypatch.setattr(vs, "record_version", lambda note="": snaps.append(note))
    monkeypatch.setattr(vs, "stage_exe_swap", _stage)
    monkeypatch.setattr(vs, "_app_root", lambda: str(tmp_path))
    monkeypatch.setattr(requests, "get", lambda *a, **k: _FakeResp(_PAYLOAD))
    return {"uc": uc, "snaps": snaps, "swaps": swaps, "tmp": str(tmp_path),
            "chk": lambda asset: {"ok": True, "update_available": True,
                                   "latest": "1.0.999", "current": "1.0.787",
                                   "asset": asset}}


# ================= _want_digest 解析 =================

def test_want_digest_parses_sha256(monkeypatch):
    import services.update_check as uc
    import string
    hexd = hashlib.sha256(b"x").hexdigest()
    assert uc._want_digest("sha256:" + hexd) == hexd
    assert uc._want_digest("SHA256:" + hexd.upper()) == hexd, "大小写归一"
    # 缺失 / 空 / 错算法 / 脏数据 → None（fail-closed 口径）
    assert uc._want_digest(None) is None
    assert uc._want_digest("") is None
    assert uc._want_digest("sha256:") is None
    assert uc._want_digest("md5:" + string.ascii_lowercase * 4) is None
    assert uc._want_digest("sha256:" + hexd[:63]) is None, "长度不对不认"
    assert uc._want_digest("sha256:" + hexd + "zz") is None, "多出来不认"


def test_exe_asset_carries_digest(monkeypatch):
    import services.update_check as uc
    rel = {"assets": [{"name": "Fisheep.exe",
                       "browser_download_url": "https://gh/dl/Fisheep.exe",
                       "size": 8, "digest": _GOOD_DIGEST}]}
    assert uc._exe_asset(rel)["digest"] == _GOOD_DIGEST
    rel["assets"][0].pop("digest")
    assert uc._exe_asset(rel)["digest"] is None, "API 没给也要如实带出 None"


# ================= install_update 三条行为锁 =================

def test_install_digest_match_passes(env, monkeypatch):
    """digest 正确 → 通过：快照 + staged 换 exe + 清暂存（既有 happy path 不变）。"""
    uc, snaps, swaps = env["uc"], env["snaps"], env["swaps"]
    monkeypatch.setattr(uc, "check_update", lambda: env["chk"](_asset(_GOOD_DIGEST)))
    d = uc.install_update()
    assert d["ok"] is True and d["version"] == "1.0.999", d
    assert snaps == ["升级前自动快照"]
    assert len(swaps) == 1
    staged = os.path.join(env["tmp"], "build", "_update", "Fisheep.exe")
    assert not os.path.exists(staged)


def test_install_digest_mismatch_rejects(env, monkeypatch):
    """digest 不匹配 → 拒装：删暂存、不快照、不换 exe。"""
    uc, snaps, swaps = env["uc"], env["snaps"], env["swaps"]
    bad = "sha256:" + "0" * 64
    monkeypatch.setattr(uc, "check_update", lambda: env["chk"](_asset(bad)))
    d = uc.install_update()
    assert d["ok"] is False and "SHA256" in d["error"], d
    assert snaps == [], "校验不过绝不快照"
    assert swaps == [], "校验不过绝不换 exe"
    staged = os.path.join(env["tmp"], "build", "_update", "Fisheep.exe")
    assert not os.path.exists(staged), "不匹配的暂存文件必须删干净"


def test_install_digest_missing_rejects_manual_upgrade(env, monkeypatch):
    """digest 缺失 → fail-closed：拒装 + 引导手动升级（不退回只信大小）。"""
    uc, snaps, swaps = env["uc"], env["snaps"], env["swaps"]
    monkeypatch.setattr(uc, "check_update", lambda: env["chk"](_asset(digest=None)))
    d = uc.install_update()
    assert d["ok"] is False, "digest 缺失必须拒装（fail-closed）"
    assert "SHA256" in d["error"] and "手动" in d["error"], "必须引导手动升级：%s" % d["error"]
    assert snaps == [] and swaps == []
    staged = os.path.join(env["tmp"], "build", "_update", "Fisheep.exe")
    assert not os.path.exists(staged)


def test_install_digest_wrong_algo_rejects(env, monkeypatch):
    """digest 算法不是 sha256（GitHub 目前只给 sha256）→ 按缺失同口径 fail-closed。"""
    uc, snaps, swaps = env["uc"], env["snaps"], env["swaps"]
    monkeypatch.setattr(uc, "check_update",
                        lambda: env["chk"](_asset(digest="md5:" + "0" * 32)))
    d = uc.install_update()
    assert d["ok"] is False and "手动" in d["error"]
    assert snaps == [] and swaps == []
