"""Optional local unittest runner. Never fall back to a host shell or interpreter."""

import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from guard import Fault

RUNNER = r"""
import os, sys, unittest, tempfile
from pathlib import Path
# AppContainer's TempState has a long prefix. Allow nested test projects to
# exceed MAX_PATH even when the machine-wide setting is disabled.
scratch = tempfile.gettempdir()
if len(scratch)>2 and scratch[1]==":":
    tempfile.tempdir = "\\\\?\\" + scratch
sys._relay_test_temp=Path(tempfile.gettempdir())
sys.path.insert(0, os.getcwd())
suite = unittest.defaultTestLoader.discover('.', pattern='test*.py')
result = unittest.TextTestRunner(verbosity=2).run(suite)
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


def run_tests(project, seconds=20):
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
    ok = code == 0 and "\nRELAY_TESTS_OK " in "\n" + log
    return ok, log or f"Python exited with status {code}."
