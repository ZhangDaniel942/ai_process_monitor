"""Read-only detection and command reference for installed AI tools.

The usage guide deliberately inspects only local paths (``PATH`` and common
install locations) and never launches a tool, executes a command or modifies
files.  Ollama is the first supported tool; adding another detector is a
matter of returning another :class:`ToolGuide` from :func:`detect_tool_guides`.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from . import platform_support
from .ollama_cache_monitor import ollama_models_dir

SUPPORTED_TOOL_NAMES: tuple[str, ...] = ("Ollama",)

_ENV_VAR_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}"
    r"|\$([A-Za-z_][A-Za-z0-9_]*)"
    r"|%([A-Za-z_][A-Za-z0-9_]*)%"
)


@dataclass(frozen=True)
class GuideLocation:
    """One install-related path shown in the guide."""

    key: str
    label: str
    path: str
    kind: str  # "file" or "directory"
    exists: bool
    openable: bool = False


@dataclass(frozen=True)
class GuideCommand:
    """One copyable shell command with UI-owned title and description."""

    key: str
    title: str
    description: str
    command: str


@dataclass(frozen=True)
class ToolGuide:
    """Display data for one installed AI tool."""

    tool_id: str
    name: str
    summary: str
    accent: str
    logo_key: str
    locations: tuple[GuideLocation, ...]
    download_commands: tuple[GuideCommand, ...]
    other_commands: tuple[GuideCommand, ...]
    notes: tuple[str, ...]


def _system_name(system: str | None) -> str:
    raw = (system or "").strip().lower()
    if raw in {"macos", "darwin", "mac"}:
        return "macos"
    if raw in {"windows", "win", "win32", "nt"}:
        return "windows"
    if raw:
        return raw
    if platform_support.is_macos():
        return "macos"
    if platform_support.is_windows():
        return "windows"
    return sys.platform.lower() or "linux"


def _expand_env_vars(value: str, env: Mapping[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2) or match.group(3)
        replacement = env.get(name)
        return match.group(0) if replacement is None else str(replacement)

    return _ENV_VAR_RE.sub(replace, value)


def _expand_user_path(value: str, home: Path) -> Path:
    expanded = value.strip()
    if expanded == "~":
        return home
    if expanded.startswith("~/") or expanded.startswith("~\\"):
        return home / expanded[2:]
    return Path(expanded).expanduser()


def _resolve_models_dir(
    explicit: str | os.PathLike[str] | None,
    *,
    env: Mapping[str, str] | None,
    home: Path,
) -> Path:
    if explicit is not None:
        return _expand_user_path(str(explicit), home)
    if env is None:
        # Match the Ollama cache tab exactly in normal runtime use, including
        # the standard environment-variable and ``~`` expansions.
        return ollama_models_dir()
    raw = str(env.get("OLLAMA_MODELS") or "").strip()
    if raw:
        return _expand_user_path(_expand_env_vars(raw, env), home)
    return home / ".ollama" / "models"


def _default_ollama_candidates(
    home: Path, env: Mapping[str, str], system: str
) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if system == "macos":
        candidates.extend([
            home / "Applications" / "Ollama.app" / "Contents" / "Resources" / "ollama",
            Path("/Applications") / "Ollama.app" / "Contents" / "Resources" / "ollama",
            home / ".local" / "bin" / "ollama",
            Path("/opt/homebrew/bin/ollama"),
            Path("/usr/local/bin/ollama"),
        ])
    elif system == "windows":
        local_app_data = (env.get("LOCALAPPDATA") or "").strip()
        if local_app_data:
            local_root = _expand_user_path(local_app_data, home)
        else:
            local_root = home / "AppData" / "Local"
        candidates.append(
            local_root / "Programs" / "Ollama" / "ollama.exe"
        )
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            base = (env.get(variable) or "").strip()
            if base:
                candidates.append(_expand_user_path(base, home) / "Ollama" / "ollama.exe")
        candidates.append(home / ".local" / "bin" / "ollama.exe")
    else:
        candidates.extend([
            home / ".local" / "bin" / "ollama",
            Path("/usr/local/bin/ollama"),
            Path("/usr/bin/ollama"),
        ])
    return tuple(candidates)


def _first_file(
    which: Callable[[str], str | None],
    candidate_paths: Sequence[str | os.PathLike[str]],
    system: str,
) -> Path | None:
    found: list[str | os.PathLike[str]] = []
    for command in (("ollama", "ollama.exe") if system == "windows" else ("ollama",)):
        try:
            resolved = which(command)
        except Exception:
            resolved = None
        if resolved:
            found.append(resolved)
    found.extend(candidate_paths)

    seen: set[str] = set()
    for raw in found:
        try:
            path = Path(raw).expanduser()
            key = os.path.normcase(os.path.abspath(str(path)))
        except (OSError, TypeError, ValueError):
            continue
        if key in seen:
            continue
        seen.add(key)
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def _ollama_app_location(
    executable: Path, system: str
) -> tuple[str, Path] | None:
    if system == "macos":
        roots: list[Path] = [executable]
        try:
            roots.append(executable.resolve(strict=False))
        except OSError:
            pass
        for root in roots:
            try:
                parents = (root, *root.parents)
            except OSError:
                continue
            for parent in parents:
                if parent.name == "Ollama.app":
                    try:
                        if parent.is_dir():
                            return "应用位置", parent
                    except OSError:
                        pass
                    break
    elif system == "windows":
        parent = executable.parent
        try:
            if parent.name.casefold() == "ollama" and parent.is_dir():
                return "安装目录", parent
            if (parent / "ollama app.exe").is_file():
                return "安装目录", parent
        except OSError:
            pass
    return None


def _ollama_commands() -> tuple[
    tuple[GuideCommand, ...], tuple[GuideCommand, ...]
]:
    download_commands = (
        GuideCommand(
            key="pull",
            title="下载模型",
            description=(
                "从 Ollama 模型库拉取模型到本地；将 llama3.2 替换为需要的模型名，"
                "例如 qwen3 或 deepseek-r1。"
            ),
            command="ollama pull llama3.2",
        ),
        GuideCommand(
            key="run",
            title="下载并运行模型",
            description=(
                "如果本地还没有该模型，会先自动下载，然后进入交互式对话；"
                "使用 /bye 退出。"
            ),
            command="ollama run llama3.2",
        ),
    )
    other_commands = (
        GuideCommand(
            key="list",
            title="查看已下载模型",
            description="列出本地已下载的模型、标签与占用空间。",
            command="ollama list",
        ),
        GuideCommand(
            key="ps",
            title="查看运行中的模型",
            description="查看当前已加载到内存中的模型及其资源占用。",
            command="ollama ps",
        ),
        GuideCommand(
            key="show",
            title="查看模型信息",
            description="查看指定模型的参数、模板、量化等详细信息。",
            command="ollama show llama3.2",
        ),
        GuideCommand(
            key="rm",
            title="删除模型",
            description="从本地删除指定模型，释放磁盘空间。",
            command="ollama rm llama3.2",
        ),
        GuideCommand(
            key="serve",
            title="启动本地服务",
            description="手动启动 Ollama 本地 API 服务（默认监听 127.0.0.1:11434）。",
            command="ollama serve",
        ),
        GuideCommand(
            key="version",
            title="查看版本",
            description="查看当前安装的 Ollama 版本。",
            command="ollama --version",
        ),
    )
    return download_commands, other_commands


def _build_ollama_guide(
    executable: Path,
    *,
    home: Path,
    env: Mapping[str, str] | None,
    models_dir: str | os.PathLike[str] | None,
    system: str,
) -> ToolGuide:
    models_path = _resolve_models_dir(models_dir, env=env, home=home)
    try:
        executable_openable = executable.parent.is_dir()
    except OSError:
        executable_openable = False
    locations: list[GuideLocation] = [
        GuideLocation(
            key="executable",
            label="可执行文件",
            path=str(executable),
            kind="file",
            exists=True,
            openable=executable_openable,
        )
    ]
    app_location = _ollama_app_location(executable, system)
    if app_location is not None:
        label, app_path = app_location
        try:
            app_openable = app_path.is_dir()
        except OSError:
            app_openable = False
        locations.append(
            GuideLocation(
                key="app",
                label=label,
                path=str(app_path),
                kind="directory",
                exists=app_openable,
                openable=app_openable,
            )
        )
    try:
        models_exists = models_path.is_dir()
    except OSError:
        models_exists = False
    locations.append(
        GuideLocation(
            key="models",
            label="模型目录",
            path=str(models_path),
            kind="directory",
            exists=models_exists,
            openable=models_exists,
        )
    )

    download_commands, other_commands = _ollama_commands()
    return ToolGuide(
        tool_id="ollama",
        name="Ollama",
        summary=(
            "本地运行与管理大语言模型的开源工具，支持模型下载、运行、查看与删除。"
        ),
        accent="blue",
        logo_key="ollama",
        locations=tuple(locations),
        download_commands=download_commands,
        other_commands=other_commands,
        notes=(
            "示例中的 llama3.2 可替换为任意本地或 Ollama 模型库中的模型名。",
            "模型目录来自 OLLAMA_MODELS 环境变量；未设置时默认为 ~/.ollama/models。",
        ),
    )


def detect_tool_guides(
    *,
    home: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    system: str | None = None,
    models_dir: str | os.PathLike[str] | None = None,
    candidate_paths: Sequence[str | os.PathLike[str]] | None = None,
) -> list[ToolGuide]:
    """Return guides for installed AI tools without executing anything.

    Optional overrides exist primarily for isolated tests; normal callers use
    the current process environment, ``PATH`` lookup and platform defaults.
    """
    home_path = Path(home).expanduser() if home is not None else Path.home()
    env_map: Mapping[str, str] = os.environ if env is None else env
    which_fn = shutil.which if which is None else which
    system_name = _system_name(system)
    if candidate_paths is None:
        candidates: Sequence[str | os.PathLike[str]] = _default_ollama_candidates(
            home_path, env_map, system_name
        )
    else:
        candidates = candidate_paths

    executable = _first_file(which_fn, candidates, system_name)
    if executable is None:
        return []
    return [
        _build_ollama_guide(
            executable,
            home=home_path,
            env=env,
            models_dir=models_dir,
            system=system_name,
        )
    ]
