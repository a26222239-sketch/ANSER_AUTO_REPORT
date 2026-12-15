"""母片解析、報告產生、檔案資訊與指令列的測試。"""

from __future__ import annotations

import json
import zipfile

import pytest
import yaml
from pptx import Presentation
from pptx.util import Emu

from anser_report.builder import (SpecError, build_report, classify, estimate_text_height, load_spec,
                                  normalize_paragraphs, parse_length)
from anser_report.cli import main
from anser_report.job import Job, JobError
from anser_report.manifest import rebuild_index, write_manifest
from anser_report.template import (Format, import_template, inspect_template, list_formats,
                                   open_presentation)
from conftest import needs_soffice


def photo_id(job, page=1, nth=0):
    return [r["id"] for r in job.regions(page) if r["kind"] == "photo"][nth]


def shapes_by_type(slide):
    out = {}
    for shape in slide.shapes:
        out.setdefault(shape.shape_type.name if shape.shape_type else "OTHER", []).append(shape)
    return out


def slide_texts(slide):
    texts = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            texts.append(shape.text_frame.text)
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                texts.extend(cell.text for cell in row.cells)
    return texts


# ---------------------------------------------------------------- 母片
def test_inspect_template(master):
    catalog = inspect_template(master)
    assert catalog["aspect"] == "16:9" and len(catalog["layouts"]) == 11
    names = [layout["name"] for layout in catalog["layouts"]]
    assert {"封面", "標題及內容", "圖片與說明", "只有標題"} <= set(names)
    cover = catalog["layouts"][0]
    title = next(p for p in cover["placeholders"] if p["type"] == "CENTER_TITLE")
    assert title["idx"] == 0 and title["font_pt"] == 44
    picture = catalog["layouts"][8]
    assert any(p["type"] == "PICTURE" for p in picture["placeholders"])
    assert len(catalog["slides"]) == 2
    assert {"現場照片", "說明文字", "檢查表"} <= {s["name"] for s in catalog["slides"][1]["shapes"]}
    assert "頂部色帶" in {d["name"] for d in catalog["masters"][0]["decorations"]}


def test_import_template_creates_format(cfg, master):
    directory = import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    assert (directory / "template.pptx").is_file()
    assert (directory / "catalog.json").is_file()
    assert "L01　封面" in (directory / "CATALOG.md").read_text(encoding="utf-8")
    fmt = Format.load(cfg)                                   # 只有一個格式時自動成為預設
    assert fmt.name == "標準報告" and list_formats(cfg) == ["標準報告"]
    figure = fmt.slide_types["圖片與說明"]
    assert figure["fields"]["picture"] == {"placeholder": 1, "kind": "image"}
    assert set(figure["fields"]) == {"title", "picture", "body"}

    # 重新匯入時保留手動調整過的格式定義
    path = directory / "format.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["description"] = "手動調整"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["description"] == "手動調整"


def test_open_potx(master, tmp_path):
    source = zipfile.ZipFile(master)
    potx = tmp_path / "母片.potx"
    with zipfile.ZipFile(potx, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(b"presentationml.presentation.main+xml",
                                    b"presentationml.template.main+xml")
            target.writestr(item, data)
    with pytest.raises(Exception):
        Presentation(str(potx))                             # python-pptx 原本打不開範本檔
    assert len(open_presentation(potx).slide_layouts) == 11


def test_template_errors(cfg, tmp_path):
    with pytest.raises(JobError, match="尚未匯入"):
        Format.load(cfg)
    with pytest.raises(JobError):
        import_template(cfg, tmp_path / "missing.pptx", render=False)
    bad = tmp_path / "x.txt"
    bad.write_text("x")
    with pytest.raises(JobError, match="不支援"):
        import_template(cfg, bad, render=False)


# ---------------------------------------------------------------- 規格與小工具
def test_parse_length():
    assert parse_length("2.54cm", 0) == 914400
    assert parse_length("1in", 0) == 914400
    assert parse_length("72pt", 0) == 914400
    assert parse_length("50%", 12192000) == 6096000
    assert parse_length(123456, 0) == 123456
    with pytest.raises(ValueError):
        parse_length("wide", 1)


def test_classify_values():
    assert classify(None)[0] == "empty" and classify("")[0] == "empty"
    assert classify("文字") == ("text", {"text": "文字"})
    assert classify(["a", "b"])[0] == "text"
    assert classify({"page": 1, "region": "F1"})[0] == "image"
    assert classify("crops/a.png", "image") == ("image", {"image": "crops/a.png"})
    assert classify({"table": [["a"]]})[0] == "table"
    with pytest.raises(ValueError):
        classify({"unknown": 1})


def test_normalize_paragraphs_and_height():
    paragraphs = normalize_paragraphs({"bullets": ["第一點\n續行", {"text": "子項", "level": 1}]})
    assert [(p["text"], p["level"]) for p in paragraphs] == [("第一點", 0), ("續行", 0), ("子項", 1)]
    short = estimate_text_height([{"text": "短"}], 300, lambda level: 20)
    long = estimate_text_height([{"text": "很長的一段文字" * 20}], 300, lambda level: 20)
    assert long > 5 * short


# ---------------------------------------------------------------- 報告產生
def full_spec(job):
    return {
        "title": "測試報告",
        "footer": "頁尾文字",
        "date": "2026/11/30",
        "metadata": {"author": "測試者"},
        "slides": [
            {"clone": 1, "replace": {"{{報告標題}}": "測試報告", "{{日期}}": "2026/11/30", "{{單位}}": "品保部"}},
            {"type": "標題及內容", "fields": {"title": "摘要", "content": ["第一點", {"text": "子項", "level": 1}]}},
            {"type": "圖片與說明", "fields": {"title": "圖 1", "picture": {"page": 1, "region": photo_id(job)},
                                         "body": "說明"}, "notes": "講者備忘"},
            {"layout": "兩欄內容", "placeholders": {
                "title": "圖與表", "content": {"page": 1, "region": "T1"},
                "content2": {"table": [["項目", "結果"], ["甲", "合格"], ["乙", "待改善"]]}}},
            {"clone": 2, "replace": {
                "{{標題}}": "檢查紀錄", "現場照片": {"page": 2, "region": photo_id(job, 2, 2)},
                "{{說明}}": "第一行\n第二行",
                "檢查表": {"table": [["外觀", "正常", ""], ["電壓", "218 V", ""], ["電池", "11.6 V", "偏低"]],
                         "start_row": 1}}},
            {"type": "只有標題", "fields": {"title": "自訂位置"},
             "extras": [{"image": {"page": 1, "box": [100, 480, 540, 690]},
                         "box": {"left": "10%", "top": "25%", "width": "50%", "height": "60%"}},
                        {"text": "圖說", "box": ["65%", "40%", "25%", "10%"], "font_size": 16, "align": "center"}]},
        ],
    }


def test_build_full_report(project):
    cfg, job = project
    result = build_report(cfg, full_spec(job), job=job)
    assert result.path == job.output_path and result.format == "標準報告"
    assert not result.warnings
    prs = Presentation(str(result.path))
    assert len(prs.slides) == 6                              # 母片檔內的兩張範例頁已移除
    assert prs.core_properties.title == "測試報告" and prs.core_properties.author == "測試者"

    cover, summary, figure, two, record, free = list(prs.slides)
    assert "測試報告" in slide_texts(cover) and "2026/11/30　品保部" in slide_texts(cover)

    assert summary.slide_layout.name == "標題及內容"
    body = next(s for s in summary.placeholders if s.placeholder_format.idx == 1)
    assert [(p.text, p.level) for p in body.text_frame.paragraphs] == [("第一點", 0), ("子項", 1)]
    types = {p.placeholder_format.type.name for p in summary.placeholders}
    assert {"FOOTER", "DATE"} <= types                       # 規格提供了頁尾與日期文字
    assert "頁尾文字" in slide_texts(summary) and "2026/11/30" in slide_texts(summary)

    pictures = shapes_by_type(figure).get("PLACEHOLDER", [])
    picture = next(s for s in pictures if s.placeholder_format.type.name == "PICTURE")
    layout_ph = next(p for p in figure.slide_layout.placeholders if p.placeholder_format.idx == 1)
    assert picture.width <= layout_ph.width + 2 and picture.height <= layout_ph.height + 2   # contain
    ratio = picture.width / picture.height
    crop = job.find_crop(f"crops/p001_{photo_id(job)}.png")
    assert ratio == pytest.approx(crop["width"] / crop["height"], rel=0.02)
    assert picture.crop_left == picture.crop_top == 0
    assert "講者備忘" in figure.notes_slide.notes_text_frame.text
    assert "來源：scan_sample.pdf 第 1 頁" in figure.notes_slide.notes_text_frame.text
    assert not [p for p in figure.placeholders if p.placeholder_format.type.name == "TITLE" and not p.text_frame.text]

    assert len(shapes_by_type(two).get("PICTURE", [])) == 1
    table = next(s for s in two.shapes if getattr(s, "has_table", False) and s.has_table).table
    assert [c.text for c in table.rows[2].cells] == ["乙", "待改善"]

    assert "檢查紀錄" in slide_texts(record)
    grid = next(s for s in record.shapes if s.name == "檢查表").table
    assert len(grid.rows) == 4 and grid.cell(0, 0).text == "項目" and grid.cell(3, 2).text == "偏低"
    assert not [s for s in record.shapes if s.name == "現場照片"]        # 已換成新的切圖
    assert len(shapes_by_type(record).get("PICTURE", [])) == 1
    assert "第一行" in "\n".join(slide_texts(record)) and "第二行" in "\n".join(slide_texts(record))

    free_picture = shapes_by_type(free)["PICTURE"][0]
    assert free_picture.left >= Emu(int(prs.slide_width * 0.1)) - 2
    assert free_picture.left + free_picture.width <= int(prs.slide_width * 0.6) + 2
    assert "圖說" in slide_texts(free)

    build = job.data["build"]
    assert [s.get("type") or s.get("clone") or s["layout"] for s in build["slides"]] == \
        [1, "標題及內容", "圖片與說明", "兩欄內容", 2, "只有標題"]
    assert all((job.root / f).is_file() for s in build["slides"] for f in s["crops"])


def test_cover_fit_and_stretch(project):
    cfg, job = project
    spec = {"slides": [
        {"type": "圖片與說明", "fields": {"picture": {"page": 1, "region": "T1", "fit": "cover"}}},
        {"type": "圖片與說明", "fields": {"picture": {"image": {"page": 1, "region": "T1"}, "fit": "stretch"}}},
    ]}
    prs = Presentation(str(build_report(cfg, spec, job=job).path))
    for slide, cropped in zip(prs.slides, (True, False)):
        picture = next(s for s in slide.placeholders if s.placeholder_format.type.name == "PICTURE")
        layout_ph = next(p for p in slide.slide_layout.placeholders if p.placeholder_format.idx == 1)
        assert (picture.width, picture.height) == (layout_ph.width, layout_ph.height)
        assert (picture.crop_left + picture.crop_top > 0) is cropped


def test_long_text_is_shrunk_and_warned(project):
    cfg, job = project
    spec = {"slides": [{"type": "只有標題", "fields": {"title": "很長的標題" * 6}},
                       {"type": "只有標題", "fields": {"title": "超長" * 400}}]}
    result = build_report(cfg, spec, job=job)
    prs = Presentation(str(result.path))
    run = prs.slides[0].shapes.title.text_frame.paragraphs[0].runs[0]
    assert run.font.size is not None and run.font.size.pt < 44          # 自動縮小字級
    assert len(result.warnings) == 1 and "第 2 張投影片" in result.warnings[0]


def test_spec_errors_are_collected(project):
    cfg, job = project
    spec = {"slides": [
        {"layout": "不存在的版面"},
        {"type": "圖片與說明", "fields": {"nope": "x", "picture": {"page": 1, "region": "F99"}}},
        {"type": "沒有這種類型"},
        {"clone": 9},
        {"layout": "只有標題", "placeholders": {"99": "x"}, "extras": [{"text": "x"}]},
        {"clone": 2, "replace": {"沒有這個圖形": "x"}},
    ]}
    with pytest.raises(SpecError) as error:
        build_report(cfg, spec, job=job)
    message = str(error.value)
    for expected in ("不存在的版面", "可用的版面配置", "沒有欄位 'nope'", "F99", "沒有這種類型",
                     "第 9 張範例頁", "找不到版面配置區", "需要 box", "沒有這個名稱的圖形"):
        assert expected in message, expected
    assert len(error.value.problems) >= 8
    assert not job.output_path.exists()                      # 有錯就不輸出半成品


def test_load_spec_formats(tmp_path):
    (tmp_path / "a.yaml").write_text("slides:\n  - layout: X\n", encoding="utf-8")
    assert load_spec(tmp_path / "a.yaml")["slides"][0]["layout"] == "X"
    (tmp_path / "b.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(JobError, match="格式錯誤"):
        load_spec(tmp_path / "b.json")
    (tmp_path / "c.json").write_text("{}", encoding="utf-8")
    with pytest.raises(JobError, match="slides"):
        load_spec(tmp_path / "c.json")


def test_keep_template_slides_and_explicit_template(project, master):
    cfg, job = project
    spec = {"keep_template_slides": True, "template": str(master),
            "slides": [{"layout": "只有標題", "placeholders": {"title": "新頁"}}]}
    prs = Presentation(str(build_report(cfg, spec, job=job).path))
    assert len(prs.slides) == 3


# ---------------------------------------------------------------- 檔案資訊
def test_manifest_and_index(project):
    cfg, job = project
    from anser_report.crop import make_crop

    make_crop(job, cfg, 2, region="T1", name="unused")       # 沒用到的切圖會被清掉
    spec = full_spec(job)
    job.spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    build_report(cfg, spec, job=job)
    with pytest.raises(JobError):
        write_manifest(Job.create(cfg, title="空的"), cfg)   # 還沒 build 不能寫檔案資訊
    job = Job.resolve(cfg, "R001")
    manifest = json.loads(write_manifest(job, cfg).read_text(encoding="utf-8"))

    assert manifest["schema"] == "anser-report/manifest@1" and manifest["title"] == "測試報告"
    assert manifest["sources"][0]["name"] == "scan_sample.pdf" and manifest["sources"][0]["archived"] is None
    assert manifest["template"]["file"] == "templates/標準報告/template.pptx"
    assert manifest["output"]["slides"] == 6 and len(manifest["output"]["sha256"]) == 64
    assert len(manifest["pages"]) == 2 and manifest["pages"][0]["deskew"] != 0
    files = {c["file"] for c in manifest["crops"]}
    assert len(files) == 4 and not any("unused" in f for f in files)
    assert not list(job.crops_dir.glob("unused.*"))
    by_file = {c["file"]: c for c in manifest["crops"]}
    assert by_file["crops/p001_T1.png"]["slides"] == [4]
    assert all(len(c["sha256"]) == 64 and len(c["norm"]) == 4 for c in manifest["crops"])
    assert (job.root / ".gitignore").read_text(encoding="utf-8").splitlines()[1:] == ["work/", "source/"]

    index = rebuild_index(cfg)
    text = index.read_text(encoding="utf-8")
    assert "[R001](R001/manifest.json)" in text and "測試報告" in text and "scan_sample.pdf" in text
    listing = json.loads((cfg.reports_dir / "index.json").read_text(encoding="utf-8"))
    assert listing["reports"][0]["report_id"] == "R001" and listing["reports"][0]["slides"] == 6


def test_archive_sources_when_enabled(project, samples):
    cfg, job = project
    (cfg.root / "anser.yaml").write_text("archive:\n  sources: true\n  crops: false\n", encoding="utf-8")
    from anser_report.config import Config

    cfg = Config.load(cfg.root)
    build_report(cfg, {"slides": [{"type": "圖片與說明", "fields": {"picture": {"page": 1, "region": "T1"}}}]},
                 job=job)
    manifest = json.loads(write_manifest(job, cfg).read_text(encoding="utf-8"))
    # 依產品分類放在專案根目錄的「原始檔案/<產品>/」；沒有讀數檔（不是測試表單）的報告歸在「未分類」
    assert manifest["product"] == "未分類"
    assert manifest["sources"][0]["archived"] == "原始檔案/未分類/scan_sample.pdf"
    assert (cfg.root / "原始檔案" / "未分類" / "scan_sample.pdf").read_bytes() == samples["pdf"].read_bytes()
    assert "crops/" in (job.root / ".gitignore").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 指令列
def test_cli_workflow(cfg, samples, master, capsys):
    assert main(["template", "import", str(master), "--name", "標準報告", "--no-render"]) == 0
    assert main(["new", str(samples["jpg"]), "--title", "表單報告", "--id", "CLI01"]) == 0
    out = capsys.readouterr().out
    assert "報告編號：CLI01" in out and "標記圖：" in out and "頁面總覽：" in out

    job = Job.resolve(cfg)
    assert job.report_id == "CLI01" and len(job.pages) == 1
    assert main(["status"]) == 0 and main(["list"]) == 0
    assert "進行中" in capsys.readouterr().out
    assert main(["zoom", "-p", "1", "--region", "T1"]) == 0
    assert main(["zoom", "-p", "1", "--box", "60,740,940,850", "--clean"]) == 0
    assert main(["view", "-p", "1", "--layers", "figure,table", "--size", "1200"]) == 0
    assert main(["crop", "-p", "1", "--region", "F1,F2"]) == 0
    assert main(["crop", "--box", "700,765,800,835", "--name", "stamp"]) == 0   # 單頁可省略 -p
    assert main(["crops"]) == 0
    assert main(["text"]) == 0
    capsys.readouterr()

    spec = {"title": "表單報告", "slides": [
        {"type": "封面", "fields": {"title": "表單報告", "subtitle": "CLI 測試"}},
        {"type": "圖片與說明", "fields": {"title": "正面", "picture": {"page": 1, "region": "F1"}}},
        {"type": "圖片與說明", "fields": {"title": "核章", "picture": "crops/stamp.png"}},
    ]}
    job.spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    assert main(["build", "--no-preview"]) == 0
    assert "3 張投影片" in capsys.readouterr().out
    assert main(["finalize"]) == 0
    out = capsys.readouterr().out
    assert "檔案資訊：" in out and "總索引：" in out
    manifest = json.loads((job.root / "manifest.json").read_text(encoding="utf-8"))
    assert {c["file"] for c in manifest["crops"]} == {"crops/p001_F1.png", "crops/stamp.png"}
    assert main(["list"]) == 0
    assert "已完成" in capsys.readouterr().out
    assert main(["index"]) == 0


def test_report_can_be_named_by_the_start_of_its_id(cfg):
    first = Job.create(cfg, title="甲", report_id="20261209-001_OD與Decap測試")
    assert Job.resolve(cfg, "20261209-001").report_id == first.report_id      # 只寫編號的前半
    assert Job.resolve(cfg, "20261209-001_OD與Decap測試").report_id == first.report_id
    Job.create(cfg, title="乙", report_id="20261209-002_黏度測試")
    assert Job.resolve(cfg, "20261209-002").report_id == "20261209-002_黏度測試"
    with pytest.raises(JobError, match="對應到多份報告"):
        Job.resolve(cfg, "20261209")
    with pytest.raises(JobError, match="找不到工作區狀態檔"):
        Job.resolve(cfg, "20270101")
    Job.create(cfg, title="丙", report_id="20261209-00")                    # 完整相符的優先
    assert Job.resolve(cfg, "20261209-00").report_id == "20261209-00"


def test_cli_reports_errors_without_traceback(cfg, capsys):
    assert main(["status"]) == 2
    assert "尚未指定報告" in capsys.readouterr().err
    assert main(["new", "missing.pdf"]) == 2
    assert "找不到檔案" in capsys.readouterr().err
    assert not list(cfg.reports_dir.glob("*/work/job.json"))     # 失敗時不留下半成品
    assert main([]) == 0


@needs_soffice
def test_preview_and_layout_previews(project, master):
    cfg, job = project
    from anser_report.render import render_pptx, slides_sheet

    directory = import_template(cfg, master, name="預覽測試", log=lambda _: None)
    assert len(list((directory / "layouts").glob("L*.png"))) == 11
    assert len(list((directory / "samples").glob("S*.png"))) == 2
    assert not (directory / "_preview").exists()

    result = build_report(cfg, {"slides": [{"type": "圖片與說明", "fields": {
        "title": "圖", "picture": {"page": 1, "region": photo_id(job)}}}]}, job=job, format_name="標準報告")
    pngs = render_pptx(result.path, job.work / "preview", width=800)
    assert len(pngs) == 1
    sheet = slides_sheet(pngs, job.preview_dir / "sheet.jpg")
    assert sheet.is_file() and sheet.stat().st_size > 5000


@needs_soffice
def test_selftest_passes(tmp_path):
    from anser_report.selftest import run_selftest

    assert run_selftest(tmp_path / "st", log=lambda _: None) == 0


@needs_soffice
def test_text_layer_and_office_documents(cfg, tmp_path, master):
    """有文字層的 PDF 會把文字一併取出；Office 文件先轉成 PDF 再處理。"""
    from anser_report.ingest import ingest
    from anser_report.pipeline import page_text
    from anser_report.render import soffice_convert

    source = tmp_path / "digital.txt"
    source.write_text("Inspection Report 2026\nANSER\n", encoding="utf-8")
    pdf = soffice_convert(source, tmp_path, "pdf")
    job = Job.create(cfg, title="digital")
    added = ingest(job, cfg, [pdf, master], log=lambda _: None)
    assert job.page(1)["dpi"] == 300                         # 非掃描檔：固定 300 dpi
    assert "Inspection Report 2026" in page_text(job, 1)
    assert len(added) == 3 and job.data["sources"][1]["kind"] == "office"   # 母片檔的兩張範例頁
    assert job.page(2)["width"] > job.page(2)["height"]                     # 16:9 橫式


def test_cross_slide_aliases_resolve_before_filling(project):
    """content / content2 這類依序號的別名，不受前一個欄位放了圖片的影響。"""
    cfg, job = project
    spec = {"slides": [{"layout": "兩欄內容", "placeholders": {
        "content": {"page": 1, "region": "T1"}, "content2": {"page": 1, "region": photo_id(job)}}},
        {"layout": "兩欄內容", "placeholders": {"1": "甲", "content": "乙"}}]}
    with pytest.raises(SpecError, match="指向同一個版面配置區"):
        build_report(cfg, spec, job=job)
    spec["slides"].pop()
    prs = Presentation(str(build_report(cfg, spec, job=job).path))
    pictures = sorted(shapes_by_type(prs.slides[0])["PICTURE"], key=lambda s: s.left)
    assert len(pictures) == 2 and pictures[0].left < prs.slide_width / 2 < pictures[1].left


def test_layout_can_be_referenced_by_catalog_number(project):
    cfg, job = project
    spec = {"slides": [{"layout": "L01", "placeholders": {"title": "甲"}},
                       {"layout": 6, "placeholders": {"title": "乙"}}]}
    prs = Presentation(str(build_report(cfg, spec, job=job).path))
    assert [s.slide_layout.name for s in prs.slides] == ["封面", "只有標題"]
    with pytest.raises(SpecError, match="超出範圍（1–11）"):
        build_report(cfg, {"slides": [{"layout": "L99"}]}, job=job)


def _with_outline_reference(master, target):
    """做出一份「檢視設定的大綱清單還指著第 1 張範例頁」的母片（真實的公司範本常見這種情況）。"""
    import zipfile

    source = zipfile.ZipFile(master)
    outline = ('<p:outlineViewPr><p:cViewPr><p:scale><a:sx n="33" d="100"/><a:sy n="33" d="100"/></p:scale>'
               '<p:origin x="0" y="0"/></p:cViewPr><p:sldLst><p:sld r:id="rId1" collapse="1"/></p:sldLst>'
               '</p:outlineViewPr>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            'Target="slides/slide1.xml"/></Relationships>')
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "ppt/viewProps.xml":
                text = data.decode("utf-8")
                assert "</p:slideViewPr>" in text
                data = text.replace("</p:slideViewPr>", "</p:slideViewPr>" + outline, 1).encode("utf-8")
            out.writestr(item, data)
        out.writestr("ppt/_rels/viewProps.xml.rels", rels)
    return target


def test_sample_slides_are_removed_completely(project, master, tmp_path):
    """範例頁要徹底移除：不能以「不在簡報裡的投影片」殘留在檔案中（PowerPoint 可能要求修復）。"""
    import re
    import zipfile

    from anser_report.builder import verify_package

    cfg, job = project
    template = _with_outline_reference(master, tmp_path / "with_outline.pptx")
    spec = {"template": str(template), "slides": [
        {"layout": "只有標題", "placeholders": {"title": "新頁"}},
        {"clone": 2, "replace": {"{{標題}}": "複製的範例頁"}}]}
    result = build_report(cfg, spec, job=job)
    assert not result.warnings
    with zipfile.ZipFile(result.path) as package:
        names = package.namelist()
        assert len([n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]) == 2
        assert "ppt/_rels/viewProps.xml.rels" not in names
        view = package.read("ppt/viewProps.xml").decode("utf-8")
        assert "sldLst" not in view and "outlineViewPr" in view
    assert verify_package(result.path) == []
    assert len(Presentation(str(result.path)).slides) == 2

    kept = build_report(cfg, dict(spec, keep_template_slides=True), job=job)      # 保留範例頁時不動檢視設定
    with zipfile.ZipFile(kept.path) as package:
        assert "ppt/_rels/viewProps.xml.rels" in package.namelist()
    assert verify_package(kept.path) == []


def test_verify_package_reports_stray_slides(project, tmp_path):
    import zipfile

    from anser_report.builder import verify_package

    cfg, job = project
    result = build_report(cfg, {"slides": [{"type": "只有標題", "fields": {"title": "一頁"}}]}, job=job)
    assert verify_package(result.path) == []
    broken = tmp_path / "broken.pptx"
    with zipfile.ZipFile(result.path) as source, zipfile.ZipFile(broken, "w") as out:
        for item in source.infolist():
            out.writestr(item, source.read(item.filename))
            if item.filename == "ppt/slides/slide3.xml":
                out.writestr("ppt/slides/slide99.xml", source.read(item.filename))
    issues = verify_package(broken)
    assert len(issues) == 1 and "slide99.xml" in issues[0] and "不在簡報的投影片清單內" in issues[0]


def test_format_can_define_standard_footer(project):
    """報告格式可以定義各頁統一的頁尾標語；規格另外指定時以規格為準。"""
    cfg, job = project
    path = cfg.templates_dir / "標準報告" / "format.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["defaults"]["footer"] = "公司標語"
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    spec = {"slides": [{"type": "只有標題", "fields": {"title": "甲"}}]}
    prs = Presentation(str(build_report(cfg, spec, job=job).path))
    footers = [p.text_frame.text for p in prs.slides[0].placeholders if p.placeholder_format.type.name == "FOOTER"]
    assert footers == ["公司標語"]

    prs = Presentation(str(build_report(cfg, dict(spec, footer="這次的頁尾"), job=job).path))
    footers = [p.text_frame.text for p in prs.slides[0].placeholders if p.placeholder_format.type.name == "FOOTER"]
    assert footers == ["這次的頁尾"]


def test_broken_yaml_files_give_readable_errors(project, capsys):
    cfg, _ = project
    path = cfg.templates_dir / "標準報告" / "format.yaml"
    path.write_text("name: 標準報告\nslide_types:\n  封面:\n    description: 寫法 Presenter: 姓名\n", encoding="utf-8")
    assert main(["template", "show"]) == 2
    err = capsys.readouterr().err
    assert "YAML 語法有誤" in err and "引號" in err and "Traceback" not in err

    (cfg.root / "anser.yaml").write_text("ingest: [unclosed\n", encoding="utf-8")
    assert main(["list"]) == 2
    assert "設定檔的 YAML 語法有誤" in capsys.readouterr().err
