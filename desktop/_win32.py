# -*- coding: utf-8 -*-
"""_win32 — 电脑操控（P0 v1.0.798）的 Win32 ctypes 集中层。

为什么单独一层：
  ① 单测不打真实桌面——本模块是唯一直接摸 ctypes.windll 的地方，
     ui_ops 只调这里的函数，测试把这里的函数 monkeypatch 掉即可（同
     save_dialog_auto 的可测缝思路）。
  ② ctypes.windll.user32/kernel32 是**进程内共享单例**，close_guard 等模块会
     全局改 SendMessageW 等的 argtypes 把签名污染成整数槽位（v1.0.425/v1.0.604
     记过的 803 条「argument 4 TypeError」就是这么来的）。本模块沿用
     save_dialog_auto 的 **模块级独立指针** 模式（_bind），导入期固化签名，
     后续谁改全局原型都影响不到。

本模块只提供两块原语（都是纯函数/纯调用，无业务判定，判定在 ui_ops）：
  · proc_name_from_pid(pid)        —— 进程名（企微仲裁用，OpenProcess+QueryFullProcessImageNameW）
  · send_unicode_text(text)        —— SendInput KEYEVENTF_UNICODE 逐字输入（中文安全，
                                       比 pywinauto 的 SendKeys 稳——SendKeys 对中文/
                                       全角/特殊符号会炸）
  · send_key_combo(keys)          —— SendInput 组合键（enter/esc/方向键/ctrl+s 等）
多显示器虚拟坐标映射（_to_virtual / SM_XVIRTUALSCREEN）P0 用不到——点击回退走
pywinauto 的 click_input（它内部已按控件 rect 处理多屏），留作 P2 视觉方案的扩展点。
"""
import ctypes
from ctypes import wintypes

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32


def _bind(dll, name, restype, *argtypes):
    """把一个 Win32 调用绑成模块级独立指针（固化签名，防全局 argtypes 污染）。
    同 save_dialog_auto._bind 的口径——独立指针在导入期就定型，后续谁改全局原型
    都影响不到（进程内 windll 是共享单例，全局改 argtypes 会波及所有调用方）。"""
    return ctypes.WINFUNCTYPE(restype, *argtypes)((name, dll))


# ---------- 进程名查询（企微仲裁用）----------
_OpenProcess = _bind(_kernel32, "OpenProcess", wintypes.HANDLE, wintypes.DWORD,
                     ctypes.c_int, wintypes.DWORD)
_QueryFullProcessImageNameW = _bind(_kernel32, "QueryFullProcessImageNameW", ctypes.c_int,
                                    wintypes.HANDLE, wintypes.DWORD, ctypes.c_wchar_p,
                                    ctypes.POINTER(wintypes.DWORD))
_CloseHandle = _bind(_kernel32, "CloseHandle", ctypes.c_int, wintypes.HANDLE)

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def proc_name_from_pid(pid):
    """pid → 进程名（不含目录、小写，如 'wxwork.exe'）。失败返回 ''。
    零新依赖：OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) +
    QueryFullProcessImageNameW，只读进程映像路径，不碰进程内存。"""
    try:
        if not pid:
            return ""
        h = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(260)
            sz = wintypes.DWORD(260)
            if not _QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return ""
            return (buf.value or "").rsplit("\\", 1)[-1].lower()
        finally:
            _CloseHandle(h)
    except Exception:  # noqa: BLE001
        return ""   # 进程名查不到不该阻断桌面操作本身（仲裁宁可放过由上层兜底）


# ---------- SendInput 键盘事件 ----------
# 结构体布局与 Windows INPUT/KEYBDINPUT/MOUSEINPUT 对齐（dwExtraInfo 用 ULONG_PTR
# 指针尺寸，64 位下为 8 字节）。**关键**：union 必须含 MOUSEINPUT（32 字节，比
# KEYBDINPUT 的 20 字节大）——否则 INPUT 只有 32 字节，而 Windows 侧真实 INPUT 是
# 40 字节（type4 + 4 对齐 + union32），SendInput 会因 cbSize<真实尺寸直接拒绝。
class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


_SendInput = _bind(_user32, "SendInput", wintypes.UINT,
                    wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)

_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004


def _kb_event(vk, scan, flags):
    inp = _INPUT()
    inp.type = _INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = scan
    inp.u.ki.dwFlags = flags
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = None
    return inp


def _send(events):
    """发一批键盘事件；返回 Windows 实际接受的条数（== 0 视为失败）。"""
    arr = (_INPUT * len(events))(*events)
    return _SendInput(len(arr), arr, ctypes.sizeof(_INPUT))


def send_unicode_text(text):
    """逐字符 SendInput（KEYEVENTF_UNICODE）输入文本——中文/全角/emoji 安全。
    wVk 恒 0、wScan 放字符码，靠 KEYEVENTF_UNICODE 标记告诉系统按 wScan 当 Unicode。
    返回实际接受的事件数（== 2*len(text) 为全成功）。"""
    s = str(text or "")
    if not s:
        return 0
    evs = []
    for ch in s:
        code = ord(ch)
        evs.append(_kb_event(0, code, _KEYEVENTF_UNICODE))
        evs.append(_kb_event(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP))
    return _send(evs)


# 命名键 → VK 码（小写键名；修饰键 ctrl/alt/shift/win 单独处理成按住-放开）
_VK_NAMES = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "space": 0x20,
    "arrow_up": 0x26, "arrow_down": 0x28, "arrow_left": 0x25, "arrow_right": 0x27,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "page_up": 0x21, "page_down": 0x22,
    "pgup": 0x21, "pgdn": 0x22, "insert": 0x2D,
}
_MODIFIERS = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
_F_KEYS = {("f%d" % i): (0x70 + i - 1) for i in range(1, 13)}


def _vk_for_token(tok):
    """把单个键名/单字符解析成 VK 码；解析不出返回 None。"""
    t = str(tok or "").strip().lower()
    if not t:
        return None
    if t in _VK_NAMES:
        return _VK_NAMES[t]
    if t in _MODIFIERS:
        return _MODIFIERS[t]
    if t in _F_KEYS:
        return _F_KEYS[t]
    if len(t) == 1:
        # 单字符：字母取大写 VK，数字/符号取自身码点（VK 与 ASCII 上半区一致）
        o = ord(t)
        if 0x30 <= o <= 0x39:          # 0-9
            return o
        if 0x41 <= o <= 0x5A:          # A-Z
            return o
        if 0x61 <= o <= 0x7A:          # a-z → 大写
            return o - 0x20
    return None


def send_key_combo(keys):
    """SendInput 组合键。keys 形如 'enter' / 'esc' / 'tab' / 'ctrl+s' /
    'ctrl shift+s' / 'arrow up'（空格或 + 分隔均可）。返回 (ok, detail)。
    组合键按下顺序：所有修饰键 down → 主键 down → 主键 up → 修饰键 up。"""
    tokens = [t for t in str(keys or "").replace("+", " ").split() if t]
    if not tokens:
        return False, "空按键"
    toks = [t.lower() for t in tokens]
    mods = [t for t in toks if t in _MODIFIERS]
    main = [t for t in toks if t not in _MODIFIERS]
    if not main:
        return False, "只有修饰键（需一个主键，如 enter/字母）"
    main_vk = _vk_for_token(main[-1])
    if main_vk is None:
        return False, "无法识别按键：%s" % main[-1]
    evs = []
    for m in mods:
        evs.append(_kb_event(_MODIFIERS[m], 0, 0))
    evs.append(_kb_event(main_vk, 0, 0))
    evs.append(_kb_event(main_vk, 0, _KEYEVENTF_KEYUP))
    for m in reversed(mods):
        evs.append(_kb_event(_MODIFIERS[m], 0, _KEYEVENTF_KEYUP))
    sent = _send(evs)
    ok = sent == len(evs)
    return ok, ("已派发 %d 键事件" % sent) if ok else ("仅派发 %d/%d" % (sent, len(evs)))
