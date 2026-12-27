"""Compatible API channel catalog and shared per-origin quota ledger.

Python 3.12 standard library only. Stores only named ``BEAVER_KEY_*`` environment
variable references (never secret values), binds each variable name to a single
canonical origin, and keeps its own SQLite database inside ``home``.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import stat
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

__all__ = [
    "DB_NAME",
    "DISCOVER_TIMEOUT",
    "KINDS",
    "MAX_CHANNELS",
    "MAX_DISCOVER_BYTES",
    "MAX_DISCOVER_MODELS",
    "MAX_SAVE_MODELS",
    "QUOTA_TTL",
    "observe",
    "panel",
]

DB_NAME = "channels.sqlite3"
KINDS: tuple[str, ...] = ("codex", "agy", "claude", "codebuddy")
_KIND_SET = frozenset(KINDS)
_CLIENT_LABELS: dict[str, str] = {
    "codex": "Codex",
    "agy": "反重力",
    "claude": "Claude Code",
    "codebuddy": "CodeBuddy",
}

QUOTA_TTL = 14400  # 4 hours, aligned with quota.py / panel.py / beaver_live.py.
DISCOVER_TIMEOUT = 15.0
MAX_DISCOVER_BYTES = 2 * 1024 * 1024
MAX_DISCOVER_ITEMS = 10000
MAX_DISCOVER_MODELS = 1500
MAX_SAVE_MODELS = 256
MAX_CHANNELS = 500
_MAX_CACHE_BYTES = 2 * 1024 * 1024
_MAX_URL_LENGTH = 2048
_MAX_NAME_LENGTH = 80
_MAX_TOKEN_LENGTH = 8192
_MAX_QUOTA = 10**12 - 1  # Matches beaver_wire.py [0-9]{1,12}.
_READ_CHUNK_SIZE = 16384
_SQLITE_TIMEOUT = 6.0
_SCHEMA_VERSION = 1

_CMD_KEYS: dict[str, frozenset[str]] = {
    "list": frozenset({"cmd"}),
    "discover": frozenset({"cmd", "base", "confirm", "key_env"}),
    "save": frozenset({"cmd", "name", "base", "key_env", "models", "kind"}),
    "enable": frozenset({"cmd", "channel", "enabled"}),
}
_ENVELOPE_KEYS = frozenset({"id", "op"})
_SIDECARS = ("", "-journal", "-wal", "-shm")

_KEY_ENV_RE = re.compile(r"\ABEAVER_KEY_[A-Z0-9_]{1,117}\Z", re.ASCII)
_CHANNEL_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z", re.ASCII)
_LOOPBACK_HTTP_NETLOC_RE = re.compile(r"\A127\.0\.0\.1:([1-9][0-9]{0,4})\Z", re.ASCII)
_HOST_LABEL_RE = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z", re.ASCII)
_PORT_RE = re.compile(r"\A[1-9][0-9]{0,4}\Z", re.ASCII)
_SAFE_PATH_RE = re.compile(r"\A(?:/[A-Za-z0-9._~:+-]+)*/?\Z", re.ASCII)
_MODEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,159}\Z", re.ASCII)
_DIGITS_RE = re.compile(r"\A[0-9]+\Z", re.ASCII)
_RATE_LIMIT_RE = re.compile(r"\A[0-9]{1,12}\Z", re.ASCII)

_FORBIDDEN_URL_CHARS = frozenset("@?#;\\{}$%<>`\"'|^,=&")
_FORBIDDEN_NAME_CHARS = frozenset("<>`{}$\\")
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
_SECRET_URL_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|"
    r"password|passwd|bearer|sk-(?:proj|ant|live|svcacct|admin|org)-|"
    r"sk-[a-z0-9_]{12,}|sk-[a-z0-9_-]{20,}|"
    r"aiza[0-9a-z_-]{16,}|gh[pousr]_[a-z0-9]{16,}|"
    r"akia[0-9a-z]{16}|xox[baprs]-[a-z0-9]{10,}|beaver_key_)"
)

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS channels (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        base TEXT NOT NULL,
        origin_id TEXT NOT NULL,
        origin TEXT NOT NULL,
        key_env TEXT NOT NULL,
        models_json TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
        kind TEXT NOT NULL CHECK (kind IN ('codex', 'agy', 'claude', 'codebuddy')),
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_channels_key_env ON channels(key_env) WHERE key_env != ''",
    "CREATE INDEX IF NOT EXISTS idx_channels_origin_id ON channels(origin_id)",
    """
    CREATE TRIGGER IF NOT EXISTS trg_channels_key_origin_ins
    BEFORE INSERT ON channels
    WHEN NEW.key_env != '' AND EXISTS (
        SELECT 1 FROM channels WHERE key_env = NEW.key_env AND origin_id != NEW.origin_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'CROSS_ORIGIN_KEY_ENV');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_channels_key_origin_upd
    BEFORE UPDATE ON channels
    WHEN NEW.key_env != '' AND EXISTS (
        SELECT 1 FROM channels
        WHERE key_env = NEW.key_env AND origin_id != NEW.origin_id AND id != NEW.id
    )
    BEGIN
        SELECT RAISE(ABORT, 'CROSS_ORIGIN_KEY_ENV');
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS quota_state (
        origin_id TEXT PRIMARY KEY,
        origin TEXT NOT NULL,
        remaining INTEGER CHECK (remaining IS NULL OR remaining >= 0),
        limit_val INTEGER CHECK (limit_val IS NULL OR limit_val >= 0),
        at REAL NOT NULL
    )
    """,
)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _has_ctl_or_bidi(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if (
            code < 0x20
            or 0x7F <= code <= 0x9F
            or 0x202A <= code <= 0x202E
            or 0x2066 <= code <= 0x2069
            or code == 0xFEFF
        ):
            return True
    return False


def _is_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return True
    return False


def _check_no_link_ancestors(path: Path, message: str) -> None:
    for part in (path, *path.parents):
        if _is_link(part):
            raise ValueError(message)


def _check_sqlite_sidecars(db_path: Path, label: str) -> None:
    for suffix in _SIDECARS:
        candidate = db_path.parent / (db_path.name + suffix)
        if _is_link(candidate):
            raise ValueError(f"{label}路径不能包含符号链接")
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            raise ValueError(f"{label}路径不可访问") from None
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError(f"{label}必须为无硬链接的普通文件")


def _validate_home(home: Any, *, create: bool) -> Path:
    if isinstance(home, Path):
        root = home
    elif type(home) is str and home:
        root = Path(home)
    else:
        raise ValueError("数据目录必须为有效的绝对路径")

    raw = str(root)
    _require("\x00" not in raw and root.is_absolute(), "数据目录必须为无链接的绝对路径")
    _require(".." not in root.parts and "." not in root.parts, "数据目录必须为规范的绝对路径")
    _check_no_link_ancestors(root, "数据目录及上级路径不能包含符号链接")

    if create:
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            raise ValueError("无法创建数据目录") from None

    try:
        st = os.lstat(root)
    except FileNotFoundError:
        if create:
            raise ValueError("数据目录不可用") from None
        try:
            _require(root.resolve(strict=False) == root, "数据目录必须为规范的绝对路径")
        except (OSError, RuntimeError):
            raise ValueError("数据目录路径无效") from None
        return root
    except OSError:
        raise ValueError("无法访问数据目录") from None

    _require(not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode), "数据目录不是普通目录")
    try:
        _require(root.resolve(strict=True) == root, "数据目录必须为无链接的绝对路径")
    except (OSError, RuntimeError):
        raise ValueError("数据目录路径无效") from None
    _check_sqlite_sidecars(root / DB_NAME, "渠道数据库")
    return root


def _ensure_private_db_file(db_path: Path) -> None:
    _check_sqlite_sidecars(db_path, "渠道数据库")
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(db_path, flags, 0o600)
    except FileExistsError:
        _verify_existing_regular_file(db_path, "渠道数据库", tighten_mode=True)
        return
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("渠道数据库路径不能包含符号链接") from None
        raise ValueError("无法初始化渠道数据库文件") from None
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _verify_existing_regular_file(path: Path, label: str, *, tighten_mode: bool = False) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"{label}路径不能包含符号链接") from None
        raise ValueError(f"无法打开{label}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError(f"{label}必须为无硬链接的普通文件")
        if tighten_mode and hasattr(os, "fchmod") and hasattr(os, "geteuid"):
            if st.st_uid == os.geteuid() and (st.st_mode & 0o077) != 0:
                os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _open_rw(home: Any):
    root = _validate_home(home, create=True)
    db_path = root / DB_NAME
    _ensure_private_db_file(db_path)
    try:
        conn = sqlite3.connect(db_path, timeout=_SQLITE_TIMEOUT, isolation_level=None)
    except sqlite3.Error:
        raise ValueError("无法打开渠道数据库") from None
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(_SQLITE_TIMEOUT * 1000)}")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            for stmt in _SCHEMA_STATEMENTS:
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        elif version != _SCHEMA_VERSION:
            raise ValueError("渠道目录来自更新的版本，请升级程序")
        else:
            _verify_schema_tables(conn)
        yield root, conn
        if conn.in_transaction:
            conn.commit()
    except ValueError:
        if conn.in_transaction:
            conn.rollback()
        raise
    except sqlite3.IntegrityError as exc:
        if conn.in_transaction:
            conn.rollback()
        if "CROSS_ORIGIN_KEY_ENV" in str(exc):
            raise ValueError("该环境变量已绑定其他来源，禁止跨源借用密钥") from None
        raise ValueError("渠道数据约束校验失败") from None
    except sqlite3.Error:
        if conn.in_transaction:
            conn.rollback()
        raise ValueError("渠道数据库读写失败") from None
    finally:
        conn.close()


def _verify_schema_tables(conn: sqlite3.Connection) -> None:
    names = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if not {"channels", "quota_state"} <= names:
        raise ValueError("渠道数据库结构异常")


@contextlib.contextmanager
def _open_ro(root: Path):
    db_path = root / DB_NAME
    if not db_path.exists():
        _check_sqlite_sidecars(db_path, "渠道数据库")
        yield None
        return
    _check_sqlite_sidecars(db_path, "渠道数据库")
    _verify_existing_regular_file(db_path, "渠道数据库")
    uri = f"{db_path.resolve(strict=True).as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except sqlite3.Error:
        raise ValueError("无法读取渠道数据库") from None
    try:
        conn.execute("PRAGMA query_only = ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            yield None
            return
        if version != _SCHEMA_VERSION:
            raise ValueError("渠道目录来自更新的版本，请升级程序")
        _verify_schema_tables(conn)
        yield conn
    except ValueError:
        raise
    except sqlite3.Error:
        raise ValueError("无法读取渠道数据库") from None
    finally:
        conn.close()


def _origin_digest(origin: tuple[str, str, int]) -> str:
    # Matches onboarding.py's source digest for (scheme, host, port).
    raw = json.dumps(origin, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _format_origin(origin: tuple[str, str, int]) -> str:
    scheme, host, port = origin
    host_fmt = f"[{host}]" if ":" in host else host
    if scheme == "https" and port == 443:
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


def _parse_url(raw_url: Any, *, is_base: bool) -> dict[str, Any]:
    label = "接口基础地址" if is_base else "接口地址"
    _require(type(raw_url) is str and bool(raw_url), f"{label}不能为空")
    _require(len(raw_url) <= _MAX_URL_LENGTH, f"{label}超出长度限制")
    _require(
        all(0x21 <= ord(ch) <= 0x7E for ch in raw_url),
        f"{label}仅允许不含空格的可见 ASCII 字符",
    )
    _require(
        not any(ch in _FORBIDDEN_URL_CHARS for ch in raw_url),
        f"{label}包含不允许的字符、参数或用户信息",
    )

    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        raise ValueError(f"{label}格式无效") from None

    scheme = parsed.scheme.lower()
    _require(
        scheme in ("http", "https") and raw_url.lower().startswith(f"{scheme}://"),
        f"{label}仅支持 https 或 http://127.0.0.1:<端口>",
    )
    _require(bool(parsed.netloc), f"{label}缺少主机地址")
    _require(
        parsed.username is None
        and parsed.password is None
        and "@" not in parsed.netloc
        and not parsed.query
        and not parsed.fragment,
        f"{label}不允许包含用户信息、查询参数或片段",
    )

    netloc = parsed.netloc
    if scheme == "http":
        match = _LOOPBACK_HTTP_NETLOC_RE.fullmatch(netloc)
        _require(match is not None, f"明文 {label}仅允许显式 127.0.0.1:<端口>")
        port = int(match.group(1))
        _require(1 <= port <= 65535, f"{label}端口无效")
        host = "127.0.0.1"
    else:
        host, port = _parse_https_netloc(netloc, label)

    raw_path = parsed.path or ""
    _require("//" not in raw_path, f"{label}路径包含连续斜杠")
    _require(_SAFE_PATH_RE.fullmatch(raw_path) is not None, f"{label}路径包含不允许的字符")
    if raw_path:
        _require(
            all(seg not in (".", "..") for seg in raw_path.split("/")),
            f"{label}路径不允许包含相对跳转",
        )
        _require(_SECRET_URL_RE.search(raw_path) is None, f"{label}路径不得包含疑似密钥")

    if is_base:
        norm_path = raw_path[:-1] if raw_path.endswith("/") else raw_path
    else:
        norm_path = raw_path

    origin = (scheme, host, port)
    origin_text = _format_origin(origin)
    normalized = f"{origin_text}{norm_path}"
    if is_base:
        _require(len(normalized) + len("/models") <= _MAX_URL_LENGTH, f"{label}超出长度限制")

    return {
        "scheme": scheme,
        "host": host,
        "port": port,
        "path": norm_path,
        "origin": origin,
        "origin_text": origin_text,
        "origin_id": _origin_digest(origin),
        "normalized": normalized,
    }


def _parse_https_netloc(netloc: str, label: str) -> tuple[str, int]:
    if netloc.startswith("["):
        end = netloc.find("]")
        _require(end > 1, f"{label}主机格式无效")
        raw_ip = netloc[1:end]
        rest = netloc[end + 1 :]
        try:
            addr6 = ipaddress.IPv6Address(raw_ip)
        except ValueError:
            raise ValueError(f"{label}主机格式无效") from None
        _require(
            addr6.ipv4_mapped is None
            and not addr6.is_unspecified
            and not addr6.is_link_local
            and not addr6.is_multicast
            and not addr6.is_reserved,
            f"{label}不允许使用未指定或保留地址",
        )
        if rest:
            _require(rest.startswith(":") and _PORT_RE.fullmatch(rest[1:]) is not None, f"{label}端口无效")
            port = int(rest[1:])
        else:
            port = 443
        _require(1 <= port <= 65535, f"{label}端口无效")
        return addr6.compressed, port

    _require("]" not in netloc and netloc.count(":") <= 1, f"{label}主机格式无效")
    if ":" in netloc:
        host_part, port_str = netloc.split(":", 1)
        _require(_PORT_RE.fullmatch(port_str) is not None, f"{label}端口无效")
        port = int(port_str)
    else:
        host_part = netloc
        port = 443
    _require(1 <= port <= 65535, f"{label}端口无效")
    _require(
        0 < len(host_part) <= 253
        and not host_part.startswith(".")
        and not host_part.endswith(".")
        and ".." not in host_part,
        f"{label}主机格式无效",
    )

    try:
        addr4 = ipaddress.IPv4Address(host_part)
    except ValueError:
        addr4 = None

    if addr4 is not None:
        _require(
            not addr4.is_unspecified
            and not addr4.is_link_local
            and not addr4.is_multicast
            and not addr4.is_reserved,
            f"{label}不允许使用未指定或保留地址",
        )
        return str(addr4), port

    labels = host_part.split(".")
    _require(not labels[-1].isdigit(), f"{label}主机格式无效")
    _require(all(_HOST_LABEL_RE.fullmatch(item) is not None for item in labels), f"{label}主机格式无效")
    _require(_SECRET_URL_RE.search(host_part) is None, f"{label}主机不得包含疑似密钥")
    return host_part.lower(), port


def _validate_key_env(a: dict[str, Any]) -> str:
    if "key_env" not in a:
        return ""
    value = a["key_env"]
    _require(type(value) is str, "密钥环境变量名格式无效")
    if value == "":
        return ""
    _require(
        _KEY_ENV_RE.fullmatch(value) is not None,
        "仅可引用 BEAVER_KEY_ 开头的专用环境变量名，不得填写密钥明文或占位符",
    )
    return value


def _validate_name(value: Any) -> str:
    _require(type(value) is str, "渠道名称必须为字符串")
    _require(not _has_ctl_or_bidi(value), "渠道名称包含控制字符")
    cleaned = value.strip()
    _require(1 <= len(cleaned) <= _MAX_NAME_LENGTH, f"渠道名称长度须在 1 到 {_MAX_NAME_LENGTH} 字之间")
    _require(not any(ch in _FORBIDDEN_NAME_CHARS for ch in cleaned), "渠道名称包含不允许的符号")
    _require(_SECRET_TEXT_RE.search(cleaned) is None, "渠道名称不得包含疑似密钥")
    return cleaned


def _validate_kind(value: Any) -> str:
    _require(type(value) is str and value in _KIND_SET, "岗位类型仅支持 codex、agy、claude、codebuddy")
    return value


def _is_valid_model(value: Any) -> bool:
    if type(value) is not str or not value or len(value) > 160:
        return False
    if _MODEL_RE.fullmatch(value) is None:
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


def _validate_save_models(value: Any) -> list[str]:
    _require(type(value) is list and len(value) > 0, "请至少选择一个型号")
    _require(len(value) <= MAX_SAVE_MODELS, f"单条渠道最多保存 {MAX_SAVE_MODELS} 个型号")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        _require(_is_valid_model(item), "包含无效或受限的型号名称")
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned


def _validate_envelope_and_keys(a: Any) -> str:
    _require(isinstance(a, dict), "请求参数必须为对象")
    cmd = a.get("cmd")
    _require(type(cmd) is str and cmd in _CMD_KEYS, "不支持的目录操作")
    allowed = _CMD_KEYS[cmd] | _ENVELOPE_KEYS
    for key in a:
        _require(type(key) is str and key in allowed, "请求包含未允许的字段，不得传入密钥")
    if "op" in a:
        _require(type(a["op"]) is str, "op 字段无效")
    if "id" in a:
        _require(type(a["id"]) is int, "id 字段无效")
    return cmd


def _legion_has_key_conflict(root: Path, key_env: str, origin_id: str) -> bool:
    if not key_env:
        return False
    legion_db = root / "legion.sqlite3"
    if not legion_db.exists():
        if _is_link(legion_db):
            raise ValueError("原库路径异常，无法核验凭据归属")
        return False
    _check_sqlite_sidecars(legion_db, "原库")
    _verify_existing_regular_file(legion_db, "原库")
    uri = f"{legion_db.resolve(strict=True).as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except sqlite3.Error:
        raise ValueError("无法核验原库凭据归属") from None
    try:
        conn.execute("PRAGMA query_only = ON")
        has_team = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='team'"
        ).fetchone()
        if not has_team:
            return False
        row = conn.execute("SELECT body FROM team WHERE id=1").fetchone()
        if not row:
            return False
        data = json.loads(row[0])
    except (sqlite3.Error, ValueError, TypeError):
        raise ValueError("无法核验原库凭据归属") from None
    finally:
        conn.close()

    if not isinstance(data, dict):
        return False
    grant = data.get("beaverGrant")
    if not isinstance(grant, dict):
        return False
    conns = grant.get("connections")
    if not isinstance(conns, dict):
        return False
    for entry in conns.values():
        if not isinstance(entry, dict) or entry.get("key_env") != key_env:
            continue
        try:
            parsed = _parse_url(entry.get("url"), is_base=False)
        except ValueError:
            return True
        if parsed["origin_id"] != origin_id:
            return True
    return False


def _ensure_key_not_borrowed(
    root: Path,
    conn: sqlite3.Connection | None,
    key_env: str,
    origin_id: str,
    *,
    exclude_id: str | None = None,
) -> None:
    if not key_env:
        return
    if conn is not None:
        if exclude_id is None:
            hit = conn.execute(
                "SELECT 1 FROM channels WHERE key_env = ? AND origin_id != ? LIMIT 1",
                (key_env, origin_id),
            ).fetchone()
        else:
            hit = conn.execute(
                "SELECT 1 FROM channels WHERE key_env = ? AND origin_id != ? AND id != ? LIMIT 1",
                (key_env, origin_id, exclude_id),
            ).fetchone()
        _require(hit is None, "该环境变量已绑定其他来源，禁止跨源借用密钥")
    _require(
        not _legion_has_key_conflict(root, key_env, origin_id),
        "该环境变量已绑定其他来源，禁止跨源借用密钥",
    )


def _read_key_env(key_env: str) -> str | None:
    if not key_env:
        return None
    _require(_KEY_ENV_RE.fullmatch(key_env) is not None, "密钥环境变量名格式无效")
    raw = os.environ.get(key_env)
    _require(raw is not None, "指定的环境变量未设置，未发出请求")
    _require(
        isinstance(raw, str) and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw),
        "指定的环境变量凭据格式无效，未发出请求",
    )
    cleaned = raw.strip()
    _require(
        0 < len(cleaned) <= _MAX_TOKEN_LENGTH
        and all(0x21 <= ord(ch) <= 0x7E for ch in cleaned),
        "指定的环境变量凭据格式无效，未发出请求",
    )
    return cleaned


def _quota_warning(remaining: int | None, limit: int | None) -> str:
    if remaining is None:
        return ""
    if remaining == 0:
        return "余量已耗尽"
    if limit is not None and limit > 0 and remaining * 20 < limit:
        return f"余量低于 5%（剩 {remaining}/{limit}）"
    return ""


def _project_quota(
    row: tuple[Any, Any, Any] | None, now: float
) -> tuple[int | None, int | None, float | None, str]:
    if row is None:
        return None, None, None, ""
    raw_rem, raw_lim, raw_at = row
    if type(raw_at) not in (int, float) or not math.isfinite(raw_at):
        return None, None, None, ""
    at = float(raw_at)
    if not (0.0 <= now - at < QUOTA_TTL):
        return None, None, None, ""
    rem = raw_rem if type(raw_rem) is int and 0 <= raw_rem <= _MAX_QUOTA else None
    lim = raw_lim if type(raw_lim) is int and 0 <= raw_lim <= _MAX_QUOTA else None
    if rem is None and lim is None:
        return None, None, None, ""
    return rem, lim, at, _quota_warning(rem, lim)


def _record_quota(
    home: Any,
    origin_info: dict[str, Any],
    remaining: int | None,
    limit: int | None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    origin_text = origin_info["origin_text"]
    origin_id = origin_info["origin_id"]
    if remaining is None and limit is None:
        return {
            "origin": origin_text,
            "remaining": None,
            "limit": None,
            "at": None,
            "warning": "",
        }
    ts = time.time() if now is None else now
    with _open_rw(home) as (_root, conn):
        prev = conn.execute(
            "SELECT remaining, limit_val, at FROM quota_state WHERE origin_id = ?",
            (origin_id,),
        ).fetchone()
        prev_rem, prev_lim, prev_at, _ = _project_quota(prev, ts)
        prev_fresh = prev_at is not None

        if remaining is not None:
            new_rem: int | None = remaining
            new_at = ts
        elif prev_fresh and prev_rem is not None and (limit is None or prev_rem <= limit):
            new_rem = prev_rem
            new_at = prev_at
        else:
            new_rem = None
            new_at = ts

        if limit is not None:
            new_lim: int | None = limit
        elif prev_fresh and prev_lim is not None and (new_rem is None or new_rem <= prev_lim):
            new_lim = prev_lim
        else:
            new_lim = None

        conn.execute(
            """
            INSERT INTO quota_state (origin_id, origin, remaining, limit_val, at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(origin_id) DO UPDATE SET
                origin = excluded.origin,
                remaining = excluded.remaining,
                limit_val = excluded.limit_val,
                at = excluded.at
            """,
            (origin_id, origin_text, new_rem, new_lim, new_at),
        )
    return {
        "origin": origin_text,
        "remaining": new_rem,
        "limit": new_lim,
        "at": new_at,
        "warning": _quota_warning(new_rem, new_lim),
    }


def _read_channels(conn: sqlite3.Connection | None, now: float) -> list[dict[str, Any]]:
    if conn is None:
        return []
    quota_rows = {
        row[0]: (row[1], row[2], row[3])
        for row in conn.execute(
            "SELECT origin_id, remaining, limit_val, at FROM quota_state"
        ).fetchall()
    }
    rows = conn.execute(
        """
        SELECT id, name, base, origin_id, key_env, models_json, enabled, kind
        FROM channels
        ORDER BY created_at ASC, rowid ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for cid, name, base, origin_id, key_env, models_json, enabled, kind in rows:
        if type(cid) is not str or not _CHANNEL_ID_RE.fullmatch(cid):
            continue
        if type(kind) is not str or kind not in _KIND_SET:
            continue
        try:
            raw_models = json.loads(models_json)
        except (TypeError, ValueError):
            raw_models = []
        models = (
            list(dict.fromkeys(m for m in raw_models if _is_valid_model(m)))[:MAX_SAVE_MODELS]
            if isinstance(raw_models, list)
            else []
        )
        safe_key = key_env if type(key_env) is str and (key_env == "" or _KEY_ENV_RE.fullmatch(key_env)) else ""
        rem, lim, at, warning = _project_quota(quota_rows.get(origin_id), now)
        out.append(
            {
                "id": cid,
                "name": name if type(name) is str else "",
                "base": base if type(base) is str else "",
                "key_env": safe_key,
                "models": models,
                "enabled": bool(enabled),
                "kind": kind,
                "remaining": rem,
                "limit": lim,
                "at": at,
                "warning": warning,
            }
        )
    return out


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("invalid JSON constant")


def _read_safe_json_file(path: Path, *, encoding: str) -> Any | None:
    try:
        if not path.is_absolute() or "\x00" in str(path):
            return None
        _check_no_link_ancestors(path, "link")
    except ValueError:
        return None
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > _MAX_CACHE_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            while total <= _MAX_CACHE_BYTES:
                chunk = stream.read(min(65536, _MAX_CACHE_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
        if total == 0 or total > _MAX_CACHE_BYTES:
            return None
        text = b"".join(chunks).decode(encoding, errors="strict")
        return json.loads(text, parse_constant=_reject_json_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _user_home_dir() -> Path | None:
    raw = os.environ.get("USERPROFILE") if os.name == "nt" else os.environ.get("HOME")
    if type(raw) is not str or not raw or "\x00" in raw:
        return None
    p = Path(raw)
    if not p.is_absolute() or ".." in p.parts:
        return None
    return p


def _detect_clients() -> list[dict[str, Any]]:
    user_home = _user_home_dir()
    if user_home is None:
        return []
    detected: list[dict[str, Any]] = []

    codex_data = _read_safe_json_file(
        user_home / ".codex" / "models_cache.json", encoding="utf-8"
    )
    if isinstance(codex_data, dict) and isinstance(codex_data.get("models"), list):
        raw_items = codex_data["models"]
        if len(raw_items) <= MAX_DISCOVER_ITEMS:
            found = sorted(
                {
                    item["slug"]
                    for item in raw_items
                    if isinstance(item, dict)
                    and item.get("visibility") != "hide"
                    and _is_valid_model(item.get("slug"))
                }
            )[:MAX_DISCOVER_MODELS]
            if found:
                detected.append(
                    {"kind": "codex", "name": _CLIENT_LABELS["codex"], "models": found}
                )

    cb_data = _read_safe_json_file(
        user_home / ".codebuddy" / "models.json", encoding="utf-8-sig"
    )
    cb_items: Any = None
    if isinstance(cb_data, list):
        cb_items = cb_data
    elif isinstance(cb_data, dict) and isinstance(cb_data.get("models"), list):
        cb_items = cb_data["models"]
    if isinstance(cb_items, list) and len(cb_items) <= MAX_DISCOVER_ITEMS:
        cb_found: set[str] = set()
        for item in cb_items:
            if not isinstance(item, dict):
                continue
            if item.get("enabled") is False or item.get("disabled") is True:
                continue
            raw_id = item.get("id")
            if type(raw_id) is not str:
                continue
            clean_id = raw_id.removeprefix("custom-local:")
            if _is_valid_model(clean_id):
                cb_found.add(clean_id)
        if cb_found:
            detected.append(
                {
                    "kind": "codebuddy",
                    "name": _CLIENT_LABELS["codebuddy"],
                    "models": sorted(cb_found)[:MAX_DISCOVER_MODELS],
                }
            )

    return detected


def _build_ssl_context() -> ssl.SSLContext:
    ctx: ssl.SSLContext | None
    try:
        ctx = ssl.create_default_context()
    except (OSError, ssl.SSLError):
        ctx = None

    has_ca = False
    if ctx is not None:
        try:
            has_ca = ctx.cert_store_stats().get("x509_ca", 0) > 0
        except Exception:
            has_ca = False
        if not has_ca:
            paths = ssl.get_default_verify_paths()
            if paths.capath and os.path.isdir(paths.capath):
                try:
                    with os.scandir(paths.capath) as it:
                        has_ca = any(True for _ in it)
                except OSError:
                    has_ca = False

    if ctx is None or not has_ca:
        bundled = Path(__file__).resolve().with_name("certifi.pem")
        if bundled.is_symlink() or not bundled.is_file():
            raise ValueError("缺少可用的 HTTPS 根证书")
        try:
            ctx = ssl.create_default_context(cafile=str(bundled))
            _require(ctx.cert_store_stats().get("x509_ca", 0) > 0, "本地根证书无效")
        except ssl.SSLError:
            raise ValueError("本地根证书加载失败") from None
        except ValueError:
            raise
        except Exception:
            raise ValueError("本地根证书加载失败") from None

    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _set_socket_timeout(sock: Any, deadline: float) -> None:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("timed out")
    if sock is None:
        return
    try:
        if sock.fileno() != -1:
            sock.settimeout(left)
    except OSError:
        pass


def _parse_rate_limit_header(headers: http.client.HTTPMessage, name: str) -> int | None:
    values = headers.get_all(name) or []
    if len(values) != 1:
        return None
    raw = values[0].strip()
    if _RATE_LIMIT_RE.fullmatch(raw) is None:
        return None
    return int(raw)


def _validate_discover_headers(resp: http.client.HTTPResponse) -> int | None:
    status = resp.status
    _require(type(status) is int and 100 <= status <= 599, "接口响应状态无效")
    if 300 <= status < 400:
        raise ValueError("接口返回重定向，已拒绝")
    if status in (401, 403):
        raise ValueError("接口认证失败")
    if status == 404:
        raise ValueError("未找到模型目录接口")
    if status == 429:
        raise ValueError("接口请求过于频繁")
    if status < 200 or status >= 300:
        raise ValueError(f"接口返回异常（HTTP {status}）")

    ce_values = resp.headers.get_all("Content-Encoding") or []
    ce_tokens = [
        tok.strip().lower() for val in ce_values for tok in val.split(",") if tok.strip()
    ]
    _require(all(tok == "identity" for tok in ce_tokens), "不支持的响应压缩编码")

    te_values = resp.headers.get_all("Transfer-Encoding") or []
    te_tokens = [
        tok.strip().lower() for val in te_values for tok in val.split(",") if tok.strip()
    ]
    if te_values:
        _require(te_tokens == ["chunked"] and resp.chunked, "不支持的响应传输编码")

    cl_values = resp.headers.get_all("Content-Length") or []
    _require(not (cl_values and te_values), "响应长度头冲突")
    _require(len(cl_values) <= 1, "响应包含重复的 Content-Length")

    content_length: int | None = None
    if len(cl_values) == 1:
        raw_cl = cl_values[0].strip()
        _require(_DIGITS_RE.fullmatch(raw_cl) is not None, "响应 Content-Length 无效")
        _require(len(raw_cl.lstrip("0")) <= 10, "接口响应超出大小限制")
        content_length = int(raw_cl)
        _require(content_length <= MAX_DISCOVER_BYTES, "接口响应超出大小限制")
        _require(content_length > 0, "接口返回空响应")

    ct_values = resp.headers.get_all("Content-Type") or []
    _require(len(ct_values) <= 1, "响应包含重复的 Content-Type")
    if len(ct_values) == 1:
        parts = [part.strip() for part in ct_values[0].split(";")]
        _require(parts[0].lower() == "application/json", "接口响应类型不是 JSON")
        for param in parts[1:]:
            if not param:
                continue
            k, sep, v = param.partition("=")
            if sep and k.strip().lower() == "charset":
                charset = v.strip().strip('"').strip("'").lower()
                _require(charset in ("utf-8", "utf8"), "不支持的响应字符集")

    return content_length


def _read_discover_body(
    resp: http.client.HTTPResponse,
    sock: Any,
    content_length: int | None,
    deadline: float,
) -> bytes:
    buf = bytearray()
    limit = content_length if content_length is not None else MAX_DISCOVER_BYTES + 1
    while len(buf) < limit:
        _set_socket_timeout(sock, deadline)
        chunk = resp.read1(min(_READ_CHUNK_SIZE, limit - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
        _require(len(buf) <= MAX_DISCOVER_BYTES, "接口响应超出大小限制")

    if content_length is not None and len(buf) != content_length:
        raise ValueError("接口响应不完整")
    if resp.chunked and not resp.isclosed():
        raise ValueError("接口响应不完整")
    _require(bool(buf), "接口返回空响应")
    return bytes(buf)


def _parse_models_payload(raw_body: bytes) -> list[str]:
    try:
        text = raw_body.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ValueError("接口响应不是有效的 UTF-8") from None
    try:
        data = json.loads(text, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise ValueError("接口响应不是有效的 JSON") from None

    _require(type(data) is dict, "模型目录响应格式无效")
    _require(data.get("error") is None, "接口返回错误，未读取型号列表")
    _require("data" in data, "模型目录响应缺少 data 字段")
    items = data["data"]
    if items is None:
        return []
    _require(type(items) is list, "模型目录 data 字段格式无效")
    _require(len(items) <= MAX_DISCOVER_ITEMS, "模型列表项数量超出限制")

    found: set[str] = set()
    for item in items:
        if item is None:
            continue
        _require(type(item) is dict, "模型列表项格式无效")
        mid = item.get("id")
        if _is_valid_model(mid):
            found.add(mid)
    return sorted(found)[:MAX_DISCOVER_MODELS]


def _fetch_models(
    base_info: dict[str, Any], token: str | None
) -> tuple[list[str], int | None, int | None]:
    scheme = base_info["scheme"]
    host = base_info["host"]
    port = base_info["port"]
    path = f"{base_info['path']}/models"

    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    deadline = time.monotonic() + DISCOVER_TIMEOUT
    conn: http.client.HTTPConnection | None = None
    resp: http.client.HTTPResponse | None = None
    try:
        if scheme == "http":
            conn = http.client.HTTPConnection(host, port=port, timeout=DISCOVER_TIMEOUT)
        else:
            conn = http.client.HTTPSConnection(
                host, port=port, timeout=DISCOVER_TIMEOUT, context=_build_ssl_context()
            )
        conn.connect()
        sock = conn.sock
        _set_socket_timeout(sock, deadline)
        conn.putrequest("GET", path, skip_accept_encoding=True)
        for name, value in headers.items():
            conn.putheader(name, value)
        conn.endheaders()

        _set_socket_timeout(sock, deadline)
        resp = conn.getresponse()
        content_length = _validate_discover_headers(resp)
        raw_body = _read_discover_body(resp, sock, content_length, deadline)
        rem_hdr = _parse_rate_limit_header(resp.headers, "x-ratelimit-remaining-requests")
        lim_hdr = _parse_rate_limit_header(resp.headers, "x-ratelimit-limit-requests")
    except ssl.SSLCertVerificationError:
        raise ValueError("HTTPS 证书校验失败") from None
    except ssl.SSLError as exc:
        if "timed out" in str(exc).lower():
            raise ValueError("查询模型目录超时") from None
        raise ValueError("HTTPS 连接失败") from None
    except (TimeoutError, socket.timeout):
        raise ValueError("查询模型目录超时") from None
    except http.client.IncompleteRead:
        raise ValueError("接口响应不完整") from None
    except http.client.LineTooLong:
        raise ValueError("接口响应头超出大小限制") from None
    except http.client.HTTPException:
        raise ValueError("接口响应格式无效") from None
    except (OSError, OverflowError):
        raise ValueError("无法连接到模型服务") from None
    except ValueError:
        raise
    finally:
        if resp is not None:
            resp.close()
        if conn is not None:
            conn.close()

    models = _parse_models_payload(raw_body)
    return models, rem_hdr, lim_hdr


def _snapshot(root: Path, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    now = time.time()
    if conn is not None:
        channels = _read_channels(conn, now)
    else:
        with _open_ro(root) as ro_conn:
            channels = _read_channels(ro_conn, now)
    return {"channels": channels, "detected": _detect_clients()}


def observe(
    home: Path, url: str, remaining: int | None, limit: int | None = None
) -> dict[str, Any]:
    """Record shared per-origin remaining/limit counts observed from a text response."""
    root = _validate_home(home, create=False)
    info = _parse_url(url, is_base=False)
    if remaining is not None:
        _require(
            type(remaining) is int and 0 <= remaining <= _MAX_QUOTA,
            "remaining 必须为非负整数或 None",
        )
    if limit is not None:
        _require(
            type(limit) is int and 0 <= limit <= _MAX_QUOTA,
            "limit 必须为非负整数或 None",
        )
    return _record_quota(root, info, remaining, limit)


def panel(home: Path, a: dict[str, Any]) -> dict[str, Any]:
    """Handle local catalog commands: list, discover, save, and enable."""
    cmd = _validate_envelope_and_keys(a)

    if cmd == "list":
        root = _validate_home(home, create=False)
        return _snapshot(root)

    if cmd == "discover":
        _require(a.get("confirm") is True, "查询在线目录须显式确认 confirm=True")
        root = _validate_home(home, create=False)
        base_info = _parse_url(a.get("base"), is_base=True)
        key_env = _validate_key_env(a)
        if key_env:
            with _open_ro(root) as ro_conn:
                _ensure_key_not_borrowed(root, ro_conn, key_env, base_info["origin_id"])
        token = _read_key_env(key_env)
        models, rem_hdr, lim_hdr = _fetch_models(base_info, token)
        if rem_hdr is not None or lim_hdr is not None:
            _record_quota(root, base_info, rem_hdr, lim_hdr)
        view = _snapshot(root)
        view["models"] = models
        return view

    if cmd == "save":
        name = _validate_name(a.get("name"))
        base_info = _parse_url(a.get("base"), is_base=True)
        key_env = _validate_key_env(a)
        models = _validate_save_models(a.get("models"))
        kind = _validate_kind(a.get("kind"))
        with _open_rw(home) as (root, conn):
            count = conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
            _require(count < MAX_CHANNELS, f"已保存渠道数量达到上限（{MAX_CHANNELS}）")
            _ensure_key_not_borrowed(root, conn, key_env, base_info["origin_id"])
            now = time.time()
            cid = uuid.uuid4().hex
            conn.execute(
                """
                INSERT INTO channels (
                    id, name, base, origin_id, origin, key_env,
                    models_json, enabled, kind, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    cid,
                    name,
                    base_info["normalized"],
                    base_info["origin_id"],
                    base_info["origin_text"],
                    key_env,
                    json.dumps(models, ensure_ascii=False, separators=(",", ":")),
                    kind,
                    now,
                    now,
                ),
            )
            return _snapshot(root, conn)

    # cmd == "enable"
    channel_id = a.get("channel")
    enabled = a.get("enabled")
    _require(type(channel_id) is str and _CHANNEL_ID_RE.fullmatch(channel_id) is not None, "渠道标识无效")
    _require(type(enabled) is bool, "enabled 必须为布尔值")
    root = _validate_home(home, create=False)
    if not (root / DB_NAME).exists():
        raise ValueError("未找到指定渠道")
    with _open_rw(root) as (_root, conn):
        row = conn.execute(
            "SELECT origin_id, key_env FROM channels WHERE id = ?",
            (channel_id,),
        ).fetchone()
        _require(row is not None, "未找到指定渠道")
        if enabled:
            _ensure_key_not_borrowed(root, conn, row[1], row[0], exclude_id=channel_id)
        conn.execute(
            "UPDATE channels SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, time.time(), channel_id),
        )
        return _snapshot(root, conn)
