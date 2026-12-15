"""報告工作區。

一份報告對應 ``reports/<報告編號>/`` 一個資料夾::

    reports/20261130-001_範例/
    ├── manifest.json     檔案資訊（進 git）
    ├── spec.json         報告規格：每張投影片放什麼（進 git）
    ├── <報告編號>.pptx    產出的報告
    ├── crops/            切出的圖片
    ├── preview/          投影片預覽圖
    └── work/             中間產物：頁面影像、標記圖、job.json（不進 git）
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np

from .config import Config
from .geometry import Box
from .imgio import read_image

CURRENT_POINTER = ".current"


class JobError(Exception):
    """使用者可理解的工作區錯誤（指令列會直接印出訊息）。"""


def slugify(text: str, max_len: int = 40) -> str:
    """把標題或檔名轉成可當資料夾名稱的片段（保留中日韓文字與英數字）。"""
    text = unicodedata.normalize("NFKC", text or "").strip()
    out: list[str] = []
    for ch in text:
        if ch.isalnum() or ch in "-_":
            out.append(ch)
        elif ch.isspace() or ch in "./\\()[]{}、，,":
            out.append("_")
    slug = re.sub(r"_+", "_", "".join(out)).strip("_-")
    return slug[:max_len].strip("_-")


def new_report_id(cfg: Config, label: str | None = None) -> str:
    """產生報告編號：``YYYYMMDD-NNN[_標題]``，NNN 為當日流水號。"""
    date = cfg.now().strftime("%Y%m%d")
    seq = 0
    if cfg.reports_dir.is_dir():
        for entry in cfg.reports_dir.iterdir():
            m = re.match(rf"^{date}-(\d{{3}})(?:_|$)", entry.name)
            if m and entry.is_dir():
                seq = max(seq, int(m.group(1)))
    slug = slugify(label or "")
    return f"{date}-{seq + 1:03d}" + (f"_{slug}" if slug else "")


class Job:
    """一份報告的工作狀態（work/job.json）。頁碼一律從 1 起算。"""

    def __init__(self, root: Path, data: dict[str, Any]):
        self.root = root
        self.data = data

    # ---- 建立與載入 -----------------------------------------------
    @classmethod
    def create(cls, cfg: Config, title: str | None = None, report_id: str | None = None,
               label: str | None = None) -> "Job":
        report_id = report_id or new_report_id(cfg, label or title)
        if not re.match(r"^[\w\-.]+$", report_id, flags=re.UNICODE):
            raise JobError(f"報告編號只能包含文字、數字、底線、連字號與句點：{report_id!r}")
        root = cfg.reports_dir / report_id
        if (root / "work" / "job.json").exists():
            raise JobError(f"報告 {report_id} 已存在：{root}")
        job = cls(root, {
            "schema": "anser-report/job@1",
            "report_id": report_id,
            "title": title or "",
            "created_at": cfg.now().isoformat(timespec="seconds"),
            "sources": [],
            "pages": [],
            "crops": [],
        })
        job.work.mkdir(parents=True, exist_ok=True)
        job.save()
        job.mark_current(cfg)
        return job

    @classmethod
    def load(cls, root: Path) -> "Job":
        path = Path(root) / "work" / "job.json"
        if not path.is_file():
            raise JobError(
                f"找不到工作區狀態檔：{path}\n"
                "（work/ 不進版控；這是從 git 取回的報告時，用原始掃描檔重建工作區：`anser-report restore`）"
            )
        return cls(Path(root), json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def resolve(cls, cfg: Config, ref: str | None = None) -> "Job":
        """依報告編號、路徑，或「目前報告」指標找到工作區。"""
        if ref:
            candidate = Path(ref)
            if not (candidate / "work" / "job.json").is_file():
                candidate = cfg.reports_dir / ref
            if not (candidate / "work" / "job.json").is_file() and cfg.reports_dir.is_dir():
                # 只寫了編號的前半（例如 20261209-001）：只有一份報告符合時就用它
                matches = sorted(
                    p for p in cfg.reports_dir.iterdir()
                    if p.name.startswith(ref) and (p / "work" / "job.json").is_file()
                )
                if len(matches) > 1:
                    raise JobError(f"「{ref}」對應到多份報告，請寫完整的報告編號："
                                   + "、".join(p.name for p in matches))
                if matches:
                    candidate = matches[0]
            job = cls.load(candidate)
        else:
            pointer = cfg.reports_dir / CURRENT_POINTER
            if not pointer.is_file():
                raise JobError("尚未指定報告。請先執行 `anser-report new <掃描檔>`，或用 -r 指定報告編號。")
            job = cls.load(cfg.reports_dir / pointer.read_text(encoding="utf-8").strip())
        job.mark_current(cfg)
        return job

    def mark_current(self, cfg: Config) -> None:
        cfg.reports_dir.mkdir(parents=True, exist_ok=True)
        (cfg.reports_dir / CURRENT_POINTER).write_text(self.report_id + "\n", encoding="utf-8")

    def save(self) -> None:
        path = self.work / "job.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    # ---- 路徑 -----------------------------------------------------
    @property
    def report_id(self) -> str:
        return self.data["report_id"]

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def pages_dir(self) -> Path:
        return self.work / "pages"

    @property
    def views_dir(self) -> Path:
        return self.work / "views"

    @property
    def crops_dir(self) -> Path:
        return self.root / "crops"

    @property
    def preview_dir(self) -> Path:
        return self.root / "preview"

    @property
    def spec_path(self) -> Path:
        return self.root / "spec.json"

    @property
    def output_path(self) -> Path:
        return self.root / f"{self.report_id}.pptx"

    def rel(self, path: Path) -> str:
        """相對於報告資料夾的路徑（寫入 job/manifest 用，固定用 /）。"""
        return Path(os.path.relpath(path, self.root)).as_posix()

    # ---- 頁面 -----------------------------------------------------
    @property
    def pages(self) -> list[dict[str, Any]]:
        return self.data["pages"]

    def page(self, index: int) -> dict[str, Any]:
        if not 1 <= index <= len(self.pages):
            raise JobError(f"沒有第 {index} 頁（本報告共 {len(self.pages)} 頁）")
        return self.pages[index - 1]

    def page_path(self, index: int) -> Path:
        return self.root / self.page(index)["file"]

    def load_page(self, index: int) -> np.ndarray:
        return read_image(self.page_path(index))

    def page_size(self, index: int) -> tuple[int, int]:
        page = self.page(index)
        return int(page["width"]), int(page["height"])

    def view_path(self, index: int) -> Path:
        return self.views_dir / f"p{index:03d}.png"

    # ---- 區塊 -----------------------------------------------------
    def regions(self, index: int) -> list[dict[str, Any]]:
        return self.page(index).get("regions", [])

    def region(self, index: int, region_id: str) -> dict[str, Any]:
        wanted = region_id.strip()
        for region in self.regions(index):
            if region["id"].lower() == wanted.lower():
                return region
        available = "、".join(r["id"] for r in self.regions(index)) or "（無）"
        raise JobError(f"第 {index} 頁沒有區塊 {region_id!r}。可用的區塊：{available}")

    def region_box(self, index: int, region_id: str) -> Box:
        width, height = self.page_size(index)
        key = region_id.strip().lower()
        if key == "page":
            return Box(0, 0, width, height)
        return Box.from_list(self.region(index, region_id)["bbox"])

    # ---- 切圖登錄 -------------------------------------------------
    @property
    def crops(self) -> list[dict[str, Any]]:
        return self.data.setdefault("crops", [])

    def register_crop(self, record: dict[str, Any]) -> dict[str, Any]:
        """登錄切圖；同名的切圖（不論副檔名）重切時覆蓋舊紀錄。"""
        stem = Path(record["file"]).stem
        self.data["crops"] = [c for c in self.crops if Path(c["file"]).stem != stem]
        self.data["crops"].append(record)
        self.data["crops"].sort(key=lambda c: (c["page"], c["file"]))
        return record

    def find_crop(self, file: str) -> dict[str, Any] | None:
        for crop in self.crops:
            if crop["file"] == file or Path(crop["file"]).stem == Path(file).stem:
                return crop
        return None
