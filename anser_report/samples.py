"""合成掃描檔產生器（測試與自我檢查用）。

產生幾種常見的掃描頁——「報告頁」（照片、圖表、表格、印章、簽名）、「檢查表單」
（整頁表格內嵌照片）、「噴印測試表單」（每一列一條噴嘴測試圖形）、
ANSER 的測試表單（Resolution、Decap Time、Shelf life、Substrate，印刷字取自內建樣板）、
「工作頻率測試頁」（一條一條的圖文噴印，旁邊手寫頻率與等級）與
「連續噴印取樣紙」（白紙上散落的計數噴印，有正有倒、有歪有扁）——
並模擬掃描的歪斜、雜訊、泛黃、陰影與黑邊。
每一頁都附上各元素的真實位置 (truth)，讓測試可以驗證自動切圖的準確度。
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .overlay import _CJK_FONT_CANDIDATES

PAGE_W, PAGE_H = 1654, 2339          # A4 @ 200 dpi
INK = (25, 25, 30)


def _font(size: int) -> Any:
    for candidate in _CJK_FONT_CANDIDATES:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default(size=size)


def make_photo(width: int, height: int, seed: int = 0) -> Image.Image:
    """合成一張像照片的影像：天空漸層、山、地面、建築與雜訊（上方有接近白色的亮區）。"""
    rng = np.random.default_rng(seed)
    yy = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    xx = np.linspace(0, 1, width, dtype=np.float32)[None, :]
    sky_top = np.array([150, 190, 235], np.float32) + rng.uniform(-20, 20, 3)
    sky_low = np.array([238, 242, 248], np.float32)
    img = sky_top[None, None, :] * (1 - yy[..., None]) + sky_low[None, None, :] * yy[..., None]
    img = np.repeat(img, width, axis=1) if img.shape[1] == 1 else img
    img = np.ascontiguousarray(np.broadcast_to(img, (height, width, 3))).copy()

    horizon = 0.55 + 0.08 * np.sin(xx * (6 + seed % 3) + seed) + 0.04 * np.sin(xx * 17 + seed * 2)
    mountain = yy > horizon
    shade = np.array([70, 95, 80], np.float32) + rng.uniform(-15, 15, 3)
    img[mountain] = (shade[None, :] * (0.7 + 0.5 * (yy - horizon))[mountain][:, None]).clip(0, 255)

    ground = yy > 0.78
    ground_color = np.array([120, 105, 80], np.float32) + rng.uniform(-20, 20, 3)
    img[np.broadcast_to(ground, (height, width))] = ground_color

    pil = Image.fromarray(img.clip(0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(pil)
    bx = int(width * (0.15 + 0.1 * (seed % 4)))
    bw, bh = int(width * 0.28), int(height * 0.42)
    by = int(height * 0.80) - bh
    wall = tuple(int(v) for v in (185 + rng.uniform(-25, 25, 3)))
    draw.rectangle([bx, by, bx + bw, by + bh], fill=wall, outline=(60, 60, 60), width=2)
    for r in range(3):
        for c in range(4):
            wx = bx + int(bw * (0.1 + 0.22 * c))
            wy = by + int(bh * (0.12 + 0.28 * r))
            draw.rectangle([wx, wy, wx + int(bw * 0.13), wy + int(bh * 0.16)], fill=(55, 75, 105))
    draw.ellipse([int(width * 0.72), int(height * 0.5), int(width * 0.9), int(height * 0.8)],
                 fill=(45, 110, 60))
    arr = np.asarray(pil).astype(np.float32)
    arr += rng.normal(0, 6, arr.shape)
    arr = cv2.GaussianBlur(arr, (0, 0), 1.0)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


def _paragraph(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, font: Any,
               width: int, line_height: int) -> int:
    """逐字換行寫入段落，回傳段落底部的 y。"""
    line = ""
    for ch in text:
        trial = line + ch
        if draw.textlength(trial, font=font) > width and line:
            draw.text((x, y), line, font=font, fill=INK)
            y += line_height
            line = ch
        else:
            line = trial
    if line:
        draw.text((x, y), line, font=font, fill=INK)
        y += line_height
    return y


def _line_chart(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, font: Any) -> None:
    left, right, top, bottom = x + 90, x + w - 20, y + 50, y + h - 70
    draw.text((x + w // 2 - 110, y + 4), "機房溫度趨勢 (°C)", font=font, fill=INK)
    draw.line([(left, top), (left, bottom), (right, bottom)], fill=INK, width=3)
    for i in range(6):
        ty = bottom - i * (bottom - top) // 5
        draw.line([(left - 8, ty), (left, ty)], fill=INK, width=2)
        draw.text((left - 62, ty - 13), f"{18 + i * 2}", font=font, fill=INK)
    months = ["1月", "3月", "5月", "7月", "9月", "11月"]
    for i, label in enumerate(months):
        tx = left + i * (right - left) // 5
        draw.line([(tx, bottom), (tx, bottom + 8)], fill=INK, width=2)
        draw.text((tx - 22, bottom + 14), label, font=font, fill=INK)
    rng = np.random.default_rng(7)
    for series, color in enumerate([(200, 40, 40), (30, 80, 190)]):
        points = []
        for i in range(11):
            px = left + i * (right - left) // 10
            py = bottom - int((0.25 + 0.5 * rng.random() + 0.12 * series) * (bottom - top) * 0.9)
            points.append((px, py))
        draw.line(points, fill=color, width=4)
        for px, py in points:
            draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=color)
    draw.line([(right - 200, top + 12), (right - 160, top + 12)], fill=(200, 40, 40), width=4)
    draw.text((right - 150, top - 2), "A 區", font=font, fill=INK)
    draw.line([(right - 200, top + 46), (right - 160, top + 46)], fill=(30, 80, 190), width=4)
    draw.text((right - 150, top + 32), "B 區", font=font, fill=INK)


def _bar_chart(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, font: Any) -> None:
    left, right, top, bottom = x + 80, x + w - 20, y + 50, y + h - 70
    draw.text((x + w // 2 - 90, y + 4), "各區設備數量", font=font, fill=INK)
    draw.line([(left, top), (left, bottom), (right, bottom)], fill=INK, width=3)
    values = [0.55, 0.85, 0.4, 0.7]
    colors = [(70, 120, 200), (230, 140, 40), (90, 170, 90), (170, 90, 170)]
    slot = (right - left) // len(values)
    for i, (value, color) in enumerate(zip(values, colors)):
        bx = left + i * slot + slot // 5
        draw.rectangle([bx, bottom - int(value * (bottom - top)), bx + slot * 3 // 5, bottom - 2],
                       fill=color)
        draw.text((bx + 8, bottom + 14), "甲乙丙丁"[i] + "區", font=font, fill=INK)
    for i in range(5):
        ty = bottom - i * (bottom - top) // 4
        draw.line([(left - 8, ty), (left, ty)], fill=INK, width=2)
        draw.text((left - 56, ty - 13), f"{i * 25}", font=font, fill=INK)


def _table(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, rows: list[list[str]], font: Any,
           row_h: int = 54, widths: list[float] | None = None) -> tuple[int, int, int, int]:
    cols = len(rows[0])
    widths = widths or [1 / cols] * cols
    xs = [x]
    for f in widths:
        xs.append(xs[-1] + int(w * f))
    xs[-1] = x + w
    draw.rectangle([x, y, x + w, y + row_h], fill=(222, 226, 232))
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            draw.text((xs[c] + 14, y + r * row_h + 12), cell, font=font, fill=INK)
    for r in range(len(rows) + 1):
        draw.line([(x, y + r * row_h), (x + w, y + r * row_h)], fill=INK, width=2)
    for vx in xs:
        draw.line([(vx, y), (vx, y + len(rows) * row_h)], fill=INK, width=2)
    return x, y, x + w, y + len(rows) * row_h


def _stamp(img: Image.Image, cx: int, cy: int, radius: int, text: str) -> tuple[int, int, int, int]:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    red = (205, 30, 40, 215)
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=red, width=7)
    draw.ellipse([cx - radius + 16, cy - radius + 16, cx + radius - 16, cy + radius - 16],
                 outline=red, width=3)
    font = _font(int(radius * 0.42))
    tw = draw.textlength(text, font=font)
    draw.text((cx - tw / 2, cy - radius * 0.28), text, font=font, fill=red)
    img.paste(Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB"))
    return cx - radius, cy - radius, cx + radius, cy + radius


def _signature(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, seed: int = 3
               ) -> tuple[int, int, int, int]:
    rng = np.random.default_rng(seed)
    t = np.linspace(0, 1, 160)
    px = x + t * w
    py = y + h / 2 + (np.sin(t * 22 + rng.random() * 3) * 0.32 + np.sin(t * 9) * 0.18) * h * (0.6 + 0.4 * np.sin(t * 5))
    pts = [(float(a), float(b)) for a, b in zip(px, py)]
    draw.line(pts, fill=(25, 45, 140), width=4, joint="curve")
    return int(px.min()), int(py.min()), int(px.max()), int(py.max())


def page_report() -> tuple[Image.Image, dict[str, list[int]]]:
    """報告頁：標題、內文、兩張照片、折線圖、長條圖、表格、簽名、印章。"""
    img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    truth: dict[str, list[int]] = {}
    title_font, body, small = _font(64), _font(30), _font(26)

    draw.text((150, 130), "ANSER 設備巡檢報告", font=title_font, fill=INK)
    draw.text((150, 236), "報告編號：A-2026-1130　　檢查日期：2026/11/30　　檢查人員：王小明",
              font=body, fill=INK)
    draw.line([(150, 290), (PAGE_W - 150, 290)], fill=INK, width=3)
    y = _paragraph(draw, 150, 320,
                   "本次巡檢範圍為三樓資訊機房與一樓配電室，共檢查設備四十二項。機房溫溼度皆在標準範圍內，"
                   "不斷電系統電池已使用滿三年，建議於下一季安排更換；配電盤第二迴路端子有輕微變色，"
                   "已拍照記錄並通知廠商於兩週內複檢。其餘項目均正常，詳細數據請參閱下方圖表與附表。",
                   body, PAGE_W - 300, 46)

    y += 30
    for n, (px, seed) in enumerate([(150, 1), (860, 5)]):
        photo = make_photo(644, 430, seed)
        img.paste(photo, (px, y))
        truth[f"photo{n + 1}"] = [px, y, px + 644, y + 430]
        draw.text((px + 200, y + 446), f"圖 {n + 1}　{'機房現況' if n == 0 else '配電盤端子'}",
                  font=small, fill=INK)
    y += 430 + 100

    y = _paragraph(draw, 150, y,
                   "由圖三可見，A 區全年溫度變化較 B 區平緩；七月因冷氣主機保養停機兩日，溫度曾短暫升高。"
                   "圖四為各區納管設備數量，乙區最多，丙區最少。",
                   body, PAGE_W - 300, 46)
    y += 30
    _line_chart(draw, 150, y, 720, 470, small)
    truth["line_chart"] = [150, y, 870, y + 470]
    _bar_chart(draw, 930, y, 574, 470, small)
    truth["bar_chart"] = [930, y, 1504, y + 470]
    draw.text((390, y + 480), "圖 3　溫度趨勢", font=small, fill=INK)
    draw.text((1120, y + 480), "圖 4　設備數量", font=small, fill=INK)
    y += 470 + 80

    rows = [["項目", "標準值", "量測值", "判定", "備註"],
            ["機房溫度", "18–27 °C", "23.4 °C", "合格", ""],
            ["相對溼度", "40–60 %", "52 %", "合格", ""],
            ["UPS 電池", "≥ 80 %", "71 %", "待改善", "建議更換"],
            ["接地電阻", "≤ 10 Ω", "3.2 Ω", "合格", ""]]
    truth["table"] = list(_table(draw, 150, y, PAGE_W - 300, rows, small,
                                 widths=[0.22, 0.2, 0.2, 0.16, 0.22]))
    y = truth["table"][3] + 50

    draw.text((150, y + 40), "檢查人員：", font=body, fill=INK)
    truth["signature"] = list(_signature(draw, 320, y + 10, 330, 100))
    draw.text((960, y + 40), "主管核章：", font=body, fill=INK)
    truth["stamp"] = list(_stamp(img, 1250, y + 60, 86, "核准"))
    draw = ImageDraw.Draw(img)
    draw.text((PAGE_W // 2 - 40, PAGE_H - 110), "－ 1 －", font=small, fill=INK)
    return img, truth


def page_form() -> tuple[Image.Image, dict[str, list[int]]]:
    """檢查表單：整頁表格，內含 2×2 現場照片、簽名與印章。"""
    img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    truth: dict[str, list[int]] = {}
    head, body, small = _font(48), _font(30), _font(26)
    x0, x1, y = 120, PAGE_W - 120, 130

    def hline(yy: int, a: int = x0, b: int = x1) -> None:
        draw.line([(a, yy), (b, yy)], fill=INK, width=3)

    def vline(xx: int, a: int, b: int) -> None:
        draw.line([(xx, a), (xx, b)], fill=INK, width=3)

    top = y
    hline(y)
    draw.rectangle([x0, y, x1, y + 100], fill=(225, 228, 233))
    draw.text((PAGE_W // 2 - 190, y + 22), "設備檢查紀錄表", font=head, fill=INK)
    y += 100
    hline(y)
    mid = (x0 + x1) // 2
    info = [("設備名稱", "不斷電系統 UPS-03", "設備編號", "E-2031"),
            ("檢查日期", "2026 年 11 月 30 日", "檢查人員", "陳大文")]
    for row in info:
        cells = [x0, x0 + 220, mid, mid + 220, x1]
        for c, text in enumerate(row):
            draw.text((cells[c] + 16, y + 16), text, font=body, fill=INK)
        for cx in cells[1:-1]:
            vline(cx, y, y + 70)
        y += 70
        hline(y)

    items = [["檢查項目", "檢查標準", "結果", "備註"],
             ["外觀檢查", "無破損、無鏽蝕", "正常", ""],
             ["輸入電壓", "220 V ± 10 %", "218 V", ""],
             ["電池電壓", "≥ 12.0 V", "11.6 V", "偏低"],
             ["散熱風扇", "運轉無異音", "正常", ""],
             ["告警紀錄", "無未處理告警", "1 筆", "已排除"]]
    cols = [x0, x0 + 330, x0 + 800, x0 + 1060, x1]
    draw.rectangle([x0, y, x1, y + 62], fill=(235, 237, 240))
    grid_top = y
    for row in items:
        for c, text in enumerate(row):
            draw.text((cols[c] + 16, y + 14), text, font=small, fill=INK)
        y += 62
        hline(y)
    for cx in cols[1:-1]:
        vline(cx, grid_top, y)

    draw.text((x0 + 16, y + 12), "現場照片", font=body, fill=INK)
    y += 60
    hline(y)
    cell_h, labels = 500, ["正面", "背面", "電池組", "銘牌"]
    for r in range(2):
        for c in range(2):
            cx0 = x0 if c == 0 else mid
            pw, ph = (mid - x0) - 60, cell_h - 90
            px, py = cx0 + 30, y + 20
            img.paste(make_photo(pw, ph, 10 + r * 2 + c), (px, py))
            truth[f"photo{r * 2 + c + 1}"] = [px, py, px + pw, py + ph]
            draw.text((cx0 + (mid - x0) // 2 - 40, y + cell_h - 56), labels[r * 2 + c],
                      font=small, fill=INK)
        vline(mid, y, y + cell_h)
        y += cell_h
        hline(y)

    draw.text((x0 + 16, y + 50), "檢查人員簽名", font=body, fill=INK)
    truth["signature"] = list(_signature(draw, x0 + 260, y + 20, 330, 100, seed=9))
    draw.text((mid + 16, y + 50), "主管核章", font=body, fill=INK)
    truth["stamp"] = list(_stamp(img, mid + 420, y + 72, 62, "已核"))
    draw = ImageDraw.Draw(img)
    vline(mid, y, y + 145)
    y += 145
    draw.line([(x0, y), (x1, y)], fill=INK, width=3)
    draw.line([(x0, top), (x0, y)], fill=INK, width=3)
    draw.line([(x1, top), (x1, y)], fill=INK, width=3)
    truth["table"] = [x0, top, x1, y]
    return img, truth


def draw_print_strip(page: Image.Image, x: int, y: int, swath: int = 100, solid_w: int = 82,
                     missing: int = 0, partial: int = 0, angle: float = 0.0, seed: int = 0,
                     first_strength: float = 1.0, broken: Sequence[int] = (),
                     streaks: Sequence[tuple[float, float]] = (), fade: float = 0.0) -> dict[str, Any]:
    """在頁面上畫一條噴嘴測試圖形：直線區 → 實心區塊 → 橫線區 → 噴嘴編號格線。

    ``missing``／``partial``：起噴時整條沒印出來、斷斷續續的直線數（Decap 測試停噴太久的樣子）。
    ``first_strength``：第 1 條直線的濃度（1＝和其他直線一樣；0.75＝略淡但沒有斷開）。
    ``broken``：中間有一段沒印出來的直線（從左數，1 起算），例如 ``(4,)``。
    ``angle``：整條的傾斜角（度，正值＝右端較低），以實心區塊中心為軸。
    ``streaks``：不出墨的噴嘴（噴印高度的比例，例如 ``[(0.2, 0.24)]``）：整條圖形在這幾段高度是一道道白線。
    ``swath``＝200 時是一吋的噴印（半吋是 100）；一吋的 X1 實心區塊又窄又高（``solid_w`` 82 上下）。
    ``fade``：顏色變淡的程度（0＝原本的深色；0.6＝浸過水的樣子——防水測試的紙本，噴印條的偵測找不到這麼淡的）。
    回傳各段的方框（轉正後的座標，也就是沒有傾斜時的位置）。
    """
    rng = np.random.default_rng(seed)
    margin = 60
    grid_start, grid_end = int(round(1.37 * solid_w)), int(round(8.83 * solid_w))
    hatch_end = int(round(1.32 * solid_w))
    lines_w, gap = 74, 5
    width, height = lines_w + gap + solid_w + grid_end, swath
    patch = Image.new("L", (width + 2 * margin, height + 2 * margin), 255)
    draw = ImageDraw.Draw(patch)
    ox, oy = margin, margin
    for n in range(10):                                   # 直線區：10 條細線
        lx = ox + n * 8
        if n < missing:
            continue
        if n < missing + partial:                         # 斷斷續續
            pos = oy
            while pos < oy + height:
                seg = int(rng.integers(3, 9))
                if rng.random() < 0.45:
                    draw.rectangle([lx, pos, lx + 1, min(oy + height - 1, pos + seg)], fill=30)
                pos += seg + int(rng.integers(2, 6))
            continue
        tone = 30 if n or first_strength >= 1.0 else int(round(255 - 225 * first_strength))
        if n + 1 in broken:                               # 中間三成沒印出來
            cut0, cut1 = oy + int(0.35 * height), oy + int(0.65 * height)
            draw.rectangle([lx, oy, lx + 1, cut0 - 1], fill=tone)
            draw.rectangle([lx, cut1, lx + 1, oy + height - 1], fill=tone)
            continue
        draw.rectangle([lx, oy, lx + 1, oy + height - 1], fill=tone)
    sx = ox + lines_w + gap                               # 實心區塊
    draw.rectangle([sx, oy, sx + solid_w - 1, oy + height - 1], fill=70)
    hx0, hx1 = sx + solid_w + 4, sx + solid_w + hatch_end   # 橫線區：每條線由左到右降一個噴嘴
    third = max(1, (hx1 - hx0) // 3)
    for row in range(0, height - 4, 5):
        for step in range(3):
            a, b = hx0 + step * third, hx1 - 1 if step == 2 else hx0 + (step + 1) * third
            draw.rectangle([a, oy + row + step, b, oy + row + step + 1], fill=30)
    draw.rectangle([hx1 - 2, oy, hx1 - 1, oy + height - 1], fill=30)
    gx0, gx1 = sx + solid_w + grid_start, sx + solid_w + grid_end   # 噴嘴編號格線：斜的階梯
    cells = 6
    cell_w = (gx1 - gx0) // cells
    small = _font(13)
    for c in range(cells):
        cx0 = gx0 + c * cell_w
        cx1 = gx1 - 1 if c == cells - 1 else cx0 + cell_w
        for r in range(6):
            ly = oy + min(height - 2, r * (height - 2) // 5 + (c if 0 < r < 5 else 0))
            draw.rectangle([cx0, ly, cx1, ly + 1], fill=30)
            if r < 5:
                draw.text((cx0 + 6, ly + 3), str(1 + c * 5 + r * 30), font=small, fill=30)
        draw.rectangle([cx0, oy, cx0 + 1, oy + height - 1], fill=30)
    draw.rectangle([gx1 - 2, oy, gx1 - 1, oy + height - 1], fill=30)
    for a, b in streaks:                                  # 不出墨的噴嘴：整條圖形橫向的白線
        draw.rectangle([0, oy + int(a * height), patch.width, oy + int(b * height) - 1], fill=255)

    pivot = (sx + solid_w / 2.0, oy + height / 2.0)
    arr = np.asarray(patch)
    if fade:                                              # 浸過水：整條圖形變淡
        arr = (255.0 - (255.0 - arr.astype(np.float32)) * (1.0 - fade)).astype(np.uint8)
    if abs(angle) > 1e-6:                                 # 正值＝右端較低＝畫面上順時針
        matrix = cv2.getRotationMatrix2D(pivot, -angle, 1.0)
        arr = cv2.warpAffine(arr, matrix, (patch.width, patch.height), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    px, py = x - margin, y - margin
    region = np.asarray(page.crop((px, py, px + patch.width, py + patch.height)).convert("RGB")).copy()
    region = np.minimum(region, arr[..., None])           # 疊上去：取較深的
    page.paste(Image.fromarray(region), (px, py))
    solid_x = x + lines_w + gap
    return {
        "lines": [x, y, x + lines_w, y + swath],
        "solid": [solid_x, y, solid_x + solid_w, y + swath],
        "hatch": [solid_x + solid_w + 4, y, solid_x + solid_w + hatch_end, y + swath],
        "grid": [solid_x + solid_w + grid_start, y, solid_x + solid_w + grid_end, y + swath],
        "front": [x, y, solid_x + solid_w + hatch_end, y + swath],
        "full": [x, y, solid_x + solid_w + grid_end, y + swath],
        "angle": angle,
        "missing": missing + partial,
    }


STRIP_ROWS = [  # (列標題, 圈選結果, 噴印條參數)
    ("BASELINE", "OK", {}),
    ("1 MIN", "OK", {}),
    ("5 MIN", "OK", {"angle": -1.5}),                      # 貼歪了：右端較高
    ("10 MIN", "NG", {"missing": 4, "partial": 2}),       # 起噴缺線
    ("15 MIN", "OK", {"angle": 0.8}),
    ("20 MIN", "OK", {}),
]


def page_strips() -> tuple[Image.Image, list[dict[str, Any]]]:
    """噴印測試表單：每一列是「時間｜噴印條｜OK／NG 圈選」。回傳 (頁面, 各噴印條的真實位置)。"""
    img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    title_font, body, small = _font(60), _font(30), _font(26)
    draw.text((640, 120), "Decap Time", font=title_font, fill=INK)
    x0, x1 = 100, PAGE_W - 100
    c1, c2 = 330, 1320
    top = 240
    draw.text((x0 + 16, top + 24), "Ink name：Sigma plus　　Fire Parameter：8.47V 1.9μs　　Temperature：35°C　　Humidity：50%",
              font=small, fill=INK)
    y = top + 90
    draw.line([(x0, top), (x1, top)], fill=INK, width=3)
    draw.line([(x0, y), (x1, y)], fill=INK, width=2)
    for label, cx in (("Testing Time", x0 + 28), ("Test Pattern", c1 + 400), ("Conclusion", c2 + 40)):
        draw.text((cx, y + 18), label, font=body, fill=INK)
    y += 76
    draw.line([(x0, y), (x1, y)], fill=INK, width=2)
    truth: list[dict[str, Any]] = []
    row_h = 172
    for n, (label, verdict, options) in enumerate(STRIP_ROWS):
        draw.text((x0 + 36, y + 66), label, font=body, fill=INK)
        truth.append({**draw_print_strip(img, c1 + 50, y + 36, seed=n, **options), "label": label,
                      "verdict": verdict})
        draw = ImageDraw.Draw(img)
        draw.text((c2 + 34, y + 66), "OK", font=body, fill=INK)
        draw.text((c2 + 134, y + 66), "NG", font=body, fill=INK)
        cx = c2 + (56 if verdict == "OK" else 156)
        draw.ellipse([cx - 44, y + 52, cx + 44, y + 116], outline=(30, 40, 150), width=3)   # 手寫圈選
        y += row_h
        draw.line([(x0, y), (x1, y)], fill=INK, width=2)
    bottom = y
    for vx in (x0, c1, c2, x1):
        draw.line([(vx, top if vx in (x0, x1) else top + 90), (vx, bottom)], fill=INK,
                  width=3 if vx in (x0, x1) else 2)
    draw.line([(x0, bottom), (x1, bottom)], fill=INK, width=3)
    draw.text((x1 - 330, bottom + 20), "文件編號01180505", font=small, fill=INK)
    return img, truth


# ---------------------------------------------------------------- ANSER 的測試表單（判定測試項目用）
def _printed_word(img: Image.Image, name: str, at: Sequence[float] | None = None, dpi: float = 200.0) -> list[int]:
    """把內建的印刷字樣板（:func:`anser_report.classify.form_words`）印在頁面上，回傳方框。

    ``at`` 是字的中心（頁寬、頁高的比例）；省略時用樣板記錄的位置（真實表單上的位置）。
    """
    from .classify import form_words

    word = form_words()[name]
    factor = dpi / word["dpi"]
    tile = cv2.resize(word["image"], None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
    cx, cy = (at or word["at"])[0] * img.width, (at or word["at"])[1] * img.height
    x, y = int(round(cx - tile.shape[1] / 2)), int(round(cy - tile.shape[0] / 2))
    img.paste(Image.new("RGB", (tile.shape[1], tile.shape[0]), INK), (x, y), Image.fromarray(tile))
    return [x, y, x + tile.shape[1], y + tile.shape[0]]


def _rules(img: Image.Image, box: Sequence[float], rows: Sequence[float], cols: Sequence[tuple[float, float, float]]
           ) -> None:
    """表格線。``box``＝外框 (x0, y0, x1, y1)；``rows``＝橫線的 y；``cols``＝直線 (x, 起點 y, 終點 y)，都是比例。"""
    draw = ImageDraw.Draw(img)
    w, h = img.size
    x0, y0, x1, y1 = box
    for y in (y0, *rows, y1):
        draw.line([(x0 * w, y * h), (x1 * w, y * h)], fill=INK, width=3 if y in (y0, y1) else 2)
    for x, ya, yb in ((x0, y0, y1), (x1, y0, y1), *cols):
        draw.line([(x * w, ya * h), (x * w, yb * h)], fill=INK, width=3 if x in (x0, x1) else 2)


PEN = (40, 60, 175)                  # 藍色原子筆


def page_test_form(kind: str = "decap", ink_lines: Sequence[str] | None = None, strips: int | None = None,
                   pen: tuple[int, int, int] = PEN) -> Image.Image:
    """ANSER 的測試表單（印刷字取自內建樣板，位置和真實表單相同）。

    ``kind``：``"od"``（Resolution，8 列）、``"decap"``（Decap Time，9 列，Ink name 欄寫一行）、
    ``"od_inch"``、``"decap_inch"``（一吋墨匣的表單：One Inch Resolution、One Inch Decap Time，見 :func:`_page_inch_form`）、
    ``"shelf_life"``（同一張 Decap Time 表單，Ink name 欄寫「墨水／shelf life N／老化時間」三行）、
    ``"substrate"``（直式，一列一種材質，沒有噴印）。
    ``ink_lines``：Ink name 欄的手寫字（一行一個字串）；``strips``：印幾條噴印（預設每一列都有）；
    ``pen``：手寫字的筆色（黑筆時工具分不出手寫字）。
    """
    if kind == "substrate":
        img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
        _printed_word(img, "logo_anser", at=(0.15, 0.06))
        for name in ("title_substrate", "substrates", "sec_60"):
            _printed_word(img, name)
        top, first, row = 0.085, 0.16, 0.0375
        xs = (0.06, 0.13, 0.365, 0.445, 0.52, 0.59, 0.82, 0.895, 0.97)
        _rules(img, (xs[0], top, xs[-1], first + 20 * row), [0.105, 0.125] + [first + n * row for n in range(20)],
               [(x, 0.125, first + 20 * row) for x in xs[1:-1]])
        draw, note = ImageDraw.Draw(img), _font(46)
        rng = np.random.default_rng(7)
        for n in range(15):                                              # 手寫的分數：左右兩欄各 15 種材質
            for column in (3, 4, 7, 8):
                draw.text(((xs[column - 1] + 0.022) * PAGE_W, (first + n * row + 0.004) * PAGE_H),
                          str(int(rng.integers(0, 6))), font=note, fill=pen)
        draw.text((0.80 * PAGE_W, (first + 20 * row + 0.012) * PAGE_H), "4/30   29/30", font=note, fill=pen)
        return img

    if kind in ("od_inch", "decap_inch"):
        return _page_inch_form(kind, ink_lines, strips, pen)
    if kind not in ("od", "decap", "shelf_life"):
        raise ValueError(f"沒有這種表單：{kind}")
    img = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))            # 橫放
    w, h = img.size
    _printed_word(img, "logo_anser")
    note = _font(40)
    if kind == "od":
        for name in ("title_resolution", "test_conditions", "test_pattern", "optical_density", "recovery"):
            _printed_word(img, name)
        top, first, row, count = 0.135, 0.225, 0.085, 8
        c1, c2, c3 = 0.19, 0.255, 0.885
        _rules(img, (0.03, top, 0.985, first + count * row), [0.185] + [first + n * row for n in range(count)],
               [(c1, first, first + count * row), (c2, 0.185, first + count * row), (c3, 0.185, first + count * row)])
        strip_x = int(0.27 * w)
        ImageDraw.Draw(img).text((0.27 * w, 0.085 * h), "U2 ProS", font=note, fill=pen)
    else:
        for name in ("title_decap_time", "conclusion", "baseline", "min_120"):
            _printed_word(img, name)
        label = _printed_word(img, "ink_name")
        top, first, row, count = 0.108, 0.185, 0.0815, 9
        c1, c2 = 0.165, 0.82
        _rules(img, (0.03, top, 0.97, first + count * row), [0.155] + [first + n * row for n in range(count)],
               [(c1, 0.155, first + count * row), (c2, 0.155, first + count * row)])
        draw = ImageDraw.Draw(img)
        cell_right = label[2] + 150                                      # Ink name 欄的右邊界
        draw.line([(cell_right, top * h), (cell_right, 0.155 * h)], fill=INK, width=2)
        lines = list(ink_lines) if ink_lines is not None else (
            ["Sigma plus"] if kind == "decap" else ["Sigma plus", "shelf life 1", "12 m"])
        pitch = (0.155 - top) * h / max(1, len(lines))
        for n, text in enumerate(lines):                                 # 一行寫在欄位中間，三行把欄位寫滿
            size = 28 if len(lines) == 1 else 30 if n == 2 else 24       # 最後一行的老化時間寫得比較大
            y = top * h + (n + 0.5) * pitch - size * 0.62
            draw.text((label[2] + 6, y), text, font=_font(size), fill=pen)
        draw.text((0.19 * w, 0.06 * h), "X1", font=note, fill=pen)
        strip_x = int(c1 * w) + 60
    count = count if strips is None else strips
    for n in range(count):
        y = int((first + n * row) * h + (row * h - 100) / 2)
        draw_print_strip(img, strip_x, y, seed=n, missing=3 if kind != "od" and n == count - 1 else 0)
        draw = ImageDraw.Draw(img)
        if kind == "od":                                                 # 右邊手寫的讀值
            draw.text((0.895 * w, y + 4), "C 0.92", font=_font(30), fill=pen)
            draw.text((0.895 * w, y + 50), "K 0.85", font=_font(30), fill=pen)
        else:                                                            # 圈選 OK／NG
            cx = (0.865 if n < count - 1 else 0.905) * w
            draw.text((0.85 * w, y + 28), "OK  /  NG", font=_font(34), fill=INK)
            draw.ellipse([cx - 44, y + 18, cx + 44, y + 82], outline=pen, width=3)
    return img


def _page_inch_form(kind: str, ink_lines: Sequence[str] | None, strips: int | None,
                    pen: tuple[int, int, int]) -> Image.Image:
    """一吋墨匣的表單（``page_test_form`` 的 ``"od_inch"``、``"decap_inch"``）：One Inch Resolution（1st、Recovery 兩大列）
    與 One Inch Decap Time（一張 5 列：Testing Time 與 Recovery 交替）。噴印是一吋高的（swath 200）。"""
    img = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))            # 橫放
    w, h = img.size
    draw = ImageDraw.Draw(img)
    _printed_word(img, "logo_anser")
    label = _printed_word(img, "ink_name", at=(0.075, 0.125) if kind == "decap_inch" else (0.075, 0.20))
    if kind == "od_inch":
        for name in ("title_inch_resolution", "test_conditions_inch", "test_pattern_inch"):
            _printed_word(img, name)
        top, head, bottom = 0.17, 0.235, 0.79
        bands = [(0.265, 0.53), (0.53, 0.79)]                            # 1st、Recovery 兩大列（各有一小列標題）
        c1, c3 = 0.17, 0.885
        _rules(img, (0.03, top, 0.99, bottom), [head, 0.265, 0.295, 0.53, 0.56],
               [(c1, head, 0.295), (c1, 0.53, 0.56), (c3, head, bottom)])
        draw.text((0.28 * w, 0.11 * h), "X1", font=_font(40), fill=pen)
        count = 2 if strips is None else strips
        for n in range(count):
            y = int((bands[n][0] + 0.03) * h + ((bands[n][1] - bands[n][0] - 0.03) * h - 200) / 2)
            draw_print_strip(img, int(0.22 * w) + 60 * n, y, swath=200, seed=n)
            draw = ImageDraw.Draw(img)
            for k, letter in enumerate("CMYK"):                          # 右邊手寫的讀值
                draw.text((0.90 * w, y - 30 + 62 * k), f"{letter} 1.0{k + 2}", font=_font(34), fill=pen)
        return img
    _printed_word(img, "title_inch_decap")
    top, head, first, row, count = 0.105, 0.155, 0.18, 0.144, 5
    c1, c2 = 0.125, 0.94
    _rules(img, (0.03, top, 0.99, first + count * row), [head, first] + [first + n * row for n in range(1, count)],
           [(c1, head, first + count * row), (c2, head, first + count * row)])
    cell_right = label[2] + 150                                          # Ink name 欄的右邊界
    draw.line([(cell_right, top * h), (cell_right, head * h)], fill=INK, width=2)
    lines = list(ink_lines) if ink_lines is not None else ["DP-3K-2"]
    pitch = (head - top) * h / max(1, len(lines))
    for n, text in enumerate(lines):
        size = 28 if len(lines) == 1 else 24
        draw.text((label[2] + 6, top * h + (n + 0.5) * pitch - size * 0.62), text, font=_font(size), fill=pen)
    draw.text((0.22 * w, 0.05 * h), "X1", font=_font(40), fill=pen)
    names = ["BASELINE", "Recovery", "1 MIN", "Recovery", "5 MIN"]
    count = count if strips is None else strips
    for n in range(count):
        y = int((first + n * row) * h + (row * h - 200) / 2)
        draw.text((0.045 * w, y + 80), names[n], font=_font(34), fill=INK)
        draw_print_strip(img, int(c1 * w) + 120 + 40 * (n % 2), y, swath=200, seed=n)
        draw = ImageDraw.Draw(img)
        draw.text((0.948 * w, y + 78), "OK /", font=_font(34), fill=INK)    # 掃描時右緣被切掉：只看得到 OK
        draw.ellipse([0.946 * w, y + 62, 0.982 * w, y + 132], outline=pen, width=3)
    return img


def page_extra() -> Image.Image:
    """補充噴印：橫放的白紙上只有兩條噴嘴測試圖形，右邊手寫時間，左下角手寫墨水、機型、溫濕度。"""
    img = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))
    for n, (y, text) in enumerate(((330, "120 min"), (520, "120 min re"))):
        draw_print_strip(img, 420, y, seed=n)
        ImageDraw.Draw(img).text((1480, y + 22), text, font=_font(44), fill=PEN)
    draw = ImageDraw.Draw(img)
    for n, text in enumerate(("Sigma plus", "X1", "8.47V 1.9us", "35C 50%")):
        draw.text((170, 1010 + n * 66), text, font=_font(40), fill=PEN)
    return img


WATERPROOF_BEFORE = ("C 0.95", "M 0.92", "Y 0.93", "K 0.93")        # 防水測試的紙本：浸水前的讀值
WATERPROOF_AFTER = ("C 0.55", "M 0.55", "Y 0.60", "K 0.55")         # 浸水後的讀值


def page_waterproof(time: str = "1h", fade: float = 0.6, groups: int = 2, strips: int = 1,
                    pen: tuple[int, int, int] = PEN) -> Image.Image:
    """防水測試的紙本（使用者 2026-12-22）：橫放的白紙上一條一吋的噴嘴測試圖形（浸過水、顏色變淡），
    左下角手寫浸泡的時間，右邊上下各手寫一組 C／M／Y／K 讀值（上面是浸水前、下面是浸水後）。

    ``groups``＝手寫的讀值有幾組（1＝只有浸水後的讀值：還沒有收到過這種紙本）；``strips``＝噴印有幾條；
    ``fade``＝0 時噴印沒有變淡；``pen``＝筆的顏色（黑筆量不到手寫字排成幾行）。
    """
    img = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))
    for n in range(strips):
        draw_print_strip(img, 420, 700 + 330 * n, swath=200, solid_w=110, seed=n, fade=fade)
    draw = ImageDraw.Draw(img)
    for n, lines in enumerate((WATERPROOF_BEFORE, WATERPROOF_AFTER)[:groups] if groups > 1 else (WATERPROOF_AFTER,)):
        for row, text in enumerate(lines):
            draw.text((1900, (90, 1180)[n] + row * 84), text, font=_font(56), fill=pen)
    draw.text((60, 1540), time, font=_font(48), fill=pen)
    return img


def _fit_text(text: str, width: int, height: int, tone: int = 40) -> Image.Image:
    """把一行字剛好撐滿 ``width × height`` 的小圖（L 模式，白底）：字的大小才不會受字型影響。"""
    font = _font(max(12, int(height * 1.6)))
    probe = Image.new("L", (int(font.getlength(text)) + 40, int(height * 3) + 40), 255)
    ImageDraw.Draw(probe).text((20, 20), text, font=font, fill=tone)
    box = Image.eval(probe, lambda v: 255 - v).getbbox()
    return probe.crop(box).resize((width, height), Image.LANCZOS)


def draw_content_strip(page: Image.Image, x: int, y: int, swath: int = 100, angle: float = 0.0,
                       seed: int = 0, missing_start: int = 0, smear: bool = False,
                       label: str | None = None, grades: str | None = None,
                       pen: tuple[int, int, int] = (40, 60, 175)) -> dict[str, Any]:
    """在頁面上畫一條「圖文噴印」（Working Frequency 測試用的圖形）：

        大字 ABC → 兩行 ABC → 四行 ABC → QR code → 實心區塊 → 一維條碼（下方有數字）

    ``missing_start``：最左邊這麼多像素沒印出來（起噴不良）。
    ``smear``：條碼糊在一起（高頻時的樣子）——會出現一塊像實心區塊的墨跡。
    ``label``／``grades``：左邊手寫的頻率（3K…）與右邊手寫的等級（AAA A），顏色為 ``pen``。
    ``angle``：整條的傾斜角（度，正值＝右端較低），以實心區塊中心為軸。
    回傳整條與實心區塊的方框（轉正後的座標）。
    """
    rng = np.random.default_rng(seed + 500)
    margin, gap = 60, max(4, swath // 12)
    big_w, two_w, four_w = int(2.3 * swath), int(0.8 * swath), int(0.42 * swath)
    cells = 21                                                                    # QR code 的模組數
    module = swath // cells
    solid_w, code_w = int(0.75 * swath), int(3.4 * swath)
    width = big_w + two_w + four_w + cells * module + solid_w + code_w + 4 * gap + 3
    patch = Image.new("L", (width + 2 * margin, swath + 2 * margin), 255)
    draw = ImageDraw.Draw(patch)
    ox, oy = margin, margin
    cursor = ox
    patch.paste(_fit_text("ABC", big_w, swath), (cursor, oy))                     # 大字
    cursor += big_w + gap
    line = (swath - gap) // 2                                                     # 兩行
    for n in range(2):
        patch.paste(_fit_text("ABC", two_w, line), (cursor, oy + n * (line + gap)))
    cursor += two_w + gap
    line = (swath - 3 * 3) // 4                                                   # 四行小字
    for n in range(4):
        patch.paste(_fit_text("ABC", four_w, line), (cursor, oy + n * (line + 3)))
    cursor += four_w + gap
    grid = rng.random((cells, cells)) < 0.5                                       # QR code：三個定位圖形＋隨機模組
    for cy, cx in ((0, 0), (0, cells - 7), (cells - 7, 0)):
        grid[cy:cy + 7, cx:cx + 7] = True
        grid[cy + 1:cy + 6, cx + 1:cx + 6] = False
        grid[cy + 2:cy + 5, cx + 2:cx + 5] = True
    for r in range(cells):
        for c in range(cells):
            if grid[r, c]:
                draw.rectangle([cursor + c * module, oy + r * module,
                                cursor + (c + 1) * module - 1, oy + (r + 1) * module - 1], fill=40)
    cursor += cells * module + gap
    solid_x = cursor                                                              # 實心區塊
    draw.rectangle([solid_x, oy, solid_x + solid_w - 1, oy + swath - 1], fill=70)
    cursor += solid_w + 3
    code_x, bars_h = cursor, int(0.78 * swath)                                    # 一維條碼
    pos = code_x
    while pos < code_x + code_w - 4:
        bar = int(rng.integers(1, 4)) * 3
        draw.rectangle([pos, oy, min(code_x + code_w - 1, pos + bar - 1), oy + bars_h - 1], fill=40)
        pos += bar + int(rng.integers(1, 4)) * 3
    draw.rectangle([code_x + code_w - 3, oy, code_x + code_w - 1, oy + bars_h - 1], fill=40)
    digits = _fit_text("1234567890", int(0.42 * code_w), swath - bars_h - 5)
    patch.paste(digits, (code_x + int(0.45 * code_w), oy + bars_h + 4))
    if smear:                                                                     # 條碼前段糊成一片
        draw.rectangle([code_x + int(0.2 * code_w), oy + 2, code_x + int(0.2 * code_w) + int(0.6 * swath),
                        oy + bars_h - 1], fill=75)
    if missing_start:
        draw.rectangle([ox, oy, ox + missing_start - 1, oy + swath - 1], fill=255)

    pivot = (solid_x + solid_w / 2.0, oy + swath / 2.0)
    arr = np.asarray(patch)
    if abs(angle) > 1e-6:
        matrix = cv2.getRotationMatrix2D(pivot, -angle, 1.0)
        arr = cv2.warpAffine(arr, matrix, (patch.width, patch.height), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    px, py = x - margin, y - margin
    region = np.asarray(page.crop((px, py, px + patch.width, py + patch.height)).convert("RGB")).copy()
    region = np.minimum(region, arr[..., None])
    page.paste(Image.fromarray(region), (px, py))
    hand = ImageDraw.Draw(page)
    note = _font(int(0.5 * swath))
    if label:
        hand.text((x - int(note.getlength(label)) - int(0.45 * swath), y + int(0.3 * swath)), label, font=note, fill=pen)
    if grades:
        hand.text((x + width + int(0.8 * swath), y + int(0.2 * swath)), grades, font=note, fill=pen)
    sx = x + (solid_x - ox)
    return {
        "full": [x, y, x + width, y + swath],
        "solid": [sx, y, sx + solid_w, y + swath],
        "angle": angle,
        "missing": missing_start,
    }


CONTENT_ROWS = [  # (手寫頻率, 手寫等級, 圖形參數)
    ("3K", "AAA  A", {}),
    ("4K", "AAA  A", {"angle": -0.8}),                       # 進紙偏了：右端較高
    ("5K", "AAB  B", {}),
    ("6K", "AAB  B", {"missing_start": 70}),                 # 起噴不良：最左邊沒印出來
    ("7K", "AAB  C", {"smear": True}),                       # 條碼糊成一片
    ("8K", "AAB  C", {"pen": (30, 30, 35)}),                 # 黑筆手寫：不能靠顏色分辨
]


def page_content() -> tuple[Image.Image, list[dict[str, Any]]]:
    """工作頻率測試頁：白紙上一條一條的圖文噴印，左邊手寫頻率、右邊手寫等級，左上角手寫墨水與機型。
    回傳 (頁面, 各條的真實位置)。"""
    img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    pen, note = (40, 60, 175), _font(44)
    for n, text in enumerate(("Sigma plus", "8.47V 1.9us", "X1")):
        draw.text((90, 110 + n * 70), text, font=note, fill=pen)
    truth: list[dict[str, Any]] = []
    y = 420
    for n, (label, grades, options) in enumerate(CONTENT_ROWS):
        truth.append({**draw_content_strip(img, 330, y, seed=n, label=label, grades=grades, **options),
                      "label": label, "grades": grades})
        y += 150
    return img, truth


def draw_count_print(page: Image.Image, cx: int, cy: int, number: str, swath: int = 100, width: int | None = None,
                     angle: float = 0.0, flipped: bool = False, tone: int = 45, banded: bool = False,
                     slant: float = 0.0) -> dict[str, Any]:
    """在頁面上畫一個「計數噴印」（連續噴印的取樣圖形）：同一個 8 位數計數號碼重複 4 行，中心在 (cx, cy)。

    數字用套件內建的樣板畫（和實際噴印機的字型一樣，也不受這台電腦裝了什麼字型影響）。
    ``width``：圖形的寬度（預設 2.3 個噴印高度；紙張移動慢時圖形會被壓扁）。
    ``angle``：傾斜角（度，正值＝右端較低）；``flipped``：倒著印（紙張倒過來接）。
    ``banded``：噴嘴狀況不好——墨色偏淡、有橫向的缺線（擦拭之前的樣子）。
    ``slant``：紙斜著走——圖形變成平行四邊形，轉正之後字是斜的、4 行左右錯開（dx/dy，正值＝字的上端往右斜）。
    回傳真實的位置與內容。
    """
    from .counts import CELL_H, CELL_PITCH, CELL_W, GLYPH_WIDTH, LINES, digit_templates
    from .counts_large import _shear

    templates = digit_templates()
    width = int(width or round(2.3 * swath))
    gap = max(2, round(0.06 * swath))
    line_h = (swath - (LINES - 1) * gap) // LINES
    pitch = width / (len(number) - 1 + GLYPH_WIDTH)
    cell_w = max(2, int(round(pitch * CELL_W / CELL_PITCH)))
    margin = swath
    ink = np.zeros((swath + 2 * margin, width + 2 * margin), np.float32)        # 墨跡為正值
    for row in range(LINES):
        y = margin + row * (line_h + gap)
        for n, digit in enumerate(number):
            glyph = cv2.resize(templates[int(digit)], (cell_w, line_h), interpolation=cv2.INTER_AREA)
            centre = margin + (n + GLYPH_WIDTH / 2.0) * pitch
            x = int(round(centre - cell_w / 2.0))
            ink[y:y + line_h, x:x + cell_w] = np.maximum(ink[y:y + line_h, x:x + cell_w], glyph)
    ink = np.clip(ink / max(1.0, float(ink.max())), 0.0, 1.0)
    ink = np.clip((ink - 0.25) / 0.5, 0.0, 1.0)                                 # 樣板是平均出來的，邊緣偏軟：拉回清楚的筆畫
    if slant:
        ink = _shear(ink, -slant, interpolation=cv2.INTER_LINEAR)
    if banded:
        ink[margin + 3::7] = 0.0
        ink[margin + 4::7] *= 0.3
        tone = max(tone, 120)
    patch = 255.0 - ink * (255.0 - tone)
    pivot = (patch.shape[1] / 2.0, patch.shape[0] / 2.0)
    turn = -angle + (180.0 if flipped else 0.0)
    if abs(turn) > 1e-6:
        matrix = cv2.getRotationMatrix2D(pivot, turn, 1.0)
        patch = cv2.warpAffine(patch, matrix, (patch.shape[1], patch.shape[0]), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    patch = np.clip(patch, 0, 255).astype(np.uint8)
    px, py = int(round(cx - pivot[0])), int(round(cy - pivot[1]))
    x0, y0 = max(0, px), max(0, py)                                             # 超出紙張的部分不畫
    x1, y1 = min(page.width, px + patch.shape[1]), min(page.height, py + patch.shape[0])
    region = np.asarray(page.crop((x0, y0, x1, y1)).convert("RGB")).copy()
    region = np.minimum(region, patch[y0 - py:y1 - py, x0 - px:x1 - px, None])
    page.paste(Image.fromarray(region), (x0, y0))
    return {"number": number, "center": [cx, cy], "width": width, "height": swath, "angle": angle,
            "flipped": flipped, "banded": banded, "slant": slant}


COUNT_PRINTS = [  # (號碼, 中心 x, 中心 y, 參數)；紙張上半部是倒過來印的
    ("00000038", 520, 330, {"flipped": True}),
    ("00000041", 1050, 380, {"flipped": True, "angle": 3.0}),
    ("00000043", 1560, 330, {"flipped": True, "width": 120}),      # 紙張移動太慢：被壓扁
    ("00016596", 460, 1010, {"angle": -4.0}),
    ("00016609", 980, 1060, {}),                                   # 0、1、6、9 倒過來還是數字
    ("00027483", 1500, 1010, {"angle": 2.0, "width": 270}),
    ("00035205", 1960, 1090, {"banded": True}),                    # 噴嘴狀況不好：偏淡、有橫向缺線
    ("00035238", 620, 1380, {"angle": 1.0}),                       # 擦拭之後
]


def page_counts() -> tuple[Image.Image, list[dict[str, Any]]]:
    """連續噴印取樣紙：橫放的白紙，左上角手寫噴印條件，計數噴印散落各處（有正有倒、有歪有扁），
    另外有疊在一起的、擠成黑塊的、超出紙張的，以及旁邊手寫的「擦拭」。回傳 (頁面, 各個完整圖形的真實位置)。"""
    img = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))                    # 橫放
    draw = ImageDraw.Draw(img)
    pen, note = (40, 60, 175), _font(40)
    for n, text in enumerate(("Sigma plus", "10.0.84.0.15.4", "35C 50% 1S3P", "U2 S")):
        draw.text((70, 520 + n * 62), text, font=note, fill=pen)
    truth = [draw_count_print(img, cx, cy, number, **options) for number, cx, cy, options in COUNT_PRINTS]
    draw_count_print(img, 1250, 1400, "00035244")                               # 兩個疊在一起
    draw_count_print(img, 1330, 1440, "00035250")
    draw.rectangle([1700, 1330, 1722, 1430], fill=(40, 40, 45))                 # 擠成一條黑塊
    draw_count_print(img, PAGE_H - 40, 1380, "00035256")                        # 超出紙張右緣
    draw.text((330, 1230), "擦拭", font=_font(52), fill=pen)                     # 手寫標註
    return img, truth


def draw_large_count(page: Image.Image, cx: int, cy: int, number: str, swath: int = 200, width: int | None = None,
                     angle: float = 0.0, flipped: bool = False, mirror: bool = False, slant: float = 0.0,
                     tone: int = 60, part: float = 1.0) -> dict[str, Any]:
    """在頁面上畫一個大字的「計數噴印」（一吋墨匣的連續噴印）：單行的 8 位數號碼，一個字就是整個噴印高度。

    數字用套件內建的大字樣板畫。``width``：圖形的寬度（預設 5.3 個噴印高度）；``angle``：傾斜角（度）；
    ``slant``：斜體字的斜率（紙斜著走）；``flipped``、``mirror``：紙上的樣子——轉 180°、上下鏡像
    （兩個都是＝左右鏡像；第一個案例上半張是上下鏡像、下半張是左右鏡像）。
    ``part``：只印出噴印高度的這個比例（翻正後的下緣那一段；墨水用完），沒印出來的地方留著幾條細橫紋。
    回傳真實的位置與內容。
    """
    from .counts_large import large_templates

    templates = large_templates()
    width = int(width or round(5.3 * swath))
    # 字寬照實際的紙本：一般的字佔 0.8 格；1 比較窄（旗子在左、直豎在右），佔的格子也比較窄，右邊的空隙比左邊大
    slots = [0.8 if digit == "1" else 1.0 for digit in number]
    pitch = width / float(sum(slots))
    margin = swath
    ink = np.zeros((swath + 2 * margin, width + 2 * margin), np.float32)        # 墨跡為正值
    start = float(margin)
    for digit, slot in zip(number, slots):
        glyph_w = max(4, int(round(pitch * (0.46 if digit == "1" else 0.8))))
        glyph = cv2.resize(templates[int(digit)], (glyph_w, swath), interpolation=cv2.INTER_CUBIC)
        x = int(round(start + 0.1 * pitch))
        ink[margin:margin + swath, x:x + glyph_w] = np.maximum(ink[margin:margin + swath, x:x + glyph_w], glyph)
        start += slot * pitch
    ink = np.clip(ink / max(1.0, float(ink.max())), 0.0, 1.0)
    ink = np.clip((ink - 0.35) / 0.3, 0.0, 1.0)                                 # 樣板是平均出來的，邊緣偏軟：拉回清楚的筆畫
    if part < 1.0:
        blank = margin + int(round((1.0 - part) * swath))                       # 這一列以上沒有印出來
        stripes = ink[margin:blank].copy()
        ink[margin:blank] = 0.0
        for row in range(blank - 6, max(margin, blank - int(0.3 * swath)), -9):  # 快沒墨時殘留的細橫紋
            ink[row:row + 2] = stripes[row - margin:row - margin + 2]
    if slant:
        matrix = np.float32([[1.0, -slant, slant * ink.shape[0] / 2.0], [0.0, 1.0, 0.0]])
        ink = cv2.warpAffine(ink, matrix, (ink.shape[1], ink.shape[0]), flags=cv2.INTER_LINEAR)
    patch = 255.0 - ink * (255.0 - tone)
    if mirror:
        patch = patch[::-1]
    if flipped:
        patch = patch[::-1, ::-1]
    patch = np.ascontiguousarray(patch)
    pivot = (patch.shape[1] / 2.0, patch.shape[0] / 2.0)
    if abs(angle) > 1e-6:
        matrix = cv2.getRotationMatrix2D(pivot, -angle, 1.0)
        patch = cv2.warpAffine(patch, matrix, (patch.shape[1], patch.shape[0]), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    patch = np.clip(patch, 0, 255).astype(np.uint8)
    px, py = int(round(cx - pivot[0])), int(round(cy - pivot[1]))
    x0, y0 = max(0, px), max(0, py)                                             # 超出紙張的部分不畫
    x1, y1 = min(page.width, px + patch.shape[1]), min(page.height, py + patch.shape[0])
    region = np.asarray(page.crop((x0, y0, x1, y1)).convert("RGB")).copy()
    region = np.minimum(region, patch[y0 - py:y1 - py, x0 - px:x1 - px, None])
    page.paste(Image.fromarray(region), (x0, y0))
    return {"number": number, "center": [cx, cy], "width": width, "height": swath, "angle": angle,
            "flipped": flipped, "mirror": mirror, "part": part}


LARGE_PRINTS = [  # (號碼, 中心 x, 中心 y, 參數)；紙上的字是鏡像的：上半張上下鏡像、下半張左右鏡像
    ("00006143", 760, 300, {"mirror": True}),
    ("00006142", 980, 560, {"mirror": True, "angle": -1.5, "width": 900}),      # 紙走得快：比較窄
    ("00006452", 900, 1060, {"flipped": True, "mirror": True, "slant": 0.12}),  # 紙斜著走：斜體
    ("00006453", 1150, 1320, {"flipped": True, "mirror": True, "angle": 1.0, "width": 1240}),
]


def page_counts_large(last: bool = False) -> tuple[Image.Image, list[dict[str, Any]]]:
    """大字的連續噴印取樣紙（一吋墨匣）：橫放的白紙，上半張、下半張各接兩個大字的計數噴印（都是鏡像的），
    另有超出紙張的。``last=True``：墨水用完的最後一張——藍筆的表頭，下半張兩個只印出一小截的圖形，
    旁邊手寫「沒墨」。回傳 (頁面, 各個圖形的真實位置)。"""
    img = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))                    # 橫放
    draw = ImageDraw.Draw(img)
    pen = (40, 60, 175)
    if last:
        for n, text in enumerate(("MFG 20250306", "DP-3K-2  IUT308ANSV2", "35C / 50%  U2S", "129.66 - 86.65 = 43.01g")):
            draw.text((500, 180 + n * 80), text, font=_font(52), fill=pen)
        truth = [draw_large_count(img, 1150, 1050, "00006018", flipped=True, mirror=True, part=0.34),
                 draw_large_count(img, 1000, 1310, "00006019", flipped=True, mirror=True, part=0.34, angle=-0.5)]
        draw.text((1900, 1250), "沒墨", font=_font(56), fill=pen)
        return img, truth
    truth = [draw_large_count(img, cx, cy, number, **options) for number, cx, cy, options in LARGE_PRINTS]
    draw_large_count(img, PAGE_H - 200, 300, "00006053", mirror=True)           # 超出紙張右緣（第 6 個字被切掉）
    return img, truth


def draw_wipe_print(page: Image.Image, x: int, y: int, swath: int = 100, flipped: bool = False, smear: float = 0.0,
                    angle: float = 0.0, seed: int = 0, label: str | None = None,
                    pen: tuple[int, int, int] = (40, 60, 175)) -> dict[str, Any]:
    """在頁面上畫一個「擦拭圖形」（乾燥時間測試用的圖形）：

        QR code → 實心區塊 → 一維條碼（下方有數字）；沒有 ABC

    ``flipped``：倒著印（整個圖形轉 180°，QR code 在右邊）。
    ``smear``：被抹開的灰影從條碼的末端往外拖多長（以圖形高度為單位）；條碼本身也會糊掉一些。
    ``label``：旁邊手寫的標記（B、3s、10s…；正的寫在右邊，倒的寫在左邊），顏色為 ``pen``。
    ``angle``：整個圖形的傾斜角（度）。墨跡是「乘」上去的，所以有底色的紙（牛皮紙）也畫得出來。
    回傳圖形本體的方框（不含灰影；轉正前的座標）、方向與灰影的長度。
    """
    rng = np.random.default_rng(seed + 900)
    cells = 21
    qr_w, gap, solid_w, code_w = int(0.76 * swath), max(2, swath // 30), int(0.8 * swath), int(2.72 * swath)
    width = qr_w + gap + solid_w + 3 + code_w
    tail = int(round(smear * swath))
    margin = 40 + tail
    patch = Image.new("L", (width + 2 * margin, swath + 2 * margin), 255)
    draw = ImageDraw.Draw(patch)
    ox, oy = margin, margin
    grid = rng.random((cells, cells)) < 0.5                                       # QR code：三個定位圖形＋隨機模組
    for cy, cx in ((0, 0), (0, cells - 7), (cells - 7, 0)):
        grid[cy:cy + 7, cx:cx + 7] = True
        grid[cy + 1:cy + 6, cx + 1:cx + 6] = False
        grid[cy + 2:cy + 5, cx + 2:cx + 5] = True
    for r in range(cells):
        for c in range(cells):
            if grid[r, c]:
                draw.rectangle([ox + round(c * qr_w / cells), oy + round(r * swath / cells),
                                ox + round((c + 1) * qr_w / cells) - 1, oy + round((r + 1) * swath / cells) - 1], fill=40)
    solid_x = ox + qr_w + gap                                                     # 實心區塊
    draw.rectangle([solid_x, oy, solid_x + solid_w - 1, oy + swath - 1], fill=45)
    code_x, bars_h = solid_x + solid_w + 3, int(0.78 * swath)                     # 一維條碼
    pos = code_x
    while pos < code_x + code_w - 4:
        bar = int(rng.integers(1, 4)) * 3
        draw.rectangle([pos, oy, min(code_x + code_w - 1, pos + bar - 1), oy + bars_h - 1], fill=40)
        pos += bar + int(rng.integers(1, 4)) * 3
    draw.rectangle([code_x + code_w - 3, oy, code_x + code_w - 1, oy + bars_h - 1], fill=40)
    digits = _fit_text("1234567890", int(0.42 * code_w), swath - bars_h - 5)
    patch.paste(digits, (code_x + int(0.45 * code_w), oy + bars_h + 4))
    arr = np.asarray(patch).astype(np.float32)
    if tail:                                                                      # 被抹開：條碼糊掉，末端拖出一片灰影
        streaks = rng.uniform(0.55, 1.0, (bars_h, 1)).astype(np.float32)
        streaks = cv2.blur(streaks, (1, 5))
        bars = arr[oy:oy + bars_h, code_x:code_x + code_w]
        arr[oy:oy + bars_h, code_x:code_x + code_w] = np.minimum(bars, 255 - 95 * streaks)
        fade = np.linspace(1.0, 0.25, tail, dtype=np.float32)[None, :]
        end = code_x + code_w
        arr[oy:oy + bars_h, end:end + tail] = 255 - 110 * streaks * fade
    if flipped:
        arr = arr[::-1, ::-1]
    pivot = (patch.width / 2.0, patch.height / 2.0)
    if abs(angle) > 1e-6:
        matrix = cv2.getRotationMatrix2D(pivot, -angle, 1.0)
        arr = cv2.warpAffine(arr, matrix, (patch.width, patch.height), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    px, py = x - margin, y - margin
    region = np.asarray(page.crop((px, py, px + patch.width, py + patch.height)).convert("RGB")).astype(np.float32)
    region = region * (np.clip(arr, 0, 255) / 255.0)[..., None]
    page.paste(Image.fromarray(region.round().astype(np.uint8)), (px, py))
    if label:
        hand = ImageDraw.Draw(page)
        note = _font(int(0.5 * swath))
        at = x - tail - int(note.getlength(label)) - int(0.9 * swath) if flipped else x + width + tail + int(0.9 * swath)
        hand.text((at, y + int(0.25 * swath)), label, font=note, fill=pen)
    return {
        "body": [x, y, x + width, y + swath],
        # 灰影從條碼的末端往外：正的在右邊，倒著印的在左邊
        "full": [x - tail, y, x + width, y + swath] if flipped else [x, y, x + width + tail, y + swath],
        "center": (x + width / 2.0, y + swath / 2.0),
        "flipped": flipped, "smear": smear, "angle": angle, "label": label,
    }


WIPE_ROWS = {  # (手寫的標記, 圖形參數)
    # 白紙（銅板紙）：墨水還沒乾的被抹開；有的倒著印（紙倒過來再印）
    "white": [("3s", {"flipped": True, "smear": 0.7}),
              ("3s", {"flipped": True, "smear": 0.4}),
              ("5s", {"flipped": True, "smear": 0.25}),
              ("10s", {"angle": 1.0}),
              ("B", {})],
    # 有底色的紙（牛皮紙）：都沒有抹開
    "kraft": [("B", {}), ("3s", {"angle": -0.8}), ("3s", {}), ("3s", {})],
}


def page_wipes(paper: str = "white") -> tuple[Image.Image, list[dict[str, Any]]]:
    """乾燥時間測試頁：一小張紙上幾個擦拭圖形，旁邊手寫 B（Baseline）或秒數，上面手寫墨水、卡匣與機型。

    ``paper``：``white``（白紙，銅板紙）或 ``kraft``（有底色的紙，牛皮紙——放在白色的掃描背景上）。
    回傳 (頁面, 各個圖形的真實位置)。
    """
    img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
    kraft = paper == "kraft"
    if kraft:                                                    # 牛皮紙：帶黃褐色、有紋路
        rng = np.random.default_rng(77)
        sheet = np.empty((1250, 1350, 3), np.float32)
        sheet[:] = (203, 170, 122)
        sheet += cv2.GaussianBlur(rng.normal(0, 9, sheet.shape[:2]).astype(np.float32), (0, 0), 2.0)[..., None]
        img.paste(Image.fromarray(sheet.clip(0, 255).astype(np.uint8)), (60, 70))
    pen = (45, 45, 55) if kraft else (40, 60, 175)
    draw = ImageDraw.Draw(img)
    draw.text((300, 150), "DP-3K-2   IUT308ANSV2   X1", font=_font(44), fill=pen)
    truth: list[dict[str, Any]] = []
    y = 330
    for n, (label, options) in enumerate(WIPE_ROWS[paper]):
        x = 430 if options.get("flipped") else 170 + 40 * (n % 3)
        truth.append(draw_wipe_print(img, x, y, seed=n, label=label, pen=pen, **options))
        y += 215
    return img, truth


def scanify(img: Image.Image, angle: float = 1.2, seed: int = 0, border: bool = True,
            jpeg_quality: int = 72) -> Image.Image:
    """模擬掃描：泛黃紙色、照明不均、模糊、雜訊、歪斜、掃描黑邊與 JPEG 壓縮。"""
    rng = np.random.default_rng(seed)
    arr = np.asarray(img.convert("RGB")).astype(np.float32)
    paper = np.array([248, 245, 236], np.float32)
    arr = arr * (paper / 255.0)[None, None, :]
    h, w = arr.shape[:2]
    falloff = 1.0 - 0.07 * np.linspace(0, 1, w, dtype=np.float32)[None, :, None] ** 2
    arr *= falloff
    arr = cv2.GaussianBlur(arr, (0, 0), 0.7)
    arr += rng.normal(0, 3.0, arr.shape).astype(np.float32)
    arr = arr.clip(0, 255).astype(np.uint8)

    if abs(angle) > 1e-6:
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        fill = (60, 58, 55) if border else (248, 245, 236)
        arr = cv2.warpAffine(arr, matrix, (w, h), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=fill)
    if border:
        arr[:14] = (40, 40, 40)
        arr[:, -10:] = (55, 55, 55)
    buffer = io.BytesIO()
    Image.fromarray(arr).save(buffer, "JPEG", quality=jpeg_quality)
    buffer.seek(0)
    return Image.open(buffer).convert("RGB")


def write_samples(outdir: str | Path, scanned: bool = True) -> dict[str, Any]:
    """寫出範例掃描檔：``scan_sample.pdf``（兩頁）、``scan_form.jpg``（單頁影像）、
    ``scan_strips.png``（噴印測試表單）、``scan_content.png``（工作頻率測試頁）、
    ``scan_counts.png``（連續噴印取樣紙）、``scan_counts_large.png``／``scan_counts_large_last.png``
    （大字的連續噴印取樣紙、墨水用完的最後一張）、``scan_wipes_white.png``／``scan_wipes_kraft.png``
    （乾燥時間的擦拭圖形：白紙、牛皮紙）與 ``form_<項目>.png``（ANSER 的測試表單、補充噴印、空白頁）。"""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    report, truth_report = page_report()
    form, truth_form = page_form()
    strips, truth_strips = page_strips()
    content, truth_content = page_content()
    counts, truth_counts = page_counts()
    large, truth_large = page_counts_large()
    large_last, truth_large_last = page_counts_large(last=True)
    wipes = {paper: page_wipes(paper) for paper in WIPE_ROWS}
    if scanned:
        report_scan = scanify(report, angle=1.3, seed=1)
        form_scan = scanify(form, angle=-0.9, seed=2)
        strips_scan = scanify(strips, angle=0.0, seed=3, border=False, jpeg_quality=90)
        content_scan = scanify(content, angle=0.0, seed=4, border=False, jpeg_quality=90)
        counts_scan = scanify(counts, angle=0.0, seed=5, border=False, jpeg_quality=90)
    else:
        report_scan, form_scan, strips_scan, content_scan, counts_scan = report, form, strips, content, counts
    strips_path = out / "scan_strips.png"
    strips_scan.save(strips_path, dpi=(200, 200))
    content_path = out / "scan_content.png"
    content_scan.save(content_path, dpi=(200, 200))
    counts_path = out / "scan_counts.png"
    counts_scan.save(counts_path, dpi=(200, 200))
    large_path, large_last_path = out / "scan_counts_large.png", out / "scan_counts_large_last.png"
    for n, (sheet, path) in enumerate(((large, large_path), (large_last, large_last_path))):
        (scanify(sheet, angle=0.0, seed=6 + n, border=False, jpeg_quality=90) if scanned else sheet
         ).save(path, dpi=(200, 200))
    wipe_paths = {paper: out / f"scan_wipes_{paper}.png" for paper in wipes}       # 乾燥時間的擦拭圖形
    for n, (paper, (sheet, _)) in enumerate(wipes.items()):
        (scanify(sheet, angle=0.0, seed=20 + n, border=False, jpeg_quality=90) if scanned else sheet
         ).save(wipe_paths[paper], dpi=(200, 200))
    forms: dict[str, Path] = {}                       # ANSER 的測試表單、補充噴印與空白頁（判定測試項目用）
    sheets = {kind: page_test_form(kind) for kind in ("od", "decap", "shelf_life", "substrate")}
    sheets["extra"] = page_extra()
    sheets["blank"] = Image.new("RGB", (PAGE_H, PAGE_W), (255, 255, 255))
    for n, (kind, sheet) in enumerate(sheets.items()):
        forms[kind] = out / f"form_{kind}.png"
        (scanify(sheet, angle=0.0, seed=10 + n, border=False, jpeg_quality=90) if scanned else sheet
         ).save(forms[kind], dpi=(200, 200))
    pdf_path = out / "scan_sample.pdf"
    report_scan.save(pdf_path, "PDF", resolution=200.0, save_all=True, append_images=[form_scan])
    jpg_path = out / "scan_form.jpg"
    form_scan.save(jpg_path, "JPEG", quality=85, dpi=(200, 200))
    clean_report = out / "clean_report.png"
    clean_form = out / "clean_form.png"
    report.save(clean_report)
    form.save(clean_form)
    return {
        "pdf": pdf_path,
        "jpg": jpg_path,
        "strips": strips_path,
        "content": content_path,
        "counts": counts_path,
        "counts_large": large_path,
        "counts_large_last": large_last_path,
        "wipes": wipe_paths["white"],
        "wipes_kraft": wipe_paths["kraft"],
        "forms": forms,
        "clean_report": clean_report,
        "clean_form": clean_form,
        "truth": {"report": truth_report, "form": truth_form, "strips": truth_strips, "content": truth_content,
                  "counts": truth_counts, "counts_large": truth_large, "counts_large_last": truth_large_last,
                  "wipes": wipes["white"][1], "wipes_kraft": wipes["kraft"][1]},
    }


def make_template(path: str | Path, with_samples: bool = True) -> Path:
    """產生一份測試用母片：16:9、中文版面配置名稱、母片上有色帶與標誌文字，
    並可附兩張範例頁（含 ``{{標記}}``、具名圖片、文字方塊與表格），用來測試各種套版方式。"""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu, Pt

    prs = Presentation()
    old_w = int(prs.slide_width)
    new_w = 12192000                      # 16:9
    factor = new_w / old_w
    prs.slide_width = Emu(new_w)
    for master in prs.slide_masters:
        holders = [master, *master.slide_layouts]
        for holder in holders:
            for shape in holder.shapes:
                xfrm = shape._element.xpath("./p:spPr/a:xfrm")
                if xfrm:
                    shape.left = Emu(int(shape.left * factor))
                    shape.width = Emu(int(shape.width * factor))

    # python-pptx 不能直接在母片上新增圖形：先畫在暫用的投影片上，再把 XML 搬到母片
    master = prs.slide_masters[0]
    scratch = prs.slides.add_slide(prs.slide_layouts[6])
    band = scratch.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(0), Emu(0), Emu(new_w), Emu(190000))
    band.name = "頂部色帶"
    band.fill.solid()
    band.fill.fore_color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    band.line.fill.background()
    logo = scratch.shapes.add_textbox(Emu(new_w - 2300000), Emu(6400000), Emu(2100000), Emu(320000))
    logo.name = "公司標誌"
    logo.text_frame.text = "ANSER"
    run = logo.text_frame.paragraphs[0].runs[0]
    run.font.size, run.font.bold = Pt(16), True
    run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    for shape in (band, logo):
        element = shape._element
        element.getparent().remove(element)
        master.shapes._spTree.insert_element_before(element, "p:extLst")
    scratch_id = prs.slides._sldIdLst[-1]
    prs.part.drop_rel(scratch_id.rId)
    prs.slides._sldIdLst.remove(scratch_id)

    names = {0: "封面", 1: "標題及內容", 3: "兩欄內容", 5: "只有標題", 6: "空白", 8: "圖片與說明"}
    for index, name in names.items():
        prs.slide_layouts[index].name = name

    if with_samples:
        cover = prs.slides.add_slide(prs.slide_layouts[0])
        cover.shapes.title.text = "{{報告標題}}"
        cover.placeholders[1].text = "{{日期}}　{{單位}}"

        page = prs.slides.add_slide(prs.slide_layouts[5])
        page.shapes.title.text = "{{標題}}"
        photo = make_photo(640, 420, seed=3)
        buffer = io.BytesIO()
        photo.save(buffer, "PNG")
        buffer.seek(0)
        picture = page.shapes.add_picture(buffer, Emu(600000), Emu(1500000), Emu(5200000), Emu(3600000))
        picture.name = "現場照片"
        note = page.shapes.add_textbox(Emu(6100000), Emu(1500000), Emu(5400000), Emu(1200000))
        note.name = "說明文字"
        note.text_frame.word_wrap = True
        note.text_frame.text = "{{說明}}"
        note.text_frame.paragraphs[0].runs[0].font.size = Pt(18)
        frame = page.shapes.add_table(3, 3, Emu(6100000), Emu(2900000), Emu(5400000), Emu(1200000))
        frame.name = "檢查表"
        for c, header in enumerate(["項目", "結果", "備註"]):
            frame.table.cell(0, c).text = header
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))
    return path
