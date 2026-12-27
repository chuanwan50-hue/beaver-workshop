"""Verified Bot-mode window selection state, per-chat selection tickets, and per-window rooms.

All entry points (`guide`, `panel`, `current`) execute inside an outer
`L.store(with_db=True)` `BEGIN IMMEDIATE` transaction (`d` is the team dict,
`db` is the active `legion.sqlite3` connection). Never opens sockets, never
mutates ordinary division-of-labor settings in `d`, never accepts model- or
UI-reported window identity, and never stores raw user prompt text.

SQLite Tables (in `legion.sqlite3`):
- `bot_choices` (one row per verified owner):
    Current selection panel binding (`state` in `'pending'` | `'saved'`),
    high-entropy capability `key` (rotated on every `save`), privacy-free short
    verification `label`, `owner` (`beaver_live.owner(x)`), the 8 verified
    window context fields (`host`, `grant_id`, `sid`, `project`, `model`,
    `turn`, `cid`, `instance`), standing snapshot (`rev`, `lead_id`, `perm_sig`,
    `project_dev`, `project_ino`), and `created_at` / `expires_at`.
- `bot_rooms` (keyed by `owner TEXT PRIMARY KEY`):
    Per-window saved Bot room (`room`, `label`, `active` 0/1, `selected_json`,
    `mode` 0/1/2, `target`, `epoch` >= 1), the 8 verified window context fields,
    standing snapshot (`rev`, `lead_id`, `perm_sig`, `project_dev`,
    `project_ino`), and `created_at` / `updated_at`.
- `bot_turn_seen` (keyed by `(owner, turn)`):
    Tracks verified per-turn utterance category (`'open'` | `'close'` | `'other'`)
    without storing user text, preventing same-turn duplicate ticket re-opening
    and intra-turn message tampering.
- `bot_used_keys` (keyed by `key_sha TEXT PRIMARY KEY`):
    Records SHA-256 digests of rotated, closed, or superseded panel ticket keys
    to reject key replay deterministically without storing raw retired keys.

Public API:
- `guide(d, db, x) -> dict | None`
- `panel(d, db, a) -> dict`
- `current(d, db, x) -> dict | None`
- `ensure_tables(db) -> None`
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import check  # noqa: E402
import beaver_live  # noqa: E402
import native_hosts as NH  # noqa: E402

MODE_ON_DEMAND = 0
MODE_NAMED = 1
MODE_ALL = 2
VALID_MODES: tuple[int, ...] = (MODE_ON_DEMAND, MODE_NAMED, MODE_ALL)
MODE_LABELS: dict[int, str] = {
    MODE_ON_DEMAND: "按需",
    MODE_NAMED: "点名",
    MODE_ALL: "全员",
}

TICKET_TTL_SEC = 300.0
NO_TICKET_NOTE = "请在目标聊天说“打开 Bot 模式”"

_MAX_ID_CHARS = 180
_MAX_PROMPT_CHARS = 64_000
_LABEL_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_KEY_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_SAFE_SID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)
_SOLO_ASSIGN_RE = re.compile(r"主导独自完成|主导独做|不调用执行成员|禁止派活|禁止外发")

_OPEN_CMD_RE = re.compile(
    r"\A(?:打开|开启|启动)(?:当前|这个|本)?(?:codex|claude(?:本地)?(?:code)?)?(?:对话|聊天)?(?:河狸(?:工坊)?)?bot(?:模式)?\Z",
    re.IGNORECASE,
)
_OPEN_CONTEXT_RE = re.compile(
    r"\A(?:让)?(?:当前|这个|本)?(?:codex|claude(?:本地)?(?:code)?)?(?:对话|聊天)?(?:进入|切换到|切到)(?:河狸(?:工坊)?)?bot(?:模式)?\Z",
    re.IGNORECASE,
)
_OPEN_REVERSE_RE = re.compile(r"\Abot模式(?:打开|开启|启动)\Z", re.IGNORECASE)
_OPEN_BEAVER_RE = re.compile(r"\A(?:打开|开启|启动)(?:当前|这个|本)?(?:河狸|河狸工坊)(?:bot)?(?:模式)?\Z", re.IGNORECASE)
_CLOSE_CMD_RE = re.compile(
    r"\A(?:关闭|停用|退出|关掉)(?:当前|这个|本)?(?:codex|claude(?:本地)?(?:code)?)?(?:对话|聊天)?(?:河狸(?:工坊)?)?bot(?:模式)?\Z",
    re.IGNORECASE,
)
_CLOSE_CONTEXT_RE = re.compile(
    r"\A(?:让)?(?:当前|这个|本)?(?:codex|claude(?:本地)?(?:code)?)?(?:对话|聊天)?(?:退出|关闭|停用)(?:河狸(?:工坊)?)?bot(?:模式)?\Z",
    re.IGNORECASE,
)
_CLOSE_BEAVER_RE = re.compile(r"\A(?:关闭|停用|退出|关掉)(?:当前|这个|本)?(?:河狸|河狸工坊)(?:bot)?(?:模式)?\Z", re.IGNORECASE)
_AMBIGUOUS_RE = re.compile(
    r"\A(?:打开|开启|启动|进入|切换到)?(?:机器人|bot)(?:模式)?\Z|\A我想(?:用|开)(?:机器人|bot)(?:模式)?\Z",
    re.IGNORECASE,
)
_TRAILING_PUNCT_RE = re.compile(r"[。.！!；;，,~～…]+\Z")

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
_ENVELOPE_KEYS: frozenset[str] = frozenset({"id", "op", "cmd"})
_PANEL_CMD_KEYS: dict[str, frozenset[str]] = {
    "view": frozenset(),
    "windows": frozenset({"focus"}),
    "save": frozenset({"key", "selected", "mode", "target"}),
    "close": frozenset({"key"}),
}

__all__ = [
    "MODE_ALL",
    "MODE_NAMED",
    "MODE_ON_DEMAND",
    "NO_TICKET_NOTE",
    "TICKET_TTL_SEC",
    "VALID_MODES",
    "current",
    "ensure_tables",
    "guide",
    "panel",
]


def _has_ctl(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _enc(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _new_key(exclude: str = "") -> str:
    while True:
        tok = secrets.token_hex(32)
        if tok != exclude:
            return tok


def _new_label() -> str:
    return "".join(secrets.choice(_LABEL_ALPHABET) for _ in range(6))


def _new_room_id() -> str:
    return "room-" + secrets.token_hex(16)


def _bot_roster() -> Any:
    import bot_roster  # Delayed runtime import; tests provide a test double.

    return bot_roster


def _check_store_args(d: Any, db: Any) -> None:
    check(isinstance(d, dict), "工坊状态无效")
    check(db is not None and hasattr(db, "execute"), "数据库连接无效")


def ensure_tables(db: Any) -> None:

    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_choices (
            chosen TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('pending', 'saved')),
            key TEXT NOT NULL UNIQUE,
            label TEXT NOT NULL UNIQUE,
            owner TEXT PRIMARY KEY,
            host TEXT NOT NULL,
            grant_id TEXT NOT NULL,
            sid TEXT NOT NULL,
            project TEXT NOT NULL,
            model TEXT NOT NULL,
            turn TEXT NOT NULL,
            cid TEXT NOT NULL,
            instance TEXT NOT NULL,
            rev INTEGER NOT NULL,
            lead_id TEXT NOT NULL,
            perm_sig TEXT NOT NULL,
            project_dev INTEGER NOT NULL,
            project_ino INTEGER NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_rooms (
            owner TEXT PRIMARY KEY,
            room TEXT NOT NULL,
            label TEXT NOT NULL,
            active INTEGER NOT NULL CHECK (active IN (0, 1)),
            selected_json TEXT NOT NULL,
            mode INTEGER NOT NULL CHECK (mode IN (0, 1, 2)),
            target TEXT NOT NULL,
            epoch INTEGER NOT NULL CHECK (epoch >= 1),
            host TEXT NOT NULL,
            grant_id TEXT NOT NULL,
            sid TEXT NOT NULL,
            project TEXT NOT NULL,
            model TEXT NOT NULL,
            turn TEXT NOT NULL,
            cid TEXT NOT NULL,
            instance TEXT NOT NULL,
            rev INTEGER NOT NULL,
            lead_id TEXT NOT NULL,
            perm_sig TEXT NOT NULL,
            project_dev INTEGER NOT NULL,
            project_ino INTEGER NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_turn_seen (
            owner TEXT NOT NULL,
            turn TEXT NOT NULL,
            intent TEXT NOT NULL CHECK (intent IN ('open', 'close', 'other')),
            opened INTEGER NOT NULL CHECK (opened IN (0, 1)),
            label TEXT NOT NULL,
            at REAL NOT NULL,
            PRIMARY KEY (owner, turn)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_used_keys (
            key_sha TEXT PRIMARY KEY,
            at REAL NOT NULL
        )"""
    )


def _prune_table(db: Any, table: str, limit: int = 4096, keep: int = 2048) -> None:
    count = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    if count > limit:
        db.execute(
            f"DELETE FROM {table} WHERE rowid NOT IN (SELECT rowid FROM {table} ORDER BY rowid DESC LIMIT ?)",
            (keep,),
        )


def _check_nonempty_str(value: Any, label: str, *, max_len: int = _MAX_ID_CHARS) -> str:
    check(type(value) is str and 0 < len(value) <= max_len and not _has_ctl(value), f"{label}无效")
    return value


def _validate_x(x: Any, *, require_text: bool, is_guide: bool) -> dict[str, Any] | None:
    """Validate `check_x` from `host_context.dispatch_verified`.

    Returns a normalized copy of the 8 verified context fields for supported Bot hosts,
    Returns `None` for other valid host contexts, and raises `ValueError` on
    forged, malformed, or self-reported identity payloads.
    """
    check(isinstance(x, dict), "原聊天凭据无效")
    for k in x:
        check(type(k) is str and k in _ALLOWED_X_KEYS, "不接受未核实的身份或扩展字段")

    if "args" in x and x["args"] is not None:
        raw_args = x["args"]
        check(isinstance(raw_args, dict), "工具参数格式无效")
        for ak in raw_args:
            check(type(ak) is str and ak not in _FORBIDDEN_ARGS_KEYS, "不能接受模型自报身份")
        if is_guide:
            check(set(raw_args) <= {"action"} and raw_args.get("action", "guide") == "guide", "guide 不接受额外参数")

    if "guide" in x and x["guide"] is not None:
        check(type(x["guide"]) is bool, "guide 标记无效")
        if is_guide:
            check(x["guide"] is True, "guide 调用标记不符")

    if "rev" in x and x["rev"] is not None:
        check(type(x["rev"]) is int and x["rev"] >= 0, "rev 须为非负整数")

    # Every verified check_x (native host or OpenCode) carries grant, project, and model.
    _check_nonempty_str(x.get("grant"), "授权标识")
    _check_nonempty_str(x.get("project"), "项目路径", max_len=4096)
    _check_nonempty_str(x.get("model"), "主导型号")

    host = x.get("host")
    if host is None:
        return None
    _check_nonempty_str(host, "宿主标识", max_len=32)
    check(host in NH.CLIENT_IDS, "不支持的宿主客户端")
    if host not in NH.CHAT_LEADS:
        return None

    grant_id = _check_nonempty_str(x.get("grant"), "授权标识")
    check(NH._GRANT_ID_RE.fullmatch(grant_id) is not None, "工坊已暂停、撤权或过期")
    sid = _check_nonempty_str(x.get("sid"), "会话标识", max_len=128)
    check(_SAFE_SID_RE.fullmatch(sid) is not None and ".." not in sid, "会话标识格式无效")
    project = _check_nonempty_str(x.get("project"), "项目路径", max_len=4096)
    model = _check_nonempty_str(x.get("model"), "主导型号")
    turn = _check_nonempty_str(x.get("turn"), "回合标识")
    cid = _check_nonempty_str(x.get("cid"), "调用标识")
    instance = _check_nonempty_str(x.get("instance"), "实例标识")

    if require_text or ("text" in x and x["text"] is not None):
        txt = x.get("text")
        check(type(txt) is str and len(txt) <= _MAX_PROMPT_CHARS and "\x00" not in txt, "用户消息无效")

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


def _retire_key(db: Any, raw_key: str, now: float) -> None:
    if not raw_key:
        return
    db.execute(
        "INSERT OR REPLACE INTO bot_used_keys (key_sha, at) VALUES (?, ?)",
        (_sha(raw_key), now),
    )
    _prune_table(db, "bot_used_keys", limit=4096, keep=2048)


def _check_codex_base_auth(
    d: dict[str, Any], ctx: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], int]:
    """Verify the native host grant, project, lead, and channel integrity without mutating `d`."""
    check(ctx.get("host") in NH.CHAT_LEADS, "该宿主尚未接入 Bot 讨论")
    rev = d.get("rev")
    check(type(rev) is int and rev >= 0, "分工版本异常")

    g, p, t = beaver_live.authorized(copy.deepcopy(d), ctx)
    return g, p, t, rev


def _disk_id(value):
    # A non-numeric prefix prevents SQLite INTEGER affinity converting uint64 into REAL.
    check(type(value) is int and value >= 0, "项目编号无效")
    return value if value < 2**63 else "u:"+str(value)


def _check_codex_authorized(
    d: dict[str, Any], ctx: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, int | str, int | str, int]:
    """Verify native authorization AND Bot dispatch permissions without mutating `d`."""
    g, p, t, rev = _check_codex_base_auth(d, ctx)

    check(bool(t["flags"][1]), "自动派活未授权")
    assign_rule = (d.get("rules") or {}).get("assign", "") if isinstance(d.get("rules"), dict) else ""
    check(not (isinstance(assign_rule, str) and _SOLO_ASSIGN_RE.search(assign_rule)), "当前分工要求主导独做")

    ident = p.get("identity")
    check(
        isinstance(ident, list) and len(ident) == 2 and all(type(v) is int for v in ident),
        "项目身份记录异常",
    )
    perm_sig = _sha(
        {
            "flags": [bool(v) for v in t["flags"]],
            "scope": p["scope"],
            "handoff": bool(p["handoff"]),
            "permission": g.get("permission"),
            "manual": bool(g.get("manual")),
        }
    )
    return g, p, t, perm_sig, _disk_id(ident[0]), _disk_id(ident[1]), rev


def _clean_person(raw: Any, label: str) -> dict[str, str]:
    check(isinstance(raw, dict), f"{label}结构无效")
    pid = _check_nonempty_str(raw.get("id"), f"{label}标识")
    check(pid.strip() == pid, f"{label}标识不能含首尾空白")
    name = _check_nonempty_str(raw.get("name"), f"{label}名称")
    detail_raw = raw.get("detail", "")
    check(type(detail_raw) is str and len(detail_raw) <= 512 and not _has_ctl(detail_raw), f"{label}说明无效")
    return {"id": pid, "name": name.strip() or pid, "detail": detail_raw.strip()}


def _load_roster(d: dict[str, Any], ctx: dict[str, str]) -> dict[str, Any]:
    mod = _bot_roster()
    raw = mod.roster(d, dict(ctx))
    check(isinstance(raw, dict), "成员名册格式无效")
    lead = _clean_person(raw.get("lead"), "主导")

    raw_members = raw.get("members")
    check(type(raw_members) is list, "可选成员列表格式无效")
    members: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in raw_members:
        m = _clean_person(item, "成员")
        check(m["id"] != lead["id"], "主导不能出现在可选搭档列表中")
        check(m["id"] not in seen_ids, "可选搭档标识重复")
        seen_ids.add(m["id"])
        members.append(m)

    raw_unavail = raw.get("unavailable", [])
    check(type(raw_unavail) is list, "不可用成员列表格式无效")
    unavailable: list[dict[str, str]] = []
    for item in raw_unavail:
        check(isinstance(item, dict), "不可用成员条目无效")
        uname = _check_nonempty_str(item.get("name"), "不可用成员名称")
        ureason = _check_nonempty_str(item.get("reason"), "不可用原因", max_len=512)
        unavailable.append({"name": uname.strip(), "reason": ureason.strip()})

    return {
        "lead": lead,
        "members": members,
        "unavailable": unavailable,
    }


def _resolve_routes(d: dict[str, Any], ctx: dict[str, str], ids: list[str], *, check_batch: bool = True) -> list[Any]:
    mod = _bot_roster()
    routes = mod.resolve(d, dict(ctx), list(ids), check_batch=check_batch)
    check(type(routes) is list and len(routes) == len(ids) and bool(routes), "成员路由校验未通过")
    for r in routes:
        check(isinstance(r, dict) and bool(r), "内部路由条目无效")
    return copy.deepcopy(routes)


def _classify_utterance(text: str, host: str | None = None) -> str:
    if not isinstance(text, str):
        return "other"
    normalized = re.sub(r"[ \t\u3000\r\n]+", "", text.strip())
    if _has_ctl(normalized):
        return "other"
    normalized = _TRAILING_PUNCT_RE.sub("", normalized)
    if len(normalized) > 80 or any(ch in normalized for ch in "\"‘’“”「」『』"):
        return "other"
    if host and (("codex" in normalized.lower() and host != "codex")
                 or ("claude" in normalized.lower() and host != "claude")):
        return "other"
    if (
        _OPEN_CMD_RE.fullmatch(normalized) is not None
        or _OPEN_CONTEXT_RE.fullmatch(normalized) is not None
        or _OPEN_REVERSE_RE.fullmatch(normalized) is not None
        or _OPEN_BEAVER_RE.fullmatch(normalized) is not None
    ):
        return "open"
    if (
        _CLOSE_CMD_RE.fullmatch(normalized) is not None
        or _CLOSE_CONTEXT_RE.fullmatch(normalized) is not None
        or _CLOSE_BEAVER_RE.fullmatch(normalized) is not None
    ):
        return "close"
    if _AMBIGUOUS_RE.fullmatch(normalized) is not None:
        return "ambiguous"
    return "other"


def _row_to_ctx(row: tuple[Any, ...], start: int) -> dict[str, str]:
    return {
        "host": row[start],
        "grant": row[start + 1],
        "sid": row[start + 2],
        "project": row[start + 3],
        "model": row[start + 4],
        "turn": row[start + 5],
        "cid": row[start + 6],
        "instance": row[start + 7],
    }


def _load_panel_row(db: Any, who: str | None = None, *, ticket: str | None = None) -> dict[str, Any] | None:
    row = db.execute(
        """SELECT state, key, label, owner,
                  host, grant_id, sid, project, model, turn, cid, instance,
                  rev, lead_id, perm_sig, project_dev, project_ino,
                  created_at, expires_at, chosen
           FROM bot_choices WHERE (? IS NULL OR owner = ?) AND (? IS NULL OR key = ?)
           ORDER BY created_at DESC, rowid DESC LIMIT 1""", (who, who, ticket, ticket)
    ).fetchone()
    if row is None:
        return None
    return {
        "state": row[0],
        "key": row[1],
        "label": row[2],
        "owner": row[3],
        "ctx": dict(_row_to_ctx(row, 4), _panel_ids=frozenset(json.loads(row[19]))),
        "rev": row[12],
        "lead_id": row[13],
        "perm_sig": row[14],
        "project_dev": row[15],
        "project_ino": row[16],
        "created_at": row[17],
        "expires_at": row[18],
    }


def _load_room_row(db: Any, who: str) -> dict[str, Any] | None:
    row = db.execute(
        """SELECT owner, room, label, active, selected_json, mode, target, epoch,
                  host, grant_id, sid, project, model, turn, cid, instance,
                  rev, lead_id, perm_sig, project_dev, project_ino,
                  created_at, updated_at
           FROM bot_rooms WHERE owner = ?""",
        (who,),
    ).fetchone()
    if row is None:
        return None
    try:
        selected = json.loads(row[4])
    except (json.JSONDecodeError, ValueError):
        return None
    if type(selected) is not list or not all(type(s) is str for s in selected):
        return None
    return {
        "owner": row[0],
        "room": row[1],
        "label": row[2],
        "active": bool(row[3]),
        "selected": selected,
        "mode": row[5],
        "target": row[6],
        "epoch": row[7],
        "ctx": _row_to_ctx(row, 8),
        "rev": row[16],
        "lead_id": row[17],
        "perm_sig": row[18],
        "project_dev": row[19],
        "project_ino": row[20],
        "created_at": row[21],
        "updated_at": row[22],
    }


def _verify_record_standing(
    d: dict[str, Any], rec: dict[str, Any], *, check_ctx: dict[str, str] | None = None
) -> dict[str, Any]:
    """Verify ownership, grant/permissions/project/rev, and roster lead against a stored record.

    Raises `ValueError` on any mismatch or revocation.
    """
    stored_ctx = rec["ctx"]
    check(stored_ctx.get("host") in NH.CHAT_LEADS, "会话宿主异常")
    check(beaver_live.owner(stored_ctx) == rec["owner"], "会话所有权校验失败")

    if check_ctx is not None:
        check(beaver_live.owner(check_ctx) == rec["owner"], "会话所有权不匹配")
        for field in ("host", "grant", "sid", "project", "model"):
            check(check_ctx[field] == stored_ctx[field], "会话绑定身份已变更")

    active_ctx = check_ctx if check_ctx is not None else stored_ctx
    _, _, _, perm_sig, proj_dev, proj_ino, cur_rev = _check_codex_authorized(d, active_ctx)
    check(cur_rev == rec["rev"], "分工版本已变更，请重新打开 Bot 模式")
    check(
        proj_dev == rec["project_dev"] and proj_ino == rec["project_ino"],
        "项目目录已变更，请重新登记",
    )
    check(perm_sig == rec["perm_sig"], "协作权限已变更，请重新打开 Bot 模式")

    roster = _load_roster(d, active_ctx)
    check(roster["lead"]["id"] == rec["lead_id"], "当前主导已变更，请重新打开 Bot 模式")
    return roster


def _validate_selection_fields(
    selected: Any, mode: Any, target: Any, roster: dict[str, Any]
) -> tuple[list[str], int, str, list[dict[str, str]]]:
    check(type(selected) is list, "selected 须为成员标识数组")
    check(0 < len(selected) <= len(roster["members"]), "请至少选择一位 Bot 搭档")
    lead_id = roster["lead"]["id"]
    member_by_id = {m["id"]: m for m in roster["members"]}

    cleaned_ids: list[str] = []
    seen: set[str] = set()
    chosen_members: list[dict[str, str]] = []
    for item in selected:
        mid = _check_nonempty_str(item, "成员标识")
        check(mid.strip() == mid, "成员标识格式无效")
        check(mid != lead_id, "主导固定加入，不能重复勾选为主导搭档")
        check(mid not in seen, "selected 含重复成员标识")
        check(mid in member_by_id, "所选成员不存在或当前不可用")
        seen.add(mid)
        cleaned_ids.append(mid)
        chosen_members.append(copy.deepcopy(member_by_id[mid]))

    check(type(mode) is int and mode in VALID_MODES, "mode 须为 0（按需）、1（点名）或 2（全员）")
    check(type(target) is str and len(target) <= _MAX_ID_CHARS and not _has_ctl(target), "target 字段无效")
    if mode == MODE_NAMED:
        check(bool(target) and target in seen, "点名模式须指定已选中的有效成员，不得自动换点名")
    else:
        check(target == "", "非点名模式 target 须为空串")

    return cleaned_ids, mode, target, chosen_members


def _evaluate_saved_room(
    d: dict[str, Any], db: Any, ctx: dict[str, str], *, req_rev: int | None = None
) -> dict[str, Any] | None:
    """Re-verify ownership, authorization, rev, members, target, and routes for `ctx`."""
    if req_rev is not None and d.get("rev") != req_rev:
        return None
    who = beaver_live.owner(ctx)
    room_row = _load_room_row(db, who)
    if room_row is None or not room_row["active"]:
        return None
    try:
        roster = _verify_record_standing(d, room_row, check_ctx=ctx)
        cleaned_ids, mode, target, chosen_members = _validate_selection_fields(
            room_row["selected"], room_row["mode"], room_row["target"], roster
        )
        routes = _resolve_routes(d, ctx, cleaned_ids, check_batch=False)
        from v3_native import current as apply_levels
        routes = apply_levels(db,room_row,routes)
    except ValueError:
        return None

    return {
        "room": room_row["room"],
        "owner": who,
        "selected": list(cleaned_ids),
        "mode": mode,
        "target": target,
        "epoch": room_row["epoch"],
        "label": room_row["label"],
        "rev": room_row["rev"],
        "lead": copy.deepcopy(roster["lead"]),
        "members": chosen_members,
        "routes": routes,
    }


def _pending_is_live(d: dict[str, Any], panel_row: dict[str, Any] | None, now: float) -> bool:
    if panel_row is None or panel_row["state"] != "pending":
        return False
    if now >= panel_row["expires_at"] or now < panel_row["created_at"] - 1.0:
        return False
    try:
        _verify_record_standing(d, panel_row)
    except ValueError:
        return False
    return True


def _active_room_note(room_info: dict[str, Any]) -> str:
    mode_name = MODE_LABELS[room_info["mode"]]
    if room_info["mode"] == MODE_NAMED:
        target_name = next(
            (m["name"] for m in room_info["members"] if m["id"] == room_info["target"]),
            room_info["target"],
        )
        mode_desc = f"{mode_name}（{target_name}）"
    else:
        mode_desc = mode_name
    return f"本窗已启用 Bot 模式（短码 {room_info['label']} · 共 {len(room_info['selected']) + 1} 人 · {mode_desc}）。"


def _guide_active_payload(room_info: dict[str, Any]) -> dict[str, Any]:
    return {
        "label": room_info["label"],
        "note": _active_room_note(room_info),
        "on": True,
        "pending": False,
        "room": room_info["room"],
        "owner": room_info["owner"],
        "selected": list(room_info["selected"]),
        "mode": room_info["mode"],
        "target": room_info["target"],
        "epoch": room_info["epoch"],
        "lead": copy.deepcopy(room_info["lead"]),
        "members": copy.deepcopy(room_info["members"]),
    }


def guide(d: dict[str, Any], db: Any, x: dict[str, Any]) -> dict[str, Any] | None:
    """Handle per-turn chat `guide` integration for supported native chats.

    - Other hosts: no-op returning `None`.
    - Exact sentence "打开 Bot 模式" (case/whitespace/trailing-punctuation tolerant):
      creates a 5-minute panel selection ticket (idempotent within the same turn,
      without overwriting another chat’s selection).
    - Exact sentence "关闭 Bot 模式": disables this window's Bot room (and clears
      the panel only if currently bound to this window).
    - Generic Bot wording returns a choice prompt without opening a ticket.
    - Any other utterance: returns this window's verified active Bot summary or `None`.
    """
    _check_store_args(d, db)
    ctx = _validate_x(x, require_text=True, is_guide=True)
    if ctx is None or ctx["host"] not in d.get("nativeGrants", {}):
        return None

    if "rev" in x and x["rev"] is not None:
        check(x["rev"] == d.get("rev"), "分工版本已变更，请重新读取")

    ensure_tables(db)
    now = time.time()

    intent = _classify_utterance(x["text"], ctx["host"])
    who = beaver_live.owner(ctx)

    seen_turn = db.execute(
        "SELECT intent, opened, label FROM bot_turn_seen WHERE owner = ? AND turn = ?",
        (who, ctx["turn"]),
    ).fetchone()
    if seen_turn is not None:
        check(seen_turn[0] == intent, "同一回合的用户消息与既有记录冲突")

    if intent == "close":
        _check_codex_base_auth(d, ctx)
        db.execute("UPDATE bot_rooms SET active = 0, updated_at = ? WHERE owner = ?", (now, who))
        panel_row = _load_panel_row(db, who)
        if panel_row is not None and panel_row["owner"] == who:
            _retire_key(db, panel_row["key"], now)
            db.execute("DELETE FROM bot_choices WHERE owner = ?", (who,))
        if seen_turn is None:
            db.execute(
                "INSERT INTO bot_turn_seen (owner, turn, intent, opened, label, at) VALUES (?, ?, 'close', 0, '', ?)",
                (who, ctx["turn"], now),
            )
            _prune_table(db, "bot_turn_seen")
        return {
            "label": "",
            "note": "已关闭本聊天的 Bot 模式。",
            "on": False,
            "pending": False,
        }

    if intent == "other":
        _check_codex_base_auth(d, ctx)
        if seen_turn is None:
            db.execute(
                "INSERT INTO bot_turn_seen (owner, turn, intent, opened, label, at) VALUES (?, ?, 'other', 0, '', ?)",
                (who, ctx["turn"], now),
            )
            _prune_table(db, "bot_turn_seen")
        cur = _evaluate_saved_room(d, db, ctx)
        if cur is None:
            return None
        return _guide_active_payload(cur)

    if intent == "ambiguous":
        _check_codex_base_auth(d, ctx)
        cur_room = _evaluate_saved_room(d, db, ctx)
        if cur_room is not None:
            return _guide_active_payload(cur_room)
        return {
            "label": "",
            "note": "你说的是机器人模式。请选择“河狸工坊 Bot”，或直接说“打开河狸工坊 Bot”。",
            "on": False,
            "pending": False,
            "choice_required": True,
            "choices": [{"id": "beaver", "name": "河狸工坊 Bot"}],
        }

    # intent == "open"
    _, _, _, perm_sig, proj_dev, proj_ino, cur_rev = _check_codex_authorized(d, ctx)
    roster = _load_roster(d, ctx)
    lead_id = roster["lead"]["id"]
    cur_room = _evaluate_saved_room(d, db, ctx)
    panel_row = _load_panel_row(db, who)

    # Same-turn repeat ("同一回合重复不重开"): never issue or reset a ticket.
    if seen_turn is not None:
        _, was_opened, turn_label = seen_turn
        if (
            was_opened == 1
            and panel_row is not None
            and panel_row["owner"] == who
            and panel_row["ctx"]["turn"] == ctx["turn"]
            and _pending_is_live(d, panel_row, now)
        ):
            out: dict[str, Any] = {
                "label": panel_row["label"],
                "note": f"请在河狸工坊 Bot 面板核对短码 {panel_row['label']} 并完成成员选择（5 分钟内有效）。",
                "on": cur_room is not None,
                "pending": True,
                "busy": False,
                "expires": panel_row["expires_at"],
            }
            if cur_room is not None:
                out.update(
                    room=cur_room["room"],
                    selected=list(cur_room["selected"]),
                    mode=cur_room["mode"],
                    target=cur_room["target"],
                    epoch=cur_room["epoch"],
                )
            return out
        if cur_room is not None:
            payload = _guide_active_payload(cur_room)
            payload["busy"] = False
            return payload
        return {
            "label": "",
            "note": f"本轮开启请求（短码 {turn_label}）已结束，如需重新选择请在新一轮发送“打开 Bot 模式”。"
            if turn_label
            else "本轮开启请求已结束，如需重新选择请在新一轮发送“打开 Bot 模式”。",
            "on": False,
            "pending": False,
            "busy": False,
        }

    # Do not interrupt an already active chat or renew its authority.
    if cur_room is not None and panel_row is not None and panel_row["state"] == "saved":
        db.execute("INSERT INTO bot_turn_seen VALUES (?, ?, 'open', 0, ?, ?)",
                   (who, ctx["turn"], cur_room["label"], now))
        _prune_table(db, "bot_turn_seen")
        return dict(_guide_active_payload(cur_room), busy=False)

    prev_key = panel_row["key"] if panel_row is not None else ""
    if prev_key:
        _retire_key(db, prev_key, now)
    db.execute("DELETE FROM bot_choices WHERE owner = ?", (who,))
    key = _new_key(exclude=prev_key)
    label = cur_room["label"] if cur_room is not None else _new_label()
    while db.execute("SELECT 1 FROM bot_choices WHERE label = ?", (label,)).fetchone():
        label = _new_label()
    expires_at = now + TICKET_TTL_SEC

    db.execute(
        """INSERT INTO bot_choices (
            chosen, state, key, label, owner,
            host, grant_id, sid, project, model, turn, cid, instance,
            rev, lead_id, perm_sig, project_dev, project_ino,
            created_at, expires_at
        ) VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            _enc([m["id"] for m in roster["members"]]),
            key,
            label,
            who,
            ctx["host"],
            ctx["grant"],
            ctx["sid"],
            ctx["project"],
            ctx["model"],
            ctx["turn"],
            ctx["cid"],
            ctx["instance"],
            cur_rev,
            lead_id,
            perm_sig,
            proj_dev,
            proj_ino,
            now,
            expires_at,
        ),
    )
    db.execute(
        "INSERT INTO bot_turn_seen (owner, turn, intent, opened, label, at) VALUES (?, ?, 'open', 1, ?, ?)",
        (who, ctx["turn"], label, now),
    )
    _prune_table(db, "bot_turn_seen")

    res: dict[str, Any] = {
        "label": label,
        "note": f"请在河狸工坊 Bot 面板核对短码 {label} 并完成成员选择（5 分钟内有效）。",
        "on": cur_room is not None,
        "pending": True,
        "busy": False,
        "expires": expires_at,
    }
    if cur_room is not None:
        res.update(
            room=cur_room["room"],
            selected=list(cur_room["selected"]),
            mode=cur_room["mode"],
            target=cur_room["target"],
            epoch=cur_room["epoch"],
        )
    return res


def _no_ticket_view() -> dict[str, str]:
    return {"key": "", "note": NO_TICKET_NOTE}


def _validate_panel_envelope(a: Any) -> str:
    check(isinstance(a, dict), "面板参数须为对象")
    cmd = a.get("cmd")
    check(type(cmd) is str and cmd in _PANEL_CMD_KEYS, "不支持的 Bot 面板操作")
    required = _PANEL_CMD_KEYS[cmd]
    allowed = required | _ENVELOPE_KEYS
    for k in a:
        check(type(k) is str and k in allowed, "面板请求包含未允许字段，不接受界面自报身份")
    check(required <= set(a), f"面板 {cmd} 缺少必要参数")
    if "id" in a:
        check(type(a["id"]) is int, "rpc id 须为整数")
    if "op" in a:
        check(type(a["op"]) is str and 0 < len(a["op"]) <= 64 and not _has_ctl(a["op"]), "rpc op 无效")
    return cmd


def _render_panel_view(d: dict[str, Any], db: Any, now: float, who: str | None = None) -> dict[str, Any]:
    panel_row = _load_panel_row(db, who)
    if panel_row is None:
        return _no_ticket_view()

    if panel_row["state"] == "pending":
        if now >= panel_row["expires_at"] or now < panel_row["created_at"] - 1.0:
            return _no_ticket_view()

    try:
        roster = _verify_record_standing(d, panel_row)
    except ValueError:
        return _no_ticket_view()

    room_row = _load_room_row(db, panel_row["owner"])
    if panel_row["state"] == "saved" and (room_row is None or not room_row["active"]):
        return _no_ticket_view()

    selected: list[str] = []
    mode = MODE_ON_DEMAND
    target = ""
    on = False

    if (
        room_row is not None
        and room_row["active"]
        and room_row["rev"] == panel_row["rev"]
        and room_row["lead_id"] == panel_row["lead_id"]
        and room_row["perm_sig"] == panel_row["perm_sig"]
        and room_row["project_dev"] == panel_row["project_dev"]
        and room_row["project_ino"] == panel_row["project_ino"]
    ):
        selected = list(room_row["selected"])
        mode = room_row["mode"]
        target = room_row["target"]
        try:
            cleaned_ids, _, _, _ = _validate_selection_fields(selected, mode, target, roster)
            _resolve_routes(d, panel_row["ctx"], cleaned_ids, check_batch=False)
            on = True
        except ValueError:
            on = False

    return {
        "key": panel_row["key"],
        "selecting": panel_row["state"] == "pending",
        "label": panel_row["label"],
        "lead": copy.deepcopy(roster["lead"]),
        "members": copy.deepcopy(roster["members"]),
        "unavailable": copy.deepcopy(roster["unavailable"]),
        "selected": selected,
        "mode": mode,
        "target": target,
        "on": on,
    }


def _require_valid_panel_key(db: Any, panel_row: dict[str, Any] | None, raw_key: Any, now: float) -> dict[str, Any]:
    check(type(raw_key) is str and _KEY_RE.fullmatch(raw_key) is not None, "选择票据无效")
    used = db.execute("SELECT 1 FROM bot_used_keys WHERE key_sha = ?", (_sha(raw_key),)).fetchone()
    check(used is None, "选择票据已轮换或已关闭，拒绝重放")
    check(panel_row is not None, "当前没有待处理的选择票据")
    check(secrets.compare_digest(raw_key, panel_row["key"]), "选择票据不匹配")
    if panel_row["state"] == "pending":
        check(
            now < panel_row["expires_at"] and now >= panel_row["created_at"] - 1.0,
            "选择票据已过期，请在原聊天重新说“打开 Bot 模式”",
        )
    return panel_row


def panel(d: dict[str, Any], db: Any, a: dict[str, Any]) -> dict[str, Any]:
    """Handle per-window Bot selection commands: `view`, `save`, and `close`."""
    _check_store_args(d, db)
    cmd = _validate_panel_envelope(a)
    ensure_tables(db)
    now = time.time()

    if cmd == "view":
        # Legacy callers may only receive an unambiguous choice.
        if db.execute("SELECT count(*) FROM bot_choices WHERE state='saved' OR expires_at>?", (now,)).fetchone()[0] > 1:
            return _no_ticket_view()
        return _render_panel_view(d, db, now)
    if cmd == "windows":
        # A public short code only selects a row for display. Mutations still
        # require that row's rotating key and a fresh authorization check.
        focus = a["focus"]
        check(isinstance(focus, str) and (not focus or
              (len(focus) == 6 and all(ch in _LABEL_ALPHABET for ch in focus))), "聊天短码无效")
        options = []
        matches = {}
        for owner, code, host, status in db.execute(
            "SELECT owner,label,host,state FROM bot_choices WHERE state='saved' OR expires_at>? ORDER BY created_at DESC", (now,)
        ).fetchall():
            view = _render_panel_view(d, db, now, owner)
            if not view.get("key"):
                continue
            matches[code] = view
            options.append(dict(label=code, host=host, selecting=status=="pending"))
        result = matches.get(focus)
        if not focus and len(options) == 1:
            result = matches[options[0]["label"]]
        if not result:
            result = _no_ticket_view()
            if options:
                result["note"] = "请按原聊天提示的短码选择聊天。"
        return dict(result, windows=options)

    raw = a.get("key")
    check(type(raw) is str and _KEY_RE.fullmatch(raw) is not None, "选择票据无效")
    panel_row = _require_valid_panel_key(db, _load_panel_row(db, ticket=raw), raw, now)
    room_row = _load_room_row(db, panel_row["owner"])
    if panel_row["state"] == "saved":
        check(room_row is not None and room_row["active"], "该聊天的 Bot 模式已关闭，请重新开启")

    roster = _verify_record_standing(d, panel_row)

    if cmd == "close":
        _retire_key(db, panel_row["key"], now)
        db.execute("UPDATE bot_rooms SET active = 0, updated_at = ? WHERE owner = ?", (now, panel_row["owner"]))
        db.execute("DELETE FROM bot_choices WHERE owner = ?", (panel_row["owner"],))
        return _no_ticket_view()

    # cmd == "save"
    cleaned_ids, mode, target, _ = _validate_selection_fields(
        a.get("selected"), a.get("mode"), a.get("target"), roster
    )
    _resolve_routes(d, panel_row["ctx"], cleaned_ids)

    same_collab = (
        room_row is not None
        and room_row["active"]
        and room_row["rev"] == panel_row["rev"]
        and room_row["lead_id"] == panel_row["lead_id"]
        and room_row["perm_sig"] == panel_row["perm_sig"]
        and room_row["project_dev"] == panel_row["project_dev"]
        and room_row["project_ino"] == panel_row["project_ino"]
        and all(room_row["ctx"][k] == panel_row["ctx"][k] for k in ("host", "grant", "sid", "project", "model"))
    )
    if same_collab and room_row is not None:
        room_id = room_row["room"]
        epoch = room_row["epoch"] + 1
        created_at = room_row["created_at"]
    else:
        room_id = _new_room_id()
        epoch = 1
        created_at = now

    new_key = _new_key(exclude=panel_row["key"])
    _retire_key(db, panel_row["key"], now)
    ctx = panel_row["ctx"]

    db.execute(
        """INSERT OR REPLACE INTO bot_rooms (
            owner, room, label, active, selected_json, mode, target, epoch,
            host, grant_id, sid, project, model, turn, cid, instance,
            rev, lead_id, perm_sig, project_dev, project_ino,
            created_at, updated_at
        ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            panel_row["owner"],
            room_id,
            panel_row["label"],
            _enc(cleaned_ids),
            mode,
            target,
            epoch,
            ctx["host"],
            ctx["grant"],
            ctx["sid"],
            ctx["project"],
            ctx["model"],
            ctx["turn"],
            ctx["cid"],
            ctx["instance"],
            panel_row["rev"],
            panel_row["lead_id"],
            panel_row["perm_sig"],
            panel_row["project_dev"],
            panel_row["project_ino"],
            created_at,
            now,
        ),
    )
    db.execute(
        "UPDATE bot_choices SET state = 'saved', key = ?, expires_at = 0.0 WHERE owner = ?",
        (new_key, panel_row["owner"]),
    )

    return {
        "key": new_key,
        "label": panel_row["label"],
        "lead": copy.deepcopy(roster["lead"]),
        "members": copy.deepcopy(roster["members"]),
        "unavailable": copy.deepcopy(roster["unavailable"]),
        "selected": list(cleaned_ids),
        "mode": mode,
        "target": target,
        "on": True,
    }


def current(d: dict[str, Any], db: Any, x: dict[str, Any]) -> dict[str, Any] | None:
    """Return the verified saved Bot room for window `x`, or `None` if inactive or invalidated."""
    _check_store_args(d, db)
    ctx = _validate_x(x, require_text=False, is_guide=False)
    if ctx is None:
        return None

    ensure_tables(db)
    req_rev = x.get("rev") if "rev" in x else None
    return _evaluate_saved_room(d, db, ctx, req_rev=req_rev)


def bound_room(d, db, x):
    """Only for receipts and existing reservations. Never grants new dispatch rights."""
    ctx = _validate_x(x, require_text=False, is_guide=False)
    if not ctx:
        return None
    ensure_tables(db)
    rec = _load_room_row(db, beaver_live.owner(ctx))
    if not rec or not rec["active"]:
        return None
    _, _, team, sig, dev, ino, rev = _check_codex_authorized(d, ctx)
    if (sig,dev,ino,rev) != tuple(rec[k] for k in ("perm_sig","project_dev","project_ino","rev")):
        return None
    if "modelRoles" not in team and not team["order"] and team["r"][1] == -1:
        return None
    if any(ctx[k] != rec["ctx"][k] for k in ("host","grant","project","sid","model")):
        return None
    return rec
