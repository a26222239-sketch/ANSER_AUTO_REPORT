# 紙本讀數檔 (readings.yaml) 的寫法

測試報告分成兩件事，分開做：

| | 誰做 | 放在哪裡 | 每份報告 |
|---|---|---|---|
| **讀紙本**：每一頁是哪種測試、表頭、OK／NG、讀值、分數、取樣的號碼 | Claude 看掃描頁 | `reports/<報告編號>/readings.yaml` | 都不同 |
| **做報告**：結論怎麼算、頁序、每一頁放什麼、表格樣式、核對 | 程式 `anser_report/compose.py` | `anser-report compose` → `spec.json` | 同一個測試類型都相同 |

同一份讀數檔、同一版邏輯（測試類型的 `logic`），永遠得到同一份 `spec.json`。**`spec.json` 不手改**——
要改內容就改 `readings.yaml`，要改排法或算法就改 `compose.py`（使用者確認後），再 `anser-report compose`。

**測試類型**（`test_type`）決定這份報告做哪些測試項目、用什麼判斷標準、報告放什麼：溶劑半吋墨匣測試、溶劑一吋墨匣測試、
水性半吋墨匣測試、水性一吋墨匣測試（定義與差異見 `docs/testtypes.md`，`anser-report types`）。**沒有預設值**——
使用者沒有說是哪一種墨匣的測試時先問。

```
anser-report types           # 有哪些測試類型；types --set <類型> 指定這份報告的類型（或 new … --type <類型>）
anser-report flow            # 現在做到哪一步、下一步是什麼
anser-report classify        # 判定每一頁的測試項目（條件表：docs/classify.md）
anser-report compose         # readings.yaml → spec.json（並印出結論數值）
anser-report build
anser-report flow --reviewed # 看過切圖總覽與每一張預覽之後
anser-report finalize
```

## 原則

- **只寫紙本上有的東西**，不寫排版、不寫結論。結論（Decap Time、OD 最高值、最高頻率、附著的材質數、
  重量的平均與最低、Shelf life 幾個月…）都由 compose 算。
- **紙本上的數字一律加引號**：讀值 `"0.90"`、重量 `"110.14"`、日期 `"2025.11.26"`、計數號碼 `"00020174"`、
  文件編號 `"01180506"`。YAML 會把沒加引號的 `0.90` 變成 `0.9`、`00020174` 變成別的數字——沒加引號會被擋下來。
- 紙本沒有寫的欄位就不寫（不要補）。讀的時候的判斷與依據寫成 YAML 註解（`#`），留在檔案裡。
- 完整的例子：`reports/20261209-001_OD與Decap測試/readings.yaml`。

## 最上層

```yaml
schema: anser-report/readings@1
test_type: 溶劑半吋墨匣測試      # 測試類型（必填）：要和這份報告指定的類型一致
ink: Sigma plus                 # Ink name（封面、結論表的表頭）
cartridge: 305SLV1              # 沒寫就省略
ink_batch: "2025.11.24"
technician: Benson
models:                         # 機型與紙本上的噴印參數——照紙本分，不要自己合併
  # 噴印參數每一份報告都不一樣（使用者 2026-12-11）：照這一份報告的紙本寫，不要沿用別份報告的數字（下面只是例子）
  X1: "8.47 V／1.9 μs"
  U2 ProS: "12.0 . 84 . 0.15 . 4"     # U2 系列照紙本寫，compose 會轉成「12, 0, 84, 0, 15, 4」
  U2 Smart: "10.0 . 84 . 0.15 . 4"    # 紙本簡寫「U2 S」
pages:                          # 每一頁是哪種測試（確認過的分類）
  1: od
  2-9: decap                    # 補充噴印的頁寫它補充的那張表單的項目
  10-11: wf
  12: substrate
  13-128: cp
  129-148: shelf_life
unused:                         # 有分類、但沒有放進報告的頁：一定要寫原因
  42-45: 少掃了兩張取樣紙，改用補掃的第 123–128 頁
overrides:                      # 目視確認的分類和工具的判定不同時：寫下確認的依據
  7: 標題被手寫字蓋住，放大確認是 Decap Time
expect:                         # 人工核對過的結論數值：compose 算出來不一樣就停下來
  Decap Time｜高溫｜X1: "30 MIN"
```

`pages` 可以寫的值：`od`、`decap`、`wf`、`substrate`、`cp`、`shelf_life`、`skip`（不放進報告，要在 `unused` 寫原因）。

核對（任何一項不成立，`compose` 就停下來）：

- 掃描檔的**每一頁**都要有分類；
- 每個測試項目用到的頁，都要分在同一個項目；分到某個項目的頁都要用到，沒用到的列在 `unused`；
- 工具（`classify`）有把握的判定要和這裡一致——工具判不出來（?）的頁照寫，交付時向使用者說明；
  確定是工具判錯時在 `overrides` 寫依據；
- `expect` 的名稱是 `compose` 印出來的結論數值名稱。邏輯或讀數改了以後，數值跟著變的話會被擋下來：
  **確認哪一邊才對，不要直接改 `expect`**。

## 各測試項目

沒有做的測試整段省略——報告裡就不會有那幾頁，結論表也不會有那幾列。

### `od`（Resolution／Optical Density）

```yaml
od:
  page: 1
  doc: "01180506"               # 文件編號
  model: U2 ProS
  date: "2025.11.26"
  temp: 20.5°C
  hum: 62%
  rows:                         # [Test Conditions, 1st／Recovery, 第幾條噴印, [C, M, Y, K]]；沒有填的列不寫
    - ["600 x 400 (Double)", 1st, 1, ["0.92", "0.90", "0.90", "0.91"]]
    - ["600 x 400 (Double)", Recovery, 2, ["0.94", "0.92", "0.93", "0.93"]]
```

括號前的文字相同的列算同一種解析度（300 x 400 的 Single left／right 合併成一個值）。

### `decap`（Decap Time）

```yaml
decap:
  doc: "01180505"
  conditions:                   # 一個溫度一組；label 依紙本記載的溫度寫 高溫／室溫／低溫
    - label: 高溫
      temp: 35°C
      hum: 50%
      date: "2025.11.28"
      tests:                    # result＝BASELINE、1、5、10、15、20、30、60、120 MIN 圈選的 OK／NG
        X1: {page: 2, result: [OK, OK, OK, OK, OK, OK, OK, NG, NG]}
        U2 ProS: {page: 4, result: [OK, NG, OK, OK, OK, OK, NG, NG, NG]}
      extra:                    # 沒有標 re 的補充噴印（標 re 的不寫）；verdict＝直線判定
        - {model: X1, label: 120 min, page: 3, strip: 1, verdict: NG}
```

直線判定分不出來（?）的補充噴印不要寫——先請使用者判定。

### `wf`（Working Frequency）

```yaml
wf:
  freqs: [3K, 4K, 5K, 6K, 7K, 8K, 9K, 10K, 11K, 12K]      # 第 1 條噴印＝第 1 個頻率
                                # 照紙本每一條左邊手寫的 K 數寫；紙本沒有寫時數噴印圖形，10 個就代表 3K–12K（使用者 2026-12-11）
  tests:
    - model: U2 Smart
      page: 11
      grades: [AAAA, AAAA, AAAA, AABB, AABB, AABB, AABB, AABC, AABC, AABC]   # 一個頻率四個等級，照紙本
```

一張紙本寫一組（`tests` 的一項）；依收到紙本的順序寫。紙本有寫才寫的欄位，與比較少見的情況：

```yaml
    - model: X1
      page: 25
      date: "2025.06.27"        # 這一張寫的日期
      cartridge: IUT308ANSV2    # 這一張寫的卡匣型號
      fire: "8.47 V／1.9 μs"    # 這一張自己寫的噴印參數，和 models 的不一樣時才寫
      grades: ["----", "----", "----", AAAA, "---B", "---B", AAAB]     # 「-」＝紙本上這個等級沒有寫
    - model: X1
      page: 28
      print: 一吋               # 一吋速度噴印（一吋的類型加測的圖形：QR code＋實心區塊＋一維碼，沒有 ABC）
      freqs: [5K, 6K, 7K, 8K, 9K, 10K, 11K, 12K]      # 這一張測的頻率和 wf.freqs 不一樣時才寫
      grades: ["-", "-", "-", "-", "-", "-", "-", A]  # 一吋速度噴印一個頻率只有一個等級（QR code＋一維碼）
```

- **等級只照紙本寫**：紙本沒有寫等級的頻率寫「-」（四個都沒寫＝`"----"`；要加引號），報告上是「—」，不要自己看圖補等級。
  有些紙本把等級分兩邊寫——左邊三個字母（ABC｜2 行 ABC｜4 行 ABC）、右邊一個字母（QR code＋一維碼）：照順序合成四個。
- **Working Frequency＝判定用的等級（QR code＋一維碼）達 B 以上的最高頻率**；沒有寫等級的頻率不算達標也不算沒達標。
  `compose` 會停下來的情況：判定用的等級一個都沒寫；達標的最高頻率上面還有沒寫等級的頻率；低的頻率沒達標、高的又達標。
- **同一個機型、同一種圖形有好幾張紙本**（第一個一吋案例的 X1 有兩張，日期不同）：都寫進來，報告上依順序編號「#1、#2」，
  結論表一個機型只寫一個值——各張的結果不一樣時 `compose` 會停下來，先問使用者。
- **一吋速度噴印**（`print: 一吋`；使用者 2026-12-11：一吋卡匣測試的 Working Frequency 會加測一吋的速度噴印）：
  只有一吋的類型可以寫；報告上是「Working Frequency｜<機型>｜一吋速度噴印」一頁，結論表多一列。

### `substrate`（材質附著）

```yaml
substrate:
  page: 12
  doc: "01180507"
  model: U2 ProS
  date: "2025.12.9"
  temp: 20.4°C
  hum: 70%
  rows:                         # [材質, 3 sec 的分數, 60 sec 的分數]；沒有填的列不寫
    - [PVC board, 0, 5]
  paper_total: {3 sec: "4/30", 60 sec: "29/30"}           # 紙本右下角手寫的合計（compose 會自己數一次核對）
```

### `cp`（Continuous Printing）

```yaml
cp:
  tests:                        # 一個噴印條件一組，依收到紙本的順序
    - model: U2 Smart
      temp: 35°C
      hum: 50%                  # 紙本沒寫就省略（compose 依溫度補：25°C＝70%、35°C＝50%、15°C＝30%）
      rate: 1S3P                # 照紙本：1 秒 3 次（報告上寫成 3P/1s）
      pages: 13-27              # 這個條件的取樣紙
      cartridge: 305SLV1        # 沒寫就省略
      weight: {start: "110.14", end: "82.27", used: "27.87"}     # 還在等使用者確認時三個都寫 待確認
      picks:                    # anser-report pick 挑的、在 pick.png 上目視核對過的：[號碼, 頁, 第幾個圖形]
        - ["00000038", 27, 6]
        - ["00000063", 81, {box: [152.5, 327.5, 223.2, 392], snap: false, flip: true}]   # 沒被框到的：千分座標
      marks: {"00055238": 擦拭}        # 紙本寫在號碼旁邊的標註
      before: {"00055205": 擦拭前}     # 標註的前一個
      short: true               # 可取的圖不到 8 個（只取到可取的數量）時才寫
```

紙本有寫才寫的欄位（沒寫就省略，報告上也不列）：

```yaml
      fire: "28.0 97 0 1…"      # 這一組自己寫的噴印參數，和 models 的不一樣時才寫；被紙邊切掉讀不完整的，結尾寫「…」
                                # 這一組的紙本沒有寫（或沒掃到）參數：寫 fire: "—"，報告上也寫「—」
      date: "2025.07.14"
      weight: {start: "130.84", end: "85.66", used: "45.18", unit: g}   # 紙本的重量有寫單位：各組要一致
      marks: {"00006588": 沒墨}       # 沒墨＝墨水用完的最後一筆：一定是最後一個取樣，沒有「前一個」，也不算擦拭
```

- **「沒墨」**（使用者 2026-12-11：沒墨就是噴完了，墨水到了盡頭）：標在最後一個取樣上，一組只有一個。
  `抽墨`、`擦拭` 照舊：有標註的號碼與它前面的一個（`before`）都要取。
  **抽墨跟擦拭分開計算**（使用者 2026-12-11）：結論的「擦拭次數」只算 `擦拭`；有 `抽墨` 的標註時，結論另外加一列「抽墨次數（合計）」。
- 紙本寫的製造日期（MFG）、「側一秒三次」的「側」（側向噴印：噴頭平行桌面噴印）**不用寫進報告**（使用者 2026-12-11）：
  讀數檔沒有這兩個欄位，要記就寫成註解。
- **同一個機型、同一個噴印條件做了好幾組**（例：同樣是 35°C／50%｜3P/1s 的三隻墨匣）：照收到紙本的順序寫成幾組，
  報告上自動編號「#1、#2、#3」（標題、結論的最低噴印重量、測試總覽）。這個編號是提案，使用者還沒有確認。
- **一吋的類型（大字的連續噴印）**：寫法完全一樣，只有數目不同——一頁 6 個、最多 12 個（半吋是 8 個、16 個）；
  `picks` 的圖形是 `strips` 找到的大字圖形（工具已翻正；總覽圖上還是鏡像的才在圖形的規格加 `mirror: true`，
  例：`["00006019", 16, {strip: 2, mirror: true}]`）。

### `shelf_life`（老化卡匣的 Decap）

```yaml
shelf_life:
  base: 室溫                    # 和原有 Decap 的哪個溫度比
  ages: [4m, 6m, 7m, 9m, 12m]
  carts: [shelf life 1, shelf life 2]
  tests:                        # [老化時間, 機型, 第幾隻卡匣, 頁, Testing Date, Temperature, Humidity, 9 個 OK／NG]
    - [4m, X1, 1, 129, "2025.12.2", 21.2°C, 70%, [OK, OK, OK, OK, OK, OK, OK, OK, OK]]
  strips: {142: [1, 2, 3, 5, 6, 7, 8, 9, 10]}     # 某一頁多了補充噴印時：各 Testing Time 用第幾條
  extra: {142: [[5 MIN 右側, 4, OK]]}             # 補充噴印：[位置, 第幾條, 直線判定]
```

## 遇到新的情況

`compose` 只會排它看過的情況。遇到下面這些會停下來，訊息寫著「先問使用者」或「先向使用者提案版面」：
沒看過的機型數目或組合、Shelf life 沒有對應的 Decap 室溫、中間頻率不達標而更高的頻率又達標、
重量相減對不上、兩個條件的最低重量一樣、必取的取樣超過 16 個……。
**不要為了讓它通過去改讀數或手改 `spec.json`**：向使用者說明，確認後把新的規則寫進 `compose.py`
（並把這個測試類型的 `logic` 改成新的版本、補上測試），再寫進 `format.yaml` 的 `rules`。

**各測試類型能寫的項目不同**：`pages` 的分類與各項目的區段只能用這個類型有的項目
（水性沒有 `substrate`；乾燥時間 `dry` 只有水性有）。標著「待確認」的項目還沒有讀數的寫法——
乾燥時間（`dry`）一寫就會停下來：
先看紙本、向使用者確認怎麼判讀與呈現，再補上定義（做法見 `docs/testtypes.md` 的「新增或修改一個類型」）。

新的測試項目（`classify` 標「?」、不是已知的六種）也一樣：先請使用者說明怎麼判讀與呈現，
再在 `classify.TESTS` 加條件、在 `readings.py`／`compose.py` 加這個項目。
