"""HuggingFace Hub cache inspection, deletion, search and download helpers.

All cache operations are local and read-only unless the user explicitly asks to
delete cached data.  Network operations use ``huggingface_hub`` and respect the
standard ``HF_TOKEN`` / ``HF_HOME`` / ``HF_HUB_CACHE`` environment variables.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

REPO_TYPE_LABELS = {
    "model": "模型",
    "dataset": "数据集",
    "space": "Space",
    "kernel": "Kernel",
}

REPO_TYPE_AVATARS = {
    "model": "M",
    "dataset": "D",
    "space": "S",
    "kernel": "K",
}

SEARCH_EXPAND_MODELS = [
    "author", "downloads", "gated", "gguf", "lastModified", "likes",
    "pipeline_tag", "private", "safetensors", "tags",
]
SEARCH_EXPAND_DATASETS = [
    "author", "downloads", "gated", "lastModified", "likes", "mainSize",
    "private", "tags",
]

# Bytes per parameter for safetensors dtype names reported by the Hub.
_DTYPE_BYTES = {
    "F64": 8, "I64": 8, "U64": 8,
    "F32": 4, "I32": 4, "U32": 4,
    "F16": 2, "BF16": 2, "I16": 2, "U16": 2,
    "F8_E4M3": 1, "F8_E5M2": 1, "I8": 1, "U8": 1, "BOOL": 1,
}


def repo_type_label(repo_type: str) -> str:
    return REPO_TYPE_LABELS.get(repo_type, repo_type or "仓库")


def format_bytes(size: int | float) -> str:
    """Human-readable binary byte size."""
    value = float(max(0, size or 0))
    if value >= 1024**4:
        return f"{value / 1024**4:.2f} TB"
    if value >= 1024**3:
        return f"{value / 1024**3:.2f} GB"
    if value >= 1024**2:
        return f"{value / 1024**2:.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.1f} KB"
    return f"{int(value)} B"


def split_card_size(size: int) -> tuple[str, str]:
    """Value/unit pair for the compact metric cards."""
    value = max(0, int(size or 0))
    if value >= 1024**3:
        return f"{value / 1024**3:.1f}", "GB"
    if value >= 1024**2:
        return f"{value / 1024**2:.1f}", "MB"
    if value == 0:
        return "0", "MB"
    return f"{value / 1024:.1f}", "KB"


def format_timestamp(timestamp: float | None, *, with_time: bool = True) -> str:
    if timestamp is None:
        return "—"
    try:
        moment = datetime.fromtimestamp(float(timestamp))
    except (OverflowError, OSError, TypeError, ValueError):
        return "—"
    return moment.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def hf_repo_url(repo_id: str, repo_type: str = "model") -> str:
    """Canonical HuggingFace Hub page URL for a model or dataset repo."""
    cleaned = (repo_id or "").strip().strip("/")
    if not cleaned:
        return ""
    prefix = "datasets/" if repo_type == "dataset" else ""
    return f"https://huggingface.co/{prefix}{cleaned}"


def _expand_hf_path(value: str) -> Path:
    # huggingface_hub expands both ~ and environment variables in HF_* paths
    # (including %VAR% on Windows).  Keep that behaviour without importing the
    # optional download dependency just to resolve a directory.
    return Path(os.path.expandvars(str(value))).expanduser()


def hf_cache_dir() -> Path:
    """Resolve the default HuggingFace Hub cache directory.

    Resolution order mirrors ``huggingface_hub``: explicit Hub cache env vars,
    then ``HF_HOME/hub``, then the XDG-style ``~/.cache/huggingface/hub``
    fallback.  ``os.path.expanduser`` resolves ``~`` to ``%USERPROFILE%`` on
    Windows, which is also where huggingface_hub stores its default cache.
    """
    env_cache = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if env_cache:
        return _expand_hf_path(env_cache)
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return _expand_hf_path(hf_home) / "hub"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        return _expand_hf_path(xdg_cache) / "huggingface" / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def hf_datasets_cache_dir() -> Path:
    """Resolve the default HuggingFace datasets library cache directory.

    Mirrors the datasets library: explicit ``HF_DATASETS_CACHE``, then
    ``HF_HOME/datasets``, then the XDG cache fallback, then
    ``~/.cache/huggingface/datasets``.
    """
    env_cache = os.environ.get("HF_DATASETS_CACHE")
    if env_cache:
        return _expand_hf_path(env_cache)
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return _expand_hf_path(hf_home) / "datasets"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        return _expand_hf_path(xdg_cache) / "huggingface" / "datasets"
    return Path.home() / ".cache" / "huggingface" / "datasets"


def resolve_hf_token(token: str | None = None) -> str | None:
    """Return an explicit token, else HF_TOKEN / HUGGING_FACE_HUB_TOKEN."""
    explicit = (token or "").strip()
    if explicit:
        return explicit
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


@dataclass(frozen=True)
class CachedFile:
    relative_path: str
    size_bytes: int


@dataclass(frozen=True)
class CachedRevision:
    commit_hash: str
    refs: tuple[str, ...]
    size_bytes: int
    last_modified: float
    files: tuple[CachedFile, ...]

    @property
    def short_hash(self) -> str:
        return self.commit_hash[:8]

    @property
    def refs_text(self) -> str:
        return ", ".join(self.refs) if self.refs else "未标记分支"


@dataclass(frozen=True)
class CachedRepo:
    repo_id: str
    repo_type: str
    repo_path: Path
    size_bytes: int
    file_count: int
    revisions: tuple[CachedRevision, ...]
    last_modified: float
    last_accessed: float

    @property
    def key(self) -> tuple[str, str]:
        return (self.repo_type, self.repo_id.lower())

    @property
    def type_label(self) -> str:
        return repo_type_label(self.repo_type)

    @property
    def avatar(self) -> str:
        return REPO_TYPE_AVATARS.get(self.repo_type, "H")

    @property
    def latest_revision(self) -> CachedRevision | None:
        return self.revisions[0] if self.revisions else None


@dataclass(frozen=True)
class IncompleteFile:
    path: str
    size_bytes: int


@dataclass(frozen=True)
class DatasetSplit:
    name: str
    num_examples: int | None = None
    num_bytes: int | None = None


@dataclass(frozen=True)
class CachedDatasetEntry:
    """One processed Arrow cache entry under ``datasets/``.

    Layout: ``<builder>/<config-hash>/<version>/<fingerprint>/``.
    """

    entry_id: str
    builder_name: str
    config_name: str
    version: str
    fingerprint: str
    dataset_name: str
    config_label: str
    cache_path: Path
    size_bytes: int
    file_count: int
    files: tuple[CachedFile, ...]
    splits: tuple[DatasetSplit, ...]
    last_modified: float

    @property
    def display_name(self) -> str:
        dataset = self.dataset_name or self.builder_name or "dataset"
        config = self.config_label or self.config_name
        return f"{dataset} / {config}" if config else dataset

    @property
    def short_fingerprint(self) -> str:
        return self.fingerprint[:10] if self.fingerprint else "—"


@dataclass(frozen=True)
class DatasetsCacheSnapshot:
    cache_dir: Path
    entries: tuple[CachedDatasetEntry, ...]
    total_bytes: int
    warnings: tuple[str, ...]
    exists: bool
    scanned_at: float

    @property
    def entry_count(self) -> int:
        return len(self.entries)

    @property
    def total_files(self) -> int:
        return sum(entry.file_count for entry in self.entries)

    def find_entry(self, entry_id: str) -> CachedDatasetEntry | None:
        return next(
            (entry for entry in self.entries if entry.entry_id == entry_id),
            None,
        )


@dataclass(frozen=True)
class HFCacheSnapshot:
    cache_dir: Path
    repos: tuple[CachedRepo, ...]
    total_bytes: int
    incomplete_files: tuple[IncompleteFile, ...]
    warnings: tuple[str, ...]
    exists: bool
    scanned_at: float
    datasets: DatasetsCacheSnapshot | None = None

    @property
    def repo_count(self) -> int:
        return len(self.repos)

    @property
    def model_count(self) -> int:
        return sum(1 for repo in self.repos if repo.repo_type == "model")

    @property
    def dataset_count(self) -> int:
        return sum(1 for repo in self.repos if repo.repo_type == "dataset")

    @property
    def dataset_cache_count(self) -> int:
        return self.datasets.entry_count if self.datasets is not None else 0

    @property
    def dataset_cache_bytes(self) -> int:
        return self.datasets.total_bytes if self.datasets is not None else 0

    @property
    def incomplete_bytes(self) -> int:
        return sum(item.size_bytes for item in self.incomplete_files)

    def cached_keys(self) -> set[tuple[str, str]]:
        return {repo.key for repo in self.repos}

    def find_repo(self, repo_id: str, repo_type: str = "model") -> CachedRepo | None:
        key = (repo_type, repo_id.lower())
        return next((repo for repo in self.repos if repo.key == key), None)


@dataclass(frozen=True)
class DeleteOutcome:
    freed_bytes: int
    removed_count: int
    message: str


def _raw_cache_dir(cache_dir: str | Path | None) -> Path:
    if cache_dir is None:
        return hf_cache_dir()
    return Path(cache_dir).expanduser()


def _raw_datasets_dir(datasets_dir: str | Path | None) -> Path:
    if datasets_dir is None:
        return hf_datasets_cache_dir()
    return Path(datasets_dir).expanduser()


_DATASETS_RESERVED_DIRS = {"downloads", "extracted"}


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _read_dataset_info(
    entry_path: Path,
    entry_id: str,
    warnings: list[str],
) -> tuple[str, str, tuple[DatasetSplit, ...]]:
    info_path = entry_path / "dataset_info.json"
    metadata_error = (
        f"无法读取数据集缓存元数据：{entry_id}/dataset_info.json"
    )
    try:
        if info_path.is_symlink() or not info_path.is_file():
            return "", "", ()
        if info_path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("metadata too large")
        payload = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        warnings.append(metadata_error)
        return "", "", ()
    if not isinstance(payload, dict):
        warnings.append(metadata_error)
        return "", "", ()
    dataset_name = str(
        payload.get("dataset_name") or payload.get("builder_name") or ""
    ).strip()
    config_label = str(payload.get("config_name") or "").strip()
    splits: list[DatasetSplit] = []
    raw_splits = payload.get("splits")
    if isinstance(raw_splits, dict):
        for name, raw in raw_splits.items():
            split_name = str(name).strip()
            if not split_name:
                continue
            if isinstance(raw, dict):
                examples = _optional_int(raw.get("num_examples"))
                num_bytes = _optional_int(raw.get("num_bytes"))
            else:
                examples = None
                num_bytes = None
            splits.append(DatasetSplit(split_name, examples, num_bytes))
    splits.sort(key=lambda split: split.name.lower())
    return dataset_name, config_label, tuple(splits)


def _collect_dataset_files(
    entry_path: Path,
) -> tuple[tuple[CachedFile, ...], int, float]:
    files: list[CachedFile] = []
    total = 0
    try:
        latest = float(entry_path.stat().st_mtime)
    except OSError:
        latest = 0.0
    for current, dirs, names in os.walk(entry_path, topdown=True, followlinks=False):
        current_path = Path(current)
        dirs[:] = [
            name for name in dirs
            if not (current_path / name).is_symlink()
        ]
        for name in names:
            file_path = current_path / name
            try:
                if file_path.is_symlink():
                    continue
                file_stat = file_path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(file_stat.st_mode):
                continue
            size = int(file_stat.st_size)
            files.append(
                CachedFile(file_path.relative_to(entry_path).as_posix(), size)
            )
            total += size
            if file_stat.st_mtime > latest:
                latest = float(file_stat.st_mtime)
    files.sort(key=lambda item: (-item.size_bytes, item.relative_path))
    return tuple(files), total, latest


def scan_hf_datasets_cache(
    datasets_dir: str | Path | None = None,
) -> DatasetsCacheSnapshot:
    """Scan the local HuggingFace ``datasets`` library Arrow cache.

    Expected layout:
    ``<builder>/<config-name>-<hash>/<version>/<fingerprint>/dataset_info.json``
    plus Arrow files.  Only regular files are counted; symlinks are ignored.
    """
    root = _raw_datasets_dir(datasets_dir)
    started = time.time()
    if not root.exists() or not root.is_dir():
        return DatasetsCacheSnapshot(
            cache_dir=root,
            entries=(),
            total_bytes=0,
            warnings=(),
            exists=False,
            scanned_at=started,
        )
    warnings: list[str] = []
    entries: list[CachedDatasetEntry] = []
    try:
        builders = sorted(root.iterdir(), key=lambda path: path.name.lower())
    except OSError:
        return DatasetsCacheSnapshot(
            cache_dir=root,
            entries=(),
            total_bytes=0,
            warnings=(f"无法读取 datasets 缓存目录：{root}",),
            exists=True,
            scanned_at=time.time(),
        )
    for builder_path in builders:
        if (
            builder_path.name.startswith(".")
            or builder_path.name in _DATASETS_RESERVED_DIRS
            or builder_path.is_symlink()
            or not builder_path.is_dir()
        ):
            continue
        try:
            config_dirs = sorted(
                builder_path.iterdir(), key=lambda path: path.name.lower()
            )
        except OSError:
            if len(warnings) < 8:
                warnings.append(
                    f"无法读取 datasets 缓存目录：{builder_path}"
                )
            continue
        for config_dir in config_dirs:
            if (
                config_dir.name.startswith(".")
                or config_dir.is_symlink()
                or not config_dir.is_dir()
            ):
                continue
            try:
                version_dirs = sorted(
                    config_dir.iterdir(), key=lambda path: path.name.lower()
                )
            except OSError:
                if len(warnings) < 8:
                    warnings.append(
                        f"无法读取 datasets 缓存目录：{config_dir}"
                    )
                continue
            for version_dir in version_dirs:
                if (
                    version_dir.name.startswith(".")
                    or version_dir.is_symlink()
                    or not version_dir.is_dir()
                ):
                    continue
                try:
                    entry_dirs = sorted(
                        version_dir.iterdir(), key=lambda path: path.name.lower()
                    )
                except OSError:
                    if len(warnings) < 8:
                        warnings.append(
                            f"无法读取 datasets 缓存目录：{version_dir}"
                        )
                    continue
                for entry_path in entry_dirs:
                    if (
                        entry_path.name.startswith(".")
                        or entry_path.is_symlink()
                        or not entry_path.is_dir()
                    ):
                        continue
                    entry_id = entry_path.relative_to(root).as_posix()
                    dataset_name, config_label, splits = _read_dataset_info(
                        entry_path, entry_id, warnings
                    )
                    files, size_bytes, last_modified = _collect_dataset_files(
                        entry_path
                    )
                    entries.append(
                        CachedDatasetEntry(
                            entry_id=entry_id,
                            builder_name=builder_path.name,
                            config_name=config_dir.name,
                            version=version_dir.name,
                            fingerprint=entry_path.name,
                            dataset_name=dataset_name,
                            config_label=config_label,
                            cache_path=entry_path,
                            size_bytes=size_bytes,
                            file_count=len(files),
                            files=files,
                            splits=splits,
                            last_modified=last_modified,
                        )
                    )
    entries.sort(key=lambda entry: (-entry.size_bytes, entry.entry_id.lower()))
    return DatasetsCacheSnapshot(
        cache_dir=root,
        entries=tuple(entries),
        total_bytes=sum(entry.size_bytes for entry in entries),
        warnings=tuple(warnings[:8]),
        exists=True,
        scanned_at=time.time(),
    )


def _validate_dataset_entry_id(entry_id: str) -> tuple[str, ...]:
    raw = str(entry_id or "").strip()
    invalid = f"无效的数据集缓存项：{entry_id}"
    if not raw or "\\" in raw or "\x00" in raw:
        raise ValueError(invalid)
    path = Path(raw)
    if path.is_absolute():
        raise ValueError(invalid)
    parts = path.parts
    if (
        len(parts) != 4
        or any(
            part in ("", ".", "..")
            or ":" in part
            or part.startswith("~")
            for part in parts
        )
    ):
        raise ValueError(invalid)
    return parts


def _assert_dataset_entry_dir_allowed(
    entry_path: Path, datasets_root: Path
) -> Path:
    root = datasets_root.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"datasets 缓存目录不存在：{datasets_root}")
    candidate = entry_path if entry_path.is_absolute() else root / entry_path
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        raise ValueError(
            f"拒绝删除数据集缓存目录之外的路径：{entry_path}"
        ) from None
    if len(relative.parts) != 4 or any(
        part in ("", ".", "..") for part in relative.parts
    ):
        raise ValueError(f"拒绝删除非标准数据集缓存路径：{entry_path}")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"拒绝删除符号链接路径：{current}")
    resolved = current.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError(
            f"拒绝删除数据集缓存目录之外的路径：{entry_path}"
        )
    if len(resolved.relative_to(root).parts) != 4:
        raise ValueError(f"拒绝删除非标准数据集缓存路径：{entry_path}")
    if not current.is_dir():
        raise ValueError(f"未找到数据集缓存项：{entry_path}")
    return current


def _dataset_entry_dir(root: Path, entry_id: str) -> Path:
    parts = _validate_dataset_entry_id(entry_id)
    resolved_root = root.expanduser().resolve()
    if not resolved_root.is_dir():
        raise ValueError(f"datasets 缓存目录不存在：{root}")
    return _assert_dataset_entry_dir_allowed(
        Path(*parts), resolved_root
    )


def _validate_dataset_file_path(relative_path: str) -> tuple[str, ...]:
    raw = str(relative_path or "").strip()
    invalid = f"无效的数据集缓存文件路径：{relative_path}"
    if not raw or "\\" in raw or "\x00" in raw:
        raise ValueError(invalid)
    path = Path(raw)
    if path.is_absolute():
        raise ValueError(invalid)
    parts = path.parts
    if (
        not parts
        or any(
            part in ("", ".", "..")
            or ":" in part
            or part.startswith("~")
            for part in parts
        )
    ):
        raise ValueError(invalid)
    return parts


def _assert_dataset_file_allowed(
    entry_path: Path, relative_path: str
) -> Path:
    parts = _validate_dataset_file_path(relative_path)
    entry_resolved = entry_path.resolve()
    current = entry_resolved
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"拒绝删除符号链接路径：{current}")
    resolved = current.resolve()
    if resolved == entry_resolved or not resolved.is_relative_to(entry_resolved):
        raise ValueError(
            f"拒绝删除数据集缓存项之外的路径：{current}"
        )
    if not current.is_file():
        raise ValueError(f"未找到数据集缓存文件：{relative_path}")
    return current


def _prune_empty_dataset_parents(entry_path: Path, datasets_root: Path) -> None:
    root = datasets_root.expanduser().resolve()
    parent = entry_path.parent
    while parent != root and parent.is_relative_to(root):
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def delete_cached_dataset_entry(
    entry_id: str,
    datasets_dir: str | Path | None = None,
) -> DeleteOutcome:
    """Delete one processed Arrow cache entry under ``datasets/``."""
    root = _raw_datasets_dir(datasets_dir)
    entry_path = _dataset_entry_dir(root, entry_id)
    _files, freed, _last_modified = _collect_dataset_files(entry_path)
    shutil.rmtree(entry_path, ignore_errors=False)
    _prune_empty_dataset_parents(entry_path, root)
    return DeleteOutcome(
        freed_bytes=int(freed),
        removed_count=1,
        message=f"已删除 datasets 缓存项 {entry_id}，释放 {format_bytes(freed)}",
    )


def delete_cached_dataset_file(
    entry_id: str,
    relative_path: str,
    datasets_dir: str | Path | None = None,
) -> DeleteOutcome:
    """Delete one file from a processed Arrow cache entry."""
    root = _raw_datasets_dir(datasets_dir)
    entry_path = _dataset_entry_dir(root, entry_id)
    target = _assert_dataset_file_allowed(entry_path, relative_path)
    freed = int(target.lstat().st_size)
    target.unlink()
    return DeleteOutcome(
        freed_bytes=freed,
        removed_count=1,
        message=(
            f"已删除数据集缓存文件 {relative_path}，释放 {format_bytes(freed)}"
        ),
    )


def _scan_raw(cache_dir: str | Path | None = None):
    from huggingface_hub import scan_cache_dir

    return scan_cache_dir(cache_dir=_raw_cache_dir(cache_dir))


def scan_hf_cache(
    cache_dir: str | Path | None = None,
    datasets_dir: str | Path | None = None,
) -> HFCacheSnapshot:
    """Scan the local HuggingFace Hub and datasets library caches."""
    cache_path = _raw_cache_dir(cache_dir)
    if datasets_dir is None:
        datasets_path = (
            hf_datasets_cache_dir()
            if cache_dir is None
            else cache_path.parent / "datasets"
        )
    else:
        datasets_path = Path(datasets_dir).expanduser()
    datasets_snapshot = scan_hf_datasets_cache(datasets_path)
    started = time.time()
    if not cache_path.exists() or not cache_path.is_dir():
        return HFCacheSnapshot(
            cache_dir=cache_path,
            repos=(),
            total_bytes=0,
            incomplete_files=(),
            warnings=(),
            exists=False,
            scanned_at=started,
            datasets=datasets_snapshot,
        )
    try:
        info = _scan_raw(cache_path)
    except Exception as exc:
        if type(exc).__name__ == "CacheNotFound" or isinstance(exc, FileNotFoundError):
            return HFCacheSnapshot(
                cache_dir=cache_path,
                repos=(),
                total_bytes=0,
                incomplete_files=(),
                warnings=(),
                exists=False,
                scanned_at=started,
                datasets=datasets_snapshot,
            )
        raise

    resolved_dir = Path(info.cache_dir) if getattr(info, "cache_dir", None) else cache_path
    repos: list[CachedRepo] = []
    for raw_repo in info.repos:
        revisions: list[CachedRevision] = []
        raw_revisions = sorted(
            raw_repo.revisions,
            key=lambda rev: float(getattr(rev, "last_modified", 0.0) or 0.0),
            reverse=True,
        )
        for raw_rev in raw_revisions:
            snapshot_path = Path(raw_rev.snapshot_path)
            files: list[CachedFile] = []
            for raw_file in raw_rev.files:
                try:
                    relative = Path(raw_file.file_path).relative_to(snapshot_path).as_posix()
                except (ValueError, AttributeError):
                    relative = str(getattr(raw_file, "file_name", "") or "")
                files.append(CachedFile(relative, int(getattr(raw_file, "size_on_disk", 0) or 0)))
            files.sort(key=lambda item: (-item.size_bytes, item.relative_path))
            revisions.append(
                CachedRevision(
                    commit_hash=str(raw_rev.commit_hash),
                    refs=tuple(sorted(str(ref) for ref in raw_rev.refs)),
                    size_bytes=int(raw_rev.size_on_disk),
                    last_modified=float(raw_rev.last_modified),
                    files=tuple(files),
                )
            )
        repos.append(
            CachedRepo(
                repo_id=str(raw_repo.repo_id),
                repo_type=str(raw_repo.repo_type),
                repo_path=Path(raw_repo.repo_path),
                size_bytes=int(raw_repo.size_on_disk),
                file_count=int(raw_repo.nb_files),
                revisions=tuple(revisions),
                last_modified=float(raw_repo.last_modified),
                last_accessed=float(getattr(raw_repo, "last_accessed", raw_repo.last_modified)),
            )
        )
    repos.sort(key=lambda repo: (-repo.size_bytes, repo.repo_id.lower()))

    incomplete = tuple(
        IncompleteFile(str(item.file_path), int(item.size_on_disk))
        for item in getattr(info, "incomplete_files", ())
    )
    warnings = tuple(str(item) for item in getattr(info, "warnings", ()) if str(item))
    return HFCacheSnapshot(
        cache_dir=resolved_dir,
        repos=tuple(repos),
        total_bytes=int(info.size_on_disk),
        incomplete_files=incomplete,
        warnings=warnings,
        exists=True,
        scanned_at=time.time(),
        datasets=datasets_snapshot,
    )


def _safe_cache_root(cache_dir: str | Path | None, info) -> Path:
    raw = getattr(info, "cache_dir", None)
    return Path(raw).resolve() if raw else _raw_cache_dir(cache_dir).resolve()


def _assert_repo_dir_allowed(repo_path: Path, cache_root: Path) -> None:
    resolved = repo_path.resolve()
    if repo_path.is_symlink() or not resolved.is_dir():
        raise ValueError(f"拒绝删除非目录缓存路径：{repo_path}")
    if resolved == cache_root or not resolved.is_relative_to(cache_root):
        raise ValueError(f"拒绝删除缓存目录之外的路径：{repo_path}")
    if resolved.parent != cache_root:
        raise ValueError(f"拒绝删除非顶层缓存仓库目录：{repo_path}")


def delete_cached_repo(
    repo_id: str,
    repo_type: str = "model",
    cache_dir: str | Path | None = None,
) -> DeleteOutcome:
    """Delete all cached revisions of one repo using huggingface_hub's strategy."""
    info = _scan_raw(cache_dir)
    root = _safe_cache_root(cache_dir, info)
    target = next(
        (
            repo for repo in info.repos
            if repo.repo_id.lower() == repo_id.lower() and repo.repo_type == repo_type
        ),
        None,
    )
    if target is None:
        raise ValueError(f"未找到缓存仓库：{repo_id}（{repo_type}）")
    _assert_repo_dir_allowed(Path(target.repo_path), root)
    hashes = [rev.commit_hash for rev in target.revisions]
    if hashes:
        strategy = info.delete_revisions(*hashes)
        freed = int(strategy.expected_freed_size)
    else:
        freed = int(target.size_on_disk)
        strategy = None
    if strategy is not None:
        strategy.execute()
    else:
        shutil.rmtree(target.repo_path, ignore_errors=False)
    return DeleteOutcome(
        freed_bytes=freed,
        removed_count=1,
        message=f"已删除 {target.repo_id}，释放 {format_bytes(freed)}",
    )


def delete_cached_file(
    repo_id: str,
    repo_type: str,
    commit_hash: str,
    relative_path: str,
    cache_dir: str | Path | None = None,
) -> DeleteOutcome:
    """Delete one file from a cached snapshot revision."""
    info = _scan_raw(cache_dir)
    root = _safe_cache_root(cache_dir, info)
    target_repo = next(
        (
            repo for repo in info.repos
            if repo.repo_id.lower() == repo_id.lower() and repo.repo_type == repo_type
        ),
        None,
    )
    if target_repo is None:
        raise ValueError(f"未找到缓存仓库：{repo_id}")
    _assert_repo_dir_allowed(Path(target_repo.repo_path), root)
    target_rev = next((rev for rev in target_repo.revisions if rev.commit_hash == commit_hash), None)
    if target_rev is None:
        raise ValueError(f"未找到缓存修订：{commit_hash[:8]}")
    snapshot_path = Path(target_rev.snapshot_path)
    target_file = None
    for raw_file in target_rev.files:
        try:
            relative = Path(raw_file.file_path).relative_to(snapshot_path).as_posix()
        except (ValueError, AttributeError):
            relative = str(getattr(raw_file, "file_name", "") or "")
        if relative == relative_path:
            target_file = raw_file
            break
    if target_file is None:
        raise ValueError(f"未找到缓存文件：{relative_path}")
    strategy = info.delete_files(target_file)
    freed = int(strategy.expected_freed_size)
    strategy.execute()
    return DeleteOutcome(
        freed_bytes=freed,
        removed_count=1,
        message=f"已删除文件 {relative_path}，释放 {format_bytes(freed)}",
    )


def delete_incomplete_cache(cache_dir: str | Path | None = None) -> DeleteOutcome:
    """Remove leftover ``*.incomplete`` download files from the cache."""
    info = _scan_raw(cache_dir)
    root = _safe_cache_root(cache_dir, info)
    removed = 0
    freed = 0
    for item in getattr(info, "incomplete_files", ()):
        path = Path(item.file_path)
        try:
            if path.is_symlink() or not path.name.endswith(".incomplete"):
                continue
            resolved = path.resolve(strict=False)
            if resolved == root or not resolved.is_relative_to(root):
                continue
            if "blobs" not in resolved.parts:
                continue
            size = int(item.size_on_disk)
            path.unlink(missing_ok=True)
            removed += 1
            freed += size
        except OSError:
            continue
    return DeleteOutcome(
        freed_bytes=freed,
        removed_count=removed,
        message=(
            f"已清理 {removed} 个未完成下载文件，释放 {format_bytes(freed)}"
            if removed
            else "没有可清理的未完成下载文件"
        ),
    )


# ------------------------------------------------------------------ online search
@dataclass(frozen=True)
class OnlineRepo:
    repo_id: str
    repo_type: str
    downloads: int
    likes: int
    pipeline_tag: str
    tags: tuple[str, ...]
    last_modified: float | None
    gated: bool
    private: bool
    author: str
    size_bytes: int | None = None
    size_estimated: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.repo_type, self.repo_id.lower())

    @property
    def type_label(self) -> str:
        return repo_type_label(self.repo_type)

    @property
    def avatar(self) -> str:
        return REPO_TYPE_AVATARS.get(self.repo_type, "H")


def _to_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        try:
            return value.timestamp()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _safetensors_size(value: Any) -> int | None:
    """Estimate weights size from ``safetensors`` parameter/dtype counts."""
    if not isinstance(value, dict):
        return None
    parameters = value.get("parameters")
    if not isinstance(parameters, dict) or not parameters:
        return None
    total = 0
    for dtype, count in parameters.items():
        try:
            amount = int(count)
        except (TypeError, ValueError):
            return None
        key = str(dtype).upper()
        width = _DTYPE_BYTES.get(key)
        if width is None:
            if "64" in key:
                width = 8
            elif "32" in key:
                width = 4
            elif "16" in key or "BF" in key:
                width = 2
            elif "8" in key or key == "BOOL":
                width = 1
            else:
                return None
        if amount > 0:
            total += amount * width
    return total or None


def _online_repo_size(item: Any) -> tuple[int | None, bool]:
    """Return ``(size_bytes, estimated)`` from Hub search metadata.

    The Hub list API does not expose ``usedStorage`` (only repository info
    does). It does expose dataset ``mainSize``, safetensors parameter/dtype
    counts, and GGUF ``totalFileSize``, which cover nearly all search results.
    """
    fallback: int | None = None
    for name in ("used_storage", "usedStorage", "main_size", "mainSize"):
        value = getattr(item, name, None)
        if value is None:
            continue
        try:
            size = int(value)
        except (TypeError, ValueError):
            continue
        if size > 0:
            return size, False
        if size == 0 and fallback is None:
            fallback = 0
    safetensors_size = _safetensors_size(getattr(item, "safetensors", None))
    if safetensors_size:
        return safetensors_size, True
    gguf = getattr(item, "gguf", None)
    if isinstance(gguf, dict):
        for key in ("totalFileSize", "total_file_size"):
            try:
                size = int(gguf.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if size > 0:
                return size, True
    return fallback, False


def _online_from_item(item: Any, repo_type: str) -> OnlineRepo:
    repo_id = str(getattr(item, "id", "") or "")
    author = getattr(item, "author", None)
    if not author and "/" in repo_id:
        author = repo_id.split("/", 1)[0]
    gated_value = getattr(item, "gated", False)
    gated = bool(gated_value) and str(gated_value).lower() not in ("false", "none")
    size_bytes, size_estimated = _online_repo_size(item)
    return OnlineRepo(
        repo_id=repo_id,
        repo_type=repo_type,
        downloads=int(getattr(item, "downloads", 0) or 0),
        likes=int(getattr(item, "likes", 0) or 0),
        pipeline_tag=str(getattr(item, "pipeline_tag", None) or ""),
        tags=tuple(str(tag) for tag in (getattr(item, "tags", None) or ())),
        last_modified=_to_timestamp(getattr(item, "last_modified", None)),
        gated=gated,
        private=bool(getattr(item, "private", False)),
        author=str(author or ""),
        size_bytes=size_bytes,
        size_estimated=size_estimated,
    )


def repo_matches_task(repo: OnlineRepo, task: str) -> bool:
    """Return whether ``repo`` belongs to the selected Hub task/tag filter."""
    needle = (task or "").strip().lower()
    if not needle:
        return True
    if (repo.pipeline_tag or "").strip().lower() == needle:
        return True
    task_tags = {needle, f"task_categories:{needle}", f"task_ids:{needle}"}
    return any(tag.strip().lower() in task_tags for tag in repo.tags)


def search_hf_online(
    query: str = "",
    kind: str = "all",
    *,
    task: str = "",
    limit: int = 25,
    token: str | None = None,
    api: Any | None = None,
) -> tuple[OnlineRepo, ...]:
    """Search public models / datasets on the HuggingFace Hub.

    ``task`` filters by HuggingFace task/tag (e.g. ``text-generation``).
    """
    if api is None:
        from huggingface_hub import HfApi

        api = HfApi(token=resolve_hf_token(token))
    search = (query or "").strip() or None
    kind = (kind or "all").lower()
    task = (task or "").strip()
    results: list[OnlineRepo] = []
    if kind in ("all", "model"):
        options: dict[str, Any] = {
            "search": search,
            "sort": "downloads",
            "limit": max(1, int(limit)),
            "expand": list(SEARCH_EXPAND_MODELS),
        }
        if task:
            options["pipeline_tag"] = task
        for item in api.list_models(**options):
            results.append(_online_from_item(item, "model"))
    if kind in ("all", "dataset"):
        options = {
            "search": search,
            "sort": "downloads",
            "limit": max(1, int(limit)),
            "expand": list(SEARCH_EXPAND_DATASETS),
        }
        if task:
            options["task_categories"] = task
        for item in api.list_datasets(**options):
            results.append(_online_from_item(item, "dataset"))
    if task:
        results = [repo for repo in results if repo_matches_task(repo, task)]
    results.sort(key=lambda repo: (-repo.downloads, -repo.likes, repo.repo_id.lower()))
    return tuple(results)


def repo_tag_summary(repo: OnlineRepo, max_tags: int = 4) -> str:
    """Short task/tag summary shown in the online table."""
    parts: list[str] = []
    if repo.repo_type == "model" and repo.pipeline_tag:
        parts.append(repo.pipeline_tag)
    ignored = {
        "transformers", "safetensors", "pytorch", "tf", "onnx", "gguf",
        "region:us", "endpoints_compatible", "autotrain_compatible",
        "text-embeddings-inference", "conversational",
    }
    prefix_keep = (
        "task_categories:", "task_ids:", "language:", "format:",
        "size_categories:", "library:",
    )
    for tag in repo.tags:
        if tag in ignored:
            continue
        if tag.startswith(("license:", "base_model:", "dataset:", "arxiv:", "paperswithcode_id:")):
            continue
        if ":" in tag:
            prefix, value = tag.split(":", 1)
            if f"{prefix}:" in prefix_keep:
                tag = value
            else:
                continue
        if tag and tag not in parts:
            parts.append(tag)
        if len(parts) >= max_tags:
            break
    return " · ".join(parts)


def describe_hf_error(exc: BaseException) -> str:
    """Translate common HuggingFace Hub failures into actionable Chinese text."""
    name = type(exc).__name__
    text = str(exc)
    lowered = text.lower()
    if name == "GatedRepoError":
        return "受限仓库（gated）：请先在 HuggingFace 页面接受许可，并提供有权限的 HF Token。"
    if name == "RepositoryNotFoundError":
        return "仓库不存在，或为私有仓库且当前 Token 无权访问。"
    if name == "RevisionNotFoundError":
        return "指定的修订版本（分支 / 标签 / commit）不存在。"
    if name == "LocalEntryNotFoundError":
        return "无法连接 HuggingFace，且本地没有可用缓存。请检查网络或代理设置。"
    if name == "ProxyError" or "proxy" in name.lower():
        return "代理连接失败，请检查 HTTP_PROXY / HTTPS_PROXY 设置。"
    if name == "HfHubHTTPError" or name.endswith("HTTPError"):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (401, 403) or "401" in text or "403" in text:
            return "HuggingFace 认证失败（401/403），请检查 HF Token 是否正确且有权限。"
        if status == 404 or "404" in text:
            return "仓库不存在，或为私有仓库且当前 Token 无权访问。"
        if status == 429 or "429" in text:
            return "请求过于频繁（429），请稍后重试或提供 HF Token。"
        return f"HuggingFace 接口请求失败（HTTP {status or '错误'}）。"
    if "No files" in text and "pattern" in lowered:
        return "没有文件匹配文件过滤模式，请调整过滤条件后重试。"
    if "timed out" in lowered or "timeout" in name.lower():
        return "连接 HuggingFace 超时，请检查网络或代理后重试。"
    if "ssl" in lowered or "eof occurred" in lowered or "connection" in lowered:
        return "网络连接 HuggingFace 失败，请检查网络或代理设置后重试。"
    compact = text.strip().splitlines()[0] if text.strip() else name
    if len(compact) > 180:
        compact = compact[:177] + "…"
    return f"{name}: {compact}"


# ---------------------------------------------------------------------- download
class DownloadCancelled(Exception):
    """Raised inside the download worker when the user cancels."""


@dataclass(frozen=True)
class DownloadProgress:
    repo_id: str
    phase: str = "downloading"
    bytes_done: int = 0
    bytes_total: int = 0
    files_done: int = 0
    files_total: int = 0
    files_needed: int = 0
    message: str = ""

    @property
    def percent(self) -> int | None:
        if self.phase == "planning":
            return None
        if self.bytes_total > 0:
            return max(0, min(100, int(self.bytes_done * 100 / self.bytes_total)))
        if self.files_total > 0:
            return max(0, min(100, int(self.files_done * 100 / self.files_total)))
        return None


@dataclass(frozen=True)
class DownloadResult:
    repo_id: str
    repo_type: str
    revision: str
    path: str
    files_total: int
    files_needed: int
    bytes_needed: int
    cached_bytes: int
    bytes_downloaded: int


def normalize_patterns(patterns: str | list[str] | tuple[str, ...] | None) -> list[str] | None:
    """Normalize a comma / whitespace separated allow-pattern list."""
    if not patterns:
        return None
    if isinstance(patterns, str):
        raw_parts = re.split(r"[,;\s]+", patterns)
    else:
        raw_parts = []
        for entry in patterns:
            if isinstance(entry, str):
                raw_parts.extend(re.split(r"[,;\s]+", entry))
    cleaned: list[str] = []
    for part in raw_parts:
        value = part.strip()
        if value and value not in cleaned:
            cleaned.append(value)
    return cleaned or None


class _SilentTqdm:
    """Minimal tqdm-compatible sink for dry-run planning calls."""

    def __init__(self, *args, **kwargs):
        self.total = kwargs.get("total")
        self.n = kwargs.get("initial", 0) or 0
        self.desc = kwargs.get("desc", "")
        self.unit = kwargs.get("unit")
        self.disable = True
        self.format_dict: dict[str, Any] = {"rate": None}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def update(self, n: int | float | None = 1) -> None:
        self.n = (self.n or 0) + (n or 0)

    def close(self) -> None:
        pass

    def refresh(self) -> None:
        pass

    def set_postfix_str(self, *args, **kwargs) -> None:
        pass

    def set_description(self, *args, **kwargs) -> None:
        pass

    def set_description_str(self, *args, **kwargs) -> None:
        pass


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled()


def download_hf_repo(
    repo_id: str,
    *,
    repo_type: str = "model",
    cache_dir: str | Path | None = None,
    revision: str = "main",
    allow_patterns: str | list[str] | None = None,
    token: str | None = None,
    progress_cb: Callable[[DownloadProgress], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> DownloadResult:
    """Download a repo snapshot with aggregated progress and cancellation.

    First runs a silent dry-run to learn how many files/bytes are actually
    needed, then streams into the standard HuggingFace cache structure.
    """
    from huggingface_hub import snapshot_download
    from huggingface_hub.utils import tqdm as hf_tqdm

    repo_id = (repo_id or "").strip()
    if not repo_id:
        raise ValueError("仓库 ID 不能为空")
    repo_type = (repo_type or "model").strip()
    revision = (revision or "main").strip() or "main"
    patterns = normalize_patterns(allow_patterns)
    resolved_token = resolve_hf_token(token)
    cache_arg = str(cache_dir) if cache_dir is not None else None

    def emit(progress: DownloadProgress) -> None:
        if progress_cb is not None:
            progress_cb(progress)

    _check_cancelled(cancel_event)
    emit(DownloadProgress(repo_id=repo_id, phase="planning", message="正在获取文件列表…"))

    dry = snapshot_download(
        repo_id,
        repo_type=repo_type,
        revision=revision,
        cache_dir=cache_arg,
        allow_patterns=patterns,
        token=resolved_token,
        dry_run=True,
        tqdm_class=_SilentTqdm,
    )
    _check_cancelled(cancel_event)
    entries = list(dry) if isinstance(dry, (list, tuple)) else []
    files_total = len(entries)
    needed = [item for item in entries if bool(getattr(item, "will_download", False))]
    files_needed = len(needed)
    bytes_needed = sum(int(getattr(item, "file_size", 0) or 0) for item in needed)
    cached_bytes = sum(
        int(getattr(item, "file_size", 0) or 0)
        for item in entries
        if not bool(getattr(item, "will_download", False))
    )

    state_lock = threading.Lock()
    state = {
        "reconstruct": 0,
        "transfer": 0,
        "files_done": 0,
        "last_emit": 0.0,
    }

    def snapshot_progress(*, force: bool = False) -> DownloadProgress:
        now = time.monotonic()
        with state_lock:
            if not force and now - state["last_emit"] < 0.1:
                return None  # type: ignore[return-value]
            state["last_emit"] = now
            bytes_done = min(
                bytes_needed,
                max(int(state["reconstruct"]), int(state["transfer"])),
            ) if bytes_needed > 0 else 0
            files_done = min(files_total, int(state["files_done"]))
        return DownloadProgress(
            repo_id=repo_id,
            phase="downloading",
            bytes_done=bytes_done,
            bytes_total=bytes_needed,
            files_done=files_done,
            files_total=files_total,
            files_needed=files_needed,
        )

    def maybe_emit(*, force: bool = False) -> None:
        progress = snapshot_progress(force=force)
        if progress is not None:
            emit(progress)

    _check_cancelled(cancel_event)
    emit(
        DownloadProgress(
            repo_id=repo_id,
            phase="downloading",
            bytes_done=0,
            bytes_total=bytes_needed,
            files_done=0,
            files_total=files_total,
            files_needed=files_needed,
        )
    )

    class _ProgressTqdm(hf_tqdm):
        def __init__(self, *args, **kwargs):
            name = str(kwargs.get("name") or "")
            desc = str(kwargs.get("desc") or "")
            unit = kwargs.get("unit")
            if "transfer" in name or "Downloading bytes" in desc:
                self._hf_role = "transfer"
            elif "Reconstructing" in desc or name == "huggingface_hub.snapshot_download":
                self._hf_role = "reconstruct"
            elif unit in (None, "", "it") and ("Fetching" in desc or "files" in desc):
                self._hf_role = "files"
            else:
                self._hf_role = "other"
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)

        def update(self, n: int | float | None = 1) -> None:
            _check_cancelled(cancel_event)
            amount = int(n or 0)
            with state_lock:
                if self._hf_role == "transfer":
                    state["transfer"] += amount
                elif self._hf_role == "reconstruct":
                    state["reconstruct"] += amount
                elif self._hf_role == "files":
                    state["files_done"] += max(0, amount)
            super().update(n)
            maybe_emit(force=False)

    try:
        local_path = snapshot_download(
            repo_id,
            repo_type=repo_type,
            revision=revision,
            cache_dir=cache_arg,
            allow_patterns=patterns,
            token=resolved_token,
            tqdm_class=_ProgressTqdm,
        )
    except DownloadCancelled:
        raise
    except Exception:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled() from None
        raise

    with state_lock:
        state["files_done"] = files_total
        state["reconstruct"] = bytes_needed
        state["transfer"] = bytes_needed
    emit(
        DownloadProgress(
            repo_id=repo_id,
            phase="downloading",
            bytes_done=bytes_needed,
            bytes_total=bytes_needed,
            files_done=files_total,
            files_total=files_total,
            files_needed=files_needed,
        )
    )
    return DownloadResult(
        repo_id=repo_id,
        repo_type=repo_type,
        revision=revision,
        path=str(local_path),
        files_total=files_total,
        files_needed=files_needed,
        bytes_needed=bytes_needed,
        cached_bytes=cached_bytes,
        bytes_downloaded=bytes_needed,
    )
