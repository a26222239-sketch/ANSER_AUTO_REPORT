"""判定每一頁掃描是哪一種測試項目（判定制度）。

做法分兩步：

1. **量特徵**（:func:`page_features`）——這一頁是印好的表單還是空白紙（表格線）、印著哪些字（標題、欄位名稱、
   ANSER 商標：用內建的印刷字樣板比對）、有哪種噴印圖形各幾條（噴嘴測試圖形／圖文噴印／計數噴印，沿用
   :mod:`anser_report.strips` 的偵測）、手寫字寫在哪裡（藍筆、紅筆）、直式或橫式。
2. **對照條件表**（:data:`TESTS`）——每種測試項目列出好幾個條件：**必要條件**都成立的項目才是候選；
   候選裡「符合的條件比重」最高的就是判定結果。分數不夠高、或和第二名太接近時標「?」：
   **寧可標「?」，不可判錯**。

工具量不到的內容（手寫的機型、溫度、Ink name 欄寫了什麼…）列在每個項目的「目視確認」：判定只是輔助，
每一頁都要由人（Claude）看過、確認後寫進 ``readings.yaml`` 的 ``pages``，才會拿去做報告。

印刷字樣板（``data/form_words.png`` 與 ``form_words.json``）取自第一個案例的表單（300 dpi；只留黑色的印刷字，
藍筆手寫與表格線都去掉）。收到新的表單時用 :func:`learn_word` 把它的標題與欄位名稱加進去，再在 :data:`TESTS`
加一個項目。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Sequence

import cv2
import numpy as np

from .imgio import read_image, to_rgb, write_png
from .strips import _runs, colored_mask, ink_mask

VERSION = 6                 # 特徵或條件表改了就加 1：job.json 裡舊的判定會重算（2＝分出大字的計數噴印；3＝乾燥時間的擦拭圖形；4＝一吋的表單；5＝防水測試的紙本；6＝只有水性的類型認防水測試）
WORK_DPI = 100.0            # 量表格線、比對印刷字時用的解析度
WORD_FOUND = 0.75           # 樣板相似度高於這個值：這個字印在這一頁上（實測：有印 0.74–0.99，沒印 ≤ 0.61）
WORD_ZONE = (0.16, 0.12)    # 印刷字在表單上的位置是固定的：只在預期位置附近找（頁寬、頁高的比例）
WORD_SCALES = (1.0, 0.96, 1.04)
RULE_H = 0.45               # 橫線：連續墨跡超過頁寬的這個比例
RULE_V = 0.30               # 直線：連續墨跡超過頁高的這個比例
FORM_H, FORM_V = 6, 2       # 橫線、直線至少這麼多條：整頁是印好的表格
ROWS_STRIP = (9, 16)        # 一列一條噴印的表單（Resolution 8 列、Decap Time 9 列）量到的橫線數：12–13
ROWS_INCH_OD = (6, 10)      # 一吋的 Resolution 表單（1st、Recovery 兩大列）量到的橫線數：8
ROWS_INCH_DECAP = (7, 12)   # 一吋的 Decap Time 表單（一張 5 列）量到的橫線數：8–9
ROWS_MANY = 18              # 一列一種材質的表單（Substrate 20 列）量到的橫線數：24
CELL_ONE, CELL_MANY = 0.08, 0.13   # Ink name 欄的手寫字同時佔到欄位上緣與下緣的比例：低於前者＝一行，高於後者＝好幾行
SPREAD_ONE, SPREAD_MANY = 0.25, 0.40   # Ink name 欄各個詞的中心上下差多少（欄位高度的比例）：一行 ≤ 0.16、好幾行 ≥ 0.49
#                                    （實測：Decap 0–5.5%，Shelf life 16.7–31%）
NOTE_INK = 45               # 噴印旁邊的帶色墨跡超過這麼多像素（300 dpi）：旁邊有手寫字
BLANK_INK = 0.2             # ‰：黑墨低於這個比例＝幾乎沒有內容
HEADER_INK = 1.5            # ‰：帶色手寫字超過這個比例：多半是表頭（和 counts.HEADER_INK 相同）
MARK_INK = 0.15             # ‰：超過這個比例：頁面上有手寫的字
# 防水測試的紙本（使用者 2026-12-22）：空白紙上一條噴嘴測試圖形，兩側各手寫一組 C／M／Y／K 讀值（各 4 行）。
# 浸過水的圖形顏色很淡，噴印條的偵測（strips）多半找不到它——所以另外量「實心區塊（淡的也算）」與「手寫字排成幾行」。
HAND_JOIN = 60              # 像素（300 dpi）：同一行的手寫字橫向相隔在這以內連成一行
HAND_LINE_W = 0.35          # 吋：一行讀值至少這麼寬（角落寫的「1h」「24h」比這短，不算）
HAND_LINE_H = (0.08, 0.6)   # 吋：一行手寫字的高度
HAND_LINE_GAP = 0.45        # 吋：上下兩行相隔在這以內、左右重疊一半以上＝同一個區塊
READING_LINES = 4           # 一組讀值是 4 行（C／M／Y／K）
SOLID_TONE = 0.90           # 比紙暗、不帶色的像素（亮度低於紙的這個比例）＝印出來的墨——浸過水、顏色很淡的也算
SOLID_FILL = 0.90           # 實心區塊：局部的墨跡密度至少這麼高
FADED = 0.5                 # 實心區塊的亮度是紙的這個比例以上＝顏色變淡（第一個案例 0.63–0.81；沒有浸過水的 0.20–0.40）
SURE_SCORE = 0.75           # 符合的條件比重至少這麼高才算判定
SURE_MARGIN = 0.15          # 而且要比第二名高這麼多
_DATA = Path(__file__).parent / "data"
_PAD = 4


# ---------------------------------------------------------------- 印刷字樣板
@lru_cache(maxsize=1)
def form_words() -> dict[str, dict[str, Any]]:
    """內建的印刷字樣板：``{名稱: {"text", "form", "at", "image"（墨跡為 255）, "dpi"}}``。"""
    index = json.loads((_DATA / "form_words.json").read_text(encoding="utf-8"))
    atlas = read_image(_DATA / "form_words.png")
    if atlas.ndim == 3:
        atlas = atlas[..., 0]
    atlas = 255 - atlas
    words: dict[str, dict[str, Any]] = {}
    for name, meta in index["words"].items():
        y0, y1 = meta["row"]
        words[name] = {**meta, "dpi": float(index.get("dpi", 300)),
                       "image": np.ascontiguousarray(atlas[y0:y1, _PAD:_PAD + int(meta["width"])])}
    return words


def learn_word(img: np.ndarray, box: Sequence[int], name: str, text: str, form: str, dpi: float = 300.0) -> None:
    """把頁面上的一個印刷字加進內建樣板（收到新的表單時用）。``box`` 是粗略的像素方框，會自動貼齊黑墨。

    只留黑色的印刷字：帶色的手寫字、碰到方框邊緣的表格線都去掉。樣板一律存成 300 dpi。
    """
    x0, y0, x1, y1 = (int(v) for v in box)
    black = black_mask(img)[y0:y1, x0:x1]
    count, labels, stats, _ = cv2.connectedComponentsWithStats(black, connectivity=8)
    keep = np.zeros_like(black)
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        if x > 0 and y > 0 and x + w < black.shape[1] and y + h < black.shape[0] and area >= 6:
            keep[labels == i] = 1
    ys, xs = np.nonzero(keep)
    if not len(xs):
        raise ValueError("方框裡沒有找到印刷字")
    tile = keep[ys.min():ys.max() + 1, xs.min():xs.max() + 1] * 255
    at = [round((x0 + (xs.min() + xs.max() + 1) / 2) / img.shape[1], 4),
          round((y0 + (ys.min() + ys.max() + 1) / 2) / img.shape[0], 4)]
    if abs(dpi - 300.0) > 1:
        tile = cv2.resize(tile, None, fx=300.0 / dpi, fy=300.0 / dpi, interpolation=cv2.INTER_AREA)
    index = json.loads((_DATA / "form_words.json").read_text(encoding="utf-8"))
    tiles = {key: word["image"] for key, word in form_words().items() if key != name}
    metas = {key: meta for key, meta in index["words"].items() if key != name}
    tiles[name] = tile
    metas[name] = {"text": text, "form": form, "at": at}
    width = max(t.shape[1] for t in tiles.values()) + 2 * _PAD
    atlas = np.zeros((sum(t.shape[0] + 2 * _PAD for t in tiles.values()), width), np.uint8)
    y = 0
    for key, t in tiles.items():
        atlas[y + _PAD:y + _PAD + t.shape[0], _PAD:_PAD + t.shape[1]] = t
        metas[key] = {"text": metas[key]["text"], "form": metas[key]["form"], "row": [y + _PAD, y + _PAD + t.shape[0]],
                      "width": int(t.shape[1]), "at": metas[key]["at"]}
        y += t.shape[0] + 2 * _PAD
    write_png(_DATA / "form_words.png", 255 - atlas)
    index["words"] = metas
    (_DATA / "form_words.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    form_words.cache_clear()


# ---------------------------------------------------------------- 量特徵
def black_mask(img: np.ndarray, ink: np.ndarray | None = None, colored: np.ndarray | None = None) -> np.ndarray:
    """印出來的黑墨（0/1）：墨跡扣掉帶色的手寫字。灰階掃描分不出筆色，手寫字也算在裡面。"""
    ink = ink_mask(img) if ink is None else ink
    if colored is None:
        colored = colored_mask(img, ink)
    return ink if colored is None else (ink & (1 - colored)).astype(np.uint8)


def _shrink(black: np.ndarray, dpi: float) -> np.ndarray:
    factor = WORK_DPI / float(dpi or 300.0)
    size = (max(8, int(round(black.shape[1] * factor))), max(8, int(round(black.shape[0] * factor))))
    return cv2.resize(black * 255, size, interpolation=cv2.INTER_AREA)


def find_rules(small: np.ndarray) -> tuple[list[int], list[int]]:
    """長的橫線與直線（表格線）的位置，單位是縮小後的像素。貼著紙邊的不算（掃描的黑邊）。"""
    height, width = small.shape
    mask = (small > 60).astype(np.uint8)

    def lines(axis: int) -> list[int]:
        if axis == 1:           # 橫線：先上下加粗（頁面略歪時同一條線會跨兩三列），再要求橫向連續
            thick = cv2.dilate(mask, np.ones((5, 1), np.uint8))
            run = cv2.erode(thick, np.ones((1, max(3, int(RULE_H * width))), np.uint8))
            limit, margin = height, max(2, int(0.012 * height))
        else:
            thick = cv2.dilate(mask, np.ones((1, 5), np.uint8))
            run = cv2.erode(thick, np.ones((max(3, int(RULE_V * height)), 1), np.uint8))
            limit, margin = width, max(2, int(0.012 * width))
        centres = [(a + b) // 2 for a, b in _runs(run.any(axis=axis))]
        return [c for c in centres if margin <= c < limit - margin]

    return lines(1), lines(0)


def match_words(small: np.ndarray, names: Sequence[str] | None = None, everywhere: bool = False
                ) -> dict[str, dict[str, Any]]:
    """在縮小後的黑墨圖上比對印刷字樣板。回傳 ``{名稱: {"score", "box"（縮小後的像素方框）}}``。

    預設只在這個字預期出現的位置附近找（表單的版面是固定的）；``everywhere`` 時整頁找。
    """
    height, width = small.shape
    out: dict[str, dict[str, Any]] = {}
    for name, word in form_words().items():
        if names is not None and name not in names:
            continue
        best: tuple[float, list[int]] = (0.0, [0, 0, 0, 0])
        for scale in WORD_SCALES:
            factor = WORK_DPI / word["dpi"] * scale
            tile = cv2.resize(word["image"], None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
            tile = cv2.copyMakeBorder(tile, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
            th, tw = tile.shape
            if everywhere:
                x0, y0, x1, y1 = 0, 0, width, height
            else:
                cx, cy = word["at"][0] * width, word["at"][1] * height
                x0 = max(0, int(cx - WORD_ZONE[0] * width - tw / 2))
                x1 = min(width, int(cx + WORD_ZONE[0] * width + tw / 2))
                y0 = max(0, int(cy - WORD_ZONE[1] * height - th / 2))
                y1 = min(height, int(cy + WORD_ZONE[1] * height + th / 2))
            if x1 - x0 < tw or y1 - y0 < th:
                continue
            result = cv2.matchTemplate(small[y0:y1, x0:x1], tile, cv2.TM_CCOEFF_NORMED)
            _, score, _, (bx, by) = cv2.minMaxLoc(result)
            if score > best[0]:
                best = (float(score), [x0 + bx + 2, y0 + by + 2, x0 + bx + tw - 2, y0 + by + th - 2])
        out[name] = {"score": round(best[0], 3), "box": best[1]}
    return out


def ink_name_lines(black: np.ndarray, colored: np.ndarray | None, label: Sequence[float]) -> dict[str, Any]:
    """Ink name 欄的手寫字是一行還是好幾行。``label`` 是「Ink name :」這幾個印刷字的像素方框。

    Decap 的表單只寫墨水名稱（一行，寫在欄位中間）；Shelf life 寫「墨水名稱／shelf life N／老化時間」三行，
    把欄位從上到下寫滿。量法：欄位最上面 30% 與最下面 30% 各有多少比例的直行有手寫字，取較小的那個——
    一行字頂多碰到其中一邊（g、p 的尾巴），好幾行才會兩邊都有。
    第二個量法：手寫字橫向連成一個個詞之後，各個詞的中心在欄位裡上下差多少（欄位高度的比例）——
    一行字的詞都在同一個高度，三行字會從最上面排到最下面。實測：Decap 0.01–0.16、Shelf life 0.49–0.73。
    **兩個量法都同意才算數**（第三行很短時第一個量法會像一行、兩行字時兩個都在中間）；不同意就是量不出來。
    回傳 ``{"lines": "one"｜"many"｜None, "cover": 比例, "spread": 比例}``；灰階掃描或找不到欄位的框線時 lines 為 None。
    """
    if colored is None:
        return {"lines": None, "cover": None, "spread": None}
    x0, y0, x1, y1 = (int(round(v)) for v in label)
    lw, lh = max(1, x1 - x0), max(1, y1 - y0)
    height, width = black.shape
    cy = (y0 + y1) // 2
    band = black[max(0, cy - 3 * lh):min(height, cy + 3 * lh), x0:x1]
    rows = np.flatnonzero(band.mean(axis=1) > 0.7) + max(0, cy - 3 * lh)     # 欄位上下的橫線
    above, below = rows[rows < y0], rows[rows > y1]
    if not len(above) or not len(below):
        return {"lines": None, "cover": None, "spread": None}
    top, bottom = int(above.max()), int(below.min())
    reach = min(width, x1 + int(1.3 * lw))
    columns = np.flatnonzero(black[top + 4:bottom - 4, x1:reach].mean(axis=0) > 0.7)   # 欄位右邊的直線
    right = x1 + (int(columns[0]) if len(columns) else int(1.1 * lw))
    cell = colored[top + 4:bottom - 3, x0:max(x0 + 1, right - 2)]
    if cell.shape[0] < 2 * lh or cell.shape[1] < lw:
        return {"lines": None, "cover": None, "spread": None}
    third = max(1, int(cell.shape[0] * 0.30))
    upper = float((cell[:third].sum(axis=0) > 0).mean())
    lower = float((cell[-third:].sum(axis=0) > 0).mean())
    cover = min(upper, lower)
    words = cv2.dilate(np.ascontiguousarray(cell), np.ones((1, max(3, int(0.5 * lh)) | 1), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(words, connectivity=8)
    centres = [(stats[i][1] + stats[i][3] / 2) / cell.shape[0] for i in range(1, count)
               if stats[i][3] >= 0.3 * lh and int(cell[labels == i].sum()) >= 0.15 * lh * lh]   # 太小的是筆尖的點
    spread = max(centres) - min(centres) if centres else 0.0
    if float(cell.mean()) < 0.005 or not centres:
        lines = None                                    # 沒有寫字（或不是帶色的筆）：量不出來
    elif cover <= CELL_ONE and spread <= SPREAD_ONE:
        lines = "one"
    elif cover >= CELL_MANY and spread >= SPREAD_MANY:
        lines = "many"
    else:
        lines = None
    return {"lines": lines, "cover": round(cover, 3), "spread": round(float(spread), 3)}


def _notes(colored: np.ndarray | None, records: Sequence[dict[str, Any]], dpi: float) -> dict[str, int | None]:
    """噴印條旁邊的手寫字：左右兩邊都有的條數、右邊有的條數（灰階掃描量不出來 → None）。"""
    if colored is None:
        return {"both": None, "right": None}
    need = NOTE_INK * (float(dpi or 300.0) / 300.0) ** 2
    height, width = colored.shape
    both = right = 0
    for record in records:
        x0, y0, x1, y1 = (int(v) for v in record["full"]["bbox"])
        swath = max(1, y1 - y0)
        ya, yb = max(0, y0 - swath // 3), min(height, y1 + swath // 3)
        left_ink = colored[ya:yb, max(0, x0 - 4 * swath):max(0, x0 - 2)].sum()
        right_ink = colored[ya:yb, min(width, x1 + 2):min(width, x1 + 12 * swath)].sum()
        right += int(right_ink > need)
        both += int(left_ink > need and right_ink > need)
    return {"both": both, "right": right}


def hand_blocks(colored: np.ndarray | None, dpi: float = 300.0) -> list[int] | None:
    """手寫字（帶色的筆）排成幾個區塊、每個區塊幾行：``[行數, …]``。灰階掃描量不出來 → None。

    同一行的字橫向連起來；上下相鄰、左右重疊一半以上的行算同一個區塊。太短的（角落寫的時間、單一個字）不算一行。
    防水測試的紙本有兩組 4 行的讀值（C／M／Y／K）；表頭、標註多半是一兩行，或一長串。
    """
    if colored is None:
        return None
    scale = float(dpi or 300.0) / 300.0
    joined = cv2.dilate(colored, np.ones((1, max(3, int(HAND_JOIN * scale)) | 1), np.uint8))
    joined = cv2.erode(joined, np.ones((1, max(3, int(HAND_JOIN * scale / 3)) | 1), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    lines: list[tuple[int, int, int, int]] = []
    for i in range(1, count):
        x, y, w, h, _ = (int(v) for v in stats[i])
        if (w >= HAND_LINE_W * dpi and HAND_LINE_H[0] * dpi <= h <= HAND_LINE_H[1] * dpi
                and int(colored[y:y + h, x:x + w].sum()) >= 60 * scale * scale):
            lines.append((x, y, x + w, y + h))
    lines.sort(key=lambda box: (box[1], box[0]))
    used = [False] * len(lines)
    blocks: list[int] = []
    for i, first in enumerate(lines):
        if used[i]:
            continue
        used[i] = True
        last, size = first, 1
        grown = True
        while grown:
            grown = False
            for j, box in enumerate(lines):
                if used[j]:
                    continue
                gap = box[1] - last[3]
                overlap = min(last[2], box[2]) - max(last[0], box[0])
                if -0.1 * dpi <= gap <= HAND_LINE_GAP * dpi and overlap >= 0.4 * min(last[2] - last[0], box[2] - box[0]):
                    used[j], last, size, grown = True, box, size + 1, True
                    break
        blocks.append(size)
    return blocks


def solid_bands(img: np.ndarray, colored: np.ndarray | None, dpi: float = 300.0) -> list[dict[str, Any]]:
    """頁面上的實心區塊（顏色很淡的也算），同一條噴印上的併成一個：``[{"y": [上, 下], "tone": 亮度／紙}]``。

    噴印條的偵測（:mod:`anser_report.strips`）只認夠深的實心區塊；浸過水的噴印（防水測試）顏色很淡，那邊找不到。
    這裡用「比紙暗、不帶色」的像素找邊長 0.22–1.35 吋的填滿矩形，只給判定用，不拿來切圖。
    """
    dpi = float(dpi or 300.0)
    low = img.min(axis=2) if img.ndim == 3 else img
    high = img.max(axis=2) if img.ndim == 3 else img
    paper = max(float(np.percentile(high[:: max(1, high.shape[0] // 400), :: max(1, high.shape[1] // 400)], 90)), 120.0)
    dark = (low.astype(np.float32) < SOLID_TONE * paper).astype(np.uint8)
    if colored is not None:
        dark = dark & (1 - colored)
    k = max(9, int(round(41 * dpi / 300.0))) | 1
    density = cv2.boxFilter(dark.astype(np.float32), -1, (k, k), borderType=cv2.BORDER_CONSTANT)
    count, _, stats, _ = cv2.connectedComponentsWithStats((density >= SOLID_FILL).astype(np.uint8), connectivity=8)
    lo, hi = 0.22 * dpi, 1.35 * dpi
    found = []
    for i in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[i])
        if lo <= w + k <= hi and lo <= h + k <= hi and 0.3 <= (w + k) / (h + k) <= 2.5 and area >= 0.6 * w * h:
            found.append({"y": [y, y + h], "tone": round(float(low[y:y + h, x:x + w].mean()) / paper, 2)})
    bands: list[dict[str, Any]] = []
    for item in sorted(found, key=lambda b: b["y"][0]):
        if bands and item["y"][0] < bands[-1]["y"][1]:           # 上下重疊＝同一條噴印（實心區塊與旁邊很密的橫線區）
            bands[-1]["y"][1] = max(bands[-1]["y"][1], item["y"][1])
            bands[-1]["tone"] = min(bands[-1]["tone"], item["tone"])
        else:
            bands.append({"y": list(item["y"]), "tone": item["tone"]})
    return bands


def page_features(img: np.ndarray, dpi: float = 300.0, records: Sequence[dict[str, Any]] | None = None,
                  count_other: dict[str, int] | None = None) -> dict[str, Any]:
    """量出一頁的特徵。``records`` 是這一頁的噴印條紀錄（``anser-report strips`` 的結果；None＝還沒偵測）。"""
    dpi = float(dpi or 300.0)
    height, width = img.shape[:2]
    ink = ink_mask(img)
    colored = colored_mask(img, ink)
    black = black_mask(img, ink, colored)
    small = _shrink(black, dpi)
    h_rules, v_rules = find_rules(small)
    words = match_words(small)
    titles = [name for name in words if name.startswith("title_")]
    if len(h_rules) >= FORM_H and not any(words[name]["score"] >= WORD_FOUND for name in titles):
        # 是表單、但預期的位置沒有標題：整頁再找一次（紙放的位置不一樣、或只掃到一部分）
        for name, hit in match_words(small, titles + ["logo_anser"], everywhere=True).items():
            if hit["score"] > words[name]["score"]:
                words[name] = hit
    scale = dpi / WORK_DPI
    label = words.get("ink_name")
    cell = {"lines": None, "cover": None, "spread": None}
    if label and label["score"] >= WORD_FOUND:
        cell = ink_name_lines(black, colored, [v * scale for v in label["box"]])
    known = records is not None
    records = list(records or [])
    kinds = {kind: sum(1 for r in records if r.get("kind", "nozzle") == kind)
             for kind in ("nozzle", "content", "count", "wipe")}
    wipes = [r for r in records if r.get("kind") == "wipe"]              # 乾燥時間的擦拭圖形
    printed = [r for r in records if r.get("kind", "nozzle") in ("nozzle", "content")]
    lefts = [r["full"]["bbox"][0] for r in printed]
    spans = [r["full"]["bbox"][2] - r["full"]["bbox"][0] for r in printed]
    aligned = None
    if len(printed) >= 2:
        tolerance = 0.25 * float(np.median(spans))
        aligned = float(np.mean([abs(x - float(np.median(lefts))) <= tolerance for x in lefts]))
    notes = _notes(colored, printed, dpi)
    hand = None if colored is None else round(float(colored.mean()) * 1000.0, 2)
    corner = None if colored is None else round(float(colored[: height // 2, : width // 3].mean()) * 1000.0, 2)
    blocks = hand_blocks(colored, dpi)
    bands = solid_bands(img, colored, dpi)
    return {
        "orientation": "landscape" if width >= height else "portrait",
        "h_rules": len(h_rules), "v_rules": len(v_rules),
        "words": {name: hit["score"] for name, hit in words.items()},
        "ink": round(float(black.mean()) * 1000.0, 2),
        "hand": hand, "hand_corner": corner,
        "strips": kinds, "strips_known": known,
        "aligned": None if aligned is None else round(aligned, 2),
        "notes_both": notes["both"], "notes_right": notes["right"],
        "flipped": sum(1 for r in records if r.get("kind") == "count" and r.get("flipped")),
        "count_large": sum(1 for r in records if r.get("kind") == "count" and r.get("text") == "large"),
        "count_other": int(sum((count_other or {}).values())),
        "wipe_kraft": sum(1 for r in wipes if r.get("paper") == "kraft"),
        "wipe_smeared": sum(1 for r in wipes if r.get("smeared")),
        "wipe_flipped": sum(1 for r in wipes if r.get("flipped")),
        # 防水測試的紙本：4 行一組的手寫讀值有幾組、實心區塊（淡的也算）在幾條噴印上、其中幾條顏色變淡了
        "hand_blocks4": None if blocks is None else sum(1 for lines in blocks if lines == READING_LINES),
        "solid_bands": len(bands), "solid_faded": sum(1 for band in bands if band["tone"] >= FADED),
        "ink_name_lines": cell["lines"], "ink_name_cover": cell["cover"], "ink_name_spread": cell["spread"],
    }


# ---------------------------------------------------------------- 條件表
@dataclass(frozen=True)
class Check:
    """一個判定條件。``test`` 回傳 True／False；回傳 None 表示這一頁量不到或不適用（不計分）。"""
    text: str
    test: Callable[[dict[str, Any]], bool | None]
    weight: int = 1
    must: bool = False          # 必要條件：不成立就不是這個項目
    bonus: bool = False         # 加分條件：成立才計分（不是每一頁都會有的特徵）


@dataclass(frozen=True)
class TestItem:
    """一個測試項目的判定條件（「測試類型」＝溶劑半吋墨匣測試…在 :mod:`anser_report.testtypes`）。"""

    __test__ = False

    key: str
    name: str                   # 測試項目
    paper: str                  # 紙本長什麼樣子
    checks: tuple[Check, ...]   # 工具自動量的條件
    eye: tuple[str, ...]        # 目視確認（工具量不到）
    confuse: str                # 容易混淆的項目與分辨方法
    report: str                 # 在報告上怎麼呈現
    todo: str                   # 判定之後的下一步


def _has(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda f: f["words"].get(name, 0.0) >= WORD_FOUND


def _printed(name: str, weight: int = 1) -> Check:
    text = form_words()[name]["text"]
    label = f"標題印著「{text}」" if name.startswith("title_") else f"印著「{text}」"
    return Check(label, _has(name), weight)


def _is_form(f: dict[str, Any]) -> bool:
    return f["h_rules"] >= FORM_H and f["v_rules"] >= FORM_V


def _is_plain(f: dict[str, Any]) -> bool:
    return f["h_rules"] <= 1 and f["v_rules"] <= 1


def _no_form_words(f: dict[str, Any]) -> bool:
    return not any(score >= WORD_FOUND for name, score in f["words"].items()
                   if name.startswith(("title_", "logo_")))


def _none_if(value: Any, result: Callable[[], bool]) -> bool | None:
    return None if value is None else result()


FORM = Check("整頁是印好的表格（長的橫線 6 條以上、直線 2 條以上）", _is_form, must=True)
PLAIN = Check("空白紙，沒有印好的表格", _is_plain, must=True)
LOGO = Check("左上角有 ANSER 商標", _has("logo_anser"))
LANDSCAPE = Check("紙張橫放", lambda f: f["orientation"] == "landscape")
NO_FORM_WORDS = Check("沒有 ANSER 商標、也沒有表單標題", _no_form_words)
STRIP_ROWS = Check(f"橫線 {ROWS_STRIP[0]}–{ROWS_STRIP[1]} 條（一列一條噴印的表單）",
                   lambda f: ROWS_STRIP[0] <= f["h_rules"] <= ROWS_STRIP[1])
ONLY_NOZZLE = Check("沒有圖文噴印、計數噴印", lambda f: f["strips"]["content"] == 0 and f["strips"]["count"] == 0)


def _not_inch(name: str) -> Check:
    """半吋的表單：標題不是一吋的那一張（一吋的標題多了「One Inch」，後半段的字一樣，光看後半段會認錯）。"""
    text = form_words()[name]["text"]
    return Check(f"標題不是「{text}」（一吋墨匣的表單是另一張：先確認測試類型）",
                 lambda f: f["words"].get(name, 0.0) < WORD_FOUND, weight=0, must=True)


_DECAP_FORM = (
    FORM,
    _not_inch("title_inch_decap"),
    _printed("title_decap_time", 4),
    _printed("conclusion"), _printed("baseline"), _printed("min_120"),
    LOGO, LANDSCAPE,
    Check("有噴嘴測試圖形（表單有 9 列，一列一條）", lambda f: f["strips"]["nozzle"] >= 1, 2),
    ONLY_NOZZLE, STRIP_ROWS,
)

TESTS: tuple[TestItem, ...] = (
    TestItem(
        "od", "Resolution／Optical Density",
        "橫式表單，標題 Resolution（文件編號 01180506）：每種解析度兩列（1st／Recovery），"
        "每列一條完整的噴嘴測試圖形，右邊手寫 C／M／Y／K 四個讀值",
        (
            FORM,
            _not_inch("title_inch_resolution"),
            _printed("title_resolution", 4),
            _printed("test_conditions"), _printed("test_pattern"), _printed("optical_density"), _printed("recovery"),
            LOGO, LANDSCAPE,
            Check("噴嘴測試圖形 1–8 條（表單有 8 列）", lambda f: 1 <= f["strips"]["nozzle"] <= 8, 2),
            ONLY_NOZZLE, STRIP_ROWS,
        ),
        ("標題是 Resolution、右下角的文件編號是 01180506",
         "表頭上方手寫的機型（X1／U2 ProS／U2 S＝U2 Smart）與 Fire Parameter",
         "右欄每一列手寫的 C／M／Y／K 四個讀值；沒有填的列不放"),
        "和 Decap Time 的表單很像（都是橫式、一列一條噴印）：看標題與欄位——Resolution 有「Test Conditions／"
        "Optical Density」，Decap Time 有「Testing Time／Conclusion（OK / NG）」。",
        "「Resolution｜Optical Density」一頁：1st 的整條噴印＋每個讀值＋各解析度的最高值（Recovery 的列不用、不放）；結論表的 Optical Density 列",
        "anser-report strips（整條）→ 放大讀表頭與 C／M／Y／K",
    ),
    TestItem(
        "decap", "Decap Time",
        "橫式表單，標題 Decap Time（文件編號 01180505）：BASELINE、1–120 MIN 共 9 列，"
        "每列一條噴嘴測試圖形，右邊圈選 OK／NG；Ink name 欄只寫墨水名稱",
        _DECAP_FORM + (
            Check("Ink name 欄的手寫字只有一行（只寫墨水名稱）",
                  lambda f: _none_if(f["ink_name_lines"], lambda: f["ink_name_lines"] == "one"), 2, must=True),
        ),
        ("標題是 Decap Time、右下角的文件編號是 01180505",
         "Ink name 欄只寫墨水名稱——寫著「shelf life N／老化時間」的是 Shelf life",
         "Temperature 欄的溫度：依紙本記載的溫度分高溫／室溫／低溫（第一個案例 35°C／20.5°C／15°C）",
         "表頭上方手寫的機型、每一列圈選的 OK／NG、另外貼上或夾帶的補充噴印（標 re 的不看）"),
        "和 Shelf life 用同一張表單：只差在 Ink name 欄——Decap 只寫墨水名稱（一行），"
        "Shelf life 多寫卡匣編號與老化時間（三行）。工具量手寫字的行數，仍要放大確認寫了什麼。",
        "「Decap Time｜結果總表」＋一個溫度一頁（前段噴印＋Conclusion＋各機型的 Decap Time）；結論表的 Decap Time 列",
        "anser-report strips --lines → 放大讀表頭與每列的 OK／NG",
    ),
    TestItem(
        "shelf_life", "Shelf Life（老化卡匣的 Decap）",
        "和 Decap Time 同一張表單（文件編號 01180505）；Ink name 欄寫三行：墨水名稱／shelf life N（卡匣）／老化時間（4m…）",
        _DECAP_FORM + (
            Check("Ink name 欄的手寫字有好幾行（墨水名稱、卡匣編號、老化時間）",
                  lambda f: _none_if(f["ink_name_lines"], lambda: f["ink_name_lines"] == "many"), 2, must=True),
        ),
        ("Ink name 欄寫著「墨水名稱／shelf life N／老化時間」——逐張讀出是哪隻卡匣、老化幾個月",
         "表頭上方手寫的機型（沒寫的依 Fire Parameter 判斷）、日期與溫濕度（兩隻卡匣常在不同天測）",
         "每一列圈選的 OK／NG；同一列另外印的、沒標 re 的噴印是補充噴印"),
        "和 Decap Time 用同一張表單：見 Decap Time。Ink name 欄有好幾行、但寫的不是卡匣與老化時間時，先問使用者。",
        "「Shelf Life｜Decap Time 比較」＋一個老化時間、一個機型一頁；結論表最後一列（幾個月）；放在測試項目的最後面",
        "anser-report strips --lines → 整理每張是哪個老化時間、機型、卡匣",
    ),
    TestItem(
        "substrate", "Substrate（材質附著）",
        "直式表單，標題 Substrate（文件編號 01180507）：一列一種材質（左右兩欄共 40 列），"
        "每種材質手寫 3 sec、60 sec 兩個分數，右下角手寫合計；沒有噴印圖形",
        (
            FORM,
            _printed("title_substrate", 4),
            _printed("substrates"), _printed("sec_60"),
            LOGO,
            Check("紙張直放", lambda f: f["orientation"] == "portrait"),
            Check("沒有任何噴印圖形", lambda f: sum(f["strips"].values()) == 0, 2),
            Check(f"橫線 {ROWS_MANY} 條以上（一列一種材質）", lambda f: f["h_rules"] >= ROWS_MANY),
        ),
        ("標題是 Substrate、右下角的文件編號是 01180507",
         "表頭上方手寫的機型；每種材質的 3 sec／60 sec 分數（0–5 分）",
         "右下角手寫的合計（例：4/30、29/30）——自己數一次核對"),
        "唯一直式、沒有噴印圖形的表單。",
        "「Substrate｜材質附著」一頁：分數表（3 分以上／未達 3 分標色）＋附著的材質數；結論表的 Substrate 兩列",
        "放大逐格讀分數 → 數附著的材質數並和紙本的合計核對",
    ),
    TestItem(
        "wf", "Working Frequency（工作頻率）",
        "空白紙（沒有表格）：左上角手寫墨水名稱、參數、機型；一個頻率一條「圖文噴印」"
        "（ABC 大字 → 2 行 ABC → 4 行 ABC → QR code → 實心區塊 → 一維條碼），左邊手寫頻率、右邊手寫四個等級",
        (
            PLAIN,
            Check("有圖文噴印（文字＋QR code＋條碼）", lambda f: f["strips"]["content"] >= 1, 4, must=True),
            Check("圖文噴印 3 條以上，左緣對齊排成一直行",
                  lambda f: f["strips"]["content"] >= 3 and (f["aligned"] or 0) >= 0.8, 2),
            Check("多數噴印的左右兩邊都有手寫字（左邊頻率、右邊等級）",
                  lambda f: _none_if(f["notes_both"], lambda: f["strips"]["content"] > 0
                                     and f["notes_both"] >= 0.6 * f["strips"]["content"]), 2),
            Check("左上角有手寫的表頭（墨水名稱、參數、機型）",
                  lambda f: _none_if(f["hand_corner"], lambda: f["hand_corner"] >= HEADER_INK)),
            NO_FORM_WORDS,
            Check("沒有噴嘴測試圖形、計數噴印", lambda f: f["strips"]["nozzle"] == 0 and f["strips"]["count"] == 0),
        ),
        ("左上角手寫的墨水名稱、噴印參數、機型（「U2 S」＝U2 Smart，不是 U2 ProS）",
         "每一條左邊手寫的頻率（3K–12K）——確認 S 幾對應哪個頻率",
         "每一條右邊手寫的四個等級（ABC｜2 行 ABC｜4 行 ABC｜QR code＋一維碼）"),
        "空白紙上的噴印有三種：圖文噴印（有 QR code 與條碼）＝Working Frequency；4 行計數號碼＝連續噴印；"
        "噴嘴測試圖形（直線＋實心區塊＋格線）＝補充噴印。",
        "「Working Frequency｜<機型>」一個機型一頁：每個頻率的噴印＋四個等級＋最高頻率；結論表的 Working Frequency 列",
        "anser-report strips（圖文噴印只有整條）→ 放大讀頻率與等級",
    ),
    TestItem(
        "cp", "Continuous Printing（連續噴印）",
        "空白紙（沒有表格）的取樣紙：散落著「計數噴印」（同一個 8 位數號碼重複 4 行），有正有倒、常疊在一起；"
        "每個噴印條件有一張藍筆寫的表頭（墨水、參數、卡匣、溫濕度、xSyP、機型、三個重量），有些號碼旁邊手寫「擦拭」「抽墨」",
        (
            PLAIN,
            Check("有小字的計數噴印（同一個 8 位數號碼重複 4 行）",
                  lambda f: f["strips"]["count"] - f.get("count_large", 0) >= 1, 4, must=True),
            Check("沒有噴嘴測試圖形、圖文噴印", lambda f: f["strips"]["nozzle"] == 0 and f["strips"]["content"] == 0),
            NO_FORM_WORDS,
            Check("計數噴印 2 個以上（一張取樣紙接好幾次）", lambda f: f["strips"]["count"] >= 2),
            Check("有倒著印的圖形（紙張倒過來再接另外半張）", lambda f: True if f["flipped"] else None, bonus=True),
            Check("有疊在一起、擠成黑塊或拖成灰影的墨塊", lambda f: True if f["count_other"] else None, bonus=True),
            Check("有藍筆寫的表頭（噴印條件）",
                  lambda f: True if (f["hand"] or 0) >= HEADER_INK else None, bonus=True),
            Check("有手寫標註（擦拭、抽墨…）",
                  lambda f: True if MARK_INK <= (f["hand"] or 0) < HEADER_INK else None, bonus=True),
        ),
        ("每個噴印條件的表頭：墨水名稱、參數、卡匣型號、溫濕度、xSyP、機型、初始／結束／消耗重量",
         "手寫的「擦拭」「抽墨」寫在哪個號碼旁邊",
         "一份 PDF 有好幾個噴印條件時，哪幾頁是同一個條件（anser-report split）"),
        "見 Working Frequency。大字（單行）的計數噴印是一吋墨匣的：半吋的類型遇到大字會標「?」——先確認測試類型。",
        "「Continuous Printing｜<溫度>｜<速度>」一個噴印條件一頁（8 個取樣）；結論表合併成 4 列",
        "anser-report split（分出噴印條件）→ 放大讀表頭 → anser-report pick（依取樣規則挑圖）",
    ),
    TestItem(
        "extra", "補充噴印（附在表單後面的空白紙）",
        "空白紙上只有幾條噴嘴測試圖形，旁邊手寫標註（機型、時間、re…）——附在 Decap／Shelf life／Resolution 表單後面",
        (
            PLAIN,
            Check("有噴嘴測試圖形（直線＋實心區塊＋橫線＋噴嘴編號格線）", lambda f: f["strips"]["nozzle"] >= 1, 4, must=True),
            Check("噴印旁邊有手寫標註", lambda f: _none_if(f["notes_right"], lambda: f["notes_right"] >= 1), 2),
            NO_FORM_WORDS,
            ONLY_NOZZLE,
            Check("噴印只有幾條（6 條以下）", lambda f: f["strips"]["nozzle"] <= 6),
            Check("沒有兩組 4 行的手寫讀值（兩組 C／M／Y／K 讀值的是防水測試的紙本）",
                  lambda f: (f.get("hand_blocks4") or 0) < 2, weight=0, must=True),
        ),
        ("屬於哪一張表單：看手寫的標註（機型、參數、溫濕度、時間）與前後頁",
         "標「re」的是重噴，不看；沒有標 re 的放進報告，依直線判定"),
        "不是獨立的測試項目：歸到它補充的那張表單（readings.yaml 的 pages 寫那張表單的項目）。",
        "放在所屬那一頁的右下（補充噴印表，表頭寫「直線判定」）",
        "anser-report strips --lines → 看直線判定與放大圖",
    ),
    TestItem(
        "blank", "空白頁",
        "幾乎沒有內容的頁（掃到背面、隔頁紙）",
        (
            PLAIN,
            Check("沒有任何噴印圖形", lambda f: sum(f["strips"].values()) == 0, 2, must=True),
            Check(f"幾乎沒有墨跡（黑墨不到 {BLANK_INK}‰、沒有手寫字）",
                  lambda f: f["ink"] < BLANK_INK and (f["hand"] or 0) < MARK_INK, 2, must=True),
            NO_FORM_WORDS,
        ),
        ("放大確認真的沒有內容（淡淡的噴印、鉛筆字工具可能看不到）",),
        "有內容但工具認不出來的頁會標「?」，不會標成空白頁。",
        "不放進報告（readings.yaml 的 pages 寫 skip 並註明原因）",
        "—",
    ),
)
BY_KEY = {test.key: test for test in TESTS}
# 一吋墨匣的連續噴印：大字（單行的 8 位數號碼，一個字就是整個噴印高度）。第一個案例 DP-3K-2 的 24 頁：
# 一張取樣紙 2–5 個圖形（上半張、下半張各接一次）；只印出一小截的最後一張（沒墨）整頁沒有讀得出號碼的圖形，
# 同一份掃描檔有別的大字取樣紙時才算。
CP_LARGE = TestItem(
    "cp", "Continuous Printing（連續噴印｜大字）",
    "空白紙（沒有表格）的取樣紙：散落著大字的「計數噴印」（單行的 8 位數號碼，一個字就是整個噴印高度——一吋），"
    "一張紙通常上半張、下半張各接一次（紙倒過來接，所以有一半是倒的；第一個案例的字在紙上是鏡像的）；"
    "每一組有一張藍筆寫的表頭（MFG、墨水、卡匣、參數、溫濕度、速度、機型、三個重量、日期），"
    "有些號碼旁邊手寫「沒墨」「抽墨」「擦拭」",
    (
        PLAIN,
        Check("有大字的計數噴印（單行的 8 位數號碼，一個字就是整個噴印高度）",
              lambda f: f.get("count_large", 0) >= 1, 4, must=True),
        Check("沒有小字的計數噴印", lambda f: f["strips"]["count"] == f.get("count_large", 0)),
        Check("沒有噴嘴測試圖形、圖文噴印", lambda f: f["strips"]["nozzle"] == 0 and f["strips"]["content"] == 0),
        NO_FORM_WORDS,
        Check("計數噴印 2 個以上（一張取樣紙接好幾次）", lambda f: f["strips"]["count"] >= 2),
        Check("有倒著印的圖形（紙張倒過來再接另外半張）", lambda f: True if f["flipped"] else None, bonus=True),
        Check("有疊在一起、字數不對（被切掉、字黏在一起）的墨塊", lambda f: True if f["count_other"] else None, bonus=True),
        Check("有藍筆寫的表頭（噴印條件）",
              lambda f: True if (f["hand"] or 0) >= HEADER_INK else None, bonus=True),
        Check("有手寫標註（沒墨、抽墨、擦拭…）",
              lambda f: True if MARK_INK <= (f["hand"] or 0) < HEADER_INK else None, bonus=True),
    ),
    ("每一組的表頭：MFG、墨水名稱、卡匣型號、參數、溫濕度、速度（側一秒三次…）、機型、初始／結束／消耗重量、日期",
     "手寫的「沒墨」（最後一筆）、「抽墨」「擦拭」寫在哪個號碼旁邊",
     "一份 PDF 有好幾組時，哪幾頁是同一組（anser-report split）；同一個條件做了好幾組時報告上編號 #1、#2…",
     "鏡像的字翻正之後號碼對不對（總覽圖 counts_pNNN.png）；只印出一小截的圖形號碼要放大目視"),
    "小字（同一個號碼重複 4 行）的計數噴印是半吋墨匣的：一吋的類型遇到小字會標「?」——先確認測試類型。",
    "「Continuous Printing｜<溫度>｜<速度>」一組一頁（6 個取樣，一欄 6 列）；結論表合併成 4 列",
    "anser-report split（分出各組）→ 放大讀表頭 → anser-report pick（依取樣規則挑圖；沒墨的用 --end）",
)
# 一吋墨匣的 OD 與 Decap（使用者 2026-12-14：呈現原則與半吋大同小異，但噴印的表格不同）。第一個案例 DP-3K-2 的 27 頁：
# One Inch Resolution 3 張（U2SmartONE、X1、X1 Mask 75%；每張 2 條噴印）、One Inch Decap Time 24 張
# （一個機型、一個溫度一組 4 張；每張 5 條，最後一張 3 條——有的另外加印 2 條）。
# 這一批掃描檔的右緣被切掉（Optical Density、Conclusion 兩欄只看得到一半），所以不拿這兩個欄位的字當條件。
OD_INCH = TestItem(
    "od", "Resolution／Optical Density（一吋）",
    "橫式表單，標題 One Inch Resolution（文件編號 01180511）：Test Conditions 是 300 x 300，分 1st、Recovery 兩大列，"
    "每列一條完整的噴嘴測試圖形（一吋高），右邊手寫 C／M／Y／K 四個讀值；一個機型一張，"
    "表頭上方手寫機型——X1 用遮罩噴印的那一張另外寫著「Mask 75%」",
    (
        FORM,
        _printed("title_inch_resolution", 4),
        _printed("test_conditions_inch"), _printed("test_pattern_inch"),
        LOGO, LANDSCAPE,
        Check("噴嘴測試圖形 1–2 條（表單有 1st、Recovery 兩列）", lambda f: 1 <= f["strips"]["nozzle"] <= 2, 2),
        ONLY_NOZZLE,
        Check(f"橫線 {ROWS_INCH_OD[0]}–{ROWS_INCH_OD[1]} 條（兩大列的表單）",
              lambda f: ROWS_INCH_OD[0] <= f["h_rules"] <= ROWS_INCH_OD[1]),
    ),
    ("標題是 One Inch Resolution、右下角的文件編號是 01180511",
     "表頭上方手寫的機型（X1／U2S1＝U2SmartONE）與 Fire Parameter；有沒有寫「Mask 75%」"
     "（U2SmartONE 默認 Mask 75%，X1 有寫才有）",
     "右欄每一列手寫的 C／M／Y／K 四個讀值——掃描時右緣被切掉的位數不要猜"),
    "和 One Inch Decap Time 的表單很像（都是橫式、一吋高的噴印）：看標題與欄位——Resolution 有「Test Conditions／"
    "Test Pattern／Optical Density」，Decap Time 有「Testing Time／Conclusion（OK / NG）」。"
    "半吋的 Resolution 表單（標題沒有 One Inch、8 列）在一吋的類型會標「?」——先確認測試類型。",
    "「Resolution｜Optical Density」一頁：一張紙本一列（機型｜1st 的整條噴印｜C／M／Y／K｜最高值；Recovery 的列不用、不放），"
    "Mask 75% 的另外標示；結論表的 Optical Density 分「300 x 300」與「300 x 300｜Mask 75%」兩列",
    "anser-report strips（整條）→ 放大讀表頭、機型、Mask 與 C／M／Y／K",
)
_DECAP_INCH_FORM = (
    FORM,
    _printed("title_inch_decap", 4),
    _printed("ink_name"),
    LOGO, LANDSCAPE,
    Check("有噴嘴測試圖形（一張 5 列，一列一條）", lambda f: f["strips"]["nozzle"] >= 1, 2),
    ONLY_NOZZLE,
    Check(f"橫線 {ROWS_INCH_DECAP[0]}–{ROWS_INCH_DECAP[1]} 條（一張 5 列的表單）",
          lambda f: ROWS_INCH_DECAP[0] <= f["h_rules"] <= ROWS_INCH_DECAP[1]),
)
DECAP_INCH = TestItem(
    "decap", "Decap Time（一吋）",
    "橫式表單，標題 One Inch Decap Time（文件編號 01180510）：每個 Testing Time（BASELINE、1–120 MIN）後面跟著一列 Recovery，"
    "共 18 列、一張 5 列——一個機型、一個溫度一組 4 張（5＋5＋5＋3 列）；每列一條噴嘴測試圖形（一吋高），"
    "右邊圈選 OK／NG；Ink name 欄只寫墨水名稱",
    _DECAP_INCH_FORM + (
        Check("Ink name 欄的手寫字只有一行（只寫墨水名稱）",
              lambda f: _none_if(f["ink_name_lines"], lambda: f["ink_name_lines"] == "one"), 2, must=True),
    ),
    ("標題是 One Inch Decap Time、右下角的文件編號是 01180510",
     "哪 4 張是同一組：表頭上方手寫的機型、Temperature／Humidity、Testing Date，"
     "以及左欄的 Testing Time 接不接得起來（BASELINE…5 MIN → …15 MIN → 20…60 MIN → 120 MIN）",
     "機型寫錯的頁（第一個案例有一張寫 X1、噴印與參數卻是 U2SmartONE 的）：看噴印的寬度與 Fire Parameter",
     "每一列圈選的 OK／NG（Testing Time 與 Recovery 都有）；掃描時右緣被切掉、看不到 NG 那一側時要說明",
     "最後一張表格下面另外加印、手寫標註的列（1h、10min…；標 re 的不看）"),
    "和 One Inch Resolution 的表單很像：見上一節。半吋的 Decap Time 表單（標題沒有 One Inch、一張 9 列）"
    "在一吋的類型會標「?」——先確認測試類型。Ink name 欄寫了好幾行的可能是 Shelf life（一吋的還沒有收到過紙本）。",
    "「Decap Time｜結果總表」＋一個溫度一頁（每個 Testing Time 一列：各機型的前段噴印與 Conclusion；Recovery 的列不用、不放）；"
    "結論表的 Decap Time 列",
    "anser-report strips --lines → 整理每一組是哪 4 張 → 放大讀表頭與每列的 OK／NG",
)
# 一吋的 Shelf life 還沒有收到過紙本。Shelf life 測的就是 Decap（使用者 2026-12-10），半吋的用同一張 Decap 表單、
# Ink name 欄多寫卡匣與老化時間——一吋的先比照這個推定，才分得出「這不是一般的 Decap」；判成這一項之後，
# 測試類型的定義（``Item.pending``）會讓工作流停下來，先看紙本、問使用者。
SHELF_INCH = TestItem(
    "shelf_life", "Shelf Life（一吋；還沒有收到過紙本）",
    "推定：和 One Inch Decap Time 同一張表單，Ink name 欄另外寫著卡匣編號與老化時間（好幾行）——還沒有收到過紙本",
    _DECAP_INCH_FORM + (
        Check("Ink name 欄的手寫字有好幾行（墨水名稱以外還寫了別的）",
              lambda f: _none_if(f["ink_name_lines"], lambda: f["ink_name_lines"] == "many"), 2, must=True),
    ),
    ("Ink name 欄寫了什麼：是不是卡匣編號與老化時間",
     "一吋的 Shelf life 還沒有定義讀數的寫法與版面：先請使用者說明怎麼比較與呈現"),
    "和 One Inch Decap Time 用同一張表單：Ink name 欄只寫墨水名稱的是 Decap。",
    "還沒有定義（收到第一份紙本、使用者說明後才補上）",
    "先停下來：把紙本給使用者看，確認是不是 Shelf life、怎麼比較與呈現",
)
# 水性墨匣的乾燥時間（Dry Time；使用者 2026-12-11 的說明）。第一個案例 DP-3K-2 的 4 頁：牛皮紙 1 張（4 個圖形）、
# 銅板紙 3 張（5、6、4 個圖形）；3 秒、5 秒擦拭的被抹開，10 秒以上的沒有明顯抹開；每張都有倒著印的或正的混在一起。
WIPE_MAX = 8                # 一張紙上的擦拭圖形不超過這麼多個（第一個案例 4–6 個）
DRY = TestItem(
    "dry", "乾燥時間（Dry Time）",
    "一小張紙（黃色底材＝牛皮紙 kraft paper，白色底材＝銅板紙 copper paper）放在掃描機上掃的：上面有幾個「擦拭圖形」"
    "（QR code＋實心區塊＋一維條碼，高度約半吋，沒有 ABC），位置不整齊、有正有倒；每個圖形旁邊手寫 B（Baseline，"
    "沒有擦拭的初始圖形）或秒數（3s、5s、10s…＝噴印後過幾秒擦拭）；擦拭時還沒乾的圖形會被抹開，拖出一片灰影；"
    "紙上另外手寫墨水名稱、卡匣型號、機型",
    (
        PLAIN,
        Check("有擦拭圖形 2 個以上（QR code＋實心區塊＋條碼、QR code 外側沒有 ABC、高度約半吋）",
              lambda f: f["strips"].get("wipe", 0) >= 2, 4, must=True),
        Check("沒有噴嘴測試圖形、圖文噴印、計數噴印",
              lambda f: f["strips"]["nozzle"] == 0 and f["strips"]["content"] == 0 and f["strips"]["count"] == 0, 2),
        NO_FORM_WORDS,
        Check(f"擦拭圖形不超過 {WIPE_MAX} 個（一張紙只測幾個秒數）", lambda f: f["strips"].get("wipe", 0) <= WIPE_MAX),
        Check("紙有底色（牛皮紙）", lambda f: True if f.get("wipe_kraft") else None, bonus=True),
        Check("有被抹開的圖形（還沒乾就擦拭）", lambda f: True if f.get("wipe_smeared") else None, bonus=True),
        Check("有倒著印的圖形（同一張紙上有正有倒）", lambda f: True if f.get("wipe_flipped") else None, bonus=True),
        Check("有手寫的標記（B、秒數、墨水名稱…）",
              lambda f: True if (f["hand"] or 0) >= MARK_INK else None, bonus=True),
    ),
    ("每個圖形旁邊手寫的標記：B＝Baseline（沒有擦拭），3s／5s／10s…＝噴印後過幾秒擦拭（倒著寫的轉 180° 再讀）",
     "紙的種類：黃色底材＝牛皮紙（kraft paper），白色底材＝銅板紙（copper paper）",
     "紙上手寫的墨水名稱、卡匣型號、機型",
     "每個圖形的方向（總覽圖上要是正的：QR code 在左邊）與切圖的範圍有沒有把抹開的灰影框進去"),
    "Working Frequency 的圖形尾端也是 QR code＋實心區塊＋條碼：一般的圖形 QR code 前面有 ABC；一吋速度噴印沒有 ABC、"
    "但高度是一吋，而且一頁 7–10 條排成一直行、旁邊寫的是頻率與等級。擦拭圖形是半吋高、一張紙只有幾個、旁邊寫的是 B 與秒數。",
    "「Dry Time｜<機型>」一張表：牛皮紙與銅板紙各一欄，由 Baseline 開始依秒數由上往下；最大的秒數全部的圖都放，前面的秒數各取一個代表；乾燥時間＝紙本上最大的秒數（單位寫 sec）；結論表的 Dry Time 一種紙一列",
    "anser-report strips（擦拭圖形只有整條；看偵測圖確認每個都找到、方向是正的）→ 放大讀每個圖形旁的標記",
)
BY_KEY[DRY.key] = DRY
# 防水測試（Waterproof；使用者 2026-12-22 的說明）。第一個案例 8 頁（30h、1h、2h、4h、8h、24h，8h 與 24h 各多一張）：
# 每頁一條一吋的噴嘴測試圖形（X1 的窄圖形），浸過水、顏色很淡（實心區塊的亮度是紙的 0.63–0.81）——噴印條的偵測
# 只找到最深的那一張（30h）；每頁兩組 4 行的藍筆讀值（C／M／Y／K），一組約 0.9（浸水前）、一組約 0.4–0.6（浸水後）。
WATERPROOF = TestItem(
    "waterproof", "Waterproof（防水測試）",
    "空白紙（沒有表格）：一張紙一條噴嘴測試圖形（噴印後放在水中靜置一段時間、拿起烘乾，所以顏色變淡），"
    "角落手寫浸泡的時間（1h、2h、4h、8h、24h…），兩側各手寫一組 C／M／Y／K 讀值——數值高的一組是浸水前、"
    "低的一組是浸水後；第一個案例沒有寫墨水名稱、機型、參數、日期",
    (
        PLAIN,
        Check(f"有 {READING_LINES} 行一組的手寫讀值（C／M／Y／K）",
              lambda f: _none_if(f.get("hand_blocks4"), lambda: f["hand_blocks4"] >= 1), 4, must=True),
        Check("有實心區塊（噴嘴測試圖形；浸過水、顏色很淡的也算）", lambda f: f.get("solid_bands", 0) >= 1, 2, must=True),
        Check("讀值有兩組（浸水前、浸水後）", lambda f: _none_if(f.get("hand_blocks4"), lambda: f["hand_blocks4"] == 2), 3),
        Check("一張紙只有一條噴印", lambda f: f.get("solid_bands", 0) == 1 and f["strips"]["nozzle"] <= 1, 2),
        Check("沒有圖文噴印、計數噴印、擦拭圖形",
              lambda f: f["strips"]["content"] == 0 and f["strips"]["count"] == 0 and f["strips"].get("wipe", 0) == 0, 2),
        NO_FORM_WORDS,
        Check("噴印的顏色變淡了（浸過水）", lambda f: True if f.get("solid_faded") else None, bonus=True),
    ),
    ("角落手寫的浸泡時間（1h、2h、4h、8h、24h…；必有的時間點之外還有沒有別的，例如 30h）",
     "哪一組是浸水前、哪一組是浸水後：數值高的一組是浸水前——兩組的位置每一張不一定相同，逐張看數值，不要照位置",
     "兩組 C／M／Y／K 的每一個讀值（塗改過的放大看；讀不清楚的不要猜）",
     "同一個時間有沒有好幾張（取平均）；有沒有另外一張 Initial（還沒有泡水）的紙本",
     "紙上有沒有寫墨水名稱、機型、參數、日期、溫濕度（第一個案例都沒有寫：先問使用者）"),
    "和補充噴印很像（都是空白紙上的噴嘴測試圖形）：補充噴印旁邊寫的是機型、時間、re，附在 Decap／Resolution 表單後面；"
    "防水測試旁邊寫的是兩組 C／M／Y／K 讀值與浸泡時間，圖形浸過水、顏色變淡。只有一組讀值（沒有浸水前）的紙本還沒有收到過。"
    "只有水性的類型有防水測試：溶劑的類型遇到這種紙本會標「?」——先確認測試類型。"
    "紙本是橫著掃的時候要先轉正（rotate），不然量不到手寫字排成幾行。",
    "「Waterproof｜OD% 變化」一頁折線圖（X 軸 Initial、1H、2H、4H、8H、24H；Y 軸 OD%，Initial＝100%；一個機型一條線），"
    "不放數據的表格；結論表一列（24H 後的 OD%）",
    "紙本橫著掃的先 anser-report rotate 轉正 → 放大讀每一張的浸泡時間與兩組讀值（噴印條的偵測找不到顏色很淡的圖形，是正常的）",
)
BY_KEY[WATERPROOF.key] = WATERPROOF
# 使用者確認的分類（readings.yaml 的 pages）可以寫的值：測試項目，或 skip（不放進報告）
CONFIRMABLE = ("od", "decap", "shelf_life", "substrate", "wf", "dry", "cp", "waterproof", "skip")
# 工具判成這個、確認成那個也算一致：補充噴印歸到它補充的表單；空白頁＝不放進報告
COMPATIBLE = {"extra": ("od", "decap", "shelf_life"), "blank": ("skip",)}


def tests_for(test_type: Any = None) -> tuple[TestItem, ...]:
    """某個測試類型的條件表：這個類型有的測試項目，加上補充噴印與空白頁。

    ``test_type`` 是 :mod:`anser_report.testtypes` 的類型；None＝整張表。目前已定義的類型（溶劑半吋墨匣測試）
    用的就是這一張表；之後的類型紙本不一樣時（別的表單、別的噴印圖形），在這裡回傳它自己的條件表。
    """
    if test_type is None:
        return TESTS
    large = test_type.criteria.cp_text == "large"            # 一吋：連續噴印的取樣紙是大字的
    # 一吋：OD、Decap 的表單不同（Shelf life 用的也是 Decap 的表單）
    inch = {"od": OD_INCH, "decap": DECAP_INCH, "shelf_life": SHELF_INCH} if test_type.criteria.inch_forms else {}
    table = tuple(CP_LARGE if large and test.key == "cp" else inch.get(test.key, test)
                  for test in TESTS if test.key in test_type.keys or test.key in COMPATIBLE)
    if "dry" in test_type.keys:                              # 水性：乾燥時間（排在 Working Frequency 後面）
        at = next((i + 1 for i, test in enumerate(table) if test.key == "wf"), len(table))
        table = table[:at] + (DRY,) + table[at:]
    if "waterproof" in test_type.keys:                       # 水性：防水測試（排在連續噴印後面）
        at = next((i + 1 for i, test in enumerate(table) if test.key == "cp"), len(table))
        table = table[:at] + (WATERPROOF,) + table[at:]
    return table


def test_name(key: str | None) -> str:
    if key == "skip":
        return "不放進報告"
    return BY_KEY[key].name if key in BY_KEY else "？"


# ---------------------------------------------------------------- 判定
def evaluate(test: TestItem, features: dict[str, Any]) -> dict[str, Any]:
    """一個測試項目的條件逐條核對。回傳 ``{"key", "eligible", "score", "passed", "total", "checks"}``。"""
    got = total = 0
    eligible = True
    rows: list[list[Any]] = []
    for check in test.checks:
        value = check.test(features)
        if check.bonus and value is not True:
            continue
        rows.append([check.text, value, check.must])
        if value is None:
            continue
        total += check.weight
        if value:
            got += check.weight
        elif check.must:
            eligible = False
    passed = sum(1 for _, value, _ in rows if value)
    counted = sum(1 for _, value, _ in rows if value is not None)
    return {"key": test.key, "eligible": eligible, "score": round(got / total, 3) if total else 0.0,
            "passed": passed, "total": counted, "checks": rows}


def classify(features: dict[str, Any], tests: Sequence[TestItem] = TESTS) -> dict[str, Any]:
    """依條件表判定。回傳 ``{"test": 項目｜None, "sure", "score", "passed", "total", "checks", "candidates", "why"}``。

    ``test`` 為 None＝判不出來（標「?」）：``candidates`` 列出最接近的項目，``why`` 說明原因。
    ``tests`` 是這個測試類型的條件表（:func:`tests_for`）。
    """
    results = sorted((evaluate(test, features) for test in tests), key=lambda r: (-r["eligible"], -r["score"]))
    eligible = [r for r in results if r["eligible"]]
    candidates = [[r["key"], r["score"]] for r in (eligible or results)[:3]]
    out = {"test": None, "sure": False, "score": 0.0, "passed": 0, "total": 0, "checks": [],
           "candidates": candidates, "why": ""}
    if not features.get("strips_known", True):
        out["why"] = "還沒有偵測噴印圖形（先執行 anser-report strips）"
        return out
    if not eligible:
        best = results[0]
        failed = [text for text, value, must in best["checks"] if must and value is False]
        out.update(score=best["score"], passed=best["passed"], total=best["total"], checks=best["checks"])
        out["why"] = f"沒有一個項目的必要條件都成立（最接近 {BY_KEY[best['key']].name}：不符合「{'」「'.join(failed)}」）"
        return out
    best = eligible[0]
    out.update(score=best["score"], passed=best["passed"], total=best["total"], checks=best["checks"])
    second = eligible[1]["score"] if len(eligible) > 1 else 0.0
    if best["score"] < SURE_SCORE:
        failed = [text for text, value, _ in best["checks"] if value is False]
        out["why"] = (f"最接近 {BY_KEY[best['key']].name}，但符合的條件不夠（{best['score']:.0%}）："
                      f"不符合「{'」「'.join(failed)}」")
    elif best["score"] - second < SURE_MARGIN:
        names = "、".join(BY_KEY[r["key"]].name for r in eligible[:2])
        out["why"] = f"{names} 都說得通（分數 {best['score']:.0%}／{second:.0%}）：放大確認"
    else:
        out.update(test=best["key"], sure=True)
    return out


def classify_page(img: np.ndarray, dpi: float = 300.0, records: Sequence[dict[str, Any]] | None = None,
                  count_other: dict[str, int] | None = None, test_type: Any = None) -> dict[str, Any]:
    """量特徵並判定一頁。回傳 ``{"version", "type", "features", "result"}``（存進 job.json 的頁面紀錄）。

    ``test_type``（:mod:`anser_report.testtypes` 的類型）決定用哪一張條件表；紀錄裡記著類型的名稱，
    報告的測試類型改了，舊的判定就要重算。
    """
    features = page_features(img, dpi, records, count_other)
    return {"version": VERSION, "type": test_type.name if test_type else None, "features": features,
            "result": classify(features, tests_for(test_type))}


def consistent(auto: str | None, confirmed: str) -> bool | None:
    """工具的判定和確認的分類是否一致：True／False；工具判不出來（?）時為 None。"""
    if auto is None:
        return None
    return auto == confirmed or confirmed in COMPATIBLE.get(auto, ())


# ---------------------------------------------------------------- 輸出
def page_ranges(pages: Sequence[int]) -> str:
    """[1, 2, 3, 5] → "1–3、5"。"""
    out: list[str] = []
    pages = sorted(set(int(p) for p in pages))
    start = prev = None
    for page in pages + [None]:
        if start is None:
            start = prev = page
        elif page is not None and page == prev + 1:
            prev = page
        else:
            out.append(str(start) if start == prev else f"{start}–{prev}")
            start = prev = page
    return "、".join(out)


def describe(result: dict[str, Any]) -> str:
    """一頁的判定寫成一行。"""
    if result["test"]:
        extra = [text for text, value, _ in result["checks"] if value is False]
        tail = f"（不符合：{'；'.join(extra)}）" if extra else ""
        return f"{BY_KEY[result['test']].name}｜符合 {result['passed']}／{result['total']} 個條件{tail}"
    return f"？｜{result['why']}"


def rules_markdown() -> str:
    """條件表寫成 Markdown（``docs/classify.md`` 就是這個函式的輸出）。"""
    from .testtypes import DEFINED

    lines = [
        "# 測試項目的判定條件",
        "",
        "這份文件由 `anser-report classify --rules` 產生（條件定義在 `anser_report/classify.py` 的 `TESTS`），"
        "不要手改：改條件請改程式，再重新產生。",
        "",
        f"適用的測試類型：**{'、'.join(DEFINED)}**（各類型的測試項目、判斷標準與報告內容見 `docs/testtypes.md`）。"
        "每個類型只用它有的測試項目的條件（水性不測 Substrate；乾燥時間與防水測試只有水性有）。",
        "",
        "這張表是用溶劑半吋墨匣測試的紙本建立的；一吋墨匣的連續噴印（大字）、Resolution 與 Decap Time 用它們自己的條件"
        "（後面「一吋墨匣的類型」的四節，用第一個案例 DP-3K-2 的紙本建立：大字 24 頁、One Inch Resolution 3 頁、"
        "One Inch Decap Time 24 頁；一吋的 Shelf Life 還沒有收到過紙本，條件是比照半吋推定的）；水性墨匣的乾燥時間（Dry Time）用第一個案例 DP-3K-2 的 4 頁建立；防水測試是最後一節（用第一個案例的 8 頁建立）。",
        "",
        "## 怎麼判定",
        "",
        "1. `anser-report classify` 先量出每一頁的特徵：是印好的表單還是空白紙（表格線）、印著哪些字（標題、欄位名稱、"
        "ANSER 商標）、有哪種噴印圖形各幾條、手寫字寫在哪裡、紙張直放或橫放。",
        "2. 對照下面每個項目的條件：**必要條件**都成立的項目才是候選；候選裡符合的條件比重最高的就是判定結果"
        f"（條件後面的數字是比重）。比重不到 {SURE_SCORE:.0%}、或只比第二名高不到 {SURE_MARGIN:.0%} 時標「?」"
        "——寧可標「?」，不可判錯。",
        "3. 工具量不到的手寫內容列在「目視確認」：每一頁都要放大看過，確認後寫進 `readings.yaml` 的 `pages`，"
        "才會拿去做報告。工具的判定和確認的分類不一致時，`anser-report classify` 與 `compose` 都會停下來。",
        "",
        "## 先分紙本的種類",
        "",
        "| 紙本 | 再看 | 測試項目 |",
        "|---|---|---|",
        "| 印好的表單（有表格線、ANSER 商標） | 標題 Resolution（一吋的類型：One Inch Resolution） | Resolution／Optical Density |",
        "| | 標題 Decap Time（一吋的類型：One Inch Decap Time），Ink name 欄只寫墨水名稱 | Decap Time |",
        "| | 標題 Decap Time，Ink name 欄另外寫著 shelf life N／老化時間 | Shelf Life |",
        "| | 標題 Substrate（直式、沒有噴印） | Substrate |",
        "| 空白紙（沒有表格） | 圖文噴印（ABC＋QR code＋條碼） | Working Frequency |",
        "| | 計數噴印（半吋：同一個 8 位數號碼重複 4 行的小字；一吋：單行的大字） | Continuous Printing |",
        "| | 擦拭圖形（QR code＋實心區塊＋條碼、沒有 ABC、半吋高；小張的牛皮紙或銅板紙） | 乾燥時間（水性的類型） |",
        "| | 一條噴嘴測試圖形（浸過水、顏色變淡），兩側各手寫一組 C／M／Y／K 讀值、角落手寫浸泡時間 | 防水測試（水性的類型） |",
        "| | 噴嘴測試圖形（直線＋實心區塊＋格線），旁邊手寫機型、時間、re | 補充噴印（歸到它補充的表單） |",
        "| | 幾乎沒有內容 | 空白頁（不放進報告） |",
        "| 以上都不是 | — | 標「?」：可能是新的測試項目，先問使用者 |",
        "",
    ]
    for test in TESTS + (CP_LARGE, OD_INCH, DECAP_INCH, SHELF_INCH, DRY, WATERPROOF):
        if test is CP_LARGE:
            lines += ["一吋墨匣的類型（溶劑一吋、水性一吋）用下面四節取代上面的 Continuous Printing、"
                      "Resolution／Optical Density、Decap Time 與 Shelf Life：", ""]
        if test is DRY:
            lines += ["水性墨匣的類型（水性半吋、水性一吋）不測 Substrate，改測乾燥時間：", ""]
        if test is WATERPROOF:
            lines += ["水性墨匣的類型另外有防水測試（只有水性有——使用者 2026-12-22；用第一個案例的 8 頁建立）。"
                      "溶劑的類型遇到這種紙本會標「?」（先確認測試類型）：", ""]
        lines += [f"## {test.name}（`{test.key}`）", "", f"**紙本**：{test.paper}", "", "**工具自動量的條件**", ""]
        for check in test.checks:
            kind = "必要" if check.must else "加分（有才算）" if check.bonus else f"比重 {check.weight}"
            if check.must and check.weight > 1:
                kind += f"，比重 {check.weight}"
            lines.append(f"- {check.text}（{kind}）")
        lines += ["", "**目視確認**（工具量不到）", ""] + [f"- {item}" for item in test.eye]
        lines += ["", f"**容易混淆**：{test.confuse}", "", f"**報告上的呈現**：{test.report}", "",
                  f"**下一步**：{test.todo}", ""]
    return "\n".join(lines)


def render_sheets(items: Sequence[tuple[int, np.ndarray, dict[str, Any]]], out_dir: Path,
                  per_sheet: int = 20) -> list[Path]:
    """目視確認用的總覽圖：同一個判定結果的頁排在一起（``<項目>_N.png``）；表單另外輸出表頭的放大圖
    （``headers_N.png``：標題、Ink name、機型、日期、溫濕度都在最上面那一段）。"""
    from .overlay import contact_sheet

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.png"):
        old.unlink()
    groups: dict[str, list[tuple[np.ndarray, str]]] = {}
    headers: list[tuple[np.ndarray, str]] = []
    for index, img, result in items:
        key = result["test"] or "unknown"
        label = f"p{index}  {test_name(result['test'])}  {result['passed']}/{result['total']}"
        thumb = to_rgb(img)
        step = max(1, max(thumb.shape[:2]) // 900)
        groups.setdefault(key, []).append((thumb[::step, ::step], label))
        if key in ("od", "decap", "shelf_life", "substrate"):
            height = thumb.shape[0]
            headers.append((thumb[int(0.02 * height):int(0.25 * height)], label))
    paths: list[Path] = []
    for key, cells in groups.items():
        for n in range(0, len(cells), per_sheet):
            path = out_dir / f"{key}_{n // per_sheet + 1}.png"
            contact_sheet(cells[n:n + per_sheet], thumb=360, title=f"{test_name(None if key == 'unknown' else key)}").save(path)
            paths.append(path)
    for n in range(0, len(headers), 8):
        path = out_dir / f"headers_{n // 8 + 1}.png"
        contact_sheet(headers[n:n + 8], cols=2, thumb=1100, title="表單的表頭（放大確認標題、Ink name、機型、日期、溫濕度）").save(path)
        paths.append(path)
    return paths


__all__ = [
    "VERSION", "TESTS", "BY_KEY", "CP_LARGE", "DRY", "WATERPROOF", "CONFIRMABLE", "COMPATIBLE", "Check", "TestItem", "tests_for", "form_words", "learn_word",
    "black_mask", "find_rules", "match_words", "ink_name_lines", "hand_blocks", "solid_bands", "page_features", "evaluate", "classify",
    "classify_page", "consistent", "page_ranges", "describe", "rules_markdown", "render_sheets", "test_name",
]
