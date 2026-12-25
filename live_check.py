"""Three real worker calls. Only low-quota signals are injected, never extra credits."""

import argparse
import random
import time

from engines import Engines
from relay import Fault, Relay, create, encode, health, write


def sample(seed, first="codex", threshold=0.10):
    return dict(
        first=first,
        threshold=threshold,
        goal="双向接力验收 · 逐步计算，仅返回十进制整数文本",
        inputs={"start.txt": str(seed)},
        policy="local_only",
        steps=[
            dict(
                file="number.txt",
                instruction="Read start.txt and add 3. Content must be only the resulting integer as a string.",
                exact=str(seed + 3),
            ),
            dict(
                file="number.txt",
                instruction="Take the previous number.txt value and multiply by 2. Content must be only the resulting integer as a string.",
                exact=str((seed + 3) * 2),
            ),
            dict(
                file="number.txt",
                instruction="Subtract 5 from the current number.txt. Content must be only the resulting integer as a string.",
                exact=str((seed + 3) * 2 - 5),
            ),
        ],
    )


class Live(Engines):
    def __init__(self, first="codex", threshold=0.10):
        super().__init__()
        other = "gemini" if first == "codex" else "codex"
        self.sequence = [first, other, first]
        self.threshold = threshold
        self.sim_low = round(threshold / 2.0, 4)
        self.completed = []

    def probe(self, name, cwd):
        actual = super().probe(name, cwd)
        value, reset = health(actual, time.time())
        if value is None:
            raise Fault("unknown_" + name)
        if value <= self.threshold:
            raise Fault("insufficient_" + name)
        if self.completed and self.completed[-1] == name:
            return [
                dict(
                    status="ok",
                    fetched_at=time.time(),
                    remaining_fraction=self.sim_low,
                    resets_at=time.time() + 60,
                )
            ]
        return actual

    def run_step(self, name, prompt, cwd, timeout):
        if name != self.sequence[len(self.completed)]:
            raise Fault("sequence")
        result = super().run_step(name, prompt, cwd, timeout)
        self.completed.append(name)
        return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--first", choices=["codex", "gemini"], default="codex")
    ap.add_argument("--threshold", type=float, default=0.10)
    args = ap.parse_args()
    t = sample(random.randint(12, 39), first=args.first, threshold=args.threshold)
    p = create(t)
    print(p.name, flush=True)
    live = Live(first=args.first, threshold=args.threshold)
    s = Relay(
        p,
        live,
        observe=lambda s: print(
            s["status"], s["engine"], s["step"], s["reason"], flush=True
        ),
    ).run()
    if s["status"] != "done" or s["switches"] != 2:
        raise SystemExit(1)
    vals = [
        (p / "snapshots" / a["id"] / "content.txt").read_text(encoding="utf8").strip()
        for a in s["accepted"]
    ]
    report = {
        "task": p.name,
        "real_model_calls": True,
        "threshold": args.threshold,
        "simulated_signal": f"{live.sim_low:.1%} at both boundaries",
        "engines": [a["engine"] for a in s["accepted"]],
        "start": t["inputs"]["start.txt"],
        "values": vals,
        "passed": True,
    }
    write(p / "receipt.json", encode(report))
    print(report)
