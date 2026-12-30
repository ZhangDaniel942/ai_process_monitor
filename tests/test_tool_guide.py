"""Isolated tests for installed AI tool detection and usage guides."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ai_monitor.tool_guide import SUPPORTED_TOOL_NAMES, detect_tool_guides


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

    def test_no_ollama_returns_no_guides(self) -> None:
        self.assertEqual(SUPPORTED_TOOL_NAMES, ("Ollama",))
        self.assertEqual(self._detect(), [])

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


if __name__ == "__main__":
    unittest.main()
