"""Optional local unittest runner. Never fall back to a host shell or interpreter."""

import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from guard import Fault

RUNNER = r"""
import os, sys, unittest, tempfile, json, traceback, msvcrt
from pathlib import Path
def _relay_main():
    boot = sys.stdin.readline().strip().split(":")
    try:
        sys.stdin.close()
    except OSError:
        pass
    sys.stdin = open(os.devnull, "r")
    rep_fd = msvcrt.open_osfhandle(int(boot[0]), os.O_WRONLY)
    nonce = boot[1]
    del boot
    # AppContainer's TempState has a long prefix. Allow nested test projects to
    # exceed MAX_PATH even when the machine-wide setting is disabled.
    scratch = tempfile.gettempdir()
    if len(scratch) > 2 and scratch[1] == ":":
        tempfile.tempdir = "\\\\?\\" + scratch
    sys._relay_test_temp = Path(tempfile.gettempdir())
    sys.path.insert(0, os.getcwd())
    class Result(unittest.TextTestResult):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.issues = []
        def record(self, test, err):
            if len(self.issues) >= 5:
                return
            kind, exc, tb = err
            frames = []
            for frame in traceback.extract_tb(tb):
                try:
                    name = Path(frame.filename).relative_to(os.getcwd()).as_posix()
                except ValueError:
                    continue
                if len(name) <= 200:
                    frames.append([name, frame.lineno])
            message = str(exc).splitlines()
            self.issues.append(dict(test=test.id()[:160], kind=kind.__name__[:80], frames=frames[-3:], message=message[0][:320] if message else ""))
        def addFailure(self, test, err):
            super().addFailure(test, err)
            self.record(test, err)
        def addError(self, test, err):
            super().addError(test, err)
            self.record(test, err)
        def addSubTest(self, test, subtest, err):
            super().addSubTest(test, subtest, err)
            if err is not None:
                self.record(test, err)
    suite = unittest.defaultTestLoader.discover('.', pattern='test*.py')
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    ok = bool(result.wasSuccessful() and result.testsRun > len(result.skipped) and not result.issues)
    info = dict(nonce=nonce, ok=ok, ran=result.testsRun, skipped=len(result.skipped), issues=result.issues)
    payload = json.dumps(info, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    with os.fdopen(rep_fd, 'wb', buffering=0) as out_pipe:
        out_pipe.write(payload)
    if not ok:
        sys.exit(1)
    print('RELAY_TESTS_OK', result.testsRun - len(result.skipped), 'SKIPPED', len(result.skipped), flush=True)
_relay_main()
"""


def runtime(folder):
    prefix = Path(sys.base_prefix)
    tag = "python%d%d" % sys.version_info[:2]
    for filename in ["python.exe", tag + ".dll", "python3.dll"]:
        shutil.copyfile(prefix / filename, folder / filename)
    for src in prefix.glob("vcruntime*.dll"):
        shutil.copyfile(src, folder / src.name)
    for src in (prefix / "DLLs").iterdir():
        if src.suffix.lower() in (".dll", ".pyd"):
            shutil.copyfile(src, folder / src.name)
    with zipfile.ZipFile(folder / "stdlib.zip", "x") as z:
        lib = prefix / "Lib"
        for here, dirs, files in os.walk(lib):
            dirs[:] = [
                d
                for d in dirs
                if d.lower()
                not in (
                    "site-packages",
                    "test",
                    "tests",
                    "idlelib",
                    "ensurepip",
                    "__pycache__",
                )
            ]
            for filename in files:
                if filename.endswith(".py"):
                    src = Path(here) / filename
                    z.write(src, src.relative_to(lib).as_posix())
    (folder / (tag + "._pth")).write_text("stdlib.zip\n.\n", encoding="ascii")


def run_tests(project, seconds=20, *, report=None):
    if os.name != "nt":
        raise Fault("sandbox_unavailable")
    from win_tests import container, launch

    with tempfile.TemporaryDirectory(prefix="relay-test-") as tmp:
        folder = Path(tmp)
        with container(folder) as sid:
            runtime(folder)
            work = folder / "work"
            shutil.copytree(project, work)
            code, log, raw_report, nonce = launch(
                folder, sid, RUNNER, seconds, report_pipe=True
            )
    log = log.replace("\r\n", "\n")
    if not raw_report or len(raw_report) > 65536:
        return False, log or f"Python exited with status {code}."
    try:
        info = json.loads(raw_report)
        ran, skipped = info["ran"], info["skipped"]
        if (
            not isinstance(info, dict)
            or info.get("nonce") != nonce
            or type(info.get("ok")) is not bool
            or type(ran) is not int
            or type(skipped) is not int
            or not 0 <= skipped <= ran
            or not isinstance(info.get("issues"), list)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return False, log + "\nInvalid unittest report."
    summary = dict(ran=ran, skipped=skipped, issues=info["issues"])
    if report is not None and code in (0, 1):
        report.update(summary)
    ok = code == 0 and info["ok"] is True and ran > skipped and not info["issues"]
    return ok, log or f"Python exited with status {code}."
