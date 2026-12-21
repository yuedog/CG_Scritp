# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Safe, Blender-independent helpers for MAX files in ZIP, 7Z, and RAR."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable
import hashlib
import importlib
import json
import ntpath
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile


MAX_ARCHIVE_MEMBERS = 100_000
MAX_SINGLE_FILE_SIZE = 64 * 1024 ** 3
MAX_TOTAL_UNCOMPRESSED_SIZE = 128 * 1024 ** 3
MAX_COMPRESSION_RATIO = 2_000
MIN_RATIO_CHECK_SIZE = 256 * 1024 ** 2
RAR50_DEFAULT_BUFFERED_DECODE_SIZE = 512 * 1024 ** 2
MAX_RAR50_BUFFERED_DECODE_SIZE = 1024 ** 3
BUNDLED_DISK_EXTRACTOR_VERSION = "7-Zip 26.02"
BUNDLED_DISK_EXTRACTOR_HASHES = {
    "windows_x64": {
        "7z.exe": (
            "83967f1b02b43c4efeda302795722c809e0e81b8307de73558d10484d5676a7d"
        ),
        "7z.dll": (
            "69fd4df057985c40e510e2fac182881c7f85e90aa13ec703f763a8fdb2ce61f8"
        ),
    },
    "linux_x64": {
        "7zz": (
            "1676a968815b92e865bc0ffeecee3fa284ba4402bf23dc2bec2412c4b502e922"
        ),
    },
    "linux_arm64": {
        "7zz": (
            "41ca798f0c0652c435cbdd9c3ba49d703c9410c597f40a5cd336304b3964c674"
        ),
    },
    "macos_universal2": {
        "7zz": (
            "9c56cf3379a0d8544e9244958b96fdc7c17f9ce70f5a160eb2b41f5f3df96d8c"
        ),
    },
}
CACHE_MARKER = ".io_scene_max_zip.json"
COPY_BUFFER_SIZE = 1024 * 1024
CACHE_REMOVE_RETRIES = 6
SUPPORTED_ARCHIVE_EXTENSIONS = frozenset({".zip", ".maxzip", ".7z", ".rar"})
ARCHIVE_FORMAT_ZIP = "zip"
ARCHIVE_FORMAT_7Z = "7z"
ARCHIVE_FORMAT_RAR = "rar"

_SEVEN_Z_SIGNATURE = b"7z\xbc\xaf'\x1c"
_RAR4_SIGNATURE = b"Rar!\x1a\x07\x00"
_RAR5_SIGNATURE = b"Rar!\x1a\x07\x01\x00"

ProgressCallback = Callable[[int, int, str], None]

_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


class MaxZipError(Exception):
    """Base class for ZIP import errors that are safe to show to users."""


class InvalidMaxZipError(MaxZipError):
    """Raised when a file is not a readable ZIP archive."""


class UnsafeMaxZipError(MaxZipError):
    """Raised when an archive contains an unsafe member or resource pattern."""


class EmptyMaxZipError(MaxZipError):
    """Raised when an archive contains no supported MAX asset files.

    The exception name is retained for compatibility with callers that used
    the original MAX-only archive workflow.
    """


@dataclass(frozen=True)
class ArchiveMember:
    """Validated metadata for one archive member."""

    source_name: str
    relative_path: PurePosixPath
    is_directory: bool
    file_size: int
    compressed_size: int
    crc: int


@dataclass(frozen=True)
class PreparedMaxFile:
    """One MAX file extracted from an archive."""

    relative_path: str
    filepath: Path


@dataclass(frozen=True)
class PreparedMaterialFile:
    """One 3ds Max material library extracted from an archive."""

    relative_path: str
    filepath: Path


@dataclass(frozen=True)
class PreparedZipArchive:
    """A validated archive and its persistent extracted cache."""

    archive_path: Path
    cache_directory: Path
    max_files: tuple[PreparedMaxFile, ...]
    material_files: tuple[PreparedMaterialFile, ...]
    reused_cache: bool


def detect_archive_format(
        archive_path: str | os.PathLike[str],
) -> str | None:
    """Detect ZIP, 7Z, or RAR from file contents before its extension.

    Asset sites sometimes distribute a RAR5 archive with a ``.zip`` name.
    Routing by suffix sends those files to both Python's ZIP reader and
    Blender's Extension installer, so the signature must be authoritative.
    """

    path = Path(archive_path).expanduser()
    try:
        with path.open("rb") as stream:
            signature = stream.read(8)
    except OSError:
        signature = b""

    if signature.startswith(_RAR5_SIGNATURE) or signature.startswith(
            _RAR4_SIGNATURE):
        return ARCHIVE_FORMAT_RAR
    if signature.startswith(_SEVEN_Z_SIGNATURE):
        return ARCHIVE_FORMAT_7Z
    try:
        if zipfile.is_zipfile(path):
            return ARCHIVE_FORMAT_ZIP
    except OSError:
        pass

    # Preserve the format-specific error message for a damaged archive whose
    # extension is otherwise valid.  A valid signature always wins above.
    suffix = path.suffix.casefold()
    if suffix in {".zip", ".maxzip"}:
        return ARCHIVE_FORMAT_ZIP
    if suffix == ".7z":
        return ARCHIVE_FORMAT_7Z
    if suffix == ".rar":
        return ARCHIVE_FORMAT_RAR
    return None


def _safe_relative_path(filename: str) -> PurePosixPath:
    """Return a normalized relative path or reject the archive member."""

    if not filename or "\x00" in filename:
        raise UnsafeMaxZipError("ZIP contains an empty or invalid filename")

    normalized = filename.replace("\\", "/")
    drive, _tail = ntpath.splitdrive(normalized)
    path = PurePosixPath(normalized)
    if drive or path.is_absolute() or normalized.startswith(("/", "//")):
        raise UnsafeMaxZipError(
            f"ZIP contains an absolute path: {filename!r}")

    if not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise UnsafeMaxZipError(
            f"ZIP contains an unsafe relative path: {filename!r}")

    for part in path.parts:
        if ":" in part or part.endswith((" ", ".")):
            raise UnsafeMaxZipError(
                f"ZIP contains a filename unsupported on Windows: {filename!r}")
        base_name = part.rstrip(" .").split(".", 1)[0].upper()
        if base_name in _WINDOWS_RESERVED_NAMES:
            raise UnsafeMaxZipError(
                f"ZIP contains a reserved Windows filename: {filename!r}")

    return path


def _legacy_zip_name_score(value: str) -> int:
    """Prefer readable Unicode over CP437 mojibake in legacy ZIP names."""

    score = 0
    for character in value:
        codepoint = ord(character)
        if character == "\ufffd" or codepoint < 0x20 and character not in "\t":
            score -= 40
        elif 0x2500 <= codepoint <= 0x259F:
            score -= 12
        elif 0x4E00 <= codepoint <= 0x9FFF:
            score += 3
        elif (0x3040 <= codepoint <= 0x30FF
              or 0xAC00 <= codepoint <= 0xD7AF):
            score += 4
    return score


def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    """Recover Unicode names from ZIPs saved without the UTF-8 flag.

    Python correctly exposes the original filename bytes through a CP437
    round-trip when bit 11 is unset.  Some Windows archivers instead stored
    GBK/GB18030, Shift-JIS, or Big5 bytes in that field.  Only names showing
    strong CP437 mojibake are reconsidered, so ordinary ZIP filenames retain
    their standard interpretation.
    """

    filename = info.filename
    if info.flag_bits & 0x800:
        return filename
    if not any(0x2500 <= ord(character) <= 0x259F for character in filename):
        return filename
    try:
        raw_name = filename.encode("cp437")
    except UnicodeEncodeError:
        return filename

    original_score = _legacy_zip_name_score(filename)
    for encoding in ("utf-8", "gb18030", "cp932", "cp950"):
        try:
            candidate = raw_name.decode(encoding)
        except UnicodeDecodeError:
            continue
        candidate_score = _legacy_zip_name_score(candidate)
        if candidate_score > original_score:
            # The order is intentional: UTF-8 is authoritative when valid,
            # while GB18030 is the superset most commonly used by legacy MAX
            # asset archives from Windows.  Later codecs are fallbacks only
            # when the earlier byte sequence is invalid.
            return candidate
    return filename


def _validate_members(infos: Iterable[zipfile.ZipInfo]) -> tuple[ArchiveMember, ...]:
    """Validate central-directory metadata before writing anything to disk."""

    infos = tuple(infos)
    if len(infos) > MAX_ARCHIVE_MEMBERS:
        raise UnsafeMaxZipError(
            f"ZIP contains too many entries ({len(infos):,})")

    members: list[ArchiveMember] = []
    seen_paths: set[str] = set()
    total_size = 0

    for info in infos:
        decoded_filename = _decode_zip_member_name(info)
        relative_path = _safe_relative_path(decoded_filename)
        collision_key = relative_path.as_posix().casefold()
        if collision_key in seen_paths:
            raise UnsafeMaxZipError(
                f"ZIP contains duplicate paths: {relative_path.as_posix()!r}")
        seen_paths.add(collision_key)

        if info.flag_bits & 0x1:
            raise UnsafeMaxZipError(
                f"Encrypted ZIP entries are not supported: {info.filename!r}")

        unix_mode = (info.external_attr >> 16) & 0xFFFF
        file_type = stat.S_IFMT(unix_mode)
        if file_type == stat.S_IFLNK:
            raise UnsafeMaxZipError(
                f"ZIP symbolic links are not supported: {info.filename!r}")
        if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
            raise UnsafeMaxZipError(
                f"ZIP contains an unsupported special file: {info.filename!r}")

        is_directory = (
            info.is_dir()
            or info.filename.replace("\\", "/").endswith("/")
            or file_type == stat.S_IFDIR
        )
        if not is_directory:
            if info.file_size > MAX_SINGLE_FILE_SIZE:
                raise UnsafeMaxZipError(
                    f"ZIP member is too large: {info.filename!r}")
            total_size += info.file_size
            if total_size > MAX_TOTAL_UNCOMPRESSED_SIZE:
                raise UnsafeMaxZipError(
                    "ZIP expands beyond the supported safety limit")

            if info.file_size >= MIN_RATIO_CHECK_SIZE:
                compressed_size = max(info.compress_size, 1)
                if info.file_size / compressed_size > MAX_COMPRESSION_RATIO:
                    raise UnsafeMaxZipError(
                        f"Suspicious ZIP compression ratio: {info.filename!r}")

        members.append(ArchiveMember(
            source_name=info.filename,
            relative_path=relative_path,
            is_directory=is_directory,
            file_size=info.file_size,
            compressed_size=info.compress_size,
            crc=info.CRC,
        ))

    return tuple(members)


def _validate_archive_member_records(
        records: Iterable[dict],
) -> tuple[ArchiveMember, ...]:
    """Validate normalized metadata supplied by the embedded backends."""

    records = tuple(records)
    if len(records) > MAX_ARCHIVE_MEMBERS:
        raise UnsafeMaxZipError(
            f"Archive contains too many entries ({len(records):,})")

    members: list[ArchiveMember] = []
    seen_paths: set[str] = set()
    total_size = 0
    for record in records:
        filename = str(record.get("name", "") or "")
        relative_path = _safe_relative_path(filename)
        collision_key = relative_path.as_posix().casefold()
        if collision_key in seen_paths:
            raise UnsafeMaxZipError(
                f"Archive contains duplicate paths: "
                f"{relative_path.as_posix()!r}")
        seen_paths.add(collision_key)

        if bool(record.get("encrypted", False)):
            raise UnsafeMaxZipError(
                f"Encrypted archive entries are not supported: {filename!r}")
        if bool(record.get("link", False)) or bool(
                record.get("special", False)):
            raise UnsafeMaxZipError(
                f"Archive contains a link or special entry: {filename!r}")

        is_directory = bool(record.get("directory", False))
        is_file = bool(record.get("file", not is_directory))
        if not is_directory and not is_file:
            raise UnsafeMaxZipError(
                f"Archive contains an unsupported entry: {filename!r}")
        try:
            file_size = int(record.get("size", 0) or 0)
            compressed_size = int(record.get("compressed", 0) or 0)
            crc = int(record.get("crc", 0) or 0)
        except (TypeError, ValueError) as exc:
            raise InvalidMaxZipError(
                f"Archive has invalid metadata: {filename!r}") from exc
        if file_size < 0 or compressed_size < 0:
            raise UnsafeMaxZipError(
                f"Archive has invalid size metadata: {filename!r}")

        if not is_directory:
            if file_size > MAX_SINGLE_FILE_SIZE:
                raise UnsafeMaxZipError(
                    f"Archive member is too large: {filename!r}")
            total_size += file_size
            if total_size > MAX_TOTAL_UNCOMPRESSED_SIZE:
                raise UnsafeMaxZipError(
                    "Archive expands beyond the supported safety limit")
            # Solid archives may report packed size only for the first member.
            if (
                    file_size >= MIN_RATIO_CHECK_SIZE
                    and compressed_size > 0
                    and file_size / compressed_size > MAX_COMPRESSION_RATIO):
                raise UnsafeMaxZipError(
                    f"Suspicious archive compression ratio: {filename!r}")

        members.append(ArchiveMember(
            source_name=filename,
            relative_path=relative_path,
            is_directory=is_directory,
            file_size=file_size,
            compressed_size=compressed_size,
            crc=crc,
        ))
    return tuple(members)


def _audit_extracted_tree(
        staging: Path, members: Iterable[ArchiveMember]) -> None:
    """Reject links, reparse points, missing files, and unexpected outputs."""

    expected = {
        member.relative_path.as_posix().casefold(): member
        for member in members
    }
    expected_directories: set[str] = set()
    for member in members:
        parents = member.relative_path.parents
        for parent in parents:
            if parent != PurePosixPath("."):
                expected_directories.add(parent.as_posix().casefold())
    actual: set[str] = set()
    for path in staging.rglob("*"):
        relative = path.relative_to(staging).as_posix()
        key = relative.casefold()
        try:
            metadata = path.lstat()
        except OSError as exc:
            raise UnsafeMaxZipError(
                f"Could not inspect extracted entry: {relative!r}") from exc
        file_attributes = getattr(metadata, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if path.is_symlink() or file_attributes & reparse_flag:
            raise UnsafeMaxZipError(
                f"Archive extracted a link or reparse point: {relative!r}")
        if key not in expected and not (
                path.is_dir() and key in expected_directories):
            raise UnsafeMaxZipError(
                f"Archive extracted an unexpected entry: {relative!r}")
        if key not in expected:
            continue
        member = expected[key]
        if member.is_directory != path.is_dir():
            raise UnsafeMaxZipError(
                f"Archive entry type changed while extracting: {relative!r}")
        if not member.is_directory and metadata.st_size != member.file_size:
            raise UnsafeMaxZipError(
                f"Archive entry size changed while extracting: {relative!r}")
        actual.add(key)

    missing = [
        member.relative_path.as_posix()
        for key, member in expected.items()
        if key not in actual and not member.is_directory
    ]
    if missing:
        raise UnsafeMaxZipError(
            f"Archive did not extract a listed file: {missing[0]!r}")


def _cache_key(archive_path: Path, members: Iterable[ArchiveMember]) -> str:
    """Build a stable cache key without hashing every byte of a large archive."""

    archive_stat = archive_path.stat()
    digest = hashlib.sha256()
    digest.update(os.path.normcase(
        str(archive_path.resolve())).encode("utf-8"))
    digest.update(str(archive_stat.st_size).encode("ascii"))
    digest.update(str(archive_stat.st_mtime_ns).encode("ascii"))
    for member in members:
        digest.update(member.relative_path.as_posix().encode("utf-8"))
        digest.update(member.file_size.to_bytes(8, "little", signed=False))
        digest.update(member.compressed_size.to_bytes(8, "little", signed=False))
        digest.update(member.crc.to_bytes(4, "little", signed=False))
    return digest.hexdigest()[:24]


def _is_within_directory(path: Path, directory: Path) -> bool:
    try:
        return os.path.commonpath((
            str(path.resolve(strict=False)),
            str(directory.resolve(strict=False)),
        )) == str(directory.resolve(strict=False))
    except ValueError:
        return False


def _embedded_platform_key() -> str:
    """Return the bundled native-backend directory for this Blender build."""

    machine = platform.machine().casefold().replace("-", "_")
    if sys.platform == "darwin":
        if machine in {"x86_64", "amd64", "arm64", "aarch64"}:
            return "macos_universal2"
    elif sys.platform.startswith("linux"):
        if machine in {"x86_64", "amd64"}:
            return "linux_x64"
        if machine in {"arm64", "aarch64"}:
            return "linux_arm64"
    elif os.name == "nt" or sys.platform in {"win32", "cygwin"}:
        if machine in {"x86_64", "amd64"}:
            return "windows_x64"
    raise InvalidMaxZipError(
        "The embedded RAR backend does not support this platform: "
        f"{sys.platform}/{machine or 'unknown'}")


def _embedded_vendor_root() -> Path:
    return Path(__file__).resolve().parent / "_vendor" / "archive"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(4 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _bundled_disk_extractor() -> Path:
    """Return the verified, platform-local large-archive extractor.

    The normal ZIP/7Z/RAR routes remain in-process.  This executable is a
    bundled last-resort path for RAR5 filters which the in-process decoder can
    only apply after buffering an entire multi-gigabyte member.  It is never
    discovered from PATH or an environment variable.
    """

    platform_key = _embedded_platform_key()
    expected_files = BUNDLED_DISK_EXTRACTOR_HASHES.get(platform_key)
    if not expected_files:
        raise InvalidMaxZipError(
            "The bundled large-RAR disk backend does not support this platform")
    directory = (_embedded_vendor_root() / platform_key / "7zip").resolve()
    if not directory.is_dir() or not _is_within_directory(
            directory, _embedded_vendor_root()):
        raise InvalidMaxZipError(
            "The bundled large-RAR disk backend is missing")
    for filename, expected_hash in expected_files.items():
        path = (directory / filename).resolve()
        if (
                not path.is_file()
                or not _is_within_directory(path, directory)
                or _file_sha256(path).casefold() != expected_hash.casefold()):
            raise InvalidMaxZipError(
                "The bundled large-RAR disk backend failed integrity checking")
    executable = directory / (
        "7z.exe" if platform_key == "windows_x64" else "7zz")
    if os.name != "nt":
        try:
            mode = executable.stat().st_mode
            if not mode & stat.S_IXUSR:
                executable.chmod(mode | stat.S_IXUSR)
        except OSError as exc:
            raise InvalidMaxZipError(
                "The bundled large-RAR disk backend is not executable") from exc
    return executable


def _import_embedded_module(name: str, directories: Iterable[Path]):
    """Import only a module shipped inside MaxAsset, never a system tool."""

    roots = tuple(Path(directory).resolve() for directory in directories)
    for root in roots:
        if not root.is_dir():
            raise InvalidMaxZipError(
                f"Embedded archive component is missing: {root.name}")
    for root in reversed(roots):
        value = str(root)
        if value not in sys.path:
            sys.path.insert(0, value)
    importlib.invalidate_caches()
    try:
        module = importlib.import_module(name)
    except (ImportError, OSError) as exc:
        raise InvalidMaxZipError(
            f"Could not load the embedded {name} archive backend: {exc}") from exc

    module_path = Path(str(getattr(module, "__file__", "") or ""))
    if not module_path or not any(
            _is_within_directory(module_path, root) for root in roots):
        raise InvalidMaxZipError(
            f"Refusing a non-bundled {name} archive backend")
    return module


def _import_embedded_py7zr():
    common = _embedded_vendor_root() / "common"
    return _import_embedded_module("py7zr", (common,))


def _import_embedded_rars():
    platform_root = _embedded_vendor_root() / _embedded_platform_key()
    return _import_embedded_module("rars", (platform_root,))


def _embedded_7z_members(archive_path: Path) -> tuple[ArchiveMember, ...]:
    py7zr = _import_embedded_py7zr()
    try:
        with py7zr.SevenZipFile(str(archive_path), mode="r") as archive:
            if archive.needs_password():
                raise UnsafeMaxZipError(
                    f"Encrypted 7Z archives are not supported: "
                    f"{archive_path.name}")
            records = ({
                "name": info.filename,
                "directory": bool(info.is_directory),
                "file": bool(info.is_file),
                "link": bool(info.is_symlink),
                "encrypted": False,
                "size": info.uncompressed,
                "compressed": info.compressed,
                "crc": info.crc32,
            } for info in archive.list())
            return _validate_archive_member_records(records)
    except MaxZipError:
        raise
    except Exception as exc:
        raise InvalidMaxZipError(
            f"Embedded 7Z backend could not read {archive_path.name}: "
            f"{exc}") from exc


def _rar_detail_is_link(detail) -> bool:
    if not isinstance(detail, dict):
        return False
    return any(
        value is not None
        and value is not False
        and value != ""
        and value != 0
        and str(value).casefold() != "none"
        and any(token in str(key).casefold()
                for token in ("link", "redirect"))
        for key, value in detail.items()
    )


def _rar_info_value(info, name: str, default=None):
    value = getattr(info, name, default)
    return value() if callable(value) else value


def _rar_posix_file_type(info, file_mode: int) -> int:
    """Return POSIX type bits only when the RAR member uses Unix attrs.

    RAR5 stores ``file_attr`` in the namespace selected by ``host_os``.
    Windows attributes can legitimately contain values such as ``0x120020``;
    passing those to :func:`stat.S_IFMT` on Windows raises ``OverflowError``
    and also misreads bit ``0x2000`` as a character device.  The bundled
    reader exposes host 0 as Windows and host 1 as Unix, so only Unix records
    may be interpreted with the POSIX mode mask.
    """

    host_os = _rar_info_value(info, "host_os", None)
    host_token = str(host_os).strip().casefold()
    if host_token not in {"1", "unix", "posix"}:
        return 0
    return int(file_mode) & 0o170000


def _embedded_rar_members(archive_path: Path) -> tuple[ArchiveMember, ...]:
    rars = _import_embedded_rars()
    try:
        archive = rars.RarFile(str(archive_path))
        if bool(archive.needs_password):
            raise UnsafeMaxZipError(
                f"Encrypted RAR archives are not supported: "
                f"{archive_path.name}")
        records = []
        for info in archive.infolist():
            file_mode = int(_rar_info_value(info, "file_attr", 0) or 0)
            file_type = _rar_posix_file_type(info, file_mode)
            is_directory = bool(_rar_info_value(info, "is_dir", False))
            is_special = file_type not in {
                0, stat.S_IFREG, stat.S_IFDIR,
            }
            records.append({
                "name": _rar_info_value(info, "filename", ""),
                "directory": is_directory,
                "file": not is_directory and not is_special,
                "link": _rar_detail_is_link(
                    _rar_info_value(info, "detail", None)),
                "special": is_special,
                "encrypted": bool(_rar_info_value(
                    info, "is_encrypted", False)),
                "size": _rar_info_value(info, "file_size", 0),
                "compressed": _rar_info_value(info, "compress_size", 0),
                "crc": _rar_info_value(
                    info, "CRC", _rar_info_value(info, "crc", 0)),
            })
        return _validate_archive_member_records(records)
    except MaxZipError:
        raise
    except Exception as exc:
        raise InvalidMaxZipError(
            f"Embedded RAR backend could not read {archive_path.name}: "
            f"{exc}") from exc


def _embedded_archive_members(
        archive_path: Path,
        archive_format: str | None = None,
) -> tuple[tuple[ArchiveMember, ...], str]:
    archive_format = archive_format or detect_archive_format(archive_path)
    if archive_format == ARCHIVE_FORMAT_7Z:
        return _embedded_7z_members(archive_path), "py7zr-1.1.3"
    if archive_format == ARCHIVE_FORMAT_RAR:
        return _embedded_rar_members(archive_path), "rars-0.4.9"
    raise InvalidMaxZipError(
        f"Unsupported embedded archive format: {archive_path.name}")


def archive_members(
        archive_path: str | os.PathLike[str],
) -> tuple[ArchiveMember, ...]:
    """Return the fully validated member list without extracting an archive.

    This deliberately performs the same central-directory audit as the full
    importer.  Browser helpers can therefore inspect an archive for a preview
    without trusting a filename supplied by the archive itself.
    """

    path = Path(archive_path).expanduser().resolve()
    archive_format = detect_archive_format(path)
    if archive_format == ARCHIVE_FORMAT_ZIP:
        try:
            with zipfile.ZipFile(path, "r") as archive:
                return _validate_members(archive.infolist())
        except MaxZipError:
            raise
        except (OSError, zipfile.BadZipFile) as exc:
            raise InvalidMaxZipError(
                f"File is not a readable ZIP archive: {path.name}") from exc
    if archive_format in {ARCHIVE_FORMAT_7Z, ARCHIVE_FORMAT_RAR}:
        return _embedded_archive_members(path, archive_format)[0]
    raise InvalidMaxZipError(
        f"Unsupported archive format: {path.name}")


def _read_limited(stream, expected_size: int, maximum_size: int) -> bytes:
    """Read one already-validated member without exceeding ``maximum_size``."""

    if expected_size < 0 or expected_size > maximum_size:
        raise UnsafeMaxZipError("Archive preview member exceeds its size limit")
    data = bytearray()
    while len(data) <= maximum_size:
        chunk = stream.read(min(COPY_BUFFER_SIZE, maximum_size + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if len(data) != expected_size:
        raise InvalidMaxZipError(
            "Archive member size does not match its validated metadata")
    return bytes(data)


def read_archive_member(
        archive_path: str | os.PathLike[str],
        relative_path: str | PurePosixPath,
        *,
        maximum_size: int,
) -> bytes:
    """Read one safe archive member without extracting the rest of the archive.

    The caller supplies a strict application-level limit (material thumbnails
    use a much smaller one than the general importer).  ZIP and RAR readers
    stream directly; 7Z extracts only the selected target into a private
    temporary directory, which is required for solid 7Z archives.
    """

    path = Path(archive_path).expanduser().resolve()
    wanted = _safe_relative_path(str(relative_path))
    members = archive_members(path)
    member = next((candidate for candidate in members if (
        candidate.relative_path == wanted and not candidate.is_directory)), None)
    if member is None:
        raise InvalidMaxZipError(
            f"Archive member was not found: {wanted.as_posix()}")
    limit = max(1, int(maximum_size))
    if member.file_size > limit:
        raise UnsafeMaxZipError(
            f"Archive preview member is too large: {wanted.as_posix()}")

    archive_format = detect_archive_format(path)
    try:
        if archive_format == ARCHIVE_FORMAT_ZIP:
            with zipfile.ZipFile(path, "r") as archive:
                with archive.open(member.source_name, "r") as stream:
                    return _read_limited(stream, member.file_size, limit)
        if archive_format == ARCHIVE_FORMAT_RAR:
            rars = _import_embedded_rars()
            archive = rars.RarFile(str(path))
            if bool(archive.needs_password):
                raise UnsafeMaxZipError(
                    "Encrypted RAR archives are not supported")
            with archive.open(member.source_name) as stream:
                return _read_limited(stream, member.file_size, limit)
        if archive_format == ARCHIVE_FORMAT_7Z:
            py7zr = _import_embedded_py7zr()
            with tempfile.TemporaryDirectory(prefix="maxasset-preview-") as raw:
                destination = Path(raw)
                with py7zr.SevenZipFile(str(path), mode="r") as archive:
                    if archive.needs_password():
                        raise UnsafeMaxZipError(
                            "Encrypted 7Z archives are not supported")
                    archive.extract(
                        path=destination, targets=[member.source_name])
                extracted = destination.joinpath(*member.relative_path.parts)
                if not extracted.is_file() or extracted.is_symlink():
                    raise InvalidMaxZipError(
                        "Archive preview member was not extracted safely")
                with extracted.open("rb") as stream:
                    return _read_limited(stream, member.file_size, limit)
    except MaxZipError:
        raise
    except Exception as exc:
        label = "ZIP" if archive_format == ARCHIVE_FORMAT_ZIP else (
            "RAR" if archive_format == ARCHIVE_FORMAT_RAR else "7Z")
        raise InvalidMaxZipError(
            f"Could not read {label} preview member: {path.name}") from exc
    raise InvalidMaxZipError(
        f"Unsupported archive format: {path.name}")


def _rar50_buffered_decode_limit(
        members: Iterable[ArchiveMember] | None,
) -> int:
    """Return a bounded whole-member limit for filtered RAR5 data.

    RAR5 filters such as the x86 transform cannot be safely applied in
    independent streaming chunks.  Use the largest member which already
    passed archive validation, but cap the in-memory path at 1 GiB so a
    hostile archive cannot force an unbounded Blender allocation.
    """

    largest_member = max(
        (
            int(member.file_size)
            for member in members or ()
            if not member.is_directory
        ),
        default=0,
    )
    return min(
        max(largest_member, RAR50_DEFAULT_BUFFERED_DECODE_SIZE),
        MAX_RAR50_BUFFERED_DECODE_SIZE,
    )


def _extract_with_embedded_backend(
        archive_path: Path,
        staging: Path,
        archive_format: str | None = None,
        members: Iterable[ArchiveMember] | None = None,
) -> str:
    archive_format = archive_format or detect_archive_format(archive_path)
    try:
        if archive_format == ARCHIVE_FORMAT_7Z:
            py7zr = _import_embedded_py7zr()
            with py7zr.SevenZipFile(str(archive_path), mode="r") as archive:
                if archive.needs_password():
                    raise UnsafeMaxZipError(
                        "Encrypted 7Z archives are not supported")
                archive.extractall(path=staging)
            return "py7zr-1.1.3"
        if archive_format == ARCHIVE_FORMAT_RAR:
            rars = _import_embedded_rars()
            buffered_limit = _rar50_buffered_decode_limit(members)
            try:
                archive = rars.RarFile(
                    str(archive_path),
                    rar50_buffered_decode_limit=buffered_limit,
                )
            except TypeError as exc:
                # Older platform wheels retain the upstream constructor.
                # Their normal 512 MiB protection remains active.
                if "rar50_buffered_decode_limit" not in str(exc):
                    raise
                archive = rars.RarFile(str(archive_path))
            if bool(archive.needs_password):
                raise UnsafeMaxZipError(
                    "Encrypted RAR archives are not supported")
            archive.extractall(path=str(staging), overwrite=False)
            return "rars-0.4.9"
    except MaxZipError:
        raise
    except Exception as exc:
        if exc.__class__.__name__ == "UnsafeArchivePath":
            raise UnsafeMaxZipError(str(exc)) from exc
        label = "7Z" if archive_format == ARCHIVE_FORMAT_7Z else "RAR"
        raise InvalidMaxZipError(
            f"Embedded {label} backend could not extract "
            f"{archive_path.name}: {exc}") from exc
    raise InvalidMaxZipError(
        f"Unsupported embedded archive format: {archive_path.name}")


def _requires_large_rar_disk_fallback(error: BaseException) -> bool:
    """Recognize only the in-process RAR5 whole-member memory guard."""

    message = str(error).casefold()
    return (
        "rar 5 filtered member requires buffered decoding" in message
        and "above the configured limit" in message
    )


def _extracted_tree_size(directory: Path) -> int:
    total = 0
    try:
        paths = directory.rglob("*")
    except OSError:
        return 0
    for path in paths:
        try:
            if path.is_file() and not path.is_symlink():
                total += int(path.stat().st_size)
        except (FileNotFoundError, OSError):
            continue
    return total


def _extract_with_bundled_disk_backend(
        archive_path: Path,
        staging: Path,
        *,
        total_size: int,
        progress: ProgressCallback | None = None,
) -> str:
    """Extract a large filtered RAR directly into Temporary Files.

    The executable and its companion library are shipped in the add-on and
    hash-verified immediately before launch.  No system 7-Zip installation,
    PATH lookup, shell command, or user environment override is used.
    """

    executable = _bundled_disk_extractor()
    environment = os.environ.copy()
    for variable in ("TMP", "TEMP", "TMPDIR"):
        environment[variable] = str(staging)
    command = [
        str(executable),
        "x",
        "-y",
        "-aoa",
        "-bd",
        "-bb0",
        "-bso0",
        "-bsp0",
        "-bse1",
        "-sccUTF-8",
        f"-w{staging}",
        f"-o{staging}",
        "--",
        str(archive_path),
    ]
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
    # Keep diagnostics on disk as well.  Waiting for a child whose stderr is a
    # PIPE can deadlock when a damaged archive emits more than the operating
    # system pipe buffer, which defeats the bounded-memory fallback itself.
    with tempfile.TemporaryFile(mode="w+b", dir=staging) as error_log:
        try:
            process = subprocess.Popen(
                command,
                cwd=str(executable.parent),
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=error_log,
                creationflags=creationflags,
            )
        except (OSError, ValueError) as exc:
            raise InvalidMaxZipError(
                "Could not start the bundled large-RAR disk backend") from exc

        try:
            while process.poll() is None:
                if progress is not None:
                    progress(
                        min(
                            max(0, int(total_size)),
                            _extracted_tree_size(staging),
                        ),
                        max(1, int(total_size)),
                        f"{archive_path.name} (disk-backed)",
                    )
                time.sleep(0.4)
            process.wait()
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.wait()
            raise
        error_log.flush()
        error_log.seek(0, os.SEEK_END)
        error_size = error_log.tell()
        error_log.seek(max(0, error_size - 2048))
        stderr = error_log.read(2048)
    if process.returncode != 0:
        detail = bytes(stderr or b"").decode("utf-8", errors="replace").strip()
        if len(detail) > 2048:
            detail = detail[-2048:]
        raise InvalidMaxZipError(
            "Bundled large-RAR disk extraction failed"
            + (f": {detail}" if detail else ""))
    if progress is not None:
        progress(
            max(1, int(total_size)),
            max(1, int(total_size)),
            f"{archive_path.name} (disk-backed)",
        )
    return f"7zip-{BUNDLED_DISK_EXTRACTOR_VERSION.split()[-1]}-disk"


def _remove_cache_directory(
        path: Path, cache_root: Path, *, allow_rename: bool = True) -> None:
    """Remove only a child directory of the cache root."""

    if path == cache_root or not _is_within_directory(path, cache_root):
        raise UnsafeMaxZipError(
            f"Refusing to remove a path outside the ZIP cache: {path}")
    shortened = False
    for attempt in range(CACHE_REMOVE_RETRIES):
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt + 1 >= CACHE_REMOVE_RETRIES:
                raise
            if allow_rename and not shortened:
                # A long staging name can push nested archive members past
                # legacy Windows path limits.  Renaming the root first also
                # makes any remaining child paths short enough for rmtree.
                shorter = cache_root / f".delete-{uuid.uuid4().hex[:12]}"
                try:
                    path.replace(shorter)
                    path = shorter
                    shortened = True
                except OSError:
                    pass
            # 7-Zip and Windows security/indexing services can briefly retain
            # handles after extraction.  WinError 145 ("directory not empty")
            # is normally transient once those handles are released.
            time.sleep(min(0.05 * (2 ** attempt), 0.8))


def _discard_cache_directory(path: Path, cache_root: Path) -> None:
    """Best-effort cleanup which never replaces the original import error."""

    try:
        _remove_cache_directory(path, cache_root)
    except OSError:
        pass


def remove_prepared_archive(
        cache_directory: str | os.PathLike[str],
        cache_root: str | os.PathLike[str]) -> None:
    """Remove one verified, direct archive-cache entry.

    This public cleanup gate deliberately refuses arbitrary children.  A
    published entry must have the normal hexadecimal cache key and marker
    created by :func:`prepare_archive` before it can be removed.
    """

    directory = Path(cache_directory).expanduser().resolve(strict=False)
    root = Path(cache_root).expanduser().resolve(strict=False)
    if directory.parent != root:
        raise UnsafeMaxZipError(
            f"Refusing to remove a non-direct archive cache: {directory}")
    if len(directory.name) != 24 or any(
            character not in "0123456789abcdef"
            for character in directory.name.casefold()):
        raise UnsafeMaxZipError(
            f"Refusing to remove an invalid archive cache key: {directory}")
    marker = directory / CACHE_MARKER
    if directory.exists() and not marker.is_file():
        raise UnsafeMaxZipError(
            f"Refusing to remove an unverified archive cache: {directory}")
    # Published caches are referenced by their stable 24-character key.  Do
    # not rename a locked directory to a hidden tombstone: callers can retry
    # the original path without leaking an untracked ``.delete-*`` folder.
    _remove_cache_directory(directory, root, allow_rename=False)


def _asset_members(
        members: Iterable[ArchiveMember],
) -> tuple[tuple[ArchiveMember, ...], tuple[ArchiveMember, ...]]:
    """Return MAX scene and material-library members in stable path order."""

    files = tuple(member for member in members if not member.is_directory)
    sort_key = lambda member: member.relative_path.as_posix().casefold()
    return (
        tuple(sorted(
            (member for member in files
             if member.relative_path.suffix.casefold() == ".max"),
            key=sort_key,
        )),
        tuple(sorted(
            (member for member in files
             if member.relative_path.suffix.casefold() == ".mat"),
            key=sort_key,
        )),
    )


def _cached_result(
        archive_path: Path,
        destination: Path,
        max_members: Iterable[ArchiveMember],
        cache_key: str,
        material_members: Iterable[ArchiveMember] = (),
) -> PreparedZipArchive | None:
    max_members = tuple(max_members)
    material_members = tuple(material_members)
    marker_path = destination / CACHE_MARKER
    if not marker_path.is_file():
        return None

    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    try:
        archive_stat = archive_path.stat()
        marker_archive = Path(str(marker.get("archive", ""))).expanduser()
        marker_identity = os.path.normcase(str(
            marker_archive.resolve(strict=False)))
        archive_identity = os.path.normcase(str(
            archive_path.resolve(strict=False)))
    except (OSError, RuntimeError, ValueError):
        return None

    expected_max_files = [
        member.relative_path.as_posix() for member in max_members
    ]
    expected_material_files = [
        member.relative_path.as_posix() for member in material_members
    ]
    if (
            marker.get("cache_key") != cache_key
            or marker_identity != archive_identity
            or marker.get("archive_size") != archive_stat.st_size
            or marker.get("archive_mtime_ns") != archive_stat.st_mtime_ns
            or marker.get("max_files") != expected_max_files
            # MAX-only caches from earlier releases did not have this key.
            # Treat an omitted value as an empty list so they stay reusable.
            or marker.get("material_files", []) != expected_material_files):
        return None

    prepared = tuple(
        PreparedMaxFile(
            relative_path=member.relative_path.as_posix(),
            filepath=destination.joinpath(*member.relative_path.parts),
        )
        for member in max_members
    )
    if not all(item.filepath.is_file() for item in prepared):
        return None

    prepared_materials = tuple(
        PreparedMaterialFile(
            relative_path=member.relative_path.as_posix(),
            filepath=destination.joinpath(*member.relative_path.parts),
        )
        for member in material_members
    )
    if not all(item.filepath.is_file() for item in prepared_materials):
        return None

    return PreparedZipArchive(
        archive_path=archive_path,
        cache_directory=destination,
        max_files=prepared,
        material_files=prepared_materials,
        reused_cache=True,
    )


def prepare_zip_archive(
        archive_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
        progress: ProgressCallback | None = None,
) -> PreparedZipArchive:
    """Validate and extract an archive into a persistent, reusable cache."""

    archive_path = Path(archive_path).expanduser().resolve()
    cache_root = Path(cache_root).expanduser().resolve()

    if not archive_path.is_file():
        raise InvalidMaxZipError(f"ZIP file does not exist: {archive_path}")

    try:
        archive = zipfile.ZipFile(archive_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise InvalidMaxZipError(
            f"File is not a readable ZIP archive: {archive_path.name}") from exc

    with archive:
        try:
            members = _validate_members(archive.infolist())
        except (OSError, zipfile.BadZipFile) as exc:
            raise InvalidMaxZipError(
                f"Could not read ZIP directory: {archive_path.name}") from exc

        max_members, material_members = _asset_members(members)
        if not max_members and not material_members:
            raise EmptyMaxZipError(
                f"ZIP contains no .max or .mat files: {archive_path.name}")

        cache_key = _cache_key(archive_path, members)
        cache_root.mkdir(parents=True, exist_ok=True)
        destination = cache_root / cache_key

        cached = _cached_result(
            archive_path, destination, max_members, cache_key, material_members)
        if cached is not None:
            return cached

        total_size = sum(
            member.file_size for member in members if not member.is_directory)
        free_space = shutil.disk_usage(cache_root).free
        if total_size > free_space:
            raise MaxZipError(
                f"Not enough disk space to extract {archive_path.name}")

        # Keep this name short: archive member paths can already approach
        # Windows' legacy 260-character boundary.
        staging = cache_root / f".tmp-{uuid.uuid4().hex[:12]}"
        staging.mkdir(parents=False, exist_ok=False)
        extracted_size = 0

        try:
            zip_infos = archive.infolist()
            for info, member in zip(zip_infos, members):
                target = staging.joinpath(*member.relative_path.parts)
                if not _is_within_directory(target, staging):
                    raise UnsafeMaxZipError(
                        f"ZIP path escapes its cache: {info.filename!r}")

                if member.is_directory:
                    target.mkdir(parents=True, exist_ok=True)
                    continue

                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, target.open("xb") as output:
                    while True:
                        chunk = source.read(COPY_BUFFER_SIZE)
                        if not chunk:
                            break
                        output.write(chunk)
                        extracted_size += len(chunk)
                        if progress is not None:
                            progress(
                                extracted_size,
                                total_size,
                                member.relative_path.as_posix(),
                            )

            marker = {
                "cache_key": cache_key,
                "archive": str(archive_path),
                "archive_size": archive_path.stat().st_size,
                "archive_mtime_ns": archive_path.stat().st_mtime_ns,
                "max_files": [
                    member.relative_path.as_posix() for member in max_members
                ],
                "material_files": [
                    member.relative_path.as_posix()
                    for member in material_members
                ],
            }
            (staging / CACHE_MARKER).write_text(
                json.dumps(marker, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            if destination.exists():
                _remove_cache_directory(destination, cache_root)
            staging.replace(destination)
        except Exception:
            _discard_cache_directory(staging, cache_root)
            raise

    prepared = tuple(
        PreparedMaxFile(
            relative_path=member.relative_path.as_posix(),
            filepath=destination.joinpath(*member.relative_path.parts),
        )
        for member in max_members
    )
    prepared_materials = tuple(
        PreparedMaterialFile(
            relative_path=member.relative_path.as_posix(),
            filepath=destination.joinpath(*member.relative_path.parts),
        )
        for member in material_members
    )
    return PreparedZipArchive(
        archive_path=archive_path,
        cache_directory=destination,
        max_files=prepared,
        material_files=prepared_materials,
        reused_cache=False,
    )


def prepare_7zip_archive(
        archive_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
        progress: ProgressCallback | None = None,
) -> PreparedZipArchive:
    """Validate and extract 7Z/RAR using backends bundled with MaxAsset."""

    archive_path = Path(archive_path).expanduser().resolve()
    cache_root = Path(cache_root).expanduser().resolve()
    if not archive_path.is_file():
        raise InvalidMaxZipError(
            f"Archive file does not exist: {archive_path}")

    archive_format = detect_archive_format(archive_path)
    if archive_format not in {ARCHIVE_FORMAT_7Z, ARCHIVE_FORMAT_RAR}:
        raise InvalidMaxZipError(
            f"File is not a readable 7Z or RAR archive: "
            f"{archive_path.name}")
    members, backend_name = _embedded_archive_members(
        archive_path, archive_format)
    max_members, material_members = _asset_members(members)
    if not max_members and not material_members:
        raise EmptyMaxZipError(
            f"Archive contains no .max or .mat files: {archive_path.name}")

    cache_key = _cache_key(archive_path, members)
    cache_root.mkdir(parents=True, exist_ok=True)
    destination = cache_root / cache_key
    cached = _cached_result(
        archive_path, destination, max_members, cache_key, material_members)
    if cached is not None:
        return cached

    total_size = sum(
        member.file_size for member in members if not member.is_directory)
    if total_size > shutil.disk_usage(cache_root).free:
        raise MaxZipError(
            f"Not enough disk space to extract {archive_path.name}")

    # Keep this name short: archive member paths can already approach
    # Windows' legacy 260-character boundary.
    staging = cache_root / f".tmp-{uuid.uuid4().hex[:12]}"
    staging.mkdir(parents=False, exist_ok=False)
    try:
        if progress is not None:
            progress(0, total_size, archive_path.name)
        try:
            extracted_backend = _extract_with_embedded_backend(
                archive_path, staging, archive_format, members)
        except InvalidMaxZipError as exc:
            if (
                    archive_format != ARCHIVE_FORMAT_RAR
                    or not _requires_large_rar_disk_fallback(exc)):
                raise
            # The in-process decoder may have written members preceding the
            # oversized filtered entry.  Restart from an empty private staging
            # directory before invoking the bounded-memory disk backend.
            _remove_cache_directory(staging, cache_root)
            staging.mkdir(parents=False, exist_ok=False)
            extracted_backend = _extract_with_bundled_disk_backend(
                archive_path,
                staging,
                total_size=total_size,
                progress=progress,
            )
        _audit_extracted_tree(staging, members)
        if progress is not None:
            progress(total_size, total_size, archive_path.name)

        marker = {
            "cache_key": cache_key,
            "archive": str(archive_path),
            "archive_size": archive_path.stat().st_size,
            "archive_mtime_ns": archive_path.stat().st_mtime_ns,
            "max_files": [
                member.relative_path.as_posix() for member in max_members
            ],
            "material_files": [
                member.relative_path.as_posix()
                for member in material_members
            ],
            "backend": extracted_backend or backend_name,
        }
        (staging / CACHE_MARKER).write_text(
            json.dumps(marker, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        if destination.exists():
            _remove_cache_directory(destination, cache_root)
        staging.replace(destination)
    except Exception:
        _discard_cache_directory(staging, cache_root)
        raise

    prepared = tuple(
        PreparedMaxFile(
            relative_path=member.relative_path.as_posix(),
            filepath=destination.joinpath(*member.relative_path.parts),
        )
        for member in max_members
    )
    prepared_materials = tuple(
        PreparedMaterialFile(
            relative_path=member.relative_path.as_posix(),
            filepath=destination.joinpath(*member.relative_path.parts),
        )
        for member in material_members
    )
    return PreparedZipArchive(
        archive_path=archive_path,
        cache_directory=destination,
        max_files=prepared,
        material_files=prepared_materials,
        reused_cache=False,
    )


def prepare_archive(
        archive_path: str | os.PathLike[str],
        cache_root: str | os.PathLike[str],
        progress: ProgressCallback | None = None,
) -> PreparedZipArchive:
    """Prepare any archive format supported by the MAX importer."""

    archive_format = detect_archive_format(archive_path)
    if archive_format == ARCHIVE_FORMAT_ZIP:
        return prepare_zip_archive(archive_path, cache_root, progress)
    if archive_format in {ARCHIVE_FORMAT_7Z, ARCHIVE_FORMAT_RAR}:
        return prepare_7zip_archive(archive_path, cache_root, progress)
    raise InvalidMaxZipError(
        f"Unsupported archive format: {Path(archive_path).name}")
