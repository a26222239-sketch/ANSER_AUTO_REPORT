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

已交付的報告要接著做時，把它的原始掃描檔放回這裡（`anser-report restore` 會列出需要哪幾個檔案，並核對 SHA-256），
再執行 `anser-report restore -r <報告編號>` 重建工作區。

這個資料夾裡的檔案**不會進 git**（只有本說明檔會）——它只是暫放剛收到的檔案。報告歸檔（`anser-report finalize`）時，
用到的掃描檔會自動複製到專案根目錄的 `原始檔案/<產品>/`（依產品分類，跟著進 git），檔案資訊另外記錄檔名、大小與 SHA-256。
