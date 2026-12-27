"""Aggregate only displayable, recent values. No logins are imported."""

import json, datetime, time
from pathlib import Path
import clients


def cached(provider):
    rows = []
    try:
        data = json.loads(
            (Path.home() / ".config/magpie/quotas.json").read_text(encoding="utf8")
        )
        for entry in data.values():
            q = entry.get("quota", {})
            if q.get("provider") != provider:
                continue
            stamp = datetime.datetime.fromisoformat(
                q["readAt"].replace("Z", "+00:00")
            ).timestamp()
            if not 0 <= time.time() - stamp < 14400:
                continue
            if provider == "workbuddy":
                win = next(
                    (w for w in q["windows"] if w["name"] == "Total credits"), None
                )
                if win:
                    rows.append(
                        (stamp, max(0, win["limit"] * (1 - float(win["used"]) / 100)))
                    )
            else:
                vals = [
                    max(0, 100 - float(w["used"])) for w in q["windows"] if "used" in w
                ]
                if vals:
                    rows.append((stamp, min(vals)))
        if not rows:
            return "未知"
        clock = time.strftime("%H:%M", time.localtime(min(x[0] for x in rows)))
        if provider == "workbuddy":
            return f"喜鹊 {len(rows)} 号共 {sum(x[1] for x in rows):.0f} 积分 · {clock}"
        return f"喜鹊 {len(rows)} 号最高余 {max(x[1] for x in rows):.0f}% · {clock}"
    except OSError as exc:
        if clients.is_permission_denied(exc):
            raise clients.PermissionDeniedError(
                clients.permission_reason(exc),
                getattr(exc, "errno", None) or clients.errno.EACCES,
            ) from None
        return "未知"
    except (ValueError, TypeError, AttributeError, KeyError):
        return "未知"


def display(s, members):
    if s.get("refreshBlocked"):
        return s.get("quota", "未知")
    if s["kind"] == "codex":
        return cached("codex")
    if (
        s["kind"] == "codebuddy"
        and members
        and all(
            m["model"].removeprefix("custom-local:").startswith("workbuddy/")
            for m in members
        )
    ):
        return cached("workbuddy")
    if s.get("checked", 0) > time.time() - 14400:
        return s.get("quota", "未知")
    return "未知"


def read_agy(path):
    import agy_quota

    q = agy_quota.agy(path, raise_on_denied=True)
    pieces = [
        f"{name}余 {q[k]:.0f}%"
        for k, name in [("five", "5h"), ("week", "周")]
        if q.get(k) is not None
    ]
    amounts = [q[k] for k in ("five", "week") if q.get(k) is not None]
    if not amounts:
        return "未知", None
    remaining = min(amounts)
    label = (
        ("余量较低 · " if remaining <= 5 else "")
        + " / ".join(pieces)
        + " · "
        + time.strftime("%H:%M")
    )
    return label, remaining


def remaining(source):
    if source.get("kind") == "agy" and source.get("checked", 0) > time.time() - 14400:
        value = source.get("remaining")
        if isinstance(value, (int, float)) and 0 <= value <= 100:
            return value
    return None
