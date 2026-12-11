"""乾燥時間（Dry Time）測試的「擦拭圖形」：偵測、判斷方向、決定切圖的範圍。

紙本（使用者 2026-12-11 的說明）：水性墨水噴印在牛皮紙（kraft paper，黃色底材）與銅板紙（copper paper，白色底材）上，
噴印後過 n 秒用手擦拭——旁邊手寫「B」的是 Baseline（沒有擦拭的初始圖形），寫「3s、5s、10s…」的是噴印後過 n 秒
擦拭的樣子。墨水還沒乾的會被抹開，拖出一片灰影。

圖形（第一個案例 DP-3K-2，X1）：**QR code → 實心區塊 → 一維條碼**，高度約半吋，沒有 ABC；
和 Working Frequency 的圖文噴印不同的地方：沒有文字（比較短）、同一張紙上有正有倒、位置不整齊、
被擦過的會糊掉、紙可能是有底色的牛皮紙。所以另外找，不沿用圖文噴印的做法：

1. 墨跡＝比「紙的底色」明顯深、而且不帶色的像素（牛皮紙的底色是局部估出來的；藍筆的手寫字帶色，不算）。
2. 橫向連成一塊，去掉細的筆畫 → 一塊就是一個圖形的本體（高度約半吋、長度是高度的 3–6.5 倍）。
3. 兩端各看一次是不是「QR code 緊接著實心區塊」：左端是＝正的，右端是＝倒的（切圖時轉 180°）；
   兩端都不是、或兩端都是＝不是擦拭圖形（寧可不認，不可認錯）。
4. 切圖的範圍＝本體再加上被抹開的灰影（沿著同一條水平帶往兩邊找淡的墨跡），上下左右各留一點邊；
   每個圖形的高度一樣，長度依灰影的長短而定——報告上用同一個比例顯示，抹開多長看得出來。

回傳的方框都是「以圖形中心為軸轉正之後」的座標（和計數噴印的紀錄相同的做法）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

import cv2
import numpy as np

from .geometry import Box
from .imgio import to_gray

HEIGHT = (0.36, 0.72)       # 圖形的高度（吋）：第一個案例 0.48–0.50 吋；一吋速度噴印是 1 吋，不算
LENGTH = (3.2, 6.0)         # 本體連同緊貼著的深色灰影，長度是高度的幾倍（沒擦過的本體約 4.3 倍）
DARK = 0.38                 # 比紙的底色深這個比例以上＝墨跡
DARK_MIN = 55               # ……而且至少深這麼多（灰階）
FAINT = 0.12                # 比底色深這個比例以上＝被抹開的灰影（淡）；牛皮紙的紋路約 5%，不算
FAINT_MIN = 22
NEUTRAL = 46                # 三個色版相差在這以內＝不帶色（黑墨）；藍筆、紅筆的字不算
PEN = 22                    # 藍色比紅色多這麼多＝藍筆寫的字（手寫的標記），不算灰影
QR_FILL = (0.30, 0.90)      # QR code 那一段的墨跡比例（被擦過的會深一些）
QR_AT = (0.62, 1.10)        # 實心區塊離 QR code 那一端多遠（以高度為單位）：第一個案例 0.77–0.81
SOLID_FILL = 0.90           # 實心區塊每一直行的墨跡比例（相對於圖形的高度）
SOLID_WIDTH = 0.45          # 實心區塊至少這麼寬（以高度為單位）
SKEW = 0.12                 # 條碼那一段上緣與下緣的墨跡比例至少差這麼多（條碼下面是一行數字，墨跡少）
TEXT_REACH = 1.3            # QR code 外側這麼長的範圍（以高度為單位）裡……
TEXT_FILL = 0.08            # ……深色墨跡超過這個比例＝外側還有文字（Working Frequency 的圖文噴印），不是擦拭圖形
MARGIN = 0.22               # 切圖時上下左右留的邊（以圖形高度為單位）
SMEAR_GAP = 0.30            # 灰影中間的空隙不超過這個寬度（以高度為單位）；再遠的墨跡是手寫的標記
SMEAR_MAX = 3.2             # 灰影最多往外延伸這麼長（以高度為單位）
SMEARED = 0.18              # 抹開這麼長（以高度為單位）以上＝看得出被抹開
BLURRED = 0.12              # 條碼的空隙變灰這個比例以上＝略為模糊（第一個案例：清楚的 0.00–0.06，10s 的 0.16–0.19，
                            # 3s、5s 的 0.58–0.63）
BAR_BAND = (1.75, 0.05, 0.08, 0.62)   # 量模糊的範圍：條碼那一段（離 QR code 那一端幾個高度起、離末端幾個高度止）、
                                      # 由上緣算起的高度範圍（下面那一行數字不看）
CLEAN_TAIL = 4.45           # 沒被抹開的圖形大約這麼長（以高度為單位；第一個案例 4.33–4.38）；一頁只有一個圖形時用
KRAFT = 28                  # 紙的底色三個色版相差超過這個數＝有底色的紙（牛皮紙）


@dataclass
class Wipe:
    """一個擦拭圖形。方框是以 ``center`` 為軸、轉 ``angle`` 度轉正之後的座標。"""

    core: Box                               # 圖形本體（QR code 到條碼的末端，含緊貼著的深色灰影）
    full: Box                               # 切圖的範圍（本體＋灰影＋留邊）
    center: tuple[float, float]
    angle: float = 0.0                      # 轉正要轉的角度（倒著印的含 180°）
    flipped: bool = False                   # 倒著印（QR code 在右邊）
    smear: float = 0.0                      # 被抹開多長（以高度為單位）
    blur: float = 0.0                       # 條碼的空隙變灰的程度（0＝黑白分明，1＝空隙和線條一樣黑）
    paper: str = "white"                    # 紙的底色：white（白紙）／kraft（有底色的紙）
    tail: float = 0.0                       # 整個圖形連同灰影有多長（以高度為單位）
    notes: list[str] = field(default_factory=list)

    @property
    def height(self) -> int:
        return self.core.h

    @property
    def smeared(self) -> bool:
        return self.smear >= SMEARED


def _odd(value: float) -> int:
    return max(3, int(value) | 1)


def paper_level(gray: np.ndarray, dpi: float) -> np.ndarray:
    """每個位置的「紙的底色」亮度：把比 0.8 吋小的深色東西（圖形、字）填掉之後的亮度。"""
    scale = 0.2
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    size = _odd(0.8 * dpi * scale)
    closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
    closed = cv2.blur(closed, (size, size))
    return cv2.resize(closed, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)


def masks(img: np.ndarray, dpi: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """回傳 (深色的黑墨 0/1, 藍筆的字 0/1, 紙的底色亮度)。"""
    gray = to_gray(img)
    level = paper_level(gray, dpi).astype(np.float32)
    depth = level - gray.astype(np.float32)
    if img.ndim == 3:
        spread = img.max(axis=2).astype(np.int16) - img.min(axis=2).astype(np.int16)
        # 紙本身帶色（牛皮紙）時，黑墨蓋住的地方還是中性的；藍筆的字則比紙更帶色
        neutral = spread <= NEUTRAL
        pen = (img[:, :, 2].astype(np.int16) - img[:, :, 0].astype(np.int16)) >= PEN
    else:
        neutral = np.ones(gray.shape, bool)
        pen = np.zeros(gray.shape, bool)
    dark = (depth >= np.maximum(DARK * level, DARK_MIN)) & neutral
    return dark.astype(np.uint8), pen.astype(np.uint8), level


def _fill(mask: np.ndarray, box: Box) -> np.ndarray:
    """方框裡每一直行的墨跡比例。"""
    part = mask[box.y0:box.y1, box.x0:box.x1]
    return part.mean(axis=0) if part.size else np.zeros(0)


def _runs(flags: np.ndarray, gap: int = 3) -> list[tuple[int, int]]:
    """連續為真的區段 [(開始, 結束)]；中間不超過 ``gap`` 的空隙併在一起。"""
    padded = np.concatenate(([0], flags.astype(np.int8), [0]))
    edges = np.flatnonzero(np.diff(padded))
    runs = [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]
    merged: list[tuple[int, int]] = []
    for a, b in runs:
        if merged and a - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def _orientation(part: np.ndarray) -> tuple[bool, tuple[int, int], int] | None:
    """看一塊墨跡是不是擦拭圖形。是的話回傳 (倒著印, 實心區塊的左右位置, 圖形的高度)；不是回傳 None。

    ``part`` 是這一塊的深色墨跡（0/1）。條件：
    一端是 QR code（約一個高度寬、墨跡有黑有白），緊接著實心區塊；另一端是條碼——條碼的一側有一行數字，
    所以那一段的上緣與下緣墨跡比例差很多（正的：數字在下面；倒的：數字在上面）。兩種方向只能有一種說得通。
    """
    rows_n, cols_n = part.shape
    counts = part.sum(axis=0).astype(np.float32)
    h = float(np.percentile(counts, 95))                     # 圖形的高度（實心區塊那幾直行的墨跡數）
    if h < 8:
        return None
    fill = np.clip(counts / h, 0.0, 1.0)
    solids = [(a, b) for a, b in _runs(fill >= SOLID_FILL) if b - a >= SOLID_WIDTH * h]
    if not solids:
        return None
    # 實心區塊那幾直行的上下緣：條碼那一段的上緣帶、下緣帶以它為準
    answers = []
    for flipped in (False, True):
        a, b = solids[-1] if flipped else solids[0]
        near = cols_n - b if flipped else a                  # 實心區塊離 QR code 那一端多遠
        if not (QR_AT[0] * h <= near <= QR_AT[1] * h):
            continue
        qr = fill[b + int(0.06 * h):cols_n - int(0.06 * h)] if flipped else fill[int(0.06 * h):a - int(0.06 * h)]
        if qr.size == 0 or not (QR_FILL[0] <= float(qr.mean()) <= QR_FILL[1]):
            continue
        bars = part[:, :a] if flipped else part[:, b:]       # 條碼那一段
        if bars.shape[1] < 1.4 * h:
            continue
        block = part[:, a:b]
        ink_rows = np.flatnonzero(block.mean(axis=1) >= 0.5)
        if ink_rows.size == 0:
            continue
        top, bottom = int(ink_rows[0]), int(ink_rows[-1]) + 1
        band = max(2, int(0.15 * (bottom - top)))
        upper = float(bars[top:top + band].mean())
        lower = float(bars[bottom - band:bottom].mean())
        skew = lower - upper if flipped else upper - lower   # 數字那一側的墨跡比較少
        if skew >= SKEW:
            answers.append((flipped, (a, b), int(round(h))))
    return answers[0] if len(answers) == 1 else None


def _edge(mask: np.ndarray, x0: int, x1: int, y0: int, y1: int, top: bool) -> float | None:
    """方框裡這幾直行的上緣（或下緣）位置的中位數。"""
    part = mask[y0:y1, x0:x1]
    if part.size == 0:
        return None
    has = part.any(axis=0)
    if has.sum() < max(3, 0.5 * part.shape[1]):
        return None
    rows = np.argmax(part, axis=0) if top else part.shape[0] - 1 - np.argmax(part[::-1], axis=0)
    return float(np.median(rows[has])) + y0


def _tilt(dark: np.ndarray, box: Box, flipped: bool, solid: tuple[int, int], h: int) -> float:
    """圖形的傾斜角（度，正值＝右端較低）：用 QR code 外側的定位方塊與實心區塊的上下緣量。"""
    pad = max(2, int(0.2 * h))
    y0, y1 = max(0, box.y0 - pad), min(dark.shape[0], box.y1 + pad)
    inset = int(0.12 * (solid[1] - solid[0]))
    far = (box.x0 + solid[0] + inset, box.x0 + solid[1] - inset)
    if flipped:
        near = (box.x1 - int(0.24 * h), box.x1 - int(0.04 * h))
    else:
        near = (box.x0 + int(0.04 * h), box.x0 + int(0.24 * h))
    slopes = []
    for top in (True, False):
        a = _edge(dark, near[0], near[1], y0, y1, top)
        b = _edge(dark, far[0], far[1], y0, y1, top)
        if a is not None and b is not None:
            slopes.append((b - a) / (0.5 * (far[0] + far[1]) - 0.5 * (near[0] + near[1])))
    if not slopes:
        return 0.0
    angle = float(np.degrees(np.arctan(float(np.mean(slopes)))))
    return angle if abs(angle) <= 6.0 else 0.0


def _rotate(arr: np.ndarray, center: Sequence[float], angle: float, fill: int = 0, smooth: bool = False) -> np.ndarray:
    matrix = cv2.getRotationMatrix2D((float(center[0]), float(center[1])), float(angle), 1.0)
    return cv2.warpAffine(arr, matrix, (arr.shape[1], arr.shape[0]),
                          flags=cv2.INTER_LINEAR if smooth else cv2.INTER_NEAREST, borderValue=fill)


def _extent(gray: np.ndarray, pen: np.ndarray, y0: int, y1: int, start: int, step: int, gap: int, limit: int) -> int:
    """從 ``start`` 沿著水平帶往 ``step`` 的方向找被抹開的灰影延伸到哪裡（中間的空隙不超過 ``gap``）。

    每一直行拿它正上方、正下方的紙當底色來比（不用整頁估出來的底色：紙邊、牛皮紙和掃描機白底的交界會估不準）。
    藍筆的字不算；一兩條細的拖痕也不算（它常一路拖到手寫的標記）。
    """
    height, width = gray.shape
    h = y1 - y0
    above = (max(0, y0 - int(0.55 * h)), max(0, y0 - int(0.25 * h)))
    below = (min(height, y1 + int(0.25 * h)), min(height, y1 + int(0.55 * h)))
    need = max(3, int(0.10 * h))
    pos = last = start
    travelled = 0
    while 0 <= pos + step < width and travelled < limit:
        pos += step
        travelled += 1
        refs = np.concatenate((gray[above[0]:above[1], pos], gray[below[0]:below[1], pos]))
        paper = float(np.median(refs)) if refs.size else 255.0
        column = gray[y0:y1, pos].astype(np.float32)
        ink = (paper - column >= max(FAINT * paper, FAINT_MIN)) & ~pen[y0:y1, pos]
        if int(ink.sum()) >= need:
            last = pos
        elif abs(pos - last) > gap:
            break
    return last


def _blur(gray: np.ndarray, core: Box) -> float:
    """條碼有多模糊：條碼那一段「線條之間的空隙」比紙的底色暗了多少（0＝空隙是白的，越大越糊）。

    ``gray`` 是轉正之後的灰階（QR code 在左邊、條碼下面是一行數字）。空隙的亮度取這一段第 80 百分位的亮度
    （線條大約佔一半，所以這個位置落在空隙裡）；紙的底色取這一段正上方、正下方的紙。
    擦拭時還沒乾的墨水被抹進空隙，空隙就變灰——使用者 2026-12-11：代表取模糊最明顯的，Baseline 取最清楚的。
    """
    start, stop, top, bottom = BAR_BAND
    ch = core.h
    x0, x1 = int(core.x0 + start * ch), int(core.x1 - stop * ch)
    y0, y1 = int(core.y0 + top * ch), int(core.y0 + bottom * ch)
    height = gray.shape[0]
    if x1 - x0 < ch or y1 <= y0:
        return 0.0
    band = gray[max(0, y0):y1, max(0, x0):x1]
    refs = np.concatenate((gray[max(0, core.y0 - int(0.55 * ch)):max(0, core.y0 - int(0.25 * ch)), max(0, x0):x1].ravel(),
                           gray[min(height, core.y1 + int(0.25 * ch)):min(height, core.y1 + int(0.55 * ch)),
                                max(0, x0):x1].ravel()))
    if band.size == 0 or refs.size == 0:
        return 0.0
    paper = float(np.median(refs))
    if paper <= 1:
        return 0.0
    return float(np.clip(1.0 - float(np.percentile(band, 80)) / paper, 0.0, 1.0))


def find_wipes(img: np.ndarray, dpi: float = 300.0) -> list[Wipe]:
    """找出頁面上的擦拭圖形（由上到下）。不是乾燥時間的紙本時回傳空的清單。"""
    dark, pen, level = masks(img, dpi)
    gray = to_gray(img)
    soft = cv2.blur(gray, (5, 5))                            # 紙的紋路先糊掉，才不會被當成灰影
    height, width = dark.shape
    unit = 0.5 * dpi
    joined = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((1, _odd(0.2 * unit)), np.uint8))
    body = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((_odd(0.22 * unit), _odd(0.22 * unit)), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(body, connectivity=8)
    found: list[Wipe] = []
    for label in range(1, count):
        x, y, w, h, _ = (int(v) for v in stats[label])
        if not (HEIGHT[0] * dpi <= h <= HEIGHT[1] * dpi and LENGTH[0] * h <= w <= LENGTH[1] * h):
            continue
        box = Box(x, y, x + w, y + h)
        answer = _orientation(dark[y:y + h, x:x + w])
        if answer is None:                                   # 不是「QR code＋實心區塊＋條碼」，或分不出方向：不認
            continue
        flipped, solid, true_h = answer
        # QR code 的外側要是空的：Working Frequency 的圖文噴印尾端也是「QR code＋實心區塊＋條碼」，
        # 但它的 QR code 外側緊接著 ABC（筆畫細，前面連成一塊時被濾掉了）——那不是擦拭圖形。
        reach = (x + w + int(0.08 * true_h), x + w + int(TEXT_REACH * true_h)) if flipped \
            else (x - int(TEXT_REACH * true_h), x - int(0.08 * true_h))
        beyond = dark[y:y + h, max(0, reach[0]):min(width, max(0, reach[1]))]
        if beyond.size and float(beyond.mean()) >= TEXT_FILL:
            continue
        center = (x + w / 2.0, y + h / 2.0)
        tilt = _tilt(dark, box, flipped, solid, true_h)
        # 轉正（倒著印的多轉 180°）之後重新量本體的範圍
        angle = tilt + (180.0 if flipped else 0.0)
        turned = abs(angle) > 0.05
        level_dark = _rotate(dark, center, angle) if turned else dark
        level_pen = (_rotate(pen, center, angle) if turned else pen).astype(bool)
        level_soft = _rotate(soft, center, angle, fill=255, smooth=True) if turned else soft
        reach = max(4, int(0.12 * h))
        y0, y1 = max(0, y - reach), min(height, y + h + reach)
        rows = np.flatnonzero(level_dark[y0:y1, max(0, x):x + w].mean(axis=1) >= 0.25)
        if rows.size:
            y0, y1 = y0 + int(rows[0]), y0 + int(rows[-1]) + 1
        cols = np.flatnonzero(level_dark[y0:y1, max(0, x - reach):min(width, x + w + reach)].mean(axis=0) >= 0.12)
        x0 = max(0, x - reach) + int(cols[0]) if cols.size else x
        x1 = max(0, x - reach) + int(cols[-1]) + 1 if cols.size else x + w
        core = Box(x0, y0, x1, y1)
        ch = core.h
        # 被抹開的灰影：沿著同一條水平帶往兩邊延伸（轉正後 QR code 在左邊，擦拭通常往條碼那一端抹）
        gap, limit = max(4, int(SMEAR_GAP * ch)), int(SMEAR_MAX * ch)
        band0, band1 = max(0, y0 - int(0.1 * ch)), min(height, y1 + int(0.1 * ch))
        left_end = _extent(level_soft, level_pen, band0, band1, x0, -1, gap, limit)
        right_end = _extent(level_soft, level_pen, band0, band1, x1 - 1, +1, gap, limit) + 1
        # 整個圖形連同灰影有多長：沒擦過的大約 4.35 個高度，抹開的比較長
        tail = (right_end - left_end) / float(ch)
        smear = 0.0
        pad = max(3, int(round(MARGIN * ch)))
        full = Box(left_end - pad, y0 - pad, right_end + pad, y1 + pad)
        sample = level[int(np.clip(center[1], 0, height - 1)), int(np.clip(x0 - 0.6 * ch if x0 > ch else x1 + 0.6 * ch, 0, width - 1))]
        wipe = Wipe(core=core, full=full, center=(round(center[0], 1), round(center[1], 1)), angle=round(angle, 2),
                    flipped=flipped, smear=round(float(smear), 2), paper=_paper(img, core, sample))
        wipe.tail = float(tail)
        wipe.blur = round(_blur(_rotate(gray, center, angle, fill=255, smooth=True) if turned else gray, core), 2)
        found.append(wipe)
    # 抹開了多少：比同一頁最短的那一個（沒被抹開的）長出多少
    if found:
        clean = min(item.tail for item in found)
        clean = min(clean, CLEAN_TAIL) if len(found) < 2 else clean
        for item in found:
            item.smear = round(max(0.0, item.tail - clean), 2)
    found.sort(key=lambda item: (item.center[1], item.center[0]))
    return found


def _paper(img: np.ndarray, core: Box, level: float) -> str:
    """圖形周圍的紙是白的還是有底色的（牛皮紙）。"""
    if img.ndim != 3:
        return "white"
    h, w = img.shape[:2]
    pad = core.h
    ring = img[max(0, core.y0 - pad):min(h, core.y1 + pad), max(0, core.x0 - pad):min(w, core.x1 + pad)]
    pixels = ring.reshape(-1, 3).astype(np.int16)
    bright = pixels[pixels.max(axis=1) >= 0.8 * float(level)]          # 只看紙，不看墨跡
    if bright.size == 0:
        return "white"
    spread = float(np.median(bright.max(axis=1) - bright.min(axis=1)))
    return "kraft" if spread >= KRAFT else "white"


def is_wipe_page(wipes: Sequence[Wipe], solids: Sequence[Box] = ()) -> bool:
    """這一頁是不是乾燥時間的紙本：有 2 個以上的擦拭圖形，而且頁面上別的噴印（實心區塊）都在這些圖形裡。"""
    if len(wipes) < 2:
        return False
    for solid in solids:
        cx, cy = (solid.x0 + solid.x1) / 2.0, (solid.y0 + solid.y1) / 2.0
        pad = 0.6
        if not any(abs(cx - w.center[0]) <= (0.5 + pad) * w.core.w and abs(cy - w.center[1]) <= (0.5 + pad) * w.core.h
                   for w in wipes):
            return False
    return True


def wipe_records(items: Sequence[Wipe], width: int, height: int) -> list[dict[str, Any]]:
    """轉成工作區的噴印條紀錄（``kind == "wipe"``，只有 ``full``）。方框是以 ``pivot`` 為軸轉正之後的座標。"""
    records = []
    for number, item in enumerate(items, start=1):
        records.append({
            "id": f"S{number}",
            "kind": "wipe",
            "front": None,
            "full": {"bbox": item.full.as_list(), "norm": item.full.clip(width, height).to_norm(width, height)},
            "core": {"bbox": item.core.as_list(), "norm": item.core.clip(width, height).to_norm(width, height)},
            "parts": {name: None for name in ("lines", "solid", "hatch", "grid")},
            "rel": {},
            "notes": list(item.notes),
            "angle": float(item.angle),
            "pivot": [float(item.center[0]), float(item.center[1])],
            "flipped": bool(item.flipped),
            "smear": float(item.smear),
            "smeared": bool(item.smeared),
            "blur": float(item.blur),
            "paper": item.paper,
        })
    return records


PAPERS = {"white": "白紙", "kraft": "有底色的紙（牛皮紙）"}


def describe(record: dict[str, Any]) -> str:
    """一行文字說明（給 ``anser-report strips`` 印出來）。"""
    turn = "倒著印（已轉 180°）" if record.get("flipped") else "正的"
    blur = float(record.get("blur") or 0.0)
    smear = f"被抹開（灰影長 {record.get('smear', 0):.1f} 個圖形高度）" if record.get("smeared") \
        else "略為模糊" if blur >= BLURRED else "沒有明顯抹開"
    return f"擦拭圖形 {PAPERS.get(record.get('paper', 'white'), '')}｜{turn}｜{smear}｜模糊 {blur:.0%}"


__all__ = ["Wipe", "find_wipes", "is_wipe_page", "wipe_records", "describe", "masks", "paper_level"]
