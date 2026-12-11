"""一吋卡匣測試的 Working Frequency：加測一吋的速度噴印（使用者 2026-12-11）。

第一個案例（DP-3K-2，水性一吋墨匣測試，報告 20261211-001）：一般的圖形 3 張（X1 兩張、U2SmartONE 一張，6K–12K）
＋一吋速度噴印 1 張（X1，5K–12K）。紙本只在部分頻率寫了等級。
"""
from __future__ import annotations

import copy

import pytest

from anser_report import compose as P
from anser_report import testtypes as T
from anser_report.readings import ReadingsError, normalize


def wf_readings() -> dict:
    return {
        "schema": "anser-report/readings@1", "test_type": T.WATER_ONE, "ink": "Test ink", "cartridge": "IUT308ANSV2",
        "models": {"X1": "待確認", "U2SmartONE": "29.0 97 0 15.4"},
        "pages": {"1-4": "wf"},
        "wf": {"freqs": ["6K", "7K", "8K", "9K", "10K", "11K", "12K"], "tests": [
            {"model": "X1", "page": 1, "date": "2025.06.27", "cartridge": "IUT308ANSV2",
             "grades": ["----", "----", "----", "AAAA", "---B", "---B", "AAAB"]},
            {"model": "U2SmartONE", "page": 2, "grades": ["----", "----", "AAAA", "AABB", "AABB", "ABBB", "ABCB"]},
            {"model": "X1", "page": 3, "date": "2025.03.10",
             "grades": ["----", "----", "----", "----", "----", "----", "AAAA"]},
            {"model": "X1", "page": 4, "print": "一吋", "date": "2025.03.10",
             "freqs": ["5K", "6K", "7K", "8K", "9K", "10K", "11K", "12K"],
             "grades": ["-", "-", "-", "-", "-", "-", "-", "A"]},
        ]},
    }


def tables(node) -> list[dict]:
    if isinstance(node, dict):
        return ([node["table"]] if isinstance(node.get("table"), dict) else []) + \
            [t for value in node.values() for t in tables(value)]
    if isinstance(node, list):
        return [t for value in node for t in tables(value)]
    return []


def slide(spec: dict, title: str) -> dict:
    return next(s for s in spec["slides"] if s.get("fields", {}).get("標題") == title)


# ---------------------------------------------------------------- 測試類型的定義
def test_only_one_inch_types_add_the_one_inch_speed_print():
    for name in (T.SOLVENT_ONE, T.WATER_ONE):
        assert T.get(name).criteria.wf_inch == ("QR code＋一維碼",)           # 圖形沒有 ABC：只有一個等級
        assert T.WF_INCH in "".join(T.get(name).item("wf").standards)
    for name in (T.SOLVENT_HALF, T.WATER_HALF):
        assert T.get(name).criteria.wf_inch == ()
        assert T.WF_INCH not in "".join(T.get(name).item("wf").standards)


# ---------------------------------------------------------------- 讀數檔
def test_readings_keep_what_each_sheet_says():
    tests = normalize(wf_readings())["wf"]["tests"]
    assert [t.get("inch", False) for t in tests] == [False, False, False, True]
    assert tests[3]["freqs"][0] == "5K" and "freqs" not in tests[0]             # 自己寫頻率的只有一吋那一張
    assert tests[0]["grades"][4] == "---B"                                       # 沒有寫的等級照紙本留空
    assert tests[0]["date"] == "2025.06.27" and "date" not in tests[1]           # 紙本沒有寫日期的不寫
    assert tests[0]["cartridge"] == "IUT308ANSV2" and "cartridge" not in tests[1]


@pytest.mark.parametrize("change, message", [
    (lambda t: t[3].__setitem__("print", "半吋"), "print 只能寫「一吋」"),
    (lambda t: t[3].__setitem__("grades", ["-A"] * 8), "每個頻率 1 個等級"),              # 一吋只有一個等級
    (lambda t: t[0].__setitem__("grades", ["A"] * 7), "每個頻率 4 個等級"),               # 一般的圖形四個等級
    (lambda t: t[3].__setitem__("grades", ["-"] * 7), "等級有 7 組，頻率有 8 個"),        # 照這一張自己的頻率核對
    (lambda t: t[0].__setitem__("grades", ["AAAD"] * 7), "每個頻率 4 個等級"),            # 沒有這個等級
    (lambda t: t[3].__setitem__("freqs", ["5", "6K", "7K", "8K", "9K", "10K", "11K", "12K"]), "頻率寫成"),
])
def test_readings_are_checked(change, message):
    raw = wf_readings()
    change(raw["wf"]["tests"])
    with pytest.raises(ReadingsError, match=message):
        normalize(raw)


def test_half_inch_types_do_not_take_the_one_inch_print():
    raw = wf_readings()
    raw["test_type"] = T.WATER_HALF
    with pytest.raises(ReadingsError, match="沒有加測一吋速度噴印"):
        normalize(raw)


# ---------------------------------------------------------------- 排法與結論
def test_each_sheet_gets_a_page_and_the_conclusion_has_two_rows():
    spec, found = P.compose(normalize(wf_readings()))
    titles = [s["fields"]["標題"] for s in spec["slides"] if s.get("fields", {}).get("標題", "").startswith("Working")]
    # 一張紙本一頁，依收到紙本的順序；同一個機型、同一種圖形有好幾張時編號
    assert titles == ["Working Frequency｜X1｜#1", "Working Frequency｜U2SmartONE", "Working Frequency｜X1｜#2",
                      "Working Frequency｜X1｜一吋速度噴印"]
    assert {k: v for k, v in found.items() if k.startswith("Working")} == {
        "Working Frequency｜X1｜#1": "12K", "Working Frequency｜U2SmartONE": "12K",
        "Working Frequency｜X1｜#2": "12K", "Working Frequency｜X1｜一吋速度噴印": "12K"}
    assert found["Testing Date"] == "2025.03.10–06.27"                           # 封面的日期也算 Working Frequency 的
    rows = tables(slide(spec, "結論"))[0]["rows"]
    wf = [row for row in rows if "12K" in str(row)]
    assert len(wf) == 2 and wf[0][0] == {"text": "Working Frequency", "rowspan": 2}
    assert wf[0][1]["text"] == "6K–12K" and wf[1][0]["text"] == "一吋速度噴印｜5K–12K"
    assert str(wf[0]).count("12K") == 3 and str(wf[1]).count("12K") == 2         # 一吋只有 X1 做：U2SmartONE 寫「—」


def test_slower_than_an_a_is_an_a_and_the_one_inch_page_has_one_grade():
    """使用者 2026-12-11：快速噴印都能保持 A 時，慢速噴印一定也會是 A——A 對應的速度，比它慢的也必為 A。
    紙本只在部分頻率寫了等級：每個等級欄各自看，寫了 A 的最高頻率以下、沒寫的都補成 A。"""
    spec, _ = P.compose(normalize(wf_readings()))
    first = tables(slide(spec, "Working Frequency｜X1｜#1"))
    grid = first[0]["rows"]
    # 紙本：6K–8K 沒寫、9K AAAA、10K 與 11K 只寫 QR 的 B、12K AAAB
    assert grid[2][2:] == ["A", "A", "A", "A"] and grid[4][2:] == ["A", "A", "A", "A"]     # 9K 是 A：6K–8K 也是 A
    assert grid[6][2:] == ["A", "A", "A", "B"] and grid[7][2:] == ["A", "A", "A", "B"]     # 12K 的 ABC 是 A：10K、11K 也是
    assert grid[5][2:] == ["A", "A", "A", "A"] and grid[2][1]["size"] == "wf_full"
    second = tables(slide(spec, "Working Frequency｜U2SmartONE"))[0]["rows"]
    assert second[2][2:] == ["A", "A", "A", "A"] and second[3][2:] == ["A", "A", "A", "A"]  # 8K AAAA：6K、7K 也是
    assert second[5][2:] == ["A", "A", "B", "B"] and second[8][2:] == ["A", "B", "C", "B"]  # 紙本寫的照舊
    lone = tables(slide(spec, "Working Frequency｜X1｜#2"))[0]["rows"]                       # 只有 12K 寫了 AAAA
    assert all(row[2:] == ["A", "A", "A", "A"] for row in lone[2:])
    info = dict(first[1]["rows"])
    assert info["Fire Parameter"] == "待確認" and info["Testing Date"] == "2025.06.27"
    assert info["Cartridge"] == "IUT308ANSV2" and info["Frequency"] == "6K–12K"
    plain = dict(tables(slide(spec, "Working Frequency｜U2SmartONE"))[1]["rows"])
    assert "Testing Date" not in plain and plain["Fire Parameter"] == "29, 0, 97, 0, 15, 4"

    inch = tables(slide(spec, "Working Frequency｜X1｜一吋速度噴印"))[0]
    assert inch["rows"][1] == ["QR code＋一維碼"] and len(inch["rows"]) == 2 + 8           # 一個等級欄、8 個頻率
    assert [row[0] for row in inch["rows"][2:]] == ["5K", "6K", "7K", "8K", "9K", "10K", "11K", "12K"]
    assert inch["rows"][2][2] == "A" and inch["rows"][-1][2] == "A"                      # 12K 是 A：5K–11K 也是 A
    assert {row[1]["size"] for row in inch["rows"][2:]} == {"wf_inch"}
    assert spec["options"]["image_sizes"]["wf_inch"] == P.WF_INCH_SIZE

    overview = next(t for s in spec["slides"] if s.get("fields", {}).get("標題", "").startswith("測試總覽")
                    for t in tables(s) if "Working Frequency" in str(t["rows"]))
    conds = [row[-7] for row in overview["rows"][1:]]                           # 條件｜機型｜參數｜溫度｜濕度｜日期｜頁
    assert conds == ["6K–12K｜#1", "6K–12K", "6K–12K｜#2", "一吋速度噴印｜5K–12K"]
    assert [row[-2] if isinstance(row[-2], str) else "—" for row in overview["rows"][1:]] == \
        ["2025.06.27", "—", "2025.03.10", "2025.03.10"]
    assert [row[-1] for row in overview["rows"][1:]] == ["1", "2", "3", "4"]


@pytest.mark.parametrize("change, message", [
    # 最高的達標頻率上面還有沒寫等級的頻率：分不出最高頻率
    (lambda t: t[2].__setitem__("grades", ["----"] * 5 + ["AAAA", "----"]), "還有沒有寫等級的頻率"),
    # 判定用的等級一個都沒寫
    (lambda t: t[3].__setitem__("grades", ["-"] * 8), "沒有任何一個頻率寫了"),
    (lambda t: t[2].__setitem__("grades", ["AAA-"] * 7), "沒有任何一個頻率寫了"),
    # 低的頻率沒達標、高的又達標（原本就有的核對；中間夾著沒寫的也一樣）
    (lambda t: t[1].__setitem__("grades", ["----", "AAAC", "----", "AABB", "AABB", "ABBB", "ABCB"]), "更高的頻率又達標"),
    # 同一個機型兩張紙本的結果不一樣：結論怎麼寫先問
    (lambda t: t[2].__setitem__("grades", ["----"] * 5 + ["AAAB", "AAAC"]), "好幾張紙本的結果不一樣"),
    # 同一種圖形各張測的頻率範圍不一樣
    (lambda t: t[1].update(freqs=["3K", "4K", "5K", "6K", "7K", "8K", "9K"]), "頻率範圍不一樣"),
])
def test_unclear_cases_stop(change, message):
    raw = wf_readings()
    change(raw["wf"]["tests"])
    with pytest.raises(P.ComposeError, match=message):
        P.compose(normalize(raw))


def test_grades_that_cannot_be_derived_stay_blank():
    """沒有寫、也推不出來的等級留空（「—」）：這一欄沒有任何頻率是 A，或沒寫的頻率比 A 還快。"""
    raw = wf_readings()
    raw["wf"]["tests"] = [copy.deepcopy(raw["wf"]["tests"][1])]
    raw["wf"]["tests"][0]["grades"] = ["----", "---B", "AA-B", "AABB", "AABC", "ABBC", "ABCC"]
    raw["pages"] = {1: "skip", 2: "wf", 3: "skip", 4: "skip"}
    raw["unused"] = {1: "測試", 3: "測試", 4: "測試"}
    spec, found = P.compose(normalize(raw))
    rows = tables(slide(spec, "Working Frequency｜U2SmartONE"))[0]["rows"][2:]
    assert [row[2:] for row in rows[:3]] == [["A", "A", "—", "—"], ["A", "A", "—", "B"], ["A", "A", "—", "B"]]
    assert found["Working Frequency｜U2SmartONE"] == "9K"
    assert raw["wf"]["tests"][0]["grades"][0] == "----"              # 讀數照紙本留空，推得的只在報告上補


def test_a_slower_frequency_below_an_a_must_be_an_a():
    """紙本上比 A 慢的頻率卻寫了別的等級：和使用者說的規則不合，停下來問。"""
    raw = wf_readings()
    raw["wf"]["tests"][1]["grades"] = ["----", "----", "AABA", "AAAA", "AABB", "ABBB", "ABCB"]     # 8K 的 4 行 ABC 是 B、9K 是 A
    with pytest.raises(P.ComposeError, match="「4 行 ABC」在 9K 是 A，比它慢的 8K 紙本卻不是 A.*先問使用者"):
        P.compose(normalize(raw))


def test_failing_frequencies_above_the_result_are_fine():
    """9K 達標、10K 以上不達標：最高頻率是 9K（沒寫等級的低頻率不影響）。"""
    raw = wf_readings()
    raw["wf"]["tests"] = [copy.deepcopy(raw["wf"]["tests"][1])]
    raw["wf"]["tests"][0]["grades"] = ["----", "----", "AAAA", "AABB", "AABC", "ABBC", "ABCC"]
    raw["pages"] = {1: "skip", 2: "wf", 3: "skip", 4: "skip"}
    raw["unused"] = {1: "測試", 3: "測試", 4: "測試"}
    _, found = P.compose(normalize(raw))
    assert found["Working Frequency｜U2SmartONE"] == "9K"
