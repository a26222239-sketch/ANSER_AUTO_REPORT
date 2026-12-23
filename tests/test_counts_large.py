"""大字的連續噴印（一吋墨匣）：偵測、翻正、讀號碼、「沒墨」的最後一筆、每頁 6 個的排法與判定
（使用模擬的大字取樣紙：上半張上下鏡像、下半張左右鏡像，和實際的紙本一樣）。"""

from __future__ import annotations

import numpy as np
import pytest

from anser_report import classify as C
from anser_report import compose as P
from anser_report import counts as ct
from anser_report import counts_large as cl
from anser_report import strips as st
from anser_report import testtypes as T
from anser_report.cli import main
from anser_report.crop import make_crop
from anser_report.imgio import read_image, to_gray
from anser_report.ingest import ingest
from anser_report.job import Job
from anser_report.readings import ReadingsError, normalize
from anser_report.samples import LARGE_PRINTS, draw_large_count, page_counts_large, scanify
from anser_report.template import import_template

NUMBERS = [number for number, *_ in LARGE_PRINTS]
UPPER, LOWER = (False, True), (True, True)        # (轉 180°, 上下鏡像)：上半張上下鏡像、下半張左右鏡像


@pytest.fixture(scope="module")
def large_page():
    page, truth = page_counts_large()
    return np.asarray(scanify(page, angle=0.0, seed=6, border=False, jpeg_quality=90)), truth


@pytest.fixture(scope="module")
def last_page():
    page, truth = page_counts_large(last=True)
    return np.asarray(scanify(page, angle=0.0, seed=7, border=False, jpeg_quality=90)), truth


@pytest.fixture()
def large_job(cfg, samples, master):
    """小字的取樣紙（第 1 頁）、大字的取樣紙（第 2 頁）、大字墨水用完的最後一張（第 3 頁）。"""
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="大字連續噴印", report_id="L001")
    ingest(job, cfg, [samples["counts"], samples["counts_large"], samples["counts_large_last"]], log=lambda _: None)
    job.save()
    return cfg, job


def nearest(items, truth):
    cx, cy = truth["center"]
    return min(items, key=lambda item: (item.center[0] - cx) ** 2 + (item.center[1] - cy) ** 2)


# ---------------------------------------------------------------- 偵測、翻正、讀號碼
def test_large_prints_are_found_read_and_turned(large_page):
    img, truth = large_page
    items, other = cl.find_large_counts(img, dpi=200.0)
    assert ct.is_count_page(items)
    whole = [item for item in items if item.shape != "cut"]
    assert len(whole) == len(truth) and all(item.text == "large" for item in items)
    for t in truth:
        item = nearest(whole, t)
        assert item.number == t["number"] and item.sure
        assert (item.flipped, item.mirror) == (t["flipped"], t["mirror"])       # 紙上是鏡像的：翻正才讀得出來
        assert abs(item.center[0] - t["center"][0]) < 12 and abs(item.center[1] - t["center"][1]) < 8
        assert abs(item.h - t["height"]) <= 8 and abs(item.w - t["width"]) <= 0.06 * t["width"]
    assert {(item.flipped, item.mirror) for item in whole if item.center[1] < img.shape[0] / 2} == {UPPER}
    assert {(item.flipped, item.mirror) for item in whole if item.center[1] > img.shape[0] / 2} == {LOWER}
    # 超出紙張的那一個：列出來、標成被切掉，不讀號碼
    cut = [item for item in items if item.shape == "cut"]
    assert len(cut) == 1 and cut[0].number is None and not cut[0].sure
    assert other["stacked"] == 0


def test_large_page_is_not_a_small_count_page_and_small_is_not_large(large_page, samples):
    """小字、大字各走各的：大字的取樣紙小字的偵測讀不出來；小字的取樣紙、表單、圖文噴印上也找不到大字。"""
    img, _ = large_page
    assert not ct.is_count_page(ct.find_counts(img, dpi=200.0)[0])
    for name in ("counts", "strips", "content"):
        items, _ = cl.find_large_counts(read_image(samples[name]), dpi=200.0)
        assert not ct.is_count_page(items), name
    for name, path in samples["forms"].items():
        items, _ = cl.find_large_counts(read_image(path), dpi=200.0)
        assert not items, name


def test_out_of_ink_prints_are_listed_at_full_height(last_page):
    """墨水用完：只印出噴印高度的一小截。圖形要列出來、方框補到完整的噴印高度（報告上看得出少印多少）；
    單看這一頁讀不出號碼，不算取樣紙。"""
    img, truth = last_page
    items, _ = cl.find_large_counts(img, dpi=200.0)
    assert len(items) == 2 and not ct.is_count_page(items)
    for t in truth:
        item = nearest(items, t)
        assert item.shape == "partial" and item.number is None and not item.sure
        assert abs(item.h - t["height"]) <= 6                                   # 補到一個噴印高度
        assert abs(item.center[1] - t["center"][1]) <= 6                         # 少印的是上面那一段：方框往上補
        assert any("只印出噴印高度的一部分" in note for note in item.notes)


def test_fading_side_ignores_the_neighbour():
    """少印的是哪一邊，只看這個圖形自己的噴印高度以內：隔壁圖形殘留的橫紋不算。"""
    from PIL import Image

    page = Image.new("RGB", (2339, 1654), (255, 255, 255))
    truth = [draw_large_count(page, 1100, 700, "00000208", part=0.3),            # 沒有殘留的橫紋也可以：照隔壁的
             draw_large_count(page, 1100, 960, "00000209", part=0.3)]
    items, _ = cl.find_large_counts(np.asarray(page), dpi=200.0)
    assert [item.shape for item in items] == ["partial", "partial"]
    for item, t in zip(items, truth):
        assert abs(item.center[1] - t["center"][1]) <= 6 and abs(item.h - 200) <= 6


def test_large_templates_tell_every_digit_apart():
    templates = cl.large_templates()
    assert templates.shape[0] == 10
    for digit in range(10):
        number, score, sure = cl.read_large([templates[digit]] * 8, templates)
        assert number == str(digit) * 8 and score > 0.99


# ---------------------------------------------------------------- 整份報告：紀錄、推定方向、切圖
def test_job_records_large_prints_without_touching_small_ones(large_job):
    cfg, job = large_job
    result = st.detect_job_strips(job)
    small, large, last = result[1], result[2], result[3]
    assert {r["kind"] for r in small + large + last} == {"count"}
    assert all(r.get("text", "small") == "small" and not r.get("mirror") for r in small)      # 小字的紀錄和以前一樣
    assert job.page(1)["count_other"] == {"bar": 1, "stacked": 1, "smear": 0}
    assert sorted(r["number"] for r in large if r["sure"]) == sorted(NUMBERS)
    assert all(r["text"] == "large" and r["mirror"] for r in large if r["sure"])
    # 墨水用完的最後一張：同一份報告有讀得出號碼的大字取樣紙才算；方向照別頁同半張的（下半張＝左右鏡像）
    assert [r["shape"] for r in last] == ["partial", "partial"]
    assert all((r["flipped"], r["mirror"]) == LOWER and r["number"] is None for r in last)
    assert all(any("推定" in note for note in r["notes"]) for r in last)


def test_unread_large_page_alone_is_not_adopted(cfg, samples, master):
    """只有「讀不出號碼」的那一頁：不足以認定是取樣紙（寧可不認，不可認錯）。"""
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="只有最後一張", report_id="L002")
    ingest(job, cfg, [samples["counts"], samples["counts_large_last"]], log=lambda _: None)
    job.save()
    result = st.detect_job_strips(job)
    assert result[2] == [] and "count_other" not in job.page(2)
    assert all(r.get("text", "small") == "small" for r in result[1])


def test_crop_of_a_large_print_reads_upright(large_job):
    cfg, job = large_job
    records = st.detect_job_strips(job)[2]
    for record in records:
        if not record["sure"]:
            continue
        crop = make_crop(job, cfg, 2, strip=record["id"])
        arr = read_image(job.root / crop["file"])
        cells = cl.large_cells(to_gray(arr))
        assert cells is not None and cl.read_large(cells)[0] == record["number"]             # 切出來就是正的
    # 工具把鏡像判錯的時候：規格可以加 mirror（上下翻面），切出來的圖不一樣
    record = next(r for r in records if r["sure"])
    plain = read_image(job.root / make_crop(job, cfg, 2, strip=record["id"])["file"])
    turned = read_image(job.root / make_crop(job, cfg, 2, strip=record["id"], mirror=True)["file"])
    assert plain.shape == turned.shape and np.abs(plain[::-1].astype(int) - turned.astype(int)).mean() < 2.0


# ---------------------------------------------------------------- 取樣：「沒墨」是最後一筆
def test_pick_takes_the_out_of_ink_print_as_the_last_one():
    """使用者 2026-12-11：沒墨＝噴完了，墨水到了盡頭。它就是最後一個，不取「前面的那一個」，也不看和前一個差多少。"""
    numbers = [36, 37, 2108, 2109, 4039, 4043, 5234, 5235, 5802, 5807, 6143, 6452, 6587, 6588]
    chosen = ct.pick_counts(numbers, per_slide=6, limit=12, end=6588, blocked=[6588])
    assert [c["why"] for c in chosen][0] == "min" and chosen[-1] == {"number": 6588, "why": "end"}
    assert len(chosen) == 6 and 6587 not in [c["number"] for c in chosen]                    # 沒有「沒墨前」
    assert not any("gap" in c for c in chosen)
    with pytest.raises(ValueError, match="不是最大的號碼"):
        ct.pick_counts(numbers, per_slide=6, limit=12, end=6587)
    with pytest.raises(ValueError, match="不在可用的號碼裡"):
        ct.pick_counts(numbers, per_slide=6, limit=12, end=7000)
    # 擦拭／抽墨照舊：有標註的與它前面的一個都取；必取的超過 6 個才用第 2 張，補滿 12 個
    marked = ct.pick_counts(list(range(1, 6020, 50)) + [6019], per_slide=6, limit=12, end=6019,
                            marked=[3651, 4651, 5651])
    assert len(marked) == 12 and [c["why"] for c in marked].count("before") == 3


def test_pick_fills_the_slide_when_sampling_is_uneven():
    """取樣不等距（取樣紙少）：等距的位置附近沒有圖時，補上離已取的最遠的另一次取樣，不讓名額空著。"""
    numbers = [36, 37, 2108, 2109, 4038, 4039, 5234, 5235, 5802, 5803, 5806, 5807, 6587, 6588]
    picked = [c["number"] for c in ct.pick_counts(numbers, per_slide=6, limit=12)]
    assert len(picked) == 6 and picked[0] == 36 and picked[-1] == 6588
    gaps = np.diff(picked)
    assert gaps.min() > 100                                                                   # 不放同一次取樣的兩個
    # 真的只剩同一次取樣的圖時，名額仍然空著（使用者 2026-12-10：只取可取的數量）
    assert len(ct.pick_counts([36, 37, 38, 6587, 6588], per_slide=6, limit=12)) == 2


def test_pick_command_for_one_inch_types(large_job, capsys):
    cfg, job = large_job
    st.detect_job_strips(job)
    assert main(["types", "-r", "L001", "--set", T.SOLVENT_ONE]) == 0
    capsys.readouterr()
    # 第 3 頁的兩個殘缺圖形：目視補上號碼，其中一個是「沒墨」
    assert main(["pick", "-r", "L001", "-p", "2-3", "--set", "3:S1=00006458", "--set", "3:S2=00006459",
                 "--end", "00006459"]) == 0
    out = capsys.readouterr().out
    assert "1 張投影片 6 個" in out and "上限 12 個" in out                                   # 一吋：自動用大字的數目
    assert "紙本標「沒墨」（最後一個）" in out and "00006459" in out
    assert "只取到 2 個" in out                                    # 模擬頁的號碼都擠在頭尾兩次取樣：不湊數
    assert '"mirror"' not in out and '"flip"' not in out           # 方向記在偵測紀錄裡，規格片段不必寫
    assert "工整分數" in out and "同字寬窄" in out                   # 工整的四項都印出來（使用者 2026-12-17）
    assert (job.work / "strips" / "pick.png").exists()
    # 總覽圖上看到工具把鏡像判錯時：--mirror 讓規格片段帶著 "mirror": true（上下翻面）
    assert main(["pick", "-r", "L001", "-p", "2-3", "--set", "3:S2=00006459", "--end", "00006459",
                 "--mirror", "3:S2"]) == 0
    assert '"mirror": true' in capsys.readouterr().out
    assert main(["pick", "-r", "L001", "-p", "2-3", "--set", "3:S2=00006459", "--end", "00006143"]) == 2
    assert "不是最大的號碼" in capsys.readouterr().err


def test_strips_command_explains_large_prints(large_job, capsys):
    cfg, job = large_job
    assert main(["strips", "-r", "L001", "-p", "2-3"]) == 0
    out = capsys.readouterr().out
    assert "大字" in out and "鏡像" in out and "只印出噴印高度的一部分" in out
    assert (job.work / "strips" / "counts_p002.png").exists() and (job.work / "strips" / "counts_p003.png").exists()


# ---------------------------------------------------------------- 判定：一吋的類型認大字，半吋的不認
def test_classify_knows_large_prints_only_for_one_inch_types(large_job):
    cfg, job = large_job
    st.detect_job_strips(job)

    def judge(page, test_type):
        record = job.page(page)
        return C.classify_page(job.load_page(page), float(record.get("dpi") or 200.0), record["strips"],
                               record.get("count_other"), test_type=T.get(test_type))["result"]

    for page in (2, 3):
        result = judge(page, T.SOLVENT_ONE)
        assert result["test"] == "cp" and result["sure"], result
        assert judge(page, T.WATER_ONE)["test"] == "cp"
        assert judge(page, T.SOLVENT_HALF)["test"] is None                                    # 半吋：不是這個類型的紙本
    assert judge(1, T.SOLVENT_HALF)["test"] == "cp" and judge(1, T.SOLVENT_ONE)["test"] is None
    assert {item.key: item for item in C.tests_for(T.get(T.SOLVENT_ONE))}["cp"] is C.CP_LARGE
    assert C.CP_LARGE not in C.tests_for(T.get(T.SOLVENT_HALF)) and C.CP_LARGE not in C.TESTS


# ---------------------------------------------------------------- 讀數檔與排法
def run(pages: str, numbers: list[int], page: int, **extra) -> dict:
    """一個大字的噴印條件：6 個取樣，最後一個標「沒墨」。"""
    texts = [f"{n:08d}" for n in numbers]
    start, end = "130.00", "86.00"
    test = {"model": "U2 Smart", "temp": "35°C", "hum": "50%", "rate": "1S3P", "pages": pages,
            "weight": {"start": start, "end": end, "used": "44.00", "unit": "g"},
            "picks": [[text, page, n + 1] for n, text in enumerate(texts)], "marks": {texts[-1]: "沒墨"}}
    test.update(extra)
    return test


def large_readings() -> dict:
    return {"schema": "anser-report/readings@1", "test_type": T.SOLVENT_ONE, "ink": "Test ink",
            "models": {"U2 Smart": "29.0 97 0 15.4"}, "pages": {"1-4": "cp"},
            "cp": {"tests": [
                run("1-2", [36, 2108, 4039, 5234, 5807, 6588], 1, date="2025.07.14"),
                run("3-4", [5, 1931, 3897, 5118, 5968, 6715], 3, date="2025.07.14", fire="28.0 97 0 1…",
                    weight={"start": "131.52", "end": "88.73", "used": "42.79", "unit": "g"}),
            ]}}


def cp_slides(spec: dict) -> list[dict]:
    return [s for s in spec["slides"] if str(s.get("fields", {}).get("標題", "")).startswith("Continuous Printing")]


def find_tables(node) -> list[dict]:
    if isinstance(node, dict):
        return ([node["table"]] if isinstance(node.get("table"), dict) else []) + \
            [t for value in node.values() for t in find_tables(value)]
    if isinstance(node, list):
        return [t for value in node for t in find_tables(value)]
    return []


def test_large_layout_is_one_column_of_six():
    spec, found = P.compose(normalize(large_readings()))
    slides = cp_slides(spec)
    # 同一個機型、同一個條件做了兩組：依收到紙本的順序編號
    assert [s["fields"]["標題"] for s in slides] == ["Continuous Printing｜35°C｜3P/1s｜#1",
                                                    "Continuous Printing｜35°C｜3P/1s｜#2"]
    assert spec["options"]["image_sizes"]["count_large"] == P.LargeTextComposer.COUNT_LARGE
    for slide in slides:
        grid = next(t for t in find_tables(slide) if t["rows"][0] == ["計數", "噴印"])
        assert len(grid["rows"]) == 1 + 6                                                     # 一欄 6 列
        refs = [row[1] for row in grid["rows"][1:]]
        assert all(ref["size"] == "count_large" and ref["part"] == "full" for ref in refs)
        last = grid["rows"][-1][0]
        assert "沒墨" in str(last)                                                            # 標註寫在計數底下
    text = str(slides[0]) + str(slides[1])
    assert "MFG" not in text                                    # 製造日期不用寫進報告（使用者 2026-12-11）
    assert "28, 0, 97, 0, 1…" in str(slides[1]) and "29, 0, 97, 0, 15, 4" in str(slides[0])   # 這一組自己的參數
    blank = large_readings()                                    # 這一組的紙本沒有寫參數：寫「—」，不拿機型的參數來補
    blank["cp"]["tests"][1]["fire"] = "—"
    second = cp_slides(P.compose(normalize(blank))[0])[1]
    assert "29, 0, 97" not in str(second) and "28, 0, 97" not in str(second) and "'Fire Parameter', '—'" in str(second)
    assert "44.00 g" in str(slides[0]) and "42.79 g" in str(slides[1])
    assert found["Continuous Printing｜平均噴印重量"] == "43.40 g"
    assert found["Continuous Printing｜最低噴印重量"] == "42.79 g（35°C／50%｜3P/1s｜#2）"
    assert found["Continuous Printing｜最低噴印重量的筆數"] == "6,715 筆"
    assert found["Continuous Printing｜擦拭次數"] == "0 次"                                    # 沒墨不是擦拭
    assert "Continuous Printing｜抽墨次數" not in found and "抽墨次數" not in str(spec)         # 沒有抽墨：不加這一列
    # 同一份讀數換成半吋的類型（小字、每頁 8 個）：停下來，不會默默套用大字的版面
    raw = large_readings()
    raw["test_type"] = T.SOLVENT_HALF
    assert P.COMPOSERS[T.SOLVENT_HALF] is P.Composer and P.COMPOSERS[T.WATER_ONE] is P.LargeTextComposer
    with pytest.raises(P.ComposeError, match="取樣應該有 8 個"):
        P.compose(normalize(raw))


def test_overview_widens_the_model_column_only_when_needed():
    """機型名稱比較長（U2SmartONE：U2 Smart 用在一吋卡匣的機種）：測試總覽的機型欄加寬；放得下的不動。"""
    def widths(model: str) -> list[float]:
        raw = large_readings()
        raw["models"] = {model: "29.0 97 0 15.4"}
        for test in raw["cp"]["tests"]:
            test["model"] = model
        spec = P.compose(normalize(raw))[0]
        overview = next(s for s in spec["slides"] if s["fields"].get("標題") == "測試總覽")
        table = next(t for t in find_tables(overview) if t["rows"][0][0] == "測試項目")
        assert model in str(table) and "29, 0, 97, 0, 15, 4" in str(table)        # U2 開頭的機型：參數照 U2 系列的寫法
        return table["col_widths"]

    base = [6.7, 3.6, 2.7, 4.7, 3.2, 2.5, 3.3, 2.5]
    assert widths("U2 Smart") == base                                              # 已交付報告的欄寬不變
    wide = widths("U2SmartONE")
    assert wide[2] > base[2] and wide[1:2] + wide[3:] == base[1:2] + base[3:]      # 只有機型欄變寬
    assert round(sum(wide), 1) == round(sum(base), 1)                              # 寬度從第一欄挪過來
    from anser_report import textmetrics
    assert textmetrics.text_width("U2SmartONE", 12) / 28.3465 + 0.4 <= wide[2]     # 放得下（左右邊距各 0.2 cm）


def test_large_run_with_marks_uses_two_slides():
    """第一份 DP-3K-2 的 #3（2026-12-23 以前交付、維持原樣）：每個標註各算一次，各有一組抽墨前與抽墨。"""
    raw = large_readings()
    raw["cp_marks"] = "各算一次"
    numbers = [1, 1502, 2771, 3680, 3684, 4639, 4643, 4645, 4650, 5014, 5374, 6019]
    texts = [f"{n:08d}" for n in numbers]
    raw["cp"]["tests"] = [run("1-4", numbers, 1, marks={"00003684": "抽墨", "00004643": "抽墨", "00004650": "抽墨",
                                                         "00006019": "沒墨"},
                              before={"00003680": "抽墨前", "00004639": "抽墨前", "00004645": "抽墨前"})]
    raw["cp"]["tests"][0]["picks"] = [[text, 1 + n // 3, n % 3 + 1] for n, text in enumerate(texts)]
    spec, found = P.compose(normalize(raw))
    titles = [s["fields"]["標題"] for s in cp_slides(spec)]
    assert titles == ["Continuous Printing｜35°C｜3P/1s (1/2)", "Continuous Printing｜35°C｜3P/1s (2/2)"]   # 只有一組：不編號
    # 抽墨跟擦拭分開計算（使用者 2026-12-11）：擦拭次數只算擦拭，結論另外加一列抽墨次數
    assert found["Continuous Printing｜擦拭次數（合計）"] == "0 次"
    assert found["Continuous Printing｜抽墨次數（合計）"] == "3 次"
    conclusion = next(s for s in spec["slides"] if s["fields"].get("標題") == "結論")
    labels = [str(row) for row in find_tables(conclusion)[0]["rows"]]
    assert sum("擦拭次數（合計）" in row for row in labels) == 1 and "抽墨次數（合計）" in labels[-1]
    assert "3 次" in labels[-1]


def test_close_purge_marks_are_one_purge_under_the_1223_rule():
    """同樣的標註照 2026-12-23 的規則：00004643、00004650 相差 7 筆是同一次抽墨——2 次、各一組「抽墨前 → 抽墨」。"""
    raw = large_readings()
    marks = {"00003684": "抽墨", "00004643": "抽墨", "00004650": "抽墨", "00006019": "沒墨"}
    numbers = [1, 3680, 3684, 4639, 4643, 6019]
    raw["cp"]["tests"] = [run("1-4", numbers, 1, marks=marks, before={"00003680": "抽墨前", "00004639": "抽墨前"})]
    raw["cp"]["tests"][0]["picks"] = [[f"{n:08d}", 1 + i, 1] for i, n in enumerate(numbers)]
    raw["pages"] = {"1-6": "cp"}
    raw["cp"]["tests"][0]["pages"] = "1-6"
    spec, found = P.compose(normalize(raw))
    assert [s["fields"]["標題"] for s in cp_slides(spec)] == ["Continuous Printing｜35°C｜3P/1s"]      # 一定要取的 6 個：一頁
    assert found["Continuous Printing｜擦拭次數"] == "0 次" and found["Continuous Printing｜抽墨次數"] == "2 次"
    cells = [str(row[0]) for row in find_tables(cp_slides(spec)[0])[0]["rows"][1:]]
    assert ["抽墨前" in c for c in cells] == [False, True, False, True, False, False]
    assert ["'抽墨'" in c for c in cells] == [False, False, True, False, True, False]
    # 照舊的寫法（三個標註各一組）會被擋下來
    old = large_readings()
    old["cp"]["tests"] = [run("1-4", [1, 1502, 2771, 3680, 3684, 4639, 4643, 4645, 4650, 5014, 5374, 6019], 1, marks=marks,
                              before={"00003680": "抽墨前", "00004639": "抽墨前", "00004645": "抽墨前"})]
    old["cp"]["tests"][0]["picks"] = [[pick[0], 1 + n, 1] for n, pick in enumerate(old["cp"]["tests"][0]["picks"])]
    old["pages"], old["cp"]["tests"][0]["pages"] = {"1-12": "cp"}, "1-12"
    with pytest.raises(P.ComposeError, match="只取一組"):
        P.compose(normalize(old))


@pytest.mark.parametrize("change, message", [
    (lambda t: t[0]["marks"].update({"00005807": "沒墨"}), "要是最後一個取樣"),                # 兩個「沒墨」
    (lambda t: t[0].update(marks={"00005234": "沒墨"}), "要是最後一個取樣"),                   # 沒墨後面還有號碼
    (lambda t: t[1]["weight"].pop("unit"), "單位"),                                           # 一組有單位、一組沒有
    (lambda t: t[0]["picks"].insert(2, ["00003000", 2, 1]), "取樣應該有 6 個"),                # 7 個：超過一頁又沒補滿
])
def test_large_readings_are_checked(change, message):
    raw = large_readings()
    change(raw["cp"]["tests"])
    with pytest.raises((P.ComposeError, ReadingsError), match=message):
        P.compose(normalize(raw))
