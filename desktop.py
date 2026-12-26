"""Opt-in desktop chat relay. The only outbound context is selected conversational text."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import attachments
import handoff_context as hc
import workspace
from engines import Engines, Fallback, codex_probe, fallback_endpoint
from relay import (
    HOME,
    Fault,
    both_empty,
    check,
    encode,
    exclusive,
    health,
    load,
    sha,
    write,
)

BASE = HOME / "desktop"
BRAIN = Path.home() / ".gemini/antigravity/brain"
CLI_BRAIN = Path.home() / ".gemini/antigravity-cli/brain"
MAX_HOPS = 4
EXHAUSTED_EPSILON = 0.01
TRUNCATION = re.compile(r"\n<truncated \d+ bytes>\n")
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
    relative = Path(ident) / ".system_generated/logs/transcript.jsonl"
    if not (BRAIN / relative).is_file() and (CLI_BRAIN / relative).is_file():
        return CLI_BRAIN / relative
    return BRAIN / relative


def rpc_call(fn):
    with tempfile.TemporaryDirectory() as cwd:
        return codex_probe(cwd, fn)


def gemini_user(text):
    """CLI transcripts can wrap user input with host metadata and settings."""
    if not isinstance(text, str):
        return ""
    if text.lstrip().startswith("<USER_REQUEST>"):
        body, sep, _ = text.lstrip()[len("<USER_REQUEST>") :].partition(
            "</USER_REQUEST>"
        )
        return body.strip() if sep else ""
    return text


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
                text = " ".join(gemini_user(row.get("content", "")).split()).strip()
                if hc.generated(text):
                    return "AI Relay · 接手续答"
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
    paths = {
        p.name
        for brain in (BRAIN, CLI_BRAIN)
        if brain.is_dir()
        for p in brain.iterdir()
        if ID.fullmatch(p.name) and transcript(p.name).is_file()
    }
    for ident in sorted(
        paths, key=lambda i: transcript(i).stat().st_mtime, reverse=True
    )[:50]:
        chats.append(("gemini", ident, _gemini_preview(transcript(ident))))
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
        if (
            not users
            or not attachments.codex_user(users[-1].get("content", [])).strip()
        ):
            if turn is latest:
                raise Fault("context")
            continue
        for item in items:
            if item.get("type") == "userMessage":
                messages.append(("user", attachments.codex_user(item["content"])))
            elif item.get("type") == "agentMessage" and item.get("text"):
                messages.append(("assistant", item["text"]))
    return latest["id"], failed, messages


def gemini_snapshot(ident, folder, profile=hc.DEFAULT, window_mb=None):
    window = (
        (window_mb or {hc.DEFAULT: 1, "long": 4, "extended": 8}[profile]) * 1024 * 1024
    )
    p = transcript(ident)
    with p.open("rb") as f:
        f.seek(max(0, p.stat().st_size - window))
        if f.tell():
            f.readline()
        raw = f.read()
    lines = [line for line in raw.splitlines() if line.strip()]
    rows = []
    partial_tail = False
    for idx, line in enumerate(lines):
        try:
            obj = json.loads(line)
        except ValueError:
            # Tolerate a partially flushed trailing JSONL line during active writes.
            if idx == len(lines) - 1 and rows:
                partial_tail = True
                break
            raise Fault("transcript") from None
        if not isinstance(obj, dict):
            raise Fault("transcript")
        rows.append(obj)
    if not rows:
        raise Fault("empty")
    messages = []
    last = None
    for row in rows:
        kind = row.get("type")
        if kind == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
            last = str(row["step_index"])
            messages.append(
                (
                    "user",
                    attachments.gemini_message(
                        gemini_user(row.get("content", "")), row, p.parents[2]
                    ),
                )
            )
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
    if TRUNCATION.search(latest_user) and not latest_user.lstrip().startswith(
        (hc.INSTRUCTIONS[:45], hc.WORKSPACE_PREFIX)
    ):
        raise Fault("truncated")
    # Keep completed messages available for preview. An unfinished line can
    # already belong to a new request, so neither the old error nor its Stop
    # signal can authorize a handoff until the next complete read.
    if partial_tail:
        return last, False, messages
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
    if source == "codex":
        return codex_snapshot(ident, profile)
    try:
        return gemini_snapshot(ident, folder, profile)
    except Fault as exc:
        if (
            exc.kind != "empty"
            or profile == "extended"
            or not (folder / "stop.json").is_file()
        ):
            raise
        return gemini_snapshot(ident, folder, profile, window_mb=8)


def recent(source, ident, folder, profile):
    # Retry with a larger local window when tool activity pushed the latest user
    # message outside the 1 MB tail (either for long/extended profiles or when a
    # fresh Stop hook signal is present on disk).
    try:
        return snapshot(source, ident, folder, profile)
    except Fault as exc:
        if source != "gemini" or exc.kind != "empty":
            raise
        has_stop = (folder / "stop.json").is_file()
        if profile == hc.DEFAULT and not has_stop:
            raise
        fallback_mb = 8 if profile == "extended" or has_stop else 4
        return gemini_snapshot(ident, folder, profile, window_mb=fallback_mb)


def active_chat(state):
    if state.get("follow") and state.get("cursor"):
        source, ident = state["cursor"]
        path_for(source, ident)
        return source, ident
    return state["source"], state["ident"]


def linked_owner(source, ident):
    for flag in BASE.glob("*/enabled"):
        try:
            state = load(flag.parent / "state.json")
            if state.get("follow") and state.get("cursor") == [source, ident]:
                return flag.parent
        except (ValueError, OSError, AttributeError):
            continue
    return None


def record_stop(event):
    if event.get("fullyIdle") is False or event.get("continuationActive"):
        return
    if event.get("hookEventName") != "Stop" or (
        event.get("rootConversationId") or event.get("conversationId")
    ) != event.get("conversationId"):
        return
    ident = event.get("conversationId", "")
    folder = path_for("gemini", ident)
    owner = folder if (folder / "enabled").exists() else linked_owner("gemini", ident)
    if not owner:
        return
    state = load(owner / "state.json")
    if state.get("cursor") and active_chat(state) != ("gemini", ident):
        return
    folder.mkdir(parents=True, exist_ok=True)
    profile = state.get("profile", hc.DEFAULT)
    try:
        turn, _, messages = gemini_snapshot(ident, folder, profile)
    except Fault as exc:
        if exc.kind != "empty":
            raise
        turn, _, messages = gemini_snapshot(ident, folder, profile, window_mb=8)
    users = [v for role, v in messages if role == "user"]
    if (
        not users
        or users[-1].strip() != gemini_user(event.get("lastUserInput", "")).strip()
    ):
        return
    write(
        folder / "stop.json",
        encode(dict(turn=turn, quota=gemini_quota(event), at=time.time())),
    )


def enable(
    source,
    ident,
    profile=hc.DEFAULT,
    pinned="",
    *,
    memory=False,
    follow=False,
    share_files=False,
    approved=None,
):
    if linked_owner(source, ident):
        raise Fault("linked")
    hc.validate_options(profile, pinned)
    folder = path_for(source, ident)
    folder.mkdir(parents=True, exist_ok=True)
    with exclusive(folder):
        turn, failed, _ = recent(source, ident, folder, profile)
        if (folder / "enabled").exists():
            return
        if (folder / "state.json").exists():
            recover(folder, load(folder / "state.json"))
        state = dict(
            source=source,
            ident=ident,
            baseline=turn,
            started_failed=failed,
            status="watching",
            memory=memory is True,
            follow=follow is True,
            share_files=share_files is True,
            approved=approved or {} if share_files is True else {},
            profile=profile,
            pinned=pinned,
        )
        write(folder / "state.json", encode(state))
        write(folder / "enabled", uuid.uuid4().hex)


def disable(source, ident):
    (path_for(source, ident) / "enabled").unlink(missing_ok=True)


def configure(
    source,
    ident,
    profile,
    pinned,
    expected_token,
    *,
    memory=None,
    follow=None,
    share_files=None,
    approved=None,
):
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
        if memory is not None:
            state["memory"] = memory is True
            if not state["memory"]:
                state.pop("notes", None)
        if share_files is not None:
            state["share_files"] = share_files is True
            state["approved"] = (
                (approved if approved is not None else state.get("approved", {}))
                if share_files is True
                else {}
            )
        if follow is not None:
            state["follow"] = follow is True
            if not state["follow"]:
                for k in ("cursor", "carry", "hops", "fallback_turns"):
                    state.pop(k, None)
        state.update(profile=profile, pinned=pinned)
        write(folder / "state.json", encode(state))


def set_fallback(folder, token, config):
    with exclusive(folder):
        state = load(folder / "state.json")
        if (
            not token
            or (folder / "enabled").read_text() != token
            or state["status"] == "sending"
        ):
            raise Fault("changed")
        if config is None:
            state.pop("fallback", None)
        else:
            fallback_endpoint(config)
            state["fallback"] = config
        write(folder / "state.json", encode(state))


def has_followup(messages):
    latest = next((text for role, text in reversed(messages) if role == "user"), "")
    return bool(latest.strip()) and not hc.generated(latest)


def _splice_fallback_turns(state, result):
    if not (state.get("follow") and state.get("fallback_turns")):
        return result
    cur_src, cur_id = active_chat(state)
    merged = list(result)
    for item in state["fallback_turns"]:
        if not isinstance(item, list) or len(item) != 4:
            continue
        fb_src, fb_id, fb_q, fb_ans = item
        if [fb_src, fb_id] != [cur_src, cur_id]:
            continue
        for idx, (role, text) in enumerate(merged):
            if (
                role == "user"
                and str(text) == fb_q
                and (idx + 1 == len(merged) or merged[idx + 1][0] != "assistant")
            ):
                merged.insert(idx + 1, ("assistant", fb_ans))
                break
    return merged


def _record_fallback_turn(state, source, ident):
    if not (state.get("follow") and state.get("answer")):
        return
    pending = state.get("pending_carry") or []
    question = next(
        (str(text) for role, text in reversed(pending) if role == "user"), ""
    )
    if not question:
        return
    turns = list(state.get("fallback_turns", []))
    entry = [source, ident, question, state["answer"]]
    if not turns or turns[-1] != entry:
        turns.append(entry)
    state["fallback_turns"] = turns[-4:]


def history(state, messages):
    messages = hc.without_project(messages)
    if not (state.get("follow") and state.get("cursor")):
        return _splice_fallback_turns(state, messages)
    # Gemini can clip both the generated prompt and its answer in the local log.
    # Only use a full reply from the matching receipt for that initial exchange.
    result = list(state.get("carry", []))
    initial = False
    for role, text in messages:
        if role == "user" and text.lstrip().startswith(hc.INSTRUCTIONS[:45]):
            initial = True
            continue
        if (
            initial
            and role == "assistant"
            and state["cursor"] == ["gemini", state.get("target_id")]
        ):
            parts = TRUNCATION.split(text)
            full = state.get("answer", "").strip()
            if (
                len(parts) == 2
                and all(parts)
                and full.startswith(parts[0])
                and full.endswith(parts[1])
            ):
                text = full
        initial = False
        result.append((role, text))
    return _splice_fallback_turns(state, result)


def preview(
    source,
    ident,
    profile,
    pinned,
    *,
    memory=False,
    follow=False,
    share_files=None,
    approved=None,
):
    hc.validate_options(profile, pinned)
    folder = path_for(source, ident)
    state = {}
    if (folder / "enabled").exists() and (folder / "state.json").is_file():
        state = load(folder / "state.json")
    owner = folder
    if follow and state.get("cursor"):
        source, ident = active_chat(state)
        folder = path_for(source, ident)
    else:
        state.pop("cursor", None)
    turn, _, messages = snapshot(source, ident, folder, profile)
    messages = attachments.materialize(
        messages,
        state.get("share_files", False) if share_files is None else share_files,
        state.get("approved", {}) if approved is None else approved,
        OTHER[source],
    )
    notes = hc.remember(state.get("notes", ""), messages, profile) if memory else ""
    return workspace.prepare(
        owner, state, history(state, messages), profile, pinned, folder, turn, notes
    )[0]


def recover(folder, state):
    """The owner lock proves that an earlier sending process has exited."""
    if state.get("status") != "sending":
        return state
    source, ident = active_chat(state)
    try:
        ticket = sha(source + ident + state["turn"])
        receipt = load(folder / (ticket + ".json"))
        valid = (
            receipt.get("turn") == state["turn"]
            and receipt.get("source") == state["source"]
            and receipt.get("ident") == state["ident"]
            and (
                receipt.get("target") == OTHER[source]
                or (
                    receipt.get("target") == "fallback"
                    and receipt.get("status") == "paused"
                    and state.get("target") == "fallback"
                )
            )
        )
        if (
            valid
            and receipt.get("status") == "done"
            and ID.fullmatch(receipt.get("target_id", ""))
            and receipt.get("answer")
        ):
            check(receipt["answer"])
            for field in (
                "workspace_last",
                "workspace_attempt",
                "workspace_history",
                "workspace_repairs",
            ):
                if field in receipt:
                    state[field] = receipt[field]
            state.update(
                status="done",
                target=receipt["target"],
                target_id=receipt["target_id"],
                answer=receipt["answer"],
            )
            advance(state)
        elif valid and receipt.get("status") == "paused":
            if receipt.get("reason") == "fallback_complete":
                state["answer"] = check(receipt["answer"])
                _record_fallback_turn(state, source, ident)
            for field in (
                "workspace_last",
                "workspace_attempt",
                "workspace_history",
                "workspace_repairs",
                "target_id",
            ):
                if field in receipt:
                    state[field] = receipt[field]
            state.update(
                status="paused", reason=receipt.get("reason", "dispatch_interrupted")
            )
        else:
            raise Fault("incomplete")
    except (OSError, KeyError, TypeError, ValueError, AttributeError, Fault):
        state.update(status="paused", reason="dispatch_interrupted")
    state.pop("pending_carry", None)
    write(folder / "state.json", encode(state))
    return state


def advance(state):
    if not state.get("follow"):
        return
    if "pending_carry" in state:
        state["carry"] = state.pop("pending_carry")
    state.pop("fallback_turns", None)
    state["hops"] = state.get("hops", 0) + 1
    state["cursor"] = [state["target"], state["target_id"]]
    if state["hops"] >= MAX_HOPS:
        state.update(status="paused", reason="handoff_limit")


def rearm(source, ident):
    """Acknowledge ambiguity and skip the current failed turn. Never resend it."""
    folder = path_for(source, ident)
    with exclusive(folder):
        if not (folder / "enabled").exists():
            raise Fault("changed")
        state = recover(folder, load(folder / "state.json"))
        if state["status"] != "paused":
            raise Fault("changed")
        current = active_chat(state)
        turn, failed, _ = recent(
            *current, path_for(*current), state.get("profile", hc.DEFAULT)
        )
        state.update(
            status="watching",
            baseline=turn,
            baseline_id=current[1],
            started_failed=failed,
            hops=0,
            reason="",
        )
        write(folder / "state.json", encode(state))


def context(messages, profile=hc.DEFAULT):
    return hc.build(messages, profile).prompt


def continuation_prompt(folder, turn, messages, profile=hc.DEFAULT, pinned=""):
    return hc.build(messages, profile, pinned, folder, turn).prompt


def save_receipt(receipt, state):
    local_only = {
        "fallback",
        "fallback_turns",
        "pinned",
        "notes",
        "carry",
        "pending_carry",
        "workspace",
        "approved",
    }
    write(
        receipt,
        encode({key: value for key, value in state.items() if key not in local_only}),
    )


def process(folder, engines=None, inspect=None, simulation=False):
    with exclusive(folder):
        flag = folder / "enabled"
        if not flag.exists():
            return
        token = flag.read_text()
        state = load(folder / "state.json")
        if path_for(state["source"], state["ident"]) != folder:
            raise Fault("changed")
        if state["status"] == "sending":
            return recover(folder, state)
        if state["status"] not in ("watching", "done"):
            return
        source, ident = active_chat(state)
        current = path_for(source, ident)
        if current != folder and (current / "enabled").exists():
            raise Fault("linked")
        profile = state.get("profile", hc.DEFAULT)
        pinned = state.get("pinned", "")
        hc.validate_options(profile, pinned)
        turn, failed, messages = (
            recent(source, ident, current, profile)
            if inspect is None
            else inspect(source, ident, current)
        )
        if state.get("memory"):
            notes = hc.remember(state.get("notes", ""), messages, profile)
            if notes != state.get("notes", ""):
                state["notes"] = notes
                write(folder / "state.json", encode(state))
        if not failed or (
            turn == state["baseline"]
            and state["started_failed"]
            and state.get("baseline_id", state["ident"]) == ident
        ):
            return
        if current != folder and not has_followup(messages):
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
            continuation_prompt(
                current, turn, history(state, messages), profile, pinned
            )
            if not simulation:
                left, _ = health(engines.probe(source, cwd), time.time())
                if left is None or left > EXHAUSTED_EPSILON:
                    raise Fault("quota_unconfirmed")
            remaining, _ = health(engines.probe(target, cwd), time.time())
            fallback = None
            if (
                remaining == 0
                and state.get("fallback")
                and not simulation
                and both_empty(engines, cwd)
            ):
                fallback = Fallback(state["fallback"])
            elif remaining is None or remaining <= 0:
                raise Fault("target_limit")
            if not flag.exists() or flag.read_text() != token:
                return
            # Fetch older turns only for a confirmed outage or an explicit local preview.
            if inspect is None:
                current_turn, failed_now, current_messages = snapshot(
                    source, ident, current, profile
                )
            else:
                current_turn, failed_now, current_messages = inspect(
                    source, ident, current
                )
            if (current_turn, failed_now) != (turn, True):
                return
            if current != folder and not has_followup(current_messages):
                return
            current_messages = attachments.materialize(
                current_messages,
                state.get("share_files") is True,
                state.get("approved", {}),
                "fallback" if fallback else target,
            )
            notes = (
                hc.remember(state.get("notes", ""), current_messages, profile)
                if state.get("memory")
                else ""
            )
            try:
                bundle, live = workspace.prepare(
                    folder,
                    state,
                    history(state, current_messages),
                    profile,
                    pinned,
                    current,
                    turn,
                    notes,
                )
            except Fault as exc:
                state.update(status="paused", reason=exc.kind)
                write(folder / "state.json", encode(state))
                raise
            prompt = bundle.prompt
            parts = None
            if (
                live is not None
                and fallback is None
                and target == "gemini"
                and len(prompt.encode()) > workspace.GEMINI_PART_BYTES
            ):
                parts = workspace.gemini_parts(prompt)
                bundle.stats["transfer_turns"] = len(parts[0]) + 1
            if not flag.exists() or flag.read_text() != token:
                return
            if state.get("memory"):
                state["notes"] = notes
            if state.get("follow"):
                state["pending_carry"] = bundle.messages
            state.pop("reason", None)
            state.pop("answer", None)
            state.pop("target_id", None)
            state.pop("workspace_repairs", None)
            state.update(
                status="sending",
                target="fallback" if fallback else target,
                turn=turn,
                simulation=simulation,
                context_stats=bundle.stats,
            )
            save_receipt(receipt, state)
            write(folder / "state.json", encode(state))
            try:

                def authorized():
                    return flag.exists() and flag.read_text() == token

                if not authorized():
                    raise Fault("changed")
                if fallback:
                    new_id, result = None, fallback.ask(prompt)
                elif parts:
                    new_id, result = engines.run_workspace_parts(
                        *parts, cwd, authorized
                    )
                else:
                    new_id, result = engines.run_step(
                        target,
                        prompt,
                        cwd,
                        240,
                        conversation=True,
                        **({"images": bundle.images} if bundle.images else {}),
                    )
                if (not fallback and not ID.fullmatch(new_id)) or not result.strip():
                    raise Fault("incomplete")
                if live is not None:
                    if not fallback:
                        state["target_id"] = new_id

                    def repair(prompt, attempt):
                        if not authorized():
                            raise Fault("changed")
                        if fallback:
                            if not both_empty(engines, cwd):
                                raise Fault("quota_unconfirmed")
                        else:
                            remaining, _ = health(
                                engines.probe(target, cwd), time.time()
                            )
                            if remaining is None or remaining <= 0:
                                raise Fault("target_limit")
                        if workspace.snapshot(state["workspace"]) != live:
                            raise Fault("workspace_conflict")
                        if not authorized():
                            raise Fault("changed")
                        state["workspace_repairs"] = attempt
                        save_receipt(receipt, state)
                        write(folder / "state.json", encode(state))
                        if fallback:
                            return fallback.ask(prompt)
                        session, reply = engines.run_step(
                            target, prompt, cwd, 240, conversation=True, resume=new_id
                        )
                        if session != new_id:
                            raise Fault("workspace_session")
                        return reply

                    result = workspace.finish(
                        folder,
                        state,
                        ticket,
                        bundle,
                        live,
                        result,
                        authorized,
                        repair=repair,
                    )
                if not authorized():
                    raise Fault("changed")
                if fallback:
                    state.update(
                        status="paused",
                        reason="fallback_complete",
                        answer=check(result),
                    )
                    _record_fallback_turn(state, source, ident)
                else:
                    state.update(status="done", target_id=new_id, answer=check(result))
            except Exception as exc:
                state.update(
                    status="paused", reason=getattr(exc, "kind", type(exc).__name__)
                )
            save_receipt(receipt, state)
            if state["status"] == "done":
                advance(state)
            state.pop("pending_carry", None)
            write(folder / "state.json", encode(state))
            if live is not None:
                try:
                    workspace.prune(folder, state)
                except (OSError, ValueError, Fault):
                    pass
            return state


def version():
    here = Path(__file__).resolve().parent
    return sha(
        "".join(
            (here / name).read_text(encoding="utf8")
            for name in (
                "desktop.py",
                "attachments.py",
                "handoff_context.py",
                "workspace.py",
                "workspace_tests.py",
                "win_tests.py",
                "engines.py",
                "guard.py",
                "relay.py",
                "agy_adapter.py",
            )
        )
    )


def monitor():
    BASE.mkdir(parents=True, exist_ok=True)
    running = version()
    with exclusive(BASE):
        write(BASE / "monitor.json", encode(dict(pid=os.getpid(), version=running)))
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
            # Reload only between dispatches, after a stable update.
            try:
                changed = version()
                if changed != running:
                    time.sleep(2)
                    if changed == version():
                        break
            except OSError:
                continue
    restart_monitor()


def restart_monitor():
    args = [sys.executable, "-B", str(Path(__file__).resolve()), "monitor"]
    if os.name == "nt":
        # Windows execv joins unquoted arguments, breaking paths with spaces.
        subprocess.Popen(
            args,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        os.execv(sys.executable, args)


if __name__ == "__main__":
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
