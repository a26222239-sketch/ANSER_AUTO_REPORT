"""噴印條（噴嘴測試圖形）的偵測、分段、轉正與切圖（使用模擬的噴印測試表單）。"""

from __future__ import annotations

import json

import numpy as np
import pytest
from pptx import Presentation

from anser_report import strips as st
from anser_report.builder import build_report
from anser_report.cli import main
from anser_report.crop import make_crop
from anser_report.geometry import Box
from anser_report.imgio import read_image, to_gray
from anser_report.ingest import ingest
from anser_report.job import Job, JobError
from anser_report.samples import STRIP_ROWS, draw_print_strip, page_strips, scanify
from anser_report.template import import_template

TILTED, MISSING, SLIGHT = 2, 3, 4            # STRIP_ROWS 裡：貼歪的、起噴缺線的、略歪的


@pytest.fixture(scope="module")
def strip_page():
    """模擬掃描的噴印測試表單（200 dpi）與各噴印條的真實位置。"""
    page, truth = page_strips()
    scan = scanify(page, angle=0.0, seed=3, border=False, jpeg_quality=90)
    return np.asarray(scan), truth


@pytest.fixture(scope="module")
def found(strip_page):
    img, _ = strip_page
    return st.find_strips(img, dpi=200.0)


@pytest.fixture()
def strip_job(cfg, samples, master):
    """已讀入噴印測試表單、已匯入母片的報告工作區。"""
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="噴印測試", report_id="S001")
    ingest(job, cfg, [samples["strips"]], log=lambda _: None)
    job.save()
    return cfg, job


def close(box: Box, expected: list[int], tolerance: int) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(box.as_list(), expected))


# ---------------------------------------------------------------- 偵測與分段
def test_every_strip_is_found_in_reading_order(found, strip_page):
    _, truth = strip_page
    assert len(found) == len(truth) == len(STRIP_ROWS)
    assert [s.solid.y0 for s in found] == sorted(s.solid.y0 for s in found)
    for strip, expected in zip(found, truth):
        assert close(strip.solid, expected["solid"], 3)


def test_strip_is_split_into_four_parts(found, strip_page):
    _, truth = strip_page
    strip, expected = found[0], truth[0]
    assert abs(strip.lines.x0 - expected["lines"][0]) <= 4 and strip.lines.x1 == strip.solid.x0
    assert close(strip.hatch, expected["hatch"], 4)
    assert close(strip.grid, expected["grid"], 4)
    assert strip.lines.x1 <= strip.solid.x0 and strip.solid.x1 <= strip.hatch.x0 < strip.hatch.x1 <= strip.grid.x0


def test_front_stops_before_the_nozzle_grid(found, strip_page):
    """Decap 用的「前段」＝直線區＋實心區塊＋橫線區，不可以帶到後面的噴嘴編號格線。"""
    _, truth = strip_page
    for strip, expected in zip(found, truth):
        lines, hatch, grid = expected["lines"], expected["hatch"], expected["grid"]
        assert strip.front.x0 <= lines[0] and strip.front.x1 >= hatch[2]          # 前三段完整
        assert strip.front.x1 < grid[0]                                           # 不含格線
        assert strip.front.x0 >= lines[0] - 10 and strip.front.y0 >= expected["solid"][1] - 10


def test_full_covers_the_whole_pattern(found, strip_page):
    """OD 用的「整條」＝從直線區到噴嘴編號格線結束。"""
    _, truth = strip_page
    for strip, expected in zip(found, truth):
        assert strip.full.x0 <= expected["full"][0] and strip.full.x1 >= expected["full"][2]
        assert strip.full.x1 <= expected["full"][2] + 10
        assert strip.full.x0 == strip.front.x0


def test_same_kind_of_strip_gets_the_same_extent(found):
    """同一種噴印條切出來要一樣大——缺線的、貼歪的也一樣。"""
    widths = [s.front.w for s in found]
    heights = [s.front.h for s in found]
    assert max(widths) - min(widths) <= 3 and max(heights) - min(heights) <= 4
    lefts = [s.solid.x0 - s.front.x0 for s in found]
    assert max(lefts) - min(lefts) <= 2
    assert max(s.full.w for s in found) - min(s.full.w for s in found) <= 4


def test_missing_first_lines_keep_the_nominal_extent(found, strip_page):
    """起噴缺線：範圍照樣補足到應有的位置（看得出哪裡沒印出來），並留下備註。"""
    _, truth = strip_page
    strip, expected = found[MISSING], truth[MISSING]
    assert any("直線區不完整" in note for note in strip.notes)
    assert strip.lines is None or strip.lines.x0 > expected["lines"][0] + 20     # 墨跡本身確實比較短
    assert strip.front.x0 <= expected["lines"][0]                                # 切圖範圍沒有跟著變短
    assert not found[0].notes


def test_reference_ratios_are_shared_across_strips(found):
    reference = st.reference_of(found)
    assert set(reference) == {"left", "hatch_end", "grid_start", "grid_end"}
    assert reference["hatch_end"] < reference["grid_start"] < reference["grid_end"]
    assert reference["left"] == pytest.approx(79 / 82, abs=0.04)


# ---------------------------------------------------------------- 轉正
def test_tilted_strips_are_measured(found, strip_page):
    _, truth = strip_page
    assert found[TILTED].angle == pytest.approx(truth[TILTED]["angle"], abs=0.2)
    assert found[SLIGHT].angle == pytest.approx(truth[SLIGHT]["angle"], abs=0.2)
    assert found[TILTED].pivot is not None
    assert [s.angle for i, s in enumerate(found) if i not in (TILTED, SLIGHT)] == [0.0] * 4


def test_tilted_strip_is_levelled_when_extracted(found, strip_page):
    img, _ = strip_page
    strip = found[TILTED]
    ink = st.ink_mask(st.extract(img, strip.front, strip.pivot, strip.angle))
    raw = st.ink_mask(st.extract(img, strip.front))                # 不轉正：實心區塊的上緣是斜的
    solid = slice(strip.solid.x0 - strip.front.x0 + 6, strip.solid.x1 - strip.front.x0 - 6)

    def top_edge_spread(mask: np.ndarray) -> int:
        tops = mask[:, solid].argmax(axis=0)
        return int(tops.max() - tops.min())

    assert top_edge_spread(raw) >= 2
    assert top_edge_spread(ink) <= 1
    # 轉正後直線區的每一條線都是直的：欄方向的墨跡不是「幾乎全滿」就是「幾乎全空」
    lines = ink[10:-10, 4:strip.solid.x0 - strip.front.x0 - 6].mean(axis=0)
    assert ((lines < 0.15) | (lines > 0.85)).mean() > 0.9


def test_rotation_helpers_round_trip():
    pivot, angle = (120.0, 80.0), 3.0
    assert st.to_page([pivot], pivot, angle)[0] == pytest.approx(pivot)
    x, y = st.to_page([(220.0, 80.0)], pivot, angle)[0]           # 轉正後在軸右邊的點
    assert x < 220.0 and y > 80.0                                 # 原本在頁面上是偏下的（右端較低）
    img = np.zeros((200, 300), np.uint8)
    img[int(round(y)), int(round(x))] = 255
    level = st.rotate_about(img, pivot, angle, interpolation=1)
    yy, xx = np.unravel_index(int(level.argmax()), level.shape)
    assert abs(xx - 220) <= 1 and abs(yy - 80) <= 1


def test_no_strips_on_ordinary_pages(samples):
    report = read_image(samples["clean_report"])
    assert st.find_strips(report, dpi=200.0) == []


def test_colored_ink_counts_as_ink():
    from PIL import Image

    page = Image.new("RGB", (1300, 300), (255, 255, 255))
    truth = draw_print_strip(page, 120, 100)
    arr = np.asarray(page).copy()
    dark = arr.min(axis=2) < 128
    arr[dark] = (235, 200, 30)                                    # 黃色墨水：亮度高，但明顯帶色
    strips = st.find_strips(arr, dpi=200.0)
    assert len(strips) == 1 and close(strips[0].solid, truth["solid"], 3)


# ---------------------------------------------------------------- 與工作區、切圖整合
def test_detect_job_strips_records_boxes(strip_job, samples):
    cfg, job = strip_job
    result = st.detect_job_strips(job)
    records = result[1]
    assert [r["id"] for r in records] == [f"S{n}" for n in range(1, 7)]
    assert job.page(1)["strips"] == records and job.data["strip_reference"]["grid_end"] > 5
    saved = json.loads((job.work / "job.json").read_text(encoding="utf-8"))
    assert len(saved["pages"][0]["strips"]) == 6
    truth = samples["truth"]["strips"]
    first = records[0]
    assert close(Box.from_list(first["parts"]["solid"]["bbox"]), truth[0]["solid"], 6)
    assert first["front"]["norm"][2] < first["full"]["norm"][2]
    assert "angle" not in first and records[TILTED]["angle"] == pytest.approx(-1.5, abs=0.25)


def test_crop_strip_front_and_full(strip_job):
    cfg, job = strip_job
    front = make_crop(job, cfg, 1, strip=1, part="front")
    full = make_crop(job, cfg, 1, strip="S1")                      # 預設整條
    assert front["kind"] == full["kind"] == "strip"
    assert front["region"] == "S1-front" and full["region"] == "S1-full"
    assert front["file"].startswith("crops/p001_S1-front") and full["file"].startswith("crops/p001_S1-full")
    assert full["width"] > 2.5 * front["width"] and abs(full["height"] - front["height"]) <= 4
    arr = read_image(job.root / front["file"])
    assert arr.shape[:2] == (front["height"], front["width"])
    gray = to_gray(arr)
    assert gray[:, -1].min() > 150                                 # 右緣是空白：沒有切到格線
    assert gray[:2].min() > 150 and gray[-2:].min() > 150
    assert "rotated" not in front


# ---------------------------------------------------------------- 直線區的判定
def test_line_check_follows_the_recorded_verdicts(found):
    """沒有圈選時的判定標準：第 1 條直線缺失或斷線＝NG；10 條直線都完整＝OK。"""
    verdicts = [strip.check["verdict"] for strip in found]
    assert verdicts == [row[1] for row in STRIP_ROWS]              # 和表單上圈選的結果一致
    missing = found[MISSING].check
    assert missing["first"] == "missing" and missing["strength"][0] < 0.25
    assert "第 1 條直線" in missing["reason"]
    for index in (0, 1, TILTED, SLIGHT, 5):                        # 歪的噴印條轉正後一樣量得到 10 條
        check = found[index].check
        assert check["states"] == ["complete"] * 10 and check["found"] == 10
        assert all(0.85 <= value <= 1.2 for value in check["strength"])


def _single_strip(**options):
    from PIL import Image

    page = Image.new("RGB", (1654, 500), (255, 255, 255))
    draw_print_strip(page, 300, 200, seed=5, **options)
    scan = np.asarray(scanify(page, angle=0.0, seed=4, border=False, jpeg_quality=90))
    strips = st.find_strips(scan, dpi=200.0)
    assert len(strips) == 1
    return strips[0].check


def test_line_check_grades_the_first_line():
    assert _single_strip()["verdict"] == "OK"
    broken = _single_strip(partial=1)                              # 第 1 條斷斷續續
    assert broken["verdict"] == "NG" and broken["first"] in ("broken", "missing")
    assert broken["states"][1:] == ["complete"] * 9
    faint = _single_strip(first_strength=0.75)                     # 略淡但沒有斷開：掃描圖分不出來
    assert faint["verdict"] == "?" and faint["first"] == "faint"
    assert 0.65 <= faint["strength"][0] < 0.85 and "請放大確認" in faint["reason"]
    gone = _single_strip(missing=1)                                # 第 1 條整條沒印
    assert gone["verdict"] == "NG" and gone["first"] == "missing"
    assert _single_strip(first_strength=0.4)["verdict"] == "NG"    # 淡到只剩一點點也算缺失


def test_line_check_counts_the_other_lines_too():
    """第 1 條完整、但第 2–10 條有缺失或斷線：也算 NG（使用者 2026-12-09；很少見）。"""
    fourth = _single_strip(broken=(4,))
    assert fourth["first"] == "complete" and fourth["states"][3] == "broken"
    assert [n + 1 for n, state in enumerate(fourth["states"]) if state != "complete"] == [4]
    assert fourth["verdict"] == "NG" and fourth["reason"].startswith("第 4 條直線有缺失或斷線")
    both = _single_strip(first_strength=0.75, broken=(6, 9))       # 第 1 條只是偏淡，但別條斷了：NG，不再是「?」
    assert both["verdict"] == "NG" and both["first"] == "faint" and "第 6、9 條" in both["reason"]
    worse = _single_strip(missing=1, broken=(3,))                  # 第 1 條沒印，另外第 3 條也斷：理由兩個都寫
    assert worse["verdict"] == "NG" and "第 1 條直線幾乎沒有印出來" in worse["reason"]
    assert worse["reason"].endswith("第 3 條直線有缺失或斷線")


def test_line_check_is_recorded_and_printed(strip_job, capsys):
    cfg, job = strip_job
    records = st.detect_job_strips(job)[1]
    assert [r["check"]["verdict"] for r in records] == [row[1] for row in STRIP_ROWS]
    assert main(["strips"]) == 0
    out = capsys.readouterr().out
    assert out.count("直線判定 OK") == 5 and "直線判定 NG：第 1 條直線幾乎沒有印出來" in out
    assert main(["strips", "--lines"]) == 0 and "直線區放大圖" in capsys.readouterr().out
    sheet = read_image(job.work / "strips" / "lines_p001.png")
    assert sheet.shape[0] > 400 and sheet.shape[1] > 1200              # 六條排成兩列，放大三倍


def test_crop_of_tilted_strip_is_rotated_and_same_size(strip_job):
    cfg, job = strip_job
    normal = make_crop(job, cfg, 1, strip=1, part="front")
    tilted = make_crop(job, cfg, 1, strip=TILTED + 1, part="front")
    assert tilted["rotated"] == pytest.approx(-1.5, abs=0.25)
    assert len(tilted["pivot"]) == 2 and "pivot" not in normal     # 轉軸一併記下來，來源位置才能重現
    assert abs(tilted["width"] - normal["width"]) <= 3 and abs(tilted["height"] - normal["height"]) <= 4
    missing = make_crop(job, cfg, 1, strip=MISSING + 1, part="front")
    assert abs(missing["width"] - normal["width"]) <= 3


def test_strip_parts_and_aliases(strip_job):
    cfg, job = strip_job
    solid = make_crop(job, cfg, 1, strip=2, part="solid")
    assert solid["region"] == "S2-solid" and 70 <= solid["width"] <= 95
    assert st.normalize_part("前段") == "front" and st.normalize_part("整條") == "full"
    assert st.normalize_part(None) == "full" and st.normalize_part("T") == "grid"
    with pytest.raises(JobError, match="part"):
        st.normalize_part("middle")
    with pytest.raises(JobError, match="沒有噴印條 S9"):
        make_crop(job, cfg, 1, strip=9)
    with pytest.raises(JobError, match="噴印條編號"):
        make_crop(job, cfg, 1, strip="abc")
    with pytest.raises(JobError, match="其中之一"):
        make_crop(job, cfg, 1, strip=1, region="F1")


def test_strip_overlay_and_cli(strip_job, capsys):
    cfg, job = strip_job
    assert main(["strips", "-r", "S001", "--part", "front"]) == 0
    out = capsys.readouterr().out
    assert "噴印條 6 條" in out and "直線區不完整" in out and "傾斜 -1.5°" in out
    assert (job.work / "strips" / "p001.png").is_file()
    sheet = read_image(job.work / "strips" / "sheet_front.png")
    assert sheet.shape[0] > 100
    assert main(["crop", "-r", "S001", "-p", "1", "--strip", "1,2", "--part", "front"]) == 0
    assert capsys.readouterr().out.count("S") >= 2
    job = Job.resolve(cfg, "S001")
    assert job.find_crop("crops/p001_S2-front.png") is not None
    assert main(["status", "-r", "S001"]) == 0
    assert "噴印條" in capsys.readouterr().out


# ---------------------------------------------------------------- 套進報告
def test_strips_in_table_cells_share_one_size(strip_job):
    """同類噴印統一尺寸：表格裡每一條都是指定的大小，並且落在自己的那一列裡。"""
    cfg, job = strip_job
    rows = [["Testing Time", "噴印（前段）", "Conclusion"]]
    for n, (label, verdict, _) in enumerate(STRIP_ROWS, start=1):
        rows.append([label, {"page": 1, "strip": n, "part": "front", "size": "decap"}, verdict])
    spec = {
        "options": {"image_sizes": {"decap": ["4cm", "1.2cm"]}},
        "slides": [{"layout": "只有標題", "placeholders": {"title": "Decap Time"}, "extras": [
            {"box": ["1.5cm", "4cm", "14cm", "12cm"],
             "table": {"rows": rows, "col_widths": [4, 6, 4], "row_height": "1.5cm",
                       "tones": {"OK": "ok", "NG": "ng"}}}]}],
    }
    result = build_report(cfg, spec, job=job)
    assert not result.warnings
    slide = Presentation(str(result.path)).slides[0]
    pictures = [s for s in slide.shapes if s.shape_type is not None and s.shape_type.name == "PICTURE"]
    assert len(pictures) == len(STRIP_ROWS)
    assert {(p.width, p.height) for p in pictures} == {(1440000, 432000)}
    frame = next(s for s in slide.shapes if getattr(s, "has_table", False) and s.has_table)
    tops = [frame.top]
    for row in frame.table.rows:
        tops.append(tops[-1] + row.height)
    for n, picture in enumerate(sorted(pictures, key=lambda p: p.top), start=1):
        assert tops[n] <= picture.top and picture.top + picture.height <= tops[n + 1]
        centre = picture.top + picture.height / 2
        assert centre == pytest.approx((tops[n] + tops[n + 1]) / 2, abs=2)
    crops = {c["region"] for c in job.data["crops"]}
    assert {f"S{n}-front" for n in range(1, 7)} <= crops

    # 檔案資訊：轉正過的切圖要記下角度與轉軸
    from anser_report.manifest import write_manifest

    manifest = json.loads(write_manifest(job, cfg).read_text(encoding="utf-8"))
    by_region = {c["region"]: c for c in manifest["crops"]}
    tilted = by_region[f"S{TILTED + 1}-front"]
    assert tilted["kind"] == "strip" and tilted["slides"] == [1]
    assert tilted["rotated"] == pytest.approx(-1.5, abs=0.25) and len(tilted["pivot"]) == 2
    assert "rotated" not in by_region["S1-front"] and "pivot" not in by_region["S1-front"]
