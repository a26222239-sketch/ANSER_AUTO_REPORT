"""由紙本讀數（readings.yaml）產生報告規格（spec.json）——ANSER 墨水測試報告的固定邏輯。

每份報告都走同一段程式：結論怎麼算、每一頁放什麼、表格怎麼排、哪些數字要互相核對，全部寫在這裡。
同一份讀數永遠得到同一份規格；規則改了就改這個檔案（並更新 ``templates/ANSER公司範本/format.yaml`` 的 ``rules``），
不要在個別報告裡另外寫程式。

頁序（使用者確認）：封面 → 結論 → Resolution｜Optical Density → Decap Time｜結果總表 → Decap Time｜各溫度
→ Working Frequency｜各機型 → Substrate → Continuous Printing｜各噴印條件 → Shelf Life → 測試總覽 → 結束。
沒有做的測試項目，對應的頁與結論表的列都不出現。

核對（對不上就停下來，訊息會說明要向使用者回報什麼）：

* Decap Time＝判定為 OK 的最高 Testing Time；OD＝該解析度所有讀值的最高值；
* Working Frequency＝QR code＋一維碼（第四個等級）達 B 以上的最高頻率；
* Substrate 附著的材質數（3 分以上）要和紙本手寫的合計一致；
* 連續噴印：消耗重量＝初始 − 結束、擦拭前後的計數相差不超過 200、取樣的數目、濕度與溫度的對應；
* Shelf life：老化卡匣的 Decap Time 比原有（室溫）短＝變差；shelf life 幾個月；
* 讀數檔的 ``expect``（人工核對過的結論數值）要和算出來的一樣。
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable

from .classify import page_ranges
from .counts import WIPE_GAP
from .job import JobError

LOGIC = "2026-12-10.17"     # 排法的版本（日期.報告第幾版確認的排法）：寫進檔案資訊，之後查得到是用哪一版邏輯做的
TIMES = ["BASELINE", "1 MIN", "5 MIN", "10 MIN", "15 MIN", "20 MIN", "30 MIN", "60 MIN", "120 MIN"]
# 結論頁的欄：兄弟機種合併在同一欄（使用者 2026-12-10：U2 ProS 與 U2 Smart）
SIBLINGS = (("U2 ProS", "U2 Smart"),)
PANEL_X, PANEL_W = "20.25cm", "11.01cm"
GRADE_TEXT = [("A", "清楚且可辨識", "ok"), ("B", "較模糊但仍可辨識", "warn"), ("C", "模糊且不可辨識", "ng")]
ADHERE = 3                  # 附著分數 3 分以上才算附著
# 連續噴印的濕度（使用者 2026-12-10）：紙本沒寫濕度時依溫度寫；紙本有寫的要和這個一致
CP_HUMIDITY = {"35°C": "50%", "25°C": "70%", "15°C": "30%"}
CP_PER_SLIDE, CP_LIMIT = 8, 16
PENDING = "待確認"
SUMMARY_ROWS = 13           # 結論表一頁最多放幾列
IMAGE_SIZES = {"decap_front": ["3.9cm", "1.18cm"], "od_full": ["14.4cm", "1.35cm"],
               "wf_full": ["7.1cm", "1.0cm"], "count": ["5.4cm", "2.7cm"]}


class ComposeError(JobError):
    """讀數對不上、或遇到排法還沒有定義的情況（訊息會直接印給操作的人看）。"""


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ComposeError(message)


def u2_params(paper: str) -> str:
    """U2 系列的噴印參數：不論紙本怎麼寫，一律寫成「數字＋逗點＋空格」（使用者 2026-12-10）。"""
    return ", ".join(re.findall(r"\d+", paper))


def fire_text(model: str, paper: str) -> str:
    return u2_params(paper) if model.startswith("U2") else paper


def speed(paper: str) -> str:
    """噴印速度的寫法（使用者 2026-12-10）：紙本「1S3P」＝1 秒噴印 3 次 →「3P/1s」；3 秒噴印 1 次（3S1P）→「1P/3s」。"""
    match = re.fullmatch(r"(\d+)S(\d+)P", paper)
    _require(match, f"看不懂的噴印速度寫法：{paper!r}（先問使用者）")
    seconds, prints = match.groups()
    return f"{prints}P/{seconds}s"


def decap_time(result: list[str]) -> str:
    """Decap Time＝這個測試判定為 OK 的最高時間（使用者 2026-12-09 的定義）。"""
    ok = [TIMES[i] for i, r in enumerate(result) if r == "OK"]
    return ok[-1] if ok else "—"


def key(text: str, size: int) -> dict[str, Any]:
    """結論數值：粗體＋品牌色。"""
    return {"text": text, "tone": "key", "font_size": size}


def short_dates(dates: list[str]) -> str:
    """["2025.12.2", "2025.12.3"] → "2025.12.2／12.3"（同一年只寫一次）。"""
    first, *rest = dates
    return "／".join([first] + [d[5:] if d[:5] == first[:5] else d for d in rest])


def _date_key(day: str) -> tuple[int, ...]:
    return tuple(int(x) for x in day.split("."))


class Composer:
    """一份讀數 → 一份規格。每個測試項目一個方法；沒有做的項目回傳空的清單。"""

    def __init__(self, readings: dict[str, Any]):
        self.r = r = readings
        self.ink = r["ink"]
        self.cartridge, self.batch, self.tech = r.get("cartridge"), r.get("ink_batch"), r.get("technician")
        self.fire = {model: fire_text(model, paper) for model, paper in r["models"].items()}
        self.od = r.get("od")
        self.decap = (r.get("decap") or {}).get("conditions", [])
        self.wf = r.get("wf")
        self.sub = r.get("substrate")
        self.cp = [dict(test) for test in (r.get("cp") or {}).get("tests", [])]
        self.shelf = r.get("shelf_life")
        self.none = {"text": "—", "tone": "muted"}
        # Decap 測試的機型（依 models 的順序）
        seen = {model for cond in self.decap for model in cond["tests"]}
        self.models = [model for model in r["models"] if model in seen]
        for cond in self.decap:
            _require(list(cond["tests"]) == self.models or set(cond["tests"]) == set(self.models),
                     f"Decap {cond['label']} 測的機型（{'、'.join(cond['tests'])}）和其他溫度不一樣："
                     "結果總表怎麼排先問使用者")
        # 結論頁的欄：一個機型一欄，兄弟機種合併
        self.columns: list[tuple[str, list[str]]] = []
        for model in r["models"]:
            group = next((list(g) for g in SIBLINGS if model in g), [model])
            members = [m for m in group if m in r["models"]]
            if not any(members == existing for _, existing in self.columns):
                self.columns.append(("／".join(members), members))
        self._check_cp()
        self._check_shelf()

    # ---------------------------------------------------------- 共用
    def values(self, found: dict[str, Any]) -> list[dict[str, Any]]:
        """結論表每一欄一格：有測的寫結論數值（粗體加顏色），沒有測的寫「—」。兄弟機種在同一欄。"""
        cells = []
        for title, members in self.columns:
            got = [found[m] for m in members if m in found]
            # 同一列兩個兄弟機種都有數值時怎麼寫，使用者還沒有指定：遇到時先問
            _require(len(got) <= 1, f"結論表「{title}」這一欄同一列有兩個機型的數值（{found}）：怎麼寫先問使用者")
            if not got:
                cells.append({"text": "—", "tone": "muted"})
            else:
                cells.append(got[0] if isinstance(got[0], dict) else key(got[0], 17))
        return cells

    def _two_models(self, what: str) -> None:
        _require(len(self.models) == 2,
                 f"{what}的版面目前只定義了 2 個機型並排（這份讀數有 {len(self.models)} 個："
                 f"{'、'.join(self.models) or '無'}）：先向使用者提案版面")

    # ---------------------------------------------------------- OD
    def od_groups(self) -> list[tuple[str, list[str]]]:
        """一種解析度一個值：括號前的文字相同的列合併（300 x 400 的 Single left／right 合併；使用者 2026-12-09）。"""
        groups: dict[str, list[str]] = {}
        for row in self.od["rows"]:
            names = groups.setdefault(row["condition"].split(" (")[0].strip(), [])
            if row["condition"] not in names:
                names.append(row["condition"])
        return list(groups.items())

    def od_value(self, names: list[str]) -> str:
        """OD 值＝該解析度所有讀值的最高值，不分 1st／Recovery（使用者 2026-12-09）。"""
        readings = [v for row in self.od["rows"] if row["condition"] in names for v in row["values"]]
        return max(readings, key=float)

    # ---------------------------------------------------------- Working Frequency
    def working_frequency(self, test: dict[str, Any]) -> str:
        """Working Frequency＝QR code＋一維碼（第四個等級）達 B 以上的最高頻率（使用者 2026-12-09 確認）。"""
        freqs = self.wf["freqs"]
        passed = [i for i, grades in enumerate(test["grades"]) if grades[3] in "AB"]
        _require(passed == list(range(len(passed))),
                 f"Working Frequency｜{test['model']}：有頻率沒達標、更高的頻率又達標"
                 f"（達標：{'、'.join(freqs[i] for i in passed)}）——怎麼寫先問使用者")
        return freqs[passed[-1]] if passed else "—"

    # ---------------------------------------------------------- Substrate
    def adhesion(self, column: str) -> str:
        """附著的材質數／測試的材質數；和紙本手寫的合計對不上就停下來。"""
        field = "fast" if column == "3 sec" else "slow"
        rows = self.sub["rows"]
        text = f"{sum(1 for row in rows if row[field] >= ADHERE)}/{len(rows)}"
        paper = self.sub["paper_total"][column]
        _require(text == paper, f"Substrate｜{column}：自己數的附著材質數是 {text}，紙本手寫的合計是 {paper}——"
                                "不一致，停下來向使用者回報（不要自行改任何一邊）")
        return text

    # ---------------------------------------------------------- 連續噴印
    def _check_cp(self) -> None:
        for test in self.cp:
            where = f"連續噴印｜第 {page_ranges(test['pages'])} 頁"
            _require(test["temp"] in CP_HUMIDITY,
                     f"{where}：溫度 {test['temp']} 的濕度使用者還沒有說明（已知 {CP_HUMIDITY}）：先問使用者")
            _require(test["hum"] in (None, CP_HUMIDITY[test["temp"]]),
                     f"{where}：紙本寫的濕度 {test['hum']} 和 {test['temp']} 應有的 {CP_HUMIDITY[test['temp']]} 不一致：先問使用者")
            test["hum"] = test["hum"] or CP_HUMIDITY[test["temp"]]
            speed(test["rate"])
            numbers = [pick["number"] for pick in test["picks"]]
            _require(len(numbers) <= CP_LIMIT, f"{where}：取樣超過 {CP_LIMIT} 個（先問使用者）")
            required = 2 + len(test["marks"]) + len(test["before"])     # 最小、最大、標註與它前一個
            full = min(CP_LIMIT, max(CP_PER_SLIDE, -(-required // CP_PER_SLIDE) * CP_PER_SLIDE))
            # 可取的圖不夠時只取可取的數量（使用者 2026-12-10），其餘都要剛好補滿
            _require(len(numbers) == full or (test["short"] and required <= len(numbers) < full),
                     f"{where}：取樣應該有 {full} 個（一定要取的 {required} 個），讀數檔寫了 {len(numbers)} 個；"
                     "可取的圖真的不夠時加 short: true")
            _require(numbers == sorted(numbers), f"{where}：取樣要依號碼由小到大排")
            _require(set(test["marks"]) | set(test["before"]) <= set(numbers),
                     f"{where}：marks／before 裡的號碼要出現在 picks")
            for mark in test["marks"]:          # 擦拭前與擦拭後相差超過 200 視為異常（使用者 2026-12-10）
                before = max((int(n) for n in test["before"] if int(n) < int(mark)), default=None)
                _require(before is not None and int(mark) - before <= WIPE_GAP,
                         f"{where}：{mark} 和擦拭前 {before} 相差超過 {WIPE_GAP}——可能少掃了取樣紙，先向使用者回報")
            weight = test["weight"]
            if weight and PENDING not in weight.values():   # 消耗重量自己算一次，和紙本寫的核對
                used = f"{float(weight['start']) - float(weight['end']):.2f}"
                _require(used == weight["used"],
                         f"{where}：{weight['start']} − {weight['end']} ＝ {used}，紙本寫的消耗重量是 {weight['used']}——"
                         "對不上，停下來向使用者回報（回覆之前三個重量寫「待確認」）")

    @staticmethod
    def cp_condition(test: dict[str, Any]) -> str:
        climate = f"{test['temp']}／{test['hum']}" if test["hum"] else test["temp"]
        return f"{climate}｜{speed(test['rate'])}"

    @staticmethod
    def used_weight(test: dict[str, Any]) -> Decimal:
        _require(test["weight"] and test["weight"]["used"] != PENDING,
                 f"連續噴印｜第 {page_ranges(test['pages'])} 頁的重量還沒確認：先問使用者")
        return Decimal(test["weight"]["used"])

    def cp_lowest(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        low = min(tests, key=self.used_weight)
        _require(sum(self.used_weight(t) == self.used_weight(low) for t in tests) == 1,
                 "連續噴印：最低噴印重量有兩個條件一樣——怎麼寫先問使用者")
        return low

    def cp_average(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        total = sum(self.used_weight(t) for t in tests)
        return key(str((total / len(tests)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), 17)

    def cp_lowest_cell(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        low = self.cp_lowest(tests)
        return {"text": [{"text": low["weight"]["used"], "tone": "key", "font_size": 17},
                         {"text": self.cp_condition(low), "font_size": 11}]}

    def cp_lowest_count(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        # 最後一個取樣就是最大計數（要確認是紙上真正的最後一筆）
        return key(f"{int(self.cp_lowest(tests)['picks'][-1]['number']):,} 筆", 17)

    @staticmethod
    def cp_wipes(tests: list[dict[str, Any]]) -> dict[str, Any]:
        return key(f"{sum(1 for t in tests for v in t['marks'].values() if v == '擦拭')} 次", 17)

    def cp_rows(self) -> list[tuple[str, Callable[[list[dict[str, Any]]], dict[str, Any]]]]:
        """結論的連續噴印合併成 4 列（使用者 2026-12-10 看過第十六版後）。"""
        return [("平均噴印重量", self.cp_average), ("最低噴印重量", self.cp_lowest_cell),
                ("最低噴印重量的筆數", self.cp_lowest_count), ("擦拭次數（合計）", self.cp_wipes)]

    # ---------------------------------------------------------- Shelf life
    def _check_shelf(self) -> None:
        shelf = self.shelf
        if not shelf:
            return
        self.sl_base = next((cond for cond in self.decap if cond["label"] == shelf["base"]), None)
        _require(self.sl_base, f"Shelf life 要和原有的 Decap｜{shelf['base']} 比較，但讀數檔沒有這個溫度的 Decap：先問使用者")
        seen = {test["model"] for test in shelf["tests"]}
        self.sl_models = [model for model in self.r["models"] if model in seen]
        for model in self.sl_models:
            _require(model in self.sl_base["tests"],
                     f"Shelf life 的機型 {model} 沒有測過 Decap｜{shelf['base']}：比較的基準先問使用者")
        combos = {(t["age"], t["model"], t["cart"]) for t in shelf["tests"]}
        expected = len(shelf["ages"]) * len(self.sl_models) * len(shelf["carts"])
        _require(len(combos) == len(shelf["tests"]) == expected,
                 f"Shelf life 應該有 {expected} 張紙本（老化時間 × 機型 × 卡匣），讀數檔寫了 {len(shelf['tests'])} 張"
                 f"（不重複的 {len(combos)} 張）：缺的或重複的先向使用者確認")

    def sl_test(self, age: str, model: str, cart: str) -> dict[str, Any]:
        return next(t for t in self.shelf["tests"] if (t["age"], t["model"], t["cart"]) == (age, model, cart))

    @staticmethod
    def sl_time(test: dict[str, Any]) -> str:
        return decap_time(test["result"])

    def sl_base_time(self, model: str) -> str:
        return decap_time(self.sl_base["tests"][model]["result"])

    def sl_worse(self, test: dict[str, Any]) -> bool:
        """老化後的 Decap Time 比原有的（同一個機型、室溫）短＝變差（使用者 2026-12-10 確認）。"""
        aged, base = self.sl_time(test), self.sl_base_time(test["model"])
        _require(aged != "—" and base != "—", "Shelf life：連 BASELINE 都 NG——怎麼比較先問使用者")
        return TIMES.index(aged) < TIMES.index(base)

    def sl_months(self, model: str) -> int:
        """一個機型的 shelf life（月）＝從最短的老化時間連續算起，每隻卡匣的 Decap 都沒有變差的最長老化時間。"""
        ages, carts = self.shelf["ages"], self.shelf["carts"]
        kept = [not any(self.sl_worse(self.sl_test(age, model, cart)) for cart in carts) for age in ages]
        n = kept.index(False) if False in kept else len(kept)
        _require(n > 0, f"Shelf life｜{model} 最短的老化時間就變差：shelf life 怎麼寫先問使用者")
        _require(not any(kept[n:]), f"Shelf life｜{model} 變差之後、更長的老化時間又沒有變差：shelf life 怎麼寫先問使用者")
        return int(ages[n - 1].rstrip("m"))

    def shelf_life(self) -> str:
        """這個產品的 shelf life：只寫一個值，各機型取較短的（使用者 2026-12-10）。"""
        return f"{min(self.sl_months(m) for m in self.sl_models)} 個月"

    # ---------------------------------------------------------- 結論數值（核對與紀錄用）
    def dates(self) -> list[str]:
        days = [self.od["date"]] if self.od and self.od["date"] else []
        days += [self.sub["date"]] if self.sub and self.sub["date"] else []
        days += [cond["date"] for cond in self.decap if cond["date"]]
        days += [test["date"] for test in self.cp if test["date"]]
        days += [test["date"] for test in (self.shelf or {}).get("tests", [])]
        return days

    def date_range(self) -> str | None:
        days = self.dates()
        if not days:
            return None
        first, last = min(days, key=_date_key), max(days, key=_date_key)
        return first if first == last else short_dates([first, last]).replace("／", "–")

    def conclusions(self) -> dict[str, str]:
        """報告上的結論數值（名稱 → 數值）：每次 compose 都印出來，並和讀數檔的 ``expect`` 核對。"""
        out: dict[str, str] = {}
        if self.date_range():
            out["Testing Date"] = self.date_range()
        if self.od:
            for label, names in self.od_groups():
                out[f"Optical Density｜{label}"] = self.od_value(names)
        for cond in self.decap:
            for model in self.models:
                out[f"Decap Time｜{cond['label']}｜{model}"] = decap_time(cond["tests"][model]["result"])
        if self.wf:
            for test in self.wf["tests"]:
                out[f"Working Frequency｜{test['model']}"] = self.working_frequency(test)
        if self.sub:
            for column in ("3 sec", "60 sec"):
                out[f"Substrate｜{column}"] = self.adhesion(column)
        if self.cp:
            low = self.cp_lowest(self.cp)
            out["Continuous Printing｜平均噴印重量"] = self.cp_average(self.cp)["text"]
            out["Continuous Printing｜最低噴印重量"] = f"{low['weight']['used']}（{self.cp_condition(low)}）"
            out["Continuous Printing｜最低噴印重量的筆數"] = self.cp_lowest_count(self.cp)["text"]
            out["Continuous Printing｜擦拭次數（合計）"] = self.cp_wipes(self.cp)["text"]
        if self.shelf:
            for test in self.shelf["tests"]:
                verdict = "變差" if self.sl_worse(test) else "未變差"
                out[f"Shelf Life｜{test['age']}｜{test['model']}｜{test['cart']}"] = f"{self.sl_time(test)}（{verdict}）"
            out["Shelf Life"] = self.shelf_life()
        return out

    # ---------------------------------------------------------- 封面
    def cover(self) -> dict[str, Any]:
        first = [f"Cartridge {self.cartridge}" if self.cartridge else None,
                 f"Ink batch {self.batch}" if self.batch else None]
        second = [f"Testing Date {self.date_range()}" if self.date_range() else None,
                  f"Technician：{self.tech}" if self.tech else None]
        lines = ["｜".join(p for p in parts if p) for parts in (first, second)]
        return {"type": "封面", "fields": {"標題": f"{self.ink}\n墨水測試報告",
                                          "副標題": "\n".join(line for line in lines if line)}}

    # ---------------------------------------------------------- 結論（封面後的第一頁：整份報告的總結）
    def conclusion(self) -> list[dict[str, Any]]:
        """一張合併的表格：表頭是墨水名稱，一個測試項目一組列；項目之間畫分組線。"""
        header = [
            [{"text": "測試項目", "colspan": 2, "rowspan": 2},
             {"text": self.ink, "colspan": len(self.columns), "font_size": 17}],
            [title for title, members in self.columns],
        ]
        groups: list[list[list[Any]]] = []
        if self.od:
            od_groups = self.od_groups()
            groups.append([
                ([{"text": "Optical Density", "rowspan": len(od_groups)}] if i == 0 else [])
                + [{"text": label, "tone": "sub"}] + self.values({self.od["model"]: self.od_value(names)})
                for i, (label, names) in enumerate(od_groups)])
        if self.decap:
            rows = []
            for i, cond in enumerate(self.decap):
                row = [{"text": "Decap Time", "rowspan": len(self.decap)}] if i == 0 else []
                row.append({"text": f"{cond['label']} {cond['temp']}／{cond['hum']}", "tone": "sub"})
                rows.append(row + self.values({m: decap_time(cond["tests"][m]["result"]) for m in self.models}))
            groups.append(rows)
        if self.wf:
            freqs = self.wf["freqs"]
            groups.append([[{"text": "Working Frequency"}, {"text": f"{freqs[0]}–{freqs[-1]}", "tone": "sub"}]
                           + self.values({test["model"]: self.working_frequency(test) for test in self.wf["tests"]})])
        if self.sub:
            groups.append([
                ([{"text": "Substrate", "rowspan": 2}] if i == 0 else [])
                + [{"text": column, "tone": "sub"}] + self.values({self.sub["model"]: self.adhesion(column)})
                for i, column in enumerate(("3 sec", "60 sec"))])
        if self.cp:
            # 所有噴印條件合併成幾列，不要一個條件一列；一個機型一格（兄弟機種在同一欄）
            models = dict.fromkeys(test["model"] for test in self.cp)
            cp_rows = self.cp_rows()
            groups.append([
                ([{"text": "Continuous Printing", "rowspan": len(cp_rows)}] if i == 0 else [])
                + [{"text": label, "tone": "sub"}]
                + self.values({m: make([t for t in self.cp if t["model"] == m]) for m in models})
                for i, (label, make) in enumerate(cp_rows)])
        if self.shelf:
            # Shelf Life 放在最後面；只寫一個值，跨所有機型的欄（使用者 2026-12-10）
            ages = self.shelf["ages"]
            groups.append([[{"text": "Shelf Life"}, {"text": f"{self.shelf['base']}｜{ages[0]}–{ages[-1]}", "tone": "sub"},
                            dict(key(self.shelf_life(), 17), colspan=len(self.columns))]])
        if not groups:
            return []
        body = sum(len(group) for group in groups)
        style = {"header": 2, "col_widths": [5.5, 6.0] + [round(17.7 / len(self.columns), 2)] * len(self.columns),
                 "font_size": 13, "header_font_size": 13, "header_height": "0.75cm",
                 "row_height": "1.1cm" if body <= 11 else "0.9cm", "vrules": list(range(1, 2 + len(self.columns)))}

        def page(title: str, part: list[list[list[Any]]]) -> dict[str, Any]:
            hrules, at = [], 2
            for group in part[:-1]:
                at += len(group)
                hrules.append(at)
            rows = header + [row for group in part for row in group]
            return {"type": "表格頁", "fields": {"標題": title}, "extras": [
                {"box": ["2.05cm", "3.85cm", "29.2cm", "14.2cm"], "table": {"rows": rows, **style, "hrules": hrules}}]}

        if body <= SUMMARY_ROWS:
            return [page("結論", groups)]
        first: list[list[list[Any]]] = []
        while groups and sum(len(g) for g in first) + len(groups[0]) <= SUMMARY_ROWS:
            first.append(groups.pop(0))
        _require(first and groups and sum(len(g) for g in groups) <= SUMMARY_ROWS,
                 f"結論表有 {body} 列，兩頁也放不下：先向使用者提案怎麼排")
        return [page("結論 (1/2)", first), page("結論 (2/2)", groups)]

    # ---------------------------------------------------------- Resolution｜Optical Density
    def od_slides(self) -> list[dict[str, Any]]:
        if not self.od:
            return []
        od = self.od
        rows = [
            [{"text": "Test Conditions", "colspan": 2, "rowspan": 2}, {"text": "Test Pattern", "rowspan": 2},
             {"text": "Optical Density", "colspan": 5}],
            ["C", "M", "Y", "K", "最高值"],
        ]
        groups = self.od_groups()
        conditions = [row["condition"] for row in od["rows"]]
        seen: set[str] = set()
        hrules, at = [], 2
        for label, names in groups:
            size = sum(1 for c in conditions if c in names)
            at += size
            hrules.append(at)
        for i, item in enumerate(od["rows"]):
            label, names = next(group for group in groups if item["condition"] in group[1])
            best = self.od_value(names)
            row: list[Any] = []
            if i == 0 or conditions[i - 1] != item["condition"]:
                run = 1
                while i + run < len(conditions) and conditions[i + run] == item["condition"]:
                    run += 1
                row.append({"text": item["condition"].replace(" (", "\n("), "rowspan": run})
            row.append(item["run"])
            row.append({"page": od["page"], "strip": item["strip"], "part": "full", "size": "od_full"})
            row += [{"text": v, "bold": True} if v == best else v for v in item["values"]]      # 最高值的來源用粗體
            if label not in seen:                                                               # 一種解析度一格：跨它所有的列
                seen.add(label)
                span = sum(1 for c in conditions if c in names)
                _require(all(c in names for c in conditions[i:i + span]),
                         f"OD：同一種解析度（{label}）的列要排在一起")
                row.append({"text": best, "tone": "key", "font_size": 17, "rowspan": span})
            rows.append(row)
        info = [["Ink name", "機型", "Fire Parameter", "Cartridge", "Ink batch", "Testing Date",
                 "Temperature", "Humidity", "Technician"],
                [self.ink, od["model"], self.fire[od["model"]], self.cartridge, self.batch, od["date"], od["temp"],
                 od["hum"], self.tech]]
        return [{"type": "表格頁", "fields": {"標題": "Resolution｜Optical Density"}, "extras": [
            {"box": ["2.05cm", "3.95cm", "29.2cm", "1.7cm"],
             "table": {"rows": info, "col_widths": [3.2, 2.6, 4.9, 3.0, 3.2, 3.2, 3.3, 2.7, 3.1], "font_size": 12}},
            {"box": ["2.05cm", "6.1cm", "29.2cm", "10.75cm"],
             "table": {"rows": rows, "header": 2, "col_widths": [4.0, 2.6, 14.8, 1.45, 1.45, 1.45, 1.45, 2.0],
                       "font_size": 13, "header_height": "0.7cm", "row_height": "1.55cm", "vrules": [3, 7],
                       "hrules": hrules[:-1]}},
        ]}]

    # ---------------------------------------------------------- Decap Time
    def decap_slides(self) -> list[dict[str, Any]]:
        if not self.decap:
            return []
        self._two_models("Decap Time ")
        models, n = self.models, len(self.decap)
        # ---- 結果總表 ----
        head1: list[Any] = [{"text": "Testing Time", "rowspan": 2}]
        head2: list[Any] = []
        for cond in self.decap:
            head1.append({"text": [f"{cond['label']} {cond['temp']}／{cond['hum']}", cond["date"]], "colspan": 2})
            head2 += models
        matrix = [head1, head2]
        for t, time in enumerate(TIMES):
            row: list[Any] = [time]
            for cond in self.decap:
                row += [cond["tests"][m]["result"][t] for m in models]
            matrix.append(row)
        times = [[{"text": "條件", "rowspan": 2}, {"text": "Decap Time", "colspan": 2}], models]
        for cond in self.decap:
            times.append([f"{cond['label']} {cond['temp']}"]
                         + [key(decap_time(cond["tests"][m]["result"]), 15) for m in models])
        slides = [{"type": "表格頁", "fields": {"標題": "Decap Time｜結果總表"}, "extras": [
            {"box": ["2.05cm", "3.95cm", "18.2cm", "12.6cm"],
             "table": {"rows": matrix, "header": 2, "col_widths": [3.8] + [round(14.4 / (2 * n), 2)] * (2 * n),
                       "font_size": 13, "header_font_size": 11, "row_height": "1.12cm",
                       "tones": {"OK": "ok", "NG": "ng"}, "vrules": [1 + 2 * i for i in range(n)]}},
            {"box": ["20.75cm", "3.95cm", "10.5cm", "6cm"],
             "table": {"rows": times, "header": 2, "col_widths": [3.3, 3.6, 3.6], "font_size": 12,
                       "header_font_size": 11, "row_height": "1.1cm", "vrules": [1, 2]}},
        ]}]
        # ---- 一個溫度一頁 ----
        for cond in self.decap:
            head1 = [{"text": "Testing Time", "rowspan": 2}]
            head2 = []
            for model in models:
                head1.append({"text": f"{model}（{self.fire[model]}）", "colspan": 2})
                head2 += ["噴印（前段）", "Conclusion"]
            rows = [head1, head2]
            for t, time in enumerate(TIMES):
                row = [time]
                for model in models:
                    row.append({"page": cond["tests"][model]["page"], "strip": t + 1, "part": "front",
                                "size": "decap_front"})
                    row.append(cond["tests"][model]["result"][t])
                rows.append(row)
            info = [["Ink name", self.ink], ["Cartridge", self.cartridge], ["Ink batch", self.batch],
                    ["Testing Date", cond["date"]], ["Temperature", cond["temp"]], ["Humidity", cond["hum"]],
                    ["Technician", self.tech]]
            extras = [
                {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                 "table": {"rows": rows, "header": 2, "col_widths": [3.3, 4.3, 2.9, 4.3, 2.9], "font_size": 13,
                           "header_font_size": 11, "header_height": "0.68cm", "row_height": "1.38cm",
                           "tones": {"OK": "ok", "NG": "ng"}, "vrules": [1, 3]}},
                {"box": [PANEL_X, "3.9cm", PANEL_W, "5cm"],
                 "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                           "row_height": "0.66cm", "align": ["left", "left"]}},
            ]
            y = 3.9 + 7 * 0.66 + 0.35
            dt = [[model, key(decap_time(cond["tests"][model]["result"]), 17)] for model in models]
            extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3cm"],
                           "table": {"rows": [["機型", "Decap Time"]] + dt, "col_widths": [3.4, 7.61],
                                     "font_size": 12, "header_height": "0.7cm", "row_height": "0.95cm",
                                     "vrules": [1]}})
            y += 0.7 + 2 * 0.95 + 0.35
            if cond["extra"]:
                # 補充噴印（沒有標 re 的）：紙本沒有圈選，表頭寫「直線判定」和紙本的紀錄區分
                ex_rows: list[Any] = [["機型", "手寫標註", "補充噴印（前段）", "直線判定"]]
                for item in cond["extra"]:
                    ex_rows.append([item["model"], item["label"],
                                    {"page": item["page"], "strip": item["strip"], "part": "front",
                                     "size": "decap_front"}, item["verdict"]])
                extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "4cm"],
                               "table": {"rows": ex_rows, "col_widths": [2.1, 2.3, 4.3, 2.31], "font_size": 11,
                                         "header_height": "0.7cm", "row_height": "1.38cm",
                                         "tones": {"OK": "ok", "NG": "ng"}}})
            slides.append({"type": "表格頁", "fields": {"標題": f"Decap Time｜{cond['label']} {cond['temp']}"},
                           "extras": extras})
        return slides

    # ---------------------------------------------------------- Shelf Life
    def shelf_slides(self) -> list[dict[str, Any]]:
        """老化後的卡匣測 Decap，和原有的 Decap（室溫）比較。放在測試項目的最後面（使用者 2026-12-10）。"""
        shelf = self.shelf
        if not shelf:
            return []
        ages, carts, models, base = shelf["ages"], shelf["carts"], self.sl_models, self.sl_base
        _require(len(models) == 2 and len(carts) == 2,
                 f"Shelf Life 的版面目前只定義了 2 個機型 × 2 隻卡匣（這份讀數是 {len(models)} × {len(carts)}）：先向使用者提案版面")
        # 比較頁：列＝原有＋各老化時間，欄＝機型 × 卡匣；比原有短（變差）的格子標紅；最後是每隻卡匣的比較結果與 shelf life
        head = [[{"text": "老化", "rowspan": 2}] + [{"text": f"{m}（{self.fire[m]}）", "colspan": 2} for m in models],
                carts * len(models)]
        base_label = ["原有", f"{shelf['base']} {base['temp']}／{base['hum']}"]
        rows = head + [[{"text": base_label, "tone": "sub"}]
                       + [dict(key(self.sl_base_time(m), 16), colspan=2) for m in models]]
        for age in ages:
            row: list[Any] = [age]
            for model in models:
                for cart in carts:
                    test = self.sl_test(age, model, cart)
                    row.append({"text": self.sl_time(test), "tone": "ng", "font_size": 16} if self.sl_worse(test)
                               else key(self.sl_time(test), 16))
            rows.append(row)
        verdict_row: list[Any] = [{"text": "與原有比較", "tone": "sub"}]
        for model in models:
            for cart in carts:
                worse = any(self.sl_worse(self.sl_test(age, model, cart)) for age in ages)
                verdict_row.append({"text": "變差" if worse else "未變差", "tone": "ng" if worse else "ok"})
        rows.append(verdict_row)
        rows.append([{"text": "Shelf Life", "tone": "sub"},
                     dict(key(self.shelf_life(), 16), colspan=len(models) * len(carts))])
        slides = [{"type": "表格頁", "fields": {"標題": "Shelf Life｜Decap Time 比較"}, "extras": [
            {"box": ["2.05cm", "3.9cm", "29.2cm", "11cm"],
             "table": {"rows": rows, "header": 2, "col_widths": [6.8, 5.6, 5.6, 5.6, 5.6], "font_size": 14,
                       "header_font_size": 12, "header_height": "0.75cm", "row_height": "1.05cm",
                       "vrules": [1, 3], "hrules": [3, 3 + len(ages)]}}]}]
        # 一個老化時間、一個機型一頁：兩隻卡匣並排（和 Decap 各溫度頁同樣的排法）
        for age in ages:
            for model in models:
                tests = [self.sl_test(age, model, cart) for cart in carts]
                head1 = [{"text": "Testing Time", "rowspan": 2}] + [{"text": t["cart"], "colspan": 2} for t in tests]
                rows = [head1, ["噴印（前段）", "Conclusion"] * len(tests)]
                for i, time in enumerate(TIMES):
                    row = [time]
                    for test in tests:
                        strip = shelf["strips"].get(test["page"], range(1, 10))[i]
                        row.append({"page": test["page"], "strip": strip, "part": "front", "size": "decap_front"})
                        row.append(test["result"][i])
                    rows.append(row)
                info = [["Ink name", self.ink], ["機型", model], ["Fire Parameter", self.fire[model]],
                        ["Cartridge", self.cartridge], ["Ink batch", self.batch], ["Technician", self.tech]]
                extras = [
                    {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                     "table": {"rows": rows, "header": 2, "col_widths": [3.3, 4.3, 2.9, 4.3, 2.9], "font_size": 13,
                               "header_font_size": 11, "header_height": "0.68cm", "row_height": "1.38cm",
                               "tones": {"OK": "ok", "NG": "ng"}, "vrules": [1, 3]}},
                    {"box": [PANEL_X, "3.9cm", PANEL_W, "4.2cm"],
                     "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61],
                               "font_size": 11, "row_height": "0.66cm", "align": ["left", "left"]}},
                ]
                y = 3.9 + len(info) * 0.66 + 0.35
                cond_rows = [["卡匣", "Testing Date", "Temp.／Humidity"]]
                cond_rows += [[t["cart"], t["date"], f"{t['temp']}／{t['hum']}"] for t in tests]
                extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "2.2cm"],
                               "table": {"rows": cond_rows, "col_widths": [3.4, 3.6, 4.01], "font_size": 11,
                                         "header_height": "0.7cm", "row_height": "0.7cm", "vrules": [1, 2]}})
                y += 0.7 + 2 * 0.7 + 0.35
                cmp_rows: list[Any] = [["", "Decap Time", "與原有比較"],
                                       [f"原有（{shelf['base']}）", key(self.sl_base_time(model), 15),
                                        {"text": "—", "tone": "muted"}]]
                for test in tests:
                    worse = self.sl_worse(test)
                    cmp_rows.append([test["cart"], key(self.sl_time(test), 15),
                                     {"text": "變差" if worse else "未變差", "tone": "ng" if worse else "ok"}])
                extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3.4cm"],
                               "table": {"rows": cmp_rows, "col_widths": [3.4, 3.8, 3.81], "font_size": 12,
                                         "header_height": "0.7cm", "row_height": "0.85cm", "vrules": [1, 2]}})
                y += 0.7 + 3 * 0.85 + 0.35
                ex_rows: list[Any] = [["卡匣", "位置", "補充噴印（前段）", "直線判定"]]
                for test in tests:
                    for item in shelf["extra"].get(test["page"], []):
                        ex_rows.append([test["cart"], item["where"],
                                        {"page": test["page"], "strip": item["strip"], "part": "front",
                                         "size": "decap_front"}, item["verdict"]])
                if len(ex_rows) > 1:
                    extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "4cm"],
                                   "table": {"rows": ex_rows, "col_widths": [2.4, 2.0, 4.3, 2.31], "font_size": 11,
                                             "header_height": "0.7cm", "row_height": "1.38cm",
                                             "tones": {"OK": "ok", "NG": "ng"}}})
                slides.append({"type": "表格頁", "fields": {"標題": f"Shelf Life｜{model}｜{age}"}, "extras": extras})
        return slides

    # ---------------------------------------------------------- Working Frequency：一個機型一頁
    def wf_slides(self) -> list[dict[str, Any]]:
        if not self.wf:
            return []
        freqs = self.wf["freqs"]
        slides = []
        for test in self.wf["tests"]:
            # 只寫出最高頻率，不寫各頻率的判定欄（使用者 2026-12-09）
            rows: list[Any] = [
                [{"text": "Frequency", "rowspan": 2}, {"text": "噴印", "rowspan": 2}, {"text": "等級", "colspan": 4}],
                ["ABC", ["2 行", "ABC"], ["4 行", "ABC"], ["QR code", "＋一維碼"]],
            ]
            for n, (freq, grades) in enumerate(zip(freqs, test["grades"]), start=1):
                rows.append([freq, {"page": test["page"], "strip": n, "part": "full", "size": "wf_full"}] + list(grades))
            info = [["Ink name", self.ink], ["機型", test["model"]], ["Fire Parameter", self.fire[test["model"]]],
                    ["Frequency", f"{freqs[0]}–{freqs[-1]}"]]
            extras = [
                {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                 "table": {"rows": rows, "header": 2, "col_widths": [2.5, 7.5, 1.75, 1.75, 1.75, 2.45],
                           "font_size": 13, "header_font_size": 11, "header_height": "0.6cm", "row_height": "1.2cm",
                           "tones": {"A": "ok", "B": "warn", "C": "ng"}, "vrules": [2]}},
                {"box": [PANEL_X, "3.9cm", PANEL_W, "3cm"],
                 "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                           "row_height": "0.66cm", "align": ["left", "left"]}},
            ]
            y = 3.9 + len(info) * 0.66 + 0.35
            extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "2cm"],
                           "table": {"rows": [["機型", "Working Frequency"],
                                              [test["model"], key(self.working_frequency(test), 17)]],
                                     "col_widths": [3.4, 7.61], "font_size": 12, "header_height": "0.7cm",
                                     "row_height": "0.95cm", "vrules": [1]}})
            y += 0.7 + 0.95 + 0.35
            legend = [["等級", "說明"]] + [[{"text": grade, "tone": tone}, text] for grade, text, tone in GRADE_TEXT]
            extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3cm"],
                           "table": {"rows": legend, "col_widths": [3.4, 7.61], "font_size": 11,
                                     "header_height": "0.66cm", "row_height": "0.66cm", "first_col": False,
                                     "align": ["center", "left"]}})
            slides.append({"type": "表格頁", "fields": {"標題": f"Working Frequency｜{test['model']}"},
                           "extras": extras})
        return slides

    # ---------------------------------------------------------- Substrate（材質附著）
    def substrate_slides(self) -> list[dict[str, Any]]:
        sub = self.sub
        if not sub:
            return []

        def score(value: int) -> dict[str, Any]:
            return {"text": str(value), "tone": "ok" if value >= ADHERE else "ng"}

        items = sub["rows"]
        half = (len(items) + 1) // 2
        rows: list[Any] = [["No", "Substrates", "3 sec", "60 sec", "No", "Substrates", "3 sec", "60 sec"]]
        for i in range(half):
            row: list[Any] = []
            for index in (i, i + half):
                if index < len(items):
                    item = items[index]
                    row += [{"text": str(index + 1), "tone": "sub"}, {"text": item["name"], "align": "left"},
                            score(item["fast"]), score(item["slow"])]
                else:
                    row += [None, None, None, None]
            rows.append(row)
        info = [["Ink name", self.ink], ["機型", sub["model"]], ["Fire Parameter", self.fire[sub["model"]]],
                ["Cartridge", sub["cartridge"] or self.cartridge], ["Date", sub["date"]], ["Temp.", sub["temp"]],
                ["Humidity", sub["hum"]], ["Technician", sub["technician"] or self.tech], ["文件編號", sub["doc"]]]
        y = 3.9 + len(info) * 0.62 + 0.35
        return [{"type": "表格頁", "fields": {"標題": "Substrate｜材質附著"}, "extras": [
            {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
             "table": {"rows": rows, "col_widths": [1.0, 4.25, 1.8, 1.8, 1.0, 4.25, 1.8, 1.8], "font_size": 12,
                       "header_font_size": 11, "header_height": "0.7cm", "row_height": "0.86cm", "vrules": [4]}},
            {"box": [PANEL_X, "3.9cm", PANEL_W, "6cm"],
             "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                       "row_height": "0.62cm", "align": ["left", "left"]}},
            {"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3cm"],
             "table": {"rows": [["時間", "附著的材質數（3 分以上）"],
                                ["3 sec", key(self.adhesion("3 sec"), 17)], ["60 sec", key(self.adhesion("60 sec"), 17)]],
                       "col_widths": [3.4, 7.61], "font_size": 12, "header_height": "0.7cm", "row_height": "0.95cm",
                       "vrules": [1]}},
        ]}]

    # ---------------------------------------------------------- Continuous Printing：一個噴印條件原則上 1 頁（8 個圖形）
    def cp_slides(self) -> list[dict[str, Any]]:
        def count_cell(test: dict[str, Any], number: str) -> dict[str, Any]:
            """計數欄：紙本有標註的號碼用品牌色，標註寫在號碼下面。"""
            note = test["marks"].get(number) or test["before"].get(number)
            cell: dict[str, Any] = {"text": [number, note] if note else number, "tone": "sub"}
            if number in test["marks"]:
                cell["color"] = "D7000F"
            return cell

        def weight_row(test: dict[str, Any]) -> list[Any]:
            """墨匣重量：紙本的三個數字（相減和紙本的消耗重量對不上時，先寫「待確認」）。"""
            weight = test["weight"]
            if not weight or PENDING in weight.values():
                pending = {"text": PENDING, "tone": "muted"}
                return [pending, pending, pending]
            return [weight["start"], weight["end"], key(weight["used"], 17)]

        slides = []
        for test in self.cp:
            picks = test["picks"]
            chunks = [picks[i:i + CP_PER_SLIDE] for i in range(0, len(picks), CP_PER_SLIDE)]
            for n, chunk in enumerate(chunks, start=1):
                half = (len(chunk) + 1) // 2
                rows: list[Any] = [["計數", "噴印", "計數", "噴印"]]
                for i in range(half):
                    row: list[Any] = []
                    for index in (i, i + half):
                        if index < len(chunk):
                            pick = chunk[index]
                            # 沒被偵測到的圖形（和別的疊在一起）用千分座標切
                            if not isinstance(pick["ref"], dict):
                                ref = {"page": pick["page"], "strip": pick["ref"], "part": "full"}
                            elif "strip" in pick["ref"]:         # {strip: 5, flip: true}：工具把正倒判反的圖形
                                ref = {"page": pick["page"], "part": "full", **pick["ref"]}
                            else:                                # {box: […]}：沒被框到的圖形，用千分座標切
                                ref = {"page": pick["page"], **pick["ref"]}
                            row += [count_cell(test, pick["number"]), {**ref, "size": "count"}]
                        else:
                            row += [None, None]
                    rows.append(row)
                info = [["Ink name", self.ink], ["機型", test["model"]], ["Fire Parameter", self.fire[test["model"]]]]
                if test["cartridge"]:                                   # 紙本沒有寫的不寫
                    info.append(["Cartridge", test["cartridge"]])
                if test["date"]:
                    info.append(["Testing Date", test["date"]])
                info.append(["Temperature", test["temp"]])
                if test["hum"]:
                    info.append(["Humidity", test["hum"]])
                info += [["噴印速度", speed(test["rate"])],
                         ["取樣的計數", f"{picks[0]['number']}–{picks[-1]['number']}"]]
                info_h = len(info) * 0.66 + 0.1          # 紙本寫的項目多時跟著加高
                y = 3.9 + info_h + 0.25
                extras = [
                    {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                     "table": {"rows": rows, "col_widths": [2.75, 6.1, 2.75, 6.1], "font_size": 13,
                               "header_font_size": 11, "header_height": "0.7cm", "row_height": "3.15cm",
                               "first_col": False, "vrules": [2]}},
                    {"box": [PANEL_X, "3.9cm", PANEL_W, f"{info_h:.2f}cm"],
                     "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61],
                               "font_size": 11, "row_height": "0.62cm", "align": ["left", "left"]}},
                    {"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "2cm"],
                     "table": {"rows": [["墨匣初始重量", "噴印結束後的重量", "消耗重量"], weight_row(test)],
                               "col_widths": [3.67, 3.67, 3.67], "font_size": 12, "header_font_size": 11,
                               "header_height": "0.7cm", "row_height": "0.95cm", "first_col": False, "vrules": [2]}},
                ]
                title = f"Continuous Printing｜{test['temp']}｜{speed(test['rate'])}"
                if len(chunks) > 1:                       # 一定要取的超過 8 個、用了第 2 張時才標 (1/2)、(2/2)
                    title += f" ({n}/{len(chunks)})"
                slides.append({"type": "表格頁", "fields": {"標題": title}, "extras": extras})
        return slides

    # ---------------------------------------------------------- 測試總覽（放在最後，結束頁之前）
    def overview_slides(self) -> list[dict[str, Any]]:
        none = self.none
        header = ["測試項目", "條件", "機型", "Fire Parameter", "Temperature", "Humidity", "Testing Date", "掃描頁"]
        groups: list[list[list[Any]]] = []
        if self.od:
            od = self.od
            groups.append([["Resolution／Optical Density", "—", od["model"], self.fire[od["model"]], od["temp"] or none,
                            od["hum"] or none, od["date"] or none, str(od["page"])]])
        if self.decap:
            rows = []
            for cond in self.decap:
                for n, model in enumerate(self.models):
                    first = [{"text": "Decap Time", "rowspan": len(self.models)},
                             {"text": f"{cond['label']}", "rowspan": len(self.models)}] if n == 0 else []
                    # 補充噴印另外掃的頁，併在所屬機型的掃描頁後面
                    pages = [cond["tests"][model]["page"]] + sorted(
                        {item["page"] for item in cond["extra"] if item["model"] == model}
                        - {cond["tests"][model]["page"]})
                    rows.append(first + [model, self.fire[model], cond["temp"], cond["hum"], cond["date"],
                                         "、".join(str(p) for p in pages)])
            groups.append(rows)
        if self.wf:
            tests, freqs = self.wf["tests"], self.wf["freqs"]
            groups.append([
                ([{"text": "Working Frequency", "rowspan": len(tests)},
                  {"text": f"{freqs[0]}–{freqs[-1]}", "rowspan": len(tests)}] if n == 0 else [])
                + [test["model"], self.fire[test["model"]], none, none, none, str(test["page"])]
                for n, test in enumerate(tests)])
        if self.sub:
            sub = self.sub
            groups.append([["Substrate", "3 sec／60 sec", sub["model"], self.fire[sub["model"]], sub["temp"] or none,
                            sub["hum"] or none, sub["date"] or none, str(sub["page"])]])
        cols = {"col_widths": [6.7, 3.6, 2.7, 4.7, 3.2, 2.5, 3.3, 2.5], "font_size": 12, "row_height": "0.84cm"}
        docs = [(name, doc) for name, doc in (("Resolution", (self.od or {}).get("doc")),
                                              ("Decap Time", (self.r.get("decap") or {}).get("doc")),
                                              ("Substrate", (self.sub or {}).get("doc"))) if doc]
        ink_table = {"box": ["2.05cm", "3.9cm", "29.2cm", "1.8cm"],
                     "table": {"rows": [["Ink name", "Cartridge", "Ink batch", "Technician", "文件編號"],
                                        [self.ink, self.cartridge, self.batch, self.tech,
                                         {"text": "｜".join(f"{name}：{doc}" for name, doc in docs) or "—",
                                          "font_size": 11}]],
                               "col_widths": [3.4, 3.4, 3.4, 3.4, 15.6], "font_size": 12}}
        hrules, at = [], 1
        for group in groups[:-1]:
            at += len(group)
            hrules.append(at)
        pages: list[list[dict[str, Any]]] = [[
            ink_table,
            {"box": ["2.05cm", "5.85cm", "29.2cm", "11.6cm"],
             "table": {"rows": [header] + [row for group in groups for row in group], **cols, "vrules": [2],
                       "hrules": hrules}}]]
        if self.cp:                       # 一個噴印條件一列；紙本沒有寫的（日期）寫「—」
            cp_rows = [
                ([{"text": "Continuous Printing", "rowspan": len(self.cp)}] if n == 0 else [])
                + [speed(test["rate"]), test["model"], self.fire[test["model"]], test["temp"], test["hum"] or none,
                   test["date"] or none, page_ranges(test["pages"])]
                for n, test in enumerate(self.cp)]
            pages.append([{"box": ["2.05cm", "3.9cm", "29.2cm", "13.6cm"],
                           "table": {"rows": [header] + cp_rows, **cols, "vrules": [2]}}])
        if self.shelf:                    # 一個老化時間、一個機型一列（兩隻卡匣的溫濕度、日期、掃描頁並列）
            ages, carts, models = self.shelf["ages"], self.shelf["carts"], self.sl_models
            sl_rows = []
            for i, age in enumerate(ages):
                for n, model in enumerate(models):
                    tests = [self.sl_test(age, model, cart) for cart in carts]
                    first = [{"text": "Shelf Life", "rowspan": len(ages) * len(models)}] if i == 0 and n == 0 else []
                    first += [{"text": age, "rowspan": len(models)}] if n == 0 else []
                    sl_rows.append(first + [model, self.fire[model], "／".join(t["temp"] for t in tests),
                                            "／".join(t["hum"] for t in tests),
                                            short_dates([t["date"] for t in tests]),
                                            "、".join(str(t["page"]) for t in tests)])
            cols_2 = {**cols, "col_widths": [4.4, 3.5, 2.5, 4.2, 4.0, 3.0, 4.5, 3.1]}
            pages.append([{"box": ["2.05cm", "3.9cm", "29.2cm", "13.6cm"],
                           "table": {"rows": [header] + sl_rows, **cols_2, "vrules": [2]}}])
        total = len(pages)
        return [{"type": "表格頁",
                 "fields": {"標題": "測試總覽" if total == 1 else f"測試總覽 ({n}/{total})"}, "extras": extras}
                for n, extras in enumerate(pages, start=1)]

    # ---------------------------------------------------------- 整份
    def spec(self) -> dict[str, Any]:
        slides = [self.cover()]
        slides += self.conclusion()
        slides += self.od_slides()
        slides += self.decap_slides()
        slides += self.wf_slides()
        slides += self.substrate_slides()
        slides += self.cp_slides()
        slides += self.shelf_slides()             # Shelf Life 是最後一個測試項目
        slides += self.overview_slides()          # 測試總覽放在最後（結束頁之前）
        slides.append({"type": "結束"})
        return {"title": f"{self.ink} 墨水測試報告",
                "options": {"image_max_dpi": 400, "image_sizes": IMAGE_SIZES},
                "slides": slides}


def compose(readings: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """讀數 → (規格, 結論數值)。讀數檔的 ``expect`` 和算出來的結論數值不一樣時停下來。"""
    composer = Composer(readings)
    found = composer.conclusions()
    problems = []
    for name, value in (readings.get("expect") or {}).items():
        if name not in found:
            problems.append(f"expect 的「{name}」不是這份報告會算出來的結論數值（可用的名稱見 compose 印出的清單）")
        elif found[name] != value:
            problems.append(f"「{name}」算出來是 {found[name]}，讀數檔的 expect 寫 {value}")
    _require(not problems, "結論數值和人工核對過的不一樣（讀數改了、或邏輯改了——確認哪一邊才對，不要直接改 expect）：\n  "
             + "\n  ".join(problems))
    return composer.spec(), found


def spec_text(spec: dict[str, Any]) -> str:
    """規格檔的文字（固定的寫法：同一份規格永遠是同樣的位元組）。"""
    import json

    return json.dumps(spec, ensure_ascii=False, indent=1)


__all__ = ["LOGIC", "TIMES", "ComposeError", "Composer", "compose", "spec_text", "decap_time", "speed", "u2_params",
           "fire_text", "short_dates"]
