"""對照分析：拆解一份「已經做好的報告簡報」，用來學習使用者的報告邏輯。

給一份做好的 PPTX（以及它所根據的表單掃描檔），輸出：

* 每張投影片的版面、文字（層級、字級、粗體、顏色）、表格（內容、合併儲存格、欄寬、底色、
  特別標示的儲存格）、圖表資料、圖片（位置、大小、裁切）與標註用的圖形（紅框、箭頭…）
* 每張圖片另存成檔案，並在掃描頁上**找出它是從哪一頁的哪個範圍剪下來的**（千分座標）、
  對應自動偵測的哪個候選區塊、四邊留了多少空白
* 表單各頁「被用到的範圍」標記圖，以及每張投影片的預覽圖

結果寫到 ``inbox/_study/<簡報名稱>/``（不進 git）：``deck.md`` 給人和 Claude 讀，``deck.json`` 給程式用。
"""

from __future__ import annotations

import io
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import cv2
import numpy as np
from PIL import Image

from .config import Config
from .geometry import Box
from .imgio import from_pil, to_gray
from .job import Job, JobError, slugify
from .template import Format, _aspect, _cm, open_presentation, ph_type_name

Log = Callable[[str], None]
Transform = Callable[[float, float, float, float], tuple[float, float, float, float]]

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_ALIGN = {"l": "left", "ctr": "center", "r": "right", "just": "justify", "dist": "justify"}
_OLE_EXT = {"Excel.Sheet.12": ".xlsx", "Excel.Sheet.8": ".xls", "Excel.SheetMacroEnabled.12": ".xlsm",
            "Word.Document.12": ".docx", "Word.Document.8": ".doc", "PowerPoint.Show.12": ".pptx",
            "Excel.Chart.8": ".xls", "AcroExch.Document.DC": ".pdf", "Acrobat.Document.DC": ".pdf"}


# ---------------------------------------------------------------- 讀取簡報：樣式
def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _color_child(node: Any) -> str | None:
    """顏色節點（solidFill、lnRef…）底下的顏色 → '#RRGGBB'；主題色回傳主題色名稱。"""
    if node is None:
        return None
    for child in node:
        kind = _local(child.tag)
        if kind == "srgbClr":
            return "#" + child.get("val", "").upper()
        if kind == "schemeClr":
            return "主題色:" + child.get("val", "")
        if kind == "sysClr":
            return "#" + child.get("lastClr").upper() if child.get("lastClr") else "系統色:" + child.get("val", "")
        if kind == "prstClr":
            return "色名:" + child.get("val", "")
    return None


def _solid_color(parent: Any) -> str | None:
    return _color_child(parent.find(f"{_A}solidFill")) if parent is not None else None


def _fill_of(parent: Any) -> str | None:
    """spPr／tcPr 的填滿：純色回傳顏色，其餘回傳種類。"""
    if parent is None:
        return None
    for child in parent:
        kind = _local(child.tag)
        if kind == "solidFill":
            return _color_child(child)
        if kind in ("noFill", "gradFill", "blipFill", "pattFill"):
            return {"noFill": "無填滿", "gradFill": "漸層", "blipFill": "圖片", "pattFill": "圖樣"}[kind]
    return None


def _run_style(run: Any) -> dict[str, Any]:
    props = run.find(f"{_A}rPr")
    style: dict[str, Any] = {}
    if props is None:
        return style
    if props.get("sz"):
        style["size"] = round(int(props.get("sz")) / 100, 1)
    if props.get("b") in ("1", "true"):
        style["bold"] = True
    if props.get("i") in ("1", "true"):
        style["italic"] = True
    if props.get("u") not in (None, "none"):
        style["underline"] = True
    if props.get("strike") not in (None, "noStrike"):
        style["strike"] = True
    color = _solid_color(props)
    if color:
        style["color"] = color
    highlight = _color_child(props.find(f"{_A}highlight"))
    if highlight:
        style["highlight"] = highlight
    return style


def _paragraphs(frame: Any) -> list[dict[str, Any]]:
    """文字方塊的各段落：文字、層級、對齊，以及字級／粗體／顏色（一段裡有不同樣式時列出各片段）。"""
    out: list[dict[str, Any]] = []
    for paragraph in frame.paragraphs:
        pieces: list[tuple[str, dict[str, Any]]] = []
        for child in paragraph._p:
            kind = _local(child.tag)
            if kind in ("r", "fld"):
                node = child.find(f"{_A}t")
                text = (node.text or "") if node is not None else ""
                if not text:
                    continue
                style = _run_style(child)
                if pieces and pieces[-1][1] == style:
                    pieces[-1] = (pieces[-1][0] + text, style)
                else:
                    pieces.append((text, style))
            elif kind == "br":
                if pieces:
                    pieces[-1] = (pieces[-1][0] + "\n", pieces[-1][1])
        text = "".join(piece for piece, _ in pieces).replace("\v", "\n").strip("\n")
        if not text.strip():
            continue
        entry: dict[str, Any] = {"text": text}
        props = paragraph._p.find(f"{_A}pPr")
        if props is not None:
            if props.get("lvl") and props.get("lvl") != "0":
                entry["level"] = int(props.get("lvl"))
            if props.get("algn") in _ALIGN:
                entry["align"] = _ALIGN[props.get("algn")]
        weights: Counter[str] = Counter()
        for piece, style in pieces:
            if piece.strip():
                weights[json.dumps(style, sort_keys=True, ensure_ascii=False)] += len(piece.strip())
        if weights:
            entry.update(json.loads(weights.most_common(1)[0][0]))
        if len(weights) > 1:
            entry["runs"] = [{"text": piece, **style} for piece, style in pieces if piece.strip()]
        out.append(entry)
    return out


def _shape_style(element: Any) -> dict[str, Any]:
    """圖形的填滿、外框、線寬、虛線與箭頭（用來辨認標註用的紅框、箭頭）。"""
    out: dict[str, Any] = {}
    found = element.xpath("./p:spPr")
    props = found[0] if found else None
    if props is not None:
        fill = _fill_of(props)
        if fill:
            out["fill"] = fill
        line = props.find(f"{_A}ln")
        if line is not None:
            if line.find(f"{_A}noFill") is not None:
                out["line"] = "無外框"
            else:
                color = _solid_color(line)
                if color:
                    out["line"] = color
            if line.get("w"):
                out["line_pt"] = round(int(line.get("w")) / 12700, 2)
            dash = line.find(f"{_A}prstDash")
            if dash is not None and dash.get("val") not in (None, "solid"):
                out["dash"] = dash.get("val")
            for tag, key in (("headEnd", "arrow_start"), ("tailEnd", "arrow_end")):
                node = line.find(f"{_A}{tag}")
                if node is not None and node.get("type") not in (None, "none"):
                    out[key] = node.get("type")
    style = element.xpath("./p:style")
    if style:                                           # 沒有明確設定時沿用圖形樣式的主題色
        for key, tag in (("fill", "fillRef"), ("line", "lnRef")):
            node = style[0].find(f"{_A}{tag}")
            if key not in out and node is not None and node.get("idx") not in (None, "0"):
                color = _color_child(node)
                if color:
                    out[key] = color
    return out


def _autofit_pct(element: Any) -> float | None:
    """文字方塊若設定「溢位時縮小文字」，回傳實際的縮放百分比。"""
    found = element.xpath("./p:txBody/a:bodyPr/a:normAutofit")
    if found and found[0].get("fontScale"):
        return round(int(found[0].get("fontScale")) / 1000, 1)
    return None


# ---------------------------------------------------------------- 讀取簡報：圖形
def _group_transform(group: Any, parent: Transform) -> Transform:
    """群組內的座標是群組自己的子座標系；回傳把子座標換成投影片座標的函式。"""
    found = group._element.xpath("./p:grpSpPr/a:xfrm")
    if not found:
        return parent
    node = found[0]

    def read(tag: str, a: str, b: str) -> tuple[float, float] | None:
        child = node.find(f"{_A}{tag}")
        if child is None:
            return None
        return float(child.get(a, 0)), float(child.get(b, 0))

    off, ext = read("off", "x", "y"), read("ext", "cx", "cy")
    ch_off, ch_ext = read("chOff", "x", "y"), read("chExt", "cx", "cy")
    if not (off and ext and ch_off and ch_ext) or ch_ext[0] == 0 or ch_ext[1] == 0:
        return parent
    sx, sy = ext[0] / ch_ext[0], ext[1] / ch_ext[1]

    def transform(x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
        return parent(off[0] + (x - ch_off[0]) * sx, off[1] + (y - ch_off[1]) * sy, w * sx, h * sy)

    return transform


def _iter_shapes(shapes: Any, transform: Transform, depth: int = 0) -> Iterator[tuple[Any, Transform, int]]:
    for shape in shapes:
        if hasattr(shape, "shapes"):
            yield from _iter_shapes(shape.shapes, _group_transform(shape, transform), depth + 1)
        else:
            yield shape, transform, depth


def _table_style_names(prs: Any) -> dict[str, str]:
    """簡報內用到的表格樣式：樣式代碼 → 名稱（例如「中等深淺樣式 2 - 輔色 1」）。"""
    from lxml import etree

    names: dict[str, str] = {}
    try:
        for part in prs.part.package.iter_parts():
            if str(part.partname).endswith("tableStyles.xml"):
                for node in etree.fromstring(part.blob).iter(f"{_A}tblStyle"):
                    names[node.get("styleId", "")] = node.get("styleName", "")
    except Exception:
        pass
    return names


def _table_info(shape: Any, style_names: dict[str, str]) -> dict[str, Any]:
    table = shape.table
    n_rows, n_cols = len(table.rows), len(table.columns)
    total_w = sum(int(c.width) for c in table.columns) or 1
    cells: list[list[dict[str, Any]]] = []
    for r in range(n_rows):
        row: list[dict[str, Any]] = []
        for c in range(n_cols):
            cell = table.cell(r, c)
            entry: dict[str, Any] = {"text": cell.text.replace("\v", "\n")}
            try:
                if cell.is_spanned:
                    entry["spanned"] = True
                elif cell.is_merge_origin:
                    entry["span"] = [int(cell.span_height), int(cell.span_width)]
            except Exception:
                pass
            fill = _fill_of(cell._tc.find(f"{_A}tcPr"))
            if fill:
                entry["fill"] = fill
            paragraphs = _paragraphs(cell.text_frame)
            if paragraphs:
                for key in ("size", "bold", "color", "align", "highlight"):
                    if key in paragraphs[0]:
                        entry[key] = paragraphs[0][key]
                if any("runs" in p for p in paragraphs):
                    entry["paragraphs"] = paragraphs
            row.append(entry)
        cells.append(row)
    found = shape._element.xpath(".//a:tblPr/a:tableStyleId/text()")
    style_id = str(found[0]) if found else None
    return {
        "rows": n_rows, "cols": n_cols, "header_row": bool(table.first_row),
        "banded_rows": bool(table.horz_banding), "first_col": bool(table.first_col),
        "col_widths_pct": [round(100 * int(c.width) / total_w, 1) for c in table.columns],
        "row_heights_cm": [_cm(int(r.height)) for r in table.rows],
        "style_id": style_id, "style_name": style_names.get(style_id or "") or None,
        "cells": cells,
    }


def _chart_info(shape: Any) -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        chart = shape.chart
        info["type"] = chart.chart_type.name if chart.chart_type is not None else None
        if chart.has_title and chart.chart_title.has_text_frame:
            info["title"] = chart.chart_title.text_frame.text
        plots = list(chart.plots)
        if plots:
            info["categories"] = [str(c) for c in plots[0].categories]
        info["series"] = [{"name": s.name, "values": [None if v is None else float(v) for v in s.values]}
                          for plot in plots for s in plot.series]
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _picture_info(shape: Any, image: Any, size_emu: tuple[float, float], target: Path | None) -> dict[str, Any]:
    """圖片的原始大小、在簡報內的再裁切、顯示解析度；``target`` 有給時把「實際顯示的部分」另存。"""
    crop = [min(0.95, max(0.0, float(getattr(shape, f"crop_{side}", 0.0) or 0.0)))
            for side in ("left", "top", "right", "bottom")]
    info: dict[str, Any] = {"format": image.ext, "bytes": len(image.blob), "sha1": image.sha1[:12],
                            "crop": [round(c, 4) for c in crop]}
    try:
        pil = Image.open(io.BytesIO(image.blob))
        pil.load()
    except Exception:
        info["note"] = "向量圖或無法解碼的格式，未另存"
        return info
    width, height = pil.size
    info["source_px"] = [width, height]
    left, top = int(round(crop[0] * width)), int(round(crop[1] * height))
    shown = pil.crop((left, top, max(left + 1, int(round(width - crop[2] * width))),
                      max(top + 1, int(round(height - crop[3] * height)))))
    info["shown_px"] = list(shown.size)
    w_emu, h_emu = size_emu
    if w_emu > 0 and h_emu > 0:
        info["dpi"] = int(round(shown.size[0] / (w_emu / 914400)))
        ratio = (w_emu / h_emu) / (shown.size[0] / shown.size[1])
        if abs(ratio - 1) > 0.03:
            info["stretch"] = round(ratio, 2)            # >1 表示被橫向拉寬
    if target is not None:
        is_photo = image.ext in ("jpg", "jpeg") and shown.mode in ("RGB", "L")
        target = target.with_name(target.name + (".jpg" if is_photo else ".png"))
        if is_photo:
            shown.save(target, quality=92)
        else:
            shown.convert("RGBA" if shown.mode in ("RGBA", "LA", "PA", "P") else "RGB").save(target)
        info["file"] = target.name
    return info


def _format_layouts(cfg: Config | None) -> tuple[str | None, dict[str, list[str]], set[str]]:
    """目前的報告格式：名稱、版面配置 → 投影片類型、母片所有版面配置的名稱。"""
    if cfg is None:
        return None, {}, set()
    try:
        fmt = Format.load(cfg)
    except JobError:
        return None, {}, set()
    mapping: dict[str, list[str]] = defaultdict(list)
    for type_name, spec in fmt.slide_types.items():
        if isinstance(spec, dict) and spec.get("layout"):
            mapping[str(spec["layout"])].append(str(type_name))
    known: set[str] = set()
    catalog = fmt.directory / "catalog.json"
    if catalog.is_file():
        try:
            known = {layout["name"] for layout in json.loads(catalog.read_text(encoding="utf-8"))["layouts"]}
        except Exception:
            known = set()
    return fmt.name, dict(mapping), known


def read_deck(path: str | Path, media_dir: Path | None = None, cfg: Config | None = None) -> dict[str, Any]:
    """讀出簡報的完整內容。``media_dir`` 有給時，把每張圖片（依顯示的裁切範圍）另存到該資料夾。"""
    path = Path(path)
    try:
        prs = open_presentation(path)
    except JobError as exc:
        raise JobError(str(exc).replace("母片檔", "簡報檔")) from exc
    slide_w, slide_h = int(prs.slide_width), int(prs.slide_height)
    format_name, layout_types, known_layouts = _format_layouts(cfg)
    deck: dict[str, Any] = {
        "file": path.name,
        "slide_size_cm": [_cm(slide_w), _cm(slide_h)],
        "aspect": _aspect(slide_w, slide_h),
        "format": format_name,
        "slides": [],
    }
    if media_dir is not None:
        media_dir.mkdir(parents=True, exist_ok=True)
    style_names = _table_style_names(prs)

    def identity(x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
        return x, y, w, h

    for number, slide in enumerate(prs.slides, start=1):
        layout = slide.slide_layout.name
        record: dict[str, Any] = {"number": number, "layout": layout, "title": "", "shapes": []}
        if format_name:
            record["slide_types"] = layout_types.get(layout, [])
            record["layout_in_format"] = layout in known_layouts
        try:
            if slide.shapes.title is not None:
                record["title"] = slide.shapes.title.text_frame.text.replace("\v", " ").strip()
        except Exception:
            pass
        counters: Counter[str] = Counter()
        for z_index, (shape, transform, depth) in enumerate(_iter_shapes(slide.shapes, identity)):
            entry: dict[str, Any] = {"z": z_index, "name": shape.name}
            try:
                entry["shape_type"] = shape.shape_type.name if shape.shape_type is not None else "OTHER"
            except Exception:
                entry["shape_type"] = "OTHER"
            if depth:
                entry["in_group"] = True
            if getattr(shape, "is_placeholder", False):
                entry["placeholder"] = {"idx": int(shape.placeholder_format.idx), "type": ph_type_name(shape)}
            size_emu = (0.0, 0.0)
            try:
                x, y, w, h = transform(float(shape.left), float(shape.top), float(shape.width), float(shape.height))
                size_emu = (w, h)
                entry["box_pct"] = [round(100 * x / slide_w, 1), round(100 * y / slide_h, 1),
                                    round(100 * w / slide_w, 1), round(100 * h / slide_h, 1)]
                entry["size_cm"] = [_cm(int(w)), _cm(int(h))]
            except Exception:
                entry["box_pct"] = None
            try:
                if shape.rotation:
                    entry["rotation"] = round(float(shape.rotation), 1)
            except Exception:
                pass

            try:
                image = shape.image
            except Exception:
                image = None
            if image is not None:
                counters["P"] += 1
                entry["kind"], entry["label"] = "picture", f"P{counters['P']}"
                target = media_dir / f"s{number:02d}_{entry['label']}" if media_dir is not None else None
                entry["picture"] = _picture_info(shape, image, size_emu, target)
            elif entry["shape_type"] in ("PICTURE", "LINKED_PICTURE"):
                counters["P"] += 1
                entry["kind"], entry["label"] = "picture", f"P{counters['P']}"
                entry["picture"] = {"note": "連結到外部檔案的圖片，簡報內沒有影像"}
            elif getattr(shape, "has_table", False) and shape.has_table:
                counters["T"] += 1
                entry["kind"], entry["label"] = "table", f"T{counters['T']}"
                entry["table"] = _table_info(shape, style_names)
            elif getattr(shape, "has_chart", False) and shape.has_chart:
                counters["C"] += 1
                entry["kind"], entry["label"] = "chart", f"C{counters['C']}"
                entry["chart"] = _chart_info(shape)
            elif entry["shape_type"] in ("EMBEDDED_OLE_OBJECT", "LINKED_OLE_OBJECT"):
                counters["O"] += 1
                entry["kind"], entry["label"] = "object", f"O{counters['O']}"
                info: dict[str, Any] = {}
                try:
                    ole = shape.ole_format
                    info["prog_id"] = ole.prog_id
                    blob = ole.blob
                    if blob and media_dir is not None:
                        target = media_dir / f"s{number:02d}_{entry['label']}{_OLE_EXT.get(ole.prog_id or '', '.bin')}"
                        target.write_bytes(blob)
                        info["file"] = target.name
                except Exception as exc:
                    info["note"] = f"無法讀取內嵌物件：{exc}"
                entry["object"] = info
            else:
                has_text = getattr(shape, "has_text_frame", False) and shape.has_text_frame
                paragraphs = _paragraphs(shape.text_frame) if has_text else []
                # 沒填內容的版面配置區在放映時不會顯示，另外歸一類，不當成圖形
                entry["kind"] = "text" if paragraphs else "empty" if entry.get("placeholder") else "shape"
                if paragraphs:
                    entry["paragraphs"] = paragraphs
                    autofit = _autofit_pct(shape._element)
                    if autofit:
                        entry["autofit_pct"] = autofit
                try:
                    entry["auto_shape"] = shape.auto_shape_type.name
                except Exception:
                    pass
                if not entry.get("placeholder"):
                    entry.update(_shape_style(shape._element))
            record["shapes"].append(entry)
        try:
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    record["notes"] = notes
        except Exception:
            pass
        deck["slides"].append(record)
    return deck


# ---------------------------------------------------------------- 找出圖片的來源位置
_PICTURE_LONG_SIDE = 1600           # 圖片取特徵時的長邊上限（像素）
_PICTURE_FEATURES = 4000
_PAGE_FEATURES = 60000
_SEARCH_LONG_SIDE = 1400            # 找相似位置（樣板比對）時頁面的長邊上限
_MIN_INLIERS = 8


@dataclass
class _Features:
    scale: float                    # 取特徵用的影像 ÷ 原始影像
    points: np.ndarray              # (N, 2) float32，取特徵用的影像上的座標
    descriptors: np.ndarray | None  # (N, 128)；圖片為 float32，頁面存成 uint8


def _extract(gray: np.ndarray, long_side: int, limit: int) -> tuple[_Features, np.ndarray]:
    """縮到指定長邊後取 SIFT 特徵；回傳特徵與縮小後的灰階影像。"""
    scale = min(1.0, long_side / max(gray.shape))
    if scale < 1.0:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    keypoints, descriptors = cv2.SIFT_create(nfeatures=limit).detectAndCompute(gray, None)
    points = np.float32([k.pt for k in keypoints]).reshape(-1, 2)
    return _Features(scale, points, descriptors), gray


def _models(src: np.ndarray, dst: np.ndarray, dist: np.ndarray, idx: np.ndarray, strict: bool,
            picture_size: tuple[int, int], max_models: int = 3) -> list[tuple[np.ndarray, int]]:
    """由特徵配對求出「圖片 → 頁面」的相似變換；頁面上有好幾處相似時，逐一找出來。

    ``strict``：只用明顯優於次佳者的配對（一般情況）。否則用寬鬆配對——同一段圖樣在頁面上
    重複出現時，最佳與次佳配對難分高下，要全部保留再靠幾何一致性挑出每一處。
    """
    if strict:
        keep = dist[:, 0] < 0.75 * dist[:, 1]
        query, train = np.nonzero(keep)[0], idx[keep, 0]
        iterations = 2000
    else:
        keep = dist <= np.minimum(300.0, 1.3 * dist[:, :1])
        query, column = np.nonzero(keep)
        train = idx[query, column]
        iterations = 20000
    remaining = np.ones(len(query), dtype=bool)
    width, height = picture_size
    corners = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    out: list[tuple[np.ndarray, int]] = []
    for _ in range(max_models):
        if int(remaining.sum()) < _MIN_INLIERS:
            break
        q, t = query[remaining], train[remaining]
        matrix, inliers = cv2.estimateAffinePartial2D(src[q], dst[t], method=cv2.RANSAC,
                                                      ransacReprojThreshold=3.0, maxIters=iterations,
                                                      confidence=0.999, refineIters=10)
        if matrix is None or inliers is None:
            break
        mask = inliers.ravel().astype(bool)
        count = len(set(q[mask].tolist()))                      # 同一個特徵點只算一次
        scale = math.hypot(matrix[0, 0], matrix[1, 0])
        if count < _MIN_INLIERS or not 0.03 < scale < 30:
            break
        out.append((matrix, count))
        # 下一輪找別處：拿掉落在這個範圍內的配對
        mapped = corners @ matrix[:, :2].T + matrix[:, 2]
        x0, y0, x1, y1 = mapped[:, 0].min(), mapped[:, 1].min(), mapped[:, 0].max(), mapped[:, 1].max()
        points = dst[train]
        inside = (points[:, 0] >= x0) & (points[:, 0] <= x1) & (points[:, 1] >= y0) & (points[:, 1] <= y1)
        if not inside[remaining].any():
            break
        remaining &= ~inside
    return out


def _similarity(picture: np.ndarray, page: np.ndarray, matrix: np.ndarray) -> float:
    """把頁面上對應的範圍轉正成圖片的樣子，回傳兩者的相關係數（1 = 完全相同，0 = 無關）。"""
    height, width = picture.shape
    k = min(1.0, 480 / max(height, width))
    tw, th = max(12, int(round(width * k))), max(12, int(round(height * k)))
    forward = matrix.astype(np.float64).copy()                  # 目標像素 → 頁面像素
    forward[:, 0] *= width / tw
    forward[:, 1] *= height / th
    ratio = math.hypot(forward[0, 0], forward[1, 0])            # 一個目標像素相當於幾個頁面像素
    source = page
    if ratio > 1.5:                                             # 頁面解析度高很多：先模糊再取樣，避免鋸齒
        corners = np.float64([[0, 0], [tw, 0], [tw, th], [0, th]]) @ forward[:, :2].T + forward[:, 2]
        pad = int(3 * ratio) + 2
        x0 = max(0, int(corners[:, 0].min()) - pad)
        y0 = max(0, int(corners[:, 1].min()) - pad)
        x1 = min(page.shape[1], int(corners[:, 0].max()) + pad + 1)
        y1 = min(page.shape[0], int(corners[:, 1].max()) + pad + 1)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return 0.0
        source = cv2.GaussianBlur(page[y0:y1, x0:x1], (0, 0), 0.45 * ratio)
        forward[:, 2] -= (x0, y0)
    warped = cv2.warpAffine(source, forward, (tw, th), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                            borderMode=cv2.BORDER_REPLICATE)
    target = cv2.resize(picture, (tw, th), interpolation=cv2.INTER_AREA)
    a = cv2.GaussianBlur(warped, (0, 0), 1.0).astype(np.float32)
    b = cv2.GaussianBlur(target, (0, 0), 1.0).astype(np.float32)
    margin = 3 if min(tw, th) > 24 else 0                        # 容許幾個像素的對位誤差
    template = b[margin:th - margin, margin:tw - margin]
    if float(template.std()) < 2.0 or float(a.std()) < 2.0:
        return 0.0                                              # 幾乎是空白，無從比較
    score = cv2.matchTemplate(a, template, cv2.TM_CCOEFF_NORMED)
    return float(np.nan_to_num(score, nan=0.0, posinf=0.0, neginf=0.0).max())


def _value(image: np.ndarray) -> np.ndarray | None:
    """彩色影像的明度（三個色版取最大值）；灰階影像回傳 None。

    紅、黃、綠這類鮮豔顏色的標註（紅框、箭頭、螢光筆）在明度裡幾乎和白紙一樣，
    所以用明度比對時，畫在截圖上的標註不會拉低相似度。
    """
    return np.ascontiguousarray(image.max(axis=2)) if image.ndim == 3 else None


def _accepted(inliers: int, score: float) -> bool:
    return (inliers >= _MIN_INLIERS and score >= 0.5) or (inliers >= 25 and score >= 0.3) or inliers >= 60


def _confidence(score: float, inliers: int = 99, short_side: int = 999) -> str:
    """相似度 → 把握度。直接剪下來的圖通常在 0.9 以上；偏低表示圖被改過，或只是內容相似的另一處。

    很小的圖（幾個字、一個符號）在表單上容易有長得一樣的地方，再像也只給「中」。
    """
    if score >= 0.85:
        return "高" if inliers >= 12 and short_side >= 40 else "中"
    return "中" if score >= 0.6 or inliers >= 40 else "低"


def _window_variance(image: np.ndarray, width: int, height: int) -> np.ndarray:
    """每個 ``width × height`` 視窗的灰階變異數（用積分影像計算），大小與樣板比對的結果相同。"""
    total, squares = cv2.integral2(image)
    area = float(width * height)

    def window(table: np.ndarray) -> np.ndarray:
        return table[height:, width:] - table[:-height, width:] - table[height:, :-width] + table[:-height, :-width]

    mean = window(total.astype(np.float64)) / area
    return window(squares.astype(np.float64)) / area - mean * mean


class SourceFinder:
    """在掃描頁上尋找簡報裡的圖片，求出它被剪下來的範圍。

    做法：以 SIFT 特徵比對求出「圖片 → 頁面」的相似變換（平移、縮放、旋轉），再把頁面上對應的
    範圍轉正成圖片的樣子，用相關係數確認兩者真的是同一塊內容。表單上常有重複的圖樣（同一段
    測試圖案印很多次），一般比對找不到時會改用寬鬆比對找出每一處相似的位置，取最相像的一處，
    其餘列為「相似位置」供人工確認。
    """

    def __init__(self, job: Job, long_side: int = 2400):
        self.job = job
        self.long_side = int(long_side)
        self.matcher = cv2.BFMatcher(cv2.NORM_L2)
        self._features: dict[int, _Features] = {}
        self._views: dict[int, tuple[np.ndarray, np.ndarray | None]] = {}
        self._smalls: dict[int, tuple[np.ndarray, float]] = {}
        self._masks: dict[int, Any] = {}

    # ---- 頁面資料 -------------------------------------------------
    def _load_views(self, index: int, scale: float | None = None) -> tuple[np.ndarray, np.ndarray | None]:
        """頁面的灰階與明度版本（縮到取特徵用的大小）。"""
        page = self.job.load_page(index)
        gray, value = to_gray(page), _value(page)
        if scale is None:
            scale = min(1.0, self.long_side / max(gray.shape))
        if scale < 1.0:
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            if value is not None:
                value = cv2.resize(value, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_AREA)
        return gray, value

    def _page(self, index: int) -> _Features:
        if index not in self._features:
            gray, value = self._load_views(index)
            features, reduced = _extract(gray, self.long_side, _PAGE_FEATURES)
            if features.descriptors is not None:
                # SIFT 描述子的值都是 0–255 的整數：每頁都要留著，存成 uint8 省四分之三的記憶體
                features.descriptors = features.descriptors.astype(np.uint8)
            features.scale = gray.shape[0] / self.job.page_size(index)[1]
            self._features[index] = features
            self._keep_views(index, (reduced, value))
            # 找「相似位置」用的小圖（每頁都留著，很小）；第二個值是它相對原始頁面的比例
            k = min(1.0, _SEARCH_LONG_SIDE / max(reduced.shape))
            small = cv2.resize(reduced, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1.0 else reduced
            self._smalls[index] = (small, features.scale * k)
        return self._features[index]

    def _keep_views(self, index: int, views: tuple[np.ndarray, np.ndarray | None]) -> None:
        self._views.pop(index, None)
        self._views[index] = views
        while len(self._views) > 6:                             # 只留最近用到的幾頁，控制記憶體
            self._views.pop(next(iter(self._views)))

    def _page_views(self, index: int) -> tuple[np.ndarray, np.ndarray | None]:
        if index not in self._views:
            self._keep_views(index, self._load_views(index, self._page(index).scale))
        return self._views[index]

    def _score(self, views: tuple[np.ndarray, np.ndarray | None], index: int, matrix: np.ndarray) -> float:
        """圖片與頁面上對應範圍的相似度：灰階與明度兩種比法取較高者。"""
        gray, value = views
        page_gray, page_value = self._page_views(index)
        score = _similarity(gray, page_gray, matrix)
        if value is not None:
            score = max(score, _similarity(value, page_value if page_value is not None else page_gray, matrix))
        return score

    def _margins(self, index: int, box: Box) -> list[int] | None:
        """這個範圍四邊各留了多少空白（千分比；負值表示切到內容）。"""
        from .crop import content_mask, snap_mask_box

        try:
            if index not in self._masks:
                self._masks[index] = content_mask(self.job.load_page(index))
            width, height = self.job.page_size(index)
            tight = snap_mask_box(self._masks[index], box, width, height, grow=0.03, pad=0.0)
        except Exception:
            return None
        if tight.is_empty():
            return None
        return [int(round(1000 * (tight.x0 - box.x0) / width)), int(round(1000 * (tight.y0 - box.y0) / height)),
                int(round(1000 * (box.x1 - tight.x1) / width)), int(round(1000 * (box.y1 - tight.y1) / height))]

    def _similar_places(self, index: int, box: Box, pages: list[int], limit: int = 30) -> list[dict[str, Any]]:
        """各頁上其他和這個範圍長得很像的位置（表單上重複出現的圖樣），依相似度排序。"""
        self._page(index)
        source, factor = self._smalls[index]
        x0, y0 = int(round(box.x0 * factor)), int(round(box.y0 * factor))
        x1, y1 = int(round(box.x1 * factor)), int(round(box.y1 * factor))
        patch = source[y0:y1, x0:x1]
        if patch.size == 0 or min(patch.shape) < 8 or float(patch.std()) < 3.0:
            return []
        shrink = min(1.0, 200 / max(patch.shape))                 # 大範圍再縮小一點，加快比對
        shrink = min(1.0, max(shrink, 12 / min(patch.shape)))     # 但樣板的短邊至少留 12 像素
        out: list[dict[str, Any]] = []
        for target_index in pages:
            self._page(target_index)
            target, target_factor = self._smalls[target_index]
            scale = shrink * target_factor / factor               # 各頁縮圖比例不同時一併換算
            tw, th = max(8, int(round(patch.shape[1] * scale))), max(8, int(round(patch.shape[0] * scale)))
            template = patch if (tw, th) == (patch.shape[1], patch.shape[0]) else \
                cv2.resize(patch, (tw, th), interpolation=cv2.INTER_AREA)
            image = target if shrink >= 1.0 else cv2.resize(target, None, fx=shrink, fy=shrink,
                                                            interpolation=cv2.INTER_AREA)
            if th >= image.shape[0] or tw >= image.shape[1]:
                continue
            score = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
            score = np.clip(np.nan_to_num(score, nan=0.0, posinf=0.0, neginf=0.0), -1.0, 1.0)
            score[_window_variance(image, tw, th) < 4.0] = 0.0    # 幾乎空白的地方算出來的相關係數不可靠
            width, height = self.job.page_size(target_index)
            to_page = 1.0 / (shrink * target_factor)
            for _ in range(limit + 4):
                _, peak, _, (px, py) = cv2.minMaxLoc(score)
                if peak < 0.6:
                    break
                score[max(0, py - th // 2):py + th // 2 + 1, max(0, px - tw // 2):px + tw // 2 + 1] = -1.0
                place = Box.from_list([px * to_page, py * to_page, (px + tw) * to_page,
                                       (py + th) * to_page]).clip(width, height)
                if place.is_empty() or (target_index == index and place.iou(box) > 0.3):
                    continue                                      # 就是它自己
                out.append({"page": target_index, "bbox": place.as_list(), "norm": place.to_norm(width, height),
                            "similarity": round(float(peak), 2)})
        out.sort(key=lambda item: item["similarity"], reverse=True)
        return out[:limit]

    def _nearest_region(self, index: int, box: Box) -> dict[str, Any] | None:
        """這個範圍最接近自動偵測的哪個候選區塊。"""
        best: tuple[float, dict[str, Any], Box] | None = None
        for region in self.job.regions(index):
            other = Box.from_list(region["bbox"])
            iou = box.iou(other)
            if iou > 0 and (best is None or iou > best[0]):
                best = (iou, region, other)
        if best is None:
            return None
        iou, region, other = best
        tol = max(6, int(0.004 * max(self.job.page_size(index))))
        relation = ("相同" if iou >= 0.85 else "比它大（包含它）" if box.contains(other, tol=tol)
                    else "比它小（在它裡面）" if other.contains(box, tol=tol) else "部分重疊")
        return {"id": region["id"], "kind": region.get("kind", region.get("type", "")), "iou": round(iou, 2),
                "norm": region.get("norm"), "relation": relation}

    # ---- 尋找 -----------------------------------------------------
    def locate(self, picture: np.ndarray, pages: list[int] | None = None) -> dict[str, Any] | None:
        """回傳圖片在掃描頁上的來源位置；找不到回傳 None。"""
        full = to_gray(picture)
        short_side = int(min(full.shape))
        if short_side < 10:
            return None
        boost = 1.0
        if max(full.shape) < 500:                               # 小圖先放大，才取得到足夠的特徵
            boost = min(3.0, 500 / max(full.shape))
            full = cv2.resize(full, None, fx=boost, fy=boost, interpolation=cv2.INTER_CUBIC)
        features, gray = _extract(full, _PICTURE_LONG_SIDE, _PICTURE_FEATURES)
        if features.descriptors is None or len(features.points) < _MIN_INLIERS:
            return None
        size = (gray.shape[1], gray.shape[0])
        value = _value(picture)
        if value is not None:
            value = cv2.resize(value, size, interpolation=cv2.INTER_AREA if size[0] < value.shape[1] else cv2.INTER_CUBIC)
        views = (gray, value)
        indexes = pages or [p["index"] for p in self.job.pages]
        matches: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        found: list[dict[str, Any]] = []
        for strict in (True, False):
            for index in indexes:
                page = self._page(index)
                if page.descriptors is None or len(page.points) < _MIN_INLIERS:
                    continue
                if index not in matches:
                    pairs = self.matcher.knnMatch(features.descriptors, page.descriptors.astype(np.float32), k=3)
                    dist = np.full((len(pairs), 3), np.inf, dtype=np.float32)
                    idx = np.zeros((len(pairs), 3), dtype=np.int64)
                    for row, group in enumerate(pairs):
                        for col, match in enumerate(group[:3]):
                            dist[row, col], idx[row, col] = match.distance, match.trainIdx
                    matches[index] = (dist, idx)
                dist, idx = matches[index]
                for matrix, inliers in _models(features.points, page.points, dist, idx, strict, size,
                                               max_models=2 if strict else 6):
                    score = self._score(views, index, matrix)
                    if not _accepted(inliers, score):
                        continue
                    corners = np.float32([[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]])
                    mapped = (corners @ matrix[:, :2].T + matrix[:, 2]) / page.scale     # 原始頁面像素
                    width, height = self.job.page_size(index)
                    box = Box.from_list([mapped[:, 0].min(), mapped[:, 1].min(),
                                         mapped[:, 0].max(), mapped[:, 1].max()]).clip(width, height)
                    if box.is_empty():
                        continue
                    found.append({
                        "page": index, "bbox": box.as_list(), "norm": box.to_norm(width, height),
                        "similarity": round(score, 2), "inliers": inliers,
                        "confidence": _confidence(score, inliers, short_side),
                        "rotation": round(math.degrees(math.atan2(matrix[1, 0], matrix[0, 0])), 1),
                        # 圖片 1 像素相當於頁面幾像素（>1 表示簡報裡的圖解析度比掃描檔低）
                        "page_px_per_picture_px": round(
                            math.hypot(matrix[0, 0], matrix[1, 0]) * boost * features.scale / page.scale, 2),
                        "_matrix": matrix,
                    })
            if found:
                break
        if not found:
            return None
        found.sort(key=lambda item: (item["similarity"], item["inliers"]), reverse=True)
        best = found[0]
        best_box = Box.from_list(best["bbox"])
        best_scale = self._page(best["page"]).scale
        # 表單上長得很像的其他位置逐一精確比較：真正被剪下來的那一處相似度最高
        also = self._similar_places(best["page"], best_box, indexes)
        for place in also:
            scale = self._page(place["page"]).scale
            shifted = best["_matrix"].copy()
            shifted[:, :2] *= scale / best_scale
            shifted[:, 2] = best["_matrix"][:, 2] * (scale / best_scale) + (
                (place["bbox"][0] - best_box.x0) * scale, (place["bbox"][1] - best_box.y0) * scale)
            place["similarity"] = round(self._score(views, place["page"], shifted), 2)
        for item in found[1:]:                                  # 特徵比對在別處找到、樣板比對沒涵蓋的位置
            box = Box.from_list(item["bbox"])
            if item["page"] == best["page"] and box.iou(best_box) > 0.3:
                continue
            if any(a["page"] == item["page"] and Box.from_list(a["bbox"]).iou(box) > 0.3 for a in also):
                continue
            also.append({"page": item["page"], "bbox": item["bbox"], "norm": item["norm"],
                         "similarity": item["similarity"]})
        better = max(also, key=lambda a: a["similarity"], default=None)
        if better is not None and better["similarity"] > best["similarity"] + 0.02:
            also.remove(better)
            also.append({"page": best["page"], "bbox": best["bbox"], "norm": best["norm"],
                         "similarity": best["similarity"]})
            best.update(page=better["page"], bbox=better["bbox"], norm=better["norm"],
                        similarity=better["similarity"],
                        confidence=_confidence(better["similarity"], best["inliers"], short_side))
            best_box = Box.from_list(best["bbox"])
        also = [a for a in also if a["similarity"] >= max(0.5, best["similarity"] - 0.25)]
        if also:
            also.sort(key=lambda a: a["similarity"], reverse=True)
            best["also_count"] = len(also)
            best["also"] = [{k: a[k] for k in ("page", "norm", "similarity")} for a in also[:6]]
        best["region"] = self._nearest_region(best["page"], best_box)
        best["margins"] = self._margins(best["page"], best_box)
        best.pop("_matrix", None)
        return best


def match_pictures(deck: dict[str, Any], media_dir: Path, job: Job, long_side: int = 2400,
                   log: Log = print) -> int:
    """替簡報裡每張已另存的圖片找出掃描頁上的來源位置，寫回 ``deck``；回傳找到的張數。"""
    finder = SourceFinder(job, long_side)
    cache: dict[str, dict[str, Any] | None] = {}
    found = 0
    for slide in deck["slides"]:
        for shape in slide["shapes"]:
            picture = shape.get("picture")
            if not picture or not picture.get("file"):
                continue
            key = f"{picture.get('sha1')}:{picture.get('crop')}"
            if key not in cache:                                # 同一張圖用在好幾張投影片時只找一次
                try:
                    cache[key] = finder.locate(from_pil(Image.open(media_dir / picture["file"])))
                except (OSError, ValueError, cv2.error):
                    cache[key] = None
            source = cache[key]
            where = f"第 {slide['number']} 張 {shape['label']}"
            if source is None:
                log(f"  {where}：掃描頁上找不到來源")
                continue
            page = job.page(source["page"])
            picture["source"] = {**source, "source_name": page.get("source_name", ""),
                                 "source_page": page.get("source_page", source["page"])}
            found += 1
            log(f"  {where}：第 {source['page']} 頁 {source['norm']}（相似度 {source['similarity']:.2f}）")
    return found


def render_usage(deck: dict[str, Any], job: Job, outdir: Path, size: int = 1600) -> list[Path]:
    """表單各頁「被簡報用到的範圍」標記圖：框上標示「S投影片-P圖片」。"""
    from .overlay import render_view

    by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for slide in deck["slides"]:
        for shape in slide["shapes"]:
            source = (shape.get("picture") or {}).get("source")
            if source:
                by_page[source["page"]].append({"type": "figure", "id": f"S{slide['number']}-{shape['label']}",
                                                "bbox": source["bbox"]})
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("p*.jpg"):
        old.unlink()
    out: list[Path] = []
    for index in sorted(by_page):
        view = render_view(job.load_page(index), by_page[index], size=size,
                           title=f"第 {index} 頁：簡報圖片取自的範圍",
                           legend="S=slide  P=picture  |  rulers: 0-1000 page coords")
        path = outdir / f"p{index:03d}.jpg"
        view.save(path, quality=88)
        out.append(path)
    return out


# ---------------------------------------------------------------- 輸出
def _md(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", "<br>")


def _style_bits(style: dict[str, Any], base: dict[str, Any] | None = None) -> list[str]:
    """樣式的文字描述；有 ``base`` 時只列出和它不同的部分。"""
    base = base or {}
    bits = []
    if style.get("size") and style.get("size") != base.get("size"):
        bits.append(f"{style['size']:g}pt")
    if style.get("bold") and not base.get("bold"):
        bits.append("粗體")
    if base.get("bold") and not style.get("bold"):
        bits.append("非粗體")
    for key, label in (("italic", "斜體"), ("underline", "底線"), ("strike", "刪除線")):
        if style.get(key) and not base.get(key):
            bits.append(label)
    if style.get("color") and style.get("color") != base.get("color"):
        bits.append(style["color"])
    if style.get("highlight") and style.get("highlight") != base.get("highlight"):
        bits.append(f"螢光 {style['highlight']}")
    return bits


def _paragraph_md(paragraph: dict[str, Any]) -> str:
    prefix = "　" * int(paragraph.get("level", 0)) + ("• " if paragraph.get("level") else "")
    whole = _style_bits(paragraph)
    if paragraph.get("align") and paragraph["align"] != "left":
        whole.append({"center": "置中", "right": "靠右", "justify": "左右對齊"}.get(paragraph["align"], paragraph["align"]))
    if paragraph.get("runs"):
        parts = []
        for run in paragraph["runs"]:
            bits = _style_bits(run, paragraph)
            parts.append(_md(run["text"]) + (f"〔{'、'.join(bits)}〕" if bits else ""))
        body = "".join(parts)
    else:
        body = _md(paragraph["text"])
    return prefix + body + (f"　〔{'、'.join(whole)}〕" if whole else "")


def _source_md(source: dict[str, Any]) -> str:
    text = (f"**來源：第 {source['page']} 頁 千分座標 {source['norm']}**"
            f"（相似度 {source['similarity']:.2f}・把握度{source['confidence']}）")
    region = source.get("region")
    text += f"｜候選區塊 {region['id']}：{region['relation']}（IoU {region['iou']}）" if region else "｜沒有對應的候選區塊"
    margins = source.get("margins")
    if margins:
        text += f"｜四邊留白 左{margins[0]} 上{margins[1]} 右{margins[2]} 下{margins[3]}‰"
    if abs(source.get("rotation", 0)) >= 2:
        text += f"｜相對掃描頁旋轉 {source['rotation']}°"
    if source.get("also"):
        count = source.get("also_count", len(source["also"]))
        text += f"｜另有 {count} 處相似位置：" + "、".join(
            f"第 {a['page']} 頁 {a['norm']}（{a['similarity']:.2f}）" for a in source["also"]) \
            + ("…" if count > len(source["also"]) else "")
    return text


def _shape_md(shape: dict[str, Any], matched: bool) -> str:
    kind = shape["kind"]
    if kind == "picture":
        picture = shape["picture"]
        size = picture.get("shown_px")
        content = f"{shape['label']} 圖片"
        if size:
            content += f" {size[0]}×{size[1]}px" + (f"（約 {picture['dpi']} dpi）" if picture.get("dpi") else "")
        if picture.get("note"):
            content += f"（{picture['note']}）"
        if any(abs(c) > 0.001 for c in picture.get("crop", [])):
            left, top, right, bottom = (round(100 * c, 1) for c in picture["crop"])
            content += f"｜在簡報內再裁切 左{left}% 上{top}% 右{right}% 下{bottom}%"
        if picture.get("stretch"):
            content += f"｜長寬比被拉伸（寬÷高為原圖的 {picture['stretch']} 倍）"
        if picture.get("source"):
            content += "｜" + _source_md(picture["source"])
        elif matched and picture.get("file"):
            content += "｜掃描頁上找不到來源（可能是另外拍的照片、其他檔案，或經過大幅修改）"
    elif kind == "table":
        table = shape["table"]
        content = f"{shape['label']} 表格 {table['rows']} 列 × {table['cols']} 欄（內容見下）"
    elif kind == "chart":
        content = f"{shape['label']} 圖表 {shape['chart'].get('type')}（資料見下）"
    elif kind == "object":
        info = shape["object"]
        content = f"{shape['label']} 內嵌物件 {info.get('prog_id') or ''}"
        content += f"（已另存 media/{info['file']}）" if info.get("file") else f"（{info.get('note', '未另存')}）"
    elif kind == "text":
        content = "<br>".join(_paragraph_md(p) for p in shape["paragraphs"])
        if shape.get("autofit_pct"):
            content += f"<br>〔文字自動縮小為 {shape['autofit_pct']:g}%〕"
    elif kind == "empty":
        content = "（空的版面配置區，沒有填內容）"
    else:
        content = "圖形：" + (shape.get("auto_shape") or shape.get("shape_type", ""))
    if kind in ("text", "shape"):
        bits = []
        if shape.get("fill"):
            bits.append(f"填滿 {shape['fill']}")
        if shape.get("line"):
            bits.append(f"外框 {shape['line']}" + (f" {shape['line_pt']:g}pt" if shape.get("line_pt") else ""))
        if shape.get("dash"):
            bits.append(f"虛線 {shape['dash']}")
        if shape.get("arrow_start") or shape.get("arrow_end"):
            bits.append("箭頭")
        if bits:
            content += f"｜{'、'.join(bits)}"
    if shape.get("rotation"):
        content += f"｜旋轉 {shape['rotation']}°"
    return content


def _table_md(shape: dict[str, Any]) -> list[str]:
    table = shape["table"]
    lines = ["", f"### {shape['label']} 表格「{_md(shape['name'])}」", "",
             f"- {table['rows']} 列 × {table['cols']} 欄；首列表頭樣式：{'是' if table['header_row'] else '否'}；"
             f"橫條交錯：{'是' if table['banded_rows'] else '否'}"
             + (f"；表格樣式：{table['style_name']}" if table.get("style_name") else ""),
             f"- 欄寬比例 (%)：{table['col_widths_pct']}；列高 (cm)：{table['row_heights_cm']}"]

    def signature(cell: dict[str, Any]) -> tuple[Any, ...]:
        return cell.get("fill"), cell.get("color"), bool(cell.get("bold")), cell.get("size")

    def describe(sig: tuple[Any, ...]) -> str:
        fill, color, bold, size = sig
        bits = ([f"底色 {fill}"] if fill else []) + ([f"字色 {color}"] if color else []) \
            + (["粗體"] if bold else []) + ([f"{size:g}pt"] if size else [])
        return "、".join(bits) or "沿用表格樣式"

    cells = table["cells"]
    has_header = bool(table["header_row"]) and len(cells) > 1
    body_rows = cells[1:] if has_header else cells
    visible = [cell for row in body_rows for cell in row if not cell.get("spanned")]
    common = Counter(signature(c) for c in visible).most_common(1)[0][0] if visible else None
    if has_header:
        header = Counter(signature(c) for c in cells[0] if not c.get("spanned")).most_common(1)
        if header:
            lines.append(f"- 表頭列樣式：{describe(header[0][0])}")
    if common is not None:
        lines.append(f"- 內文儲存格的一般樣式：{describe(common)}")
        special = [f"第 {r} 列第 {c} 欄「{_md(cell['text'])}」：{describe(signature(cell))}"
                   for r, row in enumerate(body_rows, start=2 if has_header else 1)
                   for c, cell in enumerate(row, start=1)
                   if not cell.get("spanned") and signature(cell) != common]
        if special:
            lines.append("- **特別標示的儲存格**：" + "；".join(special[:60])
                         + (f"…（共 {len(special)} 格）" if len(special) > 60 else ""))
    merges = [f"第 {r} 列第 {c} 欄跨 {cell['span'][0]} 列 × {cell['span'][1]} 欄"
              for r, row in enumerate(cells, start=1) for c, cell in enumerate(row, start=1) if cell.get("span")]
    if merges:
        lines.append("- 合併儲存格：" + "；".join(merges))
    lines.append("")

    def row_md(row: list[dict[str, Any]]) -> str:
        return "| " + " | ".join("〃" if c.get("spanned") else _md(c["text"]) for c in row) + " |"

    if cells:
        lines += [row_md(cells[0]), "|" + "---|" * table["cols"], *(row_md(row) for row in cells[1:])]
    return lines


def deck_markdown(deck: dict[str, Any], job: Job | None = None) -> str:
    slides = deck["slides"]
    lines = [f"# 對照分析：{deck['file']}", "",
             f"- 投影片尺寸：{deck['slide_size_cm'][0]} × {deck['slide_size_cm'][1]} cm（{deck['aspect']}），"
             f"共 {len(slides)} 張",
             "- 預覽圖：`slides/slide-NN.png`、總表 `slides/sheet.jpg`；圖片另存在 `media/`（檔名 `s投影片_P編號`）",
             "- 位置與大小以投影片的百分比表示：左,上 / 寬×高。字級沒有列出表示沿用版面的設定"]
    if job is not None:
        lines.append(f"- 對照的表單：報告工作區 `{job.report_id}`（{len(job.pages)} 頁）。圖片來源以該工作區頁面的"
                     "千分座標表示；各頁被用到的範圍見 `pages/pNNN.jpg`")
    if deck.get("format"):
        unknown = sorted({s["layout"] for s in slides if not s.get("layout_in_format")})
        if unknown:
            lines.append(f"- ⚠ 這份簡報有些版面不在目前的報告格式「{deck['format']}」的母片裡："
                         + "、".join(f"「{name}」" for name in unknown))
        else:
            lines.append(f"- 這份簡報用的版面都在目前的報告格式「{deck['format']}」的母片裡")

    lines += ["", "## 總覽", "", "| 張 | 版面 | 對應的投影片類型 | 標題 | 圖 | 表 | 圖表 | 文字方塊 | 其他圖形 |",
              "|---|---|---|---|---|---|---|---|---|"]
    for slide in slides:
        count = Counter(shape["kind"] for shape in slide["shapes"])
        texts = sum(1 for shape in slide["shapes"] if shape["kind"] == "text" and not shape.get("placeholder"))
        types = "、".join(slide.get("slide_types") or []) or ("—" if deck.get("format") else "")
        lines.append(f"| {slide['number']} | {_md(slide['layout'])} | {types} | {_md(slide['title'])} | "
                     f"{count['picture'] or ''} | {count['table'] or ''} | {count['chart'] or ''} | "
                     f"{texts or ''} | {count['shape'] + count['object'] or ''} |")

    if job is not None:
        located = [(slide, shape) for slide in slides for shape in slide["shapes"]
                   if (shape.get("picture") or {}).get("source")]
        missing = [(slide, shape) for slide in slides for shape in slide["shapes"]
                   if shape["kind"] == "picture" and not shape["picture"].get("source")]
        lines += ["", "## 圖片來源（怎麼剪圖）", ""]
        if located:
            lines += ["| 投影片 | 圖片 | 表單頁 | 千分座標 | 相似度 | 候選區塊 | 四邊留白 (‰) 左/上/右/下 | 備註 |",
                      "|---|---|---|---|---|---|---|---|"]
            for slide, shape in located:
                source = shape["picture"]["source"]
                region = source.get("region")
                margins = source.get("margins")
                notes = []
                if abs(source.get("rotation", 0)) >= 2:
                    notes.append(f"旋轉 {source['rotation']}°")
                if source.get("also"):
                    notes.append(f"另有 {source.get('also_count', len(source['also']))} 處相似")
                if source["confidence"] != "高":
                    notes.append(f"把握度{source['confidence']}，請目視確認")
                lines.append(
                    f"| {slide['number']} | {shape['label']} | {source['page']} | {source['norm']} | "
                    f"{source['similarity']:.2f} | "
                    + (f"{region['id']} {region['relation']}" if region else "無") + " | "
                    + ("/".join(str(m) for m in margins) if margins else "—") + f" | {'；'.join(notes)} |")
        else:
            lines.append("沒有任何圖片在掃描頁上找到來源。")
        if missing:
            lines += ["", "掃描頁上找不到來源的圖片（可能是另外拍的照片、其他檔案，或經過大幅修改）："
                      + "、".join(f"第 {slide['number']} 張 {shape['label']}" for slide, shape in missing)]
        used = Counter(shape["picture"]["source"]["page"] for _, shape in located)
        lines += ["", "表單各頁被用到的次數：" + "、".join(
            f"第 {page['index']} 頁 {used.get(page['index'], 0)} 張" for page in job.pages)]

    for slide in slides:
        types = "、".join(slide.get("slide_types") or [])
        lines += ["", f"## 第 {slide['number']} 張｜版面「{slide['layout']}」"
                      + (f"（類型：{types}）" if types else "")
                      + (f"｜標題：{_md(slide['title'])}" if slide["title"] else ""), ""]
        ordered = sorted(slide["shapes"],
                         key=lambda s: ((s.get("box_pct") or [0, 0])[1], (s.get("box_pct") or [0, 0])[0]))
        rows = []
        for shape in ordered:
            box = shape.get("box_pct")
            position = f"{box[0]:g},{box[1]:g} / {box[2]:g}×{box[3]:g}" if box else "—"
            placeholder = shape.get("placeholder")
            role = f"[{placeholder['idx']}] {placeholder['type']}" if placeholder else ""
            rows.append(f"| {_md(shape['name'])} | {role} | {position} | {_shape_md(shape, job is not None)} |")
        if rows:
            lines += ["| 圖形名稱 | 配置區 | 位置 / 大小 (%) | 內容 |", "|---|---|---|---|", *rows]
        else:
            lines.append("（這張投影片沒有內容）")
        for shape in ordered:
            if shape["kind"] == "table":
                lines += _table_md(shape)
            elif shape["kind"] == "chart":
                chart = shape["chart"]
                lines += ["", f"### {shape['label']} 圖表「{_md(shape['name'])}」", "",
                          f"- 類型：{chart.get('type')}" + (f"；標題：{_md(chart['title'])}" if chart.get("title") else "")]
                if chart.get("categories") is not None:
                    lines.append(f"- 類別：{chart['categories']}")
                for series in chart.get("series", []):
                    lines.append(f"- 數列「{_md(series['name'])}」：{series['values']}")
                if chart.get("error"):
                    lines.append(f"- （讀取圖表資料時發生問題：{chart['error']}）")
        if slide.get("notes"):
            lines += ["", f"備忘稿：{_md(slide['notes'])}"]
    return "\n".join(lines) + "\n"


def study_deck(cfg: Config, deck_path: str | Path, job: Job | None = None, out: str | Path | None = None,
               render: bool = True, long_side: int = 2400, log: Log = print) -> Path:
    """拆解一份做好的簡報；有報告工作區時，一併找出每張圖片在掃描頁上的來源位置。回傳輸出資料夾。"""
    deck_path = Path(deck_path)
    if not deck_path.is_file():
        raise JobError(f"找不到簡報檔：{deck_path}")
    outdir = Path(out) if out else cfg.inbox_dir / "_study" / (slugify(deck_path.stem) or "deck")
    media_dir = outdir / "media"
    if media_dir.is_dir():
        for old in media_dir.glob("s[0-9]*_[PO][0-9]*.*"):
            old.unlink()
    deck = read_deck(deck_path, media_dir, cfg)
    count = Counter(shape["kind"] for slide in deck["slides"] for shape in slide["shapes"])
    log(f"簡報：{deck_path.name}｜{len(deck['slides'])} 張投影片｜圖片 {count['picture']}・表格 {count['table']}"
        f"・圖表 {count['chart']}")
    if job is not None:
        deck["matched_against"] = job.report_id
        if count["picture"]:
            log(f"比對圖片來源（對照報告工作區 {job.report_id}，{len(job.pages)} 頁）…")
            found = match_pictures(deck, media_dir, job, long_side, log)
            log(f"圖片來源：{found}／{count['picture']} 張在掃描頁上找到位置")
            pages = render_usage(deck, job, outdir / "pages")
            if pages:
                log(f"表單各頁被用到的範圍：{outdir / 'pages'}（{len(pages)} 頁）")
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "deck.json").write_text(json.dumps(deck, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / "deck.md").write_text(deck_markdown(deck, job), encoding="utf-8")
    log(f"分析結果：{outdir / 'deck.md'}")
    if render:
        from .render import RenderError, render_pptx, slides_sheet

        try:
            pngs = render_pptx(deck_path, outdir / "slides", width=1600)
            if pngs:
                slides_sheet(pngs, outdir / "slides" / "sheet.jpg", title=deck_path.name)
                log(f"投影片預覽：{outdir / 'slides'}（slide-01.png … 與總表 sheet.jpg）")
        except RenderError as exc:
            log(f"⚠ 無法產生預覽圖：{exc}")
    return outdir
