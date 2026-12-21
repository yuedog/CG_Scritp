# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Embedded MAX browser, native Asset Library bridge, and viewport drops."""

from __future__ import annotations

from array import array
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import math
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import bpy
import bpy.utils.previews
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from gpu_extras.presets import draw_texture_2d
from bpy_extras import view3d_utils
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)
from mathutils import Matrix, Vector

from . import asset_index, i18n, max_thumbnail, thumbnail_cache, skp_integration
from .asset_preview_queue import ThumbnailWorkQueue


# ``importlib.reload()`` keeps the previous module dictionary.  Stop timer
# callbacks created by the old function objects before defining replacements;
# otherwise a development/add-on reload can leave multiple persistent native
# browser watchers running at once.
_previous_restore_browser = globals().get("_restore_browser_area")
if _previous_restore_browser is not None:
    try:
        if (
                globals().get("_browser_surface_instance") is not None
                or globals().get("_browser_window_pointer", 0)):
            _previous_restore_browser(suppress_native=False)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
_previous_clear_asset_drop = globals().get("_clear_asset_drop")
if _previous_clear_asset_drop is not None:
    try:
        _previous_clear_asset_drop()
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
_previous_window_manager = getattr(bpy.context, "window_manager", None)
if _previous_window_manager is not None:
    try:
        for _previous_collection_name in (
                "max_asset_entries", "max_asset_history_entries"):
            for _previous_entry in getattr(
                    _previous_window_manager, _previous_collection_name, ()):
                _previous_entry.preview_icon = 0
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
_previous_preview_collection = globals().get("_preview_collection")
if _previous_preview_collection is not None:
    try:
        bpy.utils.previews.remove(_previous_preview_collection)
    except (KeyError, ReferenceError, RuntimeError, ValueError):
        pass
for _previous_owned_timer in tuple(globals().get(
        "_owned_one_shot_timers", ())):
    try:
        if bpy.app.timers.is_registered(_previous_owned_timer):
            bpy.app.timers.unregister(_previous_owned_timer)
    except (ReferenceError, RuntimeError, ValueError):
        pass
_previous_browser_surface_watch = globals().get("_browser_surface_watch")
_previous_native_asset_bridge_watch = globals().get(
    "_native_asset_bridge_watch")
_previous_embedded_preview_poll = globals().get("_embedded_preview_poll")
_previous_asset_scan_poll = globals().get("_asset_scan_poll")
_previous_virtual_page_preload_poll = globals().get(
    "_virtual_page_preload_poll")
for _previous_timer in (
        _previous_browser_surface_watch, _previous_native_asset_bridge_watch,
        _previous_embedded_preview_poll, _previous_asset_scan_poll,
        _previous_virtual_page_preload_poll):
    if _previous_timer is None:
        continue
    try:
        if bpy.app.timers.is_registered(_previous_timer):
            bpy.app.timers.unregister(_previous_timer)
    except (ReferenceError, RuntimeError, ValueError):
        pass
_previous_thumbnail_executor = globals().get("_thumbnail_executor")
if _previous_thumbnail_executor is not None:
    for _previous_future in tuple(globals().get(
            "_thumbnail_futures", ())):
        _previous_future.cancel()
    try:
        _previous_thumbnail_executor.shutdown(
            wait=False, cancel_futures=True)
    except (RuntimeError, TypeError):
        pass
_previous_scan_executor = globals().get("_asset_scan_executor")
if _previous_scan_executor is not None:
    _previous_scan_future = globals().get("_asset_scan_future")
    if _previous_scan_future is not None:
        _previous_scan_future.cancel()
    try:
        _previous_scan_executor.shutdown(wait=False, cancel_futures=True)
    except (RuntimeError, TypeError):
        pass
_previous_virtual_page_executor = globals().get(
    "_asset_virtual_page_executor")
if _previous_virtual_page_executor is not None:
    for _previous_future in tuple(globals().get(
            "_asset_virtual_page_futures", ())):
        _previous_future.cancel()
    try:
        _previous_virtual_page_executor.shutdown(
            wait=False, cancel_futures=True)
    except (RuntimeError, TypeError):
        pass
for _previous_process in tuple(globals().get(
        "_material_preview_processes", {}).values()):
    try:
        if _previous_process.poll() is None:
            _previous_process.terminate()
    except (OSError, RuntimeError, ValueError):
        pass
_previous_preview_server = globals().get(
    "_material_preview_server_process")
if _previous_preview_server is not None:
    try:
        if _previous_preview_server.poll() is None:
            _previous_preview_server.terminate()
    except (OSError, RuntimeError, ValueError):
        pass
_previous_preview_queue = globals().get("_material_preview_server_queue")
if _previous_preview_queue:
    try:
        shutil.rmtree(_previous_preview_queue, ignore_errors=True)
    except (OSError, TypeError, ValueError):
        pass


ADDON_ID = __package__.partition(".")[0]
ADDON_DISPLAY_NAME = "MaxAsset"
_preview_collection = None
_asset_enum_cache = []
_asset_enum_cache_key = None
_n_panel_preview_icon_indices = set()
_asset_root_enum_cache = []
_asset_category_enum_cache = []
_asset_category_enum_cache_key = None
_asset_category_lookup = {}
_asset_category_tree_nodes = ()
_asset_category_node_lookup = {}
_asset_category_tree_rows_cache = OrderedDict()
_asset_category_expansion_revision = 0
_asset_category_expanded = set()
_asset_category_seen_nodes = set()
_asset_category_all_count = 0
_asset_category_flat_total = 0
_asset_category_reset_in_progress = False
_failed_preview_icons = set()
_visible_asset_cache_key = None
_visible_asset_cache = ()
_visible_asset_cache_set = frozenset()
_asset_search_keys = []
_asset_entry_revision = 0
_asset_database_path = ""
_asset_database_summary = None
_asset_database_revision = 0
_asset_sidebar_page_key = None
_asset_sidebar_total = 0
_asset_virtual_query_key = None
_asset_virtual_total = 0
_asset_virtual_offset = 0
_asset_virtual_items = ()
_asset_virtual_items_by_key = {}
_asset_virtual_page_cache = OrderedDict()
_asset_virtual_page_executor = None
_asset_virtual_page_futures = {}
_asset_selected_item = None
_asset_selected_global_index = -1
_asset_history_records = OrderedDict()
_asset_history_revision = 0
_asset_history_enum_cache = []
_asset_history_enum_cache_key = None
_asset_history_preview_icon_indices = set()
_thumbnail_preview_revision = 0
_file_3d_icon_id = None
_browser_window_pointer = 0
_browser_area_pointer = 0
_browser_surface_instance = None
_browser_return_state = None
_asset_drop_state = None
_asset_drop_view_handle = None
_asset_drop_pixel_handle = None
_native_bridge_suppressed = {}
_native_library_syncing = False
_native_library_records = set()
_thumbnail_executor = None
_thumbnail_futures = {}
_thumbnail_pending = ThumbnailWorkQueue(capacity=512)
_thumbnail_generation = 0
_thumbnail_entry_indices = {}
_asset_thumbnail_records = OrderedDict()
_thumbnail_requested_keys = set()
_thumbnail_retry_counts = OrderedDict()
# Material previews are generated on explicit selection or by the Import
# Settings batch command, then retained in the persistent thumbnail cache.
# Each is only 128 px and the browser GPU atlas still loads visible cards only.
_selected_material_preview_key = ""
_selected_material_preview_paths = {}
_selected_material_preview_keys = set()
_selected_material_render_keys = set()
_material_preview_processes = {}
_bulk_material_preview_jobs = {}
_bulk_material_preview_completed = 0
_bulk_material_preview_failed = 0
_bulk_material_preview_total = 0
_material_preview_server_process = None
_material_preview_server_queue = None
_material_preview_server_session = "%s-%x" % (os.getpid(), time.time_ns())
_MATERIAL_PREVIEW_CACHE_SCHEMA = (
    "maxasset-native-material-preview-v4-corona-texture-output")
_asset_thumbnail_cache_root = None
_asset_thumbnail_force_reload = False
_asset_scan_executor = None
_asset_scan_future = None
_asset_scan_generation = 0
_asset_scan_messages = queue.SimpleQueue()
_asset_scan_apply_state = None
_asset_scan_dirty = True
_asset_scan_include_skp = None
_owned_one_shot_timers = set()
_thumbnail_cache_prune_started = bool(globals().get(
    "_thumbnail_cache_prune_started", False))


NATIVE_MAX_LIBRARY_NAME = "MaxAsset"
NATIVE_MAX_LIBRARY_PREFIX = f"{NATIVE_MAX_LIBRARY_NAME} · "
NATIVE_MAX_LIBRARY_ALL_ROOT = "__MAXASSET_ALL__"
LEGACY_NATIVE_MAX_LIBRARY_NAME = "Max Asset"
LEGACY_NATIVE_MAX_LIBRARY_PREFIX = f"{LEGACY_NATIVE_MAX_LIBRARY_NAME} · "


AXIS_ITEMS = (
    ('X', "X", "Positive X axis"),
    ('Y', "Y", "Positive Y axis"),
    ('Z', "Z", "Positive Z axis"),
    ('-X', "-X", "Negative X axis"),
    ('-Y', "-Y", "Negative Y axis"),
    ('-Z', "-Z", "Negative Z axis"),
)
DEFAULT_OBJECT_FILTER = {
    'MATERIAL', 'UV', 'EMPTY', 'PRIMITIVE', 'ARMATURE', 'LIGHT', 'CAMERA',
}


def _preferences(context):
    addon = context.preferences.addons.get(ADDON_ID)
    return addon.preferences if addon is not None else None


def _(message):
    """Translate browser UI using Blender's current interface language."""
    return i18n.translate_ui(message, context=bpy.context)


_browser_status_templates = {}


def _set_browser_status(window_manager, property_name, *parts):
    """Retain English RNA status plus templates for live language changes."""
    raw = " · ".join(message % values if values else message
                     for message, values in parts)
    setattr(window_manager, property_name, raw)
    _browser_status_templates[property_name] = (raw, parts)


def _browser_status_text(window_manager, property_name):
    raw = str(getattr(window_manager, property_name, "") or "")
    stored = _browser_status_templates.get(property_name)
    if stored is None or stored[0] != raw:
        return _(raw)
    return " · ".join(_(message) % values if values else _(message)
                       for message, values in stored[1])


def _set_asset_scan_summary_status(window_manager, result):
    parts = [("%d assets", (int(getattr(result, 'asset_count', 0)),))]
    if _asset_summary_uses_compact_catalog(result):
        parts.append(("compact catalog", ()))
    if result.truncated:
        parts.append(("limit reached", ()))
    if result.inaccessible_directories:
        parts.append(("%d inaccessible folders", (result.inaccessible_directories,)))
    _set_browser_status(window_manager, "max_asset_scan_status", *parts)


def _register_owned_timer(callback, *, first_interval: float) -> bool:
    """Register a bounded callback that can be cancelled on add-on reload."""

    def tracked_callback():
        try:
            result = callback()
        except Exception:
            _owned_one_shot_timers.discard(tracked_callback)
            raise
        if result is None:
            _owned_one_shot_timers.discard(tracked_callback)
        return result

    _owned_one_shot_timers.add(tracked_callback)
    try:
        bpy.app.timers.register(
            tracked_callback, first_interval=first_interval)
    except (ReferenceError, RuntimeError, ValueError):
        _owned_one_shot_timers.discard(tracked_callback)
        return False
    return True


def _cancel_owned_timers() -> None:
    """Cancel delayed editor callbacks owned by this module instance."""

    for callback in tuple(_owned_one_shot_timers):
        try:
            if bpy.app.timers.is_registered(callback):
                bpy.app.timers.unregister(callback)
        except (ReferenceError, RuntimeError, ValueError):
            pass
    _owned_one_shot_timers.clear()


def _stop_material_preview_processes() -> None:
    """Terminate hidden preview workers when the add-on is reloaded/disabled."""

    global _material_preview_server_process, _material_preview_server_queue
    global _bulk_material_preview_completed, _bulk_material_preview_failed
    global _bulk_material_preview_total
    processes = {
        id(process): process
        for process in tuple(_material_preview_processes.values())
    }
    if _material_preview_server_process is not None:
        processes[id(_material_preview_server_process)] = (
            _material_preview_server_process)
    for process in tuple(processes.values()):
        try:
            if process.poll() is None:
                process.terminate()
        except (OSError, RuntimeError, ValueError):
            pass
    _material_preview_processes.clear()
    _selected_material_render_keys.clear()
    _bulk_material_preview_jobs.clear()
    _bulk_material_preview_completed = 0
    _bulk_material_preview_failed = 0
    _bulk_material_preview_total = 0
    _material_preview_server_process = None
    if _material_preview_server_queue is not None:
        try:
            shutil.rmtree(_material_preview_server_queue, ignore_errors=True)
        except (OSError, TypeError, ValueError):
            pass
    _material_preview_server_queue = None


def _material_preview_worker_command(worker: Path) -> list[str]:
    addon_root = worker.parent.parent
    backend = str(getattr(
        bpy.context.preferences.system, "gpu_backend", "OPENGL") or
        "OPENGL").casefold()
    if backend not in {"opengl", "vulkan", "metal"}:
        backend = "opengl"
    return [
        str(bpy.app.binary_path),
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--gpu-backend", backend,
        "--python", str(worker),
        "--",
        "--addon-root", str(addon_root),
    ]


def _spawn_material_preview_process(command: list[str]):
    creation_flags = (
        int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if os.name == "nt" else 0)
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )


def _ensure_material_preview_server():
    """Start one hidden Blender and pre-warm native material previews."""

    global _material_preview_server_process, _material_preview_server_queue
    process = _material_preview_server_process
    if process is not None and process.poll() is None:
        return process
    if process is not None:
        for key, owner in tuple(_material_preview_processes.items()):
            if owner is process:
                _material_preview_processes.pop(key, None)
                _selected_material_render_keys.discard(key)
    worker = Path(__file__).resolve().with_name("material_preview_worker.py")
    cache_root = Path(
        _asset_thumbnail_cache_root or _browser_thumbnail_cache_root())
    queue_dir = (
        cache_root / "material-preview-worker" /
        _material_preview_server_session)
    try:
        queue_dir.mkdir(parents=True, exist_ok=True)
        (queue_dir / "ready").unlink(missing_ok=True)
        command = _material_preview_worker_command(worker) + [
            "--queue-dir", str(queue_dir),
            "--idle-timeout", "900",
        ]
        process = _spawn_material_preview_process(command)
    except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
            ValueError):
        return None
    _material_preview_server_process = process
    _material_preview_server_queue = queue_dir
    return process


def _queue_material_preview_request(
        filepath: Path, output: Path, key: str, material_index: int = -1):
    """Submit one atomic request to the warm background preview process."""

    process = _ensure_material_preview_server()
    queue_dir = _material_preview_server_queue
    if process is None or queue_dir is None:
        return None, None, None
    digest = hashlib.sha256(
        key.encode("utf-8", "surrogatepass")).hexdigest()
    request = queue_dir / (digest + ".request.json")
    error = request.with_suffix(".error")
    temporary = request.with_name(request.name + ".tmp")
    try:
        error.unlink(missing_ok=True)
        payload = {
            "source": str(filepath.resolve()),
            "output": str(output.resolve()),
            "material_index": int(material_index),
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, request)
    except (OSError, TypeError, ValueError):
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        return None, None, None
    return process, request, error


def viewport_n_panel_enabled(context=None) -> bool:
    """Return whether MAX tools belong in the 3D Viewport sidebar."""

    context = context or bpy.context
    preferences = _preferences(context)
    if preferences is None:
        return True
    return bool(getattr(preferences, "show_viewport_n_panel", True))


def background_import_enabled(context=None) -> bool:
    """Return the add-on-wide import mode.

    Import entry points use this helper instead of storing a second mode on
    each operator.  Defaulting to background mode also covers short windows
    during registration where Blender has not exposed the preferences yet.
    """

    context = context or bpy.context
    preferences = _preferences(context)
    if preferences is None:
        return True
    return bool(getattr(preferences, "use_background_import", True))


def import_options_popup_enabled(context=None) -> bool:
    """Return whether an import launched with a known path shows options."""

    context = context or bpy.context
    preferences = _preferences(context)
    if preferences is None:
        return False
    return bool(getattr(preferences, "show_import_options", False))


def import_defaults(context=None) -> dict:
    """Return the one Add-on Preferences import preset used by every UI."""

    context = context or bpy.context
    preferences = _preferences(context)
    if preferences is None:
        return {
            "scale_objects": 1.0,
            "use_auto_unit": True,
            "use_image_search": True,
            "object_filter": set(DEFAULT_OBJECT_FILTER),
            "use_collection": False,
            "rename_shader_nodes": True,
            "use_apply_matrix": True,
            "preserve_original_quad_topology": False,
            "preserve_original_gamma_2_2": False,
            "material_import_mode": 'REUSE',
            "smooth_angle": math.radians(30.0),
            "axis_forward": 'Y',
            "axis_up": 'Z',
            "place_at_cursor": False,
        }

    axis_forward = str(getattr(
        preferences, "import_axis_forward", 'Y'))
    axis_up = str(getattr(preferences, "import_axis_up", 'Z'))
    if axis_forward.lstrip('-') == axis_up.lstrip('-'):
        axis_forward, axis_up = 'Y', 'Z'
    return {
        "scale_objects": float(getattr(
            preferences, "import_scale_objects", 1.0)),
        "use_auto_unit": bool(getattr(
            preferences, "import_use_auto_unit", True)),
        "use_image_search": bool(getattr(
            preferences, "import_use_image_search", True)),
        "object_filter": set(getattr(
            preferences, "import_object_filter", DEFAULT_OBJECT_FILTER)),
        "use_collection": bool(getattr(
            preferences, "import_use_collection", False)),
        "rename_shader_nodes": bool(getattr(
            preferences, "import_rename_shader_nodes", True)),
        "use_apply_matrix": bool(getattr(
            preferences, "import_use_apply_matrix", True)),
        "preserve_original_quad_topology": bool(getattr(
            preferences, "import_preserve_original_quad_topology", False)),
        "preserve_original_gamma_2_2": bool(getattr(
            preferences, "import_preserve_original_gamma_2_2", False)),
        "material_import_mode": str(getattr(
            preferences, "import_material_mode", 'REUSE')),
        "smooth_angle": float(getattr(
            preferences, "import_smooth_angle", math.radians(30.0))),
        "axis_forward": axis_forward,
        "axis_up": axis_up,
        "place_at_cursor": bool(getattr(
            preferences, "import_place_at_cursor", False)),
    }


def apply_import_defaults(operator, context=None) -> dict:
    """Fill unset operator values from the shared import preset.

    Values explicitly supplied through ``bpy.ops`` remain authoritative.
    """

    defaults = import_defaults(context)
    for name, value in defaults.items():
        if not hasattr(operator, name):
            continue
        try:
            if operator.is_property_set(name):
                continue
        except (AttributeError, TypeError):
            properties = getattr(operator, "properties", None)
            try:
                if (properties is not None and
                        properties.is_property_set(name)):
                    continue
            except (AttributeError, TypeError):
                pass
        try:
            setattr(operator, name, value)
        except (AttributeError, TypeError, ValueError):
            pass
    return defaults


def place_new_objects_at_location(objects_before, location) -> int:
    """Offset newly created object hierarchies from the source origin."""

    from mathutils import Vector

    before = set(objects_before)
    imported = [obj for obj in bpy.data.objects if obj not in before]
    imported_set = set(imported)
    delta = Vector(location)
    if delta.length_squared <= 1.0e-24:
        return len(imported)
    for obj in imported:
        if obj.parent in imported_set:
            continue
        matrix = obj.matrix_world.copy()
        matrix.translation += delta
        obj.matrix_world = matrix
    return len(imported)


class _VirtualAssetItem:
    """Mutable UI proxy for one SQLite row (never registered in Blender)."""

    __slots__ = (
        "name", "filepath", "root_path", "relative_path", "asset_type",
        "material_index", "material_guid", "material_class",
        "preview_path", "preview_icon", "file_size", "virtual_index",
        "record",
    )

    def __init__(self, record, virtual_index=-1):
        self.name = str(record.display_name)
        self.filepath = str(record.filepath)
        self.root_path = str(record.root)
        self.relative_path = str(record.relative_path)
        self.asset_type = str(record.asset_type)
        self.material_index = int(getattr(record, "material_index", -1))
        self.material_guid = str(getattr(record, "material_guid", "") or "")
        self.material_class = str(
            getattr(record, "material_class", "") or "")
        self.preview_path = (
            str(record.preview_path) if record.preview_path is not None else "")
        self.preview_icon = 0
        self.file_size = min(int(record.file_size), 2_147_483_647)
        self.virtual_index = int(virtual_index)
        self.record = record


def _virtual_item_from_rna(item):
    record = _record_for_asset_item(item)
    return _VirtualAssetItem(
        record, int(getattr(item, "virtual_index", -1)))


def _active_asset(context):
    # The custom browser owns the global SQLite selection only while its
    # drawing surface is alive.  Once it is closed, the compact N-panel must
    # operate exclusively on the user's import history rather than retaining
    # an unrelated card that happened to be selected in the browser.
    if _browser_surface_instance is not None and _asset_selected_item is not None:
        return _asset_selected_item
    history = getattr(
        context.window_manager, "max_asset_history_entries", ())
    history_index = int(getattr(
        context.window_manager, "max_asset_history_active_index", -1))
    if 0 <= history_index < len(history):
        return history[history_index]
    return None


def _asset_filepath_key(filepath) -> str:
    try:
        return os.path.normcase(os.path.abspath(os.fspath(filepath)))
    except (TypeError, ValueError, OSError):
        return ""


def _asset_identity_key(filepath, material_index=-1) -> str:
    key = _asset_filepath_key(filepath)
    try:
        index = int(material_index)
    except (TypeError, ValueError, OverflowError):
        index = -1
    return f"{key}\0mat:{index}" if key and index >= 0 else key


def _asset_item_key(item) -> str:
    return _asset_identity_key(
        getattr(item, "filepath", ""),
        getattr(item, "material_index", -1),
    )


def _asset_record_key(record) -> str:
    return _asset_identity_key(
        getattr(record, "filepath", ""),
        getattr(record, "material_index", -1),
    )


def _record_for_asset_item(item):
    record = getattr(item, "record", None)
    if record is not None:
        return record
    key = _asset_item_key(item)
    cached = _asset_thumbnail_records.get(key)
    if cached is not None:
        return cached
    cached = _asset_history_records.get(key)
    if cached is not None:
        return cached
    filepath = Path(str(getattr(item, "filepath", "") or ""))
    preview_text = str(getattr(item, "preview_path", "") or "")
    return asset_index.AssetRecord(
        filepath=filepath,
        root=Path(str(getattr(item, "root_path", "") or filepath.parent)),
        relative_path=str(getattr(item, "relative_path", "") or ""),
        display_name=str(getattr(item, "name", "") or filepath.stem),
        asset_type=str(getattr(item, "asset_type", "") or ""),
        preview_path=Path(preview_text) if preview_text else None,
        file_size=max(0, int(getattr(item, "file_size", 0) or 0)),
        modified_ns=0,
        material_index=int(getattr(item, "material_index", -1)),
        material_guid=str(getattr(item, "material_guid", "") or ""),
        material_class=str(getattr(item, "material_class", "") or ""),
    )


def _remember_asset_record(record) -> None:
    """Keep only a bounded working set of thumbnail metadata in RAM."""

    key = _asset_record_key(record)
    if not key:
        return
    _asset_thumbnail_records[key] = record
    _asset_thumbnail_records.move_to_end(key)
    while len(_asset_thumbnail_records) > _ASSET_THUMBNAIL_RECORD_CACHE_SIZE:
        _asset_thumbnail_records.popitem(last=False)


def _copy_asset_record_to_rna(item, record, *, preview_path="") -> None:
    """Copy one disk/SQLite record into a bounded Blender RNA entry."""

    item.name = str(record.display_name)
    item.filepath = str(record.filepath)
    item.root_path = str(record.root)
    item.relative_path = str(record.relative_path or "")
    item.asset_type = str(record.asset_type or "")
    item.material_index = int(getattr(record, "material_index", -1))
    item.material_guid = str(getattr(record, "material_guid", "") or "")
    item.material_class = str(getattr(record, "material_class", "") or "")
    item.preview_path = str(preview_path or "")
    item.preview_icon = 0
    item.file_size = min(int(record.file_size), 2_147_483_647)
    item.virtual_index = -1


def _history_record_from_source(source, *, template=None):
    """Return immutable thumbnail metadata for one imported model source."""

    if template is not None:
        record = _record_for_asset_item(template)
        if Path(record.filepath).suffix.casefold() in {
                ".max", ".zip", ".maxzip", ".7z", ".rar", ".skp"}:
            return record
    try:
        filepath = Path(source).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    suffix = filepath.suffix.casefold()
    if suffix not in {".max", ".zip", ".maxzip", ".7z", ".rar", ".skp"}:
        return None
    try:
        stat = filepath.stat()
        size = int(stat.st_size)
        modified_ns = int(stat.st_mtime_ns)
    except OSError:
        size = 0
        modified_ns = 0
    return asset_index.AssetRecord(
        filepath=filepath,
        root=filepath.parent,
        relative_path=filepath.name,
        display_name=filepath.stem,
        asset_type=suffix.lstrip(".").upper(),
        preview_path=None,
        file_size=max(0, size),
        modified_ns=max(0, modified_ns),
    )


def record_import_history(source, context=None, *, template=None) -> bool:
    """Remember one successfully imported model for the compact N-panel.

    History is session-local, unique by source file, newest-first, and capped
    at 48 entries.  Material libraries are intentionally excluded because the
    panel is a model-import history rather than a second asset database.
    """

    global _asset_history_revision
    global _asset_history_enum_cache, _asset_history_enum_cache_key
    context = context or bpy.context
    record = _history_record_from_source(source, template=template)
    if record is None:
        return False
    try:
        entries = context.window_manager.max_asset_history_entries
    except (AttributeError, ReferenceError, RuntimeError):
        return False
    key = _asset_record_key(record)
    if not key:
        return False
    existing = next((
        index for index, item in enumerate(entries)
        if _asset_item_key(item) == key
    ), -1)
    preview_path = ""
    if template is not None:
        preview_path = str(getattr(template, "preview_path", "") or "")
    if existing >= 0:
        current = entries[existing]
        preview_path = preview_path or str(
            getattr(current, "preview_path", "") or "")
        _copy_asset_record_to_rna(
            current, record, preview_path=preview_path)
        if existing:
            entries.move(existing, 0)
    else:
        current = entries.add()
        _copy_asset_record_to_rna(
            current, record, preview_path=preview_path)
        if len(entries) > 1:
            entries.move(len(entries) - 1, 0)
    while len(entries) > _ASSET_HISTORY_LIMIT:
        removed = entries[len(entries) - 1]
        old_path = str(getattr(removed, "preview_path", "") or "")
        if old_path:
            _discard_preview_icon(old_path)
        entries.remove(len(entries) - 1)
    _asset_history_records[key] = record
    _asset_history_records.move_to_end(key)
    while len(_asset_history_records) > _ASSET_HISTORY_LIMIT:
        _asset_history_records.popitem(last=False)
    context.window_manager.max_asset_history_active_index = 0
    _asset_history_revision += 1
    _asset_history_enum_cache = []
    _asset_history_enum_cache_key = None
    if _asset_thumbnail_cache_root is not None and entries:
        _ensure_asset_item_thumbnails((entries[0],))
    _tag_asset_browser_redraw()
    return True


def _prune_virtual_thumbnail_tracking(window_manager=None) -> None:
    """Bound per-session key tracking even after browsing millions of rows."""

    keep = set(_asset_virtual_items_by_key)
    if window_manager is not None:
        try:
            keep.update(
                _asset_item_key(item)
                for item in window_manager.max_asset_entries)
            keep.update(
                _asset_item_key(item)
                for item in window_manager.max_asset_history_entries)
        except (AttributeError, ReferenceError, RuntimeError):
            pass
    if _asset_selected_item is not None:
        keep.add(_asset_item_key(_asset_selected_item))
    # Off-screen look-ahead must not keep its own tracking alive forever.
    _thumbnail_requested_keys.difference_update(_thumbnail_pending.retain(keep))
    for future, info in tuple(_thumbnail_futures.items()):
        try:
            key = str(info[1])
            if key not in keep and future.cancel():
                _thumbnail_futures.pop(future, None)
                continue
            keep.add(key)
        except (IndexError, TypeError):
            pass
    keep.discard("")
    _thumbnail_requested_keys.intersection_update(keep)
    for key in tuple(_thumbnail_retry_counts):
        if key not in keep:
            _thumbnail_retry_counts.pop(key, None)
    for key in tuple(_thumbnail_entry_indices):
        if key not in keep:
            _thumbnail_entry_indices.pop(key, None)


def _current_asset_items_for_key(key: str, context=None):
    """Return unique live RNA/virtual proxies for one asset identity."""

    items = []
    if not key:
        return items
    try:
        window_manager = (context or bpy.context).window_manager
        items.extend(
            item for item in window_manager.max_asset_entries
            if _asset_item_key(item) == key)
        items.extend(
            item for item in window_manager.max_asset_history_entries
            if _asset_item_key(item) == key)
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    virtual = _asset_virtual_items_by_key.get(key)
    if virtual is not None:
        items.append(virtual)
    if (
            _asset_selected_item is not None
            and _asset_item_key(_asset_selected_item) == key):
        items.append(_asset_selected_item)
    unique = []
    seen = set()
    for item in items:
        identity = id(item)
        if identity not in seen:
            seen.add(identity)
            unique.append(item)
    return unique


def _thumbnail_metadata_key(metadata) -> str:
    return _asset_identity_key(
        getattr(metadata, "source_path", ""),
        getattr(metadata, "material_index", -1),
    )


def _thumbnail_source_pending(source_key: str) -> bool:
    if not source_key:
        return False
    for future, info in tuple(_thumbnail_futures.items()):
        del future
        try:
            if info[1] == source_key:
                return True
        except (IndexError, TypeError):
            continue
    return source_key in _thumbnail_pending


def _remove_selected_material_preview(key: str) -> None:
    """Release selection tracking without deleting the cached MAT preview."""

    if not key:
        return
    _selected_material_preview_paths.pop(key, None)
    _selected_material_preview_keys.discard(key)


def _release_selected_material_preview() -> None:
    global _selected_material_preview_key
    key = _selected_material_preview_key
    _selected_material_preview_key = ""
    if key:
        _remove_selected_material_preview(key)
    global _asset_enum_cache, _asset_enum_cache_key
    _asset_enum_cache = []
    _asset_enum_cache_key = None


def _queue_selected_material_preview(item) -> None:
    """Request and persist a thumbnail when a material card is selected."""

    global _selected_material_preview_key
    filepath = Path(str(getattr(item, "filepath", "") or ""))
    key = _asset_item_key(item)
    if not key or filepath.suffix.casefold() not in {
            ".mat", ".zip", ".maxzip", ".7z", ".rar"}:
        return
    if getattr(item, "preview_path", ""):
        return
    record = _asset_thumbnail_records.get(key)
    if record is None or _asset_thumbnail_cache_root is None:
        return
    _selected_material_preview_key = key
    _selected_material_preview_keys.add(key)
    _selected_material_preview_paths.setdefault(key, "")
    if not _thumbnail_source_pending(key):
        _enqueue_thumbnail_job(key, (
            _thumbnail_generation,
            _record_thumbnail_metadata(record),
            str(_asset_thumbnail_cache_root),
            True,
        ), priority=True)
        _submit_embedded_preview_jobs()
        if (
                (_thumbnail_pending or _thumbnail_futures)
                and not bpy.app.timers.is_registered(_embedded_preview_poll)):
            bpy.app.timers.register(
                _embedded_preview_poll,
                first_interval=0.05,
                persistent=True,
            )


def _material_preview_output_path(
        filepath: Path, material_index: int = -1) -> Path:
    root = _asset_thumbnail_cache_root or _browser_thumbnail_cache_root()
    try:
        stat = filepath.stat()
        fingerprint = "%s:%s:%s:%s:%s" % (
            _MATERIAL_PREVIEW_CACHE_SCHEMA,
            _asset_filepath_key(filepath), stat.st_size, stat.st_mtime_ns,
            int(material_index))
    except OSError:
        fingerprint = "%s:%s" % (
            _MATERIAL_PREVIEW_CACHE_SCHEMA,
            _asset_identity_key(filepath, material_index),
        )
    digest = hashlib.sha256(fingerprint.encode("utf-8", "surrogatepass")).hexdigest()
    output = Path(root) / "material-preview" / (digest + ".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


def _material_preview_cache_directory() -> Path:
    root = _asset_thumbnail_cache_root or _browser_thumbnail_cache_root()
    directory = Path(root) / "material-preview"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _is_generated_material_preview(filepath) -> bool:
    """Return whether *filepath* belongs to MaxAsset's baked-preview cache."""

    if not filepath:
        return False
    try:
        path = Path(str(filepath)).resolve()
        directory = _material_preview_cache_directory().resolve()
        return path.suffix.casefold() == ".png" and path.parent == directory
    except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
            ValueError):
        return False


def _discard_preview_icon(filepath) -> None:
    """Drop one stale icon after a baked PNG is replaced or removed."""

    if not filepath or _preview_collection is None:
        return
    key = os.path.normcase(os.path.abspath(str(filepath)))
    _failed_preview_icons.discard(key)
    try:
        if key in _preview_collection:
            del _preview_collection[key]
    except (KeyError, ReferenceError, RuntimeError, TypeError):
        pass


def _restore_item_after_preview_delete(context, item, output: Path) -> None:
    """Detach a deleted bake and lazily restore its source/sidecar preview."""

    global _asset_enum_cache, _asset_enum_cache_key
    global _thumbnail_preview_revision
    output_text = str(output)
    old_path = str(getattr(item, "preview_path", "") or "")
    key = _asset_item_key(item)
    _discard_preview_icon(output_text)
    _safe_invalidate_browser_image(
        _browser_surface_instance, output_text)
    if _asset_filepath_key(old_path) == _asset_filepath_key(output_text):
        _safe_invalidate_browser_image(_browser_surface_instance, old_path)
        for current in _current_asset_items_for_key(key, context):
            if _asset_filepath_key(
                    getattr(current, "preview_path", "")) \
                    == _asset_filepath_key(output_text):
                current.preview_path = ""
                current.preview_icon = 0
        _selected_material_preview_paths.pop(key, None)
        _selected_material_preview_keys.discard(key)
        _thumbnail_requested_keys.discard(key)
        try:
            index = next(
                index for index, current in enumerate(
                    context.window_manager.max_asset_entries)
                if _asset_item_key(current) == key)
        except (AttributeError, ReferenceError, RuntimeError, StopIteration):
            index = -1
        if index >= 0:
            _ensure_visible_asset_thumbnails(
                context.window_manager, (index,))
    _asset_enum_cache = []
    _asset_enum_cache_key = None
    _thumbnail_preview_revision += 1
    _tag_asset_browser_redraw()


def _write_material_preview_swatch(output: Path, size: int = 128) -> bool:
    """Create a neutral generated swatch when a MAT has no usable maps."""

    image = None
    try:
        image = bpy.data.images.new(
            "MaxAsset Material Preview", width=size, height=size, alpha=True)
        pixels = [0.42, 0.42, 0.42, 1.0] * (size * size)
        image.pixels.foreach_set(pixels)
        image.filepath_raw = str(output)
        image.file_format = 'PNG'
        image.save()
        return output.is_file()
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return False
    finally:
        if image is not None:
            try:
                bpy.data.images.remove(image)
            except (ReferenceError, RuntimeError, ValueError):
                pass


def _render_material_preview(
        filepath: Path, output: Path, material_index: int = -1) -> bool:
    """Generate Blender's native Material Preview and save it for Max Asset."""

    from . import import_max, zip_support

    material_path = filepath
    image_root = filepath.parent
    if filepath.suffix.casefold() in {".zip", ".maxzip", ".7z", ".rar"}:
        try:
            prepared = zip_support.prepare_archive(
                filepath, output.parent / "material-preview-archives")
            if not prepared.material_files:
                return _write_material_preview_swatch(output)
            material_path = prepared.material_files[0].filepath
            image_root = prepared.cache_directory
        except Exception:
            return _write_material_preview_swatch(output)

    before_materials = set(bpy.data.materials)
    before_images = set(bpy.data.images)
    material = None
    preview_image = None
    try:
        materials = import_max.import_mat_library(
            str(material_path),
            image_search_root=str(image_root),
            use_image_search=True,
            rename_shader_nodes=True,
            reuse_existing_materials=False,
            material_indices=(
                (int(material_index),) if int(material_index) >= 0 else None),
        )
        material = materials[0] if materials else None
        if material is None:
            return _write_material_preview_swatch(output)

        # This is Blender's own Material Preview generator (the same preview
        # used by material selectors), not a MaxAsset-created camera/light
        # scene.  It populates Material.preview with Blender's standard sphere.
        material.preview_ensure()
        result = bpy.ops.wm.previews_ensure()
        if 'CANCELLED' in result:
            return _write_material_preview_swatch(output)
        preview = material.preview_ensure()
        width, height = (int(value) for value in preview.image_size)
        if width <= 0 or height <= 0 or not preview.image_pixels_float:
            return _write_material_preview_swatch(output)
        preview_image = bpy.data.images.new(
            "MaxAsset Blender Material Preview",
            width=width,
            height=height,
            alpha=True,
        )
        preview_image.pixels.foreach_set(preview.image_pixels_float)
        preview_image.filepath_raw = str(output)
        preview_image.file_format = 'PNG'
        preview_image.save()
        return output.is_file()
    except Exception:
        return _write_material_preview_swatch(output)
    finally:
        if preview_image is not None:
            try:
                bpy.data.images.remove(preview_image)
            except (ReferenceError, RuntimeError, ValueError):
                pass
        if material is not None and material not in before_materials:
            try:
                material.use_fake_user = False
                if material.users == 0:
                    bpy.data.materials.remove(material)
            except (ReferenceError, RuntimeError, ValueError):
                pass
        for image in tuple(bpy.data.images):
            if image not in before_images and image.users == 0:
                try:
                    bpy.data.images.remove(image)
                except (ReferenceError, RuntimeError, ValueError):
                    pass


def _schedule_selected_material_render(item, *, force: bool = False) -> None:
    """Generate a fixed native preview in a hidden Blender process."""

    filepath = Path(str(getattr(item, "filepath", "") or ""))
    material_index = int(getattr(item, "material_index", -1))
    key = _asset_item_key(item)
    if (not key or key in _selected_material_render_keys
            or (getattr(item, "preview_path", "") and not force)):
        return
    output = _material_preview_output_path(filepath, material_index)
    if force:
        try:
            output.unlink(missing_ok=True)
        except OSError:
            return
        _discard_preview_icon(str(output))
        _safe_invalidate_browser_image(
            _browser_surface_instance, str(output))
    elif output.is_file():
        item.preview_path = str(output)
        item.preview_icon = 0
        _tag_asset_browser_redraw()
        return

    _selected_material_preview_keys.add(key)
    _selected_material_render_keys.add(key)
    process, request, error = _queue_material_preview_request(
        filepath, output, key, material_index)
    if process is None:
        _selected_material_render_keys.discard(key)
        return
    _material_preview_processes[key] = process
    if force:
        try:
            bpy.context.window_manager.max_asset_preview_bake_status = (
                "Baking selected preview")
        except (AttributeError, ReferenceError, RuntimeError):
            pass

    def poll_background_preview():
        current_process = _material_preview_processes.get(key)
        if current_process is not process:
            return None
        if not output.is_file():
            if error is not None and error.is_file():
                _material_preview_processes.pop(key, None)
                _selected_material_render_keys.discard(key)
                try:
                    bpy.context.window_manager.max_asset_preview_bake_status = (
                        "Selected preview bake failed")
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
                return None
            if process.poll() is None:
                return 0.10
            _material_preview_processes.pop(key, None)
            _selected_material_render_keys.discard(key)
            if force:
                try:
                    bpy.context.window_manager.max_asset_preview_bake_status = (
                        "Selected preview bake failed")
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
            return None
        _material_preview_processes.pop(key, None)
        _selected_material_render_keys.discard(key)
        current_items = _current_asset_items_for_key(key)
        if not current_items:
            return None
        _discard_preview_icon(str(output))
        old_paths = []
        for current in current_items:
            old_paths.append(str(current.preview_path or ""))
            current.preview_path = str(output)
            current.preview_icon = 0
        _selected_material_preview_paths[key] = str(output)
        for old_path in old_paths:
            if (
                    old_path
                    and _asset_filepath_key(old_path)
                    != _asset_filepath_key(output)):
                _safe_invalidate_browser_image(
                    _browser_surface_instance, old_path)
        _safe_invalidate_browser_image(
            _browser_surface_instance, str(output))
        _tag_asset_browser_redraw()
        if force:
            try:
                bpy.context.window_manager.max_asset_preview_bake_status = (
                    "Baked selected preview")
            except (AttributeError, ReferenceError, RuntimeError):
                pass
        return None

    if not _register_owned_timer(
            poll_background_preview, first_interval=0.10):
        _material_preview_processes.pop(key, None)
        _selected_material_render_keys.discard(key)
        try:
            if request is not None:
                request.unlink(missing_ok=True)
        except OSError:
            pass


def _apply_generated_material_preview(key: str, output: Path) -> bool:
    """Attach one completed persistent preview to its current browser card."""

    global _asset_enum_cache, _asset_enum_cache_key
    global _thumbnail_preview_revision
    current_items = _current_asset_items_for_key(key)
    if not current_items:
        return False
    _discard_preview_icon(str(output))
    old_paths = []
    for current in current_items:
        old_paths.append(str(current.preview_path or ""))
        current.preview_path = str(output)
        current.preview_icon = 0
    _selected_material_preview_paths[key] = str(output)
    for old_path in old_paths:
        if (
                old_path
                and _asset_filepath_key(old_path)
                != _asset_filepath_key(output)):
            _safe_invalidate_browser_image(
                _browser_surface_instance, old_path)
    _safe_invalidate_browser_image(_browser_surface_instance, str(output))
    _asset_enum_cache = []
    _asset_enum_cache_key = None
    _thumbnail_preview_revision += 1
    return True


def _poll_bulk_material_previews():
    """Apply background Material Preview results in one lightweight timer."""

    global _bulk_material_preview_completed, _bulk_material_preview_failed
    jobs = tuple(_bulk_material_preview_jobs.items())
    if not jobs:
        return None
    changed = False
    for key, job in jobs:
        output = job["output"]
        error = job["error"]
        process = job["process"]
        if output.is_file():
            _bulk_material_preview_jobs.pop(key, None)
            _material_preview_processes.pop(key, None)
            _selected_material_render_keys.discard(key)
            _bulk_material_preview_completed += 1
            changed = _apply_generated_material_preview(key, output) or changed
            continue
        failed = bool(error is not None and error.is_file())
        if not failed and process is not None and process.poll() is not None:
            failed = True
        if failed:
            _bulk_material_preview_jobs.pop(key, None)
            _material_preview_processes.pop(key, None)
            _selected_material_render_keys.discard(key)
            _bulk_material_preview_failed += 1

    remaining = len(_bulk_material_preview_jobs)
    try:
        window_manager = bpy.context.window_manager
        finished = _bulk_material_preview_completed + _bulk_material_preview_failed
        if remaining:
            _set_browser_status(window_manager, "max_asset_preview_bake_status",
                                ("Baking previews %d/%d", (finished, _bulk_material_preview_total)))
        else:
            parts = [("Baked %d previews", (_bulk_material_preview_completed,))]
            if _bulk_material_preview_failed:
                parts.append(("%d failed", (_bulk_material_preview_failed,)))
            _set_browser_status(window_manager, "max_asset_preview_bake_status", *parts)
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    if changed or not remaining:
        _tag_asset_browser_redraw()
    return 0.15 if remaining else None


def _select_asset_index(context, index: int) -> None:
    """Select an asset and lazily request its persistent material preview."""

    global _selected_material_preview_key
    global _asset_selected_item, _asset_selected_global_index
    entries = context.window_manager.max_asset_entries
    if not 0 <= int(index) < len(entries):
        return
    old_index = int(getattr(
        context.window_manager, "max_asset_active_index", -1))
    old_key = (
        _asset_item_key(entries[old_index])
        if 0 <= old_index < len(entries) else "")
    new_key = _asset_item_key(entries[int(index)])
    if old_key and old_key != new_key:
        _remove_selected_material_preview(old_key)
    context.window_manager.max_asset_active_index = int(index)
    _sync_n_panel_page_to_asset(
        context.window_manager, int(index), context)
    _selected_material_preview_key = ""
    item = entries[int(index)]
    if _asset_database_ready():
        _asset_selected_item = _virtual_item_from_rna(item)
        _asset_selected_global_index = int(getattr(
            item, "virtual_index", -1))
    if str(getattr(item, "asset_type", "") or "").upper() == "MAT":
        _queue_selected_material_preview(item)
        _schedule_selected_material_render(item)
    global _asset_enum_cache, _asset_enum_cache_key
    _asset_enum_cache = []
    _asset_enum_cache_key = None


def _select_virtual_asset(context, virtual_index: int) -> None:
    """Select a global SQLite row without materializing preceding rows."""

    global _asset_selected_item, _asset_selected_global_index
    item = _virtual_asset_at(
        context.window_manager, context, int(virtual_index))
    if item is None:
        return
    old_key = (
        _asset_item_key(_asset_selected_item)
        if _asset_selected_item is not None else "")
    new_key = _asset_item_key(item)
    if old_key and old_key != new_key:
        _remove_selected_material_preview(old_key)
    _asset_selected_item = item
    _asset_selected_global_index = int(virtual_index)
    if item.asset_type.upper() == "MAT":
        _queue_selected_material_preview(item)
        _schedule_selected_material_render(item)


def _select_in_windows_explorer(filepath: os.PathLike[str] | str) -> None:
    """Open Explorer with *filepath* selected via the Windows Shell API.

    ``explorer.exe /select`` is parsed inconsistently when Blender passes a
    path containing spaces, ampersands, or non-ASCII characters.  Passing the
    absolute item ID list directly to the Shell avoids that command-line
    ambiguity and is the same operation used by native Windows applications.
    """

    if os.name != "nt":
        raise OSError("Windows Explorer selection is only available on Windows")

    import ctypes
    from ctypes import wintypes

    path = Path(filepath).resolve()
    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    item_id_list = ctypes.c_void_p()

    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = ()
    ole32.CoUninitialize.restype = None

    shell32.SHParseDisplayName.argtypes = (
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    shell32.SHParseDisplayName.restype = ctypes.c_long
    shell32.SHOpenFolderAndSelectItems.argtypes = (
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    ole32.CoTaskMemFree.restype = None

    # Shell parsing requires COM on the calling thread. Blender does not
    # guarantee that every UI/background entry thread has initialized it.
    com_result = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    com_owned = com_result >= 0
    rpc_changed_mode = 0x80010106
    if com_result < 0 and (com_result & 0xFFFFFFFF) != rpc_changed_mode:
        raise OSError(
            f"Windows COM initialization failed "
            f"(HRESULT 0x{com_result & 0xFFFFFFFF:08X})")
    try:
        result = shell32.SHParseDisplayName(
            str(path), None, ctypes.byref(item_id_list), 0, None)
        if result < 0 or not item_id_list.value:
            raise OSError(
                f"Windows Shell could not resolve the selected asset "
                f"(HRESULT 0x{result & 0xFFFFFFFF:08X})")
        try:
            result = shell32.SHOpenFolderAndSelectItems(
                item_id_list, 0, None, 0)
            if result < 0:
                raise OSError(
                    f"Windows Explorer could not select the asset "
                    f"(HRESULT 0x{result & 0xFFFFFFFF:08X})")
        finally:
            ole32.CoTaskMemFree(item_id_list)
    finally:
        if com_owned:
            ole32.CoUninitialize()


def _open_directory_in_file_manager(
        directory: os.PathLike[str] | str) -> None:
    """Open *directory* with Blender's platform-native file manager."""

    path = Path(directory).expanduser().resolve()
    if not path.is_dir():
        raise OSError(f"Folder does not exist: {path}")
    try:
        result = bpy.ops.wm.path_open(filepath=str(path))
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        raise OSError(f"Could not open the system file manager: {exc}") from exc
    if 'FINISHED' not in result:
        raise OSError(f"Could not open the system file manager: {path}")


def _reveal_in_file_manager(filepath: os.PathLike[str] | str) -> None:
    """Reveal a file using Explorer, Finder, or the Linux file manager."""

    path = Path(filepath).expanduser().resolve()
    if not path.exists():
        raise OSError(f"File does not exist: {path}")
    if os.name == "nt":
        _select_in_windows_explorer(path)
        return
    if sys.platform == "darwin":
        try:
            subprocess.Popen(
                ["open", "-R", str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return
        except OSError:
            # Blender's path_open remains a portable Finder fallback.
            pass
    # Linux file managers do not share one universal select-file API.
    # Opening the containing directory is reliable on X11 and Wayland.
    _open_directory_in_file_manager(path if path.is_dir() else path.parent)


def _matches_search(item, query: str, index: int = -1) -> bool:
    if not query:
        return True
    searchable = (
        _asset_search_keys[index]
        if 0 <= int(index) < len(_asset_search_keys)
        else f"{item.name} {item.relative_path} {item.asset_type}".casefold())
    return query in searchable


def _root_key(path: str) -> str:
    normalized = os.path.normcase(os.path.abspath(path))
    digest = hashlib.sha1(normalized.encode(
        "utf-8", errors="surrogatepass")).hexdigest()[:16]
    return f"ROOT_{digest}"


def _normalized_directory(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="surrogateescape")
    value = str(value or "").strip().rstrip("/\\")
    if not value:
        return ""
    try:
        return os.path.normcase(os.path.abspath(bpy.path.abspath(value)))
    except (AttributeError, OSError, TypeError, ValueError):
        return os.path.normcase(os.path.abspath(value))


def _native_all_library_directory() -> str:
    """Return the stable empty Blender library used as the All-path bridge."""

    try:
        value = bpy.utils.user_resource(
            'DATAFILES', path="MaxAsset/native_asset_library", create=False)
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        value = ""
    if not value:
        value = os.path.join(
            str(getattr(bpy.app, "tempdir", "") or os.getcwd()),
            "MaxAsset_native_asset_library",
        )
    try:
        Path(value).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return _normalized_directory(value)


def _is_managed_native_library_name(name: str) -> bool:
    name = str(name or "")
    return (
        name == NATIVE_MAX_LIBRARY_NAME
        or name.startswith(NATIVE_MAX_LIBRARY_PREFIX)
        or name == LEGACY_NATIVE_MAX_LIBRARY_NAME
        or name.startswith(LEGACY_NATIVE_MAX_LIBRARY_PREFIX)
    )


def _is_managed_native_library(library) -> bool:
    return _is_managed_native_library_name(str(
        getattr(library, "name", "") or ""))


def _asset_path_native_setting_updated(item, context):
    """Immediately mirror a changed per-path native-library setting."""

    del item
    if _native_library_syncing:
        return
    _mark_asset_scan_dirty(context or bpy.context)
    sync_native_asset_libraries(context or bpy.context)


def _asset_path_uses_native_library(item) -> bool:
    return bool(
        getattr(item, "enabled", True)
        and getattr(item, "use_native_asset_library", True)
    )


def _configured_native_path_items(context=None, *, check_exists=True):
    preferences = _preferences(context or bpy.context)
    if preferences is None:
        return []
    configured = []
    seen = set()
    for item in preferences.asset_paths:
        root = _normalized_directory(item.path)
        if (
                not _asset_path_uses_native_library(item)
                or not root or root in seen
                or (check_exists and not Path(root).is_dir())):
            continue
        seen.add(root)
        configured.append((item, root))
    return configured


def _configured_native_roots(
        context=None, *, check_exists=True) -> list[str]:
    return [
        root for _item, root in _configured_native_path_items(
            context, check_exists=check_exists)
    ]


def _native_library_names(roots: list[str]) -> list[str]:
    names = []
    used = set()
    for root in roots:
        base = f"{NATIVE_MAX_LIBRARY_PREFIX}{Path(root).name or 'Library'}"
        name = base
        suffix = 2
        while name.casefold() in used:
            name = f"{base} {suffix}"
            suffix += 1
        used.add(name.casefold())
        names.append(name)
    return names


def _native_library_record(name, path) -> tuple[str, str]:
    return str(name or "").casefold(), _normalized_directory(path)


def _library_pointer(library) -> int:
    try:
        return int(library.as_pointer())
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return id(library)


def _unique_native_library_name(
        requested: str, libraries, ignored_pointer=0,
        reserved_names=()) -> str:
    base = str(requested or NATIVE_MAX_LIBRARY_NAME).strip()
    if not base:
        base = NATIVE_MAX_LIBRARY_NAME
    occupied = {
        str(getattr(item, "name", "") or "").casefold()
        for item in libraries
        if _library_pointer(item) != ignored_pointer
    }
    occupied.update(str(name or "").casefold() for name in reserved_names)
    name = base
    suffix = 2
    while name.casefold() in occupied:
        name = f"{base} {suffix}"
        suffix += 1
    return name


def _tracked_native_library(item, libraries, root: str):
    """Find the library previously owned by one MAX path entry."""

    last_name = str(getattr(item, "native_library_last_name", "") or "")
    last_path = _normalized_directory(getattr(
        item, "native_library_last_path", ""))
    if last_name or last_path:
        exact = next((
            library for library in libraries
            if str(getattr(library, "name", "") or "") == last_name
            and _normalized_directory(getattr(library, "path", ""))
            == last_path
        ), None)
        if exact is not None:
            return exact
        if last_name:
            by_name = [
                library for library in libraries
                if str(getattr(library, "name", "") or "") == last_name
            ]
            if len(by_name) == 1:
                return by_name[0]
        if last_path:
            by_path = [
                library for library in libraries
                if _normalized_directory(getattr(library, "path", ""))
                == last_path
            ]
            if len(by_path) == 1:
                return by_path[0]

    # Adopt libraries created by older add-on versions, which used a fixed
    # managed name prefix and did not store ownership on each path entry.
    legacy = [
        library for library in libraries
        if _is_managed_native_library(library)
        and _normalized_directory(getattr(library, "path", "")) == root
    ]
    return legacy[0] if legacy else None


def _remove_native_library_for_path(item, context=None) -> int:
    """Remove only the native library tracked by a specific MAX path."""

    context = context or bpy.context
    try:
        libraries = context.preferences.filepaths.asset_libraries
    except (AttributeError, ReferenceError, RuntimeError):
        return 0
    current_path = _normalized_directory(getattr(item, "path", ""))
    last_path = _normalized_directory(getattr(
        item, "native_library_last_path", ""))
    last_name = str(getattr(item, "native_library_last_name", "") or "")
    candidates = []
    for library in list(libraries):
        name = str(getattr(library, "name", "") or "")
        path = _normalized_directory(getattr(library, "path", ""))
        tracked = bool(last_name and name == last_name and (
            not last_path or path == last_path))
        runtime_tracked = bool(
            _native_library_record(name, path) in _native_library_records
            and path in {current_path, last_path})
        legacy = bool(
            _is_managed_native_library(library)
            and path in {current_path, last_path})
        if tracked or runtime_tracked or legacy:
            candidates.append(library)

    removed = 0
    for library in candidates:
        record = _native_library_record(
            getattr(library, "name", ""), getattr(library, "path", ""))
        try:
            libraries.remove(library)
            removed += 1
            _native_library_records.discard(record)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
    try:
        item.native_library_last_name = ""
        item.native_library_last_path = ""
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    return removed


def sync_native_asset_libraries(context=None) -> tuple[int, int, int]:
    """Maintain the All-path bridge and opted-in per-path native libraries."""

    global _native_library_syncing, _native_library_records
    if _native_library_syncing:
        return 0, 0, 0
    context = context or bpy.context
    try:
        libraries = context.preferences.filepaths.asset_libraries
    except (AttributeError, ReferenceError, RuntimeError):
        return 0, 0, 0
    preferences = _preferences(context)
    path_items = tuple(getattr(preferences, "asset_paths", ()))

    _native_library_syncing = True
    try:
        configured = _configured_native_path_items(context)
        defaults = _native_library_names([root for _item, root in configured])
        added = 0
        updated = 0
        removed = 0
        retained = set()
        current_records = set()
        reserved_names = []

        # This stable bridge is always present while the add-on is enabled.
        # Selecting it opens the custom browser at All Asset Paths / All,
        # independently of how many physical MAX roots are configured.
        bridge_root = _native_all_library_directory()
        bridge = next((
            library for library in libraries
            if str(getattr(library, "name", "") or "")
            == NATIVE_MAX_LIBRARY_NAME
        ), None)
        bridge_created = bridge is None
        if bridge_created:
            try:
                bridge = libraries.new(
                    name=NATIVE_MAX_LIBRARY_NAME,
                    directory=bridge_root,
                )
            except (AttributeError, RuntimeError, TypeError, ValueError):
                bridge = None
            if bridge is not None:
                added += 1
        if bridge is not None:
            bridge_changed = False
            try:
                if str(getattr(bridge, "name", "") or "") \
                        != NATIVE_MAX_LIBRARY_NAME:
                    bridge.name = NATIVE_MAX_LIBRARY_NAME
                    bridge_changed = True
                if _normalized_directory(
                        getattr(bridge, "path", "")) != bridge_root:
                    bridge.path = bridge_root
                    bridge_changed = True
                if not bool(getattr(bridge, "enabled", True)):
                    bridge.enabled = True
                    bridge_changed = True
            except (
                    AttributeError, ReferenceError, RuntimeError,
                    TypeError, ValueError):
                pass
            if bridge_changed and not bridge_created:
                updated += 1
            retained.add(_library_pointer(bridge))
            reserved_names.append(NATIVE_MAX_LIBRARY_NAME)
            current_records.add(_native_library_record(
                NATIVE_MAX_LIBRARY_NAME, bridge_root))

        for (item, root), default_name in zip(configured, defaults):
            requested = str(getattr(
                item, "native_asset_library_name", "") or "").strip()
            if not requested:
                requested = default_name
            library = _tracked_native_library(item, list(libraries), root)
            created = library is None
            pointer = _library_pointer(library) if library is not None else 0
            name = _unique_native_library_name(
                requested, libraries, pointer, reserved_names)
            if created:
                try:
                    library = libraries.new(name=name, directory=root)
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    continue
                added += 1
            changed = False
            try:
                if str(getattr(library, "name", "") or "") != name:
                    library.name = name
                    changed = True
                if _normalized_directory(
                        getattr(library, "path", "")) != root:
                    library.path = root
                    changed = True
                if not bool(getattr(library, "enabled", True)):
                    library.enabled = True
                    changed = True
                actual_name = str(library.name or name)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                actual_name = name
            if changed and not created:
                updated += 1
            pointer = _library_pointer(library)
            retained.add(pointer)
            reserved_names.append(actual_name)
            record = _native_library_record(actual_name, root)
            current_records.add(record)
            try:
                if str(getattr(
                        item, "native_asset_library_name", "") or "") != actual_name:
                    item.native_asset_library_name = actual_name
                if str(getattr(
                        item, "native_library_last_name", "") or "") != actual_name:
                    item.native_library_last_name = actual_name
                if _normalized_directory(getattr(
                        item, "native_library_last_path", "")) != root:
                    item.native_library_last_path = root
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass

        tracked_records = set(_native_library_records)
        for item in path_items:
            name = str(getattr(
                item, "native_library_last_name", "") or "")
            path = _normalized_directory(getattr(
                item, "native_library_last_path", ""))
            if name or path:
                tracked_records.add(_native_library_record(name, path))

        for library in list(libraries):
            if _library_pointer(library) in retained:
                continue
            record = _native_library_record(
                getattr(library, "name", ""), getattr(library, "path", ""))
            if (
                    record not in tracked_records
                    and not _is_managed_native_library(library)):
                continue
            try:
                libraries.remove(library)
                removed += 1
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass

        configured_pointers = {
            _library_pointer(item) for item, _root in configured}
        for item in path_items:
            if _library_pointer(item) in configured_pointers:
                continue
            try:
                if getattr(item, "native_library_last_name", ""):
                    item.native_library_last_name = ""
                if getattr(item, "native_library_last_path", ""):
                    item.native_library_last_path = ""
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
        _native_library_records = current_records
        return added, updated, removed
    finally:
        _native_library_syncing = False


def remove_native_asset_libraries(context=None) -> int:
    global _native_library_records
    context = context or bpy.context
    try:
        libraries = context.preferences.filepaths.asset_libraries
    except (AttributeError, ReferenceError, RuntimeError):
        return 0
    tracked_records = set(_native_library_records)
    preferences = _preferences(context)
    if preferences is not None:
        for item in preferences.asset_paths:
            name = str(getattr(
                item, "native_library_last_name", "") or "")
            path = _normalized_directory(getattr(
                item, "native_library_last_path", ""))
            if name or path:
                tracked_records.add(_native_library_record(name, path))
    removed = 0
    for library in list(libraries):
        record = _native_library_record(
            getattr(library, "name", ""), getattr(library, "path", ""))
        if (
                record not in tracked_records
                and not _is_managed_native_library(library)):
            continue
        try:
            libraries.remove(library)
            removed += 1
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
    _native_library_records.clear()
    return removed


def _max_root_from_native_asset_browser(space, context=None) -> str:
    if (
            space is None or getattr(space, "type", "") != 'FILE_BROWSER'
            or getattr(space, "browse_mode", "") != 'ASSETS'):
        return ""
    params = getattr(space, "params", None)
    if params is None:
        return ""
    reference = str(getattr(params, "asset_library_reference", "") or "")
    if reference in {
            'ALL', 'LOCAL', 'ESSENTIALS', 'ONLINE_ESSENTIALS'}:
        return ""
    context = context or bpy.context
    try:
        library = next((
            item for item in context.preferences.filepaths.asset_libraries
            if item.name == reference
        ), None)
    except (AttributeError, ReferenceError, RuntimeError):
        library = None
    if library is None:
        return ""
    if str(getattr(library, "name", "") or "") \
            == NATIVE_MAX_LIBRARY_NAME:
        return NATIVE_MAX_LIBRARY_ALL_ROOT
    library_root = _normalized_directory(library.path)
    configured = set(_configured_native_roots(
        context, check_exists=False))
    if library_root not in configured:
        return ""
    directory = _normalized_directory(getattr(params, "directory", ""))
    if not directory:
        return library_root
    matches = []
    for root in configured:
        try:
            if os.path.commonpath((root, directory)) == root:
                matches.append(root)
        except ValueError:
            continue
    return max(matches, key=len) if matches else library_root


def _asset_root_filter_items(window_manager, context):
    del window_manager
    global _asset_root_enum_cache
    items = [('ALL', "All Asset Paths", "Show assets from every path", 0)]
    preferences = _preferences(context or bpy.context)
    if preferences is not None:
        seen = set()
        for item in preferences.asset_paths:
            if not item.enabled or not item.path:
                continue
            normalized = os.path.normcase(os.path.abspath(item.path))
            if normalized in seen:
                continue
            seen.add(normalized)
            label = (
                str(getattr(item, "native_asset_library_name", "") or "")
                .strip()
                or Path(item.path).name
                or item.path
            )
            items.append((
                _root_key(item.path),
                label,
                os.path.abspath(item.path),
                len(items),
            ))
    _asset_root_enum_cache = items
    return _asset_root_enum_cache


def _selected_root_settings(window_manager, context):
    selected = str(getattr(
        window_manager, "max_asset_root_filter", 'ALL'))
    if selected == 'ALL':
        return "", True
    preferences = _preferences(context or bpy.context)
    if preferences is None:
        return "", True
    for item in preferences.asset_paths:
        if item.enabled and item.path and _root_key(item.path) == selected:
            return (
                os.path.normcase(os.path.abspath(item.path)),
                bool(item.recursive),
            )
    return "", True


def _selected_root_path(window_manager, context) -> str:
    """Return the selected configured root (kept for UI/tests)."""

    return _selected_root_settings(window_manager, context)[0]


def _asset_belongs_to_root(item, root_path: str, recursive: bool) -> bool:
    """Test physical root membership independently of scan de-duplication.

    One file may be covered by overlapping configured roots.  ``record.root``
    stores only the first scanner owner, so filtering by that field made a
    nested root appear empty when its parent had already discovered the file.
    """

    if not root_path:
        return True
    filepath = os.path.normcase(os.path.abspath(item.filepath))
    parent = os.path.normcase(os.path.dirname(filepath))
    if not recursive:
        return parent == root_path
    try:
        return os.path.commonpath((root_path, filepath)) == root_path
    except ValueError:
        # Different Windows drives have no common path.
        return False


def _category_key(root_path: str, category_path: str) -> str:
    payload = f"{root_path}\0{category_path.casefold()}"
    digest = hashlib.sha1(payload.encode(
        "utf-8", errors="surrogatepass")).hexdigest()[:20]
    return f"CATEGORY_{digest}"


def _library_category_key(root_path: str) -> str:
    digest = hashlib.sha1(root_path.encode(
        "utf-8", errors="surrogatepass")).hexdigest()[:20]
    return f"LIBRARY_{digest}"


def _item_relative_to_root(item, root_path: str) -> str | None:
    """Return an entry path relative to the currently classified library."""

    if not root_path:
        return None
    try:
        relative = os.path.relpath(
            os.path.abspath(item.filepath), root_path)
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return None
    return relative.replace("\\", "/")


def _asset_database_ready() -> bool:
    return bool(_asset_database_path and _asset_database_summary is not None)


def _clear_asset_database_state() -> None:
    global _asset_database_path, _asset_database_summary
    global _asset_database_revision, _asset_sidebar_page_key
    global _asset_sidebar_total
    global _asset_virtual_query_key, _asset_virtual_total
    global _asset_virtual_offset, _asset_virtual_items
    global _asset_virtual_items_by_key
    global _asset_selected_item, _asset_selected_global_index
    _asset_database_path = ""
    _asset_database_summary = None
    _asset_database_revision += 1
    _asset_sidebar_page_key = None
    _asset_sidebar_total = 0
    _asset_virtual_query_key = None
    _asset_virtual_total = 0
    _asset_virtual_offset = 0
    _asset_virtual_items = ()
    _asset_virtual_items_by_key = {}
    _cancel_virtual_page_preloads(clear_cache=True)
    _asset_selected_item = None
    _asset_selected_global_index = -1


def _database_filter_values(window_manager, context=None):
    """Translate the bounded browser category identifier into a SQLite query."""

    root_path, _recursive = _selected_root_settings(
        window_manager, context)
    identifier = str(getattr(
        window_manager, "max_asset_category_filter", 'ALL'))
    if identifier != 'ALL' and identifier not in _asset_category_lookup:
        _asset_category_filter_items(window_manager, context)
    selected = _asset_category_lookup.get(identifier)
    category = ""
    if selected is not None:
        category_root, category_value = selected
        if category_root:
            root_path = category_root
        category = str(category_value or "")
    return (
        str(getattr(window_manager, "max_asset_search", "") or "").strip(),
        root_path,
        category,
    )


def _database_query_key(window_manager, context=None):
    return (
        _asset_database_path,
        _asset_database_revision,
        *_database_filter_values(window_manager, context),
    )


def _prepare_virtual_item(record, virtual_index: int):
    item = _VirtualAssetItem(record, virtual_index)
    # The database stores the source sidecar path. The UI must expose only
    # the fixed 128 px cache output so a large preview never reaches Blender.
    item.preview_path = ""
    if (
            not item.preview_path
            and record.filepath.suffix.casefold() == ".mat"):
        generated = _material_preview_output_path(
            record.filepath, item.material_index)
        if generated.is_file():
            item.preview_path = str(generated)
    _remember_asset_record(record)
    return item


def _rebuild_virtual_item_lookup() -> None:
    """Expose every retained virtual page to thumbnail completion callbacks."""

    global _asset_virtual_items_by_key
    lookup = {}
    for (query_key, _offset), items in _asset_virtual_page_cache.items():
        if query_key != _asset_virtual_query_key:
            continue
        lookup.update((_asset_item_key(item), item) for item in items)
    _asset_virtual_items_by_key = lookup


def _cache_virtual_asset_page(query_key, offset: int, records):
    """Store one immutable SQLite page in the bounded display cache."""

    cache_key = (query_key, int(offset))
    items = tuple(
        _prepare_virtual_item(record, int(offset) + index)
        for index, record in enumerate(records)
    )
    _asset_virtual_page_cache[cache_key] = items
    _asset_virtual_page_cache.move_to_end(cache_key)
    while len(_asset_virtual_page_cache) > _ASSET_VIRTUAL_CACHE_PAGES:
        _asset_virtual_page_cache.popitem(last=False)
    _rebuild_virtual_item_lookup()
    return items


def _cancel_virtual_page_preloads(*, clear_cache=False) -> None:
    """Cancel stale look-ahead reads without waiting for their threads."""

    global _asset_virtual_page_cache
    for future in tuple(_asset_virtual_page_futures):
        if future.cancel():
            _asset_virtual_page_futures.pop(future, None)
    if clear_cache:
        _asset_virtual_page_cache.clear()
        _rebuild_virtual_item_lookup()


def _virtual_page_query_worker(
        database_path: str, search: str, root_path: str,
        category: str, offset: int):
    records, _total = asset_index.query_asset_page(
        database_path,
        search=search,
        root_path=root_path,
        category_path=category,
        limit=_ASSET_VIRTUAL_PAGE_SIZE,
        offset=offset,
        count_total=False,
    )
    return records


def _virtual_page_preload_poll():
    """Publish completed look-ahead pages on Blender's main thread."""

    completed = [
        future for future in tuple(_asset_virtual_page_futures)
        if future.done()
    ]
    changed = False
    for future in completed:
        query_key, offset, edge = _asset_virtual_page_futures.pop(future)
        try:
            records = future.result()
        except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
                ValueError):
            continue
        if query_key != _asset_virtual_query_key:
            continue
        items = _cache_virtual_asset_page(query_key, offset, records)
        if items:
            # Preload only the boundary nearest the visible viewport.  The
            # fixed-size cache and worker limits keep 5 TB libraries bounded.
            if edge == 'END':
                candidates = items[:_ASSET_VIRTUAL_PRELOAD_THUMBNAILS]
            else:
                candidates = items[-_ASSET_VIRTUAL_PRELOAD_THUMBNAILS:]
            _ensure_asset_item_thumbnails(candidates, priority=False)
        changed = True
    if changed:
        _tag_asset_browser_redraw()
    if _asset_virtual_page_futures:
        return 0.05
    return None


def _schedule_virtual_page_preload(
        window_manager, context, offsets) -> None:
    """Read adjacent SQLite pages before the viewport reaches them."""

    global _asset_virtual_page_executor
    if (
            not _asset_database_ready()
            or _asset_virtual_total <= 0
            or _asset_scan_is_active()):
        return
    query_key = _database_query_key(window_manager, context)
    if query_key != _asset_virtual_query_key:
        return
    search, root_path, category = _database_filter_values(
        window_manager, context)
    pending_keys = {
        (info[0], info[1]) for info in _asset_virtual_page_futures.values()
    }
    requests = []
    for raw_offset, edge in offsets:
        offset = (max(0, int(raw_offset)) // _ASSET_VIRTUAL_PAGE_SIZE) \
            * _ASSET_VIRTUAL_PAGE_SIZE
        cache_key = (query_key, offset)
        if (
                offset >= _asset_virtual_total
                or cache_key in _asset_virtual_page_cache
                or cache_key in pending_keys):
            continue
        requests.append((offset, edge))
    if not requests:
        return
    if _asset_virtual_page_executor is None:
        _asset_virtual_page_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="MaxAssetPagePreload",
        )
    for offset, edge in requests[:2]:
        future = _asset_virtual_page_executor.submit(
            _virtual_page_query_worker,
            _asset_database_path,
            search,
            root_path,
            category,
            offset,
        )
        _asset_virtual_page_futures[future] = (query_key, offset, edge)
    if not bpy.app.timers.is_registered(_virtual_page_preload_poll):
        bpy.app.timers.register(
            _virtual_page_preload_poll,
            first_interval=0.05,
            persistent=True,
        )


def _stop_virtual_page_preload() -> None:
    """Release the bounded SQLite look-ahead worker and cached proxies."""

    global _asset_virtual_page_executor
    if bpy.app.timers.is_registered(_virtual_page_preload_poll):
        bpy.app.timers.unregister(_virtual_page_preload_poll)
    _cancel_virtual_page_preloads(clear_cache=True)
    if _asset_virtual_page_executor is not None:
        try:
            _asset_virtual_page_executor.shutdown(
                wait=False, cancel_futures=True)
        except (RuntimeError, TypeError):
            pass
        _asset_virtual_page_executor = None
    _asset_virtual_page_futures.clear()


def _load_virtual_asset_window(
        window_manager, context, first: int, stop: int):
    """Return cached SQLite pages covering the custom browser viewport.

    Up to eight 256-row pages remain alive, so crossing a page boundary or
    scrolling back does not recreate proxies or briefly lose thumbnail paths.
    """

    global _asset_virtual_query_key, _asset_virtual_total
    global _asset_virtual_offset, _asset_virtual_items
    if not _asset_database_ready():
        _asset_virtual_query_key = None
        _asset_virtual_total = len(window_manager.max_asset_entries)
        _asset_virtual_offset = 0
        _asset_virtual_items = tuple(window_manager.max_asset_entries)
        return _asset_virtual_items, _asset_virtual_total, 0

    query_key = _database_query_key(window_manager, context)
    first = max(0, int(first))
    stop = max(first + 1, int(stop))
    same_query = query_key == _asset_virtual_query_key
    cached_stop = _asset_virtual_offset + len(_asset_virtual_items)
    if (
            same_query
            and _asset_virtual_offset <= first
            and stop <= cached_stop):
        return (
            _asset_virtual_items,
            _asset_virtual_total,
            _asset_virtual_offset,
        )
    if not same_query:
        _cancel_virtual_page_preloads(clear_cache=True)
        _asset_virtual_query_key = query_key
        _asset_virtual_total = 0

    first_offset = (
        first // _ASSET_VIRTUAL_PAGE_SIZE) * _ASSET_VIRTUAL_PAGE_SIZE
    final_index = max(first, stop - 1)
    final_offset = (
        final_index // _ASSET_VIRTUAL_PAGE_SIZE) * _ASSET_VIRTUAL_PAGE_SIZE
    search, root_path, category = _database_filter_values(
        window_manager, context)
    total_known = same_query
    pages = []
    offset = first_offset
    while offset <= final_offset:
        cache_key = (query_key, offset)
        items = _asset_virtual_page_cache.get(cache_key)
        if items is None:
            try:
                records, total = asset_index.query_asset_page(
                    _asset_database_path,
                    search=search,
                    root_path=root_path,
                    category_path=category,
                    limit=_ASSET_VIRTUAL_PAGE_SIZE,
                    offset=offset,
                    count_total=not total_known,
                )
            except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
                    ValueError):
                records, total = (), (0 if not total_known else -1)
            if total >= 0:
                _asset_virtual_total = int(total)
                total_known = True
            items = _cache_virtual_asset_page(query_key, offset, records)
        else:
            _asset_virtual_page_cache.move_to_end(cache_key)
        pages.extend(items)
        offset += _ASSET_VIRTUAL_PAGE_SIZE
    _asset_virtual_offset = first_offset
    _asset_virtual_items = tuple(pages)
    _rebuild_virtual_item_lookup()
    _prune_virtual_thumbnail_tracking(window_manager)
    return _asset_virtual_items, _asset_virtual_total, first_offset


def _virtual_asset_at(
        window_manager, context, virtual_index: int):
    items, total, offset = _load_virtual_asset_window(
        window_manager, context, virtual_index, virtual_index + 1)
    local = int(virtual_index) - offset
    if 0 <= local < len(items) and 0 <= int(virtual_index) < total:
        return items[local]
    return None


def _populate_sidebar_asset_page(window_manager, context=None) -> int:
    """Materialize one 48-row page for Blender's template_icon_view."""

    global _asset_sidebar_page_key, _asset_sidebar_total, _asset_search_keys
    global _asset_enum_cache, _asset_enum_cache_key
    global _asset_selected_item, _asset_selected_global_index
    if not _asset_database_ready():
        return len(window_manager.max_asset_entries)
    context = context or bpy.context
    query_key = _database_query_key(window_manager, context)
    page = max(0, int(getattr(
        window_manager, "max_asset_browser_page", 0)))
    cache_key = (query_key, page, _N_PANEL_ASSET_PAGE_SIZE)
    if cache_key == _asset_sidebar_page_key:
        return _asset_sidebar_total
    search, root_path, category = _database_filter_values(
        window_manager, context)
    offset = page * _N_PANEL_ASSET_PAGE_SIZE
    same_query = bool(
        _asset_sidebar_page_key is not None
        and _asset_sidebar_page_key[0] == query_key)
    try:
        records, total = asset_index.query_asset_page(
            _asset_database_path,
            search=search,
            root_path=root_path,
            category_path=category,
            limit=_N_PANEL_ASSET_PAGE_SIZE,
            offset=offset,
            count_total=not same_query,
        )
        if total < 0:
            total = _asset_sidebar_total
        page_count = max(
            1, (total + _N_PANEL_ASSET_PAGE_SIZE - 1)
            // _N_PANEL_ASSET_PAGE_SIZE)
        if page >= page_count:
            page = page_count - 1
            window_manager.max_asset_browser_page = page
            offset = page * _N_PANEL_ASSET_PAGE_SIZE
            records, total = asset_index.query_asset_page(
                _asset_database_path,
                search=search,
                root_path=root_path,
                category_path=category,
                limit=_N_PANEL_ASSET_PAGE_SIZE,
                offset=offset,
                count_total=False,
            )
            if total < 0:
                total = _asset_sidebar_total
    except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
            ValueError):
        records, total = (), 0

    previous_key = _asset_item_key(_asset_selected_item) \
        if _asset_selected_item is not None else ""
    entries = window_manager.max_asset_entries
    entries.clear()
    _asset_search_keys = []
    selected_local = -1
    needs_material_server = False
    for local_index, record in enumerate(records):
        item = entries.add()
        item.name = record.display_name
        item.filepath = str(record.filepath)
        item.root_path = str(record.root)
        item.relative_path = record.relative_path
        item.asset_type = record.asset_type
        item.material_index = int(record.material_index)
        item.material_guid = str(record.material_guid or "")
        item.material_class = str(record.material_class or "")
        item.file_size = min(int(record.file_size), 2_147_483_647)
        item.virtual_index = offset + local_index
        if record.filepath.suffix.casefold() == ".mat":
            generated = _material_preview_output_path(
                record.filepath, item.material_index)
            if generated.is_file():
                item.preview_path = str(generated)
            else:
                needs_material_server = True
        _asset_search_keys.append(
            f"{item.name} {item.relative_path} {item.asset_type}".casefold())
        _remember_asset_record(record)
        if previous_key and _asset_item_key(item) == previous_key:
            selected_local = local_index
    window_manager.max_asset_active_index = (
        selected_local if selected_local >= 0 else 0)
    if entries:
        active_local = int(window_manager.max_asset_active_index)
        _asset_selected_item = _virtual_item_from_rna(entries[active_local])
        _asset_selected_global_index = int(
            entries[active_local].virtual_index)
    else:
        _asset_selected_item = None
        _asset_selected_global_index = -1
    _prune_virtual_thumbnail_tracking(window_manager)
    _asset_sidebar_page_key = (
        query_key, page, _N_PANEL_ASSET_PAGE_SIZE)
    _asset_sidebar_total = int(total)
    _asset_enum_cache = []
    _asset_enum_cache_key = None
    _invalidate_visible_asset_cache()
    if needs_material_server:
        _ensure_material_preview_server()
    return int(total)


def _asset_category_filter_items(window_manager, context):
    """Return one bounded flat Catalog page for Blender popup menus."""

    global _asset_category_enum_cache, _asset_category_enum_cache_key
    global _asset_category_flat_total, _asset_category_all_count
    context = context or bpy.context
    preferences = _preferences(context)
    enabled = bool(getattr(
        preferences, "categorize_asset_subfolders", True))
    all_item = ('ALL', "All", "Show assets from every category", 0)
    if _asset_category_reset_in_progress and _asset_category_enum_cache:
        return _asset_category_enum_cache
    if not enabled or not _asset_database_ready():
        _asset_category_enum_cache = [all_item]
        _asset_category_enum_cache_key = (
            _asset_entry_revision, enabled, False)
        _asset_category_flat_total = 0
        _asset_category_all_count = (
            int(_asset_database_summary.asset_count)
            if _asset_database_ready() else
            len(window_manager.max_asset_entries))
        return _asset_category_enum_cache

    selected_root, _selected_recursive = _selected_root_settings(
        window_manager, context)
    page = max(0, int(getattr(
        window_manager, "max_asset_category_page", 0)))
    cache_key = (
        _asset_database_revision,
        str(getattr(window_manager, "max_asset_root_filter", 'ALL')),
        selected_root,
        page,
        True,
    )
    if cache_key == _asset_category_enum_cache_key:
        return _asset_category_enum_cache

    labels = {
        os.path.normcase(os.path.abspath(item.path)): (
            str(getattr(
                item, "native_asset_library_name", "") or "").strip()
            or Path(item.path).name or item.path)
        for item in getattr(preferences, "asset_paths", ())
        if item.enabled and item.path
    }
    try:
        records, total = asset_index.query_asset_category_page(
            _asset_database_path,
            root_path=selected_root,
            limit=_ASSET_CATEGORY_PAGE_SIZE,
            offset=page * _ASSET_CATEGORY_PAGE_SIZE,
        )
    except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
            ValueError):
        records, total = (), 0
    _asset_category_flat_total = max(0, int(total))
    _asset_category_all_count = int(_asset_database_summary.asset_count)
    items = [all_item]
    for record in records:
        root = os.path.normcase(os.path.abspath(str(record.root)))
        category = str(record.category_path or "")
        identifier = _category_key(root, category)
        _remember_asset_category(identifier, root, category, window_manager)
        category_label = category.replace("/", "  /  ")
        label = (
            category_label if selected_root else
            f"{labels.get(root, Path(root).name or root)}  /  {category_label}")
        items.append((
            identifier,
            label,
            f"Show assets in {category} and its subfolders",
            len(items),
        ))
    _asset_category_enum_cache = items
    _asset_category_enum_cache_key = cache_key
    return _asset_category_enum_cache


def _configured_asset_categories(context):
    preferences = _preferences(context or bpy.context)
    configured = []
    seen = set()
    for item in getattr(preferences, "asset_paths", ()):
        if not item.enabled or not item.path:
            continue
        root = os.path.normcase(os.path.abspath(item.path))
        if root in seen:
            continue
        seen.add(root)
        label = (
            str(getattr(
                item, "native_asset_library_name", "") or "").strip()
            or Path(item.path).name or item.path)
        configured.append((root, label, bool(item.recursive)))
    return tuple(configured)


def _asset_summary_uses_compact_catalog(summary) -> bool:
    if summary is None:
        return False
    return bool(
        int(getattr(summary, "category_count", 0))
        >= _ASSET_COMPACT_CATEGORY_THRESHOLD
        or int(getattr(summary, "directory_count", 0))
        >= _ASSET_COMPACT_DIRECTORY_THRESHOLD
        or int(getattr(summary, "asset_count", 0))
        >= _ASSET_COMPACT_ASSET_THRESHOLD)


def _asset_catalog_compact_mode() -> bool:
    return _asset_summary_uses_compact_catalog(
        _asset_database_summary if _asset_database_ready() else None)


def _remember_asset_category(
        identifier: str,
        root: str,
        category,
        window_manager=None,
) -> None:
    """Keep category identifiers resolvable without retaining every folder."""

    _asset_category_lookup[identifier] = (root, category)
    if len(_asset_category_lookup) <= _ASSET_CATEGORY_LOOKUP_LIMIT:
        return
    selected = str(getattr(
        window_manager, "max_asset_category_filter", 'ALL')) \
        if window_manager is not None else 'ALL'
    retained = {}
    if selected in _asset_category_lookup:
        retained[selected] = _asset_category_lookup[selected]
    for key in tuple(_asset_category_lookup)[-_ASSET_CATEGORY_LOOKUP_LIMIT + 1:]:
        retained[key] = _asset_category_lookup[key]
    _asset_category_lookup.clear()
    _asset_category_lookup.update(retained)


def _category_ancestor_identifiers(
        root: str,
        category: str,
        *,
        include_library: bool,
) -> tuple[str, ...]:
    identifiers = []
    if include_library:
        identifiers.append(_library_category_key(root))
    parts = tuple(part for part in category.split("/") if part)
    for index in range(1, len(parts)):
        identifiers.append(_category_key(root, "/".join(parts[:index])))
    return tuple(identifiers)


def _invalidate_asset_category_rows() -> None:
    global _asset_category_expansion_revision
    _asset_category_expansion_revision += 1
    _asset_category_tree_rows_cache.clear()


def _asset_category_tree_rows(window_manager, context, limit=64):
    """Return only the visible prefix of the expanded Catalog tree.

    Child rows are requested directly from SQLite and the flattened result is
    cached by expansion state.  No redraw materialises the complete folder
    hierarchy, even for libraries containing tens of thousands of folders.
    """

    global _asset_category_tree_nodes, _asset_category_node_lookup
    global _asset_category_all_count
    global _asset_category_expansion_revision
    context = context or bpy.context
    preferences = _preferences(context)
    enabled = bool(getattr(
        preferences, "categorize_asset_subfolders", True))
    row_limit = max(1, min(512, int(limit)))
    all_count = (
        int(_asset_database_summary.asset_count)
        if _asset_database_ready() else
        len(window_manager.max_asset_entries))
    all_row = ('ALL', "All", 0, False, all_count, (), False)
    if not enabled or not _asset_database_ready():
        _asset_category_tree_nodes = ()
        _asset_category_node_lookup = {}
        _asset_category_all_count = all_count
        return (all_row,)

    selected_root, _selected_recursive = _selected_root_settings(
        window_manager, context)
    compact = _asset_catalog_compact_mode()
    base_key = (
        _asset_database_revision,
        str(getattr(window_manager, "max_asset_root_filter", 'ALL')),
        selected_root,
        bool(enabled),
        bool(compact),
        row_limit,
    )
    cache_key = base_key + (_asset_category_expansion_revision,)
    cached = _asset_category_tree_rows_cache.get(cache_key)
    if cached is not None:
        rows, lookup, node_lookup = cached
        _asset_category_tree_rows_cache.move_to_end(cache_key)
        for identifier, value in lookup.items():
            _remember_asset_category(
                identifier, value[0], value[1], window_manager)
        _asset_category_tree_nodes = rows[1:]
        _asset_category_node_lookup = dict(node_lookup)
        _asset_category_all_count = int(rows[0][4])
        return rows

    configured = _configured_asset_categories(context)
    labels = {root: label for root, label, _recursive in configured}
    try:
        root_records = asset_index.query_asset_category_roots(
            _asset_database_path, root_path=selected_root)
    except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
            ValueError):
        root_records = ()
    root_records_by_key = {
        os.path.normcase(os.path.abspath(str(record.root))): record
        for record in root_records
    }
    if selected_root:
        selected_record = root_records_by_key.get(selected_root)
        all_count = (
            int(selected_record.asset_count) if selected_record is not None
            else 0)
    rows = [('ALL', "All", 0, False, all_count, (), False)]
    lookup = {}
    node_lookup = {}
    default_open_depth = -1 if compact else (0 if selected_root else 1)
    expanded_count_before = len(_asset_category_expanded)

    def append_node(node, root, category):
        rows.append(node)
        lookup[node[0]] = (root, category)
        node_lookup[node[0]] = node
        _remember_asset_category(
            node[0], root, category, window_manager)

    def append_children(root, parent, depth, ancestors):
        remaining = row_limit - len(rows)
        if remaining <= 0:
            return
        try:
            records, _total = asset_index.query_asset_category_children(
                _asset_database_path,
                root_path=root,
                parent_path=parent,
                limit=remaining,
                count_total=False,
            )
        except (OSError, RuntimeError, sqlite3.DatabaseError, TypeError,
                ValueError):
            records = ()
        for record in records:
            if len(rows) >= row_limit:
                break
            category = str(record.category_path or "")
            identifier = _category_key(root, category)
            has_children = int(record.child_count) > 0
            node = (
                identifier,
                category.rsplit("/", 1)[-1],
                depth,
                has_children,
                int(record.asset_count),
                tuple(ancestors),
                False,
            )
            append_node(node, root, category)
            if identifier not in _asset_category_seen_nodes:
                _asset_category_seen_nodes.add(identifier)
                if has_children and depth <= default_open_depth:
                    _asset_category_expanded.add(identifier)
            if has_children and identifier in _asset_category_expanded:
                append_children(
                    root, category, depth + 1,
                    tuple(ancestors) + (identifier,))

    if selected_root:
        append_children(selected_root, "", 0, ())
    else:
        ordered_roots = [
            root for root, _label, _recursive in configured
            if root in root_records_by_key]
        for root in root_records_by_key:
            if root not in ordered_roots:
                ordered_roots.append(root)
        ordered_roots.sort(key=lambda root: (
            labels.get(root, Path(root).name or root).casefold(),
            root.casefold()))
        for root in ordered_roots:
            if len(rows) >= row_limit:
                break
            record = root_records_by_key[root]
            identifier = _library_category_key(root)
            has_children = int(record.child_count) > 0
            node = (
                identifier,
                labels.get(root, Path(root).name or root),
                0,
                has_children,
                int(record.asset_count),
                (),
                True,
            )
            append_node(node, root, None)
            if identifier not in _asset_category_seen_nodes:
                _asset_category_seen_nodes.add(identifier)
                if has_children and 0 <= default_open_depth:
                    _asset_category_expanded.add(identifier)
            if has_children and identifier in _asset_category_expanded:
                append_children(root, "", 1, (identifier,))

    rows = tuple(rows)
    if len(_asset_category_expanded) != expanded_count_before:
        _asset_category_expansion_revision += 1
    final_key = base_key + (_asset_category_expansion_revision,)
    _asset_category_tree_rows_cache[final_key] = (
        rows, dict(lookup), dict(node_lookup))
    _asset_category_tree_rows_cache.move_to_end(final_key)
    while len(_asset_category_tree_rows_cache) > (
            _ASSET_CATEGORY_TREE_CACHE_WINDOWS):
        _asset_category_tree_rows_cache.popitem(last=False)
    _asset_category_tree_nodes = rows[1:]
    _asset_category_node_lookup = node_lookup
    _asset_category_all_count = all_count
    return rows


def _toggle_asset_category(identifier: str) -> bool:
    node = _asset_category_node_lookup.get(identifier)
    if node is None:
        return False
    if identifier in _asset_category_expanded:
        _asset_category_expanded.discard(identifier)
    else:
        _asset_category_expanded.add(identifier)
    _invalidate_asset_category_rows()
    return True


def _expand_asset_category_ancestors(identifier: str) -> None:
    selected = _asset_category_lookup.get(identifier)
    if selected is None:
        return
    root, category = selected
    if category is None:
        return
    selected_root, _recursive = _selected_root_settings(
        bpy.context.window_manager, bpy.context)
    _asset_category_expanded.update(_category_ancestor_identifiers(
        root, str(category), include_library=not bool(selected_root)))
    _invalidate_asset_category_rows()


def _asset_matches_category(item, window_manager, context) -> bool:
    identifier = str(getattr(
        window_manager, "max_asset_category_filter", 'ALL'))
    if identifier == 'ALL':
        return True
    if identifier not in _asset_category_lookup:
        _asset_category_filter_items(window_manager, context)
    selected = _asset_category_lookup.get(identifier)
    if selected is None:
        return False
    root, category = selected
    if not _asset_belongs_to_root(item, root, True):
        return False
    if category is None:
        return True
    relative = _item_relative_to_root(item, root)
    if relative is None:
        return False
    item_category = asset_index.asset_category_path(relative)
    return (
        item_category == category
        or item_category.startswith(category + "/")
    )


def _visible_asset_indices(window_manager, context=None):
    global _visible_asset_cache_key, _visible_asset_cache
    global _visible_asset_cache_set
    query = window_manager.max_asset_search.strip().casefold()
    root_path, recursive = _selected_root_settings(window_manager, context)
    category = str(getattr(
        window_manager, "max_asset_category_filter", 'ALL'))
    _asset_category_filter_items(window_manager, context)
    if _asset_database_ready():
        _populate_sidebar_asset_page(window_manager, context)
        cache_key = (
            _asset_database_revision, query, root_path,
            bool(recursive), category,
            int(getattr(window_manager, "max_asset_browser_page", 0)),
        )
        if cache_key != _visible_asset_cache_key:
            _visible_asset_cache = tuple(range(
                len(window_manager.max_asset_entries)))
            _visible_asset_cache_key = cache_key
            _visible_asset_cache_set = frozenset(_visible_asset_cache)
        return _visible_asset_cache
    cache_key = (
        _asset_entry_revision, query, root_path, bool(recursive), category)
    if cache_key == _visible_asset_cache_key:
        return _visible_asset_cache
    _visible_asset_cache = tuple(
        index
        for index, item in enumerate(window_manager.max_asset_entries)
        if _matches_search(item, query, index)
        and _asset_belongs_to_root(item, root_path, recursive)
        and _asset_matches_category(item, window_manager, context)
    )
    _visible_asset_cache_key = cache_key
    _visible_asset_cache_set = frozenset(_visible_asset_cache)
    return _visible_asset_cache


def _invalidate_visible_asset_cache(*, entries_changed=False) -> None:
    global _asset_entry_revision
    global _visible_asset_cache_key, _visible_asset_cache
    global _visible_asset_cache_set
    global _asset_enum_cache_key
    global _asset_category_enum_cache_key
    if entries_changed:
        _asset_entry_revision += 1
        _asset_category_enum_cache_key = None
        _asset_category_tree_rows_cache.clear()
    _visible_asset_cache_key = None
    _visible_asset_cache = ()
    _visible_asset_cache_set = frozenset()
    _asset_enum_cache_key = None


def _reset_asset_scan_caches() -> None:
    """Discard every derived browser index before a manual filesystem scan."""

    global _asset_root_enum_cache
    global _asset_category_enum_cache, _asset_category_enum_cache_key
    global _asset_category_lookup, _asset_category_tree_nodes
    global _asset_category_node_lookup
    global _asset_category_all_count, _asset_category_flat_total
    global _asset_enum_cache, _asset_enum_cache_key
    global _asset_search_keys
    global _asset_sidebar_page_key, _asset_sidebar_total
    global _asset_virtual_query_key, _asset_virtual_total
    global _asset_virtual_offset, _asset_virtual_items
    global _asset_virtual_items_by_key
    _asset_root_enum_cache = []
    _asset_category_enum_cache = []
    _asset_category_enum_cache_key = None
    _asset_category_lookup = {}
    _asset_category_tree_nodes = ()
    _asset_category_node_lookup = {}
    _asset_category_tree_rows_cache.clear()
    _asset_category_all_count = 0
    _asset_category_flat_total = 0
    _asset_enum_cache = []
    _asset_enum_cache_key = None
    _asset_search_keys = []
    _asset_sidebar_page_key = None
    _asset_sidebar_total = 0
    _asset_virtual_query_key = None
    _asset_virtual_total = 0
    _asset_virtual_offset = 0
    _asset_virtual_items = ()
    _asset_virtual_items_by_key = {}
    _cancel_virtual_page_preloads(clear_cache=True)
    _invalidate_visible_asset_cache(entries_changed=True)


def _builtin_file_icon_id() -> int:
    global _file_3d_icon_id
    if _file_3d_icon_id is None:
        try:
            icon_items = (
                bpy.types.UILayout.bl_rna.functions["label"]
                .parameters["icon"]
                .enum_items
            )
            _file_3d_icon_id = int(icon_items["FILE_3D"].value)
        except (KeyError, TypeError):
            _file_3d_icon_id = 0
    return _file_3d_icon_id


def _n_panel_asset_page(window_manager, context=None):
    """Return the bounded asset slice displayed by the sidebar selector."""

    if _asset_database_ready():
        visible_count = _populate_sidebar_asset_page(
            window_manager, context)
        page_count = max(
            1,
            (visible_count + _N_PANEL_ASSET_PAGE_SIZE - 1)
            // _N_PANEL_ASSET_PAGE_SIZE,
        )
        page = min(
            max(0, int(getattr(
                window_manager, "max_asset_browser_page", 0))),
            page_count - 1,
        )
        return (
            tuple(range(len(window_manager.max_asset_entries))),
            page,
            page_count,
            visible_count,
        )
    visible_indices = _visible_asset_indices(window_manager, context)
    page_count = max(
        1,
        (len(visible_indices) + _N_PANEL_ASSET_PAGE_SIZE - 1)
        // _N_PANEL_ASSET_PAGE_SIZE,
    )
    page = min(
        max(0, int(getattr(window_manager, "max_asset_browser_page", 0))),
        page_count - 1,
    )
    first = page * _N_PANEL_ASSET_PAGE_SIZE
    return (
        visible_indices[first:first + _N_PANEL_ASSET_PAGE_SIZE],
        page,
        page_count,
        len(visible_indices),
    )


def _sync_n_panel_page_to_asset(window_manager, index, context=None) -> None:
    """Keep the sidebar page aligned with a custom-browser selection."""

    if _asset_database_ready():
        try:
            entry = window_manager.max_asset_entries[int(index)]
            position = int(getattr(entry, "virtual_index", -1))
        except (IndexError, ReferenceError, TypeError, ValueError):
            return
        if position < 0:
            return
        target = position // _N_PANEL_ASSET_PAGE_SIZE
        if window_manager.max_asset_browser_page != target:
            window_manager.max_asset_browser_page = target
        return
    try:
        position = _visible_asset_indices(
            window_manager, context).index(int(index))
    except (AttributeError, ValueError):
        return
    target = position // _N_PANEL_ASSET_PAGE_SIZE
    if window_manager.max_asset_browser_page != target:
        window_manager.max_asset_browser_page = target


def _trim_n_panel_preview_icons(window_manager, keep_indices) -> None:
    """Release icon previews from pages that are no longer displayed."""

    keep = {int(index) for index in keep_indices}
    keep_paths = {
        os.path.normcase(os.path.abspath(str(item.preview_path)))
        for index in keep
        if 0 <= index < len(window_manager.max_asset_entries)
        for item in (window_manager.max_asset_entries[index],)
        if getattr(item, "preview_path", "")
    }
    for index in tuple(_n_panel_preview_icon_indices - keep):
        if not 0 <= index < len(window_manager.max_asset_entries):
            continue
        item = window_manager.max_asset_entries[index]
        filepath = str(getattr(item, "preview_path", "") or "")
        key = os.path.normcase(os.path.abspath(filepath)) if filepath else ""
        if key and key not in keep_paths:
            _discard_preview_icon(filepath)
        item.preview_icon = 0
    _n_panel_preview_icon_indices.intersection_update(keep)


def _asset_enum_items(window_manager, context):
    global _asset_enum_cache, _asset_enum_cache_key
    fallback_icon = _builtin_file_icon_id()
    page_indices, page, _page_count, _visible_count = _n_panel_asset_page(
        window_manager, context)
    # Match the full Max Asset browser: request only previews that can be
    # displayed now instead of materialising thumbnails for the whole index.
    _trim_n_panel_preview_icons(window_manager, page_indices)
    _ensure_visible_asset_thumbnails(window_manager, page_indices)
    cache_key = (
        _visible_asset_cache_key,
        page,
        _N_PANEL_ASSET_PAGE_SIZE,
        _thumbnail_preview_revision,
    )
    if cache_key == _asset_enum_cache_key:
        return _asset_enum_cache
    items = []
    for index in page_indices:
        item = window_manager.max_asset_entries[index]
        description = item.relative_path or item.filepath or item.name
        preview_icon = _item_preview_icon(item)
        if preview_icon > 0:
            _n_panel_preview_icon_indices.add(index)
        items.append((
            f"ASSET_{index}",
            item.name,
            description,
            preview_icon or fallback_icon,
            index,
        ))
    _asset_enum_cache = items
    _asset_enum_cache_key = cache_key
    return _asset_enum_cache


def _get_asset_selection(window_manager):
    return window_manager.max_asset_active_index


def _set_asset_selection(window_manager, value):
    window_manager.max_asset_active_index = value
    _sync_n_panel_page_to_asset(window_manager, value, bpy.context)


def _asset_history_enum_items(window_manager, context):
    """Return only the bounded model-import history for the N-panel."""

    global _asset_history_enum_cache, _asset_history_enum_cache_key
    fallback_icon = _builtin_file_icon_id()
    entries = window_manager.max_asset_history_entries
    _ensure_asset_item_thumbnails(tuple(entries))
    cache_key = (
        _asset_history_revision,
        _thumbnail_preview_revision,
        tuple(
            (_asset_item_key(item), str(item.preview_path or ""))
            for item in entries),
    )
    if cache_key == _asset_history_enum_cache_key:
        return _asset_history_enum_cache
    items = []
    _asset_history_preview_icon_indices.clear()
    for index, item in enumerate(entries):
        preview_icon = _item_preview_icon(item)
        if preview_icon > 0:
            _asset_history_preview_icon_indices.add(index)
        items.append((
            f"HISTORY_{index}",
            item.name,
            item.relative_path or item.filepath or item.name,
            preview_icon or fallback_icon,
            index,
        ))
    _asset_history_enum_cache = items
    _asset_history_enum_cache_key = cache_key
    return _asset_history_enum_cache


def _get_asset_history_selection(window_manager):
    return int(getattr(
        window_manager, "max_asset_history_active_index", 0))


def _set_asset_history_selection(window_manager, value):
    global _asset_selected_item, _asset_selected_global_index
    index = int(value)
    entries = window_manager.max_asset_history_entries
    if not 0 <= index < len(entries):
        return
    window_manager.max_asset_history_active_index = index
    _asset_selected_item = _virtual_item_from_rna(entries[index])
    _asset_selected_global_index = -1


def _reset_asset_browser_scroll(window_manager) -> None:
    """Return the continuous asset grid to its first row."""

    if hasattr(window_manager, "max_asset_browser_scroll"):
        window_manager.max_asset_browser_scroll = 0.0
    # The full browser uses continuous scrolling; the compact N-panel uses
    # this bounded page instead of constructing every icon at once.
    if hasattr(window_manager, "max_asset_browser_page"):
        window_manager.max_asset_browser_page = 0


def _asset_search_updated(window_manager, context):
    global _asset_sidebar_page_key, _asset_virtual_query_key
    _invalidate_visible_asset_cache()
    _asset_sidebar_page_key = None
    _asset_virtual_query_key = None
    _cancel_virtual_page_preloads(clear_cache=True)
    _reset_asset_browser_scroll(window_manager)
    if _asset_database_ready():
        # The custom browser queries the visible SQLite window directly.  Do
        # not build a second 48-row RNA page merely because a filter changed.
        return
    visible_indices = _visible_asset_indices(window_manager, context)
    if (
            visible_indices
            and window_manager.max_asset_active_index not in visible_indices):
        window_manager.max_asset_active_index = visible_indices[0]


def _asset_root_filter_updated(window_manager, context):
    global _asset_category_enum_cache_key
    if hasattr(window_manager, "max_asset_category_filter"):
        window_manager.max_asset_category_filter = 'ALL'
    if hasattr(window_manager, "max_asset_category_page"):
        window_manager.max_asset_category_page = 0
    _asset_category_enum_cache_key = None
    _asset_category_tree_rows_cache.clear()
    _asset_search_updated(window_manager, context)


def _asset_category_filter_updated(window_manager, context):
    _expand_asset_category_ancestors(str(getattr(
        window_manager, "max_asset_category_filter", 'ALL')))
    _asset_search_updated(window_manager, context)


def _reset_previews():
    global _preview_collection
    if _preview_collection is not None:
        bpy.utils.previews.remove(_preview_collection)
    _preview_collection = bpy.utils.previews.new()
    _failed_preview_icons.clear()
    _n_panel_preview_icon_indices.clear()


def _preview_icon(filepath: str) -> int:
    if not filepath:
        return 0
    global _preview_collection
    if _preview_collection is None:
        _reset_previews()
    key = os.path.normcase(os.path.abspath(filepath))
    if key in _failed_preview_icons:
        return 0
    preview = _preview_collection.get(key)
    if preview is None:
        try:
            preview = _preview_collection.load(key, filepath, 'IMAGE')
        except (KeyError, OSError, RuntimeError):
            _failed_preview_icons.add(key)
            return 0
    return int(preview.icon_id)


def _item_preview_icon(item) -> int:
    """Load a selector icon only when Blender actually draws that selector."""

    icon_id = int(getattr(item, "preview_icon", 0) or 0)
    if icon_id > 0 or not getattr(item, "preview_path", ""):
        return max(0, icon_id)
    icon_id = _preview_icon(item.preview_path)
    if icon_id > 0:
        item.preview_icon = icon_id
    return max(0, icon_id)


_THUMBNAIL_WORKERS = 2
# Keep cancellable work in our priority queue, not buried in the executor.
_THUMBNAIL_MAX_IN_FLIGHT = _THUMBNAIL_WORKERS * 2
_N_PANEL_ASSET_PAGE_SIZE = 48
_ASSET_HISTORY_LIMIT = 48
_ASSET_VIRTUAL_PAGE_SIZE = 256
_ASSET_VIRTUAL_CACHE_PAGES = 8
_ASSET_CATEGORY_PAGE_SIZE = 32
_ASSET_CATEGORY_TREE_CACHE_WINDOWS = 8
_ASSET_CATEGORY_LOOKUP_LIMIT = 2048
_ASSET_COMPACT_CATEGORY_THRESHOLD = 512
_ASSET_COMPACT_DIRECTORY_THRESHOLD = 2048
_ASSET_COMPACT_ASSET_THRESHOLD = 25000
_BROWSER_THUMBNAIL_CACHE_MULTIPLIER = 3
_ASSET_VIRTUAL_PRELOAD_THUMBNAILS = (
    48 * _BROWSER_THUMBNAIL_CACHE_MULTIPLIER)
_ASSET_THUMBNAIL_RECORD_CACHE_SIZE = (
    4096 * _BROWSER_THUMBNAIL_CACHE_MULTIPLIER)
_ASSET_PREVIEW_DEFAULT_SIZE = 192
_ASSET_PREVIEW_SIZE_SCHEMA = 2
_ASSET_SCAN_BATCH_SIZE = 128
_ASSET_SCAN_BATCH_SECONDS = 0.004
_ASSET_SCAN_REDRAW_SECONDS = 0.10
_THUMBNAIL_ATLAS_TILE_SIZE = thumbnail_cache.THUMBNAIL_SIZE
_THUMBNAIL_ATLAS_COLUMNS = 16
_BROWSER_IMAGE_MAX_DIMENSION = 512  # legacy fallback image path


def _embedded_thumbnail_cache_root() -> Path:
    """Return the persistent cache used for embedded MAX thumbnails."""

    try:
        value = bpy.utils.user_resource(
            'DATAFILES',
            path="MaxAsset/max_thumbnail_cache/v1",
            create=True,
        )
    except (OSError, RuntimeError):
        value = ""
    root = Path(value or bpy.app.tempdir or os.getcwd())
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def _browser_thumbnail_cache_root() -> Path:
    """Return the persistent fixed-size preview cache."""

    try:
        value = bpy.utils.user_resource(
            'DATAFILES',
            path="MaxAsset/browser_thumbnail_cache/v1",
            create=True,
        )
    except (OSError, RuntimeError):
        value = ""
    root = Path(value or bpy.app.tempdir or os.getcwd())
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def _asset_index_cache_root() -> Path:
    """Return the persistent on-disk asset index directory."""

    try:
        value = bpy.utils.user_resource(
            'DATAFILES',
            path="MaxAsset/asset_index/v2-sqlite",
            create=True,
        )
    except (OSError, RuntimeError):
        value = ""
    root = Path(value or bpy.app.tempdir or os.getcwd())
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def _schedule_thumbnail_cache_prune(cache_root: Path) -> None:
    """Run bounded cache maintenance once per add-on module lifetime."""

    global _thumbnail_cache_prune_started
    if _thumbnail_cache_prune_started:
        return
    _thumbnail_cache_prune_started = True

    def prune_worker():
        thumbnail_cache.prune_thumbnail_cache(cache_root)

    try:
        threading.Thread(
            target=prune_worker,
            name="MaxThumbnailCachePrune",
            daemon=True,
        ).start()
    except RuntimeError:
        _thumbnail_cache_prune_started = False


def _begin_embedded_preview_scan() -> int:
    """Invalidate queued work from an older asset scan."""

    global _thumbnail_generation
    _thumbnail_generation += 1
    _thumbnail_pending.clear()
    for future in tuple(_thumbnail_futures):
        if future.cancel():
            _thumbnail_futures.pop(future, None)
    # Keep the same bounded executor for uncancellable reads.  A repeated
    # Refresh may wait behind at most two old reads, but can never create an
    # unbounded number of worker threads or duplicate source I/O.
    _thumbnail_entry_indices.clear()
    _asset_thumbnail_records.clear()
    _thumbnail_requested_keys.clear()
    _thumbnail_retry_counts.clear()
    return _thumbnail_generation


def _invalidate_embedded_thumbnail_cache(
        filepath: str | os.PathLike[str], cache_root: Path) -> None:
    """Discard one derived embedded-thumbnail cache entry for manual refresh."""

    try:
        _source, _metadata, bitmap_path, missing_path = (
            max_thumbnail._cache_paths(filepath, cache_root))
    except (AttributeError, OSError, TypeError, ValueError, OverflowError):
        return
    for path in (bitmap_path, missing_path):
        try:
            path.unlink()
        except (FileNotFoundError, OSError):
            pass


def _embedded_thumbnail_job(
        filepath: str, cache_root: str, force_reload: bool = False):
    """Legacy embedded-BMP worker retained for API compatibility."""

    if force_reload:
        # Repeat this inexpensive cache-only operation in the worker so a
        # thumbnail job already running from an older scan cannot reintroduce
        # the stale bitmap immediately before this refresh parses the MAX.
        _invalidate_embedded_thumbnail_cache(filepath, Path(cache_root))
    return max_thumbnail.ensure_cached_thumbnail(
        Path(filepath), Path(cache_root))


def _record_thumbnail_metadata(record) -> thumbnail_cache.ThumbnailMetadata:
    return thumbnail_cache.ThumbnailMetadata(
        source_path=Path(record.filepath),
        source_size=max(0, int(record.file_size)),
        source_modified_ns=max(0, int(record.modified_ns)),
        preview_path=(
            Path(record.preview_path)
            if record.preview_path is not None else None),
        preview_size=max(0, int(record.preview_file_size)),
        preview_modified_ns=max(0, int(record.preview_modified_ns)),
        asset_type=str(getattr(record, "asset_type", "") or ""),
        material_index=int(getattr(record, "material_index", -1)),
    )


def _fixed_thumbnail_job(
        metadata: thumbnail_cache.ThumbnailMetadata,
        cache_root: str,
        force_reload: bool = False,
):
    """Generate one fixed-size PNG entirely outside Blender RNA."""

    return thumbnail_cache.ensure_cached_thumbnail(
        metadata,
        Path(cache_root),
        size=_THUMBNAIL_ATLAS_TILE_SIZE,
        force_reload=force_reload,
    )


def _submit_embedded_preview_jobs() -> None:
    global _thumbnail_executor
    if not _thumbnail_pending:
        return
    if _thumbnail_executor is None:
        _thumbnail_executor = ThreadPoolExecutor(
            max_workers=_THUMBNAIL_WORKERS,
            thread_name_prefix="MaxThumbnail",
        )
    while (
            _thumbnail_pending
            and len(_thumbnail_futures) < _THUMBNAIL_MAX_IN_FLIGHT):
        generation, metadata, cache_root, force_reload = (
            _thumbnail_pending.popleft())
        if generation != _thumbnail_generation:
            continue
        future = _thumbnail_executor.submit(
            _fixed_thumbnail_job, metadata, cache_root, force_reload)
        _thumbnail_futures[future] = (
            generation,
            _thumbnail_metadata_key(metadata),
            metadata,
            cache_root,
            force_reload,
        )


def _tag_asset_browser_redraw() -> None:
    try:
        context = bpy.context
        windows = context.window_manager.windows
        use_viewport_panel = viewport_n_panel_enabled(context)
    except (AttributeError, ReferenceError, RuntimeError):
        return
    for window in windows:
        for area in window.screen.areas:
            is_custom_browser = bool(
                area.type == 'IMAGE_EDITOR'
                and area.as_pointer() == _browser_area_pointer)
            is_tools_panel = bool(
                (use_viewport_panel and area.type == 'VIEW_3D')
                or (not use_viewport_panel and area.type == 'FILE_BROWSER'))
            if is_custom_browser or is_tools_panel:
                area.tag_redraw()


def _embedded_preview_poll():
    """Move completed thumbnail paths onto RNA from Blender's main thread."""

    global _asset_enum_cache, _asset_enum_cache_key
    global _asset_history_enum_cache, _asset_history_enum_cache_key
    global _thumbnail_preview_revision
    completed = [
        future for future in tuple(_thumbnail_futures)
        if future.done()
    ]
    changed = False
    for future in completed:
        generation, source_key, metadata, cache_root, _force_reload = (
            _thumbnail_futures.pop(future))
        try:
            thumbnail_path = future.result()
        except Exception:
            thumbnail_path = None
        if generation != _thumbnail_generation:
            continue
        try:
            window_manager = bpy.context.window_manager
            entries = window_manager.max_asset_entries
            history_entries = window_manager.max_asset_history_entries
        except (AttributeError, ReferenceError, RuntimeError):
            continue
        if thumbnail_path is None:
            retries = _thumbnail_retry_counts.get(source_key, 0)
            if retries < 2:
                _remember_thumbnail_retry(source_key, retries + 1)
                _enqueue_thumbnail_job(source_key, (
                    generation, metadata, cache_root, True))
            continue
        current_path = thumbnail_cache.cached_thumbnail_path(
            metadata, cache_root, _THUMBNAIL_ATLAS_TILE_SIZE)
        if (
                current_path is None
                or os.path.normcase(os.path.abspath(str(current_path)))
                != os.path.normcase(os.path.abspath(str(thumbnail_path)))):
            _thumbnail_requested_keys.discard(source_key)
            continue
        _thumbnail_retry_counts.pop(source_key, None)
        _discard_preview_icon(str(current_path))
        targets = [
            item for item in entries
            if _asset_item_key(item) == source_key
        ]
        targets.extend(
            item for item in history_entries
            if _asset_item_key(item) == source_key)
        virtual_item = _asset_virtual_items_by_key.get(source_key)
        if virtual_item is not None:
            targets.append(virtual_item)
        if (
                _asset_selected_item is not None
                and _asset_item_key(_asset_selected_item) == source_key):
            targets.append(_asset_selected_item)
        unique_targets = []
        target_ids = set()
        for item in targets:
            identity = id(item)
            if identity not in target_ids:
                target_ids.add(identity)
                unique_targets.append(item)
        if not unique_targets:
            # The page may have been evicted while its worker was running.
            # A future card must be allowed to discover the completed PNG.
            _thumbnail_requested_keys.discard(source_key)
            continue
        updated_paths = []
        for item in unique_targets:
            # A sidecar-backed fixed preview always outranks an independently
            # queued embedded-MAX fallback for the same asset.
            if item.preview_path and metadata.preview_path is None:
                continue
            old_path = item.preview_path
            item.preview_path = str(current_path)
            item.preview_icon = 0
            if old_path:
                updated_paths.append(old_path)
        if source_key in _selected_material_preview_keys:
            _selected_material_preview_paths[source_key] = str(current_path)
        for old_path in updated_paths:
            _safe_invalidate_browser_image(
                _browser_surface_instance, old_path)
        _safe_invalidate_browser_image(
            _browser_surface_instance, str(current_path))
        changed = True

    _submit_embedded_preview_jobs()
    if changed:
        _asset_enum_cache = []
        _asset_enum_cache_key = None
        _asset_history_enum_cache = []
        _asset_history_enum_cache_key = None
        _thumbnail_preview_revision += 1
        _tag_asset_browser_redraw()
    if _thumbnail_pending or _thumbnail_futures:
        return 0.05
    return None


def _remember_thumbnail_retry(key, count) -> None:
    _thumbnail_retry_counts[key] = count
    _thumbnail_retry_counts.move_to_end(key)
    while len(_thumbnail_retry_counts) > _ASSET_THUMBNAIL_RECORD_CACHE_SIZE:
        _thumbnail_retry_counts.popitem(last=False)


def _enqueue_thumbnail_job(key, job, *, priority=False) -> None:
    _thumbnail_requested_keys.add(key)
    evicted = _thumbnail_pending.push(key, job, priority=priority)
    _thumbnail_requested_keys.difference_update(evicted)


def _prioritize_thumbnail_items(items) -> None:
    keys = tuple(_asset_item_key(item) for item in items)
    if not _thumbnail_pending.set_priority(keys):
        return
    visible = set(keys)
    for future, info in tuple(_thumbnail_futures.items()):
        generation, key, metadata, cache_root, force_reload = info
        if key in visible or not future.cancel():
            continue
        _thumbnail_futures.pop(future, None)
        if generation == _thumbnail_generation:
            _enqueue_thumbnail_job(
                key, (generation, metadata, cache_root, force_reload))
        else:
            _thumbnail_requested_keys.discard(key)


def _queue_asset_thumbnail_jobs(
        records, generation: int, cache_root: Path,
        *, force_reload: bool = False) -> None:
    """Queue sidecar and embedded previews without blocking Blender's UI."""

    for record in records:
        metadata = _record_thumbnail_metadata(record)
        key = _thumbnail_metadata_key(metadata)
        if key in _thumbnail_requested_keys:
            continue
        _enqueue_thumbnail_job(key, (
            generation, metadata, str(cache_root),
            bool(force_reload or key in _thumbnail_retry_counts)))
    _submit_embedded_preview_jobs()
    if (
            (_thumbnail_pending or _thumbnail_futures)
            and not bpy.app.timers.is_registered(_embedded_preview_poll)):
        bpy.app.timers.register(
            _embedded_preview_poll,
            first_interval=0.05,
            persistent=True,
        )


def _ensure_visible_asset_thumbnails(window_manager, indices) -> None:
    """Resolve and queue thumbnails only for cards currently near the view."""

    entries = window_manager.max_asset_entries
    items = []
    for index in indices:
        if 0 <= int(index) < len(entries):
            _thumbnail_entry_indices[_asset_item_key(
                entries[int(index)])] = int(index)
            items.append(entries[int(index)])
    _ensure_asset_item_thumbnails(items)


def _ensure_asset_item_thumbnails(items, *, priority=True) -> None:
    """Resolve thumbnails for a bounded RNA or virtual SQLite row set."""

    global _asset_enum_cache, _asset_enum_cache_key
    global _asset_history_enum_cache, _asset_history_enum_cache_key
    global _thumbnail_preview_revision
    if _asset_thumbnail_cache_root is None:
        return
    items = tuple(items)
    if priority:
        _prioritize_thumbnail_items(items)
    records = []
    changed = False
    for item in items:
        key = _asset_item_key(item)
        if item.preview_path:
            _thumbnail_requested_keys.add(key)
            continue
        if key in _thumbnail_requested_keys:
            # "Requested" is not proof that this particular display item has
            # a preview. Virtual pages/history can recreate a blank item after
            # the worker completed for an older instance of the same asset.
            if (_thumbnail_source_pending(key)
                    or _thumbnail_retry_counts.get(key, 0) >= 2):
                continue
            _thumbnail_requested_keys.discard(key)
        record = _record_for_asset_item(item)
        metadata = _record_thumbnail_metadata(record)
        try:
            cached_preview = (
                None if _asset_thumbnail_force_reload
                else thumbnail_cache.cached_thumbnail_path(
                    metadata,
                    _asset_thumbnail_cache_root,
                    _THUMBNAIL_ATLAS_TILE_SIZE,
                ))
            negative_cache_hit = bool(
                not _asset_thumbnail_force_reload
                and cached_preview is None
                and thumbnail_cache.negative_cache_hit(
                    metadata,
                    _asset_thumbnail_cache_root,
                    _THUMBNAIL_ATLAS_TILE_SIZE,
                ))
        except (OSError, RuntimeError, TypeError, ValueError):
            cached_preview = None
            negative_cache_hit = False
        if cached_preview is not None:
            _thumbnail_requested_keys.add(key)
            item.preview_path = str(cached_preview)
            item.preview_icon = 0
            changed = True
            continue
        if negative_cache_hit:
            # Old negative cache entries may represent transient extraction
            # or image-loading failures. Retry a bounded number of times.
            retries = _thumbnail_retry_counts.get(key, 0)
            if retries >= 2:
                _thumbnail_requested_keys.add(key)
                continue
            _remember_thumbnail_retry(key, retries + 1)
        records.append(record)
    if records:
        _queue_asset_thumbnail_jobs(
            records,
            _thumbnail_generation,
            _asset_thumbnail_cache_root,
            force_reload=_asset_thumbnail_force_reload,
        )
    if changed:
        _asset_enum_cache = []
        _asset_enum_cache_key = None
        _asset_history_enum_cache = []
        _asset_history_enum_cache_key = None
        _thumbnail_preview_revision += 1


def _queue_embedded_preview_jobs(
        filepaths, generation: int, cache_root: Path,
        *, force_reload: bool = False) -> None:
    """Compatibility wrapper for callers that queue raw MAX paths."""

    records = []
    for filepath in filepaths:
        try:
            source = Path(filepath)
            metadata = source.stat()
        except OSError:
            continue
        records.append(asset_index.AssetRecord(
            filepath=source,
            root=source.parent,
            relative_path=source.name,
            display_name=source.stem,
            asset_type=source.suffix.casefold().lstrip(".").upper(),
            preview_path=None,
            file_size=metadata.st_size,
            modified_ns=metadata.st_mtime_ns,
        ))
    _queue_asset_thumbnail_jobs(
        records, generation, cache_root,
        force_reload=force_reload,
    )


def _stop_embedded_preview_jobs() -> None:
    """Stop scheduling thumbnails when the add-on is disabled or reloaded."""

    global _thumbnail_executor, _thumbnail_generation
    _thumbnail_generation += 1
    _thumbnail_pending.clear()
    _thumbnail_entry_indices.clear()
    if bpy.app.timers.is_registered(_embedded_preview_poll):
        bpy.app.timers.unregister(_embedded_preview_poll)
    for future in tuple(_thumbnail_futures):
        future.cancel()
    _thumbnail_futures.clear()
    _thumbnail_retry_counts.clear()
    if _thumbnail_executor is not None:
        try:
            _thumbnail_executor.shutdown(wait=False, cancel_futures=True)
        except (RuntimeError, TypeError):
            pass
        _thumbnail_executor = None


def _short_label(value: str, limit: int = 28) -> str:
    """Keep asset-card labels compact without losing the recognisable name."""

    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:max(1, limit - 1)].rstrip() + "…"


def _window_by_pointer(window_manager, pointer: int):
    for window in window_manager.windows:
        if window.as_pointer() == pointer:
            return window
    return None


def _area_by_pointer(window, pointer: int):
    if window is None:
        return None
    return next((
        area for area in window.screen.areas
        if area.as_pointer() == pointer
    ), None)


def _browser_area_rect(area):
    """Return a stable window-space rectangle for split detection."""

    try:
        return (
            int(area.x), int(area.y),
            int(area.width), int(area.height),
        )
    except (AttributeError, ReferenceError, TypeError, ValueError):
        return None


def _browser_rects_form_split(previous, retained, candidate) -> bool:
    """Recognise two current areas that partition one previous browser area."""

    if previous is None or retained is None or candidate is None:
        return False
    px, py, pw, ph = previous
    rx, ry, rw, rh = retained
    cx, cy, cw, ch = candidate
    if min(pw, ph, rw, rh, cw, ch) <= 0:
        return False
    tolerance = 6

    vertical = bool(
        abs(ry - py) <= tolerance
        and abs(cy - py) <= tolerance
        and abs(rh - ph) <= tolerance
        and abs(ch - ph) <= tolerance
        and abs(min(rx, cx) - px) <= tolerance
        and abs(max(rx + rw, cx + cw) - (px + pw)) <= tolerance
        and abs((rw + cw) - pw) <= tolerance
        and min(rx + rw, cx + cw) <= max(rx, cx) + tolerance
    )
    horizontal = bool(
        abs(rx - px) <= tolerance
        and abs(cx - px) <= tolerance
        and abs(rw - pw) <= tolerance
        and abs(cw - pw) <= tolerance
        and abs(min(ry, cy) - py) <= tolerance
        and abs(max(ry + rh, cy + ch) - (py + ph)) <= tolerance
        and abs((rh + ch) - ph) <= tolerance
        and min(ry + rh, cy + ch) <= max(ry, cy) + tolerance
    )
    return vertical or horizontal


def _restore_split_clone_as_asset_browser(window, area) -> bool:
    """Turn a split clone of the hidden Image Editor into native Assets."""

    if window is None or area is None:
        return False
    area_pointer = area.as_pointer()
    state = dict(_browser_return_state or {})
    try:
        area.type = 'FILE_BROWSER'
        area.ui_type = 'ASSETS'
        space = area.spaces.active
        space.browse_mode = 'ASSETS'
    except (
            AttributeError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return False

    for name, value in state.get("region_visibility", {}).items():
        if hasattr(space, name):
            try:
                setattr(space, name, value)
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass
    # A Max Browser hides the Image Editor regions.  A split must expose the
    # native Asset Browser header instead of retaining that hidden signature.
    if hasattr(space, "show_region_header"):
        try:
            space.show_region_header = True
        except (AttributeError, ReferenceError, TypeError, ValueError):
            pass
    native_root = str(state.get("native_root", "") or "")
    if native_root:
        _native_bridge_suppressed[area_pointer] = {
            "root": native_root,
            "until": time.monotonic() + 2.0,
        }
    _schedule_native_asset_library(
        window.as_pointer(), area_pointer, reference='ESSENTIALS')
    area.tag_redraw()
    return True


def _browser_surface_is_alive(surface) -> bool:
    """Return False for operator RNA references invalidated by a reload."""

    if surface is None:
        return False
    try:
        getattr(surface, "_window_pointer")
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return False
    return True


def _safe_finish_browser_surface(surface) -> None:
    """Finish a live browser surface and tolerate removed StructRNA values."""

    if not _browser_surface_is_alive(surface):
        return
    try:
        surface._finish()
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass


def _safe_clear_browser_images(surface) -> None:
    """Clear owned previews only when the modal operator RNA is still live."""

    if not _browser_surface_is_alive(surface):
        return
    try:
        surface._clear_images()
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass


def _safe_invalidate_browser_image(surface, filepath: str) -> None:
    """Invalidate one atlas slot without flushing every visible thumbnail."""

    if not filepath or not _browser_surface_is_alive(surface):
        return
    try:
        surface._invalidate_image(filepath)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass


def _browser_window_is_open(window_manager) -> bool:
    global _browser_window_pointer, _browser_area_pointer
    global _browser_surface_instance, _browser_return_state
    if not _browser_window_pointer or not _browser_area_pointer:
        return False
    window = _window_by_pointer(window_manager, _browser_window_pointer)
    area = _area_by_pointer(window, _browser_area_pointer)
    if window is None or area is None or area.type != 'IMAGE_EDITOR':
        _safe_finish_browser_surface(_browser_surface_instance)
        _browser_surface_instance = None
        _browser_window_pointer = 0
        _browser_area_pointer = 0
        _browser_return_state = None
        return False
    if not _browser_surface_is_alive(_browser_surface_instance):
        _restore_browser_area(suppress_native=False)
        return False
    return True


def _browser_surface_watch():
    """Release the draw surface if its editor area is closed or changed."""

    global _browser_window_pointer, _browser_area_pointer
    global _browser_surface_instance, _browser_return_state
    if not _browser_window_pointer or not _browser_area_pointer:
        return None
    try:
        window_manager = bpy.context.window_manager
        window = _window_by_pointer(
            window_manager, _browser_window_pointer)
        area = _area_by_pointer(window, _browser_area_pointer)
    except (AttributeError, ReferenceError, RuntimeError):
        window, area = None, None
    if (
            window is not None and area is not None
            and area.type == 'IMAGE_EDITOR'
            and _browser_surface_is_alive(_browser_surface_instance)):
        _configure_browser_image_space(area)
        try:
            _browser_surface_instance._repair_split_clones(window, area)
        except (
                AttributeError, ReferenceError, RuntimeError,
                TypeError, ValueError):
            pass
        return 0.20
    _safe_finish_browser_surface(_browser_surface_instance)
    _browser_surface_instance = None
    _browser_window_pointer = 0
    _browser_area_pointer = 0
    _browser_return_state = None
    return None


def _schedule_native_asset_library(
        window_pointer: int, area_pointer: int,
        reference: str = 'ESSENTIALS') -> None:
    """Select a native Asset Library after Blender rebuilds File Browser data.

    ``SpaceFileBrowser.params`` can be ``None`` for a few redraws immediately
    after an editor changes back from the custom IMAGE_EDITOR surface.  A
    short bounded retry keeps Back deterministic without blocking Blender's
    UI thread.
    """

    attempts_left = 24

    def apply_reference():
        nonlocal attempts_left
        attempts_left -= 1
        try:
            window_manager = bpy.context.window_manager
            window = _window_by_pointer(window_manager, window_pointer)
            area = _area_by_pointer(window, area_pointer)
            if window is None or area is None or area.type != 'FILE_BROWSER':
                return None
            space = area.spaces.active
            if getattr(space, "browse_mode", "") != 'ASSETS':
                space.browse_mode = 'ASSETS'
            params = getattr(space, "params", None)
            if params is None:
                return 0.05 if attempts_left > 0 else None
            if str(getattr(
                    params, "asset_library_reference", "") or "") != reference:
                params.asset_library_reference = reference
            area.tag_redraw()
            return None
        except (
                AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            return 0.05 if attempts_left > 0 else None

    _register_owned_timer(apply_reference, first_interval=0.01)


def _restore_browser_area(*, suppress_native=True) -> bool:
    """Close a popup browser or restore an embedded browser editor."""

    global _browser_window_pointer, _browser_area_pointer
    global _browser_surface_instance, _browser_return_state
    surface = _browser_surface_instance
    _safe_finish_browser_surface(surface)
    _browser_surface_instance = None

    pointer = _browser_window_pointer
    area_pointer = _browser_area_pointer
    state = dict(_browser_return_state or {})
    _browser_window_pointer = 0
    _browser_area_pointer = 0
    _browser_return_state = None

    window_manager = bpy.context.window_manager
    window = _window_by_pointer(window_manager, pointer)
    area = _area_by_pointer(window, area_pointer)
    if window is None or area is None:
        return False

    if state.get("separate_window"):
        region = next((
            item for item in area.regions if item.type == 'WINDOW'
        ), None)
        override = {"window": window, "screen": window.screen, "area": area}
        if region is not None:
            override["region"] = region
        try:
            with bpy.context.temp_override(**override):
                bpy.ops.wm.window_close()
        except (ReferenceError, RuntimeError):
            return False
        return True

    original_type = state.get("area_type", 'FILE_BROWSER')
    original_ui_type = state.get("ui_type", "")
    try:
        area.type = original_type
        if original_ui_type:
            area.ui_type = original_ui_type
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        try:
            area.type = original_type
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    if original_type == 'FILE_BROWSER':
        space = area.spaces.active
        try:
            # Back always means Blender's native Essentials library.  It also
            # prevents the native Max-path watcher from immediately reopening
            # the custom browser after the editor has been restored.
            area.ui_type = 'ASSETS'
            space.browse_mode = 'ASSETS'
        except (AttributeError, ReferenceError, TypeError, ValueError):
            pass
        for name, value in state.get("region_visibility", {}).items():
            if hasattr(space, name):
                try:
                    setattr(space, name, value)
                except (AttributeError, ReferenceError, TypeError):
                    pass
        if suppress_native and state.get("native_root"):
            _native_bridge_suppressed[area_pointer] = {
                "root": state["native_root"],
                "until": time.monotonic() + 2.0,
            }
        _schedule_native_asset_library(
            pointer, area_pointer, reference='ESSENTIALS')
    area.tag_redraw()
    return True


def _close_browser_window(pointer: int):
    """Close a popup browser or leave an embedded browser surface."""

    if pointer and pointer != _browser_window_pointer:
        return False
    return _restore_browser_area(suppress_native=False)


def _configure_browser_image_space(area) -> bool:
    """Keep the custom browser's Image Editor detached from active nodes.

    Blender normally lets an unpinned Image Editor follow the active Image
    Texture node in another editor.  The MAX browser only uses Image Editor as
    a lightweight GPU drawing surface, so pin an intentionally empty image and
    keep the native regions hidden.
    """

    if area is None or area.type != 'IMAGE_EDITOR':
        return False
    try:
        space = area.spaces.active
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return False

    try:
        if hasattr(space, "use_image_pin"):
            space.use_image_pin = True
        if getattr(space, "image", None) is not None:
            space.image = None
    except (
            AttributeError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return False

    for property_name in (
            "show_region_header", "show_region_tool_header",
            "show_region_toolbar", "show_region_ui", "show_region_hud",
            "show_region_asset_shelf"):
        if hasattr(space, property_name):
            try:
                setattr(space, property_name, False)
            except (
                    AttributeError, ReferenceError, RuntimeError,
                    TypeError, ValueError):
                pass
    return True


def _invoke_browser_surface(pointer: int, area_pointer: int):
    """Start the MAX browser renderer inside an existing editor area."""

    global _browser_window_pointer, _browser_area_pointer
    window_manager = bpy.context.window_manager
    window = _window_by_pointer(window_manager, pointer)
    if window is None:
        if _browser_window_pointer == pointer:
            _browser_window_pointer = 0
            _browser_area_pointer = 0
        return None
    area = _area_by_pointer(window, area_pointer)
    if area is None:
        _close_browser_window(pointer)
        return None
    if area.type != 'IMAGE_EDITOR':
        area.type = 'IMAGE_EDITOR'
    _configure_browser_image_space(area)
    region = next(
        (item for item in area.regions if item.type == 'WINDOW'), None)
    if region is None:
        _close_browser_window(pointer)
        return None
    try:
        with bpy.context.temp_override(
                window=window, screen=window.screen,
                area=area, region=region):
            result = bpy.ops.max_asset.browser_surface('INVOKE_DEFAULT')
        if 'RUNNING_MODAL' not in result:
            _close_browser_window(pointer)
    except (ReferenceError, RuntimeError):
        _close_browser_window(pointer)
    return None


def _open_browser_in_area(
        context, *, native_root="", separate_window=False) -> bool:
    """Replace the current editor with the custom MAX browser surface."""

    global _browser_window_pointer, _browser_area_pointer
    global _browser_return_state
    window = context.window
    area = context.area
    if window is None or area is None:
        return False

    window_manager = context.window_manager
    if _browser_window_is_open(window_manager):
        if (
                window.as_pointer() == _browser_window_pointer
                and area.as_pointer() == _browser_area_pointer):
            return True
        _restore_browser_area(suppress_native=False)

    if (
            (_asset_scan_dirty
             or _asset_scan_include_skp != skp_integration.available(context)
             or (
                not _asset_database_ready()
                and not window_manager.max_asset_entries))
            and not _asset_scan_is_active()):
        try:
            bpy.ops.max_asset.scan('EXEC_DEFAULT')
        except RuntimeError:
            pass

    open_all_paths = native_root == NATIVE_MAX_LIBRARY_ALL_ROOT
    native_root = "" if open_all_paths else _normalized_directory(native_root)
    valid_roots = set(_configured_native_roots(
        context, check_exists=False))
    if native_root not in valid_roots:
        native_root = ""
    if open_all_paths:
        window_manager.max_asset_root_filter = 'ALL'
        window_manager.max_asset_category_filter = 'ALL'
        _reset_asset_browser_scroll(window_manager)
    elif native_root:
        identifier = _root_key(native_root)
        identifiers = {
            item[0] for item in _asset_root_filter_items(
                window_manager, context)
        }
        if identifier in identifiers:
            window_manager.max_asset_root_filter = identifier

    original_type = area.type
    try:
        original_ui_type = area.ui_type
    except (AttributeError, ReferenceError):
        original_ui_type = ""
    state = {
        "area_type": original_type,
        "ui_type": original_ui_type,
        "browse_mode": "",
        "region_visibility": {},
        "native_root": (
            NATIVE_MAX_LIBRARY_ALL_ROOT if open_all_paths else native_root
        ) if original_type == 'FILE_BROWSER' else "",
        "separate_window": bool(separate_window),
    }
    if original_type == 'FILE_BROWSER':
        source_space = area.spaces.active
        state["browse_mode"] = str(getattr(
            source_space, "browse_mode", 'ASSETS'))
        for name in (
                "show_region_header", "show_region_toolbar",
                "show_region_tool_props", "show_region_ui"):
            if hasattr(source_space, name):
                state["region_visibility"][name] = bool(
                    getattr(source_space, name))

    _browser_window_pointer = window.as_pointer()
    _browser_area_pointer = area.as_pointer()
    _browser_return_state = state
    _reset_asset_browser_scroll(window_manager)

    area.type = 'IMAGE_EDITOR'
    _configure_browser_image_space(area)
    area.tag_redraw()

    if not bpy.app.timers.is_registered(_browser_surface_watch):
        bpy.app.timers.register(_browser_surface_watch, first_interval=0.35)
    pointer = _browser_window_pointer
    area_pointer = _browser_area_pointer
    _register_owned_timer(
        lambda: _invoke_browser_surface(pointer, area_pointer),
        first_interval=0.05,
    )
    return True


def _open_browser_in_new_window(context, *, native_root="") -> bool:
    """Open the custom browser in an independent Blender window."""

    window_manager = context.window_manager
    if _browser_window_is_open(window_manager):
        if bool((_browser_return_state or {}).get("separate_window")):
            return True
        _restore_browser_area(suppress_native=False)

    existing = {
        window.as_pointer() for window in window_manager.windows}
    try:
        result = bpy.ops.wm.window_new('EXEC_DEFAULT')
    except RuntimeError:
        return False
    if 'FINISHED' not in result:
        return False
    window = next((
        item for item in window_manager.windows
        if item.as_pointer() not in existing
    ), None)
    if window is None:
        return False

    area = max(
        window.screen.areas,
        key=lambda item: item.width * item.height,
        default=None,
    )
    region = next((
        item for item in area.regions if item.type == 'WINDOW'
    ), None) if area is not None else None
    if area is None or region is None:
        override = {"window": window, "screen": window.screen}
        try:
            with bpy.context.temp_override(**override):
                bpy.ops.wm.window_close()
        except (ReferenceError, RuntimeError):
            pass
        return False

    with bpy.context.temp_override(
            window=window, screen=window.screen,
            area=area, region=region):
        opened = _open_browser_in_area(
            bpy.context,
            native_root=native_root,
            separate_window=True,
        )
    if opened:
        return True

    try:
        with bpy.context.temp_override(
                window=window, screen=window.screen,
                area=area, region=region):
            bpy.ops.wm.window_close()
    except (ReferenceError, RuntimeError):
        pass
    return False


def _native_asset_bridge_watch():
    """Switch a native Max Asset library area into the embedded browser."""

    try:
        context = bpy.context
        preferences = _preferences(context)
        if preferences is None:
            return 1.0
        now = time.monotonic()
        if not bool(getattr(
                preferences, "native_asset_auto_switch", True)):
            return 1.5
        if _browser_window_is_open(context.window_manager):
            return 1.0

        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type != 'FILE_BROWSER':
                    continue
                space = area.spaces.active
                if getattr(space, "browse_mode", "") != 'ASSETS':
                    continue
                params = getattr(space, "params", None)
                if params is None:
                    continue
                root = _max_root_from_native_asset_browser(space, context)
                area_pointer = area.as_pointer()
                suppression = _native_bridge_suppressed.get(area_pointer)
                if suppression is not None:
                    if root:
                        if root == suppression.get("root"):
                            continue
                        _native_bridge_suppressed.pop(area_pointer, None)
                        suppression = None
                    if suppression is not None:
                        reference = str(getattr(
                            params, "asset_library_reference", ""))
                        if now < suppression.get("until", 0.0) and (
                                not root or _is_managed_native_library_name(
                                    reference)):
                            continue
                        _native_bridge_suppressed.pop(area_pointer, None)
                if not root:
                    continue
                region = next((
                    item for item in area.regions if item.type == 'WINDOW'
                ), None)
                if region is None:
                    continue
                with context.temp_override(
                        window=window, screen=window.screen,
                        area=area, region=region):
                    _open_browser_in_area(bpy.context, native_root=root)
                return 1.0
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return 1.0
    return 1.0


def _native_cursor_state():
    """Return the Windows cursor position and primary-button state.

    Blender's modal event remains owned by the browser editor while the
    pointer crosses into another area or window. Polling the native cursor
    keeps the placement preview smooth even when no MOUSEMOVE event is sent
    back to the source area.
    """

    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        point = wintypes.POINT()
        user32 = ctypes.windll.user32
        if not user32.GetCursorPos(ctypes.byref(point)):
            return None
        left_down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
        return int(point.x), int(point.y), left_down
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _native_process_windows():
    """Return visible top-level client rectangles owned by Blender."""

    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        process_id = os.getpid()
        records = []
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _data):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != process_id or not user32.IsWindowVisible(hwnd):
                return True
            rect = wintypes.RECT()
            origin = wintypes.POINT(0, 0)
            if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
                return True
            if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
                return True
            width = int(rect.right - rect.left)
            height = int(rect.bottom - rect.top)
            if width < 32 or height < 32:
                return True
            records.append({
                "hwnd": int(hwnd),
                "left": int(origin.x),
                "top": int(origin.y),
                "right": int(origin.x + width),
                "bottom": int(origin.y + height),
                "width": width,
                "height": height,
            })
            return True

        callback = callback_type(visit)
        user32.EnumWindows(callback, 0)
        return records
    except (AttributeError, OSError, TypeError, ValueError):
        return []


def _native_window_under_cursor(x: int, y: int, records):
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.WindowFromPoint.restype = wintypes.HWND
            user32.GetAncestor.restype = wintypes.HWND
            hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
            if hwnd:
                root = user32.GetAncestor(hwnd, 2) or hwnd
                root_value = int(root)
                for record in records:
                    if record["hwnd"] == root_value:
                        return record
        except (AttributeError, OSError, TypeError, ValueError):
            pass
    return next((
        record for record in records
        if record["left"] <= x < record["right"]
        and record["top"] <= y < record["bottom"]
    ), None)


def _native_source_window(window, cursor_x: int, cursor_y: int, records):
    candidates = [
        record for record in records
        if record["left"] <= cursor_x < record["right"]
        and record["top"] <= cursor_y < record["bottom"]
    ] or list(records)
    if not candidates:
        return None
    return min(candidates, key=lambda record: (
        abs(record["width"] - int(window.width))
        + abs(record["height"] - int(window.height))
    ))


def _match_blender_window(
        window_manager, native, source_window, source_native):
    """Match a native HWND to a Blender Window without relying on Y origin."""

    candidates = [
        window for window in window_manager.windows
        if window.as_pointer() != source_window.as_pointer()
    ]
    if not candidates:
        return None

    def score(window):
        size_score = (
            abs(native["width"] - int(window.width))
            + abs(native["height"] - int(window.height))
        ) * 8
        if source_native is None:
            return size_score
        predicted_left = (
            source_native["left"]
            + int(window.x) - int(source_window.x)
        )
        # Depending on the platform backend, Window.y is exposed from the
        # top or bottom edge.  Score both interpretations and use the one
        # agreeing with the actual native client rectangle.
        predicted_top_from_top = (
            source_native["top"]
            + int(window.y) - int(source_window.y)
        )
        predicted_top_from_bottom = (
            source_native["bottom"]
            - (int(window.y) - int(source_window.y))
            - int(window.height)
        )
        position_score = abs(native["left"] - predicted_left) + min(
            abs(native["top"] - predicted_top_from_top),
            abs(native["top"] - predicted_top_from_bottom),
        )
        return size_score + position_score

    return min(candidates, key=score)


def _view3d_region_at_native_cursor(context, state, cursor_x, cursor_y):
    records = _native_process_windows()
    native = _native_window_under_cursor(cursor_x, cursor_y, records)
    if native is None:
        return None
    source_window = state.get("source_window")
    if source_window is None:
        return None
    if native["hwnd"] == state.get("source_hwnd"):
        # Embedded browsers can share one Blender OS window with a 3D
        # Viewport in another split area.  Keep cross-area dragging native.
        window = source_window
    else:
        window = _match_blender_window(
            context.window_manager,
            native,
            source_window,
            state.get("source_native"),
        )
    if window is None:
        return None

    scale_x = float(window.width) / max(1.0, float(native["width"]))
    scale_y = float(window.height) / max(1.0, float(native["height"]))
    window_x = (cursor_x - native["left"]) * scale_x
    window_y = (native["bottom"] - cursor_y) * scale_y
    for area in window.screen.areas:
        if area.type != 'VIEW_3D':
            continue
        if not (
                area.x <= window_x < area.x + area.width
                and area.y <= window_y < area.y + area.height):
            continue
        for region in area.regions:
            if region.type != 'WINDOW':
                continue
            if not (
                    region.x <= window_x < region.x + region.width
                    and region.y <= window_y < region.y + region.height):
                continue
            return {
                "window": window,
                "screen": window.screen,
                "area": area,
                "region": region,
                "space": area.spaces.active,
                "region_x": float(window_x - region.x),
                "region_y": float(window_y - region.y),
            }
    return None


def _event_window_coordinate_candidates(context, state, event):
    """Yield Blender-window coordinates for a modal pointer event.

    Blender already supplies reliable window-relative coordinates when the
    browser and drop target are split areas in one window.  On macOS and X11
    it can also keep sending out-of-window coordinates while a button is held;
    translating those through ``Window.x/y`` provides a best-effort bridge to
    another Blender window without using platform APIs.  Both common window-Y
    conventions are tried because GHOST exposes platform-native placement.
    """

    try:
        mouse_x = float(event.mouse_x)
        mouse_y = float(event.mouse_y)
    except (AttributeError, TypeError, ValueError):
        return
    if not (math.isfinite(mouse_x) and math.isfinite(mouse_y)):
        return

    source_window = state.get("source_window") or context.window
    if source_window is None:
        return

    yielded = set()

    def emit(window, window_x, window_y):
        try:
            pointer = int(window.as_pointer())
            key = (pointer, round(window_x, 4), round(window_y, 4))
        except (AttributeError, ReferenceError, TypeError, ValueError):
            return None
        if key in yielded:
            return None
        yielded.add(key)
        return window, float(window_x), float(window_y)

    direct = emit(source_window, mouse_x, mouse_y)
    if direct is not None:
        yield direct

    try:
        source_x = float(source_window.x)
        source_y = float(source_window.y)
        source_height = float(source_window.height)
        windows = tuple(context.window_manager.windows)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return

    global_x = source_x + mouse_x
    global_y_bottom = source_y + mouse_y
    global_y_top = source_y + source_height - mouse_y
    for window in windows:
        if window == source_window:
            continue
        try:
            window_x = global_x - float(window.x)
            candidates_y = (
                global_y_bottom - float(window.y),
                float(window.height) - (global_y_top - float(window.y)),
            )
            width = float(window.width)
            height = float(window.height)
        except (AttributeError, ReferenceError, TypeError, ValueError):
            continue
        for window_y in candidates_y:
            if not (0.0 <= window_x < width and 0.0 <= window_y < height):
                continue
            candidate = emit(window, window_x, window_y)
            if candidate is not None:
                yield candidate


def _view3d_region_at_event(context, state, event):
    """Find a 3D Viewport under a Blender modal event without Win32 APIs."""

    for window, window_x, window_y in _event_window_coordinate_candidates(
            context, state, event):
        for area in window.screen.areas:
            if area.type != 'VIEW_3D' or not (
                    area.x <= window_x < area.x + area.width
                    and area.y <= window_y < area.y + area.height):
                continue
            for region in area.regions:
                if region.type != 'WINDOW' or not (
                        region.x <= window_x < region.x + region.width
                        and region.y <= window_y < region.y + region.height):
                    continue
                return {
                    "window": window,
                    "screen": window.screen,
                    "area": area,
                    "region": region,
                    "space": area.spaces.active,
                    "region_x": float(window_x - region.x),
                    "region_y": float(window_y - region.y),
                }
    return None


def _ray_plane_intersection(region, region_3d, coordinate, plane_point, normal):
    origin = view3d_utils.region_2d_to_origin_3d(
        region, region_3d, coordinate)
    direction = view3d_utils.region_2d_to_vector_3d(
        region, region_3d, coordinate).normalized()
    denominator = direction.dot(normal)
    if abs(denominator) <= 1.0e-8:
        return None
    distance = (plane_point - origin).dot(normal) / denominator
    if distance <= 1.0e-7:
        return None
    return origin + direction * distance


def _asset_drop_placement(context, target):
    window = target["window"]
    area = target["area"]
    region = target["region"]
    space = target["space"]
    coordinate = (target["region_x"], target["region_y"])
    try:
        with context.temp_override(
                window=window, screen=window.screen,
                area=area, region=region):
            region_3d = space.region_3d
            origin = view3d_utils.region_2d_to_origin_3d(
                region, region_3d, coordinate)
            direction = view3d_utils.region_2d_to_vector_3d(
                region, region_3d, coordinate).normalized()
            scene = bpy.context.scene
            depsgraph = bpy.context.evaluated_depsgraph_get()
            hit, location, normal, hit_face, hit_object, _matrix = scene.ray_cast(
                depsgraph,
                origin,
                direction,
                distance=max(1.0, float(space.clip_end)),
            )
            if hit:
                location = Vector(location)
                normal = Vector(normal).normalized()
            else:
                normal = Vector((0.0, 0.0, 1.0))
                location = _ray_plane_intersection(
                    region,
                    region_3d,
                    coordinate,
                    Vector((0.0, 0.0, 0.0)),
                    normal,
                )
                if location is None:
                    location = Vector(region_3d.view_location)
                    location.z = 0.0

            pixel_radius = 88.0 * max(
                0.75, float(context.preferences.system.ui_scale))
            samples = []
            for offset in ((pixel_radius, 0.0), (0.0, pixel_radius)):
                sample = _ray_plane_intersection(
                    region,
                    region_3d,
                    (coordinate[0] + offset[0],
                     coordinate[1] + offset[1]),
                    location,
                    normal,
                )
                if sample is not None:
                    value = (sample - location).length
                    if math.isfinite(value) and value > 1.0e-8:
                        samples.append(value)
            view_distance = max(1.0e-6, (origin - location).length)
            radius = min(samples) if samples else view_distance * 0.06
            radius = max(view_distance * 1.0e-4, radius)
            radius = min(view_distance * 0.5, radius)
    except (AttributeError, ReferenceError, RuntimeError, ValueError):
        return None

    target.update({
        "location": location,
        "normal": normal,
        "radius": float(radius),
        "window_pointer": window.as_pointer(),
        "area_pointer": area.as_pointer(),
        "region_pointer": region.as_pointer(),
        "mouse_region": coordinate,
        "hit_object_name": (
            str(getattr(
                getattr(hit_object, "original", hit_object), "name", "") or "")
            if hit else ""
        ),
        "hit_face_index": int(hit_face) if hit else -1,
    })
    return target


def _asset_drop_context_matches(state) -> bool:
    context = bpy.context
    try:
        return (
            context.window is not None
            and context.area is not None
            and context.region is not None
            and context.window.as_pointer() == state.get("window_pointer")
            and context.area.as_pointer() == state.get("area_pointer")
            and context.region.as_pointer() == state.get("region_pointer")
        )
    except (AttributeError, ReferenceError):
        return False


def _asset_drop_basis(normal):
    normal = Vector(normal).normalized()
    reference = (
        Vector((1.0, 0.0, 0.0))
        if abs(normal.z) > 0.92 else Vector((0.0, 0.0, 1.0))
    )
    tangent = normal.cross(reference).normalized()
    bitangent = normal.cross(tangent).normalized()
    return normal, tangent, bitangent


def _material_drop_target_info(target):
    """Return the object/slot text used by the material drag overlay."""

    object_name = str(target.get("hit_object_name", "") or "")
    if not object_name:
        return "", 0, ""
    try:
        obj = bpy.data.objects.get(object_name)
        slots = getattr(getattr(obj, "data", None), "materials", None)
        if obj is None or slots is None:
            return object_name, 0, ""
        slot_count = len(slots)
        if slot_count <= 0:
            return object_name, 1, ""
        index = min(
            max(0, int(getattr(obj, "active_material_index", 0))),
            slot_count - 1,
        )
        material = slots[index]
        return object_name, index + 1, str(
            getattr(material, "name", "") or "")
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return object_name, 0, ""


def _draw_asset_drop_grid():
    state = _asset_drop_state
    if not state or not state.get("target"):
        return
    target = state["target"]
    if not _asset_drop_context_matches(target):
        return
    try:
        # Materials use the same compact target marker as Blender's native
        # material drop, rather than the placement grid used for models.
        if state.get("asset_type") == "MAT":
            location = Vector(target["location"])
            radius = max(float(target["radius"]) * 0.34, 1.0e-5)
            normal, tangent, bitangent = _asset_drop_basis(target["normal"])
            center = location + normal * max(radius * 0.02, 1.0e-5)
            vertices = []
            colors = []
            segments = 48
            for index in range(segments):
                angle_a = math.tau * index / segments
                angle_b = math.tau * (index + 1) / segments
                vertices.extend((
                    center + tangent * (math.cos(angle_a) * radius)
                    + bitangent * (math.sin(angle_a) * radius),
                    center + tangent * (math.cos(angle_b) * radius)
                    + bitangent * (math.sin(angle_b) * radius),
                ))
                colors.extend(((0.92, 0.68, 0.32, 0.78),) * 2)
            shader = gpu.shader.from_builtin('POLYLINE_SMOOTH_COLOR')
            batch = batch_for_shader(
                shader, 'LINES', {"pos": vertices, "color": colors})
            gpu.state.blend_set('ALPHA')
            gpu.state.depth_test_set('LESS_EQUAL')
            gpu.state.line_width_set(2.0)
            shader.bind()
            shader.uniform_float(
                "viewportSize",
                (float(bpy.context.region.width),
                 float(bpy.context.region.height)),
            )
            shader.uniform_float("lineWidth", 2.0)
            batch.draw(shader)
            return
        location = Vector(target["location"])
        radius = float(target["radius"])
        normal, tangent, bitangent = _asset_drop_basis(target["normal"])
        center = location + normal * max(radius * 0.003, 1.0e-5)
        vertices = []
        colors = []
        divisions = 9
        spacing = radius / divisions
        for index in range(-divisions, divisions + 1):
            offset = index * spacing
            half_length = math.sqrt(max(0.0, radius * radius - offset * offset))
            strength = 0.22 + 0.38 * (1.0 - abs(offset) / radius)
            for axis, perpendicular in (
                    (tangent, bitangent), (bitangent, tangent)):
                midpoint = center + perpendicular * offset
                vertices.extend((
                    midpoint - axis * half_length,
                    midpoint,
                    midpoint,
                    midpoint + axis * half_length,
                ))
                colors.extend((
                    (0.78, 0.82, 0.86, 0.02),
                    (0.90, 0.93, 0.96, strength),
                    (0.90, 0.93, 0.96, strength),
                    (0.78, 0.82, 0.86, 0.02),
                ))

        circle_segments = 64
        for index in range(circle_segments):
            angle_a = math.tau * index / circle_segments
            angle_b = math.tau * (index + 1) / circle_segments
            vertices.extend((
                center + tangent * (math.cos(angle_a) * radius)
                + bitangent * (math.sin(angle_a) * radius),
                center + tangent * (math.cos(angle_b) * radius)
                + bitangent * (math.sin(angle_b) * radius),
            ))
            colors.extend(((0.9, 0.93, 0.96, 0.14),) * 2)

        shader = gpu.shader.from_builtin('POLYLINE_SMOOTH_COLOR')
        batch = batch_for_shader(
            shader, 'LINES', {"pos": vertices, "color": colors})
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.line_width_set(1.0)
        shader.bind()
        shader.uniform_float(
            "viewportSize",
            (float(bpy.context.region.width),
             float(bpy.context.region.height)),
        )
        shader.uniform_float("lineWidth", 1.0)
        batch.draw(shader)
    except Exception:
        pass
    finally:
        try:
            gpu.state.line_width_set(1.0)
            gpu.state.depth_test_set('NONE')
            gpu.state.blend_set('NONE')
        except Exception:
            pass


def _draw_asset_drop_label():
    state = _asset_drop_state
    if not state or not state.get("target"):
        return
    target = state["target"]
    if not _asset_drop_context_matches(target):
        return
    try:
        scale = max(0.75, float(bpy.context.preferences.system.ui_scale))
        label = str(state.get("name") or Path(state["filepath"]).stem)
        font_size = max(10, round(13 * scale))
        lines = [label]
        if state.get("asset_type") == "MAT":
            object_name, slot_number, old_material = (
                _material_drop_target_info(target))
            if object_name:
                replacement = old_material or _("new slot")
                lines[0] = _("Drop %(asset)s on %(object)s (slot %(slot)d, replacing %(material)s)") % {
                    "asset": label, "object": object_name,
                    "slot": slot_number or 1, "material": replacement}
                lines.append(f"◉  {label}")
        blf.size(0, font_size)
        line_gap = max(4.0 * scale, font_size * 0.32)
        widths = [blf.dimensions(0, line)[0] for line in lines]
        text_width = max(widths) if widths else 0.0
        text_height = len(lines) * font_size + (len(lines) - 1) * line_gap
        mouse_x, mouse_y = target["mouse_region"]
        x = min(
            max(8.0, mouse_x + 16.0 * scale),
            max(8.0, bpy.context.region.width - text_width - 20.0 * scale),
        )
        y = min(
            max(8.0, mouse_y + 10.0 * scale),
            max(8.0, bpy.context.region.height - text_height - 16.0 * scale),
        )
        gpu.state.blend_set('ALPHA')
        _browser_draw_rect(
            x - 7.0 * scale,
            y - 5.0 * scale,
            text_width + 14.0 * scale,
            text_height + 10.0 * scale,
            (0.035, 0.04, 0.05, 0.80),
        )
        for index, line in enumerate(lines):
            _browser_draw_text(
                line, x, y + (len(lines) - index - 1) * (font_size + line_gap),
                font_size,
                (0.95, 0.96, 0.98, 1.0),
                max_width=max(80.0, bpy.context.region.width - x - 16.0 * scale),
            )
    except Exception:
        pass
    finally:
        try:
            gpu.state.blend_set('NONE')
        except Exception:
            pass


def _tag_all_view3d_areas():
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
    except (AttributeError, ReferenceError, RuntimeError):
        pass


def _ensure_asset_drop_handlers():
    global _asset_drop_view_handle, _asset_drop_pixel_handle
    if _asset_drop_view_handle is None:
        _asset_drop_view_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_asset_drop_grid, (), 'WINDOW', 'POST_VIEW')
    if _asset_drop_pixel_handle is None:
        _asset_drop_pixel_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_asset_drop_label, (), 'WINDOW', 'POST_PIXEL')


def _clear_asset_drop():
    global _asset_drop_state
    global _asset_drop_view_handle, _asset_drop_pixel_handle
    _asset_drop_state = None
    if _asset_drop_view_handle is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(
                _asset_drop_view_handle, 'WINDOW')
        except (ReferenceError, RuntimeError, ValueError):
            pass
        _asset_drop_view_handle = None
    if _asset_drop_pixel_handle is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(
                _asset_drop_pixel_handle, 'WINDOW')
        except (ReferenceError, RuntimeError, ValueError):
            pass
        _asset_drop_pixel_handle = None
    _tag_all_view3d_areas()


def _begin_asset_drag(context, item, owner) -> bool:
    global _asset_drop_state
    filepath = Path(item.filepath)
    if not filepath.is_file():
        return False
    native_cursor = _native_cursor_state()
    native_windows = _native_process_windows()
    source_native = None
    source_hwnd = 0
    if native_cursor is not None:
        source_native = _native_source_window(
            context.window, native_cursor[0], native_cursor[1],
            native_windows,
        )
        if source_native is not None:
            source_hwnd = source_native["hwnd"]
    _asset_drop_state = {
        "owner": id(owner),
        "filepath": str(filepath),
        "image_search_root": str(
            getattr(item, "root_path", "") or filepath.parent),
        "name": item.name or filepath.stem,
        "asset_type": str(getattr(item, "asset_type", "") or "").upper(),
        "material_index": int(getattr(item, "material_index", -1)),
        "source_window": context.window,
        "source_window_pointer": context.window.as_pointer(),
        "source_native": source_native,
        "source_hwnd": source_hwnd,
        "target": None,
    }
    _ensure_asset_drop_handlers()
    try:
        context.window.cursor_modal_set('CROSSHAIR')
        _asset_drop_state["cursor_modal"] = True
    except (AttributeError, ReferenceError, RuntimeError):
        _asset_drop_state["cursor_modal"] = False
    _update_asset_drag(context)
    return True


def _update_asset_drag(context, event=None) -> bool:
    state = _asset_drop_state
    if state is None:
        return False
    native_cursor = _native_cursor_state()
    target = (
        _view3d_region_at_native_cursor(
            context, state, native_cursor[0], native_cursor[1])
        if native_cursor is not None else None
    )
    if target is None and event is not None:
        target = _view3d_region_at_event(context, state, event)
    if target is None and event is None:
        # A timer has no portable pointer coordinates.  Retain the most recent
        # MOUSEMOVE target on macOS/Linux instead of erasing a valid preview.
        _tag_all_view3d_areas()
        return state.get("target") is not None
    resolved_target = (
        _asset_drop_placement(context, target)
        if target is not None else None
    )
    # A material must land on renderable geometry.  Model assets retain the
    # former ground-plane placement fallback when the ray misses.
    if (
            resolved_target is not None
            and state.get("asset_type") == "MAT"
            and not resolved_target.get("hit_object_name")):
        resolved_target = None
    state["target"] = resolved_target
    _tag_all_view3d_areas()
    return state["target"] is not None


def _finish_asset_drag(context, owner, import_asset=False) -> str:
    owner._asset_drop_error = ""
    state = _asset_drop_state
    if state is None or state.get("owner") != id(owner):
        return "NONE"
    target = state.get("target")
    filepath = state.get("filepath", "")
    source_window = state.get("source_window")
    if state.get("cursor_modal") and source_window is not None:
        try:
            source_window.cursor_modal_restore()
        except (AttributeError, ReferenceError, RuntimeError):
            pass
    _clear_asset_drop()
    if not import_asset:
        return "CANCELLED"
    if not target:
        return "NO_TARGET"
    try:
        with context.temp_override(
                window=target["window"], screen=target["screen"],
                area=target["area"], region=target["region"]):
            result = bpy.ops.max_asset.drop_import(
                'EXEC_DEFAULT',
                filepath=filepath,
                image_search_root=str(
                    state.get("image_search_root", "") or ""),
                location=tuple(target["location"]),
                target_object_name=str(
                    target.get("hit_object_name", "") or ""),
                material_index=int(state.get("material_index", -1)),
            )
    except (ReferenceError, RuntimeError, ValueError, TypeError) as exc:
        owner._asset_drop_error = str(exc)
        traceback.print_exc()
        return "FAILED"
    return "IMPORTED" if 'CANCELLED' not in result else "FAILED"


class MAX_PG_asset_path(bpy.types.PropertyGroup):
    path: StringProperty(
        name="Asset Path",
        subtype='DIR_PATH',
        update=_asset_path_native_setting_updated,
    )
    enabled: BoolProperty(
        name="Enabled",
        default=True,
        update=_asset_path_native_setting_updated,
    )
    recursive: BoolProperty(
        name="Subfolders",
        description="Include assets inside subfolders",
        default=True,
        update=_asset_path_native_setting_updated,
    )
    use_native_asset_library: BoolProperty(
        name="Add to Blender Asset Browser",
        description=(
            "Register this MAX asset folder as a library in Blender's "
            "native Asset Browser"
        ),
        default=True,
        update=_asset_path_native_setting_updated,
    )
    native_asset_library_name: StringProperty(
        name="Asset Browser Name",
        description=(
            "Name shown for this path in Blender's native Asset Browser"
        ),
        default="",
        update=_asset_path_native_setting_updated,
    )
    native_library_last_name: StringProperty(
        default="",
        options={'HIDDEN'},
    )
    native_library_last_path: StringProperty(
        default="",
        subtype='DIR_PATH',
        options={'HIDDEN'},
    )


class MAX_PG_asset_entry(bpy.types.PropertyGroup):
    filepath: StringProperty(
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    root_path: StringProperty(
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    relative_path: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    asset_type: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_index: IntProperty(
        default=-1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_guid: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_class: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    preview_path: StringProperty(
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    preview_icon: IntProperty(
        default=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    file_size: IntProperty(
        default=0,
        min=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    virtual_index: IntProperty(
        default=-1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )


class MAX_UL_asset_paths(bpy.types.UIList):
    bl_idname = "MAX_UL_asset_paths"

    def draw_item(
            self, context, layout, data, item, icon, active_data,
            active_property, index, flt_flag):
        del context, data, icon, active_data, active_property, index, flt_flag
        row = layout.row(align=True)
        content = row.row(align=True)
        content.active = bool(item.enabled)
        path = str(item.path or "")
        label = Path(path.rstrip("/\\")).name if path else "Asset Path"
        content.label(text=label or path, icon='ASSET_MANAGER', translate=False)
        row.prop(item, "enabled", text="")


class MAX_UL_assets(bpy.types.UIList):
    bl_idname = "MAX_UL_assets"

    def draw_item(
            self, context, layout, data, item, icon, active_data,
            active_property, index, flt_flag):
        del context, data, icon, active_data, active_property, index, flt_flag
        layout.alignment = 'CENTER'
        preview_icon = _item_preview_icon(item)
        if preview_icon:
            layout.label(text=item.name, icon_value=preview_icon, translate=False)
        else:
            layout.label(text=item.name, icon='FILE_3D', translate=False)

    def filter_items(self, context, data, property_name):
        entries = getattr(data, property_name)
        visible = frozenset(_visible_asset_indices(
            context.window_manager, context))
        if len(visible) == len(entries):
            return [], []
        flags = [
            self.bitflag_filter_item if index in visible else 0
            for index, _item in enumerate(entries)
        ]
        return flags, []


def _asset_preview_size_updated(_preferences, context) -> None:
    """Resize cards while retaining the asset anchored at the viewport top."""

    try:
        window_manager = (context or bpy.context).window_manager
        surface = _browser_surface_instance
        if _browser_surface_is_alive(surface):
            surface._preserve_preview_anchor(window_manager)
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    _tag_asset_browser_redraw()


def _asset_category_setting_updated(_preferences, context) -> None:
    global _asset_category_enum_cache_key, _asset_category_reset_in_progress
    _asset_category_reset_in_progress = True
    try:
        window_manager = (context or bpy.context).window_manager
        if hasattr(window_manager, "max_asset_category_filter"):
            try:
                window_manager.max_asset_category_filter = 'ALL'
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
        if hasattr(window_manager, "max_asset_category_page"):
            window_manager.max_asset_category_page = 0
        _asset_category_enum_cache_key = None
        _asset_category_tree_rows_cache.clear()
        _asset_search_updated(window_manager, context)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        _asset_category_enum_cache_key = None
        pass
    finally:
        _asset_category_reset_in_progress = False
    _tag_asset_browser_redraw()


class MAX_AP_preferences(bpy.types.AddonPreferences):
    bl_idname = ADDON_ID

    use_background_import: BoolProperty(
        name="Use Background Import",
        description=(
            "Import MAX files in a separate Blender process so the current "
            "window remains responsive"
        ),
        default=True,
    )
    show_import_options: BoolProperty(
        name="Show Import Options",
        description=(
            "Show the Include and Transform options before importing an "
            "asset whose file path is already known; when disabled, use "
            "the settings below immediately"
        ),
        default=False,
    )
    show_viewport_n_panel: BoolProperty(
        name="Viewport N-panel",
        description=(
            "Show MAX import and asset controls in the 3D Viewport sidebar"
        ),
        default=True,
    )
    native_asset_auto_switch: BoolProperty(
        name="Blender Asset Library",
        description=(
            "Automatically replace a native Asset Browser area with Max "
            "Asset when a synchronized Max Asset library path is selected"
        ),
        default=True,
    )
    temporary_directory: StringProperty(
        name="Temporary Files",
        description=(
            "Folder used for the conversion cache, archive extraction, and "
            "background-import work files; leave empty to use Blender's "
            "temporary folder"
        ),
        subtype='DIR_PATH',
        default="",
    )
    cleanup_temporary_files: BoolProperty(
        name="Delete Temporary Files After Import",
        description=(
            "Embed archive images and IES profiles, then remove this import's "
            "extracted and background work files after it completes"
        ),
        default=True,
    )
    show_settings: BoolProperty(
        name="Setting",
        default=True,
    )
    show_import_settings: BoolProperty(
        name="Import Settings",
        default=True,
    )
    show_asset_paths: BoolProperty(
        name="MAX Asset Paths",
        default=True,
    )
    import_use_auto_unit: BoolProperty(
        name="Auto Unit",
        description="Read the MAX system unit and convert to Blender meters",
        default=True,
    )
    import_scale_objects: FloatProperty(
        name="Scale",
        description="Additional scale after automatic MAX unit conversion",
        min=0.0,
        max=10000.0,
        soft_min=0.0,
        soft_max=10000.0,
        default=1.0,
    )
    import_use_image_search: BoolProperty(
        name="Image Search",
        description="Search subdirectories for associated images",
        default=True,
    )
    import_object_filter: EnumProperty(
        name="Object Filter",
        options={'ENUM_FLAG'},
        items=(
            ('MATERIAL', "Material", "", 'MATERIAL_DATA', 0x1),
            ('UV', "UV Maps", "", 'UV_DATA', 0x2),
            ('PRIMITIVE', "Primitive", "", 'CUBE', 0x4),
            ('EMPTY', "Empty", "", 'EMPTY_AXIS', 0x8),
            ('ARMATURE', "Armature", "", 'ARMATURE_DATA', 0x10),
            ('LIGHT', "Lights", "", 'LIGHT_DATA', 0x20),
            ('CAMERA', "Cameras", "", 'CAMERA_DATA', 0x40),
        ),
        description="Object types to import",
        default=DEFAULT_OBJECT_FILTER,
    )
    import_use_collection: BoolProperty(
        name="Collection",
        description="Create a source-named collection for imported objects",
        default=False,
    )
    import_rename_shader_nodes: BoolProperty(
        name="Rename Shader Nodes",
        description=(
            "Replace Blender's native Shader Node names with MAX material "
            "and map names; disable this to keep Blender's original node names"
        ),
        default=True,
    )
    import_use_apply_matrix: BoolProperty(
        name="Apply Matrix",
        description="Use the MAX matrices to transform imported objects",
        default=True,
    )
    import_preserve_original_quad_topology: BoolProperty(
        name="Preserve Original Quad Topology",
        description=(
            "Keep the original 3ds Max polygon and quad boundaries whenever "
            "the source mesh stores them"
        ),
        default=False,
    )
    import_preserve_original_gamma_2_2: BoolProperty(
        name="Preserve Original Gamma 2.2",
        description=(
            "Keep an explicitly authored MAX Bitmap Input Gamma 2.2 in "
            "Cycles and Eevee; disable to use Blender's normal sRGB image "
            "decoding"
        ),
        default=False,
    )
    import_material_mode: EnumProperty(
        name="Repeated Material Import",
        description=(
            "Choose whether importing the same MAT entry reuses its existing "
            "Blender material or creates another material datablock"
        ),
        items=(
            ('REUSE', "Reuse Same Material",
             "Reuse the material imported from the same MAT file and entry"),
            ('NEW', "Create New Material",
             "Always create a separate Blender material datablock"),
        ),
        default='REUSE',
    )
    import_smooth_angle: FloatProperty(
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
    import_axis_forward: EnumProperty(
        name="Forward",
        items=AXIS_ITEMS,
        default='Y',
    )
    import_axis_up: EnumProperty(
        name="Up",
        items=AXIS_ITEMS,
        default='Z',
    )
    import_place_at_cursor: BoolProperty(
        name="Place at 3D Cursor",
        description=(
            "Offset imported top-level objects so the MAX scene origin is "
            "placed at the 3D Cursor"
        ),
        default=False,
    )
    asset_paths: CollectionProperty(type=MAX_PG_asset_path)
    asset_path_index: IntProperty(default=0, min=0)
    categorize_asset_subfolders: BoolProperty(
        name="Classify by Subfolders",
        description=(
            "Use folders below each MAX asset path as browser categories"
        ),
        default=True,
        update=_asset_category_setting_updated,
    )
    max_assets: IntProperty(
        name="Legacy Maximum Assets",
        description="Deprecated compatibility value; asset scans are unlimited",
        default=0,
        min=0,
        max=200000,
        options={'HIDDEN'},
    )
    asset_preview_size: IntProperty(
        name="MAX Asset Preview Size",
        description="Thumbnail card size in the embedded MAX Asset Browser",
        default=_ASSET_PREVIEW_DEFAULT_SIZE,
        min=24,
        max=360,
        soft_min=24,
        soft_max=280,
        update=_asset_preview_size_updated,
    )
    asset_preview_size_schema: IntProperty(
        default=0,
        min=0,
        options={'HIDDEN'},
    )
    texture_preview_size: IntProperty(
        name="Texture Preview Size",
        description="Thumbnail card size in the full-window archive texture browser",
        default=190,
        min=96,
        max=360,
        soft_min=120,
        soft_max=280,
    )

    def _draw_collapsible_header(
            self, layout, label, expanded, operator_id):
        box = layout.box()
        icon = 'TRIA_DOWN' if expanded else 'TRIA_RIGHT'
        row = box.row(align=True)
        row.scale_y = 1.15
        row.operator(
            operator_id,
            text=label,
            translate=False,
            icon=icon,
            emboss=False,
        )
        return box

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        header = layout.box()
        header.label(text=ADDON_DISPLAY_NAME, icon='PLUGIN')
        header.label(text=_(
            "Default settings used by every MAX import entry point."), translate=False)

        box = self._draw_collapsible_header(
            layout,
            _("Setting"),
            self.show_settings,
            MAX_OT_preferences_toggle_settings.bl_idname,
        )
        if self.show_settings:
            section = box.column(align=True)
            section.prop(self, "use_background_import")
            section.prop(self, "show_import_options")
            section.prop(self, "import_place_at_cursor")
            section.prop(self, "show_viewport_n_panel")
            section.prop(self, "native_asset_auto_switch")
            section.separator()
            section.prop(self, "temporary_directory")
            section.prop(self, "cleanup_temporary_files")

        box = self._draw_collapsible_header(
            layout,
            _("Import Settings"),
            self.show_import_settings,
            MAX_OT_preferences_toggle_import.bl_idname,
        )
        if self.show_import_settings:
            section = box.column(align=True)
            section.label(text=_("Include"), translate=False, icon='OUTLINER_OB_GROUP_INSTANCE')
            section.prop(self, "import_use_image_search")
            section.prop(self, "import_object_filter")
            section.prop(self, "import_use_collection")

            box.separator()
            section = box.column(align=True)
            section.label(text=_("Shader Nodes"), translate=False, icon='MATERIAL')
            section.prop(self, "import_material_mode")
            section.prop(self, "import_rename_shader_nodes")
            section.prop(self, "import_preserve_original_gamma_2_2")

            box.separator()
            section = box.column(align=True)
            section.label(text=_("Transform"), translate=False, icon='ORIENTATION_GLOBAL')
            section.prop(self, "import_use_auto_unit")
            section.prop(self, "import_scale_objects")
            section.prop(self, "import_use_apply_matrix")
            section.prop(self, "import_preserve_original_quad_topology")
            section.prop(self, "import_smooth_angle")
            section.prop(self, "import_axis_forward")
            section.prop(self, "import_axis_up")

        box = layout.box()
        header = box.row(align=True)
        header.scale_y = 1.15
        header.operator(
            MAX_OT_preferences_toggle_paths.bl_idname,
            text=_("MAX Asset Paths"), translate=False,
            icon='TRIA_DOWN' if self.show_asset_paths else 'TRIA_RIGHT',
            emboss=False,
        )
        header.label(text=str(len(self.asset_paths)), icon='ASSET_MANAGER')

        if self.show_asset_paths:
            box.prop(self, "categorize_asset_subfolders")
            row = box.row()
            row.template_list(
                MAX_UL_asset_paths.bl_idname,
                "",
                self,
                "asset_paths",
                self,
                "asset_path_index",
                rows=5,
            )
            controls = row.column(align=True)
            controls.operator(
                MAX_OT_asset_path_add.bl_idname,
                text="",
                icon='ADD',
            )
            controls.operator(
                MAX_OT_asset_path_remove.bl_idname,
                text="",
                icon='REMOVE',
            )
            if self.asset_paths:
                index = min(self.asset_path_index, len(self.asset_paths) - 1)
                move_up = controls.row(align=True)
                move_up.enabled = index > 0
                operator = move_up.operator(
                    MAX_OT_asset_path_move.bl_idname,
                    text="",
                    icon='TRIA_UP',
                )
                operator.direction = 'UP'
                move_down = controls.row(align=True)
                move_down.enabled = index < len(self.asset_paths) - 1
                operator = move_down.operator(
                    MAX_OT_asset_path_move.bl_idname,
                    text="",
                    icon='TRIA_DOWN',
                )
                operator.direction = 'DOWN'

            if self.asset_paths:
                index = min(self.asset_path_index, len(self.asset_paths) - 1)
                active = self.asset_paths[index]
                details = box.box()
                details.prop(active, "path", text=_("Path"), translate=False)
                settings = details.row(align=True)
                settings.prop(
                    active,
                    "recursive",
                    text=_("Include Subfolders"), translate=False,
                )
                settings.operator(
                    MAX_OT_asset_path_open.bl_idname,
                    text=_("Open Path"), translate=False,
                    icon='FILEBROWSER',
                )
                native_settings = details.box()
                native_settings.label(
                    text=_("Blender Asset Browser"), translate=False,
                    icon='ASSET_MANAGER',
                )
                native_settings.prop(active, "use_native_asset_library")
                name_row = native_settings.row()
                name_row.enabled = bool(active.use_native_asset_library)
                name_row.prop(
                    active,
                    "native_asset_library_name",
                    text=_("Library Name"), translate=False,
                )

            actions = box.grid_flow(
                columns=2,
                even_columns=True,
                even_rows=True,
                align=True,
            )
            actions.scale_y = 1.2
            refresh = actions.operator(
                MAX_OT_asset_scan.bl_idname,
                text=_("Refresh Assets"), translate=False,
                icon='FILE_REFRESH',
            )
            refresh.refresh_index = True
            actions.operator(
                MAX_OT_native_asset_library_sync.bl_idname,
                text=_("Save"), translate=False,
                icon='FILE_TICK')

        if sys.platform.casefold().startswith("win"):
            from . import shell_open

            explorer = layout.box()
            explorer.label(
                text=_("Windows Explorer"), translate=False, icon='FILEBROWSER')
            action = explorer.row(align=True)
            action.scale_y = 1.4
            if shell_open.windows_shell_integration_installed():
                action.operator(
                    shell_open.MAX_OT_windows_shell_remove.bl_idname,
                    text=_("Remove Windows Right-click Menu"), translate=False,
                    icon='X',
                )
            else:
                action.operator(
                    shell_open.MAX_OT_windows_shell_install.bl_idname,
                    text=_("Install Windows Right-click Menu"), translate=False,
                    icon='ADD',
                )


class MAX_OT_preferences_toggle_settings(bpy.types.Operator):
    bl_idname = "max.preferences_toggle_settings"
    bl_label = "Toggle MAX Settings"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        preferences = _preferences(context)
        if preferences is None:
            return {'CANCELLED'}
        preferences.show_settings = not preferences.show_settings
        return {'FINISHED'}


class MAX_OT_preferences_toggle_import(bpy.types.Operator):
    bl_idname = "max.preferences_toggle_import"
    bl_label = "Toggle MAX Import Settings"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        preferences = _preferences(context)
        if preferences is None:
            return {'CANCELLED'}
        preferences.show_import_settings = not preferences.show_import_settings
        return {'FINISHED'}


class MAX_OT_preferences_toggle_paths(bpy.types.Operator):
    bl_idname = "max.preferences_toggle_paths"
    bl_label = "Toggle MAX Asset Paths"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        preferences = _preferences(context)
        if preferences is None:
            return {'CANCELLED'}
        preferences.show_asset_paths = not preferences.show_asset_paths
        return {'FINISHED'}


class MAX_OT_asset_path_add(bpy.types.Operator):
    bl_idname = "max_asset.path_add"
    bl_label = "Add Asset Path"
    bl_description = "Add a folder to the 3DsMax Asset Browser"

    directory: StringProperty(subtype='DIR_PATH')

    def invoke(self, context, event):
        del event
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        preferences = _preferences(context)
        directory = Path(self.directory).expanduser()
        if preferences is None or not directory.is_dir():
            self.report({'ERROR'}, _("Choose an existing asset folder"))
            return {'CANCELLED'}
        resolved = str(directory.resolve())
        for index, item in enumerate(preferences.asset_paths):
            if os.path.normcase(os.path.abspath(item.path)) == os.path.normcase(
                    resolved):
                item.enabled = True
                preferences.asset_path_index = index
                _mark_asset_scan_dirty(context)
                return {'FINISHED'}
        item = preferences.asset_paths.add()
        item.path = resolved
        item.enabled = True
        item.recursive = True
        preferences.asset_path_index = len(preferences.asset_paths) - 1
        _mark_asset_scan_dirty(context)
        return {'FINISHED'}


class MAX_OT_asset_path_remove(bpy.types.Operator):
    bl_idname = "max_asset.path_remove"
    bl_label = "Remove Asset Path"
    bl_description = "Remove the selected folder from the asset browser"

    @classmethod
    def poll(cls, context):
        preferences = _preferences(context)
        return bool(preferences and preferences.asset_paths)

    def execute(self, context):
        preferences = _preferences(context)
        index = min(
            preferences.asset_path_index,
            len(preferences.asset_paths) - 1,
        )
        _remove_native_library_for_path(
            preferences.asset_paths[index], context)
        preferences.asset_paths.remove(index)
        preferences.asset_path_index = max(
            0, min(index, len(preferences.asset_paths) - 1))
        _mark_asset_scan_dirty(context)
        return {'FINISHED'}


class MAX_OT_asset_path_move(bpy.types.Operator):
    bl_idname = "max_asset.path_move"
    bl_label = "Move Asset Path"
    bl_description = "Change the scan and menu order of the selected path"
    bl_options = {'INTERNAL'}

    direction: EnumProperty(
        items=(('UP', "Up", ""), ('DOWN', "Down", "")),
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    @classmethod
    def poll(cls, context):
        preferences = _preferences(context)
        return bool(preferences and len(preferences.asset_paths) > 1)

    def execute(self, context):
        preferences = _preferences(context)
        index = min(
            preferences.asset_path_index,
            len(preferences.asset_paths) - 1,
        )
        destination = index + (-1 if self.direction == 'UP' else 1)
        if destination < 0 or destination >= len(preferences.asset_paths):
            return {'CANCELLED'}
        preferences.asset_paths.move(index, destination)
        preferences.asset_path_index = destination
        sync_native_asset_libraries(context)
        return {'FINISHED'}


class MAX_OT_asset_path_open(bpy.types.Operator):
    bl_idname = "max_asset.path_open"
    bl_label = "Open Asset Path"
    bl_description = "Open the selected MAX asset folder in Explorer"

    @classmethod
    def poll(cls, context):
        preferences = _preferences(context)
        if not preferences or not preferences.asset_paths:
            return False
        index = min(
            preferences.asset_path_index,
            len(preferences.asset_paths) - 1,
        )
        return Path(preferences.asset_paths[index].path).is_dir()

    def execute(self, context):
        preferences = _preferences(context)
        index = min(
            preferences.asset_path_index,
            len(preferences.asset_paths) - 1,
        )
        try:
            _open_directory_in_file_manager(
                preferences.asset_paths[index].path)
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


def _mark_asset_scan_dirty(context=None) -> None:
    """Mark the asset index stale until a browser surface requests it."""

    global _asset_scan_dirty
    _asset_scan_dirty = True
    try:
        window_manager = (context or bpy.context).window_manager
        window_manager.max_asset_scan_status = "Open Max Asset to update"
    except (AttributeError, ReferenceError, RuntimeError):
        pass


def _configured_asset_scan_roots(context=None):
    """Return enabled asset roots without touching the filesystem."""

    preferences = _preferences(context or bpy.context)
    if preferences is None:
        return []
    return [
        (item.path, item.recursive)
        for item in preferences.asset_paths
        if item.enabled and item.path
    ]


def _asset_scan_is_active() -> bool:
    return bool(
        _asset_scan_apply_state is not None
        or (_asset_scan_future is not None and not _asset_scan_future.done())
    )


_MATERIAL_MANIFEST_CACHE_SCHEMA = "maxasset-material-manifest-v1"


def _material_manifest_cache_path(record, index_path: str) -> Path:
    payload = "\0".join((
        _MATERIAL_MANIFEST_CACHE_SCHEMA,
        os.path.normcase(os.path.abspath(str(record.filepath))),
        str(max(0, int(record.file_size))),
        str(max(0, int(record.modified_ns))),
    ))
    digest = hashlib.sha256(
        payload.encode("utf-8", "surrogatepass")).hexdigest()
    return Path(index_path).parent / "material-manifests" / (digest + ".json")


def _load_material_manifest(record, index_path: str):
    cache_path = _material_manifest_cache_path(record, index_path)
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if (payload.get("schema") != _MATERIAL_MANIFEST_CACHE_SCHEMA
                or not isinstance(payload.get("materials"), list)):
            return None
        return tuple(payload["materials"])
    except (AttributeError, OSError, UnicodeError, json.JSONDecodeError,
            TypeError, ValueError):
        return None


def _save_material_manifest(record, index_path: str, materials) -> None:
    destination = _material_manifest_cache_path(record, index_path)
    temporary = destination.with_name(
        f".{destination.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps({
            "schema": _MATERIAL_MANIFEST_CACHE_SCHEMA,
            "materials": list(materials),
        }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, destination)
    except (OSError, TypeError, ValueError):
        pass
    finally:
        try:
            temporary.unlink()
        except (FileNotFoundError, OSError):
            pass


def _material_manifests_for_records(
        records, index_path: str, blender_binary: str, addon_root: str):
    """Load or generate one bounded batch of MAT entry manifests."""

    records_by_key = {
        os.path.normcase(os.path.abspath(str(record.filepath))): record
        for record in records
        if record.filepath.suffix.casefold() == ".mat"
    }
    if not records_by_key:
        return {}
    manifests = {}
    missing = []
    for key, record in records_by_key.items():
        materials = _load_material_manifest(record, index_path)
        if materials is None:
            missing.append(record)
        else:
            manifests[key] = materials

    if missing and blender_binary:
        cache_root = Path(index_path).parent / "material-manifests"
        token = f"{os.getpid()}-{time.time_ns()}"
        job = cache_root / (token + ".job.json")
        output = cache_root / (token + ".result.json")
        try:
            cache_root.mkdir(parents=True, exist_ok=True)
            job.write_text(json.dumps(
                [str(record.filepath) for record in missing],
                ensure_ascii=False,
            ), encoding="utf-8")
            worker = Path(addon_root) / "MaxAsset" / "material_manifest_worker.py"
            command = [
                str(blender_binary), "--background", "--factory-startup",
                "--disable-autoexec", "--python", str(worker), "--",
                "--addon-root", str(addon_root), "--job", str(job),
                "--output", str(output),
            ]
            creation_flags = (
                int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if os.name == "nt" else 0)
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=900,
                check=False,
                creationflags=creation_flags,
            )
            if completed.returncode == 0 and output.is_file():
                payload = json.loads(output.read_text(encoding="utf-8"))
                generated = payload.get("materials", {})
                if isinstance(generated, dict):
                    for key, values in generated.items():
                        normalized = os.path.normcase(os.path.abspath(key))
                        if normalized not in records_by_key \
                                or not isinstance(values, list):
                            continue
                        materials = tuple(values)
                        manifests[normalized] = materials
                        _save_material_manifest(
                            records_by_key[normalized], index_path, materials)
        except (OSError, subprocess.SubprocessError, UnicodeError,
                json.JSONDecodeError, TypeError, ValueError):
            pass
        finally:
            for path in (job, output):
                try:
                    path.unlink()
                except (FileNotFoundError, OSError):
                    pass

    return manifests


def _expand_material_library_index(
        result, index_path: str, blender_binary: str, addon_root: str):
    """Compatibility expansion for callers still holding a small snapshot."""

    manifests = _material_manifests_for_records(
        result.assets, index_path, blender_binary, addon_root)
    return asset_index.expand_material_library_records(result, manifests)


def _expand_material_library_database(
        index_path: str, blender_binary: str, addon_root: str,
        *, cancelled=None):
    """Expand MAT libraries in fixed batches without loading the index."""

    after_filepath = ""
    expanded = 0
    while True:
        if cancelled is not None and cancelled():
            raise asset_index.AssetIndexCancelled(
                "Material indexing superseded by a newer request")
        records = asset_index.query_material_library_page(
            index_path,
            limit=128,
            after_filepath=after_filepath,
        )
        if not records:
            break
        after_filepath = str(records[-1].filepath)
        manifests = _material_manifests_for_records(
            records, index_path, blender_binary, addon_root)
        if manifests:
            expanded += asset_index.expand_material_libraries_in_database(
                index_path, manifests, rebuild=False)
    if expanded:
        return asset_index.finalize_sqlite_index(index_path)
    return asset_index.load_index_summary(index_path)


def _asset_scan_worker(
        generation: int,
        roots,
        max_assets: int,
        index_path: str,
        use_cached_index: bool,
        blender_binary: str,
        addon_root: str,
        include_skp: bool = False,
) -> None:
    """Build a disk index and publish only its tiny summary to Blender."""

    try:
        if use_cached_index:
            cached = asset_index.load_index_summary(
                index_path, roots, max_assets, include_skp=include_skp)
            if cached is not None:
                _asset_scan_messages.put((
                    generation, "cached", cached, index_path, ""))
                return
        refresh_path = "%s.refresh-%s-%s.sqlite3" % (
            index_path, os.getpid(), time.time_ns())
        summary = asset_index.build_sqlite_index(
            refresh_path, roots, max_assets=max_assets,
            include_skp=include_skp,
            cancelled=lambda: generation != _asset_scan_generation,
            previous_index=(index_path if Path(index_path).is_file() else None))
        expanded_summary = _expand_material_library_database(
            refresh_path, blender_binary, addon_root,
            cancelled=lambda: generation != _asset_scan_generation)
        if expanded_summary is not None:
            summary = expanded_summary
        os.replace(refresh_path, index_path)
        _asset_scan_messages.put((
            generation, "fresh", summary, index_path, ""))
    except Exception as exc:
        _asset_scan_messages.put((
            generation, "error", None, index_path,
            f"{type(exc).__name__}: {exc}"))
    finally:
        try:
            Path(locals().get("refresh_path", "")).unlink()
        except (FileNotFoundError, OSError, TypeError, ValueError):
            pass


def _start_asset_scan_apply(
        generation: int,
        stage: str,
        result: asset_index.AssetIndexSummary,
        index_path: str,
        force_preview_reload: bool,
) -> None:
    """Activate a database snapshot and materialize only its first page."""

    global _asset_scan_apply_state, _asset_scan_dirty
    global _asset_thumbnail_cache_root, _asset_thumbnail_force_reload
    global _asset_database_path, _asset_database_summary
    global _asset_database_revision
    global _asset_selected_item, _asset_selected_global_index
    try:
        window_manager = bpy.context.window_manager
        entries = window_manager.max_asset_entries
    except (AttributeError, ReferenceError, RuntimeError):
        return
    previous_category_id = str(getattr(
        window_manager, "max_asset_category_filter", 'ALL'))
    previous_category_value = _asset_category_lookup.get(previous_category_id)
    previous_compact_mode = _asset_catalog_compact_mode()
    thumbnail_generation = _begin_embedded_preview_scan()
    del thumbnail_generation
    cache_root = _browser_thumbnail_cache_root()
    _asset_thumbnail_cache_root = cache_root
    _asset_thumbnail_force_reload = bool(force_preview_reload)
    _schedule_thumbnail_cache_prune(cache_root)
    entries.clear()
    _reset_asset_scan_caches()
    if previous_category_id != 'ALL' and previous_category_value is not None:
        _remember_asset_category(
            previous_category_id,
            previous_category_value[0],
            previous_category_value[1],
            window_manager,
        )
    elif previous_category_id != 'ALL':
        window_manager.max_asset_category_filter = 'ALL'
    _reset_previews()
    _asset_database_path = str(index_path)
    _asset_database_summary = result
    _asset_database_revision += 1
    if (
            _asset_summary_uses_compact_catalog(result)
            and not previous_compact_mode):
        _asset_category_expanded.clear()
        _asset_category_seen_nodes.clear()
    _asset_selected_item = None
    _asset_selected_global_index = -1
    window_manager.max_asset_active_index = 0
    window_manager.max_asset_browser_page = 0
    window_manager.max_asset_category_page = 0
    _asset_scan_dirty = False
    _set_asset_scan_summary_status(window_manager, result)
    _asset_scan_apply_state = None
    _tag_asset_browser_redraw()


def _append_scanned_asset(state, record, index: int) -> None:
    window_manager = bpy.context.window_manager
    item = window_manager.max_asset_entries.add()
    item.name = record.display_name
    item.filepath = str(record.filepath)
    item.root_path = str(record.root)
    item.relative_path = record.relative_path
    item.asset_type = record.asset_type
    item.material_index = int(getattr(record, "material_index", -1))
    item.material_guid = str(getattr(record, "material_guid", "") or "")
    item.material_class = str(getattr(record, "material_class", "") or "")
    item.file_size = min(record.file_size, 2_147_483_647)
    search_key = (
        f"{item.name} {item.relative_path} {item.asset_type}".casefold())
    if len(_asset_search_keys) == index:
        _asset_search_keys.append(search_key)
    elif 0 <= index < len(_asset_search_keys):
        _asset_search_keys[index] = search_key

    # A Blender Material Preview generated on an earlier selection is a fixed
    # Max Asset preview.  Restore it immediately on later scans/openings; the
    # fingerprint in its filename changes automatically when the MAT changes.
    if (
            record.preview_path is None
            and record.filepath.suffix.casefold() == ".mat"):
        generated_preview = _material_preview_output_path(
            Path(record.filepath), item.material_index)
        if generated_preview.is_file():
            item.preview_path = str(generated_preview)
            item.preview_icon = 0
        else:
            # Native Material Preview pays a one-time ~20 second GPU/editor
            # initialization cost.  Start that work as soon as a MAT card is
            # discovered, while the foreground browser remains interactive.
            state["needs_material_preview_server"] = True

    if (
            record.preview_path is not None
            or record.filepath.suffix.casefold() in {
                ".max", ".mat", ".zip", ".maxzip", ".7z", ".rar", ".skp"}):
        source_key = _asset_record_key(record)
        _asset_thumbnail_records[source_key] = record

    previous_key = state["previous_key"]
    if previous_key and _asset_item_key(item) == previous_key:
        window_manager.max_asset_active_index = index


def _finish_asset_scan_apply(state) -> None:
    global _asset_scan_apply_state, _asset_scan_dirty
    try:
        context = bpy.context
        window_manager = context.window_manager
    except (AttributeError, ReferenceError, RuntimeError):
        _asset_scan_apply_state = None
        return
    result = state["result"]
    # Thumbnail paths are resolved lazily by the visible custom-browser rows.
    # No image or embedded MAX preview is touched merely because it was found.
    _invalidate_visible_asset_cache()
    valid_filters = {
        item[0] for item in _asset_root_filter_items(window_manager, context)
    }
    if window_manager.max_asset_root_filter not in valid_filters:
        window_manager.max_asset_root_filter = 'ALL'
    _asset_root_filter_updated(window_manager, context)
    if state["stage"] != "cached":
        _asset_scan_dirty = False
    _set_asset_scan_summary_status(window_manager, result)
    _asset_scan_apply_state = None
    _tag_asset_browser_redraw()


def _asset_scan_poll():
    """Activate completed SQLite snapshots without materializing all rows."""

    global _asset_scan_apply_state, _asset_scan_future
    newest = None
    while True:
        try:
            message = _asset_scan_messages.get_nowait()
        except queue.Empty:
            break
        generation, stage, result, index_path, error = message
        if generation != _asset_scan_generation:
            continue
        # A fresh scan supersedes a partially applied saved snapshot.
        if newest is None or stage in {"fresh", "error"}:
            newest = (generation, stage, result, index_path, error)
    if newest is not None:
        generation, stage, result, index_path, error = newest
        if stage == "error":
            try:
                _set_browser_status(bpy.context.window_manager, "max_asset_scan_status",
                                    ("Asset scan failed: %s", (str(error),)))
            except (AttributeError, ReferenceError, RuntimeError):
                pass
            _asset_scan_apply_state = None
        elif result is not None:
            force_reload = bool(getattr(
                _asset_scan_future, "maxasset_force_preview_reload", False))
            _start_asset_scan_apply(
                generation, stage, result, index_path, force_reload)

    future_running = bool(
        _asset_scan_future is not None
        and not _asset_scan_future.done())
    if future_running:
        return 0.05
    _asset_scan_future = None
    return None


def _begin_asset_scan(
        roots,
        max_assets: int,
        *,
        force_preview_reload: bool = False,
        refresh_index: bool = False,
) -> int:
    global _asset_scan_executor, _asset_scan_future
    global _asset_scan_generation, _asset_scan_apply_state
    global _asset_scan_include_skp
    _asset_scan_include_skp = skp_integration.available()
    _asset_scan_generation += 1
    generation = _asset_scan_generation
    _asset_scan_apply_state = None
    if _asset_scan_future is not None:
        _asset_scan_future.cancel()
    if _asset_scan_executor is None:
        _asset_scan_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="MaxAssetIndex",
        )
    index_path = asset_index.persistent_index_cache_path(
        _asset_index_cache_root(), roots, max_assets,
        include_skp=_asset_scan_include_skp)
    _asset_scan_future = _asset_scan_executor.submit(
        _asset_scan_worker,
        generation,
        tuple(roots),
        int(max_assets),
        str(index_path),
        not (refresh_index or force_preview_reload),
        str(bpy.app.binary_path),
        str(Path(__file__).resolve().parent.parent),
        _asset_scan_include_skp,
    )
    # Future objects are ordinary Python values; this metadata is read only by
    # the main-thread timer and never touches Blender RNA in the worker.
    _asset_scan_future.maxasset_force_preview_reload = bool(
        force_preview_reload)
    if not bpy.app.timers.is_registered(_asset_scan_poll):
        bpy.app.timers.register(
            _asset_scan_poll,
            first_interval=0.01,
            persistent=True,
        )
    return generation


def _stop_asset_scan() -> None:
    global _asset_scan_executor, _asset_scan_future
    global _asset_scan_generation, _asset_scan_apply_state
    _asset_scan_generation += 1
    _asset_scan_apply_state = None
    if bpy.app.timers.is_registered(_asset_scan_poll):
        bpy.app.timers.unregister(_asset_scan_poll)
    if _asset_scan_future is not None:
        _asset_scan_future.cancel()
        _asset_scan_future = None
    if _asset_scan_executor is not None:
        try:
            _asset_scan_executor.shutdown(wait=False, cancel_futures=True)
        except (RuntimeError, TypeError):
            pass
        _asset_scan_executor = None


class MAX_OT_asset_scan(bpy.types.Operator):
    bl_idname = "max_asset.scan"
    bl_label = "Refresh 3DsMax Assets"
    bl_description = "Scan all enabled asset paths"

    force_preview_reload: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    refresh_index: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        preferences = _preferences(context)
        if preferences is None:
            self.report(
                {'ERROR'},
                _("%s preferences are unavailable") % ADDON_DISPLAY_NAME)
            return {'CANCELLED'}
        sync_native_asset_libraries(context)
        roots = _configured_asset_scan_roots(context)
        if not roots:
            _stop_asset_scan()
            _begin_embedded_preview_scan()
            context.window_manager.max_asset_entries.clear()
            _clear_asset_database_state()
            _reset_asset_scan_caches()
            _reset_previews()
            context.window_manager.max_asset_root_filter = 'ALL'
            _asset_root_filter_updated(context.window_manager, context)
            context.window_manager.max_asset_scan_status = "No asset paths"
            self.report(
                {'INFO'},
                _("Add an asset path in Add-on Preferences"),
            )
            return {'FINISHED'}
        if _asset_scan_dirty:
            # A path was added, removed, enabled, or edited.  Reset any old
            # per-library filter before activating the new database so the
            # freshly added path cannot be hidden behind the previous root.
            context.window_manager.max_asset_root_filter = 'ALL'
            context.window_manager.max_asset_category_filter = 'ALL'
            _reset_asset_browser_scroll(context.window_manager)
        context.window_manager.max_asset_scan_status = "Scanning assets…"
        _cancel_virtual_page_preloads(clear_cache=False)
        _begin_asset_scan(
            roots,
            asset_index.DEFAULT_MAX_ASSETS,
            force_preview_reload=self.force_preview_reload,
            refresh_index=self.refresh_index,
        )
        self.report({'INFO'}, _("Asset scan started in the background"))
        return {'FINISHED'}


class MAX_OT_asset_drop_material(bpy.types.Operator):
    """Import a MAT asset, then make only its slot assignment undoable."""

    bl_idname = "max_asset.drop_material"
    bl_label = "Drop MAX Material"
    bl_description = "Import and assign a MAX material to the drop target"
    bl_options = {'INTERNAL'}

    filepath: StringProperty(
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    target_object_name: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    image_search_root: StringProperty(
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_index: IntProperty(
        default=-1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        filepath = Path(self.filepath)
        if not filepath.is_file() or filepath.suffix.casefold() != ".mat":
            self.report({'ERROR'}, _("The dropped MAX material is unavailable"))
            return {'CANCELLED'}

        # Material creation must exist on both sides of the assignment undo
        # boundary.  Undoing creation of a complete V-Ray graph while a mesh
        # still points at its material can make Blender decode a Mesh ID link
        # to a material absent from the older memfile (mesh_foreach_id /
        # BLO_read_from_memfile).  Import first, snapshot that stable material,
        # then snapshot only the Mesh.materials slot change.
        from . import assign_material_asset, import_max

        image_search_root = Path(
            self.image_search_root or filepath.parent)
        if not image_search_root.is_dir():
            image_search_root = filepath.parent
        try:
            preserve_original_gamma_2_2 = bool(
                import_defaults(context).get(
                    "preserve_original_gamma_2_2", False))
            material_import_mode = str(
                import_defaults(context).get(
                    "material_import_mode", 'REUSE'))
            materials = import_max.import_mat_library(
                str(filepath),
                image_search_root=str(image_search_root),
                use_image_search=True,
                rename_shader_nodes=True,
                preserve_original_gamma_2_2=(
                    preserve_original_gamma_2_2),
                reuse_existing_materials=(
                    material_import_mode != 'NEW'),
                material_indices=(
                    (int(self.material_index),)
                    if int(self.material_index) >= 0 else None),
            )
            target = bpy.data.objects.get(str(self.target_object_name or ""))
            if not materials or target is None:
                self.report(
                    {'ERROR'},
                    _("The drop target cannot receive materials"),
                )
                return {'CANCELLED'}
            if not bpy.app.background:
                try:
                    if bpy.ops.ed.undo_push.poll():
                        bpy.ops.ed.undo_push(
                            message=_("Load MAX Material"))
                except (AttributeError, RuntimeError, TypeError):
                    pass
            if not assign_material_asset(target, materials[0]):
                self.report(
                    {'ERROR'},
                    _("The drop target cannot receive materials"),
                )
                return {'CANCELLED'}
            if not bpy.app.background:
                try:
                    if bpy.ops.ed.undo_push.poll():
                        bpy.ops.ed.undo_push(
                            message=_("Assign MAX Material"))
                except (AttributeError, RuntimeError, TypeError):
                    pass
        except Exception as exc:
            traceback.print_exc()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class MAX_OT_asset_drop_import(bpy.types.Operator):
    """Import a browser asset at a resolved 3D Viewport drop point."""

    bl_idname = "max_asset.drop_import"
    bl_label = "Drop MAX Asset"
    bl_description = "Import a MAX asset at the viewport drop location"
    bl_options = {'INTERNAL'}

    filepath: StringProperty(
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    location: FloatVectorProperty(
        subtype='TRANSLATION',
        size=3,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    target_object_name: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    image_search_root: StringProperty(
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_index: IntProperty(
        default=-1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        filepath = Path(self.filepath)
        suffix = filepath.suffix.casefold()
        if (
                not filepath.is_file()
                or suffix not in asset_index.supported_asset_extensions(
                    include_skp=skp_integration.available(context))):
            self.report(
                {'ERROR'},
                _("The dropped MAX asset is unavailable"),
            )
            return {'CANCELLED'}

        placement = tuple(float(value) for value in self.location)
        if suffix == ".skp":
            return _import_skp_asset(filepath, context, self, location=placement)
        if suffix == ".mat":
            # The dedicated operator creates a stable pre-assignment memfile
            # after loading the material, then a post-assignment memfile.  This
            # deliberately keeps the imported material datablock while Ctrl+Z
            # restores only the target object's previous material slot.
            result = bpy.ops.max_asset.drop_material(
                'EXEC_DEFAULT',
                filepath=str(filepath),
                image_search_root=str(
                    self.image_search_root or filepath.parent),
                target_object_name=str(self.target_object_name or ""),
                material_index=int(self.material_index),
            )
        elif suffix == ".max":
            result = bpy.ops.import_scene.max(
                'INVOKE_DEFAULT',
                filepath=str(filepath),
                image_search_root=str(filepath.parent),
                place_at_cursor=True,
                use_placement_location=True,
                placement_location=placement,
            )
        else:
            result = bpy.ops.import_scene.max_zip(
                'EXEC_DEFAULT',
                filepath=str(filepath),
                use_placement_location=True,
                placement_location=placement,
                target_object_name=str(self.target_object_name or ""),
            )
        return {'CANCELLED'} if 'CANCELLED' in result else {'FINISHED'}


class MAX_OT_asset_bake_all_previews(bpy.types.Operator):
    bl_idname = "max_asset.bake_all_previews"
    bl_label = "Bake/Rebake All Preview Images"
    bl_description = (
        "Regenerate and persist Blender Material Preview images for every "
        "material asset")
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        if _asset_database_ready():
            return bool(_asset_database_summary.asset_count)
        try:
            return any(
                str(getattr(item, "asset_type", "") or "").upper() == "MAT"
                for item in context.window_manager.max_asset_entries)
        except (AttributeError, ReferenceError, RuntimeError):
            return False

    def execute(self, context):
        global _asset_thumbnail_cache_root
        global _bulk_material_preview_completed, _bulk_material_preview_failed
        global _bulk_material_preview_total
        if _bulk_material_preview_jobs:
            self.report({'INFO'}, _("Material previews are already baking"))
            return {'FINISHED'}
        _asset_thumbnail_cache_root = (
            _asset_thumbnail_cache_root or _browser_thumbnail_cache_root())
        queued = 0
        if _asset_database_ready():
            item_pages = (
                tuple(_VirtualAssetItem(record) for record in records)
                for records in asset_index.iter_asset_pages(
                    _asset_database_path, page_size=512)
            )
        else:
            item_pages = (tuple(context.window_manager.max_asset_entries),)
        for page_items in item_pages:
            for item in page_items:
                if str(getattr(
                        item, "asset_type", "") or "").upper() != "MAT":
                    continue
                filepath = Path(str(getattr(item, "filepath", "") or ""))
                if not filepath.is_file():
                    continue
                key = _asset_item_key(item)
                if not key or key in _selected_material_render_keys:
                    continue
                material_index = int(getattr(item, "material_index", -1))
                output = _material_preview_output_path(
                    filepath, material_index)
                try:
                    output.unlink(missing_ok=True)
                except OSError:
                    continue
                _discard_preview_icon(str(output))
                _safe_invalidate_browser_image(
                    _browser_surface_instance, str(output))
                process, request, error = _queue_material_preview_request(
                    filepath, output, key, material_index)
                if process is None or request is None:
                    continue
                _selected_material_render_keys.add(key)
                _material_preview_processes[key] = process
                _bulk_material_preview_jobs[key] = {
                    "process": process,
                    "request": request,
                    "error": error,
                    "output": output,
                }
                queued += 1

        _bulk_material_preview_completed = 0
        _bulk_material_preview_failed = 0
        _bulk_material_preview_total = queued
        if queued:
            _set_browser_status(context.window_manager, "max_asset_preview_bake_status",
                                ("Baking previews %d/%d", (0, queued)))
            if not _register_owned_timer(
                    _poll_bulk_material_previews, first_interval=0.10):
                self.report({'ERROR'}, _("Could not start preview monitor"))
                return {'CANCELLED'}
            self.report(
                {'INFO'}, _("Queued %d material previews") % queued)
        else:
            context.window_manager.max_asset_preview_bake_status = (
                "No material previews were queued")
            self.report({'INFO'}, _("No material previews were queued"))
        _tag_asset_browser_redraw()
        return {'FINISHED'}


class MAX_OT_asset_rebake_selected_preview(bpy.types.Operator):
    bl_idname = "max_asset.rebake_selected_preview"
    bl_label = "Rebake Selected Preview Image"
    bl_description = "Regenerate the selected material asset preview"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        item = _active_asset(context)
        return bool(
            item
            and str(getattr(item, "asset_type", "") or "").upper() == "MAT"
            and Path(str(getattr(item, "filepath", "") or "")).is_file())

    def execute(self, context):
        item = _active_asset(context)
        key = _asset_item_key(item)
        if key in _selected_material_render_keys:
            self.report({'INFO'}, _("This preview is already baking"))
            return {'FINISHED'}
        _schedule_selected_material_render(item, force=True)
        self.report({'INFO'}, _("Baking selected material preview"))
        return {'FINISHED'}


class MAX_OT_asset_delete_baked_preview(bpy.types.Operator):
    bl_idname = "max_asset.delete_baked_preview"
    bl_label = "Delete Baked Image"
    bl_description = "Delete the selected material's generated preview image"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        item = _active_asset(context)
        if item is None or str(getattr(
                item, "asset_type", "") or "").upper() != "MAT":
            return False
        filepath = Path(str(getattr(item, "filepath", "") or ""))
        if not filepath.is_file() or _asset_item_key(item) in \
                _selected_material_render_keys:
            return False
        current = str(getattr(item, "preview_path", "") or "")
        output = (
            Path(current) if _is_generated_material_preview(current)
            else _material_preview_output_path(
                filepath, int(getattr(item, "material_index", -1))))
        return output.is_file()

    def execute(self, context):
        item = _active_asset(context)
        filepath = Path(str(getattr(item, "filepath", "") or ""))
        current = str(getattr(item, "preview_path", "") or "")
        output = (
            Path(current) if _is_generated_material_preview(current)
            else _material_preview_output_path(
                filepath, int(getattr(item, "material_index", -1))))
        try:
            output.unlink(missing_ok=True)
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        _restore_item_after_preview_delete(context, item, output)
        context.window_manager.max_asset_preview_bake_status = (
            "Deleted selected baked preview")
        self.report({'INFO'}, _("Deleted selected baked preview"))
        return {'FINISHED'}


class MAX_OT_asset_delete_all_baked_previews(bpy.types.Operator):
    bl_idname = "max_asset.delete_all_baked_previews"
    bl_label = "Delete All Baked Images"
    bl_description = "Delete every generated material preview image"
    bl_options = {'REGISTER'}

    confirm_delete: BoolProperty(
        name="I understand this deletes every baked preview",
        default=False,
    )

    def invoke(self, context, event):
        del event
        self.confirm_delete = False
        return context.window_manager.invoke_props_dialog(
            self, width=430, title=_("Delete All Baked Images"),
            confirm_text=_("Delete All Baked Images"), translate=False)

    def draw(self, context):
        del context
        layout = self.layout
        layout.label(
            text=_("Delete all MaxAsset-generated preview images?"), translate=False,
            icon='ERROR')
        layout.label(text=_("Original material and sidecar images are kept."), translate=False)
        layout.prop(self, "confirm_delete", text=_("I understand this deletes every baked preview"), translate=False)

    def execute(self, context):
        if not self.confirm_delete:
            self.report({'WARNING'}, _("Confirm deletion to continue"))
            return {'CANCELLED'}
        _stop_material_preview_processes()
        directory = _material_preview_cache_directory()
        removed = 0
        for path in tuple(directory.glob("*.png")):
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        live_items = list(context.window_manager.max_asset_entries)
        live_items.extend(
            context.window_manager.max_asset_history_entries)
        live_items.extend(_asset_virtual_items)
        if _asset_selected_item is not None:
            live_items.append(_asset_selected_item)
        seen_items = set()
        for item in live_items:
            if id(item) in seen_items:
                continue
            seen_items.add(id(item))
            if _is_generated_material_preview(
                    getattr(item, "preview_path", "")):
                _restore_item_after_preview_delete(
                    context, item, Path(str(item.preview_path)))
        _set_browser_status(context.window_manager, "max_asset_preview_bake_status",
                            ("Deleted %d baked previews", (removed,)))
        self.report(
            {'INFO'}, _("Deleted %d baked preview images") % removed)
        _tag_asset_browser_redraw()
        return {'FINISHED'}


def _import_skp_asset(filepath, context, operator, *, location=None):
    if not skp_integration.available(context):
        operator.report({'ERROR'}, _("Enable SKP Editor to import SketchUp assets"))
        return {'CANCELLED'}
    try:
        result = skp_integration.import_file(filepath, context, location=location)
    except (RuntimeError, ValueError, TypeError) as exc:
        operator.report({'ERROR'}, str(exc))
        return {'CANCELLED'}
    if 'CANCELLED' in result:
        return {'CANCELLED'}
    template = _active_asset(context)
    if (template is not None
            and _asset_filepath_key(template.filepath) != _asset_filepath_key(filepath)):
        template = None
    record_import_history(filepath, context, template=template)
    return {'FINISHED'}


class MAX_OT_asset_import(bpy.types.Operator):
    bl_idname = "max_asset.import_selected"
    bl_label = "Import Selected Asset"
    bl_description = "Import the selected MAX asset"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        item = _active_asset(context)
        return bool(item and Path(item.filepath).is_file())

    def execute(self, context):
        item = _active_asset(context)
        filepath = Path(item.filepath)
        suffix = filepath.suffix.casefold()
        if suffix == ".skp":
            return _import_skp_asset(filepath, context, self)
        if background_import_enabled(context):
            from .background_import import background_import_busy

            if background_import_busy():
                self.report(
                    {'WARNING'}, _("A background MAX import is already running"))
                return {'CANCELLED'}
        if suffix == ".mat":
            image_search_root = Path(
                getattr(item, "root_path", "") or filepath.parent)
            if not image_search_root.is_dir():
                image_search_root = filepath.parent
            result = bpy.ops.import_scene.max_material(
                'EXEC_DEFAULT',
                filepath=str(filepath),
                image_search_root=str(image_search_root),
                assign_to_active=False,
                material_index=int(getattr(item, "material_index", -1)),
            )
        elif suffix == ".max":
            # ImportMax decides whether to show its options from the shared
            # Add-on Preferences preset, then dispatches foreground/background.
            result = bpy.ops.import_scene.max(
                'INVOKE_DEFAULT',
                filepath=str(filepath),
                image_search_root=str(filepath.parent),
            )
        else:
            result = bpy.ops.import_scene.max_zip(
                'EXEC_DEFAULT',
                filepath=str(filepath),
            )
        return {'CANCELLED'} if 'CANCELLED' in result else {'FINISHED'}


class MAX_OT_asset_open_folder(bpy.types.Operator):
    bl_idname = "max_asset.open_folder"
    bl_label = "Show Asset in Explorer"
    bl_description = (
        "Open the containing folder and select the current asset in "
        "Windows Explorer"
    )

    @classmethod
    def poll(cls, context):
        item = _active_asset(context)
        return bool(item and Path(item.filepath).exists())

    def execute(self, context):
        filepath = Path(_active_asset(context).filepath).resolve()
        try:
            _reveal_in_file_manager(filepath)
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class MAX_OT_asset_open_preferences(bpy.types.Operator):
    bl_idname = "max_asset.open_preferences"
    bl_label = "Open Asset Path Settings"
    bl_description = (
        "Open and focus the MaxAsset preferences")

    def execute(self, context):
        # Set the target state first so the operator is deterministic even in
        # background/test sessions where Blender cannot create a Preferences
        # window. The native operator below remains the preferred UI path.
        context.preferences.active_section = 'ADDONS'
        context.preferences.view.show_addons_enabled_only = False
        window_manager = context.window_manager
        if hasattr(window_manager, "addon_filter"):
            window_manager.addon_filter = 'All'
        if hasattr(window_manager, "addon_search"):
            window_manager.addon_search = ADDON_DISPLAY_NAME
        try:
            import addon_utils
            addon_utils.modules(refresh=False)
            module = addon_utils.addons_fake_modules.get(ADDON_ID)
            if module is not None:
                addon_utils.module_bl_info(module)["show_expanded"] = True
        except (AttributeError, ImportError, KeyError, RuntimeError):
            pass

        if bpy.app.background:
            return {'FINISHED'}

        try:
            result = bpy.ops.preferences.addon_show(
                'EXEC_DEFAULT', module=ADDON_ID)
            if 'FINISHED' in result:
                return {'FINISHED'}
        except (AttributeError, RuntimeError, SystemError, TypeError, ValueError):
            pass

        # Compatibility fallback for Blender builds without addon_show. Keep
        # the same search/filter/expanded state instead of merely opening the
        # generic Add-ons page.
        try:
            if (
                    context.screen is None
                    or not any(
                        area.type == 'PREFERENCES'
                        for area in context.screen.areas)):
                bpy.ops.screen.userpref_show('INVOKE_DEFAULT')
        except (AttributeError, RuntimeError):
            self.report(
                {'ERROR'},
                _("Could not open %s preferences") % ADDON_DISPLAY_NAME)
            return {'CANCELLED'}
        return {'FINISHED'}


class MAX_OT_relink_missing_textures(bpy.types.Operator):
    """Importer-only command retained for the archive/import workflow."""

    bl_idname = "max.relink_missing_textures"
    bl_label = "Relink Missing MAX Textures"
    bl_description = (
        "Choose a folder and restore empty Image Texture nodes created for "
        "missing MAX bitmaps"
    )
    bl_options = {'REGISTER', 'UNDO'}

    directory: StringProperty(
        name="Texture Folder",
        subtype='DIR_PATH',
    )
    recursive: BoolProperty(
        name="Search Subfolders",
        default=True,
    )

    def invoke(self, context, event):
        del event
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        del context
        directory = Path(self.directory).expanduser()
        if not directory.is_dir():
            self.report({'ERROR'}, _("Choose an existing texture folder"))
            return {'CANCELLED'}

        from .material_graph import relink_missing_textures

        report = relink_missing_textures(directory, recursive=self.recursive)
        if report.missing_nodes == 0:
            self.report(
                {'INFO'},
                _("No missing MAX texture nodes were found"),
            )
        elif report.unresolved:
            self.report(
                {'WARNING'},
                _("Relinked %d; %d texture(s) remain missing")
                % (report.relinked, report.unresolved),
            )
        else:
            self.report(
                {'INFO'},
                _("Relinked %d missing texture(s)") % report.relinked)
        return {'FINISHED'}


class MAX_OT_restore_world_environment(bpy.types.Operator):
    """Restore the staged MAX world only after explicit confirmation"""

    bl_idname = "max.restore_world_environment"
    bl_label = "Restore MAX World Environment"
    bl_description = (
        "Replace this Scene's World with the environment saved in the most "
        "recently imported MAX file")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from .import_max import pending_world_environment
        return pending_world_environment(context.scene) is not None

    def invoke(self, context, event):
        del event
        return context.window_manager.invoke_props_dialog(self, width=430)

    def draw(self, context):
        from .import_max import pending_world_environment

        descriptor = pending_world_environment(context.scene) or {}
        layout = self.layout
        warning = layout.box()
        warning.alert = True
        warning.label(
            text=_("This will replace the current Scene World."), translate=False,
            icon='ERROR',
        )
        details = layout.column(align=True)
        source = str(descriptor.get('source_name') or '')
        details.label(
            text=source or _("Imported MAX environment"),
            icon='FILE_3D',
        )
        requested = str(descriptor.get('map_requested') or '')
        if requested:
            details.label(
                text=Path(requested.replace('\\', '/')).name,
                icon=(
                    'IMAGE_DATA'
                    if descriptor.get('image_name') else 'ERROR'),
            )
        else:
            details.label(
                text=_("Background and ambient colours"), translate=False,
                icon='WORLD',
            )
        layout.separator()
        layout.label(text=_("Press OK to restore the environment."), translate=False)

    def execute(self, context):
        from .import_max import restore_pending_world_environment

        try:
            world = restore_pending_world_environment(context.scene)
        except (AttributeError, OSError, RuntimeError, TypeError,
                ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report(
            {'INFO'}, _("Restored MAX world environment: %s") % world.name)
        return {'FINISHED'}


class MAX_OT_asset_browser_select(bpy.types.Operator):
    bl_idname = "max_asset.browser_select"
    bl_label = "Select MAX Asset"
    bl_description = "Select this asset without closing the browser"
    bl_options = {'INTERNAL'}

    index: IntProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        if _asset_database_ready():
            if self.index < 0:
                return {'CANCELLED'}
            _select_virtual_asset(context, self.index)
            return {'FINISHED'}
        if self.index < 0 or self.index >= len(
                context.window_manager.max_asset_entries):
            return {'CANCELLED'}
        _select_asset_index(context, self.index)
        return {'FINISHED'}


class MAX_OT_asset_sidebar_page(bpy.types.Operator):
    bl_idname = "max_asset.sidebar_page"
    bl_label = "Change Asset Page"
    bl_description = "Show the previous or next bounded asset page"
    bl_options = {'INTERNAL'}

    direction: IntProperty(
        default=1,
        min=-1,
        max=1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        global _asset_enum_cache, _asset_enum_cache_key
        window_manager = context.window_manager
        _indices, page, page_count, _total = _n_panel_asset_page(
            window_manager, context)
        target = min(max(0, page + int(self.direction)), page_count - 1)
        if target == page:
            return {'CANCELLED'}
        window_manager.max_asset_browser_page = target
        page_indices, _page, _count, _total = _n_panel_asset_page(
            window_manager, context)
        if page_indices:
            selected = int(window_manager.max_asset_active_index)
            if selected not in page_indices:
                selected = int(page_indices[0])
            _select_asset_index(context, selected)
        _asset_enum_cache = []
        _asset_enum_cache_key = None
        _tag_asset_browser_redraw()
        return {'FINISHED'}


class MAX_OT_asset_browser_set_root(bpy.types.Operator):
    bl_idname = "max_asset.browser_set_root"
    bl_label = "Set MAX Asset Path"
    bl_options = {'INTERNAL'}

    value: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        valid = {
            item[0] for item in _asset_root_filter_items(
                context.window_manager, context)
        }
        if self.value not in valid:
            return {'CANCELLED'}
        context.window_manager.max_asset_root_filter = self.value
        _reset_asset_browser_scroll(context.window_manager)
        return {'FINISHED'}


class MAX_MT_asset_browser_roots(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_roots"
    bl_label = "MAX Asset Path"

    def draw(self, context):
        layout = self.layout
        current = context.window_manager.max_asset_root_filter
        for identifier, label, _description, _index in (
                _asset_root_filter_items(context.window_manager, context)):
            operator = layout.operator(
                MAX_OT_asset_browser_set_root.bl_idname,
                text=_("All Asset Paths") if identifier == 'ALL' else label,
                translate=False,
                icon='CHECKMARK' if identifier == current else 'FILE_FOLDER',
            )
            operator.value = identifier


class MAX_OT_asset_browser_set_category(bpy.types.Operator):
    bl_idname = "max_asset.browser_set_category"
    bl_label = "Set MAX Asset Category"
    bl_options = {'INTERNAL'}

    value: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        if (
                self.value != 'ALL'
                and self.value not in _asset_category_lookup):
            return {'CANCELLED'}
        _expand_asset_category_ancestors(self.value)
        context.window_manager.max_asset_category_filter = self.value
        _reset_asset_browser_scroll(context.window_manager)
        return {'FINISHED'}


class MAX_OT_asset_browser_category_page(bpy.types.Operator):
    bl_idname = "max_asset.browser_category_page"
    bl_label = "Change MAX Asset Category Page"
    bl_options = {'INTERNAL'}

    direction: IntProperty(
        default=1,
        min=-1,
        max=1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        global _asset_category_enum_cache_key
        window_manager = context.window_manager
        _asset_category_filter_items(window_manager, context)
        page_count = max(
            1,
            (_asset_category_flat_total + _ASSET_CATEGORY_PAGE_SIZE - 1)
            // _ASSET_CATEGORY_PAGE_SIZE,
        )
        page = max(0, int(window_manager.max_asset_category_page))
        target = min(
            max(0, page + int(self.direction)), page_count - 1)
        if target == page:
            return {'CANCELLED'}
        window_manager.max_asset_category_page = target
        _asset_category_enum_cache_key = None
        bpy.ops.wm.call_menu(
            'INVOKE_DEFAULT', name=MAX_MT_asset_browser_categories.bl_idname)
        return {'FINISHED'}


class MAX_MT_asset_browser_categories(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_categories"
    bl_label = "MAX Asset Category"

    def draw(self, context):
        layout = self.layout
        window_manager = context.window_manager
        current = window_manager.max_asset_category_filter
        items = _asset_category_filter_items(window_manager, context)
        for identifier, label, _description, _index in items:
            operator = layout.operator(
                MAX_OT_asset_browser_set_category.bl_idname,
                text=_("All") if identifier == 'ALL' else label,
                translate=False,
                icon=('CHECKMARK' if identifier == current
                      else 'FILE_FOLDER'),
            )
            operator.value = identifier
        page_count = max(
            1,
            (_asset_category_flat_total + _ASSET_CATEGORY_PAGE_SIZE - 1)
            // _ASSET_CATEGORY_PAGE_SIZE,
        )
        if page_count > 1:
            layout.separator()
            row = layout.row(align=True)
            page = min(
                max(0, int(window_manager.max_asset_category_page)),
                page_count - 1)
            previous = row.operator(
                MAX_OT_asset_browser_category_page.bl_idname,
                text="", icon='TRIA_LEFT')
            previous.direction = -1
            row.label(text=f"{page + 1} / {page_count}")
            following = row.operator(
                MAX_OT_asset_browser_category_page.bl_idname,
                text="", icon='TRIA_RIGHT')
            following.direction = 1


class MAX_MT_asset_browser_material_mode(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_material_mode"
    bl_label = "Repeated Material Import"

    def draw(self, context):
        layout = self.layout
        preferences = _preferences(context)
        if preferences is None:
            return
        for identifier, label in (("REUSE", "Reuse Same Material"), ("NEW", "Create New Material")):
            operator = layout.operator(
                "wm.context_set_enum", text=_(label), translate=False,
                icon='CHECKMARK' if preferences.import_material_mode == identifier else 'NONE')
            operator.data_path = "preferences.addons[%r].preferences.import_material_mode" % ADDON_ID
            operator.value = identifier


class MAX_MT_asset_browser_import_settings(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_import_settings"
    bl_label = "Import Settings"

    def draw(self, context):
        layout = self.layout
        preferences = _preferences(context)
        if preferences is not None:
            layout.prop(
                preferences, "use_background_import",
                text=_("Background Import"), translate=False,
            )
            layout.prop(
                preferences, "import_place_at_cursor",
                text=_("Place at 3D Cursor"), translate=False,
            )
            layout.prop(
                preferences, "show_import_options",
                text=_("Show Import Options"), translate=False,
            )
            layout.prop(
                preferences, "import_preserve_original_quad_topology",
                text=_("Preserve Original Quad Topology"), translate=False,
            )
            layout.prop(
                preferences, "import_preserve_original_gamma_2_2",
                text=_("Preserve Original Gamma 2.2"), translate=False,
            )
            mode_label = (_("Create New Material") if preferences.import_material_mode == 'NEW'
                          else _("Reuse Same Material"))
            layout.menu(MAX_MT_asset_browser_material_mode.bl_idname,
                        text="%s: %s" % (_("Repeated Material Import"), mode_label), translate=False)
            layout.separator()
        layout.operator(
            MAX_OT_asset_import.bl_idname,
            text=_("Import Selected"), translate=False,
            icon='IMPORT',
        )
        layout.operator(
            MAX_OT_asset_open_folder.bl_idname,
            text=_("Show in Explorer"), translate=False,
            icon='FILE_FOLDER',
        )
        layout.separator()
        layout.operator(
            MAX_OT_asset_open_preferences.bl_idname,
            text=_("Importer Settings"), translate=False,
            icon='PREFERENCES',
        )


class MAX_MT_asset_browser_preview(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_preview"
    bl_label = "Preview Images"

    def draw(self, context):
        layout = self.layout
        layout.operator(
            MAX_OT_asset_bake_all_previews.bl_idname,
            text=_("Bake/Rebake All Preview Images"), translate=False,
            icon='RENDER_STILL',
        )
        layout.operator(
            MAX_OT_asset_rebake_selected_preview.bl_idname,
            text=_("Rebake Selected Preview Image"), translate=False,
            icon='FILE_REFRESH',
        )
        layout.separator()
        layout.operator(
            MAX_OT_asset_delete_baked_preview.bl_idname,
            text=_("Delete Baked Image"), translate=False,
            icon='TRASH',
        )
        layout.operator(
            MAX_OT_asset_delete_all_baked_previews.bl_idname,
            text=_("Delete All Baked Images"), translate=False,
            icon='TRASH',
        )
        preview_status = _browser_status_text(
            context.window_manager, "max_asset_preview_bake_status")
        if preview_status:
            layout.separator()
            layout.label(text=preview_status, icon='INFO', translate=False)


class MAX_MT_asset_browser_context(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_context"
    bl_label = "Max Asset"

    def draw(self, context):
        del context
        layout = self.layout
        layout.operator(
            MAX_OT_asset_import.bl_idname,
            text=_("Import Selected"), translate=False,
            icon='IMPORT',
        )
        layout.operator(
            MAX_OT_asset_open_folder.bl_idname,
            text=_("Show in Explorer"), translate=False,
            icon='FILE_FOLDER',
        )
        layout.separator()
        layout.operator(
            MAX_OT_asset_rebake_selected_preview.bl_idname,
            text=_("Bake/Rebake Preview Image"), translate=False,
            icon='RENDER_STILL',
        )
        layout.operator(
            MAX_OT_asset_delete_baked_preview.bl_idname,
            text=_("Delete Baked Image"), translate=False,
            icon='TRASH',
        )


class MAX_MT_asset_browser_view(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_view"
    bl_label = "View"

    def draw(self, context):
        layout = self.layout
        refresh = layout.operator(
            MAX_OT_asset_scan.bl_idname,
            text=_("Refresh Assets"), translate=False,
            icon='FILE_REFRESH',
        )
        refresh.refresh_index = True
        preferences = _preferences(context)
        if preferences is not None:
            layout.separator()
            layout.prop(
                preferences,
                "categorize_asset_subfolders",
                text=_("Classify by Subfolders"), translate=False,
            )
            layout.prop(
                preferences, "asset_preview_size",
                text=_("Thumbnail Size"), translate=False, slider=True,
            )


class MAX_MT_asset_browser_select_menu(bpy.types.Menu):
    bl_idname = "MAX_MT_asset_browser_select_menu"
    bl_label = "Select"

    def draw(self, context):
        layout = self.layout
        if _asset_database_ready():
            _items, total, _offset = _load_virtual_asset_window(
                context.window_manager, context, 0, 1)
            if not total:
                layout.label(text=_("No Assets"), translate=False, icon='INFO')
                return
            first = layout.operator(
                MAX_OT_asset_browser_select.bl_idname,
                text=_("First Asset"), translate=False,
            )
            first.index = 0
            last = layout.operator(
                MAX_OT_asset_browser_select.bl_idname,
                text=_("Last Asset"), translate=False,
            )
            last.index = total - 1
            return
        visible = _visible_asset_indices(context.window_manager, context)
        if not visible:
            layout.label(text=_("No Assets"), translate=False, icon='INFO')
            return
        first = layout.operator(
            MAX_OT_asset_browser_select.bl_idname,
            text=_("First Asset"), translate=False,
        )
        first.index = int(visible[0])
        last = layout.operator(
            MAX_OT_asset_browser_select.bl_idname,
            text=_("Last Asset"), translate=False,
        )
        last.index = int(visible[-1])


_BROWSER_COLORS = {
    # Blender Dark defaults are only fallbacks.  Every draw refreshes these
    # values from the user's current Blender theme.
    "background": (0.157, 0.157, 0.157, 1.0),
    "header": (0.188, 0.188, 0.188, 1.0),
    "panel": (0.188, 0.188, 0.188, 1.0),
    "field": (0.114, 0.114, 0.114, 1.0),
    "button": (0.329, 0.329, 0.329, 1.0),
    "hover": (0.380, 0.380, 0.380, 1.0),
    "card_hover": (0.205, 0.205, 0.205, 1.0),
    "selected": (0.278, 0.447, 0.702, 1.0),
    "border": (0.239, 0.239, 0.239, 1.0),
    "text": (0.902, 0.902, 0.902, 1.0),
    "text_selected": (1.0, 1.0, 1.0, 1.0),
    "muted": (0.600, 0.600, 0.600, 1.0),
    "disabled": (0.400, 0.400, 0.400, 1.0),
}
_BROWSER_UI_UNIT_Y = 20.0
_BROWSER_HEADER_HEIGHT = 26.0
_BROWSER_MENU_ACTIONS = frozenset({
    'IMPORT_SETTINGS', 'VIEW_MENU', 'SELECT_MENU', 'PREVIEW_MENU',
    'ROOT', 'CATEGORY',
})
# Blender 5.2 on Windows can return black when a GPUOffScreen created and
# populated from an Image Editor POST_PIXEL callback is sampled again by that
# same callback.  Keep the atlas on unaffected backends; use persistent small
# GPU image textures on this backend until Blender's nested-offscreen path is
# reliable.  Both paths consume the same fixed 128 px disk cache.
_BROWSER_GPU_ATLAS_SUPPORTED = not (
    sys.platform == 'win32' and bpy.app.version >= (5, 2, 0)
)
_browser_widget_roundness = 0.4
_browser_text_widget_roundness = 0.4
_browser_menu_item_roundness = 0.4
_browser_color_shader = None


def _browser_rgba(value, fallback):
    try:
        result = tuple(float(component) for component in value)
    except (TypeError, ValueError):
        return tuple(fallback)
    if len(result) == 3:
        result += (1.0,)
    if len(result) != 4:
        return tuple(fallback)
    return tuple(max(0.0, min(1.0, component)) for component in result)


def _browser_mix_color(first, second, amount):
    amount = max(0.0, min(1.0, float(amount)))
    return tuple(
        first[index] * (1.0 - amount) + second[index] * amount
        for index in range(4)
    )


def _browser_sync_theme(context=None):
    """Mirror Blender's active File Browser and widget theme colours."""

    global _browser_widget_roundness
    global _browser_text_widget_roundness
    global _browser_menu_item_roundness
    context = context or bpy.context
    try:
        theme = context.preferences.themes[0]
        space = theme.file_browser.space
        widgets = theme.user_interface
        regular = widgets.wcol_regular
        tool = widgets.wcol_tool
        text_widget = widgets.wcol_text
        box = widgets.wcol_box
        list_item = widgets.wcol_list_item

        # Preserve Blender theme alpha.  The custom browser is drawn over an
        # Image Editor; flattening translucent theme colours first discarded
        # their alpha and made transparent regions appear black.
        background = _browser_rgba(
            space.back, _BROWSER_COLORS["background"])
        header = _browser_rgba(
            space.header, _BROWSER_COLORS["header"])
        panel = _browser_rgba(
            box.inner, _BROWSER_COLORS["panel"])
        field = _browser_rgba(
            text_widget.inner, _BROWSER_COLORS["field"])
        button = _browser_rgba(
            tool.inner, _BROWSER_COLORS["button"])
        text = _browser_rgba(space.text, _BROWSER_COLORS["text"])
        selected = _browser_rgba(
            list_item.inner_sel, _BROWSER_COLORS["selected"])
        text_selected = _browser_rgba(
            list_item.text_sel, _BROWSER_COLORS["text_selected"])
        border = _browser_rgba(
            regular.outline, _BROWSER_COLORS["border"])
        _BROWSER_COLORS.update({
            "background": background,
            "header": header,
            "panel": panel,
            "field": field,
            "button": button,
            "hover": _browser_mix_color(button, text, 0.08),
            "card_hover": _browser_mix_color(background, text, 0.07),
            "selected": selected,
            "border": border,
            "text": text,
            "text_selected": text_selected,
            "muted": _browser_mix_color(text, background, 0.42),
            "disabled": _browser_mix_color(text, background, 0.72),
        })
        _browser_widget_roundness = max(
            0.0, min(1.0, float(tool.roundness)))
        _browser_text_widget_roundness = max(
            0.0, min(1.0, float(text_widget.roundness)))
        menu_item = getattr(widgets, "wcol_menu_item", regular)
        _browser_menu_item_roundness = max(
            0.0, min(1.0, float(menu_item.roundness)))
    except (
            AttributeError, IndexError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        pass
    return _BROWSER_COLORS


def _browser_draw_rect(x, y, width, height, color):
    global _browser_color_shader
    if width <= 0 or height <= 0:
        return
    if _browser_color_shader is None:
        _browser_color_shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(
        _browser_color_shader,
        'TRI_FAN',
        {"pos": (
            (x, y),
            (x + width, y),
            (x + width, y + height),
            (x, y + height),
        )},
    )
    _browser_color_shader.bind()
    _browser_color_shader.uniform_float("color", color)
    batch.draw(_browser_color_shader)


def _browser_draw_rounded_fill(
        x, y, width, height, radius, color, segments=6):
    """Draw one anti-jagged-friendly rounded rectangle as GPU triangles."""

    global _browser_color_shader
    if width <= 0 or height <= 0:
        return
    radius = max(0.0, min(float(radius), width * 0.5, height * 0.5))
    if radius <= 0.5:
        _browser_draw_rect(x, y, width, height, color)
        return
    if _browser_color_shader is None:
        _browser_color_shader = gpu.shader.from_builtin('UNIFORM_COLOR')

    corners = (
        (x + width - radius, y + radius, -math.pi * 0.5),
        (x + width - radius, y + height - radius, 0.0),
        (x + radius, y + height - radius, math.pi * 0.5),
        (x + radius, y + radius, math.pi),
    )
    perimeter = []
    segment_count = max(2, int(segments))
    for center_x, center_y, start_angle in corners:
        for step in range(segment_count + 1):
            angle = start_angle + (math.pi * 0.5 * step / segment_count)
            perimeter.append((
                center_x + math.cos(angle) * radius,
                center_y + math.sin(angle) * radius,
            ))
    center = (x + width * 0.5, y + height * 0.5)
    vertices = []
    for index, point in enumerate(perimeter):
        vertices.extend((
            center,
            point,
            perimeter[(index + 1) % len(perimeter)],
        ))
    batch = batch_for_shader(
        _browser_color_shader, 'TRIS', {"pos": vertices})
    _browser_color_shader.bind()
    _browser_color_shader.uniform_float("color", color)
    batch.draw(_browser_color_shader)


def _browser_draw_rounded_rect(
        x, y, width, height, color, *, radius=10.0,
        border_color=None, border_width=0.0):
    """Draw a compact rounded rectangle used by Blender-style widgets."""

    if width <= 0 or height <= 0:
        return
    radius = max(0.0, min(float(radius), width * 0.5, height * 0.5))
    border_width = max(0.0, min(
        float(border_width), width * 0.25, height * 0.25))
    if border_color is not None and border_width > 0.0:
        _browser_draw_rounded_fill(
            x, y, width, height, radius, border_color)
        inset = border_width
        _browser_draw_rounded_fill(
            x + inset, y + inset,
            width - inset * 2.0, height - inset * 2.0,
            max(0.0, radius - inset), color,
        )
        return
    _browser_draw_rounded_fill(x, y, width, height, radius, color)


def _browser_draw_widget(
        x, y, width, height, color, *, scale=1.0,
        border=True, border_color=None, roundness=None):
    """Draw one control using Blender's theme outline and roundness."""

    if roundness is None:
        roundness = _browser_widget_roundness
    roundness = max(0.0, min(1.0, float(roundness)))
    # Blender's widget corner radius is proportional to the shorter side.
    # With the default 0.4 roundness and a 20 px UI unit this is exactly 4 px.
    radius = roundness * min(width, height) * 0.5
    _browser_draw_rounded_rect(
        x, y, width, height, color,
        radius=radius,
        border_color=(
            border_color or _BROWSER_COLORS["border"])
            if border else None,
        border_width=max(1.0, scale) if border else 0.0,
    )


def _browser_text_width(text, size):
    blf.size(0, max(8, int(size)))
    return blf.dimensions(0, str(text))[0]


def _browser_draw_text(
        text, x, y, size, color=None, max_width=0, align='LEFT'):
    value = str(text or "")
    size = max(8, int(size))
    blf.size(0, size)
    if max_width > 0:
        while value and blf.dimensions(0, value)[0] > max_width:
            value = value[:-1]
        if value != str(text or "") and len(value) > 1:
            value = value[:-1].rstrip() + "…"
    width = blf.dimensions(0, value)[0]
    if align == 'CENTER':
        x -= width * 0.5
    elif align == 'RIGHT':
        x -= width
    blf.color(0, *(color or _BROWSER_COLORS["text"]))
    blf.position(0, x, y, 0)
    blf.draw(0, value)


def _browser_hit(x, y, bounds) -> bool:
    left, bottom, right, top = bounds
    return left <= x <= right and bottom <= y <= top


class _BrowserGPUImage:
    """Undo-independent thumbnail stored directly in GPU memory.

    Blender Image datablocks participate in global undo.  Keeping browser
    thumbnails as ``bpy.data.images`` therefore makes Ctrl+Z invalidate every
    image loaded after the restored undo step, forcing a visible disk reload.
    This small wrapper owns a copied GPU texture instead; the temporary Image
    used for colour-managed decoding is removed immediately after upload.
    """

    __slots__ = ("texture", "size")

    def __init__(self, texture, size):
        self.texture = texture
        self.size = tuple(int(value) for value in size)

    def release(self) -> None:
        # GPUTexture has no explicit free method.  Releasing the final Python
        # reference lets Blender dispose of it in the active GPU context.
        self.texture = None


def _load_browser_gpu_image(filepath: str, target_dimension: int):
    """Decode one thumbnail, copy it to GPU memory, then drop its RNA image."""

    image = None
    try:
        image = bpy.data.images.load(filepath, check_existing=False)
        if int(getattr(image, "channels", 0) or 0) >= 4:
            image.alpha_mode = 'STRAIGHT'
        width, height = (max(1, int(value)) for value in image.size)
        largest = max(width, height)
        target = max(32, min(
            _BROWSER_IMAGE_MAX_DIMENSION, int(target_dimension)))
        if largest > target:
            factor = target / largest
            image.scale(
                max(1, int(round(width * factor))),
                max(1, int(round(height * factor))),
            )
            width, height = (max(1, int(value)) for value in image.size)

        # The copied RGBA8 texture stores the display-referred values returned
        # by Blender's byte-backed preview image.  It deliberately has no Image
        # colour-space metadata, so every browser draw uses the plain IMAGE
        # shader and does not encode the already display-ready pixels again.
        pixels = array('f', [0.0]) * (width * height * 4)
        image.pixels.foreach_get(pixels)
        buffer = gpu.types.Buffer('FLOAT', (height, width, 4), pixels)
        texture = gpu.types.GPUTexture(
            (width, height), format='RGBA8', data=buffer)
        # Sampler controls were only exposed on GPUTexture in Blender 5.2.
        # Calling them unconditionally makes every preview upload fail on
        # Blender 4.x even though the texture itself was created correctly.
        if hasattr(texture, "filter_mode"):
            texture.filter_mode(True)
        if hasattr(texture, "extend_mode"):
            texture.extend_mode('EXTEND')
        return _BrowserGPUImage(texture, (width, height))
    except (
            AttributeError, MemoryError, OSError, ReferenceError,
            RuntimeError, SystemError, TypeError, ValueError):
        return None
    finally:
        if image is not None:
            try:
                bpy.data.images.remove(image)
            except (ReferenceError, RuntimeError, TypeError, ValueError):
                pass


class _GPUThumbnailAtlas:
    """One reusable GPU texture containing fixed-size thumbnail tiles."""

    def __init__(
            self,
            tile_size: int = _THUMBNAIL_ATLAS_TILE_SIZE,
            columns: int = _THUMBNAIL_ATLAS_COLUMNS,
    ):
        self.tile_size = max(16, int(tile_size))
        self.columns = max(2, int(columns))
        self.capacity = self.columns * self.columns
        self.dimension = self.tile_size * self.columns
        self._offscreen = None
        self._shader = None
        self._upload_shader = None
        self._clear_shader = None
        self._slots = OrderedDict()
        self._slot_keys = [None] * self.capacity
        # Keep the copied GPU source alive for the lifetime of its atlas slot.
        # It is deliberately not a bpy.data Image, so global undo cannot
        # invalidate it and force a thumbnail reload.
        self._source_images = [None] * self.capacity
        self._free_slots = deque(range(self.capacity))

    def _ensure_gpu(self) -> bool:
        if self._offscreen is not None:
            return True
        try:
            self._offscreen = gpu.types.GPUOffScreen(
                self.dimension, self.dimension, format='RGBA8')
            self._shader = gpu.shader.from_builtin('IMAGE')
            self._upload_shader = gpu.shader.from_builtin('IMAGE')
            self._clear_shader = gpu.shader.from_builtin('UNIFORM_COLOR')
            with self._offscreen.bind():
                framebuffer = gpu.state.active_framebuffer_get()
                framebuffer.clear(color=(0.0, 0.0, 0.0, 0.0))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            self.free()
            return False
        return True

    def get(self, key: str):
        slot = self._slots.pop(key, None)
        if slot is None:
            return None
        self._slots[key] = slot
        return slot

    def _upload(self, filepath: str, slot: int) -> bool:
        if not self._ensure_gpu():
            return False
        image = None
        previous_viewport = None
        previous_scissor = None
        previous_blend = 'ALPHA'
        try:
            # GPU state is global to the active draw context.  Uploading a
            # tile changes the viewport and scissor rectangle while an Asset
            # Browser POST_PIXEL callback is running, so leaving either value
            # behind clips every following thumbnail to an atlas-sized box.
            # Preserve the host editor state before binding the offscreen.
            previous_viewport = tuple(gpu.state.viewport_get())
            previous_scissor = tuple(gpu.state.scissor_get())
            previous_blend = gpu.state.blend_get()
            image = _load_browser_gpu_image(filepath, self.tile_size)
            if image is None or image.texture is None:
                return False
            image_width, image_height = image.size
            texture = image.texture
            column = slot % self.columns
            row = slot // self.columns
            # The fixed PNG already contains transparent letterboxing.  Use
            # replace blending so a reused tile cannot retain old edge pixels.
            gpu.state.scissor_test_set(False)
            with self._offscreen.bind():
                gpu.state.viewport_set(
                    0, 0, self.dimension, self.dimension)
                gpu.state.blend_set('NONE')
                tile_pixel_left = column * self.tile_size
                tile_pixel_bottom = row * self.tile_size
                tile_left = -1.0 + 2.0 * tile_pixel_left / self.dimension
                tile_bottom = -1.0 + 2.0 * tile_pixel_bottom / self.dimension
                tile_right = (
                    tile_left + 2.0 * self.tile_size / self.dimension)
                tile_top = (
                    tile_bottom + 2.0 * self.tile_size / self.dimension)
                clear_coordinates = (
                    (tile_left, tile_bottom), (tile_right, tile_bottom),
                    (tile_right, tile_top), (tile_left, tile_bottom),
                    (tile_right, tile_top), (tile_left, tile_top),
                )
                clear_batch = batch_for_shader(
                    self._clear_shader, 'TRIS', {
                        "pos": clear_coordinates,
                    })
                fit = min(
                    self.tile_size / image_width,
                    self.tile_size / image_height,
                )
                draw_width = max(1.0, image_width * fit)
                draw_height = max(1.0, image_height * fit)
                pixel_left = (
                    column * self.tile_size
                    + (self.tile_size - draw_width) * 0.5)
                pixel_bottom = (
                    row * self.tile_size
                    + (self.tile_size - draw_height) * 0.5)
                left = -1.0 + 2.0 * pixel_left / self.dimension
                bottom = -1.0 + 2.0 * pixel_bottom / self.dimension
                right = left + 2.0 * draw_width / self.dimension
                top = bottom + 2.0 * draw_height / self.dimension
                coordinates = (
                    (left, bottom), (right, bottom), (right, top),
                    (left, bottom), (right, top), (left, top),
                )
                texture_coordinates = (
                    (0.0, 0.0), (1.0, 0.0), (1.0, 1.0),
                    (0.0, 0.0), (1.0, 1.0), (0.0, 1.0),
                )
                batch = batch_for_shader(
                    self._upload_shader, 'TRIS', {
                        "pos": coordinates,
                        "texCoord": texture_coordinates,
                    })
                with gpu.matrix.push_pop():
                    with gpu.matrix.push_pop_projection():
                        gpu.matrix.load_identity()
                        gpu.matrix.load_projection_matrix(
                            Matrix.Identity(4))
                        # A framebuffer clear is allowed to ignore scissor on
                        # some interactive backends and can erase the entire
                        # atlas.  Overwrite exactly one tile with a transparent
                        # quad instead, then place the source image over it.
                        self._clear_shader.bind()
                        self._clear_shader.uniform_float(
                            "color", (0.0, 0.0, 0.0, 0.0))
                        clear_batch.draw(self._clear_shader)
                        self._upload_shader.bind()
                        self._upload_shader.uniform_sampler("image", texture)
                        batch.draw(self._upload_shader)
            previous_image = self._source_images[slot]
            self._source_images[slot] = image
            image = None
            if previous_image is not None:
                previous_image.release()
            return True
        except (
                OSError, ReferenceError, RuntimeError, SystemError,
                TypeError, ValueError):
            return False
        finally:
            try:
                if previous_viewport is not None:
                    gpu.state.viewport_set(*previous_viewport)
                if previous_scissor is not None:
                    gpu.state.scissor_set(*previous_scissor)
                gpu.state.blend_set(previous_blend)
                # Atlas uploads are performed from the browser grid draw,
                # where region clipping is enabled.  Restore it after the
                # offscreen pass so the grid cannot leak outside its area.
                gpu.state.scissor_test_set(True)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
            if image is not None:
                image.release()

    def ensure(self, key: str, filepath: str):
        slot = self.get(key)
        if slot is not None:
            return slot
        if self._free_slots:
            slot = self._free_slots.popleft()
            old_key = None
        else:
            old_key, slot = self._slots.popitem(last=False)
        if not self._upload(filepath, slot):
            if old_key is None:
                self._free_slots.appendleft(slot)
            else:
                self._slots[old_key] = slot
            return None
        if old_key is not None:
            self._slot_keys[slot] = None
        self._slot_keys[slot] = key
        self._slots[key] = slot
        return slot

    def invalidate(self, key: str) -> None:
        slot = self._slots.pop(key, None)
        if slot is None:
            return
        self._slot_keys[slot] = None
        source_image = self._source_images[slot]
        self._source_images[slot] = None
        if source_image is not None:
            source_image.release()
        self._free_slots.append(slot)

    def draw(self, slot: int, bounds) -> bool:
        if self._offscreen is None or self._shader is None:
            return False
        x1, y1, x2, y2 = bounds
        column = slot % self.columns
        row = slot // self.columns
        u1 = column / self.columns
        v1 = row / self.columns
        u2 = (column + 1) / self.columns
        v2 = (row + 1) / self.columns
        coordinates = (
            (x1, y1), (x2, y1), (x2, y2),
            (x1, y1), (x2, y2), (x1, y2),
        )
        texture_coordinates = (
            (u1, v1), (u2, v1), (u2, v2),
            (u1, v1), (u2, v2), (u1, v2),
        )
        try:
            batch = batch_for_shader(
                self._shader, 'TRIS', {
                    "pos": coordinates,
                    "texCoord": texture_coordinates,
                })
            gpu.state.blend_set('ALPHA')
            self._shader.bind()
            self._shader.uniform_sampler(
                "image", self._offscreen.texture_color)
            batch.draw(self._shader)
            return True
        except (AttributeError, ReferenceError, RuntimeError, ValueError):
            return False

    def free(self) -> None:
        for image in self._source_images:
            if image is None:
                continue
            image.release()
        if self._offscreen is not None:
            try:
                self._offscreen.free()
            except (ReferenceError, RuntimeError):
                pass
        self._offscreen = None
        self._shader = None
        self._upload_shader = None
        self._clear_shader = None
        self._slots.clear()
        self._slot_keys = [None] * self.capacity
        self._source_images = [None] * self.capacity
        self._free_slots = deque(range(self.capacity))


class MAX_OT_asset_browser_surface(bpy.types.Operator):
    """Custom renderer embedded in the current Blender editor area."""

    bl_idname = "max_asset.browser_surface"
    bl_label = "Max Asset Browser"
    bl_options = {'INTERNAL'}

    _draw_handle = None
    _timer = None
    _window_pointer = 0
    _area_pointer = 0
    _hitboxes = None
    _mouse = (-10_000, -10_000)
    _search_active = False
    _search_select_all = False
    _images = None
    _thumbnail_atlas = None
    _thumbnail_atlas_failed = False
    _image_cache_limit = 24
    _image_target_dimension = 192
    _last_card = -1
    _last_card_time = 0.0
    _scroll_max = 0.0
    _scroll_step = 48.0
    _grid_view_bounds = None
    _scroll_track_bounds = None
    _scroll_thumb_bounds = None
    _scroll_dragging = False
    _scroll_drag_origin_y = 0.0
    _scroll_drag_origin_offset = 0.0
    _pan_dragging = False
    _pan_drag_origin_y = 0.0
    _pan_drag_origin_offset = 0.0
    _pressed_card = -1
    _pressed_context_card = -1
    _pressed_menu = None
    _press_mouse = (0, 0)
    _dragging = False
    _exit_requested = False
    _image_load_budget = 0
    _image_load_attempts = 0
    _image_load_deadline = 0.0
    _image_load_deferred = False
    _image_redraw_pending = False
    _known_area_pointers = None
    _browser_area_rect = None
    _last_grid_layout = None

    def invoke(self, context, event):
        del event
        global _browser_surface_instance
        if context.area is None or context.area.type != 'IMAGE_EDITOR':
            return {'CANCELLED'}
        _configure_browser_image_space(context.area)
        preferences = _preferences(context)
        if preferences is not None:
            preview_schema = int(getattr(
                preferences, "asset_preview_size_schema", 0))
            if preview_schema < _ASSET_PREVIEW_SIZE_SCHEMA:
                preview_size = int(getattr(
                    preferences,
                    "asset_preview_size",
                    _ASSET_PREVIEW_DEFAULT_SIZE,
                ))
                # Migrate both former shipped defaults while preserving an
                # explicitly chosen custom card size.
                if preview_size in {96, 190}:
                    preferences.asset_preview_size = (
                        _ASSET_PREVIEW_DEFAULT_SIZE)
                preferences.asset_preview_size_schema = (
                    _ASSET_PREVIEW_SIZE_SCHEMA)
        self._window_pointer = context.window.as_pointer()
        self._area_pointer = context.area.as_pointer()
        self._hitboxes = []
        self._images = OrderedDict()
        self._mouse = (-10_000, -10_000)
        self._search_active = False
        self._search_select_all = False
        self._thumbnail_atlas = (
            _GPUThumbnailAtlas()
            if _BROWSER_GPU_ATLAS_SUPPORTED else None)
        self._thumbnail_atlas_failed = False
        _reset_asset_browser_scroll(context.window_manager)
        self._pressed_card = -1
        self._pressed_menu = None
        self._press_mouse = (0, 0)
        self._dragging = False
        self._scroll_max = 0.0
        self._scroll_step = 48.0
        self._grid_view_bounds = None
        self._scroll_track_bounds = None
        self._scroll_thumb_bounds = None
        self._scroll_dragging = False
        self._scroll_drag_origin_y = 0.0
        self._scroll_drag_origin_offset = 0.0
        self._pan_dragging = False
        self._pan_drag_origin_y = 0.0
        self._pan_drag_origin_offset = 0.0
        self._pressed_context_card = -1
        self._exit_requested = False
        self._image_load_budget = 0
        self._image_load_attempts = 0
        self._image_load_deadline = 0.0
        self._image_load_deferred = False
        self._image_redraw_pending = False
        self._known_area_pointers = {
            area.as_pointer() for area in context.window.screen.areas}
        self._browser_area_rect = _browser_area_rect(context.area)
        self._last_grid_layout = None
        self._draw_handle = bpy.types.SpaceImageEditor.draw_handler_add(
            self._draw, (), 'WINDOW', 'POST_PIXEL')
        # Redraws are event-driven while idle.  The fast timer is created only
        # for an active cross-editor asset drag.
        self._timer = None
        context.window_manager.modal_handler_add(self)
        _browser_surface_instance = self
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _repair_split_clones(self, window, retained_area):
        """Restore newly split browser clones as native Asset Browsers."""

        if window is None or retained_area is None:
            return
        previous_rect = self._browser_area_rect
        retained_rect = _browser_area_rect(retained_area)
        current_areas = {
            area.as_pointer(): area for area in window.screen.areas}
        known = set(self._known_area_pointers or ())
        new_pointers = set(current_areas).difference(known)
        for pointer in new_pointers:
            candidate = current_areas[pointer]
            if candidate.type != 'IMAGE_EDITOR':
                continue
            try:
                space = candidate.spaces.active
                inherited_hidden_header = not bool(getattr(
                    space, "show_region_header", True))
            except (AttributeError, ReferenceError, TypeError):
                inherited_hidden_header = False
            if (
                    not inherited_hidden_header
                    or not _browser_rects_form_split(
                        previous_rect, retained_rect,
                        _browser_area_rect(candidate))):
                continue
            _restore_split_clone_as_asset_browser(window, candidate)
        self._known_area_pointers = {
            area.as_pointer() for area in window.screen.areas}
        self._browser_area_rect = _browser_area_rect(retained_area)

    @staticmethod
    def _event_inside_browser(area, event) -> bool:
        """Use window coordinates; modal context.area is not hover-aware."""

        mouse_x = int(getattr(event, "mouse_x", -1_000_000))
        mouse_y = int(getattr(event, "mouse_y", -1_000_000))
        return bool(
            area.x <= mouse_x < area.x + area.width
            and area.y <= mouse_y < area.y + area.height
        )

    @staticmethod
    def _event_browser_mouse(area, event):
        region = next((
            item for item in area.regions if item.type == 'WINDOW'
        ), None)
        if region is None:
            return (
                float(getattr(event, "mouse_x", 0) - area.x),
                float(getattr(event, "mouse_y", 0) - area.y),
            )
        return (
            float(getattr(event, "mouse_x", 0) - region.x),
            float(getattr(event, "mouse_y", 0) - region.y),
        )

    def _continue_pan_across_window_edge(self, context, area, event) -> bool:
        """Warp an active middle-mouse pan away from a window edge.

        Blender stops reporting additional pointer travel after the operating
        system cursor reaches the top or bottom of a window.  Re-centering the
        cursor inside this browser's WINDOW region and rebasing the drag keeps
        the same middle-mouse gesture continuous on macOS, Windows and Linux.
        """

        window = getattr(context, "window", None)
        cursor_warp = getattr(window, "cursor_warp", None)
        window_height = int(getattr(window, "height", 0) or 0)
        if not callable(cursor_warp) or window_height < 64:
            return False

        edge_margin = 8
        mouse_y = int(getattr(event, "mouse_y", 0) or 0)
        if edge_margin < mouse_y < window_height - edge_margin:
            return False

        region = next((
            item for item in area.regions if item.type == 'WINDOW'
        ), None)
        if region is None or int(getattr(region, "height", 0) or 0) < 2:
            return False

        target_y = int(region.y + region.height * 0.5)
        target_y = max(
            edge_margin + 1,
            min(window_height - edge_margin - 1, target_y),
        )
        window_width = int(getattr(window, "width", 0) or 0)
        target_x = int(getattr(event, "mouse_x", region.x + region.width * 0.5))
        if window_width > 2:
            target_x = max(1, min(window_width - 2, target_x))
        try:
            cursor_warp(target_x, target_y)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

        self._mouse = (
            float(target_x - region.x),
            float(target_y - region.y),
        )
        self._pan_drag_origin_y = self._mouse[1]
        self._pan_drag_origin_offset = float(
            context.window_manager.max_asset_browser_scroll)
        return True

    def _preserve_preview_anchor(self, window_manager):
        """Keep the same top-row asset visible when card size changes."""

        layout = self._last_grid_layout
        if not layout:
            return
        old_stride = max(1.0, float(layout["row_stride"]))
        old_columns = max(1, int(layout["columns"]))
        old_scroll = max(0.0, float(layout["scroll_offset"]))
        old_row = int(old_scroll // old_stride)
        anchor_slot = old_row * old_columns
        row_fraction = (old_scroll - old_row * old_stride) / old_stride
        preferences = _preferences(bpy.context)
        logical_size = max(24, min(
            360, int(getattr(
                preferences,
                "asset_preview_size",
                _ASSET_PREVIEW_DEFAULT_SIZE,
            ))
            if preferences is not None else 96))
        scale = max(0.75, float(layout["scale"]))
        gap = max(0.0, float(layout["grid_gap"]))
        available_width = max(1.0, float(layout["available_width"]))
        new_cell_width = (logical_size + 16.0) * scale
        new_columns = max(1, min(
            32, int((available_width + gap) / (new_cell_width + gap))))
        new_stride = (logical_size + 38.0) * scale + gap
        new_row = anchor_slot // new_columns
        window_manager.max_asset_browser_scroll = max(
            0.0, new_row * new_stride + row_fraction * new_stride)

    def _finish(self):
        _finish_asset_drag(bpy.context, self, import_asset=False)
        _release_selected_material_preview()
        self._dragging = False
        self._scroll_dragging = False
        self._pan_dragging = False
        self._pressed_card = -1
        self._pressed_context_card = -1
        self._pressed_menu = None
        self._image_load_deferred = False
        self._image_redraw_pending = False
        self._known_area_pointers = None
        self._browser_area_rect = None
        self._last_grid_layout = None
        self._thumbnail_atlas_failed = False
        if self._draw_handle is not None:
            try:
                bpy.types.SpaceImageEditor.draw_handler_remove(
                    self._draw_handle, 'WINDOW')
            except (ReferenceError, RuntimeError, ValueError):
                pass
            self._draw_handle = None
        self._stop_drag_timer(bpy.context.window_manager)
        self._clear_images()

    def _start_drag_timer(self, window_manager, window):
        if self._timer is None:
            self._timer = window_manager.event_timer_add(
                0.04, window=window)

    def _stop_drag_timer(self, window_manager):
        if self._timer is not None:
            try:
                window_manager.event_timer_remove(self._timer)
            except (ReferenceError, RuntimeError, ValueError):
                pass
            self._timer = None

    @staticmethod
    def _remove_browser_image(image):
        if image is None:
            return
        if isinstance(image, _BrowserGPUImage):
            image.release()
            return
        try:
            if int(getattr(image, "users", 0)) > 0:
                return
            bpy.data.images.remove(image)
        except (ReferenceError, RuntimeError, TypeError, ValueError):
            pass

    def _clear_images(self):
        if self._thumbnail_atlas is not None:
            self._thumbnail_atlas.free()
            self._thumbnail_atlas = None
        if self._images is None:
            return
        for image in tuple(self._images.values()):
            self._remove_browser_image(image)
        self._images.clear()

    def _invalidate_image(self, filepath: str):
        if self._thumbnail_atlas is not None:
            self._thumbnail_atlas.invalidate(filepath)
        if self._images is not None:
            image = self._images.pop(filepath, None)
            self._remove_browser_image(image)

    def _trim_images(self):
        if self._images is None:
            return
        limit = max(1, int(self._image_cache_limit))
        while len(self._images) > limit:
            _filepath, image = self._images.popitem(last=False)
            self._remove_browser_image(image)

    def cancel(self, context):
        del context
        global _browser_surface_instance
        self._finish()
        if _browser_surface_instance is self:
            _browser_surface_instance = None

    def _schedule_image_redraw(self):
        """Progressively fill the visible grid without an idle redraw timer."""

        if not self._image_load_deferred or self._image_redraw_pending:
            return
        self._image_redraw_pending = True
        window_pointer = self._window_pointer
        area_pointer = self._area_pointer

        def redraw_visible_page():
            try:
                if (
                        _browser_surface_instance is not self
                        or self._draw_handle is None):
                    return None
                self._image_redraw_pending = False
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                return None
            try:
                window_manager = bpy.context.window_manager
                window = _window_by_pointer(window_manager, window_pointer)
                area = _area_by_pointer(window, area_pointer)
                if area is not None and area.type == 'IMAGE_EDITOR':
                    area.tag_redraw()
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
            return None

        if not _register_owned_timer(
                redraw_visible_page, first_interval=0.016):
            self._image_redraw_pending = False

    def _image(self, filepath):
        if not filepath:
            return None
        if filepath in self._images:
            cached = self._images.pop(filepath)
            self._images[filepath] = cached
            return cached
        if (
                self._image_load_budget <= 0
                or (
                    self._image_load_attempts > 0
                    and time.monotonic() >= self._image_load_deadline)):
            self._image_load_deferred = True
            return None
        self._image_load_budget -= 1
        self._image_load_attempts += 1
        image = _load_browser_gpu_image(
            filepath, int(self._image_target_dimension))
        self._images[filepath] = image
        self._trim_images()
        return image

    def _button(
            self, bounds, label, action, payload=None,
            enabled=True, active=False, scale=1.0):
        x1, y1, x2, y2 = bounds
        hovered = enabled and _browser_hit(*self._mouse, bounds)
        color = (
            _BROWSER_COLORS["selected"] if active else
            _BROWSER_COLORS["hover"] if hovered else
            _BROWSER_COLORS["button"] if enabled else
            _BROWSER_COLORS["field"]
        )
        _browser_draw_widget(
            x1, y1, x2 - x1, y2 - y1, color,
            scale=scale,
        )
        _browser_draw_text(
            label,
            (x1 + x2) * 0.5,
            y1 + (y2 - y1) * 0.5 - 5 * scale,
            11 * scale,
            (_BROWSER_COLORS["text_selected"] if active else
             _BROWSER_COLORS["text"] if enabled
             else _BROWSER_COLORS["disabled"]),
            max_width=max(20, x2 - x1 - 16 * scale),
            align='CENTER',
        )
        if enabled:
            self._hitboxes.append((action, payload, bounds))

    def _draw_thumbnail(self, item, bounds, scale):
        x1, y1, x2, y2 = bounds
        filepath = str(item.preview_path or "")
        if filepath:
            # Give transparent thumbnail pixels a deterministic Blender-theme
            # surface instead of the Image Editor's black back-buffer.
            _browser_draw_rect(
                x1, y1, x2 - x1, y2 - y1,
                _BROWSER_COLORS["field"],
            )
        # Blender Material Preview PNGs are already display-referred.  Their
        # copied RGBA8 texture must use the plain IMAGE shader, just like
        # Blender's icon view; scene-linear-to-sRGB here would encode the PNG a
        # second time and produce the pale/washed-out browser preview.
        is_native_material_preview = bool(
            filepath
            and Path(filepath).parent.name.casefold() == "material-preview")
        if is_native_material_preview:
            image = self._image(filepath)
            if image is not None:
                try:
                    texture = image.texture
                    if texture is None:
                        raise ReferenceError("released browser texture")
                    image_width, image_height = (
                        max(1, int(value)) for value in image.size)
                    available_width = max(1.0, x2 - x1)
                    available_height = max(1.0, y2 - y1)
                    fit = min(
                        available_width / image_width,
                        available_height / image_height,
                    )
                    draw_width = max(1.0, image_width * fit)
                    draw_height = max(1.0, image_height * fit)
                    gpu.state.blend_set('ALPHA')
                    draw_texture_2d(
                        texture,
                        (
                            x1 + (available_width - draw_width) * 0.5,
                            y1 + (available_height - draw_height) * 0.5,
                        ),
                        draw_width,
                        draw_height,
                    )
                    return
                except (
                        AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    pass
        if (
                not _BROWSER_GPU_ATLAS_SUPPORTED
                or self._thumbnail_atlas_failed):
            image = self._image(filepath)
            if image is None:
                _browser_draw_widget(
                    x1, y1, x2 - x1, y2 - y1,
                    _BROWSER_COLORS["field"],
                    scale=scale,
                )
                _browser_draw_text(
                    item.asset_type or "MAX",
                    (x1 + x2) * 0.5,
                    (y1 + y2) * 0.5 - 10 * scale,
                    max(
                        8.0 * scale,
                        min(24.0 * scale, (y2 - y1) * 0.35),
                    ),
                    _BROWSER_COLORS["muted"],
                    align='CENTER',
                )
                return
            try:
                texture = image.texture
                if texture is None:
                    raise ReferenceError("released browser texture")
                image_width, image_height = (
                    max(1, int(value)) for value in image.size)
                available_width = max(1.0, x2 - x1)
                available_height = max(1.0, y2 - y1)
                fit = min(
                    available_width / image_width,
                    available_height / image_height,
                )
                draw_width = max(1.0, image_width * fit)
                draw_height = max(1.0, image_height * fit)
                gpu.state.blend_set('ALPHA')
                draw_texture_2d(
                    texture,
                    (
                        x1 + (available_width - draw_width) * 0.5,
                        y1 + (available_height - draw_height) * 0.5,
                    ),
                    draw_width,
                    draw_height,
                )
                return
            except (
                    AttributeError, ReferenceError, RuntimeError,
                    TypeError, ValueError):
                _browser_draw_widget(
                    x1, y1, x2 - x1, y2 - y1,
                    _BROWSER_COLORS["field"],
                    scale=scale,
                )
                return
        slot = (
            self._thumbnail_atlas.get(filepath)
            if self._thumbnail_atlas is not None and filepath else None)
        if slot is None and filepath:
            if (
                    self._image_load_budget <= 0
                    or (
                        self._image_load_attempts > 0
                        and time.monotonic() >= self._image_load_deadline)):
                self._image_load_deferred = True
            else:
                self._image_load_budget -= 1
                self._image_load_attempts += 1
                if self._thumbnail_atlas is None:
                    self._thumbnail_atlas = _GPUThumbnailAtlas()
                slot = self._thumbnail_atlas.ensure(filepath, filepath)
                if slot is None:
                    # Offscreen atlas creation/upload is backend-dependent.  A
                    # failed atlas used to request another redraw forever,
                    # producing the same visible flashing as an undersized
                    # cache.  Permanently fall back to direct GPU textures for
                    # this browser surface after the first failure.
                    self._thumbnail_atlas_failed = True
                    self._thumbnail_atlas.free()
                    self._thumbnail_atlas = None
                    self._image_load_deferred = True
        if slot is None:
            _browser_draw_widget(
                x1, y1, x2 - x1, y2 - y1,
                _BROWSER_COLORS["field"],
                scale=scale,
            )
            _browser_draw_text(
                item.asset_type or "MAX",
                (x1 + x2) * 0.5,
                (y1 + y2) * 0.5 - 10 * scale,
                max(
                    8.0 * scale,
                    min(24.0 * scale, (y2 - y1) * 0.35),
                ),
                _BROWSER_COLORS["muted"],
                align='CENTER',
            )
            return
        try:
            if not self._thumbnail_atlas.draw(slot, bounds):
                raise RuntimeError("GPU thumbnail atlas draw failed")
        except (ReferenceError, RuntimeError, TypeError, ValueError):
            _browser_draw_widget(
                x1, y1, x2 - x1, y2 - y1,
                _BROWSER_COLORS["field"],
                scale=scale,
            )

    def _root_label(self, context):
        selected = context.window_manager.max_asset_root_filter
        for identifier, label, _description, _index in (
                _asset_root_filter_items(context.window_manager, context)):
            if identifier == selected:
                return label
        return "All Asset Paths"

    def _draw(self):
        """Draw a Blender Asset Browser-style header, catalog, and grid."""

        context = bpy.context
        if (
                context.window is None
                or context.window.as_pointer() != self._window_pointer
                or context.area is None
                or context.area.as_pointer() != self._area_pointer
                or context.region is None):
            return

        region = context.region
        width = float(region.width)
        height = float(region.height)
        scale = max(0.75, float(context.preferences.system.ui_scale))
        self._hitboxes = []
        self._image_load_budget = 4
        self._image_load_attempts = 0
        self._image_load_deadline = time.monotonic() + 0.008
        self._image_load_deferred = False
        _browser_sync_theme(context)

        gpu.state.blend_set('ALPHA')
        _browser_draw_rect(
            0, 0, width, height, _BROWSER_COLORS["background"])

        window_manager = context.window_manager
        database_mode = _asset_database_ready()
        if database_mode:
            query_key = _database_query_key(window_manager, context)
            if query_key == _asset_virtual_query_key:
                visible_count = _asset_virtual_total
            else:
                _items, visible_count, _offset = _load_virtual_asset_window(
                    window_manager, context, 0, 1)
            visible = ()
        else:
            visible = _visible_asset_indices(window_manager, context)
            visible_count = len(visible)
        header_height = _BROWSER_HEADER_HEIGHT * scale
        header_y = height - header_height
        header_gap = 3.0 * scale
        header_control_inset = (
            (_BROWSER_HEADER_HEIGHT - _BROWSER_UI_UNIT_Y) * 0.5 * scale)
        _browser_draw_rect(
            0, header_y, width, header_height,
            _BROWSER_COLORS["header"],
        )

        def header_button(bounds, label, action, payload=None, active=False):
            hovered = _browser_hit(*self._mouse, bounds)
            if hovered or active:
                _browser_draw_rounded_rect(
                    bounds[0], bounds[1],
                    bounds[2] - bounds[0], bounds[3] - bounds[1],
                    (_BROWSER_COLORS["selected"] if active
                     else _BROWSER_COLORS["card_hover"]),
                    radius=(
                        _browser_menu_item_roundness
                        * min(
                            bounds[2] - bounds[0],
                            bounds[3] - bounds[1],
                        ) * 0.5),
                )
            _browser_draw_text(
                label,
                (bounds[0] + bounds[2]) * 0.5,
                bounds[1] + 5.0 * scale,
                11.0 * scale,
                (_BROWSER_COLORS["text_selected"] if active
                 else _BROWSER_COLORS["text"]),
                max_width=max(12.0, bounds[2] - bounds[0] - 6.0 * scale),
                align='CENTER',
            )
            self._hitboxes.append((action, payload, bounds))

        # Right-aligned view/search/filter/settings controls remain visible at
        # every editor width, matching Blender's Asset Browser header rhythm.
        right = width - 3.0 * scale
        small_width = 25.0 * scale
        settings_bounds = (
            right - small_width, header_y + header_control_inset,
            right, height - header_control_inset,
        )
        right = settings_bounds[0] - header_gap
        filter_bounds = (
            right - small_width, header_y + header_control_inset,
            right, height - header_control_inset,
        )
        right = filter_bounds[0] - header_gap
        search_width = max(
            72.0 * scale,
            min(220.0 * scale, width * 0.18),
        )
        search_bounds = (
            right - search_width, header_y + header_control_inset,
            right, height - header_control_inset,
        )
        right = search_bounds[0] - header_gap
        view_bounds = (
            right - 32.0 * scale, header_y + header_control_inset,
            right, height - header_control_inset,
        )
        right_controls_left = view_bounds[0]

        header_button(view_bounds, "▦", 'VIEW_MENU')
        header_button(filter_bounds, "▼", 'ROOT')
        header_button(settings_bounds, "⚙", 'SETTINGS')

        search_hovered = _browser_hit(*self._mouse, search_bounds)
        _browser_draw_widget(
            search_bounds[0], search_bounds[1],
            search_bounds[2] - search_bounds[0],
            search_bounds[3] - search_bounds[1],
            (_BROWSER_COLORS["hover"] if search_hovered
             else _BROWSER_COLORS["field"]),
            scale=scale,
            roundness=_browser_text_widget_roundness,
            border_color=(
                _BROWSER_COLORS["selected"]
                if self._search_active else _BROWSER_COLORS["border"]),
        )
        query = window_manager.max_asset_search
        search_text = query or _("Search")
        if self._search_active:
            search_text += " |"
        _browser_draw_text(
            search_text,
            search_bounds[0] + 8.0 * scale,
            search_bounds[1] + 5.0 * scale,
            11.0 * scale,
            (_BROWSER_COLORS["text"] if query or self._search_active
             else _BROWSER_COLORS["muted"]),
            max_width=max(
                20.0, search_bounds[2] - search_bounds[0] - 14.0 * scale),
        )
        self._hitboxes.append(('SEARCH', None, search_bounds))

        import_label = _("Import Settings") + " ▾"
        import_width = max(92.0 * scale, min(
            max(134.0 * scale, _browser_text_width(import_label, 11.0 * scale) + 20.0 * scale),
            width * 0.30))
        desired_import_left = width * 0.5 - import_width * 0.5
        import_left = min(
            desired_import_left,
            right_controls_left - header_gap - import_width,
        )
        import_left = max(36.0 * scale, import_left)
        import_bounds = (
            import_left, header_y + header_control_inset,
            import_left + import_width, height - header_control_inset,
        )
        self._button(
            import_bounds, import_label, 'IMPORT_SETTINGS',
            scale=scale,
        )

        _browser_draw_text(
            "MAX", 7.0 * scale, header_y + 6.0 * scale,
            11.0 * scale, _BROWSER_COLORS["text"],
            max_width=31.0 * scale,
        )
        menu_x = 36.0 * scale
        header_menus = (
            (_("View"), 'VIEW_MENU', 38.0),
            (_("Select"), 'SELECT_MENU', 45.0),
            (_("Library"), 'ROOT', 48.0),
            (_("Asset"), 'IMPORT_SETTINGS', 40.0),
            (_("Preview"), 'PREVIEW_MENU', 52.0),
        )
        for label, action, logical_width in header_menus:
            menu_width = max(logical_width * scale,
                             _browser_text_width(label, 11.0 * scale) + 12.0 * scale)
            if menu_x + menu_width + header_gap > import_bounds[0]:
                break
            bounds = (
                menu_x, header_y + header_control_inset,
                menu_x + menu_width, height - header_control_inset,
            )
            header_button(bounds, label, action)
            menu_x = bounds[2] + header_gap

        # Fixed left Catalog column.  The Back control is intentionally the
        # first row above the library selector and catalog entries.
        sidebar_width = min(
            236.0 * scale,
            max(170.0 * scale, width * 0.20),
            width * 0.45,
        )
        _browser_draw_rect(
            0, 0, sidebar_width, header_y,
            _BROWSER_COLORS["panel"],
        )
        _browser_draw_rect(
            sidebar_width - 1.0, 0, 1.0, header_y,
            _BROWSER_COLORS["border"],
        )
        side_pad = 6.0 * scale
        row_height = _BROWSER_UI_UNIT_Y * scale
        catalog_top = header_y - side_pad
        back_bounds = (
            side_pad, catalog_top - row_height,
            sidebar_width - side_pad, catalog_top,
        )
        return_type = str((_browser_return_state or {}).get(
            "area_type", 'FILE_BROWSER'))
        if bool((_browser_return_state or {}).get("separate_window")):
            back_label = "<  " + _("Close Max Browser")
        else:
            back_label = (
                "<  " + _("Back to Asset Browser") if return_type == 'FILE_BROWSER'
                else "<  " + _("Back to Previous Editor")
            )
        self._button(back_bounds, back_label, 'BACK', scale=scale)

        catalog_top = back_bounds[1] - 7.0 * scale
        refresh_width = row_height
        root_bounds = (
            side_pad, catalog_top - row_height,
            sidebar_width - side_pad - refresh_width - header_gap,
            catalog_top,
        )
        current_root_label = self._root_label(context)
        library_label = (
            "Max Asset" if current_root_label == "All Asset Paths"
            else current_root_label
        )
        self._button(
            root_bounds, library_label, 'ROOT', scale=scale)
        refresh_bounds = (
            root_bounds[2] + header_gap, root_bounds[1],
            sidebar_width - side_pad, root_bounds[3],
        )
        self._button(
            refresh_bounds, "↻", 'REFRESH', scale=scale)

        catalog_top = root_bounds[1] - 13.0 * scale
        _browser_draw_text(
            (_("Catalog · Compact") if _asset_catalog_compact_mode()
             else _("Catalog")),
            side_pad + 2.0 * scale,
            catalog_top,
            11.0 * scale,
            _BROWSER_COLORS["text"],
            max_width=sidebar_width - side_pad * 2.0,
        )
        catalog_top -= 8.0 * scale
        catalog_row_height = _BROWSER_UI_UNIT_Y * scale
        available_rows = max(
            1, int(max(0.0, catalog_top - 31.0 * scale)
                   / catalog_row_height),
        )
        catalog_items = list(_asset_category_tree_rows(
            window_manager, context, limit=available_rows + 1))
        current_category = window_manager.max_asset_category_filter
        truncated_catalog = len(catalog_items) > available_rows
        shown_items = catalog_items[:(
            max(0, available_rows - 1)
            if truncated_catalog else available_rows)]
        for (
                identifier, label, depth, has_children, asset_count,
                _ancestors, _is_library) in shown_items:
            bounds = (
                side_pad, catalog_top - catalog_row_height,
                sidebar_width - side_pad, catalog_top,
            )
            selected = identifier == current_category
            hovered = _browser_hit(*self._mouse, bounds)
            if selected or hovered:
                _browser_draw_rect(
                    bounds[0], bounds[1],
                    bounds[2] - bounds[0], bounds[3] - bounds[1],
                    (_BROWSER_COLORS["selected"] if selected
                     else _BROWSER_COLORS["card_hover"]),
                )
            indent = max(0, int(depth)) * 14.0 * scale
            branch_left = bounds[0] + 4.0 * scale + indent
            if has_children:
                branch_bounds = (
                    branch_left,
                    bounds[1],
                    branch_left + 14.0 * scale,
                    bounds[3],
                )
                _browser_draw_text(
                    ("▾" if identifier in _asset_category_expanded
                     else "▸"),
                    branch_bounds[0] + 2.0 * scale,
                    bounds[1] + 5.0 * scale,
                    10.0 * scale,
                    (_BROWSER_COLORS["text_selected"] if selected
                     else _BROWSER_COLORS["muted"]),
                    max_width=12.0 * scale,
                )
            else:
                branch_bounds = None
            display_label = _("All") if identifier == 'ALL' else label
            text_left = branch_left + 15.0 * scale
            count_width = 38.0 * scale
            _browser_draw_text(
                display_label,
                text_left,
                bounds[1] + 5.0 * scale,
                11.0 * scale,
                (_BROWSER_COLORS["text_selected"] if selected
                 else _BROWSER_COLORS["text"]),
                max_width=max(
                    8.0 * scale,
                    bounds[2] - text_left - count_width),
            )
            _browser_draw_text(
                str(asset_count),
                bounds[2] - 6.0 * scale,
                bounds[1] + 5.0 * scale,
                10.0 * scale,
                (_BROWSER_COLORS["text_selected"] if selected
                 else _BROWSER_COLORS["muted"]),
                max_width=count_width,
                align='RIGHT',
            )
            self._hitboxes.append(('CATALOG_CATEGORY', identifier, bounds))
            if branch_bounds is not None:
                # Appended after the row so reverse hit-testing gives the
                # disclosure arrow priority over category selection.
                self._hitboxes.append((
                    'CATALOG_TOGGLE', identifier, branch_bounds))
            catalog_top = bounds[1]
        if truncated_catalog:
            bounds = (
                side_pad, catalog_top - catalog_row_height,
                sidebar_width - side_pad, catalog_top,
            )
            header_button(bounds, _("More..."), 'CATEGORY')

        scan_status = _browser_status_text(window_manager, "max_asset_scan_status")
        _browser_draw_text(
            scan_status or (_("%d assets") % visible_count),
            sidebar_width - side_pad,
            9.0 * scale,
            10.0 * scale,
            _BROWSER_COLORS["muted"],
            max_width=sidebar_width - side_pad * 2.0,
            align='RIGHT',
        )

        # The asset grid is one continuous vertically scrolling surface.  It
        # intentionally draws partially visible rows at both viewport edges,
        # matching Blender's native browsers instead of discarding a row when
        # the editor is a few pixels too short to contain the full card.
        content_left = sidebar_width + 1.0
        content_width = max(1.0, width - content_left)
        grid_pad = 8.0 * scale
        grid_gap = 5.0 * scale
        scrollbar_reserve = 10.0 * scale
        preferences = _preferences(context)
        logical_preview_size = max(24, min(
            360,
            int(getattr(
                preferences,
                "asset_preview_size",
                _ASSET_PREVIEW_DEFAULT_SIZE,
            ))
            if preferences is not None else _ASSET_PREVIEW_DEFAULT_SIZE,
        ))
        preview_size = logical_preview_size * scale
        cell_width = (logical_preview_size + 16.0) * scale
        cell_height = (logical_preview_size + 38.0) * scale
        row_stride = cell_height + grid_gap
        grid_left = content_left + grid_pad
        grid_right = max(
            grid_left + 1.0,
            content_left + content_width - grid_pad - scrollbar_reserve,
        )
        grid_bottom = grid_pad
        grid_ceiling = max(grid_bottom + 1.0, header_y - grid_pad)
        available_width = max(1.0, grid_right - grid_left)
        available_height = max(1.0, grid_ceiling - grid_bottom)
        columns = max(1, min(
            32, int((available_width + grid_gap)
                    / (cell_width + grid_gap))))
        total_rows = (
            (visible_count + columns - 1) // columns
            if visible_count else 0)
        total_grid_height = (
            total_rows * cell_height
            + max(0, total_rows - 1) * grid_gap)
        self._scroll_max = max(0.0, total_grid_height - available_height)
        scroll_offset = min(
            self._scroll_max,
            max(0.0, float(window_manager.max_asset_browser_scroll)),
        )
        if abs(scroll_offset - window_manager.max_asset_browser_scroll) > 0.01:
            window_manager.max_asset_browser_scroll = scroll_offset
        self._last_grid_layout = {
            "columns": columns,
            "row_stride": row_stride,
            "scroll_offset": scroll_offset,
            "available_width": available_width,
            "grid_gap": grid_gap,
            "scale": scale,
        }
        self._scroll_step = max(
            24.0 * scale, min(row_stride * 0.55, 120.0 * scale))
        self._grid_view_bounds = (
            content_left, 0.0, width, header_y)

        first_row = max(0, int(scroll_offset // row_stride) - 1)
        last_row = min(
            total_rows - 1,
            int((scroll_offset + available_height) // row_stride) + 1,
        ) if total_rows else -1
        first_slot = first_row * columns
        last_slot = min(
            visible_count, (last_row + 1) * columns)
        # The fallback GPU-image LRU and the atlas must both hold at least one
        # complete viewport.  A fixed 24/64-entry cache thrashes forever when
        # small thumbnails expose more cards: the end of one draw evicts the
        # beginning, the next draw reloads it, and the browser visibly flashes.
        # Size this from the viewport (not the asset-library size), retaining
        # two spare rows and then a requested 3x reserve so scrolling, resizing,
        # and returning to nearby rows do not churn textures.
        visible_card_capacity = max(0, last_slot - first_slot)
        base_viewport_cache_capacity = max(
            64, visible_card_capacity + columns * 2)
        viewport_cache_capacity = (
            base_viewport_cache_capacity
            * _BROWSER_THUMBNAIL_CACHE_MULTIPLIER)
        self._image_cache_limit = viewport_cache_capacity
        if (
                _BROWSER_GPU_ATLAS_SUPPORTED
                and not self._thumbnail_atlas_failed
                and self._thumbnail_atlas is not None
                and self._thumbnail_atlas.capacity
                    < viewport_cache_capacity):
            self._thumbnail_atlas.free()
            atlas_columns = max(
                _THUMBNAIL_ATLAS_COLUMNS,
                int(math.ceil(math.sqrt(viewport_cache_capacity))),
            )
            self._thumbnail_atlas = _GPUThumbnailAtlas(
                columns=atlas_columns)
        self._last_grid_layout["visible_card_capacity"] = (
            visible_card_capacity)
        self._last_grid_layout["image_cache_capacity"] = (
            viewport_cache_capacity)
        if database_mode and last_slot > first_slot:
            virtual_items, _total, virtual_offset = (
                _load_virtual_asset_window(
                    window_manager, context, first_slot, last_slot))
            visible_items = {
                virtual_offset + index: item
                for index, item in enumerate(virtual_items)
            }
            _ensure_asset_item_thumbnails(
                tuple(
                    visible_items[index]
                    for index in range(first_slot, last_slot)
                    if index in visible_items
                ))
            # Queue two extra rows on both sides after the visible cards, then
            # fetch the adjoining SQLite pages on a single look-ahead worker.
            # Returning to a recent page reuses the same proxy objects and
            # preview paths instead of flashing placeholder cards.
            preload_padding = max(
                columns * 2, _ASSET_VIRTUAL_PRELOAD_THUMBNAILS)
            preload_first = max(
                virtual_offset, first_slot - preload_padding)
            preload_last = min(
                visible_count,
                virtual_offset + len(virtual_items),
                last_slot + preload_padding,
            )
            _ensure_asset_item_thumbnails(tuple(
                visible_items[index]
                for index in range(preload_first, preload_last)
                if (
                    index in visible_items
                    and not first_slot <= index < last_slot
                )
            ), priority=False)
            current_first_page = (
                first_slot // _ASSET_VIRTUAL_PAGE_SIZE
            ) * _ASSET_VIRTUAL_PAGE_SIZE
            current_last_page = (
                max(first_slot, last_slot - 1) // _ASSET_VIRTUAL_PAGE_SIZE
            ) * _ASSET_VIRTUAL_PAGE_SIZE
            _schedule_virtual_page_preload(
                window_manager,
                context,
                (
                    (current_last_page + _ASSET_VIRTUAL_PAGE_SIZE, 'END'),
                    (current_first_page - _ASSET_VIRTUAL_PAGE_SIZE, 'START'),
                ),
            )
        else:
            visible_items = {}
            virtual_offset = 0
            _ensure_visible_asset_thumbnails(
                window_manager, visible[first_slot:last_slot])
        # GPU memory remains bounded by one atlas.  Evicted slots still come
        # back from the persistent fixed-size PNG cache, so scrolling never
        # repeats MAX parsing or full-resolution image decoding.
        self._image_target_dimension = _THUMBNAIL_ATLAS_TILE_SIZE
        self._trim_images()

        gpu.state.scissor_test_set(True)
        gpu.state.scissor_set(
            int(round(grid_left)), int(round(grid_bottom)),
            max(1, int(round(grid_right - grid_left))),
            max(1, int(round(grid_ceiling - grid_bottom))),
        )
        if not visible_count:
            empty_message = (
                _("Loading asset index…")
                if _asset_scan_is_active()
                else _("No matching MAX assets")
            )
            _browser_draw_text(
                empty_message,
                content_left + content_width * 0.5,
                grid_bottom + available_height * 0.55,
                18.0 * scale,
                _BROWSER_COLORS["muted"],
                align='CENTER',
            )
        else:
            active_index = (
                _asset_selected_global_index if database_mode
                else window_manager.max_asset_active_index)
            for slot in range(first_slot, last_slot):
                index = slot if database_mode else visible[slot]
                column = slot % columns
                row = slot // columns
                x1 = grid_left + column * (cell_width + grid_gap)
                y2 = grid_ceiling + scroll_offset - row * row_stride
                y1 = y2 - cell_height
                if y2 <= grid_bottom or y1 >= grid_ceiling:
                    continue
                bounds = (x1, y1, x1 + cell_width, y2)
                clipped_bounds = (
                    max(bounds[0], grid_left),
                    max(bounds[1], grid_bottom),
                    min(bounds[2], grid_right),
                    min(bounds[3], grid_ceiling),
                )
                selected = index == active_index
                hovered = _browser_hit(*self._mouse, clipped_bounds)
                if selected or hovered:
                    _browser_draw_rect(
                        bounds[0], bounds[1],
                        bounds[2] - bounds[0], bounds[3] - bounds[1],
                        (_BROWSER_COLORS["selected"] if selected
                         else _BROWSER_COLORS["card_hover"]),
                    )
                thumbnail_left = x1 + (cell_width - preview_size) * 0.5
                thumbnail_top = y2 - 4.0 * scale
                thumbnail_bounds = (
                    thumbnail_left,
                    thumbnail_top - preview_size,
                    thumbnail_left + preview_size,
                    thumbnail_top,
                )
                item = (
                    visible_items.get(slot) if database_mode
                    else window_manager.max_asset_entries[index])
                if item is None:
                    continue
                self._draw_thumbnail(item, thumbnail_bounds, scale)
                _browser_draw_text(
                    item.name,
                    x1 + cell_width * 0.5,
                    y1 + 15.0 * scale,
                    10.5 * scale,
                    (_BROWSER_COLORS["text_selected"] if selected
                     else _BROWSER_COLORS["text"]),
                    max_width=cell_width - 8.0 * scale,
                    align='CENTER',
                )
                _browser_draw_text(
                    item.asset_type,
                    x1 + cell_width * 0.5,
                    y1 + 3.0 * scale,
                    9.0 * scale,
                    (_BROWSER_COLORS["text_selected"] if selected
                     else _BROWSER_COLORS["muted"]),
                    max_width=cell_width - 8.0 * scale,
                    align='CENTER',
                )
                if (
                        clipped_bounds[0] < clipped_bounds[2]
                        and clipped_bounds[1] < clipped_bounds[3]):
                    self._hitboxes.append(
                        ('CARD', index, clipped_bounds))
        gpu.state.scissor_test_set(False)

        self._scroll_track_bounds = None
        self._scroll_thumb_bounds = None
        if self._scroll_max > 0.0:
            track_right = width - 3.0 * scale
            track_width = 5.0 * scale
            track_bounds = (
                track_right - track_width, grid_bottom,
                track_right, grid_ceiling,
            )
            track_height = max(1.0, track_bounds[3] - track_bounds[1])
            thumb_height = max(
                24.0 * scale,
                track_height * min(1.0, available_height / total_grid_height),
            )
            thumb_height = min(track_height, thumb_height)
            thumb_travel = max(0.0, track_height - thumb_height)
            thumb_top = (
                track_bounds[3]
                - (scroll_offset / self._scroll_max) * thumb_travel)
            thumb_bounds = (
                track_bounds[0], thumb_top - thumb_height,
                track_bounds[2], thumb_top,
            )
            _browser_draw_rounded_rect(
                track_bounds[0], track_bounds[1],
                track_width, track_height,
                _BROWSER_COLORS["field"],
                radius=track_width * 0.5,
            )
            _browser_draw_rounded_rect(
                thumb_bounds[0], thumb_bounds[1],
                track_width, thumb_height,
                (_BROWSER_COLORS["hover"]
                 if _browser_hit(*self._mouse, thumb_bounds)
                 else _BROWSER_COLORS["muted"]),
                radius=track_width * 0.5,
            )
            self._scroll_track_bounds = track_bounds
            self._scroll_thumb_bounds = thumb_bounds
            self._hitboxes.append(('SCROLL_TRACK', None, track_bounds))
            self._hitboxes.append(('SCROLL_THUMB', None, thumb_bounds))
        gpu.state.blend_set('NONE')
        self._schedule_image_redraw()

    def _run_action(self, context, action, payload):
        window_manager = context.window_manager
        if action != 'SEARCH':
            self._search_active = False
            self._search_select_all = False
        if action == 'SEARCH':
            self._search_active = True
            self._search_select_all = False
        elif action == 'IMPORT_SETTINGS':
            bpy.ops.wm.call_menu(
                'INVOKE_DEFAULT',
                name=MAX_MT_asset_browser_import_settings.bl_idname)
        elif action == 'VIEW_MENU':
            bpy.ops.wm.call_menu(
                'INVOKE_DEFAULT', name=MAX_MT_asset_browser_view.bl_idname)
        elif action == 'SELECT_MENU':
            bpy.ops.wm.call_menu(
                'INVOKE_DEFAULT',
                name=MAX_MT_asset_browser_select_menu.bl_idname)
        elif action == 'PREVIEW_MENU':
            bpy.ops.wm.call_menu(
                'INVOKE_DEFAULT',
                name=MAX_MT_asset_browser_preview.bl_idname)
        elif action == 'ROOT':
            bpy.ops.wm.call_menu(
                'INVOKE_DEFAULT', name=MAX_MT_asset_browser_roots.bl_idname)
        elif action == 'CATEGORY':
            bpy.ops.wm.call_menu(
                'INVOKE_DEFAULT',
                name=MAX_MT_asset_browser_categories.bl_idname)
        elif action == 'CATALOG_CATEGORY':
            if payload == 'ALL' or payload in _asset_category_lookup:
                _expand_asset_category_ancestors(str(payload))
                window_manager.max_asset_category_filter = payload
                _reset_asset_browser_scroll(window_manager)
        elif action == 'CATALOG_TOGGLE':
            _toggle_asset_category(str(payload))
        elif action == 'REFRESH':
            bpy.ops.max_asset.scan(
                'EXEC_DEFAULT', refresh_index=True)
            _reset_asset_browser_scroll(window_manager)
        elif action == 'SETTINGS':
            bpy.ops.max_asset.open_preferences('EXEC_DEFAULT')
        elif action == 'BACK':
            self._exit_requested = True
        elif action == 'CARD':
            if _asset_database_ready():
                _select_virtual_asset(context, int(payload))
            else:
                _select_asset_index(context, int(payload))
            now = time.monotonic()
            if self._last_card == payload and now - self._last_card_time <= 0.35:
                bpy.ops.max_asset.import_selected('EXEC_DEFAULT')
            self._last_card = int(payload)
            self._last_card_time = now

    def modal(self, context, event):
        global _browser_window_pointer, _browser_area_pointer
        global _browser_surface_instance
        if (
                context.window is None
                or context.window.as_pointer() != self._window_pointer):
            return {'PASS_THROUGH'}
        window = _window_by_pointer(
            context.window_manager, self._window_pointer)
        area = _area_by_pointer(window, self._area_pointer)
        if area is None or area.type != 'IMAGE_EDITOR':
            self._finish()
            if _browser_surface_instance is self:
                _browser_surface_instance = None
            if _browser_window_pointer == self._window_pointer:
                _browser_window_pointer = 0
                _browser_area_pointer = 0
            return {'CANCELLED'}

        inside_browser = self._event_inside_browser(area, event)
        pointer_captured = bool(
            self._dragging
            or self._scroll_dragging
            or self._pan_dragging
            or self._pressed_card >= 0
            or self._pressed_context_card >= 0
            or self._pressed_menu is not None)
        if (
                event.type != 'TIMER'
                and not inside_browser
                and not pointer_captured):
            # A Blender modal operator keeps the invocation area in
            # context.area even while the cursor is over another editor.
            # Passing through by actual window coordinates prevents the MAX
            # browser from blocking the rest of the Blender window.
            return {'PASS_THROUGH'}

        if event.type == 'TIMER':
            event_timer = getattr(event, "timer", None)
            if (
                    self._timer is None
                    or (
                        event_timer is not None
                        and event_timer is not self._timer)):
                return {'PASS_THROUGH'}
            if self._dragging:
                _update_asset_drag(context)
                native_cursor = _native_cursor_state()
                if native_cursor is not None and not native_cursor[2]:
                    status = _finish_asset_drag(
                        context, self, import_asset=True)
                    self._dragging = False
                    self._pressed_card = -1
                    self._stop_drag_timer(context.window_manager)
                    if status == "NO_TARGET":
                        self.report(
                            {'INFO'}, _("Drop the asset inside a 3D Viewport"))
                    elif status == "FAILED":
                        self.report({'ERROR'}, getattr(self, "_asset_drop_error", "")
                                    or _("Could not import dropped asset"))
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'MOUSEMOVE':
            previous_mouse = self._mouse
            self._mouse = self._event_browser_mouse(area, event)
            if self._pan_dragging:
                mouse_delta = self._pan_drag_origin_y - self._mouse[1]
                context.window_manager.max_asset_browser_scroll = min(
                    self._scroll_max,
                    max(0.0, self._pan_drag_origin_offset + mouse_delta))
                self._continue_pan_across_window_edge(
                    context, area, event)
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            if self._scroll_dragging:
                track = self._scroll_track_bounds
                thumb = self._scroll_thumb_bounds
                if track is not None and thumb is not None:
                    thumb_height = max(0.0, thumb[3] - thumb[1])
                    travel = max(
                        1.0, (track[3] - track[1]) - thumb_height)
                    mouse_delta = self._scroll_drag_origin_y - self._mouse[1]
                    scroll = (
                        self._scroll_drag_origin_offset
                        + mouse_delta * self._scroll_max / travel)
                    context.window_manager.max_asset_browser_scroll = min(
                        self._scroll_max, max(0.0, scroll))
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            if self._pressed_card >= 0:
                distance = math.hypot(
                    event.mouse_x - self._press_mouse[0],
                    event.mouse_y - self._press_mouse[1],
                )
                if not self._dragging and distance >= 8.0:
                    if _asset_database_ready():
                        item = _virtual_asset_at(
                            context.window_manager, context,
                            self._pressed_card)
                    else:
                        entries = context.window_manager.max_asset_entries
                        item = (
                            entries[self._pressed_card]
                            if self._pressed_card < len(entries) else None)
                    if item is not None:
                        self._dragging = _begin_asset_drag(
                            context, item, self)
                        if self._dragging:
                            self._start_drag_timer(
                                context.window_manager, context.window)
                if self._dragging:
                    _update_asset_drag(context, event)
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            previous_hover = next((
                (action, payload)
                for action, payload, bounds in reversed(self._hitboxes)
                if _browser_hit(*previous_mouse, bounds)
            ), None)
            current_hover = next((
                (action, payload)
                for action, payload, bounds in reversed(self._hitboxes)
                if _browser_hit(*self._mouse, bounds)
            ), None)
            if previous_hover != current_hover:
                area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'MIDDLEMOUSE' and event.value == 'PRESS':
            self._mouse = self._event_browser_mouse(area, event)
            if (
                    self._grid_view_bounds is not None
                    and _browser_hit(*self._mouse, self._grid_view_bounds)):
                self._pan_dragging = True
                self._pan_drag_origin_y = self._mouse[1]
                self._pan_drag_origin_offset = float(
                    context.window_manager.max_asset_browser_scroll)
                self._pressed_card = -1
                self._pressed_context_card = -1
                return {'RUNNING_MODAL'}
        if event.type == 'MIDDLEMOUSE' and event.value == 'RELEASE':
            if self._pan_dragging:
                self._pan_dragging = False
                area.tag_redraw()
                return {'RUNNING_MODAL'}
        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            if self._dragging:
                return {'RUNNING_MODAL'}
            self._mouse = self._event_browser_mouse(area, event)
            if event.ctrl:
                preferences = _preferences(context)
                if preferences is not None:
                    delta = (
                        16 if event.type == 'WHEELUPMOUSE' else -16)
                    preferences.asset_preview_size = max(
                        24, min(
                            360, preferences.asset_preview_size + delta))
                return {'RUNNING_MODAL'}
            if (
                    self._grid_view_bounds is not None
                    and not _browser_hit(
                        *self._mouse, self._grid_view_bounds)):
                return {'RUNNING_MODAL'}
            delta = (
                -self._scroll_step
                if event.type == 'WHEELUPMOUSE'
                else self._scroll_step)
            context.window_manager.max_asset_browser_scroll = min(
                self._scroll_max,
                max(
                    0.0,
                    context.window_manager.max_asset_browser_scroll + delta,
                ),
            )
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
            self._mouse = self._event_browser_mouse(area, event)
            self._pressed_context_card = -1
            for action, payload, bounds in reversed(self._hitboxes):
                if action == 'CARD' and _browser_hit(*self._mouse, bounds):
                    if _asset_database_ready():
                        _select_virtual_asset(context, int(payload))
                    else:
                        _select_asset_index(context, int(payload))
                    self._pressed_context_card = int(payload)
                    area.tag_redraw()
                    return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}
        if event.type == 'RIGHTMOUSE' and event.value == 'RELEASE':
            card = self._pressed_context_card
            self._pressed_context_card = -1
            self._mouse = self._event_browser_mouse(area, event)
            if card >= 0 and inside_browser:
                same_card = any(
                    action == 'CARD' and int(payload) == card
                    and _browser_hit(*self._mouse, bounds)
                    for action, payload, bounds in self._hitboxes)
                if same_card:
                    bpy.ops.wm.call_menu(
                        'INVOKE_DEFAULT',
                        name=MAX_MT_asset_browser_context.bl_idname)
                    return {'RUNNING_MODAL'}
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._mouse = self._event_browser_mouse(area, event)
            self._pressed_menu = None
            for action, payload, bounds in reversed(self._hitboxes):
                if _browser_hit(*self._mouse, bounds):
                    if action in {'SCROLL_THUMB', 'SCROLL_TRACK'}:
                        if action == 'SCROLL_TRACK':
                            track = self._scroll_track_bounds
                            thumb = self._scroll_thumb_bounds
                            if track is not None and thumb is not None:
                                thumb_height = max(0.0, thumb[3] - thumb[1])
                                travel = max(
                                    1.0,
                                    (track[3] - track[1]) - thumb_height,
                                )
                                thumb_center = min(
                                    track[3] - thumb_height * 0.5,
                                    max(
                                        track[1] + thumb_height * 0.5,
                                        self._mouse[1],
                                    ),
                                )
                                ratio = (
                                    (track[3] - thumb_height * 0.5
                                     - thumb_center) / travel)
                                context.window_manager.max_asset_browser_scroll = (
                                    min(1.0, max(0.0, ratio))
                                    * self._scroll_max)
                        self._scroll_dragging = True
                        self._scroll_drag_origin_y = self._mouse[1]
                        self._scroll_drag_origin_offset = float(
                            context.window_manager.max_asset_browser_scroll)
                        self._pressed_card = -1
                        area.tag_redraw()
                        return {'RUNNING_MODAL'}
                    if action == 'CARD':
                        if _asset_database_ready():
                            _select_virtual_asset(context, int(payload))
                        else:
                            _select_asset_index(context, int(payload))
                        self._pressed_card = int(payload)
                        self._press_mouse = (event.mouse_x, event.mouse_y)
                        self._dragging = False
                        self._search_active = False
                        self._search_select_all = False
                        area.tag_redraw()
                        return {'RUNNING_MODAL'}
                    if action in _BROWSER_MENU_ACTIONS:
                        # Open Blender menus on RELEASE.  Calling call_menu
                        # while the button is still held puts the popup into
                        # press-drag-release mode and closes it immediately.
                        self._pressed_menu = (action, payload, bounds)
                        self._search_active = False
                        self._search_select_all = False
                        area.tag_redraw()
                        return {'RUNNING_MODAL'}
                    self._run_action(context, action, payload)
                    if self._exit_requested:
                        _restore_browser_area(suppress_native=True)
                        return {'CANCELLED'}
                    area.tag_redraw()
                    return {'RUNNING_MODAL'}
            self._pressed_card = -1
            self._search_active = False
            self._search_select_all = False
            area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self._scroll_dragging:
                self._scroll_dragging = False
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            if self._pressed_menu is not None:
                action, payload, bounds = self._pressed_menu
                self._pressed_menu = None
                self._mouse = self._event_browser_mouse(area, event)
                if inside_browser and _browser_hit(*self._mouse, bounds):
                    self._run_action(context, action, payload)
                    area.tag_redraw()
                    return {'RUNNING_MODAL'}
                area.tag_redraw()
                return (
                    {'RUNNING_MODAL'} if inside_browser
                    else {'PASS_THROUGH'})
            if self._pressed_card >= 0:
                pressed_card = self._pressed_card
                self._pressed_card = -1
                if self._dragging:
                    _update_asset_drag(context, event)
                    status = _finish_asset_drag(
                        context, self, import_asset=True)
                    self._dragging = False
                    self._stop_drag_timer(context.window_manager)
                    if status == "NO_TARGET":
                        self.report(
                            {'INFO'}, _("Drop the asset inside a 3D Viewport"))
                    elif status == "FAILED":
                        self.report({'ERROR'}, getattr(self, "_asset_drop_error", "")
                                    or _("Could not import dropped asset"))
                elif not inside_browser:
                    area.tag_redraw()
                    return {'PASS_THROUGH'}
                else:
                    self._run_action(context, 'CARD', pressed_card)
                    if self._exit_requested:
                        _restore_browser_area(suppress_native=True)
                        return {'CANCELLED'}
                area.tag_redraw()
                return {'RUNNING_MODAL'}

        if event.type == 'F' and event.ctrl and event.value == 'PRESS':
            self._search_active = True
            self._search_select_all = True
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if self._search_active and event.value == 'PRESS':
            window_manager = context.window_manager
            query = window_manager.max_asset_search
            command_modifier = bool(
                getattr(event, "ctrl", False)
                or getattr(event, "oskey", False))
            if command_modifier and event.type == 'A':
                self._search_select_all = True
            elif command_modifier and event.type in {'C', 'INSERT'}:
                try:
                    window_manager.clipboard = query
                except (AttributeError, RuntimeError, TypeError):
                    pass
            elif command_modifier and event.type == 'X':
                try:
                    window_manager.clipboard = query
                except (AttributeError, RuntimeError, TypeError):
                    pass
                window_manager.max_asset_search = ""
                self._search_select_all = False
            elif (
                    (command_modifier and event.type == 'V')
                    or (getattr(event, "shift", False)
                        and event.type == 'INSERT')):
                try:
                    pasted = str(window_manager.clipboard or "")
                except (AttributeError, RuntimeError, TypeError):
                    pasted = ""
                # Search is a single-line field.  Match Blender text fields by
                # accepting Unicode clipboard text while folding line breaks.
                pasted = " ".join(pasted.replace("\r", "\n").split("\n"))
                window_manager.max_asset_search = (
                    pasted if self._search_select_all else query + pasted)
                self._search_select_all = False
            elif event.type == 'BACK_SPACE':
                window_manager.max_asset_search = (
                    "" if self._search_select_all else query[:-1])
                self._search_select_all = False
            elif event.type == 'DEL':
                window_manager.max_asset_search = ""
                self._search_select_all = False
            elif event.type in {'RET', 'NUMPAD_ENTER'}:
                self._search_active = False
                self._search_select_all = False
            elif event.type == 'ESC':
                self._search_active = False
                self._search_select_all = False
            elif (
                    not command_modifier
                    and event.ascii
                    and event.ascii.isprintable()):
                window_manager.max_asset_search = (
                    event.ascii if self._search_select_all
                    else query + event.ascii)
                self._search_select_all = False
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'ESC':
            self._pressed_menu = None
            if self._dragging:
                _finish_asset_drag(context, self, import_asset=False)
                self._dragging = False
                self._pressed_card = -1
                self._stop_drag_timer(context.window_manager)
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            _restore_browser_area(suppress_native=True)
            return {'CANCELLED'}
        return {'PASS_THROUGH'}


class MAX_OT_asset_browser_open(bpy.types.Operator):
    bl_idname = "max_asset.open_browser"
    bl_label = "Open Max Asset"
    bl_description = (
        "Open Max Asset in a separate window from the 3D Viewport, or use "
        "the current native Asset Browser area"
    )

    root_path: StringProperty(
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def execute(self, context):
        root = self.root_path
        use_current_area = bool(
            context.area is not None
            and context.area.type == 'FILE_BROWSER'
            and getattr(context.space_data, "browse_mode", "") == 'ASSETS'
        )
        if not root and use_current_area:
            root = _max_root_from_native_asset_browser(
                context.space_data, context)
        opened = (
            _open_browser_in_area(context, native_root=root)
            if use_current_area else
            _open_browser_in_new_window(context, native_root=root)
        )
        if not opened:
            self.report(
                {'ERROR'},
                _("Could not open the Max Asset Browser"),
            )
            return {'CANCELLED'}
        return {'FINISHED'}


class MAX_OT_asset_browser_back(bpy.types.Operator):
    bl_idname = "max_asset.back_to_asset_browser"
    bl_label = "Back to Asset Browser"
    bl_description = (
        "Close the separate Max Browser window or restore its Asset Browser"
    )

    @classmethod
    def poll(cls, context):
        return _browser_window_is_open(context.window_manager)

    def execute(self, context):
        del context
        return ({'FINISHED'} if _restore_browser_area(suppress_native=True)
                else {'CANCELLED'})


class MAX_OT_native_asset_library_sync(bpy.types.Operator):
    bl_idname = "max_asset.sync_native_libraries"
    bl_label = "Sync Max Asset Libraries"
    bl_description = (
        "Synchronize opted-in MAX paths with Blender's native Asset Libraries"
    )

    def execute(self, context):
        added, updated, removed = sync_native_asset_libraries(context)
        self.report(
            {'INFO'},
            _("Max Asset libraries: %d added, %d synced, %d removed")
            % (added, updated, removed),
        )
        return {'FINISHED'}


class MAX_PT_asset_browser(bpy.types.Panel):
    bl_idname = "MAX_PT_asset_browser"
    bl_label = "Asset Browser"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Max Asset"
    bl_order = 1

    @classmethod
    def poll(cls, context):
        return viewport_n_panel_enabled(context)

    def draw(self, context):
        layout = self.layout
        window_manager = context.window_manager
        history = window_manager.max_asset_history_entries
        has_history = bool(history)

        controls = layout.box()
        toolbar = controls.column(align=True)
        toolbar.scale_y = 1.3
        toolbar.operator(
            MAX_OT_asset_browser_open.bl_idname,
            text=_("Open Max Asset"), translate=False,
            icon='ASSET_MANAGER',
        )
        toolbar.operator(
            MAX_OT_asset_open_preferences.bl_idname,
            text=_("Asset Settings"), translate=False,
            icon='PREFERENCES',
        )
        history_header = controls.row(align=True)
        history_header.label(text=_("Import History"), translate=False, icon='RECOVER_LAST')

        if has_history:
            grid = layout.box()
            grid.template_icon_view(
                window_manager,
                "max_asset_history_selection",
                show_labels=True,
                scale=5.0,
                scale_popup=5.0,
            )

        actions_box = layout.box()
        actions = actions_box.column(align=True)
        actions.scale_y = 1.3
        import_action = actions.row(align=True)
        from .background_import import background_import_busy
        use_background = background_import_enabled(context)
        import_action.enabled = bool(
            has_history
            and not (use_background and background_import_busy()))
        import_action.operator(
            MAX_OT_asset_import.bl_idname,
            text=_("Import Selected"), translate=False,
            icon='IMPORT',
        )
        reveal = actions.row(align=True)
        reveal.enabled = has_history
        reveal.operator(
            MAX_OT_asset_open_folder.bl_idname,
            text=_("Show in Explorer"), translate=False,
            icon='FILE_FOLDER',
        )
        from .import_max import pending_world_environment
        descriptor = pending_world_environment(context.scene)
        if descriptor is not None:
            environment_box = layout.box()
            environment_box.label(
                text=_("World Environment"), translate=False, icon='WORLD')
            environment = environment_box.column(align=True)
            environment.scale_y = 1.3
            environment.operator(
                MAX_OT_restore_world_environment.bl_idname,
                text=_("Restore World Environment"), translate=False,
                icon='WORLD',
            )


class MAX_PT_native_asset_source(bpy.types.Panel):
    """Contextual entry shown beneath Blender's native catalog tree."""

    bl_idname = "MAX_PT_native_asset_source"
    bl_label = "Max Asset"
    bl_space_type = 'FILE_BROWSER'
    bl_region_type = 'TOOLS'
    bl_order = 1000
    bl_options = {'HIDE_HEADER'}

    @classmethod
    def poll(cls, context):
        return bool(_max_root_from_native_asset_browser(
            getattr(context, "space_data", None), context))

    def draw(self, context):
        root = _max_root_from_native_asset_browser(
            context.space_data, context)
        column = self.layout.column(align=True)
        column.scale_y = 1.25
        operator = column.operator(
            MAX_OT_asset_browser_open.bl_idname,
            text=_("Open Max Browser"), translate=False,
            icon='ASSET_MANAGER',
        )
        operator.root_path = root


class MAX_PT_native_asset_tools(bpy.types.Panel):
    bl_idname = "MAX_PT_native_asset_tools"
    bl_label = "Max Asset"
    bl_space_type = 'FILE_BROWSER'
    bl_region_type = 'TOOL_PROPS'
    bl_order = 1000

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return bool(
            not viewport_n_panel_enabled(context)
            and space and space.type == 'FILE_BROWSER'
            and space.browse_mode == 'ASSETS')

    def draw(self, context):
        MAX_PT_asset_browser.draw(self, context)


_CLASSES = (
    MAX_PG_asset_path,
    MAX_PG_asset_entry,
    MAX_UL_asset_paths,
    MAX_UL_assets,
    MAX_OT_asset_path_add,
    MAX_OT_asset_path_remove,
    MAX_OT_asset_path_move,
    MAX_OT_asset_path_open,
    MAX_OT_asset_scan,
    MAX_OT_asset_drop_material,
    MAX_OT_asset_drop_import,
    MAX_OT_asset_bake_all_previews,
    MAX_OT_asset_rebake_selected_preview,
    MAX_OT_asset_delete_baked_preview,
    MAX_OT_asset_delete_all_baked_previews,
    MAX_OT_asset_import,
    MAX_OT_asset_open_folder,
    MAX_OT_asset_open_preferences,
    MAX_OT_relink_missing_textures,
    MAX_OT_restore_world_environment,
    MAX_OT_asset_browser_select,
    MAX_OT_asset_sidebar_page,
    MAX_OT_asset_browser_set_root,
    MAX_MT_asset_browser_roots,
    MAX_OT_asset_browser_set_category,
    MAX_OT_asset_browser_category_page,
    MAX_MT_asset_browser_categories,
    MAX_MT_asset_browser_material_mode,
    MAX_MT_asset_browser_import_settings,
    MAX_MT_asset_browser_preview,
    MAX_MT_asset_browser_context,
    MAX_MT_asset_browser_view,
    MAX_MT_asset_browser_select_menu,
    MAX_OT_asset_browser_surface,
    MAX_OT_asset_browser_open,
    MAX_OT_asset_browser_back,
    MAX_OT_native_asset_library_sync,
    MAX_OT_preferences_toggle_settings,
    MAX_OT_preferences_toggle_import,
    MAX_OT_preferences_toggle_paths,
    MAX_AP_preferences,
    MAX_PT_asset_browser,
    MAX_PT_native_asset_source,
    MAX_PT_native_asset_tools,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.max_asset_entries = CollectionProperty(
        type=MAX_PG_asset_entry,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_history_entries = CollectionProperty(
        type=MAX_PG_asset_entry,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_history_active_index = IntProperty(
        default=0,
        min=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_active_index = IntProperty(
        default=0,
        min=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_browser_page = IntProperty(
        default=0,
        min=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_category_page = IntProperty(
        default=0,
        min=0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_browser_scroll = FloatProperty(
        default=0.0,
        min=0.0,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_search = StringProperty(
        name="Search Assets",
        options={'TEXTEDIT_UPDATE', 'SKIP_SAVE'},
        update=_asset_search_updated,
    )
    bpy.types.WindowManager.max_asset_scan_status = StringProperty(
        name="Asset Scan Status",
        default="",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_preview_bake_status = StringProperty(
        name="Material Preview Bake Status",
        default="",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_root_filter = EnumProperty(
        name="Asset Path",
        description="Show assets from all paths or one configured path",
        items=_asset_root_filter_items,
        options={'SKIP_SAVE'},
        update=_asset_root_filter_updated,
    )
    bpy.types.WindowManager.max_asset_category_filter = StringProperty(
        name="Category",
        description="Show assets from all or one subfolder category",
        default='ALL',
        options={'SKIP_SAVE'},
        update=_asset_category_filter_updated,
    )
    bpy.types.WindowManager.max_asset_selection = EnumProperty(
        name="MAX Assets",
        items=_asset_enum_items,
        get=_get_asset_selection,
        set=_set_asset_selection,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    bpy.types.WindowManager.max_asset_history_selection = EnumProperty(
        name="Imported MAX Models",
        items=_asset_history_enum_items,
        get=_get_asset_history_selection,
        set=_set_asset_history_selection,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    sync_native_asset_libraries(bpy.context)
    if not bpy.app.timers.is_registered(_native_asset_bridge_watch):
        bpy.app.timers.register(
            _native_asset_bridge_watch,
            first_interval=0.75,
            persistent=True,
        )


def unregister():
    global _preview_collection, _browser_window_pointer
    global _browser_area_pointer, _browser_return_state
    global _browser_surface_instance
    global _asset_enum_cache, _asset_enum_cache_key
    global _n_panel_preview_icon_indices
    global _asset_history_records, _asset_history_revision
    global _asset_history_enum_cache, _asset_history_enum_cache_key
    global _asset_history_preview_icon_indices
    global _asset_root_enum_cache
    global _asset_category_enum_cache, _asset_category_enum_cache_key
    global _asset_category_lookup, _asset_category_node_lookup
    global _asset_category_tree_nodes, _asset_category_all_count
    global _asset_category_flat_total
    global _asset_category_expanded, _asset_category_seen_nodes
    global _visible_asset_cache_key, _visible_asset_cache
    global _visible_asset_cache_set
    _browser_status_templates.clear()
    _release_selected_material_preview()
    _stop_asset_scan()
    _stop_embedded_preview_jobs()
    _stop_virtual_page_preload()
    _stop_material_preview_processes()
    _cancel_owned_timers()
    _clear_asset_drop()
    _clear_asset_database_state()
    if _browser_window_pointer:
        # Blender calls Add-on unregister from WM_exit_ex after the active
        # workspace has already started shutting down.  Restoring editor types
        # or region visibility here invokes ED_area_init without a live
        # workspace and can crash Blender with an access violation.  Dispose
        # only the Python/GPU surface; Blender owns and destroys the window and
        # areas during exit.  The normal Back/Close operators still restore the
        # editor while Blender is running.
        _safe_finish_browser_surface(_browser_surface_instance)
        _browser_surface_instance = None
        _browser_window_pointer = 0
        _browser_area_pointer = 0
        _browser_return_state = None
    if bpy.app.timers.is_registered(_browser_surface_watch):
        bpy.app.timers.unregister(_browser_surface_watch)
    if bpy.app.timers.is_registered(_native_asset_bridge_watch):
        bpy.app.timers.unregister(_native_asset_bridge_watch)
    _native_bridge_suppressed.clear()
    remove_native_asset_libraries(bpy.context)
    if _preview_collection is not None:
        bpy.utils.previews.remove(_preview_collection)
        _preview_collection = None
    _asset_enum_cache = []
    _asset_enum_cache_key = None
    _n_panel_preview_icon_indices = set()
    _asset_history_records = OrderedDict()
    _asset_history_revision = 0
    _asset_history_enum_cache = []
    _asset_history_enum_cache_key = None
    _asset_history_preview_icon_indices = set()
    _asset_root_enum_cache = []
    _asset_category_enum_cache = []
    _asset_category_enum_cache_key = None
    _asset_category_lookup = {}
    _asset_category_node_lookup = {}
    _asset_category_tree_nodes = ()
    _asset_category_tree_rows_cache.clear()
    _asset_category_all_count = 0
    _asset_category_flat_total = 0
    _asset_category_expanded = set()
    _asset_category_seen_nodes = set()
    _visible_asset_cache_key = None
    _visible_asset_cache = ()
    _visible_asset_cache_set = frozenset()
    del bpy.types.WindowManager.max_asset_history_selection
    del bpy.types.WindowManager.max_asset_selection
    del bpy.types.WindowManager.max_asset_category_filter
    del bpy.types.WindowManager.max_asset_root_filter
    del bpy.types.WindowManager.max_asset_preview_bake_status
    del bpy.types.WindowManager.max_asset_scan_status
    del bpy.types.WindowManager.max_asset_search
    del bpy.types.WindowManager.max_asset_browser_scroll
    del bpy.types.WindowManager.max_asset_category_page
    del bpy.types.WindowManager.max_asset_browser_page
    del bpy.types.WindowManager.max_asset_active_index
    del bpy.types.WindowManager.max_asset_history_active_index
    del bpy.types.WindowManager.max_asset_history_entries
    del bpy.types.WindowManager.max_asset_entries
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
