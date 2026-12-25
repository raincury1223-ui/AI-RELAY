"""On-demand worker. One worker per task, independent of the desktop panel."""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from relay import HOME, Fault, Relay, create, exclusive, load, write

HERE = Path(__file__).resolve().parent


def start(root, resume=False):
    if root.parent.resolve() != (HOME / "runs").resolve():
        raise Fault("path")
    exe = Path(sys.executable).with_name("pythonw.exe")
    return subprocess.Popen(
        [str(exe), "-B", str(HERE / "worker.py"), "run", root.name]
        + (["--resume"] if resume else []),
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        cwd=HERE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def run_worker(root, resume=False):
    if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", root.name):
        raise Fault("id")
    with exclusive(root / "service"):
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
                        return relay.save("paused", "manual")
                time.sleep(max(0.1, min(3, s["wake"] - time.time())))


def launch(root, resume=False):
    (root / "service").mkdir(exist_ok=True)
    return start(root, resume)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["submit", "run", "status", "pause"])
    p.add_argument("target")
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    if args.action == "submit":
        root = create(load(Path(args.target)))
        launch(root)
        print(root)
    else:
        if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", args.target):
            p.error("invalid id")
        root = HOME / "runs" / args.target
        if args.action == "pause":
            write(root / "pause", "pause")
        elif args.action == "status":
            print(json.dumps(load(root / "STATE.json"), ensure_ascii=False))
        else:
            (root / "service").mkdir(exist_ok=True)
            try:
                print(run_worker(root, args.resume)["status"])
            except Fault as exc:
                if exc.kind != "busy":
                    raise
