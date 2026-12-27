"""Slot-based wait budgets and bounded progress extensions for text requests.

Pure Python standard library: no I/O, no clock reads, no mutation of inputs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Any

DEFAULT_TIMEOUT: float = 20.0
MAX_TIMEOUT: float = 3600.0

SLOT_TIMEOUTS: Mapping[int, float] = MappingProxyType(
    {
        0: 180.0,  # 日常
        1: 600.0,  # 重活
        2: 90.0,   # 杂活
        3: 180.0,  # 评审
    }
)

MAX_EXTENSIONS: int = 2
EXTENSION_SECONDS: float = 60.0
TAIL_WINDOW_SECONDS: float = 30.0

SLOT_MAX_TOTAL_TIMEOUTS: Mapping[int, float] = MappingProxyType(
    {
        slot: min(MAX_TIMEOUT, base + MAX_EXTENSIONS * EXTENSION_SECONDS)
        for slot, base in SLOT_TIMEOUTS.items()
    }
)
MAX_DEFAULT_TOTAL_TIMEOUT: float = max(SLOT_MAX_TOTAL_TIMEOUTS.values())

__all__ = [
    "DEFAULT_TIMEOUT",
    "EXTENSION_SECONDS",
    "MAX_DEFAULT_TOTAL_TIMEOUT",
    "MAX_EXTENSIONS",
    "MAX_TIMEOUT",
    "SLOT_MAX_TOTAL_TIMEOUTS",
    "SLOT_TIMEOUTS",
    "TAIL_WINDOW_SECONDS",
    "WaitPolicy",
    "WaitTracker",
    "max_wait_for_slot",
    "resolve_policy",
]


def _check_positive_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive number")
    try:
        num = float(value)
    except OverflowError:
        raise ValueError(f"{name} out of range") from None
    if not math.isfinite(num) or num <= 0.0:
        raise ValueError(f"{name} must be a positive number")
    return num


def _check_non_negative_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative number")
    try:
        num = float(value)
    except OverflowError:
        raise ValueError(f"{name} out of range") from None
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{name} must be a non-negative number")
    return num


def _validate_slot(raw_slot: Any) -> int | None:
    if raw_slot is None:
        return None
    if type(raw_slot) is not int or raw_slot not in SLOT_TIMEOUTS:
        raise ValueError("route _slot must be 0, 1, 2, or 3")
    return raw_slot


@dataclass(frozen=True, slots=True)
class WaitPolicy:
    """Resolved wait budget and progress-extension rules for a single request."""

    base_timeout: float
    max_extensions: int = 0
    extension_seconds: float = 0.0
    tail_window_seconds: float = 0.0
    max_total_timeout: float | None = None
    explicit: bool = False
    slot: int | None = None

    def __post_init__(self) -> None:
        base = _check_positive_finite(self.base_timeout, "base_timeout")
        if type(self.max_extensions) is not int or self.max_extensions < 0:
            raise ValueError("max_extensions must be a non-negative integer")
        ext = _check_non_negative_finite(self.extension_seconds, "extension_seconds")
        tail = _check_non_negative_finite(self.tail_window_seconds, "tail_window_seconds")
        if type(self.explicit) is not bool:
            raise ValueError("explicit must be a bool")
        if self.slot is not None and (type(self.slot) is not int or self.slot < 0):
            raise ValueError("slot must be a non-negative integer or None")
        if self.explicit and self.max_extensions != 0:
            raise ValueError("explicit timeout must not allow extensions")
        if self.max_extensions == 0:
            if ext != 0.0 or tail != 0.0:
                raise ValueError(
                    "extension_seconds and tail_window_seconds must be 0 when max_extensions is 0"
                )
        else:
            if ext <= 0.0:
                raise ValueError("extension_seconds must be positive when max_extensions > 0")
            if tail <= 0.0 or tail >= ext or tail >= base:
                raise ValueError(
                    "tail_window_seconds must be positive and less than base_timeout and extension_seconds"
                )
        max_possible = base + self.max_extensions * ext
        raw_cap = max_possible if self.max_total_timeout is None else self.max_total_timeout
        cap = _check_positive_finite(raw_cap, "max_total_timeout")
        if cap < base or cap > max_possible:
            raise ValueError("max_total_timeout out of range")
        object.__setattr__(self, "base_timeout", base)
        object.__setattr__(self, "extension_seconds", ext)
        object.__setattr__(self, "tail_window_seconds", tail)
        object.__setattr__(self, "max_total_timeout", cap)

    def start(self, now: float) -> WaitTracker:
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            raise ValueError("now must be a finite number")
        ts = float(now)
        if not math.isfinite(ts):
            raise ValueError("now must be a finite number")
        return WaitTracker(self, ts)


class WaitTracker:
    """Tracks monotonic deadline and bounded response-byte extensions for one attempt."""

    __slots__ = (
        "policy",
        "started_at",
        "deadline",
        "hard_deadline",
        "extensions_used",
        "bytes_received",
        "last_progress_at",
        "last_extended_bytes",
    )

    def __init__(self, policy: WaitPolicy, started_at: float) -> None:
        cap = (
            policy.max_total_timeout
            if policy.max_total_timeout is not None
            else policy.base_timeout
        )
        self.policy = policy
        self.started_at = started_at
        self.deadline = started_at + policy.base_timeout
        self.hard_deadline = started_at + cap
        self.extensions_used = 0
        self.bytes_received = 0
        self.last_progress_at: float | None = None
        self.last_extended_bytes = 0

    def remaining(self, now: float) -> float:
        return self.deadline - now

    def record_progress(self, total_bytes: int, now: float) -> bool:
        """Record cumulative response body bytes received at monotonic time `now`.

        Returns True only when the deadline is extended by one bounded step.
        """
        if type(total_bytes) is not int or total_bytes < 0:
            raise ValueError("total_bytes must be a non-negative integer")
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            return False
        ts = float(now)
        if not math.isfinite(ts) or ts < self.started_at:
            return False
        if total_bytes <= self.bytes_received:
            return False
        self.bytes_received = total_bytes
        self.last_progress_at = ts

        if self.extensions_used >= self.policy.max_extensions:
            return False
        if self.deadline >= self.hard_deadline:
            return False
        if self.bytes_received <= self.last_extended_bytes:
            return False

        remaining = self.deadline - ts
        if remaining <= 0.0 or remaining > self.policy.tail_window_seconds:
            return False

        new_deadline = min(self.hard_deadline, self.deadline + self.policy.extension_seconds)
        if new_deadline <= self.deadline or new_deadline <= ts:
            return False
        self.deadline = new_deadline
        self.extensions_used += 1
        self.last_extended_bytes = self.bytes_received
        return True


def resolve_policy(
    route: Mapping[str, Any],
    *,
    default_timeout: float = DEFAULT_TIMEOUT,
    max_timeout: float = MAX_TIMEOUT,
) -> WaitPolicy:
    """Resolve wait policy from route['timeout'] and optional route['_slot']."""
    if not isinstance(route, Mapping):
        raise ValueError("route must be a mapping")
    max_t = _check_positive_finite(max_timeout, "max_timeout")

    raw_timeout = route.get("timeout")
    raw_slot = route.get("_slot")

    if raw_timeout is not None:
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raise ValueError("route timeout must be a positive number")
        try:
            timeout = float(raw_timeout)
        except OverflowError:
            raise ValueError("route timeout out of range") from None
        if not math.isfinite(timeout) or timeout <= 0.0 or timeout > max_t:
            raise ValueError("route timeout out of range")
        slot = _validate_slot(raw_slot)
        return WaitPolicy(
            base_timeout=timeout,
            max_extensions=0,
            extension_seconds=0.0,
            tail_window_seconds=0.0,
            max_total_timeout=timeout,
            explicit=True,
            slot=slot,
        )

    slot = _validate_slot(raw_slot)
    if slot is None:
        base = _check_positive_finite(default_timeout, "default_timeout")
        if base > max_t:
            raise ValueError("route timeout out of range")
        return WaitPolicy(
            base_timeout=base,
            max_extensions=0,
            extension_seconds=0.0,
            tail_window_seconds=0.0,
            max_total_timeout=base,
            explicit=False,
            slot=None,
        )

    base = _check_positive_finite(SLOT_TIMEOUTS[slot], "slot timeout")
    if base > max_t:
        raise ValueError("route timeout out of range")
    max_ext = MAX_EXTENSIONS
    if type(max_ext) is not int or max_ext < 0:
        raise ValueError("max_extensions must be a non-negative integer")
    ext_sec = _check_non_negative_finite(EXTENSION_SECONDS, "extension_seconds")
    tail_sec = _check_non_negative_finite(TAIL_WINDOW_SECONDS, "tail_window_seconds")
    max_total = min(max_t, base + max_ext * ext_sec)
    if max_ext == 0 or max_total <= base:
        max_ext = 0
        ext_sec = 0.0
        tail_sec = 0.0
        max_total = base
    return WaitPolicy(
        base_timeout=base,
        max_extensions=max_ext,
        extension_seconds=ext_sec,
        tail_window_seconds=tail_sec,
        max_total_timeout=max_total,
        explicit=False,
        slot=slot,
    )


def max_wait_for_slot(slot: int | None) -> float:
    """Return the maximum default wait seconds (base + extensions) for a slot."""
    valid = _validate_slot(slot)
    if valid is None:
        return DEFAULT_TIMEOUT
    return SLOT_MAX_TOTAL_TIMEOUTS[valid]
