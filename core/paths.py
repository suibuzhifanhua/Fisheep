# -*- coding: utf-8 -*-
"""core.paths — 路径与产物库/知识库常量（自 core_utils 拆分 v1.0.402）
"""
# -*- coding: utf-8 -*-
import os
import sys
import re
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # v1.0.402：core/ 上一级为项目根

# ---------- 产物库（agent 产生的所有文件统一存放） ----------
WORKSPACE_NAME = "产物库"
_WORKSPACE_SUBS = ("对话记录", "下载", "产出", "技能", "上传")
# v1.0.614（审查 ㉜）→ v1.0.616 做完：产物库文件树的展示口径。
# 台账/日志 只是当时手补的两个段，实际顶层还有 日报/备份/自修复/记忆/宏/会话/版本…
# ——审批弹窗承诺「覆盖前自动备份到 产物库/备份/」却在界面上看不见、点不开，等于没兜底。
# 现在改成「写入名单 + 其余顶层目录一律只读展示」，以后新增目录不用再回来加一行。
# 写入名单 _ALLOWED_SUBS 仍然不动：agent 不能往这些只读段里塞文件。
# 例外 _TREE_HIDE：
#   组件   —— 7 万文件的便携运行时，列进树是噪音；体积口径已单列 runtime_mb
#   系统   —— 里面是 api_token.txt，不在界面列出、更不能被 /workspace/file 读出来
#   知识库 —— 有自己的「知识库」视图（嵌套分类），扁平树里只会显示一个空段
#   cdp_profiles / ocr（v1.0.738）—— 收进产物库的内部运行时数据，不是用户产出，
#       浏览器 profile 缓存 + OCR 便携包合计数万文件，列进文件树纯属噪音
_RO_SUBS = ("台账", "日志")
_TREE_HIDE = ("组件", "系统", "知识库", "cdp_profiles", "ocr")
_TREE_SUBS = tuple(_WORKSPACE_SUBS) + _RO_SUBS      # 兼容旧引用；动态口径走 tree_subs()


def tree_subs():
    """文件树展示的段：5 个可写段在前，其余顶层目录一律作只读段跟随。"""
    root = workspace_root()
    try:
        names = [n for n in sorted(os.listdir(root))
                 if n not in _TREE_HIDE and not n.startswith((".", "_"))
                 and os.path.isdir(os.path.join(root, n))]
    except OSError:
        names = list(_RO_SUBS)
    return list(_WORKSPACE_SUBS) + [n for n in names if n not in _WORKSPACE_SUBS]

# ---------- 知识库（v1.0.294：产物库/知识库/，分门别类三子目录） ----------
# 课件=视频/PDF OCR 课程素材；题库=答题记录；制度=公司制度/管理办法原文（预留）。
# 与 _WORKSPACE_SUBS（5 个扁平子目录，供「产物库」文件树）分开管理：知识库是嵌套
# 目录（知识库/<分类>/），单独一套，避免破坏既有扁平子目录口径。
KB_ROOT = "知识库"
KB_CATEGORIES = ("课件", "题库", "制度")
_KB_SUBS = tuple(f"{KB_ROOT}/{c}" for c in KB_CATEGORIES)  # ("知识库/课件", ...) 正斜杠，跨平台一致
# save_workspace_file / list_workspace_files / ws_sub 接受的全部子目录（扁平 + 知识库嵌套）
_ALLOWED_SUBS = tuple(_WORKSPACE_SUBS) + _KB_SUBS
# ---------- 路径：开发用脚本目录，冻结用 exe 同级 ----------
def resource_path(rel):
    base = getattr(sys, "_MEIPASS", BASE)
    return os.path.join(base, rel)


def _app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)       # 应用所在文件夹
    return BASE


def _fallback_dir():
    """配置回退目录（应用目录不可写时用）。

    v1.0.680（改名 WeComCompanion → Lingban）：**兼容老目录**——
    老用户的 config.json 回退副本、api_token 等都在 %LOCALAPPDATA%\\WeComCompanion 下。
    直接换目录名 = 老用户看不到自己的配置（像是"数据丢了"）。
    所以：新目录不存在而老目录存在 → 继续用老目录；否则用新目录。
    与 backend.py 的 webview_data 目录同口径（同一份判定语义，避免两处分叉）。
    """
    from core import branding
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or BASE
    new_d = os.path.join(local, branding.DATA_DIR)
    # v1.0.691：三代目录名——新目录优先；新目录不存在时沿用已存在的旧目录
    # （老数据可能落在 Lingban 或 WeComCompanion 目录，取决于升级路径）
    d = new_d
    if not os.path.isdir(new_d):
        for _old in branding.ALL_DATA_DIRS:
            if _old == branding.DATA_DIR:
                continue
            _old_d = os.path.join(local, _old)
            if os.path.isdir(_old_d):
                d = _old_d
                break
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    return d


# v1.0.800（P1-1）：makedirs 节流。旧实现在闸门打开后，每次 workspace_root()/ws_sub()
# 都跑 6× makedirs（根 + 5 个可写子目录，exist_ok=True 已存在时照样逐个发系统调用）——
# 每 token 热路径上的隐藏 syscall。现改为「开闸建一次 + 小时级兜底」：上次成功创建
# 起 _WS_DIRS_INTERVAL_S 内的热路径调用直接回根路径、零系统调用；小时兜底覆盖
# 「用户手工删掉子目录」的幂等重建语义（与旧行为对齐）。开闸调用 force=True 跳过
# 节流，保证开闸瞬间立即建成——闸门开/关两态语义不变。
_WS_DIRS_INTERVAL_S = 3600.0
_WS_DIRS_CREATED_AT = None   # 最近一次成功创建根的 time.monotonic() 时间戳


def _create_workspace_dirs(force=False):
    """真正建根 + 5 个可写子目录（幂等）。只由闸门调用。

    v1.0.800（P1-1）：热路径（force=False）在节流窗口内直接返回根、不发系统调用；
    开闸方传 force=True 绕过节流立即创建。时间戳只在创建成功时刷新。
    """
    global _WS_DIRS_CREATED_AT
    root = os.path.join(_app_dir(), WORKSPACE_NAME)
    if not force and _WS_DIRS_CREATED_AT is not None \
            and time.monotonic() - _WS_DIRS_CREATED_AT < _WS_DIRS_INTERVAL_S:
        return root
    try:
        os.makedirs(root, exist_ok=True)
        for s in _WORKSPACE_SUBS:
            os.makedirs(os.path.join(root, s), exist_ok=True)
        _WS_DIRS_CREATED_AT = time.monotonic()
    except Exception:  # noqa: BLE001
        pass
    return root


# ---------- 首启产物库闸门（v1.0.619）----------
# 起因：exe 直接放在桌面/下载/磁盘根目录时，core/relocate.py 会建「企微伴侣」文件夹、
# 把 exe 与运行时搬进去并重启（归位）。而产物库原先在**开窗之前**就被建出来——
# 加上任何一次早期 log_event 都会顺手 makedirs，于是旧位置留下一个 产物库/，
# 表现就是"桌面被塞了个文件夹 / 搬家后出现两处产物库"，与归位功能抢时序。
# 现在：产物库目录只在闸门打开后才创建。闸门由 ①开机延时 ②任何一次写操作 ③检测到
# 产物库本就存在（老用户升级，没什么可归位的）三条路打开；读路径一律不建、且容忍缺失。
WORKSPACE_READY_DELAY_S = 12        # 开窗后多久自动打开闸门（期间写操作会立即提前打开）
_WS_READY = threading.Event()
_creation_reason = ""


def workspace_ready():
    """产物库是否已进入"允许创建"状态（不代表目录已存在，用 os.path.isdir 判那个）。"""
    return _WS_READY.is_set()


def allow_workspace_creation(reason="startup-timer"):
    """打开闸门并按需建目录。幂等；返回 True 表示本次是首次打开（调用方据此记一行日志）。"""
    global _creation_reason
    if _WS_READY.is_set():
        return False
    _WS_READY.set()
    _creation_reason = str(reason)[:60]
    # 开闸方必须 force：跳过节流立即建成（测试复位后首次开闸同样依赖此路径）
    _create_workspace_dirs(force=True)
    # 目录刚存在，先把闸门期间攒下的启动日志补落盘——必须由开闸方主动补，
    # 不能等"下一条日志顺便带出"：用户可能什么都不做就关软件，启动日志会整段丢失。
    try:
        from core import logging as _lg
        _lg.flush_early_logs()
    except Exception:  # noqa: BLE001
        pass
    return True


def creation_reason():
    return _creation_reason


def _reset_workspace_gate_for_tests():
    """测试专用：把闸门关回去并清空待补写日志。真实进程从不调用它。"""
    global _creation_reason
    global _WS_DIRS_CREATED_AT
    _WS_READY.clear()
    _creation_reason = ""      # 闸态要整套复位，否则上一个用例留下的原因会串味
    _WS_DIRS_CREATED_AT = None   # v1.0.800（P1-1）：节流时间戳随闸态一起复位
    try:
        from core import logging as _lg
        with _lg._EARLY_LOCK:
            _lg._EARLY_LOGS.clear()
    except Exception:  # noqa: BLE001
        pass


def workspace_root():
    """产物库根目录路径。v1.0.619 起**不再顺手建目录**：闸门未开时只回路径，
    闸门开了则保证存在（幂等重建，兼容被手工删掉子目录的情形）。"""
    root = os.path.join(_app_dir(), WORKSPACE_NAME)
    if _WS_READY.is_set():
        _create_workspace_dirs()
    return root


def ws_sub(name):
    """写入用目录解析——**写路径自带解锁**：闸门没开也先把它打开，保证功能不断。"""
    # v1.0.294：允许知识库嵌套子目录（知识库/课件 等），其余口径不变（未知→产出）。
    # os.makedirs 天然支持多级目录，嵌套路径无需特殊处理。
    # 归一化斜杠方向：模型/调用方常用正斜杠，os.path.join 在 Windows 出反斜杠，统一转正斜杠再比对。
    name = str(name or "").replace("\\", "/").strip()
    if name not in _ALLOWED_SUBS:
        name = "产出"
    allow_workspace_creation("write:" + name)
    # 基准路径必须走 workspace_root()：全项目测试靠 patch core.paths.workspace_root 改道，
    # 直接拼 _app_dir() 会让这些测试写进真实目录（v1.0.619 自查时抓到自己埋的这颗雷）。
    d = os.path.join(workspace_root(), name)
    os.makedirs(d, exist_ok=True)
    return d


def kb_dir(cat="课件"):
    """返回 产物库/知识库/<cat>/ 绝对路径并确保存在。cat 非法回退 课件。"""
    if cat not in KB_CATEGORIES:
        cat = "课件"
    return ws_sub(os.path.join(KB_ROOT, cat))


def ws_rel_path(sub, filename):
    """安全地拼出产物库内某文件路径，禁止路径穿越。"""
    name = os.path.basename(str(filename)).strip() or "untitled.txt"
    name = re.sub(r'[\/\\:*?"<>|]', "_", name)[:120]   # 去除 Windows 非法字符
    return os.path.join(ws_sub(sub), name)

# v1.0.402：日志目录归属路径域（logging 依赖它，避免 workspace_io<-logging 环）
def companion_log_dir():
    """运行日志目录：产物库/日志。

    v1.0.619：闸门未开时**只回路径、不建目录**——原先任何一次早期 log_event 都会顺手
    makedirs 出 `产物库/日志`，正是"归位前的旧位置冒出产物库"的主路径之一。
    目录不存在时由 `core.logging.log_event` 在内存里缓冲，闸门打开后一次性补写。
    """
    d = os.path.join(workspace_root(), "日志")
    if _WS_READY.is_set():
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
    return d


# ---------- 内部运行时数据目录（v1.0.738）----------
# 起因：cdp_profiles/（绑定浏览器的专用 profile）与 ocr/（OCR 旁挂运行时）原先直接
# 生成在应用目录顶层，与 config.json、产物库/ 并列，用户一眼看到四五个文件夹觉得杂。
# 现在两者统一收进 产物库/ 下：顶层只剩 exe + config.json + 产物库/。
# 它们是**软件内部数据**，不是用户产出——已加进 _TREE_HIDE 不进产物库文件树，
# 也不在 _ALLOWED_SUBS 里（agent 不能往这两个段写文件）。
RUNTIME_SUBS = ("cdp_profiles", "ocr")


def runtime_root(name):
    """产物库/<name>：只读口径。不建目录、不触发首启闸门（守住 v1.0.619 归位时序）。"""
    if name not in RUNTIME_SUBS:
        raise ValueError("未知运行时目录段：" + str(name))
    return os.path.join(workspace_root(), name)


def runtime_dir(name):
    """产物库/<name>：写入口径。打开闸门并确保目录存在（绑定浏览器/在线装 OCR 时用）。"""
    d = runtime_root(name)
    allow_workspace_creation("runtime:" + name)
    os.makedirs(d, exist_ok=True)
    return d


# ---------- v1.0.800（P2-12）：路径归一化的三种口径收口 ----------
# 此前 realpath / normcase / normpath 散落约 29 处混用（安全判定、拖拽白名单、
# zip-slip、应用保护区、备份缓存键……各自现写一份复合式）。三种口径语义**不同**，
# 不许「统一」成一个函数，而是各留一份带契约的实现，调用点只引名不重写：
#   real_path()            真实解析口径——符号链接/目录联接/UNC 解到真实位置，
#                         只用于「同一性/包含」判定，结果不得当展示路径或写目标
#   norm_path_for_compare() 大小写不敏感比较口径（Windows normcase：绝对化+折叠+小写），
#                         只用于「是不是同一个路径」比较，**不得**作读写路径（大小写已改）
#   os.path.normpath(...)   纯词法折叠（保大小写、无 syscall）——词法拼路径/判盘符根，
#                         保持直调，不包函数
def real_path(p):
    """真实解析路径（realpath 口径）：符号链接/目录联接/UNC 一律解到真实位置。

    v1.0.800（P2-12）：收敛原先散落的 `os.path.realpath(...)` 调用点（路径穿越
    包含判定、zip-slip、应用自保护区、exe 归属、拖拽白名单）。str() 兜底非字符串
    入参；空串回 cwd（与 realpath("") 同语义）。
    """
    return os.path.realpath(str(p or ""))


def norm_path_for_compare(p):
    """大小写不敏感的路径比较口径（normcase(abspath()) 复合式）。

    v1.0.800（P2-12）：收敛原先散落的 `normcase(abspath(str()))` 调用点（应用
    自保护区、敏感文件判定、备份缓存键）。返回值只用于「同一路径吗」比较——
    Windows 上已小写并转反斜杠，**不得**再拿去读写/展示（大小写已被改掉）；
    需要解符号链接的真实位置用 real_path()。
    """
    return os.path.normcase(os.path.abspath(str(p or "")))

