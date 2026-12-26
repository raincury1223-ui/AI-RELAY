"""Shared Tk controls. All dimensions use Tk's logical display pixels."""

import sys
import tkinter as tk
from tkinter import ttk

BG = "#f3f5fb"
INK = "#172440"
MUTED = "#60708c"
LINE = "#dce3ef"
BLUE = "#4f50db"
LIGHT = "#ededff"
NAV = "#15213c"
SUB = "#abbada"
TEAL = "#087c6a"
AMBER = "#a45912"
WHITE = "#ffffff"
FACE = "Microsoft YaHei UI" if sys.platform == "win32" else "sans-serif"

FAULT_MESSAGES = {
    "most_available": "按剩余额度选择",
    "low": "触及额度预警线",
    "quota": "订阅额度耗尽",
    "unknown_quota": "无法确认可用额度，请刷新后再继续",
    "transient": "服务暂时不可用",
    "wait_limit": "已达到等待上限",
    "limits": "预警线或换手次数超出范围",
    "task": "请检查任务配置",
    "test": "请检查验收条件",
    "probe_failed": "额度查询失败",
    "probe_exit": "查询意外退出",
    "auth": "需登录对应 CLI",
    "sensitive": "疑似含敏感信息",
    "format": "模型返回格式不符",
    "validation": "未通过验收",
    "manual": "用户暂停",
    "timeout": "调用超时",
    "approval": "需要审批",
    "billing": "需核对计费",
    "interrupted": "上次意外退出",
    "corrupt_state": "任务状态记录损坏，原文件已隔离；继续/恢复将从第 1 步重新开始",
    "missing_gemini": "未找到 agy",
    "missing_codex": "未找到 Codex",
    "size": "文本超过大小上限",
    "filename": "文件名或类型不支持",
    "link": "不支持链接或目录联接",
    "duplicate": "文件名冲突",
    "snapshot": "检查点或副本校验失败",
    "changed": "会话或任务记录已变化，请重新打开",
    "unexpected_write": "隔离目录出现意外写入",
    "cooldown": "双方等待额度恢复",
    "handoff_limit": "已达到换手上限",
    "steps": "需提供 1 至 32 步",
    "goal": "请填写任务目标",
    "busy": "任务或接力正在后台运行，请稍后再试",
    "active": "仅可归档已完成或已暂停的任务",
    "id": "无效的编号",
    "codex_failed": "Codex 调用失败，请检查 CLI 输出",
    "gemini_failed": "Gemini 调用失败，请检查 CLI 输出",
    "incomplete": "模型回复不完整，已暂停",
    "inputs": "请检查输入文件",
    "policy": "仅支持 local_only 任务策略",
    "instruction": "请填写每一步的指令",
    "transcript": "会话记录无法读取",
    "empty": "没有可读取的用户消息",
    "input": "文件不存在、不可读或超出大小限制",
    "inflight": "已有接力正在处理，请稍后再试",
    "stop_failed": "进程未能停止，已暂停",
    "unchanged": "两个版本的文字内容相同",
    "fallback": "双端额度耗尽，使用已授权的第三方接口",
    "fallback_auth": "请配置与此接口一致的地址和密钥环境变量",
    "fallback_config": "请填写有效模型和完整接口地址，远程地址仅支持 HTTPS",
    "fallback_http": "第三方接口返回错误，已停止",
    "fallback_response": "第三方接口超时或回复不完整，已停止",
    "fallback_complete": "第三方续答已保存，请查看结果后恢复监听",
    "workspace_changes": "未发现可导入的 Git 源码变更，请改用「导入 Git 清单」或手动选择。",
    "workspace_new": "仅可预留项目根目录下的新 Python 模块名，例如 pricing.py，不能是测试或启动脚本。",
    "workspace_subset": "所选组合未通过复测，未写入。请在副本目录查看 selection.txt。",
    "workspace_ack": "Gemini 未确认收到完整分段，已暂停。",
    "workspace_session": "接手会话发生变化，已暂停。",
    "repair_limit": "自动修复已达上限，测试仍未通过",
    "repair_unchanged": "修复未产生新改动，已暂停",
    "workspace_tests_reduced": "复测执行的用例减少，已暂停",
    "workspace_conflict": "项目文件有其他改动，请比较原件和副本。",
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
    "profile": "历史范围无效",
    "checkpoint": "本回合备注格式有误",
    "dispatch_interrupted": "派单中断，请核对目标会话",
    "linked": "接手会话已有独立监听",
    "FileNotFoundError": "会话日志暂不可用",
    "quota_unconfirmed": "尚未确认额度耗尽",
    "target_limit": "接手端暂无可用额度",
    "attachment": "附件无可用内容，请检查接力上下文或补充文字",
    "truncated": "最新请求在本地日志中被截断，请缩短后重新发送",
    "context": "上下文超限",
}


def font(size=14, bold=False):
    return FACE, -size, "bold" if bold else "normal"


def label(parent, text="", size=14, color=INK, bold=False, **kw):
    return tk.Label(
        parent,
        text=text,
        bg=parent["bg"],
        fg=color,
        font=font(size, bold),
        padx=0,
        pady=0,
        bd=0,
        **kw,
    )


def row(parent, pady=0):
    f = tk.Frame(parent, bg=parent["bg"])
    f.pack(fill="x", pady=pady)
    return f


def rule(parent, pady=0, color=LINE):
    tk.Frame(parent, bg=color, height=1).pack(fill="x", pady=pady)


def left(w, gap=10):
    w.pack(side="left", padx=(0, gap))
    return w


def right(w, gap=10):
    w.pack(side="right", padx=(gap, 0))
    return w


def rounded(c, x, y, w, h, r, color):
    r = min(r, w / 2, h / 2)
    c.create_polygon(
        x + r,
        y,
        x + w - r,
        y,
        x + w,
        y,
        x + w,
        y + r,
        x + w,
        y + h - r,
        x + w,
        y + h,
        x + w - r,
        y + h,
        x + r,
        y + h,
        x,
        y + h,
        x,
        y + h - r,
        x,
        y + r,
        x,
        y,
        smooth=True,
        splinesteps=16,
        fill=color,
        outline="",
    )


class Surface(tk.Canvas):
    def __init__(self, parent, color=WHITE, outline=LINE, radius=12, pad=(18, 14)):
        super().__init__(
            parent, bg=parent["bg"], highlightthickness=0, bd=0, width=1, height=1
        )
        self.body = tk.Frame(self, bg=color)
        self.body.pack(fill="both", expand=True, padx=pad[0], pady=pad[1])

        def render(e):
            self.delete("all")
            if outline:
                rounded(self, 0, 0, e.width, e.height, radius, outline)
            k = int(bool(outline))
            rounded(self, k, k, e.width - 2 * k, e.height - 2 * k, radius - k, color)

        self.bind("<Configure>", render)


def card(parent, pad=(20, 16), **kw):
    c = Surface(parent, pad=pad)
    c.pack(fill="both", **kw)
    return c.body


def button(parent, text, fn, primary=False, dark=False):
    bg, fg, hover = (
        (BLUE, WHITE, "#3e3fbe")
        if primary
        else ("#273757", WHITE, "#35476a")
        if dark
        else ("#e7ebf5", "#36496b", "#dbe2f3")
    )
    return tk.Button(
        parent,
        text=text,
        command=fn,
        relief="flat",
        bd=0,
        highlightthickness=0,
        bg=bg,
        fg=fg,
        activebackground=hover,
        activeforeground=fg,
        disabledforeground="#8999b5" if not primary else "#c2c4fb",
        font=font(14, primary),
        padx=14,
        pady=4,
        cursor="hand2",
        default="disabled",
    )


def check(parent, text, var, command=None, dark=False):
    return tk.Checkbutton(
        parent,
        text=text,
        variable=var,
        command=command,
        font=font(13),
        bg=parent["bg"],
        fg=SUB if dark else INK,
        activebackground=parent["bg"],
        activeforeground=SUB if dark else BLUE,
        selectcolor=WHITE,
        bd=0,
        highlightthickness=0,
        cursor="hand2",
        padx=2,
        pady=2,
    )


def entry(parent, **kw):
    e = ttk.Entry(
        parent,
        foreground=INK,
        font=font(15),
        width=8,
        **kw,
    )
    return e


def combo(parent, values, width, index=0):
    w = ttk.Combobox(
        parent, values=values, state="readonly", font=font(14), width=width
    )
    w.current(index)
    return w


def heading(parent, title, desc):
    h = row(parent, (0, 17))
    side = tk.Frame(h, bg=parent["bg"])
    side.pack(side="right")
    label(h, title, 25, INK, True).pack(anchor="w")
    label(h, desc, 13, MUTED).pack(anchor="w", pady=(5, 0))
    return side


def style(root):
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(
        "TEntry",
        padding=(8, 0),
        fieldbackground="#fbfcff",
        bordercolor=LINE,
        lightcolor="#fbfcff",
        darkcolor="#fbfcff",
        insertcolor=BLUE,
    )
    s.map("TEntry", bordercolor=[("focus", BLUE)])
    s.configure(
        "Treeview",
        background=WHITE,
        fieldbackground=WHITE,
        foreground=INK,
        rowheight=38,
        font=font(),
        borderwidth=0,
    )
    s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    s.configure(
        "Treeview.Heading",
        font=font(13, True),
        padding=(6, 8),
        background="#f2f5fb",
        foreground=MUTED,
        relief="flat",
        borderwidth=0,
    )
    s.map("Treeview.Heading", background=[("active", "#f2f5fb")])
    s.map("Treeview", background=[("selected", LIGHT)], foreground=[("selected", BLUE)])
    s.configure(
        "Vertical.TScrollbar",
        width=9,
        arrowsize=10,
        background=LINE,
        troughcolor=WHITE,
        bordercolor=WHITE,
        lightcolor=LINE,
        darkcolor=LINE,
    )
    s.configure("TCombobox", padding=(6, 6), arrowsize=13, arrowcolor=MUTED)
    s.map(
        "TCombobox",
        fieldbackground=[("readonly", "#fbfcff")],
        background=[("readonly", "#fbfcff")],
        bordercolor=[("focus", BLUE), ("!focus", LINE)],
        lightcolor=[("readonly", "#fbfcff")],
        darkcolor=[("readonly", "#fbfcff")],
        selectbackground=[("readonly", "#fbfcff")],
        selectforeground=[("readonly", INK)],
        foreground=[("readonly", INK)],
    )
    root.option_add("*TCombobox*Listbox.font", font())


def table(parent, columns):
    box = tk.Frame(parent, bg=WHITE)
    box.pack(fill="both", expand=True, pady=(12, 6))
    tree = ttk.Treeview(
        box,
        columns=[c[0] for c in columns],
        show="headings",
        selectmode="browse",
        height=3,
    )
    for key, title, width in columns:
        anchor = "center" if width else "w"
        tree.heading(key, text=title, anchor=anchor)
        tree.column(
            key, width=width or 140, minwidth=60, stretch=not width, anchor=anchor
        )
    for tag, color in [
        ("good", TEAL),
        ("alert", AMBER),
        ("off", MUTED),
        ("active", BLUE),
    ]:
        tree.tag_configure(tag, foreground=color)
    scroll = ttk.Scrollbar(box, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    return tree


def reader(parent):
    box = tk.Frame(parent, bg=WHITE)
    box.pack(fill="both", expand=True, pady=(10, 0))
    t = tk.Text(
        box,
        height=4,
        wrap="word",
        font=font(),
        bg="#f6f8fc",
        fg=INK,
        padx=12,
        pady=8,
        relief="flat",
        state="disabled",
        spacing3=4,
    )
    sc = ttk.Scrollbar(box, command=t.yview)
    t.configure(yscrollcommand=sc.set)
    sc.pack(side="right", fill="y")
    t.pack(fill="both", expand=True)
    return t


def replace_text(widget, text):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", text)
    widget.configure(state="disabled")
