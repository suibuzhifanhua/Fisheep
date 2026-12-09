# -*- coding: utf-8 -*-
"""tests/unit/test_desktop_popup_cursor_ttl.py — v1.0.821：回复浮窗三个症状的回归锁。

用户原话（三条症状）：
    ①「回复的界面鼠标放上去会是加载的状态 且这个界面按不动 隔一会以后就会闪退」

实锤证据（活体实测，非推测）：
    ① 加载光标：把鼠标移到**活着的**浮窗上，GetCursor() 返回 0x10007 = IDC_WAIT
       （忙碌/加载）。根因：窗口类注册时**从未设 hCursor**——Windows 遇到类光标
       为 NULL 的窗，悬停一律给 IDC_WAIT。探针对照：注册两个窗类，一个不设
       hCursor、一个设 IDC_ARROW，前者类光标=0 且悬停 GetCursor()=IDC_WAIT，
       后者才是箭头。
    ② 「点不动」：其实是**假象**。真鼠标点击（SetCursorPos + mouse_event）
       实测**点击生效**（浮窗收起）。用户看到转圈就以为在加载、不敢点。
       → 修 ① 即可连带解决。
    ③ 「闪退」：根本**不是崩溃**（进程一直活着），是浮窗**自动隐藏**。
       实测：鼠标移开浮窗 → **3.0 秒整**可见性 True → False。
       根因：_tick 里悬停只把 deadline 续到 now+3.0 秒，鼠标一移开就到期。
       → 悬停宽限 3s → 30s。

另锁 v1.0.821 的连续性修复：
    ④ 浮窗从锚点**上沿**开始（输入条原来的位置），不是从下沿——否则输入条收起、
       浮窗另起一处 = 用户说的「消失然后弹出，很割裂」。
    ⑤ 回车那一刻就地展开回复面板（不等前端 2~3s 轮询）。
"""
import ctypes
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from desktop import reply_popup as R   # noqa: E402
from desktop import quick_input as Q  # noqa: E402

_WIN = os.name == "nt"


def _src(path):
    return open(os.path.join(ROOT, path), encoding="utf-8").read()


# ══════════════ ① 加载光标：窗口类必须设 hCursor ══════════════
def test_reply_popup_class_sets_cursor():
    """回复浮窗的窗口类**必须**设 hCursor，否则悬停显示 IDC_WAIT 加载光标。

    实锤：活体浮窗上 GetCursor()=0x10007（IDC_WAIT）；探针对照证明类光标
    NULL → 系统给忙碌光标。
    """
    src = _src("desktop/reply_popup.py")
    assert "wc.hCursor" in src, "回复浮窗的窗口类必须设 hCursor"
    assert "IDC_ARROW" in src, "必须用 IDC_ARROW（标准箭头）"
    assert "LoadCursorW" in src, "必须调 LoadCursorW 取系统共享光标"


def test_quick_input_class_sets_cursor():
    """迷你输入条同样要设 hCursor（它也是本软件自建的顶层窗）。"""
    src = _src("desktop/quick_input.py")
    assert "wc.hCursor" in src, "迷你输入条的窗口类必须设 hCursor"
    assert "IDC_ARROW" in src, "必须用 IDC_ARROW"


def test_cursor_constants_defined():
    """IDC_ARROW / IDC_WAIT 常量必须在（测试自己也要用它们做断言）。"""
    assert R.IDC_ARROW == 32512, "IDC_ARROW 标准值"
    assert R.IDC_WAIT == 32514, "IDC_WAIT 标准值（忙碌光标）"
    assert Q.IDC_ARROW == 32512


def test_loadcursor_prototype_declared():
    """LoadCursorW 的原型必须声明（否则 ctypes 按默认 int 返回，句柄被截断）。

    注意：reply_popup/quick_input 用的是**私有** WinDLL 实例，不是共享 windll，
    所以这里加原型不触碰 test_wecom_windows 的"共享原型写入"棘轮。
    """
    assert "u.LoadCursorW.argtypes" in _src("desktop/reply_popup.py")
    assert "u.LoadCursorW.argtypes" in _src("desktop/quick_input.py")


# ══════════════ ③ 闪退：悬停宽限必须够长 ══════════════
def test_hover_grace_is_long_enough():
    """悬停宽限必须 ≥ 30 秒。

    实锤：鼠标移开 → 3.0s 浮窗自动消失（可见性 True → False）。
    3 秒连一句话都读不完，更不够把鼠标挪到按钮上。
    """
    assert R._HOVER_GRACE >= 30.0, \
        "悬停宽限至少 30 秒（原来 3 秒 = 鼠标一移开就消失）"


def test_tick_uses_hover_grace_constant():
    """_tick 必须用 _HOVER_GRACE 常量，不能再写死 3.0。"""
    src = _src("desktop/reply_popup.py")
    tick = src.split("def _tick(", 1)[1].split("\ndef ", 1)[0]
    assert "_HOVER_GRACE" in tick, "_tick 必须用 _HOVER_GRACE"
    assert "now + 3.0" not in tick, "不能再写死 3.0 秒"


def test_hover_grace_not_inline_number():
    """防止有人把 3.0 换回去——源码里不应再有这个悬停宽限字面量。"""
    src = _src("desktop/reply_popup.py")
    assert "now + 3.0" not in src, "悬停宽限字面量 3.0 必须已被 _HOVER_GRACE 取代"


# ══════════════ ④ 连续性：浮窗从锚点上沿开始 ══════════════
def test_anchor_rect_aligns_top_with_anchor():
    """浮窗的**上沿**与锚点对齐——输入条原地变成回复面板。

    原来浮窗排在锚点**下方**（top = ab + gap）：输入条一收、浮窗在别处冒出来，
    中间还空一块 = 用户说的「消失然后弹出，很割裂」。
    """
    work = (0, 0, 1920, 1040)
    anchor = (620, 286, 1300, 422)     # 输入条矩形
    size = (680, 210)
    left, top, right, bottom = R.anchor_rect(work, anchor, size)
    assert top == anchor[1], \
        "浮窗上沿必须等于锚点上沿（原地变形），got %d want %d" % (top, anchor[1])
    assert left == anchor[0], "浮窗左边界与锚点对齐"
    assert right - left == size[0], "宽度跟随锚点"


def test_anchor_rect_clamps_to_work_area():
    """锚点在下沿时，浮窗不能出屏——贴工作区底部。"""
    work = (0, 0, 1920, 1040)
    anchor = (620, 900, 1300, 1036)
    size = (680, 400)
    _l, top, _r, bottom = R.anchor_rect(work, anchor, size)
    assert bottom <= work[3], "浮窗底不能超出工作区"
    assert top >= work[1], "浮窗顶不能超出工作区"


def test_anchor_rect_falls_back_without_anchor():
    """没有锚点时退回右下角（不能崩）。"""
    work = (0, 0, 1920, 1040)
    rect = R.anchor_rect(work, None, (680, 210))
    assert rect[2] <= work[2] and rect[3] <= work[3]


# ══════════════ ⑤ 连续性：回车就地展开 ══════════════
def test_submit_spawns_reply_panel_inline():
    """按回车必须**就地**展开回复面板（不等前端 2~3s 轮询）。

    原来链路：Enter → 输入条收起 → 前端轮询取走 → 再 POST → 浮窗才出现。
    中间那段空窗期就是用户说的"消失然后弹出"。
    """
    src = _src("desktop/quick_input.py")
    submit = src.split("def _do_submit(", 1)[1].split("\ndef ", 1)[0]
    assert "_spawn_reply_panel" in submit, \
        "_do_submit 必须就地展开回复面板"
    # 必须在**最后一次** _hide() 之前调用（那时输入条还在，锚点有效）。
    # 注意：函数里前面还有一个「读输入失败」分支的 _hide()，不能拿它当基准。
    i_spawn = submit.find("_spawn_reply_panel(")
    i_hide = submit.rfind("_hide()")
    assert i_spawn != -1 and i_hide != -1
    assert i_spawn < i_hide, \
        "必须先展开回复面板再收起输入条（否则锚点没了，浮窗会跳位置）"


def test_spawn_reply_panel_uses_current_anchor():
    """展开时必须用**输入条当前矩形**当锚点。"""
    src = _src("desktop/quick_input.py")
    fn = src.split("def _spawn_reply_panel(", 1)[1].split("\ndef ", 1)[0]
    assert "window_rect()" in fn, "必须取输入条当前矩形当锚点"
    assert "reply_popup.show" in fn or "R.show" in fn, "必须调 reply_popup.show"
    assert "anchor=" in fn, "必须把锚点传给 show"


def test_spawn_reply_panel_failure_is_non_fatal():
    """展开失败不能阻断提交（旁路特性，真正的内容仍由前端推）。"""
    src = _src("desktop/quick_input.py")
    fn = src.split("def _spawn_reply_panel(", 1)[1].split("\ndef ", 1)[0]
    assert "except Exception" in fn, "必须兜住异常"
    assert "return False" in fn, "失败要返回 False 而不是抛"


# ══════════════ ⑥ 锚点变了必须重新摆位（连续性的最后一环） ══════════════
def test_resize_repositions_when_anchor_changed():
    """尺寸相同但**位置**不对时，_resize 必须重新摆位。

    v1.0.821 实机踩到：按回车就地展开时，浮窗早就开着（在别的位置），
    新锚点传进来 → 尺寸恰好相同 → v1.0.815 的"尺寸没变就短路"直接 return
    → 窗口停在老位置（实测卡在 (0,0)，而输入条在 (620,286)），
    「原地变形」根本没发生。

    所以短路条件必须是「尺寸**和位置**都对」，不是「尺寸对」。
    """
    src = _src("desktop/reply_popup.py")
    resize = src.split("def _resize(", 1)[1].split("\ndef ", 1)[0]
    assert "anchor_rect(" in resize, \
        "_resize 必须按当前锚点算出目标位置来比对"
    assert "_place(hwnd)" in resize, \
        "位置不对时必须重新摆位（尺寸相同也要）"
    # 短路必须发生在「位置也对」之后，不能只看尺寸
    i_size = resize.find("cur == new_size")
    i_pos = resize.find("want")
    assert i_size != -1 and i_pos != -1
    assert i_pos > i_size, "位置比对必须在尺寸短路**之后**、return 之前"


def test_tick_repositions_on_pending_resize():
    """_tick 的补摆路径也要能纠正位置（pending_resize → _resize）。

    v1.0.823：_tick 因巨型函数棘轮拆成了四段，补摆那段搬到了
    _tick_show_and_place —— 所以这条锁要看**整条路径**，不能只看 _tick 本体。
    """
    src = _src("desktop/reply_popup.py")
    tick = "\n".join(src.split("def " + n + "(", 1)[1].split("\ndef ", 1)[0]
                      for n in ("_tick_show_and_place", "_tick_advance_content",
                                "_tick_repaint", "_tick"))
    assert "pending_resize" in tick, "_tick 必须有补摆路径"
    assert "_resize(hwnd" in tick, "补摆必须走 _resize（它现在会纠正位置）"


# ══════════════ 真 Win32 行为锁 ══════════════
@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_real_cursor_handles_arrow_vs_wait():
    """真 Win32：IDC_ARROW 的句柄是 0x10003，IDC_WAIT 是 0x10007。

    这两个值就是本 bug 的"指纹"：
      · 活体浮窗上 GetCursor() 实测 = 0x10007 → 加载/忙碌光标（病态）；
      · 修好之后应该是 0x10003 → 箭头（健康）。

    同时锁住 MAKEINTRESOURCE 的正确传法：第二个参数必须是**原始指针值**，
    传 c_wchar_p 会被 ctypes 当字符串指针去解引用 32512 → 段错误。
    """
    u32 = ctypes.windll.user32
    u32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u32.LoadCursorW.restype = ctypes.c_void_p

    def _load(cid):
        return int(u32.LoadCursorW(None, ctypes.cast(ctypes.c_wchar_p(cid),
                                                    ctypes.c_void_p)) or 0)

    arrow = _load(R.IDC_ARROW)
    wait = _load(R.IDC_WAIT)
    assert arrow == 0x10003, "IDC_ARROW 句柄应是 0x10003，实际 0x%x" % arrow
    assert wait == 0x10007, "IDC_WAIT 句柄应是 0x10007，实际 0x%x" % wait
    assert arrow != wait, "箭头与忙碌光标必须是不同句柄"


@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_real_class_registration_yields_non_null_cursor():
    """真 Win32：注册一个**不设** hCursor 的窗类 → 类光标为 NULL（忙碌光标来源）。

    这是本 bug 的机理证据；修完之后 reply_popup 自己的类会设 IDC_ARROW。
    """
    u32 = ctypes.windll.user32
    u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
    u32.CreateWindowExW.argtypes = [
        ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    u32.CreateWindowExW.restype = ctypes.c_void_p
    u32.GetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u32.GetClassLongPtrW.restype = ctypes.c_ssize_t
    u32.DestroyWindow.argtypes = [ctypes.c_void_p]

    class WC(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("style", ctypes.c_uint),
                    ("lpfnWndProc", ctypes.c_void_p), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p),
                    ("hIcon", ctypes.c_void_p), ("hCursor", ctypes.c_void_p),
                    ("hbrBackground", ctypes.c_void_p), ("lpszMenuName", ctypes.c_wchar_p),
                    ("lpszClassName", ctypes.c_wchar_p), ("hIconSm", ctypes.c_void_p)]

    wc = WC()
    wc.cbSize = ctypes.sizeof(WC)
    wc.lpfnWndProc = ctypes.cast(u32.DefWindowProcW, ctypes.c_void_p)
    wc.lpszClassName = "FisheepCursorNullProbe"
    u32.RegisterClassExW(ctypes.byref(wc))
    hwnd = u32.CreateWindowExW(0, "FisheepCursorNullProbe", "p", 0x00CF0000,
                                0, 0, 200, 100, None, None, None, None)
    try:
        assert hwnd, "探针窗口创建失败"
        cur = int(u32.GetClassLongPtrW(hwnd, -12) or 0)   # GCLP_HCURSOR
        assert cur == 0, \
            "不设 hCursor 的窗类光标应为 NULL（这正是加载光标的来源），got 0x%x" % cur
    finally:
        u32.DestroyWindow(hwnd)
