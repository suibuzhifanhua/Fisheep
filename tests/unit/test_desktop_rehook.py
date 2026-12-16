# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_rehook.py — P2-21（v1.0.800）：close_guard 重挂行为测试。

全 mock Win32（记录型假 user32 + 假热键 user32），无真实窗口/热键：
- 重挂序列：先注册新 WNDPROC（强引用表 + SetWindowLongPtrW 生效），
  **再**决定旧引用去留；旧窗死亡 → 旧引用移除；旧窗存活（.NET 辅助窗场景）
  → 旧引用保留（回调仍在用，释放即悬空）；
- 热键重注册：注册前必先 UnregisterHotKey，且 toggle 卸在**旧注册窗**
  （旧实现只卸本次新 hwnd，卸不掉旧注册）+ stop 从不卸（v1.0.800 前）；
- _maybe_drop_proc_ref：IsWindow 查询失败/窗口存活 → 保守保留引用。

文件命名避开 test_close_guard 前缀（layers.py 把该前缀归 e2e 层）。
"""
import os
import sys
import threading
import weakref

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import desktop.close_guard as CG  # noqa: E402


class _FakeUser32(object):
    """记录型 user32：GetWindowLongPtrW 恒返回真值「原处理程序指针」。"""

    def __init__(self, alive):
        self.alive = alive              # set[int]：测试用例间可变的「存活窗」集合
        self.set_calls = []              # (hwnd, index, proc)
        self.iswindow_calls = []         # 每次 IsWindow 的 (hwnd, 当时强引用表键)

    def GetWindowLongPtrW(self, hwnd, idx):
        return 0x1000                   # 原 WinForms 处理程序指针（真值即可）

    def SetWindowLongPtrW(self, hwnd, idx, proc):
        self.set_calls.append((hwnd, idx, proc))
        return 0x1000

    def IsWindow(self, hwnd):
        v = hwnd.value if hasattr(hwnd, "value") else hwnd
        self.iswindow_calls.append((v, sorted(CG._PROC_TABLE)))
        return 1 if v in self.alive else 0


class _FakeHotkeyU32(object):
    """记录型热键 user32：全部成功返回，调用全量留痕。"""

    def __init__(self):
        self.calls = []                  # ("reg"|"unreg", hwnd(int), id)

    @staticmethod
    def _v(hwnd):
        # close_guard 传 c_void_p / int 混用（argtypes 自动转指针），留痕统一转 int
        return hwnd.value if hasattr(hwnd, "value") else hwnd

    def RegisterHotKey(self, hwnd, hid, mods, vk):
        self.calls.append(("reg", self._v(hwnd), hid))
        return 1

    def UnregisterHotKey(self, hwnd, hid):
        self.calls.append(("unreg", self._v(hwnd), hid))
        return 1

    def IsWindowVisible(self, hwnd):
        return 1


@pytest.fixture()
def env(monkeypatch):
    alive = {100}
    u = _FakeUser32(alive)
    hk = _FakeHotkeyU32()
    captured = {}

    def _fake_watchdog(state, attach):
        captured["state"] = state
        captured["attach"] = attach
        return threading.Thread(), threading.Event()

    monkeypatch.setattr(CG, "user32", u)
    monkeypatch.setattr(CG, "_tray_user32", lambda: hk)
    monkeypatch.setattr(CG, "_rehook_watchdog", _fake_watchdog)
    monkeypatch.setattr(CG, "_current_toggle_spec", lambda: "Ctrl+Alt+Space")
    monkeypatch.setattr(CG, "_setup_prototypes", lambda: None)
    monkeypatch.setattr(CG, "find_main_hwnd_by_pid",
                        lambda retries=120, delay=0.25: 100)
    monkeypatch.setattr(CG, "find_main_hwnd",
                        lambda title, retries=120, delay=0.25: None)
    monkeypatch.setattr("core_utils.log_event", lambda *a, **k: None)
    saved_table = dict(CG._PROC_TABLE)
    saved_toggle = dict(CG._toggle_reg)
    saved_stop = dict(CG._stop_reg)
    yield {"u": u, "hk": hk, "cap": captured, "alive": alive}
    CG._PROC_TABLE.clear()
    CG._PROC_TABLE.update(saved_table)
    CG._toggle_reg.clear()
    CG._toggle_reg.update(saved_toggle)
    CG._stop_reg.clear()
    CG._stop_reg.update(saved_stop)


def test_install_hooks_window_and_registers_hotkeys(env):
    hwnd = CG.install("t", lambda: None)
    assert hwnd == 100
    u, hk = env["u"], env["hk"]
    # WNDPROC 装上：一次 SetWindowLongPtrW，落在新窗上
    assert len(u.set_calls) == 1 and u.set_calls[0][0] == 100
    # 强引用表：当前窗回调被强引用（对象即 SetWindowLongPtrW 注册的那个）
    assert CG._PROC_TABLE[100]["proc"] is u.set_calls[0][2]
    # 双热键都注册在新窗上
    regs = [(c[1], c[2]) for c in hk.calls if c[0] == "reg"]
    assert (100, CG._HK_TOGGLE) in regs and (100, CG._HK_STOP) in regs


def test_rehook_keeps_old_ref_while_old_window_alive(env):
    """重挂两步序：先新后删——旧窗存活时旧回调仍在用，强引用不得释放。"""
    CG.install("t", lambda: None)
    env["alive"].add(120)
    env["cap"]["attach"](120)
    table = CG._PROC_TABLE
    assert 120 in table and 100 in table, "旧窗存活：其回调仍在用，引用必须保留"
    # 顺序证据：IsWindow(旧窗) 被查询的那一刻，新引用已在表里
    snap = [s for v, s in env["u"].iswindow_calls if v == 100]
    assert snap and 120 in snap[-1], "先注册新引用，再检查旧窗死活"
    # SetWindowLongPtrW 顺序：先旧窗后新窗
    assert [c[0] for c in env["u"].set_calls] == [100, 120]
    # 旧回调对象仍被强引用（weakref 未死）
    assert weakref.ref(table[100]["proc"])() is table[100]["proc"]


def test_rehook_drops_ref_of_dead_old_window(env):
    """旧窗死亡（.NET 重建句柄）：重挂完成后其强引用被移除。"""
    CG.install("t", lambda: None)
    env["alive"].add(120)
    env["cap"]["attach"](120)          # 100 存活 → 保留
    env["alive"].discard(120)
    env["alive"].add(200)
    env["cap"]["attach"](200)          # 120 已死 → 移除；100 仍存活 → 保留
    table = CG._PROC_TABLE
    assert 120 not in table, "旧窗死亡：重挂后强引用应释放"
    assert 200 in table and 100 in table


def test_drop_ref_kept_on_iswindow_error(env):
    """IsWindow 查询失败：保守保留引用（泄漏好过回调悬空）。"""
    CG.install("t", lambda: None)

    def _boom(hwnd):
        raise OSError("probe: IsWindow 失败")

    env["u"].IsWindow = _boom
    env["alive"].add(120)
    assert env["cap"]["attach"](120) is True, "查询失败不得中断重挂"
    assert 100 in CG._PROC_TABLE, "查询失败时保守保留旧引用"


def test_rehook_unregisters_old_hotkeys_before_register(env):
    """热键重注册前必有 UnregisterHotKey：卸在旧注册窗（+新窗幂等双保险）。"""
    CG.install("t", lambda: None)
    n = len(env["hk"].calls)
    env["alive"].add(120)
    env["cap"]["attach"](120)
    new = env["hk"].calls[n:]
    # 旧窗（100）上的旧注册被卸（toggle + stop）
    assert ("unreg", 100, CG._HK_TOGGLE) in new
    assert ("unreg", 100, CG._HK_STOP) in new
    # toggle 额外在新窗上也卸（幂等，覆盖重挂同窗/同线程残留）
    assert ("unreg", 120, CG._HK_TOGGLE) in new
    # 顺序：先卸（旧窗）后注（新窗）——toggle 与 stop 都验
    for hid in (CG._HK_TOGGLE, CG._HK_STOP):
        i_unreg = new.index(("unreg", 100, hid))
        i_reg = next(i for i, c in enumerate(new)
                     if c[0] == "reg" and c[1] == 120 and c[2] == hid)
        assert i_unreg < i_reg, "必须先卸旧再注新（ID 同、线程同，旧注册不卸则重注册失败）"
    # 新注册落在新窗
    assert ("reg", 120, CG._HK_TOGGLE) in new and ("reg", 120, CG._HK_STOP) in new


def test_stop_hotkey_tracked_for_next_rehook(env):
    """stop 热键注册窗被跟踪（_stop_reg）——下次重挂据此卸旧。"""
    CG.install("t", lambda: None)
    assert CG._stop_reg["hwnd"] == 100
    env["alive"].add(120)
    env["cap"]["attach"](120)
    assert CG._stop_reg["hwnd"] == 120
