"""測試共用的夾具：合成掃描檔、暫存專案、已讀入掃描檔的報告工作區。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from anser_report.config import CONFIG_NAME, Config
from anser_report.ingest import ingest
from anser_report.job import Job
from anser_report.pipeline import analyze_page
from anser_report.render import find_soffice
from anser_report.samples import make_template, write_samples
from anser_report.template import import_template

needs_soffice = pytest.mark.skipif(find_soffice() is None, reason="需要 LibreOffice 才能產生預覽圖")


@pytest.fixture(scope="session")
def samples(tmp_path_factory) -> dict:
    """合成掃描檔（整個測試階段只產生一次）。"""
    return write_samples(tmp_path_factory.mktemp("samples"))


@pytest.fixture(scope="session")
def master(tmp_path_factory) -> Path:
    """測試用母片：16:9、中文版面名稱、兩張範例頁。"""
    return make_template(tmp_path_factory.mktemp("master") / "公司母片.pptx")


@pytest.fixture()
def cfg(tmp_path, monkeypatch) -> Config:
    """乾淨的暫存專案；指令列測試會在這個目錄下執行。"""
    (tmp_path / CONFIG_NAME).write_text("timezone: Asia/Taipei\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return Config.load(tmp_path)


@pytest.fixture(scope="session")
def _scanned_project(tmp_path_factory, samples, master) -> Path:
    """已匯入母片、已讀入掃描檔並完成區塊偵測的專案（唯讀樣板，每個測試複製一份使用）。"""
    root = tmp_path_factory.mktemp("scanned")
    (root / CONFIG_NAME).write_text("timezone: Asia/Taipei\n", encoding="utf-8")
    cfg = Config.load(root)
    import_template(cfg, master, name="標準報告", render=False, log=lambda _: None)
    job = Job.create(cfg, title="測試報告", report_id="R001")
    for index in ingest(job, cfg, [samples["pdf"]], log=lambda _: None):
        analyze_page(job, cfg, index)
    job.save()
    return root


@pytest.fixture()
def project(tmp_path, monkeypatch, _scanned_project) -> tuple[Config, Job]:
    """每個測試一份獨立的專案複本，回傳 (設定, 報告工作區)。"""
    root = tmp_path / "proj"
    shutil.copytree(_scanned_project, root)
    monkeypatch.chdir(root)
    cfg = Config.load(root)
    return cfg, Job.resolve(cfg, "R001")
