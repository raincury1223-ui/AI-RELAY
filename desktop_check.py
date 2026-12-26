"""Exercise both directions with real providers and isolated quota fixtures."""

import argparse
import json
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
from engines import Engines


def run():
    d.BASE = d.HOME / "desktop-tests" / uuid.uuid4().hex
    d.BRAIN = d.BASE / "brain"
    d.CLI_BRAIN = d.BASE / "cli-brain"
    d.BASE.mkdir(parents=True)
    engine = Engines()
    first = "记住代号 LIME-84。只回答这个代号。"
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as cwd:
        cid, result = engine.run_step("codex", first, cwd, 180, conversation=True)
    print("Codex source", cid, result, flush=True)
    assert "LIME-84" in result
    d.enable("codex", cid)

    def failure(source, ident, folder):
        turn, _, msgs = d.snapshot(source, ident, folder)
        return (
            turn,
            True,
            msgs + [("user", "把刚才的代号后面的数字加 3，只给出新代号。")],
        )

    state = d.process(d.path_for("codex", cid), inspect=failure, simulation=True)
    print(
        "Codex to Gemini",
        state.get("status"),
        state.get("reason"),
        state.get("answer"),
        flush=True,
    )
    assert state["status"] == "done" and "LIME-87" in state["answer"]
    assert d.process(d.path_for("codex", cid), inspect=failure, simulation=True) is None
    gid = state["target_id"]
    print("Gemini session", gid, flush=True)
    for source in ["antigravity", "antigravity-cli"]:
        p = Path.home() / ".gemini" / source / "conversations" / (gid + ".db")
        print(source, p.exists(), flush=True)
    path = d.transcript(gid)
    path.parent.mkdir(parents=True)

    def append(i, kind, text):
        record = dict(
            step_index=i,
            type=kind,
            source="USER_EXPLICIT" if kind == "USER_INPUT" else "MODEL",
            content=text,
            status="DONE",
        )
        with path.open("a", encoding="utf8") as f:
            f.write(json.dumps(record) + "\n")

    append(1, "USER_INPUT", "请记住新代号。")
    append(2, "PLANNER_RESPONSE", state["answer"])
    d.enable("gemini", gid)
    prompt = "将刚才代号的数字减 5，只回答新代号。"
    append(3, "USER_INPUT", prompt)
    d.record_stop(
        dict(
            hookEventName="Stop",
            conversationId=gid,
            terminationReason="ERROR",
            error="Weekly usage limit exceeded",
            lastUserInput=prompt,
        )
    )
    folder = d.path_for("gemini", gid)
    state = d.process(folder, simulation=True)
    print(
        "Gemini to Codex",
        state.get("status"),
        state.get("reason"),
        state.get("answer"),
        flush=True,
    )
    assert state["status"] == "done" and "LIME-82" in state["answer"]
    assert d.process(folder, simulation=True) is None
    target = state["target_id"]
    print("Codex session", target, flush=True)
    _, _, messages = d.codex_snapshot(target)
    assert "LIME-82" in messages[-1][1]
    print("PASS", d.BASE.name, flush=True)


def long_context():
    """Test both real receiving CLIs with synthetic messages and a simulated outage."""
    from unittest.mock import patch

    from relay import encode, write

    rows = [
        ("user", "Remember project name SAGE. Reply briefly."),
        ("assistant", "OK."),
    ]
    for n in range(46):
        rows.extend(
            [
                ("user", f"Section {n + 1}" + " " * 2240 + "end."),
                ("assistant", "Noted."),
            ]
        )
    rows.append(
        (
            "user",
            "Return the first project name, then '-' and the two digits from the pinned note. Nothing else.",
        )
    )

    def failure(*args):
        return "second", True, rows

    for source in d.NAMES:
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "BASE", Path(tmp)):
            ident = str(uuid.uuid4())
            folder = d.path_for(source, ident)
            folder.mkdir()
            state = dict(
                source=source,
                ident=ident,
                baseline="first",
                started_failed=False,
                status="watching",
                profile="extended",
                pinned="The two digits are 47.",
            )
            write(folder / "state.json", encode(state))
            write(folder / "enabled", "test")
            result = d.process(folder, inspect=failure, simulation=True)
            stats = result["context_stats"]
            print(source, "->", result["target"], result["status"], stats, flush=True)
            if stats["messages"] != 95 or "SAGE-47" not in result.get("answer", ""):
                raise SystemExit(result.get("reason", "Context check failed"))
    print("PASS")


def chain():
    """Read both real target logs. Only the interruptions and user turns are simulated."""
    from unittest.mock import patch

    from relay import encode, write

    with tempfile.TemporaryDirectory() as tmp, patch.object(d, "BASE", Path(tmp)):
        ident = str(uuid.uuid4())
        root = d.path_for("codex", ident)
        root.mkdir()
        write(root / "enabled", "test")
        write(
            root / "state.json",
            encode(
                dict(
                    source="codex",
                    ident=ident,
                    status="watching",
                    profile="extended",
                    follow=True,
                    memory=True,
                    baseline="base",
                    started_failed=False,
                )
            ),
        )

        def start(*args):
            return (
                "first",
                True,
                [
                    (
                        "user",
                        "项目目标是测试代号传递，请记住代号 LARCH-21。只回复这个代号。",
                    )
                ],
            )

        first = d.process(root, inspect=start, simulation=True)
        if first.get("target") != "gemini" or "LARCH-21" not in first.get("answer", ""):
            raise SystemExit(first.get("reason", "Gemini reply check failed"))
        gid = first["target_id"]
        _, failed, rows = d.gemini_snapshot(gid, d.path_for("gemini", gid))
        if (
            failed
            or "LARCH-21" not in rows[-1][1]
            or not rows[0][1].startswith(d.hc.INSTRUCTIONS[:45])
        ):
            raise SystemExit("Gemini transcript check failed")

        def again(source, current, folder):
            if (source, current) != ("gemini", gid):
                raise SystemExit("Relay did not follow the receiving chat")
            return (
                "second",
                True,
                rows + [("user", "把刚才代号中的数字加 6，只回复新代号。")],
            )

        second = d.process(root, inspect=again, simulation=True)
        if (
            second.get("target") != "codex"
            or second.get("hops") != 2
            or "LARCH-27" not in second.get("answer", "")
        ):
            raise SystemExit(second.get("reason", "Codex reply check failed"))
        if any(
            token in str(second["carry"])
            for token in (d.hc.INSTRUCTIONS[:45], "<ADDITIONAL_METADATA>")
        ):
            raise SystemExit("Unexpected prompt or metadata")
        if "LARCH-27" not in d.codex_snapshot(second["target_id"])[2][-1][1]:
            raise SystemExit("Codex transcript check failed")
        print("PASS Codex -> Gemini -> Codex (2 simulated interruptions)")


def attachment_check():
    """Synthetic source records, real receiving CLIs. Never use personal attachments."""
    import contextlib

    import pymupdf

    import attachments
    from relay import encode, load, write

    routes = []
    with (
        tempfile.TemporaryDirectory(prefix="relay-media-") as tmp,
        contextlib.ExitStack() as stack,
    ):
        root = Path(tmp)
        stack.enter_context(patch.object(d, "BASE", root / "BASE"))
        transcript = d.transcript
        for source, target in d.OTHER.items():
            print(source, "->", target, "attachment check", flush=True)
            sid = str(uuid.uuid4())

            def local_transcript(ident, sid=sid):
                if ident == sid:
                    return root / sid / ".system_generated/logs/transcript.jsonl"
                return transcript(ident)

            stack.enter_context(patch.object(d, "transcript", local_transcript))
            folder = d.path_for(source, sid)
            with patch.object(
                d, "snapshot", return_value=("start", False, [("user", "begin")])
            ):
                d.enable(source, sid, share_files=True, follow=True)
            directory = d.transcript(sid).parents[2] / ".user_uploaded"
            directory.mkdir(parents=True)
            screen = directory / "screen.png"
            note = directory / "note.txt"
            token = str(100000 + uuid.uuid4().int % 900000)
            word = uuid.uuid4().hex[:8].upper()
            with pymupdf.open() as doc:
                page = doc.new_page(width=540, height=210)
                page.draw_circle((100, 105), 65, color=(0, 0, 1), fill=(0, 0, 1))
                page.insert_text((200, 130), token, fontsize=65)
                page.get_pixmap().save(str(screen))
            note.write_text("Document code = " + word, encoding="utf8")
            question = "Give the six digits in the screenshot and the document code, separated by a single space. Output only those two codes."
            if target == "codex":
                question += " Also append the shape and color in English."
            with contextlib.ExitStack() as test:
                if source == "codex":
                    text = f"# Files mentioned by the user:\n\nnote.txt: {note}\nscreen.png: {screen}\nImage attachment: true\n\n## My request:\n{question}"
                    parts = [
                        dict(type="text", text=text),
                        dict(type="localImage", path=str(screen)),
                    ]
                    turn = dict(
                        id="fixture",
                        status="failed",
                        error=dict(codexErrorInfo="usageLimitExceeded"),
                        items=[dict(type="userMessage", content=parts)],
                    )
                    test.enter_context(
                        patch.object(
                            d,
                            "rpc_call",
                            lambda fn, turn=turn: fn(lambda *_: dict(data=[turn])),
                        )
                    )
                    d.configure(
                        source,
                        sid,
                        "standard",
                        "",
                        (folder / "enabled").read_text(),
                        share_files=True,
                        approved={str(note): attachments.approved_file(note)},
                    )
                else:
                    path = d.transcript(sid)
                    path.parent.mkdir(parents=True)
                    users = dict(
                        type="USER_INPUT",
                        source="USER_EXPLICIT",
                        content="<USER_REQUEST>" + question + "</USER_REQUEST>",
                        step_index=1,
                        media=[
                            dict(uri=str(screen), mime_type="image/png"),
                            dict(uri=str(note), mime_type="text/plain"),
                        ],
                    )
                    end = dict(
                        type="PLANNER_RESPONSE",
                        source="MODEL",
                        status="ERROR",
                        content="weekly quota exhausted",
                    )
                    write(path, json.dumps(users) + "\n" + json.dumps(end) + "\n")
                bundle = d.preview(source, sid, "standard", "", share_files=True)
                if (
                    word not in bundle.prompt
                    or str(root) in bundle.prompt
                    or (target == "codex") != (len(bundle.images) == 1)
                    or (token in bundle.prompt) != (target == "gemini")
                ):
                    raise RuntimeError("attachment selection mismatch")
                result = d.process(folder, simulation=True)
                if not result or result["status"] != "done":
                    raise RuntimeError((result or {}).get("reason", "no dispatch"))
                answer = result["answer"].upper()
                if (
                    token not in answer
                    or word not in answer
                    or (
                        target == "codex"
                        and not all(s in answer for s in ("BLUE", "CIRCLE"))
                    )
                ):
                    raise RuntimeError("receiver did not recover fixture content")
                if token in encode(result["carry"]) or word in encode(result["carry"]):
                    raise RuntimeError("raw attachments entered carry")
                if d.process(folder, simulation=True) is not None:
                    raise RuntimeError("replayed dispatch")
                assert load(folder / "state.json")["target_id"] == result["target_id"]
            _, _, rows = d.snapshot(
                target, result["target_id"], d.path_for(target, result["target_id"])
            )
            if not any(
                role == "assistant" and token in text and word in text.upper()
                for role, text in rows
            ):
                raise RuntimeError("receiver history did not confirm the reply")
            routes.append(
                dict(
                    source=source,
                    target=target,
                    image="native" if target == "codex" else "local OCR",
                    image_verified=True,
                    document_verified=True,
                    transcript_verified=True,
                    no_replay=True,
                )
            )
    return dict(
        passed=True,
        real_cli_calls=2,
        simulated_interruptions=2,
        synthetic_source_records=True,
        routes=routes,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--attachments",
        action="store_true",
        help="Test real receiving CLIs with temporary screenshot and document fixtures (requires PyMuPDF)",
    )
    parser.add_argument("--report", type=Path)
    mode.add_argument(
        "--chain",
        action="store_true",
        help="Test continuous handoff with two real model calls and simulated failures",
    )
    mode.add_argument(
        "--long-context",
        action="store_true",
        help="Use two real model calls with a 104 KB whitespace-padded conversation",
    )
    args = parser.parse_args()
    if args.attachments:
        report = attachment_check()
        print(json.dumps(report, indent=2))
        if args.report:
            with args.report.open("x", encoding="utf8") as stream:
                json.dump(report, stream, indent=2)
    elif args.chain:
        chain()
    elif args.long_context:
        long_context()
    else:
        run()
