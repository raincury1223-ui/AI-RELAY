"""Opt-in desktop chat relay. The only outbound context is selected conversational text."""

import json
import re
import tempfile
import time
import uuid
from pathlib import Path

import handoff_context as hc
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


def codex_snapshot(ident, profile=hc.DEFAULT):
    def read(rpc):
        limit = 4 if profile == hc.DEFAULT else hc.PROFILES[profile][1]
        turns = []
        seen = set()
        params = {"threadId": ident}
        for page in range(12):
            params["limit"] = min(8, limit - len(turns))
            result = rpc("thread/turns/list", dict(params), page + 2)
            batch = result["data"]
            if not batch:
                break
            for entry in batch:
                if entry["id"] not in seen:
                    seen.add(entry["id"])
                    # Do not keep tool output from earlier pages in memory.
                    turns.append(
                        {
                            **entry,
                            "items": [
                                item
                                for item in entry.get("items", [])
                                if item.get("type") in ("userMessage", "agentMessage")
                            ],
                        }
                    )
            cursor = result.get("nextCursor")
            if not cursor or cursor == params.get("cursor") or len(turns) >= limit:
                break
            params["cursor"] = cursor
        return turns[:limit]

    turns = rpc_call(read)
    if not turns:
        raise Fault("empty")
    latest = turns[0]
    if len(turns) > 1 and (turns[-1].get("startedAt") or 0) > (
        latest.get("startedAt") or 0
    ):
        turns.reverse()
        latest = turns[0]
    error = latest.get("error") or {}
    failed = (
        latest.get("status") == "failed"
        and error.get("codexErrorInfo") == "usageLimitExceeded"
    )
    messages = []
    for turn in reversed(turns):
        items = turn.get("items", [])
        users = [item for item in items if item.get("type") == "userMessage"]
        if any(
            any(x.get("type") != "text" for x in u.get("content", [])) for u in users
        ):
            if turn is latest:
                raise Fault("attachment")
            continue
        if not users or not any(
            x.get("text", "").strip() for x in users[-1].get("content", [])
        ):
            if turn is latest:
                raise Fault("context")
            continue
        for item in items:
            if item.get("type") == "userMessage":
                messages.append(("user", "\n".join(x["text"] for x in item["content"])))
            elif item.get("type") == "agentMessage" and item.get("text"):
                messages.append(("assistant", item["text"]))
    return latest["id"], failed, messages


def gemini_snapshot(ident, folder, profile=hc.DEFAULT, window_mb=None):
    window = (
        window_mb or {hc.DEFAULT: 1, "long": 4, "extended": 8}[profile]
    ) * 1024 * 1024
    p = transcript(ident)
    with p.open("rb") as f:
        f.seek(max(0, p.stat().st_size - window))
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
            raise Fault("transcript") from None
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
    latest_user = next(text for role, text in reversed(messages) if role == "user")
    if not isinstance(latest_user, str) or not latest_user.strip():
        raise Fault("context")
    end = rows[-1]
    failed = (
        end.get("status") == "ERROR"
        and end.get("source") == "MODEL"
        and gemini_quota({"terminationReason": "ERROR", "error": end.get("content")})
    )
    signal = folder / "stop.json"
    if signal.exists():
        stop = load(signal)
        if stop["turn"] == last and stop["at"] >= p.stat().st_mtime - 60:
            failed = stop["quota"]
    return last, failed, messages


def snapshot(source, ident, folder, profile=hc.DEFAULT):
    return (
        codex_snapshot(ident, profile)
        if source == "codex"
        else gemini_snapshot(ident, folder, profile)
    )


def recent(source, ident, folder, profile):
    # Retry with a larger local window when tool activity pushed the latest user
    # message outside the 1 MB tail (either for long/extended profiles or when a
    # fresh Stop hook signal is present on disk).
    try:
        return snapshot(source, ident, folder)
    except Fault as exc:
        if source != "gemini" or exc.kind != "empty":
            raise
        has_stop = (folder / "stop.json").is_file()
        if profile == hc.DEFAULT and not has_stop:
            raise
        fallback_mb = 8 if profile == "extended" else 4
        return gemini_snapshot(ident, folder, profile, window_mb=fallback_mb)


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
    profile = load(folder / "state.json").get("profile", hc.DEFAULT)
    try:
        turn, _, messages = gemini_snapshot(ident, folder, profile)
    except Fault as exc:
        if exc.kind != "empty":
            raise
        turn, _, messages = gemini_snapshot(ident, folder, profile, window_mb=8)
    users = [v for role, v in messages if role == "user"]
    if not users or users[-1].strip() != str(event.get("lastUserInput", "")).strip():
        return
    write(
        folder / "stop.json",
        encode(dict(turn=turn, quota=gemini_quota(event), at=time.time())),
    )


def enable(source, ident, profile=hc.DEFAULT, pinned=""):
    hc.validate_options(profile, pinned)
    folder = path_for(source, ident)
    folder.mkdir(parents=True, exist_ok=True)
    with exclusive(folder):
        turn, failed, _ = recent(source, ident, folder, profile)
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
            profile=profile,
            pinned=pinned,
        )
        write(folder / "state.json", encode(state))
        write(folder / "enabled", uuid.uuid4().hex)


def disable(source, ident):
    (path_for(source, ident) / "enabled").unlink(missing_ok=True)


def configure(source, ident, profile, pinned, expected_token):
    """Change only an existing authorization. Do not replay or reset any turn."""
    hc.validate_options(profile, pinned)
    folder = path_for(source, ident)
    with exclusive(folder):
        flag = folder / "enabled"
        if not flag.exists() or flag.read_text() != expected_token:
            raise Fault("changed")
        state = load(folder / "state.json")
        if (state["source"], state["ident"]) != (source, ident):
            raise Fault("changed")
        if state["status"] == "sending":
            raise Fault("inflight")
        state.update(profile=profile, pinned=pinned)
        write(folder / "state.json", encode(state))


def preview(source, ident, profile, pinned):
    hc.validate_options(profile, pinned)
    folder = path_for(source, ident)
    turn, _, messages = snapshot(source, ident, folder, profile)
    return hc.build(messages, profile, pinned, folder, turn)


def context(messages, profile=hc.DEFAULT):
    return hc.build(messages, profile).prompt


def continuation_prompt(folder, turn, messages, profile=hc.DEFAULT, pinned=""):
    return hc.build(messages, profile, pinned, folder, turn).prompt


def process(folder, engines=None, inspect=None, simulation=False):
    with exclusive(folder):
        flag = folder / "enabled"
        if not flag.exists():
            return
        token = flag.read_text()
        state = load(folder / "state.json")
        if state["status"] not in ("watching", "done"):
            return
        source, ident = state["source"], state["ident"]
        profile = state.get("profile", hc.DEFAULT)
        pinned = state.get("pinned", "")
        hc.validate_options(profile, pinned)
        if path_for(source, ident) != folder:
            raise Fault("changed")
        turn, failed, messages = (
            recent(source, ident, folder, profile)
            if inspect is None
            else inspect(source, ident, folder)
        )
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
            continuation_prompt(folder, turn, messages, profile, pinned)
            if not simulation:
                left, _ = health(engines.probe(source, cwd), time.time())
                if left != 0:
                    raise Fault("quota_unconfirmed")
            remaining, _ = health(engines.probe(target, cwd), time.time())
            if remaining is None or remaining <= 0:
                raise Fault("target_limit")
            if not flag.exists() or flag.read_text() != token:
                return
            # Fetch older turns only for a confirmed outage or an explicit local preview.
            if inspect is None:
                current_turn, failed_now, current_messages = snapshot(
                    source, ident, folder, profile
                )
            else:
                current_turn, failed_now, current_messages = inspect(
                    source, ident, folder
                )
            if (current_turn, failed_now) != (turn, True):
                return
            bundle = hc.build(current_messages, profile, pinned, folder, turn)
            prompt = bundle.prompt
            if not flag.exists() or flag.read_text() != token:
                return
            state.pop("answer", None)
            state.pop("target_id", None)
            state.update(
                status="sending",
                target=target,
                turn=turn,
                simulation=simulation,
                context_stats=bundle.stats,
            )
            write(receipt, encode({k: v for k, v in state.items() if k != "pinned"}))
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
            write(receipt, encode({k: v for k, v in state.items() if k != "pinned"}))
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
