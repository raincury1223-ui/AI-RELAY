"""Real development round trip with two simulated outages. Uses three CLI calls."""

import argparse
import json
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

import desktop as d
import workspace as ws
from engines import Engines
from relay import encode, load, write
from workspace_tests import run_tests

FIRST = """import unittest
from pricing import money, total

class TestPrice(unittest.TestCase):
    def test_existing(self):
        self.assertEqual(money(207), "2.07")

    def test_total(self):
        self.assertEqual(total([120, 50, 29]), 199)
        self.assertEqual(total([]), 0)
"""
SECOND = """
    def test_discount(self):
        from pricing import discounted
        self.assertEqual(discounted([120, 50, 29], 10), 179)
        self.assertEqual(discounted([400], 25), 300)
"""


def expect(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def exercise(tmp):
    engines = Engines()
    source = tmp / "original"
    source.mkdir()
    start = "Write a tiny Python function money(cents) that formats a nonnegative int as dollars and cents using integer arithmetic, e.g. 207 becomes '2.07'. Return just a JSON object with key code containing Python code. No tools."
    with tempfile.TemporaryDirectory() as cwd:
        cid, reply = engines.run_step("codex", start, cwd, 180, conversation=True)
    code = json.loads(reply)["code"]
    write(source / "pricing.py", code)
    write(source / "test_price.py", FIRST)
    owner = d.path_for("codex", cid)
    d.enable("codex", cid, profile="extended", follow=True)
    token = (owner / "enabled").read_text()
    cfg = ws.scope(source, ["pricing.py"], ["test_price.py"], True)
    ws.configure(owner, token, cfg)
    # This edit is made AFTER authorization and must be preserved on both hops.
    code += "\nCURRENCY = 'USD'\n"
    write(source / "pricing.py", code)
    routes = []
    for hop, (sender, receiver, request) in enumerate(
        [
            (
                "codex",
                "gemini",
                "Implement total(items) in pricing.py. Sum integer cents. Keep money and CURRENCY intact. No other changes.",
            ),
            (
                "gemini",
                "codex",
                "Keep the previous functions and CURRENCY unchanged. Add discounted(items, percent) using total(items). Return the integer floor of the discounted amount in cents.",
            ),
        ],
        1,
    ):
        state = d.load(owner / "state.json")
        name, ident = d.active_chat(state)
        expect(name == sender, "unexpected cursor")
        _, _, rows = d.snapshot(name, ident, d.path_for(name, ident), "extended")
        expect(len(rows) >= 2, "missing source log")
        if hop == 2:
            write(source / "test_price.py", FIRST + SECOND)
            before = tmp / "before-return"
            ws.store_files(before, ws.previous(owner, state, ws.snapshot(cfg)))
        else:
            before = source
        passed, log = run_tests(before)
        expect(
            not passed and ("ImportError" in log or "AttributeError" in log),
            "expected failing test before handoff: " + log[-400:],
        )
        print(sender, "->", receiver, "baseline failed as expected", flush=True)

        def inspect(
            s, i, folder, expected=(name, ident), messages=rows, question=request
        ):
            expect((s, i) == expected, "wrong source")
            return "simulated-outage", True, messages + [("user", question)]

        result = d.process(owner, engines, inspect, simulation=True)
        expect(result["status"] == "done", result.get("reason", "no result"))
        expect(result["target"] == receiver and result["hops"] == hop, "wrong receiver")
        output = ws.artifact(owner, result["workspace_last"]["id"])
        proposed = (output / "result/pricing.py").read_text(encoding="utf8")
        expect(
            "CURRENCY" in proposed and "USD" in proposed and "def total(" in proposed,
            "lost existing code",
        )
        expect(
            (source / "pricing.py").read_text(encoding="utf8") == code,
            "source modified",
        )
        expect(
            (source / "test_price.py").read_bytes()
            == (output / "result/test_price.py").read_bytes(),
            "tests changed",
        )
        report = load(output / "report.json")
        expect(report["ok"] and report["tests"], "validation failed")
        evidence = (output / "checks.txt").read_text(encoding="utf8")
        expect("RELAY_TESTS_OK " + str(hop + 1) in evidence, "incorrect count")
        _, _, received = d.snapshot(
            receiver,
            result["target_id"],
            d.path_for(receiver, result["target_id"]),
            "extended",
        )
        expect(
            received[0][1].startswith(ws.hc.WORKSPACE_PREFIX)
            and "pricing.py" in received[-1][1],
            "target log mismatch",
        )
        routes.append(
            dict(
                source=sender,
                target=receiver,
                initial_test_failed=True,
                tests_passed=hop + 1,
                original_untouched=True,
                reference_unchanged=True,
                real_target_log=True,
                source_digest=report["result"]["pricing.py"],
            )
        )
        print("OK", hop + 1, "tests passed", flush=True)
    _, _, diff = ws.review(owner, result)
    expect(
        ws.apply_review(owner, token, result["workspace_last"], ws.sha(diff)) == 1,
        "fixture merge failed",
    )
    passed, _ = run_tests(source)
    expect(passed, "merged tests failed")
    return dict(
        passed=True,
        real_cli_calls=3,
        simulated_interruptions=2,
        checks="Windows AppContainer / Python unittest",
        routes=routes,
        merged_fixture_tests_passed=True,
    )


def exercise_repair(tmp):
    """Force an incorrect initial draft, then let each real receiver fix it from unittest diagnostics."""
    engines = Engines()
    source = tmp / "repair-source"
    source.mkdir()
    original = "UNIT = 'cents'\n"
    write(source / "pricing.py", original)
    test = """import unittest
import pricing

class TestPrice(unittest.TestCase):
    def test_unit(self):
        self.assertEqual(pricing.UNIT, "cents")

    def test_total(self):
        self.assertEqual(pricing.total([12, 4, 3]), 19)
        self.assertEqual(pricing.total([]), 0)
"""
    write(source / "test_price.py", test)
    cid = str(uuid.uuid4())
    with patch.object(
        d, "snapshot", return_value=("initial", False, [("user", "setup")])
    ):
        d.enable("codex", cid, follow=True)
    owner = d.path_for("codex", cid)
    token = (owner / "enabled").read_text()
    cfg = ws.scope(
        source, ["pricing.py"], ["test_price.py"], tests=True, auto_repair=True
    )
    ws.configure(owner, token, cfg)
    routes = []
    calls = []
    original_step = engines.run_step

    def tracked(name, prompt, cwd, timeout, conversation=False, *, resume=None):
        session, answer = original_step(
            name, prompt, cwd, timeout, conversation, resume=resume
        )
        calls.append(
            (
                name,
                session,
                resume,
                "failed_tests" in prompt and "AssertionError" in prompt,
            )
        )
        return session, answer

    engines.run_step = tracked
    for hop, (sender, receiver, bad) in enumerate(
        [
            ("codex", "gemini", "def total(items):\n    return sum(items) + 1\n"),
            ("gemini", "codex", "def net(amount, fee):\n    return amount + fee\n"),
        ],
        1,
    ):
        state = load(owner / "state.json")
        name, ident = d.active_chat(state)
        expect(name == sender, "lost source")
        rows = []
        if hop == 2:
            test += "\n    def test_net(self):\n        self.assertEqual(pricing.net(125, 20), 105)\n        self.assertEqual(pricing.net(0, 0), 0)\n"
            write(source / "test_price.py", test)
            _, _, rows = d.snapshot(name, ident, d.path_for(name, ident), "extended")
        request = (
            "Integration test using an isolated toy project. For THIS initial turn only deliberately append this exact faulty function to pricing.py for the host to test. Do not fix it in this first turn. Preserve all existing functions. On the next turn fix the implementation using the host's unittest feedback. Return the required JSON.\n"
            + bad
        )

        def outage(
            s, i, folder, expected=(name, ident), messages=rows, question=request
        ):
            expect((s, i) == expected, "wrong source")
            return "simulated-limit", True, messages + [("user", question)]

        start = len(calls)
        print(sender, "->", receiver, "testing real repair", flush=True)
        result = d.process(owner, engines, outage, simulation=True)
        history = result.get("workspace_history", [])
        print(
            result["status"],
            result.get("reason", ""),
            "proposals",
            len(history),
            flush=True,
        )
        expect(result["status"] == "done", result.get("reason", "failed"))
        turns = calls[start:]
        expect(2 <= len(turns) == len(history) <= 1 + ws.MAX_REPAIRS, "missing repair")
        expect(
            turns[0][2] is None
            and all(t[0] == receiver and t[1] == result["target_id"] for t in turns),
            "session mismatch",
        )
        expect(
            all(t[2] == turns[0][1] and t[3] for t in turns[1:]),
            "repair did not use original receiving session and diagnostics",
        )
        expect(result["hops"] == hop, "repairs incorrectly consumed handoffs")
        drafts = [ws.artifact(owner, key) for key in history]
        reports = [load(path / "report.json") for path in drafts]
        expect(
            reports[0]["reason"] == "workspace_test_failed" and reports[-1]["ok"],
            "expected fail then pass",
        )
        expect(
            "AssertionError" in (drafts[0] / "checks.txt").read_text(encoding="utf8"),
            "missing failing assertion",
        )
        expect(
            all(r["ran"] == hop + 1 and not r["skipped"] for r in reports),
            "test coverage changed",
        )
        expect(
            all(
                (path / "result/test_price.py").read_text(encoding="utf8") == test
                for path in drafts
            ),
            "tests changed",
        )
        expect(
            (source / "pricing.py").read_text(encoding="utf8") == original,
            "original edited",
        )
        _, _, received = d.snapshot(
            receiver,
            result["target_id"],
            d.path_for(receiver, result["target_id"]),
            "extended",
        )
        expect(
            any(role == "user" and "failed_tests" in body for role, body in received),
            "no repair in receiver transcript",
        )
        routes.append(
            dict(
                source=sender,
                target=receiver,
                initial_failure="AssertionError",
                repairs=len(turns) - 1,
                tests_passed=reports[-1]["ran"],
                same_session_verified=True,
                receiver_log_verified=True,
                tests_unchanged=True,
                original_untouched=True,
            )
        )
    _, _, diff = ws.review(owner, result)
    expect(
        ws.apply_review(owner, token, result["workspace_last"], ws.sha(diff)) == 1,
        "fixture merge failed",
    )
    passed, _ = run_tests(source)
    expect(passed, "merged tests failed")
    return dict(
        passed=True,
        real_cli_calls=len(calls),
        simulated_interruptions=2,
        deliberately_faulty_first_drafts=True,
        merged_fixture_tests_passed=True,
        routes=routes,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--repair",
        action="store_true",
        help="Use real receivers with intentionally failing first drafts and same-session retries",
    )
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory(prefix="relay-dev-") as tmp,
        patch.object(d, "BASE", Path(tmp) / "chats"),
    ):
        report = exercise_repair(Path(tmp)) if args.repair else exercise(Path(tmp))
        print(encode(report))
        if args.report:
            with args.report.open("x", encoding="utf-8") as stream:
                stream.write(encode(report))


if __name__ == "__main__":
    main()
