"""報告產生器：依「報告規格 (spec)」把文字、切圖、表格套進母片，輸出 PPTX。

規格是一份 JSON/YAML，列出每張投影片要用哪個版面、每個欄位放什麼。投影片有三種寫法::

    {"type": "figure", "fields": {"title": "…", "picture": {"page": 1, "region": "F1"}}}
        ↑ 使用 format.yaml 定義的投影片類型與欄位名稱（建議）

    {"layout": "Title and Content", "placeholders": {"0": "標題", "1": ["重點一", "重點二"]}}
        ↑ 直接指定版面配置名稱與版面配置區（idx、名稱，或 title/body/picture 等別名）

    {"clone": 2, "replace": {"{{日期}}": "2026/11/30", "圖片 3": {"page": 2, "box": [..]}}}
        ↑ 複製母片檔內的第 2 張範例頁，再依標記文字或圖形名稱替換內容

欄位值：字串＝文字；陣列＝多段文字/條列；``{"page", "region"|"box"}``＝自動切圖；
``{"image": "路徑"}``＝既有圖檔；``{"table": [[…]]}``＝表格；``{"chart": {…}}``＝折線圖（:mod:`anser_report.charts`）。
"""

from __future__ import annotations

import copy
import io
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

import cv2
import yaml
from lxml import etree
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from .config import Config
from .crop import encode_best, make_crop
from .imgio import read_image
from .job import Job, JobError
from .template import (FOOTER_TYPES, Format, layout_font_pt, list_formats, open_presentation,
                       ph_type_name)

EMU_PER_INCH = 914400
EMU_PER_PT = 12700
EMU_PER_CM = 360000

_TITLE_TYPES = {"TITLE", "CENTER_TITLE", "VERTICAL_TITLE"}
_ALIASES = {
    "title": _TITLE_TYPES,
    "subtitle": {"SUBTITLE"},
    "body": {"BODY", "OBJECT", "VERTICAL_BODY", "VERTICAL_OBJECT"},
    "content": {"OBJECT", "BODY", "VERTICAL_OBJECT", "VERTICAL_BODY"},
    "text": {"BODY", "OBJECT"},
    "picture": {"PICTURE", "BITMAP"},
    "image": {"PICTURE", "BITMAP"},
    "table": {"TABLE"},
    "chart": {"CHART"},
}
_ALIGN = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT,
          "justify": PP_ALIGN.JUSTIFY}
_IMAGE_KEYS = {"image", "page", "path", "crop"}
_TEXT_KEYS = {"text", "paragraphs", "bullets"}
_R_ATTRS = [qn("r:embed"), qn("r:link"), qn("r:id"), qn("r:pict")]


class SpecError(JobError):
    """報告規格有誤。訊息會列出所有問題，方便一次修正。"""

    def __init__(self, problems: Sequence[str]):
        self.problems = list(problems)
        super().__init__("報告規格有 %d 個問題：\n" % len(self.problems)
                         + "\n".join(f"  - {p}" for p in self.problems))


@dataclass
class BuildResult:
    path: Path
    template: Path
    format: str | None
    slides: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- 小工具
def load_spec(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise JobError(f"找不到報告規格檔：{path}")
    text = path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text) if path.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise JobError(f"報告規格檔格式錯誤（{path.name}）：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("slides"), list):
        raise JobError(f"報告規格檔需要是物件，且包含 slides 陣列：{path.name}")
    return data


def parse_length(value: Any, total: int) -> int:
    """長度 → EMU。接受數字（EMU）、"2.5cm"、"1in"、"24pt"、"30%"（相對 ``total``）。"""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower()
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(cm|mm|in|pt|emu|%)?", text)
    if not m:
        raise ValueError(f"無法解析長度：{value!r}（範例：2.5cm、1in、24pt、30%）")
    number, unit = float(m.group(1)), m.group(2) or "emu"
    factor = {"cm": EMU_PER_CM, "mm": EMU_PER_CM / 10, "in": EMU_PER_INCH, "pt": EMU_PER_PT,
              "emu": 1, "%": total / 100.0}[unit]
    return int(round(number * factor))


def _char_em(ch: str) -> float:
    """字元寬度估計（以字級為 1）。"""
    if ch == "　":
        return 1.0
    if ch.isspace():
        return 0.3
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 1.0
    if ch.isupper() or ch.isdigit() or ch in "mwMW@%&":
        return 0.62
    return 0.5


def estimate_text_height(paragraphs: Sequence[dict[str, Any]], width_pt: float,
                         sizes: Callable[[int], float], scale: float = 1.0,
                         indent_pt: float = 0.0) -> float:
    """估計一組段落在指定寬度下排版後的總高度（pt）。只用於判斷是否需要縮小字級。"""
    total = 0.0
    for para in paragraphs:
        level = int(para.get("level", 0))
        size = float(para.get("font_size") or sizes(level)) * scale
        usable = max(size * 2, width_pt - indent_pt * (level + 1) if indent_pt else width_pt)
        lines = 0
        for piece in str(para.get("text", "")).split("\v"):
            line_width, count = 0.0, 1
            for ch in piece:
                advance = _char_em(ch) * size
                if line_width + advance > usable and line_width > 0:
                    count += 1
                    line_width = 0.0
                line_width += advance
            lines += count
        total += lines * size * 1.2 + size * 0.2
    return total


def _fit_box(image_w: int, image_h: int, left: int, top: int, width: int, height: int,
             align: str = "center") -> tuple[int, int, int, int]:
    """等比例縮放後完整放進方框（contain），依 align 對齊。"""
    scale = min(width / image_w, height / image_h)
    w, h = int(round(image_w * scale)), int(round(image_h * scale))
    x = left + (width - w) // 2
    y = top + (height - h) // 2
    if "left" in align:
        x = left
    elif "right" in align:
        x = left + width - w
    if "top" in align:
        y = top
    elif "bottom" in align:
        y = top + height - h
    return x, y, w, h


def _hex_color(value: str) -> RGBColor:
    text = str(value).strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        raise ValueError(f"顏色需為 #RRGGBB：{value!r}")
    return RGBColor.from_string(text.upper())


# ---------------------------------------------------------------- 內容分類
def classify(value: Any, kind_hint: str | None = None) -> tuple[str, Any]:
    """把欄位值分類為 ('empty'|'text'|'image'|'table'|'chart', 內容)。"""
    if value is None or value == "" or value == []:
        return "empty", None
    if isinstance(value, dict):
        if "chart" in value:
            return "chart", value
        if "table" in value or "rows" in value:
            return "table", value
        if _IMAGE_KEYS & set(value):
            return "image", value
        if _TEXT_KEYS & set(value):
            return "text", value
        raise ValueError(f"看不懂這個欄位值（需要 text / image / page+region / table / chart 等鍵）：{value!r}")
    if isinstance(value, (list, tuple)):
        if kind_hint == "table":
            return "table", {"table": list(value)}
        return "text", {"paragraphs": list(value)}
    if kind_hint == "image":
        return "image", {"image": str(value)}
    return "text", {"text": str(value)}


def normalize_paragraphs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """文字內容 → 段落清單 [{"text", "level", …}]。字串中的換行會拆成多段。"""
    raw: list[Any] = []
    if "bullets" in payload:
        raw = list(payload["bullets"])
    elif "paragraphs" in payload:
        raw = list(payload["paragraphs"])
    elif "text" in payload:
        text = payload["text"]
        raw = list(text) if isinstance(text, (list, tuple)) else [text]
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            base = dict(item)
            text = str(base.pop("text", ""))
        else:
            base, text = {}, "" if item is None else str(item)
        for line in text.replace("\r\n", "\n").split("\n"):
            entry = dict(base)
            entry["text"] = line
            entry["level"] = int(base.get("level", 0))
            out.append(entry)
    return out or [{"text": "", "level": 0}]


# ---------------------------------------------------------------- 建構器
class _Builder:
    def __init__(self, cfg: Config, spec: dict[str, Any], job: Job | None, fmt: Format | None,
                 template: Path, log: Callable[[str], None]):
        self.cfg, self.spec, self.job, self.fmt, self.template, self.log = cfg, spec, job, fmt, template, log
        self.prs = open_presentation(template)
        self.slide_w, self.slide_h = int(self.prs.slide_width), int(self.prs.slide_height)
        self.layouts = [layout for master in self.prs.slide_masters for layout in master.slide_layouts]
        self.samples = list(self.prs.slides)
        self.problems: list[str] = []
        self.warnings: list[str] = []
        self.records: list[dict[str, Any]] = []
        self.crop_cache: dict[int, Any] = {}
        self.where = ""
        self.current: dict[str, Any] = {}

    # ---- 設定值（規格 > 格式 > 專案設定）-------------------------------
    def option(self, key: str, default: Any = None) -> Any:
        if key in self.spec.get("options", {}):
            return self.spec["options"][key]
        if self.fmt is not None and self.fmt.default(key) is not None:
            return self.fmt.default(key)
        return self.cfg.get(f"build.{key}", default)

    def problem(self, message: str) -> None:
        self.problems.append(f"{self.where}：{message}" if self.where else message)

    def warn(self, message: str) -> None:
        self.warnings.append(f"{self.where}：{message}" if self.where else message)

    # ---- 查找 ---------------------------------------------------------
    def find_layout(self, ref: Any) -> Any | None:
        if isinstance(ref, int) or (isinstance(ref, str) and re.fullmatch(r"[#Ll]?\d+", ref.strip())):
            number = int(str(ref).strip().lstrip("#Ll"))      # 與版面目錄的 L01、L02… 相同，從 1 起算
            if 1 <= number <= len(self.layouts):
                return self.layouts[number - 1]
            self.problem(f"版面配置編號 {number} 超出範圍（1–{len(self.layouts)}）")
            return None
        name = str(ref).strip()
        for layout in self.layouts:
            if layout.name == name:
                return layout
        for layout in self.layouts:
            if layout.name.strip().lower() == name.lower():
                return layout
        names = "、".join(f"「{l.name}」" for l in self.layouts)
        self.problem(f"母片沒有名為「{name}」的版面配置。可用的版面配置：{names}")
        return None

    def find_placeholder(self, slide: Any, key: Any) -> Any | None:
        placeholders = list(slide.placeholders)
        text = str(key).strip()
        if isinstance(key, int) or re.fullmatch(r"\d+", text):
            for ph in placeholders:
                if ph.placeholder_format.idx == int(text):
                    return ph
        else:
            for ph in placeholders:
                if ph.name == text:
                    return ph
            for ph in placeholders:
                if ph.name.strip().lower() == text.lower():
                    return ph
            m = re.fullmatch(r"([a-z_]+?)(\d*)", text.lower())
            if m and m.group(1) in _ALIASES:
                wanted, nth = _ALIASES[m.group(1)], int(m.group(2) or 1)
                matches = [ph for ph in placeholders if ph_type_name(ph) in wanted]
                if 1 <= nth <= len(matches):
                    return matches[nth - 1]
        described = "、".join(f"[{ph.placeholder_format.idx}] {ph_type_name(ph)}「{ph.name}」"
                              for ph in placeholders) or "（此版面沒有可填的配置區）"
        self.problem(f"找不到版面配置區 {key!r}。這個版面可用的配置區：{described}")
        return None

    # ---- 圖片 ---------------------------------------------------------
    def resolve_image(self, payload: dict[str, Any]) -> Path | None:
        ref = payload.get("image", payload)
        if isinstance(ref, dict) and "path" in ref and "page" not in ref:
            ref = ref["path"]
        if isinstance(ref, dict):
            if "page" not in ref or not ("region" in ref or "box" in ref or "strip" in ref):
                self.problem(f"切圖需要 page 與 region（或 box、strip）：{ref!r}")
                return None
            if self.job is None:
                self.problem("規格使用了自動切圖 (page/region/box/strip)，但沒有對應的報告工作區")
                return None
            try:
                record = make_crop(self.job, self.cfg, int(ref["page"]), region=ref.get("region"),
                                   box_norm=ref.get("box"), name=ref.get("name"),
                                   snap=ref.get("snap", payload.get("snap")),
                                   pad=ref.get("pad", payload.get("pad")),
                                   enhance=ref.get("enhance", payload.get("enhance")),
                                   cache=self.crop_cache,
                                   strip=ref.get("strip"), part=ref.get("part"),
                                   flip=bool(ref.get("flip", False)), mirror=bool(ref.get("mirror", False)))
            except (JobError, ValueError) as exc:
                self.problem(str(exc))
                return None
            self.current["crops"].append(record["file"])
            return self.job.root / record["file"]
        path = Path(str(ref))
        candidates = [path] if path.is_absolute() else \
            [base / path for base in ([self.job.root] if self.job else []) + [self.cfg.root, Path.cwd()]]
        for candidate in candidates:
            if candidate.is_file():
                if self.job is not None:
                    try:
                        rel = self.job.rel(candidate)
                        if not rel.startswith(".."):
                            self.current["crops"].append(rel)
                    except ValueError:
                        pass
                return candidate
        self.problem(f"找不到圖片檔：{ref}")
        return None

    def _embed_stream(self, path: Path, placed_w: int, placed_h: int) -> tuple[io.BytesIO, int, int]:
        """讀圖並視需要縮小（依嵌入後的實際大小與解析度上限），回傳 (資料流, 寬, 高)。"""
        arr = read_image(path)
        h, w = arr.shape[:2]
        max_dpi = float(self.option("image_max_dpi", 220) or 0)
        if max_dpi > 0 and placed_w > 0:
            limit = max(placed_w / EMU_PER_INCH, placed_h / EMU_PER_INCH * w / max(h, 1)) * max_dpi
            if w > limit * 1.15 and limit >= 64:
                factor = limit / w
                arr = cv2.resize(arr, (max(1, int(round(w * factor))), max(1, int(round(h * factor)))),
                                 interpolation=cv2.INTER_AREA)
        data, _ = encode_best(arr)
        return io.BytesIO(data), w, h

    def place_image(self, slide: Any, payload: dict[str, Any], box: tuple[int, int, int, int],
                    placeholder: Any | None = None, defaults: dict[str, Any] | None = None) -> Any | None:
        path = self.resolve_image(payload)
        if path is None:
            return None
        defaults = defaults or {}
        fit = str(payload.get("fit", defaults.get("fit", self.option("image_fit", "contain")))).lower()
        align = str(payload.get("align", defaults.get("align", "center"))).lower()
        if fit not in ("contain", "cover", "stretch"):
            self.problem(f"圖片的 fit 需為 contain / cover / stretch：{fit!r}")
            return None
        left, top, width, height = box
        try:
            probe = read_image(path)
        except ValueError as exc:
            self.problem(str(exc))
            return None
        image_h, image_w = probe.shape[:2]
        if fit == "contain":
            x, y, w, h = _fit_box(image_w, image_h, left, top, width, height, align)
        else:
            x, y, w, h = left, top, width, height
            if fit == "stretch" and width > 0 and height > 0:
                ratio = (image_w / image_h) / (width / height)
                # 這一張圖自己的上限（"stretch_limit"）：指定要拉成一樣大的同類噴印（一吋的 X1 比 U2SmartONE 窄一半）
                limit = float(payload.get("stretch_limit", self.option("stretch_limit", 1.6)))
                if ratio > limit or ratio < 1 / limit:
                    self.warn(f"圖片 {path.name} 的長寬比（{image_w / image_h:.2f}）與指定尺寸"
                              f"（{width / height:.2f}）差很多，拉伸後會明顯變形；請確認切圖範圍或尺寸")
        stream, _, _ = self._embed_stream(path, w, h)

        is_picture_ph = placeholder is not None and hasattr(placeholder, "insert_picture")
        if is_picture_ph:
            picture = placeholder.insert_picture(stream)
            if fit != "cover":
                picture.crop_left = picture.crop_right = picture.crop_top = picture.crop_bottom = 0.0
                picture.left, picture.top, picture.width, picture.height = Emu(x), Emu(y), Emu(w), Emu(h)
            return picture
        if placeholder is not None:
            placeholder._element.getparent().remove(placeholder._element)
        picture = slide.shapes.add_picture(stream, Emu(x), Emu(y), Emu(w), Emu(h))
        if fit == "cover":
            box_ratio, image_ratio = width / height, image_w / image_h
            if image_ratio > box_ratio:
                crop = (1 - box_ratio / image_ratio) / 2
                picture.crop_left = picture.crop_right = crop
            else:
                crop = (1 - image_ratio / box_ratio) / 2
                picture.crop_top = picture.crop_bottom = crop
        return picture

    # ---- 文字 ---------------------------------------------------------
    def set_text(self, shape: Any, payload: dict[str, Any], defaults: dict[str, Any] | None = None,
                 layout_placeholder: Any | None = None, label: str = "") -> None:
        defaults = defaults or {}
        paragraphs = normalize_paragraphs(payload)
        frame = shape.text_frame

        def setting(key: str, fallback: Any = None) -> Any:
            return payload.get(key, defaults.get(key, fallback))

        explicit_size = setting("font_size")
        base_sizes: dict[int, float] = {}

        def size_for(level: int) -> float:
            if explicit_size:
                return float(explicit_size)
            if level not in base_sizes:
                found = layout_font_pt(layout_placeholder, level) if layout_placeholder is not None else None
                base_sizes[level] = float(found or 18.0)
            return base_sizes[level]

        # 是否需要縮小字級
        scale = 1.0
        fit_mode = str(setting("fit", self.option("text_fit", "shrink"))).lower()
        try:
            width, height = int(shape.width), int(shape.height)
        except Exception:
            width = height = 0
        if fit_mode == "shrink" and width > 0 and height > 0:
            vertical = bool(shape._element.xpath("./p:txBody/a:bodyPr/@vert")) or (
                layout_placeholder is not None
                and bool(layout_placeholder._element.xpath("./p:txBody/a:bodyPr/@vert")))
            if vertical:
                width, height = height, width
            inner_w = max(10.0, width / EMU_PER_PT - 14.4)
            inner_h = max(10.0, height / EMU_PER_PT - 7.2)
            type_name = ph_type_name(shape) if getattr(shape, "is_placeholder", False) else ""
            indent = 22.0 if type_name in ("BODY", "OBJECT") and len(paragraphs) > 1 else 0.0
            minimum = float(self.option("min_font_scale", 0.6))
            while scale > minimum and estimate_text_height(paragraphs, inner_w, size_for, scale,
                                                           indent) > inner_h:
                scale = round(scale - 0.05, 2)
            if estimate_text_height(paragraphs, inner_w, size_for, scale, indent) > inner_h * 1.05:
                self.warn(f"{label or shape.name} 的文字可能超出範圍（已縮到 {int(scale * 100)}%）；"
                          "請精簡文字或拆成多頁")

        frame.clear()
        for number, para in enumerate(paragraphs):
            paragraph = frame.paragraphs[0] if number == 0 else frame.add_paragraph()
            paragraph.text = para["text"]
            if para.get("level"):
                paragraph.level = min(8, int(para["level"]))
            align = para.get("align", setting("align"))
            if align:
                if str(align).lower() not in _ALIGN:
                    self.problem(f"align 需為 left / center / right / justify：{align!r}")
                else:
                    paragraph.alignment = _ALIGN[str(align).lower()]
            size = para.get("font_size") or (explicit_size if explicit_size else None)
            if scale < 1.0 or size:
                points = float(size or size_for(int(para.get("level", 0)))) * scale
                points = max(6.0, round(points * 2) / 2)
            else:
                points = None
            bold = para.get("bold", setting("bold"))
            italic = para.get("italic", setting("italic"))
            color = para.get("color", setting("color"))
            for run in paragraph.runs:
                if points:
                    run.font.size = Pt(points)
                if bold is not None:
                    run.font.bold = bool(bold)
                if italic is not None:
                    run.font.italic = bool(italic)
                if color:
                    try:
                        run.font.color.rgb = _hex_color(color)
                    except ValueError as exc:
                        self.problem(str(exc))

    # ---- 表格 ---------------------------------------------------------
    def _table_rows(self, payload: dict[str, Any]) -> list[list[str]] | None:
        table = payload.get("table", payload.get("rows"))
        rows = table.get("rows") if isinstance(table, dict) else table
        if isinstance(table, dict):
            for key, value in table.items():
                payload.setdefault(key, value)
        if not isinstance(rows, list) or not rows or not all(isinstance(r, (list, tuple)) for r in rows):
            self.problem(f"表格內容需為二維陣列：{rows!r}")
            return None
        columns = max(len(r) for r in rows)
        return [["" if c is None else str(c) for c in r] + [""] * (columns - len(r)) for r in rows]

    def place_table(self, slide: Any, payload: dict[str, Any], box: tuple[int, int, int, int],
                    placeholder: Any | None = None) -> Any | None:
        table = payload.get("table")
        style = payload.get("style", table.get("style") if isinstance(table, dict) else None)
        style = str(style or self.option("table_look", "designed")).lower()
        if style not in ("designed", "template"):
            self.problem(f"表格的 style 需為 designed（重新設計的樣式）或 template（母片內建樣式）：{style!r}")
            return None
        if style == "designed":
            from .tables import render_table

            if placeholder is not None:
                placeholder._element.getparent().remove(placeholder._element)
            return render_table(self, slide, payload, box, parse_length)
        rows = self._table_rows(payload)
        if rows is None:
            return None
        n_rows, n_cols = len(rows), len(rows[0])
        left, top, width, height = box
        if placeholder is not None and hasattr(placeholder, "insert_table"):
            frame = placeholder.insert_table(n_rows, n_cols)
        else:
            if placeholder is not None:
                placeholder._element.getparent().remove(placeholder._element)
            row_h = min(height // n_rows, int(0.45 * EMU_PER_INCH)) if payload.get("compact", True) \
                else height // n_rows
            frame = slide.shapes.add_table(n_rows, n_cols, Emu(left), Emu(top), Emu(width),
                                           Emu(row_h * n_rows))
        table = frame.table
        table.first_row = bool(payload.get("header", True))
        widths = payload.get("col_widths")
        if widths:
            if len(widths) != n_cols:
                self.problem(f"col_widths 需要 {n_cols} 個數字，收到 {len(widths)} 個")
            else:
                total = float(sum(widths))
                for column, share in zip(table.columns, widths):
                    column.width = Emu(int(width * share / total))
        size = payload.get("font_size")
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                cell = table.cell(r, c)
                cell.text = text
                if size:
                    for paragraph in cell.text_frame.paragraphs:
                        for run in paragraph.runs:
                            run.font.size = Pt(float(size))
        return frame

    def fill_existing_table(self, frame: Any, payload: dict[str, Any]) -> None:
        """把資料填進範例頁上既有的表格，列數不足時複製最後一列、過多時刪除。"""
        rows = self._table_rows(payload)
        if rows is None:
            return
        table = frame.table
        start = int(payload.get("start_row", 0))
        tbl = table._tbl
        needed = start + len(rows)
        while len(table.rows) < needed:
            source = tbl.tr_lst[-1]
            clone = copy.deepcopy(source)
            for ext in clone.findall(qn("a:extLst")):       # 內含唯一的列識別碼，複製後需拿掉
                clone.remove(ext)
            source.addnext(clone)
            frame.height = Emu(int(frame.height) + int(source.h))
        if payload.get("resize", True):
            while len(table.rows) > needed and len(table.rows) > 1:
                last = tbl.tr_lst[-1]
                frame.height = Emu(max(0, int(frame.height) - int(last.h)))
                tbl.remove(last)
        columns = len(table.columns)
        for r, row in enumerate(rows):
            if len(row) > columns:
                self.warn(f"表格只有 {columns} 欄，第 {r + 1} 列多出的 {len(row) - columns} 欄未填入")
            for c in range(columns):
                self._replace_frame_text(table.cell(start + r, c).text_frame, row[c] if c < len(row) else "")

    @staticmethod
    def _replace_frame_text(frame: Any, text: str) -> None:
        """換掉文字但保留第一個文字段的格式。"""
        lines = str(text).split("\n")
        paragraphs = list(frame.paragraphs)
        for extra in paragraphs[1:]:
            extra._p.getparent().remove(extra._p)
        first = paragraphs[0]
        runs = list(first.runs)
        if runs:
            runs[0].text = lines[0]
            for run in runs[1:]:
                run._r.getparent().remove(run._r)
        else:
            first.text = lines[0]
        for line in lines[1:]:
            clone = copy.deepcopy(first._p)
            first._p.getparent().append(clone)
            texts = clone.findall(".//" + qn("a:t"))
            if texts:
                texts[0].text = line
                for extra_t in texts[1:]:
                    extra_t.text = ""

    # ---- 一般投影片（版面配置 + 版面配置區）----------------------------
    def fill_placeholder(self, slide: Any, placeholder: Any, value: Any, options: dict[str, Any],
                         label: str) -> bool:
        """把內容放進一個版面配置區；回傳是否填入了內容。"""
        try:
            kind, payload = classify(value, options.get("kind"))
        except ValueError as exc:
            self.problem(f"{label}：{exc}")
            return False
        if kind == "empty":
            return False
        try:
            layout_ph = placeholder._base_placeholder
        except Exception:
            layout_ph = None
        try:
            box = (int(placeholder.left), int(placeholder.top), int(placeholder.width), int(placeholder.height))
        except TypeError:
            self.problem(f"{label}：母片沒有定義這個版面配置區的位置與大小")
            return False
        if kind == "text":
            if not getattr(placeholder, "has_text_frame", False):
                self.problem(f"{label} 是圖片/物件配置區，不能直接放文字")
                return False
            self.set_text(placeholder, payload, options, layout_ph, label)
        elif kind == "image":
            self.place_image(slide, payload, box, placeholder, options)
        elif kind == "table":
            self.place_table(slide, payload, box, placeholder)
        elif kind == "chart":
            self.place_chart(slide, payload, box, placeholder)
        return True

    def place_chart(self, slide: Any, payload: dict[str, Any], box: tuple[int, int, int, int],
                    placeholder: Any | None = None) -> Any | None:
        """折線圖（PowerPoint 原生的圖表）；畫法固定在 :mod:`anser_report.charts`。"""
        from .charts import describe, render_chart

        frame = render_chart(self, slide, payload, box)
        if frame is not None:
            if placeholder is not None:
                placeholder._element.getparent().remove(placeholder._element)
            self.current.setdefault("charts", []).append(describe(payload["chart"]))
        return frame

    def add_extras(self, slide: Any, extras: Sequence[dict[str, Any]]) -> None:
        for number, item in enumerate(extras, start=1):
            label = f"extras[{number}]"
            box_spec = item.get("box")
            try:
                if isinstance(box_spec, dict):
                    box = (parse_length(box_spec["left"], self.slide_w), parse_length(box_spec["top"], self.slide_h),
                           parse_length(box_spec["width"], self.slide_w), parse_length(box_spec["height"], self.slide_h))
                elif isinstance(box_spec, (list, tuple)) and len(box_spec) == 4:
                    box = (parse_length(box_spec[0], self.slide_w), parse_length(box_spec[1], self.slide_h),
                           parse_length(box_spec[2], self.slide_w), parse_length(box_spec[3], self.slide_h))
                else:
                    raise ValueError("需要 box：{left, top, width, height} 或 [left, top, width, height]")
                content = {k: v for k, v in item.items() if k != "box"}
                kind, payload = classify(content)
            except (ValueError, KeyError) as exc:
                self.problem(f"{label}：{exc}")
                continue
            if kind == "image":
                self.place_image(slide, payload, box)
            elif kind == "table":
                self.place_table(slide, payload, box)
            elif kind == "chart":
                self.place_chart(slide, payload, box)
            elif kind == "text":
                textbox = slide.shapes.add_textbox(Emu(box[0]), Emu(box[1]), Emu(box[2]), Emu(box[3]))
                textbox.text_frame.word_wrap = True
                self.set_text(textbox, payload, {"font_size": payload.get("font_size", 14)}, None, label)

    def clone_footers(self, slide: Any, layout: Any, types: set[str]) -> None:
        """把版面配置上的頁碼／頁尾／日期配置區帶到投影片上（python-pptx 新增投影片時不會自動帶入）。"""
        present = {ph_type_name(ph) for ph in slide.placeholders}
        tree = slide.shapes._spTree
        for ph in layout.placeholders:
            type_name = ph_type_name(ph)
            if type_name not in types or type_name in present:
                continue
            element = copy.deepcopy(ph._element)
            sp_pr = element.find(qn("p:spPr"))
            if sp_pr is not None:
                for child in list(sp_pr):
                    sp_pr.remove(child)
            c_nv_pr = element.find(".//" + qn("p:cNvPr"))
            if c_nv_pr is not None:
                c_nv_pr.set("id", str(slide.shapes._next_shape_id))
            text = None
            if type_name == "FOOTER":
                text = self.fixed_text("footer")
            elif type_name == "DATE":
                text = self.fixed_text("date")
            if text is not None:
                body = element.find(qn("p:txBody"))
                if body is not None:
                    for paragraph in body.findall(qn("a:p"))[1:]:
                        body.remove(paragraph)
                    first = body.find(qn("a:p"))
                    for child in list(first):
                        if child.tag != qn("a:pPr"):
                            first.remove(child)
                    run = first.makeelement(qn("a:r"), {})
                    t = run.makeelement(qn("a:t"), {})
                    t.text = text
                    run.append(t)
                    first.append(run)
            tree.insert_element_before(element, "p:extLst")

    def footer_types(self) -> set[str]:
        setting = self.option("footers", "auto")
        if setting in (False, "none", "false", "off"):
            types: set[str] = set()
        elif setting in (True, "all", "true", "on"):
            types = set(FOOTER_TYPES)
        else:
            types = set()
            flags = self.prs.slide_masters[0]._element.find(qn("p:hf"))
            if flags is not None:
                for attr, type_name in (("sldNum", "SLIDE_NUMBER"), ("ftr", "FOOTER"), ("dt", "DATE")):
                    if flags.get(attr, "1") not in ("0", "false"):
                        types.add(type_name)
            elif self.samples:
                for sample in self.samples:
                    types |= {ph_type_name(ph) for ph in sample.placeholders} & FOOTER_TYPES
            else:
                types = {"SLIDE_NUMBER"}
        if self.fixed_text("footer"):
            types.add("FOOTER")
        if self.fixed_text("date"):
            types.add("DATE")
        return types

    def fixed_text(self, key: str) -> str | None:
        """頁尾或日期的固定文字：規格有寫就用規格的，否則用報告格式的預設（defaults.footer／defaults.date）。"""
        value = self.spec.get(key)
        if value in (None, "") and self.fmt is not None:
            value = self.fmt.default(key)
        return str(value) if value not in (None, "") else None

    def build_layout_slide(self, slide_spec: dict[str, Any], footers: set[str]) -> None:
        fields: dict[str, tuple[Any, dict[str, Any]]] = {}     # 配置區鍵 → (值, 選項)
        if "type" in slide_spec:
            if self.fmt is None:
                self.problem("使用了 type，但沒有載入報告格式（請匯入母片或用 --format 指定）")
                return
            type_name = str(slide_spec["type"])
            definition = self.fmt.slide_types.get(type_name)
            if definition is None:
                self.problem(f"報告格式「{self.fmt.name}」沒有投影片類型 {type_name!r}。可用的類型："
                             + "、".join(self.fmt.slide_types))
                return
            layout_ref = definition.get("layout")
            defined = definition.get("fields") or {}
            given = slide_spec.get("fields") or {}
            for key in given:
                if key not in defined:
                    self.problem(f"投影片類型 {type_name!r} 沒有欄位 {key!r}。可用的欄位：" + "、".join(defined))
            for key, options in defined.items():
                options = dict(options or {})
                value = given.get(key, options.get("default"))
                if options.get("required") and classify_safe(value) == "empty":
                    self.problem(f"投影片類型 {type_name!r} 的必填欄位 {key!r} 沒有內容")
                fields[key] = (value, options)
            self.current["type"] = type_name
        else:
            layout_ref = slide_spec.get("layout")
        for key, value in (slide_spec.get("placeholders") or {}).items():
            fields[f"placeholder {key}"] = (value, {"placeholder": key})
        layout = self.find_layout(layout_ref) if layout_ref is not None else None
        if layout is None:
            if layout_ref is None:
                self.problem("投影片需要 type、layout 或 clone 其中之一")
            return
        self.current["layout"] = layout.name
        slide = self.prs.slides.add_slide(layout)
        # 先把所有欄位對應到版面配置區，再開始填：放圖片/表格可能會把配置區換掉，
        # 若邊填邊找，「content2」這類依序號的別名就會對不上。
        targets: list[tuple[str, Any, Any, dict[str, Any]]] = []
        claimed: dict[int, str] = {}
        for key, (value, options) in fields.items():
            if classify_safe(value) == "empty":
                continue
            placeholder = self.find_placeholder(slide, options.get("placeholder", key))
            if placeholder is None:
                continue
            idx = placeholder.placeholder_format.idx
            if idx in claimed:
                self.problem(f"欄位 {key!r} 與 {claimed[idx]!r} 指向同一個版面配置區 [{idx}]")
                continue
            claimed[idx] = key
            targets.append((key, placeholder, value, options))
        filled: set[int] = set()
        for key, placeholder, value, options in targets:
            idx = placeholder.placeholder_format.idx
            if self.fill_placeholder(slide, placeholder, value, options, f"欄位 {key!r}"):
                filled.add(idx)
        if self.option("remove_empty_placeholders", True):
            for placeholder in list(slide.placeholders):
                if placeholder.placeholder_format.idx not in filled \
                        and ph_type_name(placeholder) not in FOOTER_TYPES:
                    placeholder._element.getparent().remove(placeholder._element)
        self.add_extras(slide, slide_spec.get("extras") or [])
        self.clone_footers(slide, layout, footers)
        self.finish_slide(slide, slide_spec)

    # ---- 複製範例頁 ---------------------------------------------------
    def clone_slide(self, source: Any) -> Any:
        target = self.prs.slides.add_slide(source.slide_layout)
        tree = target.shapes._spTree
        for shape in list(target.shapes):
            shape._element.getparent().remove(shape._element)
        rid_map: dict[str, str] = {}
        for rel in source.part.rels.values():
            if rel.reltype in (RT.SLIDE_LAYOUT, RT.NOTES_SLIDE):
                continue
            if rel.is_external:
                rid_map[rel.rId] = target.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
            else:
                rid_map[rel.rId] = target.part.relate_to(rel.target_part, rel.reltype)
        shape_tags = {qn("p:sp"), qn("p:pic"), qn("p:graphicFrame"), qn("p:grpSp"), qn("p:cxnSp")}
        for element in source.shapes._spTree:
            if element.tag not in shape_tags:
                continue
            clone = copy.deepcopy(element)
            for node in clone.iter():
                for attr in _R_ATTRS:
                    value = node.get(attr)
                    if value is not None and value in rid_map:
                        node.set(attr, rid_map[value])
            tree.insert_element_before(clone, "p:extLst")
        background = source._element.cSld.find(qn("p:bg"))
        if background is not None:
            target._element.cSld.insert(0, copy.deepcopy(background))
        return target

    def _iter_shapes(self, shapes: Any):
        for shape in shapes:
            yield shape
            if hasattr(shape, "shapes"):                 # 群組：往下展開
                yield from self._iter_shapes(shape.shapes)

    def _text_frames(self, slide: Any):
        for shape in self._iter_shapes(slide.shapes):
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                yield shape, shape.text_frame
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        yield shape, cell.text_frame

    def _replace_marker(self, slide: Any, marker: str, text: str) -> int:
        hits = 0
        for _, frame in self._text_frames(slide):
            for paragraph in frame.paragraphs:
                runs = list(paragraph.runs)
                full = "".join(run.text for run in runs)
                if marker not in full:
                    continue
                hits += 1
                replaced = full.replace(marker, text)
                if runs:
                    runs[0].text = replaced
                    for run in runs[1:]:
                        run.text = ""
        return hits

    def _swap_for_image(self, slide: Any, shape: Any, payload: dict[str, Any]) -> None:
        box = (int(shape.left), int(shape.top), int(shape.width), int(shape.height))
        parent = shape._element.getparent()
        position = list(parent).index(shape._element)
        picture = self.place_image(slide, payload, box)
        if picture is None:
            return
        parent.remove(shape._element)
        picture._element.getparent().remove(picture._element)
        parent.insert(position, picture._element)

    def build_clone_slide(self, slide_spec: dict[str, Any]) -> None:
        try:
            number = int(slide_spec["clone"])
        except (TypeError, ValueError):
            self.problem(f"clone 需為範例頁的頁碼（1–{len(self.samples)}）：{slide_spec['clone']!r}")
            return
        if not 1 <= number <= len(self.samples):
            self.problem(f"母片檔內沒有第 {number} 張範例頁（共 {len(self.samples)} 張）")
            return
        slide = self.clone_slide(self.samples[number - 1])
        self.current["clone"] = number
        self.current["layout"] = slide.slide_layout.name
        for key, value in (slide_spec.get("replace") or {}).items():
            label = f"replace[{key!r}]"
            try:
                kind, payload = classify(value)
            except ValueError as exc:
                self.problem(f"{label}：{exc}")
                continue
            if key.startswith("{{") and key.endswith("}}"):
                if kind == "image":
                    targets = [s for s, f in self._text_frames(slide) if f.text.strip() == key]
                    if not targets:
                        self.problem(f"{label}：找不到整段文字就是 {key} 的圖形可換成圖片")
                    for shape in targets:
                        self._swap_for_image(slide, shape, payload)
                elif kind in ("text", "empty"):
                    text = "" if kind == "empty" else "\n".join(p["text"] for p in normalize_paragraphs(payload))
                    if not self._replace_marker(slide, key, text):
                        self.warn(f"{label}：範例頁上找不到這個標記")
                else:
                    self.problem(f"{label}：標記只能換成文字或圖片")
                continue
            matches = [s for s in self._iter_shapes(slide.shapes) if s.name == key]
            if not matches:
                names = "、".join(f"「{s.name}」" for s in self._iter_shapes(slide.shapes))
                self.problem(f"{label}：範例頁上沒有這個名稱的圖形。可用的圖形：{names}")
                continue
            shape = matches[0]
            if kind == "empty":
                shape._element.getparent().remove(shape._element)
            elif kind == "image":
                self._swap_for_image(slide, shape, payload)
            elif kind == "table":
                if getattr(shape, "has_table", False) and shape.has_table:
                    self.fill_existing_table(shape, payload)
                else:
                    self.problem(f"{label}：這個圖形不是表格")
            else:
                if not (getattr(shape, "has_text_frame", False) and shape.has_text_frame):
                    self.problem(f"{label}：這個圖形不能放文字")
                    continue
                text = "\n".join(p["text"] for p in normalize_paragraphs(payload))
                self._replace_frame_text(shape.text_frame, text)
        self.add_extras(slide, slide_spec.get("extras") or [])
        self.finish_slide(slide, slide_spec)

    # ---- 收尾 ---------------------------------------------------------
    def finish_slide(self, slide: Any, slide_spec: dict[str, Any]) -> None:
        notes: list[str] = []
        if slide_spec.get("notes"):
            notes.append(str(slide_spec["notes"]))
        if self.option("source_notes", True) and self.job is not None and self.current["crops"]:
            for file in self.current["crops"]:
                crop = self.job.find_crop(file)
                if crop:
                    region = f"，區塊 {crop['region']}" if crop.get("region") else ""
                    notes.append(f"來源：{crop.get('source_name', '')} 第 {crop.get('source_page', crop['page'])} 頁"
                                 f"{region}（千分座標 {crop['norm']}）")
        if notes:
            slide.notes_slide.notes_text_frame.text = "\n".join(notes)

    def delete_samples(self) -> None:
        """移除母片檔內原有的投影片，並清掉其他地方對它們的引用。

        只從投影片清單拿掉還不夠：檢視設定 (viewProps) 的大綱清單、自訂放映、章節清單若還指著
        這些投影片，它們就會以「不在簡報裡的投影片」殘留在檔案中，PowerPoint 開檔時可能要求修復。
        """
        prs_part = self.prs.part
        id_list = self.prs.slides._sldIdLst
        sample_parts = {id(s.part) for s in self.samples}
        targets = [sld_id for sld_id in id_list if id(prs_part.related_part(sld_id.rId)) in sample_parts]
        removed_rids = {sld_id.rId for sld_id in targets}
        removed_ids = {str(sld_id.id) for sld_id in targets}
        if not targets:
            return
        root = prs_part._element
        for element in list(root.iter()):
            if element.getparent() is None or element.getparent() is id_list:
                continue
            local = etree.QName(element).localname
            if local == "sld" and element.get(qn("r:id")) in removed_rids:        # 自訂放映
                element.getparent().remove(element)
            elif local == "sldId" and element.get("id") in removed_ids:            # 章節清單
                element.getparent().remove(element)
        for sld_id in targets:
            id_list.remove(sld_id)
            prs_part.drop_rel(sld_id.rId)

        for rel in list(prs_part.rels.values()):
            if rel.is_external or not rel.reltype.endswith("/viewProps"):
                continue
            part = rel.target_part
            stale = {r.rId for r in part.rels.values()
                     if not r.is_external and id(r.target_part) in sample_parts}
            if not stale:
                continue
            view = etree.fromstring(part.blob)
            for element in list(view.iter()):
                if element.get(qn("r:id")) in stale and element.getparent() is not None:
                    parent = element.getparent()
                    parent.remove(element)
                    if len(parent) == 0 and etree.QName(parent).localname == "sldLst":
                        parent.getparent().remove(parent)
            part._blob = etree.tostring(view, xml_declaration=True, encoding="UTF-8", standalone=True)
            for r_id in stale:
                part.rels.pop(r_id)

    def run(self, out: Path) -> BuildResult:
        slides = self.spec.get("slides") or []
        if not slides:
            raise SpecError(["slides 是空的：至少需要一張投影片"])
        footers = self.footer_types()
        for number, slide_spec in enumerate(slides, start=1):
            self.where = f"第 {number} 張投影片"
            self.current = {"number": number, "crops": []}
            if not isinstance(slide_spec, dict):
                self.problem("每張投影片需為物件")
                continue
            if "clone" in slide_spec:
                self.build_clone_slide(slide_spec)
            else:
                self.build_layout_slide(slide_spec, footers)
            self.records.append(self.current)
        self.where = ""
        if self.problems:
            raise SpecError(self.problems)
        if not self.spec.get("keep_template_slides", False):
            self.delete_samples()

        core = self.prs.core_properties
        metadata = self.spec.get("metadata") or {}
        title = self.spec.get("title") or metadata.get("title")
        if title:
            core.title = str(title)
        for key in ("author", "subject", "keywords", "category", "comments"):
            if metadata.get(key):
                setattr(core, key, str(metadata[key]))
        now = datetime.now()
        core.created = core.modified = now
        core.last_modified_by = "anser-report"
        if self.job is not None:
            # 報告編號寫進文件摘要（dc:identifier）：使用者之後上傳這份 PPT 要追加資料時，檔名改過也認得出是哪一份報告
            core.identifier = self.job.report_id

        out.parent.mkdir(parents=True, exist_ok=True)
        self.prs.save(str(out))
        for issue in verify_package(out):
            self.warnings.append(f"檔案結構檢查：{issue}")
        return BuildResult(path=out, template=self.template,
                           format=self.fmt.name if self.fmt else None,
                           slides=self.records, warnings=self.warnings)


def verify_package(path: str | Path) -> list[str]:
    """檢查產出的 PPTX 有沒有 PowerPoint 會挑剔的結構問題，回傳問題清單（沒有問題為空）。

    * 檔案裡有不在簡報投影片清單中的投影片
    * 同一張投影片上的圖形編號重複
    * 投影片引用了不存在的關聯（圖片、版面配置等）
    """
    import collections
    import zipfile

    ns_p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    issues: list[str] = []
    with zipfile.ZipFile(path) as package:
        names = set(package.namelist())
        slides = sorted(n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
        listed = set()
        rels = etree.fromstring(package.read("ppt/_rels/presentation.xml.rels"))
        for rel in rels:
            target = rel.get("Target", "")
            if rel.get("Type", "").endswith("/slide"):
                listed.add("ppt/" + target.lstrip("/").removeprefix("ppt/"))
        extra = [n for n in slides if n not in listed]
        if extra:
            issues.append("有 %d 張投影片不在簡報的投影片清單內：%s" % (len(extra), "、".join(Path(n).name for n in extra)))
        for name in slides:
            if name not in listed:
                continue
            root = etree.fromstring(package.read(name))
            ids = [e.get("id") for e in root.iter("{%s}cNvPr" % ns_p)]
            repeated = sorted(i for i, count in collections.Counter(ids).items() if count > 1)
            if repeated:
                issues.append(f"{Path(name).name} 的圖形編號重複：{', '.join(repeated)}")
            rels_name = name.replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            known = set()
            if rels_name in names:
                for rel in etree.fromstring(package.read(rels_name)):
                    known.add(rel.get("Id"))
                    target = rel.get("Target", "")
                    if rel.get("TargetMode") != "External" and target.startswith("../") \
                            and "ppt/" + target[3:] not in names:
                        issues.append(f"{Path(name).name} 引用了不存在的檔案：{target}")
            used = {value for element in root.iter() for key, value in element.attrib.items()
                    if key.startswith("{%s}" % ns_r)}
            missing = sorted(used - known)
            if missing:
                issues.append(f"{Path(name).name} 引用了不存在的關聯：{', '.join(missing)}")
    return issues


def classify_safe(value: Any) -> str:
    try:
        return classify(value)[0]
    except ValueError:
        return "invalid"


def build_report(cfg: Config, spec: dict[str, Any], job: Job | None = None,
                 format_name: str | None = None, template: str | Path | None = None,
                 out: str | Path | None = None, log: Callable[[str], None] = print) -> BuildResult:
    """依規格產生報告。母片來源的優先順序：參數 template > 規格的 template > 報告格式的母片。"""
    fmt: Format | None = None
    name = format_name or spec.get("format")
    if name or template is None and not spec.get("template"):
        if name or cfg.get("default_format") or list_formats(cfg):
            fmt = Format.load(cfg, name)
    template_path: Path | None = None
    if template:
        template_path = Path(template)
    elif spec.get("template"):
        raw = Path(str(spec["template"]))
        bases = [Path.cwd(), cfg.root] + ([job.root] if job else [])
        template_path = next((b / raw for b in bases if (b / raw).is_file()), raw)
    elif fmt is not None:
        template_path = fmt.template_path
    if template_path is None:
        raise JobError("沒有可用的母片：請先 `anser-report template import <母片檔>`，"
                       "或在規格中以 template 指定檔案。")
    if not template_path.is_file():
        raise JobError(f"找不到母片檔：{template_path}")
    if out is None:
        if job is None:
            raise JobError("沒有指定輸出檔路徑")
        out = job.output_path
    builder = _Builder(cfg, spec, job, fmt, template_path, log)
    result = builder.run(Path(out))
    if job is not None:
        job.data["build"] = {
            "output": job.rel(result.path) if result.path.is_relative_to(job.root) else str(result.path),
            "template": str(template_path),
            "format": result.format,
            "slides": result.slides,
            "warnings": result.warnings,
            "built_at": cfg.now().isoformat(timespec="seconds"),
        }
        job.save()
    return result
