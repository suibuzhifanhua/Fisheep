# -*- coding: utf-8 -*-
"""tests/unit/test_config_store_lock_split.py — P2-16 行为锁（v1.0.800）。

core/config_store.py update_config 锁范围最小化（CAS 读改写）：
  · 锁外慢回调不堵全局——A 的 mutate 卡住时，load_config 与另一线程的
    update_config 都必须在毫秒级完成（旧实现全程持锁，只有 5s 超时降级兜底，
    08:30 事故的形态就是锁内秒级阻塞）；
  · 两个慢写者并发读-改-写 → 无死锁、无丢写（CAS 指纹失配重试一次，
    后提交者在最新内容上重放 mutate）；
  · CAS 两次失配 → fail-closed：返回 False、零写盘、留痕日志
    （绝不盲目覆盖更新鲜的配置）；
  · 回调抛异常 → False 且不写盘（半成品不得落盘）；
  · mutate 返回 False（无变更）→ True 且不写盘；
  · 顺序两次更新各自落盘（回归锁：重构不得破坏原读-改-写事务语义）。

并发口径（与生产代码 docstring 同文）：两写者之间最后写者胜；delta 合并型
mutate 重试时在最新内容上重合并、不丢键。
"""
import json
import os
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import core.config_store as cs  # noqa: E402


@pytest.fixture
def cfgfile(tmp_path, monkeypatch):
    """config_path 改道 tmp + 进程内缓存复位（用例间隔离）。"""
    p = str(tmp_path / "config.json")
    monkeypatch.setattr(cs, "config_path", lambda: p)
    cs._CFG_CACHE["cfg"] = None
    cs._CFG_CACHE["stamp"] = None
    yield p
    cs._CFG_CACHE["cfg"] = None
    cs._CFG_CACHE["stamp"] = None


def _disk(p):
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ---------- 核心：锁外慢回调不堵读者/写者 ----------

def test_slow_callback_does_not_block_others(cfgfile):
    """A 的 mutate 被事件门卡住（模拟 DPAPI/慢回调秒级阻塞）：
    ① load_config 必须毫秒级返回（锁已空，不再排队）；
    ② B 的 update_config 不得等 A 释放（旧实现 B 会在锁上睡满 A 的阻塞时长）；
    ③ 静默后两个键都在盘上（无丢写，B 先提交、A CAS 失配重试后补上）。"""
    started = threading.Event()
    released = threading.Event()
    res_a, b_res = [], []
    b_t = []

    def mutate_a(c):
        started.set()
        assert released.wait(5), "A 未被释放（测试超时）"
        c["key_a"] = 1
        return True

    def run_a():
        res_a.append(cs.update_config(mutate_a))

    def mutate_b(c):
        c["key_b"] = 2
        return True

    def run_b():
        b_t.append(time.time())
        b_res.append(cs.update_config(mutate_b))
        b_t.append(time.time())

    ta = threading.Thread(target=run_a)
    ta.start()
    assert started.wait(5), "A 未进入 mutate（异常挂起？）"

    # ① A 在 mutate（锁外）期间，读路径必须毫秒级返回
    t0 = time.time()
    got = cs.load_config()
    t_load = time.time() - t0
    assert isinstance(got, dict), "load_config 必须返回配置 dict"
    assert t_load < 0.3, "A 的慢回调不得堵住 load_config（锁范围未最小化）：%.2fs" % t_load

    # ② B 快写：旧实现里 B 会在 _config_lock 上等 A 释放（≥0.4s）
    tb = threading.Thread(target=run_b)
    tb.start()
    time.sleep(0.4)   # 固定阻塞窗口：旧实现 B 至少要睡到这里
    released.set()
    ta.join(10)
    tb.join(10)
    assert not ta.is_alive() and not tb.is_alive(), "并发读改写挂起（死锁/长阻塞）"
    assert res_a == [True] and b_res == [True], (res_a, b_res)
    b_elapsed = b_t[1] - b_t[0]
    assert b_elapsed < 0.3, "B 被 A 的慢回调阻塞（锁范围未最小化）：%.2fs" % b_elapsed

    # ③ 无丢写：最后写者胜 + CAS 重试重放，两个键都必须落盘
    disk = _disk(cfgfile)
    assert disk.get("key_a") == 1 and disk.get("key_b") == 2, "丢写：%r" % (
        {k: disk.get(k) for k in ("key_a", "key_b")},)


def test_two_slow_writers_no_lost_write(cfgfile):
    """两线程同时读-改-写（回调各卡 0.3s）→ 无死锁、无丢写、都返回 True。
    后提交者 CAS 指纹失配 → 重试 → 在最新内容上重放 mutate。"""
    res = {}

    def run(name, key, val):
        def m(c):
            time.sleep(0.3)
            c[key] = val
            return True
        res[name] = cs.update_config(m)

    ta = threading.Thread(target=run, args=("a", "key_a", 1))
    tb = threading.Thread(target=run, args=("b", "key_b", 2))
    ta.start()
    tb.start()
    ta.join(10)
    tb.join(10)
    assert not ta.is_alive() and not tb.is_alive(), "双写者挂起（死锁）"
    assert res.get("a") is True and res.get("b") is True, "CAS 重试后两者都应成功：%r" % res
    disk = _disk(cfgfile)
    assert disk.get("key_a") == 1 and disk.get("key_b") == 2, "丢写：%r" % (
        {k: disk.get(k) for k in ("key_a", "key_b")},)


# ---------- fail-closed：指纹持续失配 ----------

def test_cas_double_mismatch_fail_closed(cfgfile, monkeypatch):
    """指纹每次调用都变（模拟持续并发写）→ 重试一次后放弃：False + 零写盘 + 留痕。"""
    import itertools
    n = itertools.count()

    def fake_stamp(p):
        return (next(n), -1)

    monkeypatch.setattr(cs, "_cfg_stamp", fake_stamp)
    logs = []
    monkeypatch.setattr(cs, "log_event", lambda m: logs.append(m))
    r = cs.update_config(lambda c: (c.update({"k": 1}), True)[1])
    assert r is False, "两次失配必须 fail-closed（返回 False）"
    assert "k" not in _disk(cfgfile), "fail-closed 不得写盘（绝不盲目覆盖更新鲜的配置）"
    assert any("两次失配" in m for m in logs), "fail-closed 必须留痕：%r" % logs


# ---------- 异常/无变更分支 ----------

def test_mutate_exception_aborts_save(cfgfile, monkeypatch):
    logs = []
    monkeypatch.setattr(cs, "log_event", lambda m: logs.append(m))

    def bad(c):
        raise RuntimeError("boom")

    assert cs.update_config(bad) is False, "回调抛异常必须返回 False"
    assert "k" not in _disk(cfgfile) and _disk(cfgfile) == {}, "回调抛异常不得写盘"
    assert any("事务修改失败" in m for m in logs), "异常必须留痕：%r" % logs


def test_mutate_noop_skips_write(cfgfile):
    def m(c):
        return False

    assert cs.update_config(m) is True, "无变更视为事务成功（True）"
    assert _disk(cfgfile) == {}, "无变更不得写盘"


# ---------- 回归锁：顺序事务语义不破坏 ----------

def test_sequential_updates_both_land(cfgfile):
    def m1(c):
        c["seq_a"] = 1
        return True

    def m2(c):
        c["seq_b"] = 2
        return True

    assert cs.update_config(m1) is True
    assert cs.update_config(m2) is True
    disk = _disk(cfgfile)
    assert disk.get("seq_a") == 1 and disk.get("seq_b") == 2, (
        "第二次更新不得覆盖第一次的键：%r" % {k: disk.get(k) for k in ("seq_a", "seq_b")})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
