"""Platform-specific paths, labels and small UI helpers.

The application supports macOS and Windows from the same code base.  Keep
one-off platform checks close to the feature that needs them and put shared
path / wording decisions here so both platforms stay predictable.
"""

from __future__ import annotations

import os
import platform
import sys
from importlib import metadata
from pathlib import Path

APP_NAME = "AI Process Monitor"
FALLBACK_VERSION = "0.8.0"


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def platform_name() -> str:
    if is_macos():
        return "macOS"
    if is_windows():
        return "Windows"
    return platform.system() or "Desktop"


def app_version() -> str:
    """Installed package version, with a stable fallback for source runs."""
    try:
        return metadata.version("ai-process-monitor")
    except metadata.PackageNotFoundError:
        return FALLBACK_VERSION


def app_data_dir() -> Path:
    """Per-user writable data directory for history and configuration backups.

    macOS keeps the historical Application Support location.  Windows stores
    local-only data under LOCALAPPDATA so history databases and WAL files are
    not roamed between machines.
    """
    if is_windows():
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "AIProcessMonitor"
    return Path.home() / "Library" / "Application Support" / "AIProcessMonitor"


def app_db_path() -> Path:
    return app_data_dir() / "history.sqlite3"


def file_manager_name() -> str:
    if is_macos():
        return "Finder"
    if is_windows():
        return "文件资源管理器"
    return "文件管理器"


def open_folder_phrase() -> str:
    """Chinese phrase before an action inside the native file manager."""
    manager = file_manager_name()
    if is_macos():
        return f"在 {manager} 中"
    if is_windows():
        return f"在{manager}中"
    return ""


def open_folder_action_text(folder: bool = True) -> str:
    phrase = open_folder_phrase()
    if folder:
        return f"{phrase}打开此文件夹" if phrase else "打开所在文件夹"
    return f"{phrase}显示所在目录" if phrase else "打开所在目录"


def tray_name() -> str:
    return "系统托盘" if is_windows() else "菜单栏"


def shortcut_modifier() -> str:
    return "Ctrl" if is_windows() else "⌘"


def shortcut_prefix() -> str:
    return "Ctrl" if is_windows() else "⌘"


def system_warning_text() -> str:
    if is_windows():
        return (
            "注意：目标包含系统进程（由 SYSTEM、LOCAL SERVICE、NETWORK SERVICE "
            "或系统目录中的受保护账户运行）。结束它可能导致系统不稳定，"
            "且通常需要管理员权限。"
        )
    return (
        "注意：目标包含系统进程（由 root 或系统账户运行）。"
        "结束它可能导致系统不稳定，且通常需要管理员权限。"
    )


def services_title() -> str:
    if is_macos():
        return "macOS launchd 后台服务"
    if is_windows():
        return "Windows 后台服务"
    return "后台服务"


def services_hint() -> str:
    if is_macos():
        return "用户级 LaunchAgents 与系统级 LaunchDaemons · 已注册 / 运行中 / 已退出"
    if is_windows():
        return "只读 Windows 服务列表 · 运行中 / 已停止 / 已暂停 · 显示启动类型"
    return "只读后台服务列表"


def services_loading_text() -> str:
    if is_macos():
        return "正在读取 launchctl，请稍候…"
    if is_windows():
        return "正在读取 Windows 服务，请稍候…"
    return "正在读取后台服务，请稍候…"


def services_last_header() -> str:
    return "启动类型" if is_windows() else "退出状态"


def terminate_action_label(force: bool, include_children: bool = False) -> str:
    if is_windows():
        if include_children:
            return _tr("强制结束进程树" if force else "结束进程树")
        return _tr("强制结束" if force else "结束进程")
    signal_name = "SIGKILL" if force else "SIGTERM"
    if include_children:
        template = "强制结束进程树（{0}）" if force else "结束进程树（{0}）"
    else:
        template = "强制结束（{0}）" if force else "结束进程（{0}）"
    return _tr(template).format(signal_name)


def terminate_tooltip() -> str:
    if is_windows():
        return "结束该进程、强制结束或结束整个进程树（Windows 上均为直接终止）"
    return "结束该进程：SIGTERM、SIGKILL 或结束整个进程树"


def _tr(text: str) -> str:
    from .i18n import translate

    return translate(text)


def kill_warning(force: bool, include_children: bool, child_count: int) -> str:
    """Warning shown before terminating a single process / tree."""
    if is_windows():
        scope = (
            _tr("该进程及其 {0} 个子进程").format(child_count)
            if include_children else _tr("该进程")
        )
        if force:
            return _tr(
                "将立即强制结束{0}。Windows 上结束操作会直接终止进程，"
                "不会给进程优雅退出的机会；未保存的内容会丢失，此操作不可撤销。"
            ).format(scope)
        return _tr(
            "将结束{0}。Windows 上结束进程会直接终止进程，"
            "不会执行优雅清理；未保存的内容可能丢失，此操作不可撤销。"
            "如需同时结束其子进程，请选择结束进程树。"
        ).format(scope)
    signal_name = "SIGKILL" if force else "SIGTERM"
    if force:
        if include_children:
            return _tr(
                "将立即向该进程及其 {0} 个子进程发送 SIGKILL 强制结束。"
                "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
            ).format(child_count)
        return _tr(
            "将立即向该进程发送 SIGKILL 强制结束。"
            "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
        )
    if include_children:
        return _tr(
            "将向该进程及其 {0} 个子进程发送 {1} 结束信号，允许它们清理后退出。"
            "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
        ).format(child_count, signal_name)
    return _tr(
        "将向该进程发送 {0} 结束信号，允许它清理后退出。"
        "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
    ).format(signal_name)


def kill_batch_warning(
    force: bool, include_children: bool, row_count: int, child_count: int
) -> str:
    from .i18n import is_english

    if is_windows():
        scope = (
            _tr(" {0} 个进程及其 {1} 个子进程").format(row_count, child_count)
            if include_children else _tr(" {0} 个进程").format(row_count)
        )
        if is_english():
            scope = scope.lstrip()
        if force:
            return _tr(
                "将立即强制结束{0}。Windows 上结束操作会直接终止进程，"
                "未保存的内容会丢失，此操作不可撤销。"
            ).format(scope)
        return _tr(
            "将结束{0}。Windows 上结束进程会直接终止进程，"
            "不会执行优雅清理；未保存的内容可能丢失，此操作不可撤销。"
        ).format(scope)
    if force:
        if include_children:
            return _tr(
                "将立即向 {0} 个进程及其 {1} 个子进程发送 SIGKILL 强制结束。"
                "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
            ).format(row_count, child_count)
        return _tr(
            "将立即向 {0} 个进程发送 SIGKILL 强制结束。"
            "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
        ).format(row_count)
    if include_children:
        return _tr(
            "将向 {0} 个进程及其 {1} 个子进程发送 SIGTERM 结束信号，允许它们清理后退出。"
            "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
        ).format(row_count, child_count)
    return _tr(
        "将向 {0} 个进程发送 SIGTERM 结束信号，允许它们清理后退出。"
        "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
    ).format(row_count)


def shorten_home(path: str | os.PathLike[str]) -> str:
    """Replace the user's home prefix with ``~`` on any path separator."""
    text = str(path)
    try:
        home = str(Path.home()).rstrip("/\\")
    except RuntimeError:
        return text
    if not home:
        return text
    casefold = (lambda value: value.casefold()) if is_windows() else (lambda value: value)
    # Compare with one canonical separator so ``C:\Users\Me`` matches
    # ``c:/users/me/...`` even when the path text uses the other style.
    def normalize(value: str) -> str:
        return value.replace("\\", "/")

    text_norm = normalize(text)
    home_norm = normalize(home)
    if casefold(text_norm.rstrip("/")) == casefold(home_norm):
        return "~"
    if casefold(text_norm).startswith(casefold(home_norm + "/")):
        return "~" + text[len(home):]
    return text
