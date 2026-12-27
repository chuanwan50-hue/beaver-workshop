"""Internal verified Bot-room window handoff primitives (`offer` and `claim`).

Operates exclusively on `bot_session`'s real SQLite tables (`bot_rooms`,
`bot_choices`, `bot_used_keys`) plus `bot_handoff_tickets` (storing ONLY SHA-256
ticket digests, never plaintext tickets or raw user chat messages).

Both `source` and `destination` must be Codex `x` dicts independently verified
by the trusted host adapter — never model-reported `sid` or arbitrary new-window
claims. Never opens sockets, never deletes files, and never mutates ordinary
division-of-labor settings or job history in `d` / `beaver`.

Public API:
- `offer(d, db, source, destination, *, decisions=(), todos=()) -> str`
- `claim(d, db, destination, ticket) -> dict[str, Any]`
- `ensure_tables(db) -> None`
"""

from __future__ import annotations

import contextlib
import copy
import json
import re
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import check  # noqa: E402
import beaver_live  # noqa: E402
import bot_session  # noqa: E402

HANDOFF_TTL_SEC = 300.0

_BUSY_TIMEOUT_SEC = 6.0
_MAX_ITEMS = 64
_MAX_ITEM_CHARS = 500
_TICKET_PREFIX = "bho-"
_TICKET_RE = re.compile(r"\Abho-[0-9a-f]{64}\Z", re.ASCII)
_DENY_RE = re.compile(beaver_live.DENY)
_IDENTITY_FIELDS: tuple[str, ...] = ("host", "grant", "sid", "project", "model")
_EXTRA_FORBIDDEN_ARGS_KEYS: frozenset[str] = frozenset(
    {
        "ticket",
        "source",
        "destination",
        "from_sid",
        "to_sid",
        "source_sid",
        "target_sid",
        "destination_sid",
        "epoch",
    }
)

__all__ = [
    "HANDOFF_TTL_SEC",
    "claim",
    "ensure_tables",
    "offer",
]


@contextlib.contextmanager
def _atomic_immediate(db: Any) -> Any:
    check(
        db is not None and hasattr(db, "execute") and hasattr(db, "in_transaction"),
        "数据库连接无效",
    )
    if db.in_transaction:
        sp = "bho_" + secrets.token_hex(6)
        db.execute(f"SAVEPOINT {sp}")
        try:
            yield
            db.execute(f"RELEASE SAVEPOINT {sp}")
        except BaseException:
            db.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            db.execute(f"RELEASE SAVEPOINT {sp}")
            raise
    else:
        deadline = time.monotonic() + _BUSY_TIMEOUT_SEC
        while True:
            try:
                db.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" in msg or "busy" in msg) and time.monotonic() < deadline:
                    time.sleep(0.01)
                    continue
                raise ValueError("数据库繁忙，请稍后重试") from None
        try:
            yield
            db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise


def ensure_tables(db: Any) -> None:
    bot_session.ensure_tables(db)
    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_handoff_tickets (
            ticket_sha TEXT PRIMARY KEY,
            used INTEGER NOT NULL CHECK (used IN (0, 1)),
            room TEXT NOT NULL,
            src_owner TEXT NOT NULL,
            epoch INTEGER NOT NULL CHECK (epoch >= 1),
            src_host TEXT NOT NULL,
            src_grant_id TEXT NOT NULL,
            src_sid TEXT NOT NULL,
            src_project TEXT NOT NULL,
            src_model TEXT NOT NULL,
            dst_owner TEXT NOT NULL,
            dst_host TEXT NOT NULL,
            dst_grant_id TEXT NOT NULL,
            dst_sid TEXT NOT NULL,
            dst_project TEXT NOT NULL,
            dst_model TEXT NOT NULL,
            rev INTEGER NOT NULL,
            lead_id TEXT NOT NULL,
            perm_sig TEXT NOT NULL,
            project_dev INTEGER NOT NULL,
            project_ino INTEGER NOT NULL,
            state_sha TEXT NOT NULL,
            decisions_json TEXT NOT NULL,
            todos_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            used_at REAL NOT NULL
        )"""
    )


def _new_ticket(db: Any) -> tuple[str, str]:
    while True:
        raw = _TICKET_PREFIX + secrets.token_hex(32)
        sha = bot_session._sha(raw)
        exists = db.execute(
            "SELECT 1 FROM bot_handoff_tickets WHERE ticket_sha = ?",
            (sha,),
        ).fetchone()
        if exists is None:
            return raw, sha


def _validate_codex_x(d: dict[str, Any], x: Any, label: str) -> dict[str, str]:
    check(isinstance(x, dict), f"{label}凭据无效")
    if "args" in x and x["args"] is not None:
        raw_args = x["args"]
        check(isinstance(raw_args, dict), "工具参数格式无效")
        for ak in raw_args:
            check(
                type(ak) is str and ak not in _EXTRA_FORBIDDEN_ARGS_KEYS,
                "不能接受模型自报身份或交接参数",
            )
    ctx = bot_session._validate_x(x, require_text=False, is_guide=False)
    check(ctx is not None and ctx.get("host") == "codex", "仅支持 Codex 原窗交接")
    if "rev" in x and x["rev"] is not None:
        check(x["rev"] == d.get("rev"), "分工版本已变更，请重新核对")
    return ctx


def _clean_items(raw: Any, label: str) -> list[str]:
    check(isinstance(raw, (list, tuple)), f"{label}须为列表或元组")
    check(len(raw) <= _MAX_ITEMS, f"{label}条目过多")
    out: list[str] = []
    for item in raw:
        if type(item) is str:
            text = item
            approved = True
        elif (
            isinstance(item, dict)
            and "text" in item
            and (("approved" in item) ^ ("share" in item))
            and set(item) <= {"id", "text", "approved", "share"}
        ):
            if "id" in item:
                iid = item["id"]
                check(
                    type(iid) is str and 0 < len(iid.strip()) <= 64 and not bot_session._has_ctl(iid),
                    f"{label}标识无效",
                )
            flag = item["approved"] if "approved" in item else item["share"]
            check(type(flag) is bool, f"{label}许可标记无效")
            text = item["text"]
            approved = flag
        else:
            raise ValueError(f"{label}条目格式无效")

        check(type(text) is str and not bot_session._has_ctl(text), f"{label}内容无效")
        cleaned = text.strip()
        check(0 < len(cleaned) <= _MAX_ITEM_CHARS, f"{label}长度无效")
        if not approved:
            continue
        check(_DENY_RE.search(cleaned) is None, f"{label}含受限内容，禁止交接")
        if cleaned not in out:
            out.append(cleaned)
    return out


def _verify_handoff_party(
    d: dict[str, Any], ctx: dict[str, str]
) -> tuple[str, int, int, int, dict[str, Any]]:
    _, p, t, perm_sig, proj_dev, proj_ino, cur_rev = bot_session._check_codex_authorized(d, ctx)
    check(bool(t["flags"][4]) and bool(p.get("handoff")), "未开启或未获准交接权限")
    roster = bot_session._load_roster(d, ctx)
    return perm_sig, proj_dev, proj_ino, cur_rev, roster


def _room_state_sha(room_row: dict[str, Any]) -> str:
    return bot_session._sha(
        {
            "owner": room_row["owner"],
            "room": room_row["room"],
            "label": room_row["label"],
            "active": bool(room_row["active"]),
            "selected": list(room_row["selected"]),
            "mode": room_row["mode"],
            "target": room_row["target"],
            "epoch": room_row["epoch"],
            "identity": {k: room_row["ctx"][k] for k in _IDENTITY_FIELDS},
            "rev": room_row["rev"],
            "lead_id": room_row["lead_id"],
            "perm_sig": room_row["perm_sig"],
            "project_dev": room_row["project_dev"],
            "project_ino": room_row["project_ino"],
        }
    )


def _load_ticket_row(db: Any, ticket_sha: str) -> dict[str, Any] | None:
    row = db.execute(
        """SELECT ticket_sha, used, room, src_owner, epoch,
                  src_host, src_grant_id, src_sid, src_project, src_model,
                  dst_owner, dst_host, dst_grant_id, dst_sid, dst_project, dst_model,
                  rev, lead_id, perm_sig, project_dev, project_ino,
                  state_sha, decisions_json, todos_json,
                  created_at, expires_at, used_at
           FROM bot_handoff_tickets WHERE ticket_sha = ?""",
        (ticket_sha,),
    ).fetchone()
    if row is None:
        return None
    return {
        "ticket_sha": row[0],
        "used": bool(row[1]),
        "room": row[2],
        "src_owner": row[3],
        "epoch": row[4],
        "src_ctx": {
            "host": row[5],
            "grant": row[6],
            "sid": row[7],
            "project": row[8],
            "model": row[9],
        },
        "dst_owner": row[10],
        "dst_ctx": {
            "host": row[11],
            "grant": row[12],
            "sid": row[13],
            "project": row[14],
            "model": row[15],
        },
        "rev": row[16],
        "lead_id": row[17],
        "perm_sig": row[18],
        "project_dev": row[19],
        "project_ino": row[20],
        "state_sha": row[21],
        "decisions_json": row[22],
        "todos_json": row[23],
        "created_at": row[24],
        "expires_at": row[25],
        "used_at": row[26],
    }


def offer(
    d: dict[str, Any],
    db: Any,
    source: dict[str, Any],
    destination: dict[str, Any],
    *,
    decisions: Any = (),
    todos: Any = (),
) -> str:
    """Issue a short-lived, single-use handoff ticket from `source` to `destination`."""
    bot_session._check_store_args(d, db)
    src_ctx = _validate_codex_x(d, source, "源窗口")
    dst_ctx = _validate_codex_x(d, destination, "目标窗口")
    clean_decisions = _clean_items(decisions, "决定")
    clean_todos = _clean_items(todos, "待办")

    src_owner = beaver_live.owner(src_ctx)
    dst_owner = beaver_live.owner(dst_ctx)
    check(src_ctx["sid"] != dst_ctx["sid"] and src_owner != dst_owner, "目标窗口不能与源窗口相同")
    check(src_ctx["grant"] == dst_ctx["grant"], "源窗口与目标窗口须使用同一授权")
    check(src_ctx["project"] == dst_ctx["project"], "源窗口与目标窗口须属于同一已登记项目")
    check(src_ctx["model"] == dst_ctx["model"], "源窗口与目标窗口主导型号不一致")

    with _atomic_immediate(db):
        ensure_tables(db)
        now = time.time()

        src_perm_sig, src_dev, src_ino, cur_rev, src_roster = _verify_handoff_party(d, src_ctx)
        dst_perm_sig, dst_dev, dst_ino, dst_rev, dst_roster = _verify_handoff_party(d, dst_ctx)
        check(cur_rev == dst_rev and (src_dev, src_ino) == (dst_dev, dst_ino), "项目或分工状态不一致")
        check(src_perm_sig == dst_perm_sig, "源窗口与目标窗口有效权限不一致")
        check(src_roster["lead"]["id"] == dst_roster["lead"]["id"], "源窗口与目标窗口主导不一致")

        src_room_row = bot_session._load_room_row(db, src_owner)
        check(src_room_row is not None and src_room_row["active"], "源窗口未持有活动 Bot 房间")
        src_cur = bot_session.current(d, db, src_ctx)
        check(
            src_cur is not None
            and src_cur["room"] == src_room_row["room"]
            and src_cur["epoch"] == src_room_row["epoch"],
            "源窗口 Bot 房间已失效或成员不可用",
        )
        bot_session._validate_selection_fields(
            src_room_row["selected"],
            src_room_row["mode"],
            src_room_row["target"],
            dst_roster,
        )
        bot_session._resolve_routes(d, dst_ctx, src_cur["selected"], check_batch=False)

        dst_active = db.execute("SELECT active FROM bot_rooms WHERE owner = ?", (dst_owner,)).fetchone()
        check(dst_active is None or dst_active[0] == 0, "目标窗口已有活动 Bot 房间")
        check(bot_session.current(d, db, dst_ctx) is None, "目标窗口已有活动 Bot 房间")

        db.execute(
            "UPDATE bot_handoff_tickets "
            "SET used = 1, used_at = ?, decisions_json = '[]', todos_json = '[]' "
            "WHERE used = 0 AND (src_owner = ? OR room = ?)",
            (now, src_owner, src_room_row["room"]),
        )

        raw_ticket, ticket_sha = _new_ticket(db)
        expires_at = now + HANDOFF_TTL_SEC
        state_sha = _room_state_sha(src_room_row)

        db.execute(
            """INSERT INTO bot_handoff_tickets (
                ticket_sha, used, room, src_owner, epoch,
                src_host, src_grant_id, src_sid, src_project, src_model,
                dst_owner, dst_host, dst_grant_id, dst_sid, dst_project, dst_model,
                rev, lead_id, perm_sig, project_dev, project_ino,
                state_sha, decisions_json, todos_json,
                created_at, expires_at, used_at
            ) VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0)""",
            (
                ticket_sha,
                src_room_row["room"],
                src_owner,
                src_room_row["epoch"],
                src_ctx["host"],
                src_ctx["grant"],
                src_ctx["sid"],
                src_ctx["project"],
                src_ctx["model"],
                dst_owner,
                dst_ctx["host"],
                dst_ctx["grant"],
                dst_ctx["sid"],
                dst_ctx["project"],
                dst_ctx["model"],
                cur_rev,
                src_roster["lead"]["id"],
                src_perm_sig,
                src_dev,
                src_ino,
                state_sha,
                bot_session._enc(clean_decisions),
                bot_session._enc(clean_todos),
                now,
                expires_at,
            ),
        )
        bot_session._prune_table(db, "bot_handoff_tickets")
        return raw_ticket


def claim(
    d: dict[str, Any],
    db: Any,
    destination: dict[str, Any],
    ticket: str,
) -> dict[str, Any]:
    """Atomically claim a handoff `ticket` from the verified `destination` window."""
    bot_session._check_store_args(d, db)
    dst_ctx = _validate_codex_x(d, destination, "目标窗口")
    check(type(ticket) is str and _TICKET_RE.fullmatch(ticket) is not None, "交接票据无效")
    ticket_sha = bot_session._sha(ticket)
    dst_owner = beaver_live.owner(dst_ctx)

    with _atomic_immediate(db):
        ensure_tables(db)
        now = time.time()

        trow = _load_ticket_row(db, ticket_sha)
        check(trow is not None, "交接票据不存在或无效")
        check(secrets.compare_digest(trow["ticket_sha"], ticket_sha), "交接票据不匹配")
        check(not trow["used"], "交接票据已使用或已失效，不允许重复接手")
        check(
            now < trow["expires_at"] and now >= trow["created_at"] - 1.0,
            "交接票据已过期",
        )

        check(secrets.compare_digest(dst_owner, trow["dst_owner"]), "仅允许目标窗口确认接手")
        for field in _IDENTITY_FIELDS:
            check(dst_ctx[field] == trow["dst_ctx"][field], "目标窗口绑定身份不匹配")
        check(
            dst_owner != trow["src_owner"] and dst_ctx["sid"] != trow["src_ctx"]["sid"],
            "目标窗口不能与源窗口相同",
        )
        for shared_field in ("host", "grant", "project", "model"):
            check(trow["src_ctx"][shared_field] == dst_ctx[shared_field], "交接项目或授权不一致")

        src_room_row = bot_session._load_room_row(db, trow["src_owner"])
        check(src_room_row is not None and src_room_row["active"], "源窗口 Bot 模式已关闭，凭据不可用")
        check(beaver_live.owner(src_room_row["ctx"]) == trow["src_owner"], "源窗口所有权校验失败")
        for field in _IDENTITY_FIELDS:
            check(src_room_row["ctx"][field] == trow["src_ctx"][field], "源窗口绑定身份已变更")
        check(
            src_room_row["room"] == trow["room"]
            and src_room_row["epoch"] == trow["epoch"]
            and secrets.compare_digest(_room_state_sha(src_room_row), trow["state_sha"]),
            "源窗口房间状态已变化，请重新发起交接",
        )

        src_perm_sig, src_dev, src_ino, src_rev, src_roster = _verify_handoff_party(d, src_room_row["ctx"])
        dst_perm_sig, dst_dev, dst_ino, dst_rev, dst_roster = _verify_handoff_party(d, dst_ctx)
        check(src_rev == trow["rev"] and dst_rev == trow["rev"], "分工版本已变更")
        check(
            (src_dev, src_ino) == (trow["project_dev"], trow["project_ino"]) == (dst_dev, dst_ino),
            "项目目录已变更",
        )
        check(
            src_perm_sig == trow["perm_sig"] and dst_perm_sig == trow["perm_sig"],
            "有效协作权限已变更",
        )
        check(
            src_roster["lead"]["id"] == trow["lead_id"] and dst_roster["lead"]["id"] == trow["lead_id"],
            "当前主导已变更",
        )

        src_cur = bot_session.current(d, db, src_room_row["ctx"])
        check(
            src_cur is not None
            and src_cur["room"] == trow["room"]
            and src_cur["epoch"] == trow["epoch"],
            "源窗口 Bot 房间已失效或成员不可用",
        )
        cleaned_ids, _, _, _ = bot_session._validate_selection_fields(
            src_room_row["selected"],
            src_room_row["mode"],
            src_room_row["target"],
            dst_roster,
        )
        bot_session._resolve_routes(d, dst_ctx, cleaned_ids, check_batch=False)

        dst_active = db.execute("SELECT active FROM bot_rooms WHERE owner = ?", (dst_owner,)).fetchone()
        check(dst_active is None or dst_active[0] == 0, "目标窗口已有活动 Bot 房间，不能覆盖")
        check(bot_session.current(d, db, dst_ctx) is None, "目标窗口已有活动 Bot 房间，不能覆盖")

        try:
            raw_dec = json.loads(trow["decisions_json"])
            raw_todo = json.loads(trow["todos_json"])
        except (json.JSONDecodeError, ValueError):
            raise ValueError("交接摘要记录损坏") from None
        decisions = _clean_items(raw_dec, "决定")
        todos = _clean_items(raw_todo, "待办")

        cur_t = db.execute(
            "UPDATE bot_handoff_tickets "
            "SET used = 1, used_at = ?, decisions_json = '[]', todos_json = '[]' "
            "WHERE ticket_sha = ? AND used = 0",
            (now, ticket_sha),
        )
        check(cur_t.rowcount == 1, "交接票据已使用或已失效，不允许重复接手")
        db.execute(
            "UPDATE bot_handoff_tickets "
            "SET used = 1, used_at = ?, decisions_json = '[]', todos_json = '[]' "
            "WHERE used = 0 AND (room = ? OR src_owner = ? OR dst_owner = ?)",
            (now, trow["room"], trow["src_owner"], dst_owner),
        )

        db.execute("DELETE FROM bot_rooms WHERE owner = ? AND active = 0", (dst_owner,))

        new_epoch = trow["epoch"] + 1
        cur_r = db.execute(
            """UPDATE bot_rooms
               SET owner = ?,
                   epoch = ?,
                   host = ?,
                   grant_id = ?,
                   sid = ?,
                   project = ?,
                   model = ?,
                   turn = ?,
                   cid = ?,
                   instance = ?,
                   updated_at = ?
               WHERE owner = ? AND active = 1 AND room = ? AND epoch = ?""",
            (
                dst_owner,
                new_epoch,
                dst_ctx["host"],
                dst_ctx["grant"],
                dst_ctx["sid"],
                dst_ctx["project"],
                dst_ctx["model"],
                dst_ctx["turn"],
                dst_ctx["cid"],
                dst_ctx["instance"],
                now,
                trow["src_owner"],
                trow["room"],
                trow["epoch"],
            ),
        )
        check(cur_r.rowcount == 1, "源窗口房间状态在交接时已变化")

        # Keep the saved per-model effort in the same transaction as room ownership.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v3_choice'").fetchone():
            key=(trow["room"],new_epoch)
            check(not db.execute("SELECT 1 FROM v3_choice WHERE room=? AND epoch=?",key).fetchone(),
                  "新房间已有其他档位记录，未交接")
            db.execute("INSERT INTO v3_choice(room,epoch,body) SELECT room,?,body FROM v3_choice WHERE room=? AND epoch=?",
                       (new_epoch,trow["room"],trow["epoch"]))

        for owner in (trow["src_owner"], dst_owner):
            panel_row = bot_session._load_panel_row(db, owner)
            if panel_row is not None:
                bot_session._retire_key(db, panel_row["key"], now)
                db.execute("DELETE FROM bot_choices WHERE owner = ?", (owner,))

        transferred = bot_session.current(d, db, dst_ctx)
        check(
            transferred is not None
            and transferred["room"] == trow["room"]
            and transferred["owner"] == dst_owner
            and transferred["epoch"] == new_epoch,
            "交接后房间状态核验未通过",
        )

        return {
            "room": transferred["room"],
            "owner": transferred["owner"],
            "label": transferred["label"],
            "selected": list(transferred["selected"]),
            "mode": transferred["mode"],
            "target": transferred["target"],
            "epoch": transferred["epoch"],
            "rev": transferred["rev"],
            "lead": copy.deepcopy(transferred["lead"]),
            "members": copy.deepcopy(transferred["members"]),
            "decisions": decisions,
            "todos": todos,
        }
