"""重新設計的表格樣式、合併儲存格、狀態標色、儲存格放圖，以及文字換行估計的測試。"""

from __future__ import annotations

import pytest
from pptx import Presentation
from pptx.oxml.ns import qn

from conftest import needs_soffice

from anser_report import textmetrics as tm
from anser_report.builder import SpecError, build_report
from anser_report.tables import DEFAULT_STYLE, NO_STYLE_NO_GRID, build_model, merge_style

CM = 360000


def build_table(project, table, box=("1.5cm", "4cm", "20cm", "12cm"), options=None, **payload):
    """用一張只有標題的投影片放一張表格，回傳 (建置結果, 表格圖形, 投影片)。"""
    cfg, job = project
    spec = {"slides": [{"layout": "只有標題", "placeholders": {"title": "表格"},
                        "extras": [{"box": list(box), "table": table, **payload}]}]}
    if options:
        spec["options"] = options
    result = build_report(cfg, spec, job=job)
    slide = Presentation(str(result.path)).slides[0]
    frame = next(s for s in slide.shapes if getattr(s, "has_table", False) and s.has_table)
    return result, frame, slide


def fill_of(cell):
    solid = cell._tc.tcPr.find(qn("a:solidFill"))
    return None if solid is None else solid.find(qn("a:srgbClr")).get("val")


def border_of(cell, side):
    """(顏色, 寬度 pt)；沒有線時回傳 None。"""
    line = cell._tc.tcPr.find(qn(f"a:{side}"))
    if line is None or line.find(qn("a:noFill")) is not None:
        return None
    return line.find(qn("a:solidFill")).find(qn("a:srgbClr")).get("val"), int(line.get("w")) / 12700


def run_of(cell):
    return cell.text_frame.paragraphs[0].runs[0]


def photo_id(job, page=1):
    return next(r["id"] for r in job.regions(page) if r["kind"] == "photo")


# ---------------------------------------------------------------- 文字寬度與換行
def test_char_widths_follow_arial():
    assert tm.char_width("0") == pytest.approx(0.556) and tm.char_width("i") == pytest.approx(0.222)
    assert tm.char_width("W", bold=True) == pytest.approx(0.944)
    assert tm.char_width("中") == 1.0 and tm.char_width("（") == 1.0
    assert tm.text_width("OK", 10) == pytest.approx((0.778 + 0.667) * 10)
    assert tm.text_width("OK", 10, bold=True) > tm.text_width("OK", 10)


def test_mixed_script_gap_is_counted():
    plain = tm.text_width("AB", 10) + tm.text_width("中文", 10)
    assert tm.text_width("AB中文", 10) == pytest.approx(plain + tm.MIXED_GAP * 10)
    assert tm.text_width("AB 中文", 10) == pytest.approx(plain + tm.char_width(" ") * 10)   # 有空白就不再加


def test_wrap_counts_lines():
    width = 60.0                                               # pt
    assert tm.wrap("", width, 12) == (1, None)
    assert tm.wrap("OK", width, 12) == (1, None)
    assert tm.wrap("Testing Time", width, 12, bold=True) == (2, None)       # 在空白處換行
    lines, broken = tm.wrap("Conclusion", 50.0, 12, bold=True)             # 單詞比欄寬還寬
    assert lines == 2 and broken == "Conclusion"
    lines, broken = tm.wrap("中文中文中文中文", width, 12)                    # 中文可逐字換行，不算拆詞
    assert lines == 2 and broken is None
    assert tm.wrap("a b c d e f", 5.0, 12)[0] == 6
    assert tm.line_height(10, "中文") > tm.line_height(10, "abc")


# ---------------------------------------------------------------- 資料模型
def test_build_model_places_cells_like_html():
    model = build_model([
        [{"text": "時間", "rowspan": 2}, {"text": "X1", "colspan": 2}],
        ["噴印", "結果"],
        ["1 MIN", None, "OK"],
    ], header_rows=2)
    assert (model.n_rows, model.n_cols) == (3, 3) and not model.problems
    by_pos = {(c.row, c.col): c for c in model.cells}
    assert by_pos[(0, 0)].rowspan == 2 and by_pos[(0, 1)].colspan == 2
    assert by_pos[(1, 1)].lines == ["噴印"] and by_pos[(1, 2)].lines == ["結果"]     # 自動跳過被蓋住的格子
    assert by_pos[(2, 1)].lines == [] and by_pos[(2, 2)].lines == ["OK"]
    assert by_pos[(1, 1)].header and not by_pos[(2, 0)].header


def test_build_model_fills_gaps_and_reports_bad_spans():
    model = build_model([["A", "B", "C"], ["只有一格"], [{"text": "x", "rowspan": 5}]], header_rows=1)
    assert model.n_cols == 3 and len([c for c in model.cells if c.row == 1]) == 3      # 補上空格
    assert any("rowspan=5" in problem for problem in model.problems)


def test_merge_style_overrides_nested_keys():
    style = merge_style({"header": {"fill": "112233"}, "tones": {"ok": {"color": "00AA00"}}, "font_size": 10})
    assert style["header"]["fill"] == "112233" and style["header"]["color"] == "FFFFFF"
    assert style["tones"]["ok"]["color"] == "00AA00" and style["tones"]["ok"]["fill"] == "E3F3E6"
    assert style["tones"]["ng"] == DEFAULT_STYLE["tones"]["ng"] and style["font_size"] == 10
    assert DEFAULT_STYLE["header"]["fill"] == "333333"                              # 預設值沒有被改到


# ---------------------------------------------------------------- 樣式
def test_designed_look_replaces_the_template_style(project):
    rows = [["項目", "標準值", "判定"], ["溫度", "18–27 °C", "OK"], ["溼度", "40–60 %", "NG"]]
    result, frame, _ = build_table(project, {"rows": rows, "tones": {"OK": "ok", "NG": "ng"}})
    assert not result.warnings
    table = frame.table
    tbl_pr = table._tbl.tblPr
    assert tbl_pr.find(qn("a:tableStyleId")).text == NO_STYLE_NO_GRID
    assert all(tbl_pr.get(flag) == "0" for flag in ("firstRow", "bandRow", "firstCol"))

    header = table.cell(0, 1)
    assert fill_of(header) == "333333" and border_of(header, "lnB") == ("D7000F", 2.25)
    assert run_of(header).font.bold and str(run_of(header).font.color.rgb) == "FFFFFF"

    body = table.cell(1, 1)
    assert fill_of(body) == "FFFFFF" and border_of(body, "lnB") == ("D9D9D9", 0.75)
    assert border_of(body, "lnL") is None and border_of(body, "lnR") is None        # 預設不畫直線
    assert not run_of(body).font.bold
    assert fill_of(table.cell(1, 0)) == "F2F2F2" and run_of(table.cell(1, 0)).font.bold   # 第一欄＝列標題

    ok, ng = table.cell(1, 2), table.cell(2, 2)
    assert fill_of(ok) == "E3F3E6" and str(run_of(ok).font.color.rgb) == "1E7B34"
    assert fill_of(ng) == "FBE3E4" and str(run_of(ng).font.color.rgb) == "C00000"
    assert border_of(table.cell(2, 1), "lnB") == ("7F7F7F", 1.0)                     # 表格最下緣


def test_hrules_separate_row_groups(project):
    """合併的結論表：OD 與 Decap 兩組之間畫一條比較深的橫線。"""
    rows = [[{"text": "測試項目", "colspan": 2}, "X1", "U2 ProS"],
            [{"text": "Optical Density", "rowspan": 2}, "600 x 400", "—", "0.94"], ["300 x 400", "—", "0.87"],
            [{"text": "Decap Time", "rowspan": 2}, "高溫", "30 MIN", "20 MIN"], ["室溫", "120 MIN", "30 MIN"]]
    result, frame, _ = build_table(project, {"rows": rows, "hrules": [3]})
    assert not result.warnings
    table = frame.table
    assert border_of(table.cell(1, 2), "lnB") == ("D9D9D9", 0.75)                    # 組內：一般的列線
    assert border_of(table.cell(2, 2), "lnB") == ("7F7F7F", 1.0)                     # 第 3 列的上緣：分組線
    assert border_of(table.cell(1, 0), "lnB") == ("7F7F7F", 1.0)                     # 跨列的列標題也跟著畫
    assert border_of(table.cell(3, 2), "lnB") == ("D9D9D9", 0.75)


def test_key_tone_marks_conclusion_values(project):
    """結論數值（例如 Decap Time）：粗體加顏色，字級可以另外放大，底色不變。"""
    rows = [["機型", "Decap Time"], ["X1", {"text": "60 MIN", "tone": "key", "font_size": 17}], ["U2 ProS", "30 MIN"]]
    result, frame, _ = build_table(project, {"rows": rows, "font_size": 12})
    assert not result.warnings
    marked, plain = frame.table.cell(1, 1), frame.table.cell(2, 1)
    run = run_of(marked)
    assert run.font.bold and str(run.font.color.rgb) == "D7000F" and run.font.size.pt == 17
    assert fill_of(marked) == fill_of(plain) == "FFFFFF"
    assert not run_of(plain).font.bold and run_of(plain).font.size.pt == 12


def test_each_line_can_have_its_own_style(project):
    """同一格裡的每一行可以各自設定 tone／字級／粗體／顏色（例如：結論數值粗體加顏色，下一行用一般字）；
    列高依每一行自己的字級來算。"""
    value = {"text": [{"text": "最大計數 00135140", "tone": "key", "font_size": 15},
                      {"text": "消耗重量 27.87", "font_size": 11}]}
    reset = {"text": ["60 MIN", {"text": "紙本圈選", "bold": False, "color": "#595959", "font_size": 10}],
             "tone": "key", "font_size": 17}
    rows = [["條件", "結果"], ["35°C", value], ["20°C", reset]]
    result, frame, _ = build_table(project, {"rows": rows, "font_size": 12, "row_height": "0.8cm",
                                             "col_widths": ["4cm", "8cm"]})
    assert not result.warnings
    table = frame.table
    first, second = [p.runs[0] for p in table.cell(1, 1).text_frame.paragraphs]
    assert first.font.bold and str(first.font.color.rgb) == "D7000F" and first.font.size.pt == 15
    assert not second.font.bold and str(second.font.color.rgb) == "262626" and second.font.size.pt == 11
    assert fill_of(table.cell(1, 1)) == "FFFFFF"                                     # 底色是整格的
    need = (tm.line_height(15, "最大計數 00135140") + tm.line_height(11, "消耗重量 27.87")) * 12700
    assert table.rows[1].height >= need and table.rows[1].height < need + 0.5 * CM

    key_line, plain_line = [p.runs[0] for p in table.cell(2, 1).text_frame.paragraphs]
    assert key_line.font.bold and str(key_line.font.color.rgb) == "D7000F" and key_line.font.size.pt == 17
    assert not plain_line.font.bold and str(plain_line.font.color.rgb) == "595959" and plain_line.font.size.pt == 10


def test_merged_cells_and_vertical_rules(project):
    rows = [[{"text": "時間", "rowspan": 2}, {"text": "X1", "colspan": 2}, {"text": "U2", "colspan": 2}],
            ["噴印", "結果", "噴印", "結果"],
            ["1 MIN", "", "OK", "", {"text": "NG", "tone": "ng"}]]
    _, frame, _ = build_table(project, {"rows": rows, "header": 2, "vrules": [1, 3]})
    table = frame.table
    assert table.cell(0, 0).is_merge_origin and table.cell(0, 0).span_height == 2
    assert table.cell(0, 1).is_merge_origin and table.cell(0, 1).span_width == 2
    assert table.cell(1, 0).is_spanned and table.cell(0, 2).is_spanned
    assert fill_of(table.cell(1, 2)) == "333333" and border_of(table.cell(1, 2), "lnB") == ("D7000F", 2.25)
    assert border_of(table.cell(0, 1), "lnB") != ("D7000F", 2.25)                    # 紅線只在表頭最後一列
    assert border_of(table.cell(2, 1), "lnL") == ("D9D9D9", 0.75)
    assert border_of(table.cell(2, 3), "lnL") == ("D9D9D9", 0.75) and border_of(table.cell(2, 2), "lnL") is None
    assert fill_of(table.cell(2, 4)) == "FBE3E4"


def test_info_variant_and_cell_options(project):
    rows = [["Ink name", "Sigma plus"], ["Cartridge", {"text": "305SLV1", "bold": True, "color": "#D7000F"}],
            ["備註", {"text": "置中", "align": "center", "fill": "FFF2CC"}]]
    _, frame, _ = build_table(project, {"rows": rows, "header": 0, "variant": "info", "align": ["left", "left"]})
    table = frame.table
    label, value = table.cell(0, 0), table.cell(0, 1)
    assert fill_of(label) == "F2F2F2" and run_of(label).font.bold and fill_of(value) == "FFFFFF"
    assert str(run_of(label).font.color.rgb) == "595959"
    assert label._tc.txBody.find(qn("a:p")).find(qn("a:pPr")).get("algn") == "l"
    special = run_of(table.cell(1, 1))
    assert special.font.bold and str(special.font.color.rgb) == "D7000F"
    assert fill_of(table.cell(2, 1)) == "FFF2CC"
    assert table.cell(2, 1)._tc.txBody.find(qn("a:p")).find(qn("a:pPr")).get("algn") == "ctr"


def test_style_can_be_overridden_per_report(project):
    rows = [["A", "B"], ["1", "2"]]
    options = {"table_style": {"header": {"fill": "1F4E79"}, "header_rule": {"color": "FFC000", "width": 3}}}
    _, frame, _ = build_table(project, {"rows": rows}, options=options)
    assert fill_of(frame.table.cell(0, 0)) == "1F4E79"
    assert border_of(frame.table.cell(0, 0), "lnB") == ("FFC000", 3.0)


def test_template_look_is_still_available(project):
    rows = [["A", "B"], ["1", "2"]]
    _, frame, _ = build_table(project, {"rows": rows, "style": "template"})
    assert frame.table._tbl.tblPr.find(qn("a:tableStyleId")).text != NO_STYLE_NO_GRID
    assert frame.table.cell(1, 1).text == "2"
    _, frame, _ = build_table(project, {"rows": rows}, options={"table_look": "template"})
    assert frame.table._tbl.tblPr.find(qn("a:tableStyleId")).text != NO_STYLE_NO_GRID


# ---------------------------------------------------------------- 尺寸
def test_column_widths_as_shares_or_lengths(project):
    _, frame, _ = build_table(project, {"rows": [["A", "B", "C"], ["1", "2", "3"]], "col_widths": [1, 2, 1]})
    widths = [c.width for c in frame.table.columns]
    assert sum(widths) == 20 * CM and widths[1] == pytest.approx(10 * CM, abs=2)
    _, frame, _ = build_table(project, {"rows": [["A", "B"], ["1", "2"]], "col_widths": ["3cm", "5cm"],
                                        "table_align": "center"})
    assert [c.width for c in frame.table.columns] == [3 * CM, 5 * CM]
    assert frame.left == pytest.approx(int(1.5 * CM) + 6 * CM, abs=2)               # 置中


def test_rows_grow_when_text_wraps(project):
    """列高要先算好：字換行時列跟著變高，疊在上面的圖片才不會跟列錯開。"""
    rows = [["時間", "說明"], ["1 MIN", "短"], ["5 MIN", "這是一段很長很長的說明文字，一定會換成好幾行才放得下"]]
    result, frame, _ = build_table(project, {"rows": rows, "col_widths": ["3cm", "4cm"], "row_height": "0.8cm"})
    heights = [r.height for r in frame.table.rows]
    assert heights[1] == int(0.8 * CM) and heights[2] > 2 * heights[1]
    assert not result.warnings                                                      # 中文換行不必提醒

    result, _, _ = build_table(project, {"rows": [["Conclusion", "B"], ["x", "y"]], "col_widths": ["1.6cm", "4cm"]})
    assert len(result.warnings) == 1 and "Conclusion" in result.warnings[0] and "加寬" in result.warnings[0]


def _merged_header(cell):
    """兩層表頭，最右邊一格往下合併兩列；內文放得很鬆，方便只看表頭。"""
    return {"rows": [[{"text": "項目", "rowspan": 2}, {"text": "Optical Density", "colspan": 2}, cell],
                     ["C", "M"], ["a", "0.92", "0.90", "0.94"], ["b", "0.86", "0.84", "0.87"]],
            "header": 2, "col_widths": ["3cm", "3cm", "3cm", "2.6cm"], "font_size": 13,
            "header_height": "0.7cm", "row_height": "1.5cm"}


def test_merged_cell_must_fit_its_last_row(project):
    """跨列儲存格的內容要放得進它的最後一列：LibreOffice 把內容高度整個算在最後一列，放不下就自己撐高，
    疊在儲存格上的圖片會跟著錯位——所以列高要先照這個規則定好。"""
    _, frame, _ = build_table(project, _merged_header({"text": "最高", "rowspan": 2}))
    one = [r.height for r in frame.table.rows]
    assert one[0] == pytest.approx(0.7 * CM, abs=0.02 * CM) and one[1] <= 0.8 * CM   # 單行：幾乎不必加高

    _, frame, _ = build_table(project, _merged_header({"text": ["OD", "最高值"], "rowspan": 2}))
    two = [r.height for r in frame.table.rows]
    need = (tm.line_height(13, "OD") + tm.line_height(13, "最高值")) * 12700
    assert two[0] == one[0]                                                         # 前面的列不動
    assert two[1] >= need and two[1] > 1.15 * CM                                     # 最後一列容得下兩行
    assert two[2:] == one[2:]

    body = {"rows": [["項目", "值"], [{"text": ["第一行", "第二行", "第三行"], "rowspan": 2}, "1"], ["2"]],
            "font_size": 12, "row_height": "0.7cm"}
    _, frame, _ = build_table(project, body)
    heights = [r.height for r in frame.table.rows]
    assert heights[1] == pytest.approx(0.7 * CM, abs=2) and heights[2] >= 3 * tm.line_height(12, "第一行") * 12700


@needs_soffice
@pytest.mark.parametrize("cell", [{"text": ["OD", "最高值"], "rowspan": 2}, {"text": "最高值", "rowspan": 2},
                                  {"text": ["OD", "max", "value"], "rowspan": 2, "font_size": 11},
                                  {"text": [{"text": "OD", "font_size": 16}, {"text": "最高值", "font_size": 10}],
                                   "rowspan": 2}])
def test_planned_header_height_is_what_libreoffice_draws(project, tmp_path, cell):
    """實際排版一次：表頭底下的紅色分隔線要落在事先算好的位置（圖片就是照這個位置擺的）。"""
    import numpy as np

    from anser_report.imgio import read_image
    from anser_report.render import render_pptx

    top = 4.0
    result, frame, _ = build_table(project, _merged_header(cell), box=("1.5cm", f"{top}cm", "20cm", "12cm"))
    planned = sum(r.height for r in list(frame.table.rows)[:2]) / CM
    png = render_pptx(result.path, tmp_path / "preview", width=1600)[0]
    img = read_image(png)[:, :, :3].astype(int)
    slide_w = Presentation(str(result.path)).slide_width / CM
    scale = img.shape[1] / slide_w                                   # 像素／公分
    red = (img[:, :, 0] > 170) & (img[:, :, 1] < 70) & (img[:, :, 2] < 70)
    x0, x1 = int(2.0 * scale), int(12.5 * scale)
    y0 = int((top + 0.3) * scale)
    rows = np.where(red[y0:, x0:x1].mean(axis=1) > 0.6)[0]
    assert len(rows), "預覽圖上找不到表頭的紅色分隔線"
    drawn = (rows.mean() + y0) / scale - top
    assert drawn == pytest.approx(planned, abs=0.08)


def test_tall_table_is_reported(project):
    rows = [["A", "B"]] + [[str(n), "x"] for n in range(12)]
    result, _, _ = build_table(project, {"rows": rows, "row_height": "1cm"}, box=("1.5cm", "4cm", "20cm", "6cm"))
    assert any("表格高度" in w and "超過" in w for w in result.warnings)


def test_fill_height_spreads_rows(project):
    rows = [["A", "B"], ["1", "2"], ["3", "4"]]
    _, frame, _ = build_table(project, {"rows": rows, "fill_height": True}, box=("1.5cm", "4cm", "20cm", "9cm"))
    assert sum(r.height for r in frame.table.rows) == pytest.approx(9 * CM, abs=4)


# ---------------------------------------------------------------- 儲存格裡的圖
def test_images_in_cells_use_named_sizes(project):
    cfg, job = project
    photo = photo_id(job)
    rows = [["項目", "照片"],
            ["一", {"page": 1, "region": photo, "size": "thumb"}],
            ["二", {"page": 1, "region": photo, "size": ["3cm", "2cm"], "fit": "contain"}],
            ["三", {"page": 1, "region": photo}]]
    result, frame, slide = build_table(project, {"rows": rows, "col_widths": ["4cm", "8cm"], "row_height": "2.6cm"},
                                       options={"image_sizes": {"thumb": ["4cm", "2cm"]}, "stretch_limit": 3})
    assert not result.warnings
    pictures = sorted((s for s in slide.shapes if s.shape_type is not None and s.shape_type.name == "PICTURE"),
                      key=lambda s: s.top)
    assert len(pictures) == 3
    first, second, third = pictures
    assert (first.width, first.height) == (4 * CM, 2 * CM)                           # 指定尺寸：直接拉成一樣大
    assert second.width <= 3 * CM and second.height <= 2 * CM                        # contain：不變形
    assert second.width / second.height == pytest.approx(first.image.size[0] / first.image.size[1], rel=0.03)
    col_left = frame.left + frame.table.columns[0].width
    for picture in pictures:                                                         # 都在第二欄裡、置中
        assert col_left <= picture.left and picture.left + picture.width <= col_left + 8 * CM
        assert picture.left + picture.width / 2 == pytest.approx(col_left + 4 * CM, abs=3)
    tops = [frame.top]
    for row in frame.table.rows:
        tops.append(tops[-1] + row.height)
    assert tops[3] <= third.top and third.top + third.height <= tops[4]              # 沒指定尺寸：放進儲存格


def test_stretch_far_from_native_shape_is_reported(project):
    cfg, job = project
    rows = [["照片"], [{"page": 1, "region": photo_id(job), "size": ["9cm", "1cm"]}]]
    result, _, _ = build_table(project, {"rows": rows, "row_height": "1.4cm"})
    assert any("變形" in w or "比例" in w for w in result.warnings)
    # 指定要拉成一樣大的同類噴印（比較窄的拉寬）：這一張圖自己放寬上限，就不警告——別的圖照樣檢查
    rows = [["照片", "照片"], [{"page": 1, "region": photo_id(job), "size": ["9cm", "1cm"], "stretch_limit": 20},
                               {"page": 1, "region": photo_id(job), "size": ["9cm", "1cm"]}]]
    result, _, _ = build_table(project, {"rows": rows, "row_height": "1.4cm"})
    assert sum(1 for w in result.warnings if "變形" in w) == 1


def test_image_larger_than_cell_is_reported(project):
    cfg, job = project
    rows = [["A", "照片"], ["x", {"page": 1, "region": photo_id(job), "size": ["9cm", "6cm"]}]]
    result, _, _ = build_table(project, {"rows": rows, "col_widths": ["3cm", "5cm"]})
    assert any("比儲存格大" in w for w in result.warnings)


# ---------------------------------------------------------------- 錯誤訊息
@pytest.mark.parametrize("table, expected", [
    ({"rows": [["A"], [{"text": "x", "tone": "purple"}]]}, "沒有名為 'purple' 的 tone"),
    ({"rows": [["A"], [{"text": ["x", {"text": "y", "tone": "pink"}]}]]}, "沒有名為 'pink' 的 tone"),
    ({"rows": [["A"], [{"text": ["x", {"text": "y", "color": "blue"}]}]]}, "顏色需為 #RRGGBB"),
    ({"rows": [["A", "B"], ["1", "2"]], "col_widths": [1, 2, 3]}, "col_widths 需要 2 個值"),
    ({"rows": [["A"], [{"page": 1, "region": "F1", "size": "nope"}]]}, "沒有名為 'nope' 的圖片尺寸"),
    ({"rows": "不是陣列"}, "二維陣列"),
    ({"rows": [["A"], ["1"]], "style": "fancy"}, "designed"),
    ({"rows": [["A"], [{"text": "x", "fill": "red"}]]}, "顏色需為 #RRGGBB"),
])
def test_table_mistakes_are_explained(project, table, expected):
    cfg, job = project
    spec = {"slides": [{"layout": "只有標題", "extras": [{"box": ["1cm", "4cm", "10cm", "5cm"], "table": table}]}]}
    with pytest.raises(SpecError) as error:
        build_report(cfg, spec, job=job)
    assert expected in str(error.value)
