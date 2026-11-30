# 待處理的掃描檔

把要處理的掃描檔（PDF、TIFF、JPG、PNG…）放在這個資料夾，然後執行：

```bash
anser-report new inbox/<檔名> --title "報告標題"
```

檔案若放在公司 NAS 的來源資料夾，不必複製到這裡，直接指定即可（見專案根目錄的 `README.md`）。
`anser-report probe … --thumbs` 產生的縮圖會放在 `inbox/_probe/`。

這個資料夾裡的檔案**不會進 git**（只有本說明檔會）。每份報告的檔案資訊會記錄來源檔的檔名、大小與
SHA-256；若需要把原檔一併封存到報告資料夾，請把 `anser.yaml` 的 `archive.sources` 設為 `true`。
