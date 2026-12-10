"""產生 Sigma plus 測試報告的 spec.json：OD、Decap Time、Working Frequency、Substrate、Continuous Printing
（內容全部來自紙本，逐格核對過）。

用法（在 repo 的最上層執行）：
    python "reports/20261209-001_OD與Decap測試/make_spec.py" "reports/20261209-001_OD與Decap測試/spec.json"
    anser-report build -r 20261209-001

連續噴印加一個噴印條件：在 ``CP_TESTS`` 加一組（表頭、重量、``anser-report pick`` 挑出的號碼與頁碼／編號）。
程式會核對 Decap Time、OD 最高值、附著的材質數、重量相減、擦拭前後的計數差（≤ 200）與取樣的數目，不一致就停下來。
"""
import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from anser_report.counts import WIPE_GAP

out = Path(sys.argv[1])

INK = "Sigma plus"
CARTRIDGE = "305SLV1"
BATCH = "2025.11.24"
TECH = "Benson"
# X1、U2 ProS、U2 Smart 是三種不同的機型；紙本手寫「U2 S」＝U2 Smart（不是 U2 ProS），噴印參數略有不同
# （使用者 2026-12-09）。


def u2_params(paper):
    """U2 系列的噴印參數：不論紙本怎麼寫，一律寫成「數字＋逗點＋空格」（使用者 2026-12-10）。"""
    return ", ".join(re.findall(r"\d+", paper))


# 紙本原樣：X1「8.47 V／1.9 μs」、U2 ProS「12.0 . 84 . 0.15 . 4」、U2 Smart「10.0 . 84 . 0.15 . 4」
# （連續噴印的紙本手寫「10 . 0 . 84 . 0 . 15 . 4」，數字相同）
FIRE = {"X1": "8.47 V／1.9 μs", "U2 ProS": u2_params("12.0 . 84 . 0.15 . 4"),
        "U2 Smart": u2_params("10.0 . 84 . 0.15 . 4")}
assert FIRE["U2 ProS"] == "12, 0, 84, 0, 15, 4" and FIRE["U2 Smart"] == "10, 0, 84, 0, 15, 4"
assert u2_params("10 . 0 . 84 . 0 . 15 . 4") == FIRE["U2 Smart"]
TIMES = ["BASELINE", "1 MIN", "5 MIN", "10 MIN", "15 MIN", "20 MIN", "30 MIN", "60 MIN", "120 MIN"]

DECAP = [
    {"label": "高溫", "temp": "35°C", "hum": "50%", "date": "2025.11.28",
     "X1": {"page": 2, "result": ["OK"] * 7 + ["NG", "NG"]},
     "U2 ProS": {"page": 4, "result": ["OK", "NG", "OK", "OK", "OK", "OK", "NG", "NG", "NG"]},
     # 補充噴印：標「re」的是重噴，不看（使用者 2026-12-09）。紙本沒有圈選 OK／NG，
     # 依圖形判定（anser-report strips 的直線判定：p3 S1＝NG、p5 S2＝OK，放大圖也確認過）。
     "extra": [("X1", "120 min", 3, 1, "NG"), ("U2 ProS", "1 min", 5, 2, "OK")]},
    {"label": "室溫", "temp": "20.5°C", "hum": "62%", "date": "2025.11.26",
     "X1": {"page": 6, "result": ["OK"] * 9},
     "U2 ProS": {"page": 7, "result": ["OK"] * 7 + ["NG", "NG"]}},
    {"label": "低溫", "temp": "15°C", "hum": "30%", "date": "2025.11.27",
     "X1": {"page": 8, "result": ["OK"] * 9},
     "U2 ProS": {"page": 9, "result": ["OK"] * 9}},
]
MODELS = ["X1", "U2 ProS"]                       # Decap 測試的機型
# 結論頁的欄：U2 ProS 與 U2 Smart 是兄弟機種，合併在同一欄（使用者 2026-12-10）
COLUMNS = [("X1", ["X1"]), ("U2 ProS／U2 Smart", ["U2 ProS", "U2 Smart"])]
PANEL_X, PANEL_W = "20.25cm", "11.01cm"

# ---- Shelf Life（2026-12-10 收到，一份 PDF 20 頁＝掃描頁 129–148）----
# 使用者 2026-12-10：Shelf life 測試就是測 Decap，但測試的卡匣是經過老化的卡匣——要比對相同條件下的 Decap
# 是否比原有的變差。紙本是 Decap 表單：Ink name 欄手寫「Sigma plus／shelf life 1（或 2）／4m」——兩支卡匣
# （shelf life 1、2），老化 4m、6m、7m、9m、12m（照紙本寫），每個老化各測 X1 與 U2 ProS。
# 表頭和原有的 Decap 相同：Cartridge 305SLV1、Ink batch 2025.11.24、Technician Benson；X1「8.47 V／1.9 μs」、
# U2 ProS「12 . 0 . 84 . 0 . 15 . 4」；溫度 18.5–21.5°C、濕度 64–73%（都是室溫）。
# 比較的基準（使用者 2026-12-10 確認）：原有的 Decap Time｜室溫 20.5°C／62%（同一個機型）——老化後的 Decap Time 比原有的短＝變差。
# 掃描頁 134 沒有手寫機型：Fire Parameter 是 X1 的「8.47 V／1.9 μs」，排在 6m 的 X1 shelf life 2 → 當成 X1。
# 掃描頁 146 的 Cartridge 寫得像「3.5SLV1」（中間的 0 很小）→ 305SLV1。
# 掃描頁 142（9m X1 shelf life 2）的 5 MIN 那一列有兩條噴印：S3 在原位（直線區第 1 條是兩條疊在一起，
# 噴嘴編號格線也有重疊——像是進紙不順），S4 印在同一列的右側（沒有標 re）。紙本 5 MIN 圈 OK，以紙本為準；
# S4 當成補充噴印放在該頁右下（直線判定 OK）。其餘直線判定標「?」的（131、143、144、147 的 S8、S9）紙本都有圈選。
SL_AGES = ["4m", "6m", "7m", "9m", "12m"]
SL_CARTS = ["shelf life 1", "shelf life 2"]
OK9 = ["OK"] * 9
SHELF = [  # (老化, 機型, 卡匣, 掃描頁, Testing Date, Temperature, Humidity, 紙本圈選的 OK／NG)
    ("4m", "X1", 1, 129, "2025.12.2", "21.2°C", "70%", OK9),
    ("4m", "X1", 2, 130, "2025.12.3", "21.4°C", "64%", OK9),
    ("4m", "U2 ProS", 1, 131, "2025.12.3", "21.4°C", "64%", OK9),
    ("4m", "U2 ProS", 2, 132, "2025.12.2", "21.2°C", "70%", OK9),
    ("6m", "X1", 1, 133, "2025.12.8", "20.2°C", "70%", OK9),
    ("6m", "X1", 2, 134, "2025.12.9", "20.4°C", "70%", OK9),
    ("6m", "U2 ProS", 1, 135, "2025.12.9", "20.4°C", "70%", OK9),
    ("6m", "U2 ProS", 2, 136, "2025.12.8", "20.2°C", "70%", OK9),
    ("7m", "X1", 1, 137, "2025.12.11", "21.5°C", "68%", OK9),
    ("7m", "X1", 2, 138, "2025.12.12", "21.2°C", "70%", OK9),
    ("7m", "U2 ProS", 1, 139, "2025.12.12", "21.2°C", "70%", OK9),
    ("7m", "U2 ProS", 2, 140, "2025.12.11", "21.5°C", "68%", OK9),
    ("9m", "X1", 1, 141, "2025.12.15", "20.6°C", "65%", OK9),
    ("9m", "X1", 2, 142, "2025.12.16", "20.3°C", "66%", OK9),
    ("9m", "U2 ProS", 1, 143, "2025.12.16", "20.3°C", "66%", ["OK"] * 8 + ["NG"]),
    ("9m", "U2 ProS", 2, 144, "2025.12.15", "20.6°C", "65%", ["OK"] * 8 + ["NG"]),
    ("12m", "X1", 1, 145, "2025.12.29", "20.4°C", "73%", OK9),
    ("12m", "X1", 2, 146, "2025.12.23", "20.4°C", "69%", OK9),
    ("12m", "U2 ProS", 1, 147, "2025.12.26", "18.5°C", "70%", ["OK"] * 7 + ["NG", "NG"]),
    ("12m", "U2 ProS", 2, 148, "2025.12.22", "19.8°C", "69%", ["OK"] * 8 + ["NG"]),
]
SHELF = [{"age": a, "model": m, "cart": SL_CARTS[c - 1], "page": pg, "date": d, "temp": t, "hum": h, "result": r}
         for a, m, c, pg, d, t, h, r in SHELF]
SL_STRIPS = {142: [1, 2, 3, 5, 6, 7, 8, 9, 10]}          # 各 Testing Time 用第幾條噴印（142 頁的 S4 是補充噴印）
SL_EXTRA = {142: [("5 MIN 右側", 4, "OK")]}               # 補充噴印：(位置, 第幾條, 直線判定)
SL_BASE = "室溫"                                          # 比較的基準：原有的 Decap｜室溫（使用者確認）
assert len(SHELF) == 20 and len({(t["age"], t["model"], t["cart"]) for t in SHELF}) == 20
assert all(len(t["result"]) == 9 for t in SHELF)

OD = [
    ("600 x 400\n(Double)", "1st", 1, ["0.92", "0.90", "0.90", "0.91"]),
    ("600 x 400\n(Double)", "Recovery", 2, ["0.94", "0.92", "0.93", "0.93"]),
    ("300 x 400\n(Single left)", "1st", 3, ["0.86", "0.84", "0.84", "0.85"]),
    ("300 x 400\n(Single left)", "Recovery", 4, ["0.86", "0.84", "0.85", "0.85"]),
    ("300 x 400\n(Single right)", "1st", 5, ["0.87", "0.84", "0.85", "0.85"]),
    ("300 x 400\n(Single right)", "Recovery", 6, ["0.86", "0.84", "0.84", "0.85"]),
]

# ---- Working Frequency（掃描頁 10、11）：每個頻率一條圖文噴印，右邊手寫四個等級 ----
# 四個等級由左到右：最左邊的 ABC、2 行的 ABC、4 行的 ABC、QR code＋一維碼（使用者 2026-12-09）。
# A＝清楚且可辨識、B＝較模糊但仍可辨識、C＝模糊且不可辨識；判定標準：QR code＋一維碼須達 B 以上。
# 各頻率不寫判定欄，只寫出最高頻率（使用者 2026-12-09）。
FREQS = [f"{n}K" for n in range(3, 13)]
WF = [
    {"model": "X1", "page": 10, "grades": ["AAAA"] * 10},
    {"model": "U2 Smart", "page": 11, "grades": ["AAAA"] * 3 + ["AABB"] * 4 + ["AABC"] * 3},
]
GRADE_TEXT = [("A", "清楚且可辨識", "ok"), ("B", "較模糊但仍可辨識", "warn"), ("C", "模糊且不可辨識", "ng")]


def working_frequency(test):
    """Working Frequency＝QR code＋一維碼（第四個等級）達 B 以上的最高頻率（使用者 2026-12-09 確認）。"""
    passed = [FREQS[i] for i, grades in enumerate(test["grades"]) if grades[3] in "AB"]
    return passed[-1] if passed else "—"


# ---- Substrate（掃描頁 12）：材質附著分數，3 sec／60 sec；0–5 分，3 分以上算附著 ----
SUB_INFO = {"model": "U2 ProS", "fire": FIRE["U2 ProS"], "cartridge": "305SLV1", "date": "2025.12.9",
            "temp": "20.4°C", "hum": "70%", "tech": "Benson", "doc": "01180507"}
SUBSTRATES = [
    ("PVC board", 0, 5), ("HDPE board", 0, 5), ("LDPE board", 0, 5), ("LLDPE board", 0, 5), ("PP board", 0, 5),
    ("PET board", 0, 5), ("PS board", 0, 5), ("HIPS board", 0, 5), ("PF board", 0, 5), ("ABS board", 0, 5),
    ("PA board", 0, 0), ("PMMA board", 0, 5), ("PC board", 0, 5), ("PVC film", 0, 5), ("HDPE film", 0, 5),
    ("LDPE film", 0, 5), ("CPP film", 0, 5), ("OPP film", 0, 5), ("PET film", 0, 5), ("EVA film", 0, 5),
    ("Tyvek", 5, 5), ("PP Synthetic Paper", 5, 5), ("Kraft Paper", 5, 5), ("Glass", 0, 5), ("Aluminum", 0, 5),
    ("Stainless steel", 0, 5), ("Copper", 0, 5), ("Brass", 0, 5), ("Copper paper", 5, 5), ("Tinplate", 0, 5),
]
SUB_PAPER_TOTAL = {"3 sec": "4/30", "60 sec": "29/30"}          # 紙本右下角手寫的合計
ADHERE = 3                                                       # 附著分數 3 分以上才算附著


def adhesion(column):
    """附著的材質數／測試的材質數；和紙本手寫的合計對不上就停下來。"""
    index = 1 if column == "3 sec" else 2
    text = f"{sum(1 for row in SUBSTRATES if row[index] >= ADHERE)}/{len(SUBSTRATES)}"
    assert text == SUB_PAPER_TOTAL[column], (column, text, SUB_PAPER_TOTAL[column])
    return text


# ---- Continuous Printing（連續噴印）：空白紙取樣，沒有表格；一個噴印條件一份紙本 ----
# 取樣規則（使用者 2026-12-09）：每頁最多 8 個圖形、每個噴印條件最多 16 個（2 張投影片）；最小的數字是第一個圖、
# 最大的是最後一個；旁邊寫了「擦拭」或「抽墨」的數字一定要截，它前面一個較模糊的數字也要截；其餘在最大值與最小值
# 之間適當平均分配。**以 8 個（1 張投影片）為原則**（使用者 2026-12-10）：一定要取的不超過 8 個時只補到 8 個，
# 不要為了多放圖增加投影片（檔案變大又多餘）。之後會有不同的條件（不同溫度、不同速度；使用者 2026-12-10）：
# 每個條件各自取樣。
# 條件的順序：依收到紙本的順序（使用者沒有指定）。
#
# 條件 1（掃描頁 13–27）：表頭在第 13 頁左上角手寫——Sigma plus＝產品名稱；10 . 0 . 84 . 0 . 15 . 4＝參數值；
# 305 SLV1＝卡匣型號；35°C、50%＝溫濕度；一S三P＝1S3P＝每一秒噴印三筆（S＝sec、P＝print）；U2 S＝機型 U2 Smart；
# 110.14＝墨匣初始重量、82.27＝噴印結束後的重量、27.87＝噴印的消耗重量（使用者 2026-12-09）。紙本沒有寫重量的單位。
# 挑法：anser-report pick -r 20261209-001 -p 13-27 --mark 55238 --set 13:S6=00135140
# （00135140 工具沒有把握，放大看清楚完整：用 --set 標成核對過，才會當最大值）
# （紙本只有一處標註：第 21 頁 00055238 旁邊手寫「擦拭」；8 個號碼與方向都在 pick.png 上目視核對過）
CP1 = {"model": "U2 Smart", "temp": "35°C", "hum": "50%", "rate": "1S3P", "pages": "13–27",
       "cartridge": "305SLV1",
       "weight": {"start": "110.14", "end": "82.27", "used": "27.87"},
       "picks": [("00000038", 27, 6), ("00020174", 25, 6), ("00035118", 24, 9), ("00055205", 22, 9),
                 ("00055238", 21, 3), ("00080220", 19, 3), ("00110088", 16, 2), ("00135140", 13, 6)],
       "marks": {"00055238": "擦拭"},            # 紙本上寫在號碼旁邊的標註
       "before": {"00055205": "擦拭前"}}         # 標註的前一個號碼
# 條件 2（掃描頁 28–41；2026-12-10 收到）：表頭在第 28 頁（倒著寫）——Sigma plus；U2S＝U2 Smart；
# 10 . 0 . 84 . 0 . 15 . 4；35°C、50%；一S一P＝1S1P＝每一秒噴印一筆。紙本沒有寫卡匣型號（不寫）。
# 表頭旁邊另有一個藍筆的草寫簽名（像兩個中文字），讀不出來，不寫。
# 重量：紙本的 110.74、83.30、27.44（使用者 2026-12-10 確認結束重量是 83.30——第三位的 3 有塗寫，
# 原本讀成像 7 或 4、相減對不上，交付時寫「待確認」並請使用者核對）。
# 挑法：anser-report pick -r 20261209-001 -p 28-41 --set 28:S1=00136273
# （14 頁都看過，沒有「擦拭」「抽墨」的標註；8 個號碼與方向都在 pick.png 上目視核對過）
CP2 = {"model": "U2 Smart", "temp": "35°C", "hum": "50%", "rate": "1S1P", "pages": "28–41",
       "cartridge": None,
       "weight": {"start": "110.74", "end": "83.30", "used": "27.44"},
       "picks": [("00000035", 41, 7), ("00020054", 39, 7), ("00038474", 38, 4), ("00061059", 35, 7),
                 ("00075728", 34, 1), ("00095858", 32, 1), ("00115141", 30, 1), ("00136273", 28, 1)],
       "marks": {}, "before": {}}
# ---- 第三份連續噴印（2026-12-10 收到，一份 PDF 81 頁＝掃描頁 42–122，PDF 第 k 頁＝掃描頁 41+k）----
# 使用者：同一份 PDF 放了不同條件的連續噴印結果，要自己找出第幾頁到第幾頁是哪個條件。
# 分組：anser-report split -r 20261209-001 -p 42-122 → 7 組（每組第一頁是藍筆表頭；計數從頭算起時號碼跳回去）。
# 第 75 頁另有一個倒著寫的小表頭（25°C 一S一P、U2S、10.0.84.0.15.4、Sigma plus），和第 61 頁的表頭相同、
# 號碼接得起來（第 74 頁 10005–15009 → 第 75 頁 88–4433）→ 同一個條件（61–75）。
# （使用者 2026-12-10 確認：第 61、75 頁是同一個條件的頭尾兩張。）
# 七個表頭都寫了 Sigma plus、305SLV1、U2S、10.0.84.0.15.4；濕度只有第 116 頁寫（30%）——使用者 2026-12-10 說明
# 連續噴印的濕度：25°C 是 70%、35°C 是 50%、15°C 是 30%（紙本沒寫的照這個寫，見 CP_HUMIDITY）；日期只有三張寫。
# 重量都自己相減核對過，和紙本一致。標註都是「擦拭」（沒有抽墨），都寫在紙的左側中間（第 44／125 頁是倒著寫、在右側
# 中間）——緊鄰的那一組（和「擦拭」字的方向相同的一組）是擦拭後的第一組；它的前一個號碼在紙的另一半或下一張紙。
# 「擦拭」對應的號碼＝那一組最小、而且完整的圖形（真正的第一個被壓扁或和別的疊在一起時，取下一個完整的；
# 例：第 53 頁 00070316 被壓扁 → 00070317）——使用者 2026-12-10 確認這個判斷是對的。
# 擦拭前與擦拭後的計數相差超過 200 視為異常（使用者 2026-12-10；例如掃描時少掃了取樣紙）：下面會核對。
# 挑出來的圖形都在 pick.png 上目視核對過號碼與方向。
# 最小、最大值（使用者 2026-12-10）：最小（最大）的圖形模糊或疊圖時，在同一張頁面找次小（次大）的；
# 超出紙張邊緣、壓成黑塊而讀不出號碼的不算。所以第 60 頁 00000059（壓扁到字形變形）→ 00000060、
# 第 81 頁 00000061、00000062（疊在一起）→ 00000063。第 122 頁 00000003 工具標成「壓扁」，但放大看清楚完整
# （只是稍窄）→ 保留，用 --set 標成核對過。
# 條件 3：35°C、三S一P＝3 秒噴印 1 次；110.66 − 83.72 ＝ 26.94。第三份 PDF 的第 1–4 頁（掃描頁 42–45）少掃了
#   兩張取樣紙：第 44 頁「擦拭」→ 00084408 的前一個變成 00006565（相差 77843 > 200，異常）。使用者 2026-12-10
#   補掃了一份 6 頁的 PDF（掃描頁 123–128：PDF 第 1、2、3、6 頁＝原本的 42、43、44、45，第 4、5 頁是少掃的兩張：
#   00060621–00060623、00084390–00084394，00026899–00026909、00035471–00035472）→ 改用補掃的這一份。
#   擦拭（第 125 頁）→ 00084408，擦拭前＝00084394（第 126 頁，相差 14；00084391–00084393 疊在一起，00084394 明顯較淡）。
#   anser-report pick -r 20261209-001 -p 123-128 --mark 84408 --set 123:S11=00136078 --set 125:S5=00093160 \
#     --set 125:S7=00093166 --set 126:S5=00084394
#   （工具讀成 00093180、00093168 的是 00093160、00093166；00136078、00084394 放大看清楚完整）
#   補掃之後可取的圖有 8 個 → 不再是「只取到 7 個」。
CP3 = {"model": "U2 Smart", "temp": "35°C", "hum": None, "rate": "3S1P", "pages": "123–128",
       "cartridge": "305SLV1",
       "weight": {"start": "110.66", "end": "83.72", "used": "26.94"},
       "picks": [("00000005", 128, 4), ("00026900", 127, 1), ("00060622", 126, 2), ("00084394", 126, 5),
                 ("00084408", 125, 3), ("00093166", 125, 7), ("00123160", 124, 4), ("00136078", 123, 11)],
       "marks": {"00084408": "擦拭"}, "before": {"00084394": "擦拭前"}}
# 條件 4（掃描頁 46–60）：25°C、一S三P、2025.12.15；111.01 − 81.73 ＝ 29.28；第 53 頁「擦拭」→ 00070317
#   anser-report pick -r 20261209-001 -p 46-60 --mark 70317 --set 60:S4=00000060 --set 46:S4=00136517
#   （00000060、00136517 工具沒有把握，放大看清楚完整）
CP4 = {"model": "U2 Smart", "temp": "25°C", "hum": None, "rate": "1S3P", "pages": "46–60",
       "cartridge": "305SLV1", "date": "2025.12.15",
       "weight": {"start": "111.01", "end": "81.73", "used": "29.28"},
       "picks": [("00000060", 60, 4), ("00025142", 58, 5), ("00045065", 56, 9), ("00070260", 53, 1),
                 ("00070317", 53, 7), ("00090261", 51, 6), ("00116481", 48, 2), ("00136517", 46, 4)],
       "marks": {"00070317": "擦拭"}, "before": {"00070260": "擦拭前"}}
# 條件 5（掃描頁 61–75）：25°C、一S一P；110.72 − 82.35 ＝ 28.37；第 65 頁「擦拭」→ 00090153、第 69 頁 → 00060281
#   anser-report pick -r 20261209-001 -p 61-75 --mark 90153 --mark 60281 --set 69:S5=00060281
CP5 = {"model": "U2 Smart", "temp": "25°C", "hum": None, "rate": "1S1P", "pages": "61–75",
       "cartridge": "305SLV1",
       "weight": {"start": "110.72", "end": "82.35", "used": "28.37"},
       "picks": [("00000088", 75, 7), ("00030439", 72, 7), ("00060267", 69, 1), ("00060281", 69, 5),
                 ("00090122", 66, 14), ("00090153", 65, 9), ("00115099", 63, 7), ("00136154", 61, 11)],
       "marks": {"00060281": "擦拭", "00090153": "擦拭"}, "before": {"00060267": "擦拭前", "00090122": "擦拭前"}}
# 條件 6（掃描頁 76–81）：25°C、三S一P、2025.12.23；111.30 − 82.60 ＝ 28.70；沒有標註
#   anser-report pick -r 20261209-001 -p 76-81
CP6 = {"model": "U2 Smart", "temp": "25°C", "hum": None, "rate": "3S1P", "pages": "76–81",
       "cartridge": "305SLV1", "date": "2025.12.23",
       "weight": {"start": "111.30", "end": "82.60", "used": "28.70"},
       "picks": [("00000063", 81, 5), ("00021190", 80, 4), ("00049873", 79, 3), ("00059905", 79, 4), ("00078289", 78, 2),
                 ("00088320", 78, 6), ("00117532", 77, 6), ("00136523", 76, 8)],
       "marks": {}, "before": {}}
# 條件 7（掃描頁 82–100）：15°C、一S三P；109.62 − 79.69 ＝ 29.93；「擦拭」4 處：第 83 頁 → 00150100
#   （00150088–00150099 疊在一起或壓扁）、第 88 頁 → 00110589（00110547–00110583 疊在一起）、
#   第 92 頁 → 00070090（00070089 壓扁）、第 95 頁 → 00045458 —— 一定要取的 10 個 > 8 → 2 張、補滿 16 個
#   anser-report pick -r 20261209-001 -p 82-100 --mark 150100 --mark 110589 --mark 70090 --mark 45458
CP7 = {"model": "U2 Smart", "temp": "15°C", "hum": None, "rate": "1S3P", "pages": "82–100",
       "cartridge": "305SLV1",
       "weight": {"start": "109.62", "end": "79.69", "used": "29.93"},
       "picks": [("00000021", 100, 5), ("00015366", 99, 3), ("00031268", 97, 3), ("00045389", 96, 7),
                 ("00045458", 95, 5), ("00056649", 94, 10), ("00070058", 93, 8), ("00070090", 92, 2),
                 ("00085156", 91, 2), ("00095166", 90, 1), ("00110516", 88, 1), ("00110589", 88, 4),
                 ("00130237", 86, 6), ("00150023", 84, 12), ("00150100", 83, 5), ("00160088", 82, 6)],
       "marks": {"00045458": "擦拭", "00070090": "擦拭", "00110589": "擦拭", "00150100": "擦拭"},
       "before": {"00045389": "擦拭前", "00070058": "擦拭前", "00110516": "擦拭前", "00150023": "擦拭前"}}
# 條件 8（掃描頁 101–115）：15°C、一S一P；111.09 − 85.08 ＝ 26.01；第 109 頁「擦拭」→ 00055869
#   （第十一版誤認 00055869 疊在一起、改用 00055871；第十二版放大看是清楚完整的，只是緊貼著 00055894、
#   工具沒有框到 → 用千分座標切）
#   anser-report pick -r 20261209-001 -p 101-115 --mark 55871（00055869 沒被偵測到，用最接近的 00055871 代替挑選，
#   其餘 6 個不受影響）
CP8 = {"model": "U2 Smart", "temp": "15°C", "hum": None, "rate": "1S1P", "pages": "101–115",
       "cartridge": "305SLV1",
       "weight": {"start": "111.09", "end": "85.08", "used": "26.01"},
       "picks": [("00000007", 115, 9), ("00020029", 113, 7), ("00035191", 112, 9), ("00055821", 110, 11),
                 ("00055869", 109, {"box": [234, 625, 305, 693], "snap": False}),
                 ("00080318", 107, 2), ("00110210", 104, 5), ("00135900", 101, 5)],
       "marks": {"00055869": "擦拭"}, "before": {"00055821": "擦拭前"}}
# 條件 9（掃描頁 116–122）：15°C、30%、三S一P、2025.12.19；111.48 − 84.78 ＝ 26.70；第 119 頁「擦拭」→ 00070311
#   anser-report pick -r 20261209-001 -p 116-122 --mark 70311 --set 122:S6=00000003
CP9 = {"model": "U2 Smart", "temp": "15°C", "hum": "30%", "rate": "3S1P", "pages": "116–122",
       "cartridge": "305SLV1", "date": "2025.12.19",
       "weight": {"start": "111.48", "end": "84.78", "used": "26.70"},
       "picks": [("00000003", 122, 6), ("00025757", 121, 1), ("00043372", 120, 1), ("00070285", 119, 1),
                 ("00070311", 119, 7), ("00090108", 118, 1), ("00118518", 117, 3), ("00136362", 116, 5)],
       "marks": {"00070311": "擦拭"}, "before": {"00070285": "擦拭前"}}
CP_TESTS = [CP1, CP2, CP3, CP4, CP5, CP6, CP7, CP8, CP9]
# 連續噴印的濕度（使用者 2026-12-10）：紙本沒寫濕度時依溫度寫；紙本有寫的要和這個一致
CP_HUMIDITY = {"35°C": "50%", "25°C": "70%", "15°C": "30%"}
for test in CP_TESTS:
    assert test["hum"] in (None, CP_HUMIDITY[test["temp"]]), (test["pages"], test["hum"])
    test["hum"] = test["hum"] or CP_HUMIDITY[test["temp"]]
CP_PER_SLIDE, CP_LIMIT = 8, 16
PENDING = "待確認"


def speed(paper):
    """噴印速度的寫法（使用者 2026-12-10）：紙本「1S3P」＝1 秒噴印 3 次 →「3P/1s」；3 秒噴印 1 次（3S1P）→「1P/3s」。"""
    match = re.fullmatch(r"(\d+)S(\d+)P", paper)
    assert match, f"看不懂的噴印速度寫法：{paper!r}（先問使用者）"
    seconds, prints = match.groups()
    return f"{prints}P/{seconds}s"


assert speed("1S3P") == "3P/1s" and speed("3S1P") == "1P/3s" and speed("1S1P") == "1P/1s"
for test in CP_TESTS:
    assert len(test["picks"]) <= CP_LIMIT
    required = 2 + len(test["marks"]) + len(test["before"])     # 最小、最大、標註與它前一個
    full = min(CP_LIMIT, max(CP_PER_SLIDE, -(-required // CP_PER_SLIDE) * CP_PER_SLIDE))
    # 可取的圖不夠時只取可取的數量（使用者 2026-12-10），其餘都要剛好補滿
    assert len(test["picks"]) == full or (test.get("short") and required <= len(test["picks"]) < full)
    assert [n for n, *_ in test["picks"]] == sorted(n for n, *_ in test["picks"])
    assert set(test["marks"]) | set(test["before"]) <= {n for n, *_ in test["picks"]}
    for mark in test["marks"]:              # 擦拭前與擦拭後相差超過 200 視為異常（使用者 2026-12-10）
        before = max((int(n) for n in test["before"] if int(n) < int(mark)), default=None)
        assert before is not None and int(mark) - before <= WIPE_GAP, \
            f"{test['pages']}：{mark} 和擦拭前 {before} 相差超過 {WIPE_GAP}——可能少掃了取樣紙，先向使用者回報"
    if test["weight"]:                      # 消耗重量自己算一次，和紙本寫的核對
        weight = test["weight"]
        assert f"{float(weight['start']) - float(weight['end']):.2f}" == weight["used"], weight


def decap_time(result):
    """Decap Time＝這個測試判定為 OK 的最高時間（使用者 2026-12-09 的定義）。"""
    ok = [TIMES[i] for i, r in enumerate(result) if r == "OK"]
    return ok[-1] if ok else "—"


def key(text, size):
    """結論數值：粗體＋品牌色。"""
    return {"text": text, "tone": "key", "font_size": size}


SL_BASE_COND = next(cond for cond in DECAP if cond["label"] == SL_BASE)


def sl_time(test):
    return decap_time(test["result"])


def sl_worse(test):
    """老化後的 Decap Time 比原有的（同一個機型、室溫）短＝變差。Decap Time＝判定為 OK 的最高 Testing Time。"""
    aged, base = sl_time(test), decap_time(SL_BASE_COND[test["model"]]["result"])
    assert aged != "—" and base != "—", "連 BASELINE 都 NG：怎麼比較先問使用者"
    return TIMES.index(aged) < TIMES.index(base)


def sl_test(age, model, cart):
    return next(t for t in SHELF if (t["age"], t["model"], t["cart"]) == (age, model, cart))


# 讀到的結果核對一次（Decap Time＝OK 的最高時間）：X1 全部 120 MIN；U2 ProS 9m 60 MIN、12m 30／60 MIN
assert [sl_time(t) for t in SHELF if t["model"] == "X1"] == ["120 MIN"] * 10
assert [sl_time(t) for t in SHELF if t["model"] == "U2 ProS"] == ["120 MIN"] * 6 + ["60 MIN"] * 2 + ["30 MIN", "60 MIN"]
assert not any(sl_worse(t) for t in SHELF)             # 和原有的（X1 120 MIN、U2 ProS 30 MIN）比，都沒有變差


def sl_months(model):
    """一個機型的 shelf life（月）＝從最短的老化時間連續算起，兩支卡匣的 Decap 都沒有變差的最長老化時間
    （「4m」＝老化 4 個月）。"""
    kept = [not any(sl_worse(sl_test(age, model, cart)) for cart in SL_CARTS) for age in SL_AGES]
    n = kept.index(False) if False in kept else len(kept)
    assert n > 0, f"{model} 最短的老化時間就變差：shelf life 怎麼寫先問使用者"
    assert not any(kept[n:]), f"{model} 變差之後、更長的老化時間又沒有變差：shelf life 怎麼寫先問使用者"
    return int(SL_AGES[n - 1].rstrip("m"))


# 這個產品的 shelf life：結論必須寫幾個月（使用者 2026-12-10），而且只寫一個值（使用者 2026-12-10）
# ——各機型的值取較短的那一個（提案；第一個案例兩個機型都是 12 個月，還沒遇到不同的情況）
assert [sl_months(m) for m in MODELS] == [12, 12]       # 4m–12m 都沒有變差 → 測到的最長老化時間
SL_SHELF_LIFE = f"{min(sl_months(m) for m in MODELS)} 個月"


def short_dates(dates):
    """["2025.12.2", "2025.12.3"] → "2025.12.2／12.3"（同一年只寫一次）。"""
    first, *rest = dates
    return "／".join([first] + [d[5:] if d[:5] == first[:5] else d for d in rest])


# OD 值：一種解析度只取一個值＝該解析度所有讀值的最高值，不分 1st／Recovery；
# 300 x 400 的 Single left／right 也合併成一個值（使用者 2026-12-09）。
OD_GROUPS = [("600 x 400", ["600 x 400 (Double)"]),
             ("300 x 400", ["300 x 400 (Single left)", "300 x 400 (Single right)"])]


def od_group(name):
    return next(group for group in OD_GROUPS if name in group[1])


def od_value(names):
    readings = [v for cond, run, strip, values in OD if cond.replace("\n", " ") in names for v in values]
    return max(readings, key=float)


slides = []

# ---- 封面 ----------------------------------------------------------------
# Testing Date：所有紙本寫的日期的範圍（紙本沒寫日期的不算）
ALL_DATES = (["2025.11.26", SUB_INFO["date"]] + [cond["date"] for cond in DECAP]
             + [t["date"] for t in CP_TESTS if t.get("date")] + [t["date"] for t in SHELF])
first_date, last_date = (f(ALL_DATES, key=lambda d: tuple(int(x) for x in d.split("."))) for f in (min, max))
assert (first_date, last_date) == ("2025.11.26", "2025.12.29")
slides.append({"type": "封面", "fields": {
    "標題": f"{INK}\n墨水測試報告",
    "副標題": f"Cartridge {CARTRIDGE}｜Ink batch {BATCH}\n"
              f"Testing Date {short_dates([first_date, last_date]).replace('／', '–')}｜Technician：{TECH}",
}})

# ---- 測試總覽 ------------------------------------------------------------
rows = [["測試項目", "條件", "機型", "Fire Parameter", "Temperature", "Humidity", "Testing Date", "掃描頁"]]
rows.append(["Resolution／Optical Density", "—", "U2 ProS", FIRE["U2 ProS"], "20.5°C", "62%", "2025.11.26", "1"])
pages_note = {("高溫", "X1"): "2、3", ("高溫", "U2 ProS"): "4、5"}
for cond in DECAP:
    for n, model in enumerate(MODELS):
        first = [{"text": "Decap Time", "rowspan": 2}, {"text": f"{cond['label']}", "rowspan": 2}] if n == 0 else []
        rows.append(first + [model, FIRE[model], cond["temp"], cond["hum"], cond["date"],
                             pages_note.get((cond["label"], model), str(cond[model]["page"]))])
none = {"text": "—", "tone": "muted"}
for n, test in enumerate(WF):
    first = [{"text": "Working Frequency", "rowspan": len(WF)},
             {"text": f"{FREQS[0]}–{FREQS[-1]}", "rowspan": len(WF)}] if n == 0 else []
    rows.append(first + [test["model"], FIRE[test["model"]], none, none, none, str(test["page"])])
rows.append(["Substrate", "3 sec／60 sec", SUB_INFO["model"], SUB_INFO["fire"], SUB_INFO["temp"], SUB_INFO["hum"],
             SUB_INFO["date"], "12"])
cp_rows = []
for n, test in enumerate(CP_TESTS):           # 一個噴印條件一列；紙本沒有寫的（濕度、日期）寫「—」
    first = [{"text": "Continuous Printing", "rowspan": len(CP_TESTS)}] if n == 0 else []
    cp_rows.append(first + [speed(test["rate"]), test["model"], FIRE[test["model"]], test["temp"],
                            test["hum"] or none, test.get("date") or none, test["pages"]])
OVERVIEW_COLS = {"col_widths": [6.7, 3.6, 2.7, 4.7, 3.2, 2.5, 3.3, 2.5], "font_size": 12, "row_height": "0.84cm"}
ink_table = {"box": ["2.05cm", "3.9cm", "29.2cm", "1.8cm"],
             "table": {"rows": [["Ink name", "Cartridge", "Ink batch", "Technician", "文件編號"],
                                [INK, CARTRIDGE, BATCH, TECH,
                                 {"text": f"Resolution：01180506｜Decap Time：01180505｜Substrate：{SUB_INFO['doc']}",
                                  "font_size": 11}]],
                       "col_widths": [3.4, 3.4, 3.4, 3.4, 15.6], "font_size": 12}}
# Shelf Life：一個老化、一個機型一列（兩支卡匣的溫濕度、日期、掃描頁用「／」「、」並列，依 shelf life 1、2 的順序）
sl_overview = []
for i, age in enumerate(SL_AGES):
    for n, model in enumerate(MODELS):
        tests = [sl_test(age, model, cart) for cart in SL_CARTS]
        first = [{"text": "Shelf Life", "rowspan": len(SL_AGES) * len(MODELS)}] if i == 0 and n == 0 else []
        first += [{"text": age, "rowspan": len(MODELS)}] if n == 0 else []
        sl_overview.append(first + [model, FIRE[model], "／".join(t["temp"] for t in tests),
                                    "／".join(t["hum"] for t in tests), short_dates([t["date"] for t in tests]),
                                    "、".join(str(t["page"]) for t in tests)])
decap_end_row = 2 + 2 * len(DECAP)              # 表頭、OD、Decap 之後是 Working Frequency、Substrate
# 測試總覽分三頁：(1/3) 表頭資訊、OD、Decap、Working Frequency、Substrate；(2/3) 連續噴印；(3/3) Shelf Life
# （使用者 2026-12-10：Shelf life 的測試結果放在測試項目的最後面）
OVERVIEW_COLS_2 = {**OVERVIEW_COLS, "col_widths": [4.4, 3.5, 2.5, 4.2, 4.0, 3.0, 4.5, 3.1]}
overviews = [
    {"type": "表格頁", "fields": {"標題": "測試總覽 (1/3)"}, "extras": [
        ink_table,
        {"box": ["2.05cm", "5.85cm", "29.2cm", "11.6cm"],
         "table": {"rows": rows, **OVERVIEW_COLS, "vrules": [2],
                   "hrules": [2, decap_end_row, decap_end_row + len(WF)]}}]},
    {"type": "表格頁", "fields": {"標題": "測試總覽 (2/3)"}, "extras": [
        {"box": ["2.05cm", "3.9cm", "29.2cm", "13.6cm"],
         "table": {"rows": [rows[0]] + cp_rows, **OVERVIEW_COLS, "vrules": [2]}}]},
    {"type": "表格頁", "fields": {"標題": "測試總覽 (3/3)"}, "extras": [
        {"box": ["2.05cm", "3.9cm", "29.2cm", "13.6cm"],
         "table": {"rows": [rows[0]] + sl_overview, **OVERVIEW_COLS_2, "vrules": [2]}}]},
]

# ---- 結論（封面後的第一頁：整份報告的總結）---------------------------------
# 一張合併的表格：表頭是墨水名稱，接著 OD 值，再接 Decap Time（三個溫度都在裡面），不分開寫（使用者 2026-12-09）。
summary = [
    [{"text": "測試項目", "colspan": 2, "rowspan": 2}, {"text": INK, "colspan": len(COLUMNS), "font_size": 17}],
    [title for title, members in COLUMNS],
]


def values(found):
    """每一欄一格：有測的寫結論數值（粗體加顏色），沒有測的寫「—」。U2 ProS 與 U2 Smart 在同一欄。"""
    cells = []
    for title, members in COLUMNS:
        got = [found[m] for m in members if m in found]
        # 同一列兩個兄弟機種都有數值時怎麼寫，使用者還沒有指定：遇到時先問
        assert len(got) <= 1, f"{title} 這一欄同一列有兩個機型的數值：{found}"
        if not got:
            cells.append({"text": "—", "tone": "muted"})
        else:
            cells.append(got[0] if isinstance(got[0], dict) else key(got[0], 17))
    return cells


for i, (label, names) in enumerate(OD_GROUPS):
    row = [{"text": "Optical Density", "rowspan": len(OD_GROUPS)}] if i == 0 else []
    summary.append(row + [{"text": label, "tone": "sub"}] + values({"U2 ProS": od_value(names)}))
for i, cond in enumerate(DECAP):
    row = [{"text": "Decap Time", "rowspan": len(DECAP)}] if i == 0 else []
    row.append({"text": f"{cond['label']} {cond['temp']}／{cond['hum']}", "tone": "sub"})
    summary.append(row + values({m: decap_time(cond[m]["result"]) for m in MODELS}))


summary.append([{"text": "Working Frequency"}, {"text": f"{FREQS[0]}–{FREQS[-1]}", "tone": "sub"}]
               + values({test["model"]: working_frequency(test) for test in WF}))
for i, column in enumerate(("3 sec", "60 sec")):
    row = [{"text": "Substrate", "rowspan": 2}] if i == 0 else []
    summary.append(row + [{"text": column, "tone": "sub"}] + values({SUB_INFO["model"]: adhesion(column)}))
# 連續噴印：所有噴印條件合併成幾列，不要一個條件一列（使用者 2026-12-10 看過第十六版後）——
# 平均噴印重量、最低噴印重量、最低噴印重量對應的筆數、擦拭次數。
# 噴印重量＝紙本的墨匣消耗重量（初始 − 結束，紙本沒有寫單位）；筆數＝那個條件的最大計數（最後一筆的號碼）；
# 擦拭次數＝紙本上「擦拭」標註的數目，所有條件合計（沒有「抽墨」的標註）。
def cp_condition(test):
    climate = f"{test['temp']}／{test['hum']}" if test["hum"] else test["temp"]   # 紙本沒有寫濕度的不寫
    return f"{climate}｜{speed(test['rate'])}"


def used_weight(test):
    assert test["weight"] and test["weight"]["used"] != PENDING, f"{test['pages']} 的重量還沒確認：先問使用者"
    return Decimal(test["weight"]["used"])


def cp_lowest(tests):
    low = min(tests, key=used_weight)
    assert sum(used_weight(t) == used_weight(low) for t in tests) == 1, "最低噴印重量有兩個條件一樣：怎麼寫先問使用者"
    return low


def cp_merged(make):
    """一個機型一格（U2 ProS 與 U2 Smart 在同一欄；同一欄兩個機型都有數值時 values() 會停下來）。"""
    models = dict.fromkeys(test["model"] for test in CP_TESTS)
    return values({m: make([t for t in CP_TESTS if t["model"] == m]) for m in models})


def cp_average(tests):
    total = sum(used_weight(t) for t in tests)
    return key(str((total / len(tests)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), 17)


def cp_lowest_cell(tests):
    low = cp_lowest(tests)
    return {"text": [{"text": low["weight"]["used"], "tone": "key", "font_size": 17},
                     {"text": cp_condition(low), "font_size": 11}]}


def cp_lowest_count(tests):
    # 最後一個取樣就是最大計數（第一個案例最低重量的 15°C｜1P/1s：第 101 頁的 00135900 是紙上最後一筆，放大核對過）
    return key(f"{int(cp_lowest(tests)['picks'][-1][0]):,} 筆", 17)


def cp_wipes(tests):
    return key(f"{sum(1 for t in tests for v in t['marks'].values() if v == '擦拭')} 次", 17)


assert str(cp_average(CP_TESTS)["text"]) == "27.92"                  # (27.87+27.44+…+26.70) ÷ 9
assert cp_lowest(CP_TESTS) is CP8 and CP8["picks"][-1][0] == "00135900"
assert cp_wipes(CP_TESTS)["text"] == "11 次"                          # 1+0+1+1+2+0+4+1+1
CP_ROWS = [("平均噴印重量", cp_average), ("最低噴印重量", cp_lowest_cell),
           ("最低噴印重量的筆數", cp_lowest_count), ("擦拭次數（合計）", cp_wipes)]
cp_summary = []
for i, (label, make) in enumerate(CP_ROWS):
    row = [{"text": "Continuous Printing", "rowspan": len(CP_ROWS)}] if i == 0 else []
    cp_summary.append(row + [{"text": label, "tone": "sub"}] + cp_merged(make))
# Shelf Life 放在測試項目的最後面（使用者 2026-12-10），比較的基準是上面 Decap Time 的室溫那一列
# 只寫一個值：這個產品的 shelf life，跨所有機型的欄（使用者 2026-12-10）
sl_summary_row = [{"text": "Shelf Life"}, {"text": f"{SL_BASE}｜{SL_AGES[0]}–{SL_AGES[-1]}", "tone": "sub"},
                  dict(key(SL_SHELF_LIFE, 17), colspan=len(COLUMNS))]
tail = cp_summary + [sl_summary_row]
od_end = 2 + len(OD_GROUPS)
decap_end = od_end + len(DECAP)
body_rows = len(summary) - 2 + len(tail)
SUMMARY_STYLE = {"header": 2, "col_widths": [5.5, 6.0, 8.85, 8.85], "font_size": 13, "header_font_size": 13,
                 "header_height": "0.75cm", "row_height": "1.1cm" if body_rows <= 11 else "0.9cm",
                 "vrules": [1, 2, 3]}
sub_end = decap_end + 1 + 2                     # Working Frequency 一列、Substrate 兩列
if body_rows <= 13:                             # 一頁放得下（列高 1.1 cm；12–13 列時 0.9 cm）
    slides.append({"type": "表格頁", "fields": {"標題": "結論"}, "extras": [
        {"box": ["2.05cm", "3.85cm", "29.2cm", "14.2cm"],
         "table": {"rows": summary + tail, **SUMMARY_STYLE,
                   "hrules": [od_end, decap_end, decap_end + 1, sub_end, sub_end + len(cp_summary)]}}]})
else:                                           # 連續噴印的條件多：同一張表延續到第二頁（表頭相同）
    slides.append({"type": "表格頁", "fields": {"標題": "結論 (1/2)"}, "extras": [
        {"box": ["2.05cm", "3.85cm", "29.2cm", "14.2cm"],
         "table": {"rows": summary, **SUMMARY_STYLE, "hrules": [od_end, decap_end, decap_end + 1]}}]})
    slides.append({"type": "表格頁", "fields": {"標題": "結論 (2/2)"}, "extras": [
        {"box": ["2.05cm", "3.85cm", "29.2cm", "14.2cm"],
         "table": {"rows": summary[:2] + tail, **SUMMARY_STYLE, "hrules": [2 + len(cp_summary)]}}]})

# ---- OD ------------------------------------------------------------------
od_rows = [
    [{"text": "Test Conditions", "colspan": 2, "rowspan": 2}, {"text": "Test Pattern", "rowspan": 2},
     {"text": "Optical Density", "colspan": 5}],
    ["C", "M", "Y", "K", "最高值"],
]
seen_groups = set()
for i, (cond, run, strip, values) in enumerate(OD):
    label, names = od_group(cond.replace("\n", " "))
    best = od_value(names)
    row = []
    if i % 2 == 0:
        row.append({"text": cond, "rowspan": 2})
    row.append(run)
    row.append({"page": 1, "strip": strip, "part": "full", "size": "od_full"})
    row += [{"text": v, "bold": True} if v == best else v for v in values]      # 最高值的來源用粗體
    if label not in seen_groups:                                                # 一種解析度一格：跨它所有的列
        seen_groups.add(label)
        row.append({"text": best, "tone": "key", "font_size": 17, "rowspan": 2 * len(names)})
    od_rows.append(row)
slides.append({"type": "表格頁", "fields": {"標題": "Resolution｜Optical Density"}, "extras": [
    {"box": ["2.05cm", "3.95cm", "29.2cm", "1.7cm"],
     "table": {"rows": [["Ink name", "機型", "Fire Parameter", "Cartridge", "Ink batch", "Testing Date",
                         "Temperature", "Humidity", "Technician"],
                        [INK, "U2 ProS", FIRE["U2 ProS"], CARTRIDGE, BATCH, "2025.11.26", "20.5°C", "62%", TECH]],
               "col_widths": [3.2, 2.6, 4.9, 3.0, 3.2, 3.2, 3.3, 2.7, 3.1], "font_size": 12}},
    {"box": ["2.05cm", "6.1cm", "29.2cm", "10.75cm"],
     "table": {"rows": od_rows, "header": 2, "col_widths": [4.0, 2.6, 14.8, 1.45, 1.45, 1.45, 1.45, 2.0],
               "font_size": 13, "header_height": "0.7cm", "row_height": "1.55cm", "vrules": [3, 7],
               "hrules": [4]}},
]})

# ---- Decap 結果總表 -------------------------------------------------------
def short_times(times):
    """["1 MIN", "30 MIN"] → "1, 30 MIN"（同一格裡單位只寫一次）。"""
    return ", ".join(t.replace(" MIN", "") for t in times) + " MIN"


head1 = [{"text": "Testing Time", "rowspan": 2}]
head2 = []
for cond in DECAP:
    head1.append({"text": [f"{cond['label']} {cond['temp']}／{cond['hum']}", cond["date"]], "colspan": 2})
    head2 += MODELS
matrix = [head1, head2]
for t, time in enumerate(TIMES):
    row = [time]
    for cond in DECAP:
        row += [cond[m]["result"][t] for m in MODELS]
    matrix.append(row)
ng_rows = [[{"text": "條件", "rowspan": 2}, {"text": "Decap Time", "colspan": 2}], MODELS]
for cond in DECAP:
    ng_rows.append([f"{cond['label']} {cond['temp']}"] + [key(decap_time(cond[m]["result"]), 15) for m in MODELS])
slides.append({"type": "表格頁", "fields": {"標題": "Decap Time｜結果總表"}, "extras": [
    {"box": ["2.05cm", "3.95cm", "18.2cm", "12.6cm"],
     "table": {"rows": matrix, "header": 2, "col_widths": [3.8, 2.4, 2.4, 2.4, 2.4, 2.4, 2.4],
               "font_size": 13, "header_font_size": 11, "row_height": "1.12cm", "tones": {"OK": "ok", "NG": "ng"},
               "vrules": [1, 3, 5]}},
    {"box": ["20.75cm", "3.95cm", "10.5cm", "6cm"],
     "table": {"rows": ng_rows, "header": 2, "col_widths": [3.3, 3.6, 3.6], "font_size": 12,
               "header_font_size": 11, "row_height": "1.1cm", "vrules": [1, 2]}},
]})

# ---- Decap 各溫度 ---------------------------------------------------------
for cond in DECAP:
    head1 = [{"text": "Testing Time", "rowspan": 2}]
    head2 = []
    for model in MODELS:
        head1.append({"text": f"{model}（{FIRE[model]}）", "colspan": 2})
        head2 += ["噴印（前段）", "Conclusion"]
    rows = [head1, head2]
    for t, time in enumerate(TIMES):
        row = [time]
        for model in MODELS:
            row.append({"page": cond[model]["page"], "strip": t + 1, "part": "front", "size": "decap_front"})
            row.append(cond[model]["result"][t])
        rows.append(row)
    info = [["Ink name", INK], ["Cartridge", CARTRIDGE], ["Ink batch", BATCH], ["Testing Date", cond["date"]],
            ["Temperature", cond["temp"]], ["Humidity", cond["hum"]], ["Technician", TECH]]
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
    dt = [[model, key(decap_time(cond[model]["result"]), 17)] for model in MODELS]
    extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3cm"],
                   "table": {"rows": [["機型", "Decap Time"]] + dt, "col_widths": [3.4, 7.61],
                             "font_size": 12, "header_height": "0.7cm", "row_height": "0.95cm",
                             "vrules": [1]}})
    y += 0.7 + 2 * 0.95 + 0.35
    if cond.get("extra"):
        ex_rows = [["機型", "手寫標註", "補充噴印（前段）", "直線判定"]]
        for model, label, page, strip, verdict in cond["extra"]:
            ex_rows.append([model, label, {"page": page, "strip": strip, "part": "front", "size": "decap_front"},
                            verdict])
        extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "4cm"],
                       "table": {"rows": ex_rows, "col_widths": [2.1, 2.3, 4.3, 2.31], "font_size": 11,
                                 "header_height": "0.7cm", "row_height": "1.38cm",
                                 "tones": {"OK": "ok", "NG": "ng"}}})
    slides.append({"type": "表格頁", "fields": {"標題": f"Decap Time｜{cond['label']} {cond['temp']}"},
                   "extras": extras})

# ---- Shelf Life：老化後的卡匣測 Decap，和原有的 Decap（室溫）比較 ----------------------
# 比較頁：列＝原有＋各老化，欄＝機型 × 卡匣；比原有的短（變差）的格子標紅；最後一列是每支卡匣和原有比較的結果。
sl_head = [[{"text": "老化", "rowspan": 2}] + [{"text": f"{m}（{FIRE[m]}）", "colspan": 2} for m in MODELS],
           SL_CARTS * len(MODELS)]
base_label = ["原有", f"{SL_BASE} {SL_BASE_COND['temp']}／{SL_BASE_COND['hum']}"]
sl_rows = sl_head + [[{"text": base_label, "tone": "sub"}]
                     + [dict(key(decap_time(SL_BASE_COND[m]["result"]), 16), colspan=2) for m in MODELS]]
for age in SL_AGES:
    row = [age]
    for model in MODELS:
        for cart in SL_CARTS:
            test = sl_test(age, model, cart)
            row.append({"text": sl_time(test), "tone": "ng", "font_size": 16} if sl_worse(test) else key(sl_time(test), 16))
    sl_rows.append(row)
verdict_row = [{"text": "與原有比較", "tone": "sub"}]
for model in MODELS:
    for cart in SL_CARTS:
        worse = any(sl_worse(sl_test(age, model, cart)) for age in SL_AGES)
        verdict_row.append({"text": "變差" if worse else "未變差", "tone": "ng" if worse else "ok"})
sl_rows.append(verdict_row)
# 最後一列：這個產品的 shelf life（幾個月，只寫一個值；使用者 2026-12-10）
sl_rows.append([{"text": "Shelf Life", "tone": "sub"}, dict(key(SL_SHELF_LIFE, 16), colspan=len(MODELS) * len(SL_CARTS))])
# Shelf Life 放在測試項目的最後面（連續噴印之後、測試總覽之前；使用者 2026-12-10）
sl_slides = []
sl_slides.append({"type": "表格頁", "fields": {"標題": "Shelf Life｜Decap Time 比較"}, "extras": [
    {"box": ["2.05cm", "3.9cm", "29.2cm", "11cm"],
     "table": {"rows": sl_rows, "header": 2, "col_widths": [6.8, 5.6, 5.6, 5.6, 5.6], "font_size": 14,
               "header_font_size": 12, "header_height": "0.75cm", "row_height": "1.05cm",
               "vrules": [1, 3], "hrules": [3, 3 + len(SL_AGES)]}}]})

# 各老化、各機型一頁：兩支卡匣並排（和 Decap 各溫度頁同樣的排法）；右側是表頭資訊、各卡匣的測試條件、
# 和原有的比較，以及補充噴印（有的話）。
for age in SL_AGES:
    for model in MODELS:
        tests = [sl_test(age, model, cart) for cart in SL_CARTS]
        head1 = [{"text": "Testing Time", "rowspan": 2}] + [{"text": t["cart"], "colspan": 2} for t in tests]
        rows = [head1, ["噴印（前段）", "Conclusion"] * len(tests)]
        for i, time in enumerate(TIMES):
            row = [time]
            for test in tests:
                strip = SL_STRIPS.get(test["page"], range(1, 10))[i]
                row.append({"page": test["page"], "strip": strip, "part": "front", "size": "decap_front"})
                row.append(test["result"][i])
            rows.append(row)
        info = [["Ink name", INK], ["機型", model], ["Fire Parameter", FIRE[model]], ["Cartridge", CARTRIDGE],
                ["Ink batch", BATCH], ["Technician", TECH]]
        extras = [
            {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
             "table": {"rows": rows, "header": 2, "col_widths": [3.3, 4.3, 2.9, 4.3, 2.9], "font_size": 13,
                       "header_font_size": 11, "header_height": "0.68cm", "row_height": "1.38cm",
                       "tones": {"OK": "ok", "NG": "ng"}, "vrules": [1, 3]}},
            {"box": [PANEL_X, "3.9cm", PANEL_W, "4.2cm"],
             "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                       "row_height": "0.66cm", "align": ["left", "left"]}},
        ]
        y = 3.9 + len(info) * 0.66 + 0.35
        cond_rows = [["卡匣", "Testing Date", "Temp.／Humidity"]]
        cond_rows += [[t["cart"], t["date"], f"{t['temp']}／{t['hum']}"] for t in tests]
        extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "2.2cm"],
                       "table": {"rows": cond_rows, "col_widths": [3.4, 3.6, 4.01], "font_size": 11,
                                 "header_height": "0.7cm", "row_height": "0.7cm", "vrules": [1, 2]}})
        y += 0.7 + 2 * 0.7 + 0.35
        cmp_rows = [["", "Decap Time", "與原有比較"],
                    [f"原有（{SL_BASE}）", key(decap_time(SL_BASE_COND[model]["result"]), 15), {"text": "—", "tone": "muted"}]]
        for test in tests:
            worse = sl_worse(test)
            cmp_rows.append([test["cart"], key(sl_time(test), 15),
                             {"text": "變差" if worse else "未變差", "tone": "ng" if worse else "ok"}])
        extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3.4cm"],
                       "table": {"rows": cmp_rows, "col_widths": [3.4, 3.8, 3.81], "font_size": 12,
                                 "header_height": "0.7cm", "row_height": "0.85cm", "vrules": [1, 2]}})
        y += 0.7 + 3 * 0.85 + 0.35
        ex_rows = [["卡匣", "位置", "補充噴印（前段）", "直線判定"]]
        for test in tests:
            for where, strip, verdict in SL_EXTRA.get(test["page"], []):
                ex_rows.append([test["cart"], where, {"page": test["page"], "strip": strip, "part": "front",
                                                      "size": "decap_front"}, verdict])
        if len(ex_rows) > 1:
            extras.append({"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "4cm"],
                           "table": {"rows": ex_rows, "col_widths": [2.4, 2.0, 4.3, 2.31], "font_size": 11,
                                     "header_height": "0.7cm", "row_height": "1.38cm",
                                     "tones": {"OK": "ok", "NG": "ng"}}})
        sl_slides.append({"type": "表格頁", "fields": {"標題": f"Shelf Life｜{model}｜{age}"}, "extras": extras})

# ---- Working Frequency：一個機型一頁 ----------------------------------------
WF_X, WF_W = PANEL_X, PANEL_W
for test in WF:
    rows = [
        [{"text": "Frequency", "rowspan": 2}, {"text": "噴印", "rowspan": 2}, {"text": "等級", "colspan": 4}],
        ["ABC", ["2 行", "ABC"], ["4 行", "ABC"], ["QR code", "＋一維碼"]],
    ]
    for n, (freq, grades) in enumerate(zip(FREQS, test["grades"]), start=1):
        rows.append([freq, {"page": test["page"], "strip": n, "part": "full", "size": "wf_full"}] + list(grades))
    info = [["Ink name", INK], ["機型", test["model"]], ["Fire Parameter", FIRE[test["model"]]],
            ["Frequency", f"{FREQS[0]}–{FREQS[-1]}"]]
    extras = [
        {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
         "table": {"rows": rows, "header": 2, "col_widths": [2.5, 7.5, 1.75, 1.75, 1.75, 2.45],
                   "font_size": 13, "header_font_size": 11, "header_height": "0.6cm", "row_height": "1.2cm",
                   "tones": {"A": "ok", "B": "warn", "C": "ng"}, "vrules": [2]}},
        {"box": [WF_X, "3.9cm", WF_W, "3cm"],
         "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                   "row_height": "0.66cm", "align": ["left", "left"]}},
    ]
    y = 3.9 + len(info) * 0.66 + 0.35
    extras.append({"box": [WF_X, f"{y:.2f}cm", WF_W, "2cm"],
                   "table": {"rows": [["機型", "Working Frequency"],
                                      [test["model"], key(working_frequency(test), 17)]],
                             "col_widths": [3.4, 7.61], "font_size": 12, "header_height": "0.7cm",
                             "row_height": "0.95cm", "vrules": [1]}})
    y += 0.7 + 0.95 + 0.35
    legend = [["等級", "說明"]] + [[{"text": grade, "tone": tone}, text] for grade, text, tone in GRADE_TEXT]
    extras.append({"box": [WF_X, f"{y:.2f}cm", WF_W, "3cm"],
                   "table": {"rows": legend, "col_widths": [3.4, 7.61], "font_size": 11, "header_height": "0.66cm",
                             "row_height": "0.66cm", "first_col": False, "align": ["center", "left"]}})
    slides.append({"type": "表格頁", "fields": {"標題": f"Working Frequency｜{test['model']}"}, "extras": extras})

# ---- Substrate（材質附著）--------------------------------------------------
def score(value):
    return {"text": str(value), "tone": "ok" if value >= ADHERE else "ng"}


half = (len(SUBSTRATES) + 1) // 2
rows = [["No", "Substrates", "3 sec", "60 sec", "No", "Substrates", "3 sec", "60 sec"]]
for i in range(half):
    row = []
    for index in (i, i + half):
        if index < len(SUBSTRATES):
            name, fast, slow = SUBSTRATES[index]
            row += [{"text": str(index + 1), "tone": "sub"}, {"text": name, "align": "left"}, score(fast), score(slow)]
        else:
            row += [None, None, None, None]
    rows.append(row)
info = [["Ink name", INK], ["機型", SUB_INFO["model"]], ["Fire Parameter", SUB_INFO["fire"]],
        ["Cartridge", SUB_INFO["cartridge"]], ["Date", SUB_INFO["date"]], ["Temp.", SUB_INFO["temp"]],
        ["Humidity", SUB_INFO["hum"]], ["Technician", SUB_INFO["tech"]], ["文件編號", SUB_INFO["doc"]]]
y = 3.9 + len(info) * 0.62 + 0.35
slides.append({"type": "表格頁", "fields": {"標題": "Substrate｜材質附著"}, "extras": [
    {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
     "table": {"rows": rows, "col_widths": [1.0, 4.25, 1.8, 1.8, 1.0, 4.25, 1.8, 1.8], "font_size": 12,
               "header_font_size": 11, "header_height": "0.7cm", "row_height": "0.86cm", "vrules": [4]}},
    {"box": [PANEL_X, "3.9cm", PANEL_W, "6cm"],
     "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
               "row_height": "0.62cm", "align": ["left", "left"]}},
    {"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "3cm"],
     "table": {"rows": [["時間", "附著的材質數（3 分以上）"],
                        ["3 sec", key(adhesion("3 sec"), 17)], ["60 sec", key(adhesion("60 sec"), 17)]],
               "col_widths": [3.4, 7.61], "font_size": 12, "header_height": "0.7cm", "row_height": "0.95cm",
               "vrules": [1]}},
]})

# ---- Continuous Printing（連續噴印）：每頁最多 8 個圖形、每個噴印條件最多 16 個（2 張）--------
def count_cell(test, number):
    """計數欄：兩欄都用列標題的樣式；紙本有標註的號碼用品牌色，標註寫在號碼下面。"""
    note = test["marks"].get(number) or test["before"].get(number)
    cell = {"text": [number, note] if note else number, "tone": "sub"}
    if number in test["marks"]:
        cell["color"] = "D7000F"
    return cell


def weight_row(test):
    """墨匣重量：紙本的三個數字（相減和紙本的消耗重量對不上時，先寫「待確認」）。"""
    if not test["weight"]:
        pending = {"text": PENDING, "tone": "muted"}
        return [pending, pending, pending]
    weight = test["weight"]
    return [weight["start"], weight["end"], key(weight["used"], 17)]


for test in CP_TESTS:
    picks = test["picks"]
    chunks = [picks[i:i + CP_PER_SLIDE] for i in range(0, len(picks), CP_PER_SLIDE)]
    for n, chunk in enumerate(chunks, start=1):
        half = (len(chunk) + 1) // 2
        rows = [["計數", "噴印", "計數", "噴印"]]
        for i in range(half):
            row = []
            for index in (i, i + half):
                if index < len(chunk):
                    number, page, strip = chunk[index]
                    # 沒被偵測到的圖形（和別的疊在一起）用千分座標切：strip 欄位放切圖的設定
                    ref = {"page": page, **strip} if isinstance(strip, dict) else \
                        {"page": page, "strip": strip, "part": "full"}
                    row += [count_cell(test, number), {**ref, "size": "count"}]
                else:
                    row += [None, None]
            rows.append(row)
        info = [["Ink name", INK], ["機型", test["model"]], ["Fire Parameter", FIRE[test["model"]]]]
        if test["cartridge"]:                                   # 紙本沒有寫的不寫
            info.append(["Cartridge", test["cartridge"]])
        if test.get("date"):
            info.append(["Testing Date", test["date"]])
        info.append(["Temperature", test["temp"]])
        if test["hum"]:
            info.append(["Humidity", test["hum"]])
        info += [["噴印速度", speed(test["rate"])], ["取樣的計數", f"{picks[0][0]}–{picks[-1][0]}"]]
        info_h = len(info) * 0.66 + 0.1          # 一列實際約 0.65 cm（字級 11、列高 0.62 cm）；紙本寫的項目多時跟著加高
        y = 3.9 + info_h + 0.25
        extras = [
            {"box": ["2.05cm", "3.9cm", "17.7cm", "13.8cm"],
             "table": {"rows": rows, "col_widths": [2.75, 6.1, 2.75, 6.1], "font_size": 13, "header_font_size": 11,
                       "header_height": "0.7cm", "row_height": "3.15cm", "first_col": False, "vrules": [2]}},
            {"box": [PANEL_X, "3.9cm", PANEL_W, f"{info_h:.2f}cm"],
             "table": {"rows": info, "header": 0, "variant": "info", "col_widths": [3.4, 7.61], "font_size": 11,
                       "row_height": "0.62cm", "align": ["left", "left"]}},
            {"box": [PANEL_X, f"{y:.2f}cm", PANEL_W, "2cm"],
             "table": {"rows": [["墨匣初始重量", "噴印結束後的重量", "消耗重量"], weight_row(test)],
                       "col_widths": [3.67, 3.67, 3.67], "font_size": 12, "header_font_size": 11,
                       "header_height": "0.7cm", "row_height": "0.95cm", "first_col": False, "vrules": [2]}},
        ]
        title = f"Continuous Printing｜{test['temp']}｜{speed(test['rate'])}"
        if len(chunks) > 1:                       # 一定要取的超過 8 個、用了第 2 張時才標 (1/2)、(2/2)
            title += f" ({n}/{len(chunks)})"
        # 標題寫噴印條件（之後會有不同溫度、不同速度）；機型寫在右側的資訊表
        slides.append({"type": "表格頁", "fields": {"標題": title}, "extras": extras})

slides.extend(sl_slides)             # Shelf Life 是最後一個測試項目
slides.extend(overviews)             # 測試總覽放在最後（結束頁之前）
slides.append({"type": "結束"})

spec = {
    "title": f"{INK} 墨水測試報告",
    "options": {
        "image_max_dpi": 400,
        "image_sizes": {"decap_front": ["3.9cm", "1.18cm"], "od_full": ["14.4cm", "1.35cm"],
                        "wf_full": ["7.1cm", "1.0cm"], "count": ["5.4cm", "2.7cm"]},
    },
    "slides": slides,
}
out.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
print("slides:", len(slides))
