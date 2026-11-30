# -*- coding: utf-8 -*-
"""ui_ops — 电脑操控（P0 v1.0.798）：让 agent 操控**非 CDP** 的桌面应用。

感知走 UIA（pywinauto uia 后端）裁剪控件树，执行首选 UIA Invoke / ValuePattern
（不动鼠标、中文安全），失败回退 SendInput（见 _win32）。企微窗口永远仲裁拒绝
（走 wecom_* CDP 工具集）。

**测试缝（方案 §1）**：本模块只依赖一个 `UiBackend` 协议（list_windows /
iter_controls / invoke / set_value / click_ctrl / key / capture / proc 名都在
WinInfo 里）。真实实现 `PywinautoBackend` 是唯一碰 pywinauto + _win32 的地方；
单测注入 `FakeBackend` 即可全程不打真实桌面。公开函数都收 `backend=None`
（默认取单例），测试传 FakeBackend 或 set_backend() 替换。

巨函门：全部拆成 <100 行小函数；ctypes 集中 _win32 子模块。
"""
import os
import time
import contextlib
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# 可操作控件类型集（§3 保留规则）：按钮/可输入/可选/可导航的叶子控件。
# 含 Document（新版 Win11 记事本正文是 Document 而非 Edit，实测支持 ValuePattern）、
# Tab/TabItem（导航项）。Text 仅在 Name 非空时保留（纯容器文本不占上下文）。
_ACTIONABLE = frozenset({
    "Button", "Edit", "Document", "ComboBox", "CheckBox", "RadioButton",
    "Hyperlink", "MenuItem", "TreeItem", "ListItem", "Tab", "TabItem",
})
_TREE_MAX_ITEMS = 80        # 控件树硬上限（§3：80 项 或 2500 字符）
_TREE_MAX_CHARS = 2500
_WALK_CAP = 300             # 单次遍历最多看多少个子控件（防超大窗口 COM 往返拖死）
_WECOM_PROCS = ("wxwork.exe", "wxworkweb.exe")

# ---------- 后端返回的轻量结构（ui_ops 只看这些，不直接摸 pywinauto 对象） ----------


@dataclass
class WinInfo:
    title: str
    cls: str
    pid: int
    proc: str            # 进程名（小写，如 notepad.exe）——企微仲裁用
    rect: tuple          # (left, top, right, bottom)
    handle: object = None    # 后端内部句柄（pywinauto 窗口 / Fake 对象），action 用


@dataclass
class CtrlInfo:
    type: str
    name: str
    visible: bool
    enabled: bool
    rect: tuple          # (left, top, right, bottom)
    handle: object = None    # 后端内部句柄（pywinauto 控件），invoke/set_value 用


@runtime_checkable
class UiBackend(Protocol):
    """ui_ops 依赖的全部原语。FakeBackend（单测）与 PywinautoBackend（生产）都实现它。"""
    def list_windows(self) -> list:            # -> [WinInfo]
        ...
    def iter_controls(self, win: WinInfo) -> list:   # -> [CtrlInfo]（已过滤可操作/可见）
        ...
    def invoke(self, ctrl: CtrlInfo) -> tuple:   # -> (ok, mode, detail)
        ...
    def set_value(self, ctrl: CtrlInfo, text: str) -> tuple:   # -> (ok, mode, detail)
        ...
    def click_ctrl(self, ctrl: CtrlInfo) -> tuple:   # -> (ok, detail)
        ...
    def key(self, win: WinInfo, keys: str) -> tuple:  # -> (ok, detail)
        ...
    def capture(self, win: WinInfo, out_dir: str) -> tuple:  # -> (path, w, h)
        ...


# ---------- 真实后端：唯一碰 pywinauto + _win32 的地方 ----------


class PywinautoBackend:
    """pywinauto uia 后端。所有 pywinauto 调用与异常都收敛在这里，
    单测无需 import pywinauto（FakeBackend 替换即可）。"""

    def __init__(self):
        from pywinauto import Desktop          # 延迟 import：让纯逻辑单测不依赖桌面
        self._desktop = Desktop(backend="uia")

    def list_windows(self):
        out = []
        for w in self._desktop.windows():
            try:
                out.append(WinInfo(
                    title=w.window_text() or "",
                    cls=w.class_name() or "",
                    pid=int(w.process_id() or 0),
                    proc=_proc_name(w.process_id()),
                    rect=_rect_tuple(w.rectangle()),
                    handle=w,
                ))
            except Exception:  # noqa: BLE001
                continue      # 单个窗口取信息失败不影响清单（其它窗口照常返回）
        return out

    def iter_controls(self, win):
        return _collect_controls(win.handle, _WALK_CAP)

    def invoke(self, ctrl):
        h = ctrl.handle
        try:
            h.invoke()
            return True, "invoke", "UIA Invoke（未动鼠标）"
        except Exception:  # noqa: BLE001
            ok, det = self.click_ctrl(ctrl)
            return ok, "click_input", ("回退鼠标点击：" + det) if ok else det

    def set_value(self, ctrl, text):
        from pywinauto.uia_defines import NoPatternInterfaceError
        h = ctrl.handle
        try:
            h.iface_value.SetValue(str(text))
            return True, "value", "UIA ValuePattern 替换式写入（中文安全）"
        except NoPatternInterfaceError:
            self._focus(h)
            time.sleep(0.1)
            from desktop import _win32
            sent = _win32.send_unicode_text(str(text))
            ok = sent == 2 * max(len(str(text)), 1)
            return ok, "sendinput", "回退 SendInput UNICODE（控件无 ValuePattern）"
        except Exception as e:  # noqa: BLE001
            return False, "value", "ValuePattern 写入失败：%s" % str(e)[:80]

    def click_ctrl(self, ctrl):
        try:
            ctrl.handle.click_input()
            return True, "已点击控件中心"
        except Exception as e:  # noqa: BLE001
            return False, "点击失败：%s" % str(e)[:80]

    def key(self, win, keys):
        self._focus(win.handle)
        time.sleep(0.1)
        from desktop import _win32
        ok, det = _win32.send_key_combo(keys)
        return ok, det

    def capture(self, win, out_dir):
        from PIL import ImageGrab
        l, t, r, b = win.rect
        img = ImageGrab.grab((l, t, r, b))
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "desktop_%d.png" % int(time.time() * 1000))
        img.save(path)
        return path, img.width, img.height

    @staticmethod
    def _focus(h):
        with contextlib.suppress(Exception):   # 聚焦失败不该阻断（后续 SendInput 仍可能命中前台）
            h.set_focus()


# 模块级进程名小缓存（同一 pid 反复查别每次 OpenProcess）
_proc_cache = {}


def _proc_name(pid):
    if not pid:
        return ""
    if pid not in _proc_cache:
        from desktop import _win32
        _proc_cache[pid] = _win32.proc_name_from_pid(pid)
    return _proc_cache.get(pid, "")


def _rect_tuple(r):
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _collect_controls(win_handle, cap):
    """遍历窗口子控件 → 过滤成 [CtrlInfo]（可操作类型 或 Text+Name 非空；
    不可见剔除；禁用保留但标 enabled=False；每次调用重新收集，序号由上层重编）。
    遍历到 cap 个原始子控件即停（防超大窗口 COM 往返拖死）。"""
    out = []
    seen = 0
    try:
        it = win_handle.descendants()
    except Exception:  # noqa: BLE001
        return out
    for c in it:
        seen += 1
        if seen > cap:
            break
        try:
            ei = c.element_info
            ctype = ei.control_type
            name = (ei.name or "").strip()
            if ctype not in _ACTIONABLE and not (ctype == "Text" and name):
                continue
            if not ei.visible:
                continue
            out.append(CtrlInfo(
                type=ctype, name=name, visible=bool(ei.visible),
                enabled=bool(ei.enabled), rect=_rect_tuple(c.rectangle()),
                handle=c,
            ))
        except Exception:  # noqa: BLE001
            continue
    return out


# ---------- 后端单例（生产默认 PywinautoBackend；测试 set_backend 替换） ----------

_backend = None


def set_backend(b):
    """注入后端（单测传 FakeBackend）。传 None 复位为生产默认。"""
    global _backend
    _backend = b


def _get_backend():
    global _backend
    if _backend is None:
        _backend = PywinautoBackend()
    return _backend


# ---------- 公共 API（agent 工具 handler 调这里） ----------


def _match(pick, items, keyfn):
    """pick 解析：数字串=1 起始序号（同 list 展示），其它=关键字模糊包含。
    解析不到返回 None（调用方给"没找到"提示）。"""
    if pick is None:
        return None
    s = str(pick).strip()
    if not s:
        return None
    if s.isdigit():
        i = int(s)
        return items[i - 1] if 1 <= i <= len(items) else None
    low = s.lower()
    for it in items:
        if low in keyfn(it).lower():
            return it
    return None


def _wecom_block(win):
    """企微仲裁（§2.1）：目标是 WXWork.exe / WXWorkWeb.exe → 返回拒绝文案；否则 None。
    每个写操作开头调一次——企微永远走 wecom_* CDP 工具集，桌面路径不碰。"""
    if win.proc in _WECOM_PROCS:
        return ("企业微信窗口（%s）不能走桌面路径——请用 wecom_* 工具集"
                "（CDP 通道）操作企微，桌面操控不碰它。" % win.proc)
    return None


def list_desktop_windows(backend=None):
    """列可见顶层窗口 → 模型可读文本 + 结构化清单。只读，免审批。"""
    b = backend or _get_backend()
    wins = b.list_windows()
    lines, items = [], []
    for i, w in enumerate(wins, 1):
        items.append({"n": i, "title": w.title, "cls": w.cls, "proc": w.proc})
        lines.append("[%d] %s （%s / %s）" % (i, w.title or "(无标题)", w.cls, w.proc))
    return {"ok": True, "count": len(wins), "windows": items,
            "text": "\n".join(lines) if lines else "（当前没有可见顶层窗口）",
            "hint": "后续工具 pick 用上面的序号 n，或用标题关键字模糊匹配"}


def _resolve_window(b, pick):
    """pick → WinInfo；失败返回 (None, err_dict)。pick 省略给明确提示（P0 要求先 list）。"""
    if pick is None or str(pick).strip() == "":
        return None, {"ok": False, "error": "缺 pick：先调 desktop_list_windows 拿窗口序号，再传 pick 操作"}
    wins = b.list_windows()
    w = _match(pick, wins, lambda x: x.title)
    if w is None:
        return None, {"ok": False, "error": "找不到 pick=%s 对应窗口（先用 desktop_list_windows 看当前清单，"
                                             "序号会随窗口变化，请以最新一次为准）" % pick}
    return w, None


def desktop_ui_tree(pick, max_items=None, backend=None):
    """窗口控件树（裁剪后，§3 格式）。只读，免审批。序号每次重新编号。"""
    b = backend or _get_backend()
    w, err = _resolve_window(b, pick)
    if err:
        return err
    cap = int(max_items or _TREE_MAX_ITEMS)
    ctrls = b.iter_controls(w)
    lines, n, chars, truncated = [], 0, 0, False
    for c in ctrls:
        if n >= cap:
            truncated = True
            break
        line = "[%d] %s \"%s\" (%d,%d %d×%d) %s" % (
            n + 1, c.type, c.name[:40], c.rect[0], c.rect[1],
            c.rect[2] - c.rect[0], c.rect[3] - c.rect[1], "on" if c.enabled else "off")
        n += 1
        chars += len(line) + 1
        if chars > _TREE_MAX_CHARS:
            truncated = True
            break
        lines.append(line)
    head = "窗口：%s" % (w.title or "(无标题)")
    if n == 0:
        return {"ok": True, "window": w.title, "count": 0,
                "text": head + "\n（没有可操作控件——Electron/自绘应用控件树稀疏，"
                          "建议走 CDP 路径或 P2 视觉方案）"}
    tail = ""
    if truncated:
        tail = "\n…已截断（换更具体的 pick/标题缩小范围，或用名称关键字重试）"
    return {"ok": True, "window": w.title, "count": n, "truncated": truncated,
            "text": head + "\n" + "\n".join(lines) + tail}


def _resolve_target(b, w, target):
    """target → CtrlInfo（click/type 用，target 必填）。
    数字=控件树序号（与 desktop_ui_tree 同序），其它=名称关键字模糊。
    desktop_key 不走这里（它发到窗口焦点，不需要具体控件）。"""
    if target is None or str(target).strip() == "":
        return None, {"ok": False, "error": "target 必填：先调 desktop_ui_tree 拿控件序号/名称，再传 target"}
    ctrls = b.iter_controls(w)
    c = _match(target, ctrls, lambda x: x.name)
    if c is None:
        return None, {"ok": False, "error": "在窗口「%s」里找不到 target=%s（先调 desktop_ui_tree 拿序号，"
                                           "序号与控件名以该窗口最新一次 tree 返回为准；找不到时如实说明并建议"
                                           "换 CDP 路径）" % (w.title, target)}
    return c, None


def desktop_click(pick, target, backend=None):
    """点击控件：首选 UIA Invoke（不动鼠标），失败回退鼠标点击。写操作，逐次审批。"""
    b = backend or _get_backend()
    w, err = _resolve_window(b, pick)
    if err:
        return err
    werr = _wecom_block(w)
    if werr:
        return {"ok": False, "error": werr}
    c, terr = _resolve_target(b, w, target)
    if terr:
        return terr
    ok, mode, det = b.invoke(c)
    return {"ok": ok, "window": w.title, "target": c.name or c.type,
            "mode": mode, "note": det + ("；ok=true 仅代表事件已派发，不代表应用已响应——"
                                        "操作后请再调 desktop_ui_tree 复核" if ok else "")}


def desktop_type(pick, target, text, backend=None):
    """向控件输入文本：首选 UIA ValuePattern（替换式，中文安全），失败回退
    SendInput UNICODE。写操作，逐次审批。"""
    b = backend or _get_backend()
    w, err = _resolve_window(b, pick)
    if err:
        return err
    werr = _wecom_block(w)
    if werr:
        return {"ok": False, "error": werr}
    c, terr = _resolve_target(b, w, target)
    if terr:
        return terr
    ok, mode, det = b.set_value(c, text)
    return {"ok": ok, "window": w.title, "target": c.name or c.type,
            "mode": mode, "note": det + ("；ok=true 仅代表事件已派发——操作后请再调 "
                                        "desktop_ui_tree 复核" if ok else "")}


def desktop_key(pick, keys, backend=None):
    """向窗口发组合键（enter/esc/tab/方向键/ctrl+s 等）。target 不需要（发到窗口焦点）。
    写操作，逐次审批。"""
    b = backend or _get_backend()
    w, err = _resolve_window(b, pick)
    if err:
        return err
    werr = _wecom_block(w)
    if werr:
        return {"ok": False, "error": werr}
    ok, det = b.key(w, keys)
    return {"ok": ok, "window": w.title, "keys": keys, "note": det +
            ("；ok=true 仅代表键事件已派发——操作后请再调 desktop_ui_tree 复核" if ok else "")}


def capture_window(pick, out_dir, backend=None):
    """截窗口区域落 PNG，返回**路径**+尺寸（不把图像字节塞进工具返回，省小模型上下文）。
    只读，免审批；前端预览直接读同一文件。"""
    b = backend or _get_backend()
    w, err = _resolve_window(b, pick)
    if err:
        return err
    path, pw, ph = b.capture(w, out_dir)
    return {"ok": True, "window": w.title, "path": path, "width": pw, "height": ph}
