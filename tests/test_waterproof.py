"""防水測試（Waterproof；使用者 2026-12-22）。

使用者的說明：防水測試＝墨水噴印在紙上後，放置在水中靜置某段時間，之後拿起烘乾測量的黑度；報告必有 initial、
1H、2H、4H、8H、24H；沒有 initial 時拿 OD 值做 initial；不能直接做表格，要做折線圖——以 initial 做標準、以它為 100%，
X 軸是時間、Y 軸是 OD%（例：初始 OD＝1，1H 後 0.8、2H 後 0.6 → 100%、80%、60%）。
使用者對第一份紙本（8 頁）的回答：只看 K；同一個時間取平均；30H 不要畫進圖。
看過試做的折線圖之後（2026-12-22）：只有水性有防水測試。
"""

from __future__ import annotations

import copy
import zipfile
from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image

from anser_report import charts
from anser_report import classify as C
from anser_report import compose as P
from anser_report import strips
from anser_report import testtypes as T
from anser_report.builder import SpecError, build_report, verify_package
from anser_report.cli import main
from anser_report.config import CONFIG_NAME, Config
from anser_report.readings import READINGS, ReadingsError, normalize, referenced_pages
from anser_report.samples import page_extra, page_waterproof, scanify

REPO = Path(__file__).resolve().parents[1]
DPI = 200.0
WATER_ONE, WATER_HALF, SOLVENT_HALF = T.get(T.WATER_ONE), T.get(T.WATER_HALF), T.get(T.SOLVENT_HALF)

# 第一份紙本（使用者 2026-12-22 提供的 8 頁）讀到的內容：[時間, 頁, 浸水前 C/M/Y/K, 浸水後 C/M/Y/K]
FIRST_CASE = [
    ("30h", 1, ["0.96", "0.93", "0.94", "0.94"], ["0.58", "0.58", "0.64", "0.57"]),
    ("1h", 2, ["0.95", "0.92", "0.93", "0.93"], ["0.55", "0.55", "0.60", "0.55"]),
    ("2h", 3, ["0.96", "0.92", "0.94", "0.94"], ["0.52", "0.54", "0.58", "0.53"]),
    ("4h", 4, ["0.97", "0.94", "0.96", "0.95"], ["0.48", "0.50", "0.53", "0.49"]),
    ("8h", 5, ["0.97", "0.94", "0.96", "0.95"], ["0.45", "0.48", "0.50", "0.46"]),
    ("24h", 6, ["0.96", "0.92", "0.94", "0.94"], ["0.43", "0.47", "0.49", "0.45"]),
    ("8h", 7, ["0.93", "0.90", "0.92", "0.91"], ["0.46", "0.49", "0.51", "0.47"]),
    ("24h", 8, ["0.93", "0.90", "0.92", "0.91"], ["0.41", "0.45", "0.44", "0.42"]),
]


def readings(sheets=FIRST_CASE, **more) -> dict:
    return {
        "schema": "anser-report/readings@1", "test_type": T.WATER_ONE, "ink": "DP-TEST",
        "models": {"X1": "11.09 V／2.2 μs"},
        "pages": {f"1-{max(page for _, page, _, _ in sheets)}": "waterproof"},
        "waterproof": {"tests": [{"model": "X1", "sheets": [
            {"time": time, "page": page, **({"before": before} if before else {}), **({"after": after} if after else {})}
            for time, page, before, after in sheets]}]},
        **more,
    }


def simple(*points: tuple[str, str], before: str | None = "1.00") -> list:
    """幾個時間點的 K（其餘三個讀值一樣寫）：``("1h", "0.80")``。"""
    return [(time, n, [before] * 4 if before else None, [k] * 4) for n, (time, k) in enumerate(points, start=1)]


ALL = (("1h", "0.80"), ("2h", "0.60"), ("4h", "0.50"), ("8h", "0.40"), ("24h", "0.30"))


def _slide(spec: dict, title: str) -> dict:
    return next(s for s in spec["slides"] if (s.get("fields") or {}).get("標題", "").startswith(title))


def _chart(spec: dict) -> dict:
    return next(e["chart"] for e in _slide(spec, "Waterproof")["extras"] if "chart" in e)


# ---------------------------------------------------------------- 定義
def test_only_water_based_types_have_the_waterproof_test():
    """使用者 2026-12-22：「只有水性有防水測試。」"""
    for test_type in T.DEFINED.values():
        keys = test_type.keys
        assert ("waterproof" in keys) == (test_type.ink == "水性")
        if test_type.ink != "水性":
            assert not any("Waterproof" in page for page in test_type.pages)
            with pytest.raises(T.TestTypeError, match="沒有「防水測試」這個測試項目"):
                T.item_key("防水測試", test_type)
            continue
        assert keys.index("cp") < keys.index("waterproof") < keys.index("shelf_life")     # 連續噴印 → 防水測試 → Shelf Life
        assert not test_type.item("waterproof").pending
        assert any("Waterproof｜OD% 變化" in page for page in test_type.pages)
        assert "只有水性的類型有防水測試" in "".join(test_type.item("waterproof").standards)
    assert T.NOT_DEFINED == {"uv": "抗 UV 測試"}                     # 還沒有收到紙本的只剩抗 UV 測試
    crit = WATER_ONE.criteria
    assert (crit.wp_initial, crit.wp_times, crit.wp_channel) == ("Initial", ("1H", "2H", "4H", "8H", "24H"), "K")
    for name in ("防水測試", "waterproof", "Waterproof", "防水"):
        assert T.item_key(name, WATER_ONE) == "waterproof"
    text = T.markdown()
    assert "沒有 Initial 時，拿 OD 值做 Initial" in text and "不能直接做表格，要做折線圖" in text


# ---------------------------------------------------------------- 讀數的寫法
def test_readings_of_the_first_case():
    out = normalize(readings())
    sheets = out["waterproof"]["tests"][0]["sheets"]
    assert [sheet["time"] for sheet in sheets] == ["30H", "1H", "2H", "4H", "8H", "24H", "8H", "24H"]   # 1h → 1H
    assert sheets[1] == {"time": "1H", "page": 2, "before": ["0.95", "0.92", "0.93", "0.93"],
                         "after": ["0.55", "0.55", "0.60", "0.55"]}
    assert referenced_pages(out)["waterproof"] == set(range(1, 9))          # 不畫進圖的 30H 那一頁也讀過、記下來了


@pytest.mark.parametrize("change, message", [
    (lambda s: s[0].update(time="30min"), "time 照紙本寫成 1h、24h"),
    (lambda s: s[0].update(time="0h"), "time 照紙本寫成 1h、24h"),
    (lambda s: s[1].pop("after"), "要寫 after"),
    (lambda s: s[1].update(after=[0.55, 0.55, 0.6, 0.55]), "要加引號"),
    (lambda s: s[1].update(after=["0.55", "0.55", "0.60"]), "四個讀值"),
    (lambda s: s[1].update(after=["0.5", "0.55", "0.60", "0.55"]), "小數 2 位"),
    (lambda s: s[1].update(page=1), "重複的頁"),
    (lambda s: s[1].update(strip=1), "不認得的欄位"),
    (lambda s: s[0].update(time="initial"), "讀值寫在 before"),
])
def test_readings_mistakes_are_caught(change, message):
    raw = readings()
    change(raw["waterproof"]["tests"][0]["sheets"])
    with pytest.raises(ReadingsError, match=message):
        normalize(raw)


def test_solvent_reports_cannot_carry_waterproof_readings():
    raw = readings()
    raw["test_type"] = T.SOLVENT_HALF
    with pytest.raises(ReadingsError, match="溶劑半吋墨匣測試沒有這個測試項目"):
        normalize(raw)


def test_one_machine_is_one_group():
    raw = readings()
    raw["waterproof"]["tests"].append(copy.deepcopy(raw["waterproof"]["tests"][0]))
    with pytest.raises(ReadingsError, match="同一個機型寫了兩組"):
        normalize(raw)


# ---------------------------------------------------------------- 算法
def test_user_example_initial_is_100_percent():
    """使用者的例子：初始 OD＝1，1H 後 0.8、2H 後 0.6 → Initial 100%、1H 80%、2H 60%。"""
    spec, found = P.compose(normalize(readings(simple(*ALL))))
    assert found["Waterproof｜X1｜1H"] == "80%" and found["Waterproof｜X1｜2H"] == "60%"
    chart = _chart(spec)
    assert chart["categories"] == ["Initial", "1H", "2H", "4H", "8H", "24H"]
    assert chart["series"] == [{"name": "X1", "values": [100, 80, 60, 50, 40, 30]}]
    assert (chart["x_title"], chart["y_title"], chart["unit"]) == ("浸泡時間", "OD%", "%")
    assert (chart["y_min"], chart["y_max"]) == (0, 100)


def test_first_case_only_k_own_before_average_and_no_30h():
    """第一份紙本：只看 K、每一張除以自己浸水前的 K、同一個時間取平均、30H 不畫進圖（使用者 2026-12-22）。"""
    spec, found = P.compose(normalize(readings()))
    assert found == {
        "Waterproof｜X1｜Initial": "100%（各張紙本自己浸水前的 K）",
        "Waterproof｜X1｜1H": "59%",         # 0.55 ÷ 0.93
        "Waterproof｜X1｜2H": "56%",         # 0.53 ÷ 0.94
        "Waterproof｜X1｜4H": "52%",         # 0.49 ÷ 0.95
        "Waterproof｜X1｜8H": "50%",         # （0.46 ÷ 0.95 ＋ 0.47 ÷ 0.91）÷ 2
        "Waterproof｜X1｜24H": "47%",        # （0.45 ÷ 0.94 ＋ 0.42 ÷ 0.91）÷ 2
        "Waterproof｜X1｜30H（不畫進圖）": "61%",
    }
    chart = _chart(spec)
    assert chart["categories"] == ["Initial", "1H", "2H", "4H", "8H", "24H"] and "30H" not in str(chart)
    assert chart["series"][0]["values"] == [100, 59, 56, 52, 50, 47]


def test_only_k_is_used():
    sheets = [(time, page, before, [after[3], "0.01", "0.99", after[3]]) for time, page, before, after in FIRST_CASE]
    sheets = [(time, page, ["0.01", "0.99", "0.50", before[3]], after) for time, page, before, after in sheets]
    assert P.compose(normalize(readings(sheets)))[1]["Waterproof｜X1｜1H"] == "59%"     # C、M、Y 怎麼變都不影響


def test_average_is_taken_over_the_percentages_of_each_sheet():
    sheets = simple(*ALL[:4]) + [("24h", 5, ["1.00"] * 4, ["0.30"] * 4), ("24h", 6, ["0.50"] * 4, ["0.25"] * 4)]
    found = P.compose(normalize(readings(sheets)))[1]
    assert found["Waterproof｜X1｜24H"] == "40%"         # （30% ＋ 50%）÷ 2；不是把 K 加起來再除


def test_half_rounds_up():
    assert P.Composer.wp_round(P.Fraction(125, 2)) == 63 and P.Composer.wp_round(P.Fraction(249, 4)) == 62


def test_required_times_must_all_be_there():
    with pytest.raises(P.ComposeError, match="必有 Initial、1H、2H、4H、8H、24H.*少了 4H"):
        P.compose(normalize(readings(simple(*[p for p in ALL if p[0] != "4h"]))))


def test_after_higher_than_before_stops():
    sheets = simple(*ALL)
    sheets[0] = ("1h", 1, ["0.55"] * 4, ["0.93"] * 4)               # before／after 寫反了
    with pytest.raises(P.ComposeError, match="有沒有寫反"):
        P.compose(normalize(readings(sheets)))


def test_a_separate_initial_sheet_is_the_100_percent():
    sheets = [("initial", 1, ["0.94", "0.93", "0.94", "0.80"], None)] + [
        (time, n, None, [k] * 4) for n, (time, k) in enumerate(ALL, start=2)]
    found = P.compose(normalize(readings(sheets)))[1]
    assert found["Waterproof｜X1｜Initial"] == "100%（第 1 頁的 K 0.80）"
    assert found["Waterproof｜X1｜1H"] == "100%" and found["Waterproof｜X1｜2H"] == "75%"
    two = sheets + [("initial", 7, ["0.90"] * 4, None)]
    with pytest.raises(P.ComposeError, match="Initial 的紙本有 2 張"):
        P.compose(normalize(readings(two)))
    mixed = [sheets[0], ("1h", 2, ["1.00"] * 4, ["0.80"] * 4)] + sheets[2:]
    with pytest.raises(P.ComposeError, match="用哪一個先問使用者"):
        P.compose(normalize(readings(mixed)))


def test_without_initial_the_od_value_is_the_initial():
    """使用者 2026-12-22：「如果沒有 initial，則拿 OD 值做 initial」。"""
    raw = readings(simple(*ALL, before=None))
    with pytest.raises(P.ComposeError, match="也沒有 X1 的 OD 讀值"):
        P.compose(normalize(copy.deepcopy(raw)))
    raw["pages"] = {"1-5": "waterproof", 6: "od"}
    raw["od"] = {"sheets": [{"model": "X1", "page": 6, "rows": [
        ["300 x 300", "1st", 1, ["1.09", "1.06", "1.09", "1.00"]],
        ["300 x 300", "Recovery", 2, ["1.09", "1.06", "1.09", "0.50"]]]}]}        # Recovery 不用
    found = P.compose(normalize(copy.deepcopy(raw)))[1]
    assert found["Waterproof｜X1｜Initial"] == "100%（OD 值（第 6 頁｜300 x 300）的 K 1.00）"
    assert found["Waterproof｜X1｜1H"] == "80%" and found["Waterproof｜X1｜24H"] == "30%"
    raw["pages"] = {"1-5": "waterproof", "6-7": "od"}
    raw["od"]["sheets"].append({"model": "X1", "page": 7, "mask": "Mask 75%",
                                "rows": [["300 x 300", "1st", 1, ["1.02", "1.00", "1.03", "1.01"]]]})
    with pytest.raises(P.ComposeError, match="OD 讀值有 2 組.*用哪一組先問使用者"):
        P.compose(normalize(raw))


# ---------------------------------------------------------------- 報告
def test_slide_is_a_line_chart_without_a_data_table():
    spec, _ = P.compose(normalize(readings()))
    titles = [(s.get("fields") or {}).get("標題", s["type"]).split("\n")[0] for s in spec["slides"]]
    assert titles == ["DP-TEST", "結論", "Waterproof｜OD% 變化", "測試總覽", "結束"]
    extras = _slide(spec, "Waterproof")["extras"]
    assert [next(key for key in ("chart", "table") if key in extra) for extra in extras] == ["chart", "table"]
    info = extras[1]["table"]["rows"]                                # 右側只有紙本的資訊，沒有每個時間點的數值
    assert [row[0] for row in info] == ["Ink name", "機型", "Fire Parameter", "OD 讀值"]
    assert "59%" not in str(info) and info[-1][1] == "K（Initial＝100%）"
    conclusion = _slide(spec, "結論")["extras"][0]["table"]["rows"]
    assert conclusion[-1][:2] == [{"text": "Waterproof"}, {"text": "24H｜OD%", "tone": "sub"}]
    assert conclusion[-1][2]["text"] == "47%"
    overview = _slide(spec, "測試總覽")["extras"][1]["table"]["rows"]
    assert overview[1][:3] == [{"text": "Waterproof"}, "Initial–24H", "X1"] and overview[1][-1] == "1–8"


def test_one_line_per_machine_and_paper_info_when_written():
    raw = readings(simple(*ALL))
    raw["models"]["U2SmartONE"] = "28.0 97 0 15 4"
    raw["pages"] = {"1-10": "waterproof"}
    raw["waterproof"]["tests"][0].update(date="2026.12.20", temp="25°C", hum="60%")
    raw["waterproof"]["tests"].append({"model": "U2SmartONE", "date": "2026.12.21", "sheets": [
        {"time": time, "page": page, "before": ["1.00"] * 4, "after": [k] * 4}
        for page, (time, k) in enumerate((("1h", "0.90"), ("2h", "0.85"), ("4h", "0.80"), ("8h", "0.75"), ("24h", "0.70")),
                                         start=6)]})
    spec, found = P.compose(normalize(raw))
    chart = _chart(spec)
    assert [line["name"] for line in chart["series"]] == ["X1", "U2SmartONE"]
    assert chart["series"][1]["values"] == [100, 90, 85, 80, 75, 70]
    info = dict((row[0], row[1]) for row in _slide(spec, "Waterproof")["extras"][1]["table"]["rows"])
    assert info["機型"] == "X1／U2SmartONE"
    assert info["Fire Parameter"] == ["X1：11.09 V／2.2 μs", "U2SmartONE：28, 0, 97, 0, 15, 4"]      # U2 系列：數字＋逗點＋空格
    assert info["Testing Date"] == ["X1：2026.12.20", "U2SmartONE：2026.12.21"]
    assert info["Temperature"] == ["X1：25°C", "U2SmartONE：—"]
    assert found["Testing Date"] == "2026.12.20–12.21"
    row = _slide(spec, "結論")["extras"][0]["table"]["rows"][-1]
    assert [cell["text"] for cell in row[2:]] == ["30%", "70%"]


def test_waterproof_sits_between_continuous_printing_and_shelf_life():
    """頁序（使用者 2026-12-16）：…連續噴印、防水測試、抗 UV 測試、Shelf Life、測試總覽。"""
    path = REPO / "reports" / "20261217-002_DP-3K-2_墨水測試報告" / READINGS
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw.pop("expect", None)
    before, _ = P.compose(normalize(copy.deepcopy(raw)))
    raw["pages"]["33-37"] = "waterproof"
    raw["waterproof"] = {"tests": [{"model": "X1", "sheets": [
        {"time": time, "page": page, "before": ["1.00"] * 4, "after": [k] * 4}
        for page, (time, k) in enumerate(ALL, start=33)]}]}
    spec, _ = P.compose(normalize(raw))
    titles = [(s.get("fields") or {}).get("標題", s["type"]).split("\n")[0] for s in spec["slides"]]
    at = titles.index("Waterproof｜OD% 變化")
    assert titles[at - 1].startswith("Continuous Printing") and titles[at + 1].startswith("測試總覽")
    rows = _slide(spec, "結論")["extras"][0]["table"]["rows"]
    groups = [row[0]["text"] for row in rows[2:] if isinstance(row[0], dict) and row[0]["text"] in
              ("Continuous Printing", "Waterproof")]
    assert groups == ["Continuous Printing", "Waterproof"]
    table = _slide(spec, "測試總覽")["extras"][-1]["table"]                # 測試總覽：接在連續噴印的列後面，中間一條分組線
    assert [row[0]["text"] for row in table["rows"][1:]] == ["Continuous Printing", "Waterproof"]
    assert table["hrules"] == [2]
    # 沒有防水測試的報告：一個字都不變
    assert [s for s in spec["slides"] if s not in before["slides"]] != [] and "hrules" not in \
        _slide(before, "測試總覽")["extras"][-1]["table"]


# ---------------------------------------------------------------- 折線圖
CHART = {"categories": ["Initial", "1H", "2H", "4H", "8H", "24H"],
         "series": [{"name": "X1", "values": [100, 59, 56, 52, 50, 47]}],
         "x_title": "浸泡時間", "y_title": "OD%", "y_min": 0, "y_max": 100, "y_step": 20, "unit": "%"}


@pytest.mark.parametrize("change, message", [
    (lambda c: c.update(categories=["Initial"]), "至少 2 個"),
    (lambda c: c.update(series=[]), "至少有一條線"),
    (lambda c: c["series"][0].update(values=[100, 59]), "一樣多"),
    (lambda c: c["series"][0].update(values=[100, "59%", 56, 52, 50, 47]), "要是數字"),
    (lambda c: c.update(series=[{"name": f"M{n}", "values": [100] * 6} for n in range(5)]), "最多 4 條線"),
    (lambda c: c.update(kind="bar"), "只有折線圖"),
    (lambda c: c.update(y_min=100, y_max=0), "y_min 要小於 y_max"),
])
def test_chart_spec_mistakes_are_listed(change, message):
    chart = copy.deepcopy(CHART)
    change(chart)
    assert any(message in problem for problem in charts.check_chart(chart))
    assert charts.check_chart(CHART) == []


def test_labels_keep_clear_of_the_lines_and_are_not_repeated():
    width, height = 17.7 / 2.54 * 72, 13.8 / 2.54 * 72
    sides = charts.label_positions(CHART, width, height)
    assert sides == [["above", "below", "above", "above", "above", "above"]]   # 1H：上面是從 100% 下來的線，數值寫在下面
    two = {**CHART, "series": CHART["series"] + [{"name": "U2SmartONE", "values": [100, 80, 71, 66, 60, 58]}]}
    both = charts.label_positions(two, width, height)
    assert both[1][0] is None                                   # 兩條線的 Initial 都是 100%：只寫一次
    assert all(side in charts.SIDES for line in both for side in line if side is not None)
    assert charts.label_positions(two, width, height) == both                  # 同一份資料永遠同一個結果
    assert charts.describe(CHART) == "X1：Initial 100%、1H 59%、2H 56%、4H 52%、8H 50%、24H 47%"


@pytest.fixture()
def project(tmp_path, monkeypatch) -> Config:
    import shutil

    name = "ANSER公司範本"
    shutil.copytree(REPO / "templates" / name, tmp_path / "templates" / name)
    (tmp_path / CONFIG_NAME).write_text(
        f"timezone: Asia/Taipei\ndefault_format: {name}\nworkflow:\n  require_readings: true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return Config.load(tmp_path)


def test_chart_is_a_native_powerpoint_chart(project, tmp_path):
    spec = {"title": "圖", "slides": [{"type": "表格頁", "fields": {"標題": "Waterproof｜OD% 變化"}, "extras": [
        {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"], "chart": CHART}]}]}
    out = tmp_path / "chart.pptx"
    result = build_report(project, spec, out=out, log=lambda _: None)
    assert result.warnings == [] and verify_package(out) == []
    with zipfile.ZipFile(out) as package:
        names = package.namelist()
        chart = next(name for name in names if name.startswith("ppt/charts/chart") and name.endswith(".xml"))
        xml = package.read(chart).decode("utf-8")
    assert any(name.startswith("ppt/embeddings/") for name in names)            # 圖表的資料（簡報裡點得開）
    assert "<c:lineChart>" in xml and "Initial" in xml and "24H" in xml
    assert xml.count("<c:dLbl>") == 6 and 'c:dLblPos val="b"' in xml            # 每個點一個數值；1H 的寫在下面
    assert "D7000F" in xml and "<c:legend>" not in xml                          # 品牌紅；一條線不放圖例
    assert result.slides[0]["charts"] == ["X1：Initial 100%、1H 59%、2H 56%、4H 52%、8H 50%、24H 47%"]
    broken = copy.deepcopy(spec)
    broken["slides"][0]["extras"][0]["chart"]["series"][0]["values"] = [100, 59]
    with pytest.raises(SpecError, match="一樣多"):
        build_report(project, broken, out=tmp_path / "broken.pptx", log=lambda _: None)


# ---------------------------------------------------------------- 判定
def _bgr(page: Image.Image) -> np.ndarray:
    return np.asarray(page.convert("RGB"))[..., ::-1].copy()


def _judge(page: Image.Image, test_type: T.TestType) -> dict:
    img = _bgr(page)
    found = strips.find_strips(img, DPI)
    records = [strips._record(s, n, img.shape[1], img.shape[0]) for n, s in enumerate(found, start=1)]
    return C.classify_page(img, DPI, records, None, test_type)


@pytest.mark.parametrize("test_type", [WATER_ONE, WATER_HALF])
def test_waterproof_sheet_is_recognised(test_type):
    out = _judge(page_waterproof(), test_type)
    features = out["features"]
    assert features["strips"]["nozzle"] == 0                    # 浸過水、顏色很淡：噴印條的偵測找不到
    assert (features["hand_blocks4"], features["solid_bands"], features["solid_faded"]) == (2, 1, 1)
    assert (out["result"]["test"], out["result"]["sure"]) == ("waterproof", True)
    scanned = _judge(scanify(page_waterproof("24h", fade=0.7), angle=0.5, seed=4), test_type)
    assert scanned["result"]["test"] == "waterproof"
    dark = _judge(page_waterproof(fade=0.0), test_type)         # 沒有變淡（很防水的墨水）：噴印條找得到，仍是防水測試
    assert dark["features"]["strips"]["nozzle"] == 1 and dark["result"]["test"] == "waterproof"


def test_unsure_sheets_are_marked_not_guessed():
    """寧可標「?」，不可判錯：黑筆（量不到手寫字）、只有一組讀值又沒有變淡的（和補充噴印分不出來）。"""
    assert _judge(page_waterproof(pen=(30, 30, 35)), WATER_ONE)["result"]["test"] is None
    one = _judge(page_waterproof(groups=1, fade=0.0), WATER_ONE)["result"]
    assert one["test"] is None and {key for key, _ in one["candidates"]} >= {"waterproof", "extra"}


def test_solvent_types_do_not_take_the_sheet_for_anything_else():
    """只有水性有防水測試：溶劑的類型遇到這種紙本標「?」（先確認測試類型），不會當成補充噴印放進 Decap。"""
    for page in (page_waterproof(), page_waterproof(fade=0.0)):
        result = _judge(page, SOLVENT_HALF)["result"]
        assert result["test"] is None and "waterproof" not in {key for key, _ in result["candidates"]}


def test_extra_prints_are_still_extra():
    """補充噴印（空白紙上的噴嘴測試圖形、旁邊手寫機型與時間）不可以被當成防水測試——模擬頁左下角剛好有 4 行手寫字。"""
    for test_type in (SOLVENT_HALF, WATER_ONE):
        out = _judge(page_extra(), test_type)
        assert out["features"]["hand_blocks4"] == 1 and out["features"]["solid_bands"] == 2
        assert (out["result"]["test"], out["result"]["sure"]) == ("extra", True)


def test_condition_table_lists_the_waterproof_sheet():
    for test_type in T.DEFINED.values():
        keys = [item.key for item in C.tests_for(test_type)]
        assert ("waterproof" in keys) == (test_type.ink == "水性")
        if "waterproof" in keys:
            assert keys.index("waterproof") == keys.index("cp") + 1
    assert "waterproof" in C.CONFIRMABLE and C.BY_KEY["waterproof"] is C.WATERPROOF
    text = C.rules_markdown()
    assert "## Waterproof（防水測試）（`waterproof`）" in text and "兩組 C／M／Y／K 讀值的是防水測試的紙本" in text


# ---------------------------------------------------------------- 工作流：從掃描檔到 PPTX
def test_flow_from_scans_to_a_chart(project, tmp_path, capsys):
    scans = tmp_path / "scans"
    scans.mkdir()
    files = []
    for n, time in enumerate(("1h", "2h", "4h", "8h", "24h"), start=1):
        files.append(scans / f"wp{n}.png")
        scanify(page_waterproof(time), angle=0.0, seed=n, border=False, jpeg_quality=90).save(files[-1], dpi=(200, 200))
    assert main(["new", *map(str, files), "--title", "防水", "--id", "W001", "--type", "水性一吋"]) == 0
    assert main(["strips"]) == 0 and main(["classify"]) == 0
    out = capsys.readouterr().out
    assert "Waterproof（防水測試）：第 1–5 頁" in out and "1-5: waterproof" in out
    raw = readings(simple(*ALL))
    (project.reports_dir / "W001" / READINGS).write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert main(["compose"]) == 0
    assert "Waterproof｜X1｜24H：30%" in capsys.readouterr().out
    assert main(["build", "--no-preview"]) == 0
    assert "⚠" not in capsys.readouterr().out
    pptx = next((project.reports_dir / "W001").glob("*.pptx"))
    with zipfile.ZipFile(pptx) as package:
        assert any(name.startswith("ppt/charts/chart") for name in package.namelist())
    assert verify_package(pptx) == []
