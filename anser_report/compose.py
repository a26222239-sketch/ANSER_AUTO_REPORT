"""由紙本讀數（readings.yaml）產生報告規格（spec.json）——ANSER 墨水測試報告的固定邏輯。

每份報告都走同一段程式：結論怎麼算、每一頁放什麼、表格怎麼排、哪些數字要互相核對，全部寫在這裡。
同一份讀數永遠得到同一份規格；規則改了就改這個檔案（並更新 ``templates/ANSER公司範本/format.yaml`` 的 ``rules``），
不要在個別報告裡另外寫程式。

**測試類型**（:mod:`anser_report.testtypes`：溶劑半吋墨匣測試…）決定用哪一套：判斷標準的數值從類型的
``criteria`` 拿（這裡不另外寫死），排法用 ``COMPOSERS`` 登記給這個類型的 Composer，邏輯版本是類型的 ``logic``。
下面的頁序與核對是**溶劑半吋墨匣測試**的（:class:`Composer`）；別的類型不一樣的地方，寫成它自己的 Composer
（繼承、只改不一樣的頁），不要改動已定義的類型。一吋墨匣的連續噴印是大字（單行）：:class:`LargeTextComposer`
只換掉連續噴印頁的取樣表（一欄 6 列）與圖形的固定尺寸。

頁序（使用者 2026-12-16，所有類型都一樣；項目的順序是 :data:`testtypes.REPORT_ORDER`）：封面 → 結論 → OD
→ Decap（結果總表、各溫度）→ Working Frequency → 附著力（Substrate）→ 乾燥時間（Dry Time）→ 連續噴印
→ 防水測試 → 抗 UV 測試 → Shelf Life → 測試總覽 → 結束（封底）。抗 UV 測試還沒有定義（沒有收到過紙本）。
**同一個項目有好幾個溫度時，溫度高的在前**（35°C → 25°C → 15°C）；**連續噴印先看溫度、再看噴印速度**
（同溫度時快的在前：3P/1s → 1P/1s → 1P/3s）——和讀數檔寫的順序（收到紙本的順序）無關。
同一個條件做了好幾組時維持收到紙本的順序（#1、#2…）。沒有做的測試項目，對應的頁與結論表的列都不出現。

核對（對不上就停下來，訊息會說明要向使用者回報什麼）：

* Decap Time＝判定為 OK 的最高 Testing Time；OD＝該解析度所有讀值的最高值；
* Working Frequency＝QR code＋一維碼（第四個等級）達 B 以上的最高頻率；
* Substrate 附著的材質數（3 分以上）要和紙本手寫的合計一致；
* 連續噴印：消耗重量＝初始 − 結束、擦拭前後的計數相差不超過 200、取樣的數目、濕度與溫度的對應；
* 防水測試：必有 Initial、1H、2H、4H、8H、24H；OD%＝浸水後的 K ÷ Initial 的 K（同一個時間好幾張取平均）；
  浸水後不可以比浸水前高（多半是 before／after 寫反了）；
* Shelf life：老化卡匣的 Decap Time 比原有（室溫）短＝變差；shelf life 幾個月；
* 讀數檔的 ``expect``（人工核對過的結論數值）要和算出來的一樣。
"""

from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any, Callable, Sequence

from . import testtypes, textmetrics
from .classify import page_ranges
from .counts import END_MARK, wipe_events
from .job import JobError
from .readings import EACH_MARK, TEST_KEYS, UNREAD

# 判斷標準的數值（Testing Time、達標的等級、幾分算附著、濕度、擦拭前後的差距、兄弟機種…）在測試類型的 criteria；
# 邏輯版本在測試類型的 logic。這裡只留排版用的常數。
PANEL_X, PANEL_W = "20.25cm", "11.01cm"
PENDING = "待確認"
SUMMARY_ROWS = 13           # 結論表一頁最多放幾列
OVERVIEW_FIRST = 12         # 測試總覽第一頁（表頭資訊下面）最多放幾列；超過才依測試項目分頁
OVERVIEW_NEXT = 15          # 測試總覽之後的頁最多放幾列
IMAGE_SIZES = {"decap_front": ["3.9cm", "1.18cm"], "od_full": ["14.4cm", "1.35cm"],
               "wf_full": ["7.1cm", "1.0cm"], "count": ["5.4cm", "2.7cm"]}


# 乾燥時間的擦拭圖形：等比例放進這個範圍、靠左（沒抹開的長寬比 3.4；第一個案例抹得最長的 3.83——
# 這個範圍的長寬比 4.9，所以每個圖形都是同一個比例尺（高度 1.25 cm），長短只差在抹開的灰影）
WIPE_SIZE = ["6.1cm", "1.25cm"]
WF_INCH_SIZE = ["5.25cm", "1.35cm"]     # 一吋速度噴印（QR code＋實心區塊＋一維碼）的固定尺寸（第一個案例的長寬比 3.89）


class ComposeError(JobError):
    """讀數對不上、或遇到排法還沒有定義的情況（訊息會直接印給操作的人看）。"""


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ComposeError(message)


def u2_params(paper: str) -> str:
    """U2 系列的噴印參數：不論紙本怎麼寫，一律寫成「數字＋逗點＋空格」（使用者 2026-12-10）。"""
    return ", ".join(re.findall(r"\d+", paper))


def fire_text(model: str, paper: str, comma: Sequence[str]) -> str:
    """報告上的噴印參數：機型名稱以 ``comma`` 裡的字開頭的（U2 系列）寫成「數字＋逗點＋空格」，其餘照紙本寫。"""
    return u2_params(paper) if model.startswith(tuple(comma)) else paper


def speed(paper: str) -> str:
    """噴印速度的寫法（使用者 2026-12-10）：紙本「1S3P」＝1 秒噴印 3 次 →「3P/1s」；3 秒噴印 1 次（3S1P）→「1P/3s」。"""
    match = re.fullmatch(r"(\d+)S(\d+)P", paper)
    _require(match, f"看不懂的噴印速度寫法：{paper!r}（先問使用者）")
    seconds, prints = match.groups()
    return f"{prints}P/{seconds}s"


def prints_per_second(paper: str) -> Fraction:
    """噴印速度有多快（每秒幾筆）：紙本「1S3P」→ 3；「3S1P」→ 1/3。頁序用（同溫度時快的在前）。"""
    speed(paper)                                    # 看不懂的寫法在這裡就停下來
    seconds, prints = re.fullmatch(r"(\d+)S(\d+)P", paper).groups()
    return Fraction(int(prints), int(seconds))


def celsius(text: str | None) -> float | None:
    """「35°C」「20.5°C」→ 溫度的數字；沒有數字＝None。"""
    match = re.search(r"-?\d+(?:\.\d+)?", text or "")
    return float(match.group()) if match else None


HEAT_LABELS = ("高溫", "室溫", "低溫")              # Decap 的條件名稱：由高到低


def decap_time(result: list[str], times: Sequence[str]) -> str:
    """Decap Time＝這個測試判定為 OK 的最高時間（使用者 2026-12-09 的定義）。``times``＝表單上的 Testing Time。"""
    ok = [i for i, r in enumerate(result) if r == "OK"]
    last = ok[-1] if ok else -1
    if UNREAD in result[last + 1:]:         # 更長的時間有讀不到的結果（可能是 OK）：Decap Time 定不下來
        return PENDING
    return times[last] if ok else "—"


def two_lines(text: str) -> str | list[str]:
    """表頭放不下一行的欄名拆成兩行：「QR code＋一維碼」→ QR code／＋一維碼、「2 行 ABC」→ 2 行／ABC。"""
    if "＋" in text:
        head, tail = text.split("＋", 1)
        return [head, "＋" + tail]
    return text.rsplit(" ", 1) if " " in text else text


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
    """一份讀數 → 一份規格。每個測試項目一個方法；沒有做的項目回傳空的清單。

    這是**溶劑半吋墨匣測試**的排法；判斷標準的數值從 ``self.c``（測試類型的 criteria）拿。
    """

    WF_INCH_ROW = "1.55cm"      # 一吋速度噴印那一頁的列高（圖形 1.35 cm 高，上下各留 0.1 cm）
    WF_INCH_ROWS = 8            # 一頁放得下的頻率數（第一個案例 5K–12K）
    DRY_ROW = "1.45cm"          # 乾燥時間那一頁的列高（圖形 1.25 cm 高，上下各留 0.1 cm；9 列剛好一頁）

    def __init__(self, readings: dict[str, Any], test_type: testtypes.TestType | None = None):
        self.r = r = readings
        self.t = test_type or testtypes.get(r.get("test_type"))
        self.c = self.t.criteria
        foreign = [key for key in TEST_KEYS if r.get(key) and key not in self.t.keys]
        _require(not foreign, f"{self.t.name}沒有這個測試項目：{'、'.join(foreign)}（先問使用者）")
        for item in self.t.items:           # 還沒有收到過紙本的項目（``Item.pending``）：排法還沒有定，不硬排
            _require(not (item.pending and r.get(item.key)),
                     f"{testtypes.pending_item(self.t, item.key)}\n（補上定義的做法見 docs/testtypes.md）")
        self.ink = r["ink"]
        # 使用者在工作單填的（2026-12-15）：產品名稱、墨水廠商、卡匣廠商。沒有填就照既有的邏輯——
        # 產品名稱＝紙本的墨水名稱，廠商不寫（已交付的報告都沒有這幾欄，內容不變）。
        self.product = r.get("product") or self.ink
        self.ink_vendor, self.cart_vendor = r.get("ink_vendor"), r.get("cartridge_vendor")
        self.cartridge, self.batch, self.tech = r.get("cartridge"), r.get("ink_batch"), r.get("technician")
        self.fire = {model: fire_text(model, paper, self.c.comma_params) for model, paper in r["models"].items()}
        self.od = r.get("od")
        if self.od:                         # Recovery 的數據完全不用、也不放進報告（使用者 2026-12-14；類型的 unused_runs）
            self.od = self.without_unused(self.od)
        self.decap = self.with_retests((r.get("decap") or {}).get("conditions", []))
        self.wf = r.get("wf")
        self.sub = r.get("substrate")
        self.dry = (r.get("dry") or {}).get("tests", [])
        self.cp = [dict(test) for test in (r.get("cp") or {}).get("tests", [])]
        # 2026-12-23 以前交付的報告維持原樣（使用者 2026-12-23）：讀數寫 ``cp_marks: 各算一次``——每一個擦拭／抽墨的標註
        # 各算一次、結論寫合計。沒有寫的（之後的報告）：相差 same_wipe 筆以內的標註是同一次擦拭，結論寫各條件次數的範圍。
        self.each_mark = r.get("cp_marks") == EACH_MARK
        self.wp = (r.get("waterproof") or {}).get("tests", [])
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
            group = next((list(g) for g in self.c.siblings if model in g), [model])
            members = [m for m in group if m in r["models"]]
            if not any(members == existing for _, existing in self.columns):
                self.columns.append(("／".join(members), members))
        self._check_cp()
        self._check_shelf()
        # 頁序（使用者 2026-12-16）：溫度高的在前；連續噴印同溫度時噴印速度快的在前。
        # sorted 是穩定的：同一個條件好幾組時維持收到紙本的順序（#1、#2…）。
        self.decap = sorted(self.decap, key=lambda cond: -self.decap_heat(cond))
        ranks = [HEAT_LABELS.index(cond["label"]) for cond in self.decap if cond["label"] in HEAT_LABELS]
        _require(ranks == sorted(ranks), "Decap 的條件名稱（高溫／室溫／低溫）和紙本的溫度對不上："
                 + "、".join(f"{cond['label']} {self.decap_heat(cond):g}°C" for cond in self.decap) + "——先問使用者")
        self.cp.sort(key=lambda test: (-celsius(test["temp"]), -prints_per_second(test["rate"])))

    def with_retests(self, conditions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """手寫時間的補充噴印覆蓋表格同一個 Testing Time（使用者 2026-12-17：「如果有手寫的部分，優先替換對應的時間，
        例如手寫10min的結果，則覆蓋10min的測試」）：那一列的結果換成紙本手寫的 OK／NG（沒有手寫才用直線判定），
        噴印換成補充噴印那一條（``retest``）；它不再列在「補充噴印」的表。讀數沒有寫 ``replaces`` 的照舊。"""
        out = []
        for original in conditions:
            cond = {**original, "tests": {m: dict(t) for m, t in original["tests"].items()}, "extra": [], "retests": []}
            for item in original.get("extra") or []:
                if not item.get("replaces"):
                    cond["extra"].append(item)
                    continue
                _require(item["model"] in cond["tests"],
                         f"Decap {cond['label']}：補測 {item['label']} 的機型 {item['model']} 這個溫度沒有表格：先問使用者")
                test = cond["tests"][item["model"]]
                t = self.c.decap_times.index(item["replaces"])
                retest = dict(test.get("retest") or {})
                _require(t not in retest, f"Decap {cond['label']}｜{item['model']}：{item['replaces']} 有兩條手寫的補測——"
                                          "以哪一條為準先問使用者")
                retest[t] = item
                result = list(test["result"])
                result[t] = item.get("result") or item["verdict"]
                test.update(result=result, retest=retest)
                cond["retests"].append(item)
            out.append(cond)
        return out

    @staticmethod
    def decap_heat(cond: dict[str, Any]) -> float:
        """Decap 這個條件的溫度（排頁序用）：條件的溫度；各機型的溫度不一樣（一吋的室溫）時取平均。"""
        temps = [celsius(cond.get("temp"))] if cond.get("temp") else \
            [celsius(test.get("temp")) for test in cond["tests"].values()]
        temps = [t for t in temps if t is not None]
        _require(temps, f"Decap {cond['label']} 看不出溫度：頁序（溫度高的在前）先問使用者")
        return sum(temps) / len(temps)

    def used_rows(self, rows: list[dict[str, Any]], where: str) -> list[dict[str, Any]]:
        """OD 表單要用的列：去掉 Recovery 那幾列。"""
        used = [row for row in rows if row["run"] not in self.c.unused_runs]
        _require(used, f"OD（{where}）只有 {'、'.join(self.c.unused_runs)} 的列、沒有可以用的讀值：先問使用者")
        return used

    def without_unused(self, od: dict[str, Any]) -> dict[str, Any]:
        """OD 的讀數去掉不用的列（半吋：一張表單；一吋：一個機型一張）。"""
        if "sheets" in od:
            return {**od, "sheets": [{**sheet, "rows": self.used_rows(sheet["rows"], f"第 {sheet['page']} 頁")}
                                     for sheet in od["sheets"]]}
        return {**od, "rows": self.used_rows(od["rows"], f"第 {od['page']} 頁")}

    def dt(self, result: list[str]) -> str:
        """Decap Time（這個測試類型的 Testing Time）。"""
        return decap_time(result, self.c.decap_times)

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
        """OD 值＝該解析度所有讀值的最高值（使用者 2026-12-09）；Recovery 的列已經去掉（使用者 2026-12-14）。"""
        readings = [v for row in self.od["rows"] if row["condition"] in names for v in row["values"]]
        return max(readings, key=float)

    # ---------------------------------------------------------- Working Frequency
    def working_frequency(self, test: dict[str, Any]) -> str:
        """Working Frequency＝QR code＋一維碼（第四個等級）達 B 以上的最高頻率（使用者 2026-12-09 確認）。

        用第幾個等級、哪些等級算達標，是測試類型的判斷標準（``wf_judge``、``wf_pass``）。
        """
        freqs, judge, name = self.wf_freqs(test), self.wf_judge(test), self.wf_name(test)
        marks = [grades[judge] for grades in self.wf_grades(test)]
        passed = [i for i, mark in enumerate(marks) if mark in self.c.wf_pass]
        failed = [i for i, mark in enumerate(marks) if mark != "-" and mark not in self.c.wf_pass]
        _require(not passed or not failed or passed[-1] < failed[0],
                 f"Working Frequency｜{name}：有頻率沒達標、更高的頻率又達標"
                 f"（達標：{'、'.join(freqs[i] for i in passed)}）——怎麼寫先問使用者")
        # 「-」＝紙本上沒有寫等級：不算達標，也不算沒達標（第一個一吋案例只在較高的頻率寫等級）。
        # 判定的等級一個都沒寫、或最高的達標頻率上面還有沒寫等級的頻率時，分不出最高頻率——停下來。
        _require(passed or failed, f"Working Frequency｜{name}：紙本上沒有任何一個頻率寫了"
                                   f"「{self.wf_columns(test)[judge]}」的等級——先問使用者")
        _require(not passed or "-" not in marks[passed[-1] + 1:],
                 f"Working Frequency｜{name}：達標的最高頻率（{freqs[passed[-1]] if passed else ''}）上面"
                 "還有沒有寫等級的頻率，分不出最高頻率——先問使用者")
        return freqs[passed[-1]] if passed else "—"

    def wf_grades(self, test: dict[str, Any]) -> list[str]:
        """各頻率的等級，補上推得出來的（使用者 2026-12-11）：**快速噴印都能保持 A 時，慢速噴印一定也會是 A——
        某個頻率的等級是 A，比它慢的頻率也必為 A**。所以每一個等級欄各自看：寫了 A 的最高頻率以下、
        紙本沒有寫等級（「-」）的頻率都是 A。讀數檔照紙本留空，推得的等級只在這裡補。

        比 A 慢的頻率紙本卻寫了別的等級，和這條規則不合——停下來問使用者。A 以上沒寫的頻率推不出來，仍然留空。
        """
        best = self.c.wf_grades[0][0]                         # 最高的等級（A）
        freqs, columns, name = self.wf_freqs(test), self.wf_columns(test), self.wf_name(test)
        rows = [list(grades) for grades in test["grades"]]
        for column in range(len(columns)):
            marks = [row[column] for row in rows]
            if best not in marks:
                continue
            top = max(i for i, mark in enumerate(marks) if mark == best)
            odd = [freqs[i] for i in range(top) if marks[i] not in (best, "-")]
            _require(not odd, f"Working Frequency｜{name}：「{columns[column]}」在 {freqs[top]} 是 {best}，"
                              f"比它慢的 {'、'.join(odd)} 紙本卻不是 {best}——和「{best} 對應的速度，比它慢的也必為 {best}」"
                              "不合，先問使用者")
            for i in range(top):
                rows[i][column] = best
        return ["".join(row) for row in rows]

    def wf_freqs(self, test: dict[str, Any]) -> list[str]:
        """這一張紙本測的頻率（自己寫的，否則是 ``wf.freqs``）。"""
        return test.get("freqs") or self.wf["freqs"]

    def wf_columns(self, test: dict[str, Any]) -> tuple[str, ...]:
        """每個頻率的等級欄：一般的圖形 4 個；一吋速度噴印（只有 QR code 與一維碼）是這個類型的 ``wf_inch``。"""
        return self.c.wf_inch if test.get("inch") else self.c.wf_columns

    def wf_judge(self, test: dict[str, Any]) -> int:
        return self.c.wf_inch_judge if test.get("inch") else self.c.wf_judge

    def wf_tag(self, test: dict[str, Any]) -> str:
        """同一個機型、同一種圖形有好幾張紙本時，依收到紙本的順序編號（#1、#2…）；只有一張的不編號。"""
        def kind(t: dict[str, Any]) -> tuple[str, bool]:
            return t["model"], bool(t.get("inch"))

        same = [t for t in self.wf["tests"] if kind(t) == kind(test)]
        return f"#{next(i for i, t in enumerate(same, start=1) if t is test)}" if len(same) > 1 else ""

    def wf_name(self, test: dict[str, Any]) -> str:
        """這一張紙本的名稱：機型（｜一吋速度噴印）（｜#編號）。"""
        return "｜".join(part for part in (test["model"], testtypes.WF_INCH if test.get("inch") else "",
                                          self.wf_tag(test)) if part)

    def wf_range(self, test: dict[str, Any]) -> str:
        freqs = self.wf_freqs(test)
        return f"{freqs[0]}–{freqs[-1]}"

    def wf_fire(self, test: dict[str, Any]) -> str:
        """這一張自己寫的噴印參數（和 models 的不一樣時），否則是機型的參數。"""
        if not test.get("fire"):
            return self.fire[test["model"]]
        return fire_text(test["model"], test["fire"], self.c.comma_params)

    def wf_summary(self) -> list[tuple[str, dict[str, str]]]:
        """結論表的 Working Frequency：一般的圖形一列，有加測一吋速度噴印時另外一列；一個機型一個值。

        同一個機型有好幾張紙本時各張的結果要一樣、同一列各張測的頻率範圍也要一樣——不一樣時怎麼寫先問使用者。
        """
        rows: list[tuple[str, dict[str, str]]] = []
        for inch in (False, True):
            tests = [t for t in self.wf["tests"] if bool(t.get("inch")) == inch]
            if not tests:
                continue
            values: dict[str, str] = {}
            for test in tests:
                value = self.working_frequency(test)
                _require(values.setdefault(test["model"], value) == value,
                         f"Working Frequency｜{test['model']}：好幾張紙本的結果不一樣"
                         f"（{values[test['model']]}、{value}）——結論怎麼寫先問使用者")
            ranges = list(dict.fromkeys(self.wf_range(test) for test in tests))
            _require(len(ranges) == 1, f"Working Frequency：各張紙本測的頻率範圍不一樣（{'、'.join(ranges)}）"
                                       "——結論怎麼寫先問使用者")
            rows.append((f"{testtypes.WF_INCH}｜{ranges[0]}" if inch else ranges[0], values))
        return rows

    # ---------------------------------------------------------- 乾燥時間（Dry Time；水性的類型）
    def dry_groups(self) -> list[tuple[str, str]]:
        """做了乾燥時間的（紙, 機型），依紙的順序（測試類型定的）、機型的順序（models）。"""
        seen = {(test["paper"], test["model"]) for test in self.dry}
        return [(paper, model) for paper in self.c.dry_papers for model in self.r["models"] if (paper, model) in seen]

    def dry_paper(self, paper: str) -> str:
        """報告上紙的名稱：中文（英文）。"""
        english = self.c.dry_english.get(paper)
        return f"{paper}（{english}）" if english else paper

    def dry_prints(self, paper: str, model: str) -> list[dict[str, Any]]:
        """這種紙、這個機型的每一個圖形：Baseline 在前，其餘依秒數由小到大（秒數一樣的照紙本的順序）。"""
        items = [{**item, "page": test["page"]} for test in self.dry if (test["paper"], test["model"]) == (paper, model)
                 for item in test["prints"]]
        return sorted(items, key=lambda item: -1 if item["seconds"] is None else item["seconds"])

    def dry_label(self, item: dict[str, Any]) -> str:
        """報告上的標記：Baseline，或秒數加單位（使用者 2026-12-11：不用 s，寫 sec）。"""
        return "Baseline" if item["seconds"] is None else f"{item['seconds']} {self.c.dry_unit}"

    def dry_time(self, paper: str, model: str) -> str:
        """乾燥時間＝紙本上最大的秒數（使用者 2026-12-11：最大的秒數才是合格的，例如 3s、5s、10s → 10 秒）。"""
        seconds = [item["seconds"] for item in self.dry_prints(paper, model) if item["seconds"] is not None]
        _require(seconds, f"Dry Time｜{paper}｜{model}：紙本上只有 Baseline、沒有任何擦拭的秒數——先問使用者")
        return f"{max(seconds)} {self.c.dry_unit}"

    def dry_shown(self, paper: str, model: str) -> list[dict[str, Any]]:
        """報告上放的圖形（使用者 2026-12-11 看過第五、六版後）：Baseline 在最前面，接著依秒數由小到大、由上往下；
        **最大的秒數全部的圖都放，前面的秒數選一個做代表——代表取模糊最明顯的；Baseline 取最清楚的。**

        同一隻卡匣的好幾張紙本合成一個序列（``dry_prints``）。哪一個最模糊（最清楚）是看圖決定的，
        所以同一個秒數有好幾個圖形時，讀數檔要標出選了哪一個（``[標記, 第幾個圖形, 代表]``）——沒有標就停下來，不替人選。
        """
        prints = self.dry_prints(paper, model)
        where = f"Dry Time｜{paper}｜{model}"
        seconds = [item["seconds"] for item in prints if item["seconds"] is not None]
        top = max(seconds) if seconds else None
        shown: list[dict[str, Any]] = []
        for value in dict.fromkeys(item["seconds"] for item in prints):
            group = [item for item in prints if item["seconds"] == value]
            name = self.dry_label(group[0])
            picked = [item for item in group if item.get("pick")]
            if value is not None and value == top:           # 最大的秒數：全部都放（標了「代表」也一樣）
                shown += group
                continue
            rule = "最清楚的" if value is None else "模糊最明顯的"
            _require(len(picked) <= 1, f"{where}：{name} 標了 {len(picked)} 個「代表」，只能選一個（{rule}）")
            _require(len(group) == 1 or picked,
                     f"{where}：{name} 有 {len(group)} 個圖形（"
                     + "、".join(f"第 {item['page']} 頁 S{item['strip']}" for item in group)
                     + f"），報告上只放一個——看圖選{rule}那一個，在 readings.yaml 寫成 [標記, 第幾個圖形, 代表]"
                       "（anser-report strips 會印出每個圖形被抹開的長度與模糊的程度，可以參考）")
            shown.append(picked[0] if picked else group[0])
        return shown

    def dry_slides(self) -> list[dict[str, Any]]:
        """一個機型一張表：每種紙各一組「擦拭時間｜噴印」的欄，由 Baseline 開始依秒數由上往下
        （使用者 2026-12-11：依序往下呈現，不要左右左右；牛皮紙跟銅板紙放在同一個表格、分成兩個欄）。
        一頁 ``dry_per_slide`` 列，放不下才分頁；右側是紙本的資訊與各種紙的乾燥時間。

        圖形等比例放進同一個方框、靠左：抹開的灰影長短不一，等比例才不會把抹開的圖形壓扁，QR code 也會對齊。
        """
        slides = []
        per_slide = self.c.dry_per_slide
        groups = self.dry_groups()
        for model in dict.fromkeys(model for _, model in groups):
            papers = [paper for paper, m in groups if m == model]
            _require(len(papers) <= 2, f"Dry Time｜{model}：一張表目前只排得下兩種紙（{'、'.join(papers)}）：先向使用者提案版面")
            tests = [test for test in self.dry if test["model"] == model]
            fires = list(dict.fromkeys(fire_text(model, test["fire"], self.c.comma_params) if test.get("fire")
                                       else self.fire[model] for test in tests))
            _require(len(fires) == 1, f"Dry Time｜{model}：各張紙本寫的噴印參數不一樣（{'、'.join(fires)}）"
                                      "——怎麼寫先問使用者")
            carts = list(dict.fromkeys(test["cartridge"] for test in tests if test.get("cartridge")))
            days = sorted({test["date"] for test in tests if test.get("date")})
            columns = [self.dry_shown(paper, model) for paper in papers]
            pages = max(1, -(-max(len(column) for column in columns) // per_slide))
            info = [["Ink name", self.ink], ["機型", model], ["Fire Parameter", fires[0]]]
            if carts:                                                   # 紙本沒有寫的不寫
                info.append(["Cartridge", "／".join(carts)])
            if days:
                info.append(["Testing Date", short_dates(days)])
            info_h = len(info) * 0.66 + 0.1
            y = 3.9 + info_h + 0.35
            result = [["底材", "Dry Time"]] + [[paper, key(self.dry_time(paper, model), 17)] for paper in papers]
            for n in range(pages):
                chunks = [column[n * per_slide:(n + 1) * per_slide] for column in columns]
                rows: list[Any] = [[cell for paper in papers for cell in ("擦拭時間", self.dry_paper(paper))]]
                for i in range(max(len(chunk) for chunk in chunks)):
                    row: list[Any] = []
                    for chunk in chunks:
                        if i < len(chunk):
                            item = chunk[i]
                            row += [{"text": self.dry_label(item), "tone": "sub"},
                                    {"page": item["page"], "strip": item["strip"], "part": "full", "size": "wipe",
                                     "fit": "contain", "align": "left"}]
                        else:
                            row += [None, None]
                    rows.append(row)
                extras = [
                    {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                     "table": {"rows": rows, "col_widths": [2.5, 6.35] * len(papers), "font_size": 13,
                               "header_font_size": 11, "header_height": "0.7cm", "row_height": self.DRY_ROW,
                               "first_col": False, **({"vrules": [2]} if len(papers) > 1 else {})}},
                    {"box": [PANEL_X, "3.9cm", PANEL_W, f"{info_h:.2f}cm"],
                     "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                               "row_height": "0.66cm", "align": ["left", "left"]}},
                    {"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, f"{0.7 + 0.95 * len(papers) + 0.35:.2f}cm"],
                     "table": {"rows": result, "col_widths": [3.4, 7.61], "font_size": 12, "header_height": "0.7cm",
                               "row_height": "0.95cm", "vrules": [1]}},
                ]
                title = f"Dry Time｜{model}" + (f" ({n + 1}/{pages})" if pages > 1 else "")
                slides.append({"type": "表格頁", "fields": {"標題": title}, "extras": extras})
        return slides

    # ---------------------------------------------------------- Substrate
    def adhesion(self, column: str) -> str:
        """附著的材質數／測試的材質數；和紙本手寫的合計對不上就停下來。"""
        field = ("fast", "slow")[self.c.substrate_columns.index(column)]
        rows = self.sub["rows"]
        text = f"{sum(1 for row in rows if row[field] >= self.c.adhere)}/{len(rows)}"
        paper = self.sub["paper_total"][column]
        _require(text == paper, f"Substrate｜{column}：自己數的附著材質數是 {text}，紙本手寫的合計是 {paper}——"
                                "不一致，停下來向使用者回報（不要自行改任何一邊）")
        return text

    # ---------------------------------------------------------- 連續噴印
    def _check_cp(self) -> None:
        humidity, per_slide, limit, gap = self.c.cp_humidity, self.c.cp_per_slide, self.c.cp_limit, self.c.wipe_gap
        for test in self.cp:
            where = f"連續噴印｜第 {page_ranges(test['pages'])} 頁"
            # 溫度一律按照紙本（使用者 2026-12-17：「寫進規則，一律按照紙本溫度」）——檔名、草稿、噴印條件的名稱寫的不算；
            # 紙本寫了濕度也照紙本寫。濕度表（25°C＝70%…，使用者 2026-12-10）只在紙本沒寫濕度時補。
            if not test["hum"]:
                _require(test["temp"] in humidity,
                         f"{where}：紙本沒寫濕度，溫度 {test['temp']} 又不在濕度表裡（{humidity}）：先問使用者")
                test["hum"] = humidity[test["temp"]]
            speed(test["rate"])
            numbers = [pick["number"] for pick in test["picks"]]
            _require(len(numbers) <= limit, f"{where}：取樣超過 {limit} 個（先問使用者）")
            # 「沒墨」＝墨水用完的最後一筆（使用者 2026-12-11）：它就是最大值，不是擦拭／抽墨，沒有「前一個」
            ends = [n for n, note in test["marks"].items() if note == END_MARK]
            wipes = [n for n in test["marks"] if n not in ends]
            _require(len(ends) <= 1 and (not ends or (numbers and ends[0] == numbers[-1])),
                     f"{where}：標「{END_MARK}」的號碼要是最後一個取樣（最大的號碼），而且只有一個")
            shown = test.get("shown") or {}
            page_of = {pick["number"]: pick["page"] for pick in test["picks"]}
            events = self.cp_events(test)
            if self.each_mark:
                required = 2 + len(wipes) + len(test["before"])        # 最小、最大、標註與它前一個
            else:
                # 一次擦拭一組「擦拭前 → 擦拭」（先核對這個，訊息才說得出是哪一次擦拭出了問題）；
                # 那一組落在初始／最終的區間裡時就是初始／最終，不另外取
                self._check_cp_events(test, where, numbers, events, ends, shown, page_of, gap)
                labelled = {event["rep"] for event in events} | set(test["before"]) | set(ends)
                required = len(labelled) + sum(1 for edge in (numbers[:1] + numbers[-1:]) if edge not in labelled)
            full = min(limit, max(per_slide, -(-required // per_slide) * per_slide))
            # 可取的圖不夠時只取可取的數量（使用者 2026-12-10），其餘都要剛好補滿
            _require(len(numbers) == full or (test["short"] and required <= len(numbers) < full),
                     f"{where}：取樣應該有 {full} 個（一定要取的 {required} 個），讀數檔寫了 {len(numbers)} 個；"
                     "可取的圖真的不夠時加 short: true")
            _require(numbers == sorted(numbers), f"{where}：取樣要依號碼由小到大排")
            if test.get("span"):                     # 紙上的最小、最大筆數要包住所有的取樣
                _require(numbers and int(test["span"][0]) <= int(numbers[0]) and int(numbers[-1]) <= int(test["span"][1]),
                         f"{where}：span（紙上的最小、最大筆數）要包住所有的取樣")
            if self.each_mark:
                self._check_cp_marks(test, where, numbers, wipes, shown, page_of, gap)
            weight = test["weight"]
            _require(bool((weight or {}).get("unit")) == bool((self.cp[0]["weight"] or {}).get("unit")),
                     f"{where}：重量的單位有的噴印條件有寫、有的沒寫——照紙本怎麼統一先問使用者")
            if weight and PENDING not in weight.values():   # 消耗重量自己算一次，和紙本寫的核對
                used = f"{float(weight['start']) - float(weight['end']):.2f}"
                _require(used == weight["used"],
                         f"{where}：{weight['start']} − {weight['end']} ＝ {used}，紙本寫的消耗重量是 {weight['used']}——"
                         "對不上，停下來向使用者回報（回覆之前三個重量寫「待確認」）")

    @staticmethod
    def _check_cp_marks(test: dict[str, Any], where: str, numbers: list[str], wipes: list[str],
                        shown: dict[str, str], page_of: dict[str, int], gap: int) -> None:
        """2026-12-23 以前交付的報告（讀數寫 ``cp_marks: 各算一次``）：每一個標註各有一組擦拭前與擦拭。"""
        _require(set(shown) <= set(wipes),
                 f"{where}：shown 的號碼要是 marks 裡擦拭／抽墨的號碼（沒墨的不換）")
        for mark, rep in shown.items():         # 使用者 2026-12-17：取和標註同一頁、最工整的圖
            _require(int(rep) >= int(mark), f"{where}：代表擦拭／抽墨 {mark} 的 {rep} 不能比標註的號碼小")
        _require({shown.get(m, m) for m in test["marks"]} | set(test["before"]) <= set(numbers),
                 f"{where}：marks（有 shown 的用 shown）／before 裡的號碼要出現在 picks")
        # 擦拭前不取那一次擦拭的那一頁（使用者 2026-12-17）：照那時的規則取樣的讀數（有 shown 或 mark_pages）才核對——
        # 更早的取法擦拭前常和擦拭在同一張紙上，已交付的報告維持原樣
        new_rule = bool(shown or test.get("mark_pages"))
        for mark, rep in ((m, shown.get(m, m)) for m in wipes if new_rule):
            prior = [b for b in test["before"] if int(b) < int(mark)]
            if prior:
                before = max(prior, key=int)
                _require(page_of.get(before) != page_of.get(rep),
                         f"{where}：擦拭前 {before} 和擦拭（{rep}）在同一頁——不取那一次擦拭的那一頁")
        for mark in wipes:                  # 擦拭前與擦拭後相差超過 200 視為異常（使用者 2026-12-10）
            before = max((int(n) for n in test["before"] if int(n) < int(mark)), default=None)
            _require(before is not None and int(mark) - before <= gap,
                     f"{where}：{mark} 和擦拭前 {before} 相差超過 {gap}——可能少掃了取樣紙，先向使用者回報")

    def _check_cp_events(self, test: dict[str, Any], where: str, numbers: list[str], events: list[dict[str, Any]],
                         ends: list[str], shown: dict[str, str], page_of: dict[str, int], gap: int) -> None:
        """一次擦拭（抽墨）只取一組「擦拭前 → 擦拭」（使用者 2026-12-23）：紙本上有很多筆擦拭是因為擦拭之後連續噴印，
        不是反覆擦拭——標註相差 ``same_wipe`` 筆以內的是同一次；連續取擦拭的圖違反「擦拭前 → 擦拭後」的邏輯。"""
        same = self.c.same_wipe
        hint = f"紙本上相差 {same} 筆以內的標註是同一次（使用者 2026-12-23）"
        firsts = {event["marks"][0] for event in events}
        _require(set(shown) <= firsts,
                 f"{where}：shown 要寫在每一次擦拭／抽墨最前面的那個標註（{'、'.join(sorted(firsts)) or '沒有'}）——{hint}")
        for earlier, later in zip(events, events[1:]):          # 同一種標註不會這麼近（已經歸成同一次）：這是擦拭緊接著抽墨
            _require(int(later["marks"][0]) - int(earlier["marks"][-1]) > same,
                     f"{where}：{earlier['kind']}（{earlier['marks'][-1]}）和{later['kind']}（{later['marks'][0]}）"
                     f"相差不到 {same} 筆——擦拭和抽墨緊接著的情況還沒有定義，怎麼取、怎麼算先問使用者")
        claimed: set[str] = set()
        floor = -1
        for event in events:
            kind, first, last, rep = event["kind"], event["marks"][0], event["marks"][-1], event["rep"]
            name = f"{kind} {first}" + (f"（同一次的標註：{'、'.join(event['marks'])}）" if len(event["marks"]) > 1 else "")
            _require(int(first) <= int(rep) <= int(last) + same,
                     f"{where}：代表{name}的圖 {rep} 要在這一次{kind}的標註之後 {same} 筆以內（不能比標註的號碼小）")
            mine = sorted((b for b in test["before"] if floor < int(b) < int(first)), key=int)
            _require(len(mine) == 1,
                     f"{where}：{name}要有一個、而且只有一個{kind}前（讀數寫了 {len(mine)} 個："
                     f"{'、'.join(mine) or '沒有'}）——同一次{kind}只取一組「{kind}前 → {kind}」，{hint}")
            before = mine[0]
            _require(test["before"][before] == f"{kind}前",
                     f"{where}：{before} 是{name}的前一個，要寫「{kind}前」（讀數寫「{test['before'][before]}」）")
            # 擦拭前與擦拭後相差超過 200 視為異常（使用者 2026-12-10）
            _require(int(first) - int(before) <= gap,
                     f"{where}：{first} 和{kind}前 {before} 相差超過 {gap}——可能少掃了取樣紙，先向使用者回報")
            _require(rep in numbers and before in numbers,
                     f"{where}：{name}的 {kind}前（{before}）與代表它的圖（{rep}）都要出現在 picks")
            _require(numbers.index(rep) == numbers.index(before) + 1,
                     f"{where}：{kind}前 {before} 的下一張要是{kind}（{rep}）——中間不能有別的取樣（「{kind}前 → {kind}」）")
            _require(page_of.get(before) != page_of.get(rep),
                     f"{where}：{kind}前 {before} 和{kind}（{rep}）在同一頁——不取那一次{kind}的那一頁")
            extra = [n for n in numbers if int(rep) < int(n) <= int(last) + same and n not in ends]
            _require(not extra,
                     f"{where}：{name}之後 {same} 筆以內又取了 {'、'.join(extra)}——{kind}之後連續噴印的圖是同一次{kind}，"
                     f"只取一組「{kind}前 → {kind}」，不連續取（使用者 2026-12-23）")
            claimed.add(before)
            floor = int(last)
        spare = sorted(set(test["before"]) - claimed)
        _require(not spare, f"{where}：before 的 {'、'.join(spare)} 對不到任何一次擦拭／抽墨（一次只有一個「前」）——{hint}")
        _require(set(ends) <= set(numbers), f"{where}：標「{END_MARK}」的號碼要出現在 picks")

    def cp_events(self, test: dict[str, Any]) -> list[dict[str, Any]]:
        """這一組的擦拭／抽墨，一次一項：``{"kind": "擦拭", "marks": [紙本的標註…], "rep": 報告上代表它的圖}``。

        紙本上相差 ``same_wipe`` 筆以內的同一種標註是同一次（使用者 2026-12-23：擦拭之後連續噴印、連續取樣，
        不是反覆擦拭）。2026-12-23 以前交付的報告（``cp_marks: 各算一次``）一個標註一項。「沒墨」不是擦拭。
        """
        shown = test.get("shown") or {}
        events: list[dict[str, Any]] = []
        for kind in dict.fromkeys(note for note in test["marks"].values() if note != END_MARK):
            numbers = sorted((n for n, note in test["marks"].items() if note == kind), key=int)
            groups = ([[n] for n in numbers] if self.each_mark else
                      [[f"{mark:08d}" for mark in group]
                       for group in wipe_events((int(n) for n in numbers), self.c.same_wipe)])
            events += [{"kind": kind, "marks": group, "rep": shown.get(group[0], group[0])} for group in groups]
        return sorted(events, key=lambda event: int(event["marks"][0]))

    @staticmethod
    def cp_condition(test: dict[str, Any]) -> str:
        climate = f"{test['temp']}／{test['hum']}" if test["hum"] else test["temp"]
        return f"{climate}｜{speed(test['rate'])}"

    def cp_tag(self, test: dict[str, Any]) -> str:
        """同一個機型、同一個噴印條件做了好幾組時，依收到紙本的順序編號（#1、#2…）；只做一組的不編號。"""
        same = [t for t in self.cp if (t["model"], self.cp_condition(t)) == (test["model"], self.cp_condition(test))]
        return f"#{next(i for i, t in enumerate(same, start=1) if t is test)}" if len(same) > 1 else ""

    def cp_name(self, test: dict[str, Any]) -> str:
        """噴印條件的名稱（溫濕度｜速度；同一個條件做了好幾組時加編號）。"""
        return "｜".join(part for part in (self.cp_condition(test), self.cp_tag(test)) if part)

    def cp_unit(self) -> str:
        """重量的單位（紙本有寫才有）：接在數值後面。"""
        unit = (self.cp[0]["weight"] or {}).get("unit") if self.cp else None
        return f" {unit}" if unit else ""

    def cp_fire(self, test: dict[str, Any]) -> str:
        """這一組的噴印參數：紙本上這一組自己寫的（和 models 的不一樣時），否則是機型的參數。
        讀數寫「—」＝這一組的紙本上沒有寫（或沒有掃到）參數：報告上也寫「—」，不拿別組的來補。"""
        if not test.get("fire"):
            return self.fire[test["model"]]
        if test["fire"].strip() == "—":
            return "—"
        cut = "…" if test["fire"].rstrip().endswith("…") else ""           # 被紙邊切掉、讀不完整的照樣標出來
        return fire_text(test["model"], test["fire"], self.c.comma_params) + cut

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
        return key(str((total / len(tests)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) + self.cp_unit(), 17)

    def cp_lowest_cell(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        low = self.cp_lowest(tests)
        return {"text": [{"text": low["weight"]["used"] + self.cp_unit(), "tone": "key", "font_size": 17},
                         {"text": self.cp_name(low), "font_size": 11}]}

    @staticmethod
    def cp_last(test: dict[str, Any]) -> int:
        """這一組紙上的最後一筆（最大筆數）：讀數有寫 span 就照它（2026-12-17 起最終噴印取最大筆數 −50 到最大筆數之間
        最工整的，不一定是最後一筆）；沒寫的是最後一個取樣（以前的取法一定取到最大的那一張）。"""
        return int(test["span"][1]) if test.get("span") else int(test["picks"][-1]["number"])

    def cp_lowest_count(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        # 最低噴印重量那一組的最大計數（要確認是紙上真正的最後一筆）
        return key(f"{self.cp_last(self.cp_lowest(tests)):,} 筆", 17)

    def cp_marks(self, tests: list[dict[str, Any]], mark: str) -> list[int]:
        """每個噴印條件的擦拭（抽墨）次數：一次算 1 次（:meth:`cp_events`）。"""
        return [sum(1 for event in self.cp_events(test) if event["kind"] == mark) for test in tests]

    def cp_times(self, tests: list[dict[str, Any]], mark: str) -> dict[str, Any]:
        """結論的擦拭（抽墨）次數：**每個噴印條件次數的範圍**（例：2–3 次），不全部加起來（使用者 2026-12-23）；
        各條件都一樣（或只有一個條件）時就是那個次數。2026-12-23 以前交付的報告維持原樣，寫合計。"""
        counts = self.cp_marks(tests, mark)
        if self.each_mark:
            return key(f"{sum(counts)} 次", 17)
        low, high = min(counts), max(counts)
        return key(f"{low} 次" if low == high else f"{low}–{high} 次", 17)

    def cp_wipes(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        return self.cp_times(tests, "擦拭")

    def cp_purges(self, tests: list[dict[str, Any]]) -> dict[str, Any]:
        """抽墨和擦拭分開計算（使用者 2026-12-11）：擦拭次數只算「擦拭」，抽墨另外算。"""
        return self.cp_times(tests, "抽墨")

    def cp_label(self, mark: str) -> str:
        """結論那一列的名稱：寫範圍的是「擦拭次數」；2026-12-23 以前交付的報告寫合計。"""
        return f"{mark}次數（合計）" if self.each_mark else f"{mark}次數"

    def cp_rows(self) -> list[tuple[str, Callable[[list[dict[str, Any]]], dict[str, Any]]]]:
        """結論的連續噴印合併成 4 列（使用者 2026-12-10 看過第十六版後）；
        紙本有「抽墨」的標註時另外加一列抽墨次數（使用者 2026-12-11：抽墨跟擦拭分開計算）。"""
        rows = [("平均噴印重量", self.cp_average), ("最低噴印重量", self.cp_lowest_cell),
                ("最低噴印重量的筆數", self.cp_lowest_count), (self.cp_label("擦拭"), self.cp_wipes)]
        if any(self.cp_marks(self.cp, "抽墨")):
            rows.append((self.cp_label("抽墨"), self.cp_purges))
        return rows

    # ---------------------------------------------------------- 防水測試（Waterproof；使用者 2026-12-22）
    def wp_reading(self, values: list[str]) -> Fraction:
        """一組 C／M／Y／K 讀值裡要看的那一個（使用者 2026-12-22：只看 K）。"""
        return Fraction(values["CMYK".index(self.c.wp_channel)])

    def wp_od_rows(self, model: str) -> list[tuple[str, list[str]]]:
        """這一份報告同一個機型的 OD 讀值（Recovery 的列已經去掉）：``[(哪一列, [C, M, Y, K])]``。"""
        if not self.od:
            return []
        if "sheets" in self.od:                 # 一吋的表單：一個機型一張
            return [(f"第 {sheet['page']} 頁｜{row['condition']}", row["values"])
                    for sheet in self.od["sheets"] if sheet["model"] == model for row in sheet["rows"]]
        return [(row["condition"], row["values"]) for row in self.od["rows"]] if self.od["model"] == model else []

    def wp_base(self, test: dict[str, Any]) -> tuple[Fraction | None, str]:
        """這個機型的 Initial（100%）是哪一個讀值：``(數值, 說明)``。

        數值為 None＝每一張紙本用自己的浸水前讀值（第一個案例；使用者 2026-12-22：浸水後的 K ÷ 該張浸水前的 K）。
        另外有一張 Initial 的紙本＝用它；都沒有＝拿這一份報告同一個機型的 OD 值（使用者 2026-12-22：「如果沒有
        initial，則拿 OD 值做 initial」）。兩種寫法混在一起、Initial 的紙本不只一張、OD 讀值不只一組時先問使用者。
        """
        c, model = self.c, test["model"]
        where = f"Waterproof｜{model}"
        soaked = [sheet for sheet in test["sheets"] if sheet["time"] != c.wp_initial]
        initial = [sheet for sheet in test["sheets"] if sheet["time"] == c.wp_initial]
        own = [sheet for sheet in soaked if "before" in sheet]
        if own:
            _require(len(own) == len(soaked) and not initial,
                     f"{where}：有的紙本寫了自己的浸水前讀值、有的沒有（或另外還有一張 {c.wp_initial}）——"
                     f"{c.wp_initial} 用哪一個先問使用者")
            return None, f"各張紙本自己浸水前的 {c.wp_channel}"
        if initial:
            _require(len(initial) == 1, f"{where}：{c.wp_initial} 的紙本有 {len(initial)} 張（第 "
                     + "、".join(str(sheet["page"]) for sheet in initial) + f" 頁）——用哪一張、還是取平均，先問使用者")
            value = initial[0]["before"]["CMYK".index(c.wp_channel)]
            return Fraction(value), f"第 {initial[0]['page']} 頁的 {c.wp_channel} {value}"
        rows = self.wp_od_rows(model)
        _require(rows, f"{where}：紙本沒有 {c.wp_initial}（浸水前的讀值），這一份報告也沒有 {model} 的 OD 讀值可以當 "
                       f"{c.wp_initial}——先問使用者")
        _require(len(rows) == 1, f"{where}：紙本沒有 {c.wp_initial}，要拿 OD 值做 {c.wp_initial}（使用者 2026-12-22），"
                 f"但 {model} 的 OD 讀值有 {len(rows)} 組（" + "、".join(name for name, _ in rows) + "）——用哪一組先問使用者")
        name, values = rows[0]
        value = values["CMYK".index(c.wp_channel)]
        _require(UNREAD not in value, f"{where}：要當 {c.wp_initial} 的 OD 讀值（{name}）有讀不到的位數（{value}）——先問使用者")
        return Fraction(value), f"OD 值（{name}）的 {c.wp_channel} {value}"

    def wp_percents(self, test: dict[str, Any]) -> dict[str, Fraction]:
        """每個浸泡時間的 OD%（還沒有四捨五入）：``{時間: OD%}``，依時間由短到長。

        OD%＝浸水後的讀值 ÷ Initial 的讀值（使用者 2026-12-22：以 initial 做標準，以它為 100%）；
        **同一個時間有好幾張紙本時取平均**（使用者 2026-12-22）——每一張先各自算出 OD%，再平均。
        """
        c, model = self.c, test["model"]
        base, _ = self.wp_base(test)
        found: dict[str, list[Fraction]] = {}
        for sheet in test["sheets"]:
            if sheet["time"] == c.wp_initial:
                continue
            where = f"Waterproof｜{model}｜{sheet['time']}（第 {sheet['page']} 頁）"
            start = self.wp_reading(sheet["before"]) if base is None else base
            after = self.wp_reading(sheet["after"])
            _require(start > 0, f"{where}：{c.wp_initial} 的 {c.wp_channel} 是 0，算不出 OD%——放大再讀一次")
            _require(after <= start, f"{where}：浸水後的 {c.wp_channel}（{float(after):.2f}）比 {c.wp_initial} 的"
                     f"（{float(start):.2f}）高——先確認 before／after 有沒有寫反（數值高的一組是浸水前）；"
                     "紙本確實如此時先問使用者")
            found.setdefault(sheet["time"], []).append(after / start * 100)
        missing = [time for time in c.wp_times if time not in found]
        _require(not missing, f"Waterproof｜{model}：防水測試必有 {c.wp_initial}、{'、'.join(c.wp_times)}（使用者 2026-12-22），"
                 f"紙本少了 {'、'.join(missing)}——先問使用者（請使用者補上，不要用別的時間點代替）")
        return {time: sum(values) / len(values) for time, values in sorted(found.items(), key=lambda kv: int(kv[0][:-1]))}

    @staticmethod
    def wp_round(value: Fraction) -> int:
        """OD% 四捨五入到整數（剛好一半時進位）。"""
        return int((Decimal(value.numerator) / Decimal(value.denominator)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def wp_text(self, value: Fraction) -> str:
        return f"{self.wp_round(value)}%"

    def wp_field(self, field: str, fire: bool = False) -> Any:
        """右側資訊表的一格：各機型都一樣（或只有一個機型）寫一個值，不一樣時一個機型一行；紙本都沒寫＝None。"""
        values = {}
        for test in self.wp:
            value = test.get(field)
            if fire:
                value = fire_text(test["model"], value, self.c.comma_params) if value else self.fire[test["model"]]
            if value:
                values[test["model"]] = value
        if not values:
            return None
        if len(self.wp) == 1 or (len(values) == len(self.wp) and len(set(values.values())) == 1):
            return next(iter(values.values()))
        return [f"{test['model']}：{values.get(test['model'], '—')}" for test in self.wp]

    def waterproof_slides(self) -> list[dict[str, Any]]:
        """一頁折線圖（使用者 2026-12-22：「這次你不能直接做表格，而是做折線圖，以 initial 做標準，以它為 100%，
        X 值是時間，Y 軸是 OD%」）：X 軸是 Initial 與必有的浸泡時間，一個機型一條線；右側只放紙本的資訊，不放數據的表格。
        必有的時間點以外的紙本（第一個案例的 30H：使用者「30H，但不要畫進圖」）不畫。
        """
        if not self.wp:
            return []
        c = self.c
        series = []
        for test in self.wp:
            percents = self.wp_percents(test)
            series.append({"name": test["model"], "values": [100] + [self.wp_round(percents[time]) for time in c.wp_times]})
        chart = {"categories": [c.wp_initial, *c.wp_times], "series": series, "x_title": "浸泡時間", "y_title": "OD%",
                 "y_min": 0, "y_max": 100, "y_step": 20, "unit": "%", "font_size": 12}
        info: list[list[Any]] = [["Ink name", self.ink], ["機型", "／".join(test["model"] for test in self.wp)],
                                 ["Fire Parameter", self.wp_field("fire", fire=True)]]
        for label, field in (("Cartridge", "cartridge"), ("Testing Date", "date"), ("Temperature", "temp"),
                             ("Humidity", "hum")):
            value = self.wp_field(field) or (self.cartridge if field == "cartridge" else None)
            if value:                                               # 紙本沒有寫的不寫
                info.append([label, value])
        info.append(["OD 讀值", f"{c.wp_channel}（{c.wp_initial}＝100%）"])
        lines = sum(len(row[1]) if isinstance(row[1], list) else 1 for row in info)
        info_h = lines * 0.66 + 0.1
        extras = [
            {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"], "chart": chart},
            {"box": [PANEL_X, "3.9cm", PANEL_W, f"{info_h:.2f}cm"],
             "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                       "row_height": "0.66cm", "align": ["left", "left"]}},
        ]
        return [{"type": "表格頁", "fields": {"標題": "Waterproof｜OD% 變化"}, "extras": extras}]

    def wp_conclusions(self) -> dict[str, str]:
        """防水測試的結論數值：每個機型的 Initial 是哪一個讀值、每個時間點的 OD%（不畫進圖的也列，註明不畫）。"""
        out: dict[str, str] = {}
        for test in self.wp:
            model = test["model"]
            out[f"Waterproof｜{model}｜{self.c.wp_initial}"] = f"100%（{self.wp_base(test)[1]}）"
            for time, value in self.wp_percents(test).items():
                name = time if time in self.c.wp_times else f"{time}（不畫進圖）"
                out[f"Waterproof｜{model}｜{name}"] = self.wp_text(value)
        return out

    def overview_waterproof(self) -> list[list[Any]]:
        """測試總覽：一個機型一列。"""
        none = self.none
        rows = []
        for n, test in enumerate(self.wp):
            fire = fire_text(test["model"], test["fire"], self.c.comma_params) if test.get("fire") else self.fire[test["model"]]
            rows.append(([{"text": "Waterproof", **({"rowspan": len(self.wp)} if len(self.wp) > 1 else {})}] if n == 0 else [])
                        + [f"{self.c.wp_initial}–{self.c.wp_times[-1]}", test["model"], fire, test.get("temp") or none,
                           test.get("hum") or none, test.get("date") or none,
                           page_ranges(sorted(sheet["page"] for sheet in test["sheets"]))])
        return rows

    # ---------------------------------------------------------- Shelf life
    def _check_shelf(self) -> None:
        shelf = self.shelf
        if not shelf:
            return
        _require(shelf["base"] == self.c.shelf_base,
                 f"Shelf life 的比較基準：{self.t.name}定的是 Decap｜{self.c.shelf_base}，讀數檔寫 {shelf['base']}——先問使用者")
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

    def sl_time(self, test: dict[str, Any]) -> str:
        return self.dt(test["result"])

    def sl_base_time(self, model: str) -> str:
        return self.dt(self.sl_base["tests"][model]["result"])

    def sl_worse(self, test: dict[str, Any]) -> bool:
        """老化後的 Decap Time 比原有的（同一個機型、室溫）短＝變差（使用者 2026-12-10 確認）。"""
        aged, base = self.sl_time(test), self.sl_base_time(test["model"])
        _require(aged != "—" and base != "—", "Shelf life：連 BASELINE 都 NG——怎麼比較先問使用者")
        return self.c.decap_times.index(aged) < self.c.decap_times.index(base)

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
        days = self.od_dates()
        days += [self.sub["date"]] if self.sub and self.sub["date"] else []
        days += self.decap_dates()
        days += [test["date"] for test in (self.wf or {}).get("tests", []) if test.get("date")]
        days += [test["date"] for test in self.dry if test.get("date")]
        days += [test["date"] for test in self.cp if test["date"]]
        days += [test["date"] for test in self.wp if test.get("date")]
        days += [test["date"] for test in (self.shelf or {}).get("tests", [])]
        return days

    def od_dates(self) -> list[str]:
        return [self.od["date"]] if self.od and self.od["date"] else []

    def decap_dates(self) -> list[str]:
        return [cond["date"] for cond in self.decap if cond["date"]]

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
        out.update(self.od_conclusions())
        for cond in self.decap:
            for model in self.models:
                out[f"Decap Time｜{cond['label']}｜{model}"] = self.dt(cond["tests"][model]["result"])
        if self.wf:
            for test in self.wf["tests"]:
                out[f"Working Frequency｜{self.wf_name(test)}"] = self.working_frequency(test)
        if self.sub:
            for column in self.c.substrate_columns:
                out[f"Substrate｜{column}"] = self.adhesion(column)
        for paper, model in self.dry_groups():
            out[f"Dry Time｜{paper}｜{model}"] = self.dry_time(paper, model)
        if self.cp:
            low = self.cp_lowest(self.cp)
            out["Continuous Printing｜平均噴印重量"] = self.cp_average(self.cp)["text"]
            out["Continuous Printing｜最低噴印重量"] = f"{low['weight']['used']}{self.cp_unit()}（{self.cp_name(low)}）"
            out["Continuous Printing｜最低噴印重量的筆數"] = self.cp_lowest_count(self.cp)["text"]
            out[f"Continuous Printing｜{self.cp_label('擦拭')}"] = self.cp_wipes(self.cp)["text"]
            if any(self.cp_marks(self.cp, "抽墨")):
                out[f"Continuous Printing｜{self.cp_label('抽墨')}"] = self.cp_purges(self.cp)["text"]
        out.update(self.wp_conclusions())
        if self.shelf:
            for test in self.shelf["tests"]:
                verdict = "變差" if self.sl_worse(test) else "未變差"
                out[f"Shelf Life｜{test['age']}｜{test['model']}｜{test['cart']}"] = f"{self.sl_time(test)}（{verdict}）"
            out["Shelf Life"] = self.shelf_life()
        return out

    def od_conclusions(self) -> dict[str, str]:
        if not self.od:
            return {}
        return {f"Optical Density｜{label}": self.od_value(names) for label, names in self.od_groups()}

    # ---------------------------------------------------------- 封面
    def cover(self) -> dict[str, Any]:
        cartridge = " ".join(part for part in (self.cart_vendor, self.cartridge) if part)
        # 墨水那一段只在「產品名稱和墨水名稱不同」或「有填墨水廠商」時才寫（標題已經是產品名稱）
        ink = " ".join(part for part in (self.ink_vendor, self.ink) if part) \
            if self.ink_vendor or self.product != self.ink else ""
        first = [f"Ink {ink}" if ink else None,
                 f"Cartridge {cartridge}" if cartridge else None,
                 f"Ink batch {self.batch}" if self.batch else None]
        second = [f"Testing Date {self.date_range()}" if self.date_range() else None,
                  f"Technician：{self.tech}" if self.tech else None]
        lines = ["｜".join(p for p in parts if p) for parts in (first, second)]
        return {"type": "封面", "fields": {"標題": f"{self.product}\n墨水測試報告",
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
            od_rows = self.od_summary()
            groups.append([
                ([{"text": "Optical Density", "rowspan": len(od_rows)}] if i == 0 else [])
                + [{"text": label, "tone": "sub"}] + self.values(values)
                for i, (label, values) in enumerate(od_rows)])
        if self.decap:
            rows = []
            for i, cond in enumerate(self.decap):
                row = [{"text": "Decap Time", "rowspan": len(self.decap)}] if i == 0 else []
                row.append(self.decap_label(cond))
                rows.append(row + self.values(self.decap_values(cond)))
            groups.append(rows)
        if self.wf:
            wf_rows = self.wf_summary()
            groups.append([
                ([{"text": "Working Frequency", **({"rowspan": len(wf_rows)} if len(wf_rows) > 1 else {})}]
                 if i == 0 else [])
                + [{"text": label, "tone": "sub"}] + self.values(values)
                for i, (label, values) in enumerate(wf_rows)])
        if self.sub:
            groups.append([
                ([{"text": "Substrate", "rowspan": len(self.c.substrate_columns)}] if i == 0 else [])
                + [{"text": column, "tone": "sub"}] + self.values({self.sub["model"]: self.adhesion(column)})
                for i, column in enumerate(self.c.substrate_columns)])
        if self.dry:
            papers = [paper for paper in self.c.dry_papers if any(p == paper for p, _ in self.dry_groups())]
            groups.append([
                ([{"text": "Dry Time", **({"rowspan": len(papers)} if len(papers) > 1 else {})}] if i == 0 else [])
                + [{"text": paper, "tone": "sub"}]        # 英文名稱寫在 Dry Time 那一頁的「底材」（這一欄放不下兩種寫法）
                + self.values({model: self.dry_time(p, model) for p, model in self.dry_groups() if p == paper})
                for i, paper in enumerate(papers)])
        if self.cp:
            # 所有噴印條件合併成幾列，不要一個條件一列；一個機型一格（兄弟機種在同一欄）
            models = dict.fromkeys(test["model"] for test in self.cp)
            cp_rows = self.cp_rows()
            groups.append([
                ([{"text": "Continuous Printing", "rowspan": len(cp_rows)}] if i == 0 else [])
                + [{"text": label, "tone": "sub"}]
                + self.values({m: make([t for t in self.cp if t["model"] == m]) for m in models})
                for i, (label, make) in enumerate(cp_rows)])
        if self.wp:
            # 防水測試：一列——必有的最長浸泡時間之後的 OD%（折線圖在它自己那一頁）
            last = self.c.wp_times[-1]
            groups.append([[{"text": "Waterproof"}, {"text": f"{last}｜OD%", "tone": "sub"}]
                           + self.values({test["model"]: self.wp_text(self.wp_percents(test)[last]) for test in self.wp})])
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

    def od_summary(self) -> list[tuple[str, dict[str, Any]]]:
        """結論表 Optical Density 的列：``[(條件, {機型: 數值})]``。"""
        return [(label, {self.od["model"]: self.od_value(names)}) for label, names in self.od_groups()]

    def decap_label(self, cond: dict[str, Any]) -> dict[str, Any]:
        """結論表 Decap Time 這一列的條件格。"""
        return {"text": f"{cond['label']} {cond['temp']}／{cond['hum']}", "tone": "sub"}

    def decap_values(self, cond: dict[str, Any]) -> dict[str, Any]:
        """結論表 Decap Time 這一列各機型的數值。"""
        return {m: self.dt(cond["tests"][m]["result"]) for m in self.models}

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
        for t, time in enumerate(self.c.decap_times):
            row: list[Any] = [time]
            for cond in self.decap:
                row += [cond["tests"][m]["result"][t] for m in models]
            matrix.append(row)
        times = [[{"text": "條件", "rowspan": 2}, {"text": "Decap Time", "colspan": 2}], models]
        for cond in self.decap:
            times.append([f"{cond['label']} {cond['temp']}"]
                         + [key(self.dt(cond["tests"][m]["result"]), 15) for m in models])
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
            for t, time in enumerate(self.c.decap_times):
                row = [time]
                for model in models:
                    retest = (cond["tests"][model].get("retest") or {}).get(t)   # 手寫時間的補測覆蓋這一列
                    row.append({"page": retest["page"] if retest else cond["tests"][model]["page"],
                                "strip": retest["strip"] if retest else t + 1, "part": "front", "size": "decap_front"})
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
            dt = [[model, key(self.dt(cond["tests"][model]["result"]), 17)] for model in models]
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
                for i, time in enumerate(self.c.decap_times):
                    row = [time]
                    for test in tests:
                        strip = shelf["strips"].get(test["page"], range(1, len(self.c.decap_times) + 1))[i]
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
        grade_text = self.c.wf_grades
        _require(len(self.c.wf_columns) == 4,
                 f"Working Frequency 的版面目前只定義了 4 個等級欄（這個類型有 {len(self.c.wf_columns)} 個）："
                 "先向使用者提案版面")
        slides = []
        for test in self.wf["tests"]:
            freqs, columns, inch = self.wf_freqs(test), self.wf_columns(test), bool(test.get("inch"))
            _require(not inch or len(columns) == 1,
                     f"{testtypes.WF_INCH}的版面目前只定義了 1 個等級欄（這個類型有 {len(columns)} 個）：先向使用者提案版面")
            # 一吋速度噴印的圖形比較高：列高與圖形尺寸另外定；一頁放得下的頻率數有限
            size, height, widths = (("wf_inch", self.WF_INCH_ROW, [2.5, 7.5, 7.7]) if inch
                                    else ("wf_full", "1.2cm", [2.5, 7.5, 1.75, 1.75, 1.75, 2.45]))
            _require(not inch or len(freqs) <= self.WF_INCH_ROWS,
                     f"{testtypes.WF_INCH}一頁最多放 {self.WF_INCH_ROWS} 個頻率（這一張有 {len(freqs)} 個）：先向使用者提案版面")
            # 只寫出最高頻率，不寫各頻率的判定欄（使用者 2026-12-09）
            rows: list[Any] = [
                [{"text": "Frequency", "rowspan": 2}, {"text": "噴印", "rowspan": 2},
                 {"text": "等級", "colspan": len(columns)}],
                [column if inch else two_lines(column) for column in columns],      # 一吋只有一欄，夠寬，不必拆成兩行
            ]
            for n, (freq, grades) in enumerate(zip(freqs, self.wf_grades(test)), start=1):
                # 紙本沒有寫、也推不出來的等級（「-」）留空：報告上寫「—」（比 A 慢的頻率已經補成 A）
                rows.append([freq, {"page": test["page"], "strip": n, "part": "full", "size": size}]
                            + ["—" if grade == "-" else grade for grade in grades])
            info = [["Ink name", self.ink], ["機型", test["model"]], ["Fire Parameter", self.wf_fire(test)]]
            if test.get("cartridge"):                               # 紙本沒有寫的不寫
                info.append(["Cartridge", test["cartridge"]])
            if test.get("date"):
                info.append(["Testing Date", test["date"]])
            info.append(["Frequency", self.wf_range(test)])
            info_h = "3cm" if len(info) <= 4 else f"{len(info) * 0.66 + 0.1:.2f}cm"      # 紙本寫的項目多時跟著加高
            extras = [
                {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                 "table": {"rows": rows, "header": 2, "col_widths": widths,
                           "font_size": 13, "header_font_size": 11, "header_height": "0.6cm", "row_height": height,
                           "tones": {grade: tone for grade, _, tone in grade_text}, "vrules": [2]}},
                {"box": [PANEL_X, "3.9cm", PANEL_W, info_h],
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
            legend = [["等級", "說明"]] + [[{"text": grade, "tone": tone}, text] for grade, text, tone in grade_text]
            extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3cm"],
                           "table": {"rows": legend, "col_widths": [3.4, 7.61], "font_size": 11,
                                     "header_height": "0.66cm", "row_height": "0.66cm", "first_col": False,
                                     "align": ["center", "left"]}})
            slides.append({"type": "表格頁", "fields": {"標題": f"Working Frequency｜{self.wf_name(test)}"},
                           "extras": extras})
        return slides

    # ---------------------------------------------------------- Substrate（材質附著）
    def substrate_slides(self) -> list[dict[str, Any]]:
        sub = self.sub
        if not sub:
            return []

        adhere, (fast, slow) = self.c.adhere, self.c.substrate_columns

        def score(value: int) -> dict[str, Any]:
            return {"text": str(value), "tone": "ok" if value >= adhere else "ng"}

        items = sub["rows"]
        half = (len(items) + 1) // 2
        rows: list[Any] = [["No", "Substrates", fast, slow] * 2]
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
             "table": {"rows": [["時間", f"附著的材質數（{adhere} 分以上）"],
                                [fast, key(self.adhesion(fast), 17)], [slow, key(self.adhesion(slow), 17)]],
                       "col_widths": [3.4, 7.61], "font_size": 12, "header_height": "0.7cm", "row_height": "0.95cm",
                       "vrules": [1]}},
        ]}]

    # ---------------------------------------------------------- Continuous Printing：一個噴印條件原則上 1 頁（8 個圖形）
    def cp_count_cell(self, test: dict[str, Any], number: str) -> dict[str, Any]:
        """計數欄：紙本有標註的號碼用品牌色，標註寫在號碼下面。"""
        shown = test.get("shown") or {}
        if self.each_mark:
            labels = {shown.get(mark, mark): note for mark, note in test["marks"].items()}
        else:                       # 一次擦拭只有一張寫「擦拭」（使用者 2026-12-23）；「沒墨」照舊寫在最後一筆
            labels = {event["rep"]: event["kind"] for event in self.cp_events(test)}
            labels.update({mark: note for mark, note in test["marks"].items() if note == END_MARK})
        note = labels.get(number) or test["before"].get(number)
        cell: dict[str, Any] = {"text": [number, note] if note else number, "tone": "sub"}
        if number in labels:
            cell["color"] = "D7000F"
        return cell

    @staticmethod
    def cp_ref(pick: dict[str, Any]) -> dict[str, Any]:
        """取樣的圖形 → 規格裡的切圖寫法。"""
        if not isinstance(pick["ref"], dict):
            return {"page": pick["page"], "strip": pick["ref"], "part": "full"}
        if "strip" in pick["ref"]:           # {strip: 5, flip: true}：工具把正倒（大字：鏡像）判反的圖形
            return {"page": pick["page"], "part": "full", **pick["ref"]}
        return {"page": pick["page"], **pick["ref"]}   # {box: […]}：沒被框到的圖形（和別的疊在一起），用千分座標切

    def cp_table(self, chunk: list[dict[str, Any]], test: dict[str, Any]) -> dict[str, Any]:
        """一張投影片的取樣表。小字：一頁 8 個——「計數｜噴印」兩欄各 4 列，先左欄再右欄。"""
        per_slide = self.c.cp_per_slide
        _require(per_slide == 8, f"連續噴印的版面目前只定義了一頁 8 個（兩欄各 4 列；這個類型一頁 {per_slide} 個）："
                                 "先向使用者提案版面")
        half = (len(chunk) + 1) // 2
        rows: list[Any] = [["計數", "噴印", "計數", "噴印"]]
        for i in range(half):
            row: list[Any] = []
            for index in (i, i + half):
                if index < len(chunk):
                    pick = chunk[index]
                    row += [self.cp_count_cell(test, pick["number"]), {**self.cp_ref(pick), "size": "count"}]
                else:
                    row += [None, None]
            rows.append(row)
        return {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                "table": {"rows": rows, "col_widths": [2.75, 6.1, 2.75, 6.1], "font_size": 13,
                          "header_font_size": 11, "header_height": "0.7cm", "row_height": "3.15cm",
                          "first_col": False, "vrules": [2]}}

    def cp_slides(self) -> list[dict[str, Any]]:
        def weight_row(test: dict[str, Any]) -> list[Any]:
            """墨匣重量：紙本的三個數字（相減和紙本的消耗重量對不上時，先寫「待確認」）。"""
            weight = test["weight"]
            if not weight or PENDING in weight.values():
                pending = {"text": PENDING, "tone": "muted"}
                return [pending, pending, pending]
            return [weight["start"], weight["end"], key(weight["used"] + self.cp_unit(), 17)]

        slides = []
        for test in self.cp:
            picks = test["picks"]
            per_slide = self.c.cp_per_slide
            chunks = [picks[i:i + per_slide] for i in range(0, len(picks), per_slide)]
            for n, chunk in enumerate(chunks, start=1):
                info = [["Ink name", self.ink], ["機型", test["model"]], ["Fire Parameter", self.cp_fire(test)]]
                if test["cartridge"]:                                   # 紙本沒有寫的不寫
                    info.append(["Cartridge", test["cartridge"]])
                if test["date"]:
                    info.append(["Testing Date", test["date"]])
                info.append(["Temperature", test["temp"]])
                if test["hum"]:
                    info.append(["Humidity", test["hum"]])
                info += [["噴印速度", speed(test["rate"])],
                         # 讀數有寫 span（紙上的第一筆、最後一筆；2026-12-17 起）時寫紙上的範圍
                         ["取樣的計數", "–".join(test["span"]) if test.get("span")
                          else f"{picks[0]['number']}–{picks[-1]['number']}"]]
                info_h = len(info) * 0.66 + 0.1          # 紙本寫的項目多時跟著加高
                y = 3.9 + info_h + 0.25
                extras = [
                    self.cp_table(chunk, test),
                    {"box": [PANEL_X, "3.9cm", PANEL_W, f"{info_h:.2f}cm"],
                     "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61],
                               "font_size": 11, "row_height": "0.62cm", "align": ["left", "left"]}},
                    {"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "2cm"],
                     "table": {"rows": [["墨匣初始重量", "噴印結束後的重量", "消耗重量"], weight_row(test)],
                               "col_widths": [3.67, 3.67, 3.67], "font_size": 12, "header_font_size": 11,
                               "header_height": "0.7cm", "row_height": "0.95cm", "first_col": False, "vrules": [2]}},
                ]
                title = "｜".join(part for part in ("Continuous Printing", test["temp"], speed(test["rate"]),
                                                   self.cp_tag(test)) if part)
                if len(chunks) > 1:                       # 一定要取的超過一頁的數量、用了第 2 張時才標 (1/2)、(2/2)
                    title += f" ({n}/{len(chunks)})"
                slides.append({"type": "表格頁", "fields": {"標題": title}, "extras": extras})
        return slides

    # ---------------------------------------------------------- 測試總覽（放在最後，結束頁之前）
    def model_widths(self, widths: list[float], size: float = 12) -> list[float]:
        """測試總覽的機型欄（第 3 欄）放不下最長的機型名稱時加寬，寬度從第 1 欄挪過來；放得下就不動。

        第一個案例的 X1、U2 ProS、U2 Smart 都放得下（欄寬不變）；「U2SmartONE」放不下（2026-12-11）。
        """
        longest = max((textmetrics.text_width(model, size) for model in self.r["models"]), default=0.0)
        need = math.ceil((longest / 28.3465 + 0.6) * 10) / 10      # 左右邊距各 0.2 cm，再留 0.2 cm
        extra = round(max(0.0, need - widths[2]), 1)
        if not extra:
            return widths
        return [round(widths[0] - extra, 1), widths[1], round(widths[2] + extra, 1), *widths[3:]]

    def overview_slides(self) -> list[dict[str, Any]]:
        none = self.none
        header = ["測試項目", "條件", "機型", "Fire Parameter", "Temperature", "Humidity", "Testing Date", "掃描頁"]
        groups: list[list[list[Any]]] = []
        if self.od:
            groups.append(self.overview_od())
        if self.decap:
            groups.append(self.overview_decap())
        if self.wf:
            tests = self.wf["tests"]
            # 條件欄：頻率範圍（一吋速度噴印、同一個機型好幾張時的編號寫在前後）；每一張都一樣時合併成一格
            conds = ["｜".join(part for part in (testtypes.WF_INCH if test.get("inch") else "", self.wf_range(test),
                                                self.wf_tag(test)) if part) for test in tests]
            same = len(set(conds)) == 1
            groups.append([
                ([{"text": "Working Frequency", "rowspan": len(tests)}] if n == 0 else [])
                + ([{"text": conds[0], "rowspan": len(tests)}] if same and n == 0 else [] if same else [conds[n]])
                + [test["model"], self.wf_fire(test), none, none, test.get("date") or none, str(test["page"])]
                for n, test in enumerate(tests)])
        if self.sub:
            sub = self.sub
            groups.append([["Substrate", "／".join(self.c.substrate_columns), sub["model"], self.fire[sub["model"]], sub["temp"] or none,
                            sub["hum"] or none, sub["date"] or none, str(sub["page"])]])
        if self.dry:                      # 一種紙、一個機型一列（和 Dry Time 那幾頁、結論表同樣的順序）
            pairs = self.dry_groups()
            rows = []
            for n, (paper, model) in enumerate(pairs):
                tests = [test for test in self.dry if (test["paper"], test["model"]) == (paper, model)]
                fires = list(dict.fromkeys(fire_text(model, test["fire"], self.c.comma_params) if test.get("fire")
                                           else self.fire[model] for test in tests))
                days = sorted({test["date"] for test in tests if test.get("date")})
                rows.append(([{"text": "Dry Time", **({"rowspan": len(pairs)} if len(pairs) > 1 else {})}] if n == 0 else [])
                            + [paper, model, "／".join(fires), none, none, short_dates(days) if days else none,
                               page_ranges(sorted(test["page"] for test in tests))])
            groups.append(rows)
        # 防水測試：一個機型一列。有連續噴印時接在連續噴印的表後面（報告的頁序：連續噴印 → 防水測試），沒有時當成一般的項目
        wp_rows = self.overview_waterproof()
        if wp_rows and not self.cp:
            groups.append(wp_rows)
            wp_rows = []
        cols = self.overview_cols()
        docs = [(name, doc) for name, doc in (("Resolution", (self.od or {}).get("doc")),
                                              ("Decap Time", (self.r.get("decap") or {}).get("doc")),
                                              ("Substrate", (self.sub or {}).get("doc"))) if doc]
        ink_table = {"box": ["2.05cm", "3.9cm", "29.2cm", "1.8cm"],
                     "table": {"rows": [["Ink name", "Cartridge", "Ink batch", "Technician", "文件編號"],
                                        [self.ink, self.cartridge or none, self.batch or none, self.tech or none,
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
        if not groups:                    # 前面幾個項目都沒有做：第一頁只留表頭資訊，不放空的表格
            pages = [[ink_table]]
        cp_rows = [                       # 一個噴印條件一列；紙本沒有寫的（日期）寫「—」
            ([{"text": "Continuous Printing", "rowspan": len(self.cp)}] if n == 0 else [])
            + ["｜".join(part for part in (speed(test["rate"]), self.cp_tag(test)) if part), test["model"],
               self.cp_fire(test), test["temp"], test["hum"] or none,
               test["date"] or none, page_ranges(test["pages"])]
            for n, test in enumerate(self.cp)]
        cp_placed = False
        if sum(len(group) for group in groups) > OVERVIEW_FIRST:
            # 第一頁放不下（表頭資訊下面最多 OVERVIEW_FIRST 列）：依測試項目分頁，一個項目不拆開；
            # 連續噴印放得進最後一頁就接在後面，不另外多一頁
            chunks: list[list[list[list[Any]]]] = [[]]
            for group in groups:
                limit = OVERVIEW_FIRST if len(chunks) == 1 else OVERVIEW_NEXT
                _require(len(group) <= OVERVIEW_NEXT, f"測試總覽：一個測試項目有 {len(group)} 列，一頁放不下：先向使用者提案怎麼排")
                if chunks[-1] and sum(len(g) for g in chunks[-1]) + len(group) > limit:
                    chunks.append([])
                chunks[-1].append(group)
            if cp_rows and len(chunks) > 1 \
                    and sum(len(g) for g in chunks[-1]) + len(cp_rows) + len(wp_rows) <= OVERVIEW_NEXT:
                chunks[-1].append(cp_rows)
                if wp_rows:
                    chunks[-1].append(wp_rows)
                cp_placed = True
            pages = []
            for n, chunk in enumerate(chunks):
                marks, at = [], 1
                for group in chunk[:-1]:
                    at += len(group)
                    marks.append(at)
                box = ["2.05cm", "5.85cm", "29.2cm", "11.6cm"] if n == 0 else ["2.05cm", "3.9cm", "29.2cm", "13.6cm"]
                table = {"box": box, "table": {"rows": [header] + [row for group in chunk for row in group], **cols,
                                               "vrules": [2], "hrules": marks}}
                pages.append([ink_table, table] if n == 0 else [table])
        if self.cp and not cp_placed:
            # 防水測試的列接在連續噴印後面，中間畫分組線（沒有防水測試時表格和以前一樣）
            more = {"hrules": [1 + len(cp_rows)]} if wp_rows else {}
            if not groups and len(cp_rows) + len(wp_rows) <= 12:      # 只做了連續噴印（與防水測試）：和表頭資訊放在同一頁
                pages[0].append({"box": ["2.05cm", "5.85cm", "29.2cm", "11.6cm"],
                                 "table": {"rows": [header] + cp_rows + wp_rows, **cols, "vrules": [2], **more}})
            else:
                _require(not wp_rows or len(cp_rows) + len(wp_rows) <= OVERVIEW_NEXT,
                         f"測試總覽：連續噴印與防水測試共 {len(cp_rows) + len(wp_rows)} 列，一頁放不下：先向使用者提案怎麼排")
                pages.append([{"box": ["2.05cm", "3.9cm", "29.2cm", "13.6cm"],
                               "table": {"rows": [header] + cp_rows + wp_rows, **cols, "vrules": [2], **more}}])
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
            cols_2 = {**cols, "col_widths": self.model_widths([4.4, 3.5, 2.5, 4.2, 4.0, 3.0, 4.5, 3.1])}
            pages.append([{"box": ["2.05cm", "3.9cm", "29.2cm", "13.6cm"],
                           "table": {"rows": [header] + sl_rows, **cols_2, "vrules": [2]}}])
        for extras in pages:
            for extra in extras:
                if extra["table"]["rows"][0] == header:
                    extra["table"] = self.fit_fire(extra["table"])
        total = len(pages)
        return [{"type": "表格頁",
                 "fields": {"標題": "測試總覽" if total == 1 else f"測試總覽 ({n}/{total})"}, "extras": extras}
                for n, extras in enumerate(pages, start=1)]

    @staticmethod
    def fit_fire(table: dict[str, Any]) -> dict[str, Any]:
        """測試總覽的 Fire Parameter 欄（第 4 欄）放不下最長的參數時加寬，寬度從第 1 欄挪過來；放得下就不動
        （和 :meth:`model_widths` 同一個做法）。紙本的參數被紙邊切掉、照讀到的寫並加「…」時會比較寬（2026-12-17）。"""
        rows, widths, size = table["rows"], table["col_widths"], table.get("font_size", 12)

        def column(index: int) -> list[str]:
            texts = []
            for row in rows:
                at = index - (len(rows[0]) - len(row))          # 跨列的格子在後面幾列沒有寫：欄的位置往前移
                if 0 <= at < len(row):
                    cell = row[at]
                    texts.append(str(cell["text"] if isinstance(cell, dict) else cell))
            return texts

        def need(index: int) -> float:
            longest = max((textmetrics.text_width(text, size) for text in column(index)), default=0.0)
            return math.ceil((longest / 28.3465 + 0.6) * 10) / 10      # 左右邊距各 0.2 cm，再留 0.2 cm

        extra = round(max(0.0, need(3) - widths[3]), 1)
        if not extra:
            return table
        _require(round(widths[0] - extra, 1) >= need(0),
                 "測試總覽：Fire Parameter 欄放不下，第 1 欄也挪不出寬度——先向使用者提案怎麼排")
        return {**table, "col_widths": [round(widths[0] - extra, 1), *widths[1:3], round(widths[3] + extra, 1), *widths[4:]]}

    def overview_cols(self) -> dict[str, Any]:
        """測試總覽表格的欄寬、字級與列高。"""
        return {"col_widths": self.model_widths([6.7, 3.6, 2.7, 4.7, 3.2, 2.5, 3.3, 2.5]), "font_size": 12,
                "row_height": "0.84cm"}

    def overview_od(self) -> list[list[Any]]:
        od, none = self.od, self.none
        return [["Resolution／Optical Density", "—", od["model"], self.fire[od["model"]], od["temp"] or none,
                 od["hum"] or none, od["date"] or none, str(od["page"])]]

    def overview_decap(self) -> list[list[Any]]:
        rows = []
        for cond in self.decap:
            for n, model in enumerate(self.models):
                first = [{"text": "Decap Time", "rowspan": len(self.models)},
                         {"text": f"{cond['label']}", "rowspan": len(self.models)}] if n == 0 else []
                # 補充噴印另外掃的頁，併在所屬機型的掃描頁後面
                pages = [cond["tests"][model]["page"]] + sorted(
                    {item["page"] for item in cond["extra"] + cond["retests"] if item["model"] == model}
                    - {cond["tests"][model]["page"]})
                rows.append(first + [model, self.fire[model], cond["temp"], cond["hum"], cond["date"],
                                     "、".join(str(p) for p in pages)])
        return rows

    # ---------------------------------------------------------- 整份
    def item_slides(self) -> dict[str, Callable[[], list[dict[str, Any]]]]:
        """每個測試項目的頁（抗 UV 測試還沒有定義：沒有收到過紙本）。"""
        return {"od": self.od_slides, "decap": self.decap_slides, "wf": self.wf_slides,
                "substrate": self.substrate_slides, "dry": self.dry_slides, "cp": self.cp_slides,
                "waterproof": self.waterproof_slides, "shelf_life": self.shelf_slides}

    def spec(self) -> dict[str, Any]:
        # 頁序（使用者 2026-12-16）：封面、結論、各測試項目（testtypes.REPORT_ORDER 的順序）、測試總覽、封底
        slides = [self.cover()]
        slides += self.conclusion()
        made = self.item_slides()
        for key in testtypes.REPORT_ORDER:
            if key in made:
                slides += made[key]()
        slides += self.overview_slides()          # 測試總覽放在最後（結束頁之前）
        slides.append({"type": "結束"})
        return {"title": f"{self.product} 墨水測試報告",
                "options": {"image_max_dpi": 400, "image_sizes": self.image_sizes()},
                "slides": slides}

    def image_sizes(self) -> dict[str, list[str]]:
        """同類噴印的固定尺寸（規格的 ``options.image_sizes``）。"""
        return {**IMAGE_SIZES, **self.dry_sizes()}

    def dry_sizes(self) -> dict[str, list[str]]:
        """有乾燥時間的報告才多一個尺寸（沒有的報告規格不變）。"""
        return {"wipe": WIPE_SIZE} if self.dry else {}


class LargeTextComposer(Composer):
    """一吋墨匣：連續噴印是大字（單行、一個字就是整個噴印高度）。其餘的頁和半吋相同。

    一頁 6 個（使用者 2026-12-11：「邏輯跟小字一樣，改變的只有噴印的字體大小，PPT 展示 6 個圖」）：
    「計數｜噴印」一欄 6 列，依計數由小到大由上往下排；圖形調成一樣大（``count_large``）。
    一欄 6 列與圖形的尺寸是提案（第一個案例 DP-3K-2 的試做版），使用者還沒有確認。
    """

    COUNT_LARGE = ["9.8cm", "1.84cm"]         # 大字圖形的固定尺寸（第一個案例 71 個圖形的長寬比中位數 5.33）
    # 一吋的噴嘴測試圖形（One Inch Resolution／One Inch Decap Time 的表單）。第一個案例 X1 的圖形比 U2SmartONE 窄一半
    # （整條的長寬比 4.1 與 8.2、前段 1.3 與 2.5）。使用者 2026-12-14（看過第八版後）：「比較扁的圖，例如 OD 跟 Decap，
    # 一律要把他的尺寸拉寬到一致，不修圖但要調整尺寸」——所以都調成同一個尺寸（比例＝比較寬的 U2SmartONE），
    # 比較窄的 X1 拉寬約 1.95 倍。這是指定的，不是切圖出錯：這幾張圖的變形警告上限放寬到 INCH_STRETCH。
    OD_INCH_FULL = ["11.2cm", "1.35cm"]
    DECAP_INCH_FRONT = ["2.95cm", "1.18cm"]
    INCH_STRETCH = 2.2
    OD_INCH_SHEETS = 3                        # OD 一頁放幾張紙本（Recovery 的列不用：一張只剩 1st 一列；分頁的單位照舊）

    def image_sizes(self) -> dict[str, list[str]]:
        sizes = {**IMAGE_SIZES, "count_large": self.COUNT_LARGE, "wf_inch": WF_INCH_SIZE, **self.dry_sizes()}
        if self.od:                           # 有做的報告才多這個尺寸（沒有做的報告規格不變）
            sizes["od_inch_full"] = self.OD_INCH_FULL
        if self.decap:
            sizes["decap_inch_front"] = self.DECAP_INCH_FRONT
        return sizes

    # ------------------------------------------------------ OD（One Inch Resolution：一個機型一張）
    def sheet_fire(self, model: str, own: str | None) -> str:
        """這一張（這一組）紙本自己寫的參數；沒寫的用這一份報告這個機型的。"""
        return fire_text(model, own, self.c.comma_params) if own else self.fire[model]

    def od_mask(self, sheet: dict[str, Any]) -> str | None:
        """這一張用的遮罩（使用者 2026-12-14：U2SmartONE 默認 Mask 75%，X1 紙本有寫才有）。"""
        if sheet["mask"]:
            return sheet["mask"]
        return self.c.od_mask if sheet["model"] in self.c.od_mask_default else None

    def od_mask_text(self, sheet: dict[str, Any]) -> str | None:
        """報告上的寫法：紙本沒寫、是機型默認的，標「默認」。"""
        mask = self.od_mask(sheet)
        return f"{mask}（默認）" if mask and not sheet["mask"] else mask

    @staticmethod
    def od_base(condition: str) -> str:
        return condition.split(" (")[0].strip()

    def od_sheet_groups(self, sheet: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
        """一張紙本裡，一種解析度一組列。"""
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in sheet["rows"]:
            groups.setdefault(self.od_base(row["condition"]), []).append(row)
        return list(groups.items())

    @staticmethod
    def od_best(rows: list[dict[str, Any]]) -> str:
        """OD 值＝這一組要用的讀值（1st；Recovery 的列已經去掉）的最高值。有讀不到的位數（寫「?」）時，
        那一位最高是 9——讀得到的最高值已經不低於它，最高值才確定；否則寫「待確認」。"""
        values = [v for row in rows for v in row["values"]]
        whole = [v for v in values if UNREAD not in v]
        best = max(whole, key=float) if whole else None
        if best is not None and all(float(v.replace(UNREAD, "9")) <= float(best) for v in values if UNREAD in v):
            return best
        return PENDING

    def od_label(self, sheet: dict[str, Any], base: str) -> str:
        mask = self.od_mask(sheet)
        return f"{base}｜{mask}" if mask else base

    def od_summary(self) -> list[tuple[str, dict[str, Any]]]:
        """結論表：一種「解析度（＋遮罩）」一列，各機型一格（沒有遮罩的排前面）。"""
        rows: dict[str, dict[str, Any]] = {}
        for sheet in sorted(self.od["sheets"], key=lambda sh: bool(self.od_mask(sh))):
            for base, group in self.od_sheet_groups(sheet):
                found = rows.setdefault(self.od_label(sheet, base), {})
                _require(sheet["model"] not in found,
                         f"OD：{sheet['model']} 的「{self.od_label(sheet, base)}」有兩張紙本：取哪一張、怎麼呈現先問使用者")
                best = self.od_best(group)
                found[sheet["model"]] = {"text": PENDING, "tone": "muted"} if best == PENDING else best
        return list(rows.items())

    def od_conclusions(self) -> dict[str, str]:
        if not self.od:
            return {}
        return {f"Optical Density｜{label}｜{model}": value["text"] if isinstance(value, dict) else value
                for label, values in self.od_summary() for model, value in values.items()}

    def od_dates(self) -> list[str]:
        return [sheet["date"] for sheet in (self.od or {}).get("sheets", []) if sheet["date"]]

    def od_slides(self) -> list[dict[str, Any]]:
        if not self.od:
            return []
        sheets, per = self.od["sheets"], self.OD_INCH_SHEETS
        chunks = [sheets[i:i + per] for i in range(0, len(sheets), per)]
        notes = any(sheet.get("note") for sheet in sheets)
        names = ["Ink name", "Cartridge", "Ink batch", "機型", "遮罩", "Fire Parameter", "Testing Date", "Temperature",
                 "Humidity"] + (["手寫標註"] if notes else [])
        widths = [2.2, 3.1, 2.45, 2.9, 4.05, 3.6, 2.85, 2.9, 2.15] + ([2.8] if notes else [])   # 內容最寬的字＋邊距
        widths = [round(w * 29.2 / sum(widths), 2) for w in widths]
        slides = []
        for n, chunk in enumerate(chunks, start=1):
            info: list[Any] = [names]
            for i, sheet in enumerate(chunk):
                common = [{"text": value, "rowspan": len(chunk)} if value else {**self.none, "rowspan": len(chunk)}
                          for value in (self.ink, self.cartridge, self.batch)] if i == 0 else []
                info.append(common + [sheet["model"], self.od_mask_text(sheet) or self.none,
                                      self.sheet_fire(sheet["model"], sheet.get("fire")), sheet["date"] or self.none,
                                      sheet["temp"] or self.none, sheet["hum"] or self.none]
                            + ([sheet.get("note") or self.none] if notes else []))
            rows: list[Any] = [
                [{"text": "機型", "rowspan": 2}, {"text": "Test Conditions", "colspan": 2, "rowspan": 2},
                 {"text": "Test Pattern", "rowspan": 2}, {"text": "Optical Density", "colspan": 5}],
                ["C", "M", "Y", "K", "最高值"],
            ]
            hrules, at = [], 2
            for sheet in chunk:
                mask = self.od_mask_text(sheet)
                first = True
                for base, group in self.od_sheet_groups(sheet):
                    best = self.od_best(group)
                    for k, item in enumerate(group):
                        row: list[Any] = []
                        if first:
                            row.append({"text": sheet["model"], "rowspan": len(sheet["rows"])})
                            first = False
                        if k == 0:
                            row.append({"text": [base, {"text": mask, "font_size": 11}] if mask else base,
                                        "rowspan": len(group)})
                        row.append(item["run"])
                        row.append({"page": sheet["page"], "strip": item["strip"], "part": "full", "size": "od_inch_full",
                                    "stretch_limit": self.INCH_STRETCH})
                        row += [{"text": v, "bold": True} if v == best else v for v in item["values"]]
                        if k == 0:
                            row.append({"text": PENDING, "tone": "muted", "rowspan": len(group)} if best == PENDING
                                       else {"text": best, "tone": "key", "font_size": 17, "rowspan": len(group)})
                        rows.append(row)
                at += len(sheet["rows"])
                hrules.append(at)
            top = 3.95 + 0.7 * (len(chunk) + 1) + 0.35
            title = "Resolution｜Optical Density" + (f" ({n}/{len(chunks)})" if len(chunks) > 1 else "")
            slides.append({"type": "表格頁", "fields": {"標題": title}, "extras": [
                {"box": ["2.05cm", "3.95cm", "29.2cm", f"{0.7 * (len(chunk) + 1) + 0.1:.2f}cm"],
                 "table": {"rows": info, "col_widths": widths, "font_size": 11, "header_font_size": 11,
                           "header_height": "0.7cm", "row_height": "0.7cm", "first_col": False, "vrules": [3]}},
                {"box": ["2.05cm", f"{top:.2f}cm", "29.2cm", "10.7cm"],
                 "table": {"rows": rows, "header": 2, "col_widths": [3.45, 4.05, 2.45, 11.4, 1.38, 1.38, 1.38, 1.38, 2.33],
                           "font_size": 13, "header_height": "0.65cm", "row_height": "1.55cm", "vrules": [4, 8],
                           "hrules": hrules[:-1]}},
            ]})
        return slides

    # ------------------------------------------------------ Decap（One Inch Decap Time：每個 Testing Time 後面一列 Recovery）
    def decap_common(self, cond: dict[str, Any], field: str) -> str | None:
        """各機型這個欄位（temp、hum）都一樣時回傳它，不一樣（各組在不同天測、溫濕度略有不同）回傳 None。"""
        values = {cond["tests"][model][field] for model in self.models}
        return values.pop() if len(values) == 1 else None

    def decap_name(self, cond: dict[str, Any]) -> str:
        """「高溫 35°C」；各機型的溫度不一樣時只寫「室溫」。"""
        temp = self.decap_common(cond, "temp")
        return f"{cond['label']} {temp}" if temp else cond["label"]

    @staticmethod
    def decap_env(test: dict[str, Any]) -> str:
        return "／".join(part for part in (test["temp"], test["hum"]) if part)

    def decap_label(self, cond: dict[str, Any]) -> dict[str, Any]:
        temp, hum = self.decap_common(cond, "temp"), self.decap_common(cond, "hum")
        same = temp and (hum or all(cond["tests"][m]["hum"] is None for m in self.models))
        text = f"{cond['label']} {'／'.join(part for part in (temp, hum) if part)}" if same else cond["label"]
        return {"text": text, "tone": "sub"}

    def decap_values(self, cond: dict[str, Any]) -> dict[str, Any]:
        """各機型的 Decap Time；各機型的溫濕度不一樣時，第二行小字寫這個機型的溫濕度。"""
        same = self.decap_label(cond)["text"] != cond["label"]
        out: dict[str, Any] = {}
        for model in self.models:
            test = cond["tests"][model]
            time = self.dt(test["result"])
            tone = "muted" if time == PENDING else "key"
            if same:
                out[model] = {"text": time, "tone": tone, "font_size": 17}
            else:
                out[model] = {"text": [{"text": time, "tone": tone, "font_size": 14},
                                       {"text": self.decap_env(test), "font_size": 11, "bold": False, "tone": "muted"}]}
        return out

    def decap_dates(self) -> list[str]:
        return [day for cond in self.decap for test in cond["tests"].values() for day in test["dates"]]

    def decap_strip(self, test: dict[str, Any], row: int) -> dict[str, Any]:
        """表單第幾列（0 起算：BASELINE、Recovery、1 MIN、Recovery…）的噴印：一張紙本 ``decap_sheet_rows`` 列。"""
        per = self.c.decap_sheet_rows
        return {"page": test["pages"][row // per], "strip": row % per + 1, "part": "front", "size": "decap_inch_front",
                "stretch_limit": self.INCH_STRETCH}

    @staticmethod
    def decap_cell(result: str) -> Any:
        return {"text": PENDING, "tone": "muted", "font_size": 10} if result == UNREAD else result

    def decap_slides(self) -> list[dict[str, Any]]:
        """和半吋一樣一個 Testing Time 一列（使用者 2026-12-14：Recovery 的數據完全不用，也不放進報告）；
        不同的是一組 4 張紙本、表頭（日期、溫濕度、參數）是各機型自己的。"""
        if not self.decap:
            return []
        _require(1 <= len(self.models) <= 2,
                 f"Decap Time 的版面目前只定義了 1 個或 2 個機型並排（這份讀數有 {len(self.models)} 個："
                 f"{'、'.join(self.models) or '無'}）：先向使用者提案版面")
        _require(self.c.decap_recovery and self.c.decap_sheet_rows,
                 f"{self.t.name}的 Decap 表單沒有定義 Recovery 列與一張幾列：先問使用者")
        models, n, times = self.models, len(self.decap), self.c.decap_times
        k = len(models)                      # 1 個機型（第二個一吋案例，2026-12-17）或 2 個並排
        # ---- 結果總表 ----
        head1: list[Any] = [{"text": "Testing Time", "rowspan": 2}]
        head2: list[Any] = []
        for cond in self.decap:
            head1.append({"text": self.decap_label(cond)["text"], "colspan": k})
            head2 += models
        matrix = [head1, head2]
        for t, time in enumerate(times):
            matrix.append([time] + [self.decap_cell(cond["tests"][m]["result"][t]) for cond in self.decap for m in models])
        summary = [[{"text": "條件", "rowspan": 2}, {"text": "Decap Time", "colspan": k}], models]
        for cond in self.decap:
            summary.append([self.decap_name(cond)]
                           + [key(self.dt(cond["tests"][m]["result"]), 15) for m in models])
        slides = [{"type": "表格頁", "fields": {"標題": "Decap Time｜結果總表"}, "extras": [
            {"box": ["2.05cm", "3.95cm", "20.0cm", "12.6cm"],
             "table": {"rows": matrix, "header": 2, "col_widths": [2.9] + [round(17.1 / (k * n), 2)] * (k * n),
                       "font_size": 13, "header_font_size": 10, "header_height": "0.68cm", "row_height": "1.12cm",
                       "tones": {"OK": "ok", "NG": "ng"}, "vrules": [1 + k * i for i in range(n)]}},
            {"box": ["22.5cm", "3.95cm", "8.75cm", "6cm"],
             "table": {"rows": summary, "header": 2, "col_widths": [2.75] + [3.0] * k, "font_size": 12,
                       "header_font_size": 11, "row_height": "1.1cm", "vrules": list(range(1, k + 1))}},
        ]}]
        # ---- 一個溫度一頁：每個 Testing Time 一列，各機型的前段噴印與 Conclusion ----
        for cond in self.decap:
            head1 = [{"text": "Testing Time", "rowspan": 2}]
            head2 = []
            for model in models:
                fire = self.sheet_fire(model, cond["tests"][model].get("fire"))
                head1.append({"text": f"{model}（{fire}）", "colspan": 2})
                head2 += ["噴印（前段）", "Conclusion"]
            rows: list[Any] = [head1, head2]
            for t, time in enumerate(times):
                row: list[Any] = [time]
                for model in models:
                    test = cond["tests"][model]
                    # 表單上每個 Testing Time 後面那一列是 Recovery（不用）：第 t 個 Testing Time 是表單的第 2t 列；
                    # 手寫時間的補測（使用者 2026-12-17）覆蓋這一列
                    retest = (test.get("retest") or {}).get(t)
                    strip = self.decap_strip(test, 2 * t)
                    if retest:
                        strip = {**strip, "page": retest["page"], "strip": retest["strip"]}
                    row += [strip, self.decap_cell(test["result"][t])]
                rows.append(row)
            info = [["Ink name", self.ink], ["Cartridge", self.cartridge], ["Ink batch", self.batch]]
            info += [["Technician", self.tech]] if self.tech else []
            extras = [
                {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                 "table": {"rows": rows, "header": 2, "col_widths": [3.3] + [4.3, 2.9] * k, "font_size": 13,
                           "header_font_size": 10, "header_height": "0.68cm", "row_height": "1.38cm",
                           "tones": {"OK": "ok", "NG": "ng"}, "vrules": [1, 3][:k]}},
                {"box": [PANEL_X, "3.9cm", PANEL_W, "3cm"],
                 "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                           "row_height": "0.66cm", "align": ["left", "left"]}},
            ]
            y = 3.9 + len(info) * 0.66 + 0.35

            def per_model(make: Callable[[dict[str, Any]], Any]) -> list[Any]:
                return [make(cond["tests"][model]) for model in models]

            env = [["", *models],
                   ["Testing Date", *per_model(lambda test: short_dates(test["dates"]) if test["dates"] else self.none)],
                   ["Temperature", *per_model(lambda test: test["temp"])],
                   ["Humidity", *per_model(lambda test: test["hum"] or self.none)],
                   ["Decap Time", *per_model(lambda test: key(self.dt(test["result"]), 17))]]
            extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "4.6cm"],
                           "table": {"rows": env, "col_widths": [2.89] + [round(8.12 / k, 2)] * k, "font_size": 11,
                                     "header_font_size": 11, "header_height": "0.7cm", "row_height": "0.85cm",
                                     "vrules": [1]}})
            y += 0.7 + 4 * 0.85 + 0.35
            if cond["extra"]:
                # 表格下面另外加印的噴印（沒有標 re 的）：依直線判定，表頭寫「直線判定」和紙本的紀錄區分
                ex_rows: list[Any] = [["機型", "手寫標註", "補充噴印（前段）", "直線判定"]]
                for item in cond["extra"]:
                    ex_rows.append([item["model"], item["label"],
                                    {"page": item["page"], "strip": item["strip"], "part": "front",
                                     "size": "decap_inch_front", "stretch_limit": self.INCH_STRETCH}, item["verdict"]])
                extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "5cm"],
                               "table": {"rows": ex_rows, "col_widths": [3.0, 2.2, 3.5, 2.31], "font_size": 11,
                                         "header_font_size": 10, "header_height": "0.7cm", "row_height": "1.38cm",
                                         "tones": {"OK": "ok", "NG": "ng"}}})
            slides.append({"type": "表格頁", "fields": {"標題": f"Decap Time｜{self.decap_name(cond)}"},
                           "extras": extras})
        return slides

    # ------------------------------------------------------ 測試總覽（一吋的 OD、Decap：一張／一組一列）
    def overview_cols(self) -> dict[str, Any]:
        if not (self.od or self.decap):
            return super().overview_cols()
        # 一組 Decap 會跨兩天、X1 的參數有比較長的寫法：欄寬重新分配、字級小一號
        return {"col_widths": self.model_widths([6.05, 4.8, 3.0, 4.25, 2.9, 2.15, 4.05, 2.0], 11), "font_size": 11,
                "row_height": "0.84cm"}

    def overview_od(self) -> list[list[Any]]:
        sheets, none = self.od["sheets"], self.none
        rows = []
        for n, sheet in enumerate(sheets):
            labels = "、".join(self.od_label(sheet, base) for base, _ in self.od_sheet_groups(sheet))
            rows.append(([{"text": "Resolution／Optical Density", **({"rowspan": len(sheets)} if len(sheets) > 1 else {})}]
                         if n == 0 else [])
                        + [labels, sheet["model"], self.sheet_fire(sheet["model"], sheet.get("fire")),
                           sheet["temp"] or none, sheet["hum"] or none, sheet["date"] or none, str(sheet["page"])])
        return rows

    def overview_decap(self) -> list[list[Any]]:
        rows = []
        total = len(self.decap) * len(self.models)
        for i, cond in enumerate(self.decap):
            for n, model in enumerate(self.models):
                test = cond["tests"][model]
                first = [{"text": "Decap Time", "rowspan": total}] if i == 0 and n == 0 else []
                first += [{"text": cond["label"], "rowspan": len(self.models)}] if n == 0 else []
                pages = sorted(set(test["pages"]) | {item["page"] for item in cond["extra"] + cond["retests"] if item["model"] == model})
                rows.append(first + [model, self.sheet_fire(model, test.get("fire")), test["temp"],
                                     test["hum"] or self.none,
                                     short_dates(test["dates"]) if test["dates"] else self.none, page_ranges(pages)])
        return rows

    def cp_table(self, chunk: list[dict[str, Any]], test: dict[str, Any]) -> dict[str, Any]:
        per_slide = self.c.cp_per_slide
        _require(per_slide == 6, f"大字連續噴印的版面只定義了一頁 6 個（一欄 6 列；這個類型一頁 {per_slide} 個）："
                                 "先向使用者提案版面")
        rows: list[Any] = [["計數", "噴印"]]
        for pick in chunk:
            rows.append([self.cp_count_cell(test, pick["number"]), {**self.cp_ref(pick), "size": "count_large"}])
        return {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
                "table": {"rows": rows, "col_widths": [3.7, 14.0], "font_size": 14,
                          "header_font_size": 11, "header_height": "0.7cm", "row_height": "2.15cm",
                          "first_col": False}}


# 每個測試類型用哪一個 Composer。新的類型要明確登記在這裡（報告內容和別的類型一樣時登記同一個）——
# 沒有登記的類型不會默默套用別的類型的排法。
# 一吋的兩個類型（使用者 2026-12-10、12-11 的說明）：連續噴印是大字、每頁 6 個——只有連續噴印頁的表格不一樣
# （``LargeTextComposer``），其餘的頁和算法都相同。水性的乾燥時間（使用者 2026-12-11 說明後定義；``dry_slides``）
# 寫在共用的 Composer 裡：讀數有 ``dry`` 才會排出來，而只有水性的類型能寫 ``dry``——溶劑的報告不受影響。
COMPOSERS: dict[str, type[Composer]] = {
    testtypes.SOLVENT_HALF: Composer,
    testtypes.SOLVENT_ONE: LargeTextComposer,
    testtypes.WATER_HALF: Composer,
    testtypes.WATER_ONE: LargeTextComposer,
}


def logic(readings: dict[str, Any]) -> str:
    """這份讀數用的邏輯版本（＝它的測試類型的 ``logic``）。"""
    return testtypes.get(readings.get("test_type")).logic


def compose(readings: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """讀數 → (規格, 結論數值)。讀數檔的 ``expect`` 和算出來的結論數值不一樣時停下來。"""
    try:
        test_type = testtypes.get(readings.get("test_type"))
    except testtypes.TestTypeError as exc:
        raise ComposeError(str(exc)) from exc
    _require(test_type.name in COMPOSERS,
             f"{test_type.name}還沒有指定報告的排法（compose.COMPOSERS）：報告內容先向使用者確認")
    composer = COMPOSERS[test_type.name](readings, test_type)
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


__all__ = ["COMPOSERS", "ComposeError", "Composer", "LargeTextComposer", "compose", "logic", "spec_text", "decap_time", "speed",
           "u2_params", "fire_text", "short_dates", "two_lines"]
