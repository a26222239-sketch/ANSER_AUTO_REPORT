"""切圖與邊界貼齊的測試（使用模擬掃描頁）。"""

from __future__ import annotations

import numpy as np
import pytest

from anser_report.crop import make_crop
from anser_report.geometry import Box
from anser_report.imgio import read_image, to_gray
from anser_report.job import JobError
from anser_report.pipeline import render_crops_sheet, render_page_zoom, render_tiles, rotate_page


def region(job, page, kind=None, type_=None, nth=0):
    found = [r for r in job.regions(page)
             if (kind is None or r["kind"] == kind) and (type_ is None or r["type"] == type_)]
    return found[nth]


def border_is_blank(path, ring=2, threshold=200):
    """切圖最外圈是否都是紙張（沒有被切斷的內容或殘留的格線）。"""
    gray = to_gray(read_image(path))
    edges = np.concatenate([gray[:ring].ravel(), gray[-ring:].ravel(),
                            gray[:, :ring].ravel(), gray[:, -ring:].ravel()])
    return float((edges < threshold).mean()) < 0.02


def test_crop_by_region_id(project):
    cfg, job = project
    photo = region(job, 1, kind="photo")
    record = make_crop(job, cfg, 1, region=photo["id"])
    assert record["bbox"] == photo["bbox"] and record["kind"] == "photo"
    assert record["file"] == f"crops/p001_{photo['id']}" + record["file"][-4:]
    arr = read_image(job.root / record["file"])
    assert arr.shape[:2] == (record["height"], record["width"])
    assert record["enhance"] is None                       # 照片不做底色處理
    assert job.find_crop(record["file"]) is not None


def test_whole_page_and_content_regions(project):
    cfg, job = project
    width, height = job.page_size(1)
    page = make_crop(job, cfg, 1, region="page")
    assert (page["width"], page["height"]) == (width, height)
    content = make_crop(job, cfg, 1, region="content")
    assert content["width"] < width and content["height"] < height     # 去掉頁邊與掃描黑邊
    assert content["norm"][0] > 50 and content["norm"][2] < 950


def test_loose_box_shrinks_to_content(project):
    cfg, job = project
    chart = region(job, 1, kind="drawing")                 # 折線圖
    x0, y0, x1, y1 = chart["norm"]
    record = make_crop(job, cfg, 1, box_norm=[x0 - 12, y0 - 6, x1 + 10, y1 + 8])
    assert Box.from_list(record["bbox"]).iou(Box.from_list(chart["bbox"])) > 0.93
    assert border_is_blank(job.root / record["file"])


def test_box_crop_can_be_turned_upside_down(project):
    # 倒著印、又和別的圖形疊在一起（沒被偵測到）的計數噴印：用千分座標切，再轉 180°
    cfg, job = project
    chart = region(job, 1, kind="drawing")
    plain = make_crop(job, cfg, 1, box_norm=chart["norm"], snap=False, enhance="none")
    turned = make_crop(job, cfg, 1, box_norm=chart["norm"], snap=False, enhance="none", flip=True)
    assert turned["file"] != plain["file"] and turned["bbox"] == plain["bbox"]
    a, b = read_image(job.root / plain["file"]), read_image(job.root / turned["file"])
    assert np.array_equal(a[::-1, ::-1], b)
    with pytest.raises(JobError):
        make_crop(job, cfg, 1, region=chart["id"], flip=True)      # 區塊編號不能轉


def test_tight_box_grows_to_include_cut_labels(project):
    cfg, job = project
    chart = region(job, 1, kind="drawing")
    x0, y0, x1, y1 = chart["norm"]
    # 左邊切進 y 軸刻度數字、上邊切進圖表標題
    record = make_crop(job, cfg, 1, box_norm=[x0 + 14, y0 + 8, x1, y1])
    assert record["norm"][0] <= x0 + 3                      # 往外擴回完整的刻度數字
    assert record["norm"][1] <= y0 + 3
    assert border_is_blank(job.root / record["file"])


def test_stamp_in_table_cell_excludes_cell_borders(project):
    cfg, job = project
    stamp = [r for r in job.regions(2) if r["kind"] == "drawing"][-1]
    x0, y0, x1, y1 = stamp["norm"]
    # 故意給比儲存格還大的框：上下都超出格線
    record = make_crop(job, cfg, 2, box_norm=[x0 - 10, y0 - 8, x1 + 10, y1 + 8], name="stamp")
    assert border_is_blank(job.root / record["file"])
    assert Box.from_list(record["bbox"]).iou(Box.from_list(stamp["bbox"])) > 0.75
    assert record["file"] == "crops/stamp.png"


def test_photo_cell_becomes_island_without_borders(project):
    cfg, job = project
    photo = [r for r in job.regions(2) if r["kind"] == "photo"][1]       # 右上角那一格
    x0, y0, x1, y1 = photo["norm"]
    record = make_crop(job, cfg, 2, box_norm=[x0 - 15, y0 - 20, x1 + 30, y1 + 60])
    box = Box.from_list(record["bbox"])
    assert box.contains(Box.from_list(photo["bbox"]), tol=3)
    assert record["norm"][3] > y1 + 5                       # 含照片下方的說明文字
    assert border_is_blank(job.root / record["file"])
    assert record["height"] < 1.35 * (photo["bbox"][3] - photo["bbox"][1])   # 沒有吃到下一列照片


def test_box_inside_table_snaps_to_rulings(project):
    cfg, job = project
    table = region(job, 1, type_="table")
    x0, y0, x1, y1 = table["norm"]
    record = make_crop(job, cfg, 1, box_norm=[x0 + 12, y0 + 5, x1 - 6, y1 - 8])
    assert Box.from_list(record["bbox"]).iou(Box.from_list(table["bbox"])) > 0.93   # 貼回外框


def test_edge_through_big_photo_is_respected(project):
    cfg, job = project
    photo = region(job, 1, kind="photo")
    x0, y0, x1, y1 = photo["norm"]
    middle = (y0 + y1) // 2
    record = make_crop(job, cfg, 1, box_norm=[x0, middle, x1, y1])     # 只要照片下半部
    assert abs(record["norm"][1] - middle) <= 2
    assert abs(record["norm"][3] - y1) <= 6


def test_no_snap_uses_exact_coordinates(project):
    cfg, job = project
    record = make_crop(job, cfg, 1, box_norm=[100, 100, 300, 250], snap=False)
    assert record["norm"] == [100, 100, 300, 250] and record["snapped"] is False


def test_whitening_only_touches_paper(project):
    cfg, job = project
    table = region(job, 1, type_="table")
    auto = make_crop(job, cfg, 1, region=table["id"], name="t_auto")
    plain = make_crop(job, cfg, 1, region=table["id"], name="t_none", enhance="none")
    assert auto["enhance"] == "whiten" and plain["enhance"] is None
    white = to_gray(read_image(job.root / auto["file"]))
    raw = to_gray(read_image(job.root / plain["file"]))
    assert np.percentile(white, 90) >= 250 > np.percentile(raw, 90)      # 泛黃的底色變白
    assert abs(float(np.percentile(white, 1)) - float(np.percentile(raw, 1))) < 25   # 墨色不變


def test_recrop_replaces_previous_record(project):
    cfg, job = project
    make_crop(job, cfg, 1, box_norm=[100, 480, 540, 690], name="same")
    make_crop(job, cfg, 1, region="content", name="same")               # 換成大圖（會變成 .jpg）
    matches = [c for c in job.crops if c["file"].startswith("crops/same.")]
    assert len(matches) == 1 and (job.root / matches[0]["file"]).is_file()
    assert len(list(job.crops_dir.glob("same.*"))) == 1
    assert render_crops_sheet(job).is_file()


def test_invalid_requests(project):
    cfg, job = project
    with pytest.raises(JobError):
        make_crop(job, cfg, 1)
    with pytest.raises(JobError):
        make_crop(job, cfg, 1, region="F1", box_norm=[1, 2, 3, 4])
    with pytest.raises(JobError, match="可用的區塊"):
        make_crop(job, cfg, 1, region="F99")
    with pytest.raises(JobError):
        make_crop(job, cfg, 1, box_norm=[500, 500, 500, 600])
    with pytest.raises(JobError):
        make_crop(job, cfg, 1, region="content", enhance="sharpen")


def test_zoom_and_tiles(project):
    _, job = project
    zoom = render_page_zoom(job, 1, region="T1")
    assert zoom.is_file() and read_image(zoom).shape[1] > 1200
    tiles = render_tiles(job, 1, rows=2, cols=2)
    assert len(tiles) == 4 and all(t.is_file() for t in tiles)
    with pytest.raises(JobError):
        render_page_zoom(job, 1)


def test_rotate_page_redetects_regions(project):
    cfg, job = project
    make_crop(job, cfg, 1, region="F1")
    before = job.page_size(1)
    rotate_page(job, cfg, 1, 90)
    assert job.page_size(1) == (before[1], before[0])
    assert job.page(1)["rotation"] == 90
    assert not [c for c in job.crops if c["page"] == 1]     # 舊座標失效，切圖紀錄清除
    rotate_page(job, cfg, 1, -90)
    assert job.page_size(1) == before and job.page(1)["rotation"] == 0
    assert sum(r["kind"] == "photo" for r in job.regions(1)) == 2
