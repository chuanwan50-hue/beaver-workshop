"""Offline panel team-configuration adapter for the existing core ledger."""

from __future__ import annotations

import copy
import math
import os
from pathlib import Path
import re
import sys

_CORE_DIR = Path(__file__).resolve().parent / "core"
if "legion" not in sys.modules and (_CORE_DIR / "legion.py").is_file():
    _core_str = str(_CORE_DIR)
    if _core_str not in sys.path:
        sys.path.insert(0, _core_str)

import legion  # noqa: E402

__all__ = ["ALLOWED_KINDS", "TERM_DAYS", "commit"]

ALLOWED_KINDS = frozenset(("codex", "agy", "claude", "codebuddy"))
TERM_DAYS = (0, 1, 3, 7)
_TEAM_KEYS = frozenset(
    ("kinds", "enabled", "roles", "catalog", "model", "r", "term", "review", "order")
)
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:@./+~-]{0,179}")
_NEW_MEMBER = object()


def _is_bool(value) -> bool:
    return type(value) is bool


def _is_int(value) -> bool:
    return type(value) is int


def _validate_ledger(d, require) -> dict[str, dict]:
    require(isinstance(d, dict), "账本对象 d 须为 dict")
    for key in ("members", "sources", "jobs", "tickets"):
        require(isinstance(d.get(key), list), f"账本字段 {key} 缺失或格式无效")
    for key in ("lead", "prefer", "review", "previous"):
        require(isinstance(d.get(key), str), f"账本字段 {key} 缺失或格式无效")
    days = d.get("days")
    require(_is_int(days) and days in TERM_DAYS, "账本字段 days 无效")
    until = d.get("until")
    require(
        type(until) in (int, float) and math.isfinite(until) and until >= 0,
        "账本字段 until 无效",
    )
    rev = d.get("rev")
    require(_is_int(rev) and rev >= 0, "账本字段 rev 无效")

    src_by_id: dict[str, dict] = {}
    for src in d["sources"]:
        require(
            isinstance(src, dict)
            and isinstance(src.get("id"), str)
            and isinstance(src.get("kind"), str)
            and isinstance(src.get("endpoint"), str),
            "账本来源记录格式无效",
        )
        src_by_id[src["id"]] = src

    for member in d["members"]:
        require(
            isinstance(member, dict)
            and isinstance(member.get("id"), str)
            and isinstance(member.get("source"), str)
            and member["source"] in src_by_id
            and isinstance(member.get("model"), str)
            and isinstance(member.get("roles"), list)
            and isinstance(member.get("caps"), list)
            and _is_bool(member.get("enabled")),
            "账本成员记录格式无效",
        )

    for job in d["jobs"]:
        require(
            isinstance(job, dict) and isinstance(job.get("status"), str),
            "账本工单记录格式无效",
        )
    return src_by_id


def _validate_found(found, clients, require) -> dict[str, str]:
    require(isinstance(found, dict), "found 须为 dict")
    verified: dict[str, str] = {}
    for kind, raw in found.items():
        require(isinstance(kind, str) and kind in ALLOWED_KINDS, "found 含不支持的工具类型")
        require(isinstance(raw, str), f"found[{kind}] 须为字符串")
        if raw == "":
            continue
        require(not any(ord(ch) < 32 for ch in raw), f"found[{kind}] 含控制字符")
        # Require an explicit absolute path without expanding ~ into a personal home dir.
        require(Path(raw).is_absolute(), f"found[{kind}] 须为绝对路径")
        try:
            verified[kind] = clients.executable(kind, raw)
        except OSError:
            raise ValueError(f"无法校验已安装的 {kind} 程序路径") from None
    return verified


def _validate_team(team, verified_found, roles_tuple, require):
    require(isinstance(team, dict), "team 须为 dict")
    keys = set(team.keys())
    missing = sorted(_TEAM_KEYS - keys)
    extra = sorted(keys - _TEAM_KEYS)
    require(not missing, "team 缺少字段：" + ", ".join(missing))
    require(not extra, "team 含未允许字段：" + ", ".join(extra))

    kinds = team["kinds"]
    enabled = team["enabled"]
    roles = team["roles"]
    catalog = team["catalog"]
    model = team["model"]
    for name, arr in (
        ("kinds", kinds),
        ("enabled", enabled),
        ("roles", roles),
        ("catalog", catalog),
        ("model", model),
    ):
        require(isinstance(arr, list), f"team.{name} 须为列表")

    n = len(kinds)
    require(1 <= n <= len(ALLOWED_KINDS), "team.kinds 长度须在 1 到 4 之间")
    require(
        len(enabled) == n and len(roles) == n and len(catalog) == n and len(model) == n,
        "team 各关联数组长度不一致",
    )

    seen_kinds: set[str] = set()
    want_roles: list[list[str]] = []
    daily_models: list[str | None] = []
    for i in range(n):
        kind = kinds[i]
        require(isinstance(kind, str) and kind in ALLOWED_KINDS, f"不支持的来源类型：{kind}")
        require(kind not in seen_kinds, f"team.kinds 存在重复类型：{kind}")
        seen_kinds.add(kind)

        is_on = enabled[i]
        require(_is_bool(is_on), f"team.enabled[{i}] 须为布尔值")

        role_flags = roles[i]
        require(
            isinstance(role_flags, list)
            and len(role_flags) == 3
            and all(_is_bool(flag) for flag in role_flags),
            f"team.roles[{i}] 须为 3 项布尔列表",
        )
        want_roles.append([role for flag, role in zip(role_flags, roles_tuple) if flag])

        cat = catalog[i]
        require(isinstance(cat, list), f"team.catalog[{i}] 须为列表")
        for j, raw_model in enumerate(cat):
            require(isinstance(raw_model, str), f"team.catalog[{i}][{j}] 须为字符串")
            cleaned = legion.check_text(raw_model, "模型原名", 180)
            require(
                cleaned == raw_model and _MODEL_RE.fullmatch(raw_model) is not None,
                f"模型原名不合法：{raw_model}",
            )

        slots = model[i]
        require(isinstance(slots, list) and len(slots) == 4, f"team.model[{i}] 须包含 4 项任务槽位")
        for j, pair in enumerate(slots):
            require(
                isinstance(pair, list)
                and len(pair) == 2
                and _is_int(pair[0])
                and _is_int(pair[1]),
                f"team.model[{i}][{j}] 须为 [型号下标, 档位下标]",
            )
            m_idx, t_idx = pair
            require(0 <= t_idx <= 5, f"team.model[{i}][{j}] 档位下标须在 0..5")
            if is_on:
                require(0 <= m_idx < len(cat), f"team.model[{i}][{j}] 型号下标越界")
            elif len(cat) == 0:
                require(m_idx == -1, f"未启用且目录为空时 team.model[{i}][{j}] 型号下标须为 -1")
            else:
                require(-1 <= m_idx < len(cat), f"team.model[{i}][{j}] 型号下标越界")

        if is_on:
            require(kind in verified_found, f"已启用来源 {kind} 未在扫描结果 found 中")
            daily_models.append(cat[slots[0][0]])
        else:
            daily_models.append(None)

    pick = team["r"]
    require(
        isinstance(pick, list) and len(pick) == 3 and all(_is_int(idx) for idx in pick),
        "team.r 须为 3 项整数列表",
    )
    lead_i, work_i, rev_i = pick
    require(0 <= lead_i < n, "必须指定有效的主导成员")
    require(enabled[lead_i] and roles[lead_i][0], "主导成员须已启用且勾选主导角色")

    require(work_i == -1 or 0 <= work_i < n, "执行成员下标越界")
    if work_i != -1:
        require(enabled[work_i] and roles[work_i][1], "执行成员须已启用且勾选执行角色")
        require(work_i != lead_i, "禁止同一成员同时担任主导和执行")

    review_intent = team["review"]
    require(_is_int(review_intent), "team.review 须为整数")
    require(rev_i == -1 or 0 <= rev_i < n, "评审成员下标越界")
    require(review_intent == -1 or 0 <= review_intent < n, "评审意向 review 下标越界")
    require(
        rev_i == review_intent,
        "评审岗位 r[2] 与评审意向 review 不一致（动态评审两者均须为 -1）",
    )
    if rev_i != -1:
        require(enabled[rev_i] and roles[rev_i][2], "评审成员须已启用且勾选评审角色")
        require(
            not (work_i == -1 and rev_i == lead_i),
            "单人独做时不能兼任评审，请将评审留空",
        )

    term = team["term"]
    require(_is_int(term) and 0 <= term < len(TERM_DAYS), "team.term 须在 0..3")
    want_days = TERM_DAYS[term] if work_i != -1 else 0

    order = team["order"]
    require(isinstance(order, list), "team.order 须为列表")
    seen_order: set[int] = set()
    for idx in order:
        require(_is_int(idx) and 0 <= idx < n, "team.order 含越界或无效下标")
        require(idx not in seen_order, "team.order 含重复下标")
        seen_order.add(idx)

    return kinds, enabled, want_roles, daily_models, lead_i, work_i, rev_i, want_days


def _guard_active_bindings(d, require) -> None:
    require(
        not d.get("isolatedOpenCode") and d.get("leadMode") != "opencode_isolated",
        "隔离 OpenCode 账本已绑定宿主，拒绝更改分工",
    )
    glink = d.get("globalLink")
    if isinstance(glink, dict):
        require(
            not (glink.get("on") or glink.get("enabled") or glink.get("record")),
            "存在已启用的原窗全局授权或登记，请先关闭并移除后再更改分工",
        )
    clink = d.get("chatLink")
    if isinstance(clink, dict):
        require(
            not (
                clink.get("on")
                or clink.get("block")
                or (clink.get("owner") and clink.get("allowedRev") == d["rev"])
            ),
            "存在已启用的原窗项目授权或登记，请先断开后再更改分工",
        )
    require(
        not any(legion.busy(job) for job in d["jobs"]),
        "存在进行中、取消中或待核查工单，拒绝更改分工",
    )
    flows = d.get("flows")
    if isinstance(flows, dict):
        for flow in flows.values():
            if not isinstance(flow, dict) or flow.get("withdrawn"):
                continue
            attempts = flow.get("attempts") or ()
            has_reserved = any(
                isinstance(att, dict) and att.get("state") == "reserved"
                for att in attempts
            )
            require(
                not has_reserved and (flow.get("stopped") or flow.get("delivered")),
                "存在未收尾的协同计划绑定，请先停止或撤回后再更改分工",
            )


def _result(d, changed: bool, chosen: dict[int, dict], kinds: list[str]) -> dict:
    return {
        "changed": changed,
        "rev": d["rev"],
        "lead": d["lead"],
        "prefer": d["prefer"],
        "review": d["review"],
        "days": d["days"],
        "until": d["until"],
        "members": {kinds[i]: member["id"] for i, member in chosen.items()},
        "sources": {kinds[i]: member["source"] for i, member in chosen.items()},
        "presetsApplied": False,
    }


def commit(d: dict, team: dict, found: dict) -> dict:
    """Validate and apply panel team settings to ledger dict ``d`` inside ``legion.store()``."""
    require = legion.require
    clients = legion.clients
    setup_flow = legion.setup_flow
    workshop = legion.workshop

    require(
        not os.getenv("LEGION_WORKER") and not os.getenv("LEGION_LAUNCH"),
        "受限子会话不能修改团队配置",
    )
    src_by_id = _validate_ledger(d, require)
    require(not d.get("batch"), "验证中，请稍后更改成员")
    require(not d.get("unresolved"), "存在待核查验证记录，请先处理后再更改成员")

    verified_found = _validate_found(found, clients, require)
    (
        kinds,
        enabled,
        want_roles,
        daily_models,
        lead_i,
        work_i,
        rev_i,
        want_days,
    ) = _validate_team(team, verified_found, setup_flow.ROLES, require)

    managed_kinds = set(kinds)
    chosen: dict[int, dict] = {}
    to_add: list[tuple[int, str, str, str | None, str]] = []
    needs_member_edit = False

    for i, kind in enumerate(kinds):
        if not enabled[i]:
            continue
        ep = verified_found[kind]
        daily_model = daily_models[i]
        assert daily_model is not None
        src = next(
            (s for s in d["sources"] if s["kind"] == kind and s["endpoint"] == ep),
            None,
        )
        member = None
        if src is not None:
            wanted_target = legion.target(src, daily_model)
            member = next(
                (
                    m
                    for m in d["members"]
                    if m["source"] == src["id"]
                    and legion.target(src, m["model"]) == wanted_target
                ),
                None,
            )
        if member is None:
            to_add.append((i, kind, ep, src["id"] if src is not None else None, daily_model))
            needs_member_edit = True
        else:
            require(set(want_roles[i]) <= set(member["caps"]), "该来源不支持所选角色")
            chosen[i] = member
            if not member["enabled"] or set(member["roles"]) != set(want_roles[i]):
                needs_member_edit = True

    kept_ids = {member["id"] for member in chosen.values()}
    to_disable = [
        member
        for member in d["members"]
        if member["enabled"]
        and src_by_id[member["source"]]["kind"] in managed_kinds
        and member["id"] not in kept_ids
    ]

    def _planned_id(idx: int):
        if idx == -1:
            return ""
        return chosen[idx]["id"] if idx in chosen else _NEW_MEMBER

    planned_lead = _planned_id(lead_i)
    planned_prefer = _planned_id(work_i)
    planned_review = _planned_id(rev_i)
    any_slot_changed = (
        planned_lead != d["lead"]
        or planned_prefer != d["prefer"]
        or want_days != d["days"]
        or planned_review != d["review"]
    )
    changed = bool(to_add or needs_member_edit or to_disable or any_slot_changed)
    if not changed:
        return _result(d, False, chosen, kinds)

    _guard_active_bindings(d, require)

    snapshot = copy.deepcopy(d)
    try:
        # Clear stale setup-wizard draft/scan once adopting a new team configuration.
        d.pop("draft", None)
        d.pop("scan", None)

        for i, kind, ep, src_id, daily_model in to_add:
            payload = {"kind": kind, "endpoint": ep, "model": daily_model}
            if src_id is not None:
                payload["source"] = src_id
            chosen[i] = legion.add(d, payload)

        # Phase 1: enable and add newly requested roles before swapping active slots.
        for i, member in chosen.items():
            target_roles = want_roles[i]
            require(set(target_roles) <= set(member["caps"]), "该来源不支持所选角色")
            if not member["enabled"]:
                member["enabled"] = True
            added_roles = [role for role in target_roles if role not in member["roles"]]
            if added_roles:
                member["roles"] = list(dict.fromkeys(member["roles"] + added_roles))

        new_lead = chosen[lead_i]["id"]
        new_prefer = chosen[work_i]["id"] if work_i != -1 else ""
        new_review = chosen[rev_i]["id"] if rev_i != -1 else ""

        if new_lead != d["lead"]:
            legion.select(d, {"role": "lead", "id": new_lead})
        if new_prefer != d["prefer"] or want_days != d["days"]:
            legion.select(d, {"role": "prefer", "id": new_prefer, "days": want_days})
        if new_review != d["review"]:
            legion.select(d, {"role": "review", "id": new_review})

        if any_slot_changed:
            d.pop("selectionMeta", None)
            d["locks"] = [bool(new_lead), bool(new_prefer), bool(new_review)]
            if d.get("lockedRoles"):
                smart = d.setdefault("smartRoles", {})
                smart["lead"] = not bool(new_lead)
                smart["prefer"] = not bool(new_prefer)
                smart["review"] = not bool(new_review)

        # Phase 2: remove dropped roles after slot reassignment, checking rework/slot guards.
        for i, member in chosen.items():
            target_roles = want_roles[i]
            if set(member["roles"]) != set(target_roles):
                workshop.protect_member(
                    d, member, {"op": "edit", "id": member["id"], "roles": target_roles}
                )
                member["roles"] = list(target_roles)

        for member in to_disable:
            workshop.protect_member(
                d, member, {"op": "edit", "id": member["id"], "enabled": False}
            )
            member["enabled"] = False

        setup_flow.invalidate(d)
        legion.expire(d)
    except Exception:
        d.clear()
        d.update(snapshot)
        raise

    return _result(d, True, chosen, kinds)
