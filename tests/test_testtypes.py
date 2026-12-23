"""測試類型（墨匣測試）：一種類型＝一套固定的工作流定義；類型之間不混用，沒有預設值。"""

from __future__ import annotations

import copy
import dataclasses
from pathlib import Path

import pytest
import yaml

from anser_report import classify as C
from anser_report import compose as P
from anser_report import counts, testtypes as T
from anser_report.cli import PICK_SIZES, main
from anser_report.readings import NO_SCHEMA, READINGS, TEST_KEYS, ReadingsError, normalize

from test_workflow import real_format, small  # noqa: F401  （real_format 是夾具）

REPO = Path(__file__).resolve().parents[1]
SOLVENT = T.get(T.SOLVENT_HALF)


# ---------------------------------------------------------------- 名稱
@pytest.mark.parametrize("written", ["溶劑半吋墨匣測試", "溶劑半寸墨匣測試", "溶劑半吋卡匣測試", " 溶劑 半吋 墨匣 ", "溶劑半吋"])
def test_names_are_recognised_however_they_are_written(written):
    assert T.get(written) is SOLVENT


@pytest.mark.parametrize("written, expected", [
    ("溶劑一寸墨匣測試", T.SOLVENT_ONE), ("水性1吋卡匣", T.WATER_ONE), ("水性半吋", T.WATER_HALF),
])
def test_the_other_cartridges_have_their_own_types(written, expected):
    assert T.get(written).name == expected


@pytest.mark.parametrize("written, message", [(None, "先問使用者"), ("", "先問使用者"), ("油性半吋", "不認得的測試類型")])
def test_there_is_no_default_type(written, message):
    """沒有指定、或不認得的類型：停下來問，不套用別的類型的規則。"""
    with pytest.raises(T.TestTypeError, match=message):
        T.get(written)


def test_the_four_types_differ_only_where_the_user_said():
    """使用者 2026-12-10 的說明：一吋＝連續噴印改大字；水性＝不測附著力、改測乾燥時間；其餘都相同。
    2026-12-11 補充：一吋卡匣測試的 Working Frequency 會加測一吋的速度噴印。
    2026-12-14 補充：一吋卡匣（溶劑跟水性都適用）的 OD 跟 Decap 噴印的表格不同；OD 多一個 Mask 75%，
    U2SmartONE 默認、X1 有寫才有。"""
    half, one, water, water_one = (T.get(name) for name in (T.SOLVENT_HALF, T.SOLVENT_ONE, T.WATER_HALF, T.WATER_ONE))
    large = dataclasses.replace(half.criteria, cp_text="large", cp_per_slide=6, cp_limit=12,      # 大字：每頁 6 個、最多 12 個
                                wf_inch=("QR code＋一維碼",),                                     # 加測一吋速度噴印：一個等級
                                inch_forms=True, od_mask="Mask 75%", od_mask_default=("U2SmartONE",),   # 一吋的表單、遮罩
                                decap_recovery=True, decap_sheet_rows=5)                          # 每個時間後面一列 Recovery
    assert one.criteria == large and one.keys == half.keys
    assert water.criteria == half.criteria and water_one.criteria == large
    assert water.keys == water_one.keys == ("od", "decap", "wf", "dry", "cp", "waterproof", "shelf_life")   # 乾燥時間取代 Substrate；
        # 只有水性有防水測試（使用者 2026-12-22）
    assert water.criteria.dry_papers == ("銅板紙", "牛皮紙")
    for key in ("od", "decap", "shelf_life"):                         # 半吋的兩個類型、一吋的兩個類型各自一字不差
        assert water.item(key) == half.item(key) and water_one.item(key) == one.item(key)
        base, extra = half.item(key).standards, one.item(key).standards
        assert extra[:len(base)] == base                              # 一吋的只是在半吋的後面多了幾條
    assert "Mask 75%" in "".join(one.item("od").standards) and "U2SmartONE 默認" in "".join(one.item("od").standards)
    assert "16 個點只噴印 12 個點" in "".join(one.item("od").standards)
    assert "Recovery" in "".join(one.item("decap").standards) and "Mask" not in "".join(half.item("od").standards)
    assert not half.criteria.inch_forms and not half.criteria.od_mask and not half.criteria.decap_recovery
    # Working Frequency：半吋的兩個類型一樣；一吋的兩個類型多了加測一吋速度噴印，其餘一字不差
    assert water.item("wf") == half.item("wf") and water_one.item("wf") == one.item("wf")
    assert not half.criteria.wf_inch and not water.criteria.wf_inch
    base, extra = half.item("wf").standards, one.item("wf").standards
    assert extra[:len(base)] == base and T.WF_INCH in "".join(extra[len(base):])
    assert T.WF_INCH in one.differs and T.WF_INCH in water_one.differs
    assert water.item("cp") == half.item("cp") and water_one.item("cp") == one.item("cp")
    # 還沒有收到過紙本的部分才標成待確認：大字的連續噴印、乾燥時間（2026-12-11）、一吋的 OD 與 Decap（2026-12-14）
    # 都收到紙本、已經做得出來；一吋的 Shelf Life（用的 Decap 表單和半吋不同）還沒有收到過
    assert not half.pending and half.tried and not water.pending
    for inch in (one, water_one):
        assert [item.key for item in inch.items if item.pending] == ["shelf_life"]
        assert "還沒有收到過紙本" in inch.item("shelf_life").pending
    assert water.item("dry") == water_one.item("dry")
    assert water.criteria.dry_colors == {"kraft": "牛皮紙", "white": "銅板紙"}         # 黃色底材＝牛皮紙、白色底材＝銅板紙
    assert (water.criteria.dry_baseline, water.criteria.dry_unit, water.criteria.dry_per_slide) == ("B", "sec", 9)
    assert "最大的秒數" in "".join(water.item("dry").standards)
    assert not (one.tried or water.tried or water_one.tried)           # 整個類型確認過的只有溶劑半吋
    assert water_one.trial and water_one.status.startswith("試做中") and not (one.trial or water.trial)
    assert water_one.logic != T.UNTRIED and one.logic == water.logic == T.UNTRIED
    assert "沒墨" in "".join(half.item("cp").standards) and "一欄" in "".join(one.item("cp").standards)


# ---------------------------------------------------------------- 溶劑半吋墨匣測試的定義
def test_solvent_half_is_the_confirmed_workflow():
    """使用者確認過的判斷標準（數值寫在類型的 criteria，compose 只從那裡拿）。"""
    c = SOLVENT.criteria
    assert SOLVENT.keys == ("od", "decap", "wf", "substrate", "cp", "shelf_life")       # 報告上的順序，Shelf Life 最後
    assert c.decap_times == ("BASELINE", "1 MIN", "5 MIN", "10 MIN", "15 MIN", "20 MIN", "30 MIN", "60 MIN", "120 MIN")
    assert c.wf_columns[c.wf_judge] == "QR code＋一維碼" and c.wf_pass == "AB"           # QR code＋一維碼達 B 以上
    assert (c.score_max, c.adhere) == (5, 3)                                             # 3 分以上算附著
    assert c.cp_humidity == {"35°C": "50%", "25°C": "70%", "15°C": "30%"}
    assert (c.cp_per_slide, c.cp_limit, c.wipe_gap) == (8, 16, 200)
    assert c.shelf_base == "室溫" and c.siblings == (("U2 ProS", "U2 Smart"),) and c.comma_params == ("U2",)


def test_tools_use_the_same_numbers_as_the_definition():
    """pick 與擦拭異常的預設值要和類型的定義一樣（不一樣＝有一邊改了、另一邊沒改）。"""
    c = SOLVENT.criteria
    assert PICK_SIZES["small"] == (c.cp_per_slide, c.cp_limit)
    assert counts.WIPE_GAP == c.wipe_gap
    assert counts.SAME_WIPE == c.same_wipe == 200       # 相差 200 筆以內的擦拭標註是同一次擦拭（使用者 2026-12-23）


def test_every_defined_type_is_complete():
    for test_type in T.DEFINED.values():
        assert test_type.name in P.COMPOSERS                        # 有登記報告的排法
        assert set(test_type.keys) <= set(TEST_KEYS)                # 讀數檔認得這些項目
        ready = {item.key for item in test_type.items if not item.pending}
        assert ready <= set(C.BY_KEY) and not ready & set(NO_SCHEMA)        # 定義完的項目：有判定條件、有讀數的寫法
        table = {item.key for item in C.tests_for(test_type)}
        assert table == (set(test_type.keys) & set(C.BY_KEY)) | set(C.COMPATIBLE)      # 再加上補充噴印與空白頁
        assert all(item.standards for item in test_type.items) and test_type.logic and test_type.pages
        assert (test_type.logic == T.UNTRIED) == (not (test_type.tried or test_type.trial))   # 還沒有試做過：版本 .0
        assert not (test_type.tried and test_type.trial)                    # 整個類型確認後，試做的紀錄改寫到 tried
    assert "substrate" not in {item.key for item in C.tests_for(T.get(T.WATER_HALF))}  # 水性不測附著力


def test_document_is_up_to_date():
    """docs/testtypes.md 是定義的輸出：改了定義要重新產生（anser-report types --doc > docs/testtypes.md）。"""
    text = (REPO / "docs" / "testtypes.md").read_text(encoding="utf-8")
    assert text.strip() == T.markdown().strip()


# ---------------------------------------------------------------- 讀數檔與 compose
def test_readings_must_name_a_defined_type():
    raw = small()
    del raw["test_type"]
    with pytest.raises(ReadingsError, match="先問使用者"):
        normalize(raw)
    raw["test_type"] = "油性半吋墨匣測試"
    with pytest.raises(ReadingsError, match="不認得的測試類型"):
        normalize(raw)
    raw["test_type"] = "溶劑半寸卡匣測試"                              # 寫法略有不同：整理成固定的名稱
    assert normalize(raw)["test_type"] == T.SOLVENT_HALF


def cp_test() -> dict:
    """一個連續噴印條件（8 個取樣）。"""
    numbers = [f"{n:08d}" for n in (3, 1000, 2000, 3000, 4000, 5000, 6000, 7000)]
    return {"model": "X1", "temp": "25°C", "rate": "1S1P", "pages": "5-6",
            "weight": {"start": "110.00", "end": "83.00", "used": "27.00"},
            "picks": [[number, 5 if n < 4 else 6, n + 1] for n, number in enumerate(numbers)]}


def test_water_based_types_test_dry_time_instead_of_substrate():
    """水性：不測附著力（Substrate 不能寫），改測乾燥時間（使用者 2026-12-11 說明紙本與判定之後定義完）。"""
    raw = small()
    raw["test_type"] = T.WATER_HALF
    with pytest.raises(ReadingsError, match="沒有這個測試項目"):        # 讀數檔還寫著 Substrate
        normalize(raw)
    del raw["substrate"], raw["pages"][4]
    _, found = P.compose(normalize(raw))                               # OD 與 Decap 和溶劑半吋一樣
    assert found["Decap Time｜室溫｜U2 ProS"] == "20 MIN" and found["Optical Density｜600 x 400"] == "0.92"
    raw["pages"][4] = "dry"                                            # 有一頁是乾燥時間：要有它的讀數
    with pytest.raises(ReadingsError, match="第 4 頁分到 dry，但讀數檔裡沒有 dry 這一段"):
        normalize(raw)
    raw["dry"] = {"tests": [{"model": "X1", "paper": "銅板紙", "page": 4, "prints": [["B", 1], ["3s", 2], ["10s", 3]]}]}
    spec, found = P.compose(normalize(raw))
    assert found["Dry Time｜銅板紙｜X1"] == "10 sec"                    # 最大的秒數；單位寫 sec
    names = [s.get("fields", {}).get("標題") for s in spec["slides"]]
    assert names.index("Dry Time｜X1") > max(i for i, n in enumerate(names) if n and n.startswith("Decap Time"))
    raw["dry"] = {"page": 4}                                           # 寫法不對
    with pytest.raises(ReadingsError, match="tests"):
        normalize(raw)


def test_one_inch_types_use_the_large_text_layout():
    """一吋：連續噴印是大字（每頁 6 個、一欄）。半吋的讀數（8 個）不會被當成大字排。
    OD 與 Decap 用一吋的表單（使用者 2026-12-14）：半吋表單的寫法在一吋的類型會被擋下來（tests/test_inch_forms.py）。"""
    raw = small()
    raw["test_type"] = T.SOLVENT_ONE
    with pytest.raises(ReadingsError, match="少了 sheets"):            # OD 還是半吋表單的寫法
        normalize(raw)
    for key in ("od", "decap"):                                        # 這個測試只看連續噴印：留 Substrate 與連續噴印
        del raw[key]
    raw["pages"] = {4: "substrate"}
    assert P.compose(normalize(raw))[1]["Substrate｜60 sec"] == "2/3"
    raw["cp"] = {"tests": [cp_test()]}
    raw["pages"]["5-6"] = "cp"
    with pytest.raises(P.ComposeError, match="取樣應該有 6 個"):       # 8 個：不是大字一頁的數目
        P.compose(normalize(raw))
    six = copy.deepcopy(raw)
    six["cp"]["tests"][0]["picks"] = [pick for n, pick in enumerate(cp_test()["picks"]) if n not in (2, 5)]
    spec, found = P.compose(normalize(six))
    slide = next(s for s in spec["slides"] if s.get("fields", {}).get("標題") == "Continuous Printing｜25°C｜1P/1s")
    assert "count_large" in str(slide) and "count_large" in spec["options"]["image_sizes"]
    assert found["Continuous Printing｜平均噴印重量"] == "27.00"
    raw["test_type"] = T.SOLVENT_HALF                                  # 同一份讀數在半吋（小字、每頁 8 個）排得出來
    spec, found = P.compose(normalize(raw))
    assert found["Continuous Printing｜平均噴印重量"] == "27.00" and "count_large" not in str(spec)
    assert any(slide.get("fields", {}).get("標題") == "Continuous Printing｜25°C｜1P/1s" for slide in spec["slides"])


def variant(**changes) -> T.TestType:
    """只改幾個判斷標準的另一個類型（測試用：模擬「大同小異」的類型）。"""
    return dataclasses.replace(SOLVENT, name="測試用墨匣測試",
                               criteria=dataclasses.replace(SOLVENT.criteria, **changes))


def test_criteria_come_from_the_type():
    """判斷標準不同的類型，同一份讀數會得到不同的結論——而且不影響溶劑半吋墨匣測試。"""
    raw = small()
    raw["wf"] = {"freqs": ["3K", "6K", "9K"], "tests": [{"model": "X1", "page": 5, "grades": ["AAAA", "AAAB", "AAAC"]}]}
    raw["pages"][5] = "wf"
    readings = normalize(raw)
    base = P.Composer(readings, SOLVENT).conclusions()
    assert base["Substrate｜3 sec"] == "1/3" and base["Working Frequency｜X1"] == "6K"
    assert base["Decap Time｜室溫｜U2 ProS"] == "20 MIN"

    strict = copy.deepcopy(readings)
    strict["substrate"]["rows"][1]["fast"] = 4                        # 4 分：3 分算附著時算，5 分才算附著時不算
    assert P.Composer(strict, SOLVENT).adhesion("3 sec") == "1/3"
    strict["substrate"]["paper_total"]["3 sec"] = "0/3"
    assert P.Composer(strict, variant(adhere=5)).adhesion("3 sec") == "0/3"

    assert P.Composer(readings, variant(wf_pass="A")).conclusions()["Working Frequency｜X1"] == "3K"
    shorter = variant(decap_times=("BASELINE", "30 SEC", "1 MIN", "2 MIN", "3 MIN", "5 MIN", "10 MIN", "20 MIN", "30 MIN"))
    assert P.Composer(readings, shorter).conclusions()["Decap Time｜室溫｜U2 ProS"] == "5 MIN"
    assert P.Composer(readings, SOLVENT).conclusions() == base       # 溶劑半吋墨匣測試不受影響


def test_a_type_without_a_layout_is_not_composed(monkeypatch):
    """定義了類型、但還沒有登記報告的排法：不會默默套用別的類型的排法。"""
    other = variant()
    monkeypatch.setitem(T.DEFINED, other.name, other)
    raw = small()
    raw["test_type"] = other.name
    with pytest.raises(P.ComposeError, match="還沒有指定報告的排法"):
        P.compose(normalize(raw))
    monkeypatch.setitem(P.COMPOSERS, other.name, P.Composer)
    assert P.compose(normalize(raw))[1]["Decap Time｜室溫｜X1"] == "120 MIN"


def test_items_outside_the_type_are_rejected(monkeypatch):
    """這個類型沒有的測試項目：讀數檔不能寫、頁也不能分到那個項目。"""
    fewer = dataclasses.replace(variant(), items=tuple(item for item in SOLVENT.items if item.key != "substrate"))
    monkeypatch.setitem(T.DEFINED, fewer.name, fewer)
    raw = small()
    raw["test_type"] = fewer.name
    with pytest.raises(ReadingsError, match="沒有這個測試項目"):
        normalize(raw)
    del raw["substrate"]
    with pytest.raises(ReadingsError, match="不是可以寫的項目"):
        normalize(raw)
    assert [item.key for item in C.tests_for(fewer)].count("substrate") == 0


# ---------------------------------------------------------------- 工作流
def test_flow_checks_the_type_of_the_readings(real_format, samples, capsys):
    """讀數檔寫的類型要和這份報告指定的類型一樣。"""
    forms = samples["forms"]
    assert main(["new", str(forms["od"]), "--title", "類型", "--id", "T001", "--type", T.SOLVENT_HALF]) == 0
    assert main(["classify"]) == 0
    other = variant()
    T.DEFINED[other.name] = other
    try:
        raw = small()
        raw.update(test_type=other.name, pages={1: "od"})
        for key in ("decap", "substrate"):
            del raw[key]
        path = real_format.reports_dir / "T001" / READINGS
        path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
        capsys.readouterr()
        assert main(["compose"]) == 2
        assert "兩邊要一致" in capsys.readouterr().err
        raw["test_type"] = T.SOLVENT_HALF
        path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
        assert main(["compose"]) == 0
        # 類型換了：舊的判定不算數，要照新類型的條件表重判
        assert main(["types", "--set", other.name]) == 0
        capsys.readouterr()
        assert main(["flow"]) == 1
        assert "下一步（判定每一頁的測試項目）" in capsys.readouterr().out
    finally:
        del T.DEFINED[other.name]


def test_types_command_lists_and_describes(capsys, cfg):
    assert main(["types"]) == 0
    out = capsys.readouterr().out
    assert f"✓ {T.SOLVENT_HALF}｜已確認" in out and f"・ {T.WATER_HALF}｜已定義，還沒有試做" in out
    assert main(["types", "溶劑半吋"]) == 0
    assert "Decap Time＝判定為 OK 的最高 Testing Time" in capsys.readouterr().out
    assert main(["types", "水性半吋"]) == 0
    out = capsys.readouterr().out
    assert "不測附著力" in out and "乾燥時間（Dry Time）（dry）" in out and "待確認" not in out.split("狀態")[1]
    assert "最大的秒數" in out and "Substrate" not in out.split("狀態")[1]
    assert main(["types", "油性半吋"]) == 2
    assert "不認得的測試類型" in capsys.readouterr().err
    assert main(["types", "--doc"]) == 0
    assert capsys.readouterr().out.strip() == T.markdown().strip()
