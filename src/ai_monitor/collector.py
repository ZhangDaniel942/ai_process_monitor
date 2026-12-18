from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psutil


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


# Match executable/process identities, not arbitrary substrings. In particular,
# never use short tokens such as "roo" or "mcp" as standalone substring rules.
CLI_RULES: tuple[tuple[str, str], ...] = (
    ("opencode", "OpenCode"),
    ("codex", "Codex"),
    ("claude", "Claude Code"),
    ("claude-code", "Claude Code"),
    ("gemini", "Gemini"),
    ("ollama", "Ollama"),
    ("llama-server", "Local LLM"),
    ("llama-cli", "Local LLM"),
    ("llamafile", "Local LLM"),
    ("vllm", "Local LLM"),
    ("mlx_lm", "Local LLM"),
    ("lm-studio", "LM Studio"),
    ("lmstudio", "LM Studio"),
    ("aider", "Aider"),
    ("cline", "Cline"),
    ("continue", "Continue"),
    ("windsurf", "Windsurf"),
)

APP_RULES: tuple[tuple[str, str], ...] = (
    ("cursor.app", "Cursor"),
    ("windsurf.app", "Windsurf"),
    ("claude.app", "Claude"),
    ("lm studio.app", "LM Studio"),
    ("ollama.app", "Ollama"),
    ("gemini.app", "Gemini"),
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


def _executable_tokens(command: str, name: str) -> list[str]:
    """Return normalized executable-like tokens from a process command line."""
    tokens = [name.lower()]
    for part in re.findall(r"[^\s\"']+", command.lower()):
        # Ignore flags and ordinary argument values; keep executable paths.
        if part.startswith("-"):
            continue
        tokens.append(Path(part).name.lower())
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


def collect_processes(ai_only: bool = True) -> list[ProcessRow]:
    """Collect processes and attach descendants to the nearest recognized AI root."""
    all_rows: dict[int, ProcessRow] = {}
    attrs = ["pid", "ppid", "name", "cmdline", "create_time", "status", "memory_info", "exe", "cwd", "username"]
    for proc in psutil.process_iter(attrs=attrs):
        try:
            info = proc.info
            pid = int(info["pid"])
            name = info.get("name") or "—"
            cmdline = info.get("cmdline") or []
            command = " ".join(str(x) for x in cmdline)
            created = info.get("create_time")
            started = datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S") if created else "—"
            mem = info.get("memory_info")
            rss_mb = (mem.rss / (1024 * 1024)) if mem else 0.0
            vsz_mb = (mem.vms / (1024 * 1024)) if mem else 0.0
            try:
                cpu = float(proc.cpu_percent(interval=None))
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                cpu = 0.0
            try:
                parent = proc.parent()
                parent_name = parent.name() if parent else ""
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                parent_name = ""

            category = _classify(name, command)
            all_rows[pid] = ProcessRow(
                pid=pid, ppid=int(info.get("ppid") or 0), name=name,
                command=command, cpu=cpu,
                memory_mb=rss_mb,
                started=started, status=str(info.get("status") or "—"),
                ai_related=category is not None, parent_name=parent_name,
                category=category or "", exe=info.get("exe") or "",
                cwd=info.get("cwd") or "", username=info.get("username") or "",
                create_time=float(created or 0.0), vsz_mb=vsz_mb,
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, KeyError, ValueError):
            continue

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

    for pid, root_pid in assigned.items():
        row = all_rows[pid]
        row.root_pid = root_pid
        row.ai_related = True
        if pid != root_pid:
            row.category = all_rows[root_pid].category

    # Aggregate resources per AI root (including every visible descendant).
    for pid, root_pid in assigned.items():
        root = all_rows[root_pid]
        member = all_rows[pid]
        root.total_cpu += member.cpu
        root.total_memory_mb += member.memory_mb

    rows = [r for r in all_rows.values() if (r.ai_related or not ai_only)]
    rows.sort(key=lambda r: (r.root_pid or r.pid, r.ppid, -r.cpu, r.pid))
    return rows


def collect_listening_ports() -> dict[int, list[str]]:
    result: dict[int, list[str]] = {}
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, OSError):
        return result
    for conn in connections:
        if conn.status != psutil.CONN_LISTEN or not conn.pid or not conn.laddr:
            continue
        try:
            result.setdefault(conn.pid, []).append(str(conn.laddr.port))
        except (AttributeError, TypeError):
            continue
    return {pid: sorted(set(ports), key=lambda x: int(x)) for pid, ports in result.items()}


def collect_launch_agents() -> tuple[str, str]:
    outputs = []
    for label, command in (
        ("用户级 LaunchAgents", ["launchctl", "list"]),
        ("系统级 LaunchDaemons", ["sudo", "-n", "launchctl", "list"]),
    ):
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=8)
            output = completed.stdout.strip()
            if completed.returncode != 0 and completed.stderr.strip():
                output = (output + "\n\n" + completed.stderr.strip()).strip()
            outputs.append(f"===== {label} =====\n{output or '(无输出)'}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            outputs.append(f"===== {label} =====\n读取失败：{exc}")
    return "\n\n".join(outputs), "提示：系统级列表使用 sudo -n；未授权时可能显示权限错误。"


def enrich_ports(rows: list[ProcessRow]) -> None:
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
        return False, "不能结束系统关键进程（PID 1）"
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

    if signaled == 0:
        if denied:
            return False, f"权限不足，无法结束 {scope}（该进程可能属于其他用户或需要更高权限）"
        if gone:
            return False, f"{name} [{pid}] 已退出"
        detail = errors[0] if errors else "未知错误"
        return False, f"结束 {scope} 失败：{detail}"

    if force:
        message = f"已强制结束 {scope}" if signaled > 1 else f"已强制结束 {name} [{pid}]"
    else:
        message = f"已向 {scope} 发送结束信号" if signaled > 1 else f"已向 {name} [{pid}] 发送结束信号"

    notes = []
    if denied:
        notes.append(f"{denied} 个进程无权限")
    if errors:
        notes.append(errors[0])
    if notes:
        message += "（" + "，".join(notes) + "）"
    return True, message
