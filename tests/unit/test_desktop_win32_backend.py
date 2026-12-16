# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_win32_backend.py — 电脑操控 P0（v1.0.798）补覆盖：
desktop/_win32.py + ui_ops.PywinautoBackend（打包增量覆盖率门槛 ≥70% 的两块缺口）。

口径（方案 §1 测试缝的两层延伸）：
- _win32：`_send`（真 SendInput）monkeypatch 成记录器——事件数组全量可断言
  （顺序 / VK / KEYUP / UNICODE 旗标），进程名查询用**当前进程真实 pid**
  走完整 OpenProcess 路径（零副作用，纯查询）。
- PywinautoBackend：`pywinauto.Desktop` 换成鸭子类型 FakeDesktop（window_text /
  class_name / process_id / rectangle / element_info / descendants），set_focus /
  invoke / click_input / iface_value 全在假对象上；NoPatternInterfaceError 回退路径
  与 `_win32.send_unicode_text` / `PIL.ImageGrab.grab` 打桩——测试绝不把真键盘事件
  打进前台窗口、绝不抓真屏。
"""
import ctypes
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from desktop import _win32   # noqa: E402
from desktop import ui_ops   # noqa: E402


# ================================================================ _win32 结构体
class TestInputStruct:
    def test_input_is_40_bytes_on_win64(self):
        """cbSize 必须等于 Windows 侧真实 INPUT 尺寸，否则 SendInput 静默拒收
        （union 缺 MOUSEINPUT 会缩到 32 字节——v1.0.798 实测踩过的坑）。
        MOUSEINPUT(32) 是 union 的驱动成员；KEYBDINPUT 字段连续、ctypes 按 8 字节
        对齐把指针字段垫到偏移 16（24 字节）——只要 union 取大者 32 即正确。"""
        assert ctypes.sizeof(_win32._INPUT) == 40
        assert ctypes.sizeof(_win32._MOUSEINPUT) == 32
        assert 20 <= ctypes.sizeof(_win32._KEYBDINPUT) <= 32


# ================================================================ _win32 进程名
class TestProcName:
    def test_current_process_resolves(self):
        """当前进程 pid 走完整 OpenProcess+QueryFullProcessImageNameW 路径。"""
        name = _win32.proc_name_from_pid(os.getpid())
        assert name == "python.exe", name

    def test_falsy_pid_empty(self):
        assert _win32.proc_name_from_pid(0) == ""
        assert _win32.proc_name_from_pid(None) == ""

    def test_dead_pid_empty_not_raises(self):
        assert _win32.proc_name_from_pid(0xFFFFFF) == ""   # 64 位上超出有效 pid 范围


# ================================================================ _win32 VK 解析
class TestVkToken:
    def test_named_keys(self):
        assert _win32._vk_for_token("enter") == 0x0D
        assert _win32._vk_for_token("ESC") == 0x1B      # 大小写归一
        assert _win32._vk_for_token("arrow_right") == 0x27
        assert _win32._vk_for_token("f12") == 0x7B
        assert _win32._vk_for_token("f1") == 0x70

    def test_single_chars(self):
        assert _win32._vk_for_token("s") == 0x53      # 小写 → 大写 VK
        assert _win32._vk_for_token("S") == 0x53
        assert _win32._vk_for_token("5") == 0x35
        assert _win32._vk_for_token(" ") is None      # 纯空白解析不出

    def test_unknown_returns_none(self):
        assert _win32._vk_for_token("hyper") is None
        assert _win32._vk_for_token("xy") is None


# ================================================================ _win32 发送（_send 打桩）
class TestSendPaths:
    @pytest.fixture()
    def captured(self, monkeypatch):
        evs = []

        def fake_send(events):
            evs.extend(events)
            return len(events)
        monkeypatch.setattr(_win32, "_send", fake_send)
        return evs

    def test_send_unicode_text_events(self, captured):
        n = _win32.send_unicode_text("好")
        assert n == 2 and len(captured) == 2
        down, up = captured
        assert down.type == _win32._INPUT_KEYBOARD
        assert down.u.ki.wVk == 0 and down.u.ki.wScan == ord("好")
        assert down.u.ki.dwFlags == _win32._KEYEVENTF_UNICODE
        assert up.u.ki.dwFlags == (_win32._KEYEVENTF_UNICODE | _win32._KEYEVENTF_KEYUP)

    def test_send_unicode_text_empty(self, captured):
        assert _win32.send_unicode_text("") == 0
        assert _win32.send_unicode_text(None) == 0
        assert not captured

    def test_send_key_combo_order_ctrl_s(self, captured):
        ok, det = _win32.send_key_combo("ctrl+s")
        assert ok and "4 键事件" in det
        vks = [(e.u.ki.wVk, bool(e.u.ki.dwFlags & _win32._KEYEVENTF_KEYUP)) for e in captured]
        assert vks == [(0x11, False), (0x53, False), (0x53, True), (0x11, True)]

    def test_send_key_combo_plus_separator(self, captured):
        ok, _ = _win32.send_key_combo("ctrl shift+s")
        assert ok
        vks = [e.u.ki.wVk for e in captured]
        assert vks[:2] == [0x11, 0x10] and vks[-2:] == [0x10, 0x11]

    def test_send_key_combo_partial_reject(self, monkeypatch):
        monkeypatch.setattr(_win32, "_send", lambda evs: 2)   # Windows 只收了 2 个
        ok, det = _win32.send_key_combo("ctrl+s")
        assert ok is False and "2/4" in det

    def test_send_key_combo_errors(self):
        assert _win32.send_key_combo("")[0] is False
        assert _win32.send_key_combo("   ")[0] is False
        assert _win32.send_key_combo("ctrl") == (False, "只有修饰键（需一个主键，如 enter/字母）")
        ok, det = _win32.send_key_combo("ctrl+hyper")
        assert ok is False and "无法识别按键" in det


# ================================================================ PywinautoBackend（鸭子假窗口）
class _FakeRect(object):
    def __init__(self, l=0, t=0, r=800, b=600):
        self.left, self.top, self.right, self.bottom = l, t, r, b


class _FakeEI(object):
    def __init__(self, ctype="Button", name="保存", visible=True, enabled=True):
        self.control_type = ctype
        self.name = name
        self.visible = visible
        self.enabled = enabled


class _FakeCtrl(object):
    def __init__(self, ctype="Button", name="保存", visible=True, enabled=True,
                 rect=(10, 10, 90, 40), invoke_err=None, click_err=None,
                 iface_value=None):
        self.element_info = _FakeEI(ctype, name, visible, enabled)
        self._rect = _FakeRect(*rect)
        self._invoke_err = invoke_err
        self._click_err = click_err
        self._iface_value = iface_value
        self._focus_err = None
        self.focused = False
        self.clicked = False

    @property
    def iface_value(self):
        """属性访问抛异常——对齐 pywinauto 语义（不支持时 raise NoPatternInterfaceError）。"""
        if isinstance(self._iface_value, Exception):
            raise self._iface_value
        return self._iface_value

    def rectangle(self):
        return self._rect

    def invoke(self):
        if self._invoke_err:
            raise self._invoke_err
        self.clicked = True

    def click_input(self):
        if self._click_err:
            raise self._click_err
        self.clicked = True

    def set_focus(self):
        if self._focus_err:
            raise self._focus_err
        self.focused = True


class _FakeWin(object):
    def __init__(self, title="无标题 - 记事本", cls="Notepad", pid=1234,
                 controls=None, fail_text=False):
        self._title = title
        self._cls = cls
        self._pid = pid
        self._controls = controls or []
        self._fail_text = fail_text
        self.rect = _FakeRect()
        self.focused = False

    def window_text(self):
        if self._fail_text:
            raise RuntimeError("UIA 挂了")
        return self._title

    def class_name(self):
        return self._cls

    def process_id(self):
        return self._pid

    def rectangle(self):
        return self.rect

    @property
    def element_info(self):
        return _FakeEI("Window", self._title)

    def set_focus(self):
        self.focused = True

    def descendants(self):
        return iter(self._controls)


class _FakeDesktop(object):
    def __init__(self, windows):
        self._windows = windows

    def windows(self):
        return list(self._windows)


class _IfaceValue(object):
    def __init__(self, err=None):
        self.sets = []
        self._err = err

    def SetValue(self, text):
        if self._err:
            raise self._err
        self.sets.append(text)


@pytest.fixture()
def backend(monkeypatch):
    """构造 PywinautoBackend 并把 Desktop / 发送 / 抓屏 / 进程名全打桩。"""
    import pywinauto
    state = {"windows": []}
    def _fake_desktop(backend=None):   # 生产调用 Desktop(backend="uia")
        return _FakeDesktop(state["windows"])
    monkeypatch.setattr(pywinauto, "Desktop", _fake_desktop)
    monkeypatch.setattr(_win32, "send_unicode_text", lambda t: 2 * max(len(t), 1))
    monkeypatch.setattr(_win32, "send_key_combo", lambda k: (True, "已派发 2 键事件"))
    monkeypatch.setattr(_win32, "proc_name_from_pid", lambda pid: "notepad.exe")
    from PIL import ImageGrab
    class _Img(object):
        width, height = 800, 600

        def save(self, path):
            with open(path, "wb") as f:
                f.write(b"fakepng")
    monkeypatch.setattr(ImageGrab, "grab", lambda box: _Img())
    yield state


class TestPywinautoBackend:
    def test_list_windows(self, backend):
        backend["windows"] = [_FakeWin("记事本", "Notepad", 11),
                              _FakeWin("坏窗口", "Bad", 12, fail_text=True),
                              _FakeWin("Excel", "XL", 13)]
        wins = ui_ops.PywinautoBackend().list_windows()
        assert [w.title for w in wins] == ["记事本", "Excel"]   # 坏窗被跳过不炸清单
        assert wins[0].proc == "notepad.exe"
        assert wins[0].rect == (0, 0, 800, 600)

    def test_iter_controls_filtering_and_cap(self, backend):
        ctrls = [
            _FakeCtrl("Button", "保存"),
            _FakeCtrl("Text", ""),                    # Text+空名 → 丢
            _FakeCtrl("Text", "提示文案"),            # Text+名 → 留
            _FakeCtrl("Button", "隐藏", visible=False),   # 不可见 → 丢
            _FakeCtrl("Button", "禁用", enabled=False),  # 禁用 → 留（标 off）
            _FakeCtrl("Group", "纯容器"),              # 不可操作类型 → 丢
        ]
        backend["windows"] = [_FakeWin("记事本", controls=ctrls)]
        b = ui_ops.PywinautoBackend()
        win = b.list_windows()[0]
        got = b.iter_controls(win)
        assert [c.name for c in got] == ["保存", "提示文案", "禁用"]
        assert got[2].enabled is False

    def test_iter_controls_walk_cap(self, backend):
        """单次遍历最多看 _WALK_CAP 个原始子控件（防超大窗口 COM 往返拖死）。"""
        backend["windows"] = [_FakeWin("大窗", controls=[_FakeCtrl("Button", "C%d" % i)
                                                  for i in range(ui_ops._WALK_CAP + 10)])]
        b = ui_ops.PywinautoBackend()
        assert len(b.iter_controls(b.list_windows()[0])) == ui_ops._WALK_CAP

    def test_iter_controls_descendants_error(self, backend):
        class _BoomWin(_FakeWin):
            def descendants(self):
                raise RuntimeError("UIA 会话忙")
        backend["windows"] = [_BoomWin("崩窗")]
        b = ui_ops.PywinautoBackend()
        assert b.iter_controls(b.list_windows()[0]) == []

    def test_invoke_ok_and_fallback(self, backend):
        okc = _FakeCtrl("Button", "好")
        badc = _FakeCtrl("Button", "坏", invoke_err=RuntimeError("无 InvokePattern"))
        backend["windows"] = [_FakeWin("记事本", controls=[okc, badc])]
        b = ui_ops.PywinautoBackend()
        win = b.list_windows()[0]
        ctrls = b.iter_controls(win)
        assert b.invoke(ctrls[0]) == (True, "invoke", "UIA Invoke（未动鼠标）")
        assert ctrls[0].handle.clicked
        r = b.invoke(ctrls[1])
        assert r[0] is True and r[1] == "click_input" and "回退鼠标点击" in r[2]
        assert ctrls[1].handle.clicked

    def test_invoke_both_paths_fail(self, backend):
        c = _FakeCtrl("Button", "双坏", invoke_err=RuntimeError("a"),
                      click_err=RuntimeError("b"))
        backend["windows"] = [_FakeWin("记事本", controls=[c])]
        b = ui_ops.PywinautoBackend()
        ok, mode, det = b.invoke(b.iter_controls(b.list_windows()[0])[0])
        assert ok is False and mode == "click_input" and "点击失败" in det

    def test_set_value_ok(self, backend):
        iv = _IfaceValue()
        c = _FakeCtrl("Edit", "输入框", iface_value=iv)
        backend["windows"] = [_FakeWin("记事本", controls=[c])]
        b = ui_ops.PywinautoBackend()
        ok, mode, det = b.set_value(b.iter_controls(b.list_windows()[0])[0], "你好")
        assert (ok, mode) == (True, "value") and iv.sets == ["你好"]

    def test_set_value_fallback_sendinput(self, backend, monkeypatch):
        import pywinauto
        sent = []
        monkeypatch.setattr(_win32, "send_unicode_text",
                            lambda t: (sent.append(t) or 2 * len(t)))
        from pywinauto.uia_defines import NoPatternInterfaceError
        c = _FakeCtrl("Edit", "无ValuePattern", iface_value=NoPatternInterfaceError())
        backend["windows"] = [_FakeWin("记事本", controls=[c])]
        b = ui_ops.PywinautoBackend()
        ok, mode, det = b.set_value(b.iter_controls(b.list_windows()[0])[0], "回退文本")
        assert (ok, mode) == (True, "sendinput") and sent == ["回退文本"]
        assert c.focused, "回退前必须先聚焦控件"

    def test_set_value_generic_error(self, backend):
        c = _FakeCtrl("Edit", "坏Value", iface_value=RuntimeError("COM 炸了"))
        backend["windows"] = [_FakeWin("记事本", controls=[c])]
        b = ui_ops.PywinautoBackend()
        ok, mode, det = b.set_value(b.iter_controls(b.list_windows()[0])[0], "x")
        assert ok is False and mode == "value" and "ValuePattern 写入失败" in det

    def test_key(self, backend, monkeypatch):
        got = []
        monkeypatch.setattr(_win32, "send_key_combo", lambda k: (got.append(k) or (True, "ok")))
        backend["windows"] = [_FakeWin("记事本")]
        b = ui_ops.PywinautoBackend()
        win = b.list_windows()[0]
        assert b.key(win, "ctrl+s") == (True, "ok")
        assert got == ["ctrl+s"] and win.handle.focused

    def test_focus_failure_suppressed(self, backend, monkeypatch):
        monkeypatch.setattr(_win32, "send_key_combo", lambda k: (True, "ok"))

        class _NoFocus(_FakeWin):
            def set_focus(self):
                raise RuntimeError("焦点抢不到")
        backend["windows"] = [_NoFocus("难聚焦窗")]
        b = ui_ops.PywinautoBackend()
        assert b.key(b.list_windows()[0], "enter")[0] is True   # 聚焦失败不阻断

    def test_capture(self, backend, tmp_path):
        backend["windows"] = [_FakeWin("记事本")]
        b = ui_ops.PywinautoBackend()
        win = b.list_windows()[0]
        path, w, h = b.capture(win, str(tmp_path))
        assert (w, h) == (800, 600)
        assert os.path.isfile(path) and path.endswith(".png")
        assert path.startswith(str(tmp_path))

    def test_proc_cache(self, backend, monkeypatch):
        calls = []
        monkeypatch.setattr(_win32, "proc_name_from_pid",
                            lambda pid: (calls.append(pid) or "notepad.exe"))
        ui_ops._proc_cache.clear()
        assert ui_ops._proc_name(4321) == "notepad.exe"
        assert ui_ops._proc_name(4321) == "notepad.exe"
        assert calls == [4321], "同 pid 二次查询不应再打进程"
        assert ui_ops._proc_name(0) == ""
