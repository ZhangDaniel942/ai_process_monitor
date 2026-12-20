"""Listening-port discovery for macOS and Windows.

The collector is intentionally read-only.  On macOS it prefers ``lsof`` (the
native tool) because it can map sockets to PIDs without elevated privileges,
and falls back to :mod:`psutil` when ``lsof`` is unavailable.  Windows uses
psutil's ``net_connections`` directly.  It never calls ``sudo`` or requests
elevation; callers get an explicit note when the current user cannot see every
socket on the machine.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable

import psutil

from . import platform_support


@dataclass(frozen=True)
class LsofSocket:
    """One socket record parsed from ``lsof -F`` output."""

    pid: int | None
    command: str
    protocol: str
    family: str
    address: str
    port: int
    state: str


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str = ""
    exe: str = ""
    username: str = ""
    started: str = ""
    command: str = ""


@dataclass(frozen=True)
class PortEntry:
    port: int
    protocol: str
    address: str
    family: str
    pid: int | None
    process_name: str
    exe: str
    command: str
    started: str
    username: str
    state: str

    @property
    def key(self) -> str:
        return f"{self.protocol}:{self.address}:{self.port}:{self.pid}"

    @property
    def address_display(self) -> str:
        return display_address(self.address, self.family)

    @property
    def protocol_label(self) -> str:
        return self.protocol or "—"

    @property
    def process_label(self) -> str:
        return self.process_name or "—"


@dataclass
class PortSnapshot:
    entries: list[PortEntry]
    notes: list[str] = field(default_factory=list)
    scanned_at: float = field(default_factory=time.time)
    elapsed_ms: int = 0
    source: str = "lsof"
    include_udp: bool = True

    @property
    def row_count(self) -> int:
        return len(self.entries)

    @property
    def tcp_count(self) -> int:
        return sum(entry.protocol == "TCP" for entry in self.entries)

    @property
    def udp_count(self) -> int:
        return sum(entry.protocol == "UDP" for entry in self.entries)

    @property
    def process_count(self) -> int:
        return len({entry.pid for entry in self.entries if entry.pid})

    @property
    def port_count(self) -> int:
        return len({(entry.protocol, entry.port) for entry in self.entries})


@dataclass
class ProcessPortGroup:
    pid: int | None
    process_name: str
    exe: str
    started: str
    username: str
    command: str
    entries: list[PortEntry]


# --------------------------------------------------------------------------
# lsof parsing

_FIELD_RE = re.compile(r"^(?P<field>[A-Za-z])(?P<value>.*)$", re.DOTALL)
_IPV6_TAG_RE = re.compile(r"%[A-Za-z0-9]+$")


def _local_endpoint(name: str) -> tuple[str, int] | None:
    """Split ``[::1]:8000`` / ``127.0.0.1:8000`` into address + port.

    Connected sockets (``local->remote``) are not listeners and are ignored.
    """
    name = name.strip()
    if not name or "->" in name:
        return None
    if name.startswith("["):
        close = name.rfind("]:")
        if close < 0:
            return None
        address, port_text = name[1:close], name[close + 2:]
    else:
        # lsof uses the * wildcard for any local interface.
        address, separator, port_text = name.rpartition(":")
        if not separator:
            return None
    if address == "":
        address = "*"
    if not port_text.isdigit():
        return None
    port = int(port_text)
    if not 0 < port <= 65535:
        return None
    return address, port


def parse_lsof_output(text: str) -> list[LsofSocket]:
    """Parse the machine-readable output of ``lsof -F pctPnT``.

    The format is one field per line.  ``p`` starts a process block, ``f``
    starts a file block, and ``n`` carries the socket endpoint.  Several files
    can belong to one process, so the process fields are carried forward.
    """
    pid: int | None = None
    command = ""
    protocol = ""
    family = ""
    state = ""
    records: list[LsofSocket] = []

    for raw_line in text.splitlines():
        match = _FIELD_RE.match(raw_line)
        if match is None:
            continue
        field_name, value = match.group("field"), match.group("value")
        if field_name == "p":
            try:
                pid = int(value)
            except ValueError:
                pid = None
            command = ""
            protocol = ""
            family = ""
            state = ""
        elif field_name == "c":
            command = value
        elif field_name == "f":
            # A new file descriptor: endpoint fields belong to it.
            protocol = ""
            family = ""
            state = ""
        elif field_name == "P":
            protocol = value.upper()
        elif field_name == "t":
            family = value
        elif field_name == "T":
            if value.startswith("ST="):
                state = value[3:]
        elif field_name == "n":
            endpoint = _local_endpoint(value)
            if endpoint is None:
                continue
            address, port = endpoint
            if protocol not in ("TCP", "UDP"):
                continue
            records.append(LsofSocket(
                pid=pid,
                command=command,
                protocol=protocol,
                family=family or "IPv4",
                address=address,
                port=port,
                state=state,
            ))
    return records


def display_address(address: str, family: str = "IPv4") -> str:
    """Turn lsof's ``*`` wildcard into a predictable bind address."""
    if address in ("*", "0.0.0.0", "::", "[::]"):
        return "0.0.0.0" if family == "IPv4" else "[::]"
    if family == "IPv6":
        if address.startswith("["):
            return address
        # Strip the interface scope (fe80::1%en0 -> fe80::1) for readability.
        return f"[{_IPV6_TAG_RE.sub('', address)}]"
    return address


def _format_started(created: float | None) -> str:
    if not created:
        return ""
    try:
        return datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


def resolve_process_info(pid: int | None) -> ProcessInfo | None:
    """Best-effort process metadata for a PID; never raises on permissions."""
    if not pid or pid <= 0:
        return None
    try:
        proc = psutil.Process(pid)
        with proc.oneshot():
            name = proc.name()
            exe = proc.exe()
            username = proc.username()
            created = proc.create_time()
            cmdline = proc.cmdline()
        return ProcessInfo(
            pid=pid,
            name=name or "",
            exe=exe or "",
            username=username or "",
            started=_format_started(created),
            command=" ".join(str(part) for part in cmdline),
        )
    except (psutil.Error, OSError, ValueError):
        return None


def build_port_entries(
    records: Iterable[LsofSocket],
    *,
    info_lookup: Callable[[int | None], ProcessInfo | None] | None = None,
) -> list[PortEntry]:
    """Attach process metadata to parsed sockets and deduplicate them."""
    lookup = info_lookup or resolve_process_info
    cache: dict[int, ProcessInfo | None] = {}
    entries: list[PortEntry] = []
    seen: set[str] = set()
    for record in records:
        key = f"{record.protocol}:{record.address}:{record.port}:{record.pid}"
        if key in seen:
            continue
        seen.add(key)
        info = None
        if record.pid and record.pid > 0:
            if record.pid not in cache:
                cache[record.pid] = lookup(record.pid)
            info = cache[record.pid]
        process_name = (info.name if info and info.name else record.command) or ""
        entries.append(PortEntry(
            port=record.port,
            protocol=record.protocol,
            address=record.address,
            family=record.family,
            pid=record.pid,
            process_name=process_name,
            exe=(info.exe if info else "") or "",
            command=(info.command if info else "") or "",
            started=(info.started if info else "") or "",
            username=(info.username if info else "") or "",
            state=record.state,
        ))
    entries.sort(key=lambda entry: (
        entry.port, entry.protocol, display_address(entry.address, entry.family),
        entry.process_name.lower(), entry.pid or 0,
    ))
    return entries


# --------------------------------------------------------------------------
# psutil fallback


def _connection_endpoint(address) -> tuple[str, int] | None:
    if address is None:
        return None
    if hasattr(address, "ip"):
        ip = address.ip
        port = address.port
    else:
        try:
            ip, port = address[0], address[1]
        except (TypeError, IndexError, KeyError):
            return None
    if port is None:
        return None
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    if not 0 < port <= 65535:
        return None
    return str(ip or "*"), port


def _collect_with_psutil(include_udp: bool) -> tuple[list[PortEntry], list[str]]:
    notes: list[str] = []
    try:
        connections = psutil.net_connections(kind="inet")
    except psutil.AccessDenied as exc:
        hint = "不会自动提权" if platform_support.is_windows() else "不会自动使用 sudo"
        return [], [
            f"权限不足：无法读取端口列表（{exc}）。{hint}。"
        ]
    except (psutil.Error, OSError) as exc:
        return [], [f"读取端口失败：{exc}"]
    records: list[LsofSocket] = []
    for conn in connections:
        protocol = "TCP" if conn.type == socket.SOCK_STREAM else "UDP"
        if protocol == "TCP" and conn.status != psutil.CONN_LISTEN:
            continue
        if protocol == "UDP" and not include_udp:
            continue
        endpoint = _connection_endpoint(conn.laddr)
        if endpoint is None:
            continue
        address, port = endpoint
        records.append(LsofSocket(
            pid=conn.pid,
            command="",
            protocol=protocol,
            family="IPv6" if ":" in address else "IPv4",
            address=address,
            port=port,
            state="LISTEN" if protocol == "TCP" else "",
        ))
    return build_port_entries(records), notes


# --------------------------------------------------------------------------
# Collection


def _meaningful_stderr(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        lowered = line.lower()
        if lowered.startswith("lsof: warning") and not (
            "permission" in lowered or "operation not permitted" in lowered
        ):
            continue
        if line not in lines:
            lines.append(line)
    return lines


def _lsof_command(lsof: str, include_udp: bool) -> list[str]:
    command = [
        lsof, "+c", "0", "-nP", "-F", "pctPnT",
        "-iTCP", "-sTCP:LISTEN",
    ]
    if include_udp:
        command.append("-iUDP")
    return command


def _windows_is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _windows_port_note() -> str:
    if _windows_is_elevated():
        return (
            "当前以管理员权限运行；部分受保护系统进程的端口仍可能因 Windows "
            "权限限制不可见（不会自动提权）。"
        )
    return (
        "当前以普通权限运行，仅显示当前用户可访问的端口；"
        "以管理员身份运行可查看系统 / 其他用户的端口（不会自动提权）。"
    )


def collect_ports(
    *,
    include_udp: bool = True,
    lsof: str | None = None,
    timeout: float = 8.0,
) -> PortSnapshot:
    """Collect currently listening TCP (and optionally UDP) sockets.

    macOS tries ``lsof`` first and falls back to psutil.  Windows uses
    psutil's net_connections directly because lsof is not available.  No
    command ever runs with elevated privileges.
    """
    started = time.perf_counter()
    notes: list[str] = []
    if platform_support.is_windows():
        entries, fallback_notes = _collect_with_psutil(include_udp)
        notes.append(_windows_port_note())
        notes.extend(fallback_notes)
        missing = sum(
            1 for entry in entries
            if entry.pid and (not entry.exe or not entry.started)
        )
        if missing:
            notes.append(
                f"{missing} 个端口的进程完整路径 / 启动时间因权限不足无法读取。"
            )
        return PortSnapshot(
            entries=entries,
            notes=_dedupe(notes),
            scanned_at=time.time(),
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            source="psutil",
            include_udp=include_udp,
        )
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        notes.append(
            "当前以普通用户权限运行，仅能读取当前用户可访问的端口；"
            "系统或其他用户的端口可能未显示（不会自动使用 sudo）。"
        )

    executable = lsof or shutil.which("lsof") or "/usr/sbin/lsof"
    records: list[LsofSocket] = []
    source = "lsof"
    if not shutil.which("lsof") and not os.path.exists(executable):
        source = "psutil"
        entries, fallback_notes = _collect_with_psutil(include_udp)
        notes.extend(fallback_notes)
    else:
        try:
            completed = subprocess.run(
                _lsof_command(executable, include_udp),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            source = "psutil"
            entries, fallback_notes = _collect_with_psutil(include_udp)
            notes.append("lsof 读取超时，已回退到 psutil。")
            notes.extend(fallback_notes)
        except OSError as exc:
            source = "psutil"
            entries, fallback_notes = _collect_with_psutil(include_udp)
            notes.append(f"无法运行 lsof（{exc}），已回退到 psutil。")
            notes.extend(fallback_notes)
        else:
            stderr_lines = _meaningful_stderr(completed.stderr or "")
            if stderr_lines:
                notes.extend(stderr_lines[:3])
            records = parse_lsof_output(completed.stdout or "")
            # lsof exits with 1 when there are no matches; that is not an
            # error.  Fall back only when it produced no rows and stderr
            # suggests the data was unavailable.
            if not records and completed.returncode not in (0, 1):
                source = "psutil"
                entries, fallback_notes = _collect_with_psutil(include_udp)
                notes.append("lsof 未返回可用数据，已回退到 psutil。")
                notes.extend(fallback_notes)
            else:
                entries = build_port_entries(records) if records else []

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    missing = sum(
        1 for entry in entries
        if entry.pid and (not entry.exe or not entry.started)
    )
    if missing:
        notes.append(
            f"{missing} 个端口的进程完整路径 / 启动时间因权限不足无法读取。"
        )
    return PortSnapshot(
        entries=entries,
        notes=_dedupe(notes),
        scanned_at=time.time(),
        elapsed_ms=elapsed_ms,
        source=source,
        include_udp=include_udp,
    )


def _dedupe(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def empty_snapshot(message: str, *, include_udp: bool = True) -> PortSnapshot:
    return PortSnapshot(entries=[], notes=[message], include_udp=include_udp)


# --------------------------------------------------------------------------
# Aggregation / lookup helpers


def group_by_process(entries: Iterable[PortEntry]) -> list[ProcessPortGroup]:
    groups: dict[int | None, ProcessPortGroup] = {}
    for entry in entries:
        key = entry.pid
        if key not in groups:
            groups[key] = ProcessPortGroup(
                pid=entry.pid,
                process_name=entry.process_name,
                exe=entry.exe,
                started=entry.started,
                username=entry.username,
                command=entry.command,
                entries=[],
            )
        groups[key].entries.append(entry)
    result = list(groups.values())
    for group in result:
        group.entries.sort(key=lambda item: (
            item.port, item.protocol, display_address(item.address, item.family),
        ))
    result.sort(key=lambda group: (
        (group.process_name or "").lower(), group.pid or 0,
    ))
    return result


def lookup_port(entries: Iterable[PortEntry], port: int) -> list[PortEntry]:
    """Return every socket bound to ``port`` (TCP and UDP)."""
    return [entry for entry in entries if entry.port == port]


def ports_by_pid(entries: Iterable[PortEntry]) -> dict[int, list[PortEntry]]:
    groups = group_by_process(entries)
    return {
        group.pid: group.entries
        for group in groups
        if group.pid is not None
    }


def tcp_ports_by_pid() -> dict[int, list[str]]:
    """Convenience helper for the process monitor's port column."""
    try:
        snapshot = collect_ports(include_udp=False)
    except Exception:
        return {}
    result: dict[int, list[str]] = {}
    for entry in snapshot.entries:
        if entry.protocol != "TCP" or entry.pid is None:
            continue
        result.setdefault(entry.pid, []).append(str(entry.port))
    return {
        pid: sorted(set(ports), key=int)
        for pid, ports in result.items()
    }
