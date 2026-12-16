# -*- coding: utf-8 -*-
"""v1.0.799（P0-4a 修空转判据）行为锁：sunset 复核「过期」判据真的会红。

背景：check_shell_channel_policy 原先只判 review_version **非空**——非空即过、
永不过期，D1/D2/D3 复核逾期 32 版（v1.0.767 → v1.0.799）无人触发。本批把判据
修成**带宽限的过期判定**（口径钉定）：build.py 每次打包 patch+1（日均约 7 版），
严格「当前版 > review_version」会每 build 恒红、最终被绕过失效；故以
G.REVIEW_GRACE=10 版（约 1.5 天新鲜度）为宽限窗——
**当前版 - review_version > 10 → 拦截**。并立两道锁：

  1) 合成 policy（tmp 基座注入，不碰真实源码树）：
     · review_version 落后超宽限（32 版）→ 门禁必红，且消息列出过期字段与
       两个版本号（指向 docs/deferred.md 复核条目）；
     · review_version 恰在宽限内（≤10 版）或等于当前版本 → 门禁过
       （判据不是恒红，是「逾期超窗才红」；宽限边界 10/11 版一并锁死）。
  2) 活检查（主线程真实复核到 1.0.799 后转绿）：
     真实 docs/deferred.md 里**状态为「保留」**的条目才参与判定——「已闭环」
     条目的复核版本是历史记录，无待办复核，豁免（sunset 防的是「保留项沉积」）。
     保留条目逐项用同一宽限（Gates.REVIEW_GRACE）对当前版本；若还有红，
     报 team-lead，**不得**为变绿去改 deferred.md 或 security_ops.py 的版本号。
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from buildlib import gates as G        # noqa: E402
from buildlib import versioning        # noqa: E402

POLICY_FILES = (
    "security_ops.py",
    "agent_tools/os_ops.py",
    "agent_tools/registry.py",
    "docs/deferred.md",
)


def _read(rel):
    with io.open(os.path.join(ROOT, *rel.split("/")), encoding="utf-8") as f:
        return f.read()


def _fake_base(tmp_path, overrides=None):
    """把真实 4 个文件复制进临时基座，按需改写（与 test_shell_channel_policy 同口径）。"""
    overrides = overrides or {}
    for rel in POLICY_FILES:
        text = _read(rel)
        if rel in overrides:
            text = overrides[rel](text)
        dest = os.path.join(str(tmp_path), *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with io.open(dest, "w", encoding="utf-8") as f:
            f.write(text)
    return str(tmp_path)


def _set_review_version(text, new):
    """替换 security_ops.py 里 SHELL_CHANNEL_POLICY 的 review_version 值（其余不动）。"""
    return re.sub(r'("review_version"\s*:\s*")[^"]*"',
                  lambda m: m.group(1) + new + '"', text, count=1)


class TestSyntheticPolicy:
    """合成 policy：超窗必红 / 宽限内必过 / 边界 10|11 锁死——判据本身的行为锁。"""

    def _behind(self, n):
        """当前版本倒退 n 个构建号的版本串。"""
        a, b, c = (int(x) for x in versioning.current_version().split("."))
        return "%d.%d.%d" % (a, b, max(0, c - n))

    def test_stale_review_version_blocks(self, tmp_path):
        """落后 32 版（远超宽限）→ 必红，且消息点名过期字段与两个版本号。"""
        old, cur = self._behind(32), versioning.current_version()
        base = _fake_base(tmp_path, {
            "security_ops.py": lambda t: _set_review_version(t, old),
        })
        assert G.check_shell_channel_policy(base) != 0, \
            "review_version 超窗（32 版 > 宽限 10 版）必须拦截（非空即过 = 空转）"
        assert cur, "当前版本读取失败"

    def test_within_grace_passes(self, tmp_path):
        """恰落后宽限窗（10 版）→ 不得误拦（判据是「超窗才红」，不是恒红）。"""
        v = self._behind(G.REVIEW_GRACE)
        base = _fake_base(tmp_path, {
            "security_ops.py": lambda t: _set_review_version(t, v),
        })
        assert G.check_shell_channel_policy(base) == 0, \
            "review_version 落后恰 %d 版（=宽限）不得拦截" % G.REVIEW_GRACE

    def test_just_over_grace_blocks(self, tmp_path):
        """超窗 1 版（11 版）→ 必红——宽限边界锁死。"""
        v = self._behind(G.REVIEW_GRACE + 1)
        base = _fake_base(tmp_path, {
            "security_ops.py": lambda t: _set_review_version(t, v),
        })
        assert G.check_shell_channel_policy(base) != 0, \
            "review_version 落后 %d 版（=宽限+1）必须拦截" % (G.REVIEW_GRACE + 1)

    def test_current_review_version_passes(self, tmp_path):
        cur = versioning.current_version()
        base = _fake_base(tmp_path, {
            "security_ops.py": lambda t: _set_review_version(t, cur),
        })
        assert G.check_shell_channel_policy(base) == 0, \
            "review_version 等于当前版本不得误拦（判据是「超窗才红」，不是恒红）"

    def test_stale_message_names_field_and_both_versions(self, tmp_path, capsys):
        old = self._behind(32)
        cur = versioning.current_version()
        base = _fake_base(tmp_path, {
            "security_ops.py": lambda t: _set_review_version(t, old),
        })
        assert G.check_shell_channel_policy(base) != 0
        out = capsys.readouterr().out
        assert "review_version" in out, "消息必须点名过期的字段：\n" + out
        assert old in out and cur in out, "消息必须列出两个版本号（%s / %s）：\n" % (old, cur) + out
        assert "deferred.md" in out, "消息必须指向 docs/deferred.md 复核条目：\n" + out

    def test_review_version_stale_predicate(self):
        # 判据返回 (是否过期, 当前版本串)——宽限语义与各档一并锁住
        cur = versioning.current_version()
        stale, _cur0 = G.review_version_stale(self._behind(32))
        assert stale is True, "落后 32 版必须判过期"
        ok, cur1 = G.review_version_stale(cur)
        assert ok is False and cur1 == cur, "等于当前版本不得判过期"
        ok2, _cur2 = G.review_version_stale(self._behind(G.REVIEW_GRACE))
        assert ok2 is False, "落后恰宽限（10 版）不得判过期"
        ok3, _cur3 = G.review_version_stale(self._behind(G.REVIEW_GRACE + 1))
        assert ok3 is True, "落后宽限+1（11 版）必须判过期"


class TestLiveDeferredReview:
    """活检查：保留中条目的复核版本必须不超宽限窗（与门禁同一判据）。

    只查**状态为「保留」**的条目——「已闭环」条目的复核版本是历史记录，
    无待办复核，豁免（sunset 防的是「保留项沉积」，闭环项无存续决定可复核）。
    保留条目用与门禁同一宽限（G.REVIEW_GRACE）对当前版本；主线程正在把
    D1/D2/D3 真实复核到 1.0.799，届时本条转绿。若仍有红：报 team-lead，
    不得为变绿去改 deferred.md / security_ops.py 的版本号。
    """

    def test_every_active_deferred_review_version_is_current(self):
        txt = _read("docs/deferred.md")
        cur_s = versioning.current_version()
        cur = G._version_tuple(cur_s)
        assert cur, "当前版本解析失败：%r" % cur_s
        sections = [c for c in re.split(r"(?=^## D[0-9]+)", txt, flags=re.M)
                    if c.startswith("## D")]
        assert sections, "deferred.md 未解析出任何 D 条目"
        expired = []
        for sec in sections:
            head = sec.splitlines()[0]
            m = re.search(r"^\|\s*状态\s*\|\s*(.+?)\s*\|", sec, re.M)
            if not m or "保留" not in m.group(1):
                continue   # 已闭环 / 无状态行：无待办复核
            m = re.search(r"\|\s*复核版本\s*\|\s*v?(\d+\.\d+\.\d+)\s*\|", sec)
            if not m:
                expired.append("%s（缺复核版本行）" % head)
                continue
            v = G._version_tuple(m.group(1))
            assert v, "%s 复核版本 %r 解析失败" % (head, m.group(1))
            if v[:2] != cur[:2] or cur[2] - v[2] > G.REVIEW_GRACE:
                expired.append("%s（复核版本 %s 落后当前 %s 超宽限 %d 版）"
                              % (head, m.group(1), cur_s, G.REVIEW_GRACE))
        assert not expired, (
            "复核逾期未做（超宽限 %d 版）——主线程完成真实复核并递增「复核版本」/"
            "review_version 后本条转绿（不得只改版本号不做复核）："
            % G.REVIEW_GRACE + "；".join(expired))
