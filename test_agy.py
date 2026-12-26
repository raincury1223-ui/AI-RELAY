"""Unit tests for agy_adapter (Python 3.9 stdlib unittest, mock payloads only)."""

import math
import unittest
from datetime import datetime, timezone

import agy_adapter


class TestClassifyError(unittest.TestCase):
    def test_ordinary_429_is_transient_not_quota(self):
        cases = (
            "429",
            "HTTP/1.1 429 Too Many Requests",
            "Error: status code 429 - rate limit exceeded, retry after 5s",
            "Too many requests per minute (RPM throttled)",
        )
        for msg in cases:
            with self.subTest(msg=msg):
                self.assertEqual(agy_adapter.classify_error(msg), "transient")

    def test_explicit_quota_exhaustion(self):
        cases = (
            "usageLimitExceeded: 5-hour usage limit reached",
            "HTTP 429 Too Many Requests: 5-hour usage limit reached, resets at 2026-12-24T18:00:00Z",
            "Error: You have exceeded your current quota for this model.",
            "weekly usage limit exceeded",
            "out of prepaid AI credits",
            "五小时额度已用尽，请稍后再试",
        )
        for msg in cases:
            with self.subTest(msg=msg):
                self.assertEqual(agy_adapter.classify_error(msg), "quota")

    def test_auth_errors(self):
        cases = (
            "Error: Not logged in. Run agy login first.",
            "HTTP 401 Unauthorized: access token expired",
            "OAuth failed: invalid credentials",
            "认证失败：登录失效，请重新登录",
        )
        for msg in cases:
            with self.subTest(msg=msg):
                self.assertEqual(agy_adapter.classify_error(msg), "auth")

    def test_approval_errors(self):
        cases = (
            "APPROVAL_BLOCKED: tool execution requires approval",
            "Cannot prompt in headless mode: user confirmation required",
            "Trust this workspace before running commands",
            "等待人工审批后继续",
        )
        for msg in cases:
            with self.subTest(msg=msg):
                self.assertEqual(agy_adapter.classify_error(msg), "approval")

    def test_timeout_and_gateway_timeout(self):
        self.assertEqual(
            agy_adapter.classify_error("command timed out after 300s"),
            "timeout",
        )
        self.assertEqual(
            agy_adapter.classify_error("context deadline exceeded"),
            "timeout",
        )
        self.assertEqual(
            agy_adapter.classify_error("执行超时"),
            "timeout",
        )
        # Upstream 504 Gateway Timeout is classified as transient server fault.
        self.assertEqual(
            agy_adapter.classify_error("HTTP 504 Gateway Timeout"),
            "transient",
        )

    def test_transient_server_and_network_errors(self):
        cases = (
            "HTTP 503 Service Unavailable",
            "status=502 Bad Gateway",
            "Connection reset by peer (ECONNRESET)",
            "stream interrupted unexpectedly",
        )
        for msg in cases:
            with self.subTest(msg=msg):
                self.assertEqual(agy_adapter.classify_error(msg), "transient")

    def test_unknown_and_strict_non_false_positives(self):
        cases = (
            "",
            "   ",
            "SyntaxError: invalid syntax on line 500",
            "PermissionError: [Errno 13] Permission denied: '/tmp/file.txt'",
            "RESOURCE_EXHAUSTED",
            "AssertionError: expected 1 got 2",
        )
        for msg in cases:
            with self.subTest(msg=msg):
                self.assertEqual(agy_adapter.classify_error(msg), "unknown")
        self.assertEqual(agy_adapter.classify_error(None), "unknown")  # type: ignore[arg-type]


class TestParseUsage(unittest.TestCase):
    def test_1_6_3_envelope(self):
        data = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.55,
                                    "reset_time": "2030-01-01T01:00:00Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.85,
                                    "reset_time": "2029-12-27T01:00:00Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-5h", "window": "5h", "remaining_fraction": 0}
                            ],
                        },
                    ]
                },
            },
        }
        result = agy_adapter.parse_usage(data, "gemini-4-neon-high", 1600000000)
        self.assertEqual(
            [(w["window_minutes"], w["remaining_fraction"]) for w in result],
            [(300, 0.85), (10080, 0.55)],
        )
        self.assertTrue(all(w["resets_at"] for w in result))
        data["command"]["name"] = "something_else"
        self.assertEqual(
            agy_adapter.parse_usage(data, "gemini-4-neon-high", 1600000000), []
        )

    def setUp(self):
        self.now = 1766548800.0  # 2025-12-24T04:00:00Z
        self.reset_5h_iso = "2025-12-24T09:00:00Z"
        self.reset_5h_ts = datetime(
            2025, 12, 24, 9, 0, 0, tzinfo=timezone.utc
        ).timestamp()
        self.reset_7d_iso = "2025-12-31T04:00:00+00:00"
        self.reset_7d_ts = datetime(
            2025, 12, 31, 4, 0, 0, tzinfo=timezone.utc
        ).timestamp()

    def test_parse_flat_quotas_list_matching_gemini_family(self):
        payload = {
            "quotas": [
                {
                    "model_group": "gemini",
                    "window": "weekly",
                    "remaining_fraction": 0.65,
                    "resets_at": self.reset_7d_iso,
                },
                {
                    "model_group": "gemini",
                    "window": "5h",
                    "remaining_fraction": 0.12,
                    "resets_at": self.reset_5h_iso,
                },
                {
                    "model_group": "3p",
                    "window": "5h",
                    "remaining_fraction": 0.99,
                    "resets_at": self.reset_5h_iso,
                },
            ]
        }
        windows = agy_adapter.parse_usage(payload, "gemini-4-neon", self.now)
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0]["window_minutes"], 300)
        self.assertAlmostEqual(windows[0]["remaining_fraction"], 0.12)
        self.assertEqual(windows[0]["resets_at"], self.reset_5h_ts)
        self.assertEqual(windows[0]["fetched_at"], self.now)
        self.assertEqual(windows[0]["status"], "ok")

        self.assertEqual(windows[1]["window_minutes"], 10080)
        self.assertAlmostEqual(windows[1]["remaining_fraction"], 0.65)
        self.assertEqual(windows[1]["resets_at"], self.reset_7d_ts)

    def test_parse_nested_windows_and_used_percent(self):
        payload = {
            "fetched_at": "2025-12-24T03:59:30.123456789Z",
            "limits": [
                {
                    "model_group": "gemini-4-neon",
                    "windows": [
                        {
                            "window_minutes": 300,
                            "used_percent": 100.0,
                            "resets_at": self.reset_5h_ts,
                        }
                    ],
                }
            ],
        }
        windows = agy_adapter.parse_usage(payload, "Gemini 4 Neon", self.now)
        self.assertEqual(len(windows), 1)
        w = windows[0]
        self.assertEqual(w["window_minutes"], 300)
        self.assertEqual(w["remaining_fraction"], 0.0)
        self.assertEqual(w["status"], "exhausted")
        self.assertEqual(w["resets_at"], self.reset_5h_ts)
        self.assertAlmostEqual(
            w["fetched_at"],
            datetime(2025, 12, 24, 3, 59, 30, 123456, tzinfo=timezone.utc).timestamp(),
        )

    def test_remaining_count_only_preserves_count_and_leaves_fraction_none(self):
        payload = {
            "quotas": [
                {
                    "model": "gemini-4-neon",
                    "window": "5h",
                    "remaining_count": 7,
                    "resets_in_seconds": 1800,
                }
            ]
        }
        windows = agy_adapter.parse_usage(payload, "gemini-4-neon", self.now)
        self.assertEqual(len(windows), 1)
        w = windows[0]
        self.assertIsNone(w["remaining_fraction"])
        self.assertEqual(w["remaining_count"], 7)
        self.assertEqual(w["resets_at"], self.now + 1800.0)
        self.assertEqual(w["status"], "ok")

    def test_expired_sample_past_reset_marked_unknown(self):
        payload = {
            "fetched_at": 1000.0,
            "quotas": [
                {
                    "model": "gemini-4-neon",
                    "window_minutes": 300,
                    "remaining_fraction": 0.05,
                    "resets_at": 1500.0,
                }
            ],
        }
        windows = agy_adapter.parse_usage(payload, "gemini-4-neon", 2000.0)
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0]["status"], "unknown")

    def test_strict_rejects_mismatched_model_unknown_structure_and_bad_values(self):
        # Model group mismatch (neon != hydrogen)
        payload_mismatch = {
            "quotas": [
                {
                    "model_group": "gemini-4-hydrogen",
                    "window": "5h",
                    "remaining_fraction": 0.5,
                }
            ]
        }
        self.assertEqual(
            agy_adapter.parse_usage(payload_mismatch, "gemini-4-neon", self.now), []
        )

        # Missing model selector -> do not guess it matches everything
        payload_no_selector = {"quotas": [{"window": "5h", "remaining_fraction": 0.5}]}
        self.assertEqual(
            agy_adapter.parse_usage(payload_no_selector, "gemini-4-neon", self.now), []
        )

        # Workspace informational summary without numeric window/fraction
        payload_workspace = {
            "summary": "Gemini Teams Quota: Active",
            "quotas": [{"model_group": "gemini", "window": "shared", "status": "ok"}],
        }
        self.assertEqual(
            agy_adapter.parse_usage(payload_workspace, "gemini-4-neon", self.now), []
        )

        # API key mode unsupported
        payload_api_key = {
            "auth_mode": "api_key",
            "quotas": [
                {"model_group": "gemini", "window": "5h", "remaining_fraction": 0.5}
            ],
        }
        self.assertEqual(
            agy_adapter.parse_usage(payload_api_key, "gemini-4-neon", self.now), []
        )

        # Naive ISO timestamp (no timezone) rejected
        payload_naive_ts = {
            "quotas": [
                {
                    "model_group": "gemini",
                    "window": "5h",
                    "remaining_fraction": 0.5,
                    "resets_at": "2025-12-24T09:00:00",
                }
            ]
        }
        self.assertEqual(
            agy_adapter.parse_usage(payload_naive_ts, "gemini-4-neon", self.now), []
        )

        # Bool / out-of-range fraction / NaN now rejected
        payload_bool = {
            "quotas": [
                {"model_group": "gemini", "window": "5h", "remaining_fraction": True}
            ]
        }
        self.assertEqual(
            agy_adapter.parse_usage(payload_bool, "gemini-4-neon", self.now), []
        )
        self.assertEqual(agy_adapter.parse_usage({}, "gemini-4-neon", self.now), [])
        self.assertEqual(
            agy_adapter.parse_usage(payload_bool, "gemini-4-neon", math.nan), []
        )
        self.assertEqual(
            agy_adapter.parse_usage("not-a-dict", "gemini-4-neon", self.now), []
        )  # type: ignore[arg-type]

    def test_default_model_alias_explicit_model_and_exhausted(self):
        alias = {
            "quotas": [
                {
                    "model_group": "neon",
                    "window": "5h",
                    "remaining_fraction": 0.5,
                    "resets_at": self.reset_5h_iso,
                }
            ]
        }
        windows = agy_adapter.parse_usage(alias, "gemini-4-neon-high", self.now)
        self.assertEqual([w["remaining_fraction"] for w in windows], [0.5])

        mismatch = {
            "quotas": [
                {
                    "model": "gemini-4-hydrogen",
                    "model_group": "Gemini Models",
                    "window": "5h",
                    "remaining_fraction": 0.0,
                    "resets_at": self.reset_5h_iso,
                }
            ]
        }
        self.assertEqual(
            agy_adapter.parse_usage(mismatch, "gemini-4-neon-high", self.now), []
        )

        exhausted = {
            "quotas": [
                {
                    "model_group": "gemini",
                    "window": "5h",
                    "remaining_fraction": 0.25,
                    "status": "exhausted",
                    "resets_at": self.reset_5h_iso,
                }
            ]
        }
        windows = agy_adapter.parse_usage(exhausted, "gemini-4-neon-high", self.now)
        self.assertEqual(windows[0]["status"], "exhausted")
        self.assertEqual(windows[0]["remaining_fraction"], 0.0)


class TestParseResult(unittest.TestCase):
    def test_valid_success_payloads(self):
        self.assertEqual(
            agy_adapter.parse_result({"status": "SUCCESS", "response": "Done."}),
            "Done.",
        )
        self.assertEqual(
            agy_adapter.parse_result(
                {"result": "Step completed", "error": None, "exit_code": 0}
            ),
            "Step completed",
        )

    def test_rejects_errors_non_success_and_unknown_structures(self):
        bad_payloads = (
            "not-a-dict",
            {},
            {"status": "SUCCESS"},
            {"status": "SUCCESS", "response": "   "},
            {"status": "ERROR", "response": "partial", "error": "interrupted"},
            {"status": "SUCCESS", "response": "ok", "error": "rate limit"},
            {"is_error": True, "response": "oops"},
            {"ok": False, "response": "oops"},
            {"response": "ok", "exit_code": 1},
            {"response": "ok", "exit_code": True},
            {"response": ["not", "a", "str"]},
            {"response": "a", "result": "b"},
            {"status": "UNKNOWN_STATE", "response": "ok"},
            {"text": "unrecognized top-level key"},
        )
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    agy_adapter.parse_result(payload)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
