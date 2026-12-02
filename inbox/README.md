# 待處理的掃描檔

把要處理的掃描檔（PDF、TIFF、JPG、PNG…）放在這個資料夾，然後執行：

```bash
anser-report new inbox/<檔名> --title "報告標題"
```

檔案若放在公司 NAS 的來源資料夾，不必複製到這裡，直接指定即可（見專案根目錄的 `README.md`）。
`anser-report probe … --thumbs` 產生的縮圖會放在 `inbox/_probe/`。

要讓機器人學習既有報告的做法時，把「測試表單」和「對應做好的簡報」也放在這裡：

```bash
anser-report new inbox/<表單> --title "對照：<案名>"
anser-report study inbox/<做好的簡報>.pptx -r <報告編號>
```

分析結果會放在 `inbox/_study/<簡報名稱>/`。

這個資料夾裡的檔案**不會進 git**（只有本說明檔會）。每份報告的檔案資訊會記錄來源檔的檔名、大小與
SHA-256；若需要把原檔一併封存到報告資料夾，請把 `anser.yaml` 的 `archive.sources` 設為 `true`。
