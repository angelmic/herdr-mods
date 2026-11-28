# 需要使用者決策時：寫決策檔

使用者的 Herdr 視窗有「待決策」面板，會列出每個專案 `.decisions/` 裡的決策檔，他在面板上按鈕決定。
遇到需要他決定、而且你可以先做別的事的情況，寫一個決策檔，不要只在對話裡問完就停住。

## 什麼時候寫

- 有多個可行方向，選哪個是他的判斷（範圍、取捨、花錢、對外發布、不可逆的操作）。
- 你做完一段工作，需要他核准才能進下一步（例如 commit 後要不要 push、要不要上傳報告）。

不用寫的情況：答案可以從程式碼、文件或合理預設得到；或同一題已有待決策檔。

**Herdr 裡的 Codex** 即使只剩需要批准的步驟，也要先建立待決策檔。等待期間，繼續做已獲授權、在各選項下都能進行的工作。例如拆票等待批准時可核對草稿，分配永久子票 ID 則須等到明確批准。只剩相依步驟時就等待。使用者要求詳細解釋時，原批准題維持待決。

**Claude Code** 完全卡住時使用 AskUserQuestion。AskUserQuestion 在 Herdr 裡會由 `ask-mirror` hook 自動同步到面板：選擇題照常在終端（和手機）跳出，
面板也列出同一題，他在哪一邊回答都會回到你的對話框，不必另外寫決策檔，也不要因此避開 AskUserQuestion。

## Codex 怎麼開卡

在 Herdr 裡提問前，先從專案目錄執行已安裝的工具，從 stdin 傳入 JSON。每道批准題或選擇題使用固定的
`key`，例如票號加方案版本。重試、重問或補充選項說明時沿用原本的 key。方案修訂後需要重新批准時，才用新 key。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" create <<'JSON'
{
  "key": "retry-policy-v1",
  "question": "Webhook 傳送失敗時要採用哪一種重試策略？",
  "options": ["指數退避（建議）", "固定每 30 秒重試"],
  "body": "建議採用指數退避，避免服務恢復時大量請求同時重送。固定間隔的重試時間比較好預估。\n\n[批准頁](https://example.com/retry-policy)"
}
JSON
```

`question` 保留原題，Markdown `body` 寫清楚背景、選項取捨、建議理由與批准頁連結。
只需核准或駁回時可省略 `options`。工具會印出卡片路徑，重試時會傳回同一張卡，已歸檔的也一樣。
讀回卡片確認目前狀態。告知使用者有待決事項時，附上工具印出的完整路徑。若 Stop hook 提醒漏卡，
用同一個工具補上剛才要問的原題。

提示 hook 會在專案的下一輪帶入屬於這個 session 的回覆。正在等待答案或需要重試時，在原 session 執行下列指令。
加上 `--wait 30` 可在這一輪最多等候 30 秒。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" receive --work
```

`kind: "details"` 表示使用者要求說明。解釋選項及回應備註後，用回覆裡的值執行
`decision-file-guard.py ack-details <path> <request>`，保留原卡待決，再請使用者回到原卡批准。

收到 `kind: "decision"` 時，重讀卡片並核對選項與備註。提示 hook 和
`receive --work` 都只讀取答覆。用回覆裡的 `path` 與 `work.key`，從原 Codex session 認領工作。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" claim-work "$card_path" "$work_key"
```

- `start` 表示這次呼叫取得開工權。若決定是 `rejected`，處理駁回原因，原提案仍不得執行。
- `claimed` 表示這個 session 已取得開工權，可能在執行途中中斷。先查作業的持久化結果。
  確認已成功就結案。查不到結果時，原處理程序可能仍在執行。
  只有作業能證明可安全續作，或能用作業本身的冪等機制與同一個作業鍵安全重試時，
  才繼續執行。作業支援自訂冪等鍵時可使用 `work.key`。結果不明又無法安全重試時，
  回報不確定之處並保留卡片。
- `archived` 表示卡片已結案。`blocked` 或指令失敗時先查明原因。
  若先前的代理可能已用舊流程處理過答覆，即使收到 `start`，也先核對作業結果再動手。

確認決定處理完畢後，用同一個鍵歸檔卡片。相同的最終答覆可以安全地重跑歸檔指令。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" complete-work "$card_path" "$work_key"
```

認領紀錄在重啟後仍然有效，重送通知也沿用同一個鍵。認領紀錄只證明開工權已發出，
實際是否產生效果，須以作業的持久化結果為準。未加 `--work` 的 `receive` 保留原回覆格式，供舊版讀取端使用。

## 手寫決策檔

在專案的 git 根目錄建立 `.decisions/<日期>-<簡短英文代號>.md`：

```markdown
---
title: 一句話講清楚要決定什麼
status: pending
requester: <你的 $HC_TERMINAL_ID，例如 t101>
created: 2026-11-23 14:30
options: ["A：做法一", "B：做法二"]
---
## 背景
為什麼現在需要決定，兩三句。

## 判斷資訊
每個選項的影響、成本、風險，以及你的建議和理由。
```

- `requester` 用 `echo $HC_TERMINAL_ID` 取得，面板靠它把結果送回給你。
- `options` 是寫在同一行的 JSON 陣列，每個選項會變成一顆按鈕；面板另外固定有「駁回」。
  只需要核准或駁回時，省略 `options`，面板會顯示「核准」和「駁回」。
- frontmatter 每個欄位一行，不要用多行值。
- 內文要讓他不回頭看對話也能決定：寫完整句子，附上必要的數字、檔案路徑、連結。
- 要他親自執行的指令放在 fenced code block（三個反引號）裡，面板會在每個區塊旁放「複製」按鈕，整塊複製。
  一個區塊只放一組要一起貼上的指令；說明文字寫在區塊外，區塊內不要放註解或提示符號（`$`）。
- 寫完後在對話裡用一句話說明你開了哪個決策，然後繼續做不依賴這個決策的工作。

## 收到結果之後

他決定後，面板會把檔案改成 `status: decided`，加上 `decision`、`note`、`decided_at`。
Claude Code 的手寫卡透過 `hc send` 通知，Codex 決策卡由提示 hook 或 `receive` 讀取。

- 以檔案內容為準：收到通知後重新讀決策檔，照 `decision` 和 `note` 執行。
  `decision` 是他按的選項文字，或 `approved`、`rejected`。
- 被駁回時（`decision: "rejected"`），`note` 是他寫的駁回原因。不要照原提案進行，依原因調整後續做法；
  調整後還需要他決定，就開一個新的決策檔。
- 沒收到通知也要檢查：每完成一段工作、或要動到這個決策相關的事之前，讀一次自己開的決策檔。
- Codex 卡片處理完後，用 `complete-work` 歸檔。手寫卡片移到 `.decisions/done/`。
  面板會移除已歸檔的卡片。
- 使用者在對話裡回答時視同已決定。Codex 卡片用 `decision-file-guard.py record` 記錄，
  傳入一個 JSON 引數，包含 `path`、`session_id`（原 `CODEX_THREAD_ID`）、`decision` 和
  `note`（註明「在對話中回覆」並保留補充內容）。接著用 `receive --work` 讀取並依上述流程認領。
  手寫卡片則將 `status` 改成 `decided`，補上 `decision`、`note`、`decided_at`，處理後歸檔。
  若回答只涵蓋一部分，就改寫待決檔，只留還沒決定的部分。
- 若仍待決的事項已經不需要使用者決定，將檔案移到 `.decisions/done/`。
