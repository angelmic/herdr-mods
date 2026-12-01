# decisions

Herdr 的側邊面板，集中列出各個 agent session 等你決定的事。[English](README.md)

<img src="preview.png" alt="決策面板" width="346">

同時跑好幾個 agent session 時，它們要問你的事散落在各個對話裡，很容易不知道有哪些在等你。
裝了這個 mod 之後，需要你決定的 session 會在自己的專案裡寫一個小小的 markdown 檔，面板把所有待決策的檔案連同判斷資訊列出來。
你按下選擇，面板把結果寫回檔案並通知 session。

## 功能

- 列出每個有開 pane 的專案的 `.decisions/*.md`，依提出決策的 space 分組。
- 上方有一排小 tab，每個 space 一個並標出待決策數量，點了只看那個 space。
- session 提供幾個選項就有幾顆按鈕；沒提供選項就是「核准」。
- 駁回時先輸入原因，原因會一起送給 session，讓它知道後續怎麼處理。
- 每個程式碼區塊旁有「複製」按鈕，方便複製要你親自執行的指令。
- 有新決策時跳通知，Dock 圖示顯示待決策數量。
- 可以放大到整個 tab 區域閱讀，也可以收成只顯示數量的 44 px 窄條。

## 運作方式

```
session                         面板                           你
  │ 寫入 .decisions/<id>.md       │                              │
  │（status: pending）───────────▶│ 顯示卡片、跳通知 ────────────▶│
  │                               │◀──────────────── 按下選擇    │
  │                               │ 改寫 frontmatter             │
  │◀─── 收到回覆 ────────────────│（status: decided）           │
  │ 重新讀檔、執行，               │                              │
  │ 把檔案移到 .decisions/done/ ──▶ 卡片消失                      │
```

以檔案內容為準。Claude Code 手寫卡會通知終端，Codex 依 session ID 讀取回覆。

## 設定

1. 安裝 mod：在 repo 根目錄執行 `./sync install decisions`。
2. 把區塊加進版面，放在包含 tab 區塊的那一列（Herdr `main` 版面的 `work-body`）。
   內建版面是唯讀的，先用 `herdr-app do layout.clone '{"name":"main"}'` 複製一份。

   ```json
   { "id": "decisions", "type": "block", "content": { "mod": "decisions", "props": { "lang": "zh-TW" } }, "size": { "px": 340 }, "min": 44 }
   ```

3. 讓 agent 知道這個約定：把 [`agent-rule.zh-TW.md`](agent-rule.zh-TW.md) 複製到 agent 讀規則的位置。
   Claude Code 是專案裡的 `.claude/rules/decisions.md`，或對所有專案生效的 `~/.claude/rules/`。
   Codex 請把決策規則加入專案既有的 `AGENTS.md`。
4. 不想把待決策檔 commit 進去的話，在 `.gitignore` 加上 `.decisions/`。
5. Codex 請安裝下方的決策卡工具與 hooks。Claude Code 可選裝防呆 hook。

### Codex 純文字決策

Codex 請你批准或選方案前，先用工具開卡。卡片保留原題、選項按鈕與用來判斷的 Markdown 說明，
包括批准頁連結。同一個 session 用同一個 key 重試時會沿用原卡，保留已記錄的答案。

```sh
mkdir -p "${CODEX_HOME:-$HOME/.codex}/hooks"
cp decisions/hooks/decision-file-guard.py "${CODEX_HOME:-$HOME/.codex}/hooks/"
```

把下面的項目加進 `${CODEX_HOME:-$HOME/.codex}/hooks.json` 的 `hooks.Stop` 與
`hooks.UserPromptSubmit` 陣列。若尚未設定就建立所需的陣列，並保留原有的 hooks。

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py\" --codex",
            "timeout": 10
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py\" --codex-inbox",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

在 Codex 開啟 `/hooks` 並信任這兩個指令。遠端專案需要在遠端機器安裝工具與 hooks。
面板會在卡片所在機器使用該機器的 `CODEX_HOME`（預設為 `$HOME/.codex`）寫入回覆。
[Agent 規則](agent-rule.zh-TW.md) 有開卡範例。
開卡時會使用 Codex 設定的 `CODEX_THREAD_ID` 和 Herdr 設定的 `HC_TERMINAL_ID`。

最後一則回覆出現常見的中英文決策句型時，Stop hook 會找同一個 Codex session 的待決卡。
原終端可以用原題匹配。換終端後，回覆要引用卡片的確切路徑。找不到卡片時，hook 會提醒 Codex 補卡一次，
接著讓補寫後的回覆正常結束。

面板把選項、駁回原因或備註寫回卡片。Codex 的提示 hook 依 `session_id` 讀取自己的卡片。
同一個 session 換終端續作仍可收到原回覆。兩個 Codex session 即使在同一個 repo，先後用了同一個 Herdr
終端，也各自只會收到自己的回覆。

Codex 若正在等候工具讀取，可在同一輪收到回覆。原 session 閒置時，面板會透過 Codex 管理的 app-server
daemon 或下方的選用啟動器嘗試喚醒。兩條路徑都使用卡片所在機器的 Codex 0.172.0 app-server 佇列與
Python 的 `websockets` 套件（14 以上）。工具透過私有 Unix socket 核對完整 thread ID 和工作目錄。
舊卡片沒有記錄工作目錄時，工具會核對 thread 的目錄是否屬於卡片所在的 Git checkout。
佇列輸入只有固定的收件匣標記。面板等原 session 的提示 hook 讀到該筆回覆才確認送達。

面板會分別顯示回覆已儲存，以及原 session 是否已確認收到。確認通知失敗，或舊卡片從未嘗試通知時，
可以按「重送 Codex 通知」。等待確認時，面板會在重新整理後顯示晚到的收件結果。
若顯示「原 session 尚未載入」，請開啟或恢復原 session，再按「複製提示到 Codex 查收回覆」，將提示貼到卡片所列的原 session。
若顯示「尚未連到原 session」，決定已儲存。可直接在原 session 貼上查收提示領取。透過 Herdr 啟動或恢復該 session，可為後續通知建立連線。
回覆會保留到原 session 處理完。選「詳細解釋問題與選項」會要求說明，原批准仍待決。

主列表保留待決策、待補說明和通知需處理的卡片。紅色「待決策」標籤表示需要你回答。展開「已回答」可查看已送達、等待領取的回覆。面板讀到原 Codex session 的領取紀錄後，就從所有列表和計數移除該卡。原 session 保有工作紀錄，直到結案。

### Codex 原生提問

從 Herdr 終端使用選用的啟動器，需要 Codex CLI 0.172.0、Python 3.10 以上及 `websockets` 套件（14 以上）。
每台要使用的機器都要將工具放在純文字決策工具旁。

```sh
cp decisions/hooks/codex-structured.py "${CODEX_HOME:-$HOME/.codex}/hooks/"
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/codex-structured.py" launch
```

Codex TUI 的參數放在 `launch --` 後面，例如 `launch -- resume SESSION_ID`。
啟動器會自行啟動 app-server，因此會消耗 shell 包裝器加在最前面的 `--no-daemon` 參數。
啟動器也支援獨立 Codex session 的一般決策卡。舊卡片可在原 Git checkout 用完整 session ID 續作。
在 Codex 切到 Plan 模式即可使用 `request_user_input`。若要在 Default 模式開啟實驗性的原生提問，
請在 `--` 前加上 `--server-arg=--enable --server-arg=default_mode_request_user_input`。
啟動器透過私有 Unix socket，將原生 TUI 連到本次啟動的 Codex app-server。

面板與 TUI 的預設選項會送到同一份表單，以最先轉交給 Codex 的完整答覆為準。
表單有多張卡片時，面板會等每張都選好才送出。若送出前就失敗，可以重選最後一項。
送達未確認時，卡片會等原提問結清或 Codex 結束回合。
自由輸入與取消請回 TUI 操作。含有秘密欄位的表單留在 Codex，決策檔也不保存原生表單的自由輸入內容。
Desktop 使用的另一種 `request_user_input_async` 訊息格式不經過這個啟動器。

### Claude Code 的防呆 hook

約定就算已經在 agent 的 context 裡，它還是可能只在對話裡問、沒寫決策檔，這時面板上什麼都看不到。
[`hooks/decision-file-guard.py`](hooks/decision-file-guard.py) 是一個 Stop hook，專門擋這種情況：
回覆裡有請你決定的句型（「請你決定」「等你核准」、"your call"…），而這個終端在這一輪沒有寫 pending 的決策檔時，
它會把 agent 擋回去一次，要它補寫決策檔，或說明其實不需要決定。

```sh
mkdir -p ~/.claude/hooks
cp decisions/hooks/decision-file-guard.py ~/.claude/hooks/
```

再把它加進 `~/.claude/settings.json` 的 `Stop` hooks：

```json
{ "matcher": "", "hooks": [{ "type": "command", "command": "python3 ~/.claude/hooks/decision-file-guard.py", "timeout": 10 }] }
```

- 同一則回覆最多擋一次，session 不會卡住。
- 回覆是在指向面板上已經 pending 的決策時會放行。
- 不在 Herdr 裡（沒有 `HC_TERMINAL_ID`）或不在 git repo 時不作用。
- 它是比對句型，所以回報「你決定了 A，已經做完」也會中，代價是多一輪回覆。

### AskUserQuestion 同步到面板（Claude Code）

[`hooks/ask-mirror.py`](hooks/ask-mirror.py) 會把 Claude Code 用 AskUserQuestion 問的題目也放上面板，
在桌機或手機 app 都能回答。每一題會寫成一個標記 `source: askuserquestion` 的待決策檔。
在面板按下選項時，面板會在該 session 的選擇題對話框按下對應的數字鍵；如果是多題中的最後一題，
還會再按「Submit answers」。複選題（`multi_select: true`）在面板上會顯示成可勾選的選項和「送出」按鈕。
駁回、附備註，或選第九個以後的選項時，會先按 Esc 關掉對話框，改用文字送出你的回覆。
不論在哪裡回答，檔案最後都會帶著 Claude 實際收到的答案移到 `.decisions/done/`。

```sh
cp decisions/hooks/ask-mirror.py ~/.claude/hooks/
```

在 `~/.claude/settings.json` 的 `PreToolUse`（matcher `AskUserQuestion`）、`PostToolUse`
（matcher `AskUserQuestion`）和 `Stop` 都登記 `python3 ~/.claude/hooks/ask-mirror.py`，寫法見英文版 README。

- 同一次呼叫裡有好幾題時，在面板上要依序回答，因為對話框是一題接一題問的。
- 其中有複選題時，面板每一步按鍵前都會先用 `hc read` 讀對話框：只回答對話框正在問的那一題
  （所以在終端答過的題目可以略過），只切換和你勾選不同的選項，確認頁顯示你的答案後才按「Submit answers」。
  對話框顯示的內容和預期不同時就停下，請你到終端回答。
- 對話框沒回答就關掉時（取消，或被別的 hook 擋下），對應的卡片會在下一次提問或該回合結束時從面板移除。
- 此對話框同步適用於 Claude Code。Codex 純文字提問使用上方的開卡工具。

### 在 Windows 面板開啟 WSL 終端

請在執行 Claude 和 Codex 的 Linux 發行版安裝 hooks。到 Windows 的使用者環境變數，把 `HC_TERMINAL_ID/u` 加進以冒號分隔的 `WSLENV`，保留原有項目。之後啟動的 Herdr 程序會把終端 ID 傳入 WSL。[Microsoft 的 WSLENV 說明](https://learn.microsoft.com/en-us/windows/wsl/filesystems#wslenv-flags)

若目前的 Herdr core 已經在執行，可在 WSL 安裝以下腳本，讓它新開的互動終端也能取得 ID。

```sh
mkdir -p ~/.local/share/herdr-decisions
cp decisions/hooks/herdr-wsl-terminal.sh ~/.local/share/herdr-decisions/
```

在使用的互動 shell 啟動檔（`~/.bashrc` 或 `~/.zshrc`）加入這一行。

```sh
. "$HOME/.local/share/herdr-decisions/herdr-wsl-terminal.sh"
```

開一個新的 Herdr 終端，確認 `printenv HC_TERMINAL_ID` 與 `hc get` 顯示的終端 ID 一致。WSL Codex 需要在 `/hooks` 審閱並信任決策命令。手動執行 helper 可驗證安裝，hook 信任狀態須另外確認。

原先未取得終端 ID 的 WSL agent 可能需要在新終端開啟。Windows 和 Linux 可以各有一份同名 checkout，查找決策卡時請以已核對的 Linux 專案為準。

如果面板顯示 Codex launcher 無法核對畫面上的決策，可以在目前終端直接回答，或使用新版 launcher 恢復該 session。若題目內容已變更，請重新整理面板，確認新題目後再回答。

### 選項

寫在區塊的 `content.props`：

| Prop | 預設 | 意義 |
|---|---|---|
| `lang` | `"en"` | 介面與送給 session 的訊息語言：`"en"` 或 `"zh-TW"`。 |
| `block` | `"decisions"` | 這個區塊在版面裡的 id，改過名稱時才需要。 |
| `roots` | 無 | 指定要顯示的專案資料夾，取代「有開 pane 的專案」。有 `roots` 的複本只負責顯示，不跳通知、不動 Dock 數字。 |

## 決策檔

`<git 根目錄>/.decisions/<日期>-<代號>.md`：

````markdown
---
title: 決定 webhook 傳送失敗的重試策略
status: pending
requester: t7
created: 2026-11-20 14:10
options: ["A：指數退避，重試 6 次", "B：固定 30 秒，重試 3 次"]
---
## 背景
為什麼現在需要決定。

## 判斷資訊
每個選項的成本與風險，以及 session 的建議。

```sh
make report-webhooks SINCE=7d
```
````

| 欄位 | 誰寫 | 意義 |
|---|---|---|
| `title` | session | 一句話講清楚要決定什麼。 |
| `status` | 兩邊 | `pending`，你按下後變成 `decided`。 |
| `requester` | session | 原始 `$HC_TERMINAL_ID`，Claude Code 用這個地址收回覆。 |
| `session_id` | Codex | 能收到這張卡回覆的 Codex session。 |
| `created` | session | 顯示在卡片上。 |
| `options` | session | 寫在同一行的 JSON 陣列。只需要核准或駁回時省略。 |
| `decision` | 面板 | 你按的選項文字，或 `approved`、`rejected`。 |
| `note` | 面板 | 你的備註，或駁回原因。 |
| `decided_at` | 面板 | 按下的本地時間。 |

每個欄位一行，不支援多行 YAML 值。[`demo/`](demo/) 有範例檔，把 `roots` 指過去就能在沒有真實 session 的情況下試用面板。

## 限制

- 其他機器（`hc machine add`）上的 pane 透過 herdr-core 讀取。這些資料夾無法監看，
  所以決策要等每 15 秒一次的重新整理才會出現，不會即時顯示。
- 自動喚醒需要原 thread 已載入 Codex 管理的 daemon，或透過選用啟動器連線。使用內嵌 app-server 的
  session 可在下一則提示讀取已儲存的回覆。Herdr 的終端送出條件只核對閒置狀態。
- Dock 數字是所有 mod 共用的，最後設定的那個生效。
- 放大是把版面裡 id 為 `main` 的區塊隱藏；版面沒有這個區塊就不能放大。

## 開發

```sh
npm test    # 在 repo 根目錄執行
```

`decision-file.js`（檔案格式）、`dialog.js`（讀取 AskUserQuestion 對話框）、`groups.js`（依 space 分組）和 `strings.js`（兩種語言）有對應的測試，在 [`test/`](test/)；防呆 hook 也有，`npm test` 會用 Python 的 `unittest` 一起跑。
[`RECIPE.md`](RECIPE.md) 是給 agent 重建這個 mod 用的說明。
