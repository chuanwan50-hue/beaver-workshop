"""Read-only quota gauges for Antigravity CLI."""

from __future__ import annotations

from datetime import datetime, timezone
import contextlib
import errno
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import clients as _clients
except ImportError:  # pragma: no cover
    _clients = None

__all__ = ["agy"]

_ISO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$",
    re.IGNORECASE,
)
_GROKR_RE = re.compile(r"(?<![a-z0-9])grokr(?![a-z0-9])")
_NON_USD_RE = re.compile(r"[¥￥€£]|\b(?:cny|rmb|eur|gbp|jpy)\b", re.IGNORECASE)
_USD_NUM_RE = re.compile(
    r"^\s*(?:(?P<sign1>-)\s*(?:us\$|usd\s*|\$\s*)|(?:us\$|usd\s*|\$\s*)?(?P<sign2>-)?)\s*"
    r"(?P<num>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?:usd)?\s*$",
    re.IGNORECASE,
)
_PCT_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*%")
_FIVE_H_RE = re.compile(
    r"(?<![a-z0-9])(?:5\s*-?\s*(?:hours?|hrs?|h)|five[\s_-]*hours?)(?![a-z0-9])",
    re.IGNORECASE,
)
_WEEK_RE = re.compile(
    r"(?<![a-z0-9])(?:7\s*-?\s*(?:days?|d)|1\s*-?\s*(?:week|w)|weekly|week|seven[\s_-]*days?)(?![a-z0-9])",
    re.IGNORECASE,
)
_REL_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(d|days?|h|hrs?|hours?|m|mins?|minutes?|s|secs?|seconds?)\b",
    re.IGNORECASE,
)
_ISO_INLINE_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
    re.IGNORECASE,
)

_FIVE_H_NS = 5 * 3600 * 1_000_000_000
_WEEK_NS = 7 * 86400 * 1_000_000_000
_FIVE_H_SECS = 5 * 3600
_WEEK_SECS = 7 * 86400
_AGY_TIMEOUT_SECS = 35


def _to_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def _clamp_pct(value: float) -> float:
    return max(0.0, min(100.0, value))


def _parse_ts(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num) or num <= 0:
            return None
        if num > 1e12:
            num /= 1000.0
        return int(num)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    match = _ISO_RE.match(text)
    if not match:
        return None
    date_part, time_part, frac_part, tz_part = match.groups()
    if frac_part:
        frac_norm = "." + frac_part[:6].ljust(6, "0")
    else:
        frac_norm = ""
    if not tz_part or tz_part.upper() == "Z":
        tz_norm = "+00:00"
    elif ":" not in tz_part:
        tz_norm = f"{tz_part[:3]}:{tz_part[3:]}"
    else:
        tz_norm = tz_part
    try:
        dt = datetime.fromisoformat(f"{date_part}T{time_part}{frac_norm}{tz_norm}")
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = int(dt.timestamp())
    return ts if ts > 0 else None


def _pick_tightest(
    candidates: List[Tuple[float, Optional[int]]],
) -> Tuple[Optional[float], Optional[int]]:
    if not candidates:
        return None, None

    def sort_key(item: Tuple[float, Optional[int]]) -> Tuple[float, int, float]:
        left, reset = item
        if left <= 0.0:
            # Exhausted: the window that resets later keeps the quota blocked longer.
            return (left, 0 if reset is not None else 1, -(reset or 0))
        return (left, 0 if reset is not None else 1, float(reset or 0))

    best_left, best_reset = min(candidates, key=sort_key)
    return best_left, best_reset


def _parse_relative_reset(text: str, now_ts: int) -> Optional[int]:
    matches = _REL_UNIT_RE.findall(text)
    if not matches:
        return None
    total_secs = 0.0
    for amount_str, unit in matches:
        amount = float(amount_str)
        u = unit.lower()
        if u.startswith("d"):
            total_secs += amount * 86400.0
        elif u.startswith("h"):
            total_secs += amount * 3600.0
        elif u.startswith("m"):
            total_secs += amount * 60.0
        elif u.startswith("s"):
            total_secs += amount
    return int(now_ts + total_secs) if total_secs >= 0 else None


def _parse_agy_reset(obj: Dict[str, Any], now_ts: int) -> Optional[int]:
    for key in (
        "resetsAt",
        "resets_at",
        "resetAt",
        "reset_at",
        "resetTime",
        "reset_time",
        "reset",
        "nextReset",
        "next_reset",
        "refreshAt",
        "refresh_at",
    ):
        val = obj.get(key)
        ts = _parse_ts(val)
        if ts is not None:
            return ts
        if isinstance(val, str):
            rel = _parse_relative_reset(val, now_ts)
            if rel is not None:
                return rel
    for key in (
        "resetSecs",
        "reset_secs",
        "resetInSeconds",
        "reset_in_seconds",
        "resetsInSeconds",
        "resets_in_seconds",
    ):
        secs = _to_float(obj.get(key))
        if secs is not None and secs >= 0:
            return int(now_ts + secs)
    return None


def _parse_pct_field(value: Any, *, is_fraction: bool = False) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        m = _PCT_RE.search(value)
        if m:
            return _clamp_pct(float(m.group(1)))
    num = _to_float(value)
    if num is None:
        return None
    if is_fraction:
        return _clamp_pct(num * 100.0)
    return _clamp_pct(num)


def _extract_agy_remaining(obj: Dict[str, Any]) -> Optional[float]:
    for key in (
        "remainingPercent",
        "remaining_percent",
        "remainingPct",
        "remaining_pct",
        "percentRemaining",
        "percent_remaining",
        "percentLeft",
        "percent_left",
        "leftPercent",
        "left_percent",
        "left",
        "remaining",
    ):
        if key in obj:
            val = _parse_pct_field(obj.get(key), is_fraction=False)
            if val is not None:
                return val
    for key in (
        "remainingFraction",
        "remaining_fraction",
        "leftFraction",
        "left_fraction",
        "fraction",
        "ratio",
    ):
        if key in obj:
            val = _parse_pct_field(obj.get(key), is_fraction=True)
            if val is not None:
                return val
    for key in (
        "usedPercent",
        "used_percent",
        "usedPct",
        "used_pct",
        "usagePercent",
        "usage_percent",
        "used",
    ):
        if key in obj:
            val = _parse_pct_field(obj.get(key), is_fraction=False)
            if val is not None:
                return _clamp_pct(100.0 - val)
    for key in ("usedFraction", "used_fraction"):
        if key in obj:
            val = _parse_pct_field(obj.get(key), is_fraction=True)
            if val is not None:
                return _clamp_pct(100.0 - val)
    return None


def _classify_window_kind(obj: Dict[str, Any], hint: str = "") -> Optional[str]:
    parts: List[str] = [hint]
    for key in (
        "window",
        "limit",
        "name",
        "label",
        "period",
        "type",
        "id",
        "kind",
        "bucket",
        "interval",
        "duration",
    ):
        val = obj.get(key)
        if isinstance(val, str):
            parts.append(val)
    combined = " ".join(parts)
    if _FIVE_H_RE.search(combined):
        return "five"
    if _WEEK_RE.search(combined):
        return "week"

    span = _to_float(obj.get("span"))
    if span is not None:
        if abs(span - _FIVE_H_NS) < 60_000_000_000 or abs(span - _FIVE_H_SECS) < 60:
            return "five"
        if abs(span - _WEEK_NS) < 3600_000_000_000 or abs(span - _WEEK_SECS) < 3600:
            return "week"
    secs = _to_float(obj.get("durationSeconds"))
    if secs is None:
        secs = _to_float(obj.get("duration_seconds"))
    if secs is None:
        secs = _to_float(obj.get("windowSeconds"))
    if secs is None:
        secs = _to_float(obj.get("window_seconds"))
    if secs is not None:
        if abs(secs - _FIVE_H_SECS) < 60:
            return "five"
        if abs(secs - _WEEK_SECS) < 3600:
            return "week"
    return None


def _group_match_rank(obj: Dict[str, Any], key_hint: str = "") -> int:
    """Return 2 for exact 'Gemini Models', 1 for 'Gemini', 0 otherwise."""
    best = 0
    fields = [key_hint]
    for k in (
        "modelGroup",
        "model_group",
        "group",
        "pool",
        "name",
        "label",
        "title",
        "category",
        "family",
        "id",
        "description",
    ):
        val = obj.get(k)
        if isinstance(val, str):
            fields.append(val)
    for text in fields:
        norm = " ".join(text.strip().lower().split())
        if not norm:
            continue
        if "claude" in norm or "gpt" in norm:
            continue
        if norm in ("gemini models", "gemini model") or "gemini models" in norm:
            return 2
        if norm == "gemini":
            best = max(best, 1)
    return best


def _collect_windows_from_group(
    group_obj: Dict[str, Any],
    now_ts: int,
    five_cands: List[Tuple[float, Optional[int]]],
    week_cands: List[Tuple[float, Optional[int]]],
) -> None:
    # Direct named sub-objects (e.g., five_hour / weekly)
    for key, val in group_obj.items():
        if not isinstance(val, dict):
            continue
        kind = _classify_window_kind(val, hint=key)
        if kind is None:
            continue
        rem = _extract_agy_remaining(val)
        if rem is None:
            continue
        reset_ts = _parse_agy_reset(val, now_ts)
        if kind == "five":
            five_cands.append((rem, reset_ts))
        else:
            week_cands.append((rem, reset_ts))

    # Flat shorthand keys on the group object itself
    for key_prefix, kind in (
        ("five", "five"),
        ("five_hour", "five"),
        ("fiveHour", "five"),
        ("5h", "five"),
        ("week", "week"),
        ("weekly", "week"),
        ("7d", "week"),
    ):
        rem = _parse_pct_field(group_obj.get(key_prefix), is_fraction=False)
        if rem is None:
            rem = _parse_pct_field(
                group_obj.get(f"{key_prefix}_remaining"), is_fraction=False
            )
        if rem is None:
            rem = _parse_pct_field(
                group_obj.get(f"{key_prefix}Remaining"), is_fraction=False
            )
        if rem is None:
            rem = _parse_pct_field(
                group_obj.get(f"{key_prefix}_remaining_fraction"), is_fraction=True
            )
        if rem is None:
            rem = _parse_pct_field(
                group_obj.get(f"{key_prefix}RemainingFraction"), is_fraction=True
            )
        if rem is not None:
            reset_ts = None
            for rk in (
                f"{key_prefix}_reset",
                f"{key_prefix}Reset",
                f"{key_prefix}_resets_at",
                f"{key_prefix}ResetsAt",
                f"{key_prefix}_reset_at",
                f"{key_prefix}ResetAt",
                f"{key_prefix}_reset_time",
                f"{key_prefix}ResetTime",
            ):
                ts = _parse_ts(group_obj.get(rk))
                if ts is not None:
                    reset_ts = ts
                    break
            if kind == "five":
                five_cands.append((rem, reset_ts))
            else:
                week_cands.append((rem, reset_ts))

    # List of window/limit/bucket objects inside the group
    for list_key in (
        "windows",
        "limits",
        "quotas",
        "buckets",
        "periods",
        "items",
        "entries",
        "rows",
    ):
        items = group_obj.get(list_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = _classify_window_kind(item)
            if kind is None:
                continue
            rem = _extract_agy_remaining(item)
            if rem is None:
                continue
            reset_ts = _parse_agy_reset(item, now_ts)
            if kind == "five":
                five_cands.append((rem, reset_ts))
            else:
                week_cands.append((rem, reset_ts))


def _iter_containers(payload: Any) -> Iterable[Tuple[Any, str]]:
    stack: List[Tuple[Any, str]] = [(payload, "")]
    visited = 0
    while stack and visited < 512:
        node, key_hint = stack.pop()
        visited += 1
        yield node, key_hint
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, (dict, list)):
                    stack.append((v, str(k)))
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    stack.append((item, key_hint))


def _extract_agy_from_structured(
    payload: Any, now_ts: int
) -> Tuple[Optional[float], Optional[int], Optional[float], Optional[int]]:
    ranked: Dict[
        int, Tuple[List[Tuple[float, Optional[int]]], List[Tuple[float, Optional[int]]]]
    ] = {
        2: ([], []),
        1: ([], []),
    }

    for node, key_hint in _iter_containers(payload):
        if not isinstance(node, dict):
            continue
        rank = _group_match_rank(node, key_hint=key_hint)
        if rank == 0:
            continue
        five_cands, week_cands = ranked[rank]
        # Case 1: flat row representing a single quota limit for this group
        row_kind = _classify_window_kind(node)
        row_rem = _extract_agy_remaining(node)
        if row_kind is not None and row_rem is not None:
            reset_ts = _parse_agy_reset(node, now_ts)
            if row_kind == "five":
                five_cands.append((row_rem, reset_ts))
            else:
                week_cands.append((row_rem, reset_ts))
        # Case 2: group object containing nested windows/sub-objects
        _collect_windows_from_group(node, now_ts, five_cands, week_cands)

    for rank in (2, 1):
        five_cands, week_cands = ranked[rank]
        if five_cands or week_cands:
            five, five_reset = _pick_tightest(five_cands)
            week, week_reset = _pick_tightest(week_cands)
            return five, five_reset, week, week_reset
    return None, None, None, None


def _extract_agy_from_text(
    text: str, now_ts: int
) -> Tuple[Optional[float], Optional[int], Optional[float], Optional[int]]:
    lines = text.splitlines()
    five_cands: List[Tuple[float, Optional[int]]] = []
    week_cands: List[Tuple[float, Optional[int]]] = []
    in_gemini = False

    for line in lines:
        lower = line.lower()
        has_gemini = "gemini models" in lower or (
            re.search(r"\bgemini\b", lower) is not None
            and "claude" not in lower
            and "gpt" not in lower
        )
        has_other = ("claude" in lower or "gpt" in lower) and "gemini" not in lower
        if has_gemini:
            in_gemini = True
        elif has_other:
            in_gemini = False
            continue
        elif not line.strip():
            in_gemini = False
            continue

        if not in_gemini:
            continue

        kind = None
        if _FIVE_H_RE.search(line):
            kind = "five"
        elif _WEEK_RE.search(line):
            kind = "week"
        if kind is None:
            continue

        pct_match = _PCT_RE.search(line)
        if not pct_match:
            continue
        pct = _clamp_pct(float(pct_match.group(1)))
        if "used" in lower and "left" not in lower and "remaining" not in lower:
            pct = _clamp_pct(100.0 - pct)

        reset_ts: Optional[int] = None
        after_pct = line[pct_match.end() :]
        iso_match = _ISO_INLINE_RE.search(after_pct) or _ISO_INLINE_RE.search(line)
        if iso_match:
            reset_ts = _parse_ts(iso_match.group(0))
        else:
            reset_ts = _parse_relative_reset(after_pct, now_ts)

        if kind == "five":
            five_cands.append((pct, reset_ts))
        else:
            week_cands.append((pct, reset_ts))

    five, five_reset = _pick_tightest(five_cands)
    week, week_reset = _pick_tightest(week_cands)
    return five, five_reset, week, week_reset


def _parse_json_output(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Fallback for stream-json / NDJSON: prefer the terminal result event or last JSON object.
    parsed_lines: List[Any] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith(("{", "[")):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(obj, dict)
            and obj.get("event") == "result"
            and isinstance(obj.get("result"), dict)
        ):
            return obj["result"]
        parsed_lines.append(obj)
    return parsed_lines[-1] if parsed_lines else None


@contextlib.contextmanager
def _safe_cwd():
    if _clients is not None:
        with _clients.safe_cwd() as td:
            yield td
        return
    with tempfile.TemporaryDirectory(prefix="probe-") as td:
        yield td


def _raise_if_output_denied(returncode: int, stdout: str, stderr: str) -> None:
    if _clients is not None:
        reason = _clients.detect_output_permission_denial(returncode, stdout, stderr)
        if reason:
            raise _clients.PermissionDeniedError(reason, errno.EACCES)
        return
    combined = f"{stderr}\n{stdout}"
    if re.search(r"\b(?:EPERM|EACCES)\b|operation\s+not\s+permitted", combined, re.I):
        raise PermissionError(errno.EACCES, "底层权限被系统拒绝")


def agy(exe, *, raise_on_denied: bool = False) -> dict:
    """Query Antigravity CLI quota JSON for Gemini Models (read-only, 35s timeout)."""

    if not exe:
        return {}

    env = _clients.environment() if _clients is not None else os.environ.copy()
    try:
        with _safe_cwd() as td:
            proc = subprocess.run(
                [exe, "usage", "--json"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                cwd=td,
                env=env,
                timeout=_AGY_TIMEOUT_SECS,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        if raise_on_denied:
            if _clients is not None and _clients.is_permission_denied(exc):
                raise _clients.PermissionDeniedError(
                    _clients.permission_reason(exc),
                    getattr(exc, "errno", None) or errno.EACCES,
                ) from None
            if _clients is None and isinstance(exc, PermissionError):
                raise
        return {}

    if proc.returncode != 0 or not proc.stdout:
        if raise_on_denied:
            _raise_if_output_denied(proc.returncode, proc.stdout or "", proc.stderr or "")
        return {}

    now_ts = int(time.time())
    payload = _parse_json_output(proc.stdout)
    if payload is None:
        if raise_on_denied:
            _raise_if_output_denied(proc.returncode, proc.stdout, proc.stderr or "")
        return {}

    # Reject explicit non-success headless envelope.
    if isinstance(payload, dict):
        status = payload.get("status")
        if isinstance(status, str) and status.strip().upper() not in (
            "",
            "SUCCESS",
            "OK",
        ):
            if raise_on_denied:
                _raise_if_output_denied(proc.returncode, proc.stdout, proc.stderr or "")
            return {}

    five, five_reset, week, week_reset = _extract_agy_from_structured(payload, now_ts)

    # Handle headless envelope where payload["response"] carries JSON string or quota text table.
    if five is None and week is None and isinstance(payload, dict):
        response = payload.get("response")
        if isinstance(response, str) and response.strip():
            nested = _parse_json_output(response)
            if nested is not None:
                five, five_reset, week, week_reset = _extract_agy_from_structured(
                    nested, now_ts
                )
            if five is None and week is None:
                five, five_reset, week, week_reset = _extract_agy_from_text(
                    response, now_ts
                )

    if five is None and week is None:
        if raise_on_denied:
            _raise_if_output_denied(proc.returncode, proc.stdout, proc.stderr or "")
        return {}

    return {
        "at": now_ts,
        "five": five,
        "week": week,
        "five_reset": five_reset,
        "week_reset": week_reset,
    }
