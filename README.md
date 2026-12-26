# AI Relay

[English](README.en.md) · [架构规范 RFC-001](docs/RFC-001.md) · [MIT 许可证](LICENSE) · [快速开始](#快速开始) · [桌面截图](#桌面截图)

**在 Windows 上，让 Codex 和 Gemini 接着完成同一个任务。** AI Relay 使用两端的官方 CLI，在本机保存进度。你可以把一份文档拆成几步交给它处理，也可以只为某条桌面对话开启自动续答。

假设 Codex 已经写好一份复习提纲，但剩余额度不足。Gemini 可以读取上一步通过检查的提纲，补上例子，再把结果保存到独立目录。你可以在面板里看到每次换手的时间和执行者。

## 桌面截图

以下是 Windows 桌面程序的实际截图。任务、会话编号、回复和额度均为演示数据。

**新建任务** · 每行写一个步骤，指定首选模型和输出文件。这个示例要求最终内容包含 `GPa`。

![新建任务页，展示两个写作步骤和最终内容检查](docs/images/new-task.png)

<details>
<summary>查看任务记录和桌面聊天开关</summary>

**任务与结果** · 选中的任务完成了两步，Codex 与 Gemini 之间换手一次。

![任务列表及从 Codex 切换到 Gemini 的执行记录](docs/images/task-history.png)

**桌面聊天** · 单独开启或关闭每条会话的接力。选中原会话可查看接手方的回复和新会话编号。

![桌面聊天页，显示自动接力状态和 Gemini 的续答](docs/images/desktop-chat.png)

</details>

## 快速开始

准备 Windows、带 Tkinter 的 Python 3.9 或更新版本，以及已通过订阅账号登录的 [Codex CLI](https://learn.chatgpt.com/docs/cli) 和 [Antigravity CLI](https://antigravity.google/docs/getting-started/?app=antigravity&tab=cli)。程序只使用 Python 标准库。已测试的环境为 Python 3.9、Codex CLI 0.180.0-alpha.5 系列和 agy 1.6.3。

在 PowerShell 中运行以下命令。也可以下载仓库 ZIP，解压后从项目根目录执行最后两行。

```powershell
git clone https://github.com/raincury1223-ui/AI-RELAY.git
Set-Location AI-RELAY
python -B -m unittest discover -v
python -B panel.py
```

打开面板后，侧栏会分别查询两端的剩余额度和重置时间。显示的是各端可用窗口中的最低余量。面板可见时默认每 5 分钟刷新一次，可以在侧栏关闭自动刷新，设置会保存在本机。如果找不到 CLI，可通过环境变量 `AI_RELAY_CODEX_BIN` / `AI_RELAY_AGY_BIN` 指定可执行文件路径（或将 `codex.exe` 完整路径写入项目根目录的 `codex.path`）。用 `agy models` 确认账号可用的模型：适配器默认使用 `gemini-4-neon-high`，也可以通过环境变量 `AI_RELAY_GEMINI_MODEL`（如设为 `gemini-4-hydrogen`）或在任务 JSON 中设置 `"gemini_model"` 按需切换。

## 两种接力方式

### 托管任务

1. 打开 **新建任务**，点击 **填入示例**、自行填写步骤（某行可用 `[文件名]` 前缀单独指定该步输出文件，例如 `[test_kit.py] 编写单测`），点击 **导出 JSON** 保存模板，或点击 **导入 JSON 任务** 直接加载多文件复杂任务（如 [`examples/kinetics_pipeline.json`](examples/kinetics_pipeline.json)）。输入文件可选，支持 UTF-8 文本和代码。
2. 在 **最终必须包含** 中填写要核对的词语，多项用 `|` 分隔。确认允许两端处理这些文本后，点击 **开始托管**。
3. 在 **任务与结果** 中按目标、编号或状态查找任务。点击 **预览快照** 可切换查看和复制任一已验收步骤，即使任务已暂停也能使用；点击 **删除记录** 可安全清理已完成或已暂停的本地历史任务。点击 **查看结果** 打开产物目录，审阅后自行合入原项目。

#### 接力策略

| 面板选项 | JSON 示例 | 工作方式 |
| --- | --- | --- |
| 首发模型 | `"first": "auto"` | 面板默认在派单前重新查两端额度，优先选已知剩余比例更高的一端，平局选 Codex。首次选择不计换手次数。可手动指定 `codex` 或 `gemini`。 |
| 预警线 | `"threshold": 0.1` | 以 10% 为例，当前端触线且另一端高于 10% 时，在步骤间换手。 |
| 最多换手 | `"max_handoffs": 4` | 可设置 0–16 次。需要换手但次数已用完时暂停。 |
| 自动重试 | `"auto_repair": true` | 默认关闭。开启后，每步出现格式或验收错误时可额外请求一次，会消耗额度。 |

自动首发时，如果没有可确认的正余量，两端均耗尽则等待，否则暂停。重试时沿用最近通过验收的输入，不转发失败草稿。开启自动重试后，请求会附带当前步骤的 `contains`、`not_contains` 和 `min_chars` 要求，`exact` 和 `regex` 留在本地检查。

每步给出一个文件的完整新版本。调度器保存通过检查的快照，接手方从最近的有效版本继续。程序支持检查非空、最小字数、必须包含（`contains`）、禁止包含（`not_contains`，如禁用 `TODO`）、多行正则（`regex`）和精确匹配（`exact`），并对 Python 和 JSON 自动做语法检查。程序不会运行生成的代码。面板新建任务的 **上下文** 默认为 256 KB，可选 64、128、256 或 512 KB。直接导入的 JSON 仍按 `max_bytes` 设置，未指定时为 64,000 字节，最大 512,000 字节。此限制用于任务定义、单次请求和单次输出。请求过长时，调度器先精简步骤记录并压缩 JSON 排版。如果仍然超限，任务暂停，输入文件不会被截断。

步骤之间会重新检查可用额度。若执行中明确耗尽，另一端可重跑未完成的步骤。两端都耗尽时等待复查。普通 429 会有限重试，登录、审批或超时问题会暂停任务。

### 桌面聊天

在 **桌面聊天** 中选择一条会话，点击 **开启自动接力** 并确认共享范围。开关默认关闭。只有新回合因订阅额度耗尽而失败、源端查询确认耗尽且目标端仍有额度时，才会派单。

在对话页按标题或编号搜索，或勾选 **只看已开启**。已授权会话置顶，超出最近列表的会话仍可按编号关闭。对话页可见时每分钟更新列表。

#### 接力上下文

选中对话，点击 **接力上下文**，选择历史范围，按需填写固定备注。点击 **本地预览** 可以检查当前选中的文字和字节数，预览不会调用模型，也不会自动开启接力。确认保存后只对这条会话生效。已授权的旧会话保留标准范围。

| 历史范围 | 最多消息数 | 对话正文上限 |
| --- | ---: | ---: |
| 标准（默认） | 8 | 24 KB |
| 加长 | 32 | 96 KB |
| 超长 | 96 | 240 KB |

![接力上下文设置和本地预览](docs/images/context.png)

- 用户和助手消息分别计数。派单前重新读取对话，优先保留最新用户请求，按完整消息回溯。单条请求超限、命中敏感信息筛查或回合已变化时不会派单。
- **固定备注** 最多 4,096 字节，以明文保存在本机，每次接力都会附上。可写入项目目标或重要术语。另有最多 4,096 字节的回合备注，只有回合编号匹配时才会发送。
- 1 KB 按 1,000 个 UTF-8 字节计算。实际条数还取决于可读取的记录、序列化开销和完整请求上限（262,144 字节）。这些选项调整交给接手方的文字量，模型自身的上下文窗口和配额仍由服务商决定。

附件、工具日志和项目文件不在交接范围内。接手方新建独立会话，原窗口不会插入回复。Codex 结果保存在 Codex 历史中，Gemini 结果保存在 Antigravity CLI 历史中，均可从面板查看。

## 后台运行与隐私

面板运行期间每 30 秒检查监听进程是否持有运行锁。如果进程退出且仍有已授权会话，面板会尝试重新启动监听。关闭面板后，后台任务和已开启的监听仍可运行，面板的自动恢复检查随之停止。重新登录 Windows 后可运行 `pythonw -B desktop.py monitor` 恢复监听。没有启用的会话时，监听进程会退出。

需要登录时自动启动监听和接收 Antigravity 的 Stop 事件时，在固定位置的项目目录运行以下命令。

```powershell
python -B setup_desktop.py
python -B setup_desktop.py --status
```

脚本会保留其他配置，遇到同名条目会停止。移除集成时，直接运行一键卸载命令即可自动清理 `hooks.json` 中的 `ai-relay-desktop` 条目与 Windows 启动目录快捷方式：

```powershell
python -B setup_desktop.py --uninstall
```

任务和会话记录保存在 `%LOCALAPPDATA%\AI-Relay`，其中包含明文输入与答复。只提交允许两家服务处理的内容。自动筛查只能识别部分常见的敏感信息。

## 测试与命令行

离线测试覆盖额度识别、重复派单、检查点恢复和 Windows 子进程管理。双向接力测试使用真实模型调用和模拟限额信号。真实订阅耗尽时的桌面自动触发仍待验证。运行 `live_check.py` 或 `desktop_check.py` 会消耗额度并创建测试会话。

可选的 `python -B desktop_check.py --long-context` 会向两端各发送一次真实请求。测试使用 95 条合成消息（约 104 KB，含空格填充）和模拟中断，检查两端能否结合第一条消息与固定备注作答。此测试只验证传输和指定信息的提取。

<details>
<summary>用命令行提交一个两步计算任务</summary>

将以下 JSON 保存为 `task.json`。提交即允许两端处理这些文本。

```json
{
  "first": "codex",
  "policy": "local_only",
  "goal": "分步计算，结果只写数字",
  "inputs": {"start.txt": "12"},
  "steps": [
    {"file": "number.txt", "instruction": "把 start.txt 中的数字加 3", "exact": "15"},
    {"file": "number.txt", "instruction": "把 number.txt 中的数字乘 2", "exact": "30"}
  ]
}
```

运行 `python -B worker.py submit task.json`，在返回的目录中查看 `STATE.json` 和 `result/number.txt`（预期结果为 `30`）。此外还支持 `python -B worker.py probe`（单次查双端额度）、`python -B worker.py list`（列出历史任务）、`python -B worker.py pause <id>`、`python -B worker.py resume <id>`、`python -B worker.py delete <id>`、`python -B worker.py clean`（批量清理已完成记录），或直接提交 6 步长任务示例 `python -B worker.py submit examples/kinetics_pipeline.json`。

</details>

[Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Antigravity Hooks](https://antigravity.google/docs/hooks/) · [Antigravity 额度](https://antigravity.google/docs/cli/commands/usage/)

本项目采用 [MIT 许可证](LICENSE)。
