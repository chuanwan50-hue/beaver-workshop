"""Standalone stdlib backend for chat-triggered OpenAI-compatible video jobs.

All state lives in an independent SQLite database (``video_jobs.sqlite3``) under
``home``, and downloaded media files are written strictly inside ``home/videos``.
SQLite locks and transactions never span HTTP calls.
"""

from __future__ import annotations

import contextlib
import errno
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DB_NAME = "video_jobs.sqlite3"
VIDEOS_DIR_NAME = "videos"

SUBMIT_TIMEOUT = 30.0
POLL_TIMEOUT = 20.0
DOWNLOAD_TIMEOUT = 120.0

MAX_PROMPT_CHARS = 16_000
MAX_PROMPT_BYTES = 64_000
MAX_REQUEST_BYTES = 1 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_VIDEO_BYTES = 200 * 1024 * 1024
MAX_PANEL_JOBS = 500

_DB_SCHEMA_VERSION = 1
_DB_TIMEOUT_SECONDS = 15.0
_LEASE_GRACE_SECONDS = 30.0
_MAX_URL_LENGTH = 2048
_MAX_NAME_LENGTH = 80
_MAX_MODEL_LENGTH = 160
_MAX_OWNER_LENGTH = 128
_MAX_TURN_LENGTH = 256
_MAX_REMOTE_ID_LENGTH = 128
_MIN_SECONDS = 1
_MAX_SECONDS = 120
_MIN_DIMENSION = 64
_MAX_DIMENSION = 8192
_READ_CHUNK_SIZE = 65_536
_SEND_CHUNK_SIZE = 65_536
_DB_SIDECARS = ("", "-journal", "-wal", "-shm", "-lock")

_POSIX_DIR_FD = (
    os.name != "nt"
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
)

_HEX_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z", re.ASCII)
_ENV_NAME_RE = re.compile(r"\ABEAVER_KEY_[A-Z0-9_]{1,117}\Z", re.ASCII)
_MODEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,159}\Z", re.ASCII)
_SIZE_RE = re.compile(r"\A([1-9][0-9]{1,3})x([1-9][0-9]{1,3})\Z", re.ASCII)
_OWNER_RE = re.compile(r"\A[A-Za-z0-9._:-]{1,128}\Z", re.ASCII)
_REMOTE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)
_SAVED_NAME_RE = re.compile(r"\A([0-9a-f]{32})\.(?:mp4|webm|mov)\Z", re.ASCII)
_LOOPBACK_HTTP_NETLOC_RE = re.compile(r"\A127\.0\.0\.1:([1-9][0-9]{0,4})\Z", re.ASCII)
_IPV6_NETLOC_RE = re.compile(r"\A\[([^\]]+)\](?::([1-9][0-9]{0,4}))?\Z", re.ASCII)
_HOST_LABEL_RE = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z", re.ASCII)
_PORT_RE = re.compile(r"\A[1-9][0-9]{0,4}\Z", re.ASCII)
_DIGITS_RE = re.compile(r"\A[0-9]+\Z", re.ASCII)
_BAD_PCT_PATH_RE = re.compile(r"%(?:2e|2f|5c|00|0a|0d)", re.IGNORECASE)

_PANEL_CMDS: dict[str, frozenset[str]] = {
    "list": frozenset({"cmd"}),
    "save": frozenset({"cmd", "name", "base", "model", "key_env"}),
    "enable": frozenset({"cmd", "channel", "enabled"}),
    "default": frozenset({"cmd", "channel"}),
    "approve": frozenset({"cmd", "job"}),
    "deny": frozenset({"cmd", "job"}),
}
_CHAT_ACTIONS: dict[str, frozenset[str]] = {
    "video": frozenset({"action", "prompt", "channel", "seconds", "size"}),
    "video_status": frozenset({"action", "job"}),
}
_FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "key",
        "api_key",
        "apikey",
        "token",
        "secret",
        "password",
        "passwd",
        "authorization",
        "auth",
        "bearer",
        "credential",
        "credentials",
        "headers",
    }
)
_REMOTE_STATUS_MAP: dict[str, str] = {
    "queued": "queued",
    "pending": "queued",
    "submitted": "queued",
    "in_progress": "in_progress",
    "processing": "in_progress",
    "running": "in_progress",
    "completed": "completed",
    "succeeded": "completed",
    "done": "completed",
    "failed": "failed",
    "error": "failed",
    "expired": "failed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}
_VIDEO_CONTENT_TYPES: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "application/octet-stream": ".mp4",
}
_DETERMINISTIC_SUBMIT_4XX = frozenset({400, 401, 403, 404, 405, 413, 415, 422})
_DETERMINISTIC_DOWNLOAD_CODES = frozenset(
    {
        "redirect",
        "response_too_large",
        "unexpected_content_type",
        "invalid_headers",
        "unsupported_encoding",
        "empty_response",
        "path_error",
    }
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    default_channel TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channels (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    base TEXT NOT NULL,
    model TEXT NOT NULL,
    key_env TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (base, model, key_env)
);

CREATE TABLE IF NOT EXISTS jobs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    owner TEXT NOT NULL,
    turn TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    snap_base TEXT NOT NULL,
    snap_model TEXT NOT NULL,
    snap_key_env TEXT NOT NULL,
    prompt TEXT NOT NULL,
    seconds INTEGER NOT NULL,
    size TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'pending',
            'approved',
            'denied',
            'submitting',
            'queued',
            'in_progress',
            'downloading',
            'completed',
            'failed',
            'cancelled',
            'unknown'
        )
    ),
    remote_id TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    progress INTEGER,
    submit_attempts INTEGER NOT NULL DEFAULT 0 CHECK (submit_attempts IN (0, 1)),
    lease_until REAL NOT NULL DEFAULT 0,
    poll_until REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    approved_at REAL,
    submitted_at REAL,
    UNIQUE (owner, turn),
    FOREIGN KEY (channel_id) REFERENCES channels(id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_channel ON jobs(channel_id);
INSERT OR IGNORE INTO settings (id, default_channel) VALUES (1, '');
"""

_LOCKS_GUARD = threading.Lock()
_DB_LOCKS: dict[str, threading.Lock] = {}

__all__ = [
    "DB_NAME",
    "DOWNLOAD_TIMEOUT",
    "MAX_JSON_BYTES",
    "MAX_PANEL_JOBS",
    "MAX_PROMPT_BYTES",
    "MAX_PROMPT_CHARS",
    "MAX_REQUEST_BYTES",
    "MAX_VIDEO_BYTES",
    "POLL_TIMEOUT",
    "SUBMIT_TIMEOUT",
    "VIDEOS_DIR_NAME",
    "chat",
    "panel",
]


class _WireError(Exception):
    """Internal fixed-vocabulary, redacted transport/protocol failure."""

    def __init__(self, code: str, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _has_ctl(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _is_printable_ascii_token(value: str) -> bool:
    return all(0x21 <= ord(ch) <= 0x7E for ch in value)


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("invalid JSON constant")


def _lock_for(db_path: Path) -> threading.Lock:
    key = os.path.normcase(str(db_path))
    with _LOCKS_GUARD:
        lock = _DB_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DB_LOCKS[key] = lock
        return lock


def _check_keys(payload: Any, allowed: frozenset[str], label: str) -> dict[str, Any]:
    _require(isinstance(payload, dict), f"{label} 参数必须是字典")
    for raw_key in payload:
        _require(type(raw_key) is str, f"{label} 参数键名必须是字符串")
        if raw_key.lower() in _FORBIDDEN_SECRET_KEYS:
            raise ValueError("不得传入或保存密钥明文或自定义鉴权字段")
        if raw_key not in allowed:
            raise ValueError(f"{label} 包含不支持的字段")
    return payload


def _parse_base_url(raw: Any) -> tuple[str, str, int, str, str]:
    """Validate and normalize a channel base URL without any DNS or network I/O."""
    _require(type(raw) is str and bool(raw), "渠道地址必须是非空字符串")
    _require(len(raw) <= _MAX_URL_LENGTH, "渠道地址过长")
    _require(
        all(0x21 <= ord(ch) <= 0x7E for ch in raw),
        "渠道地址只能包含不含空白的可打印 ASCII 字符",
    )
    _require(
        "\\" not in raw and "?" not in raw and "#" not in raw and "@" not in raw,
        "渠道地址不得包含凭据、查询参数、片段或反斜杠",
    )
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise ValueError("渠道地址格式无效") from None

    scheme = parsed.scheme.lower()
    _require(
        scheme in ("http", "https") and raw.lower().startswith(f"{scheme}://"),
        "渠道地址仅支持 https:// 或 http://127.0.0.1:<端口>",
    )
    _require(
        bool(parsed.netloc)
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment,
        "渠道地址格式无效",
    )

    if scheme == "http":
        match = _LOOPBACK_HTTP_NETLOC_RE.fullmatch(parsed.netloc)
        _require(match is not None, "HTTP 仅允许显式 http://127.0.0.1:<端口>")
        port = int(match.group(1))
        _require(1 <= port <= 65535, "渠道端口超出范围")
        host = "127.0.0.1"
        authority = f"127.0.0.1:{port}"
    else:
        netloc = parsed.netloc
        if netloc.startswith("["):
            match = _IPV6_NETLOC_RE.fullmatch(netloc)
            _require(match is not None, "HTTPS 主机名无效")
            host_part, port_str = match.group(1), match.group(2)
            _require("%" not in host_part, "HTTPS 主机名无效")
            try:
                host = str(ipaddress.IPv6Address(host_part))
            except ValueError:
                raise ValueError("HTTPS 主机名无效") from None
            port = int(port_str) if port_str is not None else 443
            _require(1 <= port <= 65535, "渠道端口超出范围")
            authority = f"[{host}]" if port == 443 else f"[{host}]:{port}"
        else:
            if ":" in netloc:
                host_part, _, port_str = netloc.partition(":")
                _require(_PORT_RE.fullmatch(port_str) is not None, "渠道端口无效")
                port = int(port_str)
            else:
                host_part = netloc
                port = 443
            _require(
                bool(host_part)
                and len(host_part) <= 253
                and not host_part.startswith(".")
                and not host_part.endswith(".")
                and ".." not in host_part
                and all(_HOST_LABEL_RE.fullmatch(lbl) is not None for lbl in host_part.split(".")),
                "HTTPS 主机名无效",
            )
            _require(1 <= port <= 65535, "渠道端口超出范围")
            host = host_part.lower()
            authority = host if port == 443 else f"{host}:{port}"

    path = parsed.path
    _require(path == "" or path.startswith("/"), "渠道路径无效")
    _require("//" not in path, "渠道路径不得包含连续斜杠")
    _require(_BAD_PCT_PATH_RE.search(path) is None, "渠道路径包含禁止的转义序列")
    if path:
        segments = path.split("/")
        _require(all(seg not in (".", "..") for seg in segments), "渠道路径不得包含相对跳转")
        base_path = path.rstrip("/")
    else:
        base_path = ""

    normalized = f"{scheme}://{authority}{base_path}"
    return scheme, host, port, base_path, normalized


def _validate_name(raw: Any) -> tuple[str, str]:
    _require(type(raw) is str, "渠道名称必须是字符串")
    _require(not _has_ctl(raw), "渠道名称不得包含控制字符")
    name = raw.strip()
    _require(1 <= len(name) <= _MAX_NAME_LENGTH, "渠道名称不能为空且不超过 80 字")
    return name, name.casefold()


def _validate_model(raw: Any) -> str:
    _require(
        type(raw) is str
        and 1 <= len(raw) <= _MAX_MODEL_LENGTH
        and raw == raw.strip()
        and _MODEL_RE.fullmatch(raw) is not None,
        "模型名无效，请使用不含空白与特殊符号的原名",
    )
    return raw


def _validate_key_env(raw: Any) -> str:
    if raw is None or raw == "":
        return ""
    _require(
        type(raw) is str and _ENV_NAME_RE.fullmatch(raw) is not None,
        "key_env 必须为空或 BEAVER_KEY_ 开头的专用环境变量名，不得填写密钥明文",
    )
    return raw


def _validate_hex_id(raw: Any, message: str) -> str:
    _require(type(raw) is str and _HEX_ID_RE.fullmatch(raw) is not None, message)
    return raw


def _validate_owner(raw: Any) -> str:
    _require(
        type(raw) is str
        and 1 <= len(raw) <= _MAX_OWNER_LENGTH
        and _OWNER_RE.fullmatch(raw) is not None,
        "会话标识无效",
    )
    return raw


def _validate_turn(raw: Any) -> str:
    _require(
        type(raw) is str
        and 1 <= len(raw) <= _MAX_TURN_LENGTH
        and raw == raw.strip()
        and not _has_ctl(raw),
        "回合标识无效",
    )
    return raw


def _validate_prompt(raw: Any) -> str:
    _require(type(raw) is str, "prompt 必须是字符串")
    _require(
        all(not (ord(ch) < 0x20 and ch not in ("\n", "\r", "\t")) and ord(ch) != 0x7F for ch in raw),
        "prompt 包含非法控制字符",
    )
    _require(bool(raw.strip()), "prompt 不能为空")
    _require(len(raw) <= MAX_PROMPT_CHARS, "prompt 超出字符长度限制")
    try:
        encoded = raw.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("prompt 不是有效的 UTF-8 文本") from None
    _require(len(encoded) <= MAX_PROMPT_BYTES, "prompt 超出字节大小限制")
    return raw


def _validate_seconds(raw: Any) -> int:
    if raw is None:
        return 5
    _require(type(raw) is int and _MIN_SECONDS <= raw <= _MAX_SECONDS, "seconds 必须是 1 到 120 的整数")
    return raw


def _validate_size(raw: Any) -> str:
    if raw is None or raw == "":
        return ""
    _require(type(raw) is str, "size 必须是字符串")
    match = _SIZE_RE.fullmatch(raw)
    _require(match is not None, "size 格式应为 宽x高（例如 1280x720）")
    width = int(match.group(1))
    height = int(match.group(2))
    _require(
        _MIN_DIMENSION <= width <= _MAX_DIMENSION and _MIN_DIMENSION <= height <= _MAX_DIMENSION,
        "size 分辨率超出允许范围",
    )
    return raw


def _validate_remote_id(raw: Any) -> str:
    if (
        type(raw) is not str
        or not (1 <= len(raw) <= _MAX_REMOTE_ID_LENGTH)
        or ".." in raw
        or _REMOTE_ID_RE.fullmatch(raw) is None
    ):
        raise _WireError("invalid_remote_id", "上游返回的任务 ID 格式无效")
    return raw


def _read_credential(key_env: str) -> str | None:
    if key_env == "":
        return None
    _require(
        type(key_env) is str and _ENV_NAME_RE.fullmatch(key_env) is not None,
        "凭据环境变量名无效",
    )
    raw_token = os.environ.get(key_env)
    _require(raw_token is not None, "专用凭据环境变量未设置，未发出")
    _require(type(raw_token) is str and not _has_ctl(raw_token), "专用凭据值无效，未发出")
    token = raw_token.strip()
    _require(bool(token) and _is_printable_ascii_token(token), "专用凭据值无效，未发出")
    return token


def _ensure_home(home: Any, *, create: bool) -> tuple[Path, bool]:
    _require(isinstance(home, (str, Path)), "数据目录路径无效")
    raw = str(home)
    _require(bool(raw) and "\x00" not in raw and "\r" not in raw and "\n" not in raw, "数据目录路径无效")
    root = Path(raw)
    _require(root.is_absolute(), "数据目录必须是绝对路径")
    _require(".." not in root.parts, "数据目录不得包含相对跳转")

    cur = Path(root.anchor)
    for part in root.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            if not create:
                return root, False
            try:
                os.mkdir(cur, 0o700)
            except FileExistsError:
                try:
                    st = os.lstat(cur)
                except OSError:
                    raise ValueError("数据目录不可访问") from None
                _require(stat.S_ISDIR(st.st_mode), "数据目录包含链接或非目录")
            except OSError:
                raise ValueError("无法创建数据目录") from None
        except OSError:
            raise ValueError("数据目录不可访问") from None
        else:
            _require(stat.S_ISDIR(st.st_mode), "数据目录包含链接或非目录")

    try:
        final_st = os.lstat(root)
        resolved = root.resolve(strict=True)
    except OSError:
        raise ValueError("数据目录不可访问") from None
    _require(stat.S_ISDIR(final_st.st_mode) and resolved == root, "数据目录不能包含链接")
    return root, True


def _check_db_sidecars(root: Path) -> None:
    for suffix in _DB_SIDECARS:
        candidate = root / (DB_NAME + suffix)
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            raise ValueError("数据库路径不可访问") from None
        _require(
            stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
            "数据库路径包含链接或特殊文件",
        )


def _preopen_db_file(root: Path) -> os.stat_result | None:
    db_path = root / DB_NAME
    if _POSIX_DIR_FD:
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        file_flags = (
            os.O_RDWR
            | os.O_CREAT
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        dir_fd = -1
        file_fd = -1
        try:
            expected_dir = os.lstat(root)
            dir_fd = os.open(root, dir_flags)
            if not os.path.samestat(os.fstat(dir_fd), expected_dir):
                raise ValueError("数据目录已变更")
            file_fd = os.open(DB_NAME, file_flags, 0o600, dir_fd=dir_fd)
            fst = os.fstat(file_fd)
            _require(stat.S_ISREG(fst.st_mode) and fst.st_nlink == 1, "数据库路径包含链接或特殊文件")
            if fst.st_size == 0 and hasattr(os, "fchmod"):
                os.fchmod(file_fd, 0o600)
            return fst
        except ValueError:
            raise
        except OSError:
            raise ValueError("数据库路径包含链接或不可打开") from None
        finally:
            if file_fd >= 0:
                os.close(file_fd)
            if dir_fd >= 0:
                os.close(dir_fd)
    try:
        st = os.lstat(db_path)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("数据库路径不可访问") from None
    _require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "数据库路径包含链接或特殊文件")
    return st


def _is_busy_error(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


@contextlib.contextmanager
def _db_tx(root: Path, *, write: bool) -> Iterator[sqlite3.Connection]:
    db_path = root / DB_NAME
    lock = _lock_for(db_path)
    with lock:
        _require(
            os.path.isdir(root) and not root.is_symlink() and root.resolve(strict=True) == root,
            "数据目录不能包含链接",
        )
        _check_db_sidecars(root)
        expected_stat = _preopen_db_file(root) if write else None
        if not write:
            try:
                expected_stat = os.lstat(db_path)
            except FileNotFoundError:
                raise
            _require(
                stat.S_ISREG(expected_stat.st_mode) and expected_stat.st_nlink == 1,
                "数据库路径包含链接或特殊文件",
            )

        conn = sqlite3.connect(str(db_path), timeout=_DB_TIMEOUT_SECONDS, isolation_level=None)
        conn.row_factory = sqlite3.Row
        began = False
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(_DB_TIMEOUT_SECONDS * 1000)}")
            conn.execute("PRAGMA foreign_keys = ON")
            deadline = time.monotonic() + _DB_TIMEOUT_SECONDS
            begin_sql = "BEGIN IMMEDIATE" if write else "BEGIN DEFERRED"
            while True:
                try:
                    conn.execute(begin_sql)
                    began = True
                    break
                except sqlite3.OperationalError as exc:
                    if _is_busy_error(exc) and time.monotonic() < deadline:
                        time.sleep(0.01)
                        continue
                    raise ValueError("数据库繁忙，请稍后重试") from None

            _check_db_sidecars(root)
            _require(root.resolve(strict=True) == root, "数据目录不能包含链接")
            if expected_stat is not None:
                _require(os.path.samestat(os.lstat(db_path), expected_stat), "数据库文件在打开期间被替换")

            version = conn.execute("PRAGMA user_version").fetchone()[0]
            _require(version in (0, _DB_SCHEMA_VERSION), "视频数据库版本不受支持")
            if version == 0:
                _require(write, "视频数据库尚未初始化")
                for stmt in _SCHEMA_SQL.strip().split(";"):
                    cleaned = stmt.strip()
                    if cleaned:
                        conn.execute(cleaned)
                conn.execute(f"PRAGMA user_version = {_DB_SCHEMA_VERSION}")

            yield conn
            if began:
                conn.execute("COMMIT")
                began = False
        except BaseException:
            if began:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()


def _is_safe_saved_path(root: Path, job_id: str, raw_path: str) -> bool:
    if not raw_path:
        return True
    try:
        target = Path(raw_path)
        if not target.is_absolute() or ".." in target.parts:
            return False
        videos_dir = root / VIDEOS_DIR_NAME
        if target.parent != videos_dir:
            return False
        match = _SAVED_NAME_RE.fullmatch(target.name)
        if match is None or match.group(1) != job_id:
            return False
        dir_st = os.lstat(videos_dir)
        if not stat.S_ISDIR(dir_st.st_mode) or videos_dir.resolve(strict=True) != videos_dir:
            return False
        file_st = os.lstat(target)
        return stat.S_ISREG(file_st.st_mode) and file_st.st_nlink == 1
    except OSError:
        return False


def _panel_snapshot(root: Path, conn: sqlite3.Connection) -> dict[str, Any]:
    channel_rows = conn.execute(
        "SELECT id, name, base, model, key_env, enabled FROM channels ORDER BY seq ASC"
    ).fetchall()
    channels = [
        {
            "id": row["id"],
            "name": row["name"],
            "base": row["base"],
            "model": row["model"],
            "key_env": row["key_env"],
            "enabled": bool(row["enabled"]),
        }
        for row in channel_rows
    ]
    enabled_ids = {c["id"] for c in channels if c["enabled"]}
    default_row = conn.execute("SELECT default_channel FROM settings WHERE id = 1").fetchone()
    default_id = default_row["default_channel"] if default_row else ""
    if default_id not in enabled_ids:
        default_id = ""

    job_rows = conn.execute(
        """
        SELECT id, channel_id, prompt, status, remote_id, local_path, error, seconds, size
        FROM jobs
        ORDER BY seq DESC
        LIMIT ?
        """,
        (MAX_PANEL_JOBS,),
    ).fetchall()
    jobs: list[dict[str, Any]] = []
    for row in job_rows:
        local_path = row["local_path"]
        error = row["error"]
        if local_path and not _is_safe_saved_path(root, row["id"], local_path):
            local_path = ""
            error = error or "回片路径异常"
        jobs.append(
            {
                "id": row["id"],
                "channel": row["channel_id"],
                "prompt": row["prompt"],
                "seconds": row["seconds"], "size": row["size"],
                "status": row["status"],
                "remote": row["remote_id"],
                "path": local_path,
                "error": error,
            }
        )
    return {"channels": channels, "default": default_id, "jobs": jobs}


def _chat_record(row: sqlite3.Row | dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    local_path = row["local_path"]
    if root is not None and local_path:
        _require(_is_safe_saved_path(root, row["id"], local_path), "回片路径异常")
    return {
        "id": row["id"],
        "channel": row["channel_id"],
        "model": row["snap_model"],
        "prompt": row["prompt"],
        "seconds": int(row["seconds"]),
        "size": row["size"],
        "status": row["status"],
        "remote": row["remote_id"],
        "path": local_path,
        "error": row["error"],
        "progress": int(row["progress"]) if row["progress"] is not None else None,
    }


def _load_job(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def _load_channel(conn: sqlite3.Connection, channel_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()


def _check_channel_matches(conn: sqlite3.Connection, job: sqlite3.Row) -> sqlite3.Row:
    channel = _load_channel(conn, job["channel_id"])
    _require(channel is not None, "视频渠道不存在")
    _require(bool(channel["enabled"]), "视频渠道已停用")
    _require(
        channel["base"] == job["snap_base"]
        and channel["model"] == job["snap_model"]
        and channel["key_env"] == job["snap_key_env"],
        "渠道配置已变更，工单已阻止",
    )
    return channel


def _build_multipart(fields: list[tuple[str, str]]) -> tuple[str, bytes]:
    encoded_fields = [(name, value.encode("utf-8")) for name, value in fields]
    while True:
        boundary = f"----BeaverVideo{secrets.token_hex(16)}"
        boundary_bytes = boundary.encode("ascii")
        if all(boundary_bytes not in val for _, val in encoded_fields):
            break
    parts: list[bytes] = []
    for name, val_bytes in encoded_fields:
        parts.append(b"--" + boundary_bytes + b"\r\n")
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii"))
        parts.append(val_bytes + b"\r\n")
    parts.append(b"--" + boundary_bytes + b"--\r\n")
    body = b"".join(parts)
    if len(body) > MAX_REQUEST_BYTES:
        raise _WireError("request_too_large", "请求体超出大小限制")
    return boundary, body


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise _WireError("timeout", "请求超时")
    return left


def _set_sock_timeout(sock: Any, deadline: float) -> None:
    left = _remaining(deadline)
    if sock is None:
        return
    try:
        if sock.fileno() != -1:
            sock.settimeout(left)
    except OSError:
        pass


def _validate_response_headers(
    resp: http.client.HTTPResponse,
    *,
    ok_statuses: frozenset[int],
    max_bytes: int,
    expect: str,
) -> tuple[int | None, str]:
    status = resp.status
    if type(status) is not int or not (100 <= status <= 599):
        raise _WireError("malformed_http", "上游响应状态无效")
    if 300 <= status < 400:
        raise _WireError("redirect", "上游重定向已拒绝", http_status=status)
    if status not in ok_statuses:
        raise _WireError("http_error", f"上游接口返回错误（HTTP {status}）", http_status=status)

    ce_values = resp.headers.get_all("Content-Encoding") or []
    ce_tokens = [
        item.strip().lower()
        for value in ce_values
        for item in value.split(",")
        if item.strip()
    ]
    if any(item != "identity" for item in ce_tokens):
        raise _WireError("unsupported_encoding", "不支持的响应压缩编码")

    te_values = resp.headers.get_all("Transfer-Encoding") or []
    te_tokens = [
        item.strip().lower()
        for value in te_values
        for item in value.split(",")
        if item.strip()
    ]
    if te_values and (te_tokens != ["chunked"] or not resp.chunked):
        raise _WireError("unsupported_encoding", "不支持的传输编码")

    cl_values = resp.headers.get_all("Content-Length") or []
    if cl_values and te_values:
        raise _WireError("invalid_headers", "响应长度头冲突")
    if len(cl_values) > 1:
        raise _WireError("invalid_headers", "响应包含多个 Content-Length")

    content_length: int | None = None
    if len(cl_values) == 1:
        raw_cl = cl_values[0].strip()
        if not _DIGITS_RE.fullmatch(raw_cl):
            raise _WireError("invalid_headers", "Content-Length 格式无效")
        if len(raw_cl.lstrip("0")) > 12:
            raise _WireError("response_too_large", "响应超出大小限制")
        content_length = int(raw_cl)
        if content_length == 0:
            raise _WireError("empty_response", "响应内容为空")
        if content_length > max_bytes:
            raise _WireError("response_too_large", "响应超出大小限制")

    ct_values = resp.headers.get_all("Content-Type") or []
    if len(ct_values) > 1:
        raise _WireError("invalid_headers", "响应包含多个 Content-Type")

    media_type = ""
    if len(ct_values) == 1:
        parts = [part.strip() for part in ct_values[0].split(";")]
        media_type = parts[0].lower()
        if expect == "json":
            if media_type != "application/json":
                raise _WireError("unexpected_content_type", "响应类型不是 JSON")
            for param in parts[1:]:
                if not param:
                    continue
                k, sep, v = param.partition("=")
                if sep and k.strip().lower() == "charset":
                    charset = v.strip().strip('"').strip("'").lower()
                    if charset not in ("utf-8", "utf8"):
                        raise _WireError("unsupported_encoding", "不支持的响应字符集")
        elif expect == "video":
            if media_type not in _VIDEO_CONTENT_TYPES:
                raise _WireError("unexpected_content_type", "响应类型不是允许的视频格式")
    return content_length, media_type


def _open_connection(scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    if scheme == "http":
        return http.client.HTTPConnection(host, port=port, timeout=timeout)
    context = ssl.create_default_context()
    return http.client.HTTPSConnection(host, port=port, timeout=timeout, context=context)


def _send_request(
    conn: http.client.HTTPConnection,
    method: str,
    target_path: str,
    headers: dict[str, str],
    body: bytes | None,
    deadline: float,
) -> tuple[http.client.HTTPResponse, Any]:
    conn.connect()
    sock = conn.sock
    _set_sock_timeout(sock, deadline)
    conn.putrequest(method, target_path, skip_accept_encoding=True)
    for name, value in headers.items():
        conn.putheader(name, value)
    conn.endheaders()
    if body:
        for offset in range(0, len(body), _SEND_CHUNK_SIZE):
            _set_sock_timeout(sock, deadline)
            conn.send(body[offset : offset + _SEND_CHUNK_SIZE])
    _set_sock_timeout(sock, deadline)
    return conn.getresponse(), sock


def _read_bounded_bytes(
    resp: http.client.HTTPResponse,
    sock: Any,
    content_length: int | None,
    max_bytes: int,
    deadline: float,
) -> bytes:
    buf = bytearray()
    limit = content_length if content_length is not None else max_bytes + 1
    while len(buf) < limit:
        _set_sock_timeout(sock, deadline)
        to_read = min(_READ_CHUNK_SIZE, limit - len(buf))
        chunk = resp.read1(to_read)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise _WireError("response_too_large", "响应超出大小限制")
    if content_length is not None and len(buf) != content_length:
        raise _WireError("response_truncated", "响应内容被截断")
    if resp.chunked and not resp.isclosed():
        raise _WireError("response_truncated", "响应内容被截断")
    if not buf:
        raise _WireError("empty_response", "响应内容为空")
    return bytes(buf)


def _map_transport_error(exc: Exception) -> _WireError:
    if isinstance(exc, _WireError):
        return exc
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return _WireError("timeout", "请求超时")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return _WireError("tls_verify_failed", "TLS 证书校验失败")
    if isinstance(exc, ssl.SSLError):
        if "timed out" in str(exc).lower():
            return _WireError("timeout", "请求超时")
        return _WireError("tls_error", "TLS 连接失败")
    if isinstance(exc, http.client.IncompleteRead):
        return _WireError("response_truncated", "响应内容被截断")
    if isinstance(exc, http.client.RemoteDisconnected):
        return _WireError("connection_closed", "上游提前关闭连接")
    if isinstance(exc, http.client.LineTooLong):
        return _WireError("header_too_large", "响应头超出大小限制")
    if isinstance(exc, http.client.HTTPException):
        return _WireError("malformed_http", "上游响应格式无效")
    if isinstance(exc, socket.gaierror):
        return _WireError("dns_error", "域名解析失败")
    if isinstance(exc, ConnectionRefusedError):
        return _WireError("connection_refused", "无法连接到目标地址")
    if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
        return _WireError("connection_reset", "连接被重置")
    if isinstance(exc, (OSError, OverflowError, ValueError)):
        return _WireError("network_error", "网络请求失败")
    return _WireError("network_error", "请求异常中断")


def _http_json(
    *,
    method: str,
    scheme: str,
    host: str,
    port: int,
    target_path: str,
    token: str | None,
    content_type: str | None,
    body: bytes | None,
    ok_statuses: frozenset[int],
    timeout: float,
    job_id: str | None = None,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if content_type is not None:
        headers["Content-Type"] = content_type
    if body is not None:
        headers["Content-Length"] = str(len(body))
    if job_id is not None:
        headers["X-Beaver-Job"] = job_id
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    deadline = time.monotonic() + timeout
    conn: http.client.HTTPConnection | None = None
    resp: http.client.HTTPResponse | None = None
    try:
        conn = _open_connection(scheme, host, port, timeout)
        resp, sock = _send_request(conn, method, target_path, headers, body, deadline)
        content_length, _ = _validate_response_headers(
            resp, ok_statuses=ok_statuses, max_bytes=MAX_JSON_BYTES, expect="json"
        )
        raw = _read_bounded_bytes(resp, sock, content_length, MAX_JSON_BYTES, deadline)
    except Exception as exc:
        raise _map_transport_error(exc) from None
    finally:
        if resp is not None:
            resp.close()
        if conn is not None:
            conn.close()

    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _WireError("invalid_utf8", "响应不是有效的 UTF-8") from None
    try:
        data = json.loads(decoded, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise _WireError("invalid_json", "响应不是有效的 JSON") from None
    if not isinstance(data, dict):
        raise _WireError("invalid_response", "响应 JSON 必须是对象")
    return data


def _parse_video_payload(
    data: dict[str, Any], *, expected_remote_id: str | None
) -> tuple[str, str, int | None]:
    obj = data.get("object")
    if obj is not None and obj != "video":
        raise _WireError("invalid_response", "响应对象类型不符")

    raw_id = data.get("id")
    if expected_remote_id is None:
        remote_id = _validate_remote_id(raw_id)
    else:
        if raw_id is not None:
            remote_id = _validate_remote_id(raw_id)
            if remote_id != expected_remote_id:
                raise _WireError("remote_id_mismatch", "上游返回的任务 ID 不匹配")
        else:
            remote_id = expected_remote_id

    raw_status = data.get("status")
    has_error = data.get("error") is not None
    if type(raw_status) is not str:
        if has_error:
            raise _WireError("upstream_error", "上游返回错误")
        raise _WireError("invalid_response", "响应缺少任务状态")
    mapped = _REMOTE_STATUS_MAP.get(raw_status.strip().lower())
    if mapped is None:
        raise _WireError("unknown_status", "上游返回未知任务状态")
    if has_error and mapped not in ("failed", "cancelled"):
        raise _WireError("upstream_error", "上游返回错误")

    progress: int | None = None
    raw_progress = data.get("progress")
    if type(raw_progress) is int and 0 <= raw_progress <= 100:
        progress = raw_progress
    return remote_id, mapped, progress


def _open_videos_dir(root: Path) -> tuple[Path, int, os.stat_result]:
    videos_dir = root / VIDEOS_DIR_NAME
    try:
        root_resolved = root.resolve(strict=True)
    except OSError:
        raise _WireError("path_error", "数据目录不可访问") from None
    if root_resolved != root:
        raise _WireError("path_error", "数据目录包含链接")

    try:
        st = os.lstat(videos_dir)
    except FileNotFoundError:
        try:
            os.mkdir(videos_dir, 0o700)
        except FileExistsError:
            try:
                st = os.lstat(videos_dir)
            except OSError:
                raise _WireError("path_error", "回片目录不可访问") from None
        except OSError:
            raise _WireError("path_error", "无法创建回片目录") from None
        else:
            try:
                st = os.lstat(videos_dir)
            except OSError:
                raise _WireError("path_error", "回片目录不可访问") from None
    except OSError:
        raise _WireError("path_error", "回片目录不可访问") from None

    if not stat.S_ISDIR(st.st_mode):
        raise _WireError("path_error", "回片目录不能是链接或文件")
    try:
        resolved = videos_dir.resolve(strict=True)
    except OSError:
        raise _WireError("path_error", "回片目录不可访问") from None
    if resolved != videos_dir or resolved.parent != root:
        raise _WireError("path_error", "回片目录路径越界或包含链接")

    if _POSIX_DIR_FD:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            dir_fd = os.open(videos_dir, flags)
            fst = os.fstat(dir_fd)
            if not stat.S_ISDIR(fst.st_mode) or not os.path.samestat(fst, st):
                os.close(dir_fd)
                raise _WireError("path_error", "回片目录已变更")
            return videos_dir, dir_fd, fst
        except _WireError:
            raise
        except OSError:
            raise _WireError("path_error", "回片目录包含链接或不可打开") from None
    return videos_dir, -1, st


def _remove_part(videos_dir: Path, dir_fd: int, part_name: str) -> None:
    if not part_name:
        return
    try:
        if dir_fd >= 0 and _POSIX_DIR_FD:
            os.unlink(part_name, dir_fd=dir_fd)
        else:
            os.unlink(videos_dir / part_name)
    except OSError:
        pass


class _StagedDownload:
    def __init__(
        self,
        videos_dir: Path,
        dir_fd: int,
        dir_stat: os.stat_result,
        part_name: str,
        ext: str,
        part_stat: os.stat_result,
    ) -> None:
        self.videos_dir = videos_dir
        self.dir_fd = dir_fd
        self.dir_stat = dir_stat
        self.part_name = part_name
        self.ext = ext
        self.part_stat = part_stat
        self._closed = False

    def finalize(self, root: Path, job_id: str) -> Path:
        final_name = f"{job_id}{self.ext}"
        final_path = self.videos_dir / final_name
        if final_path.parent != self.videos_dir or self.videos_dir.parent != root:
            raise _WireError("path_error", "回片路径越界")
        try:
            if root.resolve(strict=True) != root or self.videos_dir.resolve(strict=True) != self.videos_dir:
                raise _WireError("path_error", "回片目录包含链接")
            cur_dir_st = os.lstat(self.videos_dir)
            if not stat.S_ISDIR(cur_dir_st.st_mode) or not os.path.samestat(cur_dir_st, self.dir_stat):
                raise _WireError("path_error", "回片目录已变更")
            if self.dir_fd >= 0 and _POSIX_DIR_FD:
                cur_part_st = os.lstat(self.part_name, dir_fd=self.dir_fd)
                if not stat.S_ISREG(cur_part_st.st_mode) or not os.path.samestat(cur_part_st, self.part_stat):
                    raise _WireError("path_error", "回片临时文件已变更")
                try:
                    os.lstat(final_name, dir_fd=self.dir_fd)
                except FileNotFoundError:
                    pass
                else:
                    raise _WireError("path_error", "回片目标文件已存在")
                try:
                    os.link(
                        self.part_name,
                        final_name,
                        src_dir_fd=self.dir_fd,
                        dst_dir_fd=self.dir_fd,
                    )
                except FileExistsError:
                    raise _WireError("path_error", "回片目标文件已存在") from None
                except OSError as exc:
                    if exc.errno not in (errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP), errno.EXDEV):
                        raise _WireError("path_error", "保存回片文件失败") from None
                    try:
                        os.lstat(final_name, dir_fd=self.dir_fd)
                    except FileNotFoundError:
                        pass
                    else:
                        raise _WireError("path_error", "回片目标文件已存在")
                    os.replace(
                        self.part_name,
                        final_name,
                        src_dir_fd=self.dir_fd,
                        dst_dir_fd=self.dir_fd,
                    )
                else:
                    os.unlink(self.part_name, dir_fd=self.dir_fd)
                self.part_name = ""
            else:
                try:
                    os.lstat(final_path)
                except FileNotFoundError:
                    pass
                else:
                    raise _WireError("path_error", "回片目标文件已存在")
                os.replace(self.videos_dir / self.part_name, final_path)
                self.part_name = ""

            final_st = os.lstat(final_path)
            if (
                not stat.S_ISREG(final_st.st_mode)
                or final_st.st_nlink != 1
                or not os.path.samestat(final_st, self.part_stat)
                or final_path.resolve(strict=True) != final_path
            ):
                raise _WireError("path_error", "回片文件校验失败")
            return final_path
        except _WireError:
            raise
        except OSError:
            raise _WireError("path_error", "保存回片文件失败") from None

    def close(self, *, discard: bool) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if discard and self.part_name:
                _remove_part(self.videos_dir, self.dir_fd, self.part_name)
                self.part_name = ""
        finally:
            if self.dir_fd >= 0:
                os.close(self.dir_fd)
                self.dir_fd = -1


def _download_video(
    *,
    root: Path,
    job_id: str,
    scheme: str,
    host: str,
    port: int,
    target_path: str,
    token: str | None,
    timeout: float,
) -> _StagedDownload:
    videos_dir, dir_fd, dir_stat = _open_videos_dir(root)
    headers = {
        "Accept": "video/*, application/octet-stream",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    deadline = time.monotonic() + timeout
    conn: http.client.HTTPConnection | None = None
    resp: http.client.HTTPResponse | None = None
    file_fd = -1
    part_name = ""
    keep = False
    try:
        conn = _open_connection(scheme, host, port, timeout)
        resp, sock = _send_request(conn, "GET", target_path, headers, None, deadline)
        content_length, media_type = _validate_response_headers(
            resp, ok_statuses=frozenset({200}), max_bytes=MAX_VIDEO_BYTES, expect="video"
        )
        ext = _VIDEO_CONTENT_TYPES.get(media_type, ".mp4")
        part_name = f".{job_id}.{secrets.token_hex(8)}.part"
        open_flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_BINARY", 0)
        )
        try:
            if dir_fd >= 0 and _POSIX_DIR_FD:
                file_fd = os.open(part_name, open_flags, 0o600, dir_fd=dir_fd)
            else:
                file_fd = os.open(videos_dir / part_name, open_flags, 0o600)
            if hasattr(os, "fchmod"):
                os.fchmod(file_fd, 0o600)
        except OSError:
            part_name = ""
            raise _WireError("path_error", "无法创建回片临时文件") from None

        written = 0
        limit = content_length if content_length is not None else MAX_VIDEO_BYTES + 1
        while written < limit:
            _set_sock_timeout(sock, deadline)
            to_read = min(_READ_CHUNK_SIZE, limit - written)
            chunk = resp.read1(to_read)
            if not chunk:
                break
            if written + len(chunk) > MAX_VIDEO_BYTES:
                raise _WireError("response_too_large", "视频文件超出大小限制")
            view = memoryview(chunk)
            while view:
                try:
                    sent = os.write(file_fd, view)
                except OSError:
                    raise _WireError("path_error", "写入回片文件失败") from None
                view = view[sent:]
                written += sent

        if content_length is not None and written != content_length:
            raise _WireError("response_truncated", "视频下载被截断")
        if resp.chunked and not resp.isclosed():
            raise _WireError("response_truncated", "视频下载被截断")
        if written == 0:
            raise _WireError("empty_response", "视频内容为空")

        part_stat = os.fstat(file_fd)
        if (
            not stat.S_ISREG(part_stat.st_mode)
            or part_stat.st_nlink != 1
            or part_stat.st_size != written
        ):
            raise _WireError("path_error", "回片临时文件异常")
        os.close(file_fd)
        file_fd = -1
        keep = True
        return _StagedDownload(videos_dir, dir_fd, dir_stat, part_name, ext, part_stat)
    except Exception as exc:
        raise _map_transport_error(exc) from None
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        if resp is not None:
            resp.close()
        if conn is not None:
            conn.close()
        if not keep:
            _remove_part(videos_dir, dir_fd, part_name)
            if dir_fd >= 0:
                os.close(dir_fd)


def _perform_download(
    root: Path,
    job_id: str,
    remote_id: str,
    snap_base: str,
    token: str | None,
    lease_until: float,
) -> dict[str, Any]:
    try:
        scheme, host, port, base_path, _ = _parse_base_url(snap_base)
        safe_remote = _validate_remote_id(remote_id)
        staged = _download_video(
            root=root,
            job_id=job_id,
            scheme=scheme,
            host=host,
            port=port,
            target_path=f"{base_path}/videos/{safe_remote}/content",
            token=token,
            timeout=DOWNLOAD_TIMEOUT,
        )
    except _WireError as exc:
        now = time.time()
        deterministic = exc.code in _DETERMINISTIC_DOWNLOAD_CODES or (
            exc.code == "http_error"
            and exc.http_status is not None
            and 400 <= exc.http_status < 500
            and exc.http_status not in (408, 429)
        )
        next_status = "failed" if deterministic else "in_progress"
        with _db_tx(root, write=True) as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, error = ?, lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'downloading' AND lease_until = ?
                """,
                (next_status, exc.message, now, job_id, lease_until),
            )
            row = _load_job(conn, job_id)
            _require(row is not None, "工单不存在")
            return _chat_record(row)
    except ValueError as exc:
        now = time.time()
        with _db_tx(root, write=True) as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'failed', error = ?, lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'downloading' AND lease_until = ?
                """,
                (str(exc), now, job_id, lease_until),
            )
            row = _load_job(conn, job_id)
            _require(row is not None, "工单不存在")
            return _chat_record(row)

    discard = True
    deferred_err: str | None = None
    result: dict[str, Any] | None = None
    try:
        now = time.time()
        with _db_tx(root, write=True) as conn:
            job = _load_job(conn, job_id)
            _require(job is not None, "工单不存在")
            if job["status"] != "downloading" or job["lease_until"] != lease_until or job["local_path"]:
                return _chat_record(job, root=root)
            try:
                _check_channel_matches(conn, job)
            except ValueError as exc:
                deferred_err = str(exc)
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'in_progress', error = ?, lease_until = 0, updated_at = ?
                    WHERE id = ? AND status = 'downloading' AND lease_until = ?
                    """,
                    (deferred_err, now, job_id, lease_until),
                )
            else:
                try:
                    final_path = staged.finalize(root, job_id)
                except _WireError as exc:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed', error = ?, lease_until = 0, updated_at = ?
                        WHERE id = ? AND status = 'downloading' AND lease_until = ?
                        """,
                        (exc.message, now, job_id, lease_until),
                    )
                else:
                    discard = False
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'completed', local_path = ?, error = '', progress = 100,
                            lease_until = 0, updated_at = ?
                        WHERE id = ? AND status = 'downloading' AND lease_until = ?
                        """,
                        (str(final_path), now, job_id, lease_until),
                    )
                updated = _load_job(conn, job_id)
                _require(updated is not None, "工单不存在")
                result = _chat_record(updated)
    finally:
        staged.close(discard=discard)

    if deferred_err is not None:
        raise ValueError(deferred_err)
    assert result is not None
    return result


def panel(home: Path, a: dict[str, Any]) -> dict[str, Any]:
    """Handle local offline panel operations for video channels and approvals."""
    _require(isinstance(a, dict), "参数必须是字典")
    cmd = a.get("cmd")
    _require(type(cmd) is str and cmd in _PANEL_CMDS, "不支持的视频面板命令")
    payload = _check_keys(a, _PANEL_CMDS[cmd], f"panel.{cmd}")

    if cmd == "list":
        root, exists = _ensure_home(home, create=False)
        if not exists:
            return {"channels": [], "default": "", "jobs": []}
        _check_db_sidecars(root)
        try:
            with _db_tx(root, write=False) as conn:
                return _panel_snapshot(root, conn)
        except FileNotFoundError:
            return {"channels": [], "default": "", "jobs": []}

    root, _ = _ensure_home(home, create=True)
    with _db_tx(root, write=True) as conn:
        now = time.time()
        if cmd == "save":
            name, name_key = _validate_name(payload.get("name"))
            _, _, _, _, base = _parse_base_url(payload.get("base"))
            model = _validate_model(payload.get("model"))
            key_env = _validate_key_env(payload.get("key_env"))
            channel_id = uuid.uuid4().hex
            try:
                conn.execute(
                    """
                    INSERT INTO channels (id, name, name_key, base, model, key_env, enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (channel_id, name, name_key, base, model, key_env, now, now),
                )
            except sqlite3.IntegrityError:
                raise ValueError("渠道名称或配置已存在") from None
        elif cmd == "enable":
            channel_id = _validate_hex_id(payload.get("channel"), "渠道不存在")
            enabled = payload.get("enabled")
            _require(type(enabled) is bool, "enabled 必须是布尔值")
            cur = conn.execute(
                "UPDATE channels SET enabled = ?, updated_at = ? WHERE id = ?",
                (1 if enabled else 0, now, channel_id),
            )
            _require(cur.rowcount == 1, "渠道不存在")
            if not enabled:
                conn.execute(
                    "UPDATE settings SET default_channel = '' WHERE id = 1 AND default_channel = ?",
                    (channel_id,),
                )
        elif cmd == "default":
            raw_channel = payload.get("channel")
            _require(type(raw_channel) is str, "channel 必须是字符串")
            if raw_channel == "":
                conn.execute("UPDATE settings SET default_channel = '' WHERE id = 1")
            else:
                channel_id = _validate_hex_id(raw_channel, "渠道不存在")
                channel = _load_channel(conn, channel_id)
                _require(channel is not None, "渠道不存在")
                _require(bool(channel["enabled"]), "渠道未启用，不能设为默认")
                conn.execute("UPDATE settings SET default_channel = ? WHERE id = 1", (channel_id,))
        elif cmd == "approve":
            job_id = _validate_hex_id(payload.get("job"), "工单不存在")
            job = _load_job(conn, job_id)
            _require(job is not None, "工单不存在")
            _require(job["status"] == "pending", "仅待批准工单可批准")
            _check_channel_matches(conn, job)
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'approved', approved_at = ?, updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (now, now, job_id),
            )
            _require(cur.rowcount == 1, "工单状态已变化，请刷新后重试")
        elif cmd == "deny":
            job_id = _validate_hex_id(payload.get("job"), "工单不存在")
            job = _load_job(conn, job_id)
            _require(job is not None, "工单不存在")
            _require(job["status"] in ("pending", "approved"), "仅待批准或待提交工单可拒绝")
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'denied', error = '面板已拒绝', updated_at = ?
                WHERE id = ? AND status IN ('pending', 'approved')
                """,
                (now, job_id),
            )
            _require(cur.rowcount == 1, "工单状态已变化，请刷新后重试")
        return _panel_snapshot(root, conn)


def _handle_chat_create(root: Path, owner: str, turn: str, payload: dict[str, Any]) -> dict[str, Any]:
    prompt = _validate_prompt(payload.get("prompt"))
    seconds = _validate_seconds(payload.get("seconds"))
    size = _validate_size(payload.get("size"))
    raw_channel = payload.get("channel")
    if raw_channel is not None and raw_channel != "":
        requested_channel = _validate_hex_id(raw_channel, "视频渠道不存在")
    else:
        requested_channel = ""

    with _db_tx(root, write=True) as conn:
        prior = conn.execute(
            "SELECT * FROM jobs WHERE owner = ? AND turn = ?", (owner, turn)
        ).fetchone()
        if prior is not None:
            return _chat_record(prior, root=root)

        if requested_channel:
            channel_id = requested_channel
        else:
            default_row = conn.execute("SELECT default_channel FROM settings WHERE id = 1").fetchone()
            channel_id = default_row["default_channel"] if default_row else ""
            _require(bool(channel_id), "未指定且未设置默认视频渠道")

        channel = _load_channel(conn, channel_id)
        _require(channel is not None, "视频渠道不存在")
        _require(bool(channel["enabled"]), "视频渠道已停用")

        now = time.time()
        job_id = uuid.uuid4().hex
        try:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, owner, turn, channel_id, snap_base, snap_model, snap_key_env,
                    prompt, seconds, size, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    job_id,
                    owner,
                    turn,
                    channel["id"],
                    channel["base"],
                    channel["model"],
                    channel["key_env"],
                    prompt,
                    seconds,
                    size,
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            prior = conn.execute(
                "SELECT * FROM jobs WHERE owner = ? AND turn = ?", (owner, turn)
            ).fetchone()
            if prior is not None:
                return _chat_record(prior)
            raise ValueError("创建视频工单失败") from None

        created = _load_job(conn, job_id)
        _require(created is not None, "创建视频工单失败")
        return _chat_record(created)


def _handle_chat_status(root: Path, owner: str, payload: dict[str, Any]) -> dict[str, Any]:
    job_id = _validate_hex_id(payload.get("job"), "工单不存在或无权查看")
    mode = ""
    token: str | None = None
    snap_base = ""
    snap_model = ""
    prompt = ""
    seconds = 5
    size = ""
    remote_id = ""
    lease_until = 0.0
    poll_until = 0.0

    with _db_tx(root, write=True) as conn:
        job = _load_job(conn, job_id)
        _require(job is not None and hmac.compare_digest(job["owner"], owner), "工单不存在或无权查看")
        status = job["status"]

        if status == "denied":
            raise ValueError("工单已拒绝或取消")
        if status == "completed":
            _require(bool(job["local_path"]), "回片路径异常")
            return _chat_record(job, root=root)
        if status in ("failed", "cancelled", "unknown"):
            return _chat_record(job)

        now = time.time()
        if status == "pending":
            _check_channel_matches(conn, job)
            return _chat_record(job)

        if status == "submitting":
            if job["lease_until"] > 0 and now >= job["lease_until"]:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'unknown', error = '提交状态未核实，已停止重发',
                        lease_until = 0, updated_at = ?
                    WHERE id = ? AND status = 'submitting'
                    """,
                    (now, job_id),
                )
                updated = _load_job(conn, job_id)
                _require(updated is not None, "工单不存在")
                return _chat_record(updated)
            return _chat_record(job)

        if status == "downloading":
            _check_channel_matches(conn, job)
            if job["lease_until"] > 0 and now < job["lease_until"]:
                return _chat_record(job)
            conn.execute(
                """
                UPDATE jobs
                SET status = 'in_progress', error = '上次下载中断，正在重新查询',
                    lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'downloading'
                """,
                (now, job_id),
            )
            job = _load_job(conn, job_id)
            _require(job is not None, "工单不存在")
            status = job["status"]

        _check_channel_matches(conn, job)

        if status == "approved":
            _require(job["submit_attempts"] == 0, "工单已尝试提交，不可重发")
            token = _read_credential(job["snap_key_env"])
            lease_until = now + SUBMIT_TIMEOUT + _LEASE_GRACE_SECONDS
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'submitting', submit_attempts = 1, error = '',
                    lease_until = ?, updated_at = ?
                WHERE id = ? AND status = 'approved' AND submit_attempts = 0
                """,
                (lease_until, now, job_id),
            )
            if cur.rowcount != 1:
                latest = _load_job(conn, job_id)
                _require(latest is not None, "工单不存在")
                return _chat_record(latest)
            mode = "submit"
            snap_base = job["snap_base"]
            snap_model = job["snap_model"]
            prompt = job["prompt"]
            seconds = int(job["seconds"])
            size = job["size"]
        elif status in ("queued", "in_progress"):
            _require(bool(job["remote_id"]), "缺少远端任务 ID，无法查询")
            if job["poll_until"] > now:
                return _chat_record(job)
            token = _read_credential(job["snap_key_env"])
            poll_until = now + POLL_TIMEOUT + _LEASE_GRACE_SECONDS
            cur = conn.execute(
                """
                UPDATE jobs
                SET poll_until = ?, updated_at = ?
                WHERE id = ? AND status IN ('queued', 'in_progress') AND poll_until <= ?
                """,
                (poll_until, now, job_id, now),
            )
            if cur.rowcount != 1:
                latest = _load_job(conn, job_id)
                _require(latest is not None, "工单不存在")
                return _chat_record(latest)
            mode = "poll"
            snap_base = job["snap_base"]
            remote_id = job["remote_id"]
        else:
            raise ValueError("工单状态无效")

    if mode == "submit":
        return _submit_and_record(
            root, job_id, snap_base, snap_model, prompt, seconds, size, token, lease_until
        )
    return _poll_and_record(root, job_id, remote_id, snap_base, token, poll_until)


def _submit_and_record(
    root: Path,
    job_id: str,
    snap_base: str,
    snap_model: str,
    prompt: str,
    seconds: int,
    size: str,
    token: str | None,
    lease_until: float,
) -> dict[str, Any]:
    parsed_result: tuple[str, str, int | None] | None = None
    wire_err: _WireError | None = None
    try:
        scheme, host, port, base_path, _ = _parse_base_url(snap_base)
        safe_model = _validate_model(snap_model)
        fields = [
            ("model", safe_model),
            ("prompt", prompt),
            ("seconds", str(seconds)),
        ]
        if size:
            fields.append(("size", size))
        boundary, body = _build_multipart(fields)
        data = _http_json(
            method="POST",
            scheme=scheme,
            host=host,
            port=port,
            target_path=f"{base_path}/videos",
            token=token,
            content_type=f"multipart/form-data; boundary={boundary}",
            body=body,
            ok_statuses=frozenset({200, 201, 202}),
            timeout=SUBMIT_TIMEOUT,
            job_id=job_id,
        )
        parsed_result = _parse_video_payload(data, expected_remote_id=None)
    except Exception as exc:
        wire_err = _map_transport_error(exc)

    should_download = False
    dl_remote_id = ""
    dl_token: str | None = None
    dl_lease = 0.0
    deferred_err: str | None = None
    result: dict[str, Any] | None = None
    now = time.time()
    with _db_tx(root, write=True) as conn:
        if wire_err is not None:
            if wire_err.code == "http_error" and wire_err.http_status in _DETERMINISTIC_SUBMIT_4XX:
                next_status = "failed"
                err_msg = f"接口拒绝请求（HTTP {wire_err.http_status}）"
            else:
                next_status = "unknown"
                err_msg = f"{wire_err.message}（结果不明，未重发）"
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, error = ?, lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'submitting' AND lease_until = ?
                """,
                (next_status, err_msg, now, job_id, lease_until),
            )
            row = _load_job(conn, job_id)
            _require(row is not None, "工单不存在")
            return _chat_record(row)

        assert parsed_result is not None
        remote_id, remote_status, progress = parsed_result
        if remote_status == "failed":
            conn.execute(
                """
                UPDATE jobs
                SET remote_id = ?, status = 'failed', error = '视频生成失败（上游返回错误）',
                    progress = ?, submitted_at = ?, lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'submitting' AND lease_until = ?
                """,
                (remote_id, progress, now, now, job_id, lease_until),
            )
        elif remote_status == "cancelled":
            conn.execute(
                """
                UPDATE jobs
                SET remote_id = ?, status = 'cancelled', error = '视频任务已取消',
                    progress = ?, submitted_at = ?, lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'submitting' AND lease_until = ?
                """,
                (remote_id, progress, now, now, job_id, lease_until),
            )
        elif remote_status == "completed":
            cur = conn.execute(
                """
                UPDATE jobs
                SET remote_id = ?, status = 'in_progress', error = '',
                    progress = COALESCE(?, progress), submitted_at = ?,
                    lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'submitting' AND lease_until = ?
                """,
                (remote_id, progress, now, now, job_id, lease_until),
            )
            job = _load_job(conn, job_id)
            _require(job is not None, "工单不存在")
            if cur.rowcount == 1:
                try:
                    _check_channel_matches(conn, job)
                    dl_token = _read_credential(job["snap_key_env"])
                except ValueError as exc:
                    deferred_err = str(exc)
                    conn.execute(
                        "UPDATE jobs SET error = ?, updated_at = ? WHERE id = ?",
                        (deferred_err, now, job_id),
                    )
                else:
                    dl_lease = now + DOWNLOAD_TIMEOUT + _LEASE_GRACE_SECONDS
                    dl_cur = conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'downloading', lease_until = ?, updated_at = ?
                        WHERE id = ? AND status = 'in_progress' AND local_path = ''
                        """,
                        (dl_lease, now, job_id),
                    )
                    should_download = dl_cur.rowcount == 1
                    dl_remote_id = remote_id
        else:
            conn.execute(
                """
                UPDATE jobs
                SET remote_id = ?, status = ?, error = '', progress = ?,
                    submitted_at = ?, lease_until = 0, updated_at = ?
                WHERE id = ? AND status = 'submitting' AND lease_until = ?
                """,
                (remote_id, remote_status, progress, now, now, job_id, lease_until),
            )
        row = _load_job(conn, job_id)
        _require(row is not None, "工单不存在")
        if not should_download and deferred_err is None:
            result = _chat_record(row, root=root)

    if deferred_err is not None:
        raise ValueError(deferred_err)
    if not should_download:
        assert result is not None
        return result
    return _perform_download(root, job_id, dl_remote_id, snap_base, dl_token, dl_lease)


def _poll_and_record(
    root: Path,
    job_id: str,
    remote_id: str,
    snap_base: str,
    token: str | None,
    poll_until: float,
) -> dict[str, Any]:
    parsed_result: tuple[str, str, int | None] | None = None
    wire_err: _WireError | None = None
    try:
        scheme, host, port, base_path, _ = _parse_base_url(snap_base)
        safe_remote = _validate_remote_id(remote_id)
        data = _http_json(
            method="GET",
            scheme=scheme,
            host=host,
            port=port,
            target_path=f"{base_path}/videos/{safe_remote}",
            token=token,
            content_type=None,
            body=None,
            ok_statuses=frozenset({200}),
            timeout=POLL_TIMEOUT,
        )
        parsed_result = _parse_video_payload(data, expected_remote_id=safe_remote)
    except Exception as exc:
        wire_err = _map_transport_error(exc)

    should_download = False
    dl_token: str | None = None
    dl_lease = 0.0
    deferred_err: str | None = None
    result: dict[str, Any] | None = None
    now = time.time()
    with _db_tx(root, write=True) as conn:
        if wire_err is not None:
            conn.execute(
                """
                UPDATE jobs
                SET error = ?, poll_until = 0, updated_at = ?
                WHERE id = ? AND poll_until = ? AND status IN ('queued', 'in_progress')
                """,
                (wire_err.message, now, job_id, poll_until),
            )
            row = _load_job(conn, job_id)
            _require(row is not None, "工单不存在")
            return _chat_record(row)

        assert parsed_result is not None
        _, remote_status, progress = parsed_result
        if remote_status == "failed":
            conn.execute(
                """
                UPDATE jobs
                SET status = 'failed', error = '视频生成失败（上游返回错误）',
                    progress = COALESCE(?, progress), poll_until = 0, updated_at = ?
                WHERE id = ? AND poll_until = ? AND status IN ('queued', 'in_progress')
                """,
                (progress, now, job_id, poll_until),
            )
        elif remote_status == "cancelled":
            conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled', error = '视频任务已取消',
                    progress = COALESCE(?, progress), poll_until = 0, updated_at = ?
                WHERE id = ? AND poll_until = ? AND status IN ('queued', 'in_progress')
                """,
                (progress, now, job_id, poll_until),
            )
        elif remote_status == "completed":
            conn.execute(
                """
                UPDATE jobs
                SET poll_until = 0, error = '', progress = COALESCE(?, progress), updated_at = ?
                WHERE id = ? AND poll_until = ? AND status IN ('queued', 'in_progress')
                """,
                (progress, now, job_id, poll_until),
            )
            job = _load_job(conn, job_id)
            _require(job is not None, "工单不存在")
            if job["status"] in ("queued", "in_progress") and not job["local_path"]:
                try:
                    _check_channel_matches(conn, job)
                    dl_token = _read_credential(job["snap_key_env"])
                except ValueError as exc:
                    deferred_err = str(exc)
                    conn.execute(
                        "UPDATE jobs SET error = ?, updated_at = ? WHERE id = ?",
                        (deferred_err, now, job_id),
                    )
                else:
                    dl_lease = now + DOWNLOAD_TIMEOUT + _LEASE_GRACE_SECONDS
                    cur = conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'downloading', lease_until = ?, updated_at = ?
                        WHERE id = ? AND status IN ('queued', 'in_progress') AND local_path = ''
                        """,
                        (dl_lease, now, job_id),
                    )
                    should_download = cur.rowcount == 1
        else:
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, error = '', progress = COALESCE(?, progress),
                    poll_until = 0, updated_at = ?
                WHERE id = ? AND poll_until = ? AND status IN ('queued', 'in_progress')
                """,
                (remote_status, progress, now, job_id, poll_until),
            )
        row = _load_job(conn, job_id)
        _require(row is not None, "工单不存在")
        if not should_download and deferred_err is None:
            result = _chat_record(row, root=root)

    if deferred_err is not None:
        raise ValueError(deferred_err)
    if not should_download:
        assert result is not None
        return result
    return _perform_download(root, job_id, remote_id, snap_base, dl_token, dl_lease)


def chat(home: Path, owner: str, turn: str, a: dict[str, Any]) -> dict[str, Any]:
    """Handle authenticated chat video creation and status/submit/download."""
    safe_owner = _validate_owner(owner)
    safe_turn = _validate_turn(turn)
    _require(isinstance(a, dict), "参数必须是字典")
    action = a.get("action")
    _require(type(action) is str and action in _CHAT_ACTIONS, "不支持的视频动作")
    payload = _check_keys(a, _CHAT_ACTIONS[action], f"chat.{action}")

    if action == "video":
        root, _ = _ensure_home(home, create=True)
        return _handle_chat_create(root, safe_owner, safe_turn, payload)

    root, exists = _ensure_home(home, create=False)
    if not exists or not (root / DB_NAME).exists():
        if exists:
            _check_db_sidecars(root)
        _validate_hex_id(payload.get("job"), "工单不存在或无权查看")
        raise ValueError("工单不存在或无权查看")
    return _handle_chat_status(root, safe_owner, payload)
