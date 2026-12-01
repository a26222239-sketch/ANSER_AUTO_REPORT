"""投影片母片解析。

「報告格式」= ``templates/<名稱>/`` 一個資料夾::

    templates/標準報告/
    ├── template.pptx     使用者提供的母片（原檔，不修改）
    ├── format.yaml       格式定義：語意化的投影片類型 → 版面配置與欄位（可手動調整）
    ├── catalog.json      自動產生：所有版面配置、版面配置區的位置與字級
    ├── CATALOG.md        自動產生：給人（與 Claude）看的版面目錄
    ├── layouts/          自動產生：每個版面配置的預覽圖（標出各版面配置區）
    └── samples/          自動產生：母片檔內既有投影片（範例頁）的預覽圖
"""

from __future__ import annotations

import io
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import yaml
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from .config import Config
from .imgio import sha256_file
from .job import JobError, slugify

PRESENTATION_CT = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
_ALT_MAIN_CTS = (
    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",    # .potx
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml",   # .ppsx
    "application/vnd.ms-powerpoint.template.macroEnabled.main+xml",                      # .potm
    "application/vnd.ms-powerpoint.slideshow.macroEnabled.main+xml",                     # .ppsm
)
_LEGACY_EXTS = {".ppt", ".pot", ".pps", ".odp", ".otp"}
TEMPLATE_EXTS = {".pptx", ".potx", ".ppsx", ".pptm", ".potm", ".ppsm"} | _LEGACY_EXTS

FOOTER_TYPES = {"DATE", "FOOTER", "SLIDE_NUMBER"}
EMU_PER_CM = 360000

# 版面配置區類型 → 格式定義裡的預設欄位名稱
_FIELD_NAMES = {
    "TITLE": "title", "CENTER_TITLE": "title", "VERTICAL_TITLE": "title",
    "SUBTITLE": "subtitle", "BODY": "body", "VERTICAL_BODY": "body",
    "OBJECT": "content", "VERTICAL_OBJECT": "content", "PICTURE": "picture",
    "TABLE": "table", "CHART": "chart", "MEDIA_CLIP": "media", "ORG_CHART": "diagram",
    "BITMAP": "picture", "SLIDE_IMAGE": "picture",
}
_IMAGE_TYPES = {"PICTURE", "BITMAP", "SLIDE_IMAGE"}


def open_presentation(path: str | Path) -> Any:
    """開啟簡報或範本檔。.potx/.ppsx 會在記憶體中改成簡報的內容類型；舊版 .ppt 先經 LibreOffice 轉檔。"""
    path = Path(path)
    if not path.is_file():
        raise JobError(f"找不到母片檔：{path}")
    ext = path.suffix.lower()
    if ext in _LEGACY_EXTS:
        from .render import soffice_convert

        with tempfile.TemporaryDirectory(prefix="anser_tpl_") as tmp:
            converted = soffice_convert(path, tmp, "pptx")
            return Presentation(io.BytesIO(converted.read_bytes()))
    data = path.read_bytes()
    try:
        return Presentation(io.BytesIO(data))
    except Exception as first_error:
        try:
            return Presentation(io.BytesIO(_as_presentation_package(data)))
        except Exception:
            raise JobError(f"無法開啟母片檔 {path.name}：{first_error}") from first_error


def _as_presentation_package(data: bytes) -> bytes:
    """把範本/放映檔的主要內容類型改成一般簡報，讓 python-pptx 可以開啟。"""
    source = zipfile.ZipFile(io.BytesIO(data))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = content.decode("utf-8")
                for alt in _ALT_MAIN_CTS:
                    text = text.replace(alt, PRESENTATION_CT)
                content = text.encode("utf-8")
            target.writestr(item, content)
    return buffer.getvalue()


# ---------------------------------------------------------------- 描述
def ph_type_name(placeholder: Any) -> str:
    try:
        ph_type = placeholder.placeholder_format.type
        return ph_type.name if ph_type is not None else "OBJECT"
    except Exception:
        return "OBJECT"


def _geometry(shape: Any) -> dict[str, int] | None:
    try:
        left, top, width, height = shape.left, shape.top, shape.width, shape.height
    except Exception:
        return None
    if None in (left, top, width, height):
        return None
    return {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}


def _cm(emu: int) -> float:
    return round(emu / EMU_PER_CM, 2)


def _text_of(shape: Any, limit: int = 80) -> str:
    try:
        if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            text = " / ".join(p.text for p in shape.text_frame.paragraphs if p.text.strip())
            return text[:limit]
    except Exception:
        pass
    return ""


def _sz_from(element: Any, level: int) -> float | None:
    """由某個含 lstStyle 的元素讀取指定層級的預設字級（pt）。"""
    if element is None:
        return None
    values = element.xpath(f"./p:txBody/a:lstStyle/a:lvl{level + 1}pPr/a:defRPr/@sz")
    return int(values[0]) / 100.0 if values else None


def _master_style_sz(master: Any, style: str, level: int) -> float | None:
    values = master._element.xpath(f"./p:txStyles/p:{style}/a:lvl{level + 1}pPr/a:defRPr/@sz")
    return int(values[0]) / 100.0 if values else None


def _style_for_type(type_name: str) -> str:
    if type_name in ("TITLE", "CENTER_TITLE", "VERTICAL_TITLE"):
        return "titleStyle"
    if type_name in FOOTER_TYPES:
        return "otherStyle"
    return "bodyStyle"


def layout_font_pt(layout_placeholder: Any, level: int = 0) -> float | None:
    """版面配置區的有效字級：版面配置 → 母片同類型配置區 → 母片文字樣式。"""
    type_name = ph_type_name(layout_placeholder)
    size = _sz_from(layout_placeholder._element, level)
    if size:
        return size
    master_ph = None
    try:
        master_ph = layout_placeholder._base_placeholder
    except Exception:
        master_ph = None
    if master_ph is not None:
        size = _sz_from(master_ph._element, level)
        if size:
            return size
    try:
        master = layout_placeholder.part.slide_layout.slide_master
    except Exception:
        return None
    return _master_style_sz(master, _style_for_type(type_name), level)


def _is_vertical(element: Any) -> bool:
    values = element.xpath("./p:txBody/a:bodyPr/@vert")
    return bool(values) and values[0] not in ("horz",)


def describe_placeholder(placeholder: Any, slide_w: int, slide_h: int) -> dict[str, Any]:
    fmt = placeholder.placeholder_format
    type_name = ph_type_name(placeholder)
    info: dict[str, Any] = {"idx": int(fmt.idx), "type": type_name, "name": placeholder.name}
    geometry = _geometry(placeholder)
    if geometry:
        info.update(geometry)
        info["cm"] = [_cm(geometry["left"]), _cm(geometry["top"]),
                      _cm(geometry["width"]), _cm(geometry["height"])]
        info["pct"] = [round(100 * geometry["left"] / slide_w, 1), round(100 * geometry["top"] / slide_h, 1),
                       round(100 * geometry["width"] / slide_w, 1), round(100 * geometry["height"] / slide_h, 1)]
    font = layout_font_pt(placeholder)
    if font:
        info["font_pt"] = font
    try:
        if _is_vertical(placeholder._element):
            info["vertical"] = True
    except Exception:
        pass
    prompt = _text_of(placeholder)
    if prompt:
        info["prompt"] = prompt
    return info


def describe_shape(shape: Any, slide_w: int, slide_h: int) -> dict[str, Any]:
    info: dict[str, Any] = {"name": shape.name}
    try:
        info["shape_type"] = shape.shape_type.name if shape.shape_type is not None else "AUTO_SHAPE"
    except Exception:
        info["shape_type"] = "UNKNOWN"
    if getattr(shape, "is_placeholder", False):
        info["placeholder"] = {"idx": int(shape.placeholder_format.idx), "type": ph_type_name(shape)}
    geometry = _geometry(shape)
    if geometry:
        info.update(geometry)
        info["pct"] = [round(100 * geometry["left"] / slide_w, 1), round(100 * geometry["top"] / slide_h, 1),
                       round(100 * geometry["width"] / slide_w, 1), round(100 * geometry["height"] / slide_h, 1)]
    text = _text_of(shape)
    if text:
        info["text"] = text
    if getattr(shape, "has_table", False) and shape.has_table:
        info["table"] = [len(shape.table.rows), len(shape.table.columns)]
    return info


def _theme_fonts(master: Any) -> dict[str, Any]:
    try:
        theme = master.part.part_related_by(RT.THEME)
        root = etree.fromstring(theme.blob)
    except Exception:
        return {}
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    fonts: dict[str, Any] = {}
    for key, tag in (("heading", "majorFont"), ("body", "minorFont")):
        node = root.find(f".//a:fontScheme/a:{tag}", ns)
        if node is None:
            continue
        entry: dict[str, str] = {}
        latin, east = node.find("a:latin", ns), node.find("a:ea", ns)
        if latin is not None and latin.get("typeface"):
            entry["latin"] = latin.get("typeface")
        if east is not None and east.get("typeface"):
            entry["east_asian"] = east.get("typeface")
        for font in node.findall("a:font", ns):
            if font.get("script") in ("Hant", "Hans", "Jpan"):
                entry[font.get("script")] = font.get("typeface")
        fonts[key] = entry
    return fonts


def _aspect(width: int, height: int) -> str:
    ratio = width / height
    for name, value in (("16:9", 16 / 9), ("4:3", 4 / 3), ("16:10", 1.6), ("A4 橫式", 297 / 210),
                        ("A4 直式", 210 / 297), ("3:4", 0.75), ("9:16", 9 / 16)):
        if abs(ratio - value) < 0.02:
            return name
    return f"{ratio:.2f}:1"


def inspect_template(path: str | Path) -> dict[str, Any]:
    """讀出母片的完整結構（版面配置、版面配置區、既有投影片、主題字型）。"""
    path = Path(path)
    prs = open_presentation(path)
    slide_w, slide_h = int(prs.slide_width), int(prs.slide_height)
    catalog: dict[str, Any] = {
        "file": path.name,
        "sha256": sha256_file(path),
        "slide_width": slide_w,
        "slide_height": slide_h,
        "slide_size_cm": [_cm(slide_w), _cm(slide_h)],
        "aspect": _aspect(slide_w, slide_h),
        "masters": [],
        "layouts": [],
        "slides": [],
    }
    layout_index = 0
    for master_index, master in enumerate(prs.slide_masters):
        names = []
        for layout in master.slide_layouts:
            placeholders = [describe_placeholder(ph, slide_w, slide_h) for ph in layout.placeholders]
            decorations = [describe_shape(s, slide_w, slide_h) for s in layout.shapes
                           if not getattr(s, "is_placeholder", False)]
            catalog["layouts"].append({
                "index": layout_index,
                "name": layout.name,
                "master": master_index,
                "placeholders": placeholders,
                "decorations": decorations,
            })
            names.append(layout.name)
            layout_index += 1
        catalog["masters"].append({
            "index": master_index,
            "name": master.name or "",
            "layouts": names,
            "fonts": _theme_fonts(master),
            "decorations": [describe_shape(s, slide_w, slide_h) for s in master.shapes
                            if not getattr(s, "is_placeholder", False)],
        })
    for number, slide in enumerate(prs.slides, start=1):
        catalog["slides"].append({
            "number": number,
            "layout": slide.slide_layout.name,
            "shapes": [describe_shape(s, slide_w, slide_h) for s in slide.shapes],
        })
    return catalog


# ---------------------------------------------------------------- 格式定義
def _field_key(type_name: str, used: dict[str, int]) -> str:
    base = _FIELD_NAMES.get(type_name, type_name.lower())
    used[base] = used.get(base, 0) + 1
    return base if used[base] == 1 else f"{base}{used[base]}"


def starter_format(name: str, catalog: dict[str, Any]) -> dict[str, Any]:
    """依母片自動產生格式定義的初稿：每個版面配置一種投影片類型，欄位依配置區類型命名。"""
    slide_types: dict[str, Any] = {}
    for layout in catalog["layouts"]:
        key = slugify(layout["name"]) or f"layout{layout['index']}"
        while key in slide_types:
            key += "_"
        used: dict[str, int] = {}
        fields: dict[str, Any] = {}
        for ph in layout["placeholders"]:
            if ph["type"] in FOOTER_TYPES:
                continue
            field: dict[str, Any] = {"placeholder": ph["idx"]}
            if ph["type"] in _IMAGE_TYPES:
                field["kind"] = "image"
            elif ph["type"] == "TABLE":
                field["kind"] = "table"
            fields[_field_key(ph["type"], used)] = field
        slide_types[key] = {"layout": layout["name"], "fields": fields}
    return {
        "name": name,
        "template": catalog["file"],
        "description": "（待補）這份報告格式的用途、頁面順序與撰寫規則。",
        "defaults": {"image_fit": "contain", "footers": "auto"},
        "slide_types": slide_types,
        "rules": [],
    }


class Format:
    """一種報告格式：母片 + 語意化的投影片類型定義。"""

    def __init__(self, directory: Path, data: dict[str, Any]):
        self.directory = directory
        self.data = data

    @property
    def name(self) -> str:
        return self.data.get("name") or self.directory.name

    @property
    def template_path(self) -> Path:
        return self.directory / self.data.get("template", "template.pptx")

    @property
    def slide_types(self) -> dict[str, Any]:
        return self.data.get("slide_types") or {}

    def default(self, key: str, fallback: Any = None) -> Any:
        return (self.data.get("defaults") or {}).get(key, fallback)

    @classmethod
    def load(cls, cfg: Config, name: str | None = None) -> "Format":
        name = name or cfg.get("default_format")
        if not name:
            available = list_formats(cfg)
            if len(available) == 1:
                name = available[0]
            elif not available:
                raise JobError("尚未匯入任何投影片母片。請先執行 `anser-report template import <母片檔>`。")
            else:
                raise JobError("有多個報告格式，請用 --format 指定，或在 anser.yaml 設定 default_format："
                               + "、".join(available))
        directory = cfg.templates_dir / name
        path = directory / "format.yaml"
        if not path.is_file():
            raise JobError(f"找不到報告格式 {name!r}（{path}）。可用的格式："
                           + ("、".join(list_formats(cfg)) or "（無）"))
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise JobError(f"報告格式定義的 YAML 語法有誤：{path}\n{exc}\n"
                           "（文字裡若有冒號加空白、井號等符號，請用引號把整段文字包起來）") from exc
        if not isinstance(data, dict):
            raise JobError(f"報告格式定義的最上層必須是對照表 (mapping)：{path}")
        return cls(directory, data)


def list_formats(cfg: Config) -> list[str]:
    if not cfg.templates_dir.is_dir():
        return []
    return sorted(p.name for p in cfg.templates_dir.iterdir() if (p / "format.yaml").is_file())


# ---------------------------------------------------------------- 預覽與目錄
_TYPE_COLORS = {
    "TITLE": (0xD9, 0x34, 0x2B), "CENTER_TITLE": (0xD9, 0x34, 0x2B), "SUBTITLE": (0xE0, 0x7B, 0x1A),
    "BODY": (0x1F, 0x6F, 0xD0), "OBJECT": (0x1F, 0x6F, 0xD0), "PICTURE": (0x1E, 0x9E, 0x4A),
    "TABLE": (0x8E, 0x44, 0xAD), "CHART": (0x8E, 0x44, 0xAD),
    "DATE": (0x7F, 0x8C, 0x8D), "FOOTER": (0x7F, 0x8C, 0x8D), "SLIDE_NUMBER": (0x7F, 0x8C, 0x8D),
}


def _set_alpha(shape: Any, alpha_pct: int) -> None:
    for clr in shape._element.xpath("./p:spPr/a:solidFill/a:srgbClr"):
        alpha = etree.SubElement(clr, qn("a:alpha"))
        alpha.set("val", str(alpha_pct * 1000))


def build_layout_preview(template: str | Path, out_pptx: str | Path) -> int:
    """產生「版面預覽簡報」：每個版面配置一頁，以半透明色塊標出各版面配置區的位置與編號。"""
    prs = open_presentation(template)
    existing = list(prs.slides._sldIdLst)
    count = 0
    for layout in [l for master in prs.slide_masters for l in master.slide_layouts]:
        slide = prs.slides.add_slide(layout)
        for shape in list(slide.placeholders):
            shape._element.getparent().remove(shape._element)
        for ph in layout.placeholders:
            geometry = _geometry(ph)
            if not geometry:
                continue
            type_name = ph_type_name(ph)
            color = _TYPE_COLORS.get(type_name, (0x55, 0x55, 0x55))
            box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(geometry["left"]), Emu(geometry["top"]),
                                         Emu(geometry["width"]), Emu(geometry["height"]))
            box.fill.solid()
            box.fill.fore_color.rgb = RGBColor(*color)
            _set_alpha(box, 22)
            box.line.color.rgb = RGBColor(*color)
            box.line.width = Pt(1.5)
            frame = box.text_frame
            frame.word_wrap = True
            frame.text = f"[{ph.placeholder_format.idx}] {type_name}  {ph.name}"
            for paragraph in frame.paragraphs:
                for run in paragraph.runs:
                    run.font.size = Pt(14)
                    run.font.bold = True
                    run.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
        count += 1
    for sld_id in existing:       # 移除母片檔內原有的投影片，只留版面預覽
        prs.part.drop_rel(sld_id.rId)
        prs.slides._sldIdLst.remove(sld_id)
    out_pptx = Path(out_pptx)
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))
    return count


def catalog_markdown(name: str, catalog: dict[str, Any]) -> str:
    lines = [f"# 版面目錄：{name}", "",
             "> 本檔由 `anser-report template import` 自動產生，請勿手動編輯；格式規則請寫在 `format.yaml`。", "",
             f"- 母片檔：`{catalog['file']}`（SHA-256 `{catalog['sha256'][:16]}…`）",
             f"- 投影片尺寸：{catalog['slide_size_cm'][0]} × {catalog['slide_size_cm'][1]} cm（{catalog['aspect']}）",
             f"- 版面配置：{len(catalog['layouts'])} 個；母片檔內既有投影片（範例頁）：{len(catalog['slides'])} 張"]
    for master in catalog["masters"]:
        fonts = master.get("fonts") or {}
        if fonts:
            parts = []
            for role, label in (("heading", "標題"), ("body", "內文")):
                entry = fonts.get(role) or {}
                if entry:
                    names = "、".join(f"{k}={v}" for k, v in entry.items())
                    parts.append(f"{label}：{names}")
            if parts:
                lines.append(f"- 主題字型（母片 {master['index'] + 1}）：" + "；".join(parts))
    lines += ["", "## 版面配置", ""]
    for layout in catalog["layouts"]:
        lines.append(f"### L{layout['index'] + 1:02d}　{layout['name']}")
        lines.append("")
        lines.append(f"預覽圖：`layouts/L{layout['index'] + 1:02d}.png`")
        lines.append("")
        if layout["placeholders"]:
            lines.append("| idx | 類型 | 名稱 | 位置 左,上 (cm) | 大小 寬×高 (cm) | 字級 | 提示文字 |")
            lines.append("|---:|---|---|---|---|---:|---|")
            for ph in layout["placeholders"]:
                cm = ph.get("cm")
                pos = f"{cm[0]}, {cm[1]}" if cm else "—"
                size = f"{cm[2]} × {cm[3]}" if cm else "—"
                font = f"{ph['font_pt']:g}" if ph.get("font_pt") else "—"
                prompt = (ph.get("prompt") or "").replace("|", "\\|")
                lines.append(f"| {ph['idx']} | {ph['type']} | {ph['name']} | {pos} | {size} | {font} | {prompt} |")
        else:
            lines.append("（沒有版面配置區）")
        if layout["decorations"]:
            names = "、".join(d["name"] for d in layout["decorations"][:8])
            lines.append("")
            lines.append(f"固定圖文（非配置區）：{names}")
        lines.append("")
    if catalog["slides"]:
        lines += ["## 母片檔內既有的投影片（範例頁）", ""]
        for slide in catalog["slides"]:
            lines.append(f"### S{slide['number']:02d}　版面配置：{slide['layout']}")
            lines.append("")
            lines.append(f"預覽圖：`samples/S{slide['number']:02d}.png`")
            lines.append("")
            lines.append("| 圖形名稱 | 類型 | 配置區 | 位置/大小 (%) | 文字 |")
            lines.append("|---|---|---|---|---|")
            for shape in slide["shapes"]:
                ph = shape.get("placeholder")
                ph_text = f"[{ph['idx']}] {ph['type']}" if ph else ""
                pct = shape.get("pct")
                pos = f"{pct[0]},{pct[1]} / {pct[2]}×{pct[3]}" if pct else "—"
                text = (shape.get("text") or "").replace("|", "\\|")
                lines.append(f"| {shape['name']} | {shape.get('shape_type', '')} | {ph_text} | {pos} | {text} |")
            lines.append("")
    return "\n".join(lines) + "\n"


def import_template(cfg: Config, source: str | Path, name: str | None = None,
                    render: bool = True, log: Any = print) -> Path:
    """匯入母片：複製到 templates/<名稱>/，產生版面目錄、預覽圖與格式定義初稿。"""
    source = Path(source)
    if not source.is_file():
        raise JobError(f"找不到母片檔：{source}")
    ext = source.suffix.lower()
    if ext not in TEMPLATE_EXTS:
        raise JobError(f"不支援的母片格式：{ext}（支援：{'、'.join(sorted(TEMPLATE_EXTS))}）")
    name = name or slugify(source.stem) or "template"
    if not re.match(r"^[\w\-.]+$", name, flags=re.UNICODE):
        raise JobError(f"格式名稱只能包含文字、數字、底線、連字號與句點：{name!r}")
    directory = cfg.templates_dir / name
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / ("template" + ext)
    if source.resolve() != target.resolve():
        for old in directory.glob("template.*"):
            old.unlink()
        shutil.copyfile(source, target)

    catalog = inspect_template(target)
    catalog["file"] = target.name
    (directory / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1),
                                            encoding="utf-8")
    (directory / "CATALOG.md").write_text(catalog_markdown(name, catalog), encoding="utf-8")
    log(f"母片：{target}")
    log(f"  投影片尺寸 {catalog['slide_size_cm'][0]} × {catalog['slide_size_cm'][1]} cm（{catalog['aspect']}），"
        f"{len(catalog['layouts'])} 個版面配置，{len(catalog['slides'])} 張範例頁")

    format_path = directory / "format.yaml"
    if format_path.is_file():
        data = yaml.safe_load(format_path.read_text(encoding="utf-8")) or {}
        if data.get("template") != target.name:
            data["template"] = target.name
            format_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                                   encoding="utf-8")
        log(f"  保留既有的格式定義：{format_path}")
    else:
        format_path.write_text(
            "# 報告格式定義（初稿由母片自動產生，請依實際格式調整）\n"
            "# slide_types：語意化的投影片類型 → 版面配置 (layout) 與欄位 (fields)\n"
            "# 欄位的 placeholder 為版面配置區的 idx（見 CATALOG.md）\n"
            + yaml.safe_dump(starter_format(name, catalog), allow_unicode=True, sort_keys=False),
            encoding="utf-8")
        log(f"  已產生格式定義初稿：{format_path}")

    if render:
        from .render import RenderError, render_pptx

        try:
            preview_dir = directory / "_preview"
            preview_dir.mkdir(exist_ok=True)
            deck = preview_dir / "layouts.pptx"
            build_layout_preview(target, deck)
            layouts_dir = directory / "layouts"
            if layouts_dir.is_dir():
                shutil.rmtree(layouts_dir)
            pngs = render_pptx(deck, preview_dir / "png", width=1280, prefix="L")
            layouts_dir.mkdir()
            for n, png in enumerate(pngs, start=1):
                shutil.move(str(png), layouts_dir / f"L{n:02d}.png")
            log(f"  版面預覽圖：{layouts_dir}/L01.png … L{len(pngs):02d}.png")
            samples_dir = directory / "samples"
            if samples_dir.is_dir():
                shutil.rmtree(samples_dir)
            if catalog["slides"]:
                pngs = render_pptx(target, preview_dir / "png", width=1280, prefix="S")
                samples_dir.mkdir()
                for n, png in enumerate(pngs, start=1):
                    shutil.move(str(png), samples_dir / f"S{n:02d}.png")
                log(f"  範例頁預覽圖：{samples_dir}/S01.png … S{len(pngs):02d}.png")
            shutil.rmtree(preview_dir, ignore_errors=True)
        except RenderError as exc:
            log(f"  ⚠ 無法產生預覽圖：{exc}")
    return directory
