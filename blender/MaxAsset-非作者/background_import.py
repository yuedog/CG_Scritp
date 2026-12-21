# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Foreground controller for isolated Blender background imports.

The controller only launches and polls a subprocess.  It does not use Python
threads, because Blender data and operators are not thread-safe.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import atexit
import hashlib
import json
import os
import subprocess
import time
import traceback

import bpy
from bpy.app.handlers import persistent
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    StringProperty,
)

from . import background_protocol as protocol, blend_cache, temp_storage
from .i18n import _


_previous_atexit_cleanup = globals().get("_atexit_cleanup")


POLL_INTERVAL = 0.35
EXIT_RESULT_RETRY_SECONDS = 0.9
CLEANUP_RETRY_BASE_SECONDS = 0.25
CLEANUP_RETRY_MAX_SECONDS = 4.0
CLEANUP_MAX_ATTEMPTS = 8
CLEANUP_MAX_AGE_SECONDS = 45.0
OBJECT_FILTER_ITEMS = (
    ('MATERIAL', "Material", "", 'MATERIAL_DATA', 0x1),
    ('UV', "UV Maps", "", 'UV_DATA', 0x2),
    ('PRIMITIVE', "Primitive", "", 'CUBE', 0x4),
    ('EMPTY', "Empty", "", 'EMPTY_AXIS', 0x8),
    ('ARMATURE', "Armature", "", 'ARMATURE_DATA', 0x10),
    ('LIGHT', "Lights", "", 'LIGHT_DATA', 0x20),
    ('CAMERA', "Cameras", "", 'CAMERA_DATA', 0x40),
)
DEFAULT_OBJECT_FILTER = {
    'MATERIAL', 'UV', 'PRIMITIVE', 'EMPTY', 'ARMATURE', 'LIGHT', 'CAMERA',
}


class BackgroundImportBusyError(RuntimeError):
    pass


@dataclass
class _ActiveJob:
    paths: protocol.JobPaths
    source_path: Path
    process: subprocess.Popen
    log_handle: Any
    manifest: dict[str, Any]
    last_status: dict[str, Any]
    target_scene: Any
    cleanup_temporary_files: bool = True
    archive_cache_directory: Path | None = None
    managed_root: Path | None = None
    cache_request: blend_cache.CacheRequest | None = None
    precache_only: bool = False
    cancel_requested_at: float | None = None
    terminate_requested_at: float | None = None
    exit_observed_at: float | None = None
    applying: bool = False


@dataclass
class _CleanupItem:
    directory: Path
    managed_root: Path
    attempts: int
    queued_at: float
    next_attempt_at: float


_active_job: _ActiveJob | None = None
_timer_registered = False
_last_result: dict[str, Any] = {}
_last_apply_traceback = ""
_cleanup_queue: list[_CleanupItem] = []
_cleanup_failures: list[str] = []
_pending_imports: list[dict[str, Any]] = []
_batch_results: list[dict[str, Any]] = []
_batch_total = 0
_batch_active = False
_conversion_cache_implementation_id: str | None = None


def _save_import_report(record: dict[str, Any]) -> None:
    """Keep diagnostics outside disposable worker folders, including on failure."""
    try:
        directory = Path(bpy.utils.user_resource(
            'CONFIG', path='MaxAsset/import_reports', create=True))
        report = dict(record)
        report.update({
            "recorded_at": time.time(),
            "blender_version": bpy.app.version_string,
            "context_mode": getattr(bpy.context, "mode", ""),
            "render_engine": getattr(
                getattr(bpy.context.scene, "render", None), "engine", ""),
        })
        destination = directory / 'latest.json'
        report['report_path'] = str(destination)
        protocol.atomic_write_json(destination, report)
        record['report_path'] = str(destination)
        # Keep failures even when a later retry succeeds. Bounded to ten reports.
        if report.get('state') == 'FAILED' or report.get('failed_source_paths'):
            failure = directory / f'failure-{time.time_ns()}.json'
            protocol.atomic_write_json(failure, report)
            previous = sorted(directory.glob('failure-*.json'))
            for path in previous[:-10]:
                path.unlink(missing_ok=True)
    except Exception as exc:
        # Reporting must never turn an otherwise successful import into failure.
        print(f'MaxAsset: Could not retain import diagnostics: {exc}')


def conversion_cache_implementation_id() -> str:
    """Return a stable digest of files that can change imported scene data.

    MaxAsset sometimes ships a hot-fix while retaining the same public version
    number.  Version-only cache keys therefore reused stale transforms and
    materials after an update.  Hashing the installed converter once per
    Blender session makes those cache entries self-invalidating without asking
    the user to find and delete internal cache folders.
    """

    global _conversion_cache_implementation_id
    if _conversion_cache_implementation_id is not None:
        return _conversion_cache_implementation_id

    addon_root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    suffixes = {
        ".py", ".json", ".blend", ".pyd", ".so", ".dylib", ".dll",
    }
    for path in sorted(
            (candidate for candidate in addon_root.rglob("*")
             if candidate.is_file()),
            key=lambda candidate: candidate.relative_to(addon_root).as_posix()):
        relative = path.relative_to(addon_root)
        if "__pycache__" in relative.parts or path.suffix.casefold() not in suffixes:
            continue
        encoded_name = relative.as_posix().encode("utf-8", errors="surrogatepass")
        digest.update(len(encoded_name).to_bytes(4, "little"))
        digest.update(encoded_name)
        try:
            size = path.stat().st_size
            digest.update(int(size).to_bytes(8, "little", signed=False))
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError as exc:
            digest.update(type(exc).__name__.encode("ascii", errors="replace"))

    _conversion_cache_implementation_id = digest.hexdigest()
    return _conversion_cache_implementation_id


def _cache_root() -> Path:
    return temp_storage.storage_root(
        "background_jobs", bpy_module=bpy)


def persistent_cache_root(context=None) -> Path:
    """Return the transfer-cache root below the Temporary Files location."""

    return temp_storage.storage_root(
        "blend_cache", context, bpy_module=bpy)


def persistent_cache_enabled(context=None) -> bool:
    """Compatibility API: conversion caching is always available."""

    del context
    return True


def persistent_cache_limit_bytes(context=None) -> int:
    """Return the fixed automatic conversion-cache limit (128 GiB)."""

    del context
    return 128 * (1024 ** 3)


def _build_cache_request(
        source: Path, options: Mapping[str, Any],
        archive_cache: Path | None, *, force: bool = False,
) -> blend_cache.CacheRequest | None:
    if not force and not persistent_cache_enabled():
        return None
    try:
        from . import __version__ as addon_version
        return blend_cache.build_request(
            persistent_cache_root(), source,
            options=options,
            addon_version=str(addon_version),
            blender_version=tuple(bpy.app.version),
            implementation_id=conversion_cache_implementation_id(),
            archive_cache_directory=archive_cache,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"MaxAsset: persistent blend cache unavailable: {exc}")
        return None


def _redraw() -> None:
    window_manager = getattr(bpy.context, "window_manager", None)
    if window_manager is None:
        return
    for window in window_manager.windows:
        screen = getattr(window, "screen", None)
        if screen is None:
            continue
        for area in screen.areas:
            if area.type in {'VIEW_3D', 'FILE_BROWSER', 'PROPERTIES'}:
                area.tag_redraw()


def _publish(state: str, progress: float, message: str,
             source_path: str = "") -> None:
    window_manager = getattr(bpy.context, "window_manager", None)
    if window_manager is not None and hasattr(
            window_manager, "max_background_import_state"):
        window_manager.max_background_import_state = state
        window_manager.max_background_import_progress = max(
            0.0, min(1.0, float(progress)))
        window_manager.max_background_import_message = message
        if source_path:
            window_manager.max_background_import_source = source_path
    _redraw()


def _ensure_timer() -> None:
    global _timer_registered
    if _timer_registered:
        return
    bpy.app.timers.register(
        _background_timer, first_interval=POLL_INTERVAL, persistent=False)
    _timer_registered = True


def _close_log(job: _ActiveJob) -> None:
    try:
        job.log_handle.close()
    except (AttributeError, OSError):
        pass


def _log_tail(path: Path, limit: int = 12000) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit), os.SEEK_SET)
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _queue_cleanup(path: Path, managed_root: Path | None = None) -> None:
    directory = Path(path).expanduser().resolve(strict=False)
    root = Path(managed_root or directory.parent).expanduser().resolve(
        strict=False)
    for queued in _cleanup_queue:
        if queued.directory == directory and queued.managed_root == root:
            return
    try:
        removed = temp_storage.remove_managed_directory(
            directory, root, retries=1)
    except ValueError as exc:
        print(f"MaxAsset: skipped unsafe temporary cleanup: {exc}")
        return
    if not removed:
        now = time.monotonic()
        _cleanup_queue.append(_CleanupItem(
            directory=directory,
            managed_root=root,
            attempts=1,
            queued_at=now,
            next_attempt_at=now + CLEANUP_RETRY_BASE_SECONDS,
        ))


def _retry_cleanup(*, force: bool = False) -> None:
    now = time.monotonic()
    remaining = []
    for item in _cleanup_queue:
        if not force and item.next_attempt_at > now:
            remaining.append(item)
            continue
        try:
            removed = temp_storage.remove_managed_directory(
                item.directory, item.managed_root, retries=1)
        except ValueError as exc:
            print(f"MaxAsset: skipped unsafe temporary cleanup: {exc}")
            continue
        if not removed:
            item.attempts += 1
            expired = (
                item.attempts >= CLEANUP_MAX_ATTEMPTS
                or now - item.queued_at >= CLEANUP_MAX_AGE_SECONDS
            )
            if expired:
                warning = (
                    "Could not delete locked temporary directory after "
                    f"{item.attempts} attempts: {item.directory}")
                print(f"MaxAsset: {warning}")
                _cleanup_failures.append(warning)
                continue
            delay = min(
                CLEANUP_RETRY_BASE_SECONDS * (2 ** (item.attempts - 1)),
                CLEANUP_RETRY_MAX_SECONDS,
            )
            item.next_attempt_at = now + delay
            remaining.append(item)
    _cleanup_queue[:] = remaining


def _reset_batch_state() -> None:
    global _batch_active, _batch_total
    _batch_active = False
    _batch_total = 0
    _batch_results.clear()


def _begin_batch(total: int) -> None:
    global _batch_active, _batch_total
    _batch_results.clear()
    _batch_total = max(0, int(total))
    _batch_active = True


def _batch_summary(
        records: list[Mapping[str, Any]], total: int) -> dict[str, Any]:
    """Build the public terminal result for a sequential import batch."""

    jobs = [dict(record) for record in records]
    counts = {
        state: sum(str(job.get("state", "")).upper() == state for job in jobs)
        for state in ("FINISHED", "PARTIAL", "FAILED", "CANCELLED")
    }
    successful = counts["FINISHED"] + counts["PARTIAL"]
    if successful and (
            counts["PARTIAL"] or counts["FAILED"] or counts["CANCELLED"]):
        state = "PARTIAL"
    elif counts["FAILED"]:
        state = "FAILED"
    elif counts["CANCELLED"]:
        state = "CANCELLED"
    else:
        state = "FINISHED"

    warnings = []
    for job in jobs:
        warnings.extend(str(item) for item in (job.get("warnings") or []))
        job_state = str(job.get("state", "")).upper()
        if job_state in {"FAILED", "CANCELLED"} and job.get("message"):
            warnings.append(
                f"{Path(str(job.get('source_path') or '')).name}: "
                f"{job['message']}")
    warnings = list(dict.fromkeys(filter(None, warnings)))
    cache_hits = sum(bool(job.get("cache_hit")) for job in jobs)
    prepared_count = sum(bool(job.get("precache_only")) for job in jobs)
    if jobs and prepared_count == len(jobs):
        message = _(
            "Persistent cache: %d ready, %d partial, %d failed, %d cancelled"
        ) % (
            counts["FINISHED"], counts["PARTIAL"],
            counts["FAILED"], counts["CANCELLED"],
        )
    else:
        message = _(
            "Background batch: %d finished, %d partial, %d failed, %d cancelled"
        ) % (
            counts["FINISHED"], counts["PARTIAL"],
            counts["FAILED"], counts["CANCELLED"],
        )
        if cache_hits:
            message += _(" · %d from cache") % cache_hits
    first_job_id = next(
        (str(job.get("job_id")) for job in jobs if job.get("job_id")), "")
    completed_sources = [
        str(job.get("source_path")) for job in jobs
        if str(job.get("state", "")).upper() in {"FINISHED", "PARTIAL"}
        and job.get("source_path")
    ]
    return {
        "job_id": first_job_id,
        "batch": True,
        "state": state,
        "outcome": state,
        "message": message,
        "total": max(int(total), len(jobs)),
        "completed": len(jobs),
        "counts": counts,
        "object_count": sum(int(job.get("object_count") or 0) for job in jobs),
        "warnings": warnings,
        "cache_hits": cache_hits,
        "precache_count": prepared_count,
        "jobs": jobs,
        "source_path": str(jobs[0].get("source_path") or "") if jobs else "",
        "completed_source_paths": completed_sources,
        "failed_source_paths": [
            str(job.get("source_path")) for job in jobs
            if str(job.get("state", "")).upper() == "FAILED"
            and job.get("source_path")
        ],
    }


def _finalize_batch() -> None:
    global _last_result
    if not _batch_active or _active_job is not None or _pending_imports:
        return
    summary = _batch_summary(_batch_results, _batch_total)
    archive_jobs = [
        job for job in _batch_results
        if job.get("archive_cache_directory")
    ]
    if archive_jobs:
        try:
            from . import zip_import
            cleanup_reports = []
            for cleanup_requested in (True, False):
                cache_directories = [
                    job.get("archive_cache_directory")
                    for job in archive_jobs
                    if bool(job.get(
                        "cleanup_temporary_files", True))
                    == cleanup_requested
                ]
                cleanup_reports.extend(zip_import.finalize_archive_caches(
                    cache_directories,
                    context=bpy.context,
                    require_all_imported=True,
                    cleanup_requested=cleanup_requested,
                ))
            cleanup_errors = [
                error for report in cleanup_reports
                for error in (report.errors or [])
            ]
            summary["archive_cleanup"] = [
                {
                    "cache_directory": report.cache_directory,
                    "removed": report.removed,
                    "deferred": report.deferred,
                    "packed_images": report.packed_images,
                    "embedded_ies_profiles": report.embedded_ies_profiles,
                    "errors": list(report.errors or []),
                }
                for report in cleanup_reports
            ]
            if cleanup_errors:
                summary["warnings"] = list(dict.fromkeys([
                    *summary.get("warnings", []),
                    _("Temporary archive files were kept: %s")
                    % cleanup_errors[0],
                ]))
                if summary["state"] == "FINISHED":
                    summary["state"] = "PARTIAL"
                    summary["outcome"] = "PARTIAL"
        except Exception as exc:
            summary["warnings"] = list(dict.fromkeys([
                *summary.get("warnings", []),
                _("Temporary archive cleanup failed: %s") % exc,
            ]))
            if summary["state"] == "FINISHED":
                summary["state"] = "PARTIAL"
                summary["outcome"] = "PARTIAL"
    _save_import_report(summary)
    _last_result = summary
    _reset_batch_state()
    progress = 1.0 if summary["state"] in {"FINISHED", "PARTIAL"} else 0.0
    _publish(
        summary["state"], progress, summary["message"],
        summary.get("source_path", ""),
    )


def _queued_terminal_record(
        item: Mapping[str, Any], state: str, message: str) -> dict[str, Any]:
    return {
        "job_id": "",
        "state": state,
        "outcome": state,
        "message": message,
        "source_path": str(item.get("filepath") or ""),
        "object_count": 0,
        "warnings": [message] if state != "FINISHED" else [],
        "archive_cache_directory": str(
            item.get("archive_cache_directory") or ""),
        "cleanup_temporary_files": bool(
            item.get("cleanup_temporary_files", True)),
        "precache_only": bool(item.get("precache_only", False)),
    }


def _mark_zip_entry_imported(source_path: os.PathLike[str] | str) -> int:
    """Update matching archive-list entries after a transfer was applied."""

    window_manager = getattr(bpy.context, "window_manager", None)
    entries = getattr(window_manager, "max_zip_entries", None)
    if entries is None:
        return 0
    target = os.path.normcase(os.path.abspath(os.fspath(source_path)))
    marked = 0
    for entry in entries:
        value = getattr(entry, "filepath", "")
        if not value:
            continue
        candidate = os.path.normcase(os.path.abspath(os.fspath(value)))
        if candidate != target:
            continue
        entry.imported = True
        entry.selected = False
        try:
            from .asset_browser import record_import_history
            source = str(getattr(entry, "archive_path", "") or value)
            record_import_history(source, bpy.context)
        except (AttributeError, ImportError, ReferenceError, RuntimeError,
                TypeError, ValueError):
            pass
        marked += 1
    return marked


def _finish_job(job: _ActiveJob, state: str, message: str,
                result: Mapping[str, Any] | None = None) -> None:
    global _active_job, _last_result
    process = job.process
    if process.poll() is None:
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
    _close_log(job)
    record = dict(result or {})
    record.update({
        "job_id": job.paths.job_id,
        "state": state,
        "outcome": state,
        "message": message,
        "source_path": str(job.source_path),
        "archive_cache_directory": str(
            job.archive_cache_directory or ""),
        "cleanup_temporary_files": job.cleanup_temporary_files,
    })
    if state == "FAILED" and "log_tail" not in record:
        record["log_tail"] = _log_tail(job.paths.log)
    record["worker_return_code"] = process.poll()
    record["last_worker_status"] = dict(job.last_status)
    _save_import_report(record)
    if state in {"FINISHED", "PARTIAL"} and not job.precache_only:
        marked = _mark_zip_entry_imported(job.source_path)
        if marked:
            record["zip_entries_marked_imported"] = marked
        elif job.archive_cache_directory is None:
            try:
                from .asset_browser import record_import_history
                record_import_history(job.source_path, bpy.context)
            except (AttributeError, ImportError, ReferenceError, RuntimeError,
                    TypeError, ValueError):
                pass
    if _batch_active:
        _batch_results.append(record)
    else:
        _last_result = record
    try:
        protocol.write_status(
            job.paths.status, job.paths.job_id, state,
            progress=1.0 if state in {"FINISHED", "PARTIAL"} else 0.0,
            message=message,
            outcome=state,
        )
    except OSError:
        pass
    _active_job = None
    if job.cleanup_temporary_files:
        _queue_cleanup(
            job.paths.directory,
            job.managed_root or job.paths.directory.parent,
        )
    if _batch_active:
        _start_next_pending()
        _finalize_batch()
    else:
        _publish(
            state, 1.0 if state in {"FINISHED", "PARTIAL"} else 0.0,
            message, str(job.source_path),
        )


def _append_transfer_data(
        blend_path: Path, root_name: str, target_scene_name: str, *,
        place_at_cursor: bool = False,
        cursor_location=(0.0, 0.0, 0.0)) -> None:
    """Append a transfer collection; called inside an undoable operator."""

    if not blend_path.is_file():
        raise RuntimeError("Background transfer file is missing")
    objects_before = set(bpy.data.objects)
    materials_before = set(bpy.data.materials)
    with bpy.data.libraries.load(str(blend_path), link=False) as (
            data_from, data_to):
        if root_name not in data_from.collections:
            raise RuntimeError(
                f"Transfer collection was not found: {root_name}")
        data_to.collections = [root_name]
    root = data_to.collections[0] if data_to.collections else None
    if root is None:
        raise RuntimeError("Could not load the background transfer collection")
    target_scene = bpy.data.scenes.get(target_scene_name)
    if target_scene is None:
        raise RuntimeError(
            f"The target scene no longer exists: {target_scene_name}")
    target_scene.collection.children.link(root)

    # Restore only the staged descriptor, never the World itself.  Loading the
    # referenced image now ensures archive cleanup can pack it before deleting
    # the worker/extraction directory.
    from .import_max import (
        set_scene_camera_if_empty,
        transfer_pending_world_environment,
    )
    transfer_pending_world_environment(root, target_scene)
    set_scene_camera_if_empty(target_scene, root.all_objects)

    # A background transfer carries its Geometry Nodes data-blocks with the
    # appended collection. Reuse canonical bundled Geometry Nodes groups
    # instead of accumulating .001/.002 copies after every import.
    from .import_max import (
        consolidate_curve_to_mesh_groups,
        consolidate_smart_boolean_groups,
    )
    try:
        consolidate_smart_boolean_groups(root.all_objects)
        consolidate_curve_to_mesh_groups(root.all_objects)
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError) as exc:
        # De-duplication is a housekeeping optimization; never discard an
        # otherwise complete background import if a future Blender API changes.
        print("MaxAsset: Geometry Nodes group cleanup skipped: %s" % exc)

    # A freshly appended hierarchy has valid local transforms, but its world
    # matrices can remain stale (often identity) until the target dependency
    # graph is evaluated.  Cursor placement must preserve the imported root's
    # own transform instead of replacing that unevaluated placeholder.
    target_view_layer = next(iter(target_scene.view_layers), None)
    if target_view_layer is not None:
        target_view_layer.update()

    if place_at_cursor:
        from .asset_browser import place_new_objects_at_location
        place_new_objects_at_location(objects_before, cursor_location)
        if target_view_layer is not None:
            target_view_layer.update()

    # Materials created in the headless worker carry a pending marker.  Once
    # appended into the interactive Blender process they can safely be handed
    # to the optional Node Arrange extension.
    new_materials = [
        material for material in bpy.data.materials
        if material not in materials_before
    ]

    # Workers intentionally stay renderer-neutral. Once their data reaches
    # the interactive target Scene, select the backend from that Scene's
    # current Render Engine and create native V-Ray data when requested.
    try:
        from .vray_native_import import (
            convert_imported_data,
            schedule_imported_native_link_repair,
        )
        convert_imported_data(
            target_scene,
            objects=tuple(root.all_objects),
            materials=new_materials,
        )
        # Appending an already-native V-Ray graph can trigger a second V-Ray
        # dynamic-socket update in the interactive process.  Queue a safe,
        # missing-edges-only repair after the hand-off; this never overwrites
        # a user-created connection.
        schedule_imported_native_link_repair(new_materials)
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        print("MaxAsset: V-Ray background handoff skipped: %s" % exc)

    # The worker cache is intentionally renderer-neutral.  Add Cycles-only
    # adaptive displacement after the collection reaches its target Scene so
    # the same cached transfer remains safe for Eevee and V-Ray imports.
    try:
        from .import_max import configure_cycles_adaptive_displacement
        adaptive_report = configure_cycles_adaptive_displacement(
            target_scene, tuple(root.all_objects))
        if adaptive_report.get('errors'):
            print(
                "MaxAsset: Cycles adaptive displacement warning(s): %s" %
                " | ".join(adaptive_report['errors'][:8]))
    except (ImportError, ReferenceError, RuntimeError, TypeError,
            ValueError) as exc:
        print("MaxAsset: Cycles adaptive displacement skipped: %s" % exc)

    from .node_arrange_bridge import queue_materials
    queue_materials(
        material for material in new_materials
        if not bool(material.get('maxasset_vray_native', False))
    )

    # Match normal import behaviour: make the imported result easy to find.
    if bpy.context.scene != target_scene:
        return
    try:
        for selected in bpy.context.selected_objects:
            selected.select_set(False)
        for obj in root.all_objects:
            obj.select_set(True)
        first = next(iter(root.all_objects), None)
        if first is not None:
            bpy.context.view_layer.objects.active = first
    except (AttributeError, RuntimeError):
        pass


def _consume_cache_hit(
        entry: blend_cache.CacheEntry, source: Path, target_scene, *,
        options: Mapping[str, Any], precache_only: bool,
        archive_cache: Path | None, cleanup_temporary_files: bool,
) -> str:
    """Apply or acknowledge one valid cache entry without launching Blender."""

    global _last_result
    metadata = dict(entry.metadata)
    if not precache_only:
        operator_result = bpy.ops.max.background_import_apply(
            'EXEC_DEFAULT',
            blend_filepath=str(entry.blend_path),
            root_collection_name=entry.root_collection_name,
            target_scene_name=target_scene.name,
            place_at_cursor=bool(options.get("place_at_cursor", False)),
            cursor_location=options.get(
                "cursor_location", (0.0, 0.0, 0.0)),
        )
        if "FINISHED" not in operator_result:
            raise RuntimeError("Could not apply the cached MAX asset")
        _mark_zip_entry_imported(source)

    outcome = str(metadata.get("outcome") or "FINISHED").upper()
    if outcome not in {"FINISHED", "PARTIAL"}:
        outcome = "FINISHED"
    object_count = int(metadata.get("object_count") or 0)
    message = (
        _("Prepared cached asset: %s") % source.name
        if precache_only else
        _("Imported %d object(s) from persistent cache") % object_count
    )
    record = {
        "job_id": f"cache-{entry.request.key[:12]}",
        "state": outcome,
        "outcome": outcome,
        "message": message,
        "source_path": str(source),
        "output_blend": str(entry.blend_path),
        "root_collection_name": entry.root_collection_name,
        "object_count": object_count,
        "mesh_count": int(metadata.get("mesh_count") or 0),
        "material_count": int(metadata.get("material_count") or 0),
        "image_count": int(metadata.get("image_count") or 0),
        "warnings": list(metadata.get("warnings") or ()),
        "cache_key": entry.request.key,
        "cache_hit": True,
        "precache_only": bool(precache_only),
        "archive_cache_directory": str(archive_cache or ""),
        "cleanup_temporary_files": bool(cleanup_temporary_files),
    }
    _save_import_report(record)
    if _batch_active:
        _batch_results.append(record)
    else:
        _last_result = record
        _publish(outcome, 1.0, message, str(source))
    return record["job_id"]


def _append_transfer(job: _ActiveJob,
                     result: Mapping[str, Any]) -> None:
    blend_path = Path(str(result.get("output_blend") or job.paths.output_blend))
    root_name = str(result.get("root_collection_name") or
                    job.manifest["root_collection_name"])
    if not blend_path.is_file():
        raise RuntimeError("Background transfer file is missing")
    try:
        target_scene_name = job.target_scene.name
    except (AttributeError, ReferenceError):
        raise RuntimeError("The background import target scene was deleted")
    if bpy.data.scenes.get(target_scene_name) != job.target_scene:
        raise RuntimeError("The background import target scene was deleted")
    _publish(
        "APPLYING", 0.96, _("Adding imported objects to the current file"),
        str(job.source_path),
    )
    operator_result = bpy.ops.max.background_import_apply(
        'EXEC_DEFAULT',
        blend_filepath=str(blend_path),
        root_collection_name=root_name,
        target_scene_name=target_scene_name,
        place_at_cursor=bool(
            job.manifest.get("options", {}).get("place_at_cursor", False)),
        cursor_location=job.manifest.get("options", {}).get(
            "cursor_location", (0.0, 0.0, 0.0)),
    )
    if "FINISHED" not in operator_result:
        raise RuntimeError("Could not apply the background transfer")


def _process_cancellation(job: _ActiveJob, now: float) -> bool:
    if job.cancel_requested_at is None:
        return False
    if job.process.poll() is not None:
        _finish_job(job, "CANCELLED", "Background import cancelled")
        return True
    if now - job.cancel_requested_at >= 0.75 and (
            job.terminate_requested_at is None):
        try:
            job.process.terminate()
        except OSError:
            pass
        job.terminate_requested_at = now
    elif job.terminate_requested_at is not None and (
            now - job.terminate_requested_at >= 1.5):
        try:
            job.process.kill()
        except OSError:
            pass
    return False


def _result_is_ready(job: _ActiveJob, result: Mapping[str, Any] | None) -> bool:
    if not isinstance(result, Mapping):
        return False
    outcome = str(result.get("outcome") or "").upper()
    if outcome not in {"FINISHED", "PARTIAL"}:
        return False
    blend_path = Path(str(result.get("output_blend") or job.paths.output_blend))
    root_name = str(result.get("root_collection_name") or
                    job.manifest.get("root_collection_name") or "")
    return bool(root_name and blend_path.is_file())


def _defer_incomplete_exit(job: _ActiveJob, now: float) -> bool:
    """Allow atomic result/status replacement to settle after process exit."""

    if job.exit_observed_at is None:
        job.exit_observed_at = now
        return True
    return now - job.exit_observed_at < EXIT_RESULT_RETRY_SECONDS


def _result_with_exit_status(
        result: Mapping[str, Any], return_code: int) -> dict[str, Any]:
    adjusted = dict(result)
    if return_code == 0:
        return adjusted
    warnings = adjusted.get("warnings") or []
    if isinstance(warnings, str):
        warnings = [warnings]
    else:
        warnings = list(warnings)
    warnings.append(f"Background Blender exited with code {return_code}")
    adjusted["warnings"] = list(dict.fromkeys(warnings))
    adjusted["worker_exit_code"] = return_code
    adjusted["outcome"] = "PARTIAL"
    return adjusted


def _apply_completed_result(
        job: _ActiveJob, result: Mapping[str, Any]) -> None:
    job.applying = True
    prepared_result = dict(result or {})
    cache_entry = None
    if job.cache_request is not None:
        try:
            cache_entry = blend_cache.publish_entry(
                job.cache_request,
                Path(str(prepared_result.get("output_blend") or
                         job.paths.output_blend)),
                root_collection_name=str(
                    prepared_result.get("root_collection_name") or
                    job.manifest["root_collection_name"]),
                result=prepared_result,
            )
            prepared_result.update({
                "output_blend": str(cache_entry.blend_path),
                "root_collection_name": cache_entry.root_collection_name,
                "cache_key": job.cache_request.key,
                "cache_hit": False,
                "cache_published": True,
            })
            blend_cache.prune_cache(
                persistent_cache_root(),
                persistent_cache_limit_bytes(),
                protected_keys={job.cache_request.key},
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            if job.precache_only:
                _finish_job(
                    job, "FAILED",
                    f"Could not save persistent cache: {exc}",
                    prepared_result,
                )
                return
            warnings = list(prepared_result.get("warnings") or ())
            warnings.append(f"Persistent blend cache was not saved: {exc}")
            prepared_result["warnings"] = list(dict.fromkeys(warnings))

    if job.precache_only:
        if cache_entry is None:
            _finish_job(
                job, "FAILED", "Persistent cache was not created",
                prepared_result,
            )
            return
        outcome = str(prepared_result.get("outcome", "FINISHED")).upper()
        if outcome not in {"FINISHED", "PARTIAL"}:
            outcome = "PARTIAL"
        prepared_result["precache_only"] = True
        _finish_job(
            job, outcome,
            f"Prepared cached asset: {job.source_path.name}",
            prepared_result,
        )
        return
    try:
        _append_transfer(job, prepared_result)
    except BaseException as exc:
        failed_result = dict(prepared_result)
        failed_result["apply_error"] = str(exc)
        failed_result["traceback"] = traceback.format_exc()
        failed_result["apply_traceback"] = _last_apply_traceback
        failed_result["worker_object_count"] = int(
            failed_result.get("object_count") or 0)
        failed_result["object_count"] = 0
        _finish_job(
            job, "FAILED", _("Could not add background result: %s") % exc,
            failed_result,
        )
        return
    outcome = str(prepared_result.get("outcome", "FINISHED")).upper()
    if outcome not in {"FINISHED", "PARTIAL"}:
        outcome = "PARTIAL"
    object_count = int(prepared_result.get("object_count", 0))
    message = _("Imported %d object(s) in background") % object_count
    warnings = prepared_result.get("warnings") or []
    if warnings:
        message += _(" with %d warning(s)") % len(warnings)
    _finish_job(job, outcome, message, prepared_result)


def _poll_active_job() -> None:
    job = _active_job
    if job is None:
        return
    now = time.monotonic()
    if _process_cancellation(job, now):
        return
    if job.cancel_requested_at is not None:
        return

    status = protocol.read_json(job.paths.status, default={})
    if isinstance(status, dict) and status.get("job_id") == job.paths.job_id:
        job.last_status = status
        state = str(status.get("state", "STARTING"))
        _publish(
            state, float(status.get("progress", 0.0)),
            str(status.get("message", _("Background import"))),
            str(job.source_path),
        )
    else:
        state = "STARTING"

    return_code = job.process.poll()
    if state == "READY":
        # The worker writes READY immediately before it exits.  Waiting until
        # the process has closed avoids sharing the .blend file on Windows.
        if return_code is None or job.applying:
            return
        result = protocol.read_json(job.paths.result, default={})
        if _result_is_ready(job, result):
            _apply_completed_result(
                job, _result_with_exit_status(result, return_code))
            return
        if _defer_incomplete_exit(job, now):
            return
        error = str(result.get("error") or
                    _("Background result was incomplete after Blender exited"))
        _finish_job(job, "FAILED", error, result)
        return

    if state in {"FAILED", "CANCELLED"}:
        if return_code is None:
            return
        result = protocol.read_json(job.paths.result, default={})
        _finish_job(
            job, state,
            str(status.get("message") or result.get("error") or
                _("Background import failed")),
            result,
        )
        return

    if return_code is not None:
        result = protocol.read_json(job.paths.result, default={})
        # A clean worker result is authoritative even if an atomic status-file
        # read briefly returned an empty mapping on Windows.
        if _result_is_ready(job, result):
            _apply_completed_result(
                job, _result_with_exit_status(result, return_code))
            return
        if _defer_incomplete_exit(job, now):
            return
        error = str(result.get("error") or
                    f"Background Blender exited with code {return_code}")
        _finish_job(job, "FAILED", error, result)


def _background_timer():
    global _timer_registered
    try:
        _retry_cleanup()
        if _active_job is None and _pending_imports:
            _start_next_pending()
        _poll_active_job()
    except BaseException as exc:
        job = _active_job
        if job is not None:
            _finish_job(job, "FAILED", f"Background controller error: {exc}",
                        {"traceback": traceback.format_exc()})
    if _active_job is not None or _pending_imports or _cleanup_queue:
        return POLL_INTERVAL
    _timer_registered = False
    return None


def background_import_busy() -> bool:
    return _active_job is not None or bool(_pending_imports)


def archive_cache_in_use(cache_directory) -> bool:
    """Return whether an active or queued worker still reads this archive."""

    if not cache_directory:
        return False
    target = os.path.normcase(str(
        Path(cache_directory).expanduser().resolve(strict=False)))
    job = _active_job
    if job is not None and job.archive_cache_directory is not None:
        active = os.path.normcase(str(
            job.archive_cache_directory.expanduser().resolve(strict=False)))
        if active == target:
            return True
    for item in _pending_imports:
        value = item.get("archive_cache_directory")
        if not value:
            continue
        queued = os.path.normcase(str(
            Path(value).expanduser().resolve(strict=False)))
        if queued == target:
            return True
    return False


def background_import_status() -> dict[str, Any]:
    """Return a copy of the current (or most recent) public job status."""

    job = _active_job
    if job is not None:
        status = dict(job.last_status)
        status.setdefault("job_id", job.paths.job_id)
        status.setdefault("source_path", str(job.source_path))
        status["busy"] = True
        if _batch_active:
            status["batch"] = True
            status["batch_total"] = _batch_total
            status["batch_completed"] = len(_batch_results)
            status["jobs"] = [dict(record) for record in _batch_results]
        return status
    result = dict(_last_result)
    result["busy"] = False
    return result


def _start_background_import_now(
        filepath: os.PathLike[str] | str, *,
        image_search_root: os.PathLike[str] | str | None = None,
        options: Mapping[str, Any] | None = None,
        cleanup_temporary_files: bool | None = None,
        archive_cache_directory: os.PathLike[str] | str | None = None,
        precache_only: bool = False,
        target_scene=None) -> str:
    """Queue one direct MAX import and return its job identifier.

    This must be called from Blender's main thread.  Archive handling should
    first extract/select a ``.max`` file, then pass that extracted path here.
    """

    global _active_job, _timer_registered, _last_apply_traceback
    _last_apply_traceback = ""
    if _active_job is not None:
        raise BackgroundImportBusyError(
            "Another MAX background import is already running")
    source = Path(filepath).expanduser().resolve()
    if source.suffix.casefold() != ".max" or not source.is_file():
        raise ValueError(f"Background import requires an existing .max file: {source}")

    target_scene = target_scene or bpy.context.scene
    cleanup_snapshot = (
        temp_storage.cleanup_enabled(bpy_module=bpy)
        if cleanup_temporary_files is None
        else bool(cleanup_temporary_files)
    )
    archive_cache = (
        Path(archive_cache_directory).expanduser().resolve()
        if archive_cache_directory else None
    )
    worker_options = dict(options or {})
    try:
        from .vray_native_import import (
            VRAY_GRAPH_CACHE_SCHEMA,
            is_vray_engine,
            vray_runtime_available,
        )
        if is_vray_engine(target_scene) and vray_runtime_available():
            # The isolated Blender process must build native V-Ray data while
            # the MAX IR is available.  Include this in the cache key so a
            # Blender-engine cache is never reused by the V-Ray backend.
            worker_options['_maxasset_vray_backend'] = True
            worker_options['_maxasset_render_engine'] = str(
                target_scene.render.engine)
            # Do not reuse a transfer .blend whose native V-Ray graph was
            # produced before a socket/layout repair.  This deliberately
            # affects only V-Ray entries; ordinary Blender-engine caches
            # remain reusable.
            worker_options['_maxasset_vray_graph_schema'] = int(
                VRAY_GRAPH_CACHE_SCHEMA)
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError):
        pass
    cache_options = dict(worker_options)
    if archive_cache is None:
        cache_options["_image_search_root"] = str(Path(
            image_search_root or source.parent).expanduser().resolve(
                strict=False))
    cache_request = _build_cache_request(
        source, cache_options, archive_cache,
        force=bool(precache_only),
    )
    if cache_request is not None and archive_cache is not None:
        # Persistent archive transfers must remain self-contained after the
        # extraction directory is removed.
        worker_options["_pack_image_search_root"] = True
    if cache_request is not None:
        cache_entry = blend_cache.load_entry(cache_request)
        if cache_entry is not None:
            try:
                return _consume_cache_hit(
                    cache_entry, source, target_scene,
                    options=worker_options,
                    precache_only=bool(precache_only),
                    archive_cache=archive_cache,
                    cleanup_temporary_files=cleanup_snapshot,
                )
            except (AttributeError, OSError, ReferenceError, RuntimeError,
                    TypeError, ValueError) as exc:
                # A syntactically valid cache may still contain a collection
                # Blender can no longer append.  Remove it and rebuild once.
                print(f"MaxAsset: rebuilding unusable blend cache: {exc}")
                try:
                    blend_cache.remove_entry(cache_request)
                except (OSError, ValueError):
                    pass
    paths = None
    job_root = _cache_root()
    log_handle = None
    process = None
    timer_was_registered = _timer_registered
    try:
        paths = protocol.create_job_paths(job_root)
        addon_directory = Path(__file__).resolve().parent
        manifest = protocol.make_manifest(
            paths, source, addon_directory,
            options=worker_options,
            image_search_root=image_search_root or source.parent,
        )
        protocol.atomic_write_json(paths.manifest, manifest)
        initial_status = protocol.write_status(
            paths.status, paths.job_id, "QUEUED", progress=0.0,
            message=_("Queued %s") % source.name,
        )
        command = protocol.build_blender_command(
            bpy.app.binary_path,
            addon_directory / "background_worker.py",
            paths.manifest,
        )
        log_handle = paths.log.open("wb")
        creation_flags = 0
        if os.name == "nt":
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen(
            command,
            cwd=str(paths.directory),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
            close_fds=(os.name != "nt"),
        )
        _active_job = _ActiveJob(
            paths=paths,
            source_path=source,
            process=process,
            log_handle=log_handle,
            manifest=manifest,
            last_status=initial_status,
            target_scene=target_scene,
            cleanup_temporary_files=cleanup_snapshot,
            archive_cache_directory=archive_cache,
            managed_root=job_root,
            cache_request=cache_request,
            precache_only=bool(precache_only),
        )
        _publish("QUEUED", 0.0, _("Queued %s") % source.name, str(source))
        _ensure_timer()
        return paths.job_id
    except BaseException:
        if _active_job is not None and _active_job.process is process:
            _active_job = None
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                except OSError:
                    pass
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass
        if paths is not None and cleanup_snapshot:
            _queue_cleanup(paths.directory, job_root)
        if _cleanup_queue and not bpy.app.timers.is_registered(
                _background_timer):
            try:
                _ensure_timer()
            except (RuntimeError, ValueError):
                pass
        if (not timer_was_registered
                and bpy.app.timers.is_registered(_background_timer)
                and not _cleanup_queue):
            bpy.app.timers.unregister(_background_timer)
            _timer_registered = False
        raise


def start_background_import(
        filepath: os.PathLike[str] | str, *,
        image_search_root: os.PathLike[str] | str | None = None,
        options: Mapping[str, Any] | None = None,
        cleanup_temporary_files: bool | None = None,
        archive_cache_directory: os.PathLike[str] | str | None = None,
        precache_only: bool = False) -> str:
    """Start one isolated import, rejecting overlapping jobs or batches."""

    if background_import_busy():
        raise BackgroundImportBusyError(
            "Another MAX background import is already running")
    _reset_batch_state()
    return _start_background_import_now(
        filepath, image_search_root=image_search_root, options=options,
        cleanup_temporary_files=cleanup_temporary_files,
        archive_cache_directory=archive_cache_directory,
        precache_only=precache_only,
        target_scene=bpy.context.scene)


def start_background_imports(imports) -> int:
    """Start a sequential batch of direct MAX imports.

    Each item is a mapping containing ``filepath`` and optional
    ``image_search_root``/``options``.  Only one worker runs at a time, keeping
    memory use predictable while allowing multi-MAX archives to remain fully
    non-blocking.
    """

    if background_import_busy():
        raise BackgroundImportBusyError(
            "Another MAX background import is already running")
    prepared = []
    target_scene = bpy.context.scene
    for item in imports:
        filepath = Path(item["filepath"]).expanduser().resolve()
        if filepath.suffix.casefold() != ".max" or not filepath.is_file():
            raise ValueError(
                f"Background import requires an existing .max file: {filepath}")
        prepared.append({
            "filepath": filepath,
            "image_search_root": item.get("image_search_root") or filepath.parent,
            "options": dict(item.get("options") or {}),
            "cleanup_temporary_files": item.get("cleanup_temporary_files"),
            "archive_cache_directory": item.get(
                "archive_cache_directory"),
            "precache_only": bool(item.get("precache_only", False)),
            "target_scene": target_scene,
        })
    if not prepared:
        raise ValueError("No MAX files were selected for background import")

    _begin_batch(len(prepared))
    _pending_imports.extend(prepared)
    _start_next_pending()
    return len(prepared)


def _start_next_pending() -> None:
    global _last_result
    while _active_job is None and _pending_imports:
        item = _pending_imports.pop(0)
        try:
            _start_background_import_now(**item)
        except BaseException as exc:
            message = _("Could not start queued background import: %s") % exc
            record = _queued_terminal_record(item, "FAILED", message)
            record["traceback"] = traceback.format_exc()
            record["apply_traceback"] = _last_apply_traceback
            _save_import_report(record)
            if _batch_active:
                _batch_results.append(record)
            else:
                _last_result = record
                _publish(
                    "FAILED", 0.0, message,
                    str(item.get("filepath", "")),
                )
    _finalize_batch()


def cancel_background_import(*, force: bool = False) -> bool:
    """Request cancellation.  Returns ``False`` when no job is running."""

    job = _active_job
    had_pending = bool(_pending_imports)
    if _batch_active:
        for item in _pending_imports:
            _batch_results.append(_queued_terminal_record(
                item, "CANCELLED", _("Queued background import cancelled")))
    _pending_imports.clear()
    if job is None:
        if had_pending:
            _finalize_batch()
            if not _batch_active and not _last_result:
                _publish(
                    "CANCELLED", 0.0,
                    _("Queued background imports cancelled"))
        return had_pending
    if job.cancel_requested_at is None:
        try:
            protocol.request_cancel(job.paths.cancel_request)
        except OSError:
            # The worker may no longer be able to see its cache directory.
            # Continue with the timed terminate fallback below.
            pass
        job.cancel_requested_at = time.monotonic()
        try:
            _publish(
                "CANCELLING", 0.0, _("Cancelling background import"),
                str(job.source_path),
            )
        except (AttributeError, ReferenceError, RuntimeError):
            pass
    if force and job.process.poll() is None:
        try:
            job.process.terminate()
        except OSError:
            pass
        job.terminate_requested_at = time.monotonic()
    _ensure_timer()
    return True


def draw_background_import_status(layout, context) -> None:
    """Draw compact progress/cancel controls for an existing N-panel."""

    window_manager = context.window_manager
    state = window_manager.max_background_import_state
    message = window_manager.max_background_import_message
    progress = window_manager.max_background_import_progress
    if background_import_busy():
        if hasattr(layout, "progress"):
            layout.progress(
                factor=progress, type='BAR',
                text=message or state.title(),
            )
        else:
            layout.label(text=message or state.title(), icon='TIME')
        layout.operator(
            MAX_OT_cancel_background_import.bl_idname,
            text=_("Cancel Import"), icon='CANCEL',
        )
    elif state in {"FINISHED", "PARTIAL", "FAILED", "CANCELLED"}:
        icon = {
            "FINISHED": 'CHECKMARK',
            "PARTIAL": 'ERROR',
            "FAILED": 'CANCEL',
            "CANCELLED": 'X',
        }.get(state, 'INFO')
        layout.label(text=message or state.title(), icon=icon)
        if state in {"FAILED", "PARTIAL"}:
            failed = next((job for job in _last_result.get("jobs", [])
                           if job.get("state") == "FAILED"), _last_result)
            detail = str(failed.get("apply_error") or failed.get("error") or
                         failed.get("message") or "")
            if detail and detail != message:
                layout.label(text=detail[:180], icon='INFO')


class MAX_OT_copy_import_report(bpy.types.Operator):
    """Copy the latest import result, errors and worker log for diagnosis"""

    bl_idname = "max.copy_import_report"
    bl_label = "Copy Import Report"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        report = dict(_last_result)
        if not report:
            directory = bpy.utils.user_resource(
                'CONFIG', path='MaxAsset/import_reports')
            report = protocol.read_json(Path(directory) / 'latest.json', default={})
        if not report:
            self.report({'WARNING'}, _("No import report is available"))
            return {'CANCELLED'}
        context.window_manager.clipboard = json.dumps(
            report, ensure_ascii=False, indent=2)
        self.report({'INFO'}, _("Import report copied to clipboard"))
        return {'FINISHED'}


class MAX_OT_apply_background_result(bpy.types.Operator):
    """Add a completed background transfer as one undoable action"""

    bl_idname = "max.background_import_apply"
    bl_label = "Apply Background Import"
    bl_options = {'INTERNAL', 'UNDO'}

    blend_filepath: StringProperty(
        subtype='FILE_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    root_collection_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    target_scene_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    place_at_cursor: BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'})
    cursor_location: FloatVectorProperty(
        size=3,
        default=(0.0, 0.0, 0.0),
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        global _last_apply_traceback
        _last_apply_traceback = ""
        try:
            _append_transfer_data(
                Path(self.blend_filepath), self.root_collection_name,
                self.target_scene_name,
                place_at_cursor=self.place_at_cursor,
                cursor_location=self.cursor_location)
        except (OSError, RuntimeError, ValueError) as exc:
            _last_apply_traceback = traceback.format_exc()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class MAX_OT_background_import(bpy.types.Operator):
    """Import a direct MAX file in a separate Blender process"""

    bl_idname = "max.background_import"
    bl_label = "Background Import"
    bl_options = {'INTERNAL'}

    filepath: StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})
    image_search_root: StringProperty(
        subtype='DIR_PATH', options={'SKIP_SAVE'})
    scale_objects: FloatProperty(default=1.0, min=0.0, max=10000.0)
    use_auto_unit: BoolProperty(default=True)
    use_image_search: BoolProperty(default=True)
    rename_shader_nodes: BoolProperty(default=True)
    use_apply_matrix: BoolProperty(default=True)
    preserve_original_quad_topology: BoolProperty(default=False)
    preserve_original_gamma_2_2: BoolProperty(default=False)
    place_at_cursor: BoolProperty(default=False)
    object_filter: EnumProperty(
        items=OBJECT_FILTER_ITEMS, options={'ENUM_FLAG'},
        default=DEFAULT_OBJECT_FILTER,
    )
    axis_forward: StringProperty(default="Y", options={'HIDDEN', 'SKIP_SAVE'})
    axis_up: StringProperty(default="Z", options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return not background_import_busy()

    def execute(self, context):
        try:
            preserve_original_quad_topology = bool(getattr(
                self, "preserve_original_quad_topology", False))
            preserve_original_gamma_2_2 = bool(getattr(
                self, "preserve_original_gamma_2_2", False))
            start_background_import(
                self.filepath,
                image_search_root=self.image_search_root or None,
                options={
                    "scale_objects": self.scale_objects,
                    "use_auto_unit": self.use_auto_unit,
                    "use_image_search": self.use_image_search,
                    "rename_shader_nodes": self.rename_shader_nodes,
                    "use_apply_matrix": self.use_apply_matrix,
                    "preserve_original_quad_topology": (
                        preserve_original_quad_topology),
                    "preserve_original_gamma_2_2": (
                        preserve_original_gamma_2_2),
                    "object_filter": sorted(self.object_filter),
                    "axis_forward": self.axis_forward,
                    "axis_up": self.axis_up,
                    "place_at_cursor": self.place_at_cursor,
                    "cursor_location": [
                        float(value)
                        for value in context.scene.cursor.location
                    ],
                },
            )
        except (BackgroundImportBusyError, OSError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report(
            {'INFO'},
            _("Background import started: %s")
            % Path(self.filepath).name,
        )
        return {'FINISHED'}


class MAX_OT_cancel_background_import(bpy.types.Operator):
    """Cancel the current MAX background import"""

    bl_idname = "max.background_import_cancel"
    bl_label = "Cancel Background Import"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return background_import_busy()

    def execute(self, context):
        if not cancel_background_import():
            return {'CANCELLED'}
        return {'FINISHED'}


CLASSES = (
    MAX_OT_copy_import_report,
    MAX_OT_apply_background_result,
    MAX_OT_background_import,
    MAX_OT_cancel_background_import,
)


def _same_handler(callback, target) -> bool:
    return callback is target or (
        getattr(callback, "__module__", None) == target.__module__
        and getattr(callback, "__name__", None) == target.__name__
    )


def _install_handler(handlers, target) -> None:
    for callback in tuple(handlers):
        if _same_handler(callback, target):
            handlers.remove(callback)
    handlers.append(target)


def _remove_handler(handlers, target) -> None:
    for callback in tuple(handlers):
        if _same_handler(callback, target):
            handlers.remove(callback)


def _atexit_cleanup() -> None:
    """Best-effort process cleanup when Blender exits without unregistering."""

    global _active_job
    _pending_imports.clear()
    job = _active_job
    if job is not None:
        try:
            if job.process.poll() is None:
                job.process.terminate()
                try:
                    job.process.wait(timeout=0.75)
                except subprocess.TimeoutExpired:
                    job.process.kill()
                    job.process.wait(timeout=0.5)
        except (AttributeError, OSError, subprocess.TimeoutExpired):
            pass
        _close_log(job)
        try:
            if job.cleanup_temporary_files:
                temp_storage.remove_managed_directory(
                    job.paths.directory,
                    job.managed_root or job.paths.directory.parent,
                )
        except (AttributeError, OSError, ValueError):
            pass
        _active_job = None
    for item in tuple(_cleanup_queue):
        try:
            temp_storage.remove_managed_directory(
                item.directory, item.managed_root, retries=2)
        except (OSError, ValueError):
            pass
    _cleanup_queue.clear()


@persistent
def _load_pre(_unused):
    global _timer_registered
    # Non-persistent timers are discarded while a new .blend is loaded.  End
    # the process synchronously here so it cannot be orphaned without a poller.
    job = _active_job
    if job is not None:
        cancel_background_import(force=True)
        _finish_job(job, "CANCELLED", "Background import cancelled")
    elif _pending_imports:
        cancel_background_import(force=True)
    if bpy.app.timers.is_registered(_background_timer):
        bpy.app.timers.unregister(_background_timer)
    _timer_registered = False
    _retry_cleanup(force=True)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.max_background_import_state = StringProperty(
        name="Background State", default="IDLE", options={'SKIP_SAVE'})
    bpy.types.WindowManager.max_background_import_progress = FloatProperty(
        name="Background Progress", default=0.0, min=0.0, max=1.0,
        options={'SKIP_SAVE'})
    bpy.types.WindowManager.max_background_import_message = StringProperty(
        name="Background Message", default="", options={'SKIP_SAVE'})
    bpy.types.WindowManager.max_background_import_source = StringProperty(
        name="Background Source", default="", subtype='FILE_PATH',
        options={'SKIP_SAVE'})
    _install_handler(bpy.app.handlers.load_pre, _load_pre)
    if (_previous_atexit_cleanup is not None
            and _previous_atexit_cleanup is not _atexit_cleanup):
        atexit.unregister(_previous_atexit_cleanup)
    atexit.unregister(_atexit_cleanup)
    atexit.register(_atexit_cleanup)


def unregister():
    global _timer_registered
    job = _active_job
    if job is not None:
        cancel_background_import(force=True)
        _finish_job(job, "CANCELLED", "Background import cancelled")
    elif _pending_imports:
        cancel_background_import(force=True)
    _retry_cleanup(force=True)
    _remove_handler(bpy.app.handlers.load_pre, _load_pre)
    atexit.unregister(_atexit_cleanup)
    if _previous_atexit_cleanup is not None:
        atexit.unregister(_previous_atexit_cleanup)
    if bpy.app.timers.is_registered(_background_timer):
        bpy.app.timers.unregister(_background_timer)
    _timer_registered = False
    _reset_batch_state()
    for name in (
        "max_background_import_source",
        "max_background_import_message",
        "max_background_import_progress",
        "max_background_import_state",
    ):
        if hasattr(bpy.types.WindowManager, name):
            delattr(bpy.types.WindowManager, name)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
