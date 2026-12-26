"""Workspace scope editor and explicit diff review."""

import os
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

import desktop as d
import workspace as ws
from relay import Fault, load, sha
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
    "workspace_changes": "未发现可导入的 Git 源码变更，请改用「导入 Git 清单」或手动选择。",
    "workspace_new": "仅可预留项目根目录下的新 Python 模块名，例如 pricing.py，不能是测试或启动脚本。",
    "workspace_subset": "所选组合未通过复测，未写入。请在副本目录查看 selection.txt。",
    "workspace_ack": "Gemini 未确认收到完整分段，已暂停。",
    "workspace_session": "接手会话发生变化，已暂停。",
    "repair_limit": "自动修复已达上限，测试仍未通过",
    "repair_unchanged": "修复未产生新改动，已暂停",
    "workspace_tests_reduced": "复测执行的用例减少，已暂停",
    "workspace_conflict": "项目文件有其他改动，请比较原件和副本。",
    "workspace_scope": f"至少添加一个可修改的文件，文件总数不能超过 {ws.LIMIT}。",
    "workspace_asset": "PNG 或 ICO 文件头无效。",
    "workspace_git": "无法读取 Git 跟踪清单，请确认所选目录属于 Git 仓库。",
    "workspace_readonly": "图片、图标、LICENSE 和 .gitignore 只能设为只读。",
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
            for key in ("editable", "reference", "create")
            for name in config.get(key, [])
        }
        self.tests = tk.BooleanVar(value=config.get("tests", False))
        self.repair = tk.BooleanVar(value=config.get("auto_repair", False))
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
            self.review_button = left(button(footer, "差异与测试结果", self.review))
        top = card(body, pad=(15, 12))
        line = row(top)
        left(button(line, "选择项目目录", self.pick))
        right(button(line, "导入 Git 清单", self.import_git), 0)
        right(button(line, "导入变更与测试", self.import_changed), 8)
        self.path = left(label(line, "", 14, INK, True))
        line = row(top, (10, 0))
        left(button(line, "添加可改文件", lambda: self.add("editable")))
        left(button(line, "添加只读文件", lambda: self.add("reference")))
        left(button(line, "预留新模块", self.reserve))
        left(button(line, "移除", self.remove))
        line = row(top, (8, 0))
        left(check(line, "在 Windows 容器中运行 unittest", self.tests, self.sync_tests))
        self.repair_button = right(
            check(line, f"失败后自动修复并复测，最多 {ws.MAX_REPAIRS} 轮", self.repair),
            0,
        )
        self.sync_tests()
        main = card(body, expand=True, pady=(12, 0), pad=(15, 12))
        line = row(main)
        self.count = left(label(line, "", 14, BLUE, True))
        right(label(line, "派单前读取磁盘上的最新内容", 13, MUTED), 0)
        self.tree = table(
            main,
            [
                ("name", "  项目相对路径", 0),
                ("mode", "授权范围", 104),
                ("bytes", "字节", 122),
            ],
        )
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.display())
        self.preview = reader(main)
        self.preview.configure(font=("Consolas", -14), wrap="char", spacing3=0)
        self.status = label(main, "", 13, MUTED)
        self.status.pack(anchor="w", pady=(8, 0))
        self.refresh()

    def sync_tests(self):
        if not self.tests.get():
            self.repair.set(False)
        self.repair_button.config(state="normal" if self.tests.get() else "disabled")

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

    def import_changed(self):
        if not self.root:
            self.pick()
        if not self.root:
            return
        try:
            cfg = ws.changed_scope(self.root, self.tests.get())
            ws.snapshot(cfg)
            self.files = {
                name: mode for mode in ("editable", "reference") for name in cfg[mode]
            }
            self.refresh()
            self.status.config(
                text="已按 Git 变更与关联单测收敛清单，请检查授权范围并保存后生效。"
            )
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)

    def import_git(self):
        if not self.root:
            self.pick()
        if not self.root:
            return
        try:
            cfg = ws.tracked_scope(self.root)
            ws.snapshot(cfg)
            self.files = {
                name: mode for mode in ("editable", "reference") for name in cfg[mode]
            }
            self.refresh()
            self.status.config(
                text="已载入 Git 跟踪清单，请检查授权范围。保存后生效，新增文件须重新导入。"
            )
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)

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
                ws.read_project_file(Path(self.root) / key)
                if mode == "editable" and (
                    ws.is_asset(key) or Path(key).name in ws.SPECIAL
                ):
                    raise Fault("workspace_readonly")
                if mode == "editable" and ws.is_test(key):
                    raise Fault("workspace_tests")
                updated[key] = mode
            self.files = updated
            self.refresh()
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)

    def reserve(self):
        if not self.root:
            self.pick()
        if not self.root:
            return
        name = simpledialog.askstring(
            "预留新模块",
            "输入项目根目录下尚不存在的文件名，例如 pricing.py。\n须开启单测并添加只读测试。保存授权后，接手方才可在副本中新建此文件。",
            parent=self.win,
        )
        if not name:
            return
        try:
            key = ws.new_module(self.root, name.strip())
            self.files[key] = "create"
            self.tests.set(True)
            self.sync_tests()
            self.refresh()
            self.tree.selection_set(key)
            self.tree.see(key)
        except (OSError, ValueError, Fault) as exc:
            self.error(exc)

    def remove(self):
        for key in self.tree.selection():
            self.files.pop(key, None)
        self.refresh()

    def refresh(self):
        self.path.config(
            text=(self.root if len(self.root) < 45 else "…" + self.root[-43:])
            or "选择一个本地项目，再指定可修改和只读的文件"
        )
        self.tree.delete(*self.tree.get_children())
        self.contents = {}
        total = assets = 0
        for key, mode in self.files.items():
            try:
                if mode == "create":
                    ws.new_module(self.root, key)
                    text = ""
                else:
                    text = ws.read_project_file(Path(self.root) / ws.path_name(key))
                    self.contents[key] = text
                if isinstance(text, bytes):
                    size = len(text)
                    assets += size
                else:
                    size = len(text.encode())
                    total += size
            except (OSError, ValueError, Fault):
                size = "不可读取"
            edit = mode == "editable"
            self.tree.insert(
                "",
                "end",
                iid=key,
                values=(
                    "  " + key,
                    "允许新建"
                    if mode == "create"
                    else "可修改"
                    if edit
                    else ("本地资源" if ws.is_asset(key) else "只读"),
                    size,
                ),
                tags=("active" if edit else "good",),
            )
        self.count.config(
            text=f"{len(self.files)} / {ws.LIMIT} 项   ·   文本 {total / 1000:.1f} / {ws.BUDGET // 1000} KB   ·   资源 {assets / 1048576:.2f} / {ws.ASSET_BUDGET // 1048576} MiB"
        )
        if self.files:
            self.tree.selection_set(next(iter(self.files)))
        self.display()
        self.status.config(
            text="测试文件 test*.py 请设为只读。未勾选单测时，仅检查文件范围及适用的 Python / JSON 语法。"
        )

    def display(self):
        keys = self.tree.selection()
        if keys and self.files.get(keys[0]) == "create":
            replace_text(
                self.preview,
                "预留文件名，尚未写入磁盘。只有在副本通过测试且你确认合入后才会创建。",
            )
            return
        if keys and isinstance(self.contents.get(keys[0]), bytes):
            info = ws.asset_info(self.contents[keys[0]])
            replace_text(
                self.preview,
                f"本地只读资源  ·  {keys[0]}\n\n接力副本保留原文件。仅向模型发送相对路径、大小和校验值。\n\n{info['bytes']:,} 字节\nSHA-256  {info['sha256']}",
            )
            return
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
                self.repair.get(),
                create=[n for n, m in self.files.items() if m == "create"],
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
            if cfg.get("create"):
                note += "\n允许新建并在合入后共享以下模块：" + ", ".join(cfg["create"])
            if self.state.get("fallback"):
                note += "\n更换项目、文件范围或单测开关会关闭第三方兜底，需重新授权。"
            if cfg["auto_repair"]:
                note += f"\n允许将筛查后的失败用例、异常摘要和项目行号发回同一接手会话，最多再调用 {ws.MAX_REPAIRS} 次，消耗额外额度。"
            if not messagebox.askyesno(
                "确认工作环境接力",
                f"{self.root}\n\n可修改 {len(cfg['editable'])} 个文件，只读 {len(cfg['reference'])} 个文件。\n每次接力都将所选文本文件的最新内容及待合入改动交给接手方，包含连续接力。PNG 和 ICO 仅共享路径、大小和校验值。{note}\n\n大型项目发往 Gemini 时将分批交接，可能消耗更多额度。文件与结果以明文保存在本机。更换范围会重置待合入的版本。确认保存？",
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
            history = self.state.get("workspace_history", [])
            if len(history) > 1 and history[-1] == attempt:
                prior = []
                for n, key in enumerate(history[:-1]):
                    lines = (
                        (ws.artifact(self.folder, key) / "checks.txt")
                        .read_text(encoding="utf8")
                        .strip()
                        .splitlines()
                    )
                    prior.append(
                        f"第 {n + 1} 次检查    " + (lines[-1] if lines else "未通过")
                    )
                log = (
                    "\n".join(prior)
                    + f"\n自动修复 {len(history) - 1} 轮    ·    最后一次检查\n\n"
                    + log
                )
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
                    live, proposed, diff = ws.review(self.folder, self.state)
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

        def refresh_result(message):
            close()
            self.state = load(self.folder / "state.json")
            self.files = {
                n: key
                for key in ("editable", "reference", "create")
                for n in self.state["workspace"].get(key, [])
            }
            self.refresh()
            self.status.config(text=message, fg=TEAL)
            self.chats.update()

        def discard():
            if not messagebox.askyesno(
                "丢弃本轮副本",
                "取消这次待合入改动？已写入的文件不会回滚，历史记录按保留规则清理。",
                parent=w,
            ):
                return
            try:
                ws.discard(self.folder, self.token, attempt)
            except (OSError, ValueError, Fault) as exc:
                self.error(exc)
                return
            refresh_result("已丢弃本轮副本，项目授权保留。")
            if not self.state.get("workspace_attempt"):
                self.review_button.pack_forget()

        def merge():
            chosen = [paths[i] for i in listing.curselection()]
            if not chosen:
                return messagebox.showinfo("合入项目", "请至少选择一个文件。", parent=w)
            if not messagebox.askyesno(
                "确认合入",
                f"将以下 {len(chosen)} 个文件写回项目，已存在的文件会先备份。未选改动将继续保留。\n\n"
                + "\n".join(chosen[:12])
                + ("…" if len(chosen) > 12 else ""),
                parent=w,
            ):
                return
            action.config(state="disabled", text="正在验证…")
            drop.config(state="disabled")
            w.protocol("WM_DELETE_WINDOW", lambda: None)

            def done(result):
                if not w.winfo_exists():
                    return
                if isinstance(result, Exception):
                    action.config(state="normal", text="合入所选")
                    drop.config(state="normal")
                    w.protocol("WM_DELETE_WINDOW", close)
                    self.error(result)
                    return
                refresh_result(
                    f"已合入 {result} 个文件，剩余 {len(paths) - result} 个待审阅。"
                )

            def work():
                try:
                    result = ws.apply_review(
                        self.folder, self.token, record, sha(diff), chosen
                    )
                except Exception as exc:
                    result = exc
                self.chats.panel.q.put((done, result))

            threading.Thread(target=work, daemon=True).start()

        w.protocol("WM_DELETE_WINDOW", close)
        body = card(w, expand=True, padx=16, pady=16)
        bar = row(body)
        left(label(bar, status, 15, TEAL if ready else AMBER, True))
        if self.state.get("workspace_merged") != attempt:
            drop = right(button(bar, "丢弃本轮副本", discard))
        if ready:
            action = right(button(bar, "合入所选", merge, True), 0)
            paths = [k for k in proposed if proposed[k] != live.get(k)]
            tools = row(body, (10, 4))
            summary = left(label(tools, "", 13, MUTED))
            box = row(body)
            listing = tk.Listbox(
                box,
                selectmode="multiple",
                exportselection=False,
                height=min(len(paths), 5),
                bd=0,
                highlightthickness=0,
                selectbackground="#e3edff",
                selectforeground=BLUE,
            )
            scroll = tk.Scrollbar(box, command=listing.yview)
            scroll.pack(side="right", fill="y")
            listing.config(yscrollcommand=scroll.set)
            listing.pack(fill="x", expand=True)

            def update(event=None):
                selected = set(listing.curselection())
                summary.config(
                    text=f"已选 {len(selected)} / {len(paths)}    ·    点击切换，部分合入按授权复测"
                )
                action.config(state="normal" if selected else "disabled")

            for key in paths:
                listing.insert(
                    "end", ("  修改    " if key in live else "  新建    ") + key
                )
            listing.bind("<<ListboxSelect>>", update)

            def select(all_files):
                (listing.select_set if all_files else listing.select_clear)(0, "end")
                update()

            right(button(tools, "全选", lambda: select(True)))
            right(button(tools, "清空选择", lambda: select(False)))
            select(True)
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
