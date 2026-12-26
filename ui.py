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
