"""給視覺辨識看的影像：標記圖、放大圖、總覽表。

* **標記圖**：整頁縮圖，四周有 0–1000 的千分座標尺、淡色格線，並畫上候選區塊的編號框
  （紅 F = 圖片/圖表、藍 T = 表格、綠 B = 文字區塊）。
* **放大圖**：把頁面的一小塊放大，尺規仍標示「整頁」的千分座標，方便讀小字與精修切圖邊界。
* **總覽表**：多張縮圖排成一張，用於快速瀏覽全部頁面、檢查切圖結果或投影片。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .geometry import NORM, Box
from .imgio import to_rgb

COLORS = {
    "figure": (225, 30, 30),
    "table": (25, 90, 235),
    "text": (0, 150, 70),
}
GRID_RGBA = (0, 140, 255, 60)
RULER_BG = (246, 246, 246)
RULER_FG = (40, 40, 40)

_CJK_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/wenquanyi/wqy-zenhei/wqy-zenhei.ttc",
    "C:/Windows/Fonts/msjh.ttc",
    "C:/Windows/Fonts/mingliu.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
]
_font_cache: dict[tuple[int, bool], Any] = {}


def get_font(size: int, cjk: bool = False) -> Any:
    """取得字型。標記用的英數字用 Pillow 內建字型；需要中文時找系統的中日韓字型。"""
    key = (int(size), cjk)
    if key in _font_cache:
        return _font_cache[key]
    font: Any = None
    if cjk:
        for candidate in _CJK_FONT_CANDIDATES:
            if Path(candidate).is_file():
                try:
                    font = ImageFont.truetype(candidate, int(size))
                    break
                except Exception:
                    continue
    if font is None:
        font = ImageFont.load_default(size=int(size))
    _font_cache[key] = font
    return font


def _has_cjk(text: str) -> bool:
    return any(ord(c) > 0x2E7F for c in text)


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: Any) -> tuple[int, int]:
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    return right - left, bottom - top


def _nice_step(span: float, target: int = 10) -> float:
    for step in (1, 2, 5, 10, 20, 50, 100, 200):
        if span / step <= target:
            return float(step)
    return 200.0


def _draw_rulers(canvas: Image.Image, origin: tuple[int, int], size: tuple[int, int],
                 x_range: tuple[float, float], y_range: tuple[float, float], margin: int) -> None:
    """在影像四周畫千分座標尺，並在影像上畫淡色格線。"""
    ox, oy = origin
    vw, vh = size
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    grid = ImageDraw.Draw(overlay)
    draw = ImageDraw.Draw(canvas)
    font = get_font(13)

    def axis(lo: float, hi: float, length: int, horizontal: bool) -> None:
        span = hi - lo
        if span <= 0:
            return
        major = _nice_step(span, 11)
        minor = major / 5 if major >= 5 else major / 2 if major >= 2 else major
        first = np.ceil(lo / minor - 1e-9) * minor
        value = first
        while value <= hi + 1e-9:
            pos = (value - lo) / span * length
            is_major = abs(value / major - round(value / major)) < 1e-6
            is_mid = abs(value / (major / 2) - round(value / (major / 2))) < 1e-6
            tick = 10 if is_major else 6 if is_mid else 3
            if horizontal:
                x = ox + pos
                draw.line([(x, oy - tick), (x, oy - 1)], fill=RULER_FG, width=1)
                draw.line([(x, oy + vh), (x, oy + vh + tick - 1)], fill=RULER_FG, width=1)
                if is_major:
                    grid.line([(x, oy), (x, oy + vh - 1)], fill=GRID_RGBA, width=1)
                    label = f"{value:g}"
                    tw, th = _text_size(draw, label, font)
                    lx = min(max(x - tw / 2, 1), canvas.width - tw - 1)
                    draw.text((lx, oy - tick - th - 4), label, fill=RULER_FG, font=font)
                    draw.text((lx, oy + vh + tick + 1), label, fill=RULER_FG, font=font)
            else:
                y = oy + pos
                draw.line([(ox - tick, y), (ox - 1, y)], fill=RULER_FG, width=1)
                draw.line([(ox + vw, y), (ox + vw + tick - 1, y)], fill=RULER_FG, width=1)
                if is_major:
                    grid.line([(ox, y), (ox + vw - 1, y)], fill=GRID_RGBA, width=1)
                    label = f"{value:g}"
                    tw, th = _text_size(draw, label, font)
                    ly = min(max(y - th / 2 - 2, 1), canvas.height - th - 3)
                    draw.text((max(1, ox - tick - tw - 3), ly), label, fill=RULER_FG, font=font)
                    draw.text((ox + vw + tick + 2, ly), label, fill=RULER_FG, font=font)
            value += minor

    axis(x_range[0], x_range[1], vw, True)
    axis(y_range[0], y_range[1], vh, False)
    canvas.paste(Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB"))


def _draw_regions(canvas: Image.Image, regions: Sequence[dict[str, Any]], to_view,
                  clip: tuple[int, int, int, int], layers: Sequence[str],
                  text_labels: bool) -> None:
    draw = ImageDraw.Draw(canvas)
    font = get_font(17)
    small = get_font(12)
    cx0, cy0, cx1, cy1 = clip
    taken: list[tuple[float, float, float, float]] = []
    order = {"text": 0, "table": 1, "figure": 2}
    for region in sorted(regions, key=lambda r: order.get(r["type"], 0)):
        rtype = region["type"]
        if rtype not in layers:
            continue
        color = COLORS.get(rtype, (120, 120, 120))
        x0, y0, x1, y1 = to_view(region["bbox"])
        if x1 <= cx0 or y1 <= cy0 or x0 >= cx1 or y0 >= cy1:
            continue
        x0, y0 = max(x0, cx0), max(y0, cy0)
        x1, y1 = min(x1, cx1 - 1), min(y1, cy1 - 1)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue                                  # 只沾到視野邊緣的一絲，不畫
        width = 1 if rtype == "text" else 3
        draw.rectangle([x0, y0, x1, y1], outline=color, width=width)
        if rtype == "text" and not text_labels:
            continue
        label = region["id"]
        use = small if rtype == "text" else font
        tw, th = _text_size(draw, label, use)
        pad = 3
        bw, bh = tw + 2 * pad, th + 2 * pad + 2
        # 優先放在框的左上角外側；空間不足或會蓋到別的標籤時改放框內
        candidates = [(x0, y0 - bh), (x0, y0), (x1 - bw, y0 - bh), (x1 - bw, y0), (x0, y1 - bh)]
        chosen = None
        for lx, ly in candidates:
            if ly < cy0 or lx < cx0 or lx + bw > cx1 or ly + bh > cy1:
                continue
            rect = (lx, ly, lx + bw, ly + bh)
            if any(not (rect[2] <= t[0] or rect[0] >= t[2] or rect[3] <= t[1] or rect[1] >= t[3])
                   for t in taken):
                continue
            chosen = rect
            break
        if chosen is None:
            chosen = (x0, max(cy0, y0), x0 + bw, max(cy0, y0) + bh)
        taken.append(chosen)
        draw.rectangle(chosen, fill=color)
        draw.text((chosen[0] + pad, chosen[1] + pad - 1), label, fill=(255, 255, 255), font=use)


def _header(canvas: Image.Image, text: str, height: int) -> None:
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, canvas.width, height - 1], fill=(32, 32, 32))
    font = get_font(14, cjk=_has_cjk(text))
    draw.text((8, (height - 16) // 2), text, fill=(255, 255, 255), font=font)


def render_view(img: np.ndarray, regions: Sequence[dict[str, Any]], size: int = 1600,
                layers: Sequence[str] = ("figure", "table", "text"), text_labels: bool = False,
                title: str = "", legend: str | None = None) -> Image.Image:
    """整頁標記圖。``legend`` 可換掉標題列的圖例說明（框的意義不是候選區塊時使用）。"""
    h, w = img.shape[:2]
    factor = size / max(h, w)
    vw, vh = max(1, int(round(w * factor))), max(1, int(round(h * factor)))
    interp = cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC
    page = Image.fromarray(to_rgb(cv2.resize(img, (vw, vh), interpolation=interp)))

    margin, header = 40, 24
    canvas = Image.new("RGB", (vw + 2 * margin, vh + 2 * margin + header), RULER_BG)
    origin = (margin, margin + header)
    canvas.paste(page, origin)
    _draw_rulers(canvas, origin, (vw, vh), (0, NORM), (0, NORM), margin)

    def to_view(bbox: Sequence[int]) -> tuple[float, float, float, float]:
        return (origin[0] + bbox[0] * factor, origin[1] + bbox[1] * factor,
                origin[0] + bbox[2] * factor, origin[1] + bbox[3] * factor)

    clip = (origin[0], origin[1], origin[0] + vw, origin[1] + vh)
    _draw_regions(canvas, regions, to_view, clip, layers, text_labels)
    if legend is None:
        legend = "red F=figure  blue T=table  green B=text block  |  rulers: 0-1000 page coords"
    _header(canvas, f"{title}  |  {legend}" if title else legend, header)
    return canvas


def render_zoom(img: np.ndarray, box: Box, size: int = 1400,
                regions: Sequence[dict[str, Any]] = (), max_upscale: float = 3.0,
                layers: Sequence[str] = ("figure", "table", "text"), title: str = "") -> Image.Image:
    """局部放大圖；尺規為整頁千分座標。"""
    h, w = img.shape[:2]
    box = box.clip(w, h)
    if box.is_empty():
        raise ValueError("放大範圍是空的")
    factor = min(size / max(box.w, box.h), max_upscale)
    vw, vh = max(1, int(round(box.w * factor))), max(1, int(round(box.h * factor)))
    interp = cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC
    patch = cv2.resize(img[box.y0:box.y1, box.x0:box.x1], (vw, vh), interpolation=interp)
    page = Image.fromarray(to_rgb(patch))

    margin, header = 44, 24
    canvas = Image.new("RGB", (max(vw + 2 * margin, 560), vh + 2 * margin + header), RULER_BG)
    origin = (margin, margin + header)
    canvas.paste(page, origin)
    x_range = (box.x0 * NORM / w, box.x1 * NORM / w)
    y_range = (box.y0 * NORM / h, box.y1 * NORM / h)
    _draw_rulers(canvas, origin, (vw, vh), x_range, y_range, margin)

    def to_view(bbox: Sequence[int]) -> tuple[float, float, float, float]:
        return (origin[0] + (bbox[0] - box.x0) * factor, origin[1] + (bbox[1] - box.y0) * factor,
                origin[0] + (bbox[2] - box.x0) * factor, origin[1] + (bbox[3] - box.y0) * factor)

    clip = (origin[0], origin[1], origin[0] + vw, origin[1] + vh)
    _draw_regions(canvas, regions, to_view, clip, layers, text_labels=True)
    norm = box.to_norm(w, h)
    info = f"zoom x{factor:.2f}  box={norm}  (rulers: 0-1000 page coords)"
    _header(canvas, f"{title}  |  {info}" if title else info, header)
    return canvas


def contact_sheet(items: Sequence[tuple[Any, str]], cols: int | None = None, thumb: int = 420,
                  title: str = "") -> Image.Image:
    """總覽表。``items`` 為 ``(影像或路徑, 標籤)``；縮圖維持比例、加外框，底下附標籤。"""
    if not items:
        raise ValueError("沒有可排版的影像")
    images: list[Image.Image] = []
    for source, _ in items:
        if isinstance(source, Image.Image):
            im = source
        elif isinstance(source, np.ndarray):
            im = Image.fromarray(to_rgb(source))
        else:
            im = Image.open(source)
        images.append(im.convert("RGB"))
    cols = cols or (1 if len(items) == 1 else 2 if len(items) <= 4 else 3 if len(items) <= 9 else 4)
    rows = (len(items) + cols - 1) // cols
    gap, label_h, header = 14, 24, 26 if title else 0
    cell_w = thumb
    tallest = max(im.height / im.width for im in images)
    cell_h = int(thumb * min(max(tallest, 0.3), 1.45))      # 儲存格比例跟著內容走
    sheet = Image.new("RGB", (cols * cell_w + (cols + 1) * gap,
                              header + rows * (cell_h + label_h) + (rows + 1) * gap), (225, 227, 230))
    draw = ImageDraw.Draw(sheet)
    if title:
        _header(sheet, title, header)
    for n, (im, (_, label)) in enumerate(zip(images, items)):
        scale = min(cell_w / im.width, cell_h / im.height, 3.0)
        resized = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))),
                            Image.LANCZOS if scale < 1 else Image.BICUBIC)
        col, row = n % cols, n // cols
        x = gap + col * (cell_w + gap) + (cell_w - resized.width) // 2
        y = header + gap + row * (cell_h + label_h + gap) + (cell_h - resized.height) // 2
        sheet.paste(resized, (x, y))
        draw.rectangle([x - 1, y - 1, x + resized.width, y + resized.height], outline=(120, 124, 130))
        font = get_font(14, cjk=_has_cjk(label))
        draw.text((gap + col * (cell_w + gap) + 2,
                   header + gap + row * (cell_h + label_h + gap) + cell_h + 4),
                  label, fill=(20, 20, 20), font=font)
    return sheet
