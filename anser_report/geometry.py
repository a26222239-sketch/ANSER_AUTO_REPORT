"""座標與方框。

本專案有兩套座標：

* **像素座標**：頁面影像（work/pages/pNNN.png）上的實際像素，內部運算一律使用。
* **千分座標**：把頁面寬、高各自等分為 0–1000，與解析度無關。標記圖上的尺規、
  報告規格 (spec) 裡的 ``box``、以及視覺辨識階段回報的位置，一律使用千分座標。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

NORM = 1000


@dataclass(frozen=True)
class Box:
    """像素方框，x1/y1 為不含的邊界（與切片一致）。"""

    x0: int
    y0: int
    x1: int
    y1: int

    # ---- 基本性質 -------------------------------------------------
    @property
    def w(self) -> int:
        return max(0, self.x1 - self.x0)

    @property
    def h(self) -> int:
        return max(0, self.y1 - self.y0)

    @property
    def area(self) -> int:
        return self.w * self.h

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    def is_empty(self) -> bool:
        return self.w <= 0 or self.h <= 0

    def as_list(self) -> list[int]:
        return [int(self.x0), int(self.y0), int(self.x1), int(self.y1)]

    # ---- 建構 -----------------------------------------------------
    @classmethod
    def from_list(cls, v: Sequence[float]) -> "Box":
        if len(v) != 4:
            raise ValueError(f"方框需要 4 個數字 [x0, y0, x1, y1]，收到：{v!r}")
        x0, y0, x1, y1 = (float(t) for t in v)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        return cls(int(math.floor(x0)), int(math.floor(y0)), int(math.ceil(x1)), int(math.ceil(y1)))

    @classmethod
    def from_xywh(cls, x: float, y: float, w: float, h: float) -> "Box":
        return cls.from_list([x, y, x + w, y + h])

    @classmethod
    def from_norm(cls, v: Sequence[float], width: int, height: int) -> "Box":
        """千分座標 [x0, y0, x1, y1] → 像素方框（已裁到頁面內）。"""
        if len(v) != 4:
            raise ValueError(f"千分座標需要 4 個數字 [x0, y0, x1, y1]，收到：{v!r}")
        x0, y0, x1, y1 = (float(t) for t in v)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        box = cls(
            int(math.floor(x0 * width / NORM)),
            int(math.floor(y0 * height / NORM)),
            int(math.ceil(x1 * width / NORM)),
            int(math.ceil(y1 * height / NORM)),
        )
        return box.clip(width, height)

    def to_norm(self, width: int, height: int) -> list[int]:
        """像素方框 → 千分座標（四捨五入為整數）。"""
        return [
            int(round(self.x0 * NORM / width)),
            int(round(self.y0 * NORM / height)),
            int(round(self.x1 * NORM / width)),
            int(round(self.y1 * NORM / height)),
        ]

    # ---- 運算 -----------------------------------------------------
    def clip(self, width: int, height: int) -> "Box":
        return Box(
            min(max(self.x0, 0), width),
            min(max(self.y0, 0), height),
            min(max(self.x1, 0), width),
            min(max(self.y1, 0), height),
        )

    def expand(self, dx: int, dy: int | None = None) -> "Box":
        dy = dx if dy is None else dy
        return Box(self.x0 - dx, self.y0 - dy, self.x1 + dx, self.y1 + dy)

    def scale(self, f: float) -> "Box":
        return Box(
            int(math.floor(self.x0 * f)),
            int(math.floor(self.y0 * f)),
            int(math.ceil(self.x1 * f)),
            int(math.ceil(self.y1 * f)),
        )

    def intersect(self, o: "Box") -> "Box":
        return Box(max(self.x0, o.x0), max(self.y0, o.y0), min(self.x1, o.x1), min(self.y1, o.y1))

    def union(self, o: "Box") -> "Box":
        return Box(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    def inter_area(self, o: "Box") -> int:
        return self.intersect(o).area

    def iou(self, o: "Box") -> float:
        inter = self.inter_area(o)
        if inter <= 0:
            return 0.0
        return inter / float(self.area + o.area - inter)

    def coverage_by(self, o: "Box") -> float:
        """本方框有多少比例落在 ``o`` 之內。"""
        return self.inter_area(o) / float(self.area) if self.area else 0.0

    def contains(self, o: "Box", tol: int = 0) -> bool:
        return (
            o.x0 >= self.x0 - tol
            and o.y0 >= self.y0 - tol
            and o.x1 <= self.x1 + tol
            and o.y1 <= self.y1 + tol
        )

    def gap(self, o: "Box") -> tuple[int, int]:
        """兩方框在 x、y 方向的間距（重疊時為 0）。"""
        dx = max(0, max(self.x0, o.x0) - min(self.x1, o.x1))
        dy = max(0, max(self.y0, o.y0) - min(self.y1, o.y1))
        return dx, dy


def union_all(boxes: Iterable[Box]) -> Box | None:
    out: Box | None = None
    for b in boxes:
        out = b if out is None else out.union(b)
    return out


def parse_box_arg(text: str) -> list[float]:
    """解析指令列的方框參數，例如 ``120,340,560,780``（也接受空白或分號分隔）。"""
    parts = [p for p in text.replace(";", ",").replace(" ", ",").split(",") if p != ""]
    if len(parts) != 4:
        raise ValueError(f"方框需要 4 個數字 x0,y0,x1,y1，收到：{text!r}")
    return [float(p) for p in parts]
