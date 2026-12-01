# ANSER 自動報告機器人 — 作業守則

這個 repo 就是「機器人」。`anser_report/` 是它的手（讀掃描檔、切圖、套母片、寫檔案資訊），
**你（Claude）是它的眼睛與大腦**：閱讀掃描頁、決定每張投影片放什麼、檢查成品。
使用者不需要懂程式——他們上傳掃描檔，拿回固定格式的投影片報告，並期待 git 裡留下檔案資訊。
一律以**繁體中文**與使用者溝通。

## 每次開工

```bash
pip install -q -e .      # 找不到 anser-report 指令時才需要
anser-report doctor      # 套件、LibreOffice、中文字型、已匯入的報告格式
```

`anser-report template list` 沒有任何格式時，表示還沒收到母片：請使用者提供，不要自行設計版面。

## 目前的報告格式：ANSER公司範本

- 母片是使用者提供的 ANSER 公司簡報範本（`templates/ANSER公司範本/template.pptx`，16:9）。
  使用者的指示：**報告每一頁都以這份範本為背景**——不更動範本的配色、標誌、右側直條、標語與頁碼。
- 可用的頁面類型（`anser-report template show`）：封面、目錄、章節標題1–3、單圖文、多圖文、多格圖表、
  圖表文字、文字頁、表格頁、強調重點頁1–2、結束。欄位名稱是中文（標題、內文、圖片…）。
  選版面前先看 `templates/ANSER公司範本/layouts/Lxx.png`。
- 頁尾標語與頁碼由範本決定，會自動帶入，不必在規格裡寫。
- **報告固定有哪些頁、順序、每種內容用哪個版面，使用者尚未說明**（待確認事項列在 `format.yaml` 末尾）。
  做第一份正式報告前先問清楚，確認後寫進 `format.yaml` 的 `rules`，不要自行假設。

## 來源資料夾（使用者的電腦與公司 NAS）

掃描檔不在雲端，而是在下列資料夾（記在 `anser.yaml` 的 `source_root`，依序尋找）：

1. `D:\備份資料\Eric\Coretech\Ink` —— 使用者的電腦 **TPE-D120** 的 D 槽
2. `\\ansernas03.anser-coding.com\ANSER\前瞻技術中心\Product_Verification_Dept\Ink_Application_Section\墨水驗證` —— 公司 NAS（需在公司網路內）

- **只有在能開啟它們的電腦上才讀得到**。`anser-report doctor` 會顯示這台電腦目前讀不讀得到。
  - 在雲端工作階段讀不到是正常的。先用 `list_computer_folders` 查能不能連到使用者的電腦：
    TPE-D120 的 Remote Control 清單裡有名為 `Eric` 的資料夾。使用者表示那就是 Ink 的上層資料夾
    （`D:\備份資料\Eric`）；清單只顯示名稱、不顯示完整路徑，連上後先確認 `Coretech\Ink` 確實在它底下。
    - 它列在**可用**清單：用 `request_computer_folder` 請求連線，核准後在那台電腦上執行指令。
    - 它列在**不可用**清單（2026-11-30、12-01 查詢時都是如此：該電腦沒有把它提供給雲端工作階段，原因不明；
      使用者已於 12-01 更新過那台電腦的 Claude 應用程式，狀態沒有改變）：
      把清單給的說明原樣轉告使用者，不要再只建議「更新後重試」，請他們改在那台電腦上開工作階段。
    - 每次都以當下查到的結果為準，不要沿用這裡記的舊狀態。
  - 在使用者的電腦上開工作階段時：先 `pip install -e .`，再 `anser-report doctor` 確認來源資料夾打勾。
  - **連不到就停下來說明，不要用假資料或猜測代替。**
- 檔案很大、很多，所以**先探查、再挑選、只讀需要的頁**：
  1. `anser-report probe`（列出來源資料夾；`--depth 3`、`--limit 200` 可看更深更多）
  2. `anser-report probe "子資料夾/檔名.pdf" --thumbs`（頁數、尺寸，並產生各頁縮圖總覽到 `inbox/_probe/`）
     —— 影像資料夾也可以 `--thumbs` 看縮圖
  3. `anser-report new "子資料夾/檔名.pdf" --pages 3-12 --title "…"`（相對路徑會自動到來源資料夾底下找）
  - PDF 一次超過 `ingest.max_pages`（預設 40 頁）會被擋下：用 `--pages` 指定範圍；確實需要全部才加 `--all-pages`。
  - 超大影像（高解析度掃描）讀入時會自動縮到 `ingest.max_long_side`；需要更高解析度時再調整該設定。
- **來源資料夾唯讀**：不在裡面新增、修改、搬移或刪除任何東西。工作檔與報告都寫在這個 repo 的 `reports/`。
  使用者明確要求把報告另存到某個資料夾時，才用 `anser-report finalize --copy-to "<資料夾>"`（或設定 `deliver.folder`）。
- 來源資料夾裡的原始檔不進 git；檔案資訊只記錄它的完整路徑、大小與 SHA-256。

## 收到「投影片母片」時（一次性）

1. `anser-report template import <母片檔> --name <格式名稱>`
2. 讀 `templates/<格式>/CATALOG.md`，並逐張檢視 `layouts/Lxx.png`（各版面的配置區位置）與 `samples/Sxx.png`（母片檔內的範例頁）。
3. 編輯 `templates/<格式>/format.yaml`（自動產生的只是初稿）：
   - `slide_types`：改成有意義的類型名稱與欄位名稱，標出必填欄位 (`required: true`)、圖片欄位 (`kind: image`)；
     格式若靠範例頁定義，改用 `clone` 的寫法並記在 `rules`。
   - `description`、`rules`：把使用者說明的固定格式寫下來（頁序、每頁放什麼、命名、用語）。**不確定就問使用者，不要猜。**
   - `defaults.footers`：頁碼／頁尾是否帶入（`auto`／`all`／`none`）。
4. 在 `anser.yaml` 設定 `default_format`，用一份掃描檔（或 `anser-report selftest` 的合成檔）試做一次，確認版面正確後提交。

## 收到「掃描檔」時（標準流程）

1. **讀入**：檔案在來源資料夾裡就直接指定（見上一節）；使用者上傳到對話的檔案則放到 `inbox/`，然後
   `anser-report new inbox/<檔案> --title "<報告標題>"`
2. **視覺辨識**（用 Read 工具看圖）
   - `work/overview.png`：先看全部頁面的方向與類型。方向不對：`anser-report rotate -p N --angle 90`。
   - `work/views/pNNN.png`（標記圖）：紅框 F＝圖片／圖表／印章／簽名，藍框 T＝表格，綠框 B＝文字區塊；四周尺規是**千分座標**。
   - 小字、表格數字、手寫、印章文字一定要放大再讀：
     `anser-report zoom -p N --region T1`、`anser-report zoom -p N --box x0,y0,x1,y1`、`anser-report tiles -p N`
   - PDF 若有文字層（`anser-report text -p N`），以文字層核對數字與專有名詞。
3. **規劃**：依 `format.yaml` 的 `slide_types` 與 `rules` 決定頁序與每頁內容，寫成 `reports/<報告編號>/spec.json`。
   寫法見 `docs/spec.md`；可用的類型與欄位：`anser-report template show`。
4. **產生並檢查**：`anser-report build`，然後**一定要看**：
   - `work/crops_sheet.png`：每張切圖是否完整？有沒有切斷文字或圖？有沒有帶到不相干的內容或殘留的格線？
   - `preview/sheet.jpg` 與 `work/preview/slide-NN.png`：版面對不對？文字有沒有溢出或太小？圖片清楚嗎？
   - 指令印出的警告全部處理掉。
   不對就改 `spec.json` 再 `build`，可反覆執行。
5. **歸檔與交付**：`anser-report finalize` → `git add reports/ && git commit && git push`
   → 用 SendUserFile 把 PPTX 傳給使用者，簡述各頁內容，並**明講任何不確定之處**。

## 切圖要領

- 優先用候選區塊編號：`{"page": 2, "region": "F3"}`。照片、圖表、表格、印章、簽名通常都已框好。
- 候選框不合適（要合併、要更大或更小、沒被框到）才用千分座標：`{"page": 2, "box": [x0, y0, x1, y1]}`。
  座標從標記圖或放大圖的尺規讀取即可，不必很準——系統會自動貼齊內容邊界：
  落在空白就往內縮、切到字或圖就往外擴、在表格裡就貼齊格線、切儲存格裡的印章或照片會自動去掉格線。
- 貼齊結果不如預期時：換一組座標，或加 `"snap": false` 完全依座標裁切。
- 表格要「原樣呈現」用切圖；要「可編輯、套母片樣式」才用 `{"table": [[…]]}` 重打內容（重打時逐格核對）。
- 掃描底色會自動拉白（照片、色紙除外）；要保留原貌加 `"enhance": "none"`。

## 準則

- **忠於原件**：只寫掃描檔上有的內容，不補充、不推測。數字、日期、姓名、編號逐字核對。
- **看不清楚就放大**；放大後仍無法確定的字，不要猜——在交付時告訴使用者是哪一頁的哪個位置。
- **固定格式**：版面、欄位、頁序以 `format.yaml` 為準，不自行增減或調整版面；格式沒有涵蓋的情況先問使用者。
- **每份報告都要有檔案資訊**：沒有執行 `finalize` 並提交，就不算完成。
- **隱私**：原始掃描檔預設不進 git（只記錄檔名與雜湊）。不要把掃描內容傳到外部服務。
- **不留測試資料**：合成的測試產物不要放進 `reports/`、`templates/`（`selftest` 會用暫存資料夾）。

## 指令速查

| 指令 | 用途 |
|---|---|
| `probe [路徑] [--thumbs] [--depth N]` | 探查來源資料夾或大檔案：清單、頁數、尺寸、縮圖（不讀入） |
| `new <檔…> --title T [--pages 1-10]` | 建立報告：讀入掃描檔、校正歪斜、偵測區塊、產生標記圖 |
| `add <檔…>` | 在目前的報告追加掃描檔 |
| `status`／`list` | 目前報告的頁面、區塊、切圖與進度／所有報告 |
| `view -p N [--text-labels] [--size 2200]` | 重畫標記圖（文字區塊也標編號、放大尺寸） |
| `zoom -p N --region F2`｜`--box …`／`tiles -p N` | 放大檢視／整頁分塊放大 |
| `rotate -p N --angle 90`／`deskew -p N`／`detect -p N` | 旋轉／重新校正歪斜／重新偵測區塊 |
| `crop -p N --region F1`｜`--box …` | 單獨切圖試看（build 會自動切，通常不必手動） |
| `template import`｜`list`｜`show` | 匯入母片／列出格式／顯示類型與欄位 |
| `build [--no-preview]` | 依 spec.json 切圖、產生 PPTX、輸出預覽 |
| `finalize [--commit] [--copy-to 資料夾]` | 寫入 manifest.json、更新 `reports/INDEX.md`（可另存一份 PPTX 到指定資料夾） |
| `doctor`／`selftest` | 檢查環境／用合成掃描檔跑完整流程 |

`-r <報告編號>` 可指定報告；省略時為最近使用的那一份。`-p` 接受 `1-3,5`。

## 修改程式時

- 架構：`probe`（探查）→ `ingest`（讀檔）→ `preprocess`（歪斜）→ `layout`（找區塊）→ `overlay`（標記圖）→ `crop`（切圖與貼齊）
  → `template`（母片解析）→ `builder`（套版）→ `render`（預覽）→ `manifest`（檔案資訊）；`cli` 串接全部。
- 程式要能在使用者的 Windows 電腦上跑：路徑一律用 `pathlib`、開 PDF 用 `imgio.open_pdf`、讀寫影像用 `imgio`
  （這樣網路磁碟與中文路徑才不會出錯），不要寫死 `/` 或 Linux 專用指令。
- 改完一定跑 `pytest`（約 1 分鐘）。測試用的模擬掃描頁在 `anser_report/samples.py`，附有各元素的真實位置。
- 版面分析或貼齊在真實掃描檔上表現不佳時：`anser-report detect -p N --debug` 會輸出各階段的遮罩到 `work/debug/`；
  修正後把該情境加進 `samples.py` 與測試，避免之後改壞。
- 預覽圖只代表 LibreOffice 的排版；母片指定的字型若本機沒有，會以替代字型顯示。
