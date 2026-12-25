"""Exercise both directions with real providers and isolated quota fixtures."""

import json
import uuid
from pathlib import Path

import desktop as d
from engines import Engines


def run():
    d.BASE = d.HOME / "desktop-tests" / uuid.uuid4().hex
    d.BRAIN = d.BASE / "brain"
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


if __name__ == "__main__":
    run()
