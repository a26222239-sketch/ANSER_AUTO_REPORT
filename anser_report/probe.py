"""探查：不讀入、不轉檔，快速了解一個資料夾或一個大檔案裡有什麼。

來源資料夾（例如公司 NAS）裡的檔案可能很大、很多。先用 ``anser-report probe`` 看清單、
頁數與尺寸，必要時加 ``--thumbs`` 產生低解析度縮圖，再決定要把哪些檔案的哪幾頁交給
``anser-report new`` 處理。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from PIL import Image

from .config import Config
from .ingest import (IMAGE_EXTS, OFFICE_EXTS, PDF_EXTS, UNREACHABLE_HINT, _natural_key, is_reachable,
                     parse_page_ranges, resolve_input, source_roots)
from .job import JobError, slugify
from .overlay import contact_sheet

Log = Callable[[str], None]
_HIDDEN_PREFIXES = (".", "~$", "$")
_SKIP_NAMES = {"thumbs.db", "desktop.ini"}


def human_size(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1024 or unit == "TB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024
    return f"{count:.1f} TB"


def file_kind(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in PDF_EXTS:
        return "PDF"
    if ext in IMAGE_EXTS:
        return "影像"
    if ext in OFFICE_EXTS:
        return "Office"
    return "其他"


def _visible(entry: os.DirEntry) -> bool:
    return not entry.name.startswith(_HIDDEN_PREFIXES) and entry.name.lower() not in _SKIP_NAMES


def _scan(path: Path) -> tuple[list[os.DirEntry], list[os.DirEntry]]:
    """列出一層：回傳 (子資料夾, 檔案)，各自依自然順序排序。讀不到時回傳空清單。"""
    try:
        with os.scandir(path) as it:
            entries = [e for e in it if _visible(e)]
    except OSError:
        return [], []
    dirs = sorted((e for e in entries if e.is_dir()), key=lambda e: _natural_key(Path(e.name)))
    files = sorted((e for e in entries if e.is_file()), key=lambda e: _natural_key(Path(e.name)))
    return dirs, files


# ---------------------------------------------------------------- 單一檔案
def pdf_info(path: Path, password: str | None = None, sample: int = 3) -> dict[str, Any]:
    """PDF 的頁數、頁面尺寸、是否為掃描檔、有無文字層（只讀前幾頁，不轉檔）。"""
    import pypdfium2 as pdfium

    from .imgio import open_pdf
    from .ingest import _native_scan_dpi

    info: dict[str, Any] = {}
    try:
        pdf = open_pdf(path, password)
    except pdfium.PdfiumError as exc:
        info["error"] = "需要密碼" if "assword" in str(exc) else f"無法開啟（{exc}）"
        return info
    except OSError as exc:
        info["error"] = f"無法讀取（{exc}）"
        return info
    try:
        info["pages"] = len(pdf)
        sizes, dpis, has_text = [], [], False
        for number in range(min(sample, len(pdf))):
            page = pdf[number]
            try:
                w_pt, h_pt = page.get_size()
                sizes.append((round(w_pt / 72 * 25.4), round(h_pt / 72 * 25.4)))
                native = _native_scan_dpi(page, w_pt, h_pt)
                if native:
                    dpis.append(native)
                try:
                    textpage = page.get_textpage()
                    try:
                        has_text = has_text or textpage.count_chars() > 20
                    finally:
                        textpage.close()
                except Exception:
                    pass
            finally:
                page.close()
        if sizes:
            info["page_mm"] = sizes[0]
        info["scanned"] = bool(dpis)
        if dpis:
            info["dpi"] = round(sum(dpis) / len(dpis))
        info["text_layer"] = has_text
    finally:
        pdf.close()
    return info


def image_info(path: Path) -> dict[str, Any]:
    """影像的像素尺寸、頁（影格）數與解析度（只讀檔頭）。"""
    info: dict[str, Any] = {}
    try:
        with Image.open(path) as im:
            info["width"], info["height"] = im.size
            info["frames"] = int(getattr(im, "n_frames", 1))
            info["mode"] = im.mode
            dpi = im.info.get("dpi")
            if dpi:
                try:
                    value = float(dpi[0] if isinstance(dpi, (tuple, list)) else dpi)
                    if 50 <= value <= 4800:
                        info["dpi"] = round(value)
                except (TypeError, ValueError):
                    pass
    except Exception as exc:
        info["error"] = f"無法開啟（{exc}）"
    return info


def describe_file(path: Path, details: bool = True) -> str:
    """一行描述：種類、大小、修改日期，以及頁數／尺寸等細節。"""
    try:
        stat = path.stat()
    except OSError as exc:
        return f"{path.name}　（讀不到：{exc}）"
    parts = [file_kind(path), human_size(stat.st_size), datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d")]
    ext = path.suffix.lower()
    if details and ext in PDF_EXTS:
        info = pdf_info(path)
        if "error" in info:
            parts.append(info["error"])
        else:
            parts.append(f"{info['pages']} 頁")
            if info.get("page_mm"):
                parts.append("{}×{} mm".format(*info["page_mm"]))
            parts.append(f"掃描檔 約 {info['dpi']} dpi" if info.get("scanned") else "數位 PDF")
            if info.get("text_layer"):
                parts.append("有文字層")
    elif details and ext in IMAGE_EXTS:
        info = image_info(path)
        if "error" in info:
            parts.append(info["error"])
        else:
            megapixels = info["width"] * info["height"] / 1e6
            shown = f"{megapixels:.0f}" if megapixels >= 10 else f"{megapixels:.1f}"
            parts.append(f"{info['width']}×{info['height']} px（{shown} 百萬像素）")
            if info.get("dpi"):
                parts.append(f"{info['dpi']} dpi")
            if info["frames"] > 1:
                parts.append(f"{info['frames']} 頁")
    return f"{path.name}　" + "｜".join(parts)


# ---------------------------------------------------------------- 資料夾
def probe_folder(root: Path, depth: int = 2, limit: int = 60, details_budget: int = 60,
                 log: Log = print) -> dict[str, Any]:
    """列出資料夾樹狀內容。

    ``depth``：往下幾層；``limit``：每個資料夾最多列出幾個檔案；
    ``details_budget``：最多對幾個檔案讀取頁數／尺寸（透過網路逐一開檔較慢）。
    """
    totals: dict[str, list[float]] = {}
    budget = [details_budget]
    counted = {"files": 0, "dirs": 0}

    def tally(entry: os.DirEntry) -> None:
        ext = Path(entry.name).suffix.lower() or "（無副檔名）"
        try:
            size = entry.stat().st_size
        except OSError:
            size = 0
        record = totals.setdefault(ext, [0, 0.0])
        record[0] += 1
        record[1] += size
        counted["files"] += 1

    def walk(path: Path, level: int, indent: str) -> None:
        dirs, files = _scan(path)
        for entry in files:
            tally(entry)
        shown = files[:limit]
        for entry in shown:
            want_details = budget[0] > 0 and Path(entry.name).suffix.lower() in (PDF_EXTS | IMAGE_EXTS)
            if want_details:
                budget[0] -= 1
            log(f"{indent}{describe_file(Path(entry.path), details=want_details)}")
        if len(files) > len(shown):
            log(f"{indent}… 另有 {len(files) - len(shown)} 個檔案未列出（加 --limit 可列更多）")
        for entry in dirs:
            counted["dirs"] += 1
            sub_dirs, sub_files = _scan(Path(entry.path))
            log(f"{indent}[資料夾] {entry.name}/　{len(sub_dirs)} 個子資料夾、{len(sub_files)} 個檔案")
            if level < depth:
                walk(Path(entry.path), level + 1, indent + "    ")
            else:
                for sub in sub_files:
                    tally(sub)

    log(f"資料夾：{root}")
    walk(root, 1, "  ")
    if totals:
        summary = "、".join(f"{ext} × {int(n)}（{human_size(size)}）"
                            for ext, (n, size) in sorted(totals.items(), key=lambda kv: -kv[1][1]))
        log(f"合計（已走訪的範圍）：{counted['files']} 個檔案、{counted['dirs']} 個資料夾｜{summary}")
    else:
        log("（沒有可列出的檔案）")
    if budget[0] <= 0:
        log("（檔案較多，後面的檔案只列出大小與日期；要看某個檔案的頁數與尺寸：anser-report probe <檔案>）")
    return {"files": counted["files"], "dirs": counted["dirs"], "by_ext": totals}


# ---------------------------------------------------------------- 縮圖
def _pdf_thumbs(path: Path, wanted: set[int] | None, thumb: int) -> Iterator[tuple[Image.Image, str]]:
    from .imgio import open_pdf

    pdf = open_pdf(path)
    try:
        for number in range(1, len(pdf) + 1):
            if wanted is not None and number not in wanted:
                continue
            page = pdf[number - 1]
            try:
                scale = thumb / max(page.get_size())
                yield page.render(scale=scale).to_pil().convert("RGB"), f"p{number}"
            finally:
                page.close()
    finally:
        pdf.close()


def load_thumbnail(path: Path, thumb: int, frame: int = 0) -> Image.Image:
    """以低解析度載入影像（JPEG 會在解碼時直接縮小，超大圖也不會吃掉大量記憶體）。"""
    with Image.open(path) as im:
        if frame:
            im.seek(frame)
        try:
            im.draft("RGB", (thumb, thumb))
        except Exception:
            pass
        factor = max(im.size) // (thumb * 2)
        picture = im.reduce(factor) if factor >= 2 else im.copy()
        picture.thumbnail((thumb, thumb))
        return picture.convert("RGB")


def _image_thumbs(path: Path, wanted: set[int] | None, thumb: int) -> Iterator[tuple[Image.Image, str]]:
    with Image.open(path) as im:
        frames = int(getattr(im, "n_frames", 1))
    for number in range(1, frames + 1):
        if wanted is not None and number not in wanted:
            continue
        yield load_thumbnail(path, thumb, number - 1), f"p{number}" if frames > 1 else path.name[:30]


def render_thumbs(cfg: Config, path: Path, pages: str | None = None, thumb: int = 380,
                  per_sheet: int = 30, max_items: int = 240) -> list[Path]:
    """產生縮圖總覽表（每張最多 ``per_sheet`` 格），存到 ``inbox/_probe/<名稱>/``（不進 git）。

    ``path`` 可以是 PDF、多頁 TIFF／單張影像，或裝著影像的資料夾。
    """
    wanted = parse_page_ranges(pages)
    title = path.name
    if path.is_dir():
        _, files = _scan(path)
        images = [Path(e.path) for e in files if Path(e.name).suffix.lower() in IMAGE_EXTS]
        if not images:
            raise JobError(f"這個資料夾裡沒有可產生縮圖的影像：{path}")

        def generate() -> Iterator[tuple[Image.Image, str]]:
            for number, image in enumerate(images, start=1):
                if wanted is not None and number not in wanted:
                    continue
                try:
                    yield load_thumbnail(image, thumb), f"{number}. {image.name[:28]}"
                except Exception:
                    continue

        items = generate()
    elif path.suffix.lower() in PDF_EXTS:
        items = _pdf_thumbs(path, wanted, thumb)
    elif path.suffix.lower() in IMAGE_EXTS:
        items = _image_thumbs(path, wanted, thumb)
    else:
        raise JobError(f"只能對 PDF、影像或影像資料夾產生縮圖：{path.name}")

    outdir = cfg.inbox_dir / "_probe" / (slugify(path.stem if path.is_file() else path.name) or "probe")
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("sheet-*.jpg"):
        old.unlink()
    sheets: list[Path] = []
    batch: list[tuple[Image.Image, str]] = []
    total = 0

    def flush() -> None:
        if not batch:
            return
        first, last = total - len(batch) + 1, total
        sheet = contact_sheet(batch, cols=6 if len(batch) > 12 else 4, thumb=thumb,
                              title=f"{title}  items {first}-{last}")
        out = outdir / f"sheet-{len(sheets) + 1:02d}.jpg"
        sheet.save(out, quality=85)
        sheets.append(out)
        batch.clear()

    for image, label in items:
        batch.append((image, label))
        total += 1
        if len(batch) >= per_sheet:
            flush()
        if total >= max_items:
            break
    flush()
    if not sheets:
        raise JobError("指定的範圍內沒有任何頁面可產生縮圖")
    return sheets


# ---------------------------------------------------------------- 入口
def probe(cfg: Config, target: str | None = None, depth: int = 2, limit: int = 60,
          thumbs: bool = False, pages: str | None = None, log: Log = print) -> list[Path]:
    """探查檔案或資料夾；``target`` 省略時為設定的來源資料夾（可有多個）。回傳產生的縮圖總覽表。"""
    roots = source_roots(cfg)
    if target is None:
        if not roots:
            raise JobError("請指定要探查的檔案或資料夾，或在 anser.yaml 設定 source_root（來源資料夾）。")
        reachable = [r for r in roots if is_reachable(r)]
        if not reachable:
            raise JobError("連不到來源資料夾：\n" + "\n".join(f"  - {r}" for r in roots)
                           + f"\n{UNREACHABLE_HINT}\n"
                           "請在那台電腦上執行本指令（或由 Claude 透過已連線的電腦執行）。")
        for root in roots:
            if root not in reachable:
                log(f"（連不到，略過：{root}）")
        targets = reachable
    else:
        path = resolve_input(target, cfg)
        try:
            exists = path.exists()
        except OSError:
            exists = False
        if not exists:
            missing = [r for r in roots if not is_reachable(r)]
            if missing and (not Path(target).is_absolute() or any(str(path).startswith(str(r)) for r in missing)):
                raise JobError(f"找不到：{path}\n來源資料夾目前連不到："
                               + "、".join(str(r) for r in missing) + f"\n{UNREACHABLE_HINT}")
            raise JobError(f"找不到檔案或資料夾：{path}")
        targets = [path]

    sheets: list[Path] = []
    for number, path in enumerate(targets):
        if number:
            log("")
        if path.is_dir():
            probe_folder(path, depth=depth, limit=limit, log=log)
        else:
            log(describe_file(path))
            log(f"完整路徑：{path}")
        if thumbs:
            try:
                made = render_thumbs(cfg, path, pages=pages)
            except JobError as exc:
                if len(targets) == 1:
                    raise
                log(f"（{path.name}：{exc}）")
                continue
            for sheet in made:
                log(f"縮圖總覽：{sheet}")
            sheets.extend(made)
    return sheets
