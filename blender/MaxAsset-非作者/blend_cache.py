# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Persistent background-import transfer cache for MaxAsset.

The cache stores complete ``.blend`` transfer files produced by the existing
isolated worker.  This module intentionally has no :mod:`bpy` dependency so
its identity, publication, pruning, and cleanup rules can be unit tested in a
normal Python process.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import hashlib
import json
import math
import os
import shutil
import tempfile
import time
import uuid


# 31: Recover the bind-owner coordinate space for the guarded combination of
# a shared instance stack, PathDeform and captured Difference/Intersect
# Boolean. Older transfer blends may place the cutter beside the deformed
# mesh and must not be appended.
CACHE_SCHEMA_VERSION = 34
CACHE_DIRECTORY_NAME = "v1"
BLEND_FILENAME = "asset.blend"
METADATA_FILENAME = "metadata.json"
ARCHIVE_MARKER_FILENAME = ".io_scene_max_zip.json"
FINGERPRINT_BLOCK_SIZE = 512 * 1024

# Placement is applied after a cached collection is appended.  Packing is a
# transport detail needed for temporary archive roots.  Neither changes the
# imported scene and therefore neither may create a duplicate cache entry.
_RUNTIME_OPTION_NAMES = frozenset({
    "place_at_cursor",
    "cursor_location",
    "use_placement_location",
    "placement_location",
    "_pack_image_search_root",
})


@dataclass(frozen=True)
class CacheRequest:
    key: str
    cache_root: Path
    directory: Path
    blend_path: Path
    metadata_path: Path
    signature: dict[str, Any]


@dataclass(frozen=True)
class CacheEntry:
    request: CacheRequest
    blend_path: Path
    root_collection_name: str
    metadata: dict[str, Any]


@dataclass(frozen=True)
class CacheStats:
    entries: int = 0
    bytes: int = 0
    invalid_entries: int = 0


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if isinstance(value, Mapping):
        return {
            str(key): _json_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (set, frozenset)):
        return sorted((_json_value(item) for item in value), key=repr)
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return str(value)


def normalized_options(options: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        str(name): _json_value(value)
        for name, value in sorted(dict(options or {}).items())
        if str(name) not in _RUNTIME_OPTION_NAMES
    }


def _sample_digest(path: Path) -> str:
    """Hash bounded parts of a potentially multi-gigabyte source file."""

    digest = hashlib.sha256()
    stat = path.stat()
    digest.update(str(stat.st_size).encode("ascii"))
    with path.open("rb") as handle:
        digest.update(handle.read(FINGERPRINT_BLOCK_SIZE))
        if stat.st_size > FINGERPRINT_BLOCK_SIZE:
            handle.seek(max(0, stat.st_size - FINGERPRINT_BLOCK_SIZE))
            digest.update(handle.read(FINGERPRINT_BLOCK_SIZE))
    return digest.hexdigest()


def _file_identity(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    stat = resolved.stat()
    return {
        "path": str(resolved),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "sample_sha256": _sample_digest(resolved),
    }


def _archive_identity(source: Path, archive_cache_directory: Path) -> dict[str, Any] | None:
    marker_path = archive_cache_directory / ARCHIVE_MARKER_FILENAME
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        archive = Path(str(marker["archive"])).expanduser().resolve()
        relative = source.resolve().relative_to(archive_cache_directory.resolve())
        archive_identity = _file_identity(archive)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError,
            json.JSONDecodeError):
        return None
    return {
        "kind": "archive_member",
        "origin_path": str(archive),
        "archive": archive_identity,
        "member": relative.as_posix(),
        "archive_cache_key": str(marker.get("cache_key") or ""),
    }


def source_identity(
        source_path: os.PathLike[str] | str, *,
        archive_cache_directory: os.PathLike[str] | str | None = None,
) -> dict[str, Any]:
    source = Path(source_path).expanduser().resolve()
    if archive_cache_directory:
        archive_identity = _archive_identity(
            source, Path(archive_cache_directory).expanduser().resolve())
        if archive_identity is not None:
            return archive_identity
    identity = _file_identity(source)
    return {
        "kind": "max_file",
        "origin_path": str(source),
        "max": identity,
    }


def build_request(
        cache_root: os.PathLike[str] | str,
        source_path: os.PathLike[str] | str, *,
        options: Mapping[str, Any] | None,
        addon_version: str,
        blender_version: tuple[int, ...] | list[int],
        implementation_id: str = "",
        archive_cache_directory: os.PathLike[str] | str | None = None,
) -> CacheRequest:
    root = Path(cache_root).expanduser().resolve() / CACHE_DIRECTORY_NAME
    signature = {
        "cache_schema": CACHE_SCHEMA_VERSION,
        "addon_version": str(addon_version),
        # The public add-on version can intentionally remain unchanged across
        # hot-fix packages.  Include the actual converter implementation so a
        # repaired transform/material parser can never reuse an older .blend
        # result merely because both packages still say (for example) 1.1.5.
        "implementation_id": str(implementation_id or ""),
        "blender_version": [int(value) for value in blender_version],
        "source": source_identity(
            source_path,
            archive_cache_directory=archive_cache_directory,
        ),
        "options": normalized_options(options),
    }
    payload = json.dumps(
        signature, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    key = hashlib.sha256(payload).hexdigest()
    directory = root / key[:2] / key
    return CacheRequest(
        key=key,
        cache_root=root,
        directory=directory,
        blend_path=directory / BLEND_FILENAME,
        metadata_path=directory / METADATA_FILENAME,
        signature=signature,
    )


def _read_metadata(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def load_entry(request: CacheRequest, *, touch: bool = True) -> CacheEntry | None:
    metadata = _read_metadata(request.metadata_path)
    try:
        valid_blend = (
            request.blend_path.is_file()
            and request.blend_path.stat().st_size > 0)
    except OSError:
        valid_blend = False
    if (
            metadata is None
            or metadata.get("cache_schema") != CACHE_SCHEMA_VERSION
            or metadata.get("key") != request.key
            or metadata.get("signature") != request.signature
            or not valid_blend):
        return None
    root_name = str(metadata.get("root_collection_name") or "")
    if not root_name:
        return None
    if touch:
        try:
            now = time.time()
            os.utime(request.metadata_path, (now, now))
        except OSError:
            pass
    return CacheEntry(
        request=request,
        blend_path=request.blend_path,
        root_collection_name=root_name,
        metadata=metadata,
    )


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                _json_value(dict(payload)), handle,
                ensure_ascii=False, indent=2, sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def publish_entry(
        request: CacheRequest,
        source_blend: os.PathLike[str] | str, *,
        root_collection_name: str,
        result: Mapping[str, Any] | None = None,
) -> CacheEntry:
    source = Path(source_blend).expanduser().resolve()
    if not source.is_file() or source.stat().st_size <= 0:
        raise OSError(f"Background transfer file is unavailable: {source}")
    request.directory.mkdir(parents=True, exist_ok=True)
    temporary_blend = request.directory / (
        f".{BLEND_FILENAME}.{uuid.uuid4().hex}.tmp")
    try:
        try:
            # Background jobs and persistent cache commonly share a volume.
            # A hard link publishes even very large transfers instantly; job
            # cleanup then removes only the temporary link.  Cross-volume and
            # unsupported filesystems fall back to a normal copy.
            os.link(source, temporary_blend)
        except OSError:
            shutil.copy2(source, temporary_blend)
        os.replace(temporary_blend, request.blend_path)
    except BaseException:
        try:
            temporary_blend.unlink()
        except OSError:
            pass
        raise

    result_payload = dict(result or {})
    metadata = {
        "cache_schema": CACHE_SCHEMA_VERSION,
        "key": request.key,
        "signature": request.signature,
        "root_collection_name": str(root_collection_name),
        "created_at": time.time(),
        "outcome": str(result_payload.get("outcome") or "FINISHED"),
        "object_count": int(result_payload.get("object_count") or 0),
        "mesh_count": int(result_payload.get("mesh_count") or 0),
        "material_count": int(result_payload.get("material_count") or 0),
        "image_count": int(result_payload.get("image_count") or 0),
        "warnings": list(result_payload.get("warnings") or ()),
    }
    _atomic_write_json(request.metadata_path, metadata)
    entry = load_entry(request)
    if entry is None:
        raise OSError("Published MAX blend cache could not be validated")
    return entry


def _entry_directories(cache_root: Path):
    root = Path(cache_root).expanduser().resolve() / CACHE_DIRECTORY_NAME
    if not root.is_dir():
        return
    for prefix in root.iterdir():
        if not prefix.is_dir() or prefix.is_symlink():
            continue
        for directory in prefix.iterdir():
            if directory.is_dir() and not directory.is_symlink():
                yield directory


def cache_stats(cache_root: os.PathLike[str] | str) -> CacheStats:
    entries = invalid = total = 0
    for directory in _entry_directories(Path(cache_root)) or ():
        blend_path = directory / BLEND_FILENAME
        metadata = _read_metadata(directory / METADATA_FILENAME)
        if metadata is None or not blend_path.is_file():
            invalid += 1
            continue
        entries += 1
        try:
            total += blend_path.stat().st_size
            total += (directory / METADATA_FILENAME).stat().st_size
        except OSError:
            pass
    return CacheStats(entries=entries, bytes=total, invalid_entries=invalid)


def _safe_remove_entry(directory: Path, cache_root: Path) -> bool:
    directory = directory.resolve(strict=False)
    root = (cache_root.resolve(strict=False) / CACHE_DIRECTORY_NAME)
    try:
        relative = directory.relative_to(root)
    except ValueError:
        raise ValueError(f"Refusing to remove cache outside MaxAsset: {directory}")
    if len(relative.parts) != 2 or directory.is_symlink():
        raise ValueError(f"Refusing to remove unsafe cache entry: {directory}")
    if directory.exists():
        shutil.rmtree(directory)
    try:
        directory.parent.rmdir()
    except OSError:
        pass
    return True


def remove_entry(request: CacheRequest) -> bool:
    return _safe_remove_entry(request.directory, Path(request.cache_root).parent)


def remove_source_variants(
        cache_root: os.PathLike[str] | str,
        source_path: os.PathLike[str] | str,
) -> int:
    target = os.path.normcase(str(
        Path(source_path).expanduser().resolve(strict=False)))
    removed = 0
    root = Path(cache_root).expanduser().resolve()
    for directory in tuple(_entry_directories(root) or ()):
        metadata = _read_metadata(directory / METADATA_FILENAME) or {}
        signature = metadata.get("signature")
        if not isinstance(signature, Mapping):
            continue
        source = signature.get("source")
        if not isinstance(source, Mapping):
            continue
        origin = str(source.get("origin_path") or "")
        if origin and os.path.normcase(str(
                Path(origin).expanduser().resolve(strict=False))) == target:
            _safe_remove_entry(directory, root)
            removed += 1
    return removed


def clear_cache(cache_root: os.PathLike[str] | str) -> int:
    root = Path(cache_root).expanduser().resolve()
    directories = tuple(_entry_directories(root) or ())
    for directory in directories:
        _safe_remove_entry(directory, root)
    return len(directories)


def prune_cache(
        cache_root: os.PathLike[str] | str, max_bytes: int, *,
        protected_keys: set[str] | frozenset[str] = frozenset(),
) -> tuple[int, int]:
    root = Path(cache_root).expanduser().resolve()
    limit = max(0, int(max_bytes))
    records = []
    invalid_directories = []
    total = 0
    for directory in tuple(_entry_directories(root) or ()):
        blend_path = directory / BLEND_FILENAME
        metadata_path = directory / METADATA_FILENAME
        metadata = _read_metadata(metadata_path)
        try:
            size = blend_path.stat().st_size + metadata_path.stat().st_size
            accessed = metadata_path.stat().st_mtime_ns
        except OSError:
            size = 0
            accessed = 0
        if metadata is None or not blend_path.is_file():
            invalid_directories.append(directory)
            continue
        total += size
        records.append((accessed, directory.name, size, directory))
    removed = 0
    for directory in invalid_directories:
        if directory.name in protected_keys:
            continue
        _safe_remove_entry(directory, root)
        removed += 1
    for _accessed, key, size, directory in sorted(records):
        if total <= limit:
            break
        if key in protected_keys:
            continue
        _safe_remove_entry(directory, root)
        total = max(0, total - size)
        removed += 1
    return removed, total


def format_size(value: int) -> str:
    size = float(max(0, int(value)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"
