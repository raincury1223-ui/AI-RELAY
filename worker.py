"""On-demand worker. One worker per task, independent of the desktop panel."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from engines import Engines
from relay import (
    HOME,
    Fault,
    Relay,
    create,
    delete_run,
    exclusive,
    health,
    load,
    move_run,
    pause_run,
    record_worker_error,
    run_guard,
    write,
)

HERE = Path(__file__).resolve().parent


def start(root, resume=False):
    if root.parent.resolve() != (HOME / "runs").resolve():
        raise Fault("path")
    tail = ["-B", str(HERE / "worker.py"), "run", root.name] + (
        ["--resume"] if resume else []
    )
    if os.name == "nt":
        exe = Path(sys.executable).with_name("pythonw.exe")
        if not exe.is_file():
            exe = Path(sys.executable)
        return subprocess.Popen(
            [str(exe)] + tail,
            creationflags=subprocess.CREATE_NO_WINDOW
            | subprocess.CREATE_NEW_PROCESS_GROUP,
            cwd=HERE,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return subprocess.Popen(
        [sys.executable] + tail,
        start_new_session=True,
        cwd=HERE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def run_worker(root, resume=False):
    if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", root.name):
        raise Fault("id")
    try:
        with run_guard(root), exclusive(root / "service"):
            while True:
                s = Relay(root).run(resume)
                resume = False
                if s["status"] != "waiting":
                    return s
                while time.time() < s["wake"]:
                    if (root / "pause").exists():
                        with exclusive(root):
                            relay = Relay(root)
                            relay.s = load(root / "STATE.json")
                            (root / "pause").unlink(missing_ok=True)
                            return relay.save("paused", "manual")
                    time.sleep(max(0.1, min(3, s["wake"] - time.time())))
    except Exception as exc:
        if not (isinstance(exc, Fault) and exc.kind == "busy"):
            record_worker_error(root, exc)
        raise


def launch(root, resume=False):
    (root / "service").mkdir(exist_ok=True)
    return start(root, resume)


def probe_once(model=None):
    engines = Engines(model=model)
    summary = {}
    for who in ("codex", "gemini"):
        try:
            with tempfile.TemporaryDirectory() as cwd:
                windows = engines.probe(who, Path(cwd))
                low, reset = health(windows, time.time())
                summary[who] = {
                    "remaining_fraction": low,
                    "resets_at": reset,
                    "windows": windows,
                }
        except Fault as exc:
            summary[who] = {"error": exc.kind}
    return summary


def list_runs(archived=False):
    runs_dir = HOME / "runs"
    if archived:
        runs_dir = runs_dir / ".archive"
    if not runs_dir.exists():
        return []
    rows = []
    for root in sorted(runs_dir.glob("*"), reverse=True):
        try:
            s = load(root / "STATE.json")
            t = load(root / "TASK.json")
            rows.append(
                {
                    "id": root.name,
                    "goal": t.get("goal", ""),
                    "engine": s.get("engine"),
                    "step": f"{s.get('step', 0)}/{len(t.get('steps', []))}",
                    "switches": s.get("switches", 0),
                    "status": s.get("status"),
                    "reason": s.get("reason", ""),
                }
            )
        except (OSError, ValueError, KeyError):
            continue
    return rows


def clean_runs(include_paused=False):
    runs_dir = HOME / "runs"
    if not runs_dir.exists():
        return {"archived": [], "skipped": 0}
    allowed = ("done", "paused") if include_paused else ("done",)
    archived = []
    skipped = 0
    for root in sorted(runs_dir.glob("*")):
        if root.name.startswith("."):
            continue
        try:
            state = load(root / "STATE.json")
            if state.get("status") not in allowed:
                skipped += 1
                continue
            if delete_run(root):
                archived.append(root.name)
        except (Fault, OSError, ValueError, AttributeError):
            skipped += 1
    return {"archived": archived, "skipped": skipped}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="AI Relay background worker & CLI")
    p.add_argument(
        "action",
        choices=[
            "submit",
            "run",
            "resume",
            "status",
            "pause",
            "probe",
            "list",
            "delete",
            "archive",
            "restore",
            "archived",
            "clean",
        ],
    )
    p.add_argument("target", nargs="?")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--include-paused", action="store_true")
    p.add_argument("--model", default=None)
    args = p.parse_args()
    if args.action == "probe":
        print(json.dumps(probe_once(args.model), ensure_ascii=False, indent=2))
    elif args.action in ("list", "archived"):
        print(
            json.dumps(
                list_runs(args.action == "archived"), ensure_ascii=False, indent=2
            )
        )
    elif args.action == "clean":
        print(
            json.dumps(
                clean_runs(include_paused=args.include_paused),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.action == "submit":
        if not args.target:
            p.error("submit requires a task JSON path")
        root = create(load(Path(args.target)))
        launch(root)
        print(root)
    else:
        if not args.target or not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", args.target):
            p.error("invalid id")
        root = HOME / "runs" / args.target
        if args.action == "pause":
            pause_run(root)
        elif args.action in ("delete", "archive", "restore"):
            if not move_run(root, restore=args.action == "restore"):
                p.error("run not found")
            print("restored" if args.action == "restore" else "archived", root.name)
        elif args.action == "status":
            print(json.dumps(load(root / "STATE.json"), ensure_ascii=False, indent=2))
        elif args.action == "resume":
            launch(root, resume=True)
            print("resumed", root.name)
        else:
            (root / "service").mkdir(exist_ok=True)
            try:
                print(run_worker(root, args.resume)["status"])
            except Fault as exc:
                if exc.kind != "busy":
                    raise
