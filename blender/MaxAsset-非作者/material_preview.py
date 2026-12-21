# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Safe, lazy source-image discovery for 3ds Max material thumbnails.

The browser thumbnail pool may use this module from a worker thread.  Keep it
free of Blender RNA: it only chooses an image and, for archives, extracts one
bounded image into the persistent thumbnail cache.  The regular thumbnail
cache performs the final resize with ``imbuf``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable
import hashlib
import os
import time

try:
    from . import zip_support
except ImportError:  # Stand-alone regression tests load this module directly.
    import zip_support  # type: ignore[no-redef]


IMAGE_EXTENSIONS = frozenset({
    ".bmp", ".exr", ".hdr", ".jpeg", ".jpg", ".png", ".tga",
    ".tif", ".tiff", ".webp",
})
ARCHIVE_EXTENSIONS = frozenset({".zip", ".maxzip", ".7z", ".rar"})
# A material thumbnail needs only one source image.  Keeping this bound low
# prevents a thumbnail request from becoming an invisible texture import.
MAX_PREVIEW_SOURCE_BYTES = 32 * 1024 * 1024
CACHE_DIRECTORY_NAME = "material-preview-sources"
CACHE_SCHEMA = "maxasset-material-preview-v1"

_POSITIVE_TOKENS = {
    "albedo", "base", "basecolor", "base_color", "color", "colour",
    "diff", "diffuse", "preview", "render", "beauty", "thumbnail",
}
_NEGATIVE_TOKENS = {
    "alpha", "ao", "ambient", "bump", "cavity", "displace",
    "displacement", "gloss", "glossiness", "height", "mask", "metal",
    "metalness", "normal", "nrm", "opacity", "rough", "roughness",
    "spec", "specular", "translucency",
}


def _token_score(name: str) -> int:
    """Prefer a colour/beauty map and avoid data maps when names say so."""

    folded = name.casefold().replace("-", "_").replace(".", "_")
    tokens = set(part for part in folded.split("_") if part)
    score = 0
    if tokens & _POSITIVE_TOKENS:
        score += 100
    if tokens & _NEGATIVE_TOKENS:
        score -= 200
    # Asset sites often ship a single beauty image named ``preview`` beside a
    # sequence of maps.  A matching library stem is a useful secondary hint.
    if "map" in tokens or "maps" in tokens:
        score += 5
    return score


def _candidate_sort_key(path: Path, material_stem: str) -> tuple[int, int, str]:
    name = path.name.casefold()
    stem = material_stem.casefold()
    score = _token_score(name)
    if stem and stem in name:
        score += 40
    # When a vendor merely names files maps-1/maps-2/maps-3, their first map
    # is generally the colour map.  Stable lexical ordering gives a predictable
    # fallback without trying to interpret pixels in the scan thread.
    return (-score, len(name), name)


def _direct_candidates(material_path: Path) -> Iterable[Path]:
    try:
        entries = tuple(material_path.parent.iterdir())
    except OSError:
        return ()
    return tuple(
        entry for entry in entries
        if entry.is_file()
        and entry.suffix.casefold() in IMAGE_EXTENSIONS
        and _safe_file_size(entry) <= MAX_PREVIEW_SOURCE_BYTES
    )


def _safe_file_size(path: Path) -> int:
    try:
        return max(0, int(path.stat().st_size))
    except OSError:
        return MAX_PREVIEW_SOURCE_BYTES + 1


def _best_candidate(
        candidates: Iterable[Path], material_stem: str,
) -> Path | None:
    values = tuple(candidates)
    if not values:
        return None
    return min(values, key=lambda item: _candidate_sort_key(item, material_stem))


def _archive_candidate(
        archive_path: Path,
) -> zip_support.ArchiveMember | None:
    try:
        members = zip_support.archive_members(archive_path)
    except zip_support.MaxZipError:
        return None
    candidates = [
        member for member in members
        if not member.is_directory
        and member.file_size <= MAX_PREVIEW_SOURCE_BYTES
        and member.relative_path.suffix.casefold() in IMAGE_EXTENSIONS
    ]
    if not candidates:
        return None

    material_stems = {
        member.relative_path.stem.casefold()
        for member in members
        if not member.is_directory
        and member.relative_path.suffix.casefold() == ".mat"
    }
    if not material_stems:
        return None
    # This keeps a MAT-only archive deterministic.  For a library containing
    # several material files the broadest reliable signal is still the image
    # filename, so don't guess a wrong material-to-map pairing.
    material_stem = next(iter(sorted(material_stems)), "")
    return min(candidates, key=lambda member: _candidate_sort_key(
        Path(member.relative_path.name), material_stem))


def _archive_cache_path(
        archive_path: Path,
        member: zip_support.ArchiveMember,
        cache_root: Path,
) -> Path:
    try:
        source_stat = archive_path.stat()
        source_size = int(source_stat.st_size)
        source_mtime = int(source_stat.st_mtime_ns)
    except OSError:
        source_size = source_mtime = 0
    payload = "\0".join((
        CACHE_SCHEMA,
        os.path.normcase(os.path.abspath(str(archive_path))),
        str(source_size), str(source_mtime),
        member.relative_path.as_posix(), str(member.file_size), str(member.crc),
    ))
    digest = hashlib.sha256(payload.encode("utf-8", "surrogatepass")).hexdigest()
    return cache_root / CACHE_DIRECTORY_NAME / (
        f"{digest}{member.relative_path.suffix.casefold()}")


def _write_atomically(destination: Path, content: bytes) -> bool:
    temporary = destination.with_name(
        f".{destination.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(content)
        os.replace(temporary, destination)
        return True
    except OSError:
        return False
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def ensure_material_preview_source(
        source_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
) -> Path | None:
    """Return a safe colour-image source for a MAT asset, if one is available.

    Direct MAT files never get copied: a sibling map remains the source.  For
    ZIP/RAR/7Z assets exactly one validated colour candidate is read and saved
    under the browser's persistent thumbnail cache, so scrolling back does not
    re-open the archive.
    """

    try:
        source = Path(source_path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    suffix = source.suffix.casefold()
    if suffix == ".mat":
        return _best_candidate(_direct_candidates(source), source.stem)
    if suffix not in ARCHIVE_EXTENSIONS:
        return None
    candidate = _archive_candidate(source)
    if candidate is None:
        return None
    destination = _archive_cache_path(source, candidate, Path(cache_root))
    try:
        if destination.is_file() and destination.stat().st_size == candidate.file_size:
            return destination
    except OSError:
        pass
    try:
        content = zip_support.read_archive_member(
            source,
            candidate.relative_path,
            maximum_size=MAX_PREVIEW_SOURCE_BYTES,
        )
    except zip_support.MaxZipError:
        return None
    if len(content) != candidate.file_size or not _write_atomically(destination, content):
        return None
    return destination
