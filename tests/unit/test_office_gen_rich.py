# -*- coding: utf-8 -*-
"""tests/unit/test_office_gen_rich.py — v1.0.804 办公三件套增强行为锁。

用户需求原话：「多增加一些办公类处理的 skill 或者插件 word excel ppt 这类的，
特别是提高模型处理这些的能力」。

v1.0.313 到 v1.0.803 之间，create_excel/docx/pptx 只能出「能看」的骨架：
Excel 只有表头加粗、Word 只有标题/正文/表格、PPT 只有标题+要点。本版把它们扩到
**能交出活**——数字格式/合并/图表、富文本/分页/页眉页脚/目录、多版式/表格/备注，
并新增 read_office_file 读回已有文件（此前只能生成不能改）。

本文件锁的是「参数真的落到了文件里」，不是「函数没抛异常」：每个断言都重新打开
产出的文件读属性。只有这样才能拦住「参数收了但忘了用」这类静默失效——本项目
已经踩过太多次（判据算出来了却没进判定）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from core import paths as P                       # noqa: E402
import agent_tools.office_gen as OG               # noqa: E402


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    """产物库指到临时目录（office_gen 全部落 产物库/产出/）。"""
    monkeypatch.setattr(P, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(OG, "append_ledger", lambda *a, **k: None)
    out = os.path.join(str(tmp_path), "产出")
    os.makedirs(out, exist_ok=True)
    return out


def _open(path):
    """按扩展名打开产出文件（断言要读回真实文件，不看返回值）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        from openpyxl import load_workbook
        return load_workbook(path)
    if ext == ".docx":
        import docx
        return docx.Document(path)
    if ext == ".pptx":
        from pptx import Presentation
        return Presentation(path)
    raise AssertionError(ext)


# ══════════════════════════ Excel ══════════════════════════

def test_excel_columns_number_format_and_width(ws):
    """columns 的 number_format/width/align/wrap 必须真落到单元格上（且不套表头）。"""
    r = OG.create_excel({
        "filename": "cols",
        "sheets": [{
            "name": "明细",
            "rows": [["项目", "金额", "占比"], ["A", 1234.5, 0.25], ["B", 99, 0.75]],
            "columns": [{"width": 22},
                        {"number_format": "money"},
                        {"number_format": "percent", "align": "right", "wrap": True}],
        }],
    })
    assert r["ok"], r
    wb = _open(r["path"])
    sh = wb["明细"]
    assert sh.column_dimensions["A"].width == 22
    assert sh["B2"].number_format == "#,##0.00", "预设名 money 要翻成真格式串"
    assert sh["C2"].number_format == "0.00%"
    assert sh["C2"].alignment.wrap_text is True
    assert sh["C2"].alignment.horizontal == "right"
    assert sh["B1"].number_format != "#,##0.00", "表头是文字，不该被套金额格式"


def test_excel_merges_row_heights_autofilter(ws):
    r = OG.create_excel({
        "filename": "misc",
        "sheets": [{
            "rows": [["标题", "", ""], ["k", "v", "n"], [1, 2, 3]],
            "freeze_header": False,
            "merges": ["A1:C1"],
            "row_heights": {"1": 30},
            "auto_filter": True,
        }],
    })
    assert r["ok"], r
    sh = _open(r["path"]).worksheets[0]
    assert any("A1:C1" in str(m) for m in sh.merged_cells.ranges), "合并单元格没生效"
    assert sh.row_dimensions[1].height == 30
    assert sh.auto_filter.ref, "auto_filter 应设上筛选区间"


def test_excel_chart_is_embedded(ws):
    """图表必须真嵌进工作表（openpyxl 里 chart 挂在 ws._charts）。"""
    r = OG.create_excel({
        "filename": "chart",
        "sheets": [{
            "rows": [["月", "额"], ["1月", 10], ["2月", 20]],
            "charts": [{"type": "column", "title": "月度", "data_range": "B2:B3",
                        "cats_range": "A2:A3", "anchor": "E2"}],
        }],
    })
    assert r["ok"], r
    sh = _open(r["path"]).worksheets[0]
    assert len(getattr(sh, "_charts", [])) == 1, "图表没写进文件"


def test_excel_chart_bad_spec_does_not_break_file(ws):
    """图表参数写错只该丢一个图，不该让整份报表生不出来。"""
    r = OG.create_excel({
        "filename": "badchart",
        "sheets": [{"rows": [["a", "b"], [1, 2]],
                    "charts": [{"type": "nope"}, {"type": "bar", "data_range": "no-colon"}]}],
    })
    assert r["ok"], "坏图表参数不得影响主流程"
    assert len(getattr(_open(r["path"]).worksheets[0], "_charts", [])) == 0


def test_excel_formula_string_is_kept(ws):
    """公式以字符串写入（=SUM(...)）——openpyxl data_only=False 读回来仍是公式。"""
    r = OG.create_excel({"filename": "f", "sheets": [{"rows": [["x"], [1], [2], ["=SUM(A2:A3)"]]}]})
    assert r["ok"], r
    sh = _open(r["path"]).worksheets[0]
    assert str(sh["A4"].value) == "=SUM(A2:A3)"


def test_excel_missing_sheets_is_error(ws):
    assert OG.create_excel({"filename": "x"})["ok"] is False
    assert OG.create_excel({"filename": "x", "sheets": []})["ok"] is False
    assert OG.create_excel({"filename": "x", "sheets": [{"name": "s"}]})["ok"] is False


def test_excel_extension_appended(ws):
    r = OG.create_excel({"filename": "无扩展名", "sheets": [{"rows": [["a"]]}]})
    assert r["ok"] and r["path"].endswith(".xlsx"), r


# ══════════════════════════ Word ══════════════════════════

def test_docx_rich_blocks(ws):
    """标题层级 / 富文本 / 列表层级 / 引用 / 分页 / 水平线都要真出得来。"""
    r = OG.create_docx({
        "filename": "doc",
        "title": "季度报告",
        "blocks": [
            {"type": "h1", "text": "总览"},
            {"type": "h3", "text": "细分"},
            {"type": "p", "text": "正文", "align": "justify", "indent_first": 24},
            {"type": "p", "runs": [{"text": "粗", "bold": True},
                                   {"text": "斜", "italic": True, "underline": True},
                                   {"text": "红", "color": "FF0000", "size": 15}]},
            {"type": "bullet", "text": "一级"},
            {"type": "bullet", "text": "二级", "level": 1},
            {"type": "number", "text": "步骤"},
            {"type": "quote", "text": "引用"},
            {"type": "code", "text": "print(1)"},
            {"type": "page_break"},
            {"type": "hr"},
        ],
    })
    assert r["ok"], r
    d = _open(r["path"])
    styles = [(p.style.name or "").lower() for p in d.paragraphs]
    assert any(s == "heading 1" for s in styles), styles
    assert any(s == "heading 3" for s in styles), styles
    assert any("quote" in s for s in styles), styles
    assert any("list bullet" in s for s in styles), styles
    assert any("list number" in s for s in styles), styles
    # 富文本三段的属性要各自成立
    rich = next(p for p in d.paragraphs if p.text.startswith("粗斜红"))
    assert rich.runs[0].bold is True
    assert rich.runs[1].italic is True and rich.runs[1].underline is True
    assert rich.runs[2].font.size.pt == 15
    assert str(rich.runs[2].font.color.rgb).upper().endswith("FF0000")
    # 分页符：文档里应出现一个 w:br type=page
    xml = d.element.xml
    assert 'w:type="page"' in xml, "分页符没写进文档"
    assert d.core_properties.title == "季度报告"


def test_docx_table_header_fill_merge_and_widths(ws):
    r = OG.create_docx({
        "filename": "tb",
        "blocks": [{"type": "table",
                    "rows": [["列1", "列2", "列3"], ["a", "b", "c"]],
                    "header_fill": "00FF00",
                    "col_widths": [1.5, 1.0, 1.0],
                    "merges": ["0,0:0,1"]}],
    })
    assert r["ok"], r
    d = _open(r["path"])
    tb = d.tables[0]
    # 合并后 (0,0) 的 text 会带上被并进来的那段（python-docx 拼成一串），首行仍是列1
    assert tb.cell(0, 0).text.splitlines()[0] == "列1"
    assert "w:fill" in tb.cell(0, 0)._tc.xml, "表头底色没写进单元格"
    # 合并后 (0,0) 与 (0,1) 是同一个 cell 对象
    assert tb.cell(0, 0)._tc is tb.cell(0, 1)._tc, "合并没生效"


def test_docx_page_setup_header_footer(ws):
    r = OG.create_docx({
        "filename": "pg",
        "blocks": [{"type": "p", "text": "x"}],
        "page": {"orientation": "landscape", "margins_in": {"top": 2, "left": 1.5}},
        "header": "页眉文字",
        "footer": "页脚",
        "page_number": True,
    })
    assert r["ok"], r
    d = _open(r["path"])
    sec = d.sections[0]
    assert sec.page_width > sec.page_height, "横向纸张应宽 > 高"
    assert sec.top_margin.inches == pytest.approx(2, abs=0.01)
    assert d.sections[0].header.paragraphs[0].text == "页眉文字"
    assert "页脚" in d.sections[0].footer.paragraphs[0].text
    assert "PAGE" in d.sections[0].footer.paragraphs[0]._p.xml, "页码域没插入"


def test_docx_toc_field(ws):
    r = OG.create_docx({"filename": "toc",
                        "blocks": [{"type": "h1", "text": "一"},
                                   {"type": "toc", "text": "目录"}]})
    assert r["ok"], r
    assert "TOC" in _open(r["path"]).element.xml, "目录域没插入"


def test_docx_image_missing_file_is_skipped(ws):
    """插图失败只留痕，不能把整篇文档搞挂（用户文档里有别的正经内容）。"""
    r = OG.create_docx({"filename": "img",
                        "blocks": [{"type": "p", "text": "前"},
                                   {"type": "image", "path": "不存在.png", "text": "图注"},
                                   {"type": "p", "text": "后"}]})
    assert r["ok"], r
    texts = [p.text for p in _open(r["path"]).paragraphs]
    assert "前" in texts and "后" in texts


def test_docx_missing_blocks_is_error(ws):
    assert OG.create_docx({"filename": "x"})["ok"] is False
    assert OG.create_docx({"filename": "x", "blocks": [1, 2]})["ok"] is False


# ══════════════════════════ PPT ══════════════════════════

def test_pptx_layouts_bullets_table_image_notes(ws):
    r = OG.create_pptx({
        "filename": "deck",
        "slides": [
            {"layout": "title", "title": "封面", "subtitle": "副标题"},
            {"layout": "section", "title": "第一部分"},
            {"layout": "content", "title": "要点",
             "bullets": ["a", {"text": "b", "level": 1}], "size_pt": 20,
             "notes": "讲稿"},
            {"layout": "two_content", "title": "双栏", "left": ["左"], "right": ["右"]},
            {"layout": "title_only", "title": "只有标题",
             "table": {"rows": [["k", "v"], ["1", "2"]]}},
        ],
    })
    assert r["ok"], r
    prs = _open(r["path"])
    assert len(prs.slides) == 5
    assert prs.slides[0].shapes.title.text == "封面"
    s2 = prs.slides[2]
    assert s2.shapes.title.text == "要点"
    assert s2.has_notes_slide and s2.notes_slide.notes_text_frame.text == "讲稿"
    # 表格真的成了 table 形状
    assert any(sh.has_table for sh in prs.slides[4].shapes), "表格没加进幻灯片"


def test_pptx_missing_slides_is_error(ws):
    assert OG.create_pptx({"filename": "x"})["ok"] is False
    assert OG.create_pptx({"filename": "x", "slides": ["不是对象"]})["ok"] is False


# ══════════════════════════ read_office_file ══════════════════════════

def test_read_back_excel(ws):
    made = OG.create_excel({"filename": "rb", "sheets": [
        {"name": "S1", "rows": [["h1", "h2"], ["v1", 2]]}]})
    r = OG.read_office_file({"path": made["path"]})
    assert r["ok"] and r["kind"] == "xlsx"
    assert r["sheets"][0]["name"] == "S1"
    assert r["sheets"][0]["rows"][1] == ["v1", 2]


def test_read_back_docx(ws):
    made = OG.create_docx({"filename": "rbd", "blocks": [
        {"type": "h2", "text": "小节"}, {"type": "p", "text": "正文"},
        {"type": "table", "rows": [["a", "b"]]}]})
    r = OG.read_office_file({"path": made["path"]})
    assert r["ok"] and r["kind"] == "docx"
    kinds = [b["type"] for b in r["blocks"]]
    assert "h2" in kinds and "p" in kinds, kinds
    assert r["tables"][0][0] == ["a", "b"]


def test_read_back_pptx(ws):
    made = OG.create_pptx({"filename": "rbp", "slides": [
        {"title": "页一", "bullets": ["要点"], "notes": "备注"}]})
    r = OG.read_office_file({"path": made["path"]})
    assert r["ok"] and r["kind"] == "pptx"
    assert r["slides"][0]["title"] == "页一"
    assert r["slides"][0]["notes"] == "备注"


def test_read_office_file_rejects_bad_input(ws):
    assert OG.read_office_file({})["ok"] is False, "缺 path 应报错"
    assert OG.read_office_file({"path": "没有这个文件.xlsx"})["ok"] is False
    # 不支持的扩展名
    p = os.path.join(ws, "a.txt")
    open(p, "w", encoding="utf-8").write("x")
    assert OG.read_office_file({"path": p})["ok"] is False
    # max_rows 非法值回落默认而不是崩
    made = OG.create_excel({"filename": "mr", "sheets": [{"rows": [["a"], [1]]}]})
    r = OG.read_office_file({"path": made["path"], "max_rows": "不是数字"})
    assert r["ok"], r


def test_read_max_rows_caps_output(ws):
    rows = [["h"]] + [[i] for i in range(50)]
    made = OG.create_excel({"filename": "cap", "sheets": [{"rows": rows}]})
    r = OG.read_office_file({"path": made["path"], "max_rows": 5})
    assert len(r["sheets"][0]["rows"]) == 5, "max_rows 必须真的截断（防超长文件撑爆上下文）"
