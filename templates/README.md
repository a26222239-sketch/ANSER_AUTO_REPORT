# 報告格式（投影片母片）

每一種報告格式一個資料夾，由 `anser-report template import <母片檔> --name <格式名稱>` 建立：

```
templates/<格式名稱>/
├── template.pptx     您提供的投影片母片（原檔，不會被修改）
├── format.yaml       格式定義：投影片類型、欄位、固定格式的規則（可手動調整）
├── catalog.json      自動產生：所有版面配置與版面配置區的位置、字級
├── CATALOG.md        自動產生：版面目錄
├── layouts/          自動產生：每個版面配置的預覽圖
└── samples/          自動產生：母片檔內既有投影片（範例頁）的預覽圖
```

- 支援 `.pptx`、`.potx`、`.ppsx`、`.pptm`、`.potm`；舊版 `.ppt`／`.pot` 與 `.odp` 會先自動轉檔。
- 重新匯入同名格式時，會更新母片與版面目錄，但**保留**已調整過的 `format.yaml`。
- 有多個格式時，在專案根目錄的 `anser.yaml` 用 `default_format` 指定預設格式。

## 目前的報告格式

| 格式 | 母片 | 說明 |
|---|---|---|
| `ANSER公司範本`（預設） | ANSER 公司簡報範本，16:9，14 個版面配置 | 每頁以範本為背景：右側 ANSER 直條與標語、右下角頁碼。可用的頁面類型與欄位見 `ANSER公司範本/format.yaml`，各版面的樣子見 `ANSER公司範本/layouts/` |
