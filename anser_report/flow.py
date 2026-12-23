"""工作流：測試報告每次都照同一串步驟做，每一步都有關卡。

``anser-report flow`` 由上到下核對，停在第一個還沒完成的步驟並說明要做什麼：

1. **讀入**　掃描檔 → 頁面（``new``／``add``），並指定測試類型（``new --type``／``types --set``；
   :mod:`anser_report.testtypes`：類型決定測試項目、判斷標準與報告內容，沒有預設值）
2. **偵測噴印**　每一頁的噴印圖形（``strips``）
3. **判定**　每一頁是哪種測試（``classify``；條件表見 ``docs/classify.md``）
4. **讀數**　目視確認分類、放大讀紙本，寫成 ``readings.yaml``；工具的判定和確認的分類要對得上
5. **規格**　``compose``：固定的邏輯由讀數算出結論、排出投影片（``spec.json`` 不手改）
6. **產生**　``build``：切圖、套母片，沒有警告
7. **目視檢查**　看過切圖總覽與每一張預覽後，``flow --reviewed`` 記下檢查的是哪一份 PPTX
8. **歸檔**　``finalize``：檔案資訊記下分類、讀數檔的雜湊與邏輯版本

前面的步驟一變動（讀數改了、邏輯改了、重新產生了），後面的步驟就要重做——所以同一份讀數檔、同一版邏輯，
做出來的報告一定相同；「跳過某一步」也歸不了檔。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import testtypes
from .classify import BY_KEY, VERSION, consistent, page_ranges, test_name
from .compose import ComposeError, compose, spec_text
from .config import Config
from .imgio import sha256_file
from .job import Job, JobError
from .readings import EACH_MARK_BEFORE, READINGS, ReadingsError, check_pages, load_readings

DONE, TODO, WAIT = "done", "todo", "wait"
MARKS = {DONE: "✓", TODO: "→", WAIT: "・"}


@dataclass
class Step:
    key: str
    name: str
    state: str = WAIT
    detail: str = ""
    todo: str = ""


STEPS = (
    ("ingest", "讀入掃描檔、指定測試類型"),
    ("strips", "偵測噴印圖形"),
    ("classify", "判定每一頁的測試項目"),
    ("readings", "確認分類、讀紙本（readings.yaml）"),
    ("compose", "產生規格（spec.json）"),
    ("build", "產生報告（PPTX）"),
    ("review", "目視檢查"),
    ("finalize", "歸檔（檔案資訊）"),
)


class NotDone(Exception):
    """這一步還沒完成：``str(exc)`` 是要做的事。"""


def readings_path(job: Job) -> Path:
    return job.root / READINGS


def has_readings(job: Job) -> bool:
    return readings_path(job).is_file()


def job_type(job: Job) -> testtypes.TestType:
    """這份報告的測試類型（沒有指定、或還沒有定義時丟出 :class:`testtypes.TestTypeError`）。"""
    return testtypes.get(job.data.get("test_type"))


def set_type(job: Job, name: str) -> testtypes.TestType:
    """指定這份報告的測試類型（要是已定義的類型）。類型換了，舊的判定會重算。"""
    test_type = testtypes.get(name)
    job.data["test_type"] = test_type.name
    job.save()
    return test_type


def auto_results(job: Job) -> dict[int, dict[str, Any] | None]:
    """各頁目前有效的自動判定（``{頁碼: result｜None}``；None＝還沒判定、條件表改版了、或是用別的測試類型判的）。"""
    name = job.data.get("test_type")
    out: dict[int, dict[str, Any] | None] = {}
    for page in job.pages:
        record = page.get("classify") or {}
        current = record.get("version") == VERSION and record.get("type") == name
        out[page["index"]] = record.get("result") if current else None
    return out


def declared_items(job: Job) -> dict[int, str]:
    """使用者上傳時指定的測試項目（``new``／``add`` 的 ``--item``；互動介面分項上傳的檔案）：``{頁碼: 項目}``。

    沒有指定（不拆分上傳）的頁不在裡面——那些頁靠判定（classify）與目視確認。
    """
    sources = job.data.get("sources", [])
    out: dict[int, str] = {}
    for page in job.pages:
        number = page.get("source")
        item = sources[number].get("item") if isinstance(number, int) and number < len(sources) else None
        if item:
            out[page["index"]] = item
    return out


def compare_pages(job: Job, readings: dict[str, Any]) -> tuple[list[str], list[str]]:
    """工具的判定、使用者上傳時指定的項目 vs 確認的分類。回傳 (對不上的, 提醒)。

    對不上＝工具有把握地判成別的項目，或確認的分類和使用者指定的項目不同，而且 ``overrides`` 沒有寫確認的依據。
    提醒＝工具判不出來（?）的頁——確認的分類照寫，但交付時要說明（使用者指定了項目的頁照指定的做，不必另外說明）。
    """
    wrong: list[str] = []
    notes: list[str] = []
    unsure: dict[str, list[int]] = {}
    declared = declared_items(job)
    told: dict[str, list[int]] = {}
    for index, result in auto_results(job).items():
        confirmed = readings["pages"].get(index)
        if result is None or confirmed is None:
            continue
        said = declared.get(index)
        if said and confirmed not in (said, "skip") and index not in readings["overrides"]:
            wrong.append(f"第 {index} 頁：使用者上傳時指定的項目是 {said}，readings.yaml 寫 {confirmed}"
                         "——先問使用者是不是放錯項目；確認之後在 overrides 寫下依據")
        same = consistent(result["test"], confirmed)
        if same is None:
            (told if said == confirmed else unsure).setdefault(confirmed, []).append(index)
        elif same is False and index not in readings["overrides"]:
            wrong.append(f"第 {index} 頁：工具判定是「{test_name(result['test'])}」，readings.yaml 寫 {confirmed}"
                         + (f"（使用者上傳時指定的是 {said}——可能放錯項目，先問使用者）" if said else "")
                         + "——放大確認；確定工具判錯時，在 overrides 寫下確認的依據")
    wrong += dry_mismatches(job, readings)
    for kind, pages in unsure.items():
        notes.append(f"第 {page_ranges(pages)} 頁工具判不出來，目視確認為 {kind}")
    for kind, pages in told.items():
        notes.append(f"第 {page_ranges(pages)} 頁工具判不出來，照使用者上傳時指定的項目：{kind}")
    for index, reason in readings["overrides"].items():
        notes.append(f"第 {index} 頁依目視確認（和工具的判定不同）：{reason}")
    return wrong, notes


def dry_mismatches(job: Job, readings: dict[str, Any]) -> list[str]:
    """乾燥時間：讀數寫的圖形與紙，和工具在那一頁找到的擦拭圖形、量到的底色對不上的地方。

    每一個圖形都要放進報告（使用者 2026-12-11：把圖形截下來都放上去），所以讀數要一個不漏；
    紙是看底色分的（黃色底材＝牛皮紙、白色底材＝銅板紙），讀數寫的紙要和量到的底色一致。
    """
    tests = (readings.get("dry") or {}).get("tests", [])
    if not tests:
        return []
    colors = testtypes.get(readings["test_type"]).criteria.dry_colors
    pages = {page["index"]: page for page in job.pages}
    wrong: list[str] = []
    for test in tests:
        where = f"第 {test['page']} 頁（Dry Time｜{test['model']}｜{test['paper']}）"
        found = [r for r in (pages.get(test["page"]) or {}).get("strips") or [] if r.get("kind") == "wipe"]
        if not found:
            wrong.append(f"{where}：工具在這一頁沒有找到擦拭圖形——看 work/strips/ 的偵測圖，確認頁碼")
            continue
        numbers = sorted(item["strip"] for item in test["prints"])
        if numbers != list(range(1, len(found) + 1)):
            wrong.append(f"{where}：工具找到 {len(found)} 個擦拭圖形（S1–S{len(found)}），讀數寫的是 "
                         f"{'、'.join(f'S{n}' for n in numbers)}——每一個圖形都要寫（都要放進報告）")
        tints = {r.get("paper") for r in found}
        papers = {colors.get(tint) for tint in tints}
        if papers != {test["paper"]}:
            seen = "、".join(sorted(testtypes.DRY_TINTS.get(tint, str(tint)) for tint in tints))
            wrong.append(f"{where}：工具量到的底色是{seen}，讀數寫{test['paper']}"
                         "——黃色底材＝牛皮紙、白色底材＝銅板紙；放大確認是哪一種紙")
    return wrong


def _ingest(job: Job, ctx: dict[str, Any]) -> str:
    if not job.pages:
        raise NotDone("anser-report new <掃描檔> --title \"…\" --type <測試類型>")
    try:
        ctx["type"] = job_type(job)
    except testtypes.TestTypeError as exc:
        raise NotDone(f"anser-report types --set <測試類型>\n  {exc}") from exc
    kind = ctx["type"]
    note = "" if kind.tried else "（這個類型試做過一部分，還沒有整個確認）" if kind.trial else "（這個類型還沒有試做過）"
    return f"{len(job.pages)} 頁（{len(job.data.get('sources', []))} 份掃描檔）・{ctx['type'].name}{note}"


def _strips(job: Job, ctx: dict[str, Any]) -> str:
    missing = [page["index"] for page in job.pages if "strips" not in page]
    if missing:
        raise NotDone(f"anser-report strips（第 {page_ranges(missing)} 頁還沒有偵測），並看 work/strips/ 的偵測圖")
    kinds = {"nozzle": 0, "content": 0, "count": 0, "wipe": 0}
    for page in job.pages:
        for record in page["strips"]:
            kinds[record.get("kind", "nozzle")] += 1
    wipes = f"・擦拭圖形 {kinds['wipe']} 個" if kinds["wipe"] else ""          # 乾燥時間（水性）才有
    return f"噴嘴測試圖形 {kinds['nozzle']} 條・圖文噴印 {kinds['content']} 條・計數噴印 {kinds['count']} 個{wipes}"


def _classify(job: Job, ctx: dict[str, Any]) -> str:
    results = auto_results(job)
    missing = [index for index, result in results.items() if result is None]
    if missing:
        raise NotDone(f"anser-report classify（第 {page_ranges(missing)} 頁還沒有判定），並看 work/classify/ 的總覽圖")
    groups: dict[str | None, list[int]] = {}
    for index, result in results.items():
        groups.setdefault(result["test"], []).append(index)
    parts = [f"{BY_KEY[key].name.split('（')[0]} {len(groups[key])} 頁" for key in BY_KEY if key in groups]
    if None in groups:
        parts.append(f"判不出來 {len(groups[None])} 頁（第 {page_ranges(groups[None])} 頁）")
    return "・".join(parts)


def old_wipe_rule(report_id: str, readings: dict[str, Any]) -> str | None:
    """``cp_marks: 各算一次``（每個擦拭標註各算一次、結論寫合計）只給 2026-12-23 以前交付的報告用（使用者：維持原樣）。
    之後建立的報告寫了這一行就擋下來——多半是從舊的讀數檔改起、沒有拿掉。"""
    if readings.get("cp_marks") and report_id[:8] >= EACH_MARK_BEFORE:
        return (f"readings.yaml 的 cp_marks: {readings['cp_marks']} 只給 2026-12-23 以前交付的報告（維持原樣）用——"
                "這一份報告把這一行拿掉：相差 200 筆以內的擦拭／抽墨標註是同一次擦拭，一次只取一組「擦拭前 → 擦拭」，"
                "結論寫各噴印條件擦拭次數的範圍（使用者 2026-12-23）")
    return None


def _readings(job: Job, ctx: dict[str, Any]) -> str:
    path = readings_path(job)
    if not path.is_file():
        raise NotDone("看 work/classify/ 的總覽圖確認每一頁的分類，放大讀紙本，寫成 readings.yaml"
                      "（寫法見 docs/readings.md；`anser-report classify` 會印出 pages 的草稿）")
    try:
        readings = load_readings(path)
        check_pages(readings, len(job.pages))
    except ReadingsError as exc:
        raise NotDone(str(exc)) from exc
    if readings["test_type"] != ctx["type"].name:
        raise NotDone(f"readings.yaml 的 test_type 寫 {readings['test_type']}，這份報告指定的測試類型是 {ctx['type'].name}"
                      "——確認是哪一種墨匣的測試（不同類型的判斷標準與報告內容不同），兩邊要一致")
    wrong, notes = compare_pages(job, readings)
    if wrong:
        raise NotDone("\n".join(wrong))
    stale = old_wipe_rule(job.report_id, readings)
    if stale:
        raise NotDone(stale)
    from .orders import check_names          # 互動介面的工作單：使用者填的產品／廠商／墨水／卡匣名稱要照寫

    unnamed = check_names(job, readings)
    if unnamed:
        raise NotDone("\n".join(unnamed))
    ctx["readings"] = readings
    ctx["notes"] = notes
    counts: dict[str, int] = {}
    for kind in readings["pages"].values():
        counts[kind] = counts.get(kind, 0) + 1
    detail = "・".join(f"{kind} {count} 頁" for kind, count in counts.items())
    return detail + "".join(f"\n      ＊{note}" for note in notes)


def _compose(job: Job, ctx: dict[str, Any]) -> str:
    try:
        spec, found = compose(ctx["readings"])
    except ComposeError as exc:
        raise NotDone(str(exc)) from exc
    ctx["conclusions"] = found
    text = spec_text(spec)
    if not job.spec_path.is_file() or job.spec_path.read_text(encoding="utf-8") != text:
        raise NotDone("anser-report compose（spec.json 和 readings.yaml 算出來的不一樣；spec.json 不手改）")
    return f"{len(spec['slides'])} 張投影片・{ctx['type'].name}・邏輯版本 {ctx['type'].logic}"


def _build(job: Job, ctx: dict[str, Any]) -> str:
    build = job.data.get("build") or {}
    output = job.root / build["output"] if build.get("output") else None
    if output is None or not output.is_file():
        raise NotDone("anser-report build")
    if build.get("spec_sha256") != sha256_file(job.spec_path):
        raise NotDone("anser-report build（PPTX 不是由目前的 spec.json 產生的）")
    if build.get("warnings"):
        raise NotDone("處理 build 印出的警告後重新 build：\n      " + "\n      ".join(build["warnings"]))
    ctx["output"] = output
    return f"{output.name}（{len(build['slides'])} 張）"


def _review(job: Job, ctx: dict[str, Any]) -> str:
    review = job.data.get("review") or {}
    if review.get("output_sha256") != sha256_file(ctx["output"]):
        raise NotDone("看 work/crops_sheet.png、preview/sheet.jpg 與 work/preview/slide-NN.png 的每一張"
                      "（切圖完整、版面正確、數值和紙本一致），確認後執行 anser-report flow --reviewed")
    return f"{review.get('at', '')} 檢查過這一份 PPTX"


def _finalize(job: Job, ctx: dict[str, Any]) -> str:
    path = job.root / "manifest.json"
    todo = ("anser-report finalize → git add reports/ 原始檔案/ → commit → push → 把 PPTX 交給使用者"
            " → 更新互動介面的報告清單（anser-report order --card）")
    if not path.is_file():
        raise NotDone(todo)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    workflow = manifest.get("workflow") or {}
    if (manifest.get("output", {}).get("sha256") != sha256_file(ctx["output"])
            or workflow.get("readings", {}).get("sha256") != sha256_file(readings_path(job))
            or workflow.get("test_type") != ctx["type"].name or workflow.get("logic") != ctx["type"].logic):
        raise NotDone(todo + "（檔案資訊記的不是目前這一份）")
    return f"manifest.json（{manifest.get('finalized_at', '')}）"


_CHECKS = {"ingest": _ingest, "strips": _strips, "classify": _classify, "readings": _readings,
           "compose": _compose, "build": _build, "review": _review, "finalize": _finalize}


def check(job: Job, upto: str | None = None) -> tuple[list[Step], dict[str, Any]]:
    """由上到下核對各步驟；遇到第一個沒完成的就停（後面的標成等待）。回傳 (步驟, 過程中得到的資料)。"""
    steps = [Step(key, name) for key, name in STEPS]
    ctx: dict[str, Any] = {}
    for step in steps:
        try:
            step.detail = _CHECKS[step.key](job, ctx)
            step.state = DONE
        except NotDone as exc:
            step.state, step.todo = TODO, str(exc)
            break
        if step.key == upto:
            break
    return steps, ctx


def require(job: Job, upto: str) -> dict[str, Any]:
    """``upto`` 之前（含）的步驟都要完成，否則擋下來。回傳過程中得到的資料（讀數、結論數值…）。"""
    steps, ctx = check(job, upto)
    for step in steps:
        if step.state == TODO:
            raise JobError(f"工作流還沒走到這一步——「{step.name}」還沒完成：\n  {step.todo}\n"
                           "（anser-report flow 可以看每一步的狀態）")
        if step.key == upto:
            break
    return ctx


def mark_reviewed(job: Job, cfg: Config) -> str:
    """記下「目視檢查過目前這一份 PPTX」。前面的步驟要先完成。"""
    ctx = require(job, "build")
    job.data["review"] = {"output_sha256": sha256_file(ctx["output"]), "at": cfg.now().isoformat(timespec="seconds")}
    job.save()
    return job.data["review"]["at"]


def manifest_block(job: Job, ctx: dict[str, Any]) -> dict[str, Any]:
    """寫進檔案資訊的工作流紀錄：之後查得到每一頁被分到哪個項目、用哪一份讀數、哪一版邏輯做的。"""
    readings = ctx["readings"]
    by_test: dict[str, list[int]] = {}
    for page, kind in readings["pages"].items():
        by_test.setdefault(kind, []).append(page)
    auto = auto_results(job)
    unused: dict[str, list[int]] = {}
    for page, reason in readings["unused"].items():
        unused.setdefault(reason, []).append(page)
    return {
        "test_type": ctx["type"].name,
        "readings": {"file": READINGS, "sha256": sha256_file(readings_path(job))},
        "logic": ctx["type"].logic,
        "classify_version": VERSION,
        "pages_by_test": {kind: page_ranges(pages) for kind, pages in by_test.items()},
        "unused": {page_ranges(pages): reason for reason, pages in unused.items()},
        "auto_unsure": page_ranges([index for index, result in auto.items() if result and not result["test"]]),
        "overrides": {str(page): reason for page, reason in readings["overrides"].items()},
        "conclusions": ctx["conclusions"],
        "reviewed_at": (job.data.get("review") or {}).get("at"),
    }


__all__ = ["Step", "STEPS", "DONE", "TODO", "WAIT", "MARKS", "check", "require", "mark_reviewed", "manifest_block",
           "has_readings", "readings_path", "auto_results", "compare_pages", "job_type", "set_type"]
