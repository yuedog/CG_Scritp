# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Blender-independent indexing helpers for the custom MAX asset browser."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
from pathlib import Path, PurePosixPath
from typing import Iterable
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile


SUPPORTED_ASSET_EXTENSIONS = frozenset({
    ".max", ".mat", ".zip", ".maxzip", ".7z", ".rar",
})


def supported_asset_extensions(*, include_skp=False):
    """SKP is opt-in: the UI must verify that SKP Editor is enabled."""
    return (SUPPORTED_ASSET_EXTENSIONS | {".skp"}
            if include_skp else SUPPORTED_ASSET_EXTENSIONS)
PREVIEW_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
# Zero means unlimited.  The browser used to pass a user preference whose
# default was 5,000, silently hiding the remainder of large libraries.
DEFAULT_MAX_ASSETS = 0
PERSISTENT_INDEX_SCHEMA = "maxasset-index-v6-incremental-catalog-pages"


@dataclass(frozen=True)
class AssetRecord:
    filepath: Path
    root: Path
    relative_path: str
    display_name: str
    asset_type: str
    preview_path: Path | None
    file_size: int
    modified_ns: int
    preview_file_size: int = 0
    preview_modified_ns: int = 0
    material_index: int = -1
    material_guid: str = ""
    material_class: str = ""


@dataclass(frozen=True)
class AssetScanResult:
    assets: tuple[AssetRecord, ...]
    inaccessible_directories: int
    truncated: bool


@dataclass(frozen=True)
class AssetIndexSummary:
    """Small database snapshot safe to keep in Blender's UI process."""

    asset_count: int
    inaccessible_directories: int
    truncated: bool
    directory_count: int = 0
    category_count: int = 0


@dataclass(frozen=True)
class AssetCategoryRecord:
    root: Path
    category_path: str
    asset_count: int
    parent_path: str = ""
    depth: int = 0
    child_count: int = 0


class AssetIndexCancelled(RuntimeError):
    """Raised when a newer browser refresh supersedes an active scan."""


@dataclass(frozen=True)
class _DirectoryIndex:
    files: tuple[Path, ...]
    subdirectories: tuple[Path, ...]
    preview_names: dict[str, Path]


def _asset_limit(max_assets: int | None) -> int | None:
    """Normalize an optional compatibility limit; zero means unlimited."""

    if max_assets is None:
        return None
    value = int(max_assets)
    return value if value > 0 else None


def _normalized_roots(
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
) -> tuple[tuple[str, bool], ...]:
    """Return a stable, platform-aware representation of scan roots."""

    normalized = []
    for raw_root, recursive in roots:
        try:
            root = Path(raw_root).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            root = Path(raw_root).expanduser().absolute()
        normalized.append((os.path.normcase(str(root)), bool(recursive)))
    return tuple(normalized)


def persistent_index_cache_path(
        cache_root: str | os.PathLike[str],
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int = DEFAULT_MAX_ASSETS,
        *, include_skp: bool = False,
) -> Path:
    """Return the per-library SQLite index path for one scan configuration."""

    limit = _asset_limit(max_assets)
    signature = {
        "roots": _normalized_roots(roots),
        "max_assets": limit or 0,
    }
    if include_skp:
        signature["include_skp"] = True
    digest = hashlib.sha256(json.dumps(
        signature, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()[:32]
    return Path(cache_root) / f"{digest}.sqlite3"


def _open_database(
        filepath: str | os.PathLike[str], *, readonly: bool = False,
) -> sqlite3.Connection:
    if readonly:
        uri = Path(filepath).expanduser().resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(
            uri, uri=True, timeout=30.0, isolation_level=None)
    else:
        connection = sqlite3.connect(
            os.fspath(filepath), timeout=30.0, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    if readonly:
        # Virtual pages are read repeatedly while scrolling.  A modest
        # process-local page cache plus SQLite's memory mapping keeps those
        # reads smooth without ever materialising the full asset database.
        for pragma in (
                "PRAGMA query_only = ON",
                "PRAGMA temp_store = MEMORY",
                "PRAGMA cache_size = -16384",
                "PRAGMA mmap_size = 268435456"):
            try:
                connection.execute(pragma)
            except sqlite3.DatabaseError:
                # mmap_size is optional on some bundled SQLite builds.
                pass
    return connection


def _create_database_schema(connection: sqlite3.Connection) -> bool:
    """Create the bounded-memory index schema and return FTS availability."""

    connection.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY,
            filepath TEXT NOT NULL,
            filepath_key TEXT NOT NULL,
            root_path TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            category_path TEXT NOT NULL,
            display_name TEXT NOT NULL,
            sort_name TEXT NOT NULL,
            search_text TEXT NOT NULL,
            asset_type TEXT NOT NULL,
            preview_path TEXT NOT NULL DEFAULT '',
            file_size INTEGER NOT NULL DEFAULT 0,
            modified_ns INTEGER NOT NULL DEFAULT 0,
            preview_file_size INTEGER NOT NULL DEFAULT 0,
            preview_modified_ns INTEGER NOT NULL DEFAULT 0,
            material_index INTEGER NOT NULL DEFAULT -1,
            material_guid TEXT NOT NULL DEFAULT '',
            material_class TEXT NOT NULL DEFAULT '',
            UNIQUE(filepath_key, material_index)
        );
        CREATE INDEX IF NOT EXISTS assets_order_idx
            ON assets(sort_name, relative_path, filepath_key, material_index);
        CREATE INDEX IF NOT EXISTS assets_type_idx ON assets(asset_type);
        CREATE TABLE IF NOT EXISTS asset_order (
            position INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL UNIQUE
                REFERENCES assets(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS asset_locations (
            asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
            root_key TEXT NOT NULL,
            root_path TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            category_path TEXT NOT NULL,
            directory_key TEXT NOT NULL,
            PRIMARY KEY(asset_id, root_key)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS asset_locations_root_category_idx
            ON asset_locations(root_key, category_path, asset_id);
        CREATE INDEX IF NOT EXISTS asset_locations_root_directory_idx
            ON asset_locations(root_key, directory_key, asset_id);
        CREATE TABLE IF NOT EXISTS directories (
            root_key TEXT NOT NULL,
            root_path TEXT NOT NULL,
            directory_key TEXT NOT NULL,
            directory_path TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            parent_key TEXT NOT NULL,
            modified_ns INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(root_key, directory_key)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS directories_root_parent_idx
            ON directories(root_key, parent_key, directory_path);
        CREATE TABLE IF NOT EXISTS categories (
            root_key TEXT NOT NULL,
            root_path TEXT NOT NULL,
            category_path TEXT NOT NULL,
            parent_path TEXT NOT NULL,
            display_name TEXT NOT NULL,
            depth INTEGER NOT NULL,
            child_count INTEGER NOT NULL DEFAULT 0,
            asset_count INTEGER NOT NULL,
            PRIMARY KEY(root_key, category_path)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS categories_root_parent_idx
            ON categories(
                root_key, parent_path,
                display_name COLLATE NOCASE, display_name,
                category_path COLLATE NOCASE, category_path);
        CREATE INDEX IF NOT EXISTS categories_flat_order_idx
            ON categories(
                root_path COLLATE NOCASE, root_path,
                category_path COLLATE NOCASE, category_path);
    """)
    try:
        connection.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS asset_search "
            "USING fts5(search_text, tokenize='trigram')")
        return True
    except sqlite3.DatabaseError:
        # A word-token FTS fallback would break the browser's substring
        # semantics (for example ``chair`` searched as ``air``). LIKE remains
        # correct on Blender builds without the trigram tokenizer.
        return False


def _metadata_values(
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int,
        summary: AssetIndexSummary,
        *,
        fts_enabled: bool,
        include_skp: bool = False,
) -> dict[str, str]:
    return {
        "schema": PERSISTENT_INDEX_SCHEMA,
        "include_skp": "1" if include_skp else "0",
        "roots": json.dumps(
            _normalized_roots(roots), ensure_ascii=False,
            separators=(",", ":")),
        "max_assets": str(_asset_limit(max_assets) or 0),
        "asset_count": str(max(0, int(summary.asset_count))),
        "inaccessible_directories": str(max(
            0, int(summary.inaccessible_directories))),
        "truncated": "1" if summary.truncated else "0",
        "directory_count": str(max(0, int(summary.directory_count))),
        "category_count": str(max(0, int(summary.category_count))),
        "fts_enabled": "1" if fts_enabled else "0",
    }


def _write_metadata(
        connection: sqlite3.Connection,
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int,
        summary: AssetIndexSummary,
        *,
        fts_enabled: bool,
        include_skp: bool = False,
) -> None:
    connection.executemany(
        "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
        _metadata_values(
            roots, max_assets, summary,
            fts_enabled=fts_enabled, include_skp=include_skp).items(),
    )


def _row_to_record(row: sqlite3.Row) -> AssetRecord:
    preview = str(row["preview_path"] or "")
    return AssetRecord(
        filepath=Path(row["filepath"]),
        root=Path(row["root_path"]),
        relative_path=str(row["relative_path"] or ""),
        display_name=str(row["display_name"] or ""),
        asset_type=str(row["asset_type"] or ""),
        preview_path=Path(preview) if preview else None,
        file_size=max(0, int(row["file_size"] or 0)),
        modified_ns=max(0, int(row["modified_ns"] or 0)),
        preview_file_size=max(0, int(row["preview_file_size"] or 0)),
        preview_modified_ns=max(0, int(row["preview_modified_ns"] or 0)),
        material_index=int(row["material_index"]),
        material_guid=str(row["material_guid"] or ""),
        material_class=str(row["material_class"] or ""),
    )


def _insert_asset(
        connection: sqlite3.Connection,
        record: AssetRecord,
        *,
        root: Path | None = None,
        relative_path: str | None = None,
        directory: Path | None = None,
) -> tuple[int, bool]:
    filepath_key = os.path.normcase(os.path.abspath(os.fspath(record.filepath)))
    relative = (
        record.relative_path if relative_path is None else relative_path)
    owner_root = record.root if root is None else root
    search_text = (
        f"{record.display_name} {relative} {record.asset_type}".casefold())
    before = connection.total_changes
    connection.execute("""
        INSERT OR IGNORE INTO assets(
            filepath, filepath_key, root_path, relative_path, category_path,
            display_name, sort_name, search_text, asset_type, preview_path,
            file_size, modified_ns, preview_file_size, preview_modified_ns,
            material_index, material_guid, material_class
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        str(record.filepath), filepath_key, str(owner_root), relative,
        asset_category_path(relative), record.display_name,
        record.display_name.casefold(), search_text, record.asset_type,
        str(record.preview_path) if record.preview_path is not None else "",
        max(0, int(record.file_size)), max(0, int(record.modified_ns)),
        max(0, int(record.preview_file_size)),
        max(0, int(record.preview_modified_ns)),
        int(record.material_index), str(record.material_guid or ""),
        str(record.material_class or ""),
    ))
    inserted = connection.total_changes > before
    row = connection.execute(
        "SELECT id FROM assets WHERE filepath_key = ? AND material_index = ?",
        (filepath_key, int(record.material_index)),
    ).fetchone()
    if row is None:
        raise sqlite3.DatabaseError("Could not resolve inserted asset")
    asset_id = int(row[0])
    root_key = os.path.normcase(os.path.abspath(os.fspath(owner_root)))
    owner_directory = Path(directory) if directory is not None else record.filepath.parent
    directory_key = _directory_key(owner_directory)
    connection.execute("""
        INSERT OR REPLACE INTO asset_locations(
            asset_id, root_key, root_path, relative_path, category_path,
            directory_key
        ) VALUES (?, ?, ?, ?, ?, ?)
    """, (
        asset_id, root_key, str(owner_root), relative,
        asset_category_path(relative),
        directory_key,
    ))
    return asset_id, inserted


def _rebuild_search_and_categories(
        connection: sqlite3.Connection,
        *,
        fts_enabled: bool,
) -> None:
    connection.execute("DELETE FROM asset_order")
    try:
        connection.execute("""
            INSERT INTO asset_order(position, asset_id)
            SELECT ROW_NUMBER() OVER (
                       ORDER BY sort_name, relative_path,
                                filepath_key, material_index),
                   id
            FROM assets
        """)
    except sqlite3.DatabaseError:
        # ROW_NUMBER is available in supported Blender versions, but retain a
        # bounded fallback for vendor builds linked to an older SQLite.
        cursor = connection.execute("""
            SELECT id FROM assets
            ORDER BY sort_name, relative_path, filepath_key, material_index
        """)
        position = 1
        while True:
            rows = cursor.fetchmany(2048)
            if not rows:
                break
            connection.executemany(
                "INSERT INTO asset_order(position, asset_id) VALUES (?, ?)",
                ((position + index, int(row[0]))
                 for index, row in enumerate(rows)),
            )
            position += len(rows)
    if fts_enabled:
        connection.execute("DELETE FROM asset_search")
        connection.execute(
            "INSERT INTO asset_search(rowid, search_text) "
            "SELECT id, search_text FROM assets")
    connection.execute("DELETE FROM categories")
    root_rows = connection.execute("""
        SELECT root_key, root_path, category_path, COUNT(*) AS asset_count
        FROM asset_locations
        GROUP BY root_key, root_path, category_path
    """)
    upsert_sql = """
        INSERT INTO categories(
            root_key, root_path, category_path, parent_path, display_name,
            depth, child_count, asset_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(root_key, category_path) DO UPDATE SET
            asset_count = categories.asset_count + excluded.asset_count
    """
    pending = []
    while True:
        rows = root_rows.fetchmany(1024)
        if not rows:
            break
        for row in rows:
            root_key = str(row["root_key"])
            root_path = str(row["root_path"])
            category = str(row["category_path"] or "")
            count = max(0, int(row["asset_count"] or 0))
            pending.append((
                root_key, root_path, "", "", "", 0, 0, count))
            if category:
                parts = PurePosixPath(category).parts
                for index in range(1, len(parts) + 1):
                    ancestor = "/".join(parts[:index])
                    parent = "/".join(parts[:index - 1])
                    pending.append((
                        root_key, root_path, ancestor, parent,
                        parts[index - 1], index, 0, count))
            if len(pending) >= 4096:
                connection.executemany(upsert_sql, pending)
                pending.clear()
    if pending:
        connection.executemany(upsert_sql, pending)
    # Child counts are derived on disk after the bounded streaming pass.  This
    # keeps index memory independent of the number and depth of subfolders.
    connection.execute("""
        UPDATE categories AS parent
        SET child_count = (
            SELECT COUNT(*) FROM categories AS child
            WHERE child.root_key = parent.root_key
              AND child.parent_path = parent.category_path
              AND child.category_path <> '')
    """)


def save_persistent_index(
        filepath: str | os.PathLike[str],
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int,
        result: AssetScanResult,
) -> Path:
    """Atomically save records in the SQLite virtual-page format."""

    target = Path(filepath)
    target.parent.mkdir(parents=True, exist_ok=True)
    limit = _asset_limit(max_assets)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".sqlite3.tmp",
        dir=str(target.parent))
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        connection = _open_database(temporary)
        try:
            fts_enabled = _create_database_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            records = (
                result.assets[:limit] if limit is not None else result.assets)
            for record in records:
                _insert_asset(
                    connection, record, directory=record.filepath.parent)
            _rebuild_search_and_categories(
                connection, fts_enabled=fts_enabled)
            category_count = int(connection.execute(
                "SELECT COUNT(*) FROM categories WHERE category_path <> ''"
            ).fetchone()[0])
            summary = AssetIndexSummary(
                asset_count=len(records),
                inaccessible_directories=result.inaccessible_directories,
                truncated=result.truncated,
                directory_count=0,
                category_count=category_count,
            )
            _write_metadata(
                connection, roots, max_assets, summary,
                fts_enabled=fts_enabled)
            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            raise
        finally:
            connection.close()
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return target


def load_persistent_index(
        filepath: str | os.PathLike[str],
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int = DEFAULT_MAX_ASSETS,
) -> AssetScanResult | None:
    """Compatibility API that materializes a valid database on request."""

    summary = load_index_summary(filepath, roots, max_assets)
    if summary is None:
        return None
    try:
        records, total = query_asset_page(
            filepath, limit=max(1, summary.asset_count), offset=0)
    except (OSError, sqlite3.DatabaseError, TypeError, ValueError):
        return None
    if total != summary.asset_count:
        return None
    return AssetScanResult(
        assets=records,
        inaccessible_directories=summary.inaccessible_directories,
        truncated=summary.truncated,
    )


def load_index_summary(
        filepath: str | os.PathLike[str],
        roots: Iterable[tuple[str | os.PathLike[str], bool]] | None = None,
        max_assets: int = DEFAULT_MAX_ASSETS,
        *, include_skp: bool | None = None,
) -> AssetIndexSummary | None:
    """Return only metadata; no asset rows are loaded into Python memory."""

    try:
        connection = _open_database(filepath, readonly=True)
        try:
            values = {
                str(row["key"]): str(row["value"])
                for row in connection.execute(
                    "SELECT key, value FROM metadata")
            }
            tables = {
                str(row[0]) for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table'")
            }
        finally:
            connection.close()
        if values.get("schema") != PERSISTENT_INDEX_SCHEMA:
            return None
        if (include_skp is not None
                and (values.get("include_skp", "0") == "1") != include_skp):
            return None
        if not {
                "assets", "asset_order", "asset_locations", "directories",
                "categories"}.issubset(tables):
            return None
        if roots is not None:
            expected = json.dumps(
                _normalized_roots(roots), ensure_ascii=False,
                separators=(",", ":"))
            if values.get("roots") != expected:
                return None
            if int(values.get("max_assets", "0") or 0) != (
                    _asset_limit(max_assets) or 0):
                return None
        return AssetIndexSummary(
            asset_count=max(0, int(values.get("asset_count", "0") or 0)),
            inaccessible_directories=max(
                0, int(values.get("inaccessible_directories", "0") or 0)),
            truncated=values.get("truncated") == "1",
            directory_count=max(
                0, int(values.get("directory_count", "0") or 0)),
            category_count=max(
                0, int(values.get("category_count", "0") or 0)),
        )
    except (OSError, sqlite3.DatabaseError, TypeError, ValueError,
            OverflowError):
        return None


def asset_category_path(relative_path: str) -> str:
    """Return the normalized subfolder category for one indexed asset."""

    value = str(relative_path or "").replace("\\", "/").strip("/")
    if not value:
        return ""
    parent = PurePosixPath(value).parent.as_posix()
    return "" if parent in {"", "."} else parent.strip("/")


def asset_category_ancestors(relative_path: str) -> tuple[str, ...]:
    """Return every selectable parent category, shallowest first."""

    category = asset_category_path(relative_path)
    if not category:
        return ()
    parts = PurePosixPath(category).parts
    return tuple("/".join(parts[:index]) for index in range(1, len(parts) + 1))


def _preview_candidates(asset_path: Path) -> Iterable[Path]:
    stem = asset_path.stem
    for suffix in PREVIEW_EXTENSIONS:
        yield asset_path.with_suffix(suffix)
        yield asset_path.with_name(f"{stem}.preview{suffix}")
        yield asset_path.with_name(f"{stem}_preview{suffix}")
        yield asset_path.with_name(f"{stem}.thumb{suffix}")


def find_asset_preview(
        asset_path: Path,
        directory_cache: dict[str, _DirectoryIndex | None] | None = None,
) -> Path | None:
    """Return a sidecar preview image when one is available.

    Supplying ``directory_cache`` lets callers batch several late-sidecar
    checks with one directory read.  The no-cache form preserves the cheap
    immediate lookup used by individual operators and external callers.
    """

    if directory_cache is not None:
        return _indexed_asset_preview(
            asset_path,
            _directory_index(asset_path.parent, directory_cache),
        )

    for candidate in _preview_candidates(asset_path):
        if candidate.is_file():
            return candidate
    return None


def _directory_key(directory: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(directory)))


def _insert_directory(
        connection: sqlite3.Connection,
        root: Path,
        directory: Path,
        parent: Path | None,
        modified_ns: int,
) -> None:
    """Record one scanned directory for the next incremental refresh."""

    root_key = _directory_key(root)
    directory_key = _directory_key(directory)
    try:
        relative = directory.relative_to(root).as_posix()
    except ValueError:
        relative = ""
    if relative == ".":
        relative = ""
    connection.execute("""
        INSERT OR REPLACE INTO directories(
            root_key, root_path, directory_key, directory_path,
            relative_path, parent_key, modified_ns
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        root_key,
        str(root),
        directory_key,
        str(directory),
        relative,
        _directory_key(parent) if parent is not None else "",
        max(0, int(modified_ns)),
    ))


def _directory_modified_ns(directory: Path) -> int | None:
    try:
        metadata = directory.stat()
        if not stat.S_ISDIR(metadata.st_mode):
            return None
        return max(0, int(metadata.st_mtime_ns))
    except OSError:
        return None


def _scan_directory(directory: Path) -> _DirectoryIndex | None:
    """Read a directory once and retain its case-insensitive preview names."""

    files: list[Path] = []
    subdirectories: list[Path] = []
    preview_names: dict[str, Path] = {}
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                try:
                    if entry.is_dir(follow_symlinks=False):
                        subdirectories.append(path)
                        continue
                    if entry.is_file(follow_symlinks=False):
                        files.append(path)
                        if path.suffix.casefold() in PREVIEW_EXTENSIONS:
                            preview_names.setdefault(
                                entry.name.casefold(), path)
                        continue
                    # ``Path.is_file()`` followed file symlinks in the former
                    # implementation. Preserve that behaviour for both asset
                    # files and sidecar previews without stat'ing every
                    # candidate name for every asset.
                    if entry.is_file(follow_symlinks=True):
                        files.append(path)
                        if path.suffix.casefold() in PREVIEW_EXTENSIONS:
                            preview_names.setdefault(
                                entry.name.casefold(), path)
                except OSError:
                    continue
    except OSError:
        return None
    return _DirectoryIndex(
        files=tuple(files),
        subdirectories=tuple(subdirectories),
        preview_names=preview_names,
    )


def _directory_index(
        directory: Path,
        cache: dict[str, _DirectoryIndex | None],
) -> _DirectoryIndex | None:
    key = _directory_key(directory)
    if key not in cache:
        cache[key] = _scan_directory(directory)
    return cache[key]


def _indexed_asset_preview(
        asset_path: Path,
        directory: _DirectoryIndex | None,
) -> Path | None:
    if directory is None:
        return None
    for candidate in _preview_candidates(asset_path):
        preview = directory.preview_names.get(candidate.name.casefold())
        if preview is not None:
            return preview
    return None


_MATERIAL_PREVIEW_NEGATIVE_TOKENS = frozenset({
    "alpha", "ao", "bump", "disp", "displace", "gloss", "height",
    "mask", "metal", "normal", "opacity", "rough", "roughness",
    "spec", "specular",
})


def _material_preview_score(material_path: Path, candidate: Path) -> tuple:
    """Rank a nearby texture as a cheap, non-destructive MAT preview.

    A real shader-ball preview is generated only after Blender has parsed a
    material.  The asset index runs in a background Python thread and must not
    touch Blender RNA, so it uses the most likely colour texture as the
    immediate browser preview.  Exact sidecars still win before this helper.
    """

    material_tokens = {
        token.casefold() for token in re.findall(
            r"[A-Za-z0-9]+", material_path.stem)
        if len(token) >= 2
    }
    candidate_tokens = {
        token.casefold() for token in re.findall(
            r"[A-Za-z0-9]+", candidate.stem)
        if len(token) >= 2
    }
    shared = material_tokens.intersection(candidate_tokens)
    negative = len(candidate_tokens.intersection(
        _MATERIAL_PREVIEW_NEGATIVE_TOKENS))
    colour_hint = any(
        token in candidate_tokens
        for token in ("albedo", "basecolor", "color", "diff", "diffuse")
    )
    numeric_tokens = [
        int(token) for token in re.findall(r"\d+", candidate.stem)
    ]
    sequence = numeric_tokens[-1] if numeric_tokens else 1_000_000
    # Sort descending by the numeric/word relationship and colour-map hints,
    # then prefer unqualified names over normal/mask data maps.  The final
    # name key makes selection stable on every platform.
    return (
        len(shared), int(colour_hint), -negative, -sequence,
        -abs(len(candidate.stem) - len(material_path.stem)),
        candidate.name.casefold(),
    )


def _indexed_material_preview(
        material_path: Path,
        directory: _DirectoryIndex | None,
) -> Path | None:
    """Return the best nearby image for a MAT library without parsing it."""

    if directory is None:
        return None
    candidates = [
        path for path in directory.files
        if path.suffix.casefold() in PREVIEW_EXTENSIONS
    ]
    if not candidates:
        return None
    related = [
        candidate for candidate in candidates
        if _material_preview_score(material_path, candidate)[0] > 0
    ]
    if not related:
        return None
    return max(
        related,
        key=lambda candidate: _material_preview_score(
            material_path, candidate),
    )


def _indexed_named_material_preview(
        material_name: str,
        directory: _DirectoryIndex | None,
) -> Path | None:
    """Match a library entry to the preview image carrying the same name."""

    if directory is None:
        return None
    name = str(material_name or "").strip()
    if not name:
        return None
    for suffix in PREVIEW_EXTENSIONS:
        for candidate in (
                f"{name}{suffix}", f"{name}.preview{suffix}",
                f"{name}_preview{suffix}"):
            preview = directory.preview_names.get(candidate.casefold())
            if preview is not None:
                return preview
    def normalized_stem(value: str) -> str:
        value = re.sub(r"^【新】", "", str(value or "").strip())
        value = re.sub(r"#\s*\d+$", "", value).casefold()
        return "".join(character for character in value if character.isalnum())

    normalized_name = normalized_stem(name)
    if normalized_name:
        matches = [
            path for path in directory.preview_names.values()
            if normalized_stem(path.stem) == normalized_name
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def expand_material_library_records(
        result: AssetScanResult,
        manifests: dict[str, Iterable[dict]],
) -> AssetScanResult:
    """Expand each indexed MAT library into one record per top-level entry."""

    expanded: list[AssetRecord] = []
    directory_cache: dict[str, _DirectoryIndex | None] = {}
    for record in result.assets:
        if record.filepath.suffix.casefold() != ".mat":
            expanded.append(record)
            continue
        key = os.path.normcase(os.path.abspath(os.fspath(record.filepath)))
        entries = tuple(manifests.get(key, ()))
        if not entries:
            expanded.append(record)
            continue
        directory = _directory_index(record.filepath.parent, directory_cache)
        for fallback_index, value in enumerate(entries):
            try:
                material_index = int(value.get("index", fallback_index))
            except (AttributeError, TypeError, ValueError, OverflowError):
                material_index = fallback_index
            try:
                material_name = str(value.get("name", "") or "").strip()
            except AttributeError:
                material_name = ""
            if not material_name:
                material_name = "Material %03d" % (material_index + 1)
            preview = _indexed_named_material_preview(
                material_name, directory)
            # A one-entry MAT keeps the older whole-file sidecar fallback.
            if preview is None and len(entries) == 1:
                preview = record.preview_path
            preview_size = preview_mtime = 0
            if preview is not None:
                try:
                    metadata = preview.stat()
                    preview_size = int(metadata.st_size)
                    preview_mtime = int(metadata.st_mtime_ns)
                except OSError:
                    preview = None
            expanded.append(AssetRecord(
                filepath=record.filepath,
                root=record.root,
                relative_path=record.relative_path,
                display_name=material_name,
                asset_type="MAT",
                preview_path=preview,
                file_size=record.file_size,
                modified_ns=record.modified_ns,
                preview_file_size=preview_size,
                preview_modified_ns=preview_mtime,
                material_index=material_index,
                material_guid=str(value.get("guid", "") or ""),
                material_class=str(value.get("class_name", "") or ""),
            ))
    expanded.sort(key=lambda item: (
        item.display_name.casefold(),
        item.relative_path.casefold(),
        os.path.normcase(str(item.filepath)),
        int(item.material_index),
    ))
    return AssetScanResult(
        assets=tuple(expanded),
        inaccessible_directories=result.inaccessible_directories,
        truncated=result.truncated,
    )


def _iter_files(
        root: Path,
        recursive: bool,
        directory_cache: dict[str, _DirectoryIndex | None] | None = None,
):
    if directory_cache is None:
        directory_cache = {}
    if root.is_file():
        yield root
        return
    if not root.is_dir():
        return
    if not recursive:
        directory = _directory_index(root, directory_cache)
        if directory is None:
            return
        yield from directory.files
        return

    stack = [root]
    while stack:
        directory = stack.pop()
        index = _directory_index(directory, directory_cache)
        if index is None:
            yield None
            continue
        stack.extend(index.subdirectories)
        yield from index.files


def scan_asset_paths(
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int = DEFAULT_MAX_ASSETS,
        *, include_skp: bool = False,
) -> AssetScanResult:
    """Scan enabled roots and return a stable, deduplicated asset index."""

    limit = _asset_limit(max_assets)
    records: list[AssetRecord] = []
    seen: set[str] = set()
    directory_cache: dict[str, _DirectoryIndex | None] = {}
    inaccessible = 0
    truncated = False

    for raw_root, recursive in roots:
        root = Path(raw_root).expanduser().resolve()
        for filepath in _iter_files(
                root, bool(recursive), directory_cache):
            if filepath is None:
                inaccessible += 1
                continue
            if filepath.suffix.casefold() not in supported_asset_extensions(
                    include_skp=include_skp):
                continue
            try:
                resolved_filepath = filepath.resolve()
                metadata = filepath.stat()
            except OSError:
                continue
            key = os.path.normcase(str(resolved_filepath))
            if key in seen:
                continue
            seen.add(key)
            try:
                relative = filepath.relative_to(root).as_posix()
            except ValueError:
                relative = filepath.name
            directory = _directory_index(filepath.parent, directory_cache)
            preview_path = _indexed_asset_preview(filepath, directory)
            if preview_path is None and filepath.suffix.casefold() == ".mat":
                preview_path = _indexed_material_preview(filepath, directory)
            preview_file_size = 0
            preview_modified_ns = 0
            if preview_path is not None:
                try:
                    preview_metadata = preview_path.stat()
                    preview_file_size = preview_metadata.st_size
                    preview_modified_ns = preview_metadata.st_mtime_ns
                except OSError:
                    preview_path = None
            records.append(AssetRecord(
                filepath=resolved_filepath,
                root=root,
                relative_path=relative,
                display_name=filepath.stem,
                asset_type=filepath.suffix.casefold().lstrip(".").upper(),
                preview_path=preview_path,
                file_size=metadata.st_size,
                modified_ns=metadata.st_mtime_ns,
                preview_file_size=preview_file_size,
                preview_modified_ns=preview_modified_ns,
            ))
            if limit is not None and len(records) >= limit:
                truncated = True
                break
        if truncated:
            break

    records.sort(key=lambda item: (
        item.display_name.casefold(),
        item.relative_path.casefold(),
        os.path.normcase(str(item.filepath)),
    ))
    return AssetScanResult(
        assets=tuple(records),
        inaccessible_directories=inaccessible,
        truncated=truncated,
    )


def _iter_indexed_files(root: Path, recursive: bool):
    """Yield ``(file, directory index)`` without retaining the whole tree."""

    if root.is_file():
        yield root, _scan_directory(root.parent)
        return
    if not root.is_dir():
        return
    if not recursive:
        index = _scan_directory(root)
        if index is None:
            yield None
            return
        for filepath in index.files:
            yield filepath, index
        return

    stack = [root]
    while stack:
        directory = stack.pop()
        index = _scan_directory(directory)
        if index is None:
            yield None
            continue
        stack.extend(index.subdirectories)
        for filepath in index.files:
            yield filepath, index


def build_sqlite_index(
        filepath: str | os.PathLike[str],
        roots: Iterable[tuple[str | os.PathLike[str], bool]],
        max_assets: int = DEFAULT_MAX_ASSETS,
        *,
        cancelled=None,
        previous_index: str | os.PathLike[str] | None = None,
        include_skp: bool = False,
) -> AssetIndexSummary:
    """Scan into SQLite, reusing unchanged directories from an older index.

    The completed database replaces the previous index atomically, so the UI
    can continue reading its old snapshot while a refresh is in progress.  An
    incremental refresh still stats known files so in-place edits are noticed,
    but it avoids ``scandir`` for directories whose entry list did not change.
    """

    roots = tuple(roots)
    extensions = supported_asset_extensions(include_skp=include_skp)
    target = Path(filepath)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".sqlite3.tmp",
        dir=str(target.parent))
    os.close(descriptor)
    temporary = Path(temporary_name)
    limit = _asset_limit(max_assets)
    inaccessible = 0
    truncated = False
    limited_sources: set[str] | None = set() if limit is not None else None
    refreshed_sources: set[str] = set()
    previous_connection = None

    # A bounded legacy scan must select its first N sources from the current
    # traversal, not seed extra rows left over from a previous selection.
    if limit is None and previous_index is not None and load_index_summary(
            previous_index, roots, max_assets,
            include_skp=include_skp) is not None:
        try:
            previous_connection = _open_database(
                previous_index, readonly=True)
        except (OSError, sqlite3.DatabaseError, ValueError):
            previous_connection = None
    seeded_from_previous = previous_connection is not None

    try:
        connection = _open_database(temporary)
        try:
            if seeded_from_previous:
                previous_connection.backup(connection)
            connection.execute("PRAGMA journal_mode = OFF")
            connection.execute("PRAGMA synchronous = OFF")
            connection.execute("PRAGMA temp_store = MEMORY")
            fts_enabled = (
                _database_fts_enabled(connection)
                if seeded_from_previous else
                _create_database_schema(connection))
            connection.execute("BEGIN IMMEDIATE")
            index_dirty = not seeded_from_previous
            if seeded_from_previous:
                connection.execute("""
                    CREATE TEMP TABLE visited_directories (
                        root_key TEXT NOT NULL,
                        directory_key TEXT NOT NULL,
                        PRIMARY KEY(root_key, directory_key)
                    ) WITHOUT ROWID
                """)

            def check_cancelled() -> None:
                if cancelled is not None and cancelled():
                    raise AssetIndexCancelled(
                        "Asset scan superseded by a newer request")

            def source_allowed(filepath_key: str) -> bool:
                nonlocal truncated
                if limited_sources is None:
                    return True
                if filepath_key in limited_sources:
                    return True
                if len(limited_sources) >= int(limit):
                    truncated = True
                    return False
                limited_sources.add(filepath_key)
                return True

            def make_record(
                    source: Path,
                    root: Path,
                    relative: str,
                    directory: _DirectoryIndex | None,
            ) -> tuple[AssetRecord, str] | None:
                suffix = source.suffix.casefold()
                if suffix not in extensions:
                    return None
                try:
                    resolved = source.resolve()
                    metadata = source.stat()
                except OSError:
                    return None
                filepath_key = os.path.normcase(os.path.abspath(str(resolved)))
                if not source_allowed(filepath_key):
                    return None
                preview = _indexed_asset_preview(source, directory)
                if preview is None and suffix == ".mat":
                    preview = _indexed_material_preview(source, directory)
                preview_size = 0
                preview_mtime = 0
                if preview is not None:
                    try:
                        preview_metadata = preview.stat()
                        preview_size = int(preview_metadata.st_size)
                        preview_mtime = int(preview_metadata.st_mtime_ns)
                    except OSError:
                        preview = None
                return AssetRecord(
                    filepath=resolved,
                    root=root,
                    relative_path=relative,
                    display_name=source.stem,
                    asset_type=suffix.lstrip(".").upper(),
                    preview_path=preview,
                    file_size=int(metadata.st_size),
                    modified_ns=int(metadata.st_mtime_ns),
                    preview_file_size=preview_size,
                    preview_modified_ns=preview_mtime,
                ), filepath_key

            def current_locations(filepath_key: str):
                return connection.execute("""
                    SELECT DISTINCT l.root_path, l.relative_path,
                           COALESCE(d.directory_path, '') AS directory_path
                    FROM asset_locations AS l
                    JOIN assets AS a ON a.id = l.asset_id
                    LEFT JOIN directories AS d
                      ON d.root_key = l.root_key
                     AND d.directory_key = l.directory_key
                    WHERE a.filepath_key = ?
                """, (filepath_key,)).fetchall()

            def delete_orphan_assets() -> None:
                connection.execute("""
                    DELETE FROM assets
                    WHERE NOT EXISTS (
                        SELECT 1 FROM asset_locations AS l
                        WHERE l.asset_id = assets.id)
                """)

            def remove_source_location(
                    filepath_key: str,
                    root_key: str,
                    directory_key: str,
            ) -> None:
                nonlocal index_dirty
                deleted = connection.execute("""
                    DELETE FROM asset_locations
                    WHERE root_key = ? AND directory_key = ?
                      AND asset_id IN (
                          SELECT id FROM assets WHERE filepath_key = ?)
                """, (root_key, directory_key, filepath_key))
                index_dirty |= deleted.rowcount > 0

            def remove_root_locations(root_key: str) -> None:
                nonlocal index_dirty
                deleted = connection.execute(
                    "DELETE FROM asset_locations WHERE root_key = ?",
                    (root_key,))
                index_dirty |= deleted.rowcount > 0
                connection.execute(
                    "DELETE FROM directories WHERE root_key = ?",
                    (root_key,))

            def insert_fresh_source(
                    source: Path,
                    root: Path,
                    relative: str,
                    directory_index: _DirectoryIndex | None,
                    owner_directory: Path,
            ) -> None:
                nonlocal index_dirty
                built = make_record(source, root, relative, directory_index)
                if built is None:
                    return
                record, filepath_key = built
                index_dirty = True
                preserved = current_locations(filepath_key)
                connection.execute(
                    "DELETE FROM assets WHERE filepath_key = ?",
                    (filepath_key,))
                locations = {
                    (
                        str(row["root_path"]),
                        str(row["relative_path"] or ""),
                        str(row["directory_path"] or ""),
                    )
                    for row in preserved
                }
                locations.add((str(root), relative, str(owner_directory)))
                for location_root, location_relative, location_directory in locations:
                    _insert_asset(
                        connection,
                        record,
                        root=Path(location_root),
                        relative_path=location_relative,
                        directory=(Path(location_directory)
                                   if location_directory else owner_directory),
                    )
                refreshed_sources.add(filepath_key)

            def previous_groups(root_key: str, directory_key: str):
                if previous_connection is None:
                    return
                rows = previous_connection.execute("""
                    SELECT a.*, l.relative_path AS location_relative_path
                    FROM asset_locations AS l
                    JOIN assets AS a ON a.id = l.asset_id
                    WHERE l.root_key = ? AND l.directory_key = ?
                    ORDER BY a.filepath_key, a.material_index
                """, (root_key, directory_key))
                # Materialise only one source library, never every asset in a
                # large flat folder (an expanded MAT can contain many rows).
                for key, group in groupby(rows, key=lambda row: row["filepath_key"]):
                    yield str(key), tuple(group)

            def previous_previews_are_current(rows) -> bool:
                checked_previews = set()
                for row in rows:
                    preview_value = str(row["preview_path"] or "")
                    if not preview_value or preview_value in checked_previews:
                        continue
                    checked_previews.add(preview_value)
                    try:
                        preview_metadata = Path(preview_value).stat()
                    except OSError:
                        return False
                    if (
                            int(preview_metadata.st_size)
                            != int(row["preview_file_size"])
                            or int(preview_metadata.st_mtime_ns)
                            != int(row["preview_modified_ns"])):
                        return False
                return True

            def refresh_known_source(
                    filepath_key: str, rows, source: Path,
                    root: Path,
                    owner_directory: Path,
                    directory_index: _DirectoryIndex | None = None,
                    *, entries_changed: bool = False,
            ) -> _DirectoryIndex | None:
                """Keep parsed MAT entries; update only changed source/preview data."""
                if filepath_key in refreshed_sources:
                    return directory_index
                relative = str(rows[0]["location_relative_path"] or "")
                try:
                    metadata = source.stat()
                except OSError:
                    remove_source_location(
                        filepath_key, _directory_key(root),
                        _directory_key(owner_directory))
                    return directory_index
                source_current = (
                    int(metadata.st_size) == int(rows[0]["file_size"])
                    and int(metadata.st_mtime_ns) == int(rows[0]["modified_ns"]))
                if entries_changed:
                    try:
                        current_relative = (
                            source.name if source == root else
                            source.relative_to(root).as_posix())
                    except ValueError:
                        current_relative = source.name
                    # A case-only rename still changes the displayed name,
                    # relative path and Catalog on case-insensitive volumes.
                    source_current &= current_relative == relative
                    relative = current_relative
                    if source_current:
                        # A replaced symlink can keep the target's size/mtime.
                        source_current = _directory_key(source.resolve()) == filepath_key
                if source_current and not entries_changed and previous_previews_are_current(rows):
                    return directory_index
                if directory_index is None:
                    directory_index = _scan_directory(owner_directory)
                if not source_current:
                    if entries_changed:
                        remove_source_location(
                            filepath_key, _directory_key(root),
                            _directory_key(owner_directory))
                    insert_fresh_source(
                        source, root, relative, directory_index, owner_directory)
                    return directory_index
                fallback_preview = _indexed_asset_preview(source, directory_index)
                if fallback_preview is None and source.suffix.casefold() == '.mat':
                    fallback_preview = _indexed_material_preview(source, directory_index)
                preview_stats = {}
                for row in rows:
                    preview = fallback_preview
                    if int(row["material_index"]) >= 0:
                        preview = _indexed_named_material_preview(
                            str(row["display_name"]), directory_index)
                        if preview is None and len(rows) == 1:
                            preview = fallback_preview
                    value = str(preview) if preview is not None else ""
                    if value not in preview_stats:
                        try:
                            stat = preview.stat() if preview is not None else None
                            preview_stats[value] = (
                                (value, int(stat.st_size), int(stat.st_mtime_ns))
                                if stat is not None else ("", 0, 0))
                        except OSError:
                            preview_stats[value] = ("", 0, 0)
                    updated = preview_stats[value]
                    if updated != (str(row["preview_path"] or ""),
                                   int(row["preview_file_size"]),
                                   int(row["preview_modified_ns"])):
                        connection.execute("""
                            UPDATE assets SET preview_path = ?,
                                preview_file_size = ?, preview_modified_ns = ?
                            WHERE id = ?
                        """, updated + (int(row["id"]),))
                return directory_index

            for raw_root, recursive in roots:
                check_cancelled()
                try:
                    root = Path(raw_root).expanduser().resolve()
                except (OSError, RuntimeError, ValueError):
                    root = Path(raw_root).expanduser().absolute()
                if root.is_file():
                    directory_index = _scan_directory(root.parent)
                    existing = tuple(previous_groups(
                        _directory_key(root), _directory_key(root.parent)))
                    if existing:
                        for filepath_key, rows in existing:
                            refresh_known_source(
                                filepath_key, rows, root, root, root.parent,
                                directory_index, entries_changed=True)
                    else:
                        insert_fresh_source(
                            root, root, root.name, directory_index, root.parent)
                    if truncated:
                        break
                    continue
                if not root.is_dir():
                    inaccessible += 1
                    if seeded_from_previous:
                        remove_root_locations(_directory_key(root))
                    continue

                root_key = _directory_key(root)
                stack = [(root, None, None)]
                while stack and not truncated:
                    check_cancelled()
                    directory_path, parent, previous_row = stack.pop()
                    modified_ns = _directory_modified_ns(directory_path)
                    if modified_ns is None:
                        inaccessible += 1
                        continue
                    directory_key = _directory_key(directory_path)
                    if previous_connection is not None and previous_row is None:
                        previous_row = previous_connection.execute("""
                            SELECT modified_ns, 1 AS has_children FROM directories
                            WHERE root_key = ? AND directory_key = ?
                        """, (root_key, directory_key)).fetchone()
                    unchanged = bool(
                        previous_row is not None
                        and int(previous_row["modified_ns"]) == modified_ns)
                    if seeded_from_previous:
                        connection.execute(
                            "INSERT OR IGNORE INTO visited_directories("
                            "root_key, directory_key) VALUES (?, ?)",
                            (root_key, directory_key))
                    if not seeded_from_previous or not unchanged:
                        _insert_directory(
                            connection, root, directory_path, parent,
                            modified_ns)

                    if unchanged:
                        scanned_directory = None
                        for filepath_key, rows in previous_groups(
                                root_key, directory_key):
                            check_cancelled()
                            source = root / Path(rows[0]["location_relative_path"])
                            scanned_directory = refresh_known_source(
                                filepath_key, rows, source, root, directory_path,
                                scanned_directory)
                        if bool(recursive) and previous_row["has_children"]:
                            # Fetch child fingerprints and leaf flags together.
                            # A wide tree no longer needs two extra SQLite
                            # queries for every unchanged leaf directory.
                            child_rows = previous_connection.execute("""
                                SELECT child.directory_path, child.modified_ns,
                                    EXISTS (
                                        SELECT 1 FROM directories AS nested
                                        WHERE nested.root_key = child.root_key
                                          AND nested.parent_key = child.directory_key
                                    ) AS has_children
                                FROM directories AS child
                                WHERE child.root_key = ? AND child.parent_key = ?
                                ORDER BY child.directory_path
                            """, (root_key, directory_key)).fetchall()
                            stack.extend(
                                (Path(row["directory_path"]), directory_path, row)
                                for row in reversed(child_rows))
                    else:
                        directory_index = _scan_directory(directory_path)
                        if directory_index is None:
                            inaccessible += 1
                            # Do not bless an unreadable entry list as current;
                            # retry it after permissions/network access recover.
                            connection.execute(
                                "UPDATE directories SET modified_ns = -1 "
                                "WHERE root_key = ? AND directory_key = ?",
                                (root_key, directory_key))
                            continue
                        new_sources = {
                            os.path.normcase(source.name): source
                            for source in directory_index.files
                            if source.suffix.casefold() in extensions
                        }
                        for filepath_key, rows in previous_groups(root_key, directory_key):
                            check_cancelled()
                            source = root / Path(rows[0]["location_relative_path"])
                            present = new_sources.pop(os.path.normcase(source.name), None)
                            if present is None:
                                remove_source_location(filepath_key, root_key, directory_key)
                            else:
                                refresh_known_source(
                                    filepath_key, rows, present, root, directory_path,
                                    directory_index, entries_changed=True)
                        for source in new_sources.values():
                            check_cancelled()
                            if source.suffix.casefold() not in (
                                    extensions):
                                continue
                            try:
                                relative = source.relative_to(root).as_posix()
                            except ValueError:
                                relative = source.name
                            insert_fresh_source(
                                source, root, relative, directory_index,
                                directory_path)
                            if truncated:
                                break
                        if bool(recursive) and not truncated:
                            stack.extend(
                                (child, directory_path, None)
                                for child in reversed(
                                    directory_index.subdirectories))
                if truncated:
                    break
            if seeded_from_previous:
                deleted = connection.execute("""
                    DELETE FROM asset_locations
                    WHERE EXISTS (
                        SELECT 1 FROM directories AS d
                        WHERE d.root_key = asset_locations.root_key
                          AND d.directory_key = asset_locations.directory_key
                          AND NOT EXISTS (
                              SELECT 1 FROM visited_directories AS v
                              WHERE v.root_key = d.root_key
                                AND v.directory_key = d.directory_key))
                """)
                index_dirty |= deleted.rowcount > 0
                connection.execute("""
                    DELETE FROM directories
                    WHERE NOT EXISTS (
                        SELECT 1 FROM visited_directories AS v
                        WHERE v.root_key = directories.root_key
                          AND v.directory_key = directories.directory_key)
                """)
                # One cleanup per refresh, not one full asset-table sweep per
                # changed subfolder (which made refresh quadratic).
                if index_dirty:
                    delete_orphan_assets()
            if index_dirty:
                _rebuild_search_and_categories(
                    connection, fts_enabled=fts_enabled)
            asset_count = int(connection.execute(
                "SELECT COUNT(*) FROM assets").fetchone()[0])
            directory_count = int(connection.execute(
                "SELECT COUNT(*) FROM directories").fetchone()[0])
            category_count = int(connection.execute(
                "SELECT COUNT(*) FROM categories WHERE category_path <> ''"
            ).fetchone()[0])
            summary = AssetIndexSummary(
                asset_count=asset_count,
                inaccessible_directories=inaccessible,
                truncated=truncated,
                directory_count=directory_count,
                category_count=category_count,
            )
            _write_metadata(
                connection, roots, max_assets, summary,
                fts_enabled=fts_enabled, include_skp=include_skp)
            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            raise
        finally:
            connection.close()
        if previous_connection is not None:
            previous_connection.close()
            previous_connection = None
        os.replace(temporary, target)
        return summary
    finally:
        if previous_connection is not None:
            previous_connection.close()
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _database_fts_enabled(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT value FROM metadata WHERE key = 'fts_enabled'").fetchone()
    return bool(row is not None and str(row[0]) == "1")


def _asset_query_parts(
        connection: sqlite3.Connection,
        *,
        search: str = "",
        root_path: str = "",
        category_path: str = "",
) -> tuple[str, list[object], str, list[object]]:
    """Build shared WHERE and location projection fragments."""

    root_key = (
        os.path.normcase(os.path.abspath(root_path)) if root_path else "")
    category = str(category_path or "").replace("\\", "/").strip("/")
    where = []
    parameters: list[object] = []
    location_parameters: list[object] = []
    if root_key:
        location_projection = """
            COALESCE((SELECT l.root_path FROM asset_locations AS l
                WHERE l.asset_id = a.id AND l.root_key = ? LIMIT 1),
                a.root_path) AS selected_root_path,
            COALESCE((SELECT l.relative_path FROM asset_locations AS l
                WHERE l.asset_id = a.id AND l.root_key = ? LIMIT 1),
                a.relative_path) AS selected_relative_path
        """
        location_parameters.extend((root_key, root_key))
        location_filter = ["l.asset_id = a.id", "l.root_key = ?"]
        parameters.append(root_key)
        if category:
            location_filter.append(
                "(l.category_path = ? OR l.category_path LIKE ? ESCAPE '\\')")
            parameters.extend((
                category,
                category.replace("%", "\\%").replace("_", "\\_") + "/%",
            ))
        where.append(
            "EXISTS (SELECT 1 FROM asset_locations AS l WHERE "
            + " AND ".join(location_filter) + ")")
    else:
        location_projection = """
            a.root_path AS selected_root_path,
            a.relative_path AS selected_relative_path
        """
        if category:
            where.append("""
                EXISTS (SELECT 1 FROM asset_locations AS l
                    WHERE l.asset_id = a.id
                    AND (l.category_path = ?
                         OR l.category_path LIKE ? ESCAPE '\\'))
            """)
            parameters.extend((
                category,
                category.replace("%", "\\%").replace("_", "\\_") + "/%",
            ))

    query = str(search or "").strip().casefold()
    if query:
        # Trigram FTS accelerates substring search on normal queries. Very
        # short strings fall back to LIKE because they have no trigram.
        if len(query) >= 3 and _database_fts_enabled(connection):
            phrase = '"' + query.replace('"', '""') + '"'
            where.append(
                "a.id IN (SELECT rowid FROM asset_search "
                "WHERE asset_search MATCH ?)")
            parameters.append(phrase)
        else:
            escaped = query.replace("\\", "\\\\").replace(
                "%", "\\%").replace("_", "\\_")
            where.append("a.search_text LIKE ? ESCAPE '\\'")
            parameters.append(f"%{escaped}%")
    return (
        " AND ".join(where) if where else "1",
        parameters,
        location_projection,
        location_parameters,
    )


def query_asset_page(
        filepath: str | os.PathLike[str],
        *,
        search: str = "",
        root_path: str = "",
        category_path: str = "",
        limit: int = 48,
        offset: int = 0,
        count_total: bool = True,
) -> tuple[tuple[AssetRecord, ...], int]:
    """Read one filtered page and, when requested, its total count.

    Passing ``count_total=False`` returns ``-1`` as the total. Continuous
    scrolling can therefore reuse its known count instead of repeating a
    potentially expensive filtered COUNT for every viewport-sized page.
    """

    page_limit = max(1, min(4096, int(limit)))
    page_offset = max(0, int(offset))
    connection = _open_database(filepath, readonly=True)
    try:
        where, parameters, projection, projection_parameters = (
            _asset_query_parts(
                connection, search=search, root_path=root_path,
                category_path=category_path))
        unfiltered = bool(
            not str(search or "").strip()
            and not str(root_path or "").strip()
            and not str(category_path or "").strip())
        if unfiltered:
            if count_total:
                row = connection.execute(
                    "SELECT value FROM metadata "
                    "WHERE key = 'asset_count'").fetchone()
                total = int(row[0]) if row is not None else int(
                    connection.execute(
                        "SELECT COUNT(*) FROM assets").fetchone()[0])
            else:
                total = -1
            rows = connection.execute(f"""
                SELECT
                    a.filepath,
                    {projection},
                    a.display_name, a.asset_type, a.preview_path,
                    a.file_size, a.modified_ns,
                    a.preview_file_size, a.preview_modified_ns,
                    a.material_index, a.material_guid, a.material_class
                FROM asset_order AS ordered
                JOIN assets AS a ON a.id = ordered.asset_id
                WHERE ordered.position > ?
                ORDER BY ordered.position
                LIMIT ?
            """, projection_parameters + [
                page_offset, page_limit]).fetchall()
        else:
            total = (
                int(connection.execute(
                    f"SELECT COUNT(*) FROM assets AS a WHERE {where}",
                    parameters,
                ).fetchone()[0])
                if count_total else -1)
            rows = connection.execute(f"""
                SELECT
                    a.filepath,
                    {projection},
                    a.display_name, a.asset_type, a.preview_path,
                    a.file_size, a.modified_ns,
                    a.preview_file_size, a.preview_modified_ns,
                    a.material_index, a.material_guid, a.material_class
                FROM assets AS a
                WHERE {where}
                ORDER BY a.sort_name, a.relative_path,
                         a.filepath_key, a.material_index
                LIMIT ? OFFSET ?
            """, projection_parameters + parameters + [
                page_limit, page_offset]).fetchall()
        records = tuple(AssetRecord(
            filepath=Path(row["filepath"]),
            root=Path(row["selected_root_path"]),
            relative_path=str(row["selected_relative_path"] or ""),
            display_name=str(row["display_name"] or ""),
            asset_type=str(row["asset_type"] or ""),
            preview_path=(
                Path(row["preview_path"])
                if str(row["preview_path"] or "") else None),
            file_size=max(0, int(row["file_size"] or 0)),
            modified_ns=max(0, int(row["modified_ns"] or 0)),
            preview_file_size=max(
                0, int(row["preview_file_size"] or 0)),
            preview_modified_ns=max(
                0, int(row["preview_modified_ns"] or 0)),
            material_index=int(row["material_index"]),
            material_guid=str(row["material_guid"] or ""),
            material_class=str(row["material_class"] or ""),
        ) for row in rows)
        return records, total
    finally:
        connection.close()


def iter_asset_pages(
        filepath: str | os.PathLike[str],
        *,
        page_size: int = 512,
) -> Iterable[tuple[AssetRecord, ...]]:
    """Stream the whole index in bounded pages for explicit batch actions."""

    offset = 0
    while True:
        records, _total = query_asset_page(
            filepath, limit=page_size, offset=offset)
        if not records:
            return
        yield records
        offset += len(records)


def query_asset_categories(
        filepath: str | os.PathLike[str],
        *,
        root_path: str = "",
) -> tuple[AssetCategoryRecord, ...]:
    """Return pre-aggregated recursive category counts."""

    connection = _open_database(filepath, readonly=True)
    try:
        if root_path:
            key = os.path.normcase(os.path.abspath(root_path))
            rows = connection.execute("""
                SELECT root_path, category_path, parent_path, depth,
                       child_count, asset_count
                FROM categories WHERE root_key = ?
                ORDER BY category_path COLLATE NOCASE, category_path
            """, (key,)).fetchall()
        else:
            rows = connection.execute("""
                SELECT root_path, category_path, parent_path, depth,
                       child_count, asset_count
                FROM categories
                ORDER BY root_path COLLATE NOCASE, root_path,
                         category_path COLLATE NOCASE, category_path
            """).fetchall()
        return tuple(AssetCategoryRecord(
            root=Path(row["root_path"]),
            category_path=str(row["category_path"] or ""),
            asset_count=max(0, int(row["asset_count"] or 0)),
            parent_path=str(row["parent_path"] or ""),
            depth=max(0, int(row["depth"] or 0)),
            child_count=max(0, int(row["child_count"] or 0)),
        ) for row in rows)
    finally:
        connection.close()


def _category_rows_to_records(rows) -> tuple[AssetCategoryRecord, ...]:
    return tuple(AssetCategoryRecord(
        root=Path(row["root_path"]),
        category_path=str(row["category_path"] or ""),
        asset_count=max(0, int(row["asset_count"] or 0)),
        parent_path=str(row["parent_path"] or ""),
        depth=max(0, int(row["depth"] or 0)),
        child_count=max(0, int(row["child_count"] or 0)),
    ) for row in rows)


def query_asset_category_roots(
        filepath: str | os.PathLike[str],
        *,
        root_path: str = "",
) -> tuple[AssetCategoryRecord, ...]:
    """Return only library-root counters, never the complete Catalog tree."""

    connection = _open_database(filepath, readonly=True)
    try:
        parameters = ()
        where = "category_path = ''"
        if root_path:
            where += " AND root_key = ?"
            parameters = (os.path.normcase(os.path.abspath(root_path)),)
        rows = connection.execute(f"""
            SELECT root_path, category_path, parent_path, depth,
                   child_count, asset_count
            FROM categories
            WHERE {where}
            ORDER BY root_path COLLATE NOCASE, root_path
        """, parameters).fetchall()
        return _category_rows_to_records(rows)
    finally:
        connection.close()


def query_asset_category_children(
        filepath: str | os.PathLike[str],
        *,
        root_path: str,
        parent_path: str = "",
        limit: int = 64,
        offset: int = 0,
        count_total: bool = True,
) -> tuple[tuple[AssetCategoryRecord, ...], int]:
    """Return one bounded page of immediate children in a Catalog branch."""

    root_key = os.path.normcase(os.path.abspath(root_path))
    parent = str(parent_path or "").replace("\\", "/").strip("/")
    bounded_limit = max(1, min(2048, int(limit)))
    bounded_offset = max(0, int(offset))
    connection = _open_database(filepath, readonly=True)
    try:
        parameters = (root_key, parent)
        total = -1
        if count_total:
            total = int(connection.execute("""
                SELECT COUNT(*) FROM categories
                WHERE root_key = ? AND parent_path = ?
                      AND category_path <> ''
            """, parameters).fetchone()[0])
        rows = connection.execute("""
            SELECT root_path, category_path, parent_path, depth,
                   child_count, asset_count
            FROM categories
            WHERE root_key = ? AND parent_path = ?
                  AND category_path <> ''
            ORDER BY display_name COLLATE NOCASE, display_name,
                     category_path COLLATE NOCASE, category_path
            LIMIT ? OFFSET ?
        """, parameters + (bounded_limit, bounded_offset)).fetchall()
        return _category_rows_to_records(rows), total
    finally:
        connection.close()


def query_asset_category_page(
        filepath: str | os.PathLike[str],
        *,
        root_path: str = "",
        limit: int = 32,
        offset: int = 0,
        count_total: bool = True,
) -> tuple[tuple[AssetCategoryRecord, ...], int]:
    """Return a flat bounded Catalog page for the category picker menu."""

    bounded_limit = max(1, min(2048, int(limit)))
    bounded_offset = max(0, int(offset))
    where = "category_path <> ''"
    parameters: tuple[object, ...] = ()
    if root_path:
        where += " AND root_key = ?"
        parameters = (os.path.normcase(os.path.abspath(root_path)),)
    connection = _open_database(filepath, readonly=True)
    try:
        total = -1
        if count_total:
            total = int(connection.execute(
                f"SELECT COUNT(*) FROM categories WHERE {where}",
                parameters).fetchone()[0])
        rows = connection.execute(f"""
            SELECT root_path, category_path, parent_path, depth,
                   child_count, asset_count
            FROM categories
            WHERE {where}
            ORDER BY root_path COLLATE NOCASE, root_path,
                     category_path COLLATE NOCASE, category_path
            LIMIT ? OFFSET ?
        """, parameters + (bounded_limit, bounded_offset)).fetchall()
        return _category_rows_to_records(rows), total
    finally:
        connection.close()


def query_material_library_page(
        filepath: str | os.PathLike[str],
        *,
        limit: int = 128,
        offset: int = 0,
        after_filepath: str = "",
) -> tuple[AssetRecord, ...]:
    """Return one page of unexpanded MAT-library rows."""

    connection = _open_database(filepath, readonly=True)
    try:
        after_key = (
            os.path.normcase(os.path.abspath(after_filepath))
            if after_filepath else "")
        rows = connection.execute("""
            SELECT filepath, root_path, relative_path, display_name,
                   asset_type, preview_path, file_size, modified_ns,
                   preview_file_size, preview_modified_ns, material_index,
                   material_guid, material_class
            FROM assets
            WHERE asset_type = 'MAT' AND material_index = -1
                  AND filepath_key > ?
            ORDER BY filepath_key
            LIMIT ? OFFSET ?
        """, (
            after_key, max(1, min(2048, int(limit))),
            max(0, int(offset)))).fetchall()
        return tuple(_row_to_record(row) for row in rows)
    finally:
        connection.close()


def expand_material_libraries_in_database(
        filepath: str | os.PathLike[str],
        manifests: dict[str, Iterable[dict]],
        *,
        rebuild: bool = True,
) -> int:
    """Replace raw MAT rows with entry rows, preserving every root mapping."""

    if not manifests:
        return 0
    connection = _open_database(filepath)
    expanded_count = 0
    directory_cache: dict[str, _DirectoryIndex | None] = {}
    try:
        fts_enabled = _database_fts_enabled(connection)
        connection.execute("BEGIN IMMEDIATE")
        for raw_key, raw_entries in manifests.items():
            key = os.path.normcase(os.path.abspath(os.fspath(raw_key)))
            source_row = connection.execute("""
                SELECT * FROM assets
                WHERE filepath_key = ? AND material_index = -1
            """, (key,)).fetchone()
            entries = tuple(raw_entries or ())
            if source_row is None or not entries:
                continue
            source = _row_to_record(source_row)
            locations = connection.execute("""
                SELECT root_path, relative_path FROM asset_locations
                WHERE asset_id = ? ORDER BY root_key
            """, (int(source_row["id"]),)).fetchall()
            connection.execute(
                "DELETE FROM assets WHERE id = ?", (int(source_row["id"]),))
            directory = _directory_index(source.filepath.parent, directory_cache)
            for fallback_index, value in enumerate(entries):
                try:
                    material_index = int(value.get("index", fallback_index))
                except (AttributeError, TypeError, ValueError, OverflowError):
                    material_index = fallback_index
                try:
                    name = str(value.get("name", "") or "").strip()
                except AttributeError:
                    name = ""
                if not name:
                    name = "Material %03d" % (material_index + 1)
                preview = _indexed_named_material_preview(name, directory)
                if preview is None and len(entries) == 1:
                    preview = source.preview_path
                preview_size = 0
                preview_mtime = 0
                if preview is not None:
                    try:
                        stat = preview.stat()
                        preview_size = int(stat.st_size)
                        preview_mtime = int(stat.st_mtime_ns)
                    except OSError:
                        preview = None
                record = AssetRecord(
                    filepath=source.filepath,
                    root=source.root,
                    relative_path=source.relative_path,
                    display_name=name,
                    asset_type="MAT",
                    preview_path=preview,
                    file_size=source.file_size,
                    modified_ns=source.modified_ns,
                    preview_file_size=preview_size,
                    preview_modified_ns=preview_mtime,
                    material_index=material_index,
                    material_guid=str(value.get("guid", "") or ""),
                    material_class=str(value.get("class_name", "") or ""),
                )
                location_values = (
                    tuple((str(location["root_path"]),
                           str(location["relative_path"] or ""))
                          for location in locations)
                    or ((str(source.root), source.relative_path),)
                )
                for location_root, location_relative in location_values:
                    _insert_asset(
                        connection, record,
                        root=Path(location_root),
                        relative_path=location_relative)
                expanded_count += 1
        if rebuild:
            _rebuild_search_and_categories(
                connection, fts_enabled=fts_enabled)
            count = int(connection.execute(
                "SELECT COUNT(*) FROM assets").fetchone()[0])
            category_count = int(connection.execute(
                "SELECT COUNT(*) FROM categories WHERE category_path <> ''"
            ).fetchone()[0])
            connection.executemany(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
                (("asset_count", str(count)),
                 ("category_count", str(category_count))),
            )
        connection.execute("COMMIT")
    except Exception:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.DatabaseError:
            pass
        raise
    finally:
        connection.close()
    return expanded_count


def finalize_sqlite_index(filepath: str | os.PathLike[str]) -> AssetIndexSummary:
    """Rebuild derived search/category tables once after batch mutations."""

    connection = _open_database(filepath)
    try:
        connection.execute("BEGIN IMMEDIATE")
        fts_enabled = _database_fts_enabled(connection)
        _rebuild_search_and_categories(
            connection, fts_enabled=fts_enabled)
        count = int(connection.execute(
            "SELECT COUNT(*) FROM assets").fetchone()[0])
        directory_count = int(connection.execute(
            "SELECT COUNT(*) FROM directories").fetchone()[0])
        category_count = int(connection.execute(
            "SELECT COUNT(*) FROM categories WHERE category_path <> ''"
        ).fetchone()[0])
        connection.executemany(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
            (("asset_count", str(count)),
             ("directory_count", str(directory_count)),
             ("category_count", str(category_count))),
        )
        connection.execute("COMMIT")
    except Exception:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.DatabaseError:
            pass
        raise
    finally:
        connection.close()
    summary = load_index_summary(filepath)
    if summary is None:
        raise sqlite3.DatabaseError("Invalid finalized asset index")
    return summary
