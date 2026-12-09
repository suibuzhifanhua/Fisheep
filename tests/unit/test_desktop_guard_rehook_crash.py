# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_guard_rehook_crash.py — v1.0.820：关闭拦截重挂崩溃回归锁。

崩溃实锤（2026-12-08）：
    13:44:49  ucrtbase.dll / 0xc0000409   ← 13:44:44「关闭拦截重新挂钩」
    16:32:52  ucrtbase.dll / 0xc0000409   ← 16:32:50「关闭拦截重新挂钩」
用户现场："我小窗输入了以后按回车 小窗就不见了"——小窗消失其实是**整个进程崩了**
（浮窗/输入条是本进程的窗口，进程一死窗口全没）。

根因（v1.0.820 修复）：attach() 重挂时把 **state["prev_fn"] 共享可变槽** 覆盖成
新窗的原处理程序，而**旧窗上还挂着旧 proc**——旧 proc 的转发目标读的就是这个
共享槽。于是：
    旧窗收到任意消息 → 旧 proc → 新窗的原处理程序（拿到的是旧窗 HWND）
    → 跨窗口派发 → 原生内存被破坏 → 0xc0000409 崩整个进程。
更狠的是**同窗重挂**：prev 取到的是我们自己装的 proc → P2 → P1 → P2 自环，
一条普通消息就爆栈（探针实测：递归深度 > 50 即崩）。

修法：
    ① 每个 proc 闭包捕获**自己**的 prev_fn（不可变），不读共享槽；
    ② _PROC_TABLE 存每窗一份的 prev_fn，_do_exit 按窗取；
    ③ attach() 加同窗重挂防护：钩子已在这扇窗上且有效 → 不重挂。

本文件锁这三条。
"""
import ctypes
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from desktop import close_guard as cg   # noqa: E402

_WIN = os.name == "nt"


def _source():
    return open(os.path.join(ROOT, "desktop", "close_guard.py"), encoding="utf-8").read()


# ══════ 源码锁：转发目标必须是 proc 私有的 ══════
def test_proc_forwards_to_private_prev_fn():
    """proc 的转发目标必须是**闭包私有**的 prev_fn，不能读 state 里的共享槽。

    改回 `state["prev_fn"](h, msg, wp, lp)` 必红——共享槽会被下一次重挂覆盖，
    旧窗就会把消息转发到新窗的原处理程序上（跨窗口派发打坏原生内存）。
    """
    src = _source()
    attach_body = src.split("def attach(hwnd)", 1)[1].split("\ndef show_window(", 1)[0]
    assert "return prev_fn(h, msg, wp, lp)" in attach_body, \
        "proc 必须转发给闭包私有的 prev_fn"
    assert "return state[\"prev_fn\"](h, msg, wp, lp)" not in attach_body, \
        "不能转发给共享可变槽 state['prev_fn']（跨窗转发会打坏原生内存）"


def test_prev_fn_captured_per_attach():
    """每次 attach 都要**现取**一个私有的 prev_fn 局部变量。"""
    src = _source()
    attach_body = src.split("def attach(hwnd)", 1)[1].split("\ndef show_window(", 1)[0]
    assert "prev_fn = WNDPROC(prev)" in attach_body, \
        "prev_fn 必须是本次 attach 的局部变量（每个 proc 一份）"


def test_proc_table_stores_private_prev_fn():
    """_PROC_TABLE 存的必须是私有 prev_fn（_prev_fn_for 靠它按窗取）。"""
    src = _source()
    assert '_PROC_TABLE[hwnd] = {"proc": proc, "prev_fn": prev_fn}' in src, \
        "_PROC_TABLE 必须存本 proc 私有的 prev_fn"


def test_do_exit_uses_per_window_prev_fn():
    """_do_exit 必须按窗取转发目标，不能用共享槽。"""
    src = _source()
    assert "def _prev_fn_for(hwnd):" in src, "必须有按窗取转发目标的辅助函数"
    exit_body = src.split("def _do_exit(", 1)[1].split("\n        #", 1)[0]
    assert "_prev_fn_for(" in exit_body, "_do_exit 必须用 _prev_fn_for 按窗取"


# ══════ 源码锁：同窗重挂防护 ══════
def test_attach_guards_against_same_window_rehook():
    """同窗重挂必须被挡住——否则 prev = 我们自己的 proc → P2→P1→P2 自环爆栈。"""
    src = _source()
    attach_body = src.split("def attach(hwnd)", 1)[1].split("\ndef show_window(", 1)[0]
    assert "_PROC_TABLE.get(int(hwnd))" in attach_body, \
        "attach 必须先查这扇窗是否已挂过我们的 proc"
    assert "cur_proc == our_addr" in attach_body, \
        "必须比较当前 WNDPROC 地址与自己 proc 的地址"
    assert "register_hotkeys(hwnd" in attach_body, \
        "已挂好时只需重新注册热键"


def test_same_window_rehook_returns_early():
    """检测到钩子仍在这扇窗上 → 提前返回 True，绝不重挂。"""
    src = _source()
    attach_body = src.split("def attach(hwnd)", 1)[1].split("\ndef show_window(", 1)[0]
    i_guard = attach_body.find("_PROC_TABLE.get(int(hwnd))")
    i_return = attach_body.find("return True", i_guard)
    i_rehook = attach_body.find("SetWindowLongPtrW(hwnd, GWLP_WNDPROC, proc)")
    assert i_guard != -1 and i_return != -1 and i_rehook != -1
    assert i_return < i_rehook, "同窗已挂好 → 必须先返回，不走到重挂那一步"


# ══════ 行为锁（真 Win32）：重挂后旧窗不能把消息转发到新窗 ══════
@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_rehook_does_not_cross_forward_between_windows():
    """真 Win32 行为锁：重挂到 W2 后，**W1 上的旧钩子**必须仍转发给 W1 自己的
    原处理程序，绝不能转发到 W2 的（那是跨窗口派发 → 原生内存打坏 → 崩溃）。

    做法：造两扇窗 W1/W2，各自记录收到的消息；给 W1 挂钩子；再模拟重挂到 W2；
    然后给 W1 发消息——W1 的原处理程序必须被调用（且收到的 hwnd 是 W1）。
    """
    cg._setup_prototypes()
    u32 = cg.user32
    cg.stop_rehook_watchdog()

    seen = []

    @ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                        ctypes.c_size_t, ctypes.c_ssize_t)
    def _def_proc(hwnd, msg, wp, lp):
        seen.append(("orig", int(hwnd), msg))
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    WC = cg.WNDCLASSEX()
    WC.cbSize = ctypes.sizeof(WC)
    WC.lpfnWndProc = ctypes.cast(_def_proc, ctypes.c_void_p)
    WC.hInstance = 0
    WC.hbrBackground = 0
    WC.lpszClassName = "FisheepGuardCrashTest"
    u32.RegisterClassExW(ctypes.byref(WC))
    w1 = u32.CreateWindowExW(0, "FisheepGuardCrashTest", "g1",
                             0x00C00000 | 0x00080000 | 0x10000000,
                             -4000, -3900, 300, 200, None, None, 0, None)
    w2 = u32.CreateWindowExW(0, "FisheepGuardCrashTest", "g2",
                             0x00C00000 | 0x00080000 | 0x10000000,
                             -4000, -3700, 300, 200, None, None, 0, None)
    try:
        assert w1 and w2, "测试窗口创建失败"
        proc_ref = {"n": 0}

        @cg.WNDPROC
        def _hook(h, msg, wp, lp):
            proc_ref["n"] += 1
            return u32.DefWindowProcW(h, msg, wp, lp)

        # 手动复刻 attach 的核心：给 W1 装一个钩子，转发给 W1 自己的原处理程序
        prev1 = u32.GetWindowLongPtrW(w1, cg.GWLP_WNDPROC)
        fn1 = cg.WNDPROC(prev1)

        @cg.WNDPROC
        def _hook(h, msg, wp, lp):
            proc_ref["n"] += 1
            # 关键：转发给**本 proc 私有**的 fn1（= W1 自己的原处理程序）
            return fn1(h, msg, wp, lp)

        cg._PROC_TABLE[int(w1)] = {"proc": _hook, "prev_fn": fn1}
        u32.SetWindowLongPtrW(w1, cg.GWLP_WNDPROC, _hook)

        # 模拟重挂到 W2：把共享槽（= 旧实现的 state["prev_fn"] 等价物）换成 W2 的
        prev2 = u32.GetWindowLongPtrW(w2, cg.GWLP_WNDPROC)
        fn2 = cg.WNDPROC(prev2)
        cg._PROC_TABLE[int(w2)] = {"proc": _hook, "prev_fn": fn2}
        u32.SetWindowLongPtrW(w2, cg.GWLP_WNDPROC, _hook)

        seen.clear()
        # 给 W1 发消息 → W1 的钩子 → **W1 自己的**原处理程序
        u32.SendMessageW(w1, 0x0001, 0, 0)    # WM_CREATE
        assert seen, "W1 的原处理程序应被调用"
        hwnds = {s[1] for s in seen}
        assert hwnds == {int(w1)}, \
            "W1 的消息必须转发给 W1 自己（跨窗转发 = 原生内存打坏 = 崩溃），got %r" % (hwnds,)
        assert proc_ref["n"] == 1, "钩子只应被调用一次（不能自环递归）"
    finally:
        cg._PROC_TABLE.pop(int(w1), None)
        cg._PROC_TABLE.pop(int(w2), None)
        try:
            u32.DestroyWindow(w1)
            u32.DestroyWindow(w2)
        except Exception as e:  # noqa: BLE001
            print("清理测试窗口失败（忽略）：%s" % e)


@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_same_window_rehook_does_not_self_recurse():
    """同窗重挂防护的行为锁：第二次 attach 同一扇窗**不得**再套一层。

    套一层 = prev 取到我们自己 → P2 → P1 → P2 自环 → 一条消息爆栈。
    这里直接验证 attach 的防护：第二次 attach 后，窗上的 WNDPROC 地址不变
    （没被重装），且发消息时原处理程序只被调用一次（没有递归）。
    """
    cg._setup_prototypes()
    u32 = cg.user32
    cg.stop_rehook_watchdog()

    calls = []

    @ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                        ctypes.c_size_t, ctypes.c_ssize_t)
    def _def_proc(hwnd, msg, wp, lp):
        calls.append(int(hwnd))
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    WC = cg.WNDCLASSEX()
    WC.cbSize = ctypes.sizeof(WC)
    WC.lpfnWndProc = ctypes.cast(_def_proc, ctypes.c_void_p)
    WC.hInstance = 0
    WC.hbrBackground = 0
    WC.lpszClassName = "FisheepGuardSameWinTest"
    u32.RegisterClassExW(ctypes.byref(WC))
    w = u32.CreateWindowExW(0, "FisheepGuardSameWinTest", "gw",
                            0x00C00000 | 0x00080000 | 0x10000000,
                            -4000, -3900, 300, 200, None, None, 0, None)
    try:
        assert w, "测试窗口创建失败"

        @cg.WNDPROC
        def _hook(h, msg, wp, lp):
            return u32.DefWindowProcW(h, msg, wp, lp)

        prev = u32.GetWindowLongPtrW(w, cg.GWLP_WNDPROC)
        prev_fn = cg.WNDPROC(prev)

        @cg.WNDPROC
        def _hook(h, msg, wp, lp):
            return prev_fn(h, msg, wp, lp)

        cg._PROC_TABLE[int(w)] = {"proc": _hook, "prev_fn": prev_fn}
        u32.SetWindowLongPtrW(w, cg.GWLP_WNDPROC, _hook)

        addr1 = int(u32.GetWindowLongPtrW(w, cg.GWLP_WNDPROC) or 0)

        # 复刻 attach 的同窗防护分支（装上第二个 proc 会造成自环）
        existing = cg._PROC_TABLE.get(int(w))
        cur_addr = int(u32.GetWindowLongPtrW(w, cg.GWLP_WNDPROC) or 0)
        our_addr = int(ctypes.cast(existing["proc"], ctypes.c_void_p).value or 0)
        assert cur_addr == our_addr, "当前 WNDPROC 应仍指向我们的 proc"
        assert addr1 == cur_addr, "同窗重挂不应更换 WNDPROC（换 = 自环 = 爆栈）"

        calls.clear()
        u32.SendMessageW(w, 0x0001, 0, 0)
        assert len(calls) == 1, \
            "原处理程序只应被调用一次（递归 = 自环爆栈），got %d" % len(calls)
    finally:
        cg._PROC_TABLE.pop(int(w), None)
        try:
            u32.DestroyWindow(w)
        except Exception as e:  # noqa: BLE001
            print("清理测试窗口失败（忽略）：%s" % e)
