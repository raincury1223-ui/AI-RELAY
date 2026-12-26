"""Offline development handoff checks. No providers or real projects."""

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
import workspace as ws
from relay import Fault, encode, load, sha, write
from test_desktop import Mock


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        base = patch.object(d, "BASE", self.base / "chats")
        base.start()
        self.addCleanup(base.stop)
        self.ident = str(uuid.uuid4())
        self.folder = d.path_for("codex", self.ident)
        self.root = self.base / "Example folder"
        (self.root / "lib").mkdir(parents=True)
        self.file = self.root / "lib/value.py"
        write(self.file, "x = 1\n")
        write(self.root / "test_value.py", "import unittest\n")
        write(self.root / "private.txt", "DO_NOT_SEND")
        self.scope = ws.scope(self.root, ["lib/value.py"], ["test_value.py"])
        with patch.object(
            d, "snapshot", return_value=("first", False, [("user", "one")])
        ):
            d.enable("codex", self.ident, follow=True)
        self.token = (self.folder / "enabled").read_text()
        self.bind(self.scope)
        self.model = Mock()
        self.prompts = []
        self.edits = {"lib/value.py": "x = 2\n"}

        def step(target, prompt, *args, **kw):
            self.prompts.append(prompt)
            return str(uuid.uuid4()), encode(dict(summary="updated", edits=self.edits))

        self.model.run_step = step

    def bind(self, scope):
        ws.configure(self.folder, self.token, scope)

    def go(self, rows=None):
        return d.process(
            self.folder,
            self.model,
            lambda *_: ("next", True, rows or [("user", "change x")]),
        )

    def test_live_files_and_preview(self):
        write(self.file, "x = 17\n")
        with patch.object(
            d, "snapshot", return_value=("next", True, [("user", "change x")])
        ):
            bundle = d.preview("codex", self.ident, "standard", "", follow=True)
        state = self.go()
        self.assertEqual(self.prompts, [bundle.prompt])
        self.assertIn("x = 17", bundle.prompt)
        self.assertNotIn("DO_NOT_SEND", bundle.prompt)
        self.assertNotIn(str(self.root), bundle.prompt)
        self.assertEqual(self.file.read_text(), "x = 17\n")
        receipt = load(self.folder / (state["workspace_last"]["id"] + ".json"))
        self.assertNotIn("workspace", receipt)
        self.assertNotIn("x = 17", encode(receipt))
        self.assertIsNone(self.go([("user", self.prompts[0])]))

    def test_roundtrip_carries_unmerged_changes(self):
        self.go()
        self.model.left = {"codex": 0.5, "gemini": 0}
        self.edits = {"lib/value.py": "x = 3\n"}
        state = self.go(
            [
                ("user", self.prompts[0]),
                ("assistant", "secret response"),
                ("user", "next"),
            ]
        )
        self.assertEqual(state["hops"], 2)
        self.assertIn("x = 2", self.prompts[1])
        self.assertNotIn("secret response", self.prompts[1])
        self.assertEqual(self.prompts[1].count(ws.hc.WORKSPACE_PREFIX), 1)
        self.assertEqual(ws.review(self.folder, state)[1]["lib/value.py"], "x = 3\n")
        self.assertEqual(self.file.read_text(), "x = 1\n")

    def test_edit_reference_rejected(self):
        self.edits = {"test_value.py": "pass"}
        self.assertEqual(self.go()["reason"], "workspace_denied")

    def test_scope_rejects_paths_and_tests(self):
        for name in (
            "../x.py",
            "lib/../../x.py",
            "C:/x.py",
            "lib\\.env",
            "test_value.py",
            ".git/config.py",
            "credentials.json",
            "lib/x.py:stream",
            "a//b.py",
        ):
            with self.subTest(name=name), self.assertRaises(Fault):
                ws.scope(self.root, [name], [])
        with self.assertRaises(Fault):
            ws.scope(self.root, ["lib/value.py"], [], True)

    def test_no_commands_or_duplicate_keys(self):
        for result in (
            '{"summary":"ok","edits":{},"command":"echo"}',
            '{"summary":"a","summary":"b","edits":{}}',
            '{"summary":"ok","edits":{"../outside":"abc"}}',
        ):
            with self.assertRaises(Fault):
                ws.parse(result, self.scope["editable"])

    def test_live_secret_blocked_before_dispatch(self):
        write(self.file, "Bearer abcdefghijk")
        with self.assertRaisesRegex(Fault, "sensitive"):
            self.go()
        self.assertFalse(self.prompts)

    def test_extended_preview_reserves_full_files_and_latest_request(self):
        write(self.file, "#" + "s" * 158000)
        rows = [("user", "a" * 120000), ("assistant", "ok"), ("user", "newest")]
        with patch.object(d, "snapshot", return_value=("next", True, rows)):
            bundle = d.preview("codex", self.ident, "extended", "")
        self.assertEqual(bundle.messages, [rows[-1]])
        self.assertEqual(len(bundle.project["files"]["lib/value.py"]), 158001)
        self.assertLessEqual(bundle.stats["prompt_bytes"], ws.hc.MAX_PROMPT)

    def test_block_conflicting_merge_or_changed_tests(self):
        state = self.go()
        diff = ws.review(self.folder, state)[2]
        write(self.root / "test_value.py", "# new")
        with self.assertRaisesRegex(Fault, "workspace_conflict"):
            ws.apply_review(self.folder, self.token, state["workspace_last"], sha(diff))
        write(self.file, "x = 9\n")
        with self.assertRaisesRegex(Fault, "workspace_conflict"):
            ws.previous(self.folder, state, ws.snapshot(self.scope))
        self.assertEqual(self.file.read_text(), "x = 9\n")

    def test_backup_merge_bom_crlf_and_tamper(self):
        self.file.write_bytes(b"\xef\xbb\xbfx = 1\r\n")
        state = self.go()
        record = state["workspace_last"]
        out = ws.artifact(self.folder, record["id"])
        diff = ws.review(self.folder, state)[2]
        with self.assertRaisesRegex(Fault, "workspace_conflict"):
            ws.apply_review(self.folder, self.token, record, "wrong")
        self.assertEqual(ws.apply_review(self.folder, self.token, record, sha(diff)), 1)
        self.assertEqual(self.file.read_bytes(), b"\xef\xbb\xbfx = 2\r\n")
        self.assertEqual(
            next(out.glob("backup-*/lib/value.py")).read_bytes(),
            b"\xef\xbb\xbfx = 1\r\n",
        )
        write(self.file, "x = 1\n")
        updated = load(self.folder / "state.json")
        self.assertNotIn("workspace_last", updated)
        self.assertEqual(
            ws.previous(self.folder, updated, ws.snapshot(self.scope))["lib/value.py"],
            "x = 1\n",
        )
        write(out / "result/lib/value.py", "x = 4\n")
        with self.assertRaisesRegex(Fault, "snapshot"):
            ws.review(self.folder, state)

    def test_revocation_during_model_call(self):
        original = self.model.run_step

        def revoke(*a, **kw):
            d.disable("codex", self.ident)
            return original(*a, **kw)

        self.model.run_step = revoke
        self.assertEqual(self.go()["reason"], "changed")
        self.assertFalse((self.folder / "workspaces").exists())

    def test_failed_validation_never_merges(self):
        self.bind(dict(self.scope, tests=True))
        with patch.object(ws, "run_tests", return_value=(False, "failure")):
            state = self.go()
        self.assertEqual(state["reason"], "workspace_test_failed")
        self.assertNotIn("workspace_last", state)
        self.assertEqual(self.file.read_text(), "x = 1\n")
        with self.assertRaises(Fault):
            ws.review(self.folder, state)

    def test_bad_python_fails(self):
        self.edits = {"lib/value.py": "x = ("}
        state = self.go()
        self.assertEqual(state["status"], "paused")
        self.assertNotIn("workspace_last", state)

    def test_unbind_does_not_pass_code(self):
        self.bind(None)
        self.go(
            [
                ("user", ws.INTRO + "private"),
                ("assistant", "project result"),
                ("user", "next"),
            ]
        )
        self.assertNotIn("private", self.prompts[0])
        self.assertNotIn("project result", self.prompts[0])
        self.assertNotIn("lib/value.py", self.prompts[0])

    def test_crash_recovers_review(self):
        state = self.go()
        sending = dict(state, status="sending")
        for k in ("cursor", "workspace_attempt", "workspace_last", "answer", "hops"):
            sending.pop(k, None)
        write(self.folder / "state.json", encode(sending))
        recovered = d.process(self.folder, self.model)
        self.assertIn("x = 2", ws.review(self.folder, recovered)[2])
        self.assertEqual(len(self.prompts), 1)

    @unittest.skipUnless(os.name == "nt", "Windows AppContainer")
    def test_local_container_is_read_only_and_separate(self):
        project = self.base / "test-fixture"
        project.mkdir()
        hidden = self.base / "unshared.txt"
        write(hidden, "unshared")
        write(
            project / "test_boundary.py",
            f"""import unittest
from pathlib import Path
class Boundary(unittest.TestCase):
    def test_read(self):
        with self.assertRaises(PermissionError):
            Path({str(hidden)!r}).read_text()
    def test_write(self):
        with self.assertRaises(PermissionError):
            Path('other.txt').write_text('test')
""",
        )
        ok, log = ws.run_tests(project)
        self.assertTrue(ok, log)

    @unittest.skipUnless(os.name == "nt", "Windows AppContainer")
    def test_timeout_and_zero_tests(self):
        project = self.base / "test-fixture"
        project.mkdir()
        self.assertFalse(ws.run_tests(project)[0])
        write(project / "test_loop.py", "import time\ntime.sleep(15)")
        with self.assertRaisesRegex(Fault, "test_timeout"):
            ws.run_tests(project, seconds=1)

    def test_panel_binds_reviews_and_detaches(self):
        import tkinter as tk

        import panel

        self.bind(None)
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("No Tk")
        root.withdraw()
        with (
            patch.object(panel, "HOME", self.base),
            patch("workspace_panel.messagebox.askyesno", return_value=True),
        ):
            app = panel.Panel(root, offline=True)
            self.addCleanup(app.quit)
            app.show(2)
            app.chats.display([("codex", self.ident, "test")])
            win = app.chats.workspace_dialog()
            win.root = str(self.root)
            win.files = {"lib/value.py": "editable", "test_value.py": "reference"}
            win.refresh()
            win.save()
            self.assertEqual(load(self.folder / "state.json")["workspace"], self.scope)
            self.go()
            app.chats.update()
            dialog = app.chats.workspace_dialog()
            dialog.review()
            root.update_idletasks()
            dialog.win.destroy()
            app.chats.workspace_dialog().detach()
            self.assertNotIn("workspace", load(self.folder / "state.json"))
