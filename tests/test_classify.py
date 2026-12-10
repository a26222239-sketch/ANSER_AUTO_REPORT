"""測試項目的判定（classify）：模擬的表單與取樣紙要判對；認不得的、模稜兩可的要標「?」而不是硬判。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from anser_report import classify as C
from anser_report.config import CONFIG_NAME, Config
from anser_report.ingest import ingest
from anser_report.job import Job
from anser_report.samples import page_test_form, scanify
from anser_report.strips import detect_job_strips

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def classified(tmp_path_factory, samples) -> dict[str, dict]:
    """把各種模擬頁讀成一份報告、偵測噴印、判定：``{名稱: {"features", "result"}}``。"""
    root = tmp_path_factory.mktemp("classify")
    (root / CONFIG_NAME).write_text("timezone: Asia/Taipei\n", encoding="utf-8")
    cfg = Config.load(root)
    extra = root / "extra"
    extra.mkdir()
    variants = {
        "black_pen": page_test_form("decap", pen=(30, 30, 35)),                       # 黑筆：分不出手寫字
        "two_lines": page_test_form("decap", ink_lines=["Sigma plus", "lot 2"]),      # Ink name 欄寫兩行
        "short_third": page_test_form("shelf_life", ink_lines=["Sigma plus", "shelf life 2", "4m"]),
        "od_half": page_test_form("od", strips=4),                                    # 只填了一半的列
        "decap_skew": page_test_form("decap"),
    }
    files = {**{f"form_{kind}": path for kind, path in samples["forms"].items()},
             "strips": samples["strips"], "content": samples["content"], "counts": samples["counts"]}
    for name, sheet in variants.items():
        files[name] = extra / f"{name}.png"
        scanify(sheet, angle=0.6 if name == "decap_skew" else 0.0, seed=21, border=name == "decap_skew",
                jpeg_quality=90).save(files[name], dpi=(200, 200))
    files["report"] = samples["pdf"]                                                  # 2 頁：報告頁、檢查表單
    job = Job.create(cfg, title="判定", report_id="C001")
    names: list[str] = []
    for name, path in files.items():
        added = ingest(job, cfg, [path], log=lambda _: None)
        names += [name if len(added) == 1 else f"{name}{n}" for n in range(1, len(added) + 1)]
    detect_job_strips(job)
    out = {}
    for name, page in zip(names, job.pages):
        out[name] = C.classify_page(job.load_page(page["index"]), float(page.get("dpi") or 200.0), page["strips"],
                                    page.get("count_other"))
    return out


@pytest.mark.parametrize("name, expected", [
    ("form_od", "od"), ("form_decap", "decap"), ("form_shelf_life", "shelf_life"), ("form_substrate", "substrate"),
    ("form_extra", "extra"), ("form_blank", "blank"), ("content", "wf"), ("counts", "cp"),
    ("od_half", "od"), ("decap_skew", "decap"),
])
def test_known_pages_are_classified(classified, name, expected):
    result = classified[name]["result"]
    assert result["test"] == expected, result
    assert result["sure"] and result["score"] >= C.SURE_SCORE
    assert result["passed"] >= result["total"] - 1          # 條件幾乎全部符合


def test_decap_and_shelf_life_differ_only_by_the_ink_name_cell(classified):
    decap, shelf = classified["form_decap"]["features"], classified["form_shelf_life"]["features"]
    assert decap["ink_name_lines"] == "one" and shelf["ink_name_lines"] == "many"
    assert decap["ink_name_cover"] <= C.CELL_ONE and shelf["ink_name_cover"] >= C.CELL_MANY
    assert decap["ink_name_spread"] <= C.SPREAD_ONE and shelf["ink_name_spread"] >= C.SPREAD_MANY


@pytest.mark.parametrize("name", ["black_pen", "two_lines", "short_third"])
def test_unclear_ink_name_cell_is_left_undecided(classified, name):
    """Ink name 欄量不出是一行還是好幾行：Decap 與 Shelf life 都是候選，標「?」——寧可標「?」，不可判錯。"""
    result = classified[name]["result"]
    assert result["test"] is None and not result["sure"]
    assert {key for key, _ in result["candidates"][:2]} == {"decap", "shelf_life"}
    assert "放大確認" in result["why"]


@pytest.mark.parametrize("name", ["strips", "report1", "report2"])
def test_unknown_pages_are_left_undecided(classified, name):
    """不是已知的表單（別的版面、別的字型）：不可以硬套一個項目。"""
    result = classified[name]["result"]
    assert result["test"] is None, result
    assert result["why"]


def test_features_measure_the_form(classified):
    od, sub, wf, cp = (classified[name]["features"] for name in ("form_od", "form_substrate", "content", "counts"))
    assert od["orientation"] == "landscape" and od["strips"]["nozzle"] == 8
    assert C.ROWS_STRIP[0] <= od["h_rules"] <= C.ROWS_STRIP[1] and od["v_rules"] >= C.FORM_V
    assert od["words"]["title_resolution"] >= C.WORD_FOUND > od["words"]["title_decap_time"]
    assert sub["orientation"] == "portrait" and sub["h_rules"] >= C.ROWS_MANY and sum(sub["strips"].values()) == 0
    assert wf["h_rules"] <= 1 and wf["strips"]["content"] >= 3 and wf["notes_both"] >= 3
    assert cp["strips"]["count"] >= 2 and cp["flipped"] >= 1 and cp["count_other"] >= 1


def test_strips_must_be_detected_first():
    page = np.asarray(page_test_form("decap"))
    result = C.classify_page(page, 200.0, records=None)["result"]
    assert result["test"] is None and "strips" in result["why"]


def test_scoring_rules():
    """必要條件不成立就不是候選；量不到的條件（None）不計分；加分條件成立才計分。"""
    features = {"orientation": "landscape", "h_rules": 0, "v_rules": 0, "words": {}, "ink": 3.0, "hand": None,
                "hand_corner": None, "strips": {"nozzle": 0, "content": 0, "count": 3}, "strips_known": True,
                "aligned": None, "notes_both": None, "notes_right": None, "flipped": 0, "count_other": 0,
                "ink_name_lines": None, "ink_name_cover": None, "ink_name_spread": None}
    cp = C.evaluate(C.BY_KEY["cp"], features)
    assert cp["eligible"] and cp["score"] == 1.0
    assert len(cp["checks"]) == 5                               # 4 個加分條件都沒有成立：不列、不計分
    wf = C.evaluate(C.BY_KEY["wf"], features)
    assert not wf["eligible"]                                   # 沒有圖文噴印
    assert [value for text, value, must in wf["checks"] if "左右兩邊" in text] == [None]   # 灰階掃描量不到
    assert C.classify(features)["test"] == "cp"
    features["flipped"] = 2
    assert len(C.evaluate(C.BY_KEY["cp"], features)["checks"]) == 6


def test_criteria_table_is_complete():
    assert len({test.key for test in C.TESTS}) == len(C.TESTS)
    for test in C.TESTS:
        assert any(check.must for check in test.checks), test.key
        assert test.paper and test.eye and test.confuse and test.report and test.todo
    assert set(C.CONFIRMABLE) - {"skip"} <= set(C.BY_KEY)
    assert all(key in C.BY_KEY for key in C.COMPATIBLE)


def test_consistent_and_page_ranges():
    assert C.consistent("decap", "decap") is True
    assert C.consistent("decap", "shelf_life") is False
    assert C.consistent("extra", "decap") is True and C.consistent("extra", "cp") is False
    assert C.consistent("blank", "skip") is True
    assert C.consistent(None, "od") is None                     # 工具判不出來：不算對不上
    assert C.page_ranges([3, 1, 2, 7, 9, 10]) == "1–3、7、9–10"


def test_rules_document_is_up_to_date():
    """docs/classify.md 是條件表的輸出：改了條件要重新產生（anser-report classify --rules > docs/classify.md）。"""
    text = (REPO / "docs" / "classify.md").read_text(encoding="utf-8")
    assert text.strip() == C.rules_markdown().strip()
