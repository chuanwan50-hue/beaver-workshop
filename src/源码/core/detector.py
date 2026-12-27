"""Read-only OpenCode opencode.json detector (Python 3.12 stdlib only)."""

import errno
import ipaddress
import json
import os
import pathlib
import re
import stat
from urllib.parse import urlsplit

_MAX_BYTES = 1024 * 1024
_SUPPORTED_NPM = frozenset({"@ai-sdk/openai-compatible", "@ai-sdk/openai"})
_SPECIAL_MODE_MASK = stat.S_ISUID | stat.S_ISGID | stat.S_IWOTH
_FORBIDDEN_URL_CHARS = frozenset("@?#;\\{}$%<>`\"'|^,=&")
_FORBIDDEN_NAME_CHARS = frozenset("{}$")

_LOCAL_HTTP_NETLOC_RE = re.compile(r"127\.0\.0\.1:([1-9][0-9]{0,4})")
_PORT_RE = re.compile(r"[1-9][0-9]{0,4}")
_HOST_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_PROVIDER_ID_RE = re.compile(r"[A-Za-z0-9._-]+")
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9._:/+-]+")
_KEY_ENV_RE = re.compile(r"\ABEAVER_KEY_[A-Z0-9_]{1,117}\Z", re.ASCII)
_ENV_REF_RE = re.compile(r"\A\{env:(BEAVER_KEY_[A-Z0-9_]{1,117})\}\Z", re.ASCII)
_ENV_LIKE_RE = re.compile(r"\{(?:env|file):|\$\{", re.IGNORECASE)
_DOLLAR_VAR_RE = re.compile(r"\A\s*\$[A-Za-z_][A-Za-z0-9_]*")
_SECRET_FIELD_NAMES = frozenset(
    {
        "apikey",
        "key",
        "keyenv",
        "token",
        "accesstoken",
        "authtoken",
        "idtoken",
        "refreshtoken",
        "bearertoken",
        "bearer",
        "auth",
        "authorization",
        "proxyauthorization",
        "authentication",
        "secret",
        "secretkey",
        "clientsecret",
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "credential",
        "credentials",
        "headers",
        "header",
        "apiheaders",
        "xapikey",
        "xauthtoken",
        "xaccesstoken",
        "xgoogapikey",
        "cookie",
        "cookies",
        "setcookie",
        "sessiontoken",
        "sessionid",
        "privatekey",
        "serviceaccount",
        "awsaccesskeyid",
        "awssecretaccesskey",
        "awssessiontoken",
        "subscriptionkey",
        "ocpapimsubscriptionkey",
    }
)
_HEADER_SECRET_SUBSTRS = (
    "auth",
    "token",
    "secret",
    "passw",
    "pwd",
    "cred",
    "cookie",
    "bearer",
    "apikey",
    "signature",
)
_SAFE_KEY_SUFFIX_NAMES = frozenset({"cachekey", "sortkey", "idempotencykey"})
_QUERY_PARAM_NORM_KEYS = frozenset({"queryparams", "params", "query", "searchparams"})
_MAX_SCAN_NODES = 256
_MAX_SCAN_DEPTH = 8

_SECRET_MODEL_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret[_-]?key|"
    r"password|passwd|bearer|sk-(?:proj|ant|live|svcacct|admin|org)-|"
    r"sk-[a-z0-9_]{12,}|sk-[a-z0-9_-]{20,}|"
    r"aiza[0-9a-z_-]{16,}|gh[pousr]_[a-z0-9]{16,}|"
    r"akia[0-9a-z]{16}|xox[baprs]-[a-z0-9]{10,})"
)
_SECRET_HOST_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|"
    r"password|passwd|bearer|sk-(?:proj|ant|live|svcacct|admin|org)-|"
    r"sk-[a-z0-9_]{12,}|sk-[a-z0-9_-]{20,}|"
    r"aiza[0-9a-z_-]{16,}|gh[pousr]_[a-z0-9]{16,}|"
    r"akia[0-9a-z]{16}|xox[baprs]-[a-z0-9]{10,})"
)

_ENTRY_MAP_KEYS = (
    "command",
    "commands",
    "agent",
    "agents",
    "mode",
    "mcp",
    "skill",
    "skills",
    "plugin",
    "plugins",
)
_PLUGIN_KEYS = ("plugin", "plugins")
_TOOL_MAP_KEYS = ("tool", "tools")
_PERM_KEYS = ("permission", "permissions")
_AGENT_MAP_KEYS = ("agent", "agents", "mode")
_DISABLED_TOOL_LIST_KEYS = ("disabled_tools", "disabledTools", "disabled_mcp")


class _Reject(ValueError):
    """Internal sanitized rejection converted to plain ValueError at boundary."""


def _is_printable_ascii_nospace(text: str) -> bool:
    return all(0x21 <= ord(ch) <= 0x7E for ch in text)


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in text)


def _no_dup_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise _Reject("配置文件包含重复键")
        obj[key] = value
    return obj


def _reject_constant(_token: str) -> object:
    raise _Reject("配置文件包含非标准 JSON 数值")


def _open_verified_dir(folder: pathlib.Path) -> tuple[int, os.stat_result]:
    if not isinstance(folder, pathlib.Path):
        raise _Reject("配置目录必须为 Path 对象")
    if "\x00" in str(folder):
        raise _Reject("配置目录路径无效")
    if not folder.is_absolute():
        raise _Reject("配置目录必须为无链接的绝对路径")

    for part in (folder, *folder.parents):
        try:
            pst = os.lstat(part)
        except PermissionError:
            raise _Reject("配置目录无访问权限，未修改任何配置") from None
        except (FileNotFoundError, NotADirectoryError):
            raise _Reject("指定的配置目录不存在") from None
        except OSError:
            raise _Reject("无法访问指定的配置目录") from None
        if stat.S_ISLNK(pst.st_mode):
            raise _Reject("配置目录及上级路径不能包含符号链接")

    try:
        resolved = folder.resolve(strict=True)
        lst = os.lstat(folder)
    except PermissionError:
        raise _Reject("配置目录无访问权限，未修改任何配置") from None
    except (FileNotFoundError, NotADirectoryError):
        raise _Reject("指定的配置目录不存在") from None
    except OSError:
        raise _Reject("无法访问指定的配置目录") from None

    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
        raise _Reject("指定路径不是普通目录")
    if resolved != folder:
        raise _Reject("配置目录必须为规范且无链接的绝对路径")

    flags = os.O_RDONLY
    for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC"):
        flags |= getattr(os, name, 0)
    try:
        dir_fd = os.open(folder, flags)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise _Reject("配置目录无访问权限，未修改任何配置") from None
        if exc.errno == errno.ELOOP:
            raise _Reject("配置目录不能是符号链接") from None
        if exc.errno == errno.ENOTDIR:
            raise _Reject("指定路径不是普通目录") from None
        if exc.errno == errno.ENOENT:
            raise _Reject("指定的配置目录不存在") from None
        raise _Reject("无法访问指定的配置目录") from None

    try:
        fst = os.fstat(dir_fd)
    except OSError:
        os.close(dir_fd)
        raise _Reject("无法访问指定的配置目录") from None

    if (
        not stat.S_ISDIR(fst.st_mode)
        or fst.st_dev != lst.st_dev
        or fst.st_ino != lst.st_ino
    ):
        os.close(dir_fd)
        raise _Reject("配置目录状态异常，已拒绝读取")

    return dir_fd, fst


def _read_config_bytes(folder: pathlib.Path) -> tuple[bytes, bool]:
    if os.name == "nt":
        try:
            cfg=folder/"opencode.json"
            if not folder.is_absolute() or folder.resolve()!=folder:
                raise _Reject("配置目录须为无链接绝对路径")
            for part in (cfg,folder,*folder.parents):
                if part.is_symlink() or part.is_junction():
                    raise _Reject("配置路径不可包含链接或联接")
            if os.path.lexists(folder/"opencode.jsonc"):
                raise _Reject("配置目录含 JSONC，不能安全合并")
            first=cfg.lstat()
            if not stat.S_ISREG(first.st_mode) or first.st_nlink!=1 or first.st_size>_MAX_BYTES:
                raise _Reject("配置须为无链接且不超过 1 MiB 的普通文件")
            with cfg.open("rb") as f:
                cur=os.fstat(f.fileno())
                if not os.path.samestat(first,cur) or cur.st_nlink!=1:raise _Reject("配置已变")
                value=f.read(_MAX_BYTES+1)
            if len(value)>_MAX_BYTES or not os.path.samestat(cfg.lstat(),cur):
                raise _Reject("配置已变或超长")
            return value,False
        except OSError:
            raise _Reject("不能安全读取 OpenCode 配置") from None
    dir_fd, dir_st = _open_verified_dir(folder)
    try:
        try:
            os.lstat("opencode.jsonc", dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        except PermissionError:
            raise _Reject("配置目录无访问权限，未修改任何配置") from None
        except OSError:
            raise _Reject("无法检查配置目录中的文件") from None
        else:
            raise _Reject("检测到 opencode.jsonc，拒绝 JSONC 格式或并存冲突")

        try:
            lst = os.lstat("opencode.json", dir_fd=dir_fd)
        except FileNotFoundError:
            raise _Reject("配置目录中未找到 opencode.json") from None
        except PermissionError:
            raise _Reject("配置目录无访问权限，未修改任何配置") from None
        except OSError:
            raise _Reject("无法访问配置文件") from None

        if stat.S_ISLNK(lst.st_mode):
            raise _Reject("配置文件不能是符号链接或硬链接")
        if not stat.S_ISREG(lst.st_mode):
            raise _Reject("配置文件必须为普通文件")
        if lst.st_nlink != 1:
            raise _Reject("配置文件不能是符号链接或硬链接")
        if lst.st_size > _MAX_BYTES:
            raise _Reject("配置文件超过 1 MiB 大小限制")

        flags = os.O_RDONLY
        for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC"):
            flags |= getattr(os, name, 0)
        try:
            fd = os.open("opencode.json", flags, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
                raise _Reject("配置文件不能是符号链接或硬链接") from None
            if exc.errno in (errno.EACCES, errno.EPERM):
                raise _Reject("配置文件无读取权限，未修改任何配置") from None
            if exc.errno == errno.ENOENT:
                raise _Reject("配置目录中未找到 opencode.json") from None
            raise _Reject("无法读取配置文件") from None

        try:
            try:
                fst = os.fstat(fd)
            except OSError:
                raise _Reject("无法读取配置文件") from None
            if (
                not stat.S_ISREG(fst.st_mode)
                or fst.st_dev != lst.st_dev
                or fst.st_ino != lst.st_ino
            ):
                raise _Reject("配置文件必须为普通文件")
            if fst.st_nlink != 1:
                raise _Reject("配置文件不能是符号链接或硬链接")
            if fst.st_size > _MAX_BYTES:
                raise _Reject("配置文件超过 1 MiB 大小限制")

            chunks: list[bytes] = []
            total = 0
            while total <= _MAX_BYTES:
                try:
                    chunk = os.read(fd, min(65536, _MAX_BYTES + 1 - total))
                except OSError:
                    raise _Reject("无法读取配置文件") from None
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if total > _MAX_BYTES:
                raise _Reject("配置文件超过 1 MiB 大小限制")

            try:
                fst_after = os.fstat(fd)
            except OSError:
                raise _Reject("无法读取配置文件") from None
            if fst_after.st_nlink != 1 or not stat.S_ISREG(fst_after.st_mode):
                raise _Reject("配置文件不能是符号链接或硬链接")

            special_perm = bool((dir_st.st_mode | fst.st_mode) & _SPECIAL_MODE_MASK)
            return b"".join(chunks), special_perm
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _parse_strict_json(raw: bytes) -> dict[str, object]:
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise _Reject("配置文件不是合法的 UTF-8 编码") from None

    if text.startswith("\ufeff"):
        raise _Reject("配置文件不能包含 UTF-8 BOM")

    try:
        data = json.loads(
            text,
            object_pairs_hook=_no_dup_object,
            parse_constant=_reject_constant,
            strict=True,
        )
    except _Reject:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise _Reject("配置文件不是合法的严格 JSON 格式") from None

    if type(data) is not dict:
        raise _Reject("配置文件顶层必须为 JSON 对象")
    return data


def _split_current_model(raw_model: str) -> tuple[str, str, bool]:
    if "/" not in raw_model:
        return "", "", False
    left, right = raw_model.split("/", 1)
    if not left or not right or len(left) > 128 or len(right) > 256:
        return "", "", False
    if left in (".", "..") or not _PROVIDER_ID_RE.fullmatch(left):
        return "", "", False
    if (
        right.startswith("/")
        or right.endswith("/")
        or "//" in right
        or "://" in right
        or not _MODEL_ID_RE.fullmatch(right)
    ):
        return "", "", False
    if any(seg in (".", "..") for seg in right.split("/")):
        return "", "", False
    if _SECRET_MODEL_RE.search(left) or _SECRET_MODEL_RE.search(right):
        return "", "", False
    return left, right, True


def _parse_port(port_str: str) -> str | None:
    if not _PORT_RE.fullmatch(port_str) or int(port_str) > 65535:
        return None
    return f":{port_str}"


def _normalize_base_url(value: object) -> str | None:
    if type(value) is not str or not value or len(value) > 2048:
        return None
    if not _is_printable_ascii_nospace(value):
        return None
    if any(ch in _FORBIDDEN_URL_CHARS for ch in value):
        return None
    if not value.startswith(("http://", "https://")):
        return None

    try:
        parsed = urlsplit(value)
    except ValueError:
        return None

    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not parsed.netloc
    ):
        return None

    if parsed.path in ("", "/"):
        clean_path = ""
    elif parsed.path in ("/v1", "/v1/"):
        clean_path = "/v1"
    else:
        return None

    netloc = parsed.netloc
    if parsed.scheme == "http":
        match = _LOCAL_HTTP_NETLOC_RE.fullmatch(netloc)
        if not match or int(match.group(1)) > 65535:
            return None
        origin = f"http://{netloc}"
    else:
        if netloc.startswith("["):
            end = netloc.find("]")
            if end == -1:
                return None
            ip_text = netloc[1:end]
            rest = netloc[end + 1 :]
            try:
                addr6 = ipaddress.IPv6Address(ip_text)
            except ValueError:
                return None
            if addr6.is_unspecified:
                return None
            if rest:
                if not rest.startswith(":"):
                    return None
                port_part = _parse_port(rest[1:])
                if port_part is None:
                    return None
            else:
                port_part = ""
            host_norm = f"[{addr6.compressed}]"
        else:
            if "]" in netloc or netloc.count(":") > 1:
                return None
            if ":" in netloc:
                host, port_str = netloc.split(":", 1)
                port_part = _parse_port(port_str)
                if port_part is None:
                    return None
            else:
                host = netloc
                port_part = ""
            if not host or len(host) > 253 or host.startswith(".") or host.endswith("."):
                return None
            try:
                addr4 = ipaddress.IPv4Address(host)
            except ValueError:
                addr4 = None
            if addr4 is not None:
                if addr4.is_unspecified:
                    return None
                host_norm = str(addr4)
            else:
                labels = host.split(".")
                if labels[-1].isdigit():
                    return None
                if any(not _HOST_LABEL_RE.fullmatch(label) for label in labels):
                    return None
                if _SECRET_HOST_RE.search(host):
                    return None
                host_norm = host.lower()
        origin = f"https://{host_norm}{port_part}"

    return f"{origin}{clean_path}/chat/completions"


def _is_valid_key_env(value: object) -> bool:
    return type(value) is str and _KEY_ENV_RE.fullmatch(value) is not None


def _is_valid_provider_id(pid: object) -> bool:
    return (
        type(pid) is str
        and 0 < len(pid) <= 128
        and pid not in (".", "..")
        and _PROVIDER_ID_RE.fullmatch(pid) is not None
        and _SECRET_MODEL_RE.search(pid) is None
    )


def _norm_key_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _is_nonempty_env_decl(value: object) -> bool:
    if value is None:
        return False
    if type(value) in (list, dict):
        return len(value) > 0
    return True


def _is_secret_header_name(name: str) -> bool:
    norm = _norm_key_name(name)
    if not norm or norm in _SECRET_FIELD_NAMES:
        return True
    if any(tok in norm for tok in _HEADER_SECRET_SUBSTRS):
        return True
    return norm.endswith("key") and norm not in _SAFE_KEY_SUFFIX_NAMES


def _inspect_kv_mapping(mapping: object) -> tuple[bool, bool]:
    if mapping is None:
        return False, False
    if type(mapping) is not dict:
        return True, False
    has_entries = False
    for k, v in mapping.items():
        if type(k) is not str or _has_control_char(k) or _is_secret_header_name(k):
            return True, False
        if v is None:
            continue
        if type(v) is not str or _has_control_char(v):
            return True, False
        if (
            _ENV_LIKE_RE.search(v)
            or _DOLLAR_VAR_RE.match(v)
            or _SECRET_HOST_RE.search(v)
        ):
            return True, False
        has_entries = True
    return False, has_entries


def _contains_nested_secret_or_env(
    value: object, *, check_secret_str: bool = False
) -> bool:
    stack: list[tuple[object, int]] = [(value, 0)]
    visited = 0
    while stack:
        cur, depth = stack.pop()
        visited += 1
        if visited > _MAX_SCAN_NODES or depth > _MAX_SCAN_DEPTH:
            return True
        t = type(cur)
        if t is str:
            if _ENV_LIKE_RE.search(cur):
                return True
            if check_secret_str and _SECRET_HOST_RE.search(cur):
                return True
        elif t is dict:
            for k, v in cur.items():
                if type(k) is not str:
                    return True
                nk = _norm_key_name(k)
                if nk in _SECRET_FIELD_NAMES:
                    return True
                if nk == "env" and _is_nonempty_env_decl(v):
                    return True
                stack.append((v, depth + 1))
        elif t is list:
            for item in cur:
                stack.append((item, depth + 1))
    return False


def _inspect_api_key_value(value: object) -> tuple[str, str]:
    # Only explicit {env:BEAVER_KEY_...} is accepted; never inspect os.environ.
    if type(value) is not str:
        return "unsupported", ""
    match = _ENV_REF_RE.fullmatch(value)
    if match is not None:
        return "env", match.group(1)
    stripped = value.strip()
    if not stripped or _ENV_LIKE_RE.search(value) or stripped.startswith(("{", "$")):
        return "unsupported", ""
    return "plaintext", ""


def _inspect_provider_base_auth(
    pcfg: dict[str, object],
) -> tuple[str, str, bool, bool]:
    has_unsupported = False
    if "env" in pcfg and _is_nonempty_env_decl(pcfg["env"]):
        has_unsupported = True
    if "api" in pcfg and pcfg["api"] is not None:
        api_val = pcfg["api"]
        if (
            type(api_val) is not str
            or "@" in api_val
            or _ENV_LIKE_RE.search(api_val)
            or _SECRET_HOST_RE.search(api_val)
        ):
            has_unsupported = True
    for k, v in pcfg.items():
        if k in ("options", "models", "env", "api"):
            continue
        if type(k) is not str or _norm_key_name(k) in _SECRET_FIELD_NAMES:
            has_unsupported = True
        elif type(v) is str and _ENV_LIKE_RE.search(v):
            has_unsupported = True
        elif type(v) in (dict, list) and _contains_nested_secret_or_env(v):
            has_unsupported = True

    raw_options = pcfg.get("options")
    options_valid = raw_options is None or type(raw_options) is dict
    options = raw_options if type(raw_options) is dict else None
    auth = "none"
    key_env = ""
    has_custom_headers = False

    if options is not None:
        if "apiKey" in options:
            auth, key_env = _inspect_api_key_value(options["apiKey"])
        for ok, ov in options.items():
            if ok == "apiKey":
                continue
            if ok == "baseURL":
                if type(ov) is str and (
                    any(ch in ov for ch in "@?#")
                    or _ENV_LIKE_RE.search(ov)
                    or _SECRET_HOST_RE.search(ov)
                ):
                    has_unsupported = True
                continue
            if type(ok) is not str:
                has_unsupported = True
                continue
            if ok == "headers":
                bad_hdr, any_hdr = _inspect_kv_mapping(ov)
                if bad_hdr:
                    has_unsupported = True
                if any_hdr:
                    has_custom_headers = True
                continue
            nk = _norm_key_name(ok)
            if nk in _QUERY_PARAM_NORM_KEYS:
                bad_q, _ = _inspect_kv_mapping(ov)
                if bad_q:
                    has_unsupported = True
                continue
            if nk in _SECRET_FIELD_NAMES or (
                nk == "env" and _is_nonempty_env_decl(ov)
            ):
                has_unsupported = True
                continue
            if _contains_nested_secret_or_env(ov, check_secret_str=True):
                has_unsupported = True

    if has_unsupported or not options_valid:
        if auth != "plaintext":
            auth = "unsupported"
        key_env = ""
    return auth, key_env, has_custom_headers, options_valid


def _inspect_model_override_auth(model_cfg: dict[str, object]) -> tuple[bool, bool]:
    has_custom_headers = False
    for mk, mv in model_cfg.items():
        if type(mk) is not str:
            return True, False
        if mk == "headers":
            bad_hdr, any_hdr = _inspect_kv_mapping(mv)
            if bad_hdr:
                return True, False
            has_custom_headers = has_custom_headers or any_hdr
            continue
        if mk == "options":
            if mv is None:
                continue
            if type(mv) is not dict:
                return True, False
            for ok, ov in mv.items():
                if type(ok) is not str:
                    return True, False
                if ok == "headers":
                    bad_hdr, any_hdr = _inspect_kv_mapping(ov)
                    if bad_hdr:
                        return True, False
                    has_custom_headers = has_custom_headers or any_hdr
                    continue
                nk2 = _norm_key_name(ok)
                if nk2 in _QUERY_PARAM_NORM_KEYS:
                    bad_q, _ = _inspect_kv_mapping(ov)
                    if bad_q:
                        return True, False
                    continue
                if nk2 in _SECRET_FIELD_NAMES or (
                    nk2 == "env" and _is_nonempty_env_decl(ov)
                ):
                    return True, False
                if _contains_nested_secret_or_env(ov, check_secret_str=True):
                    return True, False
            continue
        nk = _norm_key_name(mk)
        if nk in _SECRET_FIELD_NAMES or (nk == "env" and _is_nonempty_env_decl(mv)):
            return True, False
        if _contains_nested_secret_or_env(mv, check_secret_str=False):
            return True, False
    return False, has_custom_headers


def _canon_endpoint_key(endpoint: str) -> tuple[str, str, int, str]:
    parsed = urlsplit(endpoint)
    host = parsed.hostname or ""
    port = (
        parsed.port
        if parsed.port is not None
        else (443 if parsed.scheme == "https" else 80)
    )
    return parsed.scheme, host, port, parsed.path


def _effective_model_auth(
    entry: dict[str, object], model_name: str
) -> tuple[str, str, bool]:
    auth = str(entry["base_auth"])
    key_env = str(entry["base_key_env"])
    has_custom_headers = bool(entry["has_custom_headers"])
    models_map = entry["models"]
    if type(models_map) is dict:
        mcfg = models_map.get(model_name)
        if type(mcfg) is dict:
            bad_override, m_hdr = _inspect_model_override_auth(mcfg)
            has_custom_headers = has_custom_headers or m_hdr
            if bad_override:
                if auth != "plaintext":
                    auth = "unsupported"
                key_env = ""
    return auth, key_env, has_custom_headers


def _analyze_providers(data: dict[str, object]) -> dict[str, object]:
    raw_providers = data.get("provider")
    disabled_raw = data.get("disabled_providers")
    disabled_providers = (
        {x for x in disabled_raw if type(x) is str}
        if type(disabled_raw) is list
        else set()
    )
    enabled_raw = data.get("enabled_providers")
    enabled_providers = (
        {x for x in enabled_raw if type(x) is str}
        if type(enabled_raw) is list
        else None
    )

    entries: list[dict[str, object]] = []
    bad_provider = False
    lower_counts: dict[str, int] = {}
    unsupported_npm_url_keys: set[tuple[str, str, int, str]] = set()
    unsupported_npm_cred_url_keys: set[tuple[str, str, int, str]] = set()

    if type(raw_providers) is not dict:
        return {
            "entries": entries,
            "bad_provider": False,
            "dup_lower_pids": set(),
            "unsupported_npm_url_keys": unsupported_npm_url_keys,
            "unsupported_npm_cred_url_keys": unsupported_npm_cred_url_keys,
        }

    for pid, pcfg in raw_providers.items():
        if type(pcfg) is not dict:
            bad_provider = True
            continue
        pid_valid = _is_valid_provider_id(pid)
        if not pid_valid:
            bad_provider = True
        is_disabled = (
            (type(pid) is str and pid in disabled_providers)
            or (
                enabled_providers is not None
                and (type(pid) is not str or pid not in enabled_providers)
            )
            or pcfg.get("disabled") is True
            or pcfg.get("enabled") is False
        )
        if pid_valid and not is_disabled:
            low = pid.lower()
            lower_counts[low] = lower_counts.get(low, 0) + 1

        npm = pcfg.get("npm")
        supported_npm = type(npm) is str and npm in _SUPPORTED_NPM
        pmodels = pcfg.get("models")
        models_valid = type(pmodels) is dict
        if pmodels is not None and not models_valid and supported_npm:
            bad_provider = True
        base_auth, base_key_env, has_custom_headers, options_valid = (
            _inspect_provider_base_auth(pcfg)
        )
        if not options_valid and supported_npm:
            bad_provider = True
        options = pcfg.get("options") if options_valid else None
        base_url = options.get("baseURL") if type(options) is dict else None
        endpoint = _normalize_base_url(base_url)
        url_key = _canon_endpoint_key(endpoint) if endpoint is not None else None
        if not is_disabled and not supported_npm and url_key is not None:
            unsupported_npm_url_keys.add(url_key)
            if base_auth != "none":
                unsupported_npm_cred_url_keys.add(url_key)

        entries.append(
            {
                "pid": pid if pid_valid else "",
                "pid_valid": pid_valid,
                "pid_lower": pid.lower() if pid_valid else "",
                "disabled": is_disabled,
                "npm": npm if type(npm) is str else "",
                "supported_npm": supported_npm,
                "options_valid": options_valid,
                "endpoint": endpoint,
                "url_key": url_key,
                "base_auth": base_auth,
                "base_key_env": base_key_env,
                "has_custom_headers": has_custom_headers,
                "models_valid": models_valid,
                "models": pmodels if models_valid else {},
            }
        )

    dup_lower_pids = {k for k, count in lower_counts.items() if count > 1}
    for entry in entries:
        entry["is_dup_lower"] = bool(
            entry["pid_valid"] and entry["pid_lower"] in dup_lower_pids
        )

    return {
        "entries": entries,
        "bad_provider": bad_provider,
        "dup_lower_pids": dup_lower_pids,
        "unsupported_npm_url_keys": unsupported_npm_url_keys,
        "unsupported_npm_cred_url_keys": unsupported_npm_cred_url_keys,
    }


def _glob_match(pattern: str, text: str) -> bool:
    if len(pattern) > 128:
        return False
    n = len(text)
    dp = [False] * (n + 1)
    dp[0] = True
    for ch in pattern:
        if ch == "*":
            for j in range(1, n + 1):
                if dp[j - 1]:
                    dp[j] = True
        else:
            for j in range(n, 0, -1):
                dp[j] = dp[j - 1] and (ch == "?" or ch == text[j - 1])
            dp[0] = False
    return dp[n]


def _value_denies(value: object, *, allow_string: bool) -> bool:
    if value is False:
        return True
    if allow_string and type(value) is str:
        return value.strip().lower() == "deny"
    if type(value) is dict:
        if value.get("enabled") is False or value.get("disabled") is True:
            return True
        if allow_string:
            star = value.get("*")
            if star is False or (type(star) is str and star.strip().lower() == "deny"):
                return True
            if value and all(
                v is False or (type(v) is str and v.strip().lower() == "deny")
                for v in value.values()
            ):
                return True
    return False


def _mapping_denies_target(
    mapping: dict[str, object], target: str, *, allow_string: bool
) -> bool:
    matched: list[tuple[int, int, object]] = []
    for idx, (key, val) in enumerate(mapping.items()):
        if type(key) is str and _glob_match(key.lower(), target):
            matched.append((len(key), idx, val))
    if not matched:
        return False
    matched.sort(key=lambda item: (item[0], item[1]))
    return _value_denies(matched[-1][2], allow_string=allow_string)


def _permission_denies_team(perm: object) -> bool:
    if type(perm) is str:
        return perm.strip().lower() == "deny"
    if type(perm) is not dict:
        return False
    if _mapping_denies_target(perm, "beaver_team", allow_string=True):
        return True
    for sub_key in _TOOL_MAP_KEYS:
        sub = perm.get(sub_key)
        if type(sub) is dict and _mapping_denies_target(
            sub, "beaver_team", allow_string=True
        ):
            return True
    return False


def _is_beaver_plugin_entry(item: object) -> bool:
    if type(item) is not str:
        return False
    raw = item.strip()
    if not raw or len(raw) > 512:
        return False
    raw = raw.split("?", 1)[0].split("#", 1)[0].rstrip("/\\")
    if not raw:
        return False
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    if "@" in name and not name.startswith("@"):
        name = name.split("@", 1)[0]
    lower = name.lower()
    for ext in (".js", ".ts", ".mjs", ".cjs"):
        if lower.endswith(ext):
            lower = lower[: -len(ext)]
            break
    return lower == "beaver"


def _inspect_beaver_and_permissions(
    data: dict[str, object],
) -> tuple[bool, bool, bool, bool]:
    beaver_conflict = False
    beaver_disabled = False
    team_disabled = False
    has_special_perm = False

    for key in _ENTRY_MAP_KEYS:
        section = data.get(key)
        if type(section) is dict:
            for name, cfg in section.items():
                if type(name) is not str:
                    continue
                lower = name.lower()
                if lower == "beaver":
                    beaver_conflict = True
                elif lower == "beaver_team" and type(cfg) is dict:
                    if cfg.get("enabled") is False or cfg.get("disabled") is True:
                        team_disabled = True

    for key in _PLUGIN_KEYS:
        section = data.get(key)
        if type(section) is list and any(_is_beaver_plugin_entry(item) for item in section):
            beaver_conflict = True

    for key in _TOOL_MAP_KEYS:
        section = data.get(key)
        if type(section) is dict:
            for name, val in section.items():
                if type(name) is str and name.lower() == "beaver":
                    if _value_denies(val, allow_string=False):
                        beaver_disabled = True
                    else:
                        beaver_conflict = True
            if _mapping_denies_target(section, "beaver_team", allow_string=False):
                team_disabled = True

    for key in _PERM_KEYS:
        perm = data.get(key)
        if (type(perm) is str and perm.strip()) or (type(perm) is dict and perm):
            has_special_perm = True
            if _permission_denies_team(perm):
                team_disabled = True

    for key in _DISABLED_TOOL_LIST_KEYS:
        items = data.get(key)
        if type(items) is list:
            for item in items:
                if type(item) is str and _glob_match(item.lower(), "beaver_team"):
                    team_disabled = True
                    break

    for key in _AGENT_MAP_KEYS:
        agents = data.get(key)
        if type(agents) is not dict:
            continue
        for acfg in agents.values():
            if type(acfg) is not dict:
                continue
            for tkey in _TOOL_MAP_KEYS:
                tmap = acfg.get(tkey)
                if type(tmap) is dict and _mapping_denies_target(
                    tmap, "beaver_team", allow_string=False
                ):
                    team_disabled = True
            for pkey in _PERM_KEYS:
                perm = acfg.get(pkey)
                if (type(perm) is str and perm.strip()) or (type(perm) is dict and perm):
                    has_special_perm = True
                    if _permission_denies_team(perm):
                        team_disabled = True

    return beaver_conflict, beaver_disabled, team_disabled, has_special_perm


def _detect_from_bytes(
    raw: bytes, fs_special_perm: bool, models: list[str]
) -> tuple[dict, dict[str, object]]:
    if type(models) is not list or not all(type(item) is str for item in models):
        raise _Reject("请提供有效的模型名称列表")

    data = _parse_strict_json(raw)

    notices: list[str] = []

    raw_model = data.get("model")
    if raw_model is None:
        provider, model = "", ""
        notices.append("未设置当前模型")
    elif type(raw_model) is not str:
        raise _Reject("配置中的 model 字段格式无效")
    elif not raw_model:
        provider, model = "", ""
        notices.append("未设置当前模型")
    else:
        provider, model, ok = _split_current_model(raw_model)
        if not ok:
            notices.append("当前 model 格式无效或含不支持字符，已置空")

    valid_requested: list[str] = []
    seen: set[str] = set()
    has_invalid_req = False
    for req in models:
        if (
            not req
            or not req.strip()
            or _has_control_char(req)
            or any(ch in _FORBIDDEN_NAME_CHARS for ch in req)
        ):
            has_invalid_req = True
            continue
        if req not in seen:
            seen.add(req)
            valid_requested.append(req)
    if has_invalid_req:
        notices.append("部分请求模型名无效，已跳过")

    raw_providers = data.get("provider")
    if raw_providers is not None and type(raw_providers) is not dict:
        raise _Reject("配置中的 provider 字段格式无效")

    analysis = _analyze_providers(data)
    endpoints: dict[str, str] = {}
    sources: dict[str, dict[str, str]] = {}
    if valid_requested:
        if not raw_providers:
            notices.append("未配置 provider 列表")
        else:
            matches: dict[str, list[dict[str, object]]] = {
                req: [] for req in valid_requested
            }
            bad_provider = bool(analysis["bad_provider"])
            skipped_disabled = False
            skipped_bad_url = False
            skipped_plaintext = False
            skipped_unsupported_auth = False
            has_dup_pid = False
            has_proto_conflict = False
            has_selected_custom_headers = False
            has_selected_env = False
            unsupported_npm_url_keys = analysis["unsupported_npm_url_keys"]
            unsupported_npm_cred_url_keys = analysis["unsupported_npm_cred_url_keys"]

            for entry in analysis["entries"]:
                if not entry["supported_npm"] or not entry["models_valid"]:
                    continue
                pmodels = entry["models"]
                hits = [
                    req
                    for req in valid_requested
                    if req in pmodels and type(pmodels[req]) is dict
                ]
                malformed_hits = [
                    req
                    for req in valid_requested
                    if req in pmodels and type(pmodels[req]) is not dict
                ]
                if not hits and not malformed_hits:
                    continue
                if entry["disabled"]:
                    if hits:
                        skipped_disabled = True
                    continue
                if malformed_hits:
                    bad_provider = True
                    for req in malformed_hits:
                        matches[req].append(
                            {
                                "pid": "",
                                "pid_valid": False,
                                "is_dup_lower": False,
                                "npm": entry["npm"],
                                "endpoint": None,
                                "auth": "unsupported",
                                "key_env": "",
                                "has_custom_headers": False,
                                "proto_conflict": False,
                            }
                        )
                if not hits:
                    continue
                if entry["endpoint"] is None:
                    skipped_bad_url = True
                if entry["is_dup_lower"]:
                    has_dup_pid = True
                for req in hits:
                    auth, key_env, has_custom_headers = _effective_model_auth(
                        entry, req
                    )
                    if auth == "plaintext":
                        skipped_plaintext = True
                    elif auth == "unsupported":
                        skipped_unsupported_auth = True
                    url_key = entry["url_key"]
                    proto_conflict = url_key is not None and (
                        (auth != "none" and url_key in unsupported_npm_url_keys)
                        or url_key in unsupported_npm_cred_url_keys
                    )
                    if proto_conflict:
                        has_proto_conflict = True
                    matches[req].append(
                        {
                            "pid": entry["pid"],
                            "pid_valid": entry["pid_valid"],
                            "is_dup_lower": entry["is_dup_lower"],
                            "npm": entry["npm"],
                            "endpoint": entry["endpoint"],
                            "auth": auth,
                            "key_env": key_env,
                            "has_custom_headers": has_custom_headers,
                            "proto_conflict": proto_conflict,
                        }
                    )

            has_ambiguous = False
            has_missing = False
            for req in valid_requested:
                cands = matches[req]
                good_url_cands = [c for c in cands if c["endpoint"] is not None]
                any_cred_or_dup = any(
                    c["auth"] != "none"
                    or c["is_dup_lower"]
                    or not c["pid_valid"]
                    or c["proto_conflict"]
                    for c in cands
                )
                valid_cands = [
                    c
                    for c in good_url_cands
                    if c["pid_valid"]
                    and not c["is_dup_lower"]
                    and not c["proto_conflict"]
                    and c["auth"] in ("none", "env")
                ]
                if len(good_url_cands) > 1 or (len(cands) > 1 and any_cred_or_dup):
                    has_ambiguous = True
                elif len(valid_cands) == 1:
                    chosen = valid_cands[0]
                    endpoints[req] = str(chosen["endpoint"])
                    sources[req] = {
                        "provider": str(chosen["pid"]),
                        "npm": str(chosen["npm"]),
                        "url": str(chosen["endpoint"]),
                        "auth": str(chosen["auth"]),
                        "key_env": str(chosen["key_env"]),
                    }
                    if chosen["auth"] == "env":
                        has_selected_env = True
                    if chosen["has_custom_headers"]:
                        has_selected_custom_headers = True
                elif len(cands) == 1 and (
                    cands[0]["is_dup_lower"] or cands[0]["proto_conflict"]
                ):
                    has_ambiguous = True
                else:
                    has_missing = True

            if bad_provider:
                notices.append("存在格式无效的 provider 项，已跳过")
            if skipped_disabled:
                notices.append("部分候选 provider 已禁用，已跳过")
            if skipped_bad_url:
                notices.append("部分兼容 provider 的 baseURL 缺失或不合规，已跳过")
            if skipped_plaintext:
                notices.append(
                    "部分兼容 provider 包含明文凭据，已跳过（不能当作已取得授权）"
                )
            if skipped_unsupported_auth:
                notices.append(
                    "部分兼容 provider 的凭据配置不受支持，已跳过（仅支持 options.apiKey 使用 {env:BEAVER_KEY_...}）"
                )
            if has_dup_pid:
                notices.append("检测到忽略大小写同名的启用 provider，已跳过相关歧义来源")
            if has_proto_conflict:
                notices.append("部分地址同时存在不支持协议的启用 provider，已跳过")
            if has_ambiguous:
                notices.append("部分请求模型匹配到多个兼容 provider，未自动选择")
            if has_missing:
                notices.append("部分请求模型未找到匹配的兼容 provider")
            if has_selected_env:
                notices.append(
                    "已识别到具名环境变量凭据引用（仅记录变量名，不读取或保存密钥值）"
                )
            if has_selected_custom_headers:
                notices.append(
                    "部分已识别 provider 包含非鉴权自定义请求头，工坊派发时不会附带"
                )

    beaver_conflict, beaver_disabled, team_disabled, cfg_special_perm = (
        _inspect_beaver_and_permissions(data)
    )
    if beaver_conflict:
        notices.append("检测到 beaver 同名入口冲突，请核对配置（未修改任何文件）")
    if beaver_disabled:
        notices.append("检测到 beaver 工具已禁用，请核对配置（未修改任何文件）")
    if team_disabled:
        notices.append("检测到 beaver_team 已被禁用，请核对配置（未修改任何文件）")
    if fs_special_perm or cfg_special_perm:
        notices.append("检测到特殊权限设置，未修改任何配置")

    notice = "；".join(dict.fromkeys(notices)) + "。" if notices else "已完成只读识别。"
    result = {
        "provider": provider,
        "model": model,
        "endpoints": endpoints,
        "sources": sources,
        "notice": notice,
    }
    return result, analysis


def _detect_impl(folder: pathlib.Path, models: list[str]) -> dict:
    if type(models) is not list or not all(type(item) is str for item in models):
        raise _Reject("请提供有效的模型名称列表")

    raw, fs_special_perm = _read_config_bytes(folder)
    result, _ = _detect_from_bytes(raw, fs_special_perm, models)
    return result


def detect(folder: pathlib.Path, models: list[str]) -> dict:
    """Safely inspect opencode.json inside a symlink-free absolute directory."""
    try:
        if isinstance(folder, str) and folder.strip() and "\x00" not in folder:
            folder = pathlib.Path(folder)
        if not isinstance(folder, pathlib.Path) or not folder.is_absolute():
            raise _Reject("请提供包含 opencode.json 的绝对目录")
        return _detect_impl(folder, models)
    except _Reject as exc:
        raise ValueError(exc.args[0]) from None
