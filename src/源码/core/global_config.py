"""File-layer Codex user config registration for Beaver Workshop."""

from dataclasses import dataclass
import errno
import json
import math
import os
from pathlib import Path
import stat
import tomllib
import uuid

NAME = "beaver_workshop"
BEGIN = "# >>> Beaver Workshop (global)"
END = "# <<< Beaver Workshop (global)"

_BEGIN_BYTES = BEGIN.encode("utf-8")
_END_BYTES = END.encode("utf-8")
_REQUIRED_KEYS = frozenset({"command", "args", "tool_timeout_sec"})
_OPTIONAL_KEYS = frozenset({"startup_timeout_sec", "tools"})
ROUTINE_TOOLS = ("team_work", "team_assess")
_ALLOWED_KEYS = _REQUIRED_KEYS | _OPTIONAL_KEYS
_FIELD_ORDER = ("command", "args", "tool_timeout_sec", "startup_timeout_sec")
_MAX_TOML_INT = (1 << 63) - 1


@dataclass(frozen=True)
class _Snapshot:
    exists: bool
    raw: bytes
    st_dev: int | None = None
    st_ino: int | None = None
    st_mode: int | None = None
    st_nlink: int | None = None


def _coerce_path(path: Path) -> Path:
    if not isinstance(path, (Path, str)):
        raise ValueError("配置路径无效。")
    raw = str(path)
    if not raw or "\x00" in raw:
        raise ValueError("配置路径无效。")
    return Path(path)


def _check_parent(parent: Path) -> None:
    cur = parent
    while True:
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            if cur.parent == cur:
                raise ValueError("配置父目录无效。") from None
            cur = cur.parent
            continue
        except NotADirectoryError:
            raise ValueError("配置父路径不是目录，已拒绝修改并保留原件。") from None
        except ValueError:
            raise ValueError("配置路径无效。") from None
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("配置父目录是符号链接，已拒绝修改并保留原件。")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("配置父路径不是目录，已拒绝修改并保留原件。")
        return


def _inspect_and_read(path: Path) -> _Snapshot:
    _check_parent(path.parent)
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return _Snapshot(exists=False, raw=b"")
    except NotADirectoryError:
        raise ValueError("配置父路径不是目录，已拒绝修改并保留原件。") from None
    except ValueError:
        raise ValueError("配置路径无效。") from None

    if stat.S_ISLNK(lst.st_mode):
        raise ValueError("配置文件是符号链接，已拒绝修改并保留原件。")
    if not stat.S_ISREG(lst.st_mode):
        raise ValueError("配置路径不是普通文件，已拒绝修改并保留原件。")
    if lst.st_nlink != 1:
        raise ValueError("配置文件存在硬链接，已拒绝修改并保留原件。")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("配置文件是符号链接，已拒绝修改并保留原件。") from None
        if exc.errno == errno.ENOENT:
            raise ValueError("配置文件刚刚发生变化，已取消操作。") from None
        if exc.errno in (errno.EISDIR, errno.ENOTDIR):
            raise ValueError("配置路径不是普通文件，已拒绝修改并保留原件。") from None
        raise

    with os.fdopen(fd, "rb") as fh:
        fst = os.fstat(fh.fileno())
        if not stat.S_ISREG(fst.st_mode):
            raise ValueError("配置路径不是普通文件，已拒绝修改并保留原件。")
        if fst.st_nlink != 1:
            raise ValueError("配置文件存在硬链接，已拒绝修改并保留原件。")
        if (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            raise ValueError("配置文件刚刚发生变化，已取消操作。")
        raw = fh.read()

    return _Snapshot(
        exists=True,
        raw=raw,
        st_dev=fst.st_dev,
        st_ino=fst.st_ino,
        st_mode=fst.st_mode,
        st_nlink=fst.st_nlink,
    )


def _verify_unchanged(path: Path, expected: _Snapshot) -> None:
    current = _inspect_and_read(path)
    if current.exists != expected.exists:
        raise ValueError("配置文件刚刚发生变化，已取消修改并保留原件。")
    if expected.exists:
        same_meta = (
            current.st_dev,
            current.st_ino,
            current.st_mode,
            current.st_nlink,
        ) == (
            expected.st_dev,
            expected.st_ino,
            expected.st_mode,
            expected.st_nlink,
        )
        if not same_meta or current.raw != expected.raw:
            raise ValueError("配置文件刚刚发生变化，已取消修改并保留原件。")


def _parse_toml(raw: bytes) -> dict:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("配置文件不是有效的 UTF-8 编码，已保留原件。") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ValueError("配置文件 TOML 格式有误，已保留原件。") from None


def _toml_equal(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _toml_equal(left[k], right[k]) for k in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _toml_equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, float):
        return (math.isnan(left) and math.isnan(right)) or left == right
    return left == right


def _validate_utf8_str(value: object, field: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ValueError(f"工具配置字段 {field} 必须是字符串。")
    if not allow_empty and not value.strip():
        raise ValueError(f"工具配置字段 {field} 不能为空。")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"工具配置字段 {field} 包含无效字符。") from None
    return value


def _validate_timeout(value: object, field: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
        or value > _MAX_TOML_INT
    ):
        raise ValueError(f"工具配置字段 {field} 必须是正整数。")
    return value


def _validate_entry(entry: object) -> dict:
    if not isinstance(entry, dict):
        raise ValueError("工具配置 entry 必须是字典。")
    keys = set(entry.keys())
    if _REQUIRED_KEYS - keys:
        raise ValueError("工具配置缺少必填字段。")
    if keys - _ALLOWED_KEYS:
        raise ValueError("工具配置包含不支持的字段。")

    command = _validate_utf8_str(entry["command"], "command", allow_empty=False)
    raw_args = entry["args"]
    if not isinstance(raw_args, list):
        raise ValueError("工具配置字段 args 必须是字符串列表。")
    args = [_validate_utf8_str(item, "args") for item in raw_args]
    tool_timeout_sec = _validate_timeout(entry["tool_timeout_sec"], "tool_timeout_sec")

    normalized: dict = {
        "command": command,
        "args": args,
        "tool_timeout_sec": tool_timeout_sec,
    }
    if "startup_timeout_sec" in entry:
        normalized["startup_timeout_sec"] = _validate_timeout(
            entry["startup_timeout_sec"], "startup_timeout_sec"
        )
    if "tools" in entry:
        # No wildcard, server-wide default, or arbitrary tool grant.
        allowed = routine_tools()
        if _toml_equal(entry["tools"], plan_tools()):
            allowed = plan_tools()
        elif not _toml_equal(entry["tools"], allowed):
            raise ValueError("仅支持日常文字执行和登记验收两项授权。")
        normalized["tools"] = allowed
    return normalized


def plan_tools():
    return {name: {"approval_mode": "approve"} for name in ("team_steps",)}


def routine_tools() -> dict:
    return {name: {"approval_mode": "approve"} for name in ROUTINE_TOOLS}


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _format_value(value: str | list[str] | int) -> str:
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_str(item) for item in value) + "]"
    return str(value)


def _format_block(entry: dict, *, leading_newline: bool) -> str:
    lines = [BEGIN, f"[mcp_servers.{NAME}]"]
    for key in _FIELD_ORDER:
        if key in entry:
            lines.append(f"{key} = {_format_value(entry[key])}")
    if "tools" in entry:
        for name in entry["tools"]:
            lines.append(f'tools.{name}.approval_mode = "approve"')
    lines.append(END)
    prefix = "\n" if leading_newline else ""
    return prefix + "\n".join(lines) + "\n"


def _validate_record(record: object) -> tuple[str, bytes, bool, dict]:
    if not isinstance(record, dict):
        raise ValueError("配置记录无效，已拒绝修改并保留原件。")
    if "name" in record and record["name"] != NAME:
        raise ValueError("配置记录中的工具名不匹配，已拒绝修改并保留原件。")
    block = record.get("block")
    had_file = record.get("hadFile")
    if not isinstance(block, str) or not isinstance(had_file, bool):
        raise ValueError("配置记录缺少有效字段，已拒绝修改并保留原件。")
    entry = _validate_entry(record.get("entry"))

    core = block[1:] if block.startswith("\n") else block
    if (
        not core.startswith(BEGIN + "\n")
        or not core.endswith("\n" + END + "\n")
        or core.count(BEGIN) != 1
        or core.count(END) != 1
    ):
        raise ValueError("配置记录中的标记块格式无效，已拒绝修改并保留原件。")
    try:
        core_bytes = core.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("配置记录中的标记块包含无效字符，已拒绝修改并保留原件。") from None

    parsed_core = _parse_toml(core_bytes)
    if not _toml_equal(parsed_core, {"mcp_servers": {NAME: entry}}):
        raise ValueError("配置记录中的标记块与条目不一致，已拒绝修改并保留原件。")
    return block, core_bytes, had_file, entry


def _find_block_index(raw: bytes, core_bytes: bytes) -> int | None:
    if (
        raw.count(_BEGIN_BYTES) != 1
        or raw.count(_END_BYTES) != 1
        or raw.count(core_bytes) != 1
    ):
        return None
    idx = raw.index(core_bytes)
    if idx > 0 and raw[idx - 1 : idx] != b"\n":
        return None
    return idx


def _fsync_dir(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write(path: Path, expected: _Snapshot, new_bytes: bytes) -> None:
    parent = path.parent
    _check_parent(parent)
    if not parent.exists():
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent_st = os.lstat(parent)
    if stat.S_ISLNK(parent_st.st_mode) or not stat.S_ISDIR(parent_st.st_mode):
        raise ValueError("配置父目录状态异常，已拒绝修改并保留原件。")

    target_mode = (
        stat.S_IMODE(expected.st_mode)
        if expected.exists and expected.st_mode is not None
        else 0o600
    )
    temp = parent / f".beaver-global-{uuid.uuid4().hex}.tmp"
    open_flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(temp, open_flags, 0o600)
    try:
        fh = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        temp.unlink(missing_ok=True)
        raise

    try:
        with fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(new_bytes)
            fh.flush()
            os.fchmod(fh.fileno(), target_mode)
            os.fsync(fh.fileno())
        _verify_unchanged(path, expected)
        os.replace(temp, path)
        _fsync_dir(parent)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def install(path: Path, entry: dict) -> dict:
    target = _coerce_path(path)
    normalized = _validate_entry(entry)
    snap = _inspect_and_read(target)
    before = _parse_toml(snap.raw)

    if _BEGIN_BYTES in snap.raw or _END_BYTES in snap.raw:
        raise ValueError("配置文件已存在河狸工坊标记，已拒绝覆盖并保留原件。")
    if "mcp_servers" in before:
        servers = before["mcp_servers"]
        if not isinstance(servers, dict):
            raise ValueError("配置文件中的 mcp_servers 格式冲突，已拒绝覆盖并保留原件。")
        if NAME in servers:
            raise ValueError(
                f"配置文件已存在同名工具 {NAME}，已拒绝覆盖并保留原件。"
            )

    block = _format_block(normalized, leading_newline=bool(snap.raw))
    new_bytes = snap.raw + block.encode("utf-8")

    try:
        after = _parse_toml(new_bytes)
    except ValueError:
        raise ValueError("新增配置块与现有配置结构冲突，已取消写入并保留原件。") from None

    after_servers = after.get("mcp_servers")
    if not isinstance(after_servers, dict) or NAME not in after_servers:
        raise ValueError("写入前核对失败：未解析到新登记的工具条目，已取消写入。")
    if not _toml_equal(after_servers[NAME], normalized):
        raise ValueError("写入前核对失败：工具参数解析不一致，已取消写入。")

    stripped = dict(after)
    stripped_servers = dict(after_servers)
    del stripped_servers[NAME]
    if not stripped_servers and "mcp_servers" not in before:
        del stripped["mcp_servers"]
    else:
        stripped["mcp_servers"] = stripped_servers
    if not _toml_equal(stripped, before):
        raise ValueError("写入前核对失败：配置其他内容会发生变化，已取消写入。")

    _atomic_write(target, snap, new_bytes)
    return {
        "name": NAME,
        "block": block,
        "hadFile": snap.exists,
        "entry": {
            key: list(val) if isinstance(val, list) else val
            for key, val in normalized.items()
        },
    }


def remove(path: Path, record: dict) -> None:
    target = _coerce_path(path)
    block, core_bytes, had_file, expected_entry = _validate_record(record)
    snap = _inspect_and_read(target)
    if not snap.exists:
        return

    before = _parse_toml(snap.raw)
    has_begin = _BEGIN_BYTES in snap.raw
    has_end = _END_BYTES in snap.raw
    servers = before.get("mcp_servers")
    has_entry = isinstance(servers, dict) and NAME in servers

    if not has_begin and not has_end and not has_entry:
        return

    idx = _find_block_index(snap.raw, core_bytes)
    if idx is None or not has_entry or not _toml_equal(servers[NAME], expected_entry):
        raise ValueError("配置文件中的河狸工坊标记或同名条目已被修改，已拒绝覆盖并保留原件。")

    start = idx
    end = idx + len(core_bytes)
    if block.startswith("\n") and start > 0 and snap.raw[start - 1 : start] == b"\n":
        prev_is_cr = start >= 2 and snap.raw[start - 2 : start - 1] == b"\r"
        if not prev_is_cr:
            before_without_sep = snap.raw[: start - 1]
            after_tail = snap.raw[end:]
            need_newline = (
                bool(before_without_sep)
                and bool(after_tail)
                and not before_without_sep.endswith(b"\n")
                and not after_tail.startswith((b"\n", b"\r\n"))
            )
            if not need_newline:
                start -= 1
    new_bytes = snap.raw[:start] + snap.raw[end:]

    try:
        after = _parse_toml(new_bytes)
    except ValueError:
        raise ValueError("移除配置块后文件格式异常，已拒绝覆盖并保留原件。") from None

    after_servers = after.get("mcp_servers")
    if isinstance(after_servers, dict) and NAME in after_servers:
        raise ValueError("移除后仍存在同名工具条目，已拒绝覆盖并保留原件。")

    expected_without_entry = dict(before)
    remaining_servers = dict(servers)
    del remaining_servers[NAME]
    if remaining_servers:
        expected_without_entry["mcp_servers"] = remaining_servers
        valid_after = _toml_equal(after, expected_without_entry)
    else:
        expected_with_empty = dict(expected_without_entry)
        expected_with_empty["mcp_servers"] = {}
        del expected_without_entry["mcp_servers"]
        valid_after = _toml_equal(after, expected_without_entry) or _toml_equal(
            after, expected_with_empty
        )
    if not valid_after:
        raise ValueError("移除后配置其他内容会发生变化，已拒绝覆盖并保留原件。")

    if not new_bytes and not had_file:
        _verify_unchanged(target, snap)
        target.unlink()
        _fsync_dir(target.parent)
        return

    _atomic_write(target, snap, new_bytes)


def matches(path: Path, record: dict) -> bool:
    try:
        target = _coerce_path(path)
        _block, core_bytes, _had_file, expected_entry = _validate_record(record)
        snap = _inspect_and_read(target)
        if not snap.exists:
            return False
        if _find_block_index(snap.raw, core_bytes) is None:
            return False
        parsed = _parse_toml(snap.raw)
        servers = parsed.get("mcp_servers")
        if not isinstance(servers, dict) or NAME not in servers:
            return False
        return _toml_equal(servers[NAME], expected_entry)
    except (ValueError, OSError, TypeError, KeyError):
        return False
