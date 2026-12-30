"""Isolated tests for installed AI tool detection and usage guides."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ai_monitor.tool_guide import (
    _TOOL_SPECS,
    SUPPORTED_TOOL_NAMES,
    detect_tool_guides,
)

EXPECTED_TOOL_NAMES = (
    "Aider",
    "Antigravity",
    "ChatGPT",
    "Claude Code",
    "Claude Desktop",
    "Codex",
    "Cursor",
    "DeepSeek Harness",
    "Gemini CLI",
    "Gemini Desktop",
    "GitHub Copilot CLI",
    "Hermes",
    "Kimi Code",
    "LM Studio",
    "Ollama",
    "OpenClaw",
    "OpenCode",
    "Pi",
    "Qoder CLI",
    "Windsurf",
)


class ToolGuideDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def _mac_executable(
        self,
        *,
        relative: str = "Applications/Ollama.app/Contents/Resources/ollama",
    ) -> Path:
        executable = self.home / relative
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_bytes(b"fake ollama")
        return executable

    def _write(self, path: Path, data: bytes = b"fake") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _detect(
        self,
        *,
        executable: Path | None = None,
        which=None,
        env=None,
        system: str = "macos",
        models_dir=None,
        candidate_paths=(),
    ) -> list:
        if which is None:
            if executable is None:
                which = lambda _command: None
            else:
                path = str(executable)

                def which(command):
                    return path if command in {"ollama", "ollama.exe"} else None

        return detect_tool_guides(
            home=self.home,
            env={} if env is None else env,
            which=which,
            system=system,
            models_dir=models_dir,
            candidate_paths=candidate_paths,
        )

    def test_no_tools_installed_returns_no_guides(self) -> None:
        self.assertEqual(SUPPORTED_TOOL_NAMES, EXPECTED_TOOL_NAMES)
        # Legacy candidate_paths keeps Ollama-only isolation.
        self.assertEqual(self._detect(), [])
        self.assertEqual(
            detect_tool_guides(
                home=self.home,
                env={},
                which=lambda _command: None,
                system="macos",
                candidate_paths_by_tool={},
                app_paths_by_tool={},
            ),
            [],
        )

    def test_detects_ollama_from_path_and_builds_locations_and_commands(self) -> None:
        executable = self._mac_executable()
        models = self.home / ".ollama" / "models"
        models.mkdir(parents=True)
        app_dir = self.home / "Applications" / "Ollama.app"

        guides = self._detect(executable=executable)

        self.assertEqual(len(guides), 1)
        guide = guides[0]
        self.assertEqual(guide.tool_id, "ollama")
        self.assertEqual(guide.name, "Ollama")
        self.assertEqual(guide.logo_key, "ollama")
        self.assertTrue(guide.summary)
        self.assertEqual(
            [
                (loc.key, loc.path, loc.exists, loc.openable)
                for loc in guide.locations
            ],
            [
                ("executable", str(executable), True, True),
                ("app", str(app_dir), True, True),
                ("models", str(models), True, True),
            ],
        )
        self.assertEqual(
            [loc.label for loc in guide.locations],
            ["可执行文件", "应用位置", "模型目录"],
        )
        self.assertEqual(
            [command.command for command in guide.download_commands],
            ["ollama pull llama3.2", "ollama run llama3.2"],
        )
        self.assertEqual(
            [command.key for command in guide.download_commands],
            ["pull", "run"],
        )
        self.assertEqual(
            [command.command for command in guide.other_commands],
            [
                "ollama list",
                "ollama ps",
                "ollama show llama3.2",
                "ollama rm llama3.2",
                "ollama serve",
                "ollama --version",
            ],
        )
        self.assertEqual(
            [command.key for command in guide.other_commands],
            ["list", "ps", "show", "rm", "serve", "version"],
        )
        for command in (*guide.download_commands, *guide.other_commands):
            self.assertTrue(command.title)
            self.assertTrue(command.description)
            self.assertTrue(command.command.startswith("ollama "))

    def test_models_dir_precedence_and_variable_expansion(self) -> None:
        executable = self._mac_executable()

        env_models = self.home / "env-models"
        env_models.mkdir()
        guide = self._detect(
            executable=executable,
            env={"HOME": str(self.home), "OLLAMA_MODELS": "~/env-models"},
        )[0]
        self.assertEqual(guide.locations[-1].path, str(env_models))
        self.assertTrue(guide.locations[-1].exists)

        expanded = self.home / "expanded-models"
        guide = self._detect(
            executable=executable,
            env={"HOME": str(self.home), "OLLAMA_MODELS": "$HOME/expanded-models"},
        )[0]
        self.assertEqual(guide.locations[-1].path, str(expanded))
        self.assertFalse(guide.locations[-1].exists)
        self.assertFalse(guide.locations[-1].openable)
        self.assertFalse(expanded.exists())

        explicit = self.root / "explicit-models"
        explicit.mkdir()
        guide = self._detect(
            executable=executable,
            env={"HOME": str(self.home), "OLLAMA_MODELS": "~/env-models"},
            models_dir=explicit,
        )[0]
        self.assertEqual(guide.locations[-1].path, str(explicit))
        self.assertTrue(guide.locations[-1].exists)

    def test_default_models_dir_is_not_created_when_missing(self) -> None:
        executable = self._mac_executable()
        models = self.home / ".ollama" / "models"
        self.assertFalse(models.exists())

        guide = self._detect(executable=executable)[0]

        self.assertEqual(guide.locations[-1].path, str(models))
        self.assertFalse(guide.locations[-1].exists)
        self.assertFalse(guide.locations[-1].openable)
        self.assertFalse(models.exists())
        self.assertFalse(executable.parent.joinpath("models").exists())

    def test_default_macos_candidates_find_home_application(self) -> None:
        executable = self._mac_executable()
        # candidate_paths=None uses platform defaults; the temporary home app
        # bundle is checked before system locations, isolating the test from a
        # real install on the machine running the suite.
        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda _command: None,
            system="macos",
            candidate_paths=None,
            tool_ids=("ollama",),
        )
        self.assertEqual(len(guides), 1)
        self.assertEqual(guides[0].locations[0].path, str(executable))
        self.assertEqual(
            guides[0].locations[1].path,
            str(self.home / "Applications" / "Ollama.app"),
        )

    def test_windows_install_layout_and_models_dir(self) -> None:
        install_dir = self.root / "Programs" / "Ollama"
        executable = install_dir / "ollama.exe"
        install_dir.mkdir(parents=True)
        executable.write_bytes(b"fake exe")
        (install_dir / "ollama app.exe").write_bytes(b"fake gui")
        models = self.home / ".ollama" / "models"
        models.mkdir(parents=True)

        guides = detect_tool_guides(
            home=self.home,
            env={"LOCALAPPDATA": str(self.root)},
            which=lambda _command: None,
            system="windows",
            candidate_paths=None,
            tool_ids=("ollama",),
        )

        self.assertEqual(len(guides), 1)
        guide = guides[0]
        self.assertEqual(guide.locations[0].path, str(executable))
        self.assertEqual(guide.locations[0].label, "可执行文件")
        self.assertEqual(guide.locations[1].key, "app")
        self.assertEqual(guide.locations[1].label, "安装目录")
        self.assertEqual(guide.locations[1].path, str(install_dir))
        self.assertTrue(guide.locations[1].exists)
        self.assertEqual(guide.locations[2].path, str(models))

    def test_non_file_lookup_is_ignored_and_candidate_fallback_used(self) -> None:
        directory = self.home / "not-a-file"
        directory.mkdir()
        candidate = self.home / "candidate-ollama"
        candidate.write_bytes(b"fake")
        which = lambda command: str(directory) if command == "ollama" else None

        guides = self._detect(which=which, candidate_paths=(candidate,))

        self.assertEqual(len(guides), 1)
        self.assertEqual(guides[0].locations[0].path, str(candidate))

    def test_unusable_which_falls_back_to_candidates(self) -> None:
        candidate = self._mac_executable()

        def broken_which(_command):
            raise OSError("PATH unavailable")

        guides = self._detect(which=broken_which, candidate_paths=(candidate,))

        self.assertEqual(len(guides), 1)
        self.assertEqual(guides[0].locations[0].path, str(candidate))

    def test_legacy_candidate_paths_skip_other_tools(self) -> None:
        candidate = self._mac_executable()
        fake_claude = self._write(self.root / "bin" / "claude")
        queried: list[str] = []

        def which(command):
            queried.append(command)
            if command == "claude":
                return str(fake_claude)
            return None

        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=which,
            system="macos",
            candidate_paths=(candidate,),
        )

        self.assertEqual([guide.tool_id for guide in guides], ["ollama"])
        self.assertNotIn("claude", queried)

    def test_candidate_paths_by_tool_detects_claude_code_only(self) -> None:
        executable = self._write(self.root / "bin" / "claude")
        config_dir = self.home / ".claude"
        config_dir.mkdir()

        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda _command: None,
            system="macos",
            candidate_paths_by_tool={"claude-code": (executable,)},
        )

        self.assertEqual([guide.tool_id for guide in guides], ["claude-code"])
        guide = guides[0]
        self.assertEqual(guide.name, "Claude Code")
        self.assertEqual(guide.logo_key, "claude")
        self.assertTrue(guide.summary)
        self.assertEqual(
            [
                (loc.key, loc.label, loc.path, loc.exists, loc.openable)
                for loc in guide.locations
            ],
            [
                ("executable", "可执行文件", str(executable), True, True),
                ("config", "配置目录", str(config_dir), True, True),
            ],
        )
        self.assertEqual(
            [section.title for section in guide.command_sections],
            ["安装与更新命令", "其他常用命令"],
        )
        self.assertEqual(
            [command.command for command in guide.download_commands],
            [],
        )
        self.assertEqual(
            [command.command for command in guide.command_sections[0].commands],
            [
                "curl -fsSL https://claude.ai/install.sh | bash",
                "claude update",
            ],
        )
        self.assertEqual(
            [command.command for command in guide.other_commands],
            [
                "claude",
                "claude -c",
                'claude -p "explain this project"',
                "claude mcp list",
                "claude doctor",
                "claude --version",
            ],
        )
        for section in guide.command_sections:
            for command in section.commands:
                self.assertTrue(command.title)
                self.assertTrue(command.description)
                self.assertTrue(command.command.isascii())

    def test_desktop_only_app_has_locations_and_no_commands(self) -> None:
        app_dir = self.home / "Applications" / "ChatGPT.app"
        app_dir.mkdir(parents=True)
        config_dir = self.home / "Library" / "Application Support" / "com.openai.chat"
        config_dir.mkdir(parents=True)

        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda _command: None,
            system="macos",
            app_paths_by_tool={"chatgpt": (app_dir,)},
        )

        self.assertEqual([guide.tool_id for guide in guides], ["chatgpt"])
        guide = guides[0]
        self.assertEqual(guide.name, "ChatGPT")
        self.assertEqual(
            [
                (loc.key, loc.label, loc.path, loc.exists, loc.openable)
                for loc in guide.locations
            ],
            [
                ("app", "应用位置", str(app_dir), True, True),
                ("config", "配置目录", str(config_dir), True, True),
            ],
        )
        self.assertEqual(guide.command_sections, ())
        self.assertEqual(guide.download_commands, ())
        self.assertEqual(guide.other_commands, ())
        self.assertEqual(len(guide.notes), 2)

    def test_tool_config_env_vars_are_expanded(self) -> None:
        claude = self._write(self.root / "bin" / "claude")
        codex = self._write(self.root / "bin" / "codex")
        claude_dir = self.home / "custom-claude"
        claude_dir.mkdir()
        codex_dir = self.home / "custom-codex"
        codex_dir.mkdir()

        guides = detect_tool_guides(
            home=self.home,
            env={
                "HOME": str(self.home),
                "CLAUDE_CONFIG_DIR": "$HOME/custom-claude",
                "CODEX_HOME": "~/custom-codex",
            },
            which=lambda _command: None,
            system="macos",
            candidate_paths_by_tool={
                "claude-code": (claude,),
                "codex": (codex,),
            },
            tool_ids=("claude-code", "codex"),
        )

        by_id = {guide.tool_id: guide for guide in guides}
        self.assertEqual(
            [loc.path for loc in by_id["claude-code"].locations if loc.key == "config"],
            [str(claude_dir)],
        )
        self.assertEqual(
            [loc.path for loc in by_id["codex"].locations if loc.key == "config"],
            [str(codex_dir)],
        )

    def test_windows_default_candidates_and_app_detection(self) -> None:
        appdata = self.root / "Roaming"
        local_appdata = self.root / "Local"
        copilot = self._write(appdata / "npm" / "copilot.cmd")
        claude_exe = self._write(local_appdata / "AnthropicClaude" / "Claude.exe")

        guides = detect_tool_guides(
            home=self.home,
            env={
                "APPDATA": str(appdata),
                "LOCALAPPDATA": str(local_appdata),
            },
            which=lambda _command: None,
            system="windows",
            tool_ids=("claude-desktop", "github-copilot-cli"),
        )

        by_id = {guide.tool_id: guide for guide in guides}
        self.assertEqual(
            list(by_id),
            ["claude-desktop", "github-copilot-cli"],
        )
        claude_locations = by_id["claude-desktop"].locations
        self.assertEqual(claude_locations[0].key, "app")
        self.assertEqual(claude_locations[0].label, "安装目录")
        self.assertEqual(claude_locations[0].path, str(claude_exe.parent))
        self.assertEqual(claude_locations[1].key, "config")
        self.assertEqual(
            claude_locations[1].path, str(appdata / "Claude")
        )
        copilot_locations = by_id["github-copilot-cli"].locations
        self.assertEqual(copilot_locations[0].key, "executable")
        self.assertEqual(copilot_locations[0].path, str(copilot))
        self.assertEqual(
            copilot_locations[1].path, str(self.home / ".copilot")
        )
        self.assertEqual(
            by_id["github-copilot-cli"].other_commands[0].command, "copilot"
        )

    def test_linux_default_cli_candidate_and_nvm_candidates(self) -> None:
        kimi = self._write(self.home / ".local" / "bin" / "kimi")
        gemini = self._write(
            self.home / ".nvm" / "versions" / "node" / "v24.24.0"
            / "bin" / "gemini"
        )

        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda _command: None,
            system="linux",
            tool_ids=("gemini-cli", "kimi-code"),
        )

        self.assertEqual(
            [guide.tool_id for guide in guides], ["gemini-cli", "kimi-code"]
        )
        self.assertEqual(
            guides[0].locations[0].path, str(gemini)
        )
        self.assertEqual(
            guides[1].locations[0].path, str(kimi)
        )
        self.assertIn(
            "kimi upgrade",
            [command.command for command in guides[1].command_sections[0].commands],
        )
        self.assertEqual(
            [loc.path for loc in guides[1].locations if loc.key == "config"],
            [str(self.home / ".kimi-code")],
        )

    def test_all_supported_tools_build_complete_guides(self) -> None:
        cli_paths: dict[str, tuple[Path, ...]] = {}
        app_paths: dict[str, tuple[Path, ...]] = {}
        for spec in _TOOL_SPECS:
            if spec.aliases:
                cli_paths[spec.tool_id] = (
                    self._write(self.root / "bin" / spec.tool_id / spec.aliases[0]),
                )
            if spec.mac_app:
                app_dir = self.home / "Applications" / f"{spec.mac_app}.app"
                app_dir.mkdir(parents=True, exist_ok=True)
                app_paths[spec.tool_id] = (app_dir,)

        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda _command: None,
            system="macos",
            candidate_paths_by_tool=cli_paths,
            app_paths_by_tool=app_paths,
        )

        self.assertEqual(
            [guide.name for guide in guides], list(EXPECTED_TOOL_NAMES)
        )
        self.assertEqual(len({guide.tool_id for guide in guides}), 20)
        tools_with_commands = 0
        for guide in guides:
            self.assertTrue(guide.summary)
            self.assertTrue(guide.locations)
            self.assertTrue(guide.notes)
            self.assertEqual(
                len({loc.key for loc in guide.locations}),
                len(guide.locations),
            )
            for location in guide.locations:
                self.assertIn(
                    location.label,
                    {"可执行文件", "应用位置", "安装目录", "配置目录", "配置文件", "模型目录"},
                )
            if guide.command_sections:
                tools_with_commands += 1
            seen_command_keys: set[str] = set()
            for section in guide.command_sections:
                self.assertTrue(section.title)
                self.assertTrue(section.commands)
                section_keys: set[str] = set()
                for command in section.commands:
                    self.assertTrue(command.key)
                    self.assertTrue(command.title)
                    self.assertTrue(command.description)
                    self.assertTrue(command.command)
                    self.assertTrue(command.command.isascii())
                    self.assertNotIn(command.key, section_keys)
                    section_keys.add(command.key)
                    seen_command_keys.add(command.key)
            self.assertTrue(seen_command_keys or guide.tool_id in {
                "chatgpt", "claude-desktop", "gemini-desktop",
            })
        self.assertEqual(tools_with_commands, 17)


if __name__ == "__main__":
    unittest.main()
