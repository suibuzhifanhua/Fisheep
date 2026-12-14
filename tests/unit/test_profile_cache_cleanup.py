# -*- coding: utf-8 -*-
"""tests/unit/test_profile_cache_cleanup.py — v1.0.793/v1.0.800 cdp_profiles 膨胀治理行为锁。

背景：cdp_profiles 实测 976MB，大头是 Edge 内置 Adblock 扩展规则库（data/rules
305M+302M）与扩展旧版本目录累积。cleanup_profile_caches 只清三类可再生内容：
① Cache 类目录；② 扩展旧版本目录（留最新）；
③ 扩展版本目录下的 data/（Adblock 规则库等可再生扩展缓存，v1.0.800 P2-3）。
③ 的前提：cdp-profile 实例一律带 --disable-extensions 启动（app_targets.py 两处
Popen 站点；tools/ 探针用 TEMP 一次性 profile）——扩展在该 profile 里不加载，
data/ 是纯死重。已知局限：Edge 内置组件是否受该 flag 影响依版本而定（不保证
永久净收益，见 app_targets.py 头注释），但登录态/扩展设置绝不碰。

锁的语义（改回坏写法必红）：
  - Cache 目录被清、大小被回收；
  - 扩展只留最新版本；
  - 最新版本目录的 data/ 被清（v1.0.800 新语义）、版本本体（manifest 等）保留；
  - Cookies/Login Data/Preferences/Local State/IndexedDB/Local Extension
    Settings **原样保留**；
  - 无 data/ 的单版本扩展目录不动。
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


def test_login_state_and_ext_settings_survive():
    """登录态与扩展**设置**（Local Extension Settings）绝不能被清。"""
    d = _fresh_dir()
    try:
        keep = [
            os.path.join(d, "Default", "Cookies"),
            os.path.join(d, "Default", "Login Data"),
            os.path.join(d, "Default", "Preferences"),
            os.path.join(d, "Local State"),
            os.path.join(d, "Default", "IndexedDB", "x", "db"),
            # 扩展设置（不是缓存）：按扩展 id 平铺在 Default/ 下
            os.path.join(d, "Default", "Local Extension Settings", "abc", "prefs"),
        ]
        for p in keep:
            _mk(p, 50)
        freed, removed = cleanup_profile_caches(d)
        for p in keep:
            assert os.path.exists(p), f"不该删的被删了：{p}"
        assert freed == 0 and removed == [], (freed, removed)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_extension_data_cleaned_latest_version_body_kept():
    """v1.0.800 ③：多版本扩展——旧版本整删（②），最新版 data/ 删（③）、版本本体保留。"""
    d = _fresh_dir()
    try:
        ext = os.path.join(d, "Default", "Extensions", "abc")
        _mk(os.path.join(ext, "6.54.0_0", "manifest.json"), 10)
        _mk(os.path.join(ext, "6.54.0_0", "data", "rules", "abp", "r1"), 100)
        _mk(os.path.join(ext, "6.55.0_0", "manifest.json"), 20)
        _mk(os.path.join(ext, "6.55.0_0", "data", "rules", "abp", "r2"), 200)
        freed, removed = cleanup_profile_caches(d)
        # ②：旧版本 6.54.0_0 整删（10+100）
        assert not os.path.exists(os.path.join(ext, "6.54.0_0"))
        # ③：最新版 data/ 删、manifest 保留
        assert not os.path.exists(os.path.join(ext, "6.55.0_0", "data"))
        assert os.path.exists(os.path.join(ext, "6.55.0_0", "manifest.json"))
        assert freed == 110 + 200, f"freed={freed}"
        assert len(removed) == 2, removed
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_single_version_extension_data_cleaned_body_kept():
    """v1.0.800 ③：单版本扩展（无旧版本残留）的 data/ 同样要清，版本本体保留。"""
    d = _fresh_dir()
    try:
        ext = os.path.join(d, "Default", "Extensions", "abc")
        _mk(os.path.join(ext, "6.54.0_0", "manifest.json"), 10)
        _mk(os.path.join(ext, "6.54.0_0", "data", "rules", "abp", "r1"), 50)
        freed, removed = cleanup_profile_caches(d)
        assert os.path.exists(os.path.join(ext, "6.54.0_0", "manifest.json"))
        assert not os.path.exists(os.path.join(ext, "6.54.0_0", "data"))
        assert freed == 50, f"freed={freed}"
        assert len(removed) == 1, removed
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_single_version_extension_no_data_untouched():
    """没有 data/ 的单版本扩展目录一个字节都不动（防误删在用扩展本体）。"""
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
    test_login_state_and_ext_settings_survive()
    test_extension_data_cleaned_latest_version_body_kept()
    test_single_version_extension_data_cleaned_body_kept()
    test_single_version_extension_no_data_untouched()
    test_version_key_parsing()
    test_missing_dir_is_noop()
    print("== profile cache cleanup ALL PASS ==")
