"""Explicit file selection and local text diffs. No repository scans or commands."""

import difflib
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

from relay import Fault, check, encode, read_input
from ui import (
    BG,
    MUTED,
    button,
    card,
    combo,
    heading,
    label,
    left,
    reader,
    replace_text,
    right,
    row,
)


def difference(old, new, limit):
    old, new = Path(old), Path(new)
    before, after = [read_input(path, max_bytes=limit) for path in (old, new)]
    text = "\n".join(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile="before/" + old.name,
            tofile="after/" + new.name,
            lineterm="",
        )
    )
    if not text:
        raise Fault("unchanged")
    return check(text, max_bytes=limit)


class ProjectWindow:
    def __init__(self, panel):
        self.panel = panel
        self.files = panel.files.copy()
        self.limit = panel.max_bytes()
        w = self.win = tk.Toplevel(panel.r, bg=BG)
        w.geometry("740x580")
        w.minsize(650, 460)
        w.title("AI Relay  ·  项目资料")
        w.transient(panel.r)
        w.grab_set()
        w.bind("<Escape>", lambda e: w.destroy())
        body = tk.Frame(w, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=16)
        heading(
            body,
            "项目资料",
            "只读取选中的文件。可添加代码、已有的测试报告，或比较两个文本版本。",
        )
        footer = tk.Frame(body, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        self.summary = left(label(footer, "", 13, MUTED))
        right(button(footer, "应用到任务", self.apply, True))
        right(button(footer, "取消", w.destroy), 0)
        main = card(body, expand=True)
        bar = row(main)
        left(button(bar, "添加文件", self.add))
        left(button(bar, "生成差异", self.diff))
        right(button(bar, "移除", self.remove))
        self.pick = combo(bar, [""], 20)
        self.pick.pack(fill="x", expand=True)
        self.pick.bind("<<ComboboxSelected>>", lambda e: self.display())
        self.text = reader(main)
        self.refresh()

    def refresh(self):
        self.pick.config(values=list(self.files) or [""])
        self.pick.current(max(0, len(self.files) - 1))
        self.display()

    def display(self):
        name = self.pick.get()
        replace_text(
            self.text,
            self.files.get(
                name,
                "尚未添加文件。生成差异时先选旧版，再选新版，只有差异文本会被加入任务。",
            ),
        )
        self.summary.config(
            text=f"{len(self.files)} 个文件   ·   输入 JSON {len(encode(self.files).encode()):,} 字节   ·   上限 {self.limit // 1000} KB"
        )

    def merge(self, items):
        updated = self.files.copy()
        names = {name.casefold() for name in updated}
        for name, text in items:
            if name.casefold() in names:
                raise Fault("duplicate")
            names.add(name.casefold())
            updated[name] = text
        check(encode(updated), max_bytes=self.limit)
        self.files = updated
        self.refresh()

    def add(self):
        paths = filedialog.askopenfilenames(
            parent=self.win, title="选择已授权的 UTF-8 代码、文档或测试报告"
        )
        try:
            self.merge(
                (Path(p).name, read_input(p, max_bytes=self.limit)) for p in paths
            )
        except (Fault, OSError, ValueError) as exc:
            self.panel.warn(exc)

    def diff(self):
        old = filedialog.askopenfilename(parent=self.win, title="选择旧版本")
        if not old:
            return
        new = filedialog.askopenfilename(parent=self.win, title="选择新版本")
        if not new:
            return
        try:
            name = next(
                f"changes-{i}.txt"
                for i in range(1, len(self.files) + 2)
                if f"changes-{i}.txt" not in self.files
            )
            self.merge([(name, difference(old, new, self.limit))])
        except (Fault, OSError, ValueError) as exc:
            self.panel.warn(exc)

    def remove(self):
        self.files.pop(self.pick.get(), None)
        self.refresh()

    def apply(self):
        self.panel.set_files(self.files)
        self.win.destroy()
