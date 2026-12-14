# -*- coding: utf-8 -*-
"""tests/unit/test_pc_run_argv_encoded_scan.py — pc_run_argv 编码载荷扫描行为锁（v1.0.799，P0-3）。

修复前的缺口：pc_run_argv 只把 display 明文（base64 密文）过 check_command，
``-enc``/``-EncodedCommand`` 的载荷对黑名单不可见——shell=False 挡的是 shell
元字符，挡不住目标程序自己解码。pc_run 早在 v1.0.373/588/660 就做了
"先解码再扫"，本锁把两条通道钉在 _scan_cmd_variants 单源上：
  · argv ["powershell","-enc",base64(黑名单命令)] → block；
  · 开关与载荷顺序任意（["-enc",payload,"powershell"]）→ block（不依赖 argv[0]）；
  · 缩写开关（-e/-enc/-encodedcommand）→ block；
  · 载荷内再包一层 base64（双重/三重嵌套）→ block（pc_run 原有 3 层能力回归）；
  · 良性 argv 放行并原样抵达执行器；
  · command_mode=ask 命中危险变体 → 走一次性令牌审批（不发明新处置）；
  · 解码失败 → fail-closed 转人工审批，绝不执行；
  · pc_run 回归：shell 字符串里的 -EncodedCommand 黑名单载荷仍被拦。

边界说明：调用对象是「扫描/判定」层——block/ask 断言真调 pc_run_argv/pc_run，
但 subprocess.Popen 已换成 recorder（不真正起进程）；放行断言到 (假) 执行器为止。
"""
import base64
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import security_ops as SO  # noqa: E402
from agent_tools import os_ops as OO  # noqa: E402


class _EOF:
    """立即 EOF 的假管道（readline 直接返回空）。"""

    def readline(self):
        return b""


class _FakeProc:
    # v1.0.800（P1-6③④）：pc_run 执行层改轮询读（p.pid/p.poll()/管道 readline），假进程随之补齐
    returncode = 0
    pid = 424242

    def __init__(self, *a, **k):
        self.stdout = _EOF()
        self.stderr = _EOF()

    def communicate(self, timeout=None):
        return b"", b""

    def poll(self):
        return self.returncode

    def kill(self):
        pass


@pytest.fixture
def spawned(monkeypatch):
    """把全进程 Popen 换成 recorder：任何真实执行都不可能发生；审计写内存。
    （与 tests/contract/test_contract_cmd_escape.py 的 spawned 同口径。）"""
    calls = []

    def _rec(*a, **k):
        calls.append((a, k))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", _rec)
    monkeypatch.setattr(SO, "audit", lambda *a, **k: None)
    with SO._lock:
        SO._grants.clear()
        SO._pending.clear()
    return calls


def _b64(text):
    return base64.b64encode(text.encode("utf-16-le")).decode("ascii")


# 确定在 security_ops._BUILTIN_DANGEROUS 内的词（\breg\s+(delete|add|import)\b）
_PAYLOAD = "reg delete HKLM\\Software\\Test /f"


# ============================================================ 单源扫描函数
class TestScanCmdVariants:
    def test_variants_contain_originals_and_decoded_payload(self):
        b = _b64(_PAYLOAD)
        variants, failed = OO._scan_cmd_variants(["powershell", "-enc", b])
        assert failed is None
        assert "powershell" in variants, "原文本必须始终在扫描集里"
        assert b in variants, "密文原文也要在扫描集里（只扫解码层会漏）"
        assert any(_PAYLOAD in v for v in variants), "解码后的载荷必须进扫描集"

    def test_variants_benign_tokens_have_no_decode(self):
        variants, failed = OO._scan_cmd_variants(["notepad", "C:\\temp\\x.txt"])
        assert failed is None
        assert variants == ["notepad", "C:\\temp\\x.txt"]

    def test_decode_failure_returns_fail_marker(self, monkeypatch):
        def _boom(*a, **k):
            raise ValueError("corrupted payload")
        monkeypatch.setattr(base64, "b64decode", _boom)
        variants, failed = OO._scan_cmd_variants(["powershell", "-enc", _b64(_PAYLOAD)])
        assert failed is not None, "解码失败必须返回问题载荷（fail-closed 凭据）"
        assert variants, "已产出的变体仍要返回给调用方留痕"


# ============================================================ pc_run_argv 通道
class TestPcRunArgvEncodedScan:
    def test_encoded_payload_blocked(self, spawned):
        """P0-3 主攻击面：argv 里 -enc 后跟 base64 黑名单命令 → block，执行器零调用。"""
        r = OO.pc_run_argv(["powershell", "-enc", _b64(_PAYLOAD)])
        assert r.get("ok") is not True, r
        assert "已拦截" in r.get("error", ""), r
        assert not spawned, "闸门没拦住，命令已抵达执行器"

    def test_switch_and_payload_order_not_position_dependent(self, spawned):
        """解码判定不能依赖 argv[0]：开关在前、载荷在后、解释器垫底也拦得住。"""
        r = OO.pc_run_argv(["-enc", _b64(_PAYLOAD), "powershell"])
        assert r.get("ok") is not True, r
        assert "已拦截" in r.get("error", ""), r
        assert not spawned

    @pytest.mark.parametrize("switch", ["-enc", "-e", "-encodedcommand"])
    def test_abbreviated_switches_all_scanned(self, spawned, switch):
        r = OO.pc_run_argv(["powershell", switch, _b64(_PAYLOAD)])
        assert r.get("ok") is not True, (switch, r)
        assert "已拦截" in r.get("error", ""), (switch, r)
        assert not spawned

    def test_nested_encoded_payload_blocked(self, spawned):
        """载荷里再包一层 base64（双重嵌套）：逐层解码后黑名单仍看得到。"""
        inner = _b64(_PAYLOAD)
        mid = _b64("powershell -enc " + inner)
        r = OO.pc_run_argv(["powershell", "-enc", mid])
        assert r.get("ok") is not True, r
        assert "已拦截" in r.get("error", ""), r
        assert not spawned

    def test_ask_mode_hits_approval_token_path(self, spawned):
        """command_mode=ask：命中危险变体走既有的一次性令牌审批，不发明新处置。"""
        cfg = {"security": {"command_mode": "ask"}}
        r = OO.pc_run_argv(["powershell", "-enc", _b64(_PAYLOAD)], cfg=cfg)
        assert r.get("__approval_needed__") is True, r
        assert r.get("hash"), "审批请求必须带可消费的 hash"
        assert not spawned

    def test_decode_failure_fails_closed(self, spawned, monkeypatch):
        """EncodedCommand 无法解码 → 转人工审批，绝不执行（fail-closed）。"""
        def _boom(*a, **k):
            raise ValueError("corrupted payload")
        monkeypatch.setattr(base64, "b64decode", _boom)
        r = OO.pc_run_argv(["powershell", "-enc", _b64(_PAYLOAD)])
        assert r.get("__approval_needed__") is True, r
        assert not spawned

    def test_benign_argv_reaches_executor(self, spawned):
        """阳性对照：良性 argv 放行，且参数原样（未改写）以 shell=False 抵达执行器。"""
        r = OO.pc_run_argv(["notepad", "C:\\temp\\x.txt"])
        assert r.get("ok") is True, r
        assert len(spawned) == 1, "良性命令没抵达执行器（闸门拦过头）"
        assert list(spawned[0][0][0]) == ["notepad", "C:\\temp\\x.txt"], "argv 被改写了"
        assert spawned[0][1].get("shell") is False


# ============================================================ pc_run 回归
class TestPcRunRegression:
    def test_shell_encoded_payload_still_blocked(self, spawned):
        """pc_run 既有行为零回归：shell 字符串里的 -EncodedCommand 黑名单载荷仍被拦。"""
        r = OO.pc_run("powershell -enc %s" % _b64(_PAYLOAD))
        assert r.get("ok") is not True, r
        assert not spawned

    def test_shell_nested_three_layers_still_blocked(self, spawned):
        """三重嵌套（最多 3 层解码）仍是 pc_run 的既有能力，抽函数后不得退化。"""
        c3 = _b64(_PAYLOAD)
        c2 = _b64("powershell -enc " + c3)
        c1 = _b64("powershell -enc " + c2)
        r = OO.pc_run("powershell -enc " + c1)
        assert r.get("ok") is not True, r
        assert not spawned

    def test_shell_benign_still_reaches_executor(self, spawned):
        """pc_run 良性命令仍放行（闸门拦过头的反向锁）。"""
        r = OO.pc_run("echo fisheep-ok")
        assert r.get("ok") is True, r
        assert len(spawned) == 1
