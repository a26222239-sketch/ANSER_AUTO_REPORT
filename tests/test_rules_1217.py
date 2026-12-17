"""使用者 2026-12-17 看過 DP-3K-2 草稿後的兩條規則。

1. Decap：「如果有手寫的部分，優先替換對應的時間，例如手寫10min的結果，則覆蓋10min的測試」——讀數的補充噴印寫
   ``replaces``（它補測的是哪一個 Testing Time）與 ``result``（紙本手寫的 OK／NG）。
2. 連續噴印取樣：初始＝最小筆數到 +50、最終＝最大筆數 −50 到最大筆數、擦拭／抽墨＝和標註同一頁，各取最工整的；
   擦拭前＝原本的擦拭前上下 30 筆（不超過擦拭）、頁面不能有擦拭字眼、必為有缺陷的圖。使用者的回覆：沒有缺陷的圖時
   取最接近擦拭的；區間裡的頁都有擦拭字眼時放寬，但不取那一次擦拭的那一頁。已交付的報告維持原樣。
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

import cv2
import numpy as np

from anser_report import counts as ct
from anser_report.compose import ComposeError, compose, spec_text
from anser_report.readings import ReadingsError, normalize

REPO = Path(__file__).resolve().parents[1]
SIGMA = REPO / "reports" / "20261209-001_OD與Decap測試"
DP3K = REPO / "reports" / "20261211-001_大字連續噴印"
SECOND = REPO / "reports" / "20261217-001_DP-3K-2_墨水測試報告"


def raw(folder: Path) -> dict:
    return yaml.safe_load((folder / "readings.yaml").read_text(encoding="utf-8"))


def slide(spec: dict, title: str) -> dict:
    return next(s for s in spec["slides"] if (s.get("fields") or {}).get("標題") == title)


def cells(table: dict) -> list:
    return [cell for row in table["rows"] for cell in row]


# ---------------------------------------------------------------- 1. Decap：手寫時間的補測覆蓋表格
def test_delivered_reports_keep_their_supplementary_tables():
    """已交付的報告（讀數沒有 replaces）維持原樣：使用者 2026-12-17「維持原樣」。"""
    for folder in (SIGMA, DP3K):
        spec, _ = compose(normalize(raw(folder)))
        assert spec_text(spec) == (folder / "spec.json").read_text(encoding="utf-8")


def test_a_handwritten_retest_replaces_the_row_half_inch():
    data = raw(SIGMA)
    high = next(c for c in data["decap"]["conditions"] if c["label"] == "高溫")
    item = next(e for e in high["extra"] if e["model"] == "U2 ProS")
    item["replaces"] = "1 MIN"                      # 紙本：表單圈 NG，補測（手寫 1 min）依直線判定 OK
    spec, values = compose(normalize(data))
    page = slide(spec, "Decap Time｜高溫 35°C")
    main = page["extras"][0]["table"]["rows"]
    row = next(r for r in main if r[0] == "1 MIN")
    assert row[4] == "OK"                            # U2 ProS 的 Conclusion 換成補測的結果
    assert row[3]["page"] == item["page"] and row[3]["strip"] == item["strip"]
    extra = page["extras"][-1]["table"]["rows"]
    assert all(r[0] != "U2 ProS" for r in extra[1:])  # 它不再列在「補充噴印」的表
    assert values["Decap Time｜高溫｜U2 ProS"] == "20 MIN"


def test_a_handwritten_result_wins_over_the_line_check():
    data = raw(DP3K)
    high = next(c for c in data["decap"]["conditions"] if c["label"] == "高溫")
    item = next(e for e in high["extra"] if e["label"] == "10min")
    item.update(replaces="10 MIN", result="NG")    # 手寫 NG（直線判定是 OK）：以手寫的為準
    spec, values = compose(normalize(data))
    summary = slide(spec, "Decap Time｜結果總表")["extras"][0]["table"]["rows"]
    row = next(r for r in summary if r[0] == "10 MIN")
    assert "NG" in [c if isinstance(c, str) else c.get("text") for c in row[1:3]]
    assert values["Decap Time｜高溫｜X1"] == "30 MIN"   # OK 的最高時間不變


def test_the_second_dp3k2_report_uses_the_10min_retest():
    spec, values = compose(normalize(raw(SECOND)))
    page = slide(spec, "Decap Time｜室溫 20.3°C")
    row = next(r for r in page["extras"][0]["table"]["rows"] if r[0] == "10 MIN")
    assert row[1]["page"] == 4 and row[1]["strip"] == 5 and row[2] == "NG"
    assert values["Decap Time｜室溫｜X1"] == "120 MIN"
    assert len(page["extras"]) == 3                  # 沒有另外的「補充噴印」表


@pytest.mark.parametrize("change, message", [
    ({"replaces": "12 MIN"}, "replaces"),
    ({"result": "NG"}, "replaces"),
    ({"replaces": "10 MIN", "result": "?"}, "result"),
])
def test_retest_fields_are_checked(change, message):
    data = raw(SECOND)
    item = data["decap"]["conditions"][0]["extra"][0]
    for key in ("replaces", "result"):
        item.pop(key, None)
    item.update(change)
    with pytest.raises(ReadingsError, match=message):
        normalize(data)


def test_two_retests_of_the_same_time_stop():
    data = raw(SECOND)
    extra = data["decap"]["conditions"][0]["extra"]
    extra.append(dict(extra[0], strip=3))
    with pytest.raises(ComposeError, match="兩條手寫的補測"):
        compose(normalize(data))


# ---------------------------------------------------------------- 2. 連續噴印的取樣
PAGES = {21573: 5, 21572: 5, 21516: 6, 16039: 14, 16038: 14, 16047: 14, 16046: 14, 16017: 15, 16027: 15,
         16010: 16, 16009: 16, 16002: 16, 16001: 16, 1033: 35, 1032: 35, 1040: 35, 1041: 35,
         1019: 36, 1018: 36, 1007: 36, 1008: 36, 37: 38, 36: 38, 24: 38, 23: 38, 12: 39, 11: 39, 3: 39, 4: 39}


def pick(**more):
    slant = {n: 3.0 for n in PAGES}
    slant.update(more.pop("slant", {}))
    args = dict(marked=[1032, 16038], limit=12, per_slide=6, slant=slant, pages=PAGES, mark_pages=[14, 15, 35, 36, 37])
    args.update(more)
    return {c["why"] + ("" if "mark" not in c else f":{c['mark']}"): c for c in ct.pick_counts(sorted(PAGES), **args)}


def test_ends_are_the_neatest_inside_the_50_count_windows():
    got = pick(slant={36: 0.2, 21572: 0.5, 21516: 0.0})
    assert got["min"]["number"] == 36 and got["min"]["window"] == [3, 53]
    assert got["max"]["number"] == 21572            # 21516 更直，但在 21523–21573 之外
    got = pick()                                     # 都一樣斜：取最邊的那一個
    assert got["min"]["number"] == 3 and got["max"]["number"] == 21573


def test_the_wipe_takes_the_neatest_print_on_its_own_page():
    got = pick(slant={1040: 0.1, 1019: 0.0})
    assert got["marked:1032"]["number"] == 1040     # 使用者的例子：擦拭 1032 那頁，1040 更筆直
    got = pick(prefer=[1041])                        # 目視選定（pick --neat）優先
    assert got["marked:1032"]["number"] == 1041
    got = pick(slant={1033: 0.1})
    assert got["marked:1032"]["number"] == 1033


def test_before_wipe_is_within_30_of_the_old_before_and_avoids_marked_pages():
    got = pick()
    before = got["before:16038"]
    assert before["basis"] == 16027 and before["window"] == [15997, 16037]
    assert before["number"] == 16010 and not before["relaxed"]          # 第 15 頁寫了擦拭：不取 16027、16017
    assert not before["defect"]                                         # 沒有缺陷的圖：取最接近擦拭的
    got = pick(defective=[16002])
    assert got["before:16038"]["number"] == 16002 and got["before:16038"]["defect"]   # 有缺陷的優先
    relaxed = pick()["before:1032"]                                     # 1007–1019 都在寫了擦拭的第 36 頁
    assert relaxed["relaxed"] and relaxed["number"] == 1019 and relaxed["window"] == [989, 1031]


def test_before_wipe_never_comes_from_the_wipe_page_itself():
    pages = dict(PAGES)
    for n in (1019, 1018, 1007, 1008):
        pages[n] = 35                                                   # 擦拭前的圖都和擦拭在同一頁
    with pytest.raises(ValueError, match="先問使用者"):
        ct.pick_counts(sorted(pages), marked=[1032, 16038], limit=12, per_slide=6, pages=pages)


def test_cut_prints_are_never_taken():
    got = pick(unfit=[36, 37, 24, 23, 12, 11, 4, 3])
    assert got["min"].get("fallback")                                   # 初始的區間裡都被切掉：退回最邊的
    got = pick(unfit=[16010, 16009], slant={16002: 0.0})
    assert got["before:16038"]["number"] == 16002


def test_without_pages_the_old_rule_is_unchanged():
    old = ct.pick_counts(sorted(PAGES), marked=[1032, 16038], limit=12, per_slide=6)
    assert [c["number"] for c in old if c["why"] in ("min", "max")] == [3, 21573]
    assert {c["number"] for c in old if c["why"] == "before"} == {1019, 16027}


def test_a_wipe_gap_over_200_is_still_flagged():
    """擦拭前與擦拭後相差超過 200 視為異常（使用者 2026-12-10）：新的取法照樣標出來（多半是少掃了取樣紙）。"""
    pages = {n: 1 for n in (10, 20, 40, 60)} | {6565: 2, 6550: 2} | {84408: 3, 84420: 3, 90000: 4}
    chosen = ct.pick_counts(sorted(pages), marked=[84408], limit=8, pages=pages)
    shown = next(c for c in chosen if c["why"] == "marked")
    assert ct.wipe_abnormal(shown["gap"]) and shown["gap"] == 84408 - 6565


def test_defect_measure_flags_prints_with_missing_ink():
    assert ct.suspect_defects({1: 0.01, 2: 0.012, 3: 0.011, 4: 0.09}) == {4}
    assert ct.suspect_defects({1: None}) == set()


# ---------------------------------------------------------------- 2. 讀數檔：shown、span、mark_pages
def test_wipe_label_goes_under_the_shown_print_and_span_gives_the_count():
    spec, values = compose(normalize(raw(SECOND)))
    page = slide(spec, "Continuous Printing｜20.7°C｜1P/1s")      # 溫度一律按照紙本（使用者 2026-12-17）
    table = page["extras"][0]["table"]["rows"]
    labels = {row[0]["text"][0]: row[0]["text"][1] for row in table[1:] if isinstance(row[0]["text"], list)}
    assert labels == {"00001007": "擦拭前", "00001032": "擦拭", "00016009": "擦拭前", "00016038": "擦拭"}
    assert values["Continuous Printing｜最低噴印重量的筆數"] == "21,573 筆"     # 紙上的最後一筆（span）
    assert values["Continuous Printing｜擦拭次數（合計）"] == "2 次"
    info = page["extras"][1]["table"]["rows"]
    assert ["取樣的計數", "00000003–00021573"] in info
    assert ["Temperature", "20.7°C"] in info and ["Humidity", "71%"] in info


@pytest.mark.parametrize("change, message", [
    (lambda t: t.update(shown={"00001032": "00001008"}), "不能比標註的號碼小"),
    (lambda t: t.update(span=["00000040", "00021573"]), "span"),
    (lambda t: t["picks"].__setitem__(1, ["00001007", 35, 1]), "同一頁"),
])
def test_cp_new_fields_are_checked(change, message):
    data = raw(SECOND)
    change(data["cp"]["tests"][0])
    with pytest.raises(ComposeError, match=message):
        compose(normalize(data))


# ---------------------------------------------------------------- 溫度一律按照紙本、嚴格選筆直的
def test_paper_temperature_and_humidity_are_used_as_written():
    data = raw(SECOND)
    test = data["cp"]["tests"][0]
    assert test["temp"] == "20.7°C" and test["hum"] == "71%"      # 紙本（檔名、草稿寫 25°C 的不算）
    test["temp"], test["hum"] = "25°C", "68%"                        # 和濕度表（70%）不一樣：照紙本，不停下來
    spec, values = compose(normalize(data))
    assert "25°C／68%" in values["Continuous Printing｜最低噴印重量"]
    del test["hum"]                                                  # 紙本沒寫濕度：照濕度表補
    _, values = compose(normalize(data))
    assert "25°C／70%" in values["Continuous Printing｜最低噴印重量"]
    test["temp"] = "20.7°C"                                          # 溫度不在濕度表、紙本又沒寫濕度：停下來問
    with pytest.raises(ComposeError, match="濕度表"):
        compose(normalize(data))


def test_straightness_is_compared_strictly():
    """使用者 2026-12-17：「你要確保選筆直的，並且全部重新篩選，把選筆直的邏輯要嚴格執行」。"""
    slant = {1032: 1.7, 1040: 3.4, 1033: -8.5, 1041: -5.7, 1019: -4.0, 1018: 2.3, 1008: -1.7, 1007: 2.3,
             16009: 4.0, 16010: -6.3, 16002: -8.0, 16001: 5.1, 36: -0.6, 23: 1.1, 21572: 4.0, 21573: -4.6}
    got = pick(slant=slant)
    assert got["marked:1032"]["number"] == 1032        # 1.7° 比 3.4° 直（以前兩個都算「略斜」）
    assert got["before:1032"]["number"] == 1008        # 1.7° 比 2.3° 直，即使 1018 比較接近擦拭
    assert got["before:16038"]["number"] == 16009      # 都歪：取最不歪的
    assert got["min"]["number"] == 36 and got["max"]["number"] == 21572
    assert ct._straightness(None) == ct.UNMEASURED and ct._straightness(-1.7) == 1.7


# ---------------------------------------------------------------- 工整＝斜度、排列、字距、同字寬窄
def drawn(number: str, rise=None, widen=None) -> np.ndarray:
    """合成一個切好的大字計數噴印：``rise``＝每個字往上移幾個像素（V 字排列），``widen``＝每個字的寬度倍數（忽大忽小）。"""
    rise = rise or [0] * len(number)
    widen = widen or [1.0] * len(number)
    glyphs = []
    for digit, scale in zip(number, widen):
        pad = np.full((160, 120), 255, np.uint8)
        cv2.putText(pad, digit, (8, 130), cv2.FONT_HERSHEY_SIMPLEX, 4.2, 0, 14, cv2.LINE_AA)
        ys, xs = np.where(pad < 128)
        glyph = pad[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        glyphs.append(cv2.resize(glyph, (max(1, round(glyph.shape[1] * scale)), glyph.shape[0])))
    height = max(g.shape[0] for g in glyphs)
    canvas = np.full((height + 80, sum(g.shape[1] for g in glyphs) + 30 * len(glyphs) + 40), 255, np.uint8)
    x = 30
    for glyph, up in zip(glyphs, rise):
        y = 40 - up + (height - glyph.shape[0])
        canvas[y:y + glyph.shape[0], x:x + glyph.shape[1]] = np.minimum(canvas[y:y + glyph.shape[0], x:x + glyph.shape[1]], glyph)
        x += glyph.shape[1] + 30
    return cv2.cvtColor(canvas, cv2.COLOR_GRAY2BGR)


def test_neatness_sees_a_v_shape_and_uneven_widths():
    """使用者 2026-12-17：「36 看起來像 V 字排列，1008 看起來字體忽大忽小」——工整不只看斜度。"""
    neat = ct.print_shape(drawn("00001007"), "00001007")
    v_shape = ct.print_shape(drawn("00000036", rise=[0, -8, -16, -24, -24, -16, -8, 0]), "00000036")
    uneven = ct.print_shape(drawn("00001008", widen=[1.0, 1.3, 0.85, 1.0, 1.0, 1.0, 1.15, 1.0]), "00001008")
    assert neat["wave"] < 2 and neat["width"] < 5 and neat["pitch"] < 5
    assert v_shape["wave"] > neat["wave"] + 5                       # 字的中心高低起伏
    assert uneven["width"] > 25                                     # 同樣是 0，最寬比最窄多 50% 以上
    assert ct.neat_penalty(neat) < ct.neat_penalty(v_shape) and ct.neat_penalty(neat) < ct.neat_penalty(uneven)
    # 切圖左右顛倒（字讀不出來、方向是推定的）時，同字寬窄照樣量得到：號碼正讀、反讀各對一次
    flipped = ct.print_shape(drawn("00001008", widen=[1.0, 1.3, 0.85, 1.0, 1.0, 1.0, 1.15, 1.0])[:, ::-1], "00001008")
    assert flipped["width"] == pytest.approx(uneven["width"], abs=2)
    # 字切不出來（小字 4 行、字數不對）時只看斜度，其他三項各算固定的量，不影響比較
    assert ct.print_shape(drawn("0000100"), "00001007")["width"] is None


def test_pick_ranks_by_the_neatness_score():
    """這一份報告（20261217-001）實際量到的工整分數：初始取 23（36 字高低起伏），擦拭前取 1007（1008 的 0 寬窄不一）。"""
    slant = {1032: 1.7, 1040: 3.4, 1033: -8.5, 1041: -5.7, 1019: 4.6, 1018: 2.3, 1008: -1.7, 1007: 2.3,
             16009: 4.0, 16010: -6.3, 16002: -8.0, 16001: 5.1, 36: -0.6, 23: 1.1, 21572: 4.0, 21573: -4.6}
    neat = {23: 0.99, 11: 2.02, 36: 2.81, 3: 4.01, 24: 4.88, 12: 5.55, 4: 6.65, 37: 9.0,
            1007: 2.07, 1018: 3.17, 1019: 5.26, 1008: 6.01, 1032: 1.54, 1040: 2.10, 1041: 5.88, 1033: 8.03,
            16038: 2.55, 16039: 4.25, 16047: 4.51, 16046: 4.57, 16009: 3.43, 16001: 4.34, 16002: 5.71, 16010: 6.66,
            21572: 3.24, 21573: 4.01, 21516: 3.0, 16017: 4.0, 16027: 4.0}
    assert pick(slant=slant)["min"]["number"] == 36                  # 只看斜度：36 最直
    got = pick(slant=slant, neat=neat)
    assert got["min"]["number"] == 23 and got["before:1032"]["number"] == 1007
    assert got["marked:1032"]["number"] == 1032 and got["marked:16038"]["number"] == 16038
    assert got["before:16038"]["number"] == 16009 and got["max"]["number"] == 21572
    assert {36, 11} <= set(got["min"]["candidates"]) and 1008 in got["before:1032"]["candidates"]
    assert pick(slant=slant, neat=neat, prefer=[36])["min"]["number"] == 36   # 工具量錯時的目視選定仍優先


# ---------------------------------------------------------------- 測試總覽：Fire Parameter 欄放不下時加寬
def test_overview_fire_column_widens_only_when_needed():
    """參數被紙邊切掉、照讀到的寫並加「…」時比較寬（第三份 DP-3K-2，2026-12-17）：從第 1 欄挪寬度；放得下就不動。"""
    from anser_report.compose import Composer

    header = ["測試項目", "條件", "機型", "Fire Parameter", "Temperature", "Humidity", "Testing Date", "掃描頁"]
    widths = [6.7, 3.6, 2.7, 4.7, 3.2, 2.5, 3.3, 2.5]
    table = {"rows": [header, ["Continuous Printing", "1P/1s", "X1", "11090/261/221/0/29…", "15°C", "30%", "2026.12.17",
                               "1–32"]], "col_widths": widths, "font_size": 12}
    wide = Composer.fit_fire(table)["col_widths"]
    assert wide[3] > widths[3] and wide[0] < widths[0] and sum(wide) == pytest.approx(sum(widths))
    table["rows"][1][3] = "8.47 V／1.9 μs"
    assert Composer.fit_fire(table)["col_widths"] == widths
    spec, _ = compose(normalize(raw(REPO / "reports" / "20261217-002_DP-3K-2_墨水測試報告")))
    overview = slide(spec, "測試總覽")["extras"][1]["table"]
    assert overview["col_widths"][3] > 4.7
