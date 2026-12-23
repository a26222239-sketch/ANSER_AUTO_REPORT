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
    if strip.get("kind") == "count":                 # 計數噴印（連續噴印的取樣圖形）：只有整條，號碼是工具讀的
        from .counts import describe

        print(f"    {strip['id']:<4} {describe(strip)}")
        return
    if strip.get("kind") == "wipe":                  # 擦拭圖形（乾燥時間的圖形）：只有整條，方向是工具判斷的
        from .wipes import describe as describe_wipe

        print(f"    {strip['id']:<4} {describe_wipe(strip)} 整條 {full}{notes}")
        return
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

    from . import testtypes

    test_type = testtypes.get(args.type) if args.type else None      # 還沒有定義的類型：建立報告之前就擋下來
    inputs = collect_inputs(args.files, cfg)
    label = args.title or inputs[0].stem
    job = Job.create(cfg, title=args.title, report_id=args.id, label=label)
    if test_type:
        job.data["test_type"] = test_type.name
    print(f"報告編號：{job.report_id}")
    print(f"報告資料夾：{job.root}")
    print(f"測試類型：{test_type.name if test_type else '（還沒有指定）'}")
    _print_type_notes(test_type)
    try:
        item = testtypes.item_key(args.item, test_type) if args.item else None
        added = ingest(job, cfg, inputs, dpi=args.dpi, pages=args.pages, password=args.password,
                       deskew=False if args.no_deskew else None, all_pages=args.all_pages)
        _declare_item(job, 0, item)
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
    if test_type:
        print("下一步：檢視總覽（方向不對就 rotate）→ anser-report flow 會顯示工作流的下一步")
    else:
        print("下一步：測試報告先指定測試類型——anser-report types --set <類型>（anser-report types 列出已定義的類型；"
              "使用者沒有說是哪一種墨匣的測試時先問）→ anser-report flow。\n"
              "　　　　不是測試表單的文件：檢視總覽與各頁標記圖 → 撰寫 spec.json → anser-report build")
    return 0


def _declare_item(job: Job, first: int, item: str | None) -> None:
    """記下這次讀入的檔案是使用者指定的哪個測試項目（``--item``）；沒有指定就不記（不拆分：靠判定）。"""
    if not item:
        return
    for source in job.data["sources"][first:]:
        source["item"] = item
    print(f"使用者指定的測試項目：{item}（這次讀入的頁照這個項目做；判定只用來核對有沒有放錯）")


def cmd_add(cfg: Config, args: argparse.Namespace) -> int:
    from .ingest import ingest
    from .pipeline import analyze_page, render_overview

    from . import testtypes

    job = Job.resolve(cfg, args.report)
    name = job.data.get("test_type")
    item = testtypes.item_key(args.item, testtypes.get(name) if name else None) if args.item else None
    before = len(job.data["sources"])
    added = ingest(job, cfg, args.files, dpi=args.dpi, pages=args.pages, password=args.password,
                   deskew=False if args.no_deskew else None, all_pages=args.all_pages)
    _declare_item(job, before, item)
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
    print(f"測試類型：{job.data.get('test_type') or '（還沒有指定）'}")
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
                rows.append(f"{directory.name}｜已完成｜{(m.get('workflow') or {}).get('test_type') or '—'}｜"
                            f"{m.get('title') or '—'}｜{m.get('output', {}).get('slides', '?')} 張投影片")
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
    from .counts import render_counts_sheet
    from .overlay import contact_sheet
    from .strips import (PART_LABELS, detect_job_strips, normalize_part, render_line_checks, render_strips,
                         strip_image)

    job = Job.resolve(cfg, args.report)
    pages = _pages_arg(job, args.page)
    found = detect_job_strips(job, pages)
    part = normalize_part(args.part) if args.part else None
    cells: list[tuple[Any, str]] = []
    count_pages: list[int] = []
    for index in pages:
        records = found.get(index, [])
        counting = bool(records) and records[0].get("kind") == "count"
        wiping = bool(records) and records[0].get("kind") == "wipe"
        name = "計數噴印" if counting else "擦拭圖形" if wiping else "噴印條"
        print(f"第 {index} 頁｜{name} {len(records)} {'個' if counting or wiping else '條'}")
        img = job.load_page(index) if records and (part or counting) else None
        for record in records:
            _print_strip(record)
            if img is not None and part:
                entry = record.get(part) if part in ("front", "full") else record["parts"].get(part)
                if entry:
                    cells.append((strip_image(job, img, index, record["id"], part)[0], f"p{index} {record['id']}"))
        if records:
            print(f"    偵測結果圖：{render_strips(job, index, job.work / 'strips' / f'p{index:03d}.png')}")
        if counting:
            count_pages.append(index)
            other = job.page(index).get("count_other") or {}
            skipped = [f"{name} {other[key]} 處" for key, name in
                       (("stacked", "疊在一起"), ("bar", "擠成黑塊"), ("smear", "拖成灰影"),
                        ("broken", "字數不對（字黏在一起或缺字）")) if other.get(key)]
            if skipped:
                print(f"    沒有列入的墨塊：{'、'.join(skipped)}（需要其中的號碼時，用千分座標 box 手動切）")
            sheet = render_counts_sheet(img, records, index, job.work / "strips" / f"counts_p{index:03d}.png")
            print(f"    轉正後的總覽（逐一核對號碼用）：{sheet}")
        elif records and args.lines:
            path = render_line_checks(job, index, job.work / "strips" / f"lines_p{index:03d}.png")
            if path is not None:                     # 只有圖文噴印的頁沒有直線區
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
    if count_pages:
        numbers = sorted(int(record["number"]) for index in count_pages for record in found[index]
                         if record.get("number") and record.get("sure"))
        span = f"；工具有把握的號碼範圍 {numbers[0]:08d}–{numbers[-1]:08d}" if numbers else ""
        print(f"計數噴印（連續噴印的取樣圖形）只有整條：{{\"page\": {count_pages[0]}, \"strip\": 1, \"part\": \"full\"}}；"
              f"倒著印的會自動轉 180°{span}。")
        if any(record.get("text") == "large" for index in count_pages for record in found[index]):
            print("大字（單行、一個字就是整個噴印高度）：鏡像印的會自動翻正（上下鏡像、左右鏡像）；「殘缺」＝只印出噴印高度的"
                  "一部分（墨水用完或噴嘴不出墨），方框補到完整的噴印高度，號碼要放大目視。"
                  "方向判反時規格加 \"flip\": true（轉 180°）、\"mirror\": true（上下翻面）。")
        print("號碼是工具用數字樣板讀的，只是輔助：帶「？」的沒有把握或讀不出來，其餘的也要看總覽圖逐一核對。"
              "核對後用 `anser-report pick` 依取樣規則挑圖。")
    return 0


def _no_print(text: str) -> int:
    raise JobError(f"--neat／--defect／--no-defect 指定的圖形 {text} 沒有號碼（先用 --set 補上號碼，或確認頁碼與編號）")


def _count_key(text: str) -> tuple[int, str]:
    """把「22:S9」「p22:9」這類寫法換成 (頁碼, 編號)。"""
    page, _, strip = text.strip().partition(":")
    page, strip = page.strip().lower().lstrip("p"), strip.strip().upper().lstrip("S")
    if not page.isdigit() or not strip.isdigit():
        raise JobError(f"圖形要寫成「頁碼:編號」，例如 22:S9（收到 {text!r}）")
    return int(page), f"S{int(strip)}"


PICK_SIZES = {"small": (8, 16), "large": (6, 12)}       # 連續噴印：每張投影片幾個、一個條件最多幾個（使用者 2026-12-10）


def cmd_pick(cfg: Config, args: argparse.Namespace) -> int:
    """連續噴印：依使用者的取樣規則，從計數噴印裡挑出要放進報告的圖形。"""
    from .counts import (BEFORE_WINDOW, EDGE_WINDOW, LEANS, SAME_WIPE, SHAPES, SLANTED, STRAIGHT, WIPE_GAP, lean_of,
                         neat_penalty, pick_counts, print_defect, print_shape, suspect_defects, wipe_abnormal,
                         wipe_events)
    from .overlay import contact_sheet
    from .strips import detect_job_strips, strip_image

    job = Job.resolve(cfg, args.report)
    pages = _pages_arg(job, args.page)
    if any(job.page(index).get("strips") is None for index in pages):
        detect_job_strips(job, pages)
    fixed: dict[tuple[int, str], str] = {}
    for item in args.set or []:
        key, _, value = item.partition("=")
        value = value.strip()
        if not value.isdigit():
            raise JobError(f"--set 要寫成「頁碼:編號=號碼」，例如 22:S9=00055205（收到 {item!r}）")
        fixed[_count_key(key)] = value.zfill(8)
    skipped = {_count_key(item) for item in args.skip or []}
    turned = {_count_key(item) for item in args.flip or []}
    mirrored = {_count_key(item) for item in args.mirror or []}
    prints: dict[int, dict[str, Any]] = {}              # 號碼 → 圖形
    unread = 0
    for index in pages:
        for record in job.page(index).get("strips") or []:
            if record.get("kind") != "count":
                continue
            key = (index, record["id"])
            if key in skipped:
                continue
            number = fixed.get(key) or record.get("number")
            if not number:
                unread += 1
                continue
            entry = {"page": index, "id": record["id"], "shape": record.get("shape", "normal"),
                     "checked": key in fixed, "sure": bool(record.get("sure")) or key in fixed,
                     "score": float(record.get("score") or 0.0)}
            # 同一個號碼出現兩次（多半是讀錯）：留核對過的、形狀完整的、相似度高的
            rank = (entry["checked"], entry["shape"] == "normal", entry["sure"], entry["score"])
            old = prints.get(int(number))
            if old is None or rank > (old["checked"], old["shape"] == "normal", old["sure"], old["score"]):
                prints[int(number)] = entry
    missing = sorted(set(fixed) - {(e["page"], e["id"]) for e in prints.values()} - skipped)
    if missing:
        raise JobError("--set 指定的圖形不存在：" + "、".join(f"{page}:{sid}" for page, sid in missing)
                       + "（先執行 `anser-report strips` 看編號）")
    if not prints:
        raise JobError("這些頁面沒有讀得到號碼的計數噴印。先執行 `anser-report strips`，"
                       "讀不出來的用 --set 頁碼:編號=號碼 補上")
    if args.text is None:                # 沒有指定：依這份報告的測試類型（半吋＝小字、一吋＝大字）
        from . import testtypes

        name = job.data.get("test_type")
        args.text = testtypes.get(name).criteria.cp_text if name else "small"
    per_slide_default, limit_default = PICK_SIZES[args.text]
    if args.per_slide is None:
        args.per_slide = per_slide_default
    if args.limit is None:
        args.limit = limit_default
    marked = [int(text) for text in args.mark or []]
    end = int(args.end) if args.end else None
    # 不清楚的（被壓扁、拉長、工具沒有把握）不自動挑、不當最小／最大值；用 --set 目視核對過的算清楚
    blocked = [number for number, entry in prints.items()
               if not entry["checked"] and (entry["shape"] != "normal" or not entry["sure"])]
    # 每個圖形切好之後（報告上的樣子）字的斜度：平均分配的號碼盡可能取筆直的（使用者 2026-12-16）。
    # 一頁一頁讀，不把所有的頁面同時留在記憶體裡
    slants: dict[int, float | None] = {}
    shapes: dict[int, dict[str, float | None]] = {}   # 工整的四項：斜度、排列、字距、同字寬窄（使用者 2026-12-17）
    neat: dict[int, float] = {}                     # 工整分數（越小越工整）
    defects: dict[int, float | None] = {}        # 筆畫裡缺墨的比例：擦拭／抽墨前「有缺陷」的參考（使用者 2026-12-17）
    for index in sorted({entry["page"] for entry in prints.values()}):
        page_img = job.load_page(index)
        for number, entry in prints.items():
            if entry["page"] == index:
                key = (index, entry["id"])
                crop = strip_image(job, page_img, index, entry["id"], "full", flip=key in turned, mirror=key in mirrored)[0]
                shapes[number] = print_shape(crop, f"{number:08d}")
                slants[number], defects[number] = shapes[number]["slant"], print_defect(crop)
                neat[number] = neat_penalty(shapes[number])
        del page_img
    # 使用者 2026-12-17 的取樣規則：初始／最終各在 50 筆的區間裡取最工整的、擦拭取同一頁最工整的、
    # 擦拭前在 ±30 筆的區間裡取有缺陷的；寫了擦拭／抽墨字眼的頁（--mark-page）不取擦拭前
    number_of = {(entry["page"], entry["id"]): n for n, entry in prints.items()}
    flawed = suspect_defects(defects)
    for item in args.defect or []:
        flawed.add(number_of.get(_count_key(item)) or _no_print(item))
    for item in args.no_defect or []:
        flawed.discard(number_of.get(_count_key(item)) or _no_print(item))
    mark_pages = sorted({page for text in args.mark_page or [] for page in _pages_arg(job, text)})
    unfit = [n for n, entry in prints.items() if entry["shape"] in ("cut", "partial")]
    try:
        chosen = pick_counts(sorted(prints), marked=marked, limit=args.limit, blocked=blocked,
                             per_slide=args.per_slide, end=end, slant=slants,
                             pages={n: entry["page"] for n, entry in prints.items()}, mark_pages=mark_pages,
                             defective=sorted(flawed), unfit=unfit, neat=neat,
                             prefer=[number_of.get(_count_key(item)) or _no_print(item) for item in args.neat or []])
    except ValueError as exc:
        raise JobError(str(exc)) from None
    reasons = {"min": f"初始噴印（最小筆數到 +{EDGE_WINDOW} 之間最工整的）",
               "max": f"最終噴印（最大筆數 −{EDGE_WINDOW} 到最大筆數之間最工整的）", "end": "紙本標「沒墨」（最後一個）",
               "marked": "擦拭／抽墨（這一次擦拭的標註那幾頁裡最工整的）",
               "before": f"擦拭／抽墨前（原本的擦拭前 ±{BEFORE_WINDOW} 筆）", "spread": "平均分配"}
    per_slide = max(1, args.per_slide)
    print(f"連續噴印取樣：{len(prints)} 個號碼可用（另有 {unread} 個圖形讀不出號碼），取 {len(chosen)} 個"
          f"（以 1 張投影片 {per_slide} 個為原則，一定要取的超過 {per_slide} 個才用第 2 張；上限 {args.limit} 個"
          f" → {(len(chosen) + per_slide - 1) // per_slide} 張）")
    if len(chosen) % per_slide:
        print(f"  只取到 {len(chosen)} 個：其餘的號碼都緊挨著已經取的（同一次取樣、圖形幾乎一樣）——"
              "照使用者的規則只取可取的數量，不放幾乎一樣的圖湊數")
    events = wipe_events(marked)
    if marked:
        # 使用者 2026-12-23：紙本有很多筆擦拭是因為擦拭之後連續噴印，不是反覆擦拭——相差 SAME_WIPE 筆以內的標註是同一次
        print(f"  擦拭／抽墨 {len(events)} 次（紙本的標註 {len(set(marked))} 個；相差 {SAME_WIPE} 筆以內的標註算同一次，"
              "一次只取一組「擦拭前 → 擦拭」——使用者 2026-12-23）")
        for event in events:
            if len(event) > 1:
                print("    同一次：" + "、".join(f"{m:08d}" for m in event)
                      + f"（最前面的 {event[0]:08d} 是這一次擦拭的位置；擦拭前以它為準）")
    for pick in chosen:
        if pick.get("fallback"):
            print(f"  注意：{pick['number']:08d}（{reasons[pick['why']]}）——區間裡沒有工整的圖（都被壓扁、切掉或沒把握），"
                  "退回取最邊的那一個：目視確認，必要時用 --set 補上號碼")
    cells: list[tuple[Any, str]] = []
    refs: list[dict[str, Any]] = []
    cache: dict[int, Any] = {}
    previous: int | None = None
    for order, pick in enumerate(chosen, start=1):
        number = pick["number"]
        entry = prints[number]
        flag = "" if entry["checked"] else "（工具有把握）" if entry["sure"] else "（工具沒有把握：務必目視）"
        gap = "" if previous is None else f"｜和前一個相差 {number - previous}"
        lean = lean_of(slants.get(number))
        tilt = LEANS[lean] + ("（量不出來）" if slants.get(number) is None else f" {slants[number]:+.1f}°")
        note = ""
        if pick["why"] == "marked":
            note = ("｜代表紙本標在 " + "、".join(f"{m:08d}" for m in pick.get("marks") or [pick["mark"]])
                    + f" 的標註（{'同一次擦拭；' if len(pick.get('marks') or []) > 1 else ''}第 {pick['page']} 頁）")
        elif pick["why"] == "before":
            low, top = pick["window"]
            note = (f"｜區間 {low:08d}–{top:08d}（原本的擦拭前 {pick['basis']:08d}）｜"
                    + ("有缺陷（工具量到或 --defect 標的：目視確認）" if pick["defect"]
                       else "區間裡沒有缺陷的圖：取最接近擦拭的（使用者 2026-12-17）")
                    + ("｜區間裡的頁都寫了擦拭／抽墨：放寬，不取那一次擦拭的那一頁（使用者 2026-12-17）"
                       if pick["relaxed"] else ""))
        flaw = defects.get(number)
        form = shapes.get(number) or {}
        parts = "、".join(f"{label} {'—' if form.get(key) is None else f'{form[key]:.1f}%'}"
                          for key, label in (("wave", "排列"), ("pitch", "字距"), ("width", "同字寬窄")))
        print(f"  {order:>2}. {number:08d}｜第 {entry['page']} 頁 {entry['id']}｜{SHAPES.get(entry['shape'], entry['shape'])}"
              f"｜工整分數 {neat.get(number, 0):.2f}（{tilt}、{parts}）｜缺墨 {'—' if flaw is None else f'{flaw:.3f}'}"
              f"｜{reasons[pick['why']]}{note}{flag}{gap}")
        rivals = sorted((n for n in pick.get("candidates") or [] if n != number), key=lambda n: (neat.get(n, 99.0), n))
        if rivals:                       # 同一個區間比過的其他圖（工整分數越小越工整）：給人核對「最工整」
            shown = "、".join(f"{n:08d}（第 {prints[n]['page']} 頁 {prints[n]['id']}）{neat.get(n, 0):.2f}"
                             for n in rivals[:6])
            print(f"      同一個區間的其他候選（工整分數）：{shown}{'…' if len(rivals) > 6 else ''}")
        previous = number
        if entry["page"] not in cache:
            cache[entry["page"]] = job.load_page(entry["page"])
        flip = (entry["page"], entry["id"]) in turned
        mirror = (entry["page"], entry["id"]) in mirrored
        image = strip_image(job, cache[entry["page"]], entry["page"], entry["id"], "full", flip=flip, mirror=mirror)[0]
        cells.append((image, f"{order}. {number:08d}  p{entry['page']} {entry['id']}  {LEANS[lean]}"
                             f"  工整分數 {neat.get(number, 0):.2f}  {reasons[pick['why']].replace('−', '-')}"))
        refs.append({"page": entry["page"], "strip": int(entry["id"][1:]), "part": "full",
                     **({"flip": True} if flip else {}), **({"mirror": True} if mirror else {})})
    tally = [sum(1 for pick in chosen if lean_of(slants.get(pick["number"])) == level) for level in range(len(LEANS))]
    print("字的斜度：" + "、".join(f"{name} {n} 個" for name, n in zip(LEANS, tally) if n)
          + f"（筆直＝小於 {STRAIGHT}°、歪斜＝{SLANTED}° 以上）。每個區間取工整分數最小的——斜度、排列（V 字、波浪）、"
          "字距、同字寬窄四項加起來，越小越工整；平均分配的號碼在等距的位置前後四分之一個間距以內取")
    sheet = job.work / "strips" / "pick.png"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    contact_sheet(cells, cols=3 if args.text == "large" else 4, thumb=620 if args.text == "large" else 460).save(sheet)
    print(f"挑出來的圖形（依號碼排列；逐一核對號碼與方向——倒的加 --flip 頁碼:編號，大字鏡像的加 --mirror 頁碼:編號）：{sheet}")
    print("規格片段（依序）：" + json.dumps(refs, ensure_ascii=False))
    labels = {pick["mark"]: pick["number"] for pick in chosen if pick["why"] == "marked"}
    if labels:
        print("讀數檔（readings.yaml 的這一組）：marks 照紙本寫——每一個寫了擦拭／抽墨的號碼都寫（相差 "
              f"{SAME_WIPE} 筆以內的 compose 會算成同一次）；shown＝{{這一次擦拭最前面的標註: 報告上代表它的圖}}；"
              "before＝擦拭／抽墨前（一次擦拭一個）；mark_pages＝寫了擦拭／抽墨字眼的頁")
        print("  marks: {" + ", ".join(f'"{m:08d}": 擦拭' for m in sorted(set(marked))) + "}（抽墨的寫「抽墨」）")
        print("  shown: {" + ", ".join(f'"{m:08d}": "{n:08d}"' for m, n in sorted(labels.items()) if m != n) + "}")
        print("  before: {" + ", ".join(f'"{p["number"]:08d}": 擦拭前' for p in chosen if p["why"] == "before") + "}"
              "（抽墨的寫「抽墨前」）")
        print(f"  mark_pages: {sorted(set(mark_pages) | {prints[m]['page'] for m in marked if m in prints})}")
    print(f"  span: [\"{min(prints):08d}\", \"{max(prints):08d}\"]（紙上的最小、最大筆數：最低噴印重量的筆數照它算；"
          "確認是紙上真正的第一筆、最後一筆）")
    if flawed:
        print("疑似有缺陷（缺墨的比例明顯比其他高，只是參考）：" + "、".join(
            f"{n:08d}（第 {prints[n]['page']} 頁 {prints[n]['id']}）" for n in sorted(flawed) if n in prints)
              + "——擦拭前要目視確認；看錯的用 --no-defect 頁:編號、漏掉的用 --defect 頁:編號")
    print("提醒：最小筆數與最大筆數要對照第一張、最後一張取樣紙確認——疊在一起或讀不出來的圖形裡如果有更小／更大的號碼，"
          "要用 --set 補上；寫了擦拭／抽墨字眼、但標註的號碼不在那一頁的頁（例如標註的下一張）要用 --mark-page 告訴工具；"
          "擦拭前要目視確認是不是有缺陷（字體不完全；被切掉、被疊住的不算）。")
    abnormal = [pick for pick in chosen if wipe_abnormal(pick.get("gap"))]
    for pick in abnormal:
        number = pick["number"]
        before = number - pick["gap"]
        print(f"異常：有標註的號碼 {number:08d}（第 {prints[number]['page']} 頁）和擦拭前的 {before:08d}"
              f"（第 {prints[before]['page']} 頁）相差 {pick['gap']}，超過 {WIPE_GAP}（使用者的規則：視為異常）。"
              "可能是掃描時少掃了取樣紙，或是中間的圖形疊在一起、讀不出號碼——先放大核對這兩頁之間的取樣紙；"
              "確定少了紙就停下來，請使用者補掃，不要把這兩個當成擦拭前後放進報告")
    return 1 if abnormal else 0


def cmd_split(cfg: Config, args: argparse.Namespace) -> int:
    """連續噴印：一份掃描檔裡有好幾個噴印條件時，找出每個條件是第幾頁到第幾頁。"""
    from .counts import (HEADER_INK, MARK_INK, ORDERS, group_count_pages, handwriting, page_span,
                         render_groups_sheet)
    from .strips import detect_job_strips

    job = Job.resolve(cfg, args.report)
    pages = _pages_arg(job, args.page)
    if any(job.page(index).get("strips") is None for index in pages):
        detect_job_strips(job, pages)
    info: list[dict[str, Any]] = []
    images: dict[int, Any] = {}
    skipped: list[int] = []
    for index in pages:
        records = job.page(index).get("strips") or []
        if records and records[0].get("kind") != "count":
            skipped.append(index)                         # 噴印測試表單、Working Frequency…：不是取樣紙
            continue
        img = job.load_page(index)
        images[index] = img
        span = page_span(records)
        info.append({"page": index, "lo": span["lo"], "hi": span["hi"], "ink": handwriting(img),
                     "sure": span["sure"], "total": span["total"]})
    if skipped:
        print("不是連續噴印取樣紙的頁（不分組）：" + "、".join(f"第 {p} 頁" for p in skipped))
    if not info:
        raise JobError("這些頁面沒有連續噴印的取樣紙（先執行 `anser-report strips` 看看每頁找到什麼）")
    print("各頁（依掃描順序）：")
    for page in info:
        record = job.page(page["page"])
        span = (f"號碼 {page['lo']:08d}–{page['hi']:08d}" if page["lo"] is not None else "讀不到號碼")
        ink = page["ink"]
        hand = ("灰階掃描，看不出手寫字" if ink is None else
                f"手寫字 {ink:.1f}‰ → 可能是表頭（噴印條件）" if ink >= HEADER_INK else
                f"手寫字 {ink:.1f}‰ → 有手寫標註（擦拭、抽墨…？）" if ink >= MARK_INK else "沒有手寫字")
        print(f"  第 {page['page']:>3} 頁（{record.get('source_name', '')} 第 {record.get('source_page', '')} 頁）"
              f"｜{span}（有把握 {page['sure']}／{page['total']} 個）｜{hand}")
    groups = group_count_pages(info)
    marks = [p["page"] for p in info if p["ink"] is not None and MARK_INK <= p["ink"] < HEADER_INK]
    print(f"分組結果：{len(groups)} 個噴印條件")
    for number, group in enumerate(groups, start=1):
        first, last = group["pages"][0], group["pages"][-1]
        span = (f"號碼 {group['lo']:08d}–{group['hi']:08d}" if group["lo"] is not None else "讀不到號碼")
        order = f"｜掃描順序{ORDERS[group['order']]}" if group.get("order") else ""
        header = (f"｜表頭在第 {group['header'][0]} 頁" if group["header"] else "｜沒有找到表頭")
        inside = [p for p in marks if p in group["pages"]]
        hand = ("｜另有手寫字：" + "、".join(f"第 {p} 頁" for p in inside)) if inside else ""
        print(f"  第 {number} 組：第 {first}–{last} 頁（{len(group['pages'])} 頁）｜{span}{order}{header}{hand}")
        for doubt in group["doubt"]:
            print(f"      ＊需要確認：{doubt}")
        print(f"      下一步：放大表頭讀出噴印條件 → anser-report pick -p {first}-{last}")
    where = {page: number for number, group in enumerate(groups, start=1) for page in group["pages"]}
    sheet = render_groups_sheet([(images[p["page"]], p, where[p["page"]]) for p in info],
                                job.work / "strips" / "split.png")
    print(f"分組總覽圖（標題列的顏色＝組別）：{sheet}")
    print("分組只是依「號碼一路變小或變大、換條件時號碼跳回去」與「藍筆表頭」推定的："
          "一定要放大每一組的表頭，讀出噴印條件，並確認每組的第一頁與最後一頁。")
    return 0


# ---------------------------------------------------------------- 判定與工作流
def _report_root(cfg: Config, ref: str | None) -> Path:
    """報告資料夾（有 readings.yaml 或工作區的都算——從 git 取回、沒有工作區的報告也可以 compose）。"""
    from .job import CURRENT_POINTER
    from .readings import READINGS

    def usable(path: Path) -> bool:
        return (path / READINGS).is_file() or (path / "work" / "job.json").is_file()

    if not ref:
        pointer = cfg.reports_dir / CURRENT_POINTER
        if not pointer.is_file():
            raise JobError("尚未指定報告。請用 -r 指定報告編號。")
        return cfg.reports_dir / pointer.read_text(encoding="utf-8").strip()
    for candidate in (Path(ref), cfg.reports_dir / ref):
        if candidate.is_dir() and usable(candidate):
            return candidate
    matches = sorted(p for p in cfg.reports_dir.iterdir()
                     if p.is_dir() and p.name.startswith(ref) and usable(p)) if cfg.reports_dir.is_dir() else []
    if len(matches) > 1:
        raise JobError(f"「{ref}」對應到多份報告，請寫完整的報告編號：" + "、".join(p.name for p in matches))
    if not matches:
        raise JobError(f"找不到報告：{ref}")
    return matches[0]


def _pages_draft(results: dict[int, dict[str, Any]], declared: dict[int, str] | None = None) -> list[str]:
    """由工具的判定寫出 readings.yaml 的 pages 草稿（判不出來的寫「?」，一定要人來決定）。

    使用者上傳時指定了項目的頁（``declared``）照指定的寫；工具有把握地判成別的項目時加註，提醒放大確認。"""
    from .classify import CONFIRMABLE, consistent, page_ranges, test_name

    kinds: dict[int, str] = {}
    notes: dict[int, str] = {}
    form = None                                      # 前一張表單：補充噴印先歸給它
    for index in sorted(results):
        test = results[index]["test"]
        said = (declared or {}).get(index)
        if said:
            kinds[index] = said
            notes[index] = "使用者上傳時指定的項目"
            if consistent(test, said) is False:
                notes[index] += f"；工具判成「{test_name(test)}」：放大確認是不是放錯項目"
            if said in ("od", "decap", "shelf_life"):
                form = said
            continue
        if test in ("od", "decap", "shelf_life"):
            form = test
        if test in CONFIRMABLE:
            kinds[index] = test
        elif test == "extra":
            kinds[index] = form or "?"
            notes[index] = "補充噴印：確認它補充的是哪一張表單"
        elif test == "blank":
            kinds[index] = "skip"
            notes[index] = "空白頁：放大確認後在 unused 寫原因"
        else:
            kinds[index] = "?"
            notes[index] = "判不出來：放大確認"
    lines = ["pages:"]
    run: list[int] = []
    for index in sorted(kinds) + [None]:
        if run and (index is None or kinds[index] != kinds[run[0]] or index != run[-1] + 1):
            key = page_ranges(run).replace("–", "-")
            remark = "；".join(dict.fromkeys(notes[n] for n in run if n in notes))
            lines.append(f"  {key}: {kinds[run[0]]}" + (f"        # {remark}" if remark else ""))
            run = []
        if index is not None:
            run.append(index)
    return lines


def cmd_classify(cfg: Config, args: argparse.Namespace) -> int:
    from . import classify as C
    from . import flow
    from .readings import ReadingsError, load_readings
    from .strips import detect_job_strips

    if args.rules:
        print(C.rules_markdown())
        return 0
    job = Job.resolve(cfg, args.report)
    test_type = flow.job_type(job)                   # 條件表是跟著測試類型的：沒有指定、還沒有定義的類型不判定
    tests = C.tests_for(test_type)
    pages = _pages_arg(job, args.page)
    print(f"測試類型：{test_type.name}")
    if any("strips" not in page for page in job.pages):
        print("先偵測噴印圖形（判定要看每一頁有哪種噴印、各幾條）…")
        detect_job_strips(job)
        job.save()
    results: dict[int, dict[str, Any]] = {}
    items: list[tuple[int, Any, dict[str, Any]]] = []
    for index in pages:
        page = job.page(index)
        record = page.get("classify") or {}
        img = job.load_page(index)
        if args.redo or record.get("version") != C.VERSION:
            record = C.classify_page(img, float(page.get("dpi") or 300.0), page.get("strips"),
                                     page.get("count_other"), test_type)
            page["classify"] = record
        elif record.get("type") != test_type.name:       # 特徵量過了，只是測試類型不同：用這個類型的條件表重判
            record = {**record, "type": test_type.name, "result": C.classify(record["features"], tests)}
            page["classify"] = record
        results[index] = record["result"]
        items.append((index, img, record["result"]))
        print(f"第 {index} 頁｜{C.describe(record['result'])}")
    job.save()

    groups: dict[str | None, list[int]] = {}
    for index, result in results.items():
        groups.setdefault(result["test"], []).append(index)
    print("\n判定結果（工具依 docs/classify.md 的條件表量出來的；每一頁都要目視確認）")
    for test in tests:
        if test.key not in groups:
            continue
        found = groups[test.key]
        print(f"■ {test.name}：第 {C.page_ranges(found)} 頁（{len(found)} 頁）")
        for item in test.eye:
            print(f"    目視確認：{item}")
        print(f"    容易混淆：{test.confuse}")
        print(f"    報告上：{test.report}")
        print(f"    下一步：{test.todo}")
    if None in groups:
        print(f"■ ？判不出來：第 {C.page_ranges(groups[None])} 頁（{len(groups[None])} 頁）——放大看；"
              "不是已知的測試項目時先問使用者")
        for index in groups[None]:
            near = "、".join(f"{C.test_name(key)} {score:.0%}" for key, score in results[index]["candidates"])
            print(f"    第 {index} 頁：{results[index]['why']}（最接近：{near}）")
    paths = C.render_sheets(items, job.work / "classify")
    print(f"\n目視確認用的總覽圖（同一個判定結果的頁排在一起；表單另有表頭的放大圖）：{job.work / 'classify'}")
    for path in paths:
        print(f"    {path.name}")

    if not flow.has_readings(job):
        print("\n確認後把分類寫進 readings.yaml 的 pages（草稿如下；「?」要改成確定的項目，"
              "不放進報告的頁寫 skip 並在 unused 註明原因）：")
        print(f"test_type: {test_type.name}")
        print("\n".join(_pages_draft({i: flow.auto_results(job)[i] or results.get(i, {"test": None, "why": "還沒有判定"})
                                      for i in [p["index"] for p in job.pages]}, flow.declared_items(job))))
        return 0
    try:
        readings = load_readings(flow.readings_path(job))
    except ReadingsError as exc:
        print(f"\n⚠ readings.yaml 讀不進來，無法比對：{exc}")
        return 1
    wrong, notes = flow.compare_pages(job, readings)
    missing = [index for index in pages if index not in readings["pages"]]
    print("\n和 readings.yaml 的分類比對：" + ("一致" if not wrong and not missing else "有出入"))
    for note in notes:
        print(f"    ＊{note}")
    for line in wrong:
        print(f"    ✗ {line}")
    if missing:
        print(f"    ✗ 第 {C.page_ranges(missing)} 頁還沒有寫進 readings.yaml 的 pages")
    return 1 if wrong or missing else 0


def cmd_compose(cfg: Config, args: argparse.Namespace) -> int:
    from . import flow
    from .compose import compose, logic, spec_text
    from .readings import READINGS, check_pages, load_readings

    root = _report_root(cfg, args.report)
    readings = load_readings(root / READINGS)
    if (root / "work" / "job.json").is_file():
        job = Job.load(root)
        job.mark_current(cfg)
        flow.require(job, "readings")                # 讀入、偵測噴印、判定、分類確認都要先完成
    else:
        check_pages(readings)
        print("（這個資料夾沒有工作區：只核對讀數檔本身，沒有和掃描頁的判定比對）")
    spec, found = compose(readings)
    print(f"結論數值（{readings['test_type']}・邏輯版本 {logic(readings)}；由 readings.yaml 算出來的）")
    for name, value in found.items():
        mark = "＝" if name in readings["expect"] else "　"
        print(f"  {mark} {name}：{value}")
    unchecked = [name for name in found if name not in readings["expect"]]
    if unchecked:
        print(f"  （「＝」是和 readings.yaml 的 expect 核對過的；其餘 {len(unchecked)} 個沒有列在 expect）")
    text = spec_text(spec)
    path = root / "spec.json"
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    if old == text:
        print(f"spec.json 沒有變動（{len(spec['slides'])} 張投影片）")
        return 0
    if args.check:
        print("spec.json 和 readings.yaml 算出來的不一樣（--check：沒有寫入）")
        return 1
    changed: list[str] = []
    try:
        before = json.loads(old)["slides"] if old else []
    except (json.JSONDecodeError, KeyError):
        before = []
    for number, slide in enumerate(spec["slides"], start=1):
        if number > len(before) or before[number - 1] != slide:
            title = slide.get("fields", {}).get("標題") or slide.get("type", "")
            changed.append(f"{number}（{title if isinstance(title, str) else slide.get('type', '')}）")
    path.write_text(text, encoding="utf-8")
    print(f"已寫入 {path}（{len(spec['slides'])} 張投影片）")
    if before:
        print(f"  和原本不同的投影片：{'、'.join(changed) if changed else '—'}"
              + (f"；原本有 {len(before)} 張" if len(before) != len(spec["slides"]) else ""))
    print("下一步：anser-report build")
    return 0


def cmd_flow(cfg: Config, args: argparse.Namespace) -> int:
    from . import flow

    job = Job.resolve(cfg, args.report)
    if args.reviewed:
        print(f"已記下：{flow.mark_reviewed(job, cfg)} 目視檢查過目前這一份 PPTX")
    steps, _ = flow.check(job)
    print(f"{job.report_id}")
    for number, step in enumerate(steps, start=1):
        print(f" {flow.MARKS[step.state]} {number}. {step.name}" + (f"：{step.detail}" if step.detail else ""))
    for step in steps:
        if step.state == flow.TODO:
            print(f"下一步（{step.name}）：\n  {step.todo}")
            return 1
    print("全部完成。")
    return 0


def cmd_order(cfg: Config, args: argparse.Namespace) -> int:
    """互動介面的工作單：照工作單讀入掃描檔（新報告／追加資料），或產生歸檔後要放上介面報告清單的那一筆。"""
    from . import orders
    from .pipeline import render_overview

    if args.card:
        root = _report_root(cfg, args.report)
        card = orders.card(root)
        out = Path(args.out) if args.out else cfg.inbox_dir / orders.ORDERS_DIR / "reports" / f"{card['report_id']}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"介面報告清單上的這一筆：{out}")
        print(json.dumps(card, ensure_ascii=False, indent=2))
        print(f"下一步：ArtifactData 的 set（collection: reports、doc_id: {card['report_id']}、file_path: 上面這個檔案；"
              "資料庫裡已經有這一筆時要帶 if_version），\n"
              "　　　　再把工作單的 status 改成 done，並寫上 report："
              + json.dumps({"id": card["report_id"], "title": card["title"], "slides": card["slides"]}, ensure_ascii=False)
              + "（做法見 docs/interface.md）")
        return 0
    if args.match:
        mark = orders.fingerprint(Path(args.match))
        level, root = orders.match_report(cfg, mark)
        print(f"{mark['name']}　SHA-256 {mark['sha256'][:12]}…" + (f"　標題「{mark['title']}」" if mark["title"] else "")
              + (f"　報告編號 {mark['identifier']}" if mark["identifier"] else ""))
        if level == orders.EXACT:
            print(f"這是報告 {root.name}，和保存的版本相同——追加資料就是接著做這一份（anser-report restore -r {orders.short_id(root.name)}）")
        elif level == orders.SAME_REPORT:
            print(f"認得出是報告 {root.name}，但檔案和保存的最新版本不一樣（可能是比較舊的版本，或使用者改過）。\n"
                  "先問使用者：追加資料會以保存的最新版本為基礎重新產生，手動改過的內容不會保留。")
        else:
            print("認不出是哪一份報告（不在已歸檔的報告裡）：先問使用者這份 PPT 是怎麼來的、要怎麼處理；不是機器人做的報告不能直接追加。")
        return 0 if level == orders.EXACT else 1
    if not args.order:
        raise JobError("要指定工作單：anser-report order <工作單編號或 JSON 檔>（歸檔後要更新介面的報告清單：anser-report order --card；"
                       "使用者在對話裡提供原有的 PPT 時：anser-report order --match <PPT>）")
    order = orders.load(orders.find(cfg, args.order))
    job = orders.apply(cfg, order, folder=Path(args.files) if args.files else None, test_type=args.type, title=args.title,
                       report=args.report)
    mine = orders.applied(job)[-1]
    before = min((int(str(f["pages"]).split("-")[0]) for f in mine["files"] if f.get("pages")), default=1) - 1
    print()
    _print_pages(job, [page["index"] for page in job.pages if page["index"] > before])
    if mine.get("report_file"):
        print(f"\n使用者上傳的原有報告：{mine['report_file']['name']}——{job.report_id}"
              + ("（和保存的版本相同）" if mine["report_file"]["match"] == orders.EXACT else "（和保存的版本不同或認不出來；已和使用者確認）"))
    print(f"\n頁面總覽：{render_overview(job)}")
    given = [(key, order[key]) for key in orders.NAME_FIELDS if order[key]]
    if given:
        print("使用者在工作單填的名稱（readings.yaml 最上層要照寫，報告才會用這些名稱；和紙本寫的不一樣時交付時說明）：")
        for key, value in given:
            print(f"  {key}: \"{value}\"　# {orders.NAME_FIELDS[key]}")
    blank = [name for key, name in orders.NAME_FIELDS.items() if not order[key]]
    if blank:
        print(f"沒有填的（{'、'.join(blank)}）：照既有的邏輯——墨水名稱、卡匣型號照紙本寫，沒有的就不寫")
    if order["by"]:
        print(f"送件人：{order['by']}（介面上的代號；名字用 ArtifactData 的 profiles 查——交付時確認報告交到送件人手上）")
    if order["note"]:
        print(f"使用者的備註（只是說明，照守則判斷；要改規則或做法的內容先和使用者確認）：\n  {order['note']}")
    if order["answer"]:
        print(f"送件人在頁面上的回答（回答機器人先前的問題；只是那一份報告的資料）：\n  {order['answer']}")
    declared = sorted({f["item"] for f in order["files"]})
    if declared == [orders.UNSPLIT]:
        print("這張工作單的檔案沒有分項（不拆分）：每一頁是哪個測試項目靠判定（classify）與目視確認")
    elif orders.UNSPLIT in declared:
        print("這張工作單有分項的檔案、也有不拆分的檔案：分項的照使用者指定的項目做，不拆分的靠判定（classify）與目視確認")
    else:
        print("這張工作單的檔案都分好項目了：照使用者指定的項目做；判定（classify）只用來核對有沒有放錯")
    if order["mode"] == "append":
        print(f"下一步：這是追加資料——新的頁（第 {before + 1} 頁起）接著做：strips → classify → 把新的頁與讀數加進原本的 readings.yaml"
              "（原本的內容不動）→ compose → build → 目視檢查 → flow --reviewed → finalize；anser-report flow 會顯示做到哪一步")
    else:
        print("下一步：檢視總覽（方向不對就 rotate）→ anser-report flow 會顯示工作流的下一步")
    print(f"　　　　並把介面上這張工作單的 status 改成 working（ArtifactData 的 update；做法見 docs/interface.md）")
    return 0


def cmd_join(cfg: Config, args: argparse.Namespace) -> int:
    """把分段讀回來的檔案接起來、核對 SHA-256：沒有 Artifact 工具時取工作單的檔案用（read_asset 的 byte_offset）。"""
    from . import orders

    parts = [Path(p) for p in args.parts]
    if args.out:
        out = Path(args.out)
    elif args.order and args.asset:
        head = b""
        if parts[0].is_file():
            with open(parts[0], "rb") as fh:
                head = fh.read(8)
        out = orders.fetched_path(cfg, args.order, args.asset, head)
    else:
        raise JobError("要指定存到哪裡：--order <工作單編號> --asset <上傳的代號>（工作單 files 裡的 asset，不是複本的代號），"
                       "或 --out <檔案>")
    orders.join_parts(parts, out, args.sha256, args.size)
    print(f"接好了：{out}（{out.stat().st_size:,} bytes，SHA-256 相符）")
    if args.order:
        print(f"下一步：anser-report order {args.order}（會改回原本的檔名並核對大小）")
    return 0


def cmd_reindex(cfg: Config, args: argparse.Namespace) -> int:
    """由各報告的檔案資訊重建總表：reports/INDEX.md、reports/index.json、原始檔案/README.md。

    好幾個機器人（各自的分支）都做了報告、合回預設分支時，這幾個自動產生的總表常常衝突：
    合併時隨便留哪一邊都可以，合併完執行這個指令重建，再提交。
    """
    from .manifest import rebuild_index, rebuild_sources_index

    print(f"報告總表：{rebuild_index(cfg)}")
    sources = rebuild_sources_index(cfg)
    print(f"原始檔案的索引：{sources}" if sources else "原始檔案的索引：沒有封存的掃描檔，不用重建")
    print("下一步：git add reports/ 原始檔案/ → commit → push")
    return 0


def cmd_restore(cfg: Config, args: argparse.Namespace) -> int:
    from . import flow, restore as R

    extra = [Path(p) for p in (args.source or [])]
    if not args.report and not args.all:             # 不指定報告：列出每一份報告能不能重建
        roots = R.report_roots(cfg)
        if not roots:
            print("reports/ 底下還沒有歸檔過的報告。")
            return 0
        for root in roots:
            print("\n".join(R.describe(cfg, R.status(cfg, root, extra))))
        print("\n工作區（work/）不進 git：要接著做某一份報告，先用原始掃描檔重建——anser-report restore -r <報告編號>"
              "（原始掃描檔不在 inbox/ 時加 --from <資料夾>）。")
        return 0
    refs = [root.name for root in R.report_roots(cfg)
            if not (root / "work" / "job.json").is_file()] if args.all else [args.report]
    if not refs:
        print("每一份報告的工作區都在。")
        return 0
    code = 0
    for ref in refs:
        job, problems = R.restore(cfg, ref, extra=extra, verify=not args.no_verify, force=args.force,
                                  password=args.password)
        print(f"已重建工作區：{job.root / 'work'}（{len(job.pages)} 頁）")
        if problems:
            code = 1
            print("⚠ 和提交的成品不一樣（工作區已重建，但產生的狀態沒有恢復——先弄清楚差在哪裡，不要直接重新歸檔）：")
            for line in problems[:20]:
                print(f"    {line}")
            if len(problems) > 20:
                print(f"    …共 {len(problems)} 處")
        steps, _ = flow.check(job)
        for number, step in enumerate(steps, start=1):
            print(f" {flow.MARKS[step.state]} {number}. {step.name}" + (f"：{step.detail}" if step.detail else ""))
        todo = next((step for step in steps if step.state == flow.TODO), None)
        if todo is not None:
            print(f"下一步（{todo.name}）：\n  {todo.todo}")
        elif not args.no_verify:
            print("和歸檔時一樣。要看投影片：anser-report preview；接著改讀數或排法，就從 compose 往下做。")
    return code


def _print_type_notes(test_type: Any) -> None:
    """還沒有試做過的類型：提醒哪些部分要等看到紙本才能定。"""
    if test_type is None or test_type.tried:
        return
    if test_type.trial:
        print(f"  這個類型只試做過一部分，還沒有整個確認（{test_type.trial}）。")
    else:
        print(f"  這個類型還沒有用實際的紙本試做過（{test_type.differs}）。")
    for text in test_type.pending:
        print(f"  待確認｜{text}")
    print("  其餘的測試項目照定義做；判定與成品要特別仔細目視確認，和定義不合的地方向使用者回報。")


def cmd_types(cfg: Config, args: argparse.Namespace) -> int:
    """測試類型（墨匣測試）：列出、顯示定義、指定這份報告的類型。"""
    from . import flow, testtypes

    if args.doc:
        print(testtypes.markdown())
        return 0
    if args.set:
        job = Job.resolve(cfg, args.report)
        old = job.data.get("test_type")
        test_type = flow.set_type(job, args.set)
        print(f"{job.report_id}｜測試類型：{test_type.name}" + (f"（原本是 {old}）" if old and old != test_type.name else ""))
        _print_type_notes(test_type)
        if old and old != test_type.name:
            print("類型換了：判定、讀數檔的 test_type、規格都要照新的類型重做（anser-report flow）")
        return 0
    if args.name:
        test_type = testtypes.get(args.name)
        c = test_type.criteria
        print(f"{test_type.name}（墨水：{test_type.ink}；墨匣：{test_type.size}；邏輯版本 {test_type.logic}）")
        print(f"定義的依據：{test_type.defined}")
        if test_type.differs:
            print(f"差異：{test_type.differs}")
        print(f"狀態：{test_type.status}")
        for item in test_type.items:
            print(f"■ {item.name}（{item.key}）" + ("——待確認" if item.pending else ""))
            for line in item.standards:
                print(f"    ・{line}")
            if item.pending:
                print(f"    待確認：{item.pending}")
        print("報告的頁序：" + " → ".join(test_type.pages))
        print(f"機型：兄弟機種合併一欄 {'、'.join('／'.join(group) for group in c.siblings) or '—'}；"
              f"參數寫成「數字＋逗點＋空格」的機型：{'、'.join(c.comma_params) or '—'} 系列")
        print("完整的定義：docs/testtypes.md；判定條件：docs/classify.md")
        return 0
    print("測試類型（一種類型＝一套固定的工作流：測試項目、判斷標準、報告內容）")
    for test_type in testtypes.DEFINED.values():
        print(f"  {'✓' if test_type.tried else '・'} {test_type.name}｜{test_type.status}")
        print(f"      測試項目：{'、'.join(item.name.split('（')[0] + ('（待確認）' if item.pending else '') for item in test_type.items)}")
        if test_type.differs:
            print(f"      差異：{test_type.differs}")
    try:
        job = Job.resolve(cfg, args.report)
        print(f"目前的報告 {job.report_id}：{job.data.get('test_type') or '還沒有指定（anser-report types --set <類型>）'}")
    except JobError:
        pass
    print("顯示定義：anser-report types <類型>；指定這份報告的類型：anser-report types --set <類型>")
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
        targets += [{"strip": t.strip(), "part": args.part, "flip": bool(args.flip), "mirror": bool(args.mirror)}
                    for t in args.strip.split(",") if t.strip()]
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
    from . import flow
    from .builder import build_report, load_spec
    from .imgio import sha256_file
    from .pipeline import render_crops_sheet
    from .render import RenderError

    job = Job.resolve(cfg, args.report)
    spec_path = Path(args.spec) if args.spec else job.spec_path
    if flow.has_readings(job) and spec_path.resolve() == job.spec_path.resolve():
        flow.require(job, "compose")                 # 有讀數檔的報告：spec.json 一定是 compose 的結果，不手改
    spec = load_spec(spec_path)
    if spec.get("title"):
        job.data["title"] = str(spec["title"])
    result = build_report(cfg, spec, job=job, format_name=args.format, template=args.template,
                          out=args.out)
    job.data["build"]["spec_sha256"] = sha256_file(spec_path)       # 工作流用來確認 PPTX 是由哪一份規格產生的
    job.save()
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
    if flow.has_readings(job):
        print("下一步：檢視切圖總覽與每一張投影片預覽，確認無誤後執行 anser-report flow --reviewed，再 anser-report finalize")
    else:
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
    manifest = write_manifest(job, cfg, copy_to=args.copy_to, freeform=args.freeform)
    index = rebuild_index(cfg)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    print(f"檔案資訊：{manifest}")
    print(f"  來源 {len(data['sources'])} 檔・掃描頁 {len(data['pages'])}・切圖 {len(data['crops'])}・"
          f"投影片 {data['output']['slides']}・報告檔 {data['output']['bytes'] / 1024:.0f} KB")
    pruned = job.data.get("finalized", {}).get("pruned_crops") or []
    if pruned:
        print(f"  已清除 {len(pruned)} 張未使用的切圖")
    if data.get("workflow"):
        flowinfo = data["workflow"]
        print(f"  工作流：{flowinfo['test_type']}・邏輯版本 {flowinfo['logic']}・讀數檔 {flowinfo['readings']['sha256'][:12]}…・"
              + "・".join(f"{kind} 第 {pages} 頁" for kind, pages in flowinfo["pages_by_test"].items()))
    if data.get("delivered_to"):
        print(f"  已複製報告到：{data['delivered_to']}")
    print(f"總索引：{index}")
    if args.commit:
        print(f"已提交：{git_commit(cfg, job, args.message)}（尚未 push）")
    else:
        print("下一步：git add reports/ 原始檔案/ && git commit && git push（或加上 --commit 由本指令提交）")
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
    from . import testtypes

    tried = [t.name for t in testtypes.DEFINED.values() if t.tried]
    trial = [t.name for t in testtypes.DEFINED.values() if t.trial and not t.tried]
    untried = [t.name for t in testtypes.DEFINED.values() if not (t.tried or t.trial)]
    print(f"  ✓ 測試類型：{'、'.join(tried)}" + (f"（試做中：{'、'.join(trial)}）" if trial else "")
          + (f"（已定義、還沒有試做：{'、'.join(untried)}）" if untried else ""))
    url = cfg.get("interface.url")
    slug = cfg.get("interface.slug")
    print(f"  {'✓' if url else '⚠'} 互動介面（工作單）：{url or '還沒有發佈（interface/index.html；做法見 docs/interface.md）'}"
          + (f"（代號 {slug}）" if url and slug else ""))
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
        p.add_argument("--item", help="這次讀入的檔案是哪個測試項目的（使用者上傳時指定的：od、decap、wf、substrate、dry、"
                                      "cp、waterproof、shelf_life）；不指定＝不拆分，由判定（classify）分辨")

    p = add("new", cmd_new, "建立新報告：讀入掃描檔、偵測區塊、產生標記圖")
    ingest_opts(p)
    p.add_argument("--title", help="報告標題")
    p.add_argument("--type", help="測試類型，例如 溶劑半吋墨匣測試（anser-report types 列出已定義的類型；"
                                  "測試報告一定要指定，沒有預設值）")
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
    p.add_argument("--flip", action="store_true", help="計數噴印再轉 180°（工具把正倒判反的時候用）")
    p.add_argument("--mirror", action="store_true", help="大字計數噴印再上下翻面（工具把鏡像判反的時候用；和 --flip 一起＝左右翻面）")
    p.add_argument("--name", help="輸出檔名（不含副檔名）")
    p.add_argument("--snap", action="store_true", help="強制貼齊內容邊界")
    p.add_argument("--no-snap", action="store_true", help="不貼齊，完全依指定座標")
    p.add_argument("--pad", type=float, help="貼齊後的留白（佔頁面長邊比例）")
    p.add_argument("--enhance", choices=["none", "auto", "whiten"],
                   help="auto = 紙張接近白色時把底色拉白（預設）；whiten = 一律拉白；none = 保留原貌")

    p = add("strips", cmd_strips, "找出各頁的噴印條（噴嘴測試圖形、圖文噴印、連續噴印的計數噴印）並分段")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼，例如 1-3,5（預設全部）")
    p.add_argument("--part", help="另外輸出某一段的總覽圖：front=前段、full=整條、lines／solid／hatch／grid")
    p.add_argument("--lines", action="store_true",
                   help="另外輸出每頁的直線區放大圖（標上直線判定），用來確認第 1 條直線有沒有缺失或斷線")

    p = add("pick", cmd_pick, "連續噴印：依取樣規則從計數噴印裡挑圖（最小值、最大值、有擦拭／抽墨標註的與它前一個、其餘平均分配，盡可能取筆直的）")
    report_opt(p)
    p.add_argument("-p", "--page", help="同一個噴印條件的取樣紙頁碼，例如 13-27（預設全部）")
    p.add_argument("--text", choices=["small", "large"],
                   help="small＝小字（4 行的計數噴印，每頁 8 個、最多 16 個）；"
                        "large＝大字（單行、字體較大，每頁 6 個、最多 12 個）。"
                        "預設依報告的測試類型：半吋＝小字、一吋＝大字")
    p.add_argument("--limit", type=int, help="一個噴印條件最多取幾個（預設：小字 16、大字 12＝2 張投影片）")
    p.add_argument("--per-slide", type=int,
                   help="每張投影片放幾個（預設：小字 8、大字 6）：以 1 張為原則，一定要取的超過這個數目才用第 2 張並補滿")
    p.add_argument("--mark", action="append", metavar="號碼",
                   help="紙本上旁邊寫了「擦拭」或「抽墨」的號碼（可重複指定；紙本上每一個標註都寫）；"
                        "相差 200 筆以內的標註是同一次擦拭（使用者 2026-12-23）——一次只取一組「擦拭前 → 擦拭」")
    p.add_argument("--end", metavar="號碼",
                   help="紙本上旁邊寫了「沒墨」的號碼（墨水用完的最後一筆）：一定取、當最後一個，不取它前面的那一個；"
                        "只印出一小截、工具讀不出號碼時先用 --set 補上號碼")
    p.add_argument("--set", action="append", metavar="頁碼:編號=號碼",
                   help="目視核對後更正或補上號碼，例如 22:S9=00055205（可重複指定）")
    p.add_argument("--skip", action="append", metavar="頁碼:編號",
                   help="不要用的圖形（印得不完整、工具框錯…），例如 14:S2（可重複指定）")
    p.add_argument("--flip", action="append", metavar="頁碼:編號",
                   help="工具把正倒判反的圖形（總覽圖上是倒的），例如 24:S5：規格片段會加上 \"flip\": true（可重複指定）")
    p.add_argument("--mark-page", action="append", metavar="頁碼",
                   help="寫了「擦拭」「抽墨」字眼的頁（例如 14-15,35-37）：擦拭前不取這些頁的圖（使用者 2026-12-17）；"
                        "標註的號碼所在的頁會自動算進去")
    p.add_argument("--neat", action="append", metavar="頁碼:編號",
                   help="目視比較後選定最工整、字體最平整的圖形（工具量的斜度只是參考）：在它的區間裡優先取")
    p.add_argument("--defect", action="append", metavar="頁碼:編號",
                   help="目視確認有缺陷（字體不完全）的圖形：擦拭前優先取")
    p.add_argument("--no-defect", action="append", metavar="頁碼:編號",
                   help="工具標「疑似有缺陷」、目視看是完整的圖形")
    p.add_argument("--mirror", action="append", metavar="頁碼:編號",
                   help="大字：工具把鏡像判反的圖形（總覽圖上是上下顛倒的鏡像字），例如 16:S1："
                        "規格片段會加上 \"mirror\": true（可重複指定；左右相反的同時加 --flip）")

    p = add("split", cmd_split, "連續噴印：一份掃描檔裡有好幾個噴印條件時，找出每個條件是第幾頁到第幾頁")
    report_opt(p)
    p.add_argument("-p", "--page", help="要分組的頁碼，例如 42-90（預設全部）")

    p = add("classify", cmd_classify, "判定每一頁是哪種測試項目（依表格、印刷字、噴印圖形、手寫字的條件表），輸出目視確認用的總覽圖")
    report_opt(p)
    p.add_argument("-p", "--page", help="頁碼，例如 1-12（預設全部）")
    p.add_argument("--redo", action="store_true", help="重新量特徵（預設沿用已經判定過的結果）")
    p.add_argument("--rules", action="store_true", help="印出判定條件表（docs/classify.md 的內容），不看報告")

    p = add("compose", cmd_compose, "由紙本讀數檔（readings.yaml）算出結論數值、產生 spec.json：同一份讀數永遠得到同一份規格")
    report_opt(p)
    p.add_argument("--check", action="store_true", help="只核對 spec.json 是不是 readings.yaml 算出來的，不寫入")

    p = add("types", cmd_types, "測試類型（墨匣測試）：列出已定義的類型、顯示定義、指定這份報告的類型")
    report_opt(p)
    p.add_argument("name", nargs="?", help="要顯示定義的類型，例如 溶劑半吋墨匣測試（省略＝列出所有類型）")
    p.add_argument("--set", metavar="類型", help="指定目前這份報告的測試類型")
    p.add_argument("--doc", action="store_true", help="印出 docs/testtypes.md 的內容（類型的完整定義）")

    p = add("flow", cmd_flow, "工作流：逐步核對（讀入→偵測噴印→判定→讀數→規格→產生→目視檢查→歸檔），顯示下一步要做什麼")
    report_opt(p)
    p.add_argument("--reviewed", action="store_true",
                   help="記下「切圖總覽與每一張投影片預覽都看過了」（針對目前這一份 PPTX；重新 build 後要再檢查一次）")

    p = add("order", cmd_order, "互動介面的工作單：照工作單讀入掃描檔（製作新報告／追加到使用者上傳的那一份報告；分項的檔案照使用者指定的項目），"
                                "或用 --card 產生歸檔後要放上介面報告清單的那一筆、用 --match 認出使用者提供的 PPT 是哪一份報告")
    p.add_argument("order", nargs="?", help="工作單的編號（到 inbox/_orders/requests/ 找）或 JSON 檔")
    p.add_argument("--files", metavar="資料夾", help="從介面取回的檔案放在哪裡（預設 inbox/<工作單編號>/；"
                                                    "用上傳的代號命名的檔案會改回原本的檔名）")
    p.add_argument("--type", help="測試類型：工作單沒有指定（使用者選「不確定」）時，問過使用者之後在這裡指定")
    p.add_argument("--title", help="新報告的標題（預設：<產品或墨水名稱> 墨水測試報告）")
    p.add_argument("--card", action="store_true", help="歸檔之後：產生介面「追加資料」的報告清單上這份報告的那一筆")
    p.add_argument("-r", "--report", help="追加資料的工作單：和使用者確認過要追加到哪一份報告（上傳的 PPT 和保存的版本不同、"
                                          "或認不出來時才需要）；--card：要放上報告清單的報告（預設：最近使用的報告）")
    p.add_argument("--match", metavar="PPT", help="使用者在對話裡提供原有的報告（PPT）時：認出它是哪一份報告、和保存的版本一不一樣")
    p.add_argument("--out", metavar="檔案", help="--card 用：寫到哪個檔案（預設 inbox/_orders/reports/<編號>.json）")

    p = add("join", cmd_join, "把分段讀回來的檔案（read_asset 的 byte_offset）依序接起來、核對大小與 SHA-256，"
                              "存到 inbox/<工作單編號>/<上傳的代號>：沒有 Artifact 工具時取工作單的檔案用（做法見 docs/interface.md）")
    p.add_argument("parts", nargs="+", metavar="段", help="分段讀回來的檔案，依讀取的順序（byte_offset 0 的在最前面）")
    p.add_argument("--sha256", required=True, help="整個檔案的 SHA-256（read_asset 或 copy_asset 回的 sha256）")
    p.add_argument("--size", type=int, help="整個檔案的大小（bytes；read_asset 回的 size_bytes）")
    p.add_argument("--order", metavar="工作單編號", help="存到這張工作單的資料夾 inbox/<工作單編號>/")
    p.add_argument("--asset", metavar="上傳的代號", help="工作單 files 裡的 asset（同事的機器人複製到收件匣後，複本的代號不一樣——"
                                                      "這裡寫工作單上的那一個）")
    p.add_argument("--out", metavar="檔案", help="改存到這個檔案（不用 --order、--asset 時）")

    add("reindex", cmd_reindex, "由各報告的檔案資訊重建總表（reports/INDEX.md、index.json、原始檔案/README.md）："
                                "合併好幾個機器人的分支之後用")

    p = add("restore", cmd_restore, "重建工作區：從 git 取回的報告要接著做時，用原始掃描檔照檔案資訊的紀錄重建 work/，"
                                    "並核對規格與切圖和提交的一樣（不指定報告＝列出每一份的狀態）")
    p.add_argument("-r", "--report", help="報告編號（可以只寫開頭）；省略時列出每一份報告的狀態")
    p.add_argument("--all", action="store_true", help="重建所有沒有工作區的報告")
    p.add_argument("--from", dest="source", action="append", metavar="資料夾",
                   help="原始掃描檔所在的資料夾（可重複；預設找報告的 source/、inbox/ 與來源資料夾）")
    p.add_argument("--no-verify", action="store_true", help="只重建頁面、偵測與判定，不核對規格與切圖")
    p.add_argument("--force", action="store_true", help="工作區已經在了也丟掉重建")
    p.add_argument("--password", help="PDF 密碼（若有）")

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
    p.add_argument("--freeform", action="store_true",
                   help="這份報告不是測試表單（沒有 readings.yaml、規格是手寫的）：略過工作流的關卡")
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
