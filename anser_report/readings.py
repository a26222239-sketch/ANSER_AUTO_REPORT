"""紙本讀數檔（``reports/<報告編號>/readings.yaml``）：從紙本讀到的內容，是每份報告唯一會變的部分。

工作流把「讀紙本」和「做報告」分開：

* **readings.yaml**——人（Claude）看掃描頁後寫下來的內容：這是哪一種墨匣的測試（``test_type``）、
  每一頁是哪個測試項目（``pages``）、表頭、每一列的 OK／NG、讀值、分數、取樣的號碼…。只寫紙本上有的東西，不寫排版。
* **compose**（:mod:`anser_report.compose`）——固定的邏輯：由讀數檔算出結論數值、排出每一張投影片
  （``spec.json``）。同一份讀數檔永遠得到同一份規格。

這個模組負責讀檔與「格式」的核對（欄位齊不齊、型別對不對、頁碼有沒有對上分類）；「內容」的核對
（Decap Time、重量相減、材質數…）在 compose。

寫法上最容易出錯的是 YAML 會自動轉型：``0.90`` 會變成數字 0.9、``00020174`` 會變成八進位的整數。
所以**紙本上的數字一律加引號**（讀值、重量、日期、計數號碼、文件編號）——沒有加引號的會被擋下來。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Sequence

import yaml

from . import testtypes
from .ingest import parse_page_ranges
from .job import JobError

READINGS = "readings.yaml"
SCHEMA = "anser-report/readings@1"
TEST_KEYS = ("od", "decap", "wf", "substrate", "dry", "cp", "waterproof", "shelf_life")   # 測試項目（每個測試類型用其中幾個）
# 連續噴印的擦拭／抽墨標註怎麼算（最上層的 cp_marks）：2026-12-23 以前交付的報告維持原樣（使用者 2026-12-23）——
# 每一個標註各算一次、結論寫合計。只有那之前建立的報告可以寫（``flow`` 會核對）；之後的報告不寫：
# 相差 same_wipe 筆以內的標註是同一次擦拭，結論寫各噴印條件次數的範圍。
EACH_MARK = "各算一次"
EACH_MARK_BEFORE = "20261223"        # 報告編號的日期在這之前的才可以寫 cp_marks: 各算一次
DRY_PICK = "代表"                    # 乾燥時間：同一個秒數有好幾個圖形時，選來放進報告的那一個
NO_SCHEMA: tuple[str, ...] = ()      # 還沒有定義讀數寫法的項目（還沒有收到過紙本）：寫了會停下來，先問使用者
PAGE_KINDS = TEST_KEYS + ("skip",)   # pages 可以寫的值（還要是這個測試類型有的項目）


class ReadingsError(JobError):
    """讀數檔的寫法有問題（訊息會直接印給操作的人看）。"""


def _fail(where: str, message: str) -> None:
    raise ReadingsError(f"readings.yaml｜{where}：{message}")


def _need(mapping: Any, where: str, *keys: str) -> None:
    if not isinstance(mapping, dict):
        _fail(where, f"要寫成「欄位: 內容」的形式（收到 {mapping!r}）")
    missing = [key for key in keys if mapping.get(key) in (None, "")]
    if missing:
        _fail(where, f"少了 {'、'.join(missing)}")


def text(value: Any, where: str, pattern: str | None = None, hint: str = "") -> str:
    """紙本上的字：一定要是文字（數字要加引號，才不會被 YAML 改寫）。"""
    if not isinstance(value, str):
        _fail(where, f"{value!r} 要加引號寫成文字（YAML 會把沒加引號的數字改寫，例如 0.90 → 0.9）")
    if pattern and not re.fullmatch(pattern, value):
        _fail(where, f"{value!r} 的寫法不對{('：' + hint) if hint else ''}")
    return value


def date(value: Any, where: str) -> str:
    return text(value, where, r"\d{4}\.\d{1,2}\.\d{1,2}", "日期照紙本寫成 2025.11.26 的形式")


def pages_of(key: Any, where: str) -> list[int]:
    """``3``、``"2-9"``、``"13-27,30"`` → 頁碼清單。"""
    try:
        pages = parse_page_ranges(str(key).replace("–", "-"))
    except JobError as exc:
        _fail(where, str(exc))
    if not pages:
        _fail(where, f"看不懂的頁碼：{key!r}")
    return sorted(pages)


UNREAD = "?"                         # 紙本上有、但掃描圖上讀不到的結果（一吋的表單：被紙邊切掉、塗改）——報告上寫「待確認」


def _results(value: Any, where: str, count: int, unread: bool = False) -> list[str]:
    allowed = ("OK", "NG", UNREAD) if unread else ("OK", "NG")
    if not isinstance(value, list) or len(value) != count or any(v not in allowed for v in value):
        _fail(where, f"要有 {count} 個 {'／'.join(allowed)}（一個 Testing Time 一個），收到 {value!r}")
    return list(value)


def _decap_extra(item: Any, where: str, model: Any, times: Sequence[str]) -> dict[str, Any]:
    """Decap 表格外另外加印、沒有標 re 的補充噴印。

    ``replaces``：旁邊手寫的時間（例「10min」）是表格上的哪一個 Testing Time——使用者 2026-12-17：
    **有手寫的部分優先，手寫 10min 的結果覆蓋表格的 10 MIN**（那一列的噴印與結果都換成這一條）。
    ``result``：紙本手寫的 OK／NG（有寫才寫；有寫就以它為準，沒寫才用 ``verdict`` 直線判定）。
    沒有 ``replaces`` 的照舊放在「補充噴印」的表（2026-12-17 以前交付的報告維持原樣）。
    """
    _need(item, where, "model", "label", "page", "strip", "verdict")
    if item["verdict"] not in ("OK", "NG"):
        _fail(where, f"直線判定要寫 OK 或 NG（分不出來的不要放，先請使用者判定）：{item!r}")
    out = {"model": model(item["model"], where), "label": text(item["label"], where),
           "page": int(item["page"]), "strip": int(item["strip"]), "verdict": item["verdict"]}
    if item.get("replaces") is not None:
        replaces = str(item["replaces"]).strip()
        if replaces not in times:
            _fail(where, f"replaces 要寫表格上的 Testing Time（{'、'.join(times)}）：{item['replaces']!r}")
        out["replaces"] = replaces
    if item.get("result") is not None:
        if item["result"] not in ("OK", "NG"):
            _fail(where, f"result 是紙本手寫的 OK／NG：{item!r}")
        if "replaces" not in out:
            _fail(where, "紙本手寫了結果的補充噴印要寫 replaces（它補測的是哪一個 Testing Time）")
        out["result"] = item["result"]
    return out


def _soak_time(value: Any, where: str, initial: str) -> str:
    """防水測試的浸泡時間：紙本寫「1h」「24h」→「1H」「24H」；還沒有泡水的那一張寫 initial。"""
    raw = text(value, where).strip()
    if raw.lower() == initial.lower():
        return initial
    match = re.fullmatch(r"(\d+)\s*[hH]", raw)
    if not match or int(match.group(1)) < 1:
        _fail(where, f"time 照紙本寫成 1h、24h（小時），還沒有泡水的那一張寫 {initial.lower()}：收到 {value!r}"
                     "——別的單位（分鐘、天）先問使用者")
    return f"{int(match.group(1))}H"


def _od_values(value: Any, where: str) -> list[str]:
    """一組 C／M／Y／K 讀值（照紙本寫到小數 2 位，要加引號）。"""
    if not isinstance(value, list) or len(value) != 4:
        _fail(where, f"要寫成 [C, M, Y, K] 四個讀值：{value!r}")
    return [text(v, where, r"\d\.\d\d", "讀值照紙本寫到小數 2 位（讀不清楚的不要猜：放大看，仍無法確定就問使用者）")
            for v in value]


def load_readings(path: str | Path) -> dict[str, Any]:
    """讀入並核對讀數檔的格式。回傳整理過的內容（頁碼都展開成整數）。"""
    path = Path(path)
    if not path.is_file():
        raise ReadingsError(f"找不到讀數檔：{path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ReadingsError(f"readings.yaml 的 YAML 寫法有誤：{exc}") from exc
    return normalize(raw)


def normalize(raw: Any) -> dict[str, Any]:
    """核對讀數的格式並整理成固定的形狀（測試用時可以直接傳 dict）。"""
    if not isinstance(raw, dict):
        raise ReadingsError("readings.yaml 是空的或寫法不對")
    if raw.get("schema") != SCHEMA:
        _fail("schema", f"要寫 {SCHEMA}")
    known = {"schema", "test_type", "product", "ink", "ink_vendor", "cartridge", "cartridge_vendor", "ink_batch",
             "technician", "models", "pages", "unused", "overrides", "expect", "cp_marks", *TEST_KEYS}
    extra = sorted(set(raw) - known)
    if extra:
        _fail("最上層", f"不認得的欄位 {'、'.join(extra)}（可以寫的：{'、'.join(sorted(known))}）")
    # ---- 測試類型：決定有哪些測試項目、判斷標準與報告內容（沒有預設值，一定要寫）----
    try:
        ttype = testtypes.get(raw.get("test_type"))
    except testtypes.TestTypeError as exc:
        _fail("test_type", str(exc))
    crit = ttype.criteria
    times = len(crit.decap_times)
    foreign = [key for key in TEST_KEYS if raw.get(key) and key not in ttype.keys]
    if foreign:
        _fail("、".join(foreign), f"{ttype.name}沒有這個測試項目（它的項目：{'、'.join(ttype.keys)}）——"
                                  "這個類型要不要加這個項目、怎麼判定與呈現，先問使用者")
    _need(raw, "最上層", "ink", "models", "pages")
    paged = set(raw["pages"].values()) if isinstance(raw["pages"], dict) else set()
    for key in NO_SCHEMA:                # 這個項目怎麼讀、怎麼判定、怎麼呈現都還沒有定：不能照別的項目的寫法硬套
        if key in ttype.keys and (raw.get(key) or key in paged):
            _fail(key, testtypes.pending_item(ttype, key) or f"{key} 的讀數寫法還沒有定義：先問使用者")
    out: dict[str, Any] = {
        "test_type": ttype.name,
        "ink": text(raw["ink"], "ink"),
        # 使用者在工作單填的（2026-12-15）：產品名稱、墨水廠商、卡匣廠商；沒有填就不寫——照既有的邏輯（紙本的墨水名稱、卡匣型號）
        **{key: text(raw[key], key) for key in ("product", "ink_vendor", "cartridge_vendor") if raw.get(key)},
        "cartridge": text(raw["cartridge"], "cartridge") if raw.get("cartridge") else None,
        "ink_batch": date(raw["ink_batch"], "ink_batch") if raw.get("ink_batch") else None,
        "technician": text(raw["technician"], "technician") if raw.get("technician") else None,
    }
    if raw.get("cp_marks") is not None:
        if raw["cp_marks"] != EACH_MARK:
            _fail("cp_marks", f"只能寫「{EACH_MARK}」，而且只給 2026-12-23 以前交付的報告（維持原樣）用；"
                              "之後的報告不寫這一行——相差 200 筆以內的擦拭標註是同一次擦拭，結論寫各噴印條件次數的範圍")
        out["cp_marks"] = EACH_MARK
    if not isinstance(raw["models"], dict) or not raw["models"]:
        _fail("models", "要列出機型與紙本上的噴印參數，例如 X1: \"8.47 V／1.9 μs\"")
    out["models"] = {text(name, "models"): text(fire, f"models｜{name}") for name, fire in raw["models"].items()}

    def model(value: Any, where: str) -> str:
        if value not in out["models"]:
            _fail(where, f"機型 {value!r} 沒有列在 models（{'、'.join(out['models'])}）——紙本寫的機型照紙本分，"
                         "沒看過的寫法先問使用者")
        return value

    # ---- 每一頁是哪種測試 ----
    if not isinstance(raw["pages"], dict) or not raw["pages"]:
        _fail("pages", "要寫每一頁是哪種測試，例如 2-9: decap")
    page_map: dict[int, str] = {}
    for key, kind in raw["pages"].items():
        if kind not in ttype.keys + ("skip",):
            _fail(f"pages｜{key}", f"{kind!r} 不是可以寫的項目（{ttype.name}：{'、'.join(ttype.keys + ('skip',))}）")
        for page in pages_of(key, f"pages｜{key}"):
            if page in page_map:
                _fail(f"pages｜{key}", f"第 {page} 頁寫了兩次")
            page_map[page] = kind
    out["pages"] = dict(sorted(page_map.items()))
    unused: dict[int, str] = {}
    for key, reason in (raw.get("unused") or {}).items():
        for page in pages_of(key, f"unused｜{key}"):
            unused[page] = text(reason, f"unused｜{key}")
    out["unused"] = dict(sorted(unused.items()))
    overrides: dict[int, str] = {}
    for key, reason in (raw.get("overrides") or {}).items():
        for page in pages_of(key, f"overrides｜{key}"):
            if page not in page_map:
                _fail(f"overrides｜{key}", f"第 {page} 頁沒有列在 pages")
            overrides[page] = text(reason, f"overrides｜{key}")
    out["overrides"] = dict(sorted(overrides.items()))
    expect = raw.get("expect") or {}
    if not isinstance(expect, dict):
        _fail("expect", "要寫成「名稱: 數值」")
    out["expect"] = {str(name): text(value, f"expect｜{name}") for name, value in expect.items()}

    # ---- Resolution／Optical Density ----
    if raw.get("od") and crit.inch_forms:
        # 一吋的表單（One Inch Resolution）：一個機型一張，各有 1st、Recovery 兩條；X1 用遮罩的那一張另外寫著 Mask 75%
        od = raw["od"]
        _need(od, "od", "sheets")
        if not isinstance(od["sheets"], list):
            _fail("od｜sheets", "要寫成清單：一張紙本一組（model、page、rows…）")
        sheets = []
        for n, sheet in enumerate(od["sheets"], start=1):
            _need(sheet, f"od｜sheets 第 {n} 張", "model", "page", "rows")
            where = f"od｜{sheet['model']}｜第 {sheet['page']} 頁"
            rows = []
            for row in sheet["rows"]:
                if not isinstance(row, list) or len(row) != 4 or not isinstance(row[3], list) or len(row[3]) != 4:
                    _fail(where, "rows 的每一列要寫成 [Test Conditions, 1st／Recovery, 第幾條噴印, [C, M, Y, K]]")
                rows.append({"condition": text(row[0], where), "run": text(row[1], where), "strip": int(row[2]),
                             "values": [text(v, where, r"\d\.\d[\d?]", "OD 讀值照紙本寫到小數 2 位；"
                                             "掃描時被切掉、讀不到的那一位寫「?」（例：1.0?），不要猜")
                                        for v in row[3]]})
            mask = text(sheet["mask"], where) if sheet.get("mask") else None
            if mask and mask != crit.od_mask:
                _fail(where, f"mask 只能寫「{crit.od_mask}」（紙本有寫才寫；{'、'.join(crit.od_mask_default)} 默認就是，不用寫）："
                             f"收到 {mask!r}——別種遮罩先問使用者")
            sheets.append({"model": model(sheet["model"], where), "page": int(sheet["page"]), "mask": mask, "rows": rows,
                           "date": date(sheet["date"], where) if sheet.get("date") else None,
                           "temp": text(sheet["temp"], where) if sheet.get("temp") else None,
                           "hum": text(sheet["hum"], where) if sheet.get("hum") else None,
                           **{key: text(sheet[key], f"{where}｜{key}") for key in ("fire", "note") if sheet.get(key)}})
        out["od"] = {"doc": text(od["doc"], "od｜doc") if od.get("doc") else None, "sheets": sheets}
    elif raw.get("od"):
        od = raw["od"]
        _need(od, "od", "page", "model", "rows")
        rows = []
        for n, row in enumerate(od["rows"], start=1):
            where = f"od｜rows 第 {n} 列"
            if not isinstance(row, list) or len(row) != 4 or not isinstance(row[3], list) or len(row[3]) != 4:
                _fail(where, "要寫成 [Test Conditions, 1st／Recovery, 第幾條噴印, [C, M, Y, K]]")
            rows.append({"condition": text(row[0], where), "run": text(row[1], where), "strip": int(row[2]),
                         "values": [text(v, where, r"\d\.\d\d", "OD 讀值照紙本寫到小數 2 位") for v in row[3]]})
        out["od"] = {"page": int(od["page"]), "model": model(od["model"], "od｜model"), "rows": rows,
                     "doc": text(od["doc"], "od｜doc") if od.get("doc") else None,
                     "date": date(od["date"], "od｜date") if od.get("date") else None,
                     "temp": od.get("temp"), "hum": od.get("hum")}

    # ---- Decap Time ----
    if raw.get("decap") and crit.decap_recovery:
        # 一吋的表單（One Inch Decap Time）：每個 Testing Time 後面跟著一列 Recovery；一個機型、一個溫度一組好幾張，
        # 表頭（日期、溫濕度、參數）是各組自己的
        decap = raw["decap"]
        _need(decap, "decap", "conditions")
        sheets = -(-2 * times // crit.decap_sheet_rows)
        conditions = []
        for cond in decap["conditions"]:
            _need(cond, "decap｜conditions", "label", "tests")
            where = f"decap｜{cond['label']}"
            tests = {}
            for name, test in cond["tests"].items():
                here = f"{where}｜{name}"
                _need(test, here, "pages", "result", "temp")
                if not isinstance(test["pages"], list) or len(test["pages"]) != sheets:
                    _fail(here, f"pages 要列出這一組的 {sheets} 張紙本（依 Testing Time 的順序；一張 {crit.decap_sheet_rows} 列）："
                                f"收到 {test['pages']!r}")
                days = test.get("date")
                days = [days] if isinstance(days, str) else list(days or [])
                tests[model(name, where)] = {
                    "pages": [int(page) for page in test["pages"]],
                    "result": _results(test["result"], f"{here}｜result", times, unread=True),
                    # Recovery 的數據不用、不放進報告（使用者 2026-12-14）：可以不寫；寫了只當成紙本的紀錄
                    **({"recovery": _results(test["recovery"], f"{here}｜recovery", times, unread=True)}
                       if test.get("recovery") else {}),
                    "temp": text(test["temp"], here), "hum": text(test["hum"], here) if test.get("hum") else None,
                    "dates": [date(day, here) for day in days],
                    **({"fire": text(test["fire"], f"{here}｜fire")} if test.get("fire") else {})}
            extras = [_decap_extra(item, f"{where}｜extra", model, crit.decap_times) for item in cond.get("extra") or []]
            conditions.append({"label": text(cond["label"], where), "tests": tests, "extra": extras})
        out["decap"] = {"doc": text(decap["doc"], "decap｜doc") if decap.get("doc") else None,
                        "conditions": conditions}
    elif raw.get("decap"):
        decap = raw["decap"]
        _need(decap, "decap", "conditions")
        conditions = []
        for cond in decap["conditions"]:
            _need(cond, "decap｜conditions", "label", "temp", "tests")
            where = f"decap｜{cond['label']}"
            tests = {}
            for name, test in cond["tests"].items():
                _need(test, f"{where}｜{name}", "page", "result")
                tests[model(name, where)] = {"page": int(test["page"]),
                                             "result": _results(test["result"], f"{where}｜{name}", times)}
            extras = [_decap_extra(item, f"{where}｜extra", model, crit.decap_times) for item in cond.get("extra") or []]
            conditions.append({"label": text(cond["label"], where), "temp": text(cond["temp"], where),
                               "hum": text(cond["hum"], where) if cond.get("hum") else None,
                               "date": date(cond["date"], where) if cond.get("date") else None,
                               "tests": tests, "extra": extras})
        out["decap"] = {"doc": text(decap["doc"], "decap｜doc") if decap.get("doc") else None,
                        "conditions": conditions}

    # ---- Working Frequency ----
    if raw.get("wf"):
        wf = raw["wf"]
        _need(wf, "wf", "freqs", "tests")
        freqs = [text(f, "wf｜freqs", r"\d+K", "頻率寫成 3K、12K") for f in wf["freqs"]]
        tests = []
        for test in wf["tests"]:
            _need(test, "wf｜tests", "model", "page", "grades")
            where = f"wf｜{test['model']}｜第 {test['page']} 頁"
            letters = "".join(grade for grade, _, _ in crit.wf_grades)
            # 一吋速度噴印（一吋的類型加測的圖形：只有 QR code 與一維碼）有自己的等級欄
            inch = bool(test.get("print"))
            if inch and text(test["print"], where) != "一吋":
                _fail(where, f"print 只能寫「一吋」（{testtypes.WF_INCH}，一吋的類型加測的圖形）；一般的圖形不寫 print")
            if inch and not crit.wf_inch:
                _fail(where, f"{ttype.name}的 Working Frequency 沒有加測{testtypes.WF_INCH}：先問使用者這張紙本是什麼測試")
            columns = crit.wf_inch if inch else crit.wf_columns
            own = [text(f, where, r"\d+K", "頻率寫成 3K、12K") for f in test["freqs"]] if test.get("freqs") else freqs
            # 「-」＝紙本上這個等級沒有寫（照紙本留空，不自己補）
            grades = [text(g, where, f"[{letters}-]{{{len(columns)}}}",
                           f"每個頻率 {len(columns)} 個等級（{'｜'.join(columns)}），寫成 {'AABC'[:len(columns)]}；"
                           "紙本沒有寫的等級寫「-」")
                      for g in test["grades"]]
            if len(grades) != len(own):
                _fail(where, f"等級有 {len(grades)} 組，頻率有 {len(own)} 個：要一個頻率一組")
            tests.append({"model": model(test["model"], where), "page": int(test["page"]), "grades": grades,
                          # 這一張自己寫的（沒寫就省略）：頻率和 wf.freqs 不一樣時的頻率、日期、卡匣、噴印參數
                          **({"freqs": own} if test.get("freqs") else {}),
                          **({"inch": True} if inch else {}),
                          **({"date": date(test["date"], where)} if test.get("date") else {}),
                          **{key: text(test[key], f"{where}｜{key}") for key in ("cartridge", "fire") if test.get(key)}})
        out["wf"] = {"freqs": freqs, "tests": tests}

    # ---- 乾燥時間（Dry Time；水性的類型）----
    if raw.get("dry"):
        dry = raw["dry"]
        _need(dry, "dry", "tests")
        tests = []
        for test in dry["tests"]:
            _need(test, "dry｜tests", "model", "paper", "page", "prints")
            where = f"dry｜{test['model']}｜{test['paper']}｜第 {test['page']} 頁"
            paper = text(test["paper"], where)
            if paper not in crit.dry_papers:
                _fail(where, f"paper 要寫 {'／'.join(crit.dry_papers)}（黃色底材＝牛皮紙，白色底材＝銅板紙）；"
                             f"收到 {paper!r}——別種紙先問使用者")
            prints = []
            for item in test["prints"]:
                if not isinstance(item, (list, tuple)) or len(item) not in (2, 3):
                    _fail(where, f"prints 的每一項要寫成 [標記, 第幾個圖形]（選來當代表的再加「{DRY_PICK}」）：{item!r}")
                mark = text(item[0], where, rf"{re.escape(crit.dry_baseline)}|\d+s",
                            f"標記照紙本寫：{crit.dry_baseline}（Baseline）或秒數（3s、10s…）")
                if len(item) == 3 and str(item[2]) != DRY_PICK:
                    _fail(where, f"prints 的第三項只能寫「{DRY_PICK}」（這個秒數放進報告的那一個）：{item!r}")
                prints.append({"mark": mark, "strip": int(item[1]),
                               "seconds": None if mark == crit.dry_baseline else int(mark[:-1]),
                               **({"pick": True} if len(item) == 3 else {})})
            if not prints:
                _fail(where, "prints 是空的：這一張紙上的每個圖形都要寫")
            numbers = [p["strip"] for p in prints]
            if len(set(numbers)) != len(numbers):
                _fail(where, f"prints 裡有重複的圖形編號：{numbers}")
            tests.append({"model": model(test["model"], where), "paper": paper, "page": int(test["page"]),
                          "prints": prints,
                          **({"date": date(test["date"], where)} if test.get("date") else {}),
                          **{key: text(test[key], f"{where}｜{key}") for key in ("cartridge", "fire") if test.get(key)}})
        out["dry"] = {"tests": tests}

    # ---- Substrate ----
    if raw.get("substrate"):
        sub = raw["substrate"]
        _need(sub, "substrate", "page", "model", "rows", "paper_total")
        fast, slow = crit.substrate_columns
        rows = []
        for n, row in enumerate(sub["rows"], start=1):
            where = f"substrate｜rows 第 {n} 列"
            if (not isinstance(row, list) or len(row) != 3
                    or not all(isinstance(v, int) and 0 <= v <= crit.score_max for v in row[1:])):
                _fail(where, f"要寫成 [材質, {fast} 的分數, {slow} 的分數]，分數是 0–{crit.score_max} 的整數")
            rows.append({"name": text(row[0], where), "fast": row[1], "slow": row[2]})
        totals = sub["paper_total"]
        _need(totals, "substrate｜paper_total", fast, slow)
        out["substrate"] = {
            "page": int(sub["page"]), "model": model(sub["model"], "substrate｜model"), "rows": rows,
            "paper_total": {key: text(totals[key], "substrate｜paper_total", r"\d+/\d+", "照紙本寫成 4/30")
                            for key in (fast, slow)},
            "doc": text(sub["doc"], "substrate｜doc") if sub.get("doc") else None,
            "cartridge": sub.get("cartridge"), "technician": sub.get("technician"),
            "date": date(sub["date"], "substrate｜date") if sub.get("date") else None,
            "temp": sub.get("temp"), "hum": sub.get("hum")}

    # ---- Continuous Printing ----
    if raw.get("cp"):
        cp = raw["cp"]
        _need(cp, "cp", "tests")
        tests = []
        for test in cp["tests"]:
            _need(test, "cp｜tests", "model", "temp", "rate", "pages", "picks")
            where = f"cp｜第 {test['pages']} 頁"
            number = lambda v, w=where: text(v, w, r"\d{8}", "計數號碼是 8 位數，要加引號")
            picks = []
            for pick in test["picks"]:
                if not isinstance(pick, list) or len(pick) != 3:
                    _fail(where, f"取樣要寫成 [號碼, 頁, 第幾個]：{pick!r}")
                ref = pick[2]
                if isinstance(ref, dict):                # 沒被偵測到的圖形用千分座標切；判反正倒的加 flip
                    if "box" not in ref and "strip" not in ref:
                        _fail(where, f"取樣的第三項寫成 {{…}} 時要有 box（千分座標）或 strip（第幾個圖形）：{pick!r}")
                else:
                    ref = int(ref)
                picks.append({"number": number(pick[0]), "page": int(pick[1]), "ref": ref})
            weight = test.get("weight")
            if weight:
                _need(weight, f"{where}｜weight", "start", "end", "used")
                unit = weight.get("unit")
                weight = {key: text(weight[key], f"{where}｜weight", r"\d+\.\d\d|待確認", "重量照紙本寫到小數 2 位")
                          for key in ("start", "end", "used")}
                if unit:                                 # 紙本有寫單位（g）才寫
                    weight["unit"] = text(unit, f"{where}｜weight｜unit")
            tests.append({
                "model": model(test["model"], where), "temp": text(test["temp"], where),
                "hum": text(test["hum"], where) if test.get("hum") else None,
                "rate": text(test["rate"], where, r"\d+S\d+P", "噴印速度照紙本寫成 1S3P（1 秒 3 次）"),
                "pages": pages_of(test["pages"], where),
                "cartridge": test.get("cartridge") or None,
                "date": date(test["date"], where) if test.get("date") else None,
                "weight": weight or None, "picks": picks, "short": bool(test.get("short")),
                "marks": {number(k): text(v, where) for k, v in (test.get("marks") or {}).items()},
                "before": {number(k): text(v, where) for k, v in (test.get("before") or {}).items()},
                # 使用者 2026-12-17 的取樣規則：擦拭／抽墨取和標註同一頁最工整的圖——shown＝{紙本標註的號碼: 報告上代表它的號碼}
                # （沒寫＝就是標註的號碼本身）；mark_pages＝寫了擦拭／抽墨字眼的頁（擦拭前不取這些頁）
                "shown": {number(k): number(v) for k, v in (test.get("shown") or {}).items()},
                "mark_pages": sorted(int(page) for page in (test.get("mark_pages") or [])),
                # span＝紙上的最小筆數、最大筆數（2026-12-17 起取樣不一定取到最小、最大那一張：筆數照這裡算）
                **({"span": [number(v) for v in test["span"]]} if test.get("span") else {}),
                # 紙本另外寫的（沒寫就省略）：fire＝這一組自己的噴印參數（和 models 的不一樣時）。
                # 製造日期（MFG）不用寫進報告（使用者 2026-12-11），所以沒有這個欄位。
                **({"fire": text(test["fire"], f"{where}｜fire")} if test.get("fire") else {})})
        out["cp"] = {"tests": tests}

    # ---- 防水測試（Waterproof；使用者 2026-12-22）----
    if raw.get("waterproof"):
        wp = raw["waterproof"]
        _need(wp, "waterproof", "tests")
        if not isinstance(wp["tests"], list) or not wp["tests"]:
            _fail("waterproof｜tests", "要寫成清單：一個機型一組（model、sheets…）")
        tests = []
        for test in wp["tests"]:
            _need(test, "waterproof｜tests", "model", "sheets")
            where = f"waterproof｜{test['model']}"
            if not isinstance(test["sheets"], list) or not test["sheets"]:
                _fail(where, "sheets 要寫成清單：一張紙本一項 {time, page, before, after}")
            sheets = []
            for sheet in test["sheets"]:
                _need(sheet, where, "time", "page")
                here = f"{where}｜第 {sheet['page']} 頁"
                extra = sorted(set(sheet) - {"time", "page", "before", "after"})
                if extra:
                    _fail(here, f"不認得的欄位 {'、'.join(extra)}（可以寫的：time、page、before、after）")
                time = _soak_time(sheet["time"], here, crit.wp_initial)
                values = {key: _od_values(sheet[key], f"{here}｜{key}") for key in ("before", "after") if sheet.get(key)}
                if time == crit.wp_initial:
                    # 另外的 Initial 紙本：還沒有泡水，只有一組讀值（寫在 before）
                    if "before" not in values or "after" in values:
                        _fail(here, f"{crit.wp_initial} 的紙本還沒有泡水：讀值寫在 before（不寫 after）")
                elif "after" not in values:
                    _fail(here, f"{time} 的紙本要寫 after（浸水後的 C／M／Y／K）；這一張另外寫著浸水前的讀值時寫在 before")
                sheets.append({"time": time, "page": int(sheet["page"]), **values})
            pages = [sheet["page"] for sheet in sheets]
            if len(set(pages)) != len(pages):
                _fail(where, f"sheets 裡有重複的頁：{pages}（一張紙本一項）")
            tests.append({"model": model(test["model"], where), "sheets": sheets,
                          **({"date": date(test["date"], where)} if test.get("date") else {}),
                          **{key: text(test[key], f"{where}｜{key}")
                             for key in ("temp", "hum", "cartridge", "fire") if test.get(key)}})
        models = [test["model"] for test in tests]
        if len(set(models)) != len(models):
            _fail("waterproof｜tests", f"同一個機型寫了兩組（{'、'.join(models)}）：同一個機型的紙本寫在同一組的 sheets"
                                       "（同一個時間有好幾張時取平均）；真的是分開的兩組測試時先問使用者怎麼呈現")
        out["waterproof"] = {"tests": tests}

    # ---- Shelf Life ----
    if raw.get("shelf_life"):
        shelf = raw["shelf_life"]
        _need(shelf, "shelf_life", "base", "ages", "carts", "tests")
        ages = [text(a, "shelf_life｜ages", r"\d+m", "老化時間照紙本寫成 4m") for a in shelf["ages"]]
        carts = [text(c, "shelf_life｜carts") for c in shelf["carts"]]
        tests = []
        for n, row in enumerate(shelf["tests"], start=1):
            where = f"shelf_life｜tests 第 {n} 列"
            if not isinstance(row, list) or len(row) != 8:
                _fail(where, "要寫成 [老化時間, 機型, 第幾隻卡匣, 頁, Testing Date, Temperature, Humidity, "
                             f"[{times} 個 OK／NG]]")
            age, name, cart, page, day, temp, hum, result = row
            if age not in ages:
                _fail(where, f"老化時間 {age!r} 沒有列在 ages")
            if not isinstance(cart, int) or not 1 <= cart <= len(carts):
                _fail(where, f"第幾隻卡匣要寫 1–{len(carts)}：{cart!r}")
            tests.append({"age": age, "model": model(name, where), "cart": carts[cart - 1], "page": int(page),
                          "date": date(day, where), "temp": text(temp, where), "hum": text(hum, where),
                          "result": _results(result, where, times)})
        strips = {int(page): [int(s) for s in numbers] for page, numbers in (shelf.get("strips") or {}).items()}
        extra = {}
        for page, items in (shelf.get("extra") or {}).items():
            for item in items:
                if not isinstance(item, list) or len(item) != 3 or item[2] not in ("OK", "NG"):
                    _fail(f"shelf_life｜extra｜{page}", f"要寫成 [位置, 第幾條噴印, 直線判定 OK／NG]：{item!r}")
            extra[int(page)] = [{"where": text(i[0], "shelf_life｜extra"), "strip": int(i[1]), "verdict": i[2]}
                                for i in items]
        out["shelf_life"] = {"base": text(shelf["base"], "shelf_life｜base"), "ages": ages, "carts": carts,
                             "tests": tests, "strips": strips, "extra": extra}
    check_pages(out)
    return out


def referenced_pages(readings: dict[str, Any]) -> dict[str, set[int]]:
    """各測試項目實際用到的頁：``{項目: {頁碼}}``。連續噴印的每個噴印條件算它整段的取樣紙。"""
    used: dict[str, set[int]] = {key: set() for key in TEST_KEYS}
    if "od" in readings:
        od = readings["od"]                     # 一吋的表單一個機型一張（sheets）
        used["od"].update(sheet["page"] for sheet in od["sheets"]) if "sheets" in od else used["od"].add(od["page"])
    for cond in readings.get("decap", {}).get("conditions", []):
        for test in cond["tests"].values():     # 一吋的表單一組好幾張（pages）
            used["decap"].update(test["pages"] if "pages" in test else [test["page"]])
        used["decap"].update(item["page"] for item in cond["extra"])
    for test in readings.get("wf", {}).get("tests", []):
        used["wf"].add(test["page"])
    if "substrate" in readings:
        used["substrate"].add(readings["substrate"]["page"])
    for test in readings.get("dry", {}).get("tests", []):
        used["dry"].add(test["page"])
    for test in readings.get("cp", {}).get("tests", []):
        used["cp"].update(test["pages"])
        used["cp"].update(pick["page"] for pick in test["picks"])
    for test in readings.get("waterproof", {}).get("tests", []):
        used["waterproof"].update(sheet["page"] for sheet in test["sheets"])    # 不畫進圖的時間點（30H）也讀過、記下來了
    for test in readings.get("shelf_life", {}).get("tests", []):
        used["shelf_life"].add(test["page"])
    return used


def check_pages(readings: dict[str, Any], total: int | None = None) -> None:
    """頁面分類和各項目用到的頁要對得上：

    * 每個項目用到的頁，都要在 ``pages`` 裡分到同一個項目；
    * 分到某個項目的頁，都要被那個項目用到——沒有用到的要列在 ``unused`` 並寫原因；
    * ``total`` 有給時（掃描檔的總頁數），每一頁都要有分類。
    """
    page_map: dict[int, str] = readings["pages"]
    used = referenced_pages(readings)
    for key, pages in used.items():
        for page in sorted(pages):
            kind = page_map.get(page)
            if kind is None:
                _fail("pages", f"第 {page} 頁用在 {key}，但 pages 裡沒有它的分類")
            if kind != key:
                _fail("pages", f"第 {page} 頁用在 {key}，但 pages 把它分到 {kind}")
    for page, kind in page_map.items():
        if kind == "skip":
            if page not in readings["unused"]:
                _fail("unused", f"第 {page} 頁寫了 skip（不放進報告），要在 unused 寫原因")
            continue
        if kind not in readings:
            _fail("pages", f"第 {page} 頁分到 {kind}，但讀數檔裡沒有 {kind} 這一段")
        if page not in used[kind] and page not in readings["unused"]:
            _fail("unused", f"第 {page} 頁分到 {kind}，但沒有用在報告裡：漏了就補上，確定不用就在 unused 寫原因")
    for page in readings["unused"]:
        if page not in page_map:
            _fail("unused", f"第 {page} 頁沒有列在 pages")
    if total is not None:
        missing = [page for page in range(1, total + 1) if page not in page_map]
        if missing:
            _fail("pages", f"掃描檔共 {total} 頁，還沒有分類的頁：{_ranges(missing)}")
        beyond = [page for page in page_map if page > total]
        if beyond:
            _fail("pages", f"掃描檔只有 {total} 頁，pages 卻寫到第 {max(beyond)} 頁")


def _ranges(pages: Iterable[int]) -> str:
    from .classify import page_ranges

    return page_ranges(list(pages))


def pages_by_test(readings: dict[str, Any]) -> dict[str, list[int]]:
    """``{項目: [頁碼]}``（依 pages 的分類；檔案資訊用）。"""
    out: dict[str, list[int]] = {}
    for page, kind in readings["pages"].items():
        out.setdefault(kind, []).append(page)
    return out


__all__ = ["READINGS", "SCHEMA", "TEST_KEYS", "PAGE_KINDS", "UNREAD", "EACH_MARK", "EACH_MARK_BEFORE",
           "ReadingsError", "load_readings", "normalize",
           "referenced_pages", "check_pages", "pages_by_test", "pages_of", "text", "date"]
