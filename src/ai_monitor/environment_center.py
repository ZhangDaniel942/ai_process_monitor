"""Classification, masking and conflict analysis for environment variables.

The collector in :mod:`env_sources` only yields raw declarations.  This module
turns them into one row per meaningful setting, decides which value is actually
effective, and detects duplicate / conflicting declarations.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from . import platform_support
from .env_sources import ScanNote, SourceRecord, SourceScan, scan_sources

CATEGORY_ALL = "全部分类"
CATEGORY_PROXY = "代理"
CATEGORY_MIRROR = "镜像源"
CATEGORY_DEV = "开发工具"
CATEGORY_OTHER = "其他"
CATEGORY_ORDER = [CATEGORY_PROXY, CATEGORY_MIRROR, CATEGORY_DEV, CATEGORY_OTHER]

SOURCE_ALL = "全部来源"
SOURCE_PROCESS = "当前进程"
SOURCE_SHELL = "Shell 配置"
SOURCE_TOOL = "工具配置"
SOURCE_PROJECT = "项目 .env"
SOURCE_ORDER = [SOURCE_PROCESS, SOURCE_SHELL, SOURCE_TOOL, SOURCE_PROJECT]

STATUS_ACTIVE = "生效中"
STATUS_CONFIG = "配置生效"
STATUS_SHELL = "Shell 配置"
STATUS_DECLARED = "仅声明"
STATUS_ORDER = [STATUS_ACTIVE, STATUS_CONFIG, STATUS_SHELL, STATUS_DECLARED]


@dataclass(frozen=True)
class KeyRule:
    category: str
    purpose: str
    tool: str


@dataclass(frozen=True)
class AliasRule:
    canonical: str
    category: str
    purpose: str
    tool: str


KNOWN_KEYS: dict[str, KeyRule] = {
    # Network proxies
    "HTTP_PROXY": KeyRule(CATEGORY_PROXY, "HTTP 请求使用的代理地址", "通用网络"),
    "HTTPS_PROXY": KeyRule(CATEGORY_PROXY, "HTTPS 请求使用的代理地址", "通用网络"),
    "ALL_PROXY": KeyRule(CATEGORY_PROXY, "所有协议通用的代理地址", "通用网络"),
    "NO_PROXY": KeyRule(CATEGORY_PROXY, "不经过代理的域名 / IP 列表", "通用网络"),
    "FTP_PROXY": KeyRule(CATEGORY_PROXY, "FTP 请求使用的代理地址", "通用网络"),
    "RSYNC_PROXY": KeyRule(CATEGORY_PROXY, "rsync 使用的代理地址", "通用网络"),
    "SOCKS_PROXY": KeyRule(CATEGORY_PROXY, "SOCKS 代理地址", "通用网络"),
    "GIT_PROXY_COMMAND": KeyRule(CATEGORY_PROXY, "Git 原生协议使用的代理命令", "Git"),
    # Homebrew
    "HOMEBREW_API_DOMAIN": KeyRule(CATEGORY_MIRROR, "Homebrew API 镜像 / 域名", "Homebrew"),
    "HOMEBREW_BOTTLE_DOMAIN": KeyRule(CATEGORY_MIRROR, "Homebrew 预编译包（bottle）镜像", "Homebrew"),
    "HOMEBREW_PREFIX": KeyRule(CATEGORY_DEV, "Homebrew 安装前缀", "Homebrew"),
    "HOMEBREW_CELLAR": KeyRule(CATEGORY_DEV, "Homebrew Cellar 目录", "Homebrew"),
    "HOMEBREW_REPOSITORY": KeyRule(CATEGORY_DEV, "Homebrew 仓库目录", "Homebrew"),
    # Python
    "PIP_INDEX_URL": KeyRule(CATEGORY_MIRROR, "pip 包索引地址（镜像源）", "pip"),
    "PIP_EXTRA_INDEX_URL": KeyRule(CATEGORY_MIRROR, "pip 额外包索引地址", "pip"),
    "PIP_TRUSTED_HOST": KeyRule(CATEGORY_MIRROR, "pip 信任的镜像 Host", "pip"),
    "PIP_PROXY": KeyRule(CATEGORY_PROXY, "pip 下载包时使用的代理", "pip"),
    "PIP_TIMEOUT": KeyRule(CATEGORY_DEV, "pip 网络请求超时（秒）", "pip"),
    "PIP_DEFAULT_TIMEOUT": KeyRule(CATEGORY_DEV, "pip 默认网络请求超时（秒）", "pip"),
    "PYTHONPATH": KeyRule(CATEGORY_DEV, "Python 模块搜索路径", "Python"),
    "PYTHONHOME": KeyRule(CATEGORY_DEV, "Python 运行时主目录", "Python"),
    "VIRTUAL_ENV": KeyRule(CATEGORY_DEV, "当前激活的 Python 虚拟环境", "Python"),
    "UV_INDEX_URL": KeyRule(CATEGORY_MIRROR, "uv 包索引地址（镜像源）", "uv"),
    "UV_EXTRA_INDEX_URL": KeyRule(CATEGORY_MIRROR, "uv 额外包索引地址", "uv"),
    "UV_DEFAULT_INDEX": KeyRule(CATEGORY_MIRROR, "uv 默认包索引", "uv"),
    "UV_CACHE_DIR": KeyRule(CATEGORY_DEV, "uv 缓存目录", "uv"),
    "CONDA_PREFIX": KeyRule(CATEGORY_DEV, "当前 Conda 环境目录", "Conda"),
    "CONDA_DEFAULT_ENV": KeyRule(CATEGORY_DEV, "当前 Conda 环境名称", "Conda"),
    "CONDA_CHANNELS": KeyRule(CATEGORY_MIRROR, "Conda 搜索包时使用的频道", "Conda"),
    "CONDA_DEFAULT_CHANNELS": KeyRule(CATEGORY_MIRROR, "Conda 默认包频道", "Conda"),
    "CONDA_CHANNEL_ALIAS": KeyRule(CATEGORY_MIRROR, "Conda 频道 URL 前缀 / 镜像", "Conda"),
    "CONDA_HTTP_PROXY": KeyRule(CATEGORY_PROXY, "Conda HTTP 代理", "Conda"),
    "CONDA_HTTPS_PROXY": KeyRule(CATEGORY_PROXY, "Conda HTTPS 代理", "Conda"),
    "CONDA_SSL_VERIFY": KeyRule(CATEGORY_DEV, "Conda 是否校验 SSL 证书", "Conda"),
    # Hugging Face
    "HF_ENDPOINT": KeyRule(CATEGORY_MIRROR, "Hugging Face Hub 端点 / 镜像地址", "Hugging Face"),
    "HF_HOME": KeyRule(CATEGORY_DEV, "Hugging Face 缓存根目录", "Hugging Face"),
    "HF_HUB_CACHE": KeyRule(CATEGORY_DEV, "Hugging Face 模型缓存目录", "Hugging Face"),
    "HF_TOKEN": KeyRule(CATEGORY_DEV, "Hugging Face 访问令牌（敏感）", "Hugging Face"),
    # Node / npm
    "NPM_CONFIG_REGISTRY": KeyRule(CATEGORY_MIRROR, "npm 包索引地址（镜像源）", "npm / Node.js"),
    "NPM_CONFIG_PROXY": KeyRule(CATEGORY_PROXY, "npm HTTP 代理", "npm / Node.js"),
    "NPM_CONFIG_HTTPS_PROXY": KeyRule(CATEGORY_PROXY, "npm HTTPS 代理", "npm / Node.js"),
    "NPM_CONFIG_NOPROXY": KeyRule(CATEGORY_PROXY, "npm 不经过代理的地址列表", "npm / Node.js"),
    "NPM_CONFIG_STRICT_SSL": KeyRule(CATEGORY_DEV, "npm 是否校验 HTTPS 证书", "npm / Node.js"),
    "NODE_EXTRA_CA_CERTS": KeyRule(CATEGORY_DEV, "Node.js 额外 CA 证书文件", "Node.js"),
    "NODE_OPTIONS": KeyRule(CATEGORY_DEV, "Node.js 启动参数", "Node.js"),
    "NVM_DIR": KeyRule(CATEGORY_DEV, "nvm 安装目录", "nvm"),
    # Go
    "GOPROXY": KeyRule(CATEGORY_MIRROR, "Go 模块代理（镜像源）", "Go"),
    "GOPRIVATE": KeyRule(CATEGORY_DEV, "Go 不走代理 / 校验的模块路径", "Go"),
    "GONOSUMDB": KeyRule(CATEGORY_DEV, "Go 跳过校验的模块路径", "Go"),
    "GOSUMDB": KeyRule(CATEGORY_DEV, "Go 模块校验数据库", "Go"),
    "GOFLAGS": KeyRule(CATEGORY_DEV, "Go 命令默认参数", "Go"),
    "GOPATH": KeyRule(CATEGORY_DEV, "Go 工作目录", "Go"),
    "GOMODCACHE": KeyRule(CATEGORY_DEV, "Go 模块缓存目录", "Go"),
    "GOCACHE": KeyRule(CATEGORY_DEV, "Go 构建缓存目录", "Go"),
    # Docker
    "DOCKER_HOST": KeyRule(CATEGORY_DEV, "Docker daemon 连接地址", "Docker"),
    "DOCKER_REGISTRY_MIRRORS": KeyRule(CATEGORY_MIRROR, "Docker 镜像加速地址", "Docker"),
    "DOCKER_INSECURE_REGISTRIES": KeyRule(CATEGORY_DEV, "Docker 允许的非 HTTPS Registry", "Docker"),
    "DOCKER_HTTP_PROXY": KeyRule(CATEGORY_PROXY, "Docker HTTP 代理", "Docker"),
    "DOCKER_HTTPS_PROXY": KeyRule(CATEGORY_PROXY, "Docker HTTPS 代理", "Docker"),
    "DOCKER_NO_PROXY": KeyRule(CATEGORY_PROXY, "Docker 不经过代理的地址列表", "Docker"),
    "DOCKER_DATA_ROOT": KeyRule(CATEGORY_DEV, "Docker 数据存储目录", "Docker"),
    "DOCKER_DNS": KeyRule(CATEGORY_DEV, "Docker 容器 DNS", "Docker"),
    "DOCKER_HOSTS": KeyRule(CATEGORY_DEV, "Docker daemon 监听地址", "Docker"),
    "DOCKER_LOG_DRIVER": KeyRule(CATEGORY_DEV, "Docker 默认日志驱动", "Docker"),
    # Other common mirrors
    "RUSTUP_DIST_SERVER": KeyRule(CATEGORY_MIRROR, "Rust 工具链下载镜像", "Rust"),
    "RUSTUP_UPDATE_ROOT": KeyRule(CATEGORY_MIRROR, "Rust 工具链更新镜像", "Rust"),
    "CARGO_REGISTRIES_CRATES_IO_INDEX": KeyRule(CATEGORY_MIRROR, "Cargo crates.io 索引镜像", "Rust"),
    "MAVEN_OPTS": KeyRule(CATEGORY_DEV, "Maven JVM 参数", "Maven"),
    "GRADLE_USER_HOME": KeyRule(CATEGORY_DEV, "Gradle 用户目录", "Gradle"),
    "JAVA_HOME": KeyRule(CATEGORY_DEV, "Java 安装目录", "Java"),
    "ANDROID_HOME": KeyRule(CATEGORY_DEV, "Android SDK 目录", "Android"),
    "ANDROID_SDK_ROOT": KeyRule(CATEGORY_DEV, "Android SDK 根目录", "Android"),
    # Shell / Windows basics, kept as "other" instead of a mirror.
    "PATH": KeyRule(CATEGORY_OTHER, "可执行程序的搜索路径", "macOS / Shell"),
    "SHELL": KeyRule(CATEGORY_OTHER, "当前登录 Shell", "macOS / Shell"),
    "TERM": KeyRule(CATEGORY_OTHER, "终端类型", "macOS / Shell"),
    "LANG": KeyRule(CATEGORY_OTHER, "系统语言 / 编码", "macOS"),
    "LC_ALL": KeyRule(CATEGORY_OTHER, "系统语言 / 编码覆盖", "macOS"),
    "TMPDIR": KeyRule(CATEGORY_OTHER, "临时文件目录", "macOS"),
    "TEMP": KeyRule(CATEGORY_OTHER, "临时文件目录", "Windows"),
    "TMP": KeyRule(CATEGORY_OTHER, "临时文件目录", "Windows"),
    "HOME": KeyRule(CATEGORY_OTHER, "用户主目录", "macOS"),
    "USER": KeyRule(CATEGORY_OTHER, "当前用户名", "macOS"),
    "USERPROFILE": KeyRule(CATEGORY_OTHER, "用户主目录", "Windows"),
    "APPDATA": KeyRule(CATEGORY_OTHER, "漫游应用数据目录（Roaming）", "Windows"),
    "LOCALAPPDATA": KeyRule(CATEGORY_OTHER, "本地应用数据目录（Local）", "Windows"),
    "SYSTEMROOT": KeyRule(CATEGORY_OTHER, "Windows 系统目录", "Windows"),
    "WINDIR": KeyRule(CATEGORY_OTHER, "Windows 系统目录", "Windows"),
    "PATHEXT": KeyRule(CATEGORY_OTHER, "可执行文件扩展名列表", "Windows"),
    "COMSPEC": KeyRule(CATEGORY_OTHER, "命令解释器路径", "Windows"),
    "PSMODULEPATH": KeyRule(CATEGORY_OTHER, "PowerShell 模块搜索路径", "PowerShell"),
}

# These labels depend on the host platform even when tests patch platform
# detection after import.
_PLATFORM_SHELL_KEYS = {"PATH", "SHELL", "TERM"}
_PLATFORM_OS_KEYS = {"LANG", "LC_ALL", "TMPDIR", "HOME", "USER"}

# Lower-case proxy variables are common in curl / libcurl.  They share the
# canonical upper-case key so duplicates and conflicts are visible.
PROXY_ALIASES = {
    "http_proxy": "HTTP_PROXY",
    "https_proxy": "HTTPS_PROXY",
    "all_proxy": "ALL_PROXY",
    "no_proxy": "NO_PROXY",
    "ftp_proxy": "FTP_PROXY",
}

# PATH-like variables are intentionally appended to by many tools; differing
# declarations are normal, not a conflict.
AGGREGATE_KEYS = {"PATH", "PYTHONPATH", "MANPATH", "CDPATH", "FPATH"}

GIT_RULES: dict[str, AliasRule] = {
    "git.http.proxy": AliasRule("git.http.proxy", CATEGORY_PROXY, "Git 通过 HTTP 拉取代码时使用的代理", "Git"),
    "git.https.proxy": AliasRule("git.https.proxy", CATEGORY_PROXY, "Git 通过 HTTPS 拉取代码时使用的代理", "Git"),
    "git.core.gitproxy": AliasRule("git.core.gitproxy", CATEGORY_PROXY, "Git 原生协议代理命令", "Git"),
    "git.http.sslverify": AliasRule("git.http.sslverify", CATEGORY_DEV, "Git HTTPS 证书校验", "Git"),
    "git.user.name": AliasRule("git.user.name", CATEGORY_DEV, "Git 提交者名称", "Git"),
    "git.user.email": AliasRule("git.user.email", CATEGORY_DEV, "Git 提交者邮箱", "Git"),
    "git.credential.helper": AliasRule("git.credential.helper", CATEGORY_DEV, "Git 凭据存储方式", "Git"),
    "git.core.sshcommand": AliasRule("git.core.sshcommand", CATEGORY_DEV, "Git SSH 命令（不会读取 SSH 私钥）", "Git"),
}

SENSITIVE_KEY_RE = re.compile(
    r"(?:^|[._-])(?:api[_-]?key|apikey|access[_-]?key|secret|client[_-]?secret|"
    r"token|password|passwd|credential|credentials|auth|authorization|"
    r"private[_-]?key|cookie|license[_-]?key)(?:$|[._-])",
    re.IGNORECASE,
)
SENSITIVE_COMPACT_RE = re.compile(
    r"(?:APIKEY|ACCESSKEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|AUTH|"
    r"PRIVATEKEY|COOKIE|LICENSEKEY)",
    re.IGNORECASE,
)
TOKEN_VALUE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AKIA[0-9A-Z]{16})"
)
URL_CREDENTIAL_RE = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<user>[^/@:\s]+):(?P<password>[^/@\s]+)@"
)


@dataclass
class EnvironmentItem:
    key: str
    category: str
    purpose: str
    tool: str
    sources: list[SourceRecord]
    effective_value: str | None
    declared_value: str | None
    effective_label: str
    status: str
    sensitive: bool
    conflict: bool
    duplicate: bool
    source_kinds: set[str]
    primary_path: str | None
    primary_line: int | None
    source_summary: str
    aliases: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def conflict_count(self) -> int:
        return len(self.distinct_values)

    @property
    def distinct_values(self) -> list[str]:
        values: list[str] = []
        for record in self.sources:
            if record.value not in values:
                values.append(record.value)
        return values

    @property
    def source_count(self) -> int:
        return len(self.sources)

    @property
    def issue_text(self) -> str:
        if self.conflict:
            return f"冲突 · {len(self.distinct_values)}"
        if self.duplicate:
            return f"重复 · {self.source_count}"
        return "—"

    @property
    def config_files(self) -> list[str]:
        result: list[str] = []
        for record in self.sources:
            if record.path and record.path not in result:
                result.append(record.path)
        return result

    def display_key(self) -> str:
        return self.key


@dataclass
class EnvironmentSnapshot:
    items: list[EnvironmentItem]
    files: list[str]
    notes: list[ScanNote]
    process_variables: int
    scanned_at: float = field(default_factory=time.time)

    @property
    def conflict_count(self) -> int:
        return sum(item.conflict for item in self.items)

    @property
    def duplicate_count(self) -> int:
        return sum(item.duplicate and not item.conflict for item in self.items)

    @property
    def sensitive_count(self) -> int:
        return sum(item.sensitive for item in self.items)


def canonical_key(key: str) -> str:
    raw = str(key).strip()
    if raw[:5].lower() == "$env:":
        raw = raw[5:]
    if raw in PROXY_ALIASES:
        return PROXY_ALIASES[raw]
    if raw.lower() in PROXY_ALIASES:
        return PROXY_ALIASES[raw.lower()]
    if raw.lower().startswith("git."):
        return raw.lower()
    # Environment variable names are conventionally upper-case (and Windows
    # treats them case-insensitively); folding lets lower-case proxy aliases
    # and tool-generated keys share a row.
    return raw.upper()


def _category_for(key: str) -> str:
    rule = KNOWN_KEYS.get(key)
    if rule is not None:
        return rule.category
    if key in GIT_RULES:
        return GIT_RULES[key].category
    if key.startswith("git."):
        if key.endswith(".proxy") or ".proxy." in key or key == "git.core.gitproxy":
            return CATEGORY_PROXY
        if ".insteadof" in key or ".pushinsteadof" in key:
            return CATEGORY_MIRROR
        return CATEGORY_DEV
    upper = key.upper()
    if upper.endswith(("_PROXY", "PROXY")):
        return CATEGORY_PROXY
    if upper.endswith(("_INDEX_URL", "_MIRROR", "_MIRRORS", "_REGISTRY",
                       "_ENDPOINT", "_CHANNEL_ALIAS", "_CHANNELS",
                       "_DIST_SERVER", "_UPDATE_ROOT")):
        return CATEGORY_MIRROR
    if upper in {"GOPROXY", "GOSUMDB"}:
        return CATEGORY_MIRROR
    if upper.endswith(("_HOME", "_ROOT", "_PATH", "_HOST", "_PREFIX",
                       "_CELLAR", "_REPOSITORY", "_CACHE", "_CACHE_DIR",
                       "_DIR", "_PREFIX", "_ENV")):
        return CATEGORY_DEV
    if upper in {"HOMEBREW_PREFIX", "HOMEBREW_CELLAR", "HOMEBREW_REPOSITORY",
                 "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV",
                 "JAVA_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT"}:
        return CATEGORY_DEV
    return CATEGORY_OTHER


def _purpose_for(key: str, category: str) -> str:
    rule = KNOWN_KEYS.get(key)
    if rule is not None:
        return rule.purpose
    if key in GIT_RULES:
        return GIT_RULES[key].purpose
    if key.startswith("git."):
        if ".insteadof" in key or ".pushinsteadof" in key:
            return "Git URL 重写 / 镜像替换"
        if key.startswith("git.remote."):
            return "Git 远程仓库地址"
        if key.startswith("git.credential."):
            return "Git 凭据存储设置"
        if key.startswith("git.user."):
            return "Git 提交者身份"
        if key.startswith("git.core.sshcommand"):
            return "Git SSH 命令（不会读取 SSH 私钥）"
        return "Git 配置项"
    if category == CATEGORY_PROXY:
        return "网络请求使用的代理设置"
    if category == CATEGORY_MIRROR:
        return "包索引 / 镜像源地址"
    if category == CATEGORY_DEV:
        return "开发工具的运行环境变量"
    return "普通环境变量"


def _tool_for(key: str) -> str:
    platform_name = platform_support.platform_name()
    if key in _PLATFORM_SHELL_KEYS:
        return f"{platform_name} / Shell"
    if key in _PLATFORM_OS_KEYS:
        return platform_name
    rule = KNOWN_KEYS.get(key)
    if rule is not None:
        return rule.tool
    if key in GIT_RULES:
        return GIT_RULES[key].tool
    if key.startswith("git."):
        return "Git"
    if key.startswith("PIP_"):
        return "pip"
    if key.startswith("UV_"):
        return "uv"
    if key.startswith("CONDA_"):
        return "Conda"
    if key.startswith("HF_"):
        return "Hugging Face"
    if key.startswith("NPM_") or key.startswith("NODE_"):
        return "npm / Node.js"
    if key.startswith("GO"):
        return "Go"
    if key.startswith("DOCKER_"):
        return "Docker"
    if key.startswith("HOMEBREW_"):
        return "Homebrew"
    return "系统 / 通用"


# These contain "AUTH" but reference a local socket / agent, not a secret.
NOT_SENSITIVE_KEYS = {
    "SSH_AUTH_SOCK",
    "GPG_AGENT_INFO",
    "DBUS_SESSION_BUS_ADDRESS",
}


def is_sensitive_key(key: str) -> bool:
    if key.upper() in NOT_SENSITIVE_KEYS:
        return False
    low = key.lower()
    if low.startswith("git.credential.") and low.endswith(
        (".helper", ".username", ".usehttppath")
    ):
        return False
    if SENSITIVE_KEY_RE.search(key):
        return True
    normalized = re.sub(r"[^A-Za-z0-9]", "", key)
    return bool(SENSITIVE_COMPACT_RE.search(normalized))


def _redact_url_credentials(value: str) -> str:
    return URL_CREDENTIAL_RE.sub(
        lambda match: f"{match.group('scheme')}{match.group('user')}:••••••@",
        value,
    )


def value_looks_sensitive(value: str) -> bool:
    if not value:
        return False
    if TOKEN_VALUE_RE.search(value):
        return True
    if URL_CREDENTIAL_RE.search(value):
        return True
    low = value.lower()
    if low.startswith(("bearer ", "basic ")) and len(value) > 16:
        return True
    if "authorization:" in low and any(part in low for part in ("bearer", "token")):
        return True
    return False


def mask_value(value: str | None, *, sensitive: bool = False, reveal: bool = False) -> str:
    """Return a display-safe value.

    Non-sensitive URLs with embedded credentials still have their password
    redacted.  Sensitive values are completely masked unless the user has
    explicitly chosen to reveal them in the detail panel.
    """
    if value is None:
        return "—"
    text = str(value)
    if text == "":
        return "（空）"
    if sensitive and not reveal:
        # Keep the scheme / host visible for URLs with embedded credentials,
        # but hide the password.  Pure tokens and keys are fully masked.
        if URL_CREDENTIAL_RE.search(text):
            return _redact_url_credentials(text)
        return "••••••••"
    return _redact_url_credentials(text)


def _choose_effective(records: list[SourceRecord]) -> tuple[SourceRecord | None, str | None]:
    process = [record for record in records if record.kind == "process"]
    if process:
        return process[0], None
    shell = [record for record in records if record.kind == "shell"]
    if shell:
        return shell[0], None
    tool = [record for record in records if record.kind == "tool"]
    if tool:
        return tool[0], None
    project = [record for record in records if record.kind == "project"]
    if project:
        return None, project[0].value
    return None, None


def _status_for(record: SourceRecord | None) -> str:
    if record is None:
        return STATUS_DECLARED
    if record.kind == "process":
        return STATUS_ACTIVE
    if record.kind == "tool":
        return STATUS_CONFIG
    if record.kind == "shell":
        return STATUS_SHELL
    return STATUS_DECLARED


def _source_summary(records: list[SourceRecord]) -> str:
    labels: list[str] = []
    for record in records:
        if record.kind == "process":
            label = "当前进程"
        elif record.kind == "shell":
            label = Path(record.path).name if record.path else record.label
        elif record.kind == "tool":
            label = record.label
            if record.path:
                label += f" · {Path(record.path).name}"
        else:
            label = "项目 .env"
        if label not in labels:
            labels.append(label)
    if not labels:
        return "—"
    if len(labels) == 1:
        return labels[0]
    if len(labels) == 2:
        return " · ".join(labels)
    return " · ".join(labels[:2]) + f" +{len(labels) - 2}"


def _source_kinds(records: list[SourceRecord]) -> set[str]:
    kinds: set[str] = set()
    for record in records:
        if record.kind == "process":
            kinds.add(SOURCE_PROCESS)
        elif record.kind == "shell":
            kinds.add(SOURCE_SHELL)
        elif record.kind == "tool":
            kinds.add(SOURCE_TOOL)
        else:
            kinds.add(SOURCE_PROJECT)
    return kinds


def _primary_source(records: list[SourceRecord]) -> SourceRecord | None:
    for kind in ("shell", "tool", "project", "process"):
        for record in records:
            if record.kind == kind:
                return record
    return records[0] if records else None


def _declared_source(records: list[SourceRecord]) -> SourceRecord | None:
    for kind in ("shell", "tool", "project", "process"):
        for record in records:
            if record.kind == kind:
                return record
    return None


def _normalise_aliases(records: list[SourceRecord]) -> list[str]:
    keys: list[str] = []
    for record in records:
        if record.key not in keys:
            keys.append(record.key)
    return keys if len(keys) > 1 else []


def build_items(scan: SourceScan) -> list[EnvironmentItem]:
    grouped: dict[str, list[SourceRecord]] = {}
    for record in scan.records:
        canonical = canonical_key(record.key)
        grouped.setdefault(canonical, []).append(record)

    items: list[EnvironmentItem] = []
    for key, records in grouped.items():
        records.sort(key=lambda record: (record.order, record.path or "", record.line or 0, record.key))
        category = _category_for(key)
        purpose = _purpose_for(key, category)
        tool = _tool_for(key)
        values = {record.value for record in records}
        conflict = len(values) > 1 and key not in AGGREGATE_KEYS
        duplicate = len(records) > 1
        sensitive = is_sensitive_key(key) or any(
            value_looks_sensitive(record.value) for record in records
        )
        effective_record, declaration_only = _choose_effective(records)
        declared_record = _declared_source(records)
        effective_value = effective_record.value if effective_record is not None else declaration_only
        declared_value = declared_record.value if declared_record is not None else None
        status = _status_for(effective_record)
        primary = _primary_source(records)
        aliases = _normalise_aliases(records)
        notes: list[str] = []
        if conflict:
            notes.append("同一配置项在不同来源中存在不同取值。")
        if duplicate:
            notes.append(f"共检测到 {len(records)} 处声明。")
        if status == STATUS_SHELL:
            shell_name = ("PowerShell / Shell"
                          if platform_support.is_windows() else "Shell")
            notes.append(
                f"{shell_name} 配置通常只对新开的终端生效，当前 Monitor 进程没有继承。"
            )
        elif status == STATUS_DECLARED:
            notes.append("该值来自项目 .env，需要由项目加载器读取，不会自动注入当前进程。")
        elif status == STATUS_CONFIG:
            notes.append("该值由对应工具读取配置文件生效。")
        elif status == STATUS_ACTIVE:
            notes.append("当前 Monitor 进程已继承该环境变量。")

        items.append(EnvironmentItem(
            key=key,
            category=category,
            purpose=purpose,
            tool=tool,
            sources=records,
            effective_value=effective_value,
            declared_value=declared_value,
            effective_label=(effective_record.label if effective_record is not None else "配置文件声明"),
            status=status,
            sensitive=sensitive,
            conflict=conflict,
            duplicate=duplicate,
            source_kinds=_source_kinds(records),
            primary_path=primary.path if primary is not None else None,
            primary_line=primary.line if primary is not None else None,
            source_summary=_source_summary(records),
            aliases=aliases,
            notes=notes,
        ))

    category_rank = {name: index for index, name in enumerate(CATEGORY_ORDER)}
    items.sort(key=lambda item: (
        category_rank.get(item.category, len(CATEGORY_ORDER)),
        item.key.lower(),
    ))
    return items


def collect_environment(
    *,
    environ: Mapping[str, str] | None = None,
    project_dirs: Iterable[str | os.PathLike] = (),
    home: Path | None = None,
) -> EnvironmentSnapshot:
    scan = scan_sources(environ=environ, project_dirs=project_dirs, home=home)
    items = build_items(scan)
    env = environ if environ is not None else os.environ
    return EnvironmentSnapshot(
        items=items,
        files=scan.files,
        notes=scan.notes,
        process_variables=len(env),
    )


def format_scanned_time(timestamp: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(timestamp))


def abbreviate_path(path: str | None, home: Path | None = None) -> str:
    if not path:
        return "—"
    text = str(path)
    home_text = str(Path(home or Path.home())).rstrip("/\\")
    if not home_text:
        return text
    folded = ((lambda value: value.casefold())
              if platform_support.is_windows() else (lambda value: value))
    if folded(text.rstrip("/\\")) == folded(home_text):
        return "~"
    for sep in ("/", "\\"):
        prefix = home_text + sep
        if folded(text).startswith(folded(prefix)):
            return "~" + text[len(home_text):]
    return text