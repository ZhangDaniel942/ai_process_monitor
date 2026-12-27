"""Offscreen smoke tests for the HuggingFace cache monitor UI."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox, QSplitter

from ai_monitor.hf_cache_monitor import (
    DeleteOutcome, DownloadCancelled, DownloadProgress, DownloadResult,
    OnlineRepo, format_bytes, scan_hf_cache,
)
import ai_monitor.i18n as i18n
import ai_monitor.hf_cache_ui as ui_module
from ai_monitor.hf_cache_ui import HFCacheMonitorWidget
from ai_monitor.theme import apply_theme
from ai_monitor.widgets import SPLITTER_HANDLE_WIDTH


def _write_repo(
    cache_dir: Path,
    repo_type: str,
    repo_id: str,
    revisions: list[tuple[str, dict[str, bytes], str]],
    *,
    incomplete: dict[str, bytes] | None = None,
) -> Path:
    prefix = "models" if repo_type == "model" else "datasets"
    repo_path = cache_dir / f"{prefix}--{repo_id.replace('/', '--')}"
    blobs = repo_path / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    (repo_path / "refs").mkdir(exist_ok=True)
    counter = 0
    for commit, files, ref in revisions:
        snapshot = repo_path / "snapshots" / commit
        snapshot.mkdir(parents=True, exist_ok=True)
        if ref:
            (repo_path / "refs" / ref).write_text(commit, encoding="utf-8")
        for relative, content in files.items():
            counter += 1
            blob_name = f"{counter:040x}"
            blob_path = blobs / blob_name
            blob_path.write_bytes(content)
            mtime = 1_700_000_000 + (1000 if ref == "main" else 0) + counter
            os.utime(blob_path, (mtime, mtime))
            target = snapshot / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.path.relpath(blob_path, target.parent), target)
    for name, content in (incomplete or {}).items():
        (blobs / f"{name}.incomplete").write_bytes(content)
    return repo_path


def _write_dataset_entry(
    datasets_dir: Path,
    builder: str,
    config_dir: str,
    version: str,
    fingerprint: str,
    *,
    files: dict[str, bytes],
    metadata: dict,
    mtime: float = 1_700_000_000,
) -> Path:
    entry = datasets_dir / builder / config_dir / version / fingerprint
    entry.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        target = entry / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (entry / "dataset_info.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    for path in sorted(entry.rglob("*"), reverse=True):
        os.utime(path, (mtime, mtime))
    os.utime(entry, (mtime, mtime))
    return entry


class HFCacheMonitorUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "hub"
        self.cache.mkdir()
        self.settings = QSettings(
            str(Path(self.tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.model_path = _write_repo(
            self.cache,
            "model",
            "org/demo-model",
            [
                (
                    "a" * 40,
                    {"weights.bin": b"x" * 2048, "config.json": b'{"a":1}'},
                    "main",
                ),
                ("b" * 40, {"config.json": b'{"a":2}'}, "old"),
            ],
            incomplete={"partial": b"y" * 512},
        )
        self.dataset_path = _write_repo(
            self.cache,
            "dataset",
            "org/demo-dataset",
            [("c" * 40, {"train.csv": b"id\n1\n"}, "main")],
        )
        self.datasets = Path(self.tmp.name) / "datasets"
        self.dataset_small = _write_dataset_entry(
            self.datasets,
            "json",
            "default-8d9335",
            "0.0.0",
            "a" * 40,
            files={
                "data.arrow": b"x" * 512,
                "nested/extra.bin": b"y" * 8,
            },
            metadata={
                "builder_name": "json",
                "dataset_name": "org/demo-json",
                "config_name": "default",
                "version": {"version_str": "0.0.0"},
                "splits": {
                    "train": {"num_examples": 100, "num_bytes": 512},
                },
            },
            mtime=1_700_000_100,
        )
        self.dataset_large = _write_dataset_entry(
            self.datasets,
            "parquet",
            "default-abc123",
            "1.0.0",
            "b" * 40,
            files={"data.arrow": b"z" * 4096},
            metadata={
                "builder_name": "parquet",
                "dataset_name": "org/demo-parquet",
                "config_name": "default",
                "version": {"version_str": "1.0.0"},
                "splits": {
                    "train": {"num_examples": 1000, "num_bytes": 4096},
                    "test": {"num_examples": 50},
                },
            },
            mtime=1_700_000_200,
        )
        self.snapshot = scan_hf_cache(self.cache)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _widget(self) -> HFCacheMonitorWidget:
        widget = HFCacheMonitorWidget(
            settings=self.settings, cache_dir=self.cache, autostart=False
        )
        widget.apply_cache_snapshot(self.snapshot)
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

    def _row_for(self, table, column: int, text: str) -> int:
        for row in range(table.rowCount()):
            cell = table.item(row, column)
            if cell is not None and cell.text() == text:
                return row
        self.fail(f"row with {text!r} not found in column {column}")

    def _select_cache_repo(self, widget: HFCacheMonitorWidget, repo_id: str) -> None:
        row = self._row_for(widget.table, 0, repo_id)
        widget.table.selectRow(row)
        self.app.processEvents()

    def test_local_cards_filter_search_and_detail(self) -> None:
        widget = self._widget()
        self.assertEqual(widget.table.columnCount(), 6)
        self.assertEqual(widget.table.rowCount(), 2)
        self.assertEqual(widget.card_repos.value.text(), "2")
        self.assertEqual(widget.card_models.value.text(), "1")
        self.assertEqual(widget.card_datasets.value.text(), "1")
        self.assertIn(widget.card_size.unit.text(), ("B", "KB", "MB", "GB"))
        self.assertFalse(widget.incomplete_frame.isHidden())
        self.assertIn("1", widget.incomplete_label.text())
        self.assertTrue(widget.clean_incomplete_btn.isEnabled())

        widget.kind_filter.setCurrentIndex(
            widget.kind_filter.findData("dataset")
        )
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "org/demo-dataset")
        widget._reset_cache_filters()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 2)

        widget.search.setText("weights.bin")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "org/demo-model")
        widget.search.setText("no-such-repo")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 0)
        self.assertIn("没有匹配", widget.table_empty.text())
        widget.search.clear()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 2)

        local_model_row = self._row_for(widget.table, 0, "org/demo-model")
        self.assertRegex(
            widget.table.item(local_model_row, 5).text(),
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
        )
        self._select_cache_repo(widget, "org/demo-model")
        self.assertEqual(widget.detail_title.text(), "org/demo-model")
        self.assertEqual(widget.meta_labels["类型"].text(), "模型")
        self.assertEqual(widget.revision_combo.count(), 2)
        self.assertTrue(widget.path_box.text().endswith("models--org--demo-model"))
        self.assertEqual(widget.files_table.rowCount(), 2)
        self.assertIn("weights.bin", widget.revision_info.text() + widget.files_table.item(0, 0).text())
        weights_row = self._row_for(widget.files_table, 0, "weights.bin")
        widget.files_table.selectRow(weights_row)
        self.app.processEvents()
        self.assertTrue(widget.delete_file_btn.isEnabled())

        widget.revision_combo.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.files_table.rowCount(), 1)
        self.assertEqual(widget.files_table.item(0, 0).text(), "config.json")
        self.assertFalse(widget.delete_file_btn.isEnabled())
        widget.close()

    def test_initial_scan_timer_only_armed_when_visible(self) -> None:
        widget = HFCacheMonitorWidget(
            settings=self.settings, cache_dir=self.cache, autostart=True
        )
        self.assertFalse(widget._show_refresh_timer.isActive())
        widget.hide()
        widget._maybe_initial_refresh()
        self.assertIsNone(widget._snapshot)
        widget.show()
        self.app.processEvents()
        self.assertTrue(widget._show_refresh_timer.isActive())
        widget.hide()
        self.app.processEvents()
        self.assertFalse(widget._show_refresh_timer.isActive())
        widget.close()

    def test_sub_tab_splitters_are_easy_to_drag(self) -> None:
        widget = self._widget()
        widget.resize(1120, 760)
        widget.show()
        self.app.processEvents()
        for index in range(widget.sub_tabs.count()):
            widget.sub_tabs.setCurrentIndex(index)
            self.app.processEvents()
            splitter = widget.sub_tabs.currentWidget().findChild(QSplitter)
            self.assertIsNotNone(splitter)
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
            QTest.mouseMove(handle, QPoint(center.x() + 120, center.y()))
            QTest.mouseRelease(
                handle, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(center.x() + 120, center.y()),
            )
            self.app.processEvents()
            moved_right = splitter.sizes()
            self.assertGreater(moved_right[0], initial[0])
            self.assertLess(moved_right[1], initial[1])
            self.assertTrue(all(size > 0 for size in moved_right))

            center = handle.rect().center()
            QTest.mousePress(
                handle, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, center,
            )
            QTest.mouseMove(handle, QPoint(center.x() - 180, center.y()))
            QTest.mouseRelease(
                handle, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(center.x() - 180, center.y()),
            )
            self.app.processEvents()
            moved_left = splitter.sizes()
            self.assertLess(moved_left[0], moved_right[0])
            self.assertGreater(moved_left[1], moved_right[1])
            self.assertTrue(all(size > 0 for size in moved_left))
        widget.close()

    def _drag_header_divider(self, table, left_column: int, dx: int):
        header = table.horizontalHeader()
        before = [header.sectionSize(c) for c in range(header.count())]
        boundary_index = left_column + 1
        x = header.sectionViewportPosition(boundary_index)
        y = header.height() // 2
        vp = header.viewport()
        QTest.mousePress(
            vp, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, QPoint(x, y),
        )
        QTest.mouseMove(vp, QPoint(x + dx, y))
        QTest.mouseRelease(
            vp, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, QPoint(x + dx, y),
        )
        self.app.processEvents()
        after = [header.sectionSize(c) for c in range(header.count())]
        new_x = header.sectionViewportPosition(boundary_index)
        return before, after, x, new_x

    def test_table_column_dividers_drag_and_viewport_resizes(self) -> None:
        widget = self._widget()
        widget.resize(1200, 760)
        widget.show()
        self.app.processEvents()

        tables = (
            (widget.table, 6, 0),
            (widget.dataset_table, 6, 1),
            (widget.online_table, 7, 2),
        )
        for table, column_count, tab_index in tables:
            widget.sub_tabs.setCurrentIndex(tab_index)
            self.app.processEvents()
            header = table.horizontalHeader()
            self.assertEqual(header.count(), column_count)
            for column in range(header.count()):
                self.assertEqual(
                    header.sectionResizeMode(column),
                    QHeaderView.ResizeMode.Interactive,
                )
            self.assertEqual(header.stretchLastSection(), False)
            # Divider right after "仓库" (column 0) must be draggable.
            before, after, old_x, new_x = self._drag_header_divider(
                table, 0, 20
            )
            self.assertAlmostEqual(new_x, old_x + 20, delta=1)
            self.assertEqual(after[0], before[0] + 20)
            self.assertEqual(after[1], before[1] - 20)
            self.assertEqual(sum(after), sum(before))
            # Divider right after "类型" (column 1) moves too instead of
            # being cancelled out by a neighbouring stretch column.
            before, after, old_x, new_x = self._drag_header_divider(
                table, 1, 20
            )
            self.assertAlmostEqual(new_x, old_x + 20, delta=1)
            self.assertEqual(after[1], before[1] + 20)
            self.assertEqual(after[2], before[2] - 20)
            self.assertEqual(sum(after), sum(before))

            viewport_before = header.viewport().width()
            flex_before = header.sectionSize(0)
            widget.resize(1400, 760)
            self.app.processEvents()
            viewport_after = header.viewport().width()
            self.assertGreater(viewport_after, viewport_before)
            self.assertEqual(header.sectionSize(0), flex_before + viewport_after - viewport_before)
            self.assertEqual(
                sum(header.sectionSize(c) for c in range(header.count())),
                viewport_after,
            )
            self.assertEqual(table.horizontalScrollBar().maximum(), 0)
            widget.resize(1200, 760)
            self.app.processEvents()

        # Detail file table divider is draggable too (no Fixed column).
        widget.sub_tabs.setCurrentIndex(0)
        self.app.processEvents()
        self._select_cache_repo(widget, "org/demo-model")
        self.app.processEvents()
        files_header = widget.files_table.horizontalHeader()
        self.assertEqual(files_header.count(), 2)
        self.assertEqual(
            files_header.sectionResizeMode(1), QHeaderView.ResizeMode.Interactive
        )
        before, after, old_x, new_x = self._drag_header_divider(
            widget.files_table, 0, -20
        )
        self.assertAlmostEqual(new_x, old_x - 20, delta=1)
        self.assertEqual(after[1], before[1] + 20)
        self.assertEqual(sum(after), sum(before))
        widget.close()

    def test_delete_file_repo_and_incomplete(self) -> None:
        widget = self._widget()
        incomplete_path = Path(self.snapshot.incomplete_files[0].path)
        self.assertTrue(incomplete_path.exists())

        # Cancelled confirmation must not touch cache data.
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ):
            self._select_cache_repo(widget, "org/demo-dataset")
            widget._confirm_delete_repo()
        self.assertTrue(self.dataset_path.exists())

        self._select_cache_repo(widget, "org/demo-model")
        weights_row = self._row_for(widget.files_table, 0, "weights.bin")
        widget.files_table.selectRow(weights_row)
        self.app.processEvents()
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._confirm_delete_file()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        names = [
            widget.files_table.item(row, 0).text()
            for row in range(widget.files_table.rowCount())
        ]
        self.assertNotIn("weights.bin", names)
        self.assertIn("config.json", names)
        self.assertIn("已删除文件", widget.action_note.text())

        self._select_cache_repo(widget, "org/demo-dataset")
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._confirm_delete_repo()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertFalse(self.dataset_path.exists())
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "org/demo-model")
        self.assertIn("已删除", widget.action_note.text())

        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._confirm_clean_incomplete()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertFalse(incomplete_path.exists())
        self.assertTrue(widget.incomplete_frame.isHidden())
        self.assertIn("已清理", widget.action_note.text())
        widget.close()

    def test_datasets_cache_tab_list_search_and_detail(self) -> None:
        widget = self._widget()
        self.assertEqual(widget.sub_tabs.count(), 3)
        self.assertEqual(widget.sub_tabs.tabText(0), "本地缓存")
        self.assertEqual(widget.sub_tabs.tabText(1), "datasets 缓存")
        self.assertEqual(widget.sub_tabs.tabText(2), "在线搜索与下载")
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.columnCount(), 6)
        self.assertEqual(widget.dataset_table.rowCount(), 2)
        self.assertEqual(
            [
                widget.dataset_table.horizontalHeaderItem(column).text()
                for column in range(6)
            ],
            ["数据集", "构建器", "版本", "大小", "文件", "最近修改"],
        )
        # Entries are sorted by descending size and include metadata files.
        self.assertEqual(
            widget.dataset_table.item(0, 0).text(), "org/demo-parquet / default"
        )
        self.assertEqual(widget.dataset_table.item(0, 1).text(), "parquet")
        self.assertEqual(widget.dataset_table.item(0, 2).text(), "1.0.0")
        self.assertEqual(widget.dataset_table.item(0, 4).text(), "2")
        self.assertEqual(
            widget.dataset_table.item(1, 0).text(), "org/demo-json / default"
        )
        self.assertEqual(widget.dataset_table.item(1, 4).text(), "3")
        self.assertRegex(
            widget.dataset_table.item(0, 5).text(),
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
        )
        self.assertIn("共 2 个缓存项", widget.dataset_list_note.text())
        self.assertIn("5 个文件", widget.dataset_list_note.text())
        self.assertEqual(widget.dataset_dir_box.text(), str(self.datasets))

        self.assertEqual(
            widget.dataset_detail_title.text(), "org/demo-parquet / default"
        )
        self.assertIn("构建器 parquet", widget.dataset_detail_subtitle.text())
        self.assertIn("版本 1.0.0", widget.dataset_detail_badges.text())
        self.assertIn("指纹 bbbbbbbbbb", widget.dataset_detail_badges.text())
        self.assertIn("datasets 缓存", widget.dataset_detail_badges.text())
        self.assertEqual(widget.dataset_meta_labels["构建器"].text(), "parquet")
        self.assertEqual(widget.dataset_meta_labels["版本"].text(), "1.0.0")
        self.assertEqual(widget.dataset_meta_labels["配置"].text(), "default")
        self.assertEqual(widget.dataset_meta_labels["文件数"].text(), "2")
        exact_size = format_bytes(
            4096 + (self.dataset_large / "dataset_info.json").stat().st_size
        )
        self.assertEqual(widget.dataset_meta_labels["占用空间"].text(), exact_size)
        self.assertTrue(
            widget.dataset_path_box.text().endswith(
                f"parquet/default-abc123/1.0.0/{'b' * 40}"
            )
        )
        self.assertEqual(widget.dataset_splits_count.text(), "2")
        splits_text = widget.dataset_splits_label.text()
        self.assertIn("train · 1,000 条样本 · 4.0 KB", splits_text)
        self.assertIn("test · 50 条样本", splits_text)
        self.assertEqual(widget.dataset_files_count.text(), "2")
        self.assertEqual(widget.dataset_files_table.rowCount(), 2)
        self.assertEqual(
            widget.dataset_files_table.item(0, 0).text(), "data.arrow"
        )
        widget.dataset_files_table.selectRow(0)
        self.app.processEvents()
        self.assertTrue(widget.dataset_delete_file_btn.isEnabled())

        widget.dataset_dir_copy_btn.click()
        self.assertEqual(QApplication.clipboard().text(), str(self.datasets))
        widget.dataset_path_copy_btn.click()
        self.assertEqual(
            QApplication.clipboard().text(), str(self.dataset_large)
        )
        with mock.patch.object(
            ui_module.QDesktopServices, "openUrl"
        ) as open_url:
            widget.dataset_folder_btn.click()
            open_url.assert_called_once()
            self.assertEqual(
                open_url.call_args.args[0].toLocalFile(),
                str(self.dataset_large),
            )

        widget.dataset_search.setText("demo-json")
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 1)
        self.assertEqual(
            widget.dataset_detail_title.text(), "org/demo-json / default"
        )
        self.assertEqual(widget.dataset_meta_labels["版本"].text(), "0.0.0")
        self.assertEqual(widget.dataset_splits_count.text(), "1")
        self.assertIn("train · 100 条样本", widget.dataset_splits_label.text())
        self.assertEqual(widget.dataset_files_table.rowCount(), 3)

        widget.dataset_search.setText("nested/extra.bin")
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 1)
        self.assertEqual(
            widget.dataset_detail_title.text(), "org/demo-json / default"
        )
        widget.dataset_search.setText("data.arrow")
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 2)
        widget.dataset_search.setText("no-such-entry")
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 0)
        self.assertIn("没有匹配的 datasets 缓存项", widget.dataset_empty.text())
        self.assertFalse(widget.dataset_empty.isHidden())
        widget.dataset_search.clear()
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 2)
        widget.close()

    def test_datasets_cache_delete_file_and_entry(self) -> None:
        widget = self._widget()
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        large_row = self._row_for(
            widget.dataset_table, 0, "org/demo-parquet / default"
        )
        widget.dataset_table.selectRow(large_row)
        self.app.processEvents()

        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.No,
        ):
            widget._confirm_delete_dataset_entry()
        self.assertTrue(self.dataset_large.exists())

        data_row = self._row_for(widget.dataset_files_table, 0, "data.arrow")
        widget.dataset_files_table.selectRow(data_row)
        self.app.processEvents()
        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.No,
        ):
            widget._confirm_delete_dataset_file()
        self.assertTrue((self.dataset_large / "data.arrow").exists())

        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            widget._confirm_delete_dataset_file()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertFalse((self.dataset_large / "data.arrow").exists())
        self.assertTrue((self.dataset_large / "dataset_info.json").exists())
        self.assertIn("已删除数据集缓存文件", widget.dataset_action_note.text())
        self.assertFalse(widget.dataset_action_note.isHidden())
        self.assertEqual(
            widget.dataset_detail_title.text(), "org/demo-parquet / default"
        )
        self.assertEqual(widget.dataset_files_table.rowCount(), 1)
        self.assertFalse(widget.dataset_delete_file_btn.isEnabled())

        large_row = self._row_for(
            widget.dataset_table, 0, "org/demo-parquet / default"
        )
        widget.dataset_table.selectRow(large_row)
        self.app.processEvents()
        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            widget._confirm_delete_dataset_entry()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertFalse(self.dataset_large.exists())
        self.assertFalse(self.dataset_large.parent.parent.parent.exists())
        self.assertEqual(widget.dataset_table.rowCount(), 1)
        self.assertEqual(
            widget.dataset_table.item(0, 0).text(), "org/demo-json / default"
        )
        self.assertIn("已删除 datasets 缓存项", widget.dataset_action_note.text())
        self.assertEqual(
            widget.dataset_detail_title.text(), "org/demo-json / default"
        )

        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            widget._confirm_delete_dataset_entry()
        self.assertTrue(
            self._wait(
                lambda: not widget._deleting and not widget._scan_in_flight
            )
        )
        self.app.processEvents()
        self.assertFalse(self.dataset_small.exists())
        self.assertEqual(widget.dataset_table.rowCount(), 0)
        self.assertIn(
            "尚未缓存任何 datasets 库数据集", widget.dataset_empty.text()
        )
        self.assertFalse(widget.dataset_empty.isHidden())
        widget.close()

    def test_datasets_cache_missing_directory_and_warning(self) -> None:
        missing = Path(self.tmp.name) / "missing-datasets"
        snapshot = scan_hf_cache(self.cache, datasets_dir=missing)
        widget = self._widget()
        widget.apply_cache_snapshot(snapshot)
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 0)
        self.assertIn("尚不存在", widget.dataset_empty.text())
        self.assertIn("尚不存在", widget.dataset_list_note.text())
        self.assertFalse(widget.dataset_dir_open_btn.isEnabled())

        broken_dir = Path(self.tmp.name) / "broken-datasets"
        broken = (
            broken_dir / "csv" / "default-broken" / "0.0.0" / ("c" * 40)
        )
        broken.mkdir(parents=True)
        (broken / "dataset_info.json").write_text("{broken", encoding="utf-8")
        (broken / "data.arrow").write_bytes(b"q" * 128)
        broken_snapshot = scan_hf_cache(self.cache, datasets_dir=broken_dir)
        widget.apply_cache_snapshot(broken_snapshot)
        self.app.processEvents()
        self.assertEqual(widget.dataset_table.rowCount(), 1)
        self.assertFalse(widget.dataset_scan_note.isHidden())
        self.assertIn(
            "无法读取数据集缓存元数据", widget.dataset_scan_note.text()
        )
        self.assertTrue(widget.dataset_dir_open_btn.isEnabled())
        widget.close()

    def test_datasets_cache_switches_language_live(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        widget = self._widget()
        widget.sub_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(widget.sub_tabs.tabText(1), "datasets 缓存")
        self.assertEqual(
            widget.dataset_table.horizontalHeaderItem(1).text(), "构建器"
        )
        with mock.patch.object(widget, "refresh_cache"):
            widget._delete_scope = "dataset"
            widget._delete_request_id = 1
            widget._deleting = True
            widget._on_delete_done(
                1,
                DeleteOutcome(
                    1024,
                    1,
                    "已删除 datasets 缓存项 "
                    "json/default-8d9335/0.0.0/" + "a" * 40 + "，释放 1.0 KB",
                ),
            )
        self.app.processEvents()
        self.assertIn("已删除 datasets 缓存项", widget.dataset_action_note.text())
        i18n.set_language("en")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(
            widget.dataset_action_note.text(),
            "Deleted datasets cache entry "
            "json/default-8d9335/0.0.0/" + "a" * 40 + ", freed 1.0 KB",
        )
        self.assertEqual(widget.sub_tabs.tabText(1), "datasets cache")
        self.assertEqual(
            widget.dataset_table.horizontalHeaderItem(1).text(), "Builder"
        )
        self.assertEqual(
            widget.dataset_table.horizontalHeaderItem(2).text(), "Version"
        )
        self.assertEqual(
            widget.dataset_detail_title.text(), "org/demo-parquet / default"
        )
        self.assertIn(
            "Builder parquet", widget.dataset_detail_subtitle.text()
        )
        self.assertIn("Version 1.0.0", widget.dataset_detail_badges.text())
        self.assertIn(
            "Fingerprint bbbbbbbbbb", widget.dataset_detail_badges.text()
        )
        self.assertIn(
            "train · 1,000 rows · 4.0 KB", widget.dataset_splits_label.text()
        )
        self.assertEqual(
            widget.dataset_delete_entry_btn.text(), "Delete entire cache entry"
        )
        self.assertTrue(
            widget.dataset_detail_note.text().startswith(
                "Inspect the Arrow cache"
            )
        )
        self.assertIn(
            "datasets library cache is generated automatically",
            widget.dataset_detail_note.text(),
        )
        self.assertIn("cache entries", widget.dataset_list_note.text())
        self.assertIn("files", widget.dataset_list_note.text())
        self.assertIn("Builder: parquet", widget.dataset_table.item(0, 1).toolTip())

        i18n.set_language("zh")
        widget.apply_language()
        self.app.processEvents()
        self.assertEqual(widget.sub_tabs.tabText(1), "datasets 缓存")
        self.assertIn(
            "构建器 parquet", widget.dataset_detail_subtitle.text()
        )
        self.assertIn(
            "train · 1,000 条样本 · 4.0 KB", widget.dataset_splits_label.text()
        )
        self.assertEqual(
            widget.dataset_delete_entry_btn.text(), "删除整个缓存项"
        )
        self.assertIn("已删除 datasets 缓存项", widget.dataset_action_note.text())
        widget.close()

    def test_online_search_and_download_progress(self) -> None:
        widget = self._widget()
        results = (
            OnlineRepo(
                repo_id="org/demo-model", repo_type="model", downloads=1234,
                likes=56, pipeline_tag="text-generation",
                tags=("transformers", "task_categories:text-generation"),
                last_modified=1_700_000_000.0, gated=False, private=False,
                author="org", size_bytes=2 * 1024**3,
            ),
            OnlineRepo(
                repo_id="org/demo-dataset", repo_type="dataset", downloads=99,
                likes=7, pipeline_tag="", tags=("format:json",),
                last_modified=1_700_100_000.0, gated="manual", private=False,
                author="org",
            ),
            OnlineRepo(
                repo_id="org/fresh-model", repo_type="model", downloads=10,
                likes=0, pipeline_tag="", tags=(), last_modified=None,
                gated=False, private=False, author="org",
            ),
        )
        with mock.patch.object(
            ui_module, "search_hf_online", return_value=results
        ):
            widget.online_search.setText("demo")
            widget.search_online()
            self.assertTrue(
                self._wait(lambda: not widget._online_searching)
            )
        self.app.processEvents()
        self.assertEqual(widget.online_table.rowCount(), 3)
        self.assertIn("找到 3 个结果", widget.online_note.text())
        self.assertEqual(widget.online_title.text(), "org/demo-model")
        self.assertIn("已缓存", widget.online_badges.text())
        self.assertIn("1,234", widget.online_meta_labels["下载量"].text())
        self.assertEqual(widget.online_meta_labels["大小"].text(), "2.00 GB")
        self.assertEqual(widget.online_table.item(0, 2).text(), "2.00 GB")
        self.assertRegex(
            widget.online_table.item(0, 6).text(),
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
        )
        self.assertIn("text-generation", widget.online_tags.text())
        self.assertEqual(
            widget.online_link_box.text(),
            "https://huggingface.co/org/demo-model",
        )
        self.assertTrue(widget.online_link_copy_btn.isEnabled())
        self.assertTrue(widget.online_link_open_btn.isEnabled())
        widget.online_link_copy_btn.click()
        self.assertEqual(
            QApplication.clipboard().text(),
            "https://huggingface.co/org/demo-model",
        )
        with mock.patch.object(
            ui_module.QDesktopServices, "openUrl"
        ) as open_url:
            widget.online_link_open_btn.click()
            open_url.assert_called_once()
            self.assertEqual(
                open_url.call_args.args[0].toString(),
                "https://huggingface.co/org/demo-model",
            )
        self.assertTrue(widget.download_btn.isEnabled())
        self.assertFalse(widget.cancel_download_btn.isEnabled())

        fresh_row = self._row_for(widget.online_table, 0, "org/fresh-model")
        widget.online_table.selectRow(fresh_row)
        self.app.processEvents()
        self.assertEqual(widget.online_title.text(), "org/fresh-model")
        self.assertIn("未缓存", widget.online_badges.text())
        self.assertEqual(widget.online_meta_labels["大小"].text(), "—")
        self.assertEqual(
            widget.online_link_box.text(),
            "https://huggingface.co/org/fresh-model",
        )

        dataset_row = self._row_for(
            widget.online_table, 0, "org/demo-dataset"
        )
        widget.online_table.selectRow(dataset_row)
        self.app.processEvents()
        self.assertEqual(widget.online_title.text(), "org/demo-dataset")
        self.assertIn("受限", widget.online_badges.text())
        self.assertIn("已缓存", widget.online_badges.text())
        self.assertEqual(
            widget.online_link_box.text(),
            "https://huggingface.co/datasets/org/demo-dataset",
        )

        widget.revision_edit.setText("v1")
        widget.patterns_edit.setText("*.bin, *.json")
        widget.token_edit.setText("hf_secret_token")
        calls: list[dict] = []

        def fake_download(repo_id, *, progress_cb=None, cancel_event=None, **kwargs):
            calls.append({"repo_id": repo_id, **kwargs})
            progress_cb(DownloadProgress(repo_id=repo_id, phase="planning"))
            time.sleep(0.03)
            progress_cb(
                DownloadProgress(
                    repo_id=repo_id, phase="downloading", bytes_done=50,
                    bytes_total=100, files_done=1, files_total=2, files_needed=2,
                )
            )
            time.sleep(0.18)
            return DownloadResult(
                repo_id=repo_id, repo_type="dataset", revision="v1",
                path=str(self.cache / "snapshots" / "v1"), files_total=2,
                files_needed=2, bytes_needed=100, cached_bytes=0,
                bytes_downloaded=100,
            )

        with mock.patch.object(
            ui_module, "download_hf_repo", side_effect=fake_download
        ):
            widget._start_download()
            self.assertTrue(
                self._wait(
                    lambda: widget.download_progress.maximum() == 100
                    and widget.download_progress.value() == 50
                )
            )
            self.assertTrue(widget._downloading)
            self.assertFalse(widget.download_btn.isEnabled())
            self.assertTrue(widget.cancel_download_btn.isEnabled())
            self.assertIn("正在下载", widget.download_status.text())
            self.assertIn("org/demo-dataset", widget.download_status.text())
            self.assertTrue(
                self._wait(
                    lambda: not widget._downloading
                    and not widget._scan_in_flight
                )
            )
        self.app.processEvents()
        self.assertEqual(widget.download_progress.value(), 100)
        self.assertIn("下载完成", widget.download_status.text())
        self.assertFalse(widget.download_path_label.isHidden())
        self.assertIn("已下载", widget.action_note.text())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["repo_id"], "org/demo-dataset")
        self.assertEqual(calls[0]["revision"], "v1")
        self.assertEqual(calls[0]["allow_patterns"], "*.bin, *.json")
        self.assertEqual(calls[0]["token"], "hf_secret_token")
        self.assertEqual(Path(calls[0]["cache_dir"]), self.cache)
        self.assertEqual(self.settings.value("hf_cache/online_query"), "demo")
        self.assertEqual(self.settings.value("hf_cache/download_revision"), "v1")
        self.assertEqual(
            self.settings.value("hf_cache/download_patterns"), "*.bin, *.json"
        )
        saved_values = [
            str(self.settings.value(key)) for key in self.settings.allKeys()
        ]
        self.assertFalse(any("hf_secret_token" in value for value in saved_values))
        widget.close()

    def test_online_task_filter_and_pagination(self) -> None:
        widget = self._widget()
        self.assertEqual(widget.task_combo.currentData(), "")
        self.assertEqual(widget.task_combo.itemText(0), "全部任务")
        self.assertGreaterEqual(
            widget.task_combo.findData("text-generation"), 0
        )
        self.assertFalse(widget.online_prev_btn.isEnabled())
        self.assertFalse(widget.online_next_btn.isEnabled())
        self.assertIn("第 1 / 1 页", widget.online_page_label.text())

        results = [
            OnlineRepo(
                repo_id="org/gen-model", repo_type="model", downloads=500,
                likes=10, pipeline_tag="text-generation", tags=(),
                last_modified=None, gated=False, private=False, author="org",
                size_bytes=1536 * 1024 * 1024,
            ),
            OnlineRepo(
                repo_id="org/vision-model", repo_type="model", downloads=400,
                likes=5, pipeline_tag="image-classification", tags=(),
                last_modified=None, gated=False, private=False, author="org",
            ),
            OnlineRepo(
                repo_id="org/gen-dataset", repo_type="dataset", downloads=300,
                likes=3, pipeline_tag="",
                tags=("task_categories:text-generation",),
                last_modified=None, gated=False, private=False, author="org",
            ),
        ]
        captured: dict = {}

        def fake_search(query, kind, *, task="", limit=0, token=None, **kwargs):
            captured.update(
                query=query, kind=kind, task=task, limit=limit, token=token
            )
            return list(results)

        widget.resize(1200, 760)
        widget.show()
        widget.sub_tabs.setCurrentIndex(2)
        widget.online_search.setText("demo")
        self.app.processEvents()
        with mock.patch.object(
            ui_module, "search_hf_online", side_effect=fake_search
        ):
            widget.task_combo.setCurrentIndex(
                widget.task_combo.findData("text-generation")
            )
            self.assertTrue(
                self._wait(lambda: not widget._online_searching)
            )
        self.app.processEvents()
        self.assertEqual(captured["query"], "demo")
        self.assertEqual(captured["task"], "text-generation")
        self.assertEqual(captured["limit"], ui_module.ONLINE_FETCH_LIMIT)
        self.assertEqual(widget.online_table.rowCount(), 2)
        ids = {
            widget.online_table.item(row, 0).text()
            for row in range(widget.online_table.rowCount())
        }
        self.assertEqual(ids, {"org/gen-model", "org/gen-dataset"})
        self.assertIn("任务 text-generation", widget.online_note.text())
        self.assertEqual(
            self.settings.value("hf_cache/online_task"), "text-generation"
        )
        self.assertEqual(widget.online_title.text(), "org/gen-model")
        self.assertEqual(widget.online_table.item(0, 1).text(), "模型")
        self.assertEqual(widget.online_table.item(0, 2).text(), "1.50 GB")
        self.assertEqual(
            widget.online_meta_labels["大小"].text(), "1.50 GB"
        )
        self.assertEqual(
            widget.online_table.horizontalHeaderItem(2).text(), "大小"
        )
        self.assertEqual(
            widget.online_table.horizontalHeader().sortIndicatorSection(), 3
        )

        many = [
            OnlineRepo(
                repo_id=f"org/model-{index:02d}", repo_type="model",
                downloads=1000 - index, likes=10,
                pipeline_tag="text-generation", tags=(),
                last_modified=None, gated=False, private=False, author="org",
            )
            for index in range(45)
        ]
        widget._apply_online_results(
            many, "pager", "model", "text-generation"
        )
        self.app.processEvents()
        self.assertEqual(widget.online_table.rowCount(), 20)
        self.assertEqual(
            widget.online_table.item(0, 0).text(), "org/model-00"
        )
        self.assertFalse(widget.online_prev_btn.isEnabled())
        self.assertTrue(widget.online_next_btn.isEnabled())
        self.assertIn("第 1 / 3 页", widget.online_page_label.text())
        self.assertIn("共 45 个结果", widget.online_page_label.text())

        widget.online_next_btn.click()
        self.app.processEvents()
        self.assertEqual(widget.online_table.rowCount(), 20)
        self.assertEqual(
            widget.online_table.item(0, 0).text(), "org/model-20"
        )
        self.assertEqual(
            widget.online_table.item(19, 0).text(), "org/model-39"
        )
        self.assertIn("第 2 / 3 页", widget.online_page_label.text())
        self.assertTrue(widget.online_prev_btn.isEnabled())
        self.assertTrue(widget.online_next_btn.isEnabled())
        self.assertEqual(widget.online_title.text(), "org/model-20")

        widget.online_next_btn.click()
        self.app.processEvents()
        self.assertEqual(widget.online_table.rowCount(), 5)
        self.assertEqual(
            widget.online_table.item(0, 0).text(), "org/model-40"
        )
        self.assertFalse(widget.online_next_btn.isEnabled())
        self.assertIn("第 3 / 3 页", widget.online_page_label.text())

        widget.online_prev_btn.click()
        self.app.processEvents()
        self.assertEqual(
            widget.online_table.item(0, 0).text(), "org/model-20"
        )
        self.assertIn("第 2 / 3 页", widget.online_page_label.text())

        # A new search result set resets to page 1.
        widget._apply_online_results(
            many[:5], "reset", "model", "text-generation"
        )
        self.app.processEvents()
        self.assertEqual(widget.online_table.rowCount(), 5)
        self.assertIn("第 1 / 1 页", widget.online_page_label.text())
        self.assertFalse(widget.online_prev_btn.isEnabled())
        self.assertFalse(widget.online_next_btn.isEnabled())

        # Empty result messaging includes the active task filter.
        widget._apply_online_results([], "nothing", "model", "text-generation")
        self.app.processEvents()
        self.assertEqual(widget.online_table.rowCount(), 0)
        self.assertIn("text-generation", widget.online_note.text())
        self.assertIn("没有找到", widget.online_note.text())

        restored = self._widget()
        self.assertEqual(
            restored.task_combo.currentData(), "text-generation"
        )
        restored.close()
        widget.close()

    def test_download_cancel_and_error_messages(self) -> None:
        widget = self._widget()
        results = (
            OnlineRepo(
                repo_id="org/demo-model", repo_type="model", downloads=10,
                likes=1, pipeline_tag="", tags=(), last_modified=None,
                gated=False, private=False, author="org",
            ),
        )
        widget._apply_online_results(list(results), "", "all")
        self.app.processEvents()
        self.assertEqual(widget.online_title.text(), "org/demo-model")

        started = threading.Event()
        cancelled = threading.Event()

        def fake_cancel_download(
            repo_id, *, progress_cb=None, cancel_event=None, **kwargs
        ):
            progress_cb(DownloadProgress(repo_id=repo_id, phase="planning"))
            started.set()
            deadline = time.time() + 5.0
            while time.time() < deadline and not cancel_event.is_set():
                time.sleep(0.005)
            if cancel_event.is_set():
                cancelled.set()
                raise DownloadCancelled()
            return DownloadResult(
                repo_id=repo_id, repo_type="model", revision="main",
                path="/tmp/never", files_total=0, files_needed=0,
                bytes_needed=0, cached_bytes=0, bytes_downloaded=0,
            )

        with mock.patch.object(
            ui_module, "download_hf_repo", side_effect=fake_cancel_download
        ):
            widget._start_download()
            self.assertTrue(started.wait(3.0))
            self.app.processEvents()
            self.assertTrue(widget._downloading)
            widget._cancel_download()
            self.assertIn("正在取消", widget.download_status.text())
            self.assertTrue(
                self._wait(lambda: not widget._downloading)
            )
        self.assertFalse(widget.cancel_download_btn.isEnabled())
        self.assertTrue(widget.download_btn.isEnabled())
        self.assertIn("已取消下载", widget.download_status.text())
        self.assertEqual(widget.download_progress.maximum(), 100)
        self.assertTrue(cancelled.is_set())

        with mock.patch.object(
            ui_module, "download_hf_repo",
            side_effect=RuntimeError("network down"),
        ):
            widget._start_download()
            self.assertTrue(
                self._wait(lambda: not widget._downloading)
            )
        self.app.processEvents()
        self.assertIn("下载失败", widget.download_status.text())
        self.assertTrue(widget.download_btn.isEnabled())

        with mock.patch.object(
            ui_module, "search_hf_online",
            side_effect=RuntimeError("offline"),
        ):
            widget.search_online()
            self.assertTrue(
                self._wait(lambda: not widget._online_searching)
            )
        self.app.processEvents()
        self.assertIn("搜索失败", widget.online_note.text())
        self.assertTrue(widget.search_btn.isEnabled())
        widget.close()


if __name__ == "__main__":
    unittest.main()
