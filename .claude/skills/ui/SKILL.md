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
   提醒在介面送出工作單後，在自己的工作單上按「通知我的機器人開始製作」，或回到對話說「處理工作單 R……」。
4. 順手用 `ArtifactData` 的 `query` 看一下 `requests` 裡有沒有 `status` 是 `submitted`、`question` 或 `answered` 的工作單
   （`where: [["status", "in", ["submitted", "question", "answered"]]]`）；有的話用 `ArtifactData` 的 `profiles`
   （`ids`＝各張的 `by`）查送件人的名字，告訴對話裡的人有哪幾張、各是誰送的，問要不要處理他自己的；沒有就不用提。
   **不要自己開始處理**——等對話裡的人說；**別人送的工作單不做**，除非對話裡的人明說要代為處理
   （同事各自用自己的機器人拿報告；見 `docs/interface.md`「讓同事也能用」）。

`interface.url` 是空的（介面還沒有發佈）、或 `Artifact` 工具打不開時：照 `docs/interface.md`「修改或重新發佈介面」說明狀況，
不要另外發佈一個新的頁面（網址換了，舊的工作單與報告清單就不在那裡了）——先問使用者。

處理工作單的做法在 `CLAUDE.md`「互動介面的工作單」與 `docs/interface.md`。
