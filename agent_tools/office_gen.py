# -*- coding: utf-8 -*-
"""agent_tools.office_gen — 办公文件生成与读取（v1.0.313 起，v1.0.804 大幅增强）
================================================================================
create_excel / create_docx / create_pptx：agent 直接产出**可验收交付物**（不只是建议）。
read_office_file：反过来读已有 docx/xlsx/pptx 的结构，让"改一份现成的文件"成为可能。

统一落「产物库/产出/」，写台账（append_ledger），依赖 openpyxl/python-docx/python-pptx
（构建 venv 与 exe hiddenimports 均已包含）。

v1.0.804（用户："多增加一些办公类处理的 skill 或者插件，word/excel/ppt 这类的，
特别是提高模型处理这些的能力"）——三件套原先只能出"能看"的骨架：Excel 只有表头加粗、
Word 只有标题/正文/表格、PPT 只有标题+要点。真实办公交付物需要的是**格式表达力**：

  Excel：数字格式（金额/百分比/日期）、列宽、合并单元格、单元格对齐/换行、边框、
         自动筛选、图表（柱/条/线/饼/面积）、行高、表头冻结与配色。
  Word ：h1-h4、正文对齐/首行缩进、行内富文本（粗/斜/下划线/颜色/字号）、
         有序无序列表（多级）、表格（表头底色/合并/列宽/对齐）、图片+图注、
         分页符、目录域、引用块、代码块、页眉页脚+页码、纸张方向与页边距。
  PPT  ：7 种版式（封面/目录/章节/标题内容/双栏/对比/图文/仅标题/空白）、
         表格、图片、演讲者备注、字号自适配、主题强调色。

参数一律**可选且向后兼容**：老调用（只给 rows / blocks / slides）行为不变，
测试与存量技能无需改动。每个 create_* 都拆成小 helper，单函数控制在 100 行内
（构建门禁的巨型函数棘轮不认"这次例外"）。
"""
import os

from core.logging import log_event
from core.paths import ws_sub
from core.workspace_io import append_ledger

_OUT_SUB = "产出"

# 表头默认配色（与界面主色同源）。允许调用方覆盖，便于贴合用户公司模板。
_DEFAULT_HEADER_FILL = "2563EB"

# 数字格式预设：模型只需给预设名，不必记 Excel 的格式串。
_NUM_FORMATS = {
    "money": '#,##0.00',
    "money0": '#,##0',
    "percent": '0.00%',
    "percent0": '0%',
    "date": 'yyyy-mm-dd',
    "datetime": 'yyyy-mm-dd hh:mm',
    "int": '0',
    "text": '@',
    "sci": '0.00E+00',
}


def _out_path(filename):
    safe = os.path.basename(str(filename or "").strip()) or "未命名"
    root = ws_sub(_OUT_SUB)
    return os.path.join(root, safe), root, safe


def _ok(path, extra=None):
    out = {"ok": True, "path": path, "size": os.path.getsize(path)}
    if extra:
        out.update(extra)
    append_ledger(_OUT_SUB, os.path.basename(path), source="office_gen")
    return out


def _err(msg):
    return {"ok": False, "error": msg}


def _ensure_ext(safe, root, ext):
    """补扩展名（用户/模型常只给"月度报表"这种裸名）。返回 (path, safe)。"""
    if not safe.lower().endswith(ext):
        safe += ext
    return os.path.join(root, safe), safe


# ══════════════════════════ Excel ══════════════════════════

def _xl_apply_columns(ws, cols):
    """列宽 / 数字格式 / 对齐 / 换行（columns=[{width, number_format, align, wrap}]）。"""
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter
    if not isinstance(cols, list):
        return
    for ci, c in enumerate(cols, 1):
        if not isinstance(c, dict):
            continue
        letter = get_column_letter(ci)
        w = c.get("width")
        if isinstance(w, (int, float)) and 0 < float(w) <= 200:
            ws.column_dimensions[letter].width = float(w)
        nf = c.get("number_format")
        if nf:
            nf = _NUM_FORMATS.get(str(nf), str(nf))
            for cell in ws[letter]:
                if cell.row == 1:      # 表头不动（文字不该被套成金额格式）
                    continue
                cell.number_format = nf
        if c.get("align") or c.get("wrap"):
            for cell in ws[letter]:
                cell.alignment = Alignment(
                    horizontal=str(c.get("align") or "general"),
                    vertical="center", wrap_text=bool(c.get("wrap")))


def _xl_style_header(ws, ncols, fill_hex, rows_len):
    """表头加粗 + 底色 + 居中；首行冻结。"""
    from openpyxl.styles import Alignment, Font, PatternFill
    if rows_len <= 1:
        return
    for ci in range(1, ncols + 1):
        cell = ws.cell(row=1, column=ci)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=str(fill_hex or _DEFAULT_HEADER_FILL))
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A2"


def _xl_autowidth(ws, rows, ncols):
    """列宽自适应（按前 50 行内容估宽，8~48 封顶）——仅在没显式给 width 时兜底。"""
    from openpyxl.utils import get_column_letter
    for ci in range(1, ncols + 1):
        width = 8
        for row in rows[:50]:
            v = row[ci - 1] if ci - 1 < len(row) else ""
            width = max(width, min(len(str(v)) * 1.6 + 2, 48))
        ws.column_dimensions[get_column_letter(ci)].width = width


def _xl_add_chart(ws, spec, default_anchor):
    """往工作表加图表。spec={type,title,data_range,cats_range,anchor,width,height}。
    data_range/cats_range 用 Excel 常规区间写法（如 "B2:B10"），不跨表。"""
    from openpyxl.chart import AreaChart, BarChart, LineChart, PieChart, Reference
    kind = str(spec.get("type") or "bar").strip().lower()
    maker = {"bar": BarChart, "column": BarChart, "line": LineChart,
             "pie": PieChart, "area": AreaChart}.get(kind)
    if not maker:
        return f"不支持的图表类型 {kind}（可选 bar/column/line/pie/area）"
    dr = str(spec.get("data_range") or "").strip()
    if ":" not in dr:
        return "图表 data_range 需形如 B2:B10"

    def _ref(rng, col_axis):
        a, b = rng.split(":", 1)
        ca = ws[a].column
        ra = ws[a].row
        cb = ws[b].column
        rb = ws[b].row
        return Reference(ws, min_col=min(ca, cb), min_row=min(ra, rb),
                         max_col=max(ca, cb), max_row=max(ra, rb))

    try:
        ch = maker()
        ch.title = str(spec.get("title") or "")
        data = _ref(dr, "y")
        ch.add_data(data, titles_from_data=bool(spec.get("titles_from_data")))
        cr = str(spec.get("cats_range") or "").strip()
        if ":" in cr:
            ch.set_categories(_ref(cr, "x"))
        if kind == "pie":
            ch.height, ch.width = 8, 12
        else:
            ch.height = float(spec.get("height") or 8)
            ch.width = float(spec.get("width") or 16)
        if kind in ("bar", "column"):
            ch.type = "col" if kind == "column" else str(spec.get("dir") or "col")
            ch.style = 10
        ws.add_chart(ch, str(spec.get("anchor") or default_anchor))
        return None
    except Exception as e:  # noqa: BLE001
        return f"图表添加失败：{e}"


def _xl_build_sheet(wb, sh, si):
    """建一张表并应用样式。返回 (ws, 行数, 错误文本)。"""
    from openpyxl.styles import Alignment
    if not isinstance(sh, dict) or not isinstance(sh.get("rows"), list) or not sh["rows"]:
        return None, 0, f"sheets[{si}] 缺少 rows（二维数组）"
    name = str(sh.get("name") or f"Sheet{si + 1}")[:31]
    ws = wb.create_sheet(title=name)
    rows = sh["rows"]
    for ri, row in enumerate(rows, 1):
        if not isinstance(row, (list, tuple)):
            return None, 0, f"sheets[{si}].rows[{ri - 1}] 应为数组"
        for ci, val in enumerate(row, 1):
            ws.cell(row=ri, column=ci, value=val)
    ncols = max(len(r) for r in rows if isinstance(r, (list, tuple))) if rows else 1
    if sh.get("freeze_header", True):
        _xl_style_header(ws, ncols, sh.get("header_fill"), len(rows))
    # 合并单元格（先合并再套样式，否则样式只落在左上角）
    for rng in (sh.get("merges") or []):
        try:
            ws.merge_cells(str(rng))
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] Excel 合并 {rng} 失败（忽略）：{e}")
    _xl_apply_columns(ws, sh.get("columns"))
    # 没显式给列宽的表才走自适应——显式宽度是用户意图，不该被覆盖
    if not isinstance(sh.get("columns"), list):
        _xl_autowidth(ws, rows, ncols)
    for ridx, h in (sh.get("row_heights") or {}).items():
        try:
            ws.row_dimensions[int(ridx)].height = float(h)
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] Excel 行高 {ridx} 设置失败（忽略）：{e}")
    if sh.get("wrap_all"):
        for row in ws.iter_rows(min_row=1, max_row=len(rows), max_col=ncols):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    if sh.get("auto_filter") and len(rows) > 1:
        ws.auto_filter.ref = f"A1:{ws.cell(row=len(rows), column=ncols).coordinate}"
    # 图表（默认锚在数据右侧两列处）
    anchor0 = f"{ws.cell(row=1, column=ncols + 2).coordinate}"
    for ch in (sh.get("charts") or []):
        if isinstance(ch, dict):
            bad = _xl_add_chart(ws, ch, anchor0)
            if bad:
                log_event(f"[office] {bad}")
    return ws, len(rows), None


def create_excel(args, cfg=None):
    """生成 .xlsx。

    必填：filename、sheets（数组）。每个 sheet：
      {name, rows:[[...]], freeze_header(True), header_fill, columns:[{width,number_format,align,wrap}],
       merges:["A1:C1"], row_heights:{1:28}, auto_filter, wrap_all,
       charts:[{type:"bar|column|line|pie|area", title, data_range:"B2:B10", cats_range:"A2:A10",
                anchor:"E2", width, height}]}
    单元格可直接写公式字符串（"=SUM(B2:B3)"）。number_format 支持预设名：
      money/money0/percent/percent0/date/datetime/int/text/sci，也可直接给 Excel 格式串。
    """
    try:
        from openpyxl import Workbook
    except Exception as e:  # noqa: BLE001
        return _err(f"openpyxl 不可用：{e}")
    sheets = args.get("sheets")
    path, root, safe = _out_path(args.get("filename"))
    path, safe = _ensure_ext(safe, root, ".xlsx")
    if not isinstance(sheets, list) or not sheets:
        return _err("缺少必填参数：sheets（数组，每项 {name, rows}）")
    wb = Workbook()
    wb.remove(wb.active)
    total_rows = 0
    for si, sh in enumerate(sheets):
        _ws, n, bad = _xl_build_sheet(wb, sh, si)
        if bad:
            return _err(bad)
        total_rows += n
    try:
        wb.save(path)
    except Exception as e:  # noqa: BLE001
        return _err(f"保存失败：{e}")
    log_event(f"[office] create_excel -> {path}（{len(sheets)} 表 {total_rows} 行）")
    return _ok(path, {"sheets": len(sheets), "rows": total_rows})


# ══════════════════════════ Word ══════════════════════════

_DOCX_ALIGN = {"left": 0, "center": 1, "right": 2, "justify": 3}


def _docx_apply_runs(para, block, docx_mod, Pt):
    """把 block 的富文本落到段落：runs=[{text,bold,italic,underline,color,size}]，
    没给 runs 时用 block 级 bold/italic/color/size 作用于整段 text。"""
    runs = block.get("runs")
    if isinstance(runs, list) and runs:
        for r in runs:
            if not isinstance(r, dict):
                continue
            run = para.add_run(str(r.get("text", "")))
            if r.get("bold"):
                run.bold = True
            if r.get("italic"):
                run.italic = True
            if r.get("underline"):
                run.underline = True
            if r.get("color"):
                run.font.color.rgb = docx_mod.shared.RGBColor.from_string(
                    str(r["color"]).lstrip("#").upper())
            if r.get("size") or r.get("size_pt"):
                run.font.size = Pt(float(r.get("size") or r.get("size_pt")))
        return
    text = str(block.get("text", ""))
    if not text:
        return
    run = para.add_run(text)
    if block.get("bold"):
        run.bold = True
    if block.get("italic"):
        run.italic = True
    if block.get("color"):
        run.font.color.rgb = docx_mod.shared.RGBColor.from_string(
            str(block["color"]).lstrip("#").upper())
    if block.get("size") or block.get("size_pt"):
        run.font.size = Pt(float(block.get("size") or block.get("size_pt")))


def _docx_para(doc, block, docx_mod, Pt):
    """普通段落 / 引用块 / 代码块（带对齐、缩进、行内富文本）。"""
    para = doc.add_paragraph()
    al = _DOCX_ALIGN.get(str(block.get("align") or "").lower())
    if al is not None:
        para.alignment = al
    if block.get("indent_first") is not None:
        para.paragraph_format.first_line_indent = Pt(float(block["indent_first"]))
    if block.get("space_after") is not None:
        para.paragraph_format.space_after = Pt(float(block["space_after"]))
    _docx_apply_runs(para, block, docx_mod, Pt)
    t = str(block.get("type") or "p")
    if t == "quote":
        para.style = "Intense Quote"
    elif t == "code":
        para.style = "No Spacing"
        for run in para.runs:
            run.font.name = "Consolas"
            run.font.size = Pt(float(block.get("size") or 9.5))
    elif not block.get("size") and not block.get("size_pt") and not block.get("runs"):
        # 只在「整段统一字号」的场景兜默认 11pt。带 runs 的段落里每个 run 各有
        # size（甚至有的不设、靠样式继承），这里再统一覆写会把富文本字号全冲成 11
        # ——实测 [{"size":15}] 写进去读回来是 11.0，正是这一句干的。
        for run in para.runs:
            run.font.size = Pt(11)


def _docx_list(doc, block, style, docx_mod, Pt):
    """列表项：level 控制多级缩进（python-docx 用 List Bullet 2/3 表达层级）。"""
    lvl = int(block.get("level") or 0)
    name = style if lvl <= 0 else f"{style} {min(lvl + 1, 3)}"
    try:
        para = doc.add_paragraph(style=name)
    except KeyError:
        para = doc.add_paragraph(style=style)
    _docx_apply_runs(para, block, docx_mod, Pt)
    return para


def _docx_table(doc, block, bi):
    """表格：首行加粗+底色、列宽、单元格对齐、合并（merges=["0,0:0,2"] 行列闭区间）。"""
    rows = block.get("rows")
    if not isinstance(rows, list) or len(rows) < 1:
        return f"blocks[{bi}] table 需要 rows（二维数组，首行为表头）"
    cols = max(len(r) for r in rows)
    tb = doc.add_table(rows=len(rows), cols=cols)
    tb.style = str(block.get("style") or "Table Grid")
    for ri, row in enumerate(rows):
        for ci in range(cols):
            cell = tb.cell(ri, ci)
            cell.text = str(row[ci]) if ci < len(row) else ""
            para = cell.paragraphs[0]
            if ri == 0 and block.get("header_center", True):
                para.alignment = 1
            if block.get("align"):
                a = _DOCX_ALIGN.get(str(block["align"]).lower())
                if a is not None:
                    para.alignment = a
            if ri == 0:
                for run in para.runs or [para.add_run("")]:
                    run.font.bold = True
    # 表头底色（shading 需走 OXML，python-docx 无公开 API）
    fill = block.get("header_fill")
    if fill and len(rows) >= 1:
        try:
            from docx.oxml import OxmlElement
            from docx.oxml.ns import qn
            for ci in range(cols):
                tcPr = tb.cell(0, ci)._tc.get_or_add_tcPr()
                shd = OxmlElement("w:shd")
                shd.set(qn("w:val"), "clear")
                shd.set(qn("w:fill"), str(fill).lstrip("#").upper())
                tcPr.append(shd)
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] Word 表头底色设置失败（忽略）：{e}")
    for spec in (block.get("merges") or []):
        try:
            a, b = str(spec).split(":")
            r1, c1 = (int(x) for x in a.split(","))
            r2, c2 = (int(x) for x in b.split(","))
            tb.cell(r1, c1).merge(tb.cell(r2, c2))
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] Word 合并 {spec} 失败（忽略）：{e}")
    widths = block.get("col_widths")
    if isinstance(widths, list):
        from docx.shared import Inches
        for ci, w in enumerate(widths):
            if ci >= cols:
                break
            try:
                for row in tb.rows:
                    row.cells[ci].width = Inches(float(w))
            except Exception as e:  # noqa: BLE001
                log_event(f"[office] Word 列宽 {ci} 设置失败（忽略）：{e}")
    return None


def _docx_page_setup(doc, page):
    """纸张方向与页边距（page={orientation:"portrait|landscape", margins_in:{top,right,bottom,left}}）。"""
    if not isinstance(page, dict):
        return
    from docx.enum.section import WD_ORIENT
    from docx.shared import Inches
    for sec in doc.sections:
        if str(page.get("orientation") or "").lower() == "landscape":
            sec.orientation = WD_ORIENT.LANDSCAPE
            w, h = sec.page_width, sec.page_height
            if w and h and w < h:
                sec.page_width, sec.page_height = h, w
        m = page.get("margins_in")
        if isinstance(m, dict):
            for k in ("top", "bottom", "left", "right"):
                if m.get(k) is not None:
                    setattr(sec, f"{k}_margin", Inches(float(m[k])))


def _docx_header_footer(doc, header_text, footer_text, page_number):
    """页眉/页脚 + 可选页码域（PAGE）。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    for sec in doc.sections:
        if header_text:
            sec.header.paragraphs[0].text = str(header_text)
            sec.header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        if footer_text or page_number:
            p = sec.footer.paragraphs[0]
            if footer_text:
                p.text = str(footer_text) + ("　　" if page_number else "")
            if page_number:
                try:
                    from docx.oxml import OxmlElement
                    from docx.oxml.ns import qn
                    run = p.add_run()
                    fld = OxmlElement("w:fldSimple")
                    fld.set(qn("w:instr"), "PAGE")
                    run._r.addnext(fld)
                except Exception as e:  # noqa: BLE001
                    log_event(f"[office] Word 页码域插入失败（忽略）：{e}")
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER


def create_docx(args, cfg=None):
    """生成 .docx。

    必填：filename、blocks（数组）。block 通用字段：
      type: h1|h2|h3|h4|p|bullet|number|table|image|page_break|toc|quote|code|hr
      text / rows / path / level / align(left|center|right|justify) / bold / italic /
      color("#RRGGBB") / size_pt / indent_first / space_after / runs:[{text,bold,italic,underline,color,size}]
    可选：page={orientation,margins_in:{top,right,bottom,left}}、
          header、footer、page_number(True)、title(文档标题，写入核心属性)。
    """
    try:
        import docx
        from docx.shared import Pt
    except Exception as e:  # noqa: BLE001
        return _err(f"python-docx 不可用：{e}")
    blocks = args.get("blocks")
    path, root, safe = _out_path(args.get("filename"))
    path, safe = _ensure_ext(safe, root, ".docx")
    if not isinstance(blocks, list) or not blocks:
        return _err("缺少必填参数：blocks（数组，每项 {type, text} 或 {type:'table', rows}）")
    doc = docx.Document()
    _docx_page_setup(doc, args.get("page"))
    if args.get("title"):
        try:
            doc.core_properties.title = str(args["title"])[:200]
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] Word 文档标题属性设置失败（忽略）：{e}")
    for bi, b in enumerate(blocks):
        if not isinstance(b, dict):
            return _err(f"blocks[{bi}] 应为对象")
        t = str(b.get("type", "p"))
        text = str(b.get("text", ""))
        if t in ("h1", "h2", "h3", "h4"):
            para = doc.add_heading("", level=int(t[1]))
            _docx_apply_runs(para, b, docx, Pt)
        elif t == "bullet":
            _docx_list(doc, b, "List Bullet", docx, Pt)
        elif t == "number":
            _docx_list(doc, b, "List Number", docx, Pt)
        elif t == "table":
            bad = _docx_table(doc, b, bi)
            if bad:
                return _err(bad)
        elif t == "image":
            _docx_image(doc, b, bi)
        elif t == "page_break":
            doc.add_page_break()
        elif t == "toc":
            _docx_toc(doc, text)
        elif t == "hr":
            doc.add_paragraph("─" * 40)
        else:
            _docx_para(doc, b, docx, Pt)
    _docx_header_footer(doc, args.get("header"), args.get("footer"),
                        bool(args.get("page_number")))
    try:
        doc.save(path)
    except Exception as e:  # noqa: BLE001
        return _err(f"保存失败：{e}")
    log_event(f"[office] create_docx -> {path}（{len(blocks)} 块）")
    return _ok(path, {"blocks": len(blocks)})


def _docx_image(doc, block, bi):
    """插图 + 可选图注。path 支持产物库内相对路径或绝对路径；width_in 控制宽度。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches
    p = str(block.get("path") or "").strip()
    if not p:
        return
    try:
        target = p if os.path.isabs(p) else os.path.join(ws_sub(""), p)
        kw = {}
        if block.get("width_in"):
            kw["width"] = Inches(float(block["width_in"]))
        doc.add_picture(target, **kw)
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        if block.get("text"):
            cap = doc.add_paragraph(str(block["text"]))
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            for run in cap.runs:
                run.italic = True
    except Exception as e:  # noqa: BLE001
        log_event(f"[office] Word 插图 blocks[{bi}] 失败（忽略）：{e}")


def _docx_toc(doc, text):
    """插入目录域（Word 打开后按 F9/打印时自动生成，Python 侧无法预先渲染）。"""
    try:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        if text:
            doc.add_paragraph(str(text))
        para = doc.add_paragraph()
        run = para.add_run()
        fld = OxmlElement("w:fldSimple")
        fld.set(qn("w:instr"), 'TOC \\o "1-3" \\h \\z \\u')
        inner = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = "（右键「更新域」生成目录）"
        inner.append(t)
        fld.append(inner)
        run._r.addnext(fld)
    except Exception as e:  # noqa: BLE001
        log_event(f"[office] Word 目录域插入失败（忽略）：{e}")


# ══════════════════════════ PPT ══════════════════════════

# 版式名 → python-pptx 默认模板的 layout 下标
_PPT_LAYOUTS = {
    "title": 0, "content": 1, "section": 2, "two_content": 3,
    "comparison": 4, "title_only": 5, "blank": 6,
    "caption": 7, "picture": 8,
}


def _ppt_fill_bullets(tf, bullets, size_hint=None):
    """往占位符文本框填要点，支持 {text, level} 形式的层级。"""
    from pptx.util import Pt
    tf.word_wrap = True
    for i, b in enumerate(bullets):
        if isinstance(b, dict):
            txt, lvl = str(b.get("text", "")), int(b.get("level") or 0)
        else:
            txt, lvl = str(b), 0
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = txt
        para.level = max(0, min(lvl, 4))
        try:
            if size_hint:
                para.font.size = Pt(size_hint)
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] PPT 字号设置失败（忽略）：{e}")


def _ppt_table(slide, spec):
    """在幻灯片上加表格。spec={rows:[[...]], left_in, top_in, width_in, height_in}。"""
    from pptx.util import Inches
    rows = spec.get("rows")
    if not isinstance(rows, list) or not rows:
        return
    nrows, ncols = len(rows), max(len(r) for r in rows)
    left = Inches(float(spec.get("left_in") or 0.6))
    top = Inches(float(spec.get("top_in") or 1.8))
    width = Inches(float(spec.get("width_in") or 8.4))
    height = Inches(float(spec.get("height_in") or max(0.6, 0.4 * nrows)))
    shape = slide.shapes.add_table(nrows, ncols, left, top, width, height)
    tb = shape.table
    for ri, row in enumerate(rows):
        for ci in range(ncols):
            tb.cell(ri, ci).text = str(row[ci]) if ci < len(row) else ""


def _ppt_picture(slide, spec):
    """插图（spec={path, left_in, top_in, width_in}）。"""
    from pptx.util import Inches
    p = str(spec.get("path") or "").strip()
    if not p:
        return
    target = p if os.path.isabs(p) else os.path.join(ws_sub(""), p)
    kw = {"left": Inches(float(spec.get("left_in") or 1.0)),
          "top": Inches(float(spec.get("top_in") or 1.8))}
    if spec.get("width_in"):
        kw["width"] = Inches(float(spec["width_in"]))
    try:
        slide.shapes.add_picture(target, **kw)
    except Exception as e:  # noqa: BLE001
        log_event(f"[office] PPT 插图失败（忽略）：{e}")


def _ppt_one_slide(prs, s, si, default_title_slide):
    """按 layout 建一页并填内容。返回 slide。"""
    name = str(s.get("layout") or ("title" if (si == 0 and default_title_slide) else "content"))
    layout = prs.slide_layouts[_PPT_LAYOUTS.get(name, 1)]
    slide = prs.slides.add_slide(layout)
    title = str(s.get("title", f"第 {si + 1} 页"))
    if slide.shapes.title is not None:
        slide.shapes.title.text = title
    bullets = s.get("bullets") or []
    sub = str(s.get("subtitle") or "")
    if name in ("title", "section"):
        body = sub or "\n".join(str(b) for b in bullets[:3])
        if body and len(slide.placeholders) > 1:
            slide.placeholders[1].text = body
    elif name == "two_content":
        left = s.get("left") or bullets
        right = s.get("right") or []
        if len(slide.placeholders) > 2:
            _ppt_fill_bullets(slide.placeholders[1].text_frame, left, s.get("size_pt"))
            _ppt_fill_bullets(slide.placeholders[2].text_frame, right, s.get("size_pt"))
    elif len(slide.placeholders) > 1:
        _ppt_fill_bullets(slide.placeholders[1].text_frame, bullets, s.get("size_pt"))
    if isinstance(s.get("table"), dict):
        _ppt_table(slide, s["table"])
    if isinstance(s.get("image"), dict):
        _ppt_picture(slide, s["image"])
    if s.get("notes"):
        slide.notes_slide.notes_text_frame.text = str(s["notes"])[:1000]
    return slide


def create_pptx(args, cfg=None):
    """生成 .pptx。

    必填：filename、slides（数组）。每页：
      {layout:"title|section|content|two_content|comparison|title_only|blank|picture",
       title, subtitle, bullets:[...] 或 [{text,level}], left/right(two_content 双栏),
       table:{rows,left_in,top_in,width_in,height_in}, image:{path,left_in,top_in,width_in},
       notes, size_pt}
    title_slide（默认 True）：首页用标题版式。size_pt：正文字号（不填按版式默认）。
    """
    try:
        from pptx import Presentation
    except Exception as e:  # noqa: BLE001
        return _err(f"python-pptx 不可用：{e}")
    slides = args.get("slides")
    path, root, safe = _out_path(args.get("filename"))
    path, safe = _ensure_ext(safe, root, ".pptx")
    if not isinstance(slides, list) or not slides:
        return _err("缺少必填参数：slides（数组，每项 {title, bullets}）")
    prs = Presentation()
    for si, s in enumerate(slides):
        if not isinstance(s, dict):
            return _err(f"slides[{si}] 应为对象")
        _ppt_one_slide(prs, s, si, args.get("title_slide", True))
    try:
        prs.save(path)
    except Exception as e:  # noqa: BLE001
        return _err(f"保存失败：{e}")
    log_event(f"[office] create_pptx -> {path}（{len(slides)} 页）")
    return _ok(path, {"slides": len(slides)})


# ══════════════════════════ 读取已有文件 ══════════════════════════

def _read_xlsx(path, max_rows):
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = []
        for ri, row in enumerate(ws.iter_rows(values_only=True), 1):
            if ri > max_rows:
                break
            rows.append(["" if v is None else v for v in row])
        out.append({"name": ws.title, "rows": rows,
                    "dims": f"{ws.max_row}x{ws.max_column}"})
    return out


def _read_docx(path, max_rows):
    import docx
    d = docx.Document(path)
    blocks = []
    for p in d.paragraphs:
        if not (p.text or "").strip():
            continue
        style = (p.style.name or "").lower()
        kind = "p"
        if style.startswith("heading"):
            lvl = "".join(ch for ch in style if ch.isdigit()) or "1"
            kind = "h" + lvl
        elif "bullet" in style or "list" in style:
            kind = "bullet"
        blocks.append({"type": kind, "text": p.text})
        if len(blocks) >= max_rows:
            break
    tables = []
    for tb in d.tables[:5]:
        rows = []
        for r in tb.rows[:max_rows]:
            rows.append([c.text for c in r.cells])
        tables.append(rows)
    return blocks, tables


def _read_pptx(path, max_rows):
    from pptx import Presentation
    prs = Presentation(path)
    out = []
    for i, s in enumerate(prs.slides, 1):
        if i > max_rows:
            break
        title = s.shapes.title.text if s.shapes.title is not None else ""
        texts = []
        for sh in s.shapes:
            if sh.has_text_frame and sh != s.shapes.title:
                t = (sh.text_frame.text or "").strip()
                if t:
                    texts.append(t)
        note = ""
        try:
            if s.has_notes_slide:
                note = (s.notes_slide.notes_text_frame.text or "").strip()[:300]
        except Exception as e:  # noqa: BLE001
            log_event(f"[office] 读 PPT 备注失败（忽略）：{e}")
        out.append({"page": i, "title": title, "texts": texts, "notes": note})
    return out


def read_office_file(args, cfg=None):
    """读取已有 .xlsx/.docx/.pptx 的结构（用于"在现成文件上改/续写"）。

    必填：path（产物库相对路径或绝对路径）。可选 max_rows（默认 200，防超长文件撑爆上下文）。
    返回 {ok, kind, path, ...}：xlsx→sheets（含 rows 二维值）、docx→blocks+tables、pptx→slides。
    """
    raw = str(args.get("path") or "").strip()
    if not raw:
        return _err("缺少必填参数：path")
    path = raw if os.path.isabs(raw) else os.path.join(ws_sub(""), raw)
    if not os.path.isfile(path):
        return _err(f"文件不存在：{path}")
    ext = os.path.splitext(path)[1].lower()
    try:
        max_rows = max(1, min(int(args.get("max_rows") or 200), 2000))
    except Exception:  # noqa: BLE001
        max_rows = 200
    try:
        if ext == ".xlsx":
            return {"ok": True, "kind": "xlsx", "path": path,
                    "sheets": _read_xlsx(path, max_rows)}
        if ext == ".docx":
            blocks, tables = _read_docx(path, max_rows)
            return {"ok": True, "kind": "docx", "path": path,
                    "blocks": blocks, "tables": tables}
        if ext == ".pptx":
            return {"ok": True, "kind": "pptx", "path": path,
                    "slides": _read_pptx(path, max_rows)}
        return _err(f"不支持的文件类型 {ext}（支持 .xlsx/.docx/.pptx）")
    except Exception as e:  # noqa: BLE001
        return _err(f"读取失败：{e}")
