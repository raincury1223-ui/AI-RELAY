"""Local dashboard observations. No provider access or persistent usage telemetry."""

import time
from collections import deque

import worker
from relay import Fault, exclusive, load, run_guard


class UsageTrend:
    def __init__(self):
        self.samples = deque(maxlen=13)

    def record(self, remaining, reset, now=None):
        now = time.time() if now is None else now
        if remaining is None or not reset or reset <= now:
            self.samples.clear()
            return ""
        if self.samples:
            last, level, until = self.samples[-1]
            if (
                abs(until - reset) > 5
                or remaining > level
                or now - last > 900
                or now < last
            ):
                self.samples.clear()
        if not self.samples or now - self.samples[-1][0] >= 60:
            self.samples.append((now, remaining, reset))
        start, initial, _ = self.samples[0]
        used = initial - remaining
        if len(self.samples) < 3 or now - start < 600 or used < 0.01 or remaining <= 0:
            return ""
        duration = remaining * (now - start) / used
        if now + duration >= reset:
            return "按近期用量可用至重置"
        return f"按近期用量约剩 {max(1, round(duration / 60))} 分钟"


def wake_if_idle(folder):
    """Only reschedule a previously authorized wait. Never replay a running step."""
    with run_guard(folder), exclusive(folder / "service"), exclusive(folder):
        if (
            load(folder / "STATE.json").get("status") != "waiting"
            or (folder / "pause").exists()
        ):
            return False
    worker.launch(folder)
    return True


class Activity:
    def __init__(self, home, notify):
        self.home = home
        self.notify = notify
        self.known = {}
        self.initial = True
        self.next_wake = 0

    def scan(self):
        now = time.monotonic()
        check_waiters = now >= self.next_wake
        if check_waiters:
            self.next_wake = now + 60
        for kind, pattern in (
            ("task", "runs/*/STATE.json"),
            ("chat", "desktop/*/state.json"),
        ):
            for path in self.home.glob(pattern):
                if path.parent.name.startswith("."):
                    continue
                try:
                    entry = load(path)
                    status = entry.get("status")
                    if (
                        kind == "task"
                        and status == "waiting"
                        and check_waiters
                        and (path.parent / "service").is_dir()
                    ):
                        try:
                            wake_if_idle(path.parent)
                        except (OSError, Fault):
                            pass
                    signature = (
                        status,
                        entry.get("turn"),
                        entry.get("switches", 0),
                        entry.get("target_id"),
                    )
                    old = self.known.get(path)
                    self.known[path] = signature
                    if self.initial or old == signature:
                        continue
                    if kind == "task":
                        if status in ("done", "paused", "waiting"):
                            self.notify(
                                {
                                    "done": "托管任务已完成",
                                    "paused": "托管任务已暂停，请检查原因",
                                    "waiting": "双方额度不足，已安排自动复查",
                                }[status]
                            )
                        elif old and old[2] != signature[2]:
                            self.notify("托管任务已换手")
                    elif status in ("paused", "done"):
                        self.notify(
                            "桌面接力已暂停，请检查状态"
                            if status == "paused"
                            else "接手方已回复，打开桌面聊天查看"
                        )
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
        self.initial = False
