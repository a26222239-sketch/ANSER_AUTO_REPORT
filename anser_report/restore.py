"""重建工作區：讓「從 git 取回的報告」可以接著做。

報告資料夾裡進 git 的是成品與紀錄（讀數檔、規格、切圖、PPTX、檔案資訊）；``work/``（頁面影像、偵測與判定的結果、
job.json）不進 git。換一台電腦、換一個工作階段要接著做這份報告（改讀數、改排法後重新產生、加新的掃描檔）時，
用原始掃描檔把工作區重建回來::

    anser-report restore                    # 列出每一份報告：工作區在不在、原始掃描檔找不找得到
    anser-report restore -r 20261209-001    # 重建這一份（--from <資料夾> 指定原始掃描檔在哪裡）

原始掃描檔依序在這些地方找：檔案資訊記的封存位置（``原始檔案/<產品>/``，``archive.sources`` 開著時 finalize 會放進去、跟著進 git）、
讀入時的位置、``--from`` 指定的資料夾、``inbox/``、來源資料夾。

做法：照檔案資訊（manifest.json）的 ``ingest`` 紀錄重做每一個讀入的步驟——哪個檔案的哪幾頁、每一頁校正的歪斜角度、
之後的旋轉；角度用紀錄的值，不重新估計，所以結果和估計方法改不改無關。原始掃描檔先核對 SHA-256，不是同一份就停下來。
重做之後逐頁核對尺寸、旋轉與校正角度，再偵測噴印、判定測試項目，最後**驗證**：

- 由讀數檔算出來的規格和提交的 ``spec.json`` 逐字相同；
- 每一張切圖重切之後和檔案資訊記的 SHA-256 相同。

兩項都通過、提交的 PPTX 也是檔案資訊記的那一份時，工作流的狀態（產生、目視檢查、歸檔）一併恢復——
``anser-report flow`` 會顯示全部完成，接著改什麼就從那一步往下做。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .imgio import sha256_file
from .job import Job, JobError

Log = Callable[[str], None]
MANIFEST = "manifest.json"
SOURCE_DIR = "source"                    # 舊的封存位置（報告資料夾裡）；現在封存在「原始檔案/<產品>/」
PAGE_KEYS = ("source_name", "source_page", "width", "height", "dpi", "rotation", "deskew")


@dataclass
class Status:
    """一份報告能不能重建。"""
    root: Path
    report_id: str
    title: str
    has_work: bool
    has_steps: bool
    found: dict[str, Path] = field(default_factory=dict)       # 來源檔名 → 找到而且雜湊相符的檔案
    missing: list[dict[str, Any]] = field(default_factory=list)  # 找不到的來源（檔案資訊的紀錄）
    wrong: list[tuple[dict[str, Any], Path]] = field(default_factory=list)  # 找到同名的檔案但內容不同


def report_roots(cfg: Config) -> list[Path]:
    """有檔案資訊的報告資料夾（依編號排序）。"""
    if not cfg.reports_dir.is_dir():
        return []
    return sorted(p for p in cfg.reports_dir.iterdir() if p.is_dir() and (p / MANIFEST).is_file())


def find_report(cfg: Config, ref: str) -> Path:
    """依報告編號（可以只寫開頭）或路徑找到有檔案資訊的報告資料夾。"""
    for candidate in (Path(ref), cfg.reports_dir / ref):
        if (candidate / MANIFEST).is_file():
            return candidate
    matches = [p for p in report_roots(cfg) if p.name.startswith(ref)]
    if len(matches) > 1:
        raise JobError(f"「{ref}」對應到多份報告，請寫完整的報告編號：" + "、".join(p.name for p in matches))
    if not matches:
        raise JobError(f"找不到有檔案資訊（{MANIFEST}）的報告：{ref}")
    return matches[0]


def load_manifest(root: Path) -> dict[str, Any]:
    return json.loads((root / MANIFEST).read_text(encoding="utf-8"))


def _search_dirs(cfg: Config, root: Path, extra: list[Path]) -> list[Path]:
    from .ingest import source_roots

    dirs = [root / SOURCE_DIR, *extra, cfg.root / "inbox", *source_roots(cfg)]
    seen: list[Path] = []
    for path in dirs:
        if path not in seen:
            seen.append(path)
    return seen


def _candidates(cfg: Config, source: dict[str, Any], dirs: list[Path], extra: list[Path]) -> list[Path]:
    from .manifest import sources_dir

    name = source["name"]
    out: list[Path] = []
    for recorded in (source.get("archived"), source.get("path")):
        if recorded:                                     # 封存的位置（原始檔案/<產品>/…）、讀入時記下的位置
            path = Path(str(recorded))
            out.append(path if path.is_absolute() else cfg.root / path)
    out += [d / name for d in dirs]
    for base in [sources_dir(cfg), *extra]:              # 封存的資料夾與指定的資料夾：底下的子資料夾也找
        try:
            out.extend(sorted(base.rglob(name)))
        except OSError:
            continue
    return out


def status(cfg: Config, root: Path, extra: list[Path] | None = None) -> Status:
    """這份報告的工作區在不在、有沒有讀入步驟的紀錄、原始掃描檔找不找得到（核對大小與 SHA-256）。"""
    extra = [Path(p) for p in (extra or [])]
    manifest = load_manifest(root)
    info = Status(root, manifest.get("report_id") or root.name, manifest.get("title") or "",
                  (root / "work" / "job.json").is_file(), bool(manifest.get("ingest")))
    dirs = _search_dirs(cfg, root, extra)
    for source in manifest.get("sources", []):
        same_name: Path | None = None
        for path in _candidates(cfg, source, dirs, extra):
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            same_name = same_name or path
            if path.stat().st_size == source["bytes"] and sha256_file(path) == source["sha256"]:
                info.found[source["name"]] = path
                break
        else:
            if same_name is not None:
                info.wrong.append((source, same_name))
            else:
                info.missing.append(source)
    return info


def describe(cfg: Config, info: Status) -> list[str]:
    """`anser-report restore`（不指定報告）列出來的說明。"""
    manifest = load_manifest(info.root)
    total = len(manifest.get("sources", []))
    lines = [f"{info.report_id}｜{info.title}"]
    lines.append("  工作區：" + ("在（anser-report flow 可以看做到哪一步）" if info.has_work
                               else "不在（work/ 不進 git）——要接著做先重建"))
    if not info.has_steps:
        lines.append("  ⚠ 檔案資訊裡沒有讀入步驟的紀錄（第 1.0 版以前歸檔的）：不能自動重建，要照原本的步驟重新讀入")
    lines.append(f"  原始掃描檔：{total} 份，找到 {len(info.found)} 份"
                 + ("" if len(info.found) == total else "——缺的要先向使用者取得（放到 inbox/ 或用 --from 指定資料夾）"))
    for source in info.missing:
        lines.append(f"    ✗ {source['name']}（{source['bytes']:,} bytes，SHA-256 {source['sha256'][:16]}…）")
    for source, path in info.wrong:
        lines.append(f"    ✗ {source['name']}：{path} 和讀入時的不是同一份（大小或 SHA-256 不同）")
    if not info.has_work and info.has_steps and len(info.found) == total:
        lines.append(f"  → anser-report restore -r {info.report_id.split('_')[0]}")
    return lines


def _fail_sources(info: Status) -> JobError:
    lines = [f"{info.report_id}：原始掃描檔不齊，不能重建工作區。"]
    for source in info.missing:
        lines.append(f"  找不到 {source['name']}（{source['bytes']:,} bytes，SHA-256 {source['sha256']}）")
    for source, path in info.wrong:
        lines.append(f"  {path} 和讀入時的 {source['name']} 不是同一份（大小或 SHA-256 不同）")
    lines.append("這幾個檔案不在「原始檔案」資料夾裡（沒有跟著進 git，或被移走了）：請使用者提供，"
                 "放到 inbox/ 或用 --from <資料夾> 指定；不要用別的檔案代替。")
    return JobError("\n".join(lines))


def _replay(job: Job, cfg: Config, steps: list[dict[str, Any]], found: dict[str, Path],
            password: str | None, log: Log) -> None:
    from .ingest import ingest
    from .pipeline import analyze_page, deskew_page, rotate_page

    for step in steps:
        op = step.get("op")
        if op == "add":
            log(f"讀入 {step['source']}" + (f"（第 {step['pages']} 頁）" if step.get("pages") else ""))
            for index in ingest(job, cfg, [found[step["source"]]], password=password, replay=step, log=log):
                analyze_page(job, cfg, index)
        elif op == "rotate":
            for index in step["pages"]:
                rotate_page(job, cfg, index, step["angle"])
            log(f"旋轉第 {_ranges(step['pages'])} 頁 {step['angle']:g}°")
        elif op == "deskew":
            for index in step["pages"]:
                deskew_page(job, cfg, index, angle=step["angle"])
            log(f"校正歪斜：第 {_ranges(step['pages'])} 頁 {step['angle']:+.2f}°")
        else:
            raise JobError(f"檔案資訊的 ingest 有不認得的步驟：{step!r}（用比較新的版本歸檔的？）")
    job.save()


def _ranges(pages: list[int]) -> str:
    from .classify import page_ranges

    return page_ranges(sorted(pages))


def _check_pages(job: Job, manifest: dict[str, Any]) -> list[str]:
    """重做之後的頁面和檔案資訊記的逐頁核對。"""
    wrong: list[str] = []
    recorded = manifest.get("pages", [])
    if len(recorded) != len(job.pages):
        return [f"頁數不同：重建 {len(job.pages)} 頁，檔案資訊 {len(recorded)} 頁"]
    for page, old in zip(job.pages, recorded):
        for key in PAGE_KEYS:
            new_value, old_value = page.get(key, 0), old.get(key, 0)
            if key in ("deskew", "dpi"):
                same = abs(float(new_value or 0) - float(old_value or 0)) < 0.005
            else:
                same = new_value == old_value
            if not same:
                wrong.append(f"第 {page['index']} 頁的 {key}：重建 {new_value}，檔案資訊 {old_value}")
    return wrong


def _classify(job: Job) -> None:
    from . import classify as C
    from . import flow

    test_type = flow.job_type(job)
    for page in job.pages:
        img = job.load_page(page["index"])
        page["classify"] = C.classify_page(img, float(page.get("dpi") or 300.0), page.get("strips"),
                                           page.get("count_other"), test_type)
    job.save()


def _verify(job: Job, cfg: Config, manifest: dict[str, Any], log: Log) -> list[str]:
    """規格與切圖和提交的是不是一樣；一樣的話把產生、目視檢查、歸檔的狀態恢復回來。回傳不一樣的地方。"""
    from . import flow
    from .builder import build_report, load_spec
    from .pipeline import render_crops_sheet

    problems: list[str] = []
    if not job.spec_path.is_file():
        return ["報告資料夾裡沒有 spec.json：沒有東西可以核對"]
    if flow.has_readings(job):
        steps, _ = flow.check(job, upto="compose")
        stuck = next((step for step in steps if step.state == flow.TODO), None)
        if stuck is not None:
            return [f"工作流停在「{stuck.name}」：{stuck.todo}"]
        log("規格：由 readings.yaml 算出來的和提交的 spec.json 逐字相同")
    recorded = {crop["file"]: crop["sha256"] for crop in manifest.get("crops", [])}
    before = {file: (sha256_file(job.root / file) if (job.root / file).is_file() else None) for file in recorded}
    scratch = job.work / "restore_check.pptx"
    result = build_report(cfg, load_spec(job.spec_path), job=job, out=scratch)
    if result.warnings:
        problems += [f"產生時的警告：{warning}" for warning in result.warnings]
    made = {crop["file"]: crop["sha256"] for crop in job.crops}
    for file, sha in recorded.items():
        if file not in made:
            problems.append(f"切圖 {file}：這次沒有切出來")
        elif made[file] != sha:
            problems.append(f"切圖 {file}：重切的和檔案資訊記的不一樣")
        elif before[file] not in (None, sha):
            problems.append(f"切圖 {file}：報告資料夾裡原本的檔案和檔案資訊記的不一樣")
    extra = sorted(set(made) - set(recorded))
    if extra:
        problems.append(f"多切出 {len(extra)} 張檔案資訊沒有的切圖：{'、'.join(extra[:5])}{'…' if len(extra) > 5 else ''}")
    if not problems:
        log(f"切圖：{len(recorded)} 張重切之後都和檔案資訊記的 SHA-256 相同")
    render_crops_sheet(job)
    output = manifest.get("output") or {}
    committed = job.root / output["file"] if output.get("file") else None
    if scratch.is_file():
        if committed is not None and not committed.is_file() and not problems:
            shutil.move(str(scratch), str(committed))      # 報告檔沒有跟著進 git：用這次產生的
        else:
            scratch.unlink()
    build = job.data.get("build") or {}
    if problems or committed is None or not committed.is_file():
        job.data.pop("build", None)                        # 不一樣：不恢復狀態，照工作流重新產生
        job.save()
        return problems
    build["output"] = job.rel(committed)
    build["spec_sha256"] = sha256_file(job.spec_path)
    job.data["build"] = build
    if sha256_file(committed) == output.get("sha256"):     # 提交的 PPTX 就是檢查過、歸檔的那一份
        build["built_at"] = manifest.get("finalized_at") or build.get("built_at")
        reviewed = (manifest.get("workflow") or {}).get("reviewed_at")
        if reviewed:
            job.data["review"] = {"output_sha256": output["sha256"], "at": reviewed}
        job.data["finalized"] = {"at": manifest.get("finalized_at"), "pruned_crops": []}
        log("報告檔：提交的 PPTX 就是檔案資訊記的那一份——產生、目視檢查、歸檔的狀態已恢復")
    else:
        log("報告檔：這次重新產生了 PPTX（原本的不在或和檔案資訊記的不同）——要重新目視檢查、歸檔")
    job.save()
    return problems


def restore(cfg: Config, ref: str, extra: list[str | Path] | None = None, verify: bool = True,
            force: bool = False, password: str | None = None, log: Log = print) -> tuple[Job, list[str]]:
    """重建一份報告的工作區。回傳 (工作區, 和提交的不一樣的地方)；原始掃描檔不齊、頁面對不上時丟 JobError。"""
    from .strips import detect_job_strips

    root = find_report(cfg, ref)
    manifest = load_manifest(root)
    info = status(cfg, root, [Path(p) for p in (extra or [])])
    if info.has_work and not force:
        raise JobError(f"{info.report_id} 的工作區已經在了（{root / 'work'}）。anser-report flow -r {root.name} 可以看做到哪一步；"
                       "確定要丟掉重建才加 --force。")
    steps = manifest.get("ingest")
    if not steps:
        raise JobError(f"{info.report_id} 的檔案資訊沒有讀入步驟的紀錄（ingest；第 1.0 版以前歸檔的），不能自動重建。\n"
                       "請照原本的步驟重新讀入（new／add／rotate），再 strips → classify → compose。")
    if info.missing or info.wrong:
        raise _fail_sources(info)
    if info.has_work:
        shutil.rmtree(root / "work")
    job = Job.create(cfg, title=manifest.get("title") or "", report_id=manifest.get("report_id") or root.name)
    try:
        job.data["created_at"] = manifest.get("created_at") or job.data["created_at"]
        test_type = (manifest.get("workflow") or {}).get("test_type")
        if test_type:
            job.data["test_type"] = test_type
        _replay(job, cfg, steps, info.found, password, log)
        for source, recorded in zip(job.data["sources"], manifest.get("sources", [])):
            if recorded.get("item"):                       # 使用者上傳時指定的測試項目
                source["item"] = recorded["item"]
        if manifest.get("orders"):                         # 互動介面的工作單（使用者填的名稱要跟著報告走）
            job.data["orders"] = manifest["orders"]
        if job.data.get("ingest") != steps:
            raise JobError("重做的讀入步驟和檔案資訊記的不一樣（程式的問題：請回報）")
        wrong = _check_pages(job, manifest)
        if wrong:
            raise JobError("重建的頁面和檔案資訊記的不一樣：\n  " + "\n  ".join(wrong[:12])
                           + ("\n  …" if len(wrong) > 12 else ""))
        log(f"頁面：{len(job.pages)} 頁都和檔案資訊記的一樣（來源、尺寸、旋轉、歪斜校正）")
        detect_job_strips(job)
        job.save()
        if test_type:
            _classify(job)
        log("噴印偵測、測試項目的判定：完成")
    except Exception:
        shutil.rmtree(root / "work", ignore_errors=True)   # 重建失敗就不留下半成品
        raise
    problems = _verify(job, cfg, manifest, log) if verify else []
    job.mark_current(cfg)
    return job, problems
