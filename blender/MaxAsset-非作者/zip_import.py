# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Archive, clipboard, and N-panel workflows for MaxAsset."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
import math
import json
import os
import threading
import traceback
import uuid
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname
import zipfile

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)
from bpy_extras.io_utils import (
    ImportHelper,
    axis_conversion,
    orientation_helper,
)

from . import clipboard_support, temp_storage, zip_support
from .i18n import _


OBJECT_FILTER_ITEMS = (
    ('MATERIAL', "Material".rjust(12), "", 'MATERIAL_DATA', 0x1),
    ('UV', "UV Maps".rjust(11), "", 'UV_DATA', 0x2),
    ('PRIMITIVE', "Primitive".rjust(13), "", 'CUBE', 0x4),
    ('EMPTY', "Empty".rjust(11), "", 'EMPTY_AXIS', 0x8),
    ('ARMATURE', "Armature".rjust(11), "", 'ARMATURE_DATA', 0x10),
    ('LIGHT', "Lights".rjust(11), "", 'LIGHT_DATA', 0x20),
    ('CAMERA', "Cameras".rjust(12), "", 'CAMERA_DATA', 0x40),
)
DEFAULT_OBJECT_FILTER = {
    'MATERIAL', 'UV', 'EMPTY', 'PRIMITIVE', 'ARMATURE', 'LIGHT', 'CAMERA',
}
SUPPORTED_ARCHIVE_EXTENSIONS = {".zip", ".maxzip", ".7z", ".rar"}
SUPPORTED_CLIPBOARD_EXTENSIONS = {
    ".max", ".mat", *SUPPORTED_ARCHIVE_EXTENSIONS}


@dataclass(frozen=True)
class MaxImportRecord:
    filepath: Path
    display_path: str
    source_path: Path
    image_search_root: Path
    kind: str = "MAX"


@dataclass
class ArchiveCleanupReport:
    cache_directory: str
    removed: bool = False
    deferred: bool = False
    packed_images: int = 0
    already_embedded_images: int = 0
    embedded_ies_profiles: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class ArchiveExtractionJob:
    """Thread-safe state for one non-blocking archive preparation request."""

    identifier: str
    source_paths: tuple[Path, ...]
    archive_paths: tuple[Path, ...]
    cache_root: Path
    placement_location: tuple[float, float, float] | None = None
    target_object_name: str = ""
    source_label: str = "Archive"
    ignored_count: int = 0
    precache_only: bool = False
    prepared_archives: list = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    progress: float = 0.0
    progress_label: str = ""
    done: bool = False
    lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False)
    thread: threading.Thread | None = field(
        default=None, repr=False, compare=False)


_TRUSTED_ARCHIVE_ROOTS = set(globals().get(
    "_TRUSTED_ARCHIVE_ROOTS", ()))
_ARCHIVE_CATALOG_FAILURES = dict(globals().get(
    "_ARCHIVE_CATALOG_FAILURES", {}))
_ARCHIVE_SESSION_ID = str(globals().get(
    "_ARCHIVE_SESSION_ID", "") or uuid.uuid4().hex)
_ARCHIVE_EXTRACTION_JOBS = dict(globals().get(
    "_ARCHIVE_EXTRACTION_JOBS", {}))

# Blender's built-in Extension drop-box claims every ``.zip`` before custom
# FileHandlers.  Local paths and remote URLs are forwarded to two different
# Python operators by ``PREFERENCES_OT_extension_url_drop``:
#
# - ``EXTENSIONS_OT_package_install_files`` for a path dragged from Explorer;
# - ``EXTENSIONS_OT_package_install`` for remote/file URLs.
#
# Route MAX archives at both hand-off points while preserving Blender's
# original installer for ZIPs containing an Extension manifest.
_NATIVE_EXTENSION_ROUTER_STATES = []
_NATIVE_EXTENSION_ROUTER_INSTALLED = False


def _cache_root() -> Path:
    # A per-Blender-session root prevents a second Blender process from
    # reusing and deleting an extraction directory that this process is still
    # reading.  The user-selected Temporary Files directory remains the base
    # regardless of whether automatic cleanup is enabled.
    root = temp_storage.storage_root(
        "archive_jobs", bpy_module=bpy) / _ARCHIVE_SESSION_ID
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve(strict=False)


def _canonical_directory(value) -> str:
    return os.path.normcase(str(
        Path(value).expanduser().resolve(strict=False))) if value else ""


def _local_path_from_drop_url(value) -> Path | None:
    """Convert Blender's local Extension-drop URL into a filesystem path."""

    text = str(value or "").strip().strip('"')
    if not text:
        return None

    # A Windows drive path is parsed as a one-character URL scheme, so detect
    # it before rejecting non-file URLs.
    is_windows_drive = (
        len(text) >= 3
        and text[0].isalpha()
        and text[1] == ":"
        and text[2] in {"/", "\\"}
    )
    if is_windows_drive:
        candidate = Path(unquote(text))
    else:
        parsed = urlsplit(text)
        if parsed.scheme.casefold() == "file":
            raw_path = unquote(parsed.path)
            if parsed.netloc and parsed.netloc.casefold() != "localhost":
                raw_path = f"//{parsed.netloc}{raw_path}"
            candidate = Path(url2pathname(raw_path))
        elif parsed.scheme:
            return None
        else:
            candidate = Path(unquote(text))

    try:
        return candidate.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return candidate.expanduser()


def _classify_zip_drop(filepath: Path) -> str:
    """Classify a ZIP without extracting it for Extension/MAX coexistence."""

    filepath = Path(filepath)
    if filepath.suffix.casefold() != ".zip" or not filepath.is_file():
        return "OTHER"

    archive_format = zip_support.detect_archive_format(filepath)
    if archive_format in {
            zip_support.ARCHIVE_FORMAT_7Z,
            zip_support.ARCHIVE_FORMAT_RAR}:
        # Some asset providers rename RAR/7Z downloads to .zip.  They can
        # never be Blender Extensions, so keep them away from the native
        # installer and let MaxAsset produce the appropriate no-MAX/error
        # message after its normal safe inspection.
        return "MAX_ARCHIVE"
    if archive_format != zip_support.ARCHIVE_FORMAT_ZIP:
        return "OTHER"

    has_max = False
    has_material = False
    has_extension_manifest = False
    try:
        with zipfile.ZipFile(filepath, "r") as archive:
            infos = archive.infolist()
            if len(infos) > zip_support.MAX_ARCHIVE_MEMBERS:
                return "OTHER"
            for info in infos:
                normalized = info.filename.replace("\\", "/")
                member = PurePosixPath(normalized)
                if member.name.casefold() == "blender_manifest.toml":
                    has_extension_manifest = True
                if not info.is_dir() and member.suffix.casefold() == ".max":
                    has_max = True
                if not info.is_dir() and member.suffix.casefold() == ".mat":
                    has_material = True
    except (OSError, ValueError, zipfile.BadZipFile):
        return "OTHER"

    # A valid Blender Extension always wins if a deliberately hybrid archive
    # contains both kinds of files.  This preserves Blender's install path and
    # avoids importing data hidden inside an Extension package.
    if has_extension_manifest:
        return "BLENDER_EXTENSION"
    if has_max or has_material:
        return "MAX_ARCHIVE"
    return "OTHER"


def _max_zip_from_extension_drop(operator) -> Path | None:
    filepath = _local_path_from_drop_url(getattr(operator, "url", ""))
    if filepath is None or _classify_zip_drop(filepath) != "MAX_ARCHIVE":
        return None
    return filepath


def _dispatch_native_extension_drop(operator, context, filepath: Path):
    """Forward a MAX ZIP captured by Blender's Extension drop-box."""

    try:
        return bpy.ops.max.drop_archives(
            'EXEC_DEFAULT', filepath=str(filepath))
    except (AttributeError, RuntimeError) as exc:
        operator.report(
            {'ERROR'},
            _("Could not import dropped MAX archive: %s") % exc,
        )
        return {'CANCELLED'}


def _native_extension_drop_invoke_wrapper(original_invoke):
    def invoke(operator, context, event):
        filepath = _max_zip_from_extension_drop(operator)
        if filepath is not None:
            return _dispatch_native_extension_drop(
                operator, context, filepath)
        return original_invoke(operator, context, event)

    invoke._maxasset_zip_router = True
    invoke._maxasset_zip_router_original = original_invoke
    return invoke


def _native_extension_drop_execute_wrapper(original_execute):
    def execute(operator, context):
        filepath = _max_zip_from_extension_drop(operator)
        if filepath is not None:
            return _dispatch_native_extension_drop(
                operator, context, filepath)
        return original_execute(operator, context)

    execute._maxasset_zip_router = True
    execute._maxasset_zip_router_original = original_execute
    return execute


def _native_extension_unwrapped_method(method):
    """Return the native callback below an older MaxAsset live wrapper."""

    seen = set()
    while bool(getattr(method, "_maxasset_zip_router", False)):
        if id(method) in seen:
            break
        seen.add(id(method))
        original = getattr(
            method, "_maxasset_zip_router_original", None)
        if original is None:
            break
        method = original
    return method


def _restore_class_method(cls, name, owned, value) -> None:
    if owned:
        setattr(cls, name, value)
    elif name in cls.__dict__:
        delattr(cls, name)


def _install_native_extension_zip_router() -> bool:
    """Route MAX ZIPs without unregistering Blender's native operators.

    Re-registering a live built-in Operator invalidates its StructRNA while
    Blender's file-drop/confirmation handler can still own an instance.  That
    can later become an unrecoverable access violation.  Python operator
    callbacks are looked up dynamically, so replacing only the two class
    methods keeps the original RNA type and every live instance valid.
    """

    global _NATIVE_EXTENSION_ROUTER_STATES
    global _NATIVE_EXTENSION_ROUTER_INSTALLED

    if _NATIVE_EXTENSION_ROUTER_INSTALLED:
        return True
    try:
        from bl_pkg import bl_extension_ops
    except (AttributeError, ImportError):
        return False

    target_names = (
        # This is the operator used by Windows Explorer/Finder/file-manager
        # drops.  Keep it first because it is the required local-file path.
        "EXTENSIONS_OT_package_install_files",
        "EXTENSIONS_OT_package_install",
    )
    states = []
    for target_name in target_names:
        cls = getattr(bl_extension_ops, target_name, None)
        if cls is None or not bool(getattr(cls, "is_registered", False)):
            if target_name == "EXTENSIONS_OT_package_install_files":
                break
            continue

        invoke_owned = "invoke" in cls.__dict__
        execute_owned = "execute" in cls.__dict__
        original_invoke = _native_extension_unwrapped_method(
            getattr(cls, "invoke", None))
        original_execute = _native_extension_unwrapped_method(
            getattr(cls, "execute", None))
        if original_invoke is None or original_execute is None:
            if target_name == "EXTENSIONS_OT_package_install_files":
                break
            continue

        invoke_wrapper = _native_extension_drop_invoke_wrapper(
            original_invoke)
        execute_wrapper = _native_extension_drop_execute_wrapper(
            original_execute)
        try:
            cls.invoke = invoke_wrapper
            cls.execute = execute_wrapper
        except Exception as exc:
            _restore_class_method(
                cls, "invoke", invoke_owned, original_invoke)
            _restore_class_method(
                cls, "execute", execute_owned, original_execute)
            print(f"\tMaxAsset ZIP drop router unavailable: {exc}")
            break

        states.append({
            "class": cls,
            "invoke": original_invoke,
            "execute": original_execute,
            "invoke_owned": invoke_owned,
            "execute_owned": execute_owned,
            "invoke_wrapper": invoke_wrapper,
            "execute_wrapper": execute_wrapper,
        })

    local_router_installed = bool(
        states
        and states[0]["class"].__name__
        == "EXTENSIONS_OT_package_install_files"
    )
    if not local_router_installed:
        # Roll back any partial installation so the native Extension system is
        # never left in an unexpected mixed state.
        _NATIVE_EXTENSION_ROUTER_STATES = states
        _NATIVE_EXTENSION_ROUTER_INSTALLED = bool(states)
        _remove_native_extension_zip_router()
        return False

    _NATIVE_EXTENSION_ROUTER_STATES = states
    _NATIVE_EXTENSION_ROUTER_INSTALLED = True
    return True


def _remove_native_extension_zip_router() -> bool:
    """Restore Blender's unmodified Extension install operator."""

    global _NATIVE_EXTENSION_ROUTER_STATES
    global _NATIVE_EXTENSION_ROUTER_INSTALLED

    if not _NATIVE_EXTENSION_ROUTER_INSTALLED:
        return True
    for state in reversed(_NATIVE_EXTENSION_ROUTER_STATES):
        cls = state["class"]
        # Do not overwrite a later wrapper installed by Blender or another
        # add-on.  Restore only callbacks that are still exactly ours.
        if getattr(cls, "invoke", None) is state["invoke_wrapper"]:
            _restore_class_method(
                cls, "invoke", state["invoke_owned"], state["invoke"])
        if getattr(cls, "execute", None) is state["execute_wrapper"]:
            _restore_class_method(
                cls, "execute", state["execute_owned"], state["execute"])

    _NATIVE_EXTENSION_ROUTER_STATES = []
    _NATIVE_EXTENSION_ROUTER_INSTALLED = False
    return True


def _allowed_archive_roots() -> set[str]:
    roots = {
        _canonical_directory(_cache_root()),
        *_TRUSTED_ARCHIVE_ROOTS,
    }
    return set(filter(None, roots))


def _validated_archive_root(cache_directory: Path) -> Path:
    cache = cache_directory.expanduser().resolve(strict=False)
    root = cache.parent
    if (
            _canonical_directory(root) not in _allowed_archive_roots()
            or not temp_storage.is_within_directory(cache, root)):
        raise zip_support.UnsafeMaxZipError(
            f"Refusing to clean an unmanaged archive directory: {cache}")
    return root


def _archive_catalog_blockers(cache_directory: Path) -> list[str]:
    key = _canonical_directory(cache_directory)
    blockers = []
    try:
        from . import archive_textures
        failure = _ARCHIVE_CATALOG_FAILURES.get(key)
        if failure:
            # Re-scan on cleanup so deleting/replacing an unavailable source
            # or removing its placeholder can resolve an earlier catalogue
            # failure without restarting Blender.
            archive_source = cache_directory
            try:
                marker = json.loads((
                    cache_directory / zip_support.CACHE_MARKER).read_text(
                        encoding="utf-8"))
                archive_source = Path(
                    str(marker.get("archive") or cache_directory))
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                pass
            refresh = archive_textures.load_archive_images(
                cache_directory, archive_source)
            if refresh.errors:
                failure = (
                    "Some archive textures could not be embedded: "
                    + refresh.errors[0])
                _ARCHIVE_CATALOG_FAILURES[key] = failure
            else:
                _ARCHIVE_CATALOG_FAILURES.pop(key, None)
                failure = ""
        if failure:
            blockers.append(failure)
        for image in bpy.data.images:
            try:
                image_root = _canonical_directory(image.get(
                    archive_textures.ARCHIVE_CACHE_ROOT, ""))
                error = str(image.get(
                    archive_textures.ARCHIVE_LOAD_ERROR, "") or "")
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                continue
            if image_root == key and error:
                blockers.append(f"{image.name}: {error}")
    except (AttributeError, ImportError, OSError, RuntimeError, ValueError) as exc:
        blockers.append(f"Could not verify archive textures: {exc}")
    return list(dict.fromkeys(filter(None, blockers)))


def _archive_cache_for_record(record: MaxImportRecord) -> Path | None:
    if record.source_path.suffix.casefold() not in SUPPORTED_ARCHIVE_EXTENSIONS:
        return None
    return record.image_search_root.expanduser().resolve(strict=False)


def _archive_cache_for_entry(entry) -> Path | None:
    source = Path(str(getattr(entry, "archive_path", "") or ""))
    if source.suffix.casefold() not in SUPPORTED_ARCHIVE_EXTENSIONS:
        return None
    value = str(getattr(entry, "cache_directory", "") or "")
    return Path(value).expanduser().resolve(strict=False) if value else None


def _pending_cache_is_in_use(window_manager, cache_directory: Path) -> bool:
    entries = getattr(window_manager, "max_zip_entries", ())
    target = _canonical_directory(cache_directory)
    return any(
        _canonical_directory(getattr(entry, "cache_directory", "")) == target
        and not bool(getattr(entry, "imported", False))
        for entry in entries
    )


def _remove_completed_cache_entries(window_manager, cache_directory: Path) -> None:
    entries = getattr(window_manager, "max_zip_entries", None)
    if entries is None or not hasattr(entries, "remove"):
        return
    target = _canonical_directory(cache_directory)
    for index in reversed(range(len(entries))):
        entry = entries[index]
        if _canonical_directory(entry.cache_directory) == target:
            entries.remove(index)
    if hasattr(window_manager, "max_zip_active_index"):
        window_manager.max_zip_active_index = max(
            0, min(window_manager.max_zip_active_index, len(entries) - 1))
    if not entries and hasattr(window_manager, "max_zip_source_summary"):
        window_manager.max_zip_source_summary = ""


def finalize_archive_cache(
        cache_directory, *, context=None, require_all_imported=True,
        cleanup_requested=True) -> ArchiveCleanupReport:
    """Embed archive images, then remove one verified extraction directory."""

    cache = Path(cache_directory).expanduser().resolve(strict=False)
    report = ArchiveCleanupReport(cache_directory=str(cache))
    try:
        managed_root = _validated_archive_root(cache)
    except zip_support.MaxZipError as exc:
        report.errors.append(str(exc))
        report.deferred = True
        return report
    if not cache.exists():
        report.removed = True
        _ARCHIVE_CATALOG_FAILURES.pop(_canonical_directory(cache), None)
        context = context or bpy.context
        window_manager = getattr(context, "window_manager", None)
        if window_manager is not None:
            _remove_completed_cache_entries(window_manager, cache)
        return report
    try:
        from . import background_import
        if background_import.archive_cache_in_use(cache):
            report.deferred = True
            return report
    except (AttributeError, ImportError, RuntimeError):
        pass
    context = context or bpy.context
    window_manager = getattr(context, "window_manager", None)
    if (
            require_all_imported and window_manager is not None
            and _pending_cache_is_in_use(window_manager, cache)):
        report.deferred = True
        return report

    if not cleanup_requested:
        report.deferred = True
        return report

    blockers = _archive_catalog_blockers(cache)
    if blockers:
        report.errors.extend(blockers)
        report.deferred = True
        return report

    pack_report = temp_storage.pack_images_in_directory(
        cache, bpy_module=bpy)
    ies_report = temp_storage.embed_ies_profiles_in_directory(
        cache, bpy_module=bpy)
    report.packed_images = pack_report.packed
    report.already_embedded_images = pack_report.already_embedded
    report.embedded_ies_profiles = ies_report.embedded
    unpacked_images = temp_storage.unpacked_images_in_directory(
        cache, bpy_module=bpy)
    if unpacked_images:
        preview = ", ".join(unpacked_images[:3])
        if len(unpacked_images) > 3:
            preview += f", and {len(unpacked_images) - 3} more"
        pack_report.errors.append(
            "Archive images are still external after packing: " + preview)
    if pack_report.errors or ies_report.errors:
        report.errors.extend(pack_report.errors)
        report.errors.extend(ies_report.errors)
        report.deferred = True
        return report
    try:
        zip_support.remove_prepared_archive(cache, managed_root)
    except (OSError, ValueError, zip_support.MaxZipError) as exc:
        report.errors.append(str(exc))
        report.deferred = True
        return report
    report.removed = True
    _ARCHIVE_CATALOG_FAILURES.pop(_canonical_directory(cache), None)
    if window_manager is not None:
        _remove_completed_cache_entries(window_manager, cache)
    return report


def finalize_archive_caches(
        cache_directories, *, context=None, require_all_imported=True,
        cleanup_requested=True) -> list[ArchiveCleanupReport]:
    """Finalize unique archive extraction directories in stable order."""

    unique = {}
    for value in cache_directories:
        if not value:
            continue
        path = Path(value).expanduser().resolve(strict=False)
        unique.setdefault(_canonical_directory(path), path)
    return [
        finalize_archive_cache(
            path, context=context,
            require_all_imported=require_all_imported,
            cleanup_requested=cleanup_requested)
        for path in unique.values()
    ]


def _release_pending_archive_caches(
        context, *, preserve=()) -> list[ArchiveCleanupReport]:
    preserved = {
        _canonical_directory(path) for path in preserve if path
    }
    caches = [
        cache for entry in context.window_manager.max_zip_entries
        if (cache := _archive_cache_for_entry(entry)) is not None
        and _canonical_directory(cache) not in preserved
    ]
    return finalize_archive_caches(
        caches,
        context=context,
        require_all_imported=False,
        cleanup_requested=temp_storage.cleanup_enabled(
            context, bpy_module=bpy),
    )


def _clear_pending(window_manager) -> None:
    window_manager.max_zip_entries.clear()
    window_manager.max_zip_active_index = 0
    window_manager.max_zip_source_summary = ""


def _queue_location(context) -> str:
    from .asset_browser import viewport_n_panel_enabled
    area = getattr(context, "area", None)
    use_viewport_panel = bool(
        viewport_n_panel_enabled(context)
        and area is not None
        and area.type == 'VIEW_3D'
    )
    return (
        _("the 3D Viewport N-panel > Max Asset tab")
        if use_viewport_panel
        else _("the MAX file selection popup")
    )


def _prepare_archives(window_manager, archive_paths):
    prepared_archives = []
    errors: list[str] = []
    if not archive_paths:
        return prepared_archives, errors
    window_manager.progress_begin(0, 1000)
    try:
        for archive_path in archive_paths:
            def update_progress(current, total, label):
                del label
                fraction = current / total if total else 1.0
                window_manager.progress_update(round(fraction * 1000))

            try:
                prepared = zip_support.prepare_archive(
                    archive_path,
                    _cache_root(),
                    progress=update_progress,
                )
                prepared_archives.append(prepared)
                _TRUSTED_ARCHIVE_ROOTS.add(_canonical_directory(
                    prepared.cache_directory.parent))
                # Keep every image from the complete archive available in the
                # current .blend, including files not referenced by the MAX
                # material graph.  Fake users preserve the catalogue until
                # the user runs Delete Unused Images.
                try:
                    from . import archive_textures
                    texture_report = archive_textures.load_archive_images(
                        prepared.cache_directory,
                        prepared.archive_path,
                        window_manager=window_manager,
                    )
                    print(
                        "\tArchive Textures: %d image(s), %d loaded, "
                        "%d reused, %d unavailable" % (
                            texture_report.discovered,
                            texture_report.loaded,
                            texture_report.reused,
                            texture_report.placeholders,
                        ))
                    cache_key = _canonical_directory(
                        prepared.cache_directory)
                    if texture_report.errors:
                        _ARCHIVE_CATALOG_FAILURES[cache_key] = (
                            "Some archive textures could not be embedded: "
                            + texture_report.errors[0])
                    else:
                        _ARCHIVE_CATALOG_FAILURES.pop(cache_key, None)
                except Exception as exc:
                    # Texture cataloguing is additive.  A damaged image must
                    # not turn an otherwise valid MAX archive into an
                    # extraction failure.
                    traceback.print_exc()
                    print(
                        f"\tArchive Textures warning for "
                        f"{Path(archive_path).name}: {exc}")
                    _ARCHIVE_CATALOG_FAILURES[_canonical_directory(
                        prepared.cache_directory)] = (
                            f"Archive texture cataloguing failed: {exc}")
            except zip_support.MaxZipError as exc:
                errors.append(str(exc))
            except Exception as exc:
                traceback.print_exc()
                errors.append(
                    f"Could not extract {Path(archive_path).name}: {exc}")
    finally:
        window_manager.progress_end()
    return prepared_archives, errors


def _catalog_prepared_archive(window_manager, prepared) -> None:
    """Load archive images on Blender's main thread after extraction."""

    _TRUSTED_ARCHIVE_ROOTS.add(_canonical_directory(
        prepared.cache_directory.parent))
    try:
        from . import archive_textures
        texture_report = archive_textures.load_archive_images(
            prepared.cache_directory,
            prepared.archive_path,
            window_manager=window_manager,
        )
        print(
            "\tArchive Textures: %d image(s), %d loaded, "
            "%d reused, %d unavailable" % (
                texture_report.discovered,
                texture_report.loaded,
                texture_report.reused,
                texture_report.placeholders,
            ))
        cache_key = _canonical_directory(prepared.cache_directory)
        if texture_report.errors:
            _ARCHIVE_CATALOG_FAILURES[cache_key] = (
                "Some archive textures could not be embedded: "
                + texture_report.errors[0])
        else:
            _ARCHIVE_CATALOG_FAILURES.pop(cache_key, None)
    except Exception as exc:
        traceback.print_exc()
        print(
            f"\tArchive Textures warning for "
            f"{Path(prepared.archive_path).name}: {exc}")
        _ARCHIVE_CATALOG_FAILURES[_canonical_directory(
            prepared.cache_directory)] = (
                f"Archive texture cataloguing failed: {exc}")


def archive_extraction_busy() -> bool:
    """Return whether a GUI archive extraction thread is still active."""

    # A completed worker still owns Blender's progress channel until its
    # main-thread hand-off has catalogued images and queued the import.
    return bool(_ARCHIVE_EXTRACTION_JOBS)


def archive_extraction_status() -> dict:
    """Return a thread-safe snapshot for the N-panel progress display."""

    if not _ARCHIVE_EXTRACTION_JOBS:
        return {"busy": False, "progress": 0.0, "label": ""}
    _identifier, job = next(iter(_ARCHIVE_EXTRACTION_JOBS.items()))
    with job.lock:
        return {
            "busy": True,
            "progress": max(0.0, min(1.0, float(job.progress))),
            "label": str(job.progress_label or ""),
            "archive_count": len(job.archive_paths),
        }


def draw_archive_extraction_status(layout) -> None:
    """Show archive work separately from the following MAX conversion."""

    status = archive_extraction_status()
    if not status["busy"]:
        return
    label = _("Extracting Archive")
    if status["label"]:
        label += ": " + status["label"]
    if hasattr(layout, "progress"):
        layout.progress(
            factor=status["progress"], type='BAR', text=label)
    else:
        layout.label(text=label, icon='PACKAGE')


def _tag_archive_status_redraw() -> None:
    window_manager = getattr(bpy.context, "window_manager", None)
    if window_manager is None:
        return
    for window in tuple(getattr(window_manager, "windows", ())):
        screen = getattr(window, "screen", None)
        for area in tuple(getattr(screen, "areas", ()) if screen else ()):
            try:
                area.tag_redraw()
            except (AttributeError, ReferenceError, RuntimeError):
                pass


def _run_archive_extraction(job: ArchiveExtractionJob) -> None:
    """Worker-thread entry point.  This function never touches ``bpy``."""

    prepared_archives = []
    errors = []
    count = max(1, len(job.archive_paths))
    for archive_index, archive_path in enumerate(job.archive_paths):
        def update_progress(current, total, label):
            fraction = current / total if total else 1.0
            with job.lock:
                job.progress = min(
                    1.0, (archive_index + fraction) / count)
                job.progress_label = str(label or archive_path.name)

        try:
            prepared_archives.append(zip_support.prepare_archive(
                archive_path,
                job.cache_root,
                progress=update_progress,
            ))
        except zip_support.MaxZipError as exc:
            errors.append(str(exc))
        except Exception as exc:
            traceback.print_exc()
            errors.append(
                f"Could not extract {Path(archive_path).name}: {exc}")
        with job.lock:
            job.progress = (archive_index + 1) / count
            job.progress_label = str(archive_path.name)
    with job.lock:
        job.prepared_archives = prepared_archives
        job.errors = errors
        job.done = True


def _archive_extraction_timer():
    """Transfer worker progress/results back to Blender's main thread."""

    if not _ARCHIVE_EXTRACTION_JOBS:
        return None
    context = bpy.context
    window_manager = getattr(context, "window_manager", None)
    if window_manager is None:
        return 0.2
    finished = []
    progress = 0.0
    for identifier, job in tuple(_ARCHIVE_EXTRACTION_JOBS.items()):
        with job.lock:
            progress = max(progress, float(job.progress))
            if job.done:
                finished.append(identifier)
    try:
        window_manager.progress_update(round(progress * 1000.0))
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    _tag_archive_status_redraw()
    for identifier in finished:
        try:
            bpy.ops.max.archive_extract_finish(
                'EXEC_DEFAULT', job_id=identifier)
        except (AttributeError, RuntimeError) as exc:
            print(f"\tArchive background completion failed: {exc}")
            _ARCHIVE_EXTRACTION_JOBS.pop(identifier, None)
            try:
                window_manager.progress_end()
            except (AttributeError, ReferenceError, RuntimeError):
                pass
    return 0.1 if _ARCHIVE_EXTRACTION_JOBS else None


def _start_archive_extraction(
        operator, context, source_paths, archive_paths,
        placement_location=None, *, source_label="Archive",
        ignored_count=0, precache_only=False, target_object_name=""):
    """Start safe archive preparation without blocking Blender's UI."""

    if archive_extraction_busy():
        operator.report(
            {'WARNING'}, _("Another MAX archive is already being extracted"))
        return {'CANCELLED'}
    identifier = uuid.uuid4().hex
    job = ArchiveExtractionJob(
        identifier=identifier,
        source_paths=tuple(Path(path).resolve(strict=False)
                           for path in source_paths),
        archive_paths=tuple(Path(path).resolve(strict=False)
                            for path in archive_paths),
        cache_root=_cache_root(),
        placement_location=(
            tuple(float(value) for value in placement_location)
            if placement_location is not None else None),
        target_object_name=str(target_object_name or ""),
        source_label=str(source_label or "Archive"),
        ignored_count=max(0, int(ignored_count)),
        precache_only=bool(precache_only),
    )
    thread = threading.Thread(
        target=_run_archive_extraction,
        args=(job,),
        name="MaxAsset Archive Extraction",
        daemon=True,
    )
    job.thread = thread
    _ARCHIVE_EXTRACTION_JOBS[identifier] = job
    try:
        context.window_manager.progress_begin(0, 1000)
        thread.start()
    except (OSError, RuntimeError) as exc:
        _ARCHIVE_EXTRACTION_JOBS.pop(identifier, None)
        try:
            context.window_manager.progress_end()
        except (AttributeError, RuntimeError):
            pass
        operator.report(
            {'ERROR'}, _("Could not start archive extraction: %s") % exc)
        return {'CANCELLED'}
    if not bpy.app.timers.is_registered(_archive_extraction_timer):
        bpy.app.timers.register(
            _archive_extraction_timer, first_interval=0.1)
    _tag_archive_status_redraw()
    operator.report(
        {'INFO'},
        _("Extracting %d MAX archive(s) in the background")
        % len(job.archive_paths),
    )
    return {'FINISHED'}


def _records_from_sources(source_paths, prepared_archives):
    prepared_by_path = {
        os.path.normcase(str(prepared.archive_path.resolve())): prepared
        for prepared in prepared_archives
    }
    show_source_name = len(source_paths) > 1
    records = []
    for source_path in source_paths:
        source_path = Path(source_path).resolve()
        suffix = source_path.suffix.casefold()
        if suffix == ".max":
            display_path = (
                f"{source_path.parent.name} / {source_path.name}"
                if show_source_name else source_path.name
            )
            records.append(MaxImportRecord(
                filepath=source_path,
                display_path=display_path,
                source_path=source_path,
                image_search_root=source_path.parent,
            ))
            continue
        if suffix == ".mat":
            display_path = (
                f"{source_path.parent.name} / {source_path.name}"
                if show_source_name else source_path.name
            )
            records.append(MaxImportRecord(
                filepath=source_path,
                display_path=display_path,
                source_path=source_path,
                image_search_root=source_path.parent,
                kind="MAT",
            ))
            continue

        prepared = prepared_by_path.get(os.path.normcase(str(source_path)))
        if prepared is None:
            continue
        for max_file in prepared.max_files:
            display_path = (
                f"{prepared.archive_path.name} / {max_file.relative_path}"
                if show_source_name else max_file.relative_path
            )
            records.append(MaxImportRecord(
                filepath=max_file.filepath,
                display_path=display_path,
                source_path=prepared.archive_path,
                image_search_root=prepared.cache_directory,
            ))
        for material_file in getattr(prepared, "material_files", ()):
            display_path = (
                f"{prepared.archive_path.name} / {material_file.relative_path}"
                if show_source_name else material_file.relative_path
            )
            records.append(MaxImportRecord(
                filepath=material_file.filepath,
                display_path=display_path,
                source_path=prepared.archive_path,
                image_search_root=prepared.cache_directory,
                kind="MAT",
            ))
    return records


def _populate_pending(
        context, records, summary, placement_location=None,
        target_object_name=""):
    window_manager = context.window_manager
    _release_pending_archive_caches(
        context,
        preserve=filter(None, (
            _archive_cache_for_record(record) for record in records)),
    )
    _clear_pending(window_manager)
    window_manager.max_zip_source_summary = summary
    placement = (
        tuple(float(value) for value in placement_location)
        if placement_location is not None else None
    )
    for record in records:
        entry = window_manager.max_zip_entries.add()
        entry.name = record.filepath.name
        entry.relative_path = record.display_path
        entry.filepath = str(record.filepath)
        entry.archive_path = str(record.source_path)
        entry.cache_directory = str(record.image_search_root)
        entry.kind = str(record.kind or "MAX").upper()
        entry.target_object_name = str(target_object_name or "")
        entry.selected = False
        entry.imported = False
        entry.use_placement_location = placement is not None
        if placement is not None:
            entry.placement_location = placement

    from .asset_browser import viewport_n_panel_enabled
    if (
            viewport_n_panel_enabled(context)
            and context.area is not None
            and context.area.type == 'VIEW_3D'):
        context.space_data.show_region_ui = True


def _maybe_show_pending_popup(context) -> bool:
    """Open a chooser unless the current Viewport can show the N-panel list."""

    from .asset_browser import viewport_n_panel_enabled
    area = getattr(context, "area", None)
    if (
            viewport_n_panel_enabled(context)
            and area is not None
            and area.type == 'VIEW_3D'):
        return False
    try:
        result = bpy.ops.max.zip_choose_files('INVOKE_DEFAULT')
    except (AttributeError, RuntimeError):
        return False
    return 'RUNNING_MODAL' in result


def _supported_operator_keywords(operator, keywords):
    """Drop options that are unavailable on the registered Blender operator.

    A stale standalone ``io_scene_max`` add-on can register the same
    ``import_scene.max`` id before MaxAsset.  Linux package installs are more
    prone to retaining that older add-on.  Querying the live RNA keeps archive
    import usable instead of failing while Blender converts the arguments.
    """

    try:
        properties = operator.get_rna_type().properties
        supported = {prop.identifier for prop in properties}
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return dict(keywords)
    return {
        name: value for name, value in keywords.items()
        if name in supported
    }


def _record_is_material(record) -> bool:
    """Return whether a pending/archive record is a MAX material library."""

    return str(getattr(record, "kind", "MAX") or "MAX").upper() == "MAT"


def _target_object(value):
    """Resolve an optional object name without keeping a stale RNA pointer."""

    if value is None:
        return None
    if isinstance(value, str):
        return bpy.data.objects.get(value)
    try:
        return value if value.name in bpy.data.objects else None
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return None


def _assign_first_material(target, materials, *, scene=None) -> None:
    """Assign the library's first material to the target object's active slot."""

    if target is None or not materials:
        return
    if getattr(target, "type", "") not in {'MESH', 'CURVE', 'SURFACE', 'FONT',
                                            'META', 'VOLUME', 'GPENCIL'}:
        return
    material = next((item for item in materials if item is not None), None)
    if material is None:
        return
    try:
        target.active_material = material
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        # Some object data types do not expose an active material property but
        # do support slots on their data block.
        slots = getattr(getattr(target, "data", None), "materials", None)
        if slots is not None:
            slots.append(material)
    try:
        from .import_max import configure_cycles_adaptive_displacement
        configure_cycles_adaptive_displacement(
            scene or getattr(bpy.context, "scene", None), (target,))
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError) as exc:
        print("MaxAsset: Cycles material displacement setup skipped: %s" % exc)


def import_material_record(record, *, context=None, target_object=None):
    """Import one ``.mat`` library and optionally assign its first material.

    This is deliberately public: the Max Asset Browser can call it after a
    material card is dropped onto a viewport object, while archive/clipboard
    import uses the same path.  It contains no UI or model-import dependency.
    """

    if not _record_is_material(record):
        raise ValueError("The requested asset is not a .mat material library")
    from . import import_max

    loader = (
        getattr(import_max, "import_mat_library", None)
        or getattr(import_max, "import_material_library", None))
    if not callable(loader):
        raise RuntimeError(
            "Material-library import is unavailable; update MaxAsset fully")

    context = context or bpy.context
    target = _target_object(target_object)
    try:
        from .asset_browser import import_defaults
        defaults = import_defaults(context)
        preserve_original_gamma_2_2 = bool(
            defaults.get("preserve_original_gamma_2_2", False))
        reuse_existing_materials = str(
            defaults.get("material_import_mode", 'REUSE')) != 'NEW'
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        preserve_original_gamma_2_2 = False
        reuse_existing_materials = True
    kwargs = {
        "filename": str(record.filepath),
        "image_search_root": str(record.image_search_root),
        "preserve_original_gamma_2_2": preserve_original_gamma_2_2,
        "reuse_existing_materials": reuse_existing_materials,
    }
    # ``import_material_library`` was intentionally introduced as a small,
    # standalone public API.  The TypeError fallback keeps this route usable
    # during live add-on reloads where an older import_max module can remain
    # resident until Blender restarts.
    try:
        materials = loader(context=context, target_object=target, **kwargs)
    except TypeError:
        try:
            materials = loader(target_object=target, **kwargs)
        except TypeError:
            try:
                materials = loader(**kwargs)
            except TypeError:
                legacy_kwargs = dict(kwargs)
                legacy_kwargs.pop("reuse_existing_materials", None)
                try:
                    materials = loader(**legacy_kwargs)
                except TypeError:
                    # Compatibility for the provisional public API used by
                    # early 1.1.7 builds before ``filename`` was standardized.
                    legacy_kwargs["filepath"] = legacy_kwargs.pop("filename")
                    materials = loader(**legacy_kwargs)
    if materials is None:
        materials = ()
    if isinstance(materials, bpy.types.Material):
        materials = (materials,)
    else:
        try:
            materials = tuple(materials)
        except TypeError:
            materials = ()
    _assign_first_material(
        target, materials, scene=getattr(context, "scene", None))
    return materials


def _invoke_single_record(
        record, context=None, placement_location=None, target_object=None):
    from .asset_browser import background_import_enabled

    context = context or bpy.context
    archive_cache = _archive_cache_for_record(record)
    if _record_is_material(record):
        try:
            materials = import_material_record(
                record, context=context, target_object=target_object)
        except Exception as exc:
            print(f"\tMAX material import failed: {exc}")
            return {'CANCELLED'}
        if not materials:
            return {'CANCELLED'}
        return {'FINISHED'}
    if background_import_enabled(context):
        from .background_import import background_import_busy

        if background_import_busy():
            if archive_cache is not None and temp_storage.cleanup_enabled(
                    context, bpy_module=bpy):
                finalize_archive_cache(
                    archive_cache,
                    context=context,
                    require_all_imported=False,
                    cleanup_requested=True,
                )
            return {'CANCELLED'}
    # Use the standard MAX dialog in both modes.  ImportMax.execute reads the
    # add-on preference after the user confirms Include/Transform options.
    keywords = {
        "filepath": str(record.filepath),
        "image_search_root": str(record.image_search_root),
        # Archive assets default to a recursive scan of the complete
        # extraction root, independent of the direct-MAX preference.  The
        # import dialog can still turn this off explicitly before confirming.
        "use_image_search": True,
    }
    if archive_cache is not None:
        keywords["archive_cache_directory"] = str(archive_cache)
    if placement_location is not None:
        keywords.update({
            "place_at_cursor": True,
            "use_placement_location": True,
            "placement_location": tuple(
                float(value) for value in placement_location),
        })
    keywords = _supported_operator_keywords(
        bpy.ops.import_scene.max, keywords)
    return bpy.ops.import_scene.max('INVOKE_DEFAULT', **keywords)


def _draw_import_include(layout, operator) -> None:
    box = layout.box()
    box.label(text=_("Include"), icon='OUTLINER_OB_GROUP_INSTANCE')
    column = box.column(align=True)
    row = column.row(align=True)
    row.prop(operator, "use_image_search")
    row.label(
        text="",
        icon='OUTLINER_OB_IMAGE'
        if operator.use_image_search else 'IMAGE_DATA',
    )
    try:
        layout.prop(operator, "preserve_original_quad_topology")
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    column.prop(operator, "object_filter")
    row = column.row(align=True)
    row.prop(operator, "use_collection")
    row.label(
        text="",
        icon='OUTLINER_COLLECTION'
        if operator.use_collection else 'GROUP',
    )


def _draw_import_transform(layout, operator) -> None:
    box = layout.box()
    box.label(text=_("Transform"), icon='ORIENTATION_GLOBAL')
    column = box.column(align=True)
    column.prop(operator, "use_auto_unit")
    column.prop(operator, "scale_objects")
    row = column.row(align=True)
    row.prop(operator, "use_apply_matrix")
    row.label(
        text="",
        icon='VIEW_ORTHO'
        if operator.use_apply_matrix else 'MESH_GRID',
    )
    column.prop(operator, "axis_forward")
    column.prop(operator, "axis_up")
    column.prop(operator, "smooth_angle")
    column.prop(operator, "place_at_cursor")


class MAX_PG_zip_entry(bpy.types.PropertyGroup):
    relative_path: StringProperty(
        name="MAX Path",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    filepath: StringProperty(
        name="Extracted File",
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    archive_path: StringProperty(
        name="Source File",
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    cache_directory: StringProperty(
        name="Image Search Root",
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    kind: StringProperty(
        name="Asset Type",
        default="MAX",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    target_object_name: StringProperty(
        name="Target Object",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    selected: BoolProperty(
        name="Import",
        default=False,
        options={'SKIP_SAVE'},
    )
    imported: BoolProperty(
        name="Imported",
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    use_placement_location: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    placement_location: FloatVectorProperty(
        subtype='TRANSLATION',
        size=3,
        options={'HIDDEN', 'SKIP_SAVE'},
    )


class MAX_UL_zip_files(bpy.types.UIList):
    bl_idname = "MAX_UL_zip_files"

    def draw_item(
            self, context, layout, data, item, icon, active_data,
            active_property, index, flt_flag):
        del context, data, icon, active_data, active_property, index, flt_flag
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            row = layout.row(align=True)
            row.prop(item, "selected", text="")
            row.label(
                text=item.relative_path,
                icon=(
                    'CHECKMARK' if item.imported
                    else 'MATERIAL' if str(item.kind).upper() == 'MAT'
                    else 'FILE_3D'
                ),
            )
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(
                text="",
                icon=(
                    'CHECKMARK' if item.imported
                    else 'MATERIAL' if str(item.kind).upper() == 'MAT'
                    else 'FILE_3D'
                ),
            )


class MAX_OT_zip_set_selection(bpy.types.Operator):
    bl_idname = "max.zip_set_selection"
    bl_label = "Set MAX Archive Selection"
    bl_description = "Select or deselect all pending MAX files"
    bl_options = {'INTERNAL'}

    selected: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return bool(context.window_manager.max_zip_entries)

    def execute(self, context):
        for entry in context.window_manager.max_zip_entries:
            entry.selected = self.selected
        return {'FINISHED'}


class MAX_OT_zip_clear_pending(bpy.types.Operator):
    bl_idname = "max.zip_clear_pending"
    bl_label = "Clear MAX Archive List"
    bl_description = (
        "Clear the pending list and safely release its temporary archive files"
    )
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return bool(context.window_manager.max_zip_entries)

    def execute(self, context):
        reports = _release_pending_archive_caches(context)
        _clear_pending(context.window_manager)
        errors = [
            error for report in reports for error in (report.errors or [])]
        if errors:
            self.report(
                {'WARNING'},
                _("List cleared; temporary files were kept: %s") % errors[0],
            )
        return {'FINISHED'}


@orientation_helper(axis_forward='Y', axis_up='Z')
class MAX_OT_zip_import_selected(bpy.types.Operator):
    bl_idname = "max.zip_import_selected"
    bl_label = "Import Selected Assets"
    bl_description = (
        "Import the checked MAX scenes and material libraries from the archive"
    )
    bl_options = {'REGISTER', 'UNDO'}

    scale_objects: FloatProperty(
        name="Scale",
        description="Additional scale applied after automatic MAX unit conversion",
        min=0.0,
        max=10000.0,
        soft_min=0.0,
        soft_max=10000.0,
        default=1.0,
    )
    use_auto_unit: BoolProperty(
        name="Auto Unit",
        description="Read the MAX system unit and convert dimensions to Blender meters",
        default=True,
    )
    use_image_search: BoolProperty(
        name="Image Search",
        description=(
            "Search extracted subdirectories for associated images "
            "(may be slow)"
        ),
        default=True,
    )
    object_filter: EnumProperty(
        name="Object Filter",
        options={'ENUM_FLAG'},
        items=OBJECT_FILTER_ITEMS,
        description="Object types to import",
        default=DEFAULT_OBJECT_FILTER,
    )
    use_collection: BoolProperty(
        name="Collection",
        description="Create a separate collection for each selected MAX file",
        default=True,
    )
    rename_shader_nodes: BoolProperty(
        name="Rename Shader Nodes",
        description=(
            "Replace Blender's native Shader Node names with MAX material "
            "and map names"
        ),
        default=True,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    use_apply_matrix: BoolProperty(
        name="Apply Matrix",
        description="Use matrix to transform the objects",
        default=True,
    )
    preserve_original_quad_topology: BoolProperty(
        name="Preserve Original Quad Topology",
        description=(
            "Keep the original 3ds Max polygon and quad boundaries whenever "
            "the source mesh stores them"
        ),
        default=False,
    )
    preserve_original_gamma_2_2: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    smooth_angle: FloatProperty(
        name="Smooth by Angle",
        description=(
            "Add Blender's native Smooth by Angle modifier to every imported "
            "mesh using this angle"
        ),
        subtype='ANGLE',
        min=0.0,
        max=math.pi,
        default=math.radians(30.0),
    )
    place_at_cursor: BoolProperty(
        name="Place at 3D Cursor",
        description=(
            "Offset imported top-level objects so the MAX scene origin is "
            "placed at the 3D Cursor"
        ),
        default=False,
    )
    @classmethod
    def poll(cls, context):
        return any(
            entry.selected
            for entry in context.window_manager.max_zip_entries
        )

    def draw(self, context):
        del context
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        _draw_import_include(layout, self)
        _draw_import_transform(layout, self)

    def invoke(self, context, event):
        del event
        from .asset_browser import (
            apply_import_defaults,
            import_options_popup_enabled,
        )
        image_search_was_set = self.properties.is_property_set(
            "use_image_search")
        apply_import_defaults(self, context)
        if not image_search_was_set:
            self.use_image_search = True
        if any(
                entry.selected and entry.use_placement_location
                for entry in context.window_manager.max_zip_entries):
            self.place_at_cursor = True
        if not import_options_popup_enabled(context):
            return self.execute(context)
        selected_count = sum(
            entry.selected
            for entry in context.window_manager.max_zip_entries
        )
        return context.window_manager.invoke_props_dialog(
            self,
            width=440,
            title=f"Import {selected_count} MAX File"
            + ("s" if selected_count != 1 else ""),
            confirm_text=_("Import Selected"),
            translate=False,
        )

    def execute(self, context):
        from . import import_max
        from .asset_browser import apply_import_defaults

        # Keep direct EXEC_DEFAULT calls consistent with the N-panel invoke
        # path while preserving any properties explicitly passed by a caller.
        image_search_was_set = self.properties.is_property_set(
            "use_image_search")
        apply_import_defaults(self, context)
        if not image_search_was_set:
            # ZIP, RAR, and 7Z records all store the archive extraction root
            # in cache_directory, so a recursive scan covers every folder in
            # the archive rather than only the MAX file's sibling directory.
            self.use_image_search = True
        try:
            preserve_original_quad_topology = bool(getattr(
                self, "preserve_original_quad_topology", False))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            preserve_original_quad_topology = False
        try:
            preserve_original_gamma_2_2 = bool(getattr(
                self, "preserve_original_gamma_2_2", False))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            preserve_original_gamma_2_2 = False

        entries = [
            entry for entry in context.window_manager.max_zip_entries
            if entry.selected
        ]
        missing = [
            entry.relative_path for entry in entries
            if not Path(entry.filepath).is_file()
        ]
        entries = [
            entry for entry in entries
            if Path(entry.filepath).is_file()
        ]
        if not entries:
            self.report(
                {'ERROR'},
                _("No selected extracted MAX or MAT file is available"),
            )
            return {'CANCELLED'}

        # Material libraries are lightweight datablock imports.  They do not
        # use the model background-conversion worker, and are intentionally
        # applied before model records so a material drop stays responsive.
        material_entries = [
            entry for entry in entries if _record_is_material(entry)]
        entries = [
            entry for entry in entries if not _record_is_material(entry)]
        material_succeeded = 0
        failures: list[str] = list(missing)
        successful_cache_directories: list[Path] = []
        for entry in material_entries:
            try:
                materials = import_material_record(
                    MaxImportRecord(
                        filepath=Path(entry.filepath),
                        display_path=entry.relative_path,
                        source_path=Path(entry.archive_path),
                        image_search_root=Path(entry.cache_directory),
                        kind="MAT",
                    ),
                    context=context,
                    target_object=entry.target_object_name,
                )
                if not materials:
                    failures.append(entry.relative_path)
                    continue
                entry.imported = True
                entry.selected = False
                material_succeeded += 1
                archive_cache = _archive_cache_for_entry(entry)
                if archive_cache is not None:
                    successful_cache_directories.append(archive_cache)
            except Exception:
                traceback.print_exc()
                failures.append(entry.relative_path)

        if not entries:
            cleanup_reports = finalize_archive_caches(
                successful_cache_directories,
                context=context,
                require_all_imported=True,
                cleanup_requested=temp_storage.cleanup_enabled(
                    context, bpy_module=bpy),
            )
            cleanup_errors = [
                error for report in cleanup_reports
                for error in (report.errors or [])
            ]
            if failures:
                self.report(
                    {'WARNING' if material_succeeded else 'ERROR'},
                    _("Imported %d material library item(s); failed: %s")
                    % (material_succeeded, ", ".join(failures[:3])),
                )
                return {'FINISHED'} if material_succeeded else {'CANCELLED'}
            message = _("Imported %d material library item(s)") % material_succeeded
            if cleanup_errors:
                message += "; " + (
                    _("Temporary files were kept: %s") % cleanup_errors[0])
            self.report({'INFO' if not cleanup_errors else 'WARNING'}, message)
            return {'FINISHED'}

        placement_location = next((
            tuple(float(value) for value in entry.placement_location)
            for entry in entries if entry.use_placement_location
        ), None)
        if placement_location is not None:
            self.place_at_cursor = True

        from .asset_browser import background_import_enabled
        cleanup_requested = temp_storage.cleanup_enabled(
            context, bpy_module=bpy)

        if background_import_enabled(context):
            from . import background_import

            options = {
                "scale_objects": self.scale_objects,
                "use_auto_unit": self.use_auto_unit,
                "use_collection": self.use_collection,
                "rename_shader_nodes": self.rename_shader_nodes,
                "use_image_search": self.use_image_search,
                "use_apply_matrix": self.use_apply_matrix,
                "preserve_original_quad_topology": (
                    preserve_original_quad_topology),
                "preserve_original_gamma_2_2": (
                    preserve_original_gamma_2_2),
                "object_filter": sorted(self.object_filter),
                "axis_forward": self.axis_forward,
                "axis_up": self.axis_up,
                "smooth_angle": self.smooth_angle,
                "place_at_cursor": self.place_at_cursor,
                "cursor_location": [
                    float(value) for value in (
                        placement_location
                        if placement_location is not None
                        else context.scene.cursor.location
                    )
                ],
            }
            try:
                count = background_import.start_background_imports([
                    {
                        "filepath": entry.filepath,
                        "image_search_root": entry.cache_directory,
                        "options": {
                            **options,
                            "_pack_image_search_root": bool(
                                cleanup_requested
                                and _archive_cache_for_entry(entry)),
                        },
                        "cleanup_temporary_files": cleanup_requested,
                        "archive_cache_directory": (
                            str(_archive_cache_for_entry(entry))
                            if _archive_cache_for_entry(entry) else ""),
                    }
                    for entry in entries
                ])
            except (OSError, RuntimeError, ValueError) as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            for entry in entries:
                entry.selected = False
            message = _("Queued %d MAX file(s) for background import") % count
            if material_succeeded:
                message = (
                    _("Imported %d material library item(s)")
                    % material_succeeded) + "; " + message
            if failures:
                message += "; " + (
                    _("Failed: %s") % ", ".join(failures[:3]))
            self.report({'WARNING' if failures else 'INFO'}, message)
            return {'FINISHED'}

        global_matrix = axis_conversion(
            from_forward=self.axis_forward,
            from_up=self.axis_up,
        ).to_4x4()

        succeeded = material_succeeded
        window_manager = context.window_manager
        cursor_location = tuple(context.scene.cursor.location)
        window_manager.progress_begin(0, len(entries))
        try:
            for index, entry in enumerate(entries, 1):
                window_manager.progress_update(index - 1)
                try:
                    entry_place_at_cursor = (
                        self.place_at_cursor
                        or entry.use_placement_location
                    )
                    entry_location = (
                        tuple(float(value)
                              for value in entry.placement_location)
                        if entry.use_placement_location
                        else cursor_location
                    )
                    objects_before = (
                        set(bpy.data.objects)
                        if entry_place_at_cursor else ())
                    result = import_max.load(
                        self,
                        context,
                        filepath=entry.filepath,
                        scale_objects=self.scale_objects,
                        use_auto_unit=self.use_auto_unit,
                        use_collection=self.use_collection,
                        rename_shader_nodes=self.rename_shader_nodes,
                        use_image_search=self.use_image_search,
                        image_search_root=entry.cache_directory,
                        object_filter=self.object_filter,
                        use_apply_matrix=self.use_apply_matrix,
                        preserve_original_quad_topology=(
                            preserve_original_quad_topology),
                        preserve_original_gamma_2_2=(
                            preserve_original_gamma_2_2),
                        smooth_angle=self.smooth_angle,
                        global_matrix=global_matrix,
                    )
                    if 'FINISHED' not in result:
                        failures.append(entry.relative_path)
                        continue
                    if entry_place_at_cursor:
                        from .asset_browser import (
                            place_new_objects_at_location,
                        )
                        place_new_objects_at_location(
                            objects_before, entry_location)
                    entry.imported = True
                    entry.selected = False
                    try:
                        from .asset_browser import record_import_history
                        record_import_history(
                            str(getattr(entry, "archive_path", "")
                                or entry.filepath),
                            context,
                        )
                    except (AttributeError, ImportError, ReferenceError,
                            RuntimeError, TypeError, ValueError):
                        pass
                    archive_cache = _archive_cache_for_entry(entry)
                    if archive_cache is not None:
                        successful_cache_directories.append(archive_cache)
                    succeeded += 1
                except Exception:
                    traceback.print_exc()
                    failures.append(entry.relative_path)
                finally:
                    if context.window is not None:
                        context.window.cursor_set('DEFAULT')
                window_manager.progress_update(index)
        finally:
            window_manager.progress_end()

        cleanup_reports = finalize_archive_caches(
            successful_cache_directories,
            context=context,
            require_all_imported=True,
            cleanup_requested=cleanup_requested,
        )
        cleanup_errors = [
            error for report in cleanup_reports
            for error in (report.errors or [])
        ]

        if failures:
            failed_preview = ", ".join(failures[:3])
            if len(failures) > 3:
                failed_preview += ", " + (
                    _("and %d more") % (len(failures) - 3))
            if succeeded:
                if cleanup_errors:
                    failed_preview += "; " + (
                        _("Temporary files were kept: %s")
                        % cleanup_errors[0])
                self.report(
                    {'WARNING'},
                    _("Imported %d; failed: %s")
                    % (succeeded, failed_preview),
                )
                return {'FINISHED'}
            self.report(
                {'ERROR'},
                _("Asset import failed: %s") % failed_preview,
            )
            return {'CANCELLED'}

        if cleanup_errors:
            self.report(
                {'WARNING'},
                (_("Imported %d asset file(s)") % succeeded)
                + "; "
                + (_("Import ended, but temporary archive files were kept: %s")
                   % cleanup_errors[0]),
            )
        else:
            self.report(
                {'INFO'},
                _("Imported %d asset file(s)") % succeeded,
            )
        return {'FINISHED'}


def _archive_input_paths(operator) -> list[Path]:
    """Return paths supplied by either Blender's selector or FileHandler."""

    files = tuple(getattr(operator, "files", ()) or ())
    if files:
        directory = Path(str(getattr(operator, "directory", "") or ""))
        return [directory / item.name for item in files]
    filepath = str(getattr(operator, "filepath", "") or "")
    return [Path(filepath)] if filepath else []


def _complete_archive_paths(
        operator, context, source_paths, prepared_archives, errors,
        placement_location=None, *, source_label="Archive",
        ignored_count=0, precache_only=False, target_object_name=""):
    """Finish one extraction result on Blender's main thread."""

    window_manager = context.window_manager
    source_paths = list(source_paths)
    records = _records_from_sources(source_paths, prepared_archives)
    if not records:
        operator.report(
            {'ERROR'},
            errors[0] if errors else _("No MAX or MAT files were found"),
        )
        return {'CANCELLED'}

    if precache_only:
        from . import background_import
        from .asset_browser import import_defaults

        if background_import.background_import_busy():
            operator.report(
                {'WARNING'}, _("A background MAX import is already running"))
            return {'CANCELLED'}
        defaults = import_defaults(context)
        options = dict(defaults)
        options.update({
            "object_filter": sorted(defaults.get(
                "object_filter", DEFAULT_OBJECT_FILTER)),
            # Normal archive import always searches the complete extraction
            # tree, even when direct-MAX image search is disabled.
            "use_image_search": True,
            "place_at_cursor": False,
            "cursor_location": [0.0, 0.0, 0.0],
        })
        cleanup_requested = temp_storage.cleanup_enabled(
            context, bpy_module=bpy)
        cache_records = [
            record for record in records if not _record_is_material(record)]
        if not cache_records:
            operator.report(
                {'INFO'}, _("Material archives are ready without MAX conversion"))
            return {'FINISHED'}
        try:
            count = background_import.start_background_imports([
                {
                    "filepath": record.filepath,
                    "image_search_root": record.image_search_root,
                    "options": {
                        **options,
                        "_pack_image_search_root": bool(
                            _archive_cache_for_record(record)),
                    },
                    "cleanup_temporary_files": cleanup_requested,
                    "archive_cache_directory": str(
                        _archive_cache_for_record(record) or ""),
                    "precache_only": True,
                }
                for record in cache_records
            ])
        except (OSError, RuntimeError, ValueError) as exc:
            operator.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        operator.report(
            {'INFO'},
            _("Preparing %d persistent MAX cache item(s) in background") % count,
        )
        return {'FINISHED'}

    if len(records) == 1:
        _release_pending_archive_caches(
            context,
            preserve=(_archive_cache_for_record(records[0]),),
        )
        _clear_pending(window_manager)
        result = _invoke_single_record(
            records[0],
            context=context,
            placement_location=placement_location,
            target_object=target_object_name,
        )
        # Material-only archives do not pass through ImportMax's model cleanup
        # hook.  The archive has already been catalogued on the main thread,
        # so pack every image while the source tree still exists before the
        # temporary directory is released.
        if ('FINISHED' in result and _record_is_material(records[0])):
            archive_cache = _archive_cache_for_record(records[0])
            if archive_cache is not None:
                finalize_archive_cache(
                    archive_cache,
                    context=context,
                    require_all_imported=False,
                    cleanup_requested=temp_storage.cleanup_enabled(
                        context, bpy_module=bpy),
                )
        from .asset_browser import background_import_enabled
        if background_import_enabled(context) and 'CANCELLED' in result:
            operator.report(
                {'WARNING'}, _("A background MAX import is already running"))
            return {'CANCELLED'}
        if errors:
            operator.report({'WARNING'}, errors[0])
        elif ignored_count:
            operator.report(
                {'WARNING'},
                _("Ignored %d unsupported item(s)") % ignored_count,
            )
        elif (prepared_archives
              and any(prepared.reused_cache
                      for prepared in prepared_archives)):
            operator.report(
                {'INFO'},
                _("Using the existing extracted archive cache"),
            )
        return {'CANCELLED'} if 'CANCELLED' in result else {'FINISHED'}

    if str(source_label).casefold() == "clipboard":
        source_count = len(source_paths)
        summary = _("Clipboard · %d source(s) · %d asset file(s)") % (
            source_count, len(records))
    else:
        archive_count = len(prepared_archives)
        summary = _("%d archive(s) · %d asset file(s)") % (
            archive_count, len(records))
    _populate_pending(
        context,
        records,
        summary,
        placement_location=placement_location,
        target_object_name=target_object_name,
    )

    if str(source_label).casefold() == "clipboard":
        message = _(
            "Found %d MAX/MAT asset file(s) from the clipboard. "
            "Choose files in %s.") % (len(records), _queue_location(context))
    else:
        message = _(
            "Found %d MAX/MAT asset file(s). Choose files in %s.") % (
                len(records), _queue_location(context))
    warning_count = len(errors) + max(0, int(ignored_count))
    if warning_count:
        message += " " + (_("Ignored %d item(s).") % warning_count)
        operator.report({'WARNING'}, message)
    else:
        operator.report({'INFO'}, message)
    _maybe_show_pending_popup(context)
    return {'FINISHED'}


def _execute_archive_paths(
        operator, context, archive_paths, placement_location=None,
        target_object_name=""):
    """Run the shared ZIP/RAR/7Z import flow for selector and drop actions."""

    archive_paths = [Path(path) for path in archive_paths]
    if not archive_paths:
        operator.report({'ERROR'}, _("No archive was selected"))
        return {'CANCELLED'}

    unsupported = [
        path for path in archive_paths
        if path.suffix.casefold() not in SUPPORTED_ARCHIVE_EXTENSIONS
    ]
    if unsupported:
        operator.report(
            {'ERROR'},
            _("Unsupported archive type: %s") % unsupported[0].suffix,
        )
        return {'CANCELLED'}

    # CLI/background Blender has no persistent event loop in which to deliver
    # a worker result, so retain the deterministic synchronous path there.
    # Interactive Blender uses a daemon extraction thread and a short main-
    # thread timer for progress, image cataloguing and the final import call.
    if not bpy.app.background:
        return _start_archive_extraction(
            operator,
            context,
            archive_paths,
            archive_paths,
            placement_location=placement_location,
            target_object_name=target_object_name,
        )

    prepared_archives, errors = _prepare_archives(
        context.window_manager, archive_paths)
    return _complete_archive_paths(
        operator,
        context,
        archive_paths,
        prepared_archives,
        errors,
        placement_location=placement_location,
        target_object_name=target_object_name,
    )


class MAX_OT_archive_extract_finish(bpy.types.Operator):
    """Main-thread handoff for a completed archive worker."""

    bl_idname = "max.archive_extract_finish"
    bl_label = "Finish MAX Archive Extraction"
    bl_options = {'INTERNAL'}

    job_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        job = _ARCHIVE_EXTRACTION_JOBS.pop(str(self.job_id), None)
        if job is None:
            return {'CANCELLED'}
        try:
            context.window_manager.progress_end()
        except (AttributeError, ReferenceError, RuntimeError):
            pass
        with job.lock:
            prepared_archives = list(job.prepared_archives)
            errors = list(job.errors)
        if not job.precache_only:
            for prepared in prepared_archives:
                _catalog_prepared_archive(context.window_manager, prepared)
        return _complete_archive_paths(
            self,
            context,
            list(job.source_paths),
            prepared_archives,
            errors,
            placement_location=job.placement_location,
            source_label=job.source_label,
            ignored_count=job.ignored_count,
            precache_only=job.precache_only,
            target_object_name=job.target_object_name,
        )


def start_asset_precache(operator, context, archive_path):
    """Extract one browser archive and cache every contained MAX in background."""

    path = Path(archive_path).expanduser().resolve(strict=False)
    if path.suffix.casefold() not in SUPPORTED_ARCHIVE_EXTENSIONS:
        operator.report(
            {'ERROR'}, _("Choose a ZIP, RAR, or 7Z MAX archive"))
        return {'CANCELLED'}
    if not bpy.app.background:
        return _start_archive_extraction(
            operator, context, [path], [path],
            source_label="Cache", precache_only=True)
    prepared, errors = _prepare_archives(context.window_manager, [path])
    return _complete_archive_paths(
        operator, context, [path], prepared, errors,
        source_label="Cache", precache_only=True)


class MAX_OT_import_zip(bpy.types.Operator, ImportHelper):
    bl_idname = "import_scene.max_zip"
    bl_label = "Import 3DsMax Archive"
    bl_description = "Extract an archive and import its MAX file(s)"
    bl_options = {'REGISTER'}

    filename_ext = ".zip"
    filter_glob: StringProperty(
        default="*.zip;*.maxzip;*.7z;*.rar",
        options={'HIDDEN'},
    )
    files: CollectionProperty(
        type=bpy.types.OperatorFileListElement,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    directory: StringProperty(
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    use_placement_location: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    placement_location: FloatVectorProperty(
        subtype='TRANSLATION',
        size=3,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    target_object_name: StringProperty(
        name="Target Object",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    def invoke(self, context, event):
        del event
        if self.properties.is_property_set("filepath") or self.files:
            return self.execute(context)
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def _input_paths(self) -> list[Path]:
        return _archive_input_paths(self)

    def execute(self, context):
        archive_paths = self._input_paths()
        placement_location = (
            tuple(float(value) for value in self.placement_location)
            if self.use_placement_location else None
        )
        return _execute_archive_paths(
            self,
            context,
            archive_paths,
            placement_location=placement_location,
            target_object_name=self.target_object_name,
        )


class MAX_OT_drop_archives(bpy.types.Operator):
    """Dedicated OS drag-and-drop entry point without a file selector."""

    bl_idname = "max.drop_archives"
    bl_label = "Drop 3DsMax Archive"
    bl_description = "Import ZIP, RAR, or 7Z archives dropped into Blender"
    bl_options = {'REGISTER', 'INTERNAL'}

    filepath: StringProperty(
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    files: CollectionProperty(
        type=bpy.types.OperatorFileListElement,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    directory: StringProperty(
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    target_object_name: StringProperty(
        name="Target Object",
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def invoke(self, context, event):
        del event
        return self.execute(context)

    def execute(self, context):
        return _execute_archive_paths(
            self,
            context,
            _archive_input_paths(self),
            target_object_name=self.target_object_name,
        )


class MAX_OT_paste_clipboard_import(bpy.types.Operator):
    bl_idname = "max.paste_clipboard_import"
    bl_label = "Paste Clipboard and Import"
    bl_description = (
        "Import MAX, MAT, ZIP, MAXZIP, 7Z, or RAR files copied in the system file manager"
    )
    bl_options = {'REGISTER'}

    def execute(self, context):
        try:
            clipboard_text = context.window_manager.clipboard
        except (AttributeError, RuntimeError):
            clipboard_text = ""
        clipboard_paths = clipboard_support.read_clipboard_paths(
            text_fallback=clipboard_text)
        if not clipboard_paths:
            self.report(
                {'ERROR'},
                _("Clipboard contains no existing copied file paths"),
            )
            return {'CANCELLED'}

        source_paths = [
            path for path in clipboard_paths
            if path.is_file()
            and path.suffix.casefold() in SUPPORTED_CLIPBOARD_EXTENSIONS
        ]
        ignored_count = len(clipboard_paths) - len(source_paths)
        if not source_paths:
            self.report(
                {'ERROR'},
                _(
                    "Clipboard contains no .max, .mat, .zip, .maxzip, .7z, "
                    "or .rar files"),
            )
            return {'CANCELLED'}

        archive_paths = [
            path for path in source_paths
            if path.suffix.casefold() in SUPPORTED_ARCHIVE_EXTENSIONS
        ]
        if archive_paths and not bpy.app.background:
            return _start_archive_extraction(
                self,
                context,
                source_paths,
                archive_paths,
                source_label="Clipboard",
                ignored_count=ignored_count,
            )

        prepared_archives, errors = _prepare_archives(
            context.window_manager, archive_paths)
        return _complete_archive_paths(
            self,
            context,
            source_paths,
            prepared_archives,
            errors,
            source_label="Clipboard",
            ignored_count=ignored_count,
        )


def poll_archive_file_drop(context) -> bool:
    """Allow archive drops throughout Blender's main editing windows.

    The generic object-drop poll only accepts the 3D Viewport and a View Layer
    Outliner.  Max Asset Browser and Max Texture Browser use Image Editor
    areas, so valid archives dragged there were silently rejected.  Keep the
    Preferences editor excluded so dropping an add-on/extension ZIP there can
    retain Blender's native install behaviour.
    """

    area = getattr(context, "area", None)
    return bool(
        area is not None
        and area.type not in {'EMPTY', 'PREFERENCES'}
    )


class IO_FH_max_zip(bpy.types.FileHandler):
    bl_idname = "IO_FH_max_zip"
    bl_label = "3DsMax Archive"
    bl_import_operator = MAX_OT_drop_archives.bl_idname
    bl_file_extensions = ".zip;.maxzip;.7z;.rar"

    @classmethod
    def poll_drop(cls, context):
        return poll_archive_file_drop(context)


def _draw_pending_entries(layout, context) -> None:
    """Draw the shared archive chooser used by the panel and popup."""

    window_manager = context.window_manager
    entries = window_manager.max_zip_entries
    if not entries:
        return
    selected_count = sum(entry.selected for entry in entries)
    imported_count = sum(entry.imported for entry in entries)
    state = layout.box().row(align=True)
    state.alignment = 'CENTER'
    state.label(text=str(len(entries)), icon='FILE_3D')
    state.label(text=str(selected_count), icon='CHECKBOX_HLT')
    if imported_count:
        state.label(text=str(imported_count), icon='CHECKMARK')

    rows = min(max(len(entries), 3), 10)
    pending = layout.box()
    pending.template_list(
        MAX_UL_zip_files.bl_idname,
        "",
        window_manager,
        "max_zip_entries",
        window_manager,
        "max_zip_active_index",
        rows=rows,
    )

    actions = layout.box().grid_flow(
        columns=2,
        even_columns=True,
        even_rows=True,
        align=True,
    )
    actions.scale_y = 1.25
    operator = actions.operator(
        MAX_OT_zip_set_selection.bl_idname,
        text=_("Select All"),
        icon='CHECKBOX_HLT',
    )
    operator.selected = True
    operator = actions.operator(
        MAX_OT_zip_set_selection.bl_idname,
        text=_("Select None"),
        icon='CHECKBOX_DEHLT',
    )
    operator.selected = False

    from .asset_browser import background_import_enabled
    from .background_import import background_import_busy
    import_action = actions.row(align=True)
    import_action.enabled = not (
        background_import_enabled(context) and background_import_busy())
    import_action.operator(
        MAX_OT_zip_import_selected.bl_idname,
        text=_("Import Selected"),
        icon='IMPORT',
    )
    actions.operator(
        MAX_OT_zip_clear_pending.bl_idname,
        text=_("Clear List"),
        icon='X',
    )


class MAX_OT_zip_choose_files(bpy.types.Operator):
    bl_idname = "max.zip_choose_files"
    bl_label = "Choose MAX Assets"
    bl_description = "Choose which MAX scenes or materials to import"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return bool(context.window_manager.max_zip_entries)

    def invoke(self, context, event):
        del event
        return context.window_manager.invoke_popup(self, width=520)

    def draw(self, context):
        layout = self.layout
        summary = str(context.window_manager.max_zip_source_summary or "")
        if summary:
            header = layout.box()
            header.label(text=summary, icon='PACKAGE')
        _draw_pending_entries(layout, context)

    def execute(self, context):
        del context
        return {'FINISHED'}


class MAX_PT_zip_import(bpy.types.Panel):
    bl_idname = "MAX_PT_zip_import"
    bl_label = "Importer"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Max Asset"
    bl_order = 0

    @classmethod
    def poll(cls, context):
        from .asset_browser import viewport_n_panel_enabled
        return viewport_n_panel_enabled(context)

    def draw(self, context):
        layout = self.layout

        from . import background_import
        draw_archive_extraction_status(layout)
        background_import.draw_background_import_status(layout, context)

        quick_actions = layout.box()
        toolbar = quick_actions.column(align=True)
        toolbar.scale_y = 1.3
        toolbar.operator(
            MAX_OT_paste_clipboard_import.bl_idname,
            text=_("Paste Clipboard"),
            icon='PASTEDOWN',
        )
        toolbar.operator(
            MAX_OT_import_zip.bl_idname,
            text=_("Import Archive"),
            icon='FILE_FOLDER',
        )
        toolbar.operator(
            "max.relink_missing_textures",
            text=_("Relink Textures"),
            icon='IMAGE_DATA',
        )

        _draw_pending_entries(layout, context)


class MAX_PT_zip_import_asset_browser(bpy.types.Panel):
    bl_idname = "MAX_PT_zip_import_asset_browser"
    bl_label = "MAX Archive Import"
    bl_space_type = 'FILE_BROWSER'
    bl_region_type = 'TOOL_PROPS'
    bl_order = 990

    @classmethod
    def poll(cls, context):
        from .asset_browser import viewport_n_panel_enabled
        space = context.space_data
        return bool(
            not viewport_n_panel_enabled(context)
            and space and space.type == 'FILE_BROWSER'
            and space.browse_mode == 'ASSETS')

    def draw(self, context):
        MAX_PT_zip_import.draw(self, context)

def menu_func(self, context):
    del context
    self.layout.operator(
        MAX_OT_import_zip.bl_idname,
        text=_("3DsMax Archive (.zip/.7z/.rar)"),
    )


_CLASSES = (
    MAX_UL_zip_files,
    MAX_OT_zip_set_selection,
    MAX_OT_zip_clear_pending,
    MAX_OT_zip_import_selected,
    MAX_OT_zip_choose_files,
    MAX_OT_archive_extract_finish,
    MAX_OT_import_zip,
    MAX_OT_drop_archives,
    MAX_OT_paste_clipboard_import,
    IO_FH_max_zip,
    MAX_PT_zip_import,
    MAX_PT_zip_import_asset_browser,
)


def register():
    bpy.utils.register_class(MAX_PG_zip_entry)
    bpy.types.WindowManager.max_zip_entries = CollectionProperty(
        type=MAX_PG_zip_entry,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_zip_active_index = IntProperty(
        default=0,
        min=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_zip_source_summary = StringProperty(
        default="",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func)
    _install_native_extension_zip_router()


def unregister():
    if bpy.app.timers.is_registered(_archive_extraction_timer):
        bpy.app.timers.unregister(_archive_extraction_timer)
    _ARCHIVE_EXTRACTION_JOBS.clear()
    try:
        bpy.context.window_manager.progress_end()
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    _remove_native_extension_zip_router()
    bpy.types.TOPBAR_MT_file_import.remove(menu_func)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    del bpy.types.WindowManager.max_zip_source_summary
    del bpy.types.WindowManager.max_zip_active_index
    del bpy.types.WindowManager.max_zip_entries
    bpy.utils.unregister_class(MAX_PG_zip_entry)
