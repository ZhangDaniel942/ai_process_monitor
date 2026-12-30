"""Offscreen tests for the Usage Guide tab UI."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QLabel, QLineEdit, QWidget,
)

import ai_monitor.i18n as i18n
import ai_monitor.theme as theme
import ai_monitor.tool_guide_ui as ui_module
from ai_monitor.tool_guide import _TOOL_SPECS, detect_tool_guides
from ai_monitor.tool_guide_ui import ToolGuideWidget
from ai_monitor.theme import apply_theme


class ToolGuideUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app, "light", notify=False)

    def setUp(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        self.addCleanup(lambda: theme.apply_theme(self.app, "light", notify=False))
        i18n.set_language("zh", retranslate=False)
        theme.apply_theme(self.app, "light", notify=False)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.executable = (
            self.home / "Applications" / "Ollama.app"
            / "Contents" / "Resources" / "ollama"
        )
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b"fake ollama")
        self.models = self.home / ".ollama" / "models"
        self.models.mkdir(parents=True)
        self.app_dir = self.home / "Applications" / "Ollama.app"
        self.guide = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda command: (
                str(self.executable) if command == "ollama" else None
            ),
            system="macos",
            candidate_paths=(),
        )[0]
        clipboard = QApplication.clipboard()
        previous_clipboard = clipboard.text()
        self.addCleanup(clipboard.setText, previous_clipboard)

    def _widget(self, discover) -> ToolGuideWidget:
        widget = ToolGuideWidget(discover=discover)
        widget.resize(1000, 760)
        widget.show()
        self.app.processEvents()
        self.addCleanup(widget.close)
        return widget

    def _collect_cjk(
        self, root: QWidget, *, ignore: set[int] | None = None
    ) -> dict[str, set[str]]:
        cjk = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
        found: dict[str, set[str]] = {}
        ignored = ignore or set()

        def add(source: str, text) -> None:
            if isinstance(text, str) and cjk.search(text):
                found.setdefault(text, set()).add(source)

        for widget in [root, *root.findChildren(QWidget)]:
            if id(widget) in ignored:
                continue
            cls = type(widget).__name__
            if isinstance(widget, QLabel):
                add(cls + ".text", widget.text())
            if isinstance(widget, QAbstractButton):
                add(cls + ".text", widget.text())
            if isinstance(widget, QLineEdit) and widget.isReadOnly():
                add(cls + ".text", widget.text())
            if isinstance(widget, QComboBox):
                for index in range(widget.count()):
                    add(cls + ".item", widget.itemText(index))
            add(cls + ".tooltip", widget.toolTip())
        return found

    def test_displays_locations_and_commands_and_handles_actions(self) -> None:
        discover = mock.Mock(return_value=[self.guide])
        widget = self._widget(discover)
        self.assertEqual(discover.call_count, 1)

        self.assertTrue(widget.tool_combo.isEnabled())
        self.assertEqual(widget.tool_combo.count(), 1)
        self.assertEqual(widget.tool_combo.currentText(), "Ollama")
        self.assertEqual(widget.tool_combo.currentData(), "ollama")
        self.assertEqual(widget.status_label.text(), "已检测到 1 个已安装工具")
        self.assertEqual(widget.title_label.text(), "使用指南")
        self.assertEqual(widget.refresh_btn.text(), "重新检测")

        self.assertEqual(widget.tool_title_label.text(), "Ollama")
        self.assertIn("本地运行与管理大语言模型", widget.tool_summary_label.text())
        self.assertTrue(any(
            label.text() == "已安装" for label in widget.findChildren(QLabel)
        ))

        labels = [row["label"].text() for row in widget.location_rows]
        paths = [row["path_label"].text() for row in widget.location_rows]
        self.assertEqual(labels, ["可执行文件", "应用位置", "模型目录"])
        self.assertEqual(
            paths,
            [str(self.executable), str(self.app_dir), str(self.models)],
        )
        self.assertTrue(
            all(row["open_button"].isEnabled() for row in widget.location_rows)
        )

        download_titles = [
            row["title_label"].text() for row in widget.download_command_rows
        ]
        download_commands = [
            row["command_label"].text() for row in widget.download_command_rows
        ]
        self.assertEqual(download_titles, ["下载模型", "下载并运行模型"])
        self.assertEqual(
            download_commands,
            ["ollama pull llama3.2", "ollama run llama3.2"],
        )
        self.assertEqual(len(widget.other_command_rows), 6)
        self.assertEqual(
            [row["command_label"].text() for row in widget.other_command_rows],
            [
                "ollama list",
                "ollama ps",
                "ollama show llama3.2",
                "ollama rm llama3.2",
                "ollama serve",
                "ollama --version",
            ],
        )
        self.assertIn(
            "命令仅供复制参考", " ".join(
                label.text() for label in widget.findChildren(QLabel)
            )
        )

        # Copy path.
        first_row = widget.location_rows[0]
        first_row["copy_button"].click()
        self.app.processEvents()
        self.assertEqual(QApplication.clipboard().text(), str(self.executable))
        self.assertFalse(widget.action_note.isHidden())
        self.assertEqual(
            widget.action_note.text(), f"已复制路径：{self.executable}"
        )

        # Copy command.
        first_command = widget.download_command_rows[0]
        first_command["copy_button"].click()
        self.app.processEvents()
        self.assertEqual(QApplication.clipboard().text(), "ollama pull llama3.2")
        self.assertEqual(
            widget.action_note.text(), "已复制命令：ollama pull llama3.2"
        )

        # Open folder buttons open the containing folder (or the folder itself).
        opened: list[str] = []

        def fake_open_url(url):
            opened.append(url.toLocalFile())
            return True

        with mock.patch.object(
            ui_module.QDesktopServices, "openUrl", side_effect=fake_open_url
        ):
            for row in widget.location_rows:
                row["open_button"].click()
        self.app.processEvents()
        self.assertEqual(
            opened,
            [
                str(self.executable.parent),
                str(self.app_dir),
                str(self.models),
            ],
        )

        # Manual rescan re-runs detection and clears the action note.
        widget.refresh_btn.click()
        self.app.processEvents()
        self.assertEqual(discover.call_count, 2)
        self.assertTrue(widget.action_note.isHidden())
        self.assertEqual(widget.action_note.text(), "")
        self.assertEqual(widget.tool_title_label.text(), "Ollama")

    def test_empty_state_and_language_switch(self) -> None:
        widget = self._widget(lambda: [])
        self.assertFalse(widget.tool_combo.isEnabled())
        self.assertEqual(widget.tool_combo.count(), 1)
        self.assertEqual(widget.tool_combo.currentText(), "未检测到已安装的 AI 工具")
        self.assertEqual(widget.status_label.text(), "未检测到已安装的 AI 工具")
        self.assertEqual(
            widget.empty_title_label.text(), "未检测到已安装的 AI 工具"
        )
        empty_text = widget.empty_text_label.text()
        self.assertIn("当前支持检测：Aider", empty_text)
        self.assertIn("Ollama", empty_text)
        self.assertIn("Windsurf", empty_text)
        self.assertIn("重新检测", empty_text)
        self.assertEqual(widget.location_rows, [])

        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.title_label.text(), "Usage Guide")
        self.assertEqual(widget.refresh_btn.text(), "Rescan")
        self.assertEqual(
            widget.tool_combo.currentText(), "No installed AI tools detected"
        )
        self.assertEqual(widget.status_label.text(), "No installed AI tools detected")
        self.assertEqual(
            widget.empty_title_label.text(), "No installed AI tools detected"
        )
        self.assertIn(
            "Currently supports detecting: Aider",
            widget.empty_text_label.text(),
        )
        self.assertIn("Ollama", widget.empty_text_label.text())
        self.assertIn("Windsurf.", widget.empty_text_label.text())
        self.assertIn(
            'Click "Rescan" after installation.', widget.empty_text_label.text()
        )
        self.assertEqual(self._collect_cjk(widget), {})

        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.title_label.text(), "使用指南")
        self.assertEqual(widget.refresh_btn.text(), "重新检测")
        self.assertEqual(widget.tool_combo.currentText(), "未检测到已安装的 AI 工具")
        self.assertIn("当前支持检测：Aider", widget.empty_text_label.text())
        self.assertIn("Windsurf", widget.empty_text_label.text())

    def test_detection_error_is_shown_and_recovers_on_rescan(self) -> None:
        attempts = [RuntimeError("boom"), [self.guide]]

        def discover():
            result = attempts.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        widget = self._widget(discover)
        self.assertEqual(widget.status_label.text(), "检测失败：boom")
        self.assertEqual(widget.empty_title_label.text(), "无法检测已安装的 AI 工具")
        self.assertIn("检测失败：boom", widget.empty_text_label.text())
        self.assertFalse(widget.tool_combo.isEnabled())
        self.assertEqual(widget.tool_combo.currentText(), "未检测到已安装的 AI 工具")

        widget.refresh_btn.click()
        self.app.processEvents()
        self.assertIsNone(widget._last_error)
        self.assertEqual(widget.status_label.text(), "已检测到 1 个已安装工具")
        self.assertEqual(widget.tool_title_label.text(), "Ollama")
        self.assertEqual(len(widget.location_rows), 3)

    def test_tool_switching_refresh_selection_and_language_round_trip(self) -> None:
        other = replace(
            self.guide,
            tool_id="other",
            name="OtherTool",
            logo_key="",
            accent="violet",
        )
        discover = mock.Mock(return_value=[self.guide, other])
        widget = self._widget(discover)
        self.assertEqual(widget.tool_combo.count(), 2)
        self.assertEqual(
            [widget.tool_combo.itemText(i) for i in range(2)],
            ["Ollama", "OtherTool"],
        )

        widget.tool_combo.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.tool_title_label.text(), "OtherTool")
        self.assertEqual(widget._current_id, "other")

        widget.refresh_btn.click()
        self.app.processEvents()
        self.assertEqual(widget._current_id, "other")
        self.assertEqual(widget.tool_title_label.text(), "OtherTool")
        self.assertEqual(widget.tool_combo.currentText(), "OtherTool")

        # Copy a path, then switch language: the selection, user data, and
        # command text remain intact while UI-owned strings translate.
        path_row = widget.location_rows[0]
        path_label = path_row["path_label"]
        path_row["copy_button"].click()
        self.app.processEvents()
        original_path = path_label.text()
        original_command = widget.download_command_rows[0]["command_label"].text()

        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget._current_id, "other")
        self.assertEqual(widget.tool_combo.currentText(), "OtherTool")
        self.assertEqual(
            [widget.tool_combo.itemText(i) for i in range(2)],
            ["Ollama", "OtherTool"],
        )
        self.assertEqual(widget.tool_title_label.text(), "OtherTool")
        self.assertEqual(widget.status_label.text(), "Detected 2 installed tool(s)")
        self.assertEqual(widget.title_label.text(), "Usage Guide")
        self.assertEqual(widget.refresh_btn.text(), "Rescan")
        self.assertEqual(widget.location_rows[0]["path_label"].text(), original_path)
        self.assertEqual(
            widget.download_command_rows[0]["command_label"].text(),
            original_command,
        )
        section_labels = [
            label.text() for label in widget.findChildren(QLabel)
            if label.objectName() == "sectionLabel"
        ]
        self.assertEqual(
            section_labels,
            ["Install locations", "Model download commands", "Other common commands"],
        )
        self.assertEqual(
            widget.action_note.text(), f"Path copied: {original_path}"
        )
        self.assertEqual(
            [widget.location_rows[i]["label"].text() for i in range(3)],
            ["Executable", "Application location", "Model directory"],
        )
        ignored = {id(row["path_label"]) for row in widget.location_rows}
        self.assertEqual(self._collect_cjk(widget, ignore=ignored), {})

        # Switching back restores the Chinese UI copy and re-renders the action
        # note without losing or rewriting user data.
        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget._current_id, "other")
        self.assertEqual(widget.tool_combo.currentText(), "OtherTool")
        self.assertEqual(widget.tool_title_label.text(), "OtherTool")
        self.assertEqual(widget.status_label.text(), "已检测到 2 个已安装工具")
        self.assertEqual(widget.title_label.text(), "使用指南")
        self.assertEqual(widget.refresh_btn.text(), "重新检测")
        self.assertEqual(widget.location_rows[0]["path_label"].text(), original_path)
        self.assertEqual(
            widget.action_note.text(), f"已复制路径：{original_path}"
        )
        self.assertEqual(
            widget.location_rows[0]["label"].text(), "可执行文件"
        )

    def test_multi_tool_desktop_cli_sections_and_language_round_trip(self) -> None:
        claude_exe = self.home / ".local" / "bin" / "claude"
        claude_exe.parent.mkdir(parents=True)
        claude_exe.write_bytes(b"fake claude")
        claude_config = self.home / ".claude"
        claude_config.mkdir()
        aider_exe = self.home / ".local" / "bin" / "aider"
        aider_exe.write_bytes(b"fake aider")
        aider_config = self.home / ".aider.conf.yml"
        aider_config.write_text("model: test\n", encoding="utf-8")
        chatgpt_app = self.home / "Applications" / "ChatGPT.app"
        chatgpt_app.mkdir(parents=True)
        chatgpt_config = (
            self.home / "Library" / "Application Support" / "com.openai.chat"
        )
        chatgpt_config.mkdir(parents=True)

        guides = detect_tool_guides(
            home=self.home,
            env={},
            which=lambda _command: None,
            system="macos",
            candidate_paths_by_tool={
                "aider": (aider_exe,),
                "claude-code": (claude_exe,),
            },
            app_paths_by_tool={"chatgpt": (chatgpt_app,)},
        )
        widget = self._widget(lambda: guides)

        self.assertEqual(
            [widget.tool_combo.itemText(i) for i in range(widget.tool_combo.count())],
            ["Aider", "ChatGPT", "Claude Code"],
        )
        self.assertEqual(widget.status_label.text(), "已检测到 3 个已安装工具")

        # Aider: a CLI tool with an optional config file.
        self.assertEqual(
            [row["label"].text() for row in widget.location_rows],
            ["可执行文件", "配置文件"],
        )
        self.assertEqual(
            widget.location_rows[1]["open_button"].toolTip(),
            "在 Finder 中打开配置文件所在目录",
        )

        # ChatGPT: desktop app only, so no command sections are rendered.
        widget.tool_combo.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.tool_title_label.text(), "ChatGPT")
        self.assertEqual(
            [row["label"].text() for row in widget.location_rows],
            ["应用位置", "配置目录"],
        )
        self.assertEqual(widget.command_section_rows, [])
        self.assertEqual(widget.command_rows, [])
        section_labels = [
            label.text() for label in widget.findChildren(QLabel)
            if label.objectName() == "sectionLabel"
        ]
        self.assertEqual(section_labels, ["安装位置"])

        # Claude Code: install/update and common command sections.
        widget.tool_combo.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(widget.tool_title_label.text(), "Claude Code")
        self.assertEqual(
            [row["title"] for row in widget.command_section_rows],
            ["安装与更新命令", "其他常用命令"],
        )
        self.assertEqual(widget.download_command_rows, [])
        self.assertEqual(len(widget.other_command_rows), 6)
        self.assertEqual(len(widget.command_rows), 8)
        self.assertEqual(
            widget.command_rows[0]["command_label"].text(),
            "curl -fsSL https://claude.ai/install.sh | bash",
        )
        self.assertEqual(
            widget.location_rows[1]["open_button"].toolTip(),
            "在 Finder 中打开配置目录",
        )

        widget.command_rows[0]["copy_button"].click()
        self.app.processEvents()
        self.assertEqual(
            QApplication.clipboard().text(),
            "curl -fsSL https://claude.ai/install.sh | bash",
        )
        self.assertEqual(
            widget.action_note.text(),
            "已复制命令：curl -fsSL https://claude.ai/install.sh | bash",
        )

        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget._current_id, "claude-code")
        self.assertEqual(widget.tool_title_label.text(), "Claude Code")
        self.assertEqual(widget.status_label.text(), "Detected 3 installed tool(s)")
        self.assertEqual(
            [
                label.text() for label in widget.findChildren(QLabel)
                if label.objectName() == "sectionLabel"
            ],
            [
                "Install locations",
                "Install and update commands",
                "Other common commands",
            ],
        )
        self.assertEqual(
            widget.location_rows[1]["open_button"].toolTip(),
            "Open config directory in Finder",
        )
        self.assertEqual(
            widget.command_rows[0]["copy_button"].toolTip(),
            "Copy this command to the clipboard (it will not be executed)",
        )
        self.assertEqual(
            widget.action_note.text(),
            "Command copied: curl -fsSL https://claude.ai/install.sh | bash",
        )
        ignored = {id(row["path_label"]) for row in widget.location_rows}
        self.assertEqual(self._collect_cjk(widget, ignore=ignored), {})

        widget.tool_combo.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(
            [row["label"].text() for row in widget.location_rows],
            ["Executable", "Config file"],
        )
        self.assertEqual(
            widget.location_rows[1]["open_button"].toolTip(),
            "Open config file folder in Finder",
        )
        ignored = {id(row["path_label"]) for row in widget.location_rows}
        self.assertEqual(self._collect_cjk(widget, ignore=ignored), {})

        widget.tool_combo.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.command_section_rows, [])
        self.assertEqual(
            [
                label.text() for label in widget.findChildren(QLabel)
                if label.objectName() == "sectionLabel"
            ],
            ["Install locations"],
        )
        ignored = {id(row["path_label"]) for row in widget.location_rows}
        self.assertEqual(self._collect_cjk(widget, ignore=ignored), {})

        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget._current_id, "chatgpt")
        self.assertEqual(widget.tool_title_label.text(), "ChatGPT")
        self.assertEqual(widget.status_label.text(), "已检测到 3 个已安装工具")

    def test_all_detected_tools_render_without_cjk_in_english(self) -> None:
        all_home = self.root / "all-home"
        all_home.mkdir()
        cli_paths: dict[str, tuple[Path, ...]] = {}
        app_paths: dict[str, tuple[Path, ...]] = {}
        for spec in _TOOL_SPECS:
            if spec.aliases:
                executable = all_home / ".local" / "bin" / spec.aliases[0]
                executable.parent.mkdir(parents=True, exist_ok=True)
                executable.write_bytes(b"fake")
                cli_paths[spec.tool_id] = (executable,)
            if spec.mac_app:
                app_dir = all_home / "Applications" / f"{spec.mac_app}.app"
                app_dir.mkdir(parents=True, exist_ok=True)
                app_paths[spec.tool_id] = (app_dir,)
        guides = detect_tool_guides(
            home=all_home,
            env={},
            which=lambda _command: None,
            system="macos",
            candidate_paths_by_tool=cli_paths,
            app_paths_by_tool=app_paths,
        )
        self.assertEqual(len(guides), 20)

        widget = self._widget(lambda: guides)
        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.status_label.text(), "Detected 20 installed tool(s)")
        self.assertEqual(widget.title_label.text(), "Usage Guide")
        self.assertEqual(widget.tool_combo.count(), 20)

        for index in range(widget.tool_combo.count()):
            widget.tool_combo.setCurrentIndex(index)
            self.app.processEvents()
            tool_id = widget.tool_combo.itemData(index)
            self.assertEqual(widget._current_id, tool_id)
            self.assertEqual(
                widget.tool_title_label.text(),
                widget.tool_combo.itemText(index),
            )
            ignored = {id(row["path_label"]) for row in widget.location_rows}
            self.assertEqual(
                self._collect_cjk(widget, ignore=ignored),
                {},
                f"untranslated text for {tool_id}",
            )

    def test_theme_switch_updates_inline_styles_and_preserves_selection(self) -> None:
        other = replace(
            self.guide,
            tool_id="other",
            name="OtherTool",
            logo_key="",
        )
        widget = self._widget(lambda: [self.guide, other])
        widget.tool_combo.setCurrentIndex(1)
        self.app.processEvents()
        widget.location_rows[0]["copy_button"].click()
        self.app.processEvents()

        light_text = theme.TEXT
        light_body = theme.TEXT_BODY
        self.assertEqual(
            widget.location_rows[0]["path_label"].styleSheet(),
            f"color: {light_body}; background: transparent;",
        )
        self.assertEqual(
            widget.download_command_rows[0]["command_label"].styleSheet(),
            f"color: {light_text}; background: transparent;",
        )
        self.assertIn(
            f"color: {theme.color('GREEN')}",
            widget.action_note.styleSheet(),
        )

        apply_theme(self.app, "dark", notify=False)
        widget.apply_app_theme()
        self.app.processEvents()
        self.assertNotEqual(theme.TEXT, light_text)
        self.assertNotEqual(theme.TEXT_BODY, light_body)
        self.assertEqual(widget._current_id, "other")
        self.assertEqual(widget.tool_title_label.text(), "OtherTool")
        self.assertEqual(
            widget.location_rows[0]["path_label"].styleSheet(),
            f"color: {theme.TEXT_BODY}; background: transparent;",
        )
        self.assertEqual(
            widget.download_command_rows[0]["command_label"].styleSheet(),
            f"color: {theme.TEXT}; background: transparent;",
        )
        self.assertIn(
            f"color: {theme.color('GREEN')}",
            widget.action_note.styleSheet(),
        )


if __name__ == "__main__":
    unittest.main()
