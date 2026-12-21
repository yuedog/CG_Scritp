# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Persistent archive-image catalogue and cross-window texture browser."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
import hashlib
import math
import os
import time
from typing import Any, Iterable

import bpy
import gpu
from bpy.app.handlers import persistent
from bpy.props import EnumProperty, IntProperty, StringProperty
from gpu_extras.presets import draw_texture_2d
from mathutils import Vector

from . import asset_browser, material_graph, temp_storage
from .i18n import _


ARCHIVE_IMAGE_TAG = "io_scene_max_archive_image"
ARCHIVE_CATALOG_TAG = "io_scene_max_archive_catalog"
ARCHIVE_KEY = "io_scene_max_archive_key"
ARCHIVE_SOURCE = "io_scene_max_archive_source"
ARCHIVE_CACHE_ROOT = "io_scene_max_archive_cache_root"
ARCHIVE_RELATIVE_PATH = "io_scene_max_archive_relative_path"
ARCHIVE_LOAD_ERROR = "io_scene_max_archive_load_error"

IMAGE_EXTENSIONS = frozenset({
    ".bmp", ".cin", ".dds", ".dpx", ".exr", ".gif", ".hdr",
    ".jpeg", ".jpg", ".png", ".psd", ".tga", ".tif", ".tiff",
    ".webp",
})

_archive_enum_cache = []
_texture_browser_window_pointer = 0
_texture_browser_surface_instance = None
_texture_drop_state = None
_texture_drop_handle = None
_archive_save_repair_active = False
_last_archive_repair_report = None


def _property_get(owner: Any, name: str, default: Any = None) -> Any:
    try:
        return owner.get(name, default)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return default


def _property_set(owner: Any, name: str, value: Any) -> None:
    try:
        owner[name] = value
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass


def _canonical_path(value: os.PathLike[str] | str | None) -> str:
    if not value:
        return ""
    return os.path.normcase(os.path.abspath(os.fspath(value)))


def archive_source_key(archive_path: os.PathLike[str] | str) -> str:
    canonical = _canonical_path(archive_path)
    digest = hashlib.sha1(canonical.encode(
        "utf-8", errors="surrogatepass")).hexdigest()[:20]
    return f"ARCHIVE_{digest}"


def _image_source_path(image: Any) -> str:
    tagged = str(_property_get(
        image, "io_scene_max_source_path", "") or "")
    if tagged:
        return _canonical_path(tagged)
    try:
        return _canonical_path(bpy.path.abspath(image.filepath))
    except (AttributeError, ReferenceError, RuntimeError):
        return ""


def _catalog_images() -> list[Any]:
    return [
        image for image in bpy.data.images
        if bool(_property_get(image, ARCHIVE_IMAGE_TAG, False))
        and bool(_property_get(image, ARCHIVE_CATALOG_TAG, False))
    ]


def copy_archive_metadata(source: Any, target: Any, *, catalog=False) -> None:
    """Copy persistent archive provenance onto a role-specific image."""

    for name in (
            ARCHIVE_KEY, ARCHIVE_SOURCE, ARCHIVE_CACHE_ROOT,
            ARCHIVE_RELATIVE_PATH):
        value = _property_get(source, name, "")
        if value:
            _property_set(target, name, value)
    _property_set(target, ARCHIVE_IMAGE_TAG, True)
    _property_set(target, ARCHIVE_CATALOG_TAG, bool(catalog))


@dataclass
class ArchiveImageLoadReport:
    archive_path: str
    cache_root: str
    archive_key: str
    discovered: int = 0
    loaded: int = 0
    reused: int = 0
    placeholders: int = 0
    errors: list[str] = field(default_factory=list)


def _existing_catalog_image(
        key: str, relative_path: str, cache_root: str) -> Any:
    relative = str(relative_path).casefold()
    cache = _canonical_path(cache_root)
    return next((
        image for image in _catalog_images()
        if str(_property_get(image, ARCHIVE_KEY, "")) == key
        and str(_property_get(
            image, ARCHIVE_RELATIVE_PATH, "")).casefold() == relative
        and _canonical_path(_property_get(
            image, ARCHIVE_CACHE_ROOT, "")) == cache
    ), None)


def load_archive_images(
        cache_directory: os.PathLike[str] | str,
        archive_path: os.PathLike[str] | str, *,
        window_manager=None) -> ArchiveImageLoadReport:
    """Load every supported image below an extracted archive into Blender."""

    root = Path(cache_directory).expanduser().resolve()
    source = Path(archive_path).expanduser().resolve()
    key = archive_source_key(source)
    report = ArchiveImageLoadReport(
        archive_path=str(source), cache_root=str(root), archive_key=key)
    if not root.is_dir():
        report.errors.append(f"Archive image root is unavailable: {root}")
        return report

    paths = sorted((
        path for path in root.rglob("*")
        if path.is_file() and path.suffix.casefold() in IMAGE_EXTENSIONS
    ), key=lambda path: str(path.relative_to(root)).casefold())
    report.discovered = len(paths)
    for filepath in paths:
        relative = filepath.relative_to(root).as_posix()
        image = _existing_catalog_image(key, relative, str(root))
        if (
                image is not None
                and filepath.suffix.casefold() == ".gif"
                and not bool(_property_get(
                    image, material_graph.BITMAP_STATIC_GIF, False))):
            # Replace catalogue entries created by older versions.  Packed
            # MOVIE-backed GIF datablocks become unreadable after archive
            # cleanup; the material loader creates a packed PNG first frame.
            _property_set(image, ARCHIVE_CATALOG_TAG, False)
            try:
                image.use_fake_user = False
            except (AttributeError, ReferenceError, RuntimeError):
                pass
            image = None
        if image is not None:
            report.reused += 1
            if filepath.suffix.casefold() != ".gif":
                try:
                    image.filepath = str(filepath)
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
        else:
            try:
                if filepath.suffix.casefold() == ".gif":
                    image = material_graph._load_role_image(
                        bpy, str(filepath), False)
                else:
                    image = bpy.data.images.load(
                        str(filepath), check_existing=True)
                report.loaded += 1
            except (OSError, RuntimeError, ValueError) as exc:
                # Keep the file visible in the catalogue even if Blender's
                # current image backend cannot decode it.
                image = bpy.data.images.new(
                    f"{filepath.name} (Unavailable)",
                    width=1, height=1, alpha=True)
                image.generated_color = (0.18, 0.025, 0.025, 1.0)
                image.filepath = str(filepath)
                _property_set(image, ARCHIVE_LOAD_ERROR, str(exc))
                report.placeholders += 1
                report.errors.append(f"{relative}: {exc}")

        try:
            image.use_fake_user = True
        except (AttributeError, ReferenceError, RuntimeError):
            pass
        _property_set(image, ARCHIVE_IMAGE_TAG, True)
        _property_set(image, ARCHIVE_CATALOG_TAG, True)
        _property_set(image, ARCHIVE_KEY, key)
        _property_set(image, ARCHIVE_SOURCE, str(source))
        _property_set(image, ARCHIVE_CACHE_ROOT, str(root))
        _property_set(image, ARCHIVE_RELATIVE_PATH, relative)
        _property_set(
            image, "io_scene_max_source_path", _canonical_path(filepath))
        _property_set(image, material_graph.BITMAP_NON_COLOR, False)

    window_manager = window_manager or getattr(bpy.context, "window_manager", None)
    if window_manager is not None and hasattr(
            window_manager, "max_texture_archive_filter"):
        try:
            window_manager.max_texture_archive_filter = key
            window_manager.max_texture_browser_page = 0
        except (AttributeError, TypeError, ValueError):
            pass
    return report


@dataclass
class ArchiveImageRepairReport:
    """Result of restoring archive-backed images whose cache was removed."""

    scanned: int = 0
    candidates: int = 0
    repaired: int = 0
    reused_packed: int = 0
    extracted_archives: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.candidates == self.repaired and not self.errors


def _safe_archive_relative_path(value: Any) -> str:
    text = str(value or "").replace("\\", "/")
    path = PurePosixPath(text)
    if (
            not text or path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts)):
        return ""
    return path.as_posix()


def _archive_recovery_sources() -> dict[str, dict[str, Any]]:
    sources = {}
    for image in tuple(bpy.data.images):
        if not (
                bool(_property_get(image, ARCHIVE_IMAGE_TAG, False))
                and bool(_property_get(image, ARCHIVE_CATALOG_TAG, False))):
            continue
        root_text = str(_property_get(image, ARCHIVE_CACHE_ROOT, "") or "")
        source_text = str(_property_get(image, ARCHIVE_SOURCE, "") or "")
        if not root_text or not source_text:
            continue
        root = Path(root_text).expanduser().resolve(strict=False)
        archive = Path(source_text).expanduser().resolve(strict=False)
        if archive.suffix.casefold() not in {".zip", ".maxzip", ".7z", ".rar"}:
            continue
        sources.setdefault(_canonical_path(root), {
            "root": root,
            "archive": archive,
        })
    return sources


def _image_recovery_key(
        image: Any, sources: dict[str, dict[str, Any]]) -> tuple[str, str] | None:
    explicit_root = _canonical_path(_property_get(
        image, ARCHIVE_CACHE_ROOT, ""))
    record = sources.get(explicit_root)
    root_key = explicit_root if record is not None else ""
    paths = temp_storage.image_source_paths(image, bpy_module=bpy)
    if record is None:
        for candidate_key, candidate in sorted(
                sources.items(), key=lambda item: len(item[0]), reverse=True):
            if any(temp_storage.is_within_directory(
                    path, candidate["root"]) for path in paths):
                root_key = candidate_key
                record = candidate
                break
    if record is None:
        return None

    relative = ""
    if explicit_root == root_key:
        relative = _safe_archive_relative_path(_property_get(
            image, ARCHIVE_RELATIVE_PATH, ""))
    if not relative:
        for path in paths:
            if not temp_storage.is_within_directory(path, record["root"]):
                continue
            try:
                value = os.path.relpath(str(path), str(record["root"]))
            except ValueError:
                continue
            relative = _safe_archive_relative_path(value)
            if relative:
                break
    return (root_key, relative) if relative else None


def _packed_image_payload(image: Any) -> bytes:
    if not temp_storage.image_is_packed(image):
        return b""
    try:
        packed_files = tuple(getattr(image, "packed_files", ()))
        packed_file = packed_files[0] if packed_files else image.packed_file
        packed_file = getattr(packed_file, "packed_file", None) or packed_file
        payload = bytes(packed_file.data)
        return payload if len(payload) == int(packed_file.size) else b""
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return b""


def _recovery_file(
        cache_directory: Path, relative_path: str) -> Path | None:
    parts = PurePosixPath(relative_path).parts
    candidate = cache_directory.joinpath(*parts).resolve(strict=False)
    if (temp_storage.is_within_directory(candidate, cache_directory)
            and candidate.is_file()):
        return candidate
    filename = PurePosixPath(relative_path).name.casefold()
    matches = [
        path for path in cache_directory.rglob("*")
        if path.is_file() and path.name.casefold() == filename
    ]
    return matches[0] if len(matches) == 1 else None


def repair_missing_archive_images() -> ArchiveImageRepairReport:
    """Restore and embed images left by an older deleted archive cache.

    Catalogue images retain the original archive and relative member path.
    Material images are associated through their tagged path or live Blender
    filepath, allowing an old .blend to repair itself without reimporting its
    geometry.
    """

    from . import zip_support

    report = ArchiveImageRepairReport()
    sources = _archive_recovery_sources()
    if not sources:
        return report

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for image in tuple(bpy.data.images):
        report.scanned += 1
        key = _image_recovery_key(image, sources)
        if key is not None:
            root_key, relative = key
            group = groups.setdefault(
                (root_key, relative.casefold()), {
                    "root_key": root_key,
                    "relative": relative,
                    "images": [],
                })
            group["images"].append(image)

    pending = []
    for group in groups.values():
        images = group["images"]
        targets = [
            image for image in images
            if str(getattr(image, "source", "")).upper() != "GENERATED"
            and not temp_storage.image_is_packed(image)
        ]
        if not targets:
            continue
        report.candidates += len(targets)
        payload = next((
            data for image in images
            if (data := _packed_image_payload(image))
        ), b"")
        unresolved = []
        for image in targets:
            if payload:
                try:
                    temp_storage.pack_image_bytes(image, payload)
                    report.repaired += 1
                    report.reused_packed += 1
                    continue
                except (ReferenceError, RuntimeError, TypeError, ValueError):
                    pass
            for source in temp_storage.image_source_paths(
                    image, bpy_module=bpy):
                if not source.is_file():
                    continue
                try:
                    temp_storage.pack_image_file(image, source)
                    report.repaired += 1
                    break
                except (OSError, ReferenceError, RuntimeError, TypeError,
                        ValueError):
                    continue
            if not temp_storage.image_is_packed(image):
                unresolved.append(image)
        if unresolved:
            pending.append((
                group["root_key"], group["relative"], unresolved))

    if not pending:
        return report

    recovery_root = temp_storage.storage_root(
        "archive_repair_jobs", bpy_module=bpy)
    session_root = recovery_root / f"process-{os.getpid():x}"
    session_root.mkdir(parents=True, exist_ok=True)
    prepared_by_archive = {}
    try:
        for root_key, relative_path, targets in pending:
            record = sources[root_key]
            archive = record["archive"]
            archive_key = _canonical_path(archive)
            if archive_key in prepared_by_archive:
                prepared = prepared_by_archive[archive_key]
                if prepared is None:
                    continue
            else:
                if not archive.is_file():
                    report.errors.append(
                        f"Original archive is missing: {archive}")
                    prepared_by_archive[archive_key] = None
                    continue
                try:
                    prepared = zip_support.prepare_archive(
                        archive, session_root)
                    prepared_by_archive[archive_key] = prepared
                    report.extracted_archives += 1
                except (OSError, ValueError, zip_support.MaxZipError) as exc:
                    report.errors.append(f"{archive.name}: {exc}")
                    prepared_by_archive[archive_key] = None
                    continue
            source = _recovery_file(
                prepared.cache_directory, relative_path)
            if source is None:
                report.errors.append(
                    f"{archive.name}: texture not found: {relative_path}")
                continue
            try:
                payload = source.read_bytes()
            except OSError as exc:
                report.errors.append(f"{source.name}: {exc}")
                continue
            for image in targets:
                try:
                    temp_storage.pack_image_bytes(image, payload)
                    _property_set(image, ARCHIVE_IMAGE_TAG, True)
                    _property_set(image, ARCHIVE_CATALOG_TAG, bool(
                        _property_get(image, ARCHIVE_CATALOG_TAG, False)))
                    _property_set(image, ARCHIVE_SOURCE, str(archive))
                    _property_set(image, ARCHIVE_CACHE_ROOT, str(
                        record["root"]))
                    _property_set(image, ARCHIVE_RELATIVE_PATH, relative_path)
                    report.repaired += 1
                except (ReferenceError, RuntimeError, TypeError, ValueError) as exc:
                    report.errors.append(f"{image.name}: {exc}")
    finally:
        for prepared in filter(None, prepared_by_archive.values()):
            try:
                zip_support.remove_prepared_archive(
                    prepared.cache_directory, session_root)
            except (OSError, ValueError, zip_support.MaxZipError) as exc:
                report.errors.append(
                    f"Could not remove repair files: {exc}")
        try:
            session_root.rmdir()
        except OSError:
            pass
    return report


def last_archive_image_repair_report() -> ArchiveImageRepairReport | None:
    return _last_archive_repair_report


@persistent
def _save_pre_repair_archive_images(_unused):
    global _archive_save_repair_active, _last_archive_repair_report
    if _archive_save_repair_active:
        return
    _archive_save_repair_active = True
    try:
        report = repair_missing_archive_images()
        _last_archive_repair_report = report
        if report.repaired:
            print(
                "MaxAsset: restored and packed "
                f"{report.repaired} archive image(s) before saving")
        if report.errors:
            print(
                "MaxAsset: could not repair every archive image: "
                + report.errors[0])
    except Exception as exc:
        print(
            f"MaxAsset: archive image save repair failed: {exc}")
    finally:
        _archive_save_repair_active = False


def _archive_filter_items(window_manager, context):
    del window_manager, context
    global _archive_enum_cache
    sources = {}
    for image in _catalog_images():
        key = str(_property_get(image, ARCHIVE_KEY, "") or "")
        source = str(_property_get(image, ARCHIVE_SOURCE, "") or "")
        if key and source:
            sources.setdefault(key, source)
    items = [('ALL', "All Imported Archives", "Show every imported archive", 0)]
    for key, source in sorted(
            sources.items(), key=lambda item: Path(item[1]).name.casefold()):
        items.append((
            key,
            Path(source).name or source,
            source,
            len(items),
        ))
    _archive_enum_cache = items
    return _archive_enum_cache


def _texture_filter_updated(window_manager, context):
    del context
    window_manager.max_texture_browser_page = 0
    visible = visible_archive_images(window_manager)
    if (visible and bpy.data.images.get(
            window_manager.max_texture_active_image) not in visible):
        window_manager.max_texture_active_image = visible[0].name


def visible_archive_images(window_manager=None) -> list[Any]:
    window_manager = window_manager or bpy.context.window_manager
    selected = str(getattr(
        window_manager, "max_texture_archive_filter", 'ALL'))
    query = str(getattr(
        window_manager, "max_texture_search", "")).strip().casefold()
    images = []
    for image in _catalog_images():
        if (selected != 'ALL' and str(_property_get(
                image, ARCHIVE_KEY, "")) != selected):
            continue
        searchable = " ".join((
            image.name,
            str(_property_get(image, ARCHIVE_RELATIVE_PATH, "") or ""),
            str(_property_get(image, ARCHIVE_SOURCE, "") or ""),
        )).casefold()
        if query and query not in searchable:
            continue
        images.append(image)
    return sorted(images, key=lambda image: (
        Path(str(_property_get(image, ARCHIVE_SOURCE, "") or "")).name.casefold(),
        str(_property_get(
            image, ARCHIVE_RELATIVE_PATH, image.name)).casefold(),
        image.name.casefold(),
    ))


def _archive_label(window_manager) -> str:
    selected = window_manager.max_texture_archive_filter
    for identifier, label, _description, _number in _archive_filter_items(
            window_manager, bpy.context):
        if identifier == selected:
            return label
    return "All Imported Archives"


def _used_image_source_paths() -> set[str]:
    used = set()
    for tree in material_graph._iter_shader_node_trees(bpy):
        for node in getattr(tree, "nodes", ()):
            image = getattr(node, "image", None)
            if image is not None:
                path = _image_source_path(image)
                if path:
                    used.add(path)
    for texture in getattr(bpy.data, "textures", ()):
        image = getattr(texture, "image", None)
        if image is not None:
            path = _image_source_path(image)
            if path:
                used.add(path)
    return used


def delete_unused_archive_images(filter_key='ALL') -> tuple[int, int]:
    """Delete unused catalogue datablocks, preserving files used by variants."""

    used_paths = _used_image_source_paths()
    candidates = [
        image for image in _catalog_images()
        if filter_key == 'ALL'
        or str(_property_get(image, ARCHIVE_KEY, "")) == filter_key
    ]
    deleted = 0
    retained = 0
    for image in list(candidates):
        if _image_source_path(image) in used_paths:
            retained += 1
            continue
        try:
            image.use_fake_user = False
            if image.users:
                image.use_fake_user = True
                retained += 1
                continue
            bpy.data.images.remove(image)
            deleted += 1
        except (AttributeError, ReferenceError, RuntimeError):
            retained += 1
    return deleted, retained


def _node_absolute_location(node) -> Vector:
    location = Vector(node.location)
    parent = getattr(node, "parent", None)
    while parent is not None:
        location += Vector(parent.location)
        parent = getattr(parent, "parent", None)
    return location


def _image_node_at(space, region, region_x, region_y):
    """Return the smallest Image Texture node under the pointer."""

    tree = getattr(space, "edit_tree", None)
    if tree is None:
        return None
    view_x, view_y = region.view2d.region_to_view(region_x, region_y)
    matches = []
    for node in tree.nodes:
        if getattr(node, "bl_idname", "") != "ShaderNodeTexImage":
            continue
        location = _node_absolute_location(node)
        width = max(float(getattr(node, "width", 140.0)),
                    float(getattr(node, "dimensions", (0.0, 0.0))[0]))
        height = float(getattr(node, "dimensions", (0.0, 0.0))[1])
        if height < 24.0:
            height = 120.0 if not getattr(node, "hide", False) else 32.0
        left, right = location.x, location.x + width
        top, bottom = location.y, location.y - height
        if left <= view_x <= right and bottom <= view_y <= top:
            matches.append((width * height, node, (left, bottom, right, top)))
    if not matches:
        return None
    _area, node, bounds = min(matches, key=lambda item: item[0])
    return tree, node, bounds


def _node_editor_target_at_native_cursor(context, state, cursor_x, cursor_y):
    records = asset_browser._native_process_windows()
    native = asset_browser._native_window_under_cursor(
        cursor_x, cursor_y, records)
    if native is None or native["hwnd"] == state.get("source_hwnd"):
        return None
    source_window = state.get("source_window")
    if source_window is None:
        return None
    window = asset_browser._match_blender_window(
        context.window_manager, native, source_window,
        state.get("source_native"))
    if window is None:
        return None

    scale_x = float(window.width) / max(1.0, float(native["width"]))
    scale_y = float(window.height) / max(1.0, float(native["height"]))
    window_x = (cursor_x - native["left"]) * scale_x
    window_y = (native["bottom"] - cursor_y) * scale_y
    for area in window.screen.areas:
        if area.type != 'NODE_EDITOR' or not (
                area.x <= window_x < area.x + area.width
                and area.y <= window_y < area.y + area.height):
            continue
        space = area.spaces.active
        if getattr(space, "tree_type", "") != 'ShaderNodeTree':
            continue
        for region in area.regions:
            if region.type != 'WINDOW' or not (
                    region.x <= window_x < region.x + region.width
                    and region.y <= window_y < region.y + region.height):
                continue
            region_x = float(window_x - region.x)
            region_y = float(window_y - region.y)
            found = _image_node_at(space, region, region_x, region_y)
            if found is None:
                return None
            tree, node, view_bounds = found
            pixel_a = region.view2d.view_to_region(
                view_bounds[0], view_bounds[1], clip=False)
            pixel_b = region.view2d.view_to_region(
                view_bounds[2], view_bounds[3], clip=False)
            return {
                "window": window,
                "screen": window.screen,
                "area": area,
                "region": region,
                "space": space,
                "tree_pointer": tree.as_pointer(),
                "node_name": node.name,
                "window_pointer": window.as_pointer(),
                "area_pointer": area.as_pointer(),
                "region_pointer": region.as_pointer(),
                "pixel_bounds": (
                    min(pixel_a[0], pixel_b[0]),
                    min(pixel_a[1], pixel_b[1]),
                    max(pixel_a[0], pixel_b[0]),
                    max(pixel_a[1], pixel_b[1]),
                ),
            }
    return None


def _node_editor_target_at_event(context, state, event):
    """Find an Image Texture node using Blender event coordinates.

    This is the portable drop-target path used by macOS, Linux, and split
    editor layouts.  Windows keeps its native cross-window polling and can
    fall back here when the browser and Shader Editor share one OS window.
    """

    for window, window_x, window_y in (
            asset_browser._event_window_coordinate_candidates(
                context, state, event)):
        for area in window.screen.areas:
            if area.type != 'NODE_EDITOR' or not (
                    area.x <= window_x < area.x + area.width
                    and area.y <= window_y < area.y + area.height):
                continue
            space = area.spaces.active
            if getattr(space, "tree_type", "") != 'ShaderNodeTree':
                continue
            for region in area.regions:
                if region.type != 'WINDOW' or not (
                        region.x <= window_x < region.x + region.width
                        and region.y <= window_y < region.y + region.height):
                    continue
                region_x = float(window_x - region.x)
                region_y = float(window_y - region.y)
                found = _image_node_at(
                    space, region, region_x, region_y)
                if found is None:
                    return None
                tree, node, view_bounds = found
                pixel_a = region.view2d.view_to_region(
                    view_bounds[0], view_bounds[1], clip=False)
                pixel_b = region.view2d.view_to_region(
                    view_bounds[2], view_bounds[3], clip=False)
                return {
                    "window": window,
                    "screen": window.screen,
                    "area": area,
                    "region": region,
                    "space": space,
                    "tree_pointer": tree.as_pointer(),
                    "node_name": node.name,
                    "window_pointer": window.as_pointer(),
                    "area_pointer": area.as_pointer(),
                    "region_pointer": region.as_pointer(),
                    "pixel_bounds": (
                        min(pixel_a[0], pixel_b[0]),
                        min(pixel_a[1], pixel_b[1]),
                        max(pixel_a[0], pixel_b[0]),
                        max(pixel_a[1], pixel_b[1]),
                    ),
                }
    return None


def _texture_drop_context_matches(target) -> bool:
    context = bpy.context
    try:
        return (
            context.window.as_pointer() == target.get("window_pointer")
            and context.area.as_pointer() == target.get("area_pointer")
            and context.region.as_pointer() == target.get("region_pointer")
        )
    except (AttributeError, ReferenceError):
        return False


def _draw_texture_drop_overlay():
    state = _texture_drop_state
    if not state or not state.get("target"):
        return
    target = state["target"]
    if not _texture_drop_context_matches(target):
        return
    left, bottom, right, top = target["pixel_bounds"]
    try:
        gpu.state.blend_set('ALPHA')
        asset_browser._browser_draw_rect(
            left, bottom, right - left, top - bottom,
            (0.04, 0.48, 0.20, 0.24))
        thickness = 2.0
        border = (0.18, 0.95, 0.44, 0.95)
        asset_browser._browser_draw_rect(
            left, bottom, right - left, thickness, border)
        asset_browser._browser_draw_rect(
            left, top - thickness, right - left, thickness, border)
        asset_browser._browser_draw_rect(
            left, bottom, thickness, top - bottom, border)
        asset_browser._browser_draw_rect(
            right - thickness, bottom, thickness, top - bottom, border)
        scale = max(0.75, float(bpy.context.preferences.system.ui_scale))
        asset_browser._browser_draw_text(
            f"Drop {state.get('image_name', 'Texture')}",
            left + 8 * scale,
            max(bottom + 8 * scale, top - 22 * scale),
            12 * scale,
            (0.92, 1.0, 0.94, 1.0),
            max_width=max(20.0, right - left - 16 * scale),
        )
    except Exception:
        pass
    finally:
        try:
            gpu.state.blend_set('NONE')
        except Exception:
            pass


def _tag_node_areas():
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'NODE_EDITOR':
                    area.tag_redraw()
    except (AttributeError, ReferenceError, RuntimeError):
        pass


def _ensure_texture_drop_handler():
    global _texture_drop_handle
    if _texture_drop_handle is None:
        _texture_drop_handle = bpy.types.SpaceNodeEditor.draw_handler_add(
            _draw_texture_drop_overlay, (), 'WINDOW', 'POST_PIXEL')


def _clear_texture_drop():
    global _texture_drop_state, _texture_drop_handle
    _texture_drop_state = None
    if _texture_drop_handle is not None:
        try:
            bpy.types.SpaceNodeEditor.draw_handler_remove(
                _texture_drop_handle, 'WINDOW')
        except (ReferenceError, RuntimeError, ValueError):
            pass
        _texture_drop_handle = None
    _tag_node_areas()


def _begin_texture_drag(context, image, owner) -> bool:
    global _texture_drop_state
    filepath = Path(bpy.path.abspath(image.filepath))
    if (
            (not filepath.is_file()
             and not temp_storage.image_is_packed(image))
            or _property_get(image, ARCHIVE_LOAD_ERROR, "")):
        return False
    native_cursor = asset_browser._native_cursor_state()
    records = asset_browser._native_process_windows()
    source_native = None
    source_hwnd = 0
    if native_cursor is not None:
        source_native = asset_browser._native_source_window(
            context.window, native_cursor[0], native_cursor[1], records)
        if source_native is not None:
            source_hwnd = source_native["hwnd"]
    _texture_drop_state = {
        "owner": id(owner),
        "image_name": image.name,
        "source_window": context.window,
        "source_native": source_native,
        "source_hwnd": source_hwnd,
        "target": None,
    }
    _ensure_texture_drop_handler()
    try:
        context.window.cursor_modal_set('CROSSHAIR')
        _texture_drop_state["cursor_modal"] = True
    except (AttributeError, ReferenceError, RuntimeError):
        _texture_drop_state["cursor_modal"] = False
    _update_texture_drag(context)
    return True


def _update_texture_drag(context, event=None) -> bool:
    state = _texture_drop_state
    if state is None:
        return False
    native_cursor = asset_browser._native_cursor_state()
    target = (
        _node_editor_target_at_native_cursor(
            context, state, native_cursor[0], native_cursor[1])
        if native_cursor is not None else None
    )
    if target is None and event is not None:
        target = _node_editor_target_at_event(context, state, event)
    if target is None and event is None:
        _tag_node_areas()
        return state.get("target") is not None
    state["target"] = target
    _tag_node_areas()
    return state["target"] is not None


def _finish_texture_drag(context, owner, assign=False) -> str:
    state = _texture_drop_state
    if state is None or state.get("owner") != id(owner):
        return "NONE"
    target = state.get("target")
    image_name = state.get("image_name", "")
    source_window = state.get("source_window")
    if state.get("cursor_modal") and source_window is not None:
        try:
            source_window.cursor_modal_restore()
        except (AttributeError, ReferenceError, RuntimeError):
            pass
    _clear_texture_drop()
    if not assign:
        return "CANCELLED"
    if target is None:
        return "NO_TARGET"
    try:
        with context.temp_override(
                window=target["window"], screen=target["screen"],
                area=target["area"], region=target["region"]):
            result = bpy.ops.max_texture.assign_image(
                'EXEC_DEFAULT', image_name=image_name,
                node_name=target["node_name"])
    except (ReferenceError, RuntimeError, ValueError):
        return "FAILED"
    return "ASSIGNED" if 'FINISHED' in result else "FAILED"


class MAX_OT_texture_assign_image(bpy.types.Operator):
    bl_idname = "max_texture.assign_image"
    bl_label = "Assign Archive Texture"
    bl_description = "Assign the selected archive image to any Image Texture node"
    bl_options = {'REGISTER', 'UNDO'}

    image_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    node_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        image_name = self.image_name or context.window_manager.max_texture_active_image
        catalog_image = bpy.data.images.get(image_name)
        space = context.space_data
        tree = getattr(space, "edit_tree", None)
        if catalog_image is None or tree is None:
            self.report(
                {'ERROR'},
                _("Choose an archive image and a shader node"),
            )
            return {'CANCELLED'}
        node = tree.nodes.get(self.node_name) if self.node_name else tree.nodes.active
        if node is None or node.bl_idname != "ShaderNodeTexImage":
            self.report({'ERROR'}, _("Select an Image Texture node"))
            return {'CANCELLED'}
        if _property_get(catalog_image, ARCHIVE_LOAD_ERROR, ""):
            self.report(
                {'ERROR'},
                _("Blender could not decode this archive image"),
            )
            return {'CANCELLED'}
        filepath = Path(bpy.path.abspath(catalog_image.filepath))
        packed = temp_storage.image_is_packed(catalog_image)
        if not filepath.is_file() and not packed:
            self.report(
                {'ERROR'},
                _("The extracted archive image is unavailable"),
            )
            return {'CANCELLED'}
        try:
            assigned = (
                material_graph.assign_recovered_image_node(
                    node, filepath, bpy_module=bpy)
                if filepath.is_file()
                else material_graph.assign_existing_image_node(
                    node, catalog_image)
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            self.report(
                {'ERROR'},
                _("Could not assign texture: %s") % exc,
            )
            return {'CANCELLED'}
        copy_archive_metadata(
            catalog_image, assigned, catalog=(assigned == catalog_image))
        try:
            tree.nodes.active = node
            node.select = True
        except (AttributeError, RuntimeError):
            pass
        display_name = (
            filepath.name
            or str(_property_get(
                catalog_image, ARCHIVE_RELATIVE_PATH, "") or "Texture"))
        self.report({'INFO'}, _("Assigned %s") % display_name)
        return {'FINISHED'}


class MAX_OT_texture_delete_unused(bpy.types.Operator):
    bl_idname = "max_texture.delete_unused_images"
    bl_label = "Delete Unused Images"
    bl_description = "Remove unused archive catalogue images from this Blender file"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        selected = context.window_manager.max_texture_archive_filter
        deleted, retained = delete_unused_archive_images(selected)
        context.window_manager.max_texture_browser_page = 0
        active = context.window_manager.max_texture_active_image
        if active and bpy.data.images.get(active) is None:
            context.window_manager.max_texture_active_image = ""
        self.report(
            {'INFO'},
            _("Deleted %d unused image(s); retained %d used image(s)")
            % (deleted, retained))
        return {'FINISHED'}


class MAX_OT_texture_show_in_explorer(bpy.types.Operator):
    bl_idname = "max_texture.show_in_explorer"
    bl_label = "Show Texture in Explorer"
    bl_description = "Open Explorer with the selected archive image selected"

    @classmethod
    def poll(cls, context):
        image = bpy.data.images.get(
            context.window_manager.max_texture_active_image)
        if image is None:
            return False
        filepath = Path(bpy.path.abspath(image.filepath))
        archive_path = Path(str(_property_get(
            image, ARCHIVE_SOURCE, "") or ""))
        return filepath.is_file() or archive_path.is_file()

    def execute(self, context):
        image = bpy.data.images.get(
            context.window_manager.max_texture_active_image)
        filepath = Path(bpy.path.abspath(image.filepath))
        if not filepath.is_file():
            filepath = Path(str(_property_get(
                image, ARCHIVE_SOURCE, "") or ""))
        try:
            asset_browser._reveal_in_file_manager(filepath)
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class MAX_OT_texture_set_archive(bpy.types.Operator):
    bl_idname = "max_texture.set_archive"
    bl_label = "Select Texture Archive"
    bl_options = {'INTERNAL'}

    value: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        identifiers = {
            item[0] for item in _archive_filter_items(
                context.window_manager, context)}
        if self.value not in identifiers:
            return {'CANCELLED'}
        context.window_manager.max_texture_archive_filter = self.value
        return {'FINISHED'}


class MAX_MT_texture_archives(bpy.types.Menu):
    bl_idname = "MAX_MT_texture_archives"
    bl_label = "Archive Textures"

    def draw(self, context):
        current = context.window_manager.max_texture_archive_filter
        for identifier, label, _description, _number in _archive_filter_items(
                context.window_manager, context):
            operator = self.layout.operator(
                MAX_OT_texture_set_archive.bl_idname,
                text=label,
                icon='CHECKMARK' if identifier == current else 'FILE_ARCHIVE')
            operator.value = identifier


def _texture_browser_window_is_open(window_manager) -> bool:
    global _texture_browser_window_pointer, _texture_browser_surface_instance
    if not _texture_browser_window_pointer:
        return False
    if asset_browser._window_by_pointer(
            window_manager, _texture_browser_window_pointer) is None:
        if _texture_browser_surface_instance is not None:
            _texture_browser_surface_instance._finish()
            _texture_browser_surface_instance = None
        _texture_browser_window_pointer = 0
        return False
    return True


def _texture_browser_watch():
    global _texture_browser_window_pointer, _texture_browser_surface_instance
    if not _texture_browser_window_pointer:
        return None
    window = asset_browser._window_by_pointer(
        bpy.context.window_manager, _texture_browser_window_pointer)
    if window is not None:
        return 0.5
    if _texture_browser_surface_instance is not None:
        _texture_browser_surface_instance._finish()
        _texture_browser_surface_instance = None
    _texture_browser_window_pointer = 0
    return None


def _configure_texture_browser_area(area):
    """Prepare one dedicated Image Editor for the GPU texture browser."""

    if area is None:
        return None
    try:
        if area.type != 'IMAGE_EDITOR':
            area.type = 'IMAGE_EDITOR'
        space = area.spaces.active
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return None
    for name in (
            "show_region_header", "show_region_tool_header",
            "show_region_toolbar", "show_region_ui", "show_region_hud",
            "show_region_asset_shelf"):
        if hasattr(space, name):
            try:
                setattr(space, name, False)
            except (AttributeError, ReferenceError, TypeError):
                pass
    area.tag_redraw()
    return next((
        item for item in area.regions if item.type == 'WINDOW'
    ), None)


def _close_texture_browser(pointer: int):
    global _texture_browser_window_pointer, _texture_browser_surface_instance
    surface = _texture_browser_surface_instance
    if surface is not None and surface._window_pointer == pointer:
        surface._finish()
        _texture_browser_surface_instance = None
    window = asset_browser._window_by_pointer(bpy.context.window_manager, pointer)
    if window is not None:
        area = next(iter(window.screen.areas), None)
        region = next((item for item in area.regions
                       if item.type == 'WINDOW'), None) if area else None
        override = {"window": window, "screen": window.screen}
        if area is not None:
            override["area"] = area
        if region is not None:
            override["region"] = region
        try:
            with bpy.context.temp_override(**override):
                bpy.ops.wm.window_close()
        except (ReferenceError, RuntimeError):
            pass
    if _texture_browser_window_pointer == pointer:
        _texture_browser_window_pointer = 0


def _invoke_texture_browser_surface(pointer: int):
    window = asset_browser._window_by_pointer(bpy.context.window_manager, pointer)
    if window is None:
        return None
    area = next(iter(window.screen.areas), None)
    if area is None:
        _close_texture_browser(pointer)
        return None
    region = _configure_texture_browser_area(area)
    if region is None:
        _close_texture_browser(pointer)
        return None
    try:
        with bpy.context.temp_override(
                window=window, screen=window.screen,
                area=area, region=region):
            result = bpy.ops.max_texture.browser_surface('INVOKE_DEFAULT')
        if 'RUNNING_MODAL' not in result:
            _close_texture_browser(pointer)
    except (ReferenceError, RuntimeError):
        _close_texture_browser(pointer)
    return None


class MAX_OT_texture_browser_surface(bpy.types.Operator):
    bl_idname = "max_texture.browser_surface"
    bl_label = "Max Asset Textures"
    bl_options = {'INTERNAL'}

    _draw_handle = None
    _timer = None
    _window_pointer = 0
    _area_pointer = 0
    _hitboxes = None
    _mouse = (-10_000, -10_000)
    _search_active = False
    _page_count = 1
    _pressed_image = ""
    _press_mouse = (0, 0)
    _dragging = False
    _last_card = ""
    _last_card_time = 0.0

    def invoke(self, context, event):
        del event
        global _texture_browser_surface_instance
        if context.area is None or context.area.type != 'IMAGE_EDITOR':
            return {'CANCELLED'}
        self._window_pointer = context.window.as_pointer()
        self._area_pointer = context.area.as_pointer()
        self._hitboxes = []
        self._mouse = (-10_000, -10_000)
        self._pressed_image = ""
        self._dragging = False
        self._draw_handle = bpy.types.SpaceImageEditor.draw_handler_add(
            self._draw, (), 'WINDOW', 'POST_PIXEL')
        # Idle redraws are event-driven.  The 25 Hz timer is needed only
        # while an image is being dragged across Blender windows.
        self._timer = None
        context.window_manager.modal_handler_add(self)
        _texture_browser_surface_instance = self
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _finish(self):
        _finish_texture_drag(bpy.context, self, assign=False)
        self._dragging = False
        self._pressed_image = ""
        if self._draw_handle is not None:
            try:
                bpy.types.SpaceImageEditor.draw_handler_remove(
                    self._draw_handle, 'WINDOW')
            except (ReferenceError, RuntimeError, ValueError):
                pass
            self._draw_handle = None
        self._stop_drag_timer(bpy.context.window_manager)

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

    def cancel(self, context):
        del context
        global _texture_browser_surface_instance
        self._finish()
        if _texture_browser_surface_instance is self:
            _texture_browser_surface_instance = None

    def _button(self, bounds, label, action, payload=None,
                enabled=True, active=False, scale=1.0):
        x1, y1, x2, y2 = bounds
        hovered = enabled and asset_browser._browser_hit(*self._mouse, bounds)
        colors = asset_browser._BROWSER_COLORS
        color = (
            colors["selected"] if active else
            colors["hover"] if hovered else
            colors["button"] if enabled else colors["field"])
        asset_browser._browser_draw_rect(
            x1, y1, x2 - x1, y2 - y1, color)
        asset_browser._browser_draw_text(
            label, (x1 + x2) * 0.5,
            y1 + (y2 - y1) * 0.5 - 5 * scale,
            13 * scale,
            colors["text"] if enabled else colors["disabled"],
            max_width=max(20, x2 - x1 - 16 * scale), align='CENTER')
        if enabled:
            self._hitboxes.append((action, payload, bounds))

    def _draw_thumbnail(self, image, bounds, scale):
        x1, y1, x2, y2 = bounds
        colors = asset_browser._BROWSER_COLORS
        if _property_get(image, ARCHIVE_LOAD_ERROR, ""):
            asset_browser._browser_draw_rect(
                x1, y1, x2 - x1, y2 - y1, colors["field"])
            asset_browser._browser_draw_text(
                "Unavailable", (x1 + x2) * 0.5,
                (y1 + y2) * 0.5 - 8 * scale, 16 * scale,
                (0.95, 0.35, 0.35, 1.0), align='CENTER')
            return
        try:
            width, height = image.size
            if width <= 0 or height <= 0:
                raise ValueError
            available_width = x2 - x1
            available_height = y2 - y1
            fit = min(available_width / width, available_height / height)
            draw_width = max(1, width * fit)
            draw_height = max(1, height * fit)
            texture = gpu.texture.from_image(image)
            draw_texture_2d(
                texture,
                (x1 + (available_width - draw_width) * 0.5,
                 y1 + (available_height - draw_height) * 0.5),
                draw_width, draw_height)
        except (ReferenceError, RuntimeError, TypeError, ValueError):
            asset_browser._browser_draw_rect(
                x1, y1, x2 - x1, y2 - y1, colors["field"])

    def _draw(self):
        context = bpy.context
        if (context.window is None
                or context.window.as_pointer() != self._window_pointer
                or context.area is None
                or context.area.as_pointer() != self._area_pointer
                or context.area.type != 'IMAGE_EDITOR'
                or context.region is None):
            return
        region = context.region
        width = float(region.width)
        height = float(region.height)
        scale = max(0.75, float(context.preferences.system.ui_scale))
        colors = asset_browser._BROWSER_COLORS
        self._hitboxes = []
        gpu.state.blend_set('ALPHA')
        asset_browser._browser_draw_rect(0, 0, width, height, colors["background"])

        pad = 18 * scale
        gap = 8 * scale
        title_height = 38 * scale
        field_height = 36 * scale
        button_height = 38 * scale
        footer_height = 38 * scale
        top = height - pad
        window_manager = context.window_manager
        visible = visible_archive_images(window_manager)
        preferences = asset_browser._preferences(context)
        preview_size = int(getattr(
            preferences, "texture_preview_size", 190)) if preferences else 190

        asset_browser._browser_draw_text(
            "Max Asset Textures", pad,
            top - title_height + 9 * scale, 20 * scale)
        asset_browser._browser_draw_text(
            f"{len(visible)} images", width - pad,
            top - title_height + 11 * scale, 13 * scale,
            colors["muted"], align='RIGHT')
        top -= title_height

        archive_width = max(220 * scale, (width - 2 * pad - gap) * 0.42)
        archive_bounds = (pad, top - field_height, pad + archive_width, top)
        self._button(
            archive_bounds, _archive_label(window_manager), 'ARCHIVE', scale=scale)
        search_bounds = (
            archive_bounds[2] + gap, top - field_height, width - pad, top)
        hovered = asset_browser._browser_hit(*self._mouse, search_bounds)
        asset_browser._browser_draw_rect(
            search_bounds[0], search_bounds[1],
            search_bounds[2] - search_bounds[0], field_height,
            colors["hover"] if hovered else colors["field"])
        query = window_manager.max_texture_search
        text = query or "Search archive images"
        if self._search_active:
            text += " |"
        asset_browser._browser_draw_text(
            text, search_bounds[0] + 12 * scale,
            search_bounds[1] + 10 * scale, 13 * scale,
            colors["text"] if query or self._search_active else colors["muted"],
            max_width=search_bounds[2] - search_bounds[0] - 24 * scale)
        self._hitboxes.append(('SEARCH', None, search_bounds))
        top -= field_height + gap

        active = bpy.data.images.get(window_manager.max_texture_active_image)
        action_width = (width - 2 * pad - gap) / 2
        self._button(
            (pad, top - button_height, pad + action_width, top),
            "Delete Unused Images", 'DELETE_UNUSED',
            enabled=bool(_catalog_images()), scale=scale)
        self._button(
            (pad + action_width + gap, top - button_height, width - pad, top),
            "Show in Explorer", 'SHOW_FILE',
            enabled=bool(active and Path(
                bpy.path.abspath(active.filepath)).is_file()), scale=scale)
        top -= button_height + gap

        zoom_width = (width - 2 * pad - 2 * gap) / 3
        self._button(
            (pad, top - button_height, pad + zoom_width, top),
            "Smaller Preview", 'PREVIEW_SMALLER',
            enabled=preview_size > 96, scale=scale)
        label_x = pad + zoom_width + gap
        asset_browser._browser_draw_rect(
            label_x, top - button_height, zoom_width, button_height,
            colors["panel"])
        asset_browser._browser_draw_text(
            f"Preview {preview_size} px", label_x + zoom_width * 0.5,
            top - button_height + 11 * scale, 13 * scale,
            colors["muted"], align='CENTER')
        more_x = label_x + zoom_width + gap
        self._button(
            (more_x, top - button_height, width - pad, top),
            "Larger Preview", 'PREVIEW_LARGER',
            enabled=preview_size < 360, scale=scale)
        top -= button_height + gap

        footer_y = pad
        content_bottom = footer_y + footer_height + gap
        content_height = max(80 * scale, top - content_bottom)
        content_width = width - 2 * pad
        minimum_card_width = preview_size * scale
        columns = max(1, min(
            10, int((content_width + gap) / (minimum_card_width + gap))))
        minimum_card_height = (preview_size + 15) * scale
        rows = max(1, min(
            8, int((content_height + gap) / (minimum_card_height + gap))))
        capacity = max(1, columns * rows)
        self._page_count = max(1, (len(visible) + capacity - 1) // capacity)
        page = min(max(0, window_manager.max_texture_browser_page),
                   self._page_count - 1)
        window_manager.max_texture_browser_page = page
        page_images = visible[page * capacity:(page + 1) * capacity]

        if not page_images:
            asset_browser._browser_draw_text(
                "No archive images", width * 0.5,
                content_bottom + content_height * 0.55, 20 * scale,
                colors["muted"], align='CENTER')
            asset_browser._browser_draw_text(
                "Import a ZIP, 7Z, or RAR asset first",
                width * 0.5,
                content_bottom + content_height * 0.55 - 28 * scale,
                13 * scale, colors["muted"], align='CENTER')
        else:
            card_width = (content_width - (columns - 1) * gap) / columns
            card_height = (content_height - (rows - 1) * gap) / rows
            for slot, image in enumerate(page_images):
                column = slot % columns
                row = slot // columns
                x1 = pad + column * (card_width + gap)
                y2 = top - row * (card_height + gap)
                y1 = y2 - card_height
                bounds = (x1, y1, x1 + card_width, y2)
                selected = image.name == window_manager.max_texture_active_image
                hovered = asset_browser._browser_hit(*self._mouse, bounds)
                asset_browser._browser_draw_rect(
                    x1, y1, card_width, card_height,
                    colors["selected"] if selected else
                    colors["hover"] if hovered else colors["panel"])
                inset = 7 * scale
                label_height = 48 * scale
                self._draw_thumbnail(
                    image,
                    (x1 + inset, y1 + label_height,
                     x1 + card_width - inset, y2 - inset), scale)
                relative = str(_property_get(
                    image, ARCHIVE_RELATIVE_PATH, image.name))
                asset_browser._browser_draw_text(
                    Path(relative).name, x1 + card_width * 0.5,
                    y1 + 26 * scale, 13 * scale,
                    max_width=card_width - 16 * scale, align='CENTER')
                try:
                    dimensions = f"{image.size[0]} x {image.size[1]}"
                except (AttributeError, ReferenceError):
                    dimensions = "Image"
                asset_browser._browser_draw_text(
                    dimensions, x1 + card_width * 0.5,
                    y1 + 8 * scale, 10 * scale, colors["muted"],
                    max_width=card_width - 16 * scale, align='CENTER')
                self._hitboxes.append(('CARD', image.name, bounds))

        nav_width = (width - 2 * pad - 2 * gap) / 3
        self._button(
            (pad, footer_y, pad + nav_width, footer_y + footer_height),
            "Previous Page", 'PREVIOUS', enabled=page > 0, scale=scale)
        page_x = pad + nav_width + gap
        asset_browser._browser_draw_rect(
            page_x, footer_y, nav_width, footer_height, colors["panel"])
        asset_browser._browser_draw_text(
            f"Page {page + 1} of {self._page_count}",
            page_x + nav_width * 0.5, footer_y + 11 * scale,
            13 * scale, colors["muted"], align='CENTER')
        next_x = page_x + nav_width + gap
        self._button(
            (next_x, footer_y, width - pad, footer_y + footer_height),
            "Next Page", 'NEXT',
            enabled=page + 1 < self._page_count, scale=scale)
        gpu.state.blend_set('NONE')

    def _run_action(self, context, action, payload=None):
        wm = context.window_manager
        if action == 'SEARCH':
            self._search_active = True
        elif action == 'ARCHIVE':
            self._search_active = False
            bpy.ops.wm.call_menu(name=MAX_MT_texture_archives.bl_idname)
        elif action == 'DELETE_UNUSED':
            bpy.ops.max_texture.delete_unused_images('EXEC_DEFAULT')
        elif action == 'SHOW_FILE':
            bpy.ops.max_texture.show_in_explorer('EXEC_DEFAULT')
        elif action in {'PREVIEW_SMALLER', 'PREVIEW_LARGER'}:
            preferences = asset_browser._preferences(context)
            if preferences is not None:
                delta = -24 if action == 'PREVIEW_SMALLER' else 24
                preferences.texture_preview_size = max(
                    96, min(360, preferences.texture_preview_size + delta))
                wm.max_texture_browser_page = 0
        elif action == 'PREVIOUS':
            wm.max_texture_browser_page = max(0, wm.max_texture_browser_page - 1)
        elif action == 'NEXT':
            wm.max_texture_browser_page = min(
                self._page_count - 1, wm.max_texture_browser_page + 1)
        elif action == 'CARD':
            wm.max_texture_active_image = str(payload)
            self._last_card = str(payload)
            self._last_card_time = time.monotonic()

    def modal(self, context, event):
        global _texture_browser_window_pointer, _texture_browser_surface_instance
        if context.window.as_pointer() != self._window_pointer:
            return {'PASS_THROUGH'}
        window = asset_browser._window_by_pointer(
            context.window_manager, self._window_pointer)
        area = asset_browser._area_by_pointer(window, self._area_pointer)
        if area is None or area.type != 'IMAGE_EDITOR':
            self._finish()
            if _texture_browser_surface_instance is self:
                _texture_browser_surface_instance = None
            if _texture_browser_window_pointer == self._window_pointer:
                _texture_browser_window_pointer = 0
            return {'CANCELLED'}
        inside_browser = (
            area.x <= int(getattr(event, "mouse_x", -1_000_000))
            < area.x + area.width
            and area.y <= int(getattr(event, "mouse_y", -1_000_000))
            < area.y + area.height)
        pointer_captured = self._dragging or bool(self._pressed_image)
        if (
                event.type != 'TIMER'
                and not inside_browser
                and not pointer_captured):
            return {'PASS_THROUGH'}

        region = next((
            item for item in area.regions if item.type == 'WINDOW'
        ), None)

        def browser_mouse():
            if region is None:
                return (
                    float(getattr(event, "mouse_x", 0) - area.x),
                    float(getattr(event, "mouse_y", 0) - area.y),
                )
            return (
                float(getattr(event, "mouse_x", 0) - region.x),
                float(getattr(event, "mouse_y", 0) - region.y),
            )

        if event.type == 'TIMER':
            event_timer = getattr(event, "timer", None)
            if (
                    self._timer is None
                    or (
                        event_timer is not None
                        and event_timer is not self._timer)):
                return {'PASS_THROUGH'}
            if self._dragging:
                _update_texture_drag(context)
                native = asset_browser._native_cursor_state()
                if native is not None and not native[2]:
                    status = _finish_texture_drag(context, self, assign=True)
                    self._dragging = False
                    self._pressed_image = ""
                    self._stop_drag_timer(context.window_manager)
                    if status == 'NO_TARGET':
                        self.report(
                            {'INFO'},
                            _("Drop onto an Image Texture node"),
                        )
                    elif status == 'FAILED':
                        self.report(
                            {'ERROR'},
                            _("Could not assign the dropped texture"),
                        )
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'MOUSEMOVE':
            self._mouse = browser_mouse()
            if self._pressed_image:
                distance = math.hypot(
                    event.mouse_x - self._press_mouse[0],
                    event.mouse_y - self._press_mouse[1])
                if not self._dragging and distance >= 8.0:
                    image = bpy.data.images.get(self._pressed_image)
                    if image is not None:
                        self._dragging = _begin_texture_drag(context, image, self)
                        if self._dragging:
                            self._start_drag_timer(
                                context.window_manager, context.window)
                if self._dragging:
                    _update_texture_drag(context, event)
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            if self._dragging:
                return {'RUNNING_MODAL'}
            if event.ctrl:
                preferences = asset_browser._preferences(context)
                if preferences is not None:
                    delta = 16 if event.type == 'WHEELUPMOUSE' else -16
                    preferences.texture_preview_size = max(
                        96, min(360, preferences.texture_preview_size + delta))
                    context.window_manager.max_texture_browser_page = 0
            else:
                delta = -1 if event.type == 'WHEELUPMOUSE' else 1
                context.window_manager.max_texture_browser_page = min(
                    self._page_count - 1,
                    max(0, context.window_manager.max_texture_browser_page + delta))
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._mouse = browser_mouse()
            for action, payload, bounds in reversed(self._hitboxes):
                if not asset_browser._browser_hit(*self._mouse, bounds):
                    continue
                if action == 'CARD':
                    context.window_manager.max_texture_active_image = str(payload)
                    self._pressed_image = str(payload)
                    self._press_mouse = (event.mouse_x, event.mouse_y)
                    self._dragging = False
                    self._search_active = False
                else:
                    self._run_action(context, action, payload)
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            self._pressed_image = ""
            self._search_active = False
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self._pressed_image:
                image_name = self._pressed_image
                self._pressed_image = ""
                if self._dragging:
                    _update_texture_drag(context, event)
                    status = _finish_texture_drag(context, self, assign=True)
                    self._dragging = False
                    self._stop_drag_timer(context.window_manager)
                    if status == 'NO_TARGET':
                        self.report(
                            {'INFO'},
                            _("Drop onto an Image Texture node"),
                        )
                    elif status == 'FAILED':
                        self.report(
                            {'ERROR'},
                            _("Could not assign the dropped texture"),
                        )
                else:
                    self._run_action(context, 'CARD', image_name)
                area.tag_redraw()
                return {'RUNNING_MODAL'}
        if event.type == 'F' and event.ctrl and event.value == 'PRESS':
            self._search_active = True
            return {'RUNNING_MODAL'}
        if self._search_active and event.value == 'PRESS':
            query = context.window_manager.max_texture_search
            if event.type == 'BACK_SPACE':
                context.window_manager.max_texture_search = query[:-1]
            elif event.type == 'DEL':
                context.window_manager.max_texture_search = ""
            elif event.type in {'RET', 'NUMPAD_ENTER'}:
                self._search_active = False
            elif event.ascii and event.ascii.isprintable():
                context.window_manager.max_texture_search = query + event.ascii
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'ESC':
            if self._dragging:
                _finish_texture_drag(context, self, assign=False)
                self._dragging = False
                self._pressed_image = ""
                self._stop_drag_timer(context.window_manager)
            return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}


class MAX_OT_texture_browser_open(bpy.types.Operator):
    bl_idname = "max_texture.open_browser"
    bl_label = "Open Browser"
    bl_description = "Open all images from imported MAX archives in a separate window"

    def execute(self, context):
        global _texture_browser_window_pointer
        wm = context.window_manager
        if _texture_browser_window_is_open(wm):
            self.report({'INFO'}, _("Max Asset Textures is already open"))
            return {'FINISHED'}
        existing = {window.as_pointer() for window in wm.windows}
        try:
            result = bpy.ops.wm.window_new('EXEC_DEFAULT')
        except RuntimeError as exc:
            self.report(
                {'ERROR'},
                _("Could not open texture browser: %s") % exc,
            )
            return {'CANCELLED'}
        if 'FINISHED' not in result:
            return {'CANCELLED'}
        window = next((item for item in wm.windows
                       if item.as_pointer() not in existing), None)
        if window is None:
            self.report(
                {'ERROR'},
                _("The texture browser window was not created"),
            )
            return {'CANCELLED'}
        _texture_browser_window_pointer = window.as_pointer()
        area = next(iter(window.screen.areas), None)
        if _configure_texture_browser_area(area) is None:
            _close_texture_browser(_texture_browser_window_pointer)
            self.report(
                {'ERROR'},
                _("The Image Editor texture browser was not created"),
            )
            return {'CANCELLED'}
        wm.max_texture_browser_page = 0
        pointer = _texture_browser_window_pointer
        if not bpy.app.timers.is_registered(_texture_browser_watch):
            bpy.app.timers.register(_texture_browser_watch, first_interval=0.5)
        bpy.app.timers.register(
            lambda: _invoke_texture_browser_surface(pointer),
            first_interval=0.05)
        return {'FINISHED'}


class MAX_PT_archive_textures(bpy.types.Panel):
    bl_idname = "MAX_PT_archive_textures"
    bl_label = "Archive Textures"
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "Max Asset Textures"

    @classmethod
    def poll(cls, context):
        return getattr(context.space_data, "tree_type", "") == 'ShaderNodeTree'

    def draw(self, context):
        layout = self.layout
        wm = context.window_manager
        controls = layout.box().column(align=True)
        controls.scale_y = 1.3
        controls.operator(
            MAX_OT_texture_browser_open.bl_idname,
            text=_("Open Browser"), icon='WINDOW')
        controls.operator(
            MAX_OT_texture_delete_unused.bl_idname,
            text=_("Delete Unused Images"), icon='TRASH')

        filters = layout.box().column(align=True)
        filters.prop(wm, "max_texture_archive_filter", text="")
        filters.prop(wm, "max_texture_search", text="", icon='VIEWZOOM')
        preferences = asset_browser._preferences(context)
        if preferences is not None:
            filters.prop(
                preferences, "texture_preview_size",
                text=_("Preview"), slider=True)

        images = visible_archive_images(wm)
        status = layout.box().row(align=True)
        status.alignment = 'CENTER'
        status.label(text=str(len(images)), icon='IMAGE_DATA')
        tree = getattr(context.space_data, "edit_tree", None)
        missing = sum(
            node.bl_idname == 'ShaderNodeTexImage' and node.image is None
            for node in getattr(tree, "nodes", ())) if tree else 0
        status.label(text=str(missing), icon='ERROR')

        active = bpy.data.images.get(wm.max_texture_active_image)
        assign = layout.box().column(align=True)
        assign.scale_y = 1.3
        row = assign.row(align=True)
        active_node = tree.nodes.active if tree else None
        row.enabled = bool(
            active and active_node
            and active_node.bl_idname == 'ShaderNodeTexImage')
        row.operator(
            MAX_OT_texture_assign_image.bl_idname,
            text=_("Assign to Selected Image Texture"), icon='NODE_TEXTURE')
        assign.operator(
            MAX_OT_texture_show_in_explorer.bl_idname,
            text=_("Show Texture in Explorer"), icon='FILE_FOLDER')


_CLASSES = (
    MAX_OT_texture_assign_image,
    MAX_OT_texture_delete_unused,
    MAX_OT_texture_show_in_explorer,
    MAX_OT_texture_set_archive,
    MAX_MT_texture_archives,
    MAX_OT_texture_browser_surface,
    MAX_OT_texture_browser_open,
    MAX_PT_archive_textures,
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


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.max_texture_archive_filter = EnumProperty(
        name="MAX Archive",
        description="Show textures from all archives or one imported archive",
        items=_archive_filter_items,
        options={'SKIP_SAVE'},
        update=_texture_filter_updated)
    bpy.types.WindowManager.max_texture_search = StringProperty(
        name="Search Textures",
        options={'TEXTEDIT_UPDATE', 'SKIP_SAVE'},
        update=_texture_filter_updated)
    bpy.types.WindowManager.max_texture_browser_page = IntProperty(
        default=0, min=0, options={'HIDDEN', 'SKIP_SAVE'})
    bpy.types.WindowManager.max_texture_active_image = StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})
    _install_handler(
        bpy.app.handlers.save_pre, _save_pre_repair_archive_images)


def unregister():
    global _texture_browser_window_pointer, _texture_browser_surface_instance
    _remove_handler(
        bpy.app.handlers.save_pre, _save_pre_repair_archive_images)
    _clear_texture_drop()
    if _texture_browser_window_pointer:
        _close_texture_browser(_texture_browser_window_pointer)
        _texture_browser_window_pointer = 0
    if bpy.app.timers.is_registered(_texture_browser_watch):
        bpy.app.timers.unregister(_texture_browser_watch)
    _texture_browser_surface_instance = None
    del bpy.types.WindowManager.max_texture_active_image
    del bpy.types.WindowManager.max_texture_browser_page
    del bpy.types.WindowManager.max_texture_search
    del bpy.types.WindowManager.max_texture_archive_filter
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
