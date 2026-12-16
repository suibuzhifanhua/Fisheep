# -*- coding: utf-8 -*-
"""tests/unit/test_atomic_write_hardening.py — v1.0.800（P2-17）断点写入加固行为锁。

锁住的行为：
  · tmp 文件名唯一（pid+计数）：两次调用必不同，且不是固定名 .tmp
    （固定名 = 并发写互踩：A 的 replace 把 B 刚写好的 tmp 搬走）；
  · 并发原子写同一路径：最终文件完整合法，无任何 tmp 残留；
  · 锁结论（P2-17 的核心）：断点落盘（_bp_write）必须发生在 _chat_state_lock
    临界区内——探针用「非阻塞 acquire 能否得手」判定：写盘时若锁还能被同一线程
    拿到，说明写不在锁内（并发 drop 的删除会夹进 tmp写→replace 之间，让被删的
    断点被 replace 复活）。
"""
import json
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import core.config as C  # noqa: E402


def test_unique_tmp_names_are_unique_and_not_fixed_name():
    n1 = C._unique_tmp_name("/some/path/a.json")
    n2 = C._unique_tmp_name("/some/path/a.json")
    assert n1 != n2, "tmp 名必须每次不同（防并发互踩）"
    assert n1.startswith("/some/path/a.json.tmp.")
    assert n1 != "/some/path/a.json.tmp", "不得使用固定名 .tmp（旧病灶）"
    assert n2 != "/some/path/a.json.tmp"


def test_concurrent_atomic_writes_leave_no_tmp_residue(tmp_path):
    """8 线程 × 20 次并发写同一文件：最终文件必须是完整的某一次写入、无 tmp 残留。
    Windows 特例（已实测）：两个 replace 同时顶同一目标时，一侧会拿到 WinError 5
    （目标目录项瞬时占用）——这是 OS 属性，不是 tmp 名互踩；tmp 名互踩的症状是
    **FileNotFoundError**（tmp 被另一侧 replace 搬走）或最终文件被截断。
    生产环境该竞争不存在：同一断点的 save/drop 已被 _chat_state_lock 全序化。"""
    p = str(tmp_path / "cfg.json")
    errors = []

    def worker(i):
        try:
            for j in range(20):
                C.atomic_write_json(p, {"writer": i, "seq": j}, indent=None)
        except Exception as e:   # noqa: BLE001
            errors.append((type(e).__name__, repr(e)))

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    for name, r in errors:
        assert name != "FileNotFoundError", \
            "tmp 名互踩：一侧的 replace 搬走了另一侧的 tmp（唯一化失效）：%r" % r
        assert name == "PermissionError", \
            "容忍的只有已记录的 Windows replace 竞争（WinError 5）：%r" % r
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    assert "writer" in data and "seq" in data, "最终文件必须是完整的某一次写入"
    leftovers = [f for f in os.listdir(str(tmp_path))
                 if f.endswith(".tmp") or ".tmp." in f]
    assert leftovers == [], f"tmp 残留（rename 前失败/未清理）：{leftovers}"


def test_bp_write_happens_inside_chat_state_lock(monkeypatch):
    """P2-17 锁结论行为锁：_save_chat_state 触发 _bp_write 时，_chat_state_lock
    必须已被持有（同线程非阻塞 acquire 拿不到）。写盘挪回锁外 → 本用例变红。"""
    import agent.session as S

    held = []

    def _probe(pane_id, loop_msgs, rounds, readonly=False, model_id=None):
        free = S._chat_state_lock.acquire(blocking=False)
        if free:
            S._chat_state_lock.release()
        held.append(not free)

    monkeypatch.setattr(S, "_bp_write", _probe)
    try:
        S._save_chat_state("pane-lock-probe", [{"role": "user", "content": "x"}], 1)
    finally:
        S.chat_states.pop("pane-lock-probe", None)
    assert held == [True], \
        "断点落盘不在 _chat_state_lock 临界区内（P2-17 回归：并发 drop 可复活旧断点）"


def test_bp_save_drop_roundtrip_no_residue(tmp_path, monkeypatch):
    """端到端（真实写盘）：save → 盘上合法 JSON、无 tmp 残留；drop → 文件消失。"""
    import agent.session as S
    from core import paths as CP
    monkeypatch.setattr(CP, "workspace_root", lambda: str(tmp_path))
    try:
        S._save_chat_state("pane-e2e-1", [{"role": "user", "content": "你好"}], 2)
        p = S._bp_path("pane-e2e-1")
        assert os.path.isfile(p), "save 后断点文件必须在盘上"
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        assert data["rounds"] == 2 and data["loop_msgs"]
        leftovers = [f for f in os.listdir(os.path.dirname(p))
                      if f.endswith(".tmp") or ".tmp." in f]
        assert leftovers == [], f"tmp 残留：{leftovers}"
        S.drop_chat_state("pane-e2e-1")
        assert not os.path.isfile(p), "drop 后断点文件必须消失"
    finally:
        S.chat_states.pop("pane-e2e-1", None)
