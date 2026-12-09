# 報告規格 (spec.json) 的寫法

報告規格描述「每張投影片用哪個版面、每個位置放什麼」。`anser-report build` 會依它
**自動切圖**並套用母片產生 PPTX。檔案放在 `reports/<報告編號>/spec.json`（也可用 YAML）。

## 最小範例

以目前的報告格式「ANSER公司範本」為例（類型與欄位名稱以 `anser-report template show` 為準）：

```json
{
  "title": "○○驗證報告",
  "slides": [
    {"type": "封面", "fields": {"標題": "○○驗證報告", "副標題": "Presenter: 姓名   ∣  2026/12/01"}},
    {"type": "單圖文", "fields": {
      "標題": "測試樣張",
      "圖片": {"page": 1, "region": "F1"},
      "內文": ["第一點說明", "第二點說明"]}},
    {"type": "結束", "fields": {}}
  ]
}
```

## 最上層的鍵

| 鍵 | 說明 |
|---|---|
| `title` | 報告標題（寫入 PPTX 的文件屬性、檔案資訊與總索引） |
| `slides` | 投影片陣列（必填），依序產生 |
| `format` | 報告格式名稱（`templates/<名稱>/`）；省略時用 `anser.yaml` 的 `default_format`，只有一個格式時自動採用 |
| `template` | 直接指定母片檔路徑（不透過報告格式時使用） |
| `footer`、`date` | 頁尾文字、日期文字；有提供就會帶入版面上的頁尾／日期配置區 |
| `metadata` | 文件屬性：`author`、`subject`、`keywords`、`category`、`comments` |
| `options` | 只對這份報告生效的設定，鍵同 `anser.yaml` 的 `build`：`image_fit`、`image_max_dpi`、`text_fit`、`min_font_scale`、`remove_empty_placeholders`、`footers`、`source_notes`，以及表格與同類圖片尺寸用的 `image_sizes`、`table_style`、`table_look`、`stretch_limit`（見下方） |
| `keep_template_slides` | `true` 時保留母片檔內原有的投影片（預設移除） |

## 投影片的三種寫法

### 1. `type` ＋ `fields`（建議）

使用報告格式 `format.yaml` 定義的**投影片類型**與**欄位名稱**。可用的類型與欄位：`anser-report template show`。

```json
{"type": "多圖文", "fields": {"標題": "…", "內文": "…", "圖片": {"page": 2, "region": "F3"}, "圖片2": {"page": 2, "region": "F4"}}}
```

欄位名稱由報告格式決定（「ANSER公司範本」用中文：標題、內文、圖片、圖表、表格…）。

格式定義裡標為必填 (`required`) 的欄位沒有內容時會報錯；沒填的欄位會留空（空的版面配置區預設會移除）。

### 2. `layout` ＋ `placeholders`

直接指定母片的版面配置名稱（或版面目錄上的編號，如 `"L03"`），以及要填的版面配置區。配置區的鍵可以是：

- **idx**：`"0"`、`"1"`、`"13"`…（見 `templates/<格式>/CATALOG.md`）
- **名稱**：例如 `"Title 1"`、`"圖片版面配置區 2"`
- **別名**：`title`、`subtitle`、`body`、`content`、`picture`、`table`、`chart`；同類有多個時加序號：`content2`、`picture2`

```json
{"layout": "2_圖表 + 文字", "placeholders": {"title": "比較", "body": ["重點一", "重點二"], "chart": {"page": 1, "region": "F2"}}}
```

### 3. `clone` ＋ `replace`

複製母片檔內的第 N 張**範例頁**（連同上面的文字方塊、圖片、表格），再替換內容。適合格式是靠「範例頁上固定擺好的圖形」而不是版面配置區來定義的母片。`replace` 的鍵可以是：

- **`{{標記}}`**：把範例頁上所有出現這個標記的文字換掉；值若是圖片，則把「整段文字就是這個標記」的圖形換成圖片
- **圖形名稱**（PowerPoint「選取窗格」看得到的名稱）：依值的種類換成文字、圖片或填入表格；值為 `null` 則刪除該圖形

```json
{"clone": 2, "replace": {
  "{{標題}}": "UPS-03 檢查紀錄",
  "現場照片": {"page": 2, "region": "F1"},
  "檢查表": {"table": [["外觀檢查", "正常", ""], ["電池電壓", "11.6 V", "偏低"]], "start_row": 1}
}}
```

三種寫法都可以另外加：

- `"notes"`：備忘稿文字（圖片來源會自動附在備忘稿，除非關閉 `source_notes`）
- `"extras"`：放在任意位置的額外內容（見下方）

## 欄位值

### 文字

```json
"一段文字"
"第一段\n第二段"
["條列一", "條列二", {"text": "子項目", "level": 1}]
{"text": "置中粗體", "align": "center", "bold": true, "font_size": 20, "color": "#C00000"}
```

- 字串裡的換行會拆成多個段落；陣列的每個元素是一個段落，可用 `level`（0–8）表示縮排層級。
- 可用的選項：`font_size`（pt）、`bold`、`italic`、`color`（`#RRGGBB`）、`align`（`left`／`center`／`right`／`justify`）、`fit`（`shrink`／`none`）。
- 沒有指定 `font_size` 時沿用母片的字級；文字放不下時自動縮小（下限由 `min_font_scale` 決定），仍放不下會出現警告——請精簡文字或拆成多頁。

### 圖片（自動切圖）

```json
{"page": 3, "region": "F2"}                      // 用候選區塊編號（標記圖上的 F1、T1、B5…）
{"page": 3, "region": "content"}                 // 整頁去掉頁邊空白；"page" 則是完整的一頁
{"page": 3, "box": [120, 340, 560, 780]}         // 自訂千分座標 [x0, y0, x1, y1]，會自動貼齊內容邊界
{"page": 2, "strip": 3, "part": "front"}         // 噴印條（噴嘴測試圖形）：第 2 頁第 3 條的「前段」
{"page": 10, "strip": 3, "part": "full"}         // 圖文噴印（Working Frequency 的圖形）：只有「整條」
{"image": "crops/自己準備的圖.png"}                // 既有的圖檔（相對於報告資料夾或專案根目錄）
```

#### 噴印條（噴嘴測試圖形）

`anser-report strips` 會找出每一頁的噴印條（由上到下編號 S1、S2…）並分成四段：
直線區 `lines` → 實心區塊 `solid` → 橫線區 `hatch` → 噴嘴編號格線 `grid`。`part` 決定截取的範圍：

| `part` | 範圍 | 用在 |
|---|---|---|
| `full`（預設） | 整條：直線區到噴嘴編號格線結束 | OD／Resolution |
| `front` | 前段：直線區＋實心區塊＋橫線區，**不含**噴嘴編號格線 | Decap |
| `lines`／`solid`／`hatch`／`grid` | 單獨一段 | 需要特寫時 |

- 同一份報告的噴印條會互相校正：起噴缺線的那一條，範圍照樣補足到應有的位置（看得出哪裡沒印出來），不會被切短。
- 歪掉的噴印條（另外貼上去的、進紙偏了的）會自動轉正再切。
- 先看 `work/strips/pNNN.png`（偵測結果）與 `anser-report strips --part front` 產生的總覽，確認編號與範圍再寫進規格。
- **直線判定**：`strips` 也會對每一條噴印印出「直線判定 OK／NG／?」，只在紙本沒有圈選 OK／NG 時使用
  （有紀錄的以紀錄為準）。規則是使用者定的：最左邊 10 條直線，從左數來第 1 條有缺失或斷線＝NG，10 條都完整＝OK；
  第 1 條完整、但第 2–10 條有缺失或斷線也算 NG（很少見）。「?」表示掃描圖上分不出來（第 1 條只是偏淡、沒有明顯斷開）。
  `anser-report strips --lines` 會輸出 `work/strips/lines_pNNN.png`（直線區放大圖），判定前一定要看；
  仍無法確定就請使用者判定，不要猜。判定結果也記在工作區狀態檔每一條噴印的 `check` 裡。

#### 圖文噴印（Working Frequency 的圖形）

文字、QR code、實心區塊、一維條碼排成一條的噴印樣張（大字 ABC → 2 行 ABC → 4 行 ABC → QR code → 實心區塊 → 條碼），
`anser-report strips` 會標成「圖文噴印」，和噴嘴測試圖形一起由上到下編號。它沒有直線區／橫線區／噴嘴編號格線：

- **只有 `"part": "full"`（整條）**——從最左邊的字到條碼結束；寫 `front` 等其他範圍會報錯。
- 範圍**不含旁邊的手寫字**（左邊的頻率、右邊的等級）：藍筆、紅筆靠顏色排除；黑筆寫的字若黏到圖形上，
  改用同頁其他條的左右端位置，並在 `strips` 的輸出留下備註。
- 開頭沒印出來的那一條，範圍照同頁其他條補足（沒印出來的地方留白）；歪的會自動轉正。
- 沒有直線判定。等級（A／B／C）是紙本上手寫的，照紙本填，不由工具判定。
- 不同機型的圖形長短略有不同：和噴嘴測試圖形一樣，用 `image_sizes` 指定同一個尺寸就會調成一樣大。

圖片可加的選項：

| 選項 | 說明 |
|---|---|
| `fit` | `contain`（預設，完整顯示、不裁切）／`cover`（填滿配置區、裁掉多餘部分）／`stretch`（拉伸） |
| `align` | `contain` 時在配置區內的對齊：`center`（預設）、`left`、`right`、`top`、`bottom`，可組合如 `top-left` |
| `snap` | 自訂座標是否貼齊內容邊界（預設 `true`）；設 `false` 則完全依座標裁切 |
| `pad` | 貼齊後的留白（佔頁面長邊的比例，預設 0.004） |
| `enhance` | `auto`（預設：紙張接近白色時把底色拉白，照片與色紙不處理）／`whiten`（一律拉白）／`none`（保留掃描原貌） |
| `name` | 切圖的檔名（不含副檔名）；省略時自動命名 |

**千分座標**：把頁面寬、高各分成 0–1000，與解析度無關；標記圖與放大圖四周的尺規就是千分座標。

### 表格

```json
{"table": [["項目", "結果"], ["外觀", "正常"], ["電壓", "218 V"]]}
{"table": {"rows": [["項目", "結果"], ["外觀", "正常"]], "col_widths": [2, 1], "font_size": 14}}
```

表格用**重新設計的樣式**畫（不是母片內建的表格樣式；母片的背景不動）：深色表頭＋表頭下方一條紅線、
內文白底、列與列之間淺灰細線、預設不畫直線、第一欄是淺灰底粗體的「列標題」。
產生的是原生的 PowerPoint 表格，文字可以直接在簡報裡改。

| 選項 | 說明 |
|---|---|
| `rows` | 二維陣列。每一格可以是文字、`null`（空白）、`["第一行", "第二行"]`、帶選項的物件，或一張圖 |
| `header` | 表頭有幾列（預設 `1`；`0` 或 `false`＝沒有表頭） |
| `col_widths` | 全是數字＝比例（分滿 `box` 的寬）；帶單位的字串（`"3cm"`）＝絕對寬度 |
| `row_height`、`header_height` | 內文列、表頭列的最小高度。文字換行或圖片比較高時會自動加高 |
| `font_size`、`header_font_size` | 字級（pt），預設 12 |
| `align` | 各欄的對齊：`"left"` 或 `["center", "left", …]`（預設置中） |
| `first_col` | 第一欄是否當作列標題（預設 `true`） |
| `variant` | `"info"`＝「欄位名稱｜內容」的資料表（第一欄是灰底的標籤），通常搭配 `"header": 0` |
| `tones` | 依文字自動標色：`{"OK": "ok", "NG": "ng"}` |
| `vrules` | 要畫直線的欄界：`true`＝全部，`[1, 3]`＝第 1、3 欄的左邊 |
| `hrules` | 要畫分組橫線（比一般列線深）的列界：`[4]`＝第 4 列的上緣（從 0 數起，表頭列也算） |
| `fill_height` | `true` 時把內文列平均撐滿 `box` 的高度 |
| `table_align` | 表格比 `box` 窄時的位置：`left`（預設）／`center`／`right` |
| `image_size`、`image_fit` | 這張表格裡圖片的預設尺寸與縮放方式（見下方） |
| `style` | `"designed"`（預設）或 `"template"`（改用母片內建的表格樣式，此時只支援純文字） |

**儲存格的寫法**

```json
"OK"                                              // 文字
{"text": "高溫 35°C", "rowspan": 2}               // 往下合併兩列
{"text": "X1（8.47 V／1.9 μs）", "colspan": 2}     // 往右合併兩欄
{"text": "NG", "tone": "ng"}                      // 狀態標色
{"text": "備註", "bold": true, "color": "#D7000F", "fill": "#FFF2CC", "align": "left", "font_size": 10}
{"page": 2, "strip": 3, "part": "front", "size": "decap_front"}   // 圖片（切圖的寫法都可以用）
```

- 合併儲存格的寫法和 HTML 表格一樣：**被上方或左方的合併儲存格蓋住的位置不用寫**。
- 往下合併（`rowspan`）的儲存格，內容要放得進它的**最後一列**——放不下時那一列會自動加高
  （LibreOffice 排版時就是這樣算的，列高先照這個規則定好，圖片才不會對不上列）。
  多行的文字不要放在跨列的表頭格裡；改放在下層表頭。
- `tone`：`ok`（綠）、`ng`（紅）、`warn`（黃）、`muted`（灰字）、`accent`（品牌紅字）、`sub`（灰底粗體，小計列用）、
  `key`（結論數值：粗體加顏色，例如 Decap Time；通常再加 `"font_size"` 放大）。

**儲存格裡的圖片與「同類圖片一樣大」**

在 `options.image_sizes` 幫每一類圖片取名字、定尺寸，儲存格用 `"size": "名稱"` 引用：

```json
"options": {"image_sizes": {"decap_front": ["3.9cm", "1.18cm"], "od_full": ["14.4cm", "1.35cm"]}}
```

- 指定了 `size` 的圖片會**直接調整成那個尺寸**（`fit` 預設 `stretch`），所以原本長短不一的同類噴印會一樣大。
  和原圖的長寬比差太多（超過 `stretch_limit`，預設 1.6 倍）時會出現警告。要保持比例就加 `"fit": "contain"`。
- 沒有指定 `size` 的圖片會等比例放進儲存格（四周留 `image_padding`）。
- 圖片比儲存格大時會出現警告：加寬該欄或加高 `row_height`。

**調整樣式**：報告格式的 `defaults.table_style`（或單份報告的 `options.table_style`）可以覆寫任何一項，例如
`{"header": {"fill": "1F4E79"}, "header_rule": {"color": "FFC000", "width": 3}, "font_size": 11}`。
可覆寫的鍵見 `anser_report/tables.py` 的 `DEFAULT_STYLE`。

**其他**

- 用在 `clone` 的既有表格時：`start_row` 指定從第幾列開始填（`1` 表示保留原有的表頭列）；列數不足會自動增加，過多會刪除（`"resize": false` 可關閉）。這種寫法沿用範例頁上原有的表格樣式。
- 想要「原樣呈現掃描檔上的表格」就用切圖（`{"page": N, "region": "T1"}`）；想要「可編輯、整理過的表格」才用 `table`。
- 文字在欄寬內放不下、會從單字中間拆行時，`build` 會提醒加寬該欄或縮小字級。

## `extras`：任意位置的內容

```json
"extras": [
  {"image": {"page": 1, "box": [95, 850, 410, 905]}, "box": {"left": "8%", "top": "30%", "width": "40%", "height": "30%"}},
  {"text": "檢查人員簽名", "box": ["8%", "62%", "40%", "8%"], "align": "center", "font_size": 16},
  {"table": [["a", "b"]], "box": ["50%", "30%", "40%", "20%"]}
]
```

`box` 是 `{left, top, width, height}` 或 `[left, top, width, height]`；長度可用 `cm`、`mm`、`in`、`pt`、`%`（相對投影片寬／高）或 EMU 整數。

## 錯誤與警告

- 規格有誤時（版面不存在、欄位名稱打錯、找不到區塊編號、圖檔不存在…），`build` 會**一次列出所有問題**並且不輸出檔案；訊息會附上可用的選項。
- 警告（例如文字可能溢出）不會中止，但交付前應處理。
- `build` 可重複執行；修改 spec.json 後重跑即可。`finalize` 會清掉沒有用在任何投影片上的切圖。
