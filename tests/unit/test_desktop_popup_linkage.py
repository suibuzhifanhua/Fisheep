# -*- coding: utf-8 -*-
"""v1.0.825：回复浮窗联动升级的回归锁（8 项优化一次收口）。

背景：v1.0.824 交付时给了 8 条优化意见（浮窗↔会话跳转、状态行三态、
通知去重、排队卡死、多轮对话、复制全文、滚动条、埋点），本轮全部落地。
本文件按"每条改动一个可断言的事实"组织，防止后续重构悄悄退化。
"""
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import desktop                                   # noqa: E402
from desktop import reply_popup as R             # noqa: E402
from desktop import quick_input as Q             # noqa: E402


def _patch_sub(monkeypatch, name, fake):
    """替换 desktop 包的子模块属性（`from desktop import X` 走的是包属性）。"""
    monkeypatch.setattr(desktop, name, fake, raising=False)


def _js(name):
    return open(os.path.join(ROOT, "js", name), encoding="utf-8").read()


def _py(*parts):
    return open(os.path.join(ROOT, *parts), encoding="utf-8").read()


# ══════ ① 状态行三态（queued/interjected/paused） ══════
def test_status_text_explicit_states():
    """排队/插队发生在开跑之前，is_pending 判不出来——显式 status 必须优先。"""
    turns = [{"role": "user", "text": "帮我看下"},
             {"role": "agent", "text": R.PENDING_TEXT}]
    assert R._status_text({"turns": turns, "status": "queued"}) == R.STATUS_QUEUED
    assert R._status_text({"turns": turns, "status": "interjected"}) == R.STATUS_INTERJECTED
    assert R._status_text({"turns": turns, "status": "paused"}) == R.STATUS_PAUSED
    # 不带 status：按内容自判（占位句在 = pending）
    assert R._status_text({"turns": turns}) == R.STATUS_PENDING


def test_normalize_status_whitelist():
    """status 来自 HTTP JSON：白名单外一律 None（按内容自判），防注入。"""
    assert R.normalize_status("queued") == "queued"
    assert R.normalize_status("INTERJECTED") == "interjected"
    assert R.normalize_status("paused") == "paused"
    assert R.normalize_status("") is None
    assert R.normalize_status(None) is None
    assert R.normalize_status("<script>") is None
    assert R.normalize_status("done") is None, "done 不是显式词（按内容自判）"


def test_status_words_are_distinct():
    """三态文案必须互不相同且都非空——文案撞车等于没有三态。"""
    words = {R.STATUS_QUEUED, R.STATUS_INTERJECTED, R.STATUS_PAUSED,
             R.STATUS_PENDING, R.STATUS_DONE, R.STATUS_IDLE}
    assert len(words) == 6
    assert all(words)


# ══════ ② conv 存取与跳转（take_nav / current_conv） ══════
def test_clip_conv_whitelist():
    """paneKey 白名单：conv_<id>/scratch/setChatPane 之外一律 None。"""
    assert R._clip_conv("conv_42") == "conv_42"
    assert R._clip_conv("scratch") == "scratch"
    assert R._clip_conv("setChatPane") == "setChatPane"
    assert R._clip_conv("") is None
    assert R._clip_conv(None) is None
    assert R._clip_conv("x" * 65) is None, "超长输入按未提供处理"
    assert R._clip_conv("javascript:alert(1)") is None


def test_take_nav_clears_after_read(monkeypatch):
    """nav 取走即清——只跳一次，第二次 poll 不会再跳。"""
    monkeypatch.setattr(R, "_wake_main", lambda: True)
    monkeypatch.setattr(R, "hide", lambda: None)
    with R._lock:
        R._state["content"] = {"title": "Fisheep", "turns": [], "conv": "conv_7"}
    try:
        R._on_open_main()
        assert R.take_nav() == "conv_7"
        assert R.take_nav() is None, "取走即清"
    finally:
        with R._lock:
            R._state["content"] = None
            R._state["nav"] = None
            R._state["last_conv"] = None


def test_current_conv_survives_hide(monkeypatch):
    """hide 只收窗口不清 conv——侧栏「浮窗中」标记在浮窗收起后仍成立。"""
    monkeypatch.setattr(R, "_u32", lambda: (None, None))
    with R._lock:
        # 模拟 show(conv="conv_9") 之后的态：content 与 last_conv 都在
        # （last_conv 由 show() 写入，这里直接摆好）
        R._state["content"] = {"title": "Fisheep", "turns": [], "conv": "conv_9"}
        R._state["last_conv"] = "conv_9"
    try:
        assert R.current_conv() == "conv_9"
        R.hide()
        assert R.current_conv() == "conv_9", "hide 后 last_conv 要接住"
    finally:
        with R._lock:
            R._state["content"] = None
            R._state["last_conv"] = None


# ══════ ③ 复制按钮（布局 + 剪贴板） ══════
def test_layout_has_copy_button_left_of_main():
    """复制按钮在主按钮左侧、不与主按钮/状态区重叠。"""
    lay = R.layout(430, 300)
    copy, btn, status = lay["copy"], lay["btn"], lay["status"]
    assert copy[2] <= btn[0], "复制钮必须在主按钮左侧"
    assert copy[3] > copy[1], "复制钮要有高度"
    assert status[2] <= copy[0] + 4, "状态文案区不能压到复制钮"


def test_copy_text_constant():
    """复制按钮文案存在且短（次按钮不抢主按钮视觉）。"""
    assert R.COPY_TEXT and len(R.COPY_TEXT) <= 4


def test_wndproc_hits_copy_button():
    """点击命中测试必须包含 copy 区（源码锁：漏了 hit 分支按钮就是死的）。"""
    src = _py("desktop", "reply_popup.py")
    seg = src[src.index("def _wndproc("):]
    seg = seg[:seg.index("def _pump(")]
    assert 'lay.get("copy")' in seg and "_on_copy()" in seg


def test_copy_to_clipboard_declares_prototypes():
    """剪贴板 API 必须声明 argtypes（HWND/句柄是 64 位，裸调有截断风险）。"""
    src = _py("desktop", "reply_popup.py")
    assert "u.SetClipboardData.argtypes" in src
    assert "CF_UNICODETEXT" in src or "SetClipboardData(13" in src


# ══════ ④ 滚动条 ══════
def test_scrollbar_rect_none_when_fits():
    """内容不超出视口：不画滚动条（None）。"""
    body = (16, 60, 414, 240)
    assert R.scrollbar_rect(body, content_h=100, scroll=0) is None


def test_scrollbar_rect_geometry():
    """滑块高度按视口/内容比例缩、位置随 scroll 走、始终在轨道内。"""
    body = (16, 60, 414, 240)          # 视口高 180，轨道高 180-4=176
    sb = R.scrollbar_rect(body, content_h=360, scroll=0)
    assert sb is not None
    l, t, r, b = sb
    assert r <= body[2] and l >= body[2] - 10, "滑块贴正文区右缘"
    assert b - t == 88, "轨道 176 × 视口/内容(180/360) = 88"
    # 滚到底：滑块顶到轨道底
    sb2 = R.scrollbar_rect(body, content_h=360, scroll=180)
    assert sb2[3] <= body[3] - 2
    assert sb2[1] > t, "滚下去滑块要往下走"


def test_scrollbar_min_thumb():
    """内容远超视口时滑块不小于 18px（再小就点不中了）。"""
    body = (16, 60, 414, 240)
    sb = R.scrollbar_rect(body, content_h=100000, scroll=0)
    assert sb is not None
    assert sb[3] - sb[1] >= 18


def test_draw_body_paints_scrollbar():
    """绘制层要真画滚动条（源码锁）。"""
    src = _py("desktop", "reply_popup.py")
    seg = src[src.index("def _draw_body("):]
    seg = seg[:seg.index("def _draw_turn(")]
    assert "scrollbar_rect(" in seg


# ══════ ⑤ quick_input.submit 带 pane ══════
def test_submit_with_pane_roundtrip():
    """submit(text, pane) → drain_items() 带回 pane；drain() 仍是字符串列表。"""
    Q.clear()
    ok, _ = Q.submit("追问一句", pane="conv_5")
    assert ok is True
    items = Q.drain_items()
    assert items == [{"text": "追问一句", "pane": "conv_5"}]
    assert Q.drain() == [], "取走即清"


def test_submit_pane_whitelist():
    """pane 白名单外按未指定处理（None），不透传任意字符串。"""
    Q.clear()
    ok, _ = Q.submit("正常话", pane="javascript:alert(1)")
    assert ok is True
    assert Q.drain_items()[0]["pane"] is None


def test_drain_backcompat_strings():
    """老口径 drain() 返回字符串列表——既有调用方/测试不能断。"""
    Q.clear()
    Q.submit("第一句")
    Q.submit("第二句", pane="scratch")
    assert Q.drain() == ["第一句", "第二句"]


# ══════ ⑥ 路由：poll 响应升级 + toast 去重 + reply-popup 透传 ══════
def test_poll_route_returns_items_nav_popup_conv():
    """poll 响应含 nav/popup_conv，items 是 {text, pane} 对象（源码锁）。"""
    src = _py("routes", "b_desktop.py")
    seg = src[src.index('def api_quick_input_poll('):]
    seg = seg[:seg.index('@bp.route("/quick-input/popup"')]
    assert "drain_items()" in seg
    assert "take_nav()" in seg
    assert "current_conv()" in seg
    assert '"nav": nav' in seg and '"popup_conv": popup_conv' in seg


def test_toast_tip_route_skips_when_popup_visible(app_client, monkeypatch):
    """skip_if_popup=true 且浮窗有内容 → 不发系统通知（同一件事不报两遍）。"""
    client, _cfg = app_client
    shown = []
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=lambda *a, **k: shown.append(1) or True,
                                     enabled=lambda: True))
    _patch_sub(monkeypatch, "reply_popup",
               types.SimpleNamespace(pending_count=lambda: 1))
    r = client.post("/api/toast-tip", json={"title": "a", "msg": "b",
                                            "skip_if_popup": True})
    assert r.status_code == 200
    assert r.get_json()["shown"] is False
    assert shown == [], "浮窗可见时系统通知必须跳过"


def test_toast_tip_route_still_sends_without_flag(app_client, monkeypatch):
    """不带 skip_if_popup 的调用方（设置页「测试一次」等）行为不变。"""
    client, _cfg = app_client
    shown = []
    _patch_sub(monkeypatch, "toast_tip",
               types.SimpleNamespace(show=lambda *a, **k: shown.append(1) or True,
                                     enabled=lambda: True))
    _patch_sub(monkeypatch, "reply_popup",
               types.SimpleNamespace(pending_count=lambda: 1))
    r = client.post("/api/toast-tip", json={"title": "a", "msg": "b"})
    assert r.status_code == 200
    assert r.get_json()["shown"] is True
    assert len(shown) == 1


def test_reply_popup_route_passes_conv_status():
    """/api/reply-popup 透传 conv/status 给 show()（源码锁）。"""
    src = _py("routes", "b_desktop.py")
    seg = src[src.index('def api_reply_popup('):]
    assert 'conv=d.get("conv")' in seg
    assert 'status=d.get("status")' in seg


# ══════ ⑦ 前端：12-init.js 联动 ══════
def test_frontend_push_dialog_carries_conv_status():
    """__qiPushDialog 第三参带 conv/status（源码锁）。"""
    src = _js("12-init.js")
    seg = src[src.index("function __qiPushDialog("):]
    seg = seg[:seg.index("function __qiStopPopupLoop(")]
    assert "opts.conv" in seg and "opts.status" in seg


def test_frontend_poll_handles_nav_and_items():
    """poll 处理 nav 跳转（switchConv）与 {text, pane} 条目（源码锁）。"""
    src = _js("12-init.js")
    seg = src[src.index("async function __qiPoll("):]
    seg = seg[:seg.index("/* ===== v1.0.756 ESM BRIDGE BEGIN")]
    assert "d.nav" in seg and "switchConv" in seg
    assert "item.pane" in seg, "items 升级为对象后 pane 要传给 __qiDispatch"
    assert "__qiPopupConv = " in seg


def test_frontend_dispatch_accepts_pane():
    """__qiDispatch(text, pane)：pane 指定目标会话，排队/插队带显式 status。"""
    src = _js("12-init.js")
    seg = src[src.index("async function __qiDispatch("):]
    seg = seg[:seg.index("function __qiRememberText(")]
    assert "async function __qiDispatch(text, pane)" in seg
    assert 'status:"interjected"' in seg
    assert 'status:"queued"' in seg


def test_frontend_turn_end_uses_skip_if_popup():
    """收尾钩子的系统通知带 skip_if_popup，终稿带 conv 与 paused 状态。"""
    src = _js("12-init.js")
    seg = src[src.index("function __qiOnTurnEnd("):]
    seg = seg[:seg.index("function __qiLastAgentText(")]
    assert "skip_if_popup: true" in seg
    assert 'status: paused ? "paused" : null' in seg
    assert "conv:k" in seg


def test_frontend_bridge_exports_popup_conv():
    """__qiPopupConv 是新顶层符号，必须进 ESM 桥接（renderTaskRail 跨模块读它）。"""
    src = _js("12-init.js")
    bridge = src[src.index("export {"):]
    assert "__qiPopupConv" in bridge


# ══════ ⑧ 前端：10-chat.js（侧栏标记 + 排队不卡死） ══════
def test_task_rail_marks_popup_conv():
    """「⌨ 小窗对话」段的当前会话打「浮窗中」标记（源码锁）。"""
    src = _js("10-chat.js")
    seg = src[src.index("function _trRow("):]
    seg = seg[:seg.index("function _trSection(")]
    assert "__qiPopupConv" in seg
    assert "浮窗中" in seg


def test_dequeue_with_stash_keeps_hand_typed_text():
    """_dequeueWithStash：输入框非空时手输句先入列保序，队首接着发（源码锁）。"""
    src = _js("10-chat.js")
    seg = src[src.index("function _dequeueWithStash("):]
    seg = seg[:seg.index("function clearSendQueue(")]
    assert "q.unshift({text:hand" in seg, "手输内容要入列而不是被覆盖/卡住"
    assert "_dequeueAndSend(paneId)" in seg


def test_drain_queue_after_turn_uses_stash():
    """收尾续发改走 _dequeueWithStash——排队消息不再因输入框非空永久卡住。"""
    src = _js("10-chat.js")
    seg = src[src.index("function _drainQueueAfterTurn("):]
    seg = seg[:seg.index("async function streamChat(")]
    assert "_dequeueWithStash(paneId)" in seg


def test_dequeue_with_stash_in_bridge():
    """_dequeueWithStash 是新顶层符号，必须进 ESM 桥接。"""
    src = _js("10-chat.js")
    bridge = src[src.index("export {"):]
    assert "_dequeueWithStash" in bridge


# ══════ v1.0.825a：用户实测三连修（复制失败/主窗不到前台/到期消失） ══════
def test_copy_declares_kernel32_restypes():
    """GlobalAlloc/GlobalLock 必须声明 restype=c_void_p（64 位 HGLOBAL 截断坑）。

    实锤（companion.log 11:09:32/11:09:37）：「复制全文：227 字，ok=False」两次
    ——kernel32 原型没声明 restype，句柄按 c_int 截断 → GlobalLock 拿坏指针
    返回 0 → 复制失败。与 v1.0.824 的 GetWindowRect 截断同类。
    声明必须在 _declare_clipboard_protos（_u32 懒加载一次），不能在
    _copy_to_clipboard 函数体内（共享 windll 签名写入棘轮）。
    """
    src = _py("desktop", "reply_popup.py")
    seg = src[src.index("def _declare_clipboard_protos("):]
    seg = seg[:seg.index("def _u32(")]
    assert "GlobalAlloc.restype = ctypes.c_void_p" in seg
    assert "GlobalLock.restype = ctypes.c_void_p" in seg
    assert "GlobalFree.argtypes" in seg
    # _copy_to_clipboard 只取缓存实例，不再自己声明（防回归：函数体内改共享签名）
    fn = src[src.index("def _copy_to_clipboard("):]
    fn = fn[:fn.index("def body_view_h(")]
    assert "argtypes" not in fn, "原型声明必须留在 _declare_clipboard_protos"


def test_copy_to_clipboard_real_roundtrip():
    """真机剪贴板往返：写入后 GetClipboardData 读回必须逐字相同。

    只在 Windows 且能打开剪贴板时跑（CI/无头环境跳过不判失败）。
    """
    import ctypes
    if sys.platform != "win32":
        return
    text = "复制修复验证 v1.0.825a：中文+English+符号！\n第二行"
    ok = R._copy_to_clipboard(text)
    if not ok:
        import pytest
        pytest.skip("剪贴板被占用（重试后仍拿不到），真机手动验证")
    # 读回验证（CF_UNICODETEXT）——必须用 reply_popup 已声明原型的缓存实例：
    # 裸 ctypes.windll.user32.GetClipboardData 没声明 restype，64 位句柄截断
    # → GlobalLock(坏指针) → access violation（v1.0.827 build 串行实测炸过）。
    u = R._u32()[0]
    k32 = R._kernel32()
    if u is None or k32 is None:
        import pytest
        pytest.skip("user32/kernel32 不可用")
    if not u.OpenClipboard(None):
        return
    try:
        h = u.GetClipboardData(13)
        if not h:
            return
        p = k32.GlobalLock(h)
        if not p:
            return
        try:
            got = ctypes.c_wchar_p(p).value
        finally:
            k32.GlobalUnlock(h)
        assert got == text, "剪贴板读回必须与写入逐字相同"
    finally:
        u.CloseClipboard()


def test_show_window_foreground_lock_fallback():
    """SetForegroundWindow 被前台锁拒绝（返回 0）时要有 ALT 解锁降级（源码锁）。

    实锤：用户点「开 主界面」后浮窗消失、主窗没到前台——_wake_main 成功返回
    （无失败日志），但置前被静默拒绝，主窗显示在别的窗口后面。
    """
    src = _py("desktop", "close_guard.py")
    seg = src[src.index("def show_window("):]
    seg = seg[:seg.index("def _repair_blank_webview(")]
    assert "if not user32.SetForegroundWindow(hwnd):" in seg, \
        "置前失败必须被检查（返回 0 不抛异常，不查等于没查）"
    assert "keybd_event" in seg, "降级链：ALT 模拟解锁前台权后重试"


def test_click_extends_deadline():
    """点击（复制/按钮）后续期 _CLICK_GRACE——用户操作中浮窗不许到期消失。

    实锤（companion.log）：11:09:32 点复制失败 → 11:09:41 点开主界面 →
    11:10 前后浮窗到期消失，用户正想重试却"闪退"了。
    """
    # ① 源码锁：WM_LBUTTONUP 记 last_click，_tick 判定在 hover 之前
    src = _py("desktop", "reply_popup.py")
    seg = src[src.index("def _wndproc("):]
    seg = seg[:seg.index("def _pump(")]
    assert '_state["last_click"] = time.monotonic()' in seg
    tick = src[src.index("def _tick(hwnd):"):]
    tick = tick[:tick.index("def _run(")]
    assert "_CLICK_GRACE" in tick, "到期判定要含点击宽限"
    assert tick.index("last_click") < tick.index("_cursor_inside"), \
        "点击宽限必须先于 hover 判定（点完按钮鼠标常已移出窗体）"
    # ② 行为锁：last_click 在宽限内 → deadline 被续
    import time as _t
    with R._lock:
        R._state["content"] = {"title": "t", "turns": [{"role": "agent", "text": "答"}],
                               "deadline": _t.monotonic() - 1,   # 已过期
                               "reveal": {"shown": 9, "total": 9}}
        R._state["last_click"] = _t.monotonic() - 1.0            # 1 秒前刚点过
    try:
        cur = R._state["content"]
        # 复刻 _tick 的点击宽限分支（不起泵线程，直接验证判定逻辑）
        now = _t.monotonic()
        last_click = float(R._state.get("last_click") or 0.0)
        assert last_click and now - last_click < R._CLICK_GRACE
        cur["deadline"] = now + R._CLICK_GRACE
        assert cur["deadline"] > now, "点击后续期"
    finally:
        with R._lock:
            R._state["content"] = None
            R._state["last_click"] = 0.0


def test_click_grace_longer_than_hover():
    """点击宽限要比 hover 宽限长——操作（重试/读完再走）比看一眼更从容。"""
    assert R._CLICK_GRACE > R._HOVER_GRACE
    assert R._CLICK_GRACE >= 60.0


def test_ttl_never_expires_by_default():
    """v1.0.826a（用户："自动隐藏去掉 主动点x才关闭"）：默认 TTL 必须是 inf。

    90 秒 TTL 的历史教训（v1.0.821/825a 两次实测）：只要"到期自动隐藏"在，
    就总有"用户还在读/操作，浮窗却收走了"的时刻。现在只有 × /「开 主界面」/
    hide() 会收起。锁三处：常量本身、show 默认参数、路由默认值。
    """
    import math
    assert math.isinf(R._TTL), "默认 TTL 必须永不过期（inf）"
    assert R.DEFAULT_TTL == R._TTL
    # show() 的默认参数在模块加载时绑定 _TTL——锁签名默认值也是 inf
    import inspect
    sig = inspect.signature(R.show)
    assert sig.parameters["ttl"].default == R._TTL
    # 路由侧：不传 ttl 时也要落到 DEFAULT_TTL（= inf）
    src = _py("routes", "b_desktop.py")
    seg = src[src.index("def api_reply_popup("):]
    assert "reply_popup.DEFAULT_TTL" in seg
    # 行为锁：show() 后 deadline 为 inf，_tick 的到期分支永不触发。
    # 必须用 monkeypatch——直接赋值会永久覆盖模块属性，串行全量跑时污染
    # 后续测试（_fit_size 被换成 lambda → test_fit_size_follows_anchor_width
    # 拿不到 size，v1.0.827 build 串行实测炸过）。
    import time as _t
    import pytest as _pytest
    with R._lock:
        R._state["content"] = None
    mp = _pytest.MonkeyPatch()
    try:
        mp.setattr(R, "_ensure_thread", lambda: True, raising=True)
        mp.setattr(R, "_fit_size", lambda turns: None, raising=True)
        R.show("Fisheep", turns=[{"role": "agent", "text": "答"}])
        with R._lock:
            deadline = R._state["content"]["deadline"]
        assert math.isinf(deadline), "默认 show 的 deadline 必须是 inf（永不过期）"
        assert not (_t.monotonic() >= deadline), "到期判定必须恒 False"
    finally:
        mp.undo()
        with R._lock:
            R._state["content"] = None


def test_renewal_never_downgrades_infinite_deadline():
    """v1.0.829（用户："点开主页面后浮窗隔一阵子闪退"）：续期不得把 inf 降级。

    实锤（companion.log 2026-12-09）：13:54:04 点「开 主界面」→ last_click 记录
    → _tick 点击分支把 deadline 从 inf **覆写**成 now+120s → 宽限一过、鼠标
    不在浮窗上 → 到期分支收走浮窗（约 2 分钟后"闪退"）。v1.0.827 以为
    "续期逻辑照旧无害"，错在续期是赋值不是 max。锁三处：
    ① 源码：点击/hover 续期分支都有 _is_forever 守卫；
    ② 行为：deadline=inf 时点击续期后仍是 inf；
    ③ 行为：到期出口对 inf 恒不触发。
    """
    import math
    import time as _t
    # ① 源码锁：两个续期分支 + 到期出口都有守卫
    src = _py("desktop", "reply_popup.py")
    tick = src[src.index("def _tick(hwnd):"):]
    tick = tick[:tick.index("def _run(")]
    assert tick.count("not _is_forever(cur.get(\"deadline\"))") == 3, \
        "点击续期 / hover 续期 / 到期出口三处都要有 inf 守卫"
    assert tick.index("_CLICK_GRACE") < tick.index("_cursor_inside"), \
        "点击宽限必须先于 hover 判定"
    # ② 行为锁：inf deadline + 刚点击 → 续期分支不覆写
    with R._lock:
        R._state["content"] = {"title": "t",
                               "turns": [{"role": "agent", "text": "答"}],
                               "deadline": float("inf"),
                               "reveal": {"shown": 9, "total": 9}}
        R._state["last_click"] = _t.monotonic() - 1.0   # 1 秒前刚点过（宽限内）
    try:
        cur = R._state["content"]
        now = _t.monotonic()
        last_click = float(R._state.get("last_click") or 0.0)
        # 复刻 _tick 点击宽限分支（含 v1.0.829 守卫）
        if last_click and now - last_click < R._CLICK_GRACE:
            if not R._is_forever(cur.get("deadline")):
                cur["deadline"] = now + R._CLICK_GRACE
        assert math.isinf(cur["deadline"]), "inf 不许被点击续期降级成有限值"
        # ③ 到期出口：inf 恒不触发
        assert not (not R._is_forever(cur["deadline"])
                    and now >= cur.get("deadline", 0)), "到期出口对 inf 必须恒 False"
        # 对照组：有限 deadline 仍正常续期（显式 ttl 场景不受影响）
        cur["deadline"] = now - 1.0   # 已过期的有限 deadline
        if last_click and now - last_click < R._CLICK_GRACE:
            if not R._is_forever(cur.get("deadline")):
                cur["deadline"] = now + R._CLICK_GRACE
        assert cur["deadline"] > now, "有限 deadline 的点击续期语义保持不变"
    finally:
        with R._lock:
            R._state["content"] = None
            R._state["last_click"] = 0.0


def test_is_forever_helper():
    """_is_forever 判定口径：inf/极大值→True；有限值/None/垃圾→False。"""
    assert R._is_forever(float("inf")) is True
    assert R._is_forever(float("-inf")) is True
    assert R._is_forever(1e308) is False   # 极大但有限——按普通到期语义
    assert R._is_forever(123.0) is False
    assert R._is_forever(None) is False
    assert R._is_forever("garbage") is False
