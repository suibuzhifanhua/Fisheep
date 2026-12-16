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

v1.0.800（P2-22）：生产后端调用统一走专用单 UIA worker 线程——COM 公寓与
后端实例绑定该线程（per-thread 缓存，消除旧模块级单例的跨线程共享）、
worker 线程 CoInitializeEx 幂等初始化、每次调用带超时 + abort 检查点
（挂死的 COM 调用不再钉死工具线程；worker 线程路径的实机冒烟登记
docs/deferred.md D12）。
"""
import os
import time
import contextlib
import functools   # v1.0.800（P2-22a）：后端线程亲和断言包
import queue       # v1.0.800（P2-22c）：专用 UIA worker 任务队列
import threading   # v1.0.800（P2-22a/c）：per-thread 后端缓存 + worker 线程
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


# ---------- v1.0.800（P2-22）COM 线程安全地基：公寓初始化 + 线程亲和 ----------

_COINIT_APARTMENTTHREADED = 2
# 「线程公寓已就绪」的三种 HRESULT——公寓无论谁先初始化（含别的库按 MTA 初始化），
# UIA 客户端都可用，全部视同成功：
_RPC_S_FALSE = 1                   # 0x00000001：已按同型公寓初始化
# HRESULT 有符号 int32 表示：0x8001xxxx 超出 int32 正半区，减 2^32 得 Python 侧值
_RPC_E_CHANGED_MODE = 0x80010101 - 0x100000000   # 已按别的公寓型初始化
_RPC_E_TOO_LATE = 0x80010106 - 0x100000000        # 公寓已初始化（实测：import pywinauto
                                    #   自身就会在本线程初始化公寓——fresh 线程直接调
                                    #   CoInitializeEx(STA)=S_OK，import pywinauto 后再调
                                    #   即返回本错误；故初始化必须排在 pywinauto import 前）
_com_inited_tids = set()
_com_inited_lock = threading.Lock()


def _co_initialize_ex():
    """测试缝：真 CoInitializeEx(None, COINIT_APARTMENTTHREADED)，返回 HRESULT。
    单测 monkeypatch 本函数即可验幂等性，不碰真 COM。"""
    import ctypes as _ct
    ole32 = _ct.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [_ct.c_void_p, _ct.c_ulong]
    ole32.CoInitializeEx.restype = _ct.c_int
    return ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)


def _init_com_apartment():
    """当前线程 COM 公寓初始化（P2-22b；幂等：同线程第二次起直接返回）。
    S_OK / S_FALSE / RPC_E_CHANGED_MODE / RPC_E_TOO_LATE 均视为成功——
    公寓无论未初始化（本调用初始化为 STA）、已被本机制初始化、还是被其它
    库（含 import pywinauto 本身）先行初始化，UIA 客户端都可用；
    其它 HRESULT 抛错 fail-closed，不在未就绪公寓里硬建 UIA 客户端。
    调用方须在 import pywinauto 之前调用本函数（见 _RPC_E_TOO_LATE 注释）。"""
    tid = threading.get_ident()
    with _com_inited_lock:
        if tid in _com_inited_tids:
            return
    hr = _co_initialize_ex()
    if hr not in (0, _RPC_S_FALSE, _RPC_E_CHANGED_MODE, _RPC_E_TOO_LATE):
        raise RuntimeError("CoInitializeEx 失败：hr=0x%08X（该线程 COM 状态无法建 UIA）"
                           % (hr & 0xFFFFFFFF))
    with _com_inited_lock:
        _com_inited_tids.add(tid)


def _require_owner_thread(fn):
    """P2-22a：后端实例绑定创建线程——跨线程调用抛错立断，而不是像旧
    模块级单例那样被多线程静默共享（UIA COM 客户端对象跨公寓访问 =
    未定义行为）。单测注入的后端（FakeBackend）无 _owner_tid，不受限。"""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        owner = getattr(self, "_owner_tid", None)
        if owner is not None and threading.get_ident() != owner:
            raise RuntimeError("PywinautoBackend 绑定创建线程，禁止跨线程调用"
                               "（COM 公寓约束）——生产路径应走专用 UIA worker 线程")
        return fn(self, *a, **kw)
    return wrapper


# ---------- 真实后端：唯一碰 pywinauto + _win32 的地方 ----------


class PywinautoBackend:
    """pywinauto uia 后端。所有 pywinauto 调用与异常都收敛在这里，
    单测无需 import pywinauto（FakeBackend 替换即可）。
    v1.0.800（P2-22）：实例绑定创建线程（_owner_tid），COM 公寓在本线程
    首次进入时幂等初始化。"""

    def __init__(self):
        # v1.0.800（P2-22b）：COM 公寓初始化必须**先于** pywinauto import——
        # import 自身就会在本线程初始化公寓（实测 hr=0x80010106），先手才能拿到
        # STA；公寓已被 import 先行初始化时则按「已就绪」处理（幂等）。
        _init_com_apartment()
        from pywinauto import Desktop          # 延迟 import：让纯逻辑单测不依赖桌面
        self._owner_tid = threading.get_ident()  # v1.0.800（P2-22a）：绑定创建线程
        self._desktop = Desktop(backend="uia")

    @_require_owner_thread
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

    @_require_owner_thread
    def iter_controls(self, win):
        return _collect_controls(win.handle, _WALK_CAP)

    @_require_owner_thread
    def invoke(self, ctrl):
        h = ctrl.handle
        try:
            h.invoke()
            return True, "invoke", "UIA Invoke（未动鼠标）"
        except Exception:  # noqa: BLE001
            ok, det = self.click_ctrl(ctrl)
            return ok, "click_input", ("回退鼠标点击：" + det) if ok else det

    @_require_owner_thread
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

    @_require_owner_thread
    def click_ctrl(self, ctrl):
        try:
            ctrl.handle.click_input()
            return True, "已点击控件中心"
        except Exception as e:  # noqa: BLE001
            return False, "点击失败：%s" % str(e)[:80]

    @_require_owner_thread
    def key(self, win, keys):
        self._focus(win.handle)
        time.sleep(0.1)
        from desktop import _win32
        ok, det = _win32.send_key_combo(keys)
        return ok, det

    @_require_owner_thread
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


# ---------- 后端获取：显式注入（测试缝）> per-thread 缓存（生产） ----------

_backend = None                # set_backend 显式注入（测试缝，优先于 per-thread 缓存）
_thread_backend = threading.local()   # v1.0.800（P2-22a）：生产后端 per-thread 缓存


def set_backend(b):
    """注入后端（单测传 FakeBackend）。传 None 复位为生产默认。"""
    global _backend
    _backend = b


def _get_backend():
    """生产后端 = per-thread 缓存（v1.0.800 P2-22a）。

    旧实现是模块级单例：agent 多任务线程（每 pane 一线程）共享同一个
    UIA COM 客户端对象 = 跨公寓访问，未定义行为。现在每线程各一份实例；
    生产路径实际统一在专用 UIA worker 线程上执行（该线程的实例一次建好
    长期复用），单测注入 FakeBackend（走注入直连，不经本路径）。"""
    if _backend is not None:
        return _backend
    b = getattr(_thread_backend, "backend", None)
    if b is None:
        b = PywinautoBackend()
        _thread_backend.backend = b
    return b


# ---------- 专用 UIA worker 线程（v1.0.800 P2-22①②③） ----------

_UIA_TIMEOUT_DEFAULT = 15.0   # 每次调用默认超时（秒）：常规控件树遍历/点击为秒级
_uia_worker = None
_uia_worker_lock = threading.Lock()


class _UiaWorker:
    """单一专用 worker：生产 UIA 调用全部串行在这条线程上——COM 公寓与
    后端实例都绑定它（永不跨线程共享）。调用方提交任务后带超时 + abort
    轮询等待；超时/abort 时任务标记 gave_up，其后提交立即失败（busy
    错），直到挂死调用完成——挂死的 COM 调用无法中断，fail-fast 是唯一
    安全语义（胜过无限排队堆积）。worker 线程路径（daemon 线程、无消息
    泵上的 UIA）实机冒烟登记 docs/deferred.md D12。"""

    def __init__(self):
        self._q = queue.Queue()
        self._tasks = {}
        self._busy = None
        self._seq = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="ui-uia-worker")
        self._thread.start()
        if not self._ready.wait(10.0):
            raise RuntimeError("UIA worker 线程 10s 内未就绪")

    def _run(self):
        _init_com_apartment()   # v1.0.800（P2-22b）：worker 线程首次进入，初始化 COM 公寓（幂等）
        self._ready.set()
        while True:
            item = self._q.get()
            if item is None:
                return
            task_id, fn, task = item
            self._busy = task_id
            try:
                task["box"]["result"] = fn()
            except BaseException as e:  # noqa: BLE001（COM 异常原样交调用方作结构化错误）
                task["box"]["error"] = e
            finally:
                self._busy = None
                task["evt"].set()
                if task.get("gave_up"):
                    self._tasks.pop(task_id, None)   # 调用方已放弃返回，清条目

    def submit(self, fn):
        """提交任务。返回 (task_id, err)；busy 失败时 task_id=None 且 err 非空。"""
        with _uia_worker_lock:
            busy = self._busy
            if busy is not None:
                bt = self._tasks.get(busy)
                if bt is not None and bt.get("gave_up"):
                    return None, ("UIA worker 忙（上一调用仍在执行且等待已超时）——"
                                   "本次未执行，请稍后重试")
            self._seq += 1
            task_id = self._seq
        task = {"evt": threading.Event(), "box": {}, "gave_up": False}
        self._tasks[task_id] = task
        self._q.put((task_id, fn, task))
        return task_id, None

    def mark_gave_up(self, task_id):
        t = self._tasks.get(task_id)
        if t is not None:
            t["gave_up"] = True

    def wait(self, task_id, timeout, abort_check):
        """等待任务：完成 / 超时 / abort。返回 (ok, payload)，失败时 payload 为错误串。"""
        task = self._tasks[task_id]
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if task["evt"].wait(0.25):
                break
            if abort_check is not None:
                try:
                    _ab = abort_check()
                except Exception:  # noqa: BLE001
                    _ab = False   # 探针故障不阻塞等待（按未停止处理，保守）
                if _ab:
                    self.mark_gave_up(task_id)
                    return False, "任务已停止，本次 UIA 调用被放弃（可能仍在后台执行）"
            if deadline is not None and time.monotonic() >= deadline:
                self.mark_gave_up(task_id)
                return False, ("UIA 调用超时（%.0fs）——可能仍在后台执行，"
                              "下次调用将快速失败直到它完成" % (timeout,))
        self._tasks.pop(task_id, None)
        if "error" in task["box"]:
            return False, "UIA 调用失败：%s" % str(task["box"]["error"])[:120]
        return True, task["box"].get("result")


def _get_uia_worker():
    global _uia_worker
    if _uia_worker is None:
        with _uia_worker_lock:
            if _uia_worker is None:
                _uia_worker = _UiaWorker()
    return _uia_worker


def _default_abort_check():
    """复用项目既有 abort 基建：当前 pane 的 abort 轮询钩子（与
    agent_tools.dispatch.pane_abort_hook 同源）。无 pane 上下文 / import
    失败 → None（无 abort 保护）。桌面层不硬依赖 agent 层（延迟 import，
    调用点在生产里 agent 侧早已加载）。"""
    try:
        from agent_tools.dispatch import pane_abort_hook
        return pane_abort_hook()
    except Exception:  # noqa: BLE001
        return None  # 非 agent 上下文（手动调用/单测）→ 无 abort 保护，行为不变


def _call_backend(backend, name, args, timeout, abort_check):
    """全部后端调用的唯一收口（v1.0.800 P2-22c：超时 + abort 检查点）：
    - 注入后端（测试缝）：当前线程直连（FakeBackend 同步且线程安全，
      超时对它无意义，也不启动 worker）；
    - 生产后端：专用 UIA worker 在自己的线程上执行 _get_backend()
      （per-thread 缓存实例），调用方带超时 + abort 轮询等待。
    返回 (ok, payload)：成功 payload=调用返回值；失败 payload=错误串。"""
    if backend is None and _backend is not None:
        backend = _backend       # set_backend 注入 → 当前线程直连（测试缝不变）
    if abort_check is None and backend is None:
        abort_check = _default_abort_check()
    if abort_check is not None:
        try:
            _aborted = abort_check()
        except Exception:  # noqa: BLE001
            _aborted = False   # 探针故障不阻塞调用（按未停止处理，保守）
        if _aborted:
            return False, "任务已停止，未执行本操作"
    if backend is not None:
        try:
            return True, getattr(backend, name)(*args)
        except Exception as e:  # noqa: BLE001
            return False, "UIA 调用失败：%s" % str(e)[:120]
    try:
        worker = _get_uia_worker()
    except Exception as e:  # noqa: BLE001
        return False, "UIA worker 线程启动失败：%s" % str(e)[:80]

    def _work():
        b = _get_backend()
        return getattr(b, name)(*args)

    task_id, err = worker.submit(_work)
    if err is not None:
        return False, err
    return worker.wait(task_id,
                       timeout if timeout is not None else _UIA_TIMEOUT_DEFAULT,
                       abort_check)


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


def list_desktop_windows(backend=None, timeout=None, abort_check=None):
    """列可见顶层窗口 → 模型可读文本 + 结构化清单。只读，免审批。
    v1.0.800（P2-22）：timeout（秒，生产默认 15）/ abort_check（callable →
    bool，True=停止不执行；生产缺省复用当前 pane 的 abort 状态）。"""
    ok, payload = _call_backend(backend, "list_windows", (), timeout, abort_check)
    if not ok:
        return {"ok": False, "error": payload}
    wins = payload
    lines, items = [], []
    for i, w in enumerate(wins, 1):
        items.append({"n": i, "title": w.title, "cls": w.cls, "proc": w.proc})
        lines.append("[%d] %s （%s / %s）" % (i, w.title or "(无标题)", w.cls, w.proc))
    return {"ok": True, "count": len(wins), "windows": items,
            "text": "\n".join(lines) if lines else "（当前没有可见顶层窗口）",
            "hint": "后续工具 pick 用上面的序号 n，或用标题关键字模糊匹配"}


def _resolve_window(b, pick, timeout, abort_check):
    """pick → WinInfo；失败返回 (None, err_dict)。pick 省略给明确提示（P0 要求先 list）。"""
    if pick is None or str(pick).strip() == "":
        return None, {"ok": False, "error": "缺 pick：先调 desktop_list_windows 拿窗口序号，再传 pick 操作"}
    ok, payload = _call_backend(b, "list_windows", (), timeout, abort_check)
    if not ok:
        return None, {"ok": False, "error": payload}
    wins = payload
    w = _match(pick, wins, lambda x: x.title)
    if w is None:
        return None, {"ok": False, "error": "找不到 pick=%s 对应窗口（先用 desktop_list_windows 看当前清单，"
                                             "序号会随窗口变化，请以最新一次为准）" % pick}
    return w, None


def desktop_ui_tree(pick, max_items=None, backend=None, timeout=None, abort_check=None):
    """窗口控件树（裁剪后，§3 格式）。只读，免审批。序号每次重新编号。
    v1.0.800（P2-22）：timeout / abort_check 语义同 list_desktop_windows。"""
    w, err = _resolve_window(backend, pick, timeout, abort_check)
    if err:
        return err
    cap = int(max_items or _TREE_MAX_ITEMS)
    ok, payload = _call_backend(backend, "iter_controls", (w,), timeout, abort_check)
    if not ok:
        return {"ok": False, "error": payload}
    ctrls = payload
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


def _resolve_target(b, w, target, timeout, abort_check):
    """target → CtrlInfo（click/type 用，target 必填）。
    数字=控件树序号（与 desktop_ui_tree 同序），其它=名称关键字模糊。
    desktop_key 不走这里（它发到窗口焦点，不需要具体控件）。"""
    if target is None or str(target).strip() == "":
        return None, {"ok": False, "error": "target 必填：先调 desktop_ui_tree 拿控件序号/名称，再传 target"}
    ok, payload = _call_backend(b, "iter_controls", (w,), timeout, abort_check)
    if not ok:
        return None, {"ok": False, "error": payload}
    ctrls = payload
    c = _match(target, ctrls, lambda x: x.name)
    if c is None:
        return None, {"ok": False, "error": "在窗口「%s」里找不到 target=%s（先调 desktop_ui_tree 拿序号，"
                                           "序号与控件名以该窗口最新一次 tree 返回为准；找不到时如实说明并建议"
                                           "换 CDP 路径）" % (w.title, target)}
    return c, None


def desktop_click(pick, target, backend=None, timeout=None, abort_check=None):
    """点击控件：首选 UIA Invoke（不动鼠标），失败回退鼠标点击。写操作，逐次审批。
    v1.0.800（P2-22）：timeout（秒，生产默认 15）/ abort_check——挂死的 UIA
    调用不再钉死工具线程（超时/停止返回结构化错误，调用仍可能后台收尾）。"""
    w, err = _resolve_window(backend, pick, timeout, abort_check)
    if err:
        return err
    werr = _wecom_block(w)
    if werr:
        return {"ok": False, "error": werr}
    c, terr = _resolve_target(backend, w, target, timeout, abort_check)
    if terr:
        return terr
    ok, payload = _call_backend(backend, "invoke", (c,), timeout, abort_check)
    if not ok:
        return {"ok": False, "error": payload}
    okv, mode, det = payload
    return {"ok": okv, "window": w.title, "target": c.name or c.type,
            "mode": mode, "note": det + ("；ok=true 仅代表事件已派发，不代表应用已响应——"
                                        "操作后请再调 desktop_ui_tree 复核" if okv else "")}


def desktop_type(pick, target, text, backend=None, timeout=None, abort_check=None):
    """向控件输入文本：首选 UIA ValuePattern（替换式，中文安全），失败回退
    SendInput UNICODE。写操作，逐次审批。
    v1.0.800（P2-22）：timeout / abort_check 语义同 desktop_click。"""
    w, err = _resolve_window(backend, pick, timeout, abort_check)
    if err:
        return err
    werr = _wecom_block(w)
    if werr:
        return {"ok": False, "error": werr}
    c, terr = _resolve_target(backend, w, target, timeout, abort_check)
    if terr:
        return terr
    ok, payload = _call_backend(backend, "set_value", (c, text), timeout, abort_check)
    if not ok:
        return {"ok": False, "error": payload}
    okv, mode, det = payload
    return {"ok": okv, "window": w.title, "target": c.name or c.type,
            "mode": mode, "note": det + ("；ok=true 仅代表事件已派发——操作后请再调 "
                                        "desktop_ui_tree 复核" if okv else "")}


def desktop_key(pick, keys, backend=None, timeout=None, abort_check=None):
    """向窗口发组合键（enter/esc/tab/方向键/ctrl+s 等）。target 不需要（发到窗口焦点）。
    写操作，逐次审批。
    v1.0.800（P2-22）：timeout / abort_check 语义同 desktop_click。"""
    w, err = _resolve_window(backend, pick, timeout, abort_check)
    if err:
        return err
    werr = _wecom_block(w)
    if werr:
        return {"ok": False, "error": werr}
    ok, payload = _call_backend(backend, "key", (w, keys), timeout, abort_check)
    if not ok:
        return {"ok": False, "error": payload}
    okv, det = payload
    return {"ok": okv, "window": w.title, "keys": keys, "note": det +
            ("；ok=true 仅代表键事件已派发——操作后请再调 desktop_ui_tree 复核" if okv else "")}


def capture_window(pick, out_dir, backend=None, timeout=None, abort_check=None):
    """截窗口区域落 PNG，返回**路径**+尺寸（不把图像字节塞进工具返回，省小模型上下文）。
    只读，免审批；前端预览直接读同一文件。
    v1.0.800（P2-22）：timeout / abort_check 语义同 desktop_click。"""
    w, err = _resolve_window(backend, pick, timeout, abort_check)
    if err:
        return err
    ok, payload = _call_backend(backend, "capture", (w, out_dir), timeout, abort_check)
    if not ok:
        return {"ok": False, "error": payload}
    path, pw, ph = payload
    return {"ok": True, "window": w.title, "path": path, "width": pw, "height": ph}
