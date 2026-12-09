"""anser-report 指令列。

典型流程::

    anser-report template import 母片.pptx --name 標準報告     # 只需做一次
    anser-report new inbox/掃描檔.pdf --title "○○報告"         # 掃描檔 → 頁面 + 標記圖
    anser-report zoom -p 1 --region F2                          # 放大檢視（讀小字、確認邊界）
    anser-report build                                          # 依 spec.json 產生 PPTX + 預覽圖
    anser-report finalize                                       # 寫入檔案資訊、更新總索引
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config, ConfigError
from .geometry import parse_box_arg
from .job import Job, JobError


def _pages_arg(job: Job, text: str | None) -> list[int]:
    from .ingest import parse_page_ranges

    wanted = parse_page_ranges(text)
    all_pages = [p["index"] for p in job.pages]
    if wanted is None:
        return all_pages
    missing = sorted(wanted - set(all_pages))
    if missing:
        raise JobError(f"沒有第 {missing[0]} 頁（本報告共 {len(all_pages)} 頁）")
    return sorted(wanted)


def _single_page(job: Job, text: str | None) -> int:
    if text is None:
        if len(job.pages) == 1:
            return 1
        raise JobError("請用 -p 指定頁碼")
    pages = _pages_arg(job, text)
    if len(pages) != 1:
        raise JobError("這個指令一次只能處理一頁")
    return pages[0]


def _print_strip(strip: dict[str, Any]) -> None:
    front = strip["front"]["norm"] if strip.get("front") else "—"
    full = strip["full"]["norm"] if strip.get("full") else "—"
    tilt = f"｜傾斜 {strip['angle']:+.1f}°（切圖時自動轉正）" if strip.get("angle") else ""
    notes = "".join(f"\n         ＊{note}" for note in strip.get("notes", []))
    if strip.get("kind") == "content":               # 圖文噴印（文字＋QR code＋條碼）：只有整條，沒有直線判定
        print(f"    {strip['id']:<4} 圖文噴印 整條 {full}{tilt}{notes}")
        return
    check = strip.get("check") or {}
    lines = f"\n         直線判定 {check['verdict']}：{check['reason']}" if check.get("verdict") else ""
    print(f"    {strip['id']:<4} 噴印條   前段 {front}｜整條 {full}{tilt}{lines}{notes}")


def _print_pages(job: Job, pages: list[int] | None = None) -> None:
    for page in job.pages:
        if pages is not None and page["index"] not in pages:
            continue
        counts = {"figure": 0, "table": 0, "text": 0}
        for region in page.get("regions", []):
            counts[region["type"]] = counts.get(region["type"], 0) + 1
        notes = []
        if page.get("rotation"):
            notes.append(f"已旋轉 {page['rotation']}°")
        if page.get("deskew"):
            notes.append(f"歪斜校正 {page['deskew']:+.2f}°")
        if page.get("text_file"):
            notes.append("有文字層")
        extra = f"（{'，'.join(notes)}）" if notes else ""
        print(f"第 {page['index']} 頁｜{page.get('source_name', '')} #{page.get('source_page', '')}｜"
              f"{page['width']}×{page['height']} @ {page.get('dpi', 0):.0f}dpi｜"
              f"圖 {counts['figure']}・表 {counts['table']}・文字區塊 {counts['text']}{extra}")
        figures = [r for r in page.get("regions", []) if r["type"] != "text"]
        for region in figures:
            print(f"    {region['id']:<4} {region['kind']:<8} 千分座標 {region['norm']}")
        for strip in page.get("strips", []):
            _print_strip(strip)
        print(f"    標記圖：{job.view_path(page['index'])}")


# ---------------------------------------------------------------- 掃描檔
def cmd_new(cfg: Config, args: argparse.Namespace) -> int:
    from .ingest import collect_inputs, ingest
    from .pipeline import analyze_page, render_overview

    inputs = collect_inputs(args.files, cfg)
    label = args.title or inputs[0].stem
    job = Job.create(cfg, title=args.title, report_id=args.id, label=label)
    print(f"報告編號：{job.report_id}")
    print(f"報告資料夾：{job.root}")
    try:
        added = ingest(job, cfg, inputs, dpi=args.dpi, pages=args.pages, password=args.password,
                       deskew=False if args.no_deskew else None, all_pages=args.all_pages)
        for index in added:
            analyze_page(job, cfg, index, debug=args.debug)
        job.save()
    except Exception:
        shutil.rmtree(job.root, ignore_errors=True)       # 建立失敗就不留下半成品
        pointer = cfg.reports_dir / ".current"
        if pointer.is_file():
            pointer.unlink()
        raise
    print()
    _print_pages(job)
    print(f"\n頁面總覽：{render_overview(job)}")
    print("下一步：檢視總覽與各頁標記圖 → 撰寫 spec.json → anser-report build")
    return 0


def cmd_add(cfg: Config, args: argparse.Namespace) -> int:
    from .ingest import ingest
    from .pipeline import analyze_page, render_overview

    job = Job.resolve(cfg, args.report)
    added = ingest(job, cfg, args.files, dpi=args.dpi, pages=args.pages, password=args.password,
                   deskew=False if args.no_deskew else None, all_pages=args.all_pages)
    for index in added:
        analyze_page(job, cfg, index)
    job.save()
    _print_pages(job, added)
    print(f"\n頁面總覽：{render_overview(job)}")
    return 0


def cmd_probe(cfg: Config, args: argparse.Namespace) -> int:
    from .probe import probe

    probe(cfg, args.path, depth=args.depth, limit=args.limit, thumbs=args.thumbs, pages=args.pages)
    return 0


def cmd_study(cfg: Config, args: argparse.Namespace) -> int:
    from .ingest import resolve_input
    from .study import study_deck

    job = None
    if not args.no_match:
        if args.report:
            job = Job.resolve(cfg, args.report)
        else:
            try:
                job = Job.resolve(cfg, None)
            except JobError:
                print("（沒有報告工作區可以對照：只拆解簡報。要找出每張圖片取自表單的哪裡，"
                      "請先用 `anser-report new <表單掃描檔>` 讀入表單，再用 -r 指定）")
    outdir = study_deck(cfg, resolve_input(args.deck, cfg), job=job, out=args.out,
                        render=not args.no_render, long_side=args.detail)
    print(f"下一步：閱讀 {outdir / 'deck.md'}，並對照 slides/ 的投影片預覽"
          + ("與 pages/ 的表單使用範圍圖" if job is not None else ""))
    return 0


def cmd_status(cfg: Config, args: argparse.Namespace) -> int:
    job = Job.resolve(cfg, args.report)
    print(f"報告編號：{job.report_id}｜標題：{job.data.get('title') or '（未設定）'}")
    print(f"報告資料夾：{job.root}")
    for source in job.data["sources"]:
        print(f"來源：{source['name']}（{source['kind']}，{source['pages']} 頁，"
              f"{source['bytes'] / 1024:.0f} KB，sha256 {source['sha256'][:12]}…）")
    print()
    _print_pages(job)
    if job.crops:
        print(f"\n切圖 {len(job.crops)} 張：")
        for crop in job.crops:
            print(f"    {crop['file']}  ← 第 {crop['page']} 頁 {crop.get('region') or crop['norm']}"
                  f"（{crop['width']}×{crop['height']}）")
    build = job.data.get("build")
    if build:
        print(f"\n已產生報告：{job.root / build['output']}（{len(build['slides'])} 張投影片，{build['built_at']}）")
    if job.data.get("finalized"):
        print(f"已寫入檔案資訊：{job.root / 'manifest.json'}（{job.data['finalized']['at']}）")
    return 0


def cmd_list(cfg: Config, args: argparse.Namespace) -> int:
    from .manifest import load_manifests

    done = {m["report_id"]: m for m in load_manifests(cfg)}
    rows = []
    if cfg.reports_dir.is_dir():
        for directory in sorted(cfg.reports_dir.iterdir(), reverse=True):
            if not directory.is_dir():
                continue
            if directory.name in done:
                m = done[directory.name]
                rows.append(f"{directory.name}｜已完成｜{m.get('title') or '—'}｜"
                            f"{m.get('output', {}).get('slides', '?')} 張投影片")
            elif (directory / "work" / "job.json").is_file():
                rows.append(f"{directory.name}｜進行中")
    print("\n".join(rows) if rows else "目前沒有任何報告。")
    return 0


def cmd_view(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import ALL_LAYERS, render_page_view

    job = Job.resolve(cfg, args.report)
    layers = tuple(args.layers.split(",")) if args.layers else ALL_LAYERS
    for index in _pages_arg(job, args.page):
        out = None
        if args.layers or args.size or args.text_labels:
            suffix = "_" + "-".join(layers) if args.layers else ""
            suffix += "_labels" if args.text_labels else ""
            suffix += f"_{args.size}" if args.size else ""
            out = job.views_dir / f"p{index:03d}{suffix}.png"
        print(render_page_view(job, cfg, index, size=args.size, layers=layers,
                               text_labels=args.text_labels, out=out))
    return 0


def cmd_overview(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import render_overview

    print(render_overview(Job.resolve(cfg, args.report)))
    return 0


def cmd_zoom(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import render_page_zoom

    job = Job.resolve(cfg, args.report)
    index = _single_page(job, args.page)
    box = parse_box_arg(args.box) if args.box else None
    if (box is None) == (args.region is None):
        raise JobError("請指定 --box x0,y0,x1,y1（千分座標）或 --region 區塊編號 其中之一")
    print(render_page_zoom(job, index, box_norm=box, region=args.region, size=args.size,
                           margin=args.margin, show_regions=not args.clean))
    return 0


def cmd_tiles(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import render_tiles

    job = Job.resolve(cfg, args.report)
    index = _single_page(job, args.page)
    try:
        rows, cols = (int(v) for v in args.grid.lower().split("x"))
    except ValueError as exc:
        raise JobError("--grid 的格式為 列x行，例如 2x2 或 3x2") from exc
    for path in render_tiles(job, index, rows=rows, cols=cols, size=args.size):
        print(path)
    return 0


def cmd_text(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import page_text

    job = Job.resolve(cfg, args.report)
    for index in _pages_arg(job, args.page):
        text = page_text(job, index)
        print(f"===== 第 {index} 頁 =====")
        print(text if text else "（這一頁沒有內嵌文字層，請以視覺辨識閱讀標記圖/放大圖）")
    return 0


def cmd_rotate(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import rotate_page

    job = Job.resolve(cfg, args.report)
    for index in _pages_arg(job, args.page):
        rotate_page(job, cfg, index, args.angle)
    job.save()
    _print_pages(job, _pages_arg(job, args.page))
    return 0


def cmd_deskew(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import deskew_page

    job = Job.resolve(cfg, args.report)
    for index in _pages_arg(job, args.page):
        angle, confidence = deskew_page(job, cfg, index)
        print(f"第 {index} 頁：估計歪斜 {angle:+.2f}°（可信度 {confidence}）")
    job.save()
    return 0


def cmd_detect(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import analyze_page

    job = Job.resolve(cfg, args.report)
    pages = _pages_arg(job, args.page)
    for index in pages:
        analyze_page(job, cfg, index, debug=args.debug)
    job.save()
    _print_pages(job, pages)
    if args.debug:
        print(f"除錯遮罩：{job.work / 'debug'}")
    return 0


def cmd_strips(cfg: Config, args: argparse.Namespace) -> int:
    from .overlay import contact_sheet
    from .strips import (PART_LABELS, detect_job_strips, normalize_part, render_line_checks, render_strips,
                         strip_image)

    job = Job.resolve(cfg, args.report)
    pages = _pages_arg(job, args.page)
    found = detect_job_strips(job, pages)
    part = normalize_part(args.part) if args.part else None
    cells: list[tuple[Any, str]] = []
    for index in pages:
        records = found.get(index, [])
        print(f"第 {index} 頁｜噴印條 {len(records)} 條")
        img = job.load_page(index) if part and records else None
        for record in records:
            _print_strip(record)
            if img is not None:
                entry = record.get(part) if part in ("front", "full") else record["parts"].get(part)
                if entry:
                    cells.append((strip_image(job, img, index, record["id"], part)[0], f"p{index} {record['id']}"))
        if records:
            print(f"    偵測結果圖：{render_strips(job, index, job.work / 'strips' / f'p{index:03d}.png')}")
            if args.lines:
                path = render_line_checks(job, index, job.work / "strips" / f"lines_p{index:03d}.png")
                if path is not None:                 # 只有圖文噴印的頁沒有直線區
                    print(f"    直線區放大圖：{path}")
    if part and cells:
        sheet = job.work / "strips" / f"sheet_{part}.png"
        contact_sheet(cells, thumb=520).save(sheet)
        print(f"「{PART_LABELS[part]}」總覽（依頁、依編號排列，方便比對切圖範圍是否一致）：{sheet}")
    kinds = {record.get("kind", "nozzle") for index in pages for record in found.get(index, [])}
    print("規格寫法：{\"page\": 2, \"strip\": 3, \"part\": \"front\"}（front=前段、full=整條）")
    if "content" in kinds:
        print("圖文噴印（文字＋QR code＋條碼，例如 Working Frequency 的圖形）只有整條："
              "{\"page\": 10, \"strip\": 3, \"part\": \"full\"}；範圍不含旁邊的手寫字。")
    if "nozzle" in kinds:
        print("直線判定只在紙本沒有圈選 OK／NG 時使用（有紀錄以紀錄為準）；「?」表示掃描圖上分不出來，"
              "請加 --lines 輸出直線區放大圖來確認，仍無法確定就請使用者判定。")
    return 0


def cmd_crop(cfg: Config, args: argparse.Namespace) -> int:
    from .crop import make_crop
    from .pipeline import render_crops_sheet

    job = Job.resolve(cfg, args.report)
    index = _single_page(job, args.page)
    box = parse_box_arg(args.box) if args.box else None
    snap = True if args.snap else False if args.no_snap else None
    targets: list[dict[str, Any]] = []
    if args.region:
        targets = [{"region": r.strip()} for r in args.region.split(",") if r.strip()]
    if box is not None:
        targets.append({"box_norm": box})
    if args.strip:
        targets += [{"strip": t.strip(), "part": args.part} for t in args.strip.split(",") if t.strip()]
    if not targets:
        raise JobError("請指定 --region（可用逗號列出多個）、--box x0,y0,x1,y1 或 --strip（噴印條編號）")
    cache: dict[int, Any] = {}
    for target in targets:
        record = make_crop(job, cfg, index, name=args.name if len(targets) == 1 else None,
                           snap=snap, pad=args.pad, enhance=args.enhance, cache=cache, **target)
        print(f"{job.root / record['file']}｜{record['width']}×{record['height']}｜千分座標 {record['norm']}")
    job.save()
    sheet = render_crops_sheet(job)
    if sheet:
        print(f"切圖總覽：{sheet}")
    return 0


def cmd_crops(cfg: Config, args: argparse.Namespace) -> int:
    from .pipeline import render_crops_sheet

    job = Job.resolve(cfg, args.report)
    if not job.crops:
        print("目前沒有切圖。")
        return 0
    for crop in job.crops:
        print(f"{crop['file']}｜第 {crop['page']} 頁 {crop.get('region') or ''}｜"
              f"{crop['width']}×{crop['height']}｜千分座標 {crop['norm']}")
    print(f"切圖總覽：{render_crops_sheet(job)}")
    return 0


# ---------------------------------------------------------------- 母片
def cmd_template(cfg: Config, args: argparse.Namespace) -> int:
    from .template import Format, import_template, list_formats

    if args.action == "import":
        if not args.file:
            raise JobError("請提供母片檔路徑：anser-report template import <檔案> [--name 名稱]")
        directory = import_template(cfg, args.file, name=args.name, render=not args.no_render)
        formats = list_formats(cfg)
        print(f"\n報告格式資料夾：{directory}")
        print(f"版面目錄：{directory / 'CATALOG.md'}")
        if len(formats) == 1 and not cfg.get("default_format"):
            print("（目前只有這一個報告格式，會自動作為預設；之後若有多個，請在 anser.yaml 設定 default_format）")
        return 0
    if args.action == "list":
        formats = list_formats(cfg)
        default = cfg.get("default_format")
        print("\n".join(f"{name}{'（預設）' if name == default else ''}" for name in formats)
              if formats else "尚未匯入任何母片。")
        return 0
    fmt = Format.load(cfg, args.name)
    print(f"報告格式：{fmt.name}｜母片：{fmt.template_path}")
    if fmt.data.get("description"):
        print(f"說明：{fmt.data['description']}")
    for key, definition in fmt.slide_types.items():
        fields = definition.get("fields") or {}
        described = "、".join(
            f"{name}{'*' if (opts or {}).get('required') else ''}"
            f"{'(圖)' if (opts or {}).get('kind') == 'image' else '(表)' if (opts or {}).get('kind') == 'table' else ''}"
            for name, opts in fields.items()) or "（無欄位）"
        note = f"｜{definition['description']}" if definition.get("description") else ""
        print(f"  {key}｜版面「{definition.get('layout')}」｜欄位：{described}{note}")
    for rule in fmt.data.get("rules") or []:
        print(f"  規則：{rule}")
    return 0


# ---------------------------------------------------------------- 報告
def _render_preview(job: Job, pptx: Path) -> tuple[list[Path], Path | None]:
    from .render import render_pptx, slides_sheet

    pngs = render_pptx(pptx, job.work / "preview", width=1600)
    sheet = slides_sheet(pngs, job.preview_dir / "sheet.jpg",
                         title=f"{job.report_id}: {len(pngs)} slide(s)") if pngs else None
    return pngs, sheet


def cmd_build(cfg: Config, args: argparse.Namespace) -> int:
    from .builder import build_report, load_spec
    from .pipeline import render_crops_sheet
    from .render import RenderError

    job = Job.resolve(cfg, args.report)
    spec_path = Path(args.spec) if args.spec else job.spec_path
    spec = load_spec(spec_path)
    if spec.get("title"):
        job.data["title"] = str(spec["title"])
    result = build_report(cfg, spec, job=job, format_name=args.format, template=args.template,
                          out=args.out)
    print(f"已產生報告：{result.path}（{len(result.slides)} 張投影片）")
    print(f"母片：{result.template}" + (f"｜報告格式：{result.format}" if result.format else ""))
    for warning in result.warnings:
        print(f"⚠ {warning}")
    sheet = render_crops_sheet(job)
    if sheet:
        print(f"切圖總覽：{sheet}")
    want_preview = cfg.get("build.preview", True) and not args.no_preview
    if want_preview:
        try:
            pngs, slides = _render_preview(job, result.path)
            print(f"投影片預覽：{job.work / 'preview'}/slide-01.png … slide-{len(pngs):02d}.png")
            if slides:
                print(f"預覽總表：{slides}")
        except RenderError as exc:
            print(f"⚠ 無法產生預覽圖：{exc}")
    print("下一步：檢視切圖總覽與投影片預覽，確認無誤後執行 anser-report finalize")
    return 0


def cmd_preview(cfg: Config, args: argparse.Namespace) -> int:
    from .render import render_pptx, slides_sheet

    if args.pptx:
        source = Path(args.pptx)
        outdir = Path(args.out) if args.out else source.parent / (source.stem + "_preview")
        pngs = render_pptx(source, outdir, width=args.width)
        for path in pngs:
            print(path)
        if pngs:
            print(f"預覽總表：{slides_sheet(pngs, outdir / 'sheet.jpg', title=source.name)}")
        return 0
    job = Job.resolve(cfg, args.report)
    build = job.data.get("build")
    if not build:
        raise JobError("這份報告還沒有產生 PPTX，請先執行 `anser-report build`。")
    pngs, sheet = _render_preview(job, job.root / build["output"])
    for path in pngs:
        print(path)
    print(f"預覽總表：{sheet}")
    return 0


def cmd_finalize(cfg: Config, args: argparse.Namespace) -> int:
    from .manifest import git_commit, rebuild_index, write_manifest

    job = Job.resolve(cfg, args.report)
    manifest = write_manifest(job, cfg, copy_to=args.copy_to)
    index = rebuild_index(cfg)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    print(f"檔案資訊：{manifest}")
    print(f"  來源 {len(data['sources'])} 檔・掃描頁 {len(data['pages'])}・切圖 {len(data['crops'])}・"
          f"投影片 {data['output']['slides']}・報告檔 {data['output']['bytes'] / 1024:.0f} KB")
    pruned = job.data.get("finalized", {}).get("pruned_crops") or []
    if pruned:
        print(f"  已清除 {len(pruned)} 張未使用的切圖")
    if data.get("delivered_to"):
        print(f"  已複製報告到：{data['delivered_to']}")
    print(f"總索引：{index}")
    if args.commit:
        print(f"已提交：{git_commit(cfg, job, args.message)}（尚未 push）")
    else:
        print("下一步：git add reports/ && git commit && git push（或加上 --commit 由本指令提交）")
    return 0


def cmd_index(cfg: Config, args: argparse.Namespace) -> int:
    from .manifest import rebuild_index

    print(rebuild_index(cfg))
    return 0


# ---------------------------------------------------------------- 環境
def cmd_doctor(cfg: Config, args: argparse.Namespace) -> int:
    import importlib

    from .overlay import _CJK_FONT_CANDIDATES
    from .render import find_soffice
    from .template import list_formats

    ok = True
    print(f"anser-report {__version__}｜專案根目錄：{cfg.root}")
    from importlib import metadata

    for module, label, dist in (("cv2", "OpenCV", "opencv-python-headless"), ("pypdfium2", "pypdfium2", "pypdfium2"),
                                ("pptx", "python-pptx", "python-pptx"), ("PIL", "Pillow", "pillow"),
                                ("numpy", "NumPy", "numpy"), ("yaml", "PyYAML", "pyyaml")):
        try:
            mod = importlib.import_module(module)
            try:
                version = metadata.version(dist)
            except metadata.PackageNotFoundError:
                version = str(getattr(mod, "__version__", ""))
            print(f"  ✓ {label} {version}")
        except Exception as exc:
            ok = False
            print(f"  ✗ {label}：{exc}")
    soffice = find_soffice()
    print(f"  {'✓' if soffice else '✗'} LibreOffice：{soffice or '找不到（無法產生預覽圖、無法讀 .ppt/.doc）'}")
    cjk = next((c for c in _CJK_FONT_CANDIDATES if Path(c).is_file()), None)
    print(f"  {'✓' if cjk else '⚠'} 中文字型：{cjk or '找不到（預覽圖的中文可能顯示為方框，不影響產出的 PPTX）'}")
    from .ingest import is_reachable, source_roots

    for root in source_roots(cfg):
        reachable = is_reachable(root)
        print(f"  {'✓' if reachable else '⚠'} 來源資料夾：{root}"
              + ("" if reachable else "\n      這台電腦目前讀不到（需在能開啟它的電腦上執行）"))
    formats = list_formats(cfg)
    print(f"  {'✓' if formats else '⚠'} 報告格式：{'、'.join(formats) if formats else '尚未匯入母片'}"
          + (f"（預設：{cfg.get('default_format')}）" if cfg.get("default_format") else ""))
    return 0 if ok and soffice else 1


def cmd_selftest(cfg: Config, args: argparse.Namespace) -> int:
    from .selftest import run_selftest

    return run_selftest(Path(args.out) if args.out else None, keep=args.keep)


# ---------------------------------------------------------------- 參數
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anser-report",
        description="ANSER 自動報告機器人：掃描檔 → 視覺辨識 → 自動切圖 → 套用母片產生報告 → 檔案資訊",
    )
    parser.add_argument("--version", action="version", version=f"anser-report {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<指令>")

    def add(name: str, func: Any, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.set_defaults(func=func)
        return p

    def report_opt(p: argparse.ArgumentParser) -> None:
        p.add_argument("-r", "--report", help="報告編號或資料夾（預設：最近使用的報告）")

    def ingest_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("files", nargs="+", help="掃描檔或資料夾（PDF、TIFF、JPG、PNG…）")
        p.add_argument("--dpi", help="PDF 轉影像的解析度（預設 auto：依掃描檔原始解析度）")
        p.add_argument("--pages", help="只處理來源檔的部分頁，例如 1-3,7")
        p.add_argument("--password", help="PDF 密碼")
        p.add_argument("--no-deskew", action="store_true", help="不自動校正歪斜")
        p.add_argument("--all-pages", action="store_true",
                       help="頁數超過上限（anser.yaml 的 ingest.max_pages）時仍全部處理")

    p = add("new", cmd_new, "建立新報告：讀入掃描檔、偵測區塊、產生標記圖")
    ingest_opts(p)
    p.add_argument("--title", help="報告標題")
    p.add_argument("--id", help="自訂報告編號（預設：日期-流水號_標題）")
    p.add_argument("--debug", action="store_true", help="輸出區塊偵測的除錯遮罩")

    p = add("add", cmd_add, "在目前的報告追加掃描檔")
    ingest_opts(p)
    report_opt(p)

    p = add("probe", cmd_probe, "探查來源資料夾或大檔案：清單、頁數、尺寸、縮圖（不讀入、不轉檔）")
    p.add_argument("path", nargs="?", help="檔案或資料夾（省略時為 anser.yaml 的 source_root，可有多個；"
                                           "相對路徑找不到時會依序到各個來源資料夾底下找）")
    p.add_argument("--depth", type=int, default=2, help="資料夾往下列幾層（預設 2）")
    p.add_argument("--limit", type=int, default=60, help="每個資料夾最多列出幾個檔案（預設 60）")
    p.add_argument("--thumbs", action="store_true", help="產生低解析度縮圖總覽（PDF 各頁、多頁 TIFF、或資料夾內的影像）")
    p.add_argument("--pages", help="搭配 --thumbs：只看部分頁（或資料夾內第幾張），例如 1-60")

    p = add("study", cmd_study, "對照分析：拆解一份做好的簡報（文字、表格、圖片），並找出每張圖片取自表單掃描檔的哪個位置")
    p.add_argument("deck", help="做好的簡報檔（.pptx）")
    report_opt(p)
    p.add_argument("--no-match", action="store_true", help="只拆解簡報，不比對圖片來源")
    p.add_argument("--no-render", action="store_true", help="不產生投影片預覽圖")
    p.add_argument("--detail", type=int, default=2400,
                   help="比對時掃描頁的長邊像素（預設 2400；圖片很小、找不到來源時可調高，例如 3600）")
    p.add_argument("--out", help="輸出資料夾（預設：inbox/_study/<簡報名稱>/）")

    p = add("status", cmd_status, "顯示報告的頁面、候選區塊、切圖與進度")
    report_opt(p)
    add("list", cmd_list, "列出所有報告")

    p = add("view", cmd_view, "重新產生標記圖（可調整大小與顯示的圖層）")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼（可用 1-3,5；預設全部）")
    p.add_argument("--size", type=int, help="長邊像素（預設 1600）")
    p.add_argument("--layers", help="要顯示的圖層，逗號分隔：figure,table,text")
    p.add_argument("--text-labels", action="store_true", help="文字區塊也標上編號 (B1、B2…)")

    p = add("overview", cmd_overview, "產生所有頁面的縮圖總覽")
    report_opt(p)

    p = add("zoom", cmd_zoom, "放大檢視頁面的一部分（尺規為整頁千分座標）")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼")
    p.add_argument("--box", help="千分座標 x0,y0,x1,y1")
    p.add_argument("--region", help="區塊編號，例如 F2")
    p.add_argument("--size", type=int, default=1500, help="長邊像素（預設 1500）")
    p.add_argument("--margin", type=float, default=0.06, help="四周多帶一點範圍（比例，預設 0.06）")
    p.add_argument("--clean", action="store_true", help="不畫候選區塊框")

    p = add("tiles", cmd_tiles, "把整頁切成數塊放大圖，用來完整閱讀小字")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼")
    p.add_argument("--grid", default="2x2", help="列x行（預設 2x2）")
    p.add_argument("--size", type=int, default=1500)

    p = add("text", cmd_text, "印出 PDF 內嵌的文字層（若有）")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼（預設全部）")

    p = add("rotate", cmd_rotate, "旋轉頁面（順時針為正；90 的倍數為無損）並重新偵測區塊")
    report_opt(p)
    p.add_argument("-p", "--page", required=True, help="頁碼（可用 1-3,5）")
    p.add_argument("--angle", type=float, required=True, help="角度，例如 90、180、-90、1.5")

    p = add("deskew", cmd_deskew, "重新估計並校正歪斜")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼（預設全部）")

    p = add("detect", cmd_detect, "重新偵測候選區塊")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼（預設全部）")
    p.add_argument("--debug", action="store_true", help="輸出除錯遮罩")

    p = add("crop", cmd_crop, "切圖（通常不必手動執行：build 會依 spec 自動切圖）")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼")
    p.add_argument("--region", help="區塊編號（可逗號列出多個）；page=整頁、content=去除頁邊")
    p.add_argument("--box", help="千分座標 x0,y0,x1,y1")
    p.add_argument("--strip", help="噴印條編號（可逗號列出多個，例如 1,2 或 S3）；先執行 strips 看編號")
    p.add_argument("--part", default="full",
                   help="噴印條要取哪一段：full=整條（預設）、front=前段（不含噴嘴編號格線）、"
                        "lines／solid／hatch／grid=單獨一段")
    p.add_argument("--name", help="輸出檔名（不含副檔名）")
    p.add_argument("--snap", action="store_true", help="強制貼齊內容邊界")
    p.add_argument("--no-snap", action="store_true", help="不貼齊，完全依指定座標")
    p.add_argument("--pad", type=float, help="貼齊後的留白（佔頁面長邊比例）")
    p.add_argument("--enhance", choices=["none", "auto", "whiten"],
                   help="auto = 紙張接近白色時把底色拉白（預設）；whiten = 一律拉白；none = 保留原貌")

    p = add("strips", cmd_strips, "找出各頁的噴印條（測試圖形）並分段：直線區／實心區塊／橫線區／噴嘴編號格線")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼，例如 1-3,5（預設全部）")
    p.add_argument("--part", help="另外輸出某一段的總覽圖：front=前段、full=整條、lines／solid／hatch／grid")
    p.add_argument("--lines", action="store_true",
                   help="另外輸出每頁的直線區放大圖（標上直線判定），用來確認第 1 條直線有沒有缺失或斷線")

    p = add("crops", cmd_crops, "列出目前的切圖並產生切圖總覽")
    report_opt(p)

    p = add("template", cmd_template, "母片管理：import 匯入、list 列出、show 顯示格式定義")
    p.add_argument("action", choices=["import", "list", "show"])
    p.add_argument("file", nargs="?", help="母片檔（import 時）")
    p.add_argument("--name", help="報告格式名稱")
    p.add_argument("--no-render", action="store_true", help="不產生預覽圖")

    p = add("build", cmd_build, "依報告規格產生 PPTX（會自動切圖並輸出預覽）")
    report_opt(p)
    p.add_argument("spec", nargs="?", help="規格檔（預設：報告資料夾的 spec.json）")
    p.add_argument("--format", help="報告格式名稱（預設：anser.yaml 的 default_format）")
    p.add_argument("--template", help="直接指定母片檔")
    p.add_argument("--out", help="輸出檔路徑（預設：報告資料夾/<報告編號>.pptx）")
    p.add_argument("--no-preview", action="store_true", help="不產生預覽圖")

    p = add("preview", cmd_preview, "把 PPTX 轉成預覽圖")
    report_opt(p)
    p.add_argument("pptx", nargs="?", help="任意 PPTX 檔（省略則為目前報告的產出）")
    p.add_argument("--out", help="輸出資料夾")
    p.add_argument("--width", type=int, default=1600)

    p = add("finalize", cmd_finalize, "寫入檔案資訊 (manifest.json) 並更新報告總索引")
    report_opt(p)
    p.add_argument("--copy-to", help="另外複製一份 PPTX 到這個資料夾（預設：anser.yaml 的 deliver.folder）")
    p.add_argument("--commit", action="store_true", help="同時提交到 git（不會 push）")
    p.add_argument("-m", "--message", help="提交訊息")

    add("index", cmd_index, "由各報告的 manifest 重建總索引")
    add("doctor", cmd_doctor, "檢查執行環境（套件、LibreOffice、字型、母片）")

    p = add("selftest", cmd_selftest, "以合成掃描檔跑完整流程，確認環境可正常運作")
    p.add_argument("--out", help="輸出資料夾（預設：暫存資料夾）")
    p.add_argument("--keep", action="store_true", help="保留輸出")
    return parser


def _utf8_output() -> None:
    """輸出一律用 UTF-8。Windows 上被擷取的輸出預設是 cp950，遇到 ✓、⚠ 等符號會直接出錯。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        cfg = Config.load()
        return int(args.func(cfg, args) or 0)
    except (JobError, ConfigError) as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    except Exception as exc:  # 非預期錯誤：印出類型方便回報
        from .render import RenderError

        if isinstance(exc, RenderError):
            print(f"錯誤：{exc}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(main())
