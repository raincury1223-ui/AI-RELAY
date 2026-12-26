"""Per-conversation sharing controls and a local preview of the actual outbound selection."""

import threading
import tkinter as tk
from tkinter import messagebox

import desktop as d
from handoff_context import DEFAULT, MAX_NOTE, PROFILES, validate_options
from ui import (
    BG,
    BLUE,
    INK,
    MUTED,
    button,
    card,
    check,
    combo,
    font,
    label,
    left,
    reader,
    replace_text,
    right,
    row,
)
from workspace_panel import ERRORS as WORKSPACE_ERRORS

ERRORS = {
    **WORKSPACE_ERRORS,
    "linked": "该会话已由另一条连续接力管理，请在原会话中调整。",
    "sensitive": "含疑似敏感内容，已阻止接力。",
    "context": "请检查最新请求是否为空、过长或缺少文字。",
    "size": "文本超过当前字节上限。",
    "attachment": "最新回合包含附件，无法接力。",
    "truncated": "最新请求在本地日志中被截断，请缩短后重新发送。",
    "changed": "会话授权已变化，请关闭窗口并重新选择。",
    "busy": "监听正在处理这条会话，请稍后重试。",
    "inflight": "已有接力在处理中。",
    "empty": "没有可读取的用户消息。",
    "checkpoint": "本回合备注格式有误。",
    "auth": "请先登录对应的 CLI。",
    "timeout": "读取会话超时，请稍后重试。",
}


def caption(profile):
    name, n, limit = PROFILES[profile]
    return f"{name}   ·   {n} 条   /   {limit // 1000} KB"


def describe(bundle):
    stats = bundle.stats
    title = f"选中 {stats['messages']} 条   ·   正文 {stats['bytes']:,} 字节   ·   请求共 {stats['prompt_bytes']:,} 字节"
    if stats["omitted"]:
        title += f"   ·   省略 {stats['omitted']} 条"
    parts = []
    if bundle.memory:
        parts.append("【长期记忆 · 用户原句】\n" + bundle.memory)
    if bundle.pinned:
        parts.append("【固定备注】\n" + bundle.pinned)
    if bundle.checkpoint:
        parts.append("【本回合备注】\n" + bundle.checkpoint)
    for role, text in bundle.messages:
        parts.append(("【用户】" if role == "user" else "【助手】") + "\n" + text)
    if bundle.project:
        title += f"   ·   {stats['workspace_files']} 个文件"
        for name, content in bundle.project["files"].items():
            mode = "可修改" if name in bundle.project["editable"] else "只读"
            parts.append(f"【{mode} · {name}】\n{content}")
        for name, info in bundle.project.get("local_assets", {}).items():
            parts.append(
                f"【本地资源 · {name}】\n{info['bytes']:,} 字节    SHA-256  {info['sha256']}"
            )
    return title, "\n\n".join(parts)


class ContextWindow:
    def __init__(self, chats, record):
        self.chats = chats
        self.source, self.ident, self.enabled, _, state, _ = record
        self.bound = self.enabled and bool(state.get("workspace"))
        self.token = (
            (d.path_for(self.source, self.ident) / "enabled").read_text()
            if self.enabled
            else None
        )
        self.busy = False
        self.saving = False
        self.revision = 0
        self.win = w = tk.Toplevel(chats.root, bg=BG)
        w.title("AI Relay  ·  接力上下文")
        w.geometry(f"760x{min(720, w.winfo_screenheight() - 90)}")
        w.minsize(670, 570)
        w.transient(chats.root)
        w.grab_set()
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.bind("<Escape>", lambda e: self.close())
        main = tk.Frame(w, bg=BG)
        main.pack(fill="both", expand=True, padx=20, pady=16)
        bar = row(main, (0, 4))
        left(label(bar, "接力上下文", 22, INK, True))
        self.cursor = (
            d.active_chat(state) if self.enabled and state.get("cursor") else None
        )
        self.route_label = right(label(bar, "", 15, BLUE, True), 0)
        self.id_label = label(main, self.ident, 13, MUTED)
        self.id_label.pack(anchor="w", pady=(0, 12))
        footer = tk.Frame(main, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        self.save_btn = right(
            button(
                footer,
                "保存设置" if self.enabled else "确认并开启接力",
                self.save,
                True,
            )
        )
        right(button(footer, "取消", self.close), 0)
        left(
            label(footer, "仅对本会话生效，更多上下文可能消耗更多额度。", 13, MUTED), 0
        )
        options = card(main, pad=(16, 12))
        bar = row(options)
        left(label(bar, "历史范围", 15, INK, True))
        key = state.get("profile", DEFAULT) if self.enabled else DEFAULT
        if not isinstance(key, str) or key not in PROFILES:
            key = DEFAULT
        self.choice = left(
            combo(bar, [caption(p) for p in PROFILES], 26, list(PROFILES).index(key))
        )
        self.choice.bind("<<ComboboxSelected>>", self.invalidate)
        right(label(bar, "优先保留最新用户请求", 13, MUTED), 0)
        bar = row(options, (12, 6))
        left(label(bar, "固定备注", 15, INK, True))
        left(
            label(bar, "可选，填写长期目标、约定或术语。每次接力都会附上。", 13, MUTED)
        )
        self.counter = right(label(bar, "", 13, BLUE), 0)
        self.note = tk.Text(
            options,
            height=3,
            wrap="word",
            undo=True,
            font=font(14),
            bg="#f6f8fc",
            fg=INK,
            padx=10,
            pady=6,
            relief="flat",
        )
        self.note.pack(fill="x")
        if self.enabled and isinstance(state.get("pinned"), str):
            self.note.insert("1.0", state["pinned"])
        self.note.edit_modified(False)
        self.note.bind("<<Modified>>", self.edited)
        switches = row(options, (9, 0))
        self.memory = tk.BooleanVar(value=self.enabled and state.get("memory") is True)
        self.follow = tk.BooleanVar(value=self.enabled and state.get("follow") is True)
        left(
            check(
                switches, "长期记忆 · 摘录用户目标和约束", self.memory, self.invalidate
            )
        )
        right(
            check(
                switches,
                "连续接力 · 跟随新会话，最多 4 次",
                self.follow,
                self.invalidate,
            ),
            0,
        )
        self.switches = switches.winfo_children()
        preview = card(main, expand=True, pady=(12, 0), pad=(16, 12))
        bar = row(preview)
        self.preview_btn = right(button(bar, "本地预览", self.preview), 0)
        self.stats = left(label(bar, "", 13, BLUE, True))
        self.body = reader(preview)
        self.invalidate()

    def options(self):
        return tuple(PROFILES)[self.choice.current()], self.note.get("1.0", "end-1c")

    def edited(self, event):
        if self.note.edit_modified():
            self.note.edit_modified(False)
            self.invalidate()

    def invalidate(self, event=None):
        self.revision += 1
        source, self.current_id = (
            self.cursor
            if self.follow.get() and self.cursor
            else (self.source, self.ident)
        )
        self.route = d.NAMES[source] + "  →  " + d.NAMES[d.OTHER[source]]
        self.route_label.config(text=self.route)
        self.id_label.config(text=self.current_id)
        n = len(self.options()[1].encode())
        self.counter.config(
            text=f"{n} / {MAX_NOTE} B", fg=BLUE if n <= MAX_NOTE else "#b74420"
        )
        self.stats.config(text="预览当前可交接的文字")
        replace_text(
            self.body,
            "点击「本地预览」查看当前选中的对话与备注，不会向模型发送请求。\n\n"
            "长期记忆会保留含目标、约束或待办等关键词的用户原句。关闭并保存可清空摘录。\n\n"
            "连续接力会把监听转到接手方生成的新会话。请在新会话继续提问，原会话保留总开关。\n\n"
            "预览按当前回合生成。实际接力时会重新读取最新内容。附件和工具日志不在共享范围内。"
            + (
                "\n\n已绑定工作环境，接力时还会发送授权清单中的文件。"
                if self.bound
                else ""
            ),
        )

    def close(self):
        if not self.saving:
            self.win.destroy()

    def preview(self):
        self.run(False)

    def save(self):
        self.run(True)

    def run(self, saving):
        if self.busy:
            return
        profile, pinned = self.options()
        opts = {"memory": self.memory.get(), "follow": self.follow.get()}
        scope = ""
        if self.bound:
            scope += "\n该会话已绑定工作环境，将同时发送授权清单中的项目文件。"
        if opts["memory"]:
            scope += "\n长期记忆会在本机保存并随请求附上最多 4096 字节的用户原句。"
        if opts["follow"]:
            scope += "\n连续接力将保存本次所选文字，跟随新会话并允许其后续文字双向交接，最多 4 次。"
        try:
            validate_options(profile, pinned)
        except d.Fault as ex:
            self.stats.config(text=ERRORS.get(ex.kind, ex.kind))
            return
        if saving and not messagebox.askyesno(
            "确认本会话的共享范围",
            f"{self.route}    ·    {caption(profile)}\n{self.current_id}\n\n"
            f"仅在确认订阅额度中断后发送。除历史文字外，还会附上固定备注（{len(pinned.encode())} 字节）"
            f"与本回合已有的备注（最多 4096 字节）。{scope}\n记录以明文保存在本机。确认允许接手方处理这些内容？",
            parent=self.win,
        ):
            return
        self.busy = True
        self.saving = saving
        revision = self.revision
        for widget in (
            self.save_btn,
            self.preview_btn,
            self.choice,
            self.note,
            *self.switches,
        ):
            widget.config(state="disabled")
        self.stats.config(text="正在保存…" if saving else "正在读取本机会话…")
        replace_text(self.body, "")

        def work():
            try:
                if not saving:
                    result = d.preview(self.source, self.ident, profile, pinned, **opts)
                elif self.enabled:
                    result = d.configure(
                        self.source, self.ident, profile, pinned, self.token, **opts
                    )
                else:
                    result = d.enable(self.source, self.ident, profile, pinned, **opts)
            except Exception as exc:
                result = getattr(exc, "kind", type(exc).__name__)
            self.chats.panel.q.put((self.finish, (revision, result)))

        threading.Thread(target=work, daemon=True).start()

    def finish(self, item):
        revision, result = item
        if not self.win.winfo_exists():
            return
        self.busy = False
        self.saving = False
        for widget in (self.save_btn, self.preview_btn, self.note, *self.switches):
            widget.config(state="normal")
        self.choice.config(state="readonly")
        if isinstance(result, str):
            self.stats.config(text=ERRORS.get(result, "操作失败 · " + result))
        elif result is None:
            self.win.destroy()
            self.chats.switched("")
        elif revision == self.revision:
            title, text = describe(result)
            self.stats.config(text=title)
            replace_text(self.body, text)
