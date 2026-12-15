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
SOURCES_DIR = "原始檔案"                   # 封存原始掃描檔的資料夾（專案根目錄底下，一個產品一個子資料夾）
UNSORTED = "未分類"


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


def sources_dir(cfg: Config) -> Path:
    """封存原始掃描檔的資料夾（``archive.sources_dir``，預設「原始檔案」）。"""
    return cfg.root / str(cfg.get("archive.sources_dir", SOURCES_DIR) or SOURCES_DIR)


def product_name(job: Job) -> str:
    """這份報告是哪個產品的：讀數檔的 ``product``（產品名稱）；沒有寫就是 ``ink``（墨水名稱）。
    原始掃描檔依它分類——一樣的產品放一類。

    沒有讀數檔（不是測試表單的文件）時歸在「未分類」。名稱裡不能當資料夾名稱的字元換成底線。
    """
    from . import flow
    from .readings import ReadingsError, load_readings

    name = ""
    if flow.has_readings(job):
        try:
            readings = load_readings(flow.readings_path(job))
            name = str(readings.get("product") or readings.get("ink") or "")
        except ReadingsError:
            name = ""
    name = "".join("_" if ch in '\\/:*?"<>|' or ord(ch) < 32 else ch for ch in name).strip(" .")
    return name or UNSORTED


def archive_sources(job: Job, cfg: Config) -> dict[str, str]:
    """把原始掃描檔複製到「原始檔案/<產品>/」，回傳 {來源檔名: 相對於專案根目錄的路徑}。

    使用者 2026-12-15：原始掃描檔放進 git，依產品分類（一樣的產品放一類），歸納成原始檔案。
    同一個產品已經有同名、內容不同的檔案時停下來（不覆蓋別的掃描檔）。
    """
    archived: dict[str, str] = {}
    target_dir = sources_dir(cfg) / product_name(job)
    for source in job.data["sources"]:
        target = target_dir / source["name"]
        if target.is_file():
            if sha256_file(target) != source["sha256"]:
                raise JobError(f"{_relative_to_root(cfg, target)} 已經有一份同名但內容不同的掃描檔："
                               "先確認是不是重掃的（重掃的請換個檔名再讀入），不要覆蓋。")
        else:
            original = Path(source["path"])
            if not original.is_absolute():
                original = cfg.root / original
            if not original.is_file() or sha256_file(original) != source["sha256"]:
                continue                                  # 讀入時的檔案已經不在（或換過）：這一個沒有封存
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
        archived[source["name"]] = _relative_to_root(cfg, target)
    _drop_moved_sources(job, cfg, archived)
    return archived


def _drop_moved_sources(job: Job, cfg: Config, archived: dict[str, str]) -> None:
    """產品名稱改了（例如追加資料的工作單填了產品名稱）：掃描檔歸到新的產品資料夾之後，把舊資料夾裡的那一份拿掉
    ——一樣的產品放一類，不留兩份。別份報告還在用的、內容不一樣的都不動。"""
    path = job.root / "manifest.json"
    if not path.is_file():
        return
    try:
        before = {s.get("name"): s for s in json.loads(path.read_text(encoding="utf-8")).get("sources", [])}
    except (OSError, json.JSONDecodeError):
        return
    others = {s.get("archived") for m in load_manifests(cfg) if m.get("_dir") != job.root.name
              for s in m.get("sources", [])}
    for name, now in archived.items():
        old = (before.get(name) or {}).get("archived")
        if not old or old == now or old in others:
            continue
        stale = cfg.root / old
        if stale.is_file() and sha256_file(stale) == before[name].get("sha256") and sha256_file(cfg.root / now) == before[name].get("sha256"):
            stale.unlink()
            try:
                stale.parent.rmdir()                      # 那個產品沒有別的檔案了：資料夾一起拿掉
            except OSError:
                pass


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
        "product": product_name(job),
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
             "sha256": s["sha256"], "pages": s["pages"], "archived": archived.get(s["name"]),
             **({"item": s["item"]} if s.get("item") else {})}        # 使用者上傳時指定的測試項目（有指定才記）
            for s in job.data["sources"]
        ],
        # 讀入的步驟（哪個檔案的哪幾頁、每一頁校正的角度、之後的旋轉）：work/ 不進 git，
        # 之後要接著做這份報告時，`anser-report restore` 照這份紀錄由原始掃描檔重建工作區
        "ingest": job.data.get("ingest"),
        # 互動介面的工作單（有才記）：哪一張工作單讀入了哪些檔案、使用者填的名稱與備註
        **({"orders": job.data["orders"]} if job.data.get("orders") else {}),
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
    rebuild_sources_index(cfg, manifests)
    return path


def rebuild_sources_index(cfg: Config, manifests: list[dict[str, Any]] | None = None) -> Path | None:
    """由各報告的 manifest 重建「原始檔案/README.md」：每個產品有哪些原始掃描檔、各是什麼測試、用在哪一份報告。

    沒有任何封存的掃描檔時不寫（回傳 None）。
    """
    from .classify import page_ranges, test_name

    manifests = load_manifests(cfg) if manifests is None else manifests
    folder = sources_dir(cfg)
    products: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for m in sorted(manifests, key=lambda m: m.get("report_id", "")):
        for source in m.get("sources", []):
            if source.get("archived"):
                products.setdefault(Path(source["archived"]).parent.name, []).append((m, source))
    if not products:
        return None
    lines = ["# 原始檔案", "",
             "> 本檔由 `anser-report finalize` 自動產生，請勿手動編輯。",
             "> 這裡是各份報告的原始掃描檔，**依產品分類**（一樣的產品放一類）。每個檔案的每一頁是什麼測試、",
             "> 切了哪些圖、用在哪幾張投影片，記在報告的 `manifest.json`。檔案不要改名、不要重新存檔"
             "（報告用 SHA-256 核對是不是同一份）。", ""]
    for product in sorted(products):
        items = products[product]
        reports: dict[str, dict[str, Any]] = {m["report_id"]: m for m, _ in items}
        kinds = "、".join(sorted({(m.get("workflow") or {}).get("test_type") or "" for m in reports.values()} - {""}))
        size = sum(source["bytes"] for _, source in items) / 1e6
        lines += [f"## {product}" + (f"（{kinds}）" if kinds else ""), "",
                  f"{len(items)} 個檔案，共 {size:.1f} MB。報告："
                  + "、".join(f"[{rid}](<../{cfg.reports_dir.name}/{m['_dir']}/{m.get('output', {}).get('file', '')}>)"
                              f"（{m.get('title') or '—'}）" for rid, m in reports.items()), "",
                  "| 檔案 | 頁數 | 內容（測試項目） | 報告裡的頁碼 | 大小 | SHA-256（前 12 碼） |",
                  "|---|---:|---|---|---:|---|"]
        for m, source in items:
            pages = [p for p in m.get("pages", []) if p.get("source_name") == source["name"]]
            tests: list[str] = []
            for page in pages:
                label = test_name(page["test"]).split("（")[0] if page.get("test") else ""
                if label and label not in tests:
                    tests.append(label)
            used = page_ranges([p["index"] for p in pages]) if pages else "—"
            note = "" if len(pages) == source.get("pages") else f"（只讀入 {len(pages)} 頁）"
            # 連結用 <…> 包起來：產品名稱有空白（Sigma plus）也連得到
            lines.append(f"| [{source['name']}](<{product}/{source['name']}>) | {source.get('pages') or len(pages)}{note} | "
                         f"{'、'.join(tests) or '—'} | {m['report_id'].split('_')[0]} 第 {used} 頁 | "
                         f"{source['bytes'] / 1e6:.1f} MB | `{source['sha256'][:12]}` |")
        lines.append("")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "README.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def git_commit(cfg: Config, job: Job, message: str | None = None) -> str:
    """把這份報告的檔案資訊與產出提交到 git（不會 push）。回傳 commit 雜湊。"""
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(cfg.root), *args], capture_output=True, text=True)

    if run("rev-parse", "--is-inside-work-tree").returncode != 0:
        raise JobError("專案目錄不是 git 儲存庫，無法提交。")
    paths = [str(job.root.relative_to(cfg.root)), "reports/INDEX.md", "reports/index.json"]
    if sources_dir(cfg).is_dir():                         # 封存的原始掃描檔（原始檔案/<產品>/）與它的索引
        paths.append(str(sources_dir(cfg).relative_to(cfg.root)))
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
