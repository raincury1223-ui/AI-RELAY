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
from tkinter import filedialog, messagebox

from activity import Activity
from chat_panel import FALLBACK_ERRORS, Chats, fallback_dialog
from engines import CODEX_EFFORTS, GEMINI_MODELS
from project_panel import ProjectWindow
from relay import (
    HOME,
    Engines,
    Fault,
    create,
    encode,
    exclusive,
    filename,
    health,
    load,
    move_run,
    parse_step_line,
    pause_run,
    read_input,
    read_snapshot,
    validate,
    write,
)
from sidebar import Sidebar
from tray import Tray
from ui import (
    BG,
    BLUE,
    FAULT_MESSAGES,
    INK,
    LINE,
    MUTED,
    WHITE,
    Surface,
    button,
    card,
    check,
    combo,
    entry,
    font,
    heading,
    label,
    left,
    reader,
    replace_text,
    right,
    row,
    style,
    table,
)
from worker import launch

LABELS = dict(
    selected="选定首发",
    repairing="自动修正",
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
WHY = {
    **FAULT_MESSAGES,
    "link": "不接受链接文件",
    "snapshot": "检查点校验失败",
    "changed": "任务记录已变化",
    "busy": "任务正在后台运行，请先暂停",
    "id": "无效的任务编号",
}


def open_folder(path):
    if os.name == "nt":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def reason(kind):
    return WHY.get(kind, FALLBACK_ERRORS.get(kind, kind))


def engine_name(name):
    if name == "fallback":
        return "第三方"
    return "自动" if name == "auto" else name.title()


OUTPUTS = (
    "result.md",
    "result.txt",
    "report.md",
    "summary.md",
    "notes.txt",
    "result.csv",
    "result.json",
    "main.py",
    "analysis.py",
    "index.html",
    "style.css",
    "app.js",
    "main.tex",
    "result.sql",
    "result.yaml",
    "result.xml",
    "result.cpp",
    "main.go",
    "main.rs",
    "Main.java",
)


def output_names(files):
    values = []
    for name in files:
        p = Path(name)
        try:
            values.append(filename(p.stem + "-result" + p.suffix))
        except Fault:
            continue
    return list(dict.fromkeys([*values, *OUTPUTS, *files]))


class Panel:
    def __init__(self, r, offline=False):
        self.r = r
        self.offline = offline
        self.files = {}
        self.tasks = {}
        self.states = {}
        self.signature = None
        self.q = queue.Queue()
        self.refreshing = set()
        self.next_refresh = 0
        self.page = 0
        self.skip_auto_select = False
        self.settings = HOME / "panel.json"
        try:
            settings = load(self.settings)
            enabled = settings.get("auto_refresh", True) is True
            notices = settings.get("notifications", True) is True
        except (OSError, ValueError, AttributeError):
            enabled = True
            notices = True
        self.auto = tk.BooleanVar(value=enabled)
        self.notices = tk.BooleanVar(value=notices)
        r.title("AI Relay  ·  双向任务接力")
        ico = Path(__file__).with_name("relay.ico")
        if os.name == "nt" and ico.is_file():
            r.iconbitmap(str(ico))
        r.configure(bg=BG)
        r.geometry(
            f"{min(1090, r.winfo_screenwidth() - 42)}x{min(770, r.winfo_screenheight() - 84)}"
        )
        r.minsize(890, 630)
        style(r)
        self.side = Sidebar(self)
        space = tk.Frame(r, bg=BG)
        space.pack(fill="both", expand=True, padx=24, pady=(22, 14))
        self.tray = Tray(r)
        self.activity = Activity(HOME, self.notify)
        self.next_scan = 0
        footer = tk.Frame(space, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        left(label(footer, "关闭面板后，后台任务和已开启的监听会继续运行。", 13, MUTED))
        if self.tray.active:
            right(button(footer, "收起到托盘", r.withdraw), 0)
            right(check(footer, "状态通知", self.notices, self.save_settings))
        else:
            right(button(footer, "退出面板", self.quit), 0)
        self.pages = [tk.Frame(space, bg=BG) for _ in range(3)]
        self.build_form(self.pages[0])
        self.build_history(self.pages[1])
        self.chats = Chats(self, self.pages[2])
        self.show(0)
        r.protocol("WM_DELETE_WINDOW", self.quit)
        self.tick()

    def show(self, index):
        self.pages[self.page].pack_forget()
        self.page = index
        self.pages[index].pack(fill="both", expand=True)
        self.side.select(index)
        if index == 1:
            self.update_tasks()
        elif index == 2 and not self.offline:
            self.chats.refresh()

    def build_form(self, new):
        tools = heading(new, "新建任务", "按顺序执行，逐步保存通过验收的版本。")
        right(button(tools, "导出 JSON", self.export_json))
        right(button(tools, "导入 JSON 任务", self.import_json))
        right(button(tools, "填入示例", self.example), 0)
        bottom = tk.Frame(new, bg=BG)
        bottom.pack(side="bottom", fill="x", pady=(14, 0))
        self.consent = tk.BooleanVar(value=False)
        right(button(bottom, "  开始托管  →  ", self.submit, True), 0)
        left(
            check(
                bottom,
                "同意将任务内容、所选文本和阶段结果交给 Codex 与 Gemini 处理",
                self.consent,
            ),
            0,
        )
        shell = Surface(new, pad=(20, 14))
        shell.pack(side="bottom", fill="x", pady=(14, 0))
        options = shell.body
        line = row(options, (0, 11))
        left(label(line, "接力策略", 16, INK, True))
        self.fallback = None
        self.extra = left(
            button(
                line,
                "第三方兜底",
                lambda: fallback_dialog(self.r, self.fallback, self.set_fallback),
            )
        )
        self.repair = tk.BooleanVar(value=False)
        right(
            check(line, "格式或验收失败时，每步自动重试一次（消耗额度）", self.repair),
            0,
        )
        line = row(options)
        left(label(line, "首发模型", 14, MUTED))
        self.first = left(combo(line, ["余量优先", "Codex", "Gemini"], 9), 12)
        left(label(line, "预警线", 14, MUTED), 6)
        self.threshold = left(
            combo(line, ["0%", "5%", "10%", "15%", "20%", "25%", "30%", "40%"], 5, 2),
            12,
        )
        left(label(line, "换手上限", 14, MUTED), 6)
        self.limit = left(combo(line, [f"{n} 次" for n in range(17)], 5, 4), 12)
        left(label(line, "上下文", 14, MUTED), 6)
        self.budget = left(
            combo(line, ["64 KB", "128 KB", "256 KB", "512 KB"], 7, 2), 0
        )
        self.budget.bind("<<ComboboxSelected>>", lambda e: self.consent.set(False))
        line2 = row(options, (9, 0))
        left(label(line2, "Codex 推理", 14, MUTED))
        self.effort = left(combo(line2, ["自动", *CODEX_EFFORTS], 7, 0), 12)
        self.effort.bind("<<ComboboxSelected>>", lambda e: self.consent.set(False))
        left(label(line2, "Gemini 模型", 14, MUTED), 6)
        self.gemini_model = left(combo(line2, ["默认", *GEMINI_MODELS], 22, 0), 0)
        self.gemini_model.config(state="normal")
        self.gemini_model.bind(
            "<<ComboboxSelected>>", lambda e: self.consent.set(False)
        )
        self.gemini_model.bind("<KeyRelease>", lambda e: self.consent.set(False))

        main = card(new, expand=True)
        line = row(main, (0, 8))
        left(label(line, "任务目标", 16, INK, True))
        self.chosen = label(line, "可选  ·  UTF-8 文本或代码", 13, MUTED)
        right(button(line, "项目资料", lambda: ProjectWindow(self)), 8)
        right(button(line, "＋  添加文件", self.pick), 8)
        self.clear_btn = right(button(line, "清空", self.clear_files), 6)
        self.clear_btn.config(state="disabled")
        right(self.chosen)
        self.goal = entry(main)
        self.goal.pack(fill="x", ipady=8)
        tail = tk.Frame(main, bg=WHITE)
        tail.pack(side="bottom", fill="x", pady=(14, 0))
        for i in range(2):
            tail.grid_columnconfigure(i, weight=1, uniform="cols")
        label(tail, "输出文件", 14, INK, True).grid(
            row=0, column=0, sticky="w", pady=(0, 7)
        )
        label(tail, "最终必须包含   ·   可选，用 | 分隔", 14, MUTED).grid(
            row=0, column=1, sticky="w", pady=(0, 7)
        )
        self.filename = combo(tail, output_names({}), 18)
        self.filename.config(state="normal", height=10)
        self.filename.bind("<<ComboboxSelected>>", lambda e: self.consent.set(False))
        self.filename.bind("<KeyRelease>", lambda e: self.consent.set(False))
        self.filename.grid(row=1, column=0, sticky="ew", padx=(0, 18), ipady=6)
        self.required = entry(tail)
        self.required.grid(row=1, column=1, sticky="ew", ipady=7)
        line = row(main, (16, 8))
        left(label(line, "执行步骤", 16, INK, True))
        left(label(line, "每行一步；可用 [文件名] 前缀指定单步文件", 13, MUTED))
        self.count = right(label(line, "0 / 32 步", 13, BLUE, True), 0)
        self.steps = tk.Text(
            main,
            height=2,
            width=12,
            wrap="word",
            font=font(15),
            fg=INK,
            bg="#fbfcff",
            padx=10,
            pady=7,
            undo=True,
            relief="flat",
            bd=0,
            spacing3=5,
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=BLUE,
        )
        self.steps.pack(fill="both", expand=True)
        self.steps.bind("<<Modified>>", self.count_steps)

    def count_steps(self, event=None):
        if self.steps.edit_modified():
            n = sum(bool(s.strip()) for s in self.steps.get("1.0", "end").splitlines())
            self.count.config(text=f"{n} / 32 步", fg=BLUE if n <= 32 else "#a44a21")
            self.steps.edit_modified(False)

    def build_history(self, page):
        tools = heading(
            page, "任务与结果", "查看每一步的执行记录，或从上次验收通过的位置继续。"
        )
        self.summary = right(label(tools, "", 14, BLUE, True), 0)
        main = card(page, expand=True)
        bar = row(main)
        left(label(bar, "查找任务", 14, INK, True))
        self.query = tk.StringVar()
        self.filter = right(
            combo(bar, ["全部状态", "进行中", "已暂停", "已完成", "已归档"], 10), 10
        )
        entry(bar, textvariable=self.query).pack(fill="x", expand=True, ipady=6)
        self.tree = table(
            main,
            [
                ("goal", "  任务目标", 0),
                ("engine", "执行端", 90),
                ("step", "已验收", 76),
                ("count", "换手", 64),
                ("status", "状态", 94),
            ],
        )
        self.query.trace_add("write", lambda *_: self.render_tasks())
        self.filter.bind("<<ComboboxSelected>>", lambda e: self.update_tasks())
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.detail())
        detail = card(page, expand=True, pady=(14, 0))
        self.info = label(detail, "选择任务查看记录", 14, INK, True, anchor="w")
        self.info.pack(fill="x")
        actions = tk.Frame(detail, bg=WHITE)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        self.actions = {}
        for name, text in [
            ("pause", "暂停派单"),
            ("resume", "继续 / 恢复"),
            ("delete", "归档"),
            ("result", "查看结果"),
            ("folder", "任务目录"),
            ("preview", "预览快照"),
        ]:
            b = button(
                actions, text, lambda key=name: self.action(key), name == "result"
            )
            self.actions[name] = b
            (left if name in ("pause", "resume", "delete") else right)(
                b, 0 if name == "preview" else 8
            )
        self.log = reader(detail)
        self.log.config(tabs=(105, 205, 320), spacing3=1)
        self.log.tag_configure("handoff", foreground=BLUE, font=font(14, True))
        self.log.tag_configure("done", foreground="#087c6a", font=font(14, True))
        self.detail()

    def example(self):
        self.clear()
        self.filename.set("result.md")
        self.goal.delete(0, "end")
        self.goal.insert(0, "为一次课堂展示准备一份中文说明")
        self.steps.delete("1.0", "end")
        self.steps.insert(
            "1.0",
            "用日常例子解释弹性模量，写 100 字左右，加上标题。\n保留解释并补充一个比较两种材料的简短例子，注明单位 GPa。",
        )
        self.required.delete(0, "end")
        self.required.insert(0, "GPa")

    def set_fallback(self, config):
        self.fallback = config
        self.extra.config(text="兜底已开启" if config else "第三方兜底")
        self.consent.set(False)

    def clear_files(self):
        # Changing only the attached files must not silently reset unrelated
        # choices such as fallback consent, effort or the Gemini model.
        self.files = {}
        self.chosen.config(text="可选  ·  UTF-8 文本或代码")
        self.consent.set(False)
        self.clear_btn.config(state="disabled")
        self.filename.configure(values=output_names({}))

    def clear(self):
        self.set_fallback(None)
        self.effort.current(0)
        self.gemini_model.set("默认")
        self.filename.configure(values=output_names({}))
        self.filename.set("result.md")
        self.clear_files()

    def pick(self):
        paths = filedialog.askopenfilenames(title="仅选择允许交给双方的 UTF-8 文本")
        if not paths:
            return
        try:
            items = {
                Path(p).name: read_input(p, max_bytes=self.max_bytes()) for p in paths
            }
            if len(items) != len(paths):
                raise Fault("duplicate")
            self.set_files(items)
        except Exception as ex:
            self.warn(ex)

    def set_files(self, items):
        if not items:
            return self.clear_files()
        self.files = items
        self.filename.configure(values=output_names(items))
        if self.filename.get() in ("", "result.md"):
            self.filename.current(0)
        self.consent.set(False)
        self.clear_btn.config(state="normal")
        self.chosen.config(text=f"{len(items)} 个文件  ·  " + ", ".join(items)[:16])

    def warn(self, ex):
        messagebox.showwarning(
            "AI Relay", reason(ex.kind) if isinstance(ex, Fault) else str(ex)[:200]
        )

    def max_bytes(self):
        return int(self.budget.get().split()[0]) * 1000

    def task(self):
        default_file = self.filename.get().strip()
        steps = [
            parse_step_line(s, default_file)
            for s in self.steps.get("1.0", "end").splitlines()
            if s.strip()
        ]
        if steps:
            required = [s.strip() for s in self.required.get().split("|") if s.strip()]
            if required:
                steps[-1]["contains"] = required
        spec = dict(
            first=("auto", "codex", "gemini")[self.first.current()],
            threshold=int(self.threshold.get().rstrip("%")) / 100,
            max_handoffs=self.limit.current(),
            max_bytes=self.max_bytes(),
            auto_repair=self.repair.get(),
            policy="local_only",
            goal=self.goal.get().strip(),
            inputs=self.files,
            steps=steps,
        )
        if self.effort.current() > 0:
            spec["codex_effort"] = self.effort.get().strip()
        gem = self.gemini_model.get().strip()
        if gem and gem != "默认":
            spec["gemini_model"] = gem
        return spec

    def export_json(self):
        try:
            spec = self.task()
            validate(spec)
        except Exception as ex:
            self.warn(ex)
            return
        path = filedialog.asksaveasfilename(
            title="导出任务 JSON 模板",
            defaultextension=".json",
            initialfile="task.json",
            filetypes=[("JSON", "*.json")],
        )
        if not path:
            return
        try:
            write(Path(path), encode(spec))
            messagebox.showinfo("AI Relay", f"已导出任务配置：\n{Path(path).name}")
        except Exception as ex:
            self.warn(ex)

    def preview(self, root, state):
        accepted = state["accepted"]
        if not accepted:
            return
        steps = self.tasks[root.name]["steps"]
        # Keep the list fixed even when the worker advances in the background.
        choices = [
            f"第 {n + 1} 步   ·   {engine_name(record['engine'])}   ·   {steps[n]['file']}"
            for n, record in enumerate(accepted)
        ]
        win = tk.Toplevel(self.r, bg=BG)
        win.title("AI Relay  ·  已验收快照")
        win.transient(self.r)
        win.geometry("730x510")
        win.minsize(500, 300)
        win.bind("<Escape>", lambda e: win.destroy())
        content = card(win, expand=True, padx=16, pady=16)
        line = row(content)
        left(label(line, "只读预览", 16, INK, True))

        def copy():
            self.r.clipboard_clear()
            self.r.clipboard_append(text.get("1.0", "end-1c"))
            copy_btn.config(text="已复制")

        copy_btn = right(button(line, "复制内容", copy, True))
        pick = combo(line, choices, 25, len(choices) - 1)
        pick.pack(fill="x", expand=True)
        text = reader(content)

        def display(event=None):
            try:
                body, _ = read_snapshot(root, accepted[pick.current()])
            except (Fault, OSError, ValueError, KeyError, TypeError):
                replace_text(text, "快照读取或校验失败。")
                copy_btn.config(state="disabled", text="复制内容")
                return
            replace_text(text, body)
            copy_btn.config(state="normal", text="复制内容")

        pick.bind("<<ComboboxSelected>>", display)
        display()

    def action(self, mode):
        if not self.tree.selection():
            return
        archived = self.filter.current() == 4
        run = HOME / "runs" / self.tree.selection()[0]
        root = run.parent / ".archive" / run.name if archived else run
        if archived and mode in ("pause", "resume"):
            return
        try:
            s = load(root / "STATE.json")
            if mode == "preview":
                self.preview(root, s)
            if mode == "pause" and s["status"] != "done":
                pause_run(root)
                self.update_tasks()
                return
            if mode == "resume" and s["status"] != "done":
                if (root / "service").is_dir():
                    try:
                        with exclusive(root / "service"):
                            pass
                    except Fault as exc:
                        if exc.kind != "busy":
                            raise
                        return messagebox.showinfo(
                            "AI Relay", "后台任务仍在运行或等待额度恢复，无需重复启动。"
                        )
                launch(root, True)
            if mode == "delete":
                move_run(run, restore=archived)
                self.tasks.pop(root.name, None)
                self.skip_auto_select = True
                self.tree.selection_remove(*self.tree.selection())
                self.update_tasks(select_default=False)
                return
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

    def submit(self):
        if not self.consent.get():
            return messagebox.showinfo("AI Relay", "请先确认本次任务的共享范围。")
        self.start(self.task(), fallback=self.fallback)

    def import_json(self):
        path = filedialog.askopenfilename(
            title="选择任务 JSON 文件", filetypes=[("JSON", "*.json")]
        )
        if not path:
            return
        try:
            spec = load(Path(path))
            validate(spec)
        except Exception as ex:
            self.warn(ex)
            return
        retry = "每步最多自动重试一次" if spec.get("auto_repair") else "关闭自动修正"
        if messagebox.askyesno(
            "确认导入并托管",
            f"允许 Codex 与 Gemini 处理此任务和其中的文本？\n\n{spec['goal'][:100]}\n"
            f"{len(spec['steps'])} 步  ·  {len(spec['inputs'])} 个输入文件  ·  {retry}\n"
            f"首发 {engine_name(spec['first'])}  ·  最多换手 {spec.get('max_handoffs', 4)} 次",
        ):
            self.start(spec)

    def start(self, spec, *, fallback=None):
        try:
            root = create(spec, fallback=fallback)
        except Exception as ex:
            self.warn(ex)
            return
        # Show the created task first: if launching the worker fails, the task
        # still exists and can be retried with "继续 / 恢复" instead of being
        # left as an invisible orphan (and a second submit creating a copy).
        self.set_fallback(None)
        self.consent.set(False)
        self.filter.current(0)
        self.query.set("")
        self.show(1)
        self.tree.selection_set(root.name)
        self.tree.see(root.name)
        try:
            launch(root)
        except Exception as ex:
            messagebox.showwarning(
                "AI Relay",
                "任务已保存，但后台启动失败：" + str(ex)[:160]
                + "\n\n请在任务列表中选择该任务并点击「继续 / 恢复」重试。",
            )

    def notify(self, message):
        if self.notices.get():
            self.tray.balloon(message)

    def save_settings(self):
        try:
            HOME.mkdir(parents=True, exist_ok=True)
            write(
                self.settings,
                encode(
                    {
                        "auto_refresh": self.auto.get(),
                        "notifications": self.notices.get(),
                    }
                ),
            )
        except OSError as exc:
            self.warn(exc)

    def toggle_auto(self):
        self.save_settings()
        if self.auto.get():
            self.refresh()

    def refresh(self):
        if self.refreshing or self.offline:
            return
        self.refreshing = set(self.side.meters)
        self.side.refresh.config(state="disabled", text="正在查询…")
        self.side.stamp.config(text="更新中")

        def work(name):
            try:
                with tempfile.TemporaryDirectory() as folder:
                    windows = Engines().probe(name, Path(folder))
                    left, reset = health(windows, time.time())
                    item = dict(
                        remaining_fraction=left, resets_at=reset, windows=windows
                    )
            except Fault as exc:
                item = dict(error=exc.kind)
            except Exception:
                item = dict(error="probe_failed")
            self.q.put((self.display_usage, {name: item}))

        for name in self.side.meters:
            threading.Thread(target=work, args=(name,), daemon=True).start()

    def display_usage(self, data):
        for name, item in data.items():
            self.refreshing.discard(name)
            self.side.meters[name].show(
                item.get("remaining_fraction"),
                item.get("resets_at"),
                reason(item.get("error", "")),
                item.get("windows", ()),
            )
        if self.refreshing:
            return
        self.side.stamp.config(text=time.strftime("%H:%M 更新"))
        self.side.refresh.config(state="normal", text="刷新额度")
        self.next_refresh = time.monotonic() + 300

    def update_tasks(self, select_default=True):
        if select_default:
            self.skip_auto_select = False
        current = {}
        base = HOME / "runs"
        if self.filter.current() == 4:
            base = base / ".archive"
        for root in sorted(base.glob("*"), reverse=True):
            if root.name.startswith("."):
                continue
            try:
                s = load(root / "STATE.json")
                if root.name not in self.tasks:
                    self.tasks[root.name] = load(root / "TASK.json")
                task = self.tasks[root.name]
                if not isinstance(task.get("goal"), str) or not task.get("steps"):
                    continue
                if not all(
                    k in s for k in ("engine", "status", "step", "switches", "events")
                ):
                    continue
                current[root.name] = (s, (root / "pause").exists())
            except (OSError, ValueError, AttributeError, TypeError):
                continue
        self.states = current
        self.render_tasks(select_default=select_default)

    def render_tasks(self, select_default=True):
        self.actions["delete"].config(
            text="还原" if self.filter.current() == 4 else "归档"
        )
        query = self.query.get().casefold().strip()
        visible = []
        count = 0
        for ident, (s, _) in self.states.items():
            task = self.tasks[ident]
            status = s["status"]
            group = {"paused": 2, "done": 3}.get(status, 1)
            count += group == 1
            if (
                self.filter.current() not in (0, group, 4)
                or query not in (task["goal"] + " " + ident).casefold()
            ):
                continue
            values = (
                "  " + task["goal"][:48],
                engine_name(s["events"][-1]["engine"] if s["events"] else s["engine"]),
                f"{s['step']} / {len(task['steps'])}",
                s["switches"],
                LABELS.get(status, status),
            )
            options = dict(
                values=values, tags=({1: "active", 2: "alert", 3: "good"}[group],)
            )
            if not self.tree.exists(ident):
                self.tree.insert("", 0, iid=ident, **options)
            else:
                self.tree.item(ident, **options)
            visible.append(ident)
        if tuple(visible) != self.tree.get_children():
            self.tree.set_children("", *visible)
        selection = self.tree.selection()
        if (
            select_default
            and visible
            and (not selection or selection[0] not in visible)
        ):
            self.tree.selection_set(visible[0])
        self.summary.config(text=f"{count} 进行中   /   共 {len(self.states)} 项")
        self.detail()

    def detail(self):
        sel = self.tree.selection()
        if sel:
            self.skip_auto_select = False
        if not sel or sel[0] not in self.states:
            self.signature = None
            self.info.config(
                text="没有匹配的任务"
                if self.states
                else "还没有任务，先在「新建任务」中填入示例。"
            )
            replace_text(self.log, "")
            for b in self.actions.values():
                b.config(state="disabled")
            return
        ident = sel[0]
        s, pending = self.states[ident]
        archived = self.filter.current() == 4
        sign = (ident, len(s["events"]), s["status"], pending, archived)
        if self.signature == sign:
            return
        self.signature = sign
        status = s["status"]
        for key, b in self.actions.items():
            active = {
                "result": status == "done",
                "pause": not archived
                and status not in ("done", "paused")
                and not pending,
                "resume": not archived and status != "done",
                "delete": status in ("done", "paused"),
                "folder": True,
                "preview": bool(s.get("accepted")),
            }[key]
            b.config(state="normal" if active else "disabled")
        detail = reason(s.get("reason", ""))
        if status == "waiting":
            detail += "  " + time.strftime("%m-%d %H:%M", time.localtime(s["wake"]))
        if pending and status not in ("paused", "done"):
            detail = "当前步骤结束后暂停"
        self.info.config(text="执行记录    ·    " + ident + "    " + detail)
        lines = []
        events = s["events"][-100:]
        for ev in events:
            ts = time.strftime("%H:%M:%S", time.localtime(ev["at"]))
            name = engine_name(ev["engine"])
            event = LABELS.get(ev["status"], ev["status"])
            lines.append(f"{ts}\t{name}\t{event}\t{reason(ev.get('reason', ''))}")
        replace_text(self.log, "\n".join(lines))
        for i, ev in enumerate(events, 1):
            if ev["status"] in ("handoff", "done"):
                self.log.tag_add(ev["status"], f"{i}.0", f"{i}.end")
        self.log.see("end")

    def tick(self):
        self.r.after(1500, self.tick)
        if not self.offline and time.monotonic() >= self.next_scan:
            self.next_scan = time.monotonic() + 6
            self.activity.scan()
        while not self.q.empty():
            callback, value = self.q.get_nowait()
            callback(value)
        if self.page == 1:
            self.update_tasks(select_default=not self.skip_auto_select)
        if (
            self.auto.get()
            and time.monotonic() >= self.next_refresh
            and self.r.state() in ("normal", "zoomed")
        ):
            self.refresh()
        self.chats.tick()

    def quit(self):
        self.tray.close()
        self.r.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    testing = "--self-test" in sys.argv
    if testing or "--tray" in sys.argv:
        root.withdraw()
    panel = Panel(root, offline=testing)
    if testing:
        panel.example()
        validate(panel.task())
        print("tray", panel.tray.active, "steps", len(panel.task()["steps"]))
        root.after(300, panel.quit)
    elif "--tray" in sys.argv and not panel.tray.active:
        root.deiconify()
    root.mainloop()
