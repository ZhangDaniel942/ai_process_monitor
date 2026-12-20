"""Read-only discovery and parsing of environment-variable sources.

This module deliberately does not execute shell snippets, call sudo, or read
SSH private keys.  It only understands a small set of well-known, user-level
configuration files and converts each declaration into a :class:`SourceRecord`
for the Environment Configuration Center.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from . import platform_support

MAX_FILE_BYTES = 512 * 1024
MAX_LINE_CHARS = 16 * 1024
MAX_PROJECT_DIRS = 20


@dataclass(frozen=True)
class SourceRecord:
    """One variable / setting declaration found in a source."""

    key: str
    value: str
    kind: str  # process | shell | tool | project
    label: str
    tool: str = ""
    path: str | None = None
    line: int | None = None
    raw: str = ""
    order: int = 0
    origin_key: str = ""

    def display_origin(self) -> str:
        if self.path:
            return self.path
        return self.label


@dataclass(frozen=True)
class ConfigSpec:
    path: Path
    label: str
    tool: str
    parser: str
    kind: str = "tool"
    order: int = 20


@dataclass(frozen=True)
class ScanNote:
    path: str
    message: str
    level: str = "info"


@dataclass
class SourceScan:
    records: list[SourceRecord] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    notes: list[ScanNote] = field(default_factory=list)


# --------------------------------------------------------------------------
# Fixed, explicit file list.  No recursive home-directory walk is performed.
# --------------------------------------------------------------------------

def _windows_appdata(home: Path) -> Path:
    value = os.environ.get("APPDATA")
    if value:
        return Path(value)
    return home / "AppData" / "Roaming"


def _windows_onedrive(home: Path) -> Path | None:
    value = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if value:
        return Path(value)
    candidate = home / "OneDrive"
    return candidate if candidate.is_dir() else None


def _windows_config_specs(home: Path) -> list[ConfigSpec]:
    appdata = _windows_appdata(home)
    onedrive = _windows_onedrive(home)
    specs: list[ConfigSpec] = []
    seen: set[str] = set()

    def add(spec: ConfigSpec) -> None:
        key = str(spec.path)
        if key in seen:
            return
        seen.add(key)
        specs.append(spec)

    documents = home / "Documents"
    add(ConfigSpec(documents / "PowerShell" / "profile.ps1",
                   "PowerShell 配置", "PowerShell", "powershell", "shell", 8))
    add(ConfigSpec(documents / "WindowsPowerShell" / "profile.ps1",
                   "Windows PowerShell 配置", "Windows PowerShell",
                   "powershell", "shell", 9))
    if onedrive is not None:
        add(ConfigSpec(onedrive / "Documents" / "PowerShell" / "profile.ps1",
                       "PowerShell 配置", "PowerShell", "powershell", "shell", 8))
        add(ConfigSpec(onedrive / "Documents" / "WindowsPowerShell" / "profile.ps1",
                       "Windows PowerShell 配置", "Windows PowerShell",
                       "powershell", "shell", 9))
    add(ConfigSpec(appdata / "pip" / "pip.ini", "pip 配置", "pip",
                   "pip_ini", "tool", 20))
    add(ConfigSpec(home / ".config" / "pip" / "pip.conf", "pip 配置", "pip",
                   "pip_ini", "tool", 20))
    add(ConfigSpec(appdata / "uv" / "uv.toml", "uv 配置", "uv",
                   "uv_toml", "tool", 30))
    add(ConfigSpec(home / ".config" / "uv" / "uv.toml", "uv 配置", "uv",
                   "uv_toml", "tool", 30))
    add(ConfigSpec(home / ".npmrc", "npm 配置", "npm / Node.js",
                   "npmrc", "tool", 40))
    add(ConfigSpec(home / ".gitconfig", "Git 配置", "Git", "gitconfig",
                   "tool", 50))
    add(ConfigSpec(home / ".condarc", "Conda 配置", "Conda", "condarc",
                   "tool", 60))
    add(ConfigSpec(home / ".docker" / "daemon.json", "Docker 配置", "Docker",
                   "docker_json", "tool", 70))
    return specs


def default_config_specs(home: Path | None = None) -> list[ConfigSpec]:
    home = Path(home or Path.home())
    if platform_support.is_windows():
        return _windows_config_specs(home)
    return [
        ConfigSpec(home / ".zshenv", "Shell 配置", "Shell", "shell",
                   "shell", 10),
        ConfigSpec(home / ".zprofile", "Shell 配置", "Shell", "shell",
                   "shell", 11),
        ConfigSpec(home / ".zshrc", "Shell 配置", "Shell", "shell",
                   "shell", 12),
        ConfigSpec(home / ".config" / "pip" / "pip.conf", "pip 配置", "pip",
                   "pip_ini", "tool", 20),
        ConfigSpec(home / ".config" / "uv" / "uv.toml", "uv 配置", "uv",
                   "uv_toml", "tool", 30),
        ConfigSpec(home / ".npmrc", "npm 配置", "npm / Node.js",
                   "npmrc", "tool", 40),
        ConfigSpec(home / ".gitconfig", "Git 配置", "Git", "gitconfig",
                   "tool", 50),
        ConfigSpec(home / ".config" / "git" / "config", "Git 配置", "Git",
                   "gitconfig", "tool", 51),
        ConfigSpec(home / ".condarc", "Conda 配置", "Conda", "condarc",
                   "tool", 60),
        ConfigSpec(home / ".docker" / "daemon.json", "Docker 配置", "Docker",
                   "docker_json", "tool", 70),
    ]


def project_env_specs(project_dirs: Iterable[str | os.PathLike], home: Path | None = None) -> list[ConfigSpec]:
    """Build .env specs for explicitly selected project directories only."""
    home = Path(home or Path.home())
    specs: list[ConfigSpec] = []
    seen: set[str] = set()
    for raw in list(project_dirs)[:MAX_PROJECT_DIRS]:
        try:
            directory = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if not directory.is_dir():
            continue
        for filename, label in ((".env", "项目 .env"), (".env.local", "项目 .env.local")):
            path = directory / filename
            key = str(path)
            if key in seen or not path.is_file():
                continue
            seen.add(key)
            specs.append(ConfigSpec(
                path, label, directory.name or "项目", "dotenv", "project", 90,
            ))
    return specs


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _read_text(path: Path) -> tuple[str | None, ScanNote | None]:
    try:
        st = path.stat()
    except OSError as exc:
        return None, ScanNote(str(path), f"无法读取文件状态：{exc}", "warn")
    if not stat.S_ISREG(st.st_mode):
        return None, ScanNote(str(path), "不是普通文件，已跳过", "warn")
    if st.st_size > MAX_FILE_BYTES:
        return None, ScanNote(
            str(path),
            f"文件超过 {MAX_FILE_BYTES // 1024} KB，已跳过以保持扫描轻量",
            "warn",
        )
    try:
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError as exc:
        return None, ScanNote(str(path), f"读取失败：{exc}", "warn")


def _strip_comment(value: str) -> str:
    """Remove an unquoted ``#``/``;`` comment from a simple config value."""
    value = value.strip()
    if not value:
        return value
    quote = ""
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char in {"#", ";"} and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
    return value


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


# Only expand stable, path-like references.  Expanding $PATH from the running
# process would turn every PATH assignment into a concatenated soup and make
# ordinary PATH growth look like a conflict.
_EXPANDABLE_NAMES = {
    "HOME", "USER", "LOGNAME", "XDG_CONFIG_HOME",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR",
    "TEMP", "TMP",
}
_EXPANDABLE_FOLDED = {name.casefold(): name for name in _EXPANDABLE_NAMES}


def _lookup_env(mapping: Mapping[str, str], name: str) -> str | None:
    if name in mapping:
        return str(mapping[name])
    canonical = _EXPANDABLE_FOLDED.get(name.casefold())
    if canonical is None:
        return None
    if canonical in mapping:
        return str(mapping[canonical])
    if platform_support.is_windows():
        folded = name.casefold()
        for key, item in mapping.items():
            if str(key).casefold() == folded:
                return str(item)
    return None


def _expand_value(value: str, env: Mapping[str, str] | None = None) -> str:
    value = value.strip()
    if not value:
        return value
    mapping = env if env is not None else os.environ

    def replace(match: re.Match[str]) -> str:
        name = (match.group(1) or match.group(2)
                or match.group(3) or match.group(4))
        if name.casefold() not in _EXPANDABLE_FOLDED:
            return match.group(0)
        found = _lookup_env(mapping, name)
        return found if found is not None else match.group(0)

    # Expand $env:VAR / ${env:VAR} / $VAR / ${VAR} without invoking a shell.
    value = re.sub(
        r"(?i)\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}|\$env:([A-Za-z_][A-Za-z0-9_]*)"
        r"|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)",
        replace,
        value,
    )
    # Command-style %VAR% references are also common in Windows snippets.
    def replace_percent(match: re.Match[str]) -> str:
        name = match.group(1)
        if name.casefold() not in _EXPANDABLE_FOLDED:
            return match.group(0)
        found = _lookup_env(mapping, name)
        return found if found is not None else match.group(0)

    value = re.sub(
        r"%([A-Za-z_][A-Za-z0-9_]*)%",
        replace_percent,
        value,
    )
    if value.startswith(("~/", "~\\")):
        home = (_lookup_env(mapping, "HOME")
                or _lookup_env(mapping, "USERPROFILE")
                or str(Path.home()))
        value = home + value[1:]
    return value


def _line_for(text: str, needle: str, *, start: int = 1) -> int | None:
    if not needle:
        return None
    for number, line in enumerate(text.splitlines(), start=1):
        if number < start:
            continue
        if needle in line:
            return number
    return None


# --------------------------------------------------------------------------
# Process environment
# --------------------------------------------------------------------------

def process_environment(environ: Mapping[str, str] | None = None) -> list[SourceRecord]:
    source = environ if environ is not None else os.environ
    records: list[SourceRecord] = []
    for key in sorted(source, key=str.upper):
        value = source.get(key)
        if value is None:
            continue
        records.append(SourceRecord(
            key=str(key),
            value=str(value),
            kind="process",
            label="当前进程环境",
            tool="当前进程",
            order=0,
            origin_key=str(key),
        ))
    return records


# --------------------------------------------------------------------------
# Shell / .env
# --------------------------------------------------------------------------

_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
# zsh uses lower-case arrays named ``path``/``fpath`` that are not environment
# variables until explicitly exported.  Ignore their array literals.
_IGNORED_SHELL_KEYS = {"path", "fpath", "manpath", "cdpath"}


def _shell_assignments(line: str, env: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """Parse one shell/dotenv line without evaluating it.

    ``shlex`` gives us sensible quote handling.  If the line is malformed we
    fall back to a conservative regular expression rather than failing the
    whole file.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return []
    try:
        lexer = shlex.shlex(stripped, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = "#"
        tokens = list(lexer)
    except ValueError:
        tokens = stripped.split()
    if tokens and tokens[0] in {"export", "declare", "typeset"}:
        tokens = tokens[1:]
    result: list[tuple[str, str]] = []
    for token in tokens:
        if token.startswith("-"):
            continue
        match = _ASSIGNMENT_RE.match(token)
        if not match:
            continue
        key, value = match.group(1), _unquote(match.group(2))
        if key in _IGNORED_SHELL_KEYS:
            continue
        result.append((key, _expand_value(value, env)))
    if result:
        return result
    # Fallback for values shlex could not tokenise cleanly.
    match = _ASSIGNMENT_RE.match(stripped)
    if match:
        key, value = match.group(1), _strip_comment(match.group(2))
        if key in _IGNORED_SHELL_KEYS:
            return []
        return [(key, _expand_value(_unquote(value), env))]
    return []


def parse_shell_text(
    text: str,
    spec: ConfigSpec,
    *,
    environ: Mapping[str, str] | None = None,
    kind: str | None = None,
    label: str | None = None,
) -> list[SourceRecord]:
    records: list[SourceRecord] = []
    actual_kind = kind or spec.kind
    actual_label = label or spec.label
    for number, line in enumerate(text.splitlines(), start=1):
        if len(line) > MAX_LINE_CHARS:
            continue
        for key, value in _shell_assignments(line, environ):
            records.append(SourceRecord(
                key=key,
                value=value,
                kind=actual_kind,
                label=actual_label,
                tool=spec.tool,
                path=str(spec.path),
                line=number,
                raw=line.strip()[:2000],
                order=spec.order,
                origin_key=key,
            ))
    return records


def parse_dotenv_text(
    text: str,
    spec: ConfigSpec,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[SourceRecord]:
    return parse_shell_text(
        text, spec, environ=environ, kind="project", label=spec.label,
    )


# --------------------------------------------------------------------------
# INI-style configs (pip)
# --------------------------------------------------------------------------

_INI_LINE_RE = re.compile(r"^\s*([^=:#]+?)\s*[:=]\s*(.*)$")
_INI_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")


def _parse_ini_lines(text: str) -> list[tuple[str, str, str, int]]:
    section = ""
    result: list[tuple[str, str, str, int]] = []
    last_index: int | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        match = _INI_SECTION_RE.match(line)
        if match:
            section = match.group(1).strip().lower()
            continue
        match = _INI_LINE_RE.match(line)
        if match:
            key = match.group(1).strip().lower()
            value = _strip_comment(match.group(2))
            result.append((section, key, value, number))
            last_index = len(result) - 1
            continue
        if last_index is not None and line[:1].isspace():
            section, key, old, first_line = result[last_index]
            result[last_index] = (section, key, old + " " + stripped, first_line)
    return result


PIP_MAPPING = {
    "index-url": ("PIP_INDEX_URL", "pip 包索引地址（镜像源）"),
    "extra-index-url": ("PIP_EXTRA_INDEX_URL", "pip 额外包索引地址"),
    "trusted-host": ("PIP_TRUSTED_HOST", "pip 信任的 Host（跳过证书校验的镜像）"),
    "proxy": ("PIP_PROXY", "pip 下载包时使用的代理"),
    "timeout": ("PIP_TIMEOUT", "pip 网络请求超时（秒）"),
    "default-timeout": ("PIP_DEFAULT_TIMEOUT", "pip 默认网络请求超时（秒）"),
}
PIP_PROXY_KEYS = {"PIP_PROXY"}


def parse_pip_text(text: str, spec: ConfigSpec) -> list[SourceRecord]:
    records: list[SourceRecord] = []
    for section, key, value, line in _parse_ini_lines(text):
        mapped = PIP_MAPPING.get(key)
        if not mapped:
            continue
        canonical, _ = mapped
        records.append(SourceRecord(
            key=canonical,
            value=value,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=line,
            raw=f"[{section}] {key} = {value}"[:2000] if section else f"{key} = {value}"[:2000],
            order=spec.order,
            origin_key=f"{section}.{key}" if section else key,
        ))
    return records


# --------------------------------------------------------------------------
# uv.toml
# --------------------------------------------------------------------------

def _toml_value_label(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _add_toml_urls(
    records: list[SourceRecord],
    text: str,
    spec: ConfigSpec,
    urls: list[str],
    *,
    default_key: str = "UV_INDEX_URL",
    extra_key: str = "UV_EXTRA_INDEX_URL",
    purpose: str = "",
) -> None:
    clean = [str(url).strip() for url in urls if str(url).strip()]
    if not clean:
        return
    first = clean[0]
    records.append(SourceRecord(
        key=default_key,
        value=first,
        kind="tool",
        label=spec.label,
        tool=spec.tool,
        path=str(spec.path),
        line=_line_for(text, first),
        raw=f"{default_key} = {first}"[:2000],
        order=spec.order,
        origin_key=default_key,
    ))
    if len(clean) > 1:
        joined = " ".join(clean[1:])
        records.append(SourceRecord(
            key=extra_key,
            value=joined,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=_line_for(text, clean[1]),
            raw=f"{extra_key} = {joined}"[:2000],
            order=spec.order,
            origin_key=extra_key,
        ))


def parse_uv_text(text: str, spec: ConfigSpec) -> list[SourceRecord]:
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return []
    records: list[SourceRecord] = []

    def add_scalar(table: Mapping, key: str, canonical: str) -> None:
        value = table.get(key)
        if value is None:
            return
        value_text = _toml_value_label(value)
        if not value_text:
            return
        records.append(SourceRecord(
            key=canonical,
            value=value_text,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=_line_for(text, key),
            raw=f"{key} = {value_text}"[:2000],
            order=spec.order,
            origin_key=key,
        ))

    root_urls: list[str] = []
    if isinstance(data.get("index-url"), str):
        root_urls.append(data["index-url"])
    if isinstance(data.get("default-index"), str):
        add_scalar(data, "default-index", "UV_DEFAULT_INDEX")
    if isinstance(data.get("extra-index-url"), str):
        adds = data["extra-index-url"].split()
        if adds:
            records.append(SourceRecord(
                key="UV_EXTRA_INDEX_URL", value=" ".join(adds), kind="tool",
                label=spec.label, tool=spec.tool, path=str(spec.path),
                line=_line_for(text, "extra-index-url"), order=spec.order,
                origin_key="extra-index-url", raw=f"extra-index-url = {data['extra-index-url']}"[:2000],
            ))
    pip_table = data.get("pip")
    if isinstance(pip_table, Mapping):
        if isinstance(pip_table.get("index-url"), str):
            root_urls.append(pip_table["index-url"])
        add_scalar(pip_table, "default-index", "UV_DEFAULT_INDEX")
        extra = pip_table.get("extra-index-url")
        if isinstance(extra, str):
            values = extra.split()
            if values:
                records.append(SourceRecord(
                    key="UV_EXTRA_INDEX_URL", value=" ".join(values), kind="tool",
                    label=spec.label, tool=spec.tool, path=str(spec.path),
                    line=_line_for(text, "extra-index-url"), order=spec.order,
                    origin_key="pip.extra-index-url", raw=f"extra-index-url = {extra}"[:2000],
                ))
    index_entries = data.get("index")
    if isinstance(index_entries, list):
        for entry in index_entries:
            if isinstance(entry, Mapping) and isinstance(entry.get("url"), str):
                root_urls.append(entry["url"])
    if root_urls:
        _add_toml_urls(records, text, spec, root_urls)
    return records


# --------------------------------------------------------------------------
# .npmrc
# --------------------------------------------------------------------------

_NPM_MAPPING = {
    "registry": ("NPM_CONFIG_REGISTRY", "npm 包索引地址（镜像源）"),
    "proxy": ("NPM_CONFIG_PROXY", "npm HTTP 代理"),
    "https-proxy": ("NPM_CONFIG_HTTPS_PROXY", "npm HTTPS 代理"),
    "noproxy": ("NPM_CONFIG_NOPROXY", "npm 不经过代理的地址列表"),
    "strict-ssl": ("NPM_CONFIG_STRICT_SSL", "npm 是否校验 HTTPS 证书"),
    "cafile": ("NODE_EXTRA_CA_CERTS", "Node.js 额外 CA 证书文件"),
}


def parse_npmrc_text(text: str, spec: ConfigSpec) -> list[SourceRecord]:
    records: list[SourceRecord] = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = _unquote(_strip_comment(value))
        scope = ""
        if key.startswith("@") and ":registry" in key:
            scope = key.split(":", 1)[0]
            canonical = "NPM_CONFIG_REGISTRY"
            purpose = f"npm {scope} 作用域镜像源"
        elif key in _NPM_MAPPING:
            canonical, purpose = _NPM_MAPPING[key]
        else:
            continue
        display_key = f"{canonical}[{scope}]" if scope else canonical
        records.append(SourceRecord(
            key=display_key,
            value=value,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=number,
            raw=f"{key} = {value}"[:2000],
            order=spec.order,
            origin_key=key,
        ))
    return records


# --------------------------------------------------------------------------
# Git config
# --------------------------------------------------------------------------

_GIT_SECTION_RE = re.compile(r'^\s*\[\s*([A-Za-z0-9_.-]+)(?:\s+"((?:\\.|[^"])*)")?\s*\]\s*$')
_GIT_KEY_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9.-]*)\s*=\s*(.*)$")


def _git_key_purpose(canonical: str) -> tuple[str, str]:
    """Return (category, purpose) for a canonical git config key."""
    low = canonical.lower()
    if low.endswith(".proxy") or ".proxy." in low or low == "git.core.gitproxy":
        return "代理", "Git 网络代理设置"
    if ".insteadof" in low or ".pushinsteadof" in low:
        return "镜像源", "Git URL 重写 / 镜像替换"
    if low.startswith("git.user."):
        return "开发工具", "Git 提交者身份"
    if low.startswith("git.credential."):
        return "开发工具", "Git 凭据存储设置"
    if low.startswith("git.remote."):
        return "开发工具", "Git 远程仓库地址"
    if low.startswith("git.core.sshcommand"):
        return "开发工具", "Git SSH 命令（不会读取 SSH 私钥）"
    if low.startswith("git.http.ssl") or low.startswith("git.http.version"):
        return "开发工具", "Git HTTPS 连接设置"
    if low.startswith("git.include."):
        return "开发工具", "Git 额外配置文件引用"
    return "开发工具", "Git 配置项"


def parse_gitconfig_text(text: str, spec: ConfigSpec) -> list[SourceRecord]:
    records: list[SourceRecord] = []
    section = ""
    subsection = ""
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        match = _GIT_SECTION_RE.match(line)
        if match:
            section = match.group(1).strip().lower()
            subsection = (match.group(2) or "").strip()
            continue
        match = _GIT_KEY_RE.match(line)
        if not match or not section:
            continue
        key = match.group(1).strip().lower()
        value = _strip_comment(match.group(2))
        value = _unquote(value)
        if not value:
            continue
        # Git subsections may contain a URL; keep them but shorten the display.
        sub = subsection.lower()
        canonical = f"git.{section}"
        if sub:
            canonical += f".{sub}"
        canonical += f".{key}"
        category, purpose = _git_key_purpose(canonical)
        records.append(SourceRecord(
            key=canonical,
            value=value,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=number,
            raw=f"[{section}{' \"' + subsection + '\"' if subsection else ''}] {key} = {value}"[:2000],
            order=spec.order,
            origin_key=f"{section}.{key}",
        ))
    return records


# --------------------------------------------------------------------------
# .condarc (small YAML subset)
# --------------------------------------------------------------------------

def _condarc_scalar(value: str) -> str:
    value = _unquote(_strip_comment(value))
    if value.startswith("[") and value.endswith("]"):
        items = [_unquote(item.strip()) for item in value[1:-1].split(",")]
        return ", ".join(item for item in items if item)
    return value


def _parse_condarc(text: str) -> tuple[dict[str, object], dict[str, int]]:
    root: dict[str, object] = {}
    lines: dict[str, int] = {}
    current: str | None = None
    proxy_map: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0 and ":" in stripped:
            key, rest = stripped.split(":", 1)
            key = key.strip()
            rest = rest.strip()
            current = key
            lines.setdefault(key, number)
            if rest:
                root[key] = _condarc_scalar(rest)
            else:
                root[key] = []
            continue
        if current is None:
            continue
        if stripped.startswith("- "):
            item = _condarc_scalar(stripped[2:])
            value = root.get(current)
            if not isinstance(value, list):
                value = []
                root[current] = value
            if item:
                value.append(item)
            continue
        if ":" in stripped:
            key, rest = stripped.split(":", 1)
            key = key.strip()
            if current == "proxy_servers":
                proxy_map[key.lower()] = _condarc_scalar(rest)
                lines.setdefault(f"proxy_servers.{key.lower()}", number)
            elif current:
                nested = root.get(current)
                if not isinstance(nested, dict):
                    nested = {}
                    root[current] = nested
                nested[key] = _condarc_scalar(rest)
    if proxy_map:
        root["proxy_servers"] = proxy_map
    return root, lines


CONDARC_MAPPING = {
    "channels": ("CONDA_CHANNELS", "镜像源", "Conda 搜索包时使用的频道"),
    "default_channels": ("CONDA_DEFAULT_CHANNELS", "镜像源", "Conda 默认包频道"),
    "channel_alias": ("CONDA_CHANNEL_ALIAS", "镜像源", "Conda 频道 URL 前缀 / 镜像"),
    "ssl_verify": ("CONDA_SSL_VERIFY", "开发工具", "Conda 是否校验 SSL 证书"),
    "proxy_servers.http": ("CONDA_HTTP_PROXY", "代理", "Conda HTTP 代理"),
    "proxy_servers.https": ("CONDA_HTTPS_PROXY", "代理", "Conda HTTPS 代理"),
}


def parse_condarc_text(text: str, spec: ConfigSpec) -> list[SourceRecord]:
    data, line_map = _parse_condarc(text)
    records: list[SourceRecord] = []
    for key, (canonical, _category, purpose) in CONDARC_MAPPING.items():
        if key.startswith("proxy_servers."):
            proxies = data.get("proxy_servers")
            if not isinstance(proxies, Mapping):
                continue
            value = proxies.get(key.split(".", 1)[1])
        else:
            value = data.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            value = ", ".join(str(item) for item in value if str(item))
        value_text = _toml_value_label(value)
        if not value_text:
            continue
        records.append(SourceRecord(
            key=canonical,
            value=value_text,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=line_map.get(key),
            raw=f"{key}: {value_text}"[:2000],
            order=spec.order,
            origin_key=key,
        ))
    return records


# --------------------------------------------------------------------------
# Docker daemon.json
# --------------------------------------------------------------------------

DOCKER_MAPPING = {
    "registry-mirrors": ("DOCKER_REGISTRY_MIRRORS", "镜像源", "Docker 镜像加速地址"),
    "insecure-registries": ("DOCKER_INSECURE_REGISTRIES", "开发工具", "Docker 允许的非 HTTPS Registry"),
    "data-root": ("DOCKER_DATA_ROOT", "开发工具", "Docker 数据存储目录"),
    "dns": ("DOCKER_DNS", "开发工具", "Docker 容器 DNS"),
    "hosts": ("DOCKER_HOSTS", "开发工具", "Docker daemon 监听地址"),
    "log-driver": ("DOCKER_LOG_DRIVER", "开发工具", "Docker 默认日志驱动"),
}
DOCKER_PROXY_MAPPING = {
    "httpProxy": ("DOCKER_HTTP_PROXY", "Docker HTTP 代理"),
    "httpsProxy": ("DOCKER_HTTPS_PROXY", "Docker HTTPS 代理"),
    "noProxy": ("DOCKER_NO_PROXY", "Docker 不经过代理的地址列表"),
}


def parse_docker_text(text: str, spec: ConfigSpec) -> list[SourceRecord]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(data, Mapping):
        return []
    records: list[SourceRecord] = []
    for key, (canonical, _category, purpose) in DOCKER_MAPPING.items():
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            text_value = ", ".join(str(item) for item in value if str(item))
        elif isinstance(value, bool):
            text_value = "true" if value else "false"
        else:
            text_value = str(value)
        if not text_value:
            continue
        records.append(SourceRecord(
            key=canonical,
            value=text_value,
            kind="tool",
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=_line_for(text, f'"{key}"'),
            raw=f'"{key}": {text_value}'[:2000],
            order=spec.order,
            origin_key=key,
        ))
    proxies = data.get("proxies")
    if isinstance(proxies, Mapping):
        for key, (canonical, purpose) in DOCKER_PROXY_MAPPING.items():
            value = proxies.get(key)
            if value is None:
                continue
            text_value = str(value)
            records.append(SourceRecord(
                key=canonical,
                value=text_value,
                kind="tool",
                label=spec.label,
                tool=spec.tool,
                path=str(spec.path),
                line=_line_for(text, key),
                raw=f'"{key}": {text_value}'[:2000],
                order=spec.order,
                origin_key=f"proxies.{key}",
            ))
    return records


# --------------------------------------------------------------------------
# PowerShell profiles
# --------------------------------------------------------------------------

_PS_ENV_ASSIGN_RE = re.compile(
    r"^\s*\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$",
    re.IGNORECASE,
)
_PS_SETENV_RE = re.compile(
    r"^\s*\[(?:System\.)?Environment\]::SetEnvironmentVariable\s*\((.*)\)\s*$",
    re.IGNORECASE,
)
_PS_QUOTED_RE = re.compile(
    r"'((?:[^']|'')*)'|\"((?:[^\"`]|`.)*)\""
)


def _powershell_value(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw[0] == "'":
        # Single-quoted PowerShell strings escape a quote by doubling it.
        end = 1
        out: list[str] = []
        while end < len(raw):
            if raw[end] == "'":
                if end + 1 < len(raw) and raw[end + 1] == "'":
                    out.append("'")
                    end += 2
                    continue
                break
            out.append(raw[end])
            end += 1
        return "".join(out)
    if raw[0] == '"':
        match = re.match(r'^"((?:[^"`]|`.)*)"', raw)
        if match:
            inner = match.group(1)
            return (inner.replace('`"', '"').replace("`$", "$")
                    .replace("``", "`"))
        return _unquote(raw)
    return _unquote(_strip_comment(raw))


def parse_powershell_text(
    text: str,
    spec: ConfigSpec,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[SourceRecord]:
    """Read simple ``$env:NAME = 'value'`` / Environment API assignments."""
    records: list[SourceRecord] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if len(line) > MAX_LINE_CHARS:
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key = ""
        raw_value = ""
        match = _PS_ENV_ASSIGN_RE.match(line)
        if match:
            key, raw_value = match.group(1), match.group(2)
        else:
            match = _PS_SETENV_RE.match(line)
            if match:
                args_text = match.group(1)
                values = [
                    (a if a or not b else b).replace("''", "'")
                    for a, b in _PS_QUOTED_RE.findall(args_text)
                ]
                if len(values) >= 2:
                    key, raw_value = values[0], values[1]
        if not key:
            continue
        value = _powershell_value(raw_value)
        value = _expand_value(value, environ)
        records.append(SourceRecord(
            key=key,
            value=value,
            kind=spec.kind,
            label=spec.label,
            tool=spec.tool,
            path=str(spec.path),
            line=number,
            raw=line.strip()[:2000],
            order=spec.order,
            origin_key=key,
        ))
    return records


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

PARSERS = {
    "shell": parse_shell_text,
    "dotenv": parse_dotenv_text,
    "pip_ini": parse_pip_text,
    "uv_toml": parse_uv_text,
    "npmrc": parse_npmrc_text,
    "gitconfig": parse_gitconfig_text,
    "condarc": parse_condarc_text,
    "docker_json": parse_docker_text,
    "powershell": parse_powershell_text,
}


def scan_sources(
    *,
    environ: Mapping[str, str] | None = None,
    project_dirs: Iterable[str | os.PathLike] = (),
    home: Path | None = None,
) -> SourceScan:
    """Collect the current process environment and all known config files."""
    scan = SourceScan(records=process_environment(environ))
    specs = default_config_specs(home) + project_env_specs(project_dirs, home)
    for spec in specs:
        path = spec.path
        if not path.exists():
            continue
        text, note = _read_text(path)
        if note is not None:
            scan.notes.append(note)
        if text is None:
            continue
        scan.files.append(str(path))
        parser = PARSERS.get(spec.parser)
        if parser is None:
            continue
        try:
            if spec.parser in {"shell", "dotenv", "powershell"}:
                scan.records.extend(parser(text, spec, environ=environ))
            else:
                scan.records.extend(parser(text, spec))
        except Exception as exc:  # a malformed optional file must not break the UI
            scan.notes.append(ScanNote(str(path), f"解析失败：{type(exc).__name__}: {exc}", "warn"))
    return scan