"""報告的頁序（使用者 2026-12-16）。

「這份報告顯示的邏輯由最前到最後一律是封面、結論、OD值、Decap值、Working Frequency、附著力、乾燥時間、連續噴印、
防水測試、抗UV測試、Shelf life、測試總覽、封底。如果是同一個項目則由溫度高在前……連續噴印如果溫度相同，
則在按照噴印速度排列，例如3P/1sec在1P/1sec之前，先看溫度在看噴印速度」——和讀數檔寫的順序無關。
"""

from __future__ import annotations

import copy
import random
from pathlib import Path

import pytest
import yaml

from anser_report import testtypes
from anser_report.compose import ComposeError, compose, prints_per_second, celsius, spec_text
from anser_report.readings import TEST_KEYS, normalize

REPO = Path(__file__).resolve().parents[1]
SIGMA = REPO / "reports" / "20261209-001_OD與Decap測試"
DP3K = REPO / "reports" / "20261211-001_大字連續噴印"

# 投影片標題的開頭 → 測試項目
TITLE_ITEMS = {"Resolution": "od", "Decap Time": "decap", "Working Frequency": "wf", "Substrate": "substrate",
               "Dry Time": "dry", "Continuous Printing": "cp", "Shelf Life": "shelf_life"}


def raw(folder: Path) -> dict:
    return yaml.safe_load((folder / "readings.yaml").read_text(encoding="utf-8"))


def titles(spec: dict) -> list[str]:
    """表格頁的標題；封面、結束寫投影片類型。"""
    return [slide["type"] if slide["type"] in ("封面", "結束") else slide["fields"]["標題"] for slide in spec["slides"]]


def items_in_order(spec: dict) -> list[str]:
    out = []
    for title in titles(spec):
        key = next((key for head, key in TITLE_ITEMS.items() if title.startswith(head)), None)
        if key and (not out or out[-1] != key):
            out.append(key)
    return out


def test_every_item_has_a_place_in_the_order():
    assert set(TEST_KEYS) <= set(testtypes.REPORT_ORDER)
    assert testtypes.REPORT_ORDER == ("od", "decap", "wf", "substrate", "dry", "cp", "waterproof", "uv", "shelf_life")
    for test_type in testtypes.DEFINED.values():
        keys = [item.key for item in test_type.items]
        assert keys == sorted(keys, key=testtypes.REPORT_ORDER.index)


@pytest.mark.parametrize("folder", [SIGMA, DP3K], ids=["Sigma plus", "DP-3K-2"])
def test_delivered_reports_follow_the_order(folder):
    spec, _ = compose(normalize(raw(folder)))
    names = titles(spec)
    assert names[0] == "封面" and names[1].startswith("結論") and names[-1] == "結束"
    assert names[-2].startswith("測試總覽")
    order = items_in_order(spec)
    assert order == sorted(order, key=testtypes.REPORT_ORDER.index)
    decap = [t for t in names if t.startswith("Decap Time｜") and "結果總表" not in t]
    assert [t.split("｜")[1].split()[0] for t in decap] == ["高溫", "室溫", "低溫"]


def test_shuffled_readings_give_the_same_report():
    """讀數檔的噴印條件、Decap 的溫度寫成什麼順序都一樣：報告照溫度、速度排（Sigma plus 第十八版本來就是這個順序）。"""
    data = raw(SIGMA)
    committed = (SIGMA / "spec.json").read_text(encoding="utf-8")
    for seed in range(3):
        shuffled = copy.deepcopy(data)
        random.Random(seed).shuffle(shuffled["cp"]["tests"])
        random.Random(seed + 10).shuffle(shuffled["decap"]["conditions"])
        spec, _ = compose(normalize(shuffled))
        assert spec_text(spec) == committed
    # 一吋的室溫（各機型溫度不一樣、條件沒有寫溫度）也排得出來
    data = raw(DP3K)
    data["decap"]["conditions"].reverse()
    spec, _ = compose(normalize(data))
    assert spec_text(spec) == (DP3K / "spec.json").read_text(encoding="utf-8")


def test_continuous_printing_temperature_first_then_speed():
    data = raw(SIGMA)
    spec, _ = compose(normalize(data))
    cp = [t.split(" (")[0] for t in titles(spec) if t.startswith("Continuous Printing")]
    cp = list(dict.fromkeys(cp))                     # 兩頁的條件只算一次
    conds = [tuple(t.split("｜")[1:3]) for t in cp]
    assert conds == [(temp, rate) for temp in ("35°C", "25°C", "15°C") for rate in ("3P/1s", "1P/1s", "1P/3s")]
    # 測試總覽的連續噴印也是同樣的順序
    overview = [s for s in spec["slides"] if (s.get("fields") or {}).get("標題", "").startswith("測試總覽")]
    rows = [row for s in overview for extra in s["extras"] for row in extra.get("table", {}).get("rows", [])
            if any(isinstance(cell, str) and cell.endswith("°C") for cell in row) and any(
                isinstance(cell, str) and "P/" in cell for cell in row)]
    seen = [(next(c for c in row if isinstance(c, str) and c.endswith("°C")),
             next(c for c in row if isinstance(c, str) and "P/" in c)) for row in rows]
    assert seen == conds


def test_same_condition_keeps_the_order_of_receipt():
    """同一個機型、同一個條件好幾組（#1、#2、#3）：維持收到紙本的順序。"""
    spec, _ = compose(normalize(raw(DP3K)))
    cp = [t for t in titles(spec) if t.startswith("Continuous Printing")]
    assert [t.split("｜")[3].split()[0] for t in cp] == ["#1", "#2", "#3", "#3"]


def test_decap_label_must_agree_with_the_temperature():
    data = raw(SIGMA)
    high = next(c for c in data["decap"]["conditions"] if c["label"] == "高溫")
    high["temp"] = "10°C"                            # 寫「高溫」卻比低溫還冷：停下來問
    with pytest.raises(ComposeError, match="高溫／室溫／低溫"):
        compose(normalize(data))


def test_speed_and_temperature_helpers():
    assert prints_per_second("1S3P") > prints_per_second("1S1P") > prints_per_second("3S1P")
    assert celsius("20.5°C") == 20.5 and celsius("35°C") == 35 and celsius(None) is None
