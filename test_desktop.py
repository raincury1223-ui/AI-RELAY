import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
from relay import Fault, write
from test_relay import fake_bearer


class Mock:
    def __init__(self):
        self.calls = []
        self.left = {"codex": 0, "gemini": 0.5}

    def probe(self, source, cwd):
        return [
            dict(
                remaining_fraction=self.left[source],
                status="ok",
                fetched_at=time.time(),
            )
        ]

    def run_step(self, source, prompt, cwd, timeout, conversation):
        self.calls.append((source, prompt))
        return str(uuid.uuid4()), "回答"


class Desktop(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        for name in ("BASE", "BRAIN"):
            p = patch.object(d, name, Path(root.name) / name)
            p.start()
            self.addCleanup(p.stop)
        self.ident = str(uuid.uuid4())
        self.folder = d.path_for("codex", self.ident)
        self.model = Mock()
        self.turn = ("first", False, [("user", "第一问")])
        p = patch.object(d, "snapshot", lambda *args: self.turn)
        p.start()
        self.addCleanup(p.stop)
        d.enable("codex", self.ident)
        self.turn = (
            "second",
            True,
            [("user", "上一问"), ("assistant", "答复"), ("user", "继续")],
        )

    def go(self):
        return d.process(self.folder, self.model, inspect=d.snapshot)

    def test_route(self):
        self.assertEqual(self.go()["status"], "done")
        self.assertIsNone(self.go())
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(self.model.calls[0][0], "gemini")
        self.assertIn("答复", self.model.calls[0][1])

    def test_disabled(self):
        d.disable("codex", self.ident)
        self.assertIsNone(self.go())
        self.assertFalse(self.model.calls)

    def test_checkpoint_is_bound_to_failed_turn(self):
        from relay import encode
        write(self.folder / "checkpoint.json", encode({"turn":"first","note":"旧记录"}))
        self.assertNotIn("旧记录",d.continuation_prompt(self.folder,"second",self.turn[2]))
        write(self.folder / "checkpoint.json", encode({"turn":"second","note":"从第三步开始"}))
        self.go()
        self.assertIn("从第三步开始",self.model.calls[0][1])

    def test_sensitive_checkpoint_blocks_dispatch(self):
        from relay import encode
        write(self.folder / "checkpoint.json", encode({"turn":"second","note":fake_bearer()}))
        with self.assertRaisesRegex(Fault,"sensitive"):
            self.go()
        self.assertFalse(self.model.calls)

    def test_old(self):
        d.disable("codex", self.ident)
        d.enable("codex", self.ident)
        self.assertIsNone(self.go())

    def test_unconfirmed(self):
        self.model.left["codex"] = 0.02
        with self.assertRaisesRegex(Fault, "quota_unconfirmed"):
            self.go()
        self.assertFalse(self.model.calls)

    def test_sub_percent_exhaustion_confirmed(self):
        self.model.left["codex"] = None
        with self.assertRaisesRegex(Fault, "quota_unconfirmed"):
            self.go()
        self.model.left["codex"] = 0.008
        self.assertEqual(self.go()["status"], "done")
        self.assertEqual(len(self.model.calls), 1)

    def test_both_empty(self):
        self.model.left["gemini"] = 0
        with self.assertRaisesRegex(Fault, "target_limit"):
            self.go()
        self.assertFalse(self.model.calls)

    def test_error(self):
        for text in (
            "HTTP 429",
            "rate limit exceeded",
            "quota exceeded for tool error",
            "billing quota exhausted",
            "permission denied",
        ):
            self.assertFalse(
                d.gemini_quota(dict(terminationReason="ERROR", error=text))
            )
        self.assertFalse(
            d.gemini_quota(
                dict(terminationReason="USER_CANCELED", error="quota exhausted")
            )
        )
        self.assertTrue(
            d.gemini_quota(
                dict(terminationReason="ERROR", error="weekly usage limit exceeded")
            )
        )

    def test_secret(self):
        self.turn = ("b", True, [("user", fake_bearer())])
        with self.assertRaisesRegex(Fault, "sensitive"):
            self.go()
        self.assertFalse(self.model.calls)

    def test_hook(self):
        f = d.path_for("gemini", self.ident)
        p = d.transcript(self.ident)
        p.parent.mkdir(parents=True)
        write(
            p,
            '{"type":"USER_INPUT","source":"USER_EXPLICIT","content":"先前的问题","step_index":1}\n',
        )
        with patch.object(d, "snapshot", lambda s, i, r, *a: d.gemini_snapshot(i, r)):
            d.enable("gemini", self.ident)
        with p.open("a", encoding="utf8") as fp:
            fp.write(
                '{"type":"USER_INPUT","source":"USER_EXPLICIT","content":"继续","step_index":2}\n'
            )
        event = dict(
            hookEventName="Stop",
            conversationId=self.ident,
            terminationReason="ERROR",
            error="weekly usage limit exceeded",
            lastUserInput="继续",
        )
        d.record_stop(event)
        self.model.left = {"codex": 0.2, "gemini": 0}
        s = d.process(f, self.model, inspect=lambda s, i, r: d.gemini_snapshot(i, r))
        self.assertEqual(s["target"], "codex")

    def test_id(self):
        with self.assertRaises(Fault):
            d.path_for("codex", "../private")

    def test_trailing_partial_jsonl_and_preview_title(self):
        ident = str(uuid.uuid4())
        folder = d.path_for("gemini", ident)
        folder.mkdir(parents=True, exist_ok=True)
        p = d.transcript(ident)
        p.parent.mkdir(parents=True, exist_ok=True)
        write(
            p,
            '{"type":"USER_INPUT","source":"USER_EXPLICIT","content":"推导 Arrhenius 活化能置信区间","step_index":1}\n'
            '{"type":"PLANNER_RESPONSE","status":"DONE","content":"好的，如下："}\n'
            '{"type":"PLANNER_RESPONSE","status":"IN_PROGR',
        )
        turn, failed, msgs = d.gemini_snapshot(ident, folder)
        self.assertEqual(turn, "1")
        self.assertFalse(failed)
        self.assertEqual(len(msgs), 2)
        self.assertIn("Arrhenius", d._gemini_preview(p))

    def test_partial_next_turn_never_dispatches_previous_quota_error(self):
        folder = d.path_for("gemini", self.ident)
        p = d.transcript(self.ident)
        p.parent.mkdir(parents=True)
        d.enable("gemini", self.ident)
        self.model.left = {"codex": 0.5, "gemini": 0}
        first = (
            '{"type":"USER_INPUT","source":"USER_EXPLICIT",'
            '"content":"old","step_index":1}\n'
        )
        partial = '{"type":"USER_INPUT","source":"USER_EXPLICIT","content":"new'
        error = (
            '{"source":"MODEL","status":"ERROR",'
            '"content":"weekly usage limit exceeded"}\n'
        )

        def poll():
            return d.process(
                folder, self.model, inspect=lambda s, i, r: d.gemini_snapshot(i, r)
            )

        write(p, first + error + partial)
        self.assertIsNone(poll())
        self.assertFalse(self.model.calls)
        write(p, first + error + "null\n")
        with self.assertRaisesRegex(Fault, "transcript"):
            poll()
        self.assertFalse(self.model.calls)
        write(p, first)
        d.record_stop(
            dict(
                hookEventName="Stop",
                conversationId=self.ident,
                lastUserInput="old",
                terminationReason="ERROR",
                error="weekly usage limit exceeded",
            )
        )
        self.assertTrue(d.gemini_snapshot(self.ident, folder)[1])
        write(p, first + partial)
        self.assertIsNone(poll())
        self.assertFalse(self.model.calls)
        write(p, first + partial + '","step_index":2}\n' + error)
        self.assertEqual(poll()["turn"], "2")
        self.assertIsNone(poll())
        self.assertEqual(len(self.model.calls), 1)

    def test_malformed_checkpoint_raises_fault(self):
        write(self.folder / "checkpoint.json", "{not valid json")
        with self.assertRaisesRegex(Fault, "checkpoint"):
            d.continuation_prompt(self.folder, "second", self.turn[2])
        write(self.folder / "checkpoint.json", '{"turn":"second","note":123}')
        with self.assertRaisesRegex(Fault, "checkpoint"):
            d.continuation_prompt(self.folder, "second", self.turn[2])

    def test_setup_desktop_status_and_unregister(self):
        import json
        import os
        import subprocess
        import sys

        import setup_desktop

        cfg = d.BASE / "hooks.json"
        lnk = d.BASE / "AI Relay Desktop Monitor.lnk"
        d.BASE.mkdir(parents=True, exist_ok=True)
        write(
            cfg,
            json.dumps(
                {
                    "user-lint": {"Stop": []},
                    "ai-relay-desktop": {"Stop": [{"hooks": []}]},
                }
            ),
        )
        # Foreign/unowned shortcut file must NOT be treated as owned or deleted
        write(lnk, "foreign-shortcut-stub")
        self.assertEqual(
            setup_desktop.status(cfg, lnk),
            {"hook_registered": True, "startup_shortcut": False},
        )
        res_foreign = setup_desktop.unregister(cfg, lnk)
        self.assertEqual(
            res_foreign, {"removed_hook": True, "removed_shortcut": False}
        )
        self.assertTrue(lnk.exists())
        remaining = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(list(remaining.keys()), ["user-lint"])
        lnk.unlink()
        if os.name == "nt" and not hasattr(sys, "_relay_test_temp"):
            ps = str(
                Path(os.environ.get("SystemRoot", r"C:\Windows"))
                / "System32/WindowsPowerShell/v1.0/powershell.exe"
            )
            script = Path(setup_desktop.__file__).resolve().with_name("desktop.py")
            pyw = Path(sys.executable).with_name("pythonw.exe")
            if not pyw.is_file():
                pyw = Path(sys.executable)
            subprocess.run(
                [
                    ps,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    """$ErrorActionPreference = 'Stop'
                    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK)
                    $s.TargetPath = $env:PYW
                    $s.Arguments = '-B "' + $env:SCR + '" monitor'
                    $s.Save()""",
                ],
                env=dict(os.environ, LNK=str(lnk), PYW=str(pyw), SCR=str(script)),
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertEqual(
                setup_desktop.status(cfg, lnk),
                {"hook_registered": False, "startup_shortcut": True},
            )
            res_owned = setup_desktop.unregister(cfg, lnk)
            self.assertEqual(
                res_owned, {"removed_hook": False, "removed_shortcut": True}
            )
            self.assertFalse(lnk.exists())
