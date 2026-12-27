"""UI-agnostic Bot mode authorized member roster and route resolution.

Pure Python 3.12 standard library plus existing workshop core modules.
Performs no network I/O, mutates no configuration or quota counters, and
redacts all secrets, environment variable names, filesystem paths, and URLs
from UI-facing outputs and error messages.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import check  # noqa: E402
import beaver_live  # noqa: E402
import model_posts as posts
import beaver_route  # noqa: E402
from beaver_wire import WireError, _parse_url, credential_for  # noqa: E402
import native_hosts as NH  # noqa: E402
from onboarding import family as _model_family  # noqa: E402
import wait_policy  # noqa: E402

__all__ = ["roster", "resolve"]

_QUOTA_TTL_SEC = 14400.0
_MAX_TEXT_CHARS = 64_000
_REQUIRED_CONN_KEYS = frozenset(
    {"url", "source", "models", "family", "remaining", "allow_unknown", "limit"}
)
_ALLOWED_CONN_KEYS = _REQUIRED_CONN_KEYS | frozenset({"key_env", "timeout"})

_FAMILY_RE = re.compile(r"\A[a-z]{1,48}\Z", re.ASCII)
_KEY_ENV_RE = re.compile(r"\ABEAVER_KEY_[A-Z0-9_]{1,117}\Z", re.ASCII)
_WIRE_EFFORT_RE = re.compile(r"\A[A-Za-z0-9_-]{1,32}\Z", re.ASCII)
_WIN_DRIVE_RE = re.compile(r"\A[A-Za-z]:[/\\]")

_TURN_NARROW_RE = re.compile(
    r"独做|自己做|不派|别派|不要派|不调用|别发|不要发|停下|禁止外发|仅讨论|只讨论|仅预览|只预览"
)
_ASSIGN_SOLO_RE = re.compile(
    r"主导独自完成|主导独做|不调用执行成员|禁止派活|禁止外发"
)
_FORBIDDEN_MODEL_PREFIXES = (
    "http:",
    "https:",
    "javascript:",
    "data:",
    "file:",
    "ftp:",
    "ws:",
    "wss:",
)
_SECRET_TEXT_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret[_-]?key|"
    r"password|passwd|bearer|sk-(?:proj|ant|live|svcacct|admin|org)-|"
    r"sk-[a-z0-9_]{12,}|sk-[a-z0-9_-]{20,}|"
    r"aiza[0-9a-z_-]{16,}|gh[pousr]_[a-z0-9]{16,}|"
    r"akia[0-9a-z]{16}|xox[baprs]-[a-z0-9]{10,}|beaver_key_)"
)


def _has_ctl(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _opaque_digest(prefix: str, payload: Any) -> str:
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"{prefix}-{hashlib.sha256(raw).hexdigest()[:32]}"


def _is_safe_model_name(value: Any) -> bool:
    if type(value) is not str or not value or len(value) > 160:
        return False
    if _has_ctl(value) or beaver_route._MODEL_RE.fullmatch(value) is None:
        return False
    if value.startswith("/") or value.endswith("/") or "//" in value or "://" in value:
        return False
    if any(seg in (".", "..") for seg in value.split("/")):
        return False
    if value.lower().startswith(_FORBIDDEN_MODEL_PREFIXES):
        return False
    if _SECRET_TEXT_RE.search(value) is not None:
        return False
    return True


def _unique_catalog(raw_cat: list[Any]) -> list[tuple[int, str]]:
    seen: set[str] = set()
    out: list[tuple[int, str]] = []
    for idx, item in enumerate(raw_cat):
        if isinstance(item, str) and item not in seen:
            seen.add(item)
            out.append((idx, item))
    return out


def _prepare_auth_context(d: Any, x: Any) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    check(isinstance(d, dict) and isinstance(x, dict), "工坊已暂停、撤权或过期")

    if "host" in x:
        raw_host = x["host"]
        check(isinstance(raw_host, str) and not _has_ctl(raw_host), "不支持的宿主客户端")
    else:
        raw_host = ""

    raw_grant = x.get("grant")
    check(isinstance(raw_grant, str) and bool(raw_grant) and not _has_ctl(raw_grant), "工坊已暂停、撤权或过期")

    if raw_host in ("", "opencode"):
        check(not raw_grant.startswith("nh-"), "不支持的宿主客户端")
        auth_host = ""
        host_key = "opencode"
    else:
        auth_host = raw_host
        host_key = raw_host

    raw_project = x.get("project")
    check(isinstance(raw_project, str) and bool(raw_project) and not _has_ctl(raw_project), "项目未登记或已变更")

    raw_model = x.get("model")
    check(isinstance(raw_model, str) and bool(raw_model) and not _has_ctl(raw_model), "原聊天与已采用的主导不一致")

    for field in ("sid", "turn", "cid"):
        val = x.get(field)
        check(isinstance(val, str) and bool(val) and not _has_ctl(val), "无原聊天凭据")

    if "instance" in x:
        inst = x["instance"]
        check(isinstance(inst, str) and bool(inst) and not _has_ctl(inst), "无原聊天凭据")
    else:
        inst = "bot-roster"

    # 已验的选择票据不保存原文。名单只核已登记连接，投递另核本轮原话。
    bound = "text" not in x and raw_host in NH.CHAT_LEADS and "instance" in x
    raw_text = x.get("text", "")
    check(
        isinstance(raw_text, str)
        and len(raw_text) <= _MAX_TEXT_CHARS
        and (bound or bool(raw_text.strip()))
        and "\x00" not in raw_text,
        "无原聊天凭据",
    )

    if "rev" in x and x["rev"] is not None:
        check(type(x["rev"]) is int and x["rev"] == d.get("rev"), "分工已变，需重新核对")

    d_snap = copy.deepcopy(d)
    auth_x: dict[str, Any] = {
        "grant": raw_grant,
        "host": auth_host,
        "project": raw_project,
        "sid": x["sid"],
        "model": raw_model,
        "turn": x["turn"],
        "cid": x["cid"],
        "instance": inst,
        "text": raw_text,
    }
    return d_snap, auth_x, host_key, raw_text


def _validate_connections_schema(
    raw_conns: Any, allowed_kinds: set[str]
) -> dict[str, dict[str, Any]]:
    check(isinstance(raw_conns, dict) and bool(raw_conns), "尚未授权文字连接")
    beaver_route._scan_connections(raw_conns)

    cleaned: dict[str, dict[str, Any]] = {}
    for kind, conn in raw_conns.items():
        check(kind in allowed_kinds, "授权连接岗位无效")
        check(_REQUIRED_CONN_KEYS <= set(conn) <= _ALLOWED_CONN_KEYS, "连接字段有误，不能保存密钥")
        check(
            type(conn["limit"]) is int
            and conn["limit"] > 0
            and type(conn["allow_unknown"]) is bool,
            "额度或并发数无效",
        )
        raw_src = conn.get("source")
        src = raw_src.strip() if isinstance(raw_src, str) else ""
        check(bool(src) and not _has_ctl(raw_src), "连接来源标识无效")

        raw_fam = conn.get("family")
        fam = raw_fam.strip().lower() if isinstance(raw_fam, str) else ""
        check(bool(fam) and _FAMILY_RE.fullmatch(fam) is not None, "连接家族标识无效")

        url = conn.get("url")
        check(
            isinstance(url, str) and url.startswith(("http://127.0.0.1:", "https://")),
            "连接地址不合规",
        )
        try:
            _scheme, _host, _port, path = _parse_url(url)
        except ValueError:
            raise ValueError("连接地址不合规") from None
        check(path.endswith("/chat/completions"), "连接地址不合规")

        if "key_env" in conn and conn["key_env"] is not None:
            ke = conn["key_env"]
            check(
                isinstance(ke, str) and _KEY_ENV_RE.fullmatch(ke) is not None,
                "只可引用专用环境变量",
            )

        try:
            wait_policy.resolve_policy(conn)
        except ValueError:
            raise ValueError("超时设置无效") from None

        models_map = conn.get("models")
        check(
            isinstance(models_map, dict)
            and bool(models_map)
            and all(
                isinstance(m, str)
                and bool(m)
                and not _has_ctl(m)
                and isinstance(effs, (list, tuple))
                and bool(effs)
                and all(isinstance(e, str) and bool(e) and not _has_ctl(e) for e in effs)
                for m, effs in models_map.items()
            ),
            "渠道型号与档位无效",
        )

        entry = copy.deepcopy(conn)
        entry["source"] = src
        entry["family"] = fam
        entry["models"] = {m: list(effs) for m, effs in models_map.items()}
        if "key_env" in entry and entry["key_env"] is None:
            entry.pop("key_env")
        cleaned[kind] = entry
    return cleaned


def _apply_observed_quotas(
    pool: dict[str, dict[str, Any]],
    observed_raw: Any,
    lead_kind: str,
    now: float,
) -> tuple[set[str], dict[str, int | None]]:
    observed = observed_raw if isinstance(observed_raw, dict) else {}
    for kind, conn in pool.items():
        if kind == lead_kind:
            continue
        obs = observed.get(conn["source"])
        if not isinstance(obs, dict):
            continue
        left = obs.get("left")
        at = obs.get("at")
        if (
            type(left) is int
            and left >= 0
            and isinstance(at, (int, float))
            and not isinstance(at, bool)
            and math.isfinite(at)
            and (left == 0 or 0.0 <= now - float(at) < _QUOTA_TTL_SEC)
        ):
            conn["remaining"] = (
                min(left, conn["remaining"]) if conn["remaining"] is not None else left
            )

    active_pool = {k: v for k, v in pool.items() if k != lead_kind}
    exhausted_sources = beaver_route._scan_connections(active_pool)
    source_budgets: dict[str, int | None] = {}
    by_source: dict[str, list[dict[str, Any]]] = {}
    for conn in active_pool.values():
        by_source.setdefault(conn["source"], []).append(conn)

    for src, group in by_source.items():
        if src in exhausted_sources:
            source_budgets[src] = 0
        else:
            known = [c["remaining"] for c in group if c["remaining"] is not None]
            source_budgets[src] = min(known) if known else None

    return exhausted_sources, source_budgets


def _kind_display(kind: str) -> str:
    return NH.KIND_LABELS.get(kind) or NH.CLIENT_NAMES.get(kind) or kind


def _connection_target_models(
    cat_models: list[tuple[int, str]], conn_models: dict[str, list[str]]
) -> list[str]:
    inter = [m for _, m in cat_models if m in conn_models and _is_safe_model_name(m)]
    if inter:
        return inter
    fallback = [m for m in conn_models if _is_safe_model_name(m)]
    return fallback


def _assert_ui_safe(
    view: dict[str, Any],
    *,
    project: str,
    grant_id: str,
    raw_conns: dict[str, dict[str, Any]],
) -> None:
    forbidden: set[str] = set()
    for candidate in (project,):
        if isinstance(candidate, str) and len(candidate) >= 4:
            forbidden.add(candidate)
    if isinstance(grant_id, str) and (grant_id.startswith("nh-") or len(grant_id) >= 16):
        forbidden.add(grant_id)
    try:
        resolved_proj = str(Path(project).resolve())
        if len(resolved_proj) >= 4:
            forbidden.add(resolved_proj)
    except OSError:
        pass

    for conn in raw_conns.values():
        url = conn.get("url")
        if isinstance(url, str) and len(url) >= 4:
            forbidden.add(url)
        ke = conn.get("key_env")
        if isinstance(ke, str) and ke:
            forbidden.add(ke)
            secret_val = os.environ.get(ke)
            if isinstance(secret_val, str) and len(secret_val.strip()) >= 12:
                forbidden.add(secret_val.strip())

    def _verify_text(val: Any) -> None:
        check(isinstance(val, str) and bool(val) and not _has_ctl(val), "名单展示字段异常")
        low = val.lower()
        check(
            "://" not in val
            and "127.0.0.1" not in low
            and _SECRET_TEXT_RE.search(val) is None
            and not val.startswith("/")
            and "\\" not in val
            and _WIN_DRIVE_RE.match(val) is None,
            "名单展示字段含受限信息",
        )
        for secret_piece in forbidden:
            check(secret_piece not in val, "名单展示字段含受限信息")

    lead = view["lead"]
    for k in ("id", "name", "detail"):
        _verify_text(lead[k])
    for item in view["members"]:
        for k in ("id", "name", "detail"):
            _verify_text(item[k])
    for item in view["unavailable"]:
        for k in ("name", "reason"):
            _verify_text(item[k])


def _compute(
    d: Any, x: Any
) -> tuple[
    dict[str, Any],
    dict[str, dict[str, Any]],
    dict[str, int | None],
    int,
    str | None,
]:
    d_snap, auth_x, host_key, raw_text = _prepare_auth_context(d, x)
    g, p, t = beaver_live.authorized(d_snap, auth_x)

    used = g.get("used", 0)
    calls = g.get("calls")
    check(
        type(used) is int and type(calls) is int and calls > 0 and 0 <= used <= calls,
        "授权次数记录异常，请重新登记",
    )

    t_old = t.get("old")
    g_old = g.get("old")
    check(
        (t_old == 0 and g_old == "none")
        or (t_old == 1 and g_old == "work")
        or (t_old == 2 and g_old == "missing"),
        "已有原工具分工，拒绝重复发送，请先改为只用工坊",
    )
    chat_link = d_snap.get("chatLink")
    global_link = d_snap.get("globalLink")
    check(
        not (isinstance(chat_link, dict) and chat_link.get("on"))
        and not (isinstance(global_link, dict) and global_link.get("on")),
        "检测到旧 Codex 入口仍在运行，为避免重复发送请先断开",
    )

    beaver_route._validate_team(t)
    kinds: list[str] = list(t["kinds"])
    lead_idx: int = t["r"][0]
    lead_info = g["lead"]
    lead_kind = lead_info["kind"]
    lead_provider = lead_info["provider"]
    lead_model = lead_info["model"]
    lead_family = lead_info["family"].strip().lower()
    check(_is_safe_model_name(lead_model), "主导型号格式无效")
    check(
        bool(lead_family) and _FAMILY_RE.fullmatch(lead_family) is not None,
        "主导家族标识无效",
    )

    pool = _validate_connections_schema(g.get("connections"), set(kinds))
    now = time.time()
    exhausted_sources, source_budgets = _apply_observed_quotas(
        pool, g.get("observed"), "" if "modelRoles" in t else lead_kind, now
    )

    grant_bind = [
        g["id"],
        g.get("created", 0),
        g.get("sha", ""),
        host_key,
        auth_x["project"],
        p.get("identity"),
        lead_kind,
        lead_provider,
        lead_model,
    ]
    lead_id = _opaque_digest("bl", ["beaver.bot_roster.lead.v1", *grant_bind, lead_family])
    lead_label = NH.CLIENT_NAMES.get(host_key) or _kind_display(lead_kind)
    lead_view = {
        "id": lead_id,
        "name": f"{lead_label} · {lead_model}",
        "detail": f"家族 {lead_family}",
    }

    ordered_indices: list[int] = list(t["order"])
    seen_indices = set(ordered_indices)
    for idx in range(len(kinds)):
        if idx not in seen_indices:
            ordered_indices.append(idx)

    assign_rule = ""
    rules_obj = d_snap.get("rules")
    if isinstance(rules_obj, dict) and isinstance(rules_obj.get("assign"), str):
        assign_rule = rules_obj["assign"]

    global_block: str | None = None
    if _TURN_NARROW_RE.search(raw_text) is not None:
        global_block = "本轮消息要求独做或暂不外派"
    elif _ASSIGN_SOLO_RE.search(assign_rule) is not None:
        global_block = "当前协作规则要求主导独做"
    elif "modelRoles" not in t and t["r"][1] == -1 and not t["order"]:
        global_block = "当前分工为主导独做"
    elif not t["flags"][1]:
        global_block = "自动派活权限未开启"
    elif used >= calls:
        global_block = "本次授权可用次数已用完"

    pending_unavail: list[tuple[tuple[str, str] | None, str, str]] = []
    available_entries: list[dict[str, Any]] = []
    seen_targets: set[tuple[str, str]] = set()

    if global_block is not None:
        for idx in ordered_indices:
            kind = kinds[idx]
            if "modelRoles" not in t and (idx == lead_idx or kind == lead_kind):
                continue
            conn = pool.get(kind)
            if conn is None:
                continue
            k_label = _kind_display(kind)
            cat_models = _unique_catalog(t["catalog"][idx])
            targets = _connection_target_models(cat_models, conn["models"])
            if targets:
                for m in targets:
                    pending_unavail.append(((conn["source"], m), f"{k_label} · {m}", global_block))
            else:
                pending_unavail.append((None, k_label, global_block))
    else:
        route_candidates = copy.deepcopy(pool)
        route_candidates.setdefault(lead_kind, {"family": lead_family})

        for idx in ordered_indices:
            kind = kinds[idx]
            if "modelRoles" not in t and (idx == lead_idx or kind == lead_kind):
                continue
            k_label = _kind_display(kind)
            conn = pool.get(kind)
            if conn is None:
                if t["enabled"][idx] and posts.any_role(t,idx,posts.BOT):
                    pending_unavail.append((None, k_label, "未在当前授权中配置连接"))
                continue

            src = conn["source"]
            conn_models = conn["models"]
            cat_models = _unique_catalog(t["catalog"][idx])
            cat_set = {m for _, m in cat_models}

            if not t["enabled"][idx]:
                targets = _connection_target_models(cat_models, conn_models)
                if targets:
                    for m in targets:
                        pending_unavail.append(((src, m), f"{k_label} · {m}", "未在当前分工中启用"))
                else:
                    pending_unavail.append((None, k_label, "未在当前分工中启用"))
                continue

            if not posts.any_role(t,idx,posts.BOT):
                targets = _connection_target_models(cat_models, conn_models)
                if targets:
                    for m in targets:
                        pending_unavail.append(((src, m), f"{k_label} · {m}", "未开启讨论岗位" if "modelRoles" in t else "未开启执行权限"))
                else:
                    pending_unavail.append((None, k_label, "未开启讨论岗位" if "modelRoles" in t else "未开启执行权限"))
                continue

            if not cat_models:
                for m in conn_models:
                    if _is_safe_model_name(m):
                        pending_unavail.append(((src, m), f"{k_label} · {m}", "不在当前已采用型号目录中"))
                if not any(_is_safe_model_name(m) for m in conn_models):
                    pending_unavail.append((None, k_label, "不在当前已采用型号目录中"))
                continue

            slot_presets = [beaver_route._resolve_preset(t, idx, s) for s in (0, 1, 2)]

            for _, m in cat_models:
                if m not in conn_models and _is_safe_model_name(m):
                    pending_unavail.append(((src, m), f"{k_label} · {m}", "未在当前授权连接中开放"))

            for m in conn_models:
                if m not in cat_set and _is_safe_model_name(m):
                    pending_unavail.append(((src, m), f"{k_label} · {m}", "不在当前已采用型号目录中"))

            inter_models = [(cat_i, m) for cat_i, m in cat_models if m in conn_models]
            for cat_i, model_name in inter_models:
                if not _is_safe_model_name(model_name):
                    pending_unavail.append((None, k_label, "型号名称格式不合规"))
                    continue

                if not posts.allows(t,idx,model_name,posts.BOT) or posts.self_target(t,idx,model_name):
                    pending_unavail.append(((src,model_name),f"{k_label} · {model_name}","未取得讨论资格或为当前主导"))
                    continue
                target_key = (src, model_name)
                if target_key in seen_targets:
                    continue

                disp_name = f"{k_label} · {model_name}"
                mf = _model_family(model_name)
                if mf and mf != "unknown" and conn["family"] != "unknown" and mf != conn["family"]:
                    pending_unavail.append((target_key, disp_name, "型号与授权渠道家族不符"))
                    continue

                matching_slots = [s for s in (0, 1, 2) if slot_presets[s][0] == model_name]
                chosen_slot: int | None = None
                t_for_route: dict[str, Any] | None = None

                if matching_slots:
                    for s in matching_slots:
                        eff = slot_presets[s][1]
                        if (
                            beaver_route._check_model_effort(kind, conn, model_name, eff) is None
                            and _WIRE_EFFORT_RE.fullmatch(eff) is not None
                            and _SECRET_TEXT_RE.search(eff) is None
                        ):
                            chosen_slot = s
                            t_for_route = copy.deepcopy(t)
                            break
                else:
                    for s in (0, 1, 2):
                        eff = slot_presets[s][1]
                        if (
                            beaver_route._check_model_effort(kind, conn, model_name, eff) is None
                            and _WIRE_EFFORT_RE.fullmatch(eff) is not None
                            and _SECRET_TEXT_RE.search(eff) is None
                        ):
                            chosen_slot = s
                            t_for_route = copy.deepcopy(t)
                            t_for_route["model"][idx][s] = [cat_i, *t["model"][idx][s][1:]]
                            break

                if chosen_slot is None or t_for_route is None:
                    pending_unavail.append(
                        (target_key, disp_name, "思考档位不在授权范围内（禁止降档）")
                    )
                    continue

                if (
                    src in exhausted_sources
                    or conn.get("remaining") == 0
                    or source_budgets.get(src) == 0
                ):
                    pending_unavail.append(
                        (target_key, disp_name, "可用额度已耗尽（含同源共享限制）")
                    )
                    continue

                if conn.get("remaining") is None and conn.get("allow_unknown") is not True:
                    pending_unavail.append((target_key, disp_name, "余量未知且未获授权许可"))
                    continue

                try:
                    chosen_route = beaver_route.choose(
                        t_for_route, route_candidates, chosen_slot, pinned=kind, discussion=True
                    )
                except ValueError:
                    pending_unavail.append((target_key, disp_name, "路由校验未通过"))
                    continue

                if (
                    chosen_route.get("remaining") is None
                    and chosen_route.get("allow_unknown") is not True
                ):
                    pending_unavail.append((target_key, disp_name, "余量未知且未获授权许可"))
                    continue

                if chosen_route["family"] == "unknown" and mf:
                    chosen_route["family"] = mf
                member_id = _opaque_digest(
                    "bm",
                    [
                        "beaver.bot_roster.member.v1",
                        *grant_bind,
                        chosen_route["kind"],
                        chosen_route["source"],
                        chosen_route["url"],
                        chosen_route.get("key_env", ""),
                        chosen_route["family"],
                        chosen_route["model"],
                        chosen_route["effort"],
                    ],
                )
                # 主面板进程不继承宿主环境。仅可展示该次开启已核过的成员。
                allowed = x.get("_panel_ids")
                if allowed is not None:
                    if member_id not in allowed:
                        pending_unavail.append((target_key, disp_name, "请在原聊天重新核对可用性"))
                        continue
                else:
                    try:
                        credential_for(chosen_route)
                    except (WireError, ValueError):
                        pending_unavail.append((target_key, disp_name, "专用凭据未就绪或格式无效"))
                        continue
                check(member_id != lead_id, "成员标识冲突")

                eff_rem = source_budgets.get(src)
                internal_route = copy.deepcopy(chosen_route)
                internal_route["id"] = member_id
                internal_route["_slot"] = chosen_slot
                if eff_rem is not None:
                    internal_route["remaining"] = eff_rem

                seen_targets.add(target_key)
                available_entries.append(
                    {
                        "id": member_id,
                        "base_name": disp_name,
                        "family": chosen_route["family"],
                        "effort": chosen_route["effort"],
                        "source": src,
                        "effective_remaining": eff_rem,
                        "route": internal_route,
                    }
                )

    pool_source_counts: dict[str, int] = {}
    for k, c in pool.items():
        if k != lead_kind or "modelRoles" in t:
            pool_source_counts[c["source"]] = pool_source_counts.get(c["source"], 0) + 1
    avail_source_counts: dict[str, int] = {}
    for entry in available_entries:
        avail_source_counts[entry["source"]] = avail_source_counts.get(entry["source"], 0) + 1

    name_counts: dict[str, int] = {}
    for entry in available_entries:
        name_counts[entry["base_name"]] = name_counts.get(entry["base_name"], 0) + 1
    name_seq: dict[str, int] = {}

    members_view: list[dict[str, str]] = []
    routes_by_id: dict[str, dict[str, Any]] = {}
    for entry in available_entries:
        base_name = entry["base_name"]
        if name_counts[base_name] > 1:
            seq = name_seq.get(base_name, 0) + 1
            name_seq[base_name] = seq
            final_name = f"{base_name} #{seq}"
        else:
            final_name = base_name

        src = entry["source"]
        detail_parts = [f"家族 {entry['family']}", f"档位 {entry['effort']}"]
        if pool_source_counts.get(src, 0) >= 2 or avail_source_counts.get(src, 0) >= 2:
            detail_parts.append("同源共享")
        eff_rem = entry["effective_remaining"]
        if eff_rem is not None:
            detail_parts.append(f"余 {eff_rem} 次")
        else:
            detail_parts.append("余量未提供")

        members_view.append(
            {
                "id": entry["id"],
                "name": final_name,
                "detail": " · ".join(detail_parts),
            }
        )
        routes_by_id[entry["id"]] = entry["route"]

    unavailable_view: list[dict[str, str]] = []
    seen_unavail_targets: set[tuple[str, str]] = set()
    seen_unavail_rows: set[tuple[str, str]] = set()
    for target_key, disp_name, reason in pending_unavail:
        if target_key is not None:
            if target_key in seen_targets or target_key in seen_unavail_targets:
                continue
            seen_unavail_targets.add(target_key)
        row_key = (disp_name, reason)
        if row_key in seen_unavail_rows:
            continue
        seen_unavail_rows.add(row_key)
        unavailable_view.append({"name": disp_name, "reason": reason})

    view = {
        "lead": lead_view,
        "members": members_view,
        "unavailable": unavailable_view,
    }
    _assert_ui_safe(
        view,
        project=auth_x["project"],
        grant_id=auth_x["grant"],
        raw_conns=pool,
    )
    remaining_calls = max(0, calls - used)
    return view, routes_by_id, source_budgets, remaining_calls, global_block


def roster(d: dict[str, Any], x: dict[str, Any]) -> dict[str, Any]:
    """Compute UI-agnostic authorized lead, available members, and unavailable reasons."""
    view, _routes, _budgets, _rem_calls, _block = _compute(d, x)
    return copy.deepcopy(view)


def resolve(
    d: dict[str, Any], x: dict[str, Any], ids: list[str] | tuple[str, ...], *, check_batch: bool = True
) -> list[dict[str, Any]]:
    """Recalculate authorization and return ordered internal route copies without dispatching."""
    check(isinstance(ids, (list, tuple)) and len(ids) > 0, "请至少选择一名可用成员")
    cleaned_ids: list[str] = []
    seen_ids: set[str] = set()
    for item in ids:
        check(
            isinstance(item, str)
            and bool(item)
            and item == item.strip()
            and not _has_ctl(item),
            "成员标识无效",
        )
        check(item not in seen_ids, "成员标识不能重复")
        seen_ids.add(item)
        cleaned_ids.append(item)

    view, routes_by_id, source_budgets, remaining_calls, global_block = _compute(d, x)
    if global_block is not None:
        raise ValueError(global_block)

    lead_id = view["lead"]["id"]
    for mid in cleaned_ids:
        check(mid != lead_id, "不能将当前主导选作被派活成员")
        check(mid in routes_by_id, "包含无效、旧授权或当前不可用的成员标识")

    # Reopening an existing room is not a request to send to every member.
    # bot_discuss checks the actual targets and reserves their quota atomically.
    if check_batch:
        check(len(cleaned_ids) <= remaining_calls, "剩余授权次数不足")

    source_usage: dict[str, int] = {}
    resolved: list[dict[str, Any]] = []
    for mid in cleaned_ids:
        route = copy.deepcopy(routes_by_id[mid])
        src = route["source"]
        source_usage[src] = source_usage.get(src, 0) + 1
        budget = source_budgets.get(src)
        if check_batch and budget is not None:
            check(source_usage[src] <= budget, "共享来源剩余额度不足")
        resolved.append(route)

    return resolved
