"""工作流：紙本讀數檔（readings）→ 固定的邏輯（compose）→ 規格；以及每一步的關卡（flow）。"""

from __future__ import annotations

import copy
import json
import shutil
import time
from pathlib import Path

import pytest
import yaml

from anser_report import flow, testtypes
from anser_report.cli import main
from anser_report.compose import (ComposeError, compose, decap_time, fire_text, logic, short_dates, spec_text, speed,
                                  u2_params)
from anser_report.config import CONFIG_NAME, Config
from anser_report.job import Job
from anser_report.readings import READINGS, ReadingsError, check_pages, load_readings, normalize

REPO = Path(__file__).resolve().parents[1]
COMMITTED = sorted((REPO / "reports").glob(f"*/{READINGS}"))
OK, NG = "OK", "NG"
TYPE = testtypes.SOLVENT_HALF                      # 溶劑半吋墨匣測試
CRIT = testtypes.get(TYPE).criteria


def small() -> dict:
    """一份小的讀數：OD（1 頁）＋ Decap 室溫兩個機型（2 頁）＋ Substrate（1 頁）。"""
    return {
        "schema": "anser-report/readings@1",
        "test_type": TYPE,
        "ink": "Test ink",
        "cartridge": "305SLV1",
        "models": {"X1": "8.47 V／1.9 μs", "U2 ProS": "12.0 . 84 . 0.15 . 4"},
        "pages": {1: "od", "2-3": "decap", 4: "substrate"},
        "od": {"page": 1, "model": "U2 ProS", "date": "2025.11.26", "rows": [
            ["600 x 400 (Double)", "1st", 1, ["0.92", "0.90", "0.90", "0.91"]],
            ["600 x 400 (Double)", "Recovery", 2, ["0.94", "0.92", "0.93", "0.93"]],
            ["300 x 400 (Single left)", "1st", 3, ["0.86", "0.84", "0.84", "0.85"]],
            ["300 x 400 (Single right)", "1st", 4, ["0.87", "0.84", "0.85", "0.85"]],
        ]},
        "decap": {"conditions": [{"label": "室溫", "temp": "20.5°C", "hum": "62%", "date": "2025.11.26", "tests": {
            "X1": {"page": 2, "result": [OK] * 9},
            "U2 ProS": {"page": 3, "result": [OK, NG, OK, OK, OK, OK, NG, NG, NG]},
        }}]},
        "substrate": {"page": 4, "model": "U2 ProS", "date": "2025.12.9",
                      "rows": [["PVC board", 0, 5], ["Tyvek", 5, 5], ["PA board", 0, 0]],
                      "paper_total": {"3 sec": "1/3", "60 sec": "2/3"}},
    }


# ---------------------------------------------------------------- 讀數檔
def test_normalize_expands_pages_and_keeps_paper_text():
    readings = normalize(small())
    assert readings["pages"] == {1: "od", 2: "decap", 3: "decap", 4: "substrate"}
    assert readings["od"]["rows"][1]["values"] == ["0.94", "0.92", "0.93", "0.93"]     # 文字，不是數字
    assert readings["unused"] == {} and readings["overrides"] == {}


@pytest.mark.parametrize("change, message", [
    (lambda r: r["od"]["rows"][0][3].__setitem__(0, 0.9), "加引號"),                    # YAML 把 0.90 讀成 0.9
    (lambda r: r["od"].__setitem__("date", "2025/11/26"), "日期"),
    (lambda r: r["od"].__setitem__("model", "U2 S"), "沒有列在 models"),                # 沒看過的機型寫法
    (lambda r: r["pages"].__setitem__(1, "decap"), "pages 把它分到 decap"),             # 分類和用到的頁對不上
    (lambda r: r["pages"].__setitem__(5, "decap"), "沒有用在報告裡"),                   # 有分類卻沒用到、也沒寫原因
    (lambda r: r["pages"].__setitem__(5, "skip"), "要在 unused 寫原因"),
    (lambda r: r["pages"].__setitem__(5, "unknown"), "不是可以寫的項目"),
    (lambda r: r["decap"]["conditions"][0]["tests"]["X1"].__setitem__("result", [OK] * 8), "9 個 OK／NG"),
    (lambda r: r.__setitem__("layout", "two columns"), "不認得的欄位"),                 # 讀數檔不寫排版
    (lambda r: r.__setitem__("schema", "x"), "schema"),
])
def test_normalize_rejects_bad_readings(change, message):
    raw = small()
    change(raw)
    with pytest.raises(ReadingsError, match=message):
        normalize(raw)


def test_every_scanned_page_must_be_classified():
    readings = normalize(small())
    check_pages(readings, total=4)
    with pytest.raises(ReadingsError, match="還沒有分類的頁：5–6"):
        check_pages(readings, total=6)
    raw = small()
    raw["pages"][5] = "skip"
    raw["unused"] = {5: "空白頁"}
    check_pages(normalize(raw), total=5)


# ---------------------------------------------------------------- 固定的邏輯
def test_small_rules():
    times = CRIT.decap_times
    assert decap_time([OK, OK, OK, NG, NG, NG, NG, NG, NG], times) == "5 MIN"
    assert decap_time([OK, NG, OK, OK, OK, OK, NG, NG, NG], times) == "20 MIN"     # 短時間 NG、長時間又 OK：取 OK 的最高
    assert decap_time([OK] * 9, times) == "120 MIN"
    assert u2_params("12.0 . 84 . 0.15 . 4") == "12, 0, 84, 0, 15, 4"
    assert u2_params("10 . 0 . 84 . 0 . 15 . 4") == "10, 0, 84, 0, 15, 4"
    comma = CRIT.comma_params
    assert fire_text("X1", "8.47 V／1.9 μs", comma) == "8.47 V／1.9 μs"             # X1 照紙本寫
    assert fire_text("U2 Smart", "10.0 . 84 . 0.15 . 4", comma) == "10, 0, 84, 0, 15, 4"
    assert speed("1S3P") == "3P/1s" and speed("3S1P") == "1P/3s"
    assert short_dates(["2025.11.26", "2025.11.28", "2025.12.9"]) != ""


def test_compose_computes_the_conclusions():
    spec, found = compose(normalize(small()))
    assert found["Optical Density｜600 x 400"] == "0.92"            # 1st 的最高值；Recovery 的數據不用（使用者 2026-12-14）
    assert found["Optical Density｜300 x 400"] == "0.87"            # Single left／right 合併成一個值
    assert found["Decap Time｜室溫｜X1"] == "120 MIN"
    assert found["Decap Time｜室溫｜U2 ProS"] == "20 MIN"
    assert found["Substrate｜3 sec"] == "1/3" and found["Substrate｜60 sec"] == "2/3"
    titles = [slide.get("fields", {}).get("標題", slide["type"]) for slide in spec["slides"]]
    assert titles[1] == "結論" and titles[-2].startswith("測試總覽") and titles[-1] == "結束"
    assert "Resolution｜Optical Density" in titles and "Substrate｜材質附著" in titles
    assert not any("Working Frequency" in title or "Shelf Life" in title for title in titles)    # 沒有做的測試不出現


def test_compose_is_deterministic():
    first = spec_text(compose(normalize(small()))[0])
    second = spec_text(compose(normalize(copy.deepcopy(small())))[0])
    assert first == second


def test_compose_stops_on_disagreement_with_the_paper():
    raw = small()
    raw["substrate"]["paper_total"]["3 sec"] = "2/3"                 # 自己數的和紙本手寫的合計不一樣
    with pytest.raises(ComposeError, match="向使用者回報"):
        compose(normalize(raw))


def test_compose_checks_expected_values():
    raw = small()
    raw["expect"] = {"Decap Time｜室溫｜U2 ProS": "20 MIN", "Optical Density｜600 x 400": "0.92"}
    compose(normalize(raw))
    raw["expect"]["Decap Time｜室溫｜U2 ProS"] = "30 MIN"
    with pytest.raises(ComposeError, match="算出來是 20 MIN"):
        compose(normalize(raw))
    raw["expect"] = {"沒有這個名稱": "1"}
    with pytest.raises(ComposeError, match="不是這份報告會算出來的"):
        compose(normalize(raw))


@pytest.mark.parametrize("path", COMMITTED, ids=[p.parent.name[:12] for p in COMMITTED])
def test_committed_reports_are_reproducible(path):
    """已經交付的報告：同一份讀數檔、同一版邏輯，要得到一模一樣的規格。

    這個測試失敗＝改動會讓已交付的報告變樣。不是使用者要的改動就改回去；是使用者確認的新規則，
    就把這個測試類型的 ``logic``（``anser_report/testtypes.py``）改成新的版本——檔案資訊記著舊版本的報告會被略過
    （它們維持交付時的樣子），要套用新規則的報告再用 ``anser-report compose`` → ``build`` → ``flow --reviewed``
    → ``finalize`` 重新產生。新增或修改別的測試類型，不可以讓這個測試失敗。
    """
    readings = load_readings(path)
    current = logic(readings)
    manifest = path.parent / "manifest.json"
    made_with = None
    if manifest.is_file():
        workflow = json.loads(manifest.read_text(encoding="utf-8")).get("workflow") or {}
        made_with = workflow.get("logic")
        assert workflow.get("test_type") == readings["test_type"]          # 檔案資訊記的類型和讀數檔一致
    if made_with not in (None, current):
        pytest.skip(f"這份報告是用邏輯版本 {made_with} 做的（{readings['test_type']} 目前 {current}）")
    spec, _ = compose(readings)
    committed = (path.parent / "spec.json").read_text(encoding="utf-8")
    assert spec_text(spec) == committed


# ---------------------------------------------------------------- 關卡：從掃描檔到歸檔
@pytest.fixture()
def real_format(tmp_path, monkeypatch) -> Config:
    """暫存專案，帶著正式的報告格式（compose 排出來的投影片類型是這個格式的）。"""
    name = "ANSER公司範本"
    shutil.copytree(REPO / "templates" / name, tmp_path / "templates" / name)
    (tmp_path / CONFIG_NAME).write_text(
        f"timezone: Asia/Taipei\ndefault_format: {name}\nworkflow:\n  require_readings: true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return Config.load(tmp_path)


def _next(capsys) -> str:
    capsys.readouterr()
    code = main(["flow"])
    out = capsys.readouterr().out
    assert code == 1
    return out.split("下一步（")[1].split("）")[0]


def test_flow_from_scans_to_manifest(real_format, samples, capsys):
    cfg = real_format
    forms = samples["forms"]
    assert main(["new", str(forms["od"]), "--title", "流程", "--id", "F000", "--type", "油性半吋墨匣測試"]) == 2
    assert "不認得的測試類型" in capsys.readouterr().err             # 不認得的類型：連報告都不建立
    assert not (cfg.reports_dir / "F000").exists()
    assert main(["new", str(forms["od"]), str(forms["substrate"]), "--title", "流程", "--id", "F001"]) == 0
    job_dir = cfg.reports_dir / "F001"
    assert _next(capsys) == "讀入掃描檔、指定測試類型"               # 沒有指定類型：不能往下做（沒有預設值）
    assert main(["classify"]) == 2
    assert "先問使用者" in capsys.readouterr().err
    assert main(["types", "--set", "溶劑半寸卡匣"]) == 0             # 寫法略有不同也認得（寸／吋、卡匣／墨匣）
    assert TYPE in capsys.readouterr().out
    assert _next(capsys) == "偵測噴印圖形"
    assert main(["finalize"]) == 2                                   # 沒有讀數檔：不能歸檔
    assert "readings.yaml" in capsys.readouterr().err
    assert main(["strips"]) == 0
    assert _next(capsys) == "判定每一頁的測試項目"
    assert main(["classify"]) == 0
    out = capsys.readouterr().out
    assert "第 1 頁｜Resolution／Optical Density" in out and "第 2 頁｜Substrate" in out
    assert f"test_type: {TYPE}\npages:\n  1: od\n  2: substrate" in out      # 還沒有讀數檔：印出草稿
    assert _next(capsys).startswith("確認分類")

    raw = small()
    raw["pages"] = {1: "od", 2: "substrate"}
    raw["substrate"]["page"] = 2
    del raw["decap"]
    raw["expect"] = {"Optical Density｜600 x 400": "0.92"}
    path = job_dir / READINGS

    def write(data: dict) -> None:
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    # 分類寫反了：工具的判定和確認的分類對不上
    swapped = copy.deepcopy(raw)
    swapped["pages"] = {1: "substrate", 2: "od"}
    swapped["od"]["page"], swapped["substrate"]["page"] = 2, 1
    write(swapped)
    assert main(["classify"]) == 1
    assert "工具判定是「Resolution／Optical Density」" in capsys.readouterr().out
    assert main(["compose"]) == 2
    assert "還沒完成" in capsys.readouterr().err
    swapped["overrides"] = {1: "放大確認過標題", 2: "放大確認過標題"}        # 寫下確認的依據才放行
    write(swapped)
    assert main(["classify"]) == 0
    capsys.readouterr()

    write(raw)
    assert _next(capsys).startswith("產生規格")
    assert main(["build", "--no-preview"]) == 2                      # 還沒有 compose：不能 build
    capsys.readouterr()
    assert main(["compose"]) == 0
    out = capsys.readouterr().out
    assert "＝ Optical Density｜600 x 400：0.92" in out and "已寫入" in out
    assert main(["compose"]) == 0
    assert "沒有變動" in capsys.readouterr().out
    spec_path = job_dir / "spec.json"
    original = spec_path.read_text(encoding="utf-8")
    assert "0.92" in original and "0.94" not in original                            # Recovery 的讀值不放進報告
    spec_path.write_text(original.replace("0.92", "0.99"), encoding="utf-8")        # 手改規格
    assert main(["compose", "--check"]) == 1
    assert main(["build", "--no-preview"]) == 2
    assert "spec.json 不手改" in capsys.readouterr().err
    assert main(["compose"]) == 0
    assert spec_path.read_text(encoding="utf-8") == original

    assert main(["build", "--no-preview"]) == 0
    assert "⚠" not in capsys.readouterr().out
    assert _next(capsys) == "目視檢查"
    assert main(["finalize"]) == 2                                   # 還沒有目視檢查：不能歸檔
    assert "目視檢查" in capsys.readouterr().err
    assert main(["flow", "--reviewed"]) == 1                         # 記下檢查過；還剩歸檔
    assert _next(capsys).startswith("歸檔")
    assert main(["finalize"]) == 0
    capsys.readouterr()
    assert main(["flow"]) == 0
    assert "全部完成" in capsys.readouterr().out

    manifest = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
    workflow = manifest["workflow"]
    assert workflow["test_type"] == TYPE and workflow["logic"] == testtypes.get(TYPE).logic
    assert workflow["pages_by_test"] == {"od": "1", "substrate": "2"}
    index = (cfg.reports_dir / "INDEX.md").read_text(encoding="utf-8")
    assert f"| {TYPE} |" in index                                    # 報告總索引也記著測試類型
    assert workflow["conclusions"]["Substrate｜60 sec"] == "2/3" and workflow["reviewed_at"]
    assert [page["test"] for page in manifest["pages"]] == ["od", "substrate"]
    assert [page["auto"] for page in manifest["pages"]] == ["od", "substrate"]

    # 重新 build：PPTX 換了一份，要再檢查一次。
    # 檢查紀錄記的是 PPTX 的雜湊；PPTX 裡的時間只記到秒（zip 的時間 2 秒一格），同一格裡用同一份規格重新 build
    # 會得到一模一樣的檔案——那樣檢查紀錄仍然有效是對的。這裡要測的是「換了一份」，所以先等時間過一格。
    time.sleep(2.1)
    assert main(["build", "--no-preview"]) == 0
    assert _next(capsys) == "目視檢查"
    # 讀數改了：規格、報告都要重做
    raw["od"]["rows"][1][3][0] = "0.95"
    raw["expect"]["Optical Density｜600 x 400"] = "0.95"
    write(raw)
    assert _next(capsys).startswith("產生規格")
    assert main(["finalize"]) == 2


def test_flow_blocks_unclassified_pages(real_format, samples, capsys):
    """有一頁沒有寫進 pages：不能往下做。"""
    forms = samples["forms"]
    assert main(["new", str(forms["od"]), str(forms["extra"]), "--title", "流程", "--id", "F002", "--type", TYPE]) == 0
    assert main(["classify"]) == 0
    out = capsys.readouterr().out
    assert "1-2: od" in out and "補充噴印" in out                    # 草稿：補充噴印先歸給前一張表單
    raw = small()
    raw["pages"] = {1: "od"}
    for key in ("decap", "substrate"):
        del raw[key]
    path = Config.load(Path.cwd()).reports_dir / "F002" / READINGS
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert main(["compose"]) == 2
    assert "還沒有分類的頁：2" in capsys.readouterr().err


def test_freeform_reports_need_an_explicit_flag(real_format, project):
    """沒有讀數檔的報告（不是測試表單）：設定要求走工作流時，要明講 --freeform 才能歸檔。"""
    from anser_report.manifest import write_manifest

    cfg, job = project
    strict = Config.load(real_format.root)
    assert strict.get("workflow.require_readings") is True
    job.data["build"] = {"output": "x.pptx", "slides": [], "template": "", "warnings": []}
    with pytest.raises(Exception, match="readings.yaml"):
        write_manifest(job, strict)
    assert not flow.has_readings(job)


# ---------------------------------------------------------------- 重建工作區（從 git 取回的報告接著做）
def _hashes(folder: Path) -> dict[str, str]:
    from anser_report.imgio import sha256_file

    return {path.name: sha256_file(path) for path in sorted(folder.iterdir()) if path.is_file()}


def test_restore_rebuilds_the_workspace_from_the_scans(real_format, samples, capsys):
    """work/ 不進 git：歸檔過的報告只憑提交的檔案＋原始掃描檔就能重建工作區，而且和歸檔時一模一樣。"""
    cfg = real_format
    forms = samples["forms"]
    assert main(["new", str(forms["od"]), str(forms["substrate"]), "--title", "流程", "--id", "F010", "--type", TYPE]) == 0
    assert main(["rotate", "-p", "2", "--angle", "180"]) == 0        # 轉過去再轉回來：兩個步驟都要照著重做
    assert main(["rotate", "-p", "2", "--angle", "180"]) == 0
    assert main(["strips"]) == 0 and main(["classify"]) == 0
    job_dir = cfg.reports_dir / "F010"
    raw = small()
    raw["pages"] = {1: "od", 2: "substrate"}
    raw["substrate"]["page"] = 2
    del raw["decap"]
    (job_dir / READINGS).write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    capsys.readouterr()

    manifest_path = job_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    steps = manifest["ingest"]                                       # 讀入的步驟記在檔案資訊裡
    assert [step["op"] for step in steps] == ["add", "add", "rotate", "rotate"]
    assert steps[0]["source"] == forms["od"].name and len(steps[0]["deskew"]) == 1
    assert steps[2] == {"op": "rotate", "pages": [2], "angle": 180.0}
    pages = _hashes(job_dir / "work" / "pages")
    kept = {name: (job_dir / name).read_bytes() for name in ("manifest.json", "spec.json", "F010.pptx")}
    crops = _hashes(job_dir / "crops")

    shutil.rmtree(job_dir / "work")                                  # 像剛從 git 取回來：沒有工作區
    assert main(["flow"]) == 2
    assert "anser-report restore" in capsys.readouterr().err
    assert main(["restore"]) == 0                                    # 不指定報告：列出狀態
    out = capsys.readouterr().out
    assert "工作區：不在" in out and "找到 2 份" in out and "restore -r F010" in out

    assert main(["restore", "-r", "F010"]) == 0
    out = capsys.readouterr().out
    assert "逐字相同" in out and "SHA-256 相同" in out and "和歸檔時一樣" in out
    assert _hashes(job_dir / "work" / "pages") == pages              # 頁面影像一模一樣
    assert _hashes(job_dir / "crops") == crops
    assert {name: (job_dir / name).read_bytes() for name in kept} == kept     # 提交的檔案一個位元組都沒有動
    assert main(["flow"]) == 0                                       # 產生、目視檢查、歸檔的狀態也恢復了
    assert "全部完成" in capsys.readouterr().out
    assert main(["restore", "-r", "F010"]) == 2                      # 工作區已經在了：不會默默蓋掉
    assert "--force" in capsys.readouterr().err

    # 恢復之後可以接著做：重新歸檔時讀入的步驟還在
    assert main(["finalize"]) == 0
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["ingest"] == steps
    capsys.readouterr()


def test_restore_refuses_other_scans_and_reports_differences(real_format, samples, capsys):
    cfg = real_format
    forms = samples["forms"]
    assert main(["new", str(forms["od"]), "--title", "流程", "--id", "F011", "--type", TYPE]) == 0
    assert main(["classify"]) == 0
    job_dir = cfg.reports_dir / "F011"
    raw = small()
    raw["pages"] = {1: "od"}
    for key in ("decap", "substrate"):
        del raw[key]
    (job_dir / READINGS).write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    manifest_path = job_dir / "manifest.json"
    original = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(original)
    shutil.rmtree(job_dir / "work")
    capsys.readouterr()

    def tampered(change) -> None:
        data = json.loads(original)
        change(data)
        manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # 不是讀入時的那一份掃描檔（SHA-256 不同）：不重建
    tampered(lambda data: data["sources"][0].update(sha256="0" * 64))
    assert main(["restore", "-r", "F011"]) == 2
    assert "不是同一份" in capsys.readouterr().err
    assert not (job_dir / "work").exists()

    # 找不到掃描檔：說明缺哪一個（檔名、大小、SHA-256），請使用者提供
    tampered(lambda data: data["sources"][0].update(name="missing.png", path="nowhere/missing.png"))
    assert main(["restore", "-r", "F011"]) == 2
    err = capsys.readouterr().err
    assert "找不到 missing.png" in err and "請使用者提供" in err

    # 第 1.0 版以前歸檔的（沒有讀入步驟的紀錄）：說明不能自動重建
    tampered(lambda data: data.update(ingest=None))
    assert main(["restore", "-r", "F011"]) == 2
    assert "沒有讀入步驟的紀錄" in capsys.readouterr().err

    # 重建出來的頁面和紀錄的不一樣：停下來，不留半成品
    tampered(lambda data: data["pages"][0].update(width=data["pages"][0]["width"] + 1))
    assert main(["restore", "-r", "F011"]) == 2
    assert "和檔案資訊記的不一樣" in capsys.readouterr().err
    assert not (job_dir / "work").exists()

    # 切圖和紀錄的不一樣：工作區照樣重建，但指出差在哪裡、不恢復「已歸檔」的狀態
    crop = manifest["crops"][0]["file"]
    tampered(lambda data: data["crops"][0].update(sha256="1" * 64))
    assert main(["restore", "-r", "F011"]) == 1
    out = capsys.readouterr().out
    assert f"切圖 {crop}" in out and "不一樣" in out
    assert main(["flow"]) == 1
    assert "產生報告" in capsys.readouterr().out

    # --from：原始掃描檔在別的資料夾（含子資料夾）也找得到
    manifest_path.write_text(original, encoding="utf-8")
    elsewhere = cfg.root / "elsewhere" / "sub"
    elsewhere.mkdir(parents=True)
    shutil.copy(forms["od"], elsewhere / forms["od"].name)
    tampered(lambda data: data["sources"][0].update(path="nowhere/" + forms["od"].name))
    assert main(["restore", "-r", "F011"]) == 2
    capsys.readouterr()
    assert main(["restore", "-r", "F011", "--from", str(cfg.root / "elsewhere"), "--force"]) == 0
    assert "和歸檔時一樣" in capsys.readouterr().out


def test_scans_are_archived_by_product_and_restore_uses_them(real_format, samples, capsys):
    """archive.sources：原始掃描檔依產品分類放進「原始檔案/<產品>/」（跟著進 git），重建工作區時直接用它們。"""
    cfg = real_format
    (cfg.root / CONFIG_NAME).write_text(
        (cfg.root / CONFIG_NAME).read_text(encoding="utf-8") + "archive:\n  sources: true\n", encoding="utf-8")
    forms = samples["forms"]
    inbox = cfg.root / "inbox"
    inbox.mkdir()
    for key in ("od", "substrate"):
        shutil.copy(forms[key], inbox / forms[key].name)
    assert main(["new", f"inbox/{forms['od'].name}", f"inbox/{forms['substrate'].name}",
                 "--title", "流程", "--id", "F020", "--type", TYPE]) == 0
    assert main(["classify"]) == 0
    job_dir = cfg.reports_dir / "F020"
    raw = small()
    raw["ink"] = "Test: ink/A"                                       # 不能當資料夾名稱的字元會換成底線
    raw["pages"] = {1: "od", 2: "substrate"}
    raw["substrate"]["page"] = 2
    del raw["decap"]
    (job_dir / READINGS).write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    capsys.readouterr()

    product = cfg.root / "原始檔案" / "Test_ ink_A"
    assert sorted(p.name for p in product.iterdir()) == sorted([forms["od"].name, forms["substrate"].name])
    manifest = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["product"] == "Test_ ink_A"
    assert [s["archived"] for s in manifest["sources"]] == [
        f"原始檔案/Test_ ink_A/{forms['od'].name}", f"原始檔案/Test_ ink_A/{forms['substrate'].name}"]
    index = (cfg.root / "原始檔案" / "README.md").read_text(encoding="utf-8")
    assert "## Test_ ink_A" in index and forms["od"].name in index and "Resolution／Optical Density" in index
    assert "F020 第 1 頁" in index and "Substrate" in index

    # 像剛從 git 取回來：沒有工作區、也沒有 inbox 的檔案——只靠「原始檔案」就能重建
    shutil.rmtree(job_dir / "work")
    shutil.rmtree(inbox)
    assert main(["restore", "-r", "F020"]) == 0
    assert "和歸檔時一樣" in capsys.readouterr().out
    assert main(["finalize"]) == 0                                   # 再歸檔一次：封存的檔案還在原處，不重複、不出錯
    again = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
    assert [s["archived"] for s in again["sources"]] == [s["archived"] for s in manifest["sources"]]

    # 同一個產品已經有同名、內容不同的檔案：不覆蓋
    (product / forms["od"].name).write_bytes(b"other scan")
    assert main(["finalize"]) == 2
    assert "同名但內容不同" in capsys.readouterr().err


# ---------------------------------------------------------------- 工作單：產品／廠商資料、分項上傳
def test_product_and_vendor_names_are_optional():
    """產品名稱、墨水廠商、卡匣廠商是使用者在工作單填的；沒有填就照既有的邏輯（產品＝紙本的墨水名稱）。"""
    plain, _ = compose(normalize(small()))
    cover = plain["slides"][0]["fields"]
    assert plain["title"] == "Test ink 墨水測試報告" and cover["標題"] == "Test ink\n墨水測試報告"
    assert cover["副標題"].startswith("Cartridge 305SLV1")

    raw = small()
    raw.update(product="P-100", ink_vendor="墨水廠", cartridge_vendor="卡匣廠")
    named, _ = compose(normalize(raw))
    cover = named["slides"][0]["fields"]
    assert named["title"] == "P-100 墨水測試報告" and cover["標題"] == "P-100\n墨水測試報告"
    assert cover["副標題"].startswith("Ink 墨水廠 Test ink｜Cartridge 卡匣廠 305SLV1")
    assert named["slides"][1:] == plain["slides"][1:]                # 其餘的頁不變

    raw = small()
    raw["cartridge_vendor"] = "卡匣廠"                               # 只填一項：只有那一項多出來
    cover = compose(normalize(raw))[0]["slides"][0]["fields"]
    assert cover["標題"] == "Test ink\n墨水測試報告" and cover["副標題"].startswith("Cartridge 卡匣廠 305SLV1")
    with pytest.raises(ReadingsError, match="加引號"):
        normalize({**small(), "product": 100})


def test_item_names_are_recognised():
    kind = testtypes.get(TYPE)
    assert testtypes.item_key("OD", kind) == "od" and testtypes.item_key("Decap Time", kind) == "decap"
    assert testtypes.item_key("Working Frequency", kind) == "wf" and testtypes.item_key("連續噴印", kind) == "cp"
    assert testtypes.item_key("shelf life", kind) == "shelf_life" and testtypes.item_key("Substrate") == "substrate"
    with pytest.raises(testtypes.TestTypeError, match="沒有"):
        testtypes.item_key("乾燥時間", kind)                          # 溶劑的類型不測乾燥時間
    with pytest.raises(testtypes.TestTypeError, match="不認得"):
        testtypes.item_key("別的測試", kind)


def test_uploads_declared_as_one_item_follow_that_item(real_format, samples, capsys):
    """分項上傳：使用者指定了項目的檔案照那個項目做；判定只用來核對有沒有放錯。"""
    cfg = real_format
    forms = samples["forms"]
    assert main(["new", str(forms["od"]), "--title", "流程", "--id", "F030", "--type", TYPE, "--item", "別的測試"]) == 2
    assert "不認得的測試項目" in capsys.readouterr().err and not (cfg.reports_dir / "F030").exists()
    assert main(["new", str(forms["od"]), "--title", "流程", "--id", "F030", "--type", TYPE, "--item", "OD"]) == 0
    assert "使用者指定的測試項目：od" in capsys.readouterr().out
    assert main(["add", str(forms["substrate"]), "--item", "Decap"]) == 0      # 放錯項目：Substrate 的表單說成 Decap
    job = Job.resolve(cfg, "F030")
    assert [s.get("item") for s in job.data["sources"]] == ["od", "decap"]
    assert flow.declared_items(job) == {1: "od", 2: "decap"}
    capsys.readouterr()
    assert main(["classify"]) == 0
    out = capsys.readouterr().out
    assert "1: od        # 使用者上傳時指定的項目" in out
    assert "2: decap        # 使用者上傳時指定的項目；工具判成「Substrate" in out and "放錯項目" in out

    job_dir = cfg.reports_dir / "F030"

    def write(data: dict) -> None:
        (job_dir / READINGS).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    said = small()                                                   # 照使用者說的寫（第 2 頁當成 Decap）：
    said["pages"] = {1: "od", 2: "decap"}                            # 工具有把握地判成別的 → 擋下來，提醒可能放錯
    del said["substrate"]
    del said["decap"]["conditions"][0]["tests"]["U2 ProS"]
    write(said)
    assert main(["classify"]) == 1
    assert "可能放錯項目，先問使用者" in capsys.readouterr().out
    raw = small()                                                    # 改成實際的項目：和使用者指定的不同 → 也要有依據
    raw["pages"] = {1: "od", 2: "substrate"}
    raw["substrate"]["page"] = 2
    del raw["decap"]
    write(raw)
    assert main(["classify"]) == 1
    assert "使用者上傳時指定的項目是 decap" in capsys.readouterr().out
    raw["overrides"] = {2: "問過使用者：這一份放錯項目，是 Substrate"}
    write(raw)
    assert main(["classify"]) == 0
    capsys.readouterr()
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    manifest = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
    assert [s.get("item") for s in manifest["sources"]] == ["od", "decap"]

    shutil.rmtree(job_dir / "work")                                  # 重建工作區：指定的項目也要回來
    capsys.readouterr()
    assert main(["restore", "-r", "F030"]) == 0
    assert flow.declared_items(Job.resolve(cfg, "F030")) == {1: "od", 2: "decap"}
