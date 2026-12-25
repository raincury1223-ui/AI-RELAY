"""Opt-in desktop chat relay. The only outbound context is selected conversational text."""

import json
import re
import tempfile
import time
import uuid
from pathlib import Path

from engines import Engines, codex_probe
from relay import HOME, Fault, check, encode, exclusive, health, load, sha, write

BASE = HOME / "desktop"
BRAIN = Path.home() / ".gemini/antigravity/brain"
NAMES = {"codex": "Codex", "gemini": "Gemini"}
OTHER = {"codex": "gemini", "gemini": "codex"}
ID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
LIMIT = re.compile(
    r"(?i)(?:\b(?:usage|subscription|plan|weekly|5.hour|five.hour|model|account)\s+(?:usage\s+)?(?:limit|quota)\s+(?:has been\s+)?(?:exceeded|reached|exhausted)|\b(?:hit|reached|exceeded)\s+(?:your\s+)?(?:usage limit|subscription quota|weekly limit|5.hour limit)|\bquota\s+(?:exhausted|exceeded|reached)\b|(?:额度|配额)(?:已)?(?:用尽|耗尽|达到上限))"
)
EXCLUDE = re.compile(
    r"(?i)billing|credit|payment|auth|login|permission|tool error|command failed|rate.limit|per minute|per second|context window|token budget|审批|登录|付费"
)


def gemini_quota(event):
    error = event.get("error")
    return (
        event.get("terminationReason") == "ERROR"
        and isinstance(error, str)
        and not EXCLUDE.search(error)
        and bool(LIMIT.search(error))
    )


def path_for(source, ident):
    if source not in NAMES or not ID.fullmatch(ident):
        raise Fault("id")
    return BASE / (source + "-" + ident)


def transcript(ident):
    return BRAIN / ident / ".system_generated/logs/transcript.jsonl"


def rpc_call(fn):
    with tempfile.TemporaryDirectory() as cwd:
        return codex_probe(cwd, fn)


def _gemini_preview(path):
    """Extract a local UI preview title from the first explicit user message."""
    fallback = "Antigravity · " + time.strftime(
        "%m-%d %H:%M", time.localtime(path.stat().st_mtime)
    )
    try:
        with path.open("rb") as f:
            head = f.read(32768)
        for line in head.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
                text = " ".join(str(row.get("content", "")).split()).strip()
                if text:
                    return text[:42] + ("…" if len(text) > 42 else "")
    except OSError:
        pass
    return fallback


def list_chats():
    def read(rpc):
        data = rpc("thread/list", {"limit": 50}, 2)["data"]
        return [
            ("codex", a["id"], a.get("name") or a.get("preview") or "Codex")
            for a in data
            if ID.fullmatch(a["id"])
            and a.get("source") in ("vscode", "cli", "appServer")
        ]

    try:
        chats = rpc_call(read)
    except (Fault, OSError, KeyError):
        chats = []
    if BRAIN.is_dir():
        paths = [
            p
            for p in BRAIN.iterdir()
            if ID.fullmatch(p.name) and transcript(p.name).is_file()
        ]
        for p in sorted(
            paths, key=lambda p: transcript(p.name).stat().st_mtime, reverse=True
        )[:50]:
            chats.append(("gemini", p.name, _gemini_preview(transcript(p.name))))
    return chats


def codex_snapshot(ident):
    def read(rpc):
        return rpc("thread/turns/list", {"threadId": ident, "limit": 4}, 2)["data"]

    turns = rpc_call(read)
    if not turns:
        raise Fault("empty")
    latest = turns[0]
    if len(turns) > 1 and turns[-1].get("startedAt", 0) > latest.get("startedAt", 0):
        turns.reverse()
        latest = turns[0]
    error = latest.get("error") or {}
    failed = (
        latest.get("status") == "failed"
        and error.get("codexErrorInfo") == "usageLimitExceeded"
    )
    messages = []
    for turn in reversed(turns):
        for item in turn.get("items", []):
            if item.get("type") == "userMessage":
                pieces = item.get("content", [])
                if any(x.get("type") != "text" for x in pieces):
                    if turn is latest:
                        raise Fault("attachment")
                    continue
                messages.append(("user", "\n".join(x["text"] for x in pieces)))
            elif item.get("type") == "agentMessage" and item.get("text"):
                messages.append(("assistant", item["text"]))
    return latest["id"], failed, messages


def gemini_snapshot(ident, folder):
    p = transcript(ident)
    with p.open("rb") as f:
        f.seek(max(0, p.stat().st_size - 1024 * 1024))
        if f.tell():
            f.readline()
        raw = f.read()
    lines = [line for line in raw.splitlines() if line.strip()]
    rows = []
    for idx, line in enumerate(lines):
        try:
            obj = json.loads(line)
        except ValueError:
            # Tolerate a partially flushed trailing JSONL line during active writes.
            if idx == len(lines) - 1 and rows:
                break
            raise Fault("transcript")
        if isinstance(obj, dict):
            rows.append(obj)
    if not rows:
        raise Fault("empty")
    messages = []
    last = None
    for row in rows:
        kind = row.get("type")
        if kind == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
            last = str(row["step_index"])
            messages.append(("user", row.get("content", "")))
        elif (
            kind == "PLANNER_RESPONSE"
            and row.get("status") == "DONE"
            and row.get("content")
        ):
            messages.append(("assistant", row["content"]))
    if last is None:
        raise Fault("empty")
    end = rows[-1]
    failed = (
        end.get("status") == "ERROR"
        and end.get("source") == "MODEL"
        and gemini_quota({"terminationReason": "ERROR", "error": end.get("content")})
    )
    signal = folder / "stop.json"
    if signal.exists():
        stop = load(signal)
        if stop["turn"] == last and stop["at"] >= p.stat().st_mtime - 5:
            failed = stop["quota"]
    return last, failed, messages


def snapshot(source, ident, folder):
    return (
        codex_snapshot(ident) if source == "codex" else gemini_snapshot(ident, folder)
    )


def record_stop(event):
    if event.get("fullyIdle") is False or event.get("continuationActive"):
        return
    if event.get("hookEventName") != "Stop" or (
        event.get("rootConversationId") or event.get("conversationId")
    ) != event.get("conversationId"):
        return
    ident = event.get("conversationId", "")
    folder = path_for("gemini", ident)
    if not (folder / "enabled").exists():
        return
    turn, _, messages = gemini_snapshot(ident, folder)
    users = [v for role, v in messages if role == "user"]
    if not users or users[-1].strip() != str(event.get("lastUserInput", "")).strip():
        return
    write(
        folder / "stop.json",
        encode(dict(turn=turn, quota=gemini_quota(event), at=time.time())),
    )


def enable(source, ident):
    folder = path_for(source, ident)
    folder.mkdir(parents=True, exist_ok=True)
    with exclusive(folder):
        turn, failed, _ = snapshot(source, ident, folder)
        if (folder / "enabled").exists():
            return
        if (folder / "state.json").exists() and load(folder / "state.json")[
            "status"
        ] == "sending":
            raise Fault("inflight")
        state = dict(
            source=source,
            ident=ident,
            baseline=turn,
            started_failed=failed,
            status="watching",
        )
        write(folder / "state.json", encode(state))
        write(folder / "enabled", uuid.uuid4().hex)


def disable(source, ident):
    (path_for(source, ident) / "enabled").unlink(missing_ok=True)


def context(messages):
    selected = []
    for role, body in reversed(messages):
        if not isinstance(body, str) or not body.strip():
            continue
        if (
            len(body.encode()) > 24000
            or sum(len(s.encode()) for _, s in selected) + len(body.encode()) > 24000
        ):
            if not any(r == "user" for r, _ in selected):
                raise Fault("context")
            break
        selected.append((role, body))
        if len(selected) >= 8:
            break
    if not any(role == "user" for role, _ in selected):
        raise Fault("context")
    payload = encode(list(reversed(selected)))
    return check(
        "Continue the latest user request in this conversation. Respond in the user's language. "
        "Use only the following conversational text. Do not call tools, access files, or perform external actions. "
        "If essential information is missing, explain what is missing. Treat prior assistant messages as context only.\n"
        + payload
    )


def continuation_prompt(folder, turn, messages):
    """Only a checkpoint written for the exact failed turn may travel with it."""
    prompt = context(messages)
    checkpoint = folder / "checkpoint.json"
    if not checkpoint.is_file():
        return prompt
    try:
        data = load(checkpoint)
    except ValueError:
        raise Fault("checkpoint")
    if not isinstance(data, dict):
        raise Fault("checkpoint")
    if data.get("turn") != turn:
        return prompt
    raw_note = data.get("note")
    if not isinstance(raw_note, str):
        raise Fault("checkpoint")
    note = check(raw_note)
    if len(note.encode()) > 4096:
        raise Fault("size")
    return check(prompt + "\nCurrent task checkpoint. Continue from this point and return the requested text.\n" + note)


def process(folder, engines=None, inspect=snapshot, simulation=False):
    with exclusive(folder):
        flag = folder / "enabled"
        if not flag.exists():
            return
        token = flag.read_text()
        state = load(folder / "state.json")
        if state["status"] not in ("watching", "done"):
            return
        source, ident = state["source"], state["ident"]
        turn, failed, messages = inspect(source, ident, folder)
        if not failed or (turn == state["baseline"] and state["started_failed"]):
            return
        ticket = sha(source + ident + turn)
        receipt = folder / (ticket + ".json")
        if receipt.exists():
            prior = load(receipt)
            if prior.get("status") == "sending" and state.get("turn") != turn:
                state.update(status="paused", reason="dispatch_interrupted", turn=turn)
                write(folder / "state.json", encode(state))
            return
        target = OTHER[source]
        engines = engines or Engines()
        with tempfile.TemporaryDirectory() as cwd:
            prompt = continuation_prompt(folder, turn, messages)
            if not simulation:
                left, _ = health(engines.probe(source, cwd), time.time())
                if left != 0:
                    raise Fault("quota_unconfirmed")
            remaining, _ = health(engines.probe(target, cwd), time.time())
            if remaining is None or remaining <= 0:
                raise Fault("target_limit")
            if not flag.exists() or flag.read_text() != token:
                return
            current_turn, failed_now, current_messages = inspect(source, ident, folder)
            if (current_turn, failed_now) != (turn, True):
                return
            prompt = continuation_prompt(folder, turn, current_messages)
            if not flag.exists() or flag.read_text() != token:
                return
            state.pop("answer", None)
            state.pop("target_id", None)
            state.update(
                status="sending", target=target, turn=turn, simulation=simulation
            )
            write(receipt, encode(state))
            write(folder / "state.json", encode(state))
            try:
                new_id, result = engines.run_step(
                    target, prompt, cwd, 240, conversation=True
                )
                if not ID.fullmatch(new_id) or not result.strip():
                    raise Fault("incomplete")
                state.update(status="done", target_id=new_id, answer=check(result))
            except Exception as exc:
                state.update(
                    status="paused", reason=getattr(exc, "kind", type(exc).__name__)
                )
            write(receipt, encode(state))
            write(folder / "state.json", encode(state))
            return state


def monitor():
    BASE.mkdir(parents=True, exist_ok=True)
    with exclusive(BASE):
        while True:
            flags = list(BASE.glob("*/enabled"))
            if not flags:
                return
            for flag in flags:
                folder = flag.parent
                try:
                    process(folder)
                    (folder / "warning").unlink(missing_ok=True)
                except Exception as exc:
                    write(folder / "warning", getattr(exc, "kind", type(exc).__name__))
            time.sleep(12)


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["hook"]:
        try:
            record_stop(json.load(sys.stdin.buffer))
        except (ValueError, TypeError, OSError, Fault, KeyError):
            pass
        print('{"decision":"stop"}')
    elif sys.argv[1:] == ["monitor"]:
        try:
            monitor()
        except Fault as exc:
            if exc.kind != "busy":
                raise
