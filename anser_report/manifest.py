"""檔案資訊 (manifest) 與報告總索引。

每份報告完成後，在 ``reports/<報告編號>/manifest.json`` 記錄：

* 來源掃描檔（檔名、大小、SHA-256、頁數）
* 每一頁的尺寸、解析度、旋轉與歪斜校正
* 每張切圖來自哪個檔案的哪一頁、哪個位置（千分座標），用在哪幾張投影片
* 使用的母片與報告格式、產出的 PPTX（大小、SHA-256、投影片數）
* 測試報告：測試類型（溶劑半吋墨匣測試…）、每一頁的測試項目、讀數檔的雜湊、邏輯版本與結論數值（``workflow``）

``reports/INDEX.md`` 與 ``reports/index.json`` 則是所有報告的總表，由各 manifest 重建。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config
from .imgio import sha256_file
from .job import Job, JobError

MANIFEST = "manifest.json"
SCHEMA = "anser-report/manifest@1"


def _relative_to_root(cfg: Config, path: Path) -> str:
    try:
        return path.resolve().relative_to(cfg.root).as_posix()
    except ValueError:
        return str(path)


def prune_crops(job: Job, used: set[str]) -> list[str]:
    """刪除沒有用在任何投影片上的切圖檔。"""
    removed: list[str] = []
    if job.crops_dir.is_dir():
        for path in sorted(job.crops_dir.iterdir()):
            rel = job.rel(path)
            if path.is_file() and rel not in used:
                path.unlink()
                removed.append(rel)
    job.data["crops"] = [c for c in job.crops if c["file"] in used]
    return removed


def write_report_gitignore(job: Job, cfg: Config) -> None:
    """依封存設定決定這份報告的哪些檔案不進版控。"""
    rules = ["# 由 anser-report 依 anser.yaml 的 archive 設定產生", "work/"]
    if not cfg.get("archive.crops", True):
        rules.append("crops/")
    if not cfg.get("archive.output", True):
        rules.append("*.pptx")
    if not cfg.get("archive.preview", True):
        rules.append("preview/")
    if not cfg.get("archive.sources", False):
        rules.append("source/")
    (job.root / ".gitignore").write_text("\n".join(rules) + "\n", encoding="utf-8")


def archive_sources(job: Job, cfg: Config) -> dict[str, str]:
    """把原始掃描檔複製到報告資料夾的 source/，回傳 {來源檔名: 相對路徑}。"""
    archived: dict[str, str] = {}
    target_dir = job.root / "source"
    for source in job.data["sources"]:
        original = Path(source["path"])
        if not original.is_absolute():
            original = cfg.root / original
        if not original.is_file():
            continue
        target_dir.mkdir(exist_ok=True)
        target = target_dir / source["name"]
        if not target.is_file() or sha256_file(target) != source["sha256"]:
            shutil.copyfile(original, target)
        archived[source["name"]] = job.rel(target)
    return archived


def deliver_copy(output: Path, folder: str | Path) -> Path:
    """把報告複製到指定資料夾（例如 NAS 上的報告資料夾），回傳複製後的路徑。"""
    target_dir = Path(str(folder))
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / output.name
        shutil.copyfile(output, target)
    except OSError as exc:
        raise JobError(f"無法把報告複製到 {target_dir}：{exc}\n"
                       "（若這是公司內網的資料夾，需在公司網路內、有寫入權限的電腦上執行）") from exc
    return target


def write_manifest(job: Job, cfg: Config, copy_to: str | Path | None = None, freeform: bool = False) -> Path:
    """寫出檔案資訊。需先完成 `anser-report build`。

    ``copy_to``（或設定的 ``deliver.folder``）有值時，另外複製一份 PPTX 過去，並記在檔案資訊裡。
    有紙本讀數檔（readings.yaml）的報告要先走完工作流（:mod:`anser_report.flow`）到「目視檢查」；
    設定 ``workflow.require_readings`` 時，沒有讀數檔的報告要明講 ``freeform``（不是測試表單）才能歸檔。
    """
    from . import flow

    workflow: dict[str, Any] | None = None
    confirmed: dict[int, str] = {}
    if flow.has_readings(job):
        ctx = flow.require(job, "review")
        workflow = flow.manifest_block(job, ctx)
        confirmed = ctx["readings"]["pages"]
    elif cfg.get("workflow.require_readings", False) and not freeform:
        raise JobError("這份報告沒有紙本讀數檔（readings.yaml）。測試報告一律走工作流："
                       "anser-report flow 會顯示下一步。\n"
                       "不是測試表單的文件（規格是手寫的）才加 --freeform 歸檔。")
    build = job.data.get("build")
    if not build:
        raise JobError("這份報告還沒有產生 PPTX，請先執行 `anser-report build`。")
    output = job.root / build["output"]
    if not output.is_file():
        raise JobError(f"找不到產出的報告檔：{output}（請重新執行 `anser-report build`）")

    used: dict[str, list[int]] = {}
    for slide in build["slides"]:
        for file in slide.get("crops", []):
            used.setdefault(file, []).append(slide["number"])
    removed = prune_crops(job, set(used))

    archived = archive_sources(job, cfg) if cfg.get("archive.sources", False) else {}
    write_report_gitignore(job, cfg)

    template_path = Path(build["template"])
    spec_title = ""
    if job.spec_path.is_file():
        try:
            spec_title = json.loads(job.spec_path.read_text(encoding="utf-8")).get("title", "")
        except Exception:
            spec_title = ""
    title = spec_title or job.data.get("title", "")
    preview = job.preview_dir / "sheet.jpg"
    destination = copy_to or cfg.get("deliver.folder")
    delivered = str(deliver_copy(output, destination)) if destination else None

    manifest: dict[str, Any] = {
        "schema": SCHEMA,
        "report_id": job.report_id,
        "title": title,
        "created_at": job.data.get("created_at"),
        "finalized_at": cfg.now().isoformat(timespec="seconds"),
        "generator": {"name": "anser-report", "version": __version__},
        "format": build.get("format"),
        "template": {
            "file": _relative_to_root(cfg, template_path),
            "sha256": sha256_file(template_path) if template_path.is_file() else None,
        },
        "sources": [
            {"name": s["name"], "path": s.get("path"), "kind": s["kind"], "bytes": s["bytes"],
             "sha256": s["sha256"], "pages": s["pages"], "archived": archived.get(s["name"])}
            for s in job.data["sources"]
        ],
        # 讀入的步驟（哪個檔案的哪幾頁、每一頁校正的角度、之後的旋轉）：work/ 不進 git，
        # 之後要接著做這份報告時，`anser-report restore` 照這份紀錄由原始掃描檔重建工作區
        "ingest": job.data.get("ingest"),
        "pages": [
            {"index": p["index"], "source_name": p.get("source_name"), "source_page": p.get("source_page"),
             "width": p["width"], "height": p["height"], "dpi": p.get("dpi"),
             "rotation": p.get("rotation", 0), "deskew": p.get("deskew", 0.0),
             # 有讀數檔的報告：這一頁確認的測試項目，與工具自動判定的結果（None＝判不出來）
             **({"test": confirmed.get(p["index"]),
                 "auto": ((p.get("classify") or {}).get("result") or {}).get("test")} if workflow else {})}
            for p in job.pages
        ],
        "crops": [
            {"file": c["file"], "page": c["page"], "source_name": c.get("source_name"),
             "source_page": c.get("source_page"), "region": c.get("region"), "kind": c.get("kind"),
             "norm": c["norm"], "bbox": c["bbox"], "width": c["width"], "height": c["height"],
             # 轉正過的切圖（歪的噴印條）：角度與轉軸；norm／bbox 是轉正之後的座標
             **{key: c[key] for key in ("rotated", "pivot") if c.get(key)},
             "sha256": c["sha256"], "slides": used.get(c["file"], [])}
            for c in job.crops
        ],
        "slides": [
            {"number": s["number"], "type": s.get("type"), "layout": s.get("layout"),
             "clone": s.get("clone"), "crops": s.get("crops", [])}
            for s in build["slides"]
        ],
        "output": {
            "file": build["output"],
            "bytes": output.stat().st_size,
            "sha256": sha256_file(output),
            "slides": len(build["slides"]),
        },
        "workflow": workflow,
        "preview": job.rel(preview) if preview.is_file() else None,
        "delivered_to": delivered,
        "warnings": build.get("warnings", []),
    }
    path = job.root / MANIFEST
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    job.data["finalized"] = {"at": manifest["finalized_at"], "pruned_crops": removed}
    job.save()
    return path


def load_manifests(cfg: Config) -> list[dict[str, Any]]:
    manifests: list[dict[str, Any]] = []
    if not cfg.reports_dir.is_dir():
        return manifests
    for directory in sorted(cfg.reports_dir.iterdir()):
        path = directory / MANIFEST
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        data["_dir"] = directory.name
        manifests.append(data)
    manifests.sort(key=lambda m: m.get("report_id", ""), reverse=True)
    return manifests


def rebuild_index(cfg: Config) -> Path:
    """由各報告的 manifest 重建 reports/INDEX.md 與 reports/index.json。"""
    manifests = load_manifests(cfg)
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    entries = []
    for m in manifests:
        entries.append({
            "report_id": m.get("report_id"),
            "title": m.get("title", ""),
            "created_at": m.get("created_at"),
            "finalized_at": m.get("finalized_at"),
            "format": m.get("format"),
            "test_type": (m.get("workflow") or {}).get("test_type"),
            "sources": [s["name"] for s in m.get("sources", [])],
            "pages": len(m.get("pages", [])),
            "crops": len(m.get("crops", [])),
            "slides": m.get("output", {}).get("slides"),
            "output": f"{m['_dir']}/{m.get('output', {}).get('file', '')}",
            "manifest": f"{m['_dir']}/{MANIFEST}",
        })
    (cfg.reports_dir / "index.json").write_text(
        json.dumps({"schema": "anser-report/index@1", "reports": entries}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")

    lines = ["# 報告總索引", "",
             "> 本檔由 `anser-report finalize` 自動產生，請勿手動編輯。每份報告的完整檔案資訊在各資料夾的 `manifest.json`。",
             ""]
    if entries:
        lines += ["| 報告編號 | 測試類型 | 標題 | 完成時間 | 來源掃描檔 | 掃描頁數 | 切圖 | 投影片 | 報告檔 |",
                  "|---|---|---|---|---|---:|---:|---:|---|"]
        for e in entries:
            sources = "、".join(e["sources"]) or "—"
            finished = (e["finalized_at"] or "")[:16].replace("T", " ")
            title = (e["title"] or "—").replace("|", "\\|")
            lines.append(f"| [{e['report_id']}]({e['manifest']}) | {e['test_type'] or '—'} | {title} | {finished} | "
                         f"{sources.replace('|', chr(92) + '|')} | {e['pages']} | {e['crops']} | "
                         f"{e['slides']} | [下載]({e['output']}) |")
    else:
        lines.append("（目前還沒有完成的報告）")
    path = cfg.reports_dir / "INDEX.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def git_commit(cfg: Config, job: Job, message: str | None = None) -> str:
    """把這份報告的檔案資訊與產出提交到 git（不會 push）。回傳 commit 雜湊。"""
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(cfg.root), *args], capture_output=True, text=True)

    if run("rev-parse", "--is-inside-work-tree").returncode != 0:
        raise JobError("專案目錄不是 git 儲存庫，無法提交。")
    paths = [str(job.root.relative_to(cfg.root)), "reports/INDEX.md", "reports/index.json"]
    added = run("add", "--", *paths)
    if added.returncode != 0:
        raise JobError(f"git add 失敗：{added.stderr.strip()}")
    if run("diff", "--cached", "--quiet").returncode == 0:
        raise JobError("沒有需要提交的變更。")
    title = job.data.get("title") or ""
    text = message or f"報告：{job.report_id}" + (f" {title}" if title else "")
    committed = run("commit", "-m", text)
    if committed.returncode != 0:
        raise JobError(f"git commit 失敗：{(committed.stderr or committed.stdout).strip()}")
    return run("rev-parse", "--short", "HEAD").stdout.strip()
