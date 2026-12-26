"""Workspace scope editor and explicit diff review."""

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import desktop as d
import workspace as ws
from relay import Fault, load, read_input, sha
from ui import (
    AMBER,
    BG,
    BLUE,
    INK,
    MUTED,
    TEAL,
    button,
    card,
    check,
    heading,
    label,
    left,
    reader,
    replace_text,
    right,
    row,
    table,
)

ERRORS = {
    "workspace_conflict": "项目文件有其他改动，请比较原件和副本。",
    "workspace_scope": "至少添加一个可修改的文件，文件总数不能超过 32。",
    "workspace_tests": "test*.py 只能设为只读。运行单测须添加只读测试文件。",
    "workspace_validation": "改动未通过语法检查",
    "workspace_test_failed": "单元测试未通过，详见工作环境",
    "workspace_response": "接手方未返回有效的代码改动",
    "workspace_denied": "改动超出授权范围，已拒绝",
    "sandbox_unavailable": "无法启动 Windows 测试容器",
    "sandbox_profile": "无法创建 Windows 测试容器，已暂停",
    "sandbox_cleanup": "Windows 测试容器清理失败，已暂停",
    "test_timeout": "单测超时，已停止",
    "path": "请先选择项目目录，文件必须位于该目录中。",
    "size": "项目文件或总请求超过上限，请缩小共享范围。",
    "changed": "会话或接力记录已变化，请重新打开。",
    "busy": "正在接力，请稍后再试。",
    "unchanged": "已合入，当前没有差异。",
    "link": "不支持链接或目录联接。",
    "sensitive": "发现疑似敏感内容，已阻止共享。",
    "filename": "不支持该文件类型或路径。",
    "snapshot": "接力副本校验失败。",
}


class WorkspaceWindow:
    def __init__(self, chats, record):
        self.chats = chats
        source, ident, enabled = record[:3]
        self.folder = d.path_for(source, ident)
        if not enabled:
            raise Fault("changed")
        self.token = (self.folder / "enabled").read_text()
        self.state = load(self.folder / "state.json")
        config = self.state.get("workspace", {})
        self.root = config.get("root", "")
        self.files = {
            name: key
            for key in ("editable", "reference")
            for name in config.get(key, [])
        }
        self.tests = tk.BooleanVar(value=config.get("tests", False))
        w = self.win = tk.Toplevel(chats.root, bg=BG)
        w.title("AI Relay  ·  工作环境接力")
        w.geometry(f"850x{min(720, w.winfo_screenheight() - 85)}")
        w.minsize(740, 570)
        w.transient(chats.root)
        w.grab_set()
        w.bind("<Escape>", lambda e: w.destroy())
        body = tk.Frame(w, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=16)
        tools = heading(
            body,
            "工作环境接力",
            f"{d.NAMES[source]}  ·  {ident[:8]}    仅共享所选文件，改动保存在独立副本。",
        )
        right(
            label(
                tools,
                "已绑定项目" if config else "尚未绑定",
                14,
                TEAL if config else MUTED,
                True,
            ),
            0,
        )
        footer = row(body, (14, 0))
        footer.pack(side="bottom")
        right(button(footer, "保存授权", self.save, True), 0)
        right(button(footer, "取消", w.destroy))
        if config:
            left(button(footer, "解除绑定", self.detach))
        if self.state.get("workspace_attempt"):
            left(button(footer, "差异与测试结果", self.review))
        top = card(body, pad=(15, 12))
        line = row(top)
        left(button(line, "选择项目目录", self.pick))
        self.path = left(label(line, "", 14, INK, True))
        line = row(top, (10, 0))
        left(button(line, "添加可改文件", lambda: self.add("editable")))
        left(button(line, "添加只读文件", lambda: self.add("reference")))
        left(button(line, "移除", self.remove))
        right(check(line, "在 Windows 容器中运行 unittest", self.tests), 0)
        main = card(body, expand=True, pady=(12, 0), pad=(15, 12))
        line = row(main)
        self.count = left(label(line, "", 14, BLUE, True))
        right(label(line, "派单前读取磁盘上的最新内容", 13, MUTED), 0)
        self.tree = table(
            main,
            [
                ("name", "  项目相对路径", 0),
                ("mode", "授权范围", 104),
                ("bytes", "UTF-8 字节", 122),
            ],
        )
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.display())
        self.preview = reader(main)
        self.preview.configure(font=("Consolas", -14), wrap="char", spacing3=0)
        self.status = label(main, "", 13, MUTED)
        self.status.pack(anchor="w", pady=(8, 0))
        self.refresh()

    def error(self, exc):
        key = getattr(exc, "kind", None)
        messagebox.showwarning(
            "工作环境接力", ERRORS.get(key, str(exc)[:220]), parent=self.win
        )

    def pick(self):
        value = filedialog.askdirectory(
            parent=self.win, mustexist=True, title="选择项目根目录"
        )
        if value and value != self.root:
            self.root = value
            self.files = {}
            self.refresh()

    def add(self, mode):
        if not self.root:
            self.pick()
        if not self.root:
            return
        selected = filedialog.askopenfilenames(
            parent=self.win, initialdir=self.root, title="选择文件，不会扫描整个目录"
        )
        updated = self.files.copy()
        try:
            for path in selected:
                key = ws.path_name(Path(path).relative_to(self.root).as_posix())
                read_input(Path(self.root) / key, max_bytes=ws.BUDGET)
                if mode == "editable" and ws.is_test(key):
                    raise Fault("workspace_tests")
                updated[key] = mode
            self.files = updated
            self.refresh()
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)

    def remove(self):
        for key in self.tree.selection():
            self.files.pop(key, None)
        self.refresh()

    def refresh(self):
        self.path.config(
            text=(self.root if len(self.root) < 68 else "…" + self.root[-66:])
            or "选择一个本地项目，再指定可修改和只读的文件"
        )
        self.tree.delete(*self.tree.get_children())
        self.contents = {}
        total = 0
        for key, mode in self.files.items():
            try:
                text = read_input(
                    Path(self.root) / ws.path_name(key), max_bytes=ws.BUDGET
                )
                self.contents[key] = text
                size = len(text.encode())
                total += size
            except (OSError, ValueError, Fault):
                size = "不可读取"
            edit = mode == "editable"
            self.tree.insert(
                "",
                "end",
                iid=key,
                values=("  " + key, "可修改" if edit else "只读", size),
                tags=("active" if edit else "good",),
            )
        self.count.config(
            text=f"共享清单    {len(self.files)} / 32    ·    {total:,} / 192,000 字节"
        )
        if self.files:
            self.tree.selection_set(next(iter(self.files)))
        self.display()
        self.status.config(
            text="测试文件 test*.py 请设为只读。未勾选单测时，仅检查文件范围及适用的 Python / JSON 语法。"
        )

    def display(self):
        keys = self.tree.selection()
        replace_text(
            self.preview,
            self.contents.get(keys[0], "文件不可用，请重新选择。")
            if keys
            else "点击上方按钮添加文件。只读文件会随请求发送，但接手方无法提交对它的改动。",
        )

    def save(self):
        try:
            if not self.root:
                raise Fault("path")
            cfg = ws.scope(
                self.root,
                [n for n, m in self.files.items() if m == "editable"],
                [n for n, m in self.files.items() if m == "reference"],
                self.tests.get(),
            )
            live = ws.snapshot(cfg)
            if live != self.contents:
                self.refresh()
                raise Fault("workspace_conflict")
            note = (
                "允许程序在 Windows AppContainer 中运行副本里的 Python 单测和生成的代码。"
                if cfg["tests"]
                else "不执行生成的代码。"
            )
            if not messagebox.askyesno(
                "确认工作环境接力",
                f"{self.root}\n\n可修改 {len(cfg['editable'])} 个文件，只读 {len(cfg['reference'])} 个文件。\n每次接力都将所选文件的最新内容及待合入改动交给接手方，包含连续接力。{note}\n\n文件与结果以明文保存在本机。更换范围会重置待合入的版本。确认保存？",
                parent=self.win,
            ):
                return
            ws.configure(self.folder, self.token, cfg)
            self.win.destroy()
            self.chats.update()
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)

    def detach(self):
        if messagebox.askyesno(
            "解除绑定",
            "后续接力将只发送聊天上下文。本地副本仍保留，待合入版本将重置。",
            parent=self.win,
        ):
            try:
                ws.configure(self.folder, self.token, None)
                self.win.destroy()
                self.chats.update()
            except (OSError, ValueError, Fault) as exc:
                self.error(exc)

    def review(self):
        try:
            attempt = self.state["workspace_attempt"]
            folder = ws.artifact(self.folder, attempt)
            report = load(folder / "report.json")
            log = (folder / "checks.txt").read_text(encoding="utf8")
            diff = (folder / "changes.diff").read_text(encoding="utf8")
            record = self.state.get("workspace_last")
            ready = False
            status = (
                "已合入项目"
                if self.state.get("workspace_merged") == attempt
                else "检查未通过，不能合入"
            )
            if report["ok"] and record and attempt == record["id"]:
                try:
                    _, _, diff = ws.review(self.folder, self.state)
                    ready = True
                    status = "检查通过，请审阅以下改动"
                except Fault as exc:
                    status = ERRORS.get(exc.kind, exc.kind)
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)
            return
        w = tk.Toplevel(self.win, bg=BG)
        w.geometry("800x600")
        w.minsize(650, 460)
        w.title("AI Relay  ·  差异与测试结果")
        w.transient(self.win)
        w.grab_set()

        def close():
            w.destroy()
            self.win.grab_set()

        def merge():
            if not messagebox.askyesno(
                "合入项目", "确认将审阅过的改动写回项目？会先备份原文件。", parent=w
            ):
                return
            try:
                count = ws.apply_review(self.folder, self.token, record, sha(diff))
            except (OSError, ValueError, Fault) as exc:
                self.error(exc)
                return
            close()
            self.state = load(self.folder / "state.json")
            self.refresh()
            self.status.config(
                text=f"已合入 {count} 个文件，备份位于接力副本目录。", fg=TEAL
            )

        w.protocol("WM_DELETE_WINDOW", close)
        body = card(w, expand=True, padx=16, pady=16)
        bar = row(body)
        left(label(bar, status, 15, TEAL if ready else AMBER, True))
        if ready:
            right(button(bar, "合入项目", merge, True), 0)
        if os.name == "nt":
            right(button(bar, "打开副本", lambda: os.startfile(folder)))
        display = reader(body)
        display.config(font=("Consolas", -14), spacing3=0)
        replace_text(display, log + "\n\n" + diff)
        for tag, color in [("+", TEAL), ("-", AMBER), ("@", BLUE)]:
            display.tag_configure(tag, foreground=color)
        for n, line in enumerate((log + "\n\n" + diff).split("\n"), 1):
            if line and line[0] in "+-@":
                display.tag_add(line[0], f"{n}.0", f"{n}.end")
