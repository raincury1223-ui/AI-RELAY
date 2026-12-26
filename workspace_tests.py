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
import os, sys, unittest, tempfile, json, traceback
from pathlib import Path
# AppContainer's TempState has a long prefix. Allow nested test projects to
# exceed MAX_PATH even when the machine-wide setting is disabled.
scratch = tempfile.gettempdir()
if len(scratch)>2 and scratch[1]==":":
    tempfile.tempdir = "\\\\?\\" + scratch
sys._relay_test_temp=Path(tempfile.gettempdir())
sys.path.insert(0, os.getcwd())
class Result(unittest.TextTestResult):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.issues=[]
    def record(self,test,err):
        if len(self.issues)>=5:
            return
        kind,exc,tb=err
        frames=[]
        for frame in traceback.extract_tb(tb):
            try:
                name=Path(frame.filename).relative_to(os.getcwd()).as_posix()
            except ValueError:
                continue
            if len(name)<=200:
                frames.append([name,frame.lineno])
        message=str(exc).splitlines()
        self.issues.append(dict(test=test.id()[:160],kind=kind.__name__[:80],frames=frames[-3:],message=message[0][:320] if message else ""))
    def addFailure(self,test,err):
        super().addFailure(test,err)
        self.record(test,err)
    def addError(self,test,err):
        super().addError(test,err)
        self.record(test,err)
    def addSubTest(self,test,subtest,err):
        super().addSubTest(test,subtest,err)
        if err is not None:
            self.record(test,err)
suite = unittest.defaultTestLoader.discover('.', pattern='test*.py')
result = unittest.TextTestRunner(verbosity=2,resultclass=Result).run(suite)
info=dict(ran=result.testsRun,skipped=len(result.skipped),issues=result.issues)
print('\nRELAY_SUITE '+json.dumps(info,ensure_ascii=False,separators=(',',':')),flush=True)
if not result.wasSuccessful() or result.testsRun <= len(result.skipped):
    sys.exit(1)
print('RELAY_TESTS_OK',result.testsRun-len(result.skipped),'SKIPPED',len(result.skipped))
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
            code, log = launch(folder, sid, RUNNER, seconds)
    head, sep, tail = log.replace("\r\n", "\n").rpartition("\nRELAY_SUITE ")
    if not sep:
        return False, log or f"Python exited with status {code}."
    row, _, footer = tail.partition("\n")
    try:
        info = json.loads(row)
        ran, skipped = info["ran"], info["skipped"]
        if (
            type(ran) is not int
            or type(skipped) is not int
            or not 0 <= skipped <= ran
            or not isinstance(info["issues"], list)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return False, head + "\nInvalid unittest report."
    if report is not None and code in (0, 1):
        report.update(info)
    ok = (
        code == 0
        and ran > skipped
        and not info["issues"]
        and footer.strip() == f"RELAY_TESTS_OK {ran - skipped} SKIPPED {skipped}"
    )
    log = head + "\n" + footer
    return ok, log or f"Python exited with status {code}."
