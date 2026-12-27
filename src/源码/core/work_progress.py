"""Local isolated progress reader for Codex and Antigravity CLI runs."""

from __future__ import annotations

import contextlib
import errno
import json
import math
import os
import re
import sqlite3
import stat
import time
from pathlib import Path

_KINDS = frozenset({"codex", "agy"})
_CODEX_ITEM_TYPES = frozenset(
    {
        "command_execution",
        "agent_message",
        "file_change",
        "mcp_tool_call",
        "web_search",
    }
)
_BAD_RESULT_STATUSES = frozenset(
    {
        "failed",
        "error",
        "cancelled",
        "canceled",
        "declined",
        "in_progress",
        "incomplete",
        "timeout",
    }
)
_AGY_CONV_RE = re.compile(
    r"Print mode: conversation="
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r", sending message"
)
_AGY_STEPS_SQL = (
    "SELECT COUNT(DISTINCT idx) FROM steps "
    "WHERE status = 3 AND step_type IN (15, 132) AND error_details IS NULL"
)
_MAX_PENDING_BYTES = 8 * 1024 * 1024
_SQLITE_TIMEOUT_SEC = 0.2
_POSIX_SAFE = os.name != "nt" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")


def _birthtime(st: os.stat_result) -> float | None:
    bt = getattr(st, "st_birthtime", None)
    if type(bt) not in (int, float) or not math.isfinite(bt) or bt <= 0:
        return None
    return float(bt)


def _is_trusted_stat(
    st: os.stat_result,
    started_at: float,
    *,
    require_birthtime: bool,
    check_time: bool = True,
) -> bool:
    if not stat.S_ISREG(st.st_mode):
        return False
    if os.name == "nt":
        if st.st_nlink not in (0, 1):
            return False
    else:
        if st.st_nlink != 1:
            return False
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        return False
    if check_time:
        bt = _birthtime(st)
        if require_birthtime and bt is None:
            return False
        if bt is not None and bt < started_at:
            return False
        if not math.isfinite(st.st_mtime) or st.st_mtime < started_at:
            return False
    return True


def _file_id(st: os.stat_result) -> tuple[int, int]:
    return (st.st_dev, st.st_ino)


def _has_error(obj: dict) -> bool:
    if obj.get("is_error") is True or obj.get("isError") is True:
        return True
    if obj.get("ok") is False or obj.get("success") is False:
        return True
    for key in ("error", "error_details"):
        if key in obj and obj[key] not in (None, False, ""):
            return True
    return False


def _bad_exit_code(obj: dict) -> bool:
    for key in ("exit_code", "exitCode"):
        if key in obj:
            val = obj[key]
            if type(val) is not int or val != 0:
                return True
    return False


def _valid_codex_item_id(event: dict, item: dict) -> str | None:
    if item.get("type") not in _CODEX_ITEM_TYPES:
        return None
    item_id = item.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    if "status" in event and event["status"] is not None and event["status"] != "completed":
        return None
    if "status" in item and item["status"] != "completed":
        return None
    if _has_error(event) or _has_error(item):
        return None
    if _bad_exit_code(event) or _bad_exit_code(item):
        return None
    result = item.get("result")
    if isinstance(result, dict):
        if _has_error(result) or _bad_exit_code(result):
            return None
        res_status = result.get("status")
        if isinstance(res_status, str) and res_status.lower() in _BAD_RESULT_STATUSES:
            return None
    return item_id


def _open_dir_chain(base: Path, parts: tuple[str, ...]) -> int | None:
    """Open base/parts... with O_NOFOLLOW on every part under base (POSIX)."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY
    cur_fd = os.open(str(base), dir_flags)
    try:
        step_flags = dir_flags | os.O_NOFOLLOW
        for part in parts:
            next_fd = os.open(part, step_flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd
    except OSError:
        os.close(cur_fd)
        raise


def _check_sidecars(conv_dir: Path, conv_fd: int | None, db_name: str) -> bool:
    for suffix in ("-wal", "-shm", "-journal"):
        name = db_name + suffix
        try:
            if conv_fd is not None:
                st = os.stat(name, dir_fd=conv_fd, follow_symlinks=False)
            else:
                path = conv_dir / name
                if os.path.islink(path):
                    return False
                st = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if not _is_trusted_stat(st, 0.0, require_birthtime=False, check_time=False):
            return False
    return True


class Progress:
    """Isolated per-run progress reader for codex and agy CLI invocations."""

    def __init__(self, kind: str, folder: str | os.PathLike[str]) -> None:
        if kind not in _KINDS:
            raise ValueError(f"unsupported kind: {kind!r}")
        self.kind = kind
        self.folder = Path(folder)
        self._started_at = time.time()
        self.events = self.folder / ("events.jsonl" if kind == "codex" else "agy.log")
        self.answer = self.folder / "answer.txt"

        self._offset = 0
        self._pending = b""
        self._events_id: tuple[int, int] | None = None
        self._untrusted = False

        self._thread_id: str | None = None
        self._active_thread: str | None = None
        self._seen_ids: set[str] = set()

        self._conv_id: str | None = None
        self._db_id: tuple[int, int] | None = None

    def configure(self, cmd) -> list[str]:
        out = list(cmd)
        if not out or not isinstance(out[0], (str, os.PathLike)) or not str(out[0]):
            raise ValueError("invalid command")
        if self.kind == "codex":
            if len(out) < 2 or out[1] != "exec":
                raise ValueError("codex command must start with [path, 'exec', ...]")
            return [out[0], "exec", "--json", "-o", str(self.answer), *out[2:]]
        return [out[0], "--log-file", str(self.events), *out[1:]]

    def count(self) -> int | None:
        try:
            if self._untrusted:
                return None
            if self.kind == "codex":
                return self._count_codex()
            return self._count_agy()
        except Exception:
            return None

    def _open_events_fd(self) -> tuple[int, os.stat_result] | None:
        if _POSIX_SAFE:
            dir_fd = os.open(
                str(self.folder),
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            )
            try:
                fd = os.open(
                    self.events.name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=dir_fd,
                )
            finally:
                os.close(dir_fd)
            try:
                st = os.fstat(fd)
                st_path = os.stat(self.events, follow_symlinks=False)
                if _file_id(st) != _file_id(st_path):
                    os.close(fd)
                    return None
                if not _is_trusted_stat(st, self._started_at, require_birthtime=False):
                    os.close(fd)
                    return None
                if not _is_trusted_stat(st_path, self._started_at, require_birthtime=False):
                    os.close(fd)
                    return None
                return fd, st
            except Exception:
                os.close(fd)
                raise
        if os.path.islink(self.folder) or os.path.islink(self.events):
            return None
        fd = os.open(str(self.events), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            st = os.fstat(fd)
            if not _is_trusted_stat(st, self._started_at, require_birthtime=False):
                os.close(fd)
                return None
            return fd, st
        except Exception:
            os.close(fd)
            raise

    def _read_events_lines(self) -> list[bytes] | None:
        try:
            opened = self._open_events_fd()
        except FileNotFoundError:
            if self._events_id is not None:
                self._untrusted = True
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                self._untrusted = True
            return None
        if opened is None:
            return None
        fd, st = opened
        try:
            fid = _file_id(st)
            if self._events_id is None:
                self._events_id = fid
            elif self._events_id != fid:
                self._untrusted = True
                return None
            if st.st_size < self._offset:
                self._untrusted = True
                return None
            os.lseek(fd, self._offset, os.SEEK_SET)
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            os.close(fd)

        data = b"".join(chunks)
        self._offset += len(data)
        buf = self._pending + data
        if b"\n" in buf:
            head, self._pending = buf.rsplit(b"\n", 1)
            lines = head.split(b"\n")
        else:
            self._pending = buf
            lines = []
        if len(self._pending) > _MAX_PENDING_BYTES:
            self._untrusted = True
            return None
        return lines

    def _count_codex(self) -> int | None:
        lines = self._read_events_lines()
        if lines is None:
            return None
        for raw in lines:
            raw = raw.rstrip(b"\r").strip()
            if not raw:
                continue
            try:
                event = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(event, dict):
                continue
            self._consume_codex_event(event)
        if self._thread_id is None:
            return None
        return len(self._seen_ids)

    def _consume_codex_event(self, event: dict) -> None:
        ev_type = event.get("type")
        if ev_type == "thread.started":
            tid = event.get("thread_id")
            if isinstance(tid, str) and tid.strip():
                if self._thread_id is None:
                    self._thread_id = tid
                self._active_thread = tid
            return
        if ev_type != "item.completed" or self._thread_id is None:
            return
        item = event.get("item")
        if not isinstance(item, dict):
            return
        ev_tid = event.get("thread_id")
        item_tid = item.get("thread_id")
        if ev_tid is not None and ev_tid != self._thread_id:
            return
        if item_tid is not None and item_tid != self._thread_id:
            return
        if ev_tid is None and item_tid is None and self._active_thread != self._thread_id:
            return
        item_id = _valid_codex_item_id(event, item)
        if item_id is not None:
            self._seen_ids.add(item_id)

    def _scan_agy_text(self, text: str) -> bool:
        for match in _AGY_CONV_RE.finditer(text):
            cid = match.group(1)
            if self._conv_id is None:
                self._conv_id = cid
            elif self._conv_id != cid:
                self._untrusted = True
                return False
        return True

    def _count_agy(self) -> int | None:
        lines = self._read_events_lines()
        if lines is None:
            return None
        for raw in lines:
            if not self._scan_agy_text(raw.decode("utf-8", "replace")):
                return None
        if self._pending:
            if not self._scan_agy_text(self._pending.decode("utf-8", "replace")):
                return None
        if self._conv_id is None:
            return None
        return self._query_agy_db(self._conv_id)

    def _query_agy_db(self, conv_id: str) -> int | None:
        home = Path.home()
        parts = (".gemini", "antigravity-cli", "conversations")
        conv_dir = home.joinpath(*parts)
        db_name = f"{conv_id}.db"
        db_path = conv_dir / db_name

        db_fd: int | None = None
        conv_fd: int | None = None
        try:
            if _POSIX_SAFE:
                conv_fd = _open_dir_chain(home, parts)
                if not _check_sidecars(conv_dir, conv_fd, db_name):
                    return None
                db_fd = os.open(
                    db_name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=conv_fd,
                )
                st_fd = os.fstat(db_fd)
            else:
                cur = home
                for part in parts:
                    cur = cur / part
                    if os.path.islink(cur):
                        return None
                if os.path.islink(db_path):
                    return None
                if not _check_sidecars(conv_dir, None, db_name):
                    return None
                db_fd = os.open(str(db_path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
                st_fd = os.fstat(db_fd)

            st_path = os.stat(db_path, follow_symlinks=False)
            fid = _file_id(st_fd)
            if fid != _file_id(st_path):
                return None
            if not _is_trusted_stat(st_fd, self._started_at, require_birthtime=True):
                return None
            if not _is_trusted_stat(st_path, self._started_at, require_birthtime=True):
                return None
            if self._db_id is None:
                self._db_id = fid
            elif self._db_id != fid:
                self._untrusted = True
                return None

            uri = Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
            with contextlib.closing(
                sqlite3.connect(uri, uri=True, timeout=_SQLITE_TIMEOUT_SEC)
            ) as conn:
                row = conn.execute(_AGY_STEPS_SQL).fetchone()

            # Re-verify path still points to the same verified file (TOCTOU guard).
            st_after = os.stat(db_path, follow_symlinks=False)
            if _file_id(st_after) != fid:
                self._untrusted = True
                return None
            if row is None or type(row[0]) is not int or row[0] < 0:
                return None
            return row[0]
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                self._untrusted = True
            return None
        except sqlite3.Error:
            return None
        finally:
            if db_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(db_fd)
            if conv_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(conv_fd)
