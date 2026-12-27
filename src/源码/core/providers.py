"""Provider HTTP client (OpenAI-compatible /v1 & local Ollama) and OS credential vault.

Python 3.12 standard library only. Supports macOS and Windows.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import http.client
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid

__all__ = [
    "VAULT_SERVICE",
    "DISCOVER_TIMEOUT",
    "COMPLETE_TIMEOUT",
    "MAX_OUTPUT_TOKENS",
    "MAX_DISCOVER_BYTES",
    "MAX_COMPLETE_BYTES",
    "MAX_ANSWER_CHARS",
    "validate",
    "discover",
    "complete",
    "vault_put",
    "vault_get",
    "vault_delete",
]

SUPPORTED_KINDS = frozenset({"openai", "ollama"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# 河狸工坊沿用旧版系统凭据标识，改名会导致已保存的连接无法读取。
VAULT_SERVICE = "AI-Legion-Open-v1"

DISCOVER_TIMEOUT = 15.0
COMPLETE_TIMEOUT = 60.0
MAX_OUTPUT_TOKENS = 4096
MAX_DISCOVER_BYTES = 2 * 1024 * 1024
MAX_COMPLETE_BYTES = 1 * 1024 * 1024
MAX_ANSWER_CHARS = 65536
MAX_VAULT_SECRET_BYTES = 5 * 512

# macOS Security.framework OSStatus codes
_ERR_SEC_SUCCESS = 0
_ERR_SEC_USER_CANCELED = -128
_ERR_SEC_AUTH_FAILED = -25293
_ERR_SEC_DUPLICATE_ITEM = -25299
_ERR_SEC_ITEM_NOT_FOUND = -25300
_ERR_SEC_INTERACTION_NOT_ALLOWED = -25308

# Windows Credential Manager constants (wincred.h / winerror.h)
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_ERROR_NOT_FOUND = 1168


class _RedirectBlockedError(Exception):
    """Internal sentinel raised when a server responds with HTTP 3xx redirect."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every HTTP redirect instead of following Location headers."""

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        if fp is not None:
            try:
                fp.close()
            except Exception:
                pass
        raise _RedirectBlockedError()

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


def _validate_kind(kind: str) -> str:
    if not isinstance(kind, str) or kind not in SUPPORTED_KINDS:
        raise ValueError("不支持的服务类型")
    return kind


def validate(kind: str, endpoint: str) -> str:
    """Validate provider kind and endpoint URL, returning normalized base without trailing '/'."""
    _validate_kind(kind)
    if not isinstance(endpoint, str):
        raise ValueError("接口地址必须为字符串")

    raw = endpoint.strip()
    if not raw:
        raise ValueError("接口地址不能为空")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("接口地址包含非法字符")
    if "\\" in raw:
        raise ValueError("接口地址包含非法字符")
    if "?" in raw or "#" in raw:
        raise ValueError("接口地址不允许包含查询参数或片段")

    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        raise ValueError("接口地址格式无效") from None

    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError("仅支持 HTTPS 或本地明文地址")
    if parsed.query or parsed.fragment:
        raise ValueError("接口地址不允许包含查询参数或片段")
    if not parsed.netloc:
        raise ValueError("接口地址缺少主机")
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        raise ValueError("接口地址不允许包含用户名或密码")

    netloc = parsed.netloc
    port: int | None = None
    if netloc.startswith("["):
        end_idx = netloc.find("]")
        if end_idx < 0:
            raise ValueError("接口主机格式无效")
        raw_host = netloc[1:end_idx]
        if not raw_host or "%" in raw_host:
            raise ValueError("接口主机格式无效")
        try:
            ipaddress.IPv6Address(raw_host)
        except ValueError:
            raise ValueError("接口主机格式无效") from None
        host = raw_host.lower()
        rest = netloc[end_idx + 1 :]
        if rest:
            if not rest.startswith(":") or not (
                rest[1:].isascii() and rest[1:].isdigit()
            ):
                raise ValueError("接口端口无效")
            port = int(rest[1:])
    else:
        if "[" in netloc or "]" in netloc:
            raise ValueError("接口主机格式无效")
        if ":" in netloc:
            raw_host, raw_port = netloc.split(":", 1)
            if not raw_port or not (raw_port.isascii() and raw_port.isdigit()):
                raise ValueError("接口端口无效")
            port = int(raw_port)
        else:
            raw_host = netloc
        host = raw_host.lower()
        if not host or host.startswith(".") or host.endswith(".") or ".." in host:
            raise ValueError("接口主机格式无效")

    if port is not None and not (1 <= port <= 65535):
        raise ValueError("接口端口无效")

    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise ValueError("非本地地址仅允许使用 HTTPS")

    host_fmt = f"[{host}]" if ":" in host else host
    is_default_port = (scheme == "https" and port == 443) or (
        scheme == "http" and port == 80
    )
    norm_netloc = (
        host_fmt if (port is None or is_default_port) else f"{host_fmt}:{port}"
    )
    norm_path = parsed.path.rstrip("/")
    return f"{scheme}://{norm_netloc}{norm_path}"


def _normalize_request_key(key: str | None) -> str:
    if key is None:
        return ""
    if not isinstance(key, str):
        raise ValueError("密钥格式无效")
    if any(ch in key for ch in ("\r", "\n", "\x00")):
        raise ValueError("密钥包含非法字符")
    cleaned = key.strip()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("密钥包含非法字符")
    return cleaned


def _has_default_ca(ctx: ssl.SSLContext) -> bool:
    try:
        if ctx.cert_store_stats().get("x509_ca", 0) > 0:
            return True
    except Exception:
        pass
    paths = ssl.get_default_verify_paths()
    if paths.capath and os.path.isdir(paths.capath):
        try:
            with os.scandir(paths.capath) as entries:
                if any(True for _ in entries):
                    return True
        except OSError:
            pass
    return False


def _configure_tls_context(ctx: ssl.SSLContext) -> ssl.SSLContext:
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _build_ssl_context() -> ssl.SSLContext:
    ctx: ssl.SSLContext | None
    try:
        ctx = ssl.create_default_context()
    except (OSError, ssl.SSLError):
        ctx = None

    if ctx is not None and _has_default_ca(ctx):
        return _configure_tls_context(ctx)

    bundled_ca = Path(__file__).resolve().with_name("certifi.pem")
    if bundled_ca.is_file():
        try:
            bundled_ctx = ssl.create_default_context(cafile=str(bundled_ca))
        except (OSError, ssl.SSLError):
            raise ValueError("本地根证书加载失败") from None
        try:
            if bundled_ctx.cert_store_stats().get("x509_ca", 0) <= 0:
                raise ValueError("本地根证书无效")
        except ValueError:
            raise
        except Exception:
            raise ValueError("本地根证书无效") from None
        return _configure_tls_context(bundled_ctx)

    raise ValueError("缺少可用的 HTTPS 根证书")


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    parsed = urllib.parse.urlsplit(url)
    handlers: list[urllib.request.BaseHandler] = [_NoRedirectHandler()]
    if (parsed.hostname or "").lower() in LOOPBACK_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    if parsed.scheme.lower() == "https":
        handlers.append(urllib.request.HTTPSHandler(context=_build_ssl_context()))
    return urllib.request.build_opener(*handlers)


def _http_status_error(code: int) -> str:
    if 300 <= code < 400:
        return "服务返回重定向，已拒绝"
    if code in (401, 403):
        return "接口认证失败"
    if code == 404:
        return "接口或模型不存在"
    if code == 408:
        return "请求超时"
    if code == 429:
        return "请求过于频繁"
    if 500 <= code < 600:
        return f"服务内部错误（HTTP {code}）"
    return f"请求失败（HTTP {code}）"


def _read_bounded(resp: Any, max_bytes: int) -> bytes:
    headers = getattr(resp, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        raw_len = headers.get("Content-Length")
        if isinstance(raw_len, str) and raw_len.strip().isdigit():
            if int(raw_len.strip()) > max_bytes:
                raise ValueError("服务响应超出大小限制")

    chunks: list[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        chunk = resp.read(limit - total)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise ValueError("服务响应格式无效")
        chunks.append(bytes(chunk))
        total += len(chunk)
    if total > max_bytes:
        raise ValueError("服务响应超出大小限制")
    return b"".join(chunks)


def _request_json(
    method: str,
    url: str,
    key: str,
    payload: dict[str, Any] | None,
    timeout: float,
    max_bytes: int,
    on_accept=None,
    before_send=None,
) -> Any:
    headers = {"Accept": "application/json"}
    body: bytes | None = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    try:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
    except Exception:
        raise ValueError("构造请求失败") from None

    if key:
        req.add_unredirected_header("Authorization", f"Bearer {key}")

    opener = _build_opener(url)
    if before_send is not None:
        before_send()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            if isinstance(status, int) and (status < 200 or status >= 300):
                raise ValueError(_http_status_error(status))
            if on_accept is not None and status == 200:
                # Opt-in gateway extension. A normal HTTP 200 is not proof of acceptance.
                ref = resp.headers.get("X-Request-Id", "")
                actual = resp.headers.get("X-Legion-Accepted-Model", "")
                if (
                    ref
                    and actual
                    and len(ref) <= 160
                    and len(actual) <= 180
                    and ref.isprintable()
                    and actual.isprintable()
                ):
                    on_accept(ref, actual)
            raw_bytes = _read_bounded(resp, max_bytes)
    except ValueError:
        raise
    except _RedirectBlockedError:
        raise ValueError("服务返回重定向，已拒绝") from None
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        try:
            exc.close()
        except Exception:
            pass
        raise ValueError(_http_status_error(code)) from None
    except (TimeoutError, socket.timeout):
        raise ValueError("请求超时") from None
    except ssl.SSLError:
        raise ValueError("HTTPS 证书校验失败") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise ValueError("请求超时") from None
        if isinstance(reason, ssl.SSLError):
            raise ValueError("HTTPS 证书校验失败") from None
        raise ValueError("无法连接到模型服务") from None
    except (http.client.HTTPException, OSError):
        raise ValueError("无法连接到模型服务") from None
    except Exception:
        raise ValueError("请求模型服务失败") from None

    if not raw_bytes:
        raise ValueError("服务返回空响应")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("服务响应编码无效") from None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise ValueError("服务返回无效 JSON") from None


def discover(kind: str, endpoint: str, key: str | None = "") -> list[str]:
    """Query available models for OpenAI-compatible /v1 or local Ollama.

    Empty array (`[]`) or null list field (`null`) returns `[]`.
    Missing list field, wrong schema, empty body, or transport/HTTP errors raise ValueError.
    Null or blank model entries are skipped so only non-empty model strings are returned.
    """
    base = validate(kind, endpoint)
    clean_key = _normalize_request_key(key)
    url = f"{base}/models" if kind == "openai" else f"{base}/api/tags"
    data = _request_json(
        method="GET",
        url=url,
        key=clean_key,
        payload=None,
        timeout=DISCOVER_TIMEOUT,
        max_bytes=MAX_DISCOVER_BYTES,
    )

    if not isinstance(data, dict):
        raise ValueError("模型列表响应格式无效")

    field = "data" if kind == "openai" else "models"
    if field not in data:
        raise ValueError("响应缺少模型列表")

    items = data[field]
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError("模型列表格式无效")

    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        if not isinstance(item, dict):
            raise ValueError("模型列表项格式无效")
        if kind == "openai":
            raw_name = item.get("id")
        else:
            raw_name = item.get("name")
            if not (isinstance(raw_name, str) and raw_name.strip()):
                raw_name = item.get("model")
        if isinstance(raw_name, str):
            name = raw_name.strip()
            if name and name not in seen:
                seen.add(name)
                result.append(name)
    return result


def _extract_served_model(data: dict[str, Any]) -> str:
    raw = data.get("model")
    if isinstance(raw, str) and raw.strip():
        return raw
    return ""


def _extract_openai_answer(data: dict[str, Any]) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("模型响应缺少结果")
    first = choices[0]
    if not isinstance(first, dict):
        raise ValueError("模型响应格式无效")
    message = first.get("message")
    if not isinstance(message, dict):
        raise ValueError("模型响应缺少消息内容")
    content = message.get("content")
    if isinstance(content, str):
        if not content:
            raise ValueError("模型返回空内容")
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in (
                None,
                "text",
                "output_text",
            ):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        joined = "".join(parts)
        if not joined:
            raise ValueError("模型未返回文本内容")
        return joined
    raise ValueError("模型未返回文本内容")


def _extract_ollama_answer(data: dict[str, Any]) -> str:
    if data.get("error"):
        raise ValueError("本地模型服务返回错误")
    message = data.get("message")
    if not isinstance(message, dict):
        raise ValueError("模型响应缺少消息内容")
    content = message.get("content")
    if not isinstance(content, str) or not content:
        raise ValueError("模型返回空内容")
    return content


def complete(
    kind: str,
    endpoint: str,
    key: str | None,
    model: str,
    prompt: str,
    *,
    probe: bool = False,
    include_receipt: bool = False,
    on_accept=None,
    before_send=None,
) -> dict[str, Any]:
    """Send a single non-streaming, tool-free completion request.

    Returns {"answer": str, "served": str}, where "served" comes strictly from
    the response's own "model" field ("" if absent).
    """
    base = validate(kind, endpoint)
    clean_key = _normalize_request_key(key)
    if not isinstance(model, str) or not model.strip():
        raise ValueError("模型名称不能为空")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("提示词不能为空")

    clean_model = model.strip()
    if kind == "openai":
        url = f"{base}/chat/completions"
        payload: dict[str, Any] = {
            "model": clean_model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "max_tokens": 32 if probe else MAX_OUTPUT_TOKENS,
        }
    else:
        url = f"{base}/api/chat"
        payload = {
            "model": clean_model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "options": {"num_predict": 32 if probe else MAX_OUTPUT_TOKENS},
        }

    data = _request_json(
        method="POST",
        url=url,
        key=clean_key,
        payload=payload,
        timeout=min(COMPLETE_TIMEOUT, 80) if probe else COMPLETE_TIMEOUT,
        max_bytes=MAX_COMPLETE_BYTES,
        on_accept=on_accept,
        before_send=before_send,
    )
    if not isinstance(data, dict):
        raise ValueError("模型响应格式无效")

    answer = (
        _extract_openai_answer(data)
        if kind == "openai"
        else _extract_ollama_answer(data)
    )
    if len(answer) > MAX_ANSWER_CHARS:
        raise ValueError("模型输出超出长度上限")
    result = {"answer": answer, "served": _extract_served_model(data)}
    if include_receipt:
        ref = data.get("id")
        if isinstance(ref, str) and 0 < len(ref) <= 160 and ref.isprintable():
            result["receiptId"] = ref
        usage = data.get("usage") if kind == "openai" else data
        if isinstance(usage, dict):
            keys = (
                ("prompt_tokens", "completion_tokens")
                if kind == "openai"
                else ("prompt_eval_count", "eval_count")
            )
            result["usage"] = {
                k: usage[k] for k in keys if type(usage.get(k)) is int and usage[k] >= 0
            }
    return result


# ---------------------------------------------------------------------------
# OS native credential vault (macOS Security.framework / Windows WinCred)
# ---------------------------------------------------------------------------


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_uint32),
        ("dwHighDateTime", ctypes.c_uint32),
    ]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


def _validate_ref(ref: str) -> str:
    if not isinstance(ref, str) or len(ref) != 36:
        raise ValueError("凭据标识必须为有效 UUID")
    try:
        parsed = uuid.UUID(ref)
    except ValueError:
        raise ValueError("凭据标识必须为有效 UUID") from None
    canonical = str(parsed)
    if ref.lower() != canonical:
        raise ValueError("凭据标识必须为有效 UUID")
    return canonical


def _validate_vault_secret(key: str) -> bytes:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("密钥不能为空")
    if "\x00" in key:
        raise ValueError("密钥包含非法字符")
    secret_bytes = key.encode("utf-8")
    if len(secret_bytes) > MAX_VAULT_SECRET_BYTES:
        raise ValueError("密钥长度超出限制")
    return secret_bytes


def _load_mac_vault_libs() -> tuple[Any, Any]:
    try:
        sec_path = (
            ctypes.util.find_library("Security")
            or "/System/Library/Frameworks/Security.framework/Security"
        )
        cf_path = (
            ctypes.util.find_library("CoreFoundation")
            or "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        sec = ctypes.CDLL(sec_path)
        cf = ctypes.CDLL(cf_path)

        sec.SecKeychainAddGenericPassword.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        sec.SecKeychainAddGenericPassword.restype = ctypes.c_int32

        sec.SecKeychainFindGenericPassword.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        sec.SecKeychainFindGenericPassword.restype = ctypes.c_int32

        sec.SecKeychainItemModifyAttributesAndData.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        sec.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32

        sec.SecKeychainItemDelete.argtypes = [ctypes.c_void_p]
        sec.SecKeychainItemDelete.restype = ctypes.c_int32

        sec.SecKeychainItemFreeContent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        sec.SecKeychainItemFreeContent.restype = ctypes.c_int32

        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        return sec, cf
    except Exception:
        raise ValueError("无法加载系统凭据库") from None


def _mac_status_error(status: int, action: str) -> str:
    if status == _ERR_SEC_ITEM_NOT_FOUND:
        return "未找到对应凭据"
    if status in (
        _ERR_SEC_AUTH_FAILED,
        _ERR_SEC_USER_CANCELED,
        _ERR_SEC_INTERACTION_NOT_ALLOWED,
    ):
        return f"系统凭据库拒绝{action}"
    return f"{action}系统凭据失败"


def _mac_vault_put(ref: str, secret_b: bytes) -> None:
    sec, cf = _load_mac_vault_libs()
    service_b = VAULT_SERVICE.encode("utf-8")
    account_b = ref.encode("utf-8")
    secret_buf = (ctypes.c_char * len(secret_b)).from_buffer_copy(secret_b)
    item_ref = ctypes.c_void_p(None)
    try:
        status = sec.SecKeychainAddGenericPassword(
            None,
            len(service_b),
            service_b,
            len(account_b),
            account_b,
            len(secret_b),
            ctypes.cast(secret_buf, ctypes.c_void_p),
            None,
        )
        if status == _ERR_SEC_SUCCESS:
            return
        if status == _ERR_SEC_DUPLICATE_ITEM:
            find_status = sec.SecKeychainFindGenericPassword(
                None,
                len(service_b),
                service_b,
                len(account_b),
                account_b,
                None,
                None,
                ctypes.byref(item_ref),
            )
            if find_status != _ERR_SEC_SUCCESS or not item_ref.value:
                raise ValueError(_mac_status_error(find_status, "更新")) from None
            mod_status = sec.SecKeychainItemModifyAttributesAndData(
                item_ref,
                None,
                len(secret_b),
                ctypes.cast(secret_buf, ctypes.c_void_p),
            )
            if mod_status != _ERR_SEC_SUCCESS:
                raise ValueError(_mac_status_error(mod_status, "更新")) from None
            return
        raise ValueError(_mac_status_error(status, "写入")) from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("写入系统凭据失败") from None
    finally:
        ctypes.memset(secret_buf, 0, len(secret_b))
        if item_ref.value:
            try:
                cf.CFRelease(item_ref)
            except Exception:
                pass


def _mac_vault_get(ref: str) -> str:
    sec, _ = _load_mac_vault_libs()
    service_b = VAULT_SERVICE.encode("utf-8")
    account_b = ref.encode("utf-8")
    pw_len = ctypes.c_uint32(0)
    pw_ptr = ctypes.c_void_p(None)
    try:
        status = sec.SecKeychainFindGenericPassword(
            None,
            len(service_b),
            service_b,
            len(account_b),
            account_b,
            ctypes.byref(pw_len),
            ctypes.byref(pw_ptr),
            None,
        )
        if status != _ERR_SEC_SUCCESS:
            raise ValueError(_mac_status_error(status, "读取")) from None
        if pw_len.value == 0:
            raise ValueError("凭据内容为空")
        if not pw_ptr.value:
            raise ValueError("读取系统凭据失败")
        raw = ctypes.string_at(pw_ptr.value, pw_len.value)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("凭据内容编码无效") from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("读取系统凭据失败") from None
    finally:
        if pw_ptr.value:
            try:
                sec.SecKeychainItemFreeContent(None, pw_ptr)
            except Exception:
                pass


def _mac_vault_delete(ref: str) -> None:
    sec, cf = _load_mac_vault_libs()
    service_b = VAULT_SERVICE.encode("utf-8")
    account_b = ref.encode("utf-8")
    item_ref = ctypes.c_void_p(None)
    try:
        status = sec.SecKeychainFindGenericPassword(
            None,
            len(service_b),
            service_b,
            len(account_b),
            account_b,
            None,
            None,
            ctypes.byref(item_ref),
        )
        if status == _ERR_SEC_ITEM_NOT_FOUND:
            return
        if status != _ERR_SEC_SUCCESS or not item_ref.value:
            raise ValueError(_mac_status_error(status, "删除")) from None
        del_status = sec.SecKeychainItemDelete(item_ref)
        if del_status not in (_ERR_SEC_SUCCESS, _ERR_SEC_ITEM_NOT_FOUND):
            raise ValueError(_mac_status_error(del_status, "删除")) from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("删除系统凭据失败") from None
    finally:
        if item_ref.value:
            try:
                cf.CFRelease(item_ref)
            except Exception:
                pass


def _load_win_vault_lib() -> Any:
    try:
        windll_cls = getattr(ctypes, "WinDLL", None)
        if windll_cls is None:
            raise OSError("WinDLL unavailable")
        advapi32 = windll_cls("advapi32", use_last_error=True)

        advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), ctypes.c_uint32]
        advapi32.CredWriteW.restype = ctypes.c_int32

        advapi32.CredReadW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
        ]
        advapi32.CredReadW.restype = ctypes.c_int32

        advapi32.CredDeleteW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        advapi32.CredDeleteW.restype = ctypes.c_int32

        advapi32.CredFree.argtypes = [ctypes.c_void_p]
        advapi32.CredFree.restype = None
        return advapi32
    except Exception:
        raise ValueError("无法加载系统凭据库") from None


def _win_get_last_error() -> int:
    getter = getattr(ctypes, "get_last_error", None)
    return int(getter()) if getter is not None else 0


def _win_set_last_error(code: int) -> None:
    setter = getattr(ctypes, "set_last_error", None)
    if setter is not None:
        setter(code)


def _win_target_name(ref: str) -> str:
    return f"{VAULT_SERVICE}:{ref}"


def _win_vault_put(ref: str, secret_b: bytes) -> None:
    advapi32 = _load_win_vault_lib()
    blob_buf = (ctypes.c_ubyte * len(secret_b)).from_buffer_copy(secret_b)
    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = _win_target_name(ref)
    cred.Comment = VAULT_SERVICE
    cred.CredentialBlobSize = len(secret_b)
    cred.CredentialBlob = blob_buf
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = ref
    try:
        _win_set_last_error(0)
        ok = advapi32.CredWriteW(ctypes.byref(cred), 0)
        if not ok:
            err = _win_get_last_error()
            if err == _WIN_ERROR_ACCESS_DENIED:
                raise ValueError("无权写入系统凭据")
            raise ValueError("写入系统凭据失败")
    except ValueError:
        raise
    except Exception:
        raise ValueError("写入系统凭据失败") from None
    finally:
        ctypes.memset(blob_buf, 0, len(secret_b))


def _win_vault_get(ref: str) -> str:
    advapi32 = _load_win_vault_lib()
    cred_ptr = ctypes.POINTER(_CREDENTIALW)()
    try:
        _win_set_last_error(0)
        ok = advapi32.CredReadW(
            _win_target_name(ref),
            _CRED_TYPE_GENERIC,
            0,
            ctypes.byref(cred_ptr),
        )
        if not ok:
            err = _win_get_last_error()
            if err == _WIN_ERROR_NOT_FOUND:
                raise ValueError("未找到对应凭据")
            if err == _WIN_ERROR_ACCESS_DENIED:
                raise ValueError("无权读取系统凭据")
            raise ValueError("读取系统凭据失败")
        if not bool(cred_ptr):
            raise ValueError("读取系统凭据失败")
        cred = cred_ptr.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0:
            raise ValueError("凭据内容为空")
        if not bool(cred.CredentialBlob):
            raise ValueError("凭据内容无效")
        raw = ctypes.string_at(cred.CredentialBlob, size)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("凭据内容编码无效") from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("读取系统凭据失败") from None
    finally:
        if bool(cred_ptr):
            try:
                advapi32.CredFree(ctypes.cast(cred_ptr, ctypes.c_void_p))
            except Exception:
                pass


def _win_vault_delete(ref: str) -> None:
    advapi32 = _load_win_vault_lib()
    try:
        _win_set_last_error(0)
        ok = advapi32.CredDeleteW(_win_target_name(ref), _CRED_TYPE_GENERIC, 0)
        if not ok:
            err = _win_get_last_error()
            if err == _WIN_ERROR_NOT_FOUND:
                return
            if err == _WIN_ERROR_ACCESS_DENIED:
                raise ValueError("无权删除系统凭据")
            raise ValueError("删除系统凭据失败")
    except ValueError:
        raise
    except Exception:
        raise ValueError("删除系统凭据失败") from None


def vault_put(ref: str, key: str) -> None:
    """Store or update a secret for the UUID reference using VAULT_SERVICE."""
    norm_ref = _validate_ref(ref)
    secret_b = _validate_vault_secret(key)
    if sys.platform == "darwin":
        _mac_vault_put(norm_ref, secret_b)
        return
    if sys.platform == "win32":
        _win_vault_put(norm_ref, secret_b)
        return
    raise ValueError("当前系统不支持原生凭据库")


def vault_get(ref: str) -> str:
    """Retrieve a secret for the UUID reference using VAULT_SERVICE."""
    norm_ref = _validate_ref(ref)
    if sys.platform == "darwin":
        return _mac_vault_get(norm_ref)
    if sys.platform == "win32":
        return _win_vault_get(norm_ref)
    raise ValueError("当前系统不支持原生凭据库")


def vault_delete(ref: str) -> None:
    """Delete a secret for the UUID reference using VAULT_SERVICE (idempotent if absent)."""
    norm_ref = _validate_ref(ref)
    if sys.platform == "darwin":
        _mac_vault_delete(norm_ref)
        return
    if sys.platform == "win32":
        _win_vault_delete(norm_ref)
        return
    raise ValueError("当前系统不支持原生凭据库")
