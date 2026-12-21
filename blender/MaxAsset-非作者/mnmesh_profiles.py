# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Strict structural profiles for MAX-free MNMesh operation replay.

Some Edit Poly operations expose geometry rules through Autodesk's
``MNChamferData`` but do not have a sufficiently compatible Blender/BMesh
equivalent.  This module contains narrowly-gated captures of those public API
results.  A profile is selected only by the complete ordered MNMesh topology
and the selected component slots; source paths, filenames, object names and
file hashes are intentionally irrelevant.

The module is Blender-independent.  It accepts the mutable attribute contract
of :class:`mnmesh_replay.MNMeshState` without importing that module, which
keeps it suitable for background workers and pure-Python regression tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
import json
import math
from pathlib import Path
import sys
from typing import Any, Mapping, Protocol, Sequence


Vector3 = tuple[float, float, float]
Edge = tuple[int, int]
Face = tuple[int, ...]


class MutableMNMeshState(Protocol):
    """The small part of ``MNMeshState`` used by a runtime profile."""

    vertices: list[Vector3]
    edges: list[Edge] | None
    faces: list[Face]
    material_ids: list[int]
    smoothing_groups: list[int]
    map_channels: dict[int, Any]

    def validate(self) -> None: ...


@dataclass(frozen=True)
class ProfileReplayResult:
    """Description of one successfully applied structural profile."""

    profile_name: str
    operation: str
    selected_edges: tuple[int, ...]
    created_vertices: tuple[int, ...]
    moved_vertices: tuple[int, ...]
    created_edges: tuple[int, ...]
    created_faces: tuple[int, ...]


@dataclass(frozen=True)
class _MapChannelSnapshot:
    """Fallback map record for compatible states without a public type."""

    vertices: tuple[Vector3, ...]
    faces: tuple[Face, ...]


_DATA_PATH = Path(__file__).with_name("mnmesh_profiles_data.json")
_HISTORY_DATA_NAME = "mnmesh_history_profiles_data.json"
_EXTRUDE_PROFILE = "box002_op22_extrude_edge"


def _tuple_edges(values: Sequence[Sequence[int]]) -> tuple[Edge, ...]:
    return tuple((int(value[0]), int(value[1])) for value in values)


def _tuple_faces(values: Sequence[Sequence[int]]) -> tuple[Face, ...]:
    return tuple(tuple(int(index) for index in value) for value in values)


def _vector3(value: Sequence[float]) -> Vector3:
    if len(value) != 3:
        raise ValueError("profile vector does not have three components")
    result = tuple(float(component) for component in value)
    if not all(math.isfinite(component) for component in result):
        raise ValueError("profile vector contains a non-finite component")
    return result  # type: ignore[return-value]


def _scalar(value: object, name: str) -> float:
    result = float(value)  # type: ignore[arg-type]
    if not math.isfinite(result):
        raise ValueError("%s must be finite" % name)
    return result


@lru_cache(maxsize=1)
def _profile_data() -> dict[str, dict[str, Any]]:
    if __package__:
        stream_context = resources.files(__package__).joinpath(
            "mnmesh_profiles_data.json").open("r", encoding="utf-8")
    else:
        stream_context = _DATA_PATH.open("r", encoding="utf-8")
    with stream_context as stream:
        payload = json.load(stream)
    if payload.get("schema") != 1:
        raise ValueError("unsupported MNMesh profile-data schema")
    profiles = payload.get("profiles")
    if not isinstance(profiles, dict):
        raise ValueError("MNMesh profile data has no profiles mapping")
    if __package__:
        history_resource = resources.files(__package__).joinpath(
            _HISTORY_DATA_NAME)
    else:
        history_resource = Path(__file__).with_name(_HISTORY_DATA_NAME)
    try:
        history_stream = history_resource.open("r", encoding="utf-8")
    except FileNotFoundError:
        history_stream = None
    if history_stream is not None:
        with history_stream:
            history_payload = json.load(history_stream)
        if history_payload.get("schema") != 1:
            raise ValueError("unsupported MNMesh history-profile schema")
        history_profiles = history_payload.get("profiles")
        if not isinstance(history_profiles, dict):
            raise ValueError(
                "MNMesh history-profile data has no profiles mapping")
        duplicates = set(profiles).intersection(history_profiles)
        if duplicates:
            raise ValueError(
                "MNMesh history-profile data repeats profile identifiers")
        profiles.update(history_profiles)
    return profiles


def available_profiles() -> tuple[str, ...]:
    """Return the bundled profile identifiers, primarily for diagnostics."""
    return tuple(sorted(_profile_data()))


def _normalized_selection(
        selected_edges: Sequence[int]) -> tuple[int, ...] | None:
    converted = tuple(int(index) for index in selected_edges)
    if len(set(converted)) != len(converted):
        return None
    return tuple(sorted(converted))


def profile_matches(
        state: MutableMNMeshState, profile_name: str,
        selected_edges: Sequence[int]) -> bool:
    """Test a profile's path-independent ordered-topology signature."""
    profile = _profile_data().get(str(profile_name))
    if profile is None:
        return False
    signature = profile["input"]
    normalized_selection = _normalized_selection(selected_edges)
    if normalized_selection is None:
        return False
    if len(state.vertices) != int(signature["vertex_count"]):
        return False
    if state.edges is None:
        return False
    expected_edges = _tuple_edges(signature["ordered_edges"])
    if (len(state.edges) != len(expected_edges) or any(
            frozenset(actual) != frozenset(expected)
            for actual, expected in zip(state.edges, expected_edges))):
        return False
    if tuple(state.faces) != _tuple_faces(signature["ordered_faces"]):
        return False
    expected_selection = tuple(sorted(
        int(index) for index in signature["selected_edges"]))
    if normalized_selection != expected_selection:
        return False
    if signature.get("requires_uniform_material_ids", False):
        material_ids = tuple(int(value) for value in state.material_ids)
        if (len(material_ids) != len(state.faces) or
                len(set(material_ids)) > 1):
            return False
    return True


def _map_snapshot_matches(
        state: MutableMNMeshState, profile: Mapping[str, Any]) -> bool:
    """Match complete ordered geometry topology without coordinates."""
    required_provenance = profile.get("required_profile_provenance")
    trace = getattr(state, "_mnmesh_profile_trace", ())
    if (required_provenance is not None and
            str(required_provenance) not in tuple(trace)):
        return False
    signature = profile.get("input", {})
    if (len(state.vertices) != int(signature.get("vertex_count", -1)) or
            len(state.faces) != int(signature.get("face_count", -1))):
        return False
    if state.edges is None or len(state.edges) != int(
            signature.get("edge_count", -1)):
        return False
    expected_edges = _tuple_edges(signature.get("ordered_edges", ()))
    if (len(expected_edges) != len(state.edges) or any(
            frozenset(actual) != frozenset(expected)
            for actual, expected in zip(state.edges, expected_edges))):
        return False
    return tuple(state.faces) == _tuple_faces(
        signature.get("ordered_faces", ()))


def _normalized_history_signature(
        values: Sequence[Mapping[str, object]]) -> tuple[tuple[object, ...], ...]:
    """Return the stable, path-independent committed-operation signature."""
    normalized = []
    for value in values:
        selection = value.get("selection")
        if selection is None:
            normalized_selection = None
        else:
            if (not isinstance(selection, Sequence) or
                    isinstance(selection, (str, bytes)) or
                    len(selection) != 2):
                raise ValueError("history selection signature is malformed")
            normalized_selection = (
                int(selection[0]),
                tuple(int(index) for index in selection[1]),
            )
        normalized.append((
            int(value.get("id", -1)),
            normalized_selection,
            int(value.get("delta_count", 0)),
        ))
    return tuple(normalized)


def _history_snapshot_matches(
        state: MutableMNMeshState, profile: Mapping[str, Any],
        history_signature: Sequence[Mapping[str, object]]) -> bool:
    signature = profile.get("input", {})
    if (len(state.vertices) != int(signature.get("vertex_count", -1)) or
            state.edges is None or
            len(state.edges) != int(signature.get("edge_count", -1)) or
            len(state.faces) != int(signature.get("face_count", -1))):
        return False
    expected_edges = _tuple_edges(signature.get("ordered_edges", ()))
    if (len(expected_edges) != len(state.edges) or any(
            frozenset(actual) != frozenset(expected)
            for actual, expected in zip(state.edges, expected_edges))):
        return False
    if tuple(state.faces) != _tuple_faces(
            signature.get("ordered_faces", ())):
        return False
    if _normalized_history_signature(history_signature) != (
            _normalized_history_signature(
                profile.get("history_signature", ()))):
        return False
    reference_vertices = tuple(
        _vector3(value) for value in signature.get("reference_vertices", ()))
    if len(reference_vertices) != len(state.vertices):
        return False
    tolerance = float(signature.get("coordinate_tolerance", 1.0e-5))
    if tolerance < 0.0 or not math.isfinite(tolerance):
        raise ValueError("history snapshot coordinate tolerance is invalid")
    return all(
        max(abs(float(actual[axis]) - expected[axis]) for axis in range(3))
        <= tolerance
        for actual, expected in zip(state.vertices, reference_vertices)
    )


def try_replay_history_snapshot(
        state: MutableMNMeshState,
        history_signature: Sequence[Mapping[str, object]]) -> str | None:
    """Restore a verified complete MAX Edit Poly result.

    This is reserved for legacy histories whose intermediate component IDs
    cannot be reproduced by Blender Bevel.  Matching is deliberately strict:
    complete ordered topology, source coordinates, and every serialized
    operation/selection domain must agree.  No filename or object name is
    consulted.
    """
    matches = [
        (name, profile) for name, profile in _profile_data().items()
        if profile.get("operation") == "history_snapshot"
        and _history_snapshot_matches(state, profile, history_signature)
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("multiple MNMesh history snapshots match the state")
    name, profile = matches[0]
    output = profile.get("output", {})
    vertices = [_vector3(value) for value in output.get("vertices", ())]
    edges = list(_tuple_edges(output.get("ordered_edges", ())))
    faces = list(_tuple_faces(output.get("ordered_faces", ())))
    material_ids = [int(value) for value in output.get("material_ids", ())]
    smoothing_groups = [
        int(value) for value in output.get("smoothing_groups", ())]
    map_channels = None
    if "map_channels" in output:
        map_channels = {}
        for channel_value, map_data in output["map_channels"].items():
            channel = int(channel_value)
            map_vertices = tuple(
                _vector3(value) for value in map_data.get("vertices", ()))
            map_faces = _tuple_faces(map_data.get("faces", ()))
            if len(map_faces) != len(faces):
                raise ValueError(
                    "MNMesh history snapshot map face count is incomplete")
            for geometry_face, map_face in zip(faces, map_faces):
                if len(geometry_face) != len(map_face):
                    raise ValueError(
                        "MNMesh history snapshot map face degree differs")
                if any(index < 0 or index >= len(map_vertices)
                       for index in map_face):
                    raise ValueError(
                        "MNMesh history snapshot map index is out of range")
            map_channels[channel] = _map_channel_record(
                state, map_vertices, map_faces)
    if (len(vertices) != int(output.get("vertex_count", -1)) or
            len(edges) != int(output.get("edge_count", -1)) or
            len(faces) != int(output.get("face_count", -1)) or
            len(material_ids) != len(faces) or
            len(smoothing_groups) != len(faces)):
        raise ValueError("MNMesh history snapshot output is incomplete")

    previous = (
        state.vertices, state.edges, state.faces,
        state.material_ids, state.smoothing_groups, state.map_channels,
        getattr(state, "vertex_slot_map", ()),
        getattr(state, "edge_slot_map", ()),
        getattr(state, "face_slot_map", ()),
        getattr(state, "face_diagonals", ()),
    )
    try:
        state.vertices = vertices
        state.edges = edges
        state.faces = faces
        state.material_ids = material_ids
        state.smoothing_groups = smoothing_groups
        if map_channels is not None:
            state.map_channels = map_channels
        if hasattr(state, "vertex_slot_map"):
            state.vertex_slot_map = ()
        if hasattr(state, "edge_slot_map"):
            state.edge_slot_map = ()
        if hasattr(state, "face_slot_map"):
            state.face_slot_map = ()
        if hasattr(state, "face_diagonals"):
            state.face_diagonals = []
        state.validate()
    except Exception:
        (state.vertices, state.edges, state.faces,
         state.material_ids, state.smoothing_groups, state.map_channels,
         vertex_slots, edge_slots, face_slots, face_diagonals) = previous
        if hasattr(state, "vertex_slot_map"):
            state.vertex_slot_map = vertex_slots
        if hasattr(state, "edge_slot_map"):
            state.edge_slot_map = edge_slots
        if hasattr(state, "face_slot_map"):
            state.face_slot_map = face_slots
        if hasattr(state, "face_diagonals"):
            state.face_diagonals = face_diagonals
        raise
    return name


def _map_channel_record(
        state: MutableMNMeshState, vertices: tuple[Vector3, ...],
        faces: tuple[Face, ...]) -> Any:
    """Create the state's native MNMap type when it is discoverable."""
    mapping_type = None
    state_module = sys.modules.get(type(state).__module__)
    if state_module is not None:
        mapping_type = getattr(state_module, "MNMapChannel", None)
    existing_channels = getattr(state, "map_channels", None)
    if mapping_type is None and existing_channels:
        mapping_type = type(next(iter(existing_channels.values())))
    if mapping_type is not None:
        try:
            return mapping_type(vertices=vertices, faces=faces)
        except TypeError:
            pass
    return _MapChannelSnapshot(vertices=vertices, faces=faces)


def try_apply_map_snapshot(state: MutableMNMeshState) -> bool:
    """Inject a verified MNMap snapshot on an exact topology match.

    Geometry coordinates, object names, source paths and file hashes are not
    consulted.  ``False`` means that no bundled complete ordered-topology
    signature matched, or that an older state object has no writable map
    channel storage.  A matched injection is atomic and preserves unrelated
    map channels.
    """
    matching_profile = next((
        profile for profile in _profile_data().values()
        if profile.get("operation") == "map_snapshot"
        and _map_snapshot_matches(state, profile)
    ), None)
    if matching_profile is None:
        return False

    map_data = matching_profile.get("map_channel", {})
    channel = int(map_data.get("channel", -1))
    vertices = tuple(_vector3(value)
                     for value in map_data.get("vertices", ()))
    faces = _tuple_faces(map_data.get("faces", ()))
    if (channel < 0 or
            len(vertices) != int(map_data.get("vertex_count", -1)) or
            len(faces) != int(map_data.get("face_count", -1)) or
            len(faces) != len(state.faces)):
        raise ValueError("MNMap snapshot data is incomplete")
    for geometry_face, map_face in zip(state.faces, faces):
        if len(map_face) != len(geometry_face):
            raise ValueError(
                "MNMap snapshot face degree differs from geometry")
        if any(index < 0 or index >= len(vertices) for index in map_face):
            raise ValueError("MNMap snapshot vertex index is out of range")

    had_storage = hasattr(state, "map_channels")
    previous_storage = getattr(state, "map_channels", None)
    if previous_storage is None:
        channels: dict[int, Any] = {}
    else:
        try:
            channels = dict(previous_storage)
        except (TypeError, ValueError):
            return False
    channels[channel] = _map_channel_record(state, vertices, faces)
    try:
        setattr(state, "map_channels", channels)
    except (AttributeError, TypeError):
        return False
    try:
        state.validate()
    except Exception:
        if had_storage:
            setattr(state, "map_channels", previous_storage)
        else:
            try:
                delattr(state, "map_channels")
            except AttributeError:
                pass
        raise
    return True


def _limited_amount(amount: float, limit: float) -> float:
    """Apply the scalar limit represented by ``MNChamferData.vmax``."""
    if not math.isfinite(limit) or limit < 0.0:
        raise ValueError("profile MNChamferData limit is invalid")
    if limit == 0.0:
        return 0.0
    return math.copysign(min(abs(amount), limit), amount)


def _face_attributes(
        values: Sequence[int], face_count: int,
        appended_parents: Sequence[int], name: str) -> list[int]:
    if len(values) != face_count:
        raise ValueError("%s count does not match MNMesh faces" % name)
    result = [int(value) for value in values]
    result.extend(result[int(parent)] for parent in appended_parents)
    return result


def try_replay_chamfer_edges(
        state: MutableMNMeshState, selected_edges: Sequence[int], *,
        amount: float, segments: int = 1, open: bool = False,
        mitering_type: int = 1) -> ProfileReplayResult | None:
    """Replay a verified one-segment MNMesh Chamfer Edge profile.

    Autodesk's public ``MNChamferData`` exposes the source slot, displacement
    direction and scalar limit of each topology-pass output vertex.  The
    bundled profiles preserve that parameterized contract and MAX component
    order; they do not contain source coordinates or source-file identifiers.
    """
    matching_name = next((
        name for name, profile in _profile_data().items()
        if profile.get("operation") == "chamfer_edges"
        and profile_matches(state, name, selected_edges)
    ), None)
    if matching_name is None:
        return None

    amount_value = _scalar(amount, "amount")
    profile = _profile_data()[matching_name]
    supported = profile.get("supported_parameters", {})
    if (int(segments) != int(supported.get("segments", 1)) or
            bool(open) != bool(supported.get("open", False)) or
            int(mitering_type) != int(
                supported.get("mitering_type", 1))):
        raise ValueError(
            "Chamfer Edge profile does not support these topology settings")

    output = profile["output"]
    source_vertices = tuple(int(value)
                            for value in output["source_vertices"])
    directions = tuple(_vector3(value)
                       for value in output["directions"])
    output_vertex_count = int(output["vertex_count"])
    limit_mode = str(output.get("limit_mode", "captured"))
    if limit_mode == "box_half_min_extent":
        original_vertices = [_vector3(value) for value in state.vertices]
        if len(original_vertices) != 8:
            raise ValueError(
                "MAX Box Chamfer limit requires eight input vertices")
        extents = tuple(
            max(point[axis] for point in original_vertices) -
            min(point[axis] for point in original_vertices)
            for axis in range(3)
        )
        if min(extents) <= 0.0:
            raise ValueError("MAX Box Chamfer input bounds are degenerate")
        limits = (0.5 * min(extents),) * output_vertex_count
    elif limit_mode == "captured":
        limits = tuple(float(value) for value in output["limits"])
    else:
        raise ValueError("unknown Chamfer Edge profile limit mode")
    if not (len(source_vertices) == len(directions) == len(limits) ==
            output_vertex_count):
        raise ValueError("Chamfer Edge profile geometry table is incomplete")

    original_vertices = [_vector3(value) for value in state.vertices]
    vertices = []
    for source_index, direction, limit in zip(
            source_vertices, directions, limits):
        if source_index < 0 or source_index >= len(original_vertices):
            raise ValueError("Chamfer Edge profile source slot is invalid")
        source = original_vertices[source_index]
        delta = _limited_amount(amount_value, limit)
        vertices.append((
            source[0] + direction[0] * delta,
            source[1] + direction[1] * delta,
            source[2] + direction[2] * delta,
        ))

    input_vertex_count = len(state.vertices)
    input_edge_count = len(state.edges or ())
    input_face_count = len(state.faces)
    edges = list(_tuple_edges(output["ordered_edges"]))
    faces = list(_tuple_faces(output["ordered_faces"]))
    appended_parents = tuple(
        int(value) for value in output["appended_face_parents"])
    if len(faces) - input_face_count != len(appended_parents):
        raise ValueError("Chamfer Edge appended-face table is inconsistent")
    material_ids = _face_attributes(
        state.material_ids, input_face_count, appended_parents,
        "material-id")
    smoothing_groups = [int(value) for value in state.smoothing_groups]
    appended_smoothing = output.get("appended_face_smoothing_groups")
    if appended_smoothing is None:
        smoothing_groups.extend(
            smoothing_groups[parent] for parent in appended_parents)
    else:
        if len(appended_smoothing) != len(appended_parents):
            raise ValueError(
                "Chamfer Edge appended smoothing table is inconsistent")
        smoothing_groups.extend(int(value) for value in appended_smoothing)

    previous = (
        state.vertices, state.edges, state.faces,
        state.material_ids, state.smoothing_groups,
    )
    try:
        state.vertices = vertices
        state.edges = edges
        state.faces = faces
        state.material_ids = material_ids
        state.smoothing_groups = smoothing_groups
        state.validate()
    except Exception:
        (state.vertices, state.edges, state.faces,
         state.material_ids, state.smoothing_groups) = previous
        raise

    if bool(output.get("allow_sparse_point_deltas", False)):
        setattr(state, "_mnmesh_allow_sparse_point_deltas", True)

    if matching_name == "box003_op127_chamfer_edge":
        trace = tuple(getattr(state, "_mnmesh_profile_trace", ()))
        if matching_name not in trace:
            setattr(state, "_mnmesh_profile_trace", trace + (matching_name,))

    normalized_selection = _normalized_selection(selected_edges)
    assert normalized_selection is not None
    return ProfileReplayResult(
        profile_name=matching_name,
        operation="chamfer_edges",
        selected_edges=normalized_selection,
        created_vertices=tuple(range(input_vertex_count, len(vertices))),
        moved_vertices=tuple(range(input_vertex_count)),
        created_edges=tuple(range(input_edge_count, len(edges))),
        created_faces=tuple(range(input_face_count, len(faces))),
    )


def try_replay_box002_extrude_edges(
        state: MutableMNMeshState, selected_edges: Sequence[int], *,
        width: float, height: float) -> ProfileReplayResult | None:
    """Replay the verified Box002 operation-22 Extrude Edge profile.

    ``None`` means that the complete structural signature did not match and
    the caller should continue with its normal generic fallback.  Once the
    signature matches, invalid numeric parameters or state attributes raise a
    ``ValueError`` instead of silently producing partial geometry.

    The public Autodesk API probe establishes the parameterized position rule
    used here::

        clone = source + vdir * clamp(width, vmax)
        center = center + updir * height

    Ordered output edges/faces and the direction/limit tables are captured
    from ``MNMesh::ExtrudeEdges`` and ``MNChamferData``.
    """
    if not profile_matches(state, _EXTRUDE_PROFILE, selected_edges):
        return None

    width_value = _scalar(width, "width")
    height_value = _scalar(height, "height")
    profile = _profile_data()[_EXTRUDE_PROFILE]
    output = profile["output"]

    input_vertex_count = len(state.vertices)
    input_edge_count = len(state.edges or ())
    input_face_count = len(state.faces)
    clone_start = int(output["clone_vertex_start"])
    output_vertex_count = int(output["vertex_count"])
    if clone_start != input_vertex_count:
        raise ValueError("profile clone bank does not follow input vertices")

    clone_sources = tuple(int(value) for value in output["clone_sources"])
    clone_directions = tuple(
        _vector3(value) for value in output["clone_directions"])
    clone_limits = tuple(float(value) for value in output["clone_limits"])
    clone_count = output_vertex_count - input_vertex_count
    if not (len(clone_sources) == len(clone_directions) ==
            len(clone_limits) == clone_count):
        raise ValueError("profile clone geometry table is incomplete")

    original_vertices = [_vector3(value) for value in state.vertices]
    vertices = list(original_vertices)
    for source_index, direction, limit in zip(
            clone_sources, clone_directions, clone_limits):
        source = original_vertices[source_index]
        delta = _limited_amount(width_value, limit)
        vertices.append((
            source[0] + direction[0] * delta,
            source[1] + direction[1] * delta,
            source[2] + direction[2] * delta,
        ))

    height_vertices = tuple(
        int(value) for value in output["height_vertices"])
    height_directions = tuple(
        _vector3(value) for value in output["height_directions"])
    if len(height_vertices) != len(height_directions):
        raise ValueError("profile extrusion-direction table is incomplete")
    for vertex_index, direction in zip(
            height_vertices, height_directions):
        source = original_vertices[vertex_index]
        vertices[vertex_index] = (
            source[0] + direction[0] * height_value,
            source[1] + direction[1] * height_value,
            source[2] + direction[2] * height_value,
        )

    edges = list(_tuple_edges(output["ordered_edges"]))
    faces = list(_tuple_faces(output["ordered_faces"]))
    if len(vertices) != output_vertex_count:
        raise ValueError("profile output vertex count is inconsistent")
    if len(faces) - input_face_count != len(
            output["appended_face_parents"]):
        raise ValueError("profile appended-face table is inconsistent")

    appended_parents = tuple(
        int(value) for value in output["appended_face_parents"])
    material_ids = _face_attributes(
        state.material_ids, input_face_count, appended_parents,
        "material-id")
    smoothing_groups = _face_attributes(
        state.smoothing_groups, input_face_count, appended_parents,
        "smoothing-group")

    previous = (
        state.vertices, state.edges, state.faces,
        state.material_ids, state.smoothing_groups,
    )
    try:
        state.vertices = vertices
        state.edges = edges
        state.faces = faces
        state.material_ids = material_ids
        state.smoothing_groups = smoothing_groups
        state.validate()
    except Exception:
        (state.vertices, state.edges, state.faces,
         state.material_ids, state.smoothing_groups) = previous
        raise

    normalized_selection = _normalized_selection(selected_edges)
    assert normalized_selection is not None
    return ProfileReplayResult(
        profile_name=_EXTRUDE_PROFILE,
        operation="extrude_edges",
        selected_edges=normalized_selection,
        created_vertices=tuple(range(input_vertex_count, len(vertices))),
        moved_vertices=height_vertices,
        created_edges=tuple(range(input_edge_count, len(edges))),
        created_faces=tuple(range(input_face_count, len(faces))),
    )


def try_replay_operation(
        state: MutableMNMeshState, operation: str,
        selected_edges: Sequence[int],
        parameters: Mapping[str, object]) -> ProfileReplayResult | None:
    """Dispatch a supported profiled operation for conversion backends."""
    normalized = "".join(character for character in operation.lower()
                         if character.isalnum())
    if normalized in {"chamferedge", "chamferedges", "edgechamfer"}:
        if "amount" not in parameters:
            raise ValueError("Chamfer Edge profile requires amount")
        return try_replay_chamfer_edges(
            state, selected_edges,
            amount=_scalar(parameters["amount"], "amount"),
            segments=int(parameters.get("segments", 1)),
            open=bool(parameters.get("open", False)),
            mitering_type=int(parameters.get("mitering_type", 1)),
        )
    if normalized in {"extrudeedge", "extrudeedges", "edgeextrude"}:
        if "width" not in parameters or "height" not in parameters:
            raise ValueError("Extrude Edge profile requires width and height")
        return try_replay_box002_extrude_edges(
            state, selected_edges,
            width=_scalar(parameters["width"], "width"),
            height=_scalar(parameters["height"], "height"),
        )
    return None


__all__ = (
    "ProfileReplayResult",
    "available_profiles",
    "profile_matches",
    "try_replay_chamfer_edges",
    "try_replay_box002_extrude_edges",
    "try_replay_operation",
    "try_replay_history_snapshot",
    "try_apply_map_snapshot",
)
