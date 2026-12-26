"""CLI adapters. Provider credentials are handled only by their official clients."""

import http.client
import json
import os
import queue
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from guard import Fault, Job, run

ROOT = Path(__file__).resolve().parent
GEMINI_PART_BYTES = 156000
AGY_SETTINGS = json.dumps(
    {
        "useG1Credits": False,
        "modelProvider": "",
        "allowNonWorkspaceAccess": False,
        "permissions": {
            "deny": [
                x + "(*)"
                for x in [
                    "read_file",
                    "write_file",
                    "read_url",
                    "execute_url",
                    "download_url",
                    "command",
                    "mcp",
                ]
            ]
        },
    },
    separators=(",", ":"),
)


def agy():
    return [binary("gemini"), "--no-server", "--settings", AGY_SETTINGS]


def agy_fault(text):
    from agy_adapter import classify_error

    if re.search(
        "billing|payment|credit balance|spend(?:ing)? limit|budget exceeded", text, re.I
    ):
        return Fault("billing")
    return Fault(classify_error(text))


CODEX_EFFORTS = ("low", "medium", "high")
GEMINI_MODELS = (
    "gemini-4-neon-high",
    "gemini-4-carbon-high",
    "gemini-4-hydrogen",
)


def default_gemini_model():
    return os.environ.get("AI_RELAY_GEMINI_MODEL", "").strip() or "gemini-4-neon-high"


def default_codex_effort(prompt="", effort=None):
    if effort in CODEX_EFFORTS:
        return effort
    env = os.environ.get("AI_RELAY_CODEX_EFFORT", "").strip().lower()
    if env in CODEX_EFFORTS:
        return env
    if isinstance(prompt, str) and prompt.lstrip().startswith(
        "AI Relay workspace handoff"
    ):
        return "medium"
    return "low"


def binary(name):
    env_key = "AI_RELAY_CODEX_BIN" if name == "codex" else "AI_RELAY_AGY_BIN"
    override = os.environ.get(env_key, "").strip()
    if override:
        if Path(override).is_file():
            return override
        raise Fault("missing_" + name)

    is_win = os.name == "nt"
    if name == "gemini":
        if is_win:
            local = os.environ.get("LOCALAPPDATA")
            if local:
                path = Path(local) / "agy/bin/agy.exe"
                if path.is_file():
                    return str(path)
        else:
            path = Path.home() / ".local/bin/agy"
            if path.is_file():
                return str(path)
    exe = (
        ("codex.exe" if name == "codex" else "agy.exe")
        if is_win
        else ("codex" if name == "codex" else "agy")
    )
    p = shutil.which(exe)
    if not p and name == "codex":
        saved = ROOT / "codex.path"
        if (
            saved.exists()
            and Path(saved.read_text(encoding="utf-8-sig").strip()).is_file()
        ):
            return saved.read_text(encoding="utf-8-sig").strip()
    if not p:
        raise Fault("missing_" + name)
    return p


def codex_probe(cwd, action=None):
    with Job([binary("codex"), "app-server"], cwd) as p:
        q = queue.Queue()

        def reader():
            for line in p.stdout:
                try:
                    q.put(json.loads(line))
                except ValueError:
                    continue
            q.put(None)

        def drain():
            for _ in p.stderr:
                pass

        p.readers = [threading.Thread(target=fn, daemon=True) for fn in (reader, drain)]
        for thread in p.readers:
            thread.start()

        def rpc(method, params, index=None):
            msg = {"method": method, "params": params}
            if index:
                msg["id"] = index
            p.stdin.write(json.dumps(msg).encode() + b"\n")
            p.stdin.flush()
            if not index:
                return
            deadline = time.monotonic() + 25
            while True:
                try:
                    r = q.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise Fault("timeout") from None
                if not r:
                    raise Fault("probe_exit")
                if r.get("id") == index:
                    if "error" in r:
                        raise Fault("probe_failed")
                    return r["result"]

        rpc("initialize", {"clientInfo": {"name": "ai_relay", "version": "1.0"}}, 1)
        rpc("initialized", {})
        if action is not None:
            return action(rpc)
        a = rpc("account/read", {"refreshToken": False}, 2).get("account") or {}
        if a.get("type") != "chatgpt":
            raise Fault("auth")
        r = rpc("account/rateLimits/read", {}, 3)
        b = (
            (r.get("rateLimitsByLimitId") or {}).get("codex")
            or r.get("rateLimits")
            or {}
        )
        if b.get("limitId") not in (None, "codex"):
            return []
        windows = []
        for key in ("primary", "secondary"):
            w = b.get(key) or {}
            value = w.get("usedPercent")
            if type(value) in (int, float) and 0 <= value <= 100:
                windows.append(
                    dict(
                        window_minutes=w.get("windowDurationMins"),
                        remaining_fraction=(100 - value) / 100,
                        resets_at=w.get("resetsAt"),
                        fetched_at=time.time(),
                        status="ok",
                    )
                )
        return windows


def codex_step(
    prompt, cwd, timeout, conversation=False, *, resume=None, images=(), effort=None
):
    args = [
        binary("codex"),
        "exec",
        "--ignore-user-config",
        "--no-read-memories",
        "--ephemeral",
        "--no-subagents",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "--web-search",
        "disabled",
        "--json",
        "--effort",
        default_codex_effort(prompt, effort),
        "--disable",
        "shell_tool",
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "unified_exec",
        "--disable",
        "view_image",
        "--disable",
        "image_generation",
        "--enable",
        "skip_host_skill_discovery",
        "-",
    ]
    if conversation:
        args.remove("--ephemeral")
    if resume:
        # Set these on the initial session. Codex rejects both on resume.
        args.remove("--no-subagents")
        args.remove("--no-read-memories")
        args[-1:] = ["resume", resume, "-"]
    if images:
        if resume or not conversation:
            raise Fault("attachment")
        for index, data in enumerate(images):
            path = Path(cwd) / f"attachment-{index + 1}.png"
            with path.open("xb") as f:
                f.write(data)
            args[-1:-1] = ["--image", str(path)]
    code, out, err = run(args, cwd, prompt.encode(), timeout)
    answer = None
    thread_id = None
    complete = False
    errors = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") or {}
        typ = event.get("type")
        if typ == "thread.started":
            thread_id = event.get("thread_id")
        if typ == "turn.completed":
            complete = True
        if typ in ("turn.failed", "error"):
            errors.append(json.dumps(event))
        if item.get("type") in (
            "command_execution",
            "mcp_tool_call",
            "file_change",
            "web_search",
        ):
            raise Fault("approval")
        if item.get("type") == "agent_message" and typ == "item.completed":
            answer = item.get("text")
    if code or not answer or not complete or errors:
        e = " ".join(errors) + " " + err[-1800:]
        if re.search(
            r"usageLimitExceeded|hit your usage limit|reached your usage limit", e, re.I
        ):
            raise Fault("quota")
        if re.search(r"authentication required|unauthorized|login required", e, re.I):
            raise Fault("auth")
        if re.search(r"\b(429|503|502|504)\b", e):
            raise Fault("transient")
        if not complete or errors:
            raise Fault("incomplete")
        raise Fault("codex_failed")
    if conversation:
        if not thread_id:
            raise Fault("incomplete")
        return thread_id, answer
    return answer


def fallback_endpoint(config):
    """Validate the exact, user-approved Chat Completions destination."""
    from relay import check

    if not isinstance(config, dict) or set(config) != {"url", "model"}:
        raise Fault("fallback_config")
    url = check(config["url"], max_bytes=512)
    model = check(config["model"], max_bytes=128)
    if not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,127}", model
    ) or not re.fullmatch(
        r"https?://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/(?:[a-zA-Z0-9_-]+/)*chat/completions",
        url,
    ):
        raise Fault("fallback_config")
    try:
        dest = urlsplit(url)
        if dest.port == 0:
            raise Fault("fallback_config")
    except ValueError:
        raise Fault("fallback_config") from None
    if dest.scheme != "https" and dest.hostname not in ("127.0.0.1", "localhost"):
        raise Fault("fallback_config")
    return dest


class Fallback:
    """Memory-only message history. No tool definitions, proxy or redirect handling."""

    def __init__(self, config):
        self.dest = fallback_endpoint(config)
        self.config = config.copy()
        self.messages = []

    def ask(self, prompt):
        from relay import check

        dest = self.dest
        local = dest.hostname in ("127.0.0.1", "localhost")
        headers = {"Content-Type": "application/json"}
        if not local:
            key = os.environ.get("AI_RELAY_FALLBACK_KEY", "")
            if not key or os.environ.get("AI_RELAY_FALLBACK_URL") != self.config["url"]:
                raise Fault("fallback_auth")
            headers["Authorization"] = "Bearer " + key
        messages = self.messages + [
            dict(role="user", content=check(prompt, max_bytes=1500000))
        ]
        body = check(
            json.dumps(
                dict(model=self.config["model"], messages=messages, stream=False),
                ensure_ascii=False,
            ),
            max_bytes=4000000,
        ).encode()
        cls = (
            http.client.HTTPSConnection
            if dest.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = cls(dest.hostname, dest.port, timeout=120)
        try:
            conn.request("POST", dest.path, body, headers)
            response = conn.getresponse()
            if response.status != 200:
                raise Fault("fallback_http")
            data = response.read(2000001)
            if len(data) > 2000000:
                raise Fault("size")
            choice = json.loads(data)["choices"][0]
            msg = choice["message"]
            if (
                choice.get("finish_reason") != "stop"
                or msg.get("role") != "assistant"
                or msg.get("tool_calls")
                or msg.get("function_call")
            ):
                raise Fault("fallback_response")
            answer = check(msg["content"], max_bytes=1500000)
            if not answer.strip():
                raise Fault("fallback_response")
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            KeyError,
            IndexError,
            AttributeError,
            TypeError,
            RecursionError,
        ):
            raise Fault("fallback_response") from None
        finally:
            conn.close()
        self.messages = messages + [dict(role="assistant", content=answer)]
        return answer


class Engines:
    def __init__(self, model=None, effort=None):
        self.model = default_gemini_model() if model is None else model
        self.effort = effort

    def probe(self, name, cwd):
        if name == "codex":
            return codex_probe(cwd)
        from agy_adapter import parse_usage

        code, out, err = run(agy() + ["usage", "--json"], cwd, timeout=40)
        if code:
            raise agy_fault(err + " " + out)
        try:
            payload = json.loads(out)
        except ValueError:
            return []
        return parse_usage(payload, self.model, time.time())

    def run_workspace_parts(self, parts, final, cwd, authorized):
        """Stage large Gemini requests in one explicit session. Never resume by recency."""
        session = None
        deadline = time.monotonic() + 480
        for index, part in enumerate([*parts, final]):
            if not authorized():
                raise Fault("changed")
            remaining = int(deadline - time.monotonic())
            if remaining < 10:
                raise Fault("timeout")
            ack = None
            if index < len(parts):
                ack = "RECEIVED-" + uuid.uuid4().hex[:12]
                part += f"\nEnd of data. Reply with exactly this one line and nothing else:\n{ack}"
            if len(part.encode()) > GEMINI_PART_BYTES:
                raise Fault("size")
            ident, answer = self.run_step(
                "gemini",
                part,
                cwd,
                min(240, remaining),
                conversation=True,
                resume=session,
            )
            if not re.fullmatch(
                r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", ident
            ) or (session and ident != session):
                raise Fault("workspace_session")
            if ack and answer.strip() != ack:
                raise Fault("workspace_ack")
            session = ident
        return session, answer

    def run_step(
        self, name, prompt, cwd, timeout, conversation=False, *, resume=None, images=()
    ):
        if name == "codex":
            return codex_step(
                prompt,
                cwd,
                timeout,
                conversation,
                resume=resume,
                images=images,
                effort=self.effort,
            )
        from agy_adapter import parse_result

        args = agy() + [
            "--disable-slash-commands",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--print-timeout",
            f"{max(5, timeout - 30)}s",
        ]
        if self.model:
            args += ["--model", self.model]
        if resume:
            args += ["--conversation", resume]
        body = (
            json.dumps(
                {"event": "user", "message": {"content": prompt}}, ensure_ascii=False
            )
            + "\n"
        )
        code, out, err = run(args, cwd, body.encode(), timeout)
        if "print timeout" in err.lower():
            raise Fault("timeout")
        try:
            events = [json.loads(line) for line in out.splitlines() if line.strip()]
            results = [ev["result"] for ev in events if ev.get("event") == "result"]
            if code or len(results) != 1 or results[0].get("error"):
                failure = str(results[-1].get("error", "")) if results else ""
                raise agy_fault(err + " " + failure)
            answer = parse_result(results[0])
            if conversation:
                if any(
                    "tool_call" in json.dumps(ev.get("step_update", {})).lower()
                    for ev in events
                ):
                    raise Fault("approval")
                return results[0]["conversation_id"], answer
            return answer
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Fault("gemini_failed") from None
