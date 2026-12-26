"""Synthetic transcripts only. No network, no personal sessions."""

import base64
import io
import json
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

import attachments as media
import desktop as d
import handoff_context as hc
import relay
from relay import Fault, encode, load, write
from test_automation import tk
from test_desktop import Mock
from test_relay import fake_bearer, task


def history(n):
    return [(r, f"{i} {r}") for i in range(n) for r in ("user", "assistant")]


class Context(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for field in ("BASE", "BRAIN"):
            p = patch.object(d, field, self.base / field)
            p.start()
            self.addCleanup(p.stop)
        self.ident = str(uuid.uuid4())
        self.folder = d.path_for("codex", self.ident)
        self.folder.mkdir(parents=True)

    def test_lengths_and_roles(self):
        for profile, limit in (("standard", 8), ("long", 32), ("extended", 96)):
            rows = history(60)
            b = hc.build(rows + [("tool", "hidden")], profile)
            self.assertEqual(b.messages, rows[-limit:])
            self.assertEqual(b.stats["messages"], limit)
            self.assertNotIn("hidden", b.prompt)
            self.assertEqual(b.stats["prompt_bytes"], len(b.prompt.encode()))
        self.assertEqual(hc.build(history(60)).stats["messages"], 8)

    def test_bytes_not_characters(self):
        message = "钢" * 80000
        b = hc.build([("user", message)], "extended")
        self.assertEqual(b.stats["bytes"], 240000)
        self.assertIn(message, b.prompt)
        for body in (message + "a", '"' * 200000):
            with self.assertRaisesRegex(Fault, "context"):
                hc.build(history(2) + [("user", body)], "extended")
        self.assertEqual(
            hc.build([("user", "问"), ("assistant", message)]).messages,
            [("user", "问")],
        )

    def test_secret_filter_for_older_text_and_notes(self):
        rows = [("user", fake_bearer())] + history(6)
        self.assertNotIn("Bearer", hc.build(rows).prompt)
        with self.assertRaisesRegex(Fault, "sensitive"):
            hc.build(rows, "long")
        with self.assertRaisesRegex(Fault, "sensitive"):
            hc.build(history(1), pinned=fake_bearer())
        with self.assertRaisesRegex(Fault, "size"):
            hc.build(history(1), pinned="字" * 1366)
        with self.assertRaisesRegex(Fault, "profile"):
            hc.build(history(1), "bad")

    def test_codex_pages(self):
        turns = [
            dict(
                id=str(i),
                startedAt=i,
                status="completed",
                items=[
                    dict(
                        type="userMessage",
                        content=[dict(type="text", text=f"{i} user")],
                    ),
                    dict(type="commandExecution", text="hidden"),
                    dict(type="agentMessage", text=f"{i} assistant"),
                ],
            )
            for i in reversed(range(54))
        ]

        def rpc(method, params, index):
            start = int(params.get("cursor", 0))
            end = start + params["limit"]
            return {
                "data": turns[start:end],
                "nextCursor": str(end) if end < len(turns) else None,
            }

        with patch.object(d, "rpc_call", lambda f: f(rpc)):
            self.assertEqual(d.codex_snapshot(self.ident)[2], history(54)[-8:])
            b = d.preview("codex", self.ident, "extended", "")
            self.assertEqual(b.messages, history(54)[-96:])
            turns[0]["items"][0]["content"].append(dict(type="image"))
            preview = d.preview("codex", self.ident, "extended", "")
            self.assertEqual(preview.stats["attachment_missing"], 1)
            self.assertIn("53 user", preview.prompt)

    def test_document_approval_never_follows_bare_paths(self):
        p = self.base / "report.txt"
        p.write_text("SAMPLE-CONTENT", encoding="utf8")
        header = f"# Files mentioned by the user:\n\nreport.txt: {p}\n\n## My request:\nReview this"
        msg = media.codex_user([dict(type="text", text=header)])
        self.assertEqual(str(msg), "Review this")
        rows = [("user", msg)]
        approved = {str(p): media.approved_file(p)}
        with patch.object(
            media, "checked_path", side_effect=AssertionError("unexpected read")
        ):
            for enabled, files, receiver in [
                (False, approved, "codex"),
                (True, {}, "gemini"),
                (True, approved, "fallback"),
            ]:
                result = hc.build(media.materialize(rows, enabled, files, receiver))
                self.assertNotIn(str(p), result.prompt)
                self.assertEqual(result.stats["attachment_missing"], 1)
            self.assertFalse(
                hasattr(media.codex_user([dict(type="text", text=str(p))]), "refs")
            )
        result = hc.build(media.materialize(rows, True, approved, "gemini"))
        self.assertIn("SAMPLE-CONTENT", result.prompt)
        self.assertNotIn("SAMPLE-CONTENT", encode(result.messages))
        self.assertNotIn("SAMPLE-CONTENT", hc.remember("", rows))
        p.write_text("changed data", encoding="utf8")
        stale = hc.build(media.materialize(rows, True, approved, "gemini"))
        self.assertNotIn("changed data", stale.prompt)
        self.assertEqual(stale.attachments[0]["status"], "attachment_changed")

    def test_gemini_upload_guard_and_scope(self):
        root = self.base / "session"
        (root / ".user_uploaded").mkdir(parents=True)
        good = root / ".user_uploaded" / "a.txt"
        good.write_text("VALUE-513", encoding="utf8")
        outside = self.base / "outside.txt"
        outside.write_text("NEVER_SEND", encoding="utf8")
        row = dict(
            media=[
                dict(uri=str(outside)),
                dict(
                    uri=str(good) if str(good).startswith("\\\\?\\") else good.as_uri()
                ),
            ]
        )
        msg = media.gemini_message("summarize", row, root)
        bundle = hc.build(media.materialize([("user", msg)], True, {}, "codex"))
        self.assertIn("VALUE-513", bundle.prompt)
        self.assertNotIn("NEVER_SEND", bundle.prompt)
        self.assertNotIn(str(root), bundle.prompt)
        good.write_text(fake_bearer(), encoding="utf8")
        with self.assertRaisesRegex(Fault, "sensitive"):
            media.materialize([("user", msg)], True, {}, "codex")
        next_turn = media.materialize(
            [("user", msg), ("user", "next")], True, {}, "codex"
        )
        self.assertFalse(hc.build(next_turn).attachments)

    def test_images_per_receiver_and_workspace(self):
        img = "data:image/png;base64," + base64.b64encode(b"test fixture").decode()
        msg = media.codex_user(
            [dict(type="text", text="Explain"), dict(type="image", url=img)]
        )
        rows = [("user", msg)]
        with patch.object(media, "screenshot", return_value=("SCREEN-640", b"pixels")):
            native = hc.build(media.materialize(rows, True, {}, "codex"))
            self.assertEqual(native.images, (b"pixels",))
            self.assertNotIn("SCREEN-640", native.prompt)
            self.assertNotIn("base64", native.prompt)
            ocr = hc.build(
                media.materialize(rows, True, {}, "gemini"),
                project={"files": {"a.py": "v=1\n"}, "editable": ["a.py"]},
                instructions=d.workspace.INTRO,
            )
            self.assertFalse(ocr.images)
            self.assertIn("SCREEN-640", d.workspace.gemini_parts(ocr.prompt)[1])
        with (
            patch.object(media, "screenshot", return_value=(fake_bearer(), b"pixels")),
            self.assertRaisesRegex(Fault, "sensitive"),
        ):
            media.materialize(rows, True, {}, "codex")

    def test_docx_plain_text_and_limits(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>TEXT</w:t></w:r></w:p></w:document>',
            )
            z.writestr("word/comments.xml", "ignored")
        self.assertEqual(media.document(".docx", data.getvalue()), "TEXT")
        text = media.Message(
            "Please read",
            items=[
                dict(mode="document text", text="A" * 96000),
                dict(mode="document text", text="B" * 10000),
            ],
        )
        result = hc.build([("user", text)])
        self.assertEqual(result.stats["attachment_missing"], 1)
        self.assertLess(len(result.prompt.encode()), 156000)

    def test_attachment_only_no_usable_input(self):
        msg = media.codex_user([dict(type="image", url="https://example.com/p.png")])
        with self.assertRaisesRegex(Fault, "attachment"):
            hc.build(media.materialize([("user", msg)], True, {}, "gemini"))

    def test_attachments_not_saved_in_receipt_or_memory(self):
        with patch.object(d, "snapshot", return_value=("start", False, history(1))):
            d.enable("codex", self.ident, share_files=True, follow=True, memory=True)
        path = self.base / "temp.txt"
        path.write_text("Remember VALUE-129", encoding="utf8")
        msg = media.codex_user(
            [dict(type="text", text="review"), dict(type="localFile", path=str(path))]
        )
        model = Mock()
        state = d.process(
            self.folder, model, lambda *_: ("next", True, [("user", msg)])
        )
        self.assertIn("VALUE-129", model.calls[0][1])
        self.assertNotIn("VALUE-129", encode(state))
        receipt = load(
            self.folder / (relay.sha("codex" + self.ident + "next") + ".json")
        )
        self.assertNotIn("VALUE-129", encode(receipt))
        self.assertNotIn("approved", receipt)

    def test_large_gemini_transcript(self):
        p = d.transcript(self.ident)
        p.parent.mkdir(parents=True)
        rows = [
            dict(
                type="USER_INPUT",
                source="USER_EXPLICIT",
                content="earlier",
                step_index=1,
            ),
            dict(type="TOOL", content="x" * 1150000),
            dict(
                type="PLANNER_RESPONSE",
                status="ERROR",
                source="MODEL",
                content="quota exhausted",
            ),
        ]
        write(p, "\n".join(json.dumps(r) for r in rows))
        folder = d.path_for("gemini", self.ident)
        with self.assertRaisesRegex(Fault, "empty"):
            d.recent("gemini", self.ident, folder, "standard")
        self.assertEqual(
            d.recent("gemini", self.ident, folder, "long"),
            ("1", True, [("user", "earlier")]),
        )

    def test_recent_honours_profile_when_tail_is_not_empty(self):
        p = d.transcript(self.ident)
        p.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            dict(type="USER_INPUT", source="USER_EXPLICIT", content="EARLY-Q", step_index=1),
            dict(type="PLANNER_RESPONSE", status="DONE", content="EARLY-A"),
            dict(type="TOOL", content="x" * 1200000),
            dict(type="USER_INPUT", source="USER_EXPLICIT", content="LATE-Q", step_index=2),
            dict(type="PLANNER_RESPONSE", status="DONE", content="LATE-A"),
        ]
        write(p, "\n".join(json.dumps(r) for r in rows))
        folder = d.path_for("gemini", self.ident)
        folder.mkdir(parents=True, exist_ok=True)
        self.assertEqual(
            d.recent("gemini", self.ident, folder, "long")[2],
            [("user", "EARLY-Q"), ("assistant", "EARLY-A"), ("user", "LATE-Q"), ("assistant", "LATE-A")],
        )
        self.assertEqual(
            d.recent("gemini", self.ident, folder, "standard")[2],
            [("user", "LATE-Q"), ("assistant", "LATE-A")],
        )
        seen = []

        def fake_snapshot(source, ident, folder, profile=hc.DEFAULT):
            seen.append(profile)
            return ("1", False, [("user", "x")])

        with patch.object(d, "snapshot", side_effect=fake_snapshot):
            d.recent("codex", self.ident, folder, "extended")
        self.assertEqual(seen, ["extended"])

    def test_stop_hook_recovers_past_1mb_and_tolerates_slow_flush(self):
        import os

        p = d.transcript(self.ident)
        p.parent.mkdir(parents=True, exist_ok=True)
        folder = d.path_for("gemini", self.ident)
        folder.mkdir(parents=True, exist_ok=True)
        write(folder / "enabled", "tok")
        write(folder / "state.json", encode({"profile": "standard"}))
        rows = [
            dict(
                type="USER_INPUT",
                source="USER_EXPLICIT",
                content="derive formula",
                step_index=7,
            ),
            dict(type="TOOL", content="y" * 1200000),
        ]
        write(p, "\n".join(json.dumps(r) for r in rows))
        d.record_stop(
            dict(
                hookEventName="Stop",
                conversationId=self.ident,
                terminationReason="ERROR",
                error="5-hour usage limit exceeded",
                lastUserInput="derive formula",
            )
        )
        # Simulate host flushing trailing metadata 25s after stop.json was written
        stop_at = load(folder / "stop.json")["at"]
        os.utime(p, (stop_at + 25, stop_at + 25))
        self.assertEqual(
            d.recent("gemini", self.ident, folder, "standard"),
            ("7", True, [("user", "derive formula")]),
        )

    def test_config_preserves_legacy_and_rejects_stale_authorization(self):
        with patch.object(d, "snapshot", return_value=("first", False, history(1))):
            d.enable("codex", self.ident)
        state = load(self.folder / "state.json")
        del state["profile"], state["pinned"]
        write(self.folder / "state.json", encode(state))
        token = (self.folder / "enabled").read_text()
        with self.assertRaisesRegex(Fault, "changed"):
            d.configure("codex", self.ident, "long", "note", "wrong")
        model = Mock()
        s = d.process(self.folder, model, lambda *_: ("second", True, history(55)))
        self.assertEqual(s["context_stats"]["messages"], 8)
        d.configure("codex", self.ident, "long", "note", token)
        self.assertEqual(load(self.folder / "state.json")["target_id"], s["target_id"])
        self.assertIsNone(
            d.process(self.folder, model, lambda *_: ("second", True, history(55)))
        )
        d.disable("codex", self.ident)
        with self.assertRaisesRegex(Fault, "changed"):
            d.configure("codex", self.ident, "extended", "note", token)

    def test_dispatch_matches_preview_in_both_directions(self):
        for source in ("codex", "gemini"):
            model = Mock()
            model.left = {source: 0, d.OTHER[source]: 0.5}
            folder = d.path_for(source, self.ident)
            with patch.object(d, "snapshot", return_value=("first", False, history(2))):
                d.enable(source, self.ident, "extended", "project-label")
            write(
                folder / "checkpoint.json",
                encode({"turn": "next", "note": "turn-label"}),
            )
            with patch.object(d, "snapshot", return_value=("next", True, history(60))):
                bundle = d.preview(source, self.ident, "extended", "project-label")
                self.assertFalse(model.calls)
                state = d.process(folder, model)
                self.assertIsNone(d.process(folder, model))
            self.assertEqual(state["context_stats"], bundle.stats)
            self.assertEqual(model.calls, [(d.OTHER[source], bundle.prompt)])
            self.assertIn("project-label", bundle.prompt)
            self.assertIn("turn-label", bundle.prompt)
            receipt = load(folder / (relay.sha(source + self.ident + "next") + ".json"))
            self.assertNotIn("pinned", receipt)
            self.assertNotIn("messages", receipt)

    def test_current_turn_must_still_match(self):
        with patch.object(d, "snapshot", return_value=("first", False, history(1))):
            d.enable("codex", self.ident, "long", "")
        model = Mock()
        with patch.object(
            d,
            "snapshot",
            side_effect=[("failed", True, history(1)), ("new", False, history(2))],
        ):
            self.assertIsNone(d.process(self.folder, model))
        self.assertFalse(model.calls)

    def test_larger_tasks_and_compact_history(self):
        t = dict(task(), max_bytes=512000)
        t["inputs"]["test.md"] = "a" * 420000
        relay.validate(t)
        payload = relay.prompt(t, 1, t["inputs"], ["note" * 30000])
        data = json.loads(payload.split("\n", 1)[1])
        self.assertEqual(data["files"], t["inputs"])
        self.assertEqual(data["accepted_steps"], [{"step": 1, "file": "value.txt"}])
        with self.assertRaisesRegex(Fault, "size"):
            relay.prompt(t, 1, {"test.md": "a" * 512000}, [])
        with self.assertRaisesRegex(Fault, "limits"):
            relay.validate(dict(t, max_bytes=512001))

    @unittest.skipUnless(tk, "Tk unavailable")
    def test_dialog_preview_no_dispatch_or_authorization(self):
        import panel

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        with patch.object(panel, "HOME", self.base):
            app = panel.Panel(root, offline=True)
            try:
                app.show(2)
                app.chats.display([("codex", self.ident, "test")])
                dialog = app.chats.settings_dialog()
                dialog.choice.current(2)
                dialog.note.insert("1.0", "local note")
                root.update_idletasks()
                with patch.object(
                    d, "snapshot", return_value=("first", False, history(60))
                ):
                    dialog.preview()
                    callback, item = app.q.get(timeout=4)
                    callback(item)
                self.assertIn("96 条", dialog.stats["text"])
                self.assertIn("local note", dialog.body.get("1.0", "end"))
                self.assertFalse((self.folder / "enabled").exists())
                with (
                    patch("context_panel.messagebox.askyesno", return_value=True),
                    patch.object(
                        d, "snapshot", return_value=("first", False, history(1))
                    ),
                ):
                    dialog.save()
                    callback, item = app.q.get(timeout=4)
                    callback(item)
                state = load(self.folder / "state.json")
                self.assertEqual(
                    (state["profile"], state["pinned"]), ("extended", "local note")
                )
                self.assertTrue((self.folder / "enabled").is_file())
                self.assertEqual(app.max_bytes(), 256000)
            finally:
                app.quit()
