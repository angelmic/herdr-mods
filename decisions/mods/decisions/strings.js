// Interface text and the messages sent to sessions, per language.
// Pick one with the block's props: { "lang": "zh-TW" }. English is the default.

const en = {
  title: "Decisions",
  all: "All",
  rail: "Decide",
  expand: "Expand",
  restore: "Restore",
  loading: "Loading…",
  empty: (dir) => `Nothing is waiting for you. A session that needs a decision writes a file in its project's ${dir}/.`,
  from: (terminal) => `From ${terminal}`,
  approve: "Approve",
  rejected: "Rejected",
  reject: "Reject…",
  addNote: "+ Note",
  notePlaceholder: "Note, sent to the session with your decision",
  reasonPlaceholder: "Why you reject it. Enter sends",
  sendReject: "Send rejection",
  cancel: "Cancel",
  working: "Working…",
  goToSession: "Go to session",
  notifyAgain: "Notify again",
  copy: "Copy",
  copied: "Copied",
  cardStatus: {
    pending: "Pending",
    selected: "Answer selected",
    canceled: "Canceled",
    wake: {
      saved: "Decision saved",
      failed: "Notification failed",
      unknown: "Awaiting receipt",
      confirmed: "Delivered",
    },
    details: {
      saved: "Details requested",
      failed: "Details notification failed",
      unknown: "Details receipt pending",
      confirmed: "Details request delivered",
    },
  },
  decidedLine: (label, note) => `Decided: ${label}${note ? ` (${note})` : ""}. Waiting for the session to archive it.`,
  toastTitle: (project) => `Needs your decision · ${project}`,
  readFailed: (why) => `Could not read decisions: ${why}`,
  unreachable: (machine, stale) => `Can't reach ${machine}${stale ? ", showing the last read" : ""}`,
  projectReadFailed: (project, why) => `${project}: read failed (${why})`,
  writeFailed: (why) => `Could not record the decision: ${why}`,
  fileGone: "the decision file no longer exists",
  alreadyDecided: "this was already decided",
  noRequester: "Recorded. The file names no requester, so no session was told.",
  notifyFailed: (terminal, why) => `Recorded, but ${terminal} could not be told: ${why}`,
  notified: (terminal) => `Told ${terminal} again.`,
  codexFrom: (session) => `Codex session ${session || "unknown"}`,
  codexQueued: "Decision saved.",
  codexArchiveHint: "You can collapse this card. The session archives it after handling the decision.",
  codexDetailsQueued: "Details request saved. Approval is still pending.",
  codexWake: {
    saved: "Ready to notify the original Codex session.",
    confirmed: "The original Codex session received the reply.",
    failed: "Notification failed. You can retry it when the session is ready.",
    unknown: "Waiting for the original Codex session to confirm receipt.",
  },
  codexRetryWake: "Retry Codex notification",
  codexRetryFailed: (why) => `Could not retry the Codex notification: ${why}`,
  codexCopyRetry: "Copy prompt to check for replies in Codex",
  codexRetryPrompt: "Check the Decisions panel for replies to this Codex session.",
  codexQuestionStaged: (choice) => `Selected: ${choice}. Waiting for Codex to close the form.`,
  codexQuestionSubmitted: "Waiting for Codex to confirm the answer.",
  codexQuestionUnconfirmed: "Waiting for Codex to confirm the answer.",
  codexQuestionInTerminal: "Answer this form in Codex.",
  sessionMessage: ({ title, rejected, label, note, path, dir }) => {
    const outcome = rejected
      ? `was rejected${note ? `. Reason: ${note}` : ""}. Do not proceed as proposed; adjust to the reason, and write a new decision file if you need another decision`
      : `was decided: ${label}${note ? `. Note: ${note}` : ""}`;
    return `[decisions panel] "${title}" ${outcome}. File: ${path} (the file is the source of truth; move it to ${dir}/done/ when you have handled it)`;
  },
  answerInOrder: (title) => `The session asks these one after another: answer "${title}" first.`,
  answeredDialog: (terminal) => `Answered the question ${terminal} is showing.`,
  dialogReply: ({ title, rejected, label, note }) => rejected
    ? `[decisions panel] I rejected "${title}"${note ? `. Reason: ${note}` : ""}. Do not proceed as proposed; adjust to the reason.`
    : `[decisions panel] For "${title}" I chose: ${label}${note ? `. Note: ${note}` : ""}.`,
};

const zhTW = {
  title: "待決策",
  all: "全部",
  rail: "決策",
  expand: "放大",
  restore: "縮小",
  loading: "讀取中…",
  empty: (dir) => `目前沒有待決策事項。Session 需要你決定時，會在專案的 ${dir}/ 建立決策檔。`,
  from: (terminal) => `來自 ${terminal}`,
  approve: "核准",
  rejected: "駁回",
  reject: "駁回…",
  addNote: "＋備註",
  notePlaceholder: "備註，會一併送給 session",
  reasonPlaceholder: "駁回原因，Enter 送出",
  sendReject: "送出駁回",
  cancel: "取消",
  working: "處理中…",
  goToSession: "前往 session",
  notifyAgain: "再通知一次",
  copy: "複製",
  copied: "已複製",
  cardStatus: {
    pending: "待決策",
    selected: "已選擇答案",
    canceled: "已取消",
    wake: {
      saved: "決定已儲存",
      failed: "通知失敗",
      unknown: "送達待確認",
      confirmed: "已送達",
    },
    details: {
      saved: "已請求說明",
      failed: "說明請求通知失敗",
      unknown: "說明請求送達待確認",
      confirmed: "說明請求已送達",
    },
  },
  decidedLine: (label, note) => `已決定：${label}${note ? `（${note}）` : ""}，等 session 處理後歸檔`,
  toastTitle: (project) => `需要你決策 · ${project}`,
  readFailed: (why) => `讀取失敗：${why}`,
  unreachable: (machine, stale) => `無法連到 ${machine}${stale ? "，顯示上次讀到的內容" : ""}`,
  projectReadFailed: (project, why) => `${project}：讀取失敗（${why}）`,
  writeFailed: (why) => `無法寫入決策：${why}`,
  fileGone: "決策檔已不存在",
  alreadyDecided: "這項已經決定過了",
  noRequester: "已記錄（決策檔沒有 requester，未通知 session）",
  notifyFailed: (terminal, why) => `已記錄，但通知 ${terminal} 失敗：${why}`,
  notified: (terminal) => `已再次通知 ${terminal}`,
  codexFrom: (session) => `Codex session ${session || "不明"}`,
  codexQueued: "決定已儲存。",
  codexArchiveHint: "可以收合這張卡。原 session 處理完決定後會自動歸檔。",
  codexDetailsQueued: "詳細解釋請求已儲存，原批准仍待決。",
  codexWake: {
    saved: "可通知原 Codex session。",
    confirmed: "原 Codex session 已收到回覆。",
    failed: "通知失敗。可在原 session 就緒後重送。",
    unknown: "等待原 Codex session 確認收到回覆。",
  },
  codexRetryWake: "重送 Codex 通知",
  codexRetryFailed: (why) => `無法重送 Codex 通知：${why}`,
  codexCopyRetry: "複製提示到 Codex 查收回覆",
  codexRetryPrompt: "請檢查決策面板是否有屬於這個 Codex session 的回覆。",
  codexQuestionStaged: (choice) => `已選擇「${choice}」，等 Codex 結束表單。`,
  codexQuestionSubmitted: "等待原 Codex 確認答案。",
  codexQuestionUnconfirmed: "等待 Codex 確認答案。",
  codexQuestionInTerminal: "請回 Codex 填寫這份表單。",
  sessionMessage: ({ title, rejected, label, note, path, dir }) => {
    const outcome = rejected
      ? `已駁回${note ? `。原因：${note}` : ""}。請不要照原提案進行，依駁回原因調整後續做法；需要再次決策就開新的決策檔`
      : `已決定：${label}${note ? `。備註：${note}` : ""}`;
    return `[決策面板] 「${title}」${outcome}。決策檔：${path}（以檔案內容為準；處理完請把檔案移到 ${dir}/done/）`;
  },
  answerInOrder: (title) => `Session 會依序問這幾題，請先回答「${title}」`,
  answeredDialog: (terminal) => `已替 ${terminal} 回答它正在問的題目`,
  dialogReply: ({ title, rejected, label, note }) => rejected
    ? `[決策面板] 「${title}」我駁回${note ? `。原因：${note}` : ""}。請不要照原提案進行，依原因調整後續做法。`
    : `[決策面板] 「${title}」我選：${label}${note ? `。備註：${note}` : ""}。`,
};

const LANGUAGES = { en, "zh-TW": zhTW };

/** The text for a language, English when it is unknown or unset. */
export const strings = (lang) => LANGUAGES[lang] ?? en;
