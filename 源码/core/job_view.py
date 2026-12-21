"""Pure, read-only panel projection for legion.store() dictionaries."""

from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
import math
import re
from typing import Any

__all__ = ["project", "KINDS", "STEP_LABELS", "STEP_STATES"]

KINDS = frozenset({"running", "wait", "done", "lost", "stop", "sent", "ended"})
STEP_LABELS = ("交出", "收件", "完整原答", "主导验收", "原窗显示")
STEP_STATES = frozenset({"ok", "wait", "unknown", "none"})

_JOB_KINDS = frozenset({"work", "review", "blind", "critic"})
_HETERO_KINDS = frozenset({"blind", "critic"})
_RETURNED = frozenset({"已完成", "异构未核实"})
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_SAFE_RESTRICTED_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,179}$")
_WIN_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_MAX_TS = 253402300800.0  # 9999-12-31T24:00:00Z
_MAX_SCAN_NODES = 32768

_PRIMARY_TS_FIELDS = (
    "start",
    "requestedAt",
    "releasedAt",
    "takenAt",
    "receivedAt",
    "end",
    "assessedAt",
    "acceptedAt",
    "resolvedAt",
)
_ALL_TS_FIELDS = (*_PRIMARY_TS_FIELDS, "lastProgressAt")

_FAMILY_RULES = (
    ("gpt", "gpt|o[134]|codex"),
    ("claude", "claude"),
    ("gemini", "gemini"),
    ("glm", "glm|zhipu"),
    ("deepseek", "deepseek"),
    ("kimi", "kimi|moonshot"),
    ("qwen", "qwen"),
    ("grok", "grok"),
    ("minimax", "minimax"),
)

_GLOBAL_KEYS = ("globalOwner", "globalGrant", "globalTurn", "globalRequest", "requestModel")
_CHAT_LINK_KEYS = ("projectGrant", "chatGen", "chatOwner", "chatKey")
_FLOW_KEYS = ("flow", "flowId", "step", "stepId")
_PLAN_KEYS = ("project", "projectId", "part", "partId", "plan", "planId")
_OTHER_OWNER_KEYS = (
    "owner",
    "ownerId",
    "owner_id",
    "userId",
    "user_id",
    "tenantId",
    "tenant_id",
    "accountId",
    "account_id",
    "workspace",
    "workspaceId",
    "clientId",
    "chatId",
    "chat",
    "conversationId",
    "conversation_id",
    "threadId",
    "thread_id",
    "sessionId",
    "session_id",
    "session",
    "originSession",
    "sourceSession",
    "nativeSid",
    "nativeProject",
    "nativeSource",
    "origin",
    "originWindow",
    "sourceWindow",
    "windowId",
    "channel",
    "external",
    "externalId",
    "remote",
    "host",
    "scope",
    "scopeVersion",
    "grant",
    "grantId",
    "delegated",
    "managed",
    "scheduled",
    "scheduleId",
    "cron",
    "automation",
    "sourceType",
    "toolMode",
    "toolName",
    "destination",
    "mcp",
    "bridge",
)
_EXTERNAL_CHAT_ID_KEYS = (
    "owner",
    "ownerId",
    "owner_id",
    "threadId",
    "thread_id",
    "sessionId",
    "session_id",
    "conversationId",
    "conversation_id",
    "chatId",
    "nativeSid",
    "windowId",
    "originWindow",
    "sourceWindow",
    "externalId",
    "clientId",
    "channel",
    "origin",
)

_PRIVACY_TRUTHY_KEYS = (
    "private",
    "isPrivate",
    "is_private",
    "sensitive",
    "confidential",
    "restricted",
    "redacted",
    "secret",
    "localOnly",
    "local_only",
    "noShare",
    "no_share",
    "doNotShare",
    "do_not_share",
    "masked",
    "hidden",
    "sealed",
    "internal",
    "pii",
    "hasPrivate",
    "has_private",
    "containsPrivate",
    "contains_private",
    "privateRows",
    "privacyMarkers",
    "redactions",
)
_PRIVACY_LEVEL_KEYS = ("privacy", "classification", "sensitivity", "privacyLevel", "privacy_level")
_PRIVACY_SAFE_LEVELS = frozenset({"", "none", "normal", "public", "low", "open", "false", "0"})
_SAFE_VISIBILITIES = frozenset({"", "default", "normal", "local", "public", "panel"})
_SHARE_KEYS = ("share", "shareable", "allowShare", "allow_share")
_PRIVACY_TAG_RE = re.compile(
    r"(?:private|privacy|secret|sensitive|confidential|restricted|internal|pii|"
    r"私密|隐私|机密|敏感|脱敏|禁发)",
    re.I,
)

_SECRET_KEY_NAMES = frozenset(
    {
        "key",
        "apikey",
        "api_key",
        "token",
        "accesstoken",
        "access_token",
        "refreshtoken",
        "refresh_token",
        "secret",
        "secretkey",
        "secret_key",
        "password",
        "passwd",
        "auth",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "grant",
        "globalgrant",
        "projectgrant",
        "chatgen",
        "chatkey",
        "globalkey",
        "leadlaunch",
        "hostsig",
        "probesig",
        "routesig",
        "codexleadsig",
        "timinggrant",
        "extensionscope",
        "nativesid",
        "nativesource",
        "globalowner",
        "globalturn",
        "globalrequest",
        "chatowner",
        "jobowner",
        "threadid",
        "thread_id",
        "sessionid",
        "session_id",
        "session",
        "receiptid",
        "acceptanceref",
        "callid",
        "cid",
        "interruptkey",
        "lastturn",
    }
)
_PATH_KEY_NAMES = frozenset(
    {
        "folder",
        "profile",
        "path",
        "root",
        "isolatedroot",
        "hostendpoint",
        "nativeproject",
        "output",
        "cwd",
        "workdir",
        "workspace",
        "endpoint",
        "url",
        "project",
    }
)
_CREDENTIAL_RES = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}\b"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|password)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{8,}"
    ),
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _as_int(value: Any) -> int | None:
    return value if type(value) is int else None


def _is_valid_utf8(text: str) -> bool:
    try:
        text.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _has_ctrl(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _nonempty_str(value: Any) -> str:
    if isinstance(value, str):
        s = value.strip()
        if s and _is_valid_utf8(s):
            return s
    return ""


def _clean_id(value: Any) -> str:
    if isinstance(value, str) and value.strip() and not _has_ctrl(value) and _is_valid_utf8(value):
        return value
    return ""


def _strict_nonempty_str(value: Any) -> bool:
    return (
        type(value) is str
        and bool(value)
        and value == value.strip()
        and not _has_ctrl(value)
        and _is_valid_utf8(value)
    )


def _const_eq_str(a: str, b: str) -> bool:
    if not (_is_valid_utf8(a) and _is_valid_utf8(b)):
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _has_marker(mapping: dict[str, Any], key: str) -> bool:
    if key not in mapping:
        return False
    val = mapping[key]
    if val is None or val is False:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    return bool(val)


def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _alias(namespace: str, raw: Any) -> str:
    if isinstance(raw, str):
        payload = raw
    else:
        try:
            payload = json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            payload = repr(raw)
    return _sha256_str(f"job-view:{namespace}:v1\x00{payload}")[:6]


def _family(model: str) -> str:
    s = model.lower().removeprefix("custom-local:").split("/")[-1]
    for fam, rx in _FAMILY_RULES:
        if re.match(r"^(?:" + rx + r")(?:[0-9_.:-]|$)", s):
            return fam
    return "unknown"


def _format_local_time(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


def _valid_ts(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value) and 0 < value < _MAX_TS:
        fval = float(value)
        if _format_local_time(fval):
            return fval
    return None


def _is_path_or_url(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    if s.startswith(("/", "~", "\\", "file://", "http://", "https://")):
        return True
    if _WIN_PATH_RE.match(s):
        return True
    return "://" in s or "\\" in s


def _collect_sensitive(d: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    secrets_set: set[str] = set()
    paths_set: set[str] = set()
    visited: set[int] = set()
    def _record_scalar(key: Any, val: Any) -> None:
        if not isinstance(key, str) or not isinstance(val, str) or not _is_valid_utf8(val):
            return
        kl = key.lower()
        vs = val.strip()
        if kl in _SECRET_KEY_NAMES and len(vs) >= 6:
            secrets_set.add(vs)
        if kl in _PATH_KEY_NAMES and len(vs) >= 4 and _is_path_or_url(vs):
            trimmed = vs.rstrip("/\\")
            paths_set.add(trimmed if len(trimmed) >= 4 else vs)

    for tk, tv in d.items():
        if isinstance(tv, str):
            _record_scalar(tk, tv)

    priority_keys = ("chatLink", "globalLink", "isolatedOpenCode", "sources", "flows", "jobs")
    stack: list[Any] = [d]
    for pk in reversed(priority_keys):
        if pk in d and isinstance(d[pk], (dict, list, tuple)):
            stack.append(d[pk])
    nodes = 0
    while stack and nodes < _MAX_SCAN_NODES:
        cur = stack.pop()
        oid = id(cur)
        if oid in visited:
            continue
        visited.add(oid)
        nodes += 1
        if isinstance(cur, dict):
            for k, v in cur.items():
                if isinstance(v, str):
                    _record_scalar(k, v)
                elif isinstance(v, (dict, list, tuple)):
                    if isinstance(v, dict) and k in ("nativeFinal", "nativeDisplay", "stampTurns", "runCalls"):
                        keys_to_mask = (
                            ("final", "source", "grant", "plan", "question", "material", "sid")
                            if k == "nativeFinal"
                            else ("sid", "source", "sha")
                            if k == "nativeDisplay"
                            else None
                        )
                        for nk, nv in v.items():
                            if (
                                isinstance(nv, str)
                                and _is_valid_utf8(nv)
                                and (keys_to_mask is None or nk in keys_to_mask)
                            ):
                                nvs = nv.strip()
                                if len(nvs) >= 6:
                                    secrets_set.add(nvs)
                    stack.append(v)
        elif isinstance(cur, (list, tuple)):
            for item in cur:
                if isinstance(item, (dict, list, tuple)):
                    stack.append(item)
    return tuple(secrets_set), tuple(paths_set)


def _contains_sensitive(
    text: str,
    exact_secrets: tuple[str, ...],
    exact_paths: tuple[str, ...],
) -> bool:
    if not text:
        return False
    for tok in exact_secrets:
        if tok in text:
            return True
    for path in exact_paths:
        if path in text:
            return True
    return any(rx.search(text) is not None for rx in _CREDENTIAL_RES)


def _sanitize_model(
    value: Any,
    exact_secrets: tuple[str, ...],
    exact_paths: tuple[str, ...],
    *,
    restricted: bool = False,
) -> str:
    if not isinstance(value, str) or not _is_valid_utf8(value):
        return ""
    s = value.strip()
    if not s or len(s) > 200 or _has_ctrl(s):
        return ""
    if _is_path_or_url(s) or ".." in s:
        return ""
    if restricted and _SAFE_RESTRICTED_MODEL_RE.fullmatch(s) is None:
        return ""
    if _contains_sensitive(s, exact_secrets, exact_paths):
        return ""
    return s


def _has_privacy_marker(mapping: dict[str, Any]) -> bool:
    if any(_has_marker(mapping, k) for k in _PRIVACY_TRUTHY_KEYS):
        return True
    for k in _SHARE_KEYS:
        if k in mapping and mapping[k] is not True:
            return True
    if "visibility" in mapping:
        vis = mapping["visibility"]
        if vis is not None:
            if not isinstance(vis, str) or vis.strip().lower() not in _SAFE_VISIBILITIES:
                return True
    for k in _PRIVACY_LEVEL_KEYS:
        if k not in mapping:
            continue
        val = mapping[k]
        if val is None or val is False:
            continue
        if isinstance(val, str):
            if val.strip().lower() not in _PRIVACY_SAFE_LEVELS:
                return True
        elif bool(val):
            return True
    for k in ("tags", "labels", "flags"):
        raw = mapping.get(k)
        if isinstance(raw, (list, tuple, set)):
            for item in raw:
                if isinstance(item, str) and _PRIVACY_TAG_RE.search(item):
                    return True
        elif isinstance(raw, str) and _PRIVACY_TAG_RE.search(raw):
            return True
    return False


def _verify_receipt(job: dict[str, Any]) -> tuple[str, str]:
    """Return (state, answer) where state is 'ok', 'missing', or 'mismatch'."""
    raw_receipt = job.get("receipt")
    has_receipt = "receipt" in job and raw_receipt not in (None, "")
    raw_answer = job.get("answer")
    if not has_receipt:
        return "missing", ""
    if not isinstance(raw_receipt, str) or not _is_valid_utf8(raw_receipt):
        return "mismatch", ""
    if _HEX64_RE.fullmatch(raw_receipt) is None:
        return "mismatch", ""
    if not isinstance(raw_answer, str) or not raw_answer.strip() or not _is_valid_utf8(raw_answer):
        return "mismatch", ""
    expected = hashlib.sha256(raw_answer.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(expected, raw_receipt):
        return "mismatch", ""
    return "ok", raw_answer


def _verify_native_display(
    job: dict[str, Any],
    jid: str,
    flow: dict[str, Any] | None,
    flow_id: str,
    flows: dict[str, dict[str, Any]],
    step: str,
    flow_acc: dict[str, Any] | None,
    raw_receipt: str,
    verified_answer: str,
    flow_delivered: bool,
    d_rev: int | None,
    by_id: dict[str, dict[str, Any]],
) -> str:
    """Return 'missing', 'ok', or 'invalid' for host-written flow['nativeDisplay']."""
    if flow is None or "nativeDisplay" not in flow or flow["nativeDisplay"] is None:
        return "missing"
    raw_nd = flow["nativeDisplay"]
    if type(raw_nd) is not dict:
        return "invalid"

    exact_flow_id = job.get("flow")
    exact_jid = job.get("id")
    exact_receipt = job.get("receipt")
    if (
        not _strict_nonempty_str(exact_flow_id)
        or exact_flow_id != flow_id
        or flows.get(exact_flow_id) is not flow
        or ("id" in flow and (type(flow["id"]) is not str or flow["id"] != exact_flow_id))
        or not _strict_nonempty_str(exact_jid)
        or exact_jid != jid
        or not _strict_nonempty_str(exact_receipt)
        or not _strict_nonempty_str(raw_receipt)
        or not _const_eq_str(exact_receipt, raw_receipt)
    ):
        return "invalid"

    native_sid = flow.get("nativeSid")
    native_source = flow.get("nativeSource")
    native_final = flow.get("nativeFinal")
    if (
        not _strict_nonempty_str(native_sid)
        or not _strict_nonempty_str(native_source)
        or type(native_final) is not dict
    ):
        return "invalid"
    final_sha = native_final.get("final")
    if not _strict_nonempty_str(final_sha):
        return "invalid"

    if "ended" in native_final and native_final["ended"] is not True:
        return "invalid"
    if "source" in native_final and (
        type(native_final["source"]) is not str or native_final["source"] != native_source
    ):
        return "invalid"
    if "plan" in native_final and (
        type(native_final["plan"]) is not str or native_final["plan"] != exact_flow_id
    ):
        return "invalid"
    if "sid" in native_final and (
        type(native_final["sid"]) is not str or native_final["sid"] != native_sid
    ):
        return "invalid"
    if "project" in native_final:
        native_project = flow.get("nativeProject")
        if (
            not _strict_nonempty_str(native_project)
            or type(native_final["project"]) is not str
            or native_final["project"] != native_project
        ):
            return "invalid"
    if "grant" in native_final:
        f_grant = flow.get("grant")
        if (
            not _strict_nonempty_str(f_grant)
            or type(native_final["grant"]) is not str
            or not _const_eq_str(native_final["grant"], _sha256_str(f_grant))
        ):
            return "invalid"

    expected = {
        "sid": native_sid,
        "source": native_source,
        "job": exact_jid,
        "receipt": exact_receipt,
        "sha": final_sha,
    }
    if set(raw_nd.keys()) != set(expected.keys()):
        return "invalid"
    for key, exp_val in expected.items():
        got_val = raw_nd[key]
        if type(got_val) is not str or not _const_eq_str(got_val, exp_val):
            return "invalid"

    # Must match the accepted job, current flow binding, and recorded delivery.
    if (
        not _strict_nonempty_str(step)
        or type(job.get("step")) is not str
        or job["step"] != step
        or type(flow_acc) is not dict
        or type(flow_acc.get("job")) is not str
        or flow_acc["job"] != exact_jid
        or type(flow_acc.get("receipt")) is not str
        or not _const_eq_str(flow_acc["receipt"], exact_receipt)
    ):
        return "invalid"
    if d_rev is not None and _as_int(flow_acc.get("rule")) != d_rev:
        return "invalid"
    if "steps" in flow:
        steps_map = flow["steps"]
        sdef = steps_map.get(step) if isinstance(steps_map, dict) else None
        if not isinstance(sdef, dict) or sdef.get("category") == "merge":
            return "invalid"
    if "current" in flow:
        current_map = flow["current"]
        if (
            not isinstance(current_map, dict)
            or type(current_map.get(step)) is not str
            or current_map[step] != exact_jid
        ):
            return "invalid"

    cur_step_ver: int | None = None
    if "versions" in flow:
        versions_map = flow["versions"]
        if not isinstance(versions_map, dict):
            return "invalid"
        if step in versions_map:
            cur_step_ver = _as_int(versions_map[step])
            if cur_step_ver is None:
                return "invalid"
    acc_ver = _as_int(flow_acc.get("version"))
    if "version" in flow_acc and acc_ver is None:
        return "invalid"
    job_ver = _as_int(job.get("stepVersion"))
    if "stepVersion" in job and job["stepVersion"] is not None and job_ver is None:
        return "invalid"
    if cur_step_ver is not None:
        if (acc_ver is not None and acc_ver != cur_step_ver) or (
            job_ver is not None and job_ver != cur_step_ver
        ):
            return "invalid"
    if acc_ver is not None and job_ver is not None and acc_ver != job_ver:
        return "invalid"

    for j_key, f_key in (("globalOwner", "owner"), ("globalGrant", "grant"), ("requestModel", "model")):
        if j_key in job and f_key in flow:
            if type(job[j_key]) is not str or type(flow[f_key]) is not str or job[j_key] != flow[f_key]:
                return "invalid"
    if "leadEpoch" in job and "epoch" in flow:
        j_epoch = _as_int(job["leadEpoch"])
        f_epoch = _as_int(flow["epoch"])
        if j_epoch is None or j_epoch != f_epoch:
            return "invalid"

    if not flow_delivered:
        return "invalid"
    delivered = flow.get("delivered")
    if not isinstance(delivered, dict):
        return "invalid"
    if "revision" in flow:
        f_rev = _as_int(flow.get("revision"))
        if f_rev is None or _as_int(delivered.get("version")) != f_rev:
            return "invalid"
    d_sources = delivered.get("sources")
    d_src = d_sources.get(step) if isinstance(d_sources, dict) else None
    if (
        not isinstance(d_src, dict)
        or type(d_src.get("job")) is not str
        or d_src["job"] != exact_jid
        or type(d_src.get("receipt")) is not str
        or not _const_eq_str(d_src["receipt"], exact_receipt)
    ):
        return "invalid"
    if "version" in flow_acc and _as_int(d_src.get("version")) != acc_ver:
        return "invalid"
    if "rule" in flow_acc and _as_int(d_src.get("rule")) != _as_int(flow_acc["rule"]):
        return "invalid"
    if d_rev is not None and _as_int(d_src.get("rule")) != d_rev:
        return "invalid"

    if "rows" in delivered:
        d_rows_map = delivered["rows"]
        if not isinstance(d_rows_map, dict) or step not in d_rows_map or not isinstance(d_rows_map[step], list):
            return "invalid"
        try:
            parsed = json.loads(verified_answer)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list) and all(
            isinstance(r, dict) and isinstance(r.get("id"), str) for r in parsed
        ):
            expected_rows: list[Any] | None = list(parsed)
            retry_of = _clean_id(job.get("retryOf"))
            if retry_of:
                prior = by_id.get(retry_of)
                if isinstance(prior, dict) and "preserved" not in prior:
                    pass
                elif isinstance(prior, dict) and isinstance(prior.get("preserved"), list):
                    expected_rows = list(prior["preserved"]) + expected_rows
                else:
                    expected_rows = None
            if (
                expected_rows is not None
                and all(isinstance(r, dict) and isinstance(r.get("id"), str) for r in expected_rows)
                and sorted(expected_rows, key=lambda r: r["id"]) != d_rows_map[step]
            ):
                return "invalid"

    return "ok"


def _format_evidence(job: dict[str, Any]) -> str:
    base = job.get("evidence")
    base_str = base if isinstance(base, str) and _is_valid_utf8(base) else ""
    res = _as_dict(job.get("resolution"))
    if res and res.get("decision") in ("approve", "stop"):
        rev = res.get("evidence")
        rev_str = rev if isinstance(rev, str) and _is_valid_utf8(rev) else ""
        label = "补核通过" if res["decision"] == "approve" else "终止依据"
        if base_str and rev_str:
            return f"原缺口　{base_str}\n{label}　{rev_str}"
        if rev_str:
            return f"{label}　{rev_str}"
    return base_str


def _index_store(d: dict[str, Any]) -> dict[str, Any]:
    sources: dict[str, dict[str, Any]] = {}
    for item in _as_list(d.get("sources")):
        if isinstance(item, dict):
            sid = _clean_id(item.get("id"))
            if sid and sid not in sources:
                sources[sid] = item

    projects: dict[str, dict[str, Any]] = {}
    project_refs: dict[str, set[str]] = {}
    for item in _as_list(d.get("projects")):
        if not isinstance(item, dict):
            continue
        pid = _clean_id(item.get("id"))
        if pid and pid not in projects:
            projects[pid] = item
        for part in _as_list(item.get("parts")):
            if not isinstance(part, dict):
                continue
            pjob = _clean_id(part.get("job"))
            if pjob and pid:
                project_refs.setdefault(pjob, set()).add(pid)
            for att in _as_list(part.get("attempts")):
                ajob = _clean_id(att)
                if ajob and pid:
                    project_refs.setdefault(ajob, set()).add(pid)
        for src in _as_list(item.get("acceptedSources")):
            if isinstance(src, dict):
                sjob = _clean_id(src.get("job"))
                if sjob and pid:
                    project_refs.setdefault(sjob, set()).add(pid)

    raw_flows = _as_dict(d.get("flows"))
    flows: dict[str, dict[str, Any]] = {}
    flow_refs: dict[str, set[str]] = {}
    for fid, fval in raw_flows.items():
        if not isinstance(fid, str) or not fid.strip() or not isinstance(fval, dict):
            continue
        flows[fid] = fval
        for att in _as_list(fval.get("attempts")):
            if isinstance(att, dict):
                ajob = _clean_id(att.get("job"))
                if ajob:
                    flow_refs.setdefault(ajob, set()).add(fid)
        for cur_jid in _as_dict(fval.get("current")).values():
            cjob = _clean_id(cur_jid)
            if cjob:
                flow_refs.setdefault(cjob, set()).add(fid)
        for acc in _as_dict(fval.get("accepted")).values():
            if isinstance(acc, dict):
                ajob = _clean_id(acc.get("job"))
                if ajob:
                    flow_refs.setdefault(ajob, set()).add(fid)
        for dsrc in _as_dict(_as_dict(fval.get("delivered")).get("sources")).values():
            if isinstance(dsrc, dict):
                djob = _clean_id(dsrc.get("job"))
                if djob:
                    flow_refs.setdefault(djob, set()).add(fid)

    raw_cleared = _as_dict(d.get("clearedFlows"))
    cleared_flows = frozenset(k for k in raw_cleared if isinstance(k, str) and k.strip())

    chat_link = _as_dict(d.get("chatLink"))
    global_link = _as_dict(d.get("globalLink"))

    return {
        "sources": sources,
        "projects": projects,
        "project_refs": project_refs,
        "flows": flows,
        "flow_refs": flow_refs,
        "cleared_flows": cleared_flows,
        "chat_link": chat_link,
        "global_link": global_link,
        "isolated_opencode": _as_dict(d.get("isolatedOpenCode")),
        "rev": _as_int(d.get("rev")),
    }


def _direct_restricted(job: dict[str, Any], jid: str, idx: dict[str, Any]) -> bool:
    if job.get("probe") is True:
        return True
    if job.get("kind") not in _JOB_KINDS:
        return True
    if any(_has_marker(job, k) for k in (*_GLOBAL_KEYS, *_CHAT_LINK_KEYS, *_FLOW_KEYS, *_PLAN_KEYS, *_OTHER_OWNER_KEYS)):
        return True
    if _has_privacy_marker(job):
        return True
    chat_link = idx["chat_link"]
    if _clean_id(chat_link.get("job")) == jid:
        return True
    if jid in idx["flow_refs"] or jid in idx["project_refs"]:
        return True
    sid = _clean_id(job.get("source"))
    iso_cfg = idx["isolated_opencode"]
    if sid and iso_cfg and sid in (_clean_id(iso_cfg.get("workerSource")), _clean_id(iso_cfg.get("leadSource"))):
        return True
    if sid and sid in idx["sources"]:
        src = idx["sources"][sid]
        if (
            src.get("isolatedSim") is True
            or src.get("kind") in ("local_sim", "opencode")
            or src.get("destination") is not None
        ):
            return True
    raw_from = job.get("fromJobs")
    if raw_from is not None and raw_from != [] and not isinstance(raw_from, list):
        return True
    raw_retry = job.get("retryOf")
    if raw_retry not in (None, "") and not isinstance(raw_retry, str):
        return True
    return False


def _build_title(
    job: dict[str, Any],
    *,
    has_flow: bool,
    flow: dict[str, Any] | None,
    step: str,
    has_plan_project: bool,
    proj: dict[str, Any] | None,
) -> str:
    if job.get("probe") is True:
        return "配置验证"
    if has_flow:
        base = "计划执行"
        suffix = ""
        if flow is not None:
            steps_map = _as_dict(flow.get("steps"))
            step_def = _as_dict(steps_map.get(step)) if step else {}
            cat = step_def.get("category")
            if cat == "sort":
                base = "计划分类"
            elif cat == "review":
                base = "计划审阅"
            elif cat == "merge":
                base = "计划汇总"
            non_merge = sorted(
                k
                for k, v in steps_map.items()
                if isinstance(k, str) and isinstance(v, dict) and v.get("category") != "merge"
            )
            if step and len(non_merge) > 1 and step in non_merge:
                suffix = f" · 第 {non_merge.index(step) + 1} 步"
        title = base + suffix
    elif has_plan_project:
        title = "计划子项"
        if proj is not None:
            parts = [p for p in _as_list(proj.get("parts")) if isinstance(p, dict)]
            part_id = _nonempty_str(job.get("part"))
            if part_id and len(parts) > 1:
                for i, part in enumerate(parts):
                    if _nonempty_str(part.get("id")) == part_id:
                        title = f"计划子项 · 第 {i + 1} 项"
                        break
    else:
        jkind = job.get("kind")
        if jkind == "work":
            title = "同文对照执行" if job.get("comparison") is True else "文字执行"
        elif jkind == "review":
            title = "普通审阅"
        elif jkind == "critic":
            title = "合稿挑刺" if bool(_as_list(job.get("fromJobs"))) else "独立挑刺"
        elif jkind == "blind":
            title = "双盲独立稿"
        else:
            title = "未知类型任务"

    if _has_marker(job, "retryOf"):
        title += " · 返工"
    elif _has_marker(job, "replaces"):
        title += " · 补做"
    return title


def _extract_timestamps(job: dict[str, Any]) -> tuple[float | None, float]:
    res = _as_dict(job.get("resolution"))
    candidates: list[float] = []
    primary: float | None = None
    for field in _PRIMARY_TS_FIELDS:
        ts = _valid_ts(job.get(field))
        if ts is not None:
            if primary is None:
                primary = ts
            candidates.append(ts)
    for field in _ALL_TS_FIELDS:
        if field not in _PRIMARY_TS_FIELDS:
            ts = _valid_ts(job.get(field))
            if ts is not None:
                candidates.append(ts)
    res_ts = _valid_ts(res.get("assessedAt"))
    if res_ts is not None:
        if primary is None:
            primary = res_ts
        candidates.append(res_ts)
    return primary, (max(candidates) if candidates else 0.0)


def _step(label: str, state: str, note: str) -> dict[str, str]:
    return {"label": label, "state": state if state in STEP_STATES else "unknown", "note": note}


def _project_one(
    job: dict[str, Any],
    jid: str,
    *,
    restricted: bool,
    idx: dict[str, Any],
    exact_secrets: tuple[str, ...],
    exact_paths: tuple[str, ...],
    by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], float | None, float]:
    chat_link = idx["chat_link"]
    global_link = idx["global_link"]
    iso_cfg = idx["isolated_opencode"]
    d_rev = idx["rev"]
    jobs_by_id = by_id if by_id is not None else {}

    # Ownership & container context
    is_probe = job.get("probe") is True
    raw_flow_id = _nonempty_str(job.get("flow"))
    ref_flows = idx["flow_refs"].get(jid, set())
    flow_id = raw_flow_id or (next(iter(sorted(ref_flows))) if len(ref_flows) == 1 else "")
    has_flow = any(_has_marker(job, k) for k in _FLOW_KEYS) or bool(ref_flows)
    flow = idx["flows"].get(flow_id) if flow_id else None
    flow_cleared = bool(flow_id and flow_id in idx["cleared_flows"])
    step = _nonempty_str(job.get("step"))

    raw_proj_id = _nonempty_str(job.get("project"))
    ref_projects = idx["project_refs"].get(jid, set())
    proj_id = raw_proj_id or (next(iter(sorted(ref_projects))) if len(ref_projects) == 1 else "")
    has_plan_project = any(_has_marker(job, k) for k in _PLAN_KEYS) or bool(ref_projects)
    proj = idx["projects"].get(proj_id) if proj_id else None

    is_global = any(_has_marker(job, k) for k in _GLOBAL_KEYS)
    is_chat_link = any(_has_marker(job, k) for k in _CHAT_LINK_KEYS) or _clean_id(chat_link.get("job")) == jid
    is_other_owner = any(_has_marker(job, k) for k in _OTHER_OWNER_KEYS)
    project_grant = _nonempty_str(job.get("projectGrant")) or _nonempty_str(job.get("chatGen"))

    src_id = _clean_id(job.get("source"))
    src_obj = idx["sources"].get(src_id) if src_id else None
    is_opencode_source = bool(
        src_obj is not None
        and (src_obj.get("isolatedSim") is True or src_obj.get("kind") in ("local_sim", "opencode"))
    ) or bool(
        iso_cfg
        and src_id
        and src_id in (_clean_id(iso_cfg.get("workerSource")), _clean_id(iso_cfg.get("leadSource")))
    )
    gl_grant = _nonempty_str(global_link.get("grant"))
    j_grant = _nonempty_str(job.get("globalGrant"))
    f_grant = _nonempty_str(flow.get("grant")) if flow is not None else ""
    is_opencode_grant = bool(
        global_link.get("isolatedMode") == "opencode"
        and gl_grant
        and (j_grant == gl_grant or f_grant == gl_grant)
    )
    f_native_sid = _nonempty_str(flow.get("nativeSid")) if flow is not None else ""
    f_native_proj = _nonempty_str(flow.get("nativeProject")) if flow is not None else ""
    f_native_source = _nonempty_str(flow.get("nativeSource")) if flow is not None else ""
    f_cap_ver = _nonempty_str(_as_dict(flow.get("cap")).get("version")).lower() if flow is not None else ""
    is_opencode_flow = bool(
        f_native_sid
        or f_native_proj
        or f_native_source
        or (flow is not None and isinstance(flow.get("nativeFinal"), dict))
        or (flow is not None and isinstance(flow.get("nativeDisplay"), dict))
        or f_cap_ver.startswith("opencode")
        or is_opencode_grant
        or is_opencode_source
    )

    # Safe project alias
    if is_probe:
        project_alias = "系统"
    elif has_flow:
        f_proj_hash = _nonempty_str(flow.get("project")) if flow is not None else ""
        if f_proj_hash:
            proj_key = (
                f"{f_proj_hash}\x00{_sha256_str(f_native_proj)}"
                if f_native_proj and _sha256_str(f_native_proj) != f_proj_hash
                else f_proj_hash
            )
            project_alias = f"项目-{_alias('projhash', proj_key)}"
        elif f_native_proj:
            project_alias = f"项目-{_alias('projhash', _sha256_str(f_native_proj))}"
        elif flow_id:
            project_alias = f"{'隔离项目' if is_opencode_flow else '计划'}-{_alias('flow', flow_id)}"
        else:
            project_alias = "隔离项目" if is_opencode_flow else "计划项目"
    elif has_plan_project:
        project_alias = f"计划-{_alias('plan', proj_id)}" if proj_id else "计划项目"
    elif is_chat_link:
        cl_gen = _nonempty_str(chat_link.get("gen"))
        cl_folder = _nonempty_str(chat_link.get("folder"))
        cl_same_job = _clean_id(chat_link.get("job")) == jid and not (
            cl_gen and project_grant and cl_gen != project_grant
        )
        cl_same_gen = bool(cl_gen and project_grant and cl_gen == project_grant)
        if cl_folder and (cl_same_gen or cl_same_job):
            project_alias = f"项目-{_alias('projhash', _sha256_str(cl_folder))}"
        elif project_grant:
            project_alias = f"项目-{_alias('chatgen', project_grant)}"
        else:
            project_alias = "原窗项目"
    elif is_global:
        project_alias = "隔离项目" if is_opencode_flow else "全局协作"
    elif restricted:
        project_alias = "隔离项目" if is_opencode_flow else "受限项目"
    else:
        project_alias = "本地工坊"

    # Safe distinguishable chat alias
    if is_probe:
        chat_alias = "系统验证"
    elif has_flow:
        f_owner = _nonempty_str(flow.get("owner")) if flow is not None else ""
        j_owner = _nonempty_str(job.get("globalOwner"))
        owner_key = f_owner or j_owner
        if is_opencode_flow:
            chat_key = f"{owner_key}\x00{f_native_sid}" if owner_key and f_native_sid else (owner_key or f_native_sid)
            if chat_key:
                chat_alias = f"隔离原窗-{_alias('chat', chat_key)}"
            elif flow_id:
                chat_alias = f"隔离原窗-{_alias('flow', flow_id)}"
            else:
                chat_alias = "隔离原窗"
        elif owner_key:
            chat_alias = f"计划原窗-{_alias('chat', owner_key)}"
        elif flow_id:
            chat_alias = f"计划来源-{_alias('flow', flow_id)}"
        else:
            chat_alias = "计划来源"
    elif is_global:
        raw_go = job.get("globalOwner")
        gl_prefix = "隔离原窗" if is_opencode_flow else "全局原窗"
        if _has_marker(job, "globalOwner"):
            chat_alias = f"{gl_prefix}-{_alias('chat', raw_go)}"
        else:
            chat_alias = gl_prefix
    elif is_chat_link:
        cl_gen = _nonempty_str(chat_link.get("gen"))
        cl_job_owner = _nonempty_str(chat_link.get("jobOwner"))
        j_chat_owner = _nonempty_str(job.get("chatOwner"))
        if _clean_id(chat_link.get("job")) == jid and cl_job_owner and not (
            cl_gen and project_grant and cl_gen != project_grant
        ):
            chat_alias = f"项目原窗-{_alias('chat', cl_job_owner)}"
        elif j_chat_owner:
            chat_alias = f"项目原窗-{_alias('chat', j_chat_owner)}"
        elif project_grant:
            chat_alias = f"项目原窗-{_alias('chat', 'gen:' + project_grant)}"
        else:
            chat_alias = "项目原窗"
    elif is_other_owner:
        ext_key = next((job[k] for k in _EXTERNAL_CHAT_ID_KEYS if _has_marker(job, k)), None)
        if ext_key is not None:
            chat_alias = f"{'隔离原窗' if is_opencode_flow else '外部原窗'}-{_alias('chat', ext_key)}"
        else:
            chat_alias = "隔离原窗" if is_opencode_flow else "受限来源"
    elif has_plan_project:
        chat_alias = "本地计划"
    elif restricted:
        chat_alias = "隔离原窗" if is_opencode_flow else "受限来源"
    else:
        chat_alias = "本地工坊"

    primary_ts, latest_ts = _extract_timestamps(job)
    time_str = _format_local_time(primary_ts) if primary_ts is not None else ""

    raw_status = job.get("status")
    status = raw_status if isinstance(raw_status, str) else ""
    jkind = job.get("kind") if isinstance(job.get("kind"), str) else ""
    is_hetero_unverified = status == "异构未核实" or (jkind in _HETERO_KINDS and status == "已完成")

    model = _sanitize_model(job.get("model"), exact_secrets, exact_paths, restricted=restricted)
    served = _sanitize_model(job.get("served"), exact_secrets, exact_paths, restricted=restricted)

    has_released = _valid_ts(job.get("releasedAt")) is not None
    has_taken = _valid_ts(job.get("takenAt")) is not None
    has_received = _valid_ts(job.get("receivedAt")) is not None
    has_acceptance_ref = bool(_clean_id(job.get("acceptanceRef")))
    has_receipt_id = bool(_clean_id(job.get("receiptId")))
    has_acceptance_conflict = _has_marker(job, "acceptanceConflict")
    has_partial_reply = _has_marker(job, "partialReply")
    has_late_reply = _has_marker(job, "lateReply")
    has_unsaved_reply = _has_marker(job, "unsavedReply")

    model_family_conflict = bool(
        model and served and _family(model) != "unknown" and _family(served) != _family(model)
    )

    receipt_state, verified_answer = _verify_receipt(job)
    raw_receipt = job.get("receipt") if receipt_state == "ok" and isinstance(job.get("receipt"), str) else ""

    # Cross-check send markers & flow/project ownership conflicts
    send_conflict = False
    send_conflict_note = ""
    att_state = ""

    if len(ref_flows) > 1 or (raw_flow_id and ref_flows and raw_flow_id not in ref_flows):
        send_conflict = True
        send_conflict_note = "工单被多个计划引用，归属冲突"
    if len(ref_projects) > 1 or (raw_proj_id and ref_projects and raw_proj_id not in ref_projects):
        send_conflict = True
        send_conflict_note = "工单被多个计划子项引用，归属冲突"

    if not send_conflict and flow is not None:
        attempts = flow.get("attempts")
        if isinstance(attempts, list):
            matched = [a for a in attempts if isinstance(a, dict) and _clean_id(a.get("job")) == jid]
            if len(matched) > 1:
                send_conflict = True
                send_conflict_note = "计划存在重复的发送尝试记录"
            elif len(matched) == 1:
                att = matched[0]
                att_step = _nonempty_str(att.get("step"))
                if not step and att_step:
                    step = att_step
                raw_att_state = att.get("state")
                if raw_att_state not in ("reserved", "sent", "unsent"):
                    send_conflict = True
                    send_conflict_note = "计划发送标记异常"
                else:
                    att_state = raw_att_state
                    if step and att_step and att_step != step:
                        send_conflict = True
                        send_conflict_note = "计划尝试步骤与工单不符"
                    elif att_state == "sent" and not has_released:
                        send_conflict = True
                        send_conflict_note = "计划标记已发送，但工单缺少交出记录"
                    elif att_state == "reserved" and (
                        has_released
                        or has_taken
                        or has_received
                        or status in _RETURNED
                        or status in ("已终止", "已核查")
                    ):
                        send_conflict = True
                        send_conflict_note = "计划仍为预留，但工单已有后续记录"
                    elif att_state == "unsent" and (
                        has_released
                        or has_taken
                        or has_received
                        or status in _RETURNED
                        or status in ("运行中", "取消中")
                    ):
                        send_conflict = True
                        send_conflict_note = "计划标记未发送，但工单已有交出或执行记录"
        ext_map = _as_dict(flow.get("ext"))
        if not send_conflict and step and ext_map.get(step) == "sent" and (has_released or att_state == "sent"):
            send_conflict = True
            send_conflict_note = "原工具亦标记已派，存在重复发送冲突"

    title = _build_title(
        job,
        has_flow=has_flow,
        flow=flow,
        step=step,
        has_plan_project=has_plan_project,
        proj=proj,
    )

    # Flow & project acceptance/delivery consistency
    flow_withdrawn = bool(flow is not None and flow.get("withdrawn") is True)
    flow_stopped = bool(flow is not None and flow.get("stopped") is True)
    flow_receipt_conflict = False
    flow_accept_conflict = False
    is_superseded_in_flow = False
    is_stale_rule = False
    flow_delivered = False
    flow_acc: dict[str, Any] | None = None

    if flow is not None and step:
        accepted_map = flow.get("accepted")
        if isinstance(accepted_map, dict):
            raw_acc = accepted_map.get(step)
            if isinstance(raw_acc, dict):
                flow_acc = raw_acc
                if receipt_state == "ok" and _clean_id(flow_acc.get("job")) == jid:
                    acc_rcpt = flow_acc.get("receipt")
                    if isinstance(acc_rcpt, str) and acc_rcpt != raw_receipt:
                        flow_receipt_conflict = True
                    elif "receipt" in flow_acc and not isinstance(acc_rcpt, str):
                        flow_receipt_conflict = True
            elif raw_acc is not None:
                flow_accept_conflict = True

        current_map = flow.get("current")
        if isinstance(current_map, dict):
            cur_jid = _clean_id(current_map.get(step))
            if cur_jid and cur_jid != jid:
                is_superseded_in_flow = True
            elif step not in current_map:
                versions_map = _as_dict(flow.get("versions"))
                cur_ver = _as_int(versions_map.get(step))
                job_ver = _as_int(job.get("stepVersion"))
                if cur_ver is not None and job_ver is not None and cur_ver > job_ver:
                    is_superseded_in_flow = True

        delivered = flow.get("delivered")
        if isinstance(delivered, dict):
            d_sources = _as_dict(delivered.get("sources"))
            d_src = d_sources.get(step)
            if isinstance(d_src, dict) and receipt_state == "ok" and _clean_id(d_src.get("job")) == jid:
                if d_src.get("receipt") != raw_receipt:
                    flow_receipt_conflict = True

    project_receipt_conflict = False
    project_merged = False
    if proj is not None:
        p_ev = _nonempty_str(proj.get("evidence"))
        acc_sources = proj.get("acceptedSources")
        matched_in_sources = False
        if isinstance(acc_sources, list):
            for entry in acc_sources:
                if isinstance(entry, dict) and _clean_id(entry.get("job")) == jid and receipt_state == "ok":
                    if entry.get("receipt") != raw_receipt:
                        project_receipt_conflict = True
                    else:
                        matched_in_sources = True
        if p_ev and not project_receipt_conflict and (not isinstance(acc_sources, list) or matched_in_sources):
            project_merged = True

    # Inspect resolution & decision fields
    raw_res = job.get("resolution") if "resolution" in job else None
    has_resolution = raw_res not in (None, {})
    invalid_resolution = False
    accepted_via_approve = False
    stopped_via_resolution = False
    if has_resolution:
        if not isinstance(raw_res, dict):
            invalid_resolution = True
        else:
            rdec = raw_res.get("decision")
            if rdec == "approve":
                accepted_via_approve = True
            elif rdec == "stop":
                stopped_via_resolution = True
            else:
                invalid_resolution = True

    retry_job = _nonempty_str(job.get("retryJob"))
    raw_decision = job.get("decision")
    decision = raw_decision if isinstance(raw_decision, str) else ""
    invalid_decision = raw_decision not in (None, "") and decision not in ("accept", "rework")

    # Classify kind and phase
    is_accepted = False
    has_fatal_conflict = False
    kind = "lost"
    phase = "状态未知"
    # Delivery/display status for accepted jobs: 'unknown', 'wait', 'none', or ''
    display_state = "none"
    display_note = "尚未通过验收"

    global_revoked = bool(
        is_global
        and global_link
        and (
            global_link.get("on") is not True
            or (
                _nonempty_str(job.get("globalGrant"))
                and _nonempty_str(job.get("globalGrant")) != _nonempty_str(global_link.get("grant"))
            )
        )
    )

    flow_acc_claims_jid = flow_acc is not None and _clean_id(flow_acc.get("job")) == jid

    if flow_cleared:
        kind = "lost"
        phase = "原件已清，待核查"
        has_fatal_conflict = True
    elif status in ("运行中", "取消中", "已终止", "待核查", "已核查") and flow_acc_claims_jid:
        kind = "lost"
        phase = "计划验收不一致，待核查"
        has_fatal_conflict = True
    elif status == "运行中":
        if send_conflict:
            kind = "lost"
            phase = "发送标记冲突，待核查"
            has_fatal_conflict = True
        elif has_acceptance_conflict:
            kind = "running"
            phase = "已请求（接单冲突）"
        elif has_taken:
            kind = "running"
            phase = "已接单（型号冲突）" if model_family_conflict else "已接单"
        elif has_released:
            kind = "running"
            phase = "已请求"
        else:
            kind = "running"
            phase = "等待交接（授权已撤）" if flow_withdrawn else "等待交接"
    elif status == "取消中":
        if send_conflict:
            kind = "lost"
            phase = "发送标记冲突，待核查"
            has_fatal_conflict = True
        else:
            kind = "stop"
            phase = "取消中"
    elif status == "已终止":
        if send_conflict:
            kind = "lost"
            phase = "发送标记冲突，待核查"
            has_fatal_conflict = True
        else:
            kind = "stop"
            phase = "已终止"
    elif status == "待核查":
        kind = "lost"
        if send_conflict:
            phase = "发送标记冲突，待核查"
            has_fatal_conflict = True
        elif has_acceptance_conflict:
            phase = "接单冲突，待核查"
        elif has_unsaved_reply:
            phase = "待核查（未保存）"
        elif has_late_reply:
            phase = "待核查（有迟到回执）"
        elif has_partial_reply:
            phase = "待核查（中断残稿）"
        else:
            phase = "待核查"
    elif status == "已核查":
        if send_conflict:
            kind = "lost"
            phase = "发送标记冲突，待核查"
            has_fatal_conflict = True
        else:
            kind = "ended"
            phase = "已核查"
    elif status in _RETURNED:
        if send_conflict:
            kind = "lost"
            phase = "发送标记冲突，待核查"
            has_fatal_conflict = True
        elif has_acceptance_conflict:
            kind = "lost"
            phase = "接单冲突，待核查"
            has_fatal_conflict = True
        elif model_family_conflict:
            kind = "lost"
            phase = "型号不符，待核查"
            has_fatal_conflict = True
        elif receipt_state == "mismatch":
            kind = "lost"
            phase = "回执不符，待核查"
            has_fatal_conflict = True
        elif receipt_state == "missing":
            if has_received or has_resolution or raw_decision not in (None, ""):
                kind = "lost"
                phase = "回执缺失，待核查"
                has_fatal_conflict = True
            elif retry_job:
                kind = "ended"
                phase = "已返工派出"
                has_fatal_conflict = False
            else:
                kind = "ended"
                phase = "历史交回"
        elif flow_receipt_conflict or project_receipt_conflict:
            kind = "lost"
            phase = "计划回执冲突，待核查"
            has_fatal_conflict = True
        elif (
            flow_acc_claims_jid
            and not (accepted_via_approve or (not has_resolution and not retry_job and decision == "accept"))
        ):
            kind = "lost"
            phase = "计划验收不一致，待核查"
            has_fatal_conflict = True
        elif invalid_resolution or (not has_resolution and not retry_job and invalid_decision):
            kind = "lost"
            phase = "结论异常，待核查"
            has_fatal_conflict = True
        elif stopped_via_resolution:
            kind = "stop"
            phase = "已终止"
        elif not accepted_via_approve and retry_job:
            kind = "ended"
            phase = "已返工派出"
        elif accepted_via_approve or decision == "accept":
            # Check flow acceptance consistency if this is a current flow job
            if flow is not None and step and not is_superseded_in_flow:
                if flow_accept_conflict:
                    has_fatal_conflict = True
                elif flow_acc is not None:
                    if _clean_id(flow_acc.get("job")) != jid or flow_acc.get("receipt") != raw_receipt:
                        flow_accept_conflict = True
                        has_fatal_conflict = True
                    else:
                        acc_rule = _as_int(flow_acc.get("rule"))
                        if d_rev is not None and acc_rule is not None and acc_rule != d_rev:
                            is_stale_rule = True
                        elif d_rev is not None and "rule" in flow_acc and acc_rule is None:
                            flow_accept_conflict = True
                            has_fatal_conflict = True
                        else:
                            delivered = flow.get("delivered")
                            steps_map = _as_dict(flow.get("steps"))
                            all_acc = _as_dict(flow.get("accepted"))
                            any_flow_stale = d_rev is not None and any(
                                isinstance(av, dict)
                                and _as_dict(steps_map.get(ak)).get("category") != "merge"
                                and _as_int(av.get("rule")) is not None
                                and _as_int(av.get("rule")) != d_rev
                                for ak, av in all_acc.items()
                            )
                            if isinstance(delivered, dict) and not any_flow_stale:
                                f_rev = _as_int(flow.get("revision"))
                                d_ver = _as_int(delivered.get("version"))
                                d_src = _as_dict(delivered.get("sources")).get(step)
                                ver_ok = ("revision" not in flow) or (f_rev is not None and d_ver == f_rev)
                                cur_step_ver = _as_int(_as_dict(flow.get("versions")).get(step))
                                acc_ver = _as_int(flow_acc.get("version"))
                                job_ver = _as_int(job.get("stepVersion"))
                                step_ver_ok = cur_step_ver is None or (
                                    ("version" not in flow_acc or acc_ver == cur_step_ver)
                                    and (job_ver is None or job_ver == cur_step_ver)
                                )
                                src_ok = (
                                    isinstance(d_src, dict)
                                    and _clean_id(d_src.get("job")) == jid
                                    and d_src.get("receipt") == raw_receipt
                                    and (d_rev is None or "rule" not in d_src or _as_int(d_src.get("rule")) == d_rev)
                                    and (
                                        "rule" not in flow_acc
                                        or "rule" not in d_src
                                        or _as_int(d_src.get("rule")) == acc_rule
                                    )
                                    and (
                                        cur_step_ver is None
                                        or "version" not in d_src
                                        or _as_int(d_src.get("version")) == cur_step_ver
                                    )
                                    and (
                                        "version" not in flow_acc
                                        or "version" not in d_src
                                        or _as_int(d_src.get("version")) == acc_ver
                                    )
                                )
                                flow_delivered = ver_ok and step_ver_ok and src_ok
                elif isinstance(flow.get("accepted"), dict) and isinstance(flow.get("steps"), dict):
                    flow_accept_conflict = True
                    has_fatal_conflict = True

            if has_fatal_conflict:
                kind = "lost"
                phase = "计划验收不一致，待核查"
            elif is_superseded_in_flow:
                is_accepted = True
                kind = "ended"
                phase = "已替代"
            elif is_stale_rule:
                is_accepted = True
                kind = "wait"
                phase = "规则已变，待复核"
            else:
                is_accepted = True
                # 'delivered', 'deliverable', 'seen', 'notified', 'nativeFinal' alone,
                # and *_deliver MCP calls do not prove 原窗显示. Only a host-written
                # flow['nativeDisplay'] matching the exact protocol fields and consistent
                # with the accepted job and delivery upgrades the job to 'done' / 'ok'.
                if has_flow:
                    if flow is not None:
                        nd_state = _verify_native_display(
                            job,
                            jid,
                            flow,
                            flow_id,
                            idx["flows"],
                            step,
                            flow_acc,
                            raw_receipt,
                            verified_answer,
                            flow_delivered,
                            d_rev,
                            jobs_by_id,
                        )
                        if flow_delivered:
                            if nd_state == "ok":
                                kind = "done"
                                phase = (
                                    "已原窗显示（授权已撤）"
                                    if flow_withdrawn
                                    else "已原窗显示（计划已停）"
                                    if flow_stopped
                                    else "已原窗显示"
                                )
                                display_state = "ok"
                                display_note = "已核对原窗显示证据，与验收工单及交付一致"
                            else:
                                kind = "sent"
                                phase = (
                                    "已验收（授权已撤）"
                                    if flow_withdrawn
                                    else "已验收（计划已停）"
                                    if flow_stopped
                                    else "已验收"
                                )
                                display_state = "unknown"
                                display_note = (
                                    "计划已记录投递/取回，但无原窗显示证据"
                                    if nd_state == "missing"
                                    else "原窗显示证据不完整或与验收工单、交付不一致"
                                )
                        elif flow_withdrawn:
                            kind = "stop"
                            phase = "授权已撤"
                            if nd_state != "missing":
                                display_state = "unknown"
                                display_note = "存在原窗显示字段，但计划未完成一致交付"
                            else:
                                display_state = "none"
                                display_note = "授权已撤，计划未投递"
                        elif flow_stopped:
                            kind = "stop"
                            phase = "计划已停"
                            if nd_state != "missing":
                                display_state = "unknown"
                                display_note = "存在原窗显示字段，但计划未完成一致交付"
                            else:
                                display_state = "none"
                                display_note = "计划已停，尚未投递"
                        else:
                            kind = "wait"
                            phase = "已验收，待投递"
                            if nd_state != "missing":
                                display_state = "unknown"
                                display_note = "存在原窗显示字段，但尚无一致交付记录"
                            else:
                                display_state = "wait"
                                display_note = "本步已验收，计划尚未汇总投递"
                    else:
                        kind = "sent"
                        phase = "已验收"
                        display_state = "unknown"
                        display_note = "缺少所属计划记录，无法核对投递与显示"
                elif has_plan_project and proj is not None:
                    if project_merged:
                        kind = "sent"
                        phase = "已验收"
                        display_state = "unknown"
                        display_note = "所属计划已合并验收，但无显示证据"
                    else:
                        kind = "wait"
                        phase = "已验收，待合并"
                        display_state = "wait"
                        display_note = "子项已验收，所属计划尚未合并"
                elif is_global or is_chat_link:
                    kind = "sent"
                    phase = "已验收"
                    display_state = "unknown"
                    display_note = "账本未记录取回与原窗显示证据"
                    if global_revoked:
                        display_note += "；当前全局授权已关闭或变更"
                elif restricted:
                    kind = "sent"
                    phase = "已验收"
                    display_state = "unknown"
                    display_note = "账本未记录原窗显示证据"
                else:
                    kind = "sent"
                    phase = "已验收"
                    display_state = "unknown"
                    display_note = "账本未记录界面显示确认证据"
        elif decision == "rework":
            if flow_withdrawn:
                kind = "stop"
                phase = "授权已撤"
            elif flow_stopped:
                kind = "stop"
                phase = "计划已停"
            elif _has_marker(job, "retryOf") or jkind in _HETERO_KINDS:
                kind = "wait"
                phase = "待主导处理"
            else:
                kind = "wait"
                phase = "待返工"
        else:
            if flow_withdrawn:
                kind = "stop"
                phase = "授权已撤"
            elif has_received:
                kind = "wait"
                phase = "待验收"
            else:
                kind = "ended"
                phase = "历史交回"
    else:
        kind = "lost"
        phase = "状态未知"
        has_fatal_conflict = True

    # Output answer & evidence only for plain local manual jobs with valid receipt and no conflicts
    answer_out = ""
    evidence_out = ""
    answer_hidden = False
    evidence_hidden = False
    can_expose_body = (
        not restricted
        and status in _RETURNED
        and receipt_state == "ok"
        and not has_fatal_conflict
    )
    if can_expose_body:
        if _contains_sensitive(verified_answer, exact_secrets, exact_paths):
            answer_hidden = True
        else:
            answer_out = verified_answer
        formatted_ev = _format_evidence(job)
        if formatted_ev:
            if _contains_sensitive(formatted_ev, exact_secrets, exact_paths):
                evidence_hidden = True
            else:
                evidence_out = formatted_ev

    # Build the 5 fixed steps
    # 1. 交出
    if flow_cleared:
        s1 = _step("交出", "unknown", "原件已清，无法复核交出")
    elif send_conflict:
        s1 = _step("交出", "unknown", send_conflict_note or "发送标记存在冲突")
    elif has_released:
        if status == "已终止":
            s1 = _step("交出", "unknown", "工单标为已终止但存在交出记录，请核查是否已发出")
        elif att_state == "sent":
            s1 = _step("交出", "ok", "已交出（计划与工单标记一致）")
        elif has_flow and flow is None:
            s1 = _step("交出", "ok", "工单已记交出（缺所属计划标记核对）")
        else:
            s1 = _step("交出", "ok", "已交出")
    elif status == "运行中":
        if has_taken:
            s1 = _step("交出", "unknown", "缺少交出记录，但存在接单标记")
        else:
            s1 = _step("交出", "wait", "已登记，等待交出")
    elif status == "已终止":
        if not has_taken and not has_received:
            s1 = _step("交出", "none", "交接前已终止，未交出")
        else:
            s1 = _step("交出", "unknown", "缺少交出记录")
    elif status == "取消中":
        s1 = _step("交出", "unknown", "取消中，无交出记录")
    elif status in ("待核查", "已核查"):
        s1 = _step("交出", "unknown", "无交出记录，无法确认是否已发出")
    else:
        s1 = _step("交出", "unknown", "缺少交出记录")

    # 2. 收件
    if flow_cleared:
        s2 = _step("收件", "unknown", "原件已清，无法复核收件")
    elif has_acceptance_conflict:
        s2 = _step("收件", "unknown", "接单返回型号与请求不符，待核查")
    elif send_conflict:
        s2 = _step("收件", "unknown", "发送标记存在冲突，无法确认收件")
    elif model_family_conflict and has_taken:
        s2 = _step("收件", "unknown", "接单型号与请求家族不符，待核查")
    elif has_taken:
        if not has_released:
            s2 = _step("收件", "unknown", "缺少交出记录，接单标记待核")
        elif has_acceptance_ref:
            s2 = _step("收件", "ok", "已收到显式接单回执")
        else:
            s2 = _step("收件", "unknown", "仅有接单时间，缺少接单回执号")
    elif (
        status in _RETURNED
        and receipt_state == "ok"
        and not model_family_conflict
        and not flow_receipt_conflict
        and not project_receipt_conflict
    ):
        if has_flow and not has_released:
            s2 = _step("收件", "unknown", "缺少交出记录，收件标记待核")
        elif has_receipt_id:
            s2 = _step("收件", "ok", "未单独记接单，已返回带回执号答复")
        else:
            s2 = _step("收件", "unknown", "无单独接单回执，仅收到答复")
    elif status == "运行中":
        s2 = _step("收件", "wait", "已交出，尚无显式接单回执") if has_released else _step("收件", "none", "尚未交出")
    elif status == "取消中":
        s2 = _step("收件", "unknown", "取消中，无显式接单回执") if has_released else _step("收件", "none", "尚未交出")
    elif status == "已终止" and not has_released:
        s2 = _step("收件", "none", "未交出")
    else:
        s2 = _step("收件", "unknown", "无显式接单回执，无法确认对方是否收件")

    # 3. 完整原答
    if flow_cleared:
        s3 = _step("完整原答", "unknown", "所属计划原件已清，无法复核")
    elif status == "运行中":
        s3 = _step("完整原答", "wait", "等待完整答复") if has_released else _step("完整原答", "none", "尚未交出")
    elif status == "取消中":
        s3 = _step("完整原答", "none", "已请求取消，不再接收新答复")
    elif status == "已终止":
        s3 = _step("完整原答", "none", "已终止，无完整原答")
    elif status in ("待核查", "已核查"):
        if has_unsaved_reply:
            s3 = _step("完整原答", "unknown", "有未落盘交回，尚未生成校验回执")
        elif has_late_reply:
            s3 = _step("完整原答", "unknown", "收到迟到回执，需单独核查")
        elif has_partial_reply:
            s3 = _step("完整原答", "unknown", "仅有中断前残稿，未通过校验")
        else:
            s3 = _step("完整原答", "unknown", "未收到可校验的完整原答")
    elif status in _RETURNED:
        if receipt_state == "ok":
            if send_conflict or has_acceptance_conflict or model_family_conflict or flow_receipt_conflict or project_receipt_conflict:
                s3 = _step("完整原答", "unknown", "回执一致但存在状态或型号冲突，待核查")
            else:
                note3 = "已通过回执校验"
                if is_hetero_unverified:
                    note3 += "（异构未核实）"
                if restricted:
                    note3 += "；受限单不展示正文"
                elif answer_hidden:
                    note3 += "；含敏感信息已隐藏"
                s3 = _step("完整原答", "ok", note3)
        elif receipt_state == "mismatch":
            s3 = _step("完整原答", "unknown", "回执校验未通过，不展示正文")
        elif not has_received:
            s3 = _step("完整原答", "unknown", "历史交回缺少回执，未校验")
        else:
            s3 = _step("完整原答", "unknown", "缺少有效回执，无法校验正文")
    else:
        s3 = _step("完整原答", "unknown", "状态未知，无法核对原答")

    # 4. 主导验收
    if flow_cleared:
        s4 = _step("主导验收", "unknown", "原件已清，无法复核验收")
    elif status not in _RETURNED:
        s4 = _step("主导验收", "none", "尚未进入验收")
    elif has_fatal_conflict:
        s4 = _step("主导验收", "unknown", "存在冲突或回执异常，验收状态待核查")
    elif is_stale_rule:
        s4 = _step("主导验收", "wait", "规则已变更，需按当前规则复核")
    elif is_superseded_in_flow:
        s4 = _step("主导验收", "ok", "原版本曾验收，已被新版本替代")
    elif is_accepted:
        note4 = "主导补核通过" if accepted_via_approve else "主导已验收"
        if restricted:
            note4 += "；受限单不展示依据"
        elif evidence_hidden:
            note4 += "；含敏感信息已隐藏"
        s4 = _step("主导验收", "ok", note4)
    elif stopped_via_resolution:
        s4 = _step("主导验收", "none", "主导已终止")
    elif retry_job:
        s4 = _step("主导验收", "none", "已退回并派出返工单")
    elif decision == "rework":
        base4 = "待主导处理" if (_has_marker(job, "retryOf") or jkind in _HETERO_KINDS) else "已退回，待返工"
        if flow_withdrawn or flow_stopped:
            s4 = _step("主导验收", "none", base4 + "（计划已停或撤权）")
        else:
            s4 = _step("主导验收", "wait", base4)
    elif has_received:
        s4 = _step("主导验收", "none", "授权已撤，未验收") if flow_withdrawn else _step("主导验收", "wait", "待主导验收")
    else:
        s4 = _step("主导验收", "none", "历史交回，未验收")

    # 5. 原窗显示
    if flow_cleared:
        s5 = _step("原窗显示", "unknown", "原件已清，无法核对显示")
    elif has_fatal_conflict:
        s5 = (
            _step("原窗显示", "unknown", "存在冲突，未确认显示")
            if status in _RETURNED
            else _step("原窗显示", "none", "未到达显示环节")
        )
    elif is_stale_rule:
        s5 = _step("原窗显示", "none", "规则已变，需复核后再确认交付")
    elif is_superseded_in_flow:
        s5 = _step("原窗显示", "none", "已被新版本替代")
    elif is_accepted:
        s5 = _step("原窗显示", display_state, display_note)
    else:
        s5 = _step("原窗显示", "none", "尚未通过验收")

    item = {
        "id": jid,
        "title": title,
        "project": project_alias,
        "chat": chat_alias,
        "time": time_str,
        "kind": kind if kind in KINDS else "lost",
        "phase": phase,
        "model": model,
        "served": served,
        "steps": [s1, s2, s3, s4, s5],
        "canCancel": status == "运行中" and not flow_cleared,
        "answer": answer_out,
        "evidence": evidence_out,
    }
    return item, primary_ts, latest_ts


def project(d: Any) -> list[dict[str, Any]]:
    """Project a legion.store() dict into a newest-first list of safe panel job views."""
    if not isinstance(d, dict):
        return []
    raw_jobs = d.get("jobs")
    if not isinstance(raw_jobs, list):
        return []

    idx = _index_store(d)
    exact_secrets, exact_paths = _collect_sensitive(d)

    # Deduplicate stably by keeping the first valid entry for each id (matching legion.by).
    # If any duplicate carries a restricted/privacy marker, propagate restriction fail-closed.
    deduped: list[tuple[int, str, dict[str, Any]]] = []
    by_id: dict[str, dict[str, Any]] = {}
    forced_restricted: set[str] = set(d.get("sealedLegacyJobs", ()))
    extra_links: dict[str, list[str]] = {}
    for pos, raw in enumerate(raw_jobs):
        if not isinstance(raw, dict):
            continue
        jid = _clean_id(raw.get("id"))
        if not jid:
            continue
        if jid in by_id:
            if _direct_restricted(raw, jid, idx):
                forced_restricted.add(jid)
            dup_retry = _clean_id(raw.get("retryOf"))
            if dup_retry:
                extra_links.setdefault(jid, []).append(dup_retry)
            elif raw.get("retryOf") not in (None, ""):
                forced_restricted.add(jid)
            dup_from = raw.get("fromJobs")
            if isinstance(dup_from, list):
                for src in dup_from:
                    sid = _clean_id(src)
                    if sid:
                        extra_links.setdefault(jid, []).append(sid)
                    else:
                        forced_restricted.add(jid)
            continue
        by_id[jid] = raw
        deduped.append((pos, jid, raw))

    # Resolve transitive restriction across retryOf / fromJobs (e.g. retries inherit prior input/answer).
    restriction_cache: dict[str, bool] = {}

    def is_restricted(jid: str, visiting: set[str]) -> bool:
        if jid in restriction_cache:
            return restriction_cache[jid]
        if jid in visiting:
            return True
        job = by_id.get(jid)
        if job is None:
            return True
        if jid in forced_restricted or _direct_restricted(job, jid, idx):
            restriction_cache[jid] = True
            return True
        visiting.add(jid)
        result = False
        parents: list[str] = []
        retry_of = _clean_id(job.get("retryOf"))
        if retry_of:
            parents.append(retry_of)
        elif job.get("retryOf") not in (None, ""):
            result = True
        raw_from = job.get("fromJobs")
        if not result and isinstance(raw_from, list):
            for src in raw_from:
                src_id = _clean_id(src)
                if not src_id:
                    result = True
                    break
                parents.append(src_id)
        if not result:
            parents.extend(extra_links.get(jid, ()))
            for pid in parents:
                if is_restricted(pid, visiting):
                    result = True
                    break
        visiting.remove(jid)
        restriction_cache[jid] = result
        return result

    projected: list[tuple[tuple[int, float, float, int], dict[str, Any]]] = []
    for pos, jid, job in deduped:
        restricted = is_restricted(jid, set())
        item, primary_ts, latest_ts = _project_one(
            job,
            jid,
            restricted=restricted,
            idx=idx,
            exact_secrets=exact_secrets,
            exact_paths=exact_paths,
            by_id=by_id,
        )
        sort_key = (0 if primary_ts is not None else 1, -(primary_ts or 0.0), -latest_ts, pos)
        projected.append((sort_key, item))

    projected.sort(key=lambda pair: pair[0])
    return [item for _, item in projected]
