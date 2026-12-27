"""Standalone, stateless, text-only OpenAI-compatible chat/completions client."""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

if __package__:
    from . import wait_policy
else:
    try:
        import wait_policy
    except ModuleNotFoundError as _exc:
        if _exc.name != "wait_policy":
            raise
        import sys
        from pathlib import Path

        _core_dir = str(Path(__file__).resolve().parent)
        if _core_dir not in sys.path:
            sys.path.insert(0, _core_dir)
        import wait_policy

DEFAULT_TIMEOUT = wait_policy.DEFAULT_TIMEOUT
MAX_TIMEOUT = wait_policy.MAX_TIMEOUT
MAX_REQUEST_BYTES = 1 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

_MAX_URL_LENGTH = 2048
_MAX_MODEL_LENGTH = 256
_MAX_EFFORT_LENGTH = 32
_MAX_JOB_ID_LENGTH = 128
_READ_CHUNK_SIZE = 16384
_SEND_CHUNK_SIZE = 65536

_LOOPBACK_HTTP_NETLOC_RE = re.compile(r"^127\.0\.0\.1:([1-9][0-9]{0,4})$")
_IPV6_NETLOC_RE = re.compile(r"^\[([^\]]+)\](?::([1-9][0-9]{0,4}))?$")
_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_PORT_RE = re.compile(r"^[1-9][0-9]{0,4}$")
_ENV_NAME_RE = re.compile(r"^BEAVER_KEY_[A-Z0-9_]{1,117}$")
_EFFORT_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_KNOWN_FINISH_REASONS = frozenset(
    {
        "length",
        "content_filter",
        "tool_calls",
        "function_call",
        "error",
        "refusal",
        "max_tokens",
        "end_turn",
        "stop_sequence",
        "pause_turn",
        "cancelled",
        "canceled",
        "safety",
        "recitation",
        "model_context_window_exceeded",
        "insufficient_system_resource",
    }
)
FINISH_LABELS = frozenset({"stop", "missing", "empty", "other"}) | _KNOWN_FINISH_REASONS
WIRE_STAGES = frozenset(
    {"request", "connect", "send", "response", "body", "parse", "unknown"}
)
WIRE_CODES = frozenset(
    {
        "invalid_request",
        "missing_credential",
        "invalid_credential",
        "request_too_large",
        "timeout",
        "dns_error",
        "connection_refused",
        "connection_reset",
        "connection_closed",
        "tls_verify_failed",
        "tls_error",
        "network_error",
        "redirect",
        "http_error",
        "unsupported_encoding",
        "invalid_headers",
        "unexpected_content_type",
        "header_too_large",
        "malformed_http",
        "response_too_large",
        "empty_response",
        "response_truncated",
        "invalid_utf8",
        "invalid_json",
        "invalid_response",
        "upstream_error",
        "unexpected_object",
        "missing_id",
        "missing_model",
        "model_mismatch",
        "invalid_choices",
        "invalid_choice",
        "unexpected_choice_index",
        "unexpected_delta",
        "incomplete_finish",
        "missing_message",
        "unexpected_role",
        "unexpected_tool_call",
        "refusal",
        "empty_content",
        "invalid_content",
        "unknown_error",
    }
)


class WireError(ValueError):
    """Redacted, fixed-vocabulary error raised by send()."""

    def __init__(
        self,
        message: str,
        code: str = "unknown_error",
        *,
        stage: str = "unknown",
        finish_reason: str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code if type(code) is str and code in WIRE_CODES else "unknown_error"
        self.stage = stage if type(stage) is str and stage in WIRE_STAGES else "unknown"
        self.finish_reason = (
            finish_reason
            if type(finish_reason) is str and finish_reason in FINISH_LABELS
            else None
        )
        self.http_status = (
            http_status
            if type(http_status) is int and 100 <= http_status <= 599
            else None
        )

    def diagnostic(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "stage": self.stage}
        if self.finish_reason is not None:
            out["finish_reason"] = self.finish_reason
        if self.http_status is not None:
            out["http_status"] = self.http_status
        return out


__all__ = [
    "DEFAULT_TIMEOUT",
    "FINISH_LABELS",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "MAX_TIMEOUT",
    "WIRE_CODES",
    "WIRE_STAGES",
    "WireError",
    "send",
]


def _has_ctl(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _is_printable_ascii_token(value: str) -> bool:
    return all(0x21 <= ord(ch) <= 0x7E for ch in value)


def _parse_url(raw_url: Any) -> tuple[str, str, int, str]:
    if not isinstance(raw_url, str) or not raw_url:
        raise ValueError("route url must be a non-empty string")
    if len(raw_url) > _MAX_URL_LENGTH:
        raise ValueError("route url exceeds size limit")
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in raw_url):
        raise ValueError("route url must contain only printable ASCII without spaces")
    if "\\" in raw_url:
        raise ValueError("route url must not contain backslash")
    if "?" in raw_url:
        raise ValueError("route url must not contain query string")
    if "#" in raw_url:
        raise ValueError("route url must not contain fragment")

    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        raise ValueError("invalid route url") from None

    scheme = parsed.scheme
    if scheme not in ("http", "https") or not raw_url.lower().startswith(f"{scheme}://"):
        raise ValueError("route url must use http://127.0.0.1:<port>/<path> or https")
    if not parsed.netloc:
        raise ValueError("route url missing host")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("route url must not contain userinfo")
    if parsed.query or parsed.fragment:
        raise ValueError("route url must not contain query or fragment")

    path = parsed.path
    if not path or not path.startswith("/") or path == "/" or path.startswith("//"):
        raise ValueError("route url must include a non-root path")

    if scheme == "http":
        match = _LOOPBACK_HTTP_NETLOC_RE.fullmatch(parsed.netloc)
        if match is None:
            raise ValueError("http route url must be explicit 127.0.0.1:<port>")
        port = int(match.group(1))
        if not (1 <= port <= 65535):
            raise ValueError("route url port out of range")
        return scheme, "127.0.0.1", port, path

    netloc = parsed.netloc
    if netloc.startswith("["):
        match = _IPV6_NETLOC_RE.fullmatch(netloc)
        if match is None:
            raise ValueError("invalid https route host")
        host_part, port_str = match.group(1), match.group(2)
        if "%" in host_part:
            raise ValueError("invalid https route host")
        try:
            ipaddress.IPv6Address(host_part)
        except ValueError:
            raise ValueError("invalid https route host") from None
        host = host_part
        port = int(port_str) if port_str is not None else 443
    else:
        if ":" in netloc:
            host_part, _, port_str = netloc.partition(":")
            if not _PORT_RE.fullmatch(port_str):
                raise ValueError("invalid route url port")
            port = int(port_str)
        else:
            host_part = netloc
            port = 443
        if (
            not host_part
            or len(host_part) > 253
            or host_part.startswith(".")
            or host_part.endswith(".")
            or ".." in host_part
        ):
            raise ValueError("invalid https route host")
        if not all(_HOST_LABEL_RE.fullmatch(label) for label in host_part.split(".")):
            raise ValueError("invalid https route host")
        host = host_part.lower()

    if not (1 <= port <= 65535):
        raise ValueError("route url port out of range")
    return scheme, host, port, path


def credential_for(route):
    key_env = route.get("key_env")
    token: str | None = None
    if key_env is not None:
        if not isinstance(key_env, str) or not _ENV_NAME_RE.fullmatch(key_env):
            raise ValueError("invalid route key_env")
        raw_token = os.environ.get(key_env)
        if raw_token is None:
            raise WireError(
                "credential environment variable is not set",
                "missing_credential",
                stage="request",
            )
        if _has_ctl(raw_token):
            raise WireError("invalid credential value", "invalid_credential", stage="request")
        stripped = raw_token.strip()
        if not stripped or not _is_printable_ascii_token(stripped):
            raise WireError("invalid credential value", "invalid_credential", stage="request")
        token = stripped

    return token


def _validate_inputs(
    route: Any, text: Any, job_id: Any
) -> tuple[str, str, int, str, str, str, str | None, wait_policy.WaitPolicy]:
    if not isinstance(route, Mapping):
        raise ValueError("route must be a mapping")

    scheme, host, port, path = _parse_url(route.get("url"))

    model = route.get("model")
    if (
        not isinstance(model, str)
        or not model
        or len(model) > _MAX_MODEL_LENGTH
        or model != model.strip()
        or any(ch.isspace() for ch in model)
        or _has_ctl(model)
    ):
        raise ValueError("route model must be a non-empty string without whitespace")

    if "effort" not in route:
        raise ValueError("route missing effort")
    effort = route["effort"]
    if (
        not isinstance(effort, str)
        or len(effort) > _MAX_EFFORT_LENGTH
        or not _EFFORT_RE.fullmatch(effort)
    ):
        raise ValueError("invalid route effort")

    token = credential_for(route)

    policy = wait_policy.resolve_policy(
        route, default_timeout=DEFAULT_TIMEOUT, max_timeout=MAX_TIMEOUT
    )

    if not isinstance(text, str) or not text or not text.strip():
        raise ValueError("text must be a non-empty string")
    if len(text) > MAX_REQUEST_BYTES:
        raise WireError("request exceeds size limit", "request_too_large", stage="request")

    if (
        not isinstance(job_id, str)
        or not job_id
        or len(job_id) > _MAX_JOB_ID_LENGTH
        or not _is_printable_ascii_token(job_id)
    ):
        raise ValueError("invalid job_id")

    return scheme, host, port, path, model, effort, token, policy


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WireError("request timed out", "timeout", stage="unknown")
    return remaining


def _set_socket_timeout(sock: Any, deadline: float) -> None:
    remaining = _remaining_timeout(deadline)
    if sock is None:
        return
    try:
        if sock.fileno() != -1:
            sock.settimeout(remaining)
    except OSError:
        pass


def _validate_response_headers(resp: http.client.HTTPResponse) -> int | None:
    status = resp.status
    if type(status) is not int or not (100 <= status <= 599):
        raise WireError("malformed HTTP response status", "malformed_http", stage="response")
    if status in _REDIRECT_STATUSES:
        raise WireError(
            f"upstream redirect rejected: {status}",
            "redirect",
            stage="response",
            http_status=status,
        )
    if status < 200 or status >= 300:
        raise WireError(
            f"upstream HTTP error: {status}",
            "http_error",
            stage="response",
            http_status=status,
        )

    ce_values = resp.headers.get_all("Content-Encoding") or []
    ce_tokens = [
        item.strip().lower()
        for value in ce_values
        for item in value.split(",")
        if item.strip()
    ]
    if any(item != "identity" for item in ce_tokens):
        raise WireError("unsupported response Content-Encoding", "unsupported_encoding", stage="response")

    te_values = resp.headers.get_all("Transfer-Encoding") or []
    te_tokens = [
        item.strip().lower()
        for value in te_values
        for item in value.split(",")
        if item.strip()
    ]
    if te_values and (te_tokens != ["chunked"] or not resp.chunked):
        raise WireError("unsupported response Transfer-Encoding", "unsupported_encoding", stage="response")

    cl_values = resp.headers.get_all("Content-Length") or []
    if cl_values and te_values:
        raise WireError("conflicting response framing headers", "invalid_headers", stage="response")
    if len(cl_values) > 1:
        raise WireError("ambiguous Content-Length header", "invalid_headers", stage="response")

    content_length: int | None = None
    if len(cl_values) == 1:
        raw_cl = cl_values[0].strip()
        if not _DIGITS_RE.fullmatch(raw_cl):
            raise WireError("invalid Content-Length header", "invalid_headers", stage="response")
        if len(raw_cl.lstrip("0")) > 10:
            raise WireError("response exceeds size limit", "response_too_large", stage="response")
        content_length = int(raw_cl)
        if content_length > MAX_RESPONSE_BYTES:
            raise WireError("response exceeds size limit", "response_too_large", stage="response")
        if content_length == 0:
            raise WireError("response body is empty", "empty_response", stage="response")

    ct_values = resp.headers.get_all("Content-Type") or []
    if len(ct_values) > 1:
        raise WireError("ambiguous Content-Type header", "invalid_headers", stage="response")
    if len(ct_values) == 1:
        parts = [part.strip() for part in ct_values[0].split(";")]
        if parts[0].lower() != "application/json":
            raise WireError("unexpected response Content-Type", "unexpected_content_type", stage="response")
        for param in parts[1:]:
            if not param:
                continue
            key, sep, value = param.partition("=")
            if sep and key.strip().lower() == "charset":
                charset = value.strip().strip('"').strip("'").lower()
                if charset not in ("utf-8", "utf8"):
                    raise WireError("unsupported response charset", "unsupported_encoding", stage="response")

    return content_length


def _read_body(
    resp: http.client.HTTPResponse,
    sock: Any,
    content_length: int | None,
    tracker: wait_policy.WaitTracker,
) -> bytes:
    buf = bytearray()
    limit = content_length if content_length is not None else MAX_RESPONSE_BYTES + 1
    while len(buf) < limit:
        _set_socket_timeout(sock, tracker.deadline)
        to_read = min(_READ_CHUNK_SIZE, limit - len(buf))
        chunk = resp.read1(to_read)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > MAX_RESPONSE_BYTES:
            raise WireError("response exceeds size limit", "response_too_large", stage="body")
        if len(buf) < limit and not (resp.chunked and resp.isclosed()):
            tracker.record_progress(len(buf), time.monotonic())

    if content_length is not None and len(buf) != content_length:
        raise WireError("response body truncated", "response_truncated", stage="body")
    if resp.chunked and not resp.isclosed():
        raise WireError("response body truncated", "response_truncated", stage="body")
    if not buf:
        raise WireError("response body is empty", "empty_response", stage="body")
    return bytes(buf)


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("invalid JSON constant")


def _parse_response(raw_body: bytes, expected_model: str) -> dict[str, str]:
    try:
        decoded = raw_body.decode("utf-8")
    except UnicodeDecodeError:
        raise WireError("response is not valid UTF-8", "invalid_utf8", stage="parse") from None

    try:
        data = json.loads(decoded, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise WireError("response is not valid JSON", "invalid_json", stage="parse") from None

    if not isinstance(data, dict):
        raise WireError("response JSON must be an object", "invalid_response", stage="parse")

    if data.get("error") is not None:
        raise WireError("upstream returned error payload", "upstream_error", stage="parse")

    obj_type = data.get("object")
    if obj_type is not None and obj_type != "chat.completion":
        raise WireError("unexpected response object type", "unexpected_object", stage="parse")

    resp_id = data.get("id")
    if (
        not isinstance(resp_id, str)
        or not resp_id
        or resp_id != resp_id.strip()
        or _has_ctl(resp_id)
    ):
        raise WireError("response missing valid id", "missing_id", stage="parse")

    resp_model = data.get("model")
    if not isinstance(resp_model, str) or not resp_model:
        raise WireError("response missing valid model", "missing_model", stage="parse")
    if resp_model != expected_model:
        raise WireError("response model mismatch", "model_mismatch", stage="parse")

    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise WireError("response must contain exactly one choice", "invalid_choices", stage="parse")

    choice = choices[0]
    if not isinstance(choice, dict):
        raise WireError("response choice must be an object", "invalid_choice", stage="parse")
    if "index" in choice and (isinstance(choice["index"], bool) or choice["index"] != 0):
        raise WireError("unexpected response choice index", "unexpected_choice_index", stage="parse")
    if choice.get("delta") is not None:
        raise WireError("unexpected streaming delta in response", "unexpected_delta", stage="parse")

    finish_reason = choice.get("finish_reason")
    if type(finish_reason) is not str or finish_reason != "stop":
        if finish_reason is None:
            label = "missing"
        elif type(finish_reason) is str and not finish_reason.strip():
            label = "empty"
        elif type(finish_reason) is str and finish_reason in _KNOWN_FINISH_REASONS:
            label = finish_reason
        else:
            label = "other"
        raise WireError(
            f"incomplete response: finish_reason={label}",
            "incomplete_finish",
            stage="parse",
            finish_reason=label,
        )

    message = choice.get("message")
    if not isinstance(message, dict):
        raise WireError("response missing valid message", "missing_message", stage="parse", finish_reason="stop")
    if message.get("role") != "assistant":
        raise WireError("unexpected response message role", "unexpected_role", stage="parse", finish_reason="stop")
    if message.get("tool_calls") or message.get("function_call") is not None:
        raise WireError("unexpected tool call in response", "unexpected_tool_call", stage="parse", finish_reason="stop")
    refusal = message.get("refusal")
    if refusal is not None and refusal != "":
        raise WireError("upstream returned refusal", "refusal", stage="parse", finish_reason="stop")

    content = message.get("content")
    if content is None:
        raise WireError("response content is empty", "empty_content", stage="parse", finish_reason="stop")
    if not isinstance(content, str):
        raise WireError("response content is not text", "invalid_content", stage="parse", finish_reason="stop")
    if not content or not content.strip():
        raise WireError("response content is empty", "empty_content", stage="parse", finish_reason="stop")

    return {"id": resp_id, "model": resp_model, "text": content}


def send(route: Mapping[str, Any], text: str, job_id: str) -> dict[str, Any]:
    """Send a single stateless non-streaming user text request and return parsed output."""
    try:
        scheme, host, port, path, model, effort, token, policy = _validate_inputs(
            route, text, job_id
        )
    except WireError:
        raise
    except ValueError as exc:
        raise WireError(str(exc), "invalid_request", stage="request") from None

    from dispatch_guard import authorized_body
    body_bytes = authorized_body(route, text, job_id)
    if len(body_bytes) > MAX_REQUEST_BYTES:
        raise WireError("request exceeds size limit", "request_too_large", stage="request")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Content-Length": str(len(body_bytes)),
        "Connection": "close",
        "X-Beaver-Job": job_id,
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    tracker = policy.start(time.monotonic())
    initial_timeout = policy.base_timeout
    conn: http.client.HTTPConnection | None = None
    resp: http.client.HTTPResponse | None = None
    stage = "connect"
    try:
        if scheme == "http":
            conn = http.client.HTTPConnection(host, port=port, timeout=initial_timeout)
        else:
            context = ssl.create_default_context()
            conn = http.client.HTTPSConnection(
                host, port=port, timeout=initial_timeout, context=context
            )
        conn.connect()
        sock = conn.sock
        stage = "send"
        _set_socket_timeout(sock, tracker.deadline)
        conn.putrequest("POST", path, skip_accept_encoding=True)
        for header_name, header_value in headers.items():
            conn.putheader(header_name, header_value)
        conn.endheaders()

        for offset in range(0, len(body_bytes), _SEND_CHUNK_SIZE):
            _set_socket_timeout(sock, tracker.deadline)
            conn.send(body_bytes[offset : offset + _SEND_CHUNK_SIZE])

        stage = "response"
        _set_socket_timeout(sock, tracker.deadline)
        resp = conn.getresponse()
        content_length = _validate_response_headers(resp)
        stage = "body"
        raw_body = _read_body(resp, sock, content_length, tracker)
    except WireError as exc:
        if exc.stage == "unknown":
            raise WireError(
                str(exc),
                exc.code,
                stage=stage,
                finish_reason=exc.finish_reason,
                http_status=exc.http_status,
            ) from None
        raise
    except (TimeoutError, socket.timeout):
        raise WireError("request timed out", "timeout", stage=stage) from None
    except ssl.SSLCertVerificationError:
        raise WireError("TLS certificate verification failed", "tls_verify_failed", stage=stage) from None
    except ssl.SSLError as exc:
        if "timed out" in str(exc).lower():
            raise WireError("request timed out", "timeout", stage=stage) from None
        raise WireError("TLS error", "tls_error", stage=stage) from None
    except http.client.IncompleteRead:
        raise WireError("response body truncated", "response_truncated", stage=stage) from None
    except http.client.RemoteDisconnected:
        raise WireError("connection closed before response completed", "connection_closed", stage=stage) from None
    except http.client.LineTooLong:
        raise WireError("response header exceeds size limit", "header_too_large", stage=stage) from None
    except http.client.BadStatusLine:
        raise WireError("malformed HTTP response status", "malformed_http", stage=stage) from None
    except http.client.HTTPException:
        raise WireError("malformed HTTP response", "malformed_http", stage=stage) from None
    except socket.gaierror:
        raise WireError("host resolution failed", "dns_error", stage=stage) from None
    except ConnectionRefusedError:
        raise WireError("connection refused", "connection_refused", stage=stage) from None
    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
        raise WireError("connection reset", "connection_reset", stage=stage) from None
    except ValueError:
        raise WireError("malformed HTTP response", "malformed_http", stage=stage) from None
    except (OSError, OverflowError):
        raise WireError("network error", "network_error", stage=stage) from None
    finally:
        if resp is not None:
            resp.close()
        if conn is not None:
            conn.close()

    result = _parse_response(raw_body, model)
    values = resp.headers.get_all("X-RateLimit-Remaining-Requests") or []
    if len(values) == 1 and re.fullmatch(r"[0-9]{1,12}", values[0].strip()):
        result["requests_left"] = int(values[0])
        limits=resp.headers.get_all("X-RateLimit-Limit-Requests") or []
        if len(limits)==1 and re.fullmatch(r"[0-9]{1,12}",limits[0].strip()):
            result["requests_limit"]=int(limits[0])
    return result
