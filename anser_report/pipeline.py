"""把各模組串起來的頁面級流程：區塊偵測、標記圖、放大圖、總覽表。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .config import Config
from .geometry import Box
from .imgio import read_image, write_png
from .job import Job, JobError
from .layout import detect_regions
from .overlay import contact_sheet, render_view, render_zoom
from .preprocess import estimate_skew, rotate_image, rotate_quarter

ALL_LAYERS = ("figure", "table", "text")


def analyze_page(job: Job, cfg: Config, index: int, img: np.ndarray | None = None,
                 debug: bool = False) -> dict[str, Any]:
    """偵測一頁的候選區塊並寫回工作區；同時重畫標記圖。"""
    page = job.page(index)
    img = img if img is not None else job.load_page(index)
    debug_dir = job.work / "debug" / f"p{index:03d}" if debug else None
    regions, info = detect_regions(img, debug_dir=debug_dir)
    height, width = img.shape[:2]
    page["width"], page["height"] = int(width), int(height)
    page["regions"] = [r.to_dict(width, height) for r in regions]
    page["layout"] = info
    # 頁面內容改變後，舊的切圖座標與測試項目的判定不再可靠
    job.data["crops"] = [c for c in job.crops if c["page"] != index]
    page.pop("classify", None)
    render_page_view(job, cfg, index, img=img)
    return page


def render_page_view(job: Job, cfg: Config, index: int, img: np.ndarray | None = None,
                     size: int | None = None, layers: Sequence[str] = ALL_LAYERS,
                     text_labels: bool = False, out: Path | None = None) -> Path:
    page = job.page(index)
    img = img if img is not None else job.load_page(index)
    title = f"p{index} of {len(job.pages)}  {page['width']}x{page['height']}px"
    view = render_view(img, page.get("regions", []), size=size or int(cfg.get("view.size", 1600)),
                       layers=layers, text_labels=text_labels, title=title)
    path = out or job.view_path(index)
    path.parent.mkdir(parents=True, exist_ok=True)
    view.save(path)
    return path


def render_overview(job: Job, pages: Sequence[int] | None = None, thumb: int = 520) -> Path:
    """所有頁面的縮圖總覽（不含標記），用來快速判斷頁面方向與內容類型。"""
    indices = list(pages) if pages else [p["index"] for p in job.pages]
    if not indices:
        raise JobError("這份報告還沒有任何頁面")
    items = []
    for index in indices:
        page = job.page(index)
        label = f"p{index}  {page.get('source_name', '')[:28]} #{page.get('source_page', index)}"
        items.append((job.page_path(index), label))
    sheet = contact_sheet(items, thumb=thumb, title=f"{job.report_id}: {len(indices)} page(s)")
    path = job.work / "overview.png"
    sheet.save(path)
    return path


def render_page_zoom(job: Job, index: int, box_norm: Sequence[float] | None = None,
                     region: str | None = None, margin: float = 0.06, size: int = 1500,
                     show_regions: bool = True) -> Path:
    """放大頁面的一部分。``box_norm`` 為千分座標；``region`` 為區塊編號。"""
    img = job.load_page(index)
    height, width = img.shape[:2]
    if region:
        box = job.region_box(index, region)
        tag = region
    elif box_norm is not None:
        box = Box.from_norm(list(box_norm), width, height)
        tag = "b{:04d}-{:04d}-{:04d}-{:04d}".format(*box.to_norm(width, height))
    else:
        raise JobError("放大需要指定 box（千分座標）或 region（區塊編號）")
    if box.is_empty():
        raise JobError("放大範圍是空的")
    pad = int(round(margin * max(box.w, box.h)))
    box = box.expand(pad).clip(width, height)
    regions = job.regions(index) if show_regions else []
    view = render_zoom(img, box, size=size, regions=regions, title=f"p{index}")
    path = job.work / "zoom" / f"p{index:03d}_{tag}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    view.save(path)
    return path


def render_tiles(job: Job, index: int, rows: int = 2, cols: int = 2, overlap: float = 0.06,
                 size: int = 1500) -> list[Path]:
    """把整頁切成數塊放大圖（相鄰塊略為重疊），用來完整閱讀小字。"""
    out: list[Path] = []
    step_x, step_y = 1000.0 / cols, 1000.0 / rows
    for r in range(rows):
        for c in range(cols):
            box = [max(0.0, c * step_x - overlap * 1000), max(0.0, r * step_y - overlap * 1000),
                   min(1000.0, (c + 1) * step_x + overlap * 1000),
                   min(1000.0, (r + 1) * step_y + overlap * 1000)]
            out.append(render_page_zoom(job, index, box_norm=box, margin=0.0, size=size,
                                        show_regions=False))
    return out


def render_crops_sheet(job: Job, thumb: int = 420) -> Path | None:
    """切圖總覽表，用來檢查每張切圖是否完整、有無切到不該切的內容。"""
    if not job.crops:
        return None
    items = []
    for crop in job.crops:
        if not (job.root / crop["file"]).is_file():
            continue
        label = f"{Path(crop['file']).stem}  {crop['width']}x{crop['height']}"
        items.append((job.root / crop["file"], label))
    if not items:
        return None
    sheet = contact_sheet(items, thumb=thumb, title=f"{job.report_id}: {len(items)} crop(s)")
    path = job.work / "crops_sheet.png"
    sheet.save(path)
    return path


def _log_step(job: Job, op: str, index: int, angle: float) -> None:
    """在 ``job.data["ingest"]`` 記下改動頁面影像的步驟（重建工作區時照著重做）；連續幾頁同樣的動作併成一筆。"""
    steps = job.data.setdefault("ingest", [])
    if steps and steps[-1].get("op") == op and steps[-1].get("angle") == angle and index not in steps[-1]["pages"]:
        steps[-1]["pages"].append(index)
    else:
        steps.append({"op": op, "pages": [index], "angle": angle})


def rotate_page(job: Job, cfg: Config, index: int, degrees: float, debug: bool = False) -> dict[str, Any]:
    """旋轉頁面（順時針為正）。90 的倍數為無損旋轉；其他角度視為手動歪斜校正。"""
    page = job.page(index)
    img = job.load_page(index)
    _log_step(job, "rotate", index, float(degrees))
    if float(degrees) % 90 == 0:
        img = rotate_quarter(img, int(degrees))
        page["rotation"] = (int(page.get("rotation", 0)) + int(degrees)) % 360
    else:
        img = rotate_image(img, -float(degrees))
        page["deskew"] = round(float(page.get("deskew", 0.0)) - float(degrees), 2)
    write_png(job.page_path(index), img, compress=1)
    analyze_page(job, cfg, index, img=img, debug=debug)
    return page


def deskew_page(job: Job, cfg: Config, index: int, angle: float | None = None) -> tuple[float, float]:
    """重新估計並校正歪斜，回傳 (角度, 可信度)；不夠可信或角度太小時不動。

    ``angle`` 有值時照這個角度轉（重建工作區時照紀錄重做），不重新估計。"""
    img = job.load_page(index)
    if angle is None:
        angle, confidence = estimate_skew(img)
    else:
        angle, confidence = float(angle), 99.0
    if confidence >= 1.5 and abs(angle) >= 0.1:
        _log_step(job, "deskew", index, angle)
        img = rotate_image(img, angle)
        page = job.page(index)
        page["deskew"] = round(float(page.get("deskew", 0.0)) + angle, 2)
        write_png(job.page_path(index), img, compress=1)
        analyze_page(job, cfg, index, img=img)
    return angle, confidence


def page_text(job: Job, index: int) -> str:
    """PDF 內嵌的文字層（數位 PDF 或已做過 OCR 的掃描檔才有）。"""
    rel = job.page(index).get("text_file")
    if not rel:
        return ""
    path = job.root / rel
    return path.read_text(encoding="utf-8") if path.is_file() else ""


__all__ = [
    "ALL_LAYERS", "analyze_page", "render_page_view", "render_overview", "render_page_zoom",
    "render_tiles", "render_crops_sheet", "rotate_page", "deskew_page", "page_text", "read_image",
]
