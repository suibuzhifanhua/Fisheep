# -*- coding: utf-8 -*-
"""core.versioning — 版本号解析/比较/运行读取 单一事实源（v1.0.800，P1-14 收敛）。

历史上解析口径散在 5 处：
  · buildlib/versioning.py     —— current_version / next_version / set_version
  · buildlib/gates.py         —— _version_tuple / _current_patch
  · tools/publish_github.py   —— _current_version
  · services/version_store.py —— _current_version
  · services/update_check.py  —— _ver_tuple / _cmp_version / _running_version
    （该文件归主线程统一改引用，本模块不代改）
v1.0.799「版本号无法与当前对比」事故的根因正是「读 exe 旁 version.py 文件」与
「读随 exe 打包的 version 模块」两份口径不一致。现收敛为三个纯函数：
  · parse(s)   —— str → (major, minor, patch)；非法输入 fail-closed 抛 ValueError，不猜
  · cmp(a, b)  —— 按版本三元组比较，返回 1/0/-1（int；任一侧解析不出 → ValueError）
  · running()  —— 当前运行进程的版本串（frozen/非 frozen 两态语义与 799 修法逐字一致）
version.py 的 __version__ 仍是版本字符串唯一来源；本模块不新造版本值。
"""
import re

# v1.0.800（P1-14）：现有各实现接受格式的**并集**（逐一读源码确认）：
#   · 严格 X.Y.Z      —— buildlib.versioning / buildlib.gates._version_tuple /
#                        build.py 显式版本校验（re.fullmatch \d+\.\d+\.\d+）
#   · 可选小写 v 前缀 —— services.update_check._ver_tuple（GitHub tag 形态 "v1.0.799"）
#   · 前后空白        —— 各实现一律先 str.strip() 再判
# 并集之外（'1.0'、'1.0.7.9'、'1.0.799-rc1'、'dev'、大写 V 等）一律非法 → fail-closed。
# 决策留痕：旧的两份宽松口径（update_check 前缀匹配 / build.py findall 取前三段数字）
# 对 '1.0.7.9' 这类输入会**静默丢弃分量**（即「猜」）——正是要根除的 799 根因同类，
# 故并集不吸收它们（详见 P1-14 报告「口径冲突决策」）。
_VERSION_RE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)\s*$")


def _match(s):
    """s → (major, minor, patch)；失败返回 None。parse/cmp/running 共用的判定点。"""
    if s is None:
        return None
    m = _VERSION_RE.match(str(s))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def parse(s):
    """版本字符串 → (major, minor, patch) 元组。

    接受格式（= 旧 4 份实现接受口径的并集）：'1.0.799' / 'v1.0.799' /
    '  1.0.799  '（前后空白可容忍）。
    非法输入（None / 空串 / '1.0' / '1.0.7.9' / '1.0.799-rc1' / 'dev' 等）抛
    ValueError——fail-closed，不猜。
    """
    t = _match(s)
    if t is None:
        raise ValueError("无法解析版本号：%r（期望 X.Y.Z 或 vX.Y.Z）" % (s,))
    return t


def cmp(a, b):
    """按版本三元组比较：a 更新 → 1；相同 → 0；a 更旧 → -1。

    返回口径与 update_check._cmp_version 一致（int，(ta > tb) - (ta < tb)）。
    任一侧解析不出 → 抛 ValueError（fail-closed）；需要「None = 不可比」口径的
    调用方（如 update_check._cmp_version）自行 try/except 转换。
    """
    ta, tb = parse(a), parse(b)
    return (ta > tb) - (ta < tb)


def running():
    """当前运行进程的版本串（运行中 exe 真版本的唯一可信来源）。

    两态（frozen / 非 frozen）语义与 799 修法的 update_check._running_version()
    逐字一致：
      ① 先读随 exe 打包的 version 模块——frozen = 打包模块（唯一可信来源），
         非 frozen = 源码树 version.py。这正是 799 的修法：frozen onefile 的
         exe 旁没有独立 version.py 文件，读文件永远拿到 "?" → 更新检查恒报
         「版本号无法与当前对比」；
      ② version 模块缺失 / 解析不出 → 兜底读 exe 旁的 version.py 文件
         （services.version_store._current_version，防御性路径，实际不会走到）；
      ③ 两条都失败 → ""。
    不直接查 sys.frozen——两态统一先走 ①（这就是「两态语义收敛」本身）：
    monkeypatch sys.frozen=True/False 不改变返回值，行为断言见
    tests/unit/test_versioning_convergence.py。
    """
    import contextlib
    with contextlib.suppress(Exception):
        from version import get as _vget
        v = str(_vget() or "").strip()
        if _match(v):
            return v
    with contextlib.suppress(Exception):
        from services.version_store import _current_version
        v = str(_current_version() or "").strip()
        if _match(v):
            return v
    return ""
