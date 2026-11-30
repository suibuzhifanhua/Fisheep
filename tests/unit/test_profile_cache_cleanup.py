# -*- coding: utf-8 -*-
"""tests/unit/test_profile_cache_cleanup.py — v1.0.793 cdp_profiles 膨胀治理行为锁。

背景：cdp_profiles 实测 976MB，大头是 Edge 内置 Adblock 扩展规则库（data/rules
305M+302M）与扩展旧版本目录累积。cleanup_profile_caches 只清两类可再生内容：
① Cache 类目录；② 扩展旧版本目录（留最新）。登录态/规则库一概不碰。

锁的语义（改回坏写法必红）：
  - Cache 目录被清、大小被回收；
  - 扩展只留最新版本；
  - Cookies/Login Data/Preferences/IndexedDB/Adblock rules **原样保留**；
  - 单版本扩展目录不动（没有残留可清）。
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from bridge.app_targets import cleanup_profile_caches, _ext_version_key  # noqa: E402


def _mk(path, size=100):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)


def _fresh_dir():
    """conftest 把 mkdtemp 收进会话目录（零 rmtree 策略），这里用 mkdtemp + 自清。"""
    return tempfile.mkdtemp(prefix="prof_cleanup_")


def test_cache_dirs_removed_and_size_counted():
    d = _fresh_dir()
    try:
        _mk(os.path.join(d, "Default", "Cache", "data_0"), 1000)
        _mk(os.path.join(d, "Default", "Code Cache", "js", "f"), 500)
        _mk(os.path.join(d, "GPUCache", "g"), 200)
        freed, removed = cleanup_profile_caches(d)
        assert freed == 1700, f"freed={freed}"
        assert not os.path.exists(os.path.join(d, "Default", "Cache"))
        assert not os.path.exists(os.path.join(d, "Default", "Code Cache"))
        assert not os.path.exists(os.path.join(d, "GPUCache"))
        assert len(removed) == 3
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_login_state_and_rules_survive():
    """登录态与 Adblock 规则库绝不能被清（删了 Edge 重下 300M+ 且过滤失效）。"""
    d = _fresh_dir()
    try:
        keep = [
            os.path.join(d, "Default", "Cookies"),
            os.path.join(d, "Default", "Login Data"),
            os.path.join(d, "Default", "Preferences"),
            os.path.join(d, "Local State"),
            os.path.join(d, "Default", "IndexedDB", "x", "db"),
            # Adblock 规则库形态（Extensions/<id>/<ver>/data/rules/...）
            os.path.join(d, "Default", "Extensions", "abc", "6.54.0_0", "data", "rules", "abp", "r1"),
        ]
        for p in keep:
            _mk(p, 50)
        freed, removed = cleanup_profile_caches(d)
        for p in keep:
            assert os.path.exists(p), f"不该删的被删了：{p}"
        assert freed == 0 and removed == [], (freed, removed)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_old_extension_versions_removed_keep_latest():
    d = _fresh_dir()
    try:
        ext = os.path.join(d, "Default", "Extensions", "abc")
        _mk(os.path.join(ext, "6.54.0_0", "manifest.json"), 10)
        _mk(os.path.join(ext, "6.55.0_0", "manifest.json"), 20)
        _mk(os.path.join(ext, "6.55.1_0", "manifest.json"), 30)
        freed, removed = cleanup_profile_caches(d)
        # 只留最新 6.55.1_0
        assert os.path.exists(os.path.join(ext, "6.55.1_0"))
        assert not os.path.exists(os.path.join(ext, "6.54.0_0"))
        assert not os.path.exists(os.path.join(ext, "6.55.0_0"))
        assert freed == 30, f"freed={freed}"
        assert len(removed) == 2
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_single_version_extension_untouched():
    """单版本扩展目录没有残留，不该被清（防误删在用扩展）。"""
    d = _fresh_dir()
    try:
        ext = os.path.join(d, "Default", "Extensions", "abc")
        _mk(os.path.join(ext, "6.54.0_0", "manifest.json"), 10)
        freed, removed = cleanup_profile_caches(d)
        assert os.path.exists(os.path.join(ext, "6.54.0_0"))
        assert freed == 0 and removed == [], (freed, removed)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_version_key_parsing():
    assert _ext_version_key("6.54.0_0") == (6, 54, 0)
    assert _ext_version_key("1.2.3.4_1") == (1, 2, 3, 4)
    assert _ext_version_key("not_a_version") is None
    # 排序语义：元组比较（不是字符串比较）——6.54 > 6.5，6.55.1 > 6.55.0
    assert _ext_version_key("6.54.0_0") > _ext_version_key("6.5.0_0")
    assert _ext_version_key("6.55.1_0") > _ext_version_key("6.55.0_0")
    assert _ext_version_key("6.54.0_0") < _ext_version_key("6.55.0_0")


def test_missing_dir_is_noop():
    freed, removed = cleanup_profile_caches(os.path.join(tempfile.gettempdir(), "no_such_profile_xyz"))
    assert freed == 0 and removed == []


if __name__ == "__main__":
    test_cache_dirs_removed_and_size_counted()
    test_login_state_and_rules_survive()
    test_old_extension_versions_removed_keep_latest()
    test_single_version_extension_untouched()
    test_version_key_parsing()
    test_missing_dir_is_noop()
    print("== profile cache cleanup ALL PASS ==")
