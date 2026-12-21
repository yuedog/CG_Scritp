# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Optional ABI-stable acceleration for the measured mesh hot path.

The add-on never requires this module to load successfully.  A platform that
does not ship a matching binary continues through the original Python path.
The binary exposes a tiny C ABI and is loaded with :mod:`ctypes`, so it is not
tied to Blender's bundled Python minor version like a ``.pyd`` extension.
"""

from __future__ import annotations

import array
import ctypes
import os
from pathlib import Path
import platform
import sys
from typing import Sequence


NATIVE_ABI = 2
_LOAD_ATTEMPTED = False
_LIBRARY = None
_SIMPLIFY = None
_PRO_CREATE = None
_PRO_COUNTS = None
_PRO_COPY = None
_PRO_DESTROY = None
_LOAD_ERROR = ""


def _truthy_environment(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _platform_parts() -> tuple[str, str, str] | None:
    machine = platform.machine().strip().lower()
    architecture = {
        "amd64": "x64",
        "x86_64": "x64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(machine)
    if architecture is None:
        return None
    if sys.platform == "win32":
        return "windows", architecture, "maxasset_native.dll"
    if sys.platform.startswith("linux"):
        return "linux", architecture, "libmaxasset_native.so"
    if sys.platform == "darwin":
        return "macos", architecture, "libmaxasset_native.dylib"
    return None


def binary_path() -> Path | None:
    parts = _platform_parts()
    if parts is None:
        return None
    system, architecture, filename = parts
    return Path(__file__).resolve().parent / "native" / system / architecture / filename


def _load_library():
    global _LOAD_ATTEMPTED, _LIBRARY, _SIMPLIFY
    global _PRO_CREATE, _PRO_COUNTS, _PRO_COPY, _PRO_DESTROY, _LOAD_ERROR
    if _LOAD_ATTEMPTED:
        return _LIBRARY
    _LOAD_ATTEMPTED = True
    if _truthy_environment("MAXASSET_DISABLE_NATIVE"):
        _LOAD_ERROR = "disabled by MAXASSET_DISABLE_NATIVE"
        return None
    candidate = binary_path()
    if candidate is None:
        _LOAD_ERROR = "unsupported platform or architecture"
        return None
    if not candidate.is_file():
        _LOAD_ERROR = "native binary is not packaged for this platform"
        return None
    try:
        library = (
            ctypes.WinDLL(str(candidate))
            if sys.platform == "win32" else ctypes.CDLL(str(candidate))
        )
        abi = library.maxasset_native_abi
        abi.argtypes = []
        abi.restype = ctypes.c_uint32
        if int(abi()) != NATIVE_ABI:
            _LOAD_ERROR = "native ABI version does not match the add-on"
            return None
        simplify = library.maxasset_simplify_triangles
        simplify.argtypes = [
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_uint64,
            ctypes.c_uint64,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_float),
        ]
        simplify.restype = ctypes.c_int32
        pro_create = library.maxasset_prooptimizer_create
        pro_create.argtypes = [
            ctypes.POINTER(ctypes.c_float), ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_float), ctypes.c_uint32,
            ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_int32),
        ]
        pro_create.restype = ctypes.c_void_p
        pro_counts = library.maxasset_prooptimizer_counts
        pro_counts.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_float),
        ]
        pro_counts.restype = ctypes.c_int32
        pro_copy = library.maxasset_prooptimizer_copy
        pro_copy.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float), ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_float), ctypes.c_uint64,
        ]
        pro_copy.restype = ctypes.c_int32
        pro_destroy = library.maxasset_prooptimizer_destroy
        pro_destroy.argtypes = [ctypes.c_void_p]
        pro_destroy.restype = None
    except (AttributeError, OSError, TypeError, ValueError) as error:
        _LOAD_ERROR = str(error)
        return None
    _LIBRARY = library
    _SIMPLIFY = simplify
    _PRO_CREATE = pro_create
    _PRO_COUNTS = pro_counts
    _PRO_COPY = pro_copy
    _PRO_DESTROY = pro_destroy
    _LOAD_ERROR = ""
    return library


def available() -> bool:
    """Return whether the matching native binary loaded successfully."""

    return _load_library() is not None


def status() -> dict[str, object]:
    """Return compact diagnostics without exposing a ctypes object."""

    loaded = available()
    candidate = binary_path()
    return {
        "available": loaded,
        "abi": NATIVE_ABI,
        "path": str(candidate) if candidate is not None else "",
        "error": "" if loaded else _LOAD_ERROR,
    }


def simplify_triangles(
        positions: Sequence[float], indices: Sequence[int],
        target_vertex_count: int, *,
        options: int = 1 << 5) -> dict[str, object] | None:
    """Simplify one triangle mesh through the optional C++ core.

    This low-level geometry-only entry point is used after Blender data has
    been flattened.  The returned indices continue to reference the supplied
    position array.  Higher-level code is responsible for preserving loop
    attributes before it enables the path for production import.
    """

    if _load_library() is None or _SIMPLIFY is None:
        return None
    try:
        if (isinstance(positions, array.array) and positions.typecode == "f"
                and positions.itemsize == ctypes.sizeof(ctypes.c_float)):
            position_values = positions
        else:
            position_values = array.array("f", (float(value) for value in positions))
        if (isinstance(indices, array.array) and indices.typecode == "I"
                and indices.itemsize == ctypes.sizeof(ctypes.c_uint32)):
            index_values = indices
        else:
            index_values = array.array(
                "I", (int(value) & 0xFFFFFFFF for value in indices))
        if len(position_values) < 9 or len(position_values) % 3 != 0:
            return None
        if len(index_values) < 3 or len(index_values) % 3 != 0:
            return None
        vertex_count = len(position_values) // 3
        target = int(target_vertex_count)
        if target < 3 or target >= vertex_count:
            return None
        position_buffer = (
            ctypes.c_float * len(position_values)).from_buffer(position_values)
        index_buffer = (
            ctypes.c_uint32 * len(index_values)).from_buffer(index_values)
        output_values = array.array("I", [0]) * len(index_values)
        output_buffer = (
            ctypes.c_uint32 * len(output_values)).from_buffer(output_values)
        output_count = ctypes.c_uint64(0)
        output_vertices = ctypes.c_uint64(0)
        output_error = ctypes.c_float(0.0)
        result = int(_SIMPLIFY(
            position_buffer,
            ctypes.c_uint64(vertex_count),
            index_buffer,
            ctypes.c_uint64(len(index_values)),
            ctypes.c_uint64(target),
            ctypes.c_uint32(int(options)),
            output_buffer,
            ctypes.c_uint64(len(output_values)),
            ctypes.byref(output_count),
            ctypes.byref(output_vertices),
            ctypes.byref(output_error),
        ))
        if result != 0 or output_count.value > len(output_values):
            return None
        del output_buffer
        del output_values[int(output_count.value):]
        return {
            "indices": output_values,
            "vertex_count": int(output_vertices.value),
            "error": float(output_error.value),
        }
    except (BufferError, MemoryError, OSError, OverflowError, TypeError,
            ValueError):
        return None


def simplify_prooptimizer_mesh(
        positions: Sequence[float],
        triangle_vertices: Sequence[int],
        triangle_loops: Sequence[int],
        triangle_polygons: Sequence[int],
        polygon_materials: Sequence[int],
        polygon_smoothing: Sequence[int],
        uv_data: Sequence[float],
        uv_layer_count: int,
        loop_count: int,
        target_vertex_count: int, *,
        options: int = 1 << 5) -> dict[str, object] | None:
    """Run the attribute-preserving native ProOptimizer approximation."""

    if (_load_library() is None or _PRO_CREATE is None or
            _PRO_COUNTS is None or _PRO_COPY is None or
            _PRO_DESTROY is None):
        return None
    try:
        position_values = _float_array(positions)
        triangle_vertex_values = _uint_array(triangle_vertices)
        triangle_loop_values = _uint_array(triangle_loops)
        triangle_polygon_values = _uint_array(triangle_polygons)
        material_values = _uint_array(polygon_materials)
        smoothing_values = _uint_array(polygon_smoothing)
        uv_values = _float_array(uv_data)
        vertex_count = len(position_values) // 3
        triangle_count = len(triangle_polygon_values)
        layers = int(uv_layer_count)
        loops = int(loop_count)
        target = int(target_vertex_count)
        if (len(position_values) != vertex_count * 3 or vertex_count < 3 or
                len(triangle_vertex_values) != triangle_count * 3 or
                len(triangle_loop_values) != triangle_count * 3 or
                triangle_count < 1 or
                len(material_values) != len(smoothing_values) or
                len(material_values) < 1 or layers < 0 or layers > 16 or
                loops < 0 or len(uv_values) != layers * loops * 2 or
                target < 3 or target >= vertex_count):
            return None

        position_buffer = _buffer(position_values, ctypes.c_float)
        triangle_vertex_buffer = _buffer(
            triangle_vertex_values, ctypes.c_uint32)
        triangle_loop_buffer = _buffer(triangle_loop_values, ctypes.c_uint32)
        triangle_polygon_buffer = _buffer(
            triangle_polygon_values, ctypes.c_uint32)
        material_buffer = _buffer(material_values, ctypes.c_uint32)
        smoothing_buffer = _buffer(smoothing_values, ctypes.c_uint32)
        uv_buffer = (
            _buffer(uv_values, ctypes.c_float)
            if uv_values else ctypes.POINTER(ctypes.c_float)())
        status_code = ctypes.c_int32(0)
        handle = _PRO_CREATE(
            position_buffer, ctypes.c_uint64(vertex_count),
            triangle_vertex_buffer, triangle_loop_buffer,
            triangle_polygon_buffer, ctypes.c_uint64(triangle_count),
            material_buffer, smoothing_buffer,
            ctypes.c_uint64(len(material_values)), uv_buffer,
            ctypes.c_uint32(layers), ctypes.c_uint64(loops),
            ctypes.c_uint64(target), ctypes.c_uint32(int(options)),
            ctypes.byref(status_code))
        if not handle or status_code.value != 0:
            return None
        try:
            out_vertices = ctypes.c_uint64(0)
            out_indices = ctypes.c_uint64(0)
            out_triangles = ctypes.c_uint64(0)
            out_layers = ctypes.c_uint32(0)
            out_error = ctypes.c_float(0.0)
            if int(_PRO_COUNTS(
                    handle, ctypes.byref(out_vertices),
                    ctypes.byref(out_indices), ctypes.byref(out_triangles),
                    ctypes.byref(out_layers), ctypes.byref(out_error))) != 0:
                return None
            vertex_total = int(out_vertices.value)
            index_total = int(out_indices.value)
            triangle_total = int(out_triangles.value)
            layer_total = int(out_layers.value)
            if (vertex_total < 3 or index_total != triangle_total * 3 or
                    triangle_total < 1 or layer_total != layers):
                return None
            result_positions = array.array("f", [0.0]) * (vertex_total * 3)
            result_indices = array.array("I", [0]) * index_total
            result_materials = array.array("I", [0]) * triangle_total
            result_smoothing = array.array("I", [0]) * triangle_total
            result_uvs = array.array(
                "f", [0.0]) * (layer_total * index_total * 2)
            uv_output = (
                _buffer(result_uvs, ctypes.c_float)
                if result_uvs else ctypes.POINTER(ctypes.c_float)())
            if int(_PRO_COPY(
                    handle,
                    _buffer(result_positions, ctypes.c_float),
                    len(result_positions),
                    _buffer(result_indices, ctypes.c_uint32),
                    len(result_indices),
                    _buffer(result_materials, ctypes.c_uint32),
                    _buffer(result_smoothing, ctypes.c_uint32),
                    len(result_materials), uv_output,
                    len(result_uvs))) != 0:
                return None
            return {
                "positions": result_positions,
                "indices": result_indices,
                "materials": result_materials,
                "smoothing": result_smoothing,
                "uvs": result_uvs,
                "uv_layer_count": layer_total,
                "error": float(out_error.value),
            }
        finally:
            _PRO_DESTROY(handle)
    except (BufferError, MemoryError, OSError, OverflowError, TypeError,
            ValueError):
        return None


def _float_array(values: Sequence[float]) -> array.array:
    if (isinstance(values, array.array) and values.typecode == "f" and
            values.itemsize == ctypes.sizeof(ctypes.c_float)):
        return values
    return array.array("f", (float(value) for value in values))


def _uint_array(values: Sequence[int]) -> array.array:
    if (isinstance(values, array.array) and values.typecode == "I" and
            values.itemsize == ctypes.sizeof(ctypes.c_uint32)):
        return values
    return array.array("I", (int(value) & 0xFFFFFFFF for value in values))


def _buffer(values: array.array, value_type):
    return (value_type * len(values)).from_buffer(values)
