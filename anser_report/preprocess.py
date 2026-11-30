"""掃描頁前處理：歪斜偵測與旋轉。"""

from __future__ import annotations

import cv2
import numpy as np

from .imgio import to_gray


def _ink_mask(gray: np.ndarray, long_side: int = 1000) -> np.ndarray:
    """縮小後取出墨跡遮罩（0/1），並清掉邊緣的掃描黑邊。"""
    h, w = gray.shape
    scale = min(1.0, long_side / max(h, w))
    if scale < 1.0:
        gray = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))),
                          interpolation=cv2.INTER_AREA)
    bw = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 15)
    h, w = bw.shape
    margin = max(2, int(0.03 * min(h, w)))
    bw[:margin] = 0
    bw[-margin:] = 0
    bw[:, :margin] = 0
    bw[:, -margin:] = 0
    return bw


def _profile_score(bw: np.ndarray, angle: float) -> float:
    """旋轉後的投影銳利度：文字行、表格線對齊座標軸時最大。"""
    h, w = bw.shape
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    rot = cv2.warpAffine(bw, matrix, (w, h), flags=cv2.INTER_NEAREST)
    rows = rot.sum(axis=1, dtype=np.float64)
    cols = rot.sum(axis=0, dtype=np.float64)
    return float((np.diff(rows) ** 2).sum() + (np.diff(cols) ** 2).sum())


def estimate_skew(img: np.ndarray, max_angle: float = 7.0) -> tuple[float, float]:
    """估計歪斜角度。

    回傳 ``(angle, confidence)``：把影像以 ``rotate_image(img, angle)`` 旋轉即可轉正；
    confidence 為最佳角度的投影銳利度相對於一般角度的倍數，越高越可信（低於約 1.5 不建議套用）。
    """
    bw = _ink_mask(to_gray(img))
    if bw.mean() < 0.002:  # 幾乎空白的頁面
        return 0.0, 0.0

    coarse = np.arange(-max_angle, max_angle + 1e-6, 0.5)
    scores = np.array([_profile_score(bw, a) for a in coarse])
    best = float(coarse[int(scores.argmax())])
    baseline = float(np.median(scores)) + 1e-9
    confidence = float(scores.max()) / baseline

    for step in (0.1, 0.02):
        span = step * 5
        fine = np.arange(best - span, best + span + 1e-9, step)
        fine_scores = [_profile_score(bw, a) for a in fine]
        best = float(fine[int(np.argmax(fine_scores))])
    return round(best, 2), round(confidence, 2)


def _edge_color(img: np.ndarray) -> tuple[float, ...]:
    """影像最外圈的代表色（中位數）：乾淨的掃描檔是紙色，有掃描黑邊時是黑邊的顏色。"""
    ring = max(2, int(0.01 * min(img.shape[:2])))
    strips = [img[:ring], img[-ring:], img[:, :ring], img[:, -ring:]]
    pixels = np.concatenate([s.reshape(-1, *img.shape[2:]) for s in strips])
    color = np.median(pixels, axis=0)
    return tuple(float(v) for v in np.atleast_1d(color))


def rotate_image(img: np.ndarray, angle: float) -> np.ndarray:
    """任意角度旋轉（逆時針為正），畫布自動放大以免裁掉內容，露出的角落以邊緣顏色補上。"""
    if abs(angle) < 1e-6:
        return img
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_w = int(round(h * sin + w * cos))
    new_h = int(round(h * cos + w * sin))
    matrix[0, 2] += new_w / 2 - w / 2
    matrix[1, 2] += new_h / 2 - h / 2
    return cv2.warpAffine(img, matrix, (new_w, new_h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=_edge_color(img))


def rotate_quarter(img: np.ndarray, degrees_clockwise: int) -> np.ndarray:
    """無損旋轉 90 度的倍數（順時針為正）。"""
    turns = (int(degrees_clockwise) // 90) % 4
    if int(degrees_clockwise) % 90 != 0:
        raise ValueError("只接受 90 的倍數；任意角度請用 rotate_image")
    if turns == 0:
        return img
    return np.ascontiguousarray(np.rot90(img, k=-turns))
