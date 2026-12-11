"""切圖：依候選區塊編號或自訂千分座標，從頁面影像裁出圖片。

自訂座標通常來自視覺辨識對標記圖的目測，會有幾個千分點的誤差，因此預設做
**邊界貼齊 (snap)**，規則依序為：

1. 邊界落在空白處 → 往內縮到內容邊緣。
2. 邊界切到內容，而往外不遠處（``grow`` 以內）就有空白 → 往外擴，把被切到的內容完整包進來。
   字與字之間的小縫不算空白，所以不會停在「28」的 2 和 8 中間。
3. 四周找不到空白、但附近有表格線（身在表格內）→ 貼齊最近的表格線。
4. 只切到鄰近內容的一小角、往內不遠處有空白 → 往內縮，把那一小角排除。
5. 以上皆非 → 尊重指定的座標。

貼齊之後，若框的邊上是「只是路過」的表格線（例如切儲存格裡的印章時帶到的格線），
而框內是一塊獨立內容，就把格線修掉。最後往空白處留一點白邊 (``pad``)。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import cv2
import numpy as np

from .config import Config
from .geometry import Box
from .imgio import encode_jpeg, encode_png, sha256_file
from .job import Job, JobError
from .layout import _rect, _thin_runs, clean_border, compute_foreground

SNAP_LONG_SIDE = 3200


@dataclass
class SnapMask:
    """貼齊用的遮罩（皆為 0/1，尺寸相同）與其相對原圖的比例。"""

    content: np.ndarray        # 所有內容（墨跡、彩色、連續色調），已去除掃描黑邊與雜點
    line_h: np.ndarray         # 橫向直線（表格線、分隔線）
    line_v: np.ndarray         # 直向直線
    scale: float


def content_mask(img: np.ndarray, long_side: int = SNAP_LONG_SIDE) -> SnapMask:
    F = compute_foreground(img, long_side)
    mask = F.fg | cv2.morphologyEx(F.tone, cv2.MORPH_OPEN, _rect(3, 3))
    mask = clean_border(mask)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n > 1:
        keep = stats[:, cv2.CC_STAT_AREA] >= 6
        keep[0] = False
        mask = keep[labels].astype(np.uint8)
    h, w = mask.shape
    unit = max(h, w)
    min_len = max(30, int(0.045 * min(h, w)))
    window = max(6, int(round(0.006 * unit))) + 2
    line_h = _thin_runs(cv2.dilate(mask, _rect(1, 3)), min_len, window)
    line_v = np.ascontiguousarray(_thin_runs(cv2.dilate(mask, _rect(3, 1)).T, min_len, window).T)
    return SnapMask(content=mask, line_h=line_h, line_v=line_v, scale=F.scale)


def _snap_edge(has_content: np.ndarray, ruling: np.ndarray, edge: int, outward: int,
               grow: int, limit_inner: int, gap: int = 1) -> int:
    """移動一條邊，回傳新的「框內最靠邊的索引」。

    ``has_content[i]``：第 i 列（或行）在框的跨度內是否有內容；
    ``ruling[i]``：第 i 列（或行）是否為橫跨整個框的表格線。
    ``outward`` 為 ±1（框外的方向），``limit_inner`` 是對邊的位置。
    ``gap``：至少要連續這麼多條空白才算「真的空白」。
    """
    n = len(has_content)
    edge = min(max(edge, 0), n - 1)
    inward = -outward

    def clear_run(pos: int, direction: int) -> int:
        """從 pos 起往 direction 連續空白的條數（碰到影像邊緣視為足夠寬）。"""
        count = 0
        while 0 <= pos < n and not has_content[pos]:
            count += 1
            if count >= gap:
                return count
            pos += direction
        return gap if not (0 <= pos < n) else count

    def shrink_from(pos: int) -> int:
        while pos != limit_inner and not has_content[pos]:
            pos += inward
        return pos if has_content[pos] else edge

    start = edge
    if not has_content[edge]:
        run = clear_run(edge, outward)
        if run >= gap:
            # (1) 邊界在空白處：往內縮到內容。例外：往內碰到的是一般內容（不是表格線），
            #     而往外不遠就有一條表格線、中間沒有別的東西 → 貼齊那條線，
            #     這樣切表格的一部分時不會漏掉外框。
            inner = shrink_from(edge)
            if has_content[inner] and ruling[inner]:
                return inner
            pos = edge
            for _ in range(grow):
                pos += outward
                if not 0 <= pos < n:
                    break
                if ruling[pos]:
                    while 0 <= pos + outward < n and ruling[pos + outward]:
                        pos += outward
                    return pos
                if has_content[pos]:
                    break
            return inner
        start = edge + outward * run            # 只是小縫：外側緊鄰內容，視同切到內容

    # (2) 邊界切到內容，往外不遠處就有空白：把被切到的內容完整包進來
    pos, steps = start, abs(start - edge)
    while steps < grow:
        nxt = pos + outward
        if nxt < 0 or nxt >= n:
            return pos
        if not has_content[nxt]:
            run = clear_run(nxt, outward)
            if run >= gap:
                return pos
            nxt += outward * run                # 跨過小縫，繼續往外
            steps += run
            if nxt < 0 or nxt >= n:
                return pos
        pos = nxt
        steps += 1
    # (3) 附近有表格線：貼齊最近的一條，並把線的厚度包進來
    for offset in range(grow + 1):
        for i in (edge + outward * offset, edge - outward * offset):
            if 0 <= i < n and ruling[i]:
                pos = i
                while 0 <= pos + outward < n and ruling[pos + outward]:
                    pos += outward
                return pos
    # (4) 往內不遠處有空白：只切到鄰近內容的一小角，把它排除
    pos = edge
    for _ in range(grow):
        nxt = pos + inward
        if nxt == limit_inner or nxt < 0 or nxt >= n:
            break
        if not has_content[nxt] and clear_run(nxt, inward) >= gap:
            return shrink_from(nxt)
        pos = nxt
    return edge                                 # (5) 都不是：尊重指定的座標


def _spanning(lines: np.ndarray, axis: int) -> np.ndarray:
    """哪些列（axis=1）或行（axis=0）是橫跨整個範圍的直線。"""
    if lines.size == 0:
        return np.zeros(lines.shape[1 - axis], bool)
    return lines.mean(axis=axis) >= 0.9


def _trim_passing_rulings(m: SnapMask, box: Box) -> Box:
    """邊上「只是路過」的表格線：若框內是一塊獨立內容（不含其他表格線），就把它們修掉。"""
    h, w = m.content.shape
    reach = max(6, int(0.012 * max(h, w)))
    x0, y0, x1, y1 = box.x0, box.y0, box.x1, box.y1

    def run_from(flags: np.ndarray, start: int, step: int) -> int:
        count, pos = 0, start
        while 0 <= pos < len(flags) and flags[pos]:
            count += 1
            pos += step
        return count

    rows = _spanning(m.line_h[y0:y1, x0:x1], 1)
    cols = _spanning(m.line_v[y0:y1, x0:x1], 0)
    top, bottom = run_from(rows, 0, 1), run_from(rows, len(rows) - 1, -1)
    left, right = run_from(cols, 0, 1), run_from(cols, len(cols) - 1, -1)

    def extends(strip: np.ndarray, axis: int) -> bool:
        return strip.size > 0 and float(strip.max(axis=axis).mean()) >= 0.8

    def continues_h(r0: int, r1: int) -> bool:
        """這條橫線是否往框外（左或右）繼續延伸——延伸出去就表示它屬於更大的表格。"""
        return extends(m.line_h[r0:r1, max(0, x0 - reach):x0], 0) or \
            extends(m.line_h[r0:r1, x1:min(w, x1 + reach)], 0)

    def continues_v(c0: int, c1: int) -> bool:
        return extends(m.line_v[max(0, y0 - reach):y0, c0:c1], 1) or \
            extends(m.line_v[y1:min(h, y1 + reach), c0:c1], 1)

    nx0, ny0, nx1, ny1 = x0, y0, x1, y1
    if top and continues_h(y0, y0 + top):
        ny0 = y0 + top
    if bottom and continues_h(y1 - bottom, y1):
        ny1 = y1 - bottom
    if left and continues_v(x0, x0 + left):
        nx0 = x0 + left
    if right and continues_v(x1 - right, x1):
        nx1 = x1 - right
    if (nx0, ny0, nx1, ny1) == (x0, y0, x1, y1) or nx1 - nx0 < 4 or ny1 - ny0 < 4:
        return box
    inner = m.content[ny0:ny1, nx0:nx1]
    if not inner.any():
        return box
    if _spanning(m.line_h[ny0:ny1, nx0:nx1], 1).any() or _spanning(m.line_v[ny0:ny1, nx0:nx1], 0).any():
        return box                                   # 框內還有表格線：要切的是表格，保留外框
    ys, xs = np.flatnonzero(inner.any(axis=1)), np.flatnonzero(inner.any(axis=0))
    return Box(nx0 + int(xs[0]), ny0 + int(ys[0]), nx0 + int(xs[-1]) + 1, ny0 + int(ys[-1]) + 1)


def snap_box(m: SnapMask, box: Box, grow_x: int, grow_y: int, pad: int = 0) -> Box:
    """在遮罩上貼齊方框（座標為遮罩的像素），並往空白處留白 ``pad`` 像素。框內沒有內容時原樣回傳。"""
    mask = m.content
    h, w = mask.shape
    box = box.clip(w, h)
    if box.is_empty() or not mask[box.y0:box.y1, box.x0:box.x1].any():
        return box
    unit = max(h, w)
    gap_x = max(2, int(round(0.004 * unit)))      # 左右方向：字距以下的縫不算空白
    gap_y = max(2, int(round(0.0012 * unit)))     # 上下方向：只需跨過筆畫之間的縫
    not_v = 1 - m.line_v                           # 判斷「列」有沒有內容時不看直向表格線
    not_h = 1 - m.line_h
    x0, y0, x1, y1 = box.x0, box.y0, box.x1, box.y1
    for _ in range(4):
        before = (x0, y0, x1, y1)
        rows_any = (mask[:, x0:x1] & not_v[:, x0:x1]).any(axis=1)
        rows_ruling = _spanning(m.line_h[:, x0:x1], 1)
        y0 = _snap_edge(rows_any, rows_ruling, y0, -1, grow_y, y1 - 1, gap_y)
        y1 = _snap_edge(rows_any, rows_ruling, y1 - 1, +1, grow_y, y0, gap_y) + 1
        cols_any = (mask[y0:y1, :] & not_h[y0:y1, :]).any(axis=0)
        cols_ruling = _spanning(m.line_v[y0:y1, :], 0)
        x0 = _snap_edge(cols_any, cols_ruling, x0, -1, grow_x, x1 - 1, gap_x)
        x1 = _snap_edge(cols_any, cols_ruling, x1 - 1, +1, grow_x, x0, gap_x) + 1
        if (x0, y0, x1, y1) == before:
            break
    snapped = Box(x0, y0, x1, y1)
    if snapped.is_empty():
        return box
    snapped = _trim_passing_rulings(m, snapped)
    # 留白只往空白處延伸，碰到別的內容（例如表格線）就停
    x0, y0, x1, y1 = snapped.x0, snapped.y0, snapped.x1, snapped.y1
    for _ in range(pad):
        if y0 > 0 and not mask[y0 - 1, x0:x1].any():
            y0 -= 1
        if y1 < h and not mask[y1, x0:x1].any():
            y1 += 1
        if x0 > 0 and not mask[y0:y1, x0 - 1].any():
            x0 -= 1
        if x1 < w and not mask[y0:y1, x1].any():
            x1 += 1
    return Box(x0, y0, x1, y1)


def snap_mask_box(m: SnapMask, box: Box, width: int, height: int, grow: float = 0.03,
                  pad: float = 0.004) -> Box:
    """用已算好的內容遮罩，對頁面像素座標的方框做貼齊並留白。``grow``、``pad`` 為相對頁面的比例。"""
    s = m.scale
    scaled = Box(int(np.floor(box.x0 * s)), int(np.floor(box.y0 * s)),
                 int(np.ceil(box.x1 * s)), int(np.ceil(box.y1 * s)))
    mh, mw = m.content.shape
    snapped = snap_box(m, scaled, max(1, int(round(grow * mw))), max(1, int(round(grow * mh))),
                       pad=int(round(pad * max(mh, mw))))
    full = Box(int(np.floor(snapped.x0 / s)), int(np.floor(snapped.y0 / s)),
               int(np.ceil(snapped.x1 / s)), int(np.ceil(snapped.y1 / s)))
    return full.clip(width, height)


def snap_page_box(img: np.ndarray, box: Box, grow: float = 0.03, pad: float = 0.004,
                  mask: SnapMask | None = None) -> Box:
    """對頁面像素座標的方框做貼齊並留白。``grow``、``pad`` 為相對頁面的比例。"""
    h, w = img.shape[:2]
    return snap_mask_box(mask if mask is not None else content_mask(img), box, w, h, grow, pad)


def paper_color(img: np.ndarray, m: SnapMask, box: Box) -> np.ndarray | None:
    """估計切圖周邊的紙張顏色（每個色版的中位數）；紙張像素太少時回傳 None。

    只取內容遮罩以外的像素，所以不受圖表本身顏色影響；取切圖附近而非整頁，
    可順便補償掃描照明不均。
    """
    h, w = img.shape[:2]
    margin = max(60, int(0.15 * max(box.w, box.h)))
    region = box.expand(margin).clip(w, h)
    mh, mw = m.content.shape
    r = Box(int(region.x0 * m.scale), int(region.y0 * m.scale),
            int(np.ceil(region.x1 * m.scale)), int(np.ceil(region.y1 * m.scale))).clip(mw, mh)
    if r.is_empty():
        return None
    blank = cv2.dilate(m.content[r.y0:r.y1, r.x0:r.x1], _rect(5, 5)) == 0
    if int(blank.sum()) < 200:
        return None
    patch = cv2.resize(img[region.y0:region.y1, region.x0:region.x1], (r.w, r.h),
                       interpolation=cv2.INTER_AREA)
    pixels = patch[blank]
    return np.median(pixels.reshape(len(pixels), -1), axis=0).astype(np.float32)


def is_near_white(level: np.ndarray) -> bool:
    """紙張是否接近白色（泛黃、偏灰都算；刻意使用的色紙不算）。"""
    return float(level.min()) >= 170.0 and float(level.max() - level.min()) <= 40.0


def whiten(arr: np.ndarray, level: np.ndarray) -> np.ndarray:
    """把紙張底色拉到白色（等同白平衡），內容的相對明暗與色彩不變。"""
    factors = np.minimum(255.0 / np.maximum(level, 1.0), 1.5)
    if arr.ndim == 2:
        factors = float(factors.mean())
    return np.clip(arr.astype(np.float32) * factors, 0, 255).astype(np.uint8)


def encode_best(arr: np.ndarray) -> tuple[bytes, str]:
    """選擇較合適的格式：一般用無損 PNG；大張且 PNG 明顯偏大的（照片、雜訊多的掃描）改用高品質 JPEG。"""
    png = encode_png(arr, 6)
    if len(png) > 300_000:
        jpg = encode_jpeg(arr, 92)
        if len(jpg) < 0.5 * len(png):
            return jpg, ".jpg"
    return png, ".png"


def crop_name(page: int, region: str | None, norm: Sequence[int]) -> str:
    if region:
        return f"p{page:03d}_{region}"
    return "p{:03d}_b{:04d}-{:04d}-{:04d}-{:04d}".format(page, *[int(v) for v in norm])


def make_crop(job: Job, cfg: Config, page: int, region: str | None = None,
              box_norm: Sequence[float] | None = None, name: str | None = None,
              snap: bool | None = None, pad: float | None = None,
              enhance: str | None = None, cache: dict[int, Any] | None = None,
              strip: Any | None = None, part: str | None = None, flip: bool = False,
              mirror: bool = False) -> dict[str, Any]:
    """切一張圖並登錄到工作區。``region``、``box_norm``、``strip`` 三者擇一。

    * ``region``：候選區塊編號（F1、T2、B5…），或 ``page``（整頁）、``content``（去掉頁邊空白）。
    * ``box_norm``：自訂千分座標 [x0, y0, x1, y1]。
    * ``strip``：噴印條編號（3 或 "S3"），搭配 ``part``：``full``＝整條（預設）、
      ``front``＝前段（不含噴嘴編號格線），或單獨一段 ``lines``／``solid``／``hatch``／``grid``。
      計數噴印（連續噴印的取樣圖形）只有 ``full``；``flip``＝再轉 180°（工具把正倒判反的時候用）。
    * ``flip`` 也可以搭配 ``box_norm``：用千分座標切出倒著印、但沒被偵測成噴印的圖形（例如和別的圖形
      疊在一起的計數噴印），切好後轉 180°。
    * ``mirror``＝再上下翻面（大字計數噴印是鏡像印的、工具判反的時候用；和 ``flip`` 一起＝左右翻面）。
      也可以搭配 ``box_norm``：切好後（先轉 180°，如果有 ``flip``）再上下翻面。
    * ``enhance``：``auto``（預設）＝紙張接近白色時把底色拉白，照片與色紙不處理；
      ``whiten``＝一律拉白；``none``＝完全保留掃描原貌。
    """
    if sum(value is not None for value in (region, box_norm, strip)) != 1:
        raise JobError("切圖需要指定 region（區塊編號）、box（千分座標）或 strip（噴印條編號）其中之一")
    width, height = job.page_size(page)
    cache = cache if cache is not None else {}
    if page not in cache:
        cache[page] = {"img": job.load_page(page)}
    img = cache[page]["img"]

    def page_mask() -> SnapMask:
        if "mask" not in cache[page]:
            cache[page]["mask"] = content_mask(img)
        return cache[page]["mask"]

    grow = float(cfg.get("crop.grow", 0.03))
    pad_value = float(cfg.get("crop.pad", 0.004)) if pad is None else float(pad)
    kind = "custom"
    region_id: str | None = None
    arr: np.ndarray | None = None
    rotated = 0.0
    pivot: list[float] | None = None
    if strip is not None:
        from .strips import strip_image, strip_record

        # 範圍已由噴印條偵測決定；歪的噴印條在這裡一併轉正
        arr, box, strip_id, part_key, rotated = strip_image(job, img, page, strip, part, flip=flip, mirror=mirror)
        pivot = strip_record(job, page, strip).get("pivot") if rotated else None
        kind, do_snap = "strip", False
        region_id = f"{strip_id}-{part_key}" + ("-flip" if flip else "") + ("-mirror" if mirror else "")
    elif (flip or mirror) and box_norm is None:
        raise JobError("\"flip\"（再轉 180°）、\"mirror\"（再翻面）只用在計數噴印或千分座標切圖：請搭配 strip 或 box 使用")
    elif region is not None:
        key = region.strip()
        if key.lower() == "page":
            box, kind, region_id = Box(0, 0, width, height), "page", "page"
            do_snap = False
        elif key.lower() == "content":
            m = page_mask()
            ys, xs = np.flatnonzero(m.content.any(axis=1)), np.flatnonzero(m.content.any(axis=0))
            if ys.size and xs.size:
                box = Box(int(xs[0] / m.scale), int(ys[0] / m.scale),
                          int(np.ceil((xs[-1] + 1) / m.scale)), int(np.ceil((ys[-1] + 1) / m.scale)))
                box = box.expand(int(round(pad_value * max(width, height)))).clip(width, height)
            else:
                box = Box(0, 0, width, height)
            kind, region_id, do_snap = "content", "content", False
        else:
            record = job.region(page, key)
            box, kind, region_id = Box.from_list(record["bbox"]), record["kind"], record["id"]
            do_snap = bool(snap) if snap is not None else False   # 偵測框已收緊，預設不再動
    else:
        box = Box.from_norm(list(box_norm), width, height)
        do_snap = bool(cfg.get("crop.snap", True)) if snap is None else bool(snap)

    if box.is_empty():
        raise JobError(f"第 {page} 頁的切圖範圍是空的：{box.as_list()}")
    if do_snap:
        box = snap_page_box(img, box, grow=grow, pad=pad_value, mask=page_mask())

    if arr is None:
        arr = img[box.y0:box.y1, box.x0:box.x1]
        if flip:                                          # 千分座標切圖再轉 180°
            arr = arr[::-1, ::-1]
        if mirror:                                        # 再上下翻面（鏡像印的圖形）
            arr = arr[::-1]
        if flip or mirror:
            region_id = (crop_name(page, None, box.to_norm(width, height)).split("_", 1)[1]
                         + ("-flip" if flip else "") + ("-mirror" if mirror else ""))
    arr = np.ascontiguousarray(arr)
    mode = str(enhance if enhance is not None else cfg.get("crop.enhance", "auto")).lower()
    if mode not in ("none", "auto", "whiten"):
        raise JobError(f"enhance 需為 none / auto / whiten：{mode!r}")
    applied = None
    if mode != "none" and kind not in ("photo", "page"):
        m = page_mask()
        level = paper_color(img, m, box)
        if level is None:
            level = paper_color(img, m, Box(0, 0, width, height))
        if level is not None and (mode == "whiten" or is_near_white(level)):
            arr = whiten(arr, level)
            applied = "whiten"
    norm = box.to_norm(width, height)
    stem = name or crop_name(page, region_id, norm)
    data, ext = encode_best(arr)
    job.crops_dir.mkdir(parents=True, exist_ok=True)
    for old in job.crops_dir.glob(stem + ".*"):       # 同名但不同副檔名的舊檔
        old.unlink()
    path = job.crops_dir / (stem + ext)
    path.write_bytes(data)
    page_info = job.page(page)
    record = {
        "file": job.rel(path),
        "page": page,
        "source_name": page_info.get("source_name", ""),
        "source_page": page_info.get("source_page", page),
        "region": region_id,
        "kind": kind,
        "bbox": box.as_list(),
        "norm": norm,
        "width": box.w,
        "height": box.h,
        "snapped": do_snap,
        "enhance": applied,
        "sha256": sha256_file(path),
    }
    if rotated:
        # 轉正的角度（度，正值＝原本右端較低）；bbox／norm 是「以 pivot 為軸轉正之後」的座標
        record["rotated"] = round(rotated, 3)
        if pivot:
            record["pivot"] = [round(float(pivot[0]), 1), round(float(pivot[1]), 1)]
    job.register_crop(record)
    return record
