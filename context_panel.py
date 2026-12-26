"""Per-conversation sharing controls and a local preview of the actual outbound selection."""

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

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
    "attachment": "仅有附件且无可读内容，请授权附件或补充文字。",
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
    if bundle.attachments:
        parts.append("【最新回合附件】")
        for n, item in enumerate(bundle.attachments, 1):
            mode = item.get("mode", "")
            if mode == "image":
                parts.append(
                    f"{n}. 将发送去除元数据的 PNG 图片，{len(bundle.images[item['image_number'] - 1]):,} 字节。图片可包含未识别的隐私信息。"
                )
            elif item.get("text"):
                parts.append(
                    f"{n}. "
                    + ("截图识别文字" if mode == "OCR text only" else "文档正文")
                    + "\n"
                    + item["text"]
                )
            if item.get("status"):
                reason = {
                    "attachment_unapproved": "未授权，请点「授权文档」选择原文件",
                    "attachment_changed": "文件已变化，请重新授权",
                    "attachment_ocr": "Windows 文字识别不可用",
                    "no readable text": "未识别到文字",
                    "truncated": "正文已截短",
                    "not shared": "未开启共享或接手端为第三方",
                    "attachment_size": "附件超过大小限制",
                    "over file limit": "超过附件数量上限",
                }.get(item["status"], "文件不可用或格式不支持")
                parts.append(f"{n}. {reason}")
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
        media = row(options, (7, 0))
        self.share_files = tk.BooleanVar(
            value=self.enabled and state.get("share_files") is True
        )
        self.approved = dict(state.get("approved", {})) if self.enabled else {}
        left(
            check(media, "接力最新回合的截图和附件", self.share_files, self.invalidate)
        )
        right(button(media, "清空授权", self.clear_files), 0)
        self.approve = right(button(media, "授权文档", self.approve_files))
        self.switches = switches.winfo_children() + media.winfo_children()
        preview = card(main, expand=True, pady=(12, 0), pad=(16, 12))
        bar = row(preview)
        self.preview_btn = right(button(bar, "本地预览", self.preview), 0)
        self.stats = left(label(bar, "", 13, BLUE, True))
        self.body = reader(preview)
        self.invalidate()

    def clear_files(self):
        self.approved.clear()
        self.share_files.set(False)
        self.invalidate()

    def approve_files(self):
        paths = filedialog.askopenfilenames(
            parent=self.win, title="选择桌面消息中提及的文档，文件修改后需重新授权"
        )
        if not paths:
            return
        try:
            approved = {str(Path(p)): d.attachments.approved_file(p) for p in paths}
        except (OSError, ValueError, d.Fault):
            return messagebox.showwarning(
                "AI Relay",
                "无法授权，请检查文件大小、路径及读取权限。",
                parent=self.win,
            )
        self.approved.update(approved)
        self.share_files.set(True)
        self.invalidate()

    def options(self):
        return tuple(PROFILES)[self.choice.current()], self.note.get("1.0", "end-1c")

    def edited(self, event):
        if self.note.edit_modified():
            self.note.edit_modified(False)
            self.invalidate()

    def invalidate(self, event=None):
        self.approve.config(text=f"授权文档  ·  {len(self.approved)}")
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
            "开启附件后，Codex 接收图片，Gemini 接收本机识别的截图文字。只在消息中提及路径的文件须单独授权，内容变化后重新选择。第三方兜底不收附件。"
            + (
                "\n已选文档   " + "、".join(Path(p).name for p in self.approved)
                if self.approved
                else ""
            )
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
        opts = {
            "memory": self.memory.get(),
            "follow": self.follow.get(),
            "share_files": self.share_files.get(),
            "approved": dict(self.approved),
        }
        scope = ""
        if self.bound:
            scope += "\n该会话已绑定工作环境，将同时发送授权清单中的项目文件。"
        if opts["memory"]:
            scope += "\n长期记忆会在本机保存并随请求附上最多 4096 字节的用户原句。"
        if opts["follow"]:
            scope += "\n连续接力将保存本次所选文字，跟随新会话并允许其后续文字双向交接，最多 4 次。"
        if opts["share_files"]:
            scope += (
                "\n允许向另一端发送最新回合上传的图片、识别文字及文档正文（最多 4 件，共 8 MiB）。图片隐私无法完全筛查，接手端可能保留副本。路径文档授权数为 "
                + str(len(self.approved))
                + "。"
            )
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
