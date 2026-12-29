"""Tests for the read-only Ollama model cache scanner."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_monitor.ollama_cache_monitor import (
    MAX_WARNINGS,
    layer_role_label,
    ollama_models_dir,
    scan_ollama_cache,
)


def _digest(character: str) -> str:
    return character * 64


def _write_blob(root: Path, character: str, size: int, *, partial: bool = False) -> Path:
    blobs = root / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    suffix = "-partial" if partial else ""
    path = blobs / f"sha256-{_digest(character)}{suffix}"
    path.write_bytes(b"x" * size)
    return path


def _write_manifest(
    root: Path,
    relative: str,
    payload: dict | str,
) -> Path:
    path = root / "manifests" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class OllamaCacheMonitorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "models"
        self.root.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _build_store(self) -> None:
        # Complete model with Docker config + two Ollama layers.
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

        # Second complete model reusing the config and model layers.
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

        # Size mismatch: blob is 31 bytes but the manifest declares 40.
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

        # Missing + incomplete layers (one has a -partial blob, one no file).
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

        # Manifest warning: invalid digest and a non-dict layer.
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

        # Valid JSON but empty layers -> manifest warning.
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/empty/latest",
            {"layers": []},
        )

        # Corrupt manifest JSON and invalid manifest path.
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/corrupt/latest",
            "{broken",
        )
        _write_manifest(self.root, "short/path", {"layers": []})

        # Orphan complete blob and orphan incomplete download.
        _write_blob(self.root, "g", 5)
        _write_blob(self.root, "h", 3, partial=True)
        # Hidden blob files are ignored by the scanner.
        (self.root / "blobs" / ".hidden").write_bytes(b"z" * 4)

    def test_layer_role_labels_include_ollama_docker_and_fallback(self) -> None:
        self.assertEqual(
            layer_role_label("application/vnd.ollama.image.model"), "模型权重"
        )
        self.assertEqual(
            layer_role_label("application/vnd.docker.container.image.v1+json"),
            "配置",
        )
        self.assertEqual(
            layer_role_label("application/vnd.oci.image.config.v1+json"), "配置"
        )
        self.assertEqual(layer_role_label("application/x-custom"), "其他分片")
        self.assertEqual(layer_role_label(""), "其他分片")

    def test_scan_models_layers_blobs_and_issues(self) -> None:
        self._build_store()
        snapshot = scan_ollama_cache(self.root)
        self.assertTrue(snapshot.exists)
        self.assertEqual(snapshot.cache_dir, self.root)
        self.assertGreater(snapshot.scanned_at, 1_700_000_000)

        self.assertEqual(
            [model.model_id for model in snapshot.models],
            [
                "registry.ollama.ai/library/bad-size:q4",
                "registry.ollama.ai/library/complete:latest",
                "registry.ollama.ai/library/empty:latest",
                "registry.ollama.ai/library/partial-model:7b",
                "registry.ollama.ai/library/shared:7b",
                "registry.ollama.ai/org/warned:tag",
            ],
        )
        models = {model.name: model for model in snapshot.models}

        complete = models["complete"]
        self.assertEqual(complete.display_name, "complete:latest")
        self.assertEqual(complete.source, "registry.ollama.ai/library")
        self.assertEqual(complete.tag, "latest")
        self.assertEqual(complete.status_key, "complete")
        self.assertEqual(complete.status_label, "完整")
        self.assertTrue(complete.complete)
        self.assertEqual(complete.layer_count, 3)
        self.assertEqual(complete.present_layers, 3)
        self.assertEqual(complete.missing_layers, 0)
        self.assertEqual(complete.mismatched_layers, 0)
        self.assertEqual(complete.disk_bytes, 60)
        self.assertEqual(complete.declared_bytes, 60)
        self.assertEqual(
            [layer.role_label for layer in complete.layers],
            ["配置", "模型权重", "模板"],
        )
        self.assertTrue(all(layer.status_key == "ok" for layer in complete.layers))
        self.assertEqual(complete.layers[0].short_digest, f"sha256:{'a' * 12}")

        bad_size = models["bad-size"]
        self.assertEqual(bad_size.status_key, "mismatch")
        self.assertEqual(bad_size.mismatched_layers, 1)
        layer = bad_size.layers[0]
        self.assertTrue(layer.mismatch)
        self.assertEqual(layer.actual_size, 31)
        self.assertEqual(layer.size_bytes, 40)
        self.assertEqual(layer.display_size, 31)
        self.assertEqual(layer.role_label, "模型权重")

        partial_model = models["partial-model"]
        self.assertEqual(partial_model.status_key, "missing")
        self.assertEqual(partial_model.missing_layers, 2)
        self.assertEqual(partial_model.partial_layers, 1)
        self.assertEqual(
            [layer.status_key for layer in partial_model.layers],
            ["incomplete", "missing"],
        )
        self.assertEqual(
            [layer.status_label for layer in partial_model.layers],
            ["未完成", "缺失"],
        )
        self.assertFalse(partial_model.complete)

        warned = models["warned"]
        self.assertEqual(warned.status_key, "warning")
        self.assertEqual(warned.status_label, "清单异常")
        self.assertEqual(warned.layer_count, 0)
        self.assertEqual(len(warned.warnings), 2)
        self.assertIn("无效的分片摘要", warned.warnings[0])
        self.assertIn("模型清单包含无效分片", warned.warnings[1])

        empty = models["empty"]
        self.assertEqual(empty.status_key, "warning")
        self.assertEqual(len(empty.warnings), 1)
        self.assertIn("模型清单不含分片", empty.warnings[0])

        self.assertEqual(len(snapshot.warnings), 2)
        self.assertTrue(
            any("无法解析模型清单" in warning and "corrupt" in warning
                for warning in snapshot.warnings)
        )
        self.assertTrue(
            any("忽略无效模型清单路径" in warning and "short/path" in warning
                for warning in snapshot.warnings)
        )

        # Blob summary counts only complete files in blob_count.
        self.assertEqual(snapshot.blob_count, 5)  # a, b, c, d, g
        self.assertEqual(snapshot.orphan_count, 1)
        self.assertEqual(snapshot.orphan_bytes, 5)
        self.assertEqual(snapshot.partial_count, 2)
        self.assertEqual(snapshot.partial_bytes, 10)
        self.assertEqual(snapshot.missing_count, 1)
        self.assertEqual(snapshot.missing_bytes, 50)
        self.assertEqual(snapshot.issue_count, 4)
        self.assertEqual(snapshot.models_bytes, 10 + 20 + 30 + 31)
        expected_total = sum(
            path.stat().st_size
            for path in self.root.rglob("*")
            if path.is_file() and not path.is_symlink()
        )
        self.assertEqual(snapshot.total_bytes, expected_total)

        blobs = {blob.file_name: blob for blob in snapshot.blobs}
        self.assertIn(f"sha256-{_digest('a')}", blobs)
        self.assertNotIn(".hidden", blobs)
        referenced_a = blobs[f"sha256-{_digest('a')}"]
        self.assertEqual(referenced_a.status_key, "referenced")
        self.assertEqual(referenced_a.referenced_by, (
            "registry.ollama.ai/library/complete:latest",
            "registry.ollama.ai/library/shared:7b",
        ))
        self.assertEqual(referenced_a.declared_size, 10)

        orphan = blobs[f"sha256-{_digest('g')}"]
        self.assertEqual(orphan.status_key, "orphan")
        self.assertTrue(orphan.is_orphan)
        self.assertEqual(orphan.referenced_by, ())
        self.assertEqual(orphan.status_label, "孤立 Blob")

        partial = blobs[f"sha256-{_digest('f')}-partial"]
        self.assertEqual(partial.status_key, "partial")
        self.assertTrue(partial.is_partial)
        self.assertFalse(partial.exists)
        self.assertEqual(partial.digest, f"sha256:{_digest('f')}")
        self.assertEqual(partial.referenced_by, (
            "registry.ollama.ai/library/partial-model:7b",
        ))
        self.assertEqual(partial.declared_size, 60)

        missing = blobs[f"sha256-{_digest('e')}"]
        self.assertEqual(missing.status_key, "missing")
        self.assertFalse(missing.exists)
        self.assertFalse(missing.is_partial)
        self.assertIsNone(missing.last_modified)
        self.assertEqual(missing.size_bytes, 50)

    def test_scan_missing_empty_and_non_directory_cache(self) -> None:
        missing = Path(self.tmp.name) / "absent"
        snapshot = scan_ollama_cache(missing)
        self.assertFalse(snapshot.exists)
        self.assertEqual(snapshot.models, ())
        self.assertEqual(snapshot.blobs, ())
        self.assertEqual(snapshot.total_bytes, 0)
        self.assertEqual(snapshot.warnings, ())

        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        snapshot = scan_ollama_cache(empty)
        self.assertTrue(snapshot.exists)
        self.assertEqual(snapshot.models, ())
        self.assertEqual(snapshot.blobs, ())
        self.assertEqual(snapshot.warnings, ())

        not_dir = Path(self.tmp.name) / "file"
        not_dir.write_text("x", encoding="utf-8")
        snapshot = scan_ollama_cache(not_dir)
        self.assertFalse(snapshot.exists)
        self.assertEqual(len(snapshot.warnings), 1)
        self.assertIn("无法读取 Ollama 缓存目录", snapshot.warnings[0])

    def test_scan_skips_symlinks_and_never_modifies_files(self) -> None:
        _write_blob(self.root, "a", 10)
        _write_manifest(
            self.root,
            "registry.ollama.ai/library/complete/latest",
            {
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": f"sha256:{_digest('a')}",
                        "size": 10,
                    },
                ],
            },
        )
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.bin").write_bytes(b"s" * 4096)
        outside_manifest = outside / "manifest.json"
        outside_manifest.write_text(
            json.dumps({
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": f"sha256:{_digest('a')}",
                        "size": 10,
                    },
                ],
            }),
            encoding="utf-8",
        )
        symlink_supported = True
        try:
            os.symlink(
                outside / "secret.bin",
                self.root / "blobs" / f"sha256-{_digest('z')}",
            )
            os.symlink(
                outside_manifest,
                self.root / "manifests" / "registry.ollama.ai"
                / "library" / "linked" / "latest",
            )
            os.symlink(
                outside,
                self.root / "manifests" / "registry.ollama.ai"
                / "library" / "linked-dir",
                target_is_directory=True,
            )
        except (OSError, NotImplementedError):
            symlink_supported = False

        before = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and not path.is_symlink()
        }
        snapshot = scan_ollama_cache(self.root)
        after = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and not path.is_symlink()
        }
        self.assertEqual(before, after)
        self.assertEqual(
            [model.model_id for model in snapshot.models],
            ["registry.ollama.ai/library/complete:latest"],
        )
        # The external symlinked blob is neither listed nor counted in size.
        self.assertEqual(snapshot.blob_count, 1)
        self.assertLess(snapshot.total_bytes, 4096)
        if symlink_supported:
            self.assertTrue(
                any("忽略符号链接模型清单" in warning
                    for warning in snapshot.warnings)
            )
            self.assertTrue(
                any("忽略符号链接目录" in warning
                    for warning in snapshot.warnings)
            )

    def test_scan_warns_on_symlinked_store_subdirectories(self) -> None:
        outside = Path(self.tmp.name) / "outside_store"
        outside.mkdir()
        (outside / "blob").write_bytes(b"x" * 12)
        root = Path(self.tmp.name) / "linked_models"
        root.mkdir()
        try:
            os.symlink(outside, root / "blobs", target_is_directory=True)
            os.symlink(outside, root / "manifests", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable on this platform")
        snapshot = scan_ollama_cache(root)
        self.assertTrue(snapshot.exists)
        self.assertEqual(snapshot.models, ())
        self.assertEqual(snapshot.blobs, ())
        self.assertEqual(len(snapshot.warnings), 2)
        self.assertTrue(
            all("忽略符号链接目录" in warning for warning in snapshot.warnings)
        )

    def test_warning_list_is_bounded(self) -> None:
        manifests = self.root / "manifests"
        manifests.mkdir(parents=True)
        for index in range(MAX_WARNINGS + 5):
            (manifests / f"bad{index}").write_text("{}", encoding="utf-8")
        snapshot = scan_ollama_cache(self.root)
        self.assertEqual(len(snapshot.warnings), MAX_WARNINGS)
        self.assertIn("忽略无效模型清单路径", snapshot.warnings[0])

    def test_models_dir_environment_precedence(self) -> None:
        home = Path(self.tmp.name) / "home"
        home.mkdir()
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()

        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ollama_models_dir(), home / ".ollama" / "models")

        env_root = Path(self.tmp.name) / "env-models"
        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(
                    os.environ, {"OLLAMA_MODELS": str(env_root)}, clear=True
                ):
            self.assertEqual(ollama_models_dir(), env_root)

        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(
                    os.environ,
                    {
                        "OLLAMA_MODELS": "~/custom-models",
                        "HOME": str(home),
                        "USERPROFILE": str(home),
                    },
                    clear=True,
                ):
            self.assertEqual(ollama_models_dir(), home / "custom-models")

        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(
                    os.environ,
                    {
                        "OLLAMA_MODELS": "$HOME/env-models",
                        "HOME": str(home),
                        "USERPROFILE": str(home),
                    },
                    clear=True,
                ):
            self.assertEqual(ollama_models_dir(), home / "env-models")

        # Relative OLLAMA_MODELS resolves relative to the current directory.
        old_cwd = os.getcwd()
        try:
            os.chdir(workspace)
            with mock.patch.object(Path, "home", return_value=home), \
                    mock.patch.dict(
                        os.environ,
                        {"OLLAMA_MODELS": "relative-models"},
                        clear=True,
                    ):
                self.assertEqual(
                    ollama_models_dir(), Path("relative-models")
                )
        finally:
            os.chdir(old_cwd)

        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(
                    os.environ, {"OLLAMA_MODELS": "   "}, clear=True
                ):
            self.assertEqual(ollama_models_dir(), home / ".ollama" / "models")


if __name__ == "__main__":
    unittest.main()
