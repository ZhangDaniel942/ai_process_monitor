"""Tests for the HuggingFace cache monitor backend."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ai_monitor.hf_cache_monitor import (
    DownloadCancelled, OnlineRepo, delete_cached_dataset_entry,
    delete_cached_dataset_file, delete_cached_file, delete_cached_repo,
    delete_incomplete_cache, describe_hf_error, download_hf_repo, format_bytes,
    format_timestamp, hf_datasets_cache_dir, hf_repo_url, normalize_patterns,
    repo_tag_summary, resolve_hf_token, scan_hf_cache, scan_hf_datasets_cache,
    search_hf_online, split_card_size,
)


def _write_repo(
    cache_dir: Path,
    repo_type: str,
    repo_id: str,
    revisions: list[tuple[str, dict[str, bytes], str]],
    *,
    incomplete: dict[str, bytes] | None = None,
) -> Path:
    """Create a minimal real HF cache repo directory tree."""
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
    metadata: dict | bytes | None = None,
    mtime: float = 1_700_000_000,
) -> Path:
    entry = datasets_dir / builder / config_dir / version / fingerprint
    entry.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        target = entry / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    if metadata is not None:
        info = entry / "dataset_info.json"
        if isinstance(metadata, bytes):
            info.write_bytes(metadata)
        else:
            info.write_text(json.dumps(metadata), encoding="utf-8")
    for path in sorted(entry.rglob("*"), reverse=True):
        os.utime(path, (mtime, mtime))
    os.utime(entry, (mtime, mtime))
    return entry


class HFCacheMonitorBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "hub"
        self.cache.mkdir()
        self.demo_repo_path = _write_repo(
            self.cache,
            "model",
            "org/demo-model",
            [
                (
                    "a" * 40,
                    {"config.json": b'{"a":1}', "weights.bin": b"x" * 2048},
                    "main",
                ),
                (
                    "b" * 40,
                    {"config.json": b'{"a":2}'},
                    "old",
                ),
            ],
            incomplete={"partial": b"y" * 512},
        )
        _write_repo(
            self.cache,
            "dataset",
            "org/demo-dataset",
            [("c" * 40, {"train.csv": b"id\n1\n"}, "main")],
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_scan_cache_lists_repos_revisions_and_files(self) -> None:
        snapshot = scan_hf_cache(self.cache)
        self.assertTrue(snapshot.exists)
        self.assertEqual(snapshot.repo_count, 2)
        self.assertEqual(snapshot.model_count, 1)
        self.assertEqual(snapshot.dataset_count, 1)
        self.assertEqual(len(snapshot.incomplete_files), 1)
        self.assertEqual(snapshot.incomplete_bytes, 512)
        self.assertGreater(snapshot.total_bytes, 0)

        model = snapshot.find_repo("org/demo-model", "model")
        self.assertIsNotNone(model)
        assert model is not None
        self.assertEqual(model.type_label, "模型")
        self.assertEqual(model.avatar, "M")
        self.assertEqual(len(model.revisions), 2)
        self.assertEqual(model.revisions[0].refs_text, "main")
        self.assertEqual(
            [file.relative_path for file in model.revisions[0].files],
            ["weights.bin", "config.json"],
        )
        self.assertEqual(model.revisions[0].files[0].size_bytes, 2048)
        self.assertEqual(model.latest_revision.short_hash, "a" * 8)
        self.assertIsNone(snapshot.find_repo("org/demo-model", "dataset"))
        # caching keys are case insensitive and include type
        self.assertIsNotNone(snapshot.find_repo("ORG/Demo-Model", "model"))

    def test_scan_missing_directory_is_empty(self) -> None:
        missing = Path(self.tmp.name) / "missing"
        snapshot = scan_hf_cache(missing)
        self.assertFalse(snapshot.exists)
        self.assertEqual(snapshot.repos, ())
        self.assertEqual(snapshot.total_bytes, 0)

    def test_delete_repo_and_file_and_incomplete(self) -> None:
        snapshot = scan_hf_cache(self.cache)
        model = snapshot.find_repo("org/demo-model", "model")
        assert model is not None
        revision = model.latest_revision
        assert revision is not None
        weight = next(f for f in revision.files if f.relative_path == "weights.bin")

        outcome = delete_cached_file(
            "org/demo-model", "model", revision.commit_hash, "weights.bin", self.cache
        )
        self.assertEqual(outcome.freed_bytes, len(b"x" * 2048))
        after_file = scan_hf_cache(self.cache).find_repo("org/demo-model", "model")
        assert after_file is not None
        remaining = {f.relative_path for f in after_file.latest_revision.files}
        self.assertNotIn(weight.relative_path, remaining)
        self.assertIn("config.json", remaining)

        outcome = delete_incomplete_cache(self.cache)
        self.assertEqual(outcome.removed_count, 1)
        self.assertEqual(outcome.freed_bytes, 512)

        outcome = delete_cached_repo("org/demo-dataset", "dataset", self.cache)
        self.assertGreater(outcome.freed_bytes, 0)
        self.assertFalse(
            (self.cache / "datasets--org--demo-dataset").exists()
        )
        self.assertTrue((self.cache / "models--org--demo-model").exists())

        with self.assertRaises(ValueError):
            delete_cached_repo("org/missing", "model", self.cache)

    def test_scan_datasets_library_cache_metadata_files_and_warnings(self) -> None:
        datasets_dir = Path(self.tmp.name) / "datasets"
        first = _write_dataset_entry(
            datasets_dir,
            "json",
            "default-8d9335",
            "0.0.0",
            "a" * 40,
            files={
                "data-00000-of-00001.arrow": b"x" * 2048,
                "extra/state.json": b"{}",
            },
            metadata={
                "builder_name": "json",
                "dataset_name": "org/demo-json",
                "config_name": "default",
                "version": {"version_str": "0.0.0"},
                "splits": {
                    "train": {"num_examples": 100, "num_bytes": 2048},
                    "validation": {"num_examples": 20},
                },
            },
            mtime=1_700_000_500,
        )
        # Symlinked files inside an entry are ignored while counting sizes.
        outside = Path(self.tmp.name) / "outside.bin"
        outside.write_bytes(b"z" * 4096)
        os.symlink(outside, first / "linked.arrow")
        os.utime(first, (1_700_000_500, 1_700_000_500))
        second = _write_dataset_entry(
            datasets_dir,
            "parquet",
            "default-abc123",
            "1.2.0",
            "b" * 40,
            files={"data.arrow": b"y" * 4096},
            metadata={
                "builder_name": "parquet",
                "config_name": "default",
                "splits": {"test": {"num_examples": 7, "num_bytes": 12}},
            },
            mtime=1_700_000_900,
        )
        broken = datasets_dir / "csv" / "default-broken" / "0.0.0" / ("c" * 40)
        broken.mkdir(parents=True)
        (broken / "dataset_info.json").write_text("{not json", encoding="utf-8")
        (broken / "data.arrow").write_bytes(b"q" * 128)
        # Missing metadata is silent; the entry still falls back to its path.
        missing_meta = (
            datasets_dir / "text" / "default-missing" / "0.0.0" / ("d" * 40)
        )
        missing_meta.mkdir(parents=True)
        (missing_meta / "data.arrow").write_bytes(b"m" * 256)
        # Reserved and hidden directories are not dataset builders.
        (datasets_dir / "downloads" / "x").mkdir(parents=True)
        (datasets_dir / ".cache" / "x").mkdir(parents=True)

        snapshot = scan_hf_datasets_cache(datasets_dir)
        self.assertTrue(snapshot.exists)
        self.assertEqual(snapshot.entry_count, 4)
        self.assertEqual(snapshot.total_files, 8)
        self.assertEqual(len(snapshot.warnings), 1)
        self.assertIn("无法读取数据集缓存元数据", snapshot.warnings[0])
        self.assertIn("c" * 40, snapshot.warnings[0])
        self.assertEqual(
            [entry.size_bytes for entry in snapshot.entries],
            sorted((entry.size_bytes for entry in snapshot.entries), reverse=True),
        )
        first_entry = snapshot.find_entry(
            f"json/default-8d9335/0.0.0/{'a' * 40}"
        )
        self.assertIsNotNone(first_entry)
        assert first_entry is not None
        self.assertEqual(first_entry.builder_name, "json")
        self.assertEqual(first_entry.config_name, "default-8d9335")
        self.assertEqual(first_entry.config_label, "default")
        self.assertEqual(first_entry.dataset_name, "org/demo-json")
        self.assertEqual(first_entry.version, "0.0.0")
        self.assertEqual(first_entry.fingerprint, "a" * 40)
        self.assertEqual(first_entry.short_fingerprint, "a" * 10)
        self.assertEqual(first_entry.display_name, "org/demo-json / default")
        self.assertEqual(first_entry.file_count, 3)
        self.assertEqual(
            [file.relative_path for file in first_entry.files],
            ["data-00000-of-00001.arrow", "dataset_info.json", "extra/state.json"],
        )
        self.assertEqual(first_entry.size_bytes, 2048 + len((first / "dataset_info.json").read_bytes()) + 2)
        self.assertNotIn(
            "linked.arrow", [file.relative_path for file in first_entry.files]
        )
        self.assertEqual(
            [(split.name, split.num_examples, split.num_bytes) for split in first_entry.splits],
            [("train", 100, 2048), ("validation", 20, None)],
        )
        self.assertAlmostEqual(first_entry.last_modified, 1_700_000_500.0)
        second_entry = snapshot.find_entry(
            f"parquet/default-abc123/1.2.0/{'b' * 40}"
        )
        assert second_entry is not None
        self.assertEqual(second_entry.display_name, "parquet / default")
        self.assertEqual(second_entry.size_bytes, 4096 + len((second / "dataset_info.json").read_bytes()))
        missing_entry = snapshot.find_entry(
            f"text/default-missing/0.0.0/{'d' * 40}"
        )
        assert missing_entry is not None
        self.assertEqual(missing_entry.dataset_name, "")
        self.assertEqual(missing_entry.config_label, "")
        self.assertEqual(missing_entry.display_name, "text / default-missing")
        self.assertEqual(missing_entry.files[0].relative_path, "data.arrow")
        self.assertEqual(missing_entry.size_bytes, 256)
        self.assertEqual(missing_entry.splits, ())

        # scan_hf_cache auto-detects a sibling datasets directory and keeps
        # the Hub repo counts unchanged.
        combined = scan_hf_cache(self.cache)
        self.assertEqual(combined.repo_count, 2)
        self.assertEqual(combined.dataset_count, 1)
        self.assertEqual(combined.dataset_cache_count, 4)
        self.assertEqual(combined.dataset_cache_bytes, snapshot.total_bytes)
        self.assertEqual(combined.datasets.total_files, 8)
        missing = scan_hf_datasets_cache(Path(self.tmp.name) / "missing")
        self.assertFalse(missing.exists)
        self.assertEqual(missing.entries, ())

    def test_hf_datasets_cache_dir_resolution(self) -> None:
        base = Path(self.tmp.name)
        fake_home = base / "home"
        with mock.patch.object(Path, "home", return_value=fake_home):
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    hf_datasets_cache_dir(),
                    fake_home / ".cache" / "huggingface" / "datasets",
                )
            with mock.patch.dict(
                os.environ, {"XDG_CACHE_HOME": str(base / "xdg")}, clear=True
            ):
                self.assertEqual(
                    hf_datasets_cache_dir(),
                    base / "xdg" / "huggingface" / "datasets",
                )
            with mock.patch.dict(
                os.environ,
                {
                    "HF_HOME": str(base / "hfhome"),
                    "XDG_CACHE_HOME": str(base / "xdg"),
                },
                clear=True,
            ):
                self.assertEqual(
                    hf_datasets_cache_dir(), base / "hfhome" / "datasets"
                )
            with mock.patch.dict(
                os.environ,
                {
                    "HF_DATASETS_CACHE": str(base / "explicit"),
                    "HF_HOME": str(base / "hfhome"),
                },
                clear=True,
            ):
                self.assertEqual(
                    hf_datasets_cache_dir(), base / "explicit"
                )

    def test_delete_datasets_entry_file_and_prune_parents(self) -> None:
        datasets_dir = Path(self.tmp.name) / "datasets"
        first = _write_dataset_entry(
            datasets_dir,
            "json",
            "default-8d9335",
            "0.0.0",
            "a" * 40,
            files={"data.arrow": b"x" * 256, "nested/other.bin": b"y" * 64},
            metadata={"builder_name": "json", "config_name": "default"},
        )
        second = _write_dataset_entry(
            datasets_dir,
            "parquet",
            "default-abc",
            "0.0.0",
            "b" * 40,
            files={"data.arrow": b"z" * 512},
            metadata={"builder_name": "parquet"},
        )
        entry_id = f"json/default-8d9335/0.0.0/{'a' * 40}"
        outcome = delete_cached_dataset_file(
            entry_id, "nested/other.bin", datasets_dir
        )
        self.assertEqual(outcome.freed_bytes, 64)
        self.assertEqual(outcome.removed_count, 1)
        self.assertIn("已删除数据集缓存文件", outcome.message)
        self.assertFalse((first / "nested" / "other.bin").exists())
        self.assertTrue((first / "data.arrow").exists())

        remaining_before = scan_hf_datasets_cache(datasets_dir).find_entry(entry_id)
        assert remaining_before is not None
        outcome = delete_cached_dataset_entry(entry_id, datasets_dir)
        self.assertEqual(outcome.removed_count, 1)
        self.assertEqual(
            outcome.freed_bytes,
            remaining_before.size_bytes,
        )
        self.assertIn("已删除 datasets 缓存项", outcome.message)
        self.assertFalse(first.parent.parent.parent.exists())
        # The sibling builder and the datasets root stay intact.
        self.assertTrue((second / "data.arrow").exists())
        self.assertTrue(datasets_dir.is_dir())

        last_id = f"parquet/default-abc/0.0.0/{'b' * 40}"
        delete_cached_dataset_entry(last_id, datasets_dir)
        self.assertEqual(list(datasets_dir.iterdir()), [])
        self.assertTrue(datasets_dir.is_dir())
        with self.assertRaises(ValueError):
            delete_cached_dataset_entry(entry_id, datasets_dir)

    def test_delete_datasets_rejects_invalid_symlink_and_outside_paths(self) -> None:
        datasets_dir = Path(self.tmp.name) / "datasets"
        entry = _write_dataset_entry(
            datasets_dir,
            "json",
            "default-8d9335",
            "0.0.0",
            "a" * 40,
            files={"data.arrow": b"x" * 128},
            metadata={"builder_name": "json"},
        )
        entry_id = f"json/default-8d9335/0.0.0/{'a' * 40}"
        outside = Path(self.tmp.name) / "outside"
        outside.write_bytes(b"keep")
        outside_dir = Path(self.tmp.name) / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "victim.txt").write_bytes(b"victim")

        invalid_ids = [
            "",
            "../outside",
            str(entry),
            "json/default-8d9335/0.0.0",
            f"{entry_id}/extra",
            f"json/../0.0.0/{'a' * 40}",
        ]
        for bad_id in invalid_ids:
            with self.subTest(entry_id=bad_id):
                with self.assertRaises(ValueError):
                    delete_cached_dataset_entry(bad_id, datasets_dir)

        # A symlinked file inside an entry must not be deleted or followed.
        link = entry / "linked.arrow"
        os.symlink(outside, link)
        for bad_path in (
            "linked.arrow",
            "../outside",
            "../../../outside",
            str(outside),
            "",
        ):
            with self.subTest(file_path=bad_path):
                with self.assertRaises(ValueError):
                    delete_cached_dataset_file(entry_id, bad_path, datasets_dir)
        self.assertTrue(outside.exists())
        self.assertTrue(link.is_symlink())

        # A symlinked entry directory is rejected and its target is untouched.
        config_dir = datasets_dir / "csv" / "default-link"
        (config_dir / "0.0.0").mkdir(parents=True)
        linked_entry = config_dir / "0.0.0" / ("d" * 40)
        os.symlink(outside_dir, linked_entry, target_is_directory=True)
        with self.assertRaises(ValueError):
            delete_cached_dataset_entry(
                f"csv/default-link/0.0.0/{'d' * 40}", datasets_dir
            )
        self.assertTrue((outside_dir / "victim.txt").exists())

        # A symlink in a parent path component is also rejected.
        config_link = datasets_dir / "csv" / "default-parent-link"
        os.symlink(outside_dir, config_link, target_is_directory=True)
        with self.assertRaises(ValueError):
            delete_cached_dataset_entry(
                f"csv/default-parent-link/0.0.0/{'e' * 40}", datasets_dir
            )

        # Deleting an entry containing a symlink removes the link, not target.
        delete_cached_dataset_entry(entry_id, datasets_dir)
        self.assertFalse(entry.exists())
        self.assertTrue(outside.exists())

        with self.assertRaises(ValueError):
            delete_cached_dataset_entry(entry_id, Path(self.tmp.name) / "missing")
        with self.assertRaises(ValueError):
            delete_cached_dataset_file(entry_id, "data.arrow", datasets_dir)

    def test_delete_repo_rejects_outside_cache_paths(self) -> None:
        for repo in scan_hf_cache(self.cache).repos:
            if repo.repo_id == "org/demo-dataset":
                break
        # A stale object pointing outside the cache must never be accepted.
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        with self.assertRaises(ValueError):
            from ai_monitor.hf_cache_monitor import _assert_repo_dir_allowed
            _assert_repo_dir_allowed(outside, self.cache.resolve())

    def test_format_helpers_patterns_and_tokens(self) -> None:
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1024), "1.0 KB")
        self.assertEqual(format_bytes(5 * 1024**3), "5.00 GB")
        self.assertEqual(split_card_size(0), ("0", "MB"))
        self.assertEqual(split_card_size(2 * 1024**2), ("2.0", "MB"))
        self.assertEqual(split_card_size(3 * 1024**3), ("3.0", "GB"))
        self.assertEqual(format_timestamp(None), "—")

        self.assertIsNone(normalize_patterns(""))
        self.assertIsNone(normalize_patterns(" , ; "))
        self.assertEqual(
            normalize_patterns("*.safetensors, *.json;*.txt *.json"),
            ["*.safetensors", "*.json", "*.txt"],
        )
        with mock.patch.dict(
            os.environ, {"HF_TOKEN": "env-token", "HUGGING_FACE_HUB_TOKEN": ""}, clear=False
        ):
            self.assertEqual(resolve_hf_token(None), "env-token")
            self.assertEqual(resolve_hf_token(" explicit "), "explicit")
        with mock.patch.dict(
            os.environ, {"HF_TOKEN": "", "HUGGING_FACE_HUB_TOKEN": ""}, clear=False
        ):
            self.assertIsNone(resolve_hf_token(None))

    def test_search_online_maps_results_and_tags(self) -> None:
        class FakeApi:
            def __init__(self):
                self.calls: list[tuple[str, dict]] = []

            def list_models(self, **kwargs):
                self.calls.append(("models", kwargs))
                return [
                    SimpleNamespace(
                        id="org/small-model", author="org", downloads=10, likes=1,
                        pipeline_tag="text-generation",
                        tags=["transformers", "license:mit", "task_categories:text-generation"],
                        last_modified="2026-01-02T03:04:05+00:00", gated=False,
                        private=False, used_storage=1048576,
                    )
                ]

            def list_datasets(self, **kwargs):
                self.calls.append(("datasets", kwargs))
                return [
                    SimpleNamespace(
                        id="org/big-dataset", author="", downloads=50, likes=4,
                        tags=["task_categories:question-answering", "language:zh", "format:json"],
                        last_modified="2026-02-03T00:00:00+00:00", gated="manual",
                        private=True, used_storage=987654,
                    )
                ]

        api = FakeApi()
        results = search_hf_online("demo", "all", limit=5, token="t", api=api)
        self.assertEqual([repo.repo_id for repo in results], ["org/big-dataset", "org/small-model"])
        dataset = results[0]
        self.assertEqual(dataset.repo_type, "dataset")
        self.assertEqual(dataset.type_label, "数据集")
        self.assertEqual(dataset.author, "org")
        self.assertTrue(dataset.gated)
        self.assertTrue(dataset.private)
        self.assertEqual(dataset.downloads, 50)
        self.assertEqual(dataset.size_bytes, 987654)
        self.assertEqual(results[1].size_bytes, 1048576)
        self.assertIsNotNone(dataset.last_modified)
        self.assertEqual(repo_tag_summary(dataset), "question-answering · zh · json")
        self.assertEqual(repo_tag_summary(results[1]), "text-generation")
        self.assertEqual(api.calls[0][0], "models")
        self.assertEqual(api.calls[0][1]["search"], "demo")
        self.assertEqual(api.calls[0][1]["sort"], "downloads")

        only_models = search_hf_online("", "model", api=api)
        self.assertEqual([repo.repo_id for repo in only_models], ["org/small-model"])

    def test_search_online_task_filter(self) -> None:
        class FakeApi:
            def __init__(self):
                self.calls: list[tuple[str, dict]] = []

            def list_models(self, **kwargs):
                self.calls.append(("models", kwargs))
                return [
                    SimpleNamespace(
                        id="org/gen-model", author="org", downloads=30,
                        likes=2, pipeline_tag="text-generation",
                        tags=["transformers"], last_modified=None,
                        gated=False, private=False,
                        safetensors={
                            "parameters": {"BF16": 1000, "F32": 10},
                            "total": 1010,
                        },
                    ),
                    SimpleNamespace(
                        id="org/gguf-model", author="org", downloads=25,
                        likes=1, pipeline_tag="text-generation",
                        tags=["gguf"], last_modified=None,
                        gated=False, private=False,
                        gguf={"totalFileSize": 8192},
                    ),
                    SimpleNamespace(
                        id="org/vision-model", author="org", downloads=60,
                        likes=3, pipeline_tag="image-classification",
                        tags=["transformers"], last_modified=None,
                        gated=False, private=False,
                    ),
                ]

            def list_datasets(self, **kwargs):
                self.calls.append(("datasets", kwargs))
                return [
                    SimpleNamespace(
                        id="org/qa-dataset", author="org", downloads=40,
                        likes=1,
                        tags=["task_categories:question-answering"],
                        last_modified=None, gated=False, private=False,
                    ),
                    SimpleNamespace(
                        id="org/gen-dataset", author="org", downloads=20,
                        likes=1,
                        tags=["task_categories:text-generation"],
                        last_modified=None, gated=False, private=False,
                        main_size=4096,
                    ),
                ]

        api = FakeApi()
        results = search_hf_online(
            "demo", "all", task="text-generation", limit=7, api=api
        )
        self.assertEqual(
            [repo.repo_id for repo in results],
            ["org/gen-model", "org/gguf-model", "org/gen-dataset"],
        )
        self.assertEqual(results[0].size_bytes, 2040)
        self.assertTrue(results[0].size_estimated)
        self.assertEqual(results[1].size_bytes, 8192)
        self.assertTrue(results[1].size_estimated)
        self.assertEqual(results[2].size_bytes, 4096)
        self.assertFalse(results[2].size_estimated)
        models_call = dict(api.calls)["models"]
        datasets_call = dict(api.calls)["datasets"]
        self.assertEqual(models_call["pipeline_tag"], "text-generation")
        self.assertEqual(models_call["task_categories"] if "task_categories" in models_call else None, None)
        self.assertEqual(models_call["limit"], 7)
        self.assertEqual(datasets_call["task_categories"], "text-generation")
        self.assertNotIn("pipeline_tag", datasets_call)
        # No task filter means no extra API-side task restriction.
        untasked = search_hf_online("", "model", api=api)
        self.assertEqual(len(untasked), 3)
        self.assertNotIn("pipeline_tag", api.calls[-1][1])

    def test_describe_errors(self) -> None:
        class GatedRepoError(Exception):
            pass

        class RepositoryNotFoundError(Exception):
            pass

        self.assertIn("受限仓库", describe_hf_error(GatedRepoError()))
        self.assertIn("仓库不存在", describe_hf_error(RepositoryNotFoundError()))
        self.assertEqual(
            hf_repo_url("org/small-model", "model"),
            "https://huggingface.co/org/small-model",
        )
        self.assertEqual(
            hf_repo_url("org/big-dataset", "dataset"),
            "https://huggingface.co/datasets/org/big-dataset",
        )
        self.assertEqual(hf_repo_url("", "model"), "")

    def test_download_plan_progress_and_cancel(self) -> None:
        calls: list[dict] = []
        events: list = []

        def fake_snapshot_download(repo_id, **kwargs):
            calls.append(kwargs)
            if kwargs.get("dry_run"):
                sink = kwargs["tqdm_class"](total=2, desc="Fetching 2 files")
                sink.update(1)
                sink.update(1)
                sink.close()
                return [
                    SimpleNamespace(will_download=True, file_size=100),
                    SimpleNamespace(will_download=True, file_size=200),
                ]
            cls = kwargs["tqdm_class"]
            transfer = cls(
                name="huggingface_hub.snapshot_download.transfer",
                desc="Downloading bytes", unit="B", total=0,
            )
            reconstruct = cls(
                name="huggingface_hub.snapshot_download",
                desc="Reconstructing (incomplete total...)",
                unit="B", total=0,
            )
            files = cls(desc="Fetching 2 files", total=2)
            reconstruct.update(100)
            transfer.update(100)
            files.update(1)
            reconstruct.update(200)
            transfer.update(200)
            files.update(1)
            for bar in (reconstruct, transfer, files):
                bar.close()
            return "/tmp/fake-cache/snapshots/abc"

        with mock.patch("huggingface_hub.snapshot_download", side_effect=fake_snapshot_download):
            result = download_hf_repo(
                "org/demo",
                cache_dir=self.cache,
                allow_patterns="*.bin, *.json",
                progress_cb=events.append,
            )
        self.assertEqual(result.path, "/tmp/fake-cache/snapshots/abc")
        self.assertEqual(result.files_total, 2)
        self.assertEqual(result.files_needed, 2)
        self.assertEqual(result.bytes_needed, 300)
        self.assertTrue(calls[0]["dry_run"])
        self.assertEqual(calls[0]["allow_patterns"], ["*.bin", "*.json"])
        self.assertEqual(calls[1]["allow_patterns"], ["*.bin", "*.json"])
        self.assertFalse(calls[1].get("dry_run", False))
        self.assertEqual(events[0].phase, "planning")
        self.assertIsNone(events[0].percent)
        self.assertEqual(events[-1].percent, 100)
        self.assertEqual(events[-1].files_done, 2)
        self.assertEqual(events[-1].bytes_done, 300)
        self.assertTrue(any(p.phase == "downloading" and p.bytes_done == 100 for p in events))

    def test_download_cancel_before_actual_transfer(self) -> None:
        cancel = threading.Event()
        calls: list[dict] = []

        def fake_snapshot_download(repo_id, **kwargs):
            calls.append(kwargs)
            if kwargs.get("dry_run"):
                return [SimpleNamespace(will_download=True, file_size=10)]
            raise AssertionError("actual download should not run")

        def on_progress(progress):
            if progress.phase == "planning":
                cancel.set()

        with mock.patch("huggingface_hub.snapshot_download", side_effect=fake_snapshot_download):
            with self.assertRaises(DownloadCancelled):
                download_hf_repo(
                    "org/demo", cache_dir=self.cache, progress_cb=on_progress,
                    cancel_event=cancel,
                )
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["dry_run"])


if __name__ == "__main__":
    unittest.main()
