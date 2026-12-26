"""Regression tests for real-world handoff failures. No model calls."""

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
import handoff_context as hc
import relay
import worker
from activity import Activity, UsageTrend
from project_panel import difference
from relay import Fault, encode, load, write
from test_desktop import Mock
from test_relay import Fake, fake_bearer, task


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for mod, key, value in [
            (d, "BASE", self.base / "desktop"),
            (d, "BRAIN", self.base / "brain"),
            (d, "CLI_BRAIN", self.base / "cli"),
            (worker, "HOME", self.base),
            (relay, "HOME", self.base),
        ]:
            edit = patch.object(mod, key, value)
            edit.start()
            self.addCleanup(edit.stop)
        self.ident = str(uuid.uuid4())
        self.model = Mock()
        self.folder = d.path_for("codex", self.ident)
        with patch.object(
            d, "snapshot", return_value=("a", False, [("user", "setup")])
        ):
            d.enable("codex", self.ident)
        self.token = (self.folder / "enabled").read_text()

    def config(self, **kwargs):
        d.configure("codex", self.ident, "standard", "", self.token, **kwargs)

    def go(self, turn="b", text="下一步：继续", failed=True):
        return d.process(
            self.folder, self.model, lambda *_: (turn, failed, [("user", text)])
        )

    def test_recover_after_completed_receipt_before_state(self):
        self.config(memory=True, follow=True)
        finished = self.go()
        state = dict(finished, status="sending")
        for field in ("cursor", "target_id", "answer", "hops"):
            del state[field]
        write(self.folder / "state.json", encode(state))
        restored = d.process(self.folder, self.model)
        self.assertEqual(restored["answer"], finished["answer"])
        self.assertEqual(restored["cursor"], finished["cursor"])
        self.assertEqual(restored["hops"], 1)
        self.assertEqual(len(self.model.calls), 1)

    def test_ambiguous_never_replays_and_manual_rearm(self):
        state = load(self.folder / "state.json")
        state.update(status="sending", target="gemini", turn="b")
        write(self.folder / "state.json", encode(state))
        ticket = self.folder / (relay.sha("codex" + self.ident + "b") + ".json")
        write(ticket, encode(state))
        self.assertEqual(self.go()["reason"], "dispatch_interrupted")
        self.assertFalse(self.model.calls)
        with patch.object(d, "snapshot", return_value=("b", True, [("user", "test")])):
            d.rearm("codex", self.ident)
        self.assertIsNone(self.go())
        self.assertEqual(self.go("c")["status"], "done")
        self.assertEqual(len(self.model.calls), 1)

    def test_four_hops_then_user_confirmation(self):
        self.config(follow=True, memory=True)
        seen = []
        for i, source in enumerate(["codex", "gemini", "codex", "gemini"]):
            self.model.left = {source: 0, d.OTHER[source]: 0.5}

            def read(name, ident, folder, source=source, i=i):
                self.assertEqual(name, source)
                self.assertEqual(ident, seen[-1] if seen else self.ident)
                rows = [("user", f"任务目标 {i}")]
                if seen:
                    rows = [
                        ("user", self.model.calls[-1][1]),
                        ("assistant", "ok"),
                    ] + rows
                return "same-turn-number", True, rows

            state = d.process(self.folder, self.model, read)
            seen.append(state["target_id"])
            self.assertEqual(state["hops"], i + 1)
            self.assertEqual(self.model.calls[-1][1].count(hc.INSTRUCTIONS[:45]), 1)
            self.assertIn("任务目标 0", self.model.calls[-1][1])
        self.assertEqual(state["reason"], "handoff_limit")
        self.assertIsNone(self.go("extra"))
        self.assertEqual(len(self.model.calls), 4)

    def test_disable_at_root_blocks_child(self):
        self.config(follow=True)
        gid = self.go()["target_id"]
        with self.assertRaisesRegex(Fault, "linked"):
            d.enable("gemini", gid)
        self.model.left = {"gemini": 0, "codex": 0.8}
        self.assertIsNone(self.go("x", self.model.calls[0][1]))
        d.disable("codex", self.ident)
        self.assertIsNone(self.go("y"))
        self.assertEqual(len(self.model.calls), 1)

    def test_revoke_follow_and_memory(self):
        self.config(memory=True, follow=True)
        self.go()
        self.config(memory=False, follow=False)
        s = load(self.folder / "state.json")
        self.assertTrue(all(k not in s for k in ("notes", "carry", "hops", "cursor")))
        self.assertEqual(d.active_chat(s), ("codex", self.ident))

    def test_memory_outlives_window_and_is_filtered(self):
        self.config(memory=True)
        self.go("early", "要求：全程使用米制单位", False)
        for i in range(100):
            self.go(str(i), "ok", False)
        self.go("bad", "必须记住 " + fake_bearer(), False)
        self.go("late", "计算答案")
        payload = json.loads(self.model.calls[-1][1].split("\n", 1)[1])
        self.assertEqual(payload["earlier_user_notes"], "要求：全程使用米制单位")
        self.assertNotIn("米制", str(payload["messages"]))
        self.assertFalse(
            any(
                k
                in load(
                    self.folder / (relay.sha("codex" + self.ident + "late") + ".json")
                )
                for k in ("notes", "carry", "pinned")
            )
        )
        self.assertEqual(hc.remember("", [("assistant", "目标 A")]), "")
        notes = hc.remember(
            "", [("user", "目标" + str(n) + "钢" * 120) for n in range(30)]
        )
        self.assertLessEqual(len(notes.encode()), 4096)
        self.assertIn("目标29", notes)

    def test_large_log_stop_to_dispatch_all_profiles(self):
        for profile in hc.PROFILES:
            gid = str(uuid.uuid4())
            folder = d.path_for("gemini", gid)
            p = d.transcript(gid)
            p.parent.mkdir(parents=True)
            rows = [
                dict(
                    type="USER_INPUT",
                    source="USER_EXPLICIT",
                    content="before",
                    step_index=1,
                )
            ]
            write(p, json.dumps(rows[0]))
            d.enable("gemini", gid, profile)
            rows.extend(
                [
                    dict(
                        type="USER_INPUT",
                        source="USER_EXPLICIT",
                        content="next",
                        step_index=2,
                    ),
                    dict(type="TOOL", content="z" * 5000000),
                ]
            )
            write(p, "\n".join(map(json.dumps, rows)))
            d.record_stop(
                dict(
                    hookEventName="Stop",
                    conversationId=gid,
                    terminationReason="ERROR",
                    error="5-hour usage limit exceeded",
                    lastUserInput="next",
                )
            )
            self.model.left = dict(gemini=0, codex=0.6)
            self.assertEqual(d.process(folder, self.model)["status"], "done")
            self.assertNotIn("zzzz", self.model.calls[-1][1])
            self.assertIsNone(d.process(folder, self.model))

    def test_gemini_cli_followup_linked_hook(self):
        self.config(follow=True)
        gid = self.go()["target_id"]
        p = d.CLI_BRAIN / gid / ".system_generated/logs/transcript.jsonl"
        p.parent.mkdir(parents=True)
        rows = [
            dict(
                type="USER_INPUT",
                source="USER_EXPLICIT",
                step_index=1,
                content="<USER_REQUEST>\n"
                + self.model.calls[0][1]
                + "\n</USER_REQUEST>\n<ADDITIONAL_METADATA>private metadata</ADDITIONAL_METADATA>",
            ),
            dict(type="PLANNER_RESPONSE", status="DONE", content="ok"),
            dict(
                type="USER_INPUT", source="USER_EXPLICIT", step_index=3, content="next"
            ),
        ]
        write(p, "\n".join(map(json.dumps, rows)))
        d.record_stop(
            dict(
                hookEventName="Stop",
                conversationId=gid,
                terminationReason="ERROR",
                error="5-hour usage limit exceeded",
                lastUserInput="next",
            )
        )
        self.model.left = dict(gemini=0, codex=0.6)
        result = d.process(self.folder, self.model)
        self.assertEqual(result["target"], "codex")
        self.assertNotIn("private metadata", self.model.calls[-1][1])
        self.assertEqual(self.model.calls[-1][1].count(hc.INSTRUCTIONS[:45]), 1)
        self.assertEqual(result["hops"], 2)
        self.assertEqual(len(self.model.calls), 2)

    def test_clipped_gemini_log_restores_only_verified_initial_reply(self):
        gid = str(uuid.uuid4())
        state = dict(
            follow=True,
            cursor=["gemini", gid],
            target_id=gid,
            answer="left-complete-right",
        )
        clip = "left\n<truncated 10 bytes>\nright"
        rows = [
            ("user", hc.INSTRUCTIONS + "payload"),
            ("assistant", clip),
            ("user", "next"),
            ("assistant", clip),
        ]
        self.assertEqual(
            d.history(state, rows), [("assistant", state["answer"]), *rows[2:]]
        )
        self.assertEqual(d.history(dict(state, target_id="other"), rows)[0][1], clip)
        p = d.transcript(gid)
        p.parent.mkdir(parents=True)
        write(
            p,
            encode(
                dict(
                    type="USER_INPUT",
                    source="USER_EXPLICIT",
                    content=clip,
                    step_index=3,
                )
            ).replace("\n", ""),
        )
        with self.assertRaisesRegex(Fault, "truncated"):
            d.gemini_snapshot(gid, d.path_for("gemini", gid))

    def test_archive_restore_and_paused_preserve_outputs(self):
        root = relay.create(task())
        fake = Fake()
        relay.Relay(root, fake, clock=lambda: fake.t).run()
        with relay.run_guard(root):
            with self.assertRaisesRegex(Fault, "busy"):
                relay.move_run(root)
        self.assertEqual(worker.clean_runs()["archived"], [root.name])
        self.assertEqual(worker.list_runs(True)[0]["id"], root.name)
        self.assertTrue(relay.move_run(root, restore=True))
        self.assertEqual((root / "result/value.txt").read_text(), "44")
        paused = relay.create(task())
        write(paused / "pause", "pause")
        self.assertEqual(relay.Relay(paused, fake).run()["status"], "paused")
        self.assertTrue(relay.move_run(paused))
        self.assertTrue(relay.move_run(paused, restore=True))
        self.assertTrue((paused / "pause").exists())

    def test_bad_state_never_archived(self):
        root = relay.create(task())
        write(root / "STATE.json", "{")
        with self.assertRaises(ValueError):
            relay.move_run(root)
        self.assertTrue(root.is_dir())

    @unittest.skipUnless(d.os.name == "nt", "Windows process launch")
    def test_monitor_restart_with_spaces(self):
        script = self.base / "AI Relay" / "desktop.py"
        with (
            patch.object(d, "__file__", str(script)),
            patch.object(d.subprocess, "Popen") as launch,
        ):
            d.restart_monitor()
        self.assertEqual(
            launch.call_args.args[0],
            [d.sys.executable, "-B", str(script.resolve()), "monitor"],
        )
        self.assertEqual(
            launch.call_args.kwargs["creationflags"], d.subprocess.CREATE_NO_WINDOW
        )

    def test_project_diff_no_final_newline(self):
        before = self.base / "before.txt"
        after = self.base / "after.txt"
        write(before, "one\n旧版")
        write(after, "one\n新版")
        output = difference(before, after, 1000)
        self.assertIn("-旧版\n+新版", output)
        self.assertNotIn(str(self.base), output)
        with self.assertRaisesRegex(Fault, "unchanged"):
            difference(before, before, 1000)

    def test_estimate_requires_consistent_window(self):
        trend = UsageTrend()
        self.assertFalse(trend.record(0.8, 5000, 0))
        self.assertFalse(trend.record(0.7, 5000, 300))
        self.assertIn("30 分钟", trend.record(0.6, 5000, 600))
        self.assertFalse(trend.record(0.5, 6000, 900))
        self.assertFalse(trend.record(None, None, 1200))
        self.assertFalse(trend.samples)

    def test_wake_only_idle_waiter_and_notify_once(self):
        notices = []
        observer = Activity(self.base, notices.append)
        roots = []
        for status in ("waiting", "running", "paused", "waiting", "waiting"):
            root = relay.create(task())
            (root / "service").mkdir()
            write(root / "STATE.json", encode({"status": status}))
            roots.append(root)
        write(roots[3] / "pause", "manual")
        with patch.object(worker, "launch") as launch, relay.run_guard(roots[4]):
            observer.scan()
            launch.assert_called_once_with(roots[0])
            self.assertFalse(notices)
            write(
                roots[1] / "STATE.json", encode({"status": "done", "goal": "private"})
            )
            observer.scan()
            observer.scan()
            self.assertEqual(notices, ["托管任务已完成"])
            launch.assert_called_once_with(roots[0])

    def test_failed_followup_preserves_previous_context(self):
        self.config(follow=True)
        first = self.go()
        self.model.left = {"gemini": 0, "codex": 0.5}
        with patch.object(self.model, "run_step", side_effect=Fault("timeout")):
            second = self.go("c", "新请求")
        self.assertEqual(second["status"], "paused")
        self.assertEqual(second["carry"], [list(pair) for pair in first["carry"]])
        self.assertNotIn("pending_carry", second)
        self.assertEqual(second["cursor"], first["cursor"])

    def test_profile_change_keeps_carried_follow_context(self):
        self.config(follow=True)
        first = self.go("b", "ROOT-UNIQUE-CONTEXT")
        self.assertEqual(first["hops"], 1)
        self.assertIn("ROOT-UNIQUE-CONTEXT", first["carry"][0][1])
        self.model.left = {"gemini": 0, "codex": 0.5}
        d.configure("codex", self.ident, "long", "", self.token)
        state = load(self.folder / "state.json")
        self.assertEqual(state["profile"], "long")
        self.assertEqual(state["carry"], [list(pair) for pair in first["carry"]])
        self.assertEqual(state["cursor"], first["cursor"])
        with patch.object(
            d, "snapshot", return_value=("c", True, [("user", "child followup")])
        ):
            bundle = d.preview("codex", self.ident, "long", "", follow=True)
        self.assertIn("ROOT-UNIQUE-CONTEXT", bundle.prompt)
        self.assertEqual(state["hops"], 1)

    def test_dashboard_archive_restore_and_consent(self):
        import tkinter as tk

        import panel
        from project_panel import ProjectWindow

        try:
            window = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        window.withdraw()
        with patch.object(panel, "HOME", self.base):
            app = panel.Panel(window, offline=True)
            self.addCleanup(app.quit)
            app.consent.set(True)
            project = ProjectWindow(app)
            project.merge([("sample.txt", "test")])
            project.apply()
            self.assertFalse(app.consent.get())
            self.assertEqual(app.files, {"sample.txt": "test"})
            root = relay.create(task())
            write(root / "pause", "manual")
            self.assertEqual(relay.Relay(root, Fake()).run()["status"], "paused")
            app.show(1)
            app.update_tasks()
            button = app.actions["delete"]
            self.assertEqual(button["text"], "归档")
            button.invoke()
            self.assertFalse(root.exists())
            app.filter.current(4)
            app.update_tasks()
            self.assertEqual(button["text"], "还原")
            self.assertEqual(str(app.actions["resume"]["state"]), "disabled")
            button.invoke()
            self.assertTrue((root / "pause").is_file())
            app.show(2)
            app.chats.display([("codex", self.ident, "example")])
            dialog = app.chats.settings_dialog()
            dialog.memory.set(True)
            dialog.follow.set(True)
            with patch("context_panel.messagebox.askyesno", return_value=True):
                dialog.save()
                callback, item = app.q.get(timeout=4)
                callback(item)
            state = load(self.folder / "state.json")
            self.assertTrue(state["memory"] and state["follow"])

    def test_follow_preserves_fallback_answer_after_rearm_without_duplication(self):
        self.config(follow=True)
        d.set_fallback(
            self.folder,
            self.token,
            {"url": "http://127.0.0.1:11434/v1/chat/completions", "model": "local"},
        )
        self.model.left = {"codex": 0, "gemini": 0}
        with patch("desktop.Fallback.ask", return_value="FALLBACK-REPLY-42"):
            fb_state = self.go("turn-fb", "请给出一句兜底结论")
        self.assertEqual(
            (fb_state["status"], fb_state["reason"]), ("paused", "fallback_complete")
        )
        with patch.object(
            d,
            "recent",
            return_value=("turn-fb", True, [("user", "请给出一句兜底结论")]),
        ):
            d.rearm("codex", self.ident)
        self.model.left = {"codex": 0, "gemini": 0.5}
        next_msgs = [
            ("user", "请给出一句兜底结论"),
            ("user", "基于上一条结论继续展开"),
        ]
        resumed = d.process(
            self.folder,
            self.model,
            inspect=lambda *_: ("turn-next", True, next_msgs),
        )
        self.assertEqual(resumed["status"], "done")
        outbound = self.model.calls[-1][1]
        self.assertEqual(outbound.count("FALLBACK-REPLY-42"), 1)
        self.assertIn(["assistant", "FALLBACK-REPLY-42"], [list(x) for x in resumed["carry"]])
