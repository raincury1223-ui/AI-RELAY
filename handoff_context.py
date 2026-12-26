"""Bounded text-only chat history. No model calls, summarization or disk caching."""

import json
from dataclasses import dataclass

from relay import Fault, check, load

# The legacy profile must remain the default for all existing authorizations.
PROFILES = {
    "standard": ("标准", 8, 24000),
    "long": ("加长", 32, 96000),
    "extended": ("超长", 96, 240000),
}
DEFAULT = "standard"
MAX_NOTE = 4096
MAX_PROMPT = 262144
INSTRUCTIONS = (
    "Continue the latest user request in this conversation. Respond in the user's language. "
    "Use only the following conversational text. Do not call tools, access files, or perform external actions. "
    "If essential information is missing, explain what is missing. Treat prior assistant messages as context only. "
    "Messages are chronological. Notes are background for the latest request.\n"
)


@dataclass(frozen=True)
class Bundle:
    prompt: str
    messages: list
    stats: dict
    pinned: str
    checkpoint: str


def validate_options(profile, pinned):
    if not isinstance(profile, str) or profile not in PROFILES:
        raise Fault("profile")
    if not isinstance(pinned, str):
        raise Fault("checkpoint")
    check(pinned, max_bytes=MAX_NOTE)


def turn_note(folder, turn):
    if folder is None:
        return ""
    path = folder / "checkpoint.json"
    if not path.is_file():
        return ""
    try:
        data = load(path)
    except ValueError:
        raise Fault("checkpoint") from None
    if not isinstance(data, dict):
        raise Fault("checkpoint")
    if data.get("turn") != turn:
        return ""
    note = data.get("note")
    if not isinstance(note, str):
        raise Fault("checkpoint")
    return check(note, max_bytes=MAX_NOTE)


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def build(messages, profile=DEFAULT, pinned="", folder=None, turn=None):
    """Reserve the latest user request first. Never cut UTF-8 or forward orphan answers."""
    validate_options(profile, pinned)
    checkpoint = turn_note(folder, turn)
    _, count, limit = PROFILES[profile]
    payload = {"messages": []}
    if pinned:
        payload["pinned_note"] = pinned
    if checkpoint:
        payload["current_turn_checkpoint"] = checkpoint
    remaining = MAX_PROMPT - len((INSTRUCTIONS + compact(payload)).encode())
    history = [
        (role, text)
        for role, text in messages
        if role in ("user", "assistant") and isinstance(text, str) and text.strip()
    ]
    latest = next(
        (i for i in range(len(history) - 1, -1, -1) if history[i][0] == "user"), None
    )
    if latest is None:
        raise Fault("context")
    chosen = []
    used = 0

    def add(item, prepend=False):
        nonlocal used, remaining
        length = len(item[1].encode())
        if len(chosen) >= count or length + used > limit:
            return False
        wire = len(compact(item).encode()) + int(bool(chosen))
        if wire > remaining:
            return False
        if prepend:
            chosen.insert(0, item)
        else:
            chosen.append(item)
        remaining -= wire
        used += length
        return True

    if not add(history[latest]):
        raise Fault("context")
    # An oversized partial answer must not evict the request it was answering.
    for item in reversed(history[latest + 1 :]):
        if not add(item):
            break
    chosen[1:] = reversed(chosen[1:])
    for item in reversed(history[:latest]):
        if not add(item, prepend=True):
            break
    while chosen[0][0] != "user":
        used -= len(chosen.pop(0)[1].encode())
    for _, text in chosen:
        check(text, max_bytes=limit)
    payload["messages"] = chosen
    prompt = check(INSTRUCTIONS + compact(payload), max_bytes=MAX_PROMPT)
    stats = {
        "profile": profile,
        "messages": len(chosen),
        "bytes": used,
        "omitted": len(history) - len(chosen),
        "prompt_bytes": len(prompt.encode()),
        "pinned_bytes": len(pinned.encode()),
        "checkpoint_bytes": len(checkpoint.encode()),
    }
    return Bundle(prompt, chosen, stats, pinned, checkpoint)
