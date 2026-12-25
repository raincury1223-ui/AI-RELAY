import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import desktop as d
from relay import load


def start_monitor():
    tail = ["-B", str(Path(d.__file__).resolve()), "monitor"]
    if os.name == "nt":
        exe = Path(sys.executable).with_name("pythonw.exe")
        if not exe.is_file():
            exe = Path(sys.executable)
        return subprocess.Popen(
            [str(exe)] + tail,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return subprocess.Popen(
        [sys.executable] + tail,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class Chats:
    def __init__(self, panel):
        self.panel = panel
        self.root = panel.r
        self.tab = tk.Frame(panel.note, bg="white", padx=16, pady=10)
        panel.note.add(self.tab, text="桌面聊天")
        self.rows = {}
        self.status = tk.StringVar(value="选择会话，开启后监听新的额度中断。")
        bar = tk.Frame(self.tab, bg="white")
        bar.pack(fill="x")
        self.toggle = tk.Button(
            bar,
            text="开启自动接力",
            command=self.switch,
            bg="#006f65",
            fg="white",
            padx=10,
            pady=5,
            relief="flat",
        )
        self.toggle.pack(side="right")
        tk.Button(
            bar, text="刷新列表", command=self.refresh, padx=10, pady=5, relief="flat"
        ).pack(side="right", padx=8)
        tk.Button(
            bar,
            text="复制续答",
            command=self.copy_answer,
            padx=10,
            pady=5,
            relief="flat",
        ).pack(side="right")
        tk.Label(
            bar,
            text="按会话授权  ·  仅发送最近的用户与助手文字",
            bg="white",
            fg="#163746",
            font=("Microsoft YaHei UI", 10),
        ).pack(side="left")
        self.tree = ttk.Treeview(
            self.tab,
            columns=("source", "title", "id", "state"),
            show="headings",
            height=6,
            selectmode="browse",
        )
        for k, title, width in [
            ("source", "来源", 80),
            ("title", "对话", 280),
            ("id", "会话编号", 200),
            ("state", "自动接力", 115),
        ]:
            self.tree.heading(k, text=title)
            self.tree.column(k, width=width, stretch=k in ("title", "id"))
        sc = ttk.Scrollbar(self.tab, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sc.set)
        sc.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True, pady=8)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.update())
        self.info = tk.Label(
            self.tab,
            textvariable=self.status,
            bg="white",
            fg="#506778",
            wraplength=790,
            justify="left",
            anchor="w",
        )
        self.info.pack(fill="x")
        self.answer = tk.Text(
            self.tab,
            wrap="word",
            height=6,
            font=("Microsoft YaHei UI", 10),
            bg="#eff4f5",
            fg="#163746",
            padx=9,
            pady=7,
            relief="flat",
            state="disabled",
        )
        self.answer.pack(fill="both", expand=True, pady=8)
        self.last = None
        self.busy = False
        self.panel.note.bind("<<NotebookTabChanged>>", self.open_tab, add="+")

    def open_tab(self, event):
        if self.panel.note.select() == str(self.tab) and not self.rows:
            self.refresh()

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        self.status.set("正在读取本机会话列表…")

        def work():
            try:
                rows = d.list_chats()
                self.root.after(0, self.display, rows)
            except Exception:
                self.root.after(0, self.display, [])

        threading.Thread(target=work, daemon=True).start()

    def display(self, rows):
        self.busy = False
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for source, ident, title in rows:
            key = source + "-" + ident
            if key in self.rows:
                continue
            self.rows[key] = (source, ident)
            self.tree.insert(
                "", "end", iid=key, values=(d.NAMES[source], title[:60], ident, "关闭")
            )
        if selected and selected[0] in self.rows:
            self.tree.selection_set(selected[0])
        self.status.set(
            "选择会话，开启后监听新的额度中断。" if rows else "暂无可用会话，请刷新。"
        )
        self.last = None
        self.update()

    def switch(self):
        if not self.tree.selection():
            return
        source, ident = self.rows[self.tree.selection()[0]]
        folder = d.path_for(source, ident)
        if (folder / "enabled").exists():
            d.disable(source, ident)
            self.update()
            return
        if not messagebox.askyesno(
            "启用自动接力",
            f"将这条 {d.NAMES[source]} 会话的最近文字交给 {d.NAMES[d.OTHER[source]]} 续答？\n\n{ident}\n\n仅在明确的订阅额度中断后发送，最多 8 条文字消息。结果显示在本面板。",
        ):
            return
        self.toggle.config(state="disabled")

        def work():
            try:
                d.enable(source, ident)
                start_monitor()
                message = ""
            except Exception as ex:
                message = "开启失败 · " + getattr(ex, "kind", type(ex).__name__)
            self.root.after(0, self.switched, message)

        threading.Thread(target=work, daemon=True).start()

    def switched(self, message):
        self.toggle.config(state="normal")
        self.update()
        if message:
            messagebox.showwarning("AI Relay", message)

    def update(self):
        for key, (source, ident) in self.rows.items():
            folder = d.path_for(source, ident)
            flag = (folder / "enabled").exists()
            try:
                state = (
                    load(folder / "state.json")
                    if (folder / "state.json").exists()
                    else {}
                )
                warning = (
                    (folder / "warning").read_text(encoding="utf8")
                    if (folder / "warning").exists()
                    else ""
                )
            except OSError:
                continue
            status = state.get("status", "")
            desc = {
                "watching": "监听中",
                "sending": "正在接手",
                "paused": "已暂停",
                "done": "已接手",
            }.get(status, "关闭")
            if warning:
                desc = "待确认"
            if not flag:
                desc = "关闭"
            self.tree.set(key, "state", desc)
            if self.tree.selection() != (key,):
                continue
            self.toggle.config(text="关闭自动接力" if flag else "开启自动接力")
            detail = ident + "  ·  " + desc
            if state.get("target_id"):
                detail += (
                    "\n"
                    + d.NAMES[state["target"]]
                    + (" CLI" if state["target"] == "gemini" else "")
                    + "  "
                    + state["target_id"]
                )
            if warning or state.get("reason"):
                reason = warning or state["reason"]
                detail += "  ·  " + {"dispatch_interrupted":"派单中断，请核对目标会话"}.get(reason,reason)
            self.status.set(detail)
            answer = state.get("answer", "")
            if self.last != (key, answer):
                self.last = (key, answer)
                self.answer.config(state="normal")
                self.answer.delete("1.0", "end")
                self.answer.insert("1.0", answer)
                self.answer.config(state="disabled")

    def copy_answer(self):
        text = self.answer.get("1.0", "end-1c").strip()
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.set("已将续答内容复制到剪贴板。")

    def tick(self):
        self.update()
