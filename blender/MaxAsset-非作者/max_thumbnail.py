# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Read and cache embedded 3ds Max thumbnails without importing Blender.

3ds Max stores its preview in the OLE ``SummaryInformation`` property set.
Most files use a ``CF_METAFILEPICT`` containing a WMF ``META_STRETCHDIB``
record, while some producers store a plain ``CF_DIB`` instead.  This module
reads only the compound-file structures required for that one stream and
turns the embedded DIB into a regular BMP file.

The public cache helpers deliberately treat a missing or damaged thumbnail
as a normal cache miss.  Parsing helpers raise :class:`ThumbnailFormatError`
or :class:`CFBFormatError` so focused diagnostics and tests can still report
the actual cause.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Sequence
import array
import hashlib
import math
import os
import re
import stat as stat_module
import struct
import sys
import time
import uuid


CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
SUMMARY_INFORMATION_STREAM = "\x05SummaryInformation"
SUMMARY_INFORMATION_FMTID = bytes.fromhex(
    "e0859ff2f94f6810ab9108002b27b3d9")

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
DIFSECT = 0xFFFFFFFC
NOSTREAM = 0xFFFFFFFF

VT_CF = 0x0047
CF_METAFILEPICT = 3
CF_DIB = 8
CF_DIBV5 = 17
META_STRETCHDIB = 0x0F43

CACHE_SCHEMA = "max-thumbnail-v1"
DEFAULT_CACHE_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_CACHE_MAX_AGE_SECONDS = 90 * 24 * 60 * 60
DEFAULT_CACHE_MAX_ENTRIES = 50_000
STALE_TEMP_MAX_AGE_SECONDS = 24 * 60 * 60
MAX_FAT_ENTRIES = 16_777_216
MAX_MINI_FAT_ENTRIES = 4_194_304
MAX_PROPERTY_STREAM_BYTES = 64 * 1024 * 1024
MAX_DIRECTORY_BYTES = 64 * 1024 * 1024
MAX_MINI_STREAM_BYTES = 256 * 1024 * 1024
MAX_DIB_BYTES = 256 * 1024 * 1024
MAX_BITMAP_DIMENSION = 8192
MAX_BITMAP_PIXELS = 64 * 1024 * 1024


class CFBFormatError(ValueError):
    """The compound file is malformed or exceeds a safety limit."""


class ThumbnailFormatError(ValueError):
    """The SummaryInformation thumbnail value is malformed."""


@dataclass(frozen=True)
class ThumbnailCachePruneResult:
    """Summary returned by :func:`prune_thumbnail_cache`."""

    scanned_files: int = 0
    removed_files: int = 0
    removed_bytes: int = 0
    retained_bytes: int = 0


@dataclass(frozen=True)
class _DirectoryEntry:
    name: str
    entry_type: int
    start_sector: int
    size: int


def _little_endian_uint32_array(data: bytes) -> array.array:
    """Decode DWORD bytes directly into compact native 4-byte storage."""

    if len(data) % 4:
        raise CFBFormatError("DWORD table has a truncated entry")
    values = array.array("I")
    if values.itemsize != 4:
        raise CFBFormatError("This Python build has no 4-byte unsigned array")
    values.frombytes(data)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def _u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise CFBFormatError("Unexpected end of compound-file data")
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise CFBFormatError("Unexpected end of compound-file data")
    return struct.unpack_from("<I", data, offset)[0]


class _CompoundFile:
    """Small, bounded CFB reader sufficient for root-level streams."""

    def __init__(self, filepath: str | os.PathLike[str]):
        self.path = Path(filepath)
        self.fp: BinaryIO | None = None
        self.file_size = 0
        self.major_version = 0
        self.sector_size = 0
        self.mini_sector_size = 0
        self.mini_cutoff = 0
        self.sector_count = 0
        self.first_directory_sector = ENDOFCHAIN
        self.first_mini_fat_sector = ENDOFCHAIN
        self.num_mini_fat_sectors = 0
        self.fat: Sequence[int] = ()
        self.entries: tuple[_DirectoryEntry, ...] = ()
        self.root: _DirectoryEntry | None = None

    def __enter__(self):
        self.fp = self.path.open("rb")
        try:
            self._load()
        except Exception:
            self.fp.close()
            self.fp = None
            raise
        return self

    def __exit__(self, *_args):
        if self.fp is not None:
            self.fp.close()
            self.fp = None

    def _load(self) -> None:
        assert self.fp is not None
        self.fp.seek(0, os.SEEK_END)
        self.file_size = self.fp.tell()
        self.fp.seek(0)
        header = self.fp.read(512)
        if len(header) != 512 or header[:8] != CFB_MAGIC:
            raise CFBFormatError("Not an OLE compound file")
        if _u16(header, 28) != 0xFFFE:
            raise CFBFormatError("Unsupported compound-file byte order")

        self.major_version = _u16(header, 26)
        sector_shift = _u16(header, 30)
        mini_sector_shift = _u16(header, 32)
        if (
                (self.major_version, sector_shift) not in {(3, 9), (4, 12)}
                or mini_sector_shift != 6):
            raise CFBFormatError("Unsupported compound-file sector layout")
        self.sector_size = 1 << sector_shift
        self.mini_sector_size = 1 << mini_sector_shift
        if self.file_size < self.sector_size:
            raise CFBFormatError("Compound file is shorter than its header")
        self.sector_count = self.file_size // self.sector_size - 1
        if self.sector_count <= 0:
            raise CFBFormatError("Compound file contains no sectors")

        num_fat_sectors = _u32(header, 44)
        self.first_directory_sector = _u32(header, 48)
        self.mini_cutoff = _u32(header, 56)
        self.first_mini_fat_sector = _u32(header, 60)
        self.num_mini_fat_sectors = _u32(header, 64)
        first_difat_sector = _u32(header, 68)
        num_difat_sectors = _u32(header, 72)
        fat_entry_count = num_fat_sectors * (self.sector_size // 4)
        mini_fat_entry_count = (
            self.num_mini_fat_sectors * (self.sector_size // 4))
        if fat_entry_count > MAX_FAT_ENTRIES:
            raise CFBFormatError("FAT entry count exceeds safety limit")
        if mini_fat_entry_count > MAX_MINI_FAT_ENTRIES:
            raise CFBFormatError("MiniFAT entry count exceeds safety limit")
        if not 1 <= self.mini_cutoff <= MAX_MINI_STREAM_BYTES:
            raise CFBFormatError("Invalid mini-stream cutoff")
        if num_fat_sectors <= 0 or num_fat_sectors > self.sector_count:
            raise CFBFormatError("Invalid FAT sector count")
        if num_difat_sectors > self.sector_count:
            raise CFBFormatError("Invalid DIFAT sector count")

        difat = list(struct.unpack_from("<109I", header, 76))
        fat_sector_ids = [
            value for value in difat
            if value not in (FREESECT, ENDOFCHAIN)
        ]
        seen_difat: set[int] = set()
        current = first_difat_sector
        entries_per_difat = self.sector_size // 4 - 1
        for _index in range(num_difat_sectors):
            self._validate_sector_id(current, "DIFAT")
            if current in seen_difat:
                raise CFBFormatError("Cyclic DIFAT chain")
            seen_difat.add(current)
            sector = self._read_sector(current)
            values = struct.unpack(
                f"<{self.sector_size // 4}I", sector)
            fat_sector_ids.extend(
                value for value in values[:entries_per_difat]
                if value not in (FREESECT, ENDOFCHAIN)
            )
            current = values[-1]
        if num_difat_sectors and current != ENDOFCHAIN:
            raise CFBFormatError("DIFAT chain is longer than declared")
        if len(fat_sector_ids) < num_fat_sectors:
            raise CFBFormatError("FAT sector list is incomplete")
        fat_sector_ids = fat_sector_ids[:num_fat_sectors]
        if len(set(fat_sector_ids)) != len(fat_sector_ids):
            raise CFBFormatError("Duplicate FAT sector")

        fat_values = array.array("I")
        if fat_values.itemsize != 4:
            raise CFBFormatError("This Python build has no 4-byte FAT array")
        for sector_id in fat_sector_ids:
            self._validate_sector_id(sector_id, "FAT")
            fat_values.extend(_little_endian_uint32_array(
                self._read_sector(sector_id)))
        self.fat = fat_values
        directory = self._read_chain_to_end(
            self.first_directory_sector,
            self.fat,
            self.sector_size,
            MAX_DIRECTORY_BYTES,
            mini=False,
        )
        self.entries = self._parse_directory(directory)
        self.root = next(
            (entry for entry in self.entries if entry.entry_type == 5), None)
        if self.root is None:
            raise CFBFormatError("Compound file has no root storage")

    def _validate_sector_id(self, sector_id: int, label: str) -> None:
        if not 0 <= sector_id < self.sector_count:
            raise CFBFormatError(f"{label} sector is out of bounds")

    def _read_sector(self, sector_id: int) -> bytes:
        self._validate_sector_id(sector_id, "Compound-file")
        assert self.fp is not None
        self.fp.seek((sector_id + 1) * self.sector_size)
        data = self.fp.read(self.sector_size)
        if len(data) != self.sector_size:
            raise CFBFormatError("Truncated compound-file sector")
        return data

    def _next_sector(self, table: Sequence[int], sector_id: int) -> int:
        if not 0 <= sector_id < len(table):
            raise CFBFormatError("Sector chain references a missing FAT entry")
        return table[sector_id]

    def _read_chain_to_end(
            self,
            first_sector: int,
            table: Sequence[int],
            unit_size: int,
            max_bytes: int,
            *,
            mini: bool,
            mini_stream: bytes | None = None,
    ) -> bytes:
        if first_sector == ENDOFCHAIN:
            return b""
        max_sectors = min(
            len(table),
            max(1, math.ceil(max_bytes / unit_size)),
        )
        output = bytearray()
        seen: set[int] = set()
        current = first_sector
        while current != ENDOFCHAIN:
            if current in seen:
                raise CFBFormatError("Cyclic compound-file sector chain")
            if len(seen) >= max_sectors:
                raise CFBFormatError("Compound-file stream exceeds safety limit")
            seen.add(current)
            if mini:
                if mini_stream is None:
                    raise CFBFormatError("Mini stream is unavailable")
                offset = current * unit_size
                if current < 0 or offset + unit_size > len(mini_stream):
                    raise CFBFormatError("Mini-sector is out of bounds")
                output.extend(mini_stream[offset:offset + unit_size])
            else:
                output.extend(self._read_sector(current))
            current = self._next_sector(table, current)
        if len(output) > max_bytes:
            raise CFBFormatError("Compound-file stream exceeds safety limit")
        return bytes(output)

    def _read_sized_regular_stream(
            self, first_sector: int, size: int, max_bytes: int) -> bytes:
        if size < 0 or size > max_bytes:
            raise CFBFormatError("Compound-file stream exceeds safety limit")
        if size == 0:
            return b""
        expected = math.ceil(size / self.sector_size)
        output = bytearray()
        seen: set[int] = set()
        current = first_sector
        for _index in range(expected):
            if current == ENDOFCHAIN:
                raise CFBFormatError("Compound-file stream is truncated")
            if current in seen:
                raise CFBFormatError("Cyclic compound-file sector chain")
            seen.add(current)
            output.extend(self._read_sector(current))
            current = self._next_sector(self.fat, current)
        return bytes(output[:size])

    def _parse_directory(self, data: bytes) -> tuple[_DirectoryEntry, ...]:
        entries: list[_DirectoryEntry] = []
        for offset in range(0, len(data) - 127, 128):
            raw = data[offset:offset + 128]
            name_length = _u16(raw, 64)
            entry_type = raw[66]
            if entry_type == 0:
                continue
            if (
                    name_length < 2 or name_length > 64
                    or name_length % 2):
                raise CFBFormatError("Invalid directory-entry name")
            try:
                name = raw[:name_length - 2].decode("utf-16le")
            except UnicodeDecodeError as exc:
                raise CFBFormatError(
                    "Invalid directory-entry text") from exc
            start_sector = _u32(raw, 116)
            if self.major_version == 3:
                size = _u32(raw, 120)
            else:
                size = struct.unpack_from("<Q", raw, 120)[0]
            entries.append(_DirectoryEntry(
                name=name,
                entry_type=entry_type,
                start_sector=start_sector,
                size=size,
            ))
        return tuple(entries)

    def open_stream(self, name: str, max_bytes: int) -> bytes | None:
        entry = next((
            item for item in self.entries
            if item.entry_type == 2 and item.name.casefold() == name.casefold()
        ), None)
        if entry is None:
            return None
        if entry.size > max_bytes:
            raise CFBFormatError("Requested stream exceeds safety limit")
        if entry.size >= self.mini_cutoff:
            return self._read_sized_regular_stream(
                entry.start_sector, entry.size, max_bytes)
        if entry.size == 0:
            return b""
        if self.root is None or self.root.size <= 0:
            raise CFBFormatError("Mini stream has no root data")
        if self.root.size > MAX_MINI_STREAM_BYTES:
            raise CFBFormatError("Root mini stream exceeds safety limit")
        mini_stream = self._read_sized_regular_stream(
            self.root.start_sector,
            self.root.size,
            MAX_MINI_STREAM_BYTES,
        )
        mini_fat_size = self.num_mini_fat_sectors * self.sector_size
        if mini_fat_size <= 0 or mini_fat_size > MAX_MINI_STREAM_BYTES:
            raise CFBFormatError("Invalid MiniFAT size")
        mini_fat_data = self._read_sized_regular_stream(
            self.first_mini_fat_sector,
            mini_fat_size,
            MAX_MINI_STREAM_BYTES,
        )
        mini_fat = _little_endian_uint32_array(mini_fat_data)
        data = self._read_chain_to_end(
            entry.start_sector,
            mini_fat,
            self.mini_sector_size,
            max_bytes,
            mini=True,
            mini_stream=mini_stream,
        )
        if len(data) < entry.size:
            raise CFBFormatError("Mini stream is truncated")
        return data[:entry.size]


def read_cfb_stream(
        filepath: str | os.PathLike[str],
        stream_name: str = SUMMARY_INFORMATION_STREAM,
        *,
        max_bytes: int = MAX_PROPERTY_STREAM_BYTES,
) -> bytes | None:
    """Read a root-level CFB stream with bounded allocation and chain checks."""

    limit = int(max_bytes)
    if limit <= 0:
        raise ValueError("max_bytes must be positive")
    with _CompoundFile(filepath) as compound:
        return compound.open_stream(stream_name, limit)


def _canonical_dib(data: bytes) -> tuple[bytes, int]:
    """Validate and trim a DIB, returning bytes and its pixel-data offset."""

    if len(data) < 40:
        raise ThumbnailFormatError("DIB header is truncated")
    header_size = struct.unpack_from("<I", data, 0)[0]
    if header_size not in (40, 108, 124) or header_size > len(data):
        raise ThumbnailFormatError("Unsupported DIB header")
    (
        width,
        height,
        planes,
        bits_per_pixel,
        compression,
        image_size,
    ) = struct.unpack_from("<iiHHII", data, 4)
    colors_used = struct.unpack_from("<I", data, 32)[0]
    if (
            width <= 0 or height == 0
            or abs(width) > MAX_BITMAP_DIMENSION
            or abs(height) > MAX_BITMAP_DIMENSION
            or abs(width) * abs(height) > MAX_BITMAP_PIXELS):
        raise ThumbnailFormatError("Invalid DIB dimensions")
    if planes != 1 or bits_per_pixel not in (1, 4, 8, 16, 24, 32):
        raise ThumbnailFormatError("Unsupported DIB pixel layout")
    if compression not in (0, 1, 2, 3, 6):
        raise ThumbnailFormatError("Unsupported DIB compression")
    if compression == 1 and bits_per_pixel != 8:
        raise ThumbnailFormatError("Invalid RLE8 DIB")
    if compression == 2 and bits_per_pixel != 4:
        raise ThumbnailFormatError("Invalid RLE4 DIB")
    if compression in (3, 6) and bits_per_pixel not in (16, 32):
        raise ThumbnailFormatError("Invalid bitfield DIB")

    external_masks = 0
    if header_size == 40 and compression in (3, 6):
        external_masks = 16 if compression == 6 else 12
    palette_entries = colors_used
    if palette_entries == 0 and bits_per_pixel <= 8:
        palette_entries = 1 << bits_per_pixel
    if palette_entries > 65536:
        raise ThumbnailFormatError("DIB palette exceeds safety limit")
    pixel_offset = header_size + external_masks + palette_entries * 4
    if pixel_offset > len(data):
        raise ThumbnailFormatError("DIB palette is truncated")

    if compression in (0, 3, 6):
        row_size = ((abs(width) * bits_per_pixel + 31) // 32) * 4
        payload_size = row_size * abs(height)
    else:
        if image_size <= 0:
            raise ThumbnailFormatError("Compressed DIB has no payload size")
        payload_size = image_size
    total_size = pixel_offset + payload_size
    if total_size > len(data) or total_size > MAX_DIB_BYTES:
        raise ThumbnailFormatError("DIB pixel data is truncated or too large")
    return bytes(data[:total_size]), pixel_offset


def _dib_from_wmf(data: bytes) -> bytes | None:
    """Extract a DIB from a CF_METAFILEPICT WMF StretchDIB record."""

    search_limit = min(max(0, len(data) - 17), 256)
    for offset in range(0, search_limit + 1, 2):
        try:
            (
                metafile_type,
                header_words,
                version,
                metafile_words,
                _object_count,
                _max_record_words,
                _parameter_count,
            ) = struct.unpack_from("<HHHIHIH", data, offset)
        except struct.error:
            break
        if (
                metafile_type not in (1, 2)
                or header_words != 9
                or version not in (0x0100, 0x0300)
                or metafile_words < 9):
            continue
        metafile_end = offset + metafile_words * 2
        if metafile_end > len(data):
            continue
        record_offset = offset + 18
        valid_metafile = True
        while record_offset + 6 <= metafile_end:
            record_words, function = struct.unpack_from(
                "<IH", data, record_offset)
            if record_words < 3:
                valid_metafile = False
                break
            record_end = record_offset + record_words * 2
            if record_end > metafile_end:
                valid_metafile = False
                break
            if function == META_STRETCHDIB:
                # Record header (6), raster op DWORD (4), colour usage and
                # eight source/destination geometry WORDs (18) precede DIB.
                dib_offset = record_offset + 28
                if dib_offset >= record_end:
                    valid_metafile = False
                    break
                try:
                    dib, _pixel_offset = _canonical_dib(
                        data[dib_offset:record_end])
                except ThumbnailFormatError:
                    valid_metafile = False
                    break
                return dib
            record_offset = record_end
            if function == 0:
                break
        if valid_metafile:
            continue
    return None


def _thumbnail_value_to_dib(value: bytes) -> bytes | None:
    if len(value) < 12 or struct.unpack_from("<I", value, 0)[0] != VT_CF:
        return None
    clip_size = struct.unpack_from("<I", value, 4)[0]
    if clip_size < 4 or clip_size > len(value) - 8:
        raise ThumbnailFormatError("Invalid VT_CF clipboard size")
    clip_end = 8 + clip_size
    clipboard_format = struct.unpack_from("<i", value, 8)[0]
    payload = value[12:clip_end]
    if clipboard_format == -1:
        if len(payload) < 4:
            raise ThumbnailFormatError("VT_CF format identifier is missing")
        clipboard_format = struct.unpack_from("<I", payload, 0)[0]
        payload = payload[4:]
    if clipboard_format in (CF_DIB, CF_DIBV5):
        dib, _pixel_offset = _canonical_dib(payload)
        return dib
    if clipboard_format == CF_METAFILEPICT:
        return _dib_from_wmf(payload)
    return None


def _thumbnail_property_value(stream: bytes) -> bytes | None:
    if len(stream) < 48 or struct.unpack_from("<H", stream, 0)[0] != 0xFFFE:
        raise ThumbnailFormatError("Invalid property-set header")
    section_count = struct.unpack_from("<I", stream, 24)[0]
    if not 1 <= section_count <= 16:
        raise ThumbnailFormatError("Invalid property-set section count")
    descriptors_end = 28 + section_count * 20
    if descriptors_end > len(stream):
        raise ThumbnailFormatError("Property-set descriptors are truncated")

    descriptors = [
        (stream[28 + index * 20:44 + index * 20],
         struct.unpack_from("<I", stream, 44 + index * 20)[0])
        for index in range(section_count)
    ]
    matching = [
        descriptor for descriptor in descriptors
        if descriptor[0] == SUMMARY_INFORMATION_FMTID
    ]
    for _fmtid, section_offset in matching or descriptors:
        if section_offset + 8 > len(stream):
            raise ThumbnailFormatError("Property section is out of bounds")
        section_size, property_count = struct.unpack_from(
            "<II", stream, section_offset)
        if (
                section_size < 8 or section_offset + section_size > len(stream)
                or property_count > 65536
                or 8 + property_count * 8 > section_size):
            raise ThumbnailFormatError("Invalid property section")
        properties = [
            struct.unpack_from(
                "<II", stream, section_offset + 8 + index * 8)
            for index in range(property_count)
        ]
        thumbnail_offsets = [
            offset for property_id, offset in properties
            if property_id == 17
        ]
        if not thumbnail_offsets:
            continue
        property_offset = thumbnail_offsets[0]
        table_end = 8 + property_count * 8
        if not table_end <= property_offset < section_size:
            raise ThumbnailFormatError("Thumbnail property is out of bounds")
        following = [
            offset for _property_id, offset in properties
            if property_offset < offset <= section_size
        ]
        property_end = min(following, default=section_size)
        return stream[
            section_offset + property_offset:
            section_offset + property_end
        ]
    return None


def extract_thumbnail_bmp(summary_information: bytes) -> bytes | None:
    """Convert PIDSI_THUMBNAIL from SummaryInformation into BMP bytes."""

    value = _thumbnail_property_value(bytes(summary_information))
    if value is None:
        return None
    dib = _thumbnail_value_to_dib(value)
    if dib is None:
        return None
    canonical, pixel_offset = _canonical_dib(dib)
    bitmap_offset = 14 + pixel_offset
    bitmap_size = 14 + len(canonical)
    header = struct.pack(
        "<2sIHHI", b"BM", bitmap_size, 0, 0, bitmap_offset)
    return header + canonical


def max_thumbnail_bytes(
        max_path: str | os.PathLike[str],
) -> bytes | None:
    """Safely return an embedded MAX thumbnail as BMP bytes."""

    try:
        stream = read_cfb_stream(max_path)
        if stream is None:
            return None
        return extract_thumbnail_bmp(stream)
    except (OSError, CFBFormatError, ThumbnailFormatError, struct.error):
        return None


def _cache_key_from_metadata(
        resolved_path: str | os.PathLike[str],
        file_size: int,
        modified_ns: int,
) -> str:
    """Build the canonical cache key without touching the source file."""

    source = Path(resolved_path)
    size = int(file_size)
    mtime_ns = int(modified_ns)
    if size < 0:
        raise ValueError("file_size must not be negative")
    digest = hashlib.sha256()
    digest.update(CACHE_SCHEMA.encode("ascii"))
    digest.update(b"\0")
    digest.update(os.path.normcase(str(source)).encode(
        "utf-8", errors="surrogatepass"))
    digest.update(b"\0")
    digest.update(str(size).encode("ascii"))
    digest.update(b"\0")
    digest.update(str(mtime_ns).encode("ascii"))
    return digest.hexdigest()


def _source_fingerprint(
        max_path: str | os.PathLike[str],
) -> tuple[Path, os.stat_result, str]:
    source = Path(max_path).expanduser().resolve(strict=True)
    metadata = source.stat()
    key = _cache_key_from_metadata(
        source, metadata.st_size, metadata.st_mtime_ns)
    return source, metadata, key


def _cache_paths_from_key(
        key: str,
        cache_root: str | os.PathLike[str],
) -> tuple[Path, Path]:
    directory = Path(cache_root).expanduser() / key[:2]
    return directory / f"{key}.bmp", directory / f"{key}.none"


def _cache_paths(
        max_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
) -> tuple[Path, os.stat_result, Path, Path]:
    source, metadata, key = _source_fingerprint(max_path)
    bitmap_path, missing_path = _cache_paths_from_key(key, cache_root)
    return (
        source,
        metadata,
        bitmap_path,
        missing_path,
    )


def _looks_like_cached_bmp(path: Path) -> bool:
    try:
        if path.stat().st_size < 54:
            return False
        with path.open("rb") as stream:
            return stream.read(2) == b"BM"
    except OSError:
        return False


def cached_thumbnail_path(
        max_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
) -> Path | None:
    """Return a valid positive cache hit for the current MAX fingerprint."""

    try:
        _source, _metadata, bitmap_path, _missing_path = _cache_paths(
            max_path, cache_root)
    except OSError:
        return None
    return bitmap_path if _looks_like_cached_bmp(bitmap_path) else None


def cached_thumbnail_path_for_metadata(
        resolved_path: str | os.PathLike[str],
        file_size: int,
        modified_ns: int,
        cache_root: str | os.PathLike[str],
) -> Path | None:
    """Return a cache hit using metadata already collected by an asset scan.

    ``resolved_path`` must be the same resolved path that would be supplied to
    :func:`ensure_cached_thumbnail`.  This function performs no source-file
    ``resolve()`` or ``stat()`` call; only the candidate cache file is read.
    """

    try:
        key = _cache_key_from_metadata(
            resolved_path, file_size, modified_ns)
        bitmap_path, _missing_path = _cache_paths_from_key(key, cache_root)
    except (OSError, TypeError, ValueError, OverflowError):
        return None
    return bitmap_path if _looks_like_cached_bmp(bitmap_path) else None


def negative_thumbnail_cache_hit_for_metadata(
        resolved_path: str | os.PathLike[str],
        file_size: int,
        modified_ns: int,
        cache_root: str | os.PathLike[str],
) -> bool:
    """Return whether unchanged source metadata has a negative cache marker.

    The source path itself is never resolved or inspected.  Symlinks and
    non-regular filesystem objects at the expected ``.none`` path do not
    count as negative hits.
    """

    try:
        key = _cache_key_from_metadata(
            resolved_path, file_size, modified_ns)
        _bitmap_path, missing_path = _cache_paths_from_key(key, cache_root)
        metadata = missing_path.stat(follow_symlinks=False)
    except (OSError, TypeError, ValueError, OverflowError):
        return False
    return stat_module.S_ISREG(metadata.st_mode)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f".{path.name}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def ensure_cached_thumbnail(
        max_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
) -> Path | None:
    """Extract and atomically cache a thumbnail; safely return ``None``.

    The cache identity includes normalized source path, size, nanosecond mtime,
    and :data:`CACHE_SCHEMA`.  A ``.none`` marker prevents repeated parsing of
    an unchanged MAX file that has no usable embedded thumbnail.
    """

    try:
        source, before, bitmap_path, missing_path = _cache_paths(
            max_path, cache_root)
        if _looks_like_cached_bmp(bitmap_path):
            return bitmap_path
        if missing_path.is_file():
            return None
        bitmap = max_thumbnail_bytes(source)
        after = source.stat()
        if (
                before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            return None
        if bitmap is None:
            _atomic_write(missing_path, b"")
            try:
                bitmap_path.unlink()
            except FileNotFoundError:
                pass
            return None
        _atomic_write(bitmap_path, bitmap)
        try:
            missing_path.unlink()
        except FileNotFoundError:
            pass
        return bitmap_path
    except (
            OSError, CFBFormatError, ThumbnailFormatError,
            ValueError, OverflowError, struct.error):
        return None


_CACHE_FILE_PATTERN = re.compile(
    r"^(?P<key>[0-9a-f]{64})\.(?P<kind>bmp|none)$")
_CACHE_TEMP_PATTERN = re.compile(
    r"^\.(?P<key>[0-9a-f]{64})\.(?:bmp|none)\."
    r"[0-9a-f]{12}\.tmp$")


def _safe_scandir(path: Path | str):
    """Yield directory entries while containing mid-iteration I/O errors."""

    try:
        entries = os.scandir(path)
    except OSError:
        return
    with entries:
        while True:
            try:
                yield next(entries)
            except StopIteration:
                return
            except OSError:
                return


def _cache_files(cache_root: Path):
    """Yield only files whose paths match this module's cache schema."""

    for bucket in _safe_scandir(cache_root):
        try:
            if (
                    not bucket.is_dir(follow_symlinks=False)
                    or len(bucket.name) != 2
                    or any(char not in "0123456789abcdef"
                           for char in bucket.name)):
                continue
        except OSError:
            continue
        for entry in _safe_scandir(bucket.path):
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            match = _CACHE_FILE_PATTERN.fullmatch(entry.name)
            kind = match.group("kind") if match else ""
            if match is None:
                match = _CACHE_TEMP_PATTERN.fullmatch(entry.name)
                kind = "tmp" if match else ""
            if match is None or match.group("key")[:2] != bucket.name:
                continue
            yield Path(entry.path), kind


def prune_thumbnail_cache(
        cache_root: str | os.PathLike[str],
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        max_age_seconds: float = DEFAULT_CACHE_MAX_AGE_SECONDS,
        max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
) -> ThumbnailCachePruneResult:
    """Safely prune rebuildable thumbnail-cache files.

    Stale temporary files and cache entries older than ``max_age_seconds``
    are removed first.  Remaining positive and negative entries are then
    evicted oldest-first until both their total size fits ``max_bytes`` and
    their count fits ``max_entries``.  Only the exact ``.bmp``, ``.none``,
    and atomic ``.tmp`` names generated by this module are considered;
    symlinks, unknown files, and filesystem errors are skipped.
    """

    try:
        budget = max(0, int(max_bytes))
        maximum_age = max(0.0, float(max_age_seconds))
        root = Path(cache_root).expanduser()
    except (OSError, TypeError, ValueError, OverflowError):
        return ThumbnailCachePruneResult()
    try:
        entry_budget = int(max_entries)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("max_entries must be a positive integer") from exc
    if entry_budget <= 0:
        raise ValueError("max_entries must be a positive integer")
    now = time.time()
    temporary_age = min(maximum_age, STALE_TEMP_MAX_AGE_SECONDS)
    scanned = 0
    removed = 0
    removed_bytes = 0
    retained: list[tuple[float, int, Path]] = []

    for path, kind in _cache_files(root):
        try:
            metadata = path.stat(follow_symlinks=False)
        except OSError:
            continue
        scanned += 1
        age = max(0.0, now - metadata.st_mtime)
        expired = (
            age > temporary_age if kind == "tmp" else age > maximum_age)
        if expired:
            try:
                path.unlink()
            except OSError:
                continue
            removed += 1
            removed_bytes += metadata.st_size
            continue
        if kind != "tmp":
            retained.append((metadata.st_mtime, metadata.st_size, path))

    retained_bytes = sum(item[1] for item in retained)
    retained_count = len(retained)
    if retained_bytes > budget or retained_count > entry_budget:
        for _mtime, size, path in sorted(retained, key=lambda item: item[0]):
            if retained_bytes <= budget and retained_count <= entry_budget:
                break
            try:
                path.unlink()
            except OSError:
                continue
            removed += 1
            removed_bytes += size
            retained_bytes = max(0, retained_bytes - size)
            retained_count -= 1

    return ThumbnailCachePruneResult(
        scanned_files=scanned,
        removed_files=removed,
        removed_bytes=removed_bytes,
        retained_bytes=retained_bytes,
    )


__all__ = (
    "CACHE_SCHEMA",
    "CFBFormatError",
    "SUMMARY_INFORMATION_STREAM",
    "ThumbnailCachePruneResult",
    "ThumbnailFormatError",
    "cached_thumbnail_path",
    "cached_thumbnail_path_for_metadata",
    "ensure_cached_thumbnail",
    "extract_thumbnail_bmp",
    "max_thumbnail_bytes",
    "negative_thumbnail_cache_hit_for_metadata",
    "prune_thumbnail_cache",
    "read_cfb_stream",
)
