"""Tests for the Environment Configuration Center backend."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ai_monitor.env_sources import (
    ConfigSpec,
    SourceRecord,
    SourceScan,
    parse_condarc_text,
    parse_docker_text,
    parse_dotenv_text,
    parse_gitconfig_text,
    parse_npmrc_text,
    parse_pip_text,
    parse_shell_text,
    parse_uv_text,
)
from ai_monitor.environment_center import (
    CATEGORY_MIRROR,
    CATEGORY_PROXY,
    STATUS_ACTIVE,
    STATUS_CONFIG,
    STATUS_DECLARED,
    STATUS_SHELL,
    build_items,
    collect_environment,
    is_sensitive_key,
    mask_value,
)


def spec(path: Path, parser: str, *, tool: str = "测试工具", kind: str = "tool") -> ConfigSpec:
    return ConfigSpec(path, "测试配置", tool, parser, kind, 20)


class ParserTests(unittest.TestCase):
    def test_shell_parser_quotes_comments_and_path_array(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".zshrc"
            text = (
                "# comment\n"
                'export HTTPS_PROXY="http://127.0.0.1:7897" # proxy\n'
                "export PATH=\"$HOME/.local/bin:$PATH\"\n"
                'path=("$HOME/.qoder" ${path:#"$HOME/.qoder"})\n'
                "export EMPTY_VALUE=\n"
                "export API_KEY=sk-'secret-value'\n"
            )
            records = parse_shell_text(
                text,
                spec(path, "shell", tool="Shell", kind="shell"),
                environ={"HOME": str(Path.home())},
            )
            values = {record.key: record.value for record in records}
            self.assertEqual(values["HTTPS_PROXY"], "http://127.0.0.1:7897")
            self.assertEqual(values["PATH"], f"{Path.home()}/.local/bin:$PATH")
            self.assertNotIn("path", values)
            self.assertEqual(values["EMPTY_VALUE"], "")
            self.assertIn("sk-", values["API_KEY"])

    def test_pip_ini(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pip.conf"
            text = (
                "[global]\n"
                "index-url = https://pypi.tuna.tsinghua.edu.cn/simple\n"
                "extra-index-url = https://example.invalid/simple\n"
                "proxy = http://127.0.0.1:7897\n"
                "trusted-host = pypi.tuna.tsinghua.edu.cn\n"
            )
            records = parse_pip_text(text, spec(path, "pip_ini", tool="pip", kind="tool"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["PIP_INDEX_URL"], "https://pypi.tuna.tsinghua.edu.cn/simple")
            self.assertEqual(values["PIP_EXTRA_INDEX_URL"], "https://example.invalid/simple")
            self.assertEqual(values["PIP_PROXY"], "http://127.0.0.1:7897")
            self.assertEqual(records[0].line, 2)

    def test_npmrc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".npmrc"
            text = "registry=https://registry.npmmirror.com\nproxy=http://127.0.0.1:7897\nstrict-ssl=false\n"
            records = parse_npmrc_text(text, spec(path, "npmrc", tool="npm", kind="tool"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["NPM_CONFIG_REGISTRY"], "https://registry.npmmirror.com")
            self.assertEqual(values["NPM_CONFIG_PROXY"], "http://127.0.0.1:7897")
            self.assertEqual(values["NPM_CONFIG_STRICT_SSL"], "false")

    def test_gitconfig_proxy_and_mirror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".gitconfig"
            text = (
                "[user]\n"
                "    name = Test User\n"
                "    email = test@example.com\n"
                "[http]\n"
                "    proxy = http://127.0.0.1:7897\n"
                "    sslVerify = true\n"
                '[url "https://github.com/"]\n'
                "    insteadOf = git@github.com:\n"
            )
            records = parse_gitconfig_text(text, spec(path, "gitconfig", tool="Git", kind="tool"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["git.user.name"], "Test User")
            self.assertEqual(values["git.http.proxy"], "http://127.0.0.1:7897")
            self.assertEqual(values["git.url.https://github.com/.insteadof"], "git@github.com:")
            self.assertFalse(is_sensitive_key("git.credential.https://github.com.helper"))

    def test_condarc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".condarc"
            text = (
                "channels:\n"
                "  - conda-forge\n"
                "  - defaults\n"
                "channel_alias: https://mirrors.tuna.tsinghua.edu.cn/anaconda\n"
                "proxy_servers:\n"
                "  http: http://127.0.0.1:7897\n"
                "  https: http://127.0.0.1:7897\n"
            )
            records = parse_condarc_text(text, spec(path, "condarc", tool="Conda", kind="tool"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["CONDA_CHANNELS"], "conda-forge, defaults")
            self.assertEqual(values["CONDA_CHANNEL_ALIAS"], "https://mirrors.tuna.tsinghua.edu.cn/anaconda")
            self.assertEqual(values["CONDA_HTTP_PROXY"], "http://127.0.0.1:7897")
            self.assertEqual(values["CONDA_HTTPS_PROXY"], "http://127.0.0.1:7897")

    def test_docker_daemon_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daemon.json"
            text = (
                '{"registry-mirrors": ["https://docker.mirrors.ustc.edu.cn"],'
                ' "proxies": {"httpProxy": "http://127.0.0.1:7897",'
                ' "httpsProxy": "http://127.0.0.1:7897"}}'
            )
            records = parse_docker_text(text, spec(path, "docker_json", tool="Docker", kind="tool"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["DOCKER_REGISTRY_MIRRORS"], "https://docker.mirrors.ustc.edu.cn")
            self.assertEqual(values["DOCKER_HTTP_PROXY"], "http://127.0.0.1:7897")

    def test_uv_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uv.toml"
            text = (
                'index-url = "https://pypi.tuna.tsinghua.edu.cn/simple"\n'
                "extra-index-url = \"https://example.invalid/simple\"\n"
            )
            records = parse_uv_text(text, spec(path, "uv_toml", tool="uv", kind="tool"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["UV_INDEX_URL"], "https://pypi.tuna.tsinghua.edu.cn/simple")
            self.assertEqual(values["UV_EXTRA_INDEX_URL"], "https://example.invalid/simple")

    def test_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            text = "export DATABASE_URL=postgres://user:secret@localhost/db\nAPI_KEY=abcdef\n"
            records = parse_dotenv_text(text, spec(path, "dotenv", tool="项目", kind="project"))
            values = {record.key: record.value for record in records}
            self.assertEqual(values["API_KEY"], "abcdef")
            self.assertIn("secret", values["DATABASE_URL"])


class AnalysisTests(unittest.TestCase):
    def test_conflict_effective_and_duplicate(self) -> None:
        scan = SourceScan(records=[
            SourceRecord("HTTP_PROXY", "http://process:7897", "process", "当前进程环境", order=0),
            SourceRecord("HTTP_PROXY", "http://file:7897", "shell", "Shell 配置", path="/tmp/.zshrc", line=3, order=12),
            SourceRecord("PIP_INDEX_URL", "https://shell/simple", "shell", "Shell 配置", path="/tmp/.zshrc", line=8, order=12),
            SourceRecord("PIP_INDEX_URL", "https://pip/simple", "tool", "pip 配置", path="/tmp/pip.conf", line=2, order=20),
            SourceRecord("NPM_CONFIG_REGISTRY", "https://registry.npmmirror.com", "tool", "npm 配置", path="/tmp/.npmrc", line=1, order=40),
            SourceRecord("PATH", "/bin", "process", "当前进程环境", order=0),
            SourceRecord("PATH", "/usr/bin:$PATH", "shell", "Shell 配置", path="/tmp/.zshrc", line=10, order=12),
        ])
        items = {item.key: item for item in build_items(scan)}
        proxy = items["HTTP_PROXY"]
        self.assertTrue(proxy.conflict)
        self.assertEqual(proxy.status, STATUS_ACTIVE)
        self.assertEqual(proxy.effective_value, "http://process:7897")
        self.assertEqual(proxy.category, CATEGORY_PROXY)

        pip = items["PIP_INDEX_URL"]
        self.assertTrue(pip.conflict)
        self.assertEqual(pip.status, STATUS_SHELL)
        self.assertEqual(pip.effective_value, "https://shell/simple")
        self.assertEqual(pip.category, CATEGORY_MIRROR)

        npm = items["NPM_CONFIG_REGISTRY"]
        self.assertEqual(npm.status, STATUS_CONFIG)
        self.assertFalse(npm.conflict)

        path = items["PATH"]
        self.assertTrue(path.duplicate)
        self.assertFalse(path.conflict)

    def test_project_only_and_sensitive_masking(self) -> None:
        scan = SourceScan(records=[
            SourceRecord("PROJECT_ONLY", "https://example.invalid", "project", "项目 .env", path="/tmp/project/.env", line=1, order=90),
            SourceRecord("OPENAI_API_KEY", "sk-abcdefghijklmnopqrstuvwxyz", "process", "当前进程环境", order=0),
            SourceRecord("HTTP_PROXY", "http://user:password@proxy:7897", "process", "当前进程环境", order=0),
        ])
        items = {item.key: item for item in build_items(scan)}
        self.assertEqual(items["PROJECT_ONLY"].status, STATUS_DECLARED)
        self.assertTrue(items["OPENAI_API_KEY"].sensitive)
        self.assertEqual(mask_value(items["OPENAI_API_KEY"].effective_value, sensitive=True), "••••••••")
        self.assertNotIn("password", mask_value("http://user:password@proxy:7897"))
        self.assertFalse(is_sensitive_key("SECURITYSESSIONID"))

    def test_discovery_stays_within_known_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            project = Path(tmp) / "project"
            home.mkdir()
            project.mkdir()
            (home / ".zshrc").write_text("export HTTPS_PROXY=http://127.0.0.1:7897\n", encoding="utf-8")
            (home / ".gitconfig").write_text("[http]\n proxy = http://127.0.0.1:7897\n", encoding="utf-8")
            pip_dir = home / ".config" / "pip"
            pip_dir.mkdir(parents=True)
            (pip_dir / "pip.conf").write_text("[global]\nindex-url = https://pypi.example/simple\n", encoding="utf-8")
            (project / ".env").write_text("API_TOKEN=secret-token\n", encoding="utf-8")
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir()
            (ssh_dir / "id_rsa").write_text("PRIVATE KEY MUST NOT BE READ\n", encoding="utf-8")
            before = {path: path.read_bytes() for path in (
                home / ".zshrc", home / ".gitconfig", pip_dir / "pip.conf", project / ".env",
            )}

            snapshot = collect_environment(
                environ={"HOME": str(home), "HTTPS_PROXY": "http://127.0.0.1:7897"},
                project_dirs=[str(project)],
                home=home,
            )
            keys = {item.key for item in snapshot.items}
            self.assertIn("HTTPS_PROXY", keys)
            self.assertIn("git.http.proxy", keys)
            self.assertIn("PIP_INDEX_URL", keys)
            self.assertIn("API_TOKEN", keys)
            self.assertTrue(any(path.endswith(".env") for path in snapshot.files))
            self.assertFalse(any(".ssh" in path for path in snapshot.files))
            self.assertNotIn(str(ssh_dir / "id_rsa"), snapshot.files)
            for path, content in before.items():
                self.assertEqual(path.read_bytes(), content)


if __name__ == "__main__":
    unittest.main()