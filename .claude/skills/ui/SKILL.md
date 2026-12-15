---
name: ui
description: 打開 ANSER 報告工作單的互動介面（控制畫面）。使用者輸入 /ui，或說「打開介面」「開控制畫面」「開工作單」時使用。
---

# 打開互動介面（ANSER 報告工作單）

使用者要看互動介面（控制畫面）。只做下面這幾件事：

1. 讀專案根目錄 `anser.yaml` 的 `interface.url`（`anser-report doctor` 也會印出來）。
2. 用 `Artifact` 工具把它打開給使用者看：`action: "open"`、`url: <interface.url>`。
   只開啟——不修改、不重新發佈頁面。
3. 用繁體中文回一兩句：介面已經打開；附上網址（畫面沒有跳出來時可以自己點）；
   提醒在介面送出工作單後按「通知機器人開始製作」，或回到對話說「處理工作單 R……」。
4. 順手用 `ArtifactData` 的 `query` 看一下 `requests` 裡有沒有 `status` 是 `submitted` 或 `question` 的工作單
   （`where: [["status", "in", ["submitted", "question"]]]`）：有的話告訴使用者有幾張、編號是什麼，問要不要現在處理；
   沒有就不用提。**不要自己開始處理**——等使用者說。

`interface.url` 是空的（介面還沒有發佈）、或 `Artifact` 工具打不開時：照 `docs/interface.md`「修改或重新發佈介面」說明狀況，
不要另外發佈一個新的頁面（網址換了，舊的工作單與報告清單就不在那裡了）——先問使用者。

處理工作單的做法在 `CLAUDE.md`「互動介面的工作單」與 `docs/interface.md`。
