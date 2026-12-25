import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
from relay import Fault, write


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
        write(self.folder / "checkpoint.json", encode({"turn":"second","note":"Bearer abcdefghijk"}))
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
        self.turn = ("b", True, [("user", "Bearer abcdefghijk")])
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
        with patch.object(d, "snapshot", lambda s, i, r: d.gemini_snapshot(i, r)):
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
