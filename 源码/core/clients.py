"""Local tools. Discovery never launches an executable."""

from pathlib import Path
import contextlib, errno
import ctypes, hashlib, hmac, json, os, re, secrets, shlex, shutil, signal, socket, stat, subprocess, sys, tempfile, time

TOOLS = {
    "codex": ("Codex", "https://openai.com/codex/"),
    "agy": ("反重力", "https://antigravity.google/"),
    "claude": ("Claude Code", "https://claude.com/claude-code"),
    "codebuddy": ("CodeBuddy", "https://www.codebuddy.cn/"),
}
WIN = os.name == "nt"

WORK_NORMAL = 1800
WORK_HEAVY = 3600
WORK_EXTENSION = 900
WORK_MAX_EXTENSIONS = 2
WORK_WINDOW = 300
WRITEBACK_GRACE = 60
# Covers two extensions, an approval sheet and transport / result overhead.
CHAT_WAIT = WORK_HEAVY + WORK_EXTENSION * WORK_MAX_EXTENSIONS + 600


def paths():
    home = Path.home()
    if sys.platform == "darwin":
        # The panel isolates HOME. Search actual installation paths without
        # redirecting config, credentials, or the workspace to the user home.
        raw = os.environ.get("BEAVER_CLIENT_HOME", "")
        if raw and Path(raw).is_absolute() and ".." not in Path(raw).parts:
            home = Path(raw)
        return [
            home / ".local/bin", home / "bin", home / ".antigravity/antigravity/bin",
            Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
            home / ".claude/local", home / ".npm-global/bin", home / ".nvm/current/bin",
            home / ".volta/bin", home / ".opencode/bin",
            *(base / rel for base in (home / "Applications", Path("/Applications"))
              for rel in ("ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS",
                          "ChatGPT.app/Contents/Resources/codex-cli/bin",
                          "Codex.app/Contents/Resources")),
        ]
    return [
        home / ".local/bin",
        home / "bin",
        home / ".antigravity/antigravity/bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin"),
        Path("/Applications/Codex.app/Contents/Resources"),
        home / "AppData/Roaming/npm",
        home / "AppData/Local/Microsoft/WindowsApps",
        home / "AppData/Local/Programs/Antigravity/bin",
        home / "AppData/Local/Programs/Claude",
        home / ".opencode/bin",
        home / ".volta/bin",
        home / "scoop/shims",
    ]


_UNSAFE_FOLDERS = {"desktop", "documents", "downloads"}


def _is_unsafe_cwd(path):
    try:
        resolved = Path(path).resolve()
    except OSError:
        return True
    return bool({p.lower() for p in resolved.parts} & _UNSAFE_FOLDERS)


def _is_dir(path):
    try:
        return Path(path).is_dir()
    except OSError:
        return False


@contextlib.contextmanager
def safe_cwd():
    base = None
    candidates = [tempfile.gettempdir()]
    if WIN:
        for key in ("LOCALAPPDATA", "SystemRoot"):
            val = os.getenv(key)
            if val:
                candidates.append(
                    str(Path(val) / "Temp") if key == "SystemRoot" else val
                )
    else:
        candidates.extend(["/private/tmp", "/tmp", "/var/tmp"])
    for raw in candidates:
        if raw and Path(raw).is_absolute() and _is_dir(raw) and not _is_unsafe_cwd(raw):
            base = str(Path(raw))
            break
    with tempfile.TemporaryDirectory(prefix="probe-", dir=base) as td:
        yield td


class PermissionDeniedError(PermissionError):
    def __init__(self, reason="", code=errno.EACCES):
        text = reason or "底层权限被系统拒绝，已暂停后台刷新；授权后可手动重试"
        super().__init__(code, text)
        self.reason = text


def is_permission_denied(exc):
    if isinstance(exc, PermissionDeniedError):
        return True
    if isinstance(
        exc,
        (
            TimeoutError,
            subprocess.TimeoutExpired,
            ConnectionError,
            FileNotFoundError,
            FileExistsError,
            IsADirectoryError,
            NotADirectoryError,
            ProcessLookupError,
        ),
    ):
        return False
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        return (
            exc.errno in (errno.EPERM, errno.EACCES)
            or getattr(exc, "winerror", None) == 5
        )
    return False


def permission_reason(exc):
    if isinstance(exc, PermissionDeniedError) and exc.reason:
        return exc.reason
    code = getattr(exc, "errno", None)
    if code == errno.EPERM:
        return "底层权限被系统拒绝（EPERM），已暂停后台刷新；授权后可手动重试"
    if code == errno.EACCES:
        return "底层权限被系统拒绝（EACCES），已暂停后台刷新；授权后可手动重试"
    if getattr(exc, "winerror", None) == 5:
        return "底层权限被系统拒绝（拒绝访问），已暂停后台刷新；授权后可手动重试"
    return "底层权限被系统拒绝，已暂停后台刷新；授权后可手动重试"


_API_AUTH_NOISE_RE = re.compile(
    r"(?:http|status(?:_code|Code)?|error|code)[\"' \t:=#/-]*(?:401|403)\b|"
    r"\b(?:401|403)\s*[:/-]|\b(?:401\s+unauthorized|403\s+forbidden|forbidden|unauthorized|unauthenticated)\b|"
    r"permission_denied|invalid[ _-]?api[ _-]?key|not\s+logged\s+in|login\s+required",
    re.IGNORECASE,
)


def detect_output_permission_denial(returncode, stdout="", stderr=""):
    out = (
        stdout.decode("utf-8", "replace")
        if isinstance(stdout, (bytes, bytearray))
        else (stdout or "")
    )
    err = (
        stderr.decode("utf-8", "replace")
        if isinstance(stderr, (bytes, bytearray))
        else (stderr or "")
    )
    text = f"{err[:8192]}\n{out[:8192]}".strip()
    if not text:
        return ""
    if re.search(
        r"\bEPERM\b|NSPOSIXErrorDomain\s+Code=1\b|operation\s+not\s+permitted|不允许的操作",
        text,
        re.I,
    ):
        return "子进程权限被系统拒绝（EPERM），已暂停后台刷新；授权后可手动重试"
    if re.search(r"\bEACCES\b|NSPOSIXErrorDomain\s+Code=13\b", text, re.I):
        return "子进程权限被系统拒绝（EACCES），已暂停后台刷新；授权后可手动重试"
    if re.search(
        r"NSCocoaErrorDomain.*?(?:257|513)\b|don['’]t\s+have\s+permission\s+to\s+view\s+it|Sandbox:\s+[^\n]*\bdeny\(",
        text,
        re.I,
    ):
        return "子进程访问受保护位置被系统拒绝，已暂停后台刷新；授权后可手动重试"
    if re.search(
        r"\berrSecInteractionNotAllowed\b|User\s+interaction\s+is\s+not\s+allowed",
        text,
        re.I,
    ):
        return "钥匙串后台访问被拒绝，已暂停后台刷新；解锁或授权后可手动重试"
    if not _API_AUTH_NOISE_RE.search(text):
        if re.search(
            r"\bWinError\s+5\b|\bERROR_ACCESS_DENIED\b|access\s+is\s+denied|拒绝访问",
            text,
            re.I,
        ):
            return "子进程权限被系统拒绝（拒绝访问），已暂停后台刷新；授权后可手动重试"
        if re.search(
            r"(?<![A-Z0-9_])permission\s+denied(?![A-Z0-9_])|权限不够",
            text,
            re.I,
        ):
            return "子进程权限被系统拒绝（EACCES），已暂停后台刷新；授权后可手动重试"
    return ""


def search(kind):
    clean_dirs = [
        raw
        for raw in os.environ.get("PATH", "").split(os.pathsep)
        if raw and Path(raw).is_absolute()
    ]
    clean_path = os.pathsep.join(clean_dirs)
    found = shutil.which(kind, path=clean_path) if clean_path and not WIN else ""
    candidates = [Path(found)] if found else []
    if WIN:
        for raw in clean_dirs:
            d = Path(raw)
            # Command scripts are not executable by this bridge. Keep looking for a real executable.
            candidates.append(d / (kind + ".exe"))
    candidates.extend(
        d / (kind + ext) for d in paths() for ext in ([".exe"] if WIN else [""])
    )
    for p in candidates:
        try:
            if p.is_absolute() and p.is_file() and p.stat().st_size > 0 and os.access(p, os.X_OK):
                return str(p)
        except OSError:
            continue
    return ""


def scan():
    return [
        dict(kind=k, name=n, path=search(k), url=url) for k, (n, url) in TOOLS.items()
    ]


def executable(kind, path):
    p = Path(path).expanduser()
    if (
        not p.is_absolute()
        or not p.is_file()
        or p.stat().st_size == 0
        or not os.access(p, os.X_OK)
        or p.stem.lower() != kind
    ):
        raise ValueError("请选取已安装的 " + kind + " 程序，确认完整路径")
    if WIN and p.suffix.lower() != ".exe":
        raise ValueError("请选择 .exe 程序。暂不执行命令脚本")
    return str(p)


def environment():
    e = os.environ.copy()
    e["PATH"] = os.pathsep.join(
        [
            p
            for p in e.get("PATH", os.defpath).split(os.pathsep)
            if p and Path(p).is_absolute()
        ]
        + [str(d) for d in paths() if _is_dir(d)]
    )
    for key in (
        "ANTIGRAVITY_AGENT",
        "LEGION_LAUNCH",
        "LEGION_PANEL_SESSION",
        "CODEX_THREAD_ID",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDECODE",
        "CODEBUDDY_SESSION_ID",
    ):
        e.pop(key, None)
    return e


def discover(kind, path):
    executable(kind, path)
    if kind == "codebuddy":
        p = Path.home() / ".codebuddy/models.json"
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            return [
                x["id"]
                for x in (data if isinstance(data, list) else data.get("models", []))
                if isinstance(x, dict) and x.get("id")
            ]
    if kind == "agy":
        try:
            with safe_cwd() as td:
                r = subprocess.run(
                    [path, "models"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    cwd=td,
                    env=environment(),
                    timeout=16,
                    creationflags=subprocess.CREATE_NO_WINDOW if WIN else 0,
                )
        except OSError as exc:
            if is_permission_denied(exc):
                raise PermissionDeniedError(
                    permission_reason(exc),
                    getattr(exc, "errno", None) or errno.EACCES,
                ) from None
            raise
        if r.returncode:
            denied = detect_output_permission_denial(r.returncode, r.stdout, r.stderr)
            if denied:
                raise PermissionDeniedError(denied, errno.EACCES)
            raise ValueError("未能列出模型。检查登录或手动填写")
        return list(
            dict.fromkeys(
                re.findall(r"\bgemini-[\w.-]+", r.stdout.decode("utf8", "replace"))
            )
        )
    if kind == "codex":
        p = Path.home() / ".codex/models_cache.json"
        if p.exists():
            return [
                m["slug"]
                for m in json.loads(p.read_text(encoding="utf8")).get("models", [])
                if isinstance(m, dict) and isinstance(m.get("slug"), str)
                and m["slug"] and m.get("visibility") != "hide"
            ]
    return []


def model_option(kind, path, model):
    executable(kind, path)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:@./+~-]{0,179}", model):
        raise ValueError("模型原名不合法")
    if kind == "codebuddy" and not model.startswith("custom-local:"):
        if model in {
            x.removeprefix("custom-local:")
            for x in discover(kind, path)
            if isinstance(x, str)
        }:
            return "custom-local:" + model
    return model


class WorkStopped(TimeoutError):
    """Only a final-answer file may be retained, never the internal event stream."""
    partial = ""


def _answer_bytes(path):
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
                          getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)), "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or path.is_symlink():
            raise ValueError("答复文件无法核实，需核查")
        return f.read()


def call(kind, path, model, prompt, cancel=lambda: False, timeout=WORK_NORMAL, *, probe=False,
         before_send=None, extend=None):
    model = model_option(kind, path, model)
    if kind == "agy":
        cmd = [
            path,
            "--mode",
            "plan",
            "--model",
            model,
            "--output-format",
            "json",
            "-p",
            prompt,
        ]
    elif kind == "codex":
        cmd = [
            path,
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--model",
            model,
            "-",
        ]
    elif kind == "claude":
        cmd = [
            path,
            "-p",
            "--tools",
            "",
            "--model",
            model,
            "--output-format",
            "json",
            "--no-session-persistence",
        ]
    elif kind == "codebuddy":
        cmd = [
            path,
            "-p",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--no-session-persistence",
            "--model",
            model,
            "--output-format",
            "json",
        ]
    else:
        raise ValueError("不支持的工具")
    if probe or kind in ("agy", "claude"):
        if kind == "agy":
            cmd[1:1] = [
                "--disable-slash-commands",
                "--settings",
                json.dumps(
                    {
                        "permissions": {
                            "allow": [],
                            "deny": [
                                "command(*)",
                                "read_file(*)",
                                "write_file(*)",
                                "mcp(*)",
                            ],
                        }
                    }
                ),
            ]
        elif kind == "claude":
            cmd += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        elif kind != "codebuddy":
            raise ValueError("该工具不支持受限短测")
    worker_env = environment()
    worker_env["LEGION_WORKER"] = "1"
    with tempfile.TemporaryDirectory(prefix="job-") as td, contextlib.ExitStack() as files:
        watch = None
        output = subprocess.PIPE
        if extend is not None and kind in ("codex", "agy") and not probe:
            from work_progress import Progress
            watch = Progress(kind, Path(td))
            cmd = watch.configure(cmd)
            if kind == "codex":
                output = files.enter_context(watch.events.open("xb"))
        if before_send is not None:
            before_send()
        with subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.PIPE,
            cwd=td,
            env=worker_env,
            start_new_session=not WIN,
            creationflags=subprocess.CREATE_NO_WINDOW if WIN else 0,
        ) as proc:
            data = None if kind == "agy" else prompt.encode()
            deadline = time.monotonic() + timeout
            extensions, sampled, baseline = 0, False, None
            try:
                while True:
                    if cancel():
                        raise WorkStopped("已取消，需核查")
                    now = time.monotonic()
                    # Sample exactly once per window. A missed window cannot prove progress.
                    if watch and not sampled and now >= deadline - WORK_WINDOW and now < deadline:
                        baseline = watch.count()
                        sampled = True
                    if now >= deadline:
                        if proc.poll() is not None:
                            buf, err = proc.communicate()
                            break
                        current = watch.count() if watch and baseline is not None else None
                        if (extensions >= WORK_MAX_EXTENSIONS or current is None or current <= baseline
                                or now - deadline >= WRITEBACK_GRACE or not extend(extensions)):
                            raise WorkStopped("已到时限，先核查原单")
                        extensions += 1
                        deadline += WORK_EXTENSION
                        sampled, baseline = False, None
                    try:
                        wake = deadline - WORK_WINDOW if watch and not sampled else deadline
                        buf, err = proc.communicate(data, timeout=max(.001, min(.8, wake - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        data = None
            except WorkStopped as stopped:
                if watch and kind == "codex":
                    with contextlib.suppress(OSError, ValueError):
                        stopped.partial = _answer_bytes(watch.answer).decode("utf-8", "replace").strip()
                raise
            finally:
                if proc.poll() is None:
                    if WIN:
                        proc.kill()
                    else:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    proc.communicate()
            if kind == "codex" and watch and proc.returncode == 0:
                if watch.answer.is_symlink() or not watch.answer.is_file():
                    raise ValueError("未收到本单最终答复，需核查")
                buf = _answer_bytes(watch.answer)
    if proc.returncode:
        if re.search(rb"(401|not logged in|login required|unauthorized)", err, re.I):
            raise ValueError("请先在原工具登录")
        raise ValueError("工具调用失败，请核对模型、登录和额度")
    answer = buf.decode("utf-8", "replace").strip()
    served = ""
    if kind != "codex":
        r = json.loads(answer)
        if isinstance(r.get("served_model"), str):
            served = r["served_model"].strip()
        if r.get("is_error") or (kind == "agy" and r.get("status") != "SUCCESS"):
            raise ValueError("未收到成功回执")
        answer = r.get("response") or r.get("result") or ""
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("工具没有交回文字结果")
    result = {"answer": answer.strip(), "served": served}
    if kind != "codex":
        # Link only the receipt for this subprocess. Never read private client logs.
        ref = r.get("session_id") or r.get("conversation_id")
        if isinstance(ref, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", ref):
            result["receiptId"] = ref
        usage = r.get("usage")
        if isinstance(usage, dict):
            result["usage"] = {
                k: usage[k]
                for k in ("input_tokens", "output_tokens")
                if type(usage.get(k)) is int and usage[k] >= 0
            }
    return result


ROUTINE_OPS = ("guidance", "state", "create_project", "assess", "accept_project")


def bundled_entry():
    return Path(__file__).resolve().parents[1] / ("legion-open.cmd" if WIN else "legion-open")


def routine_settings(entry):
    # Match the executable AND the verb. Never trust an entire shell, directory,
    # interpreter or user-supplied LEGION_BIN override.
    if entry != bundled_entry() or entry.is_symlink() or not entry.is_file():
        return []
    path = str(entry)
    if not entry.is_absolute() or any(c in path for c in "\r\n\t*?[]()$`'\";&|<>"):
        return []
    # A pattern token must not be split at a space in an installation path.
    if WIN or " " in path:
        escaped = "".join(
            ch if not ch.isascii() or ch.isalnum() or ch in "/_:-" else rf"\x{ord(ch):02x}"
            for ch in path
        )
        prefix = "regex:" + escaped
    else:
        prefix = path
    rules = [f"command({prefix} {op})" for op in ROUTINE_OPS]
    return ["--settings", json.dumps({"permissions": {"allow": rules}}, ensure_ascii=False)]


def lead_start(kind, folder, routine=False):
    # Never put private, editable rules on the command line.
    entry = bundled_entry()
    override = os.getenv("LEGION_BIN")
    if override and Path(override).is_absolute() and Path(override).is_file():
        entry = Path(override)
    argv = [str(entry)] if entry.is_file() else [sys.executable, "-IB", str(Path(__file__).with_name("legion.py"))]
    command = subprocess.list2cmdline(argv) if WIN else shlex.join(argv)
    guide = (
        f"你是河狸工坊当前主导。工坊命令示例：{command} guidance。"
        "首次处理任务先使用此入口的 guidance 命令读取七组现行规则、分工版本和操作说明，"
        "再用 state 核对已有任务。简单事直接完成，有独立成果才拆分。"
        "只通过工坊派单。已配置的普通文字任务直接执行，额外费用或超出分工时由工坊询问，不重复向用户确认。核对实际交回，登记验收依据或退回缺口，交付合稿。"
        "不自行批准、切换派单工具、增加费用或发布。绑定失效时保留成果并说明原因。"
    )
    if kind in ("claude", "codebuddy"):
        return ["--append-system-prompt", guide]
    flags = routine_settings(entry) if kind == "agy" and routine else []
    if flags:
        guide += (
            "读取规则和状态时，直接单独运行上述绝对路径加 guidance 或 state，不拼接其他命令。"
            "创建计划、验收及合稿时同样直接调用该入口，按说明从标准输入传入 JSON。"
            "若客户端提示确认，保留该提示。"
        )
    # Workspace instructions wait for user input. Do not trigger a paid initial turn.
    names = ("AGENTS.md",) if kind == "codex" else ("GEMINI.md", "AGENTS.md")
    for name in names:
        (folder / name).write_text(guide + "\n", encoding="utf8")
    return flags


def activate(kind, path, model, launch, data_root=None, routine=False):
    """Open a separately bound CLI, never infer served model from startup."""
    option = model_option(kind, path, model)
    root = Path(data_root or os.environ["LEGION_HOME"]).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="lead-", dir=root))
    cmd = [path, "--model", option, *lead_start(kind, workspace, routine)]
    env = environment()
    env["LEGION_LAUNCH"] = launch
    env["LEGION_HOME"] = str(root)
    if WIN:
        proc = subprocess.Popen(
            cmd, creationflags=subprocess.CREATE_NEW_CONSOLE, env=env, cwd=workspace
        )
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return
        raise ValueError("主导会话提前退出")
    # Terminal owns its environment. Pass the model and one-time binding explicitly.
    with tempfile.TemporaryDirectory(prefix="legion-session-") as td:
        script = Path(td) / "open.command"
        marker = Path(td) / "started"
        body = [
            "#!/bin/sh",
            "cd " + shlex.quote(str(workspace)) + " || exit 1",
            "export LEGION_HOME=" + shlex.quote(str(root)),
            "unset CODEX_THREAD_ID CLAUDE_CODE_SESSION_ID CLAUDECODE CODEBUDDY_SESSION_ID ANTIGRAVITY_AGENT",
            "export LEGION_LAUNCH=" + shlex.quote(launch),
            "export PATH=" + shlex.quote(env["PATH"]),
            "printf '%s' $$ > " + shlex.quote(str(marker)) + " || exit 1",
            "exec " + shlex.join(cmd),
        ]
        script.write_text(chr(10).join(body) + chr(10), encoding="utf-8")
        script.chmod(0o700)
        subprocess.run(
            ["/usr/bin/open", "-a", "Terminal", str(script)],
            check=True,
            capture_output=True,
            timeout=12,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if marker.exists() and marker.read_text().isdigit():
                break
            time.sleep(0.08)
        else:
            raise ValueError("新会话没有启动回执")
        pid = int(marker.read_text())
        for _ in range(20):
            time.sleep(0.1)
            os.kill(pid, 0)


def confirmation_pages(summary):
    # Keep each OS dialog readable, including text with many short lines.
    remaining = summary
    while remaining:
        chunk = remaining[:520]
        end = len(chunk)
        if chunk.count("\n") > 14:
            end = sum(len(line) for line in chunk.splitlines(keepends=True)[:14])
        yield remaining[:end]
        remaining = remaining[end:]


CONFIRM_TIMEOUT = 300.0
_SOL_LOCAL = 0
_LOCAL_PEERPID = 0x002
_PROC_PIDPATHINFO_MAXSIZE = 4096
_DARWIN_LIBC = None


def _darwin_libc():
    global _DARWIN_LIBC
    if _DARWIN_LIBC is None:
        lib = ctypes.CDLL(None, use_errno=True)
        lib.getpeereid.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.getpeereid.restype = ctypes.c_int
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        lib.proc_pidpath.restype = ctypes.c_int
        lib.pthread_fchdir_np.argtypes = [ctypes.c_int]
        lib.pthread_fchdir_np.restype = ctypes.c_int
        _DARWIN_LIBC = lib
    return _DARWIN_LIBC


def confirm_home():
    raw = os.getenv("LEGION_HOME")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Library/Application Support/LegionOpen"


def bundled_app_executable():
    here = Path(__file__)
    if here.is_symlink():
        return None
    resolved = here.resolve()
    if (
        len(resolved.parents) < 3
        or resolved.parent.name != "core"
        or resolved.parents[1].name != "Resources"
        or resolved.parents[2].name != "Contents"
    ):
        return None
    macos_dir = resolved.parents[2] / "MacOS"
    exe = macos_dir / "河狸工坊"
    if (
        macos_dir.is_symlink()
        or exe.is_symlink()
        or not exe.is_file()
        or not os.access(exe, os.X_OK)
    ):
        return None
    if exe.stat().st_uid not in (0, os.geteuid()):
        return None
    return exe.resolve()


def panel_parent():
    # The bundled launcher execs Python. An environment variable alone cannot grant consent.
    if sys.platform != 'darwin' or not os.getenv('LEGION_PANEL_SESSION'):
        return False
    expected = bundled_app_executable()
    if not expected:
        return False
    buf = ctypes.create_string_buffer(_PROC_PIDPATHINFO_MAXSIZE)
    n = _darwin_libc().proc_pidpath(os.getppid(), buf, len(buf))
    return n > 0 and Path(os.fsdecode(buf.raw[:n])).resolve() == expected


def _verify_peer_server(sock, expected_exe):
    libc = _darwin_libc()
    euid = ctypes.c_uint32()
    egid = ctypes.c_uint32()
    if libc.getpeereid(sock.fileno(), ctypes.byref(euid), ctypes.byref(egid)) != 0:
        return 0
    if euid.value != os.geteuid():
        return 0
    raw_pid = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4)
    if len(raw_pid) != 4:
        return 0
    pid = int.from_bytes(raw_pid, sys.byteorder)
    if pid <= 0:
        return 0
    buf = ctypes.create_string_buffer(_PROC_PIDPATHINFO_MAXSIZE)
    n = libc.proc_pidpath(pid, buf, _PROC_PIDPATHINFO_MAXSIZE)
    if n <= 0:
        return 0
    peer_path = Path(os.fsdecode(buf.raw[:n]))
    if (
        not peer_path.is_absolute()
        or peer_path.is_symlink()
        or not peer_path.is_file()
        or peer_path.resolve() != expected_exe
        or not os.path.samefile(peer_path, expected_exe)
    ):
        return 0
    return pid


def _confirm_mac(summary):
    if sys.platform != "darwin" or not isinstance(summary, str) or not summary.strip():
        return False
    try:
        expected_exe = bundled_app_executable()
        if not expected_exe:
            return False
        root = confirm_home()
        if not root.is_absolute():
            return False
        euid = os.geteuid()
        flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
        root_fd = os.open(str(root), flags)
        try:
            st_root = os.fstat(root_fd)
            if st_root.st_uid != euid or (st_root.st_mode & 0o022) != 0:
                return False
            conf_fd = os.open("confirm", flags, dir_fd=root_fd)
        finally:
            os.close(root_fd)
        try:
            st_conf = os.fstat(conf_fd)
            if st_conf.st_uid != euid or (st_conf.st_mode & 0o077) != 0:
                return False
            st_sock = os.stat("ui.sock", dir_fd=conf_fd, follow_symlinks=False)
            if not stat.S_ISSOCK(st_sock.st_mode) or st_sock.st_uid != euid:
                return False
            libc = _darwin_libc()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                if libc.pthread_fchdir_np(conf_fd) != 0:
                    return False
                try:
                    sock.settimeout(min(5.0, max(0.05, CONFIRM_TIMEOUT)))
                    sock.connect("ui.sock")
                finally:
                    libc.pthread_fchdir_np(-1)
                peer_pid = _verify_peer_server(sock, expected_exe)
                if not peer_pid:
                    return False
                req_id = secrets.token_hex(16)
                nonce = secrets.token_hex(16)
                content_hash = hashlib.sha256(summary.encode("utf-8")).hexdigest()
                char_len = len(summary)
                payload = (
                    json.dumps(
                        {
                            "v": 1,
                            "op": "confirm",
                            "id": req_id,
                            "nonce": nonce,
                            "sha256": content_hash,
                            "length": char_len,
                            "summary": summary,
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    + b"\n"
                )
                deadline = time.monotonic() + CONFIRM_TIMEOUT
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                sock.settimeout(rem)
                sock.sendall(payload)
                chunks = bytearray()
                while b"\n" not in chunks:
                    rem = deadline - time.monotonic()
                    if rem <= 0 or len(chunks) > 16384:
                        return False
                    sock.settimeout(rem)
                    part = sock.recv(4096)
                    if not part:
                        return False
                    chunks.extend(part)
                # The verified stream cannot switch peers. The UI may already
                # have closed its end after writing the complete bound reply.
                resp = json.loads(bytes(chunks.split(b"\n", 1)[0]).decode("utf-8"))
                if not isinstance(resp, dict) or resp.get("v") != 1:
                    return False
                if (
                    resp.get("id") != req_id
                    or resp.get("sha256") != content_hash
                    or resp.get("length") != char_len
                    or resp.get("approved") is not True
                ):
                    return False
                proof = resp.get("proof")
                expected_proof = hashlib.sha256(
                    f"{req_id}:{nonce}:{content_hash}:approve".encode("utf-8")
                ).hexdigest()
                return isinstance(proof, str) and hmac.compare_digest(
                    proof, expected_proof
                )
        finally:
            os.close(conf_fd)
    except Exception:
        return False


def confirm(summary):
    """Display the exact pending material. Paging never sends a request."""
    if not WIN:
        return _confirm_mac(summary)
    pages = list(confirmation_pages(summary))
    page = 0
    while pages:
        title = f"河狸工坊 · 确认派单 {page+1}/{len(pages)}"
        more = "下一页" if page + 1 < len(pages) else "回到首页"
        import ctypes

        note = f"是：仅发送本单    否：{more}    取消：不发送\n\n"
        decision = ctypes.windll.user32.MessageBoxW(
            None, note + pages[page], title, 0x223
        )
        if decision != 7:
            return decision == 6
        page = (page + 1) % len(pages)
    return False
