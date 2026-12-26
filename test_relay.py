import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import engines
from guard import Job, run
from relay import (
    Fault,
    Relay,
    accept,
    check,
    create,
    default_home,
    exclusive,
    filename,
    health,
    load,
    validate,
    write,
)


def fake_bearer():
    """Generate dummy credentials at test time, never exempt a test file from checks."""
    return "Bearer " + "abcdefghijk"


def task():
    return dict(
        first="codex",
        goal="calculate",
        policy="local_only",
        inputs={"value.txt": "13"},
        steps=[
            dict(file="value.txt", instruction="multiply by 3", exact="39"),
            dict(file="value.txt", instruction="add 5", exact="44"),
        ],
    )


class Fake:
    def __init__(self):
        self.calls = []
        self.outcomes = []
        self.t = 10000
        self.amounts = dict(codex=0.85, gemini=0.80)

    def probe(self, who, cwd):
        left = self.amounts[who]
        if left is None:
            return []
        return [
            dict(
                status="ok",
                remaining_fraction=left,
                resets_at=self.t + 180,
                fetched_at=self.t,
            )
        ]

    def run_step(self, who, prompt, cwd, timeout):
        d = json.loads(prompt.split("\n", 1)[1])
        x = int(d["files"]["value.txt"])
        self.calls.append((who, x))
        if self.outcomes:
            result = self.outcomes.pop(0)
            if isinstance(result, Exception):
                raise result
            if callable(result):
                result()
            elif result is not None:
                return result
        return json.dumps({"content": str(x * 3 if d["step"] == 1 else x + 5)})


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.f = Fake()
        self.root = create(task(), self.base)

    def go(self, resume=False):
        return Relay(self.root, self.f, lambda: self.f.t, lambda _: None).run(resume)

    def test_unknown_then_quota(self):
        self.f.amounts["codex"] = None
        self.f.outcomes = [Fault("quota")]
        self.assertEqual(self.go()["status"], "done")
        self.assertEqual(self.f.calls, [("codex", 13), ("gemini", 13), ("gemini", 39)])

    def test_both_directions(self):
        for a, b in [("codex", "gemini"), ("gemini", "codex")]:
            self.f = Fake()
            self.root = create(dict(task(), first=a), self.base)
            self.f.outcomes = [lambda provider=a: self.f.amounts.update({provider: 0.03})]
            s = self.go()
            self.assertEqual(self.f.calls, [(a, 13), (b, 39)])
            self.assertEqual(s["epoch"], 1)
            self.assertEqual((self.root / "result/value.txt").read_text(), "44")
            self.assertEqual(load(self.root / "TASK.json")["inputs"]["value.txt"], "13")

    def test_weekly(self):
        def w(x):
            return dict(status="ok",remaining_fraction=x,fetched_at=1200,resets_at=2000)
        self.assertEqual(health([w(0.8), w(0.03)], 1201)[0], 0.03)
        self.assertIsNone(health([w(0.02)], 1700)[0])

    def test_transient(self):
        self.f.outcomes = [Fault("transient")] * 2
        s = self.go()
        self.assertEqual(s["status"], "done")
        self.assertEqual((s["cooldown"], s["switches"]), ({}, 0))

    def test_retry_limit(self):
        self.f.outcomes = [Fault("transient")] * 3
        s = self.go()
        self.assertEqual(
            (s["reason"], s["switches"], len(self.f.calls)), ("transient", 0, 3)
        )

    def test_interrupted(self):
        self.f.outcomes = [None, Fault("quota")]
        s = self.go()
        self.assertEqual(s["status"], "done")
        self.assertEqual(self.f.calls, [("codex", 13), ("codex", 39), ("gemini", 39)])

    @unittest.skipIf(hasattr(sys,"_relay_test_temp"),"requires a host process tree")
    def test_real_job_tree(self):
        target = self.base / "heartbeat"
        child = "import time,pathlib\nwhile True:\n pathlib.Path('heartbeat').write_text(str(time.time()))\n time.sleep(.04)"
        parent = (
            "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',"
            + repr(child)
            + "]);time.sleep(30)"
        )
        with Job([sys.executable, "-c", parent], self.base):
            for _ in range(80):
                if target.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(target.exists())
        size = target.stat().st_mtime_ns
        time.sleep(0.3)
        self.assertEqual(target.stat().st_mtime_ns, size)

    @unittest.skipIf(hasattr(sys,"_relay_test_temp"),"requires a host subprocess")
    def test_timeout(self):
        with self.assertRaisesRegex(Fault, "timeout"):
            run(
                [sys.executable, "-c", "import time;time.sleep(20)"],
                self.base,
                timeout=0.4,
            )

    def test_both_empty_resume(self):
        self.f.outcomes = [Fault("quota"), Fault("quota")]
        s = self.go()
        self.assertEqual(s["status"], "waiting")
        self.assertEqual(self.go()["status"], "waiting")
        self.f.t = s["wake"] + 1
        self.assertEqual(self.go()["status"], "done")

    def test_handoff_limit(self):
        self.root = create(dict(task(), max_handoffs=0), self.base)
        self.f.amounts["codex"] = 0.01
        self.assertEqual(self.go()["reason"], "handoff_limit")

    def test_pauses(self):
        for kind in ("approval", "auth", "timeout", "billing", "stop_failed"):
            self.root = create(task(), self.base)
            self.f.outcomes = [Fault(kind)]
            s = self.go()
            self.assertEqual(
                (s["status"], s["reason"], s["switches"]), ("paused", kind, 0)
            )

    def test_privacy(self):
        for text in (
            fake_bearer(),
            "sk-" + "test-1234567890",
            "API_KEY=" + "123456",
            "-----BEGIN " + "PRIVATE KEY-----",
            "\\".join(("C:", "Users", "alice", "secret.txt")),
            "/".join(("", "Users", "alice", "notes.md")),
            "/".join(("", "home", "bob", "data.csv")),
        ):
            with self.assertRaises(Fault):
                check(text)
        for f in (
            "../file.txt",
            "con.txt",
            ".env",
            "password.txt",
            "a.txt:foo",
            "a/b.json",
        ):
            with self.assertRaises(Fault):
                filename(f)
        self.f.outcomes = [json.dumps({"content":fake_bearer()})]
        self.assertEqual(self.go()["reason"], "sensitive")
        self.assertFalse(list((self.root / "quarantine").iterdir()))

    def test_single_owner(self):
        with exclusive(self.root):
            with self.assertRaisesRegex(Fault, "busy"):
                self.go()

    def test_low_is_not_empty(self):
        self.f.amounts.update(codex=0.06, gemini=0.02)
        self.assertEqual(self.go()["status"], "done")
        self.assertEqual(self.f.calls, [("codex", 13), ("codex", 39)])

    def test_empty_then_unknown(self):
        self.f.amounts.update(codex=0, gemini=None)
        self.assertEqual(self.go()["status"], "done")
        self.assertEqual(self.f.calls, [("gemini", 13), ("gemini", 39)])

    def test_reset_reprobe(self):
        def depletion():
            self.f.amounts["codex"] = 0
            raise Fault("quota")

        self.f.outcomes = [depletion]
        self.assertEqual(self.go()["cooldown"]["codex"], self.f.t + 180)

    def test_no_accidental_disk_transfer(self):
        def dirty(who, request, cwd, seconds):
            (cwd / "unexpected.txt").write_text("sentinel")
            raise Fault("quota")

        self.f.run_step = dirty
        s = self.go()
        self.assertEqual((s["reason"], s["switches"]), ("unexpected_write", 0))
        self.assertEqual(
            len(list((self.root / "quarantine").glob("*/unexpected.txt"))), 1
        )

    def test_restart_after_crash(self):
        s = load(self.root / "STATE.json")
        s.update(status="running")
        write(self.root / "STATE.json", json.dumps(s))
        s = self.go(True)
        self.assertEqual((s["epoch"], s["status"]), (1, "done"))
        self.assertEqual(s["events"][0]["reason"], "interrupted")

    def test_bool_ignored(self):
        self.assertIsNone(
            health([dict(status="ok", remaining_fraction=False, fetched_at=100)], 100)[
                0
            ]
        )

    def test_verify_recovery(self):
        self.f.outcomes = [None, '{"content":"45"}']
        s = self.go()
        self.assertEqual(s["reason"], "validation")
        self.assertTrue(list((self.root / "quarantine").iterdir()))
        self.assertEqual(self.go(True)["status"], "done")
        self.assertEqual(self.f.calls[-1], ("codex", 39))

    def test_tamper(self):
        self.f.outcomes = [None, Fault("auth")]
        s = self.go()
        write(self.root / "snapshots" / s["accepted"][0]["id"] / "content.txt", "42")
        self.assertEqual(self.go(True)["reason"], "snapshot")

    def test_extended_validators_max_bytes_and_model(self):
        step = {
            "file": "out.py",
            "contains": ["def solve"],
            "not_contains": ["TODO", "NotImplementedError"],
            "regex": [r"^def solve\("],
        }
        accept(step, "def solve(x):\n    return x + 1\n")
        with self.assertRaisesRegex(Fault, "validation"):
            accept(step, "def solve(x):\n    # TODO\n    return x\n")
        with self.assertRaisesRegex(Fault, "validation"):
            accept(step, "x = 1\n# def solve\n")
        with self.assertRaisesRegex(Fault, "test"):
            validate(
                dict(
                    task(),
                    steps=[dict(file="value.txt", instruction="x", regex=["[unclosed"])],
                )
            )
        validate(dict(task(), max_bytes=128000, gemini_model="gemini-4-hydrogen"))
        with self.assertRaisesRegex(Fault, "limits"):
            validate(dict(task(), max_bytes=512))
        with self.assertRaisesRegex(Fault, "task"):
            validate(dict(task(), gemini_model="bad model/name"))

    def test_env_overrides_and_invalid_probe_json(self):
        fake_bin = self.base / "fake_codex"
        fake_bin.write_text("stub", encoding="utf-8")
        with mock.patch.dict(
            os.environ,
            {
                "AI_RELAY_HOME": str(self.base / "custom_home"),
                "AI_RELAY_CODEX_BIN": str(fake_bin),
                "AI_RELAY_GEMINI_MODEL": "gemini-4-hydrogen",
            },
        ):
            self.assertEqual(default_home(), self.base / "custom_home")
            self.assertEqual(engines.binary("codex"), str(fake_bin))
            self.assertEqual(engines.Engines().model, "gemini-4-hydrogen")
        with mock.patch("engines.run", return_value=(0, "not-json", "")), mock.patch(
            "engines.binary", return_value="agy"
        ):
            self.assertEqual(engines.Engines().probe("gemini", self.base), [])

    def test_code_friendly_privacy_no_false_positives(self):
        for ok_file in ("tokenizer.py", "token_bucket.py", "secretary.md"):
            self.assertEqual(filename(ok_file), ok_file)
        for bad_file in ("access_token.json", "tokens.txt", "my_secret.py"):
            with self.assertRaises(Fault):
                filename(bad_file)
        for ok_code in (
            "password = " + "None",
            "SECRET = re.compile(" + "'sample')",
            'cookie = ""',
            'api_key = os.getenv("OPENAI_API_KEY")',
            "secret = os.environ.get('APP_SECRET')",
            'def connect(token: str = ""):',
            'api_key = ' + '"<YOUR_KEY>"',
        ):
            self.assertEqual(check(ok_code), ok_code)
        for bad_code in ('password = ' + '"MyRealPassword99"', "api_key=" + "'liveKey987654'",'secret = ' + '"re.compile(example)"'):
            with self.assertRaises(Fault):
                check(bad_code)


if __name__ == "__main__":
    unittest.main()
