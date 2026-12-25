"""AI Relay desktop console. Submitted tasks run independently of this window."""

import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from chat_panel import Chats
from relay import HOME, Engines, Fault, create, health, load, read_input, write
from tray import Tray
from worker import launch

DARK = "#153244"
TEAL = "#006f65"
TEXT = "#163746"
MUTE = "#506778"
BG = "#eff4f5"
LABELS = dict(
    ready="已排队",
    checking="检查额度",
    running="执行中",
    accepted="已验收",
    handoff="换手中",
    exhausted="额度耗尽",
    retry="退避重试",
    waiting="等待恢复",
    paused="已暂停",
    done="已完成",
)
WHY = dict(
    auth="需登录对应 CLI",
    sensitive="疑似含敏感信息",
    format="模型返回格式不符",
    validation="未通过验收",
    manual="用户暂停",
    timeout="调用超时",
    approval="需要审批",
    billing="需核对计费",
    interrupted="上次意外退出",
    missing_gemini="未找到 agy",
    missing_codex="未找到 Codex",
    size="文本超过大小上限",
    filename="文件名或类型不支持",
    link="不接受链接文件",
    duplicate="文件名冲突",
    snapshot="检查点校验失败",
    changed="任务记录已变化",
    unexpected_write="隔离目录出现意外写入",
    cooldown="双方等待额度恢复",
    handoff_limit="已达到换手上限",
    steps="需提供 1 至 32 步",
    goal="请填写任务目标",
)


def open_folder(path):
    if os.name == "nt":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def reason(kind):
    return WHY.get(kind, kind)


def label(host, s, font=10, fg=TEXT, bg=None, **kw):
    a = tk.Label(
        host,
        text=s,
        background=bg or host.cget("bg"),
        foreground=fg,
        font=("Microsoft YaHei UI", font),
        **kw,
    )
    return a


def button(host, s, fn, primary=False):
    return tk.Button(
        host,
        text=s,
        command=fn,
        font=("Microsoft YaHei UI", 10),
        bg=TEAL if primary else "#e2ecef",
        fg="white" if primary else TEXT,
        activebackground="#c3e1df",
        relief="flat",
        bd=0,
        cursor="hand2",
        padx=12,
        pady=6,
    )


def entry(host):
    return tk.Entry(
        host, relief="solid", bd=1, font=("Microsoft YaHei UI", 11), fg=TEXT
    )


def line(parent, bg="white"):
    f = tk.Frame(parent, bg=bg)
    f.pack(fill="x", pady=4)
    return f


def left(w):
    w.pack(side="left", padx=(0, 7))


def right(w):
    w.pack(side="right", padx=(7, 0))


class Panel:
    def __init__(self, r):
        self.r = r
        self.files = {}
        self.tasks = {}
        self.q = queue.Queue()
        self.refreshing = False
        self.signature = None
        r.title("AI Relay  ·  双向任务接力")
        ico = Path(__file__).with_name("relay.ico")
        if os.name == "nt" and ico.is_file():
            r.iconbitmap(str(ico))
        r.configure(bg=BG)
        w = min(970, r.winfo_screenwidth() - 60)
        h = min(760, r.winfo_screenheight() - 90)
        r.geometry(f"{w}x{h}")
        r.minsize(690, 500)
        bar = tk.Frame(r, bg=DARK, padx=22, pady=13)
        bar.pack(fill="x")
        left(label(bar, "AI Relay", 17, "white"))
        left(label(bar, "  /   双向任务接力", 11, "#b1d9d7"))
        right(button(bar, "刷新额度", self.refresh))
        self.usage = label(bar, "Codex   —     ·     Gemini   —", 10, "#bcf2e8")
        right(self.usage)
        style = ttk.Style(r)
        style.theme_use("clam")
        style.configure(
            "TNotebook.Tab", font=("Microsoft YaHei UI", 10), padding=(16, 6)
        )
        style.configure("Treeview", rowheight=32, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10))
        self.note = ttk.Notebook(r)
        self.note.pack(fill="both", expand=True, padx=18, pady=12)
        new = tk.Frame(self.note, bg="white", padx=18, pady=10)
        self.manage = tk.Frame(self.note, bg="white", padx=18, pady=10)
        self.note.add(new, text="新建任务")
        self.note.add(self.manage, text="任务与结果")
        self.chats = Chats(self)
        a = line(new)
        left(label(a, "任务目标", 11))
        self.goal = entry(a)
        self.goal.pack(fill="x", expand=True, ipady=5)
        b = line(new)
        left(label(b, "首选执行端"))
        self.first = ttk.Combobox(
            b,
            values=["Codex", "Gemini"],
            state="readonly",
            width=10,
            font=("Segoe UI", 11),
        )
        self.first.current(0)
        left(self.first)
        left(label(b, "   输出文件"))
        self.filename = entry(b)
        self.filename.insert(0, "result.md")
        self.filename.pack(fill="x", expand=True, ipady=4)
        c = line(new)
        left(button(c, "选取输入文件", self.pick))
        left(button(c, "清空", self.clear))
        self.chosen = label(c, "可选  ·  UTF-8 文本或代码，仅读取所选文件", 10, MUTE)
        left(self.chosen)
        label(
            new,
            "执行步骤   /   每行一步，后一步基于上一步的完整输出修改同一文件",
            10,
            MUTE,
        ).pack(anchor="w", pady=(8, 3))
        self.steps = tk.Text(
            new,
            height=5,
            wrap="word",
            font=("Microsoft YaHei UI", 11),
            fg=TEXT,
            padx=10,
            pady=8,
            undo=True,
            relief="solid",
            bd=1,
        )
        self.steps.pack(fill="both", expand=True)
        d = line(new)
        left(label(d, "最终必须包含"))
        self.required = entry(d)
        self.required.pack(fill="x", expand=True, ipady=4)
        label(
            new,
            "可留空，多项以 | 分隔。每步检查非空内容，另对 .py 和 .json 做语法检查。",
            9,
            MUTE,
        ).pack(anchor="w")
        self.consent = tk.BooleanVar(value=False)
        tk.Checkbutton(
            new,
            text="同意本任务的目标、所选文本和阶段结果可发送给 Codex 与 Gemini。",
            variable=self.consent,
            font=("Microsoft YaHei UI", 10),
            bg="white",
            fg=TEXT,
            activebackground="white",
        ).pack(anchor="w", pady=6)
        e = line(new)
        right(button(e, "开始托管", self.submit, True))
        right(button(e, "导入 JSON 任务", self.import_json))
        right(button(e, "填入示例", self.example))
        left(label(e, "剩余 10% 时预警  ·  最多换手 4 次  ·  保留原文件", 9, MUTE))
        m = self.manage
        self.tree = ttk.Treeview(
            m,
            columns=("goal", "engine", "step", "count", "status"),
            show="headings",
            selectmode="browse",
            height=6,
        )
        for k, s, width in [
            ("goal", "任务", 300),
            ("engine", "当前端", 90),
            ("step", "已验收", 75),
            ("count", "换手", 60),
            ("status", "状态", 115),
        ]:
            self.tree.column(
                k,
                width=width,
                anchor="w" if k == "goal" else "center",
                stretch=k == "goal",
            )
            self.tree.heading(k, text=s)
        sc = ttk.Scrollbar(m, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sc.set)
        self.tree.pack(fill="both", expand=True)
        self.info = label(m, "选择任务查看记录", 10, MUTE, anchor="w")
        self.info.pack(fill="x", pady=5)
        self.log = tk.Text(
            m,
            height=5,
            wrap="word",
            font=("Microsoft YaHei UI", 10),
            bg=BG,
            fg=TEXT,
            relief="flat",
            padx=8,
            pady=5,
            state="disabled",
        )
        self.log.pack(fill="both", expand=True)
        act = line(m)
        left(button(act, "暂停派单", lambda: self.action("pause")))
        left(button(act, "继续 / 恢复", lambda: self.action("resume")))
        right(button(act, "查看结果", lambda: self.action("result"), True))
        right(button(act, "任务目录", lambda: self.action("folder")))
        foot = tk.Frame(r, bg=BG, padx=18)
        foot.pack(fill="x", pady=(0, 12))
        left(label(foot, "关闭面板后，已提交的任务仍在后台运行。", 9, MUTE))
        self.tray = Tray(r)
        right(button(foot, "退出面板", self.quit))
        if self.tray.active:
            right(button(foot, "收起到托盘", r.withdraw))
        r.protocol("WM_DELETE_WINDOW", self.quit)
        self.tick()

    def example(self):
        self.goal.delete(0, "end")
        self.goal.insert(0, "为一次课堂展示准备一份中文说明")
        self.steps.delete("1.0", "end")
        self.steps.insert(
            "1.0",
            "用日常例子解释弹性模量，写 100 字左右，加上标题。\n保留解释并补充一个比较两种材料的简短例子，注明单位 GPa。",
        )
        self.required.delete(0, "end")
        self.required.insert(0, "GPa")

    def clear(self):
        self.files = {}
        self.chosen.config(text="未选择输入文件")

    def pick(self):
        paths = filedialog.askopenfilenames(title="仅选择允许交给双方的 UTF-8 文本")
        if not paths:
            return
        try:
            items = {Path(p).name: read_input(p) for p in paths}
            if len(items) != len(paths):
                raise Fault("duplicate")
            self.files = items
            self.chosen.config(
                text=str(len(items)) + " 个文件  ·  " + ", ".join(items)[:56]
            )
        except Exception as ex:
            self.warn(ex)

    def warn(self, ex):
        messagebox.showwarning(
            "AI Relay", reason(ex.kind) if isinstance(ex, Fault) else str(ex)[:200]
        )

    def task(self):
        steps = [
            dict(file=self.filename.get().strip(), instruction=s.strip())
            for s in self.steps.get("1.0", "end").splitlines()
            if s.strip()
        ]
        if steps:
            steps[-1]["contains"] = [
                s.strip() for s in self.required.get().split("|") if s.strip()
            ]
        return dict(
            first=self.first.get().lower(),
            policy="local_only",
            goal=self.goal.get().strip(),
            inputs=self.files,
            steps=steps,
        )

    def submit(self):
        if not self.consent.get():
            return messagebox.showinfo("AI Relay", "请先确认本次任务的共享范围。")
        try:
            root = create(self.task())
            launch(root)
            self.consent.set(False)
            self.note.select(self.manage)
            self.update_tasks()
            self.tree.selection_set(root.name)
            self.tree.see(root.name)
        except Exception as ex:
            self.warn(ex)

    def import_json(self):
        path = filedialog.askopenfilename(
            title="选择任务 JSON 文件（如 examples/kinetics_pipeline.json）",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            spec = load(Path(path))
            from relay import validate

            validate(spec)
            if not messagebox.askyesno(
                "确认导入并托管",
                f"确认提交该多步任务并允许 Codex 与 Gemini 处理其中内容？\n\n目标：{spec['goal'][:80]}\n步骤数：{len(spec['steps'])}",
            ):
                return
            root = create(spec)
            launch(root)
            self.note.select(self.manage)
            self.update_tasks()
            self.tree.selection_set(root.name)
            self.tree.see(root.name)
        except Exception as ex:
            self.warn(ex)

    def action(self, mode):
        if not self.tree.selection():
            return
        root = HOME / "runs" / self.tree.selection()[0]
        try:
            s = load(root / "STATE.json")
            if mode == "pause" and s["status"] != "done":
                write(root / "pause", "pause")
            if mode == "resume" and s["status"] != "done":
                launch(root, True)
            if mode == "folder":
                open_folder(root)
            if mode == "result":
                if s["status"] == "done":
                    open_folder(root / "result")
                else:
                    messagebox.showinfo(
                        "AI Relay",
                        "任务尚未完成，已验收的步骤保存在任务目录的 snapshots 中。",
                    )
        except Exception as ex:
            self.warn(ex)

    def refresh(self):
        if self.refreshing:
            return
        self.refreshing = True
        self.usage.config(text="正在读取订阅额度…")

        def work():
            ret = []
            for who in ["codex", "gemini"]:
                try:
                    with tempfile.TemporaryDirectory() as cwd:
                        vals = Engines().probe(who, Path(cwd))
                        v, _ = health(vals, time.time())
                        info = "未知" if v is None else f"{v:.0%}"
                except Fault as ex:
                    info = reason(ex.kind)
                except Exception:
                    info = "不可用"
                ret.append(who.title() + "  " + info)
            self.q.put("剩余   " + "    ·    ".join(ret))

        threading.Thread(target=work, daemon=True).start()

    def update_tasks(self):
        runs_dir = HOME / "runs"
        if not runs_dir.exists():
            return
        for root in sorted(runs_dir.glob("*")):
            try:
                s = load(root / "STATE.json")
                if root.name not in self.tasks:
                    self.tasks[root.name] = load(root / "TASK.json")
                task = self.tasks[root.name]
                values = (
                    task["goal"][:38],
                    s["engine"].title(),
                    f"{s['step']} / {len(task['steps'])}",
                    s["switches"],
                    LABELS.get(s["status"], s["status"]),
                )
                if not self.tree.exists(root.name):
                    self.tree.insert("", 0, iid=root.name, values=values)
                else:
                    self.tree.item(root.name, values=values)
                if self.tree.selection() != (root.name,):
                    continue
                sign = (root.name, len(s["events"]), (root / "pause").exists())
                if sign == self.signature:
                    continue
                self.signature = sign
                details = reason(s["reason"])
                if s["status"] == "waiting":
                    details += "  " + time.strftime(
                        "%m-%d %H:%M", time.localtime(s["wake"])
                    )
                if sign[-1] and s["status"] not in ("paused", "done"):
                    details = "当前步骤结束后暂停"
                self.info.config(text=root.name + "    " + details)
                self.log.config(state="normal")
                self.log.delete("1.0", "end")
                for ev in s["events"][-100:]:
                    self.log.insert(
                        "end",
                        time.strftime("%H:%M:%S", time.localtime(ev["at"]))
                        + "    "
                        + ev["engine"].title()
                        + "    "
                        + LABELS[ev["status"]]
                        + "   "
                        + reason(ev["reason"])
                        + "\n",
                    )
                self.log.see("end")
                self.log.config(state="disabled")
            except (OSError, KeyError, ValueError):
                continue

    def tick(self):
        self.update_tasks()
        self.chats.tick()
        if not self.q.empty():
            self.usage.config(text=self.q.get())
            self.refreshing = False
        self.r.after(1600, self.tick)

    def quit(self):
        self.tray.close()
        self.r.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    if "--self-test" in sys.argv or "--tray" in sys.argv:
        root.withdraw()
    panel = Panel(root)
    if "--self-test" in sys.argv:
        panel.example()
        from relay import validate

        validate(panel.task())
        print("tray", panel.tray.active, "steps", len(panel.task()["steps"]))
        root.after(300, panel.quit)
    elif "--tray" in sys.argv and not panel.tray.active:
        root.deiconify()
    root.mainloop()
