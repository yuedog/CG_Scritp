# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Pure-Python protocol shared by foreground and background import processes.

This module deliberately has no :mod:`bpy` dependency.  Keeping the protocol
small and testable is important because the worker is a completely separate
Blender process; it must never share Blender data through a Python thread.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import json
import os
import shutil
import tempfile
import time
import uuid


SCHEMA_VERSION = 1
MANIFEST_FILENAME = "manifest.json"
STATUS_FILENAME = "status.json"
RESULT_FILENAME = "result.json"
OUTPUT_FILENAME = "imported.blend"
CANCEL_FILENAME = "cancel.request"
LOG_FILENAME = "worker.log"

ACTIVE_STATES = frozenset({
    "QUEUED", "STARTING", "PARSING", "BUILDING", "SAVING", "READY",
    "APPLYING", "CANCELLING",
})
TERMINAL_STATES = frozenset({"FINISHED", "PARTIAL", "FAILED", "CANCELLED"})
ALL_STATES = ACTIVE_STATES | TERMINAL_STATES


class BackgroundProtocolError(ValueError):
    """Raised when a background-import message is invalid."""


@dataclass(frozen=True)
class JobPaths:
    """Filesystem locations belonging to one background import job."""

    job_id: str
    directory: Path
    manifest: Path
    status: Path
    result: Path
    output_blend: Path
    cancel_request: Path
    log: Path


def create_job_paths(cache_root: os.PathLike[str] | str,
                     job_id: str | None = None) -> JobPaths:
    """Create and return a unique job directory below *cache_root*."""

    root = Path(cache_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    identifier = job_id or uuid.uuid4().hex
    if not identifier or any(char not in "0123456789abcdefghijklmnopqrstuvwxyz-_"
                             for char in identifier.casefold()):
        raise BackgroundProtocolError("Invalid background job identifier")
    directory = root / identifier
    directory.mkdir(parents=False, exist_ok=False)
    return JobPaths(
        job_id=identifier,
        directory=directory,
        manifest=directory / MANIFEST_FILENAME,
        status=directory / STATUS_FILENAME,
        result=directory / RESULT_FILENAME,
        output_blend=directory / OUTPUT_FILENAME,
        cancel_request=directory / CANCEL_FILENAME,
        log=directory / LOG_FILENAME,
    )


def paths_from_manifest(manifest_path: os.PathLike[str] | str) -> JobPaths:
    """Reconstruct conventional job paths from a manifest path."""

    manifest = Path(manifest_path).expanduser().resolve()
    directory = manifest.parent
    return JobPaths(
        job_id=directory.name,
        directory=directory,
        manifest=manifest,
        status=directory / STATUS_FILENAME,
        result=directory / RESULT_FILENAME,
        output_blend=directory / OUTPUT_FILENAME,
        cancel_request=directory / CANCEL_FILENAME,
        log=directory / LOG_FILENAME,
    )


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    raise BackgroundProtocolError(
        f"Unsupported manifest value: {type(value).__name__}")


def make_manifest(paths: JobPaths, source_path: os.PathLike[str] | str,
                  addon_directory: os.PathLike[str] | str,
                  options: Mapping[str, Any] | None = None,
                  image_search_root: os.PathLike[str] | str | None = None,
                  root_collection_name: str | None = None) -> dict[str, Any]:
    """Build a validated, JSON-serializable worker manifest."""

    source = Path(source_path).expanduser().resolve()
    addon_dir = Path(addon_directory).expanduser().resolve()
    root_name = root_collection_name or (
        f"{source.stem} [Background {paths.job_id[:8]}]")
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "job_id": paths.job_id,
        "source_path": str(source),
        "addon_directory": str(addon_dir),
        "image_search_root": str(
            Path(image_search_root).expanduser().resolve()
            if image_search_root else source.parent
        ),
        "output_blend": str(paths.output_blend),
        "status_path": str(paths.status),
        "result_path": str(paths.result),
        "cancel_path": str(paths.cancel_request),
        "log_path": str(paths.log),
        "root_collection_name": str(root_name),
        "options": _json_safe(dict(options or {})),
        "created_at": time.time(),
    }
    return validate_manifest(manifest)


def validate_manifest(payload: Mapping[str, Any], *,
                      require_source: bool = True) -> dict[str, Any]:
    """Validate and normalize a manifest received by a worker."""

    if not isinstance(payload, Mapping):
        raise BackgroundProtocolError("Manifest must be a JSON object")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise BackgroundProtocolError("Unsupported background protocol version")
    required = (
        "job_id", "source_path", "addon_directory", "output_blend",
        "status_path", "result_path", "cancel_path", "log_path",
        "root_collection_name", "options",
    )
    missing = [key for key in required if key not in payload]
    if missing:
        raise BackgroundProtocolError(
            "Manifest is missing: " + ", ".join(missing))

    source = Path(str(payload["source_path"])).expanduser().resolve()
    if source.suffix.casefold() != ".max":
        raise BackgroundProtocolError("Background import only accepts .max files")
    if require_source and not source.is_file():
        raise BackgroundProtocolError(f"MAX file does not exist: {source}")

    addon_dir = Path(str(payload["addon_directory"])).expanduser().resolve()
    if require_source and not addon_dir.is_dir():
        raise BackgroundProtocolError(
            f"Add-on directory does not exist: {addon_dir}")

    normalized = dict(payload)
    normalized["source_path"] = str(source)
    normalized["addon_directory"] = str(addon_dir)
    normalized["image_search_root"] = str(Path(str(
        payload.get("image_search_root") or source.parent
    )).expanduser().resolve())
    for key in ("output_blend", "status_path", "result_path", "cancel_path", "log_path"):
        normalized[key] = str(Path(str(payload[key])).expanduser().resolve())
    normalized["root_collection_name"] = str(payload["root_collection_name"])
    normalized["options"] = _json_safe(dict(payload.get("options") or {}))
    return normalized


def atomic_write_json(path: os.PathLike[str] | str,
                      payload: Mapping[str, Any]) -> None:
    """Atomically replace a JSON file, so readers never see partial JSON."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp",
        dir=str(destination.parent), text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                _json_safe(dict(payload)), handle, ensure_ascii=False,
                indent=2, sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        # Windows can reject replacement while the foreground process has the
        # previous JSON file open for a very short read.  Retrying the atomic
        # replace keeps that harmless reader/writer race from killing a job.
        for attempt in range(7):
            try:
                os.replace(temporary_name, destination)
                break
            except PermissionError:
                if attempt >= 6:
                    raise
                time.sleep(0.01 * (2 ** attempt))
    except BaseException:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def read_json(path: os.PathLike[str] | str,
              default: Any = None) -> Any:
    """Read JSON, returning *default* when it is absent or mid-replacement."""

    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, PermissionError, json.JSONDecodeError, OSError):
        return default


def make_status(job_id: str, state: str, *, progress: float = 0.0,
                message: str = "", **details: Any) -> dict[str, Any]:
    """Create a normalized status record."""

    state = str(state).upper()
    if state not in ALL_STATES:
        raise BackgroundProtocolError(f"Unknown background state: {state}")
    record = {
        "schema_version": SCHEMA_VERSION,
        "job_id": str(job_id),
        "state": state,
        "progress": max(0.0, min(1.0, float(progress))),
        "message": str(message),
        "updated_at": time.time(),
    }
    record.update(_json_safe(details))
    return record


def write_status(path: os.PathLike[str] | str, job_id: str, state: str,
                 *, progress: float = 0.0, message: str = "",
                 **details: Any) -> dict[str, Any]:
    record = make_status(
        job_id, state, progress=progress, message=message, **details)
    atomic_write_json(path, record)
    return record


def build_blender_command(binary_path: os.PathLike[str] | str,
                          worker_path: os.PathLike[str] | str,
                          manifest_path: os.PathLike[str] | str) -> list[str]:
    """Return the isolated Blender worker command."""

    return [
        os.fspath(binary_path),
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code", "91",
        "--python", os.fspath(worker_path),
        "--", os.fspath(manifest_path),
    ]


def request_cancel(path: os.PathLike[str] | str) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.touch(exist_ok=True)


def cleanup_job(directory: os.PathLike[str] | str) -> bool:
    """Remove one job directory without ever deleting its cache root."""

    path = Path(directory)
    if not path.exists():
        return True
    if path == path.parent or not path.name:
        raise BackgroundProtocolError("Refusing to remove an unsafe job path")
    try:
        shutil.rmtree(path)
    except OSError:
        return False
    return True
