"""對照分析（拆解做好的簡報、找出圖片取自掃描頁的哪個位置）的測試。"""

from __future__ import annotations

import io
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Cm, Pt

from anser_report.builder import build_report
from anser_report.cli import main
from anser_report.geometry import Box
from anser_report.imgio import to_rgb
from anser_report.ingest import ingest
from anser_report.job import Job, JobError
from anser_report.overlay import get_font
from anser_report.pipeline import analyze_page
from anser_report.samples import make_photo
from anser_report.study import SourceFinder, deck_markdown, read_deck, study_deck
from conftest import needs_soffice


def page_crop(job, page, norm, scale=1.0, rotate=0, jpeg=None) -> Image.Image:
    """從報告工作區的頁面剪下一塊，模擬使用者貼進簡報前做的縮放、旋轉、壓縮。"""
    width, height = job.page_size(page)
    box = Box.from_norm(norm, width, height)
    image = Image.fromarray(to_rgb(job.load_page(page))[box.y0:box.y1, box.x0:box.x1])
    if scale != 1.0:
        image = image.resize((int(image.width * scale), int(image.height * scale)), Image.LANCZOS)
    if rotate:
        image = image.rotate(rotate, expand=True)
    if jpeg:
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=jpeg)
        image = Image.open(io.BytesIO(buffer.getvalue()))
    return image


def as_stream(image: Image.Image, fmt: str = "PNG") -> io.BytesIO:
    buffer = io.BytesIO()
    image.save(buffer, fmt)
    buffer.seek(0)
    return buffer


def unrelated_picture(seed: int = 0, size=(400, 300)) -> Image.Image:
    """和掃描頁完全無關的圖：隨機的色塊與圓。"""
    rng = np.random.default_rng(seed)
    image = Image.new("RGB", size, (235, 238, 240))
    draw = ImageDraw.Draw(image)
    for _ in range(40):
        x, y = int(rng.integers(0, size[0])), int(rng.integers(0, size[1]))
        w, h = int(rng.integers(12, 90)), int(rng.integers(12, 90))
        color = tuple(int(v) for v in rng.integers(0, 255, size=3))
        (draw.ellipse if rng.random() < 0.5 else draw.rectangle)([x, y, x + w, y + h], fill=color)
    return image


def region_of(job, page, kind=None, type_=None):
    return next(r for r in job.regions(page)
                if (kind is None or r["kind"] == kind) and (type_ is None or r["type"] == type_))


def shapes_of(deck, number, kind):
    return [s for s in deck["slides"][number - 1]["shapes"] if s["kind"] == kind]


def iou(a, b) -> float:
    return Box.from_list(a).iou(Box.from_list(b))


# ---------------------------------------------------------------- 拆解簡報
@pytest.fixture()
def finished_deck(tmp_path):
    """手工做的「成品簡報」：條列與重點標示、合併與上色的表格、群組裡的圖片、標註紅框、圖表、備忘稿。"""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])            # 標題及內容
    slide.shapes.title.text = "附著力測試"
    frame = slide.placeholders[1].text_frame
    frame.text = "百格測試 5B"
    paragraph = frame.add_paragraph()
    paragraph.add_run().text = "判定："
    verdict = paragraph.add_run()
    verdict.text = "NG"
    verdict.font.bold = True
    verdict.font.size = Pt(28)
    verdict.font.color.rgb = RGBColor(0xFF, 0x00, 0x00)
    sub = frame.add_paragraph()
    sub.text = "重測一次"
    sub.level = 1
    mark = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Cm(2), Cm(12), Cm(4), Cm(2))
    mark.name = "標註框"
    mark.fill.background()
    mark.line.color.rgb = RGBColor(0xFF, 0x00, 0x00)
    mark.line.width = Pt(2.25)
    photo = slide.shapes.add_picture(as_stream(unrelated_picture(7)), Cm(10), Cm(8), width=Cm(8))
    caption = slide.shapes.add_textbox(Cm(10), Cm(14.2), Cm(8), Cm(1))
    caption.text_frame.text = "圖 1 測試後外觀"
    slide.shapes.add_group_shape([photo, caption])
    slide.notes_slide.notes_text_frame.text = "等級依 ASTM D3359"

    slide = prs.slides.add_slide(prs.slide_layouts[5])            # 只有標題
    slide.shapes.title.text = "結果比較"
    table = slide.shapes.add_table(4, 3, Cm(1), Cm(4), Cm(20), Cm(5)).table
    for r, row in enumerate([["項目", "墨水 A", "墨水 B"], ["乾燥時間 (s)", "3", "5"],
                             ["附著力", "5B", "3B"], ["結論", "建議採用墨水 A", ""]]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    table.cell(3, 1).merge(table.cell(3, 2))
    table.columns[0].width = Cm(10)
    bad = table.cell(2, 2)
    bad.fill.solid()
    bad.fill.fore_color.rgb = RGBColor(0xFF, 0xC7, 0xCE)
    bad.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(0x9C, 0x00, 0x06)
    data = CategoryChartData()
    data.categories = ["1 天", "7 天"]
    data.add_series("墨水 A", (5, 4))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Cm(1), Cm(10), Cm(12), Cm(7), data)
    path = tmp_path / "成品.pptx"
    prs.save(str(path))
    return path


def test_read_deck_text_and_shapes(finished_deck, tmp_path):
    deck = read_deck(finished_deck, tmp_path / "media")
    assert deck["aspect"] == "4:3" and len(deck["slides"]) == 2
    first = deck["slides"][0]
    assert first["title"] == "附著力測試" and first["notes"] == "等級依 ASTM D3359"

    body = next(s for s in first["shapes"] if s.get("placeholder", {}).get("idx") == 1)
    plain, verdict, sub = body["paragraphs"]
    assert plain == {"text": "百格測試 5B"}
    assert verdict["text"] == "判定：NG" and "bold" not in verdict           # 整段以字數多的樣式為準
    assert verdict["runs"][1] == {"text": "NG", "bold": True, "size": 28.0, "color": "#FF0000"}
    assert sub["text"] == "重測一次" and sub["level"] == 1

    mark = next(s for s in first["shapes"] if s["name"] == "標註框")
    assert mark["kind"] == "shape" and mark["auto_shape"] == "RECTANGLE"
    assert mark["fill"] == "無填滿" and mark["line"] == "#FF0000" and mark["line_pt"] == 2.25

    # 群組裡的圖片與文字：位置換算回投影片座標
    picture = shapes_of(deck, 1, "picture")[0]
    assert picture["in_group"] and picture["label"] == "P1"
    left, top, width, height = picture["box_pct"]
    assert left == pytest.approx(100 * 10 / 25.4, abs=0.2) and width == pytest.approx(100 * 8 / 25.4, abs=0.2)
    assert top == pytest.approx(100 * 8 / 19.05, abs=0.2)
    info = picture["picture"]
    assert info["source_px"] == [400, 300] and info["shown_px"] == [400, 300] and "stretch" not in info
    assert info["dpi"] == pytest.approx(400 / (8 / 2.54), abs=1)
    assert Image.open(tmp_path / "media" / info["file"]).size == (400, 300)
    assert any(s["kind"] == "text" and s.get("in_group") and s["paragraphs"][0]["text"] == "圖 1 測試後外觀"
               for s in first["shapes"])


def test_read_deck_table_and_chart(finished_deck):
    deck = read_deck(finished_deck)
    table = shapes_of(deck, 2, "table")[0]["table"]
    assert (table["rows"], table["cols"]) == (4, 3) and table["header_row"]
    assert table["col_widths_pct"][0] == pytest.approx(42.9, abs=0.2)        # 10 cm ÷ (10 + 6.67 × 2)
    cells = table["cells"]
    assert [c["text"] for c in cells[2]] == ["附著力", "5B", "3B"]
    assert cells[2][2]["fill"] == "#FFC7CE" and cells[2][2]["color"] == "#9C0006"
    assert cells[3][1]["span"] == [1, 2] and cells[3][2].get("spanned")
    chart = shapes_of(deck, 2, "chart")[0]["chart"]
    assert chart["type"] == "COLUMN_CLUSTERED" and chart["categories"] == ["1 天", "7 天"]
    assert chart["series"] == [{"name": "墨水 A", "values": [5.0, 4.0]}]

    text = deck_markdown(deck)
    assert "判定：NG〔28pt、粗體、#FF0000〕" in text
    assert "**特別標示的儲存格**：第 3 列第 3 欄「3B」：底色 #FFC7CE、字色 #9C0006" in text
    assert "合併儲存格：第 4 列第 2 欄跨 1 列 × 2 欄" in text
    assert "| 結論 | 建議採用墨水 A | 〃 |" in text
    assert "外框 #FF0000 2.25pt" in text and "備忘稿：等級依 ASTM D3359" in text


def test_read_deck_reports_recrop_and_empty_placeholder(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "裁切"
    picture = slide.shapes.add_picture(as_stream(make_photo(400, 200, seed=3)), Cm(2), Cm(6), Cm(6), Cm(6))
    picture.crop_left, picture.crop_bottom = 0.25, 0.5
    path = tmp_path / "裁切.pptx"
    prs.save(str(path))
    deck = read_deck(path, tmp_path / "media")
    info = shapes_of(deck, 1, "picture")[0]["picture"]
    assert info["crop"] == [0.25, 0.0, 0.0, 0.5] and info["shown_px"] == [300, 100]
    assert info["stretch"] == pytest.approx(1 / 3, abs=0.01)                 # 3:1 的畫面被放進正方形
    assert Image.open(tmp_path / "media" / info["file"]).size == (300, 100)
    assert [s["kind"] for s in deck["slides"][0]["shapes"] if s.get("placeholder", {}).get("idx") == 1] == ["empty"]
    text = deck_markdown(deck)
    assert "在簡報內再裁切 左25.0% 上0.0% 右0.0% 下50.0%" in text and "空的版面配置區" in text


def test_read_deck_rejects_non_presentation(tmp_path):
    bad = tmp_path / "不是簡報.pptx"
    bad.write_text("not a zip", encoding="utf-8")
    with pytest.raises(JobError, match="簡報檔"):
        read_deck(bad)


# ---------------------------------------------------------------- 找出圖片來源
def test_locate_resized_rotated_and_compressed(project):
    _, job = project
    finder = SourceFinder(job)
    photo = region_of(job, 1, kind="photo")
    table = region_of(job, 1, type_="table")

    found = finder.locate(np.asarray(page_crop(job, 1, photo["norm"], scale=0.5, jpeg=75)))
    assert found["page"] == 1 and iou(found["bbox"], photo["bbox"]) > 0.9
    assert found["similarity"] > 0.85 and found["confidence"] == "高"
    assert found["region"]["id"] == photo["id"] and found["region"]["relation"] == "相同"
    assert found["page_px_per_picture_px"] == pytest.approx(2.0, abs=0.1) and abs(found["rotation"]) < 1

    found = finder.locate(np.asarray(page_crop(job, 1, table["norm"], scale=1.5, rotate=90)))
    assert found["page"] == 1 and iou(found["bbox"], table["bbox"]) > 0.9
    assert abs(abs(found["rotation"]) - 90) < 1 and found["region"]["id"] == table["id"]
    # 候選區塊已經貼齊內容，四邊留白應該很小
    assert all(abs(m) <= 8 for m in found["margins"])


def test_locate_partial_crop_and_margins(project):
    _, job = project
    finder = SourceFinder(job)
    table = region_of(job, 1, type_="table")
    x0, y0, x1, y1 = table["norm"]
    wanted = [x0 - 20, y0, (x0 + x1) // 2, y1]                # 只剪表格的左半邊，左側多帶一段空白
    found = finder.locate(np.asarray(page_crop(job, 1, wanted)))
    assert found["page"] == 1 and iou(found["norm"], wanted) > 0.9
    assert found["region"]["id"] == table["id"] and found["region"]["relation"] == "部分重疊"
    left, top, _, bottom = found["margins"]
    assert left >= 12 and abs(top) <= 8 and abs(bottom) <= 8  # 左邊留了空白，上下貼著表格


def test_locate_picture_with_drawn_annotations(project):
    """截圖上直接畫了紅框、箭頭、螢光標記：仍要找到來源，而且相似度不被標註拉低。"""
    _, job = project
    chart = next(r for r in job.regions(1) if r["type"] == "figure" and r["kind"] != "photo")
    picture = page_crop(job, 1, chart["norm"], scale=0.8).convert("RGB")
    draw = ImageDraw.Draw(picture)
    w, h = picture.size
    draw.rectangle([w * 0.1, h * 0.2, w * 0.45, h * 0.7], outline=(255, 0, 0), width=5)
    draw.ellipse([w * 0.6, h * 0.3, w * 0.85, h * 0.75], outline=(255, 0, 0), width=5)
    draw.line([w * 0.5, h * 0.9, w * 0.3, h * 0.6], fill=(255, 0, 0), width=5)
    draw.rectangle([w * 0.7, h * 0.02, w * 0.98, h * 0.12], fill=(255, 255, 0))
    found = SourceFinder(job).locate(np.asarray(picture))
    assert found["page"] == 1 and iou(found["bbox"], chart["bbox"]) > 0.9
    assert found["similarity"] >= 0.85 and found["confidence"] == "高"


def test_locate_unrelated_picture_returns_none(project):
    _, job = project
    finder = SourceFinder(job)
    noise = (np.random.default_rng(5).random((300, 400)) * 255).astype(np.uint8)
    assert finder.locate(noise) is None
    assert finder.locate(np.full((200, 300), 255, np.uint8)) is None          # 空白圖
    assert finder.locate(np.asarray(unrelated_picture(3))) is None
    assert finder.locate(np.zeros((10, 300), np.uint8)) is None               # 太小，無從比對


def test_locate_similar_but_different_picture_is_not_confident(project):
    """內容相似但不是同一張圖（同樣的景物、不同的配色與位置）：不可以給「高」把握度。"""
    _, job = project
    found = SourceFinder(job).locate(np.asarray(make_photo(500, 360, seed=99)))
    assert found is None or found["confidence"] != "高"


def _pattern(text: str, seed: int) -> Image.Image:
    """一段印字圖樣（文字＋條碼）；``seed`` 決定雜訊，模擬同一圖樣每次列印的些微差異。"""
    image = Image.new("L", (520, 150), 255)
    draw = ImageDraw.Draw(image)
    draw.text((12, 8), text, fill=20, font=get_font(40))
    rng = np.random.default_rng(1)                                # 條碼每一份都相同
    x = 14
    for width in rng.integers(2, 7, size=60):
        draw.rectangle([x, 70, x + int(width) - 1, 138], fill=20)
        x += int(width) + int(rng.integers(2, 6))
    arr = np.asarray(image).astype(np.float32)
    noise = np.random.default_rng(seed).normal(0, 14, arr.shape)
    return Image.fromarray(np.clip(arr + noise, 0, 255).astype(np.uint8))


def test_locate_repeated_pattern_picks_the_right_instance(cfg, tmp_path):
    """表單上同一段測試圖樣印了很多次：要找到真正被剪下來的那一份，並提示還有相似的位置。"""
    page = Image.new("L", (1654, 2339), 250)
    positions = [(150 + 760 * col, 220 + 300 * row) for row in range(6) for col in range(2)]
    for n, (x, y) in enumerate(positions):
        page.paste(_pattern("LOT 2026A  EXP 12/31", seed=100 + n), (x, y))
    source = tmp_path / "重複圖樣.png"
    page.save(source, dpi=(200, 200))
    job = Job.create(cfg, title="重複圖樣", report_id="R900")
    for index in ingest(job, cfg, [source], deskew=False, log=lambda _: None):
        analyze_page(job, cfg, index)
    job.save()

    x, y = positions[7]
    width, height = job.page_size(1)
    wanted = Box(x, y, x + 520, y + 150)
    picture = Image.fromarray(to_rgb(job.load_page(1))[wanted.y0:wanted.y1, wanted.x0:wanted.x1])
    picture = picture.resize((390, 112), Image.LANCZOS)
    found = SourceFinder(job).locate(np.asarray(picture))
    assert found is not None and found["page"] == 1
    assert iou(found["bbox"], wanted.as_list()) > 0.85, (found["norm"], wanted.to_norm(width, height))
    assert found["similarity"] > 0.95 and found["confidence"] == "高"
    assert found["also_count"] == 11, "其他十一份相同的圖樣應該列為相似位置"
    assert all(0.6 <= a["similarity"] <= found["similarity"] for a in found["also"])
    others = [Box.from_norm(a["norm"], width, height) for a in found["also"]]
    assert all(any(o.iou(Box(px, py, px + 520, py + 150)) > 0.7 for px, py in positions) for o in others)


# ---------------------------------------------------------------- 整體流程
def test_study_deck_matches_report_crops(project):
    """用機器人自己做的報告驗證：每張圖找回來的位置要和當初切圖的位置一致。"""
    cfg, job = project
    photo, table = region_of(job, 1, kind="photo"), region_of(job, 1, type_="table")
    spec = {"title": "對照", "slides": [
        {"layout": "圖片與說明", "placeholders": {"title": "照片", "picture": {"page": 1, "region": photo["id"]},
                                                  "body": "說明"}},
        {"layout": "只有標題", "placeholders": {"title": "表格"},
         "extras": [{"image": {"page": 1, "region": table["id"]}, "box": ["5%", "25%", "90%", "40%"]},
                    {"image": {"page": 2, "box": [100, 60, 900, 300]}, "box": ["5%", "68%", "60%", "28%"]}]},
    ]}
    result = build_report(cfg, spec, job, log=lambda _: None)
    crops = {(c["page"], tuple(c["norm"])): c for c in job.crops}
    assert len(crops) == 3

    lines: list[str] = []
    outdir = study_deck(cfg, result.path, job=job, render=False, log=lines.append)
    assert outdir == cfg.inbox_dir / "_study" / result.path.stem
    deck = json.loads((outdir / "deck.json").read_text(encoding="utf-8"))
    assert deck["matched_against"] == "R001" and deck["format"] == "標準報告"
    assert [s["slide_types"] for s in deck["slides"]] == [["圖片與說明"], ["只有標題"]]
    pictures = [s["picture"] for slide in deck["slides"] for s in slide["shapes"] if s["kind"] == "picture"]
    assert len(pictures) == 3 and all(p.get("source") for p in pictures)
    for picture in pictures:
        source = picture["source"]
        best = max(crops.values(), key=lambda c: iou(c["norm"], source["norm"]) if c["page"] == source["page"] else 0)
        assert best["page"] == source["page"] and iou(best["norm"], source["norm"]) > 0.9, (best, source)
        assert source["source_name"] == "scan_sample.pdf" and source["similarity"] > 0.8
    assert pictures[0]["source"]["region"]["id"] == photo["id"]
    assert "圖片來源：3／3 張" in "\n".join(lines)

    text = (outdir / "deck.md").read_text(encoding="utf-8")
    assert "## 圖片來源（怎麼剪圖）" in text and f"{photo['id']} 相同" in text
    assert "表單各頁被用到的次數：第 1 頁 2 張、第 2 頁 1 張" in text
    assert "這份簡報用的版面都在目前的報告格式「標準報告」的母片裡" in text
    assert sorted(p.name for p in (outdir / "pages").iterdir()) == ["p001.jpg", "p002.jpg"]
    assert len(list((outdir / "media").iterdir())) == 3

    # 重跑不會留下上一次的檔案；輸出在 inbox/ 底下（不進 git）
    (outdir / "media" / "s09_P9.png").write_bytes(b"old")
    study_deck(cfg, result.path, job=job, render=False, log=lambda _: None)
    assert not (outdir / "media" / "s09_P9.png").exists()


def test_study_cli(project, finished_deck, capsys):
    cfg, job = project
    assert main(["study", str(finished_deck), "-r", "R001", "--no-render"]) == 0
    out = capsys.readouterr().out
    assert "2 張投影片" in out and "圖片 1・表格 1・圖表 1" in out
    assert "第 1 張 P1：掃描頁上找不到來源" in out and "圖片來源：0／1 張" in out
    outdir = cfg.inbox_dir / "_study" / "成品"
    text = (outdir / "deck.md").read_text(encoding="utf-8")
    assert "掃描頁上找不到來源的圖片" in text and "第 1 張 P1" in text
    assert "⚠ 這份簡報有些版面不在目前的報告格式「標準報告」的母片裡" in text
    assert not (outdir / "slides").exists()

    assert main(["study", str(finished_deck), "--no-match", "--no-render", "--out", "分析"]) == 0
    assert "圖片來源" not in (cfg.root / "分析" / "deck.md").read_text(encoding="utf-8")
    assert main(["study", "沒有這個檔.pptx"]) == 2
    assert "找不到簡報檔" in capsys.readouterr().err


def test_study_cli_without_any_report(cfg, finished_deck, capsys):
    assert main(["study", str(finished_deck), "--no-render"]) == 0
    assert "沒有報告工作區可以對照" in capsys.readouterr().out
    assert (cfg.inbox_dir / "_study" / "成品" / "deck.json").is_file()


@needs_soffice
def test_study_renders_slide_previews(cfg, finished_deck):
    outdir = study_deck(cfg, finished_deck, log=lambda _: None)
    assert sorted(p.name for p in (outdir / "slides").iterdir()) == ["sheet.jpg", "slide-01.png", "slide-02.png"]
