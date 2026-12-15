"""專案設定：內建預設值 + 專案根目錄的 ``anser.yaml``。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

CONFIG_NAME = "anser.yaml"


class ConfigError(Exception):
    """設定檔有誤（指令列會直接印出訊息）。"""

DEFAULTS: dict[str, Any] = {
    "default_format": None,
    "timezone": "Asia/Taipei",
    "source_root": None,
    "ingest": {"dpi": "auto", "max_long_side": 6000, "deskew": True, "max_pages": 40},
    "view": {"size": 1600},
    "crop": {"snap": True, "pad": 0.004, "grow": 0.03, "enhance": "auto"},
    "build": {
        "image_fit": "contain",
        "image_max_dpi": 220,
        "text_fit": "shrink",
        "min_font_scale": 0.6,
        "remove_empty_placeholders": True,
        "footers": "auto",
        "source_notes": True,
        "preview": True,
    },
    "archive": {"sources": False, "sources_dir": "原始檔案", "crops": True, "output": True, "preview": True},
    "deliver": {"folder": None},
    "workflow": {"require_readings": False},
    "interface": {"url": None},          # 互動介面（工作單）發佈在哪裡：Claude 的 Artifact 網址
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def find_project_root(start: Path | None = None) -> Path:
    """由目前目錄往上找含 ``anser.yaml`` 的目錄；找不到就用套件所在的 repo 根目錄。"""
    here = (start or Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / CONFIG_NAME).is_file():
            return candidate
    package_root = Path(__file__).resolve().parent.parent
    if (package_root / CONFIG_NAME).is_file():
        return package_root
    return here


class Config:
    """唯讀的設定物件，另外提供專案內各目錄的路徑。"""

    def __init__(self, root: Path, data: dict[str, Any]):
        self.root = root
        self.data = data

    @classmethod
    def load(cls, start: Path | None = None) -> "Config":
        root = find_project_root(start)
        path = root / CONFIG_NAME
        user: dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                raise ConfigError(f"設定檔的 YAML 語法有誤：{path}\n{exc}") from exc
            if loaded is not None and not isinstance(loaded, dict):
                raise ConfigError(f"{path} 的最上層必須是對照表 (mapping)")
            user = loaded or {}
        return cls(root, _merge(DEFAULTS, user))

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    # ---- 目錄 -----------------------------------------------------
    @property
    def reports_dir(self) -> Path:
        return self.root / "reports"

    @property
    def templates_dir(self) -> Path:
        return self.root / "templates"

    @property
    def inbox_dir(self) -> Path:
        return self.root / "inbox"

    # ---- 時間 -----------------------------------------------------
    def now(self) -> datetime:
        """設定時區的現在時間（時區資料不可用時退回 UTC）。"""
        name = self.get("timezone") or "UTC"
        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(name))
        except Exception:
            return datetime.now(timezone.utc)
