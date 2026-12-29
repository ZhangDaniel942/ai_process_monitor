"""Offscreen tests for the Ollama cache monitor UI."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QHeaderView, QLabel, QLineEdit,
    QMenu, QMessageBox, QSplitter, QTabWidget, QTableWidget, QWidget,
)

import ai_monitor.i18n as i18n
import ai_monitor.ollama_cache_ui as ui_module
import ai_monitor.theme as theme
from ai_monitor.ollama_cache_monitor import scan_ollama_cache
from ai_monitor.ollama_cache_ui import (
    BLOB_FILTER_OPTIONS, MODEL_FILTER_OPTIONS, OllamaCacheMonitorWidget,
)
from ai_monitor.theme import apply_theme
from ai_monitor.widgets import SPLITTER_HANDLE_WIDTH


def _digest(character: str) -> str:
    return character * 64


def _write_blob(
    root: Path, character: str, size: int, *, partial: bool = False
) -> Path:
    blobs = root / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    suffix = "-partial" if partial else ""
    path = blobs / f"sha256-{_digest(character)}{suffix}"
    path.write_bytes(b"x" * size)
    return path


def _write_manifest(root: Path, relative: str, payload: dict | str) -> Path:
    path = root / "manifests" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class OllamaCacheUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app, "light", notify=False)

    def setUp(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        i18n.set_language("zh", retranslate=False)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "models"
        self.root.mkdir()
        self._build_store()
        self.snapshot = scan_ollama_cache(self.root)

    def _build_store(self) -> None:
        # Complete model + shared model reuse config/model blobs.
        _write_blob(self.root, "a", 10)
        _write_blob(self.root, "b", 20)
        _write_blob(self.root, "c", 30)
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/complete/latest",
            {
                "config": {
                    "mediaType": "application/vnd.docker.container.image.v1+json",
                    "digest": f"sha256:{_digest('a')}",
                    "size": 10,
                },
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": f"sha256:{_digest('b')}",
                        "size": 20,
                    },
                    {
                        "mediaType": "application/vnd.ollama.image.template",
                        "digest": f"sha256:{_digest('c')}",
                        "size": 30,
                    },
                ],
            },
        )
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/shared/7b",
            {
                "config": {
                    "mediaType": "application/vnd.oci.image.config.v1+json",
                    "digest": f"sha256:{_digest('a')}",
                    "size": 10,
                },
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": f"sha256:{_digest('b')}",
                        "size": 20,
                    },
                ],
            },
        )
        # Mismatched layer size.
        _write_blob(self.root, "d", 31)
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/bad-size/q4",
            {
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": f"sha256:{_digest('d')}",
                        "size": 40,
                    },
                ],
            },
        )
        # Incomplete download + missing layer.
        _write_blob(self.root, "f", 7, partial=True)
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/partial-model/7b",
            {
                "config": {
                    "mediaType": "application/vnd.ollama.image.config",
                    "digest": f"sha256:{_digest('f')}",
                    "size": 60,
                },
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": f"sha256:{_digest('e')}",
                        "size": 50,
                    },
                ],
            },
        )
        # Manifest-level warning.
        _write_manifest(
            self.root,
            "registry.ollama.ai/org/warned/tag",
            {
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": "not a digest",
                        "size": 1,
                    },
                    "bad",
                ],
            },
        )
        # Corrupt JSON + invalid path -> scan warnings.
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/corrupt/latest",
            "{broken",
        )
        _write_manifest(self.root, "short/path", {"layers": []})
        # Orphan complete blob + orphan partial download.
        _write_blob(self.root, "g", 5)
        _write_blob(self.root, "h", 3, partial=True)

    _UNSET = object()

    def _widget(
        self, *, autostart: bool = False, snapshot=_UNSET
    ) -> OllamaCacheMonitorWidget:
        widget = OllamaCacheMonitorWidget(
            cache_dir=self.root, autostart=autostart
        )
        self.addCleanup(widget.close)
        if snapshot is self._UNSET:
            snapshot = self.snapshot
        if snapshot is not None:
            widget.apply_cache_snapshot(snapshot)
        self.app.processEvents()
        return widget

    def _wait(self, predicate, timeout: float = 6.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return bool(predicate())

    def _row_for(self, table: QTableWidget, column: int, text: str) -> int:
        for row in range(table.rowCount()):
            cell = table.item(row, column)
            if cell is not None and cell.text() == text:
                return row
        self.fail(f"row with {text!r} not found in column {column}")

    def _select_model(self, widget: OllamaCacheMonitorWidget, name: str) -> int:
        row = self._row_for(widget.table, 0, name)
        widget.table.selectRow(row)
        self.app.processEvents()
        return row

    def _select_blob(
        self, widget: OllamaCacheMonitorWidget, digest_short: str
    ) -> int:
        row = self._row_for(widget.blob_table, 0, digest_short)
        widget.blob_table.selectRow(row)
        self.app.processEvents()
        return row

    def _collect_cjk(self, root: QWidget) -> dict[str, set[str]]:
        cjk = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
        found: dict[str, set[str]] = {}

        def add(source: str, text) -> None:
            if isinstance(text, str) and cjk.search(text):
                found.setdefault(text, set()).add(source)

        for widget in [root, *root.findChildren(QWidget)]:
            cls = type(widget).__name__
            if isinstance(widget, QLabel):
                add(cls + ".text", widget.text())
            if isinstance(widget, QAbstractButton):
                add(cls + ".text", widget.text())
            if isinstance(widget, QLineEdit):
                if widget.isReadOnly():
                    add(cls + ".text", widget.text())
                add(cls + ".placeholder", widget.placeholderText())
            if isinstance(widget, QComboBox):
                for index in range(widget.count()):
                    add(cls + ".item", widget.itemText(index))
            if isinstance(widget, QTabWidget):
                for index in range(widget.count()):
                    add("tab.text", widget.tabText(index))
            if isinstance(widget, QTableWidget):
                for column in range(widget.columnCount()):
                    header = widget.horizontalHeaderItem(column)
                    if header is not None:
                        add("table.header", header.text())
                        add("table.header.tip", header.toolTip())
                for row in range(widget.rowCount()):
                    for column in range(widget.columnCount()):
                        item = widget.item(row, column)
                        if item is not None:
                            add("table.item", item.text())
                            add("table.item.tip", item.toolTip())
            add(cls + ".tooltip", widget.toolTip())
        return found

    def test_cards_model_table_detail_and_layers(self) -> None:
        widget = self._widget()
        self.assertEqual(widget.sub_tabs.count(), 2)
        self.assertEqual(widget.sub_tabs.tabText(0), "模型缓存")
        self.assertEqual(widget.sub_tabs.tabText(1), "Blobs 与异常")
        self.assertEqual(widget.card_models.value.text(), "5")
        self.assertEqual(widget.card_blobs.value.text(), "5")
        self.assertEqual(widget.card_issues.value.text(), "4")
        self.assertIn(widget.card_size.unit.text(), ("B", "KB", "MB", "GB"))
        self.assertEqual(widget.table.columnCount(), 7)
        self.assertEqual(widget.table.rowCount(), 5)
        self.assertEqual(widget.blob_table.columnCount(), 5)
        self.assertEqual(widget.blob_table.rowCount(), 8)
        self.assertEqual(widget.layers_table.columnCount(), 4)
        self.assertTrue(widget.scan_note.isVisibleTo(widget))
        self.assertIn("提示：", widget.scan_note.text())
        self.assertIn("无法解析模型清单", widget.scan_note.text())
        self.assertIn("忽略无效模型清单路径", widget.scan_note.text())
        self.assertIn("共 5 个模型 · 5 个 Blob · 占用", widget.list_note.text())
        self.assertIn("扫描于", widget.list_note.text())
        self.assertFalse(widget.anomaly_frame.isHidden())
        anomaly = widget.anomaly_label.text()
        self.assertIn("发现异常分片：", anomaly)
        self.assertIn("孤立 1（5 B）", anomaly)
        self.assertIn("未完成 2（10 B）", anomaly)
        self.assertIn("缺失 1", anomaly)
        self.assertFalse(widget.dir_open_btn.isEnabled() is False)

        # Complete model: config, model weights and template layers.
        self._select_model(widget, "complete")
        self.assertEqual(widget.detail_title.text(), "complete:latest")
        self.assertEqual(
            widget.detail_subtitle.text(),
            "来源：registry.ollama.ai/library · "
            "清单：registry.ollama.ai/library/complete/latest",
        )
        self.assertIn("完整", widget.detail_badges.text())
        self.assertIn("3 个分片", widget.detail_badges.text())
        self.assertEqual(widget.meta_labels["状态"].text(), "完整")
        self.assertEqual(widget.meta_labels["占用空间"].text(), "60 B")
        self.assertEqual(widget.meta_labels["分片"].text(), "3 / 3")
        self.assertNotEqual(widget.meta_labels["最近修改"].text(), "—")
        self.assertEqual(widget.layers_table.rowCount(), 3)
        self.assertFalse(widget.layers_table.isHidden())
        self.assertEqual(widget.layers_count.text(), "3")
        self.assertEqual(
            [widget.layers_table.item(row, 0).text() for row in range(3)],
            ["配置", "模型权重", "模板"],
        )
        self.assertEqual(
            [widget.layers_table.item(row, 1).text() for row in range(3)],
            [f"sha256:{'a' * 12}", f"sha256:{'b' * 12}", f"sha256:{'c' * 12}"],
        )
        self.assertEqual(
            [widget.layers_table.item(row, 2).text() for row in range(3)],
            ["10 B", "20 B", "30 B"],
        )
        self.assertEqual(
            [widget.layers_table.item(row, 3).text() for row in range(3)],
            ["正常", "正常", "正常"],
        )
        self.assertIn(
            "已存在 3 / 3 个分片",
            widget.table.item(self._row_for(
                widget.table, 0, "complete"), 4).toolTip(),
        )

        # Size mismatch model + layer tooltip.
        self._select_model(widget, "bad-size")
        self.assertEqual(widget.meta_labels["状态"].text(), "大小不符")
        self.assertEqual(
            widget.meta_labels["状态"].toolTip(), "有 1 个分片大小不符"
        )
        self.assertEqual(widget.layers_table.rowCount(), 1)
        self.assertEqual(widget.layers_table.item(0, 2).text(), "31 B")
        self.assertEqual(widget.layers_table.item(0, 3).text(), "大小不符")
        self.assertEqual(
            widget.layers_table.item(0, 2).toolTip(),
            "实际大小 31 B · 声明大小 40 B",
        )

        # Missing and incomplete layer states.
        self._select_model(widget, "partial-model")
        self.assertEqual(widget.meta_labels["状态"].text(), "缺少分片")
        self.assertEqual(
            widget.meta_labels["状态"].toolTip(), "缺少 2 个分片"
        )
        self.assertEqual(widget.layers_table.rowCount(), 2)
        self.assertEqual(widget.layers_table.item(0, 0).text(), "配置")
        self.assertEqual(widget.layers_table.item(0, 3).text(), "未完成")
        self.assertEqual(
            widget.layers_table.item(0, 2).toolTip(),
            "未完成下载 · 声明大小 60 B",
        )
        self.assertEqual(widget.layers_table.item(1, 3).text(), "缺失")
        self.assertEqual(
            widget.layers_table.item(1, 2).toolTip(),
            "缺失分片 · 声明大小 50 B",
        )

        # Manifest warnings shown in detail panel.
        self._select_model(widget, "warned")
        self.assertEqual(widget.meta_labels["状态"].text(), "清单异常")
        self.assertEqual(
            widget.meta_labels["状态"].toolTip(), "模型清单包含 2 条提示"
        )
        self.assertEqual(widget.layers_table.rowCount(), 0)
        self.assertTrue(widget.layers_table.isHidden())
        self.assertFalse(widget.detail_warnings.isHidden())
        self.assertIn("无效的分片摘要", widget.detail_warnings.text())
        self.assertIn("模型清单包含无效分片", widget.detail_warnings.text())
        self.assertIn(
            "无效的分片摘要", widget.detail_warnings.toolTip()
        )

    def test_search_status_filters_and_empty_states(self) -> None:
        widget = self._widget()
        self.assertEqual(
            [key for _, key in MODEL_FILTER_OPTIONS],
            ["all", "complete", "missing", "mismatch", "warning"],
        )
        self.assertEqual(
            [key for _, key in BLOB_FILTER_OPTIONS],
            ["all", "referenced", "orphan", "partial", "missing"],
        )

        widget.search.setText("shared")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "shared")
        self.assertIn("当前显示 1 个", widget.list_note.text())
        widget.search.setText("not-a-model")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 0)
        self.assertEqual(widget.table_empty.text(), "没有匹配的 Ollama 模型")
        self.assertFalse(widget.table_empty.isHidden())
        self.assertEqual(widget.detail_title.text(), "选择一个模型")
        self.assertIn("当前显示 0 个", widget.list_note.text())
        widget.search.clear()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 5)

        widget.search.setText(f"sha256:{_digest('d')[:12]}")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "bad-size")
        widget._reset_model_filters()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 5)
        self.assertEqual(widget.search.text(), "")

        for key, expected in (
            ("complete", 2),
            ("missing", 1),
            ("mismatch", 1),
            ("warning", 1),
        ):
            widget.status_filter.setCurrentIndex(
                widget.status_filter.findData(key)
            )
            self.app.processEvents()
            self.assertEqual(widget.table.rowCount(), expected, key)

        widget.reset_btn.click()
        self.app.processEvents()
        self.assertEqual(widget.status_filter.currentData(), "all")
        self.assertEqual(widget.table.rowCount(), 5)
        self.assertIn("共 5 个模型", widget.list_note.text())

        # ---- blobs view filters
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertIn("共 5 个 Blob 文件", widget.blob_list_note.text())
        self.assertIn("被引用 4", widget.blob_list_note.text())
        self.assertIn("孤立 1", widget.blob_list_note.text())
        self.assertIn("未完成 2", widget.blob_list_note.text())
        self.assertIn("缺失 1", widget.blob_list_note.text())

        widget.blob_search.setText("partial-model")
        self.app.processEvents()
        self.assertEqual(widget.blob_table.rowCount(), 2)
        self.assertIn("当前显示 2 个", widget.blob_list_note.text())
        widget._reset_blob_filters()
        self.app.processEvents()
        self.assertEqual(widget.blob_table.rowCount(), 8)

        for key, expected in (
            ("referenced", 4),
            ("orphan", 1),
            ("partial", 2),
            ("missing", 1),
        ):
            widget.blob_filter.setCurrentIndex(
                widget.blob_filter.findData(key)
            )
            self.app.processEvents()
            self.assertEqual(widget.blob_table.rowCount(), expected, key)
        widget.blob_filter.setCurrentIndex(
            widget.blob_filter.findData("orphan")
        )
        self.app.processEvents()
        self.assertEqual(widget.blob_table.item(0, 1).text(), "孤立 Blob")
        widget.blob_reset_btn.click()
        self.app.processEvents()
        self.assertEqual(widget.blob_table.rowCount(), 8)

        widget.blob_search.setText("zzzz-no-match")
        self.app.processEvents()
        self.assertEqual(widget.blob_table.rowCount(), 0)
        self.assertEqual(
            widget.blob_empty.text(), "没有匹配的 Blob 分片"
        )
        self.assertFalse(widget.blob_empty.isHidden())
        self.assertEqual(widget.blob_detail_title.text(), "选择一个 Blob 分片")
        widget.blob_search.clear()
        self.app.processEvents()

        # Missing cache directory + empty existing directory states.
        missing = Path(self.tmp.name) / "absent"
        widget.apply_cache_snapshot(scan_ollama_cache(missing))
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 0)
        self.assertEqual(
            widget.table_empty.text(), "Ollama 模型缓存目录尚不存在"
        )
        self.assertFalse(widget.table_empty.isHidden())
        self.assertIn("尚不存在", widget.list_note.text())
        self.assertEqual(
            widget.blob_empty.text(), "Ollama 模型缓存目录尚不存在"
        )
        self.assertFalse(widget.dir_open_btn.isEnabled())
        self.assertTrue(widget.anomaly_frame.isHidden())

        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        widget.apply_cache_snapshot(scan_ollama_cache(empty))
        self.app.processEvents()
        self.assertEqual(
            widget.table_empty.text(), "尚未缓存任何 Ollama 模型"
        )
        self.assertEqual(
            widget.blob_empty.text(), "尚未发现任何 Blob 分片"
        )
        self.assertIn("共 0 个模型", widget.list_note.text())

    def test_blob_table_and_detail_states(self) -> None:
        widget = self._widget()
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()

        # Referenced blob shared by two models.
        self._select_blob(widget, f"sha256:{'a' * 12}")
        self.assertEqual(widget.blob_detail_title.text(), f"sha256:{_digest('a')}")
        self.assertEqual(
            widget.blob_detail_subtitle.text(),
            f"文件：sha256-{_digest('a')}",
        )
        self.assertIn("被引用", widget.blob_detail_badges.text())
        self.assertIn("2 个模型引用", widget.blob_detail_badges.text())
        self.assertEqual(widget.blob_meta_labels["状态"].text(), "被引用")
        self.assertEqual(widget.blob_meta_labels["大小"].text(), "10 B")
        self.assertEqual(widget.blob_meta_labels["引用模型数"].text(), "2")
        self.assertNotEqual(
            widget.blob_meta_labels["最近修改"].text(), "—"
        )
        refs = widget.blob_refs_label.text()
        self.assertIn("registry.ollama.ai/library/complete:latest", refs)
        self.assertIn("registry.ollama.ai/library/shared:7b", refs)
        self.assertEqual(widget.blob_refs_count.text(), "2")
        self.assertEqual(
            Path(widget.blob_path_box.text()),
            self.root / "blobs" / f"sha256-{_digest('a')}",
        )
        self.assertTrue(widget.blob_path_copy_btn.isEnabled())
        self.assertTrue(widget.blob_folder_btn.isEnabled())

        # Orphan blob.
        self._select_blob(widget, f"sha256:{'g' * 12}")
        self.assertEqual(widget.blob_meta_labels["状态"].text(), "孤立 Blob")
        self.assertEqual(widget.blob_meta_labels["引用模型数"].text(), "0")
        self.assertEqual(
            widget.blob_refs_label.text(), "未被任何模型引用"
        )
        self.assertIn("0 个模型引用", widget.blob_detail_badges.text())

        # Partial download (referenced by one model).
        self._select_blob(widget, f"sha256:{'f' * 12}")
        self.assertEqual(
            widget.blob_meta_labels["状态"].text(), "未完成下载"
        )
        self.assertEqual(widget.blob_meta_labels["大小"].text(), "7 B")
        self.assertIn(
            "registry.ollama.ai/library/partial-model:7b",
            widget.blob_refs_label.text(),
        )
        self.assertEqual(
            Path(widget.blob_path_box.text()),
            self.root / "blobs" / f"sha256-{_digest('f')}-partial",
        )

        # Virtual missing blob (no file on disk).
        self._select_blob(widget, f"sha256:{'e' * 12}")
        self.assertEqual(widget.blob_meta_labels["状态"].text(), "缺失")
        self.assertEqual(widget.blob_meta_labels["大小"].text(), "50 B")
        self.assertIn(
            "registry.ollama.ai/library/partial-model:7b",
            widget.blob_refs_label.text(),
        )
        self.assertEqual(widget.blob_meta_labels["最近修改"].text(), "—")
        self.assertFalse(
            (self.root / "blobs" / f"sha256-{_digest('e')}").exists()
        )

    def test_copy_buttons_and_context_menus(self) -> None:
        widget = self._widget()
        self._select_model(widget, "complete")
        model = next(m for m in widget._models if m.name == "complete")

        widget.dir_copy_btn.click()
        self.assertEqual(QApplication.clipboard().text(), str(self.root))
        widget.path_copy_btn.click()
        self.assertEqual(
            QApplication.clipboard().text(), str(model.manifest_path)
        )
        widget.copy_model_btn.click()
        self.assertEqual(
            QApplication.clipboard().text(), model.model_id
        )

        with mock.patch.object(
            ui_module.QDesktopServices, "openUrl"
        ) as open_url:
            widget.dir_open_btn.click()
            open_url.assert_called_once()
            self.assertEqual(
                Path(open_url.call_args.args[0].toLocalFile()), self.root
            )
            open_url.reset_mock()
            widget.folder_btn.click()
            open_url.assert_called_once()
            self.assertEqual(
                Path(open_url.call_args.args[0].toLocalFile()),
                model.manifest_path.parent,
            )

        # Context menu uses real QMenu actions; exec is short-circuited.
        created_menus: list[QMenu] = []

        class CapturingMenu(QMenu):
            def exec(self, *args, **kwargs):
                created_menus.append(self)
                return None

        with mock.patch.object(
            widget, "_confirm_delete_model"
        ) as confirm_delete, mock.patch.object(ui_module, "QMenu", CapturingMenu):
            widget._show_model_context_menu(QPoint(0, -1))
        self.assertEqual(len(created_menus), 1)
        model_actions = {
            action.text(): action
            for action in created_menus[-1].actions()
            if not action.isSeparator()
        }
        self.assertEqual(
            list(model_actions),
            [
                "复制模型 ID", "复制模型清单路径",
                "打开模型清单所在目录", "打开模型目录", "删除模型…",
            ],
        )
        self.assertTrue(model_actions["删除模型…"].isEnabled())
        model_actions["删除模型…"].trigger()
        confirm_delete.assert_called_once_with()
        model_actions["复制模型 ID"].trigger()
        self.assertEqual(QApplication.clipboard().text(), model.model_id)
        model_actions["复制模型清单路径"].trigger()
        self.assertEqual(
            QApplication.clipboard().text(), str(model.manifest_path)
        )
        with mock.patch.object(
            ui_module.QDesktopServices, "openUrl"
        ) as open_url:
            model_actions["打开模型清单所在目录"].trigger()
            self.assertEqual(
                Path(open_url.call_args.args[0].toLocalFile()),
                model.manifest_path.parent,
            )
            open_url.reset_mock()
            model_actions["打开模型目录"].trigger()
            self.assertEqual(
                Path(open_url.call_args.args[0].toLocalFile()), self.root
            )

        # Blob context menu, copy digest/path and open folder.
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self._select_blob(widget, f"sha256:{'a' * 12}")
        blob = next(b for b in widget._blobs if b.digest == f"sha256:{_digest('a')}")
        created_menus.clear()
        with mock.patch.object(ui_module, "QMenu", CapturingMenu):
            widget._show_blob_context_menu(QPoint(0, -1))
        self.assertEqual(len(created_menus), 1)
        blob_actions = {
            action.text(): action
            for action in created_menus[-1].actions()
            if not action.isSeparator()
        }
        self.assertEqual(
            list(blob_actions),
            ["复制分片摘要", "复制分片路径", "打开分片所在目录"],
        )
        blob_actions["复制分片摘要"].trigger()
        self.assertEqual(QApplication.clipboard().text(), blob.digest)
        blob_actions["复制分片路径"].trigger()
        self.assertEqual(QApplication.clipboard().text(), str(blob.path))
        with mock.patch.object(
            ui_module.QDesktopServices, "openUrl"
        ) as open_url:
            blob_actions["打开分片所在目录"].trigger()
            self.assertEqual(
                Path(open_url.call_args.args[0].toLocalFile()),
                blob.path.parent,
            )

        # No selection -> context menus are no-ops.
        widget.table.clearSelection()
        widget.blob_table.clearSelection()
        widget._selected_model_id = None
        widget._selected_blob_name = None
        widget.table.setCurrentCell(-1, -1)
        widget.blob_table.setCurrentCell(-1, -1)
        created_menus.clear()
        with mock.patch.object(ui_module, "QMenu", CapturingMenu):
            widget._show_model_context_menu(QPoint(0, -1))
            widget._show_blob_context_menu(QPoint(0, -1))
        self.assertEqual(created_menus, [])

    def test_delete_model_confirmation_success_refresh_and_shared_blobs(self) -> None:
        widget = self._widget()
        self._select_model(widget, "complete")
        manifest = (
            self.root / "manifests" / "registry.ollama.ai" / "library"
            / "complete" / "latest"
        )
        exclusive_c = self.root / "blobs" / f"sha256-{_digest('c')}"
        shared_a = self.root / "blobs" / f"sha256-{_digest('a')}"
        shared_b = self.root / "blobs" / f"sha256-{_digest('b')}"
        self.assertTrue(widget.delete_model_btn.isEnabled())
        self.assertTrue(manifest.exists())

        # Cancelling the confirmation (default No) must not touch any file.
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ) as question:
            widget._confirm_delete_model()
            self.app.processEvents()
        self.assertEqual(question.call_count, 1)
        self.assertEqual(question.call_args.args[0], widget)
        self.assertEqual(question.call_args.args[1], "删除 Ollama 模型")
        confirm_text = question.call_args.args[2]
        self.assertIn("registry.ollama.ai/library/complete:latest", confirm_text)
        self.assertIn("共享 Blob 会保留", confirm_text)
        self.assertEqual(
            question.call_args.args[3],
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        self.assertEqual(
            question.call_args.args[4], QMessageBox.StandardButton.No
        )
        self.assertTrue(manifest.exists())
        self.assertFalse(widget._deleting)
        self.assertTrue(widget.action_note.isHidden())

        # Confirmed deletion runs on a worker, reports status and rescans.
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._confirm_delete_model()
        self.assertTrue(widget._deleting)
        self.assertFalse(widget.delete_model_btn.isEnabled())
        self.assertFalse(widget.refresh_btn.isEnabled())
        self.assertFalse(widget.blob_refresh_btn.isEnabled())
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertFalse(manifest.exists())
        self.assertFalse(exclusive_c.exists())
        self.assertTrue(shared_a.exists())
        self.assertTrue(shared_b.exists())
        self.assertEqual(widget.table.rowCount(), 4)
        names = [
            widget.table.item(row, 0).text()
            for row in range(widget.table.rowCount())
        ]
        self.assertNotIn("complete", names)
        self.assertIn("shared", names)
        self.assertFalse(widget.action_note.isHidden())
        self.assertTrue(
            widget.action_note.text().startswith(
                "已删除模型 registry.ollama.ai/library/complete:latest，"
                "移除 1 个 Blob，释放 "
            )
        )
        self.assertEqual(widget._delete_tasks, {})
        self.assertTrue(widget.delete_model_btn.isEnabled())

        # Dynamic success text and the confirmation dialog follow language switches.
        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertTrue(
            widget.action_note.text().startswith(
                "Deleted model registry.ollama.ai/library/complete:latest, "
                "removed 1 blob(s), freed "
            )
        )
        self.assertEqual(self._collect_cjk(widget), {})
        self._select_model(widget, "bad-size")
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ) as question:
            widget._confirm_delete_model()
            self.app.processEvents()
        self.assertEqual(question.call_args.args[1], "Delete Ollama model")
        en_confirm = question.call_args.args[2]
        self.assertIn("Delete this local Ollama model?", en_confirm)
        self.assertIn(
            "Shared blobs still referenced by other models will be kept.",
            en_confirm,
        )
        self.assertIsNone(
            re.search(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", en_confirm)
        )
        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertTrue(widget.action_note.text().startswith("已删除模型"))

        # Incomplete downloads are counted separately in the success note.
        self._select_model(widget, "partial-model")
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._confirm_delete_model()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertIn(
            "移除 0 个 Blob 和 1 个未完成下载", widget.action_note.text()
        )
        names = [
            widget.table.item(row, 0).text()
            for row in range(widget.table.rowCount())
        ]
        self.assertNotIn("partial-model", names)

    def test_delete_model_failure_note_and_busy_state(self) -> None:
        widget = self._widget()
        self._select_model(widget, "complete")
        manifest = (
            self.root / "manifests" / "registry.ollama.ai" / "library"
            / "complete" / "latest"
        )
        with mock.patch.object(
            ui_module,
            "delete_ollama_model",
            side_effect=PermissionError("denied"),
        ), mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._confirm_delete_model()
            self.assertTrue(widget._deleting)
            self.assertTrue(
                self._wait(
                    lambda: not widget._deleting and not widget._scan_in_flight
                )
            )
        self.app.processEvents()
        self.assertEqual(
            widget.action_note.text(),
            "删除失败：权限不足，无法删除 Ollama 缓存：denied",
        )
        self.assertFalse(widget.action_note.isHidden())
        self.assertTrue(widget.delete_model_btn.isEnabled())
        self.assertTrue(widget.refresh_btn.isEnabled())
        self.assertTrue(manifest.exists())

        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(
            widget.action_note.text(),
            "Delete failed: Permission denied; cannot delete Ollama cache: denied",
        )
        self.assertEqual(self._collect_cjk(widget), {})

        # A missing model error also translates dynamically.
        widget._deleting = True
        widget._delete_request_id += 1
        request_id = widget._delete_request_id
        widget._on_delete_done(
            request_id, ui_module._TaskError("未找到 Ollama 模型：ghost:latest")
        )
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.assertEqual(
            widget.action_note.text(),
            "Delete failed: Ollama model not found: ghost:latest",
        )

        # Unknown payloads produce an error note in the active language.
        widget._deleting = True
        widget._delete_request_id += 1
        request_id = widget._delete_request_id
        widget._on_delete_done(request_id, object())
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.assertEqual(
            widget.action_note.text(),
            "Delete complete, but an unknown result was returned",
        )
        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.action_note.text(), "删除完成，但返回了未知结果")

        # Delete controls are disabled while deleting or scanning.
        self._select_model(widget, "complete")
        widget._deleting = True
        widget._update_delete_buttons()
        self.assertFalse(widget.delete_model_btn.isEnabled())
        self.assertFalse(widget.refresh_btn.isEnabled())
        widget._deleting = False
        widget._scan_in_flight = True
        widget._update_delete_buttons()
        self.assertFalse(widget.delete_model_btn.isEnabled())
        self.assertFalse(widget.refresh_btn.isEnabled())
        widget._scan_in_flight = False
        widget._update_delete_buttons()
        self.assertTrue(widget.delete_model_btn.isEnabled())

        # Context menu delete action follows the busy state.
        created_menus: list[QMenu] = []

        class CapturingMenu(QMenu):
            def exec(self, *args, **kwargs):
                created_menus.append(self)
                return None

        self._select_model(widget, "complete")
        widget._deleting = True
        with mock.patch.object(ui_module, "QMenu", CapturingMenu):
            widget._show_model_context_menu(QPoint(0, -1))
        delete_action = next(
            action for action in created_menus[-1].actions()
            if action.text() == "删除模型…"
        )
        self.assertFalse(delete_action.isEnabled())
        widget._deleting = False

    def test_language_switch_and_dynamic_warnings(self) -> None:
        widget = self._widget()
        widget.apply_cache_snapshot(self.snapshot)
        self.app.processEvents()
        self.assertEqual(widget.sub_tabs.tabText(0), "模型缓存")
        self.assertEqual(widget.card_models.title.text(), "模型")
        self.assertEqual(
            widget.card_models.caption.text(), "本地已缓存模型"
        )
        self.assertEqual(widget.table.horizontalHeaderItem(1).text(), "标签")
        self.assertIn("提示：", widget.scan_note.text())
        self.assertIn("发现异常分片：", widget.anomaly_label.text())

        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.sub_tabs.tabText(0), "Model cache")
        self.assertEqual(widget.sub_tabs.tabText(1), "Blobs & Issues")
        self.assertEqual(widget.card_models.title.text(), "Model")
        self.assertEqual(
            widget.card_models.caption.text(), "Locally cached models"
        )
        self.assertEqual(
            widget.card_size.caption.text(),
            "Ollama model cache disk usage",
        )
        self.assertEqual(widget.table.horizontalHeaderItem(1).text(), "Tag")
        self.assertEqual(widget.table.horizontalHeaderItem(5).text(), "Status")
        self.assertIn("Note: ", widget.scan_note.text())
        self.assertIn("Unable to parse model manifest", widget.scan_note.text())
        self.assertIn("Skipping invalid model manifest path", widget.scan_note.text())
        self.assertNotIn("；", widget.scan_note.text())
        self.assertIn("; ", widget.scan_note.text())
        self.assertEqual(
            widget.anomaly_label.text(),
            "Problem blobs found: Orphaned 1 (5 B) · "
            "Incomplete 2 (10 B) · Missing 1",
        )
        self.assertIn("models", widget.list_note.text())
        self.assertIn("blobs", widget.list_note.text())

        self._select_model(widget, "complete")
        self.assertEqual(widget.detail_subtitle.text().split(" · ")[0],
                         "Source: registry.ollama.ai/library")
        self.assertIn("Complete", widget.detail_badges.text())
        self.assertIn("3 layers", widget.detail_badges.text())
        self.assertEqual(widget.meta_labels["状态"].text(), "Complete")
        self.assertEqual(widget.meta_labels["分片"].text(), "3 / 3")
        self.assertEqual(widget.layers_table.item(0, 0).text(), "Config")
        self.assertEqual(widget.layers_table.item(1, 0).text(), "Model weights")
        self.assertEqual(widget.layers_table.item(2, 0).text(), "Template")
        self.assertEqual(widget.layers_table.item(0, 3).text(), "Normal")

        self._select_model(widget, "bad-size")
        self.assertEqual(widget.meta_labels["状态"].text(), "Size mismatch")
        self.assertEqual(
            widget.layers_table.item(0, 2).toolTip(),
            "Actual size 31 B · Declared size 40 B",
        )
        self._select_model(widget, "partial-model")
        self.assertEqual(
            widget.meta_labels["状态"].text(), "Missing layers"
        )
        self.assertEqual(
            widget.layers_table.item(0, 3).text(), "Incomplete"
        )
        self.assertEqual(
            widget.layers_table.item(1, 2).toolTip(),
            "Missing layer · Declared size 50 B",
        )
        self._select_model(widget, "warned")
        self.assertEqual(widget.meta_labels["状态"].text(), "Manifest warning")
        self.assertEqual(
            widget.meta_labels["状态"].toolTip(),
            "Manifest contains 2 warning(s)",
        )
        self.assertIn(
            "Invalid layer digest", widget.detail_warnings.text()
        )
        self.assertIn("; ", widget.detail_warnings.text())
        self.assertNotIn("；", widget.detail_warnings.text())

        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.blob_table.horizontalHeaderItem(0).text(),
                         "Digest")
        self.assertEqual(
            widget.blob_table.horizontalHeaderItem(2).text(),
            "Referencing models",
        )
        self.assertIn("blob files", widget.blob_list_note.text())
        self.assertIn("Orphaned", widget.blob_list_note.text())
        missing_blob_row = self._row_for(
            widget.blob_table, 1, "Missing"
        )
        widget.blob_table.selectRow(missing_blob_row)
        self.app.processEvents()
        self.assertEqual(
            widget.blob_detail_title.text(), f"sha256:{_digest('e')}"
        )
        self.assertTrue(
            widget.blob_detail_subtitle.text().startswith("File: sha256-")
        )
        self.assertEqual(
            widget.blob_meta_labels["状态"].text(), "Missing"
        )
        self.assertIn(
            "registry.ollama.ai/library/partial-model:7b",
            widget.blob_refs_label.text(),
        )

        # Every model/blob row + detail must be free of leftover Chinese.
        widget.sub_tabs.setCurrentIndex(0)
        self.app.processEvents()
        leftovers: dict[str, set[str]] = {}
        for row in range(widget.table.rowCount()):
            widget.table.selectRow(row)
            self.app.processEvents()
            for text, sources in self._collect_cjk(widget).items():
                leftovers.setdefault(text, set()).update(sources)
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        for row in range(widget.blob_table.rowCount()):
            widget.blob_table.selectRow(row)
            self.app.processEvents()
            for text, sources in self._collect_cjk(widget).items():
                leftovers.setdefault(text, set()).update(sources)
        self.assertEqual(leftovers, {})

        # Context menu labels are translated live as well.
        widget.sub_tabs.setCurrentIndex(0)
        self.app.processEvents()
        self._select_model(widget, "complete")
        created_menus: list[QMenu] = []

        class CapturingMenu(QMenu):
            def exec(self, *args, **kwargs):
                created_menus.append(self)
                return None

        with mock.patch.object(ui_module, "QMenu", CapturingMenu):
            widget._show_model_context_menu(QPoint(0, -1))
        self.assertEqual(
            [
                action.text() for action in created_menus[-1].actions()
                if not action.isSeparator()
            ],
            [
                "Copy model ID", "Copy model manifest path",
                "Open manifest folder", "Open model directory",
                "Delete model…",
            ],
        )
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self._select_blob(widget, f"sha256:{'a' * 12}")
        with mock.patch.object(ui_module, "QMenu", CapturingMenu):
            widget._show_blob_context_menu(QPoint(0, -1))
        self.assertEqual(
            [action.text() for action in created_menus[-1].actions()],
            ["Copy digest", "Copy blob path", "Open blob folder"],
        )

        # Error messages re-render in the active language.
        widget._last_error_message = "boom"
        widget._show_scan_error("boom")
        self.assertIn("Scan failed: boom", widget.scan_note.text())
        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.sub_tabs.tabText(0), "模型缓存")
        self.assertEqual(widget.card_models.title.text(), "模型")
        self.assertIn("扫描失败：boom", widget.scan_note.text())
        self._select_model(widget, "complete")
        self.assertEqual(widget.layers_table.item(1, 0).text(), "模型权重")
        self.assertEqual(widget.meta_labels["状态"].text(), "完整")
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertIn("共 5 个 Blob 文件", widget.blob_list_note.text())

    def test_scan_error_states_and_error_display(self) -> None:
        widget = self._widget(snapshot=self.snapshot)
        widget._scan_in_flight = True
        widget._on_scan_done(widget._request_id, object())
        self.app.processEvents()
        self.assertFalse(widget._scan_in_flight)
        self.assertTrue(widget.refresh_btn.isEnabled())
        self.assertTrue(widget.blob_refresh_btn.isEnabled())
        self.assertEqual(widget.refresh_btn.text(), "刷新")
        self.assertIn("返回了未知数据", widget.scan_note.text())

        widget._scan_in_flight = True
        widget._on_scan_done(widget._request_id, ui_module._TaskError("boom"))
        self.app.processEvents()
        self.assertEqual(widget.scan_note.text(), "扫描失败：boom")

        # Error without any snapshot shows the error empty states.
        empty_widget = OllamaCacheMonitorWidget(
            cache_dir=self.root, autostart=False
        )
        self.addCleanup(empty_widget.close)
        empty_widget._show_scan_error("boom")
        self.app.processEvents()
        self.assertEqual(empty_widget.scan_note.text(), "扫描失败：boom")
        self.assertEqual(
            empty_widget.table_empty.text(), "无法读取 Ollama 模型缓存"
        )
        self.assertFalse(empty_widget.table_empty.isHidden())
        self.assertEqual(
            empty_widget.blob_empty.text(), "无法读取 Ollama Blob 分片"
        )
        self.assertFalse(empty_widget.blob_empty.isHidden())
        self.assertEqual(
            empty_widget.list_note.text(), "尚未读取到 Ollama 缓存信息"
        )
        self.assertEqual(
            empty_widget.blob_list_note.text(),
            "尚未读取到 Ollama Blob 分片信息",
        )
        self.assertEqual(empty_widget.card_issues.value.text(), "—")
        self.assertEqual(empty_widget.card_models.value.text(), "—")

    def test_initial_scan_only_runs_while_visible(self) -> None:
        widget = self._widget(autostart=True, snapshot=None)
        self.assertIsNone(widget._snapshot)
        self.assertFalse(widget._show_refresh_timer.isActive())
        widget._maybe_initial_refresh()
        self.assertIsNone(widget._snapshot)
        self.assertFalse(widget._scan_in_flight)
        widget.show()
        self.app.processEvents()
        self.assertTrue(widget._show_refresh_timer.isActive())
        self.assertTrue(
            self._wait(lambda: widget._snapshot is not None, timeout=6.0)
        )
        self.assertTrue(widget._scan_in_flight is False)
        self.assertEqual(widget.table.rowCount(), 5)
        self.assertEqual(widget.card_models.value.text(), "5")
        self.assertFalse(widget._show_refresh_timer.isActive())

        widget.hide()
        self.app.processEvents()
        self.assertFalse(widget._show_refresh_timer.isActive())
        widget.show()
        self.app.processEvents()
        self.assertFalse(widget._show_refresh_timer.isActive())
        widget.shutdown()

        # autostart=False never arms the initial scan timer.
        passive = self._widget(autostart=False, snapshot=None)
        passive.show()
        self.app.processEvents()
        self.assertFalse(passive._show_refresh_timer.isActive())
        passive._maybe_initial_refresh()
        self.assertFalse(passive._scan_in_flight)
        self.assertIsNone(passive._snapshot)

    def test_sub_tab_splitters_and_table_headers(self) -> None:
        widget = self._widget()
        widget.resize(1160, 780)
        widget.show()
        self.app.processEvents()
        self.assertEqual(widget.sub_tabs.count(), 2)
        for index in range(widget.sub_tabs.count()):
            widget.sub_tabs.setCurrentIndex(index)
            self.app.processEvents()
            splitter = widget.sub_tabs.currentWidget().findChild(QSplitter)
            self.assertIsNotNone(splitter)
            assert splitter is not None
            self.assertEqual(splitter.handleWidth(), SPLITTER_HANDLE_WIDTH)
            self.assertGreaterEqual(splitter.handleWidth(), 8)
            self.assertFalse(splitter.childrenCollapsible())
            handle = splitter.handle(1)
            self.assertIsNotNone(handle)
            self.assertEqual(
                handle.cursor().shape(), Qt.CursorShape.SplitHCursor
            )
            initial = splitter.sizes()
            self.assertEqual(len(initial), 2)
            self.assertTrue(all(size > 0 for size in initial))
            center = handle.rect().center()
            QTest.mousePress(
                handle, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, center,
            )
            QTest.mouseMove(handle, QPoint(center.x() + 100, center.y()))
            QTest.mouseRelease(
                handle, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(center.x() + 100, center.y()),
            )
            self.app.processEvents()
            moved = splitter.sizes()
            self.assertGreater(moved[0], initial[0])
            self.assertLess(moved[1], initial[1])
            self.assertTrue(all(size > 0 for size in moved))

        widget.sub_tabs.setCurrentIndex(0)
        self.app.processEvents()
        for table, columns in (
            (widget.table, 7),
            (widget.layers_table, 4),
            (widget.blob_table, 5),
        ):
            header = table.horizontalHeader()
            self.assertEqual(table.columnCount(), columns)
            self.assertEqual(header.count(), columns)
            for column in range(columns):
                self.assertEqual(
                    header.sectionResizeMode(column),
                    QHeaderView.ResizeMode.Interactive,
                )
            self.assertEqual(header.stretchLastSection(), False)

        # Divider after the model name column is draggable.
        header = widget.table.horizontalHeader()
        before = [header.sectionSize(c) for c in range(header.count())]
        x = header.sectionViewportPosition(1)
        y = header.height() // 2
        vp = header.viewport()
        QTest.mousePress(
            vp, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, QPoint(x, y),
        )
        QTest.mouseMove(vp, QPoint(x + 30, y))
        QTest.mouseRelease(
            vp, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, QPoint(x + 30, y),
        )
        self.app.processEvents()
        after = [header.sectionSize(c) for c in range(header.count())]
        self.assertGreater(after[0], before[0])
        self.assertLess(after[1], before[1])
        self.assertEqual(sum(after), sum(before))

    def test_theme_switch_preserves_data_and_updates_styles(self) -> None:
        self.addCleanup(theme.set_theme, self.app, "light")
        widget = self._widget()
        widget.show()
        self.app.processEvents()
        light_style = widget.path_box.styleSheet()
        self._select_model(widget, "complete")
        theme.set_theme(self.app, "dark")
        widget.apply_app_theme()
        self.app.processEvents()
        self.assertNotEqual(widget.path_box.styleSheet(), light_style)
        self.assertEqual(widget.table.rowCount(), 5)
        self.assertEqual(widget.meta_labels["状态"].text(), "完整")
        self.assertIn("3 个分片", widget.detail_badges.text())
        theme.set_theme(self.app, "light")
        widget.apply_app_theme()
        self.app.processEvents()
        self.assertEqual(widget.path_box.styleSheet(), light_style)


if __name__ == "__main__":
    unittest.main()
