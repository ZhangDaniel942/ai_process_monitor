"""Read-only inspection helpers for the local Ollama model store.

Ollama keeps models in a content-addressed store (by default
``~/.ollama/models`` or ``$OLLAMA_MODELS``)::

    manifests/<registry>/<namespace>/<name>/<tag>   JSON manifest
    blobs/sha256-<hex>                              complete blob
    blobs/sha256-<hex>-partial                      incomplete download

Nothing in this module modifies, deletes or downloads files.  Every scan is
best-effort and records warnings for unreadable / malformed entries instead of
failing the whole snapshot.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hf_cache_monitor import format_bytes, format_timestamp, split_card_size

LAYER_ROLE_LABELS = {
    "application/vnd.ollama.image.model": "模型权重",
    "application/vnd.ollama.image.config": "配置",
    "application/vnd.ollama.image.template": "模板",
    "application/vnd.ollama.image.system": "系统提示",
    "application/vnd.ollama.image.license": "许可证",
    "application/vnd.ollama.image.params": "参数",
    "application/vnd.ollama.image.adapter": "适配器",
    "application/vnd.ollama.image.projector": "视觉投影器",
    "application/vnd.ollama.image.draft": "草稿模型",
    "application/vnd.ollama.image.messages": "消息模板",
    "application/vnd.docker.container.image.v1+json": "配置",
    "application/vnd.oci.image.config.v1+json": "配置",
}

MAX_WARNINGS = 20


def _warn(warnings: list[str], message: str) -> None:
    """Record a bounded warning so huge corrupt trees stay responsive."""
    if len(warnings) < MAX_WARNINGS:
        warnings.append(message)

MODEL_STATUS_LABELS = {
    "complete": "完整",
    "missing": "缺少分片",
    "mismatch": "大小不符",
    "warning": "清单异常",
}

LAYER_STATUS_LABELS = {
    "ok": "正常",
    "mismatch": "大小不符",
    "incomplete": "未完成",
    "missing": "缺失",
}

BLOB_STATUS_LABELS = {
    "referenced": "被引用",
    "orphan": "孤立 Blob",
    "partial": "未完成下载",
    "missing": "缺失",
}

_DIGEST_RE = re.compile(r"^[A-Za-z0-9._+-]+:[A-Za-z0-9._+-]+$")


def _expand_path(value: str | Path) -> Path:
    return Path(os.path.expandvars(str(value))).expanduser()


def ollama_models_dir() -> Path:
    """Resolve the Ollama model store directory.

    ``OLLAMA_MODELS`` takes precedence (with ``~`` and environment variables
    expanded); otherwise the per-user default ``~/.ollama/models`` is used on
    macOS, Linux and Windows.
    """
    env_models = (os.environ.get("OLLAMA_MODELS") or "").strip()
    if env_models:
        return _expand_path(env_models)
    return Path.home() / ".ollama" / "models"


def layer_role_label(media_type: str) -> str:
    cleaned = (media_type or "").strip()
    if cleaned in LAYER_ROLE_LABELS:
        return LAYER_ROLE_LABELS[cleaned]
    return "其他分片"


def _safe_size(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _safe_mtime(path: Path) -> float:
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def _valid_digest(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    digest = value.strip()
    if not digest or not _DIGEST_RE.match(digest):
        return None
    return digest


def _digest_to_file_name(digest: str) -> str:
    return digest.replace(":", "-", 1)


def _file_name_to_digest(file_name: str) -> str:
    if "-" in file_name:
        algorithm, value = file_name.split("-", 1)
        if algorithm and value:
            return f"{algorithm}:{value}"
    return file_name


def _short_digest(digest: str) -> str:
    if ":" in digest:
        algorithm, value = digest.split(":", 1)
        return f"{algorithm}:{value[:12]}"
    return digest[:16]


@dataclass(frozen=True)
class OllamaLayer:
    digest: str
    size_bytes: int
    media_type: str
    role_label: str
    file_name: str
    exists: bool
    actual_size: int | None
    partial_exists: bool

    @property
    def short_digest(self) -> str:
        return _short_digest(self.digest)

    @property
    def mismatch(self) -> bool:
        return (
            self.exists
            and self.actual_size is not None
            and self.size_bytes > 0
            and self.actual_size != self.size_bytes
        )

    @property
    def status_key(self) -> str:
        if not self.exists:
            return "incomplete" if self.partial_exists else "missing"
        if self.mismatch:
            return "mismatch"
        return "ok"

    @property
    def status_label(self) -> str:
        return LAYER_STATUS_LABELS[self.status_key]

    @property
    def display_size(self) -> int:
        if self.exists and self.actual_size is not None:
            return self.actual_size
        return self.size_bytes


@dataclass(frozen=True)
class OllamaModel:
    manifest_path: Path
    manifest_relative: str
    registry: str
    namespace: str
    name: str
    tag: str
    layers: tuple[OllamaLayer, ...]
    disk_bytes: int
    declared_bytes: int
    last_modified: float
    warnings: tuple[str, ...] = ()

    @property
    def model_id(self) -> str:
        if self.namespace:
            return f"{self.registry}/{self.namespace}/{self.name}:{self.tag}"
        return f"{self.registry}/{self.name}:{self.tag}"

    @property
    def display_name(self) -> str:
        return f"{self.name}:{self.tag}"

    @property
    def source(self) -> str:
        if self.namespace:
            return f"{self.registry}/{self.namespace}"
        return self.registry

    @property
    def layer_count(self) -> int:
        return len(self.layers)

    @property
    def present_layers(self) -> int:
        return sum(1 for layer in self.layers if layer.exists)

    @property
    def missing_layers(self) -> int:
        return sum(1 for layer in self.layers if not layer.exists)

    @property
    def mismatched_layers(self) -> int:
        return sum(1 for layer in self.layers if layer.mismatch)

    @property
    def partial_layers(self) -> int:
        return sum(
            1 for layer in self.layers
            if not layer.exists and layer.partial_exists
        )

    @property
    def status_key(self) -> str:
        if self.missing_layers:
            return "missing"
        if self.mismatched_layers:
            return "mismatch"
        if self.warnings:
            return "warning"
        return "complete"

    @property
    def status_label(self) -> str:
        return MODEL_STATUS_LABELS[self.status_key]

    @property
    def complete(self) -> bool:
        return self.status_key == "complete"


@dataclass(frozen=True)
class OllamaBlob:
    file_name: str
    digest: str
    size_bytes: int
    last_modified: float | None
    exists: bool
    is_partial: bool
    referenced_by: tuple[str, ...]
    declared_size: int | None
    path: Path

    @property
    def short_digest(self) -> str:
        return _short_digest(self.digest)

    @property
    def status_key(self) -> str:
        if self.is_partial:
            return "partial"
        if not self.exists:
            return "missing"
        if self.referenced_by:
            return "referenced"
        return "orphan"

    @property
    def status_label(self) -> str:
        return BLOB_STATUS_LABELS[self.status_key]

    @property
    def is_orphan(self) -> bool:
        return self.status_key == "orphan"


@dataclass(frozen=True)
class OllamaCacheSnapshot:
    cache_dir: Path
    models: tuple[OllamaModel, ...]
    blobs: tuple[OllamaBlob, ...]
    total_bytes: int
    models_bytes: int
    orphan_blobs: tuple[OllamaBlob, ...]
    partial_blobs: tuple[OllamaBlob, ...]
    missing_blobs: tuple[OllamaBlob, ...]
    warnings: tuple[str, ...]
    exists: bool
    scanned_at: float

    @property
    def model_count(self) -> int:
        return len(self.models)

    @property
    def blob_count(self) -> int:
        return sum(
            1 for blob in self.blobs
            if blob.exists and not blob.is_partial
        )

    @property
    def orphan_count(self) -> int:
        return len(self.orphan_blobs)

    @property
    def orphan_bytes(self) -> int:
        return sum(blob.size_bytes for blob in self.orphan_blobs)

    @property
    def partial_count(self) -> int:
        return len(self.partial_blobs)

    @property
    def partial_bytes(self) -> int:
        return sum(blob.size_bytes for blob in self.partial_blobs)

    @property
    def missing_count(self) -> int:
        return len(self.missing_blobs)

    @property
    def missing_bytes(self) -> int:
        return sum(blob.size_bytes for blob in self.missing_blobs)

    @property
    def issue_count(self) -> int:
        return self.orphan_count + self.partial_count + self.missing_count


def _manifest_identity(relative: Path) -> tuple[str, str, str, str] | None:
    parts = [part for part in relative.parts if part not in ("", ".")]
    if len(parts) < 3:
        return None
    registry = parts[0]
    tag = parts[-1]
    name = parts[-2]
    namespace = "/".join(parts[1:-2])
    return registry, namespace, name, tag


def _parse_manifest(
    manifest_path: Path,
    manifest_relative: str,
    identity: tuple[str, str, str, str],
    blob_info: dict[str, tuple[int, float, Path]],
    partial_info: dict[str, tuple[int, float, Path]],
    warnings: list[str],
) -> OllamaModel | None:
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        _warn(warnings, f"无法读取模型清单：{manifest_relative}（{exc}）")
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        _warn(warnings, f"无法解析模型清单：{manifest_relative}（{exc}）")
        return None
    if not isinstance(data, dict):
        _warn(warnings, f"模型清单格式无效：{manifest_relative}")
        return None

    model_warnings: list[str] = []
    raw_entries: list[Any] = []
    config = data.get("config")
    if config is not None:
        if isinstance(config, dict):
            raw_entries.append(config)
        else:
            _warn(model_warnings, f"模型清单格式无效：{manifest_relative}")
    layers = data.get("layers")
    if layers is not None:
        if isinstance(layers, list):
            raw_entries.extend(layers)
        else:
            _warn(model_warnings, f"模型清单格式无效：{manifest_relative}")
    if not raw_entries and not model_warnings:
        _warn(model_warnings, f"模型清单不含分片：{manifest_relative}")

    parsed_layers: list[OllamaLayer] = []
    for entry in raw_entries:
        if not isinstance(entry, dict):
            _warn(model_warnings, f"模型清单包含无效分片：{manifest_relative}")
            continue
        digest = _valid_digest(entry.get("digest"))
        if digest is None:
            raw_digest = entry.get("digest")
            _warn(
                model_warnings,
                f"无效的分片摘要：{manifest_relative}（{raw_digest}）",
            )
            continue
        declared_size = _safe_size(entry.get("size"))
        media_type = str(
            entry.get("mediaType") or entry.get("media_type") or ""
        ).strip()
        file_name = _digest_to_file_name(digest)
        complete = blob_info.get(file_name)
        partial = partial_info.get(file_name)
        parsed_layers.append(
            OllamaLayer(
                digest=digest,
                size_bytes=declared_size,
                media_type=media_type,
                role_label=layer_role_label(media_type),
                file_name=file_name,
                exists=complete is not None,
                actual_size=complete[0] if complete is not None else None,
                partial_exists=partial is not None,
            )
        )

    unique_disk: dict[str, int] = {}
    unique_declared: dict[str, int] = {}
    for layer in parsed_layers:
        unique_declared[layer.digest] = max(
            unique_declared.get(layer.digest, 0), layer.size_bytes
        )
        if layer.exists and layer.actual_size is not None:
            unique_disk[layer.digest] = max(
                unique_disk.get(layer.digest, 0), layer.actual_size
            )

    registry, namespace, name, tag = identity
    return OllamaModel(
        manifest_path=manifest_path,
        manifest_relative=manifest_relative,
        registry=registry,
        namespace=namespace,
        name=name,
        tag=tag,
        layers=tuple(parsed_layers),
        disk_bytes=sum(unique_disk.values()),
        declared_bytes=sum(unique_declared.values()),
        last_modified=_safe_mtime(manifest_path),
        warnings=tuple(model_warnings),
    )


def _tree_size(root: Path, warnings: list[str]) -> int:
    total = 0

    def _on_error(exc: OSError) -> None:
        _warn(warnings, f"无法读取缓存文件：{getattr(exc, 'filename', root)}")

    for dirpath, dirnames, filenames in os.walk(
        root, onerror=_on_error, followlinks=False
    ):
        dirnames[:] = [name for name in dirnames if name]
        for filename in filenames:
            path = os.path.join(dirpath, filename)
            try:
                info = os.lstat(path)
            except OSError:
                _warn(warnings, f"无法读取缓存文件：{path}")
                continue
            if stat.S_ISREG(info.st_mode):
                total += int(info.st_size)
    return total


def scan_ollama_cache(
    cache_dir: str | Path | None = None,
) -> OllamaCacheSnapshot:
    """Inspect an Ollama model directory without modifying any files."""
    root = (
        _expand_path(cache_dir)
        if cache_dir is not None
        else ollama_models_dir()
    )
    scanned_at = time.time()
    warnings: list[str] = []
    empty = OllamaCacheSnapshot(
        cache_dir=root,
        models=(),
        blobs=(),
        total_bytes=0,
        models_bytes=0,
        orphan_blobs=(),
        partial_blobs=(),
        missing_blobs=(),
        warnings=(),
        exists=False,
        scanned_at=scanned_at,
    )
    if not root.is_dir():
        if root.exists():
            _warn(warnings, f"无法读取 Ollama 缓存目录：{root}")
        return OllamaCacheSnapshot(
            **{**empty.__dict__, "warnings": tuple(warnings)}
        )

    # ---- blobs
    blobs_dir = root / "blobs"
    blob_info: dict[str, tuple[int, float, Path]] = {}
    partial_info: dict[str, tuple[int, float, Path]] = {}
    if blobs_dir.is_symlink():
        _warn(warnings, f"忽略符号链接目录：{blobs_dir}")
    elif blobs_dir.is_dir():
        try:
            with os.scandir(blobs_dir) as entries:
                for entry in entries:
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if entry.name.startswith("."):
                            continue
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        _warn(warnings, f"无法读取缓存文件：{entry.path}")
                        continue
                    record = (int(info.st_size), float(info.st_mtime), Path(entry.path))
                    if entry.name.endswith("-partial"):
                        base_name = entry.name[: -len("-partial")]
                        if base_name:
                            partial_info[base_name] = record
                    else:
                        blob_info[entry.name] = record
        except OSError as exc:
            _warn(warnings, f"无法读取 Blobs 目录：{blobs_dir}（{exc}）")
    elif blobs_dir.exists():
        _warn(warnings, f"无法读取 Blobs 目录：{blobs_dir}")

    # ---- manifests
    manifests_dir = root / "manifests"
    models: list[OllamaModel] = []
    if manifests_dir.is_symlink():
        _warn(warnings, f"忽略符号链接目录：{manifests_dir}")
    elif manifests_dir.is_dir():
        manifest_paths: list[Path] = []

        def _on_manifest_error(exc: OSError) -> None:
            _warn(
                warnings,
                f"无法读取模型清单目录：{getattr(exc, 'filename', manifests_dir)}（{exc}）",
            )

        for dirpath, dirnames, filenames in os.walk(
            manifests_dir, onerror=_on_manifest_error, followlinks=False
        ):
            safe_dirs: list[str] = []
            for name in sorted(dirnames):
                if name.startswith("."):
                    continue
                path = Path(dirpath) / name
                if path.is_symlink():
                    _warn(warnings, f"忽略符号链接目录：{path}")
                    continue
                safe_dirs.append(name)
            dirnames[:] = safe_dirs
            for filename in sorted(filenames):
                if filename.startswith("."):
                    continue
                path = Path(dirpath) / filename
                relative_text = path.relative_to(manifests_dir).as_posix()
                try:
                    info = path.lstat()
                except OSError:
                    _warn(warnings, f"无法读取模型清单：{relative_text}")
                    continue
                if stat.S_ISLNK(info.st_mode):
                    _warn(warnings, f"忽略符号链接模型清单：{relative_text}")
                    continue
                if not stat.S_ISREG(info.st_mode):
                    _warn(warnings, f"忽略非普通模型清单文件：{relative_text}")
                    continue
                manifest_paths.append(path)
        for manifest_path in manifest_paths:
            relative_path = manifest_path.relative_to(manifests_dir)
            relative_text = relative_path.as_posix()
            identity = _manifest_identity(relative_path)
            if identity is None:
                _warn(warnings, f"忽略无效模型清单路径：{relative_text}")
                continue
            model = _parse_manifest(
                manifest_path,
                relative_text,
                identity,
                blob_info,
                partial_info,
                warnings,
            )
            if model is not None:
                models.append(model)
    elif manifests_dir.exists():
        _warn(warnings, f"无法读取模型清单目录：{manifests_dir}")

    models.sort(
        key=lambda model: (
            model.name.lower(),
            model.tag.lower(),
            model.model_id.lower(),
        )
    )

    referenced: dict[str, set[str]] = {}
    declared_sizes: dict[str, int] = {}
    for model in models:
        for layer in model.layers:
            referenced.setdefault(layer.digest, set()).add(model.model_id)
            declared_sizes[layer.digest] = max(
                declared_sizes.get(layer.digest, 0), layer.size_bytes
            )

    # ---- build blob list (existing blobs, partial downloads, virtual missing)
    blobs: list[OllamaBlob] = []
    for file_name, (size, modified, path) in sorted(blob_info.items()):
        digest = _file_name_to_digest(file_name)
        blobs.append(
            OllamaBlob(
                file_name=file_name,
                digest=digest,
                size_bytes=size,
                last_modified=modified,
                exists=True,
                is_partial=False,
                referenced_by=tuple(sorted(referenced.get(digest, ()))),
                declared_size=declared_sizes.get(digest),
                path=path,
            )
        )
    for base_name, (size, modified, path) in sorted(partial_info.items()):
        digest = _file_name_to_digest(base_name)
        blobs.append(
            OllamaBlob(
                file_name=path.name,
                digest=digest,
                size_bytes=size,
                last_modified=modified,
                exists=False,
                is_partial=True,
                referenced_by=tuple(sorted(referenced.get(digest, ()))),
                declared_size=declared_sizes.get(digest),
                path=path,
            )
        )
    existing_digests = {
        _file_name_to_digest(name) for name in blob_info
    }
    partial_digests = {
        _file_name_to_digest(name) for name in partial_info
    }
    for digest in sorted(referenced):
        if digest in existing_digests or digest in partial_digests:
            continue
        file_name = _digest_to_file_name(digest)
        declared = declared_sizes.get(digest, 0)
        blobs.append(
            OllamaBlob(
                file_name=file_name,
                digest=digest,
                size_bytes=declared,
                last_modified=None,
                exists=False,
                is_partial=False,
                referenced_by=tuple(sorted(referenced[digest])),
                declared_size=declared,
                path=blobs_dir / file_name,
            )
        )
    blobs.sort(key=lambda blob: (blob.digest, blob.file_name))

    valid_by_digest = {
        _file_name_to_digest(name): (size, modified, path)
        for name, (size, modified, path) in blob_info.items()
    }
    models_bytes = sum(
        valid_by_digest[digest][0]
        for digest in referenced
        if digest in valid_by_digest
    )
    total_bytes = _tree_size(root, warnings)

    orphan_blobs = tuple(blob for blob in blobs if blob.is_orphan)
    partial_blobs = tuple(blob for blob in blobs if blob.is_partial)
    missing_blobs = tuple(
        blob for blob in blobs
        if not blob.exists and not blob.is_partial
    )

    return OllamaCacheSnapshot(
        cache_dir=root,
        models=tuple(models),
        blobs=tuple(blobs),
        total_bytes=total_bytes,
        models_bytes=models_bytes,
        orphan_blobs=orphan_blobs,
        partial_blobs=partial_blobs,
        missing_blobs=missing_blobs,
        warnings=tuple(warnings),
        exists=True,
        scanned_at=scanned_at,
    )


__all__ = [
    "OllamaBlob",
    "OllamaCacheSnapshot",
    "OllamaLayer",
    "OllamaModel",
    "format_bytes",
    "format_timestamp",
    "layer_role_label",
    "ollama_models_dir",
    "scan_ollama_cache",
    "split_card_size",
]
