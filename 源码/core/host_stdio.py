"""Local MCP stdio adapter for native chat hosts (Codex, CodeBuddy, Qwen, Claude).

Speaks newline-delimited JSON-RPC 2.0 over stdin/stdout (MCP stdio transport).
- codex / codebuddy: resolves host metadata + verified hook/session record and
  calls `beaver_live.run(home, x)` directly.
- qwen / claude: returns a single-use `gate-<32hex>` nonce; `host_hook.py`
  verifies the nonce, hooks, and transcript in `PostToolUse` before dispatch.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from beaver_register import check, identity  # noqa: E402
import host_context as HC  # noqa: E402
import native_hosts as NH  # noqa: E402

_MAX_LINE_BYTES = 1024 * 1024
_SERVER_INFO = {"name": "beaver-native", "version": "0.1.18"}


def _iter_lines(stream: Any):
    fd = stream.fileno()
    buf = bytearray()
    while True:
        try:
            chunk = os.read(fd, 65536)
        except InterruptedError:
            continue
        except OSError:
            return
        if not chunk:
            if buf:
                yield bytes(buf)
            return
        buf.extend(chunk)
        while b"\n" in buf:
            line, _, rest = buf.partition(b"\n")
            buf = bytearray(rest)
            yield bytes(line)
        if len(buf) > _MAX_LINE_BYTES:
            return


def _write_json(obj: dict[str, Any]) -> None:
    data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    out = sys.stdout.buffer
    out.write(data)
    out.flush()


def _err_resp(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"isError": is_error, "content": [{"type": "text", "text": text}]}


def _format_stop(reason: str) -> str:
    return json.dumps({"stop": reason[:200]}, ensure_ascii=False, separators=(",", ":"))


class Server:
    def __init__(self, home: Path, host: str, grant: str, project: str, *, family_port=None) -> None:
        self.home = NH.verify_home(home, require_db=True)
        check(host in NH.NATIVE_SUPPORTED, "不支持的宿主客户端")
        check(NH._GRANT_ID_RE.fullmatch(grant) is not None and grant.startswith(f"nh-{host}-"), "登记标识与宿主不符")
        proj_path = Path(project)
        identity(proj_path)
        self.host = host
        self.grant = grant
        self.project = str(proj_path)
        if family_port is None:
            from trusted_install import load_port
            family_port=load_port(self.home,host,grant,self.project)
        self.family_port = family_port
        self.instance = uuid.uuid4().hex
        self._seen_ids: set[tuple[str, Any]] = set()

    def _record_rpc_id(self, req_id: Any) -> bool:
        if req_id is None or isinstance(req_id, bool) or not isinstance(req_id, (int, str)):
            return False
        key = (type(req_id).__name__, req_id)
        if key in self._seen_ids:
            return False
        self._seen_ids.add(key)
        if len(self._seen_ids) > 16384:
            self._seen_ids.clear()
            self._seen_ids.add(key)
        return True

    def handle_call(self, req_id: Any, params: Any) -> dict[str, Any]:
        check(isinstance(params, dict), "调用参数无效")
        name = params.get("name")
        check(name == HC.MCP_TOOL_NAME, "未知工具名称")
        raw_args = params.get("arguments")
        clean_args = HC.validate_args({} if raw_args is None else raw_args)
        if clean_args["action"] in ("bot_discuss", "bot_read"):
            check(self.host in NH.CHAT_LEADS, "该宿主尚未接入 Bot 讨论")

        if self.host in HC.GATE_HOSTS:
            nonce = HC.issue_gate(self.home, self.host, self.grant, self.project, clean_args, self.instance)
            return _tool_result(nonce, is_error=False)

        if self.host == "codex":
            ctx = HC.resolve_codex(self.home, self.grant, self.project, params, clean_args)
        elif self.host == "codebuddy":
            ctx = HC.resolve_codebuddy(self.home, self.grant, self.project, params, req_id, self.instance, clean_args)
        else:
            raise ValueError("不支持的宿主客户端")

        result = HC.dispatch_verified(self.home, self.grant, self.instance, ctx, clean_args, family_port=self.family_port)
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        return _tool_result(text, is_error=False)

    def handle_request(self, req: Any) -> dict[str, Any] | None:
        if not isinstance(req, dict):
            return _err_resp(None, -32600, "Invalid Request")
        if "id" not in req:
            # JSON-RPC notification (e.g. notifications/initialized).
            return None
        req_id = req["id"]
        if not self._record_rpc_id(req_id):
            safe_id = req_id if isinstance(req_id, (int, str)) and not isinstance(req_id, bool) else None
            return _err_resp(safe_id, -32600, "Invalid or duplicate request id")
        method = req.get("method")
        if not isinstance(method, str):
            return _err_resp(req_id, -32600, "Invalid Request")
        params = req.get("params")
        if params is None:
            params = {}

        if method == "initialize":
            pv = params.get("protocolVersion") if isinstance(params, dict) else None
            proto = pv if isinstance(pv, str) and 0 < len(pv) <= 32 else "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": _SERVER_INFO,
                    "instructions": HC.MCP_INSTRUCTIONS,
                "beaverManaged": self.family_port is not None,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": [HC.TEAM_TOOL]}}
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
        if method == "resources/templates/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
        if method == "tools/call":
            try:
                res = self.handle_call(req_id, params)
            except ValueError as exc:
                res = _tool_result(_format_stop(str(exc)), is_error=True)
            except Exception:
                res = _tool_result(_format_stop("无法核实状态，停止并查原单"), is_error=True)
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        return _err_resp(req_id, -32601, "Unsupported method")


def main(argv: list[str] | None = None) -> int:
    if hasattr(os, "umask"):
        os.umask(0o077)
    check(not os.getenv("LEGION_WORKER") and not os.getenv("LEGION_LAUNCH"), "执行端或独立主导不能重复接入")
    parser = argparse.ArgumentParser(description="Beaver Workshop native MCP stdio server")
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--host", required=True, choices=sorted(NH.NATIVE_SUPPORTED))
    parser.add_argument("--grant", required=True)
    parser.add_argument("--project", required=True)
    ns = parser.parse_args(argv)
    server = Server(ns.home, ns.host, ns.grant, ns.project)

    for raw in _iter_lines(sys.stdin.buffer):
        if len(raw) > _MAX_LINE_BYTES:
            _write_json(_err_resp(None, -32700, "Message too large"))
            continue
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            req = json.loads(stripped.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            _write_json(_err_resp(None, -32700, "Parse error"))
            continue
        resp = server.handle_request(req)
        if resp is not None:
            _write_json(resp)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        sys.stderr.write(str(exc)[:200] + "\n")
        raise SystemExit(1) from None
