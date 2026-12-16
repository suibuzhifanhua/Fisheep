"""version_store -- build version archive & in-app rollback (v1.0.358).

Keeps the last _KEEP released versions (see the constant below -- do not write a
number in prose, it rots: this line said "last 8" long after _KEEP dropped to 3):
source hash (git) + built exe backup
(build/_rollback/<exe名>_<ver>.exe) + a JSON index at
产物库/版本/versions.json.  The settings page lists versions and can switch:
source tree -> git reset --hard <hash>; running exe -> direct copy, or staged
copy (dist/<exe名>.exe.next + dist/.version_switch marker) applied on
next startup by apply_pending_switch().

Note: source is ASCII-only by design (Write-tool GBK safety); user-facing
Chinese strings use \\u escapes.
"""
import json
import os
import re
import shutil
import sys
import time

from core.config import atomic_write_json   # v1.0.789：版本库原子写单源

_APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # v1.0.401 归位：上一级为项目根
_DB_SUBDIR = "\u4ea7\u7269\u5e93/\u7248\u672c"          # 产物库/版本
_KEEP = 3   # v1.0.373：回滚备份保留最近 3 个版本（原 8 个占 340MB+，用户确认瘦身）
_VERSION_RE = re.compile(r'(?:__version__|VERSION)\s*=\s*["\']([^"\']+)["\']')


def _app_root():
    # v1.0.408 修复：frozen exe 下 __file__ 指向 PyInstaller 解包临时目录（_MEIxxxx），
    # 基于 _APP_ROOT 找 versions.json / version.py 全部落空 → 版本管理页空列表 +
    # current 恒为 "?"（b_repair._source_has_changes 注释里早警告过此坑但本模块未适配）。
    # frozen 态源码根 = dist 的上级 = sys.executable 所在目录的上级。
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.dirname(os.path.abspath(sys.executable)))
    return _APP_ROOT


def _db_path():
    return os.path.join(_app_root(), _DB_SUBDIR.replace("/", os.sep), "versions.json")


def _rollback_dir():
    return os.path.join(_app_root(), "build", "_rollback")


def _dist_exe():
    """dist 下的当前 exe 路径。

    v1.0.680（改名）：取自 core.branding（单一事实源）。
    """
    from core.branding import EXE_NAME
    return os.path.join(_app_root(), "dist", EXE_NAME)


def _current_version():
    # v1.0.800（P1-14）：版本号格式校验走 core.versioning.parse（单一事实源）——
    # 合法 X.Y.Z 才回版本串，否则按旧口径落 "?"（调用方按字符串比较，兜底口径不变）。
    from core import versioning as _cv
    try:
        with open(os.path.join(_app_root(), "version.py"), encoding="utf-8") as f:
            m = _VERSION_RE.search(f.read())
        if not m:
            return "?"
        _cv.parse(m.group(1))
        return m.group(1)
    except Exception:  # noqa: BLE001
        return "?"


def _git_exe():
    # v1.0.612：定位收敛到 core.portable.find_git()（PATH → WorkBuddy 便携版 → 软件自装 MinGit）
    from core import portable
    return portable.find_git()


def _git(*args):
    """Run a local git command; returns stdout str or None on any failure."""
    gi = _git_exe()
    if not gi:
        return None
    try:
        import subprocess
        r = subprocess.run([gi, "-C", _app_root()] + list(args), capture_output=True, timeout=120,
                       creationflags=0x08000000 if os.name == "nt" else 0)
        if r.returncode != 0:
            return None
        return (r.stdout or b"").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None


def _load():
    try:
        with open(_db_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:  # noqa: BLE001
        return []


def _save(recs):
    os.makedirs(os.path.dirname(_db_path()), exist_ok=True)
    # v1.0.652（审计 P2-F3）：原子写——旧裸 open("w") 截断即丢全部版本记录。
    # v1.0.789：手写 tmp+os.replace 收敛到单源（indent=1 保持原格式）
    atomic_write_json(_db_path(), recs, indent=1)


def _stage_untracked_source():
    """v1.0.744（743 漏文件修复）：把**未跟踪**的新源文件显式 stage。返回 stage 数。

    `git commit -am` 只 stage **tracked** 的改动——新增源文件（?? 状态，如 743 的
    buildlib/gc.py + tests/unit/test_gc.py）会被永久漏掉：回滚到那个版本时 git checkout
    出半残源码树（build.py 引用它、模块文件不存在 → ImportError）。
    用 `ls-files --others -z --exclude-standard` 枚举：未跟踪且**未被忽略**的文件
    （-z = NUL 分隔、无引号转义）。垃圾过滤交给 .gitignore——开发机数据（产物库/
    build/ dist/ 日志，v1.0.744 起含根目录打包日志）被忽略后不会出现在列表里，
    L7 教训（开发机数据不进 git 历史）依然成立。git 失败静默返回 0（best-effort，
    与 record_version 的提交语义一致：提交失败不挡版本登记）。
    """
    out = _git("ls-files", "--others", "-z", "--exclude-standard") or ""
    added = 0
    for p in out.split("\0"):
        p = p.strip()
        if p and _git("add", "--", p) is not None:
            added += 1
    return added


def _git_changelog(prev_hash):
    """v1.0.360：上一个登记版本 → 当前 HEAD 的提交主题列表（版本介绍的数据源）。
    每条 ≤120 字符、最多 10 条；git 不可用/无上一版本返回 []。"""
    if not prev_hash or not _git_exe():
        return []
    out = _git("log", prev_hash + "..HEAD", "--pretty=format:%s") or ""
    items = []
    for ln in out.splitlines():
        ln = ln.strip()
        if ln:
            items.append(ln[:120])
        if len(items) >= 10:
            break
    return items


def record_version(note=""):
    """Register the just-built version (called by build.py after a successful build).
    Dedupes by version; prunes history to the last _KEEP records and deletes
    the exe backups of pruned records.
    v1.0.360：自动生成版本介绍（相对上一个登记版本的提交主题列表）；若工作区有
    未提交改动，先自动提交（保证 hash 精确指向本版本源码，回滚不失真）。"""
    ver = _current_version()
    recs = _load()
    prev_hash = (recs[0].get("hash") or "") if recs else ""
    changes = []
    dist = _dist_exe()
    exe_rel = ""
    if os.path.isfile(dist):
        os.makedirs(_rollback_dir(), exist_ok=True)
        # v1.0.680（改名）：备份文件名用新名；老版本记录里的旧名文件仍可读
        # （list_versions 读的是 versions.json 里记的路径，不是按名反推）。
        from core.branding import APP_ID
        tgt = os.path.join(_rollback_dir(), "%s_%s.exe" % (APP_ID, ver))
        if not os.path.isfile(tgt):
            shutil.copy2(dist, tgt)
        exe_rel = "build/_rollback/" + os.path.basename(tgt)
    # v1.0.360：未提交改动先入库（build 先于 commit 的工作流也能精确回滚）
    # v1.0.744（743 漏文件修复）：commit -am 只覆盖 tracked 改动，先显式 stage
    # 未跟踪的新源文件（见 _stage_untracked_source），否则回滚该版本源码半残。
    if _git_exe():
        st = (_git("status", "--porcelain") or "")
        if st.strip():
            _stage_untracked_source()
            _git("-c", "user.name=version-store", "-c", "user.email=version-store@local",
                 "commit", "-am", ("v" + ver + " " + note) if note else ("v" + ver + " release"))
    h = (_git("rev-parse", "--short", "HEAD") or "").strip()
    changes = _git_changelog(prev_hash)
    if not changes:
        changes = [str(note)] if note else []
    entry = {"version": ver, "ts": int(time.time()), "hash": h, "exe": exe_rel,
             "note": str(note or ""), "changes": changes}
    recs = [r for r in recs if r.get("version") != ver]
    recs.insert(0, entry)
    pruned = recs[_KEEP:]
    recs = recs[:_KEEP]
    for r in pruned:
        p = r.get("exe") or ""
        if p:
            try:
                os.remove(os.path.join(_app_root(), p.replace("/", os.sep)))
            except OSError:  # noqa: BLE001
                pass
    _save(recs)
    return entry


def list_versions():
    return {"current": _current_version(), "versions": _load(), "keep": _KEEP}


def switch_version(ver):
    """Switch to a recorded version: snapshot current -> git reset --hard <hash>
    (source) -> swap dist exe (direct, or staged for next startup when the
    running exe locks the file). Restart required to take effect."""
    ver = str(ver or "").strip()
    rec = next((r for r in _load() if r.get("version") == ver), None)
    if not rec:
        return {"ok": False, "error": "\u672a\u627e\u5230\u8be5\u7248\u672c\u8bb0\u5f55"}
    cur = _current_version()
    if ver == cur:
        return {"ok": False, "error": "\u5df2\u7ecf\u662f\u5f53\u524d\u7248\u672c"}
    try:
        from services import self_repair
        if getattr(self_repair, "_RUN_ACTIVE", False):
            return {"ok": False, "error": "\u81ea\u6211\u4fee\u590d\u6b63\u5728\u8fd0\u884c\uff0c\u8bf7\u7a0d\u540e\u518d\u5207\u6362"}
    except Exception:  # noqa: BLE001
        pass
    # 1) always snapshot current state first -> switching is reversible
    record_version(note="\u5207\u6362\u524d\u81ea\u52a8\u5feb\u7167")
    # 2) source restore via git
    h = rec.get("hash") or ""
    if h and _git_exe():
        st = (_git("status", "--porcelain") or "")
        if st.strip():
            _git("-c", "user.name=version-store", "-c", "user.email=version-store@local",
                 "commit", "-am", "WIP before switch to " + ver)
        src_note = ("\u6e90\u7801\u5df2\u5207\u6362" if _git("reset", "--hard", h) is not None
                    else "\u6e90\u7801\u5207\u6362\u5931\u8d25\uff08git\uff09")
    else:
        src_note = "\u65e0 git/hash\uff0c\u4ec5\u5207\u6362 exe"
    # 3) exe swap
    exe_rel = rec.get("exe") or ""
    exe_path = os.path.join(_app_root(), exe_rel.replace("/", os.sep)) if exe_rel else ""
    exe_note = ""
    if exe_path and os.path.isfile(exe_path):
        try:
            shutil.copy2(exe_path, _dist_exe())
            exe_note = "exe \u5df2\u5207\u6362"
        except PermissionError:
            try:
                shutil.copy2(exe_path, _dist_exe() + ".next")
                with open(os.path.join(_app_root(), "dist", ".version_switch"), "w", encoding="utf-8") as f:
                    json.dump({"version": ver}, f)
                exe_note = "exe \u88ab\u8fd0\u884c\u4e2d\u8fdb\u7a0b\u5360\u7528\uff0c\u5df2\u6392\u961f\u4e0b\u6b21\u542f\u52a8\u65f6\u81ea\u52a8\u5b8c\u6210"
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": "exe \u5207\u6362\u5931\u8d25\uff1a" + str(e)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "exe \u5207\u6362\u5931\u8d25\uff1a" + str(e)}
    else:
        exe_note = "\u672a\u627e\u5230\u8be5\u7248\u672c\u7684 exe \u5907\u4efd\uff0c\u4ec5\u5207\u6362\u4e86\u6e90\u7801"
    # 4) audit trail
    recs = _load()
    for r in recs:
        if r.get("version") == ver:
            r["note"] = (r.get("note") or "") + " \u2190 \u5f53\u524d"
    _save(recs)
    return {"ok": True, "version": ver,
            "detail": src_note + "\uff1b" + exe_note + "\uff1b\u91cd\u542f\u8f6f\u4ef6\u540e\u751f\u6548"}


def stage_exe_swap(src_exe, version_note=""):
    """v1.0.788（P0-1）：staged 替换 dist exe——与 switch_version 的排队路径同一机制。

    先试直接拷（开发态 exe 未被占用时一步到位）；失败写 dist/<exe>.next +
    dist/.version_switch 标记，下次启动 apply_pending_switch() 完成替换。
    返回 (ok, 人话说明)。
    """
    tgt = _dist_exe()
    try:
        shutil.copy2(src_exe, tgt)
        return True, "exe 已替换，重启后生效"
    except PermissionError:
        try:
            os.makedirs(os.path.dirname(tgt), exist_ok=True)
            shutil.copy2(src_exe, tgt + ".next")
            with open(os.path.join(os.path.dirname(tgt), ".version_switch"),
                      "w", encoding="utf-8") as f:
                json.dump({"version": str(version_note or "")}, f)
            return True, "exe 被运行中进程占用，下次启动时自动替换并生效"
        except Exception as e:   # noqa: BLE001
            return False, str(e)


def apply_pending_switch():
    """Called at app startup: finish a staged exe swap (running exe had locked the file).
    Returns True when a pending switch was applied.

    v1.0.680（改名）：.next 文件名跟着 exe 名走。改名过渡期可能残留**旧名**的
    .next（老版排队切换时写的）——新名找不到时要回退查旧名，否则那次排队的
    切换会被静默丢弃（marker 被删、exe 没换 → 用户以为回滚失败了）。
    """
    marker = os.path.join(_app_root(), "dist", ".version_switch")
    if not os.path.isfile(marker):
        return False
    try:
        from core.branding import ALL_EXE_NAMES, EXE_NAME   # v1.0.691：两代旧名 .next 都要认
        _base_dir = os.path.dirname(_dist_exe())
        _cands = [_dist_exe() + ".next"]
        for _lname in ALL_EXE_NAMES:
            if _lname == EXE_NAME:
                continue
            _legacy = os.path.join(_base_dir, _lname + ".next")
            if _legacy not in _cands:
                _cands.append(_legacy)
        for nxt in _cands:
            if os.path.isfile(nxt):
                shutil.copy2(nxt, _dist_exe())
                os.remove(nxt)
                break
        os.remove(marker)
        try:
            from core_utils import log_event
            log_event("[version-store] \u5df2\u5b8c\u6210\u4e0a\u6b21\u6392\u961f\u7684\u7248\u672c\u5207\u6362\uff08exe \u5df2\u66ff\u6362\uff09")
        except Exception:  # noqa: BLE001
            pass
        return True
    except Exception:  # noqa: BLE001
        return False
