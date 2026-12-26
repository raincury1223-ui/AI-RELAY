# AI Relay

[简体中文](README.md) · [Architecture Spec (RFC-001)](docs/RFC-001.md) · [MIT License](LICENSE) · [Quick start](#quick-start) · [Desktop screenshots](#desktop-screenshots)

**AI Relay lets Codex and Gemini continue each other's work on Windows.**

- Individual developers with both subscriptions can run a task in steps or enable automatic continuation for a specific desktop chat.
- Features are frozen while reliability testing continues. [See which routes have been verified under real quota exhaustion](#reliability-checks).
- Before enabling handoff, review [scope and limitations](#scope-and-limitations) and [background operation and privacy](#background-operation-and-privacy).

## Scope and limitations

- **Personal use.** This is an experimental tool. The receiver replies in a new session. The original chat window stays unchanged. Check both providers’ subscription terms before enabling automation.
- **After a CLI upgrade,** run `python -B worker.py probe` to check quota windows, then `python -B desktop_check.py` to verify handoff. **The second command uses both subscriptions and creates test chats.** AI Relay depends on Codex `app-server` JSON-RPC, Antigravity streaming JSON and local `.system_generated` transcripts. These formats can change.
- **Protocol errors.** Managed tasks enter `paused` when an error prevents further progress. If a quota probe or transcript parser raises an error before desktop dispatch, the monitor writes a `warning` file and the dashboard shows “待确认” (needs attention). It skips that dispatch, keeps the previous state, such as `watching` or `done`, and waits 12 seconds after each pass before checking again. If the state is already `paused`, check the cause and any receiving session before rearming.
- **Review `changes.diff` before merging.** Tests run in the same Python process as the code under test inside Windows AppContainer. Malicious code can fake a passing result. Secret screening catches only some common formats.

### Reliability checks

As of **2026-12-27**, the local test environment used Windows, Python `3.9.13`, Codex CLI `0.180.0-alpha.5.1` and Antigravity CLI `1.6.3`. Dates below are local to each check. Every route marked “Pending” passed with a simulated interruption and a real receiver. Verification under natural quota exhaustion is still pending.

| Desktop handoff | Natural exhaustion | Evidence |
| --- | --- | --- |
| Codex → Gemini, text | Verified once | 2026-12-26, [`daa0388`](https://github.com/raincury1223-ui/AI-RELAY/commit/daa0388663d8b2b41eeb7fe7448763e6d0c4fd1e). The failed turn matched the dispatch receipt and Gemini reply. |
| Gemini → Codex, text | Pending | 2026-12-26. Codex replied after a simulated interruption. |
| Repeated transfers | Pending | 2026-12-26. Both receiving transcripts confirmed Codex → Gemini → Codex after two simulated interruptions. |
| Long context, both directions | Pending | 2026-12-26. Both receivers retrieved the requested information from 95 synthetic messages (about 104 KB). |
| Workspace repair, both directions | Pending | 2026-12-26. Both receivers fixed faulty drafts in their original sessions and passed the rerun. |
| Screenshots and documents, both directions | Pending | 2026-12-27, [`8099789`](https://github.com/raincury1223-ui/AI-RELAY/commit/809978945bc062c250b788b05f030bf9b1fabe18). Both receivers recovered random codes. Gemini received OCR text and Codex received an image. |

[See test commands and quota usage](#testing-and-command-line)

## Desktop screenshots

These screenshots show the Windows application. Task names, conversation IDs, replies, and quota figures are demo data. The interface is in Chinese.

**New task (新建任务)** · Enter one step per line, choose a starting model, and name the output file. This example checks that the final text includes `GPa`.

![New task with two writing steps and a required term](docs/images/new-task.png)

<details>
<summary>View task history and the desktop chat switch</summary>

**Tasks and results (任务与结果)** · The selected task completed two steps with one handoff from Codex to Gemini.

![Task list and execution log showing the handoff](docs/images/task-history.png)

**Desktop chats (桌面聊天)** · Enable or disable automatic continuation for each chat. Select the original chat to see the reply and new conversation ID.

![Desktop chat list with per-chat status and a Gemini reply](docs/images/desktop-chat.png)

</details>

## Quick start

Use Windows, Python 3.9 or later with Tkinter, and subscription sign-ins for the [Codex CLI](https://learn.chatgpt.com/docs/cli) and [Antigravity CLI](https://antigravity.google/docs/getting-started/?app=antigravity&tab=cli). AI Relay uses only the Python standard library. The tested environment used Python 3.9, Codex CLI 0.180.0-alpha.5 series, and agy 1.6.3.

Run these commands in PowerShell. If you downloaded the repository ZIP, extract it and run the last two commands from the project root.

```powershell
git clone https://github.com/raincury1223-ui/AI-RELAY.git
Set-Location AI-RELAY
python -B -m unittest discover -v
python -B panel.py
```

The sidebar queries each provider separately and shows the lowest remaining fraction across its quota windows and the associated reset time. When available, separate rows show the five-hour and seven-day balances and their local reset times. By default, the visible dashboard refreshes every five minutes. You can turn this off in the sidebar. Your preference is saved locally. If a CLI is not on `PATH`, point `AI_RELAY_CODEX_BIN` or `AI_RELAY_AGY_BIN` to the executable (or save the `codex.exe` path in `codex.path` in the project root). Run `agy models` to check available models: the adapter defaults to `gemini-4-neon-high`, and you can override it via `AI_RELAY_GEMINI_MODEL` (for example `gemini-4-hydrogen`) or per task with `"gemini_model"` in `TASK.json`.

## Two ways to hand off work

### Managed tasks

1. Open **New task (新建任务)** and click **Load example (填入示例)**, enter steps manually (optionally prefixing a line with `[filename.ext]` to target a different file for that step), click **Export JSON (导出 JSON)** to save a template, or click **Import JSON task (导入 JSON 任务)** to load a multi-file pipeline such as [`examples/kinetics_pipeline.json`](examples/kinetics_pipeline.json). You can attach UTF-8 text or code files; the **Output file** combobox offers common filenames and automatically prepends `<stem>-result.<ext>` suggestions when input files are attached.
2. Under **Required in final output (最终必须包含)**, enter terms to check, separated by `|`. Confirm that both providers may process the selected text and click **Start (开始托管)**.
3. Under **Tasks and results (任务与结果)**, filter by goal, ID or status. **Preview snapshots (预览快照)** lets you read and copy any verified step. Click **View results (查看结果)** to open the output folder. Review the files before merging them into your project.

Use **Project files (项目资料)** to review or remove selected UTF-8 files, including code and existing test reports. **Generate diff (生成差异)** takes an older and a newer file and adds only their unified diff. Applying changes clears the sharing confirmation. AI Relay does not scan the repository or execute generated code.

**Archive (归档)** moves a completed or paused task into `runs/.archive/`, preserving its results, snapshots and pause state. Select **Archived (已归档)** in the status filter to inspect or **Restore (还原)** a task. Archiving does not free disk space.

#### Routing settings

| Control | JSON example | Behavior |
| --- | --- | --- |
| Starting provider | `"first": "auto"` | The dashboard defaults to checking both providers at dispatch and selecting the highest known remaining fraction. Codex wins ties. The first choice costs no handoff. You can also specify `codex` or `gemini`. |
| Threshold | `"threshold": 0.1` | Switch between steps when the current provider is at or below 10% and the other is above 10%. |
| Handoff limit | `"max_handoffs": 4` | Choose 0–16. A required switch beyond the limit pauses the task. |
| Retry invalid output | `"auto_repair": true` | Off by default. Allows one additional attempt per step after a format or validation failure. This uses quota. |
| Codex reasoning | `"codex_effort": "medium"` | Automatic by default (`low` for regular text, automatically escalated to `medium` for workspace code and test repairs). Override via `low` / `medium` / `high` or `AI_RELAY_CODEX_EFFORT`. |
| Gemini model | `"gemini_model": "gemini-4-neon-high"` | Uses `AI_RELAY_GEMINI_MODEL` (`gemini-4-neon-high` by default), or pick/enter any model ID supported by `agy models` in the dashboard. |

If neither provider has a confirmed positive fraction at automatic selection, AI Relay waits by default when both are exhausted and otherwise pauses. Retries start from the last accepted inputs. Rejected drafts stay local. When enabled, this option includes `contains`, `not_contains` and `min_chars` in the request. The `exact` and `regex` checks stay local.

Each step produces a complete new version of one file. AI Relay saves a snapshot after validation and passes the latest accepted version to the next worker. It supports `min_chars`, `contains`, `not_contains` (e.g., blocking `TODO`), multiline `regex`, optional `exact` matches, and automatic Python or JSON syntax validation. Generated code is never executed. New dashboard tasks default to a 256 KB budget. Choose 64, 128, 256 or 512 KB in **Context (上下文)**. Imported JSON still defaults to 64,000 bytes and accepts up to 512,000 via `max_bytes`. The limit applies separately to the task definition, each request and each output. If a request is too large, AI Relay compacts its step log and JSON layout first. If it still exceeds the budget, the task pauses without truncating files.

AI Relay checks quota between steps. If quota runs out mid-step, the other provider can retry the unfinished step. If both are exhausted, the worker waits and checks again by default. Temporary HTTP 429 errors get limited retries. Sign-in issues, approval requests, and timeouts pause the task.

### Desktop chats

In **Desktop chats (桌面聊天)**, select a conversation, click **Enable automatic handoff (开启自动接力)**, and confirm what you want to share. The switch is off by default. By default, a new turn must fail due to subscription exhaustion, the fresh quota check must confirm exhaustion (allowing `<= 1%` sub-percent residual rounding after an explicit quota failure, while third-party fallback still requires strict zero on both providers), and the other provider must have quota available.

Search by title or ID, or check **Enabled only (只看已开启)**. Enabled chats stay at the top, even when no longer in the recent list. The visible chat page refreshes the list every minute.

Once a receiver session ID is available, click **Copy resume command (复制续聊命令)** and paste it into PowerShell. It targets the exact session with `codex resume` or `agy --conversation`.

#### Handoff context

Select a chat, open **Handoff context (接力上下文)**, choose a history range and optionally enter a pinned note. **Local preview (本地预览)** shows the selected text and byte counts without calling a model or enabling handoff. Upgrades preserve existing settings. Both options below are off by default.

- **Long-term memory (长期记忆)** uses keywords to extract goals, decisions, requirements and next steps from user messages. It stores up to 16 lines and 4,096 bytes in local plaintext and includes them with each handoff. It may miss constraints or retain outdated ones. Turn it off and save to clear the excerpts. Pin important instructions manually.
- **Continuous handoff (连续接力)** saves the selected messages and follows the receiving chat. Continue asking questions in that new chat. Another handoff requires a new user request interrupted by confirmed quota exhaustion and a readable local transcript. Monitoring pauses after four transfers. The original chat controls the chain. Turn this option off and save to clear the carried messages and return monitoring to the original chat.
- **Latest-turn screenshots and attachments (接力最新回合的截图和附件)** is off by default. When enabled, AI Relay inspects up to four attachments (8 MiB total, 96 KB extracted document text) on the latest explicit user turn only: Codex receives metadata-stripped re-encoded PNG images, while Gemini receives local Windows OCR text; documents support UTF-8 text, `.docx` body paragraphs, and unencrypted `.pdf` files (up to 60 pages when `PyMuPDF` is installed). Files merely mentioned by path in desktop messages require explicit selection and SHA-256 pinning via **Approve documents (授权文档)** and must be re-approved if modified. Attachments never enter long-term memory, continuous-handoff carry caches, receipts, or third-party fallback requests.

| History range | Maximum messages | Text budget |
| --- | ---: | ---: |
| Standard (标准, default) | 8 | 24 KB |
| Long (加长) | 32 | 96 KB |
| Extended (超长) | 96 | 240 KB |

![Handoff context settings and local preview](docs/images/context.png)

- User and assistant messages count separately. AI Relay reads the chat again before dispatch, reserves space for the latest user request, then adds whole messages. It stops if the request alone exceeds the limit, the selected text triggers sensitive-data checks or the turn has changed.
- A **pinned note** of up to 4,096 bytes is stored locally in plaintext and included at every handoff. Use it for project goals or terminology. A separate checkpoint of up to 4,096 bytes is included only for the matching turn.
- One KB means 1,000 UTF-8 bytes. Available history, serialization overhead and the request budget may reduce the message count. The limit is 262,144 bytes for chat alone and 1,048,576 bytes with a bound workspace. Provider context windows and quotas still apply.

If the Gemini log marks the latest user request as truncated, dispatch stops. During continuous handoff, AI Relay can restore a clipped first reply from its local receipt when the chat ID, prefix and suffix match.

Desktop handoff defaults to conversation text. Latest-turn screenshots and documents require a separate opt-in under **Handoff context**, tool logs are excluded, and project source files require binding a **Workspace**. The receiving provider starts a separate conversation. The original window stays unchanged. Codex replies appear in Codex history and Gemini replies in Antigravity CLI history. Both are available in the dashboard.

### Workspace handoff

If Codex finishes a currency formatter and runs out of quota, Gemini can add a total function. Codex can then pick up those changes on a later transfer, even before you merge them.

1. In **Desktop chats**, select the original enabled chat and open **Workspace (工作环境)**. Pick the project root. Select files manually, use **Import Git list (导入 Git 清单)** to load all tracked paths, or use **Import changes & tests (导入变更与测试)** to narrow the scope to modified Git-tracked modules (or the latest commit when clean) plus matching `test*.py` files and local Python `import` dependencies. Review the list before saving. New paths require another import. Untracked files and Git history are excluded.
2. Optionally enable **Run unittest in a Windows container** and click **Save authorization (保存授权)**. Check the outgoing text and files in **Handoff context → Local preview**. Enable **Continuous handoff** separately to follow the receiving chat.
3. At dispatch, AI Relay rereads the selected files on disk and includes pending edits that passed validation. The receiver can return full file replacements (`edits`) or unique exact search/replace hunks (`patches`) for existing editable files. AI Relay validates them on a copy. Review **Diff and test results (差异与测试结果)** before selecting **Merge selected (合入所选)**. AI Relay checks for conflicting changes and backs up the affected files before writing them individually. If a multi-file merge stops midway, check the backup and the files already written.

![Workspace authorization and file preview](docs/images/workspace.png)

- Select up to 128 files with 768,000 bytes of UTF-8 text. Complete files and the latest user request take priority over older messages. Requests exceeding the budget are blocked. AI Relay does not expand the approved file list on its own, transfer a terminal or virtual environment, or execute commands supplied by the model.
- Both editable and read-only text are sent in full. Git import defaults tests, Markdown, docs and examples to read-only. `LICENSE` and `.gitignore` must be read-only. PNG and ICO resources have an additional 8 MiB budget. Local copies retain the original bytes for validation and testing. Models receive only the relative paths, sizes and SHA-256 digests of these assets. Unsupported paths, links or suspected credentials stop the import.
- Automatic tests run only when the receiver proposes an actual change. AI Relay reports skipped GUI, process-tree and nested container tests that require the host. Run `python -B -m unittest discover -v` on the host for the complete suite.
- With tests enabled, select **Repair and retest on failure (失败后自动修复并复测)** and save authorization. On failure the same receiving session gets up to five test names, exception types, screened first-line messages and line references within the selected files. Raw logs stay local. Check that your tests do not expose private data in error messages.
- Each repair updates the previous copy and reruns the full suite. Up to two extra model calls use the receiver’s quota. Test files stay read-only. Repeated code, fewer executed tests, timeouts, revoked authorization or exhausting the retry limit pause the handoff. Review the diff and confirm the merge after tests pass.
- Workspace requests to Gemini above 156,000 bytes are sent in batches in one new conversation. AI Relay checks the receipt for each batch before sending the next, then submits the development task. Missing receipts, a changed session ID or revoked authorization stop the transfer. This consumes additional time and quota. Provider context limits still apply.
- Default checks cover file scope and applicable Python and JSON syntax. Optional tests run in a [Windows AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer) with a temporary CPython runtime and standard library (20-second timeout, 384 MiB memory cap, no network capabilities—useful to prevent accidental host writes, though in-process tests remain a quality check rather than an adversarial sandbox). Include read-only `test*.py` files discoverable by `unittest` and any necessary package files. Third-party dependencies are unavailable. Container errors, timeouts, failed tests and empty suites block merging. Always review the diff manually before merging.
- The binding applies only to this chat and its authorized chain. **Detach (解除绑定)** stops future file sharing. Snapshots, results, logs and backups remain in plaintext under `%LOCALAPPDATA%\AI-Relay\desktop\<chat>\workspaces\`. Review pending changes before replacing the scope.

#### Reviewing and keeping drafts

- **Merge selected** starts with all changes selected. Click a filename to toggle it. With tests enabled, partial merges rerun the suite against the selected combination. Failures block writes and leave `selection.txt` in the draft folder. Unselected edits remain pending. **Discard draft (丢弃本轮副本)** keeps authorization and already merged files.
- **Reserve module (预留新模块)** allows individual, previously absent Python filenames in the project root, such as `pricing.py`. Start with an ASCII letter and use only letters, digits and underscores in the stem. Tests must be enabled with read-only test files. Approved new files become editable on merge. Existing files, tests and certain startup scripts are blocked.
- Cleanup after project handoffs keeps the five latest copies, active repair history, pending proposals and all merge backups. It skips snapshots with modified content. Discarding a draft does not immediately erase it from disk.

### Optional third provider

Open **Third provider (第三方兜底)** under the new task strategy or an enabled desktop chat. It is off by default. Each managed task needs separate consent. Task JSON import and export do not carry consent. Desktop consent covers the selected chat and its chain. Changing the project, file scope or test switch clears it.

1. Enter a complete OpenAI-compatible Chat Completions URL and model name. For local Ollama, use `http://127.0.0.1:11434/v1/chat/completions` with an installed model. Loopback requests omit the remote key.
2. Remote services require HTTPS. Set `AI_RELAY_FALLBACK_URL` to the exact URL and `AI_RELAY_FALLBACK_KEY` to the provider key before starting the dashboard and monitor. Restart existing processes to pick up new environment variables. Keep keys out of URLs, tasks and the repository.
3. Review what you share. The service receives selected context, project text and applicable repair summaries, and may charge for requests. Both primary providers must report zero available quota on fresh checks. A single exhausted provider, transient throttling or unknown or stale readings cannot trigger this route.
4. The endpoint must return a complete non-streaming text response. Redirects, tool calls and incomplete replies are rejected. Workspace permissions, configured tests and manual merge still apply. No CLI session ID is created. Desktop monitoring pauses after the reply so you can review it and rearm the chat.

## Background operation and privacy

- **Status notifications (状态通知)** can report handoffs, completion, waiting and pauses while the dashboard is open or in the tray. They contain only status information. Visibility depends on Windows notification settings.
- After at least three readings over ten minutes and a decline of at least one percentage point in the same quota window, the sidebar estimates time remaining from recent consumption. This estimate never affects routing.
- Every minute, the dashboard checks for waiting tasks whose workers have exited. It skips manually paused and interrupted running steps. After an interrupted desktop dispatch, a complete receipt restores the reply. An uncertain outcome pauses monitoring. Check the receiving chat before clicking **Resume monitoring (恢复监听)** to skip the current failed turn and reset the transfer count.
- Between checks the monitor reloads changed core files once they are stable. Restart the monitor once when upgrading from an earlier version.

While open, the dashboard checks the monitor lock every 30 seconds and attempts to restart a missing monitor only if a chat is enabled. Closing the dashboard stops these checks and leaves submitted jobs and enabled monitors running. After signing back into Windows, run `pythonw -B desktop.py monitor` to resume monitoring. The monitor exits when no chat is enabled.

To start the monitor at sign-in and receive Antigravity Stop events, keep the project in a fixed location and run the following command.

```powershell
python -B setup_desktop.py
python -B setup_desktop.py --status
```

The setup script preserves other settings and stops if a registration already exists. To remove both the `ai-relay-desktop` entry from `~/.gemini/config/hooks.json` and the `AI Relay Desktop Monitor.lnk` shortcut cleanly, run:

```powershell
python -B setup_desktop.py --uninstall
```

Task and chat records under `%LOCALAPPDATA%\AI-Relay` contain plaintext inputs and replies. Share only material both providers may process. Automatic screening catches some common secret formats.

For managed task failures, check `runs/<id>/worker-error.log` under that directory for exceptions and tracebacks. If `STATE.json` is damaged, the worker tries to save its first 512 KiB to `runs/<id>/quarantine/STATE-corrupt-*.raw`. **Both files are stored locally in plaintext.** The quarantined copy preserves the original bytes. Check and redact sensitive content before sharing a bug report.

## Testing and command line

Run `python -B workspace_check.py` for a temporary project with three real CLI calls and two simulated quota interruptions. The check covers Codex → Gemini for totals, Gemini → Codex for discounts, preservation of the original and read-only tests, and a final test after merging the fixture. Use `--report new-file.json` to save a summary. Both subscriptions are used.

Run `python -B workspace_check.py --repair` to verify both directions with deliberately faulty initial proposals. Each receiver uses assertion failures from the container to repair its own proposal. The check verifies session IDs, receiver transcripts, unchanged tests and the merged fixture. A complete run makes four to six real CLI calls with simulated quota interruptions.

Run `python -B desktop_check.py --chain` for a Codex → Gemini → Codex round trip. This uses two real model calls, reads both receiving transcripts and checks that `LARCH-21` becomes `LARCH-27`. Both interruptions are simulated. A separate natural Codex quota failure was verified against the dispatch receipt and Gemini reply. Natural exhaustion in the reverse direction and repeated natural transfers remain unverified.

Offline tests cover quota detection, duplicate dispatches, checkpoint recovery, archiving and Windows process management. Running `live_check.py` or `desktop_check.py` uses quota and creates test conversations.

The optional `python -B desktop_check.py --long-context` makes one real request to each provider. It uses 95 synthetic messages (about 104 KB with whitespace padding) and a simulated outage to check transmission and retrieval of a fact from the first message together with a pinned note. When `PyMuPDF` is installed locally, `python -B desktop_check.py --attachments` verifies real receiving CLI calls in both directions using temporary synthetic screenshot (native PNG to Codex, local Windows OCR to Gemini) and approved document fixtures.

<details>
<summary>Submit a two-step calculation from the command line</summary>

Save this JSON as `task.json`. Submission authorizes both providers to process the text.

```json
{
  "first": "codex",
  "policy": "local_only",
  "goal": "Calculate in steps and return only the number.",
  "inputs": {"start.txt": "12"},
  "steps": [
    {"file": "number.txt", "instruction": "Add 3 to the number in start.txt.", "exact": "15"},
    {"file": "number.txt", "instruction": "Double the number in number.txt.", "exact": "30"}
  ]
}
```

Run `python -B worker.py submit task.json` and check `STATE.json` and `result/number.txt` in the returned directory. The expected result is `30`. For a six-step example, use `python -B worker.py submit examples/kinetics_pipeline.json`.

Append `probe`, `list`, `pause <id>` or `resume <id>` to `python -B worker.py` to check quota or manage runs. Use `archive <id>`, `archived` and `restore <id>` to archive, list archived tasks and restore them. The legacy `delete <id>` now archives a task. The `clean` command archives completed tasks in bulk.

</details>

[Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Antigravity hooks](https://antigravity.google/docs/hooks/) · [Antigravity quotas](https://antigravity.google/docs/cli/commands/usage/)

Released under the [MIT License](LICENSE).
