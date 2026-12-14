# -*- coding: utf-8 -*-
"""tests.contract.test_contract_atomic_write_single_source — v1.0.789

行为锁：`atomic_write_json` / `atomic_write_text` 是**全仓唯一的「写临时文件再原子替换」
实现**。v1.0.510 曾收敛过一批，但到 v1.0.789 仍有 12 处各写一份，且语义已经漂移
（有的带 makedirs、有的 newline="\\n"、有的吞异常）——正是 AGENTS.md 第三条警告的
「同一语义两份实现各自演化」。

本文件锁两件事，**任何一条改回旧写法都必须变红**：

1. 单源调用锁（AST 级，不是 grep 源码文案）：这 8 个模块的状态写函数必须调用
   `atomic_write_*`，不允许再出现 `path + ".tmp"` 的赋值。
2. 行为锁：真跑一次写，断言 (a) 内容落盘正确；(b) 进程结束时 `.tmp` 中间文件不存在
   （半截文件会让断点/台账/记忆整本作废）；(c) `newline="\\n"` 的行尾契约不被破坏。
"""
import ast
import io
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _rel(*parts):
    return os.path.join(ROOT, *parts)


# 模块 → 该模块里「负责落盘状态」的函数名（v1.0.789 收敛的 12 处所在）
_SINGLE_SOURCE_SITES = {
    "core/config_store.py": ("save_config", "update_config", "_save_experiences"),
    "core/portable.py": ("_ledger_write",),
    "services/memory_ops.py": ("_append_memory",),
    "services/knowledge_ops.py": ("organize", "digest"),
    "services/migration_pack.py": ("_import_config",),
    "services/task_fingerprint.py": ("_save",),
    "services/version_store.py": ("_save",),
    "routes/b_memory.py": ("api_memory_delete_line",),
}


def _called_names(node):
    """函数体内所有被调用函数的「末段名」集合（atomic_write_json / atomic_write_text …）。"""
    names = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


def _assigns_tmp_suffix(node):
    """函数体内是否有 `xxx = something + ".tmp"` 这类手写临时文件赋值。"""
    for n in ast.walk(node):
        if isinstance(n, ast.Assign):
            v = n.value
            if isinstance(v, ast.BinOp) and isinstance(v.op, ast.Add):
                right = v.right
                if isinstance(right, ast.Constant) and isinstance(right.value, str) \
                        and right.value == ".tmp":
                    return True
    return False


@pytest.mark.parametrize("relpath,funcs", sorted(_SINGLE_SOURCE_SITES.items()))
def test_state_writers_go_through_atomic_write(relpath, funcs):
    """状态写函数必须走单源原子写，且不得自己拼 `.tmp` 路径。"""
    tree = ast.parse(io.open(_rel(relpath), encoding="utf-8").read())
    found = {n.name: n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    for fname in funcs:
        assert fname in found, "%s 里找不到函数 %s（改名了？同步更新本测试）" % (relpath, fname)
        node = found[fname]
        calls = _called_names(node)
        assert ("atomic_write_json" in calls) or ("atomic_write_text" in calls), (
            "%s::%s 没有走 atomic_write_* 单源——手写 tmp+os.replace 正是本锁要拦的形态"
            % (relpath, fname))
        assert not _assigns_tmp_suffix(node), (
            "%s::%s 仍在手写 `x = p + \".tmp\"`——请改用 core.config.atomic_write_*"
            % (relpath, fname))


def test_atomic_write_json_replaces_tmp_and_keeps_content(tmp_path):
    """真写一次：内容正确、中间文件不残留。"""
    from core.config import atomic_write_json
    p = tmp_path / "sub" / "state.json"
    p.parent.mkdir()
    atomic_write_json(str(p), {"a": [1, 2], "中文": "值"}, indent=1)

    assert json.loads(p.read_text(encoding="utf-8"))["中文"] == "值"
    assert not (tmp_path / "sub" / "state.json.tmp").exists(), ".tmp 没被 os.replace 换掉"


def test_atomic_write_text_newline_lf_contract(tmp_path):
    """newline="\\n" 必须强制 LF——台账/记忆文件被逐行比对，CRLF 会让去重逻辑失配。"""
    from core.config import atomic_write_text
    p = tmp_path / "memory.md"
    atomic_write_text(str(p), "- 一\n- 二\n", newline="\n")

    raw = p.read_bytes()
    assert b"\r\n" not in raw, "传了 newline='\\n' 却写出 CRLF（Windows 默认翻译未被压住）"
    assert raw == "- 一\n- 二\n".encode("utf-8")
    assert not (tmp_path / "memory.md.tmp").exists()


def test_atomic_write_text_default_newline_is_platform(tmp_path):
    """不传 newline 时保持平台默认（知识库索引等原实现未指定，不能悄悄改成 LF）。"""
    from core.config import atomic_write_text
    p = tmp_path / "index.md"
    atomic_write_text(str(p), "a\nb\n")
    assert p.read_text(encoding="utf-8") == "a\nb\n"
    assert not (tmp_path / "index.md.tmp").exists()


def test_experiences_write_is_atomic_and_readable(tmp_path, monkeypatch):
    """_save_experiences 真跑：走单源原子写、JSON 可读、无 .tmp 残留。"""
    from core import config_store as cs
    monkeypatch.setattr(cs, "_experiences_path", lambda: str(tmp_path / "经验库.json"))
    ok, err = cs._save_experiences([{"id": "e1", "problem": "p"}])
    assert ok, err
    assert json.loads((tmp_path / "经验库.json").read_text(encoding="utf-8"))[0]["id"] == "e1"
    assert not (tmp_path / "经验库.json.tmp").exists()


def test_ledger_write_is_atomic(tmp_path, monkeypatch):
    """portable 台账真跑：indent=None 紧凑格式 + 原子替换。"""
    from core import portable as pt
    target = tmp_path / "台账.json"
    monkeypatch.setattr(pt, "_share_ledger_path", lambda: str(target))
    assert pt._ledger_write(["/x/bin"]) is True
    assert json.loads(target.read_text(encoding="utf-8"))["added"] == ["/x/bin"]
    assert not (tmp_path / "台账.json.tmp").exists()


def test_task_fingerprint_save_is_atomic(tmp_path, monkeypatch):
    """指纹库真跑（原实现吞异常，静默失败会让"相似任务建议"永不触发）。"""
    from services import task_fingerprint as tf
    target = tmp_path / "任务指纹.json"
    monkeypatch.setattr(tf, "_store_path", lambda: str(target))
    tf._save({"abc": {"n": 1}})
    assert json.loads(target.read_text(encoding="utf-8"))["abc"]["n"] == 1
    assert not (tmp_path / "任务指纹.json.tmp").exists()


def test_version_store_save_is_atomic(tmp_path, monkeypatch):
    """版本库真跑：旧实现裸 open("w") 截断即丢全部版本记录。"""
    from services import version_store as vs
    target = tmp_path / "versions.json"
    monkeypatch.setattr(vs, "_db_path", lambda: str(target))
    vs._save([{"version": "1.0.789"}])
    assert json.loads(target.read_text(encoding="utf-8"))[0]["version"] == "1.0.789"
    assert not (tmp_path / "versions.json.tmp").exists()


def test_memory_append_writes_lf_and_no_tmp(tmp_path, monkeypatch):
    """记忆文件真跑：LF 行尾 + 无残留（记忆文件被逐行解析做去重）。"""
    from services import memory_ops as mo
    target = tmp_path / "MEMORY.md"
    monkeypatch.setattr(mo, "memory_path", lambda: str(target))
    monkeypatch.setattr(mo, "_migrate_legacy", lambda root: None, raising=False)
    mo._append_memory("测试记忆内容")

    raw = target.read_bytes()
    assert b"\r\n" not in raw, "记忆文件必须是 LF 行尾"
    assert "测试记忆内容" in raw.decode("utf-8")
    assert not (tmp_path / "MEMORY.md.tmp").exists()


def test_memory_delete_line_route_writes_lf_and_no_tmp(app_client, tmp_path, monkeypatch):
    """`POST /memory/delete_line` 真跑（v1.0.789 收敛点，diff-cover 曾标此行未覆盖）。

    锁三件事：① 删行按「非空行序号」映射正确；② 写回是 LF 行尾（newline="\\n"
    透传没被吃掉——CRLF 会让下次逐行去重失配）；③ 中间文件不残留。
    """
    client, _cfg = app_client
    from services import memory_ops as mo
    target = tmp_path / "MEMORY.md"
    # 含空行的真实形态：非空行序号 0/1/2 对应实际行 0/2/4
    target.write_text("- 一\n\n- 二\n\n- 三\n", encoding="utf-8")
    monkeypatch.setattr(mo, "memory_path", lambda: str(target))

    r = client.post("/api/memory/delete_line", json={"idx": 1})   # 删「- 二」
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] is True and body["remaining"] == 2, body

    raw = target.read_bytes()
    assert b"\r\n" not in raw, "写回必须是 LF 行尾（newline='\\n' 未被透传）"
    text = raw.decode("utf-8")
    assert "- 一" in text and "- 三" in text and "- 二" not in text
    assert not (tmp_path / "MEMORY.md.tmp").exists()


def test_memory_delete_line_rejects_out_of_range(app_client, tmp_path, monkeypatch):
    """越界序号必须 400，且**不碰文件**（防误删/写坏）。"""
    client, _cfg = app_client
    from services import memory_ops as mo
    target = tmp_path / "MEMORY.md"
    original = "- 一\n- 二\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(mo, "memory_path", lambda: str(target))

    r = client.post("/api/memory/delete_line", json={"idx": 99})
    assert r.status_code == 400, r.data
    assert target.read_text(encoding="utf-8") == original, "越界时不得改动文件"
