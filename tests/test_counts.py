"""計數噴印（連續噴印的取樣圖形）：偵測、轉正、讀號碼、取樣規則與切圖（使用模擬的連續噴印取樣紙）。"""

from __future__ import annotations

import json

import numpy as np
import pytest
from pptx import Presentation

from anser_report import counts as ct
from anser_report import strips as st
from anser_report.builder import build_report
from anser_report.cli import main
from anser_report.crop import make_crop
from anser_report.imgio import read_image, to_gray
from anser_report.ingest import ingest
from anser_report.job import Job, JobError
from anser_report.samples import (COUNT_PRINTS, STRIP_ROWS, draw_count_print, page_content, page_counts, page_form,
                                  page_strips, scanify)
from anser_report.template import import_template

NUMBERS = [number for number, *_ in COUNT_PRINTS]
NARROW, AMBIGUOUS, BANDED = "00000043", "00016609", "00035205"    # 被壓扁的、倒過來也是數字的、偏淡有缺線的


@pytest.fixture(scope="module")
def count_page():
    """模擬掃描的連續噴印取樣紙（200 dpi）與各個完整圖形的真實位置。"""
    page, truth = page_counts()
    scan = scanify(page, angle=0.0, seed=5, border=False, jpeg_quality=90)
    return np.asarray(scan), truth


@pytest.fixture(scope="module")
def found(count_page):
    img, _ = count_page
    return ct.find_counts(img, dpi=200.0)


@pytest.fixture()
def count_job(cfg, samples, master):
    """已讀入噴印測試表單（第 1 頁）與連續噴印取樣紙（第 2 頁）、已匯入母片的報告工作區。"""
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="連續噴印", report_id="C001")
    ingest(job, cfg, [samples["strips"], samples["counts"]], log=lambda _: None)
    job.save()
    return cfg, job


def nearest(items, truth):
    cx, cy = truth["center"]
    return min(items, key=lambda item: (item.center[0] - cx) ** 2 + (item.center[1] - cy) ** 2)


# ---------------------------------------------------------------- 偵測、轉正、讀號碼
def test_every_count_print_is_found_and_read(found, count_page):
    items, _ = found
    _, truth = count_page
    assert ct.is_count_page(items)
    for expected in truth:
        item = nearest(items, expected)
        assert abs(item.center[0] - expected["center"][0]) <= 6 and abs(item.center[1] - expected["center"][1]) <= 6
        assert item.number == expected["number"] and item.sure
        assert abs(item.w - expected["width"]) <= 8 and abs(item.h - expected["height"]) <= 5
    # 由上到下、由左到右編號：上半部（倒著印的）排在前面
    assert [item.number for item in items[:3]] == NUMBERS[:3]


def test_upside_down_prints_are_turned_and_tilt_is_measured(found, count_page):
    items, _ = found
    _, truth = count_page
    for expected in truth:
        item = nearest(items, expected)
        assert item.flipped == expected["flipped"]
        tilt = item.angle - (180.0 if item.flipped else 0.0)
        assert tilt == pytest.approx(expected["angle"], abs=0.5)
    img, _ = count_page
    upright = ct.count_image(to_gray(img), nearest(items, truth[0]), pad=6)
    assert ct.read_number(upright)[0] == truth[0]["number"]              # 切出來的圖是正的


def test_number_that_reads_both_ways_keeps_the_leading_zeros(found, count_page):
    """00016609 倒過來是 60991000，一樣讀得通：計數號碼前面補 0，所以取 0 在前面的那一邊。"""
    items, _ = found
    _, truth = count_page
    item = nearest(items, next(t for t in truth if t["number"] == AMBIGUOUS))
    assert item.number == AMBIGUOUS and not item.flipped
    page, _ = page_counts()
    alone = np.asarray(page.crop((800, 960, 1160, 1160)).rotate(180))    # 同一個圖形倒過來放
    (flipped,), _ = ct.find_counts(alone, dpi=200.0)
    assert flipped.number == AMBIGUOUS and flipped.flipped


def test_squeezed_and_faint_prints_are_still_listed(found, count_page):
    """被壓扁的、偏淡又有橫向缺線的（擦拭之前的樣子）都要找得到：後者正是取樣規則指定要截的圖。"""
    items, _ = found
    _, truth = count_page
    narrow = nearest(items, next(t for t in truth if t["number"] == NARROW))
    banded = nearest(items, next(t for t in truth if t["number"] == BANDED))
    assert narrow.shape == "narrow" and banded.shape == "normal"
    assert banded.number == BANDED
    assert all(nearest(items, t).shape == "normal" for t in truth if t["number"] != NARROW)


def test_overlaps_bars_and_handwriting_are_not_listed(found, count_page):
    items, other = found
    _, truth = count_page
    assert other["stacked"] == 1 and other["bar"] == 1                   # 疊在一起的一團、擠成黑塊的一條
    cut = [item for item in items if item.shape == "cut"]
    assert len(cut) == 1 and not cut[0].sure and cut[0].center[0] > 2200  # 超出紙張右緣的那一個
    assert len(items) == len(truth) + 1                                  # 手寫的條件與「擦拭」不算圖形
    assert not any(1150 < item.center[0] < 1450 and 1330 < item.center[1] < 1500 for item in items)


def test_unreadable_print_follows_its_neighbours_orientation():
    """讀不出號碼的圖形分不出正倒：跟最近的、讀得出來的圖形同方向。"""
    from PIL import Image, ImageFilter

    for flipped in (True, False):
        page = Image.new("RGB", (1400, 700), (255, 255, 255))
        draw_count_print(page, 900, 240, "00012351", flipped=flipped, width=70, tone=0)   # 壓扁又糊在一起：讀不出來
        page = page.filter(ImageFilter.GaussianBlur(1.6))
        draw_count_print(page, 400, 200, "00012345", flipped=flipped)
        items, _ = ct.find_counts(np.asarray(page), dpi=200.0)
        assert [item.shape for item in items] == ["normal", "narrow"]
        assert items[0].number == "00012345" and items[0].sure and items[0].flipped == flipped
        assert not items[1].sure and items[1].flipped == flipped
        assert any("目視" in note for note in items[1].notes)


def test_orientation_comes_from_the_print_itself_then_from_the_same_half(monkeypatch):
    """正倒的判斷：自己分得出來的照自己的；分不出來的跟「同一半張紙」最近的那一個（上下距離加重）。"""
    def item(x, y):
        return ct.CountPrint(center=(float(x), float(y)), angle=0.0, w=240, h=100)

    top = item(500, 250)            # 上半張：倒著印，讀得很清楚
    faint = item(1300, 640)         # 下半張：正的，偏淡——號碼沒有把握（0.74），但倒放明顯讀不通
    squeezed = item(500, 600)       # 下半張：被壓扁，兩邊都讀不出來；直線距離離 top 比較近，但和 faint 同一半張
    both_ways = item(1100, 300)     # 上半張：只有 0 和 8，正放倒放都是號碼
    readings = {
        id(top): {False: ("89005500", 0.38, 0.5), True: ("00110082", 0.90, 1.0)},
        id(faint): {False: ("00105040", 0.74, 1.0), True: ("04000000", 0.28, 0.5)},
        id(squeezed): {False: ("77544422", 0.30, 0.5), True: ("77794422", 0.33, 0.25)},
        id(both_ways): {False: ("00008000", 0.90, 1.0), True: ("00080000", 0.91, 1.0)},
    }
    monkeypatch.setattr(ct, "_read_both", lambda it, gray, unit: readings[id(it)])
    items = [top, faint, squeezed, both_ways]
    ct._read_all(items, np.zeros((10, 10), np.uint8), 100.0)
    assert top.flipped and top.sure and top.number == "00110082" and top.angle == 180.0
    assert not faint.flipped and faint.number == "00105040" and not faint.sure      # 沒把握，但方向照自己的
    assert not squeezed.flipped and squeezed.number is None                         # 跟同一半張的 faint，不是跟 top
    assert both_ways.flipped and both_ways.number == "00080000"                     # 跟旁邊的 top 同方向
    assert any("目視" in note for note in faint.notes + squeezed.notes)
    # 整頁都分不出來：取前面的 0 比較多的那一邊
    alone = item(800, 400)
    readings[id(alone)] = {False: ("00008000", 0.90, 1.0), True: ("00080000", 0.91, 1.0)}
    ct._read_all([alone], np.zeros((10, 10), np.uint8), 100.0)
    assert not alone.flipped and alone.number == "00008000"


def test_forms_and_other_prints_are_not_count_pages(samples):
    for make in (page_strips, page_content, page_form):
        page, _ = make()
        items, _ = ct.find_counts(np.asarray(page), dpi=200.0)
        assert not ct.is_count_page(items)
    for index in (1, 2):                                                 # 一般的報告頁
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(str(samples["pdf"]))
        img = np.asarray(pdf[index - 1].render(scale=200 / 72).to_pil().convert("RGB"))
        assert not ct.is_count_page(ct.find_counts(img, dpi=200.0)[0])


def test_digit_templates_tell_every_digit_apart():
    templates = ct.digit_templates()
    assert templates.shape == (10, ct.CELL_H, ct.CELL_W) and float(templates.max()) > 200
    for a in range(10):
        scores = [ct._ncc(templates[a], templates[b]) for b in range(10)]
        assert int(np.argmax(scores)) == a
        assert sorted(scores)[-2] < 0.85                                 # 第二像的也差得夠多


# ---------------------------------------------------------------- 取樣規則
def test_pick_keeps_the_ends_and_spreads_the_rest():
    """以 1 張投影片（8 個）為原則：沒有標註時只取 8 個，不為了多放圖而增加投影片。"""
    numbers = [38 + 5000 * n for n in range(28)]                         # 每 5000 筆取樣一次
    chosen = ct.pick_counts(numbers)
    picked = [c["number"] for c in chosen]
    assert len(picked) == 8 and picked == sorted(picked)
    assert chosen[0] == {"number": numbers[0], "why": "min"} and chosen[-1] == {"number": numbers[-1], "why": "max"}
    assert {c["why"] for c in chosen[1:-1]} == {"spread"}
    gaps = np.diff(picked)
    assert gaps.max() <= 2 * gaps.min()                                  # 平均分配：沒有特別密或特別疏的地方
    assert len(ct.pick_counts(numbers, per_slide=16)) == 16              # 每張放的數目可以調整


def test_pick_takes_the_marked_number_and_the_one_before_it():
    """旁邊寫了擦拭／抽墨的號碼一定要取，它前面的那一個（擦拭前、比較模糊的）也要取；其餘補到 8 個。"""
    numbers = [38, 5217, 10077, 16596, 20174, 25052, 30108, 35118, 40040, 45043, 50066,
               55188, 55194, 55199, 55205, 55238, 55244, 55279, 60470, 65628, 70181, 75133, 80207, 85082,
               90217, 92956, 97840, 100030, 105034, 110082, 115008, 120008, 125014, 130062, 135140]
    chosen = ct.pick_counts(numbers, marked=[55238])
    why = {c["number"]: c["why"] for c in chosen}
    assert len(chosen) == 8
    assert why[38] == "min" and why[135140] == "max" and why[55238] == "marked" and why[55205] == "before"
    picked = sorted(why)
    assert picked.index(55238) == picked.index(55205) + 1                # 兩個排在一起
    below = [n for n in picked if n < 55205]
    above = [n for n in picked if n > 55238]
    assert len(below) == 3 and len(above) == 3                           # 名額依兩段的長度比例分配
    assert max(np.diff(below + [55205])) <= 30000 and max(np.diff([55238] + above)) <= 40000


def test_pick_uses_a_second_slide_only_when_the_required_ones_do_not_fit():
    numbers = list(range(100, 20100, 100))
    marks = [3000, 7000, 11000, 15000]                                   # 最小、最大＋4 個標註與它們的前一個＝10 個
    chosen = ct.pick_counts(numbers, marked=marks)
    why = {c["number"]: c["why"] for c in chosen}
    assert len(chosen) == 16                                             # 一張放不下：用 2 張，第 2 張補滿
    assert sum(1 for reason in why.values() if reason != "spread") == 10
    assert len(ct.pick_counts(numbers, marked=marks[:3])) == 8           # 8 個剛好放得下：1 張
    with pytest.raises(ValueError, match="超過上限"):
        ct.pick_counts(numbers, marked=[1000 * k for k in range(1, 10)])  # 一定要取的有 20 個：先問使用者


def test_pick_skips_unclear_ends_but_keeps_required_ones():
    """最小（最大）的圖形不清楚（被壓扁、工具沒有把握）時改取次小（次大）的；擦拭的與它前一個不論清不清楚都要取。"""
    numbers = list(range(100, 2100, 100))
    blocked = [100, 1000, 1100, 2000]                                    # 例如被壓扁的、工具沒有把握的
    chosen = ct.pick_counts(numbers, marked=[1100], limit=8, blocked=blocked)
    why = {c["number"]: c["why"] for c in chosen}
    assert why[200] == "min" and why[1900] == "max" and 100 not in why and 2000 not in why
    assert why[1100] == "marked" and why[1000] == "before"               # 標註的與它前一個照取，不管它印得好不好
    assert all(n not in blocked for n, reason in why.items() if reason == "spread")
    assert len(chosen) == 8


def test_pick_takes_only_what_is_available_when_sampling_is_sparse():
    """第三個案例的 35°C｜1P/3s（3 秒噴印 1 次）第一次的掃描：29 個完整的圖形只分成 7 次取樣，同一次的號碼只差幾號。
    使用者 2026-12-10：可取的圖不到 8 個時只取可取的數量——不放兩個幾乎一樣的圖（00123160、00123161）湊數。
    （這次掃描少了兩張取樣紙，擦拭前後相差 77843——見 test_pick_flags_a_wipe_gap_over_200。）"""
    numbers = [135990, 135989, 136010, 135976, 136074, 136076, 136078, 136077,
               112787, 112786, 112785, 123160, 123161,
               84412, 84409, 84408, 84414, 93160, 93165, 93166,
               7, 8, 6, 5, 6561, 6553, 6554, 6565, 6555]
    blocked = [135989, 136010, 136076, 112786, 84412, 93160, 93166, 6565]  # 工具沒有把握、沒有核對過的
    chosen = ct.pick_counts(numbers, marked=[84408], blocked=blocked)
    picked = [c["number"] for c in chosen]
    assert len(picked) == 7
    assert picked[0] == 5 and picked[-1] == 136078 and {6565, 84408} <= set(picked)
    assert not ({123160, 123161} <= set(picked))
    gaps = [b - a for a, b in zip(picked, picked[1:]) if (a, b) != (6565, 84408)]
    assert min(gaps) > 1000                                              # 每一個都是不同次的取樣


def test_pick_flags_a_wipe_gap_over_200():
    """使用者 2026-12-10：擦拭前與擦拭後的計數相差超過 200 視為異常。第三個案例的 35°C｜1P/3s 第一次掃描時
    少掃了兩張取樣紙，擦拭（00084408）的前一個變成 00006565（相差 77843）；補掃之後是 00084394（相差 14）。"""
    first = [5, 6, 7, 8, 6553, 6554, 6555, 6561, 6565, 84408, 84409, 84412, 84414, 93160, 93165, 93166,
             112785, 112786, 112787, 123160, 123161, 135976, 135990, 136074, 136076, 136077, 136078]
    chosen = ct.pick_counts(first, marked=[84408])
    marked = next(c for c in chosen if c["why"] == "marked")
    assert marked == {"number": 84408, "why": "marked", "gap": 77843} and ct.wipe_abnormal(marked["gap"])
    assert all("gap" not in c for c in chosen if c["why"] != "marked")
    rescan = sorted(first + [26900, 26908, 35471, 35472, 60621, 60622, 60623, 84390, 84394])
    blocked = [26908, 60621]                                             # 工具沒有把握、被壓扁的
    chosen = ct.pick_counts(rescan, marked=[84408], blocked=blocked)
    why = {c["number"]: c["why"] for c in chosen}
    assert len(chosen) == 8 and why[84394] == "before" and why[5] == "min" and why[136078] == "max"
    assert not any(ct.wipe_abnormal(c.get("gap")) for c in chosen)
    assert next(c["gap"] for c in chosen if c["why"] == "marked") == 14
    assert not ct.wipe_abnormal(ct.WIPE_GAP) and ct.wipe_abnormal(ct.WIPE_GAP + 1) and not ct.wipe_abnormal(None)


def test_pick_with_few_numbers_and_errors():
    assert ct.pick_counts([]) == []
    assert ct.pick_counts([7]) == [{"number": 7, "why": "min"}]
    assert [c["number"] for c in ct.pick_counts([5, 9, 30], limit=16)] == [5, 9, 30]
    with pytest.raises(ValueError, match="不在可用的號碼裡"):
        ct.pick_counts([1, 2, 3], marked=[9])
    with pytest.raises(ValueError, match="超過上限"):
        ct.pick_counts(list(range(1, 40)), marked=[10, 20, 30], limit=4)


def test_slant_of_a_print_is_measured_on_the_crop():
    """手拿著紙去接、紙斜著走：圖形變成平行四邊形，轉正之後字是斜的、4 行左右錯開（切圖只能轉，拉不直）。
    使用者 2026-12-16 要取筆直的圖——先量得出每個圖形的字斜了幾度（正值＝字的上端往右斜），正的、倒的都一樣。"""
    from PIL import Image

    for slant in (0.0, 0.05, -0.1):
        for flipped in (False, True):
            page = Image.new("RGB", (900, 500), (255, 255, 255))
            draw_count_print(page, 450, 250, "00035238", swath=150, slant=slant, flipped=flipped, angle=2.0)
            arr = np.asarray(page)
            item = ct.find_counts(arr)[0][0]
            assert item.number == "00035238" and item.flipped == flipped
            degrees = ct.print_slant(ct.count_image(arr, item, pad=10))
            assert degrees == pytest.approx(np.degrees(np.arctan(slant)), abs=0.6)
    assert [ct.lean_of(d) for d in (0.0, -1.1, 1.7, -2.9, 3.5, -5.7, None)] == [0, 0, 1, 1, 2, 2, 1]
    assert ct.print_slant(np.full((40, 120), 250, np.uint8)) is None      # 空白：量不出來


def test_pick_prefers_straight_prints_near_each_position():
    """使用者 2026-12-16：連續噴印的截圖盡可能取筆直的。平均分配的號碼：等距的位置前後四分之一個間距以內，
    先挑筆直的、再挑略斜的、都歪斜時挑最不斜的；範圍裡沒有就照舊取最接近的。一定要取的（最小、最大、擦拭與它前一個）不換。"""
    numbers, slant = [100, 70100], {100: 6.0, 70100: 5.0}                # 最小、最大都歪斜：照取
    for target in range(10100, 70100, 10000):                            # 等距的位置（間距 10000）
        numbers += [target, target + 1500, target - 2000, target + 3000]
        slant.update({target: 5.7, target + 1500: 0.6, target - 2000: 2.3, target + 3000: 0.0})
    plain = [c["number"] for c in ct.pick_counts(numbers)]
    assert plain == [100] + list(range(10100, 70100, 10000)) + [70100]    # 沒有斜度的資料：和以前一樣
    chosen = ct.pick_counts(numbers, slant=slant)
    picked = [c["number"] for c in chosen]
    assert picked == [100] + [t + 1500 for t in range(10100, 70100, 10000)] + [70100]
    assert chosen[0]["why"] == "min" and chosen[-1]["why"] == "max"      # 歪斜的最小、最大不換
    # 範圍裡只有略斜的與歪斜的：取略斜的；只有歪斜的：照舊取最接近的；範圍外的筆直的不拿來換
    slant.update({t + 1500: 3.6 for t in range(10100, 70100, 10000)})
    assert [c["number"] for c in ct.pick_counts(numbers, slant=slant)][1:-1] == \
        [t - 2000 for t in range(10100, 70100, 10000)]
    slant.update({t - 2000: None for t in range(10100, 70100, 10000)})   # 量不出來的算略斜
    assert [c["number"] for c in ct.pick_counts(numbers, slant=slant)][1:-1] == \
        [t - 2000 for t in range(10100, 70100, 10000)]
    slant.update({t - 2000: 4.0 for t in range(10100, 70100, 10000)})   # 都歪斜：取最不斜的（3.6°）
    assert [c["number"] for c in ct.pick_counts(numbers, slant=slant)][1:-1] == \
        [t + 1500 for t in range(10100, 70100, 10000)]
    slant.update({t + d: 5.7 for t in range(10100, 70100, 10000) for d in (1500, -2000)})
    assert [c["number"] for c in ct.pick_counts(numbers, slant=slant)] == plain   # 一樣斜：照舊取最接近的
    # 擦拭與它前一個不論多斜都取
    marked = ct.pick_counts(numbers, marked=[40100], slant={**slant, 40100: 9.0, 38100: 9.0})
    assert {c["number"]: c["why"] for c in marked}[40100] == "marked"
    assert {c["number"]: c["why"] for c in marked}[38100] == "before"


def test_pick_prefers_straight_prints_when_filling_from_another_sampling():
    """取樣不等距時補「另一次取樣」的圖（等距的位置附近沒有圖：0–40000 只在開頭有取樣）：
    離已取的號碼差不多遠的（相差不到四分之一個間距）裡面也先挑筆直的。"""
    numbers = [0, 1000, 1200, 1500, 40000, 40010, 50000, 52000, 60000, 70000, 80000, 90000, 100000]
    plain = [c["number"] for c in ct.pick_counts(numbers, marked=[40010], limit=8)]
    assert plain == [0, 40000, 40010, 60000, 70000, 80000, 90000, 100000]
    slant = {n: 5.0 for n in numbers}
    slant[50000] = 0.0                                                   # 離已取的 9990（最遠的是 10000）、筆直
    chosen = [c["number"] for c in ct.pick_counts(numbers, marked=[40010], limit=8, slant=slant)]
    assert chosen == [0, 40000, 40010, 50000, 60000, 70000, 80000, 100000]
    slant[52000] = 0.0                                                   # 52000 離已取的 8000：也夠遠，但 50000 更遠
    assert [c["number"] for c in ct.pick_counts(numbers, marked=[40010], limit=8, slant=slant)] == chosen


# ---------------------------------------------------------------- 與工作區整合
def test_detect_job_strips_records_counts(count_job, samples):
    cfg, job = count_job
    result = st.detect_job_strips(job)
    assert [r["kind"] for r in result[1]] == ["nozzle"] * len(STRIP_ROWS)
    records = result[2]
    assert [r["id"] for r in records] == [f"S{n}" for n in range(1, len(records) + 1)]
    assert {r["kind"] for r in records} == {"count"}
    assert sorted(r["number"] for r in records if r["sure"]) == sorted(NUMBERS)
    for record in records:
        assert record["front"] is None and record["full"] and "check" not in record
        assert all(value is None for value in record["parts"].values())
        assert len(record["pivot"]) == 2 and record["shape"] in ct.SHAPES
    assert [r["flipped"] for r in records[:3]] == [True, True, True]
    assert job.page(2)["count_other"] == {"bar": 1, "stacked": 1, "smear": 0}
    assert "count_other" not in job.page(1)
    # 計數噴印不影響噴嘴測試圖形：和只有噴印測試表單時算出來的一樣
    nozzle_only = st.find_strips(read_image(samples["strips"]), dpi=200.0, finish=False)
    assert job.data["strip_reference"] == {k: round(v, 4) for k, v in st.reference_of(nozzle_only).items()}
    saved = json.loads((job.work / "job.json").read_text(encoding="utf-8"))
    assert [r["kind"] for r in saved["pages"][1]["strips"]] == ["count"] * len(records)


def test_crop_count_print_is_upright(count_job):
    cfg, job = count_job
    records = st.detect_job_strips(job)[2]
    for record in records:
        if not record["sure"]:
            continue
        crop = make_crop(job, cfg, 2, strip=record["id"])                # 預設整條
        assert crop["kind"] == "strip" and crop["region"] == f"{record['id']}-full"
        arr = read_image(job.root / crop["file"])
        assert arr.shape[:2] == (crop["height"], crop["width"])
        assert ct.read_number(to_gray(arr))[0] == record["number"]       # 倒著印的也轉正了
        gray = to_gray(arr)
        assert gray[:2].min() > 150 and gray[-2:].min() > 150 and gray[:, :2].min() > 150 and gray[:, -2:].min() > 150
        if record["flipped"]:
            assert crop["rotated"] == pytest.approx(180.0, abs=5.0)
    with pytest.raises(JobError, match="計數噴印.*只有整條"):
        make_crop(job, cfg, 2, strip=1, part="front")
    # 工具把正倒判反的時候：flip 再轉 180°（只有計數噴印可以用）
    record = next(r for r in records if r["sure"] and r["shape"] == "normal")
    plain = make_crop(job, cfg, 2, strip=record["id"])
    upright = read_image(job.root / plain["file"])
    turned = make_crop(job, cfg, 2, strip=record["id"], flip=True)
    assert turned["region"] == f"{record['id']}-full-flip" and turned["file"] != plain["file"]
    arr = read_image(job.root / turned["file"])
    assert arr.shape == upright.shape
    assert abs(turned.get("rotated", 0.0) - plain.get("rotated", 0.0)) == pytest.approx(180.0, abs=0.01)
    assert ct.read_number(to_gray(arr)[::-1, ::-1].copy())[0] == record["number"]     # 轉回來就是原來的號碼
    with pytest.raises(JobError, match="flip.*計數噴印"):
        make_crop(job, cfg, 1, strip=1, part="front", flip=True)
    with pytest.raises(JobError, match="flip.*計數噴印"):
        make_crop(job, cfg, 2, region="page", flip=True)


def test_count_overlay_sheet_and_cli(count_job, capsys):
    cfg, job = count_job
    assert main(["strips", "-r", "C001"]) == 0
    out = capsys.readouterr().out
    assert "第 2 頁｜計數噴印 9 個" in out and out.count("計數噴印 號碼") == 9
    assert "倒著印（已轉 180°）" in out and "壓扁" in out and "超出紙張" in out
    assert "疊在一起 1 處、擠成黑塊 1 處" in out
    assert "00000038–00035238" in out and "anser-report pick" in out
    assert (job.work / "strips" / "p002.png").is_file()
    sheet = read_image(job.work / "strips" / "counts_p002.png")
    assert sheet.shape[0] > 300 and sheet.shape[1] > 900
    assert not (job.work / "strips" / "counts_p001.png").exists()
    assert main(["status", "-r", "C001"]) == 0
    assert "計數噴印 號碼 00000038" in capsys.readouterr().out


def test_pick_command_follows_the_sampling_rule(count_job, capsys):
    """2026-12-17 起的取樣規則（初始／最終各在 50 筆的區間裡取最工整的；擦拭前不取擦拭那一頁）。"""
    cfg, job = count_job
    records = st.detect_job_strips(job)[2]
    by_number = {r["number"]: r["id"] for r in records if r["number"]}
    assert main(["pick", "-r", "C001", "--limit", "5"]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()[:2].rstrip(".").isdigit()]
    assert 3 <= len(lines) <= 5                                           # 其餘照舊平均分配（緊挨著的不湊數）
    assert "00000038" in lines[0] and "初始噴印" in lines[0]                # 38–88 之間只有 00000038
    assert "00035238" in lines[-1] and "最終噴印" in lines[-1]
    assert NARROW not in "".join(lines[1:-1])                            # 被壓扁的不會被自動挑到
    refs = json.loads(out.split("規格片段（依序）：", 1)[1].splitlines()[0])
    assert refs[0] == {"page": 2, "strip": int(by_number["00000038"][1:]), "part": "full"}
    assert (job.work / "strips" / "pick.png").is_file()
    # 模擬的取樣紙只有一張：擦拭前（原本的擦拭前 ±30 筆）都在擦拭那一頁——放寬也不取那一頁，停下來問使用者
    assert main(["pick", "-r", "C001", "--mark", "35238", "--limit", "5"]) != 0
    assert "先問使用者" in capsys.readouterr().err
    # 目視核對後更正號碼、排除不要的圖形
    target = by_number["00016609"]
    assert main(["pick", "-r", "C001", "--set", f"2:{target}=00016600", "--skip", f"2:{by_number['00016596']}"]) == 0
    out = capsys.readouterr().out
    assert "00016600" in out and "00016609" not in out and "00016596" not in out
    assert main(["pick", "-r", "C001", "--mark", "99999999"]) != 0
    assert "不在可用的號碼裡" in capsys.readouterr().err
    # 總覽圖上是倒的（工具把正倒判反）：--flip 會在規格片段加上 "flip": true
    first = by_number["00000038"]
    assert main(["pick", "-r", "C001", "--limit", "4", "--flip", f"2:{first}"]) == 0
    refs = json.loads(capsys.readouterr().out.split("規格片段（依序）：", 1)[1].splitlines()[0])
    assert refs[0] == {"page": 2, "strip": int(first[1:]), "part": "full", "flip": True}
    assert all("flip" not in ref for ref in refs[1:])


def test_pick_command_takes_the_straight_print_near_the_position(cfg, master, tmp_path, capsys):
    """使用者 2026-12-16：連續噴印截圖時盡可能取筆直的。等距的位置（00005050）最接近的 00005000 是斜的
    （紙斜著走），附近的 00005600 是直的——取 00005600；印出每一個的斜度與合計。"""
    from PIL import Image

    page = Image.new("RGB", (2339, 1654), (255, 255, 255))
    for number, cx, cy, slant in (("00000100", 400, 400, 0.0), ("00005000", 1100, 400, 0.12),
                                  ("00005600", 1800, 400, 0.0), ("00010000", 700, 1200, 0.0)):
        draw_count_print(page, cx, cy, number, slant=slant)
    path = tmp_path / "slanted.png"
    page.save(path, dpi=(200, 200))
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="連續噴印", report_id="C002")
    ingest(job, cfg, [path], log=lambda _: None)
    job.save()
    records = {r["number"]: r for r in st.detect_job_strips(job)[1] if r["kind"] == "count"}
    assert all(records[n]["sure"] for n in ("00005000", "00005600"))     # 兩個都是可以取的圖
    assert main(["pick", "-r", "C002", "--limit", "3", "--per-slide", "3"]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()[:2].rstrip(".").isdigit()]
    assert [line.split("｜")[0].split()[-1] for line in lines] == ["00000100", "00005600", "00010000"]
    assert all("筆直" in line for line in lines)
    assert "字的斜度：筆直 3 個" in out
    assert ct.lean_of(ct.print_slant(st.strip_image(job, job.load_page(1), 1, records["00005000"]["id"],
                                                   "full")[0])) == 2


def test_count_prints_in_table_cells_share_one_size(count_job):
    """連續噴印頁：圖形長短不一（紙張移動的快慢不同），指定同一個尺寸後一樣大。"""
    cfg, job = count_job
    found = st.detect_job_strips(job)[2]
    records = [r for r in found if r["sure"] and r["shape"] == "normal"]
    assert len(records) >= 6 and len({(r["full"]["bbox"][2] - r["full"]["bbox"][0]) // 10 for r in records}) > 1
    rows = [["計數", "噴印", "計數", "噴印"]]
    for left, right in zip(records[0::2], records[1::2]):
        rows.append([left["number"], {"page": 2, "strip": left["id"], "part": "full", "size": "count"},
                     right["number"], {"page": 2, "strip": right["id"], "part": "full", "size": "count"}])
    spec = {
        "options": {"image_sizes": {"count": ["5cm", "2.1cm"]}},
        "slides": [{"layout": "只有標題", "placeholders": {"title": "Continuous Printing"}, "extras": [
            {"box": ["1.5cm", "4cm", "17cm", "12cm"],
             "table": {"rows": rows, "col_widths": [3, 5.5, 3, 5.5], "row_height": "2.5cm"}}]}],
    }
    result = build_report(cfg, spec, job=job)
    assert not result.warnings
    slide = Presentation(str(result.path)).slides[0]
    pictures = [s for s in slide.shapes if s.shape_type is not None and s.shape_type.name == "PICTURE"]
    assert len(pictures) == 2 * (len(rows) - 1)
    assert {(p.width, p.height) for p in pictures} == {(1800000, 756000)}
    # 被壓扁的圖形硬拉成一樣大會明顯變形：build 會提醒（所以挑圖時不挑壓扁的）
    narrow = next(r for r in found if r["shape"] == "narrow")
    spec["slides"][0]["extras"][0]["table"]["rows"] = [
        ["計數", "噴印"], [narrow["number"], {"page": 2, "strip": narrow["id"], "part": "full", "size": "count"}]]
    spec["slides"][0]["extras"][0]["table"]["col_widths"] = [3, 5.5]
    assert any("長寬比" in warning for warning in build_report(cfg, spec, job=job).warnings)


# ---------------------------------------------------------------- 分組：一份掃描檔裡有好幾個噴印條件
def _sheets(first, spans, header_at=0, ink=0.0):
    """模擬一個噴印條件的取樣紙：依掃描順序的號碼範圍，表頭（藍筆 3.3‰）在第 header_at 張。"""
    return [{"page": first + k, "lo": lo, "hi": hi, "ink": 3.3 if k == header_at else ink}
            for k, (lo, hi) in enumerate(spans)]


DOWN = [(135047, 136273), (120053, 124074), (110060, 115141), (101284, 105163), (90857, 95858),
        (80725, 85712), (70693, 75728), (61059, 65815), (50142, 55219), (40099, 45085), (30109, 38475),
        (20053, 25170), (10022, 15046), (35, 5053)]                       # 第二個案例：掃描順序由大到小


def test_groups_follow_the_counter_and_the_header():
    pages = _sheets(13, DOWN[:1] + DOWN[2:]) + _sheets(28, DOWN)         # 兩個條件都由大到小，表頭在第一頁
    pages[8]["ink"] = 0.6                                                # 只寫了「擦拭」：不是表頭
    groups = ct.group_count_pages(pages)
    assert [(g["pages"][0], g["pages"][-1]) for g in groups] == [(13, 25), (28, 41)]
    assert [g["header"] for g in groups] == [[13], [28]]
    assert [g["order"] for g in groups] == ["down", "down"]
    assert groups[1]["lo"] == 35 and groups[1]["hi"] == 136273
    assert all(not g["doubt"] for g in groups)
    # 換了掃描順序（由小到大）、表頭在最後一頁：一樣分得出來
    up = _sheets(100, DOWN[::-1], header_at=len(DOWN) - 1)
    groups = ct.group_count_pages(_sheets(1, DOWN) + up)
    assert [(g["pages"][0], g["pages"][-1], g["order"]) for g in groups] == [(1, 14, "down"), (100, 113, "up")]
    assert all(not g["doubt"] for g in groups)
    # 三個條件，中間那個沒有表頭、也有讀不到號碼的頁
    third = _sheets(200, DOWN, header_at=-1)
    third[5].update(lo=None, hi=None)
    groups = ct.group_count_pages(_sheets(1, DOWN) + third + _sheets(300, DOWN))
    assert [(g["pages"][0], g["pages"][-1]) for g in groups] == [(1, 14), (200, 213), (300, 313)]
    assert any("沒有找到" in d for d in groups[1]["doubt"]) and any("讀不到號碼" in d for d in groups[1]["doubt"])
    assert groups[1]["unread"] == [205]


def test_groups_without_header_ink_and_ambiguous_borders_are_flagged():
    later = [(lo + 2000, hi + 2000) for lo, hi in DOWN]                  # 第二個條件印得比較多
    gray = [dict(p, ink=None) for p in _sheets(1, DOWN[::-1]) + _sheets(20, later)]
    groups = ct.group_count_pages(gray)                                  # 由小到大接著由大到小：交界那頁兩邊都說得通
    assert len(groups) == 2 and all(any("灰階" in d for d in g["doubt"]) for g in groups)
    assert any("也可能屬於相鄰的另一組" in d for g in groups for d in g["doubt"])
    # 有表頭就分得清楚：第二組的第一頁是表頭
    groups = ct.group_count_pages(_sheets(1, DOWN[::-1], header_at=13) + _sheets(20, later))
    assert [(g["pages"][0], g["pages"][-1]) for g in groups] == [(1, 14), (20, 33)]
    assert not any(g["doubt"] for g in groups)
    assert ct.group_count_pages([]) == []


def test_a_condition_may_have_a_header_at_both_ends():
    # 第三個案例：第一頁寫完整的條件，最後一張取樣紙上又寫了一個小表頭；號碼接得起來 → 同一組，但要確認
    both = _sheets(61, DOWN)
    both[-1]["ink"] = 1.5
    groups = ct.group_count_pages(_sheets(42, DOWN[:4]) + both + _sheets(80, DOWN))
    assert [(g["pages"][0], g["pages"][-1]) for g in groups] == [(42, 45), (61, 74), (80, 93)]
    assert groups[1]["header"] == [61, 74]
    assert any("都像寫著噴印條件的表頭" in d for d in groups[1]["doubt"])
    assert not groups[0]["doubt"] and not groups[2]["doubt"]
    # 兩張表頭的號碼接不起來（最後一張讀不到號碼）：不併成一組
    both[-1].update(lo=None, hi=None)
    groups = ct.group_count_pages(both)
    assert [g["header"] for g in groups] == [[61], [74]]
    # 一段的中間出現表頭：仍然是換了條件
    middle = _sheets(1, DOWN)
    middle[6]["ink"] = 3.3
    assert ct.group_count_pages(middle)[0]["pages"][-1] == 6


def test_handwriting_tells_a_header_from_a_mark(count_page):
    img, _ = count_page
    assert ct.handwriting(img) >= ct.HEADER_INK                          # 左上角手寫噴印條件＋「擦拭」
    blank = img.copy()
    blank[:] = 245
    assert ct.handwriting(blank) == 0.0
    assert ct.handwriting(to_gray(img)) is None                          # 灰階：分不出筆色


def test_split_command_lists_each_condition(count_job, capsys):
    cfg, job = count_job
    assert main(["split", "-r", "C001"]) == 0
    out = capsys.readouterr().out
    assert "不是連續噴印取樣紙的頁（不分組）：第 1 頁" in out
    assert "分組結果：1 個噴印條件" in out and "第 1 組：第 2–2 頁" in out and "表頭在第 2 頁" in out
    assert "anser-report pick -p 2-2" in out
    assert (job.work / "strips" / "split.png").is_file()
    assert main(["split", "-r", "C001", "-p", "1"]) != 0
    assert "沒有連續噴印的取樣紙" in capsys.readouterr().err


def test_pick_command_large_text_takes_six_per_slide(count_job, capsys):
    """大字（單行、字體較大）的連續噴印：每頁 6 個、最多 12 個（使用者 2026-12-10）。"""
    cfg, job = count_job
    st.detect_job_strips(job)
    assert main(["pick", "-r", "C001", "--text", "large"]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()[:2].rstrip(".").isdigit()]
    assert "1 張投影片 6 個" in out and "上限 12 個" in out
    # 模擬頁只有 8 個號碼，而且 00000038／00000041、00016596／00016609 各是同一次取樣：
    # 可取的只有 4 個，不放幾乎一樣的圖湊到 6 個（使用者 2026-12-10）
    assert len(lines) == 4 and "只取到 4 個" in out
    assert not any("00000041" in line or "00016609" in line for line in lines)   # 只會列在「其他候選」裡
    assert main(["pick", "-r", "C001"]) == 0
    out = capsys.readouterr().out
    assert "1 張投影片 8 個" in out and "上限 16 個" in out
