# -*- coding: utf-8 -*-
"""buildlib.versioning — 版本号读取/递增/写入与 exe 版本资源生成（自 build.py 逐字迁入）。

v1.0.800（P1-14）：版本**字符串**的解析口径收敛到 core.versioning.parse（单一事实源）。
本模块只保留 version.py 文件的读取/写入与 exe 资源生成；格式校验一律委托 core——
此前散在 5 处的解析正则退场，外部调用方（build.py / orchestration 回滚 / 测试）
零改动（函数名与返回口径不变）。
"""
import datetime
import os
import re

from buildlib.env import BASE, VPATH

# v1.0.660（审查修复 B20）：版本号写入的唯一实现。
# 此前 buildlib/orchestration.py 的回滚分支另写了一份正则重写，与这里的 bump_version
# 构成"双份实现"——两份正则一旦漂移，回滚就会写出 version.py 里没有的形态。
# 统一到 set_version()，bump_version() 与回滚都复用它。
# v1.0.800（P1-14）：写入侧正则只负责「重写既有 __version__ 行」；输入是不是合法
# X.Y.Z 由 core.versioning.parse 判（set_version 入口校验）。
_VERSION_RE = r'__version__\s*=\s*["\']\d+\.\d+\.\d+["\']'
_VERSION_PATTERN = re.compile(_VERSION_RE)
# v1.0.800（P1-14）：文件**抽取**正则（只取 version.py 引号内的字符串，不判格式
# 合法性——合法性统一由 core.versioning.parse 裁决，避免双份口径漂移）。
_EXTRACT_RE = re.compile(r'__version__\s*=\s*["\']([^"\']+)["\']')


def current_version():
    # v1.0.800（P1-14）：从文件读串，格式校验走 core.versioning.parse；
    # 解析不出仍按旧口径返回 "0.0.0"。严格 X.Y.Z 输入下返回值与旧实现逐字节一致
    # （原样回文件里的引号内字符串，不做整型化重写）。
    from core import versioning as _cv
    with open(VPATH, "r", encoding="utf-8") as f:
        txt = f.read()
    m = _EXTRACT_RE.search(txt)
    if not m:
        return "0.0.0"
    try:
        _cv.parse(m.group(1))
    except ValueError:
        return "0.0.0"
    return m.group(1)


def next_version(v):
    # v1.0.800（P1-14）：build 时 patch +1 写回链路的解析点，走 core.versioning.parse
    # （旧口径 map(int, v.split(".")) 对 '1.0.9' 类输入结果一致；非严格输入现统一
    # fail-closed 抛 ValueError，不再产出坏版本串）。
    from core import versioning as _cv
    a, b, c = _cv.parse(v)
    return "%d.%d.%d" % (a, b, c + 1)


def set_version(v):
    """把 version.py 里的 __version__ 写成 v，返回 (旧版本, 新版本)。

    v1.0.660（审查修复 B20）：版本号写入的唯一落点。bump 与回滚共用本函数，
    避免同一份正则散落在两个模块里各自演化。
    v1.0.800（P1-14）：格式校验统一走 core.versioning.parse（报错文案口径不变）。
    """
    from core import versioning as _cv
    try:
        _cv.parse(v)
    except ValueError:
        raise ValueError(f"非法版本号：{v!r}（期望 X.Y.Z）") from None
    with open(VPATH, "r", encoding="utf-8") as f:
        txt = f.read()
    # old 的读取口径与旧实现逐字一致：严格三段数字才认（带捕获组的读取正则），
    # 否则 "0.0.0"——不用并集 parse 判，避免 v 前缀/空白输入改变 old。
    m = re.search(r'__version__\s*=\s*["\'](\d+)\.(\d+)\.(\d+)["\']', txt)
    old = ".".join(m.groups()) if m else "0.0.0"
    txt = _VERSION_PATTERN.sub(f'__version__ = "{v}"', txt)
    with open(VPATH, "w", encoding="utf-8") as f:
        f.write(txt)
    return old, v


def bump_version(explicit=None):
    """P3-4：显式传参指定版本则不自动 +1；未指定时 patch +1。返回 (旧版本, 新版本)。"""
    cur = current_version()
    new = explicit or next_version(cur)
    set_version(new)
    return cur, new


def _filetime_now():
    """把当前 UTC 时间编码成 Windows FILETIME 的 (dwFileDateMS, dwFileDateLS)。

    v1.0.660（审查修复 B16）：原先固定写 date=(0, 0)，资源管理器里 exe 的
    "创建时间"永远显示 0/0，版本元数据不完整。这里写入真实构建时间。
    """
    epoch = datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc)
    now = datetime.datetime.now(datetime.timezone.utc)
    ticks = int((now - epoch).total_seconds() * 10 ** 7)
    return (ticks >> 32) & 0xFFFFFFFF, ticks & 0xFFFFFFFF


def make_version_info(v):
    """生成 exe 的版本资源文件 version_info.txt，返回其路径。

    v1.0.660（审查修复 B16）：补齐 CompanyName / LegalCopyright，
    并把 date=(0, 0) 换成真实构建时间（FILETIME）。
    v1.0.800（P1-14）：解析走 core.versioning.parse（构建链只产出三段 X.Y.Z；
    第四分量恒 0——与旧口径的三段输入结果相同）。
    """
    from core import versioning as _cv
    a, b, c = _cv.parse(v)
    d = 0
    path = os.path.join(BASE, "version_info.txt")
    date_ms, date_ls = _filetime_now()
    # v1.0.680（改名 WeComCompanion → Lingban）/v1.0.691（改名 Fisheep）：
    # 版本资源里的 InternalName/OriginalFilename/ProductName 是 exe 的内部标识——
    # 资源管理器"属性 → 详细信息"里显示的就是它，一律取品牌常量（单一事实源）。
    from core.branding import APP_ID, APP_TITLE, EXE_NAME
    content = f'''# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({a}, {b}, {c}, {d}),
    prodvers=({a}, {b}, {c}, {d}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=({date_ms}, {date_ls})
  ),
  kids=[
    StringFileInfo(
      [StringTable(
        u'040904B0',
        [StringStruct(u'CompanyName', u'{APP_TITLE}'),
         StringStruct(u'FileDescription', u'{APP_TITLE}'),
         StringStruct(u'FileVersion', u'{a}.{b}.{c}.{d}'),
         StringStruct(u'InternalName', u'{APP_ID}'),
         StringStruct(u'LegalCopyright', u'Copyright (C) 2026 {APP_TITLE}'),
         StringStruct(u'OriginalFilename', u'{EXE_NAME}'),
         StringStruct(u'ProductName', u'{APP_TITLE}'),
         StringStruct(u'ProductVersion', u'{a}.{b}.{c}.{d}')])]),
    VarFileInfo([VarStruct(u'Translation', [1033, 1200])])
  ]
)
'''
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path
