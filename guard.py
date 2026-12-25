"""Process-tree boundary. Hold the launcher at a one-byte gate until assigned.

Windows uses a Win32 Job Object (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, plus
JOB_OBJECT_LIMIT_ACTIVE_PROCESS=2 for agy.exe). POSIX falls back to an isolated
session/process group (start_new_session=True + os.killpg) so core logic and
unit tests also run cleanly on Linux and macOS.
"""

import os
import signal
import subprocess as sp
import sys
import time


class Fault(Exception):
    def __init__(self, kind, reset=0):
        self.kind, self.reset = kind, reset
        super().__init__(kind)


IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    import ctypes as c
    from ctypes import wintypes as w

    k = c.WinDLL("kernel32", use_last_error=True)

    def api(name, result, *args):
        fn = getattr(k, name)
        fn.argtypes = args
        fn.restype = result
        return fn

    H = w.HANDLE
    D = w.DWORD
    P = c.c_void_p
    create = api("CreateJobObjectW", H, P, w.LPCWSTR)
    assign = api("AssignProcessToJobObject", w.BOOL, H, H)
    config = api("SetInformationJobObject", w.BOOL, H, c.c_int, P, D)
    query = api("QueryInformationJobObject", w.BOOL, H, c.c_int, P, D, P)
    close = api("CloseHandle", w.BOOL, H)
    terminate = api("TerminateJobObject", w.BOOL, H, w.UINT)

    class Limits(c.Structure):
        _fields_ = [
            ("process_time", c.c_longlong),
            ("job_time", c.c_longlong),
            ("flags", D),
            ("min", c.c_size_t),
            ("max", c.c_size_t),
            ("count", D),
            ("affinity", c.c_size_t),
            ("priority", D),
            ("scheduling", D),
            ("io", c.c_ulonglong * 6),
            ("memory", c.c_size_t * 4),
        ]

    class Accounting(c.Structure):
        _fields_ = [
            ("times", c.c_longlong * 4),
            ("faults", D),
            ("total", D),
            ("active", D),
            ("finished", D),
        ]


def env():
    if IS_WINDOWS:
        allowed = "SYSTEMROOT WINDIR USERPROFILE LOCALAPPDATA APPDATA TEMP TMP PATH PATHEXT HOMEDRIVE HOMEPATH PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86) SYSTEMDRIVE COMSPEC PROCESSOR_ARCHITECTURE COMPUTERNAME USERNAME USERDOMAIN OS NUMBER_OF_PROCESSORS HTTPS_PROXY HTTP_PROXY ALL_PROXY NO_PROXY LANG".split()
        d = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    else:
        allowed = {
            "PATH",
            "HOME",
            "USER",
            "LOGNAME",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "LC_ALL",
            "LC_CTYPE",
            "TERM",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
        }
        d = {k: v for k, v in os.environ.items() if k in allowed}
    d.update(AGY_CLI_DISABLE_AUTO_UPDATE="1", NO_COLOR="1", PYTHONUTF8="1")
    return d


GATE = "import os,sys,subprocess;sys.exit(subprocess.call(sys.argv[1:],close_fds=False) if os.read(0,1)==b'+' else 2)"


def _python_exe():
    if IS_WINDOWS:
        candidate = os.path.join(sys.base_prefix, "python.exe")
        if os.path.isfile(candidate):
            return candidate
    return sys.executable


class Job:
    def __init__(self, argv, cwd):
        self.argv, self.cwd = list(map(str, argv)), cwd
        self.job = None

    def __enter__(self):
        if not IS_WINDOWS:
            self.p = sp.Popen(
                [_python_exe(), "-I", "-S", "-c", GATE] + self.argv,
                cwd=self.cwd,
                env=env(),
                start_new_session=True,
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                stderr=sp.PIPE,
            )
            try:
                self.p.stdin.write(b"+")
                self.p.stdin.flush()
                return self.p
            except BaseException:
                self.stop_and_verify()
                raise

        self.job = create(None, None)
        if not self.job:
            raise Fault("job_create")
        lim = Limits()
        lim.flags = 0x2000
        if os.path.basename(self.argv[0]).lower() == "agy.exe":
            # Embedded server only. The gate and agy fill both slots, preventing
            # user-global MCP servers and shell hooks from spawning here.
            lim.flags |= 0x0008
            lim.count = 2
        try:
            if not config(self.job, 9, c.byref(lim), c.sizeof(lim)):
                raise Fault("job_config")
            self.p = sp.Popen(
                [_python_exe(), "-I", "-S", "-c", GATE] + self.argv,
                cwd=self.cwd,
                env=env(),
                creationflags=sp.CREATE_NO_WINDOW,
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                stderr=sp.PIPE,
            )
            if not assign(self.job, int(self.p._handle)):
                raise Fault("job_assign")
            self.p.stdin.write(b"+")
            self.p.stdin.flush()
            return self.p
        except BaseException:
            if hasattr(self, "p"):
                self.p.kill()
                self.p.wait()
            close(self.job)
            self.job = None
            raise

    def stop_and_verify(self):
        if IS_WINDOWS:
            a = Accounting()
            if not terminate(self.job, 1):
                raise Fault("stop_failed")
            for _ in range(100):
                if not query(self.job, 1, c.byref(a), c.sizeof(a), None):
                    raise Fault("stop_failed")
                if not a.active:
                    try:
                        self.p.wait(timeout=2)
                    except sp.TimeoutExpired:
                        raise Fault("stop_failed")
                    return
                time.sleep(0.03)
            raise Fault("stop_failed")

        pgid = self.p.pid
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            raise Fault("stop_failed")
        try:
            self.p.wait(timeout=2)
        except sp.TimeoutExpired:
            raise Fault("stop_failed")
        for _ in range(100):
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.03)
        raise Fault("stop_failed")

    def __exit__(self, *args):
        try:
            self.stop_and_verify()
            for t in getattr(self.p, "readers", []):
                t.join(2)
                if t.is_alive():
                    raise Fault("stop_failed")
        finally:
            if IS_WINDOWS and self.job:
                close(self.job)
                self.job = None
            for stream in (self.p.stdout, self.p.stderr, self.p.stdin):
                try:
                    stream.close()
                except OSError:
                    pass


def run(args, cwd, body=b"", timeout=60):
    with Job(args, cwd) as proc:
        try:
            out, err = proc.communicate(body, timeout=timeout)
        except sp.TimeoutExpired:
            raise Fault("timeout")
        return (
            proc.returncode,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )
