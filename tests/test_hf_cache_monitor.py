"""Tests for the HuggingFace cache monitor backend."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ai_monitor.hf_cache_monitor import (
    DownloadCancelled, OnlineRepo, delete_cached_file, delete_cached_repo,
    delete_incomplete_cache, describe_hf_error, download_hf_repo, format_bytes,
    format_timestamp, hf_repo_url, normalize_patterns, repo_tag_summary,
    resolve_hf_token, scan_hf_cache, search_hf_online, split_card_size,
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
