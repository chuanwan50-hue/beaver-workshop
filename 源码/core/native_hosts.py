"""Native chat MCP host registration, panel API, and authorization.

Manages isolated per-host grants under `d['nativeGrants']` without requiring
OpenCode or modifying any global/user client configuration files.
"""

from __future__ import annotations

import copy
import hashlib
import stable_adoption
from dispatch_guard import system_user
import ipaddress
import json
import math
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import L, check, identity, validated  # noqa: E402
from beaver_wire import _parse_url  # noqa: E402
import clients as _clients  # noqa: E402
from onboarding import family as _model_family  # noqa: E402
import model_posts as posts
import panel as _panel  # noqa: E402
import responsibility as _responsibility  # noqa: E402

CLIENT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("codex", "Codex", "meta_rollout"),
    ("codebuddy", "CodeBuddy", "meta_hook"),
    ("qwen", "千问", "hook_transcript"),
    ("claude", "Claude Code", "hook_transcript"),
    ("agy", "反重力", "unsupported"),
    ("opencode", "OpenCode", "opencode_plugin"),
)
CLIENT_NAMES: dict[str, str] = {cid: name for cid, name, _ in CLIENT_SPECS}
CLIENT_MODES: dict[str, str] = {cid: mode for cid, _, mode in CLIENT_SPECS}
CLIENT_IDS: frozenset[str] = frozenset(CLIENT_NAMES)
NATIVE_SUPPORTED: frozenset[str] = frozenset({"codex", "codebuddy", "qwen", "claude"})
CHAT_LEADS: frozenset[str] = frozenset({"codex", "claude"})
PANEL_KIND_BOUND: frozenset[str] = frozenset({"codex", "codebuddy", "claude"})
KIND_LABELS: dict[str, str] = {
    "codex": "Codex",
    "agy": "反重力",
    "claude": "Claude Code",
    "codebuddy": "CodeBuddy",
}
ACTION_LABELS: tuple[str, ...] = (
    "自动拆单",
    "自动派活",
    "原人补一次",
    "智能额度调度",
    "跨模型交接",
    "自动验收",
)

_MODEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,179}\Z", re.ASCII)
_PROVIDER_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)
_FAMILY_RE = re.compile(r"\A[a-z]{1,48}\Z", re.ASCII)
_KEY_ENV_RE = re.compile(r"\ABEAVER_KEY_[A-Z0-9_]{1,117}\Z", re.ASCII)
_GRANT_ID_RE = re.compile(r"\Anh-(?:codex|codebuddy|qwen|claude)-[0-9a-f]{32}\Z", re.ASCII)


def canonical_digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _has_ctl(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def verify_home(home: Path, *, require_db: bool = False) -> Path:
    check(isinstance(home, (str, os.PathLike)), "工坊数据目录无效")
    raw = Path(home)
    check(raw.is_absolute() and not raw.is_symlink(), "工坊数据目录须为无链接的绝对路径")
    check(raw.is_dir() and raw.resolve() == raw, "工坊数据目录不存在或包含符号链接")
    db = raw / "legion.sqlite3"
    if require_db:
        check(db.is_file() and not db.is_symlink() and db.stat().st_nlink == 1, "原库不可用")
    elif os.path.lexists(db):
        check(db.is_file() and not db.is_symlink() and db.stat().st_nlink == 1, "原库路径异常")
    return raw


def normalize_model(host: str, raw_model: str) -> tuple[str, str, str]:
    """Validate a model string and return (provider, model, 'provider/model')."""
    check(isinstance(raw_model, str) and bool(raw_model), "主导型号不能为空")
    text = raw_model.strip()
    check(text == raw_model and _MODEL_RE.fullmatch(text) is not None, "主导型号格式无效")
    check(
        not text.startswith("/")
        and not text.endswith("/")
        and "//" not in text
        and "://" not in text
        and not any(seg in (".", "..") for seg in text.split("/")),
        "主导型号格式无效",
    )
    if "/" in text:
        provider, model = text.split("/", 1)
        check(bool(provider) and bool(model), "主导型号格式无效")
        check(provider not in (".", "..") and _PROVIDER_RE.fullmatch(provider) is not None, "提供方标识无效")
        return provider, model, f"{provider}/{model}"
    return host, text, f"{host}/{text}"


def _extra_bin_candidates() -> dict[str, tuple[str, ...]]:
    if os.name == "nt":
        return {}
    return {
        "codex": (
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
            "/Applications/Codex.app/Contents/Resources/codex",
        ),
    }


def _detect_client(client: str) -> str:
    """Best-effort executable check. Never launches binaries or reads config files."""
    if client in _clients.TOOLS:
        found = _clients.search(client)
        if not found:
            for cand in _extra_bin_candidates().get(client, ()):
                p = Path(cand)
                try:
                    if p.is_absolute() and p.is_file() and os.access(p, os.X_OK):
                        found = str(p)
                        break
                except OSError:
                    continue
        if found:
            try:
                return _clients.executable(client, found)
            except (ValueError, OSError):
                return ""
        return ""
    # qwen / opencode: inspect PATH and known bin dirs without launching.
    found = _clients.search(client)
    return found or ""


def _grant_status(d: dict[str, Any], g: dict[str, Any]) -> str:
    now = time.time()
    notes: list[str] = []
    if d.get("paused"):
        notes.append("已暂停")
    expires = g.get("expires", 0)
    if not isinstance(expires, (int, float)) or isinstance(expires, bool) or expires <= now:
        notes.append("已过期")
    used = g.get("used", 0)
    calls = g.get("calls", 0)
    if isinstance(used, int) and isinstance(calls, int) and used >= calls:
        notes.append("次数已用完")
    t = d.get("panelActive")
    try:
        valid = g.get("adoption") == stable_adoption.workshop(g, t, CORE, system_user())
    except (ValueError, OSError, TypeError):
        valid = False
    if not valid or g.get("revoked") or g.get("rev") != d.get("rev"):
        notes.append("原安装或授权已变化，请重新核对")
    if not isinstance(t, dict) or (g.get("teamHash") and canonical_digest(t) != g["teamHash"]):
        notes.append("分工已变，请核对")
    if isinstance(t, dict) and t.get("old") and g.get("old") == "none":
        notes.append("原工具分工未排除，不能新发")
    lead = g.get("lead") or {}
    full = f"{lead.get('provider', '')}/{lead.get('model', '')}".strip("/")
    left = max(0, calls - used) if isinstance(used, int) and isinstance(calls, int) else 0
    if notes:
        return "已登记 · " + " · ".join(notes)
    clock = time.strftime("%m-%d %H:%M", time.localtime(expires))
    return f"已登记 · 主导 {full} · 余 {left}/{calls} 次 · 有效期至 {clock}"


def _list_clients(d: dict[str, Any]) -> list[dict[str, Any]]:
    grants = d.get("nativeGrants") if isinstance(d.get("nativeGrants"), dict) else {}
    out: list[dict[str, Any]] = []
    for cid, name, mode in CLIENT_SPECS:
        detected = bool(_detect_client(cid))
        if mode == "opencode_plugin":
            bg = d.get("beaverGrant")
            connected = isinstance(bg, dict) and bool(bg.get("id"))
            if connected:
                detail = "已通过原有 OpenCode 插件入口登记"
            else:
                detail = "日常接入需自备 OpenCode 配置，Mac 随包宿主仅供离线实操"
        elif mode == "unsupported":
            connected = False
            detail = "仅识别入口和成员预设，尚不能核实原聊天每轮材料，未开放自动派单"
        else:
            g = grants.get(cid)
            if isinstance(g, dict) and g.get("id"):
                connected = True
                detail = _grant_status(d, g)
            else:
                connected = False
                if cid == "codex":
                    detail = "未登记 · 支持 MCP 元数据与本机会话记录自动归属"
                elif cid == "codebuddy":
                    detail = "未登记 · 支持 MCP 元数据与 UserPromptSubmit 钩子自动归属"
                elif cid == "qwen":
                    detail = "未登记 · 支持一次性凭条、三段钩子与会话记录自动归属"
                else:
                    detail = "未登记 · 支持一次性凭条、三段钩子与会话记录自动归属"
                if not detected:
                    detail += "（未在当前 PATH 发现可执行文件，仍可按说明手动配置）"
        out.append(
            {
                "id": cid,
                "name": name,
                "detected": detected,
                "connected": connected,
                "detail": detail,
            }
        )
    return out


def _grants_summary(d: dict[str, Any]) -> dict[str, dict[str, Any]]:
    grants = d.get("nativeGrants") if isinstance(d.get("nativeGrants"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for cid, g in grants.items():
        if cid not in NATIVE_SUPPORTED or not isinstance(g, dict):
            continue
        projects = list((g.get("projects") or {}).keys())
        lead = g.get("lead") or {}
        scope = "marked"
        if projects:
            p0 = g["projects"].get(projects[0]) or {}
            scope = p0.get("scope", "marked")
        out[cid] = {
            "token": g.get("id", ""),
            "project": projects[0] if projects else "",
            "model": f"{lead.get('provider', '')}/{lead.get('model', '')}".strip("/"),
            "used": g.get("used", 0),
            "calls": g.get("calls", 0),
            "expires": int(g.get("expires", 0)),
            "scope": scope,
            "manual": bool(g.get("manual", False)),
            "rev": g.get("rev", 0),
        }
    return out


def _canon_origin(url: str) -> tuple[tuple[str, str, int], str]:
    scheme, host, port, path = _parse_url(url)
    check(path.endswith("/chat/completions"), "仅支持标准文字地址（须以 /chat/completions 结尾）")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None:
        check(not addr.is_unspecified, "接口地址不能为未指定 IP")
        if isinstance(addr, ipaddress.IPv6Address):
            host = addr.compressed
    origin = (scheme, host, port)
    host_fmt = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    text = f"{scheme}://{host_fmt}" if port == default_port else f"{scheme}://{host_fmt}:{port}"
    return origin, text


def _shell_join(parts: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return " ".join(shlex.quote(p) for p in parts)


def build_instructions(
    home: Path,
    client: str,
    grant_id: str,
    project: str,
    connections: dict[str, dict[str, Any]],
) -> str:
    py = str(Path(sys.executable).resolve())
    stdio_script = str(CORE / "host_stdio.py")
    hook_script = str(CORE / "host_hook.py")
    mcp_args = [
        "-IB",
        stdio_script,
        "--home",
        str(home),
        "--host",
        client,
        "--grant",
        grant_id,
        "--project",
        project,
    ]
    hook_cmd = _shell_join(
        [
            py,
            "-IB",
            hook_script,
            "--home",
            str(home),
            "--host",
            client,
            "--grant",
            grant_id,
            "--project",
            project,
        ]
    )
    env_vars = sorted({c["key_env"] for c in connections.values() if c.get("key_env")})
    env_note = (
        "凭据提醒：启动客户端前请在环境中设置以下变量名（工坊未保存密钥值）：" + "、".join(env_vars)
        if env_vars
        else "凭据提醒：本次所有帮手渠道均无需密钥环境变量。"
    )
    common_tail = (
        f"\n\n{env_note}\n"
        "安全提醒：工坊未修改任何客户端全局或项目配置。上述 grant 仅限本机该项目使用，"
        "请勿提交到公开仓库或发给他人；停用时请先在面板撤销授权，再手动移除对应配置片段。"
    )

    if client == "codex":
        add_cmd = _shell_join(["codex", "mcp", "add", "beaver", "--", py, *mcp_args])
        toml_block = (
            "[mcp_servers.beaver]\n"
            f"command = {json.dumps(py, ensure_ascii=False)}\n"
            f"args = {json.dumps(mcp_args, ensure_ascii=False)}\n"
        )
        return (
            "Codex 接入说明（请手动执行其一，不要同时开启旧 Codex 入口以免重复发送）：\n\n"
            "方式 A · 命令行添加（将写入你当前的 Codex MCP 配置）：\n"
            f"{add_cmd}\n\n"
            "方式 B · 仅对本项目生效（复制到项目内 .codex/config.toml，并在 Codex 中信任该项目）：\n"
            f"{toml_block}\n"
            "归属方式：通过 Codex MCP `_meta`（threadId/sessionId/callId/x-codex-turn-metadata）"
            "与 `$CODEX_HOME/sessions/` 下对应本会话的 rollout JSONL 核对当前回合与目录。"
            f"{common_tail}"
        )

    mcp_json = json.dumps(
        {"mcpServers": {"beaver": {"command": py, "args": mcp_args}}},
        ensure_ascii=False,
        indent=2,
    )

    if client == "codebuddy":
        hook_json = json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "command", "command": hook_cmd}]}
                    ]
                }
            },
            ensure_ascii=False,
            indent=2,
        )
        return (
            "CodeBuddy 接入说明（需要同时配置 MCP 与 UserPromptSubmit 钩子，请手动合并到项目配置）：\n\n"
            "1. MCP 配置片段（合并到项目内 .mcp.json 或 .codebuddy/mcp.json）：\n"
            f"{mcp_json}\n\n"
            "2. 钩子配置片段（合并到项目内 .codebuddy/settings.json）：\n"
            f"{hook_json}\n\n"
            "归属方式：通过 `tools/call` 的 `_meta`（`workbuddy.ai/conversationId`、"
            "`workbuddy.ai/requestId`、`modelId`）与 `UserPromptSubmit` 钩子记录的 "
            "`session_id`、`generation_id`、`model`、`prompt` 一一核对。"
            f"{common_tail}"
        )

    three_hooks = json.dumps(
        {
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": hook_cmd}]}
                ],
                "PreToolUse": [
                    {
                        "matcher": "mcp__beaver__team",
                        "hooks": [{"type": "command", "command": hook_cmd}],
                    }
                ],
                "PostToolUse": [
                    {
                        "matcher": "mcp__beaver__team",
                        "hooks": [{"type": "command", "command": hook_cmd}],
                    }
                ],
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    if client == "qwen":
        return (
            "千问 CLI 接入说明（请手动合并到项目内 .qwen/settings.json，切勿改动工具名 beaver）：\n\n"
            "1. MCP 配置片段：\n"
            f"{mcp_json}\n\n"
            "2. 三段钩子配置片段：\n"
            f"{three_hooks}\n\n"
            "归属方式：MCP 仅返回一次性凭条 `gate-...`，真正核对与派发在 `PostToolUse` 钩子中完成，"
            "交叉核对凭条、`PreToolUse`、`UserPromptSubmit` 与本会话 JSONL，结果通过 `additionalContext` 返回。"
            f"{common_tail}"
        )

    # claude
    return (
        "Claude Code 接入说明（请手动合并到项目本地配置，切勿改动服务器名 beaver）：\n\n"
        "1. MCP 配置片段（合并到项目内 .mcp.json）：\n"
        f"{mcp_json}\n\n"
        "2. 三段钩子配置片段（合并到项目内 .claude/settings.local.json）：\n"
        f"{three_hooks}\n\n"
        "归属方式：MCP 仅返回一次性凭条 `gate-...`，真正核对与派发在 `PostToolUse` 钩子中完成，"
        "交叉核对凭条、`PreToolUse`、`UserPromptSubmit` 与 `transcript_path` 对应会话 JSONL，结果通过 `additionalContext` 返回。"
        f"{common_tail}"
    )


def _host_team(d: dict[str, Any], host: str) -> dict[str, Any]:
    """Use the adopted host's lead role only in this request's routing copy."""
    t = _panel.active_team(d)
    check(isinstance(t, dict) and t.get("r", [-1])[0] >= 0, "请先采用分工")
    if host in CHAT_LEADS:
        check(host in t["kinds"], "当前宿主未加入分工")
        i = t["kinds"].index(host)
        check(t["enabled"][i] and t["roles"][i][0], f"请先启用 {CLIENT_NAMES[host]} 的主导资格并采用分工")
        # choose() excludes the lead from all slots, including pinned reviews.
        # Keep the adopted order and solo setting, never promote a helper.
        t["r"][0] = i
    return t


def _prepare(d: dict[str, Any], a: dict[str, Any]) -> tuple[dict[str, Any], str, str, dict[str, Any]]:
    client = a.get("client")
    check(isinstance(client, str) and client in CLIENT_IDS, "客户端标识无效")
    if client == "opencode":
        raise ValueError("OpenCode 请使用原有「接入原聊天」插件登记流程，无需在此重复接入。")
    if client == "agy":
        raise ValueError("反重力暂不支持原聊天自动归属，无法在不依赖模型自报的前提下安全接入。")

    check(not d.get("paused"), "已暂停新单，恢复后才可登记")
    grants = d.get("nativeGrants") if isinstance(d.get("nativeGrants"), dict) else {}
    check(client not in grants, f"{CLIENT_NAMES[client]} 已有登记，请先撤销后再重新登记")

    if "rev" in a and a["rev"] is not None:
        check(type(a["rev"]) is int and a["rev"] == d["rev"], "分工版本已变，请刷新后重试")

    t = _host_team(d, client)
    check(t.get("old") == 0, "已有原工具分工，无法排除重复发送，请先改为只用工坊")
    if client == "codex":
        check(
            not d.get("chatLink", {}).get("on") and not d.get("globalLink", {}).get("on"),
            "检测到旧 Codex 入口仍在运行，为避免重复发送请先断开",
        )

    lead_idx = t["r"][0]
    lead_kind = t["kinds"][lead_idx]
    check(t["enabled"][lead_idx] and t["roles"][lead_idx][0], "已采用的主导未启用")
    if client in PANEL_KIND_BOUND:
        check(lead_kind == client, f"当前已采用的主导为 {KIND_LABELS.get(lead_kind, lead_kind)}，与所选客户端 {CLIENT_NAMES[client]} 不一致")

    adopted_model = posts.lead_model(t,lead_idx)
    raw_model = a.get("model")
    check(isinstance(raw_model, str) and bool(raw_model.strip()), "请提供主导型号")
    prov, mod, full_model = normalize_model(client, raw_model)
    if "/" in adopted_model:
        check(raw_model == adopted_model, "所选主导型号与已采用分工不一致")
    else:
        check(mod == adopted_model, "所选主导型号与已采用分工不一致")

    raw_project = a.get("project")
    check(isinstance(raw_project, str) and bool(raw_project) and not _has_ctl(raw_project), "请提供有效的项目目录")
    proj_path = Path(raw_project)
    check(proj_path != Path("/"), "请选择具体项目目录，不能选择根目录")
    proj_id = identity(proj_path)
    proj_str = str(proj_path)

    calls = a.get("calls")
    hours = a.get("hours")
    check(type(calls) is int and 1 <= calls <= 1_000_000, "授权次数须为 1 到 1000000 的整数")
    check(type(hours) is int and 1 <= hours <= 8760, "授权时限须为 1 到 8760 小时的整数")

    scope = a.get("scope", "marked")
    if scope is None:
        scope = "marked"
    check(scope in ("marked", "all"), "可发范围仅支持 marked 或 all")

    manual = a.get("manual", False)
    if manual is None:
        manual = False
    check(type(manual) is bool, "manual 须为布尔值")

    permission = a.get("permission", "ask")
    if permission is None:
        permission = "ask"
    check(permission in ("ask", "allow"), "permission 须为 ask 或 allow")

    req_flags = a.get("flags")
    if req_flags is None:
        flags = list(t["flags"])
    else:
        check(type(req_flags) is list and len(req_flags) == 6 and all(type(b) is bool for b in req_flags), "flags 须为 6 个布尔值")
        flags = [bool(x and y) for x, y in zip(t["flags"], req_flags, strict=True)]

    raw_conns = a.get("connections")
    if "channel_ids" in a:
        import extension_bridge
        raw_conns = extension_bridge.assigned(L.home(), t, a["channel_ids"])
    check(isinstance(raw_conns, dict) and bool(raw_conns), "请至少提供一个已启用的帮手渠道")
    conns: dict[str, dict[str, Any]] = {}
    origin_groups: dict[tuple[str, str, int], list[str]] = {}
    origin_texts: dict[tuple[str, str, int], str] = {}
    labels: list[str] = []

    for kind, raw_c in raw_conns.items():
        check(isinstance(kind, str) and kind in t["kinds"], f"不支持的岗位：{kind}")
        check(kind != lead_kind or "modelRoles" in t, "帮手渠道不能与当前主导岗位相同")
        k_idx = t["kinds"].index(kind)
        check(t["enabled"][k_idx] and (t["roles"][k_idx][1] or t["roles"][k_idx][2] or posts.any_role(t,k_idx,posts.BOT)), f"岗位 {KIND_LABELS.get(kind, kind)} 未在已采用分工中启用")
        check(isinstance(raw_c, dict), "渠道配置格式无效")
        allowed_keys = {"url", "source", "family", "models", "remaining", "allow_unknown", "limit", "key_env", "timeout"}
        required_keys = {"url", "source", "family", "models", "remaining", "allow_unknown", "limit"}
        check(required_keys <= set(raw_c) <= allowed_keys, "渠道字段有误，不能保存密钥")
        url = raw_c["url"]
        check(isinstance(url, str) and url.startswith(("http://127.0.0.1:", "https://")), "仅支持本机 127.0.0.1 或 HTTPS 标准文字地址")
        origin, origin_text = _canon_origin(url)
        fam = raw_c["family"]
        check(isinstance(fam, str) and _FAMILY_RE.fullmatch(fam.lower()) is not None, "家族名无效")
        fam = fam.lower()
        models = raw_c["models"]
        check(
            isinstance(models, dict)
            and bool(models)
            and all(
                isinstance(m, str)
                and _MODEL_RE.fullmatch(m) is not None
                and isinstance(effs, list)
                and bool(effs)
                and all(isinstance(e, str) and bool(e) and not _has_ctl(e) for e in effs)
                for m, effs in models.items()
            ),
            "渠道型号与档位无效",
        )
        # One local execution-only provider may offer several known families.
        families = {_model_family(m) for m in models}
        mixed = (fam == "unknown" and len(families) > 1 and all(families)
                 and client == "codex" and url.startswith("http://127.0.0.1:")
                 and t["roles"][k_idx][1] and not t["roles"][k_idx][2])
        if "modelRoles" in t:
            mixed=fam=="unknown" and all(families)
            check(not t["modelRoles"]["sources"][k_idx] or "channel_ids" in a,"请按已采用的渠道编号登记")
            check(all(m in t["catalog"][k_idx] and not posts.self_target(t,k_idx,m)
                      and any(posts.allows(t,k_idx,m,r) for r in (1,2,3)) for m in models),"型号未获岗位或与主导相同")
        for m in models:
            mf = _model_family(m) or "unknown"
            check(mixed or mf == "unknown" or mf == fam, f"型号 {m} 与家族 {fam} 不符")
        conn = {
            "url": url,
            "source": raw_c["source"],
            "family": fam,
            "models": {m: list(effs) for m, effs in models.items()},
            "remaining": raw_c["remaining"],
            "allow_unknown": raw_c["allow_unknown"],
            "limit": raw_c["limit"],
        }
        if "key_env" in raw_c:
            ke = raw_c["key_env"]
            check(isinstance(ke, str) and _KEY_ENV_RE.fullmatch(ke) is not None, "只可引用 BEAVER_KEY_ 开头的专用环境变量名")
            conn["key_env"] = ke
        if "timeout" in raw_c:
            conn["timeout"] = raw_c["timeout"]
        conns[kind] = conn
        origin_groups.setdefault(origin, []).append(kind)
        origin_texts[origin] = origin_text
        auth_desc = f"环境变量 {conn['key_env']}（仅存变量名）" if conn.get("key_env") else "无需密钥"
        model_desc = "，".join(f"{m}（{', '.join(v)}）" for m, v in conn["models"].items())
        labels.append(f"- {KIND_LABELS[kind]} · 家族 {fam} · {url}\n  型号：{model_desc}\n  凭据：{auth_desc}")

    lead_family = _model_family(adopted_model) or "unknown"
    has_reviewer = any(t["roles"][t["kinds"].index(k)][2] for k in conns)
    check(lead_family != "unknown" or not has_reviewer, "主导家族未知，不能授权正式评审")

    spec = {
        "projects": {proj_str: {"scope": scope, "handoff": bool(flags[4])}},
        "expires": int(time.time()) + 3600 * hours,
        "calls": calls,
        "permission": permission,
        "lead": {
            "kind": lead_kind,
            "provider": prov,
            "model": mod,
            "family": lead_family,
        },
        "connections": conns,
        "flags": flags,
        "manual": manual,
        "old": "none",
        "allow_rules": True,
    }
    checked = validated(copy.deepcopy(spec),model_scoped="modelRoles" in t)
    checked.pop("expires")
    if "channel_ids" in a:
        checked["channel_ids"] = list(a["channel_ids"])

    book = _panel.read_book(d)
    eff_flags = list(flags)
    if manual:
        eff_flags[5] = False
    actions_desc = "、".join(lbl for lbl, on in zip(ACTION_LABELS, eff_flags) if on) or "全部关闭"
    shared_notes = [
        "同源共享（共享并发与耗尽拦截）：" + "、".join(KIND_LABELS[k] for k in grp) + f"（{origin_texts[orig]}）"
        for orig, grp in origin_groups.items()
        if len(grp) >= 2
    ]
    summary_lines = [
        f"客户端：{CLIENT_NAMES[client]}（{client}）",
        f"项目目录：{proj_str}",
        f"主导：{full_model}（由原客户端运行，工坊不读取其凭据）",
        "帮手渠道：",
        *labels,
        *shared_notes,
        "可发范围：仅允许发送本轮“可发：”开头的行。" if scope == "marked" else "可发范围：允许从本轮整段消息选择材料。",
        f"有效权限：{actions_desc}",
        "验收方式：需本人最终确认。" if manual else "验收方式：按已采用的验收权限处理。",
        f"额度限制：有效 {hours} 小时，帮手最多 {calls} 次（含返工）。",
        f"规则手册：{book['origin']}",
        "归属与安全：以宿主提交的元数据/钩子或本机会话记录核对，不靠模型自报、不扫描其他窗口、不修改客户端全局设置。请确认原工具不会重复发送。",
    ]
    summary = "\n".join(summary_lines)
    team_hash = canonical_digest(d["panelActive"])
    token = canonical_digest(
        [
            d["rev"],
            d.get("nativeEpoch", 0),
            client,
            proj_str,
            proj_id,
            hours,
            calls,
            scope,
            manual,
            permission,
            checked,
            summary,
            team_hash,
            canonical_digest(book),
        ]
    )
    meta = {
        "client": client,
        "project": proj_str,
        "hours": hours,
        "teamHash": team_hash,
        "bookKey": _responsibility.book_key(book),
    }
    return checked, token, summary, meta


def _unique_grant_id(d: dict[str, Any], client: str) -> str:
    used: set[str] = set()
    bg = d.get("beaverGrant")
    if isinstance(bg, dict) and isinstance(bg.get("id"), str):
        used.add(bg["id"])
    grants = d.get("nativeGrants")
    if isinstance(grants, dict):
        for g in grants.values():
            if isinstance(g, dict) and isinstance(g.get("id"), str):
                used.add(g["id"])
    for _ in range(16):
        cand = f"nh-{client}-{secrets.token_hex(16)}"
        if cand not in used:
            return cand
    raise ValueError("无法生成唯一登记标识")


def panel(home: Path, a: dict[str, Any]) -> dict[str, Any]:
    """Panel RPC for native host onboarding: list / preview / connect / revoke."""
    root = verify_home(home, require_db=False)
    check(isinstance(a, dict), "请求参数须为字典")
    cmd = a.get("cmd")
    check(cmd in ("list", "preview", "connect", "revoke"), "未知操作 cmd")

    with L.use_home(root), L.store() as d:
        if cmd == "list":
            res: dict[str, Any] = {
                "clients": _list_clients(d),
                "rev": d["rev"],
                "paused": bool(d.get("paused")),
                "grants": _grants_summary(d),
            }
            req_client = a.get("client")
            if isinstance(req_client, str) and req_client in CLIENT_IDS:
                g = (d.get("nativeGrants") or {}).get(req_client) if isinstance(d.get("nativeGrants"), dict) else None
                res["token"] = g["id"] if isinstance(g, dict) and isinstance(g.get("id"), str) else ""
            return res

        if cmd == "revoke":
            client = a.get("client")
            check(isinstance(client, str) and client in CLIENT_IDS, "客户端标识无效")
            if client == "opencode":
                raise ValueError("OpenCode 请在原有「接入原聊天」页面撤销登记。")
            grants = d.get("nativeGrants")
            g = grants.get(client) if isinstance(grants, dict) else None
            tok = a.get("token")
            if not isinstance(g, dict):
                check(tok is None, "登记已变或不存在，请刷新核对")
                return {
                    "clients": _list_clients(d),
                    "rev": d["rev"],
                    "client": client,
                    "message": "无生效登记",
                }
            if tok is not None:
                check(isinstance(tok, str) and bool(tok) and tok == g.get("id"), "撤销凭据无效或登记已变，请刷新核对")
            del grants[client]
            d["nativeEpoch"] = d.get("nativeEpoch", 0) + 1
            return {
                "clients": _list_clients(d),
                "rev": d["rev"],
                "client": client,
                "message": f"已撤销 {CLIENT_NAMES[client]} 授权。旧连接立即失效，历史工单保留；请按需手动移除客户端配置片段。",
            }

        checked, token, summary, meta = _prepare(d, a)
        if cmd == "preview":
            return {
                "clients": _list_clients(d),
                "rev": d["rev"],
                "client": meta["client"],
                "token": token,
                "summary": summary,
            }

        # connect
        req_tok = a.get("token")
        check(isinstance(req_tok, str) and req_tok == token, "确认后设置有变化，请重新预览")
        client = meta["client"]
        gid = _unique_grant_id(d, client)
        now = int(time.time())
        record = dict(
            checked,
            id=gid,
            host=client,
            used=0,
            expires=now + 3600 * meta["hours"],
            teamHash=meta["teamHash"],
            bookKey=meta["bookKey"],
            rev=d["rev"],
            created=now,
        )
        record["adoption"] = stable_adoption.workshop(record, d["panelActive"], CORE, system_user())
        d.setdefault("nativeGrants", {})[client] = record
        d["nativeEpoch"] = d.get("nativeEpoch", 0) + 1
        instructions = build_instructions(root, client, gid, meta["project"], record["connections"])
        return {
            "clients": _list_clients(d),
            "rev": d["rev"],
            "client": client,
            "token": gid,
            "instructions": instructions,
            "message": f"已登记 {CLIENT_NAMES[client]}。请按下方说明手动配置（工坊未修改任何全局设置）。",
        }


def authorized(d: dict[str, Any], x: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Validate a native-host request and return (stored_g, p, t) matching beaver_live.authorized."""
    check(isinstance(d, dict) and isinstance(x, dict), "工坊已暂停、撤权或过期")
    host = x.get("host")
    check(isinstance(host, str) and host in NATIVE_SUPPORTED, "不支持的宿主客户端")
    grant_id = x.get("grant")
    check(isinstance(grant_id, str) and _GRANT_ID_RE.fullmatch(grant_id) is not None
          and grant_id.startswith(f"nh-{host}-"), "工坊已暂停、撤权或过期")
    grants = d.get("nativeGrants")
    check(isinstance(grants, dict), "工坊已暂停、撤权或过期")
    g = grants.get(host)
    check(isinstance(g, dict) and g.get("id") == grant_id and g.get("host") == host, "工坊已暂停、撤权或过期")

    check(not g.get("revoked") and g.get("rev") == d.get("rev")
          and g.get("adoption") == stable_adoption.workshop(g, d.get("panelActive"), CORE, system_user()),
          "安装、来源、分工或授权已变化，请重新核对原登记")
    # Enforce strict grant id uniqueness across all hosts and OpenCode beaverGrant.
    bg = d.get("beaverGrant")
    check(not (isinstance(bg, dict) and bg.get("id") == grant_id), "登记标识冲突，请撤销后重新登记")
    for other_host, other_g in grants.items():
        if other_host != host and isinstance(other_g, dict):
            check(other_g.get("id") != grant_id, "登记标识冲突，请撤销后重新登记")

    expires = g.get("expires")
    check(
        type(expires) in (int, float)
        and math.isfinite(expires)
        and time.time() < expires
        and not d.get("paused"),
        "工坊已暂停、撤权或过期",
    )
    used = g.get("used")
    calls = g.get("calls")
    check(type(used) is int and type(calls) is int and calls > 0 and 0 <= used <= calls, "授权次数记录异常，请重新登记")

    proj = x.get("project")
    check(isinstance(proj, str) and bool(proj) and not _has_ctl(proj), "项目未登记或已变更")
    projects = g.get("projects")
    check(isinstance(projects, dict), "项目未登记或已变更")
    p = projects.get(proj)
    check(isinstance(p, dict) and p.get("identity") == identity(Path(proj)), "项目未登记或已变更")
    check(p.get("scope") in ("marked", "all") and type(p.get("handoff")) is bool, "项目权限记录异常")

    t = _host_team(d, host)
    check(t.get("old") == 0 and g.get("old") == "none", "已有原工具分工，拒绝重复发送，请先改为只用工坊")
    if host == "codex":
        check(
            not d.get("chatLink", {}).get("on") and not d.get("globalLink", {}).get("on"),
            "检测到旧 Codex 入口仍在运行，为避免重复发送请先断开",
        )

    i = t["r"][0]
    lead = g.get("lead")
    check(
        isinstance(lead, dict)
        and {"kind", "provider", "model", "family"} <= set(lead)
        and all(isinstance(lead[k], str) and bool(lead[k]) for k in ("kind", "provider", "model", "family")),
        "主导绑定异常，请重新登记",
    )
    adopted_model = posts.lead_model(t,i)
    expected_full = f"{lead['provider']}/{lead['model']}"
    model_matches = adopted_model == lead["model"] or adopted_model == expected_full
    kind_matches = t["kinds"][i] == lead["kind"] and (host not in PANEL_KIND_BOUND or t["kinds"][i] == host)
    req_model = x.get("model")
    check(
        t["enabled"][i]
        and t["roles"][i][0]
        and kind_matches
        and model_matches
        and isinstance(req_model, str)
        and "/" in req_model
        and req_model == expected_full,
        "原聊天与已采用的主导不一致",
    )

    if not x.get("guide"):
        for field in ("sid", "turn", "cid", "instance"):
            val = x.get(field)
            check(isinstance(val, str) and bool(val) and not _has_ctl(val), "无原聊天凭据")
    elif "sid" in x and x["sid"] is not None:
        check(isinstance(x["sid"], str) and bool(x["sid"]) and not _has_ctl(x["sid"]), "无原聊天凭据")

    if g.get("bookKey") and g["bookKey"] != _responsibility.book_key(_panel.read_book(d)):
        raise ValueError("手册来源或内容已变，核对后重新登记，未发送")
    check(g.get("allow_rules") is True, "未允许主导读取协作规则")
    g_flags = g.get("flags")
    check(type(g_flags) is list and len(g_flags) == 6 and all(type(b) is bool for b in g_flags), "授权权限记录异常")
    check(type(g.get("manual")) is bool, "授权权限记录异常")
    check(isinstance(g.get("connections"), dict) and bool(g["connections"]), "尚未授权文字连接")

    t["flags"] = [bool(a and b) for a, b in zip(t["flags"], g_flags, strict=True)]
    if g["manual"]:
        t["flags"][5] = False
    return g, p, t
