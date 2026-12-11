"""乾燥時間（Dry Time；水性的類型）：擦拭圖形的偵測、方向、切圖、判定、讀數與排法。

使用者 2026-12-11 的說明：黃色底材的紙＝牛皮紙（kraft paper），白色底材＝銅板紙（copper paper）；
圖形旁邊寫 B＝Baseline（初始圖形），3s、5s、10s…＝噴印後過 n 秒擦拭的樣子；圖形都截下來放進報告；
最大的秒數才是合格的（3s、5s、10s → 10 秒）；報告上的單位寫 sec。
之後使用者不會說明掃描檔是什麼測試——工具要自己認出乾燥時間的頁。

模擬頁（``samples.page_wipes``）：白紙上 5 個（3 個倒著印、被抹開），牛皮紙上 4 個（都沒有抹開）。
"""

from __future__ import annotations

import copy
import re

import numpy as np
import pytest
from PIL import Image

from anser_report import classify as C
from anser_report import compose as P
from anser_report import flow
from anser_report import strips as st
from anser_report import testtypes as T
from anser_report import wipes as W
from anser_report.cli import main
from anser_report.crop import make_crop
from anser_report.imgio import read_image, to_gray
from anser_report.ingest import ingest
from anser_report.job import Job, JobError
from anser_report.readings import ReadingsError, normalize
from anser_report.samples import (PAGE_H, PAGE_W, WIPE_ROWS, draw_wipe_print, page_content, page_counts,
                                  page_counts_large, page_strips, page_wipes, scanify)
from anser_report.template import import_template


def scanned(page: Image.Image, seed: int = 20) -> np.ndarray:
    return np.asarray(scanify(page, angle=0.0, seed=seed, border=False, jpeg_quality=90))


@pytest.fixture(scope="module")
def white_page():
    page, truth = page_wipes("white")
    return scanned(page), truth


@pytest.fixture(scope="module")
def kraft_page():
    page, truth = page_wipes("kraft")
    return scanned(page, seed=21), truth


@pytest.fixture()
def dry_job(cfg, samples, master):
    """Working Frequency 的圖文噴印（第 1 頁）、白紙上的擦拭圖形（第 2 頁）、牛皮紙上的（第 3 頁）、小字的取樣紙（第 4 頁）。"""
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="乾燥時間", report_id="D001")
    ingest(job, cfg, [samples["content"], samples["wipes"], samples["wipes_kraft"], samples["counts"]],
           log=lambda _: None)
    job.save()
    return cfg, job


def nearest(items, truth):
    cx, cy = truth["center"]
    return min(items, key=lambda item: (item.center[0] - cx) ** 2 + (item.center[1] - cy) ** 2)


# ---------------------------------------------------------------- 偵測：位置、方向、抹開多長、紙的底色
def test_wipes_are_found_turned_and_measured(white_page):
    img, truth = white_page
    found = W.find_wipes(img, 200.0)
    assert len(found) == len(truth) == 5
    for real in truth:
        item = nearest(found, real)
        x0, y0, x1, y1 = real["body"]
        assert item.flipped == real["flipped"]                       # 倒著印的要認出來（切圖時轉 180°）
        assert abs(item.core.w - (x1 - x0)) <= 8 and abs(item.core.h - (y1 - y0)) <= 5
        assert abs(item.center[0] - (x0 + x1) / 2) <= 6 and abs(item.center[1] - (y0 + y1) / 2) <= 6
        assert item.paper == "white"
        assert item.smeared == (real["smear"] >= 0.2)                # 抹開的看得出來，沒抹開的不會被當成抹開
        # 切圖的範圍：本體連同灰影都在裡面，上下左右留一點邊
        assert item.full.x0 < item.core.x0 and item.full.x1 > item.core.x1
        assert item.full.y0 < item.core.y0 and item.full.y1 > item.core.y1
        if not real["flipped"]:
            assert abs(item.angle - real["angle"]) <= 0.5            # 歪的會量出角度（切圖時轉正）
    # 抹得越長，量到的灰影越長；切圖的範圍也跟著變長（報告上用同一個比例尺顯示）
    smeared = sorted((real["smear"], nearest(found, real)) for real in truth if real["smear"])
    assert [round(item.smear, 2) for _, item in smeared] == sorted(round(item.smear, 2) for _, item in smeared)
    assert smeared[-1][1].full.w > smeared[0][1].full.w > nearest(found, truth[-1]).full.w


def test_wipes_on_kraft_paper(kraft_page):
    img, truth = kraft_page
    found = W.find_wipes(img, 200.0)
    assert len(found) == len(truth) == 4
    assert {item.paper for item in found} == {"kraft"}               # 有底色的紙（黃色底材＝牛皮紙）
    assert not any(item.flipped or item.smeared for item in found)   # 牛皮紙的紋路不算灰影
    tilted = nearest(found, truth[1])
    assert abs(tilted.angle - truth[1]["angle"]) <= 0.5


@pytest.mark.parametrize("make", [page_content, page_strips, page_counts, page_counts_large])
def test_other_prints_are_not_wipes(make):
    """Working Frequency 的圖文噴印尾端也是 QR code＋實心區塊＋條碼（前面多了 ABC）：不可以被當成擦拭圖形。"""
    page = make()[0]
    assert W.find_wipes(scanned(page, seed=4), 200.0) == []


def test_one_inch_speed_prints_are_not_wipes():
    """一吋速度噴印（Working Frequency 的加測）圖形一樣是 QR code＋實心區塊＋條碼，但高度是一吋：不算。"""
    page = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
    for n in range(4):
        draw_wipe_print(page, 300, 300 + n * 330, swath=200, seed=n, label=f"{n + 5}K")
    assert W.find_wipes(scanned(page), 200.0) == []


def test_a_single_look_alike_is_not_a_wipe_page(white_page):
    """一頁至少要有兩個擦拭圖形才算；別的實心區塊（噴嘴測試圖形…）還在頁面上時也不算。"""
    img, _ = white_page
    found = W.find_wipes(img, 200.0)
    assert W.is_wipe_page(found) and not W.is_wipe_page(found[:1]) and not W.is_wipe_page([])
    outside = W.Box(1200, 1800, 1290, 1900)                          # 不在任何一個擦拭圖形裡的實心區塊
    assert not W.is_wipe_page(found, [outside])
    cx, cy = (int(v) for v in found[0].center)
    assert W.is_wipe_page(found, [W.Box(cx - 40, cy - 45, cx + 40, cy + 45)])         # 擦拭圖形自己的實心區塊不算「別的」


# ---------------------------------------------------------------- 整份報告：紀錄、切圖
def test_job_records_wipes_without_touching_other_pages(dry_job, samples):
    cfg, job = dry_job
    result = st.detect_job_strips(job)
    content, white, kraft, counts = result[1], result[2], result[3], result[4]
    assert {r["kind"] for r in content} == {"content"} and len(content) == len(samples["truth"]["content"])
    assert {r["kind"] for r in counts} == {"count"}                  # 別的頁和以前一樣
    assert [r["kind"] for r in white] == ["wipe"] * 5 and [r["kind"] for r in kraft] == ["wipe"] * 4
    assert [r["id"] for r in white] == ["S1", "S2", "S3", "S4", "S5"]                 # 由上到下編號
    rows = WIPE_ROWS["white"]
    assert [r["flipped"] for r in white] == [bool(options.get("flipped")) for _, options in rows]
    assert [r["smeared"] for r in white] == [bool(options.get("smear")) for _, options in rows]
    assert {r["paper"] for r in white} == {"white"} and {r["paper"] for r in kraft} == {"kraft"}
    # 只有這兩頁的紀錄：圖文噴印的那一頁重跑一次，結果和沒有擦拭圖形的報告一樣
    alone = Job.create(cfg, title="只有圖文噴印", report_id="D002")
    ingest(alone, cfg, [samples["content"]], log=lambda _: None)
    assert st.detect_job_strips(alone)[1] == content


def test_crop_of_a_wipe_is_upright_and_whole(dry_job):
    cfg, job = dry_job
    records = st.detect_job_strips(job)[2]
    widths, heights = [], set()
    for record in records:
        crop = make_crop(job, cfg, 2, strip=record["id"], part="full")
        gray = to_gray(read_image(job.root / crop["file"]))
        dark = (gray < 110).mean(axis=0)
        solid = np.flatnonzero(dark > 0.6)                           # 實心區塊：幾乎整個高度都是墨跡的那幾直行
        assert solid.size and solid.mean() < 0.42 * gray.shape[1]    # 轉正之後 QR code、實心區塊在左邊
        assert (gray[:, :3] > 180).mean() > 0.9 and (gray[:, -3:] > 150).mean() > 0.9      # 兩端留了邊，沒有切到圖形
        widths.append(gray.shape[1])
        heights.add(gray.shape[0])
    assert max(heights) - min(heights) <= 3                          # 每個圖形的高度一樣
    assert widths[0] > widths[1] > widths[2] > widths[4]             # 抹得越長，切圖越長（高度一樣）
    with pytest.raises(JobError, match="只有整條"):                   # 擦拭圖形沒有「前段」
        make_crop(job, cfg, 2, strip="S1", part="front")


def test_strips_command_lists_wipes(dry_job, capsys):
    cfg, job = dry_job
    assert main(["strips", "-r", "D001", "-p", "2-3"]) == 0
    out = capsys.readouterr().out
    assert "擦拭圖形 5 個" in out and "擦拭圖形 4 個" in out
    assert "倒著印" in out and "被抹開" in out and "牛皮紙" in out
    assert (job.work / "strips" / "p002.png").exists()


# ---------------------------------------------------------------- 判定：水性的類型自己認出乾燥時間
def test_classify_knows_dry_time_only_for_water_based_types(dry_job):
    cfg, job = dry_job
    st.detect_job_strips(job)

    def judge(page, test_type):
        record = job.page(page)
        return C.classify_page(job.load_page(page), float(record.get("dpi") or 200.0), record["strips"],
                               record.get("count_other"), test_type=T.get(test_type))["result"]

    for name in (T.WATER_HALF, T.WATER_ONE):
        for page in (2, 3):
            result = judge(page, name)
            assert result["test"] == "dry" and result["sure"], result
        assert judge(1, name)["test"] == "wf"                        # 圖文噴印的頁照舊是 Working Frequency
    assert judge(4, T.WATER_HALF)["test"] == "cp"
    for name in (T.SOLVENT_HALF, T.SOLVENT_ONE):                     # 溶劑的類型沒有乾燥時間：不是這個類型的紙本
        assert judge(2, name)["test"] is None and judge(3, name)["test"] is None
        assert C.DRY not in C.tests_for(T.get(name))
    assert C.DRY in C.tests_for(T.get(T.WATER_HALF)) and C.DRY in C.tests_for(T.get(T.WATER_ONE))
    assert C.DRY not in C.TESTS                                      # 已交付報告（溶劑半吋）的條件表不變
    features = job.page(3).get("classify", {}).get("features") or C.page_features(
        job.load_page(3), 200.0, job.page(3)["strips"], None)
    assert features["strips"]["wipe"] == 4 and features["wipe_kraft"] == 4


def test_classify_rules_document_dry_time():
    text = C.rules_markdown()
    assert "乾燥時間（Dry Time）" in text and "擦拭圖形" in text and "牛皮紙" in text


# ---------------------------------------------------------------- 讀數檔
def dry_readings() -> dict:
    return {
        "schema": "anser-report/readings@1", "test_type": T.WATER_HALF, "ink": "Test ink", "cartridge": "TEST308",
        "models": {"X1": "8.47V 1.9us"},
        "pages": {"1": "dry", "2-4": "dry"},
        "dry": {"tests": [
            {"model": "X1", "paper": "牛皮紙", "page": 1, "prints": [["B", 1], ["3s", 2], ["3s", 3], ["3s", 4]]},
            # 同一個秒數有好幾個圖形時，選來放進報告的那一個標「代表」（模糊最明顯的；Baseline 是最清楚的）
            {"model": "X1", "paper": "銅板紙", "page": 2,
             "prints": [["3s", 1], ["3s", 2, "代表"], ["5s", 3, "代表"], ["5s", 4], ["B", 5]]},
            {"model": "X1", "paper": "銅板紙", "page": 3,
             "prints": [["30s", 1, "代表"], ["30s", 2], ["20s", 3], ["20s", 4, "代表"], ["10s", 5, "代表"], ["10s", 6]]},
            {"model": "X1", "paper": "銅板紙", "page": 4, "prints": [["B", 1, "代表"], ["50s", 2], ["60s", 3], ["60s", 4]]},
        ]},
    }


def test_readings_keep_marks_as_written():
    tests = normalize(dry_readings())["dry"]["tests"]
    assert [t["paper"] for t in tests] == ["牛皮紙", "銅板紙", "銅板紙", "銅板紙"]
    assert tests[0]["prints"][0] == {"mark": "B", "strip": 1, "seconds": None}        # B＝Baseline：沒有秒數
    assert tests[2]["prints"][0] == {"mark": "30s", "strip": 1, "seconds": 30, "pick": True}      # 標了「代表」
    assert tests[2]["prints"][1] == {"mark": "30s", "strip": 2, "seconds": 30}


@pytest.mark.parametrize("change, message", [
    (lambda r: r["dry"]["tests"][0].update(paper="白紙"), "paper 要寫 銅板紙／牛皮紙"),          # 別種紙先問使用者
    (lambda r: r["dry"]["tests"][0]["prints"].__setitem__(1, ["3sec", 2]), "標記照紙本寫"),       # 照紙本寫 3s，單位由報告加
    (lambda r: r["dry"]["tests"][0]["prints"].__setitem__(1, ["3s", 1]), "重複的圖形編號"),
    (lambda r: r["dry"]["tests"][0].update(prints=[]), "prints 是空的"),
    (lambda r: r["dry"]["tests"][0]["prints"].__setitem__(1, "3s"), r"要寫成 \[標記, 第幾個圖形\]"),
    (lambda r: r["dry"]["tests"][0]["prints"].__setitem__(1, ["3s", 2, "最模糊"]), "第三項只能寫「代表」"),
    (lambda r: r["dry"]["tests"][0].update(model="U2 ProS"), "models"),
    (lambda r: r["dry"]["tests"].pop(), "第 4 頁分到 dry，但沒有用在報告裡"),
    (lambda r: r.update(test_type=T.SOLVENT_HALF), "沒有這個測試項目"),                         # 溶劑的類型不測乾燥時間
])
def test_dry_readings_are_checked(change, message):
    raw = dry_readings()
    change(raw)
    with pytest.raises(ReadingsError, match=message):
        normalize(raw)


# ---------------------------------------------------------------- 排法與結論
def tables(node) -> list[dict]:
    if isinstance(node, dict):
        return ([node["table"]] if isinstance(node.get("table"), dict) else []) + \
            [t for value in node.values() for t in tables(value)]
    if isinstance(node, list):
        return [t for value in node for t in tables(value)]
    return []


def titles(spec: dict) -> list[str]:
    return [s.get("fields", {}).get("標題", s["type"]) for s in spec["slides"]]


def cells(table: dict) -> list:
    return [cell for row in table["rows"] for cell in row]


def test_dry_time_is_the_largest_seconds_in_sec():
    """使用者 2026-12-11：最大的秒數才是合格的；報告上的單位寫 sec，不寫 s。"""
    spec, found = P.compose(normalize(dry_readings()))
    assert found["Dry Time｜銅板紙｜X1"] == "60 sec" and found["Dry Time｜牛皮紙｜X1"] == "3 sec"
    raw = dry_readings()
    raw["dry"]["tests"] = raw["dry"]["tests"][:2]                    # 銅板紙只做到 5s
    raw["pages"] = {"1-2": "dry"}
    assert P.compose(normalize(raw))[1]["Dry Time｜銅板紙｜X1"] == "5 sec"
    text = P.spec_text(spec)
    assert not re.search(r'"\d+ ?s"', text) and '"60 sec"' in text   # 規格裡沒有「3s」這種寫法


def dry_columns(slide: dict) -> tuple[list[str], list[list[str]], list[list[dict]]]:
    """Dry Time 那一頁的表：回傳 (表頭, 各欄由上到下的標記, 各欄由上到下的圖片)。"""
    table = tables(slide)[0]
    header, body = table["rows"][0], table["rows"][1:]
    pairs = len(header) // 2
    labels = [[row[2 * k]["text"] for row in body if row[2 * k] is not None] for k in range(pairs)]
    images = [[row[2 * k + 1] for row in body if row[2 * k] is not None] for k in range(pairs)]
    return header, labels, images


def test_one_table_per_machine_top_to_bottom():
    """使用者 2026-12-11 看過第五版後：由 Baseline 開始依序往下呈現（不是左右左右）；同一隻卡匣的好幾張紙合成一個序列；
    最大的秒數全部的圖都放，前面的秒數選一個做代表；牛皮紙跟銅板紙放在同一個表格、分成兩個欄。"""
    spec, _ = P.compose(normalize(dry_readings()))
    assert titles(spec)[1:] == ["結論", "Dry Time｜X1", "測試總覽", "結束"]            # 兩種紙在同一頁
    header, labels, images = dry_columns(spec["slides"][2])
    assert header == ["擦拭時間", "銅板紙（Copper paper）", "擦拭時間", "牛皮紙（Kraft paper）"]
    # 銅板紙：三張紙（第 2–4 頁）合成一個序列；60 sec 是最大的秒數，兩個都放，其餘各一個
    assert labels[0] == ["Baseline", "3 sec", "5 sec", "10 sec", "20 sec", "30 sec", "50 sec", "60 sec", "60 sec"]
    assert [(i["page"], i["strip"]) for i in images[0]] == [(4, 1), (2, 2), (2, 3), (3, 5), (3, 4), (3, 1), (4, 2),
                                                           (4, 3), (4, 4)]           # 代表＝讀數檔標的那一個
    # 牛皮紙：最大的秒數就是 3 sec，三個都放
    assert labels[1] == ["Baseline", "3 sec", "3 sec", "3 sec"]
    assert [(i["page"], i["strip"]) for i in images[1]] == [(1, 1), (1, 2), (1, 3), (1, 4)]
    # 圖形等比例放進同一個方框、靠左：抹開的灰影長短不一，不可以把抹開的圖形壓扁
    assert all(i["part"] == "full" and i["size"] == "wipe" and i["fit"] == "contain" and i["align"] == "left"
               for column in images for i in column)
    assert spec["options"]["image_sizes"]["wipe"] == P.WIPE_SIZE
    body = tables(spec["slides"][2])[0]["rows"][1:]
    assert len(body) == 9 and body[4][2:] == [None, None]            # 牛皮紙只有 4 列：下面留空
    info, result = tables(spec["slides"][2])[1]["rows"], tables(spec["slides"][2])[2]["rows"]
    assert ["Fire Parameter", "8.47V 1.9us"] in info                 # 紙本沒寫參數：用這一份報告 models 的
    assert not any(row[0] in ("Testing Date", "Cartridge") for row in info)           # 紙本沒有的不寫
    assert result[0] == ["底材", "Dry Time"]
    assert [(row[0], row[1]["text"]) for row in result[1:]] == [("銅板紙", "60 sec"), ("牛皮紙", "3 sec")]


def test_representative_must_be_chosen_by_eye():
    """使用者 2026-12-11：代表取模糊最明顯的，Baseline 取最清楚的。哪一個最模糊要看圖——
    同一個秒數有好幾個圖形而讀數檔沒有標「代表」時停下來，不替人選。"""
    raw = dry_readings()
    raw["dry"]["tests"][1]["prints"] = [["3s", 1], ["3s", 2], ["5s", 3, "代表"], ["5s", 4], ["B", 5]]
    with pytest.raises(P.ComposeError, match=r"3 sec 有 2 個圖形（第 2 頁 S1、第 2 頁 S2）.*模糊最明顯的.*代表"):
        P.compose(normalize(raw))
    raw = dry_readings()
    raw["dry"]["tests"][3]["prints"][0] = ["B", 1]                   # Baseline 有兩個（第 2、4 頁），都沒有標
    with pytest.raises(P.ComposeError, match=r"Baseline 有 2 個圖形.*最清楚的"):
        P.compose(normalize(raw))
    raw = dry_readings()
    raw["dry"]["tests"][1]["prints"][0] = ["3s", 1, "代表"]           # 同一個秒數標了兩個
    with pytest.raises(P.ComposeError, match="3 sec 標了 2 個「代表」，只能選一個"):
        P.compose(normalize(raw))
    # 換一個當代表：報告上放的就是標的那一個
    raw = dry_readings()
    raw["dry"]["tests"][1]["prints"] = [["3s", 1, "代表"], ["3s", 2], ["5s", 3], ["5s", 4, "代表"], ["B", 5, "代表"]]
    raw["dry"]["tests"][3]["prints"][0] = ["B", 1]
    _, labels, images = dry_columns(P.compose(normalize(raw))[0]["slides"][2])
    assert labels[0][:3] == ["Baseline", "3 sec", "5 sec"] and labels[0].count("Baseline") == 1
    assert [(i["page"], i["strip"]) for i in images[0][:3]] == [(2, 5), (2, 1), (2, 4)]
    # 只有一個圖形的秒數不用標；最大的秒數全部都放（標了也一樣）
    raw = dry_readings()
    raw["dry"]["tests"][3]["prints"][3] = ["60s", 4, "代表"]
    assert dry_columns(P.compose(normalize(raw))[0]["slides"][2])[1][0][-2:] == ["60 sec", "60 sec"]


def test_tool_measures_how_blurred_each_print_is(white_page, kraft_page):
    """工具量的模糊程度只是選代表時的參考：被抹開的明顯比沒抹開的高；牛皮紙的紋路不算模糊。"""
    img, truth = white_page
    found = W.find_wipes(img, 200.0)
    smeared = [nearest(found, real).blur for real in truth if real["smear"]]
    clean = [nearest(found, real).blur for real in truth if not real["smear"]]
    assert min(smeared) >= W.BLURRED > 0.06 >= max(clean)
    assert all(item.blur < W.BLURRED for item in W.find_wipes(kraft_page[0], 200.0))
    record = W.wipe_records(found, img.shape[1], img.shape[0])[0]
    assert record["blur"] == found[0].blur and "模糊" in W.describe(record)


def test_only_the_papers_that_were_tested_get_a_column():
    raw = dry_readings()
    raw["dry"]["tests"] = raw["dry"]["tests"][1:]                    # 只做了銅板紙
    raw["pages"] = {"2-4": "dry"}
    spec, found = P.compose(normalize(raw))
    header, labels, _ = dry_columns(spec["slides"][2])
    assert header == ["擦拭時間", "銅板紙（Copper paper）"] and len(labels) == 1 and len(labels[0]) == 9
    assert tables(spec["slides"][2])[0]["col_widths"] == [2.5, 6.35]
    assert "Dry Time｜牛皮紙｜X1" not in found


def test_long_sequences_continue_on_the_next_slide():
    raw = dry_readings()
    raw["dry"]["tests"][3]["prints"] += [["60s", 5], ["60s", 6]]      # 最大的秒數做了 4 個：11 列，一頁 9 列
    spec, _ = P.compose(normalize(raw))
    assert titles(spec)[2:4] == ["Dry Time｜X1 (1/2)", "Dry Time｜X1 (2/2)"]
    first, second = dry_columns(spec["slides"][2]), dry_columns(spec["slides"][3])
    assert len(first[1][0]) == 9 and second[1][0] == ["60 sec", "60 sec"]
    assert first[1][1] == ["Baseline", "3 sec", "3 sec", "3 sec"] and second[1][1] == []     # 牛皮紙在第一頁就放完
    assert first[0] == second[0]                                     # 兩頁的表頭一樣


def test_sheets_of_one_machine_must_share_the_fire_parameter():
    raw = dry_readings()
    raw["dry"]["tests"][0]["fire"] = "9.00V 2.0us"
    with pytest.raises(P.ComposeError, match="噴印參數不一樣.*先問使用者"):
        P.compose(normalize(raw))


def test_conclusion_and_overview_list_dry_time():
    spec, _ = P.compose(normalize(dry_readings()))
    conclusion = tables(spec["slides"][1])[0]["rows"]
    rows = [row for row in conclusion if any(isinstance(c, dict) and c.get("text") in ("銅板紙", "牛皮紙") for c in row)]
    assert [[c["text"] if isinstance(c, dict) else c for c in row] for row in rows] == [
        ["Dry Time", "銅板紙", "60 sec"], ["牛皮紙", "3 sec"]]
    assert all(row[-1]["tone"] == "key" for row in rows)             # 結論數值：粗體加顏色
    overview = [row for table in tables(spec["slides"][3]) for row in table["rows"]]
    dry = [row for row in overview if "銅板紙" in row or "牛皮紙" in row]
    assert [row[-1] for row in dry] == ["2–4", "1"]                  # 一種紙、一個機型一列（掃描頁寫這種紙所有的頁）
    assert dry[0][0]["text"] == "Dry Time" and dry[0][0]["rowspan"] == 2


def test_reports_without_dry_time_keep_their_image_sizes():
    """沒有乾燥時間的報告（已交付的溶劑半吋）：規格不多出 wipe 這個尺寸。"""
    from tests.test_wf_inch import wf_readings

    spec, found = P.compose(normalize(wf_readings()))
    assert "wipe" not in spec["options"]["image_sizes"] and not any(name.startswith("Dry Time") for name in found)


def test_baseline_alone_has_no_dry_time():
    raw = dry_readings()
    raw["dry"]["tests"][0]["prints"] = [["B", 1]]
    with pytest.raises(P.ComposeError, match="只有 Baseline.*先問使用者"):
        P.compose(normalize(raw))


def test_expect_guards_the_dry_time():
    raw = dry_readings()
    raw["expect"] = {"Dry Time｜銅板紙｜X1": "60 sec"}
    P.compose(normalize(raw))
    raw["dry"]["tests"][3]["prints"][3] = ["90s", 4]                  # 讀數改了，結論跟著變：被擋下來
    with pytest.raises(P.ComposeError, match="算出來是 90 sec"):
        P.compose(normalize(raw))


# ---------------------------------------------------------------- 關卡：讀數和偵測到的圖形要對得上
def test_readings_must_cover_every_detected_print(dry_job):
    cfg, job = dry_job
    st.detect_job_strips(job)
    raw = {
        "schema": "anser-report/readings@1", "test_type": T.WATER_HALF, "ink": "Test ink", "cartridge": "TEST308",
        "models": {"X1": "8.47V 1.9us"},
        "pages": {"1": "skip", "2-3": "dry", "4": "skip"}, "unused": {1: "測試", 4: "測試"},
        "dry": {"tests": [
            {"model": "X1", "paper": "銅板紙", "page": 2, "prints": [["3s", 1], ["3s", 2], ["5s", 3], ["10s", 4], ["B", 5]]},
            {"model": "X1", "paper": "牛皮紙", "page": 3, "prints": [["B", 1], ["3s", 2], ["3s", 3], ["3s", 4]]},
        ]},
    }
    assert flow.dry_mismatches(job, normalize(raw)) == []
    missing = copy.deepcopy(raw)
    missing["dry"]["tests"][0]["prints"].pop()                       # 漏了一個圖形：每一個都要放進報告
    problems = flow.dry_mismatches(job, normalize(missing))
    assert len(problems) == 1 and "找到 5 個擦拭圖形" in problems[0] and "每一個圖形都要寫" in problems[0]
    swapped = copy.deepcopy(raw)
    swapped["dry"]["tests"][0]["paper"], swapped["dry"]["tests"][1]["paper"] = "牛皮紙", "銅板紙"
    problems = flow.dry_mismatches(job, normalize(swapped))          # 紙寫反了：黃色底材＝牛皮紙、白色底材＝銅板紙
    assert len(problems) == 2 and "白色底材" in problems[0] and "黃色底材" in problems[1]
    wrong_page = copy.deepcopy(raw)
    wrong_page["pages"] = {"1": "dry", "2": "skip", "3": "dry", "4": "skip"}
    wrong_page["unused"] = {2: "測試", 4: "測試"}
    wrong_page["dry"]["tests"][0]["page"] = 1                        # 寫成圖文噴印的那一頁
    assert "沒有找到擦拭圖形" in flow.dry_mismatches(job, normalize(wrong_page))[0]
