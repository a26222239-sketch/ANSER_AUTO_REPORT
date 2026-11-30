"""掃描檔讀取、歪斜校正與版面分析（自動找圖）的測試。"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from anser_report.geometry import Box, parse_box_arg
from anser_report.imgio import from_pil, read_image
from anser_report.ingest import collect_inputs, ingest, parse_page_ranges
from anser_report.job import Job, JobError, new_report_id, slugify
from anser_report.layout import detect_regions
from anser_report.preprocess import estimate_skew, rotate_image, rotate_quarter
from anser_report.samples import page_report, scanify


def best_match(regions, truth_box, types=("figure", "table")):
    target = Box.from_list(truth_box)
    candidates = [r for r in regions if r.type in types]
    best = max(candidates, key=lambda r: r.box.iou(target))
    return best, best.box.iou(target)


# ---------------------------------------------------------------- 座標
def test_box_norm_roundtrip():
    box = Box.from_norm([100, 200, 500, 600], 2000, 3000)
    assert box.as_list() == [200, 600, 1000, 1800]
    assert box.to_norm(2000, 3000) == [100, 200, 500, 600]


def test_box_from_norm_orders_and_clips():
    box = Box.from_norm([900, 700, -50, 1200], 1000, 1000)
    assert box.as_list() == [0, 700, 900, 1000]


def test_parse_box_arg():
    assert parse_box_arg("120,340,560,780") == [120.0, 340.0, 560.0, 780.0]
    assert parse_box_arg("120 340 560 780") == [120.0, 340.0, 560.0, 780.0]
    with pytest.raises(ValueError):
        parse_box_arg("1,2,3")


def test_slug_and_report_id(cfg):
    assert slugify("設備 巡檢/報告 (v2)") == "設備_巡檢_報告_v2"
    first = new_report_id(cfg, "測試")
    assert first.endswith("-001_測試")
    Job.create(cfg, title="測試")
    assert new_report_id(cfg, "測試").endswith("-002_測試")


# ---------------------------------------------------------------- 歪斜
@pytest.mark.parametrize("angle", [1.3, -0.9, 3.0, -2.2])
def test_skew_is_estimated_and_corrected(angle):
    page, _ = page_report()
    scanned = from_pil(scanify(page, angle=angle, seed=3))
    estimated, confidence = estimate_skew(scanned)
    assert confidence > 1.5
    assert abs(estimated + angle) < 0.15          # 校正角度與歪斜角度相反
    residual, _ = estimate_skew(rotate_image(scanned, estimated))
    assert abs(residual) < 0.15


def test_blank_page_is_not_rotated():
    blank = np.full((1200, 900), 250, np.uint8)
    assert estimate_skew(blank) == (0.0, 0.0)


def test_rotate_quarter_is_lossless():
    arr = np.arange(24, dtype=np.uint8).reshape(4, 6)
    turned = rotate_quarter(arr, 90)
    assert turned.shape == (6, 4)
    assert np.array_equal(rotate_quarter(turned, 270), arr)
    with pytest.raises(ValueError):
        rotate_quarter(arr, 45)


# ---------------------------------------------------------------- 讀檔
def test_page_ranges():
    assert parse_page_ranges("1-3,7") == {1, 2, 3, 7}
    assert parse_page_ranges(None) is None
    with pytest.raises(JobError):
        parse_page_ranges("3-1")


def test_collect_inputs_natural_order(tmp_path):
    for name in ("scan_10.png", "scan_2.png", "scan_1.png", "notes.txt"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in collect_inputs([tmp_path])] == ["scan_1.png", "scan_2.png", "scan_10.png"]
    with pytest.raises(JobError):
        collect_inputs([tmp_path / "notes.txt"])
    with pytest.raises(JobError):
        collect_inputs([tmp_path / "missing.pdf"])


def test_ingest_pdf_uses_native_resolution(project):
    _, job = project
    assert len(job.pages) == 2
    page = job.page(1)
    assert page["dpi"] == pytest.approx(200, abs=2)        # 掃描檔原始解析度
    assert abs(page["deskew"] + 1.3) < 0.15
    assert job.page_path(1).is_file() and job.view_path(1).is_file()
    assert job.data["sources"][0]["pages"] == 2
    assert len(job.data["sources"][0]["sha256"]) == 64


def test_ingest_multipage_tiff_and_exif_orientation(cfg, tmp_path):
    frames = [Image.new("L", (600, 800), 255), Image.new("L", (600, 800), 240)]
    tiff = tmp_path / "multi.tif"
    frames[0].save(tiff, save_all=True, append_images=frames[1:], dpi=(300, 300))
    sideways = tmp_path / "phone.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6                                       # 需順時針轉 90 度才是正的
    Image.new("RGB", (800, 600), (250, 250, 250)).save(sideways, exif=exif)

    job = Job.create(cfg, title="tiff")
    added = ingest(job, cfg, [tiff, sideways], log=lambda _: None)
    assert added == [1, 2, 3]
    assert job.page(1)["dpi"] == pytest.approx(300, abs=1)
    assert (job.page(3)["width"], job.page(3)["height"]) == (600, 800)   # 已依 EXIF 轉正
    assert job.page(3).get("dpi_estimated") is True


def test_job_errors_are_helpful(project):
    _, job = project
    with pytest.raises(JobError, match="共 2 頁"):
        job.page(9)
    with pytest.raises(JobError, match="可用的區塊"):
        job.region(1, "Z9")


# ---------------------------------------------------------------- 版面分析
def test_clean_report_page_regions(samples):
    img = read_image(samples["clean_report"])
    regions, info = detect_regions(img)
    truth = samples["truth"]["report"]
    for key in ("photo1", "photo2"):
        region, iou = best_match(regions, truth[key])
        assert region.kind == "photo" and iou > 0.97, (key, iou)
    for key, minimum in (("line_chart", 0.8), ("bar_chart", 0.8), ("table", 0.85),
                         ("signature", 0.6), ("stamp", 0.6)):
        region, iou = best_match(regions, truth[key])
        assert iou > minimum, (key, region.id, iou)
    assert best_match(regions, truth["table"])[0].type == "table"
    assert best_match(regions, truth["line_chart"])[0].kind == "drawing"
    # 圖表要含座標軸標籤：框的左緣要在 y 軸刻度數字的左邊
    chart, _ = best_match(regions, truth["line_chart"])
    assert chart.box.x0 <= truth["line_chart"][0] + 40
    assert sum(r.type == "figure" for r in regions) == 6
    assert sum(r.type == "table" for r in regions) == 1
    assert 20 < info["char_height"] < 40


def test_clean_form_page_regions(samples):
    img = read_image(samples["clean_form"])
    regions, _ = detect_regions(img)
    truth = samples["truth"]["form"]
    for key in ("photo1", "photo2", "photo3", "photo4"):
        region, iou = best_match(regions, truth[key])
        assert region.kind == "photo" and iou > 0.97, (key, iou)
    table, iou = best_match(regions, truth["table"], types=("table",))
    assert iou > 0.9                                   # 整張表單（含灰底表頭）是一個表格
    for key in ("signature", "stamp"):
        region, iou = best_match(regions, truth[key], types=("figure",))
        assert iou > 0.6, (key, iou)
        # 儲存格裡的簽名/印章：框不可以把格線包進去
        assert table.box.contains(region.box)


def test_scanned_pages_ignore_scanner_borders(project):
    _, job = project
    for index, photos in ((1, 2), (2, 4)):
        regions = job.regions(index)
        width, height = job.page_size(index)
        assert sum(r["kind"] == "photo" for r in regions) == photos
        assert sum(r["type"] == "table" for r in regions) == 1
        for region in regions:                          # 沒有任何候選框貼著掃描黑邊
            x0, y0, x1, y1 = region["bbox"]
            assert x0 > 20 and y0 > 20 and x1 < width - 20 and y1 < height - 20
        ids = [r["id"] for r in regions]
        assert len(ids) == len(set(ids))
        assert all(0 <= v <= 1000 for r in regions for v in r["norm"])


def test_region_ids_follow_reading_order(project):
    _, job = project
    figures = [r for r in job.regions(2) if r["kind"] == "photo"]
    centers = {r["id"]: ((r["norm"][0] + r["norm"][2]) / 2, (r["norm"][1] + r["norm"][3]) / 2)
               for r in figures}
    assert centers["F1"][0] < centers["F2"][0] and abs(centers["F1"][1] - centers["F2"][1]) < 20
    assert centers["F3"][1] > centers["F1"][1] and centers["F3"][0] < centers["F4"][0]


def test_dark_fill_and_bilevel_do_not_crash():
    rng = np.random.default_rng(0)
    for arr in (np.zeros((900, 700), np.uint8), np.full((900, 700, 3), 255, np.uint8),
                (rng.random((900, 700)) > 0.5).astype(np.uint8) * 255):
        regions, info = detect_regions(arr)
        assert isinstance(regions, list) and "char_height" in info


def test_dark_scanner_bed_around_skewed_page():
    """歪斜較大時，紙張四周會露出深色的掃描台；它不可以被當成一張大圖把整頁吞掉。"""
    from anser_report.samples import page_form

    form, _ = page_form()
    arr = from_pil(scanify(form, angle=4.0, seed=9, jpeg_quality=35))
    angle, confidence = estimate_skew(arr)
    assert confidence > 1.5 and abs(angle + 4.0) < 0.2
    arr = rotate_image(arr, angle)
    regions, _ = detect_regions(arr)
    height, width = arr.shape[:2]
    assert sum(r.kind == "photo" for r in regions) == 4
    assert sum(r.type == "table" for r in regions) == 1
    assert all(r.box.area < 0.8 * height * width for r in regions if r.type == "figure")
    assert sum(r.type == "text" for r in regions) > 20
