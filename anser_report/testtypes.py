"""測試類型（墨匣測試）：一種類型＝一套固定的工作流定義——做哪些測試項目、判斷標準是什麼、報告放什麼。

使用者 2026-12-10：目前這套工作流（Resolution／Optical Density、Decap Time、Working Frequency、Substrate、
Continuous Printing、Shelf Life）定義成**溶劑半吋墨匣測試**。其他類型的卡匣大同小異，但測試項目、判斷標準與
報告內容有些許差異，所以分開定義、不混用。使用者說明的差異（2026-12-10）：

* **溶劑一吋墨匣測試**——和溶劑半吋幾乎相同，只有連續噴印噴印的是大字噴印，其餘都相同；
* **水性半吋墨匣測試**——和溶劑半吋的差異只有：不測附著力，改測乾燥時間（水性墨水噴印在銅板紙與牛皮紙上，
  然後擦拭，測試乾燥時間）；
* **水性一吋墨匣測試**——和水性半吋的差別只有連續噴印使用大字噴印。

每份報告都要指定測試類型（``anser-report new --type``、``readings.yaml`` 的 ``test_type``）：

* **沒有預設值**——使用者沒有說是哪一種墨匣的測試時先問，不要自己選；
* 不認得的類型會停下來——新的類型先請使用者說明它和已定義的類型差在哪裡，不要直接套用別的類型的規則；
* 類型裡**還沒有定義完的項目**（``Item.pending``：還沒有收到過紙本的項目——目前是一吋類型的 Shelf Life，
  它用的 Decap 表單和半吋不同）做到那裡會停下來，
  訊息說明要先看紙本、向使用者確認什麼。其餘的項目照定義做。

一個類型的內容：

* ``items``——測試項目（依報告上的順序）與各項目的判斷標準（文字是給人看的，寫進 ``docs/testtypes.md``）；
* ``criteria``——判斷標準裡會用到的數值（:mod:`anser_report.compose` 與 :mod:`anser_report.readings` 只從這裡拿，
  不另外寫死）；
* ``logic``——這個類型的排法與算法的版本（寫進檔案資訊）；排法本身在 :mod:`anser_report.compose`
  （``COMPOSERS``：每個類型用哪一個 Composer），判定條件在 :mod:`anser_report.classify`。

新增一個類型的做法見 ``docs/testtypes.md`` 最後一節（由 :func:`markdown` 產生）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any

from .job import JobError


class TestTypeError(JobError):
    """沒有指定測試類型、或不認得這個類型（訊息會直接印給操作的人看）。"""

    __test__ = False          # 名稱是 Test 開頭，但不是 pytest 的測試類別


@dataclass(frozen=True)
class Criteria:
    """判斷標準裡的數值。每個類型各有一份；改了＝這個類型的判斷標準改了（要使用者確認，並更新 ``logic``）。"""

    # ---- Decap Time／Shelf Life ----
    decap_times: tuple[str, ...]                    # 表單上的 Testing Time，由上到下
    shelf_base: str                                 # Shelf life 和哪個條件的 Decap 比（同一個機型）
    # ---- Working Frequency ----
    wf_columns: tuple[str, ...]                     # 每個頻率手寫的等級，依序是什麼
    wf_grades: tuple[tuple[str, str, str], ...]     # (等級, 說明, 標色)，由高到低
    wf_judge: int                                   # 用第幾個等級判定（0 起算）
    wf_pass: str                                    # 達標的等級
    # ---- Substrate ----
    score_max: int                                  # 分數 0–score_max
    adhere: int                                     # 幾分以上算附著
    substrate_columns: tuple[str, ...]              # 每種材質的兩個分數是什麼
    # ---- Continuous Printing ----
    cp_text: str                                    # 計數噴印的字：small＝4 行的小字，large＝單行的大字
    cp_per_slide: int                               # 一張投影片幾個圖形
    cp_limit: int                                   # 一個噴印條件最多幾個
    wipe_gap: int                                   # 擦拭前後的計數相差超過這個數＝異常
    cp_humidity: dict[str, str] = field(default_factory=dict)       # 溫度 → 濕度（紙本沒寫時依溫度寫）
    same_wipe: int = 200                            # 兩個擦拭（抽墨）標註相差在這以內＝同一次擦拭（使用者 2026-12-23）
    # ---- 乾燥時間（水性） ----
    dry_papers: tuple[str, ...] = ()                # 噴印在哪些紙上（報告上的順序）
    dry_colors: dict[str, str] = field(default_factory=dict)        # 紙的底色（工具量的：white／kraft）→ 哪一種紙
    dry_english: dict[str, str] = field(default_factory=dict)       # 紙的英文名稱
    dry_baseline: str = "B"                         # 紙本上「沒有擦拭的初始圖形」的標記（Baseline）
    dry_unit: str = "sec"                           # 報告上秒數的單位（紙本寫 s；使用者：用 sec 比較完整）
    dry_per_slide: int = 9                          # 一張投影片幾列（每種紙一欄，由上往下；放不下才分頁）
    # ---- 機型 ----
    siblings: tuple[tuple[str, ...], ...] = ()      # 結論表合併成一欄的兄弟機種
    comma_params: tuple[str, ...] = ()              # 機型名稱以這些字開頭的：噴印參數寫成「數字＋逗點＋空格」
    # ---- Working Frequency 的加測（一吋的類型；使用者 2026-12-11） ----
    wf_inch: tuple[str, ...] = ()                   # 一吋速度噴印每個頻率手寫的等級，依序是什麼；空的＝這個類型不加測
    wf_inch_judge: int = 0                          # 一吋速度噴印用第幾個等級判定（0 起算）
    # ---- 一吋卡匣的 OD 與 Decap（使用者 2026-12-14：呈現原則與半吋大同小異，但噴印的表格不同） ----
    inch_forms: bool = False                        # OD、Decap 用一吋的表單（One Inch Resolution／One Inch Decap Time）
    od_mask: str = ""                               # OD 多測的遮罩條件（Mask 75%：16 個點只噴印 12 個點）；空的＝沒有
    od_mask_default: tuple[str, ...] = ()           # 默認就用遮罩的機型（其他機型紙本有寫才有）
    unused_runs: tuple[str, ...] = ("Recovery",)    # 不用的數據（使用者 2026-12-14：Recovery 的數據完全不用，一吋半吋都是，
                                                    # 也不放進報告）——OD 表單標這幾種的列不算、不放
    decap_recovery: bool = False                    # Decap 的表單每個 Testing Time 後面跟著一列 Recovery（不用，但噴印照列數對）
    decap_sheet_rows: int = 0                       # Decap 一張紙本幾列（0＝整張表單一張紙；一吋 5 列，18 列分 4 張）
    # ---- 防水測試（使用者 2026-12-22：噴印在紙上、放在水中靜置一段時間、拿起烘乾後量黑度；做成折線圖） ----
    wp_initial: str = "Initial"                     # 浸水前（100%）在報告上的名稱
    wp_times: tuple[str, ...] = ("1H", "2H", "4H", "8H", "24H")     # 必有的浸泡時間（加上 Initial 就是折線圖的 X 軸）
    wp_channel: str = "K"                           # 黑度只看哪一個讀值（紙本寫 C／M／Y／K 四個；使用者 2026-12-22：只看 K）


@dataclass(frozen=True)
class Item:
    """一個測試項目在這個類型裡的定義。"""

    key: str                        # readings.yaml 與 classify 用的名稱
    name: str                       # 報告上的名稱
    standards: tuple[str, ...]      # 判斷標準（給人看的；數值由 Criteria 帶入）
    pending: str = ""               # 還沒有定義完的部分（還沒有收到過紙本）：做到這裡要先看紙本、問使用者
    paper: str = ""                 # 紙本長什麼樣子（空白＝見判定條件表 classify.TESTS）
    report: str = ""                # 報告內容（空白＝見判定條件表）


@dataclass(frozen=True)
class TestType:
    """一種墨匣測試。"""

    __test__ = False

    name: str                       # 例：溶劑半吋墨匣測試
    ink: str                        # 溶劑／水性
    size: str                       # 半吋／一吋
    logic: str                      # 排法與算法的版本（日期.報告第幾版確認的排法；.0＝還沒有試做過）
    criteria: Criteria
    items: tuple[Item, ...]         # 測試項目，依報告上的順序
    pages: tuple[str, ...]          # 報告的頁序（給人看的）
    defined: str                    # 什麼時候、依什麼定義的
    differs: str = ""               # 和哪個類型差在哪裡（使用者的說明）
    tried: str = ""                 # 做過的案例（空白＝還沒有用實際的紙本試做過）
    trial: str = ""                 # 試做過一部分、還在等使用者確認的案例（整個類型確認後改寫到 tried）

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(item.key for item in self.items)

    def item(self, key: str) -> Item:
        return next(item for item in self.items if item.key == key)

    @property
    def pending(self) -> list[str]:
        """還沒有定義完的部分（``項目：說明``）。"""
        return [f"{item.name}：{item.pending}" for item in self.items if item.pending]

    @property
    def status(self) -> str:
        if self.tried:
            return f"已確認（{self.tried}）"
        wait = f"；{len(self.pending)} 個項目要等收到紙本後確認" if self.pending else ""
        if self.trial:
            return f"試做中（{self.trial}）" + wait
        return "已定義，還沒有試做" + wait


# ---------------------------------------------------------------- 測試項目的判斷標準（文字由 Criteria 帶入數值）
CP_TEXT = {"small": "小字（同一個 8 位數號碼重複 4 行）",
           "large": "大字（單行的 8 位數號碼、一個字就是整個噴印高度；邏輯和小字一樣，只有字體大小不同——使用者 2026-12-11）"}


def _items(c: Criteria) -> dict[str, Item]:
    grades = "、".join(f"{grade}＝{text}" for grade, text, _ in c.wf_grades)
    humidity = "、".join(f"{temp}＝{hum}" for temp, hum in c.cp_humidity.items())
    # 一吋卡匣的 OD 與 Decap：2026-12-14 收到第一份紙本（DP-3K-2），使用者說明了表單不同與 Mask 75%。
    # 讀數的寫法與版面已經補上（compose.LargeTextComposer）；Recovery 的數據不用、不放（使用者 2026-12-14），
    # 結論表分「沒有遮罩」與 Mask 75% 兩列（使用者 2026-12-14 確認）。
    od_inch = () if not c.inch_forms else (
        "一吋的表單是「One Inch Resolution」：呈現原則與半吋大同小異，但噴印的表格不同（使用者 2026-12-14）；"
        "Test Conditions 是 300 x 300，各有 1st 與 Recovery（Recovery 不用），一個機型一張",
        f"多一個 {c.od_mask}：噴印時使用遮罩，消除幾個點來換取噴印筆數增加的作法——"
        "1000／0001／0100／0010 這樣的矩陣，16 個點只噴印 12 個點來換取噴印量；"
        f"{'、'.join(c.od_mask_default)} 默認 {c.od_mask}，X1 紙本有寫才有（使用者 2026-12-14）",
        f"結論表一種「解析度（＋遮罩）」一列：沒有遮罩的與 {c.od_mask} 的分開，各機型一格；"
        f"默認用遮罩的機型（{'、'.join(c.od_mask_default)}）紙本沒寫也歸在 {c.od_mask}（使用者 2026-12-14 確認）",
        "讀值有讀不到的位數（掃描時被切掉，讀數寫「?」）時不猜：讀得到的最高值已經不低於它可能的最大值才算確定，"
        "否則最高值寫「待確認」〔提案第 104 項〕",
        INCH_WIDEN,
    )
    decap_inch = () if not c.inch_forms else (
        "一吋的表單是「One Inch Decap Time」：呈現原則與半吋大同小異，但噴印的表格不同（使用者 2026-12-14）；"
        f"每個 Testing Time 後面多一列 Recovery，一張紙本 {c.decap_sheet_rows} 列——一個機型、一個溫度一組 "
        f"{-(-2 * len(c.decap_times) // c.decap_sheet_rows)} 張，表頭（日期、溫濕度、參數）是各組自己的",
        "Recovery 的數據完全不用，也不放進報告（使用者 2026-12-14）：Decap Time 只看 Testing Time 那幾列，"
        "報告上和半吋一樣一個 Testing Time 一列（噴印照表單的列數對：每個 Testing Time 後面那一條是 Recovery，跳過）",
        "讀不到的結果（掃描時被切掉、塗改；讀數寫「?」）報告上寫「待確認」；"
        "它在判定 OK 的最高時間之後時，Decap Time 也寫「待確認」〔提案第 104 項〕",
        "各機型的溫濕度不一樣時，標題只寫「室溫」，溫濕度寫在各機型自己的格子裡（使用者 2026-12-14 確認）",
        "掃描的右緣被切掉、Conclusion 欄只看得到「OK /」時：OK 有圈＝OK，OK 沒有圈＝NG（使用者 2026-12-14 確認）",
        INCH_WIDEN,
    )
    shelf_pending = "" if not c.inch_forms else (
        "一吋的 Decap 表單和半吋不同（每個 Testing Time 多一列 Recovery、一組好幾張）；Shelf life 測的就是 Decap，"
        "一吋的還沒有收到過紙本——收到後先看表單、問使用者怎麼比較與呈現，再補上讀數的寫法與版面")
    items = [
        Item("od", "Resolution／Optical Density", (
            "一種解析度一個值＝該解析度所有讀值的最高值（C／M／Y／K 四個讀值）；"
            "300 x 400 的 Single left／right 合併成一個值",
            f"{'、'.join(c.unused_runs)} 的數據完全不用，也不放進報告（使用者 2026-12-14：無論一吋還是半吋都是）——"
            "OD 值只看 1st 那一列",
            "只列數值，不判定合格與否（沒有合格標準）",
            "噴印截整個測試圖形",
        ) + od_inch),
        Item("decap", "Decap Time", (
            f"Testing Time：{'、'.join(c.decap_times)}",
            "OK／NG 先看紙本圈選的紀錄；沒有紀錄時看噴印最左邊的 10 條直線——第 1 條有缺失或斷線判 NG，"
            "10 條都完整判 OK，第 1 條完整、但第 2–10 條有缺失也判 NG",
            "手寫標「re」的是重噴，不看；沒有標 re 的補充噴印放進報告，依直線判定",
            "Decap Time＝判定為 OK 的最高 Testing Time（較短的時間 NG、較長的時間又 OK 時，仍寫 OK 的最高時間；"
            "全部 OK 寫測到的最長時間，不寫「≥」）",
            "高溫／室溫／低溫依紙本記載的溫度判定，一個溫度一頁",
            "噴印只截前段（不含後面的噴嘴編號格線）",
        ) + decap_inch),
        Item("wf", "Working Frequency", (
            f"每個頻率手寫 {len(c.wf_columns)} 個等級，依序是：{'｜'.join(c.wf_columns)}",
            "每一條旁邊手寫的數字是頻率的 K 數（3＝3K）；紙本沒有寫頻率時數噴印圖形，10 個就代表 3K–12K；"
            "等級分兩邊寫時，左邊三個字母＝ABC｜2 行 ABC｜4 行 ABC，右邊一個字母＝QR code＋一維碼（使用者 2026-12-11）",
            f"等級：{grades}（照紙本寫，不自己看圖評等級）",
            f"快速噴印都能保持 {c.wf_grades[0][0]} 時，慢速噴印一定也會是 {c.wf_grades[0][0]}：某個頻率的等級是 "
            f"{c.wf_grades[0][0]}，比它慢的頻率也必為 {c.wf_grades[0][0]}（使用者 2026-12-11）——每個等級欄各自看，"
            f"比 {c.wf_grades[0][0]} 慢、紙本沒有寫等級的頻率補成 {c.wf_grades[0][0]}",
            f"Working Frequency＝{c.wf_columns[c.wf_judge]}達 {c.wf_pass[-1]} 以上的最高頻率；不寫各頻率的判定欄",
        ) + (() if not c.wf_inch else (
            f"加測「{WF_INCH}」（使用者 2026-12-11：一吋卡匣測試的 Working Frequency 會加測一吋的速度噴印）："
            "圖形是一吋高的 QR code＋實心區塊＋一維碼（沒有 ABC），每個頻率一條；"
            f"手寫 {len(c.wf_inch)} 個等級（{'｜'.join(c.wf_inch)}），等級的意思與達標的算法和一般的圖形相同"
            "（使用者 2026-12-11 確認）；自己一頁、結論多一列（使用者 2026-12-14 確認）",
            "同一個機型有好幾張紙本時依掃描順序編號 #1、#2（使用者 2026-12-14 確認）；"
            "推不出來、紙本沒有寫等級的頻率報告上寫「—」〔提案第 79 項〕",
        ))),
        Item("substrate", "Substrate（材質附著）", (
            f"每種材質有 {'、'.join(c.substrate_columns)} 兩個分數，0–{c.score_max} 分（{c.score_max} 分最高）",
            f"附著的材質數＝分數 {c.adhere} 分以上的材質數；分母＝有測試的材質數",
            "自己數的結果要和紙本手寫的合計一致，不一致就停下來向使用者回報",
        )),
        Item("dry", "乾燥時間（Dry Time）", (
            f"水性墨水噴印在{'與'.join(c.dry_papers)}上，然後擦拭，測試乾燥時間（使用者 2026-12-10 的說明）",
            "紙的種類看底材的顏色：" + "；".join(
                f"{DRY_TINTS[tint]}＝{name}（{c.dry_english.get(name, '')}）" for tint, name in c.dry_colors.items())
            + "（使用者 2026-12-11）",
            f"每個圖形旁邊手寫的標記：{c.dry_baseline}＝Baseline（沒有擦拭的初始圖形）；3s、5s、10s、20s…＝噴印後過 n 秒"
            "擦拭的結果（例：3s 的圖形就是噴印後經過 3 秒擦拭後的樣子）",
            "圖形截下來放進報告：由 Baseline 開始、依秒數由小到大、由上往下排（不是左右交錯）；"
            "最大的秒數全部的圖都放，前面的秒數選一個做代表（使用者 2026-12-11 看過第五版後）",
            "代表取模糊最明顯的；Baseline 取最清楚的（只放一個）（使用者 2026-12-11 看過第六版後）",
            "同一隻卡匣的好幾張紙本合成一個序列（B、3 sec、5 sec…依序往下）；同一種紙、同一個機型的紙本當成同一隻卡匣",
            f"{'與'.join(c.dry_papers)}放在同一個表格，分成兩個欄呈現",
            "乾燥時間＝紙本上最大的秒數（最大的秒數才是合格的：例如 3s、5s、10s → 10 秒）；一種紙、一個機型一個值",
            f"報告上秒數的單位寫 {c.dry_unit}（不寫 s）",
        ), paper="一小張牛皮紙或銅板紙：上面幾個「擦拭圖形」（QR code＋實心區塊＋條碼，約半吋高，有正有倒），"
                 "旁邊手寫 B 或秒數；紙上另外手寫墨水名稱、卡匣型號、機型",
            report=f"「Dry Time｜<機型>」一張表：每種紙一欄，由 Baseline 開始依秒數由上往下（一頁 {c.dry_per_slide} 列）、"
                   "圖形等比例顯示〔細節是提案第 90–93 項〕；結論表的 Dry Time 一種紙一列"),
        Item("cp", "Continuous Printing（連續噴印）", (
            f"計數噴印是{CP_TEXT[c.cp_text]}",
            "取樣：最小的號碼是第一個圖、最大的是最後一個圖；寫了「擦拭」「抽墨」的與它前面一個一定要取；"
            "其餘在中間平均分配；模糊或疊圖的最小（最大）值改取同一頁次小（次大）的",
            f"一張投影片 {c.cp_per_slide} 個、一個噴印條件最多 {c.cp_limit} 個（以 {c.cp_per_slide} 個為原則；"
            f"一定要取的超過 {c.cp_per_slide} 個才用第 2 張並補滿；可取的圖不夠時只取可取的數量）",
            f"擦拭前與擦拭後的計數相差超過 {c.wipe_gap} 視為異常（可能少掃了取樣紙）：停下來請使用者補掃",
            f"兩個擦拭標註的筆數相差在 {c.same_wipe} 筆以內＝同一次擦拭（使用者 2026-12-23：紙本有很多筆擦拭是因為"
            "擦拭之後連續噴印，不是反覆擦拭）：一次只取一組「擦拭前 → 擦拭」，不連續取擦拭的圖，次數算 1 次"
            "；抽墨比照擦拭（使用者 2026-12-23）〔擦拭之後的範圍裡不再取別的圖等細節是提案第 146–148 項〕",
            "旁邊寫「沒墨」的號碼＝噴完了、墨水到了盡頭（使用者 2026-12-11）：它是最後一個圖，一定取（只印出一小截也取），"
            "不取它前面的那一個",
            "消耗重量＝墨匣初始重量 − 噴印結束後的重量，要和紙本寫的一致",
            f"溫濕度一律照紙本寫（使用者 2026-12-17）；紙本沒寫濕度時依溫度寫：{humidity}",
            "噴印速度寫成「噴印次數P/秒數s」（紙本 1S3P → 3P/1s）",
            "結論合併成 4 列：平均噴印重量、最低噴印重量、最低噴印重量的筆數、擦拭次數"
            "〔名詞的算法是提案第 53 項，使用者還沒有逐項確認〕",
            "結論的擦拭次數寫每個噴印條件擦拭次數的範圍（例：2–3 次），不全部加起來（使用者 2026-12-23）；"
            "2026-12-23 以前交付的報告維持原樣（寫合計；讀數的 cp_marks: 各算一次）",
            "抽墨和擦拭分開計算（使用者 2026-12-11）：擦拭次數只算「擦拭」；紙本有「抽墨」的標註時，"
            "結論另外加一列「抽墨次數」（使用者 2026-12-14 確認）——也寫每個噴印條件的範圍（使用者 2026-12-23：抽墨比照擦拭）",
        ) + (() if c.cp_text == "small" else (
            f"一頁 {c.cp_per_slide} 個：「計數｜噴印」一欄 {c.cp_per_slide} 列，圖形調成一樣大"
            "〔一欄的排法與圖形的固定尺寸是提案第 64 項（第一個大字案例的試做版），使用者還沒有確認〕",
            "紙本上的大字是鏡像的（上半張上下鏡像、下半張左右鏡像）：報告上翻正成看得懂的方向〔提案第 65 項〕",
        ))),
        Item("waterproof", WATERPROOF, (
            "防水測試＝墨水噴印在紙上後，放置在水中靜置某段時間，之後拿起烘乾測量的黑度（使用者 2026-12-22）",
            "只有水性的類型有防水測試（使用者 2026-12-22）",
            f"報告必有 {c.wp_initial}、{'、'.join(c.wp_times)}（使用者 2026-12-22）——缺任何一個時間點就停下來，先問使用者",
            f"以 {c.wp_initial} 做標準、以它為 100%：OD%＝浸水後的黑度 ÷ {c.wp_initial} 的黑度"
            f"（例：初始 OD＝1，1H 後 0.8、2H 後 0.6 → {c.wp_initial} 100%、1H 80%、2H 60%）",
            f"黑度只看 {c.wp_channel}（紙本的 C／M／Y／K 四個讀值都記下來，只用 {c.wp_channel}）；"
            f"一張紙本上有浸水前、浸水後兩組讀值時，這一張的 OD%＝浸水後的 {c.wp_channel} ÷ 這一張浸水前的 {c.wp_channel}"
            "（使用者 2026-12-22）",
            f"沒有 {c.wp_initial} 時，拿 OD 值做 {c.wp_initial}（使用者 2026-12-22）——這一張沒有浸水前的讀值、"
            f"也沒有另外的 {c.wp_initial} 紙本時，用這一份報告同一個機型的 OD 讀值："
            f"用 OD 表單 1st 的 {c.wp_channel}，OD 讀值不只一組時先問使用者（使用者 2026-12-22 確認）",
            "同一個時間有好幾張紙本時，取平均（使用者 2026-12-22）——平均的是每一張各自的 OD%，不是先平均讀值",
            f"折線圖只畫 {c.wp_initial}、{'、'.join(c.wp_times)}：這幾個時間點以外的紙本（第一個案例的 30H）讀數照記、"
            "一律不畫進圖（使用者 2026-12-22 確認）",
            "不能直接做表格，要做折線圖（使用者 2026-12-22）：X 軸是時間、Y 軸是 OD%",
            "OD% 取整數（使用者 2026-12-22 確認）",
            "哪一組讀值是浸水前看數值：高的那一組是浸水前；紙本沒寫機型時先問使用者，不從圖形猜（使用者 2026-12-22 確認）",
        ), paper="空白紙（沒有表格）：一張紙一條噴嘴測試圖形（浸水後的顏色變淡），角落手寫浸泡的時間（1h、2h、4h、8h、24h…），"
                 "兩側各手寫一組 C／M／Y／K 讀值——數值高的一組是浸水前、低的一組是浸水後；"
                 "第一個案例沒有寫墨水名稱、機型、參數、日期",
            report=f"「Waterproof｜OD% 變化」一頁，在連續噴印之後、Shelf Life 之前：折線圖（X 軸 {c.wp_initial}、"
                   f"{'、'.join(c.wp_times)} 等距排列；Y 軸 OD%，{c.wp_initial}＝100%；一個機型一條線、每個點標出 OD%），"
                   "右邊只放紙本的資訊——不放數據的表格，也不放浸水後的噴印圖；"
                   f"結論表多一列「Waterproof｜{c.wp_times[-1]}｜OD%」（使用者 2026-12-22 確認）"
                   "〔線的顏色、Y 軸的刻度等細節是提案第 142 項〕"),
        Item("shelf_life", "Shelf Life（老化卡匣的 Decap）", (
            f"比較的基準＝同一個機型的 Decap {c.shelf_base}",
            "老化卡匣的 Decap Time 比原有短＝變差；一樣或較長＝未變差；每隻卡匣各自比",
            "這個產品的 shelf life（月）＝從最短的老化時間連續算起、每隻卡匣都沒有變差的最長老化時間；"
            "只寫一個值，各機型不同時取較短的〔連續算起的算法是提案第 51 項〕",
        ), pending=shelf_pending),
    ]
    return {item.key: item for item in items}


# 報告的頁序（使用者 2026-12-16：「這份報告顯示的邏輯由最前到最後一律是封面、結論、OD值、Decap值、Working Frequency、
# 附著力、乾燥時間、連續噴印、防水測試、抗UV測試、Shelf life、測試總覽、封底」）——所有類型都一樣。
# 防水測試 2026-12-22 收到第一份紙本、使用者說明了算法與呈現（折線圖），已經定義。
# 抗 UV 測試還沒有定義（沒有收到過紙本）：位置先記下來，收到紙本時先問使用者怎麼判讀、怎麼呈現。
REPORT_ORDER = ("od", "decap", "wf", "substrate", "dry", "cp", "waterproof", "uv", "shelf_life")
NOT_DEFINED = {"uv": "抗 UV 測試"}
ORDER_TEXT = ("整份報告的順序（使用者 2026-12-16，所有類型都一樣）：封面、結論、OD、Decap、Working Frequency、附著力、"
              "乾燥時間、連續噴印、防水測試、抗 UV 測試、Shelf Life、測試總覽、封底（結束）。"
              "同一個項目有好幾個溫度時，溫度高的在前（35°C → 25°C → 15°C）；連續噴印先看溫度、再看噴印速度"
              "（同溫度時快的在前：3P/1s → 1P/1s → 1P/3s）；結論表與測試總覽的列也照同樣的順序；"
              "同一個條件好幾組（#1、#2）維持收到紙本的順序；沒有溫度的項目（Working Frequency、附著力、乾燥時間）"
              "維持原本的排法（使用者 2026-12-16 確認）。抗 UV 測試還沒有定義（沒有收到過紙本）。")

PAGES = {
    "od": ("Resolution｜Optical Density",),
    "decap": ("Decap Time｜結果總表", "Decap Time｜<高溫／室溫／低溫>（一個溫度一頁，溫度高的在前）"),
    "wf": ("Working Frequency｜<機型>（一個機型一頁）",),
    "substrate": ("Substrate｜材質附著",),
    "dry": ("Dry Time｜<機型>（銅板紙與牛皮紙在同一個表格、各一欄；由 Baseline 開始依秒數由上往下）",),
    "cp": ("Continuous Printing｜<溫度>｜<速度>（一個噴印條件原則上一頁；溫度高的在前，同溫度時噴印速度快的在前）",),
    "waterproof": ("Waterproof｜OD% 變化（折線圖：X 軸是浸泡時間，Y 軸是 OD%，Initial＝100%；一個機型一條線）",),
    "shelf_life": ("Shelf Life｜Decap Time 比較", "Shelf Life｜<機型>｜<老化時間>（一頁兩隻卡匣）"),
}


def _make(name: str, c: Criteria, keys: tuple[str, ...], **more: Any) -> TestType:
    items = _items(c)
    pages = ("封面（不列測試項目）", "結論（整份報告的總結：一張合併的表格，表頭是墨水名稱，一個測試項目一組列）")
    assert set(keys) <= set(REPORT_ORDER), keys
    keys = tuple(sorted(keys, key=REPORT_ORDER.index))     # 報告的頁序（使用者 2026-12-16）
    for key in keys:
        pages += PAGES[key]
    return TestType(name=name, ink=name[:2], size=name[2:4], criteria=c, items=tuple(items[key] for key in keys),
                    pages=pages + ("測試總覽", "結束"), **more)


# ---------------------------------------------------------------- 四種類型
SOLVENT_HALF, SOLVENT_ONE = "溶劑半吋墨匣測試", "溶劑一吋墨匣測試"
WATER_HALF, WATER_ONE = "水性半吋墨匣測試", "水性一吋墨匣測試"
# 防水測試（2026-12-22）：**只有水性有防水測試**（使用者 2026-12-22 回覆提案第 138 項：「只有水性有防水測試。」
# ——原本做成四種類型都有，改掉了）。溶劑的類型遇到防水測試的紙本會標「?」：先確認測試類型。
SOLVENT_ITEMS = ("od", "decap", "wf", "substrate", "cp", "shelf_life")
WATER_ITEMS = ("od", "decap", "wf", "dry", "cp", "waterproof", "shelf_life")   # 不測附著力（Substrate），改測乾燥時間；有防水測試
WATERPROOF = "Waterproof（防水測試）"                                # 防水測試在報告上的名稱
WATER_ONLY = "只有水性有防水測試（使用者 2026-12-22 補充）"            # 寫在水性類型的 differs
DRY_TINTS = {"white": "白色底材", "kraft": "黃色底材"}                # 工具量到的紙的底色（wipes.py）怎麼稱呼
WF_INCH = "一吋速度噴印"                                             # Working Frequency 的加測（一吋的類型）在報告上的名稱
# 一吋的噴印圖形各機型寬窄差很多（X1 比 U2SmartONE 窄一半）：使用者 2026-12-14 看過第八版後的指示
INCH_WIDEN = ("比較扁的圖形一律把尺寸拉寬到一致（X1 的圖形拉寬到和 U2SmartONE 一樣大）；不修圖，只調整尺寸"
              "（使用者 2026-12-14）")
# 一吋的類型：OD 與 Decap 的差異（使用者 2026-12-14；寫在類型的 differs）
INCH_FORMS = "OD 與 Decap 用一吋的表單（呈現原則與半吋大同小異，但噴印的表格不同），OD 多一個 Mask 75%"
UNTRIED = "2026-12-23.0"                                             # 還沒有試做過的類型的邏輯版本


def _define() -> dict[str, TestType]:
    half = Criteria(
        decap_times=("BASELINE", "1 MIN", "5 MIN", "10 MIN", "15 MIN", "20 MIN", "30 MIN", "60 MIN", "120 MIN"),
        shelf_base="室溫",
        wf_columns=("ABC", "2 行 ABC", "4 行 ABC", "QR code＋一維碼"),
        wf_grades=(("A", "清楚且可辨識", "ok"), ("B", "較模糊但仍可辨識", "warn"), ("C", "模糊且不可辨識", "ng")),
        wf_judge=3,
        wf_pass="AB",
        score_max=5,
        adhere=3,
        substrate_columns=("3 sec", "60 sec"),
        cp_text="small",
        cp_per_slide=8,
        cp_limit=16,
        wipe_gap=200,
        cp_humidity={"35°C": "50%", "25°C": "70%", "15°C": "30%"},
        dry_papers=("銅板紙", "牛皮紙"),
        dry_colors={"kraft": "牛皮紙", "white": "銅板紙"},
        dry_english={"牛皮紙": "Kraft paper", "銅板紙": "Copper paper"},
        siblings=(("U2 ProS", "U2 Smart"),),
        comma_params=("U2",),
    )
    # 大字噴印：每張投影片最多 6 個、一個噴印條件最多 12 個（使用者 2026-12-10 看過第十版後的指示）
    # Working Frequency 加測一吋的速度噴印（使用者 2026-12-11）：圖形只有 QR code 與一維碼，所以只有一個等級
    # OD 與 Decap 用一吋的表單；OD 多一個 Mask 75%，U2SmartONE 默認、X1 有寫才有（使用者 2026-12-14）
    one = replace(half, cp_text="large", cp_per_slide=6, cp_limit=12, wf_inch=("QR code＋一維碼",),
                  inch_forms=True, od_mask="Mask 75%", od_mask_default=("U2SmartONE",),
                  decap_recovery=True, decap_sheet_rows=5)
    said = "使用者 2026-12-10 的說明"
    types = [
        _make(SOLVENT_HALF, half, SOLVENT_ITEMS, logic="2026-12-23.18",
              defined="使用者 2026-12-10：把到第十七版為止確認的工作流定義成這個類型",
              tried="第一個案例 Sigma plus，卡匣 305SLV1：報告 20261209-001"),
        _make(SOLVENT_ONE, one, SOLVENT_ITEMS, logic=UNTRIED, defined=said,
              differs=f"和{SOLVENT_HALF}幾乎相同，只有連續噴印噴印的是大字噴印，其餘都相同；"
                      f"Working Frequency 加測{WF_INCH}（使用者 2026-12-11 補充）；"
                      f"{INCH_FORMS}（使用者 2026-12-14 補充）"),
        _make(WATER_HALF, half, WATER_ITEMS, logic=UNTRIED, defined=said,
              differs=f"和{SOLVENT_HALF}的差異：不測附著力（Substrate），改測乾燥時間——"
                      f"水性墨水噴印在銅板紙與牛皮紙上，然後擦拭，測試乾燥時間；{WATER_ONLY}"),
        _make(WATER_ONE, one, WATER_ITEMS, logic="2026-12-23.10", defined=said,
              differs=f"和{WATER_HALF}的差別只有：連續噴印使用大字噴印（防水測試一樣有）；"
                      f"Working Frequency 加測{WF_INCH}（使用者 2026-12-11 補充）；"
                      f"{INCH_FORMS}（使用者 2026-12-14 補充）",
              trial="第一個案例 DP-3K-2，卡匣 IUT308ANSV2、機型 X1 與 U2SmartONE：做了 OD 與 Decap（一吋的表單）、"
                    "Working Frequency（含一吋速度噴印的加測）、乾燥時間與大字的連續噴印（報告 20261211-001 第十版），"
                    "版面是提案、等使用者確認；Shelf Life 還沒有收到紙本"),
    ]
    return {t.name: t for t in types}


DEFINED: dict[str, TestType] = _define()
SUFFIX = "墨匣測試"


def canonical(name: Any) -> str:
    """把使用者的寫法整理成固定的名稱：「寸」→「吋」、「卡匣」→「墨匣」、「1」→「一」，可以省略後面的「墨匣測試」。"""
    text = unicodedata.normalize("NFKC", str(name or "")).strip()
    text = re.sub(r"\s+", "", text)
    text = text.replace("寸", "吋").replace("卡匣", "墨匣").replace("1吋", "一吋").replace("英吋", "吋")
    if not text:
        return ""
    for tail in (SUFFIX, "墨匣", "測試"):
        if text.endswith(tail):
            text = text[: -len(tail)]
            break
    return text + SUFFIX


def names() -> list[str]:
    return list(DEFINED)


def get(name: Any) -> TestType:
    """找出測試類型；沒有指定、不認得的都停下來（訊息說明要向使用者確認什麼）。"""
    defined = "、".join(DEFINED)
    if not canonical(name):
        raise TestTypeError(
            f"還沒有指定測試類型（已定義的類型：{defined}）。\n"
            "使用者沒有說這是哪一種墨匣的測試時，先問使用者，不要自己選。")
    key = canonical(name)
    if key in DEFINED:
        return DEFINED[key]
    raise TestTypeError(
        f"不認得的測試類型：{name!r}（已定義：{defined}）。\n"
        "新的類型先問使用者：測試項目、判斷標準、報告內容和已定義的類型差在哪裡，確認後再定義"
        "（做法見 docs/testtypes.md）——不要直接套用別的類型的規則。")


def pending_item(test_type: TestType, key: str) -> str | None:
    """這個類型的某個項目還沒有定義完時，回傳要先確認什麼（給錯誤訊息用）；定義完了回傳 None。"""
    item = next((item for item in test_type.items if item.key == key), None)
    if item is None or not item.pending:
        return None
    return f"{test_type.name}的「{item.name}」還沒有定義完：{item.pending}"


def markdown() -> str:
    """類型的定義寫成 Markdown（``docs/testtypes.md`` 就是這個函式的輸出）。"""
    from .classify import BY_KEY

    lines = [
        "# 測試類型（墨匣測試）",
        "",
        "這份文件由 `anser-report types --doc` 產生（定義在 `anser_report/testtypes.py`），不要手改：改定義請改程式，再重新產生。",
        "",
        "一種測試類型＝一套固定的工作流定義：**做哪些測試項目、判斷標準是什麼、報告放什麼**。",
        "不同類型的卡匣（溶劑／水性、半吋／一吋）大同小異，但測試項目、判斷標準與報告內容有些許差異，"
        "所以分開定義、不混用（使用者 2026-12-10）。",
        "",
        "- 每份報告都要指定類型：`anser-report new … --type <類型>`（或 `anser-report types --set <類型>`），"
        "`readings.yaml` 的 `test_type` 也要寫同一個類型；檔案資訊與報告總索引會記下來。",
        "- **沒有預設值**：使用者沒有說是哪一種墨匣的測試時先問，不要自己選。",
        "- 不認得的類型不能做報告：先請使用者說明差異，確認後再定義。",
        "- 標著「待確認」的項目還沒有收到過紙本：做到那裡工作流會停下來，先看紙本、向使用者確認，再補上定義。",
        "",
        "| 類型 | 墨水 | 墨匣 | 和別的類型的差異 | 狀態 |",
        "|---|---|---|---|---|",
    ]
    for t in DEFINED.values():
        lines.append(f"| {t.name} | {t.ink} | {t.size} | {t.differs or '（基準：其他類型都和它比）'} | {t.status} |")
    lines += ["", "| 測試項目 | " + " | ".join(DEFINED) + " |", "|---|" + "---|" * len(DEFINED)]
    names: dict[str, str] = {}
    for t in DEFINED.values():
        for item in t.items:
            names.setdefault(item.key, item.name)
    for key, name in names.items():
        cells = []
        for t in DEFINED.values():
            if key not in t.keys:
                cells.append("—")
            elif key == "cp":
                cells.append(("大字" if t.criteria.cp_text == "large" else "小字") + ("（待確認）" if t.item(key).pending else ""))
            else:
                cells.append("待確認" if t.item(key).pending else "✓")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines.append("")
    for t in DEFINED.values():
        lines += [f"## {t.name}", "", f"- 墨水：{t.ink}；墨匣：{t.size}", f"- 定義的依據：{t.defined}"]
        if t.differs:
            lines.append(f"- 差異：{t.differs}")
        lines += [f"- 狀態：{t.status}",
                  f"- 邏輯版本：{t.logic}（排法與算法在 `anser_report/compose.py`；改了就換版本）",
                  "- 判定條件（怎麼分辨每一頁是哪個測試項目）：`docs/classify.md`",
                  "- 紙本讀數檔的寫法：`docs/readings.md`", ""]
        if t.pending:
            lines += ["**待確認（還沒有定義完，做到這裡會停下來）**", ""] + [f"- {text}" for text in t.pending] + [""]
        lines += ["### 測試項目與判斷標準", ""]
        for item in t.items:
            table = BY_KEY.get(item.key)
            paper = item.paper or (table.paper if table else "")
            report = item.report or (table.report if table else "")
            lines += [f"#### {item.name}（`{item.key}`）" + ("——待確認" if item.pending else ""), "",
                      f"**紙本**：{paper}", "", "**判斷標準**", ""]
            lines += [f"- {text}" for text in item.standards]
            if item.pending:
                lines += ["", f"**待確認**：{item.pending}"]
            lines += ["", f"**報告內容**：{report}", ""]
        lines += ["### 報告的頁序", ""]
        lines += [f"{n}. {page}" for n, page in enumerate(t.pages, start=1)]
        lines += ["", "沒有做的測試項目，對應的頁與結論表的列都不出現。" + ORDER_TEXT, ""]
    lines += [
        "## 新增或修改一個類型",
        "",
        "1. **先問使用者**它和已定義的類型差在哪裡：測試項目（多了、少了、紙本不一樣）、判斷標準（數值、算法）、"
        "報告內容（頁序、表格、結論的寫法）。沒有說明的部分是不是照已定義的類型做，也要確認。",
        "2. 在 `anser_report/testtypes.py` 定義：從最接近的類型出發，只改確認過的差異（`Criteria` 的數值、"
        "項目的判斷標準），給它自己的 `logic` 版本。還沒有收到紙本的項目寫 `pending`（要先確認什麼）。",
        "3. 收到紙本後補上待確認的項目——紙本不一樣（新的表單、新的噴印圖形）：在 `anser_report/classify.py` "
        "補判定條件（必要時加印刷字樣板）、在 `anser_report/readings.py` 加讀數的寫法；"
        "報告內容不一樣：在 `anser_report/compose.py` 寫這個類型的 Composer（繼承共用的、只改不一樣的頁），"
        "登記在 `COMPOSERS`。判斷標準只差數值時不必寫新的 Composer。補完把 `pending` 拿掉、`logic` 換成新的版本。",
        "4. 加測試（`tests/test_testtypes.py`、`tests/test_workflow.py`），重新產生這份文件與 `docs/classify.md`，"
        "把使用者確認的內容寫進 `templates/ANSER公司範本/format.yaml` 的 `rules` 與 `CLAUDE.md`。",
        "5. 改動不可以影響別的類型：`tests/test_workflow.py` 的 `test_committed_reports_are_reproducible` "
        "會拿已交付的報告重算核對。",
        "",
    ]
    return "\n".join(lines)


__all__ = ["Criteria", "Item", "TestType", "TestTypeError", "SOLVENT_HALF", "SOLVENT_ONE", "WATER_HALF", "WATER_ONE",
           "DEFINED", "REPORT_ORDER", "NOT_DEFINED", "ORDER_TEXT", "canonical", "names", "get", "pending_item", "markdown"]


# ---------------------------------------------------------------- 使用者上傳時指定的測試項目
# 互動介面（工作單）可以分項上傳掃描檔：這一份檔案是哪個測試項目的（使用者 2026-12-15：「如果是上傳某個項目就會
# 按照那個項目邏輯製作報告，如果不拆分則多一個判斷的邏輯」）。指令用 --item 帶進來，寫法不拘。
ITEM_ALIASES: dict[str, tuple[str, ...]] = {
    "od": ("od", "resolution", "opticaldensity", "resolution/opticaldensity", "解析度"),
    "decap": ("decap", "decaptime"),
    "wf": ("wf", "workingfrequency", "工作頻率"),
    "substrate": ("substrate", "材質", "材質測試", "材質附著", "附著力"),
    "dry": ("dry", "drytime", "乾燥時間", "乾燥"),
    "cp": ("cp", "continuousprinting", "continuous", "連續噴印"),
    "waterproof": ("waterproof", "waterresistance", "water", "防水", "防水測試"),
    "shelf_life": ("shelf_life", "shelflife", "shelf"),
}

ITEM_NAMES: dict[str, str] = {
    "od": "OD（Resolution／Optical Density）", "decap": "Decap Time", "wf": "Working Frequency",
    "substrate": "Substrate", "dry": "Dry Time", "cp": "Continuous Printing", "waterproof": "Waterproof（防水測試）",
    "shelf_life": "Shelf Life",
}


def item_key(text: str, test_type: "TestType | None" = None) -> str:
    """把使用者指定的測試項目整理成固定的代號（od、decap、wf、substrate、dry、cp、waterproof、shelf_life）。

    不認得的名稱、這個測試類型沒有的項目都丟 TestTypeError（不猜）。"""
    wanted = "".join(str(text or "").lower().split()).replace("／", "/").replace("-", "").replace("_", "")
    for key, names in ITEM_ALIASES.items():
        if wanted in {name.replace("_", "") for name in names}:
            if test_type is not None and key not in test_type.keys:
                raise TestTypeError(f"{test_type.name}沒有「{text}」這個測試項目（它的項目：{'、'.join(test_type.keys)}）"
                                    "——先和使用者確認測試類型")
            return key
    raise TestTypeError(f"不認得的測試項目「{text}」（可以寫：{'、'.join(ITEM_ALIASES)}）")
