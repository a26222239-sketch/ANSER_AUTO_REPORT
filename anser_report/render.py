"""把簡報轉成預覽圖（經 LibreOffice 轉 PDF，再以 pdfium 轉成 PNG）。

預覽圖只用於檢查版面；LibreOffice 的排版與 PowerPoint 略有差異，而且本機若沒有母片指定的
字型（例如微軟正黑體），會以替代字型顯示——這不影響實際產出的 PPTX。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .overlay import contact_sheet


class RenderError(Exception):
    pass


_SOFFICE_CANDIDATES = [
    "/usr/bin/soffice",
    "/usr/bin/libreoffice",
    "/usr/local/bin/soffice",
    "/opt/libreoffice/program/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "C:/Program Files/LibreOffice/program/soffice.exe",
    "C:/Program Files (x86)/LibreOffice/program/soffice.exe",
]


def find_soffice() -> str | None:
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in _SOFFICE_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


def soffice_convert(src: str | Path, outdir: str | Path, fmt: str = "pdf", timeout: int = 300) -> Path:
    """用 LibreOffice 轉檔，回傳輸出檔路徑。"""
    soffice = find_soffice()
    if not soffice:
        raise RenderError("找不到 LibreOffice (soffice)，無法轉檔或產生預覽圖。")
    src, outdir = Path(src).resolve(), Path(outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="anser_lo_") as profile:
        command = [
            soffice, f"-env:UserInstallation={Path(profile).as_uri()}",
            "--headless", "--norestore", "--nolockcheck",
            "--convert-to", fmt, "--outdir", str(outdir), str(src),
        ]
        env = dict(os.environ, HOME=profile)
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise RenderError(f"LibreOffice 轉檔逾時（{timeout} 秒）：{src.name}") from exc
    target = outdir / (src.stem + "." + fmt.split(":")[0])
    if not target.is_file():
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RenderError(f"LibreOffice 轉檔失敗：{src.name}\n{detail}")
    return target


def pdf_to_pngs(pdf_path: str | Path, outdir: str | Path, width: int = 1600,
                prefix: str = "slide") -> list[Path]:
    import pypdfium2 as pdfium

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for number in range(len(pdf)):
            page = pdf[number]
            try:
                scale = width / float(page.get_width())
                image = page.render(scale=scale).to_pil().convert("RGB")
                path = outdir / f"{prefix}-{number + 1:02d}.png"
                image.save(path)
                out.append(path)
            finally:
                page.close()
    finally:
        pdf.close()
    return out


def render_pptx(pptx_path: str | Path, outdir: str | Path, width: int = 1600,
                prefix: str = "slide", keep_pdf: bool = False) -> list[Path]:
    """簡報 → 每張投影片一張 PNG。"""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob(f"{prefix}-*.png"):
        old.unlink()
    with tempfile.TemporaryDirectory(prefix="anser_pdf_") as tmp:
        pdf = soffice_convert(pptx_path, tmp, "pdf")
        pngs = pdf_to_pngs(pdf, outdir, width=width, prefix=prefix)
        if keep_pdf:
            shutil.copyfile(pdf, outdir / (Path(pptx_path).stem + ".pdf"))
    return pngs


def slides_sheet(pngs: list[Path], out: str | Path, title: str = "", thumb: int = 640) -> Path:
    """投影片預覽總表。"""
    items = [(p, f"slide {n}") for n, p in enumerate(pngs, start=1)]
    cols = 1 if len(items) == 1 else 2 if len(items) <= 6 else 3
    sheet = contact_sheet(items, cols=cols, thumb=thumb, title=title)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 總表會進版控，存成 JPEG 以控制大小
    sheet.save(out, quality=88) if out.suffix.lower() in (".jpg", ".jpeg") else sheet.save(out)
    return out
