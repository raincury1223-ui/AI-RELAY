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


def environment(**overrides):
    # patch.dict clears and restores the native environment on exit. On Windows
    # that loses empty GIT_CONFIG_VALUE_* entries inherited by later Git calls.
    # This mock changes only Python's os.environ mapping. Child processes still
    # inherit the native environment. Pass env= explicitly to test child overrides.
    return mock.patch.object(os, "environ", {**os.environ, **overrides})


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

    def test_explicit_task_fallback(self):
        cfg = dict(url="http://127.0.0.1:11434/v1/chat/completions", model="local")
        self.f.amounts.update(codex=0, gemini=0)
        with mock.patch.object(
            engines.Fallback,
            "ask",
            side_effect=['{"content":"39"}', '{"content":"44"}'],
        ) as ask:
            self.root = create(dict(task(), fallback=cfg), self.base)
            self.assertEqual(self.go()["status"], "waiting")
            ask.assert_not_called()
            self.root = create(dict(task(), first="auto"), self.base, fallback=cfg)
            result = self.go()
        self.assertEqual(result["status"], "done")
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(
            [a["engine"] for a in result["accepted"]], ["fallback", "fallback"]
        )
        self.assertEqual(self.f.calls, [])

    def test_fallback_never_runs_on_stale_cooldown(self):
        cfg = dict(url="http://127.0.0.1:11434/v1/chat/completions", model="local")
        self.root = create(task(), self.base, fallback=cfg)
        self.f.amounts.update(codex=0, gemini=0)
        with (
            mock.patch.object(engines.Fallback, "ask") as ask,
            mock.patch("relay.both_empty", return_value=False),
        ):
            self.assertEqual(self.go()["status"], "waiting")
            ask.assert_not_called()

    def test_fallback_limits(self):
        for url in (
            "http://example.com/v1/chat/completions",
            "https://example.com/other",
            "http://localhost:99999/chat/completions",
            "https://example.com/chat/completions?data=foo",
        ):
            with self.assertRaises(Fault):
                engines.Fallback(dict(url=url, model="m"))
        with (
            environment(AI_RELAY_FALLBACK_URL=""),
            self.assertRaisesRegex(Fault, "fallback_auth"),
        ):
            engines.Fallback(
                dict(url="https://example.com/v1/chat/completions", model="m")
            ).ask("answer")
        f = engines.Fallback(
            dict(url="http://127.0.0.1:11434/v1/chat/completions", model="m")
        )
        with mock.patch("http.client.HTTPConnection") as http:
            with self.assertRaisesRegex(Fault, "sensitive"):
                f.ask(fake_bearer())
            http.assert_not_called()
            response = http.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaisesRegex(Fault, "fallback_http"):
                f.ask("hello")
            response.status = 200
            response.read.return_value = json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                                "tool_calls": [{}],
                            },
                        }
                    ]
                }
            )
            with self.assertRaisesRegex(Fault, "fallback_response"):
                f.ask("hello")
            self.assertEqual(f.messages, [])

    @unittest.skipIf(hasattr(sys, "_relay_test_temp"), "requires host loopback")
    def test_loopback_fallback_transcript(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        requests = []

        class Local(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                requests.append((self.path, self.headers.get("Authorization"), payload))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    b'{"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"ok"}}]}'
                )

        with HTTPServer(("127.0.0.1", 0), Local) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = engines.Fallback(
                    dict(
                        url=f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                        model="local",
                    )
                )
                with environment(AI_RELAY_FALLBACK_KEY="unused"):
                    for prompt in ("draft", "correction"):
                        self.assertEqual(client.ask(prompt), "ok")
            finally:
                server.shutdown()
                thread.join(2)
        path, auth, payload = requests[-1]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertIsNone(auth)
        self.assertNotIn("tools", payload)
        self.assertEqual(
            [m["content"] for m in payload["messages"]], ["draft", "ok", "correction"]
        )

    def test_both_directions(self):
        for a, b in [("codex", "gemini"), ("gemini", "codex")]:
            self.f = Fake()
            self.root = create(dict(task(), first=a), self.base)
            self.f.outcomes = [
                lambda provider=a: self.f.amounts.update({provider: 0.03})
            ]
            s = self.go()
            self.assertEqual(self.f.calls, [(a, 13), (b, 39)])
            self.assertEqual(s["epoch"], 1)
            self.assertEqual((self.root / "result/value.txt").read_text(), "44")
            self.assertEqual(load(self.root / "TASK.json")["inputs"]["value.txt"], "13")

    def test_weekly(self):
        def w(x):
            return dict(
                status="ok", remaining_fraction=x, fetched_at=1200, resets_at=2000
            )

        self.assertEqual(health([w(0.8), w(0.03)], 1201)[0], 0.03)
        self.assertIsNone(health([w(0.02)], 1700)[0])
        explicit = dict(
            status="exhausted",
            remaining_fraction=0.8,
            fetched_at=1200,
            resets_at=2000,
        )
        self.assertEqual(health([explicit], 1201), (0, 2000))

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

    @unittest.skipIf(hasattr(sys, "_relay_test_temp"), "requires a host process tree")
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

    @unittest.skipIf(hasattr(sys, "_relay_test_temp"), "requires a host subprocess")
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
        self.f.outcomes = [json.dumps({"content": fake_bearer()})]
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
                    steps=[
                        dict(file="value.txt", instruction="x", regex=["[unclosed"])
                    ],
                )
            )
        validate(
            dict(
                task(),
                max_bytes=128000,
                gemini_model="gemini-4-hydrogen",
                codex_effort="medium",
            )
        )
        with self.assertRaisesRegex(Fault, "limits"):
            validate(dict(task(), max_bytes=512))
        with self.assertRaisesRegex(Fault, "task"):
            validate(dict(task(), gemini_model="bad model/name"))
        with self.assertRaisesRegex(Fault, "task"):
            validate(dict(task(), codex_effort="turbo"))

    def test_codex_effort_auto_escalation_and_override(self):
        self.assertEqual(engines.default_codex_effort("plain text prompt"), "low")
        self.assertEqual(
            engines.default_codex_effort("AI Relay workspace handoff (v1).\n{}"),
            "medium",
        )
        self.assertEqual(
            engines.default_codex_effort("plain text", effort="high"), "high"
        )
        with environment(AI_RELAY_CODEX_EFFORT="high"):
            self.assertEqual(engines.default_codex_effort("plain text"), "high")
        captured = []

        def fake_run(args, cwd, stdin=b"", timeout=30):
            captured.append(list(args))
            out = (
                '{"type":"thread.started","thread_id":"01a2a3a0-42d7-7a11-8888-111122223333"}\n'
                '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n'
                '{"type":"turn.completed"}\n'
            )
            return 0, out, ""

        with (
            mock.patch("engines.binary", return_value="codex"),
            mock.patch("engines.run", side_effect=fake_run),
        ):
            eng = engines.Engines()
            eng.run_step("codex", "regular chat", self.base, 60)
            eng.run_step(
                "codex", "AI Relay workspace handoff (v1).\n{}", self.base, 60
            )
            engines.Engines(effort="high").run_step("codex", "regular", self.base, 60)
        efforts = [cmd[cmd.index("--effort") + 1] for cmd in captured]
        self.assertEqual(efforts, ["low", "medium", "high"])

    def test_env_overrides_and_invalid_probe_json(self):
        fake_bin = self.base / "fake_codex"
        fake_bin.write_text("stub", encoding="utf-8")
        with environment(
            AI_RELAY_HOME=str(self.base / "custom_home"),
            AI_RELAY_CODEX_BIN=str(fake_bin),
            AI_RELAY_GEMINI_MODEL="gemini-4-hydrogen",
        ):
            self.assertEqual(default_home(), self.base / "custom_home")
            self.assertEqual(engines.binary("codex"), str(fake_bin))
            self.assertEqual(engines.Engines().model, "gemini-4-hydrogen")
        with (
            mock.patch("engines.run", return_value=(0, "not-json", "")),
            mock.patch("engines.binary", return_value="agy"),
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
            "api_key = " + '"<YOUR_KEY>"',
        ):
            self.assertEqual(check(ok_code), ok_code)
        for bad_code in (
            "password = " + '"MyRealPassword99"',
            "api_key=" + "'liveKey987654'",
            "secret = " + '"re.compile(example)"',
        ):
            with self.assertRaises(Fault):
                check(bad_code)

    def test_write_cleans_up_tmp_after_failed_replace(self):
        target = self.base / "write-target.json"
        with mock.patch("relay.os.replace", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                write(target, "body")
        self.assertFalse(target.exists())
        self.assertEqual(list(self.base.glob(".*.tmp")), [])

    def test_json_accept_rejects_nonstandard_constants(self):
        step = dict(file="result.json")
        with self.assertRaises(Fault):
            accept(step, '{"value": NaN}')
        accept(step, '{"value": 1}')

    def test_fallback_probe_fault_waits_instead_of_pausing(self):
        cfg = dict(url="http://127.0.0.1:11434/v1/chat/completions", model="local")
        self.f.amounts.update(codex=0, gemini=0)
        root = create(task(), self.base, fallback=cfg)
        with mock.patch("relay.both_empty", side_effect=Fault("transient")):
            s = Relay(root, self.f, lambda: self.f.t, lambda _: None).run()
        self.assertEqual((s["status"], s["reason"]), ("waiting", "cooldown"))

    def test_codex_task_requires_complete_error_free_turn(self):
        partial = '{"type":"item.completed","item":{"type":"agent_message","text":"PARTIAL"}}\n'
        for stream in (
            partial,
            partial + '{"type":"turn.failed","error":{"message":"boom"}}\n',
        ):
            with (
                mock.patch("engines.binary", return_value="codex"),
                mock.patch("engines.run", return_value=(0, stream, "")),
            ):
                with self.assertRaisesRegex(Fault, "incomplete"):
                    engines.Engines().run_step("codex", "hi", self.base, 30)

    def test_corrupt_state_quarantined_and_logged_with_secret_redaction(self):
        from relay import encode, exclusive, pause_run, record_worker_error

        root = create(task(), self.base)
        write(root / "STATE.json", "{corrupt-json")
        s = Relay(root, self.f).run()
        self.assertEqual((s["status"], s["reason"]), ("paused", "corrupt_state"))
        backups = list((root / "quarantine").glob("STATE-corrupt-*.raw"))
        self.assertEqual(len(backups), 1)
        record_worker_error(root, RuntimeError("boom " + fake_bearer()))
        err_log = (root / "worker-error.log").read_text(encoding="utf-8")
        self.assertIn("[REDACTED]", err_log)
        self.assertNotIn(fake_bearer(), err_log)

        # Orphaned running task without active worker lock pauses immediately
        root2 = create(task(), self.base)
        (root2 / "service").mkdir(exist_ok=True)
        st2 = load(root2 / "STATE.json")
        st2.update(status="running", epoch=2)
        write(root2 / "STATE.json", encode(st2))
        self.assertEqual(pause_run(root2), "paused")
        after = load(root2 / "STATE.json")
        self.assertEqual(
            (after["status"], after["reason"], after["epoch"]),
            ("paused", "manual", 3),
        )
        self.assertFalse((root2 / "pause").exists())
        # Live worker lock falls back to signaling via pause file
        root3 = create(task(), self.base)
        (root3 / "service").mkdir(exist_ok=True)
        with exclusive(root3 / "service"):
            self.assertEqual(pause_run(root3), "signaled")
            self.assertTrue((root3 / "pause").is_file())

    def test_corrupt_state_resumes_from_first_step(self):
        write(self.root / "STATE.json", "{corrupt-json")
        s = Relay(self.root, self.f, lambda: self.f.t, lambda _: None).run()
        self.assertEqual((s["status"], s["reason"]), ("paused", "corrupt_state"))
        self.assertEqual(s["step"], 0)
        done = Relay(self.root, self.f, lambda: self.f.t, lambda _: None).run(
            resume=True
        )
        self.assertEqual(done["status"], "done")
        self.assertEqual((self.root / "result/value.txt").read_text(), "44")

    def test_corrupt_state_survives_blocked_quarantine_and_wrong_types(self):
        from relay import encode, pause_run

        root = create(task(), self.base)
        (root / "quarantine").rmdir()
        (root / "quarantine").write_text("blocked", encoding="utf-8")
        write(root / "STATE.json", "{bad")
        s = Relay(root, self.f, lambda: self.f.t, lambda _: None).run()
        self.assertEqual((s["status"], s["reason"]), ("paused", "corrupt_state"))

        root2 = create(task(), self.base)
        st = load(root2 / "STATE.json")
        st["events"] = {}
        write(root2 / "STATE.json", encode(st))
        s2 = Relay(root2, self.f, lambda: self.f.t, lambda _: None).run(
            resume=True
        )
        self.assertEqual((s2["status"], s2["reason"]), ("paused", "corrupt_state"))

        root3 = create(task(), self.base)
        write(root3 / "STATE.json", "{bad")
        self.assertEqual(pause_run(root3), "paused")
        after = load(root3 / "STATE.json")
        self.assertEqual(
            (after["status"], after["reason"]), ("paused", "corrupt_state")
        )
        self.assertEqual(
            len(list((root3 / "quarantine").glob("STATE-corrupt-*.raw"))), 1
        )


if __name__ == "__main__":
    unittest.main()
