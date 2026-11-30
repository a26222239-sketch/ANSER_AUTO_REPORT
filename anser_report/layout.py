"""版面分析：在掃描頁上找出圖片、圖表、表格與文字區塊（自動切圖的候選框）。

做法是傳統影像處理（不需模型、可重現）：

1. 估計紙張底色與照明，取得「前景」（墨跡、彩色內容）與「色調」（連續色調區域）。
2. 以形態學找出長直線（表格線、座標軸、外框）。
3. 連續色調的大塊 → 照片；平塗且內含文字的矩形 → 底色（忽略）。
4. 遠大於字高的墨跡連通塊 → 線條圖（圖表、示意圖、印章、簽名）。
5. 橫線與直線交織成格 → 表格或帶框圖片。
6. 其餘墨跡以遊程塗抹合併成文字區塊；圖表旁的短標籤併入圖表。

候選框只是提案：最後由視覺辨識決定用哪些，或改用自訂座標切圖。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .geometry import Box
from .imgio import to_gray, write_png

# 區塊類型 → 編號前綴
PREFIX = {"figure": "F", "table": "T", "text": "B"}


@dataclass
class Region:
    type: str          # figure | table | text
    kind: str          # photo | drawing | framed | grid | box | block
    box: Box           # 頁面像素座標
    id: str = ""

    def to_dict(self, width: int, height: int) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "kind": self.kind,
            "bbox": self.box.as_list(),
            "norm": self.box.to_norm(width, height),
        }


@dataclass
class Foreground:
    """縮小到分析比例後的前景資訊。"""

    scale: float               # 分析影像 / 原始影像
    gray: np.ndarray           # uint8
    dark: np.ndarray           # float32，相對紙張的暗度 0–1
    colored: np.ndarray        # uint8 0/1，與紙張色相差異明顯
    fg: np.ndarray             # uint8 0/1，墨跡或彩色內容
    tone: np.ndarray           # uint8 0/1，比紙張略暗即算（含照片的淺色區）


@dataclass
class LayoutParams:
    long_side: int = 1600      # 分析影像的長邊
    fg_dark: float = 0.22      # 墨跡門檻（相對紙張暗度）
    tone_dark: float = 0.08    # 色調門檻
    chroma: float = 14.0       # 彩色門檻（Lab 色度距離）
    max_figures: int = 60
    max_text_blocks: int = 150
    extra: dict[str, Any] = field(default_factory=dict)


def _rect(w: float, h: float) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_RECT, (max(1, int(round(w))), max(1, int(round(h)))))


def _paper_field(gray: np.ndarray) -> np.ndarray:
    """估計紙張亮度場：粗網格取高百分位 → 中值濾波 → 內插。照片等大面積暗區以全域下限保護。"""
    h, w = gray.shape
    cell = max(24, int(max(h, w) / 8))
    ny, nx = max(1, round(h / cell)), max(1, round(w / cell))
    ys = np.linspace(0, h, ny + 1).astype(int)
    xs = np.linspace(0, w, nx + 1).astype(int)
    grid = np.empty((ny, nx), np.float32)
    for j in range(ny):
        for i in range(nx):
            grid[j, i] = np.percentile(gray[ys[j]:ys[j + 1], xs[i]:xs[i + 1]], 90)
    global_paper = float(np.percentile(gray, 95))
    if ny >= 3 and nx >= 3:
        grid = cv2.medianBlur(grid, 3)
    grid = np.maximum(grid, 0.75 * global_paper)
    field_ = cv2.resize(grid, (w, h), interpolation=cv2.INTER_LINEAR)
    return np.maximum(field_, 1.0)


def _paper_hull(gray: np.ndarray) -> np.ndarray | None:
    """紙張範圍（0/1 遮罩）：所有大片亮區的凸包。

    掃描時紙張外面常是深色的掃描台，歪斜校正後會變成四周的大片暗色楔形；凸包以外的東西
    一律不算頁面內容。影像幾乎全是紙張（一般情況）或亮區太少（例如整頁深色照片）時回傳 None。
    """
    h, w = gray.shape
    level = float(np.percentile(gray, 95))
    bright = cv2.morphologyEx((gray >= 0.78 * level).astype(np.uint8), cv2.MORPH_OPEN, _rect(3, 3))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(bright, connectivity=8)
    if n <= 1:
        return None
    large = stats[:, cv2.CC_STAT_AREA] >= 0.05 * h * w
    large[0] = False
    if not large.any():
        return None
    contours, _ = cv2.findContours(large[labels].astype(np.uint8), cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    hull = cv2.convexHull(np.concatenate(contours))
    mask = np.zeros((h, w), np.uint8)
    cv2.fillConvexPoly(mask, hull, 1)
    coverage = float(mask.mean())
    if coverage >= 0.97 or coverage < 0.5:
        return None
    return cv2.erode(mask, _rect(*(2 * [max(3, int(round(0.006 * max(h, w))))])))


def compute_foreground(img: np.ndarray, long_side: int = 1600,
                       params: LayoutParams | None = None) -> Foreground:
    params = params or LayoutParams()
    h0, w0 = img.shape[:2]
    scale = min(1.0, long_side / max(h0, w0))
    if scale < 1.0:
        small = cv2.resize(img, (max(1, int(round(w0 * scale))), max(1, int(round(h0 * scale)))),
                           interpolation=cv2.INTER_AREA)
    else:
        small = img
    gray = to_gray(small)
    paper = _paper_field(gray)
    dark = np.clip(1.0 - gray.astype(np.float32) / paper, 0.0, 1.0)

    colored = np.zeros(gray.shape, np.uint8)
    if small.ndim == 3:
        lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.int16)
        a, b = lab[..., 1], lab[..., 2]
        blank = dark < 0.06
        if int(blank.sum()) > 100:
            a0, b0 = float(np.median(a[blank])), float(np.median(b[blank]))
        else:
            a0 = b0 = 128.0
        chroma = np.hypot(a - a0, b - b0)
        colored = cv2.morphologyEx((chroma > params.chroma).astype(np.uint8),
                                   cv2.MORPH_OPEN, _rect(2, 2))
    fg = ((dark > params.fg_dark) | (colored > 0)).astype(np.uint8)
    tone = ((dark > params.tone_dark) | (colored > 0)).astype(np.uint8)
    sheet = _paper_hull(gray)
    if sheet is not None:                       # 紙張以外（掃描台）不算內容
        fg &= sheet
        tone &= sheet
        colored = colored & sheet
    return Foreground(scale=scale, gray=gray, dark=dark, colored=colored, fg=fg, tone=tone)


def clean_border(mask: np.ndarray) -> np.ndarray:
    """清掉掃描產生的黑邊、陰影：貼著影像邊緣的細長條，或幾乎全落在外圍帶狀區的連通塊。"""
    mask = mask.copy()
    h, w = mask.shape
    unit = max(h, w)
    margin = max(2, int(0.006 * unit))
    mask[:margin] = 0
    mask[-margin:] = 0
    mask[:, :margin] = 0
    mask[:, -margin:] = 0

    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return mask
    band = max(margin + 2, int(0.035 * unit))
    band_mask = np.ones((h, w), bool)
    band_mask[band:h - band, band:w - band] = False
    in_band = np.bincount(labels[band_mask], minlength=n)

    x, y = stats[:, cv2.CC_STAT_LEFT], stats[:, cv2.CC_STAT_TOP]
    bw, bh = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]
    area = stats[:, cv2.CC_STAT_AREA]
    touches = (x <= margin + 1) | (y <= margin + 1) | (x + bw >= w - margin - 1) | (y + bh >= h - margin - 1)
    strip = ((bw <= band) & (bh >= 3 * bw)) | ((bh <= band) & (bw >= 3 * bh)) | \
            ((bw <= band) & (bh <= band))
    mostly_band = in_band >= 0.85 * np.maximum(area, 1)
    remove = touches & (strip | mostly_band)
    remove[0] = False
    if remove.any():
        mask[remove[labels]] = 0
    return mask


def _run_lengths(mask: np.ndarray) -> np.ndarray:
    """每個前景像素所在的水平連續段長度（背景為 0）。"""
    h, w = mask.shape
    padded = np.zeros((h, w + 2), np.int8)
    padded[:, 1:-1] = mask
    diff = np.diff(padded, axis=1)                 # (h, w+1)：+1 為段的起點，-1 為終點的下一格
    starts = np.argwhere(diff == 1)
    ends = np.argwhere(diff == -1)
    lengths = (ends[:, 1] - starts[:, 1]).astype(np.int32)
    marks = np.zeros((h, w + 1), np.int32)
    np.add.at(marks, (starts[:, 0], starts[:, 1]), lengths)
    np.add.at(marks, (ends[:, 0], ends[:, 1]), -lengths)
    return np.cumsum(marks, axis=1)[:, :w]


def _thin_runs(mask: np.ndarray, min_len: int, window: int) -> np.ndarray:
    """找出細長的水平線：連續段長度 ≥ ``min_len``，且上下 ``window`` 列內長度驟減。"""
    runs = _run_lengths(mask).astype(np.float32)
    kernel = np.ones((window, 1), np.uint8)
    above = cv2.erode(runs, kernel, anchor=(0, window - 1))   # 自己與上方 window-1 列的最小值
    below = cv2.erode(runs, kernel, anchor=(0, 0))            # 自己與下方 window-1 列的最小值
    thin = (runs >= min_len) & (above < 0.5 * runs) & (below < 0.5 * runs)
    return thin.astype(np.uint8)


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    values, weights = values[order], weights[order]
    cum = np.cumsum(weights)
    return float(values[int(np.searchsorted(cum, cum[-1] / 2.0))])


def _bbox_of(mask: np.ndarray) -> Box | None:
    ys = np.flatnonzero(mask.any(axis=1))
    xs = np.flatnonzero(mask.any(axis=0))
    if ys.size == 0 or xs.size == 0:
        return None
    return Box(int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1)


def _merge_boxes(boxes: list[Box], min_cover: float = 0.3) -> list[Box]:
    """把彼此大幅重疊的方框合併（交集佔較小者 ``min_cover`` 以上）。"""
    boxes = list(boxes)
    changed = True
    while changed:
        changed = False
        out: list[Box] = []
        for box in boxes:
            for k, other in enumerate(out):
                inter = box.inter_area(other)
                if inter > 0 and inter >= min_cover * min(box.area, other.area):
                    out[k] = other.union(box)
                    changed = True
                    break
            else:
                out.append(box)
        boxes = out
    return boxes


def _reading_order(regions: list[Region]) -> list[Region]:
    """由上而下、同一列由左而右。"""
    pending = sorted(regions, key=lambda r: (r.box.y0, r.box.x0))
    rows: list[list[Region]] = []
    for region in pending:
        if rows:
            row = rows[-1]
            row_bottom = min(r.box.y1 for r in row)
            row_min_h = min(r.box.h for r in row)
            if region.box.y0 < row_bottom - 0.3 * min(row_min_h, region.box.h):
                row.append(region)
                continue
        rows.append([region])
    ordered: list[Region] = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda r: r.box.x0))
    return ordered


def _refine_photo_box(gray_full: np.ndarray, box: Box, search: int, paper_level: float,
                      threshold: float = 0.06) -> Box:
    """在原始解析度上微調照片邊界：找出平均暗度高於「該側紙張」的最外側列/行。

    每一側各自以框外的一條帶狀區估計當地的紙張亮度，照明不均時邊界才不會跑掉。
    """
    h, w = gray_full.shape
    reach = 2 * search                      # 邊界最多可移動的距離
    strip = 3 * search                      # 用來估計紙張亮度的帶寬
    outer = box.expand(reach + strip + 2).clip(w, h)
    if outer.is_empty() or box.is_empty():
        return box
    patch = gray_full[outer.y0:outer.y1, outer.x0:outer.x1].astype(np.float32)
    iy0, iy1 = box.y0 - outer.y0, box.y1 - outer.y0
    ix0, ix1 = box.x0 - outer.x0, box.x1 - outer.x0
    cols = patch[iy0:iy1].mean(axis=0)      # 每一行（x）的平均亮度，只取原框的列範圍
    rows = patch[:, ix0:ix1].mean(axis=1)

    def local_paper(profile: np.ndarray, edge: int, direction: int) -> float:
        """邊界外側帶狀區的紙張亮度；被其他內容佔滿時退回全域值。"""
        a = edge + direction * (reach + 2)
        b = a + direction * strip
        lo, hi = max(0, min(a, b)), min(len(profile), max(a, b))
        if hi - lo < 2:
            return paper_level
        level = float(np.percentile(profile[lo:hi], 90))
        return level if level >= 0.75 * paper_level else paper_level

    def move(profile: np.ndarray, edge: int, direction: int) -> int:
        """``edge`` 為框內最靠邊的索引；direction=-1 表示往索引小的方向是框外。"""
        n = len(profile)
        level = max(local_paper(profile, edge, direction), 1.0)
        on = (1.0 - profile / level) > threshold
        pos = min(max(edge, 0), n - 1)
        if on[pos]:                         # 邊界仍在照片上 → 往外擴
            steps = 0
            while 0 <= pos + direction < n and on[pos + direction] and steps < reach:
                pos += direction
                steps += 1
        else:                               # 邊界落在紙張上 → 往內縮
            steps = 0
            while 0 <= pos - direction < n and not on[pos] and steps < reach:
                pos -= direction
                steps += 1
        return pos

    x0 = move(cols, ix0, -1)
    x1 = move(cols, ix1 - 1, +1) + 1
    y0 = move(rows, iy0, -1)
    y1 = move(rows, iy1 - 1, +1) + 1
    refined = Box(outer.x0 + x0, outer.y0 + y0, outer.x0 + x1, outer.y0 + y1)
    if refined.is_empty() or refined.area < 0.7 * box.area:
        return box
    return refined


def detect_regions(img: np.ndarray, params: LayoutParams | None = None,
                   debug_dir: str | Path | None = None) -> tuple[list[Region], dict[str, Any]]:
    """偵測頁面上的候選區塊，回傳 ``(regions, info)``；區塊已依閱讀順序編號。"""
    params = params or LayoutParams()
    F = compute_foreground(img, params.long_side, params)
    scale = F.scale
    H, W = F.fg.shape
    unit = max(H, W)
    fg = clean_border(F.fg)
    tone = clean_border(F.tone)

    # ---- 1. 實心區與字高估計 -----------------------------------------
    tk = max(6, int(round(0.006 * unit)))                 # 「實心」的最小厚度
    solid = cv2.morphologyEx(fg, cv2.MORPH_OPEN, _rect(tk, tk))
    tone_solid = cv2.morphologyEx(tone, cv2.MORPH_OPEN, _rect(tk, tk))

    probe = cv2.morphologyEx(fg & (1 - cv2.dilate(solid, _rect(3, 3))), cv2.MORPH_CLOSE,
                             _rect(max(3, W // 250), 1))
    n_p, _, st_p, _ = cv2.connectedComponentsWithStats(probe, connectivity=8)
    hs, ws = st_p[1:, cv2.CC_STAT_HEIGHT], st_p[1:, cv2.CC_STAT_WIDTH]
    usable = (hs >= 5) & (hs <= 0.04 * unit) & (ws >= 3) & (ws <= 0.25 * unit)
    if int(usable.sum()) >= 5:
        ch = _weighted_median(hs[usable].astype(np.float64), ws[usable].astype(np.float64))
    else:
        ch = 0.011 * unit
    ch = float(np.clip(ch, 8.0, 0.03 * unit))

    # ---- 2. 連續色調區：照片 / 平塗圖形 / 底色 -------------------------
    photo_boxes: list[Box] = []
    photo_mask = np.zeros((H, W), np.uint8)
    element_mask = np.zeros((H, W), np.uint8)     # 平塗或小塊的圖形元素 → 併入線條圖
    background_mask = np.zeros((H, W), np.uint8)  # 表頭底色、色帶 → 不是圖，但屬於表格範圍
    n_t, lab_t, st_t, _ = cv2.connectedComponentsWithStats(tone_solid, connectivity=8)
    for i in range(1, n_t):
        x, y, bw, bh, area = (int(v) for v in st_t[i])
        if area < 2.0 * ch * ch or min(bw, bh) < 1.2 * ch:
            continue
        sl = (slice(y, y + bh), slice(x, x + bw))
        member = lab_t[sl] == i
        q25, q75 = np.percentile(F.gray[sl][member], [25, 75])
        textured = (q75 - q25) >= 12
        fill = area / float(bw * bh)
        if not textured:
            # 只看內縮後的範圍，避免邊緣的漸層像素被當成「字」
            inset = 3
            core = F.dark[y + inset:y + bh - inset, x + inset:x + bw - inset]
            d_med = float(np.median(F.dark[sl][member]))
            f_dark = float((core > d_med + 0.25).mean()) if core.size else 0.0
            f_light = float((core < d_med - 0.25).mean()) if core.size else 0.0
            rectangular = fill >= 0.85
            has_text = (0.01 <= f_dark <= 0.5) or (d_med > 0.45 and 0.01 <= f_light <= 0.5)
            banner = bw >= 5 * bh and bh <= 3 * ch
            # 淺灰、無彩色的矩形平塗幾乎都是儲存格底色（即使裡面剛好沒有字）
            pale = d_med < 0.3 and float(F.colored[sl][member].mean()) < 0.3
            if rectangular and (has_text or banner or pale):
                background_mask[sl][member] = 1
            else:
                element_mask[sl][member] = 1
        elif min(bw, bh) >= 2.5 * ch and area >= 9 * ch * ch and fill >= 0.4:
            photo_boxes.append(Box(x, y, x + bw, y + bh))
            photo_mask[sl][member] = 1
        else:
            element_mask[sl][member] = 1
    photo_boxes = _merge_boxes(photo_boxes, 0.3)
    photo_near = cv2.dilate(photo_mask, _rect(5, 5))

    # ---- 3. 長直線（表格線、座標軸、外框）------------------------------
    # 「線」= 很長的水平（或垂直）連續段，而且往上、往下不遠處連續段長度就明顯變短
    # （或已是空白）。這樣貼著長條圖底部的座標軸仍算線，大片實心區塊的內部則不算。
    line_len = max(30, int(0.045 * min(H, W)))
    line_h = _thin_runs(cv2.dilate(fg, _rect(1, 3)), line_len, tk + 2) & (1 - photo_near)
    line_v = _thin_runs(cv2.dilate(fg, _rect(3, 1)).T, line_len, tk + 2).T & (1 - photo_near)
    line_v = np.ascontiguousarray(line_v)

    # 直線結構：互相連接的線段為一組。孤立的短線段（例如圓弧被誤判的一小段）不算線。
    containers: list[tuple[Box, int, int]] = []           # (box, 橫線數, 直線數)
    axes_mask = np.zeros((H, W), np.uint8)
    lines = np.zeros((H, W), np.uint8)
    long_len = max(line_len + 1, int(0.08 * min(H, W)))
    joined = cv2.dilate(line_h | line_v | background_mask, _rect(3, 3))
    n_l, lab_l, st_l, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    if n_l > 1:
        def count_per_structure(mask: np.ndarray) -> np.ndarray:
            n_c, lab_c = cv2.connectedComponents(mask, connectivity=8)
            counts = np.zeros(n_l, np.int32)
            if n_c > 1:
                sel = lab_c > 0
                pairs = np.unique(np.stack([lab_l[sel], lab_c[sel]]), axis=1)
                np.add.at(counts, pairs[0], 1)
            return counts

        n_h, n_v = count_per_structure(line_h), count_per_structure(line_v)
        valid = np.zeros(n_l, bool)
        for i in range(1, n_l):
            x, y, bw, bh = (int(v) for v in st_l[i, :4])
            if n_h[i] + n_v[i] == 0:
                continue                                  # 只有底色、沒有線
            junction = n_h[i] >= 1 and n_v[i] >= 1
            if not junction and max(bw, bh) < long_len:
                continue
            valid[i] = True
            if bw < 3 * ch or bh < 3 * ch:
                continue
            box = Box(x, y, x + bw, y + bh)
            if n_h[i] >= 2 and n_v[i] >= 2:
                containers.append((box, int(n_h[i]), int(n_v[i])))
            elif junction:
                sl = (slice(y, y + bh), slice(x, x + bw))
                axes_mask[sl][(lab_l[sl] == i) & ((line_h[sl] | line_v[sl]) > 0)] = 1
        lines = (valid[lab_l] & ((line_h | line_v) > 0)).astype(np.uint8)

    # ---- 4. 大型墨跡連通塊（線條圖、印章、簽名），並排除大字標題 ----------
    blob_any = cv2.dilate(photo_mask | element_mask | background_mask, _rect(3, 3))
    ink = fg & (1 - lines) & (1 - blob_any)
    n_i, lab_i, st_i, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    ix, iy = st_i[:, cv2.CC_STAT_LEFT], st_i[:, cv2.CC_STAT_TOP]
    iw, ih = st_i[:, cv2.CC_STAT_WIDTH], st_i[:, cv2.CC_STAT_HEIGHT]
    i_area = np.maximum(st_i[:, cv2.CC_STAT_AREA], 1)
    colored_share = np.bincount(lab_i[F.colored > 0], minlength=n_i) / i_area
    big = ((ih > 3.2 * ch) & (iw > 1.2 * ch)) \
        | ((iw > 6 * ch) & (ih > 1.5 * ch)) \
        | ((colored_share >= 0.6) & (np.maximum(iw, ih) > 2.5 * ch))
    big[0] = False
    charlike = big & (ih <= 0.07 * unit) & (iw >= 0.25 * ih) & (iw <= 1.6 * ih) \
        & (colored_share < 0.6)
    idx = np.flatnonzero(charlike)
    heading = np.zeros(n_i, bool)
    for a_pos, a in enumerate(idx):
        for b in idx[a_pos + 1:]:
            hmax = max(ih[a], ih[b])
            if abs(int(ih[a]) - int(ih[b])) > 0.3 * hmax:
                continue
            overlap = min(iy[a] + ih[a], iy[b] + ih[b]) - max(iy[a], iy[b])
            if overlap < 0.6 * min(ih[a], ih[b]):
                continue
            gap = max(ix[a], ix[b]) - min(ix[a] + iw[a], ix[b] + iw[b])
            if -0.15 * hmax <= gap <= 1.0 * hmax:         # 並排（不是巢狀）才是一行大字
                heading[a] = heading[b] = True
    big &= ~heading
    big_mask = big[lab_i].astype(np.uint8)

    # ---- 5. 表格 / 帶框圖 ----------------------------------------------
    graphic_mask = photo_mask | big_mask | element_mask
    tables: list[Region] = []
    framed: list[Region] = []
    page_area = float(H * W)
    for box, nh, nv in containers:
        simple = nh <= 2 and nv <= 2
        if simple and box.area >= 0.85 * page_area:
            continue                                      # 只是整頁外框
        inner = graphic_mask[box.y0:box.y1, box.x0:box.x1]
        graphic_ratio = float(inner.mean()) if inner.size else 0.0
        if simple and graphic_ratio >= 0.30:
            framed.append(Region("figure", "framed", box))
        else:
            tables.append(Region("table", "box" if simple else "grid", box))

    # ---- 6. 線條圖組合 ------------------------------------------------
    lineart = (big_mask | element_mask | axes_mask) & (1 - photo_near)
    g = max(3, int(round(1.0 * ch)))
    closed = cv2.morphologyEx(lineart, cv2.MORPH_CLOSE, _rect(g, g))
    n_a, lab_a, st_a, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    drawings: list[Box] = []
    kept_art = np.zeros(n_a, bool)
    for i in range(1, n_a):
        x, y, bw, bh, area = (int(v) for v in st_a[i])
        if min(bw, bh) < 2.2 * ch and area < 12 * ch * ch:
            continue
        box = Box(x, y, x + bw, y + bh)
        if any(box.coverage_by(p) > 0.6 for p in photo_boxes):
            continue                                      # 照片上的標註，併入照片
        drawings.append(box)
        kept_art[i] = True
    art_mask = (kept_art[lab_a] & (lineart > 0)).astype(np.uint8)

    # ---- 7. 文字區塊 --------------------------------------------------
    text_ink = ink & (1 - art_mask)
    smear = cv2.morphologyEx(text_ink, cv2.MORPH_CLOSE, _rect(1.6 * ch, 1))
    smear = cv2.morphologyEx(smear, cv2.MORPH_CLOSE, _rect(1, 0.9 * ch))
    n_x, _, st_x, _ = cv2.connectedComponentsWithStats(smear, connectivity=8)
    text_boxes: list[Box] = []
    for i in range(1, n_x):
        x, y, bw, bh, area = (int(v) for v in st_x[i])
        if max(bw, bh) < 0.6 * ch or min(bw, bh) < 0.3 * ch or area < 0.08 * ch * ch:
            continue                                      # 雜點
        text_boxes.append(Box(x, y, x + bw, y + bh))

    # ---- 8. 圖表吸收鄰近的短標籤（座標軸刻度、圖例、圖內文字）-----------
    stages: dict[str, Any] = {"ch": ch, "drawings_initial": [b.as_list() for b in drawings],
                              "text_boxes": [b.as_list() for b in text_boxes]}
    absorbed = [False] * len(text_boxes)
    reach = int(round(0.8 * ch))
    for d_index, drawing in enumerate(drawings):
        current = drawing
        for _ in range(3):
            grew = False
            for t_index, tb in enumerate(text_boxes):
                if absorbed[t_index]:
                    continue
                if tb.h > 4 * ch or tb.area > 0.2 * current.area or tb.w > 1.1 * current.w:
                    continue
                dx, dy = current.gap(tb)
                if dx <= reach and dy <= reach:
                    current = current.union(tb)
                    absorbed[t_index] = True
                    grew = True
            if not grew:
                break
        drawings[d_index] = current
    drawings = _merge_boxes(drawings, 0.5)
    stages["drawings_absorbed"] = [b.as_list() for b in drawings]
    stages["absorbed"] = absorbed

    # ---- 9. 整理：收緊、去重、換回原始像素座標 ---------------------------
    pad = max(2, int(round(0.3 * ch)))
    content = fg | tone_solid

    def tighten(box: Box, padding: int) -> Box:
        """收緊到內容，再往外留白；留白遇到別的內容（例如表格線）就停。"""
        box = box.clip(W, H)
        inner = _bbox_of(content[box.y0:box.y1, box.x0:box.x1])
        if inner is not None:
            box = Box(box.x0 + inner.x0, box.y0 + inner.y0, box.x0 + inner.x1, box.y0 + inner.y1)
        x0, y0, x1, y1 = box.x0, box.y0, box.x1, box.y1
        for _ in range(padding):
            if y0 > 0 and not content[y0 - 1, x0:x1].any():
                y0 -= 1
            if y1 < H and not content[y1, x0:x1].any():
                y1 += 1
            if x0 > 0 and not content[y0:y1, x0 - 1].any():
                x0 -= 1
            if x1 < W and not content[y0:y1, x1].any():
                x1 += 1
        return Box(x0, y0, x1, y1)

    def to_full(box: Box) -> Box:
        full_h, full_w = img.shape[:2]
        return Box(int(np.floor(box.x0 / scale)), int(np.floor(box.y0 / scale)),
                   int(np.ceil(box.x1 / scale)), int(np.ceil(box.y1 / scale))).clip(full_w, full_h)

    gray_full = to_gray(img)
    paper_level = float(np.percentile(gray_full[::4, ::4], 95))
    search = max(2, int(np.ceil(3.0 / scale)))

    figures: list[Region] = []
    for box in photo_boxes:
        refined = _refine_photo_box(gray_full, to_full(box), search, paper_level)
        figures.append(Region("figure", "photo", refined))
    for box in drawings:
        figures.append(Region("figure", "drawing", to_full(tighten(box, pad))))
    for region in framed:
        figures.append(Region("figure", "framed", to_full(tighten(region.box, pad))))
    for region in tables:
        region.box = to_full(tighten(region.box, pad))

    # 去重：幾乎相同的框留較大者；線條圖完全落在另一個線條圖內則丟掉
    figures.sort(key=lambda r: -r.box.area)
    unique: list[Region] = []
    for region in figures:
        duplicate = False
        for kept in unique:
            if region.box.iou(kept.box) >= 0.75:
                duplicate = True
                break
            if region.kind == "drawing" and kept.kind == "drawing" and region.box.coverage_by(kept.box) >= 0.9:
                duplicate = True
                break
        if not duplicate:
            unique.append(region)
    figures = unique[:params.max_figures]

    # 與表格幾乎重合的帶框圖/線條圖：以表格為準
    figures = [f for f in figures
               if not any(f.kind != "photo" and f.box.iou(t.box) >= 0.75 for t in tables)]

    texts: list[Region] = []
    for flag, tb in zip(absorbed, text_boxes):
        if flag:
            continue
        full = to_full(tighten(tb, max(1, pad // 2)))
        # 落在照片或線條圖內的文字（圖內標註）不另列
        if any(full.coverage_by(f.box) >= 0.8 for f in figures):
            continue
        texts.append(Region("text", "block", full))
    texts.sort(key=lambda r: -r.box.area)
    texts = texts[:params.max_text_blocks]

    regions: list[Region] = []
    for kind_list in (figures, tables, texts):
        ordered = _reading_order(kind_list)
        for number, region in enumerate(ordered, start=1):
            region.id = f"{PREFIX[region.type]}{number}"
        regions.extend(ordered)

    all_boxes = [r.box for r in regions]
    content_box = None
    if all_boxes:
        content_box = all_boxes[0]
        for b in all_boxes[1:]:
            content_box = content_box.union(b)

    info = {
        "char_height": round(ch / scale, 1),
        "analysis_scale": round(scale, 4),
        "figures": len(figures),
        "tables": len(tables),
        "text_blocks": len(texts),
        "content_bbox": content_box.as_list() if content_box else None,
    }

    if debug_dir is not None:
        out = Path(debug_dir)
        for name, mask in (("fg", fg), ("tone_solid", tone_solid), ("lines", lines),
                           ("ink", ink), ("big", big_mask), ("elements", element_mask),
                           ("background", background_mask), ("photo", photo_mask),
                           ("lineart", closed), ("text_smear", smear)):
            write_png(out / f"{name}.png", (mask * 255).astype(np.uint8))
        import json

        (out / "stages.json").write_text(json.dumps(stages), encoding="utf-8")
    return regions, info
