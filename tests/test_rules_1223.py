"""使用者 2026-12-23 看過「DP-3K-2 190ml 墨水測試報告」後的兩條規則。

1. 「總結報告會把擦拭次數全部加起來，但我其實只要每次的擦拭次數的範圍（一個 range，例如 2-3 次）」——
   結論的擦拭次數寫每個噴印條件擦拭次數的範圍，不寫合計。
2. 「連續噴印中，你常出現擦拭連續取樣，違反我說擦拭前->擦拭後的邏輯，並且紙本有很多筆擦拭是因為我擦拭了然後連續噴印，
   但你誤認為這是反覆擦拭的結果導致連續截圖」——使用者的回答：兩個擦拭標註相差 200 筆以內＝同一次擦拭。
   同一次擦拭只取一組「擦拭前 → 擦拭」、次數算 1 次。

已交付的四份報告維持原樣（使用者的回答）：讀數寫 ``cp_marks: 各算一次``，只有 2026-12-23 以前建立的報告可以寫。
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from anser_report import counts as ct
from anser_report import testtypes
from anser_report.compose import ComposeError, compose, spec_text
from anser_report.flow import old_wipe_rule
from anser_report.readings import EACH_MARK, ReadingsError, normalize

REPO = Path(__file__).resolve().parents[1]
SECOND = REPO / "reports" / "20261217-001_DP-3K-2_墨水測試報告"
DELIVERED = sorted(path.parent for path in (REPO / "reports").glob("*/readings.yaml"))


def raw(folder: Path) -> dict:
    return yaml.safe_load((folder / "readings.yaml").read_text(encoding="utf-8"))


def slide(spec: dict, title: str) -> dict:
    return next(s for s in spec["slides"] if (s.get("fields") or {}).get("標題") == title)


# ---------------------------------------------------------------- 同一次擦拭：相差 200 筆以內的標註
def test_marks_within_200_counts_are_one_wipe():
    """使用者的報告（35°C｜3P/1s）：擦拭標在 2024、2031、3006、15018、15033、17521——是 4 次擦拭，不是 6 次。"""
    assert ct.wipe_events([2031, 2024, 3006, 15018, 15033, 17521]) == [[2024, 2031], [3006], [15018, 15033], [17521]]
    assert ct.wipe_events([100, 300]) == [[100, 300]] and ct.wipe_events([100, 301]) == [[100], [301]]
    assert ct.wipe_events([100, 290, 480]) == [[100, 290, 480]]      # 一個接一個，每個都在前一個的 200 筆以內
    assert ct.wipe_events([]) == []
    for name in testtypes.names():                                   # 工具的預設值和類型的定義一致
        assert testtypes.get(name).criteria.same_wipe == ct.SAME_WIPE == 200


# 模擬使用者那一份報告的 35°C｜3P/1s：號碼 → 頁。擦拭之後連續噴印，接連兩張取樣紙都寫了「擦拭」。
PAGES = {5: 49, 12: 49, 29: 49,
         1990: 45, 2000: 45, 2024: 44, 2025: 44, 2031: 43, 2032: 43, 2400: 43,
         2990: 40, 3000: 40, 3006: 39, 3007: 39,
         6000: 36, 9000: 33, 12000: 31,
         15002: 30, 15018: 29, 15019: 29, 15033: 28, 15034: 28,
         17502: 20, 17512: 19, 17521: 18, 17529: 18}
MARKS = [2024, 2031, 3006, 15018, 15033, 17521]


def pick(**more) -> list[dict]:
    slant = {n: 3.0 for n in PAGES}
    slant.update(more.pop("slant", {}))
    args = dict(marked=MARKS, limit=12, per_slide=6, slant=slant, pages=PAGES)
    args.update(more)
    return ct.pick_counts(sorted(PAGES), **args)


def test_one_wipe_gives_one_before_and_one_after():
    chosen = pick()
    kinds = [c["why"] for c in chosen]
    assert kinds.count("marked") == 4 and kinds.count("before") == 4          # 4 次擦拭，各一組
    for i, c in enumerate(chosen):
        if c["why"] == "marked":                                              # 擦拭的前一張一定是它的擦拭前
            assert chosen[i - 1]["why"] == "before" and chosen[i - 1]["mark"] == c["mark"]
    assert not any(a["why"] == b["why"] == "marked" for a, b in zip(chosen, chosen[1:]))      # 不連續取擦拭
    assert not any(a["why"] == b["why"] == "before" for a, b in zip(chosen, chosen[1:]))      # 也不連續取擦拭前
    first = next(c for c in chosen if c["why"] == "marked")
    assert first["mark"] == 2024 and first["marks"] == [2024, 2031]           # 兩個標註歸成同一次


def test_nothing_else_is_taken_inside_the_same_wipe():
    """擦拭前之後、到最後一個標註 +200 筆之間，除了那一組之外不再取圖（初始、最終、平均分配都不取）。"""
    chosen = pick()
    numbers = [c["number"] for c in chosen]
    wipes = {c["mark"]: c["number"] for c in chosen if c["why"] == "marked"}
    befores = {c["mark"]: c["number"] for c in chosen if c["why"] == "before"}
    for event in ct.wipe_events(MARKS):
        inside = [n for n in numbers if befores[event[0]] < n <= event[-1] + ct.SAME_WIPE]
        assert inside == [wipes[event[0]]]
    # 最後一次擦拭就在最終噴印的區間裡：那一組就是最後的噴印，不另外取「最終噴印」
    assert "max" not in [c["why"] for c in chosen] and numbers[-1] == wipes[17521]
    assert chosen[0]["why"] == "min" and chosen[0]["number"] in (5, 12, 29)


def test_the_wipe_print_comes_from_the_sheets_of_that_wipe():
    """代表這一次擦拭的圖：這一次擦拭的標註那幾頁、最後一個標註 +200 筆以內最工整的。"""
    got = {c["mark"]: c for c in pick(slant={2032: 0.1}) if c["why"] == "marked"}
    assert got[2024]["number"] == 2032 and set(got[2024]["candidates"]) == {2024, 2025, 2031, 2032}
    got = {c["mark"]: c for c in pick(slant={2400: 0.0}) if c["why"] == "marked"}
    assert got[2024]["number"] != 2400               # 同一張紙上另一次取樣的圖（相差超過 200 筆）不算
    before = {c["mark"]: c for c in pick() if c["why"] == "before"}
    assert before[2024]["basis"] == 2000 and before[2024]["number"] in (1990, 2000)       # 擦拭前以最前面的標註為準
    assert before[15018]["number"] == 15002


def test_before_never_comes_from_any_sheet_of_that_wipe():
    pages = dict(PAGES)
    pages[1990] = pages[2000] = 43                   # 擦拭前的圖都在第二個標註的那一頁
    with pytest.raises(ValueError, match="先問使用者"):
        ct.pick_counts(sorted(pages), marked=MARKS, limit=12, per_slide=6, pages=pages)


# ---------------------------------------------------------------- 結論：擦拭次數的範圍
def fresh() -> dict:
    """第二份 DP-3K-2 的讀數，拿掉「維持原樣」的標記（＝照 2026-12-23 的規則）。"""
    data = raw(SECOND)
    assert data.pop("cp_marks") == EACH_MARK
    data["expect"].pop("Continuous Printing｜擦拭次數（合計）")
    return data


def other_condition(data: dict, **change) -> dict:
    """再加一個噴印條件（同一組讀數換溫度與重量），``change`` 改它的內容。"""
    test = copy.deepcopy(data["cp"]["tests"][0])
    test.update(temp="35°C", hum="50%", weight={"start": "373.94", "end": "200.00", "used": "173.94", "unit": "g"})
    test.update(change)
    data["cp"]["tests"].append(test)
    data["expect"].pop("Continuous Printing｜平均噴印重量", None)
    return test


def conclusion_rows(spec: dict) -> dict[str, str]:
    table = slide(spec, "結論")["extras"][0]["table"]["rows"]
    out = {}
    for row in table:
        cells = [c["text"] if isinstance(c, dict) else c for c in row]
        texts = [c if isinstance(c, str) else c[0]["text"] if isinstance(c[0], dict) else c[0] for c in cells]
        for i, text in enumerate(texts[:-1]):
            if isinstance(text, str) and text.endswith("次數"):
                out[text] = texts[-1]
    return out


def test_conclusion_gives_the_range_of_wipes_per_condition():
    data = fresh()
    spec, values = compose(normalize(data))
    assert values["Continuous Printing｜擦拭次數"] == "2 次"                  # 只有一個噴印條件：就是它的次數
    assert "Continuous Printing｜擦拭次數（合計）" not in values
    data = fresh()
    other_condition(data, picks=[["00000023", 38, 3], ["00001007", 36, 3], ["00001032", 35, 2], ["00008000", 20, 1],
                                 ["00012000", 18, 1], ["00021572", 5, 2]],
                    marks={"00001032": "擦拭"}, before={"00001007": "擦拭前"})
    spec, values = compose(normalize(data))
    assert values["Continuous Printing｜擦拭次數"] == "1–2 次"                # 不全部加起來（不是 3 次）
    assert conclusion_rows(spec) == {"擦拭次數": "1–2 次"}
    data = fresh()
    other_condition(data)
    spec, values = compose(normalize(data))
    assert values["Continuous Printing｜擦拭次數"] == "2 次"                  # 各條件都一樣：只寫那個次數


def test_close_marks_count_once_and_only_one_print_is_labelled():
    data = fresh()
    test = data["cp"]["tests"][0]
    test["marks"] = {"00001032": "擦拭", "00001040": "擦拭", "00016038": "擦拭", "00016047": "擦拭"}
    spec, values = compose(normalize(data))
    assert values["Continuous Printing｜擦拭次數"] == "2 次"                  # 4 個標註、2 次擦拭
    table = slide(spec, "Continuous Printing｜20.7°C｜1P/1s")["extras"][0]["table"]["rows"]
    labels = {row[0]["text"][0]: row[0]["text"][1] for row in table[1:] if isinstance(row[0]["text"], list)}
    assert labels == {"00001007": "擦拭前", "00001032": "擦拭", "00016009": "擦拭前", "00016038": "擦拭"}
    test["shown"] = {"00001040": "00001040"}                                   # shown 要寫在最前面的那個標註
    with pytest.raises(ComposeError, match="最前面的那個標註"):
        compose(normalize(data))


def test_purges_are_grouped_and_ranged_like_wipes():
    data = fresh()
    other_condition(data)                            # 另一個條件：擦拭 2 次、沒有抽墨
    test = data["cp"]["tests"][0]
    test["marks"] = {"00001032": "抽墨", "00016038": "擦拭"}
    test["before"] = {"00001007": "抽墨前", "00016009": "擦拭前"}
    spec, values = compose(normalize(data))
    assert values["Continuous Printing｜擦拭次數"] == "1–2 次" and values["Continuous Printing｜抽墨次數"] == "0–1 次"
    assert conclusion_rows(spec) == {"擦拭次數": "1–2 次", "抽墨次數": "0–1 次"}


CONSECUTIVE = [["00000023", 38, 3], ["00001007", 36, 3], ["00001032", 35, 2], ["00001040", 35, 3],
               ["00016009", 16, 2], ["00016038", 14, 2]]


@pytest.mark.parametrize("change, message", [
    # 擦拭之後連續噴印的圖又取了一張（使用者說的「連續截圖」）
    (lambda t: t.update(picks=CONSECUTIVE, span=["00000003", "00021573"]), "只取一組"),
    # 同一次擦拭寫了兩個擦拭前
    (lambda t: (t["picks"].__setitem__(0, ["00001001", 39, 1]), t["before"].update({"00001001": "擦拭前"}),
                t.update(span=["00000003", "00021573"])), "只有一個擦拭前"),
    # 擦拭沒有擦拭前
    (lambda t: t["before"].pop("00016009"), "只有一個擦拭前"),
    # 擦拭前和擦拭之間夾了別的取樣
    (lambda t: (t["marks"].pop("00001032"), t["marks"].update({"00016000": "擦拭"}), t["before"].pop("00016009"),
                t["before"].pop("00001007"), t["before"].update({"00015990": "擦拭前"}),
                t.update(picks=[["00000023", 38, 3], ["00001032", 35, 2], ["00015990", 16, 1], ["00015995", 16, 2],
                                ["00016038", 14, 2], ["00021572", 5, 2]], shown={"00016000": "00016038"})),
     "下一張要是擦拭"),
    # 寫成「抽墨前」的擦拭前
    (lambda t: t["before"].update({"00001007": "抽墨前"}), "要寫「擦拭前」"),
    # 擦拭和抽墨緊接著：還沒有定義
    (lambda t: t["marks"].update({"00001100": "抽墨"}), "先問使用者"),
])
def test_wipe_pairs_are_checked(change, message):
    data = fresh()
    change(data["cp"]["tests"][0])
    with pytest.raises(ComposeError, match=message):
        compose(normalize(data))


# ---------------------------------------------------------------- 已交付的報告維持原樣
def test_delivered_reports_keep_the_total_and_every_mark():
    assert len(DELIVERED) == 4
    for folder in DELIVERED:
        data = raw(folder)
        assert data["cp_marks"] == EACH_MARK and folder.name[:8] < "20261223"
        spec, values = compose(normalize(data))
        assert spec_text(spec) == (folder / "spec.json").read_text(encoding="utf-8")
        assert "Continuous Printing｜擦拭次數（合計）" in values


def test_the_old_rule_is_only_for_reports_made_before_1223():
    data = normalize(raw(SECOND))
    assert old_wipe_rule("20261217-001_DP-3K-2_墨水測試報告", data) is None
    assert "把這一行拿掉" in old_wipe_rule("20261223-001_DP-3K-2_墨水測試報告", data)
    assert "把這一行拿掉" in old_wipe_rule("20270105-K7Q_某產品", data)
    assert old_wipe_rule("20261223-001_DP-3K-2_墨水測試報告", normalize(fresh())) is None
    bad = raw(SECOND)
    bad["cp_marks"] = "合計"
    with pytest.raises(ReadingsError, match="各算一次"):
        normalize(bad)
