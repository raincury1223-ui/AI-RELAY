"""Offline development handoff checks. No providers or real projects."""

import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
import workspace as ws
from relay import Fault, encode, load, sha, write
from test_desktop import Mock
from test_relay import fake_bearer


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
        write(self.file, fake_bearer())
        with self.assertRaisesRegex(Fault, "sensitive"):
            self.go()
        self.assertFalse(self.prompts)
        state = load(self.folder / "state.json")
        self.assertEqual((state["status"], state["reason"]), ("paused", "sensitive"))

    def test_self_hosting_filter(self):
        for path in [
            Path(__file__).with_name("relay.py"),
            *Path(__file__).parent.glob("test_*.py"),
        ]:
            text = path.read_text(encoding="utf-8")
            self.assertEqual(ws.check(text, max_bytes=ws.BUDGET), text)
            ws.check(encode({path.name: text}), max_bytes=ws.BUDGET)
            with self.assertRaisesRegex(Fault, "sensitive"):
                ws.check(text + "\n" + fake_bearer(), max_bytes=ws.BUDGET)

    def test_binary_resources_are_local_only(self):
        icon = ws.IMAGE_HEADERS[".ico"] + b"LOCAL_IMAGE_CONTENT"
        (self.root / "demo.ico").write_bytes(icon)
        write(self.root / ".gitignore", "cache/\n")
        write(self.root / "LICENSE", "test project")
        self.bind(
            ws.scope(self.root, ["lib/value.py"], ["demo.ico", ".gitignore", "LICENSE"])
        )
        state = self.go()
        out = ws.artifact(self.folder, state["workspace_last"]["id"])
        self.assertEqual((out / "result/demo.ico").read_bytes(), icon)
        self.assertEqual((out / "base/demo.ico").read_bytes(), icon)
        self.assertIn(ws.asset_info(icon)["sha256"], self.prompts[0])
        self.assertNotIn("LOCAL_IMAGE_CONTENT", self.prompts[0])
        (self.root / "demo.ico").write_bytes(icon + b"changed")
        with self.assertRaisesRegex(Fault, "workspace_conflict"):
            ws.review(self.folder, state)
        for name in ("demo.ico", "notes.png", ".gitignore", "LICENSE"):
            with self.assertRaisesRegex(Fault, "workspace_readonly"):
                ws.scope(self.root, [name], [])
        (self.root / "demo.ico").write_bytes(b"not an icon")
        with self.assertRaisesRegex(Fault, "workspace_asset"):
            ws.read_project_file(self.root / "demo.ico")

    def test_explicit_git_import(self):
        with (
            patch.object(ws.shutil, "which", return_value="git"),
            patch.object(ws.subprocess, "run") as git,
        ):
            git.return_value.stdout = b"lib/value.py\0test_value.py\0"
            cfg = ws.tracked_scope(self.root, True)
            self.assertTrue(cfg["tests"])
            self.assertEqual(cfg["editable"], ["lib/value.py"])
            self.assertEqual(cfg["reference"], ["test_value.py"])
            self.assertNotIn("private.txt", ws.snapshot(cfg))
            git.return_value.stdout += b".env\0"
            with self.assertRaisesRegex(Fault, "filename"):
                ws.tracked_scope(self.root)

    def test_larger_project_limits(self):
        keys = [f"module{i}.py" for i in range(ws.LIMIT)]
        ws.scope(self.root, keys, [])
        with self.assertRaisesRegex(Fault, "workspace_scope"):
            ws.scope(self.root, keys + ["extra.py"], [])
        with self.assertRaisesRegex(Fault, "size"):
            ws.bounded([("big.txt", "a" * (ws.BUDGET + 1))])
        with self.assertRaisesRegex(Fault, "size"):
            ws.bounded([("big.ico", b"x" * (ws.ASSET_BUDGET + 1))])
        with self.assertRaisesRegex(Fault, "context"):
            ws.hc.build([("user", "new")], project={"files": {"a.txt": "\n" * 600000}})

    def test_gemini_transfer_bounds_and_role_filter(self):
        large = "模型🙂" * 38000
        task = {
            "messages": [["user", "a" * 180000]],
            "project": {"files": {"a.py": large, "b.py": "x=1"}, "editable": ["a.py"]},
        }
        parts, final = ws.gemini_parts(ws.INTRO + ws.hc.compact(task))
        self.assertTrue(
            all(len(p.encode()) <= ws.GEMINI_PART_BYTES - 100 for p in parts)
        )
        self.assertLessEqual(len(final.encode()), ws.GEMINI_PART_BYTES)
        self.assertEqual("".join(ws.chunks(large, 10001)), large)
        self.assertTrue(all(ws.hc.generated(p) for p in parts + [final]))
        rows = [
            (role, body)
            for p in parts + [final]
            for role, body in [("user", p), ("assistant", "receipt")]
        ]
        self.assertEqual(
            ws.hc.without_project(rows + [("user", "next")]), [("user", "next")]
        )

    def test_gemini_multipart_requires_ack_and_same_chat(self):
        engines = d.Engines()
        ident = str(uuid.uuid4())

        def receive(name, part, cwd, timeout, conversation, resume):
            self.assertTrue(conversation)
            self.assertIn(resume, (None, ident))
            return ident, part.splitlines()[-1]

        with patch.object(engines, "run_step", side_effect=receive) as call:
            result = engines.run_workspace_parts(
                ["first", "second"], "done", self.base, lambda: True
            )
            self.assertEqual(result, (ident, "done"))
            self.assertEqual(
                [c.kwargs["resume"] for c in call.call_args_list], [None, ident, ident]
            )
        with patch.object(engines, "run_step", return_value=(ident, "wrong")) as call:
            with self.assertRaisesRegex(Fault, "workspace_ack"):
                engines.run_workspace_parts(["first"], "done", self.base, lambda: True)
            self.assertEqual(call.call_count, 1)
        with patch.object(engines, "run_step", side_effect=receive):
            with self.assertRaisesRegex(Fault, "changed"):
                engines.run_workspace_parts(
                    ["first"], "done", self.base, iter([True, False]).__next__
                )

        def switch(*args, **kwargs):
            _, answer = receive(*args, **kwargs)
            return (ident if kwargs["resume"] is None else str(uuid.uuid4())), answer

        with patch.object(engines, "run_step", side_effect=switch):
            with self.assertRaisesRegex(Fault, "workspace_session"):
                engines.run_workspace_parts(["first"], "done", self.base, lambda: True)

    def test_extended_preview_reserves_full_files_and_latest_request(self):
        write(self.file, "#" + "s" * 158000)
        rows = [("user", "a" * 120000), ("assistant", "ok"), ("user", "newest")]
        with patch.object(d, "snapshot", return_value=("next", True, rows)):
            bundle = d.preview("codex", self.ident, "extended", "")
        self.assertEqual(bundle.messages, rows)
        self.assertEqual(len(bundle.project["files"]["lib/value.py"]), 158001)
        self.assertGreater(bundle.stats["prompt_bytes"], ws.hc.MAX_PROMPT)
        self.assertLessEqual(bundle.stats["prompt_bytes"], ws.hc.WORKSPACE_PROMPT)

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

    def try_repair(
        self,
        *,
        passed=2,
        retry=None,
        message="2 != 3",
        second_count=2,
        after_test=None,
        wrong_session=False,
        enabled=True,
    ):
        self.bind(dict(self.scope, tests=True, auto_repair=enabled))
        sid = str(uuid.uuid4())
        self.attempts = []

        def step(target, prompt, cwd, timeout, conversation, *, resume=None):
            self.assertTrue(conversation)
            self.assertEqual(target, "gemini")
            self.assertEqual(resume, sid if self.prompts else None)
            self.prompts.append(prompt)
            edits = {"lib/value.py": f"x = {len(self.prompts) + 1}\n"}
            if resume and retry is not None:
                edits = retry
            return (str(uuid.uuid4()) if resume and wrong_session else sid), encode(
                dict(summary="updated", edits=edits)
            )

        def run(path, *, report):
            self.attempts.append((path / "lib/value.py").read_text())
            count = 2 if len(self.attempts) == 1 else second_count
            report.update(ran=count, skipped=0, issues=[])
            if after_test:
                after_test()
            if len(self.attempts) == passed:
                return True, f"RELAY_TESTS_OK {count} SKIPPED 0"
            report["issues"].append(
                dict(
                    test="test_value.Example.test_value",
                    kind="AssertionError",
                    message=message,
                    frames=[["test_value.py", 8], ["outside.py", 5]],
                )
            )
            return False, "private stdout"

        self.model.run_step = step
        with patch.object(ws, "run_tests", side_effect=run):
            return self.go()

    def test_repair_preserves_history_and_limits_feedback(self):
        state = self.try_repair()
        self.assertEqual(state["status"], "done")
        self.assertEqual(self.attempts, ["x = 2\n", "x = 3\n"])
        self.assertEqual(state["workspace_repairs"], 1)
        first, last = state["workspace_history"]
        self.assertFalse(load(ws.artifact(self.folder, first) / "report.json")["ok"])
        self.assertEqual(state["workspace_last"]["id"], last)
        self.assertEqual(ws.review(self.folder, state)[1]["lib/value.py"], "x = 3\n")
        self.assertEqual(self.file.read_text(), "x = 1\n")
        for expected in ("test_value.py", "2 != 3", "AssertionError"):
            self.assertIn(expected, self.prompts[1])
        for excluded in ("outside.py", "private stdout", str(self.root)):
            self.assertNotIn(excluded, self.prompts[1])
        self.assertIsNone(self.go([("user", self.prompts[-1])]))
        self.assertEqual(len(self.prompts), 2)

    def test_repair_bounded(self):
        state = self.try_repair(passed=0)
        self.assertEqual(state["reason"], "repair_limit")
        self.assertEqual(len(self.attempts), 1 + ws.MAX_REPAIRS)
        self.assertNotIn("workspace_last", state)
        self.assertEqual(self.file.read_text(), "x = 1\n")

    def test_repair_success_on_last_attempt(self):
        state = self.try_repair(passed=3)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["hops"], 1)
        self.assertEqual(len(state["workspace_history"]), 3)
        self.assertEqual(ws.review(self.folder, state)[1]["lib/value.py"], "x = 4\n")
        self.bind(dict(self.scope, tests=True))
        current = load(self.folder / "state.json")
        self.assertEqual(current["workspace_last"], state["workspace_last"])

    def test_repair_conflicting_project(self):
        state = self.try_repair(after_test=lambda: write(self.file, "x = 42\n"))
        self.assertEqual(state["reason"], "workspace_conflict")
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.file.read_text(), "x = 42\n")

    def test_repair_interrupted_does_not_replay(self):
        original = self.model.probe

        def probe(*args):
            if self.prompts:
                raise KeyboardInterrupt
            return original(*args)

        self.model.probe = probe
        with self.assertRaises(KeyboardInterrupt):
            self.try_repair()
        self.assertEqual(self.go()["reason"], "dispatch_interrupted")
        self.assertIsNone(self.go())
        self.assertEqual(len(self.prompts), 1)

    def test_repair_timeout_never_resumes(self):
        self.bind(dict(self.scope, tests=True, auto_repair=True))
        with patch.object(ws, "run_tests", side_effect=Fault("test_timeout")):
            state = self.go()
        self.assertEqual(state["reason"], "test_timeout")
        self.assertEqual(len(self.prompts), 1)

    def test_codex_resume_uses_explicit_thread_and_supported_flags(self):
        import engines

        sid = str(uuid.uuid4())
        events = "\n".join(
            [
                '{"type":"thread.started","thread_id":"' + sid + '"}',
                '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}',
                '{"type":"turn.completed"}',
            ]
        )
        with (
            patch.object(engines, "binary", return_value="codex"),
            patch.object(engines, "run", return_value=(0, events, "")) as run,
        ):
            model = engines.Engines(model="mock")
            for resume in (None, sid):
                self.assertEqual(
                    model.run_step("codex", "hi", self.root, 20, True, resume=resume),
                    (sid, "ok"),
                )
        initial, resumed = [call.args[0] for call in run.call_args_list]
        for flag in ("--no-subagents", "--no-read-memories"):
            self.assertIn(flag, initial)
            self.assertNotIn(flag, resumed)
        self.assertEqual(resumed[-3:], ["resume", sid, "-"])
        self.assertIn("read-only", resumed)
        self.assertNotIn("--ephemeral", resumed)

    def test_repair_opt_in_only(self):
        with self.assertRaisesRegex(Fault, "workspace_tests"):
            ws.scope(**dict(self.scope, auto_repair=True))
        self.assertEqual(
            self.try_repair(enabled=False)["reason"], "workspace_test_failed"
        )
        self.assertEqual(len(self.prompts), 1)

    def test_repair_same_reply(self):
        self.assertEqual(
            self.try_repair(retry=self.edits)["reason"], "repair_unchanged"
        )
        self.assertEqual(len(self.attempts), 1)

    def test_repair_guard_test_files(self):
        state = self.try_repair(retry={"test_value.py": "pass"})
        self.assertEqual(state["reason"], "workspace_denied")
        self.assertEqual(len(self.attempts), 1)

    def test_repair_session_mismatch(self):
        self.assertEqual(
            self.try_repair(wrong_session=True)["reason"], "workspace_session"
        )
        self.assertEqual(len(self.attempts), 1)

    def test_repair_requires_coverage(self):
        self.assertEqual(
            self.try_repair(second_count=1)["reason"], "workspace_tests_reduced"
        )

    def test_repair_withholds_secret(self):
        self.assertEqual(self.try_repair(message=fake_bearer())["reason"], "sensitive")
        self.assertEqual(len(self.prompts), 1)

    def test_repair_withholds_absolute_path(self):
        self.assertEqual(self.try_repair(message="open /etc/private")["status"], "done")
        self.assertNotIn("private", self.prompts[-1])

    def test_repair_revocation(self):
        state = self.try_repair(after_test=lambda: d.disable("codex", self.ident))
        self.assertEqual(state["reason"], "changed")
        self.assertEqual(len(self.prompts), 1)

    def test_repair_rechecks_quota(self):
        state = self.try_repair(after_test=lambda: self.model.left.update(gemini=0))
        self.assertEqual(state["reason"], "target_limit")
        self.assertEqual(len(self.prompts), 1)

    def mixed_draft(self):
        self.bind(dict(self.scope, tests=True, create=["extra.py"]))
        self.edits["extra.py"] = "z = 3\n"
        with patch.object(ws, "run_tests", return_value=(True, "ok")):
            state = self.go()
        self.assertIn("allowed_new_files", self.prompts[0])
        self.assertFalse((self.root / "extra.py").exists())
        return state, sha(ws.review(self.folder, state)[2])

    def test_subset_merge_then_discard(self):
        state, digest = self.mixed_draft()

        def subset(path, *, report):
            self.assertEqual((path / "lib/value.py").read_text(), "x = 1\n")
            self.assertEqual((path / "extra.py").read_text(), "z = 3\n")
            report.update(ran=2, skipped=0)
            return True, "ok"

        with patch.object(ws, "run_tests", side_effect=subset):
            self.assertEqual(
                ws.apply_review(
                    self.folder,
                    self.token,
                    state["workspace_last"],
                    digest,
                    ["extra.py"],
                ),
                1,
            )
        updated = load(self.folder / "state.json")
        self.assertIn("extra.py", updated["workspace"]["editable"])
        remaining = ws.review(self.folder, updated)[2]
        self.assertNotIn("extra.py", remaining)
        self.assertIn("lib/value.py", remaining)
        ws.discard(self.folder, self.token, updated["workspace_attempt"])
        updated = load(self.folder / "state.json")
        self.assertNotIn("workspace_last", updated)
        self.assertTrue(updated["workspace"]["tests"])
        self.assertEqual(self.file.read_text(), "x = 1\n")
        self.assertEqual((self.root / "extra.py").read_text(), "z = 3\n")

    def test_subset_blocks_broken_dependency(self):
        state, digest = self.mixed_draft()
        with (
            patch.object(ws, "run_tests", return_value=(False, "missing module")),
            self.assertRaisesRegex(Fault, "workspace_subset"),
        ):
            ws.apply_review(
                self.folder,
                self.token,
                state["workspace_last"],
                digest,
                ["lib/value.py"],
            )
        self.assertEqual(self.file.read_text(), "x = 1\n")
        self.assertFalse((self.root / "extra.py").exists())
        for keys in ([], ["test_value.py"]):
            with self.assertRaisesRegex(Fault, "workspace_denied"):
                ws.apply_review(
                    self.folder, self.token, state["workspace_last"], digest, keys
                )

    def test_new_module_scope_and_conflict(self):
        for name in (
            "test_new.py",
            "lib/other.py",
            "../bad.py",
            "report.txt",
            "setup.py",
            "sitecustomize.py",
        ):
            with self.assertRaises(Fault):
                ws.scope(**dict(self.scope, tests=True, create=[name]))
        with self.assertRaisesRegex(Fault, "workspace_tests"):
            ws.scope(**dict(self.scope, create=["extra.py"]))
        state, digest = self.mixed_draft()
        write(self.root / "extra.py", "y=17")
        with self.assertRaisesRegex(Fault, "workspace_conflict"):
            ws.apply_review(self.folder, self.token, state["workspace_last"], digest)
        self.assertEqual((self.root / "extra.py").read_text(), "y=17")

    def test_cleanup_retains_pending_backups_and_local_edits(self):
        def fixture(index):
            path = ws.artifact(self.folder, sha(str(index)))
            data = {"lib/value.py": "x=1"}
            for key in ("base", "result"):
                ws.store_files(path / key, data)
            write(
                path / "report.json",
                encode(dict(base=ws.hashes(data), result=ws.hashes(data))),
            )
            os.utime(path / "report.json", (1000000000 + index, 1000000000 + index))
            return path

        paths = [fixture(i) for i in range(8)]
        ws.store_files(paths[1] / "backup-local", {"lib/value.py": "saved"})
        write(paths[2] / "result/lib/value.py", "my edits")
        ws.prune(self.folder, dict(workspace_last=dict(id=paths[0].name)))
        self.assertTrue((paths[0] / "result/lib/value.py").exists())
        self.assertFalse((paths[1] / "result").exists())
        self.assertEqual((paths[1] / "backup-local/lib/value.py").read_text(), "saved")
        self.assertEqual((paths[2] / "result/lib/value.py").read_text(), "my edits")
        self.assertTrue(all((p / "result/lib/value.py").exists() for p in paths[3:]))

    def test_resume_command_and_window_details(self):
        import chat_panel
        import sidebar

        for name, verb in (("codex", "resume"), ("gemini", "--conversation")):
            with patch.object(chat_panel, "binary", return_value="C:/Some dir/cli.exe"):
                self.assertIn(
                    verb + " " + self.ident,
                    chat_panel.resume_command(dict(target=name, target_id=self.ident)),
                )
                self.assertFalse(
                    chat_panel.resume_command(
                        dict(target=name, target_id=self.ident + " & echo")
                    )
                )
        windows = [
            dict(
                window_minutes=m,
                status="ok",
                fetched_at=1000,
                resets_at=2000,
                remaining_fraction=x,
            )
            for m, x in [(10080, 0.7), (300, 0.09)]
        ]
        text = sidebar.window_details(windows, 1001)
        self.assertIn("9%", text.splitlines()[0])
        self.assertIn("70%", text.splitlines()[1])
        self.assertFalse(sidebar.window_details(windows, 2001))

    def test_discard_rejects_stale_request(self):
        state = self.go()
        with self.assertRaisesRegex(Fault, "changed"):
            ws.discard(self.folder, self.token, "0" * 64)
        self.assertEqual(
            load(self.folder / "state.json")["workspace_last"], state["workspace_last"]
        )

    def test_desktop_fallback_only_on_double_zero(self):
        self.bind(dict(self.scope, tests=True, auto_repair=True))
        d.set_fallback(
            self.folder,
            self.token,
            dict(url="http://127.0.0.1:11434/v1/chat/completions", model="local"),
        )
        self.model.left["gemini"] = 0

        def test_copy(path, *, report):
            fixed = "x = 3" in (path / "lib/value.py").read_text()
            report.update(
                ran=1,
                skipped=0,
                issues=[]
                if fixed
                else [
                    dict(
                        test="test_value.check",
                        kind="AssertionError",
                        message="2 != 3",
                        frames=[],
                    )
                ],
            )
            return fixed, "ok" if fixed else "failure"

        answers = [
            encode(dict(summary="draft", edits={"lib/value.py": f"x = {n}\n"}))
            for n in (2, 3)
        ]
        with (
            patch.object(d.Fallback, "ask", side_effect=answers) as ask,
            patch.object(ws, "run_tests", side_effect=test_copy),
        ):
            state = self.go()
            self.assertEqual(ask.call_count, 2)
            self.assertIn("failed_tests", ask.call_args.args[0])
        self.assertEqual(state["reason"], "fallback_complete")
        self.assertEqual(state["target"], "fallback")
        self.assertNotIn("target_id", state)
        self.assertNotIn("cursor", state)
        self.assertEqual(ws.review(self.folder, state)[1]["lib/value.py"], "x = 3\n")
        self.assertEqual(self.prompts, [])
        self.assertIsNone(self.go())
        d.set_fallback(self.folder, self.token, None)
        self.assertNotIn("fallback", load(self.folder / "state.json"))

    def test_no_fallback_on_unknown_or_missing_consent(self):
        self.model.left["gemini"] = 0
        with patch.object(d.Fallback, "ask") as ask:
            with self.assertRaisesRegex(Fault, "target_limit"):
                self.go()
            d.set_fallback(
                self.folder,
                self.token,
                dict(url="http://127.0.0.1:11434/v1/chat/completions", model="local"),
            )
            self.model.left["gemini"] = None
            with self.assertRaisesRegex(Fault, "target_limit"):
                self.go()
            ask.assert_not_called()

    def test_scope_change_cancels_third_party(self):
        d.set_fallback(
            self.folder,
            self.token,
            dict(url="http://127.0.0.1:11434/v1/chat/completions", model="local"),
        )
        self.bind(dict(self.scope, tests=True, create=["example.py"]))
        self.assertNotIn("fallback", load(self.folder / "state.json"))

    @unittest.skipUnless(
        os.name == "nt" and not hasattr(sys, "_relay_test_temp"),
        "requires a host AppContainer launcher",
    )
    def test_real_container_subset(self):
        write(
            self.root / "test_value.py",
            "import unittest, extra\nclass Check(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(extra.z,3)\n",
        )
        self.bind(dict(self.scope, tests=True, create=["extra.py"]))
        self.edits["extra.py"] = "z=3\n"
        state = self.go()
        self.assertEqual(state["status"], "done")
        digest = sha(ws.review(self.folder, state)[2])
        with self.assertRaisesRegex(Fault, "workspace_subset"):
            ws.apply_review(
                self.folder,
                self.token,
                state["workspace_last"],
                digest,
                ["lib/value.py"],
            )
        self.assertEqual(self.file.read_text(), "x = 1\n")
        self.assertEqual(
            ws.apply_review(
                self.folder, self.token, state["workspace_last"], digest, ["extra.py"]
            ),
            1,
        )
        remaining = load(self.folder / "state.json")
        diff = ws.review(self.folder, remaining)[2]
        self.assertEqual(
            ws.apply_review(
                self.folder, self.token, remaining["workspace_last"], sha(diff)
            ),
            1,
        )
        self.assertEqual(self.file.read_text(), "x = 2\n")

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

    def test_paused_receipt_recovers_completed_workspace_draft(self):
        from relay import sha

        state = self.go()
        paused = dict(state, status="paused", reason="fallback_complete")
        for k in ("cursor", "hops"):
            paused.pop(k, None)
        ticket = sha("codex" + self.ident + state["turn"])
        write(self.folder / (ticket + ".json"), encode(paused))
        sending = dict(state, status="sending")
        for k in ("cursor", "workspace_last", "answer", "hops"):
            sending.pop(k, None)
        write(self.folder / "state.json", encode(sending))
        recovered = d.process(self.folder, self.model)
        self.assertEqual(recovered["status"], "paused")
        self.assertEqual(recovered["reason"], "fallback_complete")
        self.assertEqual(recovered["workspace_last"], state["workspace_last"])
        self.assertIn("x = 2", ws.review(self.folder, recovered)[2])
        self.assertEqual(len(self.prompts), 1)

    @unittest.skipUnless(
        os.name == "nt" and not hasattr(sys, "_relay_test_temp"),
        "requires a host AppContainer launcher",
    )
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

    @unittest.skipUnless(
        os.name == "nt" and not hasattr(sys, "_relay_test_temp"),
        "requires a host AppContainer launcher",
    )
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
            third = app.chats.third_dialog()
            third.update_idletasks()
            third.destroy()
            win = app.chats.workspace_dialog()
            win.tests.set(True)
            win.sync_tests()
            win.repair.set(True)
            win.tests.set(False)
            win.sync_tests()
            self.assertFalse(win.repair.get())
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

    def test_structured_patches_and_rejections(self):
        base = {"lib/value.py": "def calc(x):\n    y = x + 1\n    return y\n"}
        summary, resolved = ws.parse(
            encode(
                {
                    "summary": "更新返回值",
                    "patches": {
                        "lib/value.py": [
                            {"search": "    y = x + 1\n", "replace": "    y = x + 10\n"}
                        ]
                    },
                }
            ),
            ["lib/value.py"],
            base,
        )
        self.assertEqual(summary, "更新返回值")
        self.assertIn("y = x + 10", resolved["lib/value.py"])
        # Ambiguous search string (appears twice) must be rejected
        dup_base = {"lib/value.py": "a = 1\na = 1\n"}
        with self.assertRaisesRegex(Fault, "workspace_response"):
            ws.parse(
                encode(
                    {
                        "summary": "ambiguous",
                        "patches": {
                            "lib/value.py": [{"search": "a = 1\n", "replace": "a = 2\n"}]
                        },
                    }
                ),
                ["lib/value.py"],
                dup_base,
            )
        # Overlap between edits and patches on the same file must be rejected
        with self.assertRaisesRegex(Fault, "workspace_response"):
            ws.parse(
                encode(
                    {
                        "summary": "overlap",
                        "edits": {"lib/value.py": "a = 2\n"},
                        "patches": {
                            "lib/value.py": [
                                {"search": "y = x + 1", "replace": "y = x + 2"}
                            ]
                        },
                    }
                ),
                ["lib/value.py"],
                base,
            )
        # Unauthorized file in patches must raise workspace_denied
        with self.assertRaisesRegex(Fault, "workspace_denied"):
            ws.parse(
                encode(
                    {
                        "summary": "denied",
                        "patches": {
                            "test_value.py": [{"search": "x", "replace": "y"}]
                        },
                    }
                ),
                ["lib/value.py"],
                base,
            )

    def test_changed_scope_narrows_to_modified_modules_and_imports(self):
        import shutil
        import subprocess

        git = shutil.which("git")
        if not git:
            self.skipTest("No git")
        repo = self.base / "git-changed"
        repo.mkdir()
        write(repo / "helper.py", "OFFSET = 5\n")
        write(repo / "core.py", "import helper\ndef run(v):\n    return v + helper.OFFSET\n")
        write(repo / "unrelated.py", "UNRELATED = True\n")
        write(
            repo / "test_core.py",
            "import unittest, core\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(core.run(2), 7)\n",
        )
        write(
            repo / "test_unrelated.py",
            "import unittest, unrelated\nclass U(unittest.TestCase):\n    def test_u(self):\n        self.assertTrue(unrelated.UNRELATED)\n",
        )
        for cmd in (
            ["init"],
            ["config", "user.email", "test@example.com"],
            ["config", "user.name", "Tester"],
            ["add", "."],
            ["commit", "-m", "init"],
        ):
            subprocess.run([git, *cmd], cwd=repo, check=True, capture_output=True)
        # Modify only core.py
        write(repo / "core.py", "import helper\ndef run(v):\n    return v + helper.OFFSET + 1\n")
        cfg = ws.changed_scope(repo, tests=True)
        self.assertEqual(cfg["editable"], ["core.py"])
        self.assertIn("helper.py", cfg["reference"])
        self.assertIn("test_core.py", cfg["reference"])
        self.assertNotIn("unrelated.py", cfg["editable"] + cfg["reference"])
        self.assertNotIn("test_unrelated.py", cfg["reference"])

    def test_lone_cr_and_bom_edits_remain_reviewable(self):
        cases = ["x = 2\ry = 3\n", "x = 2\r\ry = 3\n", "\ufeffx = 2\n"]
        for i, payload in enumerate(cases):
            self.model.left = (
                {"codex": 0, "gemini": 0.5}
                if i % 2 == 0
                else {"codex": 0.5, "gemini": 0}
            )
            self.edits = {"lib/value.py": payload}
            state = self.go()
            expected = ws.normalize_text(payload)
            live, proposed, _ = ws.review(self.folder, state)
            self.assertEqual(proposed["lib/value.py"], expected)

    def test_bad_edit_types_are_protocol_errors_not_secrets(self):
        for result in (
            encode({"summary": "ok", "edits": {"lib/value.py": ["x"]}}),
            encode({"summary": 5, "edits": {"lib/value.py": "x"}}),
        ):
            with self.assertRaisesRegex(Fault, "workspace_response"):
                ws.parse(result, ["lib/value.py"])

    def test_changed_scope_resolves_relative_package_imports(self):
        import shutil
        import subprocess

        git = shutil.which("git")
        if not git:
            self.skipTest("No git")
        repo = self.base / "git-package"
        (repo / "pkg").mkdir(parents=True)
        write(repo / "pkg/__init__.py", "PACKAGE = True\n")
        write(repo / "pkg/helper.py", "VALUE = 5\n")
        write(
            repo / "pkg/core.py",
            "from .helper import VALUE\n\ndef run(v):\n    return v + VALUE\n",
        )
        write(repo / "helper.py", "WRONG = 99\n")
        write(repo / "unrelated.py", "UNRELATED = True\n")
        write(
            repo / "test_core.py",
            "import unittest\nfrom pkg.core import run\nclass T(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertEqual(run(2), 7)\n",
        )
        for cmd in (
            ["init"],
            ["config", "user.email", "test@example.com"],
            ["config", "user.name", "Tester"],
            ["add", "."],
            ["commit", "-m", "init"],
        ):
            subprocess.run([git, *cmd], cwd=repo, check=True, capture_output=True)
        write(
            repo / "pkg/core.py",
            "from .helper import VALUE\n\ndef run(v):\n    return v + VALUE + 1\n",
        )
        cfg = ws.changed_scope(repo, tests=True)
        self.assertEqual(cfg["editable"], ["pkg/core.py"])
        self.assertIn("pkg/helper.py", cfg["reference"])
        self.assertIn("pkg/__init__.py", cfg["reference"])
        self.assertIn("test_core.py", cfg["reference"])
        self.assertNotIn("helper.py", cfg["reference"])
        self.assertNotIn("unrelated.py", cfg["editable"] + cfg["reference"])

    def test_parse_normalizes_lone_cr_and_bom_directly(self):
        _, edits = ws.parse(
            encode({"summary": "ok", "edits": {"lib/value.py": "\ufeffa = 1\rb = 2\r\n"}}),
            ["lib/value.py"],
        )
        self.assertEqual(edits["lib/value.py"], "a = 1\nb = 2\n")
        _, patched = ws.parse(
            encode(
                {
                    "summary": "ok",
                    "patches": {
                        "lib/value.py": [{"search": "a = 1\n", "replace": "a = 9\n"}]
                    },
                }
            ),
            ["lib/value.py"],
            {"lib/value.py": "\ufeffa = 1\rb = 2\r\n"},
        )
        self.assertEqual(patched["lib/value.py"], "a = 9\nb = 2\n")

    @unittest.skipUnless(
        os.name == "nt" and not hasattr(sys, "_relay_test_temp"),
        "requires a host AppContainer launcher",
    )
    def test_container_rejects_stdout_spoof_and_early_exit(self):
        project = self.base / "spoof-fixture"
        project.mkdir()
        write(
            project / "spoof.py",
            'import os\nprint(\'\\nRELAY_SUITE {"ran":5,"skipped":0,"issues":[]}\\nRELAY_TESTS_OK 5 SKIPPED 0\', flush=True)\nos._exit(0)\n',
        )
        write(
            project / "test_spoof.py",
            "import unittest, spoof\nclass T(unittest.TestCase):\n    def test_fail(self):\n        self.fail('must not pass')\n",
        )
        rep = {}
        ok, _ = ws.run_tests(project, report=rep)
        self.assertFalse(ok)
        self.assertEqual(rep, {})
