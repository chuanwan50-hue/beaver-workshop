"""Read-only, redacted projection from legion.sqlite3's beaver table for jobs.js."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
import math
import os
import time
from pathlib import Path
import re
import sqlite3
from typing import Any

DB_NAME = "legion.sqlite3"
MAX_ROWS = 200
STEP_LABELS = ("交出", "收件", "完整原答", "主导验收", "原窗显示")

REDACTED_PROJECT = "项目已隐藏"
REDACTED_CHAT = "会话已隐藏"
DEFAULT_TITLE = "帮手工单"

_MIN_UNIX_TS = 0.0
_MAX_UNIX_TS = 4_102_444_800.0  # 2100-01-01T00:00:00Z
_MAX_SLOT = 9999

_HEX_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_WORKER_KIND_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
_MODEL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,79}(?:/[A-Za-z0-9][A-Za-z0-9._:@-]{0,79})?$"
)

_ALLOW_SERVED_STATUSES = frozenset({"received", "accepted", "rejected", "replaced", "manual", "held"})

_StepSpec = tuple[str, str]
_StatusSpec = tuple[str, str, tuple[_StepSpec, ...]]

_STATUS_SPECS: dict[str, _StatusSpec] = {
    "pending": (
        "wait",
        "已预占",
        (
            ("unknown", "已预占本地记录，交出结果尚未核实。"),
            ("none", "交出尚未核实，暂未到收件阶段。"),
            ("none", "暂未记录到完整原答。"),
            ("none", "尚未到主导验收阶段。"),
            ("none", "尚未到原窗显示核对阶段。"),
        ),
    ),
    "unknown": (
        "sent",
        "可能已发待核",
        (
            ("unknown", "可能已发出，交出结果待核实。"),
            ("unknown", "交出尚未核实，是否已收件待核。"),
            ("none", "暂未核实到完整原答，原件不在此展示。"),
            ("none", "尚未到主导验收阶段。"),
            ("none", "尚未到原窗显示核对阶段。"),
        ),
    ),
    "received": (
        "wait",
        "待验收",
        (
            ("ok", "已记录任务交出。"),
            ("ok", "已收到回件。"),
            ("ok", "已记录完整原答，正文已脱敏不在此展示。"),
            ("wait", "已收到回件，等待主导验收。"),
            ("none", "尚未完成主导验收，暂未核对原窗显示。"),
        ),
    ),
    "accepted": (
        "done",
        "已验收",
        (
            ("ok", "已记录任务交出。"),
            ("ok", "已收到回件。"),
            ("ok", "已记录完整原答，正文已脱敏不在此展示。"),
            ("ok", "已记录主导验收依据，依据原文已脱敏不在此展示。"),
            ("unknown", "原窗是否已显示尚未核实，请以原聊天为准。"),
        ),
    ),
    "replaced": (
        "ended",
        "已接续",
        (
            ("unknown", "原单已结束并由新单接续，本视图仅保留脱敏记录。"),
            ("none", "原单已结束，不再等待此单收件。"),
            ("none", "原单已结束，请以接续新单为准。"),
            ("none", "原单已结束，不在此单完成验收。"),
            ("none", "原单已结束，请查看接续新单。"),
        ),
    ),
    "manual": (
        "wait",
        "待本人确认",
        (
            ("unknown", "此单待本人确认，请回到原聊天核对交出状态。"),
            ("unknown", "请回到原聊天核实是否已有回件。"),
            ("unknown", "未核实完整原答，请回到原聊天查看。"),
        ),
    ),
    "held": (
        "stop",
        "已暂停",
        (
            ("unknown", "此单已暂停或失权，仅保留脱敏记录，交出状态未核实，不含原文。"),
            ("none", "此单已暂停或失权，不再推进收件。"),
            ("none", "已暂停或失权，不展示任何原文。"),
            ("none", "已暂停或失权，暂不推进验收。"),
            ("none", "已暂停或失权，原窗显示未核对。"),
        ),
    ),
}

_UNKNOWN_SPEC: _StatusSpec = (
    "lost",
    "状态未知",
    (
        ("unknown", "记录状态未识别，交出状态未核实。"),
        ("unknown", "记录状态未识别，收件状态未核实。"),
        ("unknown", "记录状态未识别，原件不在此展示。"),
        ("unknown", "记录状态未识别，验收状态未核实。"),
        ("unknown", "记录状态未识别，原窗显示未核实。"),
    ),
)

_SQL_HAS_TABLE = (
    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'beaver' LIMIT 1"
)

_SQL_SELECT_ROWS = """
SELECT id, body
FROM beaver
WHERE typeof(body) = 'text'
  AND json_valid(body)
  AND json_type(body, '$') = 'object'
ORDER BY
  CASE
    WHEN json_type(body, '$.at') IN ('integer', 'real')
     AND json_extract(body, '$.at') BETWEEN -1e15 AND 1e15
    THEN 1
    ELSE 0
  END DESC,
  CASE
    WHEN json_type(body, '$.at') IN ('integer', 'real')
     AND json_extract(body, '$.at') BETWEEN -1e15 AND 1e15
    THEN json_extract(body, '$.at')
    ELSE 0
  END DESC,
  id DESC
LIMIT ?
"""


def _safe_id(raw: Any) -> str:
    if isinstance(raw, str) and _HEX_ID_RE.fullmatch(raw):
        return raw
    return ""


def _safe_title(raw_kind: Any, raw_slot: Any) -> str:
    parts = [DEFAULT_TITLE]
    if isinstance(raw_kind, str) and _WORKER_KIND_RE.fullmatch(raw_kind):
        parts.append(raw_kind)
    if (
        isinstance(raw_slot, int)
        and not isinstance(raw_slot, bool)
        and 0 <= raw_slot <= _MAX_SLOT
    ):
        parts.append(f"槽位 {raw_slot}")
    return " · ".join(parts)


def _safe_model(raw: Any) -> str:
    if isinstance(raw, str) and ".." not in raw and _MODEL_RE.fullmatch(raw):
        return raw
    return ""


def _format_time(raw_at: Any) -> str:
    if not isinstance(raw_at, (int, float)) or isinstance(raw_at, bool):
        return ""
    ts = float(raw_at)
    if not math.isfinite(ts) or not (_MIN_UNIX_TS <= ts <= _MAX_UNIX_TS):
        return ""
    try:
        return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


def _build_steps(spec_steps: tuple[_StepSpec, ...]) -> list[dict[str, str]]:
    return [
        {"label": label, "state": state, "note": note}
        for label, (state, note) in zip(STEP_LABELS[:len(spec_steps)], spec_steps, strict=True)
    ]


def _check_windows_process(pid):
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000, False, pid)
    if not handle: raise OSError()
    try:
        if kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 258: raise OSError()
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def pending_note(body: dict[str, Any]) -> tuple[bool, str]:
    """Process visibility is only a hint. Never settle a reservation from a PID."""
    pid = body.get("dispatchPid")
    at = body.get("at")
    window = 5900 if body.get("watchSeconds") == 5900 else 120
    if (type(pid) is int and 0 < pid < 2**31 and type(at) in (int, float)
            and 0 <= time.time() - at < window):
        try:
            os.kill(pid, 0) if os.name == "posix" else _check_windows_process(pid)
        except (OSError, ValueError):
            pass
        else:
            return True, "仍可见同号进程，尚未收到完整答复。请在原聊天查原单，勿重发。"
    return False, "无法确认原执行进程，未收到完整答复。保留原单和并发占用，请核对原单，勿重发。"


def _receipt_matches(conn, row_id, body):
    """Compare the reservation and the actual handoff in the same read snapshot."""
    request = _safe_id(body.get("requestId"))
    if (not request or not _safe_id(row_id) or body.get("frozenV3")
            or row_id != body.get("id") or row_id != body.get("partId")
            or body.get("dispatchPhase") != "received"):
        return False
    try:
        seals = conn.execute(
            """SELECT d.seal FROM dispatch_v4 AS d JOIN handoff_v4 AS h
               ON d.part=h.part AND d.seal=h.seal
               WHERE d.part=? AND d.request=? AND d.phase='received' LIMIT 2""",
            (row_id, request),
        ).fetchall()
    except sqlite3.OperationalError:
        return False  # Older ledgers lack handoff evidence.
    return len(seals) == 1 and isinstance(seals[0][0], str) and bool(re.fullmatch("[a-f0-9]{64}", seals[0][0]))


def _receipt_steps(body, matched):
    steps = _build_steps(_STATUS_SPECS["manual"][2])
    diag, reply = body.get("diag"), body.get("reply")
    received = matched and isinstance(diag, dict) and (
        diag.get("category"), diag.get("code"), diag.get("stage"), diag.get("finish_reason")
    ) == ("ok", "complete", "parse", "stop")
    complete = (received and isinstance(reply, dict) and _safe_model(body.get("model"))
                and reply.get("model") == body["model"] and isinstance(reply.get("id"), str)
                and reply["id"].strip() and isinstance(reply.get("text"), str) and reply["text"].strip())
    for i, verified in enumerate((matched, received, complete)):
        if verified:
            steps[i]["state"], steps[i]["note"] = _STATUS_SPECS["received"][2][i]
    return steps, bool(complete)


def _review_steps(body, matched):
    steps, complete = _receipt_steps(body, matched)
    at, claim, basis = body.get("at"), body.get("claimedAt"), body.get("basis")
    claimed = (complete and type(at) in (int, float) and type(claim) in (int, float)
               and 0 < at <= claim <= time.time())
    checked = complete and isinstance(basis, str) and 5 <= len(basis.strip()) <= 1600
    if body.get("status") == "rejected":
        from beaver_live import token
        if not (checked and body.get("repaired") is True and _safe_id(body.get("parent"))
                and body.get("reviewDigest") == token(body["reply"]["text"])):
            return None
        return steps + [
            dict(label="返工未通过", state="ok", note="已记录主导不通过的依据，请在原聊天查原件和具体理由。"),
            dict(label="原窗显示", state="unknown", note="实际显示请以原聊天为准。"),
        ]
    steps.extend([
        dict(label="原窗领取", state="ok" if claimed else "unknown",
             note="已记录原聊天领取原答。实际显示需另行核对。" if claimed else "未核实原窗领取记录。"),
        dict(label="主导核对依据", state="ok" if checked else "unknown",
             note="主导已提交核对依据，内容仅留原窗。" if checked else "未核实主导提交的核对依据。"),
        dict(label="原窗显示", state="unknown", note="领取记录不能证明实际显示，请以原聊天为准。"),
        dict(label="本人确认", state="wait", note="仍待本人确认，主导提交核对依据后也不会自动通过。"),
    ])
    return steps


def _map_row(row_id: Any, body: dict[str, Any], *, matched: bool = False) -> dict[str, Any]:
    raw_status = body.get("status")
    status = raw_status if isinstance(raw_status, str) else ""
    kind, phase, spec_steps = _STATUS_SPECS.get(status, _UNKNOWN_SPEC)

    served = ""
    if status in _ALLOW_SERVED_STATUSES:
        reply = body.get("reply")
        if isinstance(reply, dict):
            served = _safe_model(reply.get("model"))

    if status in ("manual", "rejected"):
        steps = _review_steps(body, matched)
        if status == "rejected":
            if steps:
                kind, phase = "ended", "返工未通过"
            else:
                kind, phase, served, steps = "lost", "返工结论待核", "", _build_steps(_UNKNOWN_SPEC[2])
    else:
        steps = _build_steps(spec_steps)
    if status == "pending":
        visible, steps[2]["note"] = pending_note(body)
        if visible:
            kind, phase = "running", "处理中 · 交出待核"
        if body.get("dispatchPhase")=="reserved":
            phase="已预占 · 交出待核"
        if body.get("dispatchPhase")=="possible":
            phase="可能已发 · 保留占用"
    if status == "received":
        phase="原窗已领取 · 待验收" if body.get("claimedAt") else ("返工已回 · 待核对" if body.get("repaired") else "已存待取")
    if body.get("frozenV3"):
        phase="迁前封存 · 仅核原单"
    if status == "unknown" and isinstance(body.get("diag"), dict):
        from beaver_live import safe_diag
        diag = safe_diag(body["diag"])
        label = {"timeout":"请求超时","network":"连接中断","incomplete":"回件不完整",
                 "invalid_response":"回件格式或身份不符","config":"连接配置无效",
                 "limit":"超出请求或回件限制","error":"接口未正常返回"}.get(diag["category"],"结果未核实")
        if "finish_reason" in diag: label += " · 结束标记 " + diag["finish_reason"]
        if "http_status" in diag: label += " · HTTP " + str(diag["http_status"])
        steps[2]["note"] = label + "。请先查原单，不要重发。"
    return {
        "id": _safe_id(row_id),
        "kind": kind,
        "phase": phase,
        "title": _safe_title(body.get("kind"), body.get("slot")),
        "project": REDACTED_PROJECT,
        "chat": REDACTED_CHAT,
        "time": _format_time(body.get("at")),
        "model": _safe_model(body.get("model")),
        "served": served,
        "canCancel": False,
        "steps": steps,
    }


def project(home: Path) -> list[dict[str, Any]]:
    """Read up to 200 recent beaver rows from home/legion.sqlite3 as redacted jobs."""
    db_path = Path(home) / DB_NAME
    if not db_path.is_file():
        return []

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        if conn.execute(_SQL_HAS_TABLE).fetchone() is None:
            return []
        rows = conn.execute(_SQL_SELECT_ROWS, (MAX_ROWS,)).fetchall()

        items: list[dict[str, Any]] = []
        for row_id, body_text in rows:
            try:
                body = json.loads(body_text)
            except (TypeError, ValueError):
                continue
            if not isinstance(body, dict):
                continue
            matched = body.get("status") in ("manual", "rejected") and _receipt_matches(conn, row_id, body)
            items.append(_map_row(row_id, body, matched=matched))
        return items
