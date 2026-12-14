# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_quick_input.py — 迷你输入条（v1.0.807）

用户需求原话：「②迷你输入条」——不打开主窗、按一下热键就交代一句话。

与 test_desktop_toast_tip 同一套两层结构：
  · **纯函数层**（scaled_size / layout / normalize / hint_text / submit / drain /
    enabled / hotkey_spec / agent_busy）：真跑，这是行为契约的骨架；
  · **Win32 层**（建窗 / 热键 / 泵 / 唤出）：全部 monkeypatch，只验「任何一步失败
    都降级而不抛」这条红线——输入条是旁路，它崩了不能把主流程带崩。

还锁住三条容易退化的口径：
  ① 热键**空串=回默认**（不是关闭）——与 toggle_hotkey 的「空串=关闭」刻意不同；
  ② 队列**去重 + 上限丢最旧**——手抖按两次 Enter 只派一个活；
  ③ 忙时**不抢焦点**（改用系统通知）——抢焦点会打断 agent 正在做的自动化。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import desktop   # noqa: E402（patch 子模块要打在包属性上）
from desktop import quick_input as Q   # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    """每条用例前后清空待取队列与状态——模块级单例，不隔离会串味。"""
    Q.clear()
    yield
    Q.clear()


def _patch_sub(monkeypatch, name, fake):
    """替换 desktop 包的子模块属性（`from desktop import X` 走的是包属性）。"""
    monkeypatch.setattr(desktop, name, fake, raising=False)


# ══════ 尺寸与布局（纯函数） ══════
def test_scaled_size_96dpi_is_base():
    assert Q.scaled_size(96) == (Q._BASE_W, Q._BASE_H)


def test_scaled_size_follows_dpi():
    w96, h96 = Q.scaled_size(96)
    w144, h144 = Q.scaled_size(144)
    assert w144 == round(w96 * 1.5)
    assert h144 == round(h96 * 1.5)


def test_scaled_size_never_degenerate():
    """DPI 读成 0/None 时也不能算出 0 尺寸窗口（那样 CreateWindowExW 直接失败）。"""
    for dpi in (0, None, -5):
        w, h = Q.scaled_size(dpi)
        assert w >= 200 and h >= 60


@pytest.mark.parametrize("dpi", [96, 120, 144, 192, 240, 288])
def test_layout_rects_are_ordered_and_positive(dpi):
    """任何 DPI 下：品牌行在上、输入区在中、提示在下，且每个矩形宽高都 > 0。"""
    w, h = Q.scaled_size(dpi)
    lay = Q.layout(w, h)
    for k in ("logo", "brand", "hotkey", "edit", "hint", "bar"):
        left, top, right, bottom = lay[k]
        assert right > left, "%s 宽度必须 > 0（%r）" % (k, lay[k])
        assert bottom > top, "%s 高度必须 > 0（%r）" % (k, lay[k])
    assert lay["brand"][1] < lay["edit"][1] < lay["hint"][1]
    assert lay["edit"][3] <= lay["hint"][1] + 2   # 输入区不压到提示行里


def test_layout_brand_row_has_logo_left_of_text():
    """品牌行：图标在字标左侧，且图标是正方形（否则 DrawIconEx 会拉伸变形）。"""
    lay = Q.layout(680, 136)
    lg, br = lay["logo"], lay["brand"]
    assert lg[2] <= br[0], "图标右边界不能越过字标左边界"
    assert lg[2] - lg[0] == lg[3] - lg[1], "图标必须正方形"
    assert lg[2] - lg[0] >= 14, "图标至少 14px（再小就看不出是 logo）"


def test_layout_hotkey_capsule_is_right_aligned():
    """热键胶囊靠右：它的右边界贴窗口右侧内边距，左边界在窗口中点之后。"""
    lay = Q.layout(680, 136)
    hk = lay["hotkey"]
    assert hk[2] > hk[0]
    assert hk[0] >= 680 // 2, "胶囊在右半区，不能挤到字标"


def test_edit_rect_is_inside_layout_edit_and_non_degenerate():
    """EDIT 实际矩形必须落在 layout 的 edit 区内，且高度够一行。"""
    w, h = Q.scaled_size(96)
    lay_edit = Q.layout(w, h)["edit"]
    ex = Q.edit_rect(w, h, 96)
    assert lay_edit[0] <= ex[0] < ex[2] <= lay_edit[2]
    assert lay_edit[1] <= ex[1] < ex[3] <= lay_edit[3]
    assert ex[3] - ex[1] >= 16


def test_edit_rect_scales_inset_with_dpi():
    """高 DPI 下内边距要跟着放大，否则 200% 缩放时输入框贴边。"""
    w96, h96 = Q.scaled_size(96)
    w192, h192 = Q.scaled_size(192)
    inset96 = Q.edit_rect(w96, h96, 96)[0] - Q.layout(w96, h96)["edit"][0]
    inset192 = Q.edit_rect(w192, h192, 192)[0] - Q.layout(w192, h192)["edit"][0]
    assert inset192 > inset96


def test_brand_and_capsule_text_single_source():
    """品牌字标与热键胶囊文案都走纯函数（界面与测试同一份）。"""
    assert Q.brand_text() == "Fisheep"
    assert Q.hotkey_capsule_text("Ctrl+Alt+K") == "Ctrl+Alt+K"
    # 传空 → 回落到配置/默认值，绝不画出一个空胶囊
    assert Q.hotkey_capsule_text("")


def test_colorref_is_bgr_ordered():
    """COLORREF 是 0x00BBGGRR——写反了整套配色都会串（绿变红）。"""
    assert Q._c(0x07, 0xC1, 0x60) == 0x60C107
    assert Q._c(0x00, 0x00, 0xFF) == 0xFF0000      # 纯红：R 在最低字节
    assert Q._c(0xFF, 0x00, 0x00) == 0x0000FF      # 纯蓝：B 在最高字节


def test_layout_tiny_window_still_has_usable_edit():
    """极端小尺寸（用户把缩放拉满）也不能让输入区塌成 0 高。"""
    lay = Q.layout(120, 48)
    left, top, right, bottom = lay["edit"]
    assert bottom - top >= 16
    assert right - left > 0


def test_layout_bar_is_left_edge_full_height():
    lay = Q.layout(680, 136)
    assert lay["bar"][0] == 0
    assert lay["bar"][1] == 0
    assert lay["bar"][2] >= 3
    assert lay["bar"][3] == 136


# ══════ 文本规整 ══════
def test_normalize_unifies_newlines_and_strips():
    assert Q.normalize("  a\r\nb\rc  ") == "a\nb\nc"


def test_normalize_blank_returns_empty():
    assert Q.normalize("   \n\t ") == ""
    assert Q.normalize(None) == ""


def test_normalize_truncates_to_limit():
    out = Q.normalize("字" * (Q._MAX_TEXT + 500))
    assert len(out) == Q._MAX_TEXT


def test_hint_text_single_source():
    """提示行文案单源：界面画的和测试断言的是同一份。"""
    assert "Enter" in Q.hint_text()
    assert "Esc" in Q.hint_text()
    assert "排队" in Q.hint_text(busy_hint=True)


def test_default_hotkey_is_ctrl_alt_k():
    assert Q.default_hotkey() == "Ctrl+Alt+K"


# ══════ 队列 ══════
def test_submit_then_drain_returns_in_order():
    assert Q.submit("第一句")[0] is True
    assert Q.submit("第二句")[0] is True
    assert Q.pending_count() == 2
    assert Q.drain() == ["第一句", "第二句"]
    assert Q.pending_count() == 0
    assert Q.drain() == []


def test_submit_rejects_blank():
    ok, why = Q.submit("   ")
    assert ok is False and why == "内容为空"
    assert Q.pending_count() == 0


def test_submit_dedupes_adjacent_duplicate():
    """手抖按两次 Enter（同一条还在队尾）只派一个活。"""
    assert Q.submit("同一句")[0] is True
    ok, why = Q.submit("同一句")
    assert ok is False and "重复" in why
    assert Q.drain() == ["同一句"]


def test_submit_dedupe_is_adjacent_only():
    """A、B、A 不是相邻重复，三条都该发出去（用户确实交代了两次 A）。"""
    Q.submit("A")
    Q.submit("B")
    Q.submit("A")
    assert Q.drain() == ["A", "B", "A"]


def test_submit_queue_cap_drops_oldest():
    for i in range(Q._MAX_PENDING + 3):
        Q.submit("第%d句" % i)
    items = Q.drain()
    assert len(items) == Q._MAX_PENDING
    assert items[-1] == "第%d句" % (Q._MAX_PENDING + 2)   # 最新的在
    assert "第0句" not in items                            # 最旧的被丢


def test_submit_normalizes_before_storing():
    Q.submit("  多行\r\n内容  ")
    assert Q.drain() == ["多行\n内容"]


def test_clear_empties_queue():
    Q.submit("留着")
    Q.clear()
    assert Q.pending_count() == 0


# ══════ 开关与热键配置 ══════
def _fake_config(monkeypatch, ui):
    """把 load_config 换成返回给定 ui 的假实现（core.config_store 在函数内 import）。"""
    import core.config_store as cs
    monkeypatch.setattr(cs, "load_config", lambda: {"ui": ui}, raising=True)


def test_enabled_missing_key_defaults_off(monkeypatch):
    """v1.0.830（用户：「迷你输入条默认关闭 用户有需求自行打开」）：缺键=关。

    旧口径缺键=开（v1.0.807「旁路功能尽量可用」）——但全局热键默认开等于
    默认占用 Ctrl+Alt+K，且常被别的软件抢注。锁死新口径：想用必须显式
    ui.quick_input=true。
    """
    _fake_config(monkeypatch, {})
    assert Q.enabled() is False


def test_enabled_explicit_off(monkeypatch):
    _fake_config(monkeypatch, {"quick_input": False})
    assert Q.enabled() is False


def test_enabled_true(monkeypatch):
    _fake_config(monkeypatch, {"quick_input": True})
    assert Q.enabled() is True


def test_enabled_read_failure_defaults_off(monkeypatch):
    """读配置炸了按「关」（v1.0.830 fail-closed）——状态不明的全局热键不许挂系统里。"""
    import core.config_store as cs

    def boom():
        raise RuntimeError("配置坏了")
    monkeypatch.setattr(cs, "load_config", boom, raising=True)
    assert Q.enabled() is False


def test_hotkey_spec_uses_configured(monkeypatch):
    _fake_config(monkeypatch, {"quick_input_hotkey": "Ctrl+Alt+J"})
    assert Q.hotkey_spec() == "Ctrl+Alt+J"


def test_hotkey_spec_blank_falls_back_to_default(monkeypatch):
    """空串=回默认（**不是**关闭）——与 toggle_hotkey 的语义刻意不同。"""
    _fake_config(monkeypatch, {"quick_input_hotkey": "   "})
    assert Q.hotkey_spec() == Q.default_hotkey()


def test_hotkey_spec_missing_falls_back_to_default(monkeypatch):
    _fake_config(monkeypatch, {})
    assert Q.hotkey_spec() == Q.default_hotkey()


def test_hotkey_spec_read_failure_falls_back(monkeypatch):
    import core.config_store as cs
    monkeypatch.setattr(cs, "load_config", lambda: 1 / 0, raising=True)
    assert Q.hotkey_spec() == Q.default_hotkey()


# ══════ 忙判定（焦点冲突策略） ══════
def test_agent_busy_true_when_task_running(monkeypatch):
    import agent.session as sess
    monkeypatch.setattr(sess, "agent_task_running", lambda: True, raising=True)
    assert Q.agent_busy() is True


def test_agent_busy_true_when_batch_running(monkeypatch):
    import agent.session as sess
    import services.batch_flow as bf
    monkeypatch.setattr(sess, "agent_task_running", lambda: False, raising=True)
    monkeypatch.setattr(bf, "background_progress", lambda: {"running": True}, raising=True)
    assert Q.agent_busy() is True


def test_agent_busy_false_when_idle(monkeypatch):
    import agent.session as sess
    import services.batch_flow as bf
    monkeypatch.setattr(sess, "agent_task_running", lambda: False, raising=True)
    monkeypatch.setattr(bf, "background_progress", lambda: {"running": False}, raising=True)
    assert Q.agent_busy() is False


def test_agent_busy_fail_closed_on_probe_error(monkeypatch):
    """探测炸了按**忙**处理：无法确认时宁可不弹，也不冒打断自动化的风险。"""
    import agent.session as sess

    def boom():
        raise RuntimeError("探测失败")
    monkeypatch.setattr(sess, "agent_task_running", boom, raising=True)
    assert Q.agent_busy() is True


# ══════ Win32 层：失败必须降级，不许抛 ══════
def test_hotkey_on_busy_shows_window_without_focus_grab(monkeypatch):
    """忙时按热键（v1.0.824）：仍唤出输入条（busy 模式），但**不抢焦点**。

    旧行为（v1.0.807-823）是忙时只发系统通知、不弹窗——排队文案
    hint_text(busy_hint=True) 一直是死代码。现在忙时也弹（排队语义前端
    早就支持），焦点冲突靠「不 SetForegroundWindow/SetFocus」化解。
    """
    monkeypatch.setattr(Q, "enabled", lambda: True)
    monkeypatch.setattr(Q, "agent_busy", lambda: True)
    calls = []
    monkeypatch.setattr(Q, "_show", lambda busy=False: calls.append(busy) or True)

    Q._on_hotkey()
    assert calls == [True]          # busy=True：唤出但不抢焦点


def test_hotkey_on_idle_shows_window_normally(monkeypatch):
    monkeypatch.setattr(Q, "enabled", lambda: True)
    monkeypatch.setattr(Q, "agent_busy", lambda: False)
    calls = []
    monkeypatch.setattr(Q, "_show", lambda busy=False: calls.append(busy) or True)
    Q._on_hotkey()
    assert calls == [False]         # 闲时正常唤出（抢焦点）


def test_hotkey_disabled_does_nothing(monkeypatch):
    monkeypatch.setattr(Q, "enabled", lambda: False)
    monkeypatch.setattr(Q, "agent_busy", lambda: False)
    popuped = []
    monkeypatch.setattr(Q, "_show", lambda busy=False: popuped.append(1) or True)
    Q._on_hotkey()
    assert popuped == []


def test_hotkey_survives_toast_failure(monkeypatch):
    """系统通知通道自己炸了也不能把热键处理带崩（提醒是旁路）。"""

    class _BoomTip:
        @staticmethod
        def show(*a, **kw):
            raise RuntimeError("toast 挂了")
    _patch_sub(monkeypatch, "toast_tip", _BoomTip)
    monkeypatch.setattr(Q, "enabled", lambda: True)
    monkeypatch.setattr(Q, "agent_busy", lambda: True)
    Q._on_hotkey()          # 不抛即通过


def test_register_hotkey_false_when_spec_unparseable(monkeypatch):
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "这不是热键")
    assert Q._register_hotkey(1234) is False


def test_register_hotkey_false_without_user32(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    assert Q._register_hotkey(1234) is False


def test_register_hotkey_logs_failure_but_returns_false(monkeypatch):
    """注册失败（被别的软件占用）只返回 False + 留痕，绝不抛。"""

    class _U:
        def UnregisterHotKey(self, *a):
            return True

        def RegisterHotKey(self, *a):
            return 0        # 失败

        def PostMessageW(self, *a):
            return True

    monkeypatch.setattr(Q, "_u32", lambda: (_U(), None))
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "Ctrl+Alt+K")
    assert Q._register_hotkey(99) is False
    assert Q._state["hotkey_ok"] is False


def test_register_hotkey_true_when_ok(monkeypatch):
    calls = []

    class _U:
        def UnregisterHotKey(self, hwnd, hid):
            calls.append(("un", hwnd, hid))
            return True

        def RegisterHotKey(self, hwnd, hid, mods, vk):
            calls.append(("reg", hwnd, hid, mods, vk))
            return 1

    monkeypatch.setattr(Q, "_u32", lambda: (_U(), None))
    monkeypatch.setattr(Q, "hotkey_spec", lambda: "Ctrl+Alt+K")
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=77, ready=False))
    assert Q._register_hotkey(77) is True
    assert ("reg", 77, Q._HK_ID, 0x2 | 0x1, ord("K")) in calls


def test_request_rehook_false_without_window(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    assert Q.request_rehook() is False


def test_request_rehook_posts_message(monkeypatch):
    posted = []

    class _U:
        def PostMessageW(self, hwnd, msg, w, l):
            posted.append((hwnd, msg))
            return 1

    monkeypatch.setattr(Q, "_u32", lambda: (_U(), None))
    monkeypatch.setattr(Q, "_state", dict(Q._state, hwnd=5))
    assert Q.request_rehook() is True
    assert posted == [(5, Q._WM_REHOOK)]


def test_popup_false_on_non_windows(monkeypatch):
    monkeypatch.setattr(Q.os, "name", "posix")
    assert Q.popup(force=True) is False


def test_start_daemon_none_when_disabled(monkeypatch):
    monkeypatch.setattr(Q, "enabled", lambda: False)
    assert Q.start_daemon() is None


def test_stop_is_safe_without_window(monkeypatch):
    monkeypatch.setattr(Q, "_u32", lambda: (None, None))
    Q.stop()        # 不抛即通过
    assert Q._state["stop"] is True


# ══════ 结构契约（防退化：这些坑都踩过） ══════
def test_module_uses_private_windll_instance():
    """私有 WinDLL 实例——在共享 ctypes.windll.user32 上写原型会与其它调用方互踩。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    assert 'ctypes.WinDLL("user32"' in src
    assert "ctypes.windll.user32" not in src


def test_module_never_posts_quit_message():
    """PostQuitMessage 会让 webview.start() 返回、进程秒退（v1.0.277 实锤）。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    # 只禁「调用」——注释里提到这个坑是好事，不该被自己拦下
    assert "PostQuitMessage(" not in src


def test_register_hotkey_only_from_pump_thread():
    """RegisterHotKey 绑定调用线程：HTTP 线程改配置必须靠 PostMessage 通知泵线程。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    assert "PostMessageW" in src
    assert "request_rehook" in src


# ══════ 路由契约 ══════
def test_routes_registered():
    """三条路由必须挂上：state（设置页回显）/ poll（前端取件）/ popup（试一下）。"""
    src = open(os.path.join(ROOT, "routes", "b_desktop.py"), encoding="utf-8").read()
    for path in ('"/quick-input/state"', '"/quick-input/poll"', '"/quick-input/popup"'):
        assert path in src, "缺路由 %s" % path


def test_config_accepts_quick_input_keys():
    """配置写入点必须接住 quick_input / quick_input_hotkey（否则设置页保存静默无效）。"""
    # config 域（_mutate_ui）仍在 b_admin——v1.0.832 拆分只迁 desktop 路由
    src = open(os.path.join(ROOT, "routes", "b_admin.py"), encoding="utf-8").read()
    assert '"quick_input" in data' in src
    assert '"quick_input_hotkey" in data' in src


def test_daemon_registered_in_backend():
    """后台件必须进名册（否则开机不会起，热键永远无效）。"""
    src = open(os.path.join(ROOT, "backend.py"), encoding="utf-8").read()
    assert '"quick-input"' in src
    assert "_start_quick_input_daemon" in src


def test_frontend_polls_and_dispatches():
    """前端必须真的取件并派活（只做原生窗口不接前端 = 用户按了热键没人接）。"""
    src = open(os.path.join(ROOT, "js", "12-init.js"), encoding="utf-8").read()
    assert "/api/quick-input/poll" in src
    assert "__qiDispatch" in src
    assert "runQuickTask" in src


def test_frontend_reports_completion_via_system_notice():
    """派出去的任务做完要吭一声（否则用户按完热键就再也没消息了）。"""
    src = open(os.path.join(ROOT, "js", "12-init.js"), encoding="utf-8").read()
    assert "/api/toast-tip" in src
    chat = open(os.path.join(ROOT, "js", "10-chat.js"), encoding="utf-8").read()
    assert "__qiOnTurnEnd" in chat




# ══════ v1.0.808 首次使用教程（快捷键必须进教程） ══════
def test_onboarding_routes_registered():
    """用户要求「快捷键介绍要加入软件第一次使用教程里」——GET/POST 两条路由都要在。"""
    src = open(os.path.join(ROOT, "routes", "b_desktop.py"), encoding="utf-8").read()
    assert '"/onboarding", methods=["GET"]' in src
    assert '"/onboarding", methods=["POST"]' in src


def test_onboarding_hotkeys_read_from_live_config():
    """热键清单必须**从配置读**，不能写死字面量——用户改过热键后教程要跟着变。"""
    src = open(os.path.join(ROOT, "routes", "b_desktop.py"), encoding="utf-8").read()
    head = src[src.index('def api_onboarding_get'):src.index('def api_onboarding_post')]
    assert 'ui.get("toggle_hotkey")' in head
    assert 'ui.get("quick_input_hotkey")' in head
    assert "Ctrl+Alt+S" in head, "停止热键是内置常量，必须出现在清单里"


def test_onboarding_seen_flag_written():
    """POST 必须落 onboarding_seen，否则每次开窗都弹。"""
    src = open(os.path.join(ROOT, "routes", "b_desktop.py"), encoding="utf-8").read()
    head = src[src.index('def api_onboarding_post'):]
    head = head[:head.index('@bp.route("/webui/open"')]
    assert '"onboarding_seen"] = True' in head


def test_first_run_tutorial_wired_in_boot_chain():
    """开机链要真的调 showOnboarding，否则弹窗永远不出现。"""
    src = open(os.path.join(ROOT, "js", "12-init.js"), encoding="utf-8").read()
    assert "showOnboarding()" in src


def test_onboarding_modal_renders_hotkeys():
    """弹窗容器与渲染函数都要在（空壳弹窗等于没做）。"""
    html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    assert 'id="onboardOverlay"' in html
    assert 'id="obHotkeys"' in html
    js = open(os.path.join(ROOT, "js", "11-workspace-kb-study.js"), encoding="utf-8").read()
    assert "obHotkeys" in js and "ob-hk-row" in js
    assert "function closeOnboarding" in js


def test_help_page_documents_all_three_hotkeys():
    """帮助页「快速上手」必须能查到三组热键（Ctrl+Alt+K / Space / S）。"""
    html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    for combo in ("Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>K",
                  "Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space",
                  "Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>S"):
        assert combo in html, "帮助页缺热键 %s" % combo


# ══════ v1.0.809 跟随主界面深浅主题 ══════
def test_theme_colors_has_both_palettes():
    """深浅两套配色都要齐全（缺键会让绘制取到 0 = 纯黑，比不跟随更糟）。"""
    for dark in (False, True):
        c = Q.theme_colors(dark)
        for k in ("bg", "panel", "line", "fg", "fg_dim", "edit_bg"):
            assert k in c, "缺配色键 %s（dark=%s）" % (k, dark)
            assert isinstance(c[k], int)


def test_light_palette_is_light_and_dark_is_dark():
    """用户原话「默认是黑色的不符合软件主题」——浅色档必须真是浅底深字。"""
    light, dark = Q.theme_colors(False), Q.theme_colors(True)
    assert light["bg"] == Q._c(0xF4, 0xF6, 0xF9), "浅色底对齐 CSS :root --bg"
    assert light["panel"] == Q._c(0xFF, 0xFF, 0xFF), "浅色面板对齐 --panel"
    assert light["fg"] == Q._c(0x1C, 0x23, 0x33), "浅色字对齐 --ink"
    assert dark["bg"] == Q._c(0x17, 0x1A, 0x21)
    assert dark["fg"] == Q._c(0xE8, 0xED, 0xF4)
    # 浅底上的文字亮度必须低于深底上的（否则白底白字）
    def lum(c):
        return ((c & 0xFF) * 0.299 + ((c >> 8) & 0xFF) * 0.587 + ((c >> 16) & 0xFF) * 0.114)
    assert lum(light["fg"]) < lum(light["bg"]), "浅色：字要比底暗"
    assert lum(dark["fg"]) > lum(dark["bg"]), "深色：字要比底亮"


def test_theme_colors_returns_copy():
    """返回副本：调用方改它不能污染模块级配色表。"""
    c = Q.theme_colors(True)
    c["bg"] = 0
    assert Q.theme_colors(True)["bg"] != 0


def test_dark_theme_reads_config():
    """主题从 config.ui.dark_mode 读（原生窗口读不到 localStorage）。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    head = src[src.index("def dark_theme"):src.index("def apply_theme")]
    assert 'ui.get("dark_mode")' in head


def test_apply_theme_switches_palette(monkeypatch):
    """切主题要真的换配色表并重建画刷。"""
    calls = {"n": 0}

    def _fake_rebuild():
        calls["n"] += 1
        return True
    monkeypatch.setattr(Q, "_rebuild_brushes", _fake_rebuild)
    monkeypatch.setitem(Q._win, "dark", False)
    monkeypatch.setitem(Q._win, "colors", Q.theme_colors(False))
    monkeypatch.setitem(Q._win, "brush_bg", 1)
    assert Q.apply_theme(True) is True
    assert Q._win["dark"] is True
    assert Q._win["colors"]["bg"] == Q.theme_colors(True)["bg"]
    assert calls["n"] == 1


def test_apply_theme_noop_when_unchanged(monkeypatch):
    """同一主题重复调用不该重建画刷（每次唤出都重建会白扔句柄）。"""
    calls = {"n": 0}
    monkeypatch.setattr(Q, "_rebuild_brushes", lambda: calls.__setitem__("n", calls["n"] + 1) or True)
    monkeypatch.setitem(Q._win, "dark", True)
    monkeypatch.setitem(Q._win, "colors", Q.theme_colors(True))
    monkeypatch.setitem(Q._win, "brush_bg", 1)
    assert Q.apply_theme(True) is False
    assert calls["n"] == 0


def test_apply_theme_without_recreate_only_records():
    """recreate=False 只记状态（建窗之前还没有 GDI 句柄）。"""
    Q._win["dark"] = False
    Q._win["brush_bg"] = None
    assert Q.apply_theme(True, recreate=False) is True
    assert Q._win["dark"] is True
    assert Q._win["colors"]["bg"] == Q.theme_colors(True)["bg"]


def test_show_realigns_theme_before_display():
    """每次唤出前必须校准主题——用户在设置里切了深浅，输入条不能还显示旧色。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    head = src[src.index("def _show("):]
    head = head[:head.index("def _do_submit")]
    assert "apply_theme(dark_theme())" in head
    assert "InvalidateRect" in head, "换色后必须重画，否则窗口仍是旧配色"


def test_config_accepts_dark_mode_key():
    """保存入口必须接住 dark_mode（否则前端写了也落不了盘）。"""
    src = open(os.path.join(ROOT, "routes", "b_admin.py"), encoding="utf-8").read()   # config 域（_mutate_ui）仍在 b_admin
    assert '"dark_mode" in data' in src
    assert 'ui6["dark_mode"]' in src or '_ui6["dark_mode"]' in src


def test_frontend_syncs_dark_mode_to_config():
    """前端 applyDarkMode 要把主题写到后端（原生窗口唯一的主题来源）。"""
    js = open(os.path.join(ROOT, "js", "11-workspace-kb-study.js"), encoding="utf-8").read()
    assert "dark_mode: !!on" in js
    # 启动回放不该反复打后端
    assert 'applyDarkMode(localStorage.getItem("darkMode")==="1", true)' in js


def test_paint_uses_theme_colors_not_literals():
    """绘制层不许再写死颜色常量（否则「跟随主题」只改一半）。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    body = src[src.index("def _paint("):src.index("def _hide(")]
    assert '_col("fg")' in body or '_col("fg_dim")' in body
    for bad in ("_BG", "_PANEL", "_LINE", "_FG", "_FG_DIM", "_EDIT_BG"):
        assert ("SetTextColor(hdc, %s)" % bad) not in body
        assert ("SetBkColor(hdc, %s)" % bad) not in body


# ══════ v1.0.810：胶囊圆角 + 关闭按钮 ══════
# 用户原话：「小窗整体圆润一点 像胶囊一样」「小窗没有关闭按钮」

def test_corner_radius_is_capsule_scale():
    """圆角要按高度算（胶囊感），不能还是固定的 14px。"""
    r = Q.corner_radius(692, 132, 96)
    assert r > 30, "136 高的窗口圆角至少要 30px 才有胶囊感，实际 %s" % r
    assert r <= 132 // 2, "圆角不能超过半高（超了会被裁成椭圆）"


def test_corner_radius_scales_with_dpi():
    assert Q.corner_radius(1038, 198, 144) > Q.corner_radius(692, 132, 96)


def test_corner_radius_never_exceeds_half_window():
    """极端尺寸（很矮的窗口）下圆角必须夹紧，否则 region 算出来是空。"""
    r = Q.corner_radius(200, 40, 96)
    assert r <= 20


def test_corner_radius_has_floor():
    assert Q.corner_radius(2000, 2000, 96) >= Q._RADIUS


def test_layout_has_close_rect():
    lay = Q.layout(692, 132)
    assert "close" in lay
    l, t, r, b = lay["close"]
    assert r > l and b > t


def test_close_is_at_top_right_and_clear_of_hotkey():
    w, h = 692, 132
    lay = Q.layout(w, h)
    assert lay["close"][2] <= w, "关闭钮不能超出窗口右边界"
    assert lay["hotkey"][2] <= lay["close"][0], "热键胶囊要给关闭钮让位，不能重叠"


def test_close_rect_matches_layout():
    assert Q.close_rect(692, 132) == Q.layout(692, 132)["close"]


def test_hit_close_inside():
    w, h = 692, 132
    l, t, r, b = Q.close_rect(w, h)
    assert Q.hit_close((l + r) // 2, (t + b) // 2, w, h)


def test_hit_close_outside():
    w, h = 692, 132
    assert not Q.hit_close(20, 100, w, h), "点输入区不该被当成点关闭"


def test_hit_close_has_padding():
    """命中区四周放宽 4px：小方块不要求精准戳中。"""
    w, h = 692, 132
    l, t, _r, _b = Q.close_rect(w, h)
    assert Q.hit_close(l - 3, t + 2, w, h)


def test_hit_close_not_triggered_by_body_click():
    """正文/提示行任意点都不该收起输入条（避免误触）。"""
    w, h = 692, 132
    for x, y in ((40, 110), (300, 60), (600, 120)):
        assert not Q.hit_close(x, y, w, h), (x, y)


def test_close_text_is_multiplication_sign():
    assert Q.CLOSE_TEXT == "\u00d7"


def test_pad_leaves_room_for_capsule_corners():
    """胶囊圆角要留出转角：内容左边距不能太小（否则 logo 落在圆角弧外被裁）。"""
    lay = Q.layout(692, 132)
    r = Q.corner_radius(692, 132, 96)
    assert lay["logo"][0] >= r * 0.35, "logo 离左边太近会被圆角切掉"


def test_wndproc_handles_lbuttonup():
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    body = src[src.index("def _wndproc("):src.index("_WNDPROC = None")]
    assert "WM_LBUTTONUP" in body and "hit_close" in body
    assert "_hide()" in body


def test_paint_draws_close_button():
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    assert "_draw_close_button" in src
    body = src[src.index("def _draw_close_button"):]
    body = body[:body.index("# ══════ 绘制")]
    assert "CLOSE_TEXT" in body


def test_radius_ratio_is_capsule_like():
    """比例本身要够圆（回归护栏：别被人顺手调回 0.1）。"""
    assert Q._RADIUS_RATIO >= 0.3


def test_reply_popup_route_gated_by_quick_input():
    """v1.0.830：/api/reply-popup 必须查 quick_input 开关（源码锁）。

    旧代码无条件 show()：用户关掉开关后前端 800ms 推送仍把任务正文弹成浮窗，
    还连带 toast 的 skip_if_popup 误判「浮窗在」跳过系统通知——两头落空。
    """
    src = open(os.path.join(ROOT, "routes", "b_desktop.py"), encoding="utf-8").read()
    seg = src[src.index("def api_reply_popup("):]
    seg = seg[:seg.index("def ", 10)]
    assert "quick_input" in seg and "enabled()" in seg, \
        "浮窗路由必须先过 quick_input.enabled() 守卫"
    assert seg.index("enabled()") < seg.index("reply_popup.show"), \
        "守卫必须在 show 之前"


def test_config_off_stops_quick_input():
    """v1.0.830：保存配置关掉开关要立即 stop()（源码锁）。

    旧代码只走 ensure_started()（开着才建窗），关掉时什么都不做——热键仍
    注册着（按下无反应但组合键被占用）、泵线程照跑。stop() 幂等收口。
    """
    src = open(os.path.join(ROOT, "routes", "b_admin.py"), encoding="utf-8").read()   # config 域（_mutate_ui）仍在 b_admin
    seg = src[src.index('if "quick_input" in data or "quick_input_hotkey" in data'):]
    seg = seg[:seg.index("if any(")]
    assert ".stop()" in seg, "关掉开关必须调 quick_input.stop()（卸热键+停线程+销毁窗）"
    # 顺序锁：stop 分支在 ensure_started 之前——注释里也出现 ensure_started
    # 字样，取实际调用行（带 _qi. 前缀）比较
    assert seg.index("_qi.stop()") < seg.index("_qi.ensure_started()"), \
        "先判关（stop）再判开（ensure_started）"


def test_spawn_reply_panel_gated():
    """v1.0.830：_spawn_reply_panel 也要过 enabled()（popup() 测试按钮绕过
    enabled 唤出输入条的场景下，回车不该把伴生浮窗带出来）。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    seg = src[src.index("def _spawn_reply_panel"):]
    seg = seg[:seg.index("def ", 10)]
    assert "enabled()" in seg and seg.index("enabled()") < seg.index("reply_popup.show")


def test_rebuild_brushes_releases_old_gdi_objects():
    """v1.0.830 修 GDI 泄漏（源码锁）：_rebuild_brushes 必须先 DeleteObject 旧
    brush/pen 再建新的——旧实现每次换主题漏 6 个 GDI 对象，GDI 句柄进程上限
    10000，长期挂机+频繁切主题耗干配额后自绘界面画不出（白块）。"""
    src = open(os.path.join(ROOT, "desktop", "quick_input.py"), encoding="utf-8").read()
    seg = src[src.index("def _rebuild_brushes"):]
    seg = seg[:seg.index("def ", 10)]
    # 跳过 docstring（注释里也提到 CreateSolidBrush），取函数体代码比较
    body = seg[seg.index('"""', seg.index('"""') + 3) + 3:]
    assert "DeleteObject" in body, "重建前必须释放旧 GDI 对象"
    assert body.index("DeleteObject") < body.index("CreateSolidBrush"), \
        "先释放旧对象再建新的（顺序反了会让正在画的帧拿到已删句柄）"


def test_reply_popup_rebuild_brushes_releases_old():
    """v1.0.830：reply_popup 同款 GDI 泄漏锁——换主题漏 10 个对象/次。
    释放集中在 _delete_gdi 辅助函数（DeleteObject 在那里），重建前逐 key 调它。"""
    src = open(os.path.join(ROOT, "desktop", "reply_popup.py"), encoding="utf-8").read()
    seg = src[src.index("def _rebuild_brushes"):]
    seg = seg[:seg.index("def ", 10)]
    body = seg[seg.index('"""', seg.index('"""') + 3) + 3:]
    assert "_delete_gdi(" in body, "重建前必须逐 key 释放旧 GDI 对象"
    assert body.index("_delete_gdi(") < body.index("CreateSolidBrush"), \
        "先释放旧对象再建新的"
    # _delete_gdi 本体必须真的 DeleteObject（且置 None 防重复释放）
    dg = src[src.index("def _delete_gdi"):]
    dg = dg[:dg.index("def ", 10)]
    assert "DeleteObject" in dg and "_win[key] = None" in dg
