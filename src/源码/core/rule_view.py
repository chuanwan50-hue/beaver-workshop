"""Read-only snapshot builder for adopted workshop rule configurations."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

__all__ = ["snapshot"]

# Match setup_flow.py op == "rule": reject ASCII controls except \t, \n, \r.
_FORBIDDEN_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ORIGIN_DEFAULT = "default"
_ORIGIN_USER = "user"


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _check_non_neg_int(value: Any, message: str) -> int:
    _check(type(value) is int and value >= 0, message)
    return value


def _check_text(
    value: Any,
    message: str,
    *,
    require_non_empty: bool = True,
    max_len: int | None = None,
) -> str:
    _check(isinstance(value, str), message)
    _check(_FORBIDDEN_CTRL_RE.search(value) is None, message)
    if require_non_empty:
        _check(bool(value.strip()), message)
    if max_len is not None:
        _check(len(value) <= max_len, message)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(message) from None
    return value


def _parse_groups(groups: Any) -> tuple[list[tuple[str, str, str]], set[str]]:
    _check(isinstance(groups, list), "groups 必须是列表")
    parsed: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for entry in groups:
        _check(isinstance(entry, dict), "规则分组项必须是字典")
        _check("id" in entry, "规则分组缺少 id")
        gid = _check_text(entry["id"], "规则分组 id 无效")
        _check(gid == gid.strip() and gid != "*", "规则分组 id 无效")
        _check(gid not in seen, "规则分组存在重复 id")
        _check("default" in entry, "规则分组缺少 default")
        default = _check_text(entry["default"], "规则分组 default 无效")
        _check("guard" in entry, "规则分组缺少 guard")
        guard = _check_text(
            entry["guard"], "规则分组 guard 无效", require_non_empty=False
        )
        seen.add(gid)
        parsed.append((gid, default, guard))
    return parsed, seen


def _parse_rules(raw: Any, known_ids: set[str]) -> dict[str, str]:
    _check(isinstance(raw, dict), "rules 必须是字典")
    overrides: dict[str, str] = {}
    for key, value in raw.items():
        _check(isinstance(key, str) and key in known_ids, "rules 包含未知分组")
        overrides[key] = _check_text(
            value, "规则覆盖为空或非法"
        )
    return overrides


def _parse_revisions(raw: Any, known_ids: set[str], rev: int) -> dict[str, int]:
    _check(isinstance(raw, dict), "ruleRevisions 必须是字典")
    revisions: dict[str, int] = {}
    for key, value in raw.items():
        _check(isinstance(key, str) and key in known_ids, "ruleRevisions 包含未知分组")
        group_rev = _check_non_neg_int(value, "规则分组版本必须是非负整数")
        _check(group_rev <= rev, "规则分组版本不能大于 rev")
        revisions[key] = group_rev
    return revisions


def snapshot(d: dict[str, Any], groups: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a canonical rule snapshot with SHA-256 digest from adopted state."""
    _check(isinstance(d, dict), "状态必须是字典")
    _check("rev" in d, "状态缺少 rev")
    rev = _check_non_neg_int(d["rev"], "rev 必须是非负整数")

    parsed_groups, known_ids = _parse_groups(groups)
    overrides = _parse_rules(d["rules"], known_ids) if "rules" in d else {}
    revisions = (
        _parse_revisions(d["ruleRevisions"], known_ids, rev)
        if "ruleRevisions" in d
        else {}
    )

    items = [
        {
            "id": gid,
            "text": overrides[gid] if gid in overrides else default,
            "guard": guard,
            "origin": _ORIGIN_USER if gid in overrides else _ORIGIN_DEFAULT,
            "revision": revisions.get(gid, 0),
        }
        for gid, default, guard in parsed_groups
    ]
    result: dict[str, Any] = {"rev": rev, "groups": items}
    payload = json.dumps(
        result, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    result["sha256"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return result
