"""大字計數噴印（一吋墨匣的連續噴印）：單行、字體很大的 8 位數計數號碼。

使用者 2026-12-11：大字連續噴印的邏輯和小字一樣，改變的只有噴印的字體大小。和小字
（:mod:`anser_report.counts`——同一個號碼重複 4 行、噴印高度 0.5 吋）的差別只在紙本的樣子::

    00006143        ← 只有一行；一個字就是整個噴印高度（一吋墨匣＝1 吋），寬度隨取樣時紙張移動的快慢而變

第一個案例（24 頁、3 個噴印條件）看到的：

* 一張取樣紙通常 4 個圖形：上半張 2 個、紙倒過來再印下半張 2 個。
* **取樣紙上的圖形是鏡像**：紙張移動的方向和噴印機設定的相反時，印出來左右相反；紙倒過來印的另外半張，
  看起來就是上下相反。所以方向有四種：正的、轉 180°、上下鏡像、左右鏡像（紀錄的 ``flipped``＝要轉 180°、
  ``mirror``＝轉完之後還要上下翻面；兩個都有＝左右鏡像）。
* 手拿著紙去接，紙走歪了圖形就變成平行四邊形（基線斜、字還是直的），或是字變成斜體；走得慢字就被壓扁。
* 圖形會疊在一起、被紙邊切掉；兩個圖形可能接在同一列。
* 墨水用完（紙本寫「沒墨」）時只印出噴印高度的一部分、帶橫向的條紋——這正是要給人看的，
  所以殘缺的圖形也要列出來（``partial``），方框補到完整的噴印高度，報告上才看得出少印了多少。

做法：墨跡（排除藍筆、紅筆的手寫字）裡一個字是一個墨塊 → 高度是一個噴印高度的墨塊由左到右串成一行
→ 剛好 8 個字的是一個圖形（16 個字＝兩個圖形接在一起；超過的是疊圖；不到 8 個、貼著紙邊的是被切掉的）
→ 用大字的數字樣板四種方向各讀一次，決定方向與號碼。

讀出來的號碼只是輔助：和小字一樣，挑圖與寫進報告之前一定要看 ``work/strips/counts_pNNN.png`` 逐一核對。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np

from .counts import DIGITS, NEAR_Y, ORIENT_MARGIN, READ_MIN, CountPrint, _ink_of, _ncc, _warp, _zeros
from .imgio import read_image, to_gray, write_png

SWATH_LARGE = 1.0                   # 吋：噴印高度（一吋墨匣）＝一個字的高度
GLYPH_MIN, GLYPH_MAX = 0.84, 1.09   # 完整的字的高度範圍（以噴印高度為單位；實測 0.94–1.00，紙走歪時略高）
PART_MIN = 0.22                     # 殘缺（只印出一部分）的字最少要有這麼高；更矮的當成雜點
GLYPH_WIDE = 1.30                   # 一個墨塊比這寬（或比 GLYPH_MAX 高）：好幾個字疊在一起
CLOSE = 0.024                       # 把一個字裡的細縫（橫向的缺線）補起來的範圍（只往上下補）
CHAIN_GAP = (-0.25, 0.42)           # 同一個圖形裡相鄰兩個字的水平間隔（負值＝斜體字的方框互相重疊）
CHAIN_STEP = 0.05                   # 下一個字的左緣至少要比這個字的左緣靠右這麼多
CHAIN_Y = 0.13                      # 相鄰兩個字的上緣、下緣最多差這麼多（紙走歪時基線是斜的）
NARROW_L, WIDE_L = 3.6, 8.6         # 圖形的寬／高比：比 NARROW_L 小＝被壓扁，比 WIDE_L 大＝被拉長（實測 4.0–7.6）
EDGE = 0.10                         # 圖形離掃描範圍的邊緣這麼近：被紙邊切掉（掃描機會把最外圈約 2 mm 留白）
FOLLOW = 2.0                        # 分不出方向的圖形，跟上下相距這麼近以內、分得出方向的圖形同方向（同半張）
SLANT_MAX = 0.5                     # 斜體字的斜率搜尋範圍（dx/dy）
CELL_LH, CELL_LW = 40, 28           # 大字數字樣板的格子大小
LARGE_SURE = 0.80                   # 8 個字的樣板相似度都高於這個值、第二候選也不接近：號碼可信度高（仍要目視核對）
LARGE_MARGIN = 0.08                 # 第一候選至少要比第二候選像這麼多（大字只有一行，沒有別行可以互相核對）
PAD_L = 0.05                        # 切圖時四周留白（以噴印高度為單位）
_DATA = Path(__file__).parent / "data" / "count_digits_large.png"

# 方向：(flipped, mirror)。切圖時先轉正（flipped 再轉 180°），mirror 再上下翻面。
ORIENTS = ((False, False), (True, False), (False, True), (True, True))
ORIENT_NAMES = {(False, False): "正的", (True, False): "倒著印（已轉 180°）",
                (False, True): "上下鏡像（已翻正）", (True, True): "左右鏡像（已翻正）"}


# ---------------------------------------------------------------- 找圖形
def _close(ink: np.ndarray, unit: float) -> np.ndarray:
    """補起字裡橫向的缺線（噴嘴不出墨）。只往上下補：左右相鄰的字靠得很近，不能把它們連起來。"""
    k = max(3, int(round(CLOSE * unit)))
    return cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((k, 3), np.uint8))


def _glyph_blobs(ink: np.ndarray, unit: float) -> tuple[list[dict[str, int]], np.ndarray, int]:
    """一個字一個墨塊。回傳 (高度像一個字的墨塊, 標籤圖, 疊在一起的墨塊數)。"""
    closed = _close(ink, unit)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(closed, 8)
    blobs: list[dict[str, int]] = []
    stacked = 0
    for label in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[label])
        if h < PART_MIN * unit or area < 0.004 * unit * unit:
            continue
        if h > GLYPH_MAX * unit or w > GLYPH_WIDE * unit:
            # 比一個字高或寬：好幾個字疊在一起（表格線、整片的墨跡這類更大的東西不算）
            if h <= 3.0 * unit and w <= 12.0 * unit and area >= 0.05 * unit * unit:
                stacked += 1
            continue
        blobs.append({"x0": x, "y0": y, "x1": x + w, "y1": y + h, "w": w, "h": h, "label": label})
    return blobs, labels, stacked


def _chains(blobs: Sequence[dict[str, int]], unit: float) -> list[list[int]]:
    """把字由左到右串成一行一行：下一個字緊接在右邊，上下緣對得上。"""
    order = sorted(range(len(blobs)), key=lambda i: blobs[i]["x0"])
    follow: dict[int, int] = {}
    taken: set[int] = set()
    for i in order:
        a = blobs[i]
        best: tuple[int, int] | None = None
        for j in order:
            if j == i or j in taken:
                continue
            b = blobs[j]
            gap = b["x0"] - a["x1"]
            if not CHAIN_GAP[0] * unit <= gap <= CHAIN_GAP[1] * unit or b["x0"] <= a["x0"] + CHAIN_STEP * unit:
                continue
            if abs(b["y0"] - a["y0"]) > CHAIN_Y * unit or abs(b["y1"] - a["y1"]) > CHAIN_Y * unit:
                continue
            if best is None or gap < best[0]:
                best = (gap, j)
        if best is not None:
            follow[i] = best[1]
            taken.add(best[1])
    chains = []
    for head in order:
        if head in taken:
            continue
        chain, i = [head], head
        while i in follow:
            i = follow[i]
            chain.append(i)
        chains.append(chain)
    return chains


def _fading_side(small: np.ndarray, x0: int, x1: int, y0: int, y1: int, unit: float) -> str | None:
    """殘缺的圖形少印的是上面還是下面：沒印出來的那一邊通常還留著幾條橫向的細線。

    只看「少印的那一段」可能在的範圍（一個噴印高度減掉印出來的高度）：再遠的細線是隔壁圖形的。"""
    reach = max(int(0.1 * unit), int(unit) - (y1 - y0))
    above = small[max(0, y0 - reach):y0, x0:x1]
    below = small[y1:y1 + reach, x0:x1]
    need = 0.02 * (x1 - x0)
    up = int((above.sum(axis=1) >= need).sum()) if above.size else 0
    down = int((below.sum(axis=1) >= need).sum()) if below.size else 0
    if up >= 2 and up > 2 * down:
        return "top"
    if down >= 2 and down > 2 * up:
        return "bottom"
    return None


def _edge_distance(width: int, height: int, deskew: float):
    """回傳一個函式：頁面上的一點離「掃描機掃到的範圍」的邊緣有多遠（像素）。

    讀入時校正過歪斜的頁，畫布比原來的掃描圖大、四個角是補上去的——紙邊不在影像的邊緣，
    而在轉了 ``deskew`` 度的那個長方形上（大字的取樣紙常被誤判成歪的：圖形的基線本來就是斜的）。
    """
    if abs(deskew) < 1e-6:
        return lambda x, y: min(x, y, width - x, height - y)
    rad = np.radians(abs(deskew))
    c, s = float(np.cos(rad)), float(np.sin(rad))
    w = (width * c - height * s) / (c * c - s * s)           # 校正之前的大小（rotate_image 的反算）
    h = (height * c - width * s) / (c * c - s * s)
    forward = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), float(deskew), 1.0)
    forward[0, 2] += width / 2.0 - w / 2.0
    forward[1, 2] += height / 2.0 - h / 2.0
    inverse = cv2.invertAffineTransform(forward)

    def distance(x: float, y: float) -> float:
        ox = inverse[0, 0] * x + inverse[0, 1] * y + inverse[0, 2]
        oy = inverse[1, 0] * x + inverse[1, 1] * y + inverse[1, 2]
        return float(min(ox, oy, w - ox, h - oy))

    return distance


def find_large_counts(img: np.ndarray, dpi: float = 300.0, read: bool = True, deskew: float = 0.0
                      ) -> tuple[list[CountPrint], dict[str, int]]:
    """找出頁面上的大字計數噴印。回傳 (圖形清單, 其他墨塊的統計)。

    清單列出：完整的（8 個字，``normal``／``narrow``／``wide``）、被紙邊切掉的（``cut``）、
    只印出噴印高度一部分的（``partial``——墨水用完或噴嘴不出墨），由上到下、由左到右排序。
    疊在一起的（``stacked``）、字數不對的（``broken``——字黏在一起或缺字）不列入，只在統計裡計數。
    ``deskew``：這一頁讀入時校正歪斜的角度（頁面紀錄的 ``deskew``），用來找出真正的紙邊。
    """
    from .strips import colored_mask, ink_mask

    ink = ink_mask(img)
    colored = colored_mask(img, ink)
    if colored is not None:                                  # 藍筆、紅筆寫的字（表頭、沒墨／擦拭的標註）不算
        ink = ink & (1 - cv2.dilate(colored, np.ones((5, 5), np.uint8)))
    height, width = ink.shape
    unit = SWATH_LARGE * dpi
    blobs, labels, stacked = _glyph_blobs(ink, unit)
    other = {"bar": 0, "stacked": stacked, "smear": 0, "broken": 0}
    found: list[CountPrint] = []
    if not blobs:
        return found, other
    big = np.zeros(int(labels.max()) + 1, bool)
    big[[b["label"] for b in blobs]] = True
    edge = max(2, int(EDGE * unit))
    to_edge = _edge_distance(width, height, deskew)
    beside: list[CountPrint] = []                            # 貼著紙邊的圖形
    groups: list[list[int]] = []
    for chain in _chains(blobs, unit):
        groups += [chain[:DIGITS], chain[DIGITS:]] if len(chain) == 2 * DIGITS else [chain]   # 兩個圖形接在同一列
    # 殘缺的圖形少印的是哪一邊：看它上下有沒有殘留的細橫紋；看不出來的，照同一頁、上下相距很近的另一個殘缺圖形
    small = ((ink > 0) & ~big[labels]).astype(np.uint8)
    fades: dict[int, tuple[str | None, float]] = {}
    for number, group in enumerate(groups):
        members = [blobs[i] for i in group]
        if float(np.median([b["h"] for b in members])) < GLYPH_MIN * unit:
            x0, x1 = min(b["x0"] for b in members), max(b["x1"] for b in members)
            y0, y1 = min(b["y0"] for b in members), max(b["y1"] for b in members)
            fades[number] = (_fading_side(small, x0, x1, y0, y1, unit), (y0 + y1) / 2.0)
    known = [(side, cy) for side, cy in fades.values() if side]
    for number, (side, cy) in list(fades.items()):
        if side is None and known:
            near = min(known, key=lambda k: abs(k[1] - cy))
            if abs(near[1] - cy) <= FOLLOW * unit:
                fades[number] = (near[0], cy)
    for number, group in enumerate(groups):
        members = [blobs[i] for i in group]
        x0, x1 = min(b["x0"] for b in members), max(b["x1"] for b in members)
        y0, y1 = min(b["y0"] for b in members), max(b["y1"] for b in members)
        tall = float(np.median([b["h"] for b in members]))
        partial = tall < GLYPH_MIN * unit
        first, last = members[0], members[-1]
        at_edge = min(to_edge(first["x0"], (first["y0"] + first["y1"]) / 2.0),
                      to_edge(last["x1"], (last["y0"] + last["y1"]) / 2.0),
                      to_edge((x0 + x1) / 2.0, y0), to_edge((x0 + x1) / 2.0, y1)) <= edge
        if len(group) > DIGITS:
            other["stacked"] += 1                        # 兩個圖形疊在一起、字串成一長串
            continue
        if len(group) < DIGITS and not (at_edge and len(group) >= 3):
            if len(group) >= 3:
                other["broken"] += 1
            continue
        # 基線的傾斜：各個字中心連成的直線
        xs = np.array([(b["x0"] + b["x1"]) / 2.0 for b in members])
        ys = np.array([(b["y0"] + b["y1"]) / 2.0 for b in members])
        slope = float(np.polyfit(xs, ys, 1)[0]) if len(members) >= 3 else 0.0
        angle = round(float(np.degrees(np.arctan(slope))), 1)
        ids = np.zeros(int(labels.max()) + 1, bool)
        ids[[b["label"] for b in members]] = True
        own = (ids[labels[y0:y1, x0:x1]] & (ink[y0:y1, x0:x1] > 0)).astype(np.uint8)
        bw, bh = x1 - x0, y1 - y0
        side = int(np.hypot(bw, bh)) + 8
        local = (bw / 2.0, bh / 2.0)
        level = _warp(own, local, angle, (side, side))
        cols, rows = np.flatnonzero(level.any(axis=0)), np.flatnonzero(level.any(axis=1))
        if cols.size == 0 or rows.size == 0:
            continue
        lx0, lx1, top, bottom = int(cols[0]), int(cols[-1]) + 1, int(rows[0]), int(rows[-1]) + 1
        notes: list[str] = []
        if partial:
            # 補到完整的噴印高度：少印的那一邊留白，報告上才看得出只印出多少
            fading = fades[number][0]
            full = int(round(unit))
            if fading == "top":
                top = bottom - full
            elif fading == "bottom":
                bottom = top + full
            notes.append("只印出噴印高度的一部分（墨水用完或噴嘴不出墨）"
                         + ("：方框已補到完整的噴印高度" if fading else "：看不出少印的是哪一邊，方框只框住印出來的部分")
                         + "；號碼請放大目視")
        back = cv2.getRotationMatrix2D((side / 2.0, side / 2.0), -angle, 1.0)
        lx, ly = (lx0 + lx1) / 2.0, (top + bottom) / 2.0
        cx = back[0, 0] * lx + back[0, 1] * ly + back[0, 2] + x0 + local[0] - side / 2.0
        cy = back[1, 0] * lx + back[1, 1] * ly + back[1, 2] + y0 + local[1] - side / 2.0
        w, h = lx1 - lx0, bottom - top
        aspect = w / float(max(1, h))
        shape = "normal" if NARROW_L <= aspect <= WIDE_L else "narrow" if aspect < NARROW_L else "wide"
        item = CountPrint(center=(float(cx), float(cy)), angle=float(angle), w=int(w), h=int(h), shape=shape,
                          fill=round(float(level[top:bottom, lx0:lx1].mean()) if top >= 0 else 0.0, 3),
                          text="large", notes=notes)
        if partial:
            item.shape = "partial"
        elif len(group) < DIGITS:
            item.shape = "cut"
            item.notes.append("圖形超出紙張邊緣，不完整")
        elif at_edge:
            beside.append(item)
        found.append(item)
    if read:
        _read_all_large(found, to_gray(img), unit)
        # 8 個字都在、但貼著紙邊的：最外面的字可能被切掉一點。讀得很有把握的就是完整的；讀不清楚的當成被切掉
        for item in beside:
            if not item.sure:
                item.shape, item.number = "cut", None
                item.notes[:] = ["圖形貼著紙邊、工具讀不清楚：可能被紙邊切掉，請放大確認"]
    row = 0.6 * unit
    found.sort(key=lambda p: (round(p.center[1] / row), p.center[0]))
    return found, other


# ---------------------------------------------------------------- 讀號碼
@lru_cache(maxsize=1)
def large_templates() -> np.ndarray:
    """大字 0–9 的數字樣板，形狀 (10, CELL_LH, CELL_LW)，墨跡為正值。

    樣板是 ANSER 噴印機大字計數號碼的字型（第一個案例目視核對過的圖形平均而來：每個字切到自己的邊界、
    縮放成固定大小的格子），存成一張 10 格的灰階圖。
    """
    strip = read_image(_DATA)
    if strip.ndim == 3:
        strip = strip[..., 0]
    if strip.shape != (CELL_LH, CELL_LW * 10):
        raise ValueError(f"大字數字樣板的大小不對：{strip.shape}（應為 {(CELL_LH, CELL_LW * 10)}）")
    return np.stack([255.0 - strip[:, d * CELL_LW:(d + 1) * CELL_LW].astype(np.float32) for d in range(10)])


def _shear(img: np.ndarray, slant: float, border: Any = 0, interpolation: int = cv2.INTER_NEAREST) -> np.ndarray:
    """把斜體字拉直：每一橫列依離中線的距離左右平移（``slant``＝dx/dy）。"""
    h, w = img.shape[:2]
    matrix = np.float32([[1.0, slant, -slant * h / 2.0], [0.0, 1.0, 0.0]])
    return cv2.warpAffine(img, matrix, (w, h), flags=interpolation, borderMode=cv2.BORDER_CONSTANT,
                          borderValue=border)


def _slant_of(ink: np.ndarray) -> float:
    """字的斜率：找出讓直向投影最銳利（直的筆畫對得最齊）的斜率。"""
    def sharp(slant: float) -> float:
        cols = _shear(ink, slant).sum(axis=0).astype(np.float64)
        return float(((cols[1:] - cols[:-1]) ** 2).sum())

    best = max(np.arange(-SLANT_MAX, SLANT_MAX + 0.001, 0.05), key=sharp)
    best = max(np.arange(best - 0.04, best + 0.041, 0.01), key=sharp)
    return round(float(best), 2)


def large_cells(gray: np.ndarray) -> list[np.ndarray] | None:
    """轉正後的圖形裡的 8 個字，各自切到自己的邊界、縮放成固定大小的格子（由左到右）；切不出 8 個字回傳 None。

    斜體字先拉直（紙斜著走時字會變斜）；字被壓扁或拉長沒有關係——每個字都縮放成一樣大的格子。
    """
    if gray.ndim == 3:
        gray = to_gray(gray)
    ink = _ink_of(gray)
    if ink is None:
        return None
    margin = int(SLANT_MAX * gray.shape[0] / 2.0) + 2
    paper = float(np.percentile(gray, 97))
    gray = cv2.copyMakeBorder(gray, 0, 0, margin, margin, cv2.BORDER_CONSTANT, value=int(round(paper)))
    ink = cv2.copyMakeBorder(ink, 0, 0, margin, margin, cv2.BORDER_CONSTANT, value=0)
    slant = _slant_of(ink)
    if slant:
        gray = _shear(gray, slant, border=int(round(paper)), interpolation=cv2.INTER_LINEAR)
        ink = _shear(ink, slant)
    rows = np.flatnonzero(ink.any(axis=1))
    if rows.size == 0:
        return None
    tall = int(rows[-1]) + 1 - int(rows[0])
    closed = _close(ink, tall)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(closed, 8)
    glyphs = sorted((int(stats[n, 0]), n) for n in range(1, count) if stats[n, 3] >= 0.6 * tall)
    if len(glyphs) != DIGITS:
        return None
    dark = np.clip(paper - gray.astype(np.float32), 0, None)
    cells = []
    for _, n in glyphs:
        x, y, w, h = (int(v) for v in stats[n, :4])
        mine = cv2.dilate((labels[y:y + h, x:x + w] == n).astype(np.uint8), np.ones((3, 3), np.uint8))
        cells.append(cv2.resize(dark[y:y + h, x:x + w] * mine, (CELL_LW, CELL_LH), interpolation=cv2.INTER_AREA))
    return cells


def _turned(cells: Sequence[np.ndarray], orient: tuple[bool, bool]) -> list[np.ndarray]:
    """掃描圖上由左到右的 8 個字，照 ``orient``（flipped, mirror）翻成正的之後由左到右的樣子。"""
    flipped, mirror = orient
    if flipped and mirror:                                   # 左右鏡像
        return [cell[:, ::-1] for cell in reversed(cells)]
    if flipped:                                              # 轉 180°
        return [cell[::-1, ::-1] for cell in reversed(cells)]
    if mirror:                                               # 上下鏡像
        return [cell[::-1] for cell in cells]
    return list(cells)


def read_large(cells: Sequence[np.ndarray], templates: np.ndarray | None = None
               ) -> tuple[str | None, float, float]:
    """讀 8 個字的號碼。回傳 (號碼, 樣板相似度, 把握度)。

    相似度是 8 個字裡最不像的那一個；把握度 1.0 表示每一個字的第二候選都明顯比較不像（否則 0.75）。
    """
    templates = large_templates() if templates is None else templates
    digits, weakest, sure = [], 1.0, 1.0
    for cell in cells:
        scores = [_ncc(cell, templates[d]) for d in range(10)]
        digit = int(np.argmax(scores))
        runner = float(np.partition(scores, -2)[-2])
        digits.append(digit)
        weakest = min(weakest, float(scores[digit]))
        if float(scores[digit]) - runner < LARGE_MARGIN:
            sure = min(sure, 0.75)
    return "".join(str(d) for d in digits), weakest, sure


def _set_orient(item: CountPrint, orient: tuple[bool, bool]) -> None:
    flipped, mirror = orient
    if flipped != item.flipped:
        item.flipped = flipped
        item.angle = round(item.angle + (180.0 if flipped else -180.0), 1)
    item.mirror = mirror


def _read_all_large(items: Sequence[CountPrint], gray: np.ndarray, unit: float) -> None:
    """讀每個圖形的號碼，並決定它的方向（四種：正的、轉 180°、上下鏡像、左右鏡像）。

    四種方向各讀一次。有一個方向明顯比其他三個像數字的圖形，自己就分得出方向。其餘的分不出來：
    讀不出號碼的（殘缺、被切掉、字黏在一起），以及只由 0、3、8 這類翻面後還是數字的字組成的——
    同一次取樣的兩個圖形方向一樣、又印在一起，所以跟上下相距很近、分得出方向的圖形同方向；
    附近沒有的話看整頁：紙通常是印完半張、倒過來再印另外半張，所以離得遠的圖形和它相差 180°、鏡像與否相同
    （這是推定，圖形的說明會註明）。整頁都分不出來時，取前面的 0 比較多的方向。
    """
    pad = max(4, int(0.04 * unit))
    readings: list[dict[tuple[bool, bool], tuple[str | None, float, float]] | None] = []
    for item in items:
        cells = None
        if item.shape not in ("partial", "cut"):
            border: Any = 255
            patch = _warp(gray, item.center, item.angle, (item.w + 2 * pad, item.h + 2 * pad), border=border,
                          interpolation=cv2.INTER_CUBIC)
            cells = large_cells(patch)
        readings.append({orient: read_large(_turned(cells, orient)) for orient in ORIENTS} if cells else None)

    def rank(results: dict[tuple[bool, bool], tuple[str | None, float, float]], orient: tuple[bool, bool]
             ) -> tuple[float, int, float]:
        number, score, _ = results[orient]
        return (round(score / 0.06), _zeros(number), score)

    clear = []
    for item, results in zip(items, readings):
        if results is None:
            clear.append(False)
            continue
        best = max(ORIENTS, key=lambda orient: rank(results, orient))
        own = results[best][1] >= READ_MIN and all(results[best][1] - results[orient][1] >= ORIENT_MARGIN
                                                    for orient in ORIENTS if orient != best)
        _set_orient(item, best)
        clear.append(own)
    anchors = [item for item, own in zip(items, clear) if own]
    for item, results, own in zip(items, readings, clear):
        if own or not anchors:
            continue
        near = min(anchors, key=lambda a: (a.center[0] - item.center[0]) ** 2
                   + (NEAR_Y * (a.center[1] - item.center[1])) ** 2)
        if abs(near.center[1] - item.center[1]) <= FOLLOW * unit:
            orient = (near.flipped, near.mirror)
        else:                                                # 另外半張：紙倒過來印的
            orient = (not near.flipped, near.mirror)
            item.notes.append("方向是依另外半張的圖形推定的（紙倒過來印）：看總覽圖確認是正的")
        _set_orient(item, orient)
    for item, results in zip(items, readings):
        if results is None:
            item.number, item.score, item.agree = None, 0.0, 0.0
            if item.shape not in ("partial", "cut"):
                item.notes.append("工具讀不出號碼（字黏在一起、太淡或不完整）：請放大目視")
            continue
        number, score, agree = results[(item.flipped, item.mirror)]
        item.score, item.agree = round(score, 3), round(agree, 2)
        item.number = number if score >= READ_MIN else None
        if item.number is None:
            item.notes.append("工具讀不出號碼（字黏在一起、太淡或不完整）：請放大目視")
        elif not item.sure:
            item.notes.append("工具讀到的號碼把握度不高：請放大目視核對")


def large_image(img: np.ndarray, item: CountPrint, pad: int = 8) -> np.ndarray:
    """切出翻正後的圖形（四周留 ``pad`` 像素）。"""
    border: Any = (255, 255, 255) if img.ndim == 3 else 255
    out = _warp(img, item.center, item.angle, (item.w + 2 * pad, item.h + 2 * pad), border=border,
                interpolation=cv2.INTER_CUBIC)
    return np.ascontiguousarray(out[::-1]) if item.mirror else out


# ---------------------------------------------------------------- 樣板
def learn_large_digits(samples: Sequence[tuple[np.ndarray, str]]) -> np.ndarray:
    """由目視核對過的圖形做出大字的數字樣板。

    ``samples``：``[(翻正後的圖形影像, 號碼), …]``——影像要是正的（不是鏡像、不是倒的）、8 個字都完整。
    回傳 (10, CELL_LH, CELL_LW)；有哪個數字沒有出現過會報錯。收到新的字型時用這個函式重做樣板，
    再用 :func:`save_large_templates` 存檔。
    """
    piles: list[list[np.ndarray]] = [[] for _ in range(10)]
    for image, number in samples:
        cells = large_cells(image)
        if cells is None or len(number) != DIGITS:
            raise ValueError(f"切不出 8 個字：{number}")
        for cell, digit in zip(cells, number):
            top = float(cell.max())
            if top > 0:
                piles[int(digit)].append(cell / top)
    missing = [str(d) for d, pile in enumerate(piles) if not pile]
    if missing:
        raise ValueError("樣本裡沒有這些數字：" + "、".join(missing))
    return np.stack([np.mean(pile, axis=0) for pile in piles]).astype(np.float32)


def save_large_templates(templates: np.ndarray, path: Path | None = None) -> Path:
    """把樣板存成一張 10 格的灰階圖（白底黑字）。"""
    path = Path(path) if path is not None else _DATA
    strip = np.concatenate([255.0 - 255.0 * np.clip(t / max(1e-6, float(t.max())), 0, 1) for t in templates], axis=1)
    write_png(path, np.clip(strip, 0, 255).astype(np.uint8))
    large_templates.cache_clear()
    return path
