"""掃描檔 → 頁面影像。

支援 PDF（掃描式或數位式）、多頁 TIFF、JPG/PNG/BMP/WebP 等影像；
Office 文件會先經 LibreOffice 轉成 PDF 再處理。
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator

import cv2
import numpy as np
from PIL import Image, ImageOps

from .config import Config
from .imgio import from_pil, sha256_file, write_png
from .job import Job, JobError
from .preprocess import estimate_skew, rotate_image

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jpe", ".tif", ".tiff", ".bmp", ".webp", ".gif", ".jp2"}
PDF_EXTS = {".pdf"}
OFFICE_EXTS = {".doc", ".docx", ".odt", ".rtf", ".ppt", ".pptx", ".odp", ".xls", ".xlsx", ".ods"}
SUPPORTED_EXTS = IMAGE_EXTS | PDF_EXTS | OFFICE_EXTS

Log = Callable[[str], None]


def _natural_key(path: Path) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def collect_inputs(paths: list[str | Path]) -> list[Path]:
    """展開資料夾並依自然順序排序（scan_2 排在 scan_10 前面）。"""
    out: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            found = [p for p in path.iterdir()
                     if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
                     and not p.name.startswith((".", "~$"))]
            out.extend(sorted(found, key=_natural_key))
        elif path.is_file():
            if path.suffix.lower() not in SUPPORTED_EXTS:
                raise JobError(f"不支援的檔案類型：{path.name}（支援："
                               f"{'、'.join(sorted(SUPPORTED_EXTS))}）")
            out.append(path)
        else:
            raise JobError(f"找不到檔案或資料夾：{path}")
    if not out:
        raise JobError("沒有找到任何可處理的掃描檔")
    return out


def parse_page_ranges(text: str | None) -> set[int] | None:
    """解析頁碼範圍，例如 ``1-3,7,10-`` 之外的寫法 ``1-3,7``；None 表示全部。"""
    if not text:
        return None
    pages: set[int] = set()
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise JobError(f"頁碼範圍格式錯誤：{part!r}（範例：1-3,7）")
        start = int(m.group(1))
        end = int(m.group(2) or start)
        if start < 1 or end < start:
            raise JobError(f"頁碼範圍錯誤：{part!r}")
        pages.update(range(start, end + 1))
    return pages


# ---------------------------------------------------------------- PDF
def _native_scan_dpi(page: Any, w_pt: float, h_pt: float) -> float | None:
    """若頁面主要由一張大圖構成（掃描檔），回傳該圖的原始解析度。"""
    import pypdfium2.raw as pdfium_c

    best: float | None = None
    try:
        objects = page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=3)
        for obj in objects:
            try:
                px_w, px_h = obj.get_px_size()
                left, bottom, right, top = obj.get_bounds()
            except Exception:
                continue
            bw, bh = right - left, top - bottom
            if bw <= 0 or bh <= 0 or px_w <= 0 or px_h <= 0:
                continue
            if (bw * bh) / (w_pt * h_pt) < 0.5:
                continue
            dpi = float(np.sqrt((px_w * px_h) / ((bw / 72.0) * (bh / 72.0))))
            best = dpi if best is None else max(best, dpi)
    except Exception:
        return None
    return best


def _iter_pdf(path: Path, dpi_setting: Any, max_long_side: int, wanted: set[int] | None,
              password: str | None) -> Iterator[dict[str, Any]]:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(str(path), password=password)
    except pdfium.PdfiumError as exc:
        hint = "（若檔案有密碼保護，請用 --password 提供密碼）" if "assword" in str(exc) else ""
        raise JobError(f"無法開啟 PDF：{path.name}：{exc}{hint}") from exc
    try:
        total = len(pdf)
        for number in range(1, total + 1):
            if wanted is not None and number not in wanted:
                continue
            page = pdf[number - 1]
            try:
                w_pt, h_pt = page.get_size()
                native = _native_scan_dpi(page, w_pt, h_pt)
                if str(dpi_setting).lower() == "auto":
                    dpi = float(min(max(native, 150.0), 400.0)) if native else 300.0
                else:
                    dpi = float(dpi_setting)
                long_px = max(w_pt, h_pt) / 72.0 * dpi
                if long_px > max_long_side:
                    dpi *= max_long_side / long_px
                bitmap = page.render(scale=dpi / 72.0)
                arr = from_pil(bitmap.to_pil())
                text = ""
                try:
                    textpage = page.get_textpage()
                    try:
                        if textpage.count_chars() > 0:
                            text = textpage.get_text_bounded() or ""
                    finally:
                        textpage.close()
                except Exception:
                    text = ""
                yield {"source_page": number, "source_pages": total, "image": arr,
                       "dpi": round(dpi, 1), "text": text.strip(), "scanned": native is not None}
            finally:
                page.close()
    finally:
        pdf.close()


# ---------------------------------------------------------------- 影像
def _image_dpi(im: Image.Image) -> float | None:
    info = im.info.get("dpi")
    try:
        if info:
            value = float(max(info[0], info[1])) if isinstance(info, (tuple, list)) else float(info)
            if 50 <= value <= 2400 and round(value) not in (72, 96):
                return value
    except Exception:
        pass
    return None


def _iter_image(path: Path, max_long_side: int, wanted: set[int] | None) -> Iterator[dict[str, Any]]:
    try:
        im = Image.open(path)
    except Exception as exc:
        raise JobError(f"無法開啟影像：{path.name}：{exc}") from exc
    with im:
        total = int(getattr(im, "n_frames", 1))
        for number in range(1, total + 1):
            if wanted is not None and number not in wanted:
                continue
            im.seek(number - 1)
            dpi = _image_dpi(im)
            arr = from_pil(ImageOps.exif_transpose(im))
            h, w = arr.shape[:2]
            if max(h, w) > max_long_side:
                factor = max_long_side / max(h, w)
                arr = cv2.resize(arr, (int(round(w * factor)), int(round(h * factor))),
                                 interpolation=cv2.INTER_AREA)
                dpi = dpi * factor if dpi else None
            estimated = dpi is None
            if dpi is None:  # 沒有解析度資訊時，以 A4 長邊估算
                dpi = max(arr.shape[:2]) / 11.69
            yield {"source_page": number, "source_pages": total, "image": arr,
                   "dpi": round(float(dpi), 1), "dpi_estimated": estimated, "text": "",
                   "scanned": True}


# ---------------------------------------------------------------- 主流程
def ingest(job: Job, cfg: Config, paths: list[str | Path], dpi: Any = None,
           pages: str | None = None, password: str | None = None,
           deskew: bool | None = None, log: Log = print) -> list[int]:
    """把掃描檔轉成頁面影像並登錄到工作區，回傳新增的頁碼（從 1 起算）。"""
    dpi_setting = dpi if dpi is not None else cfg.get("ingest.dpi", "auto")
    max_long_side = int(cfg.get("ingest.max_long_side", 6000))
    do_deskew = cfg.get("ingest.deskew", True) if deskew is None else deskew
    wanted = parse_page_ranges(pages)
    added: list[int] = []

    for path in collect_inputs(paths):
        ext = path.suffix.lower()
        source_index = len(job.data["sources"])
        try:
            stored_path = str(path.resolve().relative_to(cfg.root))
        except ValueError:
            stored_path = str(path.resolve())
        source = {
            "name": path.name,
            "path": stored_path,
            "kind": "pdf" if ext in PDF_EXTS else "image" if ext in IMAGE_EXTS else "office",
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "pages": 0,
        }
        job.data["sources"].append(source)

        tmpdir: tempfile.TemporaryDirectory | None = None
        try:
            if ext in OFFICE_EXTS:
                from .render import soffice_convert

                tmpdir = tempfile.TemporaryDirectory(prefix="anser_office_")
                pdf_path = soffice_convert(path, Path(tmpdir.name), "pdf")
                iterator = _iter_pdf(pdf_path, dpi_setting, max_long_side, wanted, None)
            elif ext in PDF_EXTS:
                iterator = _iter_pdf(path, dpi_setting, max_long_side, wanted, password)
            else:
                iterator = _iter_image(path, max_long_side, wanted)

            count = 0
            for item in iterator:
                index = len(job.pages) + 1
                arr = item["image"]
                source["pages"] = item["source_pages"]
                angle = confidence = 0.0
                if do_deskew:
                    angle, confidence = estimate_skew(arr)
                    if confidence >= 1.5 and 0.1 <= abs(angle) <= 7.0:
                        arr = rotate_image(arr, angle)
                    else:
                        angle = 0.0
                file = job.pages_dir / f"p{index:03d}.png"
                write_png(file, arr, compress=1)
                record: dict[str, Any] = {
                    "index": index,
                    "source": source_index,
                    "source_name": path.name,
                    "source_page": item["source_page"],
                    "file": job.rel(file),
                    "width": int(arr.shape[1]),
                    "height": int(arr.shape[0]),
                    "dpi": item["dpi"],
                    "color": arr.ndim == 3,
                    "rotation": 0,
                    "deskew": angle,
                    "deskew_confidence": confidence,
                    "regions": [],
                }
                if item.get("dpi_estimated"):
                    record["dpi_estimated"] = True
                if item["text"]:
                    text_file = job.pages_dir / f"p{index:03d}.txt"
                    text_file.write_text(item["text"], encoding="utf-8")
                    record["text_file"] = job.rel(text_file)
                job.pages.append(record)
                added.append(index)
                count += 1
                skew_note = f"，已校正歪斜 {angle:+.2f}°" if angle else ""
                log(f"  第 {index} 頁 ← {path.name} 第 {item['source_page']} 頁 "
                    f"（{record['width']}×{record['height']}，{record['dpi']:.0f} dpi{skew_note}）")
            if count == 0:
                log(f"  ⚠ {path.name}：指定的頁碼範圍內沒有頁面")
        finally:
            if tmpdir is not None:
                tmpdir.cleanup()
        job.save()
    return added
