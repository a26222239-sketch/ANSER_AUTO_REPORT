"""計數噴印（連續噴印測試的取樣圖形）：空白紙上一個一個的小圖形。

連續噴印（Continuous Printing）測試是讓機器不停地印，每隔一段筆數拿白紙取樣。印的內容是「計數號碼」
——同一個 8 位數重複 4 行::

    00135117
    00135117        ← 噴印高度固定（一個噴頭的高度，0.5 吋）；寬度隨取樣時紙張移動的快慢而變
    00135117
    00135117

紙本沒有表格，圖形散落在整張紙上，而且：

* 每個圖形各自歪幾度（手拿著紙去接）；紙張常常是倒過來再印另一半，所以有一半的圖形是上下顛倒的。
* 紙張移動太慢時圖形被壓扁（``narrow``）、甚至擠成一條黑塊；好幾個圖形會疊在一起；也有拖成一片的灰影。
* 噴嘴狀況變差時圖形偏淡、有橫向的缺線——這正是測試要看的，不能因為它不清楚就漏掉。

做法：墨跡（排除藍筆、紅筆的手寫字）橫向膨脹後連成一塊一塊 → 每一塊各自找出讓文字行最清楚的角度並轉正
→ 依每一直行墨跡的上下範圍，留下「高度剛好是一個噴印高度」的區段（疊在一起的直行比較高，會被排除）
→ 用內建的數字樣板讀號碼，並比較正放與倒放哪一個讀得通，決定要不要轉 180°。

讀出來的號碼只是輔助：挑圖與寫進報告之前，一定要由人（Claude）看 ``work/strips/counts_pNNN.png`` 逐一核對。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import cv2
import numpy as np

from .geometry import Box
from .imgio import read_image, to_gray

SWATH = 0.5             # 吋：噴印高度（一個噴頭的高度）
HEIGHT_MIN, HEIGHT_MAX = 0.78, 1.15     # 單一圖形的高度範圍（以噴印高度為單位）；更高＝好幾個疊在一起
MERGE_X, MERGE_Y = 0.42, 0.10           # 墨跡膨脹的寬、高（以噴印高度為單位）：把同一個圖形的字連成一塊
                                        # （高度要蓋過行距，再加上噴嘴不出墨時多出來的橫向缺線）
TILT_MAX = 20.0         # 度：圖形傾斜的搜尋範圍
BAR_ASPECT = 0.45       # 寬／高比這小：擠成一條黑塊，沒有可看的內容
NARROW_ASPECT = 1.5     # 比這小：被壓扁
WIDE_ASPECT = 3.4       # 比這大：被拉長（或兩個圖形左右相連）
FILL_MIN = 0.08         # 方框內的墨跡比例低於這個值：拖出來的灰影，不是圖形
DIGITS = 8              # 計數號碼的位數
LINES = 4               # 同一個號碼重複的行數
READ_SURE = 0.75        # 每個位置的樣板相似度都高於這個值、而且每一行讀到的都一樣：工具讀到的號碼可信度高（仍要目視核對）
READ_MIN = 0.50         # 最不像的位置低於這個值：當作讀不出來
READ_MARGIN = 0.05      # 第一候選至少要比第二候選像這麼多
ORIENT_MARGIN = 0.15    # 正放與倒放的相似度差這麼多（較像的那一邊也讀得出號碼）：這個圖形自己就分得出正倒
NEAR_Y = 3.0            # 找「同方向的鄰居」時上下距離加重的倍數：一張紙通常上半、下半各印一次，方向相反
PAD = 0.07              # 切圖時四周留白（以噴印高度為單位）

CELL_H, CELL_W, CELL_PITCH = 24, 22, 16     # 數字樣板的格子大小與字距（像素）
GLYPH_WIDTH = 0.90      # 一般數字（1 以外）的寬度，以字距為單位（實測 0.83–0.97；1 是 0.45）
SHAPES = {"normal": "完整", "narrow": "壓扁", "wide": "拉長", "cut": "超出紙張", "partial": "殘缺"}
_DATA = Path(__file__).parent / "data" / "count_digits.png"


@dataclass
class CountPrint:
    """一個計數噴印。``center`` 是頁面像素；``w``／``h`` 是轉正之後的寬高。"""

    center: tuple[float, float]
    angle: float                    # 轉正要用的角度（度，正值＝右端較低）；倒過來印的已經加上 180
    w: int
    h: int
    shape: str = "normal"
    fill: float = 0.0
    number: str | None = None       # 工具讀到的號碼（讀不出來為 None）
    score: float = 0.0              # 樣板相似度 0–1（8 個位置裡最不像的那一個）
    agree: float = 0.0              # 把握度：1.0＝每一行讀到的都一樣，也沒有幾乎一樣像的第二候選
    flipped: bool = False           # 倒過來印的
    notes: list[str] = field(default_factory=list)
    text: str = "small"             # small＝小字（4 行）；large＝大字（單行，見 counts_large）
    mirror: bool = False            # 大字：鏡像印的（轉正之後還要上下翻面；和 flipped 一起＝左右鏡像）

    @property
    def sure(self) -> bool:
        limit = READ_SURE
        if self.text == "large":
            from .counts_large import LARGE_SURE as limit
        return self.number is not None and self.score >= limit and self.agree >= 0.99

    def box(self, pad: int) -> Box:
        """切圖用的方框（以 ``center`` 為軸、轉正之後的座標）。"""
        cx, cy = self.center
        return Box(int(round(cx - self.w / 2.0)) - pad, int(round(cy - self.h / 2.0)) - pad,
                   int(round(cx + self.w / 2.0)) + pad, int(round(cy + self.h / 2.0)) + pad)


# ---------------------------------------------------------------- 找圖形
def _warp(img: np.ndarray, center: Sequence[float], angle: float, size: tuple[int, int],
          border: Any = 0, interpolation: int = cv2.INTER_NEAREST) -> np.ndarray:
    """以 ``center`` 為中心、轉正 ``angle`` 度之後，取出 ``size``（寬, 高）大小的影像。"""
    w, h = int(size[0]), int(size[1])
    matrix = cv2.getRotationMatrix2D((float(center[0]), float(center[1])), float(angle), 1.0)
    matrix[0, 2] += w / 2.0 - center[0]
    matrix[1, 2] += h / 2.0 - center[1]
    return cv2.warpAffine(img, matrix, (w, h), flags=interpolation,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=border)


def _sharpness(mask: np.ndarray) -> float:
    rows = mask.sum(axis=1).astype(np.float64)
    return float(((rows[1:] - rows[:-1]) ** 2).sum())


def _level_angle(mask: np.ndarray, center: tuple[float, float], side: int) -> float:
    """墨塊裡文字行的傾斜角（正值＝右端較低）：找出讓橫向投影最銳利（行與行分得最開）的角度。"""
    best = (-1.0, 0.0)
    for angle in np.arange(-TILT_MAX, TILT_MAX + 0.01, 1.0):
        value = _sharpness(_warp(mask, center, angle, (side, side)))
        if value > best[0]:
            best = (value, float(angle))
    coarse = best[1]
    for angle in np.arange(coarse - 1.0, coarse + 1.01, 0.2):
        value = _sharpness(_warp(mask, center, angle, (side, side)))
        if value > best[0]:
            best = (value, float(angle))
    return round(best[1], 1)


def _segments(mask: np.ndarray, unit: float, gap: int) -> tuple[list[list[int]], int]:
    """在轉正後的墨塊裡，找出「上下範圍不超過一個噴印高度」的連續直行區段。

    回傳 ([[x0, x1, top, bottom, 是否緊貼別的圖形]…], 疊在一起的區段數)。
    """
    has = mask.any(axis=0)
    top = np.where(has, mask.argmax(axis=0), -1)
    bottom = np.where(has, mask.shape[0] - mask[::-1].argmax(axis=0), -1)
    limit = HEIGHT_MAX * unit
    out: list[list[int]] = []
    current: list[int] | None = None
    blank, touching, stacked, in_stack = 0, False, 0, False
    for x in range(mask.shape[1]):
        if not has[x]:
            blank += 1
            if blank > gap:
                if current is not None:
                    out.append(current)
                    current = None
                touching = in_stack = False
            continue
        t, b = int(top[x]), int(bottom[x])
        if b - t > limit:                                   # 這一直行有兩個以上的圖形疊在一起
            if current is not None:
                current[4] = 1
                out.append(current)
                current = None
            if not in_stack:
                stacked += 1
            touching = in_stack = True
            blank = 0
            continue
        in_stack = False
        if current is not None:
            nt, nb = min(current[2], t), max(current[3], b)
            if nb - nt <= limit:
                current[1], current[2], current[3] = x + 1, nt, nb
                blank = 0
                continue
            current[4] = current[4] or int(blank <= 2)      # 緊貼著另一個（高低錯開的）圖形
            out.append(current)
            current = [x, x + 1, t, b, int(blank <= 2)]
        else:
            current = [x, x + 1, t, b, int(touching)]
        touching = False
        blank = 0
    if current is not None:
        out.append(current)
    return out, stacked


def _trim(mask: np.ndarray, x0: int, x1: int, top: int, bottom: int, unit: float) -> tuple[int, int, int, int]:
    """把區段收緊到真正有字的範圍：兩端零星的墨點（拖出來的灰影、紙上的髒點）不算。"""
    sub = mask[top:bottom, x0:x1]
    size = max(3, int(0.06 * unit))
    kernel = np.ones(size, np.float32) / size
    cols = np.convolve(sub.sum(axis=0).astype(np.float32), kernel, mode="same")
    keep = np.flatnonzero(cols >= 0.2 * float(np.percentile(cols, 75)))
    if keep.size:
        x0, x1 = x0 + int(keep[0]), x0 + int(keep[-1]) + 1
        sub = mask[top:bottom, x0:x1]
    rows = np.convolve(sub.sum(axis=1).astype(np.float32), np.ones(3, np.float32) / 3, mode="same")
    keep = np.flatnonzero(rows >= 0.1 * float(np.percentile(rows, 75)))
    if keep.size:
        top, bottom = top + int(keep[0]), top + int(keep[-1]) + 1
    return x0, x1, top, bottom


def find_counts(img: np.ndarray, dpi: float = 300.0, read: bool = True) -> tuple[list[CountPrint], dict[str, int]]:
    """找出頁面上的計數噴印。回傳 (圖形清單, 其他墨塊的統計)。

    清單只列「單獨一個、高度是一個噴印高度」的圖形（完整、壓扁、拉長、超出紙張），由上到下、由左到右排序；
    擠成黑塊的、疊在一起的、拖成灰影的不列入，只在統計裡計數（``bar``／``stacked``／``smear``）。
    """
    from .strips import colored_mask, ink_mask

    ink = ink_mask(img)
    colored = colored_mask(img, ink)
    if colored is not None:                                  # 藍筆、紅筆寫的字（表頭、擦拭／抽墨的標註）不算
        ink = ink & (1 - cv2.dilate(colored, np.ones((5, 5), np.uint8)))
    height, width = ink.shape
    unit = SWATH * dpi
    kx, ky = max(3, int(MERGE_X * unit)), max(1, int(MERGE_Y * unit))
    merged = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(merged, 8)
    gray = to_gray(img)
    found: list[CountPrint] = []
    other = {"bar": 0, "stacked": 0, "smear": 0}
    edge = max(2, int(0.06 * unit))
    for label in range(1, count):
        x, y, bw, bh, _ = (int(v) for v in stats[label])
        if bh < 0.6 * unit or bh > 6.0 * unit or bw - kx > 16 * unit:
            continue
        own = ((labels[y:y + bh, x:x + bw] == label) & (ink[y:y + bh, x:x + bw] > 0)).astype(np.uint8)
        if int(own.sum()) < 0.02 * unit * unit:
            continue
        side = int(np.hypot(bw, bh)) + 8
        local = (bw / 2.0, bh / 2.0)
        angle = _level_angle(own, local, side)
        level = _warp(own, local, angle, (side, side))
        back = cv2.getRotationMatrix2D((side / 2.0, side / 2.0), -angle, 1.0)
        pieces, stacked = _segments(level, unit, kx)
        if stacked or any(piece[4] for piece in pieces):         # 一團疊在一起的圖形算一處
            other["stacked"] += 1
        for x0, x1, top, bottom, touching in pieces:
            if bottom - top < HEIGHT_MIN * unit or x1 - x0 < 0.04 * unit or touching:
                continue
            x0, x1, top, bottom = _trim(level, x0, x1, top, bottom, unit)
            w, h = x1 - x0, bottom - top
            if h < HEIGHT_MIN * unit or w < 0.04 * unit:
                continue
            fill = float(level[top:bottom, x0:x1].mean())
            aspect = w / float(h)
            if aspect < BAR_ASPECT:
                other["bar"] += 1
                continue
            if fill < FILL_MIN:
                other["smear"] += 1
                continue
            lx, ly = (x0 + x1) / 2.0, (top + bottom) / 2.0
            cx = back[0, 0] * lx + back[0, 1] * ly + back[0, 2] + x + local[0] - side / 2.0
            cy = back[1, 0] * lx + back[1, 1] * ly + back[1, 2] + y + local[1] - side / 2.0
            shape = "narrow" if aspect < NARROW_ASPECT else "normal" if aspect <= WIDE_ASPECT else "wide"
            item = CountPrint(center=(float(cx), float(cy)), angle=float(angle), w=int(w), h=int(h),
                              shape=shape, fill=round(fill, 3))
            corners = _corners(item)
            if any(px < edge or py < edge or px > width - edge or py > height - edge for px, py in corners):
                item.shape = "cut"
                item.notes.append("圖形超出紙張邊緣，不完整")
            found.append(item)
    if read:
        _read_all(found, gray, unit)
    row = 0.9 * unit
    found.sort(key=lambda p: (round(p.center[1] / row), p.center[0]))
    return found, other


def _corners(item: CountPrint) -> list[tuple[float, float]]:
    """圖形四個角在頁面上的位置。"""
    cx, cy = item.center
    matrix = cv2.getRotationMatrix2D((cx, cy), -float(item.angle), 1.0)
    out = []
    for dx, dy in ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)):
        px, py = cx + dx * item.w, cy + dy * item.h
        out.append((float(matrix[0, 0] * px + matrix[0, 1] * py + matrix[0, 2]),
                    float(matrix[1, 0] * px + matrix[1, 1] * py + matrix[1, 2])))
    return out


def count_image(img: np.ndarray, item: CountPrint, pad: int = 6, flip: bool = False) -> np.ndarray:
    """切出轉正後的圖形（四周留 ``pad`` 像素）；``flip`` 再多轉 180°。"""
    border: Any = (255, 255, 255) if img.ndim == 3 else 255
    return _warp(img, item.center, item.angle + (180.0 if flip else 0.0), (item.w + 2 * pad, item.h + 2 * pad),
                 border=border, interpolation=cv2.INTER_CUBIC)


# ---------------------------------------------------------------- 讀號碼
@lru_cache(maxsize=1)
def digit_templates() -> np.ndarray:
    """0–9 的數字樣板，形狀 (10, CELL_H, CELL_W)，墨跡為正值。

    樣板是 ANSER 噴印機計數號碼的字型（由實際的取樣紙平均而來），存成一張 10 格的灰階圖。
    """
    strip = read_image(_DATA)
    if strip.ndim == 3:
        strip = strip[..., 0]
    if strip.shape != (CELL_H, CELL_W * 10):
        raise ValueError(f"數字樣板的大小不對：{strip.shape}（應為 {(CELL_H, CELL_W * 10)}）")
    return np.stack([255.0 - strip[:, d * CELL_W:(d + 1) * CELL_W].astype(np.float32) for d in range(10)])


def _runs(flags: np.ndarray, min_len: int = 1) -> list[tuple[int, int]]:
    padded = np.concatenate([[0], np.asarray(flags, np.int8), [0]])
    change = np.flatnonzero(np.diff(padded))
    return [(int(change[i]), int(change[i + 1])) for i in range(0, len(change), 2)
            if change[i + 1] - change[i] >= min_len]


def _ink_of(gray: np.ndarray) -> np.ndarray | None:
    """小圖裡的墨跡（0/1）：門檻取紙色與墨色的中間；幾乎沒有對比時回傳 None。"""
    paper, dark = float(np.percentile(gray, 97)), float(np.percentile(gray, 2))
    if paper - dark < 40:
        return None
    return (gray < (paper + dark) / 2.0).astype(np.uint8)


def _text_lines(ink: np.ndarray) -> list[tuple[int, int]] | None:
    """把轉正後的圖形分成 4 行。行與行分得開就用墨跡的斷點；有橫向缺線（噴嘴不出墨）時改成等分。"""
    rows = ink.sum(axis=1).astype(np.float64)
    if rows.max() <= 0:
        return None
    bands = _runs(rows > 0.10 * rows.max(), 3)
    if len(bands) == LINES:
        return bands
    inked = np.flatnonzero(rows > 0.10 * rows.max())
    top, bottom = int(inked[0]), int(inked[-1]) + 1
    if bottom - top < 4 * LINES:
        return None
    step = (bottom - top) / float(LINES)
    out = []
    for n in range(LINES):
        a, b = int(round(top + n * step)), int(round(top + (n + 1) * step))
        inside = np.flatnonzero(rows[a:b] > 0.10 * rows.max())
        if inside.size == 0:
            return None
        out.append((a + int(inside[0]), a + int(inside[-1]) + 1))
    return out


def _cells(gray: np.ndarray, ink: np.ndarray, band: tuple[int, int]) -> list[list[np.ndarray]] | None:
    """一行裡的 8 個字，各自縮放成固定大小的格子；切不出 8 個字回傳 None。

    每個字回傳一到兩種縮放方式：第一種依這一行的字距縮放（整個圖形被壓扁或拉長時，字的寬窄比例不變）；
    紙張移動忽快忽慢時，個別的字會特別寬或特別窄（最常見的是最後一個字被拉寬），
    所以寬度和一般數字差得多的字，再補一種「縮放成一般數字寬度」的版本，比對時取比較像的那一種。
    """
    y0, y1 = band
    line, mask = gray[y0:y1], ink[y0:y1]
    cols = mask.sum(axis=0)
    chars = _runs(cols > 0, 2)
    if not chars:
        return None
    if len(chars) == DIGITS:
        centres = [(a + b) / 2.0 for a, b in chars]
        pitch = float(np.median(np.diff(centres)))
    else:                                    # 字黏在一起或斷開：數字是等寬的，依字距平均切成 8 格
        left, right = chars[0][0], chars[-1][1]
        pitch = (right - left) / (DIGITS - 1 + GLYPH_WIDTH)
        chars = []
        for n in range(DIGITS):
            a = max(0, int(round(left + n * pitch - 0.11 * pitch)))
            b = min(line.shape[1], int(round(left + (n + 1) * pitch - 0.11 * pitch)))
            inside = np.flatnonzero(cols[a:b] > 0)
            if inside.size == 0:
                return None
            chars.append((a + int(inside[0]), a + int(inside[-1]) + 1))
    if pitch <= 2:
        return None
    paper = float(np.percentile(gray, 97))
    scale = CELL_PITCH / pitch
    usual = int(round(GLYPH_WIDTH * CELL_PITCH))

    def cell_of(glyph: np.ndarray, w: int) -> np.ndarray:
        w = min(CELL_W, max(1, w))
        cell = np.zeros((CELL_H, CELL_W), np.float32)
        x = (CELL_W - w) // 2
        cell[:, x:x + w] = cv2.resize(glyph, (w, CELL_H), interpolation=cv2.INTER_AREA)
        return cell

    out = []
    for a, b in chars:
        glyph = np.clip(paper - line[:, a:b].astype(np.float32), 0, None)
        w = int(round((b - a) * scale))
        forms = [cell_of(glyph, w)]
        if abs(w - usual) >= 3:
            forms.append(cell_of(glyph, usual))
        out.append(forms)
    return out


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    norm = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / norm) if norm > 0 else 0.0


def read_number(gray: np.ndarray, templates: np.ndarray | None = None) -> tuple[str | None, float, float]:
    """讀轉正後圖形裡的計數號碼。回傳 (號碼, 樣板相似度, 把握度)；讀不出來時號碼為 None。

    相似度是 8 個位置裡最不像的那一個（各行平均）；把握度 1.0 表示每一行、每一個位置讀到的都一樣，
    而且沒有哪個位置的第二候選幾乎一樣像（6 和 8、1 和 7 這類）——其餘情況會低於 1。
    """
    templates = digit_templates() if templates is None else templates
    if gray.ndim == 3:
        gray = to_gray(gray)
    ink = _ink_of(gray)
    bands = _text_lines(ink) if ink is not None else None
    if bands is None:
        return None, 0.0, 0.0
    table: list[list[list[float]]] = [[] for _ in range(DIGITS)]      # 位置 → 各行 → 0–9 的相似度
    for band in bands:
        cells = _cells(gray, ink, band)
        if cells is None:
            continue
        for n, forms in enumerate(cells):
            table[n].append([max(_ncc(cell, templates[d]) for cell in forms) for d in range(10)])
    lines = len(table[0])
    if not lines:
        return None, 0.0, 0.0
    digits, weakest, confidence = [], 1.0, 1.0
    for rows in table:
        values = np.asarray(rows, np.float64)                          # (行數, 10)
        mean = values.mean(axis=0)
        digit = int(np.argmax(mean))
        runner = float(np.partition(mean, -2)[-2])
        same = float((values.argmax(axis=1) == digit).mean())
        digits.append(digit)
        weakest = min(weakest, float(mean[digit]))
        if float(mean[digit]) - runner < READ_MARGIN:                  # 第二候選幾乎一樣像：不算有把握
            same = min(same, 0.75)
        confidence = min(confidence, same)
    if lines < 2:                             # 只有一行讀得到：不算一致
        confidence = min(confidence, 0.5)
    return "".join(str(d) for d in digits), weakest, confidence


def _zeros(number: str | None) -> int:
    return len(number) - len(number.lstrip("0")) if number else 0


def _read_both(item: CountPrint, gray: np.ndarray, unit: float) -> dict[bool, tuple[str | None, float, float]]:
    """正放與倒放各讀一次：{是否倒放: (號碼, 相似度, 把握度)}。"""
    patch = count_image(gray, item, max(4, int(0.04 * unit)))
    return {False: read_number(patch), True: read_number(cv2.rotate(patch, cv2.ROTATE_180))}


def _apply_reading(item: CountPrint, result: tuple[str | None, float, float], flipped: bool) -> None:
    number, score, agree = result
    if flipped != item.flipped:
        item.flipped = flipped
        item.angle = round(item.angle + (180.0 if flipped else -180.0), 1)
    item.score, item.agree = round(score, 3), round(agree, 2)
    item.number = number if number is not None and score >= READ_MIN else None


def _read_all(items: Sequence[CountPrint], gray: np.ndarray, unit: float) -> None:
    """讀每個圖形的號碼，並決定它是正的還是倒的（倒的把 ``angle`` 加 180）。

    正放與倒放各讀一次。一邊明顯比另一邊像數字（相似度差 ``ORIENT_MARGIN`` 以上）的圖形，自己就分得出正倒
    ——號碼不一定讀得準，但方向可信。其餘的分不出來：讀不出號碼的（太淡、被壓扁），以及只由 0、6、8、9
    組成、倒過來還是一個號碼的。同一次取樣的圖形方向一樣、又印在一起，所以這些圖形跟最近的、
    分得出正倒的那一個同方向——取樣紙通常是上半張印完、倒過來再印另外半張，所以「最近」以上下距離為主
    （``NEAR_Y``）；整頁都分不出來時，取前面的 0 比較多的那一邊（計數號碼前面補 0）。
    這樣定出來的方向仍可能是錯的：帶「？」的圖形要用之前，看總覽圖確認是正的。
    """
    both = [_read_both(item, gray, unit) for item in items]
    clear = []
    for item, results in zip(items, both):
        def rank(flipped: bool) -> tuple[float, int, float]:
            number, score, _ = results[flipped]
            return (round(score / 0.06), _zeros(number), score) if number else (-1.0, 0, 0.0)

        upright, upside = results[False][1], results[True][1]
        own = max(upright, upside) >= READ_MIN and abs(upright - upside) >= ORIENT_MARGIN
        flipped = upside > upright if own else rank(True) > rank(False)
        _apply_reading(item, results[flipped], flipped)
        clear.append(own)
    anchors = [item for item, own in zip(items, clear) if own]
    for item, results, own in zip(items, both, clear):
        if own or not anchors:
            continue
        near = min(anchors, key=lambda a: (a.center[0] - item.center[0]) ** 2
                   + (NEAR_Y * (a.center[1] - item.center[1])) ** 2)
        if near.flipped != item.flipped:
            _apply_reading(item, results[near.flipped], near.flipped)
    for item in items:
        if item.number is None:
            item.notes.append("工具讀不出號碼（太淡、被壓扁或不完整）：請放大目視")
        elif not item.sure:
            item.notes.append("工具讀到的號碼把握度不高：請放大目視核對")


# ---------------------------------------------------------------- 與工作區整合
def is_count_page(items: Sequence[CountPrint]) -> bool:
    """這一頁是不是連續噴印的取樣紙：至少有一個圖形的 4 行都讀成同一個 8 位數，而且和數字樣板很像
    （大字：至少有一個圖形的 8 個字都和大字的數字樣板很像）。"""
    return any(item.sure for item in items)


def count_records(items: Sequence[CountPrint], width: int, height: int, dpi: float = 300.0) -> list[dict[str, Any]]:
    """轉成工作區的噴印條紀錄（``kind == "count"``，只有 ``full``）。方框是以 ``pivot`` 為軸轉正之後的座標。

    大字的紀錄多兩個欄位：``"text": "large"`` 與 ``"mirror"``（鏡像印的：轉正之後還要上下翻面）；
    小字的紀錄沒有這兩個欄位（和加入大字之前完全一樣）。
    """
    from .counts_large import PAD_L, SWATH_LARGE

    pads = {"small": max(3, int(round(PAD * SWATH * dpi))), "large": max(3, int(round(PAD_L * SWATH_LARGE * dpi)))}
    records = []
    for number, item in enumerate(items, start=1):
        box = item.box(pads[item.text])
        records.append({
            "id": f"S{number}",
            "kind": "count",
            "front": None,
            "full": {"bbox": box.as_list(), "norm": box.clip(width, height).to_norm(width, height)},
            "parts": {name: None for name in ("lines", "solid", "hatch", "grid")},
            "rel": {},
            "notes": list(item.notes),
            "angle": round(float(item.angle), 1),
            "pivot": [round(item.center[0], 1), round(item.center[1], 1)],
            "shape": item.shape,
            "flipped": bool(item.flipped),
            "number": item.number,
            "score": round(float(item.score), 2),
            "sure": bool(item.sure),
        })
        if item.text == "large":
            records[-1].update({"text": "large", "mirror": bool(item.mirror)})
    return records


def describe(record: dict[str, Any]) -> str:
    """一行文字說明（給 ``anser-report strips`` 印出來）。"""
    number = record.get("number") or "讀不出來"
    mark = "" if record.get("sure") else "？"
    shape = SHAPES.get(record.get("shape", "normal"), record.get("shape", ""))
    turn = "倒著印（已轉 180°）" if record.get("flipped") else "正的"
    name = "計數噴印"
    if record.get("text") == "large":
        from .counts_large import ORIENT_NAMES

        name = "大字計數噴印"
        turn = ORIENT_NAMES[(bool(record.get("flipped")), bool(record.get("mirror")))]
    tilt = float(record.get("angle") or 0.0) - (180.0 if record.get("flipped") else 0.0)
    return (f"{name} 號碼 {number}{mark}（相似度 {float(record.get('score') or 0):.2f}）｜{shape}｜{turn}"
            f"｜傾斜 {tilt:+.1f}°｜整條 {record['full']['norm']}")


# ---------------------------------------------------------------- 取樣
# 使用者 2026-12-10：擦拭前與擦拭後（有標註的號碼）的計數相差超過這個數視為異常（例如掃描時少掃了取樣紙）
WIPE_GAP = 200


END_MARK = "沒墨"         # 紙本寫在最後一筆旁邊的標註：墨水用完了、噴印到此為止（使用者 2026-12-11）

# 筆直的圖（使用者 2026-12-16：「連續噴印截圖時，盡可能截取筆直的圖片，這樣報告美觀度較好」）。
# 門檻是用 Sigma plus 報告的 80 張小字、DP-3K-2 的 24 張大字目視定的：0–1.1° 看起來是直的，
# 1.7° 幾乎看不出來，2.3–2.9° 放大看得出字在斜，4.0° 以上一眼就看得出字是斜的、4 行左右錯開。
STRAIGHT = 1.5           # 度：字的斜度比這小＝筆直
SLANTED = 3.5            # 度：比這大（含）＝歪斜；中間的＝略斜
NEAR_TARGET = 0.25       # 以平均間距為單位：等距的位置前後這個範圍裡的號碼都算「差不多」，先挑筆直的
LEANS = ("筆直", "略斜", "歪斜")


def print_slant(img: np.ndarray) -> float | None:
    """切好的計數噴印（轉正之後、放進報告的樣子）字的斜度，單位是度；正值＝字的上端往右斜。量不出來回傳 None。

    手拿著紙去接、紙斜著走時，圖形變成平行四邊形：轉正之後文字行是水平的，但字變成斜體、小字的 4 行左右錯開
    （切圖只能轉，不會把平行四邊形拉直——不修圖）。量法和讀大字號碼時拉直斜體字的一樣
    （:func:`anser_report.counts_large._slant_of`：讓直的筆畫對得最齊的斜率），小字、大字都適用。
    """
    from .counts_large import _slant_of

    ink = _ink_of(to_gray(img))
    if ink is None or not ink.any():
        return None
    return round(float(np.degrees(np.arctan(_slant_of(ink)))), 1)


def lean_of(slant: float | None) -> int:
    """斜度的等級：0＝筆直、1＝略斜、2＝歪斜（``LEANS``）。量不出來的算略斜——量得到是筆直的優先。"""
    if slant is None:
        return 1
    value = abs(float(slant))
    return 0 if value < STRAIGHT else 1 if value < SLANTED else 2


UNMEASURED = 2.5         # 度：量不出斜度的圖形當成這麼斜（筆直與歪斜之間）——量得到而且比較直的優先


def _straightness(slant: float | None) -> float:
    """挑圖時比「直不直」的鍵：**字的斜度越小越優先，嚴格比斜幾度**（使用者 2026-12-17：「你要確保選筆直的，
    並且全部重新篩選，把選筆直的邏輯要嚴格執行」——以前筆直、略斜算同一個等級，只要在等級裡就比位置，
    會挑到 2.3° 而不是 1.7° 的）。量不出來的當成 ``UNMEASURED``。"""
    return abs(float(slant)) if slant is not None else UNMEASURED


# 工整度（使用者 2026-12-17：「36看起來像V字排列，1008看起來字體忽大忽小，規則內有沒有更好的」）：除了字的斜度，
# 還要看排列平不平（V 字、波浪）、字距均不均、同樣的字寬窄一不一樣（紙走得忽快忽慢，字被拉寬或壓窄）。
# 每一項除以「看得出來」的量（第二份 DP-3K-2 的大字目視定的：斜 3.5°、排列偏 3.5% 字高、字距差 10%、同字寬窄差 20%
# 都一眼看得出來），加起來就是工整分數——越小越工整。00000036：斜 0.6°、排列 3.6%（V 字）、字距 5.2%、0 的寬窄 1.22 倍
# → 2.82；00000023：1.1°、0.4%、2.6%、1.06 倍 → 0.99。00001008：字距 17.5%、0 的寬窄 1.21 倍 → 4.14。
NEAT_UNITS = {"slant": SLANTED, "wave": 3.5, "pitch": 10.0, "width": 20.0}
NEAT_UNREAD = 1.0        # 字切不出來（黏在一起、字數不對）時，這一部分當成「看得出來」的程度


def _glyph_boxes(img: np.ndarray) -> list[tuple[int, int, int, int]]:
    """切好的計數噴印（大字：一行）裡每個字的外框 (x, y, w, h)，由左到右；太小的墨點不算。"""
    gray = to_gray(img).astype(np.float32)
    dark = float(np.percentile(gray, 5))
    ink = (gray < min(160.0, dark + 0.5 * (255.0 - dark))).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
    height = ink.shape[0]
    boxes = [tuple(int(v) for v in stats[i][:4]) for i in range(1, count)
             if stats[i][4] > 0.002 * ink.size and stats[i][3] > 0.3 * height]
    return sorted(boxes)


def print_shape(img: np.ndarray, number: str | None = None) -> dict[str, float | None]:
    """切好的計數噴印「工整」的幾個量：``slant``＝字的斜度（度）；``wave``＝字的中心偏離一直線最多幾 % 字高（V 字、波浪）；
    ``pitch``＝字距的變異（%）；``width``＝同樣的字最寬比最窄多幾 %（字忽大忽小；不管切圖左右有沒有顛倒）。字切不出來（字數和號碼不合）時
    後三項是 None——小字（4 行）也是，只看斜度。"""
    out: dict[str, float | None] = {"slant": print_slant(img), "wave": None, "pitch": None, "width": None}
    boxes = _glyph_boxes(img)
    if len(boxes) < 4 or (number is not None and len(boxes) != len(number)):
        return out
    xs = np.array([x + w / 2.0 for x, _, w, _ in boxes])
    mids = np.array([y + h / 2.0 for _, y, _, h in boxes])
    size = float(np.median([h for *_, h in boxes]))
    a, b = np.polyfit(xs, mids, 1)
    out["wave"] = round(float(np.max(np.abs(mids - (a * xs + b))) / size * 100.0), 1)
    steps = np.diff(xs)
    out["pitch"] = round(float(np.std(steps) / np.mean(steps) * 100.0), 1)
    if number is not None:
        # 切圖的方向不一定是正的（字讀不出來時方向是推定的；左右顛倒時字的順序是反的）：
        # 號碼正讀、反讀各對一次，取較小的——對錯字會把 1 和 0 這種寬度本來就不同的字拿來比，一定比較大。
        out["width"] = min(_width_spread(order, boxes) for order in (number, number[::-1]))
    return out


def _width_spread(number: str, boxes: list[tuple[int, int, int, int]]) -> float:
    """同樣的字最寬比最窄多幾 %（號碼的第 i 個字對第 i 個外框）。"""
    spans: dict[str, list[int]] = {}
    for digit, (_, _, w, _) in zip(number, boxes):
        spans.setdefault(digit, []).append(w)
    ratios = [max(ws) / min(ws) for ws in spans.values() if len(ws) > 1 and min(ws) > 0]
    return round((max(ratios) - 1.0) * 100.0, 1) if ratios else 0.0


def neat_penalty(shape: dict[str, float | None]) -> float:
    """工整分數（越小越工整）：每一項除以 ``NEAT_UNITS``（看得出來的量）加起來；量不出來的斜度當成 ``UNMEASURED``，
    其他量不出來的各算 ``NEAT_UNREAD``。"""
    total = _straightness(shape.get("slant")) / NEAT_UNITS["slant"]
    for name in ("wave", "pitch", "width"):
        value = shape.get(name)
        total += NEAT_UNREAD if value is None else abs(float(value)) / NEAT_UNITS[name]
    return round(total, 2)


# 取樣的區間（使用者 2026-12-17）：初始噴印＝最小筆數到最小筆數 +50；最終噴印＝最大筆數 −50 到最大筆數；
# 擦拭／抽墨前＝原本的擦拭前（比擦拭小的最近一筆）上下 30 筆，但不超過擦拭的筆數。
EDGE_WINDOW = 50
BEFORE_WINDOW = 30
# 「有缺陷」的參考量（擦拭／抽墨前必為噴印有缺陷的圖，例如字體不完全）：筆畫裡缺墨的白點佔筆畫的比例。
# 用兩份已交付報告的切圖量過：小字的擦拭前中位數 0.106（其他 0.071），大字的抽墨前 0.003–0.009（和其他一樣完整）——
# 分得不乾淨，所以只當參考（`pick` 標「疑似有缺陷」），一定要目視確認（`--defect`／`--no-defect` 更正）。
DEFECT_RATIO = 1.5       # 比同一個噴印條件的中位數大這麼多倍
DEFECT_MARGIN = 0.02     # 而且至少多這麼多（大字的中位數很小，倍數沒有意義）


# 同一次擦拭（使用者 2026-12-23）：紙本上有很多筆「擦拭」是因為擦拭之後連續噴印、連續取樣，不是反覆擦拭——
# 兩個擦拭（抽墨）標註的筆數相差在這以內＝同一次擦拭：只取一組「擦拭前 → 擦拭」，次數算 1 次。
# （實測：同一次的標註相差 7–15 筆，不同次的相差 970 筆以上；數值和 WIPE_GAP 一樣，使用者選的。）
SAME_WIPE = 200


def wipe_events(marks: Iterable[int], same: int = SAME_WIPE) -> list[list[int]]:
    """把紙本上擦拭／抽墨的標註歸成一次一次的擦拭：由小到大排，和前一個標註相差不超過 ``same`` 筆的算同一次。

    回傳 ``[[2024, 2031], [3006], …]``——每一組是同一次擦拭的標註（由小到大），第一個就是擦拭後最早的那一筆。
    """
    events: list[list[int]] = []
    for mark in sorted(set(int(m) for m in marks)):
        if events and mark - events[-1][-1] <= same:
            events[-1].append(mark)
        else:
            events.append([mark])
    return events


def print_defect(img: np.ndarray) -> float | None:
    """切好的計數噴印筆畫裡缺墨的比例（0＝筆畫完整；噴嘴不出墨時字裡會有白線、白點）。量不出來回傳 None。"""
    gray = to_gray(img).astype(np.float32)
    dark = float(np.percentile(gray, 5))
    ink = gray < min(160.0, dark + 0.5 * (255.0 - dark))
    if ink.mean() < 0.02:
        return None
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    closed = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE, kernel) > 0
    return round(float((closed & ~ink).sum() / max(1, int(closed.sum()))), 3)


def suspect_defects(defect: dict[int, float | None]) -> set[int]:
    """「疑似有缺陷」的號碼：缺墨的比例明顯比同一個噴印條件的中位數高（只當參考，要目視確認）。"""
    values = [v for v in defect.values() if v is not None]
    if not values:
        return set()
    median = float(np.median(values))
    floor = max(median * DEFECT_RATIO, median + DEFECT_MARGIN)
    return {n for n, v in defect.items() if v is not None and v >= floor}


def _ranker(slant: dict[int, float | None] | None, neat: dict[int, float] | None) -> Callable[[int], float]:
    """比「工整」的分數：有 ``neat``（工整分數）就用它，否則只比斜度（:func:`_straightness`）。"""
    if neat is not None:
        return lambda n: float(neat.get(n, NEAT_UNREAD * 4))
    return lambda n: _straightness((slant or {}).get(n))


def _neat_key(slant: dict[int, float | None] | None, anchor: int,
              prefer: Sequence[int] = (), neat: dict[int, float] | None = None) -> Callable[[int], tuple[int, float, int]]:
    """「最工整、字體最平整」：字的斜度最小的（嚴格比斜幾度，:func:`_straightness`），一樣直時取離 ``anchor`` 近的。
    ``prefer``（`pick --neat`）只用在工具明顯量錯的時候（例如疊到別的墨跡、字被壓扁）——使用者 2026-12-17 要求
    選筆直的邏輯嚴格執行，一般照量出來的斜度挑。"""
    chosen = set(int(n) for n in prefer)
    rank = _ranker(slant, neat)

    def key(n: int) -> tuple[int, float, int]:
        return (0 if n in chosen else 1, rank(n), abs(n - anchor))
    return key


def _fix_required(pool: list[int], clear: list[int], marked: Sequence[int], end: int | None, why: dict[int, str],
                  gaps_of: dict[int, int], fix: Callable[[int, str], None]) -> None:
    """2026-12-17 以前的取法：最小、最大（或沒墨）、有標註的與它前一個。"""
    fix(clear[0], "min")
    if end is not None:
        end = int(end)
        if end not in pool:
            raise ValueError(f"標「{END_MARK}」的號碼 {end:08d} 不在可用的號碼裡")
        if end != pool[-1]:
            raise ValueError(f"標「{END_MARK}」的號碼 {end:08d} 不是最大的號碼（還有 {pool[-1]:08d}）："
                             f"「{END_MARK}」是最後一筆——確認標註對應的號碼，以及這些頁是不是同一個噴印條件")
        why[end] = "end"
    elif len(clear) > 1:
        fix(clear[-1], "max")
    for mark in sorted(set(int(m) for m in marked)):
        if mark not in pool:
            raise ValueError(f"有標註的號碼 {mark:08d} 不在可用的號碼裡")
        earlier = [n for n in pool if n < mark]
        if earlier:
            fix(earlier[-1], "before")
            gaps_of[mark] = mark - earlier[-1]
        why[mark] = "marked"                                 # 既是最小／最大又有標註：以標註為準


def pick_counts(numbers: Sequence[int], marked: Sequence[int] = (), limit: int = 16,
                blocked: Sequence[int] = (), per_slide: int = 8, end: int | None = None,
                slant: dict[int, float | None] | None = None, pages: dict[int, int] | None = None,
                mark_pages: Sequence[int] = (), defective: Sequence[int] = (),
                unfit: Sequence[int] = (), anchors: Sequence[int] = (), prefer: Sequence[int] = (),
                neat: dict[int, float] | None = None) -> list[dict[str, Any]]:
    """依使用者的取樣規則（2026-12-09、12-10），從可用的計數號碼裡挑出要放進報告的號碼。

    規則：最小的號碼一定是第一個、最大的一定是最後一個；旁邊寫了「擦拭」或「抽墨」的號碼（``marked``）一定要取，
    它前面的那一個號碼（擦拭／抽墨之前、比較模糊的）也要取；其餘的在最小值與最大值之間平均分配。
    **以一張投影片（``per_slide``＝8 個）為原則**：一定要取的不超過 8 個時，只補到 8 個——不要為了多放幾個圖
    增加投影片（檔案變大又多餘）；一定要取的超過 8 個才用第 2 張，並補滿那一張。
    一個噴印條件最多 ``limit`` 個（使用者規定 16 個＝2 張投影片）。

    ``numbers`` 是可以用的號碼（圖形完整、號碼已核對）；``blocked`` 是不清楚的號碼（被壓扁、拉長、工具沒有把握）：
    不會被平均分配挑到，**也不當最小值、最大值**——使用者 2026-12-10：最小（最大）的圖形模糊或疊圖時，
    在同一張取樣紙上找次小（次大）的（疊在一起的圖形工具本來就不會框，不在 ``numbers`` 裡）。
    有標註的號碼與它前面的那一個不論清不清楚都要取。
    ``end``：紙本標「沒墨」的號碼（使用者 2026-12-11：沒墨＝噴完了，墨水到了盡頭）——它就是最後一筆，
    不論清不清楚都取（墨水用完時常常只印出一小截）；它不是擦拭／抽墨，所以不取「前面的那一個」。
    它一定要是最大的號碼：後面還有更大的號碼時停下來（標註對應的號碼讀錯了，或是兩個噴印條件混在一起）。
    **可取的圖形不夠時只取可取的數量**（使用者 2026-12-10）：剩下的號碼都緊挨著已經取的（同一次取樣、號碼只差幾號，
    圖形幾乎一樣）時，那個名額就空著，不放兩個幾乎一樣的圖去湊數。等距的位置附近沒有圖、別處還有另一次取樣的圖時
    （取樣紙少、取樣不等距），補上離已取的號碼最遠的（至少隔平均間距的四分之一）。
    ``slant``：每個號碼切好的圖形字的斜度（度，見 :func:`print_slant`）。有給的時候，**平均分配的號碼盡可能取筆直的**
    （使用者 2026-12-16）：等距的位置前後 ``NEAR_TARGET``（平均間距的四分之一）以內的號碼取最直的（2026-12-17 起嚴格比斜幾度，不再分等級），
    一樣直時取最接近的；範圍裡都沒有時照舊取最接近的。補「另一次取樣」的圖時也一樣：離已取的號碼差不多遠的
    （和最遠的那一個相差不到平均間距的四分之一）裡先挑筆直的。範圍裡都是歪斜的時候取最不斜的（大字的第一個案例
    整批斜 3–9°）。一定要取的（最小、最大、沒墨、有標註的與它前一個）
    不因為歪斜而換掉——使用者 2026-12-17：「直不直」排在其他取樣規則的後面，有得選擇的時候才選相對直的；
    大字、小字都不修圖。沒有給 ``slant`` 時和以前完全一樣。
    回傳由小到大的清單：``[{"number": 38, "why": "min"}, …]``，``why`` 為 min／max／end／marked／before／spread；
    有標註的號碼另外帶 ``"gap"``＝它和前一個號碼相差多少（超過 ``WIPE_GAP`` 視為異常，見 ``wipe_abnormal``）。

    **給了 ``pages``（每個號碼在第幾頁）時，照使用者 2026-12-17 的取樣規則**（:func:`_pick_by_windows`）：
    初始、最終、擦拭／抽墨各在自己的區間裡取最工整的圖，擦拭／抽墨前在 ±30 筆的區間裡取有缺陷的圖。
    沒有給 ``pages`` 時是 2026-12-17 以前的取法（已交付的報告是這樣挑的）。
    """
    pool = sorted(set(int(n) for n in numbers))
    if not pool:
        return []
    if pages is not None:
        return _pick_by_windows(pool, marked, limit, blocked, per_slide, end, slant, pages, mark_pages,
                                defective, unfit, prefer, neat)
    limit = max(1, int(limit))
    why: dict[int, str] = {}

    def fix(number: int, reason: str) -> None:
        why.setdefault(number, reason)

    avoid = set(int(n) for n in blocked)
    clear = [n for n in pool if n not in avoid] or pool       # 全都不清楚時（不該發生）才退回全部
    gaps_of: dict[int, int] = {}
    if anchors:                                              # 一定要取的已經挑好了（新的取法）：只做平均分配
        for number in anchors:
            why[int(number)] = "anchor"
    else:
        _fix_required(pool, clear, marked, end, why, gaps_of, fix)
    if len(why) > limit:
        raise ValueError(f"一定要取的號碼就有 {len(why)} 個，超過上限 {limit} 個：請向使用者確認怎麼取")
    per_slide = max(1, int(per_slide))
    slides = max(1, -(-len(why) // per_slide))                # 放得下一定要取的號碼的最少張數
    free = min(limit, slides * per_slide) - len(why)
    anchors = sorted(why)
    gaps = [(a, b) for a, b in zip(anchors, anchors[1:]) if any(a < n < b and n not in avoid for n in pool)]
    span = float(sum(b - a for a, b in gaps))
    if free > 0 and gaps and span > 0:
        # 名額依各段的長度比例分配（最大餘數法），每一段裡等距取樣，各取最接近的號碼
        shares = [free * (b - a) / span for a, b in gaps]
        seats = [int(s) for s in shares]
        order = sorted(range(len(gaps)), key=lambda i: shares[i] - seats[i], reverse=True)
        for i in order[:free - sum(seats)]:
            seats[i] += 1
        for (a, b), seat in zip(gaps, seats):
            inside = [n for n in pool if a < n < b and n not in avoid]
            step = (b - a) / float(seat + 1)
            for k in range(1, seat + 1):
                target = a + step * k
                left = [n for n in inside if n not in why]
                # 取樣紙很少時（例如 3 秒噴印 1 次），最接近的號碼可能緊挨著已經取的（00123160、00123161）：
                # 只取離已取的號碼夠遠（至少半個間距）的；一個都沒有就讓名額空著（只取可取的數量）
                apart = [n for n in left if min(abs(n - m) for m in why) >= step / 2.0]
                choice = min(apart, key=lambda n: abs(n - target), default=None)
                if slant is not None or neat is not None:
                    # 等距的位置附近（前後四分之一個間距）有好幾個號碼時，取最工整的（使用者 2026-12-16、12-17）
                    near = [n for n in apart if abs(n - target) <= NEAR_TARGET * step]
                    rank = _ranker(slant, neat)
                    choice = min(near, key=lambda n: (rank(n), abs(n - target)), default=choice)
                if choice is not None:
                    why[choice] = "spread"
    # 取樣不是等距的（紙少的時候）：等距的位置附近沒有圖，名額空著——但別的地方還有「另一次取樣」的圖時補上，
    # 每次補離已取的號碼最遠的那一個；剩下的都緊挨著已取的（不到平均間距的四分之一）才讓名額空著
    target = min(limit, slides * per_slide)
    while len(why) < target and len(why) >= 2:
        spacing = (max(why) - min(why)) / float(target - 1)
        left = [n for n in pool if n not in why and n not in avoid and min(why) < n < max(why)]
        choice = max(left, key=lambda n: (min(abs(n - m) for m in why), -n), default=None)
        if choice is None or min(abs(choice - m) for m in why) < spacing / 4.0:
            break
        if slant is not None or neat is not None:
            # 離已取的號碼差不多遠的（和最遠的相差不到四分之一個間距）裡，取最工整的
            rank = _ranker(slant, neat)
            far = min(abs(choice - m) for m in why)
            floor = max(spacing / 4.0, far - NEAR_TARGET * spacing)
            good = [n for n in left if min(abs(n - m) for m in why) >= floor]
            choice = min(good, key=lambda n: (rank(n), -min(abs(n - m) for m in why), n))
        why[choice] = "spread"
    return [{"number": n, "why": why[n], **({"gap": gaps_of[n]} if n in gaps_of else {})} for n in sorted(why)]


def _pick_by_windows(pool: list[int], marked: Sequence[int], limit: int, blocked: Sequence[int], per_slide: int,
                     end: int | None, slant: dict[int, float | None] | None, pages: dict[int, int],
                     mark_pages: Sequence[int], defective: Sequence[int], unfit: Sequence[int],
                     prefer: Sequence[int] = (), neat: dict[int, float] | None = None) -> list[dict[str, Any]]:
    """使用者 2026-12-17 的取樣規則：「取噴印最工整，字體最平整，沒有被切割，沒有被重疊的圖」。

    * **初始噴印**：最小筆數到最小筆數 +50（``EDGE_WINDOW``）之間最工整的圖；**最終噴印**：最大筆數 −50 到最大筆數。
      紙本標「沒墨」的（``end``）照舊是最後一筆。
    * **擦拭／抽墨**：和標註同一頁、號碼不小於標註的號碼裡最工整的（例：擦拭 1032 那頁有一筆 1040 更筆直，就取 1040）。
      報告上「擦拭」寫在取的那一張下面。
    * **同一次擦拭只取一組「擦拭前 → 擦拭」**（使用者 2026-12-23：紙本有很多筆擦拭是因為擦拭了然後連續噴印，
      不是反覆擦拭；連續取擦拭的圖違反「擦拭前 → 擦拭後」的邏輯）：標註相差 ``SAME_WIPE`` 筆以內的是同一次擦拭
      （:func:`wipe_events`）——候選是這一次擦拭所有標註的頁上、第一個標註到最後一個標註 +``SAME_WIPE`` 筆之間的圖，
      取最工整的一張；擦拭前以第一個標註為準。擦拭前到最後一個標註 +``SAME_WIPE`` 筆之間不再取別的圖
      （初始、最終、平均分配都不取；那一張擦拭落在初始／最終的區間裡時，它就是初始／最終）。
    * **擦拭／抽墨前**：比擦拭小的最近一筆（原本的擦拭前）上下 30 筆（``BEFORE_WINDOW``），但不超過擦拭的筆數；
      取的那一筆所在的頁不能出現擦拭或抽墨的字眼（``mark_pages``，加上標註所在的頁），而且必為噴印有缺陷的圖
      （例如字體不完全；不包含被切割、被重疊的圖）。使用者的回覆（2026-12-17）：區間裡沒有缺陷的圖時取區間裡
      最接近擦拭的；區間裡的頁都有擦拭字眼時，**放寬頁面限制，但不取那一次擦拭的那一頁**。之後使用者問
      「為什麼 16010 仍然是歪的」：候選裡先取有缺陷的，再取最工整的，一樣工整時才取最接近擦拭的。
    * 其餘名額照舊平均分配（附近有工整的先挑工整的）。

    「最工整」（使用者 2026-12-17：「選筆直的邏輯要嚴格執行」，接著「36 看起來像 V 字排列，1008 看起來字體忽大忽小」）：
    目視選定的（``prefer``，`pick --neat`，只用在工具明顯量錯的時候）優先，其次工整分數最小（``neat``：
    :func:`neat_penalty`＝斜度、排列、字距、同字寬窄；沒有給時只比斜度 ``slant``）。``blocked``（被壓扁、拉長、
    工具沒有把握）與 ``unfit``（被紙邊切掉、只印出一小截）不算工整的候選；被疊在一起的圖形工具本來就不會框，不在 ``pool`` 裡。
    每一個取的圖帶 ``candidates``（那個區間比過的號碼），`pick` 依工整分數列出來給人核對。
    區間裡沒有工整的圖時退回舊的取法（最小／最大／標註本身），結果帶 ``"fallback": True``。
    擦拭前在放寬之後仍然找不到時停下來（``ValueError``）——先問使用者。
    """
    avoid, bad = set(int(n) for n in blocked), set(int(n) for n in unfit)
    usable = [n for n in pool if n not in avoid and n not in bad]
    flaws = set(int(n) for n in defective)
    lo, hi = pool[0], pool[-1]
    why: dict[int, str] = {}
    info: dict[int, dict[str, Any]] = {}

    def take(number: int, reason: str, **extra: Any) -> None:
        if number in why:
            raise ValueError(f"{number:08d} 同時被選為兩種用途（{why[number]}、{reason}）：請向使用者確認怎麼取")
        why[number] = reason
        info[number] = extra

    # 順序：沒墨（最後一筆）→ 擦拭／抽墨與擦拭前（紙本的標註）→ 初始 → 最終；後面的不取前面已經取的圖
    if end is not None:
        end = int(end)
        if end not in pool:
            raise ValueError(f"標「{END_MARK}」的號碼 {end:08d} 不在可用的號碼裡")
        if end != hi:
            raise ValueError(f"標「{END_MARK}」的號碼 {end:08d} 不是最大的號碼（還有 {hi:08d}）："
                             f"「{END_MARK}」是最後一筆——確認標註對應的號碼，以及這些頁是不是同一個噴印條件")
        take(end, "end")
    gaps_of: dict[int, int] = {}
    noted = {pages.get(int(m)) for m in marked} | set(int(p) for p in mark_pages)
    zone: set[int] = set()        # 同一次擦拭的範圍（擦拭前之後到最後一個標註 +SAME_WIPE 筆）：除了那一組，不再取別的圖
    for event in wipe_events(marked):
        absent = [m for m in event if m not in pool]
        if absent:
            raise ValueError(f"有標註的號碼 {absent[0]:08d} 不在可用的號碼裡")
        mark, last = event[0], event[-1]                    # 擦拭後最早的那一筆＝這一次擦拭的位置
        sheets = {pages.get(m) for m in event}
        page = pages.get(mark)
        same = [n for n in usable if pages.get(n) in sheets and mark <= n <= last + SAME_WIPE and n not in why]
        shown = min(same, key=_neat_key(slant, mark, prefer, neat)) if same else mark
        take(shown, "marked", mark=mark, marks=list(event), page=page, candidates=same,
             **({} if same else {"fallback": True}))
        earlier = [n for n in pool if n < mark]
        before = None
        if earlier:
            basis = earlier[-1]
            gaps_of[shown] = mark - basis
            low, top = basis - BEFORE_WINDOW, min(basis + BEFORE_WINDOW, mark - 1)
            inside = [n for n in pool if low <= n <= top and n not in bad and n not in why and n not in zone]
            clean = [n for n in inside if pages.get(n) not in noted]
            relaxed = not clean
            group = clean or [n for n in inside if pages.get(n) not in sheets]
            if not group:
                raise ValueError(f"擦拭／抽墨 {mark:08d} 的擦拭前：{low:08d}–{top:08d} 之間找不到可取的圖"
                                 "（沒有被切掉、不在那一次擦拭的頁）——先問使用者")
            flawed = [n for n in group if n in flaws]
            # 「取噴印最工整」也適用於擦拭前（使用者 2026-12-17 問「為什麼 16010 仍然是歪的」、要求選筆直的嚴格執行）：
            # 有缺陷的優先；其次最直的（嚴格比斜幾度）；一樣直時取最接近擦拭的
            before = min(flawed or group, key=_neat_key(slant, mark, prefer, neat))
            take(before, "before", mark=mark, basis=basis, window=[low, top], defect=bool(flawed), relaxed=relaxed,
                 candidates=flawed or group)
        start = before if before is not None else mark
        zone.update(n for n in pool if start <= n <= last + SAME_WIPE and n not in (before, shown))
    for reason, anchor, low, top in (("min", lo, lo, lo + EDGE_WINDOW), ("max", hi, hi - EDGE_WINDOW, hi)):
        if reason == "max" and end is not None:
            continue
        # 最後一次擦拭就落在最終噴印的區間裡：那一組「擦拭前 → 擦拭」就是最後的噴印，不另外取（不然「最終噴印」會排在擦拭前的前面）
        if reason == "max" and any(low <= n <= top and why[n] in ("marked", "before") for n in why):
            continue
        inside = [n for n in usable if low <= n <= top and n not in why and n not in zone]
        if inside:
            take(min(inside, key=_neat_key(slant, anchor, prefer, neat)), reason, window=[low, top], candidates=inside)
        elif not any(low <= n <= top for n in why):         # 區間裡已經有擦拭之類的圖時，那一張就是初始／最終
            rest = [n for n in (usable if reason == "min" else reversed(usable)) if n not in why and n not in zone]
            if rest:
                take(rest[0], reason, window=[low, top], fallback=True)
    if len(why) > limit:
        raise ValueError(f"一定要取的號碼就有 {len(why)} 個，超過上限 {limit} 個：請向使用者確認怎麼取")
    per_slide = max(1, int(per_slide))
    slides = max(1, -(-len(why) // per_slide))
    free = min(limit, slides * per_slide) - len(why)
    if free > 0:
        rest = [c["number"] for c in pick_counts(pool, limit=len(why) + free, blocked=sorted(avoid | bad | zone),
                                                 per_slide=len(why) + free, slant=slant, anchors=sorted(why), neat=neat)
                if c["why"] == "spread"]
        for number in rest[:free]:
            take(number, "spread")
    out = []
    for n in sorted(why):
        entry = {"number": n, "why": why[n], **info[n]}
        if n in gaps_of:
            entry["gap"] = gaps_of[n]
        out.append(entry)
    return out


def wipe_abnormal(gap: int | None) -> bool:
    """擦拭／抽墨的號碼和它前一個（擦拭前）相差超過 ``WIPE_GAP`` 就是異常（使用者 2026-12-10）。

    擦拭前後只隔幾十號（實測 14–77）；相差幾萬號表示中間少了取樣紙——第三個案例 35°C｜1P/3s 的
    00084408 與 00006565 相差 77843，原因是掃描時少掃了兩張，補掃後擦拭前是 00084394（相差 14）。
    """
    return gap is not None and gap > WIPE_GAP


# ---------------------------------------------------------------- 分組：一份掃描檔裡有好幾個噴印條件
HEADER_INK = 1.5        # ‰：帶色手寫字（藍筆、紅筆）超過頁面面積的這個比例：多半是寫著噴印條件的表頭
#                         （實測：表頭頁 3.3–3.4‰；只寫了「擦拭」的頁 0.6‰；沒有手寫的頁 0）
MARK_INK = 0.15         # ‰：超過這個比例：頁面上有手寫的字（擦拭、抽墨、簽名…），要放大看寫了什麼
ORDERS = {"down": "由大到小", "up": "由小到大"}


def handwriting(img: np.ndarray, ink: np.ndarray | None = None) -> float | None:
    """頁面上帶色手寫字（藍筆、紅筆）佔頁面面積的千分比；灰階掃描（分不出筆色）回傳 None。"""
    from .strips import colored_mask

    mask = colored_mask(img, ink)
    return None if mask is None else round(float(mask.mean()) * 1000.0, 2)


def page_span(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """一張取樣紙上工具有把握的號碼範圍：``{"lo", "hi", "sure", "total"}``（沒有讀得到的號碼時 lo／hi 為 None）。"""
    counted = [r for r in records if r.get("kind") == "count"]
    numbers = sorted(int(r["number"]) for r in counted if r.get("number") and r.get("sure"))
    return {"lo": numbers[0] if numbers else None, "hi": numbers[-1] if numbers else None,
            "sure": len(numbers), "total": len(counted)}


def _is_header(page: dict[str, Any]) -> bool:
    return page.get("ink") is not None and float(page["ink"]) >= HEADER_INK


def _order_of(pages: Sequence[dict[str, Any]]) -> str | None | bool:
    """一段頁面的號碼走向：``"down"``／``"up"``；只有一頁讀得到號碼時為 None；前後重疊或忽大忽小時為 False。"""
    known = [p for p in pages if p.get("lo") is not None]
    order = None
    for prev, page in zip(known, known[1:]):
        if page["lo"] > prev["hi"]:
            step = "up"
        elif page["hi"] < prev["lo"]:
            step = "down"
        else:
            return False                                     # 號碼範圍重疊：不是同一個條件裡相鄰的兩張
        if order not in (None, step):
            return False
        order = step
    return order


def _valid(pages: Sequence[dict[str, Any]]) -> bool:
    """同一個噴印條件的頁：號碼一路變大（或一路變小）、不重疊；寫著噴印條件的表頭在頭或尾。

    表頭通常只有一張；頭尾各一張也可以（第三個案例：第一張寫完整的條件、最後一張取樣紙上又寫了一個小表頭），
    但兩張表頭都要讀得到號碼、而且號碼接得起來——否則分不出是同一個條件還是兩個條件。
    """
    order = _order_of(pages)
    if order is False:
        return False
    headers = [n for n, page in enumerate(pages) if _is_header(page)]
    if len(headers) > 2:
        return False
    if headers:
        ends = [n for n, page in enumerate(pages) if page.get("lo") is not None or _is_header(page)]
        if any(n not in (ends[0], ends[-1]) for n in headers):
            return False
        if len(headers) == 2 and (order is None or any(pages[n].get("lo") is None for n in headers)):
            return False
    return True


def group_count_pages(pages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把依掃描順序排列的取樣紙分成一個一個的噴印條件。

    ``pages``：``[{"page": 頁碼, "lo": 最小號碼, "hi": 最大號碼, "ink": 手寫字的千分比}, …]``
    （lo／hi 為 None＝讀不到號碼；ink 為 None＝灰階掃描，看不出手寫字）。

    依據（兩個案例：每個條件的計數都從頭算起；掃描順序由大到小；表頭寫在掃描的第一頁＝最後一張取樣紙）：

    * 同一個條件的取樣紙依掃描順序，號碼一路變小（或一路變大），前後不重疊——號碼「跳回去」就是換了條件；
    * 每個條件有一張寫著噴印條件的表頭（藍筆），在這個條件的頭或尾——一段的中間不會有表頭
      （頭尾各一張的也有：號碼接得起來才算同一個條件，並列為需要確認）。

    在滿足這兩點的分法裡取條件數最少的（同樣少時，取表頭都在第一頁的）。回傳
    ``[{"pages", "lo", "hi", "order", "header", "unread", "doubt"}, …]``；``doubt`` 是需要目視確認的地方。
    """
    pages = list(pages)
    n = len(pages)
    if not n:
        return []
    inf = (n + 1, n + 1, n + 1)
    best: list[tuple[int, int, int]] = [(0, 0, 0)] + [inf] * n
    cut = [0] * (n + 1)
    for j in range(1, n + 1):
        for i in range(j):
            if best[i] == inf or not _valid(pages[i:j]):
                continue
            seg = pages[i:j]
            headers = [k for k, page in enumerate(seg) if _is_header(page)]
            cost = (best[i][0] + 1, best[i][1] + (1 if headers and headers[0] != 0 else 0),
                    best[i][2] + (0 if headers else 1))
            if cost < best[j]:
                best[j], cut[j] = cost, i
    bounds = []
    j = n
    while j > 0:
        bounds.append((cut[j], j))
        j = cut[j]
    bounds.reverse()
    groups = []
    for i, j in bounds:
        seg = pages[i:j]
        known = [p for p in seg if p.get("lo") is not None]
        order = _order_of(seg)
        groups.append({
            "pages": [p["page"] for p in seg],
            "lo": min((p["lo"] for p in known), default=None),
            "hi": max((p["hi"] for p in known), default=None),
            "order": order or None,
            "header": [p["page"] for p in seg if _is_header(p)],
            "unread": [p["page"] for p in seg if p.get("lo") is None],
            "doubt": [],
        })
    gray = all(p.get("ink") is None for p in pages)
    for number, group in enumerate(groups, start=1):
        if not group["header"]:
            group["doubt"].append("掃描檔是灰階，看不出藍筆的表頭：放大每一組的第一頁與最後一頁找表頭" if gray
                                  else "沒有找到寫著噴印條件的表頭（藍筆）：放大這一組的第一頁與最後一頁確認")
        if len(group["header"]) > 1:
            first, last = group["header"]
            group["doubt"].append(f"第 {first} 頁和第 {last} 頁都像寫著噴印條件的表頭（號碼接得起來，暫列同一組）："
                                  "放大確認兩張寫的是同一個噴印條件——不同的話就是兩個條件")
        if group["lo"] is None:
            group["doubt"].append("這一組沒有讀得到的號碼：目視確認它屬於哪個條件")
        elif group["unread"]:
            pages_text = "、".join(f"第 {p} 頁" for p in group["unread"])
            group["doubt"].append(f"{pages_text}讀不到號碼，分組只是依前後頁推定：目視確認")
    # 換一個分界也一樣合理的（例如前一組由小到大、後一組由大到小，交界的那一頁放哪一組都說得通）
    for left, right in zip(groups, groups[1:]):
        a = next(k for k, p in enumerate(pages) if p["page"] == left["pages"][0])
        b = a + len(left["pages"])
        c = b + len(right["pages"])
        for shift, page in ((-1, left["pages"][-1]), (1, right["pages"][0])):
            m = b + shift
            if a < m < c and _valid(pages[a:m]) and _valid(pages[m:c]):
                other = right if shift < 0 else left
                mine = left if shift < 0 else right
                if any(_is_header(p) for p in pages[a:m]) == bool(left["header"]) and \
                        any(_is_header(p) for p in pages[m:c]) == bool(right["header"]):
                    mine["doubt"].append(f"第 {page} 頁也可能屬於相鄰的另一組"
                                         f"（第 {other['pages'][0]}–{other['pages'][-1]} 頁）：看表頭與號碼確認")
    return groups


# ---------------------------------------------------------------- 檢視圖
def render_groups_sheet(items: Sequence[tuple[Any, dict[str, Any], int]], out: Path, thumb: int = 300) -> Path:
    """分組總覽：每一頁一張縮圖，標題列的顏色代表分到哪一組，標上號碼範圍與有沒有手寫字。

    ``items``：``[(頁面影像, {"page", "lo", "hi", "ink"}, 組別), …]``（組別從 1 算起）。
    """
    from PIL import Image, ImageDraw

    from .overlay import get_font

    palette = [(0, 110, 180), (200, 60, 0), (0, 130, 70), (140, 60, 160), (180, 130, 0), (0, 140, 150),
               (170, 30, 80), (90, 90, 90)]
    font = get_font(18, cjk=True)
    tiles = []
    for img, page, group in items:
        tile = Image.fromarray(img).convert("RGB")
        tile.thumbnail((thumb, thumb))
        canvas = Image.new("RGB", (thumb + 12, tile.height + 70), "white")
        canvas.paste(tile, (6, 64))
        draw = ImageDraw.Draw(canvas)
        color = palette[(group - 1) % len(palette)]
        draw.rectangle([0, 0, canvas.width, 58], fill=color)
        span = f"{page['lo']:08d}–{page['hi']:08d}" if page.get("lo") is not None else "讀不到號碼"
        ink = page.get("ink")
        hand = "灰階" if ink is None else "表頭？" if ink >= HEADER_INK else "有手寫" if ink >= MARK_INK else ""
        draw.text((6, 4), f"第 {page['page']} 頁｜第 {group} 組 {hand}", fill="white", font=font)
        draw.text((6, 30), span, fill="white", font=font)
        draw.rectangle([0, 0, canvas.width - 1, canvas.height - 1], outline=color, width=3)
        tiles.append(canvas)
    per_row = 6
    rows = [tiles[i:i + per_row] for i in range(0, len(tiles), per_row)]
    width = max(sum(t.width for t in row) + 8 * (len(row) - 1) for row in rows)
    height = sum(max(t.height for t in row) for row in rows) + 8 * (len(rows) - 1)
    sheet = Image.new("RGB", (width, height), (235, 235, 235))
    y = 0
    for row in rows:
        x = 0
        for tile in row:
            sheet.paste(tile, (x, y))
            x += tile.width + 8
        y += max(t.height for t in row) + 8
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out


def render_counts_sheet(img: np.ndarray, records: Sequence[dict[str, Any]], page: int, out: Path,
                        scale: float = 1.0) -> Path | None:
    """把一頁的計數噴印（轉正後）排成一張圖，標上編號與工具讀到的號碼，用來逐一目視核對。

    綠色標題＝工具讀得很有把握；橘色＝把握度不高或讀不出來（一樣要看，只是更要小心）。
    """
    from PIL import Image, ImageDraw

    from .overlay import get_font
    from .strips import extract

    if not records:
        return None
    font = get_font(20, cjk=True)
    tiles = []
    for record in records:
        box = Box.from_list(record["full"]["bbox"])
        arr = extract(img, box.clip(img.shape[1], img.shape[0]), record.get("pivot"), float(record.get("angle") or 0.0))
        if record.get("mirror"):                             # 大字：鏡像印的翻正
            arr = np.ascontiguousarray(arr[::-1])
        tile = Image.fromarray(arr).convert("RGB")
        zoom = scale * (min(1.0, 640.0 / tile.width) if record.get("text") == "large" else 1.0)   # 大字很大：縮小
        if zoom != 1.0:
            tile = tile.resize((max(1, int(tile.width * zoom)), max(1, int(tile.height * zoom))), Image.LANCZOS)
        number = record.get("number") or "讀不出來"
        label = f"p{page} {record['id']}  {number}{'' if record.get('sure') else ' ？'}"
        extra = "".join(f"  {text}" for text in (SHAPES.get(record.get("shape"), ""), "倒" if record.get("flipped") else "",
                                                 "鏡像" if record.get("mirror") else "")
                        if text and text != "完整")
        canvas = Image.new("RGB", (max(tile.width + 16, 330), tile.height + 46), "white")
        canvas.paste(tile, (8, 38))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, canvas.width, 32], fill=(0, 120, 60) if record.get("sure") else (215, 120, 0))
        draw.text((8, 4), label + extra, fill="white", font=font)
        tiles.append(canvas)
    per_row = 2 if any(record.get("text") == "large" for record in records) else 4
    rows = [tiles[i:i + per_row] for i in range(0, len(tiles), per_row)]
    width = max(sum(t.width for t in row) + 10 * (len(row) - 1) for row in rows)
    height = sum(max(t.height for t in row) for row in rows) + 10 * (len(rows) - 1)
    sheet = Image.new("RGB", (width, height), (235, 235, 235))
    y = 0
    for row in rows:
        x = 0
        for tile in row:
            sheet.paste(tile, (x, y))
            x += tile.width + 10
        y += max(t.height for t in row) + 10
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out
