# -*- coding: utf-8 -*-
"""tools/publish_github.py — 公共 GitHub 镜像一键构建器（开发期工具，不进 exe）。

流程（每步独立输出；门禁红则中止，不产出可发布物）：
  1) 导出：`git ls-files`（tracked 文件 = 源码集；产物库/build/dist/日志
     均被 .gitignore 排除，天然不进镜像）→ 待发布版本/（Fisheep 主目录一等次级目录）
  2) 脱敏：MASK_RULES 模式替换（服务商名/公司名/模型样例名/内部测试 IP，
     见规则表；全部是代码注释或测试样例里的字面量，替换不影响逻辑）
  3) 公共资产：publish/README.md 替换内部 README（内部 README 是工程文档
     + 逐版条目，不适合公开）；publish/CHANGELOG.md → CHANGELOG.md；
     LICENSE 拷根
  4) 门禁：GATE_PATTERNS 扫镜像全树（命中=红）+ 敏感文件类型
     （.log/.rar/.zip/.pyc/.exe 等）+ 扩展名注册表默认拒绝
     （v1.0.801：未登记的扩展名/无扩展名文件=红；.svg/.ps1 已登记为文本）
  5) init：镜像内 git init + 单次提交——公共历史从首个公开版 orphan 开始，
     内部版本时间线不公开（内部历史已核实干净，但内部工程 commit 文案
     不适合公开）
  6) 报告：打印推送命令。**公开发布是外部可见动作——脚本只备好仓库，
     不推送**；确认后再手动 push（或加 --push，需用户当场确认）。

用法：
  python tools/publish_github.py           # 建镜像 + 脱敏 + 门禁 + 本地提交
  python tools/publish_github.py --push    # 额外推送到已配好的 origin
  python tools/publish_github.py --rebuild # 静默原子重建（build.py 收尾自动调用）
  python tools/publish_github.py --scan-only # 只跑 导出→脱敏→门禁扫描（CI 脱敏门禁 job 用）：
                                             # staging 落临时目录，不 init 仓库、不碰现有镜像、不推送
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# build.py 收尾用 subprocess 直接跑本脚本（sys.path[0] = tools/，不含仓库根）。
# v1.0.756 的 rebuild_mirror 会 `from buildlib.release import write_release_metadata`，
# 没有这行就会 "No module named 'buildlib'" → 门禁未过、镜像静默保留上一版。
# 行为锁：tests/contract/test_publish_github_path.py
if BASE not in sys.path:
    sys.path.insert(0, BASE)
# 两级目录布局（v1.0.754 起）：Fisheep 主目录下「本地开发版本/」= 仓库根（BASE），
# 「待发布版本/」= 自动生成的脱敏镜像（勿手改、勿当修改源）——镜像在仓库根的
# **父级目录**（主目录一等次级目录，与源码平级），export 仍按仓库根扁平导出。
MIRROR_DIR = os.path.join(os.path.dirname(BASE), "待发布版本")

# 敏感字面量表 + 脱敏/门禁模式（MASK_RULES / GATE_PATTERNS）已收进
# buildlib/mask_gate（单一事实源）：既被本脚本 apply_mask/gate_scan 用，也被
# buildlib/public_exe 的 exe 级门禁（下钻 PYZ 冻结代码）用，两处共用一份防漂移。
# tools/ 是开发期目录（打包门禁禁止 buildlib import 它），故实现放 buildlib、
# 本壳 re-export（tools→buildlib 方向允许）。敏感词仍运行时拼装（见 mask_gate）。
from buildlib.mask_gate import MASK_RULES, GATE_PATTERNS   # noqa: E402
from buildlib.gate_scope import _unquote_git_path   # noqa: E402（git C 引用路径解码，P2-9 同源复用）

# 镜像里不允许出现的文件类型（构建日志/打包物/二进制/缓存）
GATE_EXTS = (".log", ".rar", ".zip", ".pyc", ".tar", ".7z", ".exe")

# v1.0.801（门禁补强）：.svg（XML 文本，图标里可藏字面量）与 .ps1（PowerShell
# 脚本，可藏凭据/命令）按文本对待——脱敏 + 门禁扫描全覆盖。此前两者都不在
# TEXT_EXTS，gate_scan 里 `ext not in TEXT_EXTS: continue` 静默放行=泄密漏洞。
TEXT_EXTS = (".py", ".js", ".md", ".html", ".css", ".txt", ".json",
             ".ini", ".cfg", ".spec", ".yml", ".yaml", ".svg", ".ps1")

# v1.0.803（盲区显式化）：内部审查/规划/历史类文档**有意不进公开镜像**。
# 此前它们（15 个中文文件名的 docs/*.md + 1 个测试残留 jsonl）是因为
# quotepath C-引号 + isfile 判假被**静默吞掉**才没进镜像的——机制是 bug，
# 结果碰巧是保护。现在把「不公开」变成显式决定：排除表条目每次构建打印可见；
# 未来新增的非 ASCII tracked 文件若既不在排除表也未登记 → 会**正常进镜像**
# （拍板语义：默认公开，不想公开的必须进这张表）。
# 行为锁：tests/contract/test_gate_scope_git_quote.py::TestExportTreeQuote。
PUBLISH_EXCLUDE = frozenset({
    "docs/agent_loop_拆分方案.md",
    "docs/archive/重构计划.md",
    "docs/代码优化建议报告_v1.0.561.md",
    "docs/优化审查_2026-11-09.md",
    "docs/优化审查_2026-11-09_处理结果.md",
    "docs/优化审查_v1.0.613.md",
    "docs/优化审查_v1.0.615.md",
    "docs/优化审查_v1.0.618.md",
    "docs/优化审查_v1.0.625.md",
    "docs/优化审查_v1.0.631.md",
    "docs/优化审查_v1.0.666.md",
    "docs/版本历史.md",
    "docs/电脑操控方案.md",
    "docs/评审改进意见_字面补做验收.md",
    "docs/踩坑经验库.md",
})

# v1.0.801（门禁补强，默认拒绝）：扩展名注册表闭包——
# 已知良性二进制资产（图标/图片）：登记放行，不尝试文本扫描、也不拦。
# 新出现的二进制类型（.dll/.bin/.wasm 等）一律门禁红 → 人工裁决 → 登记。
GATE_BIN_EXTS = (".png", ".ico")
# 无扩展名文件放行白名单（basename 精确匹配、大小写不敏感）：项目根 dotfile
# 与公开许可证。其余无扩展名文件 = 未登记 → 红。
GATE_NO_EXT_ALLOW = frozenset({".gitignore", "license"})


def _git(*args, base=None):
    """项目根上的 git；返回 stdout 或 None（失败/不可用）。"""
    try:
        r = subprocess.run(["git", "-C", base or BASE] + list(args),
                           capture_output=True, timeout=120)
    except Exception as e:  # noqa: BLE001（git 不可用 → 明确报错中止）
        print(f"[publish] ❌ git {args[0] if args else ''} 执行失败：{e}")
        return None
    if r.returncode != 0:
        print(f"[publish] ❌ git {' '.join(args)} 返回非零：")
        print((r.stderr or b"").decode("utf-8", "replace")[:500])
        return None
    return (r.stdout or b"").decode("utf-8", "replace")


def export_tree(base=None, mirror_dir=None):
    """1) 把 tracked 文件导出到镜像（内部 README 不进公共版，由公共版替换）。

    v1.0.803（盲区根除）：`git ls-files` 对非 ASCII 文件名默认输出 C 风格引用
    （`"docs/\\346\\226\\207..."`），旧实现拿引用串直接拼路径 → isfile 恒假 →
    15 个中文文件名的内部文档被**静默吞掉**（与 v1.0.800 P2-9 修 gate_scope 的
    同款病灶，那边修了这边漏）。现复用 gate_scope._unquote_git_path 解码到真路径。
    显式排除走 PUBLISH_EXCLUDE（排除条目构建日志可见）；解码后磁盘上仍不存在的
    tracked 文件打警告（不再静默 continue）。
    """
    base = base or BASE
    mirror_dir = mirror_dir or MIRROR_DIR
    out = _git("ls-files", base=base)
    if out is None:
        raise SystemExit("[publish] git ls-files 失败——中止")
    if os.path.isdir(mirror_dir):
        shutil.rmtree(mirror_dir)
    os.makedirs(mirror_dir)
    n = 0
    excluded = []
    missing = []
    for line in out.splitlines():
        rel = _unquote_git_path(line.strip())
        if not rel or rel == "README.md":
            continue
        if rel in PUBLISH_EXCLUDE:
            excluded.append(rel)
            continue
        src = os.path.join(base, rel)
        if not os.path.isfile(src):
            missing.append(rel)
            continue
        dst = os.path.join(mirror_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        n += 1
    if excluded:
        print(f"[publish] 显式排除 {len(excluded)} 个内部文档（PUBLISH_EXCLUDE，不进公开镜像）：")
        for rel in excluded:
            print(f"  - {rel}")
    for rel in missing:
        print(f"[publish] ⚠️ tracked 文件在磁盘上不存在（已跳过，请核对 git 状态）：{rel}")
    print(f"[publish] 导出 {n} 个 tracked 文件 → {mirror_dir}")
    return n


def _mask_text(text):
    """对单份文本应用全部脱敏规则。返回 (新文本, [(模式, 命中数)])。"""
    hits = []
    for pat, rep in MASK_RULES:
        text, n = pat.subn(rep, text)
        if n:
            hits.append((pat.pattern, n))
    return text, hits


def apply_mask(mirror_dir=None):
    """2) 镜像内文本文件就地脱敏（二进制原样不动）。返回改动文件数。"""
    mirror_dir = mirror_dir or MIRROR_DIR
    files = 0
    total = {}
    for root, _dirs, names in os.walk(mirror_dir):
        for fn in names:
            if not fn.endswith(TEXT_EXTS):
                continue
            p = os.path.join(root, fn)
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read()
            new, hits = _mask_text(text)
            if new == text:
                continue
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(new)
            files += 1
            for pat, n in hits:
                total[pat] = total.get(pat, 0) + n
    print(f"[publish] 脱敏 {files} 个文件：")
    for pat in sorted(total):
        print(f"  {pat}: {total[pat]} 处")
    return files


def install_public_assets(base=None, mirror_dir=None):
    """3) 公共资产就位：README / CHANGELOG / LICENSE。缺任一即中止。"""
    base = base or BASE
    mirror_dir = mirror_dir or MIRROR_DIR
    public_dir = os.path.join(base, "publish")
    for name in ("README.md", "CHANGELOG.md"):
        src = os.path.join(public_dir, name)
        if not os.path.isfile(src):
            raise SystemExit(f"[publish] ❌ 缺公共资产：{src}")
        shutil.copy2(src, os.path.join(mirror_dir, name))
    lic = os.path.join(base, "LICENSE")
    if not os.path.isfile(lic):
        raise SystemExit("[publish] ❌ 缺 LICENSE（项目根）")
    shutil.copy2(lic, os.path.join(mirror_dir, "LICENSE"))
    print("[publish] 公共资产就位：README.md / CHANGELOG.md / LICENSE")


def gate_scan(mirror_dir=None):
    """4) 门禁：扫镜像全树的敏感模式 + 敏感文件类型。返回问题清单（空=过）。

    v1.0.801（门禁补强，默认拒绝）：
      · `.git` 剪枝——镜像自身的 git 内部（hooks/*.sample、refs/tags/vX.Y.Z、
        无扩展名对象 blob）是构建副产物不是发布内容；不剪会永久红且误导排查
        （旧实现在这些文件上靠「未登记扩展名跳过」侥幸不红，fail-closed 后必须显式剪）。
      · 未登记扩展名（不在 TEXT_EXTS / GATE_EXTS / GATE_BIN_EXTS，且无扩展名
        也不在 GATE_NO_EXT_ALLOW）→ 问题。此前这类文件**既不脱敏也不扫描**
        静默进镜像（.svg/.ps1/.env 类漏洞）；现在新类型 = 先红、人工裁决再登记。
    """
    mirror_dir = mirror_dir or MIRROR_DIR
    problems = []
    for root, dirs, names in os.walk(mirror_dir):
        dirs[:] = [d for d in dirs if d != ".git"]
        for fn in names:
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, mirror_dir).replace(os.sep, "/")
            ext = os.path.splitext(fn)[1].lower()
            if ext in GATE_EXTS:
                problems.append(f"敏感文件类型：{rel}")
                continue
            if ext in GATE_BIN_EXTS:
                continue
            if ext == "" and fn.lower() in GATE_NO_EXT_ALLOW:
                continue
            if ext not in TEXT_EXTS:
                problems.append(f"未登记扩展名（默认拒绝）：{rel}")
                continue
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError as e:
                problems.append(f"文件不可读：{rel}（{e}）")
                continue
            for label, pat in GATE_PATTERNS:
                if pat.search(text):
                    problems.append(f"{label} 残留：{rel}")
    return problems


def _current_version(base=None):
    # v1.0.800（P1-14）：版本号格式校验走 core.versioning.parse（单一事实源）——
    # 合法 X.Y.Z 才回版本串，否则按旧口径落 "dev"（取值只用于公共仓初始提交
    # 文案，"dev" 兜底口径不变）。
    from core import versioning as _cv
    try:
        with open(os.path.join(base or BASE, "version.py"), encoding="utf-8") as f:
            m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', f.read())
        if not m:
            return "dev"
        _cv.parse(m.group(1))
        return m.group(1)
    except (OSError, ValueError):
        return "dev"


def init_repo(base=None, mirror_dir=None):
    """5) 镜像内 orphan 历史：git init + 单次提交（内部时间线不公开）。

    身份继承自主仓 local config（用户 GitHub noreply 邮箱，公开安全）——
    新镜像仓库是空白 repo，不继承主仓 local config，不显式传身份会 commit 失败。
    """
    base = base or BASE
    mirror_dir = mirror_dir or MIRROR_DIR
    env = dict(os.environ)
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    env.pop("GIT_INDEX_FILE", None)

    identity = []
    for key in ("user.name", "user.email"):
        val = _git("config", "--get", key, base=base)
        if val and val.strip():
            identity += ["-c", f"{key}={val.strip()}"]

    def mgit(*args):
        r = subprocess.run(["git", "-C", mirror_dir] + list(args),
                           capture_output=True, env=env, timeout=300)
        if r.returncode != 0:
            raise SystemExit("[publish] ❌ git %s 失败：%s"
                             % (args[0],
                                (r.stderr or b"").decode("utf-8", "replace")[:300]))

    mgit("init", "-b", "main")
    mgit("add", "-A")
    mgit(*identity, "commit", "-m",
         f"Initial public release v{_current_version(base)}"
         f"（脱敏 + 公共 README/CHANGELOG）")
    print("[publish] 公共仓库已 init：main 分支单次提交（orphan 历史）")


def _stale_variants(mirror_dir):
    """"<镜像名>_stale*" 暂存位全集（含带时间戳的）——按前缀 glob，
    避免上轮时间戳残留永久泄漏（749 版只清原名，时间戳变体无人收）。"""
    root = os.path.dirname(mirror_dir) or "."
    prefix = os.path.basename(mirror_dir) + "_stale"
    if not os.path.isdir(root):
        return []
    return [os.path.join(root, d) for d in sorted(os.listdir(root))
            if d.startswith(prefix) and os.path.isdir(os.path.join(root, d))]


def _robust_rmtree(path, retries=5, delay=1.0):
    """rmtree 抗锁版：旧镜像 .git 对象常带只读位、且构建收尾时瞬时被 Windows 锁
    （WinError 5 拒绝访问）。`rmtree(ignore_errors=True)` 对锁会**静默放弃**——正是
    _stale 残骸每 build 攒一个的根因。这里每轮先递归清只读位再 rmtree；整目录仍删
    不掉（被锁）则延时重试（锁多为瞬时，数秒即释放）。返回删除后目录是否已不存在
    （True=清干净）。全程用 contextlib.suppress 兜错，不新增裸 except-pass（棘轮口径）。"""
    import stat
    from contextlib import suppress

    def _clear_readonly():
        for dirpath, dirnames, filenames in os.walk(path):
            for name in filenames + dirnames:
                with suppress(OSError):
                    os.chmod(os.path.join(dirpath, name), stat.S_IWRITE)

    for _ in range(retries):
        _clear_readonly()
        with suppress(OSError):
            shutil.rmtree(path)
        if not os.path.isdir(path):
            return True
        time.sleep(delay)
    return not os.path.isdir(path)


def _swap_mirror(stage_dir, mirror_dir):
    """原子换入：旧镜像 rename 走（不逐文件删——构建收尾时旧 .git 的对象文件
    可能正被实时扫描锁住，rmtree 会 WinError 5；rename 只动目录项，无锁）。
    旧镜像挪到 _stale 暂存位再 _robust_rmtree 清（清只读 + 延时重试，锁多为瞬时
    数秒即释放）；真清不掉才留到下一轮重建清——下一轮清「所有变体」（含时间戳）
    同样走 _robust_rmtree 重试，最终自愈。"""
    for old in _stale_variants(mirror_dir):  # 上一轮残留（含时间戳）：先清
        _robust_rmtree(old)
    stale = mirror_dir + "_stale"
    if os.path.isdir(mirror_dir):
        if stale in _stale_variants(mirror_dir):  # 仍被锁没清掉 → 换带时间戳的名字
            stale += "_" + time.strftime("%Y%m%d_%H%M%S")
        os.replace(mirror_dir, stale)
    os.replace(stage_dir, mirror_dir)
    for still in _stale_variants(mirror_dir):
        _robust_rmtree(still)  # 清只读 + 重试；真清不掉留残留，下轮清（不影响镜像）


def changelog_drift(base=None, mirror_dir=None):
    """v1.0.800（P2-10）：CHANGELOG 一致性检查——镜像 CHANGELOG.md 必须与
    publish/CHANGELOG.md 源逐字节一致（镜像是生成物，源是唯一事实源）。

    返回：0=一致；>0=漂移行数（已打印 ⚠️——源改过之后没再跑构建，或镜像被手改，
    公共镜像落后于源）；None=无可比对象（源或镜像缺失，不拦：这是**一致性报告**
    不是门禁，缺镜像只是"还没发布过"）。发布流程开头调用：漂移先报告，随后
    的导出/重建/原子换入会自动修复——P2-10 之前这个滞后是**静默**的，公共
    镜像可以无限期落后于源而无任何日志可见。"""
    base = base or BASE
    mirror_dir = mirror_dir or MIRROR_DIR
    src = os.path.join(base, "publish", "CHANGELOG.md")
    dst = os.path.join(mirror_dir, "CHANGELOG.md")
    if not (os.path.isfile(src) and os.path.isfile(dst)):
        return None
    with open(src, encoding="utf-8") as f:
        src_text = f.read()
    with open(dst, encoding="utf-8") as f:
        dst_text = f.read()
    if src_text == dst_text:
        print("[publish] CHANGELOG 一致性：镜像与 publish/ 源一致")
        return 0
    import difflib
    drift = [l for l in difflib.unified_diff(
        dst_text.splitlines(), src_text.splitlines(), lineterm="")
        if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))]
    print(f"[publish] ⚠️ CHANGELOG 漂移：镜像 {len(dst_text.splitlines())} 行 vs "
          f"源 {len(src_text.splitlines())} 行（{len(drift)} 行漂移）——公共镜像"
          "落后于 publish/ 源（源改过后未再构建，或镜像被手改）；本次流程将重建"
          "镜像修复，修复前推送出去的公共版是旧口径。")
    return len(drift)


def rebuild_mirror(stage_dir=None, mirror_dir=None, base=None):
    """原子重建镜像（v1.0.748：build.py 收尾自动调用，保证「每次发版都过脱敏门禁」）。

    staging 目录构建 → 门禁红：删 staging、**保留旧镜像**（公共镜像必须恒处
    门禁通过态，宁可旧不可脏）；门禁绿：orphan 提交后原子换入。返回 0/1，
    绝不抛到调用方（构建不因镜像失败而红）。
    """
    mirror_dir = mirror_dir or MIRROR_DIR
    stage_dir = stage_dir or MIRROR_DIR + "_new"
    base = base or BASE
    try:
        # v1.0.800（P2-10）：旧镜像 CHANGELOG 漂移先报告（只警告——随后的
        # 原子换入会自动修复，但「公共镜像落后于源」必须留在构建日志里可见）。
        changelog_drift(base=base, mirror_dir=mirror_dir)
        export_tree(base=base, mirror_dir=stage_dir)
        apply_mask(mirror_dir=stage_dir)
        install_public_assets(base=base, mirror_dir=stage_dir)
        # v1.0.756（评审 P2-1 字面补做）：发布元数据自动化——构建号 / 镜像指纹 /
        # 公共 README 版本标记在门禁扫描前幂等写入，保证镜像恒对应本次构建号。
        from buildlib.release import write_release_metadata
        if write_release_metadata(stage_dir, base=base) != 0:
            shutil.rmtree(stage_dir, ignore_errors=True)
            print("[publish] rebuild：发布元数据写入失败——镜像不更新（保留上一版）")
            return 1
        problems = gate_scan(stage_dir)
        if problems:
            shutil.rmtree(stage_dir, ignore_errors=True)
            print(f"[publish] ❌ rebuild：门禁未过（{len(problems)} 项）"
                  f"——镜像不更新（保留上一版），修复后重跑：")
            for x in problems[:10]:
                print("  " + x)
            return 1
        n_files = sum(len(fs) for _r, _d, fs in os.walk(stage_dir))
        init_repo(base=base, mirror_dir=stage_dir)
        _swap_mirror(stage_dir, mirror_dir)
        print(f"[publish] ✅ rebuild：门禁通过（{n_files} 文件），镜像已原子换入")
        return 0
    except Exception as e:  # noqa: BLE001（镜像失败不阻塞构建，只告警）
        shutil.rmtree(stage_dir, ignore_errors=True)
        print(f"[publish] ⚠️ rebuild 失败（{e}）——镜像不更新（保留上一版）")
        return 1


def scan_only(base=None):
    """v1.0.799（P1-11 补 CI 覆盖）：只跑 导出→脱敏→公共资产→门禁扫描，只报不建。

    与 rebuild_mirror 共用 1)–4) 步，但 staging 落在**临时目录**：不 init_repo、
    不 _swap_mirror、不 push——现有镜像与主仓零改动，纯查「现在发布会不会门禁红」。
    CI 的 publish-gate job 用它把「发布前脱敏门禁」搬到云端（门禁红=当前树若
    发布会泄密 → 拦截）。返回 0=过 / 1=门禁红；临时目录退出前必清。"""
    import tempfile
    base = base or BASE
    tmp_root = tempfile.mkdtemp(prefix="fisheep_scanonly_")
    stage_dir = os.path.join(tmp_root, "mirror")
    try:
        export_tree(base=base, mirror_dir=stage_dir)
        apply_mask(mirror_dir=stage_dir)
        install_public_assets(base=base, mirror_dir=stage_dir)
        problems = gate_scan(stage_dir)
        if problems:
            print(f"[publish] ❌ scan-only：门禁红（{len(problems)} 项）——"
                  "当前树若发布会泄密（CI 拦截；现有镜像不动）：")
            for x in problems[:10]:
                print("  " + x)
            return 1
        n_files = sum(len(fs) for _r, _d, fs in os.walk(stage_dir))
        print(f"[publish] ✅ scan-only：门禁通过（{n_files} 文件 × "
              f"{len(GATE_PATTERNS)} 类敏感模式零命中；未换入、未推送）")
        return 0
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def main():
    p = argparse.ArgumentParser(
        description="公共 GitHub 镜像构建器（脱敏 + 门禁 + orphan 历史）")
    p.add_argument("--push", action="store_true",
                   help="额外推送到 origin（外部可见动作，须已配好 remote）")
    p.add_argument("--rebuild", action="store_true",
                   help="静默原子重建（build.py 收尾调用；门禁红则保留旧镜像）")
    p.add_argument("--scan-only", action="store_true",
                   help="只跑 导出→脱敏→门禁扫描（staging 落临时目录；不 init、"
                        "不碰现有镜像、不推送）——CI 脱敏门禁 job 用")
    args = p.parse_args()

    if args.scan_only:
        return scan_only()
    if args.rebuild:
        return rebuild_mirror()

    # v1.0.800（P2-10）：同 rebuild——旧镜像漂移先报告，随后导出重建自动修复。
    changelog_drift()
    export_tree()
    apply_mask()
    install_public_assets()
    problems = gate_scan()
    if problems:
        print(f"[publish] ❌ 门禁未过（{len(problems)} 项，修复后重跑）：")
        for x in problems:
            print("  " + x)
        return 1
    n_files = sum(len(fs) for _r, _d, fs in os.walk(MIRROR_DIR))
    print(f"[publish] ✅ 门禁通过（{n_files} 文件 × {len(GATE_PATTERNS)} 类敏感模式"
          f" + {len(GATE_EXTS)} 类文件类型，零命中）")
    init_repo()
    if args.push:
        subprocess.run(["git", "-C", MIRROR_DIR, "push", "-u", "origin", "main"],
                       check=False)
    else:
        print("[publish] 镜像就绪。发布是外部可见动作——确认后手动推送：")
        print(f"  cd {MIRROR_DIR}")
        print("  git remote add origin git@github.com:<用户>/<仓库>.git")
        print("  git push -u origin main")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
