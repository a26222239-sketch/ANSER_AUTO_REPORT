"""折線圖：規格裡的 ``{"chart": {…}}``——PowerPoint 原生的圖表（可以在簡報裡點開、看得到數值）。

使用者 2026-12-22（防水測試）：「這次你不能直接做表格，而是做折線圖，以 initial 做標準，以它為 100%，
X 值是時間，Y 軸是 OD%」。圖表只負責「畫」：畫哪幾個點、每個點是多少，由 :mod:`anser_report.compose` 算好。

寫法（``docs/spec.md`` 的「折線圖」一節）::

    {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
     "chart": {"categories": ["Initial", "1H", "2H"],
               "series": [{"name": "X1", "values": [100, 80, 60]}],
               "x_title": "浸泡時間", "y_title": "OD%", "y_min": 0, "y_max": 100, "y_step": 20, "unit": "%"}}

畫法是固定的（同一份報告、不同報告的圖長得一樣）：

* 線 2.25 pt、圓角；每個點一個 8 pt 的標記（一條線一種形狀，顏色之外多一個分辨的依據）；
* 每個點旁邊寫出數值——報告上沒有表格（使用者的指示），數值只能從圖上讀；寫在點的上、下、右、左哪一邊，
  由 :func:`label_positions` 挑不會壓到線、別的標記與別的數值的那一邊（同一個位置、同一個數值的只寫一次）；
* 格線與座標軸是淡灰色的細線；文字一律用內文的深灰色，不用線的顏色；
* 一條線不放圖例（標題已經說明畫的是什麼），兩條以上圖例放在下方；
* 顏色的順序是固定的（:data:`SERIES_COLORS`：第一條是範本的品牌紅），不依數值或排名換色；最多 4 條。
"""

from __future__ import annotations

from typing import Any, Callable

from lxml import etree
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_MARK
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from . import textmetrics

# 線的顏色（依序使用，不循環）：第一個是範本的品牌紅；四個顏色在白底上互相分得開——
# 色覺辨識（紅綠色弱、藍黃色弱）與一般視覺的色差、明度範圍、彩度、和白底的對比都檢查過。
SERIES_COLORS = ("D7000F", "1F5FA8", "B8860B", "6A4FB0")
SERIES_MARKERS = (XL_MARKER_STYLE.CIRCLE, XL_MARKER_STYLE.SQUARE, XL_MARKER_STYLE.DIAMOND, XL_MARKER_STYLE.TRIANGLE)
TEXT, TEXT_SOFT, GRID, AXIS = "262626", "595959", "D9D9D9", "A6A6A6"
LINE_PT, MARKER_PT = 2.25, 8
EMU_PER_PT = 12700
# 數值寫在點的哪一邊：依序試，挑最不擋到東西的（一樣時取前面的）
SIDES = ("above", "below", "right", "left")
_SIDE = {"above": XL_LABEL_POSITION.ABOVE, "below": XL_LABEL_POSITION.BELOW,
         "right": XL_LABEL_POSITION.RIGHT, "left": XL_LABEL_POSITION.LEFT}
# 繪圖區大約佔整張圖的多少（座標軸的字、軸標題、圖例之外）：只用來估數值會不會壓到線，不必很準
PLOT_W, PLOT_H, PLOT_H_LEGEND = 0.80, 0.74, 0.66


def _number(value: Any, where: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} 要是數字：{value!r}")
    return float(value)


def check_chart(chart: Any) -> list[str]:
    """規格裡的 ``chart`` 寫得對不對；回傳問題清單（沒有問題為空）。"""
    problems: list[str] = []
    if not isinstance(chart, dict):
        return [f"chart 要寫成 {{categories, series, …}}：{chart!r}"]
    if str(chart.get("kind", "line")) != "line":
        problems.append(f"目前只有折線圖（kind: line）：{chart.get('kind')!r}")
    categories = chart.get("categories")
    if not isinstance(categories, list) or len(categories) < 2 or not all(isinstance(c, str) and c for c in categories):
        problems.append(f"categories 要列出 X 軸的每一個點（至少 2 個）：{categories!r}")
        return problems
    series = chart.get("series")
    if not isinstance(series, list) or not series:
        problems.append("series 要至少有一條線：[{name, values}]")
        return problems
    if len(series) > len(SERIES_COLORS):
        problems.append(f"一張圖最多 {len(SERIES_COLORS)} 條線（收到 {len(series)} 條）：分成幾張圖，先向使用者提案")
    for n, item in enumerate(series, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item.get("name"):
            problems.append(f"series 第 {n} 條要有 name（線的名稱）與 values")
            continue
        values = item.get("values")
        if not isinstance(values, list) or len(values) != len(categories):
            problems.append(f"「{item['name']}」的 values 要和 categories 一樣多（{len(categories)} 個）：{values!r}")
            continue
        for value in values:
            try:
                _number(value, f"「{item['name']}」的數值")
            except ValueError as exc:
                problems.append(str(exc))
        if all(value is None for value in values):
            problems.append(f"「{item['name']}」沒有任何數值")
    low, high = chart.get("y_min"), chart.get("y_max")
    if low is not None and high is not None and not float(low) < float(high):
        problems.append(f"y_min 要小於 y_max：{low!r}、{high!r}")
    return problems


def label_text(value: float, unit: str) -> str:
    """圖上寫的數值：整數加單位（59 → 59%）。"""
    return f"{value:.0f}{unit}"


def _crosses(a: tuple[float, float], b: tuple[float, float], box: tuple[float, float, float, float]) -> bool:
    """線段 a–b 有沒有穿過方框（x0, y0, x1, y1）。"""
    x0, y0, x1, y1 = box
    (ax, ay), (bx, by) = a, b
    t0, t1 = 0.0, 1.0
    for p, q in ((ax - bx, ax - x0), (bx - ax, x1 - ax), (ay - by, ay - y0), (by - ay, y1 - ay)):
        if abs(p) < 1e-9:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return False
    return True


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def label_positions(chart: dict[str, Any], width_pt: float, height_pt: float) -> list[list[str | None]]:
    """每個點的數值寫在哪一邊：``[每條線[每個點 "above"｜"below"｜"right"｜"left"｜None]]``。

    None＝不寫：這個點沒有數值，或同一個位置已經有另一條線寫了一樣的數值（例：每條線的 Initial 都是 100%）。
    做法：把點、線段換算成圖上的位置（估的，不必很準），每個點依序試四邊，挑「數值的方框」壓到最少東西的那一邊
    ——線段（每一條線的）、別的標記、已經寫好的數值；一樣時取上面。同一份資料永遠得到同一個結果。
    """
    categories, series = chart["categories"], chart["series"]
    size = float(chart.get("font_size") or 12)
    unit = str(chart.get("unit") or "")
    values = [v for item in series for v in item["values"] if v is not None]
    low = float(chart["y_min"]) if chart.get("y_min") is not None else min(values)
    high = float(chart["y_max"]) if chart.get("y_max") is not None else max(values)
    span = (high - low) or 1.0
    plot_w = PLOT_W * width_pt
    plot_h = (PLOT_H_LEGEND if len(series) > 1 else PLOT_H) * height_pt
    step = plot_w / len(categories)

    def at(index: int, value: float) -> tuple[float, float]:      # y 往上為正
        return ((index + 0.5) * step, (value - low) / span * plot_h)

    points = [[None if v is None else at(i, float(v)) for i, v in enumerate(item["values"])] for item in series]
    segments = [(line[i], line[i + 1]) for line in points for i in range(len(line) - 1)
                if line[i] is not None and line[i + 1] is not None]
    markers = [(n, i, pt) for n, line in enumerate(points) for i, pt in enumerate(line) if pt is not None]
    radius, gap, text_h = MARKER_PT / 2 + 1.5, 2.5, size * 1.15
    placed: list[tuple[int, str, tuple[float, float, float, float]]] = []     # (第幾個點, 文字, 方框)
    out: list[list[str | None]] = []
    for n, item in enumerate(series):
        row: list[str | None] = []
        for i, value in enumerate(item["values"]):
            pt = points[n][i]
            if pt is None:
                row.append(None)
                continue
            text = label_text(float(value), unit)
            # 同一個位置已經有一樣的數值：不重複寫
            if any(index == i and same == text and abs((box[1] + box[3]) / 2 - pt[1]) <= radius + gap + text_h
                   for index, same, box in placed):
                row.append(None)
                continue
            text_w = textmetrics.text_width(text, size, True)
            x, y = pt
            boxes = {
                "above": (x - text_w / 2, y + radius + gap, x + text_w / 2, y + radius + gap + text_h),
                "below": (x - text_w / 2, y - radius - gap - text_h, x + text_w / 2, y - radius - gap),
                "right": (x + radius + gap, y - text_h / 2, x + radius + gap + text_w, y + text_h / 2),
                "left": (x - radius - gap - text_w, y - text_h / 2, x - radius - gap, y + text_h / 2),
            }

            def cost(side: str) -> float:
                box = boxes[side]
                grown = (box[0] - 1.5, box[1] - 1.5, box[2] + 1.5, box[3] + 1.5)
                total = 10.0 * sum(_crosses(a, b, grown) for a, b in segments)
                total += 10.0 * sum(_overlap(grown, other) for _, _, other in placed)
                total += 6.0 * sum(_overlap(grown, (mx - radius, my - radius, mx + radius, my + radius))
                                   for m, j, (mx, my) in markers if (m, j) != (n, i))
                if box[1] < 0 or box[0] < 0 or box[2] > plot_w:      # 超出繪圖區的下緣、左右：會壓到座標軸的字
                    total += 8.0
                return total + 0.1 * SIDES.index(side)

            side = min(SIDES, key=cost)
            placed.append((i, text, boxes[side]))
            row.append(side)
        out.append(row)
    return out


def _point_label(labels: Any, index: int, side: str | None, number_format: str, size: float) -> None:
    """這一個點自己的數值標籤（``c:dLbl``）：寫在哪一邊，或不寫。"""
    label = labels._insert_dLbl_in_sequence(index)
    if side is None:
        for child in list(label):
            if child.tag != qn("c:idx"):
                label.remove(child)
        etree.SubElement(label, qn("c:delete")).set("val", "1")
        return
    props = label.find(qn("c:spPr"))
    fmt = etree.Element(qn("c:numFmt"))
    fmt.set("formatCode", number_format)
    fmt.set("sourceLinked", "0")
    props.addprevious(fmt)
    etree.SubElement(props, qn("a:noFill"))
    etree.SubElement(etree.SubElement(props, qn("a:ln")), qn("a:noFill"))
    run = label.find(qn("c:txPr")).find(qn("a:p")).find(qn("a:pPr")).find(qn("a:defRPr"))
    run.set("sz", str(int(round(size * 100))))
    run.set("b", "1")
    _solid(run, "a:solidFill", TEXT)
    where = etree.Element(qn("c:dLblPos"))
    where.set("val", {"above": "t", "below": "b", "right": "r", "left": "l"}[side])
    label.find(qn("c:showLegendKey")).addprevious(where)


def _solid(parent: Any, tag: str, color: str) -> Any:
    """在 ``parent`` 底下放一個實心填色（``a:solidFill``）；``tag`` 之前已經有的同名元素先拿掉。"""
    for old in parent.findall(qn(tag)):
        parent.remove(old)
    fill = etree.SubElement(parent, qn(tag))
    etree.SubElement(fill, qn("a:srgbClr")).set("val", color)
    return fill


def _font(font: Any, size: float, color: str = TEXT, bold: bool = False) -> None:
    font.size = Pt(size)
    font.bold = bold
    font.color.rgb = RGBColor.from_string(color)


def _axis_title(axis: Any, text: str, size: float) -> None:
    axis.has_title = True
    frame = axis.axis_title.text_frame
    frame.text = text
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            _font(run.font, size, TEXT_SOFT)


def render_chart(builder: Any, slide: Any, payload: dict[str, Any], box: tuple[int, int, int, int]) -> Any | None:
    """畫一張折線圖。``builder`` 提供 problem()。"""
    chart_spec = payload.get("chart")
    problems = check_chart(chart_spec)
    for problem in problems:
        builder.problem(f"折線圖：{problem}")
    if problems:
        return None
    categories, series = chart_spec["categories"], chart_spec["series"]
    size = float(chart_spec.get("font_size") or 12)
    unit = str(chart_spec.get("unit") or "")
    number_format = '0"%s"' % unit if unit else "General"
    data = CategoryChartData(number_format=number_format)
    data.categories = categories
    for item in series:
        data.add_series(item["name"], [None if v is None else float(v) for v in item["values"]])
    left, top, width, height = box
    frame = slide.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Emu(left), Emu(top), Emu(width), Emu(height), data)
    chart = frame.chart
    chart.has_title = False
    chart.font.size = Pt(size)
    chart.font.color.rgb = RGBColor.from_string(TEXT)
    chart.has_legend = len(series) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
        _font(chart.legend.font, size, TEXT)

    # ---- 座標軸與格線：淡灰色的細實線，不搶資料的注意力 ----
    x_axis, y_axis = chart.category_axis, chart.value_axis
    x_axis.has_major_gridlines = False
    x_axis.major_tick_mark = x_axis.minor_tick_mark = XL_TICK_MARK.NONE
    x_axis.format.line.color.rgb = RGBColor.from_string(AXIS)
    x_axis.format.line.width = Pt(0.75)
    _font(x_axis.tick_labels.font, size, TEXT)
    y_axis.has_major_gridlines = True
    y_axis.major_gridlines.format.line.color.rgb = RGBColor.from_string(GRID)
    y_axis.major_gridlines.format.line.width = Pt(0.75)
    y_axis.major_tick_mark = y_axis.minor_tick_mark = XL_TICK_MARK.NONE
    y_axis.format.line.fill.background()                         # Y 軸本身不畫線：格線已經夠了
    y_axis.tick_labels.number_format = number_format
    y_axis.tick_labels.number_format_is_linked = False
    _font(y_axis.tick_labels.font, size, TEXT_SOFT)
    if chart_spec.get("y_min") is not None:
        y_axis.minimum_scale = float(chart_spec["y_min"])
    if chart_spec.get("y_max") is not None:
        y_axis.maximum_scale = float(chart_spec["y_max"])
    if chart_spec.get("y_step"):
        y_axis.major_unit = float(chart_spec["y_step"])
    if chart_spec.get("x_title"):
        _axis_title(x_axis, str(chart_spec["x_title"]), size)
    if chart_spec.get("y_title"):
        _axis_title(y_axis, str(chart_spec["y_title"]), size)

    # ---- 線、標記與數值 ----
    plot = chart.plots[0]
    show = chart_spec.get("labels", True) is not False
    sides = label_positions(chart_spec, width / EMU_PER_PT, height / EMU_PER_PT) if show else []
    for index, line in enumerate(plot.series):
        if show:
            labels = line.data_labels
            labels.number_format = number_format
            labels.number_format_is_linked = False
            labels.position = XL_LABEL_POSITION.ABOVE
            labels.show_value = True
            _font(labels.font, size, TEXT, bold=True)
            for i, side in enumerate(sides[index]):
                if series[index]["values"][i] is not None:
                    _point_label(labels._element, i, side, number_format, size)
        color = RGBColor.from_string(SERIES_COLORS[index])
        line.smooth = False
        line.format.line.color.rgb = color
        line.format.line.width = Pt(LINE_PT)
        line.marker.style = SERIES_MARKERS[index]
        line.marker.size = MARKER_PT
        line.marker.format.fill.solid()
        line.marker.format.fill.fore_color.rgb = color
        line.marker.format.line.color.rgb = RGBColor.from_string("FFFFFF")      # 標記外面一圈白邊：和線交會時仍看得清楚
        line.marker.format.line.width = Pt(1.5)
        ln = line._element.find(qn("c:spPr")).find(qn("a:ln"))
        ln.set("cap", "rnd")
        for old in ln.findall(qn("a:round")):
            ln.remove(old)
        etree.SubElement(ln, qn("a:round"))
    # 圖表的底不填色、不加框：背景是範本的（使用者：報告每一頁都以範本為背景）
    space = chart._chartSpace
    props = space.find(qn("c:spPr"))
    if props is None:
        props = etree.SubElement(space, qn("c:spPr"))
        anchor = space.find(qn("c:txPr"))
        if anchor is not None:                                  # c:spPr 要排在 c:txPr 前面
            space.remove(props)
            anchor.addprevious(props)
    for child in list(props):
        props.remove(child)
    etree.SubElement(props, qn("a:noFill"))
    etree.SubElement(etree.SubElement(props, qn("a:ln")), qn("a:noFill"))
    frame.name = str(chart_spec.get("name") or "折線圖")
    return frame


def describe(chart: dict[str, Any]) -> str:
    """一張圖畫了什麼（給備忘稿與紀錄用）：``X1：Initial 100%、1H 80%…``。"""
    unit = str(chart.get("unit") or "")
    lines = []
    for item in chart.get("series") or []:
        points = [f"{name} {label_text(float(value), unit)}" for name, value in zip(chart["categories"], item["values"])
                  if value is not None]
        lines.append(f"{item['name']}：{'、'.join(points)}")
    return "；".join(lines)


__all__ = ["SERIES_COLORS", "check_chart", "label_positions", "label_text", "render_chart", "describe"]
