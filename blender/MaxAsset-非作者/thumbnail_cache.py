# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Persistent fixed-size thumbnail cache used by the MAX asset browser."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import re
import time


CACHE_SCHEMA = "maxasset-browser-thumbnail-v4"
THUMBNAIL_SIZE = 128
DEFAULT_MAX_CACHE_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_MAX_AGE_SECONDS = 180 * 24 * 60 * 60
_CACHE_FILE_RE = re.compile(r"^[0-9a-f]{64}\.(?:png|none)$")


@dataclass(frozen=True)
class ThumbnailMetadata:
    source_path: Path
    source_size: int
    source_modified_ns: int
    preview_path: Path | None = None
    preview_size: int = 0
    preview_modified_ns: int = 0
    # ``MAT`` is also used for an archive card whose content is a material
    # library.  The source filename remains the archive, while this explicit
    # kind keeps model archive thumbnails on the MAX path.
    asset_type: str = ""
    material_index: int = -1


def _normalized_path(value: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(value)))


def metadata_from_paths(
        source_path: str | os.PathLike[str],
        preview_path: str | os.PathLike[str] | None = None,
) -> ThumbnailMetadata:
    source = Path(source_path)
    source_stat = source.stat()
    preview = Path(preview_path) if preview_path else None
    preview_size = 0
    preview_modified_ns = 0
    if preview is not None:
        preview_stat = preview.stat()
        preview_size = int(preview_stat.st_size)
        preview_modified_ns = int(preview_stat.st_mtime_ns)
    return ThumbnailMetadata(
        source_path=source,
        source_size=int(source_stat.st_size),
        source_modified_ns=int(source_stat.st_mtime_ns),
        preview_path=preview,
        preview_size=preview_size,
        preview_modified_ns=preview_modified_ns,
    )


def cache_key(metadata: ThumbnailMetadata, size: int = THUMBNAIL_SIZE) -> str:
    preview_path = (
        _normalized_path(metadata.preview_path)
        if metadata.preview_path is not None else "")
    payload = "\0".join((
        CACHE_SCHEMA,
        str(max(1, int(size))),
        _normalized_path(metadata.source_path),
        str(max(0, int(metadata.source_size))),
        str(max(0, int(metadata.source_modified_ns))),
        preview_path,
        str(max(0, int(metadata.preview_size))),
        str(max(0, int(metadata.preview_modified_ns))),
        str(metadata.asset_type or "").casefold(),
        str(int(metadata.material_index)),
    ))
    return hashlib.sha256(payload.encode("utf-8", "surrogatepass")).hexdigest()


def _cache_paths(
        metadata: ThumbnailMetadata,
        cache_root: str | os.PathLike[str],
        size: int = THUMBNAIL_SIZE,
) -> tuple[Path, Path]:
    root = Path(cache_root)
    key = cache_key(metadata, size)
    return root / f"{key}.png", root / f"{key}.none"


def cached_thumbnail_path(
        metadata: ThumbnailMetadata,
        cache_root: str | os.PathLike[str],
        size: int = THUMBNAIL_SIZE,
) -> Path | None:
    image_path, _missing_path = _cache_paths(metadata, cache_root, size)
    try:
        return image_path if image_path.is_file() else None
    except OSError:
        return None


def negative_cache_hit(
        metadata: ThumbnailMetadata,
        cache_root: str | os.PathLike[str],
        size: int = THUMBNAIL_SIZE,
) -> bool:
    _image_path, missing_path = _cache_paths(metadata, cache_root, size)
    try:
        return missing_path.is_file()
    except OSError:
        return False


def invalidate_thumbnail(
        metadata: ThumbnailMetadata,
        cache_root: str | os.PathLike[str],
        size: int = THUMBNAIL_SIZE,
) -> None:
    for path in _cache_paths(metadata, cache_root, size):
        try:
            path.unlink()
        except (FileNotFoundError, OSError):
            pass


def _copy_to_square(source, destination, size: int) -> None:
    width, height = (max(1, int(value)) for value in source.size)
    factor = min(float(size) / width, float(size) / height)
    resized = (
        max(1, min(size, int(round(width * factor)))),
        max(1, min(size, int(round(height * factor)))),
    )
    if tuple(source.size) != resized:
        source.resize(resized, method='BILINEAR')
    width, height = resized
    x_offset = (size - width) // 2
    y_offset = (size - height) // 2
    source_channels = max(1, int(source.channels))
    destination_channels = max(1, int(destination.channels))
    with source.with_buffer() as source_pixels:
        with destination.with_buffer(write=True) as destination_pixels:
            try:
                import numpy as np
                source_array = np.asarray(source_pixels)
                destination_array = np.asarray(destination_pixels)
                target = destination_array[
                    y_offset:y_offset + height,
                    x_offset:x_offset + width,
                ]
                source_is_float = np.issubdtype(
                    source_array.dtype, np.floating)
                destination_is_integer = np.issubdtype(
                    destination_array.dtype, np.integer)
                destination_max = (
                    float(np.iinfo(destination_array.dtype).max)
                    if destination_is_integer else 1.0)

                def copy_color(values):
                    """Convert ImBuf scene-linear floats to encoded bytes."""

                    if source_is_float and destination_is_integer:
                        linear = np.clip(values, 0.0, 1.0)
                        encoded = np.where(
                            linear <= 0.0031308,
                            linear * 12.92,
                            1.055 * np.power(linear, 1.0 / 2.4) - 0.055,
                        )
                        return np.rint(
                            np.clip(encoded, 0.0, 1.0) * destination_max
                        ).astype(destination_array.dtype)
                    if (
                            np.issubdtype(source_array.dtype, np.integer)
                            and destination_is_integer
                            and source_array.dtype != destination_array.dtype):
                        source_max = float(np.iinfo(source_array.dtype).max)
                        return np.rint(
                            values.astype(np.float64)
                            * destination_max / source_max
                        ).astype(destination_array.dtype)
                    return values

                def copy_alpha(values):
                    if source_is_float and destination_is_integer:
                        return np.rint(
                            np.clip(values, 0.0, 1.0) * destination_max
                        ).astype(destination_array.dtype)
                    if (
                            np.issubdtype(source_array.dtype, np.integer)
                            and destination_is_integer
                            and source_array.dtype != destination_array.dtype):
                        source_max = float(np.iinfo(source_array.dtype).max)
                        return np.rint(
                            values.astype(np.float64)
                            * destination_max / source_max
                        ).astype(destination_array.dtype)
                    return values

                if source_channels <= 2:
                    target[:, :, :3] = copy_color(
                        source_array[:, :, 0, None])
                else:
                    target[:, :, :3] = copy_color(source_array[:, :, :3])
                if destination_channels >= 4:
                    if source_channels == 2:
                        target[:, :, 3] = copy_alpha(source_array[:, :, 1])
                    elif source_channels >= 4:
                        target[:, :, 3] = copy_alpha(source_array[:, :, 3])
                    else:
                        target[:, :, 3] = destination_max
                return
            except (ImportError, TypeError, ValueError):
                # Minimal Blender distributions may omit NumPy.  The bounded
                # 128² fallback remains deterministic, only less vectorized.
                pass
            source_sample = source_pixels[0, 0, 0]
            destination_sample = destination_pixels[0, 0, 0]
            float_to_byte = bool(
                isinstance(source_sample, float)
                and isinstance(destination_sample, int))

            def scalar_color(value):
                if not float_to_byte:
                    return value
                linear = max(0.0, min(1.0, float(value)))
                encoded = (
                    linear * 12.92
                    if linear <= 0.0031308 else
                    1.055 * (linear ** (1.0 / 2.4)) - 0.055
                )
                return max(0, min(255, int(round(encoded * 255.0))))

            def scalar_alpha(value):
                if not float_to_byte:
                    return value
                return max(0, min(255, int(round(
                    max(0.0, min(1.0, float(value))) * 255.0))))

            for y in range(height):
                output_y = y + y_offset
                for x in range(width):
                    output_x = x + x_offset
                    if source_channels <= 2:
                        value = scalar_color(source_pixels[y, x, 0])
                        destination_pixels[output_y, output_x, 0] = value
                        destination_pixels[output_y, output_x, 1] = value
                        destination_pixels[output_y, output_x, 2] = value
                    else:
                        destination_pixels[output_y, output_x, 0] = (
                            scalar_color(source_pixels[y, x, 0]))
                        destination_pixels[output_y, output_x, 1] = (
                            scalar_color(source_pixels[y, x, 1]))
                        destination_pixels[output_y, output_x, 2] = (
                            scalar_color(source_pixels[y, x, 2]))
                    if destination_channels >= 4:
                        destination_pixels[output_y, output_x, 3] = (
                            scalar_alpha(source_pixels[y, x, 1])
                            if source_channels == 2
                            else scalar_alpha(source_pixels[y, x, 3])
                            if source_channels >= 4 else 255)


def _write_fixed_thumbnail(
        metadata: ThumbnailMetadata,
        target: Path,
        size: int,
) -> bool:
    # ``imbuf`` is Blender-owned but has no RNA dependency and is safe to use
    # in the thumbnail worker pool.  Import lazily so index/cache helpers stay
    # usable in ordinary Python regression tests.
    import imbuf

    source = None
    destination = None
    encoded_source = None
    try:
        if metadata.preview_path is not None:
            source = imbuf.load(str(metadata.preview_path))
        elif metadata.source_path.suffix.casefold() in {".max", ".skp"}:
            if metadata.source_path.suffix.casefold() == ".skp":
                from . import skp_thumbnail
                encoded = skp_thumbnail.skp_thumbnail_bytes(metadata.source_path)
                encoded_suffix = '.png'
            else:
                from . import max_thumbnail
                encoded = max_thumbnail.max_thumbnail_bytes(metadata.source_path)
                encoded_suffix = '.bmp'
            if not encoded:
                return False
            if hasattr(imbuf, "load_from_buffer"):
                source = imbuf.load_from_buffer(encoded)
            else:
                # Blender 4.2-5.1 exposes ImBuf file loading but not the
                # in-memory API.  A worker-owned transient BMP preserves the
                # same non-RNA background path on those versions.
                target.parent.mkdir(parents=True, exist_ok=True)
                encoded_source = target.with_name(
                    f".{target.stem}.{os.getpid()}.{time.time_ns()}.tmp{encoded_suffix}")
                encoded_source.write_bytes(encoded)
                source = imbuf.load(str(encoded_source))
        elif (
                str(metadata.asset_type or "").casefold() in {
                    "mat", "material", "material archive"}
                or metadata.source_path.suffix.casefold() in {
                    ".zip", ".maxzip", ".7z", ".rar"}):
            # A multi-material library entry must never borrow an unrelated
            # nearby bitmap merely because every card shares one MAT path.
            # Its exact sidecar is carried in ``preview_path`` above; when
            # absent, selection triggers the isolated native Material Preview
            # renderer for this specific index.
            if int(metadata.material_index) >= 0:
                return False
            from . import material_preview
            preview_source = material_preview.ensure_material_preview_source(
                metadata.source_path, target.parent)
            if preview_source is None:
                return False
            source = imbuf.load(str(preview_source))
        else:
            return False
        if source is None or min(source.size) <= 0:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(
            f".{target.stem}.{os.getpid()}.{time.time_ns()}.tmp.png")
        if not hasattr(source, "with_buffer"):
            width, height = (max(1, int(value)) for value in source.size)
            factor = min(float(size) / width, float(size) / height)
            resized = (
                max(1, min(size, int(round(width * factor)))),
                max(1, min(size, int(round(height * factor)))),
            )
            if tuple(source.size) != resized:
                source.resize(resized, method='BILINEAR')
            imbuf.write(source, filepath=str(temporary))
            os.replace(temporary, target)
            return True
        destination = imbuf.new((size, size))
        _copy_to_square(source, destination, size)
        destination.filepath = str(temporary)
        destination.file_type = 'PNG'
        imbuf.write(destination)
        os.replace(temporary, target)
        return True
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return False
    finally:
        if source is not None:
            source.free()
        if destination is not None:
            destination.free()
        if encoded_source is not None:
            try:
                encoded_source.unlink()
            except (FileNotFoundError, OSError):
                pass
        try:
            temporary.unlink()
        except (NameError, FileNotFoundError, OSError):
            pass


def ensure_cached_thumbnail(
        metadata: ThumbnailMetadata,
        cache_root: str | os.PathLike[str],
        *,
        size: int = THUMBNAIL_SIZE,
        force_reload: bool = False,
) -> Path | None:
    """Return a persistent, exact-size PNG or cache a negative result."""

    size = max(16, int(size))
    image_path, missing_path = _cache_paths(metadata, cache_root, size)
    if force_reload:
        invalidate_thumbnail(metadata, cache_root, size)
    else:
        try:
            if image_path.is_file():
                return image_path
            if missing_path.is_file():
                return None
        except OSError:
            pass
    if _write_fixed_thumbnail(metadata, image_path, size):
        try:
            missing_path.unlink()
        except (FileNotFoundError, OSError):
            pass
        return image_path
    try:
        image_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = missing_path.with_name(
            f".{missing_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        temporary.write_text(CACHE_SCHEMA, encoding="ascii")
        os.replace(temporary, missing_path)
    except OSError:
        pass
    finally:
        try:
            temporary.unlink()
        except (NameError, FileNotFoundError, OSError):
            pass
    return None


def prune_thumbnail_cache(
        cache_root: str | os.PathLike[str],
        *,
        max_bytes: int = DEFAULT_MAX_CACHE_BYTES,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
) -> tuple[int, int]:
    """Remove obsolete files and then trim oldest entries to a size budget."""

    root = Path(cache_root)
    now = time.time()
    records = []
    removed_files = 0
    removed_bytes = 0
    try:
        paths = tuple(root.iterdir())
    except OSError:
        return 0, 0
    for path in paths:
        if not path.is_file():
            continue
        if not _CACHE_FILE_RE.match(path.name):
            if ".tmp" not in path.name:
                continue
        try:
            metadata = path.stat()
        except OSError:
            continue
        if now - metadata.st_mtime > max(0, int(max_age_seconds)):
            try:
                path.unlink()
                removed_files += 1
                removed_bytes += metadata.st_size
            except OSError:
                pass
            continue
        records.append((metadata.st_mtime_ns, metadata.st_size, path))
    total = sum(item[1] for item in records)
    for _mtime, file_size, path in sorted(records):
        if total <= max(0, int(max_bytes)):
            break
        try:
            path.unlink()
            total -= file_size
            removed_files += 1
            removed_bytes += file_size
        except OSError:
            pass
    return removed_files, removed_bytes


__all__ = (
    "CACHE_SCHEMA",
    "THUMBNAIL_SIZE",
    "ThumbnailMetadata",
    "cache_key",
    "cached_thumbnail_path",
    "ensure_cached_thumbnail",
    "invalidate_thumbnail",
    "metadata_from_paths",
    "negative_cache_hit",
    "prune_thumbnail_cache",
)
