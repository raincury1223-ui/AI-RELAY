import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import desktop as d
from context_panel import ContextWindow, caption
from engines import binary, fallback_endpoint
from handoff_context import DEFAULT, PROFILES
from relay import Fault, exclusive, load
from ui import (
    INK,
    MUTED,
    button,
    card,
    check,
    entry,
    heading,
    label,
    left,
    reader,
    replace_text,
    right,
    row,
    table,
)
from workspace_panel import ERRORS as WORKSPACE_ERRORS
from workspace_panel import WorkspaceWindow


def resume_command(state):
    target = state.get("target")
    ident = state.get("target_id")
    if target not in d.NAMES or not isinstance(ident, str) or not d.ID.fullmatch(ident):
        return ""
    try:
        exe = binary(target)
    except Fault:
        exe = "codex" if target == "codex" else "agy"
    args = "resume" if target == "codex" else "--conversation"
    if os.name == "nt":
        command = "& '" + exe.replace("'", "''") + "'"
    else:
        import shlex

        command = shlex.quote(exe)
    return f"{command} {args} {ident}"


FALLBACK_ERRORS = {
    "fallback": "双端额度耗尽，使用已授权的第三方接口",
    "fallback_auth": "请配置与此接口一致的地址和密钥环境变量",
    "fallback_config": "请填写有效模型和完整接口地址，远程地址仅支持 HTTPS",
    "fallback_http": "第三方接口返回错误，已停止",
    "fallback_response": "第三方接口超时或回复不完整，已停止",
    "fallback_complete": "第三方续答已保存，请查看结果后恢复监听",
}


def fallback_dialog(parent, current, save):
    w = tk.Toplevel(parent, bg="#f3f5fb")
    w.title("AI Relay  ·  第三方兜底")
    w.transient(parent)
    w.grab_set()
    body = card(w, expand=True, padx=18, pady=18)
    heading(body, "第三方兜底", "仅当 Codex 和 Gemini 均确认额度为零时使用，默认关闭。")
    enabled = tk.BooleanVar(value=bool(current))
    left(check(row(body), "允许本次任务或所选会话使用以下接口", enabled))
    fields = {}
    current = current or {}
    for key, title, default in (
        (
            "url",
            "完整 Chat Completions 地址",
            "http://127.0.0.1:11434/v1/chat/completions",
        ),
        ("model", "模型名称", ""),
    ):
        label(body, title, 14, INK, True).pack(anchor="w", pady=(14, 6))
        field = entry(body)
        field.configure(width=56)
        field.insert(0, current.get(key, default))
        field.pack(fill="x", ipady=6)
        fields[key] = field
    label(
        body,
        "将把选定上下文、文件和必要的修复摘要发送给此服务，可能产生费用。桌面续答完成后暂停监听。仅支持本机回环地址或 HTTPS。远程服务须在启动前设置 AI_RELAY_FALLBACK_URL 和 AI_RELAY_FALLBACK_KEY。请勿在地址中填写密钥。",
        13,
        MUTED,
        wraplength=468,
        justify="left",
    ).pack(anchor="w", pady=16)

    def confirm():
        config = None
        try:
            if enabled.get():
                config = {k: field.get().strip() for k, field in fields.items()}
                fallback_endpoint(config)
                if not messagebox.askyesno(
                    "确认共享范围",
                    f"允许向以下地址发送所选内容及后续更新？\n{config['url']}\n模型  {config['model']}",
                    parent=w,
                ):
                    return
            save(config)
            w.destroy()
        except (Fault, ValueError, OSError) as exc:
            reason = getattr(exc, "kind", "changed")
            messagebox.showwarning(
                "AI Relay",
                FALLBACK_ERRORS.get(reason, "配置无效或会话已变化"),
                parent=w,
            )

    bar = row(body)
    right(button(bar, "保存设置", confirm, True), 0)
    right(button(bar, "取消", w.destroy))
    return w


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


def enabled_chats():
    result = set()
    for flag in d.BASE.glob("*/enabled"):
        name, _, ident = flag.parent.name.partition("-")
        if name in d.NAMES and d.ID.fullmatch(ident) and flag.is_file():
            result.add((name, ident))
    return result


def ensure_monitor():
    """Never create a subscription. The monitor holds this lock for its lifetime."""
    active = enabled_chats()
    if not active:
        return "未开启监听"
    try:
        with exclusive(d.BASE):
            pass
    except Fault as exc:
        if exc.kind != "busy":
            raise
        return f"监听服务运行中  ·  {len(active)}"
    start_monitor()
    return "正在恢复监听…"


def pinned(rows, active):
    by_id = {(source, ident): title for source, ident, title in rows}
    for pair in sorted(active):
        by_id.setdefault(pair, "已授权的历史对话")
    return sorted(by_id.items(), key=lambda item: item[0] not in active)


class Chats:
    def __init__(self, panel, tab):
        self.panel = panel
        self.root = panel.r
        self.rows = []
        self.last = None
        self.busy = False
        self.switching = False
        self.next_check = 0
        self.next_list = 0
        tools = heading(tab, "桌面聊天", "仅在已授权的对话因订阅额度耗尽而中断时接手。")
        self.reload = right(button(tools, "刷新列表", self.refresh))
        self.project = right(button(tools, "工作环境", self.workspace_dialog))
        self.extra = right(button(tools, "第三方兜底", self.third_dialog))
        main = card(tab, expand=True)
        bar = row(main)
        left(label(bar, "查找会话", 14, INK, True))
        self.query = tk.StringVar()
        self.only = tk.BooleanVar(value=False)
        right(check(bar, "只看已开启", self.only, self.update))
        entry(bar, textvariable=self.query).pack(fill="x", expand=True, ipady=6)
        self.tree = table(
            main,
            [
                ("source", "来源", 88),
                ("title", "对话", 0),
                ("id", "会话编号", 152),
                ("state", "自动接力", 102),
            ],
        )
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.detail())
        self.query.trace_add("write", lambda *_: self.update())
        line = row(main, (4, 0))
        self.note = left(label(line, "", 13, MUTED))
        self.toggle = right(button(line, "开启自动接力", self.switch, True), 10)
        self.settings = right(button(line, "接力上下文", self.settings_dialog), 0)
        self.resume = button(line, "恢复监听", self.rearm)
        bottom = card(tab, expand=True, pady=(14, 0))
        bar = row(bottom)
        left(label(bar, "接手续答", 16, INK, True))
        self.copy = right(button(bar, "复制续答", self.copy_answer))
        self.copy_cmd = right(button(bar, "复制续聊命令", self.copy_resume))
        self.status = tk.StringVar()
        label(
            bottom,
            textvariable=self.status,
            size=13,
            color=MUTED,
            justify="left",
            anchor="w",
            wraplength=590,
        ).pack(fill="x", pady=(6, 0))
        self.answer = reader(bottom)
        self.records = {}
        self.detail()

    def refresh(self):
        if self.busy or self.panel.offline:
            return
        self.busy = True
        self.reload.config(text="读取中…", state="disabled")

        def work():
            try:
                rows = d.list_chats()
            except Exception:
                rows = None
            self.panel.q.put((self.display, rows))

        threading.Thread(target=work, daemon=True).start()

    def display(self, rows):
        self.busy = False
        self.next_list = time.monotonic() + 60
        self.reload.config(text="刷新列表", state="normal")
        if rows is not None:
            self.rows = rows
        self.update()
        if rows is None:
            self.note.config(text="读取失败，已保留本地列表")

    def update(self):
        active = enabled_chats()
        query = self.query.get().strip().casefold()
        records = {}
        for (source, ident), title in pinned(self.rows, active):
            flag = (source, ident) in active
            if (self.only.get() and not flag) or query not in (
                source + " " + title + " " + ident
            ).casefold():
                continue
            key = source + "-" + ident
            folder = d.path_for(source, ident)
            try:
                state = (
                    load(folder / "state.json")
                    if (folder / "state.json").is_file()
                    else {}
                )
                if not isinstance(state, dict) or any(
                    not isinstance(state.get(k, ""), str)
                    for k in ("status", "target", "reason", "answer")
                ):
                    raise TypeError
                warning = (
                    (folder / "warning").read_text(encoding="utf8")
                    if (folder / "warning").exists()
                    else ""
                )
            except (ValueError, OSError, TypeError):
                state, warning = {}, "本地记录读取失败"
            desc, tag = {
                "watching": ("监听中", "active"),
                "sending": ("正在接手", "active"),
                "paused": ("已暂停", "alert"),
                "done": ("已接手", "good"),
            }.get(state.get("status"), ("待确认", "alert"))
            if warning:
                desc, tag = "待确认", "alert"
            if not flag:
                desc, tag = "关闭", "off"
            records[key] = (source, ident, flag, desc, state, warning)
            options = dict(
                values=(
                    d.NAMES[source],
                    " ".join(title.split())[:60],
                    ident[:8] + "…" + ident[-6:],
                    desc,
                ),
                tags=(tag,),
            )
            if self.tree.exists(key):
                self.tree.item(key, **options)
            else:
                self.tree.insert("", "end", iid=key, **options)
        self.records = records
        if tuple(records) != self.tree.get_children():
            self.tree.set_children("", *records)
        sel = self.tree.selection()
        if records and (not sel or sel[0] not in records):
            self.tree.selection_set(next(iter(records)))
        self.note.config(
            text=f"已开启 {len(active)} 条    ·    显示 {len(records)} 条会话"
            if records
            else "没有匹配的会话"
        )
        self.detail()

    def third_dialog(self):
        selected = self.tree.selection()
        if not selected:
            return
        source, ident, enabled, _, state, _ = self.records[selected[0]]
        folder = d.path_for(source, ident)
        if not enabled or not (folder / "enabled").exists():
            return
        token = (folder / "enabled").read_text()

        def save(config):
            d.set_fallback(folder, token, config)
            self.update()

        return fallback_dialog(self.root, state.get("fallback"), save)

    def detail(self):
        selected = self.tree.selection()
        key = selected[0] if selected else None
        answer = ""
        self.command = (
            resume_command(self.records[key][4]) if key in self.records else ""
        )
        self.copy_cmd.config(state="normal" if self.command else "disabled")
        self.resume.pack_forget()
        self.extra.config(
            state="normal"
            if key in self.records and self.records[key][2]
            else "disabled",
            text="兜底已开启"
            if key in self.records and self.records[key][4].get("fallback")
            else "第三方兜底",
        )
        self.settings.config(state="normal" if key in self.records else "disabled")
        self.project.config(
            state="normal"
            if key in self.records and self.records[key][2]
            else "disabled"
        )
        if key not in self.records:
            self.toggle.config(state="disabled", text="开启自动接力")
            self.status.set("选择会话查看接力状态和续答。")
        else:
            source, ident, flag, desc, state, warning = self.records[key]
            self.toggle.config(
                text="关闭自动接力" if flag else "开启自动接力",
                state="disabled" if self.switching else "normal",
            )
            text = f"{d.NAMES[source]}    {ident}    ·    {desc}"
            if flag and state.get("status") == "paused":
                right(self.resume, 8)
            profile = state.get("profile", DEFAULT)
            if flag and isinstance(profile, str) and profile in PROFILES:
                text += "   ·   " + caption(profile).replace("   ", " ")
            target = state.get("target")
            config = state.get("workspace")
            if flag and config:
                text += (
                    "\n工作环境  ·  "
                    + str(len(config["editable"]))
                    + " 个可改文件  ·  "
                    + ("unittest" if config["tests"] else "语法检查")
                    + ("  ·  自动修复已开启" if config.get("auto_repair") else "")
                )
                if state.get("workspace_repairs"):
                    text += f"  ·  已请求 {state['workspace_repairs']} 轮修复"
            if flag and (state.get("follow") or state.get("memory")):
                text += "\n" + ("长期记忆已开启   " if state.get("memory") else "")
                if state.get("follow"):
                    current, mid = d.active_chat(state)
                    text += f"连续接力  {state.get('hops', 0)} / {d.MAX_HOPS}   ·   当前 {d.NAMES[current]}  {mid[:8]}"
            if state.get("target_id") and target in d.NAMES:
                text += f"\n→  {d.NAMES[target]}    {state['target_id']}"
                stats = state.get("context_stats")
                if isinstance(stats, dict):
                    text += f"    ·    上次 {stats.get('messages', 0)} 条"
                    if "attachment_missing" in stats:
                        text += f"  ·  图片 {stats['attachment_images']}  文本 {stats['attachment_texts']}  未完整发送 {stats['attachment_missing']}"
            reason = warning or state.get("reason")
            if reason and flag:
                text += "  ·  " + {
                    **WORKSPACE_ERRORS,
                    **FALLBACK_ERRORS,
                    "dispatch_interrupted": "派单中断，请核对目标会话",
                    "handoff_limit": "已达到连续接力上限",
                    "linked": "接手会话已有独立监听",
                    "FileNotFoundError": "会话日志暂不可用",
                    "quota_unconfirmed": "尚未确认额度耗尽",
                    "target_limit": "接手端暂无可用额度",
                    "sensitive": "含疑似敏感内容",
                    "attachment": "附件无可用内容，请检查接力上下文或补充文字",
                    "truncated": "最新请求在本地日志中被截断，请缩短后重新发送",
                    "context": "上下文超限",
                    "auth": "请登录 CLI",
                }.get(reason, reason)
            self.status.set(text)
            answer = state.get("answer", "")
        if self.last != (key, answer):
            self.last = (key, answer)
            self.copy.config(state="normal" if answer else "disabled")
            replace_text(self.answer, answer)

    def rearm(self):
        selected = self.tree.selection()
        if not selected or selected[0] not in self.records or self.switching:
            return
        source, ident = self.records[selected[0]][:2]
        if not messagebox.askyesno(
            "恢复监听",
            "请先确认接手端是否已有回复。恢复后跳过当前失败回合，重新计算接力次数，仅监听后续中断。",
        ):
            return
        self.switching = True

        def resume():
            try:
                d.rearm(source, ident)
                message = ""
            except Exception as exc:
                message = "恢复失败 · " + getattr(exc, "kind", type(exc).__name__)
            self.panel.q.put((self.switched, message))

        threading.Thread(target=resume, daemon=True).start()

    def switch(self):
        sel = self.tree.selection()
        if not sel or sel[0] not in self.records or self.switching:
            return
        source, ident, flag, *_ = self.records[sel[0]]
        if flag:
            try:
                d.disable(source, ident)
            except OSError as ex:
                self.panel.warn(ex)
            self.next_check = 0
            self.update()
            return
        self.settings_dialog()

    def workspace_dialog(self):
        selected = self.tree.selection()
        if selected and selected[0] in self.records:
            try:
                return WorkspaceWindow(self, self.records[selected[0]])
            except (OSError, Fault, ValueError) as exc:
                self.panel.warn(exc)

    def settings_dialog(self):
        selected = self.tree.selection()
        if selected and selected[0] in self.records:
            try:
                return ContextWindow(self, self.records[selected[0]])
            except OSError as exc:
                self.panel.warn(exc)

    def switched(self, message):
        self.switching = False
        self.next_check = 0
        self.update()
        if message:
            messagebox.showwarning("AI Relay", message)

    def copy_resume(self):
        if self.command:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.command)
            self.status.set(
                "已复制续聊命令，粘贴到 PowerShell 即可继续原接手会话。"
                if os.name == "nt"
                else "已复制续聊命令，请粘贴到终端。"
            )

    def copy_answer(self):
        text = self.answer.get("1.0", "end-1c").strip()
        if text:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.status.set("已将续答内容复制到剪贴板。")

    def tick(self):
        if self.panel.offline:
            return
        now = time.monotonic()
        if now >= self.next_check:
            try:
                text = ensure_monitor()
            except (Fault, OSError):
                text = "监听启动失败，稍后重试"
            self.panel.side.monitor.config(text=text)
            self.next_check = now + 30
        if self.panel.page == 2 and self.root.state() in ("normal", "zoomed"):
            if now >= self.next_list:
                self.refresh()
            self.update()
