from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psutil

from . import platform_support

try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX hosts
    pwd = None


@dataclass
class ProcessRow:
    pid: int
    ppid: int
    name: str
    command: str
    cpu: float
    memory_mb: float
    started: str
    status: str
    ai_related: bool
    parent_name: str = ""
    ports: str = ""
    category: str = ""
    root_pid: int = 0
    is_root: bool = False
    total_cpu: float = 0.0
    total_memory_mb: float = 0.0
    exe: str = ""
    cwd: str = ""
    username: str = ""
    create_time: float = 0.0
    vsz_mb: float = 0.0
    idle_seconds: float | None = None
    is_system: bool = False


# Match executable/process identities, not arbitrary substrings. In particular,
# never use short tokens such as "roo" or "mcp" as standalone substring rules.
CLI_RULES: tuple[tuple[str, str], ...] = (
    ("opencode", "OpenCode"),
    ("dsh", "DeepSeek Harness"),
    ("openclaw", "OpenClaw"),
    ("hermes", "Hermes"),
    ("codex", "Codex"),
    ("chatgpt", "Codex"),
    ("claude", "Claude Code"),
    ("claude-code", "Claude Code"),
    ("gemini", "Gemini"),
    ("grok", "Grok Build"),
    ("agy", "Antigravity"),
    ("antigravity", "Antigravity"),
    ("pi", "Pi"),
    ("omp", "Oh My Pi"),
    ("mcode", "MiniMax Code"),
    ("kimi", "Kimi Code"),
    ("copilot", "GitHub Copilot CLI"),
    ("workbuddy", "WorkBuddy"),
    ("codebuddy", "CodeBuddy CLI"),
    ("zcode", "ZCode"),
    ("qodercli", "Qoder CLI"),
    ("qoderclicn", "Qoder CLI"),
    ("ollama", "Ollama"),
    ("llama-server", "Local LLM"),
    ("llama-cli", "Local LLM"),
    ("llamafile", "Local LLM"),
    ("vllm", "Local LLM"),
    ("mlx_lm", "Local LLM"),
    ("lm-studio", "LM Studio"),
    ("lm studio", "LM Studio"),
    ("lmstudio", "LM Studio"),
    ("aider", "Aider"),
    ("cline", "Cline"),
    ("continue", "Continue"),
    ("windsurf", "Windsurf"),
)

APP_RULES: tuple[tuple[str, str], ...] = (
    ("cursor.app", "Cursor"),
    ("windsurf.app", "Windsurf"),
    ("claude.app", "Claude Desktop"),
    ("codex.app", "Codex"),
    ("chatgpt.app", "Codex"),
    ("lm studio.app", "LM Studio"),
    ("ollama.app", "Ollama"),
    ("gemini.app", "Gemini"),
    ("gemini-cli", "Gemini"),
    ("@xai-official/grok", "Grok Build"),
    ("xai-official/grok", "Grok Build"),
    ("grok-build", "Grok Build"),
    ("antigravity.app", "Antigravity"),
    ("antigravity-cli", "Antigravity"),
    ("anthropicclaude", "Claude Desktop"),
    ("claude desktop", "Claude Desktop"),
    ("opencode.app", "OpenCode"),
    ("opencode-ai", "OpenCode"),
    ("rune-opencode", "OpenCode"),
    ("deepseek harness", "DeepSeek Harness"),
    ("dsh-desktop", "DeepSeek Harness"),
    ("dsh-cua-native", "DeepSeek Harness"),
    ("@deepseek-ai/dsh", "DeepSeek Harness"),
    ("openclaw.app", "OpenClaw"),
    ("openclaw", "OpenClaw"),
    ("hermes-agent", "Hermes"),
    ("ai.hermes", "Hermes"),
    ("hermes.app", "Hermes"),
    # Oh My Pi before Pi: its package path contains pi-coding-agent too.
    ("oh-my-pi", "Oh My Pi"),
    ("@oh-my-pi", "Oh My Pi"),
    ("oh my pi", "Oh My Pi"),
    ("@earendil-works/pi", "Pi"),
    ("pi-coding-agent", "Pi"),
    (".pi/agent", "Pi"),
    ("@minimax-ai/code", "MiniMax Code"),
    ("minimax-code", "MiniMax Code"),
    ("minimax code", "MiniMax Code"),
    ("@moonshot-ai/kimi", "Kimi Code"),
    ("kimi-code", "Kimi Code"),
    ("kimi code", "Kimi Code"),
    ("@github/copilot", "GitHub Copilot CLI"),
    ("github-copilot", "GitHub Copilot CLI"),
    ("github copilot", "GitHub Copilot CLI"),
    ("copilot-cli", "GitHub Copilot CLI"),
    ("workbuddy", "WorkBuddy"),
    ("@tencent-ai/codebuddy", "CodeBuddy CLI"),
    ("codebuddy-code", "CodeBuddy CLI"),
    ("codebuddy", "CodeBuddy CLI"),
    ("zcode", "ZCode"),
    ("qodercli", "Qoder CLI"),
    ("qoderclicn", "Qoder CLI"),
    ("@qoder-ai/qodercli", "Qoder CLI"),
    ("@qodercn-ai/qoderclicn", "Qoder CLI"),
)

# Known non-AI applications / helpers that should never be direct matches.
EXCLUDED_NAMES = {
    "wechatappex", "wechathelper", "weapp", "wechat",
    "codexbar", "codexbarwidget",
    # macOS text-input service (TextInputUIMacHelper.framework), not the Cursor AI editor.
    "cursoruiviewservice",
}
# Prefixes catch truncated macOS process names (e.g. "CursorUIViewServ").
EXCLUDED_PREFIXES = ("wechatappex", "cursoruiviewserv")
# System framework hosting CursorUIViewService; nothing launched from it is AI tooling.
EXCLUDED_COMMAND_MARKERS = ("textinputuimachelper.framework",)

# Executable paths considered "system" when the owning user cannot be read.
SYSTEM_PATH_PREFIXES = (
    "/System/",
    "/usr/libexec/",
    "/usr/sbin/",
    "/usr/bin/",
    "/sbin/",
    "/bin/",
    "/Library/Apple/",
    "/Library/PrivilegedHelperTools/",
)


WINDOWS_SYSTEM_ACCOUNTS = {
    "system",
    "local service",
    "network service",
    "nt authority\\system",
    "nt authority\\local service",
    "nt authority\\network service",
}
WINDOWS_SYSTEM_ACCOUNT_PREFIXES = (
    "nt service\\",
    "window manager\\",
    "font driver host\\",
)


def _windows_root() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return root.replace("/", "\\").rstrip("\\").lower()


def _is_windows_system_process(username: str, exe: str) -> bool:
    account = username.strip().lower()
    if account:
        if account in WINDOWS_SYSTEM_ACCOUNTS:
            return True
        if account.startswith(WINDOWS_SYSTEM_ACCOUNT_PREFIXES):
            return True
    if not exe:
        return False
    # Fall back to well-known protected system directories when the owner
    # cannot be read (or no username was resolved for the snapshot).
    path = exe.replace("/", "\\").lower()
    root = _windows_root()
    prefixes = (
        root + "\\system32\\",
        root + "\\syswow64\\",
        root + "\\winsxs\\",
        root + "\\",
    )
    if not account and path.startswith(prefixes):
        return True
    return False


def _is_system_process(username: str, exe: str) -> bool:
    """Best-effort classification of a process as a system process."""
    if platform_support.is_windows():
        return _is_windows_system_process(username, exe)
    # System daemons run as ``root`` or under reserved underscore accounts
    # (``_windowserver``, ``_spotlight``, ...). When the username is unreadable
    # we fall back to well-known system binary paths.
    if username == "root":
        return True
    if username.startswith("_"):
        return True
    if username:
        return False
    return bool(exe) and exe.startswith(SYSTEM_PATH_PREFIXES)


def _normalize_executable_token(token: str) -> str:
    normalized = token.strip().lower()
    if normalized.endswith(".exe"):
        normalized = normalized[:-4]
    return normalized


def _executable_tokens(command: str, name: str) -> list[str]:
    """Return normalized executable-like tokens from a process command line."""
    tokens = [_normalize_executable_token(name)]
    for part in re.findall(r"[^\s\"']+", command.lower()):
        # Ignore flags and ordinary argument values; keep executable paths.
        if part.startswith("-"):
            continue
        basename = part.replace("\\", "/").rsplit("/", 1)[-1]
        tokens.append(_normalize_executable_token(basename))
    return tokens


def _is_excluded(normalized_name: str) -> bool:
    return normalized_name in EXCLUDED_NAMES or normalized_name.startswith(EXCLUDED_PREFIXES)


def _classify(name: str, command: str) -> str | None:
    normalized_name = name.strip().lower()
    lowered_command = command.lower()
    if _is_excluded(normalized_name):
        return None
    # macOS ships CursorUIViewService inside TextInputUIMacHelper.framework;
    # its "Cursor" name refers to the text caret, not Cursor the AI editor.
    if any(marker in lowered_command for marker in EXCLUDED_COMMAND_MARKERS):
        return None

    haystack = f" {name.lower()} {lowered_command} "
    for app_marker, category in APP_RULES:
        if app_marker in haystack:
            return category

    tokens = _executable_tokens(command, name)
    for token in tokens:
        if _is_excluded(token):
            return None
    for token in tokens:
        # GUI helpers can have product-specific process names, e.g. Cursor Helper.
        if token.startswith("cursorui") or token.startswith("cursor helper"):
            return "Cursor"
        if token.startswith("geminiapp"):
            return "Gemini"
        if token.startswith("mcp-") or token.endswith("-mcp-server") or token == "mcp-server":
            return "MCP Server"
        if token in {"cursor", "cursor-agent"}:
            return "Cursor"
        if token in {"windsurf", "windsurf-agent"}:
            return "Windsurf"
        for executable, category in CLI_RULES:
            if token == executable or token.startswith(executable + "-"):
                return category
    return None


@dataclass(slots=True)
class _StaticProcessInfo:
    """Slow-changing process identity fields cached by (pid, create_time)."""

    command: str
    exe: str
    cwd: str
    category: str | None
    started: str
    username: str = ""
    details_complete: bool = True
    retry_after: float = 0.0


# command line / executable / working directory rarely change during the
# lifetime of a process. Keying by start time makes PID reuse safe.
_STATIC_CACHE: dict[tuple[int, float], _StaticProcessInfo] = {}
_UID_NAME_CACHE: dict[int, str] = {}
_RETRY_INCOMPLETE_DETAILS_SECONDS = 10.0

# Attributes needed on every scan. Detailed fields (cmdline/exe/cwd) are
# fetched only when a process identity first appears or its cache entry needs
# a retry after a transient permission/zombie failure.
_BASIC_PROCESS_ATTRS = [
    "pid", "ppid", "name", "create_time", "status", "memory_info", "uids",
]
_WINDOWS_PROCESS_ATTRS = [
    "pid", "ppid", "name", "create_time", "status", "memory_info",
]


def _basic_process_attrs() -> list[str]:
    # Windows has no POSIX ``uids``; requesting it through process_iter would
    # fail.  The owner name is read once and cached with static identity data.
    return _WINDOWS_PROCESS_ATTRS if platform_support.is_windows() else _BASIC_PROCESS_ATTRS


def _uid_username(uid) -> str:
    """Resolve a real UID to a user name with a per-UID cache.

    psutil's ``Process.username()`` calls ``pwd.getpwuid`` for every process
    on every scan; caching the UID lookup removes ~780 redundant libc calls
    per snapshot without changing the result.
    """
    if uid is None:
        return ""
    try:
        uid_int = int(uid)
    except (TypeError, ValueError):
        return ""
    cached = _UID_NAME_CACHE.get(uid_int)
    if cached is not None:
        return cached
    if pwd is None:
        name = str(uid_int)
    else:
        try:
            name = pwd.getpwuid(uid_int).pw_name
        except (KeyError, OSError):
            name = str(uid_int)
    _UID_NAME_CACHE[uid_int] = name
    return name


def _build_static_info(proc, name: str, created: float) -> _StaticProcessInfo:
    complete = True

    def read(method, default):
        nonlocal complete
        try:
            return method()
        except (psutil.AccessDenied, psutil.NoSuchProcess,
                psutil.ZombieProcess, OSError):
            complete = False
            return default

    cmdline = read(proc.cmdline, None)
    command = " ".join(str(part) for part in (cmdline or []))
    exe = read(proc.exe, "") or ""
    cwd = read(proc.cwd, "") or ""
    username = read(proc.username, "") if platform_support.is_windows() else ""
    started = (
        datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S")
        if created else "—"
    )
    return _StaticProcessInfo(
        command=command,
        exe=exe,
        cwd=cwd,
        category=_classify(name, command),
        started=started,
        username=username or "",
        details_complete=complete,
        retry_after=(
            time.monotonic() + _RETRY_INCOMPLETE_DETAILS_SECONDS
            if not complete else 0.0
        ),
    )


def reset_process_cache() -> None:
    """Clear collector caches (used by tests and when resetting state)."""
    _STATIC_CACHE.clear()
    _UID_NAME_CACHE.clear()


def process_cache_stats() -> dict[str, int]:
    """Expose lightweight cache counters for diagnostics/tests."""
    return {"static_entries": len(_STATIC_CACHE), "uid_entries": len(_UID_NAME_CACHE)}


def collect_processes(ai_only: bool = True) -> list[ProcessRow]:
    """Collect processes and attach descendants to the nearest recognized AI root."""
    all_rows: dict[int, ProcessRow] = {}
    seen_keys: set[tuple[int, float]] = set()
    now_monotonic = time.monotonic()
    for proc in psutil.process_iter(attrs=_basic_process_attrs()):
        try:
            info = proc.info
            pid = int(info["pid"])
            name = info.get("name") or "—"
            created = float(info.get("create_time") or 0.0)
            key = (pid, created)
            seen_keys.add(key)
            static = _STATIC_CACHE.get(key)
            if static is None or (
                not static.details_complete and now_monotonic >= static.retry_after
            ):
                static = _build_static_info(proc, name, created)
                _STATIC_CACHE[key] = static
            command = static.command
            category = static.category

            mem = info.get("memory_info")
            rss_mb = (mem.rss / (1024 * 1024)) if mem else 0.0
            vsz_mb = (mem.vms / (1024 * 1024)) if mem else 0.0
            try:
                cpu = float(proc.cpu_percent(interval=None))
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                cpu = 0.0

            if platform_support.is_windows():
                username = static.username
            else:
                uids = info.get("uids")
                username = _uid_username(getattr(uids, "real", None))
            exe = static.exe
            all_rows[pid] = ProcessRow(
                pid=pid, ppid=int(info.get("ppid") or 0), name=name,
                command=command, cpu=cpu,
                memory_mb=rss_mb,
                started=static.started, status=str(info.get("status") or "—"),
                ai_related=category is not None, parent_name="",
                category=category or "", exe=exe,
                cwd=static.cwd, username=username,
                create_time=created, vsz_mb=vsz_mb,
                is_system=_is_system_process(username, exe),
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, KeyError, ValueError):
            continue

    # Bound the cache to processes that still exist in this snapshot.
    if len(_STATIC_CACHE) != len(seen_keys):
        for key in list(_STATIC_CACHE):
            if key not in seen_keys:
                del _STATIC_CACHE[key]

    # Resolve parent names from the snapshot we just collected. Calling
    # ``proc.parent()`` for every process added ~40 ms per scan because it
    # re-opens each parent process; the ppid -> name map is already here.
    for row in all_rows.values():
        parent = all_rows.get(row.ppid)
        if parent is not None:
            row.parent_name = parent.name

    # Build parent -> children map and find recognized roots.
    children: dict[int, list[int]] = {}
    for row in all_rows.values():
        children.setdefault(row.ppid, []).append(row.pid)
    roots = {pid for pid, row in all_rows.items() if row.ai_related}

    # Walk each recognized root. A nested recognized process becomes its own
    # root; otherwise descendants inherit the closest AI root's category.
    assigned: dict[int, int] = {}
    for root_pid in roots:
        stack = [root_pid]
        while stack:
            pid = stack.pop()
            if pid in assigned:
                continue
            assigned[pid] = root_pid
            for child_pid in children.get(pid, []):
                if child_pid in roots and child_pid != root_pid:
                    continue
                stack.append(child_pid)

    # Apply ownership and aggregate resources per AI root in one pass over
    # the assigned set (including every visible descendant).
    for pid, root_pid in assigned.items():
        row = all_rows[pid]
        root = all_rows[root_pid]
        row.root_pid = root_pid
        row.ai_related = True
        if pid != root_pid:
            row.category = root.category
        root.total_cpu += row.cpu
        root.total_memory_mb += row.memory_mb

    rows = [r for r in all_rows.values() if (r.ai_related or not ai_only)]
    rows.sort(key=lambda r: (r.root_pid or r.pid, r.ppid, -r.cpu, r.pid))
    return rows


def refresh_process_row_details(row: ProcessRow) -> bool:
    """Refresh slow detail fields for an existing row before showing details.

    Returns False when the PID vanished or was reused by another process.
    This is only called on user interaction (opening process details), so it
    does not add per-scan cost.
    """
    try:
        proc = psutil.Process(row.pid)
        created = float(proc.create_time())
        if row.create_time and abs(created - row.create_time) > 0.5:
            return False
        name = proc.name() or row.name
        try:
            cmdline = proc.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            cmdline = None
        if cmdline is not None:
            row.command = " ".join(str(part) for part in cmdline)
        try:
            row.exe = proc.exe() or row.exe
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            pass
        try:
            row.cwd = proc.cwd() or row.cwd
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            pass
        try:
            row.username = proc.username() or row.username
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            pass
        category = _classify(name, row.command)
        row.category = category or ""
        row.ai_related = category is not None
        row.is_system = _is_system_process(row.username, row.exe)
        _STATIC_CACHE[(row.pid, created)] = _StaticProcessInfo(
            command=row.command,
            exe=row.exe,
            cwd=row.cwd,
            category=category,
            started=row.started,
            username=row.username,
            details_complete=True,
            retry_after=0.0,
        )
        return True
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess,
            OSError, ValueError):
        return False


def collect_listening_ports() -> dict[int, list[str]]:
    """Map PID -> TCP listening ports.

    ``lsof`` is preferred because macOS restricts psutil's global socket
    listing to the current user, but lsof can still map the sockets macOS
    exposes.  The psutil path remains as a fallback and for non-macOS hosts.
    """
    try:
        from .port_monitor import tcp_ports_by_pid
        from_lsof = tcp_ports_by_pid()
    except Exception:
        from_lsof = {}
    if from_lsof:
        return from_lsof

    result: dict[int, list[str]] = {}
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, psutil.Error, OSError):
        return result
    for conn in connections:
        if conn.status != psutil.CONN_LISTEN or not conn.pid or not conn.laddr:
            continue
        try:
            result.setdefault(conn.pid, []).append(str(conn.laddr.port))
        except (AttributeError, TypeError):
            continue
    return {pid: sorted(set(ports), key=lambda x: int(x)) for pid, ports in result.items()}


def collect_process_row(pid: int) -> ProcessRow | None:
    """Build one :class:`ProcessRow` for a PID without scanning every process.

    Used when the port monitor opens a process that is not present in the most
    recent process-tab snapshot.  Permission failures return ``None`` rather
    than raising.
    """
    try:
        proc = psutil.Process(pid)
        name = proc.name() or "—"
        try:
            cmdline = proc.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            cmdline = []
        command = " ".join(str(part) for part in cmdline)
        try:
            created = proc.create_time()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            created = 0.0
        try:
            mem = proc.memory_info()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            mem = None
        try:
            cpu = float(proc.cpu_percent(interval=None))
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            cpu = 0.0
        try:
            parent = proc.parent()
            parent_name = parent.name() if parent else ""
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            parent_name = ""
        try:
            status = str(proc.status())
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            status = "—"
        try:
            exe = proc.exe() or ""
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            exe = ""
        try:
            cwd = proc.cwd() or ""
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            cwd = ""
        try:
            username = proc.username() or ""
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            username = ""
        try:
            ppid = int(proc.ppid())
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            ppid = 0

        rss_mb = (mem.rss / (1024 * 1024)) if mem else 0.0
        vsz_mb = (mem.vms / (1024 * 1024)) if mem else 0.0
        started = (
            datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S")
            if created else "—"
        )
        category = _classify(name, command)
        ports = collect_listening_ports().get(pid, [])
        return ProcessRow(
            pid=pid,
            ppid=ppid,
            name=name,
            command=command,
            cpu=cpu,
            memory_mb=rss_mb,
            started=started,
            status=status,
            ai_related=category is not None,
            parent_name=parent_name,
            ports=", ".join(ports),
            category=category or "",
            root_pid=pid,
            is_root=True,
            total_cpu=cpu,
            total_memory_mb=rss_mb,
            exe=exe,
            cwd=cwd,
            username=username,
            create_time=float(created or 0.0),
            vsz_mb=vsz_mb,
            is_system=_is_system_process(username, exe),
        )
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess,
            OSError, ValueError):
        return None


_SERVICE_NOISE_TOKENS = frozenset({
    "com", "org", "net", "io", "ai", "app", "apps", "dev", "co", "me", "tv", "uk", "de", "cn",
    "github", "homebrew", "mxcl", "application",
    "apple", "microsoft", "google", "tencent", "jetbrains", "adobe", "mozilla", "docker",
    "anthropic",
    "desktop", "macos", "osx", "mac", "agent", "daemon", "service", "helper", "helperd",
    "launcher", "launch", "shipit", "updater", "update", "sparkle", "progress", "wake",
    "status", "client", "server", "ui", "xpc", "events", "event", "login", "loginitem",
    "background", "bg", "main", "core", "shell", "plugin", "ext", "extension", "menubar",
    "menuitem", "dock", "tray", "autostart", "startup", "inputmethod", "useragent",
    "uihandler", "shared", "check", "1", "2", "3", "4",
})
_SERVICE_SUFFIX_WORDS = (
    "serviceagent", "updater", "launcher", "service", "helper", "daemon", "agent", "shipit",
)
_SERVICE_HYPHEN_NOISE = frozenset({
    "sparkle", "updater", "update", "progress", "agent", "service", "helper", "helperd",
    "daemon", "shipit", "launcher", "launch", "wake", "status", "background", "loginitem",
})
_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _is_service_id_token(token: str) -> bool:
    """True for PID/hex/GUID-like tokens found inside transient labels."""
    if token.isdigit() or _GUID_RE.match(token):
        return True
    if len(token) >= 8 and all(c in "0123456789abcdefABCDEF" for c in token):
        return True
    return False


def service_program(label: str) -> str:
    """Best-effort program name extracted from a launchd service label.

    Examples: ``application.abnerworks.Typora.273...`` -> ``Typora``,
    ``ai.opencode.desktop.ShipIt`` -> ``opencode``,
    ``com.tencent.xinWeChat-sparkle-updater`` -> ``xinWeChat``.
    """
    if not label:
        return "—"
    raw = label.strip()
    parts = [p for p in raw.split(".") if p]
    parts = [p for p in parts if not _is_service_id_token(p)]
    cleaned = [p for p in parts if p.lower() not in _SERVICE_NOISE_TOKENS]

    # De-duplicate case-insensitively, preferring the capitalized variant.
    deduped: dict[str, str] = {}
    order: list[str] = []
    for token in cleaned:
        key = token.lower()
        if key not in deduped:
            deduped[key] = token
            order.append(key)
        elif token[:1].isupper() and not deduped[key][:1].isupper():
            deduped[key] = token
    cleaned = [deduped[k] for k in order] or parts
    if not cleaned:
        return raw

    if len(cleaned) == 1:
        candidate = cleaned[0]
    else:
        capitalized = [
            t for t in cleaned
            if not t[:1].isdigit() and (t[:1].isupper() or any(c.isupper() for c in t[1:]))
        ]
        candidate = capitalized[-1] if capitalized else cleaned[-1]

    hyphen_parts = [
        p for p in candidate.split("-")
        if p and p.lower() not in _SERVICE_HYPHEN_NOISE
    ]
    if hyphen_parts:
        candidate = "-".join(hyphen_parts)

    changed = True
    while changed:
        changed = False
        low = candidate.lower()
        for suffix in _SERVICE_SUFFIX_WORDS:
            if low.endswith(suffix) and len(candidate) > len(suffix):
                candidate = candidate[: -len(suffix)].rstrip("_-.")
                changed = True
                break
    candidate = candidate.strip("_-.")
    return candidate or raw


def _parse_launchctl_list(text: str) -> list[dict]:
    """Parse ``launchctl list`` output into structured service records.

    Each line has three columns: PID, last-exit-status and label. A numeric
    PID means the job is currently running; ``-`` means loaded but not
    running. Returns records sorted with running services first.
    """
    services: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("="):
            continue
        parts = stripped.split(None, 2)
        if not parts:
            continue
        pid_token = parts[0]
        # Skip the header line and any non-list output (errors, hints, ...).
        if pid_token != "-" and not pid_token.isdigit():
            continue
        status_token = parts[1] if len(parts) > 1 else "0"
        label = parts[2] if len(parts) > 2 else ""
        running = pid_token.isdigit()
        services.append({
            "label": label or "(无标签)",
            "program": service_program(label),
            "pid": int(pid_token) if running else None,
            "running": running,
            "exit_status": status_token if status_token not in ("-", "") else "0",
        })
    services.sort(key=lambda s: (not s["running"], s["label"].lower()))
    return services


def _load_launch_domain(
    command: list[str],
    *,
    input_text: str | None = None,
    timeout: int = 15,
) -> tuple[list[dict], str]:
    """Run a launchctl listing command and return ``(services, error_note)``."""
    try:
        completed = subprocess.run(
            command, input=input_text, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return [], "读取超时"
    except OSError as exc:
        return [], f"读取失败：{exc}"
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        if "password" in stderr.lower():
            return [], "需要管理员密码"
        return [], f"读取失败：{stderr or f'退出码 {completed.returncode}'}"
    return _parse_launchctl_list(completed.stdout), ""


_WINDOWS_SERVICE_STATES: dict[str, tuple[str, int]] = {
    "running": ("运行中", 0),
    "paused": ("已暂停", 1),
    "start_pending": ("启动中", 1),
    "continue_pending": ("启动中", 1),
    "pause_pending": ("停止中", 1),
    "stop_pending": ("停止中", 1),
    "stopped": ("已停止", 2),
}
_WINDOWS_SERVICE_START_TYPES = {
    "automatic": "自动",
    "manual": "手动",
    "disabled": "禁用",
    "boot": "引导启动",
    "system": "系统启动",
}
_WINDOWS_GENERIC_HOSTS = {"svchost", "services", "lsass", "dllhost", "rundll32"}


def _windows_service_program(display_name: str, binpath: str) -> str:
    """Best-effort program name from a Windows service binary path."""
    text = (binpath or "").strip()
    executable = ""
    if text.startswith('"'):
        end = text.find('"', 1)
        executable = text[1:end] if end > 1 else text.strip('"')
    else:
        match = re.match(r"(.+?\.exe)(?:\s|$)", text, flags=re.IGNORECASE)
        if match:
            executable = match.group(1)
        else:
            parts = text.split(None, 1)
            executable = parts[0] if parts else ""
    if not executable:
        return display_name or "—"
    basename = executable.replace("/", "\\").rsplit("\\", 1)[-1]
    if basename.lower().endswith(".exe"):
        basename = basename[:-4]
    if basename and basename.lower() not in _WINDOWS_GENERIC_HOSTS:
        return basename
    return display_name or basename or "—"


def collect_windows_services(service_iter=None) -> dict:
    """Read-only list of Windows services, normalized for the services tab.

    Uses psutil's SCM enumerator when no explicit iterable is supplied.  Some
    fields (PID, binary path, start type) are access-controlled; services with
    unavailable fields remain listed with ``—`` placeholders.
    """
    if not platform_support.is_windows() and service_iter is None:
        return {
            "user": [],
            "system": [],
            "user_note": "",
            "system_note": "当前平台不支持读取 Windows 服务",
        }

    if service_iter is None:
        try:
            service_iter = psutil.win_service_iter()
        except (AttributeError, OSError, psutil.Error) as exc:
            return {
                "user": [],
                "system": [],
                "user_note": "",
                "system_note": f"读取 Windows 服务失败：{exc}",
            }

    def read_method(service, method: str, default=""):
        func = getattr(service, method, None)
        if not callable(func):
            return default
        try:
            value = func()
        except (psutil.Error, OSError, ValueError):
            return default
        return default if value is None else value

    services: list[dict] = []
    for service in service_iter:
        try:
            name = str(read_method(service, "name", "") or "").strip()
            display_name = str(read_method(service, "display_name", "") or "").strip()
            if not name and not display_name:
                continue
            status = str(read_method(service, "status", "unknown") or "unknown").lower()
            start_raw = str(read_method(service, "start_type", "") or "").lower()
            start_type = _WINDOWS_SERVICE_START_TYPES.get(start_raw, start_raw or "—")
            state_label, state_sort = _WINDOWS_SERVICE_STATES.get(
                status, (status or "未知", 3)
            )
            raw_pid = read_method(service, "pid", None)
            try:
                pid = int(raw_pid) if raw_pid not in (None, "", 0) else None
            except (TypeError, ValueError):
                pid = None
            binpath = str(read_method(service, "binpath", "") or "")
            program = _windows_service_program(display_name or name, binpath)
            if display_name and name and display_name.lower() != name.lower():
                label = f"{display_name} ({name})"
            else:
                label = display_name or name
            services.append({
                "label": label,
                "service_name": name,
                "program": program,
                "pid": pid,
                "running": status == "running",
                "status": status,
                "state_label": state_label,
                "state_sort": state_sort,
                "start_type": start_type,
                "exit_status": "—",
                "binpath": binpath,
            })
        except (psutil.Error, OSError, ValueError):
            continue

    services.sort(key=lambda item: (not item["running"], item["label"].lower()))
    return {
        "user": [],
        "system": services,
        "user_note": "",
        "system_note": "",
    }


def collect_launch_services() -> dict:
    """Read user-level and system-level launchd services.

    User services never need a password; system services are read with a
    non-interactive ``sudo -n`` first and report ``需要管理员密码`` when that
    fails so the UI can offer a password prompt.
    """
    user_services, user_note = _load_launch_domain(["launchctl", "list"])
    system_services, system_note = _load_launch_domain(["sudo", "-n", "launchctl", "list"])
    return {
        "user": user_services,
        "system": system_services,
        "user_note": user_note,
        "system_note": system_note,
    }


def load_system_launch_services(password: str | None = None) -> tuple[list[dict], str]:
    """Read system-level services, using ``sudo -S`` with ``password`` via stdin."""
    if password is None:
        return _load_launch_domain(["sudo", "-n", "launchctl", "list"])
    return _load_launch_domain(
        ["sudo", "-S", "-p", "", "launchctl", "list"], input_text=password + "\n"
    )


def load_system_launch_services_native() -> tuple[list[dict], str]:
    """Read system-level services through the native macOS admin prompt."""
    script = 'do shell script "launchctl list" with administrator privileges'
    try:
        completed = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True
        )
    except OSError as exc:
        return [], f"无法调用系统密码提示：{exc}"
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        lowered = stderr.lower()
        if "canceled" in lowered or "-128" in stderr:
            return [], "已取消密码输入"
        return [], f"读取失败：{stderr or f'退出码 {completed.returncode}'}"
    return _parse_launchctl_list(completed.stdout), ""


def enrich_ports(
    rows: list[ProcessRow],
    ports: dict[int, list[str]] | None = None,
) -> None:
    """Attach listening ports to rows, optionally reusing a cached port map."""
    if ports is None:
        ports = collect_listening_ports()
    for row in rows:
        row.ports = ", ".join(ports.get(row.pid, []))


def terminate_process(
    pid: int,
    *,
    force: bool = False,
    include_children: bool = False,
    expected_create_time: float | None = None,
) -> tuple[bool, str]:
    """Send SIGTERM (or SIGKILL when ``force``) to a process.

    With ``include_children`` every descendant currently attached to the
    process is signalled as well. The monitor's own process and PID 1 are
    always refused. ``expected_create_time`` guards against PID reuse between
    the row snapshot and the signal. Returns ``(ok, human-readable message)``.
    """
    if pid <= 1:
        return False, f"不能结束系统关键进程（PID {pid}）"
    if pid == os.getpid():
        return False, "不能结束监控程序自身"

    try:
        proc = psutil.Process(pid)
        if expected_create_time and abs(proc.create_time() - expected_create_time) > 0.5:
            return False, f"PID {pid} 已被其他进程复用，已取消操作"
        try:
            name = proc.name()
        except (psutil.AccessDenied, psutil.ZombieProcess):
            name = f"PID {pid}"
    except psutil.NoSuchProcess:
        return False, f"PID {pid} 已退出"
    except psutil.AccessDenied:
        return False, f"权限不足，无法访问 PID {pid}"
    except psutil.ZombieProcess:
        return False, f"PID {pid} 已处于僵尸状态"

    descendants: list[psutil.Process] = []
    if include_children:
        try:
            descendants = proc.children(recursive=True)
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            descendants = []

    signaled = 0
    denied = 0
    gone = 0
    errors: list[str] = []
    # Signal the parent first so it stops spawning, then its descendants
    # (already snapshotted, so reparenting does not lose them).
    for target in [proc, *descendants]:
        try:
            if force:
                target.kill()
            else:
                target.terminate()
            signaled += 1
        except psutil.NoSuchProcess:
            gone += 1
        except psutil.AccessDenied:
            denied += 1
        except (psutil.ZombieProcess, OSError) as exc:
            errors.append(str(exc))

    if include_children:
        extra = max(0, signaled - 1)
        scope = f"{name} [{pid}] 及 {extra} 个子进程" if extra else f"{name} [{pid}]"
    else:
        scope = f"{name} [{pid}]"

    from . import i18n

    def _scope_display(include_extra: bool) -> str:
        if include_extra and extra:
            return i18n.translate(
                "{0} [{1}] 及 {2} 个子进程"
            ).format(name, pid, extra)
        return f"{name} [{pid}]"

    scope_display = _scope_display(include_children)
    if signaled == 0:
        if denied:
            return False, i18n.translate(
                "权限不足，无法结束 {0}（该进程可能属于其他用户或需要更高权限）"
            ).format(scope_display)
        if gone:
            return False, i18n.translate(
                "{0} [{1}] 已退出"
            ).format(name, pid)
        detail = errors[0] if errors else i18n.translate("未知错误")
        return False, i18n.translate(
            "结束 {0} 失败：{1}"
        ).format(scope_display, detail)

    if force:
        if signaled > 1:
            message = i18n.translate("已强制结束 {0}").format(scope_display)
        else:
            message = i18n.translate(
                "已强制结束 {0} [{1}]"
            ).format(name, pid)
    else:
        if signaled > 1:
            message = i18n.translate("已向 {0} 发送结束信号").format(
                scope_display
            )
        else:
            message = i18n.translate(
                "已向 {0} [{1}] 发送结束信号"
            ).format(name, pid)

    notes = []
    if denied:
        notes.append(
            i18n.translate("{0} 个进程无权限").format(denied)
        )
    if errors:
        notes.append(errors[0])
    if notes:
        message = i18n.parenthetical(
            message, ", ".join(notes) if i18n.is_english() else "，".join(notes)
        )
    return True, message
