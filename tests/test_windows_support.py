"""Cross-platform tests for Windows support, shared platform helpers and packaging."""

from __future__ import annotations

import os
import socket
import struct
import tempfile
import tomllib
import unittest
from contextlib import contextmanager
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import psutil
from PySide6.QtGui import QImage, QIcon
from PySide6.QtWidgets import QApplication

import ai_monitor.collector as collector
import ai_monitor.config_center as config_center
import ai_monitor.config_center_ui as config_ui
import ai_monitor.env_sources as env_sources
import ai_monitor.environment_center as environment_center
import ai_monitor.environment_center_ui as environment_ui
import ai_monitor.hf_cache_monitor as hf_cache
import ai_monitor.menubar as menubar
import ai_monitor.platform_support as platform
import ai_monitor.port_monitor as port_monitor

REPO_ROOT = Path(__file__).resolve().parents[1]

_ENV_KEYS = (
    "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME",
    "OneDrive", "OneDriveConsumer", "SystemRoot", "WINDIR",
    "ProgramFiles", "ProgramFiles(x86)", "ProgramData",
    "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME", "XDG_CACHE_HOME",
    "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN",
)


@contextmanager
def clean_env(**values: str):
    """Run with a predictable subset of environment variables."""
    with mock.patch.dict(os.environ, {}, clear=False):
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        for key, value in values.items():
            os.environ[key] = value
        yield


@contextmanager
def fake_platform(*, windows: bool = True, macos: bool = False):
    with mock.patch.object(
        platform, "is_windows", return_value=windows
    ), mock.patch.object(
        platform, "is_macos", return_value=macos
    ):
        yield


class FakeWindowsService:
    def __init__(
        self,
        *,
        name: str = "",
        display_name: str = "",
        status: str = "running",
        start_type: str = "automatic",
        pid: int | None = None,
        binpath: str = "",
        fail: tuple[str, ...] = (),
    ):
        self._name = name
        self._display_name = display_name
        self._status = status
        self._start_type = start_type
        self._pid = pid
        self._binpath = binpath
        self._fail = set(fail)

    def _read(self, field: str, value):
        if field in self._fail:
            raise psutil.AccessDenied(pid=0)
        return value

    def name(self):
        return self._read("name", self._name)

    def display_name(self):
        return self._read("display_name", self._display_name)

    def status(self):
        return self._read("status", self._status)

    def start_type(self):
        return self._read("start_type", self._start_type)

    def pid(self):
        return self._read("pid", self._pid)

    def binpath(self):
        return self._read("binpath", self._binpath)


class PlatformSupportTests(unittest.TestCase):
    def test_platform_detection_and_data_dirs(self) -> None:
        with mock.patch.object(platform.sys, "platform", "win32"), clean_env(
            LOCALAPPDATA=r"C:\Users\me\AppData\Local"
        ):
            self.assertTrue(platform.is_windows())
            self.assertFalse(platform.is_macos())
            self.assertEqual(platform.platform_name(), "Windows")
            self.assertEqual(
                platform.app_data_dir(),
                Path(r"C:\Users\me\AppData\Local") / "AIProcessMonitor",
            )
            self.assertEqual(
                platform.app_db_path(),
                Path(r"C:\Users\me\AppData\Local") / "AIProcessMonitor" / "history.sqlite3",
            )
        with mock.patch.object(platform.sys, "platform", "win32"), clean_env(), \
                mock.patch.object(Path, "home", return_value=Path(tempfile.gettempdir()) / "fakehome"):
            self.assertEqual(
                platform.app_data_dir(),
                Path(tempfile.gettempdir()) / "fakehome" / "AppData" / "Local" / "AIProcessMonitor",
            )
        with mock.patch.object(platform.sys, "platform", "darwin"):
            self.assertTrue(platform.is_macos())
            self.assertFalse(platform.is_windows())
            self.assertEqual(platform.platform_name(), "macOS")
            self.assertEqual(
                platform.app_data_dir(),
                Path.home() / "Library" / "Application Support" / "AIProcessMonitor",
            )

    def test_platform_labels_and_termination_wording(self) -> None:
        with fake_platform(windows=True, macos=False):
            self.assertEqual(platform.file_manager_name(), "文件资源管理器")
            self.assertEqual(platform.open_folder_phrase(), "在文件资源管理器中")
            self.assertEqual(
                platform.open_folder_action_text(True),
                "在文件资源管理器中打开此文件夹",
            )
            self.assertEqual(
                platform.open_folder_action_text(False),
                "在文件资源管理器中显示所在目录",
            )
            self.assertEqual(platform.tray_name(), "系统托盘")
            self.assertEqual(platform.shortcut_modifier(), "Ctrl")
            self.assertEqual(platform.services_title(), "Windows 后台服务")
            self.assertIn("只读", platform.services_hint())
            self.assertIn("Windows 服务", platform.services_loading_text())
            self.assertEqual(platform.services_last_header(), "启动类型")
            self.assertIn("SYSTEM", platform.system_warning_text())
            self.assertIn("管理员权限", platform.system_warning_text())
            self.assertEqual(
                platform.terminate_action_label(False), "结束进程"
            )
            self.assertEqual(
                platform.terminate_action_label(True), "强制结束"
            )
            self.assertEqual(
                platform.terminate_action_label(False, include_children=True),
                "结束进程树",
            )
            for text in (
                platform.terminate_tooltip(),
                platform.kill_warning(False, False, 0),
                platform.kill_warning(True, True, 3),
                platform.kill_batch_warning(False, False, 2, 0),
                platform.kill_batch_warning(True, True, 2, 3),
            ):
                self.assertIn("Windows", text)
                self.assertNotIn("SIGTERM", text)
                self.assertNotIn("SIGKILL", text)
            self.assertIn("3 个子进程", platform.kill_warning(True, True, 3))
            self.assertIn("2 个进程", platform.kill_batch_warning(False, False, 2, 0))

        with fake_platform(windows=False, macos=True):
            self.assertEqual(platform.file_manager_name(), "Finder")
            self.assertEqual(platform.open_folder_phrase(), "在 Finder 中")
            self.assertEqual(
                platform.open_folder_action_text(True),
                "在 Finder 中打开此文件夹",
            )
            self.assertEqual(platform.tray_name(), "菜单栏")
            self.assertEqual(platform.shortcut_modifier(), "⌘")
            self.assertEqual(platform.services_title(), "macOS launchd 后台服务")
            self.assertIn("LaunchAgents", platform.services_hint())
            self.assertIn("launchctl", platform.services_loading_text())
            self.assertEqual(platform.services_last_header(), "退出状态")
            self.assertIn("root", platform.system_warning_text())
            self.assertIn("SIGTERM", platform.terminate_action_label(False))
            self.assertIn("SIGKILL", platform.terminate_action_label(True))
            self.assertIn("SIGTERM", platform.kill_warning(False, False, 0))
            self.assertIn("SIGKILL", platform.kill_batch_warning(True, False, 2, 0))

    def test_shorten_home_windows_case_and_separator(self) -> None:
        home = Path(r"C:\Users\Me")
        with mock.patch.object(Path, "home", return_value=home):
            with fake_platform(windows=True):
                self.assertEqual(platform.shorten_home(home), "~")
                self.assertEqual(
                    platform.shorten_home(Path(r"c:\users\me\AppData\Roaming\pip")),
                    r"~\AppData\Roaming\pip",
                )
                self.assertEqual(
                    platform.shorten_home(r"c:/users/me/.gitconfig"),
                    r"~/.gitconfig",
                )
                self.assertEqual(platform.shorten_home(Path(r"D:\data\cfg")), r"D:\data\cfg")
            with fake_platform(windows=False):
                self.assertEqual(
                    platform.shorten_home(Path(r"C:\Users\Me\.gitconfig")),
                    r"~\.gitconfig",
                )
                self.assertEqual(
                    platform.shorten_home(Path(r"c:\users\me\.gitconfig")),
                    r"c:\users\me\.gitconfig",
                )

    def test_app_version_fallback(self) -> None:
        self.assertEqual(platform.FALLBACK_VERSION, "0.8.0")
        with mock.patch.object(
            metadata, "version", side_effect=metadata.PackageNotFoundError
        ):
            self.assertEqual(platform.app_version(), "0.8.0")
        with mock.patch.object(metadata, "version", return_value="9.9.9"):
            self.assertEqual(platform.app_version(), "9.9.9")


class CollectorWindowsTests(unittest.TestCase):
    def setUp(self) -> None:
        collector.reset_process_cache()

    def tearDown(self) -> None:
        collector.reset_process_cache()

    def test_windows_system_process_classification(self) -> None:
        with clean_env(SystemRoot=r"C:\Windows"), fake_platform(windows=True):
            for account in (
                "SYSTEM",
                "Local Service",
                "Network Service",
                "NT AUTHORITY\\SYSTEM",
                "NT SERVICE\\EventLog",
                "Window Manager\\DWM-1",
                "Font Driver Host\\UMFD-0",
            ):
                self.assertTrue(
                    collector._is_windows_system_process(account, ""), account
                )
            self.assertFalse(
                collector._is_windows_system_process(
                    "alice", r"C:\Windows\System32\notepad.exe"
                )
            )
            self.assertTrue(
                collector._is_windows_system_process("", r"C:\Windows\System32\svchost.exe")
            )
            self.assertTrue(
                collector._is_windows_system_process("", r"c:/windows/syswow64/foo.exe")
            )
            self.assertFalse(
                collector._is_windows_system_process("", r"C:\Users\alice\app.exe")
            )
            self.assertFalse(collector._is_windows_system_process("", ""))
            self.assertTrue(
                collector._is_system_process("SYSTEM", r"C:\Windows\System32\x.exe")
            )
        with fake_platform(windows=False, macos=True):
            self.assertTrue(collector._is_system_process("root", "/usr/bin/x"))
            self.assertFalse(collector._is_system_process("alice", "/usr/bin/x"))

    def test_windows_process_tokens_and_basic_attrs(self) -> None:
        self.assertEqual(collector._normalize_executable_token("OpenCode.EXE"), "opencode")
        tokens = collector._executable_tokens(
            r'"C:\Program Files\nodejs\node.exe" C:\Users\me\opencode\cli.js', "node.exe"
        )
        self.assertIn("node", tokens)
        self.assertIn("cli.js", tokens)
        self.assertEqual(
            collector._classify(
                "node.exe",
                r'"C:\Program Files\nodejs\node.exe" '
                r"C:\Users\me\AppData\Roaming\npm\node_modules\opencode-ai\bin\opencode.js",
            ),
            "OpenCode",
        )
        self.assertEqual(
            collector._classify(
                "opencode.exe",
                r'"C:\Users\me\AppData\Local\Programs\opencode\opencode.exe" serve',
            ),
            "OpenCode",
        )
        with fake_platform(windows=True):
            attrs = collector._basic_process_attrs()
            self.assertNotIn("uids", attrs)
            self.assertIn("memory_info", attrs)
            proc = SimpleNamespace(
                cmdline=lambda: ["C:\\Program Files\\OpenCode\\opencode.exe", "serve"],
                exe=lambda: r"C:\Program Files\OpenCode\opencode.exe",
                cwd=lambda: r"C:\Users\me\project",
                username=lambda: "Me",
            )
            info = collector._build_static_info(proc, "opencode.exe", 100.0)
            self.assertEqual(info.username, "Me")
            self.assertEqual(info.category, "OpenCode")
            self.assertEqual(info.exe, r"C:\Program Files\OpenCode\opencode.exe")
        with fake_platform(windows=False, macos=True):
            attrs = collector._basic_process_attrs()
            self.assertIn("uids", attrs)
            proc = SimpleNamespace(
                cmdline=lambda: ["node", "server.js"],
                exe=lambda: "/usr/local/bin/node",
                cwd=lambda: "/tmp",
                username=lambda: "should-not-be-read",
            )
            info = collector._build_static_info(proc, "node", 100.0)
            self.assertEqual(info.username, "")

    def test_collect_windows_services_normalization(self) -> None:
        services = [
            FakeWindowsService(
                name="WpnService",
                display_name="Windows Push Notifications",
                status="running",
                start_type="automatic",
                pid=1234,
                binpath=r'"C:\Windows\System32\svchost.exe" -k netsvcs -p',
            ),
            FakeWindowsService(
                name="OpenCodeSvc",
                display_name="OpenCode Service",
                status="stopped",
                start_type="manual",
                pid=0,
                binpath=r'"C:\Users\me\AppData\Local\Programs\OpenCode\OpenCode.exe" --serve',
            ),
            FakeWindowsService(
                name="BrokenSvc",
                display_name="",
                status="paused",
                start_type="disabled",
                pid=4321,
                binpath=r"C:\ProgramData\Broken\broken.exe",
                fail=("binpath",),
            ),
            FakeWindowsService(
                name="PendingSvc",
                display_name="Pending Service",
                status="start_pending",
                start_type="boot",
                pid=555,
                binpath=r"C:\Windows\System32\pending.exe",
            ),
        ]
        result = collector.collect_windows_services(service_iter=services)
        self.assertEqual(result["user"], [])
        self.assertEqual(result["user_note"], "")
        self.assertEqual(result["system_note"], "")
        by_name = {item["service_name"]: item for item in result["system"]}
        self.assertEqual(
            [item["service_name"] for item in result["system"]][0], "WpnService"
        )

        wpn = by_name["WpnService"]
        self.assertTrue(wpn["running"])
        self.assertEqual(wpn["label"], "Windows Push Notifications (WpnService)")
        self.assertEqual(wpn["program"], "Windows Push Notifications")
        self.assertEqual(wpn["pid"], 1234)
        self.assertEqual(wpn["state_label"], "运行中")
        self.assertEqual(wpn["state_sort"], 0)
        self.assertEqual(wpn["start_type"], "自动")
        self.assertEqual(wpn["exit_status"], "—")

        code = by_name["OpenCodeSvc"]
        self.assertFalse(code["running"])
        self.assertEqual(code["program"], "OpenCode")
        self.assertIsNone(code["pid"])
        self.assertEqual(code["state_label"], "已停止")
        self.assertEqual(code["state_sort"], 2)
        self.assertEqual(code["start_type"], "手动")
        self.assertEqual(
            code["binpath"],
            r'"C:\Users\me\AppData\Local\Programs\OpenCode\OpenCode.exe" --serve',
        )

        broken = by_name["BrokenSvc"]
        self.assertEqual(broken["label"], "BrokenSvc")
        self.assertEqual(broken["program"], "BrokenSvc")
        self.assertEqual(broken["binpath"], "")
        self.assertEqual(broken["state_label"], "已暂停")
        self.assertEqual(broken["state_sort"], 1)
        self.assertEqual(broken["start_type"], "禁用")

        pending = by_name["PendingSvc"]
        self.assertEqual(pending["state_label"], "启动中")
        self.assertEqual(pending["state_sort"], 1)
        self.assertEqual(pending["start_type"], "引导启动")

    def test_collect_windows_services_platform_notes(self) -> None:
        with fake_platform(windows=False, macos=True):
            unsupported = collector.collect_windows_services()
        self.assertEqual(unsupported["system"], [])
        self.assertIn("不支持", unsupported["system_note"])

        with fake_platform(windows=True), mock.patch.object(
            psutil, "win_service_iter", side_effect=OSError("boom"), create=True
        ):
            failed = collector.collect_windows_services()
        self.assertEqual(failed["system"], [])
        self.assertIn("读取 Windows 服务失败", failed["system_note"])

        with fake_platform(windows=True), mock.patch.object(
            psutil, "win_service_iter", return_value=iter([]), create=True
        ):
            empty = collector.collect_windows_services()
        self.assertEqual(empty, {
            "user": [], "system": [], "user_note": "", "system_note": "",
        })


class PortMonitorWindowsTests(unittest.TestCase):
    @staticmethod
    def _entry(pid: int, *, complete: bool) -> port_monitor.PortEntry:
        return port_monitor.PortEntry(
            port=8000 + pid % 100,
            protocol="TCP",
            address="127.0.0.1",
            family="IPv4",
            pid=pid,
            process_name="node",
            exe=r"C:\Program Files\nodejs\node.exe" if complete else "",
            command="node server.js",
            started="2026-12-19 10:00:00" if complete else "",
            username="me",
            state="LISTEN",
        )

    def test_windows_collect_ports_uses_psutil_without_lsof(self) -> None:
        entries = [self._entry(100, complete=True), self._entry(200, complete=False)]
        with fake_platform(windows=True), \
                mock.patch.object(
                    port_monitor, "_windows_is_elevated", return_value=False
                ), \
                mock.patch.object(
                    port_monitor, "_collect_with_psutil", return_value=(entries, ["psutil 提示"])
                ) as psutil_collect, \
                mock.patch.object(port_monitor.subprocess, "run") as run:
            snapshot = port_monitor.collect_ports(include_udp=False)
        psutil_collect.assert_called_once_with(False)
        run.assert_not_called()
        self.assertEqual(snapshot.source, "psutil")
        self.assertEqual(snapshot.entries, entries)
        self.assertFalse(snapshot.include_udp)
        self.assertTrue(any("普通权限" in note for note in snapshot.notes))
        self.assertTrue(any("管理员身份运行" in note for note in snapshot.notes))
        self.assertTrue(any("不会自动提权" in note for note in snapshot.notes))
        self.assertTrue(any("1 个端口" in note for note in snapshot.notes))
        self.assertIn("psutil 提示", snapshot.notes)

        with fake_platform(windows=True), \
                mock.patch.object(
                    port_monitor, "_windows_is_elevated", return_value=True
                ), \
                mock.patch.object(
                    port_monitor, "_collect_with_psutil", return_value=([], [])
                ):
            elevated = port_monitor.collect_ports()
        self.assertTrue(any("管理员权限运行" in note for note in elevated.notes))
        self.assertFalse(any("普通权限" in note for note in elevated.notes))

    def test_psutil_collector_maps_tcp_listen_and_udp(self) -> None:
        def addr(ip: str, port: int):
            return SimpleNamespace(ip=ip, port=port)

        connections = [
            SimpleNamespace(
                pid=111, type=socket.SOCK_STREAM,
                status=psutil.CONN_LISTEN, laddr=addr("127.0.0.1", 8000),
            ),
            SimpleNamespace(
                pid=111, type=socket.SOCK_STREAM,
                status=psutil.CONN_ESTABLISHED, laddr=addr("127.0.0.1", 54321),
            ),
            SimpleNamespace(
                pid=222, type=socket.SOCK_DGRAM,
                status="NONE", laddr=addr("0.0.0.0", 5353),
            ),
            SimpleNamespace(
                pid=333, type=socket.SOCK_STREAM,
                status=psutil.CONN_LISTEN, laddr=addr("::1", 9000),
            ),
        ]

        def info(pid: int) -> port_monitor.ProcessInfo:
            return port_monitor.ProcessInfo(
                pid=pid, name=f"proc{pid}", exe="x", started="t", command="c"
            )

        with fake_platform(windows=True), mock.patch.object(
            port_monitor.psutil, "net_connections", return_value=connections
        ), mock.patch.object(
            port_monitor, "resolve_process_info", side_effect=info
        ):
            entries, notes = port_monitor._collect_with_psutil(True)
            tcp_only, _ = port_monitor._collect_with_psutil(False)

        self.assertEqual(notes, [])
        by_key = {(entry.protocol, entry.port): entry for entry in entries}
        self.assertEqual(
            set(by_key), {("TCP", 8000), ("UDP", 5353), ("TCP", 9000)}
        )
        self.assertEqual(by_key[("TCP", 8000)].process_name, "proc111")
        self.assertEqual(by_key[("TCP", 9000)].family, "IPv6")
        self.assertEqual(by_key[("TCP", 9000)].address, "::1")
        self.assertEqual(
            [(entry.protocol, entry.port) for entry in tcp_only],
            [("TCP", 8000), ("TCP", 9000)],
        )

    def test_psutil_access_denied_note_platform_wording(self) -> None:
        with fake_platform(windows=True), mock.patch.object(
            psutil, "net_connections", side_effect=psutil.AccessDenied(pid=0)
        ):
            entries, notes = port_monitor._collect_with_psutil(True)
        self.assertEqual(entries, [])
        self.assertTrue(any("不会自动提权" in note for note in notes))
        self.assertFalse(any("sudo" in note for note in notes))

        with fake_platform(windows=False, macos=True), mock.patch.object(
            psutil, "net_connections", side_effect=psutil.AccessDenied(pid=0)
        ):
            entries, notes = port_monitor._collect_with_psutil(True)
        self.assertEqual(entries, [])
        self.assertTrue(any("不会自动使用 sudo" in note for note in notes))


class ConfigCenterWindowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_windows_system_path_classification(self) -> None:
        with fake_platform(windows=True), clean_env(
            SystemRoot=r"C:\Windows",
            ProgramFiles=r"C:\Program Files",
            ProgramData=r"C:\ProgramData",
            **{"ProgramFiles(x86)": r"C:\Program Files (x86)"},
        ):
            for path in (
                r"C:\Windows\System32\drivers\etc\hosts",
                r"c:/windows/system32/drivers/etc/hosts",
                r"C:\Windows",
                r"C:\Program Files\Git\config",
                r"C:\Program Files (x86)\Foo\config",
                r"C:\ProgramData\Git\config",
            ):
                self.assertTrue(config_center.is_system_config_path(path), path)
            for path in (
                r"C:\Windows.old\System32\config",
                r"C:\WindowsBackup\hosts",
                r"C:\Users\me\.gitconfig",
                r"D:\Program Files\App\config.ini",
            ):
                self.assertFalse(config_center.is_system_config_path(path), path)

        with fake_platform(windows=True), clean_env():
            self.assertTrue(
                config_center.is_system_config_path(r"C:\Windows\System32\drivers\etc\hosts")
            )
            self.assertTrue(
                config_center.is_system_config_path(r"C:\Program Files\App\x.ini")
            )
            self.assertTrue(
                config_center.is_system_config_path(r"C:\ProgramData\Git\config")
            )
            self.assertFalse(
                config_center.is_system_config_path(r"C:\Users\me\.zshrc")
            )

        with fake_platform(windows=False, macos=True):
            self.assertTrue(config_center.is_system_config_path("/etc/hosts"))
            self.assertFalse(config_center.is_system_config_path("/private/etc/hosts"))
            self.assertFalse(
                config_center.is_system_config_path(r"C:\Windows\System32\drivers\etc\hosts")
            )

    def test_windows_format_mode_and_ps1_format(self) -> None:
        with fake_platform(windows=True):
            self.assertEqual(config_center.format_mode(0), "—")
            self.assertEqual(config_center.format_mode(0o644), "读写")
            self.assertEqual(config_center.format_mode(0o200), "读写")
            self.assertEqual(config_center.format_mode(0o444), "只读")
            self.assertEqual(
                config_center.detect_format(self.root / "profile.ps1"),
                "powershell",
            )
            self.assertEqual(
                config_center.detect_format(self.root / "pip.ini"),
                "ini",
            )
            self.assertEqual(
                config_center.detect_format(self.root / ".condarc"),
                "yaml",
            )
            self.assertEqual(
                config_center.detect_format(self.root / ".npmrc"),
                "keyvalue",
            )
            self.assertEqual(
                config_center.detect_format(self.root / ".gitconfig"),
                "gitconfig",
            )
            self.assertEqual(
                config_center.detect_format(self.root / ".docker" / "daemon.json"),
                "json",
            )
            self.assertEqual(
                config_center.detect_format(self.root / ".zshrc"),
                "shell",
            )
        with fake_platform(windows=False, macos=True):
            self.assertIn("-rw-r--r--", config_center.format_mode(0o644))
            self.assertEqual(config_center.detect_format(self.root / "config.ini"), "ini")

    def test_windows_discovery_readonly_system_and_user_configs(self) -> None:
        home = self.root / "Users" / "me"
        appdata = home / "AppData" / "Roaming"
        onedrive = home / "OneDrive"
        winroot = self.root / "Windows"
        system_hosts = winroot / "System32" / "drivers" / "etc" / "hosts"
        files = {
            appdata / "pip" / "pip.ini": "[global]\nindex-url = https://pypi.example/simple\n",
            appdata / "uv" / "uv.toml": 'index-url = "https://uv.example/simple"\n',
            appdata / "npm" / "etc" / "npmrc": "registry=https://npm.example\n",
            appdata / "Claude" / "claude_desktop_config.json": '{"mcpServers": {}}\n',
            appdata / "Cursor" / "User" / "settings.json": '{"editor.fontSize": 13}\n',
            appdata / "Cursor" / "User" / "keybindings.json":
                '[{"key": "ctrl+k", "command": "x"}]\n',
            home / "Documents" / "PowerShell" / "profile.ps1": "$env:FOO = 'bar'\n",
            home / "Documents" / "WindowsPowerShell" / "profile.ps1": "$env:BAR = 'baz'\n",
            onedrive / "Documents" / "PowerShell" / "profile.ps1": "$env:BAZ = 'qux'\n",
            home / ".gitconfig": "[user]\n    name = Test\n",
            home / ".npmrc": "registry=https://registry.example\n",
            home / ".condarc": "channels:\n  - conda-forge\n",
            home / ".docker" / "daemon.json": '{"registry-mirrors": ["https://mirror.example"]}\n',
            system_hosts: "127.0.0.1 localhost\n",
        }
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

        with fake_platform(windows=True), clean_env(
            APPDATA=str(appdata),
            OneDrive=str(onedrive),
            SystemRoot=str(winroot),
            ProgramData=str(self.root / "ProgramData"),
        ):
            entries = config_center.discover_configs(home=home)
            by_path = {Path(entry.path): entry for entry in entries}

            pip_entry = by_path[appdata / "pip" / "pip.ini"]
            self.assertEqual(pip_entry.fmt, "ini")
            self.assertTrue(pip_entry.editable)
            self.assertFalse(pip_entry.read_only)
            self.assertFalse(pip_entry.requires_admin)

            npm_entry = by_path[appdata / "npm" / "etc" / "npmrc"]
            self.assertEqual(npm_entry.fmt, "keyvalue")
            self.assertTrue(npm_entry.editable)

            claude_entry = by_path[appdata / "Claude" / "claude_desktop_config.json"]
            self.assertEqual(claude_entry.fmt, "json")
            self.assertIn("AI 工具配置", claude_entry.category)

            cursor_entry = by_path[appdata / "Cursor" / "User" / "settings.json"]
            self.assertEqual(cursor_entry.fmt, "json")
            self.assertNotIn(appdata / "Cursor" / "User" / "keybindings.json", by_path)

            ps_entry = by_path[home / "Documents" / "PowerShell" / "profile.ps1"]
            self.assertEqual(ps_entry.fmt, "powershell")
            self.assertEqual(
                by_path[home / "Documents" / "WindowsPowerShell" / "profile.ps1"].fmt,
                "powershell",
            )
            self.assertIn(onedrive / "Documents" / "PowerShell" / "profile.ps1", by_path)

            hosts_entry = by_path[system_hosts]
            self.assertEqual(hosts_entry.fmt, "hosts")
            self.assertFalse(hosts_entry.editable)
            self.assertTrue(hosts_entry.read_only)
            self.assertFalse(hosts_entry.requires_admin)

            for home_file in (
                home / ".gitconfig",
                home / ".npmrc",
                home / ".condarc",
                home / ".docker" / "daemon.json",
            ):
                self.assertIn(home_file, by_path)

    def test_windows_onedrive_and_appdata_fallbacks(self) -> None:
        home = self.root / "home"
        home.mkdir()
        with fake_platform(windows=True), clean_env():
            self.assertEqual(
                config_center._windows_appdata(),
                Path.home() / "AppData" / "Roaming",
            )
            self.assertIsNone(config_center._windows_onedrive(home))
            onedrive = home / "OneDrive"
            onedrive.mkdir()
            self.assertEqual(config_center._windows_onedrive(home), onedrive)
        with clean_env(APPDATA=str(self.root / "Roaming"), OneDrive=str(self.root / "OD")):
            self.assertEqual(config_center._windows_appdata(), self.root / "Roaming")
            self.assertEqual(
                config_center._windows_onedrive(home), self.root / "OD"
            )

    def test_windows_default_store_and_admin_write_refusal(self) -> None:
        target = self.root / "hosts"
        target.write_text("original\n", encoding="utf-8")
        with fake_platform(windows=True), clean_env(
            LOCALAPPDATA=str(self.root / "Local")
        ), mock.patch.object(config_center.subprocess, "run") as run:
            self.assertEqual(
                config_center.default_store_dir(),
                self.root / "Local" / "AIProcessMonitor" / "config_center",
            )
            ok, message = config_center.write_file_admin(
                target, b"changed\n", password="pw"
            )
            self.assertFalse(ok)
            self.assertIn("Windows", message)
            self.assertIn("只读监控", message)
            run.assert_not_called()
            self.assertEqual(config_center.infer_change_source(str(target)), "外部修改")
            run.assert_not_called()
            self.assertEqual(target.read_text(encoding="utf-8"), "original\n")

        with fake_platform(windows=False, macos=True), clean_env():
            self.assertEqual(
                config_center.default_store_dir(),
                Path.home() / "Library" / "Application Support" / "AIProcessMonitor" / "config_center",
            )

    def test_windows_system_entry_and_locked_state(self) -> None:
        winroot = self.root / "Windows"
        hosts = winroot / "System32" / "drivers" / "etc" / "hosts"
        hosts.parent.mkdir(parents=True)
        hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
        with fake_platform(windows=True), clean_env(SystemRoot=str(winroot)):
            entry = config_center._entry_from_path(hosts, "系统配置文件")
            self.assertFalse(entry.editable)
            self.assertTrue(entry.read_only)
            self.assertFalse(entry.requires_admin)
            self.assertTrue(config_ui._windows_entry_locked(entry))

            normal_file = self.root / "normal.ini"
            normal_file.write_text("[x]\na=1\n", encoding="utf-8")
            normal = config_center._entry_from_path(normal_file, "测试配置")
            self.assertTrue(normal.editable)
            self.assertFalse(config_ui._windows_entry_locked(normal))

            readonly_entry = config_center.ConfigEntry(
                path=str(normal_file), name="normal.ini", category="测试配置",
                fmt="ini", read_only=True,
            )
            self.assertTrue(config_ui._windows_entry_locked(readonly_entry))
            admin_entry = config_center.ConfigEntry(
                path=str(normal_file), name="normal.ini", category="测试配置",
                fmt="ini", requires_admin=True,
            )
            self.assertTrue(config_ui._windows_entry_locked(admin_entry))
            non_editable = config_center.ConfigEntry(
                path=str(normal_file), name="normal.ini", category="测试配置",
                fmt="ini", editable=False,
            )
            self.assertTrue(config_ui._windows_entry_locked(non_editable))

        with fake_platform(windows=False, macos=True):
            self.assertFalse(config_ui._windows_entry_locked(entry))
            self.assertFalse(config_ui._windows_entry_locked(readonly_entry))

    def test_windows_extract_env_vars_and_analysis(self) -> None:
        text = (
            "$env:HTTP_PROXY = 'http://127.0.0.1:7897'\n"
            '$env:PIP_INDEX_URL="https://mirror.example/simple";\n'
            "$env:EMPTY_VALUE = ''\n"
        )
        env = config_center.extract_env_vars(text)
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(env["PIP_INDEX_URL"], "https://mirror.example/simple")
        self.assertEqual(env["EMPTY_VALUE"], "")
        entry = config_center.ConfigEntry(
            path=str(self.root / "profile.ps1"),
            name="profile.ps1",
            category="Shell 环境配置",
            fmt="powershell",
            content=text.encode("utf-8"),
        )
        analysis = config_center.analyze_entry(entry)
        self.assertEqual(analysis.env_vars["PIP_INDEX_URL"], "https://mirror.example/simple")
        self.assertIn("PATH", config_center.ENV_DESCRIPTIONS)


class ConfigCenterUIWindowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.home = self.root / "Users" / "Me"
        self.home.mkdir(parents=True)
        self.appdata = self.home / "AppData" / "Roaming"
        self.appdata.mkdir(parents=True)

    def _entry(self, path: str | Path, category: str = "开发环境配置") -> config_center.ConfigEntry:
        return config_center.ConfigEntry(
            path=str(path), name=Path(str(path)).name, category=category, fmt="ini"
        )

    def test_config_tool_uses_appdata_before_home(self) -> None:
        with fake_platform(windows=True), clean_env(
            APPDATA=str(self.appdata)
        ), mock.patch.object(Path, "home", return_value=self.home):
            cases = [
                (self.appdata / "pip" / "pip.ini", "pip"),
                (self.appdata / "uv" / "uv.toml", "uv"),
                (self.appdata / "npm" / "etc" / "npmrc", "npm"),
                (self.appdata / "Claude" / "claude_desktop_config.json", "Claude Desktop"),
                (self.appdata / "OtherApp" / "config.json", "OtherApp"),
                (self.home / "Documents" / "PowerShell" / "profile.ps1", "PowerShell"),
                (
                    self.home / "Documents" / "WindowsPowerShell" / "profile.ps1",
                    "Windows PowerShell",
                ),
                (
                    self.home / "OneDrive" / "Documents" / "PowerShell" / "profile.ps1",
                    "PowerShell",
                ),
                (self.home / ".gitconfig", "Git"),
                (self.home / ".npmrc", "npm"),
                (self.home / ".condarc", "Conda"),
                (self.home / ".docker" / "daemon.json", "Docker"),
                (self.home / ".config" / "uv" / "uv.toml", "uv"),
                (self.home / ".cursor" / "mcp.json", "Cursor"),
                (self.home / ".claude" / "settings.json", "Claude Code"),
            ]
            for path, expected in cases:
                self.assertEqual(config_ui.config_tool(self._entry(path)), expected, str(path))
            outside = self._entry(self.root / "elsewhere" / "demo.ini", "其他配置")
            self.assertEqual(config_ui.config_tool(outside), "其他配置")

            pip = self._entry(self.appdata / "pip" / "pip.ini")
            self.assertEqual(
                config_ui.config_directory(pip),
                str(Path("~") / "AppData" / "Roaming" / "pip"),
            )

        with fake_platform(windows=True), clean_env(), \
                mock.patch.object(Path, "home", return_value=self.home):
            fallback = self._entry(
                self.home / "AppData" / "Roaming" / "pip" / "pip.ini"
            )
            self.assertEqual(config_ui.config_tool(fallback), "pip")

    def test_config_tool_system_hosts_and_other_system_paths(self) -> None:
        hosts = config_center.ConfigEntry(
            path=r"C:\Windows\System32\drivers\etc\hosts",
            name="hosts",
            category="系统配置文件",
            fmt="hosts",
        )
        other = config_center.ConfigEntry(
            path=r"C:\Windows\System32\drivers\etc\services",
            name="services",
            category="系统配置文件",
            fmt="text",
        )
        with fake_platform(windows=True):
            self.assertEqual(config_ui.config_tool(hosts), "系统 Hosts")
            self.assertEqual(config_ui.config_tool(other), "Windows 系统")
        with fake_platform(windows=False, macos=True):
            mac_hosts = config_center.ConfigEntry(
                path="/etc/hosts", name="hosts", category="系统配置文件", fmt="hosts"
            )
            self.assertEqual(config_ui.config_tool(mac_hosts), "系统 Hosts")
            mac_other = config_center.ConfigEntry(
                path="/etc/ssh/ssh_config", name="ssh_config",
                category="系统配置文件", fmt="ssh",
            )
            self.assertEqual(config_ui.config_tool(mac_other), "SSH")


class EnvSourcesWindowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_windows_config_specs_and_default_selection(self) -> None:
        home = self.root / "home"
        appdata = home / "AppData" / "Roaming"
        onedrive = home / "OneDrive"
        home.mkdir()
        with fake_platform(windows=True), clean_env(
            APPDATA=str(appdata), OneDrive=str(onedrive)
        ):
            specs = env_sources.default_config_specs(home)
        by_key = {spec.path: spec for spec in specs}
        self.assertIn(home / "Documents" / "PowerShell" / "profile.ps1", by_key)
        self.assertIn(home / "Documents" / "WindowsPowerShell" / "profile.ps1", by_key)
        self.assertIn(onedrive / "Documents" / "PowerShell" / "profile.ps1", by_key)
        self.assertIn(appdata / "pip" / "pip.ini", by_key)
        self.assertIn(appdata / "uv" / "uv.toml", by_key)
        self.assertIn(home / ".gitconfig", by_key)
        self.assertIn(home / ".npmrc", by_key)
        self.assertIn(home / ".condarc", by_key)
        self.assertIn(home / ".docker" / "daemon.json", by_key)
        ps_spec = by_key[home / "Documents" / "PowerShell" / "profile.ps1"]
        self.assertEqual(ps_spec.parser, "powershell")
        self.assertEqual(ps_spec.tool, "PowerShell")
        self.assertEqual(ps_spec.kind, "shell")
        self.assertNotIn(
            home / ".zshrc", by_key
        )
        # macOS specs still include the zsh profile files.
        with fake_platform(windows=False, macos=True):
            mac_specs = {spec.path for spec in env_sources.default_config_specs(home)}
        self.assertIn(home / ".zshrc", mac_specs)
        self.assertIn(home / ".config" / "pip" / "pip.conf", mac_specs)

    def test_windows_onedrive_directory_fallback(self) -> None:
        home = self.root / "home"
        home.mkdir()
        with fake_platform(windows=True), clean_env(APPDATA=str(home / "Roaming")):
            without = env_sources._windows_config_specs(home)
            self.assertFalse(
                any("OneDrive" in str(spec.path) for spec in without)
            )
            (home / "OneDrive").mkdir()
            with_od = env_sources._windows_config_specs(home)
            self.assertTrue(
                any(
                    spec.path == home / "OneDrive" / "Documents" / "PowerShell" / "profile.ps1"
                    for spec in with_od
                )
            )

    def test_powershell_parser_and_env_expansion(self) -> None:
        spec = env_sources.ConfigSpec(
            self.root / "profile.ps1", "PowerShell 配置", "PowerShell",
            "powershell", "shell", 8,
        )
        text = (
            "# comment\n"
            "$env:HTTPS_PROXY = 'http://127.0.0.1:7897'\n"
            '$env:PIP_INDEX_URL="https://mirror.example/simple";\n'
            "$env:EMPTY = ''\n"
            "$env:USER_BIN = \"$env:USERPROFILE\\bin\"\n"
            "[Environment]::SetEnvironmentVariable('UV_INDEX_URL', "
            "'https://uv.example/simple', 'User')\n"
            "[System.Environment]::SetEnvironmentVariable("
            '"HF_HOME", "$env:USERPROFILE\\hf", "User")\n'
            "$env:ESCAPED = 'it''s ok'\n"
        )
        environ = {
            "USERPROFILE": r"C:\Users\Me",
            "APPDATA": r"C:\Users\Me\AppData\Roaming",
            "HOME": "/home/me",
        }
        records = env_sources.parse_powershell_text(text, spec, environ=environ)
        values = {record.key: record.value for record in records}
        self.assertEqual(values["HTTPS_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(values["PIP_INDEX_URL"], "https://mirror.example/simple")
        self.assertEqual(values["EMPTY"], "")
        self.assertEqual(values["USER_BIN"], r"C:\Users\Me\bin")
        self.assertEqual(values["UV_INDEX_URL"], "https://uv.example/simple")
        self.assertEqual(values["HF_HOME"], r"C:\Users\Me\hf")
        self.assertEqual(values["ESCAPED"], "it's ok")
        lines = {record.key: record.line for record in records}
        self.assertEqual(lines["HTTPS_PROXY"], 2)
        self.assertEqual(lines["UV_INDEX_URL"], 6)
        self.assertTrue(all(record.kind == "shell" for record in records))
        self.assertTrue(all(record.tool == "PowerShell" for record in records))

        with clean_env():
            self.assertEqual(
                env_sources._expand_value("$env:USERPROFILE\\bin", {"USERPROFILE": "U"}),
                "U\\bin",
            )
            self.assertEqual(
                env_sources._expand_value("${env:APPDATA}\\pip", {"APPDATA": "A"}),
                "A\\pip",
            )
            self.assertEqual(
                env_sources._expand_value("$HOME/bin", {"HOME": "/home/u"}),
                "/home/u/bin",
            )
            self.assertEqual(
                env_sources._expand_value("%LOCALAPPDATA%\\uv", {"LOCALAPPDATA": "L"}),
                "L\\uv",
            )
            self.assertEqual(
                env_sources._expand_value("%TEMP%\\uv", {"TEMP": ""}),
                "\\uv",
            )
            self.assertEqual(
                env_sources._expand_value("%UNKNOWN%", {"HOME": "/h"}),
                "%UNKNOWN%",
            )
            self.assertEqual(
                env_sources._expand_value("~/bin", {"HOME": "/home/u"}),
                "/home/u/bin",
            )
            self.assertEqual(
                env_sources._expand_value("~\\bin", {"USERPROFILE": "C:\\Users\\u"}),
                "C:\\Users\\u\\bin",
            )
            with fake_platform(windows=True):
                self.assertEqual(
                    env_sources._expand_value(
                        "$env:userprofile\\bin", {"UserProfile": "C:\\Users\\U"}
                    ),
                    "C:\\Users\\U\\bin",
                )

    def test_scan_sources_windows_profile_and_pip(self) -> None:
        home = self.root / "home"
        appdata = home / "AppData" / "Roaming"
        (home / "Documents" / "PowerShell").mkdir(parents=True)
        (appdata / "pip").mkdir(parents=True)
        (home / "Documents" / "PowerShell" / "profile.ps1").write_text(
            "$env:FOO = 'from-profile'\n", encoding="utf-8"
        )
        (appdata / "pip" / "pip.ini").write_text(
            "[global]\nindex-url = https://pypi.example/simple\n", encoding="utf-8"
        )
        environ = {
            "APPDATA": str(appdata),
            "FOO": "from-process",
        }
        with fake_platform(windows=True), mock.patch.dict(
            os.environ, {"APPDATA": str(appdata)}, clear=False
        ):
            os.environ.pop("OneDrive", None)
            os.environ.pop("OneDriveConsumer", None)
            scan = env_sources.scan_sources(environ=environ, home=home)
        records = {record.key: record for record in scan.records if record.kind != "process"}
        self.assertEqual(records["PIP_INDEX_URL"].value, "https://pypi.example/simple")
        self.assertEqual(records["FOO"].value, "from-profile")
        self.assertEqual(records["FOO"].path, str(home / "Documents" / "PowerShell" / "profile.ps1"))
        # The passed process environment still contributes its own record;
        # process values win during merge/effective-value selection.
        process_records = [
            record for record in scan.records
            if record.key == "FOO" and record.kind == "process"
        ]
        self.assertEqual([record.value for record in process_records], ["from-process"])
        with fake_platform(windows=True):
            item = next(
                item for item in environment_center.build_items(scan) if item.key == "FOO"
            )
        self.assertEqual(item.effective_value, "from-process")


class EnvironmentCenterWindowsTests(unittest.TestCase):
    def test_abbreviate_path_windows_case_insensitive(self) -> None:
        home = Path(r"C:\Users\Me")
        with fake_platform(windows=True):
            self.assertEqual(
                environment_center.abbreviate_path(
                    r"c:\users\me\AppData\Roaming\pip\pip.ini", home
                ),
                r"~\AppData\Roaming\pip\pip.ini",
            )
            self.assertEqual(environment_center.abbreviate_path(home, home), "~")
            self.assertEqual(
                environment_center.abbreviate_path(r"D:\other\file.ini", home),
                r"D:\other\file.ini",
            )
        with fake_platform(windows=False, macos=True):
            self.assertEqual(
                environment_center.abbreviate_path(r"C:\Users\Me\.gitconfig", home),
                r"~\.gitconfig",
            )
            self.assertEqual(
                environment_center.abbreviate_path(r"c:\users\me\.gitconfig", home),
                r"c:\users\me\.gitconfig",
            )

    def test_windows_alias_merging_and_platform_labels(self) -> None:
        profile = r"C:\Users\Me\Documents\PowerShell\profile.ps1"
        scan = env_sources.SourceScan(records=[
            env_sources.SourceRecord(
                "$env:HTTP_PROXY", "http://process:7897", "process",
                "当前进程环境", order=0,
            ),
            env_sources.SourceRecord(
                "HTTP_PROXY", "http://profile:7897", "shell",
                "PowerShell 配置", path=profile, line=1, order=8,
            ),
            env_sources.SourceRecord(
                "PATH", r"C:\Windows\System32", "process", "当前进程环境", order=0,
            ),
            env_sources.SourceRecord(
                "PATH", r"$env:APPDATA\npm", "shell", "PowerShell 配置",
                path=profile, line=2, order=8,
            ),
        ])
        with fake_platform(windows=True):
            items = {item.key: item for item in environment_center.build_items(scan)}
        proxy = items["HTTP_PROXY"]
        self.assertTrue(proxy.conflict)
        self.assertEqual(proxy.effective_value, "http://process:7897")
        self.assertEqual(proxy.aliases, ["$env:HTTP_PROXY", "HTTP_PROXY"])
        self.assertTrue(any("不同来源" in note for note in proxy.notes))
        self.assertTrue(any("当前 Monitor 进程已继承" in note for note in proxy.notes))
        self.assertIn("Windows / Shell", items["PATH"].tool)

        shell_only = env_sources.SourceScan(records=[
            env_sources.SourceRecord(
                "ONLY_SHELL", "value", "shell", "PowerShell 配置",
                path=profile, line=3, order=8,
            )
        ])
        with fake_platform(windows=True):
            shell_item = environment_center.build_items(shell_only)[0]
        self.assertEqual(shell_item.status, environment_center.STATUS_SHELL)
        self.assertTrue(any("PowerShell / Shell" in note for note in shell_item.notes))

    def test_environment_suggestions_platform_wording(self) -> None:
        item = environment_center.EnvironmentItem(
            key="FOO",
            category=environment_center.CATEGORY_OTHER,
            purpose="测试",
            tool="测试工具",
            sources=[],
            effective_value="{{ content }}",
            declared_value=None,
            effective_label="当前进程环境",
            status=environment_center.STATUS_ACTIVE,
            sensitive=False,
            conflict=False,
            duplicate=False,
            source_kinds=set(),
            primary_path=None,
            primary_line=None,
            source_summary="当前进程",
        )
        with fake_platform(windows=True):
            self.assertIn("$env:NAME", environment_ui._suggestion_for(item))
            self.assertNotIn("~/.zshrc", environment_ui._suggestion_for(item))
        with fake_platform(windows=False, macos=True):
            self.assertIn("~/.zshrc", environment_ui._suggestion_for(item))
        ps_item = env_sources.SourceScan(records=[
            env_sources.SourceRecord(
                "FOO", "bar", "shell", "PowerShell 配置",
                path=r"C:\Users\Me\Documents\PowerShell\profile.ps1",
                line=3, order=8,
            )
        ])
        with fake_platform(windows=True), mock.patch.object(
            Path, "home", return_value=Path(r"C:\Users\Me")
        ):
            built = environment_center.build_items(ps_item)[0]
            suggestion = environment_ui._suggestion_for(built)
        self.assertIn("PowerShell", suggestion)
        self.assertIn(r"~\Documents\PowerShell\profile.ps1", suggestion)


class HFCacheWindowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_hf_cache_dir_environment_precedence(self) -> None:
        home = self.root / "home"
        home.mkdir()
        with mock.patch.object(Path, "home", return_value=home), clean_env():
            cache = hf_cache.hf_cache_dir()
            self.assertEqual(cache, home / ".cache" / "huggingface" / "hub")
        with mock.patch.object(Path, "home", return_value=home), clean_env(
            XDG_CACHE_HOME=str(self.root / "xdg")
        ):
            self.assertEqual(
                hf_cache.hf_cache_dir(),
                self.root / "xdg" / "huggingface" / "hub",
            )
        with mock.patch.object(Path, "home", return_value=home), clean_env(
            XDG_CACHE_HOME=str(self.root / "xdg"),
            HF_HOME=str(self.root / "hfhome"),
        ):
            self.assertEqual(hf_cache.hf_cache_dir(), self.root / "hfhome" / "hub")
        with mock.patch.object(Path, "home", return_value=home), clean_env(
            HF_HOME=str(self.root / "hfhome"),
            HUGGINGFACE_HUB_CACHE=str(self.root / "hfhub"),
        ):
            self.assertEqual(hf_cache.hf_cache_dir(), self.root / "hfhub")
        with mock.patch.object(Path, "home", return_value=home), clean_env(
            HF_HOME=str(self.root / "hfhome"),
            HUGGINGFACE_HUB_CACHE=str(self.root / "hfhub"),
            HF_HUB_CACHE=str(self.root / "direct"),
        ):
            self.assertEqual(hf_cache.hf_cache_dir(), self.root / "direct")
        with mock.patch.object(Path, "home", return_value=home), clean_env(
            HOME=str(self.root), USERPROFILE=str(self.root),
            HF_HUB_CACHE="~/custom-hf",
        ):
            self.assertEqual(hf_cache.hf_cache_dir(), self.root / "custom-hf")
        with mock.patch.object(Path, "home", return_value=home), clean_env(
            HOME=str(self.root), USERPROFILE=str(self.root),
            HF_HOME="$HOME/hf-env",
        ):
            self.assertEqual(hf_cache.hf_cache_dir(), self.root / "hf-env" / "hub")


class WindowsUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_windows_settings_live_in_app_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, fake_platform(
            windows=True
        ), clean_env(LOCALAPPDATA=tmp):
            settings = menubar.create_settings()
            self.assertEqual(
                Path(settings.fileName()),
                Path(tmp) / "AIProcessMonitor" / "settings.ini",
            )
            settings.setValue("test/value", "ok")
            settings.sync()
            self.assertTrue((Path(tmp) / "AIProcessMonitor" / "settings.ini").is_file())

    def test_tray_icon_platform_variants(self) -> None:
        with fake_platform(windows=True):
            windows_icon = menubar.make_tray_icon()
        self.assertFalse(windows_icon.isMask())
        self.assertGreaterEqual(len(windows_icon.availableSizes()), 3)
        with fake_platform(windows=False, macos=True):
            mac_icon = menubar.make_tray_icon()
        self.assertTrue(mac_icon.isMask())
        self.assertGreaterEqual(len(mac_icon.availableSizes()), 2)

    def test_ico_writer_emits_all_sizes(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "ai_monitor_make_icon", REPO_ROOT / "packaging" / "make_icon.py"
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        master = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
        master.fill(0xFF336699)
        target = Path(tempfile.mkdtemp()) / "AppIcon.ico"
        module.write_ico(master, target)
        data = target.read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, kind, count), (0, 1, len(module.ICO_SIZES)))
        sizes = []
        for index in range(count):
            width, height = struct.unpack_from("<BB", data, 6 + index * 16)
            sizes.append(256 if width == 0 else width)
        self.assertEqual(tuple(sizes), tuple(module.ICO_SIZES))
        self.assertIsNotNone(QIcon(str(target)))


class PackagingConsistencyTests(unittest.TestCase):
    def test_versions_and_release_asset_names_match(self) -> None:
        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        version = pyproject["project"]["version"]
        self.assertEqual(version, "0.8.0")
        self.assertEqual(platform.FALLBACK_VERSION, version)

        lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
        project_packages = [
            package for package in lock["package"]
            if package.get("name") == "ai-process-monitor"
        ]
        self.assertEqual(len(project_packages), 1)
        self.assertEqual(project_packages[0]["version"], version)

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"# AI Process Monitor v{version}", readme)
        for name in (
            f"AI-Process-Monitor-v{version}-Windows-x64-portable.zip",
            f"AI-Process-Monitor-v{version}-Windows-x64-setup.exe",
            f"AI-Process-Monitor-v{version}-macOS-arm64.dmg",
            f"AI-Process-Monitor-v{version}-macOS-arm64.zip",
        ):
            self.assertIn(name, readme, name)
        self.assertIn("%LOCALAPPDATA%\\AIProcessMonitor", readme)
        self.assertIn("%LOCALAPPDATA%\\Programs\\AI Process Monitor", readme)
        self.assertNotIn("v0.7.0-macOS", readme)

        workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        for needle in (
            "actions/checkout@v7.0.1",
            "astral-sh/setup-uv@v10.4.2",
            "macos-15",
            "windows-latest",
            "AI-Process-Monitor-v${VERSION}-Windows-x64-portable.zip",
            "AI-Process-Monitor-v${VERSION}-Windows-x64-setup.exe",
            "AI-Process-Monitor-v${VERSION}-macOS-*.dmg",
            "SHA256SUMS",
            "--smoke-test",
        ):
            self.assertIn(needle, workflow, needle)

        nsis = (REPO_ROOT / "packaging" / "windows_installer.nsi").read_text(
            encoding="utf-8"
        )
        for needle in (
            "RequestExecutionLevel user",
            r"$LOCALAPPDATA\Programs\AI Process Monitor",
            "Uninstall.exe",
            "DeleteRegKey HKCU",
        ):
            self.assertIn(needle, nsis, needle)
        self.assertIn(
            "AIProcessMonitor",
            (REPO_ROOT / "packaging" / "windows_installer.nsi").read_text(encoding="utf-8"),
        )
        for script in (
            "build_windows.ps1",
            "package_release.ps1",
            "make_portable_zip.py",
            "AIProcessMonitorWindows.spec",
        ):
            self.assertTrue((REPO_ROOT / "packaging" / script).is_file(), script)


if __name__ == "__main__":
    unittest.main()
