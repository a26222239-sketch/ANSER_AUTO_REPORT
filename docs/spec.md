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
| `options` | 只對這份報告生效的設定，鍵同 `anser.yaml` 的 `build`：`image_fit`、`image_max_dpi`、`text_fit`、`min_font_scale`、`remove_empty_placeholders`、`footers`、`source_notes` |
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
{"image": "crops/自己準備的圖.png"}                // 既有的圖檔（相對於報告資料夾或專案根目錄）
```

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
{"table": {"rows": [["項目", "結果"], ["外觀", "正常"]], "header": true, "col_widths": [2, 1], "font_size": 14}}
```

- `header`（預設 `true`）：第一列套用表頭樣式。`col_widths`：各欄的相對寬度。
- 用在 `clone` 的既有表格時：`start_row` 指定從第幾列開始填（`1` 表示保留原有的表頭列）；列數不足會自動增加，過多會刪除（`"resize": false` 可關閉）。
- 想要「原樣呈現掃描檔上的表格」就用切圖（`{"page": N, "region": "T1"}`）；想要「可編輯、套用母片樣式的表格」才用 `table`。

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
