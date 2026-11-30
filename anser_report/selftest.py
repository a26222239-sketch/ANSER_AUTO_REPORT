"""自我檢查：用合成掃描檔在暫存專案裡跑完整流程，確認環境與各模組可正常運作。

不會動到正式專案的 templates/ 與 reports/。
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from pptx import Presentation

from .builder import build_report
from .config import CONFIG_NAME, Config
from .ingest import ingest
from .job import Job
from .manifest import rebuild_index, write_manifest
from .pipeline import analyze_page, render_crops_sheet, render_overview
from .render import RenderError, render_pptx, slides_sheet
from .samples import write_samples
from .template import import_template


def demo_spec(job: Job) -> dict:
    """依偵測結果組一份示範規格：封面、照片頁、表格頁、自訂座標切圖頁。"""
    regions = job.regions(1)
    photos = [r for r in regions if r["kind"] == "photo"]
    drawings = [r for r in regions if r["kind"] == "drawing"]
    tables = [r for r in regions if r["type"] == "table"]
    slides: list[dict] = [
        {"layout": "Title Slide",
         "placeholders": {"title": "自我檢查報告", "subtitle": "anser-report selftest｜合成掃描檔"}},
    ]
    if photos:
        slides.append({"layout": "Picture with Caption", "placeholders": {
            "title": "現場照片（自動切圖）",
            "picture": {"page": 1, "region": photos[0]["id"]},
            "body": "由掃描頁自動偵測並切出的照片區塊。"}})
    if tables:
        slides.append({"layout": "Title and Content", "placeholders": {
            "title": "檢查結果表（自動切圖）",
            "content": {"page": 1, "region": tables[0]["id"]}}})
    if drawings:
        x0, y0, x1, y1 = drawings[0]["norm"]
        slides.append({"layout": "Title Only", "placeholders": {"title": "趨勢圖（自訂座標＋邊界貼齊）"},
                       "extras": [
                           # 故意給偏小的框，驗證貼齊會自動外擴到完整內容
                           {"image": {"page": 1, "box": [x0 + 12, y0 + 10, x1 - 12, y1 - 10]},
                            "box": {"left": "8%", "top": "24%", "width": "84%", "height": "62%"}},
                           {"text": "以千分座標指定範圍，系統自動貼齊內容邊界。",
                            "box": {"left": "8%", "top": "88%", "width": "84%", "height": "8%"},
                            "font_size": 14, "align": "center"}]})
    slides.append({"layout": "Two Content", "placeholders": {
        "title": "重點摘要",
        "content": ["機房溫溼度皆在標準範圍內", "UPS 電池建議於下一季更換", "配電盤端子已通知廠商複檢"],
        "content2": {"table": [["項目", "判定"], ["機房溫度", "合格"], ["UPS 電池", "待改善"]]}}})
    return {"title": "自我檢查報告", "slides": slides}


def run_selftest(out: Path | None = None, keep: bool = False, log=print) -> int:
    workdir = Path(out) if out else Path(tempfile.mkdtemp(prefix="anser_selftest_"))
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / CONFIG_NAME).write_text("timezone: Asia/Taipei\n", encoding="utf-8")
    cfg = Config.load(workdir)
    failures: list[str] = []

    def check(condition: bool, message: str) -> None:
        log(f"  {'✓' if condition else '✗'} {message}")
        if not condition:
            failures.append(message)

    try:
        log("1. 產生合成掃描檔")
        samples = write_samples(workdir / "inbox")
        check(samples["pdf"].is_file(), f"掃描檔：{samples['pdf'].name}")

        log("2. 匯入母片（python-pptx 內建範本）")
        template_source = workdir / "default_template.pptx"
        Presentation().save(str(template_source))
        fmt_dir = import_template(cfg, template_source, name="selftest", render=False, log=lambda _: None)
        check((fmt_dir / "format.yaml").is_file() and (fmt_dir / "CATALOG.md").is_file(), "版面目錄與格式定義")

        log("3. 讀入掃描檔、校正歪斜、偵測區塊")
        job = Job.create(cfg, title="自我檢查報告", label="selftest")
        pages = ingest(job, cfg, [samples["pdf"]], log=lambda _: None)
        for index in pages:
            analyze_page(job, cfg, index)
        job.save()
        check(len(pages) == 2, f"頁數：{len(pages)}")
        page1 = job.page(1)
        check(abs(page1.get("deskew", 0.0)) > 0.5, f"第 1 頁歪斜校正：{page1.get('deskew')}°")
        kinds = [r["kind"] for r in job.regions(1)]
        check(kinds.count("photo") == 2, f"第 1 頁照片數：{kinds.count('photo')}（應為 2）")
        check(sum(r["type"] == "table" for r in job.regions(1)) == 1, "第 1 頁表格數：1")
        check(sum(r["kind"] == "photo" for r in job.regions(2)) == 4,
              f"第 2 頁照片數：{sum(r['kind'] == 'photo' for r in job.regions(2))}（應為 4）")
        check(job.view_path(1).is_file() and render_overview(job).is_file(), "標記圖與頁面總覽")

        log("4. 依規格自動切圖並套用母片")
        spec = demo_spec(job)
        job.spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
        result = build_report(cfg, spec, job=job, log=lambda _: None)
        built = Presentation(str(result.path))
        check(len(built.slides) == len(spec["slides"]), f"投影片數：{len(built.slides)}")
        check(len(job.crops) >= 3 and all((job.root / c["file"]).is_file() for c in job.crops),
              f"切圖數：{len(job.crops)}")
        check(render_crops_sheet(job) is not None, "切圖總覽")
        for warning in result.warnings:
            log(f"    ⚠ {warning}")

        log("5. 產生預覽圖")
        try:
            pngs = render_pptx(result.path, job.work / "preview", width=1280)
            slides_sheet(pngs, job.preview_dir / "sheet.jpg", title=job.report_id)
            check(len(pngs) == len(spec["slides"]), f"預覽圖：{len(pngs)} 張")
        except RenderError as exc:
            check(False, f"預覽圖（需要 LibreOffice）：{exc}")

        log("6. 寫入檔案資訊與總索引")
        manifest = json.loads(write_manifest(job, cfg).read_text(encoding="utf-8"))
        index = rebuild_index(cfg)
        check(manifest["output"]["slides"] == len(spec["slides"]) and len(manifest["crops"]) >= 3,
              "manifest.json")
        check(job.report_id in index.read_text(encoding="utf-8"), "INDEX.md")
    except Exception as exc:  # 自我檢查要把任何例外都當成失敗回報
        failures.append(f"{type(exc).__name__}: {exc}")
        log(f"  ✗ 發生例外：{type(exc).__name__}: {exc}")
    finally:
        if failures:
            log(f"\n自我檢查失敗（{len(failures)} 項）。輸出保留在：{workdir}")
        elif keep or out:
            log(f"\n自我檢查通過。輸出：{workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)
            log("\n自我檢查通過。")
    return 1 if failures else 0
