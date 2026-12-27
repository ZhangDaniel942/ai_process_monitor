"""Configuration Center backend for macOS and Windows.

Discovery, change detection helpers, syntax/sensitive/health analysis and a
versioned backup store for important configuration files.  macOS system files
under ``/etc`` keep their administrator write path; Windows system files (such
as the Windows hosts file) are discovered read-only because this build never
performs UAC elevation.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import ntpath
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from configparser import ConfigParser, Error as ConfigParserError
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Mapping

from . import platform_support

MAX_CONFIG_BYTES = 2 * 1024 * 1024  # read/parse limit; still listed above this
STORE_DIR_NAME = "config_center"
MAX_VERSIONS_PER_FILE = 20
MAX_VERSION_AGE_DAYS = 90

SWAP_SUFFIXES = (".swp", ".swo", ".swx", "~")
CONFIG_EXTENSIONS = (
    ".json", ".jsonc", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf",
    ".env", ".properties", ".md", ".mdc", ".sh", ".zsh", ".py", ".txt",
)


# --------------------------------------------------------------------------
# Discovery specifications
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class RootFileSpec:
    rel: str
    category: str
    editable: bool = True
    read_only: bool = False
    generated: bool = False
    sensitive: bool = False
    glob: bool = False
    base: str = "home"


@dataclass(frozen=True)
class DirSpec:
    rel: str
    category: str
    editable: bool = True
    read_only: bool = False
    recursive: bool = True
    max_depth: int = 4
    extensions: tuple[str, ...] | None = CONFIG_EXTENSIONS
    allowed_names: frozenset[str] = frozenset()
    exclude_dirs: frozenset[str] = frozenset({
        ".git", "node_modules", "__pycache__", ".venv", "venv", "cache",
        "Cache", "Caches", "caches", "logs", "log", "Logs", "tmp", "temp",
        "storage", "Storage", "sessions", "Sessions", "history", "backups",
        "GPUCache", "Code Cache", "CachedData", "Service Worker",
        "blob_storage", "extensions", "projects",
    })
    exclude_files: frozenset[str] = frozenset({
        ".DS_Store", "Cache", "CachedData",
    })
    allow_subdirs: frozenset[str] = frozenset()  # non-empty => only these top dirs
    max_files: int = 400
    base: str = "home"


ROOT_FILES: tuple[RootFileSpec, ...] = (
    # Shell environment
    RootFileSpec(".zshrc", "Shell 环境配置"),
    RootFileSpec(".zprofile", "Shell 环境配置"),
    RootFileSpec(".zshenv", "Shell 环境配置"),
    RootFileSpec(".zlogin", "Shell 环境配置"),
    RootFileSpec(".profile", "Shell 环境配置"),
    RootFileSpec(".bashrc", "Shell 环境配置"),
    RootFileSpec(".bash_profile", "Shell 环境配置"),
    RootFileSpec(".zcompdump*", "Shell 环境配置", editable=False, read_only=True,
                 generated=True, glob=True),
    RootFileSpec(".zsh_history", "Shell 环境配置", editable=False, read_only=True,
                 sensitive=True),
    RootFileSpec(".bash_history", "Shell 环境配置", editable=False, read_only=True,
                 sensitive=True),
    # Dev environment
    RootFileSpec(".gitconfig", "开发环境配置"),
    RootFileSpec(".npmrc", "开发环境配置"),
    RootFileSpec(".nvmrc", "开发环境配置"),
    RootFileSpec(".claude.json", "AI 工具配置", editable=False, read_only=True,
                 sensitive=True),
)

# Windows user-level configs.  ``base`` selects the user home, roaming
# %APPDATA% or OneDrive Documents root at discovery time.
WINDOWS_ROOT_FILES: tuple[RootFileSpec, ...] = (
    RootFileSpec(".gitconfig", "开发环境配置"),
    RootFileSpec(".npmrc", "开发环境配置"),
    RootFileSpec(".nvmrc", "开发环境配置"),
    RootFileSpec(".condarc", "开发环境配置"),
    RootFileSpec(".docker/daemon.json", "开发环境配置"),
    RootFileSpec("Documents/PowerShell/profile.ps1", "Shell 环境配置"),
    RootFileSpec("Documents/WindowsPowerShell/profile.ps1", "Shell 环境配置"),
    RootFileSpec("Documents/PowerShell/profile.ps1", "Shell 环境配置",
                 base="onedrive"),
    RootFileSpec("Documents/WindowsPowerShell/profile.ps1", "Shell 环境配置",
                 base="onedrive"),
    RootFileSpec("pip/pip.ini", "开发环境配置", base="appdata"),
    RootFileSpec("uv/uv.toml", "开发环境配置", base="appdata"),
    RootFileSpec("npm/etc/npmrc", "开发环境配置", base="appdata"),
    RootFileSpec(".claude.json", "AI 工具配置", editable=False, read_only=True,
                 sensitive=True),
)

# Windows AI-tool / developer directories under roaming %APPDATA%.
WINDOWS_APPDATA_DIR_SPECS: tuple[DirSpec, ...] = (
    DirSpec("Claude", "AI 工具配置", base="appdata", max_depth=2,
            extensions=(".json",), max_files=40,
            exclude_dirs=frozenset({
                "Cache", "Code Cache", "GPUCache", "CachedData", "logs",
                "node_modules", "blob_storage", "Service Worker",
            })),
    DirSpec("Cursor/User", "AI 工具配置", base="appdata", max_depth=1,
            extensions=(".json", ".jsonc"), max_files=60,
            exclude_dirs=frozenset({
                "workspaceStorage", "History", "Cache", "CachedData",
                "globalStorage", "logs", "snippets",
            }),
            exclude_files=frozenset({
                "keybindings.json", "tasks.json", "launch.json",
            })),
    DirSpec("pip", "开发环境配置", base="appdata", max_depth=1,
            extensions=(".ini", ".cfg"), max_files=20),
    DirSpec("uv", "开发环境配置", base="appdata", max_depth=1,
            extensions=(".toml",), max_files=20),
    DirSpec("npm", "开发环境配置", base="appdata", max_depth=2,
            extensions=(".ini", ".cfg", ".json"), max_files=20,
            exclude_files=frozenset({".DS_Store", "package-lock.json"})),
)

# Important system-level configs (monitored read-only; saving needs OS permissions).
SYSTEM_FILE_SPECS: tuple[tuple[str, str], ...] = (
    ("/etc/hosts", "系统配置文件"),
    ("/etc/paths", "系统配置文件"),
    ("/etc/shells", "系统配置文件"),
    ("/etc/zshrc", "系统配置文件"),
    ("/etc/zshenv", "系统配置文件"),
    ("/etc/zprofile", "系统配置文件"),
    ("/etc/profile", "系统配置文件"),
    ("/etc/ssh/ssh_config", "系统配置文件"),
    ("/etc/ssh/sshd_config", "系统配置文件"),
    ("/etc/pf.conf", "系统配置文件"),
    ("/etc/resolv.conf", "系统配置文件"),
    ("/etc/gitconfig", "系统配置文件"),
)

DIR_SPECS: tuple[DirSpec, ...] = (
    # AI tool configs (recursive discovery of real config files)
    DirSpec(".claude", "AI 工具配置", max_depth=4,
            extensions=CONFIG_EXTENSIONS + (".local.md",),
            exclude_dirs=frozenset({
                ".git", "projects", "todos", "shell-snapshots", "statsig",
                "cache", "logs", "debug", "history", "file-history",
                "session-env", "plugins", "node_modules", "__pycache__",
                "telemetry", "downloads", "paste-cache", "ide", "state",
            })),
    DirSpec(".codex", "AI 工具配置", max_depth=4,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "sessions", "log", "logs", "tmp", ".tmp", "cache",
                "Cache", "shell_snapshots", "node_modules", "__pycache__",
                "vendor", "ambient-suggestions", ".system",
            })),
    DirSpec(".gemini", "AI 工具配置", max_depth=4,
            extensions=CONFIG_EXTENSIONS + (".json",),
            exclude_dirs=frozenset({
                ".git", "tmp", ".tmp", "cache", "logs", "history", "brain",
                "conversations", "node_modules", "__pycache__",
            })),
    DirSpec(".opencode", "AI 工具配置", max_depth=4,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "storage", "cache", "log", "logs", "node_modules",
                "project", "bin", "__pycache__", "snapshot", "tool-output",
            })),
    DirSpec(".cursor", "AI 工具配置", max_depth=3,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "projects", "extensions", "cache", "Cache", "logs",
                "node_modules", "ai-tracking", "statsig", "skills-cursor",
            })),
    DirSpec(".cc-switch", "AI 工具配置", max_depth=2,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "logs", "backups", "cache", "node_modules",
            })),
    DirSpec(".dsh", "AI 工具配置", max_depth=3,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "logs", "cache", "node_modules", "tmp", ".tmp",
            })),
    DirSpec(".hermes", "AI 工具配置", max_depth=2,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "sessions", "logs", "backups", "audio_cache",
                "bootstrap-cache", "cache", "node_modules", ".venv",
                "profiles", "tmp", "hermes-agent", "tools", "installs",
                "workspace", "vendor", "bin", "agent",
            })),
    DirSpec(".openclaw", "AI 工具配置", max_depth=2,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "sessions", "logs", "cache", "state", "agents",
                "workspace", "browser", "npm", "completions", "identity",
                "devices", "flows", "memory", "cron", "node_modules",
            })),
    DirSpec(".qoder-cn", "AI 工具配置", max_depth=2,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "logs", "cache", "Cache", "node_modules", "extensions",
            })),
    # Shell env extras
    DirSpec(".oh-my-zsh", "Shell 环境配置", max_depth=4,
            extensions=(".zsh", ".sh", ".zsh-theme"),
            allow_subdirs=frozenset({"custom"}),
            exclude_dirs=frozenset({".git", "node_modules"}),
            max_files=120),
    # Dev env
    DirSpec(".ssh", "开发环境配置", max_depth=1, extensions=None,
            exclude_files=frozenset({".DS_Store"}), max_files=80),
    DirSpec(".aws", "开发环境配置", editable=False, read_only=True,
            max_depth=2, extensions=None, max_files=40),
    DirSpec(".docker", "开发环境配置", max_depth=2,
            extensions=(".json",), max_files=40),
    DirSpec(".npm", "开发环境配置", max_depth=1, extensions=None,
            allowed_names=frozenset({".npmrc", "npmrc", "rc"}),
            exclude_dirs=frozenset({"_cacache", "_logs"}),
            max_files=20),
    DirSpec(".nvm", "开发环境配置", max_depth=2, extensions=None,
            allow_subdirs=frozenset({"alias"}),
            exclude_dirs=frozenset({"versions", ".cache"}),
            max_files=40),
    # Python env configs (only config subdirectories; venvs excluded)
    DirSpec(".ipython", "Python 环境配置", max_depth=4,
            extensions=(".py", ".json"),
            exclude_dirs=frozenset({
                "history.sqlite3", "db", "cache", "Cache", "node_modules",
            }),
            max_files=120),
    DirSpec(".matplotlib", "Python 环境配置", max_depth=2,
            extensions=(".json", ".yaml", ".yml"),
            allowed_names=frozenset({"matplotlibrc"}),
            max_files=20),
    # Network / proxy / application configs
    DirSpec(".config", "网络与代理配置", max_depth=4,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "node_modules", "__pycache__", "cache", "Cache",
                "Caches", "caches", "logs", "Logs", "log", "tmp", "temp",
                "sessions", "storage", "Storage", "GPUCache", "Code Cache",
                "CachedData", "Service Worker", "blob_storage", "extensions",
                "backups", "backup", "downloads", "models", "model",
                "workspaceStorage", "User",
            }),
            max_files=320),
    DirSpec(".cherrystudio", "应用程序配置", max_depth=3,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "cache", "Cache", "logs", "node_modules", "storage",
            })),
    DirSpec(".warp", "应用程序配置", max_depth=3,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "cache", "Cache", "logs", "node_modules", "storage",
                "dictionaries", "themes",
            })),
    DirSpec(".raycast", "应用程序配置", max_depth=3,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "cache", "Cache", "logs", "node_modules", "storage",
                "extensions", "snippets",
            })),
    DirSpec(".trae-cn", "应用程序配置", max_depth=3,
            extensions=CONFIG_EXTENSIONS,
            exclude_dirs=frozenset({
                ".git", "cache", "Cache", "logs", "node_modules", "storage",
                "User", "workspaceStorage", "extensions",
            })),
)

def _windows_appdata() -> Path:
    base = os.environ.get("APPDATA")
    if base:
        return Path(base)
    return Path.home() / "AppData" / "Roaming"


def _windows_system_root() -> Path:
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    return Path(root) if root else Path("C:/Windows")


def _windows_onedrive(home: Path | None = None) -> Path | None:
    base = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if base:
        return Path(base)
    candidate = (Path(home) if home is not None else Path.home()) / "OneDrive"
    return candidate if candidate.is_dir() else None


def _base_dirs(home: Path) -> dict[str, Path | None]:
    if not platform_support.is_windows():
        return {"home": home, "appdata": None, "onedrive": None}
    return {
        "home": home,
        "appdata": _windows_appdata(),
        "onedrive": _windows_onedrive(home),
    }


def is_system_config_path(path: str | os.PathLike[str]) -> bool:
    """True when *path* belongs to the OS-level configuration area."""
    text = str(path)
    if not platform_support.is_windows():
        return text.startswith("/etc/")
    norm = ntpath.normcase(ntpath.normpath(text))
    roots: list[str] = []
    for env_name in ("SystemRoot", "WINDIR", "ProgramFiles",
                     "ProgramFiles(x86)", "ProgramData"):
        value = os.environ.get(env_name)
        if value:
            roots.append(ntpath.normcase(ntpath.normpath(value)))
    # Fall back to standard locations when environment variables are absent.
    roots.append(ntpath.normcase(ntpath.normpath(str(_windows_system_root()))))
    for default in ("C:/Program Files", "C:/Program Files (x86)", "C:/ProgramData"):
        roots.append(ntpath.normcase(ntpath.normpath(default)))
    for root in roots:
        if norm == root or norm.startswith(root + "\\"):
            return True
    return False


def _system_file_specs() -> list[tuple[Path, str, bool]]:
    """Return ``(path, category, requires_admin)`` entries for the platform."""
    if platform_support.is_windows():
        root = _windows_system_root()
        specs: list[tuple[Path, str, bool]] = [
            (root / "System32" / "drivers" / "etc" / "hosts",
             "系统配置文件", False),
        ]
        program_data = os.environ.get("ProgramData")
        if program_data:
            specs.append((Path(program_data) / "Git" / "config",
                          "系统配置文件", False))
        return specs
    return [
        (Path(abs_path), category, True)
        for abs_path, category in SYSTEM_FILE_SPECS
    ]


# Files that should be listed/read-only/masked regardless of extension.
SENSITIVE_DIR_PREFIXES = (".aws",)
SENSITIVE_NAME_RE = re.compile(
    r"(?:^|[._-])(?:credential|credentials|secret|secrets|token|tokens|"
    r"api[_-]?key|apikey|auth|password|passwd|private[_-]?key)(?:[._-]|$)",
    re.IGNORECASE,
)
SENSITIVE_EXTENSIONS = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")
PRIVATE_KEY_NAMES = {
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_ecdsa_sk",
    "id_ed25519_sk", "authorized_keys", "known_hosts",
}
SECRET_LINE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(?:^|[^A-Za-z0-9])(?:api[_-]?key|apikey|access[_-]?token|"
               r"auth[_-]?token|_authtoken|secret|client[_-]?secret|password|"
               r"passwd|token)\s*[:=]\s*"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|"
               r"github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
               r"AKIA[0-9A-Z]{16})\b"),
)


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class ConfigEntry:
    path: str
    name: str
    category: str
    fmt: str
    exists: bool = True
    deleted: bool = False
    editable: bool = True
    read_only: bool = False
    requires_admin: bool = False
    generated: bool = False
    sensitive: bool = False
    size: int = 0
    ctime: float = 0.0
    mtime: float = 0.0
    mtime_ns: int = 0
    mode: int = 0
    sha256: str = ""
    binary: bool = False
    content: bytes | None = None
    error: str = ""
    has_backup: bool = False
    analysis: "ConfigAnalysis | None" = None

    @property
    def text(self) -> str | None:
        if self.content is None:
            return None
        try:
            return self.content.decode("utf-8")
        except UnicodeDecodeError:
            return self.content.decode("utf-8", errors="replace")

    @property
    def display_name(self) -> str:
        if self.deleted:
            return f"{self.name}（已删除）"
        return self.name


@dataclass
class ConfigIssue:
    severity: str  # error | warn | info
    kind: str
    message: str


@dataclass
class ConfigVersion:
    id: str
    path: str
    ts: float
    reason: str
    source: str = ""
    size: int = 0
    sha256: str = ""
    mode: int = 0

    def time_text(self) -> str:
        return datetime.fromtimestamp(self.ts).strftime("%Y-%m-%d %H:%M:%S")

    def size_text(self) -> str:
        return format_size(self.size)


@dataclass
class ConfigAnalysis:
    syntax_ok: bool = True
    syntax_errors: list[str] = field(default_factory=list)
    sensitive_hits: list[tuple[int, str]] = field(default_factory=list)
    full_sensitive: bool = False
    env_vars: dict[str, str] = field(default_factory=dict)
    env_var_descriptions: dict[str, str] = field(default_factory=dict)
    relations: list[tuple[str, str]] = field(default_factory=list)  # (other_path, label)
    duplicates: list[str] = field(default_factory=list)
    issues: list[ConfigIssue] = field(default_factory=list)

    @property
    def risk(self) -> bool:
        return any(i.severity in ("error", "warn") for i in self.issues)

    @property
    def issue_count(self) -> int:
        return len(self.issues)


# --------------------------------------------------------------------------
# Formatting / helpers
# --------------------------------------------------------------------------

def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def format_time(ts: float) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def format_mode(mode: int) -> str:
    if not mode:
        return "—"
    if platform_support.is_windows():
        return "读写" if (mode & 0o200) else "只读"
    return f"{stat.filemode(stat.S_IFREG | (mode & 0o777))}  ({mode & 0o777:03o})"


def detect_format(path: Path) -> str:
    name = path.name.lower()
    if is_system_config_path(path):
        if name == "hosts":
            return "hosts"
        if name == "ssh_config":
            return "ssh"
        if name in {"zshrc", "zshenv", "zprofile", "profile", "bashrc",
                    "bash_profile"}:
            return "shell"
        if name == "gitconfig":
            return "gitconfig"
        if path.suffix.lower() == ".ps1":
            return "powershell"
        return "text"
    if name in {".zshrc", ".zprofile", ".zshenv", ".zlogin", ".profile",
                ".bashrc", ".bash_profile"}:
        return "shell"
    if path.suffix.lower() == ".ps1":
        return "powershell"
    if name == ".condarc":
        return "yaml"
    if name == ".docker/daemon.json" or (name == "daemon.json" and ".docker" in str(path).lower()):
        return "json"
    if name == "pip.ini" or (name == "pip.conf" and path.suffix.lower() == ".conf"):
        return "ini"
    if name.startswith(".zcompdump"):
        return "text"
    if name in {".zsh_history", ".bash_history"}:
        return "text"
    if name == ".npmrc" or name in {"npmrc", "rc"}:
        return "keyvalue"
    if name == ".nvmrc":
        return "text"
    if name == ".gitconfig":
        return "gitconfig"
    if name == "matplotlibrc":
        return "keyvalue"
    suffix = path.suffix.lower()
    if suffix in {".json", ".jsonc"}:
        if suffix == ".jsonc" or name == "argv.json":
            return "jsonc"
        return "json"
    if suffix == ".toml":
        return "toml"
    if suffix in {".yaml", ".yml"}:
        return "yaml"
    if suffix in {".md", ".mdc"}:
        return "markdown"
    if suffix == ".py":
        return "python"
    if suffix in {".sh", ".zsh"}:
        return "shell"
    if suffix in {".ini", ".cfg", ".conf", ".properties"}:
        return "ini"
    if name == "config" and (".ssh" in str(path) or ".config" in str(path)):
        return "ssh"
    if name == "cordis.patch.yml":
        return "yaml"
    if name.endswith(".env") or name.startswith(".env."):
        return "shell"
    return "text"


def is_swap_or_temp_file(path: Path) -> bool:
    name = path.name
    if name in {".DS_Store", "Icon\r"}:
        return True
    if name.endswith(SWAP_SUFFIXES):
        return True
    if name.startswith(".#") or name.endswith(".tmp") or name.endswith(".lock"):
        return True
    return False


def is_sensitive_path(path: Path) -> bool:
    s = str(path)
    low = s.lower()
    name = path.name.lower()
    if name in {".claude.json", ".zsh_history", ".bash_history",
                ".git-credentials", ".netrc"}:
        return True
    if name in PRIVATE_KEY_NAMES and ".ssh" in low:
        if name.endswith(".pub") or name in {"known_hosts", "authorized_keys"}:
            return False
        return True
    if name.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")):
        return False if name.endswith(".pub") else True
    if name.endswith(SENSITIVE_EXTENSIONS):
        return True
    if any(part.lower() in {".aws", ".docker"} for part in path.parts):
        # aws credentials/config and docker config.json often carry secrets
        if ".aws" in low or name == "config.json":
            return True
    if ".ssh" in low and name != "config":
        if name.endswith(".pub") or name in {"known_hosts", "authorized_keys"}:
            return False
        return True
    if name in {"auth.json", "credentials.json", "credentials", "token.json"}:
        return True
    if "credentials" in name or "secret" in name or "token" in name:
        return True
    if name.startswith(".env") or ".env." in name:
        return True
    if SENSITIVE_NAME_RE.search(name):
        return True
    return False


def is_readonly_path(path: Path) -> bool:
    low = str(path).lower()
    name = path.name.lower()
    if ".ssh" in low and name != "config":
        return True
    if ".aws" in low:
        return True
    if ".docker" in low and name == "config.json":
        return True
    if name in {".claude.json", ".zsh_history", ".bash_history"}:
        return True
    if name.startswith(".zcompdump"):
        return True
    if name in {"auth.json"} and (".codex" in low or ".claude" in low or
                                  ".gemini" in low or ".opencode" in low):
        return True
    return False


def _decode(content: bytes | None) -> str:
    if content is None:
        return ""
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("utf-8", errors="replace")


def _is_binary(content: bytes) -> bool:
    if not content:
        return False
    if b"\x00" in content[:4096]:
        return True
    return False


def read_bytes_limited(path: Path, limit: int = MAX_CONFIG_BYTES) -> tuple[bytes | None, str]:
    try:
        st = path.stat()
    except OSError as exc:
        return None, str(exc)
    if st.st_size > limit:
        return None, ""
    try:
        return path.read_bytes(), ""
    except OSError as exc:
        return None, str(exc)


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

def _entry_from_path(path: Path, category: str, *,
                     editable: bool = True, read_only: bool = False,
                     requires_admin: bool = False,
                     generated: bool = False, sensitive: bool = False,
                     exists: bool = True,
                     previous: ConfigEntry | None = None) -> ConfigEntry:
    sensitive = sensitive or is_sensitive_path(path)
    read_only = read_only or is_readonly_path(path)
    system_path = is_system_config_path(path)
    if system_path:
        if platform_support.is_windows():
            # Windows system files are monitored read-only; no UAC write path.
            editable = False
            read_only = True
            requires_admin = False
        else:
            requires_admin = True
    requires_admin = requires_admin and not platform_support.is_windows()
    if exists and not read_only and not os.access(path, os.W_OK) and not requires_admin:
        read_only = True
    entry = ConfigEntry(
        path=str(path),
        name=_display_name(path),
        category=category,
        fmt=detect_format(path),
        exists=exists,
        deleted=not exists,
        editable=editable and not read_only,
        read_only=read_only or not editable,
        requires_admin=requires_admin and editable and not read_only,
        generated=generated,
        sensitive=sensitive,
    )
    if not exists:
        return entry
    try:
        st = path.stat()
        entry.size = st.st_size
        entry.ctime = st.st_ctime
        entry.mtime = st.st_mtime
        entry.mtime_ns = st.st_mtime_ns
        entry.mode = stat.S_IMODE(st.st_mode)
        content, err = read_bytes_limited(path)
        if err:
            entry.error = err
        if content is not None:
            if _is_binary(content):
                entry.binary = True
            else:
                entry.content = content
                sha = hashlib.sha256(content).hexdigest()
                entry.sha256 = sha
                if not entry.sensitive:
                    # Content-level secret detection still marks files for
                    # masking. Reuse the previous answer when the exact bytes
                    # are unchanged: the line-by-line regex scan was the
                    # dominant cost of each 2s watcher tick.
                    if (
                        previous is not None
                        and previous.sha256 == sha
                        and previous.content is not None
                    ):
                        entry.sensitive = bool(previous.sensitive)
                    else:
                        hits = detect_sensitive_hits(_decode(content))
                        if hits:
                            entry.sensitive = True
    except OSError as exc:
        entry.error = str(exc)
        entry.exists = False
        entry.deleted = True
    return entry


def _display_name(path: Path) -> str:
    try:
        rel = path.relative_to(Path.home())
    except ValueError:
        return str(path)
    if str(rel) == ".":
        return str(path)
    return str(rel)


@lru_cache(maxsize=8192)
def _wanted_file(spec: DirSpec, name: str, rel_parts: tuple[str, ...]) -> bool:
    lower = name.lower()
    if is_swap_or_temp_file(Path(name)):
        return False
    if spec.allow_subdirs and (not rel_parts or rel_parts[0] not in spec.allow_subdirs):
        return False
    if lower in {x.lower() for x in spec.exclude_files}:
        return False
    if lower.startswith(("license", "readme", "changelog", "contributing")):
        return False
    if "cache" in lower and lower.endswith((".json", ".jsonl", ".txt")):
        return False
    if name.endswith((".sqlite", ".db", ".sqlite-wal", ".sqlite-shm",
                      ".log", ".lock", ".pid", ".swp", ".zwc")):
        return False
    if spec.allowed_names and name in spec.allowed_names:
        return True
    if spec.extensions is None:
        return True
    suffix = Path(name).suffix.lower()
    if suffix in spec.extensions:
        return True
    if name.startswith(".env") or suffix == ".env":
        return True
    if name in {".npmrc", ".gitconfig", "matplotlibrc", ".nvmrc"}:
        return True
    return False


def _discover_dir(
    spec: DirSpec,
    home: Path,
    previous: Mapping[str, ConfigEntry] | None = None,
    *,
    bases: Mapping[str, Path | None] | None = None,
) -> list[ConfigEntry]:
    base_map = bases if bases is not None else {"home": home}
    base = base_map.get(spec.base)
    if base is None:
        return []
    root = base / spec.rel
    if not root.is_dir():
        return []
    entries: list[ConfigEntry] = []
    root_is_sensitive = any(spec.rel.startswith(p) for p in SENSITIVE_DIR_PREFIXES)
    excluded_dirs = {x.lower() for x in spec.exclude_dirs}
    allowed_names = {x.lower() for x in spec.allowed_names}

    def walk(directory: Path, depth: int, rel_parts: tuple[str, ...]) -> None:
        if len(entries) >= spec.max_files or depth > spec.max_depth:
            return
        try:
            children = sorted(directory.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for child in children:
            if len(entries) >= spec.max_files:
                return
            name = child.name
            try:
                if child.is_symlink():
                    continue
                if child.is_dir():
                    if name.lower() in excluded_dirs:
                        continue
                    if spec.allow_subdirs and depth == 0 and name not in spec.allow_subdirs:
                        continue
                    if depth < spec.max_depth:
                        walk(child, depth + 1, rel_parts + (name,))
                    continue
                if not child.is_file():
                    continue
                if name.startswith(".#") or is_swap_or_temp_file(child):
                    continue
                if not _wanted_file(spec, name, rel_parts):
                    continue
                if (allowed_names and spec.extensions is None
                        and name.lower() not in allowed_names
                        and not (spec.allow_subdirs and rel_parts
                                 and rel_parts[0] in spec.allow_subdirs)):
                    # .npm etc: only allow-listed files
                    continue
                entry = _entry_from_path(
                    child, spec.category,
                    editable=spec.editable,
                    read_only=spec.read_only or root_is_sensitive,
                    generated=name.startswith(".zcompdump"),
                    previous=previous.get(str(child)) if previous else None,
                )
                entries.append(entry)
            except OSError:
                continue

    walk(root, 1, ())
    return entries


def discover_configs(
    home: Path | None = None,
    previous: Mapping[str, ConfigEntry] | None = None,
) -> list[ConfigEntry]:
    """Discover managed/read-only config files under the user's home.

    ``previous`` (optional) lets unchanged files reuse their previously
    computed content-level sensitive classification across watcher ticks.
    """
    home = home or Path.home()
    previous = previous or {}
    entries: list[ConfigEntry] = []
    seen: set[str] = set()
    seen_keys: set[str] = set()
    windows = platform_support.is_windows()
    bases = _base_dirs(home)
    root_specs = WINDOWS_ROOT_FILES if windows else ROOT_FILES
    dir_specs = ((*DIR_SPECS, *WINDOWS_APPDATA_DIR_SPECS)
                 if windows else DIR_SPECS)

    for spec in root_specs:
        base = bases.get(spec.base)
        if base is None:
            continue
        if spec.glob:
            paths = sorted(base.glob(spec.rel))
        else:
            p = base / spec.rel
            paths = [p] if p.exists() else []
        for path in paths:
            if not path.is_file() or is_swap_or_temp_file(path):
                continue
            # OneDrive PowerShell profiles can duplicate the home profile.
            try:
                key = os.path.normcase(str(path.resolve())) if windows else str(path)
            except OSError:
                key = os.path.normcase(str(path)) if windows else str(path)
            if key in seen_keys or path in seen:
                continue
            entry = _entry_from_path(
                path, spec.category,
                editable=spec.editable,
                read_only=spec.read_only,
                generated=spec.generated,
                sensitive=spec.sensitive,
                previous=previous.get(str(path)),
            )
            if entry.path not in seen:
                seen.add(entry.path)
                seen_keys.add(key)
                entries.append(entry)

    for spec in dir_specs:
        for entry in _discover_dir(spec, home, previous, bases=bases):
            if entry.path not in seen:
                seen.add(entry.path)
                entries.append(entry)

    for p, category, requires_admin in _system_file_specs():
        if not p.exists() or not p.is_file():
            continue
        if windows and is_swap_or_temp_file(p):
            continue
        entry = _entry_from_path(
            p, category,
            editable=requires_admin and not windows,
            read_only=windows,
            requires_admin=requires_admin,
            previous=previous.get(str(p)),
        )
        if entry.path not in seen:
            seen.add(entry.path)
            entries.append(entry)

    # Explicitly ignore virtualenv / cache roots even if a broad spec matched.
    blocked = ("/.cache/", "/.venv-mlx/", "/.venv-vllm-metal/", "/.ollama/",
               "/.local/", "/.homebrew/", "/.zsh_sessions/")
    entries = [
        e for e in entries
        if not any(b in e.path.replace(os.sep, "/").replace("\\", "/") for b in blocked)
    ]
    entries.sort(key=lambda e: (e.category, e.name.lower()))
    return entries


# --------------------------------------------------------------------------
# Sensitive masking
# --------------------------------------------------------------------------

_FULL_MASK_PLACEHOLDER = (
    "[已脱敏] 该文件包含私钥 / 凭据 / 历史记录等敏感信息，默认不显示内容。\n"
    "点击「显示敏感内容」并确认后可查看，编辑时也会再次确认。\n"
)


def detect_sensitive_hits(text: str) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if "-----BEGIN" in line and "PRIVATE KEY" in line:
            hits.append((idx, "私钥内容"))
            continue
        if SECRET_LINE_PATTERNS[1].search(line):
            # Avoid flagging plain mentions like "password" fields in schemas if empty
            m = SECRET_LINE_PATTERNS[1].search(line)
            if m and line[m.end():].strip(" \"'{}[]:,"):
                hits.append((idx, "凭据 / Token / API Key"))
            continue
        if SECRET_LINE_PATTERNS[2].search(line):
            hits.append((idx, "疑似 API Key / Token"))
    return hits


def redact_text(text: str) -> str:
    def redact_line(line: str) -> str:
        if "-----BEGIN" in line and "PRIVATE KEY" in line:
            return "-----BEGIN PRIVATE KEY----- ••••••••"
        m = re.search(
            r"(?i)((?:\"?)"
            r"(?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|"
            r"secret|client[_-]?secret|password|passwd|token|authorization|"
            r"_authToken|access[_-]?key|private[_-]?key)"
            r"(?:\"?)\s*[:=]\s*)(['\"]?)([^'\"\s,}]+)(\2)",
            line,
        )
        if m and m.group(3):
            return line[:m.start(3)] + "••••••" + line[m.end(3):]
        line = re.sub(r"\b(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|"
                      r"github_pat_[A-Za-z0-9_]{12,}|xox[baprs]-[A-Za-z0-9-]{8,}|"
                      r"AKIA[0-9A-Z]{12,})\b", "••••••", line)
        return line

    return "\n".join(redact_line(line) for line in text.splitlines())


def display_content(entry: ConfigEntry, *, reveal_sensitive: bool = False) -> str:
    if entry.binary:
        return "[二进制文件，不显示文本内容]"
    if entry.content is None:
        if entry.error:
            return f"[无法读取：{entry.error}]"
        return "[文件超过大小限制，仅显示元数据]"
    text = _decode(entry.content)
    if entry.sensitive and not reveal_sensitive:
        low = entry.path.replace("\\", "/").lower()
        name = Path(entry.path).name.lower()
        full_mask = (
            "/.ssh/" in low or "/.aws/" in low or "/.docker/" in low
            or name in {".claude.json", ".zsh_history", ".bash_history"}
            or name == "auth.json" or name.startswith("id_rsa")
            or name.startswith("id_ed25519") or name.startswith("id_ecdsa")
            or name.endswith((".pem", ".key", ".p12", ".pfx"))
        )
        if full_mask:
            return _FULL_MASK_PLACEHOLDER
        return redact_text(text)
    return text


def should_mask_path(entry: ConfigEntry) -> bool:
    return bool(entry.sensitive)


# --------------------------------------------------------------------------
# Syntax / health analysis
# --------------------------------------------------------------------------

def _strip_json_comments(text: str) -> str:
    out: list[str] = []
    in_str = False
    escaped = False
    i = 0
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < len(text) and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _check_json(text: str, jsonc: bool) -> tuple[bool, list[str]]:
    duplicates: list[str] = []
    source = _strip_json_comments(text) if jsonc else text

    def hook(pairs):
        seen: set[str] = set()
        for k, _v in pairs:
            if k in seen:
                duplicates.append(f"重复键: {k}")
            seen.add(k)
        return dict(pairs)

    try:
        json.loads(source, object_pairs_hook=hook)
        return True, duplicates
    except Exception as exc:
        return False, [f"JSON 语法错误: {exc}"]


def _check_toml(text: str) -> tuple[bool, list[str]]:
    try:
        tomllib.loads(text)
        return True, []
    except Exception as exc:
        return False, [f"TOML 语法错误: {exc}"]


def _check_ini(text: str) -> tuple[bool, list[str]]:
    parser = ConfigParser(strict=True, interpolation=None)
    try:
        parser.read_string(text)
        return True, []
    except ConfigParserError as exc:
        return False, [f"INI 语法错误: {exc}"]
    except Exception as exc:
        return False, [f"配置解析失败: {exc}"]


def _check_keyvalue(text: str) -> tuple[bool, list[str]]:
    errors: list[str] = []
    for idx, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";", "//")):
            continue
        if not re.search(r"[=:]", stripped):
            errors.append(f"第 {idx} 行缺少 = 或 : 分隔符")
    return not errors, errors


def _check_gitconfig(text: str) -> tuple[bool, list[str]]:
    errors: list[str] = []
    for idx, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            continue
        if stripped.startswith("\\"):
            continue
        if not re.match(r"^[A-Za-z0-9_.-]+\s*=", stripped):
            errors.append(f"第 {idx} 行不是有效的 git config 键值")
    return not errors, errors


def _check_shell(text: str) -> tuple[bool, list[str]]:
    if not text.strip():
        return True, []
    shell = shutil.which("zsh")
    if shell is None and not platform_support.is_windows():
        shell = "/bin/zsh"
    if shell is None:
        return _check_shell_balance(text)
    cmd = [shell, "-n"]
    try:
        completed = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=2)
        if completed.returncode != 0:
            err = (completed.stderr or "").strip().splitlines()
            return False, [f"Shell 语法错误: {err[0] if err else 'zsh -n 失败'}"]
        return True, []
    except Exception:
        return _check_shell_balance(text)


def _check_shell_balance(text: str) -> tuple[bool, list[str]]:
    """Fallback syntax check when zsh is unavailable (e.g. on Windows).

    This is intentionally conservative: it only reports clearly unbalanced
    quotes on a line and ignores apostrophes inside words so PowerShell
    snippets such as ``Write-Host "don't"`` are not flagged.
    """
    errors: list[str] = []
    for idx, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.count('"') % 2 == 1:
            errors.append(f"第 {idx} 行双引号未闭合")
            continue
        single_positions = [
            pos for pos, ch in enumerate(line) if ch == "'"
            and not (0 < pos < len(line) - 1
                     and line[pos - 1].isalnum() and line[pos + 1].isalnum())
        ]
        if len(single_positions) % 2 == 1:
            errors.append(f"第 {idx} 行单引号未闭合")
    return not errors, errors


def _check_yaml(text: str) -> tuple[bool, list[str]]:
    errors: list[str] = []
    for idx, line in enumerate(text.splitlines(), 1):
        if "\t" in line[: len(line) - len(line.lstrip())]:
            errors.append(f"第 {idx} 行使用了 Tab 缩进")
        stripped = line.split("#", 1)[0].rstrip()
        if not stripped:
            continue
        if stripped.count("[") != stripped.count("]"):
            errors.append(f"第 {idx} 行方括号不匹配")
        if stripped.count("{") != stripped.count("}"):
            errors.append(f"第 {idx} 行花括号不匹配")
    return not errors, errors


def extract_env_vars(text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = re.match(
            r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$",
            stripped,
        )
        if not m:
            m = re.match(
                r"^\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$",
                stripped,
                re.IGNORECASE,
            )
            if m:
                key, val = m.group(1), m.group(2).strip()
                if val.endswith(";"):
                    val = val[:-1].rstrip()
                val = re.sub(r"\s+#.*$", "", val)
                val = val.strip().strip('"').strip("'")
                env[key] = val
                continue
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        val = re.sub(r"\s+#.*$", "", val)
        val = val.strip().strip('"').strip("'")
        env[key] = val
    return env


ENV_DESCRIPTIONS = {
    "PATH": "环境变量",
    "HTTP_PROXY": "网络代理",
    "HTTPS_PROXY": "网络代理",
    "ALL_PROXY": "网络代理",
    "NO_PROXY": "网络代理",
    "http_proxy": "网络代理",
    "https_proxy": "网络代理",
}


def analyze_entry(entry: ConfigEntry) -> ConfigAnalysis:
    result = ConfigAnalysis()
    if entry.sensitive:
        result.full_sensitive = True
    text = entry.text or ""
    if entry.error:
        result.syntax_ok = False
        result.syntax_errors.append(entry.error)
    elif entry.content is None and not entry.binary:
        result.issues.append(ConfigIssue("warn", "内容", "文件超过大小限制，仅监控元数据"))
    elif not text.strip() and not entry.binary:
        result.issues.append(ConfigIssue("info", "空配置", "配置文件为空"))

    if text and not entry.binary:
        if entry.fmt not in {"markdown", "python", "text"}:
            hits = detect_sensitive_hits(text)
            result.sensitive_hits = hits
            if hits:
                result.full_sensitive = True
        if (entry.fmt in {"shell", "powershell", "keyvalue", "ini", "yaml", "toml"}
                and not entry.generated and "history" not in entry.name.lower()
                and not entry.name.startswith(".zcompdump")):
            env = extract_env_vars(text)
            result.env_vars = env
            for key in env:
                if key in ENV_DESCRIPTIONS:
                    result.env_var_descriptions[key] = ENV_DESCRIPTIONS[key]

    if text and not entry.binary:
        fmt = entry.fmt
        if fmt in {"json", "jsonc"}:
            ok, msgs = _check_json(text, fmt == "jsonc")
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                if m.startswith("重复键"):
                    result.duplicates.append(m)
                else:
                    result.issues.append(ConfigIssue("error", "语法", m))
        elif fmt == "toml":
            ok, msgs = _check_toml(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("error", "语法", m))
        elif fmt == "ini":
            ok, msgs = _check_ini(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("error", "语法", m))
        elif fmt == "powershell":
            ok, msgs = _check_shell_balance(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("error", "语法", m))
        elif fmt == "keyvalue":
            ok, msgs = _check_keyvalue(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("warn", "语法", m))
        elif fmt == "gitconfig":
            ok, msgs = _check_gitconfig(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("error", "语法", m))
        elif fmt == "shell":
            ok, msgs = _check_shell(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("error", "语法", m))
            # duplicate env assignments in the same shell file
            seen: dict[str, int] = {}
            for idx, line in enumerate(text.splitlines(), 1):
                m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
                if m:
                    key = m.group(1)
                    if key in seen:
                        result.duplicates.append(f"变量 {key} 重复定义（第 {seen[key]} 与 {idx} 行）")
                    seen[key] = idx
        elif fmt == "yaml":
            ok, msgs = _check_yaml(text)
            result.syntax_ok = ok
            result.syntax_errors = msgs
            for m in msgs:
                result.issues.append(ConfigIssue("warn", "语法", m))
        elif fmt == "markdown":
            if text.count("```") % 2 == 1:
                result.issues.append(ConfigIssue("info", "格式", "代码块围栏未闭合"))

    posix_modes = not platform_support.is_windows()
    # Sensitive content exposed with permissive permissions
    if posix_modes and entry.sensitive and entry.mode:
        if (entry.mode & 0o077) != 0 and entry.sensitive:
            result.issues.append(ConfigIssue(
                "warn", "权限",
                f"敏感文件权限过于宽松（{entry.mode & 0o777:03o}），建议 chmod 600",
            ))
    # SSH directory permission health
    normalized_path = "/" + entry.path.replace("\\", "/").lstrip("/")
    if (entry.name.lower().endswith(".ssh/config")
            or "/.ssh/" in normalized_path.lower()) and posix_modes:
        ssh_dir = Path(entry.path).parent
        try:
            mode = stat.S_IMODE(ssh_dir.stat().st_mode)
            if mode & 0o077:
                result.issues.append(ConfigIssue(
                    "warn", "权限", f".ssh 目录权限过于宽松（{mode:03o}），建议 700",
                ))
        except OSError:
            pass
    # Invalid proxy values
    for key, val in result.env_vars.items():
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"} and val:
            if not re.match(r"^(?:https?|socks5h?)://", val, re.I):
                result.issues.append(ConfigIssue(
                    "warn", "代理", f"{key} 的值不是有效代理 URL：{val[:40]}",
                ))
    # PATH sanity
    path_val = result.env_vars.get("PATH")
    if path_val is not None and path_val:
        if platform_support.is_windows():
            parts = [p.strip('"') for p in path_val.split(";") if p]
            if not any(re.search(r"(?i)(?:^|[\\/])system32(?:[\\/]|$)", p)
                       for p in parts):
                result.issues.append(ConfigIssue(
                    "info", "PATH", "PATH 未包含 Windows 系统目录（System32）",
                ))
        else:
            parts = [p for p in path_val.split(":") if p]
            if not any(p in {"/usr/bin", "/bin"} for p in parts):
                result.issues.append(ConfigIssue(
                    "info", "PATH", "PATH 未包含 /usr/bin 或 /bin",
                ))
    # Sensitive hits in world-readable file
    if posix_modes and result.sensitive_hits and entry.mode and (entry.mode & 0o004):
        result.issues.append(ConfigIssue(
            "warn", "敏感信息",
            f"检测到 {len(result.sensitive_hits)} 处敏感信息，且文件对其他用户可读",
        ))
    elif result.sensitive_hits:
        result.issues.append(ConfigIssue(
            "info", "敏感信息", f"检测到 {len(result.sensitive_hits)} 处敏感信息（显示时已脱敏）",
        ))
    return result


def analyze_workspace(entries: Iterable[ConfigEntry]) -> dict[str, ConfigAnalysis]:
    """Analyze syntax/health then cross-file relations & duplicate configs."""
    entry_list = [e for e in entries if e.exists]
    analyses: dict[str, ConfigAnalysis] = {}
    for entry in entry_list:
        analyses[entry.path] = analyze_entry(entry)

    # Duplicate content groups (only config-like files, not docs/generated)
    by_hash: dict[str, list[ConfigEntry]] = {}
    for entry in entry_list:
        if (entry.sha256 and entry.content and not entry.binary and entry.content.strip()
                and not entry.generated
                and entry.fmt not in {"markdown", "python", "text", "gitconfig"}):
            by_hash.setdefault(entry.sha256, []).append(entry)
    for group in by_hash.values():
        if len(group) < 2:
            continue
        for entry in group:
            others = [e.name for e in group if e.path != entry.path]
            msg = f"与以下配置内容完全相同（重复配置）：{'、'.join(others[:4])}"
            analyses[entry.path].duplicates.append(msg)
            analyses[entry.path].issues.append(ConfigIssue("warn", "重复配置", msg))

    # Shared env vars across files
    env_owners: dict[str, list[ConfigEntry]] = {}
    for entry in entry_list:
        for key in analyses[entry.path].env_vars:
            env_owners.setdefault(key, []).append(entry)
    for key, owners in env_owners.items():
        if len(owners) < 2:
            continue
        names = [e.name for e in owners]
        for entry in owners:
            others = [n for n in names if n != entry.name]
            if key in {"HTTP_PROXY", "HTTPS_PROXY", "PATH"}:
                analyses[entry.path].issues.append(ConfigIssue(
                    "info", "重复配置", f"{key} 在多个配置文件中定义",
                ))
            for other in owners:
                if other.path != entry.path:
                    analyses[entry.path].relations.append((other.path, f"共享变量 {key}"))

    # Reference / source relations
    home = str(Path.home())
    for entry in entry_list:
        text = entry.text or ""
        if not text or entry.binary:
            continue
        an = analyses[entry.path]
        # source / . includes (only shell-ish configs, never docs/scripts)
        if entry.fmt in {"shell", "ssh"}:
            for m in re.finditer(r"(?m)^\s*(?:source|\.)\s+([^\s;#]+)", text):
                ref = m.group(1).strip().strip('"').strip("'")
                if "$" in ref and "$HOME" not in ref and "${HOME}" not in ref:
                    # dynamic variable reference: cannot verify statically
                    continue
                ref_expanded = ref.replace("$HOME", home).replace("${HOME}", home)
                if ref_expanded.startswith("~"):
                    ref_expanded = str(Path(ref_expanded).expanduser())
                if not os.path.isabs(ref_expanded):
                    ref_expanded = str(Path(entry.path).parent / ref_expanded)
                try:
                    ref_norm = os.path.normpath(ref_expanded)
                except Exception:
                    continue
                if not os.path.exists(ref_norm):
                    an.issues.append(ConfigIssue(
                        "warn", "失效配置", f"引用的文件不存在：{ref}",
                    ))
                for other in entry_list:
                    if other.path != entry.path and os.path.normpath(other.path) == ref_norm:
                        an.relations.append((other.path, "source / 引用"))
        # Generic mentions of other config paths (skip docs/scripts)
        if entry.fmt not in {"markdown", "python", "text"}:
            for other in entry_list:
                if other.path == entry.path:
                    continue
                rel: str | None = None
                try:
                    rel = str(Path(other.path).relative_to(Path(home))).replace("\\", "/")
                except ValueError:
                    rel = None
                candidates = [other.path]
                if rel:
                    candidates.extend([
                        f"~/{rel}", f"~\\{rel.replace('/', '\\')}",
                        f"$HOME/{rel}",
                    ])
                if any(c and len(c) > 6 and c in text for c in candidates):
                    if not any(p == other.path for p, _ in an.relations):
                        an.relations.append((other.path, "内容引用"))
        # dedupe relations
        seen_rel: set[tuple[str, str]] = set()
        deduped: list[tuple[str, str]] = []
        for item in an.relations:
            if item not in seen_rel:
                seen_rel.add(item)
                deduped.append(item)
        an.relations = deduped
    return analyses


# --------------------------------------------------------------------------
# History / backup store
# --------------------------------------------------------------------------

def default_store_dir() -> Path:
    return platform_support.app_data_dir() / STORE_DIR_NAME


class ConfigHistoryStore:
    """Versioned backup store (raw file blobs + JSON manifest)."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else default_store_dir()
        self.blobs = self.root / "blobs"
        self.manifest_path = self.root / "manifest.json"
        self.events_path = self.root / "events.json"
        self._ensure()

    def _ensure(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.blobs.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(self.root, 0o700)
                os.chmod(self.blobs, 0o700)
            except OSError:
                pass
        except OSError:
            pass
        if not self.manifest_path.exists():
            self._write_json(self.manifest_path, {"files": {}})

    def _read_json(self, path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write_json(self, path: Path, data) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(dir=str(self.root), prefix=".tmp-")
            try:
                os.chmod(tmp, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
        except OSError:
            pass

    def _manifest(self) -> dict:
        data = self._read_json(self.manifest_path, {"files": {}})
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            data = {"files": {}}
        return data

    def _save_manifest(self, data: dict) -> None:
        self._write_json(self.manifest_path, data)

    def backup(self, path: str, content: bytes, *, reason: str,
               source: str = "", mode: int = 0, deleted: bool = False,
               allow_duplicate: bool = False) -> ConfigVersion | None:
        if content is None:
            return None
        sha = hashlib.sha256(content).hexdigest()
        manifest = self._manifest()
        record = manifest["files"].setdefault(path, {"versions": []})
        versions = record.setdefault("versions", [])
        if versions and not allow_duplicate:
            last = versions[-1]
            if last.get("sha256") == sha and not last.get("deleted"):
                # Only update metadata; do not duplicate identical snapshots.
                return None
        version_id = f"{int(time.time() * 1000)}-{sha[:10]}"
        # ensure uniqueness
        suffix = 0
        while any(v.get("id") == version_id for v in versions) or (self.blobs / f"{version_id}.bin").exists():
            suffix += 1
            version_id = f"{int(time.time() * 1000)}-{sha[:10]}-{suffix}"
        blob_path = self.blobs / f"{version_id}.bin"
        try:
            blob_path.write_bytes(content)
            try:
                os.chmod(blob_path, 0o600)
            except OSError:
                pass
        except OSError:
            return None
        version = {
            "id": version_id,
            "ts": time.time(),
            "reason": reason,
            "source": source,
            "size": len(content),
            "sha256": sha,
            "mode": mode,
            "deleted": bool(deleted),
        }
        versions.append(version)
        self._save_manifest(manifest)
        return ConfigVersion(
            id=version_id, path=path, ts=version["ts"], reason=reason,
            source=source, size=version["size"], sha256=sha,
            mode=version["mode"],
        )

    def versions(self, path: str) -> list[ConfigVersion]:
        manifest = self._manifest()
        record = manifest["files"].get(path, {})
        result: list[ConfigVersion] = []
        for raw in record.get("versions", []):
            try:
                result.append(ConfigVersion(
                    id=raw["id"], path=path, ts=float(raw.get("ts", 0)),
                    reason=raw.get("reason", ""), source=raw.get("source", ""),
                    size=int(raw.get("size", 0)), sha256=raw.get("sha256", ""),
                    mode=int(raw.get("mode", 0)),
                ))
            except Exception:
                continue
        result.sort(key=lambda v: v.ts, reverse=True)
        return result

    def has_any_version(self, path: str) -> bool:
        return bool(self.versions(path))

    def read_version(self, version_id: str) -> bytes | None:
        blob = self.blobs / f"{version_id}.bin"
        try:
            return blob.read_bytes()
        except OSError:
            return None

    def delete_version(self, path: str, version_id: str) -> None:
        manifest = self._manifest()
        record = manifest["files"].get(path)
        if not record:
            return
        record["versions"] = [v for v in record.get("versions", []) if v.get("id") != version_id]
        if not record["versions"]:
            manifest["files"].pop(path, None)
        self._save_manifest(manifest)
        try:
            (self.blobs / f"{version_id}.bin").unlink()
        except OSError:
            pass

    def prune(self, max_versions: int = MAX_VERSIONS_PER_FILE,
              max_age_days: int = MAX_VERSION_AGE_DAYS) -> int:
        manifest = self._manifest()
        removed = 0
        cutoff = time.time() - max_age_days * 86400
        for path, record in list(manifest["files"].items()):
            versions = sorted(record.get("versions", []), key=lambda v: v.get("ts", 0), reverse=True)
            keep: list[dict] = []
            for idx, v in enumerate(versions):
                old = v.get("ts", 0) < cutoff
                too_many = idx >= max_versions
                if old or too_many:
                    try:
                        (self.blobs / f"{v.get('id')}.bin").unlink()
                    except OSError:
                        pass
                    removed += 1
                else:
                    keep.append(v)
            if keep:
                record["versions"] = keep
            else:
                manifest["files"].pop(path, None)
        self._save_manifest(manifest)
        return removed

    def all_backed_up_paths(self) -> set[str]:
        return set(self._manifest().get("files", {}).keys())

    def known_paths(self) -> list[str]:
        return list(self._manifest().get("files", {}).keys())

    # Recent change events persisted for the overview
    def events(self) -> list[dict]:
        data = self._read_json(self.events_path, [])
        return data if isinstance(data, list) else []

    def add_event(self, path: str, change: str, source: str = "", detail: str = "") -> None:
        events = self.events()
        events.insert(0, {
            "ts": time.time(),
            "path": path,
            "change": change,
            "source": source,
            "detail": detail,
        })
        self._write_json(self.events_path, events[:300])

    def clear_events(self) -> None:
        self._write_json(self.events_path, [])


# --------------------------------------------------------------------------
# File write / diff / change source
# --------------------------------------------------------------------------

def write_file_atomic(path: Path, content: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = 0o600
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.tmp-")
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def write_file_admin(
    path: Path,
    content: bytes,
    *,
    password: str | None = None,
    native: bool = False,
    mode: int | None = None,
) -> tuple[bool, str]:
    """Write a privileged file via ``sudo -S`` or the native macOS prompt.

    ``password`` is passed to sudo on stdin and is never placed in argv.
    Content is staged in a private temporary file, then copied into place
    with administrator privileges so ownership and permissions are preserved.
    """
    target = Path(path)
    if platform_support.is_windows():
        return False, "Windows 版本不提供管理员提权写入；系统配置文件为只读监控。"
    if not native and password is None:
        return False, "缺少管理员密码"
    if mode is None:
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
        except OSError:
            mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix="ai-monitor-config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.chmod(tmp, 0o600)
        mode_text = f"{mode & 0o7777:o}"
        if native:
            shell_cmd = (
                f"/bin/cat {shlex.quote(tmp)} > {shlex.quote(str(target))} && "
                f"/bin/chmod {mode_text} {shlex.quote(str(target))}"
            )
            escaped = shell_cmd.replace("\\", "\\\\").replace('"', '\\"')
            script = f'do shell script "{escaped}" with administrator privileges'
            try:
                completed = subprocess.run(
                    ["osascript", "-e", script], capture_output=True, text=True, timeout=60
                )
            except subprocess.TimeoutExpired:
                return False, "系统密码提示超时"
            except OSError as exc:
                return False, f"无法调用系统密码提示：{exc}"
            if completed.returncode != 0:
                err = (completed.stderr or "").strip()
                low = err.lower()
                if "canceled" in low or "-128" in err:
                    return False, "已取消密码输入"
                return False, f"管理员授权失败：{err or f'退出码 {completed.returncode}'}"
            return True, ""
        try:
            completed = subprocess.run(
                [
                    "sudo", "-S", "-p", "", "/bin/sh", "-c",
                    'cat "$1" > "$2" && chmod "$3" "$2"', "sh",
                    tmp, str(target), mode_text,
                ],
                input=password + "\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            return False, "管理员验证超时"
        except OSError as exc:
            return False, f"无法调用 sudo：{exc}"
        if completed.returncode != 0:
            err = (completed.stderr or "").strip()
            low = err.lower()
            if ("incorrect password" in low or "sorry" in low
                    or "try again" in low or "password" in low
                    or "密码" in err):
                return False, "管理员密码错误或验证失败"
            return False, f"写入系统配置文件失败：{err or f'退出码 {completed.returncode}'}"
        return True, ""
    except OSError as exc:
        return False, f"写入系统配置文件失败：{exc}"
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def restore_version(
    store: ConfigHistoryStore,
    path: str,
    version_id: str,
    *,
    password: str | None = None,
    native: bool = False,
    require_admin: bool = False,
) -> tuple[bool, str]:
    content = store.read_version(version_id)
    if content is None:
        return False, "备份文件不存在或已损坏"
    version = next((v for v in store.versions(path) if v.id == version_id), None)
    target = Path(path)
    if target.exists():
        try:
            old = target.read_bytes()
            store.backup(
                path, old, reason="恢复历史版本前自动备份", source="配置中心",
                mode=stat.S_IMODE(target.stat().st_mode),
            )
        except OSError:
            pass
    version_mode = version.mode if version and version.mode else None
    if require_admin:
        ok, message = write_file_admin(
            target, content, password=password, native=native, mode=version_mode
        )
        if not ok:
            from .i18n import translate as _tr
            return False, _tr("恢复失败：{0}").format(_tr(message))
    else:
        try:
            write_file_atomic(target, content, mode=version_mode)
        except OSError as exc:
            from .i18n import translate as _tr
            return False, _tr("恢复失败：{0}").format(exc)
    store.add_event(path, "恢复版本", "配置中心", f"恢复自 {version.time_text() if version else version_id}")
    return True, "已恢复历史版本"


def make_diff(old_text: str, new_text: str, from_label: str, to_label: str) -> str:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    diff = list(difflib.unified_diff(
        old_lines, new_lines, fromfile=from_label, tofile=to_label, lineterm="", n=3,
    ))
    return "\n".join(diff)


def infer_change_source(path: str) -> str:
    """Best-effort process attribution for an externally modified config."""
    if platform_support.is_windows():
        # lsof is a macOS/Unix tool; Windows edits report a generic source.
        return "外部修改"
    lsof = shutil.which("lsof")
    if not lsof:
        return "外部修改"
    try:
        completed = subprocess.run(
            [lsof, "-Fpc", "--", path], capture_output=True, text=True, timeout=1.5
        )
    except Exception:
        return "外部修改"
    names: list[str] = []
    for line in completed.stdout.splitlines():
        if line.startswith("c"):
            name = line[1:].strip()
            if name and name not in names:
                names.append(name)
    if names:
        return f"外部修改：{'、'.join(names[:2])}"
    return "外部修改"
