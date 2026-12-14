"""噴印條（測試圖形）偵測：找出頁面上每一條噴印圖形，並把它分段。

ANSER 的噴嘴測試圖形由左到右是四段::

    ┃┃┃┃┃┃┃┃┃┃  ████████  ≡≡≡≡≡≡≡≡≡≡  ┌─┬─┬─┬─┬─┬─┐
    直線區 lines  實心 solid  橫線區 hatch  噴嘴編號格線 grid（標記圖上的 T 區塊）

不同測試項目要截取的範圍不同（使用者 2026-12-09 的指示）：

* ``full``  ＝整條（直線區到噴嘴編號格線）—— OD／Resolution 用
* ``front`` ＝前段（直線區＋實心區塊＋橫線區，不含噴嘴編號格線）—— Decap 用

做法：實心區塊是整條圖形裡最穩定的部分（所有噴嘴連續擊發），先用它當定位點，
再沿著同一條水平帶，依每一直行的「墨跡比例」與「線條數」往左右分段。

Decap 測試停噴越久，起噴的頭幾條直線越容易缺漏。若只看墨跡，缺漏的噴印條會被切得比較短，
和其他條對不齊，也看不出「這裡本來應該有線」。所以各段的邊界會再用同一份報告裡
其他噴印條的相對位置（以實心區塊寬度為單位）校正：墨跡不完整時補足到應有的範圍。

另外貼上去或單獨掃描的噴印條常常是歪的：傾斜超過 ``DESKEW_MIN`` 度時，會以實心區塊中心為軸
把它轉正後再分段，切圖時也用同一個角度轉正——整份報告的噴印條才會一樣平、一樣大。

除了噴嘴測試圖形，還有一種「圖文噴印」（``kind == "content"``）：文字、QR code、實心區塊、一維條碼
排成一條的噴印樣張，Working Frequency（工作頻率）測試用的就是它::

    ABC ABC ABC ▓▓▓ ████ ┃┃▌┃▌▌┃┃
        ABC ABC ▓▓▓ ████ 1234567890      ← 旁邊常有手寫的頻率（3K、4K…）與等級（AAA A）

它沒有直線區／橫線區／噴嘴編號格線，只有「整條」（``full``）：從最左邊的字到條碼結束，不含旁邊的手寫字。
一樣以實心區塊定位；判斷依據是實心區塊左邊緊鄰一大塊墨跡（噴嘴測試圖形的左邊只有細直線）。

第三種是「計數噴印」（``kind == "count"``）：連續噴印測試在白紙上取樣的圖形——小字（半吋墨匣：同一個計數號碼
重複 4 行，偵測與讀號碼在 :mod:`anser_report.counts`）或大字（一吋墨匣：單行、一個字就是整個噴印高度，
在 :mod:`anser_report.counts_large`，紀錄多 ``"text": "large"`` 與 ``"mirror"``）。
沒有實心區塊可以定位；只有在整頁找不到前兩種圖形時才會去找它（先找小字，不是小字的取樣紙才找大字），
紀錄的格式和切圖的寫法則和其他噴印條一樣（只有 ``full``）。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np

from .geometry import Box
from .imgio import to_gray
from .job import Job, JobError

PARTS = ("lines", "solid", "hatch", "grid")
VIEWS = ("front", "full") + PARTS
PART_LABELS = {
    "front": "前段（直線區＋實心區塊＋橫線區）",
    "full": "整條",
    "lines": "直線區",
    "solid": "實心區塊",
    "hatch": "橫線區",
    "grid": "噴嘴編號格線",
}
DESKEW_MIN = 0.25       # 度：比這小的傾斜不轉（看不出來，重新取樣反而讓圖略為變軟）
DESKEW_MAX = 10.0       # 度：比這大就不是「放歪了」，交給整頁的校正處理

# ---- 直線區的判定（沒有圈選 OK／NG 時用）-----------------------------------
# 使用者的判定標準（2026-12-09）：從左數來第 1 條直線有缺失或斷線＝NG；10 條直線都完整＝OK。
# 濃度以「同一條噴印第 3–10 條直線」為 1。門檻用紙本有圈選的實際表單（54 條）校過：
# 圈 NG 的第 1 條多半 ≤ 0.53、圈 OK 的 ≥ 0.75；0.65–0.85 之間兩種都有，掃描圖分不出來，回報「?」交給人看。
LINE_COUNT = 10         # 直線區固定 10 條直線
LINE_GAP = 0.93         # 最右邊那條直線到實心區塊的距離（以線距為單位）
LINE_MISSING = 0.25     # 平均濃度低於這個比例：整條幾乎沒印出來
LINE_BROKEN = 0.65      # 低於這個比例：明顯缺失
LINE_FULL = 0.85        # 高於這個比例、而且沒有偏淡的段落：完整
ROW_WEAK, ROW_GAP, ROW_HOLE = 0.60, 0.45, 0.30   # 逐列（沿著直線）的濃度比例：偏淡／斷開／空白
LINE_STATES = {"complete": "完整", "faint": "偏淡", "broken": "缺失或斷線", "missing": "沒有印出來"}

# ---- 圖文噴印（文字＋QR code＋實心區塊＋條碼）-----------------------------------
# 距離一律以「噴印高度」（實心區塊的高）為單位：實心區塊的寬會因為條碼糊在一起而變寬，高度則很穩定。
# 實心區塊的寬／高：半吋的噴印約 0.8–1.9；一吋的噴印 X1 的實心區塊又窄又高（第一個案例 0.41，
# 原本的下限 0.4 剛好卡在邊上、有時找不到）、U2SmartONE 約 0.8
SOLID_ASPECT = (0.3, 2.5)
SOLID_NARROW = 0.4      # 比這窄的實心區塊（原本不認的）：右邊要緊接著橫線區才算噴印條
INCH_SOLID = 0.8        # 實心區塊的高度超過這麼多吋＝一吋的噴印（實測 1.0 吋；半吋的 0.5 吋）
TALL_LEFT = 0.06        # 一吋的噴印：直線區比同報告的其他噴印條長這麼多（以實心區塊的寬度為單位）就是帶到了表單的框線
GRID_UPRIGHT = 0.85     # 格線的直線：水平帶裡這個比例以上的列都有墨跡
GRID_LINES = 3          # 直線的左邊緊鄰至少這麼多條橫線才算格線的一部分
GRID_LOOK = 0.08        # 「左邊緊鄰」看多寬（以實心區塊的寬度為單位）
GRID_TRIM = 0.2         # 格線後面多帶了這麼寬以上的墨跡才修（以實心區塊的寬度為單位）
BROKEN_GAP = 0.12       # 被白線（不出墨的噴嘴）切開的實心區塊：白線不超過噴印高度的這個比例就接起來
BROKEN_TOL = 0.08       # 接起來之後，寬度與高度要和同一頁完整的實心區塊差在這個比例以內
BROKEN_SIDE = (6, 2)     # 實心區塊左邊第 2–6 個像素（300 dpi）：直線區和實心區塊之間的空隙
BROKEN_FILL = 0.45      # 接起來的範圍裡，至少這個比例的列是墨跡
CONTENT_GAP = 0.22      # 圖形內部各元素之間的空白不會超過這個寬度；比這寬＝這條噴印結束（旁邊是手寫字）
CONTENT_MIN = 2.5       # 整條至少這麼長（不然只是剛好挨著別的東西的實心區塊）
CONTENT_TOL = 0.12      # 同頁的圖文噴印，左右端的相對位置相差在這以內算一致
CONTENT_SHORT = 0.96    # 實心區塊比同頁其他條矮超過這個比例＝這一條的上緣或下緣被紙邊切掉了（貼著紙邊印的第一條）
HAND_SATURATION = 60    # 手寫字（藍筆、紅筆）的彩度門檻（最大通道 − 最小通道）；印出來的黑墨遠低於這個值

_ALIASES = {
    "前段": "front", "前面": "front", "整條": "full", "全部": "full", "all": "full",
    "直線": "lines", "直線區": "lines", "實心": "solid", "實心區塊": "solid",
    "橫線": "hatch", "橫線區": "hatch", "格線": "grid", "ladder": "grid", "t": "grid",
}


@dataclass
class Strip:
    """一條噴印圖形。座標皆為頁面像素。"""

    solid: Box
    lines: Box | None = None
    hatch: Box | None = None
    grid: Box | None = None
    front: Box | None = None
    full: Box | None = None
    notes: list[str] = field(default_factory=list)
    # 以實心區塊寬度為單位的相對位置（供同報告的噴印條互相校正）
    rel: dict[str, float] = field(default_factory=dict)
    # 傾斜角（度，正值＝右端較低）。不為 0 時，以上方框都是「以 pivot 為軸轉正之後」的座標
    angle: float = 0.0
    pivot: tuple[float, float] | None = None
    # 直線區的判定（見 check_lines）；沒有量時為 None
    check: dict[str, Any] | None = None
    # 圖形的種類：nozzle＝噴嘴測試圖形；content＝圖文噴印（文字＋QR code＋條碼，只有 full）
    kind: str = "nozzle"
    # 圖文噴印：這一條自己量到的墨跡範圍（不含旁邊的手寫字）
    extent: Box | None = None
    # 一吋的噴印（實心區塊一吋高）：表單上排得很滿，左右都挨著框線，範圍的修正比半吋的嚴
    tall: bool = False

    def box(self, part: str) -> Box | None:
        return getattr(self, part)


def ink_mask(img: np.ndarray) -> np.ndarray:
    """墨跡遮罩（0/1）：比紙張明顯深，或明顯帶色（黃、青等淺色墨水也算）。"""
    if img.ndim == 3:
        low = img.min(axis=2)
        high = img.max(axis=2)
    else:
        low = high = img
    paper = float(np.percentile(high[:: max(1, high.shape[0] // 400), :: max(1, high.shape[1] // 400)], 90))
    paper = max(paper, 120.0)
    return (low.astype(np.float32) < 0.62 * paper).astype(np.uint8)


def colored_mask(img: np.ndarray, ink: np.ndarray | None = None) -> np.ndarray | None:
    """明顯帶色的墨跡（0/1）：藍筆、紅筆寫的字。灰階影像回傳 None。

    印出來的黑墨在掃描圖上是中性的深灰；表單上的手寫字多半是藍筆。找圖文噴印的範圍時，
    把帶色的墨跡排除，旁邊手寫的頻率與等級就不會被算進圖形裡。
    """
    if img.ndim != 3:
        return None
    ink = ink_mask(img) if ink is None else ink
    spread = img.max(axis=2).astype(np.int16) - img.min(axis=2).astype(np.int16)
    colored = ((spread > HAND_SATURATION) & (ink > 0)).astype(np.uint8)
    return cv2.dilate(colored, np.ones((3, 3), np.uint8))       # 連筆畫邊緣較淡的一圈一起算


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """布林陣列中連續為真的區段 [(起, 迄))。"""
    if flags.size == 0:
        return []
    padded = np.concatenate([[0], flags.astype(np.int8), [0]])
    change = np.flatnonzero(np.diff(padded))
    return [(int(change[i]), int(change[i + 1])) for i in range(0, len(change), 2)]


def _merge(runs: Sequence[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in runs:
        if out and a - out[-1][1] <= gap:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def find_solids(ink: np.ndarray, dpi: float = 300.0) -> list[Box]:
    """找實心區塊：填滿的深色矩形，邊長約 0.25–1.3 吋。回傳由上到下、由左到右排序的方框。"""
    # 用「局部墨跡密度」找：實心區塊的密度接近 1（少數噴嘴不出墨劃出的細白線不影響），
    # 橫線區約 0.3–0.6、直線區約 0.2–0.3，不會被誤認。
    k = max(9, int(round(41 * dpi / 300.0))) | 1
    density = cv2.boxFilter(ink.astype(np.float32), -1, (k, k), borderType=cv2.BORDER_CONSTANT)
    core = (density >= 0.85).astype(np.uint8)
    n, _, stats, _ = cv2.connectedComponentsWithStats(core, connectivity=8)
    lo, hi = 0.22 * dpi, 1.35 * dpi
    height, width = ink.shape
    found: list[Box] = []
    rejected: list[Box] = []
    for i in range(1, n):
        x0, y0, w, h, _ = (int(v) for v in stats[i])
        x1, y1 = x0 + w, y0 + h
        # 密度門檻讓核心比實際區塊小一圈：逐列／逐行往外推到墨跡結束
        reach = k
        for _ in range(reach):
            if y0 > 0 and ink[y0 - 1, x0:x1].mean() >= 0.6:
                y0 -= 1
            else:
                break
        for _ in range(reach):
            if y1 < height and ink[y1, x0:x1].mean() >= 0.6:
                y1 += 1
            else:
                break
        for _ in range(reach):
            if x0 > 0 and ink[y0:y1, x0 - 1].mean() >= 0.6:
                x0 -= 1
            else:
                break
        for _ in range(reach):
            if x1 < width and ink[y0:y1, x1].mean() >= 0.6:
                x1 += 1
            else:
                break
        w, h = x1 - x0, y1 - y0
        if not (lo <= w <= hi and lo <= h <= hi) or not SOLID_ASPECT[0] <= w / h <= SOLID_ASPECT[1]:
            rejected.append(Box(x0, y0, x1, y1))
            continue
        if ink[y0:y1, x0:x1].mean() < 0.9:
            rejected.append(Box(x0, y0, x1, y1))
            continue
        found.append(Box(x0, y0, x1, y1))
    found += _broken_solids(ink, found, rejected)
    found.sort(key=lambda b: (b.y0, b.x0))
    return found


def _broken_solids(ink: np.ndarray, found: Sequence[Box], rejected: Sequence[Box]) -> list[Box]:
    """很多噴嘴不出墨的噴印條：實心區塊被一道道橫向的白線切成好幾段，密度不夠、找不到。

    同一頁有完整的實心區塊當範本時才找：寬度和範本一樣、上下把「被白線隔開的墨跡」接起來之後高度也和範本一樣，
    才算（寧可不認，不可認錯）。
    """
    if not found or not rejected:
        return []
    width = float(np.median([b.w for b in found]))
    height = float(np.median([b.h for b in found]))
    gap = max(3, int(BROKEN_GAP * height))
    limit = ink.shape[0]
    out: list[Box] = []
    for box in sorted(rejected, key=lambda b: -b.w * b.h):
        if abs(box.w - width) > BROKEN_TOL * width or box.h > (1 + BROKEN_TOL) * height:
            continue
        # 這一列橫跨整個寬度都是墨跡，而且左邊緊鄰的空隙（直線區和實心區塊之間）沒有墨跡——
        # 表單的橫線也橫跨整個寬度，但它會一路畫過去
        side = ink[:, max(0, box.x0 - BROKEN_SIDE[0]):max(1, box.x0 - BROKEN_SIDE[1])].mean(axis=1) >= 0.3
        side = np.convolve(side.astype(np.uint8), np.ones(5, dtype=np.uint8), mode="same") > 0   # 橫線的上下緣也算
        rows = (ink[:, box.x0:box.x1].mean(axis=1) >= 0.6) & ~side
        y0, y1 = box.y0, box.y1
        miss = 0
        while y0 > 0 and miss <= gap and y1 - y0 <= 1.3 * height:  # 往上接：白線不超過 gap 列
            y0 -= 1
            miss = 0 if rows[y0] else miss + 1
        y0 += miss
        miss = 0
        while y1 < limit and miss <= gap and y1 - y0 <= 1.3 * height:
            miss = 0 if rows[y1] else miss + 1
            y1 += 1
        y1 -= miss
        merged = Box(box.x0, y0, box.x1, y1)
        if abs(merged.h - height) > BROKEN_TOL * height or rows[y0:y1].mean() < BROKEN_FILL:
            continue
        if any(_overlap(merged, other) for other in list(found) + out):
            continue
        out.append(merged)
    return out


def _overlap(a: Box, b: Box) -> bool:
    return a.x0 < b.x1 and b.x0 < a.x1 and a.y0 < b.y1 and b.y0 < a.y1


def _columns(ink: np.ndarray, band: tuple[int, int], x0: int, x1: int) -> tuple[np.ndarray, np.ndarray]:
    """水平帶內每一直行的 (墨跡比例, 線條數)。"""
    sub = ink[band[0]:band[1], x0:x1].astype(np.int8)
    fill = sub.mean(axis=0) if sub.size else np.zeros(max(0, x1 - x0))
    lines = (np.diff(sub, axis=0) == 1).sum(axis=0) + sub[0] if sub.shape[0] > 1 else sub.sum(axis=0)
    return fill, lines


def _grid_end(sub: np.ndarray, lines: np.ndarray, start: int, stop: int, bw: int) -> int | None:
    """噴嘴編號格線真正的右端（``sub``＝水平帶裡的墨跡，``lines``＝每一直行的線條數；回傳直行的位置）。

    格線是一格一格的：每一格的右邊都有一條由上到下的直線，直線的左邊緊鄰好幾條橫線。
    表單的框線、旁邊手寫的字雖然挨著格線（墨跡沒有斷開），但左邊沒有橫線——最後一條「左邊有橫線」的直線就是格線的右端。
    """
    wide = cv2.dilate(sub, np.ones((1, 5), np.uint8))           # 直線略斜、斷續時也算
    upright = wide.mean(axis=0) >= GRID_UPRIGHT
    look = max(6, int(GRID_LOOK * bw))
    end = None
    for a, b in _runs(upright[start:stop]):
        a, b = start + a, start + b
        left = lines[max(start, a - look):a]
        if len(left) and float(np.median(left)) >= GRID_LINES:
            end = b
    return end


def _segment(ink: np.ndarray, solid: Box, trim: bool = False) -> Strip:
    """沿著實心區塊所在的水平帶，往右找橫線區、噴嘴編號格線，往左找直線區。

    ``trim``：格線的右邊挨著別的墨跡時，退回格線真正的右端（一吋的噴印很長，會一路排到表單右邊的欄位）。
    """
    h, w = ink.shape
    bw, bh = solid.w, solid.h
    inset = max(2, int(0.04 * bh))
    band = (solid.y0 + inset, solid.y1 - inset)
    strip = Strip(solid=solid)
    small_gap = max(3, int(0.3 * bw))           # 各段之間的間隙不會超過這個寬度
    big_gap = max(small_gap + 1, int(0.45 * bw))   # 比這更寬的空白＝噴印條結束
    dense = max(8.0, 0.07 * (band[1] - band[0]))   # 橫線區：一直行裡至少有這麼多條線

    # ---- 右側：橫線區 → 噴嘴編號格線 -----------------------------------
    right0 = solid.x1
    right1 = min(w, solid.x1 + 14 * bw)
    fill, lines = _columns(ink, band, right0, right1)
    inked = _runs(fill >= 0.02)
    hatch_runs = _merge(_runs((lines >= dense) & (fill < 0.9)), max(3, int(0.03 * bw)))
    hatch_runs = [r for r in hatch_runs if r[1] - r[0] >= 0.35 * bw and r[0] <= small_gap]
    cursor = 0
    if hatch_runs:
        a, b = hatch_runs[0]
        # 橫線區兩端常有一條直線收邊：把緊鄰的墨跡一併算進來
        for ia, ib in inked:
            if ia <= a <= ib:
                a = min(a, ia) if a - ia <= 4 else a
            if ia < b <= ib and ib - b <= 4:
                b = ib
        strip.hatch = Box(right0 + a, solid.y0, right0 + b, solid.y1)
        cursor = b
    # 橫線區之後、隔一小段空白才開始的墨跡＝噴嘴編號格線；一路延伸到出現大片空白為止
    rest = [r for r in inked if r[0] >= cursor + 1]
    if rest and rest[0][0] - cursor <= small_gap:
        ga, gb = rest[0]
        for ra, rb in rest[1:]:
            if ra - gb > big_gap:
                break
            gb = rb
        if trim:
            end = _grid_end(ink[band[0]:band[1], right0:right1], lines, ga, gb, bw)
            if end is not None and gb - end > GRID_TRIM * bw and end - ga >= 1.5 * bw:
                gb = end
        if gb - ga >= 1.5 * bw:
            strip.grid = Box(right0 + ga, solid.y0, right0 + gb, solid.y1)

    # ---- 左側：直線區 ---------------------------------------------------
    left0 = max(0, solid.x0 - 3 * bw)
    fill, _ = _columns(ink, band, left0, solid.x0)
    inked = _runs(fill >= 0.05)
    edge = solid.x0 - left0
    start = None
    for a, b in reversed(inked):
        gap = (edge if start is None else start) - b
        if gap > (small_gap if start is None else big_gap):
            break
        if b - a > 0.3 * bw:                       # 不是細線（例如另一個實心區塊或表格線）：停
            break
        start = a
    if start is not None and edge - start >= 0.2 * bw:
        strip.lines = Box(left0 + start, solid.y0, solid.x0, solid.y1)

    if strip.lines is not None:
        strip.rel["left"] = (solid.x0 - strip.lines.x0) / bw
    if strip.hatch is not None:
        strip.rel["hatch_end"] = (strip.hatch.x1 - solid.x1) / bw
    if strip.grid is not None:
        strip.rel["grid_start"] = (strip.grid.x0 - solid.x1) / bw
        strip.rel["grid_end"] = (strip.grid.x1 - solid.x1) / bw
    return strip


def _content(ink: np.ndarray, solid: Box, foreign: np.ndarray | None = None) -> Strip | None:
    """以實心區塊為定位點，找「圖文噴印」（文字、QR code、條碼排成一條）的範圍；不是的話回傳 None。

    ``foreign`` 是不屬於這條噴印的墨跡（帶色的手寫字，見 :func:`colored_mask`），量範圍時先排除。
    判斷依據：實心區塊左邊緊鄰一大塊墨跡（QR code、文字）。噴嘴測試圖形的左邊是細直線或空白，不會符合。
    """
    h, w = ink.shape
    bw, bh = solid.w, solid.h
    inset = max(2, int(0.04 * bh))
    rows = slice(solid.y0 + inset, solid.y1 - inset)
    own = ink[rows]
    if foreign is not None:
        own = own & (1 - foreign[rows])
    fill = own.mean(axis=0) if own.size else np.zeros(w)

    # 緊鄰實心區塊左邊（間隙不超過 0.3 個區塊寬）要有一塊「寬」的墨跡；細直線每條只有幾個像素寬
    reach = max(3, int(0.3 * bw))
    near = [(a, b) for a, b in _merge(_runs(fill[:solid.x0] >= 0.05), 2) if solid.x0 - b <= reach]
    if not any(b - a > 0.3 * bw for a, b in near):
        return None

    # 從實心區塊往左右延伸：元素之間的小空白併進來，遇到大片空白（之後才是手寫字或別的東西）就停
    gap = max(4, int(round(CONTENT_GAP * bh)))
    x0 = x1 = None
    for a, b in _merge(_runs(fill >= 0.02), gap):
        if a < solid.x1 and b > solid.x0:
            x0, x1 = a, b
            break
    if x0 is None or x1 - x0 < CONTENT_MIN * max(bw, bh):
        return None

    mask = ink if foreign is None else ink & (1 - foreign)
    y0, y1 = _rows_extent(mask, x0, x1, solid.y0, solid.y1, max(4, int(0.14 * bh)))
    strip = Strip(solid=solid, kind="content", extent=Box(x0, y0, x1, y1))
    strip.rel["c_left"] = (solid.x0 - x0) / bh
    strip.rel["c_right"] = (x1 - solid.x0) / bh
    return strip


def rotate_about(arr: np.ndarray, pivot: Sequence[float], angle: float,
                 interpolation: int = cv2.INTER_NEAREST, border: int = cv2.BORDER_CONSTANT) -> np.ndarray:
    """以 ``pivot`` 為軸旋轉影像，把傾斜 ``angle`` 度（正值＝右端較低）的內容轉正。大小不變。"""
    matrix = cv2.getRotationMatrix2D((float(pivot[0]), float(pivot[1])), float(angle), 1.0)
    h, w = arr.shape[:2]
    return cv2.warpAffine(arr, matrix, (w, h), flags=interpolation, borderMode=border)


def to_page(points: Sequence[Sequence[float]], pivot: Sequence[float], angle: float) -> list[tuple[float, float]]:
    """把「轉正後」座標系的點換回原本頁面上的位置。"""
    matrix = cv2.getRotationMatrix2D((float(pivot[0]), float(pivot[1])), -float(angle), 1.0)
    return [(float(matrix[0, 0] * x + matrix[0, 1] * y + matrix[0, 2]),
             float(matrix[1, 0] * x + matrix[1, 1] * y + matrix[1, 2])) for x, y in points]


def extract(img: np.ndarray, box: Box, pivot: Sequence[float] | None = None, angle: float = 0.0) -> np.ndarray:
    """切出方框的影像；``angle`` 不為 0 時先以 ``pivot`` 為軸轉正（只處理方框附近，不必旋轉整頁）。"""
    h, w = img.shape[:2]
    box = box.clip(w, h)
    if not angle or pivot is None:
        return img[box.y0:box.y1, box.x0:box.x1]
    far = max(abs(box.x0 - pivot[0]), abs(box.x1 - pivot[0]), abs(box.y0 - pivot[1]), abs(box.y1 - pivot[1]))
    margin = int(np.ceil(far * abs(np.tan(np.radians(angle))))) + 6
    roi = box.expand(margin).clip(w, h)
    patch = rotate_about(np.ascontiguousarray(img[roi.y0:roi.y1, roi.x0:roi.x1]),
                         (pivot[0] - roi.x0, pivot[1] - roi.y0), angle,
                         interpolation=cv2.INTER_CUBIC, border=cv2.BORDER_REPLICATE)
    return patch[box.y0 - roi.y0:box.y1 - roi.y0, box.x0 - roi.x0:box.x1 - roi.x0]


def _edge_slope(gray: np.ndarray, xs: np.ndarray, y_edge: int, reach: int, half: float,
                from_above: bool) -> float | None:
    """實心區塊某一條水平邊的斜率（dy/dx）：每一直行找灰階穿過 ``half`` 的次像素位置，再擬合直線。"""
    lo, hi = y_edge - reach, y_edge + reach
    if lo < 0 or hi > gray.shape[0] or xs.size < 12:
        return None
    profile = gray[lo:hi, xs[0]:xs[-1] + 1].astype(np.float32)
    if not from_above:
        profile = profile[::-1]                             # 一律由紙走向墨
    inked = profile < half
    first = inked.argmax(axis=0)
    ok = inked.any(axis=0) & (first > 0)
    if int(ok.sum()) < 12:
        return None
    cols = np.flatnonzero(ok)
    before, after = profile[first[cols] - 1, cols], profile[first[cols], cols]
    pos = first[cols] - 1 + (before - half) / np.maximum(before - after, 1e-3)
    y = lo + pos if from_above else hi - 1 - pos
    x = xs[cols].astype(np.float64)
    slope, offset = np.polyfit(x, y, 1)
    residual = y - (slope * x + offset)
    keep = np.abs(residual) <= max(0.75, 2.0 * float(residual.std()))
    if int(keep.sum()) >= 12:
        slope, offset = np.polyfit(x[keep], y[keep], 1)
    return float(slope)


def strip_angle(gray: np.ndarray, strip: Strip) -> float | None:
    """噴印條長軸的傾斜角（度，正值＝右端較低）；量不準時回傳 None。

    量實心區塊的上緣與下緣：它一定印得滿，邊緣又直，用灰階內插可以量到次像素。
    橫線區與噴嘴編號格線的線條是設計成斜的（每條線由左到右差一個噴嘴），不能拿來量；
    直線區的直線方向則可能和長軸不垂直（噴頭或掃描進紙有偏斜時），看起來明顯的是長軸歪不歪。
    """
    solid = strip.solid
    reach = max(6, int(0.1 * solid.h))
    inset = max(2, int(0.08 * solid.w))
    xs = np.arange(solid.x0 + inset, solid.x1 - inset)
    if xs.size < 12 or solid.h <= 4 * reach:
        return None
    inner = gray[solid.y0 + reach:solid.y1 - reach, xs[0]:xs[-1] + 1]
    around = gray[max(0, solid.y0 - 4 * reach):solid.y1 + 4 * reach, max(0, solid.x0 - solid.w):solid.x1 + solid.w]
    dark, paper = float(np.median(inner)), float(np.percentile(around, 95))
    if paper - dark < 40:
        return None
    half = (dark + paper) / 2.0
    top = _edge_slope(gray, xs, solid.y0, reach, half, from_above=True)
    bottom = _edge_slope(gray, xs, solid.y1, reach, half, from_above=False)
    if top is None or bottom is None:
        return None
    top, bottom = float(np.degrees(np.arctan(top))), float(np.degrees(np.arctan(bottom)))
    if abs(top - bottom) > 0.35:                            # 上下緣說法不一：不可靠，寧可不轉
        return None
    return round((top + bottom) / 2.0, 2)


def _envelope_slope(mask: np.ndarray, box: Box, top: bool) -> tuple[float, int] | None:
    """方框內墨跡「外緣」的斜率（dy/dx）與落在外緣上的直行數；``top``＝上緣，否則下緣。

    圖文噴印的上緣是一整排等高的元素（條碼、實心區塊、大字的頂端），下緣則是字的基線與條碼數字：
    每一直行取最外側的墨跡，反覆丟掉離擬合線太遠（在圖形內側）的點，剩下的就是外緣。
    """
    sub = mask[box.y0:box.y1, box.x0:box.x1]
    cols = np.flatnonzero(sub.any(axis=0))
    if cols.size < 60:
        return None
    column = sub[:, cols] > 0
    pos = column.argmax(axis=0) if top else sub.shape[0] - 1 - column[::-1].argmax(axis=0)
    x, y = cols.astype(np.float64), pos.astype(np.float64)
    inward = 1.0 if top else -1.0                              # 內側的點：上緣往下（y 較大）、下緣往上
    keep = np.ones(len(x), dtype=bool)
    slope = offset = 0.0
    for _ in range(12):
        slope, offset = np.polyfit(x[keep], y[keep], 1)
        residual = (y - (slope * x + offset)) * inward
        limit = max(1.5, float(np.percentile(residual[keep], 60)))
        chosen = residual <= limit
        if int(chosen.sum()) < 60 or bool((chosen == keep).all()):
            break
        keep = chosen
    on_edge = np.abs(y - (slope * x + offset)) <= 1.5
    if int(on_edge.sum()) < 60 or np.ptp(x[on_edge]) < 0.4 * box.w:
        return None
    slope, offset = np.polyfit(x[on_edge], y[on_edge], 1)
    return float(slope), int(on_edge.sum())


def content_angle(mask: np.ndarray, strip: Strip) -> float | None:
    """圖文噴印長軸的傾斜角（度，正值＝右端較低）；量不準時回傳 None。

    實心區塊只有一小塊，用它的邊緣量角度誤差太大（同一頁各條會差到 0.3°）；
    圖文噴印有十倍長的上緣與下緣可以量，各條量出來的角度才會一致。
    """
    extent = strip.extent
    if extent is None:
        return None
    reach = max(6, int(0.15 * strip.solid.h))
    box = Box(extent.x0, extent.y0 - reach, extent.x1, extent.y1 + reach).clip(mask.shape[1], mask.shape[0])
    found = [edge for edge in (_envelope_slope(mask, box, True), _envelope_slope(mask, box, False)) if edge]
    if not found:
        return None
    # 上緣（第一排噴嘴印出來的直邊）通常比下緣（字的基線、條碼數字，高低不一）可靠：採用落在外緣上的直行較多的那一邊
    slope, _ = max(found, key=lambda edge: edge[1])
    return round(float(np.degrees(np.arctan(slope))), 2)


def _solid_near(ink: np.ndarray, approx: Box, dpi: float) -> Box | None:
    """在 ``approx`` 附近重新找實心區塊（轉正之後它的外框會略有不同）。"""
    h, w = ink.shape
    win = approx.expand(int(0.6 * max(approx.w, approx.h))).clip(w, h)
    found = find_solids(np.ascontiguousarray(ink[win.y0:win.y1, win.x0:win.x1]), dpi)
    if not found:
        return None
    cx, cy = (approx.x0 + approx.x1) / 2 - win.x0, (approx.y0 + approx.y1) / 2 - win.y0
    best = min(found, key=lambda b: abs((b.x0 + b.x1) / 2 - cx) + abs((b.y0 + b.y1) / 2 - cy))
    return Box(best.x0 + win.x0, best.y0 + win.y0, best.x1 + win.x0, best.y1 + win.y0)


def _is_strip(strip: Strip) -> bool:
    """確實是噴印條：右邊有橫線區或格線、或左邊有直線區。

    又窄又高的實心區塊（寬／高不到 ``SOLID_NARROW``，一吋的 X1 才有）要右邊緊接著橫線區才算——
    一般文件上的長條圖、粗框線也是又窄又高的深色塊，旁邊剛好有幾條直線就會被誤認。
    """
    if strip.solid.w < SOLID_NARROW * strip.solid.h:
        return strip.hatch is not None
    return strip.hatch is not None or strip.grid is not None or strip.lines is not None


def _smooth_rows(values: np.ndarray, size: int = 3) -> np.ndarray:
    """沿著直線方向做移動平均（兩端以邊緣值補齊，才不會把頭尾誤判成偏淡）。"""
    if len(values) < size:
        return values
    pad = size // 2
    padded = np.concatenate([np.repeat(values[:1], pad), values, np.repeat(values[-1:], pad)])
    return np.convolve(padded, np.ones(size) / size, mode="valid")


def _line_state(strength: float, weak: float, gap: float, hole: bool, first: bool) -> str:
    if strength < LINE_MISSING:
        return "missing"
    if strength < LINE_BROKEN or gap >= 0.08 or hole:
        return "broken"
    if not first:                       # 其他直線：只要沒有明顯斷開就算完整（有些直線本來就比較淡）
        return "complete"
    return "complete" if strength >= LINE_FULL and weak <= 0.05 else "faint"


def check_lines(gray: np.ndarray, strip: Strip) -> dict[str, Any]:
    """量直線區 10 條直線各自印得完不完整，並依判定標準給出 OK／NG／?。

    ``gray`` 是整頁的灰階影像；歪的噴印條會先轉正再量。回傳::

        {"verdict": "NG", "first": "broken", "states": [...10...], "strength": [...10...],
         "weak": [...10...], "found": 10, "reason": "第 1 條直線缺失或斷線（濃度 53%…）"}

    判定標準（使用者 2026-12-09）：第 1 條有缺失或斷線＝NG；第 1 條完整、但第 2–10 條有缺失或斷線也算 NG
    （很少見）；10 條都完整＝OK。``verdict`` 為 "?" 表示掃描圖上分不出來（第 1 條只是偏淡、沒有明顯斷開），
    要由人放大確認。
    """
    solid = strip.solid
    bw, bh = solid.w, solid.h
    unknown = {"verdict": "?", "first": None, "states": [], "strength": [], "weak": [], "found": 0}
    reach = int(round(1.12 * bw))
    box = Box(max(0, solid.x0 - reach), solid.y0, solid.x0, solid.y1)
    if box.w < 0.6 * bw or bh < 12:
        return {**unknown, "reason": "直線區超出頁面，無法判定"}
    patch = extract(gray, box, strip.pivot, strip.angle).astype(np.float32)
    if patch.ndim == 3:
        patch = patch.mean(axis=2)
    paper = float(np.percentile(patch, 95))
    dark = np.clip(paper - patch, 0.0, None)
    inset = max(2, int(round(0.03 * bh)))
    band = dark[inset:bh - inset, :max(1, box.w - 2)]          # 緊貼實心區塊的 2 像素不看
    profile = band.mean(axis=0)
    edge = box.w                                               # 實心區塊左緣在這張小圖裡的 x

    # ---- 找出看得清楚的直線，推算線距，再排出 10 條直線各自的位置 ----------
    top = float(np.sort(profile)[-max(3, len(profile) // 12):].mean()) if len(profile) else 0.0
    floor = max(6.0, 0.3 * top)
    peaks: list[int] = []
    for x in range(1, len(profile) - 1):
        if profile[x] >= floor and profile[x] >= profile[x - 1] and profile[x] > profile[x + 1]:
            if peaks and x - peaks[-1] <= 3:
                if profile[x] > profile[peaks[-1]]:
                    peaks[-1] = x
            else:
                peaks.append(x)
    if len(peaks) < 4:
        return {**unknown, "found": len(peaks), "reason": "直線區看不到足夠的直線，無法判定（請放大確認）"}
    gaps = np.diff(peaks)
    pitch = float(np.median(gaps))
    regular = [g for g in gaps if 0.75 * pitch <= g <= 1.25 * pitch]
    pitch = float(np.mean(regular)) if regular else pitch
    if not 0.06 * bw <= pitch <= 0.14 * bw:
        return {**unknown, "found": len(peaks), "reason": "直線區的線距不像噴嘴測試圖形，無法判定（請放大確認）"}
    anchor = peaks[-1]                                         # 最靠近實心區塊的那條
    k0 = max(0, int(round((edge - anchor) / pitch - LINE_GAP)))   # 它右邊還缺了幾條（通常是 0）
    assigned: dict[int, int] = {}                              # k（從實心區塊往左數，0 起算）→ x
    for x in peaks:
        k = k0 + int(round((anchor - x) / pitch))
        if 0 <= k < LINE_COUNT and abs((anchor - x) - (k - k0) * pitch) <= 0.3 * pitch:
            if k not in assigned or profile[x] > profile[assigned[k]]:
                assigned[k] = x
    if len(assigned) >= 2:                                     # 用找到的直線重新擬合位置與線距
        ks = np.array(sorted(assigned), dtype=np.float64)
        xs = np.array([assigned[int(k)] for k in ks], dtype=np.float64)
        slope, origin = np.polyfit(ks, xs, 1)
        if 0.8 * pitch <= -slope <= 1.2 * pitch:
            pitch = float(-slope)
        else:
            origin = anchor + k0 * pitch
    else:
        origin = anchor + k0 * pitch
    half = max(1, int(round(0.3 * pitch)))
    centers: list[int] = []
    for number in range(LINE_COUNT):                           # number 0＝最左邊（第 1 條）
        k = LINE_COUNT - 1 - number
        if k in assigned:
            centers.append(assigned[k])
            continue
        x = int(round(origin - k * pitch))
        a, b = max(0, x - half), min(len(profile), x + half + 1)
        centers.append(a + int(np.argmax(profile[a:b])) if b > a else x)

    # ---- 沿著每條直線逐列量濃度 ---------------------------------------------
    w = max(1, int(round(0.2 * pitch)))
    columns = []
    for c in centers:
        a, b = max(0, c - w), min(band.shape[1], c + w + 1)
        columns.append(band[:, a:b].max(axis=1) if b > a else np.zeros(band.shape[0], np.float32))
    per = np.stack(columns, axis=1)                            # (列數, 10)
    reference = float(np.median(per[:, 2:]))                   # 第 3–10 條：起噴的問題影響不到的直線
    if reference < 12:
        return {**unknown, "found": len(assigned), "reason": "直線太淡，無法判定（請放大確認）"}
    states, strength, weak = [], [], []
    first_hole = False
    for number in range(LINE_COUNT):
        ratio = per[:, number] / reference
        smooth = _smooth_rows(ratio)
        s_mean = float(ratio.mean())
        w_frac = float((smooth < ROW_WEAK).mean())
        g_frac = float((smooth < ROW_GAP).mean())
        hole = bool(smooth.min() < ROW_HOLE)
        if number == 0:
            first_hole = hole or g_frac >= 0.08
        states.append(_line_state(s_mean, w_frac, g_frac, hole, first=number == 0))
        strength.append(round(s_mean, 2))
        weak.append(round(w_frac, 2))

    first = states[0]
    others_bad = [n + 1 for n, state in enumerate(states) if n and state != "complete"]
    others = f"第 {'、'.join(str(n) for n in others_bad)} 條直線有缺失或斷線" if others_bad else ""
    detail = f"濃度為其他直線的 {strength[0]:.0%}，{weak[0]:.0%} 的長度偏淡"
    if first == "missing":
        verdict, reason = "NG", f"第 1 條直線幾乎沒有印出來（濃度只有其他直線的 {strength[0]:.0%}）"
    elif first == "broken":
        verdict = "NG"
        what = "有斷開的地方" if first_hole and strength[0] >= LINE_BROKEN else "有缺失"
        reason = f"第 1 條直線{what}（{detail}）"
    elif others_bad:                                           # 第 1 條沒有明顯問題，但別條有：也算 NG（很少見）
        verdict = "NG"
        reason = f"{others}（第 1 條直線{'完整' if first == 'complete' else '偏淡'}）"
    elif first == "complete":
        verdict, reason = "OK", "10 條直線都完整"
    else:
        verdict = "?"
        reason = f"第 1 條直線偏淡但沒有明顯斷開（{detail}）；掃描圖上分不出來，請放大確認"
    if others_bad and first in ("missing", "broken"):
        reason += f"；{others}"
    return {"verdict": verdict, "first": first, "states": states, "strength": strength, "weak": weak,
            "found": len(assigned), "reason": reason}


def strip_mask(ink: np.ndarray, strip: Strip) -> np.ndarray:
    """這條噴印條所用的墨跡遮罩：歪的就是轉正後的那一張。"""
    if not strip.angle or strip.pivot is None:
        return ink
    return rotate_about(ink, strip.pivot, strip.angle)


def _neutral(color: np.ndarray, box: Box) -> bool:
    """方框裡的墨跡是不是中性的深色（黑、灰）；彩色墨水印的圖形不能用顏色來分辨手寫字。"""
    patch = color[box.y0:box.y1, box.x0:box.x1].astype(np.int16)
    if patch.size == 0:
        return False
    return float(np.median(patch.max(axis=2) - patch.min(axis=2))) < 0.6 * HAND_SATURATION


def _find_contents(ink: np.ndarray, solids: Sequence[Box], segments: dict[Box, Strip], dpi: float,
                   gray: np.ndarray | None, color: np.ndarray | None) -> list[tuple[Box, Strip]]:
    """找出頁面上的圖文噴印，回傳 [(原本頁面上的實心區塊, 噴印條)]。

    由大的實心區塊先看：糊在一起的條碼也會被當成（比較小的）實心區塊，
    只要它落在已經找到的圖文噴印範圍裡，就不再另外處理。
    """
    foreign = colored_mask(color, ink) if color is not None and color.ndim == 3 else None
    found: list[tuple[Box, Strip]] = []
    for solid in sorted(solids, key=lambda b: -b.area):
        if any(_covers(other, solid) for _, other in found):
            continue
        if segments[solid].hatch is not None:                  # 右邊有橫線區：一定是噴嘴測試圖形
            continue
        mine = foreign if foreign is not None and _neutral(color, solid) else None
        strip = _content(ink, solid, mine)
        if strip is None:
            continue
        angle = content_angle(ink if mine is None else ink & (1 - mine), strip)
        if angle is None and gray is not None:
            angle = strip_angle(gray, strip)
        if angle is not None and DESKEW_MIN <= abs(angle) <= DESKEW_MAX:
            pivot = (solid.cx, solid.cy)
            level = rotate_about(ink, pivot, angle)
            again = _solid_near(level, solid, dpi)
            turned = None if mine is None else rotate_about(mine, pivot, angle)
            candidate = _content(level, again, turned) if again is not None else None
            if candidate is not None:
                candidate.angle, candidate.pivot = float(angle), pivot
                strip = candidate
        found.append((solid, strip))
    return found


def _covers(strip: Strip, solid: Box) -> bool:
    """實心區塊的中心是不是落在這條圖文噴印的範圍裡。"""
    extent = strip.extent
    if extent is None:
        return False
    cx, cy = solid.cx, solid.cy
    if strip.angle and strip.pivot is not None:                # extent 是轉正後的座標
        matrix = cv2.getRotationMatrix2D((float(strip.pivot[0]), float(strip.pivot[1])), float(strip.angle), 1.0)
        cx, cy = (float(matrix[0, 0] * cx + matrix[0, 1] * cy + matrix[0, 2]),
                  float(matrix[1, 0] * cx + matrix[1, 1] * cy + matrix[1, 2]))
    return extent.x0 <= cx < extent.x1 and extent.y0 <= cy < extent.y1


def analyse(ink: np.ndarray, dpi: float = 300.0, gray: np.ndarray | None = None,
            color: np.ndarray | None = None) -> list[Strip]:
    """找出一頁的噴印條並分段（還沒決定 front／full，見 :func:`regularize`）。

    有給灰階影像 ``gray`` 時，歪的噴印條會先轉正再分段（紀錄在 ``angle``／``pivot``），
    並量直線區的 10 條直線（紀錄在 ``check``，見 :func:`check_lines`）。
    有給彩色影像 ``color`` 時，圖文噴印的範圍會排除帶色的手寫字。
    """
    solids = find_solids(ink, dpi)
    tall = {solid: solid.h >= INCH_SOLID * dpi for solid in solids}      # 一吋的噴印（半吋的結果不變）
    segments = {solid: _segment(ink, solid, tall[solid]) for solid in solids}
    contents = _find_contents(ink, solids, segments, dpi, gray, color)
    placed: list[tuple[tuple[int, int], Strip]] = [((origin.y0, origin.x0), strip) for origin, strip in contents]
    for solid in solids:
        if any(_covers(other, solid) for _, other in contents):
            continue
        strip = segments[solid]
        if not _is_strip(strip):
            continue
        angle = strip_angle(gray, strip) if gray is not None else None
        if angle is not None and DESKEW_MIN <= abs(angle) <= DESKEW_MAX:
            pivot = ((solid.x0 + solid.x1) / 2.0, (solid.y0 + solid.y1) / 2.0)
            level = rotate_about(ink, pivot, angle)
            again = _solid_near(level, solid, dpi)
            candidate = _segment(level, again, tall[solid]) if again is not None else None
            if candidate is not None and _is_strip(candidate):
                candidate.angle, candidate.pivot = float(angle), pivot
                strip = candidate
        if gray is not None:
            strip.check = check_lines(gray, strip)
        strip.tall = tall[solid]
        placed.append(((solid.y0, solid.x0), strip))
    placed.sort(key=lambda item: item[0])                      # 由上到下、由左到右（依原本頁面上的位置）
    return [strip for _, strip in placed]


def _median(values: Sequence[float]) -> float | None:
    values = sorted(values)
    return float(np.median(values)) if values else None


def _rows_extent(ink: np.ndarray, x0: int, x1: int, y0: int, y1: int, reach: int) -> tuple[int, int]:
    """在 [x0, x1) 範圍內，把上下邊界往外推到墨跡結束（最多 reach 像素，遇到空白列就停）。"""
    h = ink.shape[0]
    x0, x1 = max(0, x0), min(ink.shape[1], x1)
    if x1 <= x0:
        return y0, y1
    rows = ink[:, x0:x1].mean(axis=1) >= 0.004

    def grow(pos: int, step: int) -> int:
        blank = 0
        best = pos
        for _ in range(reach):
            nxt = pos + step
            if not 0 <= nxt < h:
                break
            pos = nxt
            if rows[pos]:
                best, blank = pos, 0
            else:
                blank += 1
                if blank >= 3:
                    break
        return best

    return grow(y0, -1), grow(y1 - 1, +1) + 1


def regularize(strips: Sequence[Strip], ink: np.ndarray, reference: dict[str, float] | None = None,
               pad: float = 0.045) -> None:
    """決定每條的 ``front``／``full`` 範圍。

    ``reference`` 是同一份報告裡各段的相對位置中位數（見 :func:`reference_of`）。
    直線區缺漏（比應有的短）或左側多帶到雜訊時，用它補足或修正。
    """
    reference = reference or reference_of(strips)
    h, w = ink.shape
    page_ink = ink
    _regularize_contents([s for s in strips if s.kind == "content"], w, h, pad)
    for strip in strips:
        if strip.kind == "content":
            continue
        ink = strip_mask(page_ink, strip)
        solid, bw, bh = strip.solid, strip.solid.w, strip.solid.h
        margin = max(3, int(round(pad * bh)))
        notes: list[str] = []

        # 左邊界
        own, ref = strip.rel.get("left"), reference.get("left")
        if own is None and ref is None:
            left = solid.x0
            notes.append("找不到直線區")
        elif ref is None:
            left = solid.x0 - int(round(own * bw))
        else:
            if own is None or own < ref - 0.06:
                notes.append("直線區不完整：已依同報告其他噴印條的位置補足左側範圍")
                use = ref
            elif own > (ref + TALL_LEFT if strip.tall else ref * 1.2):
                notes.append("直線區左側有額外墨跡：已依其他噴印條的位置排除")
                use = ref
            else:
                use = max(own, ref)
            left = solid.x0 - int(round(use * bw))
        left = max(0, left - margin)

        # 前段右邊界＝橫線區結束（不進入噴嘴編號格線）
        own, ref = strip.rel.get("hatch_end"), reference.get("hatch_end")
        front_right: int | None
        if own is None and ref is None:
            front_right = None
            notes.append("找不到橫線區")
        else:
            if own is None or (ref is not None and abs(own - ref) > 0.12):
                notes.append("橫線區不完整：已依其他噴印條的位置決定前段結束處")
                own = ref
            front_right = solid.x1 + int(round(own * bw))
            gap_to_grid = None
            start = strip.rel.get("grid_start", reference.get("grid_start"))
            if start is not None:
                gap_to_grid = solid.x1 + int(round(start * bw)) - front_right
            extra = margin if gap_to_grid is None else max(0, min(margin, gap_to_grid // 2))
            front_right = min(w, front_right + extra)

        # 整條右邊界＝噴嘴編號格線結束
        own, ref = strip.rel.get("grid_end"), reference.get("grid_end")
        if own is None and ref is None:
            full_right = front_right
        else:
            # 格線的右端有收邊的直線，墨跡範圍本身就可靠；只有找不到、或長得離譜（黏到旁邊的手寫字）才改用參考值
            if own is None:
                notes.append("找不到噴嘴編號格線：已依其他噴印條的位置決定整條的結束處")
                own = ref
            elif ref is not None and own > ref * 1.25:
                notes.append("噴嘴編號格線右側有額外墨跡：已依其他噴印條的位置排除")
                own = ref
            full_right = min(w, solid.x1 + int(round(own * bw)) + margin)

        reach = max(4, int(0.14 * bh))
        if front_right is not None:
            y0, y1 = _rows_extent(ink, left + margin, front_right, solid.y0, solid.y1, reach)
            strip.front = Box(left, max(0, y0 - margin), front_right, min(h, y1 + margin))
        if full_right is not None:
            y0, y1 = _rows_extent(ink, left + margin, full_right - margin, solid.y0, solid.y1, reach)
            strip.full = Box(left, max(0, y0 - margin), full_right, min(h, y1 + margin))
        strip.notes = notes


def _regularize_contents(strips: Sequence[Strip], width: int, height: int, pad: float) -> None:
    """決定同一頁每條圖文噴印的 ``full`` 範圍（沒有前段）。

    同一頁的圖文噴印通常是同一台機器印的同一個圖形：左右端相對於實心區塊的位置應該一樣。
    某一條和其他條都對不上（開頭沒印出來所以比較短，或黏到旁邊的黑筆手寫字所以比較長）時，
    改用其他條的位置——沒印出來的地方留白，這正是要給人看的。
    """
    sides = {"c_left": "左端", "c_right": "右端"}
    for strip in strips:
        solid, bh, extent = strip.solid, strip.solid.h, strip.extent
        margin = max(3, int(round(pad * bh)))
        # 相對位置以實心區塊的高度為單位。貼著紙邊印、上緣或下緣被紙邊切掉的那一條，實心區塊比較矮——用它自己的高度
        # 當單位，左右端會被算得比實際窄（第一個一吋案例第 26、27 頁的 6K）：改用同頁其他條的高度當單位。
        heights = [other.solid.h for other in strips if other is not strip]
        typical = float(np.median(heights)) if heights else float(bh)
        bh = typical if bh < CONTENT_SHORT * typical else float(bh)
        use: dict[str, float] = {}
        notes: list[str] = []
        for key, side in sides.items():
            own = strip.rel[key] * solid.h / bh
            peers = [other.rel[key] for other in strips if other is not strip]
            use[key] = own
            if not peers or any(abs(value - own) <= CONTENT_TOL for value in peers):
                continue
            centre = max(peers, key=lambda v: sum(abs(value - v) <= CONTENT_TOL for value in peers))
            cluster = [value for value in peers if abs(value - centre) <= CONTENT_TOL]
            if len(cluster) >= 2:                              # 其他條彼此一致，只有這一條不一樣
                use[key] = float(np.median(cluster))
                notes.append(f"{side}和同頁其他圖文噴印不一致（沒印完整，或黏到旁邊的手寫字）：已依其他條的位置調整")
        left = solid.x0 - int(round(use["c_left"] * bh))
        right = solid.x0 + int(round(use["c_right"] * bh))
        strip.front = None
        strip.full = Box(max(0, left - margin), max(0, extent.y0 - margin),
                         min(width, right + margin), min(height, extent.y1 + margin))
        strip.notes = notes


def reference_of(strips: Sequence[Strip]) -> dict[str, float]:
    """一組噴印條各段相對位置的中位數（以實心區塊寬度為單位）。"""
    out: dict[str, float] = {}
    for key in ("left", "hatch_end", "grid_start", "grid_end"):
        value = _median([s.rel[key] for s in strips if key in s.rel])
        if value is not None:
            out[key] = value
    return out


def find_strips(img: np.ndarray, dpi: float = 300.0, reference: dict[str, float] | None = None,
                finish: bool = True) -> list[Strip]:
    """找出頁面上所有噴印條（由上到下排序）。``finish=False`` 時只分段、不決定 front／full。"""
    ink = ink_mask(img)
    strips = analyse(ink, dpi, gray=to_gray(img), color=img)
    if finish:
        regularize(strips, ink, reference)
    return strips


# ---------------------------------------------------------------- 與工作區整合
def _record(strip: Strip, number: int, width: int, height: int) -> dict[str, Any]:
    def pack(box: Box | None) -> dict[str, Any] | None:
        return None if box is None else {"bbox": box.as_list(), "norm": box.to_norm(width, height)}

    record = {
        "id": f"S{number}",
        "kind": strip.kind,
        "front": pack(strip.front),
        "full": pack(strip.full),
        "parts": {name: pack(strip.box(name)) for name in PARTS},
        "rel": {k: round(v, 4) for k, v in strip.rel.items()},
        "notes": list(strip.notes),
    }
    if strip.angle and strip.pivot is not None:      # 方框是轉正後的座標；切圖時要用同一個角度轉正
        record["angle"] = round(strip.angle, 3)
        record["pivot"] = [round(strip.pivot[0], 1), round(strip.pivot[1], 1)]
    if strip.check is not None:                      # 直線區的判定（沒有圈選 OK／NG 時參考）
        record["check"] = strip.check
    return record


def detect_job_strips(job: Job, pages: Sequence[int] | None = None) -> dict[int, list[dict[str, Any]]]:
    """偵測報告各頁的噴印條並寫進 job.json（頁面紀錄的 ``strips``）。

    各段的相對位置以整份報告所有噴印條的中位數為準，因此一律重算全部頁面；
    ``pages`` 只決定回傳哪些頁。
    找不到噴嘴測試圖形與圖文噴印的頁，會再看它是不是連續噴印的取樣紙（計數噴印，見 :mod:`anser_report.counts`）；
    不是小字的取樣紙時，再看是不是大字的（:mod:`anser_report.counts_large`）。
    計數噴印不參與上述的校正，也不影響其他頁的結果。
    乾燥時間的紙本（擦拭圖形：QR code＋實心區塊＋條碼，有正有倒、被擦過的會糊掉，見 :mod:`anser_report.wipes`）
    另外認：有找到噴印的頁、以及不是計數噴印取樣紙的頁才看；認出來的頁只留擦拭圖形，同樣不參與校正。
    """
    from .counts import count_records, find_counts, is_count_page
    from .counts_large import find_large_counts
    from .wipes import find_wipes, is_wipe_page, wipe_records

    indexes = [page["index"] for page in job.pages]
    found: dict[int, list[Strip]] = {}
    counts: dict[int, tuple[list[Any], dict[str, int]]] = {}
    unread: dict[int, tuple[list[Any], dict[str, int]]] = {}
    wiped: dict[int, list[Any]] = {}                         # 乾燥時間的紙本：各頁的擦拭圖形
    halves: dict[int, float] = {}                            # 各頁的半高（分上半張、下半張用）
    packed: dict[int, tuple[np.ndarray, int]] = {}          # 遮罩以位元壓縮暫存，頁數多也不佔記憶體
    for index in indexes:
        img = job.load_page(index)
        ink = ink_mask(img)
        dpi = float(job.page(index).get("dpi") or 300.0)
        found[index] = analyse(ink, dpi, gray=to_gray(img), color=img)
        if found[index]:
            marks = find_wipes(img, dpi)
            if is_wipe_page(marks, [strip.solid for strip in found[index]]):
                wiped[index] = marks                         # 乾燥時間的紙本：圖文噴印的結果不用
                found[index] = []
                continue
            packed[index] = (np.packbits(ink, axis=1), ink.shape[1])
        else:
            items, other = find_counts(img, dpi)
            if not is_count_page(items):                     # 不是小字的取樣紙：再看是不是大字的
                items, other = find_large_counts(img, dpi, deskew=float(job.page(index).get("deskew") or 0.0))
                if any(item.shape != "cut" for item in items) and not is_count_page(items):
                    unread[index] = (items, other)           # 有大字的圖形、但沒有一個讀得出號碼
            if is_count_page(items):
                counts[index] = (items, other)
            elif index not in unread:                        # 也不是取樣紙：再看是不是乾燥時間的紙本（牛皮紙、全部糊掉的）
                marks = find_wipes(img, dpi)
                if is_wipe_page(marks):
                    wiped[index] = marks
            halves[index] = img.shape[0] / 2.0
    adopt_unread_large(counts, unread, halves)
    reference = reference_of([s for group in found.values() for s in group])
    out: dict[int, list[dict[str, Any]]] = {}
    for index in indexes:
        if found[index]:
            bits, columns = packed.pop(index)
            regularize(found[index], np.unpackbits(bits, axis=1, count=columns), reference)
        width, height = job.page_size(index)
        page = job.page(index)
        page.pop("count_other", None)
        if index in counts:
            items, other = counts[index]
            records = count_records(items, width, height, float(page.get("dpi") or 300.0))
            page["count_other"] = other                      # 沒有列入的墨塊：擠成黑塊的、疊在一起的、拖成灰影的
        elif index in wiped:
            records = wipe_records(wiped[index], width, height)
        else:
            records = [_record(s, n, width, height) for n, s in enumerate(found[index], start=1)]
        page["strips"] = records
        out[index] = records
    job.data["strip_reference"] = {k: round(v, 4) for k, v in reference.items()}
    job.save()
    wanted = set(pages) if pages else set(indexes)
    return {index: records for index, records in out.items() if index in wanted}


def adopt_unread_large(counts: dict[int, tuple[list[Any], dict[str, int]]],
                       unread: dict[int, tuple[list[Any], dict[str, int]]], halves: dict[int, float]) -> None:
    """大字：整頁沒有一個圖形讀得出號碼的取樣紙（墨水用完、只印出一小截的最後一張）。

    單看這一頁不足以認定它是取樣紙；同一份報告裡有讀得出號碼的大字取樣紙時才算。這種頁上的圖形自己分不出方向：
    照其他頁同半張（上半張／下半張）、分得出方向的圖形裡最多的方向（推定，圖形的說明會註明）。
    """
    from .counts_large import _set_orient

    votes: dict[bool, Counter] = {True: Counter(), False: Counter()}
    for index, (items, _) in counts.items():
        for item in items:
            if getattr(item, "text", "small") == "large" and item.sure:
                votes[item.center[1] < halves[index]][(item.flipped, item.mirror)] += 1
    if not (votes[True] or votes[False]):
        return                                               # 這份報告沒有大字的取樣紙
    for index, (items, other) in unread.items():
        for item in items:
            upper = item.center[1] < halves[index]
            if votes[upper]:
                _set_orient(item, votes[upper].most_common(1)[0][0])
                item.notes.append("方向是依其他頁同半張的圖形推定的：看總覽圖確認是正的")
        counts[index] = (items, other)


def normalize_part(part: str | None) -> str:
    key = str(part or "full").strip().lower()
    key = _ALIASES.get(key, key)
    if key not in VIEWS:
        raise JobError(f"噴印條的 part 需為 {' / '.join(VIEWS)}：{part!r}")
    return key


def strip_record(job: Job, page: int, strip: Any) -> dict[str, Any]:
    """查出某頁某條噴印條的紀錄（還沒偵測過就先偵測）。"""
    records = job.page(page).get("strips")
    if records is None:
        records = detect_job_strips(job, [page]).get(page, [])
    text = str(strip).strip().upper().lstrip("S")
    if not text.isdigit():
        raise JobError(f"噴印條編號需為數字或 S1、S2…：{strip!r}")
    number = int(text)
    if not 1 <= number <= len(records):
        raise JobError(f"第 {page} 頁沒有噴印條 S{number}（這一頁找到 {len(records)} 條）。"
                       "請執行 `anser-report strips` 檢視偵測結果")
    return records[number - 1]


def strip_box(job: Job, page: int, strip: Any, part: str | None = None) -> tuple[Box, str, str]:
    """查出某頁某條噴印條某一段的像素方框。回傳 (方框, 噴印條編號, 段名)。

    噴印條是歪的（紀錄裡有 ``angle``）時，方框是轉正後的座標——切圖請用 :func:`strip_image`。
    """
    record = strip_record(job, page, strip)
    key = normalize_part(part)
    entry = record.get(key) if key in ("front", "full") else record["parts"].get(key)
    if entry is None:
        if record.get("kind") == "count":
            raise JobError(f"第 {page} 頁的噴印條 {record['id']} 是計數噴印（連續噴印的取樣圖形），"
                           f"只有整條：請用 \"part\": \"full\"（不是「{PART_LABELS[key]}」）")
        if record.get("kind") == "wipe":
            raise JobError(f"第 {page} 頁的噴印條 {record['id']} 是擦拭圖形（乾燥時間的圖形），"
                           f"只有整條：請用 \"part\": \"full\"（不是「{PART_LABELS[key]}」）")
        if record.get("kind") == "content" and key != "solid":
            raise JobError(f"第 {page} 頁的噴印條 {record['id']} 是圖文噴印（文字＋QR code＋條碼），"
                           f"只有整條：請用 \"part\": \"full\"（不是「{PART_LABELS[key]}」）")
        raise JobError(f"第 {page} 頁的噴印條 {record['id']} 沒有「{PART_LABELS[key]}」")
    return Box.from_list(entry["bbox"]), record["id"], key


def strip_image(job: Job, img: np.ndarray, page: int, strip: Any, part: str | None = None,
                flip: bool = False, mirror: bool = False) -> tuple[np.ndarray, Box, str, str, float]:
    """切出噴印條的某一段（歪的會先轉正）。回傳 (影像, 方框, 噴印條編號, 段名, 轉正角度)。

    ``flip``：再多轉 180°——計數噴印的正倒是工具判斷的，判反的時候用它更正（只有計數噴印可以用）。
    ``mirror``：再上下翻面——大字計數噴印是不是鏡像也是工具判斷的，判反的時候用它更正（``flip`` 與 ``mirror``
    一起用＝左右翻面）。紀錄裡 ``mirror`` 為真的圖形（鏡像印的）本來就會翻正。
    """
    record = strip_record(job, page, strip)
    box, strip_id, key = strip_box(job, page, strip, part)
    angle = float(record.get("angle") or 0.0)
    kind = record.get("kind")
    # 擦拭圖形的正倒也是工具判斷的：判反的時候用 flip 更正（沒有鏡像的問題，mirror 不適用）
    if (mirror and kind != "count") or (flip and kind not in ("count", "wipe")):
        raise JobError(f"第 {page} 頁的 {strip_id} 不是計數噴印：\"flip\"（再轉 180°）、\"mirror\"（再翻面）"
                       "只用在計數噴印的方向被判反的時候")
    if flip:
        angle = angle - 180.0 if angle > 0 else angle + 180.0
    h, w = img.shape[:2]
    box = box.clip(w, h)
    arr = extract(img, box, record.get("pivot"), angle)
    if bool(record.get("mirror")) != bool(mirror):
        arr = np.ascontiguousarray(arr[::-1])
    return arr, box, strip_id, key, angle


# ---------------------------------------------------------------- 檢視圖
_COLORS = {"lines": (0, 150, 80), "solid": (200, 0, 0), "hatch": (230, 130, 0), "grid": (30, 90, 220),
           "front": (200, 0, 160), "full": (90, 90, 90), "content": (0, 140, 150),
           "count": (0, 130, 60), "count?": (215, 120, 0), "wipe": (150, 60, 170)}


def render_strips(job: Job, page: int, out: Path, long_side: int = 2200) -> Path:
    """畫出某頁的噴印條偵測結果：各段的框（綠＝直線區、紅＝實心、橘＝橫線區、藍＝格線），
    紫框＝前段 front，灰框＝整條 full，左側標出編號 S1、S2…
    圖文噴印（文字＋QR code＋條碼）只有整條：青色粗框，編號也是青色。
    計數噴印（連續噴印的取樣圖形）：綠框＝工具讀號碼有把握，橘框＝沒有把握或讀不出來；編號標在框的上方，
    倒著印的在編號後面加「倒」；大字的鏡像印加「鏡」（上下鏡像）或「倒鏡」（左右鏡像）。"""
    from PIL import Image, ImageDraw

    from .overlay import get_font

    img = job.load_page(page)
    h, w = img.shape[:2]
    scale = min(1.0, long_side / max(h, w))
    canvas = Image.fromarray(img).convert("RGB").resize((int(w * scale), int(h * scale)))
    draw = ImageDraw.Draw(canvas)
    font = get_font(max(14, int(22 * scale / 0.6)), cjk=True)

    for record in job.page(page).get("strips", []):
        angle, pivot = float(record.get("angle") or 0.0), record.get("pivot")

        def on_page(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
            return to_page(points, pivot, angle) if angle and pivot else [(float(x), float(y)) for x, y in points]

        def rect(box: Sequence[int], color: tuple[int, int, int], width: int) -> None:
            corners = on_page([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])])
            outline = [(x * scale, y * scale) for x, y in corners]
            draw.line(outline + outline[:1], fill=color, width=width)

        if record.get("kind") in ("count", "wipe"):
            color = _COLORS["wipe"] if record["kind"] == "wipe" else _COLORS["count" if record.get("sure") else "count?"]
            box = record["full"]["bbox"]
            rect(box, color, 4)
            corners = on_page([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])])
            tx = min(x for x, _ in corners) * scale
            ty = max(2.0, min(y for _, y in corners) * scale - font.size - 6)
            label = record["id"] + ("倒" if record.get("flipped") else "") + ("鏡" if record.get("mirror") else "")
            draw.rectangle([tx - 3, ty - 2, tx + draw.textlength(label, font=font) + 4, ty + font.size + 4], fill=color)
            draw.text((tx, ty), label, fill=(255, 255, 255), font=font)
            continue
        content = record.get("kind") == "content"
        if record.get("full"):
            rect(record["full"]["bbox"], _COLORS["content" if content else "full"], 3 if content else 2)
        for name in PARTS:
            entry = record["parts"].get(name)
            if entry:
                rect(entry["bbox"], _COLORS[name], 2)
        if record.get("front"):
            rect(record["front"]["bbox"], _COLORS["front"], 3)
        anchor = (record.get("full") or record.get("front") or record["parts"]["solid"])["bbox"]
        label = record["id"] + ("＊" if record.get("notes") else "")
        if content:                                  # 左邊常有手寫的頻率（3K、4K…）：編號改標在框的左上角外側
            ax, ay = on_page([(anchor[0], anchor[1])])[0]
            tx, ty = ax * scale + 3, max(2.0, ay * scale - font.size - 6)
        else:
            ax, ay = on_page([(anchor[0], (anchor[1] + anchor[3]) / 2)])[0]
            tx, ty = ax * scale - font.size * 2.6, ay * scale - font.size / 2
        draw.rectangle([tx - 3, ty - 2, tx + font.size * 2.3, ty + font.size + 4],
                       fill=_COLORS["content" if content else "front"])
        draw.text((tx, ty), label, fill=(255, 255, 255), font=font)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    return out


def render_line_checks(job: Job, page: int, out: Path, scale: int = 3) -> Path | None:
    """把某頁每條噴印條的直線區放大排成一張圖，標上編號與直線判定（綠＝OK、紅＝NG、橘＝?）。

    用來目視確認「從左數來第 1 條直線有沒有缺失或斷線」：範圍是直線區應有的位置，
    沒印出來的直線會是空白，右邊帶一小段實心區塊當作濃度的對照。
    """
    from PIL import Image, ImageDraw

    from .overlay import get_font

    records = [r for r in job.page(page).get("strips") or [] if r.get("kind", "nozzle") == "nozzle"]
    if not records:                                  # 圖文噴印沒有直線區
        return None
    img = job.load_page(page)
    h, w = img.shape[:2]
    font = get_font(18)
    colors = {"OK": (0, 120, 60), "NG": (200, 0, 0), "?": (215, 120, 0)}
    tiles = []
    for record in records:
        solid = Box.from_list(record["parts"]["solid"]["bbox"])
        front = record.get("front")
        left = Box.from_list(front["bbox"]).x0 if front else solid.x0 - int(1.1 * solid.w)
        pad = max(3, int(0.05 * solid.h))
        box = Box(max(0, left), solid.y0 - pad, solid.x0 + int(0.18 * solid.w), solid.y1 + pad).clip(w, h)
        arr = extract(img, box, record.get("pivot"), float(record.get("angle") or 0.0))
        tile = Image.fromarray(arr).convert("RGB")
        tile = tile.resize((tile.width * scale, tile.height * scale), Image.LANCZOS)
        verdict = (record.get("check") or {}).get("verdict") or "?"
        canvas = Image.new("RGB", (tile.width + 16, tile.height + 42), "white")
        canvas.paste(tile, (8, 36))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, canvas.width, 30], fill=colors.get(verdict, colors["?"]))
        draw.text((8, 5), f"p{page} {record['id']}   {verdict}", fill="white", font=font)
        tiles.append(canvas)
    per_row = min(5, len(tiles))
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
