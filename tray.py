"""Minimal Windows notification-area icon owned by the local dashboard.

Degrades gracefully to a no-op stub on non-Windows platforms or if relay.ico
is absent so importing or testing Panel never crashes.
"""

import os
from pathlib import Path

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    import ctypes as c
    from ctypes import wintypes as w

    u = c.WinDLL("user32", use_last_error=True)
    notify = c.windll.shell32.Shell_NotifyIconW
    LONG = c.c_ssize_t
    PROC = c.WINFUNCTYPE(LONG, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class Icon(c.Structure):
        _fields_ = [
            ("cbSize", w.DWORD),
            ("hwnd", w.HWND),
            ("id", w.UINT),
            ("flags", w.UINT),
            ("msg", w.UINT),
            ("icon", w.HICON),
            ("tip", w.WCHAR * 128),
            ("state", w.DWORD),
            ("mask", w.DWORD),
            ("info", w.WCHAR * 256),
            ("timeout", w.UINT),
            ("title", w.WCHAR * 64),
            ("info_flags", w.DWORD),
        ]

    u.GetParent.argtypes = [w.HWND]
    u.GetParent.restype = w.HWND
    u.SetWindowLongPtrW.argtypes = [w.HWND, c.c_int, LONG]
    u.SetWindowLongPtrW.restype = LONG
    u.CallWindowProcW.argtypes = [LONG, w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    u.CallWindowProcW.restype = LONG
    u.LoadImageW.argtypes = [
        w.HINSTANCE,
        w.LPCWSTR,
        w.UINT,
        c.c_int,
        c.c_int,
        w.UINT,
    ]
    u.LoadImageW.restype = w.HANDLE
    u.DestroyIcon.argtypes = [w.HICON]


class Tray:
    def __init__(self, root):
        self.root = root
        self.active = False
        self.old = 0
        self.data = None
        if not IS_WINDOWS:
            return
        ico_path = Path(__file__).with_name("relay.ico")
        if not ico_path.is_file():
            return
        root.update_idletasks()
        self.hwnd = u.GetParent(root.winfo_id())
        self.proc = PROC(self.on_message)
        self.old = u.SetWindowLongPtrW(
            self.hwnd, -4, c.cast(self.proc, c.c_void_p).value
        )
        self.data = Icon()
        self.data.cbSize = c.sizeof(Icon)
        self.data.hwnd = self.hwnd
        self.data.id = 1
        self.data.flags = 7
        self.data.msg = 0x8151
        self.data.tip = "AI Relay  ·  单击打开任务面板"
        self.data.icon = u.LoadImageW(None, str(ico_path), 1, 32, 32, 0x10)
        self.active = bool(
            self.old and self.data.icon and notify(0, c.byref(self.data))
        )

    def on_message(self, hwnd, msg, wp, lp):
        if msg == 0x8151 and lp in (0x202, 0x205):
            self.root.after_idle(self.show)
            return 0
        return u.CallWindowProcW(self.old, hwnd, msg, wp, lp)

    def show(self):
        self.root.deiconify()
        self.root.lift()

    def balloon(self, message):
        if not self.active:
            return False
        data = Icon.from_buffer_copy(self.data)
        data.flags = 0x10
        data.info = message[:240]
        data.title = "AI Relay"
        data.info_flags = 1
        data.timeout = 10000
        return bool(notify(1, c.byref(data)))

    def close(self):
        if not IS_WINDOWS or self.data is None:
            return
        if self.active:
            notify(2, c.byref(self.data))
        if self.old:
            u.SetWindowLongPtrW(self.hwnd, -4, self.old)
        if self.data.icon:
            u.DestroyIcon(self.data.icon)
        self.active = False
