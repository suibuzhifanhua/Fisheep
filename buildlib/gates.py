# -*- coding: utf-8 -*-
"""buildlib.gates — 打包门禁与棘轮（自 build.py 逐字迁入，v1.0.65x 拆分）。

check_* 的实现在这里；main() 里的 `_run_gate(...)` 调用行是接线锁
（tests/contract/test_build_guard.py），调用点保持在 build.py 的 main() 中。
"""
import io
import os
import re
import subprocess
import sys

from buildlib.env import BASE
from buildlib.scope import skip_dirs as _scope_skip_dirs

# 打包门禁的扫描范围：与 README「标准验证栈」第 1 步 py_compile 的清单一致，
# 外加 build.py/tools（v1.0.632 B8：门禁脚本自己也在闸门里——它坏了表现为"闸门静默放行"，
# 比被检查的代码坏更难发现）
_LINT_TARGETS = [
    "backend.py", "core_utils.py", "llm_client.py", "security_ops.py",
    "build.py", "buildlib", "tools",
    "core", "services", "desktop", "routes", "agent", "agent_tools", "bridge",
]
# v1.0.647：顶层散件归位进子包（security.py→core/secrets.py、model_bench.py 与
# usage_stats.py→services/、skill_hub_data.py 与 skill_versions.py→agent_tools/），
# 子包目录本身已在扫描范围里，单独条目随之撤销。

# v1.0.632（B8）：硬拦截的"静态噪声"类别（按 pyflakes 的英文原文匹配，它没有输出码字段）
_NOISE_KEYS = ("is assigned to but never used",        # F841 死赋值
               "redefinition of unused",               # F811 同名被重复定义/重复 import
               "f-string is missing placeholders")     # F541 插值已被删空的 f-string

# v1.0.800（P2-11b）：F401 未用-import 棘轮基线（pyflakes 4.0.0 当日实测，
# 扫描范围 = _LINT_TARGETS，含 buildlib/tools）。报告 P2-11b 建议把 200+ 条 F401
# 纳入棘轮：其余提示（F5xx 等）仍软提醒（含刻意 re-export，升硬拦截只会逼 noqa），
# F401 单独立基线——只许降不许升（与巨型函数 / 裸 except-pass 同语义）：涨了红，
# 降了提示下调基线。
# v1.0.803：227→197——清理 30 条真死 import（28 条整行删 + 95 条从名单中移除后，
# 对 re-export 链误删做了运行时验证回退：bridge/windows.py、bridge/__init__.py、
# agent_tools/__init__.py、core_utils.py 是**命名空间聚合壳**（全部 import 都是
# 对外转发，pyflakes 单文件视角必然误报 F401），整文件回退；agent/loop.py、
# bridge/read.py 的 re-export 名单同样恢复）。
# 剩余 197 条构成：~104 条带 # noqa 的有意保留 + ~93 条聚合壳/转发 re-export
# （pyflakes 不认 noqa、壳文件不可删——F401 的地板就在这里）。
# 历史教训三连：v1.0.655/661 干过同款清理、两次因「测试经壳别名打桩」回滚——
# 本轮同样靠全量回归兜底抓出 cu.threading。动壳文件前先读 core_utils.py 文档头。
F401_BASELINE = 197
F401_BASELINE_CEILING = 197   # 上界只许跟随下调，不得高于基线


def check_undefined_names():
    """v1.0.588 打包门禁（硬拦截）：pyflakes F821「未定义名」检查。

    背景：历次模块拆分（v1.0.402 拆 core_utils、v1.0.523-7 拆 loop.py）都有把
    「符号留在原模块、调用方漏改 import」的情况带进主干，而这些 NameError 恰好
    都落在 try/except Exception 里，于是被吞成"功能静默失效"而非报错。实测一次性
    扫出 7 处：批量上下文精简永久空转（loop_ops KEEP_LEADING_MSGS）、带 schema 的
    模板运行必 500（json_utils _ensure_jsonschema）、气泡编辑必 500
    （conversations content）、模型导入成功后返回 500（b_models models/jid）、
    关闭自绘对话框缺「下次不再提示」复选框（close_guard BS_AUTOCHECKBOX/log_event）、
    不可写目录启动崩（config _fallback_dir）、wb._log 必抛（bridge cdp_client）。
    docs/代码优化建议报告_v1.0.561.md 结论"无致命/高危问题"正是漏了这一类。
    F821 没有合法的"以后再说"——命中即中止打包。其他 pyflakes 类别（F401 未用
    import 等）只汇总计数作软提醒，不参与拦截。"""
    here = BASE
    pyflakes_out = None
    _rc = None
    try:
        r = subprocess.run([sys.executable, "-m", "pyflakes"] + _LINT_TARGETS,
                           capture_output=True, cwd=here, timeout=300)
        _rc = r.returncode
        pyflakes_out = (r.stdout or b"").decode("utf-8", "replace") + \
                       (r.stderr or b"").decode("utf-8", "replace")
    except FileNotFoundError:
        pyflakes_out = None
    except Exception as e:  # noqa: BLE001
        print(f"[build] ❌ pyflakes 执行失败：{e}——未定义名门禁无法工作，按 fail-closed 中止打包")
        return -1
    # v1.0.626：这里原来是 `return 0`（=通过）。pyflakes 没装/自身崩掉时，"门禁没跑"
    # 被记成"门禁通过"，正是本项目反复踩的那类空闸门——换机器或 venv 缺包时，历史 7 类
    # NameError 静默失效这一整类回归会一路绿灯进正式包。
    # pyflakes 正常工作时 returncode 只会是 0（干净）或 1（有 finding）；其余都是异常。
    if pyflakes_out is None or _rc not in (0, 1):
        print("[build] ❌ pyflakes 没能正常执行（未安装或自身异常，returncode=%s）——"
              "F821 硬门禁无法工作，按 fail-closed 中止打包。"
              "先装好开发依赖：python -m pip install -r requirements-dev.txt" % _rc)
        return -1
    f821 = [ln for ln in pyflakes_out.splitlines() if "undefined name" in ln]
    other = [ln for ln in pyflakes_out.splitlines() if ln.strip() and ln not in f821]
    if f821:
        print("[check] ❌ 发现未定义名（F821）——这些调用会抛 NameError，"
              "若落在 except Exception 内则表现为功能静默失效：")
        for ln in f821:
            print(f"[check]   {ln}")
        print("[build] ❌ 未定义名门禁未通过——已中止打包（补齐 import 或修正符号后重试）")
        return len(f821)
    # v1.0.632（B8）：三类"静态噪声"从今也硬拦截。它们本身不报错，但每一条都指向
    # 一段**已经不成立的代码**：f-string 没有占位符（说明插值被删过、文案与变量脱钩）、
    # 重复定义/重复 import（后一份遮蔽前一份，测试 patch 前一份就失效）、
    # 赋值后从不使用（要么是真死代码，要么是"本来该用却忘了用"的逻辑漏写——
    # 本项目已实测过多次后者：判据算出来了却没进判定）。
    # 这一类原先只汇总计数不拦截，结果 6 个月里攒到 24 条没人回头看。
    noise = [ln for ln in other if any(k in ln for k in _NOISE_KEYS)]
    if noise:
        print(f"[check] ❌ 静态噪声 {len(noise)} 条（未用赋值 / 重复定义 / 无占位符 f-string）：")
        for ln in noise:
            print(f"[check]   {ln}")
        print("[build] ❌ 已中止打包——删掉这份不再成立的代码，或把该用的值用起来")
        return len(noise)
    rest = [ln for ln in other if ln not in noise]
    # v1.0.800（P2-11b）：F401 未用-import 棘轮（只许降不许升）——涨了中止打包
    # （新代码又在堆未用 import），降了提示把 F401_BASELINE 下调。
    f401 = [ln for ln in rest if "imported but unused" in ln]
    if F401_BASELINE > F401_BASELINE_CEILING:
        print("[check] ❌ F401 基线 %d > 上界 %d——棘轮被抬高。"
              "只许下调基线（删掉未用 import），不许上调。"
              % (F401_BASELINE, F401_BASELINE_CEILING))
        return 1
    if len(f401) > F401_BASELINE:
        print("[check] ❌ F401 未用 import 从 %d 条涨到 %d 条——棘轮不认「这次例外」："
              % (F401_BASELINE, len(f401)))
        for ln in f401[:12]:
            print("[check]   " + ln)
        if len(f401) > 12:
            print("[check]   …其余 %d 条" % (len(f401) - 12))
        print("[build] ❌ 已中止打包。删掉新增的未用 import（或把该用的值用起来），"
              "或先清理旧的一批再把 F401_BASELINE 下调——基线只许往下改。")
        return len(f401) - F401_BASELINE
    if len(f401) < F401_BASELINE:
        print("[check] F401 未用 import %d 条（基线 %d）✓ ——已减少 %d 条，"
              "建议把 F401_BASELINE 下调到 %d"
              % (len(f401), F401_BASELINE, F401_BASELINE - len(f401), len(f401)))
    other_soft = [ln for ln in rest if ln not in f401]
    print(f"[check] 未定义名（F821）：0 ✓   静态噪声：0 ✓   "
          f"F401 未用 import：{len(f401)} 条（基线 {F401_BASELINE}）   "
          f"其他 pyflakes 提示：{len(other_soft)} 条（不拦截）")
    return 0


# 开发期目录：被 _SPEC_SCAN_PKGS 排除、且多数没有 __init__.py，冻结包里根本不存在
_DEV_ONLY_ROOTS = ("tools", "tests", "docs", "js", "css")


def _iter_lint_files():
    """把 _LINT_TARGETS 展开成具体 .py 文件（目录跳过 __pycache__）。

    几条 AST 门禁共用这一个展开口径：以前每条各写一遍 walk，加一个扫描目录要改多处，
    漏掉的那条就成了"看起来有、实际不扫"的空闸门。"""
    for tgt in _LINT_TARGETS:
        p = os.path.join(BASE, tgt)
        if os.path.isdir(p):
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = [d for d in dirnames if d != "__pycache__"]
                for f in filenames:
                    if f.endswith(".py"):
                        yield os.path.join(dirpath, f)
        elif os.path.isfile(p):
            yield p


def check_dev_only_imports(files=None):
    """打包门禁（硬拦截，v1.0.619）：生产代码不许 import 开发期目录。

    起因：services/self_repair.py 的前端补丁验证写的是 `from tools.check_frontend import
    check_js_file`。build 的 hiddenimports 扫描显式跳过 tools/，冻结包里这句必抛
    ModuleNotFoundError，而它外面套着 `except Exception` → 被翻译成
    「JS 语法校验失败：No module named 'tools'」——正式包永远修不了前端，日志还把结论
    指向 JS 语法。`--smoke` 也拦不住：它只导入**包里实际存在**的模块，缺的模块不在清单里。
    所以这一类只能在打包前按 import 语句静态判，命中即中止。返回违规条数。

    v1.0.800（P2-11a）：files 可注入（与 scan_giant_functions 同一注入口径）——
    行为锁用「一个引用 tools/ 的假生产文件」断言必红，不必动真实源码树；
    None 时按 _LINT_TARGETS 展开（buildlib/tools 均在内——报告称「漏 buildlib」
    对当前代码不成立，测试锁住这一事实防再退）。"""
    import ast as _ast
    here = BASE
    hits = []
    for fp in (list(_iter_lint_files()) if files is None else files):
        try:
            tree = _ast.parse(io.open(fp, encoding="utf-8").read())
        except Exception:  # noqa: BLE001
            continue       # 语法错误由 pyflakes/py_compile 门禁负责，这里不重复报
        for node in _ast.walk(tree):
            roots = []
            if isinstance(node, _ast.Import):
                roots = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, _ast.ImportFrom) and not node.level and node.module:
                roots = [node.module.split(".")[0]]
            for r in roots:
                if r in _DEV_ONLY_ROOTS:
                    hits.append("%s:%d → %s" % (os.path.relpath(fp, here),
                                                node.lineno, r))
    if hits:
        print(f"[check] ❌ 生产代码引用了开发期目录（包里没有，运行期静默失效）{len(hits)} 处：")
        for h in hits[:20]:
            print("[check]   " + h)
        print("[build] ❌ 开发期目录引用门禁未通过——已中止打包（把实现移进随包发布的包，"
              "如 core/，再让 tools/ 里的脚本做壳 re-export）")
        return len(hits)
    print("[check] 开发期目录引用：0 ✓")
    return 0


# v1.0.632（B9）：巨型函数棘轮。不是" cleanliness 洁癖"——本项目历次静默失效
# （agent_loop 950 行、click_element 271 行）都发生在"没人敢读整个函数"的地方：
# 判据算出来没进判定、异常吞掉、权限口径手抄 5 份，全在这种函数里。
# 一次性拆完不现实（也不该为拆而拆），所以只立一条可执行的规矩：**只许少、不许多**。
# 基线是当天实测值；减少后把下面的数字改小，棘轮才会咬住新增。
GIANT_FUNC_MAX_LINES = 100
# v1.0.755（评审 P1-1）：棘轮上界——**只许下调、不许上调**。
# 以前「基线不许被抬高」靠 tests/contract/test_build_guard.py 的 `assert n == BASELINE`
# 顺带实现，代价是拆掉一个巨型函数后实测 33 != 34 也会红，等于焊死基线。
# 现在把两件事分开：那条断言改成 <= 允许减少；抬高基线由本常量在门禁里硬拦。
# 这两个数是历史峰值（34 / 271），改动只能是下调，且必须注明原因。
GIANT_FUNC_BASELINE_CEILING = 28   # v1.0.807：desktop/quick_input._u32 拆出 _declare_u32/_declare_gdi32（原型声明，行为逐字不变）、
                                   # routes/b_admin.post_config 拆出 _mutate_config/_mutate_ui，实测 29→28，随基线同步下调
BARE_EXCEPT_BASELINE_CEILING = 270   # v1.0.789：随基线同步收紧 271→270（上界只许跟随下调，不得高于基线）
GIANT_FUNC_BASELINE = 28   # v1.0.807：同上（quick_input._u32 / b_admin.post_config 拆出纯写体函数），实测 29→28
                           # v1.0.803：_compress_loop_msgs（125 行）中段折叠计算拆出
                           # _fold_middle_summary（~60 行纯函数），主函数降到 ~65 行，
                           # tests/unit/test_agent_messages.py 23 用例验证行为等价，实测 30→29
                             # 133 行（企微版 wecom_proc.ensure_binding 212 行的浏览器同款移植，
                             # 幂等绑定流程与企微版对齐是红线，不为拆而拆），实测 34；
                             # v1.0.700：close_guard 有意 +1——install 拆出可重挂的 attach 闭包
                             # （.NET 句柄重建后对新句柄重跑挂钩；嵌套闭包行数计入外层
                             # install，attach/proc 各自过阈值），实测 33；
                             # v1.0.648 实测 33；后续拆分再减 1，按棘轮提示下调到当天实测值

# v1.0.648：裸 except-pass 硬棘轮基线（当天 AST 实测，见 check_silent_pass）。
# 注意方向：v1.0.405 的旧基线是 194，二十多个版本里软提醒拦不住任何东西，
# 实测已涨到 257 —— 基线记的是"现在有多少"，不是"曾经有多少"，只许往下改。
# v1.0.660（整体审查修复）：基线 255 → 261。
# 原因：本次安全修复**有意**新增了 6 处降级点，且每处都加了 `pass  # silent-ok: <理由>`
# 声明（门禁 check_silent_except 的口径是"必须声明或留痕"，这 6 处均已声明）：
#   ① M2 OCR 下载前 sha256 预检失败 → 不下载（降级为"拒绝安装"而非崩溃）
#   ② M2 sha256 不符后删除已下载 wheel 失败 → 继续中止安装（残留文件提示）
#   ③ M4 备份失败 → 拒绝写入并转审批（fail-closed）
#   ④ M5 审计写入失败 → 不阻断主流程（但已补 log_event 留痕）
#   ⑤ H3 保护路径 realpath 解析失败 → 按归一化路径继续判（已补 log_event）
#   ⑥ L10 备份目录尺寸增量累加失败 → 退化为"缓存不加"（_trim_backup 兜底重扫）
# 判定理由：这几处都是"**安全降级**"而非"静默失效"——出错时走的是更保守的分支
# （拒绝/中止/转审批），不是"装作没事"。此前已消除 6 处（267 → 261）：
# 把其中 6 处改成了 log_event 留痕或语义化声明。后续版本请继续只许往下改。
BARE_EXCEPT_BASELINE = 269   # v1.0.804：当日 AST 实测 269（v1.0.789 时为 270）——本轮把
                             # desktop/attention.py 的裸 except 改成带留痕的 except，顺带
                             # 按门禁提示下调 1，不把这格额度留给后续新代码白用。
                             # 以下为历史沿革：v1.0.789（原子写收敛轮顺带收紧）：当日 AST 实测 270，基线 271
                             # 自 v1.0.739 起已陈旧（实测比基线低 1，棘轮提示下调）。
                             # 本次改动**未**增减裸 except-pass（收敛前后均为 270，已 stash 对照验证）；
                             # 属「清理旧的一批后把基线下调」，不是为新代码腾额度。
                             # v1.0.739（config 收进产物库）：buildlib/backup.py 老布局
                             # config.json 防御分支的 `except OSError: pass` 改为
                             # contextlib.suppress(OSError)（项目先例 ④：无 ExceptHandler
                             # 节点、不计入本口径，行为不变——窗口内文件消失即跳过防御），
                             # 实测 272 → 271，按棘轮提示下调收紧。
                             # v1.0.731（CDP「全修」）：实测 276 → 272，减少 4 处，
                             # 每一处都是「把静默改成留痕 / 结构化处理」，不是放宽：
                             #   ① cdp_client._cdp_eval 旧 Runtime.enable 段
                             #      `try: send/recv except: pass` 整段重写为
                             #      _recv_until 按 id 等响应（不再有裸 except）；
                             #   ② cdp_client._raise_recv_timeout：放宽 recv 超时失败
                             #      原静默 pass，现 _logw 留痕；
                             #   ③ cdp_client._cdp_ws_ok：WS 探测后 close 失败原静默
                             #      pass，现 _logw 留痕；
                             #   ④ frames.FrameSession.__del__：原裸 except-pass，
                             #      现 contextlib.suppress(Exception)（语义等价，但不再
                             #      以 ExceptHandler+Pass 形态计入本棘轮口径）。
                             # 按 gates.py 自身「减少后把基线下调，否则这条增量又被
                             # 后续新增免费用掉」收紧到 272；不是放宽门禁——实测
                             # 超过 272 仍会中止打包。
                             # v1.0.730（CDP 模块审查修复）：frames.probe_all 的一处
                             # `except Exception: pass` 改为写 `info["probe_error"]` 留痕
                             # （原 `... if isinstance(v, str) else None` 表达式语句会把
                             # dict 形态的探针结果整条丢弃）→ 静默点 277→276，按棘轮
                             # 提示下调基线收紧，否则这条减少量会被后续新增"免费"用掉；
                             # v1.0.701：隐藏挂点触发器再增 4 处（均 `# silent-ok:`）——
                             # 守护读被挂钩窗可见性风格失败按「不动」保守处理 / 隐藏挂点重挂留痕
                             # 失败不影响重挂结果 / test_frontend_render 701 段真窗口功能锁的枚举
                             # 回调单窗查询失败 + 测试清场静默，实测 277；
                             # v1.0.700：close_guard 句柄重建守护有意新增 5 处（均 `# silent-ok:`）——
                             # _find_main_replacement 枚举回调单窗查询失败跳过 / _sync_tray_hwnd
                             # shell 未加载时托盘退回浏览器路径 / 守护线程留痕失败不影响重挂 /
                             # 守护线程外层自保（线程抛错不得中断守护循环，否则守护本身失守）/
                             # test_frontend_render 700 段真窗口功能锁的清场静默，实测 273；
                             # v1.0.652 实测 263；v1.0.660 审查修复后 261（已注明原因）；
                             # v1.0.663 P0-3：tucker 两处静默 pass 改 log_event 留痕后实测 260；
                             # v1.0.682：close_guard 品牌色对话框绘制路径有意新增 2 处静默点
                             # （CTLCOLOR 刷创建失败 / 按钮 DrawText 失败），均加 `# silent-ok:` 声明——
                             # 绘制失败退回系统默认外观、对话框仍可用，属安全降级非静默失效，实测 262；
                             # v1.0.684：JS 存活自愈线程外层自保 1 处（线程自身抛错不得影响应用，
                             # 判可见性/重载失败均已 log_event 留痕），加 `# silent-ok:` 声明，实测 263；
                             # v1.0.698：PID 寻窗 + 单实例 HTTP 兜底有意新增 5 处（+4 close_guard：
                             # 枚举回调单窗查询失败跳过 / EnumWindows 包一层重试靠下轮 / install 里
                             # 留痕自身失败 / activate_existing HTTP 未就绪退回 False；+1 测试清场
                             # DestroyWindow），全部 `# silent-ok:` 声明，实测 268


def scan_giant_functions(files=None):
    """返回 [(行数, 文件, 函数名), ...]，按行数从大到小。语法错的跳过（另有门禁负责）。"""
    import ast as _ast
    out = []
    for fp in (list(_iter_lint_files()) if files is None else files):
        try:
            tree = _ast.parse(io.open(fp, encoding="utf-8").read())
        except Exception:  # noqa: BLE001
            continue
        for node in _ast.walk(tree):
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                span = (getattr(node, "end_lineno", None) or node.lineno) - node.lineno + 1
                if span > GIANT_FUNC_MAX_LINES:
                    out.append((span, fp, node.name))
    out.sort(reverse=True)
    return out


def check_giant_functions():
    """打包门禁（棘轮）：>100 行的函数数量超过基线即中止打包。返回超出条数（0=通过）。

    v1.0.755：先校验基线本身没被抬高（CEILING），再判实测。减少时放行并提示下调。"""
    if GIANT_FUNC_BASELINE > GIANT_FUNC_BASELINE_CEILING:
        print(f"[check] ❌ 巨型函数基线 {GIANT_FUNC_BASELINE} > 上界 "
              f"{GIANT_FUNC_BASELINE_CEILING}——棘轮被抬高，新增巨型函数不会再被拦。"
              "只许下调基线（把代码拆小），不许上调。")
        return 1
    _soft = giant_func_soft_target()
    if _soft is not None and GIANT_FUNC_BASELINE > _soft:
        print(f"[check] ⚠️ 软提醒：巨型函数基线 {GIANT_FUNC_BASELINE} 高于当前构建号对应的"
              f"递减软目标 {_soft}（每 {GIANT_FUNC_DECREMENT_EVERY_VERSIONS} 版递减 1，"
              f"下限 {GIANT_FUNC_SOFT_FLOOR}）——本次不拦截，建议下轮拆一个 >100 行纯函数后下调")
    rows = scan_giant_functions()
    rel = lambda p: os.path.relpath(p, BASE).replace("\\", "/")   # noqa: E731
    if len(rows) > GIANT_FUNC_BASELINE:
        print(f"[check] ❌ 巨型函数（>{GIANT_FUNC_MAX_LINES} 行）从 {GIANT_FUNC_BASELINE} 个"
              f"涨到 {len(rows)} 个——棘轮不认「这次例外」：")
        # 升序列出：刚跨过阈值的那几个（最可能是这次新增的）排在最前面，方便一眼定位
        for span, fp, name in sorted(rows)[:12]:
            print(f"[check]   {span}\t行\t{rel(fp)}\t{name}")
        if len(rows) > 12:
            print(f"[check]   …其余 {len(rows) - 12} 个（最大 {rows[0][0]} 行："
                  f"{rel(rows[0][1])} {rows[0][2]}）")
        print("[build] ❌ 已中止打包。要么把新写的这段拆成小块（helper/常量表），"
              "要么先拆掉一个旧的再把基线下调——基线只许往下改。")
        return len(rows) - GIANT_FUNC_BASELINE
    if len(rows) < GIANT_FUNC_BASELINE:
        print(f"[check] 巨型函数 {len(rows)} 个（基线 {GIANT_FUNC_BASELINE}）✓ ——"
              f"已减少 {GIANT_FUNC_BASELINE - len(rows)} 个，建议把 GIANT_FUNC_BASELINE "
              f"下调到 {len(rows)}，否则这条增量又被「免费」用掉了")
        return 0
    print(f"[check] 巨型函数（>{GIANT_FUNC_MAX_LINES} 行）：{len(rows)} 个 = 基线，未增长 ✓")
    return 0


def check_silent_pass():
    """v1.0.405（H3）→ v1.0.648 升级为**硬棘轮**：裸 except-pass 数超过基线即中止打包。

    背景：审查时全项目 758 处 except Exception、其中 194 处静默 pass——历次
    "静默失败"事故（OCR 降级无感/单实例失效/硬停止从未生效）多数早期信号被吃掉。
    v1.0.648 认下的账：这条检查从 405 活到 647 **一直只 print 不拦截**，于是计数
    从基线 194 一路涨到 257——"目标单调递减"写在 docstring 里，实际是反着的。
    现在与巨型函数同一套棘轮语义：超过基线就中止，减少就提示把基线下调。"""
    import ast
    root = BASE
    count, worst = 0, []
    # v1.0.751：公开镜像（源码全量副本）= 曾为根下 github_public/，
    # v1.0.754 迁至 Fisheep 主目录/待发布版本/（仓库根外）——条目留名保底。
    # 扫进它会让静默 except 计数翻倍、棘轮假红。
    # v1.0.755（评审 P1-3）：排除名单改由 buildlib.scope 单源组装，
    # 集合内容与原手写逐字一致（tests/contract/test_scope_consistency.py 钉住）。
    skip_dirs = _scope_skip_dirs("silent_pass")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dirpath, fn)
            try:
                with open(p, encoding="utf-8") as f:
                    tree = ast.parse(f.read())
            except Exception:  # noqa: BLE001
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler) and len(node.body) == 1 \
                        and isinstance(node.body[0], ast.Pass):
                    count += 1
                    if len(worst) < 6:
                        worst.append(f"{os.path.relpath(p, root)}:{node.lineno}")
    if BARE_EXCEPT_BASELINE > BARE_EXCEPT_BASELINE_CEILING:
        print(f"[check] ❌ 裸 except-pass 基线 {BARE_EXCEPT_BASELINE} > 上界 "
              f"{BARE_EXCEPT_BASELINE_CEILING}——棘轮被抬高。只许下调，不许上调。")
        return 1
    if count > BARE_EXCEPT_BASELINE:
        print(f"[check] ❌ 裸 except-pass 从 {BARE_EXCEPT_BASELINE} 条涨到 {count} 条——"
              "棘轮不认「这次例外」：")
        print("[check]   示例: " + "; ".join(worst))
        print("[build] ❌ 已中止打包。新增的静默必须改成 log_event 留痕，"
              "或清理掉旧的一批后把 BARE_EXCEPT_BASELINE 下调——基线只许往下改。")
        return count - BARE_EXCEPT_BASELINE
    if count < BARE_EXCEPT_BASELINE:
        print(f"[check] 裸 except-pass {count} 条（基线 {BARE_EXCEPT_BASELINE}）✓ ——"
              f"已减少 {BARE_EXCEPT_BASELINE - count} 条，建议把 BARE_EXCEPT_BASELINE "
              f"下调到 {count}，否则这条增量又被「免费」用掉了")
        return 0
    print(f"[check] 裸 except-pass 计数：{count} 条 = 基线，未增长 ✓")
    return 0


def check_silent_except():
    """v1.0.648 打包门禁：数据安全路径（断点/配置/token/台账/会话）上的静默 except
    必须二选一——log_event 留痕，或写 `pass  # silent-ok: <理由>` 声明。

    为什么不是"★3 数不能涨"：这条工具按上下文关键词分级，命中里本来就混着
    `except FileNotFoundError: pass` 这类"文件不存在就是正常"的路径；逼它们全留痕
    只会把日志灌满噪声。真正的风险是**没人看过的静默**，所以判据定为"未声明"。
    返回违规条数（0=通过）。"""
    sys.path.insert(0, os.path.join(BASE, "tools"))
    try:
        import scan_silent_except as _sc
    except Exception as e:  # noqa: BLE001
        print(f"[build] ❌ 已中止打包：静默 except 扫描器无法导入（门禁本身失效）：{e}")
        return 1
    bad = _sc.violations()
    if bad:
        print(f"[check] ❌ 数据安全路径有 {len(bad)} 处静默 except 既不留痕也不声明：")
        for _lvl, p, ln, txt, _d in bad[:12]:
            print(f"[check]   {p}:{ln}  {txt}")
        print("[build] ❌ 已中止打包。改成 log_event(...)，或在 pass 后写 "
              "`# silent-ok: 为什么这里静默是对的`。")
        return len(bad)
    print("[check] 数据安全路径静默 except：0 处未声明 ✓")
    return 0


def check_frontend_structure(force):
    """v1.0.373：打包前前端结构校验（防同类错误复发关卡 2）——index.html 的
    div 配对/重复 id/CSS 花括号/JS 语法任一不合格直接中止打包。此前
    index.html 结构破坏连续 3 次走到用户手里（CSS 错位/删块残留 </div>），
    坏结构必须拦在 exe 之前，而不是等用户截图。

    返回 True=放行；False=中止打包（main 返回 1）。"""
    try:
        r = subprocess.run([sys.executable, os.path.join(BASE, "tools", "check_frontend.py"), BASE],
                           capture_output=True, timeout=180)
        out = (r.stdout or b"").decode("utf-8", "replace")
        print(out.strip() or "[check] （无输出）")
        if r.returncode != 0:
            print("[build] ❌ 前端结构校验未通过——已中止打包（修复上方问题后重试）")
            return False   # v1.0.652（审计 P1-13）：门禁失败必须非零退出——旧裸 return=0，
                           # CI/一键打包链把"拦住了"当"构建成功"继续用旧 exe 部署
    except Exception as e:  # noqa: BLE001
        # v1.0.652（审计 D8）：门禁自身异常＝拒绝打包（fail-closed）——外层兜异常
        # 不等于通过；--force 显式放行。
        if force:
            print(f"[build] ⚠️ 结构校验脚本执行失败（--force 放行）：{e}")
            return True
        print(f"[build] ❌ 结构校验脚本执行失败（fail-closed，--force 可放行）：{e}")
        return False
    return True


def check_dependency_consistency():
    """v1.0.661（「全做」审查）打包门禁（硬拦截）：pip check 已装环境一致性。

    与 requirements.txt 配方互补：配方的完整性由 pip 传递解析保证（v1.0.661
    瘦身了 24 条传递锁项——全新 venv 按直接依赖自动解析），但它防不住
    **已装的构建环境**烂掉——venv 里被手动卸了包、wheel 装到一半、版本冲突
    漂移。`pip check` 是离线操作（不联网、无需镜像参数），每个已装包的
    依赖都满足才返回 0。
    pip check 跑不起来时按 F821 门禁 v1.0.626 的教训 fail-closed：
    空闸门比红闸门危险。返回 0=通过，非零=拦截。"""
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "check"],
                           capture_output=True, cwd=BASE, timeout=120)
    except FileNotFoundError:
        print("[build] ❌ 找不到 pip——依赖一致性门禁无法工作，按 fail-closed 中止打包")
        return -1
    except Exception as e:  # noqa: BLE001
        print(f"[build] ❌ pip check 执行失败：{e}——依赖一致性门禁无法工作，按 fail-closed 中止打包")
        return -1
    out = ((r.stdout or b"").decode("utf-8", "replace") +
           (r.stderr or b"").decode("utf-8", "replace")).strip()
    if r.returncode != 0:
        print("[build] ❌ 已装环境依赖检查（pip check）不干净——构建 venv 存在"
              "broken install / 依赖缺失 / 版本冲突，中止打包：")
        for ln in out.splitlines():
            if ln.strip():
                print(f"[check]   {ln}")
        return 1
    print("[check] 已装环境依赖一致性（pip check）：干净 ✓")
    return 0


def _parse_dev_pins():
    """解析 requirements-dev.txt 的直接钉版项 `name==version`（跳过注释与 -r 引用）。

    -r 引用不展开：requirements.txt 的配方完整性归 pip check + frozen 冒烟管，
    本门禁只管 dev 直接钉版项（pytest 门禁与覆盖率门槛自身就依赖它们）。
    解析不出任何钉版项 → 抛异常（调用方 fail-closed，不许把空名单当「全绿」）。
    """
    pins = []
    with io.open(os.path.join(BASE, "requirements-dev.txt"), encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-r"):
                continue
            m = re.fullmatch(r"([A-Za-z0-9._-]+)==([A-Za-z0-9._+-]+)", line)
            if not m:
                raise ValueError("非钉版直接依赖行（应为 name==version）：%r" % line)
            pins.append((m.group(1), m.group(2)))
    if not pins:
        raise ValueError("requirements-dev.txt 解析不出任何钉版项（文件结构变了？）")
    return pins


def _same_version(got, want):
    """版本相等判定：优先 packaging 的 PEP 440 语义，缺失时退回字符串相等。"""
    try:
        from packaging.version import Version as _V
        return _V(got) == _V(want)
    except Exception:  # noqa: BLE001
        return str(got).strip() == str(want).strip()


def check_dev_deps():
    """v1.0.784 打包门禁（硬拦截）：dev 依赖体检——requirements-dev.txt 钉版项逐一对账。

    2026-11-27 事故：pytest-cov + diff-cover 从构建解释器**静默丢失**（环境漂移，
    无任何命令显式卸载），覆盖率增量门槛空转 fail-closed 拦了打包，但测试报告里
    的表现是「门禁未安装」，容易被误读成代码问题、查半天找不到环境根因。
    `pip check`（上一条门禁）只判**已装**包的依赖图干不干净——整包卸载在它眼里
    不存在，无从报警。本门禁补上「钉版项还在不在、版本对不对」这一维：
      · 装了且版本 == 钉版 → 放行
      · 未安装 / 版本漂移    → 1 拦截（当场给出修复命令）
      · 清单读不到/解析失败  → -1 fail-closed（空闸门比红闸门危险）
    返回 0=通过。
    """
    import importlib.metadata as _md
    try:
        pins = _parse_dev_pins()
    except Exception as e:  # noqa: BLE001
        print(f"[build] ❌ dev 依赖体检：requirements-dev.txt 无法解析（fail-closed）：{e}")
        return -1
    missing, drifted = [], []
    for name, want in pins:
        try:
            got = _md.version(name)
        except _md.PackageNotFoundError:
            missing.append(f"{name}=={want}")
            continue
        if not _same_version(got, want):
            drifted.append(f"{name} 装了 {got}，钉的是 {want}")
    if missing or drifted:
        print("[build] ❌ dev 依赖体检不过——构建解释器缺包或版本漂移：")
        for n in missing:
            print(f"[check]   未安装：{n}")
        for d in drifted:
            print(f"[check]   {d}")
        print("[check]   修复：python -m pip install -r requirements-dev.txt")
        return 1
    print(f"[check] dev 依赖体检：{len(pins)}/{len(pins)} 钉版项就位 ✓")
    return 0


# ---------- v1.0.731（架构建议）：文件级规模 / 临时资产的软告警 ----------
# 巨型函数棘轮（>100 行）管的是**函数**，管不了 services/batch_flow.py 1990 行、
# README.md 176KB 这类「没人敢通读」的文件——历次静默失效都发生在没人敢通读的
# 地方。但一次性拆完不现实，硬闸门只会逼出「为拆而拆」的假拆分，所以按建议
# 立一条**只提醒不拦截**的软告警，接进每次打包，让人改到这些文件时自己看见。
LARGE_FILE_LINES = 1200
TOOLS_PY_SOFT_LIMIT = 60
_HYGIENE_SKIP_DIRS = _scope_skip_dirs("hygiene")


def _large_file_rows():
    """返回 [(行数, 相对路径)]，按行数降序；只数 .py / .md 的物理行数。"""
    rows = []
    for dirpath, dirnames, filenames in os.walk(BASE):
        dirnames[:] = [d for d in dirnames if d not in _HYGIENE_SKIP_DIRS]
        for fn in filenames:
            if not (fn.endswith(".py") or fn.endswith(".md")):
                continue
            p = os.path.join(dirpath, fn)
            try:
                with io.open(p, encoding="utf-8", errors="replace") as f:
                    n = sum(1 for _ in f)
            except (OSError, UnicodeError) as e:  # noqa: BLE001
                print(f"[check] ⚠️ 软告警扫描跳过不可读文件 "
                      f"{os.path.relpath(p, BASE)}：{type(e).__name__}: {e}")
                continue
            if n > LARGE_FILE_LINES:
                rows.append((n, os.path.relpath(p, BASE).replace("\\", "/")))
    rows.sort(reverse=True)
    return rows


def check_repo_hygiene():
    """打包**软告警**（恒返回 0，不拦截）：报告超过 LARGE_FILE_LINES 行的大文件，
    以及 tools/ 下开发期 .py 探针数量（README 6.26 的定期清理提醒）。"""
    rows = _large_file_rows()
    if rows:
        print(f"[check] ⚠️ 软提醒：{len(rows)} 个文件超过 {LARGE_FILE_LINES} 行"
              "（文件级规模，巨型函数棘轮管不到；按 README 6.26 择机拆分）：")
        for n, rel in rows[:12]:
            print(f"[check]   {n}\t行\t{rel}")
        if len(rows) > 12:
            print(f"[check]   …其余 {len(rows) - 12} 个")
    else:
        print(f"[check] 文件行数软告警：0 个超过 {LARGE_FILE_LINES} 行 ✓")
    tools_dir = os.path.join(BASE, "tools")
    n_py = 0
    if os.path.isdir(tools_dir):
        for fn in os.listdir(tools_dir):
            if fn.endswith(".py"):
                n_py += 1
    if n_py > TOOLS_PY_SOFT_LIMIT:
        print(f"[check] ⚠️ 软提醒：tools/ 下 {n_py} 个 .py（阈值 {TOOLS_PY_SOFT_LIMIT}）——"
              "按 README 6.26 定期清理开发期探针，避免临时调试文件把棘轮/噪声门禁扫红")
    else:
        print(f"[check] tools/ 开发期探针：{n_py} 个 .py（未超 {TOOLS_PY_SOFT_LIMIT}）✓")
    return 0

# ---------- v1.0.756（评审 P0-2 字面补做）：shell 通道策略门禁 ----------
# 报告要求「在 security_ops.py 写死威胁模型与 sunset 条件」。只放文档等于没做：
# 这里硬校验策略常量的完整性、pc_run 的运行时消费、registry 的默认通道标注、
# 以及 deferred.md 每条的复核版本——任何一环被删档 / 改回旧形状，打包即红。
_SHELL_POLICY_KEYS = (
    "policy_version", "review_version", "default_channel", "compat_channel",
    "compat_requires", "threat_model", "sunset_conditions", "sunset_action",
    "deferred_ref",
)
_SHELL_POLICY_GUARDS = ("approval", "audit", "command_scan", "path_guard")


def _sp_read(base, rel):
    with io.open(os.path.join(base, *rel.split("/")), encoding="utf-8") as f:
        return f.read()


def _sp_policy_literal(src):
    import ast
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "SHELL_CHANNEL_POLICY":
                    return ast.literal_eval(node.value)
    return None


def _sp_pc_run_wires_guard(ops_src):
    """v1.0.800（P2-2）：AST 判 pc_run 是否**真的接线** shell 通道策略。返回 (已接线, 原因)。

    旧 grep 口径「名字出现在文件里即过」是名字锁不是行为锁：把 pc_run 里对
    assert_shell_channel_guard / shell_channel_policy 的**调用行**删掉、import 行
    留着名字，旧门禁照样绿（策略只挂着没接线，兼容通道无人把关）。现在解析
    os_ops.py，找 pc_run 函数定义，走它的 body 找 Call——两个 guard 都必须作为
    **调用目标**出现（覆盖「函数体内惰性 import + 调用」的真实形状）。
    解析失败 / 找不到函数 = 未接线（fail-closed）。"""
    import ast
    try:
        tree = ast.parse(ops_src)
    except SyntaxError:
        return False, "agent_tools/os_ops.py 解析失败（fail-closed，按未接线处理）"
    fns = [n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "pc_run"]
    if not fns:
        return False, "pc_run 函数定义未找到（fail-closed，按未接线处理）"
    called = set()
    for fn in fns:
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Name):
                    called.add(f.id)
                elif isinstance(f, ast.Attribute):
                    called.add(f.attr)
    missing = [g for g in ("assert_shell_channel_guard", "shell_channel_policy")
               if g not in called]
    if missing:
        return False, ("pc_run 未调用 %s（策略只挂着没接线——旧 grep 门禁会被"
                       "「import 行留名字、调用行被删」骗绿）" % "/".join(missing))
    return True, ""


def _version_tuple(v):
    """'1.0.767' → (1, 0, 767)：仅做「版本字符串 → 可比较元组」。

    v1.0.800（P1-14）：解析口径收敛到 core.versioning.parse（单一事实源，
    接受格式 = 旧各实现并集：严格 X.Y.Z / 可选 v 前缀 / 前后空白）。
    version.py 的**读取**仍归 buildlib.versioning.current_version() 单一事实源
    （本模块不新增第 5 份 version.py 解析；_current_patch 是软目标专用口径）。
    解析失败返回 None——调用方按各自口径处理，不在这里 fail-closed。"""
    from core import versioning as _cv
    try:
        return _cv.parse(v)
    except (TypeError, ValueError):
        return None


# v1.0.799（P0-4a，口径钉定）：sunset 复核过期宽限窗（单位：构建号）。
# 理由：build.py 每次打包 patch+1（日均约 7 版），严格「当前版 > review_version」
# 会让门禁每个 build 恒红、最终被绕过失效；宽限 10 版（约 1.5 天新鲜度）
# 才让门禁在「真逾期」时红。判据：当前版 - review_version > REVIEW_GRACE → 过期。
REVIEW_GRACE = 10


def review_version_stale(review_version, current_version=None):
    """v1.0.799（P0-4a 修空转判据）：sunset 复核是否过期。

    原判据「非空即过」让 D1/D2/D3 逾期 32 版（review_version v1.0.767 →
    当前 v1.0.799）无人触发——写了个数字就永久豁免。现判据（带宽限）：
    **当前版 - review_version > REVIEW_GRACE（默认 10 版）= 复核逾期未做 → 过期**；
    恰好宽限内（≤10 版）不算逾期，防「每 build 恒红」把门禁逼成摆设。
    current_version 缺省从 version.py 读（buildlib.versioning 单一事实源，
    不新写解析）；任一侧解析不出三元组返回 (False, 当前版本串)——空值/坏值
    由既有「为空」分支与行为锁另拦，本判据只管「已填但逾期」；major/minor
    跨系列一律视为过期（复核必然覆盖不到新版本系）。
    返回 (是否过期, 当前版本串)。"""
    from buildlib import versioning
    cur = current_version or versioning.current_version()
    rt, ct = _version_tuple(review_version), _version_tuple(cur)
    if not rt or not ct:
        return False, cur
    if ct[:2] != rt[:2]:
        return True, cur
    return ct[2] - rt[2] > REVIEW_GRACE, cur


def check_shell_channel_policy(base=None):
    """打包硬门禁：shell 通道策略必须写死在代码里、被 pc_run 消费、且可复核。

    返回 0=通过，非 0=拦截（fail-closed：文件缺失 / 解析失败同样拦截）。
    base 可注入临时目录，供 tests/contract/test_shell_channel_policy.py 造「改回坏形状」
    必红的行为锁，不污染真实源码树。"""
    import re
    base = base or BASE
    problems = []
    policy = None
    try:
        policy = _sp_policy_literal(_sp_read(base, "security_ops.py"))
    except (OSError, ValueError, SyntaxError, TypeError) as e:  # noqa: BLE001
        problems.append("security_ops.py 策略解析失败：%s: %s" % (type(e).__name__, e))
    if not isinstance(policy, dict):
        problems.append("security_ops.py 未定义字面 SHELL_CHANNEL_POLICY 字典")
    else:
        for key in _SHELL_POLICY_KEYS:
            if key not in policy:
                problems.append("SHELL_CHANNEL_POLICY 缺字段：%s" % key)
        guards = policy.get("compat_requires") or ()
        for guard in _SHELL_POLICY_GUARDS:
            if guard not in guards:
                problems.append("SHELL_CHANNEL_POLICY 缺强制闸门：%s" % guard)
        tm = policy.get("threat_model")
        if not isinstance(tm, dict) or not tm.get("residual_risk"):
            problems.append("威胁模型缺残余风险陈述（不能只写缓解、不写残余）")
        if not policy.get("sunset_conditions"):
            problems.append("sunset_conditions 为空（降级保留无到期机制）")
        rv = policy.get("review_version")
        if not rv:
            problems.append("review_version 为空（验收：每条可复核）")
        else:
            # v1.0.799（P0-4a）：非空 ≠ 未过期——超出宽限窗（REVIEW_GRACE=10 版）
            # 即拦截，消息列出过期字段、两个版本号与 deferred.md 复核条目指向。
            stale, cur = review_version_stale(rv)
            if stale:
                problems.append(
                    "review_version 过期：字段 review_version=%s 落后当前版本 %s"
                    "超过宽限 %d 版（复核逾期未做——须做真实复核并同步递增"
                    " review_version，见 docs/deferred.md 对应条目的「复核版本」行）"
                    % (rv, cur, REVIEW_GRACE))
        if policy.get("default_channel") != "pc_run_argv":
            problems.append("默认通道不是 pc_run_argv（新任务必须默认参数数组）")
    try:
        ops = _sp_read(base, "agent_tools/os_ops.py")
    except OSError as e:  # noqa: BLE001
        ops = ""
        problems.append("agent_tools/os_ops.py 不可读：%s" % e)
    # v1.0.800（P2-2）：主判据升级为行为锁——AST 判 pc_run body 里是否真的**调用**
    # 两个 guard（调用被删即红，import 行留名字骗不过去）。原 grep 文本锁保留为
    # 辅助断言：名字连文本都不在时消息更直接，两条一起 fail-closed。
    wired, why = _sp_pc_run_wires_guard(ops)
    if not wired:
        problems.append(why)
    if "assert_shell_channel_guard" not in ops or "shell_channel_policy" not in ops:
        problems.append("pc_run 未消费 SHELL_CHANNEL_POLICY（策略只挂着没接线——名字锁兜底）")
    try:
        reg = _sp_read(base, "agent_tools/registry.py")
    except OSError as e:  # noqa: BLE001
        reg = ""
        problems.append("agent_tools/registry.py 不可读：%s" % e)
    if "【推荐】" not in reg or "shell 兼容模式" not in reg:
        problems.append("registry 未标注 pc_run_argv【推荐】/ pc_run 兼容模式")
    try:
        dfd = _sp_read(base, "docs/deferred.md")
    except OSError as e:  # noqa: BLE001
        dfd = ""
        problems.append("docs/deferred.md 不可读：%s" % e)
    sections = [c for c in re.split(r"(?=^## D[0-9]+)", dfd, flags=re.M)
                if c.startswith("## D")]
    if not sections:
        problems.append("docs/deferred.md 未解析出任何 D 条目")
    for sec in sections:
        head = sec.splitlines()[0]
        if "| 复核版本 |" not in sec:
            problems.append("%s 缺「复核版本」行" % head)
    if problems:
        print("[build] shell 通道策略门禁不通过：")
        for p in problems:
            print("[check]   - %s" % p)
        return 1
    print("[check] shell 通道策略：威胁模型 / sunset / 四闸门 / 消费 / %d 条复核版本 OK"
          % len(sections))
    return 0

# ---------- v1.0.800（P1-8②）：ESM 桥接块头行棘轮 ----------
# 报告 P1-8② 要求把桥接面（window 全局命名空间）纳入「只许降不许升」的棘轮。
# 口径 = js/ 下匹配 `Object.defineProperties(window` 的**行数**（每个模块文件一条
# 桥接块头行，块内符号行不计）：符号行数随拆分/移动漂移，块头行数 = 暴露桥接的
# 模块数，是稳定口径。2026-12-01 实测 16（01-16 共 16 个文件各 1 行，
# 00-boot/17-composer/_entry 为 0）；+1 = P1-8③ 拆分新增 js/10b-tw-follow.js
# 桥接块 1 行（与 fix-frontend2 确认），基线设 17。
JS_BRIDGE_BASELINE = 18   # v1.0.801：10c-hall.js（议事大厅）新增 1 个桥接块 17→18
JS_BRIDGE_BASELINE_CEILING = 18   # 上界只许跟随下调，不得高于基线


def scan_js_bridge_lines(files=None):
    """返回 js/ 下匹配 `Object.defineProperties(window` 的 [(路径, 行号), ...]。

    files 可注入（.js 路径列表，行为锁用）；None → js/ 下全部 .js（排序，稳定）。
    不可读文件跳过（文件缺失/语法归其他门禁）。"""
    if files is None:
        js_dir = os.path.join(BASE, "js")
        files = ([os.path.join(js_dir, fn) for fn in sorted(os.listdir(js_dir))
                  if fn.endswith(".js")] if os.path.isdir(js_dir) else [])
    rows = []
    for fp in files:
        try:
            with io.open(fp, encoding="utf-8", errors="replace") as f:
                for i, ln in enumerate(f, 1):
                    if "Object.defineProperties(window" in ln:
                        rows.append((fp, i))
        except OSError:
            continue
    return rows


def check_js_bridge_ratchet():
    """打包门禁（棘轮，v1.0.800 P1-8②）：ESM 桥接块头行数只许降、不许升。

    桥接块头行涨了 = 更多模块把状态写回 window = window 全局命名空间又在
    无界增长（ESM 迁移正是为了止住它）。涨了中止打包；降了提示下调基线。
    返回 0=通过，非 0=拦截。"""
    if JS_BRIDGE_BASELINE > JS_BRIDGE_BASELINE_CEILING:
        print("[check] ❌ JS 桥接棘轮基线 %d > 上界 %d——棘轮被抬高。"
              "只许下调基线（把桥接符号改成模块间 import），不许上调。"
              % (JS_BRIDGE_BASELINE, JS_BRIDGE_BASELINE_CEILING))
        return 1
    rows = scan_js_bridge_lines()
    n = len(rows)
    rel = lambda p: os.path.relpath(p, BASE).replace("\\", "/")   # noqa: E731
    if n > JS_BRIDGE_BASELINE:
        print(f"[check] ❌ ESM 桥接块头行从 {JS_BRIDGE_BASELINE} 涨到 {n}——"
              "棘轮不认「这次例外」：")
        for fp, i in rows[:12]:
            print(f"[check]   {rel(fp)}:{i}")
        print("[build] ❌ 已中止打包。先让跨模块引用走 import（桥接块只是迁移过渡桥），"
              "再把 JS_BRIDGE_BASELINE 下调——基线只许往下改。")
        return n - JS_BRIDGE_BASELINE
    if n < JS_BRIDGE_BASELINE:
        print(f"[check] JS 桥接块头行 {n} 行（基线 {JS_BRIDGE_BASELINE}）✓ ——"
              f"已减少 {JS_BRIDGE_BASELINE - n} 行，建议把 JS_BRIDGE_BASELINE "
              f"下调到 {n}")
        return 0
    print(f"[check] ESM 桥接块头行：{n} 行 = 基线，未增长 ✓")
    return 0


# ---------- v1.0.800（P2-24b）：README 版本条目检查（打包前） ----------
# 原检查只在 pytest 阶段（test_shipped_versions_have_readme_entry）——那时 PyInstaller
# 已经跑完，漏写发版说明要浪费一整轮打包时间才被发现。同一把尺子前移成打包门禁：
# bump / 打包之前先验「本次构建版本在 README 顶部有发版说明 + 已登记版本无缺口」。
def check_readme_version_entry(version=None, base=None):
    """打包门禁（v1.0.800 P2-24b）：README 版本条目必须齐，才许打包。

    判据（与 test_shipped_versions_have_readme_entry 同口径，另加一条更严的）：
      1. 给了 version（本次要构建的版本号）：README 必须含其条目（"v"+version）
         ——README 自己的约定：新版本号进 versions.json 前**必须先在 README 顶部
         写一条发版说明**；
      2. 产物库/版本/versions.json 里已登记的每个版本，README 都得有条目
         （棘轮：登记过就不能缺条目，旧条目是否搬运归档不归本检查管）。

    行为：versions.json 不存在（本机还没打过包）→ 跳过放行（与 pytest 口径一致）；
    README / versions.json 不可读或解析失败 → fail-closed 拦截；缺条目 → 拦截并
    列出缺的号。base 可注入临时目录（行为锁用）。返回 0=通过，非 0=拦截。"""
    base = base or BASE
    import json
    readme = os.path.join(base, "README.md")
    try:
        with io.open(readme, encoding="utf-8") as f:
            readme_text = f.read()
    except (OSError, UnicodeDecodeError) as e:   # noqa: BLE001
        print(f"[check] ❌ README 版本条目检查：README.md 不可读（fail-closed）：{e}")
        return 1
    missing = []
    if version is not None and ("v" + str(version)) not in readme_text:
        missing.append(str(version))
    db = os.path.join(base, "产物库", "版本", "versions.json")
    if os.path.isfile(db):
        try:
            with io.open(db, encoding="utf-8") as f:
                recs = json.load(f)
        except (OSError, ValueError) as e:   # noqa: BLE001
            print(f"[check] ❌ README 版本条目检查：versions.json 不可读/解析失败"
                  f"（fail-closed）：{e}")
            return 1
        recs = recs if isinstance(recs, list) else recs.get("versions", [])
        for r in recs:
            ver = (r or {}).get("version")
            if ver and ("v" + str(ver)) not in readme_text and str(ver) not in missing:
                missing.append(str(ver))
    if missing:
        print("[check] ❌ README 版本条目检查不通过——这些版本在 README 顶部"
              "（blockquote）里没有发版条目：")
        for ver in missing:
            print("[check]   - v" + ver)
        print("[build] ❌ 已中止打包。请先在 README.md 顶部为每个缺失版本补一条"
              "发版说明（与已有条目同格式），再重跑打包。")
        return 1
    print("[check] README 版本条目：本次构建版本与已登记版本条目齐 ✓")
    return 0


# ---------- v1.0.756（评审 P1-1）：「每 N 版递减 1」软目标 ----------
# 报告建议把基线设成"每 N 版递减 1"的软目标。硬棘轮只保证「不涨」，不推动
# 「主动变少」；这里补一条**只提醒不拦截**的时间表：从下调基线那版起算，
# 每过 N 个构建号期望基线至少再降 1，到期未降时在 check_giant_functions 打印提醒。
# 下限是刻意的——agent_loop 1243 行这类生成器主循环属于「不为拆而拆」的红线，
# 软目标不该逼出假拆分。
GIANT_FUNC_DECREMENT_EVERY_VERSIONS = 10
GIANT_FUNC_BASELINE_SET_AT_PATCH = 756
GIANT_FUNC_SOFT_FLOOR = 20


def _current_patch():
    """读 version.py 的构建号（1.0.XXX 的 XXX）；读不到返回 None（软目标失效但不拦）。

    v1.0.800（P1-14）：版本号串解析统一走 core.versioning.parse（旧口径是逐行
    手拆 + 取最后一段，本文件第二份私有解析口径；文件读取落点与 None 兜底不变）。
    """
    from core import versioning as _cv
    try:
        with io.open(os.path.join(BASE, "version.py"), encoding="utf-8") as f:
            m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', f.read())
        if not m:
            return None
        a, b, c = _cv.parse(m.group(1))
        return c
    except (OSError, ValueError):
        return None


def giant_func_soft_target(patch=None):
    """当前构建号下「基线应该降到多少」的软目标。patch 可注入，便于行为锁测时间表。"""
    if patch is None:
        patch = _current_patch()
    if patch is None:
        return None
    steps = max(0, (patch - GIANT_FUNC_BASELINE_SET_AT_PATCH)
                // GIANT_FUNC_DECREMENT_EVERY_VERSIONS)
    return max(GIANT_FUNC_SOFT_FLOOR, GIANT_FUNC_BASELINE - steps)
