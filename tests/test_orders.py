"""互動介面的工作單（anser-report order）：照工作單讀入掃描檔——新報告、追加資料（使用者上傳原有的 PPT）、
分項與不拆分、使用者填的名稱。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from anser_report import flow, orders, testtypes
from anser_report.cli import main
from anser_report.config import CONFIG_NAME, Config
from anser_report.job import Job
from anser_report.readings import READINGS

from test_workflow import TYPE, small

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture()
def desk(tmp_path, monkeypatch) -> Config:
    """暫存專案，帶著正式的報告格式；原始掃描檔照正式的設定歸到「原始檔案」。"""
    name = "ANSER公司範本"
    shutil.copytree(REPO / "templates" / name, tmp_path / "templates" / name)
    (tmp_path / CONFIG_NAME).write_text(
        f"timezone: Asia/Taipei\ndefault_format: {name}\nworkflow:\n  require_readings: true\n"
        "archive:\n  sources: true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return Config.load(tmp_path)


def ticket(cfg: Config, order_id: str, files: list[tuple[Path, str, str]], fetch: bool = True, **fields) -> dict:
    """做一張工作單：存成介面資料庫取回來的樣子（inbox/_orders/requests/<編號>.json），
    上傳的檔案放在 inbox/<編號>/，用上傳的代號命名（和 Artifact 工具取回來的一樣）。"""
    order = {"id": order_id, "created_at": "2026-12-15T02:00:00.000Z", "updated_at": "2026-12-15T02:00:00.000Z",
             "status": "submitted", "mode": "new", "report_id": "", "test_type": TYPE, "product": "", "cartridge_vendor": "",
             "cartridge": "", "ink_vendor": "", "ink": "", "note": "", "reply": "",
             "files": [{"asset": asset, "name": path.name, "size": path.stat().st_size, "type": "image/png", "item": item}
                       for path, item, asset in files]}
    order.update(fields)
    folder = cfg.inbox_dir / "_orders" / "requests"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{order_id}.json").write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
    if fetch:
        home = cfg.inbox_dir / order_id
        home.mkdir(parents=True, exist_ok=True)
        for path, _item, asset in files:
            shutil.copy(path, home / f"{asset}{path.suffix}")
    return order


def write(job_dir: Path, data: dict) -> None:
    (job_dir / READINGS).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def od_and_substrate() -> dict:
    raw = small()
    raw["pages"] = {1: "od", 2: "substrate"}
    raw["substrate"]["page"] = 2
    del raw["decap"]
    return raw


def test_new_report_from_a_work_order(desk, samples, capsys):
    """製作新報告：分項的檔案照使用者指定的項目、不拆分的靠判定；使用者填的名稱要寫進讀數檔、出現在報告上。"""
    cfg = desk
    forms = samples["forms"]
    ticket(cfg, "R261215-AAA", [(forms["od"], "od", "a" * 32), (forms["substrate"], "all", "b" * 32)],
           product="產品甲", ink_vendor="墨水廠", cartridge_vendor="卡匣廠", note="先做這兩項", by="u_amy0001")
    assert main(["order", "R261215-AAA"]) == 0
    out = capsys.readouterr().out
    assert "送件人：u_amy0001" in out
    assert "製作新報告" in out and 'product: "產品甲"' in out and "先做這兩項" in out
    assert "沒有填的（墨水名稱、卡匣名稱）：照既有的邏輯" in out and "有分項的檔案、也有不拆分的檔案" in out
    home = cfg.inbox_dir / "R261215-AAA"
    assert sorted(p.name for p in home.iterdir()) == sorted([forms["od"].name, forms["substrate"].name])   # 改回原本的檔名
    job = Job.resolve(cfg, None)
    assert job.data["test_type"] == TYPE and job.report_id.endswith("_產品甲")
    # 由工作單建立的報告：編號用工作單的代碼（好幾位同事的機器人同一天做報告也不會撞號）
    assert job.report_id == f"{cfg.now():%Y%m%d}-AAA_產品甲" and orders.short_id(job.report_id) == f"{cfg.now():%Y%m%d}-AAA"
    assert [s.get("item") for s in job.data["sources"]] == ["od", None]
    assert flow.declared_items(job) == {1: "od"}
    done = orders.applied(job)
    assert [o["id"] for o in done] == ["R261215-AAA"] and done[0]["product"] == "產品甲" and "ink" not in done[0]
    assert done[0]["by"] == "u_amy0001"                                 # 送件人的代號（名字不寫進 git）
    assert [(f["name"], f["item"], f["pages"]) for f in done[0]["files"]] == [
        (forms["od"].name, "od", "1"), (forms["substrate"].name, "all", "2")]
    assert main(["order", "R261215-AAA"]) == 2          # 同一張工作單不重複讀入（不會做出第二份報告）
    assert f"已經讀入過報告 {job.report_id}" in capsys.readouterr().err
    assert [p.name for p in cfg.reports_dir.iterdir() if p.is_dir()] == [job.report_id]

    assert main(["classify"]) == 0
    assert "1: od        # 使用者上傳時指定的項目" in capsys.readouterr().out
    raw = od_and_substrate()
    write(job.root, raw)                                 # 沒有照工作單寫名稱：擋下來
    assert main(["compose"]) == 2
    err = capsys.readouterr().err
    assert "工作單 R261215-AAA 填了產品名稱「產品甲」" in err and "ink_vendor" in err and "cartridge_vendor" in err
    raw.update({"product": "產品甲", "ink_vendor": "墨水廠", "cartridge_vendor": "卡匣廠"})
    write(job.root, raw)
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    spec = json.loads((job.root / "spec.json").read_text(encoding="utf-8"))
    assert spec["title"].startswith("產品甲")
    cover = json.dumps(spec["slides"][0], ensure_ascii=False)
    assert "產品甲" in cover and "墨水廠 Test ink" in cover and "卡匣廠 305SLV1" in cover
    assert main(["order", "--card"]) == 2                # 還沒歸檔：不放上介面的報告清單
    assert "還沒有歸檔" in capsys.readouterr().err
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    manifest = json.loads((job.root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["product"] == "產品甲" and manifest["orders"] == done
    assert (cfg.root / "原始檔案" / "產品甲" / forms["od"].name).is_file()        # 依產品名稱分類
    capsys.readouterr()
    assert main(["order", "--card"]) == 0
    card = json.loads((cfg.inbox_dir / "_orders" / "reports" / f"{orders.short_id(job.report_id)}.json")
                      .read_text(encoding="utf-8"))
    assert card == {"report_id": orders.short_id(job.report_id), "folder": job.report_id, "title": spec["title"],
                    "product": "產品甲", "test_type": TYPE, "slides": len(spec["slides"]),
                    "finalized_at": manifest["finalized_at"].replace("T", " ")[:16],
                    "file": manifest["output"]["file"], "sha256": manifest["output"]["sha256"]}     # 介面認 PPT 用的指紋

    shutil.rmtree(job.root / "work")                     # 重建工作區：工作單的紀錄（名稱的關卡）也要回來
    shutil.rmtree(cfg.inbox_dir)
    capsys.readouterr()
    assert main(["restore", "-r", job.report_id]) == 0
    assert "和歸檔時一樣" in capsys.readouterr().out
    assert orders.applied(Job.resolve(cfg, job.report_id)) == done


def test_append_to_an_existing_report(desk, samples, capsys):
    """追加資料：針對原有的報告新增掃描檔，不是另外做一份；原本的頁與讀數不動。"""
    cfg = desk
    forms = samples["forms"]
    ticket(cfg, "R261215-BBB", [(forms["od"], "all", "c" * 32)])
    assert main(["order", "R261215-BBB", "--title", "追加"]) == 0
    job = Job.resolve(cfg, None)
    report = job.report_id
    assert main(["classify"]) == 0
    raw = od_and_substrate()
    raw["pages"] = {1: "od"}
    del raw["substrate"]
    write(job.root, raw)
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    before = json.loads((job.root / "manifest.json").read_text(encoding="utf-8"))
    short = orders.short_id(report)
    capsys.readouterr()

    # 追加資料：使用者自己上傳原有的那一份 PPT（不是從清單選）。介面留下的是它的指紋，這裡用同一個算法算
    pptx = job.root / before["output"]["file"]
    mark = orders.fingerprint(pptx)
    assert mark["sha256"] == before["output"]["sha256"] and mark["title"] == before["title"]
    assert mark["identifier"] == report and mark["by"] == "anser-report"        # build 把報告編號寫進 PPT 的文件摘要
    assert orders.match_report(cfg, mark) == (orders.EXACT, job.root)
    assert main(["order", "--match", str(pptx)]) == 0
    assert "和保存的版本相同" in capsys.readouterr().out
    more = [(forms["substrate"], "Substrate", "d" * 32)]

    edited = cfg.root / "我改過檔名的報告.pptx"                      # 改過的（或比較舊的）PPT：認得出是哪一份，但要先問
    shutil.copy(pptx, edited)
    with edited.open("ab") as handle:
        handle.write(b"\0")
    changed = orders.fingerprint(edited)
    assert changed["sha256"] != mark["sha256"] and changed["identifier"] == report
    assert orders.match_report(cfg, changed) == (orders.SAME_REPORT, job.root)
    assert main(["order", "--match", str(edited)]) == 1
    assert "先問使用者" in capsys.readouterr().out
    ticket(cfg, "R261216-CCC", more, mode="append", report_id=short, report_file={**changed, "match": "exact"})
    assert main(["order", "R261216-CCC"]) == 2           # 介面寫「相同」不算數：自己核對
    err = capsys.readouterr().err
    assert "和保存的最新版本不一樣" in err and "先問使用者" in err and f"-r {short}" in err
    other = {"name": "別人做的報告.pptx", "sha256": "0" * 64, "title": "別的報告", "identifier": "", "by": "", "match": "none"}
    assert orders.match_report(cfg, other) == (orders.UNKNOWN, None)
    ticket(cfg, "R261216-CCC", more, mode="append", report_file=other)
    assert main(["order", "R261216-CCC"]) == 2           # 認不出來的 PPT：請使用者在對話裡提供
    assert "認不出是哪一份報告" in capsys.readouterr().err
    renamed = {**mark, "name": "Sigma 報告 final.pptx"}             # 只改了檔名、內容沒變：指紋相同，照樣認得
    assert orders.match_report(cfg, renamed) == (orders.EXACT, job.root)
    by_name = {"name": f"{short}_舊版.pptx", "sha256": "1" * 64, "title": "", "identifier": "", "by": ""}
    assert orders.match_report(cfg, by_name) == (orders.SAME_REPORT, job.root)     # 舊版的 PPT 沒有記報告編號：看檔名

    ticket(cfg, "R261216-CCC", more, mode="append", report_file=renamed, test_type="水性一吋墨匣測試")
    assert main(["order", "R261216-CCC"]) == 2           # 測試類型和原本的報告不一樣：不放在同一份
    assert "不同類型的測試不放在同一份報告" in capsys.readouterr().err
    ticket(cfg, "R261216-CCC", more, mode="append", report_file=renamed, ink="新的墨水名稱")
    shutil.rmtree(job.root / "work")                     # 從 git 取回來、還沒有重建工作區：先 restore
    assert main(["order", "R261216-CCC"]) == 2
    assert f"anser-report restore -r {short}" in capsys.readouterr().err
    assert main(["restore", "-r", short]) == 0
    capsys.readouterr()
    assert main(["order", "R261216-CCC"]) == 0
    out = capsys.readouterr().out
    assert f"追加資料到既有的報告　報告編號 {report}" in out and "第 2 頁起" in out and "都分好項目了" in out
    job = Job.resolve(cfg, report)
    assert [p.name for p in cfg.reports_dir.iterdir() if p.is_dir()] == [report]          # 沒有另外做一份
    assert len(job.pages) == 2 and [s.get("item") for s in job.data["sources"]] == [None, "substrate"]
    assert [o["id"] for o in orders.applied(job)] == ["R261215-BBB", "R261216-CCC"]
    assert orders.applied(job)[-1]["report_file"] == {"name": "Sigma 報告 final.pptx", "sha256": mark["sha256"], "match": "exact"}
    assert "使用者上傳的原有報告：Sigma 報告 final.pptx" in out and "和保存的版本相同" in out
    assert orders.names(job) == {"ink": ("新的墨水名稱", "R261216-CCC")}
    assert main(["order", "R261216-CCC"]) == 2           # 同一張工作單不重複讀入
    assert "已經讀入過" in capsys.readouterr().err
    assert len(Job.resolve(cfg, report).pages) == 2

    assert main(["strips"]) == 0 and main(["classify"]) == 1          # 新的頁還沒有寫進讀數檔
    assert "第 2 頁" in capsys.readouterr().out
    raw = od_and_substrate()
    write(job.root, raw)
    assert main(["compose"]) == 2                        # 追加時填了新的墨水名稱：讀數檔要照改
    assert "填了墨水名稱「新的墨水名稱」" in capsys.readouterr().err
    raw["ink"] = "新的墨水名稱"
    write(job.root, raw)
    assert main(["compose"]) == 0 and main(["build", "--no-preview"]) == 0
    assert main(["flow", "--reviewed"]) == 1 and main(["finalize"]) == 0
    after = json.loads((job.root / "manifest.json").read_text(encoding="utf-8"))
    assert after["report_id"] == before["report_id"] and after["created_at"] == before["created_at"]
    assert [s["name"] for s in after["sources"]] == [forms["od"].name, forms["substrate"].name]
    assert after["pages"][0] == before["pages"][0] and len(after["pages"]) == 2
    assert after["output"]["slides"] > before["output"]["slides"]
    # 產品名稱跟著改了：原始掃描檔歸到新的產品資料夾，舊資料夾的那一份不留（一樣的產品放一類）
    assert before["sources"][0]["archived"] == f"原始檔案/Test ink/{forms['od'].name}"
    assert [s["archived"] for s in after["sources"]] == [
        f"原始檔案/新的墨水名稱/{forms['od'].name}", f"原始檔案/新的墨水名稱/{forms['substrate'].name}"]
    assert sorted(p.name for p in (cfg.root / "原始檔案").iterdir()) == ["README.md", "新的墨水名稱"]

    # 重新產生之後，使用者手上那一份（追加前的 PPT）就是「比較舊的版本」：再追加時要先問；問過之後用 -r 指定
    assert orders.match_report(cfg, mark) == (orders.SAME_REPORT, job.root)
    ticket(cfg, "R261217-DDD", [(forms["decap"], "all", "k" * 32)], mode="append", report_file=mark)
    assert main(["order", "R261217-DDD"]) == 2
    assert "先問使用者" in capsys.readouterr().err
    assert main(["order", "R261217-DDD", "-r", short]) == 0
    assert "已和使用者確認" in capsys.readouterr().out
    job = Job.resolve(cfg, report)
    assert len(job.pages) == 3 and orders.applied(job)[-1]["report_file"]["match"] == "report・confirmed"


@pytest.mark.parametrize("change, message", [
    ({"status": "cancelled"}, "已經取消了"),
    ({"test_type": "不確定"}, "先問使用者這是哪一種墨匣的測試"),
    ({"test_type": ""}, "先問使用者這是哪一種墨匣的測試"),
    ({"mode": "append"}, "沒有原有的報告（PPT），也沒有寫是哪一份報告"),
    ({"mode": "merge"}, "只能是 new"),
    ({"files": []}, "沒有掃描檔"),
    ({"id": "../x"}, "編號的寫法不對"),
])
def test_orders_that_cannot_be_followed(desk, samples, capsys, change, message):
    cfg = desk
    order = ticket(cfg, "R261215-DDD", [(samples["forms"]["od"], "od", "e" * 32)])
    order.update(change)
    path = cfg.inbox_dir / "_orders" / "requests" / "R261215-DDD.json"
    path.write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
    assert main(["order", str(path)]) == 2
    assert message in capsys.readouterr().err
    assert not cfg.reports_dir.exists() or not any(cfg.reports_dir.iterdir())          # 沒有留下半成品


def test_order_files_are_checked_before_anything_is_read(desk, samples, capsys):
    cfg = desk
    forms = samples["forms"]

    def empty() -> bool:
        return not cfg.reports_dir.exists() or not [p for p in cfg.reports_dir.iterdir() if p.is_dir()]

    assert main(["order", "R261215-EEE"]) == 2                       # 工作單還沒有從介面存下來
    assert "ArtifactData 的 get" in capsys.readouterr().err
    files = [(forms["od"], "od", "f" * 32), (forms["substrate"], "all", "g" * 32)]
    ticket(cfg, "R261215-EEE", files, fetch=False)
    assert main(["order", "R261215-EEE"]) == 2                       # 檔案還沒有取回
    err = capsys.readouterr().err
    assert "還沒有取回" in err and forms["od"].name in err and "f" * 32 in err and empty()
    ticket(cfg, "R261215-EEE", files, fetch=False, files_removed=True)
    assert main(["order", "R261215-EEE"]) == 2
    assert "請使用者重新上傳" in capsys.readouterr().err

    elsewhere = cfg.root / "downloads"                               # 取回的檔案放在別的資料夾：--files
    elsewhere.mkdir()
    shutil.copy(forms["od"], elsewhere / f"{'f' * 32}.png")
    (elsewhere / f"{'g' * 32}.png").write_bytes(b"not the same file")
    ticket(cfg, "R261215-EEE", files, fetch=False)
    assert main(["order", "R261215-EEE", "--files", str(elsewhere)]) == 2
    assert "大小" in capsys.readouterr().err and empty()             # 大小對不上：不用別的檔案代替
    shutil.copy(forms["substrate"], elsewhere / f"{'g' * 32}.png")
    (cfg.inbox_dir / "R261215-EEE" / forms["substrate"].name).unlink()
    ticket(cfg, "R261215-EEE", [(forms["od"], "Dry Time", "f" * 32)], fetch=False)
    assert main(["order", "R261215-EEE", "--files", str(elsewhere)]) == 2
    assert "沒有「Dry Time」這個測試項目" in capsys.readouterr().err and empty()        # 溶劑的類型沒有乾燥時間
    ticket(cfg, "R261215-EEE", files, fetch=False, test_type="不確定")
    assert main(["order", "R261215-EEE", "--files", str(elsewhere), "--type", "溶劑半吋"]) == 0   # 問過使用者之後指定
    assert len(Job.resolve(cfg, None).pages) == 2
    assert (elsewhere / f"{'f' * 32}.png").is_file()                 # 別的資料夾裡的檔案是複製過來的，不搬走


def test_order_rejects_unsafe_or_duplicate_file_names(desk, samples):
    cfg = desk
    od = samples["forms"]["od"]
    for name in ("../outside.png", "sub/inside.png", "C:\\x.png", ""):
        order = ticket(cfg, "R261215-FFF", [(od, "od", "h" * 32)], fetch=False)
        order["files"][0]["name"] = name
        path = cfg.inbox_dir / "_orders" / "requests" / "R261215-FFF.json"
        path.write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(orders.OrderError, match="檔名不能用"):
            orders.load(path)
    order = ticket(cfg, "R261215-FFF", [(od, "od", "h" * 32), (od, "all", "i" * 32)], fetch=False)
    with pytest.raises(orders.OrderError, match="同名的檔案"):
        orders.load(cfg.inbox_dir / "_orders" / "requests" / "R261215-FFF.json")
    wrapped = cfg.inbox_dir / "wrapped.json"                         # {"id":…, "data":{…}} 的包法也讀得出來
    one = ticket(cfg, "R261215-FFF", [(od, "od", "h" * 32)], fetch=False)
    wrapped.write_text(json.dumps({"id": "R261215-FFF", "version": 3, "data": one}, ensure_ascii=False), encoding="utf-8")
    assert orders.load(wrapped)["files"][0]["item"] == "od"


def test_interface_page_matches_the_tool():
    """介面（interface/index.html）上的測試項目、測試類型，要和工具認得的一致。"""
    page = (REPO / "interface" / "index.html").read_text(encoding="utf-8")
    import re

    assert 'id="report-file"' in page and "report-select" not in page     # 追加資料：上傳原有的 PPT，不是下拉式選單
    keys = re.findall(r'\{ key: "([a-z_]+)", name:', page)
    assert keys[0] == orders.UNSPLIT and set(keys[1:]) == set(testtypes.ITEM_ALIASES)
    for key in keys[1:]:
        assert testtypes.item_key(key) == key
    listed = re.findall(r"<option>([^<]+)</option>", page.split('id="type-select"')[1].split("</select>")[0])
    assert listed == testtypes.names()                   # 已定義的測試類型，一個都不多、不少
    only = dict(re.findall(r'\{ key: "([a-z_]+)", name: [^}]*only: "(溶劑|水性)"', page))
    assert only == {"substrate": "溶劑", "dry": "水性", "waterproof": "水性"}     # 只有水性有防水測試（使用者 2026-12-22）
    for key, ink in only.items():                        # 介面依墨水藏起來的項目，就是那種類型沒有的項目
        for name in testtypes.names():
            assert (key in testtypes.get(name).keys) == name.startswith(ink)


def test_colleagues_orders_get_their_own_report_numbers(desk, samples, capsys):
    """好幾位同事各自送件、同一天做報告：編號用工作單的代碼，不會撞號；送件人與頁面上的回答照記。"""
    cfg = desk
    forms = samples["forms"]
    ticket(cfg, "R261215-K7Q", [(forms["od"], "od", "m" * 32)], product="同一個產品", by="u_amy0001")
    ticket(cfg, "R261215-Z9X", [(forms["od"], "od", "n" * 32)], product="同一個產品", by="u_bob0002",
           status="answered", answer="第 1 頁的日期是 3.17")
    assert main(["order", "R261215-K7Q"]) == 0 and main(["order", "R261215-Z9X"]) == 0
    out = capsys.readouterr().out
    assert "送件人在頁面上的回答" in out and "第 1 頁的日期是 3.17" in out
    day = f"{cfg.now():%Y%m%d}"
    assert sorted(p.name for p in cfg.reports_dir.iterdir() if p.is_dir()) == [f"{day}-K7Q_同一個產品", f"{day}-Z9X_同一個產品"]
    assert orders.short_id(f"{day}-K7Q_同一個產品") == f"{day}-K7Q" and orders.short_id("20261209-001_OD與Decap測試") == "20261209-001"
    assert orders.short_id("20261209-001.pptx") == "20261209-001"
    assert orders.report_id_for(cfg, {"id": "不是工作單的寫法"}, "x") is None
    weird = ticket(cfg, "R261215-W2W", [(forms["od"], "od", "o" * 32)], by="不是代號")
    assert orders.load(cfg.inbox_dir / "_orders" / "requests" / "R261215-W2W.json")["by"] == ""   # 不認得的代號不記
    assert weird["by"] == "不是代號"


def test_reindex_rebuilds_the_generated_indexes(desk, samples, capsys):
    """合併好幾個機器人的分支之後，總表由各報告的檔案資訊重建。"""
    cfg = desk
    assert main(["reindex"]) == 0
    assert (cfg.reports_dir / "INDEX.md").is_file()
    assert "沒有封存的掃描檔" in capsys.readouterr().out



def test_parts_read_back_are_joined_checked_and_ordered(desk, samples, capsys):
    """沒有 Artifact 工具時（同事的機器人：先 copy_asset 到自己的收件匣、再分段 read_asset）：
    分段讀回來的檔案依序接起來、核對大小與 SHA-256，存成工作單上的代號；order 認得它。
    工作單用 claude-artifacts 的 db_get（as_file）存下來的樣子：{"id", "data": {…}, "version", …}。"""
    cfg = desk
    od = samples["forms"]["od"]
    data = od.read_bytes()
    digest = __import__("hashlib").sha256(data).hexdigest()
    third = len(data) // 3 + 1
    parts = []
    for n, start in enumerate(range(0, len(data), third)):
        part = cfg.root / "tool-results" / f"part-{n}.bin"
        part.parent.mkdir(exist_ok=True)
        part.write_bytes(data[start:start + third])
        parts.append(str(part))
    assert len(parts) == 3
    asset, copy = "a" * 32, "c" * 32                                  # 工作單上的代號／收件匣裡複本的代號
    home = cfg.inbox_dir / "R261215-JNP"

    for wrong in ([parts[1], parts[0], parts[2]], parts[:2], [parts[0], parts[0], parts[1], parts[2]]):
        assert main(["join", *wrong, "--sha256", digest, "--size", str(len(data)),
                     "--order", "R261215-JNP", "--asset", asset]) == 2
        assert "byte_offset 0" in capsys.readouterr().err
        assert not home.exists() or not any(home.iterdir())          # 對不上：不留下半個檔案
    assert main(["join", *parts, "--sha256", "0" * 64, "--order", "R261215-JNP", "--asset", asset]) == 2
    assert "SHA-256" in capsys.readouterr().err
    assert main(["join", *parts, "--sha256", digest, "--order", "R261215-JNP", "--asset", "../x"]) == 2
    capsys.readouterr()

    assert main(["join", *parts, "--sha256", digest, "--size", str(len(data)),
                 "--order", "R261215-JNP", "--asset", asset]) == 0
    assert "SHA-256 相符" in capsys.readouterr().out
    joined = home / f"{asset}.png"                                    # 副檔名照檔頭（PNG）
    assert joined.read_bytes() == data and not (home / f"{copy}.png").exists()

    order = ticket(cfg, "R261215-JNP", [(od, "od", asset)], fetch=False)
    folder = cfg.inbox_dir / "_orders" / "requests"
    packed = {"authorship_notice": "…", "notice": "…", "id": "R261215-JNP", "data": order,
              "version": 2, "updatedAt": "2026-12-15T07:25:39Z"}
    (folder / "R261215-JNP.json").write_text(json.dumps(packed, ensure_ascii=False) + "\n", encoding="utf-8")
    assert main(["order", "R261215-JNP"]) == 0
    assert "改回原本的檔名" in capsys.readouterr().out
    assert (home / od.name).read_bytes() == data and not joined.exists()
    assert len(Job.resolve(cfg, None).pages) == 1
