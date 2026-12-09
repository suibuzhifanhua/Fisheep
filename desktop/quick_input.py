# -*- coding: utf-8 -*-
"""desktop/quick_input.py — 「迷你输入条」（v1.0.807）

用户需求（原话，来自 v1.0.806 那轮讨论）：
    「②迷你输入条」——陪伴式助手的关键一环：不打开主窗口、不切视图，按一下
    热键就在屏幕中间冒出一条输入框，敲一句话回车就派活，然后接着干自己的事。

为什么是**原生窗口**而不是网页浮层：
    与 desktop/toast_tip.py（v1.0.815 起是系统通知转发壳）同一条理由——
    用户按热键时主窗口十有八九是最小化/在
    托盘里的，那时 pywebview 的 DOM 根本不存在于屏幕上。而且输入框要能拿到键盘
    焦点、要能拦截 Enter/Esc，这些都是原生窗口最直接的活。

职责边界（只做三件事，别长胖）：
    1. 热键唤出一条无边框置顶输入条（默认 Ctrl+Alt+K，可配 ui.quick_input_hotkey）；
    2. 收下一句话（Enter 发送 / Shift+Enter 换行 / Esc 收起），投进**进程内待取队列**；
    3. 前端轮询 GET /api/quick-input/poll 取走这句话，走**既有的**发送路径
       （sendOperate → streamChat）——于是「在飞就排队/插队、空闲就新起任务」
       这些语义全部免费复用，本模块一行都不用重写。

为什么用进程内队列而不是自己 POST /api/chat：
    · /api/chat 要求 pane_id / 会话 / 模式 / 模型 / 附件 一整套上下文，原生窗口
      手里一个都没有；硬凑等于在前端之外再造一份发送逻辑（必然跑偏）。
    · 队列是**纯内存、零 IO**，前端一条 GET 就能取走，失败面最小。

焦点冲突策略（用户已确认走「按你的来」）：
    agent 正在操作桌面时**不弹**输入条——那种时候弹出并抢走焦点，会把手上的
    自动点击/输入打断成乱码。此时改为系统通知告知「稍后再按」，热键本身不失效。
    判定复用 bridge/tucker 的忙口径（agent 任务在飞 / 后台批审在跑），不另造一份。

线程模型（与 toast_tip 完全一致，踩过的坑不再踩）：
    单守护线程 + PeekMessageW 泵，**绝不** PostQuitMessage（会让 webview.start()
    返回、进程秒退）。RegisterHotKey 绑定**调用线程**，所以热键必须在泵线程里注册；
    HTTP 线程改配置时只 PostMessageW 通知泵线程重注册，绝不自己调 RegisterHotKey。

全部失败都不抛：输入条是旁路，任何一步异常都只记日志——绝不能让「弹个输入框」
把主流程带崩。
"""
import os
import threading
import time

from core.logging import log_event

# ══════ 尺寸与外观（96dpi 逻辑值，实际按 DPI 缩放） ══════
# v1.0.808（用户："界面不好看 而且没有 fisheep logo 元素"）：整体重做视觉。
# 老版本是一条 640x110 的裸深色长条 + 一条绿竖条，没有任何品牌痕迹，像调试窗口。
# 现在：圆角窗口（SetWindowRgn）+ 顶部品牌行（真 app.ico 图标 + Fisheep 字标 +
# 当前热键胶囊）+ 内嵌输入面板（1px 描边）+ 底部快捷键提示行。
_BASE_W = 680
_BASE_H = 136
_LOGO_PT = 26           # 图标逻辑边长（96dpi）


def _c(r, g, b):
    """RRGGBB → Win32 COLORREF（0x00BBGGRR）。

    直接写十六进制常量太容易搞反：COLORREF 的字节序是 BGR，而设计稿/前端 CSS 都是
    RGB。统一走这个函数，改配色时只写人看得懂的 #RRGGBB。
    """
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


# v1.0.809（用户："默认是黑色的不符合软件主题 请跟随软件的夜晚白天模式进行变化"）：
# 配色拆成深浅两套，跟随主界面的深色开关（config.ui.dark_mode，由前端 applyDarkMode
# 同步过来）。之前写死一套近黑配色，浅色主题下就像一块突兀的黑板。
# 浅色档对齐 css/style.css 的 :root（--bg #f4f6f9 / --panel #fff / --border #e4e8ef /
# --ink #1c2333 / --muted #5a6572）；深色档对齐 body.dark（--bg #12161d 那一族，
# 输入条本身比主界面略亮一档，免得像贴在桌面上的洞）。
# 品牌绿 --brand #07c160 深浅两档同值（主色不随主题翻），所以单列在 _ACCENT。
_ACCENT = _c(0x07, 0xC1, 0x60)    # #07C160 品牌绿（logo 兜底 / 状态点，两档同值）
_THEMES = {
    False: {                       # 浅色（对齐 :root）
        "bg": _c(0xF4, 0xF6, 0xF9),      # #F4F6F9 窗口底
        "panel": _c(0xFF, 0xFF, 0xFF),   # #FFFFFF 输入面板底
        "line": _c(0xD4, 0xDA, 0xE4),    # #D4DAE4 描边（--border-strong，浅底上才看得见）
        "fg": _c(0x1C, 0x23, 0x33),      # #1C2333 主文字（--ink）
        "fg_dim": _c(0x5A, 0x65, 0x72),  # #5A6572 次要文字（--muted）
        "edit_bg": _c(0xFF, 0xFF, 0xFF), # 输入区白底（与面板同色）
    },
    True: {                        # 深色（对齐 body.dark）
        "bg": _c(0x17, 0x1A, 0x21),      # #171A21 窗口底
        "panel": _c(0x21, 0x26, 0x2F),   # #21262F 输入面板底
        "line": _c(0x33, 0x3B, 0x47),    # #333B47 描边
        "fg": _c(0xE8, 0xED, 0xF4),      # #E8EDF4 主文字
        "fg_dim": _c(0x8E, 0x98, 0xA8),  # #8E98A8 次要文字
        "edit_bg": _c(0x21, 0x26, 0x2F), # 输入区与面板同色（面板本身负责层次）
    },
}
# v1.0.810（用户："小窗整体圆润一点 像胶囊一样"）：圆角从 14 提到半高量级。
# 用 ratio 表达而不是写死像素——窗口高度变了（DPI 缩放）圆角也跟着变，永远是胶囊。
_RADIUS = 14            # 圆角逻辑半径下限（窗口很矮时也至少这么圆）
# 0.38 ≈ 50px（132 高窗口）：两端圆到接近半圆，肉眼就是胶囊。
# 不取 0.5 的原因：内容（logo 离左边 pad、离顶 5px）会落到圆角弧外被裁掉。
_RADIUS_RATIO = 0.38


def theme_colors(dark=False):
    """当前主题的配色表（纯函数，可单测）。

    返回 dict[str, int]（COLORREF）。绘制/着色/建画刷全部从这里取色，**不允许**
    再在绘制代码里写死颜色字面量——否则「跟随主题」又会变成只改了一半。
    """
    return dict(_THEMES[True] if dark else _THEMES[False])


def _col(name):
    """取当前主题某个颜色（_win["colors"] 由 _apply_theme 维护）。"""
    c = _win.get("colors")
    if not isinstance(c, dict):
        c = theme_colors(bool(_win.get("dark")))
    return c.get(name, 0)

# ══════ 队列口径 ══════
_MAX_PENDING = 8        # 待取上限：前端没在轮询时别把内存堆满
_MAX_TEXT = 4000        # 单条上限（与 agent/interject.py 同口径）
_TICK_MS = 60           # 泵轮询间隔

# ══════ Win32 常量 ══════
WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
ES_LEFT = 0x0000
ES_MULTILINE = 0x0004
ES_AUTOVSCROLL = 0x0040
ES_NOHIDESEL = 0x0100
SW_SHOW = 5
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
LWA_ALPHA = 0x2
# v1.0.821：IDC_ARROW —— 标准箭头光标。窗口类 hCursor 为 NULL 时，Windows
# 悬停给的是 IDC_WAIT（忙碌/加载）光标（探针实锤：GetCursor() 返回 32514）。
IDC_ARROW = 32512
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_GETDLGCODE = 0x0087
WM_CTLCOLOREDIT = 0x0133
WM_CTLCOLORSTATIC = 0x0138
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
EN_CHANGE = 0x0300
WM_ACTIVATE = 0x0006
WM_SETFOCUS = 0x0007
WM_HOTKEY = 0x0312
WM_APP = 0x8000
QS_ALLINPUT = 0x04FF
SPI_GETWORKAREA = 0x0030
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_SHIFT = 0x10
DLGC_WANTALLKEYS = 0x0004
DLGC_WANTCHARS = 0x0080
DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_SINGLELINE = 0x0020
DT_VCENTER = 0x0004
DT_NOPREFIX = 0x0800
DT_END_ELLIPSIS = 0x8000
TRANSPARENT_BKMODE = 1
GWLP_WNDPROC = -4
WM_SETFONT = 0x0030
WA_INACTIVE = 0
IMAGE_ICON = 1
PS_SOLID = 0

# 热键 ID：与 close_guard 的 _HK_TOGGLE(1)/_HK_STOP(2) 错开，避免同进程互相覆盖
_HK_ID = 31
_DEFAULT_HOTKEY = "Ctrl+Alt+K"
# 泵线程专用消息：HTTP 线程改完热键配置后靠它把「重注册」投递到泵线程
_WM_REHOOK = WM_APP + 7

# ══════ 状态 ══════
_lock = threading.Lock()
_q = {"items": []}                       # 待取队列（前端 poll 取走）
_state = {
    "thread": None, "hwnd": None, "edit": None, "stop": False,
    "ready": False,                       # 窗口建好且热键注册成功
    "hotkey_ok": False,
}
_win = {"class_done": False, "brush_bg": None, "brush_edit": None,
        "brush_accent": None, "brush_line": None, "brush_panel": None,
        "pen_line": None,
        "dark": False, "colors": None,       # v1.0.809 跟随主界面深浅主题
        "font_title": None, "font_edit": None, "font_hint": None,
        "font_brand": None, "font_capsule": None,
        "logo": None, "logo_size": 0,
        "dpi": 96, "size": (_BASE_W, _BASE_H),
        "prev_fg": None, "hotkey": None}

_dll = {"u": None, "g": None}
_dll_lock = threading.Lock()


# ══════ 纯函数（可单测，不碰 Win32） ══════
def scaled_size(dpi):
    """96dpi 逻辑尺寸 → 当前 DPI 像素尺寸。"""
    k = float(dpi or 96) / 96.0
    return max(200, int(round(_BASE_W * k))), max(60, int(round(_BASE_H * k)))


def layout(w, h):
    """控件矩形布局（纯函数）。

    结构（自上而下）：
        ┌──────────────────────────────────────────────┐
        │ [logo] Fisheep             ⌨ Ctrl+Alt+K      │  ← brand 行
        │ ┌──────────────────────────────────────────┐ │
        │ │ 输入区（EDIT，1px 描边面板）              │ │  ← edit
        │ └──────────────────────────────────────────┘ │
        │ → 工作台当前任务   Enter 发送  Esc 收起       │  ← hint 行
        └──────────────────────────────────────────────┘

    返回 dict[str, (left, top, right, bottom)]。所有矩形宽高恒 > 0 —— 极端尺寸
    （DPI 300% 或改过系统缩放）下也不会算出负高度让 EDIT 建不出来。
    """
    w, h = max(160, int(w)), max(72, int(h))
    pad = max(18, w // 26)      # v1.0.810：胶囊圆角要留出转角，内容不能贴边
    brand_h = max(20, int(h * 0.26))
    hint_h = max(14, int(h * 0.15))
    gap = max(4, pad // 2)
    edit_top = brand_h + gap
    edit_bottom = h - hint_h - gap
    if edit_bottom - edit_top < 18:          # 兜底：保证输入区至少一行高
        edit_bottom = edit_top + 18
    logo = max(14, min(brand_h - gap, int(w * 0.045)))
    close_w = max(16, int(brand_h * 0.72))     # 关闭钮方块边长（与品牌行同高缩一档）
    return {
        # 品牌行：图标 + 字标（字标左边界 = 图标右边界 + gap）
        "logo": (pad, (brand_h - logo) // 2, pad + logo, (brand_h - logo) // 2 + logo),
        "brand": (pad + logo + gap, 0, w // 2, brand_h),
        # 右上角热键胶囊（右对齐）——v1.0.810 起给关闭按钮让出右侧一格
        "hotkey": (w // 2, 0, w - pad - close_w - gap, brand_h),
        # v1.0.810（用户："小窗没有关闭按钮"）：右上角 × 关闭钮
        "close": (w - pad - close_w, (brand_h - close_w) // 2,
                  w - pad, (brand_h - close_w) // 2 + close_w),
        "edit": (pad, edit_top, w - pad, edit_bottom),
        "hint": (pad, edit_bottom + max(2, gap // 2), w - pad, h - max(3, gap // 2)),
        # 左侧品牌竖条（3px，通高）——保留为细强调线，与窗口圆角共存
        "bar": (0, 0, max(3, w // 200), h),
    }


CLOSE_TEXT = "×"      # × 乘号：微软雅黑等中文字体都有，不会掉成方块


def close_rect(w, h):
    """关闭按钮矩形（纯函数，与 layout["close"] 同源）。"""
    return layout(w, h)["close"]


def hit_close(x, y, w, h):
    """点 (x,y) 是否落在关闭按钮上（纯函数，可单测）。

    v1.0.810（用户："小窗没有关闭按钮"）：窗口是整块无边框画布，没有原生标题栏
    按钮，只能自己做命中测试。命中区比视觉方块四周各放 4px —— 鼠标点到边缘
    也算点中，不然要精准戳中 20px 的小方块。
    """
    l, t, r, b = close_rect(w, h)
    pad = 4
    return (l - pad) <= int(x) <= (r + pad) and (t - pad) <= int(y) <= (b + pad)


def edit_rect(w, h, dpi=96):
    """EDIT 子控件的实际矩形（纯函数）：layout 的 edit 区再内缩一圈留出面板内边距。

    单源：建窗与摆位两处必须用同一口径，否则第一次唤出（建窗坐标）和之后每次
    摆位（SetWindowPos 坐标）会差几个像素，输入框看起来会"跳一下"。
    """
    ex = layout(w, h)["edit"]
    inset = max(6, int(8 * (dpi or 96) / 96.0))
    left, top = ex[0] + inset, ex[1] + inset // 2
    return (left, top,
            ex[2] - inset, ex[3] - inset // 2)


def normalize(text):
    """待发文本规整：统一换行、去首尾空白、超长截断。空文本返回 ""。"""
    t = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = t.strip()
    if not t:
        return ""
    return t[:_MAX_TEXT]


def hint_text(busy_hint=False):
    """底部提示行文案（单源：界面与测试断言共用）。"""
    if busy_hint:
        return "agent 正在操作桌面，本条已排队，空闲后自动送出"
    return "→ 工作台当前任务　·　Enter 发送　Shift+Enter 换行　Esc 收起"


def placeholder_text():
    """输入框占位文案（单源）。空输入时画在 EDIT 里，用户一打字就消失。"""
    return "说一句话，回车交给工作台…"


def brand_text():
    """品牌行左侧字标（单源）。"""
    return "Fisheep"


def hotkey_capsule_text(spec=None):
    """品牌行右侧热键胶囊文案（单源）：把配置里的组合键原样显示出来。

    为什么要把热键画在窗口上：用户按热键唤出来之后，如果忘了「再按一次会怎样」
    或想改热键，屏幕上就该有线索；写死 "Ctrl+Alt+K" 又会在用户改过配置后骗人，
    所以一律读 hotkey_spec()。空串/读失败由 hotkey_spec 兜底为默认值。
    """
    return str(spec or hotkey_spec() or default_hotkey())


def default_hotkey():
    """默认热键（用户没配过时用）。选 K 的理由：与唤窗 Ctrl+Alt+Space、
    停止 Ctrl+Alt+S 都错开，且 K 在 QWERTY 右手区，单手好按。"""
    return _DEFAULT_HOTKEY


# ══════ 队列（可单测） ══════
def submit(text, pane=None):
    """把一句话投进待取队列。返回 (ok, 说明)。

    去重口径：与队尾完全相同的文本不重复入队（用户手抖按两次 Enter 只派一个活）。
    上限：超过 _MAX_PENDING 时丢**最旧**的一条——新的更贴近当下。

    v1.0.825：pane 记下"这句话该发到哪个会话"。浮窗追问（复制按钮旁边没有
    输入框，追问走迷你输入条）时，用户正看着 conv_5 的回复，热键唤出的输入条
    提交的话**必须**回到 conv_5——按 _activeKey() 猜会落到当前视图，答非所问。
    None = 不指定（老行为：前端按当前活跃 pane 派发）。
    """
    t = normalize(text)
    if not t:
        return False, "内容为空"
    with _lock:
        items = _q["items"]
        if items and items[-1]["text"] == t:
            return False, "与上一条重复"
        if len(items) >= _MAX_PENDING:
            items.pop(0)
        items.append({"text": t, "ts": time.time(),
                      "pane": _clip_pane(pane)})
        n = len(items)
    log_event(f"[quick-input] 收到一条快速输入（待取 {n} 条，{len(t)} 字，"
              f"pane={_clip_pane(pane) or '-'}）")
    return True, ""


def _clip_pane(pane):
    """paneKey 裁剪（纯函数）：只认 conv_<id>/scratch/setChatPane，最长 64。

    与 reply_popup._clip_conv 同一口径：外部输入（HTTP/浮窗）不裁剪就直通
    日志与前端，等于开了条注入路。
    """
    s = str(pane or "").strip()
    if not s or len(s) > 64:
        return None
    if s == "scratch" or s == "setChatPane" or s.startswith("conv_"):
        return s
    return None


def pending_count():
    """待取条数。"""
    with _lock:
        return len(_q["items"])


def drain():
    """取走全部待取文本（按投递顺序）。无内容返回空列表。

    兼容层：老调用方（前端 poll 的 items、既有测试）要的是字符串列表。
    要拿带 pane 的完整条目用 drain_items()。
    """
    return [it["text"] for it in drain_items()]


def drain_items():
    """取走全部待取条目（v1.0.825）：[{text, pane}, ...]。pane 可能为 None。

    浮窗追问链路用它：pane 有值时前端把话发到**那个会话**，而不是当前视图。
    """
    with _lock:
        items = _q["items"]
        _q["items"] = []
    return [{"text": it["text"], "pane": it.get("pane")}
            for it in items]


def clear():
    """清空待取队列（测试收尾/用户取消）。"""
    with _lock:
        _q["items"] = []


# ══════ 开关与热键配置（config，不是 localStorage） ══════
# 与 corner_tip 同一口径：读配置的可能是后端线程（泵线程判忙、路由报状态），
# 浏览器存储那边读不到。
def enabled():
    """迷你输入条是否启用。v1.0.830 起缺键=**关**（用户：「默认关闭，有需求自行打开」）。

    历史口径是缺键=开（v1.0.807 旁路功能「尽量可用」的取向）——但热键 Ctrl+Alt+K
    是全局的，默认开等于默认占用一个全局组合键，还常被别的软件抢注（启动日志
    里「注册失败」高频出现）。改为默认关：想用的用户去设置页勾开，勾开时
    ensure_started() 会建窗+注册热键，体验闭环。

    读配置失败仍按**关**处理：fail-closed——热键注册不了/配置读不出来时，
    宁可让用户去设置页手动开（那里能看到真实状态），也不要一个状态不明的
    全局热键挂在系统里。
    """
    try:
        from core.config_store import load_config
        ui = (load_config() or {}).get("ui") or {}
        return ui.get("quick_input") is True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 读开关失败（按关处理）：{e}")
        return False


def dark_theme():
    """主界面当前是不是深色主题（读 config.ui.dark_mode，缺键=浅色）。

    为什么走 config 而不是 localStorage：读它的是**后端泵线程与原生窗口**，
    浏览器存储那边读不到（与 corner_tip / quick_input 同一条理由）。
    前端 applyDarkMode 切换时会 POST /api/config 把 ui.dark_mode 落盘并即时通知，
    所以这里每次唤出前现读即可，不需要缓存失效机制。
    """
    try:
        from core.config_store import load_config
        ui = (load_config() or {}).get("ui") or {}
        return ui.get("dark_mode") is True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 读主题失败（按浅色处理）：{e}")
        return False


def apply_theme(dark, recreate=True):
    """切换到指定主题：更新配色表 + 重建画刷/画笔（线程安全，失败静默）。

    recreate=False 用于注册窗口类之前的「只记状态」场景（那时还没有 HDC 可用，
    画刷会在 _register_class 里一并建）。
    返回 True 表示确实发生了主题变化（调用方据此决定要不要重画窗口）。
    """
    dark = bool(dark)
    with _lock:
        changed = bool(_win.get("dark")) != dark
        _win["dark"] = dark
        _win["colors"] = theme_colors(dark)
        if not changed and _win.get("brush_bg"):
            return False
        if not recreate:
            return True
        hwnd = _state.get("hwnd")
        edit = _state.get("edit")
    _rebuild_brushes()
    # 窗口已经建好就立即重画（InvalidateRect 跨线程安全：HTTP 线程改主题、
    # 泵线程收到 WM_PAINT 才真正画）。不重画的话用户切完主题再唤出才看到新色，
    # 若输入条正显示在屏幕上，会一直保持旧配色直到被收起。
    if hwnd:
        u, _g = _u32()
        if u is not None:
            try:
                u.InvalidateRect(hwnd, None, True)
                if edit:
                    u.InvalidateRect(edit, None, True)
            except Exception as e:  # noqa: BLE001
                log_event(f"[quick-input] 换主题后重画失败（下次唤出生效）：{e}")
    return True


def _rebuild_brushes():
    """按当前配色重建画刷/画笔。

    v1.0.830 修 GDI 泄漏：旧注释说「旧句柄交给系统回收——量小可接受」，但
    深浅主题每切一次就漏 6 个 GDI 对象（brush×5 + pen×1），GDI 句柄进程上限
    10000，长期挂机+频繁切主题会耗干配额——之后 CreateSolidBrush 返回 NULL，
    自绘界面画不出（白块），日志里只有零星「重建画刷失败」极难定位。
    现在先释放旧对象再建新的（顺序不能反：先建再删会让正在画的帧拿到已删句柄）。
    """
    _u, g = _u32()
    if g is None:
        return False
    try:
        for k in ("brush_bg", "brush_panel", "brush_edit", "brush_accent",
                  "brush_line", "pen_line"):
            try:
                h = _win.get(k)
                if h:
                    g.DeleteObject(h)
            except Exception as e:  # noqa: BLE001
                log_event(f"[quick-input] 释放旧 {k} 失败（忽略）：{e}")
            finally:
                _win[k] = None
        c = _win.get("colors") or theme_colors(bool(_win.get("dark")))
        dpi = _win.get("dpi") or 96
        _win["brush_bg"] = g.CreateSolidBrush(c["bg"])
        _win["brush_panel"] = g.CreateSolidBrush(c["panel"])
        _win["brush_edit"] = g.CreateSolidBrush(c["edit_bg"])
        _win["brush_accent"] = g.CreateSolidBrush(_ACCENT)
        _win["brush_line"] = g.CreateSolidBrush(c["line"])
        _win["pen_line"] = g.CreatePen(PS_SOLID, max(1, dpi // 96), c["line"])
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 重建画刷失败（沿用旧配色）：{e}")
        return False


def hotkey_spec():
    """当前热键字符串：ui.quick_input_hotkey；缺键/空串 → 默认值。

    注意与 toggle_hotkey 的语义差异：那个「空串=关闭」，这里「空串=用默认」——
    因为迷你输入条是**主体功能**（不是可选加速键），关掉它的入口是 ui.quick_input，
    不该出现「热键留空 → 功能还在但永远唤不出来」这种半死状态。
    """
    try:
        from core.config_store import load_config
        ui = (load_config() or {}).get("ui") or {}
        spec = str(ui.get("quick_input_hotkey") or "").strip()
        return spec or _DEFAULT_HOTKEY
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 读热键失败（用默认）：{e}")
        return _DEFAULT_HOTKEY


def is_ready():
    """窗口建好且热键注册成功（路由用它告诉前端「这条通道现在能不能用」）。"""
    with _lock:
        return bool(_state["ready"])


# ══════ 忙判定（焦点冲突策略） ══════
def agent_busy():
    """agent 是否正在操作桌面。用于「忙时不抢焦点」。

    口径与 bridge/tucker 一致：agent 任务在飞 或 后台批审在跑。探测异常按**忙**处理
    （fail-closed）——无法确认时宁可不弹，也不要冒打断自动化的风险。
    """
    try:
        from agent.session import agent_task_running
        if agent_task_running():
            return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 任务状态探测失败（按忙处理）：{type(e).__name__}: {e}")
        return True
    try:
        from services import batch_flow as _bf
        if _bf.background_progress().get("running"):
            return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 批审状态探测失败（按忙处理）：{type(e).__name__}: {e}")
        return True
    return False


# ══════ Win32 原型（私有实例，不碰共享 windll） ══════
def _declare_u32(u, wintypes, ctypes):
    """声明 user32 用到的原型（v1.0.807 从 _u32 拆出：棘轮 100 行）。

    抽出来的理由不是"好看"：Win32 原型声明本身有 ~90 行，和懒加载/缓存逻辑
    挤在一个函数里就顶过巨型函数棘轮。拆开之后加一个 API 只改这一处。
    """
    u.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    u.CreateWindowExW.restype = wintypes.HWND
    u.RegisterClassExW.argtypes = [ctypes.c_void_p]
    u.RegisterClassExW.restype = wintypes.ATOM
    # v1.0.821：类光标（IDC_ARROW，系统共享光标，不要 DeleteObject）
    # 第二个参数必须是 c_void_p：IDC_ARROW 是 MAKEINTRESOURCE 宏，
    # 传 c_wchar_p 会被 ctypes 当字符串指针去解引用 32512 → 段错误。
    u.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u.LoadCursorW.restype = ctypes.c_void_p
    u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM]
    u.DefWindowProcW.restype = ctypes.c_ssize_t
    u.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM]
    u.CallWindowProcW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowLongPtrW.restype = ctypes.c_void_p
    u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    u.SetWindowLongPtrW.restype = ctypes.c_void_p
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.ShowWindow.restype = wintypes.BOOL
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               wintypes.UINT]
    u.SetWindowPos.restype = wintypes.BOOL
    u.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF,
                                             ctypes.c_ubyte, wintypes.DWORD]
    u.SetLayeredWindowAttributes.restype = wintypes.BOOL
    u.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT,
                                        ctypes.c_void_p, wintypes.UINT]
    u.SystemParametersInfoW.restype = wintypes.BOOL
    u.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                               wintypes.UINT, wintypes.UINT]
    u.PeekMessageW.restype = wintypes.BOOL
    u.TranslateMessage.argtypes = [ctypes.c_void_p]
    u.DispatchMessageW.argtypes = [ctypes.c_void_p]
    u.DispatchMessageW.restype = ctypes.c_ssize_t
    u.MsgWaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.c_void_p,
                                            wintypes.BOOL, wintypes.DWORD,
                                            wintypes.UINT]
    u.MsgWaitForMultipleObjects.restype = wintypes.DWORD
    u.BeginPaint.argtypes = [wintypes.HWND, ctypes.c_void_p]
    u.BeginPaint.restype = wintypes.HDC
    u.EndPaint.argtypes = [wintypes.HWND, ctypes.c_void_p]
    u.EndPaint.restype = wintypes.BOOL
    u.FillRect.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.HBRUSH]
    u.FillRect.restype = ctypes.c_int
    u.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                            ctypes.c_void_p, wintypes.UINT]
    u.DrawTextW.restype = ctypes.c_int
    u.DestroyWindow.argtypes = [wintypes.HWND]
    u.DestroyWindow.restype = wintypes.BOOL
    u.GetSystemMetrics.argtypes = [ctypes.c_int]
    u.GetSystemMetrics.restype = ctypes.c_int
    u.GetForegroundWindow.argtypes = []
    u.GetForegroundWindow.restype = wintypes.HWND
    # v1.0.811：回复浮窗要贴在本窗口下方，得读窗口矩形。
    # 必须声明 argtypes——HWND 是 64 位指针，不声明会被 ctypes 按 int 截断。
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    u.GetWindowRect.restype = wintypes.BOOL
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    u.SetFocus.argtypes = [wintypes.HWND]
    u.SetFocus.restype = wintypes.HWND
    u.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    u.SetWindowTextW.restype = wintypes.BOOL
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.GetKeyState.argtypes = [ctypes.c_int]
    u.GetKeyState.restype = ctypes.c_short
    u.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                 ctypes.c_uint, ctypes.c_uint]
    u.RegisterHotKey.restype = wintypes.BOOL
    u.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.UnregisterHotKey.restype = wintypes.BOOL
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                               wintypes.WPARAM, wintypes.LPARAM]
    u.PostMessageW.restype = wintypes.BOOL
    u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                               wintypes.WPARAM, wintypes.LPARAM]
    u.SendMessageW.restype = ctypes.c_ssize_t
    _declare_u32_visual(u, wintypes, ctypes)


def _declare_u32_visual(u, wintypes, ctypes):
    """v1.0.808 视觉重做新增的 user32 原型（圆角窗口 / 真 logo 图标 / EDIT 占位重绘）。

    单独一个函数是为了守住巨型函数棘轮（_declare_u32 已经 76 行）：
    加视觉相关的 API 只改这一处，不把原型声明那个函数顶过 100 行。
    """
    u.SetWindowRgn.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
    u.SetWindowRgn.restype = ctypes.c_int
    u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                             ctypes.c_int, ctypes.c_int, wintypes.UINT]
    u.LoadImageW.restype = ctypes.c_void_p
    u.DrawIconEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int,
                             ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                             wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    u.DrawIconEx.restype = wintypes.BOOL
    u.DestroyIcon.argtypes = [ctypes.c_void_p]
    u.DestroyIcon.restype = wintypes.BOOL
    u.GetDC.argtypes = [wintypes.HWND]
    u.GetDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u.ReleaseDC.restype = ctypes.c_int
    u.InvalidateRect.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
    u.InvalidateRect.restype = wintypes.BOOL


def _declare_gdi32(g, wintypes, ctypes):
    """声明 gdi32 用到的原型（同上，从 _u32 拆出）。"""
    g.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    g.CreateSolidBrush.restype = wintypes.HBRUSH
    g.CreateFontW.argtypes = [ctypes.c_int] * 5 + [
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPCWSTR]
    g.CreateFontW.restype = wintypes.HFONT
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    g.SetBkMode.restype = ctypes.c_int
    g.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    g.SetBkColor.restype = wintypes.COLORREF
    g.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    g.SetTextColor.restype = wintypes.COLORREF
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteObject.restype = wintypes.BOOL
    # v1.0.808：圆角区域 + 1px 面板描边
    g.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
    g.CreateRoundRectRgn.restype = ctypes.c_void_p
    g.RoundRect.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    g.RoundRect.restype = wintypes.BOOL
    g.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    g.CreatePen.restype = ctypes.c_void_p


def _u32():
    """懒加载私有 user32/gdi32 实例并声明原型。失败返回 (None, None)。"""
    with _dll_lock:
        if _dll["u"] is not None:
            return _dll["u"], _dll["g"]
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.WinDLL("user32", use_last_error=True)
            g = ctypes.WinDLL("gdi32", use_last_error=True)
            _declare_u32(u, wintypes, ctypes)
            _declare_gdi32(g, wintypes, ctypes)
            _dll["u"], _dll["g"] = u, g
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 加载 user32/gdi32 失败（功能不可用）：{e}")
            return None, None
        return _dll["u"], _dll["g"]


def _dpi():
    """系统 DPI（GetDpiForSystem 拿不到就回退 96）。"""
    try:
        import ctypes
        f = ctypes.WinDLL("user32", use_last_error=True).GetDpiForSystem
        return int(f()) or 96
    except Exception:  # noqa: BLE001
        return 96


def _make_font(dpi, pt, bold=False):
    _u, g = _u32()
    if g is None:
        return None
    try:
        return g.CreateFontW(-round(pt * dpi / 72.0), 0, 0, 0,
                             700 if bold else 400, 0, 0, 0, 1, 0, 0, 5, 0,
                             "Microsoft YaHei UI")
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 建字体失败（用系统默认）：{e}")
        return None


# ══════ 品牌图标 ══════
def _logo_path():
    """app.ico 的绝对路径（冻结包里在 _MEIPASS 根，开发时在仓库根）。"""
    try:
        from core.paths import resource_path
        return resource_path("app.ico")
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 取图标路径失败（不画图标）：{e}")
        return ""


def _logo_icon(size):
    """按目标像素边长加载 app.ico（懒加载 + 按尺寸缓存）。

    为什么用真 app.ico 而不是画个圆点：用户点名「没有 fisheep logo 元素」——
    这个窗口是软件的「门面」之一，必须和任务栏/exe 图标同源，否则像第三方弹窗。
    加载失败返回 None，绘制层降级成一个品牌绿圆点（不能因为没图标就不画）。
    """
    if _win.get("logo") is not None and _win.get("logo_size") == size:
        return _win["logo"]
    u, _g = _u32()
    if u is None or size <= 0:
        return None
    path = _logo_path()
    if not path or not os.path.isfile(path):
        return None
    try:
        # LR_LOADFROMFILE(0x10) | LR_SHARED(0x8000)
        hicon = u.LoadImageW(None, path, IMAGE_ICON, size, size, 0x10 | 0x8000)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 加载 logo 失败（降级为绿点）：{e}")
        return None
    _win["logo"] = hicon
    _win["logo_size"] = size
    return hicon


def _draw_panel(hdc, g, rect, radius, fill_brush, pen):
    """圆角面板（填充 + 1px 描边）。纯装饰，失败静默——绝不能因画框失败丢输入框。"""
    left, top, right, bottom = rect
    try:
        old_pen = g.SelectObject(hdc, pen) if pen else None
        old_brush = g.SelectObject(hdc, fill_brush) if fill_brush else None
        g.RoundRect(hdc, left, top, right, bottom, radius, radius)
        if old_brush:
            g.SelectObject(hdc, old_brush)
        if old_pen:
            g.SelectObject(hdc, old_pen)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 画面板失败（留纯底）：{e}")


def _draw_brand_row(hdc, u, g, lay, wintypes, ctypes):
    """品牌行：logo 图标 + Fisheep 字标 + 右上角热键胶囊。"""
    lx = lay["logo"]
    hicon = _logo_icon(lx[3] - lx[1])
    if hicon:
        try:
            # DrawIconEx(hdc, x, y, hicon, cx, cy, 0, None, DI_NORMAL=0x3)
            u.DrawIconEx(hdc, lx[0], lx[1], hicon, lx[2] - lx[0], lx[3] - lx[1],
                         0, None, 0x3)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 画 logo 失败（跳过）：{e}")
    else:
        # 降级：品牌绿圆点（没图标也要有品牌色标记）
        dot = wintypes.RECT(lx[0] + 2, lx[1] + 2, lx[2] - 2, lx[3] - 2)
        u.FillRect(hdc, ctypes.byref(dot), _win["brush_accent"])
    if _win["font_brand"]:
        g.SelectObject(hdc, _win["font_brand"])
    g.SetTextColor(hdc, _col("fg"))
    bx = lay["brand"]
    brc = wintypes.RECT(bx[0], bx[1], bx[2], bx[3])
    u.DrawTextW(hdc, brand_text(), -1, ctypes.byref(brc),
                DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    # 热键胶囊：右对齐的小圆角框 + 等宽感的热键文本
    kx = lay["hotkey"]
    label = hotkey_capsule_text(_win.get("hotkey"))
    if _win["font_capsule"]:
        g.SelectObject(hdc, _win["font_capsule"])
    pill_w = max(60, int(len(label) * 7.2) + 20)
    pill = (kx[2] - pill_w, kx[1] + 2, kx[2], kx[3] - 2)
    _draw_panel(hdc, g, pill, 9, _win["brush_panel"], _win["pen_line"])
    g.SetTextColor(hdc, _col("fg_dim"))
    prc = wintypes.RECT(pill[0] + 8, pill[1], pill[2] - 8, pill[3])
    u.DrawTextW(hdc, label, -1, ctypes.byref(prc),
                DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    _draw_close_button(hdc, u, g, lay, wintypes, ctypes)


def _draw_close_button(hdc, u, g, lay, wintypes, ctypes):
    """右上角关闭钮：淡色圆底 + ×（v1.0.810 用户要求"小窗没有关闭按钮"）。"""
    cx = lay["close"]
    try:
        _draw_panel(hdc, g, cx, max(6, (cx[3] - cx[1]) // 2),
                    _win["brush_panel"], _win["pen_line"])
        if _win["font_capsule"]:
            g.SelectObject(hdc, _win["font_capsule"])
        g.SetTextColor(hdc, _col("fg_dim"))
        rc = wintypes.RECT(cx[0], cx[1], cx[2], cx[3])
        u.DrawTextW(hdc, CLOSE_TEXT, -1, ctypes.byref(rc),
                    DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 画关闭按钮失败（跳过）：{e}")


# ══════ 绘制 ══════
def _paint(hwnd):
    """WM_PAINT：深底 + 圆角输入面板 + 品牌行（logo/字标/热键）+ 底部提示行。

    输入区本身由 EDIT 自绘（WM_CTLCOLOREDIT 给它深色底），这里只画它下面那层面板，
    让输入框看起来是「嵌在卡片里」而不是浮在窗口上。左侧那条绿色竖条已去掉——
    圆角窗口里它是唯一一个不跟圆角走的元素，看着像画歪了。
    """
    import ctypes
    from ctypes import wintypes
    u, g = _u32()
    if u is None or g is None:
        return
    ps = ctypes.create_string_buffer(256)
    hdc = u.BeginPaint(hwnd, ps)
    if not hdc:
        return
    try:
        w, h = _win["size"]
        lay = layout(w, h)
        rc = wintypes.RECT(0, 0, w, h)
        u.FillRect(hdc, ctypes.byref(rc), _win["brush_bg"])
        g.SetBkMode(hdc, TRANSPARENT_BKMODE)
        _draw_brand_row(hdc, u, g, lay, wintypes, ctypes)
        # 输入面板：EDIT 就坐在这块圆角面板里（面板比 EDIT 大 3px 留出描边）
        ex = lay["edit"]
        _draw_panel(hdc, g, (ex[0] - 3, ex[1] - 3, ex[2] + 3, ex[3] + 3),
                    max(8, corner_radius(w, h, _win.get("dpi") or 96) // 2),
                    _win["brush_panel"], _win["pen_line"])
        if _win["font_hint"]:
            g.SelectObject(hdc, _win["font_hint"])
        g.SetTextColor(hdc, _col("fg_dim"))
        hx = lay["hint"]
        hrc = wintypes.RECT(hx[0], hx[1], hx[2], hx[3])
        # v1.0.824：忙态唤出时提示行换成排队文案（hint_text(busy_hint=True)
        # 从 v1.0.807 起就是死代码，现在 _show(busy=True) 真正用上它）。
        u.DrawTextW(hdc, hint_text(busy_hint=bool(_win.get("busy_hint"))), -1,
                    ctypes.byref(hrc),
                    DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS | DT_NOPREFIX)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 绘制失败（留空底）：{e}")
    finally:
        try:
            u.EndPaint(hwnd, ps)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] EndPaint 失败（忽略）：{e}")


# ══════ 显示 / 隐藏 / 提交 ══════
def _hide():
    """收起输入条，并把焦点还给弹出前的窗口（否则焦点悬在隐藏窗口上，键盘没反应）。"""
    u, _g = _u32()
    hwnd = _state.get("hwnd")
    if u is None or not hwnd:
        return
    try:
        u.ShowWindow(hwnd, SW_HIDE)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 隐藏失败（忽略）：{e}")
    prev = _win.get("prev_fg")
    _win["prev_fg"] = None
    if prev:
        try:
            u.SetForegroundWindow(prev)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 归还焦点失败（忽略）：{e}")


def _place(hwnd):
    """居中摆在工作区（比贴边更容易被看见，也不挡任务栏）。"""
    import ctypes
    from ctypes import wintypes
    u, _g = _u32()
    if u is None:
        return
    try:
        left, top, right, bottom = 0, 0, 1920, 1080
        try:
            rc = wintypes.RECT()
            if u.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rc), 0):
                left, top, right, bottom = rc.left, rc.top, rc.right, rc.bottom
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 取工作区失败（按 1920x1080 居中）：{e}")
        w, h = _win["size"]
        x = left + max(0, (right - left - w) // 2)
        y = top + max(0, int((bottom - top - h) * 0.32))   # 略偏上：不遮屏幕中央内容
        import ctypes as _ct
        HWND_TOPMOST = _ct.c_void_p(-1)
        SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040
        u.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h,
                       SWP_NOACTIVATE | SWP_SHOWWINDOW)
        _win["pos"] = (x, y)
        _round_corners(hwnd)
        # 输入框跟着窗口挪：EDIT 是子窗口，坐标相对父窗口，位置与建窗时同一口径
        edit = _state.get("edit")
        if edit:
            ex = edit_rect(w, h, _win.get("dpi") or 96)
            u.SetWindowPos(edit, None, ex[0], ex[1], max(20, ex[2] - ex[0]),
                           max(16, ex[3] - ex[1]), SWP_NOACTIVATE | SWP_SHOWWINDOW)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 定位失败（忽略）：{e}")


def _show(busy=False):
    """唤出输入条（清空上次内容、聚焦输入框）。

    v1.0.824：busy=True 是「agent 在忙」的唤出模式——窗口照常显示、提示行
    换成排队文案（hint_text(busy_hint=True) 终于有了调用方），但**不抢前台
    焦点**（不打断自动化）；用户主动点输入框才拿焦点。
    """
    u, _g = _u32()
    hwnd = _state.get("hwnd")
    edit = _state.get("edit")
    if u is None or not hwnd:
        return False
    try:
        # v1.0.809：每次唤出前对齐主界面主题（用户在设置里切了深浅，这里必须跟上；
        # 现读 config 而不是缓存——切主题是低频动作，一次读盘换「永不显示错色」划算）。
        if apply_theme(dark_theme()):
            _round_corners(hwnd)      # 配色变了要整窗重画（含 EDIT 底色）
            try:
                u.InvalidateRect(hwnd, None, True)
                u.InvalidateRect(edit, None, True)
            except Exception as e:  # noqa: BLE001 - 重画失败不影响唤出
                log_event(f"[quick-input] 换主题重画失败（下次唤出生效）：{e}")
        # v1.0.824：忙态标记要在显示前写好——_paint 读它选提示行文案，
        # 显示后再写会先画一帧「Enter 发送」再跳成「已排队」，闪一下。
        _win["busy_hint"] = bool(busy)
        if not busy:
            _win["prev_fg"] = u.GetForegroundWindow() or None
        u.SetWindowTextW(edit, "")
        _place(hwnd)
        u.ShowWindow(hwnd, SW_SHOW)
        if not busy:
            # 闲时才抢焦点；忙时抢焦点会打断 agent 的自动点击/输入（v1.0.807
            # 的焦点冲突策略），用户点一下输入框再拿焦点。
            u.SetForegroundWindow(hwnd)
            u.SetFocus(edit)
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 唤出失败（忽略）：{e}")
        return False


def _spawn_reply_panel(text):
    """回车后就地展开回复面板（v1.0.821 连续性修复）。

    在**输入条还在屏幕上**的时候调用：此刻窗口矩形有效，正好当锚点——
    浮窗从输入条原来的位置「长出来」，输入条随后收起，观感是一次连续变形
    而不是「A 消失、B 弹出」。

    失败不阻断：回复面板是旁路，真正的内容仍由前端轮询 /api/reply-popup 推过来。
    """
    try:
        # v1.0.830：开关关了不展开浮窗（popup() 测试按钮绕过 enabled 唤出输入条
        # 的场景下，回车也不该把伴生浮窗带出来——开关语义要闭环）。
        if not enabled():
            return False
        from desktop import reply_popup
        anchor = window_rect()
        if not anchor:
            return False
        ok = reply_popup.show(brand_text(), turns=[
            {"role": "user", "text": str(text or "")},
            {"role": "agent", "text": reply_popup.PENDING_TEXT},
        ], anchor=anchor)
        if ok:
            log_event("[quick-input] 已就地展开回复面板（连续变形）")
        return bool(ok)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 展开回复面板失败（忽略，由前端补推）：{e}")
        return False


def _do_submit():
    """Enter：把输入框里的内容投进队列，收起窗口。"""
    u, _g = _u32()
    edit = _state.get("edit")
    if u is None or not edit:
        return
    try:
        n = int(u.GetWindowTextLengthW(edit) or 0)
        buf = ""
        if n > 0:
            import ctypes
            arr = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(edit, arr, n + 1)
            buf = arr.value
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 读输入内容失败（丢弃本条）：{e}")
        _hide()
        return
    ok, why = submit(buf)
    if not ok:
        log_event(f"[quick-input] 未投递：{why}")
    # v1.0.821（用户："发了你好按回车以后界面会消失 然后弹出一个新的回复界面
    # 感觉很割裂 把他弄成连续的"）：**回车那一刻就地展开回复面板**。
    #
    # 原来这条链是：Enter → 输入条收起 → 前端 2~3s 轮询才把话取走 → 再 POST
    # /api/reply-popup → 浮窗才冒出来。中间这段空窗期，用户看到的就是
    # 「小窗没了、过一会儿另一个东西弹出来」——两个界面、两次跳变，非常割裂。
    #
    # 现在：Enter 同一帧就把「我说的话 + 正在处理…」投给浮窗，浮窗在**输入条
    # 原来的位置**上长出来（anchor_rect 改了对齐口径），输入条随即收起。
    # 观感就是「输入框变成了回复面板」，一次连续变形。
    #
    # 为什么在这里做而不是等前端：原生层手上有输入条的窗口矩形（锚点）和
    # 刚读到的原文，前端轮询要 2~3s 后才拿得到——那段时间用户只看到空白。
    if buf.strip():
        _spawn_reply_panel(buf.strip())
    # 无论成败都清空并收起：空/重复内容留着只会让用户以为没发出去而反复按 Enter。
    try:
        u.SetWindowTextW(edit, "")
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 清空输入框失败（忽略）：{e}")
    _hide()


# ══════ 窗口过程 ══════
def _on_hotkey():
    """热键被按下：闲则正常唤出；忙则**仍唤出**但提示将排队（v1.0.824）。

    v1.0.824 之前：忙时直接拒绝唤出、只发系统通知。但 hint_text(busy_hint=True)
    的「本条已排队，空闲后自动送出」文案从 v1.0.807 起就是死代码——忙时根本
    弹不出窗口，用户永远看不到它。而排队语义其实早就成立：submit() 的队列
    前端照常轮询，忙碌期间取走的话会走插队/排队分流（js/12-init.js）。

    焦点冲突的顾虑（打断 agent 的自动点击/输入）依然成立，所以忙时**不抢
    前台焦点**：窗口照常显示，但不 SetForegroundWindow/SetFocus——用户主动
    点一下输入框才拿焦点。这样既不打断自动化，又让「排队」这条路径真正
    可用、可见。
    """
    if not enabled():
        return
    _show(busy=agent_busy())


def _draw_edit_placeholder(hwnd):
    """在空输入框里画占位文案（EDIT 自己不会画，只能借它的 HDC 补一笔）。

    为什么不在父窗口画：EDIT 是子窗口，会把自己的矩形整块盖住，父窗口画的字根本
    看不见。所以必须在 EDIT 的 WM_PAINT 之后、用 GetDC 直接往它的客户区补。
    失败静默——没占位提示不影响任何功能。
    """
    u, g = _u32()
    if u is None or g is None or not hwnd:
        return
    try:
        if int(u.GetWindowTextLengthW(hwnd) or 0) > 0:
            return
        import ctypes
        from ctypes import wintypes
        hdc = u.GetDC(hwnd)
        if not hdc:
            return
        try:
            g.SetBkMode(hdc, TRANSPARENT_BKMODE)
            g.SetTextColor(hdc, _col("fg_dim"))
            if _win.get("font_edit"):
                g.SelectObject(hdc, _win["font_edit"])
            rc = wintypes.RECT(2, 2, 4096, 512)
            u.DrawTextW(hdc, placeholder_text(), -1, ctypes.byref(rc),
                        DT_LEFT | DT_SINGLELINE | DT_NOPREFIX)
        finally:
            u.ReleaseDC(hwnd, hdc)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 画占位文案失败（忽略）：{e}")


def _edit_wndproc(hwnd, msg, wparam, lparam):
    """EDIT 子类过程：拦 Enter（发送）/ Esc（收起）/ Shift+Enter（换行放行）。"""
    u, _g = _u32()
    old = _win.get("edit_oldproc")
    if msg == WM_KEYDOWN:
        vk = int(wparam or 0)
        if vk == VK_RETURN:
            shift = False
            try:
                shift = bool(u and (int(u.GetKeyState(VK_SHIFT)) & 0x8000))
            except Exception:  # noqa: BLE001
                shift = False
            if not shift:
                _do_submit()
                return 0
        elif vk == VK_ESCAPE:
            _hide()
            return 0
    if msg == WM_PAINT:
        res = 0
        if old:
            try:
                res = u.CallWindowProcW(old, hwnd, msg, wparam, lparam)
            except Exception as e:  # noqa: BLE001
                log_event(f"[quick-input] 原窗口过程绘制失败（忽略）：{e}")
        _draw_edit_placeholder(hwnd)
        return res
    if msg == WM_GETDLGCODE:
        return DLGC_WANTALLKEYS | DLGC_WANTCHARS
    if msg == WM_CHAR and int(wparam or 0) == VK_RETURN:
        # v1.0.824：Shift+Enter 的换行符要放行。原来无条件吃掉回车字符——
        # WM_KEYDOWN 那层已经放行了 Shift+Enter，但 EDIT 收不到 '\r' 就不会
        # 换行，提示行写着"Shift+Enter 换行"实际却敲不出来。只有**没按 Shift**
        # 的回车才吃（那是提交，不能往输入框里塞换行符）。
        shift = False
        try:
            shift = bool(u and (int(u.GetKeyState(VK_SHIFT)) & 0x8000))
        except Exception:  # noqa: BLE001
            shift = False
        if not shift:
            return 0        # 吃掉回车产生的控制字符（否则输入区里会插一个换行符）
    if old:
        try:
            return u.CallWindowProcW(old, hwnd, msg, wparam, lparam)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 原窗口过程调用失败（丢弃该消息）：{e}")
    return 0


def _paint_edit_bg(hdc):
    """给 EDIT 上深色底（**必须由父窗口处理 WM_CTLCOLOREDIT**）。

    v1.0.808 修正：原来这段写在 EDIT 的子类过程里，永远收不到这条消息——Win32 的
    WM_CTLCOLOREDIT 是**父窗口**收到的（子控件请求父窗口决定画刷）。结果是输入框
    一直是系统白底，在深色条上像贴了一张纸，也正是用户说的「界面不好看」。
    返回画刷句柄（EDIT 用它擦背景）。**着色失败也要返回画刷**——brush_edit 本身就是
    深色的，返回 None 会让系统退回默认白底，比文字色没设好更难看。
    """
    g = _dll.get("g")
    brush = _win.get("brush_edit")
    if not brush or not hdc:
        return None
    if g is None:
        return brush
    try:
        g.SetBkColor(hdc, _col("edit_bg"))
        g.SetTextColor(hdc, _col("fg"))
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 输入框文字色设置失败（底色仍走深色画刷）：{e}")
    return brush


def _wndproc(hwnd, msg, wparam, lparam):
    u, _g = _u32()
    if msg == WM_PAINT:
        _paint(hwnd)
        return 0
    if msg == WM_ERASEBKGND:
        return 1
    if msg == WM_CTLCOLOREDIT:
        # 父窗口负责决定 EDIT 的底色/字色（消息语义见 _paint_edit_bg）
        brush = _paint_edit_bg(wparam)
        if brush:
            return brush
    if msg == WM_LBUTTONUP:
        # v1.0.810：点右上角 × 收起输入条（其余区域不响应，避免误触收起）
        try:
            _w, _h = _win["size"]
            x = int(lparam or 0) & 0xFFFF
            y = (int(lparam or 0) >> 16) & 0xFFFF
            if hit_close(x, y, _w, _h):
                _hide()
                return 0
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 关闭按钮命中测试失败（忽略）：{e}")
    if msg == WM_HOTKEY and int(wparam or 0) == _HK_ID:
        _on_hotkey()
        return 0
    if msg == _WM_REHOOK:
        _register_hotkey(hwnd)
        return 0
    if msg == WM_COMMAND and int(lparam or 0) >> 16 == EN_CHANGE:
        # EDIT 内容变了 → 让输入框重画（占位文案要跟着出现/消失）
        try:
            u.InvalidateRect(_state.get("edit"), None, True)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 重画输入框失败（忽略）：{e}")
        return 0
    if msg == WM_CLOSE:
        _hide()
        return 0
    if msg in (WM_DESTROY,):
        return 0        # 不用 PostQuitMessage（会打断宿主泵）
    if u is None:
        return 0
    return u.DefWindowProcW(hwnd, msg, wparam, lparam)


_WNDPROC = None
_EDITPROC = None
if os.name == "nt":
    try:
        import ctypes
        _WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_size_t, ctypes.c_ssize_t)(_wndproc)
        _EDITPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_size_t, ctypes.c_ssize_t)(_edit_wndproc)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 创建窗口过程失败（功能不可用）：{e}")
        _WNDPROC = None
        _EDITPROC = None


# ══════ 窗口类 / 建窗 / 热键 ══════
_CLASS_NAME = "FisheepQuickInput"


def _register_class():
    """注册窗口类（进程内一次）。失败返回 False。"""
    if _win["class_done"]:
        return True
    if _WNDPROC is None:
        return False
    import ctypes
    from ctypes import wintypes
    u, g = _u32()
    if u is None or g is None:
        return False

    class WNDCLASSEX(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT),
                    ("lpfnWndProc", ctypes.c_void_p), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON)]
    try:
        dpi = _dpi()
        _win["dpi"] = dpi
        _win["size"] = scaled_size(dpi)
        # v1.0.809：配色跟着主界面深浅走。已经由 apply_theme 显式设过的就尊重它
        # （测试/主题切换路径），否则现读一次 config；之后 _show 每次再校准。
        if not isinstance(_win.get("colors"), dict):
            _win["dark"] = dark_theme()
            _win["colors"] = theme_colors(_win["dark"])
        c = _win["colors"]
        _win["brush_bg"] = g.CreateSolidBrush(c["bg"])
        _win["brush_panel"] = g.CreateSolidBrush(c["panel"])
        _win["brush_edit"] = g.CreateSolidBrush(c["edit_bg"])
        _win["brush_accent"] = g.CreateSolidBrush(_ACCENT)
        _win["brush_line"] = g.CreateSolidBrush(c["line"])
        _win["pen_line"] = g.CreatePen(PS_SOLID, max(1, dpi // 96), c["line"])
        _win["font_brand"] = _make_font(dpi, 12, bold=True)
        _win["font_capsule"] = _make_font(dpi, 9)
        _win["font_edit"] = _make_font(dpi, 11)
        _win["font_hint"] = _make_font(dpi, 8)
        # 老键位保留（外部/测试可能读过），语义与新键一致
        _win["font_title"] = _win["font_brand"]
        _win["logo"] = None
        _win["logo_size"] = 0
        wc = WNDCLASSEX()
        wc.cbSize = ctypes.sizeof(wc)
        wc.lpfnWndProc = ctypes.cast(_WNDPROC, ctypes.c_void_p)
        wc.hbrBackground = _win["brush_bg"]
        wc.lpszClassName = _CLASS_NAME
        wc.hIcon = _logo_icon(32) or None
        wc.hIconSm = _logo_icon(16) or None
        # v1.0.821：类必须设 hCursor，否则悬停显示 IDC_WAIT 忙碌光标
        # （探针实锤：类光标为 NULL → 鼠标移上去 GetCursor() 返回 32514）。
        wc.hCursor = u.LoadCursorW(None, ctypes.cast(ctypes.c_wchar_p(IDC_ARROW),
                                                       ctypes.c_void_p))
        if not u.RegisterClassExW(ctypes.byref(wc)):
            log_event("[quick-input] 窗口类已存在或注册失败，继续尝试建窗")
        _win["class_done"] = True
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 注册窗口类失败（功能不可用）：{e}")
        return False


def corner_radius(w, h, dpi=96):
    """窗口圆角半径（纯函数）：胶囊化 = 高度的 RATIO 倍，下限 _RADIUS。

    v1.0.810（用户："小窗整体圆润一点 像胶囊一样"）：原来固定 14px，在 136 高的
    窗口上只是「有点圆」；现在按高度算，0.5 倍就是两端全圆的胶囊。
    与窗口实际尺寸/DIP 绑定，换 DPI 也保持胶囊比例。
    """
    k = float(dpi or 96) / 96.0
    base = max(int(_RADIUS * k), int(int(h) * _RADIUS_RATIO))
    return max(6, min(base, int(int(w) / 2), int(int(h) / 2)))


def _round_corners(hwnd):
    """把窗口裁成圆角（SetWindowRgn 接管 region 所有权，不必自己删）。

    WS_POPUP + 无边框的窗口默认是直角，在高 DPI 下像一块板砖。用 GDI 造一个圆角
    矩形 region 交给窗口，视觉上就与主界面卡片一致了。失败静默：直角也能用。
    """
    u, g = _u32()
    if u is None or g is None or not hwnd:
        return False
    try:
        w, h = _win["size"]
        r = corner_radius(w, h, _win.get("dpi") or 96)
        rgn = g.CreateRoundRectRgn(0, 0, w + 1, h + 1, r * 2, r * 2)
        if not rgn:
            return False
        return bool(u.SetWindowRgn(hwnd, rgn, True))
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 圆角裁剪失败（保持直角）：{e}")
        return False


def _create_window():
    """建隐藏的输入条窗口 + EDIT 子控件。失败返回 (None, None)。"""
    u, _g = _u32()
    if u is None:
        return None, None
    try:
        w, h = _win["size"]
        hwnd = u.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
            _CLASS_NAME, "Fisheep 快速输入", WS_POPUP,
            0, 0, w, h, None, None, None, None)
        if not hwnd:
            return None, None
        u.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
        _round_corners(hwnd)
        ex = edit_rect(w, h, _win.get("dpi") or 96)
        edit = u.CreateWindowExW(
            0, "EDIT", "",
            WS_CHILD | WS_VISIBLE | ES_LEFT | ES_MULTILINE | ES_AUTOVSCROLL | ES_NOHIDESEL,
            ex[0], ex[1], max(20, ex[2] - ex[0]), max(16, ex[3] - ex[1]),
            hwnd, None, None, None)
        if edit:
            try:
                if _win.get("font_edit"):
                    u.SendMessageW(edit, WM_SETFONT, _win["font_edit"], 1)
                old = u.SetWindowLongPtrW(edit, GWLP_WNDPROC,
                                          _ct_cast(_EDITPROC))
                _win["edit_oldproc"] = old
            except Exception as e:  # noqa: BLE001
                log_event(f"[quick-input] 子类化输入框失败（Enter/Esc 可能不生效）：{e}")
        return hwnd, edit
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 建窗失败（功能不可用）：{e}")
        return None, None


def _ct_cast(fn):
    import ctypes
    return ctypes.cast(fn, ctypes.c_void_p)


def _register_hotkey(hwnd):
    """注册/重注册热键（**必须在泵线程**调用：RegisterHotKey 绑定调用线程）。

    返回是否注册成功。失败只记日志——用户可能把热键改成了与别的软件冲突的组合，
    这时功能退化为「只能从设置页测试唤出」，不该把泵线程搞崩。
    """
    u, _g = _u32()
    if u is None or not hwnd:
        return False
    spec = hotkey_spec()
    try:
        from desktop.close_guard import parse_hotkey
        parsed = parse_hotkey(spec)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 解析热键失败（不注册）：{e}")
        parsed = None
    if parsed is None:
        log_event(f"[quick-input] 热键 {spec!r} 不可解析（不注册，功能退化为仅测试可用）")
        with _lock:
            _state["hotkey_ok"] = False
        return False
    mods, vk = parsed
    try:
        u.UnregisterHotKey(hwnd, _HK_ID)     # 先卸旧的（同 ID 会覆盖，但显式卸更可控）
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 卸载旧热键失败（继续注册）：{e}")
    try:
        ok = bool(u.RegisterHotKey(hwnd, _HK_ID, mods, vk))
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 注册热键异常（忽略）：{e}")
        ok = False
    with _lock:
        _state["hotkey_ok"] = ok
        _state["ready"] = bool(ok and _state.get("hwnd"))
    _win["hotkey"] = spec
    if ok:
        log_event(f"[quick-input] 热键已注册：{spec}")
    else:
        log_event(f"[quick-input] 热键 {spec} 注册失败（可能被别的软件占用）")
    return ok


def request_rehook():
    """HTTP 线程改完热键配置后调它：把「重注册」投递到泵线程（线程安全）。"""
    u, _g = _u32()
    hwnd = _state.get("hwnd")
    if u is None or not hwnd:
        return False
    try:
        return bool(u.PostMessageW(hwnd, _WM_REHOOK, 0, 0))
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 投递重注册消息失败：{e}")
        return False


# ══════ 消息泵 ══════
def _pump(hwnd):
    """PeekMessageW + MsgWaitForMultipleObjects（**零 WM_QUIT**，见模块头注）。"""
    import ctypes
    u, _g = _u32()
    if u is None:
        return
    msg = ctypes.create_string_buffer(128)
    while not _state["stop"]:
        try:
            while u.PeekMessageW(msg, None, 0, 0, 1):     # PM_REMOVE
                u.TranslateMessage(msg)
                u.DispatchMessageW(msg)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 消息泵异常（退出泵）：{e}")
            return
        try:
            u.MsgWaitForMultipleObjects(0, None, False, _TICK_MS, QS_ALLINPUT)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 等待失败（退化为 sleep）：{e}")
            time.sleep(_TICK_MS / 1000.0)


def _run():
    """守护线程主体：注册类 → 建窗 → 注册热键 → 泵。"""
    try:
        if not _register_class():
            return
        hwnd, edit = _create_window()
        if not hwnd:
            return
        with _lock:
            _state["hwnd"] = hwnd
            _state["edit"] = edit
        _register_hotkey(hwnd)
        _pump(hwnd)
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 输入条线程异常退出：{e}")
    finally:
        with _lock:
            _state["hwnd"] = None
            _state["edit"] = None
            _state["ready"] = False


def _ensure_thread():
    """确保泵线程在跑（懒启动，只起一次）。"""
    with _lock:
        t = _state["thread"]
        if t is not None and t.is_alive():
            return True
        _state["stop"] = False
        t = threading.Thread(target=_run, daemon=True, name="quick-input")
        _state["thread"] = t
    try:
        t.start()
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 启动输入条线程失败（功能不可用）：{e}")
        return False


# ══════ 对外入口 ══════
def ensure_started():
    """按配置启动输入条（开机/保存配置后调）。关闭状态返回 False 且不建窗。"""
    if os.name != "nt":
        return False
    if not enabled():
        return False
    return _ensure_thread()


def start_daemon():
    """daemon 名册用入口：按配置启动并返回泵线程对象（未启用/非 Windows 返回 None）。

    为什么单独一个入口而不是直接用 ensure_started：core.daemon 的存活检查要**线程
    对象**（spec["thread"]），返回 bool 会让名册永远显示「无法证实线程在跑」。
    """
    if os.name != "nt" or not enabled():
        return None
    _ensure_thread()
    with _lock:
        return _state["thread"]


def popup(force=False):
    """从外部（设置页「测试一次」）主动唤出输入条。

    force=True 跳过「忙则提示」的焦点保护——测试按钮的语义是「我现在就要看它
    长什么样」，用户是自己按的按钮，不存在「抢焦点打断自动化」的意外。
    返回 True=已唤出；False=不可用（非 Windows / 窗口起不来）。
    """
    if os.name != "nt":
        return False
    if not _ensure_thread():
        return False
    # 线程刚起时窗口可能还没建好：最多等 1.5s（测试按钮场景，可以接受这点延迟）
    for _ in range(30):
        with _lock:
            if _state.get("hwnd"):
                break
        time.sleep(0.05)
    if not force and agent_busy():
        # v1.0.824：与热键路径同口径——忙时也唤出（不抢焦点、提示行显示
        # 「已排队」），不再只发系统通知拒之门外。force 语义不变（跳过忙保护）。
        return _show(busy=True)
    return _show()


def window_rect():
    """输入条当前的窗口矩形 (left, top, right, bottom)；拿不到返回 None。

    v1.0.811（用户：「浮窗加在这里 这里输入完以后自动展开浮窗显示对话」）：
    回复浮窗要贴在输入条**正下方**，就得知道输入条在哪。坐标只有原生窗口自己
    清楚（网页那侧拿不到别的原生窗口的位置），所以由这里读一次 GetWindowRect。

    注意**不判断是否可见**：用户按 Enter 后输入条立刻收起（_hide），但浮窗还应该
    出现在它刚才的位置——那时候窗口矩形仍然有效（只是不可见），这正是我们要的
    锚点。窗口销毁/未建时返回 None，浮窗退回右下角。
    """
    u, _g = _u32()
    hwnd = _state.get("hwnd")
    if u is None or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        rc = wintypes.RECT()
        if not u.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
        if rc.right - rc.left < 80 or rc.bottom - rc.top < 20:
            return None
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 读窗口矩形失败（浮窗按右下角摆）：{e}")
        return None


def stop():
    """停掉泵线程并销毁窗口（进程退出/测试收尾用）。"""
    with _lock:
        _state["stop"] = True
        hwnd = _state.get("hwnd")
        _state["ready"] = False
    u, _g = _u32()
    if u is not None and hwnd:
        try:
            u.UnregisterHotKey(hwnd, _HK_ID)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 退出时卸载热键失败（忽略）：{e}")
        try:
            u.DestroyWindow(hwnd)
        except Exception as e:  # noqa: BLE001
            log_event(f"[quick-input] 销毁窗口失败（忽略）：{e}")
