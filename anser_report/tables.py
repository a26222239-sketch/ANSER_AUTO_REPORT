"""表格：重新設計的表格樣式（取代母片內建的「中等深淺樣式」），並支援儲存格放圖、合併與狀態標色。

母片的背景完全不動；表格是另外畫上去的原生 PowerPoint 表格（文字可直接在簡報裡編輯），
儲存格裡的圖片則是疊在表格上方、對齊儲存格位置的圖片物件。

樣式（可在 format.yaml 的 ``defaults.table_style`` 或規格的 ``options.table_style`` 覆寫任何一項）::

    深色表頭（白字粗體）＋表頭下方一條品牌色細線
    內文白底、列與列之間淺灰髮絲線、不畫直線（可用 vrules 指定哪幾欄之間要線、hrules 指定分組的橫線）
    第一欄可設為「列標題」（粗體、淺灰底）
    狀態標色 tone：ok＝綠、ng＝紅、muted＝灰字…（也可用 tones 依文字自動套用，例如 OK／NG）

規格寫法見 docs/spec.md 的「表格」一節。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from lxml import etree
from pptx.oxml.ns import qn
from pptx.util import Emu

from . import textmetrics

EMU_PER_PT = 12700
EMU_PER_CM = 360000
NO_STYLE_NO_GRID = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"

DEFAULT_STYLE: dict[str, Any] = {
    "font_size": 12,
    "header": {"fill": "333333", "color": "FFFFFF", "bold": True, "align": "center"},
    "header_rule": {"color": "D7000F", "width": 2.25},     # 表頭下方的品牌色線
    "header_gap": {"color": "FFFFFF", "width": 0.75},      # 表頭各格之間的細白線
    "body": {"fill": "FFFFFF", "color": "262626", "align": "center"},
    "rule": {"color": "D9D9D9", "width": 0.75},            # 列與列之間
    "vrule": {"color": "D9D9D9", "width": 0.75},           # 指定要畫直線的欄界
    "hrule": {"color": "7F7F7F", "width": 1.0},            # 指定要畫分組橫線的列界（比一般列線深）
    "bottom": {"color": "7F7F7F", "width": 1.0},           # 表格最下緣
    "first_col": {"bold": True, "fill": "F2F2F2"},
    "label": {"color": "595959", "fill": "F2F2F2", "bold": True, "align": "left"},   # variant=info 的標籤欄
    "tones": {
        "ok": {"color": "1E7B34", "fill": "E3F3E6", "bold": True},
        "ng": {"color": "C00000", "fill": "FBE3E4", "bold": True},
        "warn": {"color": "9C5700", "fill": "FFF2CC", "bold": True},
        "muted": {"color": "8C8C8C"},
        "accent": {"color": "D7000F", "bold": True},
        "key": {"color": "D7000F", "bold": True},           # 結論數值（例如 Decap Time）：粗體＋品牌色
        "sub": {"fill": "F2F2F2", "bold": True},
    },
    "padding_x": "0.2cm",
    "padding_y": "0.08cm",
    "image_padding": "0.1cm",
}

_IMAGE_KEYS = {"image", "page", "path"}
_CELL_OPTIONS = {"bold", "italic", "color", "fill", "align", "font_size", "tone", "valign"}
_TEXT_KEYS = ("font_size", "bold", "italic", "color")          # 每一行可以各自設定的（底色、對齊是整格的）
_LINE_OPTIONS = {*_TEXT_KEYS, "tone"}


def merge_style(*layers: dict[str, Any] | None) -> dict[str, Any]:
    """逐層覆寫樣式（巢狀字典逐鍵合併）。"""
    out = copy.deepcopy(DEFAULT_STYLE)
    for layer in layers:
        if not layer:
            continue
        for key, value in layer.items():
            if isinstance(value, dict) and isinstance(out.get(key), dict):
                merged = dict(out[key])
                for k, v in value.items():
                    merged[k] = {**merged[k], **v} if isinstance(v, dict) and isinstance(merged.get(k), dict) else v
                out[key] = merged
            else:
                out[key] = value
    return out


@dataclass
class Cell:
    row: int
    col: int
    rowspan: int = 1
    colspan: int = 1
    lines: list[str] = field(default_factory=list)
    image: dict[str, Any] | None = None
    options: dict[str, Any] = field(default_factory=dict)
    header: bool = False
    line_options: list[dict[str, Any]] = field(default_factory=list)   # 和 lines 一一對應：這一行自己的樣式


@dataclass
class TableModel:
    n_rows: int
    n_cols: int
    cells: list[Cell]
    header_rows: int
    problems: list[str] = field(default_factory=list)


def _parse_lines(text: Any) -> tuple[list[str], list[dict[str, Any]]]:
    """儲存格的文字 → (各行文字, 各行自己的樣式)。清單裡的一行可以寫成 {"text": …, "tone"／"bold"／"color"／"font_size"}。"""
    if not isinstance(text, (list, tuple)):
        lines = str(text).split("\n")
        return lines, [{} for _ in lines]
    lines: list[str] = []
    extras: list[dict[str, Any]] = []
    for item in text:
        if isinstance(item, dict):
            lines.append(str(item.get("text", "")))
            extras.append({k: v for k, v in item.items() if k in _LINE_OPTIONS})
        else:
            lines.append(str(item))
            extras.append({})
    return lines, extras


def _parse_cell(value: Any) -> tuple[list[str], list[dict[str, Any]], dict[str, Any] | None, dict[str, Any], int, int]:
    if value is None:
        return [], [], None, {}, 1, 1
    if isinstance(value, dict):
        rowspan = int(value.get("rowspan", 1) or 1)
        colspan = int(value.get("colspan", 1) or 1)
        options = {k: v for k, v in value.items() if k in _CELL_OPTIONS}
        if _IMAGE_KEYS & set(value):
            image = {k: v for k, v in value.items() if k not in ("rowspan", "colspan") and k not in _CELL_OPTIONS}
            return [], [], image, options, rowspan, colspan
        lines, extras = _parse_lines(value.get("text", ""))
        return lines, extras, None, options, rowspan, colspan
    lines, extras = _parse_lines(value)
    return lines, extras, None, {}, 1, 1


def build_model(rows: Sequence[Sequence[Any]], header_rows: int) -> TableModel:
    """把列資料排進格子。寫法與 HTML 表格相同：被上方或左方合併儲存格蓋住的位置不用寫。"""
    occupied: set[tuple[int, int]] = set()
    cells: list[Cell] = []
    problems: list[str] = []
    n_cols = 0
    for r, row in enumerate(rows):
        c = 0
        for value in row:
            while (r, c) in occupied:
                c += 1
            lines, extras, image, options, rowspan, colspan = _parse_cell(value)
            if rowspan < 1 or colspan < 1:
                problems.append(f"第 {r + 1} 列的 rowspan／colspan 需為正整數")
                rowspan, colspan = max(1, rowspan), max(1, colspan)
            if r + rowspan > len(rows):
                problems.append(f"第 {r + 1} 列第 {c + 1} 欄的 rowspan={rowspan} 超出表格的列數")
                rowspan = len(rows) - r
            cells.append(Cell(r, c, rowspan, colspan, lines, image, options, header=r < header_rows,
                              line_options=extras))
            for dr in range(rowspan):
                for dc in range(colspan):
                    occupied.add((r + dr, c + dc))
            c += colspan
        n_cols = max(n_cols, max((cc + 1 for rr, cc in occupied if rr == r), default=0))
    # 補上沒寫到的空格，讓每一格都有樣式
    for r in range(len(rows)):
        for c in range(n_cols):
            if (r, c) not in occupied:
                cells.append(Cell(r, c, header=r < header_rows))
                occupied.add((r, c))
    return TableModel(len(rows), n_cols, cells, header_rows, problems)


# ---------------------------------------------------------------- XML 小工具
def _line(tag: str, spec: dict[str, Any] | None) -> etree._Element:
    element = etree.Element(qn(f"a:{tag}"))
    if not spec or not spec.get("width"):
        element.set("w", "0")
        etree.SubElement(element, qn("a:noFill"))
        return element
    element.set("w", str(int(round(float(spec["width"]) * EMU_PER_PT))))
    element.set("cap", "flat")
    element.set("cmpd", "sng")
    element.set("algn", "ctr")
    fill = etree.SubElement(element, qn("a:solidFill"))
    etree.SubElement(fill, qn("a:srgbClr")).set("val", _color(spec.get("color", "000000")))
    etree.SubElement(element, qn("a:prstDash")).set("val", "solid")
    return element


def _color(value: Any) -> str:
    text = str(value).strip().lstrip("#").upper()
    if len(text) != 6 or any(ch not in "0123456789ABCDEF" for ch in text):
        raise ValueError(f"顏色需為 #RRGGBB：{value!r}")
    return text


def _set_cell_properties(tc: Any, fill: str | None, borders: dict[str, dict[str, Any] | None],
                         margins: tuple[int, int, int, int], valign: str = "ctr") -> None:
    tc_pr = tc.get_or_add_tcPr()
    for child in list(tc_pr):
        tc_pr.remove(child)
    tc_pr.set("marL", str(margins[0]))
    tc_pr.set("marR", str(margins[1]))
    tc_pr.set("marT", str(margins[2]))
    tc_pr.set("marB", str(margins[3]))
    tc_pr.set("anchor", valign)
    for tag, side in (("lnL", "left"), ("lnR", "right"), ("lnT", "top"), ("lnB", "bottom")):
        tc_pr.append(_line(tag, borders.get(side)))
    if fill:
        solid = etree.SubElement(tc_pr, qn("a:solidFill"))
        etree.SubElement(solid, qn("a:srgbClr")).set("val", _color(fill))
    else:
        etree.SubElement(tc_pr, qn("a:noFill"))


def _set_cell_text(cell: Any, lines: Sequence[str], size_pt: float, bold: bool, italic: bool,
                   color: str, align: str, line_styles: Sequence[dict[str, Any]] | None = None) -> None:
    """寫入儲存格文字，一行一段。``line_styles`` 與 lines 一一對應，可各自改字級、粗體、斜體、顏色。"""
    body = cell._tc.get_or_add_txBody()
    for paragraph in body.findall(qn("a:p")):
        body.remove(paragraph)
    algn = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}.get(str(align).lower(), "ctr")
    for index, line in enumerate(list(lines) or [""]):
        own = line_styles[index] if line_styles and index < len(line_styles) else {}
        size = str(int(round(float(own.get("font_size") or size_pt) * 100)))
        p = etree.SubElement(body, qn("a:p"))
        etree.SubElement(p, qn("a:pPr")).set("algn", algn)
        if line != "":
            r = etree.SubElement(p, qn("a:r"))
            r_pr = etree.SubElement(r, qn("a:rPr"))
            r_pr.set("lang", "zh-TW")
            r_pr.set("sz", size)
            r_pr.set("b", "1" if own.get("bold", bold) else "0")
            if own.get("italic", italic):
                r_pr.set("i", "1")
            solid = etree.SubElement(r_pr, qn("a:solidFill"))
            etree.SubElement(solid, qn("a:srgbClr")).set("val", _color(own.get("color", color)))
            etree.SubElement(r, qn("a:t")).text = line
        end = etree.SubElement(p, qn("a:endParaRPr"))
        end.set("lang", "zh-TW")
        end.set("sz", size)


# ---------------------------------------------------------------- 主要流程
def _lengths(values: Sequence[Any] | None, count: int, total: int,
             parse_length: Callable[[Any, int], int]) -> list[int] | None:
    """欄寬：全是數字＝比例（分滿 total）；含單位的字串＝絕對長度。"""
    if not values:
        return None
    if len(values) != count:
        raise ValueError(f"col_widths 需要 {count} 個值，收到 {len(values)} 個")
    if all(isinstance(v, (int, float)) for v in values):
        share = float(sum(values))
        if share <= 0:
            raise ValueError("col_widths 的比例總和需大於 0")
        widths = [int(total * v / share) for v in values]
        widths[-1] += total - sum(widths)
        return widths
    return [parse_length(v, total) for v in values]


def render_table(builder: Any, slide: Any, payload: dict[str, Any], box: tuple[int, int, int, int],
                 parse_length: Callable[[Any, int], int]) -> Any | None:
    """畫一張表格。``builder`` 提供 problem()/warn()/option()/place_image()。"""
    raw = payload.get("table", payload.get("rows"))
    options = dict(payload)
    if isinstance(raw, dict):
        options.update(raw)
        raw = raw.get("rows")
    if not isinstance(raw, list) or not raw or not all(isinstance(r, (list, tuple)) for r in raw):
        builder.problem(f"表格內容需為二維陣列：{raw!r}")
        return None

    header = options.get("header", 1)
    header_rows = 1 if header is True else 0 if header in (False, None) else int(header)
    header_rows = max(0, min(header_rows, len(raw)))
    model = build_model(raw, header_rows)
    for problem in model.problems:
        builder.problem(f"表格：{problem}")
    variant = str(options.get("variant", "grid")).lower()
    try:
        style = merge_style(builder.option("table_style"), options.get("style_overrides"))
    except Exception as exc:                                   # 樣式寫錯不該讓整份報告失敗得莫名其妙
        builder.problem(f"表格樣式設定有誤：{exc}")
        return None

    left, top, width, height = box
    n_rows, n_cols = model.n_rows, model.n_cols
    base_size = float(options.get("font_size") or style["font_size"])
    header_size = float(options.get("header_font_size") or base_size)
    pad_x = parse_length(style["padding_x"], width)
    pad_y = parse_length(style["padding_y"], height)
    image_pad = parse_length(style["image_padding"], width)

    # ---- 圖片尺寸（同類圖片一樣大）---------------------------------------
    sizes = dict(builder.option("image_sizes") or {})

    def image_size(cell: Cell) -> tuple[int, int] | None:
        spec = cell.image.get("size", options.get("image_size")) if cell.image else None
        if spec is None:
            return None
        if isinstance(spec, str):
            if spec not in sizes:
                raise ValueError(f"沒有名為 {spec!r} 的圖片尺寸（image_sizes 定義了：{'、'.join(sizes) or '無'}）")
            spec = sizes[spec]
        if isinstance(spec, dict):
            spec = [spec.get("width"), spec.get("height")]
        if not isinstance(spec, (list, tuple)) or len(spec) != 2:
            raise ValueError(f"圖片尺寸需為 [寬, 高]：{spec!r}")
        return parse_length(spec[0], width), parse_length(spec[1], height)

    try:
        image_sizes = {id(cell): image_size(cell) for cell in model.cells if cell.image}
    except ValueError as exc:
        builder.problem(f"表格：{exc}")
        return None

    # ---- 欄寬、列高 -------------------------------------------------------
    try:
        col_w = _lengths(options.get("col_widths"), n_cols, width, parse_length)
    except ValueError as exc:
        builder.problem(f"表格：{exc}")
        return None
    if col_w is None:
        col_w = [width // n_cols] * n_cols
        col_w[-1] += width - sum(col_w)
    table_w = sum(col_w)

    # ---- 每一格的樣式（先決定，換行與列高才算得準）-----------------------
    col_options = list(options.get("columns") or [])
    col_align = options.get("align")
    if isinstance(col_align, str):
        col_align = [col_align] * n_cols
    first_col = bool(options.get("first_col", variant != "info"))
    tones_by_text = {str(k): str(v) for k, v in (options.get("tones") or {}).items()}
    vrules_opt = options.get("vrules")
    vrules = set(range(1, n_cols)) if vrules_opt is True else {int(v) for v in (vrules_opt or [])}
    hrules = {int(v) for v in (options.get("hrules") or [])}

    def resolved(cell: Cell) -> dict[str, Any]:
        if cell.header:
            look = dict(style["header"])
            look["font_size"] = header_size
        else:
            look = dict(style["body"])
            look["font_size"] = base_size
            if variant == "info" and cell.col == 0:
                look.update(style["label"])
            elif first_col and cell.col == 0:
                look.update(style["first_col"])
            if col_align and cell.col < len(col_align) and col_align[cell.col]:
                look["align"] = col_align[cell.col]
            if cell.col < len(col_options) and isinstance(col_options[cell.col], dict):
                look.update({k: v for k, v in col_options[cell.col].items() if k in _CELL_OPTIONS})
            tone = cell.options.get("tone") or tones_by_text.get("\n".join(cell.lines).strip())
            if tone:
                if tone not in style["tones"]:
                    builder.problem(f"表格：沒有名為 {tone!r} 的 tone（可用：{'、'.join(style['tones'])}）")
                else:
                    look.update(style["tones"][tone])
        look.update({k: v for k, v in cell.options.items() if k != "tone"})
        return look

    looks = {id(cell): resolved(cell) for cell in model.cells}

    def resolved_lines(cell: Cell) -> list[dict[str, Any]]:
        """每一行的字級、粗體、斜體、顏色：沿用整格的樣式，再套上這一行自己的 tone 與選項（底色是整格的）。"""
        look = looks[id(cell)]
        out = []
        for extra in cell.line_options:
            line = {k: look[k] for k in _TEXT_KEYS if k in look}
            tone = extra.get("tone")
            if tone:
                if tone not in style["tones"]:
                    builder.problem(f"表格：沒有名為 {tone!r} 的 tone（可用：{'、'.join(style['tones'])}）")
                else:
                    line.update({k: v for k, v in style["tones"][tone].items() if k in _TEXT_KEYS})
            line.update({k: v for k, v in extra.items() if k != "tone"})
            out.append(line)
        return out

    line_looks = {id(cell): resolved_lines(cell) for cell in model.cells}

    # ---- 列高：依文字實際會排成幾行來算，圖片才能對齊每一列 ---------------
    def line_h(size: float, text: str = "") -> int:
        return int(textmetrics.line_height(size, text) * EMU_PER_PT)

    def cell_need(cell: Cell) -> int:
        """這一格的內容至少需要多高（每一行用它自己的字級與粗細來算）。"""
        if cell.image:
            size = image_sizes[id(cell)]
            return size[1] + 2 * image_pad if size else 0
        look = looks[id(cell)]
        usable = (sum(col_w[cell.col:cell.col + cell.colspan]) - 2 * pad_x) / EMU_PER_PT
        total = 0
        for text, line in (list(zip(cell.lines, line_looks[id(cell)])) or [("", look)]):
            size_pt = float(line.get("font_size") or base_size)
            n, broken = textmetrics.wrap(text, usable, size_pt, bool(line.get("bold")))
            total += n * line_h(size_pt, text)
            if broken:
                builder.warn(f"表格第 {cell.row + 1} 列第 {cell.col + 1} 欄的「{broken}」在欄寬內放不下，"
                             "會從字的中間拆行；請加寬該欄或縮小字級")
        return total + 2 * pad_y

    needs = {id(cell): cell_need(cell) for cell in model.cells}
    header_fixed = parse_length(options["header_height"], height) if options.get("header_height") else None
    fixed_row = parse_length(options["row_height"], height) if options.get("row_height") else None
    header_slack = int(0.22 * EMU_PER_CM)                       # 表頭比內文多一點呼吸空間
    row_h: list[int] = []
    for r in range(n_rows):
        is_header = r < header_rows
        need = line_h(header_size if is_header else base_size) + 2 * pad_y
        for cell in model.cells:
            if cell.row == r and cell.rowspan == 1:
                need = max(need, needs[id(cell)])
        if is_header:
            row_h.append(max(need, header_fixed) if header_fixed else need + header_slack)
        else:
            row_h.append(max(need, fixed_row) if fixed_row else need)
    for cell in sorted((c for c in model.cells if c.rowspan > 1), key=lambda c: (c.row + c.rowspan, c.rowspan)):
        # 跨列的格子：內容要放得進它的「最後一列」。LibreOffice 排版時把跨列儲存格的內容高度整個算在最後一列
        # （不扣掉前面幾列），不夠就把那一列撐高——疊在儲存格上的圖片就會對不上列。先照這個規則把列高定好，
        # LibreOffice 與 PowerPoint 就都不會再自己加高。
        last = cell.row + cell.rowspan - 1
        if needs[id(cell)] > row_h[last]:
            row_h[last] = needs[id(cell)]
    body_rows = n_rows - header_rows
    if fixed_row is None and body_rows and options.get("fill_height", False):
        spare = height - sum(row_h)
        if spare > 0:
            for r in range(header_rows, n_rows):
                row_h[r] += spare // body_rows
    table_h = sum(row_h)
    if table_h > height * 1.02:
        builder.warn(f"表格高度 {table_h / EMU_PER_CM:.1f} cm 超過可用範圍 {height / EMU_PER_CM:.1f} cm；"
                     "請減少列數、縮小列高或字級")

    align_table = str(options.get("table_align", "left")).lower()
    origin_x = left + (width - table_w) // 2 if align_table == "center" else \
        left + width - table_w if align_table == "right" else left
    frame = slide.shapes.add_table(n_rows, n_cols, Emu(origin_x), Emu(top), Emu(table_w), Emu(table_h))
    table = frame.table
    tbl_pr = table._tbl.tblPr
    for attr in ("firstRow", "bandRow", "firstCol", "lastRow", "lastCol", "bandCol"):
        tbl_pr.set(attr, "0")
    style_id = tbl_pr.find(qn("a:tableStyleId"))
    if style_id is None:
        style_id = etree.SubElement(tbl_pr, qn("a:tableStyleId"))
    style_id.text = NO_STYLE_NO_GRID
    for column, w in zip(table.columns, col_w):
        column.width = Emu(w)
    for row, h in zip(table.rows, row_h):
        row.height = Emu(h)

    # ---- 套用樣式 ---------------------------------------------------------
    margins = (pad_x, pad_x, pad_y, pad_y)
    for cell in model.cells:
        look = looks[id(cell)]
        last_row = cell.row + cell.rowspan - 1
        last_col = cell.col + cell.colspan - 1
        if cell.header:
            bottom = style["header_rule"] if last_row == header_rows - 1 else style["header_gap"]
            borders = {
                "top": None,
                "bottom": bottom,
                "left": style["header_gap"] if cell.col > 0 else None,
                "right": style["header_gap"] if last_col < n_cols - 1 else None,
            }
        else:
            borders = {
                "top": None if cell.row > header_rows or header_rows else style["bottom"],
                "bottom": style["bottom"] if last_row == n_rows - 1 else
                style["hrule"] if (last_row + 1) in hrules else style["rule"],
                "left": style["vrule"] if cell.col in vrules else None,
                "right": style["vrule"] if (last_col + 1) in vrules else None,
            }
        try:
            fill = look.get("fill")
            valign = {"top": "t", "middle": "ctr", "center": "ctr", "bottom": "b"}.get(
                str(look.get("valign", "middle")).lower(), "ctr")
            for dr in range(cell.rowspan):
                for dc in range(cell.colspan):
                    _set_cell_properties(table.cell(cell.row + dr, cell.col + dc)._tc, fill, borders,
                                         margins, valign)
            target = table.cell(cell.row, cell.col)
            _set_cell_text(target, cell.lines if not cell.image else [],
                           float(look.get("font_size") or base_size) if not cell.image else 6.0,
                           bool(look.get("bold")), bool(look.get("italic")),
                           look.get("color", "000000"), look.get("align", "center"),
                           line_looks[id(cell)] if not cell.image else None)
            # 其餘被合併的格子也要有段落，且字級要小，才不會把列撐高
            for dr in range(cell.rowspan):
                for dc in range(cell.colspan):
                    if dr or dc:
                        _set_cell_text(table.cell(cell.row + dr, cell.col + dc), [], 6.0, False, False,
                                       "000000", "center")
        except ValueError as exc:
            builder.problem(f"表格第 {cell.row + 1} 列第 {cell.col + 1} 欄：{exc}")
            continue
        if cell.rowspan > 1 or cell.colspan > 1:
            target.merge(table.cell(last_row, last_col))

    # ---- 儲存格裡的圖片 ---------------------------------------------------
    xs = [origin_x]
    for w in col_w:
        xs.append(xs[-1] + w)
    ys = [top]
    for h in row_h:
        ys.append(ys[-1] + h)
    default_fit = str(options.get("image_fit", "stretch")).lower()
    for cell in model.cells:
        if not cell.image:
            continue
        x0, x1 = xs[cell.col], xs[cell.col + cell.colspan]
        y0, y1 = ys[cell.row], ys[cell.row + cell.rowspan]
        size = image_sizes[id(cell)]
        image_payload = {k: v for k, v in cell.image.items() if k != "size"}
        if size is not None:
            w, h = size
            if w > (x1 - x0) or h > (y1 - y0):
                builder.warn(f"表格第 {cell.row + 1} 列第 {cell.col + 1} 欄的圖片（{w / EMU_PER_CM:.1f}×"
                             f"{h / EMU_PER_CM:.1f} cm）比儲存格大")
            align = str(cell.options.get("align", "center")).lower()
            px = x0 + image_pad if align == "left" else x1 - image_pad - w if align == "right" \
                else x0 + (x1 - x0 - w) // 2
            target_box = (px, y0 + (y1 - y0 - h) // 2, w, h)
            image_payload.setdefault("fit", default_fit)
            if image_payload["fit"] == "contain" and align in ("left", "right"):
                # 等比例放進固定的方框時，圖片靠方框的同一邊（方框靠左，圖片也靠左）——長短不一的圖形才會對齊
                image_payload.setdefault("align", align)
        else:
            target_box = (x0 + image_pad, y0 + image_pad, max(1, x1 - x0 - 2 * image_pad),
                          max(1, y1 - y0 - 2 * image_pad))
            image_payload.setdefault("fit", "contain")
        builder.place_image(slide, image_payload, target_box)
    return frame
