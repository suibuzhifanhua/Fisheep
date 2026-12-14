# -*- coding: utf-8 -*-
"""desktop/reply_popup.py — 「回复浮窗」（v1.0.810 起，v1.0.811 改为对话面板）

用户需求（原话）：
    v1.0.810：「小窗输入以后出现小浮窗界面进行回复   浮窗可以有按钮转到软件主页面
      （方便只有简单问题的用户使用没必要直接转到软件）」
    v1.0.811：「浮窗加在这里 这里输入完以后自动展开浮窗显示对话」（附截图：浮窗就在
      迷你输入条**正下方**、与输入条同宽对齐）

为什么是独立模块而不是复用弱提醒通道：
    弱提醒（desktop/toast_tip.py，v1.0.815 起是转发 Windows 通知的壳）只是**一行
    信息**——告诉你「事情做完了」。而这里要装的是一整段对话：得能换行、能滚动、
    能读完、还得有一个明确的出口按钮。两条通道的尺寸、生命周期、交互都不同，硬塞
    进一个窗口只会两边都别扭，所以拆开。

与另外三条通道的分工（不要再造第四条）：
    · desktop/attention.py —— 强提醒（审批/选择/技能确认）：必须回来点按钮。
    · desktop/toast_tip.py —— 弱提醒（信息类）：v1.0.815 起转发 Windows 通知中心。
    · desktop/reply_popup.py（本模块）—— **对话正文**：迷你输入条提交后立刻在它
      正下方展开，用户问的那句话与 agent 的回复都在里面，边生成边更新。
    · desktop/tray.py      —— 兜底通道：本模块起不来时降级为托盘气泡。

v1.0.811 的两处关键变化（相对 v1.0.810）：
  1. 内容模型从「一条正文」变成「一串 turns」：浮窗装的是**对话**，用户气泡与 agent
     回复分段绘制。提交那一刻就能看到自己说了什么，不必等 agent 答完才弹。
  2. 位置从「屏幕右下角」变成「**贴锚点**」：锚点就是迷你输入条，浮窗排在它正下方、
     与它同宽对齐；下方空间不够就翻到上方。这才是用户画的那张图的意思。

设计要点：
  1. WS_EX_NOACTIVATE：弹出来不抢焦点——用户可能正看着别的窗口等答案。
     点关闭 / 点按钮 / 滚轮都还能用（这些不依赖窗口激活）。
  2. 对话正文**自绘**（DrawTextW + 自己算滚动），不用只读 EDIT：
     只读 EDIT 要吃键盘焦点才能滚，而本窗口刻意不激活；自绘 + WM_MOUSEWHEEL
     才是「看一眼就走」的正确交互。
  3. 尺寸按 DPI 缩放，逻辑尺寸写死常量，别用像素硬编码；高度按对话内容估。
  4. 任何一步失败都只记日志：回复浮窗是旁路，绝不能把派活的主流程带崩。
"""
import ctypes
import os
import threading
import time

from core.logging import log_event

# ══════ Win32 常量（只列本模块用到的） ══════
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x00080000
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
LWA_ALPHA = 0x2

# v1.0.821：IDC_ARROW —— 标准箭头光标。窗口类的 hCursor 为 NULL 时，Windows
# 悬停给的是 IDC_WAIT（忙碌/加载）光标（探针实锤：GetCursor() 返回 32514）。
IDC_ARROW = 32512
IDC_WAIT = 32514

WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_MOUSEWHEEL = 0x020A
QS_ALLINPUT = 0x04FF
SPI_GETWORKAREA = 0x0030
DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_WORDBREAK = 0x0010
DT_NOPREFIX = 0x0800
DT_SINGLELINE = 0x0020
DT_VCENTER = 0x0004
DT_CALCRECT = 0x0400
DT_END_ELLIPSIS = 0x8000
TRANSPARENT_BKMODE = 1
PS_SOLID = 0
NULL_BRUSH = 5          # GetStockObject 索引：空画刷（=不填充）
NULL_PEN = 8            # GetStockObject 索引：空画笔（=不描边）
IMAGE_ICON = 1


def _c(r, g, b):
    """RRGGBB → Win32 COLORREF（0x00BBGGRR）。与 toast_tip / quick_input 同口径。"""
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


_ACCENT = _c(0x07, 0xC1, 0x60)
# v1.0.813（用户："这个界面不符合软件整体风格"）：配色**逐键对齐 css/style.css**。
# 上一版把 bg/panel 用反了——窗口底给纯白 #FFFFFF、正文卡片给浅灰 #F4F6F9，而主界面
# 是 --bg #F4F6F9 打底、--panel #FFFFFF 做卡片。等于反着来：浮窗成了一块比桌面还亮
# 的白板，卡片反而比底更暗（凹陷），既没有卡片感也不像同一个软件。
# 现在：窗口底 = --bg，正文卡片 = --panel，卡片描边 = --border，窗口外框 = --border-strong。
# 深色档取 quick_input 的值（#171A21/#21262F）而不是主界面的 #12161D：两条小窗上下
# 紧挨着，底色差一档会看着像两块不相干的板子；quick_input 当初就是特意比主界面亮
# 一档，免得贴在桌面上像个洞。
_THEMES = {
    False: {                        # 浅色（逐键对齐 css :root）
        "bg": _c(0xF4, 0xF6, 0xF9),        # --bg 窗口底
        "panel": _c(0xFF, 0xFF, 0xFF),     # --panel 正文卡片
        "line": _c(0xE4, 0xE8, 0xEF),      # --border 卡片描边
        "outline": _c(0xD4, 0xDA, 0xE4),   # --border-strong 窗口外框（浅底上才看得见）
        "fg": _c(0x1C, 0x23, 0x33),        # --ink
        "fg_dim": _c(0x5A, 0x65, 0x72),    # --muted
        "btn": _c(0x07, 0xC1, 0x60),       # 主按钮底（品牌绿）
        "btn_fg": _c(0xFF, 0xFF, 0xFF),    # 主按钮字（白）
        # v1.0.813：用户气泡**不用品牌绿**——主界面 .msg.user 的实际配色是
        # --panel2 中性底 + --border-strong 描边 + --ink 字（见 style.css 1932/1941 行，
        # v1.0.511 起"气泡中性化"）。上一版画成浅绿气泡，跟主界面里自己说的话长得
        # 完全不一样，这正是用户说的"不符合软件整体风格"。
        "bubble": _c(0xFA, 0xFB, 0xFD),    # --panel2
        "bubble_fg": _c(0x1C, 0x23, 0x33),  # --ink
        "bubble_line": _c(0xD4, 0xDA, 0xE4),  # --border-strong
        # ── v1.0.823 新增（UI 重构用）──
        "sep": _c(0xE4, 0xE8, 0xEF),       # --border 分隔线（标题行下方那条）
        "title": _c(0x1C, 0x23, 0x33),     # --ink 标题
        "status": _c(0x5A, 0x65, 0x72),    # --muted 状态文案
        "avatar_bg": _c(0x07, 0xC1, 0x60),  # 品牌绿圆标底
        "avatar_fg": _c(0xFF, 0xFF, 0xFF),
        "brand_soft": _c(0xE8, 0xF8, 0xEF),  # 品牌绿淡底（状态点底）
    },
    True: {                         # 深色（对齐 body.dark + quick_input）
        "bg": _c(0x17, 0x1A, 0x21),        # 与迷你输入条同底
        "panel": _c(0x21, 0x26, 0x2F),     # 正文卡片（比底亮一档）
        "line": _c(0x2A, 0x31, 0x3C),      # --border
        "outline": _c(0x33, 0x3B, 0x47),   # 窗口外框
        "fg": _c(0xE8, 0xED, 0xF4),        # --ink
        "fg_dim": _c(0x8E, 0x98, 0xA8),    # --muted
        "btn": _c(0x07, 0xC1, 0x60),
        "btn_fg": _c(0xFF, 0xFF, 0xFF),
        "bubble": _c(0x20, 0x26, 0x2F),    # --panel2 深色档
        "bubble_fg": _c(0xE8, 0xED, 0xF4),
        "bubble_line": _c(0x3A, 0x42, 0x4E),  # --border-strong 深色档
        # ── v1.0.823 新增（UI 重构用）──
        "sep": _c(0x2A, 0x31, 0x3C),
        "title": _c(0xE8, 0xED, 0xF4),
        "status": _c(0x8E, 0x98, 0xA8),
        "avatar_bg": _c(0x07, 0xC1, 0x60),
        "avatar_fg": _c(0xFF, 0xFF, 0xFF),
        "brand_soft": _c(0x14, 0x2C, 0x20),
    },
}

# ══════ 行为参数 ══════
# v1.0.826a（用户："自动隐藏去掉 主动点x才关闭"）：TTL 改为**永不过期**。
#
# 历史：90 秒 TTL + 悬停 30 秒宽限 + 点击 120 秒续期，一路打补丁——但只要
# "到期自动隐藏"这个机制在，就总有"用户还在读/还在操作，浮窗却收走了"的
# 时刻（v1.0.821/825a 两次实测都是它）。用户明确要的是**主动关闭**：× 按钮
# 和「开 主界面」都在，自动收起没有存在价值。
# 实现取 _TTL = inf：deadline = now + inf = inf，`now >= inf` 恒 False，
# 到期分支成为死代码（保留不删——显式传 ttl 的调用方仍可设有限时长，
# 行为向后兼容）；hover/点击续期逻辑照旧无害。
_TTL = float("inf")     # 永不过期：只有 × / 「开 主界面」/ hide() 会收起浮窗


def _is_forever(deadline):
    """这个 deadline 是不是"永不自动收起"（v1.0.829）。

    _TTL=inf 时 show() 算出的 deadline 是 inf；浮点溢出或异常路径也可能给出
    极大值——一律按"永不过期"对待（宁可多显示，不许自动收走）。判不了
    （None/异常）按 False 处理，退回普通到期语义。
    """
    try:
        import math
        return math.isinf(float(deadline))
    except Exception:  # noqa: BLE001
        return False
_TICK_MS = 60
# v1.0.821（用户："这个界面按不动 隔一会以后就会闪退"）：**悬停宽限从 3 秒拉长**。
#
# 原来鼠标悬在浮窗上时，每拍只把 deadline 续到 now+3.0 秒。于是用户**鼠标一移开**
# （去看别处、想点主界面、鼠标自然下滑到任务栏），3 秒整浮窗就自己消失了——
# 实测就是"3.0s 可见性 True → False"。用户说的"闪退"根本不是崩溃，是**自动隐藏**
# （进程一直活着，窗口自己收起来）。
#
# 3 秒不够人把一句话读完，更不够人把鼠标从浮窗挪到按钮上（挪的过程中就过期了）。
# 改成 30 秒：悬停期间浮窗稳稳地留着，用户想点按钮/读正文都有充足时间；
# 真要关，点 × 或「打开主界面」即可。
# v1.0.826a：_TTL=inf 后本宽限只对显式传有限 ttl 的调用方有意义，保留。
_HOVER_GRACE = 30.0
# v1.0.825a：点击后续期时长——比 hover 宽限再长一档（点击意味着用户在**操作**
# 浮窗而不只是看，复制失败重试、读完再点开主界面，都该有更长的从容期）。
# v1.0.826a：_TTL=inf 后同上，保留（显式有限 ttl 场景仍生效）。
_CLICK_GRACE = 120.0
_MARGIN = 16
_RADIUS = 18            # v1.0.823：窗口圆角 14 → 18（对齐主界面 --r-xl 卡片口径，
                         # 原来 14 是"比主界面小一号"的圆角，浮窗看着像贴上去的小纸片）
_LINE_STEP = 40         # 滚轮一格的像素（约一行半，跟浏览器手感接近）
# v1.0.818（用户："出字不像软件里面一个个出来，而是回答完成以后一下弹出"）：
# 浮窗是原生 GDI 绘制，没有主界面那套打字机（js/10b-tw-follow.js 的 33ms tick）。
# 前端每 800ms 推一次正文，若浮窗直接画全文，用户看到的就是"一段一段蹦出来"，
# 最后一到收尾更是整段瞬间铺满——正是用户抱怨的观感。
# 这里在浮窗侧补一层**逐字揭示**：正文到了不等于立刻画出来，按 60ms 一拍逐字上屏。
_REVEAL_CPS = 40         # 揭示速度（字/秒）：中文阅读速度的两倍左右，不至于看不全
_REVEAL_MIN_DUR = 0.4    # 一段揭示的最短时长（秒）：太短就没有"逐字"的感觉
_REVEAL_MAX_DUR = 1.2    # 一段揭示的最长时长（秒）：正文越长也不能拖太久
_REVEAL_MAX_STEP = 120   # 每拍最多揭示多少字（与主界面打字机 TW_STEP_CAP 同量级：
                         # 超长正文按"每拍一行"推进，不能为凑时长把一步拉到几百字）
# v1.0.813：下限从 300 收到 210——两句话的问答撑出 300 高会有一大块空板，
# 看着像加载失败（用户截图里那块空白就是这个）。210 够放"用户一句 + 回复三行"。
_BASE_W, _BASE_H = 430, 210
_MIN_W = 380            # 贴锚点时的宽度下限（太窄了对话读不了）
_LAYOUT_MIN_GAP = 0.4   # 同轮流式摆位最小间隔（秒）：正文 800ms 一推，摆位 ≤2.5Hz
_MAX_CHARS = 4000       # 单条正文上限：再多也不该塞进浮窗，该去主界面看
# ---- v1.0.811：对话模型 ----
_MAX_TURNS = 24         # 最多画几段对话（再多就把前面挤掉，浮窗不是会话页）
_TURN_GAP = 8           # 段间距（逻辑像素）
_LINE_H = 20            # 单行高度（逻辑像素，用于估算窗口高度）
_EM = 14.0              # 一个汉字的宽度（逻辑像素，用于估算折行）
_HDR_H = 55             # 标题行 + 分隔线 + 间距（逻辑像素）
_FTR_H = 59             # 动作行（分隔线 + 间距 + 按钮 + 底距）
_BODY_PAD = 8           # 正文区上内边距（逻辑像素）
_BODY_INSET = 10        # 正文左右相对内容区再让一档（气泡描边需要呼吸）
_ANCHOR_GAP = 0         # 与锚点的间隙：0 = 紧贴输入条原来占的那块地方

# ══════ v1.0.823：回复浮窗 UI 重构 ══════
# 用户原话：「这个界面重构一下ui」。
#
# 上一版的结构是「logo + Fisheep + × / 一块大白板正文 / 右下角一颗绿按钮」。
# 问题不是配色（配色已经对齐 style.css 了），而是**结构**：整个浮窗就是一块板，
# 品牌行、正文、按钮各占一块，谁也不挨着谁，看着像三张纸叠在一起；而主界面
# 的语言是「细边框卡片 + 标题 + 内容 + 明确的动作区」。
#
# 这一版按主界面工作台卡片的结构重排：
#   ┌──────────────────────────────────────────┐
#   │ [logo] Fisheep · 回复            [ × ]   │ ← 标题行（细分隔线收口）
#   ├──────────────────────────────────────────┤
#   │  ┌──────────────────────────────────┐    │
#   │  │ 正文内容（不再套白卡，底即面板）  │    │ ← 内容区
#   │  └──────────────────────────────────┘    │
#   │  ────────────────────────────────────    │
#   │  [ 开　主界面 ]                    状态  │ ← 动作行（按钮左置 + 状态右置）
#   └──────────────────────────────────────────┘
#
# 关键改动（每一条都对应主界面里真实存在的东西，不是自创样式）：
#   ① 品牌行右侧不再只有 ×，而是「Fisheep · 回复」+ 细分隔线 —— 主界面卡片
#      都有标题栏 + 1px 分隔线（--border），浮窗原来完全没有层次。
#   ② 正文不再画成「白卡嵌在灰底里」的双层结构 —— 主界面 .msg.agent 是**纯文本
#      无气泡**（style.css 638 行起，v1.0.511 起就中性化了）。原来浮窗给 agent
#      回复套了一张白卡，等于给纯文本又加了层框，深浅主题下都像"补丁"。
#   ③ 用户气泡保留，但描边改用 --border（细），不再用 --border-strong（重），
#      并把圆角从 12 收到 10 —— 主界面 .msg.user 用的是 --bubble-r(16/16/6/16)。
#   ④ 按钮从「右下角孤立一颗」改成「动作行左置的胶囊」，右侧补一枚状态点
#      （正在处理 / 已完成），对应主界面 agent 气泡的 typing 指示器。
#   ⑤ 全部尺寸从「魔数」改成下面这几个令牌，DPI 缩放只在一处乘。
_TTL_NOTE = ""          # 占位：状态文案由 _status_text 产出，不进常量表

# v1.0.823 尺寸令牌（逻辑像素，96dpi 基准）
_UI = {
    "pad": 16,          # 窗口左右内边距
    "title_h": 44,      # 标题行高度
    "radius_win": 18,   # 窗口圆角
    "radius_card": 12,  # 内容区圆角（--r-lg）
    "radius_btn": 9,    # 按钮圆角（--r-md 8 略放大到 9，与 32px 高按钮相称）
    "radius_bubble": 10,   # 用户气泡圆角
    "bubble_min_w": 44,    # 用户气泡最小宽（对应主界面 .msg.user 的 width:fit-content）
    "btn_h": 32,        # 按钮高
    "btn_w": 116,       # 按钮宽
    "btn_pad_x": 16,    # 按钮内左右留白
    "copy_w": 56,       # v1.0.825：次按钮（复制）宽——比主按钮窄，字少
    "sep": 1,           # 分隔线粗细
    "gap": 10,          # 元素间距
    "dot_r": 3,         # 状态点半径
    "av": 22,           # 头像/标识圆标直径
}


# 对外暴露的默认停留秒数（路由读它，不必去摸 _TTL 这个私有名）
DEFAULT_TTL = _TTL

CLOSE_TEXT = "\u00d7"
BTN_TEXT = "\u5f00\u3000\u4e3b\u754c\u9762"   # "开　主界面"（中间全角空格，按钮不显窄）
# v1.0.825：复制按钮。GDI 自绘文本没有选择功能，长回复想搬走只能整段复制——
# 这是纯文本通道的最基本出口（主界面 .msg.agent 有 copy 按钮，浮窗对齐）。
COPY_TEXT = "复制"   # "复制"
ROLE_USER = "user"
# v1.0.823（用户："这个界面重构一下ui"）：标题与状态文案。
# 原来标题只有 "Fisheep" 一个孤字（浮窗看着像没有标题），也没有任何地方说明
# 「现在是在跑还是已经答完了」——用户只能靠正文有没有省略号去猜。补上副标题与
# 状态行之后，浮窗的信息结构与主界面卡片一致：标题区说清这是什么，状态区说清
# 现在什么情况，动作区给出出口。
TITLE_SUBTEXT = "· 回复"
STATUS_PENDING = "正在处理…"
STATUS_DONE = "已完成"
STATUS_IDLE = "等待提问"
# v1.0.825：状态行三态扩展。pending/done 之外，前端还会告诉浮窗这句话此刻是
# 「排队中」「已插队」还是「轮次上限暂停」——排队/插队是用户在小窗按 Enter 那刻
# 就该知道的事（原来要等下一轮开始才有任何反馈）；paused 则是 v1.0.824 文案
# 三态的落地面：通知里说了"点继续"，浮窗状态行也得说同一句。
STATUS_QUEUED = "已排队，本轮答完自动发送"
STATUS_INTERJECTED = "已插队，模型做完手上这步就看到"
STATUS_PAUSED = "已达轮次上限，回主界面点「继续」"
# status 白名单：HTTP 传来的 status 只认这三个词，其余一律按内容自判
# （pending/done）——与 normalize_turns 的 role 白名单同一思路：外部输入不设防，
# 绘制层就得处处设防。
_STATUS_EXPLICIT = ("queued", "interjected", "paused")
ROLE_AGENT = "agent"
# v1.0.813（用户："这个界面会卡死"）：占位正文的**唯一**识别口径。
# 前端派活那一刻投的就是这句，之后每 800ms 用真实正文覆盖。只要它还在，说明这轮
# 还没答完——浮窗既不能到期自动消失（用户会以为崩了），也不能一动不动（看着像卡死）。
PENDING_TEXT = "正在处理…"   # "正在处理…"
_PENDING_DOTS = ("", "·", "··", "···")
# v1.0.814（用户："这里会卡住软件那边显示是正常的"）：主界面 agent 气泡开跑时先塞的
# 占位文案也会被轮询抓到并推过来——`addMsg(pane, "agent", "正在思考", ...)` 把这句
# 写进了 dataset.raw，浮窗就显示一句**永远不会更新**的假回答，而主界面流式正常。
# 这些字符串都不是回答，一律按「还在跑」处理：不超时、继续播动画。
# 前端 v1.0.814 已改成不推占位句；这里是第二道闸——前端漏了（旧缓存页）也不该
# 显示一句不动的假回答。
_PENDING_ALIASES = (
    "正在思考",
    "推理中",
    "正在推理",
    "（内容为空）",
)


def theme_colors(dark=False):
    """当前主题的配色表（纯函数）。"""
    return dict(_THEMES[True] if dark else _THEMES[False])


def _col(name):
    """取当前主题某个颜色。"""
    c = _win.get("colors")
    if not isinstance(c, dict):
        c = theme_colors(bool(_win.get("dark")))
    return c.get(name, 0)


def dark_theme():
    """主界面是否深色（config.ui.dark_mode，缺键=浅色）。与另外两条原生窗同口径。"""
    try:
        from core.config_store import load_config
        ui = (load_config() or {}).get("ui") or {}
        return ui.get("dark_mode") is True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 读主题失败（按浅色处理）：{e}")
        return False


def brand_text():
    """品牌字标（单源，与另外两条原生窗一致）。"""
    return "Fisheep"


def clip_text(msg, limit=_MAX_CHARS):
    """正文裁剪（纯函数）：超长截断并加省略号提示去主界面看全文。"""
    t = str(msg or "").strip()
    if len(t) <= limit:
        return t
    return t[:limit].rstrip() + "\n\n…（内容较长，点下方按钮回主界面看全文）"


def normalize_turns(turns):
    """对话归一化（纯函数）：把外部传来的 turns 洗成可绘制的列表。

    为什么必须洗：turns 来自 HTTP JSON，字段可能缺、类型可能错、条数可能失控。
    绘制层不该做防御式判断（那样每个画函数都要写一遍），统一在这里收口：
      · 只认 {role, text}，role 白名单 user/agent（未知当 agent——宁可画成回复，
        也不要因为一个拼错的 role 把整段对话丢掉）；
      · text 去首尾空白，空段丢掉（空气泡在浮窗里只是噪音）；
      · 超过 _MAX_TURNS 时保留**最近的**若干段（用户关心的是刚说的和刚答的）。
    """
    out = []
    for it in (turns or []):
        if not isinstance(it, dict):
            continue
        text = clip_text(it.get("text"))
        if not text:
            continue
        role = str(it.get("role") or ROLE_AGENT).strip().lower()
        if role not in (ROLE_USER, ROLE_AGENT):
            role = ROLE_AGENT
        out.append({"role": role, "text": text})
    if len(out) > _MAX_TURNS:
        out = out[-_MAX_TURNS:]
    return out


def est_lines(text, width, em=_EM):
    """估算一段文本折行后占几行（纯函数，不调 GDI）。

    为什么要在 GDI 之外估一次：窗口**高度**得在建窗/摆位时定下来，那时没有 HDC；
    等画的时候再量就晚了（窗口已经按老高度画出来了）。估算只需让高度大致贴合，
    真实折行由 DrawTextW 负责——估多一行少一行，视觉上都看不出来。
    """
    w = max(1.0, float(width))
    per_line = max(1, int(w / max(1.0, float(em))))
    lines = 0
    for seg in str(text or "").split("\n"):
        n = len(seg)
        lines += max(1, (n + per_line - 1) // per_line)
    return max(1, lines)


def _body_inner_width(body_w, dpi=96):
    """正文可用宽度（逻辑像素，纯函数）。

    v1.0.823：把「正文区宽 → 文字可用宽」这条换算收成**一个函数**。原来
    dialog_height 用 `width - 36`、turn_blocks 也用 `width - 36`，而实际布局是
    左右各 pad(16) + 各 inset(10)。两处口径跟真实布局对不上 → 估算的行数
    与真实折行不一致 → 窗口高度不是偏高就是偏低。现在三处共用这一个函数。

    参数是**正文区宽度**（窗口宽减掉左右 pad），不是窗口宽：
      · dialog_height 传 width - 2*pad
      · turn_blocks / 绘制层传布局里的 body 宽
    """
    k = float(dpi or 96) / 96.0
    return max(60.0, (float(body_w) - 2 * _BODY_INSET) / k)


def dialog_height(turns, width, dpi=96):
    """按对话内容估算窗口高度（纯函数）。

    约束：不低于 _BASE_H（两句话的问答也得有个像样的窗口），不高于 520 逻辑像素
    （浮窗是「看一眼」的通道，铺满半个屏幕就变成主界面了）。

    v1.0.813：把正文卡片的上下内边距（_BODY_PAD × 2）算进去。之前漏了，估算高度
    比实际内容矮 20px，最后一段总被裁掉半行。

    v1.0.823：_HDR_H/_FTR_H 改成与新布局对齐（标题行 55 / 动作行 59），
    正文上内边距只算一次（下方紧跟分隔线，不再需要第二份留白）。
    """
    k = float(dpi or 96) / 96.0
    body_w = float(width) - 2 * _UI["pad"]      # 去掉窗口左右内边距
    inner = _body_inner_width(body_w, dpi)      # 再去掉正文区左右内缩
    total = (_HDR_H + _FTR_H + _BODY_PAD) * k
    for t in normalize_turns(turns):
        # 用户气泡自带左右留白，可用宽度少一档
        avail = inner - (24 if t["role"] == ROLE_USER else 0)
        total += est_lines(t["text"], avail) * _LINE_H * k + _TURN_GAP * k
    return int(max(_BASE_H, min(total, 520 * k)))


def turn_blocks(turns, width, dpi=96):
    """把对话排成绘制块（纯函数）：[(role, text, rect_top, rect_bottom), ...]。

    rect 用的是**相对正文区顶部**的 y 坐标（不是窗口坐标）——绘制时加正文区
    top 即可，滚动偏移也只在绘制层加一次。高度用 est_lines 估算，与 dialog_height
    同口径，所以窗口高度和内容高度不会打架。

    v1.0.823：width 参数的口径统一为**正文区宽度**（窗口宽减掉左右 pad）。
    绘制层传的正是 layout()["body"] 的宽度，dialog_height 传的是 width - 2*pad，
    两者现在一致（原来差着一个 pad，估算行数偏多 → 窗口偏高）。
    """
    k = float(dpi or 96) / 96.0
    inner = _body_inner_width(width, dpi)
    out = []
    y = 0.0
    for t in normalize_turns(turns):
        avail = inner - (24 if t["role"] == ROLE_USER else 0)
        h = est_lines(t["text"], avail) * _LINE_H
        out.append((t["role"], t["text"], int(y * k), int((y + h) * k)))
        y += h + _TURN_GAP
    return out


def bubble_left(text, inner_l, inner_r):
    """用户气泡的左边界（纯函数）：气泡宽度随内容收窄、整体靠右。

    为什么气泡不拉满整行：拉满就变成一个引用块，看不出「这是我随口说的一句话」。
    宽度取「最长一行估算宽度 ×1.15」并夹在 [最小气泡宽, 整行] 之间——短句得到小气泡，
    长句仍然占满可用宽度（不会因为太长而溢出）。

    v1.0.823：下限从**半行**收到 44px。半行（≈190px）那条下限是为了"短句也别太窄"，
    但主界面 .msg.user 是 `width:fit-content`——「你好」两个字在主界面里就是一个
    只装得下两个字的小气泡。浮窗里「你好」却撑成半行宽，看着像一条横幅。
    现在下限改成 44px（够放 4~6 个字），与主界面的收缩行为对齐。
    """
    inner_l, inner_r = int(inner_l), int(inner_r)
    maxw = max(1, inner_r - inner_l)
    longest = max([len(s) for s in str(text or "").split("\n")] or [0])
    want = int(longest * _EM * 1.15) + 24
    want = max(_UI["bubble_min_w"], min(maxw, want))
    return max(inner_l, inner_r - want)


# ══════ 纯函数：尺寸与布局 ══════
def scaled_size(dpi=96, width=0, height=0):
    """96dpi 逻辑尺寸 → 当前 DPI 像素尺寸。

    v1.0.811：宽度可以跟锚点（迷你输入条）走——用户要的是「浮窗贴在输入条下面」，
    宽度不一致就会看着像两块不相干的东西。width/height 传 0 时用默认逻辑尺寸。
    """
    k = float(dpi or 96) / 96.0
    w = int(width or _BASE_W * k)
    h = int(height or _BASE_H * k)
    return max(240, w), max(160, h)


def layout(w, h, dpi=96):
    """控件矩形布局（纯函数）。

    v1.0.823 重构后的结构（对齐主界面工作台卡片）：

        ┌────────────────────────────────────────┐
        │ (◉) Fisheep · 回复              [ × ] │  ← title 行
        │ ────────────────────────────────────── │  ← sep 分隔线
        │                                        │
        │   正文（用户气泡 + agent 纯文本）         │  ← body 内容区
        │                                        │
        │ ────────────────────────────────────── │  ← sep 分隔线
        │ ● 状态                        [ 开 主界面 ] │  ← action 行
        └────────────────────────────────────────┘

    所有尺寸都从 _UI 令牌来，DPI 缩放只乘一次 k；不再有散落的魔数
    （上一版 pad/brand_h/btn_h/btn_w/gap 各算各的，缩放后彼此对不齐）。

    动作行的排布跟主界面 composer 一致：**主按钮靠右**（composer 的发送键也在最右），
    状态点与文案靠左 —— 视线从左读到右正好是"现在什么状态 → 我可以做什么"。
    """
    w, h = max(200, int(w)), max(140, int(h))
    k = float(dpi or 96) / 96.0
    pad = max(10, int(round(_UI["pad"] * k)))
    title_h = max(26, int(round(_UI["title_h"] * k)))
    btn_h = max(22, int(round(_UI["btn_h"] * k)))
    btn_w = max(72, int(round(_UI["btn_w"] * k)))
    copy_w = max(40, int(round(_UI["copy_w"] * k)))   # v1.0.825：复制按钮宽
    gap = max(5, int(round(_UI["gap"] * k)))
    sep = max(1, int(round(_UI["sep"] * k)))
    av = max(12, int(round(_UI["av"] * k)))          # 品牌圆标
    close_w = max(16, int(round(title_h * 0.62)))
    dot = max(4, int(round(_UI["dot_r"] * 2 * k)))    # 状态点直径
    # 动作行：分隔线 + 按钮行
    action_h = btn_h + gap + sep
    body_top = title_h + sep + gap
    body_bottom = h - pad - action_h
    if body_bottom - body_top < 40:                 # 兜底：正文区至少留两行
        body_bottom = body_top + 40
    # 状态文案（左侧）给够宽度，别与右侧按钮挤到一起
    status_w = max(30, int(round(72 * k)))
    act_top = body_bottom + sep + gap
    # 副标题的位置在绘制时按字标实际宽度算（_text_width），这里只给一个**上限区域**：
    # 从品牌名起点到 × 之前。绘制时会取 min(量出的宽度, 这个右界)。
    brand_r = w - pad - close_w - gap
    sub_w = max(24, int(round(60 * k)))
    return {
        "pad": pad,
        "title": (0, 0, w, title_h),
        "logo": (pad, (title_h - av) // 2, pad + av, (title_h - av) // 2 + av),
        "brand": (pad + av + gap, 0, brand_r, title_h),
        "subtitle": (pad + av + gap, 0, brand_r + sub_w, title_h),
        "close": (w - pad - close_w, (title_h - close_w) // 2,
                  w - pad, (title_h - close_w) // 2 + close_w),
        "sep_top": (pad, title_h, w - pad, title_h + sep),
        "body": (pad, body_top, w - pad, body_bottom),
        "sep_bottom": (pad, body_bottom, w - pad, body_bottom + sep),
        "action": (pad, act_top, w - pad, act_top + btn_h),
        "btn": (w - pad - btn_w, act_top, w - pad, act_top + btn_h),
        # v1.0.825：复制按钮在主按钮左侧（次按钮不抢主按钮的右端位）。
        # 状态文案区右界同步让位，避免小窗口里文案与复制钮叠上。
        "copy": (w - pad - btn_w - gap - copy_w, act_top,
                 w - pad - btn_w - gap, act_top + btn_h),
        "status": (pad, act_top, pad + status_w, act_top + btn_h),
        "dot": (pad, act_top + (btn_h - dot) // 2, pad + dot, act_top + (btn_h + dot) // 2),
    }


def hit(rect, x, y, pad=4):
    """点 (x,y) 是否落在矩形内（纯函数，四周各放宽 pad）。"""
    l, t, r, b = rect
    return (l - pad) <= int(x) <= (r + pad) and (t - pad) <= int(y) <= (b + pad)


def clamp_scroll(offset, content_h, view_h):
    """滚动偏移夹紧（纯函数）：内容比视口矮就不许滚（否则正文会被推上去留白）。"""
    if content_h <= view_h:
        return 0
    return max(0, min(int(offset), int(content_h) - int(view_h)))


def scrollbar_rect(body, content_h, scroll, dpi=96):
    """正文区右侧细滚动条的滑块矩形（纯函数）。内容不超时返回 None。

    v1.0.825：滚轮能滚但**看不出还能滚**——正文被裁掉多少、滚到哪了全靠猜。
    滑块高度 = 视口/内容 比例 × 轨道高，位置 = scroll/(content-view) × 剩余。
    轨道不画（浮窗底已经够花），只画 4px 宽的圆头滑块，与主界面滚动条同思路。
    """
    l, t, r, b = body
    view_h = b - t
    if content_h <= view_h or view_h <= 0:
        return None
    k = float(dpi or 96) / 96.0
    w = max(3, int(round(4 * k)))
    track_h = view_h - 4
    thumb_h = max(18, int(round(track_h * float(view_h) / float(content_h))))
    if thumb_h >= track_h:
        return None
    movable = track_h - thumb_h
    max_scroll = content_h - view_h
    frac = 0.0 if max_scroll <= 0 else float(scroll) / float(max_scroll)
    frac = max(0.0, min(1.0, frac))
    top = t + 2 + int(round(movable * frac))
    return (r - w - 2, top, r - 2, top + thumb_h)


def corner_rect(work, size, margin=_MARGIN):
    """贴工作区右下角的窗口矩形（纯函数）。work/size 都是 (l, t, r, b)/(w, h)。"""
    wl, wt, wr, wb = work
    w, h = size
    left = max(wl, wr - w - margin)
    top = max(wt, wb - h - margin)
    return left, top, left + w, top + h


def anchor_rect(work, anchor, size, gap=_ANCHOR_GAP):
    """把浮窗排在锚点（迷你输入条）**正下方**（纯函数）。

    v1.0.811（用户截图：浮窗就在输入条下面，同一列）：
        ┌──────────────────┐  ← 迷你输入条（anchor）
        └──────────────────┘
        ┌──────────────────┐
        │ 对话…            │  ← 本浮窗，同宽、左边界对齐
        └──────────────────┘

    规则：
      · 宽度跟随锚点，但不低于 _MIN_W（输入条很窄时浮窗也要能读）；
      · 左边界与锚点对齐，越界则贴工作区边（浮窗不许出屏）；
      · v1.0.821：**上沿与锚点对齐**（不是下沿）——输入条按回车后立刻收起，
        回复面板就顶在它原来的位置上「长出来」。原来浮窗排在锚点**下方**，
        中间空出一块，输入条一收、浮窗再冒出来 = 用户说的「消失然后弹出，很割裂」；
        现在两者**同一块地方**，看着就是输入条变成了回复面板；
      · 下方放不下 → 贴着工作区底部（不翻到锚点上方，避免跳到视线外）。
    返回 (left, top, right, bottom)。anchor 为 None/非法时按右下角摆。
    """
    wl, wt, wr, wb = work
    w, h = size
    if not anchor or len(anchor) != 4:
        return corner_rect(work, size)
    al, at, ar, ab = [int(v) for v in anchor]
    if ar - al < 80 or ab - at < 20:      # 锚点不像个窗口：退回右下角
        return corner_rect(work, size)
    w = max(int(_MIN_W), min(int(w), int(wr - wl)))
    left = max(wl, min(al, wr - w))
    # v1.0.821：从锚点**上沿**开始（输入条原来的位置），不是从下沿。
    top = at
    if top + h > wb:
        top = max(wt, wb - h)      # 下方放不下 → 贴工作区底部（不翻到上方）
    return left, top, left + w, top + h


# ══════ 状态 ══════
_lock = threading.Lock()
_state = {
    "content": None,     # {"title","turns":[{role,text}],"deadline","alpha"} —— 单份对话，新的覆盖旧的
    "thread": None,
    "hwnd": None,
    "stop": False,
    "scroll": 0,
    "hover": False,
    # v1.0.825：点「开 主界面」时记下的目标会话（take_nav 取走即清）。
    "nav": None,
    # v1.0.825a（用户实测"点复制/点按钮后隔一会浮窗闪退消失"）：最近一次交互
    # （点击任意按钮）的 monotonic 时间。TTL 到期判定除了"鼠标在窗内"还要看
    # "刚刚点过"——用户点了复制失败正想再试，浮窗却在他手底下到期消失，
    # 观感就是闪退。点击续期 _CLICK_GRACE 秒。
    "last_click": 0.0,
}
_win = {"class_done": False, "brush_bg": None, "brush_panel": None,
        "brush_line": None, "brush_btn": None, "brush_bubble": None, "pen_line": None,
        "pen_outline": None, "pen_bubble": None,
        # v1.0.823：UI 重构新增
        "brush_sep": None, "brush_avatar": None, "brush_dot": None,
        "font_brand": None, "font_body": None, "font_btn": None, "font_status": None,
        "status_pending": None,   # v1.0.823：状态行上一次渲染时的 pending 值
        "dpi": 96, "dark": False, "colors": None, "logo": None, "logo_size": 0,
        "size": (_BASE_W, _BASE_H), "content_h": 0, "anchor": None,
        "pending_resize": False,
        "shown": False}

_dll = {"u": None, "g": None, "k": None}   # k = kernel32（剪贴板用，v1.0.825a）
_dll_lock = threading.Lock()


def _declare_protos(u, g, wintypes, ctypes):
    """声明 user32/gdi32 用到的原型（v1.0.811 从 _u32 拆出：巨型函数棘轮 100 行）。

    抽出来的理由不是"好看"：Win32 原型声明本身有 ~90 行，和懒加载/缓存逻辑挤在
    一个函数里就顶过巨型函数棘轮（v1.0.811 加了 GetStockObject 之后实测 102 行）。
    拆开之后加一个 API 只改这一处。
    """
    u.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    u.CreateWindowExW.restype = wintypes.HWND
    u.RegisterClassExW.argtypes = [ctypes.c_void_p]
    u.RegisterClassExW.restype = wintypes.ATOM
    # v1.0.821：类光标。LoadCursorW(NULL, IDC_ARROW) 取**系统共享**箭头光标。
    _declare_cursor_proto(u, ctypes)
    u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM]
    u.DefWindowProcW.restype = ctypes.c_ssize_t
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
    u.GetCursorPos.argtypes = [ctypes.c_void_p]
    u.GetCursorPos.restype = wintypes.BOOL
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
    u.SetWindowRgn.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
    u.SetWindowRgn.restype = ctypes.c_int
    u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                             ctypes.c_int, ctypes.c_int, wintypes.UINT]
    u.LoadImageW.restype = ctypes.c_void_p
    u.DrawIconEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int,
                             ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                             wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    u.DrawIconEx.restype = wintypes.BOOL
    u.InvalidateRect.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
    u.InvalidateRect.restype = wintypes.BOOL
    g.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    g.CreateSolidBrush.restype = wintypes.HBRUSH
    g.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [
        wintypes.LPCWSTR]
    g.CreateFontW.restype = wintypes.HFONT
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    g.SetBkMode.restype = ctypes.c_int
    g.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    g.SetTextColor.restype = wintypes.COLORREF
    g.GetStockObject.argtypes = [ctypes.c_int]
    g.GetStockObject.restype = wintypes.HGDIOBJ
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteObject.restype = wintypes.BOOL
    g.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
    g.CreateRoundRectRgn.restype = ctypes.c_void_p
    # RoundRect(hdc, l, t, r, b, 椭圆宽, 椭圆高) —— 7 个参数，少一个就
    # 直接 TypeError（argtypes 不匹配），面板与按钮会整块消失。
    g.RoundRect.argtypes = [wintypes.HDC] + [ctypes.c_int] * 6
    g.RoundRect.restype = wintypes.BOOL
    # v1.0.823：状态点用 Ellipse（真圆点，不是 FillRect 的方块）
    g.Ellipse.argtypes = [wintypes.HDC] + [ctypes.c_int] * 4
    g.Ellipse.restype = wintypes.BOOL
    g.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    g.CreatePen.restype = wintypes.HPEN
    g.IntersectClipRect.argtypes = [wintypes.HDC] + [ctypes.c_int] * 4
    g.IntersectClipRect.restype = ctypes.c_int
    # 裁剪区是 DC 的状态，不还原会把后面画的按钮一起裁掉 → 必须 Save/RestoreDC
    g.SaveDC.argtypes = [wintypes.HDC]
    g.SaveDC.restype = ctypes.c_int
    g.RestoreDC.argtypes = [wintypes.HDC, ctypes.c_int]
    g.RestoreDC.restype = wintypes.BOOL
    _declare_rect_proto(u, wintypes, ctypes)   # v1.0.824：GetWindowRect 原型


def _declare_rect_proto(u, wintypes, ctypes):
    """声明 GetWindowRect 原型（v1.0.824 单独拆出，别把 _declare_protos 撑过棘轮）。

    _resize 一直在用 GetWindowRect 却从没声明过原型：HWND 是 64 位指针，
    ctypes 不声明 argtypes 时按 int 默认转换，高地址句柄会被截断成非法值
    → 读矩形失败走"按需重设"分支，浮窗尺寸/位置错乱。quick_input 早已声明
    并有测试锁（_declare_u32），这里补齐同款。
    """
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    u.GetWindowRect.restype = wintypes.BOOL


def _declare_cursor_proto(u, ctypes):
    """声明 LoadCursorW 原型（v1.0.821 单独拆出，别把 _declare_protos 撑过棘轮）。

    第二个参数必须是 c_void_p 而不是 c_wchar_p：IDC_ARROW 是 **MAKEINTRESOURCE
    宏**（低 16 位放 ID），传 c_wchar_p 会被 ctypes 当成"字符串指针"去解引用
    32512 这个非法地址 —— 直接段错误。实测：
        LoadCursorW(NULL, MAKEINTRESOURCE(32512)) → 0x10003（IDC_ARROW）
        LoadCursorW(NULL, MAKEINTRESOURCE(32514)) → 0x10007（IDC_WAIT，忙碌光标）
    """
    u.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u.LoadCursorW.restype = ctypes.c_void_p


def _declare_clipboard_protos(u, k32, wintypes, ctypes):
    """声明剪贴板相关原型（v1.0.825a 单独拆出，别把 _declare_protos 撑过棘轮）。

    kernel32 的 GlobalAlloc/GlobalLock **必须 restype=c_void_p**——HGLOBAL 是
    64 位句柄，ctypes 不声明时默认按 c_int 转换，高地址句柄被截断成非法值 →
    GlobalLock 拿坏指针返回 0 → 复制失败（v1.0.825 用户实测两次 ok=False 的
    根因，与 v1.0.824 的 GetWindowRect 截断同类：指针型返回值凡用必声明）。
    声明放这里（_u32 懒加载时一次）而不是 _copy_to_clipboard 函数体内——
    函数体内改共享 windll 签名并发下会互踩（test_wecom_windows 棘轮拦的正是它）。
    """
    u.OpenClipboard.argtypes = [wintypes.HWND]
    u.OpenClipboard.restype = wintypes.BOOL
    u.EmptyClipboard.restype = wintypes.BOOL
    u.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    u.SetClipboardData.restype = ctypes.c_void_p
    # v1.0.827：GetClipboardData 同样是指针返回——测试的读回验证用它，
    # 不声明 restype 会截断 64 位句柄 → GlobalLock(坏指针) → access
    # violation（build 串行 pytest 实炸，与写入路径同款坑）。
    u.GetClipboardData.argtypes = [wintypes.UINT]
    u.GetClipboardData.restype = ctypes.c_void_p
    u.CloseClipboard.restype = wintypes.BOOL
    k32.GlobalAlloc.restype = ctypes.c_void_p          # 64 位 HGLOBAL
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p           # 64 位指针
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.restype = wintypes.BOOL
    k32.GlobalFree.argtypes = [ctypes.c_void_p]
    k32.GlobalFree.restype = ctypes.c_void_p


def _u32():
    """懒加载私有 user32/gdi32 实例并声明原型。失败返回 (None, None)，调用方降级。

    v1.0.825a：顺带加载 kernel32（剪贴板用）——原型声明集中在 _u32 这一次
    （_declare_clipboard_protos），不在函数体内改共享签名（并发互踩，棘轮拦的）。
    """
    with _dll_lock:
        if _dll["u"] is not None:
            return _dll["u"], _dll["g"]
        try:
            from ctypes import wintypes
            u = ctypes.WinDLL("user32", use_last_error=True)
            g = ctypes.WinDLL("gdi32", use_last_error=True)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            _declare_protos(u, g, wintypes, ctypes)
            _declare_clipboard_protos(u, k, wintypes, ctypes)
            _dll["u"], _dll["g"], _dll["k"] = u, g, k
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 加载 user32/gdi32 失败（降级为托盘气泡）：{e}")
            return None, None
        return _dll["u"], _dll["g"]


def _kernel32():
    """缓存的 kernel32 实例（原型已在 _u32 里声明）。拿不到返回 None。"""
    _u32()
    return _dll.get("k")


# ══════ 绘制 ══════
def _dpi():
    """屏幕 DPI（取失败按 96）。"""
    try:
        u, _g = _u32()
        if u is None:
            return 96
        hdc = u.GetDC(None) if hasattr(u, "GetDC") else None
        if not hdc:
            return 96
        try:
            dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)   # LOGPIXELSX
            return int(dpi) if dpi else 96
        finally:
            try:
                u.ReleaseDC(None, hdc)
            except Exception as e:  # noqa: BLE001
                log_event(f"[reply-popup] ReleaseDC 失败（忽略）：{e}")
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 取 DPI 失败（按 96）：{e}")
        return 96


def _make_font(dpi, pt, bold=False):
    """建字体（负高度 = 字符高度，pt 才是真 pt）。"""
    try:
        _u, g = _u32()
        if g is None:
            return None
        px = -max(9, int(round(pt * float(dpi or 96) / 72.0)))
        return g.CreateFontW(px, 0, 0, 0, 700 if bold else 400, 0, 0, 0,
                             134, 0, 0, 0, 0, "\u5fae\u8f6f\u96c5\u9ed1")
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 建字体失败（用系统默认）：{e}")
        return None


def _logo_path():
    """真 app.ico 路径（与任务栏/exe 同源）。"""
    try:
        from core.paths import resource_path
        p = resource_path("app.ico")
        return p if p and os.path.exists(p) else ""
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 取 logo 路径失败（用品牌色兜底）：{e}")
        return ""


def _logo_icon(size):
    """懒加载 logo 图标（按尺寸缓存）。"""
    if _win.get("logo") and _win.get("logo_size") == size:
        return _win["logo"]
    p = _logo_path()
    if not p:
        return None
    u, _g = _u32()
    if u is None:
        return None
    try:
        h = u.LoadImageW(None, p, IMAGE_ICON, size, size, 0x10 | 0x8000)
        if h:
            _win["logo"], _win["logo_size"] = h, size
        return h
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 加载 logo 失败（用品牌色兜底）：{e}")
        return None


def _draw_round_rect(hdc, g, rect, radius, brush, pen):
    """圆角矩形（填充 + 描边）。

    v1.0.811 修：brush/pen 传 None 时**必须换成 NULL_BRUSH / NULL_PEN**，不能只是
    「不 SelectObject」。RoundRect 会用 DC 当前画刷填充——那是 GDI 默认的白色，
    于是「只描边不填充」的整窗外框会把深色底刷成一块白板（深色主题下实测：品牌行
    和按钮行全变白）。空画刷才是「不填充」的正确表达。
    """
    l, t, r, b = rect
    ob = op = None
    try:
        ob = g.SelectObject(hdc, brush or _null_brush())
        op = g.SelectObject(hdc, pen or _null_pen())
        g.RoundRect(hdc, l, t, r, b, radius, radius)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 画圆角矩形失败（跳过）：{e}")
    finally:
        try:
            if ob:
                g.SelectObject(hdc, ob)
            if op:
                g.SelectObject(hdc, op)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 还原画刷失败（忽略）：{e}")


def _null_brush():
    """GDI 空画刷（NULL_BRUSH=5）：RoundRect 用它表示「不填充」。"""
    _u, g = _u32()
    if g is None:
        return None
    try:
        return g.GetStockObject(NULL_BRUSH)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 取空画刷失败（可能填白）：{e}")
        return None


def _null_pen():
    """GDI 空画笔（NULL_PEN=8）：RoundRect 用它表示「不描边」。"""
    _u, g = _u32()
    if g is None:
        return None
    try:
        return g.GetStockObject(NULL_PEN)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 取空画笔失败（可能描黑边）：{e}")
        return None


def _paint(hwnd):
    """WM_PAINT：圆角面板 + 标题行 + 可滚动正文 + 动作行。

    v1.0.823 重构：绘制层从「四块各画各的」改成**一张卡片**——底色铺满、上下各
    一条分隔线把窗口切成标题/内容/动作三段，动作行再分出状态与按钮。
    """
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
        lay = layout(w, h, _win.get("dpi") or 96)
        rc = wintypes.RECT(0, 0, w, h)
        u.FillRect(hdc, ctypes.byref(rc), _win["brush_bg"])
        g.SetBkMode(hdc, TRANSPARENT_BKMODE)
        _draw_round_rect(hdc, g, (0, 0, w, h), _RADIUS, None, _win.get("pen_outline") or _win["pen_line"])
        _draw_title_row(hdc, u, g, lay, wintypes, ctypes)
        _draw_sep(hdc, u, g, lay.get("sep_top"), wintypes)
        _draw_body(hdc, u, g, lay, wintypes, ctypes)
        _draw_sep(hdc, u, g, lay.get("sep_bottom"), wintypes)
        _draw_status(hdc, u, g, lay, wintypes, ctypes)
        _draw_btn(hdc, u, g, lay, wintypes, ctypes)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 绘制失败（留空底）：{e}")
    finally:
        try:
            u.EndPaint(hwnd, ps)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] EndPaint 失败（忽略）：{e}")


def _draw_sep(hdc, u, g, rect, wintypes):
    """1px 水平分隔线（标题行下方 / 动作行上方）。

    用 FillRect 而不是画线：分隔线在 --border 这类浅色上，Pen 画出来会被
    RoundRect 的抗锯齿边缘吃掉半像素，看着像没有；而 FillRect 是实打实一整行，
    与主界面 card 的 border-bottom 观感一致。
    """
    if not rect:
        return
    try:
        rc = wintypes.RECT(int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        u.FillRect(hdc, ctypes.byref(rc), _win.get("brush_sep") or _win["brush_line"])
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 画分隔线失败（跳过）：{e}")


def _text_width(hdc, u, text, top, bottom, font=None):
    """量一段文本的像素宽度（用 DrawTextW + DT_CALCRECT）。

    v1.0.823：副标题要**紧跟**品牌名后面，得先知道字标有多宽。DT_CALCRECT 会把
    传入的 RECT 改成文字实际占的范围 —— 所以必须用一个副本，不能动调用方的矩形。
    量不到（异常/返回 0）时退回一个粗略估算，宁可偏宽也不要跟字标重叠。

    注意：hdc 不能省。DrawTextW 的第一个参数是目标 DC，传 None 的话
    DT_CALCRECT 量不到任何东西（实测返回 0），副标题就会跟字标叠在一起。
    """
    try:
        from ctypes import wintypes
        rc = wintypes.RECT(0, int(top), 10000, int(bottom))
        # 用当前 DC 上已选中的字体量（_draw_title_row 事先 SelectObject 过）
        u.DrawTextW(hdc, str(text or ""), -1, ctypes.byref(rc),
                    DT_CALCRECT | DT_SINGLELINE | DT_NOPREFIX)
        if rc.right > rc.left:
            return rc.right - rc.left
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 量文字宽度失败（用估算值）：{e}")
    return len(str(text or "")) * 8


def _draw_title_row(hdc, u, g, lay, wintypes, ctypes):
    """标题行：品牌圆标 + 「Fisheep · 回复」+ 右上角关闭钮。

    v1.0.823：原来只有 "Fisheep" 一个孤零零的字标，浮窗看着像没有标题；
    现在补上副标题「回复」，并把 logo 换成**品牌绿圆标**（主界面侧栏的助手头像
    就是一枚品牌绿圆），logo 文件取不到时也有圆标兜底，不再是"一个绿方块"。
    """
    lx = lay["logo"]
    size = lx[3] - lx[1]
    hicon = _logo_icon(size)
    if hicon:
        try:
            u.DrawIconEx(hdc, lx[0], lx[1], hicon, size, size, 0, None, 0x3)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 画 logo 失败（用圆标兜底）：{e}")
            hicon = None
    if not hicon:
        # 品牌绿圆标：主界面侧栏助手头像的同款几何（圆底 + 白字 F）。
        _draw_round_rect(hdc, g, lx, size // 2, _win["brush_avatar"], None)
        if _win["font_brand"]:
            g.SelectObject(hdc, _win["font_brand"])
        g.SetTextColor(hdc, _col("avatar_fg"))
        arc = wintypes.RECT(lx[0], lx[1], lx[2], lx[3])
        u.DrawTextW(hdc, "F", -1, ctypes.byref(arc),
                    DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    if _win["font_brand"]:
        g.SelectObject(hdc, _win["font_brand"])
    g.SetTextColor(hdc, _col("title"))
    bx = lay["brand"]
    brc = wintypes.RECT(bx[0], bx[1], bx[2], bx[3])
    u.DrawTextW(hdc, brand_text(), -1, ctypes.byref(brc),
                DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    # v1.0.823：副标题「· 回复」用 --muted 退后一档——主字标是品牌名，副标题是
    # 说明，两者的视觉权重必须分开，否则整行都是重字、看不出主次。
    #
    # 位置：**紧跟品牌名后面**（用 DT_CALCRECT 量出字标实际宽度），而不是顶到行尾
    # ——顶到行尾会变成"Fisheep · 回复"中间隔着一大片空白，标题行看着是散的。
    g.SetTextColor(hdc, _col("fg_dim"))
    sx = lay.get("subtitle")
    if sx:
        # 副标题紧跟字标：先量出「Fisheep」实际占多宽，再往右挪 6px。
        # 之前直接用 bx[0]（= 字标**起点**）当副标题起点，两者叠在一起，
        # 渲染出来就是「Fisheep」和「· 回复」糊成一团（实测截图）。
        tw = _text_width(hdc, u, brand_text(), bx[1], bx[3])
        s_l = min(int(bx[0] + tw + 6), int(sx[2]) - 1)
        src = wintypes.RECT(s_l, sx[1], sx[2], sx[3])
        u.DrawTextW(hdc, TITLE_SUBTEXT, -1, ctypes.byref(src),
                    DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    cx = lay["close"]
    # v1.0.813：关闭钮不画成"白底描边小方块"（窗口底已是 --bg，再套白块像补丁）。
    # v1.0.823：× 的颜色从 --muted 提到 --ink 一档 —— 它是这窗唯一的显式出口，
    # 埋在灰里等于没有；但仍不加底板，保持主界面图标按钮的无底观感。
    if _win["font_brand"]:
        g.SelectObject(hdc, _win["font_brand"])
    g.SetTextColor(hdc, _col("fg"))
    crc = wintypes.RECT(cx[0], cx[1], cx[2], cx[3])
    u.DrawTextW(hdc, CLOSE_TEXT, -1, ctypes.byref(crc),
                DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)


def normalize_status(status):
    """外部传来的 status 归一化（纯函数）：白名单外返回 None（按内容自判）。

    为什么白名单而不是透传：status 来自 HTTP JSON，前端拼错/旧版本传新词时，
    绘制层拿到一个不认识的词只会画出空状态行。收口在这里，_status_text 只会
    见到已知词。
    """
    s = str(status or "").strip().lower()
    return s if s in _STATUS_EXPLICIT else None


def _clip_conv(conv):
    """paneKey 裁剪（纯函数）：只认 conv_<id>/scratch/setChatPane，最长 64。

    conv 会进日志和 poll 响应，不裁剪等于给外部输入开了条直通日志注入的路
    （与 normalize_source 白名单同一思路）。
    """
    s = str(conv or "").strip()
    if not s or len(s) > 64:
        return None
    if s == "scratch" or s == "setChatPane" or s.startswith("conv_"):
        return s
    return None


def _status_text(content):
    """动作行左侧的状态文案（纯函数）。

    对应主界面 agent 气泡的 typing 指示器：还在跑就说"正在处理"，答完了就说
    "已完成"。没有内容时给一句引导，别让动作行空着。

    v1.0.825：content["status"] 有显式状态（queued/interjected/paused）时优先——
    排队/插队发生在 agent 开跑之前，那段时间 is_pending 恒真（占位句在），
    用户看到的永远是"正在处理"，他刚排队的那句话没有任何回音。
    """
    turns = normalize_turns((content or {}).get("turns"))
    if not turns:
        return STATUS_IDLE
    explicit = normalize_status((content or {}).get("status"))
    if explicit == "queued":
        return STATUS_QUEUED
    if explicit == "interjected":
        return STATUS_INTERJECTED
    if explicit == "paused":
        return STATUS_PAUSED
    if is_pending(turns):
        return STATUS_PENDING
    return STATUS_DONE


def _draw_status(hdc, u, g, lay, wintypes, ctypes):
    """动作行左侧：状态点 + 状态文案。

    状态点用品牌绿（跑完）/ 品牌绿呼吸（还在跑）——原生 GDI 没有 CSS 动画，
    这里靠「点是否画出来」表达：还在跑时点会随省略号档位闪（档位在 _tick 里推进）。
    """
    with _lock:
        content = _state.get("content")
    text = _status_text(content)
    dx = lay.get("dot")
    if dx:
        try:
            # 圆点用 Ellipse（不是 FillRect 的方块）——方块在 6px 尺寸下看着像
            # 一个杂散像素，圆点才像"状态指示灯"。
            # Ellipse 用 DC 当前画刷填充 + 当前画笔描边，所以要显式选好画刷、
            # 并把画笔置空（NULL_PEN），否则会描出一圈同色边（圆点看着发毛）。
            ob = g.SelectObject(hdc, _win.get("brush_dot") or _win["brush_btn"])
            op = g.SelectObject(hdc, _null_pen())
            g.Ellipse(hdc, dx[0], dx[1], dx[2], dx[3])
            if op:
                g.SelectObject(hdc, op)
            if ob:
                g.SelectObject(hdc, ob)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 画状态点失败（跳过）：{e}")
    if _win["font_status"]:
        g.SelectObject(hdc, _win["font_status"])
    g.SetTextColor(hdc, _col("status"))
    sx = lay["status"]
    # 状态点占了左边一点，文案从点的右边起
    src = wintypes.RECT(sx[0] + (dx[2] - dx[0] + 8 if dx else 0), sx[1], sx[2], sx[3])
    u.DrawTextW(hdc, text, -1, ctypes.byref(src),
                DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)


def _draw_body(hdc, u, g, lay, wintypes, ctypes):
    """对话区：每段按角色绘制（用户气泡 / agent 纯文本），按滚动偏移裁切。

    v1.0.823：**去掉了外面那层白卡**。原来正文区自己画了一块 --panel 白底圆角卡，
    于是"用户气泡 → 白卡 → 灰底"三层嵌套，看着像一块补丁贴在窗上；主界面里
    agent 回复是**纯文本无气泡**（style.css .msg.agent），用户气泡自己是
    --panel2 浅底 + 细描边就够了。所以现在正文直接落在窗底（--bg）上，
    只有用户那段画气泡——层次由「气泡 / 无气泡」表达，而不是靠套框。
    """
    bx = lay["body"]
    with _lock:
        content = _state.get("content")
        scroll = _state.get("scroll", 0)
    turns = normalize_turns((content or {}).get("turns"))
    if not turns:
        return
    blocks = turn_blocks(turns, bx[2] - bx[0], _win.get("dpi") or 96)
    content_h = (blocks[-1][3] if blocks else 0)
    _win["content_h"] = content_h
    view_h = bx[3] - bx[1]
    scroll = clamp_scroll(scroll, content_h, view_h)
    # v1.0.813：还在跑时给占位句补动态省略号（纯绘制层装饰，不改 content 里的原文，
    # 否则每 400ms 改一次 content 会跟 800ms 的前端覆盖打架）。
    pending = is_pending(turns)
    dots = pending_dots((content or {}).get("dots")) if pending else ""
    # v1.0.818：逐字揭示——只画"已揭示"的前缀，剩余部分等 _tick 往前推。
    # 分块高度仍按**全文**算（blocks 已算好）：这样窗口高度在整个揭示过程中不变，
    # 不会出现"字越冒窗口越抖"的二次闪烁；代价是未揭示区域留白（正文区是
    # 自上而下排的，已画出的字就在块顶部，观感与主界面一致）。
    rev = _reveal_state(content)
    vis = _reveal_visible_len(turns, rev["shown"])
    # SaveDC/RestoreDC：裁剪区属于 DC 状态，不还原会把后面画的「打开主界面」
    # 按钮一起裁掉（v1.0.810 实测：按钮整块消失，只剩白底）。
    saved = None
    try:
        saved = g.SaveDC(hdc)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] SaveDC 失败（正文可能溢出面板）：{e}")
    try:
        g.IntersectClipRect(hdc, bx[0] + 2, bx[1] + 2, bx[2] - 2, bx[3] - 2)
        inset = _BODY_INSET
        # 必须 int：RoundRect/DrawTextW 的坐标走 ctypes.c_int，传 float 会直接
        # TypeError → 整窗绘制失败（v1.0.813 实测：整窗变白板，只剩品牌行）。
        pad_top = int(round(_BODY_PAD * (_win.get("dpi") or 96) / 96.0))
        for i, (role, text, top, bottom) in enumerate(blocks):
            # 最后一段是占位句时统一改写成「正在处理」+ 动态省略号。
            # v1.0.814：不保留原文（「正在思考」这类占位来自主界面气泡，对用户是噪音，
            # 而且它不动就会看着像卡死）；也不改 content 里的原文，避免跟 800ms 的
            # 前端覆盖打架。
            # 注意判据用 is_pending 而不是 `if dots`——dots 的第 0 档是空串，
            # 拿它当开关会让 1/4 的帧退回显示原占位文案（实测踩过）。
            if pending and i == len(blocks) - 1:
                text = PENDING_TEXT.rstrip("\u2026") + dots
            else:
                # v1.0.818：逐字揭示——本段只画已揭示的那部分。
                text = reveal_slice(text, vis.get(i, len(text)))
            _draw_turn(hdc, u, g, bx, inset, role, text,
                       bx[1] + pad_top + top - scroll, bottom - top,
                       wintypes, ctypes)
        # v1.0.825：正文超出视口时画细滚动条（RestoreDC 之前画——它不属于
        # 裁剪区，且滑块要压在正文区右缘上）。颜色用 --muted（fg_dim），
        # 深浅主题下都是"看得见但不抢戏"的一档。
        sb = scrollbar_rect(bx, content_h, scroll, _win.get("dpi") or 96)
        if sb:
            try:
                ob = g.SelectObject(hdc, _win.get("brush_dot") or _win["brush_line"])
                op = g.SelectObject(hdc, _null_pen())
                g.RoundRect(hdc, sb[0], sb[1], sb[2], sb[3],
                            max(2, sb[2] - sb[0]), max(2, sb[2] - sb[0]))
                if op:
                    g.SelectObject(hdc, op)
                if ob:
                    g.SelectObject(hdc, ob)
            except Exception as e:  # noqa: BLE001
                log_event(f"[reply-popup] 画滚动条失败（跳过）：{e}")
    finally:
        if saved:
            try:
                g.RestoreDC(hdc, saved)
            except Exception as e:  # noqa: BLE001
                log_event(f"[reply-popup] RestoreDC 失败（后续绘制可能被裁）：{e}")


def _draw_turn(hdc, u, g, bx, inset, role, text, y, h, wintypes, ctypes):
    """画一段对话。

    · 用户：靠右、宽度随内容的**中性气泡 + 1px 细描边**——与主界面 .msg.user 同款
      （v1.0.511 起气泡就中性化了，不是品牌绿；v1.0.813 之前这里画成浅绿，用户
      一眼就看出"不符合软件整体风格"）。
    · agent：左侧齐边的普通正文，不加气泡（回复常常很长，套框只会显得闷）。
      这与主界面 .msg.agent 一致——v1.0.823 起正文区不再额外套白卡。

    v1.0.823：气泡圆角 12 → 10（_UI 令牌），描边从 --border-strong 收到 --border
    （细一档）。原来那条重描边在小尺寸里占了近一行的视觉重量，气泡看着像个
    输入框而不是"我说的话"。
    """
    is_user = (role == ROLE_USER)
    inner_l = bx[0] + inset
    inner_r = bx[2] - inset
    if _win["font_body"]:
        g.SelectObject(hdc, _win["font_body"])
    left = inner_l
    right = inner_r
    if is_user:
        left = bubble_left(text, inner_l, inner_r)
        # 气泡四周留 6px 呼吸：贴着字画会让描边压到笔画上。
        _draw_round_rect(hdc, g, (left - 10, y - 6, right + 6, y + h + 6),
                         _UI["radius_bubble"],
                         _win["brush_bubble"], _win.get("pen_bubble"))
    g.SetTextColor(hdc, _col("bubble_fg") if is_user else _col("fg"))
    rc = wintypes.RECT(left, y, right, y + h + 200)
    u.DrawTextW(hdc, text, -1, ctypes.byref(rc),
                DT_LEFT | DT_WORDBREAK | DT_NOPREFIX)


def _draw_btn(hdc, u, g, lay, wintypes, ctypes):
    """动作行右侧主按钮：品牌绿圆角 + 白字。

    v1.0.823：从「右下角孤立一颗绿按钮」改成动作行里的**胶囊按钮**（圆角 = 半高，
    与主界面 composer 的发送键同款观感），描边也去掉（品牌绿底不需要边框，
    主界面 button.primary 同样是 border-color:transparent）。

    v1.0.825：主按钮左侧加一颗**次按钮**（复制）——中性底 + 1px 描边，与主界面
    button 普通态同款；主按钮仍是唯一的品牌绿，视觉主次不乱。
    """
    bx = lay["btn"]
    _draw_round_rect(hdc, g, bx, max(8, (bx[3] - bx[1]) // 2),
                     _win["brush_btn"], None)
    if _win["font_btn"]:
        g.SelectObject(hdc, _win["font_btn"])
    g.SetTextColor(hdc, _col("btn_fg"))
    rc = wintypes.RECT(bx[0], bx[1], bx[2], bx[3])
    u.DrawTextW(hdc, BTN_TEXT, -1, ctypes.byref(rc),
                DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    # v1.0.825：复制按钮（次按钮）。中性底 = bubble 色（--panel2），描边 = line。
    cx = lay.get("copy")
    if cx:
        _draw_round_rect(hdc, g, cx, max(6, (cx[3] - cx[1]) // 2),
                         _win["brush_bubble"], _win.get("pen_bubble"))
        if _win["font_btn"]:
            g.SelectObject(hdc, _win["font_btn"])
        g.SetTextColor(hdc, _col("fg"))
        crc = wintypes.RECT(cx[0], cx[1], cx[2], cx[3])
        u.DrawTextW(hdc, COPY_TEXT, -1, ctypes.byref(crc),
                    DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)


# ══════ 换主题 ══════
def _delete_gdi(key):
    """释放 _win 里一个 GDI 对象（brush/pen）。句柄无效/已释放时 DeleteObject
    返回 0，不抛异常——这里吞掉即可（泄漏防护代码自己不能成为新故障源）。

    v1.0.830 修 GDI 泄漏：_rebuild_brushes 每次换主题都 CreateSolidBrush/CreatePen
    新对象，旧的从不删——深浅主题每切一次漏 10 个 GDI 对象。GDI 句柄进程上限
    10000，长期挂机+频繁切主题会把配额耗干，之后所有自绘窗口画不出东西
    （CreateSolidBrush 返回 NULL，界面白块），且这种故障在日志里只有零星
    「重建画刷失败」很难定位。释放必须在**重建之前**做：先建新的再删旧的会
    让正在画的帧拿到已删句柄。
    """
    try:
        h = _win.get(key)
        if h:
            _u, g = _u32()
            if g is not None:
                g.DeleteObject(h)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 释放旧 {key} 失败（忽略，防泄漏兜底）：{e}")
    finally:
        _win[key] = None


def _rebuild_brushes():
    """按当前配色重建画刷/画笔（换主题时调用）。"""
    _u, g = _u32()
    if g is None:
        return False
    try:
        # v1.0.830：先释放旧对象再建新的（见 _delete_gdi 注释——GDI 配额泄漏）
        for k in ("brush_bg", "brush_panel", "brush_line", "brush_btn",
                  "brush_bubble", "pen_bubble", "pen_line", "pen_outline",
                  "brush_sep", "brush_avatar", "brush_dot"):
            _delete_gdi(k)
        c = _win["colors"]
        _win["brush_bg"] = g.CreateSolidBrush(c["bg"])
        _win["brush_panel"] = g.CreateSolidBrush(c["panel"])
        _win["brush_line"] = g.CreateSolidBrush(c["line"])
        _win["brush_btn"] = g.CreateSolidBrush(c["btn"])
        # v1.0.811：用户气泡底（对话面板要区分「我说的」和「它答的」）
        # v1.0.813：改中性底 + 描边（对齐主界面 .msg.user，见 _THEMES 注释）
        _win["brush_bubble"] = g.CreateSolidBrush(c["bubble"])
        _win["pen_bubble"] = g.CreatePen(PS_SOLID, 1, c["bubble_line"])
        _win["pen_line"] = g.CreatePen(PS_SOLID, 1, c["line"])
        # v1.0.813：窗口外框用 --border-strong（比卡片描边深一档）——卡片描边和窗口
        # 外框同色时，圆角外框会糊在卡片边上，整窗看不出边界。
        _win["pen_outline"] = g.CreatePen(PS_SOLID, 1, c["outline"])
        # ── v1.0.823：重构新增的画刷 ──
        _win["brush_sep"] = g.CreateSolidBrush(c["sep"])        # 分隔线
        _win["brush_avatar"] = g.CreateSolidBrush(c["avatar_bg"])  # 品牌圆标底
        _win["brush_dot"] = g.CreateSolidBrush(c["btn"])         # 状态点（品牌绿）
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 重建画刷失败（保留旧配色）：{e}")
        return False


def _apply_theme(dark):
    """切换深浅主题；返回 True=确实换了（要重画）。"""
    dark = bool(dark)
    if _win.get("dark") == dark and isinstance(_win.get("colors"), dict) and _win.get("brush_bg"):
        return False
    _win["dark"] = dark
    _win["colors"] = theme_colors(dark)
    if not _rebuild_brushes():
        return False
    hwnd = _state.get("hwnd")
    u, _g = _u32()
    if hwnd and u is not None:
        try:
            u.InvalidateRect(hwnd, None, True)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 换主题后重画失败（忽略）：{e}")
    return True


def _round_corners(hwnd):
    """把窗口裁成圆角（SetWindowRgn 接管 region 所有权）。"""
    u, g = _u32()
    if u is None or g is None or not hwnd:
        return False
    try:
        w, h = _win["size"]
        r = max(6, int(_RADIUS * (_win.get("dpi") or 96) / 96.0))
        rgn = g.CreateRoundRectRgn(0, 0, w + 1, h + 1, r * 2, r * 2)
        if not rgn:
            return False
        return bool(u.SetWindowRgn(hwnd, rgn, True))
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 圆角裁剪失败（保持直角）：{e}")
        return False


# ══════ 交互 ══════
def _wake_main():
    """把主窗口显示并置前（与托盘/热键同一条路）。

    v1.0.818（用户："开 主界面 按钮没用，按一下就闪退"）：**不再信 shell._TRAY_SHOW**。
    那个字段是"关闭拦截钩子当前挂在哪个窗"的记录，会被重挂守护改写；而守护的
    「隐藏挂点」触发器每秒挑一次"当前可见的窗"——用户正看着本浮窗时它就是可见的，
    于是钩子被挂到浮窗上、_TRAY_SHOW 也被覆盖成浮窗句柄。按旧代码 ShowWindow(浮窗)
    + SetForegroundWindow(浮窗) → 主窗压根不出现，观感就是"按一下闪退/没用"。

    现在改走 close_guard.show_main_window()：它现算本进程的主窗句柄，并按窗口类名
    排除掉本软件自建的浮窗（回复浮窗/迷你输入条/自绘对话框）。降级链：
    真主窗 → _TRAY_SHOW（校验过不是浮窗）→ 都没有就返回 False（由调用方决定降级）。
    """
    try:
        from desktop import close_guard
        if close_guard.show_main_window():
            return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 唤起主窗失败（走降级）：{e}")
    # 降级：托盘记录的句柄（close_guard 内部已校验过不是浮窗才会用）
    try:
        from desktop import shell
        hwnd = shell._TRAY_SHOW.get("hwnd")   # noqa: SLF001（同包内唯一持有者）
        if hwnd:
            from desktop import close_guard
            if close_guard.show_window(hwnd):
                return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 降级唤起主窗也失败：{e}")
    return False


def _on_open_main():
    """点「打开主界面」：先收起浮窗，再唤主窗（顺序反了会在主窗上留残影）。

    v1.0.824：_wake_main() 失败不再静默。原来先 hide() 再唤主窗，主窗唤不起来
    时浮窗已经没了——用户两头落空，回复内容也看不到了（浮窗 hide 会清 content）。
    现在失败时把浮窗留在原地（内容还在），并发一条系统通知告知入口在哪。

    v1.0.825：点按钮时把当前 conv 记进 _nav（poll 路由取走后前端 switchConv
    定位到本次会话）——原来按钮只唤主窗，落在哪个会话全凭运气。埋点②：点击
    即记日志，"按钮有没有人用"从此有数。
    """
    with _lock:
        conv = (( _state.get("content") or {}).get("conv")) or None
        if conv:
            _state["nav"] = conv
    log_event(f"[reply-popup] 点开主界面：conv={conv or '-'}")
    if _wake_main():
        hide()
        return
    log_event("[reply-popup] 唤起主窗失败：保留浮窗并发系统通知")
    try:
        from desktop import toast_tip
        toast_tip.show("Fisheep",
                       "主窗口暂时唤不起来，回复已保留在浮窗里，可稍后再试。",
                       ttl=6.0)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 失败通知发送失败（忽略）：{e}")


def _on_copy():
    """点「复制」：把当前对话全文写进剪贴板（v1.0.825）。

    GDI 自绘文本没有选择功能，复制按钮是唯一出口。写完用系统通知回一声——
    浮窗自己没有 toast 层，静默复制会让用户怀疑"到底复制上没有"。
    埋点③：复制成功/失败都记日志。
    """
    with _lock:
        turns = normalize_turns((_state.get("content") or {}).get("turns"))
    text = "\n".join(t["text"] for t in turns)
    if not text:
        log_event("[reply-popup] 复制：当前无正文（忽略）")
        return
    ok = _copy_to_clipboard(text)
    log_event(f"[reply-popup] 复制全文：{len(text)} 字，ok={ok}")
    try:
        from desktop import toast_tip
        toast_tip.show("Fisheep",
                       "已复制全文。" if ok else "复制失败，可回主界面再复制。",
                       ttl=4.0)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 复制反馈通知失败（忽略）：{e}")


def _copy_to_clipboard(text):
    """把文本写进系统剪贴板（CF_UNICODETEXT）。返回 True=成功。

    标准三步：OpenClipboard → EmptyClipboard → GlobalAlloc(GMEM_MOVEABLE)
    + SetClipboardData。句柄移交系统后**不能** GlobalFree（移交失败才要自己收）。
    打不开剪贴板（别的程序占着，重试 4 次 × 10ms）按失败处理，调用方给反馈。

    v1.0.825a（用户实测"点复制没用"，日志 ok=False 两次）：kernel32 的
    GlobalAlloc/GlobalLock **必须声明 restype=c_void_p**——HGLOBAL 是 64 位
    句柄，ctypes 不声明时默认按 c_int 转换，高地址句柄被截断成非法值 →
    GlobalLock 拿到坏指针返回 0 → 复制失败。与 v1.0.824 修的 GetWindowRect
    截断是同一类坑（HWND/HGLOBAL 都是 64 位指针，凡用必声明）。
    原型声明在 _declare_clipboard_protos（_u32 懒加载时一次），这里只取缓存。
    """
    u, _g = _u32()
    k32 = _kernel32()
    if u is None or k32 is None or not text:
        return False
    import ctypes
    for _ in range(4):
        try:
            if not u.OpenClipboard(None):
                time.sleep(0.01)
                continue
            try:
                if not u.EmptyClipboard():
                    return False
                buf = ctypes.create_unicode_buffer(text)
                nbytes = ctypes.sizeof(buf)
                h = k32.GlobalAlloc(0x0002, nbytes)       # GMEM_MOVEABLE
                if not h:
                    return False
                p = k32.GlobalLock(h)
                if not p:
                    k32.GlobalFree(h)
                    return False
                try:
                    ctypes.memmove(p, buf, nbytes)
                finally:
                    k32.GlobalUnlock(h)
                # 移交成功后句柄归系统所有，不能 GlobalFree
                return bool(u.SetClipboardData(13, h))   # 13 = CF_UNICODETEXT
            finally:
                u.CloseClipboard()
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 写剪贴板失败：{e}")
            return False
    return False


def body_view_h(size, dpi=96):
    """正文区（视口）高度（纯函数）。

    v1.0.824：_on_wheel 的滚动口径修复。原来滚轮拿**整窗高度**当视口
    （`_win["size"][1]`），而 _draw_body 的视口是 `bx[3]-bx[1]`（正文区高度，
    比整窗矮 _HDR_H+_FTR_H+pad≈130 逻辑像素）。content_h 又是按正文区算的
    —— 两个口径不一致，clamp_scroll 的可滚范围被多算了一截：正文只比正文区
    高一两行时，滚到底的偏移量其实已经把正文推过了头，**永远滚不到最后
    一两行**。统一从 layout() 取正文区高度，与绘制层同源。
    """
    w, h = size
    bx = layout(w, h, dpi)["body"]
    return max(1, bx[3] - bx[1])


def _on_wheel(delta):
    """滚轮滚动正文（不依赖窗口激活）。"""
    with _lock:
        cur = _state.get("content")
        if not cur:
            return
        step = int(_LINE_STEP * (-delta) / 120.0)
        # v1.0.824：视口高度与 _draw_body 同源（正文区，不是整窗）——
        # 口径不一致会让长一两行的正文永远滚不到底。
        view_h = body_view_h(_win["size"], _win.get("dpi") or 96)
        _state["scroll"] = clamp_scroll(_state.get("scroll", 0) + step,
                                        _win.get("content_h") or 0, view_h)
    hwnd = _state.get("hwnd")
    u, _g = _u32()
    if hwnd and u is not None:
        try:
            u.InvalidateRect(hwnd, None, True)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 滚动后重画失败（忽略）：{e}")


def _wndproc(hwnd, msg, wparam, lparam):
    u, _g = _u32()
    if msg == WM_PAINT:
        _paint(hwnd)
        return 0
    if msg == WM_ERASEBKGND:
        return 1
    if msg == WM_LBUTTONUP:
        try:
            # v1.0.825a：任何点击都续期（复制失败重试、点按钮前后都算交互中）。
            with _lock:
                _state["last_click"] = time.monotonic()
            w, h = _win["size"]
            lay = layout(w, h, _win.get("dpi") or 96)
            x = int(lparam or 0) & 0xFFFF
            y = (int(lparam or 0) >> 16) & 0xFFFF
            if hit(lay["close"], x, y):
                hide()
                return 0
            if hit(lay["btn"], x, y):
                _on_open_main()
                return 0
            # v1.0.825：复制按钮（次按钮，在主按钮左侧）。
            if lay.get("copy") and hit(lay["copy"], x, y):
                _on_copy()
                return 0
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 点击命中测试失败（忽略）：{e}")
    if msg == WM_MOUSEWHEEL:
        try:
            delta = (int(wparam or 0) >> 16) & 0xFFFF
            if delta >= 0x8000:
                delta -= 0x10000
            _on_wheel(delta)
            return 0
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 滚轮处理失败（忽略）：{e}")
    if msg == WM_CLOSE:
        hide()
        return 0
    if msg == WM_DESTROY:
        return 0        # 不用 PostQuitMessage（会打断宿主泵）
    if u is None:
        return 0
    return u.DefWindowProcW(hwnd, msg, wparam, lparam)


_WNDPROC = None
if os.name == "nt":
    try:
        _WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_size_t, ctypes.c_ssize_t)(_wndproc)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 创建窗口过程失败（功能不可用）：{e}")
        _WNDPROC = None


# ══════ 窗口类 / 建窗 / 泵 ══════
_CLASS_NAME = "FisheepReplyPopup"


def _register_class():
    """注册窗口类（进程内一次）。"""
    if _win["class_done"]:
        return True
    if _WNDPROC is None:
        return False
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
        # v1.0.811：尺寸由 _fit_size 统一算（show 可能已经按锚点/内容算过一次）。
        # 这里若再写死 scaled_size(dpi)，就会把那次结果冲掉——浮窗变成默认大小、
        # 不贴输入条，正是「按图摆位」失效的典型原因。
        _fit_size(_state_content_turns())
        if not isinstance(_win.get("colors"), dict):
            _win["dark"] = dark_theme()
            _win["colors"] = theme_colors(_win["dark"])
        _rebuild_brushes()
        _win["font_brand"] = _make_font(dpi, 11, bold=True)
        _win["font_body"] = _make_font(dpi, 10)
        _win["font_btn"] = _make_font(dpi, 9, bold=True)
        # v1.0.823：动作行状态文案用常规字重小字（比正文再小半档，
        # 与主界面 .msg .tm 的时间戳同档：次要信息就该退后）。
        _win["font_status"] = _make_font(dpi, 8)
        _win["logo"] = None
        _win["logo_size"] = 0
        wc = WNDCLASSEX()
        wc.cbSize = ctypes.sizeof(wc)
        wc.lpfnWndProc = ctypes.cast(_WNDPROC, ctypes.c_void_p)
        wc.hbrBackground = _win["brush_bg"]
        wc.lpszClassName = _CLASS_NAME
        wc.hIcon = _logo_icon(32) or None
        wc.hIconSm = _logo_icon(16) or None
        # v1.0.821（用户："回复的界面鼠标放上去会是加载的状态"）：**类必须设 hCursor**。
        #
        # 窗口类的 hCursor 为 NULL 时，Windows 把鼠标悬在这个窗上会给出 **IDC_WAIT
        # （忙碌/加载）光标**——用户看到的就是"鼠标一放上去就变成转圈加载"。
        # 实锤（探针）：注册两个窗类，一个不设 hCursor、一个设 IDC_ARROW，
        # 前者 GetClassLongPtr(GCLP_HCURSOR)=0，鼠标移上去 GetCursor() 返回
        # IDC_WAIT(32514)；后者才是箭头。
        # IDC_ARROW 是**系统共享**光标，不归我们所有，不能 DeleteObject。
        wc.hCursor = u.LoadCursorW(None, ctypes.cast(ctypes.c_wchar_p(IDC_ARROW),
                                                       ctypes.c_void_p))
        if not u.RegisterClassExW(ctypes.byref(wc)):
            log_event("[reply-popup] 窗口类已存在或注册失败，继续尝试建窗")
        _win["class_done"] = True
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 注册窗口类失败（功能不可用）：{e}")
        return False


def _create_window():
    """建隐藏的浮窗。失败返回 None。"""
    u, _g = _u32()
    if u is None:
        return None
    try:
        w, h = _win["size"]
        hwnd = u.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
            _CLASS_NAME, "Fisheep \u56de\u590d", WS_POPUP,
            0, 0, w, h, None, None, None, None)
        if not hwnd:
            return None
        u.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
        _round_corners(hwnd)
        return hwnd
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 建窗失败（降级为托盘气泡）：{e}")
        return None


def _work_area():
    """工作区矩形（排除任务栏）。取失败按主屏整块。"""
    from ctypes import wintypes
    u, _g = _u32()
    if u is None:
        return (0, 0, 1920, 1080)
    try:
        r = wintypes.RECT()
        if u.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
            return (r.left, r.top, r.right, r.bottom)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 取工作区失败（按主屏整块）：{e}")
    return (0, 0, 1920, 1080)


def _place(hwnd):
    """摆位：有锚点（迷你输入条）就贴它下方，否则退回工作区右下角。"""
    u, _g = _u32()
    if u is None or not hwnd:
        return False
    try:
        rect = anchor_rect(_work_area(), _win.get("anchor"), _win["size"])
        left, top, right, bottom = rect
        w = right - left
        h = bottom - top
        return bool(u.SetWindowPos(hwnd, None, left, top, w, h, 0x0004 | 0x0010))
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 摆位失败（留在默认位置）：{e}")
        return False


def _resize(hwnd, size):
    """按新的 (w,h) 重设窗口尺寸并重裁圆角（对话变长/变短时用）。

    v1.0.815（用户："浮窗会不停闪烁然后没有反应"）：**尺寸没变就直接返回**。

    这是闪烁的真根因。前端每 800ms 推一次正文，`show()` 每次都无条件调 `_resize()`；
    而 `_resize` 内部无条件 `SetWindowRgn` + `SetWindowPos` + `InvalidateRect(True)`
    （True=连背景一起擦）。同时 `_tick` 每 60ms 还在为「正在处理」的省略号动画
    发 `InvalidateRect(False)`。两路重绘互相打断：擦底的那一路把已经画好的内容抹掉、
    动画那一路还没画完又被抹——用户看到的就是整窗不停闪，且因为每帧都被重置，
    滚动/内容都读不了，观感就是「没有反应」。

    尺寸相同 = 位置和圆角都没变 = 什么都不用做。只在尺寸真的变了才重建区域并重画，
    这样 800ms 的正文刷新就退化成「换一份 content」，由 WM_PAINT 自然合并重绘。

    v1.0.816（用户："浮窗没有显示 实际上对话已经完成"）：**v815 的短路比错了对象**。
    `show()` 里 `_fit_size(items)` 先把 `_win["size"]` 写成新值，再调
    `_resize(hwnd, _win["size"])`——这里拿 `_win["size"]` 比较等于**自己比自己**，
    恒相等 → 恒短路 → `SetWindowPos` 从未执行、`InvalidateRect` 从未发出。这就是
    终稿永远不上屏的真因（占位能显示是因为 `_tick` 首拍 `_place` 用的是同一份
    被污染的 size——窗口尺寸其实一直是占位时的旧值，正文再长也画不进去）。
    现在改比**窗口实际矩形**（GetWindowRect）：窗口真的已经是目标尺寸才短路，
    否则老老实实摆位+重画。
    """
    u, g = _u32()
    if u is None or not hwnd:
        return False
    from ctypes import wintypes
    new_size = (int(size[0]), int(size[1]))
    try:
        rect = wintypes.RECT()
        if u.GetWindowRect(hwnd, ctypes.byref(rect)):
            cur = (rect.right - rect.left, rect.bottom - rect.top)
            if cur == new_size:
                # v1.0.821：尺寸一样**不等于**位置对。
                #
                # 原来这里无条件 return True（v1.0.815 为了挡闪烁加的短路），
                # 于是**锚点变了也不重新摆位**。而按回车就地展开这条新链路正好
                # 撞上：浮窗早就开着（在别的位置），新锚点传进来 → 尺寸恰好相同
                # → 直接短路 → 窗口还停在老位置（实机实测：浮窗卡在 (0,0)，
                # 而输入条在 (620,286)）——「原地变形」根本没发生。
                #
                # 现在：尺寸相同但**位置**与目标不一致时，只摆位、不重画
                # （摆位不触发 InvalidateRect，闪烁源没回来）。
                want = anchor_rect(_work_area(), _win.get("anchor"), new_size)
                now = (rect.left, rect.top)
                if now != (want[0], want[1]):
                    _place(hwnd)
                return True      # 窗口实际已是目标尺寸：真的不用重画
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 读窗口矩形失败（按需重设）：{e}")
    try:
        _win["size"] = new_size
        _round_corners(hwnd)
        _place(hwnd)
        u.InvalidateRect(hwnd, None, True)
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 重设尺寸失败（沿用原尺寸）：{e}")
        return False


def _pump(hwnd):
    """消息泵：PeekMessageW + MsgWaitForMultipleObjects（零 WM_QUIT）。"""
    u, _g = _u32()
    if u is None:
        return
    msg = ctypes.create_string_buffer(128)
    while not _state["stop"]:
        try:
            while u.PeekMessageW(msg, None, 0, 0, 1):
                u.TranslateMessage(msg)
                u.DispatchMessageW(msg)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 消息泵异常（退出泵）：{e}")
            return
        _tick(hwnd)
        try:
            u.MsgWaitForMultipleObjects(0, None, False, _TICK_MS, QS_ALLINPUT)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 等待失败（退化为 sleep）：{e}")
            time.sleep(_TICK_MS / 1000.0)


def _cursor_inside(hwnd):
    """鼠标是否在窗口上（悬停暂停倒计时）。"""
    from ctypes import wintypes
    u, _g = _u32()
    if u is None or not hwnd:
        return False
    try:
        pt = wintypes.POINT()
        if not u.GetCursorPos(ctypes.byref(pt)):
            return False
        left, top, right, bottom = anchor_rect(_work_area(), _win.get("anchor"),
                                               _win["size"])
        return left <= pt.x <= right and top <= pt.y <= bottom
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 悬停检测失败（当作不在）：{e}")
        return False


def is_placeholder_text(text):
    """这段正文是不是「还没开始吐字」的占位文案（纯函数）。

    v1.0.814：判据是**归一化后整段等于已知占位句**，不是 indexOf。真回答里完全可能
    提到「正在思考」（用户问的就是这个机制），用包含关系会把真正文误判成占位。
    归一化去空白/省略号/句点——"正在思考…"、"正在思考"、" 正在思考 " 视为同一句。
    """
    t = str(text or "")
    for ch in ("\u2026", ".", "\u3002", " ", "\u3000", "\t", "\n", "\r", "\u00a0"):
        t = t.replace(ch, "")
    if not t:
        return True
    if t == PENDING_TEXT.rstrip("\u2026"):
        return True
    return t in _PENDING_ALIASES


def is_pending(turns):
    """这组对话是否还在「正在处理」状态（纯函数）。

    v1.0.813（用户："这个界面会卡死"）：判据是**最后一段是 agent 且正文是占位句**。
    只看"有没有 agent 段"不够——答完之后 agent 段也在；看开头也不行，用户可能连发
    两句。取最后一段最贴近"此刻它还在不在干活"。

    v1.0.814（用户："这里会卡住软件那边显示是正常的"）：占位句不只「正在处理…」
    一种——主界面开跑时 agent 气泡里塞的是「正在思考」，被轮询抓过来后浮窗就显示
    一句永不更新的假回答。所有占位文案都归进 pending，见 is_placeholder_text()。
    """
    items = normalize_turns(turns)
    if not items:
        return False
    last = items[-1]
    if last["role"] != ROLE_AGENT:
        return False
    return is_placeholder_text(last["text"])


def pending_dots(phase):
    """「正在处理」后面的动态省略号（纯函数）。phase 取 int，按 4 循环。"""
    return _PENDING_DOTS[int(phase or 0) % len(_PENDING_DOTS)]


# ══════ v1.0.818：浮窗打字机（逐字揭示） ══════
# 观感问题（用户）：浮窗正文"回答完成以后一下弹出"，不像主界面那样一个字一个字
# 往外冒。根因有两层：
#   ① 前端 dataset.raw 只在收尾时同步 → 浮窗轮询一直抓到占位句，直到终稿才拿到
#      全文（这一层已在 js/10-chat.js 的 token 分支修掉：每 token 同步一次 raw）；
#   ② 即便拿到了增量正文，浮窗是原生 GDI 绘制，没有主界面那套 33ms 打字机 tick，
#      一次 DrawTextW 就把整段画上去 → 观感仍是"一段一段蹦"。
# 这一层补 ②：正文文本按固定节奏**逐字揭示**——绘制时只画已揭示的前缀，
# 剩余部分靠 _tick 每 60ms 往前推一点。
def reveal_plan(total, prev_total=0):
    """算一段揭示的节奏参数（纯函数）。

    返回 (step_per_tick, tick_total)：
      · step_per_tick：每拍揭示多少字；
      · tick_total：从 0 揭示到 total 需要几拍。

    口径：总时长夹在 [_REVEAL_MIN_DUR, _REVEAL_MAX_DUR] 之间，按字数摊到每拍；
    每拍步长再夹在 [1, _REVEAL_MAX_STEP]。字数很少时（≤2 字）直接一次画完——
    为两个字符演 0.4 秒纯属折磨。
    """
    total = max(0, int(total or 0))
    if total <= 2:
        return total, 0
    dur = min(_REVEAL_MAX_DUR, max(_REVEAL_MIN_DUR, total / float(_REVEAL_CPS)))
    ticks = max(1, int(round(dur * 1000.0 / _TICK_MS)))
    step = max(1, min(_REVEAL_MAX_STEP, int(round(total / float(ticks)))))
    # 步长被夹到上限后，实际需要的拍数变多——重算，别让揭示拖成慢动作
    ticks = max(1, int(round(total / float(step))))
    return step, ticks


def reveal_slice(text, shown):
    """按已揭示字数截一段正文（纯函数）。shown<=0 → 空串。"""
    t = str(text or "")
    n = int(shown or 0)
    if n <= 0:
        return ""
    return t[:n]


def _reveal_target_len(turns):
    """这组对话里**需要逐字揭示**的正文总字数（纯函数）。

    只算 agent 段：用户那句是自己打的，浮窗一展开就该完整显示。
    占位句不算（它走动态省略号那一路）。
    """
    n = 0
    for t in normalize_turns(turns):
        if t["role"] != ROLE_AGENT:
            continue
        if is_placeholder_text(t["text"]):
            continue
        n += len(t["text"])
    return n


def _reveal_visible_len(turns, shown):
    """把"已揭示字数"分配到各段：用户段全给，agent 段按顺序瓜分剩余额度。

    返回 {段下标: 该段可见字数}。
    """
    out = {}
    left = max(0, int(shown or 0))
    for i, t in enumerate(normalize_turns(turns)):
        if t["role"] != ROLE_AGENT or is_placeholder_text(t["text"]):
            out[i] = len(t["text"])
            continue
        if left <= 0:
            out[i] = 0
            continue
        take = min(len(t["text"]), left)
        out[i] = take
        left -= take
    return out


def _reveal_state(content):
    """当前 content 的揭示状态（纯读）。返回 {"shown": 已揭示字数, "total": 总字数}。

    content 里没有 "reveal" 键 → 显示全文（shown == total）。
    兼容旧路径：托盘气泡、msg 简写等直接调 show() 的场景没有逐字揭示需求。
    """
    rev = (content or {}).get("reveal")
    if not isinstance(rev, dict):
        turns = (content or {}).get("turns") or []
        total = _reveal_target_len(turns)
        return {"shown": total, "total": total}
    return {"shown": int(rev.get("shown") or 0), "total": int(rev.get("total") or 0)}


def _advance_reveal(content):
    """把已揭示字数往前推一格（纯状态推进，返回 True=有变化需要重画）。

    v1.0.818：_tick 每 60ms 调一次。这里按 reveal_plan 的步长往前推，
    推到底（shown == total）就返回 False——不再触发重画，窗口安静下来。
    """
    rev = (content or {}).get("reveal")
    if not isinstance(rev, dict):
        return False
    total = int(rev.get("total") or 0)
    shown = int(rev.get("shown") or 0)
    if shown >= total:
        return False
    step, _ticks = reveal_plan(total, shown)
    nxt = min(total, shown + step)
    rev["shown"] = nxt
    return True


def _reveal_dirty_rect(hwnd, content):
    """逐字揭示时的脏区矩形（窗口坐标）——只重画**正文卡片**那块。

    为什么不用整窗：整窗 InvalidateRect 会让 WM_PAINT 每次重走品牌 logo
    （DrawIconEx）+ 按钮，60ms 一拍等于每秒 16 次全量重画——正是 v1.0.815
    修掉的"闪烁"复发源。正文卡片是唯一会变的地方，只标它即可。
    """
    try:
        w, h = _win["size"]
        lay = layout(w, h, _win.get("dpi") or 96)
        bx = lay["body"]
        return (max(0, bx[0] - 2), max(0, bx[1] - 2),
                min(w, bx[2] + 2), min(h, bx[3] + 2))
    except Exception:
        return None


def _status_dirty_rect(hwnd):
    """状态行（动作行）的脏区矩形（窗口坐标）。

    v1.0.823：状态从「正在处理…」变成「已完成」时只重画动作行那一小块，
    不必把整窗（logo + 全部正文 + 按钮）重走一遍——理由同 _reveal_dirty_rect。
    拿不到布局就返回 None，调用方退化整窗重画。
    """
    try:
        w, h = _win["size"]
        lay = layout(w, h, _win.get("dpi") or 96)
        ax = lay.get("action")
        if not ax:
            return None
        return (max(0, ax[0] - 2), max(0, ax[1] - 2),
                min(w, ax[2] + 2), min(h, ax[3] + 2))
    except Exception:
        return None


def _pending_dirty_rect(hwnd, content):
    """占位省略号动画的**脏区矩形**（窗口坐标）——只重画占位那一行。

    v1.0.816：省略号动画从"整窗无效化"改成"只标占位行"。这里按 _paint 的同一套
    布局/分块口径算出最后一行（占位行）的窗口矩形；上下各留 2px 容差（字体度量
    与估算的行高有出入，裁太紧会把字的上下沿留在旧帧上）。拿不到布局/窗口时返回
    None，调用方退化整窗重绘。
    """
    try:
        with _lock:
            turns = normalize_turns((content or {}).get("turns"))
            scroll = _state.get("scroll", 0)
        if not turns:
            return None
        w, h = _win["size"]
        lay = layout(w, h, _win.get("dpi") or 96)
        bx = lay["body"]
        blocks = turn_blocks(turns, bx[2] - bx[0], _win.get("dpi") or 96)
        if not blocks:
            return None
        _role, _text, top, bottom = blocks[-1]
        pad_top = int(round(_BODY_PAD * (_win.get("dpi") or 96) / 96.0))
        y0 = bx[1] + pad_top + top - scroll
        y1 = bx[1] + pad_top + bottom - scroll
        return (max(0, bx[0] - 2), max(0, y0 - 2),
                min(w, bx[2] + 2), min(h, y1 + 2))
    except Exception:
        return None


def _tick_show_and_place(hwnd, u):
    """_tick 的第一段：确保窗口可见 + 补上节流期间欠下的摆位。

    v1.0.823：从 __tick 里拆出来（_tick 已顶到 113 行，触了巨型函数棘轮）。
    拆的是**一段连续职责**，不是随便切一刀：可见性/摆位与"内容推进"是两件事。
    """
    # v1.0.811：内容在（含「正在处理」这种刚派活就有内容的场景）就必须可见——
    # 用户提交后浮窗要**立刻展开**，不能等 agent 答完。_place 每拍都调一次：
    # 迷你输入条收起后锚点仍在原位置，浮窗不会跟着跑。
    if not _win.get("shown"):
        _win["shown"] = True
        _place(hwnd)
        try:
            u.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 显示失败（下拍再试）：{e}")
    # v1.0.816：show() 节流期间欠下的摆位在这里补——正文被节流截短时，窗口尺寸
    # 还是旧值，下一拍（60ms 后）就按 _win["size"] 摆正。终稿投递不节流，
    # 所以最终尺寸一定落地，这里只是把流式中间态的欠账补齐。
    if _win.get("pending_resize") and _win.get("shown"):
        _win["pending_resize"] = False
        try:
            _resize(hwnd, _win["size"])
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 补摆失败（下拍再试）：{e}")


def _tick_advance_content(hwnd, cur, now, pending):
    """_tick 的第二段：推进逐字揭示 / 占位省略号动画。返回 (changed, dirty_rect)。

    v1.0.823：从 _tick 里拆出（巨型函数棘轮）。语义逐字不变——
    · pending=True → 续 deadline + 推进省略号档位（2.5Hz），档位变了才算 changed；
    · pending=False → 推进逐字揭示，每拍挪一格。
    """
    changed = False
    dirty = None
    if pending:
        with _lock:
            if _state.get("content") is cur:
                cur["deadline"] = now + _TTL          # 只要还在跑就一直续
                new_dots = int(now * 2.5) % 4         # 2.5Hz：慢到不刺眼，快到看得出在动
                changed = (new_dots != cur.get("dots"))
                cur["dots"] = new_dots
        # v1.0.815（用户："浮窗会不停闪烁然后没有反应"）：**只在省略号档位真的变了才重画**。
        # 泵是 60ms 一拍（≈16.7Hz），而动画只要 2.5Hz —— 原来每拍都无条件
        # InvalidateRect，等于每秒白画 14 次；这些多余的重绘与 800ms 的正文刷新互相
        # 打断，画面就一直闪。档位没变就不该让窗口重画。
        # v1.0.816（用户："闪烁后没反应"——v815 后仍在）：档位变了也**只把占位那行
        # 标脏**，不再整窗无效化。脏区=占位文本所在的矩形（_pending_dirty_rect 已含
        # 滚动换算），失败（拿不到布局）才退化整窗。
        if changed:
            dirty = _pending_dirty_rect(hwnd, cur)
    else:
        # v1.0.818：逐字揭示推进——正文已经开吐（占位句被真正文顶掉），
        # is_pending 为 False，这一段才有机会跑。每拍推进一格步长（60ms）。
        with _lock:
            if _state.get("content") is cur:
                changed = _advance_reveal(cur)
        if changed:
            dirty = _reveal_dirty_rect(hwnd, cur)
    return changed, dirty


def _tick_repaint(hwnd, u, changed, dirty, status_changed, wintypes):
    """_tick 的第三段：把要重画的区域标脏。

    正文脏区与状态行脏区**可能同时存在**（状态翻转的那一拍往往正文也刚好在揭示），
    所以收集成列表逐个标脏；整窗无效化仍然只作兜底（棘轮：_tick 这条路径上
    只允许有一处整窗无效化）。
    """
    try:
        rects = []
        if changed and dirty is not None:
            rects.append(dirty)
        if status_changed:
            srect = _status_dirty_rect(hwnd)
            if srect is not None:
                rects.append(srect)
        if rects:
            for _one in rects:
                _rc = wintypes.RECT(*_one)
                u.InvalidateRect(hwnd, ctypes.byref(_rc), False)
        else:
            u.InvalidateRect(hwnd, None, False)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 重画失败（忽略）：{e}")


def _tick(hwnd):
    """每次泵轮询：有内容就确保可见并摆位；悬停暂停；到期隐藏。"""
    from ctypes import wintypes
    u, _g = _u32()
    if u is None:
        return
    now = time.monotonic()
    with _lock:
        cur = _state.get("content")
    if cur is None:
        try:
            u.ShowWindow(hwnd, SW_HIDE)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 隐藏失败（忽略）：{e}")
        return
    _tick_show_and_place(hwnd, u)
    # v1.0.818：逐字揭示推进 + 占位省略号动画，**共用一条重画路径**。
    #
    # 两条路都要"标脏 → 重画"，但标脏的区域不同（揭示=正文卡片，占位=占位那一行）。
    # 合成一处是因为整窗无效化（None 矩形那条）只允许有一处兜底——它会让
    # WM_PAINT 每次重走品牌 logo（DrawIconEx）+ 全部正文 + 按钮，
    # 60ms 一拍等于每秒 16 次全量重画，正是 v1.0.815 修掉的"闪烁"复发源。
    pending = is_pending(cur.get("turns"))
    # v1.0.823：状态行（"正在处理…" → "已完成"）跟着 pending 状态走。
    # 状态一变就把动作行标脏重画——否则文案停在"正在处理…"，用户以为还在跑。
    # 判据是 _win["status_pending"] 缓存的上一次取值，避免每拍都重画动作行。
    status_changed = (bool(_win.get("status_pending")) != pending)
    if status_changed:
        _win["status_pending"] = pending
    changed, dirty = _tick_advance_content(hwnd, cur, now, pending)
    if changed or status_changed:
        _tick_repaint(hwnd, u, changed, dirty, status_changed, wintypes)
    if pending:
        return
    # v1.0.825a：刚点击过（复制/按钮/关闭未命中都算）→ 续 _CLICK_GRACE。
    # 必须放在 hover 判定**之前**：鼠标点完按钮往往已移出窗体，hover 判 False、
    # 点击宽限又被跳过，浮窗就会在用户操作完的下一拍消失。
    # v1.0.829（用户："点开主页面后浮窗隔一阵子闪退"）：**deadline 为 inf 时
    # 绝不覆写**。v1.0.827 把 _TTL 改 inf 时以为"续期逻辑照旧无害"——错在
    # 续期是赋值不是 max：点击把 inf 覆写成 now+120s，宽限一过、鼠标不在
    # 浮窗上，到期分支就把浮窗收走（13:54:04 点「开 主界面」→ 约 2 分钟后
    # 自动隐藏的实锤）。inf 是"永不自动收起"的承诺，任何续期都不得降级它。
    with _lock:
        last_click = float(_state.get("last_click") or 0.0)
    if last_click and now - last_click < _CLICK_GRACE:
        with _lock:
            if _state.get("content") is cur and not _is_forever(cur.get("deadline")):
                cur["deadline"] = now + _CLICK_GRACE
        return
    if _cursor_inside(hwnd):
        with _lock:
            # v1.0.829：同上——hover 续期也不许把 inf 降级成 now+30s。
            if _state.get("content") is cur and not _is_forever(cur.get("deadline")):
                cur["deadline"] = now + _HOVER_GRACE
        return
    # v1.0.829：到期分支双保险——deadline 为 inf（或极大值）时绝不收起。
    # 正常情况下 now >= inf 恒 False 走不到这里，但 deadline 若被异常路径
    # 写成极大有限值（如 1e308），now 依然小于它，天然安全；这里再挡一道
    # _is_forever，语义上把"永不自动收起"钉死在到期出口。
    if not _is_forever(cur.get("deadline")) and now >= cur.get("deadline", 0):
        with _lock:
            _state["content"] = None
            _state["scroll"] = 0
        _win["shown"] = False
        try:
            u.ShowWindow(hwnd, SW_HIDE)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 到期隐藏失败（忽略）：{e}")


def _run():
    """守护线程主体：注册类 → 建窗 → 泵。任何失败都只记日志。"""
    try:
        if not _register_class():
            return
        hwnd = _create_window()
        if not hwnd:
            return
        with _lock:
            _state["hwnd"] = hwnd
        _pump(hwnd)
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 浮窗线程异常退出：{e}")
    finally:
        with _lock:
            _state["hwnd"] = None


def _ensure_thread():
    """确保泵线程在跑（懒启动，只起一次）。"""
    with _lock:
        t = _state["thread"]
        if t is not None and t.is_alive():
            return True
        _state["stop"] = False
        t = threading.Thread(target=_run, daemon=True, name="reply-popup")
        _state["thread"] = t
    try:
        t.start()
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 启动浮窗线程失败（降级为托盘气泡）：{e}")
        return False


# ══════ 对外入口 ══════
def _state_content_turns():
    """当前 content 里的 turns（无内容返回空列表）。"""
    with _lock:
        cur = _state.get("content")
    return (cur or {}).get("turns") or []


def _fit_size(turns):
    """按锚点 + 对话内容定窗口尺寸（宽度跟锚点、高度跟内容）。

    单源：show() 与 _register_class() 都走这里。之前两处各算一次，后算的把先算的
    冲掉——浮窗就变成默认 430x300、不贴输入条。尺寸只留一个出口，这类问题不会
    再出现。
    """
    dpi = _win.get("dpi") or 96
    anchor = _win.get("anchor")
    if anchor and len(anchor) == 4:
        w = max(int(_MIN_W), int(anchor[2]) - int(anchor[0]))
    else:
        w = int(round(_BASE_W * (float(dpi) / 96.0)))
    _win["size"] = scaled_size(dpi, w, dialog_height(turns, w, dpi))


def _swap_content(title, items, ttl, conv, status):
    """show() 的第一段：换 content（同轮判据/揭示进度/conv/status/滚动复位）。

    v1.0.825 从 show() 拆出（show 顶到 114 行破巨型函数棘轮）。拆的是一段
    连续职责：**换内容**与后面的"摆位/显示"是两件事。返回 (prev_items,
    same_round)——调用方还要用它们做防抖短路。
    """
    with _lock:
        prev = _state.get("content") or {}
        prev_items = normalize_turns(prev.get("turns"))
        same_round = bool(prev_items) and bool(items) and (
            prev_items[0].get("role") == items[0].get("role")
            and prev_items[0].get("text") == items[0].get("text"))
        # v1.0.818：逐字揭示状态。同一轮里正文只增不减 → 已揭示的字数沿用，
        # 新的部分接着往下冒（前端 800ms 推一次增量，浮窗把它平滑地吐出来）。
        # 换了一轮 → 从 0 开始重新演一遍。
        prev_rev = _reveal_state(prev)
        new_total = _reveal_target_len(items)
        if same_round and new_total >= prev_rev["total"]:
            shown = min(prev_rev["shown"], new_total)
        else:
            shown = 0
        _state["content"] = {"title": str(title or brand_text())[:60], "turns": items,
                             "deadline": time.monotonic() + float(ttl or _TTL),
                             "reveal": {"shown": shown, "total": new_total},
                             # v1.0.825：conv/status 随内容走（poll 路由读 conv，
                             # _status_text 读 status）。None = 未提供（旧调用方）。
                             "conv": _clip_conv(conv),
                             "status": normalize_status(status)}
        # v1.0.825：last_conv 独立于 content 存活——hide() 清 content 后
        # current_conv() 仍能答上"刚才是哪个会话"（侧栏标记/跳转都依赖它）。
        if _clip_conv(conv):
            _state["last_conv"] = _clip_conv(conv)
        if not same_round:
            _state["scroll"] = 0      # 换了一轮（或首次展开）：回到顶部
    return prev_items, same_round


def show(title, msg=None, ttl=_TTL, turns=None, anchor=None, conv=None, status=None):
    """展开对话浮窗。返回 True=已显示/替换；False=未显示（非 Windows/无内容/降级）。

    v1.0.811：主入口是 `turns`——用户提交那一刻就把「我说的 + 正在处理」投进来，
    浮窗立刻展开，之后随 agent 生成不断用新 turns 覆盖（同一份 content 原地替换，
    不闪、不叠加）。旧的 `show(title, msg)` 保留为「单条回复」的简写（等价于
    turns=[{role:agent,text:msg}]），托盘兜底与既有调用方不必改。

    anchor: (l,t,r,b) 锚点窗口矩形（迷你输入条），有值就贴它下方、宽度跟随。
    conv:   本次对话的 paneKey（conv_<id> / scratch）。v1.0.825：点「开 主界面」
            时前端要**定位到这个会话**——原来按钮只唤主窗，落在哪个会话全凭运气。
    status: 显式状态（queued/interjected/paused，白名单见 normalize_status）。
            排队/插队发生在开跑之前，is_pending 判不出来，得由前端明说。
    """
    if os.name != "nt":
        return False
    items = normalize_turns(turns)
    if not items:
        single = clip_text(msg)
        if not single:
            return False
        items = [{"role": ROLE_AGENT, "text": single}]
    # v1.0.815（用户："浮窗会不停闪烁然后没有反应"）：只有**新一轮对话**才回到顶部。
    #
    # 原来这里无条件 `scroll = 0`，而前端每 800ms 就推一次正文 —— 等于每 800ms 把
    # 滚动位置拽回顶部。用户一滚轮就被重置，观感正是"没反应"。判据取「首段是不是
    # 同一个用户原话」：同一轮里用户那句不变，只是 agent 正文在长；换一轮则用户那句
    # 变了（或段数变少），那时才该回顶部。
    # v1.0.825：这段整体挪进 _swap_content（show 破了巨型函数棘轮），语义逐字不变。
    prev_items, same_round = _swap_content(title, items, ttl, conv, status)
    _win["anchor"] = (tuple(int(v) for v in anchor)
                      if anchor and len(anchor) == 4 else None)
    # v1.0.823：换内容时把状态缓存清成 None —— _tick 下一拍就会发现「上一次的
    # pending 值」对不上，把动作行标脏重画。否则从「已完成」直接切到新的一轮
    # （正在处理），状态行会停在"已完成"直到下一次内容变化才更新。
    _win["status_pending"] = None
    # v1.0.815（用户："浮窗会不停闪烁然后没有反应"）：内容一字未变就别惊动窗口。
    #
    # 前端是 800ms 定时推送，agent 思考/调工具期间正文可能好几十秒一动不动 —— 每次
    # 都照样 _fit_size + _resize + ShowWindow，等于持续给窗口制造重绘事件。这里在
    # 同一轮、同一份 turns 时提前返回：content 已经换上了（上面的赋值），只是不再
    # 摆位/重画。它和 _tick 的档位判据一起，把"没变化也在重绘"这条路彻底堵死。
    if same_round and prev_items == items:
        return True
    # v1.0.816：观测日志。show() 成功路径此前 0 条日志，用户报"卡死"时无据可查。
    # 只在**真正更新**（非短路/非节流）时记一条，避免 800ms 轮询刷屏。
    # v1.0.825：日志带上 conv/status——"哪次对话的浮窗"从此可追溯（埋点①）。
    log_event(f"[reply-popup] 内容更新：turns={len(items)} 段，同轮={same_round}，"
              f"pending={is_pending(items)}，conv={_clip_conv(conv)}，"
              f"status={normalize_status(status) or '-'}")
    # v1.0.816（用户："闪烁后没反应"——v815 防抖后仍在）：同轮**流式期间的摆位节流**。
    #
    # 流式正文每 800ms 长一截，dialog_height 跟着变，_resize 每次都真干
    # （SetWindowRgn + SetWindowPos + InvalidateRect(True) 擦底重绘）——这就是 v815
    # 短路没堵住的另一半闪烁源：短路只挡"内容没变"的帧，挡不住"内容在长"的帧。
    # 现在：同一轮里 400ms 内的第二次摆位只换 content 不动窗口（_fit_size 已经把
    # _win["size"] 算好存住），欠下的摆位由 _tick 检测 pending_resize 补上——
    # 终稿（ttl 刷新后的那次投递）永远强制摆位，保证最终内容完整上屏不截断。
    now_mono = time.monotonic()
    with _lock:
        cur = _state.get("content") or {}
        throttled = (same_round
                     and now_mono < float(cur.get("last_layout") or 0) + _LAYOUT_MIN_GAP)
        if not throttled:
            cur["last_layout"] = now_mono
    if throttled:
        _win["pending_resize"] = True   # _tick 下拍补摆
        return True
    _fit_size(items)
    _win["pending_resize"] = False
    if not _ensure_thread():
        with _lock:
            item = _state.get("content")
            _state["content"] = None
        if item is not None:
            _fallback_bubble(item["title"], "\n".join(t["text"] for t in items))
        return False
    hwnd = _state.get("hwnd")
    if hwnd:
        # 泵线程可能还没跑到建窗；建好之后 _tick 会按 _win["size"] 摆位。
        _resize(hwnd, _win["size"])
        u, _g = _u32()
        if u is not None:
            try:
                u.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            except Exception as e:  # noqa: BLE001
                log_event(f"[reply-popup] 显示失败（下次 tick 再试）：{e}")
    return True


def hide():
    """收起浮窗（点关闭 / 点按钮 / 测试收尾用）。

    v1.0.825：不再清 conv/nav——hide 只收起窗口，"这是哪个会话的浮窗"这个事实
    不该跟着消失（poll 路由还要读 popup_conv 给侧栏打「浮窗中」标记；点过按钮
    的 nav 也不能因为浮窗先收了就丢）。
    """
    u, _g = _u32()
    hwnd = _state.get("hwnd")
    with _lock:
        _state["content"] = None
        _state["scroll"] = 0
    _win["shown"] = False
    if u is not None and hwnd:
        try:
            u.ShowWindow(hwnd, SW_HIDE)
        except Exception as e:  # noqa: BLE001
            log_event(f"[reply-popup] 收起失败（忽略）：{e}")


def current_conv():
    """浮窗当前显示的会话 paneKey（无内容/未提供返回 None）。

    v1.0.825：poll 路由读它给前端（侧栏「⌨ 小窗对话」段给当前会话打「浮窗中」
    标记）。hide() 后 content 没了但 conv 语义上仍成立——浮窗刚收起，用户回到
    主界面时侧栏标记应该还在（下一次 show 会覆盖）。
    """
    with _lock:
        return ((_state.get("content") or {}).get("conv")) or _state.get("last_conv")


def take_nav():
    """取走「点开主界面」时记下的目标会话（取走即清，None=没有待跳转）。

    放后端而不是前端直接 switchConv：按钮点击发生在原生窗口线程，网页那边
    没有事件可听——只能由 poll 轮询来取。取走即清保证只跳一次。
    """
    with _lock:
        nav = _state.get("nav")
        _state["nav"] = None
        return nav


def pending_count():
    """是否有内容在显示（0/1）——路由与测试用。"""
    with _lock:
        return 1 if _state.get("content") else 0


def _fallback_bubble(title, msg):
    """降级通道：托盘气泡（正文截短，至少别把回复丢了）。"""
    try:
        from desktop import close_guard
        close_guard.tray_notify(title, clip_text(msg, 180))
        return True
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 降级托盘气泡也失败（放弃本条）：{e}")
        return False


def stop():
    """停掉泵线程（进程退出/测试收尾用）。"""
    with _lock:
        _state["stop"] = True
        _state["content"] = None
        hwnd = _state.get("hwnd")
    if hwnd:
        u, _g = _u32()
        if u is not None:
            try:
                u.DestroyWindow(hwnd)
            except Exception as e:  # noqa: BLE001
                log_event(f"[reply-popup] 销毁窗口失败（忽略）：{e}")
