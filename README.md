# AI Relay

Windows 上的 Codex 与 Gemini 双向任务接力工具。通过本地调度器和两端官方 CLI 在额度不足时续接任务。Python 标准库实现，带中文桌面面板和系统托盘。

## 两种使用方式

| 功能 | 托管任务 | 桌面聊天 |
|---|---|---|
| 启用 | 在「新建任务」中提交步骤和输入文件 | 在「桌面聊天」中选择会话，单独授权 |
| 接力时机 | 步骤间剩余比例达到预警线，或执行中确认额度耗尽 | 当前回合因订阅额度耗尽失败，源端额度查询也确认耗尽 |
| 交接内容 | 已验收的文件内容和步骤摘要 | 最近最多 8 条文字消息，合计最多 24 KB |
| 查看结果 | 「任务与结果」中的输出目录 | 选中原会话，查看续答与接手会话编号 |

接手方会新建会话。Gemini 结果保存在 Antigravity CLI 历史中，Codex 结果保存在 Codex 历史中。两端的文字续答都能在 AI Relay 查看。桌面聊天模式不执行项目操作，也不传递附件或工具日志。

## 快速开始

1. 在 Windows 上安装 Python 3.9 或更新版本，包含 Tkinter。安装并登录 [Codex CLI](https://learn.chatgpt.com/docs/cli) 和 [Antigravity CLI](https://antigravity.google/docs/getting-started/?app=antigravity&tab=cli)。使用订阅登录。开发环境为 Python 3.9、Codex CLI 0.180.0-alpha.5 系列与 agy 1.6.3。
2. 下载源代码并解压。在项目根目录用 PowerShell 执行以下命令。

   ```powershell
   python -B -m unittest discover -v
   python -B panel.py
   ```

3. 点击「刷新额度」检查连接。Codex 需在 PATH 中，或在项目目录的 `codex.path` 写入可执行文件的绝对路径。Antigravity CLI 使用默认安装路径或 PATH。可用 `agy models` 确认当前适配器使用的 `gemini-4-neon-high`。
4. 在「新建任务」中点击「填入示例」，确认共享范围后开始托管。要接力桌面聊天，请选择要监听的会话并开启开关。关闭面板后，后台进程继续工作。

## 后台与 Antigravity 集成

桌面监听在启用会话时启动。重新登录 Windows 后可用 `pythonw -B desktop.py monitor` 恢复监听。没有启用的会话时会自动退出。要安装登录启动快捷方式和 Antigravity Stop 事件处理器，可在固定目录运行以下命令。脚本会保留已有配置并拒绝覆盖同名条目。

```powershell
python -B setup_desktop.py
```

安装后保持源码目录位置固定。Antigravity 通过用户级 `~/.gemini/config/hooks.json` 传递停止事件。处理器只为已启用的会话保存匹配的状态。退出监听可关闭所有会话开关。移除集成时删除该文件中的 `ai-relay-desktop` 条目及 Windows 启动目录的 `AI Relay Desktop Monitor.lnk`。

## 数据与限制

- 任务和会话记录保存在 `%LOCALAPPDATA%\AI-Relay`。本地记录含明文输入和答复。开启接力前确认这些内容可以交给两家服务。敏感信息筛查只能识别部分常见格式。
- 托管模式支持 UTF-8 文本和代码。每步返回目标文件完整内容，本地检查非空、指定文本、可选的精确匹配及 Python 或 JSON 语法。约 64 KB 的请求上限包含上下文和 JSON 开销。原件由用户自行合入。
- 默认预警线为 10%，单个托管任务最多换手 4 次。普通 429 采用有限重试。桌面模式依赖客户端保存的失败状态和额度字段，缺失或无法识别时可能无法触发。
- 测试使用模拟限额信号与真实模型调用。真实订阅耗尽的桌面自动触发仍待验证。运行 `live_check.py` 或 `desktop_check.py` 会消耗订阅额度并创建测试会话。常规单元测试可离线运行。

## 命令行示例

将以下 JSON 保存到本地 `task.json`。提交即允许两端处理这些文本。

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

运行 `python -B worker.py submit task.json`，查看返回目录下的 `STATE.json` 和 `result`。

[Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Antigravity Hooks](https://antigravity.google/docs/hooks/) · [Antigravity 额度](https://antigravity.google/docs/cli/commands/usage/)
