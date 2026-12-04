# -*- coding: utf-8 -*-
"""tests/unit/test_approval_queue_integrity.py — v1.0.800（P1-10 第 7 项）行为锁。

待审批队列落盘 + 逐条完整性字段（条目内容 sha256，不引入密钥）：
  · add_pending 落盘条目带 integrity；
  · 重载（模拟重启）后有效条目仍在（写盘→重载→条目还在）；
  · 文件被篡改/损坏 → 对应条目被拒、不留入内存队列，且 _log 留痕（fail-closed）；
  · 旧版无 integrity 字段的条目按"校验不过"处理（不自动迁移）。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from core import paths as CP  # noqa: E402
import services.approval_queue as aq  # noqa: E402


@pytest.fixture
def clean_queue(tmp_path, monkeypatch):
    """工作区改道 tmp + 清空内存队列 + 屏蔽企微通知（不得真发群消息）。"""
    ws = str(tmp_path)
    monkeypatch.setattr(CP, "workspace_root", lambda: ws)
    import services.event_notify as en
    monkeypatch.setattr(en, "notify_event", lambda *a, **k: None)
    monkeypatch.setattr(aq, "_seq", 0)
    aq._items.clear()
    aq._pending_grants.clear()
    yield ws
    aq._items.clear()
    aq._pending_grants.clear()


def _disk_items(ws):
    with open(os.path.join(ws, "系统", "待审批队列.json"),
              encoding="utf-8") as f:
        return json.load(f)["items"]


def _recompute(rec):
    r = {k: v for k, v in rec.items() if k != "integrity"}
    return aq._entry_integrity(r)


def test_add_pending_persists_integrity_field(clean_queue):
    qid = aq.add_pending("run_audit_flow", {"flow": "月报"}, reason="bg",
                          source="sched-1")
    items = {r["id"]: r for r in _disk_items(clean_queue)}
    assert qid in items, "入队必须落盘"
    rec = items[qid]
    assert isinstance(rec.get("integrity"), str) and len(rec["integrity"]) == 64
    assert rec["integrity"] == _recompute(rec), \
        "integrity 必须是除本字段外条目内容的 sha256"


def test_reload_restores_valid_entries(clean_queue):
    """行为锁：写盘 → 重载 → 条目还在（重启不丢待审批）。"""
    qid = aq.add_pending("run_audit_flow", {"auto_approve": True}, source="s")
    aq._items.clear()                      # 模拟进程重启
    aq.load_persisted()
    got = [r["id"] for r in aq.list_pending()]
    assert got == [qid], "重载后条目必须恢复，实际 %s" % got


def test_tampered_entry_dropped_and_logged(clean_queue, monkeypatch):
    """行为锁：文件被篡改 → 对应条目被拒、不留入内存队列，且留痕。"""
    qid = aq.add_pending("run_audit_flow", {"flow": "月报"}, source="s")
    # 篡改盘上条目的 summary（"用户据以批准的内容"被换掉）
    items = _disk_items(clean_queue)
    for r in items:
        if r["id"] == qid:
            r["summary"] = "被篡改的操作摘要"
    with open(os.path.join(clean_queue, "系统", "待审批队列.json"),
              "w", encoding="utf-8") as f:
        json.dump({"items": items}, f, ensure_ascii=False)

    logs = []
    monkeypatch.setattr(aq, "_log", logs.append)
    aq._items.clear()
    aq.load_persisted()
    got = [r["id"] for r in aq.list_pending()]
    assert qid not in got, "篡改条目不得恢复进内存队列（fail-closed）"
    assert any("完整性校验不通过" in l and qid in l for l in logs), \
        "丢弃必须留痕（_log），实际 %s" % logs


def test_legacy_entry_without_integrity_dropped(clean_queue, monkeypatch):
    """旧版（无 integrity 字段）条目：校验不过 → 丢弃并留痕，不自动迁移。"""
    os.makedirs(os.path.join(clean_queue, "系统"), exist_ok=True)
    legacy = {"id": "old-1", "tool": "x", "summary": "s", "status": "pending",
              "created_at": 1, "grant_hash": ""}
    with open(os.path.join(clean_queue, "系统", "待审批队列.json"),
              "w", encoding="utf-8") as f:
        json.dump({"items": [legacy]}, f, ensure_ascii=False)
    logs = []
    monkeypatch.setattr(aq, "_log", logs.append)
    aq.load_persisted()
    assert aq.list_pending() == [], "无 integrity 的旧条目不得恢复"
    assert any("完整性校验不通过" in l for l in logs)


def test_other_entries_unaffected_by_one_bad_entry(clean_queue, monkeypatch):
    """一条坏不连坐：同文件里的合法条目照常恢复。"""
    qid_ok = aq.add_pending("pc_run", {"command": "dir"}, source="s")
    items = _disk_items(clean_queue)
    bad = {"id": "bad-1", "tool": "x", "summary": "s", "status": "pending",
           "created_at": 1, "grant_hash": ""}
    bad["integrity"] = aq._entry_integrity(bad)
    bad["summary"] = "事后改的摘要"        # 使其校验不过
    items.append(bad)
    with open(os.path.join(clean_queue, "系统", "待审批队列.json"),
              "w", encoding="utf-8") as f:
        json.dump({"items": items}, f, ensure_ascii=False)
    monkeypatch.setattr(aq, "_log", lambda *a, **k: None)
    aq._items.clear()
    aq.load_persisted()
    got = [r["id"] for r in aq.list_pending()]
    assert got == [qid_ok], "合法条目应照常恢复，实际 %s" % got
