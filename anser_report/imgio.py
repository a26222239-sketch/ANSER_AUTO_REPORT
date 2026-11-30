"""影像讀寫小工具。陣列一律為 uint8：彩色 (H, W, 3) RGB，或灰階 (H, W)。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

# 高解析度掃描可能非常大（A4 @ 2400dpi 約 5.6 億像素），放寬 Pillow 的保護上限；
# 讀入時會在解碼階段先縮小（見 ingest._iter_image），不會真的把整張圖攤開在記憶體裡處理。
Image.MAX_IMAGE_PIXELS = 1_500_000_000


def open_pdf(path: str | Path, password: str | None = None):
    """開啟 PDF（pypdfium2）。

    由 Python 開檔再交給 PDFium 依需要讀取，而不是把路徑交給 PDFium 自己開：
    這樣網路磁碟 (UNC) 與含中文的路徑在 Windows 上也能正確開啟，大檔案也不必整個載入記憶體。
    """
    import pypdfium2 as pdfium

    handle = open(path, "rb")
    try:
        return pdfium.PdfDocument(handle, password=password, autoclose=True)
    except Exception:
        handle.close()
        raise


def read_image(path: str | Path) -> np.ndarray:
    """讀取影像為 RGB 或灰階陣列（支援含非 ASCII 字元的路徑）。"""
    data = np.fromfile(str(path), dtype=np.uint8)
    arr = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if arr is None:
        raise ValueError(f"無法讀取影像：{path}")
    if arr.dtype != np.uint8:
        arr = cv2.normalize(arr, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    if arr.ndim == 2:
        return arr
    if arr.shape[2] == 4:
        arr = cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
    return cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)


def _encode(ext: str, arr: np.ndarray, params: list[int]) -> bytes:
    bgr = arr if arr.ndim == 2 else cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(ext, bgr, params)
    if not ok:
        raise ValueError(f"影像編碼失敗（{ext}）")
    return buf.tobytes()


def encode_png(arr: np.ndarray, compress: int = 3) -> bytes:
    return _encode(".png", arr, [cv2.IMWRITE_PNG_COMPRESSION, int(compress)])


def encode_jpeg(arr: np.ndarray, quality: int = 90) -> bytes:
    # 4:4:4 取樣，避免紅色印章、藍色筆跡邊緣出現色暈
    params = [cv2.IMWRITE_JPEG_QUALITY, int(quality)]
    if hasattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR"):
        params += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
    return _encode(".jpg", arr, params)


def write_png(path: str | Path, arr: np.ndarray, compress: int = 3) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_png(arr, compress))


def write_jpeg(path: str | Path, arr: np.ndarray, quality: int = 90) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_jpeg(arr, quality))


def to_pil(arr: np.ndarray) -> Image.Image:
    return Image.fromarray(arr)


def from_pil(img: Image.Image) -> np.ndarray:
    """PIL 影像 → RGB/灰階 uint8 陣列。透明底合成到白色，CMYK、調色盤、16 位元等一併處理。"""
    mode = img.mode
    if mode in ("RGBA", "LA", "PA") or (mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(background, rgba).convert("RGB")
    elif mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        data = np.asarray(img).astype(np.float32)
        hi = float(data.max()) if data.size else 0.0
        scale = 255.0 / hi if hi > 255 else 1.0
        img = Image.fromarray(np.clip(data * scale, 0, 255).astype(np.uint8))
    elif mode == "1":
        img = img.convert("L")
    elif mode not in ("RGB", "L"):
        img = img.convert("RGB")
    arr = np.asarray(img)
    return collapse_gray(arr)


def collapse_gray(arr: np.ndarray) -> np.ndarray:
    """三個色版幾乎相同時轉成灰階，節省空間與運算。"""
    if arr.ndim == 3:
        sample = arr[::7, ::7].astype(np.int16)
        spread = np.abs(sample.max(axis=2) - sample.min(axis=2))
        if spread.size and int(spread.max()) <= 3:
            return np.ascontiguousarray(arr[..., 1])
    return np.ascontiguousarray(arr)


def to_gray(arr: np.ndarray) -> np.ndarray:
    return arr if arr.ndim == 2 else cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)


def to_rgb(arr: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(arr, cv2.COLOR_GRAY2RGB) if arr.ndim == 2 else arr


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
