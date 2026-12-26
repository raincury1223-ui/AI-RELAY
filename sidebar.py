"""Navigation and read-only usage indicators."""

import time
import tkinter as tk

from activity import UsageTrend
from relay import health
from ui import (
    BLUE,
    NAV,
    SUB,
    WHITE,
    button,
    check,
    label,
    left,
    right,
    rounded,
    row,
    rule,
)

MINT = "#61e2c6"
VIOLET = "#aaaaff"


def glyph(host, index):
    size = 38 if index < 0 else 24
    c = tk.Canvas(host, width=size, height=size, bg=host["bg"], highlightthickness=0)

    def stroke(*xy, color=WHITE, width=2):
        c.create_line(*xy, fill=color, width=width, capstyle="round", joinstyle="round")

    if index < 0:
        rounded(c, 0, 0, 38, 38, 11, "#6264ee")
        stroke(8, 15, 28, 15, 22, 9, width=3)
        stroke(30, 23, 10, 23, 16, 29, color=MINT, width=3)
    elif index == 0:
        c.create_rectangle(4, 4, 20, 20, outline=WHITE, width=2)
        stroke(12, 8, 12, 16)
        stroke(8, 12, 16, 12)
    elif index == 1:
        for y in (6, 12, 18):
            stroke(4, y, 5, y)
            stroke(10, y, 20, y)
    else:
        stroke(4, 5, 20, 5, 20, 17, 12, 17, 7, 21, 7, 17, 4, 17, 4, 5)
        stroke(9, 11, 15, 11)
    return c


def window_details(windows, now):
    lines = []
    for minutes, name, fmt in ((300, "5h", "%H:%M"), (10080, "7天", "%m-%d %H:%M")):
        group = [w for w in windows if w.get("window_minutes") == minutes]
        level, reset = health(group, now)
        if level is None:
            continue
        when = time.strftime(fmt, time.localtime(reset)) if reset else "时间未知"
        lines.append(f"{name}   {level:.0%}   ·   {when} 重置")
    return "\n".join(lines)


class Meter:
    def __init__(self, host, name, color):
        self.color = color
        top = row(host, (15, 7))
        left(label(top, name, 15, WHITE, True))
        self.value = right(label(top, "—", 15, color, True), 0)
        self.track = tk.Canvas(host, bg=NAV, highlightthickness=0, width=1, height=7)
        self.track.pack(fill="x")
        self.track.bind("<Configure>", lambda e: self.draw())
        self.note = label(host, "暂未查询", 12, SUB, justify="left")
        self.note.pack(anchor="w", pady=(5, 0))
        self.level = None
        self.trend = UsageTrend()
        self.estimate = label(host, "", 12, SUB)
        self.estimate.pack(anchor="w")

    def draw(self):
        c = self.track
        c.delete("all")
        w = c.winfo_width()
        rounded(c, 0, 0, w, 7, 3, "#334463")
        if self.level:
            rounded(c, 0, 0, max(3, w * self.level), 7, 3, self.value["fg"])

    def show(self, level, reset, error, windows=()):
        self.level = level
        self.estimate.config(text=self.trend.record(level, reset))
        if level is None:
            self.value.config(text="—", fg=SUB)
            self.note.config(text=error or "暂无可用数据")
        else:
            self.value.config(
                text=f"{level:.0%}", fg="#ffbe80" if level <= 0.1 else self.color
            )
            self.note.config(
                text=time.strftime("%m-%d  %H:%M 重置", time.localtime(reset))
                if reset
                else "重置时间未知"
            )
        details = window_details(windows, time.time())
        if details and level is not None:
            self.note.config(text=details)
        self.draw()


class Sidebar:
    def __init__(self, panel):
        rail = tk.Frame(panel.r, bg=NAV, width=214)
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)
        body = tk.Frame(rail, bg=NAV)
        body.pack(fill="both", expand=True, padx=16, pady=22)
        logo = row(body, (0, 24))
        left(glyph(logo, -1))
        left(label(logo, "AI Relay", 23, WHITE, True))
        self.nav = []
        for i, text in enumerate(("新建任务", "任务与结果", "桌面聊天")):
            f = tk.Frame(body, bg=NAV, cursor="hand2", padx=12, pady=10, takefocus=1)
            f.pack(fill="x", pady=2)
            left(glyph(f, i), 12)
            left(label(f, text, 15, WHITE, True), 0)
            self.nav.append(f)
            for item in [f] + f.winfo_children():
                item.bind("<Button-1>", lambda e, i=i: panel.show(i))
            f.bind("<Return>", lambda e, i=i: panel.show(i))
            f.bind("<space>", lambda e, i=i: panel.show(i))
            f.bind(
                "<FocusIn>",
                lambda e, f=f: f.config(highlightthickness=1, highlightbackground=SUB),
            )
            f.bind("<FocusOut>", lambda e, f=f: f.config(highlightthickness=0))
        self.monitor = label(body, "", 13, SUB)
        self.monitor.pack(anchor="w", padx=12, pady=(10, 0))
        bottom = tk.Frame(body, bg=NAV)
        bottom.pack(side="bottom", fill="x")
        rule(bottom, (0, 14), "#32405e")
        top = row(bottom)
        left(label(top, "剩余额度", 14, WHITE, True))
        self.stamp = right(label(top, "", 12, SUB), 0)
        self.meters = {
            "codex": Meter(bottom, "Codex", MINT),
            "gemini": Meter(bottom, "Gemini", VIOLET),
        }
        self.refresh = button(bottom, "刷新额度", panel.refresh, dark=True)
        self.refresh.pack(fill="x", pady=(14, 8))
        check(
            bottom, "每 5 分钟自动刷新", panel.auto, panel.toggle_auto, dark=True
        ).pack(anchor="w")

    def select(self, index):
        for i, f in enumerate(self.nav):
            color = BLUE if i == index else NAV
            for item in [f] + f.winfo_children():
                item.config(bg=color)
