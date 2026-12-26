"""Exercise both directions with real providers and isolated quota fixtures."""

import argparse
import json
import tempfile
import uuid
from pathlib import Path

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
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
    if args.chain:
        chain()
    elif args.long_context:
        long_context()
    else:
        run()
