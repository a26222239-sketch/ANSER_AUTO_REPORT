"""來源資料夾（公司 NAS）、探查指令與大檔案處理的測試。

測試中以本機的暫存資料夾充當 NAS 上的來源資料夾。
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest
from PIL import Image

from anser_report.builder import build_report
from anser_report.cli import main
from anser_report.config import CONFIG_NAME, Config
from anser_report.ingest import collect_inputs, ingest, resolve_input
from anser_report.job import Job, JobError
from anser_report.manifest import write_manifest
from anser_report.probe import describe_file, human_size, probe


@pytest.fixture()
def nas(tmp_path_factory, samples) -> Path:
    """模擬 NAS 上的來源資料夾（位於專案之外）：有子資料夾、PDF、影像與不相干的檔案。"""
    root = tmp_path_factory.mktemp("nas") / "墨水驗證"
    (root / "2026Q3" / "批次A").mkdir(parents=True)
    (root / "照片").mkdir()
    shutil.copyfile(samples["pdf"], root / "2026Q3" / "scan_sample.pdf")
    shutil.copyfile(samples["jpg"], root / "2026Q3" / "批次A" / "scan_form.jpg")
    for n in (1, 2, 10):
        Image.new("RGB", (640, 480), (200, 220, 240)).save(root / "照片" / f"IMG_{n}.png", dpi=(300, 300))
    (root / "說明.txt").write_text("備註", encoding="utf-8")
    (root / "Thumbs.db").write_bytes(b"x")
    (root / "~$暫存.docx").write_bytes(b"x")
    return root


def configure(cfg: Config, **settings) -> Config:
    lines = ["timezone: Asia/Taipei"]
    for key, value in settings.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    (cfg.root / CONFIG_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Config.load(cfg.root)


def test_human_size():
    assert human_size(512) == "512 B"
    assert human_size(1536) == "1.5 KB"
    assert human_size(5 * 1024 ** 3) == "5.0 GB"


def test_probe_lists_source_folder(cfg, nas):
    cfg = configure(cfg, source_root=str(nas))
    lines: list[str] = []
    probe(cfg, log=lines.append)
    text = "\n".join(lines)
    assert f"資料夾：{nas}" in text
    assert "[資料夾] 2026Q3/　1 個子資料夾、1 個檔案" in text
    assert "scan_sample.pdf" in text and "2 頁" in text and "掃描檔 約 200 dpi" in text
    assert "[資料夾] 批次A/　0 個子資料夾、1 個檔案" in text
    assert "scan_form.jpg" not in text                               # 預設只列兩層，第三層只計數
    assert "640×480 px（0.3 百萬像素）" in text
    assert text.index("IMG_2.png") < text.index("IMG_10.png")        # 自然排序
    assert "640×480 px" in text and "300 dpi" in text
    assert "說明.txt" in text
    assert "Thumbs.db" not in text and "~$暫存" not in text           # 系統檔與暫存檔不列
    assert "合計" in text and ".pdf × 1" in text and ".png × 3" in text and ".jpg × 1" in text

    deeper: list[str] = []
    probe(cfg, depth=3, log=deeper.append)
    assert any("scan_form.jpg" in line and "百萬像素" in line for line in deeper)


def test_probe_file_relative_to_source_root_with_thumbs(cfg, nas):
    cfg = configure(cfg, source_root=str(nas))
    lines: list[str] = []
    sheets = probe(cfg, "2026Q3/scan_sample.pdf", thumbs=True, log=lines.append)
    assert "scan_sample.pdf" in lines[0] and "2 頁" in lines[0]
    assert len(sheets) == 1 and sheets[0].is_file()
    assert sheets[0].parent == cfg.inbox_dir / "_probe" / "scan_sample"
    with Image.open(sheets[0]) as sheet:
        assert sheet.width > 700

    sheets = probe(cfg, "照片", thumbs=True, pages="1-2", log=lines.append)   # 影像資料夾的縮圖
    assert len(sheets) == 1 and sheets[0].parent.name == "照片"
    with pytest.raises(JobError, match="沒有可產生縮圖的影像"):
        probe(cfg, "2026Q3/批次A/..", thumbs=True, log=lines.append)


def test_describe_unreadable_and_unknown_files(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    assert "無法開啟" in describe_file(broken)
    other = tmp_path / "data.bin"
    other.write_bytes(b"12345")
    assert "其他｜5 B" in describe_file(other)


def test_inputs_resolve_against_source_root(cfg, nas):
    cfg = configure(cfg, source_root=str(nas))
    assert resolve_input("2026Q3/scan_sample.pdf", cfg) == nas / "2026Q3" / "scan_sample.pdf"
    assert [p.name for p in collect_inputs(["照片"], cfg)] == ["IMG_1.png", "IMG_2.png", "IMG_10.png"]
    with pytest.raises(JobError, match="也到來源資料夾找過"):
        collect_inputs(["不存在.pdf"], cfg)

    assert main(["new", "2026Q3/批次A/scan_form.jpg", "--id", "NAS01", "--title", "NAS 測試"]) == 0
    job = Job.resolve(cfg, "NAS01")
    assert job.data["sources"][0]["path"] == str(nas / "2026Q3" / "批次A" / "scan_form.jpg")
    assert not list(nas.rglob("*.png.tmp")) and not (nas / "reports").exists()   # 不在來源資料夾寫任何東西


def test_unreachable_source_root_is_explained(cfg, capsys):
    configure(cfg, source_root="\\\\ansernas99.example.invalid\\share\\墨水驗證")
    assert main(["probe"]) == 2
    err = capsys.readouterr().err
    assert "連不到來源資料夾" in err and "能開啟它們的電腦" in err
    assert main(["new", "批次/報告.pdf"]) == 2
    assert "來源資料夾目前連不到" in capsys.readouterr().err
    assert main(["probe", "批次/報告.pdf"]) == 2
    assert "來源資料夾目前連不到" in capsys.readouterr().err
    assert main(["doctor"]) in (0, 1)
    assert "這台電腦目前讀不到" in capsys.readouterr().out


def test_several_source_roots_are_searched_in_order(cfg, nas, tmp_path_factory):
    """source_root 可列多個資料夾（例如電腦的 D 槽與公司 NAS）：讀不到的略過，讀得到的依序尋找。"""
    local = tmp_path_factory.mktemp("d_drive") / "Ink"
    (local / "2026Q3").mkdir(parents=True)
    Image.new("L", (400, 300), 255).save(local / "2026Q3" / "scan_sample.pdf", "PDF")
    Image.new("L", (400, 300), 255).save(local / "只有這裡有.png")
    missing = "\\\\ansernas99.example.invalid\\share\\墨水驗證"

    cfg = configure(cfg, source_root=[missing, str(local), str(nas)])
    assert resolve_input("2026Q3/scan_sample.pdf", cfg) == local / "2026Q3" / "scan_sample.pdf"   # 先列的優先
    assert resolve_input("照片", cfg) == nas / "照片"                                               # 前面沒有就往後找
    assert resolve_input("只有這裡有.png", cfg) == local / "只有這裡有.png"

    lines: list[str] = []
    probe(cfg, log=lines.append)
    text = "\n".join(lines)
    assert "（連不到，略過：" in text and "ansernas99" in text
    assert f"資料夾：{local}" in text and f"資料夾：{nas}" in text
    assert text.index(f"資料夾：{local}") < text.index(f"資料夾：{nas}")

    with pytest.raises(JobError) as error:
        collect_inputs(["都沒有.pdf"], cfg)
    message = str(error.value)
    assert "也到來源資料夾找過" in message and "來源資料夾目前連不到" in message and "ansernas99" in message


def test_probe_without_source_root(cfg):
    with pytest.raises(JobError, match="source_root"):
        probe(cfg, log=lambda _: None)


def test_many_page_pdf_needs_explicit_pages(cfg, tmp_path):
    cfg = configure(cfg, ingest={"max_pages": 5})
    pages = [Image.new("L", (300, 420), 255 - n * 3) for n in range(8)]
    pdf = tmp_path / "long.pdf"
    pages[0].save(pdf, "PDF", save_all=True, append_images=pages[1:], resolution=72.0)

    job = Job.create(cfg, title="long")
    with pytest.raises(JobError) as error:
        ingest(job, cfg, [pdf], log=lambda _: None)
    message = str(error.value)
    assert "共 8 頁" in message and "--pages" in message and "--all-pages" in message and "--thumbs" in message
    assert not job.pages                                         # 檢查在動工前完成，沒有留下半套資料

    assert ingest(job, cfg, [pdf], pages="2-4", log=lambda _: None) == [1, 2, 3]
    assert [p["source_page"] for p in job.pages] == [2, 3, 4]
    assert len(ingest(job, cfg, [pdf], all_pages=True, log=lambda _: None)) == 8

    assert main(["new", str(pdf), "--id", "LONG"]) == 2          # 指令列同樣會擋下，且不留下半成品
    assert not (cfg.reports_dir / "LONG").exists()


def test_huge_images_are_reduced_while_decoding(cfg, tmp_path):
    cfg = configure(cfg, ingest={"max_long_side": 1200, "deskew": False})
    jpeg, png, tiff = tmp_path / "big.jpg", tmp_path / "big.png", tmp_path / "big.tif"
    Image.new("RGB", (6000, 4500), (245, 245, 240)).save(jpeg, quality=80, dpi=(600, 600))
    Image.new("L", (3900, 5200), 250).save(png, dpi=(600, 600))
    frames = [Image.new("L", (5000, 3000), 250), Image.new("L", (5000, 3000), 240)]
    frames[0].save(tiff, save_all=True, append_images=frames[1:], dpi=(1200, 1200))

    job = Job.create(cfg, title="big")
    assert ingest(job, cfg, [jpeg, png, tiff], log=lambda _: None) == [1, 2, 3, 4]
    assert (job.page(1)["width"], job.page(1)["height"]) == (1200, 900)
    assert (job.page(2)["width"], job.page(2)["height"]) == (900, 1200)
    assert (job.page(3)["width"], job.page(4)["width"]) == (1200, 1200)
    assert job.page(1)["dpi"] == pytest.approx(120, abs=1)        # 600 dpi 縮為 1/5
    assert job.page(3)["dpi"] == pytest.approx(288, abs=1)        # 1200 dpi × 1200/5000


def test_finalize_copies_report_to_delivery_folder(project, tmp_path):
    cfg, job = project
    spec = {"title": "交付測試", "slides": [{"type": "只有標題", "fields": {"title": "交付測試"}}]}
    build_report(cfg, spec, job=job)
    target = tmp_path / "nas" / "報告"
    manifest = json.loads(write_manifest(job, cfg, copy_to=target).read_text(encoding="utf-8"))
    copied = target / job.output_path.name
    assert manifest["delivered_to"] == str(copied)
    assert copied.read_bytes() == job.output_path.read_bytes()
    assert manifest["sources"][0]["path"].endswith("scan_sample.pdf")

    cfg = configure(cfg, deliver={"folder": str(tmp_path / "nas" / "預設")})
    manifest = json.loads(write_manifest(job, cfg).read_text(encoding="utf-8"))
    assert manifest["delivered_to"] == str(tmp_path / "nas" / "預設" / job.output_path.name)

    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    with pytest.raises(JobError, match="無法把報告複製到"):
        write_manifest(job, cfg, copy_to=blocker / "sub")
