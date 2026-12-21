# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Generate fallback textures for unsupported 3ds Max procedural maps.

Each unsupported map is converted to a deterministic 2K PNG during import.
The result is cached in the Add-on temporary location and embedded in the
imported Blender file, so this path has no 3ds Max or bundled-image dependency.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping
import hashlib
import math
import os
import re
import struct
import zlib


PROGRAMMATIC_RESOLUTION = (2048, 2048)
PROGRAMMATIC_GENERATOR_VERSION = 1
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_PROGRAMMATIC_ALIASES = {
    "dent": "dent",
    "denttexture": "dent",
    "marble": "marble",
    "marbletexture": "marble",
    "perlinmarble": "perlinmarble",
    "smoke": "smoke",
    "smoketexture": "smoke",
    "speckle": "speckle",
    "speckletexture": "speckle",
    "splat": "splat",
    "splattexture": "splat",
    "stucco": "stucco",
    "stuccotexture": "stucco",
    # Accept the common misspelling used in some translated asset lists.
    "atucco": "stucco",
}


def class_token(value: object) -> str:
    """Return a punctuation-insensitive 3ds Max texture class token."""

    name = str(value or "").strip().casefold()
    if name in {"烟雾", "煙霧"}:
        return "smoke"
    return re.sub(r"[^a-z0-9]+", "", name)


def map_key(class_name: object, name: object) -> tuple[str, str]:
    """Return the lookup key shared by the MAX parser and this library."""

    return (
        str(class_name or "").strip().casefold(),
        str(name or "").strip().casefold(),
    )


def png_dimensions(path: str | Path) -> tuple[int, int] | None:
    """Read PNG dimensions without loading an 8K image into memory."""

    try:
        with Path(path).open("rb") as stream:
            header = stream.read(24)
    except OSError:
        return None
    if (
            len(header) != 24
            or header[:8] != PNG_SIGNATURE
            or header[12:16] != b"IHDR"):
        return None
    return struct.unpack(">II", header[16:24])


@dataclass(frozen=True)
class GeneratedProceduralResult:
    images: Mapping[tuple[str, str], Path]
    warnings: tuple[str, ...]
    directory: Path
    available_types: int


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _write_grayscale_png(path: Path, pixels) -> None:
    """Write one uint8 NumPy array as a standards-compliant grayscale PNG."""

    height, width = (int(value) for value in pixels.shape)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    compressor = zlib.compressobj(level=6)
    try:
        with temporary.open("wb") as stream:
            stream.write(PNG_SIGNATURE)
            stream.write(_png_chunk(
                b"IHDR",
                struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0),
            ))
            # Multiple IDAT chunks are valid PNG and keep peak memory low.
            for start in range(0, height, 64):
                raw = bytearray()
                for row in pixels[start:start + 64]:
                    raw.append(0)  # PNG filter: None
                    raw.extend(row.tobytes())
                compressed = compressor.compress(bytes(raw))
                if compressed:
                    stream.write(_png_chunk(b"IDAT", compressed))
            compressed = compressor.flush()
            if compressed:
                stream.write(_png_chunk(b"IDAT", compressed))
            stream.write(_png_chunk(b"IEND", b""))
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _wave_field(np, width: int, height: int, seed: int, *,
                base_frequency: float, octaves: int = 5):
    """Return inexpensive deterministic fractal waves in the 0..1 range."""

    x = np.arange(width, dtype=np.float32)[None, :] / np.float32(width)
    y = np.arange(height, dtype=np.float32)[:, None] / np.float32(height)
    result = np.zeros((height, width), dtype=np.float32)
    amplitude = 1.0
    amplitude_sum = 0.0
    frequency = float(base_frequency)
    for octave in range(max(1, int(octaves))):
        angle = ((seed >> (octave * 5)) & 31) * (math.pi / 31.0)
        phase = ((seed >> (octave * 3)) & 255) * (math.tau / 255.0)
        direction_x = math.cos(angle)
        direction_y = math.sin(angle)
        argument = (
            x * np.float32(frequency * direction_x)
            + y * np.float32(frequency * direction_y)
        ) * np.float32(math.tau) + np.float32(phase)
        result += np.sin(argument).astype(np.float32) * np.float32(amplitude)
        amplitude_sum += amplitude
        amplitude *= 0.52
        frequency *= 2.07
    result *= np.float32(0.5 / max(amplitude_sum, 1.0e-8))
    result += np.float32(0.5)
    return np.clip(result, 0.0, 1.0)


def _blur(np, field, passes: int = 1):
    result = field
    for _unused in range(max(0, int(passes))):
        result = (
            result
            + np.roll(result, 1, axis=0)
            + np.roll(result, -1, axis=0)
            + np.roll(result, 1, axis=1)
            + np.roll(result, -1, axis=1)
        ) * np.float32(0.2)
    return result


def _generate_pixels(kind: str, width: int, height: int, seed: int):
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - Blender includes NumPy
        raise RuntimeError(
            "Program-generated procedural textures require Blender's NumPy"
        ) from exc

    field = _wave_field(
        np, width, height, seed, base_frequency=1.75, octaves=6)
    x = np.arange(width, dtype=np.float32)[None, :] / np.float32(width)
    rng = np.random.default_rng(seed)

    if kind == "marble":
        pixels = 0.5 + 0.5 * np.sin(
            (x * np.float32(5.0) + field * np.float32(2.7))
            * np.float32(math.tau))
        pixels = np.power(np.clip(pixels, 0.0, 1.0), np.float32(0.72))
    elif kind == "perlinmarble":
        detail = _wave_field(
            np, width, height, seed ^ 0x5A17, base_frequency=3.2,
            octaves=7)
        pixels = 0.5 + 0.5 * np.sin(
            (x * np.float32(8.0) + detail * np.float32(4.4))
            * np.float32(math.tau))
        pixels = _blur(np, pixels.astype(np.float32), 1)
    elif kind == "smoke":
        pixels = _blur(np, field, 3)
        pixels = np.power(np.clip(pixels, 0.0, 1.0), np.float32(1.35))
    elif kind == "dent":
        detail = _wave_field(
            np, width, height, seed ^ 0xD317, base_frequency=13.0,
            octaves=5)
        pits = np.abs(detail - _blur(np, detail, 3))
        pixels = 1.0 - np.clip(pits * np.float32(9.0), 0.0, 1.0)
    elif kind == "speckle":
        random_field = rng.random((height, width), dtype=np.float32)
        spots = (random_field > np.float32(0.925)).astype(np.float32)
        pixels = 1.0 - np.clip(_blur(np, spots, 2) * 3.2, 0.0, 1.0)
    elif kind == "splat":
        detail = _wave_field(
            np, width, height, seed ^ 0x51A7, base_frequency=8.0,
            octaves=4)
        blobs = np.clip((detail - np.float32(0.58)) * 9.0, 0.0, 1.0)
        pixels = 1.0 - _blur(np, blobs, 2)
    else:  # Stucco, including the historical "atucco" spelling.
        detail = _wave_field(
            np, width, height, seed ^ 0x57CC0, base_frequency=24.0,
            octaves=4)
        grains = rng.random((height, width), dtype=np.float32)
        pixels = np.clip(
            0.34 + np.abs(detail * 2.0 - 1.0) * 0.5
            + (grains - 0.5) * 0.16,
            0.0, 1.0)

    return np.rint(np.clip(pixels, 0.0, 1.0) * 255.0).astype(np.uint8)


def _programmatic_kind(class_name: object) -> str:
    return _PROGRAMMATIC_ALIASES.get(class_token(class_name), "")


def _generated_filename(class_name: str, name: str, resolution: int) -> str:
    token = _programmatic_kind(class_name)
    digest = hashlib.sha256(
        (f"{PROGRAMMATIC_GENERATOR_VERSION}|{resolution}|{token}|{name}"
         ).encode("utf-8", "surrogatepass")
    ).hexdigest()[:16]
    return f"{token}_{digest}_{resolution}px.png"


def resolve_programmatic_textures(
        requests: Iterable[Mapping[str, object]],
        directory: str | Path,
        resolution: int = PROGRAMMATIC_RESOLUTION[0],
) -> GeneratedProceduralResult:
    """Generate and cache one deterministic 2K PNG per supported MAX map."""

    root = Path(directory).expanduser().resolve(strict=False)
    images = {}
    warnings = []
    available = set()
    size = max(64, int(resolution))
    for request in requests:
        class_name = str(request.get("class", "")).strip()
        name = str(request.get("name", "")).strip()
        kind = _programmatic_kind(class_name)
        if not kind:
            if class_name:
                warnings.append(
                    f"No program generator for procedural class: {class_name}")
            continue
        key = map_key(class_name, name)
        image_path = root / _generated_filename(class_name, name, size)
        try:
            if png_dimensions(image_path) != (size, size):
                digest = hashlib.sha256(
                    f"{kind}|{name}".encode("utf-8", "surrogatepass")
                ).digest()
                seed = int.from_bytes(digest[:8], "little", signed=False)
                pixels = _generate_pixels(kind, size, size, seed)
                _write_grayscale_png(image_path, pixels)
            images[key] = image_path
            available.add(kind)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            warnings.append(
                f"Could not generate {class_name} '{name}': {exc}")
    return GeneratedProceduralResult(
        images,
        tuple(dict.fromkeys(warnings)),
        root,
        len(available),
    )
__all__ = (
    "GeneratedProceduralResult",
    "PROGRAMMATIC_GENERATOR_VERSION",
    "PROGRAMMATIC_RESOLUTION",
    "class_token",
    "map_key",
    "png_dimensions",
    "resolve_programmatic_textures",
)
