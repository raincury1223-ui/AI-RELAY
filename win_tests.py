"""Windows AppContainer for the fixed Python unittest command, no capability SIDs."""

import ctypes as c
import msvcrt
import os
import subprocess
import threading
import uuid
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path

from guard import Fault, Limits, assign, close, config, create

D, H, P, S = w.DWORD, w.HANDLE, c.c_void_p, w.LPCWSTR
Z = c.c_size_t
kernel = c.WinDLL("kernel32", use_last_error=True)
profile = c.WinDLL("userenv", use_last_error=True)
advapi = c.WinDLL("advapi32", use_last_error=True)


def bind(lib, name, ret, *args):
    fn = getattr(lib, name)
    fn.restype = ret
    fn.argtypes = args
    return fn


def require(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


class Startup(c.Structure):
    _fields_ = [
        ("cb", D),
        ("reserved", S),
        ("desktop", S),
        ("title", S),
        ("position", D * 7),
        ("flags", D),
        ("show", w.WORD),
        ("reserved_size", w.WORD),
        ("data", P),
        ("stdin", H),
        ("stdout", H),
        ("stderr", H),
        ("attributes", P),
    ]


class Process(c.Structure):
    _fields_ = [("process", H), ("thread", H), ("pid", D), ("tid", D)]


class Capabilities(c.Structure):
    _fields_ = [("sid", P), ("capabilities", P), ("count", D), ("reserved", D)]


@contextmanager
def container(folder):
    name = "AIRelay.Test." + uuid.uuid4().hex
    sid = P()
    result = bind(profile, "CreateAppContainerProfile", c.c_long, S, S, S, P, D, P)(
        name, name, "AI Relay temporary tests", None, 0, c.byref(sid)
    )
    if result < 0:
        raise Fault("sandbox_profile")
    try:
        text = w.LPWSTR()
        require(
            bind(advapi, "ConvertSidToStringSidW", w.BOOL, P, P)(sid, c.byref(text))
        )
        try:
            acl = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
            subprocess.run(
                [str(acl), str(folder), "/grant", "*" + text.value + ":(OI)(CI)(RX)"],
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                timeout=10,
            )
        finally:
            bind(kernel, "LocalFree", P, P)(text)
        yield sid
    finally:
        bind(advapi, "FreeSid", P, P)(sid)
        if bind(profile, "DeleteAppContainerProfile", c.c_long, S)(name) < 0:
            raise Fault("sandbox_cleanup")


@contextmanager
def attributes(sid, handles):
    init = bind(kernel, "InitializeProcThreadAttributeList", w.BOOL, P, D, D, P)
    update = bind(kernel, "UpdateProcThreadAttribute", w.BOOL, P, D, Z, P, Z, P, P)
    size = Z()
    init(None, 2, 0, c.byref(size))
    buf = c.create_string_buffer(size.value)
    require(init(buf, 2, 0, c.byref(size)))
    try:
        caps = Capabilities(sid, None, 0, 0)
        for key, obj in ((0x20009, caps), (0x20002, handles)):
            require(update(buf, 0, key, c.byref(obj), c.sizeof(obj), None, None))
        yield c.cast(buf, P)
    finally:
        bind(kernel, "DeleteProcThreadAttributeList", None, P)(buf)


def launch(folder, sid, program, seconds):
    job = create(None, None)
    require(job)
    process = Process()
    output = bytearray()
    r, wr = os.pipe()

    def drain():
        with os.fdopen(r, "rb") as stream:
            for block in iter(lambda: stream.read(8192), b""):
                output.extend(block)
                del output[:-32768]

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        limits = Limits()
        limits.flags = (
            0x2000 | 0x0008 | 0x0100
        )  # kill on close, one process, process memory
        limits.count = 1
        limits.memory[0] = 384 * 1024 * 1024
        require(config(job, 9, c.byref(limits), c.sizeof(limits)))
        exe = str(folder / "python.exe")
        cmd = c.create_unicode_buffer(
            subprocess.list2cmdline(
                [exe, "-I", "-S", "-B", "-X", "utf8", "-c", program]
            )
        )
        env = c.create_unicode_buffer(
            "".join(
                k + "=" + os.environ[k] + "\0"
                for k in (
                    "APPDATA",
                    "LOCALAPPDATA",
                    "SYSTEMDRIVE",
                    "SYSTEMROOT",
                    "TEMP",
                    "TMP",
                    "USERPROFILE",
                    "WINDIR",
                )
            )
            + "\0"
        )
        with open(os.devnull, "rb") as null:
            os.set_inheritable(null.fileno(), True)
            os.set_inheritable(wr, True)
            handles = (H * 2)(
                msvcrt.get_osfhandle(null.fileno()), msvcrt.get_osfhandle(wr)
            )
            with attributes(sid, handles) as attrs:
                si = Startup(
                    cb=c.sizeof(Startup),
                    flags=0x100,
                    stdin=handles[0],
                    stdout=handles[1],
                    stderr=handles[1],
                    attributes=attrs,
                )
                spawn = bind(
                    kernel, "CreateProcessW", w.BOOL, S, S, P, P, w.BOOL, D, P, S, P, P
                )
                require(
                    spawn(
                        exe,
                        cmd,
                        None,
                        None,
                        True,
                        0x08080404,
                        env,
                        str(folder / "work"),
                        c.byref(si),
                        c.byref(process),
                    )
                )
        # Start suspended. No project code can execute before the job is assigned.
        require(assign(job, process.process))
        require(bind(kernel, "ResumeThread", D, H)(process.thread) != 0xFFFFFFFF)
        wait = bind(kernel, "WaitForSingleObject", D, H, D)
        if wait(process.process, int(seconds * 1000)) != 0:
            raise Fault("test_timeout")
        code = D()
        require(
            bind(kernel, "GetExitCodeProcess", w.BOOL, H, P)(
                process.process, c.byref(code)
            )
        )
    finally:
        if process.process:
            bind(kernel, "TerminateProcess", w.BOOL, H, D)(process.process, 1)
            bind(kernel, "WaitForSingleObject", D, H, D)(process.process, 3000)
            close(process.thread)
            close(process.process)
        close(job)
        os.close(wr)
        reader.join(3)
    if reader.is_alive():
        raise Fault("stop_failed")
    return code.value, output.decode("utf-8", "replace")
