"""Read-only detection and command reference for installed AI tools.

The usage guide deliberately inspects only local paths (``PATH`` and common
install locations) and never launches a tool, executes a command or modifies
files.  Every tool is described by a small static specification; detection
only checks whether its CLI executable and/or desktop application exists and
resolves known configuration locations.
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
class GuideCommandSection:
    """A titled group of copyable commands."""

    title: str
    commands: tuple[GuideCommand, ...]


@dataclass(frozen=True)
class ToolGuide:
    """Display data for one installed AI tool."""

    tool_id: str
    name: str
    summary: str
    accent: str
    logo_key: str
    locations: tuple[GuideLocation, ...]
    command_sections: tuple[GuideCommandSection, ...]
    notes: tuple[str, ...]

    def _commands_in(self, title: str) -> tuple[GuideCommand, ...]:
        for section in self.command_sections:
            if section.title == title:
                return section.commands
        return ()

    @property
    def download_commands(self) -> tuple[GuideCommand, ...]:
        """Backward-compatible alias for the model download section."""
        return self._commands_in("模型下载命令")

    @property
    def other_commands(self) -> tuple[GuideCommand, ...]:
        """Backward-compatible alias for the common commands section."""
        return self._commands_in("其他常用命令")


# ------------------------------------------------------------------ helpers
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


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _env_dir(
    env: Mapping[str, str],
    name: str,
    home: Path,
    *default_parts: str,
) -> Path:
    raw = str(env.get(name) or "").strip()
    if raw:
        return _expand_user_path(_expand_env_vars(raw, env), home)
    return home.joinpath(*default_parts)


def _directory_location(key: str, label: str, path: Path) -> GuideLocation:
    exists = _is_dir(path)
    return GuideLocation(
        key=key,
        label=label,
        path=str(path),
        kind="directory",
        exists=exists,
        openable=exists,
    )


def _file_location(key: str, label: str, path: Path) -> GuideLocation:
    exists = _is_file(path)
    return GuideLocation(
        key=key,
        label=label,
        path=str(path),
        kind="file",
        exists=exists,
        openable=exists and _is_dir(path.parent),
    )


def _make_locations(
    raw_locations: Sequence[tuple[str, str, Path, str]],
) -> tuple[GuideLocation, ...]:
    result: list[GuideLocation] = []
    for key, label, path, kind in raw_locations:
        if kind == "file":
            result.append(_file_location(key, label, path))
        else:
            result.append(_directory_location(key, label, path))
    return tuple(result)


def _expand_command_name(executable: Path, aliases: Sequence[str]) -> str:
    name = executable.name.casefold()
    for suffix in (".exe", ".cmd", ".bat", ".ps1", ".js", ".mjs"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    for alias in aliases:
        if name == alias.casefold():
            return alias
    return aliases[0] if aliases else executable.stem


def _which_names(aliases: Sequence[str], system: str) -> tuple[str, ...]:
    names: list[str] = []
    for alias in aliases:
        variants = [alias]
        if system == "windows":
            variants.extend(f"{alias}{suffix}" for suffix in (".exe", ".cmd", ".bat"))
        for variant in variants:
            if variant not in names:
                names.append(variant)
    return tuple(names)


def _find_executable(
    aliases: Sequence[str],
    which: Callable[[str], str | None],
    candidate_paths: Sequence[str | os.PathLike[str]],
    system: str,
) -> Path | None:
    found: list[str | os.PathLike[str]] = []
    for command in _which_names(aliases, system):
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
        if _is_file(path):
            return path
    return None


def _glob_bin_directories(home: Path) -> list[Path]:
    """Return common version-manager bin directories under an injected home."""
    patterns = (
        ".nvm/versions/node/*/bin",
        ".fnm/node-versions/*/installation/bin",
        ".asdf/installs/nodejs/*/bin",
        ".local/share/mise/installs/node/*/bin",
        ".volta/tools/image/node/*/bin",
    )
    directories: list[Path] = []
    for pattern in patterns:
        try:
            matches = sorted(path for path in home.glob(pattern) if _is_dir(path))
        except OSError:
            matches = []
        directories.extend(matches)
    return directories


def _default_cli_candidates(
    aliases: Sequence[str],
    home: Path,
    env: Mapping[str, str],
    system: str,
) -> tuple[Path, ...]:
    if not aliases:
        return ()
    shared_home_dirs = [
        home / ".local" / "bin",
        home / ".bun" / "bin",
        home / ".opencode" / "bin",
        home / ".kimi-code" / "bin",
        home / ".lmstudio" / "bin",
        home / ".openclaw" / "bin",
    ]
    if system == "windows":
        appdata = _env_dir(env, "APPDATA", home, "AppData", "Roaming")
        directories = [appdata / "npm", *shared_home_dirs]
        names = [
            variant
            for alias in aliases
            for variant in (alias, f"{alias}.exe", f"{alias}.cmd", f"{alias}.bat")
        ]
    else:
        directories = [
            *shared_home_dirs,
            home / ".npm-global" / "bin",
            home / ".npm-packages" / "bin",
            home / ".volta" / "bin",
            home / ".asdf" / "shims",
            home / ".local" / "share" / "pnpm",
            home / ".cargo" / "bin",
            *_glob_bin_directories(home),
        ]
        if system == "macos":
            directories.extend((
                home / "Library" / "pnpm",
                Path("/opt/homebrew/bin"),
                Path("/opt/local/bin"),
            ))
        directories.extend((Path("/usr/local/bin"), Path("/usr/bin")))
        names = list(aliases)
    return tuple(directory / name for directory in directories for name in names)


def _default_app_candidates(
    spec: "_ToolSpec",
    home: Path,
    env: Mapping[str, str],
    system: str,
) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if system == "macos" and spec.mac_app:
        candidates.extend((
            home / "Applications" / f"{spec.mac_app}.app",
            Path("/Applications") / f"{spec.mac_app}.app",
        ))
    elif system == "windows":
        bases = {
            "LOCALAPPDATA": _env_dir(env, "LOCALAPPDATA", home, "AppData", "Local"),
            "APPDATA": _env_dir(env, "APPDATA", home, "AppData", "Roaming"),
            "ProgramFiles": _env_dir(env, "ProgramFiles", home, "Program Files"),
        }
        for base_name, parts in spec.windows_apps:
            base = bases.get(base_name)
            if base is not None:
                candidates.append(base.joinpath(*parts))
    return tuple(candidates)


def _extract_app_location(
    executable: Path | None,
    spec: "_ToolSpec",
    home: Path,
    env: Mapping[str, str],
    system: str,
    app_overrides: Sequence[str | os.PathLike[str]] | None,
) -> tuple[Path, str] | None:
    """Return ``(path, label)`` for a detected desktop application."""
    if app_overrides is not None:
        for raw in app_overrides:
            try:
                path = _expand_user_path(str(raw), home)
            except (OSError, TypeError, ValueError):
                continue
            if _is_dir(path):
                return path, ("应用位置" if system == "macos" else "安装目录")
            if _is_file(path) and _is_dir(path.parent):
                return path.parent, "安装目录"
        return None

    for candidate in _default_app_candidates(spec, home, env, system):
        if _is_dir(candidate):
            return candidate, ("应用位置" if system == "macos" else "安装目录")
        if _is_file(candidate) and _is_dir(candidate.parent):
            return candidate.parent, "安装目录"

    if system == "macos" and spec.mac_app and executable is not None:
        roots = [executable]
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
                if parent.name == f"{spec.mac_app}.app" and _is_dir(parent):
                    return parent, "应用位置"
    return None


# ------------------------------------------------------------ tool registry
def _cmd(key: str, title: str, description: str, command: str) -> GuideCommand:
    return GuideCommand(key, title, description, command)


def _section(title: str, *commands: GuideCommand) -> GuideCommandSection:
    return GuideCommandSection(title, tuple(commands))


def _raw_dir(key: str, label: str, path: Path) -> tuple[str, str, Path, str]:
    return (key, label, path, "directory")


def _raw_file(key: str, label: str, path: Path) -> tuple[str, str, Path, str]:
    return (key, label, path, "file")


def _location_spec(
    function: Callable[
        [Path, Mapping[str, str], str, Path | None],
        tuple[tuple[str, str, Path, str], ...],
    ],
) -> Callable[
    [Path, Mapping[str, str], str, Path | None],
    tuple[tuple[str, str, Path, str], ...],
]:
    return function


@dataclass(frozen=True)
class _ToolSpec:
    tool_id: str
    name: str
    summary: str
    accent: str
    logo_key: str
    aliases: tuple[str, ...] = ()
    mac_app: str = ""
    windows_apps: tuple[tuple[str, tuple[str, ...]], ...] = ()
    extra_locations: Callable[
        [Path, Mapping[str, str], str, Path | None],
        tuple[tuple[str, str, Path, str], ...],
    ] | None = None
    commands: Callable[
        [str | None, str, bool, bool],
        tuple[GuideCommandSection, ...],
    ] | None = None
    notes: tuple[str, ...] = ()


# ---- location helpers ------------------------------------------------------
def _aider_locations(home, env, system, _executable):
    return (_raw_file("config", "配置文件", home / ".aider.conf.yml"),)


def _antigravity_locations(home, env, system, _executable):
    return (_raw_dir("config", "配置目录", home / ".gemini" / "antigravity-cli"),)


def _chatgpt_locations(home, env, system, _executable):
    if system == "macos":
        path = home / "Library" / "Application Support" / "com.openai.chat"
    elif system == "windows":
        path = _env_dir(env, "APPDATA", home, "AppData", "Roaming") / "ChatGPT"
    else:
        path = home / ".config" / "ChatGPT"
    return (_raw_dir("config", "配置目录", path),)


def _claude_code_locations(home, env, system, _executable):
    path = _env_dir(env, "CLAUDE_CONFIG_DIR", home, ".claude")
    return (_raw_dir("config", "配置目录", path),)


def _claude_desktop_locations(home, env, system, _executable):
    if system == "macos":
        path = home / "Library" / "Application Support" / "Claude"
    elif system == "windows":
        path = _env_dir(env, "APPDATA", home, "AppData", "Roaming") / "Claude"
    else:
        path = home / ".config" / "Claude"
    return (_raw_dir("config", "配置目录", path),)


def _codex_locations(home, env, system, _executable):
    path = _env_dir(env, "CODEX_HOME", home, ".codex")
    return (_raw_dir("config", "配置目录", path),)


def _cursor_locations(home, env, system, _executable):
    return (_raw_dir("config", "配置目录", home / ".cursor"),)


def _deepseek_harness_locations(home, env, system, _executable):
    path = _env_dir(env, "DSH_HOME", home, ".dsh")
    return (_raw_dir("config", "配置目录", path),)


def _gemini_cli_locations(home, env, system, _executable):
    return (_raw_dir("config", "配置目录", home / ".gemini"),)


def _gemini_desktop_locations(home, env, system, _executable):
    if system == "macos":
        path = home / "Library" / "Application Support" / "com.google.GeminiMacOS"
    elif system == "windows":
        path = _env_dir(env, "APPDATA", home, "AppData", "Roaming") / "Google" / "Gemini"
    else:
        path = home / ".config" / "Gemini"
    return (_raw_dir("config", "配置目录", path),)


def _copilot_locations(home, env, system, _executable):
    return (_raw_dir("config", "配置目录", home / ".copilot"),)


def _hermes_locations(home, env, system, _executable):
    path = _env_dir(env, "HERMES_HOME", home, ".hermes")
    return (_raw_dir("config", "配置目录", path),)


def _kimi_locations(home, env, system, _executable):
    path = _env_dir(env, "KIMI_CODE_HOME", home, ".kimi-code")
    return (_raw_dir("config", "配置目录", path),)


def _lm_studio_locations(home, env, system, _executable):
    root = home / ".lmstudio"
    return (
        _raw_dir("config", "配置目录", root),
        _raw_dir("models", "模型目录", root / "models"),
    )


def _ollama_locations(home, env, system, _executable):  # handled separately
    return ()


def _openclaw_locations(home, env, system, _executable):
    path = _env_dir(env, "OPENCLAW_STATE_DIR", home, ".openclaw")
    return (_raw_dir("config", "配置目录", path),)


def _opencode_locations(home, env, system, _executable):
    if system == "windows":
        path = _env_dir(env, "APPDATA", home, "AppData", "Roaming") / "opencode"
    else:
        config_home = _env_dir(env, "XDG_CONFIG_HOME", home, ".config")
        path = config_home / "opencode"
    return (_raw_dir("config", "配置目录", path),)


def _pi_locations(home, env, system, _executable):
    path = _env_dir(env, "PI_CODING_AGENT_DIR", home, ".pi", "agent")
    return (_raw_dir("config", "配置目录", path),)


def _qoder_locations(home, env, system, executable):
    name = executable.name.casefold() if executable is not None else ""
    folder = ".qoder-cn" if "qoderclicn" in name else ".qoder"
    return (_raw_dir("config", "配置目录", home / folder),)


def _windsurf_locations(home, env, system, _executable):
    return (_raw_dir("config", "配置目录", home / ".codeium" / "windsurf"),)


# ---- command factories -----------------------------------------------------
def _script_install(
    system: str,
    *,
    key: str,
    mac_linux_command: str,
    windows_command: str,
    mac_linux_title: str,
    windows_title: str,
    mac_linux_description: str,
    windows_description: str,
) -> GuideCommand:
    if system == "windows":
        return _cmd(key, windows_title, windows_description, windows_command)
    return _cmd(key, mac_linux_title, mac_linux_description, mac_linux_command)


def _aider_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    return (
        _section(
            "安装与更新命令",
            _cmd(
                "install_helper", "安装 Aider 安装器",
                "使用 pip 安装官方 aider-install 工具。",
                "python -m pip install aider-install",
            ),
            _cmd(
                "install", "安装 Aider",
                "运行安装器，获取并安装 Aider 及隔离环境。",
                "aider-install",
            ),
            _cmd(
                "update", "使用 pip 更新",
                "如果 Aider 通过 pip 安装，可用此命令升级到最新版。",
                "python -m pip install -U aider-chat",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", f"{command}"),
            _cmd(
                "message", "单次问答",
                "以非交互方式发送一次任务并退出。",
                f'{command} --message "explain this project"',
            ),
            _cmd("version", "查看版本", "查看版本。", f"{command} --version"),
        ),
    )


def _antigravity_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "agy"
    return (
        _section(
            "安装与更新命令",
            _script_install(
                system,
                key="install",
                mac_linux_command=(
                    "curl -fsSL https://antigravity.google/cli/install.sh | bash"
                ),
                windows_command=(
                    "irm https://antigravity.google/cli/install.ps1 | iex"
                ),
                mac_linux_title="官方脚本安装",
                windows_title="官方脚本安装（PowerShell）",
                mac_linux_description="通过官方脚本安装或重新安装 Antigravity CLI。",
                windows_description="通过官方 PowerShell 脚本安装或重新安装 Antigravity CLI。",
            ),
            _cmd(
                "update", "更新 Antigravity CLI",
                "运行 Antigravity CLI 内置更新命令。", f"{tool} update",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动 Antigravity CLI", "启动 agy 命令行代理。", tool),
            _cmd(
                "continue", "继续最近会话", "继续最近一次会话。",
                f"{tool} -c",
            ),
            _cmd(
                "print", "非交互模式",
                "以非交互模式执行一次提示词。",
                f'{tool} -p "explain this project"',
            ),
            _cmd("models", "列出可用模型", "列出当前账号可用的模型。", f"{tool} models"),
            _cmd(
                "login", "查看登录状态",
                "检查是否已登录 Antigravity 账号。", f"{tool} login --status",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _no_commands(command, system, has_executable, has_app):
    return ()


def _claude_code_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "claude"
    return (
        _section(
            "安装与更新命令",
            _script_install(
                system,
                key="install",
                mac_linux_command="curl -fsSL https://claude.ai/install.sh | bash",
                windows_command="irm https://claude.ai/install.ps1 | iex",
                mac_linux_title="官方脚本安装",
                windows_title="官方脚本安装（PowerShell）",
                mac_linux_description="通过官方脚本安装或重新安装 Claude Code。",
                windows_description="通过官方 PowerShell 脚本安装或重新安装 Claude Code。",
            ),
            _cmd(
                "update", "更新 Claude Code",
                "检查并安装可用更新；通过包管理器安装时可能交由包管理器处理。",
                f"{tool} update",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "continue", "继续最近会话", "继续最近一次会话。",
                f"{tool} -c",
            ),
            _cmd(
                "print", "非交互模式",
                "以非交互模式执行一次提示词。",
                f'{tool} -p "explain this project"',
            ),
            _cmd("mcp", "查看 MCP 服务", "查看 MCP 服务。", f"{tool} mcp list"),
            _cmd(
                "doctor", "检查健康状态",
                "检查安装与运行健康状况。", f"{tool} doctor",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _codex_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "codex"
    return (
        _section(
            "安装与更新命令",
            _script_install(
                system,
                key="install",
                mac_linux_command="curl -fsSL https://chatgpt.com/codex/install.sh | sh",
                windows_command=(
                    'powershell -ExecutionPolicy ByPass -c '
                    '"irm https://chatgpt.com/codex/install.ps1 | iex"'
                ),
                mac_linux_title="官方脚本安装",
                windows_title="官方脚本安装（PowerShell）",
                mac_linux_description="通过官方脚本安装或重新安装 Codex CLI。",
                windows_description="通过官方 PowerShell 脚本安装或重新安装 Codex CLI。",
            ),
            _cmd(
                "npm", "使用 npm 安装或更新",
                "通过 npm 全局安装或更新到最新版本。",
                "npm install -g @openai/codex",
            ),
            _cmd(
                "update", "更新 Codex",
                "运行 Codex 内置更新命令。", f"{tool} update",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "exec", "非交互执行",
                "以非交互模式执行一次提示词。",
                f'{tool} exec "explain this project"',
            ),
            _cmd("resume", "恢复最近会话", "恢复最近一次会话。", f"{tool} resume"),
            _cmd("login", "登录账号", "登录或管理账号状态。", f"{tool} login"),
            _cmd("mcp", "查看 MCP 服务", "查看 MCP 服务。", f"{tool} mcp list"),
            _cmd(
                "doctor", "检查健康状态",
                "检查安装与运行健康状况。", f"{tool} doctor",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _cursor_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "cursor"
    return (
        _section(
            "常用命令",
            _cmd(
                "open", "打开项目",
                "在当前目录打开 Cursor 编辑器。", f"{tool} .",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _deepseek_harness_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "dsh"
    return (
        _section(
            "启动命令",
            _cmd(
                "web", "启动 Web 界面",
                "使用 web profile 启动 DeepSeek Harness。", f"{tool} web",
            ),
            _cmd(
                "tui", "启动终端界面",
                "使用 tui profile 启动终端界面。", f"{tool} tui",
            ),
            _cmd(
                "headless", "单次 headless 执行",
                "以 headless profile 执行一次任务并退出。",
                f'{tool} headless "explain this project"',
            ),
        ),
        _section(
            "其他常用命令",
            _cmd(
                "web_help", "查看 Web profile 参数",
                "查看 web profile 可用的启动参数。", f"{tool} web --help",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _gemini_cli_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "gemini"
    primary = [
        _cmd(
            "npm", "使用 npm 安装或更新",
            "通过 npm 全局安装或更新到最新版本。",
            "npm install -g @google/gemini-cli@latest",
        )
    ]
    if system != "windows":
        primary.append(
            _cmd(
                "brew", "使用 Homebrew 安装",
                "在 macOS 或 Linux 上通过 Homebrew 安装，已安装时可运行 brew upgrade gemini-cli 更新。",
                "brew install gemini-cli",
            )
        )
    return (
        GuideCommandSection("安装与更新命令", tuple(primary)),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "print", "非交互模式",
                "以非交互模式执行一次提示词。",
                f'{tool} -p "explain this project"',
            ),
            _cmd(
                "resume", "恢复最近会话", "恢复最近一次会话。",
                f"{tool} -r latest",
            ),
            _cmd(
                "sessions", "列出历史会话", "列出历史会话。",
                f"{tool} --list-sessions",
            ),
            _cmd(
                "models", "查看可用模型", "查看可用模型。",
                f"{tool} --list-models",
            ),
            _cmd("mcp", "查看 MCP 服务", "查看 MCP 服务。", f"{tool} mcp list"),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _copilot_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "copilot"
    install = _script_install(
        system,
        key="install",
        mac_linux_command="curl -fsSL https://gh.io/copilot-install | bash",
        windows_command="winget install GitHub.Copilot",
        mac_linux_title="官方脚本安装",
        windows_title="使用 WinGet 安装",
        mac_linux_description="通过官方脚本安装或重新安装 GitHub Copilot CLI。",
        windows_description="通过 WinGet 安装 GitHub Copilot CLI。",
    )
    return (
        _section(
            "安装与更新命令",
            install,
            _cmd(
                "npm", "使用 npm 安装或更新",
                "通过 npm 全局安装或更新到最新版本。",
                "npm install -g @github/copilot",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _hermes_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "hermes"
    return (
        _section(
            "安装与更新命令",
            _script_install(
                system,
                key="install",
                mac_linux_command="curl -fsSL https://hermesagent.com/install.sh | bash",
                windows_command="iex (irm https://hermesagent.com/install.ps1)",
                mac_linux_title="官方脚本安装",
                windows_title="官方脚本安装（PowerShell）",
                mac_linux_description="通过官方脚本安装或重新安装 Hermes Agent。",
                windows_description="通过官方 PowerShell 脚本安装或重新安装 Hermes Agent。",
            ),
            _cmd(
                "update", "更新 Hermes Agent",
                "按当前安装方式拉取更新并重新安装依赖。", f"{tool} update",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "setup", "运行配置向导",
                "进入交互式向导配置模型、工具与消息渠道。", f"{tool} setup",
            ),
            _cmd("status", "查看组件状态", "查看各组件与运行状态。", f"{tool} status"),
            _cmd("model", "选择默认模型", "选择默认模型与提供商。", f"{tool} model"),
            _cmd(
                "doctor", "检查健康状态",
                "检查配置与依赖。", f"{tool} doctor",
            ),
            _cmd(
                "config", "查看当前配置",
                "查看当前生效的 Hermes Agent 配置。", f"{tool} config show",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _kimi_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "kimi"
    return (
        _section(
            "安装与更新命令",
            _script_install(
                system,
                key="install",
                mac_linux_command="curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash",
                windows_command="irm https://code.kimi.com/kimi-code/install.ps1 | iex",
                mac_linux_title="官方脚本安装",
                windows_title="官方脚本安装（PowerShell）",
                mac_linux_description="通过官方脚本安装或重新安装 Kimi Code CLI。",
                windows_description="通过官方 PowerShell 脚本安装或重新安装 Kimi Code CLI。",
            ),
            _cmd(
                "npm", "使用 npm 安装或更新",
                "通过 npm 全局安装或更新到最新版本。",
                "npm install -g @moonshot-ai/kimi-code",
            ),
            _cmd(
                "upgrade", "更新 Kimi Code",
                "检查当前安装方式并选择可用更新。", f"{tool} upgrade",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "print", "非交互模式",
                "以非交互模式执行一次提示词。",
                f'{tool} -p "explain this project"',
            ),
            _cmd(
                "continue", "继续最近会话", "继续最近一次会话。",
                f"{tool} -c",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _lm_studio_commands(command, system, has_executable, has_app):
    tool = command or "lms"
    install_cli = _cmd(
        "install_cli", "安装命令行工具",
        "如果找不到 lms 命令，可通过此命令将 LM Studio CLI 加入 PATH。",
        "npx lmstudio install-cli",
    )
    if not has_executable:
        return (_section("其他常用命令", install_cli),)
    return (
        _section(
            "常用模型命令",
            _cmd(
                "list", "查看已下载模型",
                "列出 LM Studio 中已下载的模型。", f"{tool} ls",
            ),
            _cmd(
                "ps", "查看已加载模型",
                "列出当前已加载到内存中的模型。", f"{tool} ps",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd(
                "server_start", "启动本地服务",
                "启动 LM Studio 本地 API 服务。", f"{tool} server start",
            ),
            _cmd(
                "server_stop", "停止本地服务",
                "停止 LM Studio 本地 API 服务。", f"{tool} server stop",
            ),
            _cmd(
                "status", "查看服务状态",
                "查看 LM Studio 本地 API 服务是否正在运行。",
                f"{tool} server status",
            ),
            install_cli,
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _openclaw_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "openclaw"
    return (
        _section(
            "安装与更新命令",
            _script_install(
                system,
                key="install",
                mac_linux_command="curl -fsSL https://openclaw.ai/install.sh | bash",
                windows_command="iwr -useb https://openclaw.ai/install.ps1 | iex",
                mac_linux_title="官方脚本安装",
                windows_title="官方脚本安装（PowerShell）",
                mac_linux_description="通过官方脚本安装或重新安装 OpenClaw。",
                windows_description="通过官方 PowerShell 脚本安装或重新安装 OpenClaw。",
            ),
            _cmd(
                "npm", "使用 npm 安装或更新",
                "通过 npm 全局安装或更新到最新版本。",
                "npm install -g openclaw@latest --allow-scripts=openclaw",
            ),
            _cmd(
                "update", "更新 OpenClaw",
                "检查并更新 OpenClaw；可通过 --channel 切换发布渠道。",
                f"{tool} update",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd(
                "onboard", "初始化并安装后台服务",
                "运行引导流程并安装 OpenClaw Gateway 后台服务。",
                f"{tool} onboard --install-daemon",
            ),
            _cmd(
                "gateway", "查看 Gateway 状态",
                "查看 OpenClaw Gateway 的运行状态。", f"{tool} gateway status",
            ),
            _cmd(
                "dashboard", "打开控制面板",
                "打开 OpenClaw 的 Control UI。", f"{tool} dashboard",
            ),
            _cmd(
                "doctor", "检查健康状态",
                "检查 OpenClaw 配置、依赖与运行环境。", f"{tool} doctor",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _opencode_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "opencode"
    primary: list[GuideCommand] = []
    if system != "windows":
        primary.append(
            _cmd(
                "install", "官方脚本安装",
                "通过官方脚本安装或重新安装 OpenCode。",
                "curl -fsSL https://opencode.ai/v2/install | bash",
            )
        )
    primary.extend((
        _cmd(
            "npm", "使用 npm 安装或更新",
            "通过 npm 全局安装或更新到最新版本。",
            "npm i -g @opencode/cli@latest",
        ),
        _cmd(
            "upgrade", "更新 OpenCode",
            "运行 OpenCode 内置更新命令。", f"{tool} upgrade",
        ),
    ))
    return (
        GuideCommandSection("安装与更新命令", tuple(primary)),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "continue", "继续最近会话", "继续最近一次会话。",
                f"{tool} -c",
            ),
            _cmd(
                "run", "非交互运行",
                "以非交互模式执行一次提示词。",
                f'{tool} run "explain this project"',
            ),
            _cmd(
                "models", "查看可用模型", "查看可用模型。", f"{tool} models",
            ),
            _cmd(
                "auth", "查看已配置凭据",
                "列出 OpenCode 已配置的登录与集成凭据。",
                f"{tool} auth list",
            ),
            _cmd("mcp", "查看 MCP 服务", "查看 MCP 服务。", f"{tool} mcp list"),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _pi_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "pi"
    install = _script_install(
        system,
        key="install",
        mac_linux_command="curl -fsSL https://pi.dev/install.sh | sh",
        windows_command='powershell -c "irm https://pi.dev/install.ps1 | iex"',
        mac_linux_title="官方脚本安装",
        windows_title="官方脚本安装（PowerShell）",
        mac_linux_description="通过官方脚本安装或重新安装 Pi。",
        windows_description="通过官方 PowerShell 脚本安装或重新安装 Pi。",
    )
    return (
        _section(
            "安装与更新命令",
            install,
            _cmd(
                "npm", "使用 npm 安装或更新",
                "通过 npm 全局安装或更新到最新版本。",
                "npm install -g --ignore-scripts @earendil-works/pi-coding-agent",
            ),
            _cmd("update", "更新 Pi", "更新 Pi 本体到最新版本。", f"{tool} update"),
            _cmd(
                "update_all", "更新 Pi 与扩展",
                "同时更新 Pi 本体与已安装的扩展。",
                f"{tool} update --all",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "print", "非交互模式",
                "以非交互模式执行一次提示词。",
                f'{tool} -p "explain this project"',
            ),
            _cmd(
                "continue", "继续最近会话", "继续最近一次会话。",
                f"{tool} -c",
            ),
            _cmd(
                "auth", "检查登录状态",
                "检查指定模型提供商的凭据是否可用（示例提供商为 anthropic，可替换）。",
                f"{tool} auth check --provider anthropic",
            ),
            _cmd(
                "models", "列出可用模型", "查看可用模型。",
                f"{tool} --list-models",
            ),
            _cmd("mcp", "查看 MCP 服务", "查看 MCP 服务。", f"{tool} mcp list"),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _qoder_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "qoder"
    return (
        _section(
            "安装与更新命令",
            _cmd(
                "npm", "使用 npm 安装或更新",
                "通过 npm 全局安装或更新国际版 Qoder CLI。",
                "npm install -g @qoder-ai/qodercli",
            ),
            _cmd(
                "update", "更新 Qoder CLI",
                "检查并安装 Qoder CLI 更新。", f"{tool} update",
            ),
        ),
        _section(
            "其他常用命令",
            _cmd("start", "启动交互式会话", "启动交互式会话。", tool),
            _cmd(
                "continue", "继续最近会话", "继续最近一次会话。",
                f"{tool} -c",
            ),
            _cmd(
                "print", "非交互模式",
                "以非交互模式执行一次提示词。",
                f'{tool} -p "explain this project"',
            ),
            _cmd(
                "sessions", "列出历史会话", "列出历史会话。",
                f"{tool} --list-sessions",
            ),
            _cmd(
                "models", "查看可用模型", "查看可用模型。",
                f"{tool} --list-models",
            ),
            _cmd("status", "查看会话状态", "查看当前会话状态。", f"{tool} status"),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


def _windsurf_commands(command, system, has_executable, has_app):
    if not has_executable:
        return ()
    tool = command or "windsurf"
    return (
        _section(
            "常用命令",
            _cmd(
                "open", "打开项目",
                "在当前目录打开 Windsurf 编辑器。", f"{tool} .",
            ),
            _cmd("version", "查看版本", "查看版本。", f"{tool} --version"),
        ),
    )


_TOOL_SPECS: tuple[_ToolSpec, ...] = (
    _ToolSpec(
        tool_id="aider",
        name="Aider",
        summary="终端里的 AI 结对编程工具，支持多种模型与本地代码库协作编辑。",
        accent="green",
        logo_key="",
        aliases=("aider",),
        extra_locations=_aider_locations,
        commands=_aider_commands,
        notes=(
            "Aider 通常安装在独立的 Python 虚拟环境中，升级命令只适用于 pip 安装方式。",
            '示例提示词 "explain this project" 可替换为任意任务描述。',
        ),
    ),
    _ToolSpec(
        tool_id="antigravity",
        name="Antigravity",
        summary="Google 推出的智能体开发工具，提供桌面应用与 agy 命令行代理。",
        accent="blue",
        logo_key="antigravity",
        aliases=("agy", "antigravity"),
        mac_app="Antigravity",
        extra_locations=_antigravity_locations,
        commands=_antigravity_commands,
        notes=(
            "Antigravity 桌面应用与 agy 命令行代理会合并显示在同一指南中。",
            "Antigravity CLI 首次使用时会引导 Google 登录；配置默认位于 ~/.gemini/antigravity-cli。",
        ),
    ),
    _ToolSpec(
        tool_id="chatgpt",
        name="ChatGPT",
        summary="OpenAI 的桌面聊天应用，可在桌面端使用 ChatGPT 模型与功能。",
        accent="teal",
        logo_key="openai",
        mac_app="ChatGPT",
        extra_locations=_chatgpt_locations,
        commands=_no_commands,
        notes=(
            "ChatGPT 桌面应用可从「应用程序」或开始菜单启动，登录与模型选择在应用内完成。",
            "Codex 是单独的编码代理，如已安装会单独显示。",
        ),
    ),
    _ToolSpec(
        tool_id="claude-code",
        name="Claude Code",
        summary="Anthropic 的命令行编码代理，可在终端中读写代码、执行命令并管理会话。",
        accent="amber",
        logo_key="claude",
        aliases=("claude",),
        extra_locations=_claude_code_locations,
        commands=_claude_code_commands,
        notes=(
            '示例提示词 "explain this project" 可替换为任意任务描述。',
            "Claude Desktop 桌面应用与 Claude Code 分开检测显示。",
        ),
    ),
    _ToolSpec(
        tool_id="claude-desktop",
        name="Claude Desktop",
        summary="Anthropic 的 Claude 桌面应用，用于日常对话、写作与文件协作。",
        accent="amber",
        logo_key="claude",
        mac_app="Claude",
        windows_apps=(("LOCALAPPDATA", ("AnthropicClaude", "Claude.exe")),),
        extra_locations=_claude_desktop_locations,
        commands=_no_commands,
        notes=(
            "Claude Desktop 桌面应用可从「应用程序」或开始菜单启动。",
            "Claude Code 是单独的命令行编码代理，如已安装会单独显示。",
        ),
    ),
    _ToolSpec(
        tool_id="codex",
        name="Codex",
        summary="OpenAI 的编码代理，支持终端交互、非交互执行、代码审查与 MCP 管理。",
        accent="slate",
        logo_key="openai",
        aliases=("codex",),
        mac_app="Codex",
        windows_apps=(("LOCALAPPDATA", ("Programs", "Codex", "Codex.exe")),),
        extra_locations=_codex_locations,
        commands=_codex_commands,
        notes=(
            '示例提示词 "explain this project" 可替换为任意任务描述。',
            "运行 codex app 可启动 Codex 桌面应用；桌面应用与命令行共用登录与配置。",
        ),
    ),
    _ToolSpec(
        tool_id="cursor",
        name="Cursor",
        summary="基于 VS Code 的 AI 代码编辑器，内置智能补全、对话与代理功能。",
        accent="blue",
        logo_key="",
        aliases=("cursor",),
        mac_app="Cursor",
        windows_apps=(("LOCALAPPDATA", ("Programs", "cursor", "Cursor.exe")),),
        extra_locations=_cursor_locations,
        commands=_cursor_commands,
        notes=(
            "Cursor 桌面应用可从「应用程序」或开始菜单启动。",
            "如果安装时未添加命令行启动器，可只使用桌面应用；本应用不会修改 PATH。",
        ),
    ),
    _ToolSpec(
        tool_id="deepseek-harness",
        name="DeepSeek Harness",
        summary="DeepSeek Harness 的启动器与桌面应用，通过 profile 启动 Web、TUI 或 headless 代理会话。",
        accent="violet",
        logo_key="deepseek",
        aliases=("dsh",),
        mac_app="DeepSeek Harness",
        extra_locations=_deepseek_harness_locations,
        commands=_deepseek_harness_commands,
        notes=(
            "dsh 通过 profile 启动应用，可用 dsh --help 查看可用 profile 与插件用法。",
            '示例提示词 "explain this project" 可替换为任意任务描述。',
        ),
    ),
    _ToolSpec(
        tool_id="gemini-cli",
        name="Gemini CLI",
        summary="Google 的开源终端编码代理，支持交互对话、会话恢复、MCP 与扩展管理。",
        accent="blue",
        logo_key="gemini",
        aliases=("gemini",),
        extra_locations=_gemini_cli_locations,
        commands=_gemini_cli_commands,
        notes=(
            "首次使用需按提示完成 Google 账号登录或配置 Gemini API Key。",
            "Gemini Desktop 桌面应用与 Gemini CLI 分开检测显示。",
        ),
    ),
    _ToolSpec(
        tool_id="gemini-desktop",
        name="Gemini Desktop",
        summary="Google 的 Gemini 桌面应用，用于对话、写作与多模态交互。",
        accent="blue",
        logo_key="gemini",
        mac_app="Gemini",
        extra_locations=_gemini_desktop_locations,
        commands=_no_commands,
        notes=(
            "Gemini 桌面应用可从「应用程序」或开始菜单启动。",
            "Gemini CLI 是单独的命令行工具，如已安装会单独显示。",
        ),
    ),
    _ToolSpec(
        tool_id="github-copilot-cli",
        name="GitHub Copilot CLI",
        summary="GitHub Copilot 的命令行编码代理，可在终端中进行代码问答、修改与命令执行。",
        accent="slate",
        logo_key="githubcopilot",
        aliases=("copilot",),
        extra_locations=_copilot_locations,
        commands=_copilot_commands,
        notes=(
            "首次启动后可在会话中输入 /login 完成 GitHub 登录。",
            "也可以配置具有 Copilot Requests 权限的 GH_TOKEN 或 GITHUB_TOKEN 环境变量。",
        ),
    ),
    _ToolSpec(
        tool_id="hermes",
        name="Hermes",
        summary="Nous Research 的 AI 代理工具，支持终端对话、工具调用与多种消息网关。",
        accent="amber",
        logo_key="hermes",
        aliases=("hermes",),
        extra_locations=_hermes_locations,
        commands=_hermes_commands,
        notes=(
            "首次使用可运行 hermes setup 进入交互式配置向导。",
            "Hermes 的更新会按当前安装方式处理，可能涉及 Git 拉取与依赖重装。",
        ),
    ),
    _ToolSpec(
        tool_id="kimi-code",
        name="Kimi Code",
        summary="Moonshot AI 的终端编码代理，支持交互会话、非交互执行与本地配置。",
        accent="violet",
        logo_key="kimi",
        aliases=("kimi",),
        extra_locations=_kimi_locations,
        commands=_kimi_commands,
        notes=(
            "首次启动后可在交互界面输入 /login 配置 Kimi 账号或 API Key。",
            "本地配置与数据默认位于 ~/.kimi-code，可通过 KIMI_CODE_HOME 环境变量覆盖。",
        ),
    ),
    _ToolSpec(
        tool_id="lm-studio",
        name="LM Studio",
        summary="本地运行大语言模型的桌面应用与 lms 命令行工具，支持模型管理与本地 API 服务。",
        accent="violet",
        logo_key="",
        aliases=("lms",),
        mac_app="LM Studio",
        windows_apps=(
            ("LOCALAPPDATA", ("Programs", "LM Studio", "LM Studio.exe")),
            ("LOCALAPPDATA", ("LM-Studio", "LM Studio.exe")),
        ),
        extra_locations=_lm_studio_locations,
        commands=_lm_studio_commands,
        notes=(
            "LM Studio 桌面应用与 lms 命令行工具通常一起安装，模型可在桌面应用中下载。",
            "模型默认保存在 ~/.lmstudio/models，可在 LM Studio 设置中更改。",
        ),
    ),
    _ToolSpec(
        tool_id="ollama",
        name="Ollama",
        summary="本地运行与管理大语言模型的开源工具，支持模型下载、运行、查看与删除。",
        accent="blue",
        logo_key="ollama",
        aliases=("ollama",),
        extra_locations=_ollama_locations,
    ),
    _ToolSpec(
        tool_id="openclaw",
        name="OpenClaw",
        summary="开源个人 AI 助手与本地 Gateway，可连接多种聊天渠道并调用模型。",
        accent="red",
        logo_key="openclaw",
        aliases=("openclaw",),
        mac_app="OpenClaw",
        extra_locations=_openclaw_locations,
        commands=_openclaw_commands,
        notes=(
            "首次安装可使用 openclaw onboard --install-daemon 完成引导。",
            "接入聊天渠道或远程访问前，请先阅读官方安全指南。",
        ),
    ),
    _ToolSpec(
        tool_id="opencode",
        name="OpenCode",
        summary="开源终端编码代理与桌面应用，支持多模型、会话管理、MCP 与插件。",
        accent="teal",
        logo_key="opencode",
        aliases=("opencode",),
        mac_app="OpenCode",
        windows_apps=(("LOCALAPPDATA", ("Programs", "OpenCode", "OpenCode.exe")),),
        extra_locations=_opencode_locations,
        commands=_opencode_commands,
        notes=(
            "OpenCode 桌面应用与命令行工具会合并显示在同一指南中。",
            '示例提示词 "explain this project" 可替换为任意任务描述。',
        ),
    ),
    _ToolSpec(
        tool_id="pi",
        name="Pi",
        summary="轻量的终端编码代理，支持多模型提供商、会话恢复、扩展与 MCP。",
        accent="violet",
        logo_key="pi",
        aliases=("pi",),
        extra_locations=_pi_locations,
        commands=_pi_commands,
        notes=(
            "首次使用可运行 pi auth login 登录模型提供商，或配置对应环境变量。",
            '示例提示词 "explain this project" 可替换为任意任务描述。',
        ),
    ),
    _ToolSpec(
        tool_id="qoder-cli",
        name="Qoder CLI",
        summary="Qoder 的终端编码代理，支持交互会话、非交互执行、MCP 与插件管理。",
        accent="violet",
        logo_key="qoder",
        aliases=("qoder", "qodercli", "qoderclicn"),
        mac_app="Qoder",
        extra_locations=_qoder_locations,
        commands=_qoder_commands,
        notes=(
            "命令示例会跟随检测到的程序名（qoder、qodercli 或 qoderclicn）。",
            '示例提示词 "explain this project" 可替换为任意任务描述。',
        ),
    ),
    _ToolSpec(
        tool_id="windsurf",
        name="Windsurf",
        summary="Codeium 推出的 AI 代码编辑器，提供智能补全与代理式编程体验。",
        accent="teal",
        logo_key="",
        aliases=("windsurf",),
        mac_app="Windsurf",
        windows_apps=(("LOCALAPPDATA", ("Programs", "Windsurf", "Windsurf.exe")),),
        extra_locations=_windsurf_locations,
        commands=_windsurf_commands,
        notes=(
            "Windsurf 桌面应用可从「应用程序」或开始菜单启动。",
            "如果安装时未添加命令行启动器，可只使用桌面应用。",
        ),
    ),
)

SUPPORTED_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in _TOOL_SPECS)


# --------------------------------------------------------------- Ollama guide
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
        local_root = _env_dir(env, "LOCALAPPDATA", home, "AppData", "Local")
        candidates.append(local_root / "Programs" / "Ollama" / "ollama.exe")
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            base = (env.get(variable) or "").strip()
            if base:
                candidates.append(
                    _expand_user_path(base, home) / "Ollama" / "ollama.exe"
                )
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
    return _find_executable(("ollama",), which, candidate_paths, system)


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
                    if _is_dir(parent):
                        return "应用位置", parent
                    break
    elif system == "windows":
        parent = executable.parent
        if parent.name.casefold() == "ollama" and _is_dir(parent):
            return "安装目录", parent
        if _is_file(parent / "ollama app.exe"):
            return "安装目录", parent
    return None


def _ollama_commands() -> tuple[GuideCommandSection, ...]:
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
    return (
        GuideCommandSection("模型下载命令", download_commands),
        GuideCommandSection("其他常用命令", other_commands),
    )


def _build_ollama_guide(
    executable: Path,
    *,
    home: Path,
    env: Mapping[str, str] | None,
    models_dir: str | os.PathLike[str] | None,
    system: str,
) -> ToolGuide:
    models_path = _resolve_models_dir(models_dir, env=env, home=home)
    executable_openable = _is_dir(executable.parent)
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
        app_openable = _is_dir(app_path)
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
    models_exists = _is_dir(models_path)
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

    return ToolGuide(
        tool_id="ollama",
        name="Ollama",
        summary=(
            "本地运行与管理大语言模型的开源工具，支持模型下载、运行、查看与删除。"
        ),
        accent="blue",
        logo_key="ollama",
        locations=tuple(locations),
        command_sections=_ollama_commands(),
        notes=(
            "示例中的 llama3.2 可替换为任意本地或 Ollama 模型库中的模型名。",
            "模型目录来自 OLLAMA_MODELS 环境变量；未设置时默认为 ~/.ollama/models。",
        ),
    )


# ------------------------------------------------------------------ generic
def _build_spec_guide(
    spec: _ToolSpec,
    *,
    executable: Path | None,
    executable_command: str | None,
    app_location: tuple[Path, str] | None,
    home: Path,
    env: Mapping[str, str],
    system: str,
) -> ToolGuide:
    locations: list[GuideLocation] = []
    if executable is not None:
        locations.append(
            GuideLocation(
                key="executable",
                label="可执行文件",
                path=str(executable),
                kind="file",
                exists=True,
                openable=_is_dir(executable.parent),
            )
        )
    if app_location is not None:
        app_path, app_label = app_location
        locations.append(
            GuideLocation(
                key="app",
                label=app_label,
                path=str(app_path),
                kind="directory",
                exists=True,
                openable=True,
            )
        )
    if spec.extra_locations is not None:
        locations.extend(
            _make_locations(spec.extra_locations(home, env, system, executable))
        )

    sections: tuple[GuideCommandSection, ...] = ()
    if spec.commands is not None:
        raw_sections = spec.commands(
            executable_command,
            system,
            executable is not None,
            app_location is not None,
        )
        sections = tuple(section for section in raw_sections if section.commands)

    return ToolGuide(
        tool_id=spec.tool_id,
        name=spec.name,
        summary=spec.summary,
        accent=spec.accent,
        logo_key=spec.logo_key,
        locations=tuple(locations),
        command_sections=sections,
        notes=spec.notes,
    )


def detect_tool_guides(
    *,
    home: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    system: str | None = None,
    models_dir: str | os.PathLike[str] | None = None,
    candidate_paths: Sequence[str | os.PathLike[str]] | None = None,
    candidate_paths_by_tool: Mapping[str, Sequence[str | os.PathLike[str]]] | None = None,
    app_paths_by_tool: Mapping[str, Sequence[str | os.PathLike[str]]] | None = None,
    tool_ids: Sequence[str] | None = None,
) -> list[ToolGuide]:
    """Return guides for installed AI tools without executing anything.

    Optional overrides exist primarily for isolated tests; normal callers use
    the current process environment, ``PATH`` lookup and platform defaults.
    Passing ``candidate_paths`` keeps the legacy Ollama-only override used by
    earlier tests.  Passing either ``*_by_tool`` mapping disables platform
    default candidates so tests never inspect real applications or binaries.
    """
    home_path = Path(home).expanduser() if home is not None else Path.home()
    env_map: Mapping[str, str] = os.environ if env is None else env
    which_fn = shutil.which if which is None else which
    system_name = _system_name(system)
    wanted = set(tool_ids) if tool_ids is not None else None
    legacy_isolation = candidate_paths is not None
    mapped_isolation = (
        candidate_paths_by_tool is not None or app_paths_by_tool is not None
    )
    disable_defaults = legacy_isolation or mapped_isolation

    guides: list[ToolGuide] = []
    for spec in _TOOL_SPECS:
        if wanted is not None and spec.tool_id not in wanted:
            continue
        if legacy_isolation and spec.tool_id != "ollama":
            # Legacy callers only ever asked about Ollama; keep the old
            # override fully isolated from real PATH entries and app bundles.
            continue
        if spec.tool_id == "ollama":
            if candidate_paths_by_tool is not None:
                candidates = candidate_paths_by_tool.get("ollama", ())
            elif candidate_paths is not None:
                candidates = candidate_paths
            elif app_paths_by_tool is not None:
                candidates = ()
            else:
                candidates = _default_ollama_candidates(
                    home_path, env_map, system_name
                )
            executable = _first_file(which_fn, candidates, system_name)
            if executable is None:
                continue
            guide = _build_ollama_guide(
                executable,
                home=home_path,
                env=env,
                models_dir=models_dir,
                system=system_name,
            )
            if app_paths_by_tool is not None and "ollama" in app_paths_by_tool:
                override = _extract_app_location(
                    None, spec, home_path, env_map, system_name,
                    app_paths_by_tool["ollama"],
                )
                if override is not None:
                    app_path, label = override
                    guide_locations = list(guide.locations)
                    # Replace or insert the app location before the model dir.
                    without_app = [
                        loc for loc in guide_locations if loc.key != "app"
                    ]
                    insert_at = 1 if without_app and without_app[0].key == "executable" else 0
                    without_app.insert(
                        insert_at,
                        GuideLocation(
                            key="app", label=label, path=str(app_path),
                            kind="directory", exists=True, openable=True,
                        ),
                    )
                    guide = ToolGuide(
                        tool_id=guide.tool_id,
                        name=guide.name,
                        summary=guide.summary,
                        accent=guide.accent,
                        logo_key=guide.logo_key,
                        locations=tuple(without_app),
                        command_sections=guide.command_sections,
                        notes=guide.notes,
                    )
            guides.append(guide)
            continue

        if candidate_paths_by_tool is not None:
            candidates = candidate_paths_by_tool.get(spec.tool_id, ())
        elif legacy_isolation or app_paths_by_tool is not None:
            candidates = ()
        else:
            candidates = _default_cli_candidates(
                spec.aliases, home_path, env_map, system_name
            )

        executable = _find_executable(
            spec.aliases, which_fn, candidates, system_name
        ) if spec.aliases else None
        executable_command = (
            _expand_command_name(executable, spec.aliases)
            if executable is not None else None
        )
        if app_paths_by_tool is not None:
            app_overrides = app_paths_by_tool.get(spec.tool_id, ())
        elif disable_defaults:
            app_overrides = ()
        else:
            app_overrides = None
        app_location = _extract_app_location(
            executable, spec, home_path, env_map, system_name, app_overrides
        )
        if executable is None and app_location is None:
            continue

        guides.append(
            _build_spec_guide(
                spec,
                executable=executable,
                executable_command=executable_command,
                app_location=app_location,
                home=home_path,
                env=env_map,
                system=system_name,
            )
        )
    return guides
