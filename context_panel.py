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
    combo,
    font,
    label,
    left,
    reader,
    replace_text,
    right,
    row,
)

ERRORS = {
    "sensitive": "含疑似敏感内容，已阻止接力。",
    "context": "请检查最新请求是否为空、过长或缺少文字。",
    "size": "文本超过当前字节上限。",
    "attachment": "最新回合包含附件，无法接力。",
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
    if bundle.pinned:
        parts.append("【固定备注】\n" + bundle.pinned)
    if bundle.checkpoint:
        parts.append("【本回合备注】\n" + bundle.checkpoint)
    for role, text in bundle.messages:
        parts.append(("【用户】" if role == "user" else "【助手】") + "\n" + text)
    return title, "\n\n".join(parts)


class ContextWindow:
    def __init__(self, chats, record):
        self.chats = chats
        self.source, self.ident, self.enabled, _, state, _ = record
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
        self.route = d.NAMES[self.source] + "  →  " + d.NAMES[d.OTHER[self.source]]
        right(label(bar, self.route, 15, BLUE, True), 0)
        label(main, self.ident, 13, MUTED).pack(anchor="w", pady=(0, 12))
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
        n = len(self.options()[1].encode())
        self.counter.config(
            text=f"{n} / {MAX_NOTE} B", fg=BLUE if n <= MAX_NOTE else "#b74420"
        )
        self.stats.config(text="预览当前可交接的文字")
        replace_text(
            self.body,
            "点击「本地预览」查看当前选中的对话与备注，不会向模型发送请求。\n\n"
            "预览按当前回合生成。实际接力时会重新读取最新内容。附件、工具日志和项目文件不在共享范围内。",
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
        try:
            validate_options(profile, pinned)
        except d.Fault as ex:
            self.stats.config(text=ERRORS.get(ex.kind, ex.kind))
            return
        if saving and not messagebox.askyesno(
            "确认本会话的共享范围",
            f"{self.route}    ·    {caption(profile)}\n{self.ident}\n\n"
            f"仅在确认订阅额度中断后发送。除历史文字外，还会附上固定备注（{len(pinned.encode())} 字节）"
            "与本回合已有的备注（最多 4096 字节）。固定备注以明文保存在本机。确认允许接手方处理这些内容？",
            parent=self.win,
        ):
            return
        self.busy = True
        self.saving = saving
        revision = self.revision
        for widget in (self.save_btn, self.preview_btn, self.choice, self.note):
            widget.config(state="disabled")
        self.stats.config(text="正在保存…" if saving else "正在读取本机会话…")
        replace_text(self.body, "")

        def work():
            try:
                if not saving:
                    result = d.preview(self.source, self.ident, profile, pinned)
                elif self.enabled:
                    result = d.configure(
                        self.source, self.ident, profile, pinned, self.token
                    )
                else:
                    result = d.enable(self.source, self.ident, profile, pinned)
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
        for widget in (self.save_btn, self.preview_btn, self.note):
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
