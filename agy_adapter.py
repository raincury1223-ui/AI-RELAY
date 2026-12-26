"""Pure parsing helpers for Antigravity CLI (agy) integration in AI Relay.

Python 3.9 standard-library only. No I/O, no subprocess calls, no account reads.
Follows RFC-001 fail-closed rules: unknown or ambiguous payloads are rejected
rather than guessed.
"""

import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

ERROR_CATEGORIES = (
    "quota",
    "transient",
    "auth",
    "approval",
    "timeout",
    "unknown",
)

# --- Error classification patterns ---

_APPROVAL_PATTERNS = (
    re.compile(r"\bapproval[_\s-]?blocked\b"),
    re.compile(
        r"\b(?:requires?|needs?|awaiting|waiting\s+for)\s+(?:user\s+|human\s+|manual\s+)?(?:approval|confirmation)\b"
    ),
    re.compile(r"\bapproval\s+(?:required|needed|denied|rejected)\b"),
    re.compile(r"\buser\s+(?:approval|confirmation)\b"),
    re.compile(r"\binteractive\s+(?:approval|confirmation|prompt)\b"),
    re.compile(r"\bcannot\s+prompt\s+in\s+(?:non-interactive|headless)\b"),
    re.compile(
        r"\btool\s+(?:execution|call|permission)\s+(?:denied|blocked|requires?\s+approval)\b"
    ),
    re.compile(r"\bpermission\s+denied\s+by\s+user\b"),
    re.compile(r"\btrust\s+this\s+(?:workspace|folder|directory|project)\b"),
    re.compile(r"需要(?:人工)?(?:审批|授权|确认)|等待(?:人工|用户)?(?:审批|确认)"),
)

_AUTH_PATTERNS = (
    re.compile(r"\bauth[_\s-]?required\b"),
    re.compile(r"\bnot\s+(?:logged|signed)\s+in\b"),
    re.compile(r"\b(?:unauthenticated|not\s+authenticated)\b"),
    re.compile(r"\bauthentication\s+(?:required|failed|error|expired)\b"),
    re.compile(r"\b(?:login|sign[- ]?in)\s+(?:required|expired|failed)\b"),
    re.compile(r"\bplease\s+(?:log|sign)\s+in\b"),
    re.compile(r"\bre-?authenticate\b"),
    re.compile(r"\binvalid\s+(?:credentials?|auth\s+token|access\s+token|api\s+key)\b"),
    re.compile(r"\bapi\s+key\s+(?:not\s+valid|invalid|expired|revoked|missing)\b"),
    re.compile(
        r"\b(?:session|credential|access\s+token|refresh\s+token|oauth\s+token)\s+(?:has\s+)?(?:expired|revoked|invalid)\b"
    ),
    re.compile(r"\boauth\s+(?:error|failed|expired|required|login)\b"),
    re.compile(r"\b(?:http(?:/\d(?:\.\d)?)?\s*|status(?:\s*code)?\s*[:=]?\s*)401\b"),
    re.compile(r"\b401\s+unauthorized\b"),
    re.compile(r"\bunauthorized\b"),
    re.compile(r"登录(?:失效|过期|失败)|未登录|请重新登录|认证失败|鉴权失败"),
)

# Explicit quota / plan-window exhaustion only. Bare HTTP 429 or generic
# rate-limit messages MUST NOT match here.
_QUOTA_PATTERNS = (
    re.compile(r"\busage[_\s-]?limit[_\s-]?exceeded\b"),
    re.compile(r"\busage\s+limit\s+(?:reached|exhausted|hit)\b"),
    re.compile(
        r"\b(?:exceeded|reached|hit)\s+(?:your\s+)?(?:current\s+)?(?:usage\s+limit|quota)\b"
    ),
    re.compile(
        r"\b(?:insufficient[_\s-]?quota|quota[_\s-]?(?:exceeded|exhausted|reached|depleted)|out\s+of\s+quota)\b"
    ),
    re.compile(
        r"\b(?:5[- ]?hour|five[- ]?hour|weekly|7[- ]?day|daily|monthly|rolling)\s+(?:usage\s+|quota\s+|rate\s+)?limit\s+(?:reached|exceeded|exhausted|hit)\b"
    ),
    re.compile(
        r"\b(?:plan|model|starter|account)\s+quota\s+(?:reached|exceeded|exhausted|depleted)\b"
    ),
    re.compile(
        r"\b(?:out\s+of\s+(?:prepaid\s+)?ai\s+credits|credit\s+balance\s+(?:exhausted|depleted)|spending\s+limit\s+reached|billing\s+hard\s+limit|daily\s+budget\s+exhausted)\b"
    ),
    re.compile(
        r"\b(?:limit|quota)\s+(?:reached|exceeded|exhausted)\b.*\b(?:resets?\s+(?:at|in)|5[- ]?hour|weekly|7[- ]?day)\b"
    ),
    re.compile(
        r"(?:额度|配额)(?:已)?(?:用尽|耗尽|达到上限|超限)|(?:五|5)小时(?:额度|配额)(?:已)?(?:用尽|耗尽|超限|达到上限)"
    ),
)

_TRANSIENT_HTTP_GATEWAY_PATTERNS = (
    re.compile(
        r"\b(?:http(?:/\d(?:\.\d)?)?\s*|status(?:\s*code)?\s*[:=]?\s*|error\s*[:=]?\s*)504\b"
    ),
    re.compile(r"\bgateway\s+timeout\b"),
)

_TIMEOUT_PATTERNS = (
    re.compile(r"\btimeout[_\s-]?hung\b"),
    re.compile(r"\b(?:timed?\s*out|timeout)\b"),
    re.compile(r"\bdeadline[_\s-]?exceeded\b"),
    re.compile(r"\b(?:etimedout|esockettimedout)\b"),
    re.compile(r"(?:执行|请求|连接|等待)超时"),
)

_TRANSIENT_PATTERNS = (
    re.compile(r"^\s*429\s*$"),
    re.compile(
        r"\b(?:http(?:/\d(?:\.\d)?)?\s*|status(?:\s*code)?\s*[:=]?\s*|error\s*[:=]?\s*)429\b"
    ),
    re.compile(r"\b429\s+too\s+many\s+requests\b"),
    re.compile(r"\btoo\s+many\s+requests\b"),
    re.compile(r"\brate[_\s-]?limit(?:ed|s|\s+exceeded|\s+reached)?\b"),
    re.compile(
        r"\b(?:requests?\s+per\s+minute|tokens?\s+per\s+minute|throttl(?:ed|ing))\b"
    ),
    re.compile(
        r"\b(?:http(?:/\d(?:\.\d)?)?\s*|status(?:\s*code)?\s*[:=]?\s*|error\s*[:=]?\s*)(?:500|502|503|504|529)\b"
    ),
    re.compile(
        r"\b(?:internal\s+server\s+error|bad\s+gateway|service\s+unavailable|gateway\s+timeout|server\s+overloaded|overloaded[_\s-]?error|temporarily\s+unavailable|try\s+again\s+later)\b"
    ),
    re.compile(
        r"\b(?:econnreset|econnrefused|epipe|ehostunreach|enetunreach|enotfound)\b"
    ),
    re.compile(
        r"\b(?:connection\s+(?:reset|aborted|refused|closed\s+unexpectedly|interrupted)|broken\s+pipe|unexpected\s+eof|stream\s+interrupted|network\s+(?:error|interrupted|unreachable)|tls\s+handshake|getaddrinfo)\b"
    ),
    re.compile(r"短暂(?:服务)?故障|服务暂时不可用|连接(?:被重置|中断)"),
)

# --- Usage parsing constants ---

_DURATION_ALIASES = {
    "5h": 300,
    "5hr": 300,
    "5hrs": 300,
    "5-hour": 300,
    "5_hour": 300,
    "five-hour": 300,
    "five_hour": 300,
    "weekly": 10080,
    "week": 10080,
    "1w": 10080,
    "7d": 10080,
    "7-day": 10080,
    "7_day": 10080,
    "daily": 1440,
    "day": 1440,
    "1d": 1440,
    "24h": 1440,
}

_DURATION_RE = re.compile(
    r"^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|week|weeks)$"
)

_ISO_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|z|[+-]\d{2}:?\d{2})$"
)

_GEMINI_MODEL_ALIASES = {
    "neon",
    "carbon",
    "hydrogen",
    "gemini",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
}

_BROAD_GEMINI_GROUPS = {
    "gemini",
    "gemini-models",
    "google-gemini",
    "first-party",
    "1p",
}

_BROAD_3P_GROUPS = {
    "3p",
    "third-party",
    "thirdparty",
    "external",
}

_CONTAINER_LIST_KEYS = ("quotas", "limits", "windows", "buckets", "models")

_ERROR_STATUS_WORDS = {
    "error",
    "failed",
    "failure",
    "unsupported",
    "unavailable",
    "unknown",
    "denied",
    "interrupted",
    "cancelled",
    "canceled",
    "timeout",
}

_SUCCESS_STATUS_WORDS = {
    "success",
    "ok",
    "completed",
}


def classify_error(text: str) -> str:
    """Classify an error message into a canonical lowercase relay category.

    Returns one of: "quota", "transient", "auth", "approval", "timeout", "unknown".
    Ordinary HTTP 429 or generic rate-limit messages map to "transient", NOT "quota".
    """
    if not isinstance(text, str):
        return "unknown"
    norm = " ".join(text.lower().split())
    if not norm:
        return "unknown"

    # 1. Human approval / interactive permission gates (always pause).
    for pat in _APPROVAL_PATTERNS:
        if pat.search(norm):
            return "approval"

    # 2. Authentication / login failures (always pause).
    for pat in _AUTH_PATTERNS:
        if pat.search(norm):
            return "auth"

    # 3. Explicit quota / rolling-window / plan-limit exhaustion.
    for pat in _QUOTA_PATTERNS:
        if pat.search(norm):
            return "quota"

    # 4. Upstream 504 Gateway Timeout is treated as transient server fault.
    for pat in _TRANSIENT_HTTP_GATEWAY_PATTERNS:
        if pat.search(norm):
            return "transient"

    # 5. Execution / network / deadline timeout (pause per RFC-001).
    for pat in _TIMEOUT_PATTERNS:
        if pat.search(norm):
            return "timeout"

    # 6. Ordinary 429, temporary rate-limit bursts, 5xx, transport resets.
    for pat in _TRANSIENT_PATTERNS:
        if pat.search(norm):
            return "transient"

    return "unknown"


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _normalize_token(value: str) -> str:
    s = value.strip().lower()
    s = re.sub(r"[\s_]+", "-", s)
    return s


def _parse_timestamp(value: Any) -> Tuple[bool, Optional[float]]:
    """Parse Unix seconds or timezone-aware ISO-8601 string into Unix seconds.

    Returns (valid, timestamp_or_none). Rejects bools, NaN/Inf, negative
    numbers, and naive ISO timestamps without timezone offset.
    """
    if value is None:
        return True, None
    if _is_finite_number(value):
        if value < 0 or value >= 1e11:
            # Reject negative timestamps and likely-millisecond ambiguous ints.
            return False, None
        return True, float(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return False, None
        m = _ISO_TS_RE.match(raw)
        if not m:
            return False, None
        base, frac, tz = m.groups()
        base = base.replace("t", "T").replace(" ", "T")
        if frac is not None:
            # Python 3.9 fromisoformat only accepts 3 or 6 fractional digits.
            frac_us = (frac[:6]).ljust(6, "0")
            base = "{}.{}".format(base, frac_us)
        if tz in ("Z", "z"):
            tz = "+00:00"
        elif len(tz) == 5:
            tz = "{}:{}".format(tz[:3], tz[3:])
        try:
            dt = datetime.fromisoformat("{}{}".format(base, tz))
        except ValueError:
            return False, None
        if dt.tzinfo is None:
            return False, None
        ts = dt.astimezone(timezone.utc).timestamp()
        if ts < 0 or not math.isfinite(ts):
            return False, None
        return True, float(ts)
    return False, None


def _parse_window_minutes(entry: Dict[str, Any]) -> Optional[int]:
    """Extract a positive integer window duration in minutes, or None."""
    for key in ("window_minutes", "windowMinutes"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and val > 0 and float(val).is_integer():
                return int(val)
            return None

    for key in ("window_seconds", "windowSeconds"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and val > 0 and float(val).is_integer():
                secs = int(val)
                if secs % 60 == 0:
                    return secs // 60
            return None

    for key in ("window_hours", "windowHours"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and val > 0 and float(val).is_integer():
                return int(val) * 60
            return None

    for key in ("window", "window_name", "windowName", "period", "tier"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if not isinstance(val, str):
                return None
            tok = _normalize_token(val)
            if tok in _DURATION_ALIASES:
                return _DURATION_ALIASES[tok]
            m = _DURATION_RE.match(val.strip().lower())
            if m:
                qty = int(m.group(1))
                unit = m.group(2)
                if qty <= 0:
                    return None
                if unit.startswith("m"):
                    return qty
                if unit.startswith("h"):
                    return qty * 60
                if unit.startswith("d"):
                    return qty * 1440
                if unit.startswith("w"):
                    return qty * 10080
            return None

    return None


def _is_known_gemini_model(norm_model: str) -> bool:
    return norm_model in _GEMINI_MODEL_ALIASES or norm_model.startswith("gemini-")


def _is_known_3p_model(norm_model: str) -> bool:
    return (
        norm_model == "3p"
        or norm_model == "third-party"
        or norm_model.startswith("claude")
        or norm_model.startswith("gpt-")
        or norm_model in ("o1", "o3", "o4")
        or norm_model.startswith(("o1-", "o3-", "o4-"))
    )


def _matches_model(entry: Dict[str, Any], target_model: str) -> bool:
    """Conservatively check whether a usage entry applies to target_model."""
    norm_target = _normalize_token(target_model)

    # Explicit per-model selectors are authoritative: a mismatching model must
    # not fall through and match through a broad model_group such as
    # "Gemini Models" (that would report another model's quota as ours).
    explicit = False
    if "model" in entry and entry["model"] is not None:
        value = entry["model"]
        if not isinstance(value, str) or _normalize_token(value) != norm_target:
            return False
        explicit = True

    if "models" in entry and entry["models"] is not None:
        value = entry["models"]
        if not isinstance(value, list) or not any(
            isinstance(item, str) and _normalize_token(item) == norm_target
            for item in value
        ):
            return False
        explicit = True

    grouped = False
    for key in ("model_group", "modelGroup", "family", "group", "pool"):
        if key in entry and entry[key] is not None:
            if not isinstance(entry[key], str):
                continue
            norm_group = _normalize_token(entry[key])
            if not norm_group:
                continue
            grouped = True
            if norm_group == norm_target:
                return True
            if norm_group in _BROAD_GEMINI_GROUPS and _is_known_gemini_model(
                norm_target
            ):
                return True
            if norm_group in _BROAD_3P_GROUPS and _is_known_3p_model(norm_target):
                return True
            if norm_group == "claude" and norm_target.startswith("claude"):
                return True
            # Specific Gemini sub-bucket aliases (e.g., "neon" <-> "gemini-4-neon",
            # including tiered names such as the default "gemini-4-neon-high").
            if norm_group in ("neon", "carbon", "hydrogen") and (
                norm_target == "gemini-4-{}".format(norm_group)
                or norm_target.startswith("gemini-4-{}-".format(norm_group))
            ):
                return True
            if norm_target in (
                "neon",
                "carbon",
                "hydrogen",
            ) and norm_group == "gemini-4-{}".format(norm_target):
                return True

    # When both an explicit model and a group are present, both must agree.
    # A group selector that exists but did not match must not be bypassed.
    if grouped:
        return False
    return explicit


def _extract_remaining(
    entry: Dict[str, Any],
) -> Tuple[bool, Optional[float], Optional[int]]:
    """Extract (valid, remaining_fraction, remaining_count_only).

    Per RFC-001: if only remaining_count exists and total is unknown,
    remaining_fraction is None and remaining_count is preserved.
    """
    for key in ("remaining_fraction", "remainingFraction"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and 0.0 <= float(val) <= 1.0:
                return True, float(val), None
            return False, None, None

    for key in ("remaining_percent", "remainingPercent", "remaining_pct"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and 0.0 <= float(val) <= 100.0:
                return True, round(float(val) / 100.0, 12), None
            return False, None, None

    for key in ("used_fraction", "usedFraction"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and 0.0 <= float(val) <= 1.0:
                rem = max(0.0, min(1.0, round(1.0 - float(val), 12)))
                return True, rem, None
            return False, None, None

    for key in ("used_percent", "usedPercent", "used_pct"):
        if key in entry and entry[key] is not None:
            val = entry[key]
            if _is_finite_number(val) and 0.0 <= float(val) <= 100.0:
                rem = max(0.0, min(1.0, round(1.0 - float(val) / 100.0, 12)))
                return True, rem, None
            return False, None, None

    rem_count = None
    rem_key_present = False
    for key in (
        "remaining_count",
        "remainingCount",
        "remaining_requests",
        "remaining_uses",
        "remaining",
    ):
        if key in entry and entry[key] is not None:
            rem_key_present = True
            val = entry[key]
            if _is_finite_number(val) and val >= 0 and float(val).is_integer():
                rem_count = int(val)
            else:
                return False, None, None
            break

    total_count = None
    total_key_present = False
    for key in ("total", "total_count", "totalCount", "limit", "max", "quota_limit"):
        if key in entry and entry[key] is not None:
            total_key_present = True
            val = entry[key]
            if _is_finite_number(val) and val > 0 and float(val).is_integer():
                total_count = int(val)
            else:
                return False, None, None
            break

    if rem_key_present and total_key_present:
        if rem_count is None or total_count is None or rem_count > total_count:
            return False, None, None
        return True, round(float(rem_count) / float(total_count), 12), None

    if rem_key_present and not total_key_present and rem_count is not None:
        return True, None, rem_count

    return False, None, None


def _parse_single_window(
    entry: Dict[str, Any],
    default_fetched_at: float,
    now: float,
) -> Optional[Dict[str, Any]]:
    window_minutes = _parse_window_minutes(entry)
    if window_minutes is None:
        return None

    rem_ok, rem_frac, rem_count = _extract_remaining(entry)
    if not rem_ok:
        return None

    # Parse fetched_at (window-level overrides top-level/default).
    fetched_at = default_fetched_at
    for key in ("fetched_at", "fetchedAt", "timestamp", "as_of"):
        if key in entry and entry[key] is not None:
            ok, ts = _parse_timestamp(entry[key])
            if not ok or ts is None:
                return None
            fetched_at = ts
            break

    # Parse resets_at.
    resets_at: Optional[float] = None
    has_reset = False
    for key in (
        "resets_at",
        "resetsAt",
        "reset_at",
        "resetAt",
        "reset_time",
        "resetTime",
    ):
        if key in entry:
            has_reset = True
            ok, ts = _parse_timestamp(entry[key])
            if not ok:
                return None
            resets_at = ts
            break

    if not has_reset:
        for key in ("resets_in_seconds", "resetsInSeconds", "reset_in_seconds"):
            if key in entry and entry[key] is not None:
                val = entry[key]
                if not _is_finite_number(val) or val < 0:
                    return None
                resets_at = fetched_at + float(val)
                break

    # Determine status strictly.
    raw_status = entry.get("status", entry.get("state"))
    if raw_status is not None:
        if not isinstance(raw_status, str):
            return None
        norm_status = raw_status.strip().lower()
        if norm_status in ("unknown", "unavailable", "unsupported", "stale", "error"):
            status = "unknown"
        elif norm_status in ("exhausted", "depleted", "exceeded", "limit_reached"):
            status = "exhausted"
        elif norm_status in ("ok", "active", "available", "healthy", "normal"):
            status = "ok"
        else:
            return None
    else:
        status = "ok"

    if status != "unknown":
        if (rem_frac is not None and rem_frac == 0.0) or (
            rem_count is not None and rem_count == 0
        ):
            status = "exhausted"
    if status == "exhausted":
        # An explicit exhausted status is authoritative even if the payload
        # carries a contradictory nonzero remainder.
        rem_frac = 0.0

    # If the sample predates a reset time that has already passed, mark unknown.
    if resets_at is not None and fetched_at < resets_at <= float(now):
        status = "unknown"

    result: Dict[str, Any] = {
        "window_minutes": window_minutes,
        "remaining_fraction": rem_frac,
        "resets_at": resets_at,
        "fetched_at": fetched_at,
        "status": status,
    }
    if rem_frac is None and rem_count is not None:
        result["remaining_count"] = rem_count
    return result


def _collect_candidate_entries(data: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Extract normalized candidate window records from known container shapes."""
    found_container = False
    candidates: List[Dict[str, Any]] = []
    # Antigravity CLI 1.6.3 (Windows), observed with "usage --json".
    if "command" in data:
        cmd = data["command"]
        if (
            not isinstance(cmd, dict)
            or cmd.get("name") != "usage"
            or data.get("status") != "SUCCESS"
        ):
            return None
        body = cmd.get("data")
        if not isinstance(body, dict) or not isinstance(body.get("groups"), list):
            return None
        for group in body["groups"]:
            if not isinstance(group, dict) or group.get("name") != "Gemini Models":
                continue
            if not isinstance(group.get("buckets"), list):
                return None
            for bucket in group["buckets"]:
                if not isinstance(bucket, dict) or not str(
                    bucket.get("id", "")
                ).startswith("gemini-"):
                    return None
                candidates.append(dict(bucket, model_group=group["name"]))
        return candidates

    for key in _CONTAINER_LIST_KEYS:
        if key not in data:
            continue
        found_container = True
        items = data[key]
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                return None
            # Support one-level nested group -> windows/limits/buckets.
            nested_key = None
            for sub_key in ("windows", "limits", "buckets", "quotas"):
                if sub_key in item and isinstance(item[sub_key], list):
                    nested_key = sub_key
                    break
            if nested_key is not None:
                parent_meta = {k: v for k, v in item.items() if k != nested_key}
                for sub in item[nested_key]:
                    if not isinstance(sub, dict):
                        return None
                    merged = dict(parent_meta)
                    merged.update(sub)
                    candidates.append(merged)
            else:
                candidates.append(item)

    if found_container:
        return candidates

    # Single flat record only if it carries both a model selector and a window key.
    has_selector = any(
        k in data
        for k in (
            "model",
            "models",
            "model_group",
            "modelGroup",
            "family",
            "group",
            "pool",
        )
    )
    has_window = any(
        k in data
        for k in (
            "window_minutes",
            "windowMinutes",
            "window_seconds",
            "windowSeconds",
            "window_hours",
            "windowHours",
            "window",
            "window_name",
            "windowName",
            "period",
            "tier",
        )
    )
    if has_selector and has_window:
        return [data]

    return None


def parse_usage(data: dict, model: str, now: float) -> List[Dict[str, Any]]:
    """Parse agy usage JSON payload for a target model into RFC-001 window dicts.

    Timestamps (resets_at, fetched_at) are Unix seconds (float).
    Returns an empty list on unsupported, malformed, errored, or unmatched payloads.
    """
    if not isinstance(data, dict):
        return []
    if not isinstance(model, str) or not model.strip():
        return []
    if not _is_finite_number(now) or now < 0:
        return []

    # Reject top-level error or unsupported auth-mode envelopes.
    if data.get("error"):
        return []
    top_status = data.get("status")
    if (
        isinstance(top_status, str)
        and top_status.strip().lower() in _ERROR_STATUS_WORDS
    ):
        return []
    auth_mode = data.get("auth_mode", data.get("authMode"))
    if isinstance(auth_mode, str) and auth_mode.strip().lower() in (
        "api_key",
        "apikey",
        "api-key",
    ):
        return []

    default_fetched_at = float(now)
    for key in ("fetched_at", "fetchedAt", "timestamp", "as_of"):
        if key in data and data[key] is not None:
            ok, ts = _parse_timestamp(data[key])
            if not ok or ts is None:
                return []
            default_fetched_at = ts
            break

    candidates = _collect_candidate_entries(data)
    if candidates is None:
        return []

    windows: List[Dict[str, Any]] = []
    for entry in candidates:
        if not _matches_model(entry, model):
            continue
        parsed = _parse_single_window(entry, default_fetched_at, float(now))
        if parsed is not None:
            windows.append(parsed)

    windows.sort(key=lambda w: w["window_minutes"])
    return windows


def parse_result(data: dict) -> str:
    """Extract the success text from an `agy -p --output-format json` payload.

    Raises ValueError if the payload signals an error, non-success status,
    non-zero exit code, unknown/ambiguous structure, or empty text.
    """
    if not isinstance(data, dict):
        raise ValueError("agy result payload must be a dict")

    if data.get("is_error") is True or data.get("isError") is True:
        raise ValueError("agy result marked as error")
    if data.get("ok") is False or data.get("success") is False:
        raise ValueError("agy result marked as unsuccessful")

    if "error" in data and data["error"] is not None:
        err = data["error"]
        if err != "" and err != {} and err != []:
            raise ValueError("agy result contains error: {!r}".format(err))

    if "status" in data:
        status = data["status"]
        if (
            not isinstance(status, str)
            or status.strip().lower() not in _SUCCESS_STATUS_WORDS
        ):
            raise ValueError("agy result has non-success status: {!r}".format(status))

    for code_key in ("exit_code", "exitCode"):
        if code_key in data and data[code_key] is not None:
            code = data[code_key]
            if isinstance(code, bool) or not isinstance(code, int) or code != 0:
                raise ValueError("agy result has non-zero exit code: {!r}".format(code))

    has_response = "response" in data and data["response"] is not None
    has_result = "result" in data and data["result"] is not None

    if not has_response and not has_result:
        raise ValueError("agy result missing required response/result text field")

    if has_response and has_result:
        if data["response"] != data["result"]:
            raise ValueError("agy result has conflicting response and result fields")

    text = data["response"] if has_response else data["result"]
    if not isinstance(text, str):
        raise ValueError("agy result text field must be a string")
    if not text.strip():
        raise ValueError("agy result text is empty")

    return text
