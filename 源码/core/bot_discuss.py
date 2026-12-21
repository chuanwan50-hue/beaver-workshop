"""Isolated Bot-mode discussion reservation, room-scoped read, and pre-send/receipt validation.

Executes strictly inside an outer `L.store(with_db=True)` transaction without
making network requests, calling `bot_roster` directly, touching `beaver_turn`,
or mutating unrelated workshop settings.
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import L, check  # noqa: E402
import beaver_live  # noqa: E402
from beaver_wire import _parse_url, credential_for  # noqa: E402
import bot_session  # noqa: E402
import native_hosts as NH  # noqa: E402

MODE_ON_DEMAND = bot_session.MODE_ON_DEMAND
MODE_NAMED = bot_session.MODE_NAMED
MODE_ALL = bot_session.MODE_ALL

_OBSERVED_TTL_SEC = 14_400.0
_MAX_ID_CHARS = 180
_MAX_JOB_ID_CHARS = 128
_MAX_PROMPT_CHARS = 64_000
_EFFORT_RE = re.compile(r"\A[A-Za-z0-9_-]{1,32}\Z", re.ASCII)
_SAFE_SID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)

_CONTEXT_FIELDS: tuple[str, ...] = (
    "host",
    "grant",
    "sid",
    "project",
    "model",
    "turn",
    "cid",
    "instance",
)
_ALLOWED_X_KEYS: frozenset[str] = frozenset(_CONTEXT_FIELDS) | {"text", "guide", "args", "rev"}
_FORBIDDEN_ARGS_KEYS: frozenset[str] = frozenset(_CONTEXT_FIELDS) | {
    "text",
    "owner",
    "room",
    "key",
    "label",
}

_NARROW_TEXT_RE = re.compile(
    r"独做|自己做|不派|别派|不要派|不调用|别发|不要发|停下|禁止外发|仅讨论|只讨论|仅预览|只预览"
)
_SOLO_ASSIGN_RE = re.compile(r"主导独自完成|主导独做|不调用执行成员|禁止派活|禁止外发")

_QUOTE_PHRASE = "允许转交原答"
_QUOTE_NEG_BEFORE_RE = re.compile(
    r"(?:不|未|没|非|无|别|勿|禁|拒|撤|取消|暂停|否)[^，。；！？,.;!?\n]{0,6}允许转交原答"
)
_QUOTE_QUESTION_RE = re.compile(r"允许转交原答[ \t\u3000]*(?:吗|呢|[?？])")
_TRANSFER_BAN_RE = re.compile(
    r"(?:不|未|没|无|别|勿|禁|拒|撤|取消|暂停)[^，。；！？,.;!?\n]{0,4}(?:转交|转发|补答|引用原答)"
)

__all__ = [
    "ensure_tables",
    "reserve",
    "valid",
]


def _has_ctl(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _enc(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha(value: Any) -> str:
    raw = (
        value.encode("utf-8")
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
            "utf-8"
        )
    )
    return hashlib.sha256(raw).hexdigest()


def _room_owner(room: str) -> str:
    return beaver_live.token(["bot_room", room])


def _group_id(room: str, chat_owner: str, turn: str) -> str:
    return beaver_live.token(["bot_group", room, chat_owner, turn])


def _check_store_args(d: Any, db: Any) -> None:
    check(isinstance(d, dict), "工坊状态无效")
    check(db is not None and hasattr(db, "execute"), "数据库连接无效")


def _check_str(value: Any, label: str, *, max_len: int = _MAX_ID_CHARS) -> str:
    check(type(value) is str and 0 < len(value) <= max_len and not _has_ctl(value), f"{label}无效")
    return value


def _has_table(db: Any, name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (name,),
    ).fetchone()
    return row is not None


def ensure_tables(db: Any) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS beaver (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_discuss_groups (
            group_id TEXT PRIMARY KEY,
            room TEXT NOT NULL,
            chat_owner TEXT NOT NULL,
            turn TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            mode INTEGER NOT NULL,
            solo INTEGER NOT NULL CHECK (solo IN (0, 1)),
            material_sha TEXT NOT NULL,
            first_jobs_json TEXT NOT NULL,
            followup_job TEXT NOT NULL,
            followup_source_job TEXT NOT NULL,
            followup_member TEXT NOT NULL,
            followup_chat_owner TEXT NOT NULL,
            followup_turn TEXT NOT NULL,
            followup_material_sha TEXT NOT NULL,
            at REAL NOT NULL
        )"""
    )


def _validate_x_base(x: Any, *, require_text: bool, require_rev: bool) -> dict[str, str]:
    check(isinstance(x, dict), "原聊天凭据无效")
    for k in x:
        check(type(k) is str and k in _ALLOWED_X_KEYS, "不接受未核实的身份或扩展字段")

    if "guide" in x and x["guide"] is not None:
        check(x["guide"] is False, "不支持 guide 模式")

    if require_rev or ("rev" in x and x["rev"] is not None):
        check(type(x.get("rev")) is int and x["rev"] >= 0, "rev 须为非负整数")

    host = _check_str(x.get("host"), "宿主标识", max_len=32)
    check(host in NH.CHAT_LEADS, "该宿主尚未接入 Bot 讨论")
    grant_id = _check_str(x.get("grant"), "授权标识")
    sid = _check_str(x.get("sid"), "会话标识", max_len=128)
    check(_SAFE_SID_RE.fullmatch(sid) is not None and ".." not in sid, "会话标识格式无效")
    project = _check_str(x.get("project"), "项目路径", max_len=4096)
    model = _check_str(x.get("model"), "主导型号")
    turn = _check_str(x.get("turn"), "回合标识")
    cid = _check_str(x.get("cid"), "调用标识")
    instance = _check_str(x.get("instance"), "实例标识")

    if require_text or ("text" in x and x["text"] is not None):
        txt = x.get("text")
        check(
            type(txt) is str and (not require_text or len(txt) > 0) and len(txt) <= _MAX_PROMPT_CHARS and "\x00" not in txt,
            "无原聊天凭据",
        )

    if "args" in x and x["args"] is not None:
        raw_args = x["args"]
        check(isinstance(raw_args, dict), "工具参数格式无效")
        for ak in raw_args:
            check(type(ak) is str and ak not in _FORBIDDEN_ARGS_KEYS, "不能接受模型自报身份")

    return {
        "host": host,
        "grant": grant_id,
        "sid": sid,
        "project": project,
        "model": model,
        "turn": turn,
        "cid": cid,
        "instance": instance,
    }


def _validate_action_args(raw_args: Any) -> dict[str, Any]:
    check(isinstance(raw_args, dict), "缺少工具参数")
    for ak in raw_args:
        check(type(ak) is str and ak not in _FORBIDDEN_ARGS_KEYS, "不能接受模型自报身份")
    action = raw_args.get("action")
    check(type(action) is str and action in ("bot_discuss", "bot_read"), "动作未知")
    keys = set(raw_args) - {"action"}

    if action == "bot_read":
        check(keys == {"job"}, "bot_read 参数不符")
        return {
            "action": "bot_read",
            "job": _check_str(raw_args["job"], "job", max_len=_MAX_JOB_ID_CHARS),
        }

    check({"lines"} <= keys <= {"lines", "members", "job", "digest"}, "bot_discuss 参数不符")
    check(("job" in raw_args) == ("digest" in raw_args), "补答须成对提供 job 与 digest")

    lines = raw_args["lines"]
    check(
        type(lines) is list and bool(lines) and all(type(n) is int and n >= 1 for n in lines),
        "行号列表无效",
    )
    out: dict[str, Any] = {"action": "bot_discuss", "lines": list(lines)}

    if "members" in raw_args:
        raw_members = raw_args["members"]
        check(type(raw_members) is list, "members 须为成员标识列表")
        cleaned_members: list[str] = []
        seen: set[str] = set()
        for item in raw_members:
            mid = _check_str(item, "成员标识")
            check(mid.strip() == mid, "成员标识格式无效")
            check(mid not in seen, "members 含重复成员标识")
            seen.add(mid)
            cleaned_members.append(mid)
        out["members"] = cleaned_members

    if "job" in raw_args:
        out["job"] = _check_str(raw_args["job"], "job", max_len=_MAX_JOB_ID_CHARS)
        out["digest"] = _check_str(raw_args["digest"], "digest", max_len=_MAX_JOB_ID_CHARS)

    return out


def _extract_current_room(cur: Any, expected_owner: str) -> dict[str, Any]:
    check(isinstance(cur, dict), "当前聊天未开启有效的 Bot 模式")
    room = _check_str(cur.get("room"), "房间标识")
    if "owner" in cur and cur["owner"] is not None:
        check(cur.get("owner") == expected_owner, "会话所有权不匹配")
    epoch = cur.get("epoch")
    check(type(epoch) is int and epoch >= 1, "房间轮次状态异常")
    mode = cur.get("mode")
    check(type(mode) is int and mode in (MODE_ON_DEMAND, MODE_NAMED, MODE_ALL), "协作模式异常")
    target = cur.get("target")
    check(type(target) is str and not _has_ctl(target), "点名目标状态异常")

    selected = cur.get("selected")
    routes = cur.get("routes")
    check(
        type(selected) is list
        and bool(selected)
        and type(routes) is list
        and len(routes) == len(selected),
        "已选成员与路由不匹配",
    )
    route_by_id: dict[str, dict[str, Any]] = {}
    for mid, rt in zip(selected, routes, strict=True):
        _check_str(mid, "已选成员标识")
        check(mid not in route_by_id, "已选成员标识重复")
        check(isinstance(rt, dict) and bool(rt), "成员路由无效")
        route_by_id[mid] = copy.deepcopy(rt)

    if mode == MODE_NAMED:
        check(bool(target) and target in route_by_id, "点名成员无效")
    else:
        check(target == "", "非点名模式目标异常")

    return {
        "room": room,
        "epoch": epoch,
        "mode": mode,
        "target": target,
        "selected": list(selected),
        "route_by_id": route_by_id,
    }


def _canon_url_parts(raw_url: Any) -> tuple[tuple[str, str, int], str]:
    scheme, host, port, path = _parse_url(raw_url)
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None:
        check(not addr.is_unspecified, "接口地址不能为未指定 IP")
        if isinstance(addr, ipaddress.IPv6Address):
            host = addr.compressed
    return (scheme, host, port), path


def _match_pool_connection(
    raw_route: dict[str, Any],
    origin: tuple[str, str, int],
    pool: dict[str, dict[str, Any]],
) -> tuple[str | None, dict[str, Any] | None]:
    r_kind = raw_route.get("kind")
    if type(r_kind) is str and r_kind in pool:
        return r_kind, pool[r_kind]

    r_source = raw_route.get("source")
    if type(r_source) is str and r_source.strip():
        src = r_source.strip()
        for k, c in pool.items():
            if c.get("source") == src:
                return k, c

    for k, c in pool.items():
        c_url = c.get("url")
        if type(c_url) is str and c_url:
            try:
                c_origin, _ = _canon_url_parts(c_url)
                if c_origin == origin:
                    return k, c
            except ValueError:
                continue
    return None, None


def _normalize_route(
    raw_route: dict[str, Any],
    mid: str,
    pool: dict[str, dict[str, Any]],
    *,
    check_cred: bool = True,
) -> dict[str, Any]:
    check(isinstance(raw_route, dict) and bool(raw_route), "成员路由无效")
    route = copy.deepcopy(raw_route)
    origin, path = _canon_url_parts(route.get("url"))
    matched_kind, conn = _match_pool_connection(route, origin, pool)

    raw_src = route.get("source")
    if type(raw_src) is str and raw_src.strip():
        source = raw_src.strip()
    elif conn is not None and type(conn.get("source")) is str and conn["source"].strip():
        source = conn["source"].strip()
    else:
        source = _sha([*origin, path])
    check(not _has_ctl(source), "来源标识无效")
    route["source"] = source

    model = _check_str(route.get("model"), "成员型号", max_len=256)
    check(model.strip() == model, "成员型号格式无效")
    route["model"] = model

    if "effort" in route and route["effort"] is not None:
        eff = route["effort"]
        check(type(eff) is str and _EFFORT_RE.fullmatch(eff) is not None, "思考档位无效")
    elif conn is not None and isinstance(conn.get("models"), dict) and conn["models"].get(model):
        eff = conn["models"][model][0]
        check(type(eff) is str and _EFFORT_RE.fullmatch(eff) is not None, "思考档位无效")
    else:
        eff = "default"
    route["effort"] = eff

    raw_kind = route.get("kind")
    if type(raw_kind) is str and raw_kind.strip():
        kind = raw_kind.strip()
    elif matched_kind is not None:
        kind = matched_kind
    elif type(route.get("id")) is str and route["id"].strip():
        kind = route["id"].strip()
    else:
        kind = mid
    check(not _has_ctl(kind), "成员类型无效")
    route["kind"] = kind

    raw_fam = route.get("family")
    if type(raw_fam) is str and raw_fam.strip():
        fam = raw_fam.strip().lower()
    elif conn is not None and type(conn.get("family")) is str and conn["family"].strip():
        fam = conn["family"].strip().lower()
    else:
        fam = L.family(model)
    check(not _has_ctl(fam), "家族标识无效")
    route["family"] = fam

    if "key_env" not in route and conn is not None and "key_env" in conn:
        route["key_env"] = conn["key_env"]

    if check_cred:
        try:
            credential_for(route)
        except ValueError:
            raise ValueError("专用凭据缺失或无效，未发出、未扣次。") from None

    return route


def _allow_quote_transfer(rows: list[str]) -> bool:
    has_phrase = False
    for line in rows:
        if _TRANSFER_BAN_RE.search(line):
            return False
        if _QUOTE_PHRASE in line:
            if _QUOTE_NEG_BEFORE_RE.search(line) or _QUOTE_QUESTION_RE.search(line):
                return False
            has_phrase |= bool(re.match(r"^\s*(?:可发：)?\s*允许转交原答(?:$|[，,。；！\s])",line))
    return has_phrase


def _has_ordinary_turn_work(db: Any, chat_owner: str, turn: str) -> bool:
    if _has_table(db, "beaver_turn"):
        turn_key = beaver_live.token([chat_owner, turn])
        if db.execute("SELECT 1 FROM beaver_turn WHERE k = ? LIMIT 1", (turn_key,)).fetchone() is not None:
            return True
    if _has_table(db, "beaver"):
        row = db.execute(
            "SELECT 1 FROM beaver WHERE json_extract(body, '$.owner') = ? AND json_extract(body, '$.turn') = ? LIMIT 1",
            (chat_owner, turn),
        ).fetchone()
        if row is not None:
            return True
    return False


def _load_group(db: Any, gid: str) -> dict[str, Any] | None:
    if not gid or not _has_table(db, "bot_discuss_groups"):
        return None
    row = db.execute(
        """SELECT group_id, room, chat_owner, turn, epoch, mode, solo, material_sha,
                  first_jobs_json, followup_job, followup_source_job, followup_member,
                  followup_chat_owner, followup_turn, followup_material_sha, at
           FROM bot_discuss_groups WHERE group_id = ?""",
        (gid,),
    ).fetchone()
    if row is None:
        return None
    first_jobs = json.loads(row[8])
    return {
        "group_id": row[0],
        "room": row[1],
        "chat_owner": row[2],
        "turn": row[3],
        "epoch": row[4],
        "mode": row[5],
        "solo": bool(row[6]),
        "material_sha": row[7],
        "first_jobs": first_jobs,
        "followup_job": row[9],
        "followup_source_job": row[10],
        "followup_member": row[11],
        "followup_chat_owner": row[12],
        "followup_turn": row[13],
        "followup_material_sha": row[14],
        "at": row[15],
    }


def _check_team_dispatch_flags(d: dict[str, Any], t: dict[str, Any]) -> None:
    check(bool(t["flags"][1]), "自动派活未授权")
    check("modelRoles" in t or t["r"][1] != -1 or bool(t["order"]), "已采用主导独做")
    assign_rule = (d.get("rules") or {}).get("assign", "") if isinstance(d.get("rules"), dict) else ""
    check(not (isinstance(assign_rule, str) and _SOLO_ASSIGN_RE.search(assign_rule)), "当前分工要求主导独做")


def _stage_jobs_and_quota(
    db: Any,
    g: dict[str, Any],
    x: dict[str, Any],
    room_info: dict[str, Any],
    target_ids: list[str],
    material: str,
    *,
    rev: int,
    room_who: str,
    group_id: str,
    bot_round: int,
    src_job: dict[str, Any] | None,
    now: float,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any], str]], dict[str, dict[str, Any]], dict[str, Any] | None, int]:
    count_new = len(target_ids)
    remaining_calls = g["calls"] - g["used"]
    check(count_new <= remaining_calls, f"本次需 {count_new} 次，授权还剩 {remaining_calls} 次，未发出")

    pool: dict[str, dict[str, Any]] = copy.deepcopy(g["connections"])
    has_obs = isinstance(g.get("observed"), dict)
    obs_map: dict[str, dict[str, Any]] = copy.deepcopy(g["observed"]) if has_obs else {}

    normalized_routes: list[tuple[str, dict[str, Any]]] = [
        (mid, _normalize_route(room_info["route_by_id"][mid], mid, pool))
        for mid in target_ids
    ]

    # Pre-aggregate standalone route limits & remaining by shared source across all selected routes.
    all_norm_for_room = [
        _normalize_route(rt, mid, pool, check_cred=False)
        for mid, rt in room_info["route_by_id"].items()
    ]
    route_rem_by_source: dict[str, int | None] = {}
    route_zero_sources: set[str] = set()
    route_limits_by_source: dict[str, list[int]] = {}
    for rt in all_norm_for_room:
        src = rt["source"]
        if "remaining" in rt and rt["remaining"] is not None:
            rem = rt["remaining"]
            check(type(rem) is int and rem >= 0, "额度记录异常")
            if rem == 0:
                route_zero_sources.add(src)
            cur_min = route_rem_by_source.get(src)
            route_rem_by_source[src] = rem if cur_min is None else min(cur_min, rem)
        if "limit" in rt and rt["limit"] is not None:
            lim = rt["limit"]
            check(type(lim) is int and lim > 0, "并发上限无效")
            route_limits_by_source.setdefault(src, []).append(lim)

    prior_inflight_cache: dict[str, int] = {}
    has_beaver = _has_table(db, "beaver")

    lead_family = str((g.get("lead") or {}).get("family") or "unknown")
    base_authors: set[str] = {lead_family}
    if src_job is not None and isinstance(src_job.get("authors"), list):
        base_authors.update(str(a) for a in src_job["authors"] if isinstance(a, str) and a)

    staged: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    for mid, route in normalized_routes:
        source = route["source"]
        same = [c for c in pool.values() if c.get("source") == source]

        if any(c.get("remaining") == 0 for c in same) or source in route_zero_sources:
            raise ValueError("共享来源已耗尽")

        obs = obs_map.get(source)
        obs_fresh = bool(obs and 0.0 <= now - obs.get("at", -1.0) < _OBSERVED_TTL_SEC)
        if obs and (obs.get("left") == 0 or obs_fresh):
            check(type(obs.get("left")) is int and obs["left"] > 0, "共享来源已耗尽")

        known_remaining = (
            any(c.get("remaining") is not None for c in same)
            or (source in route_rem_by_source and route_rem_by_source[source] is not None)
            or obs_fresh
        )
        if not known_remaining:
            if "allow_unknown" in route and route["allow_unknown"] is not None:
                check(route["allow_unknown"] is True, "余量未知，未获许可")
            elif same:
                check(all(bool(c.get("allow_unknown")) for c in same), "余量未知，未获许可")

        if obs_fresh:
            obs["left"] -= 1

        for c in same:
            if c.get("remaining") is not None:
                check(type(c["remaining"]) is int and c["remaining"] > 0, "共享来源已耗尽")
                c["remaining"] -= 1

        if not same and source in route_rem_by_source and route_rem_by_source[source] is not None:
            rem_left = route_rem_by_source[source]
            assert rem_left is not None
            check(rem_left > 0, "共享来源已耗尽")
            route_rem_by_source[source] = rem_left - 1
            if route_rem_by_source[source] == 0:
                route_zero_sources.add(source)

        if "remaining" in route and route["remaining"] is not None:
            if same:
                rem_vals = [c["remaining"] for c in same if c.get("remaining") is not None]
                if rem_vals:
                    route["remaining"] = min(rem_vals)
            elif source in route_rem_by_source:
                route["remaining"] = route_rem_by_source[source]

        limits = [c["limit"] for c in same if type(c.get("limit")) is int and c["limit"] > 0]
        limits.extend(route_limits_by_source.get(source, ()))
        min_limit = min(limits) if limits else 2
        if source not in prior_inflight_cache:
            if has_beaver:
                prior_inflight_cache[source] = db.execute(
                    "SELECT count(*) FROM beaver "
                    "WHERE json_extract(body, '$.source') = ? "
                    "AND json_extract(body, '$.status') IN ('pending', 'unknown')",
                    (source,),
                ).fetchone()[0]
            else:
                prior_inflight_cache[source] = 0
        prior_inflight = prior_inflight_cache[source]
        check(prior_inflight < min_limit, "共享来源忙或存在未决工单")
        route["_capacity"] = min_limit - prior_inflight

        contributors = sorted(base_authors | {route["family"]})
        j: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "at": now,
            "status": "pending",
            "dispatchPid": os.getpid(),
            "watchSeconds": 5900,
            "owner": room_who,
            "rev": rev,
            "turn": x["turn"],
            "slot": 0,
            "cid": x["cid"],
            "instance": x["instance"],
            "material": material,
            "authors": contributors,
            "parent": src_job["id"] if src_job is not None else "",
            "repaired": False,
            "transferred": src_job is not None,
            "kind": route["kind"],
            "model": route["model"],
            "effort": route["effort"],
            "source": route["source"],
            "botRoom": room_info["room"],
            "botEpoch": room_info["epoch"],
            "botMember": mid,
            "botMode": room_info["mode"],
            "botTarget": room_info["target"],
            "botPurpose": "supplement" if src_job is not None else "discuss",
            "botRound": bot_round,
            "botGroup": group_id,
        }
        if src_job is not None:
            j["botQuote"] = src_job["reply"]["text"]
        staged.append((j, route, material))

    return staged, pool, (obs_map if has_obs else None), g["used"] + count_new


def _apply_grant_updates(
    d: dict[str, Any],
    host: str,
    grant_id: str,
    new_used: int,
    new_pool: dict[str, dict[str, Any]],
    new_obs: dict[str, Any] | None,
) -> None:
    grants = d.get("nativeGrants")
    check(isinstance(grants, dict) and isinstance(grants.get(host), dict), "工坊已暂停、撤权或过期")
    g_real = grants[host]
    check(g_real.get("id") == grant_id, "授权标识已变更")
    g_real["used"] = new_used
    g_real["connections"] = new_pool
    if new_obs is not None:
        g_real["observed"] = new_obs


def reserve(d: dict[str, Any], db: Any, x: dict[str, Any]) -> Any:
    """Reserve Bot discussion jobs or read a room-scoped original answer inside `L.store`."""
    _check_store_args(d, db)
    ctx = _validate_x_base(x, require_text=True, require_rev=True)
    args = _validate_action_args(x.get("args"))
    check(x["rev"] == d.get("rev"), "分工已变，需重新核对")

    d_work = copy.deepcopy(d)
    g_work, p, t = beaver_live.authorized(d_work, x)
    chat_who = beaver_live.owner(ctx)
    cur_raw = bot_session.current(d_work, db, x)
    if cur_raw is None and args["action"] == "bot_read":
        stored_room = bot_session.bound_room(d_work,db,x)
        check(stored_room and _has_table(db, "beaver"), "无权领取该原单")
        doc = beaver_live.load(db, args["job"])
        check(doc and doc.get("botRoom")==stored_room["room"] and
              doc.get("owner")==_room_owner(stored_room["room"]), "无权领取该原单")
        return beaver_live.public(doc)
    room_info = _extract_current_room(cur_raw, chat_who)
    room = room_info["room"]
    room_who = _room_owner(room)

    if args["action"] == "bot_read":
        check(_has_table(db, "beaver"), "无权领取该原单")
        doc = beaver_live.load(db, args["job"])
        check(
            isinstance(doc, dict) and doc.get("botRoom") == room and doc.get("owner") == room_who,
            "无权领取该原单",
        )
        return beaver_live.public(doc)

    # action == "bot_discuss"
    check(bot_session._classify_utterance(x["text"], ctx["host"]) == "other", "开启或关闭 Bot 模式当轮不派单")
    _check_team_dispatch_flags(d_work, t)
    check(not _NARROW_TEXT_RE.search(x["text"]), "本轮要求收窄，未派单")

    [(_slot, material)] = beaver_live.validate_parts([{"slot": 0, "lines": args["lines"]}], x["text"], p["scope"])
    text_lines = x["text"].splitlines()
    rows = [text_lines[idx - 1] for idx in args["lines"]]
    mat_sha = _sha(material)

    route_by_id = room_info["route_by_id"]
    selected = room_info["selected"]
    mode = room_info["mode"]
    target = room_info["target"]

    if "members" in args:
        for mid in args["members"]:
            check(mid in route_by_id, "目标成员不在当前已选名单中，不替补")

    now = time.time()

    # Follow-up / supplement (Round 2)
    if "job" in args:
        check(_has_table(db, "beaver"), "无权引用该原单")
        src_job = beaver_live.load(db, args["job"])
        check(
            isinstance(src_job, dict) and src_job.get("botRoom") == room and src_job.get("owner") == room_who,
            "无权引用非本房间原单",
        )
        check(
            src_job.get("botRound") == 1 and "botQuote" not in src_job,
            "仅允许引用首轮原答，禁止套娃补答",
        )
        src_gid = src_job.get("botGroup")
        src_group = _load_group(db, src_gid if type(src_gid) is str else "")
        check(
            src_group is not None
            and src_group["room"] == room
            and any(item["job"] == src_job["id"] for item in src_group["first_jobs"]),
            "未找到同组首轮原答记录",
        )

        check("members" in args and len(args["members"]) == 1, "补答须单独指定一位目标成员")
        target_mid = args["members"][0]
        check(target_mid != src_job.get("botMember"), "补答须指定另一位已选成员")
        if mode == MODE_NAMED:
            check(target_mid == target, "点名模式仅允许发给当前点名成员")

        check(not _TRANSFER_BAN_RE.search(x["text"]) and _allow_quote_transfer(rows), "可发行未明确包含无否定的“允许转交原答”")
        check(bool(t["flags"][4]) and bool(p.get("handoff")), "禁止转交或未获交接授权")

        check(
            src_job.get("status") in ("received", "accepted", "manual") and src_job.get("rev") == d_work["rev"],
            "原单未完成或分工版本已变",
        )
        reply_obj = src_job.get("reply")
        reply_text = reply_obj.get("text") if isinstance(reply_obj, dict) else None
        check(
            type(reply_text) is str and bool(reply_text.strip()) and args["digest"] == beaver_live.token(reply_text),
            "请先核对原答版本",
        )

        if src_group["followup_job"]:
            if (
                src_group["followup_chat_owner"] == chat_who
                and src_group["followup_turn"] == ctx["turn"]
                and src_group["followup_source_job"] == src_job["id"]
                and src_group["followup_member"] == target_mid
                and src_group["followup_material_sha"] == mat_sha
            ):
                existing_fu = beaver_live.load(db, src_group["followup_job"])
                check(isinstance(existing_fu, dict), "补答原单记录异常")
                return [beaver_live.public(existing_fu)]
            raise ValueError("本组讨论最多只允许一次补答")

        check(not _has_ordinary_turn_work(db, chat_who, ctx["turn"]), "本轮已有普通协作工单，禁止重复外发")

        staged, new_pool, new_obs, new_used = _stage_jobs_and_quota(
            db,
            g_work,
            x,
            room_info,
            [target_mid],
            material,
            rev=d_work["rev"],
            room_who=room_who,
            group_id=src_group["group_id"],
            bot_round=2,
            src_job=src_job,
            now=now,
        )

        sp = "sp_bot_discuss_fu"
        db.execute(f"SAVEPOINT {sp}")
        try:
            ensure_tables(db)
            for j, _rt, _mat in staged:
                beaver_live.put(db, j)
            db.execute(
                """UPDATE bot_discuss_groups
                   SET followup_job = ?,
                       followup_source_job = ?,
                       followup_member = ?,
                       followup_chat_owner = ?,
                       followup_turn = ?,
                       followup_material_sha = ?
                   WHERE group_id = ?""",
                (
                    staged[0][0]["id"],
                    src_job["id"],
                    target_mid,
                    chat_who,
                    ctx["turn"],
                    mat_sha,
                    src_group["group_id"],
                ),
            )
            _apply_grant_updates(d, ctx["host"], ctx["grant"], new_used, new_pool, new_obs)
            db.execute(f"RELEASE SAVEPOINT {sp}")
        except Exception:
            db.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            db.execute(f"RELEASE SAVEPOINT {sp}")
            raise
        return staged

    # First-round discussion (Round 1)
    gid = _group_id(room, chat_who, ctx["turn"])
    existing_group = _load_group(db, gid)

    if "members" not in args:
        if existing_group is not None:
            check(existing_group["material_sha"] == mat_sha, "同一回合讨论材料与既有记录不一致")
            if existing_group["solo"]:
                return []
            out_existing: list[dict[str, Any]] = []
            for item in existing_group["first_jobs"]:
                ej = beaver_live.load(db, item["job"])
                check(isinstance(ej, dict), "原单记录异常")
                out_existing.append(beaver_live.public(ej))
            return out_existing
        target_ids = [target] if mode == MODE_NAMED else (list(selected) if mode == MODE_ALL else [])
    else:
        req_members = args["members"]
        if mode == MODE_ON_DEMAND:
            target_ids = list(req_members)
        elif mode == MODE_NAMED:
            check(req_members == [target], "点名模式仅允许发给当前点名成员")
            target_ids = [target]
        else:
            check(
                len(req_members) == len(selected) and set(req_members) == set(selected),
                "全员模式首轮必须覆盖全体已选成员",
            )
            target_ids = list(req_members)

    if existing_group is not None:
        check(existing_group["material_sha"] == mat_sha, "同一回合讨论材料与既有记录不一致")
        if existing_group["solo"]:
            check(not target_ids, "本轮已按独做处理，不得补发")
            return []
        check(bool(target_ids), "本轮已存在讨论工单，不得改判独做")
        existing_map = {item["member"]: item["job"] for item in existing_group["first_jobs"]}
        if set(target_ids) <= set(existing_map):
            out_retry: list[dict[str, Any]] = []
            for mid in target_ids:
                ej = beaver_live.load(db, existing_map[mid])
                check(isinstance(ej, dict), "原单记录异常")
                out_retry.append(beaver_live.public(ej))
            return out_retry
        check(set(target_ids).isdisjoint(existing_map), "同一回合包含已派发成员，请先查原单不要混发")
        check(
            mode == MODE_ON_DEMAND
            and existing_group["epoch"] == room_info["epoch"]
            and not existing_group["followup_job"],
            "当前回合不可追加首轮成员",
        )

    check(not _has_ordinary_turn_work(db, chat_who, ctx["turn"]), "本轮已有普通协作工单，禁止重复外发")

    if not target_ids:
        sp_solo = "sp_bot_discuss_solo"
        db.execute(f"SAVEPOINT {sp_solo}")
        try:
            ensure_tables(db)
            db.execute(
                """INSERT INTO bot_discuss_groups (
                    group_id, room, chat_owner, turn, epoch, mode, solo, material_sha,
                    first_jobs_json, followup_job, followup_source_job, followup_member,
                    followup_chat_owner, followup_turn, followup_material_sha, at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, '[]', '', '', '', '', '', '', ?)""",
                (gid, room, chat_who, ctx["turn"], room_info["epoch"], mode, mat_sha, now),
            )
            db.execute(f"RELEASE SAVEPOINT {sp_solo}")
        except Exception:
            db.execute(f"ROLLBACK TO SAVEPOINT {sp_solo}")
            db.execute(f"RELEASE SAVEPOINT {sp_solo}")
            raise
        return []

    prior_first_count = len(existing_group["first_jobs"]) if existing_group is not None else 0
    check(prior_first_count + len(target_ids) <= 1 or bool(t["flags"][0]), "自动拆单未授权")

    staged, new_pool, new_obs, new_used = _stage_jobs_and_quota(
        db,
        g_work,
        x,
        room_info,
        target_ids,
        material,
        rev=d_work["rev"],
        room_who=room_who,
        group_id=gid,
        bot_round=1,
        src_job=None,
        now=now,
    )

    new_entries = [{"member": j["botMember"], "job": j["id"]} for j, _rt, _mat in staged]
    merged_first = (list(existing_group["first_jobs"]) if existing_group is not None else []) + new_entries

    sp_r1 = "sp_bot_discuss_r1"
    db.execute(f"SAVEPOINT {sp_r1}")
    try:
        ensure_tables(db)
        for j, _rt, _mat in staged:
            beaver_live.put(db, j)
        if existing_group is None:
            db.execute(
                """INSERT INTO bot_discuss_groups (
                    group_id, room, chat_owner, turn, epoch, mode, solo, material_sha,
                    first_jobs_json, followup_job, followup_source_job, followup_member,
                    followup_chat_owner, followup_turn, followup_material_sha, at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, '', '', '', '', '', '', ?)""",
                (gid, room, chat_who, ctx["turn"], room_info["epoch"], mode, mat_sha, _enc(merged_first), now),
            )
        else:
            db.execute(
                "UPDATE bot_discuss_groups SET first_jobs_json = ? WHERE group_id = ?",
                (_enc(merged_first), gid),
            )
        _apply_grant_updates(d, ctx["host"], ctx["grant"], new_used, new_pool, new_obs)
        db.execute(f"RELEASE SAVEPOINT {sp_r1}")
    except Exception:
        db.execute(f"ROLLBACK TO SAVEPOINT {sp_r1}")
        db.execute(f"RELEASE SAVEPOINT {sp_r1}")
        raise
    return staged


def valid(d: dict[str, Any], db: Any, x: dict[str, Any], j: dict[str, Any]) -> bool:
    """Read-only pre-send and pre-receipt validity check. Never consumes quota and never raises."""
    try:
        _check_store_args(d, db)
        if not isinstance(j, dict):
            return False
        ctx = _validate_x_base(x, require_text=False, require_rev=False)

        jid = _check_str(j.get("id"), "工单标识", max_len=_MAX_JOB_ID_CHARS)
        j_room = _check_str(j.get("botRoom"), "房间标识")
        j_owner = _check_str(j.get("owner"), "所有者")
        j_member = _check_str(j.get("botMember"), "目标成员")
        j_turn = _check_str(j.get("turn"), "回合标识")
        j_model = _check_str(j.get("model"), "成员型号", max_len=256)
        j_rev = j.get("rev")
        j_epoch = j.get("botEpoch")
        j_round = j.get("botRound")
        if type(j_rev) is not int or j_rev < 0:
            return False
        if type(j_epoch) is not int or j_epoch < 1:
            return False
        if type(j_round) is not int or j_round not in (1, 2):
            return False
        if j.get("status") not in ("pending", "received"):
            return False

        expected_room_owner = _room_owner(j_room)
        if j_owner != expected_room_owner:
            return False
        if ctx["turn"] != j_turn:
            return False

        if d.get("rev") != j_rev:
            return False
        if "rev" in x and x["rev"] is not None and x["rev"] != j_rev:
            return False

        if not _has_table(db, "bot_rooms") or not _has_table(db, "beaver"):
            return False

        stored = beaver_live.load(db, jid)
        if not isinstance(stored, dict):
            return False
        if (
            stored.get("owner") != expected_room_owner
            or stored.get("botRoom") != j_room
            or stored.get("botEpoch") != j_epoch
            or stored.get("botMember") != j_member
            or stored.get("botRound") != j_round
            or stored.get("rev") != j_rev
            or stored.get("turn") != j_turn
            or stored.get("model") != j_model
            or stored.get("status") not in ("pending", "received")
        ):
            return False

        d_ro = copy.deepcopy(d)
        g_ro, p_ro, t_ro = beaver_live.authorized(d_ro, x)
        _check_team_dispatch_flags(d_ro, t_ro)
        if j_round == 2 and not (bool(t_ro["flags"][4]) and bool(p_ro.get("handoff"))):
            return False

        if "botGroup" in stored and type(stored["botGroup"]) is str:
            grp = _load_group(db, stored["botGroup"])
            if grp is not None and j_round == 1 and len(grp["first_jobs"]) > 1 and not bool(t_ro["flags"][0]):
                return False

        chat_who = beaver_live.owner(ctx)
        cur_raw = bot_session.current(d_ro, db, x)
        if cur_raw is None:
            # Recheck the already reserved target with the original allowance restored
            # in an isolated read-only snapshot. Never permit a new reservation here.
            rec = bot_session.bound_room(d_ro,db,x)
            if not rec or j_member not in rec["selected"]:
                return False
            n = len(rec["selected"])
            g_ro["calls"] = max(g_ro["calls"],g_ro["used"]+n)
            for conn in g_ro["connections"].values():
                if conn.get("remaining") is not None:
                    conn["remaining"] = max(n,conn["remaining"])
            for obs in g_ro.get("observed",{}).values():
                obs["left"] = max(n,obs["left"])
            cur_raw = bot_session.current(d_ro,db,x)
            if cur_raw is None:
                return False
        room_info = _extract_current_room(cur_raw, chat_who)

        if room_info["room"] != j_room or room_info["epoch"] != j_epoch:
            return False
        if j_member not in room_info["route_by_id"]:
            return False
        if "botMode" in j and room_info["mode"] != j["botMode"]:
            return False
        if "botTarget" in j and room_info["target"] != j["botTarget"]:
            return False
        if room_info["mode"] == MODE_NAMED and room_info["target"] != j_member:
            return False

        pool_ro = copy.deepcopy(g_ro["connections"])
        cur_route = _normalize_route(room_info["route_by_id"][j_member], j_member, pool_ro)
        if cur_route["model"] != j_model:
            return False
        if "source" in j and cur_route["source"] != j["source"]:
            return False

        return True
    except Exception:
        return False
