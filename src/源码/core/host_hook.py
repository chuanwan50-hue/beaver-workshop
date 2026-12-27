"""Local hook receiver for native chat hosts (CodeBuddy, Codex, Qwen, Claude).

Reads a single bounded JSON hook event from stdin and writes JSON to stdout:
- UserPromptSubmit / PreToolUse: records verified event into `legion.sqlite3`
  and prints `{}`. Failures exit 0 without writing, so unrelated chats or
  paused grants are never blocked.
- PostToolUse (qwen / claude, `mcp__beaver__team` only): verifies the single-use
  `gate-...` nonce, prior hooks, and session transcript, dispatches via
  `beaver_live.run(home, x)`, and returns `hookSpecificOutput.additionalContext`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import check, identity  # noqa: E402
import host_context as HC  # noqa: E402
import native_hosts as NH  # noqa: E402

_MAX_STDIN_BYTES = 1024 * 1024


def _emit(obj: dict[str, Any]) -> None:
    data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _post_output(payload_text: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": payload_text,
        }
    }


def _stop_text(reason: str) -> str:
    return json.dumps({"stop": reason[:200]}, ensure_ascii=False, separators=(",", ":"))


def _read_event() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(_MAX_STDIN_BYTES + 1)
    check(len(raw) <= _MAX_STDIN_BYTES, "钩子输入过大")
    if not raw.strip():
        raise ValueError("钩子输入为空")
    ev = json.loads(raw.decode("utf-8", errors="strict"))
    check(isinstance(ev, dict), "钩子输入须为对象")
    return ev


def main(argv: list[str] | None = None) -> int:
    if hasattr(os, "umask"):
        os.umask(0o077)
    if os.getenv("LEGION_WORKER") or os.getenv("LEGION_LAUNCH"):
        _emit({})
        return 0
    parser = argparse.ArgumentParser(description="Beaver Workshop native host hook receiver")
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--host", required=True, choices=sorted(NH.NATIVE_SUPPORTED))
    parser.add_argument("--grant", required=True)
    parser.add_argument("--project", required=True)
    ns = parser.parse_args(argv)

    try:
        home = NH.verify_home(ns.home, require_db=True)
        check(NH._GRANT_ID_RE.fullmatch(ns.grant) is not None, "登记标识格式无效")
        proj_path = Path(ns.project)
        identity(proj_path)
        project = str(proj_path)
        ev = _read_event()
    except Exception:
        _emit({})
        return 0

    kind = ev.get("hook_event_name")
    if not kind and ns.host == "codebuddy" and "generation_id" in ev and "prompt" in ev:
        kind = "UserPromptSubmit"

    if kind == "UserPromptSubmit":
        try:
            HC.record_prompt(home, ns.host, ns.grant, project, ev)
        except Exception:
            pass
        _emit({})
        return 0

    if kind == "PreToolUse":
        try:
            HC.record_pretool(home, ns.host, ns.grant, project, ev)
        except Exception:
            pass
        _emit({})
        return 0

    if kind == "PostToolUse":
        if ns.host not in HC.GATE_HOSTS or ev.get("tool_name") != HC.MCP_QUALIFIED_TOOL:
            _emit({})
            return 0
        try:
            ctx, clean_args, instance = HC.resolve_post_tool(home, ns.host, ns.grant, project, ev)
            from trusted_install import load_port
            port=load_port(home,ns.host,ns.grant,project)
            result = HC.dispatch_verified(home, ns.grant, instance, ctx, clean_args, family_port=port)
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            _emit(_post_output(text))
        except ValueError as exc:
            _emit(_post_output(_stop_text(str(exc))))
        except Exception:
            _emit(_post_output(_stop_text("无法核实状态，停止并查原单")))
        return 0

    _emit({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
