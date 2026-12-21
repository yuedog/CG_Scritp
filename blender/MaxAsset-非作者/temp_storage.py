# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Safe temporary storage for MaxAsset.

The directory selected in Add-on Preferences is always treated as a parent.
The importer creates its own namespace below it and only removes direct child
work directories.  This prevents a malformed path from deleting the folder a
user selected, or any unrelated data stored beside the importer files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import os
import shutil
import tempfile
import time


ADDON_ID = (__package__ or "MaxAsset").split(".")[0]
PRIVATE_NAMESPACE = "3dsmax_importer"
REMOVE_RETRIES = 7


def resolve_base_directory(
        configured: os.PathLike[str] | str | None,
        blender_temp: os.PathLike[str] | str | None = None) -> Path:
    """Resolve a configured base, falling back to Blender/the OS temp path."""

    value = os.fspath(configured).strip() if configured is not None else ""
    if not value:
        value = os.fspath(blender_temp).strip() if blender_temp else ""
    if not value:
        value = tempfile.gettempdir()
    value = os.path.expandvars(os.path.expanduser(value))
    return Path(value).resolve(strict=False)


def _validate_kind(kind: str) -> str:
    value = str(kind or "")
    path = Path(value)
    if (
            not value or value in {".", ".."}
            or path.is_absolute() or len(path.parts) != 1
            or "/" in value or "\\" in value):
        raise ValueError(f"Unsafe temporary-storage kind: {kind!r}")
    return value


def managed_root(
        base_directory: os.PathLike[str] | str, kind: str) -> Path:
    """Return one private managed root without creating it."""

    base = Path(base_directory).expanduser().resolve(strict=False)
    return (base / PRIVATE_NAMESPACE / _validate_kind(kind)).resolve(
        strict=False)


def is_within_directory(
        path: os.PathLike[str] | str,
        directory: os.PathLike[str] | str) -> bool:
    """Return whether *path* resolves to *directory* or one of its children."""

    candidate = Path(path).expanduser().resolve(strict=False)
    root = Path(directory).expanduser().resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def remove_managed_directory(
        directory: os.PathLike[str] | str,
        managed_directory: os.PathLike[str] | str, *,
        retries: int = REMOVE_RETRIES) -> bool:
    """Remove one direct child of a managed root.

    Unsafe targets raise :class:`ValueError`.  A missing target is already
    clean and returns ``True``.  Transient filesystem errors are retried and
    return ``False`` only when every attempt failed.
    """

    target = Path(directory).expanduser().resolve(strict=False)
    root = Path(managed_directory).expanduser().resolve(strict=False)
    if target == root or target.parent != root or not is_within_directory(
            target, root):
        raise ValueError(
            f"Refusing to remove an unsafe temporary directory: {target}")
    if target.is_symlink():
        raise ValueError(
            f"Refusing to remove a linked temporary directory: {target}")
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        if not target.exists():
            return True
        try:
            shutil.rmtree(target)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 >= attempts:
                return False
            time.sleep(min(0.04 * (2 ** attempt), 0.5))
    return not target.exists()


def _bpy_module(bpy_module: Any = None) -> Any:
    if bpy_module is not None:
        return bpy_module
    try:
        import bpy  # type: ignore
    except ImportError as exc:  # pragma: no cover - Blender-only branch
        raise RuntimeError("Blender is required for temporary storage") from exc
    return bpy


def addon_preferences(context: Any = None, *, bpy_module: Any = None) -> Any:
    """Return this add-on's preferences, or ``None`` while unregistered."""

    bpy_module = _bpy_module(bpy_module)
    context = context or getattr(bpy_module, "context", None)
    preferences = getattr(context, "preferences", None)
    addons = getattr(preferences, "addons", None)
    if addons is None:
        return None
    try:
        addon = addons.get(ADDON_ID)
    except AttributeError:
        addon = None
    return getattr(addon, "preferences", None)


def configured_base_directory(
        context: Any = None, *, bpy_module: Any = None) -> Path:
    """Return the current Blender-aware user-selected temporary base."""

    bpy_module = _bpy_module(bpy_module)
    preferences = addon_preferences(context, bpy_module=bpy_module)
    value = str(getattr(preferences, "temporary_directory", "") or "").strip()
    if value:
        try:
            value = bpy_module.path.abspath(value)
        except (AttributeError, RuntimeError, TypeError):
            pass
    blender_temp = str(getattr(bpy_module.app, "tempdir", "") or "")
    return resolve_base_directory(value, blender_temp)


def storage_root(
        kind: str, context: Any = None, *, bpy_module: Any = None,
        create: bool = True) -> Path:
    """Return one configured private storage root."""

    root = managed_root(
        configured_base_directory(context, bpy_module=bpy_module), kind)
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def cleanup_enabled(context: Any = None, *, bpy_module: Any = None) -> bool:
    """Return the preference snapshot controlling post-import cleanup."""

    preferences = addon_preferences(context, bpy_module=bpy_module)
    return bool(getattr(preferences, "cleanup_temporary_files", True))


def _resolved_image_path(value: Any, bpy_module: Any) -> Path | None:
    value = str(value or "")
    if not value:
        return None
    try:
        value = str(bpy_module.path.abspath(value) or value)
    except (AttributeError, RuntimeError, TypeError):
        pass
    try:
        return Path(value).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return None


def image_source_paths(image: Any, bpy_module: Any = None) -> tuple[Path, ...]:
    """Return every known external path for one Image datablock.

    ``io_scene_max_source_path`` is provenance, while ``Image.filepath`` is
    Blender's live source.  They can legitimately diverge after an image is
    reused or relinked, so archive cleanup must never let one hide the other.
    """

    bpy_module = _bpy_module(bpy_module)
    values = []
    try:
        values.append(image.get("io_scene_max_source_path", ""))
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    for attribute in ("filepath", "filepath_raw"):
        try:
            values.append(getattr(image, attribute, ""))
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass

    paths = []
    seen = set()
    for value in values:
        path = _resolved_image_path(value, bpy_module)
        if path is None:
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        paths.append(path)
    return tuple(paths)


def _canonical_image_path(image: Any, bpy_module: Any) -> Path | None:
    """Return the preferred source path (compatibility helper)."""

    paths = image_source_paths(image, bpy_module)
    return paths[0] if paths else None


def _packed_file_is_valid(packed_file: Any) -> bool:
    if packed_file is None:
        return False
    try:
        nested = getattr(packed_file, "packed_file", None)
        if nested is not None:
            packed_file = nested
        return int(getattr(packed_file, "size", 0) or 0) > 0
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return False


def image_is_packed(image: Any) -> bool:
    """Return whether an image owns non-empty embedded file data."""

    try:
        packed_files = tuple(getattr(image, "packed_files", ()))
        if packed_files:
            return all(_packed_file_is_valid(item) for item in packed_files)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    try:
        return _packed_file_is_valid(getattr(image, "packed_file", None))
    except (AttributeError, ReferenceError, RuntimeError):
        return False


def pack_image_bytes(image: Any, payload: bytes) -> None:
    """Embed exact source-file bytes and verify Blender retained them."""

    if not payload:
        raise ValueError("Image source file is empty")
    image.pack(data=payload, data_len=len(payload))
    if not image_is_packed(image):
        raise RuntimeError("Blender did not create valid packed image data")


def pack_image_file(image: Any, filepath: os.PathLike[str] | str) -> None:
    """Embed one image from an explicitly verified source path.

    Let Blender stream the file itself.  The previous fallback used
    ``Path.read_bytes()`` and then passed the complete payload to
    :meth:`Image.pack`.  That briefly kept both the Python ``bytes`` object
    and Blender's packed copy alive, which could multiply peak memory while a
    background worker was preparing a large transfer on macOS.
    """

    source = Path(filepath).expanduser().resolve(strict=True)
    if not source.is_file():
        raise FileNotFoundError(source)
    assigned = False
    for attribute in ("filepath_raw", "filepath"):
        try:
            setattr(image, attribute, str(source))
            assigned = True
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue
    if not assigned:
        raise RuntimeError("Image has no writable source filepath")
    image.pack()
    if not image_is_packed(image):
        raise RuntimeError("Blender did not create valid packed image data")


def _archive_cache_path(image: Any, bpy_module: Any) -> Path | None:
    try:
        value = image.get("io_scene_max_archive_cache_root", "")
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        value = ""
    return _resolved_image_path(value, bpy_module)


def image_belongs_to_directory(
        image: Any, directory: os.PathLike[str] | str, *,
        bpy_module: Any = None) -> bool:
    """Return whether an image depends on one managed temporary directory."""

    bpy_module = _bpy_module(bpy_module)
    root = Path(directory).expanduser().resolve(strict=False)
    if any(is_within_directory(path, root)
           for path in image_source_paths(image, bpy_module)):
        return True
    archive_root = _archive_cache_path(image, bpy_module)
    return archive_root is not None and archive_root == root


@dataclass
class PackImagesReport:
    directory: str
    candidates: int = 0
    packed: int = 0
    already_embedded: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.errors


def images_referenced_by_datablocks(
        datablocks, *, bpy_module: Any = None) -> tuple[Any, ...]:
    """Return Images reachable from the supplied transfer data-blocks.

    ``bpy.data.libraries.write`` expands indirect dependencies of a
    Collection.  Mirror that dependency closure before archive packing so
    orphan materials, discarded modifier meshes, and their textures are not
    embedded into a transfer they will never be part of.  If Blender cannot
    provide its ID user map, fall back to every Image; retaining resources is
    safer than deleting an archive which still has a live dependency.
    """

    bpy_module = _bpy_module(bpy_module)
    anchors = {datablock for datablock in tuple(datablocks or ())
               if datablock is not None}
    images = tuple(getattr(bpy_module.data, "images", ()))
    if not anchors or not images:
        return ()
    try:
        user_map = bpy_module.data.user_map()
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return images

    dependencies_by_user = {}
    try:
        for dependency, users in user_map.items():
            for user in users:
                dependencies_by_user.setdefault(user, []).append(dependency)
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return images

    reachable = set(anchors)
    pending = list(anchors)
    while pending:
        user = pending.pop()
        for dependency in dependencies_by_user.get(user, ()):
            if dependency in reachable:
                continue
            reachable.add(dependency)
            pending.append(dependency)
    return tuple(image for image in images if image in reachable)


def pack_images_in_directory(
        directory: os.PathLike[str] | str, *,
        bpy_module: Any = None, images=None) -> PackImagesReport:
    """Pack every Blender image whose source belongs to *directory*.

    This is the safety gate used before an extracted archive is removed.  If
    even one external image cannot be embedded, callers must keep the files.
    """

    bpy_module = _bpy_module(bpy_module)
    root = Path(directory).expanduser().resolve(strict=False)
    report = PackImagesReport(directory=str(root))
    candidates = []
    image_datablocks = (
        tuple(getattr(bpy_module.data, "images", ()))
        if images is None else tuple(dict.fromkeys(images))
    )
    for image in image_datablocks:
        paths = image_source_paths(image, bpy_module)
        if not image_belongs_to_directory(
                image, root, bpy_module=bpy_module):
            continue
        report.candidates += 1
        candidates.append(image)
        if image_is_packed(image) or str(
                getattr(image, "source", "")).upper() == "GENERATED":
            report.already_embedded += 1
            continue
        try:
            sources = [path for path in paths if path.is_file()]
            if not sources:
                shown = ", ".join(str(path) for path in paths)
                raise FileNotFoundError(
                    "Image source file is missing"
                    + (f": {shown}" if shown else ""))
            preferred = next((
                path for path in sources
                if is_within_directory(path, root)
            ), sources[0])
            live_paths = []
            for attribute in ("filepath", "filepath_raw"):
                try:
                    live = _resolved_image_path(
                        getattr(image, attribute, ""), bpy_module)
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError):
                    live = None
                if live is not None:
                    live_paths.append(live)
            if preferred in live_paths:
                try:
                    image.pack()
                except (OSError, ReferenceError, RuntimeError, TypeError,
                        ValueError):
                    pass
            if not image_is_packed(image):
                # Explicit bytes are the reliable fallback when provenance
                # and Blender's live filepath differ. Normal imports retain
                # Blender's lower-memory native packing path above.
                pack_image_file(image, preferred)
            report.packed += 1
        except (OSError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
            report.errors.append(f"{getattr(image, 'name', '<image>')}: {exc}")
    # V-Ray's Asset Lister does not treat Blender-packed images as resolved:
    # it checks Image.filepath after this archive directory has been removed.
    # Materialize only packed images actually used by MaxAsset's native V-Ray
    # bitmaps into a per-session temp location before deleting the archive.
    # The optional import deliberately keeps ordinary Blender/Cycles imports
    # free of V-Ray dependencies and work.
    if candidates:
        try:
            from .vray_native_import import materialize_packed_native_vray_images
            bridge = materialize_packed_native_vray_images(candidates)
            for error in bridge.get("errors", ()):
                report.errors.append("V-Ray session bitmap: " + str(error))
        except (AttributeError, ImportError, OSError, ReferenceError,
                RuntimeError, TypeError, ValueError) as exc:
            # Do not claim a texture was safely materialized when V-Ray's
            # native graph is active but its session bridge failed. Archive
            # cleanup will retain the extracted source for the user instead.
            report.errors.append("V-Ray session bitmap bridge: %s" % exc)
    return report


def unpacked_images_in_directory(
        directory: os.PathLike[str] | str, *,
        bpy_module: Any = None) -> list[str]:
    """Describe temporary Image datablocks which still lack packed bytes."""

    bpy_module = _bpy_module(bpy_module)
    root = Path(directory).expanduser().resolve(strict=False)
    missing = []
    for image in tuple(getattr(bpy_module.data, "images", ())):
        if not image_belongs_to_directory(
                image, root, bpy_module=bpy_module):
            continue
        if str(getattr(image, "source", "")).upper() == "GENERATED":
            continue
        if not image_is_packed(image):
            missing.append(str(getattr(image, "name", "<image>")))
    return missing


@dataclass
class EmbedExternalFilesReport:
    directory: str
    candidates: int = 0
    embedded: int = 0
    reused: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.errors


def _iter_node_trees(bpy_module: Any):
    seen = set()
    for collection_name in (
            "materials", "worlds", "node_groups", "scenes", "lights"):
        for datablock in getattr(bpy_module.data, collection_name, ()):
            tree = getattr(datablock, "node_tree", None)
            if tree is None or id(tree) in seen:
                continue
            seen.add(id(tree))
            yield tree


def embed_ies_profiles_in_directory(
        directory: os.PathLike[str] | str, *,
        bpy_module: Any = None) -> EmbedExternalFilesReport:
    """Convert external IES nodes below *directory* to internal Text data."""

    bpy_module = _bpy_module(bpy_module)
    root = Path(directory).expanduser().resolve(strict=False)
    report = EmbedExternalFilesReport(directory=str(root))
    embedded_by_path = {}
    for text_block in getattr(bpy_module.data, "texts", ()):
        try:
            source = str(text_block.get(
                "io_scene_max_source_path", "") or "")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            source = ""
        if source:
            embedded_by_path[os.path.normcase(source)] = text_block

    for tree in _iter_node_trees(bpy_module):
        for node in getattr(tree, "nodes", ()):
            if (
                    getattr(node, "bl_idname", "") != "ShaderNodeTexIES"
                    or str(getattr(node, "mode", "")).upper()
                    != "EXTERNAL"):
                continue
            try:
                raw_path = bpy_module.path.abspath(node.filepath)
                source_path = Path(raw_path).expanduser().resolve(strict=False)
            except (AttributeError, OSError, ReferenceError, RuntimeError, ValueError):
                continue
            if not is_within_directory(source_path, root):
                continue
            report.candidates += 1
            key = os.path.normcase(str(source_path))
            text_block = embedded_by_path.get(key)
            try:
                if text_block is None:
                    contents = source_path.read_text(
                        encoding="utf-8-sig", errors="replace")
                    text_block = bpy_module.data.texts.new(
                        f"{source_path.name} [Embedded IES]")
                    text_block.from_string(contents)
                    text_block["io_scene_max_source_path"] = str(source_path)
                    text_block["io_scene_max_embedded_ies"] = True
                    embedded_by_path[key] = text_block
                    report.embedded += 1
                else:
                    report.reused += 1
                node.mode = 'INTERNAL'
                node.ies = text_block
                node["io_scene_max_external_ies_path"] = str(source_path)
            except (
                    AttributeError, OSError, ReferenceError, RuntimeError,
                    TypeError, ValueError) as exc:
                report.errors.append(
                    f"{getattr(node, 'name', '<IES>')}: {exc}")
    return report
