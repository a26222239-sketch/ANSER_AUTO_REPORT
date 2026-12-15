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
from .imgio import from_pil, open_pdf, sha256_file, write_png
from .job import Job, JobError
from .preprocess import estimate_skew, rotate_image

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jpe", ".tif", ".tiff", ".bmp", ".webp", ".gif", ".jp2"}
PDF_EXTS = {".pdf"}
OFFICE_EXTS = {".doc", ".docx", ".odt", ".rtf", ".ppt", ".pptx", ".odp", ".xls", ".xlsx", ".ods"}
SUPPORTED_EXTS = IMAGE_EXTS | PDF_EXTS | OFFICE_EXTS

Log = Callable[[str], None]


def _natural_key(path: Path) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def source_roots(cfg: Config | None) -> list[Path]:
    """設定的來源資料夾（``source_root`` 可以是一個路徑或一串路徑），依設定順序。"""
    value = cfg.get("source_root") if cfg is not None else None
    if not value:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    return [Path(str(item)) for item in items if item]


def is_reachable(folder: Path) -> bool:
    """這台電腦現在讀不讀得到這個資料夾（別台電腦的磁碟、內網的 NAS 可能讀不到）。"""
    try:
        return folder.is_dir()
    except OSError:
        return False


def resolve_input(raw: str | Path, cfg: Config | None = None) -> Path:
    """解析使用者給的路徑：先照原樣找，找不到再依序到各個來源資料夾底下找。"""
    path = Path(raw)
    try:
        if path.exists():
            return path
    except OSError:
        pass
    if not path.is_absolute():
        for root in source_roots(cfg):
            candidate = root / path
            try:
                if candidate.exists():
                    return candidate
            except OSError:
                continue
    return path


UNREACHABLE_HINT = "它們在使用者的電腦或公司內網上，只有在能開啟它們的電腦上才讀得到。"


def _not_found(path: Path, cfg: Config | None) -> JobError:
    roots = source_roots(cfg)
    hint = ""
    if roots:
        reachable = [r for r in roots if is_reachable(r)]
        missing = [r for r in roots if r not in reachable]
        if reachable:
            hint += "\n（也到來源資料夾找過：" + "、".join(str(r) for r in reachable) + "）"
        if missing:
            hint += ("\n（來源資料夾目前連不到：" + "、".join(str(r) for r in missing)
                     + f"\n　{UNREACHABLE_HINT}）")
    return JobError(f"找不到檔案或資料夾：{path}{hint}")


def collect_inputs(paths: list[str | Path], cfg: Config | None = None) -> list[Path]:
    """展開資料夾並依自然順序排序（scan_2 排在 scan_10 前面）。

    路徑不存在時，會改到設定的來源資料夾 (``source_root``) 底下尋找。
    """
    out: list[Path] = []
    for raw in paths:
        path = resolve_input(raw, cfg)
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
            raise _not_found(path, cfg)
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
        pdf = open_pdf(path, password)
    except pdfium.PdfiumError as exc:
        hint = "（若檔案有密碼保護，請用 --password 提供密碼）" if "assword" in str(exc) else ""
        raise JobError(f"無法開啟 PDF：{path.name}：{exc}{hint}") from exc
    except OSError as exc:
        raise JobError(f"無法讀取檔案：{path}：{exc}") from exc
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


def pdf_page_count(path: Path, password: str | None = None) -> int:
    import pypdfium2 as pdfium

    try:
        pdf = open_pdf(path, password)
    except pdfium.PdfiumError as exc:
        hint = "（若檔案有密碼保護，請用 --password 提供密碼）" if "assword" in str(exc) else ""
        raise JobError(f"無法開啟 PDF：{path.name}：{exc}{hint}") from exc
    except OSError as exc:
        raise JobError(f"無法讀取檔案：{path}：{exc}") from exc
    try:
        return len(pdf)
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
            full_long = max(im.size)
            frame: Image.Image = im
            if full_long > 2 * max_long_side:
                # 超大影像（高解析度掃描）：解碼時就先縮小，避免一次佔用數 GB 記憶體
                if total == 1:
                    try:
                        im.draft(im.mode if im.mode in ("L", "RGB") else "RGB",
                                 (max_long_side, max_long_side))       # JPEG 可直接以 1/2、1/4、1/8 解碼
                    except Exception:
                        pass
                step = max(im.size) // max_long_side
                if step >= 2:
                    try:
                        frame = im.reduce(step)
                    except MemoryError as exc:
                        raise JobError(f"{path.name} 太大（{im.size[0]}×{im.size[1]} 像素），"
                                       "這台電腦的記憶體不足以開啟。") from exc
            arr = from_pil(ImageOps.exif_transpose(frame))
            h, w = arr.shape[:2]
            if max(h, w) > max_long_side:
                factor = max_long_side / max(h, w)
                arr = cv2.resize(arr, (int(round(w * factor)), int(round(h * factor))),
                                 interpolation=cv2.INTER_AREA)
            if dpi and max(arr.shape[:2]) != full_long:
                dpi = dpi * max(arr.shape[:2]) / full_long          # 縮小後的等效解析度
            estimated = dpi is None
            if dpi is None:  # 沒有解析度資訊時，以 A4 長邊估算
                dpi = max(arr.shape[:2]) / 11.69
            yield {"source_page": number, "source_pages": total, "image": arr,
                   "dpi": round(float(dpi), 1), "dpi_estimated": estimated, "text": "",
                   "scanned": True}


# ---------------------------------------------------------------- 主流程
def ingest(job: Job, cfg: Config, paths: list[str | Path], dpi: Any = None,
           pages: str | None = None, password: str | None = None,
           deskew: bool | None = None, all_pages: bool = False, log: Log = print,
           replay: dict[str, Any] | None = None) -> list[int]:
    """把掃描檔轉成頁面影像並登錄到工作區，回傳新增的頁碼（從 1 起算）。

    頁數很多的 PDF 預設不會整份讀入（上限 ``ingest.max_pages``）：請用 ``pages`` 指定範圍，
    或以 ``all_pages=True`` 明確要求全部處理。

    每讀入一個檔案，就在 ``job.data["ingest"]`` 記一筆（哪個檔案、哪幾頁、解析度的設定、每一頁實際校正的歪斜角度）；
    ``finalize`` 會把它寫進檔案資訊。``replay`` 給的是這樣的一筆紀錄：照它的設定與角度重做（不重新估計歪斜），
    重建工作區（:mod:`anser_report.restore`）用的——同一份掃描檔永遠得到同樣的頁面影像，和歪斜的估計方法改不改無關。
    """
    dpi_setting = dpi if dpi is not None else cfg.get("ingest.dpi", "auto")
    max_long_side = int(cfg.get("ingest.max_long_side", 6000))
    do_deskew = cfg.get("ingest.deskew", True) if deskew is None else deskew
    forced: list[float] | None = None
    if replay is not None:
        dpi_setting = replay.get("dpi", dpi_setting)
        max_long_side = int(replay.get("max_long_side", max_long_side))
        pages, all_pages = replay.get("pages"), True
        forced = [float(angle) for angle in replay["deskew"]]
        if len(paths) != 1:
            raise JobError("重做讀入的紀錄一次只能對一個檔案")
    wanted = parse_page_ranges(pages)
    added: list[int] = []

    max_pages = int(cfg.get("ingest.max_pages", 40) or 0)
    inputs = collect_inputs(paths, cfg)
    for path in inputs:                                # 先檢查頁數，避免處理到一半才發現太大
        if path.suffix.lower() in PDF_EXTS and max_pages and not all_pages:
            total = pdf_page_count(path, password)
            selected = total if wanted is None else sum(1 for n in wanted if n <= total)
            if selected > max_pages:
                raise JobError(
                    f"{path.name} 共 {total} 頁，這次要處理 {selected} 頁，超過一次處理的上限（{max_pages} 頁）。\n"
                    f"請先看縮圖：anser-report probe \"{path}\" --thumbs\n"
                    "再用 --pages 指定需要的頁（例如 --pages 1-10,25）；確定要全部處理請加 --all-pages。")
    for path in inputs:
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
            applied: list[float] = []
            for item in iterator:
                index = len(job.pages) + 1
                arr = item["image"]
                source["pages"] = item["source_pages"]
                angle = confidence = 0.0
                if forced is not None:              # 重做：照紀錄的角度轉，不重新估計
                    if count >= len(forced):
                        raise JobError(f"{path.name} 的頁數比紀錄的多（紀錄 {len(forced)} 頁）：不是同一份掃描檔")
                    angle = forced[count]
                    if angle:
                        arr = rotate_image(arr, angle)
                elif do_deskew:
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
                applied.append(angle)
                count += 1
                skew_note = f"，已校正歪斜 {angle:+.2f}°" if angle else ""
                log(f"  第 {index} 頁 ← {path.name} 第 {item['source_page']} 頁 "
                    f"（{record['width']}×{record['height']}，{record['dpi']:.0f} dpi{skew_note}）")
            if count == 0:
                log(f"  ⚠ {path.name}：指定的頁碼範圍內沒有頁面")
            if forced is not None and count != len(forced):
                raise JobError(f"{path.name} 讀到 {count} 頁，紀錄的是 {len(forced)} 頁：不是同一份掃描檔")
            job.data.setdefault("ingest", []).append({
                "op": "add", "source": path.name, "pages": pages or None,
                "dpi": dpi_setting, "max_long_side": max_long_side, "deskew": applied,
            })
        finally:
            if tmpdir is not None:
                tmpdir.cleanup()
        job.save()
    return added
