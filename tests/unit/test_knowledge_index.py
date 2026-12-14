# -*- coding: utf-8 -*-
"""tests/unit/test_knowledge_index.py — P2-4c 行为锁（v1.0.800）。

services/knowledge_ops.py 知识库轻量索引（条目快照 + 文件级哈希表）：
  · 缓存命中路径零重扫（fake 计数 os.walk 真 walk 次数）；
  · 失效路径：外部新增文件（目录 mtime 签名变化）过 TTL 后必被检出重建；
  · kb_index_touch() 显式作废立即重建（进程内写失效）；
  · force（手动整理）跳过一切捷径、每次必 walk（用户期望"此刻的准确清单"）；
  · sha1 文件级 (mtime,size) 精确失效：未变文件零重哈希，变更文件恰好重哈希一次；
  · 并发安全（读多写少）：多线程枚举 + 写线程新建文件 → 无异常、无挂起。

口径说明：内容覆盖不改目录条目 → TTL（5s）内的文件 mtime 可能有 ≤5s 滞后；
digest 的 24h 增量窗下一轮自愈，organize 是 4h 低频/手动强制全量，口径可接受
（生产代码注释同文）。测试里用「回拨索引 ts」模拟过 TTL，不真睡。
"""
import os
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from services import knowledge_ops as KO  # noqa: E402

KB = KO.KB_ROOT


def _mk(tmp, rel, content):
    fp = os.path.join(str(tmp), KB, rel)
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "w", encoding="utf-8") as f:
        f.write(content)
    return fp


class _Counter:
    """模块函数计数包装：只数次数，行为透传。"""

    def __init__(self, fn):
        self._fn = fn
        self.n = 0

    def __call__(self, *a, **k):
        self.n += 1
        return self._fn(*a, **k)


@pytest.fixture
def kb(tmp_path, monkeypatch):
    """workspace 根改道 tmp + 两表清空（防用例间冒领）。"""
    (tmp_path / KB).mkdir()
    monkeypatch.setattr(KO, "workspace_root", lambda: str(tmp_path))
    KO._kb_index = None
    KO._kb_sha1.clear()
    yield tmp_path
    KO._kb_index = None
    KO._kb_sha1.clear()


def _age_index():
    """回拨索引 ts 越过 TTL——模拟时间流逝（不真睡）。"""
    if KO._kb_index is not None:
        KO._kb_index["ts"] = time.time() - (KO._KB_INDEX_TTL + 1)


# ---------- 缓存命中：零重扫 ----------

def test_ttl_hit_zero_walks(kb, monkeypatch):
    _mk(kb, "课件/a.md", "内容A")
    _mk(kb, "课件/子/b.md", "内容B")
    walk = _Counter(KO._walk_kb_files)
    monkeypatch.setattr(KO, "_walk_kb_files", walk)
    first = KO._iter_kb_files()
    assert len(first) == 2, first
    assert walk.n == 1, "首次调用必须一次真实 walk（建快照）"
    second = KO._iter_kb_files()
    assert walk.n == 1, "TTL 内第二次调用必须零 walk（快照命中）"
    assert second == first, "命中路径返回必须与 walk 路径逐条一致"


def test_sha1_cache_hit_zero_rehash(kb, monkeypatch):
    _mk(kb, "课件/a.md", "same")
    _mk(kb, "题库/b.md", "same")      # 同内容：查重靠哈希，不是靠缓存串味
    h = _Counter(KO._sha1_fp)
    monkeypatch.setattr(KO, "_sha1_fp", h)
    f1 = KO._kb_files()
    n1 = h.n
    assert n1 == 2, "首次必须逐文件哈希：%d" % n1
    assert f1["课件"][0]["sha1"] == f1["题库"][0]["sha1"], "同内容必须同哈希（查重复核）"
    f2 = KO._kb_files()
    assert h.n == n1, "(mtime,size) 未变的文件必须零重哈希"
    assert f2 == f1, "命中路径字段必须与重建路径一致"


def test_changed_file_rehashed_exactly_once(kb, monkeypatch):
    p = _mk(kb, "课件/a.md", "v1")
    _mk(kb, "课件/b.md", "keep")
    h = _Counter(KO._sha1_fp)
    monkeypatch.setattr(KO, "_sha1_fp", h)
    KO._kb_files()
    n1 = h.n
    assert n1 == 2
    with open(p, "w", encoding="utf-8") as f:
        f.write("v2-longer-content")   # 内容+大小都变 → 指纹失配
    _age_index()                       # 过 TTL：快照必重建，才能拿到新 mtime
    f3 = KO._kb_files()
    assert h.n == n1 + 1, "恰好重哈希变更的那一个文件（%d→%d）" % (n1, h.n)
    row = [r for r in f3["课件"] if r["name"].endswith("a.md")][0]
    assert row["sha1"] != [r for r in KO._kb_files()["课件"] if r["name"].endswith("b.md")][0]["sha1"]


# ---------- 失效路径 ----------

def test_external_new_file_detected_after_ttl(kb, monkeypatch):
    _mk(kb, "课件/a.md", "A")
    KO._iter_kb_files()                 # 建快照（1 次 walk）
    _mk(kb, "课件/c.md", "C")           # 外部新增：目录 mtime 签名变化
    KO._iter_kb_files()
    # TTL 内允许 ≤5s 滞后（设计口径）——先验证 TTL 过期后必检出
    _age_index()
    files = KO._iter_kb_files()
    assert [f[1] for f in files] == ["课件/a.md", "课件/c.md"], "过期后重建必须含新文件"
    ent = KO._kb_index
    assert ent["dirsig"] is not None, "快照必须带目录签名"


def test_kb_index_touch_invalidates_immediately(kb, monkeypatch):
    _mk(kb, "课件/a.md", "A")
    walk = _Counter(KO._walk_kb_files)
    monkeypatch.setattr(KO, "_walk_kb_files", walk)
    KO._iter_kb_files()
    assert walk.n == 1
    KO.kb_index_touch()                # 进程内写失效
    KO._iter_kb_files()
    assert walk.n == 2, "touch 后下一次读必须立即重建（不受 TTL 保护）"


def test_force_always_walks(kb, monkeypatch):
    _mk(kb, "课件/a.md", "A")
    walk = _Counter(KO._walk_kb_files)
    monkeypatch.setattr(KO, "_walk_kb_files", walk)
    KO._iter_kb_files(force=True)
    KO._iter_kb_files(force=True)
    assert walk.n == 2, "force（手动整理）必须跳过一切缓存捷径，每次都 walk"


def test_only_md_filter_in_memory(kb, monkeypatch):
    _mk(kb, "课件/a.md", "A")
    _mk(kb, "课件/b.txt", "B")
    walk = _Counter(KO._walk_kb_files)
    monkeypatch.setattr(KO, "_walk_kb_files", walk)
    all_f = KO._iter_kb_files()
    md_f = KO._iter_kb_files(only_md=True)
    assert len(all_f) == 2 and len(md_f) == 1
    assert walk.n == 1, "only_md 过滤必须在内存做，不得各走一遍 walk"
    assert md_f[0][1] == "课件/a.md"


# ---------- 并发安全（读多写少） ----------

def test_concurrent_readers_and_writer(kb):
    """8 个枚举线程 + 1 个写线程（新建文件）：无异常、无挂起、静默后新文件可见。"""
    _mk(kb, "课件/a.md", "A")
    errors = []

    def reader():
        try:
            for _ in range(30):
                KO._iter_kb_files()
                KO._kb_files()
        except Exception as e:  # noqa: BLE001
            errors.append(("reader", e))

    def writer():
        try:
            for i in range(12):
                _mk(kb, "课件/w%02d.md" % i, "w" * i)
                KO.kb_index_touch()   # 进程内写失效：写后主动作废
        except Exception as e:  # noqa: BLE001
            errors.append(("writer", e))

    ts = [threading.Thread(target=reader) for _ in range(8)]
    ts.append(threading.Thread(target=writer))
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert all(not t.is_alive() for t in ts), "并发枚举/写入挂起（死锁/长阻塞）"
    assert not errors, "并发异常：%r" % (errors[:3],)
    _age_index()                     # 过 TTL 强制重建，确认最终清单完整
    names = [f[1] for f in KO._iter_kb_files()]
    assert "课件/a.md" in names and "课件/w11.md" in names, "静默后新文件必须可见：%r" % (names,)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
