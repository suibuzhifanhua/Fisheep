# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_ui_ops.py — 电脑操控 P0（v1.0.798）：desktop/ui_ops.py 单测。

全程 FakeBackend（实现 ui_ops.UiBackend 协议），不打真实桌面、不 import pywinauto：
ui_ops 的公开 API 只看 WinInfo/CtrlInfo，PywinautoBackend 是唯一碰 pywinauto 的地方，
测试缝按方案 §1 设计（backend 参数 / set_backend 注入）。

覆盖：
- list_desktop_windows：序号 1 起始 / 空清单文案 / hint
- desktop_ui_tree：裁剪格式「[n] 类型 "名称" (x,y w×h) on/off」/ 字符上限截断 /
  max_items 截断 / 空树提示 / 序号每次重编
- pick/target 解析：缺 pick / 序号越界 / 标题模糊 / 找不到 / 数字 target 按序号
- desktop_click/desktop_type/desktop_key：成功形态 + ok=true 复核注记 / 调用留痕
- 企微仲裁：wxwork.exe / wxworkweb.exe 的写三件套拒绝且**不触达后端**；
  只读操作不仲裁（P0 口径：写操作开头才查）
- capture_window：返回路径 + 尺寸 / 缺 pick
- set_backend：默认参数走注入的后端
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from desktop import ui_ops   # noqa: E402


def _win(title="无标题 - 记事本", proc="notepad.exe", cls="Notepad",
         pid=1234, rect=(0, 0, 800, 600)):
    return ui_ops.WinInfo(title=title, cls=cls, pid=pid, proc=proc,
                          rect=rect, handle=object())


def _ctrl(ctype="Button", name="保存", enabled=True, rect=(10, 10, 90, 40)):
    return ui_ops.CtrlInfo(type=ctype, name=name, visible=True, enabled=enabled,
                           rect=rect, handle=object())


class FakeBackend:
    """UiBackend 协议的记录型实现：所有调用进 self.calls，可断言"没触达"。"""

    def __init__(self, wins=None, ctrls=None):
        self.wins = wins if wins is not None else [_win()]
        self.ctrls = ctrls if ctrls is not None else [_ctrl(), _ctrl("Edit", "文本编辑器")]
        self.calls = []

    def list_windows(self):
        self.calls.append(("list_windows",))
        return self.wins

    def iter_controls(self, win):
        self.calls.append(("iter_controls", win.title))
        return self.ctrls

    def invoke(self, ctrl):
        self.calls.append(("invoke", ctrl.name))
        return True, "invoke", "UIA Invoke（未动鼠标）"

    def set_value(self, ctrl, text):
        self.calls.append(("set_value", ctrl.name, text))
        return True, "value", "UIA ValuePattern 替换式写入"

    def click_ctrl(self, ctrl):
        self.calls.append(("click", ctrl.name))
        return True, "已点击控件中心"

    def key(self, win, keys):
        self.calls.append(("key", win.title, keys))
        return True, "SendInput 已派发"

    def capture(self, win, out_dir):
        self.calls.append(("capture", out_dir))
        return os.path.join(out_dir, "desktop_test.png"), 800, 600


@pytest.fixture()
def fake():
    return FakeBackend()


# ---------------------------------------------------------------- 窗口清单
class TestListWindows:
    def test_shape_order_and_text(self, fake):
        fake.wins = [_win("记事本", "notepad.exe"),
                     _win("企业微信", "wxwork.exe", cls="Frame", pid=4321),
                     _win("", "explorer.exe")]
        r = ui_ops.list_desktop_windows(backend=fake)
        assert r["ok"] is True and r["count"] == 3
        assert [w["n"] for w in r["windows"]] == [1, 2, 3]
        assert r["windows"][1]["proc"] == "wxwork.exe"
        first = r["text"].splitlines()[0]
        assert first == "[1] 记事本 （Notepad / notepad.exe）", first
        assert r["text"].splitlines()[2].startswith("[3] (无标题)"), r["text"]
        assert "pick" in r["hint"]

    def test_empty_list(self, fake):
        fake.wins = []
        r = ui_ops.list_desktop_windows(backend=fake)
        assert r["count"] == 0
        assert "没有可见顶层窗口" in r["text"]


# ---------------------------------------------------------------- 控件树
class TestUiTree:
    def test_format_lines(self, fake):
        fake.ctrls = [_ctrl("Button", "保存"),
                      _ctrl("Edit", "文本编辑器", rect=(0, 0, 100, 22)),
                      _ctrl("Button", "禁用钮", enabled=False)]
        r = ui_ops.desktop_ui_tree("1", backend=fake)
        assert r["ok"] is True and r["count"] == 3 and r["truncated"] is False
        lines = r["text"].splitlines()
        assert lines[0].startswith("窗口：无标题 - 记事本"), lines[0]
        assert lines[1] == '[1] Button "保存" (10,10 80×30) on', lines[1]
        assert lines[2] == '[2] Edit "文本编辑器" (0,0 100×22) on', lines[2]
        assert lines[3] == '[3] Button "禁用钮" (10,10 80×30) off', lines[3]

    def test_numbers_recomputed_each_call(self, fake):
        fake.ctrls = [_ctrl("Button", "旧按钮")]
        r1 = ui_ops.desktop_ui_tree("1", backend=fake)
        fake.ctrls = [_ctrl("Button", "新按钮"), _ctrl("Button", "旧按钮")]
        r2 = ui_ops.desktop_ui_tree("1", backend=fake)
        assert r1["count"] == 1 and r2["count"] == 2
        assert '[1] Button "新按钮"' in r2["text"]
        assert '[2] Button "旧按钮"' in r2["text"]

    def test_max_items_truncates(self, fake):
        fake.ctrls = [_ctrl("Button", "B%d" % i) for i in range(10)]
        r = ui_ops.desktop_ui_tree("1", max_items=5, backend=fake)
        assert r["count"] == 5 and r["truncated"] is True
        assert "已截断" in r["text"]

    def test_char_cap_truncates(self, fake):
        # 40 字符满长名称 → 每行 ~70 字符，2500 上限先于 80 项上限触发
        fake.ctrls = [_ctrl("Button", "A" * 40) for _ in range(50)]
        r = ui_ops.desktop_ui_tree("1", backend=fake)
        assert r["truncated"] is True and 0 < r["count"] < 50
        assert "[1] Button" in r["text"] and "已截断" in r["text"]

    def test_empty_tree_hint(self, fake):
        fake.ctrls = []
        r = ui_ops.desktop_ui_tree("1", backend=fake)
        assert r["count"] == 0
        assert "Electron" in r["text"] and "建议" in r["text"], r["text"]


# ---------------------------------------------------------------- pick 解析
class TestResolve:
    def test_missing_pick(self, fake):
        r = ui_ops.desktop_ui_tree(None, backend=fake)
        assert r["ok"] is False and "缺 pick" in r["error"]

    def test_pick_out_of_range(self, fake):
        r = ui_ops.desktop_ui_tree("0", backend=fake)
        assert r["ok"] is False and "找不到 pick=0" in r["error"]

    def test_fuzzy_title_pick(self, fake):
        fake.wins = [_win("无标题 - 记事本"), _win("Excel 报表", "excel.exe", cls="XL")]
        r = ui_ops.desktop_ui_tree("excel", backend=fake)
        assert r["ok"] is True and r["window"] == "Excel 报表"

    def test_not_found(self, fake):
        r = ui_ops.desktop_ui_tree("999", backend=fake)
        assert r["ok"] is False and "找不到 pick=999" in r["error"]


# ---------------------------------------------------------------- 写三件套
class TestActions:
    def test_click_ok_shape(self, fake):
        r = ui_ops.desktop_click("1", "保存", backend=fake)
        assert r["ok"] is True and r["mode"] == "invoke" and r["target"] == "保存"
        assert "ok=true 仅代表事件已派发" in r["note"], r["note"]
        assert ("invoke", "保存") in fake.calls

    def test_click_numeric_target_is_tree_index(self, fake):
        fake.ctrls = [_ctrl("Button", "保存"), _ctrl("Button", "取消")]
        r = ui_ops.desktop_click("1", "2", backend=fake)
        assert r["ok"] is True and r["target"] == "取消"

    def test_click_target_required(self, fake):
        r = ui_ops.desktop_click("1", None, backend=fake)
        assert r["ok"] is False and "target 必填" in r["error"]

    def test_click_target_not_found_no_backend_touch(self, fake):
        r = ui_ops.desktop_click("1", "不存在的按钮", backend=fake)
        assert r["ok"] is False and "找不到 target=不存在的按钮" in r["error"]
        assert not any(c[0] in ("invoke", "click") for c in fake.calls)

    def test_type_value_mode_and_text_passthrough(self, fake):
        r = ui_ops.desktop_type("1", "文本编辑器", "你好，电脑操控", backend=fake)
        assert r["ok"] is True and r["mode"] == "value"
        assert ("set_value", "文本编辑器", "你好，电脑操控") in fake.calls

    def test_type_empty_text_still_dispatches(self, fake):
        r = ui_ops.desktop_type("1", "文本编辑器", "", backend=fake)
        assert r["ok"] is True
        assert ("set_value", "文本编辑器", "") in fake.calls

    def test_key_dispatch(self, fake):
        r = ui_ops.desktop_key("1", "ctrl+s", backend=fake)
        assert r["ok"] is True and r["keys"] == "ctrl+s"
        assert any(c[0] == "key" and c[2] == "ctrl+s" for c in fake.calls)
        assert "ok=true 仅代表键事件已派发" in r["note"]


# ---------------------------------------------------------------- 企微仲裁
class TestWecomArbitration:
    def _wx(self, proc="wxwork.exe"):
        return FakeBackend(wins=[_win("企业微信", proc=proc, cls="Frame", pid=4321)],
                           ctrls=[_ctrl("Button", "保存")])

    def test_click_blocked_with_reason(self):
        b = self._wx()
        r = ui_ops.desktop_click("1", "保存", backend=b)
        assert r["ok"] is False
        assert "企业微信窗口" in r["error"] and "wxwork.exe" in r["error"]
        assert "wecom_" in r["error"]   # 指明出路：走 CDP 工具集
        assert not any(c[0] in ("invoke", "click", "set_value", "key") for c in b.calls)

    def test_type_and_key_blocked(self):
        b = self._wx()
        assert ui_ops.desktop_type("1", "保存", "x", backend=b)["ok"] is False
        assert ui_ops.desktop_key("1", "enter", backend=b)["ok"] is False
        assert not any(c[0] in ("set_value", "key") for c in b.calls)

    def test_wxworkweb_blocked(self):
        b = FakeBackend(wins=[_win("企微网页", proc="wxworkweb.exe")], ctrls=[])
        assert ui_ops.desktop_click("1", "任意", backend=b)["ok"] is False

    def test_read_ops_do_not_arbitrate(self):
        """P0 口径：仲裁只在写三件套开头查——只读操作不拦（模型读到的树也无害，
        且 list/capture 本身就要能看见所有窗口，含企微，否则窗口清单不完整）。"""
        b = FakeBackend(wins=[_win("企业微信", proc="wxwork.exe")],
                         ctrls=[_ctrl("Button", "保存")])
        assert ui_ops.desktop_ui_tree("1", backend=b)["ok"] is True


# ---------------------------------------------------------------- 截图
class TestCapture:
    def test_capture_returns_path_and_size(self, fake, tmp_path):
        r = ui_ops.capture_window("1", str(tmp_path), backend=fake)
        assert r["ok"] is True and r["width"] == 800 and r["height"] == 600
        assert r["path"].endswith(".png") and str(tmp_path) in r["path"]
        assert ("capture", str(tmp_path)) in fake.calls

    def test_capture_missing_pick(self, fake, tmp_path):
        r = ui_ops.capture_window(None, str(tmp_path), backend=fake)
        assert r["ok"] is False and "缺 pick" in r["error"]


# ---------------------------------------------------------------- 测试缝
class TestBackendInjection:
    def test_set_backend_used_by_default_arg(self, fake):
        ui_ops.set_backend(fake)
        try:
            r = ui_ops.list_desktop_windows()
            assert r["ok"] is True
            assert ("list_windows",) in fake.calls
        finally:
            ui_ops.set_backend(None)
