"""Offline routing, recovery and dashboard integration tests."""

import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import desktop
import relay
from relay import Fault, Relay, create, encode, exclusive, load, write
from test_relay import Fake, fake_bearer, task

try:
    import tkinter as tk

    import chat_panel
    import panel
except ModuleNotFoundError as exc:
    if exc.name not in ("tkinter", "_tkinter"):
        raise
    tk = None


class Routing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.fake = Fake()
        self.fake.run_step = Mock(wraps=self.fake.run_step)
        self.fake.probe = Mock(wraps=self.fake.probe)
        self.root = create(dict(task(), first="auto", auto_repair=True), self.base)

    def run_task(self, resume=False):
        return Relay(
            self.root, self.fake, clock=lambda: self.fake.t, pause=lambda _: None
        ).run(resume)

    def test_auto_bidirectional(self):
        for first, second in (("codex", "gemini"), ("gemini", "codex")):
            self.setup_route(first, second)
            self.fake.outcomes = [
                lambda first=first: self.fake.amounts.update({first: 0.03})
            ]
            s = self.run_task()
            self.assertEqual(s["status"], "done")
            self.assertEqual(self.fake.calls, [(first, 13), (second, 39)])
            self.assertEqual(s["switches"], 1)
            self.assertEqual([e["status"] for e in s["events"]].count("selected"), 1)
            self.assertEqual((self.root / "result/value.txt").read_text(), "44")

    def setup_route(self, first, second):
        self.root = create(dict(task(), first="auto"), self.base)
        self.fake.amounts = {first: 0.9, second: 0.4}
        self.fake.calls.clear()

    def test_auto_tie_no_double_probe(self):
        self.fake.amounts.update(codex=0.8, gemini=0.8)
        self.assertEqual(self.run_task()["switches"], 0)
        self.assertEqual(self.fake.calls, [("codex", 13), ("codex", 39)])
        self.assertEqual(self.fake.probe.call_count, 3)

    def test_unknown_pause_and_resume(self):
        self.fake.amounts.update(codex=None, gemini=0)
        self.assertEqual(self.run_task()["reason"], "unknown_quota")
        self.assertFalse(self.fake.calls)
        self.fake.amounts.update(gemini=0.2)
        self.assertEqual(self.run_task(True)["status"], "done")
        self.assertEqual(self.fake.calls[0][0], "gemini")

    def test_both_exhausted(self):
        self.root = create(dict(task(), first="auto", max_handoffs=0), self.base)
        self.fake.amounts.update(codex=0, gemini=0)
        s = self.run_task()
        self.assertEqual(s["status"], "waiting")
        self.assertEqual(s["engine"], "auto")
        self.assertFalse(self.fake.calls)
        self.fake.t = s["wake"] + 1
        self.fake.amounts.update(gemini=0.9)
        self.assertEqual(self.run_task()["status"], "done")
        self.assertEqual(self.fake.calls[0][0], "gemini")

    def test_auto_never_ignores_security_or_login_faults(self):
        for kind in ("unexpected_write", "auth", "billing", "stop_failed", "timeout"):
            self.fake.probe.side_effect = Fault(kind)
            self.root = create(dict(task(), first="auto"), self.base)
            self.assertEqual(self.run_task()["reason"], kind)
            self.assertFalse(self.fake.calls)

    def test_auto_repair_per_step(self):
        self.fake.outcomes = ["bad-draft", None, '{"content":"wrong"}']
        s = self.run_task()
        self.assertEqual(s["status"], "done")
        self.assertEqual(len(s["accepted"]), 2)
        self.assertEqual(len(self.fake.calls), 4)
        prompts = [call.args[1] for call in self.fake.run_step.call_args_list]
        for i, text in enumerate(prompts):
            self.assertEqual("retry_instruction" in text, i in (1, 3))
            self.assertNotIn("bad-draft", text)
            self.assertNotIn("wrong", text)
            self.assertNotIn('"exact"', text)
        self.assertEqual(len(list((self.root / "quarantine").glob("*.txt"))), 2)

    def test_repair_limit_survives_switch(self):
        def bad(*args):
            self.fake.amounts["codex"] = 0.04
            return "invalid"

        self.fake.run_step.side_effect = bad
        s = self.run_task()
        self.assertEqual((s["reason"], s["step"], s["switches"]), ("format", 0, 1))
        self.assertEqual(self.fake.run_step.call_count, 2)
        self.assertEqual(self.run_task(True)["reason"], "format")
        self.assertEqual(self.fake.run_step.call_count, 3)

    def test_repair_never_retries_sensitive_output(self):
        self.fake.outcomes = [encode({"content": fake_bearer()})]
        self.assertEqual(self.run_task()["reason"], "sensitive")
        self.assertEqual(len(self.fake.calls), 1)

    def test_bad_config_is_rejected(self):
        for change in (
            dict(auto_repair=1),
            dict(steps=[None]),
            dict(steps=[{}]),
            dict(first="random"),
        ):
            with self.assertRaises(Fault):
                relay.validate(dict(task(), **change))

    def test_preview_reads_only_verified_content(self):
        state = self.run_task()
        record = state["accepted"][0]
        self.assertEqual(relay.read_snapshot(self.root, record)[0], "39")
        folder = self.root / "snapshots" / record["id"]
        write(folder / "HANDOFF.md", "modified")
        with self.assertRaisesRegex(Fault, "snapshot"):
            relay.read_snapshot(self.root, record)
        with self.assertRaisesRegex(Fault, "snapshot"):
            relay.read_snapshot(self.root, dict(record, id="../outside"))

    def test_auto_mid_run_quota_falls_over_to_unknown_backup(self):
        self.fake.amounts = {"codex": 0.8, "gemini": 0.5}

        def step1_then_exhaust():
            self.fake.amounts = {"codex": 0, "gemini": None}

        self.fake.outcomes = [step1_then_exhaust]
        s = self.run_task()
        self.assertEqual(s["status"], "done")
        self.assertEqual(self.fake.calls, [("codex", 13), ("gemini", 39)])
        self.assertEqual(s["switches"], 1)

    def test_parse_step_line_and_safe_delete_run(self):
        self.assertEqual(
            relay.parse_step_line("[test_kit.py] write tests", "result.md"),
            {"file": "test_kit.py", "instruction": "write tests"},
        )
        self.assertEqual(
            relay.parse_step_line("plain step", "result.md"),
            {"file": "result.md", "instruction": "plain step"},
        )
        # Active / ready task cannot be deleted
        with self.assertRaisesRegex(Fault, "active"):
            relay.delete_run(self.root)
        # Completed task can be deleted unless locked
        self.run_task()
        with exclusive(self.root):
            with self.assertRaisesRegex(Fault, "busy"):
                relay.delete_run(self.root)
        self.assertTrue(relay.delete_run(self.root))
        self.assertFalse(self.root.exists())


@unittest.skipUnless(tk, "Tk unavailable")
class Monitor(unittest.TestCase):
    def test_restart_only_with_authorized_chat_and_no_owner(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(desktop, "BASE", Path(tmp)),
            patch.object(chat_panel, "start_monitor") as start,
        ):
            chat_panel.ensure_monitor()
            start.assert_not_called()
            pair = ("codex", str(uuid.uuid4()))
            folder = desktop.path_for(*pair)
            folder.mkdir()
            write(folder / "enabled", "demo")
            self.assertEqual(
                chat_panel.pinned([], chat_panel.enabled_chats())[0][0], pair
            )
            with exclusive(desktop.BASE):
                chat_panel.ensure_monitor()
                start.assert_not_called()
            chat_panel.ensure_monitor()
            start.assert_called_once()
            desktop.disable(*pair)
            chat_panel.ensure_monitor()
            start.assert_called_once()


@unittest.skipUnless(tk, "Tk unavailable")
class Dashboard(unittest.TestCase):
    def test_interactions(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(panel, "HOME", Path(tmp)),
            patch.object(relay, "HOME", Path(tmp)),
            patch.object(desktop, "BASE", Path(tmp) / "desktop"),
            patch.object(panel, "launch") as launch,
            patch.object(panel.messagebox, "showinfo"),
        ):
            app = panel.Panel(root, offline=True)
            try:
                self.assertEqual(app.filename.winfo_class(), "TCombobox")
                self.assertIn("report.md", app.filename["values"])
                app.set_files({"case.csv": "v\n1"})
                self.assertEqual(app.filename.get(), "case-result.csv")
                self.assertIn("case.csv", app.filename["values"])
                app.example()
                self.assertNotIn("codex_effort", app.task())
                self.assertNotIn("gemini_model", app.task())
                app.effort.set("medium")
                app.gemini_model.set("gemini-4-carbon-high")
                configured = app.task()
                self.assertEqual(configured["codex_effort"], "medium")
                self.assertEqual(configured["gemini_model"], "gemini-4-carbon-high")
                app.example()
                self.assertEqual(app.filename.get(), "result.md")
                app.filename.set("report.md")
                self.assertEqual(app.task()["steps"][0]["file"], "report.md")
                app.example()
                app.threshold.set("20%")
                app.limit.current(2)
                app.repair.set(True)
                app.submit()
                launch.assert_not_called()
                app.consent.set(True)
                app.submit()
                launch.assert_called_once()
                folder = launch.call_args.args[0]
                spec = load(folder / "TASK.json")
                self.assertEqual(
                    (
                        spec["first"],
                        spec["threshold"],
                        spec["max_handoffs"],
                        spec["auto_repair"],
                    ),
                    ("auto", 0.2, 2, True),
                )
                self.assertFalse(app.consent.get())
                self.assertEqual(app.page, 1)
                app.query.set("missing")
                self.assertFalse(app.tree.get_children())
                self.assertEqual(str(app.actions["folder"]["state"]), "disabled")
                app.query.set("课堂")
                self.assertEqual(app.tree.selection(), (folder.name,))
                fake = Fake()
                fake.run_step = lambda *args: '{"content":"200 GPa"}'
                Relay(folder, fake, clock=lambda: fake.t).run()
                app.update_tasks()
                self.assertEqual(str(app.actions["preview"]["state"]), "normal")
                with patch.object(panel.messagebox, "showwarning") as warnings:
                    app.action("preview")
                    warnings.assert_not_called()
                win = next(
                    w for w in root.winfo_children() if isinstance(w, tk.Toplevel)
                )
                win.destroy()
                app.auto.set(False)
                app.toggle_auto()
                self.assertFalse(load(app.settings)["auto_refresh"])
                app.show(2)
                ident = str(uuid.uuid4())
                chat = desktop.path_for("gemini", ident)
                chat.mkdir(parents=True)
                write(chat / "enabled", "test")
                write(chat / "state.json", encode({"status": "done", "answer": "demo"}))
                chats = app.chats
                chats.display([("codex", str(uuid.uuid4()), "other")])
                self.assertEqual(chats.answer.get("1.0", "end-1c"), "demo")
                chats.query.set("missing")
                self.assertEqual(chats.answer.get("1.0", "end-1c"), "")
                chats.query.set("")
                chats.only.set(True)
                chats.update()
                self.assertEqual(len(chats.tree.get_children()), 1)
                chats.switch()
                self.assertFalse((chat / "enabled").exists())
                self.assertFalse(chats.tree.get_children())
            finally:
                app.quit()

    def test_clear_files_keeps_settings_and_launch_failure_shows_task(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(panel, "HOME", Path(tmp)),
            patch.object(relay, "HOME", Path(tmp)),
            patch.object(panel.messagebox, "showwarning") as warnings,
        ):
            app = panel.Panel(root, offline=True)
            try:
                app.effort.set("medium")
                app.gemini_model.set("gemini-4-hydrogen")
                app.filename.set("custom-name.md")
                app.set_fallback(
                    {
                        "url": "http://127.0.0.1:11434/v1/chat/completions",
                        "model": "local",
                    }
                )
                app.set_files({"in.txt": "hello"})
                app.set_files({})
                self.assertEqual(app.effort.get(), "medium")
                self.assertEqual(app.gemini_model.get(), "gemini-4-hydrogen")
                self.assertEqual(app.filename.get(), "custom-name.md")
                self.assertIsNotNone(app.fallback)
                app.goal.insert(0, "demo task")
                app.steps.insert("1.0", "write a line")
                app.filename.set("result.md")
                app.consent.set(True)
                with patch.object(panel, "launch", side_effect=OSError("spawn failed")):
                    app.submit()
                self.assertEqual(app.page, 1)
                states = list((Path(tmp) / "runs").glob("*/STATE.json"))
                self.assertEqual(len(states), 1)
                self.assertEqual(load(states[0])["status"], "ready")
                self.assertEqual(app.tree.selection(), (states[0].parent.name,))
                warnings.assert_called()
            finally:
                app.quit()

    def test_archive_prevents_double_click_and_dead_pause_updates_immediately(self):
        import chat_panel
        import context_panel
        import ui
        import workspace_panel

        for key in ("fallback_complete", "workspace_denied", "corrupt_state"):
            self.assertIn(key, ui.FAULT_MESSAGES)
            self.assertIn(key, panel.WHY)
            self.assertIn(key, workspace_panel.ERRORS)
            self.assertIn(key, context_panel.ERRORS)
        self.assertEqual(
            chat_panel.FALLBACK_ERRORS["fallback_complete"],
            ui.FAULT_MESSAGES["fallback_complete"],
        )
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(panel, "HOME", Path(tmp)),
            patch.object(relay, "HOME", Path(tmp)),
        ):
            app = panel.Panel(root, offline=True)
            try:
                r1 = relay.create(dict(task(), goal="task one"))
                r2 = relay.create(dict(task(), goal="task two"))
                r3 = relay.create(dict(task(), goal="orphan running"))
                for r in (r1, r2):
                    st = load(r / "STATE.json")
                    st["status"] = "paused"
                    write(r / "STATE.json", encode(st))
                st3 = load(r3 / "STATE.json")
                st3.update(status="running", epoch=1)
                write(r3 / "STATE.json", encode(st3))
                app.show(1)
                app.update_tasks()
                app.tree.selection_set(r1.name)
                app.detail()
                # Rapid double-click on archive must only archive r1, NOT r2
                app.actions["delete"].invoke()
                app.actions["delete"].invoke()
                self.assertFalse(r1.exists())
                self.assertTrue(r2.exists())
                self.assertEqual(app.tree.selection(), ())
                # Periodic tick must not re-select automatically while skip_auto_select is set
                app.update_tasks(select_default=not app.skip_auto_select)
                self.assertEqual(app.tree.selection(), ())
                # Clicking pause on dead running task r3 pauses it immediately
                app.tree.selection_set(r3.name)
                app.detail()
                app.actions["pause"].invoke()
                self.assertEqual(load(r3 / "STATE.json")["status"], "paused")
            finally:
                app.quit()
