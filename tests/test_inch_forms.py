"""一吋墨匣的 OD 與 Decap（使用者 2026-12-14：呈現原則與半吋大同小異，但噴印的表格不同；OD 多一個 Mask 75%）。

表單：One Inch Resolution（一個機型一張，1st／Recovery 各一條）、One Inch Decap Time（每個 Testing Time 後面一列 Recovery，
一張 5 列，一個機型、一個溫度一組 4 張）。第一個案例 DP-3K-2 的 27 頁遇到的情況都在這裡：
一吋的 X1 實心區塊又窄又高、嚴重缺線的噴印條、很長的噴印挨著右邊的欄位、歪斜校正被噴印的斜線誤導、掃描時右緣被切掉。
"""

from __future__ import annotations

import copy

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from anser_report import classify as C
from anser_report import compose as P
from anser_report import preprocess, strips
from anser_report import testtypes as T
from anser_report.readings import ReadingsError, normalize, referenced_pages
from anser_report.samples import draw_print_strip, page_test_form, scanify

DPI = 200.0                         # 模擬頁的解析度（一吋的噴印 200 像素高）
WATER_ONE, SOLVENT_HALF = T.get(T.WATER_ONE), T.get(T.SOLVENT_HALF)


def _bgr(page: Image.Image) -> np.ndarray:
    return np.asarray(page.convert("RGB"))[..., ::-1].copy()


def _blank() -> Image.Image:
    return Image.new("RGB", (2339, 1654), (255, 255, 255))


# ---------------------------------------------------------------- 偵測：一吋的噴嘴測試圖形
def test_one_inch_strips_on_the_form_are_found():
    img = _bgr(page_test_form("decap_inch"))
    found = strips.find_strips(img, DPI)
    assert len(found) == 5 and all(s.kind == "nozzle" for s in found)
    assert all(abs(s.solid.h - 200) <= 4 for s in found)                    # 一吋高
    assert all(s.front is not None and s.full is not None for s in found)
    assert all(s.check and s.check["verdict"] == "OK" for s in found)


def test_narrow_tall_solid_of_the_one_inch_x1_is_found():
    """一吋的 X1：實心區塊的寬／高只有 0.36–0.41（半吋的噴印 0.8 以上）——原本的下限 0.4 會漏掉。"""
    page, truth = _blank(), []
    for n in range(3):
        truth.append(draw_print_strip(page, 300 + 40 * n, 150 + 420 * n, swath=200, solid_w=72, seed=n))
    found = strips.find_strips(_bgr(page), DPI)
    assert len(found) == 3
    for strip, real in zip(found, truth):
        assert abs(strip.solid.w - 72) <= 3 and abs(strip.solid.x0 - real["solid"][0]) <= 3
        assert abs(strip.front.x1 - real["front"][2]) <= 12


STREAKS = [(0.10, 0.14), (0.27, 0.30), (0.42, 0.47), (0.55, 0.58), (0.66, 0.71), (0.83, 0.87)]


def test_solid_cut_by_dead_nozzles_is_recovered_from_its_neighbours():
    """很多噴嘴不出墨：實心區塊被一道道白線切開。同一頁有完整的實心區塊當範本時才認（寧可不認，不可認錯）。"""
    page = _blank()
    draw_print_strip(page, 300, 120, swath=200, seed=1)
    real = draw_print_strip(page, 320, 560, swath=200, seed=2, streaks=STREAKS)
    draw_print_strip(page, 300, 1000, swath=200, seed=3)
    ImageDraw.Draw(page).line([(100, 500), (2200, 500)], fill=(25, 25, 30), width=3)      # 表單的橫線緊鄰噴印
    ImageDraw.Draw(page).line([(100, 800), (2200, 800)], fill=(25, 25, 30), width=3)
    found = strips.find_strips(_bgr(page), DPI)
    assert len(found) == 3
    middle = found[1]
    assert abs(middle.solid.y0 - real["solid"][1]) <= 4 and abs(middle.solid.h - 200) <= 8   # 不把橫線算進去
    alone = _blank()
    draw_print_strip(alone, 320, 560, swath=200, seed=2, streaks=STREAKS)
    assert strips.find_strips(_bgr(alone), DPI) == []                       # 沒有範本：不認


def test_grid_of_a_long_strip_stops_before_the_next_column():
    """一吋的噴印很長，格線的右邊挨著表單的直線與手寫的讀值：整條的範圍停在格線真正的右端。"""
    page = _blank()
    real = draw_print_strip(page, 300, 300, swath=200, seed=1)
    end = real["grid"][2]
    draw = ImageDraw.Draw(page)
    draw.line([(end + 28, 200), (end + 28, 700)], fill=(25, 25, 30), width=3)             # 表單的直線
    for k, text in enumerate(("C 1.04", "M 1.01", "Y 1.04", "K 1.02")):                   # 右邊欄位手寫的讀值
        draw.text((end + 45, 300 + 50 * k), text, fill=(40, 60, 175))
        draw.line([(end + 45, 318 + 50 * k), (end + 120, 320 + 50 * k)], fill=(40, 60, 175), width=3)
    found = strips.find_strips(_bgr(page), DPI)
    assert len(found) == 1
    assert abs(found[0].full.x1 - end) <= 14                                # 留邊以內


def test_half_inch_strips_are_segmented_exactly_as_before():
    """半吋的噴印不走一吋的修正（已交付報告的切圖不能變）。"""
    page = _blank()
    draw_print_strip(page, 300, 300, seed=1)
    ink = strips.ink_mask(_bgr(page))
    solid = strips.find_solids(ink, DPI)[0]
    assert solid.h < strips.INCH_SOLID * DPI
    assert strips._segment(ink, solid, False).rel == strips.analyse(ink, DPI)[0].rel


# ---------------------------------------------------------------- 歪斜校正
def _form_with_slanted_prints(angle: float = 2.0, lines: int = 26, span: float = 0.55, steps: int = 16) -> np.ndarray:
    """表單（框線是正的）＋佔了大半頁、本來就是斜的細線（U2SmartONE 一吋噴印的橫線區與格線：
    每條線是一段一段平的，往右一段降一個噴嘴——整體看是斜的）。"""
    page = page_test_form("decap_inch")
    draw = ImageDraw.Draw(page)
    w, h = page.size
    drop = np.tan(np.radians(angle)) * span * w
    for band in range(5):
        top = int((0.19 + 0.144 * band) * h)
        for n in range(lines):
            for k in range(steps):
                x0 = (0.92 - span) * w + span * w * k / steps
                x1 = (0.92 - span) * w + span * w * (k + 1) / steps
                y = top + 8 * n + drop * (k + 0.5) / steps
                draw.line([(int(x0), int(y)), (int(x1), int(y))], fill=(25, 25, 30), width=2)
    return _bgr(page)


def test_skew_follows_the_form_rules_not_the_slanted_print_lines(monkeypatch):
    img = _form_with_slanted_prints()
    angle, confidence = preprocess.estimate_skew(img)
    assert abs(angle) <= 0.3 and confidence >= 1.5                          # 框線是正的：不轉
    monkeypatch.setattr(preprocess, "_rule_skew", lambda bw, max_angle=7.0: None)
    fooled, _ = preprocess.estimate_skew(img)
    assert abs(fooled) >= 1.5                                               # 沒有框線可以參考時會被斜線帶走


def test_rule_skew_measures_a_really_tilted_form():
    img = preprocess.rotate_image(_bgr(page_test_form("decap_inch")), -1.5)     # 整張紙真的放歪了
    angle, _ = preprocess.estimate_skew(img)
    assert abs(angle - 1.5) <= 0.25
    blank = _bgr(_blank())
    assert preprocess._rule_skew(preprocess._ink_mask(cv2.cvtColor(blank, cv2.COLOR_BGR2GRAY))) is None


def test_long_lines_that_do_not_sharpen_the_page_are_not_trusted():
    """只有長直線、照它的角度轉卻不銳利（掃描的黑邊、紙張的邊緣）：不以它為準。"""
    from anser_report.imgio import from_pil
    from anser_report.samples import page_report

    scanned = from_pil(scanify(page_report()[0], angle=3.0, seed=3))
    straight = preprocess.rotate_image(scanned, preprocess.estimate_skew(scanned)[0])   # 內容轉正了，黑邊變成斜的
    assert abs(preprocess.estimate_skew(straight)[0]) < 0.15


# ---------------------------------------------------------------- 判定
def _judge(img: np.ndarray, test_type: T.TestType) -> dict:
    found = strips.find_strips(img, DPI)
    records = [strips._record(s, n, img.shape[1], img.shape[0]) for n, s in enumerate(found, start=1)]
    return C.classify_page(img, DPI, records, None, test_type)["result"]


@pytest.mark.parametrize("kind, key", [("od_inch", "od"), ("decap_inch", "decap")])
def test_one_inch_forms_are_recognised_in_one_inch_types(kind, key):
    img = _bgr(page_test_form(kind))
    result = _judge(img, WATER_ONE)
    assert (result["test"], result["sure"]) == (key, True)
    assert _judge(_bgr(scanify(page_test_form(kind), angle=0.4, seed=3)), WATER_ONE)["test"] == key
    assert _judge(img, SOLVENT_HALF)["test"] is None                        # 半吋的類型：標「?」（先確認測試類型）


@pytest.mark.parametrize("kind", ["od", "decap", "shelf_life"])
def test_half_inch_forms_are_not_accepted_in_one_inch_types(kind):
    img = _bgr(page_test_form(kind))
    assert _judge(img, WATER_ONE)["test"] is None
    assert _judge(img, SOLVENT_HALF)["test"] == kind                        # 半吋的判定不變


def test_one_inch_decap_form_with_several_ink_lines_is_not_decap():
    """Ink name 欄寫了好幾行（推定是一吋的 Shelf life，還沒有收到過紙本）：不當成 Decap；
    判成 Shelf Life 之後，類型的定義會讓工作流停下來問使用者。"""
    img = _bgr(page_test_form("decap_inch", ink_lines=["DP-3K-2", "shelf life 1", "4m"]))
    assert _judge(img, WATER_ONE)["test"] in (None, "shelf_life")          # 行數量不準時標「?」；都不會是 decap
    assert "還沒有收到過紙本" in T.pending_item(WATER_ONE, "shelf_life")
    assert {item.key: item for item in C.tests_for(WATER_ONE)}["shelf_life"] is C.SHELF_INCH


def test_condition_tables_per_type():
    names = {item.key: item.name for item in C.tests_for(WATER_ONE)}
    assert "一吋" in names["od"] and "一吋" in names["decap"]
    assert "一吋" not in {item.key: item.name for item in C.tests_for(SOLVENT_HALF)}["decap"]
    text = C.rules_markdown()
    assert "One Inch Resolution" in text and "One Inch Decap Time" in text


# ---------------------------------------------------------------- 讀數的寫法
def readings() -> dict:
    ok = ["OK"] * 9
    return {
        "schema": "anser-report/readings@1", "test_type": "水性一吋墨匣測試", "ink": "DP-3K-2",
        "cartridge": "IUT308ANSV2", "ink_batch": "2025.03.06",
        "models": {"X1": "11.09 V／2.2 μs", "U2SmartONE": "29.0 97 0 15.4"},
        "pages": {"1-3": "od", "4-19": "decap"},
        "od": {"doc": "01180511", "sheets": [
            {"model": "U2SmartONE", "page": 1, "fire": "28.0 97 0 15 4", "date": "2025.03.12", "temp": "22.1°C", "hum": "58%",
             "rows": [["300 x 300", "1st", 1, ["1.04", "1.01", "1.04", "1.02"]],
                      ["300 x 300", "Recovery", 2, ["1.04", "1.00", "1.04", "1.02"]]]},
            {"model": "X1", "page": 2, "date": "2025.03.11", "temp": "21.5°C", "hum": "80.3%",
             "rows": [["300 x 300", "1st", 1, ["1.0?", "1.0?", "1.0?", "1.0?"]],
                      ["300 x 300", "Recovery", 2, ["1.09", "1.06", "1.09", "1.0?"]]]},
            {"model": "X1", "page": 3, "mask": "Mask 75%", "note": "regv: 0x7deb", "date": "2025.03.11",
             "temp": "21.5°C", "hum": "80.3%",
             "rows": [["300 x 300", "1st", 1, ["1.02", "1.00", "1.03", "1.01"]],
                      ["300 x 300", "Recovery", 2, ["1.03", "1.0?", "1.03", "1.0?"]]]},
        ]},
        "decap": {"doc": "01180510", "conditions": [
            {"label": "高溫", "tests": {
                "X1": {"pages": [4, 5, 6, 7], "fire": "11090/261/221/0/296", "date": "2025.03.14", "temp": "35°C",
                       "hum": "50%", "result": ok[:7] + ["NG", "NG"], "recovery": ok[:7] + ["NG", "NG"]},
                "U2SmartONE": {"pages": [8, 9, 10, 11], "fire": "28.0 97 0 15 4", "date": ["2025.03.14", "2025.03.17"],
                               "temp": "35°C", "hum": "50%",
                               "result": ok[:5] + ["NG", "NG", "OK", "NG"], "recovery": ok[:8] + ["NG"]}},
             "extra": [{"model": "U2SmartONE", "label": "1h", "page": 11, "strip": 4, "verdict": "NG"}]},
            {"label": "室溫", "tests": {
                "X1": {"pages": [12, 13, 14, 15], "date": "2025.03.11", "temp": "21.4°C", "hum": "80.1%",
                       "result": ok, "recovery": ok},
                "U2SmartONE": {"pages": [16, 17, 18, 19], "date": ["2025.03.12", "2025.03.13"], "temp": "23°C",
                               "hum": "77.7%", "result": ok[:4] + ["NG"] * 5, "recovery": ok[:8] + ["?"]}}},
        ]},
    }


def test_readings_of_the_one_inch_forms():
    r = normalize(readings())
    assert [sheet["page"] for sheet in r["od"]["sheets"]] == [1, 2, 3]
    assert r["od"]["sheets"][2]["mask"] == "Mask 75%" and r["od"]["sheets"][0]["mask"] is None
    hot = r["decap"]["conditions"][0]["tests"]
    assert hot["U2SmartONE"]["pages"] == [8, 9, 10, 11] and hot["U2SmartONE"]["dates"] == ["2025.03.14", "2025.03.17"]
    assert hot["X1"]["dates"] == ["2025.03.14"] and hot["X1"]["fire"] == "11090/261/221/0/296"
    used = referenced_pages(r)
    assert used["od"] == {1, 2, 3} and used["decap"] == set(range(4, 20))


@pytest.mark.parametrize("change, message", [
    (lambda r: r["od"]["sheets"][2].update(mask="Mask 50%"), "mask 只能寫"),
    (lambda r: r["od"]["sheets"][1]["rows"][0][3].__setitem__(0, "1.??"), "讀不到的那一位寫"),
    (lambda r: r["od"].pop("sheets"), "少了 sheets"),
    (lambda r: r["decap"]["conditions"][0]["tests"]["X1"].update(pages=[4, 5, 6]), "4 張紙本"),
    (lambda r: r["decap"]["conditions"][0]["tests"]["X1"].update(result=["OK"] * 8), "9 個"),
    (lambda r: r["decap"]["conditions"][1]["tests"]["X1"].update(recovery=["OK"] * 8 + ["也許"]), "OK／NG／\\?"),
    (lambda r: r["pages"].update({"4-19": "od"}), "pages 把它分到"),
])
def test_readings_mistakes_are_caught(change, message):
    r = readings()
    change(r)
    with pytest.raises(ReadingsError, match=message):
        normalize(r)


def test_half_inch_types_keep_their_own_form():
    """半吋的類型：不能寫一吋表單的寫法，結果也不能寫「?」。"""
    r = readings()
    r["test_type"] = "水性半吋墨匣測試"
    with pytest.raises(ReadingsError, match="少了 page"):
        normalize(r)


def test_one_inch_shelf_life_waits_for_its_first_sheets():
    r = readings()
    r["pages"]["20"] = "shelf_life"
    r["shelf_life"] = {"base": "室溫", "ages": ["4m"], "carts": ["shelf life 1"],
                       "tests": [["4m", "X1", 1, 20, "2025.03.20", "21°C", "60%", ["OK"] * 9]]}
    with pytest.raises(P.ComposeError, match="還沒有收到過紙本"):
        P.compose(normalize(r))


# ---------------------------------------------------------------- 結論的算法
def test_recovery_data_is_not_used_and_not_shown():
    """使用者 2026-12-14：「recovery的數據完全不用，無論一寸還是半吋都是，也不用放進報告」。"""
    r = readings()
    del r["decap"]["conditions"][0]["tests"]["X1"]["recovery"]              # 讀數可以不寫 Recovery
    spec, found = P.compose(normalize(r))
    assert "Recovery" not in _texts(spec["slides"])
    high = readings()                                                       # Recovery 的讀值比較高也不算
    high["od"]["sheets"][0]["rows"][1][3] = ["1.20", "1.20", "1.20", "1.20"]
    assert P.compose(normalize(high))[1]["Optical Density｜300 x 300｜Mask 75%｜U2SmartONE"] == "1.04"
    only = readings()                                                       # 只有 Recovery 的列：沒有可以用的讀值
    only["od"]["sheets"][0]["rows"] = only["od"]["sheets"][0]["rows"][1:]
    with pytest.raises(P.ComposeError, match="沒有可以用的讀值"):
        P.compose(normalize(only))
    assert T.get(T.SOLVENT_HALF).criteria.unused_runs == WATER_ONE.criteria.unused_runs == ("Recovery",)


def test_od_value_with_digits_cut_off_by_the_scan():
    best = P.LargeTextComposer.od_best
    rows = lambda *values: [{"values": list(values)}]
    assert best(rows("1.04", "1.01", "1.04", "1.02")) == "1.04"
    assert best(rows("1.0?", "1.0?", "1.09", "1.06")) == "1.09"          # 讀不到的那一位最高是 9：不會超過 1.09
    assert best(rows("1.03", "1.0?", "1.03", "1.0?")) == P.PENDING       # 可能是 1.04–1.09：不猜
    assert best(rows("1.0?", "1.0?", "1.0?", "1.0?")) == P.PENDING
    assert best(rows("0.9?", "1.02")) == "1.02"


def test_decap_time_with_an_unread_result():
    times = WATER_ONE.criteria.decap_times
    ok = ["OK"] * 9
    assert P.decap_time(ok, times) == "120 MIN"
    assert P.decap_time(ok[:5] + ["NG", "NG", "OK", "NG"], times) == "60 MIN"        # 短的 NG、長的又 OK：仍取 OK 的最高時間
    assert P.decap_time(ok[:3] + ["?"] + ["NG"] * 5, times) == P.PENDING             # 讀不到的在更長的時間：定不下來
    assert P.decap_time(ok[:2] + ["?"] + ok[3:5] + ["NG"] * 4, times) == "15 MIN"    # 讀不到的在更短的時間：不影響
    assert P.decap_time(["NG"] * 9, times) == "—"


def test_conclusions_of_the_one_inch_forms():
    spec, found = P.compose(normalize(readings()))
    assert found["Optical Density｜300 x 300｜X1"] == P.PENDING                       # 只看 1st（四個都被切掉）；Recovery 的 1.09 不用
    assert found["Optical Density｜300 x 300｜Mask 75%｜U2SmartONE"] == "1.04"      # U2SmartONE 默認 Mask 75%
    assert found["Optical Density｜300 x 300｜Mask 75%｜X1"] == "1.03"               # 1st 的最高值；Recovery 讀不到的不影響
    assert "Optical Density｜300 x 300｜U2SmartONE" not in found
    assert found["Decap Time｜高溫｜X1"] == "30 MIN" and found["Decap Time｜高溫｜U2SmartONE"] == "60 MIN"
    assert found["Decap Time｜室溫｜U2SmartONE"] == "10 MIN"                         # Recovery 的數據不用
    assert found["Testing Date"] == "2025.03.11–03.17"


def _slide(spec: dict, title: str) -> dict:
    return next(slide for slide in spec["slides"] if slide.get("fields", {}).get("標題") == title)


def _texts(node) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [t for key, value in node.items() if key in ("text", "rows", "table", "extras") for t in _texts(value)]
    if isinstance(node, list):
        return [t for item in node for t in _texts(item)]
    return []


def test_slides_of_the_one_inch_forms():
    spec, _ = P.compose(normalize(readings()))
    titles = [slide.get("fields", {}).get("標題") for slide in spec["slides"]]
    assert titles[1:7] == ["結論", "Resolution｜Optical Density", "Decap Time｜結果總表", "Decap Time｜高溫 35°C",
                           "Decap Time｜室溫", "測試總覽"]                             # 各機型的溫度不一樣：標題只寫「室溫」
    # 結論：沒有遮罩的與 Mask 75% 的分開；U2SmartONE 默認 Mask 75%
    rows = _slide(spec, "結論")["extras"][0]["table"]["rows"]
    assert [row[-3:][0]["text"] if len(row) == 3 else row[1]["text"] for row in rows[2:4]] == ["300 x 300", "300 x 300｜Mask 75%"]
    assert rows[2][-2] == {"text": P.PENDING, "tone": "muted"} and rows[2][-1]["text"] == "—"
    assert rows[3][-2]["text"] == "1.03" and rows[3][-1]["text"] == "1.04"           # Mask 75%：只看 1st 的 1.03
    assert rows[5][0]["text"] == "室溫" and rows[5][1]["text"][1]["text"] == "21.4°C／80.1%"     # 溫濕度寫在各機型的格子裡
    # OD：一張紙本一組，整條噴印等比例、靠左
    od = _slide(spec, "Resolution｜Optical Density")["extras"]
    assert "Mask 75%（默認）" in _texts(od[0]) and "regv: 0x7deb" in _texts(od[0]) and "28, 0, 97, 0, 15, 4" in _texts(od[0])
    images = [cell for row in od[1]["table"]["rows"] for cell in row if isinstance(cell, dict) and "strip" in cell]
    assert [(i["page"], i["strip"]) for i in images] == [(1, 1), (2, 1), (3, 1)]     # 只放 1st；Recovery 的列不放
    assert "Recovery" not in _texts(od[1])
    # 比較窄的 X1 拉寬到和 U2SmartONE 一樣大（使用者 2026-12-14）：不保持比例，也不因為拉寬而警告
    assert all(i["part"] == "full" and "fit" not in i and i["size"] == "od_inch_full" for i in images)
    assert all(i["stretch_limit"] == P.LargeTextComposer.INCH_STRETCH for i in images)
    # Decap：和半吋一樣一個 Testing Time 一列（噴印、Conclusion）；Recovery 的數據不用、不放進報告。
    # 噴印照表單的列數對：一張紙本 5 列，每個 Testing Time 後面那一條是 Recovery（跳過）
    hot = _slide(spec, "Decap Time｜高溫 35°C")["extras"]
    table = hot[0]["table"]["rows"]
    assert table[0][1]["text"] == "X1（11090/261/221/0/296）" and table[0][2]["text"] == "U2SmartONE（28, 0, 97, 0, 15, 4）"
    assert table[1] == ["噴印（前段）", "Conclusion", "噴印（前段）", "Conclusion"]
    ten = table[2 + 3]                                                       # 10 MIN：表單第 7 列＝第 2 張的第 2 條
    assert ten[0] == "10 MIN" and len(ten) == 5 and (ten[1]["page"], ten[1]["strip"]) == (5, 2)
    assert (ten[3]["page"], ten[3]["strip"]) == (9, 2) and ten[1]["part"] == "front" and "fit" not in ten[1]
    assert ten[1]["size"] == ten[3]["size"] == "decap_inch_front"                # X1 與 U2SmartONE 同一個尺寸
    last = table[2 + 8]                                                      # 120 MIN：第 17 列＝第 4 張的第 2 條
    assert (last[1]["page"], last[1]["strip"]) == (7, 2) and last[2] == "NG"
    assert "1h" in _texts(hot[-1]) and "直線判定" in _texts(hot[-1])
    room = _slide(spec, "Decap Time｜室溫")["extras"]
    assert "Recovery" not in _texts(hot) and "Recovery" not in _texts(room) and P.PENDING not in _texts(room)
    assert spec["options"]["image_sizes"]["decap_inch_front"] == P.LargeTextComposer.DECAP_INCH_FRONT
    matrix = _slide(spec, "Decap Time｜結果總表")["extras"][0]["table"]["rows"]
    assert len(matrix) == 2 + 9 and matrix[2][0] == "BASELINE" and "Recovery" not in _texts(matrix)


def test_reports_without_the_forms_keep_their_sizes():
    r = readings()
    for key in ("od", "decap"):
        r.pop(key)
    r["pages"] = {"1": "wf"}
    r["wf"] = {"freqs": ["3K"], "tests": [{"model": "X1", "page": 1, "grades": ["AAAA"]}]}
    spec, _ = P.compose(normalize(r))
    assert "od_inch_full" not in spec["options"]["image_sizes"] and "decap_inch_front" not in spec["options"]["image_sizes"]


def test_overview_splits_by_item_only_when_the_first_page_is_full():
    r = readings()
    spec, _ = P.compose(normalize(r))
    assert sum(1 for s in spec["slides"] if s.get("fields", {}).get("標題", "").startswith("測試總覽")) == 1   # 3＋4 列：一頁
    many = copy.deepcopy(r)
    many["pages"].update({"20-27": "wf"})
    many["wf"] = {"freqs": ["3K"], "tests": [{"model": "X1", "page": page, "grades": ["AAAA"]} for page in range(20, 28)]}
    spec, _ = P.compose(normalize(many))
    pages = [s for s in spec["slides"] if s.get("fields", {}).get("標題", "").startswith("測試總覽")]
    assert [s["fields"]["標題"] for s in pages] == ["測試總覽 (1/2)", "測試總覽 (2/2)"]        # 3＋4＋8 列：第一頁放不下
    first = _texts(pages[0]["extras"][1])
    assert "Decap Time" in first and "Working Frequency" not in first                       # 一個項目不拆開
    assert "Working Frequency" in _texts(pages[1]["extras"][0])
