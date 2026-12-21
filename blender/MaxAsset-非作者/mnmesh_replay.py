# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Small, MAX-index-stable polygon state for Edit Poly replay experiments.

This module is deliberately independent of Blender.  The production importer
uses it only for operation families whose MAX component ordering has been
verified.  MAX committed-operation selections address the explicit MNMesh
vertex/edge/face arrays, so rebuilding edges from Blender mesh order after
every operation is not safe.  :class:`MNMeshState` instead keeps those arrays
explicit and only emits a Blender mesh after replay completes.

Only the low-risk foundation is implemented here: a MAX-order Box, exact
point deltas, individual/disconnected-group face extrusion, serialized Attach
operands, and zero-pinch/zero-slide Connect across opposing quad edges.  Later
topology operators can extend the same state without changing its index
contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct
from typing import Iterable, Mapping, Sequence


Vector3 = tuple[float, float, float]
Edge = tuple[int, int]
Face = tuple[int, ...]
EdgeKey = tuple[int, int]


def _vector3(value: Sequence[float]) -> Vector3:
    if len(value) != 3:
        raise ValueError("MNMesh points must contain exactly three values")
    result = tuple(float(component) for component in value)
    if not all(math.isfinite(component) for component in result):
        raise ValueError("MNMesh points must be finite")
    return result  # type: ignore[return-value]


def _edge_key(start: int, end: int) -> EdgeKey:
    """Return an undirected edge key without allocating a ``frozenset``.

    Edit Poly replay repeatedly indexes every edge while validating and
    applying topology operations.  A canonical two-int tuple has identical
    equality semantics for a non-degenerate undirected edge, but is much
    cheaper to construct and hash than a fresh ``frozenset``.
    """

    if start == end:
        raise ValueError("MNMesh edges cannot be degenerate")
    return (start, end) if start < end else (end, start)


def _first_seen_edges(faces: Iterable[Face]) -> list[Edge]:
    """Build the edge order used by a freshly-created MAX MNMesh Box.

    MNMesh retains explicit edge arrays after this initial construction.  This
    helper must therefore only be used for a new state (or an external fixture
    that supplies no authoritative edge order), never between operations.
    """
    edges: list[Edge] = []
    seen: set[EdgeKey] = set()
    for face in faces:
        for start, end in zip(face, face[1:] + face[:1]):
            key = _edge_key(start, end)
            if key in seen:
                continue
            seen.add(key)
            edges.append((start, end))
    return edges


def _append_missing_edges(existing: Sequence[Edge],
                          faces: Iterable[Face]) -> list[Edge]:
    """Retain every existing edge index and append newly-created edges.

    New edge indices follow their first directed use in the resulting ordered
    face array.  The Vivaldi Attach operand proves that this is the undirected
    edge-index order used when MAX serializes/rebuilds its MN edge table.
    """
    edges = list(existing)
    seen = {_edge_key(*edge) for edge in edges}
    for face in faces:
        for start, end in zip(face, face[1:] + face[:1]):
            key = _edge_key(start, end)
            if key in seen:
                continue
            seen.add(key)
            edges.append((start, end))
    return edges


def _clean_face_loop(indices: Iterable[int]) -> Face:
    """Remove adjacent duplicates without rotating the circular face start."""
    result: list[int] = []
    for index in indices:
        value = int(index)
        if not result or result[-1] != value:
            result.append(value)
    if len(result) > 1 and result[0] == result[-1]:
        result.pop()
    return tuple(result)


def _face_normal(vertices: Sequence[Vector3], face: Face) -> Vector3:
    """Return a normalized Newell normal for one ordered polygon."""
    x = y = z = 0.0
    for index, current_index in enumerate(face):
        following_index = face[(index + 1) % len(face)]
        current = vertices[current_index]
        following = vertices[following_index]
        x += (current[1] - following[1]) * (current[2] + following[2])
        y += (current[2] - following[2]) * (current[0] + following[0])
        z += (current[0] - following[0]) * (current[1] + following[1])
    length = math.sqrt(x * x + y * y + z * z)
    if length <= 1.0e-12:
        raise ValueError("Extrude Face selection contains a degenerate face")
    return (x / length, y / length, z / length)


def _normalize(vector: Vector3) -> Vector3:
    length = math.sqrt(sum(float(value) * float(value) for value in vector))
    if length <= 1.0e-12:
        raise ValueError("polygon edge is degenerate")
    return tuple(float(value) / length for value in vector)


def _cross(first: Vector3, second: Vector3) -> Vector3:
    return (
        first[1] * second[2] - first[2] * second[1],
        first[2] * second[0] - first[0] * second[2],
        first[0] * second[1] - first[1] * second[0],
    )


def _bridge_ring_smoothing_groups(
        vertices: Sequence[Vector3], faces: Sequence[Face],
        smooth_threshold: float) -> list[int]:
    """Assign MAX-style smoothing bits around one polygon bridge ring.

    Edit Poly's Bridge operation auto-smooths the newly-created columns with
    ``Bridge_Smoothing_Threshold``.  MAX reuses a small set of smoothing bits
    for non-adjacent hard columns (a four-sided bridge therefore commonly
    becomes ``1, 2, 1, 2``).  A cyclic component graph reproduces that result
    without leaking the temporary cap faces' group-zero masks into the new
    bridge geometry.
    """

    if not faces:
        return []
    threshold = float(smooth_threshold)
    if not math.isfinite(threshold):
        raise ValueError("Bridge Polygon smooth threshold must be finite")
    threshold = max(0.0, min(math.pi, threshold))
    normals = [_face_normal(vertices, face) for face in faces]
    count = len(faces)
    parent = list(range(count))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first: int, second: int) -> None:
        first = find(first)
        second = find(second)
        if first != second:
            parent[second] = first

    cosine = math.cos(threshold)
    for index, normal in enumerate(normals):
        following = (index + 1) % count
        dot = sum(
            normal[axis] * normals[following][axis]
            for axis in range(3))
        if dot >= cosine - 1.0e-7:
            union(index, following)

    roots = [find(index) for index in range(count)]
    adjacency: dict[int, set[int]] = {
        root: set() for root in dict.fromkeys(roots)
    }
    for index, root in enumerate(roots):
        following = roots[(index + 1) % count]
        if root != following:
            adjacency[root].add(following)
            adjacency[following].add(root)

    colours: dict[int, int] = {}
    for root in dict.fromkeys(roots):
        used = {
            colours[neighbour]
            for neighbour in adjacency[root]
            if neighbour in colours
        }
        colour = 0
        while colour in used:
            colour += 1
        colours[root] = colour
    return [1 << colours[root] for root in roots]


@dataclass(frozen=True)
class MNMapChannel:
    """One decoded MNMap channel owned by an Attach operand."""

    vertices: tuple[Vector3, ...]
    faces: tuple[Face, ...]


@dataclass(frozen=True)
class MNMeshOperand:
    """Self-contained MNMesh stored below Attach operation ``0x0E00``."""

    vertices: tuple[Vector3, ...]
    faces: tuple[Face, ...]
    edges: tuple[Edge, ...]
    vertex_flags: tuple[int, ...] = ()
    edge_flags: tuple[int, ...] = ()
    face_flags: tuple[int, ...] = ()
    material_ids: tuple[int, ...] = ()
    smoothing_groups: tuple[int, ...] = ()
    map_channels: Mapping[int, MNMapChannel] = field(default_factory=dict)
    # Per-face local-corner pairs from MNFace flag 0x20.  These are display /
    # render diagonals, not logical MNEdges, and therefore remain side-band
    # data until the completed state is emitted to Blender.
    face_diagonals: tuple[tuple[int, ...], ...] = ()

    def validate(self) -> None:
        vertex_count = len(self.vertices)
        if not self.vertices or not self.faces:
            raise ValueError("Attach operand cannot be empty")
        if self.vertex_flags and len(self.vertex_flags) != vertex_count:
            raise ValueError("Attach vertex-flag count is inconsistent")
        if self.edge_flags and len(self.edge_flags) != len(self.edges):
            raise ValueError("Attach edge-flag count is inconsistent")
        if self.face_flags and len(self.face_flags) != len(self.faces):
            raise ValueError("Attach face-flag count is inconsistent")
        if self.material_ids and len(self.material_ids) != len(self.faces):
            raise ValueError("Attach material-id count is inconsistent")
        if (self.smoothing_groups and
                len(self.smoothing_groups) != len(self.faces)):
            raise ValueError("Attach smoothing-group count is inconsistent")
        if self.face_diagonals and len(self.face_diagonals) != len(self.faces):
            raise ValueError("Attach face-diagonal count is inconsistent")
        for face, diagonals in zip(
                self.faces,
                self.face_diagonals or ((),) * len(self.faces)):
            if not diagonals:
                continue
            if (len(face) < 4 or
                    len(diagonals) != 2 * (len(face) - 3) or
                    any(value < 0 or value >= len(face)
                        for value in diagonals)):
                raise ValueError("Attach MNFace diagonal table is invalid")

        face_keys: set[EdgeKey] = set()
        for face in self.faces:
            if len(face) < 3 or len(set(face)) != len(face):
                raise ValueError("Attach operand contains an invalid face")
            if any(index < 0 or index >= vertex_count for index in face):
                raise ValueError("Attach face vertex index is out of range")
            for start, end in zip(face, face[1:] + face[:1]):
                face_keys.add(_edge_key(start, end))
        edge_keys: set[EdgeKey] = set()
        for start, end in self.edges:
            if (start < 0 or end < 0 or
                    start >= vertex_count or end >= vertex_count):
                raise ValueError("Attach edge vertex index is out of range")
            key = _edge_key(start, end)
            if key in edge_keys:
                raise ValueError("Attach operand contains duplicate edges")
            edge_keys.add(key)
        if face_keys != edge_keys:
            raise ValueError("Attach edge array differs from its face loops")

        for channel, mapping in self.map_channels.items():
            if channel < 0:
                raise ValueError("MNMap channel id cannot be negative")
            if len(mapping.faces) != len(self.faces):
                raise ValueError("MNMap face count differs from geometry")
            for geometry_face, map_face in zip(self.faces, mapping.faces):
                if len(map_face) != len(geometry_face):
                    raise ValueError("MNMap face degree differs from geometry")
                if any(index < 0 or index >= len(mapping.vertices)
                       for index in map_face):
                    raise ValueError("MNMap vertex index is out of range")


def _decode_vertex_chunk(data: bytes) -> tuple[
        tuple[Vector3, ...], tuple[int, ...]]:
    if len(data) < 4:
        raise ValueError("MNMesh 0x0100 vertex chunk is truncated")
    count, = struct.unpack_from("<I", data)
    if len(data) != 4 + count * 16:
        raise ValueError("MNMesh 0x0100 vertex chunk has invalid size")
    vertices = []
    flags = []
    offset = 4
    for _index in range(count):
        flag, x, y, z = struct.unpack_from("<I3f", data, offset)
        offset += 16
        flags.append(flag)
        vertices.append(_vector3((x, y, z)))
    return tuple(vertices), tuple(flags)


def _decode_edge_chunk(data: bytes) -> tuple[
        tuple[Edge, ...], tuple[int, ...]]:
    if len(data) < 4:
        raise ValueError("MNMesh 0x010A edge chunk is truncated")
    count, = struct.unpack_from("<I", data)
    if len(data) != 4 + count * 12:
        raise ValueError("MNMesh 0x010A edge chunk has invalid size")
    edges = []
    flags = []
    offset = 4
    for _index in range(count):
        flag, start, end = struct.unpack_from("<I2I", data, offset)
        offset += 12
        flags.append(flag)
        edges.append((start, end))
    return tuple(edges), tuple(flags)


def _decode_face_chunk(data: bytes) -> tuple[
        tuple[Face, ...], tuple[int, ...], tuple[int, ...],
        tuple[tuple[int, ...], ...]]:
    if len(data) < 4:
        raise ValueError("MNMesh 0x011A face chunk is truncated")
    face_count, = struct.unpack_from("<I", data)
    offset = 4
    faces = []
    flags = []
    material_ids = []
    face_diagonals = []

    def require(size: int) -> None:
        if offset + size > len(data):
            raise ValueError("MNMesh 0x011A face record is truncated")

    for _face_index in range(face_count):
        require(4)
        degree, = struct.unpack_from("<I", data, offset)
        offset += 4
        if degree < 3:
            raise ValueError("MNMesh 0x011A face degree is invalid")
        require(degree * 4 + 2)
        face = struct.unpack_from("<%dI" % degree, data, offset)
        offset += degree * 4
        flag, = struct.unpack_from("<H", data, offset)
        offset += 2
        if flag & 0x01:
            require(4)
            offset += 4
        material_id = 0
        if flag & 0x08:
            require(2)
            material_id, = struct.unpack_from("<H", data, offset)
            offset += 2
        if flag & 0x10:
            require(4)
            offset += 4
        diagonals = ()
        if flag & 0x20:
            extra_size = 8 * (degree - 3)
            require(extra_size)
            diagonals = struct.unpack_from(
                "<%dI" % (2 * (degree - 3)), data, offset)
            offset += extra_size
        faces.append(tuple(face))
        flags.append(flag)
        material_ids.append(material_id)
        face_diagonals.append(tuple(diagonals))
    if offset != len(data):
        raise ValueError("MNMesh 0x011A face chunk has trailing data")
    return (tuple(faces), tuple(flags), tuple(material_ids),
            tuple(face_diagonals))


def _decode_map_vertices(data: bytes) -> tuple[Vector3, ...]:
    if len(data) < 4:
        raise ValueError("MNMesh 0x0128 map-vertex chunk is truncated")
    count, = struct.unpack_from("<I", data)
    if len(data) != 4 + count * 12:
        raise ValueError("MNMesh 0x0128 map-vertex chunk has invalid size")
    values = struct.unpack_from("<%df" % (count * 3), data, 4)
    return tuple(_vector3(values[index:index + 3])
                 for index in range(0, len(values), 3))


def _decode_map_faces(data: bytes) -> tuple[Face, ...]:
    faces = []
    offset = 0
    while offset < len(data):
        if offset + 4 > len(data):
            raise ValueError("MNMesh 0x012B map-face chunk is truncated")
        degree, = struct.unpack_from("<I", data, offset)
        offset += 4
        size = degree * 4
        if degree < 3 or offset + size > len(data):
            raise ValueError("MNMesh 0x012B map-face record is invalid")
        faces.append(tuple(struct.unpack_from(
            "<%dI" % degree, data, offset)))
        offset += size
    return tuple(faces)


def saved_mnface_triangle_corners(
        degree: int, diagonals: Sequence[int]) -> tuple[Face, ...] | None:
    """Decode MAX's saved MNFace diagonals into local-corner triangles.

    ``conversion_backend`` must also support the legacy static emission call
    made by :mod:`import_max`, so the pure replay layer owns this small graph
    decoder instead of reaching back into the parser module.  The algorithm
    mirrors MAX's boundary-plus-diagonal topology validation and rejects an
    incomplete, duplicate or non-triangulating table rather than guessing.
    """

    degree = int(degree)
    if degree < 4:
        return None
    try:
        diagonal_values = tuple(int(value) for value in diagonals)
    except (TypeError, ValueError, OverflowError):
        return None
    if len(diagonal_values) != 2 * (degree - 3):
        return None
    if degree == 4:
        start, end = diagonal_values
        if start > end:
            start, end = end, start
        if start == 0 and end == 2:
            return ((0, 1, 2), (0, 2, 3))
        if start == 1 and end == 3:
            return ((0, 1, 3), (1, 2, 3))
        return None

    boundary = {
        frozenset((index, (index + 1) % degree))
        for index in range(degree)
    }
    diagonal_edges = []
    for offset in range(0, len(diagonal_values), 2):
        start, end = diagonal_values[offset:offset + 2]
        edge = frozenset((start, end))
        if (start < 0 or start >= degree or end < 0 or end >= degree or
                start == end or edge in boundary or edge in diagonal_edges):
            return None
        diagonal_edges.append(edge)

    edges = boundary | set(diagonal_edges)
    adjacency = [set() for _index in range(degree)]
    for edge in edges:
        start, end = tuple(edge)
        adjacency[start].add(end)
        adjacency[end].add(start)

    triangles = set()
    for start in range(degree):
        for end in adjacency[start]:
            if end <= start:
                continue
            for third in adjacency[start] & adjacency[end]:
                if third > end:
                    triangles.add((start, end, third))
    if len(triangles) != degree - 2:
        return None

    uses = {edge: 0 for edge in edges}
    for triangle in triangles:
        for start, end in (
                (triangle[0], triangle[1]),
                (triangle[1], triangle[2]),
                (triangle[2], triangle[0])):
            edge = frozenset((start, end))
            if edge not in uses:
                return None
            uses[edge] += 1
    if (any(uses[edge] != 1 for edge in boundary) or
            any(uses[edge] != 2 for edge in diagonal_edges)):
        return None
    return tuple(sorted(triangles))


def decode_attach_operand(
        vertex_chunk: bytes, edge_chunk: bytes, face_chunk: bytes, *,
        map_chunks: Sequence[tuple[int, bytes, bytes]] = (),
        smoothing_groups: Sequence[int] = ()) -> MNMeshOperand:
    """Decode the geometry leaves below an Attach ``0x0E00`` container.

    The caller only supplies raw leaf payloads, so this helper has no Blender,
    ``bpy`` or MAX-file parser dependency.  ``map_chunks`` contains tuples of
    ``(channel_id, 0x0128 payload, 0x012B payload)``; the surrounding backend
    remains responsible for locating those child chunks in an operation.
    """
    vertices, vertex_flags = _decode_vertex_chunk(bytes(vertex_chunk))
    edges, edge_flags = _decode_edge_chunk(bytes(edge_chunk))
    (faces, face_flags, material_ids,
     face_diagonals) = _decode_face_chunk(bytes(face_chunk))
    maps = {}
    for channel, map_vertices, map_faces in map_chunks:
        channel = int(channel)
        if channel in maps:
            raise ValueError("Attach operand repeats MNMap channel %d" % channel)
        maps[channel] = MNMapChannel(
            vertices=_decode_map_vertices(bytes(map_vertices)),
            faces=_decode_map_faces(bytes(map_faces)),
        )
    operand = MNMeshOperand(
        vertices=vertices,
        faces=faces,
        edges=edges,
        vertex_flags=vertex_flags,
        edge_flags=edge_flags,
        face_flags=face_flags,
        material_ids=material_ids,
        smoothing_groups=tuple(int(value) for value in smoothing_groups),
        map_channels=maps,
        face_diagonals=face_diagonals,
    )
    operand.validate()
    return operand


@dataclass(frozen=True)
class ConnectResult:
    """Index provenance produced by one Connect Edge operation."""

    selected_edges: tuple[int, ...]
    new_vertices_by_edge: dict[int, tuple[int, ...]]
    affected_faces: tuple[int, ...]
    appended_edge_indices: tuple[int, ...]


@dataclass(frozen=True)
class ExtrudeFaceClusterResult:
    """Component provenance for one independently extruded face cluster."""

    source_faces: tuple[int, ...]
    new_vertices_by_source: Mapping[int, int]
    appended_side_faces: tuple[int, ...]


@dataclass(frozen=True)
class ExtrudeFaceResult:
    """Index provenance produced by an Extrude Face operation."""

    selected_faces: tuple[int, ...]
    mode: str
    clusters: tuple[ExtrudeFaceClusterResult, ...]
    appended_edge_indices: tuple[int, ...]


@dataclass(frozen=True)
class AttachResult:
    """Offsets needed to merge separately decoded map/flag channels."""

    vertex_offset: int
    edge_offset: int
    face_offset: int
    appended_vertices: tuple[int, ...]
    appended_edges: tuple[int, ...]
    appended_faces: tuple[int, ...]
    map_channels: Mapping[int, MNMapChannel]


@dataclass(frozen=True)
class DeleteFaceResult:
    """Index provenance produced by a compacting Delete Face operation."""

    selected_faces: tuple[int, ...]
    removed_vertices: tuple[int, ...]
    old_to_new_vertices: Mapping[int, int]


@dataclass(frozen=True)
class DeleteVertexResult:
    """Component provenance produced by a compacting Delete Vertex."""

    selected_vertices: tuple[int, ...]
    removed_vertices: tuple[int, ...]
    removed_faces: tuple[int, ...]
    old_to_new_vertices: Mapping[int, int]


@dataclass(frozen=True)
class RemoveEdgeResult:
    """Face/edge provenance produced by an Edit Poly Remove Edge pass."""

    selected_edges: tuple[int, ...]
    removed_edges: tuple[int, ...]
    removed_faces: tuple[int, ...]


@dataclass(frozen=True)
class CloneFaceResult:
    """Component slots appended by one disconnected Clone Face operation."""

    selected_faces: tuple[int, ...]
    appended_vertices: tuple[int, ...]
    appended_faces: tuple[int, ...]


@dataclass(frozen=True)
class CloneEdgeResult:
    """Component slots appended by one connected Clone Edge extrusion."""

    selected_edges: tuple[int, ...]
    appended_vertices: tuple[int, ...]
    appended_edges: tuple[int, ...]
    appended_faces: tuple[int, ...]


@dataclass(frozen=True)
class CapHolesResult:
    """Face slots appended while closing selected boundary loops."""

    selected_edges: tuple[int, ...]
    appended_faces: tuple[int, ...]


@dataclass(frozen=True)
class BridgePolygonsResult:
    """Topology provenance for a one-segment polygon bridge."""

    selected_faces: tuple[int, int]
    appended_faces: tuple[int, ...]
    appended_edges: tuple[int, ...]


@dataclass(frozen=True)
class SliceResult:
    """Component slots created by a non-splitting polygon-plane slice."""

    appended_vertices: tuple[int, ...]
    split_faces: tuple[int, ...]
    appended_faces: tuple[int, ...]
    appended_edges: tuple[int, ...]


@dataclass(frozen=True)
class WeldVertexResult:
    """Index provenance produced by one committed Weld Vertex operation."""

    selected_vertices: tuple[int, ...]
    surviving_vertex: int | None
    removed_vertices: tuple[int, ...]
    removed_faces: tuple[int, ...]
    welded_pairs: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class FlipElementResult:
    """Faces reversed by a Flip Element operation."""

    selected_faces: tuple[int, ...]
    flipped_faces: tuple[int, ...]


@dataclass
class MNMeshState:
    """Polygon mesh whose component arrays retain MAX-style stable indices."""

    vertices: list[Vector3]
    faces: list[Face]
    edges: list[Edge] | None = None
    material_ids: list[int] = field(default_factory=list)
    smoothing_groups: list[int] = field(default_factory=list)
    map_channels: dict[int, MNMapChannel] = field(default_factory=dict)
    # Optional authored MNFace triangulation, aligned one-to-one with
    # ``faces``.  Empty tuples mean that Blender may keep/tessellate the
    # logical polygon normally.  Topology-changing replay operations clear
    # this side-band table unless they explicitly preserve its provenance.
    face_diagonals: list[tuple[int, ...]] = field(default_factory=list)
    # Raw MAX MNVert slot -> compact live-vertex index. Deleted MNVert slots
    # remain in committed point-delta arrays even though Blender cannot emit
    # them as loose vertices.
    vertex_slot_map: tuple[int, ...] = ()
    # Raw MAX MNEdge slot -> emitted compact edge index.  A value of -1 is a
    # deleted/unavailable source slot.  Blender-only triangulation diagonals
    # deliberately have no raw slot.
    edge_slot_map: tuple[int, ...] = ()
    # Raw MAX MNFace slot -> emitted compact polygon index.  Operations such
    # as edge-mode Tessellate retain dead source face slots before appending
    # their replacement polygons, so the following BitArray must address the
    # raw domain rather than Blender's compact live-face array.
    face_slot_map: tuple[int, ...] = ()
    # MAX MNMesh can retain parallel MNEdge slots whose endpoint pair is
    # identical.  Blender's Mesh datablock necessarily merges those edges,
    # but TurboSmooth treats the slots as separate subdivision boundaries.
    # Keep this optional source-only multigraph beside the ordinary Blender
    # edge domain so the first Catmull-Clark step can be evaluated exactly.
    # ``None`` entries represent dead/unavailable raw MNEdge slots.
    subdivision_edges: tuple[Edge | None, ...] = ()
    # Per face, one raw MNEdge slot for every boundary corner (the edge from
    # that corner to the next).  This table is only present together with
    # ``subdivision_edges`` and deliberately disappears after the first
    # subdivision step.
    subdivision_face_edges: tuple[tuple[int, ...], ...] = ()

    def __post_init__(self) -> None:
        self.vertices = [_vector3(vertex) for vertex in self.vertices]
        self.faces = [tuple(int(index) for index in face)
                      for face in self.faces]
        if self.edges is None:
            self.edges = _first_seen_edges(self.faces)
        else:
            self.edges = [tuple(int(index) for index in edge)
                          for edge in self.edges]
        if not self.material_ids:
            self.material_ids = [0] * len(self.faces)
        if not self.smoothing_groups:
            self.smoothing_groups = [0] * len(self.faces)
        if self.face_diagonals:
            self.face_diagonals = [
                tuple(int(value) for value in diagonals)
                for diagonals in self.face_diagonals
            ]
        normalized_maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            channel_id = int(channel)
            if channel_id in normalized_maps:
                raise ValueError(
                    "MNMesh state repeats map channel %d" % channel_id)
            if not isinstance(mapping, MNMapChannel):
                raise TypeError(
                    "MNMesh state map channels must contain MNMapChannel")
            normalized_maps[channel_id] = MNMapChannel(
                vertices=tuple(_vector3(vertex)
                               for vertex in mapping.vertices),
                faces=tuple(
                    tuple(int(index) for index in face)
                    for face in mapping.faces),
            )
        self.map_channels = normalized_maps
        self.vertex_slot_map = tuple(
            int(index) for index in self.vertex_slot_map)
        self.edge_slot_map = tuple(
            int(index) for index in self.edge_slot_map)
        self.face_slot_map = tuple(
            int(index) for index in self.face_slot_map)
        self.subdivision_edges = tuple(
            None if edge is None else tuple(int(index) for index in edge)
            for edge in self.subdivision_edges)
        self.subdivision_face_edges = tuple(
            tuple(int(index) for index in face_edges)
            for face_edges in self.subdivision_face_edges)
        self.validate()

    @classmethod
    def max_box(cls, minimum: Sequence[float],
                maximum: Sequence[float]) -> "MNMeshState":
        """Create the same component order as a one-segment MAX Box."""
        lower = _vector3(minimum)
        upper = _vector3(maximum)
        if any(upper[axis] <= lower[axis] for axis in range(3)):
            raise ValueError("MAX Box bounds must have positive extent")
        x0, y0, z0 = lower
        x1, y1, z1 = upper
        vertices = [
            (x0, y0, z0), (x1, y0, z0),
            (x0, y1, z0), (x1, y1, z0),
            (x0, y0, z1), (x1, y0, z1),
            (x0, y1, z1), (x1, y1, z1),
        ]
        faces = [
            (0, 2, 3, 1), (4, 5, 7, 6),
            (0, 1, 5, 4), (1, 3, 7, 5),
            (3, 2, 6, 7), (2, 0, 4, 6),
        ]
        return cls(vertices=vertices, faces=faces)

    @property
    def triangle_count(self) -> int:
        return sum(len(face) - 2 for face in self.faces)

    def copy(self) -> "MNMeshState":
        return MNMeshState(
            vertices=list(self.vertices),
            faces=list(self.faces),
            edges=list(self.edges or ()),
            material_ids=list(self.material_ids),
            smoothing_groups=list(self.smoothing_groups),
            map_channels={
                channel: MNMapChannel(
                    vertices=tuple(mapping.vertices),
                    faces=tuple(tuple(face) for face in mapping.faces),
                )
                for channel, mapping in self.map_channels.items()
            },
            vertex_slot_map=self.vertex_slot_map,
            edge_slot_map=self.edge_slot_map,
            face_slot_map=self.face_slot_map,
            face_diagonals=list(self.face_diagonals),
            subdivision_edges=self.subdivision_edges,
            subdivision_face_edges=self.subdivision_face_edges,
        )

    def validate(self) -> None:
        vertex_count = len(self.vertices)
        if self.vertex_slot_map:
            live_slots = sorted(
                index for index in self.vertex_slot_map if index >= 0)
            if live_slots != list(range(vertex_count)):
                raise ValueError(
                    "MNVert slot map does not cover every live vertex once")
        if self.edge_slot_map:
            live_edges = [
                index for index in self.edge_slot_map if index >= 0]
            if (len(live_edges) != len(set(live_edges)) or
                    any(index >= len(self.edges or ())
                        for index in live_edges)):
                raise ValueError(
                    "MNEdge slot map contains duplicate or invalid edges")
        if self.face_slot_map:
            live_faces = [
                index for index in self.face_slot_map if index >= 0]
            if (len(live_faces) != len(set(live_faces)) or
                    sorted(live_faces) != list(range(len(self.faces)))):
                raise ValueError(
                    "MNFace slot map does not cover every live face once")
        if bool(self.subdivision_edges) != bool(self.subdivision_face_edges):
            raise ValueError(
                "MNMesh subdivision edge tables must be supplied together")
        if self.subdivision_face_edges:
            if len(self.subdivision_face_edges) != len(self.faces):
                raise ValueError(
                    "subdivision face-edge count differs from geometry")
            raw_edge_count = len(self.subdivision_edges)
            raw_edge_uses = [0] * raw_edge_count
            for face, face_edges in zip(
                    self.faces, self.subdivision_face_edges):
                if len(face_edges) != len(face):
                    raise ValueError(
                        "subdivision face-edge degree differs from geometry")
                for corner, raw_edge_index in enumerate(face_edges):
                    if not 0 <= raw_edge_index < raw_edge_count:
                        raise ValueError(
                            "subdivision face edge is out of range")
                    raw_edge = self.subdivision_edges[raw_edge_index]
                    if raw_edge is None:
                        raise ValueError(
                            "subdivision face references a dead edge")
                    expected = _edge_key(
                        face[corner], face[(corner + 1) % len(face)])
                    if _edge_key(*raw_edge) != expected:
                        raise ValueError(
                            "subdivision face edge has different endpoints")
                    raw_edge_uses[raw_edge_index] += 1
            for raw_edge, uses in zip(
                    self.subdivision_edges, raw_edge_uses):
                if raw_edge is not None and uses == 0:
                    raise ValueError(
                        "live subdivision edge is not referenced by a face")
        if len(self.material_ids) != len(self.faces):
            raise ValueError("material-id count does not match face count")
        if len(self.smoothing_groups) != len(self.faces):
            raise ValueError("smoothing-group count does not match face count")
        if self.face_diagonals and len(self.face_diagonals) != len(self.faces):
            raise ValueError("face-diagonal count does not match face count")
        for face, diagonals in zip(
                self.faces,
                self.face_diagonals or [()] * len(self.faces)):
            if not diagonals:
                continue
            if (len(face) < 4 or
                    len(diagonals) != 2 * (len(face) - 3) or
                    any(value < 0 or value >= len(face)
                        for value in diagonals)):
                raise ValueError("MNFace diagonal table is invalid")

        for channel, mapping in self.map_channels.items():
            if channel < 0:
                raise ValueError("MNMap channel id cannot be negative")
            if len(mapping.faces) != len(self.faces):
                raise ValueError("MNMap face count differs from geometry")
            for geometry_face, map_face in zip(self.faces, mapping.faces):
                if len(map_face) != len(geometry_face):
                    raise ValueError(
                        "MNMap face degree differs from geometry")
                if any(index < 0 or index >= len(mapping.vertices)
                       for index in map_face):
                    raise ValueError("MNMap vertex index is out of range")

        face_edge_keys: set[EdgeKey] = set()
        for face in self.faces:
            if len(face) < 3:
                raise ValueError("MNMesh faces must contain at least 3 vertices")
            if len(set(face)) != len(face):
                raise ValueError("MNMesh faces cannot repeat a vertex")
            if any(index < 0 or index >= vertex_count for index in face):
                raise ValueError("MNMesh face vertex index is out of range")
            for start, end in zip(face, face[1:] + face[:1]):
                face_edge_keys.add(_edge_key(start, end))

        explicit_keys: set[EdgeKey] = set()
        assert self.edges is not None
        for start, end in self.edges:
            if (start < 0 or end < 0 or
                    start >= vertex_count or end >= vertex_count):
                raise ValueError("MNMesh edge vertex index is out of range")
            key = _edge_key(start, end)
            if key in explicit_keys:
                raise ValueError("MNMesh explicit edge array contains duplicates")
            explicit_keys.add(key)
        if explicit_keys != face_edge_keys:
            missing = len(face_edge_keys - explicit_keys)
            extra = len(explicit_keys - face_edge_keys)
            raise ValueError(
                "explicit edge array differs from faces "
                "(%d missing, %d extra)" % (missing, extra))

    def apply_point_deltas(self,
                           deltas: Sequence[Sequence[float]]) -> None:
        """Apply a serialized Edit Poly ``0x12C4`` delta array exactly."""
        if len(deltas) != len(self.vertices):
            if len(deltas) == len(self.vertex_slot_map):
                compact: list[Sequence[float] | None] = [
                    None] * len(self.vertices)
                for source_slot, compact_index in enumerate(
                        self.vertex_slot_map):
                    if compact_index >= 0:
                        compact[compact_index] = deltas[source_slot]
                if all(delta is not None for delta in compact):
                    deltas = [delta for delta in compact if delta is not None]
                else:
                    raise ValueError(
                        "point delta slot map is incomplete")
            elif (bool(getattr(
                    self, "_mnmesh_allow_sparse_point_deltas", False)) and
                    len(deltas) < len(self.vertices)):
                # Some committed MNMesh operations retain live topology
                # vertices beyond the serialized LocalPolyOpData domain.
                # Structural profiles opt into this rule only after their
                # exact ordered topology has matched.  MAX leaves those tail
                # vertices unchanged, so their omitted deltas are zero.
                deltas = list(deltas) + [
                    (0.0, 0.0, 0.0)
                    for _index in range(len(self.vertices) - len(deltas))
                ]
            else:
                raise ValueError(
                    "point delta count %d does not match %d vertices" %
                    (len(deltas), len(self.vertices)))
        converted = [_vector3(delta) for delta in deltas]
        self.vertices = [
            (point[0] + delta[0],
             point[1] + delta[1],
             point[2] + delta[2])
            for point, delta in zip(self.vertices, converted)
        ]

    def slice_plane(
            self, normal: Sequence[float], offset: float, *,
            threshold: float = 1.0e-6) -> SliceResult:
        """Slice every crossed polygon while retaining MAX component order.

        This implements Edit Poly's ordinary ``Slice`` mode (``split=False``):
        vertices are appended in explicit edge-index order, each original face
        slot retains the side containing its first corner, and the other side
        is appended.  Existing edge slots remain stable; split tails and new
        cut edges are appended afterwards.  Map channels are deliberately
        rejected until their interpolation rule is proven from a fixture.
        """

        if self.map_channels:
            raise ValueError(
                "Slice with explicit MNMap channels is not yet supported")
        axis = _vector3(normal)
        length = math.sqrt(sum(component * component for component in axis))
        if length <= 1.0e-12:
            raise ValueError("Slice plane normal is degenerate")
        axis = tuple(component / length for component in axis)
        offset = float(offset) / length
        threshold = abs(float(threshold))
        if not math.isfinite(offset) or not math.isfinite(threshold):
            raise ValueError("Slice plane contains a non-finite value")

        distances = [
            sum(point[index] * axis[index] for index in range(3)) - offset
            for point in self.vertices
        ]
        old_edges = list(self.edges or ())
        new_vertices = list(self.vertices)
        cut_by_key: dict[EdgeKey, int] = {}
        crossed_edge_indices = []
        for edge_index, (start, end) in enumerate(old_edges):
            first = distances[start]
            second = distances[end]
            if not ((first > threshold and second < -threshold) or
                    (first < -threshold and second > threshold)):
                continue
            denominator = first - second
            if abs(denominator) <= 1.0e-20:
                continue
            factor = first / denominator
            point_a = self.vertices[start]
            point_b = self.vertices[end]
            point = tuple(
                point_a[axis_index] +
                (point_b[axis_index] - point_a[axis_index]) * factor
                for axis_index in range(3)
            )
            cut_index = len(new_vertices)
            new_vertices.append(_vector3(point))
            cut_by_key[_edge_key(start, end)] = cut_index
            crossed_edge_indices.append(edge_index)

        if not crossed_edge_indices:
            return SliceResult((), (), (), ())

        new_faces = list(self.faces)
        new_material_ids = list(self.material_ids)
        new_smoothing_groups = list(self.smoothing_groups)
        split_faces = []
        appended_faces = []

        def clipped_loop(face: Face, keep_positive: bool) -> Face:
            result = []
            for start, end in zip(face, face[1:] + face[:1]):
                start_distance = distances[start]
                start_inside = (
                    start_distance >= -threshold if keep_positive else
                    start_distance <= threshold)
                if start_inside:
                    result.append(start)
                cut_index = cut_by_key.get(_edge_key(start, end))
                if cut_index is not None:
                    result.append(cut_index)
            return _clean_face_loop(result)

        for face_index, face in enumerate(self.faces):
            crossing_count = sum(
                _edge_key(start, end) in cut_by_key
                for start, end in zip(face, face[1:] + face[:1])
            )
            if crossing_count == 0:
                continue
            if crossing_count != 2:
                raise ValueError(
                    "Slice currently requires two crossings per polygon")
            positive = clipped_loop(face, True)
            negative = clipped_loop(face, False)
            if (len(positive) < 3 or len(negative) < 3 or
                    len(set(positive)) != len(positive) or
                    len(set(negative)) != len(negative)):
                raise ValueError("Slice produced a degenerate polygon")
            first_positive = distances[face[0]] >= -threshold
            retained, appended = (
                (positive, negative) if first_positive else
                (negative, positive))
            new_faces[face_index] = retained
            new_faces.append(appended)
            new_material_ids.append(self.material_ids[face_index])
            new_smoothing_groups.append(self.smoothing_groups[face_index])
            split_faces.append(face_index)
            appended_faces.append(len(new_faces) - 1)

        if not split_faces:
            raise ValueError("Slice crossed edges but no polygons")

        # A crossed edge's original component slot becomes its first segment.
        # The remaining segment then follows the old edge table, matching the
        # append-only MNMesh contract used by later point-delta arrays.
        new_edges = list(old_edges)
        split_tail_edges = []
        for edge_index in crossed_edge_indices:
            start, end = old_edges[edge_index]
            cut_index = cut_by_key[_edge_key(start, end)]
            new_edges[edge_index] = (start, cut_index)
            split_tail_edges.append((cut_index, end))
        new_edges.extend(split_tail_edges)
        appended_edge_start = len(new_edges)
        new_edges = _append_missing_edges(new_edges, new_faces)

        candidate = MNMeshState(
            vertices=new_vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        vertex_start = len(self.vertices) - len(crossed_edge_indices)
        return SliceResult(
            appended_vertices=tuple(range(vertex_start, len(self.vertices))),
            split_faces=tuple(split_faces),
            appended_faces=tuple(appended_faces),
            appended_edges=tuple(range(appended_edge_start, len(new_edges))),
        )

    def clone_faces(
            self, selected_face_indices: Sequence[int]) -> CloneFaceResult:
        """Append a disconnected copy using MAX's stable component order."""

        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Clone Face selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Clone Face selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Clone Face index is out of range")

        # MNMesh appends cloned vertices in first-use order while walking the
        # selected faces, not in ascending source-index order.  The distinction
        # is observable by later Edit Poly point-delta arrays, whose slots must
        # keep matching MAX after Clone Face (for example object ``130282``).
        source_vertices = []
        seen_vertices = set()
        for face_index in selected:
            for vertex_index in self.faces[face_index]:
                if vertex_index not in seen_vertices:
                    seen_vertices.add(vertex_index)
                    source_vertices.append(vertex_index)
        vertex_offset = len(self.vertices)
        old_to_new = {
            old: vertex_offset + index
            for index, old in enumerate(source_vertices)
        }
        appended_faces = [
            tuple(old_to_new[index] for index in self.faces[face_index])
            for face_index in selected
        ]
        face_offset = len(self.faces)

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            source_map_vertices = []
            seen_map_vertices = set()
            for face_index in selected:
                for map_index in mapping.faces[face_index]:
                    if map_index not in seen_map_vertices:
                        seen_map_vertices.add(map_index)
                        source_map_vertices.append(map_index)
            map_offset = len(mapping.vertices)
            map_old_to_new = {
                old: map_offset + index
                for index, old in enumerate(source_map_vertices)
            }
            maps[channel] = MNMapChannel(
                vertices=(
                    tuple(mapping.vertices) +
                    tuple(mapping.vertices[index]
                          for index in source_map_vertices)
                ),
                faces=(
                    tuple(mapping.faces) +
                    tuple(
                        tuple(map_old_to_new[index] for index in
                              mapping.faces[face_index])
                        for face_index in selected
                    )
                ),
            )

        edges = list(self.edges or ())
        edge_keys = {_edge_key(start, end) for start, end in edges}
        for face in appended_faces:
            for start, end in zip(face, face[1:] + face[:1]):
                key = _edge_key(start, end)
                if key not in edge_keys:
                    edge_keys.add(key)
                    edges.append((start, end))

        candidate = MNMeshState(
            vertices=(
                list(self.vertices) +
                [self.vertices[index] for index in source_vertices]
            ),
            faces=list(self.faces) + appended_faces,
            edges=edges,
            material_ids=(
                list(self.material_ids) +
                [self.material_ids[index] for index in selected]
            ),
            smoothing_groups=(
                list(self.smoothing_groups) +
                [self.smoothing_groups[index] for index in selected]
            ),
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return CloneFaceResult(
            selected_faces=selected,
            appended_vertices=tuple(range(
                vertex_offset, vertex_offset + len(source_vertices))),
            appended_faces=tuple(range(
                face_offset, face_offset + len(selected))),
        )

    def tessellate_faces(
            self, selected_face_indices: Sequence[int], *,
            by_face: bool = True, tension: float = 0.0) -> None:
        """Tessellate faces while retaining MAX's raw MNFace domain.

        Face mode inserts one center and fans a polygon.  Edge mode is the
        topological subdivision used by Edit Poly: it appends every MNEdge
        midpoint followed by one center per face, marks the source MNFaces
        dead, and appends one quad per source corner.  Blender stores only the
        live quads, so ``face_slot_map`` keeps the dead source slots available
        to a subsequent serialized MAX BitArray.
        """
        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Tessellate face selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Tessellate face selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Tessellate face index is out of range")
        if not isinstance(by_face, bool):
            raise TypeError("Tessellate mode must be a boolean")
        if not isinstance(tension, (int, float)) or not math.isfinite(tension):
            raise ValueError("Tessellate tension must be finite")

        if not by_face:
            if abs(float(tension)) > 1.0e-7:
                raise ValueError(
                    "Edge Tessellate nonzero tension is not yet verified")
            if selected != tuple(range(len(self.faces))):
                raise ValueError(
                    "Edge Tessellate currently requires every live face")

            old_vertices = list(self.vertices)
            old_faces = list(self.faces)
            old_edges = list(self.edges or ())
            vertices = list(old_vertices)
            edge_points: dict[EdgeKey, int] = {}
            for start, end in old_edges:
                key = _edge_key(start, end)
                edge_points[key] = len(vertices)
                point_a = old_vertices[start]
                point_b = old_vertices[end]
                vertices.append(tuple(
                    (point_a[axis] + point_b[axis]) * 0.5
                    for axis in range(3)))

            centers = []
            for face in old_faces:
                centers.append(len(vertices))
                vertices.append(tuple(
                    sum(old_vertices[index][axis] for index in face) /
                    len(face) for axis in range(3)))

            faces: list[Face] = []
            material_ids: list[int] = []
            smoothing_groups: list[int] = []
            for face_index, face in enumerate(old_faces):
                center = centers[face_index]
                degree = len(face)
                for position, start in enumerate(face):
                    end = face[(position + 1) % degree]
                    following = face[(position + 2) % degree]
                    faces.append((
                        edge_points[_edge_key(start, end)],
                        end,
                        edge_points[_edge_key(end, following)],
                        center,
                    ))
                    material_ids.append(self.material_ids[face_index])
                    smoothing_groups.append(
                        self.smoothing_groups[face_index])

            maps: dict[int, MNMapChannel] = {}
            for channel, mapping in self.map_channels.items():
                map_vertices = list(mapping.vertices)
                map_edge_points: dict[EdgeKey, int] = {}
                for map_face in mapping.faces:
                    for start, end in zip(
                            map_face, map_face[1:] + map_face[:1]):
                        key = _edge_key(start, end)
                        if key in map_edge_points:
                            continue
                        point_a = mapping.vertices[start]
                        point_b = mapping.vertices[end]
                        map_edge_points[key] = len(map_vertices)
                        map_vertices.append(tuple(
                            (point_a[axis] + point_b[axis]) * 0.5
                            for axis in range(3)))
                map_centers = []
                for map_face in mapping.faces:
                    map_centers.append(len(map_vertices))
                    map_vertices.append(tuple(
                        sum(mapping.vertices[index][axis]
                            for index in map_face) / len(map_face)
                        for axis in range(3)))
                map_faces: list[Face] = []
                for face_index, map_face in enumerate(mapping.faces):
                    center = map_centers[face_index]
                    degree = len(map_face)
                    for position, start in enumerate(map_face):
                        end = map_face[(position + 1) % degree]
                        following = map_face[(position + 2) % degree]
                        map_faces.append((
                            map_edge_points[_edge_key(start, end)],
                            end,
                            map_edge_points[_edge_key(end, following)],
                            center,
                        ))
                maps[channel] = MNMapChannel(
                    vertices=tuple(map_vertices), faces=tuple(map_faces))

            raw_face_slots = list(
                self.face_slot_map or tuple(range(len(old_faces))))
            raw_face_slots = [-1] * len(raw_face_slots)
            raw_face_slots.extend(range(len(faces)))
            raw_vertex_slots = list(
                self.vertex_slot_map or tuple(range(len(old_vertices))))
            raw_vertex_slots.extend(range(len(old_vertices), len(vertices)))
            candidate = MNMeshState(
                vertices=vertices,
                faces=faces,
                material_ids=material_ids,
                smoothing_groups=smoothing_groups,
                map_channels=maps,
                vertex_slot_map=tuple(raw_vertex_slots),
                face_slot_map=tuple(raw_face_slots),
            )
            self.vertices = candidate.vertices
            self.vertex_slot_map = candidate.vertex_slot_map
            self.faces = candidate.faces
            self.edges = candidate.edges
            self.edge_slot_map = candidate.edge_slot_map
            self.face_slot_map = candidate.face_slot_map
            self.material_ids = candidate.material_ids
            self.smoothing_groups = candidate.smoothing_groups
            self.map_channels = candidate.map_channels
            self.face_diagonals = candidate.face_diagonals
            return

        vertices = list(self.vertices)
        faces = list(self.faces)
        edges = list(self.edges or ())
        material_ids = list(self.material_ids)
        smoothing_groups = list(self.smoothing_groups)
        map_vertices = {
            channel: list(mapping.vertices)
            for channel, mapping in self.map_channels.items()
        }
        map_faces = {
            channel: list(mapping.faces)
            for channel, mapping in self.map_channels.items()
        }
        for face_index in selected:
            source_face = self.faces[face_index]
            if len(source_face) <= 3:
                continue
            center_index = len(vertices)
            vertices.append(tuple(
                sum(self.vertices[index][axis] for index in source_face) /
                len(source_face) for axis in range(3)))
            triangles = [
                (start, end, center_index)
                for start, end in zip(
                    source_face, source_face[1:] + source_face[:1])
            ]
            faces[face_index] = triangles[0]
            faces.extend(triangles[1:])
            edges.extend((index, center_index) for index in source_face)
            material_ids.extend(
                [self.material_ids[face_index]] * (len(triangles) - 1))
            smoothing_groups.extend(
                [self.smoothing_groups[face_index]] * (len(triangles) - 1))
            for channel, mapping in self.map_channels.items():
                source_map_face = mapping.faces[face_index]
                if len(source_map_face) != len(source_face):
                    raise ValueError(
                        "Tessellate map face degree differs from mesh")
                map_center = len(map_vertices[channel])
                map_vertices[channel].append(tuple(
                    sum(mapping.vertices[index][axis]
                        for index in source_map_face) / len(source_map_face)
                    for axis in range(3)))
                map_triangles = [
                    (start, end, map_center)
                    for start, end in zip(
                        source_map_face,
                        source_map_face[1:] + source_map_face[:1])
                ]
                map_faces[channel][face_index] = map_triangles[0]
                map_faces[channel].extend(map_triangles[1:])
        maps = {
            channel: MNMapChannel(
                vertices=tuple(map_vertices[channel]),
                faces=tuple(map_faces[channel]))
            for channel in self.map_channels
        }
        candidate = MNMeshState(
            vertices=vertices, faces=faces, edges=edges,
            material_ids=material_ids,
            smoothing_groups=smoothing_groups,
            map_channels=maps)
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.face_slot_map = candidate.face_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals

    def clone_edges(
            self, selected_edge_indices: Sequence[int]) -> CloneEdgeResult:
        """Clone a connected edge border using MAX append-only slot order.

        Edit Poly's Shift-drag/Clone Edge duplicates every selected boundary
        vertex, bridges each selected edge with a quad, appends connector
        edges first and the cloned border edges second.  The immediately
        following Transform record then contains one point delta for every
        old and appended vertex.  Preserving this allocation order is what
        makes those saved deltas reusable.
        """

        assert self.edges is not None
        selected = tuple(int(index) for index in selected_edge_indices)
        if not selected:
            raise ValueError("Clone Edge selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Clone Edge selection contains duplicates")
        if any(index < 0 or index >= len(self.edges) for index in selected):
            raise ValueError("Clone Edge index is out of range")

        owners: dict[EdgeKey, list[int]] = {}
        for face_index, face in enumerate(self.faces):
            for start, end in zip(face, face[1:] + face[:1]):
                owners.setdefault(_edge_key(start, end), []).append(face_index)
        seen_vertices = set()
        selected_pairs = []
        for edge_index in selected:
            start, end = self.edges[edge_index]
            key = _edge_key(start, end)
            if len(owners.get(key, ())) != 1:
                raise ValueError(
                    "Clone Edge requires a selected boundary edge loop")
            selected_pairs.append((start, end))
            for vertex in (start, end):
                seen_vertices.add(vertex)
        # Clone Edge allocates new MNVert slots in ascending source-slot
        # order (unlike Clone Face, which uses polygon first-use order).
        source_vertices = sorted(seen_vertices)
        if len(source_vertices) != len(selected_pairs):
            raise ValueError(
                "Clone Edge selection must form one or more closed borders")
        degree = {vertex: 0 for vertex in source_vertices}
        for start, end in selected_pairs:
            degree[start] += 1
            degree[end] += 1
        if any(value != 2 for value in degree.values()):
            raise ValueError("Clone Edge selection is not a closed border")

        vertex_offset = len(self.vertices)
        old_to_new = {
            old: vertex_offset + index
            for index, old in enumerate(source_vertices)
        }
        appended_faces = [
            (start, end, old_to_new[end], old_to_new[start])
            for start, end in selected_pairs
        ]
        face_offset = len(self.faces)

        edge_offset = len(self.edges)
        connector_edges = [
            (source, old_to_new[source]) for source in source_vertices
        ]
        cloned_edges = [
            (old_to_new[start], old_to_new[end])
            for start, end in selected_pairs
        ]
        edges = list(self.edges) + connector_edges + cloned_edges

        materials = list(self.material_ids)
        smoothing = list(self.smoothing_groups)
        owner_faces = []
        for start, end in selected_pairs:
            owner = owners[_edge_key(start, end)][0]
            owner_faces.append(owner)
            materials.append(self.material_ids[owner])
            smoothing.append(self.smoothing_groups[owner])

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            map_vertices = list(mapping.vertices)
            map_faces = list(mapping.faces)
            for (start, end), owner in zip(selected_pairs, owner_faces):
                geometry_face = self.faces[owner]
                map_face = mapping.faces[owner]
                start_corner = geometry_face.index(start)
                end_corner = geometry_face.index(end)
                source_start = map_face[start_corner]
                source_end = map_face[end_corner]
                base = len(map_vertices)
                map_vertices.extend((
                    mapping.vertices[source_start],
                    mapping.vertices[source_end],
                    mapping.vertices[source_end],
                    mapping.vertices[source_start],
                ))
                map_faces.append((base, base + 1, base + 2, base + 3))
            maps[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))

        candidate = MNMeshState(
            vertices=(list(self.vertices) +
                      [self.vertices[index] for index in source_vertices]),
            faces=list(self.faces) + appended_faces,
            edges=edges,
            material_ids=materials,
            smoothing_groups=smoothing,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return CloneEdgeResult(
            selected_edges=selected,
            appended_vertices=tuple(range(
                vertex_offset, vertex_offset + len(source_vertices))),
            appended_edges=tuple(range(edge_offset, len(edges))),
            appended_faces=tuple(range(
                face_offset, face_offset + len(appended_faces))),
        )

    def cap_holes(
            self, selected_edge_indices: Sequence[int]) -> CapHolesResult:
        """Close complete selected boundary loops without renumbering edges.

        Edit Poly's Cap operation addresses the explicit MNMesh edge array.
        Every selected edge must therefore be a current boundary edge and the
        selection must consist of one or more complete, disjoint loops.  Cap
        faces use the direction opposite the incident polygon, which keeps a
        consistently-oriented manifold and preserves all existing component
        slots for later committed operations.
        """

        assert self.edges is not None
        selected = tuple(int(index) for index in selected_edge_indices)
        if not selected:
            raise ValueError("Cap Holes edge selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Cap Holes edge selection contains duplicates")
        if any(index < 0 or index >= len(self.edges) for index in selected):
            raise ValueError("Cap Holes edge index is out of range")

        edge_uses: dict[EdgeKey, list[tuple[int, int, int, int]]] = {}
        for face_index, face in enumerate(self.faces):
            for position, start in enumerate(face):
                end = face[(position + 1) % len(face)]
                edge_uses.setdefault(_edge_key(start, end), []).append(
                    (face_index, position, start, end))

        # Directed cap edges run opposite the one incident geometry face.
        directed: dict[int, tuple[int, int, int, int]] = {}
        outgoing: dict[int, int] = {}
        incoming: dict[int, int] = {}
        for edge_index in selected:
            start, end = self.edges[edge_index]
            uses = edge_uses.get(_edge_key(start, end), ())
            if len(uses) != 1:
                raise ValueError(
                    "Cap Holes selection must contain boundary edges")
            face_index, position, face_start, face_end = uses[0]
            cap_start, cap_end = face_end, face_start
            if cap_start in outgoing or cap_end in incoming:
                raise ValueError(
                    "Cap Holes selection does not form disjoint loops")
            directed[edge_index] = (
                cap_start, cap_end, face_index, position)
            outgoing[cap_start] = edge_index
            incoming[cap_end] = edge_index
        if set(outgoing) != set(incoming):
            raise ValueError("Cap Holes selection contains an open border")

        pending = set(selected)
        loops: list[tuple[tuple[int, ...], tuple[tuple[int, int], ...]]] = []
        for seed in selected:
            if seed not in pending:
                continue
            loop = []
            map_sources = []
            edge_index = seed
            first_vertex = directed[edge_index][0]
            while edge_index in pending:
                pending.remove(edge_index)
                cap_start, cap_end, face_index, position = directed[edge_index]
                loop.append(cap_start)
                # The cap corner is the end of the incident face edge.
                map_sources.append((
                    face_index,
                    (position + 1) % len(self.faces[face_index])))
                if cap_end == first_vertex:
                    break
                next_edge = outgoing.get(cap_end)
                if next_edge is None or next_edge not in pending:
                    raise ValueError(
                        "Cap Holes selection contains an incomplete loop")
                edge_index = next_edge
            if (len(loop) < 3 or cap_end != first_vertex or
                    len(set(loop)) != len(loop)):
                raise ValueError("Cap Holes selection contains an invalid loop")
            loops.append((tuple(loop), tuple(map_sources)))
        if pending:
            raise ValueError("Cap Holes selection could not be traversed")

        old_face_count = len(self.faces)
        faces = list(self.faces)
        materials = list(self.material_ids)
        smoothing = list(self.smoothing_groups)
        maps: dict[int, MNMapChannel] = {}
        for loop, map_sources in loops:
            faces.append(loop)
            incident_faces = [source[0] for source in map_sources]
            materials.append(
                self.material_ids[incident_faces[0]]
                if incident_faces else 0)
            smoothing.append(0)

        for channel, mapping in self.map_channels.items():
            map_faces = list(mapping.faces)
            for _loop, map_sources in loops:
                map_faces.append(tuple(
                    mapping.faces[face_index][corner]
                    for face_index, corner in map_sources))
            maps[channel] = MNMapChannel(
                vertices=tuple(mapping.vertices),
                faces=tuple(map_faces),
            )

        candidate = MNMeshState(
            vertices=self.vertices,
            faces=faces,
            edges=self.edges,
            material_ids=materials,
            smoothing_groups=smoothing,
            map_channels=maps,
        )
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return CapHolesResult(
            selected_edges=selected,
            appended_faces=tuple(range(old_face_count, len(self.faces))),
        )

    def bridge_polygons(
            self, selected_face_indices: Sequence[int], *, segments: int = 1,
            taper: float = 0.0, bias: float = 0.0,
            twist1: int = 0, twist2: int = 0,
            smooth_threshold: float = math.pi / 4.0
            ) -> BridgePolygonsResult:
        """Bridge two equal-degree polygon borders while preserving vertices.

        This exact path covers the common Edit Poly workflow ``Cap Holes ->
        Bridge Polygon``.  MAX removes the two temporary cap faces and joins
        their boundary loops.  One segment, zero taper/bias and saved integer
        twists can be represented without adding interpolation vertices.
        """

        if int(segments) != 1:
            raise ValueError(
                "Bridge Polygon currently requires one segment")
        if (not math.isfinite(float(taper)) or
                not math.isfinite(float(bias)) or
                abs(float(taper)) > 1.0e-8 or
                abs(float(bias)) > 1.0e-8):
            raise ValueError(
                "Bridge Polygon taper and bias are not yet supported")
        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if len(selected) != 2 or len(set(selected)) != 2:
            raise ValueError("Bridge Polygon requires exactly two faces")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Bridge Polygon face index is out of range")
        first_index, second_index = selected
        first = tuple(self.faces[first_index])
        second = tuple(self.faces[second_index])
        degree = len(first)
        if degree < 3 or len(second) != degree:
            raise ValueError(
                "Bridge Polygon requires equal-degree polygon borders")

        def rotate(values, amount):
            amount %= len(values)
            return values[amount:] + values[:amount]

        # Reverse the second cap so a side quad traverses both retained
        # borders in the same direction as the removed caps.  Choose the
        # shortest correspondence, then apply MAX's saved endpoint twists.
        reversed_second = tuple(reversed(second))
        best_shift = min(
            range(degree),
            key=lambda shift: sum(
                math.dist(
                    self.vertices[first[position]],
                    self.vertices[reversed_second[
                        (position + shift) % degree]]) ** 2
                for position in range(degree)),
        )
        first_loop = tuple(rotate(first, int(twist1)))
        second_loop = tuple(rotate(
            reversed_second, best_shift + int(twist2)))
        side_faces = [
            (first_loop[position],
             first_loop[(position + 1) % degree],
             second_loop[(position + 1) % degree],
             second_loop[position])
            for position in range(degree)
        ]
        if any(len(set(face)) != 4 for face in side_faces):
            raise ValueError("Bridge Polygon would create a degenerate face")

        selected_set = set(selected)
        kept_faces = [face for index, face in enumerate(self.faces)
                      if index not in selected_set]
        kept_materials = [value for index, value in enumerate(
            self.material_ids) if index not in selected_set]
        kept_smoothing = [value for index, value in enumerate(
            self.smoothing_groups) if index not in selected_set]
        material = self.material_ids[first_index]
        face_offset = len(kept_faces)
        new_faces = kept_faces + side_faces
        new_materials = kept_materials + [material] * degree
        new_smoothing = kept_smoothing + _bridge_ring_smoothing_groups(
            self.vertices, side_faces, smooth_threshold)

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            first_map = tuple(mapping.faces[first_index])
            second_map = tuple(mapping.faces[second_index])
            first_map_loop = tuple(rotate(first_map, int(twist1)))
            second_map_loop = tuple(rotate(
                tuple(reversed(second_map)), best_shift + int(twist2)))
            kept_map_faces = [face for index, face in enumerate(mapping.faces)
                              if index not in selected_set]
            side_map_faces = [
                (first_map_loop[position],
                 first_map_loop[(position + 1) % degree],
                 second_map_loop[(position + 1) % degree],
                 second_map_loop[position])
                for position in range(degree)
            ]
            maps[channel] = MNMapChannel(
                vertices=tuple(mapping.vertices),
                faces=tuple(kept_map_faces + side_map_faces),
            )

        old_edges = list(self.edges or ())
        edges = _append_missing_edges(old_edges, side_faces)
        candidate = MNMeshState(
            vertices=self.vertices,
            faces=new_faces,
            edges=edges,
            material_ids=new_materials,
            smoothing_groups=new_smoothing,
            map_channels=maps,
        )
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return BridgePolygonsResult(
            selected_faces=(first_index, second_index),
            appended_faces=tuple(range(face_offset, len(self.faces))),
            appended_edges=tuple(range(len(old_edges), len(edges))),
        )

    def delete_faces(
            self, selected_face_indices: Sequence[int], *,
            delete_isolated_vertices: bool = True) -> DeleteFaceResult:
        """Delete face slots and compact only vertices no longer referenced.

        MAX preserves the order of every surviving component when an Edit
        Poly Delete Face is committed.  Edges that remain in another face
        therefore retain their relative order; isolated vertices are removed
        in ascending old-slot order only when ``delete_isolated_vertices`` is
        enabled.
        """
        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Delete Face selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Delete Face selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Delete Face index is out of range")

        selected_set = set(selected)
        kept_faces = [face for index, face in enumerate(self.faces)
                      if index not in selected_set]
        kept_materials = [value for index, value
                          in enumerate(self.material_ids)
                          if index not in selected_set]
        kept_smoothing = [value for index, value
                          in enumerate(self.smoothing_groups)
                          if index not in selected_set]
        kept_maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            map_faces = [face for index, face in enumerate(mapping.faces)
                         if index not in selected_set]
            used_map_vertices = {
                index for face in map_faces for index in face
            }
            map_survivors = [
                index for index in range(len(mapping.vertices))
                if index in used_map_vertices
            ]
            map_old_to_new = {
                old: new for new, old in enumerate(map_survivors)
            }
            kept_maps[channel] = MNMapChannel(
                vertices=tuple(mapping.vertices[index]
                               for index in map_survivors),
                faces=tuple(
                    tuple(map_old_to_new[index] for index in face)
                    for face in map_faces),
            )
        used_vertices = {index for face in kept_faces for index in face}
        if delete_isolated_vertices:
            survivors = [index for index in range(len(self.vertices))
                         if index in used_vertices]
        else:
            survivors = list(range(len(self.vertices)))
        old_to_new = {old: new for new, old in enumerate(survivors)}
        remapped_faces = [tuple(old_to_new[index] for index in face)
                          for face in kept_faces]
        live_edge_keys = {
            _edge_key(start, end)
            for face in kept_faces
            for start, end in zip(face, face[1:] + face[:1])
        }
        deleted_edge_keys = {
            _edge_key(start, end)
            for face_index in selected
            for start, end in zip(
                self.faces[face_index],
                self.faces[face_index][1:] + self.faces[face_index][:1])
        }
        surviving_directions: dict[EdgeKey, Edge] = {}
        for face in kept_faces:
            for start, end in zip(face, face[1:] + face[:1]):
                surviving_directions.setdefault(
                    _edge_key(start, end), (start, end))
        remapped_edges = []
        current_edge_to_new = {}
        for current_edge_index, (start, end) in enumerate(self.edges or ()):
            key = _edge_key(start, end)
            if (key not in live_edge_keys or start not in old_to_new or
                    end not in old_to_new):
                continue
            # If a deleted polygon exposed a formerly shared edge, MNMesh
            # keeps its edge slot but reorients it to the surviving boundary
            # loop.  Unaffected edges retain their serialized direction.
            if key in deleted_edge_keys:
                start, end = surviving_directions[key]
            current_edge_to_new[current_edge_index] = len(remapped_edges)
            remapped_edges.append((old_to_new[start], old_to_new[end]))
        raw_vertex_slots = tuple(self.vertex_slot_map or
                                 range(len(self.vertices)))
        remapped_vertex_slots = tuple(
            old_to_new.get(current_index, -1)
            if current_index >= 0 else -1
            for current_index in raw_vertex_slots)
        raw_edge_slots = tuple(self.edge_slot_map or
                               range(len(self.edges or ())))
        remapped_edge_slots = tuple(
            current_edge_to_new.get(current_index, -1)
            if current_index >= 0 else -1
            for current_index in raw_edge_slots)
        candidate = MNMeshState(
            vertices=[self.vertices[index] for index in survivors],
            faces=remapped_faces,
            edges=remapped_edges,
            material_ids=kept_materials,
            smoothing_groups=kept_smoothing,
            map_channels=kept_maps,
            vertex_slot_map=remapped_vertex_slots,
            edge_slot_map=remapped_edge_slots,
        )
        removed = tuple(index for index in range(len(self.vertices))
                        if index not in old_to_new)
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return DeleteFaceResult(
            selected_faces=selected,
            removed_vertices=removed,
            old_to_new_vertices=old_to_new,
        )

    def delete_vertices(
            self, selected_vertex_indices: Sequence[int], *,
            delete_isolated_vertices: bool = True) -> DeleteVertexResult:
        """Delete selected MAX vertex slots and every incident polygon.

        Edit Poly keeps surviving vertex/face/edge order stable, then removes
        newly isolated vertices when its ``Delete Isolated Vertices`` option is
        enabled.  Map faces follow the surviving geometry-face slots and their
        unused map vertices compact independently.
        """

        selected = tuple(sorted(int(index)
                                for index in selected_vertex_indices))
        if not selected:
            raise ValueError("Delete Vertex selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Delete Vertex selection contains duplicates")
        if any(index < 0 or index >= len(self.vertices)
               for index in selected):
            raise ValueError("Delete Vertex index is out of range")

        selected_set = set(selected)
        removed_faces = tuple(
            face_index for face_index, face in enumerate(self.faces)
            if any(vertex_index in selected_set for vertex_index in face))
        removed_face_set = set(removed_faces)
        kept_face_indices = [
            face_index for face_index in range(len(self.faces))
            if face_index not in removed_face_set]
        kept_faces = [self.faces[index] for index in kept_face_indices]
        used_vertices = {index for face in kept_faces for index in face}
        if delete_isolated_vertices:
            survivors = [
                index for index in range(len(self.vertices))
                if index in used_vertices]
        else:
            survivors = [
                index for index in range(len(self.vertices))
                if index not in selected_set]
        old_to_new = {old: new for new, old in enumerate(survivors)}
        remapped_faces = [
            tuple(old_to_new[index] for index in face)
            for face in kept_faces]

        live_edge_keys = {
            _edge_key(start, end)
            for face in kept_faces
            for start, end in zip(face, face[1:] + face[:1])
        }
        remapped_edges = []
        current_edge_to_new = {}
        for current_edge_index, (start, end) in enumerate(self.edges or ()):
            if (start not in old_to_new or end not in old_to_new or
                    _edge_key(start, end) not in live_edge_keys):
                continue
            current_edge_to_new[current_edge_index] = len(remapped_edges)
            remapped_edges.append((old_to_new[start], old_to_new[end]))
        raw_vertex_slots = tuple(self.vertex_slot_map or
                                 range(len(self.vertices)))
        remapped_vertex_slots = tuple(
            old_to_new.get(current_index, -1)
            if current_index >= 0 else -1
            for current_index in raw_vertex_slots)
        raw_edge_slots = tuple(self.edge_slot_map or
                               range(len(self.edges or ())))
        remapped_edge_slots = tuple(
            current_edge_to_new.get(current_index, -1)
            if current_index >= 0 else -1
            for current_index in raw_edge_slots)

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            map_faces = [mapping.faces[index]
                         for index in kept_face_indices]
            used_map_vertices = {
                index for face in map_faces for index in face}
            map_survivors = [
                index for index in range(len(mapping.vertices))
                if index in used_map_vertices]
            map_old_to_new = {
                old: new for new, old in enumerate(map_survivors)}
            maps[channel] = MNMapChannel(
                vertices=tuple(mapping.vertices[index]
                               for index in map_survivors),
                faces=tuple(
                    tuple(map_old_to_new[index] for index in face)
                    for face in map_faces),
            )

        candidate = MNMeshState(
            vertices=[self.vertices[index] for index in survivors],
            faces=remapped_faces,
            edges=remapped_edges,
            material_ids=[self.material_ids[index]
                          for index in kept_face_indices],
            smoothing_groups=[self.smoothing_groups[index]
                              for index in kept_face_indices],
            map_channels=maps,
            vertex_slot_map=remapped_vertex_slots,
            edge_slot_map=remapped_edge_slots,
        )
        removed_vertices = tuple(
            index for index in range(len(self.vertices))
            if index not in old_to_new)
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return DeleteVertexResult(
            selected_vertices=selected,
            removed_vertices=removed_vertices,
            removed_faces=removed_faces,
            old_to_new_vertices=old_to_new,
        )

    def remove_edges(
            self, selected_edge_indices: Sequence[int]) -> RemoveEdgeResult:
        """Dissolve selected, two-sided MNEdges without removing vertices.

        MAX's Edit Poly ``Remove Edge`` merges the two incident polygons and
        retains the surviving component order.  It is not Blender's Delete
        Edge operation: vertices and the surrounding boundary remain.  The
        saved selection addresses the edge array *before* the whole pass, so
        all edge keys are captured first and then dissolved atomically.

        A selected boundary/non-manifold edge, a face with repeated corners,
        or a map channel that is no longer corner-aligned is rejected instead
        of emitting a subtly corrupted mesh.
        """

        selected = tuple(sorted(int(index)
                                for index in selected_edge_indices))
        if not selected:
            raise ValueError("Remove Edge selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Remove Edge selection contains duplicates")
        old_edges = list(self.edges or ())
        if any(index < 0 or index >= len(old_edges) for index in selected):
            raise ValueError("Remove Edge index is out of range")
        selected_keys = [_edge_key(*old_edges[index]) for index in selected]
        if len(set(selected_keys)) != len(selected_keys):
            raise ValueError("Remove Edge selection repeats an MNEdge")

        faces: list[Face | None] = list(self.faces)
        materials = list(self.material_ids)
        smoothing = list(self.smoothing_groups)
        map_faces: dict[int, list[Face | None]] = {
            channel: list(mapping.faces)
            for channel, mapping in self.map_channels.items()
        }

        def directed_position(face: Face, start: int, end: int):
            for position, value in enumerate(face):
                if (value == start and
                        face[(position + 1) % len(face)] == end):
                    return position
            return None

        def path_positions(face: Face, start: int, end: int):
            try:
                position = face.index(start)
            except ValueError as exc:
                raise ValueError(
                    "Remove Edge endpoint is absent from an owner face") from exc
            result = [position]
            for _step in range(len(face)):
                if face[position] == end:
                    return result
                position = (position + 1) % len(face)
                result.append(position)
            raise ValueError("Remove Edge owner face loop is invalid")

        removed_faces: list[int] = []
        for edge_key in selected_keys:
            owners = []
            for face_index, face in enumerate(faces):
                if face is None:
                    continue
                if any(_edge_key(start, end) == edge_key
                       for start, end in zip(face, face[1:] + face[:1])):
                    owners.append(face_index)
            if len(owners) != 2:
                raise ValueError(
                    "Remove Edge requires exactly two incident polygons")
            survivor, removed = sorted(owners)
            first = faces[survivor]
            second = faces[removed]
            assert first is not None and second is not None
            start, end = edge_key
            if directed_position(first, start, end) is None:
                start, end = end, start
            if (directed_position(first, start, end) is None or
                    directed_position(second, end, start) is None):
                raise ValueError(
                    "Remove Edge owner polygons have inconsistent winding")
            first_positions = path_positions(first, end, start)
            second_positions = path_positions(second, start, end)
            merged = tuple(first[index] for index in first_positions)
            merged += tuple(second[index]
                            for index in second_positions[1:-1])
            merged = _clean_face_loop(merged)
            if len(merged) < 3 or len(set(merged)) != len(merged):
                raise ValueError("Remove Edge produced a non-simple polygon")
            faces[survivor] = merged
            faces[removed] = None
            # The surviving MAX face slot owns the material.  Smoothing bits
            # are a set, so retaining both incident masks avoids introducing
            # an artificial hard boundary inside the dissolved polygon.
            smoothing[survivor] |= smoothing[removed]
            for channel, channel_faces in map_faces.items():
                first_map = channel_faces[survivor]
                second_map = channel_faces[removed]
                if (first_map is None or second_map is None or
                        len(first_map) != len(first) or
                        len(second_map) != len(second)):
                    raise ValueError(
                        "Remove Edge map channel %d is not corner-aligned" %
                        channel)
                merged_map = tuple(
                    first_map[index] for index in first_positions)
                merged_map += tuple(
                    second_map[index]
                    for index in second_positions[1:-1])
                if len(merged_map) != len(merged):
                    raise ValueError(
                        "Remove Edge map channel %d changed face degree" %
                        channel)
                channel_faces[survivor] = merged_map
                channel_faces[removed] = None
            removed_faces.append(removed)

        live_face_indices = [
            index for index, face in enumerate(faces) if face is not None]
        compact_faces = [faces[index] for index in live_face_indices]
        live_edge_keys = {
            _edge_key(start, end)
            for face in compact_faces
            for start, end in zip(face, face[1:] + face[:1])
        }
        selected_key_set = set(selected_keys)
        compact_edges = [
            edge for edge in old_edges
            if (_edge_key(*edge) in live_edge_keys and
                _edge_key(*edge) not in selected_key_set)
        ]
        compact_edges = _append_missing_edges(compact_edges, compact_faces)
        maps = {
            channel: MNMapChannel(
                vertices=self.map_channels[channel].vertices,
                faces=tuple(channel_faces[index]
                            for index in live_face_indices),
            )
            for channel, channel_faces in map_faces.items()
        }
        candidate = MNMeshState(
            vertices=self.vertices,
            faces=compact_faces,
            edges=compact_edges,
            material_ids=[materials[index] for index in live_face_indices],
            smoothing_groups=[smoothing[index]
                              for index in live_face_indices],
            map_channels=maps,
        )
        removed_edge_indices = tuple(
            index for index, edge in enumerate(old_edges)
            if _edge_key(*edge) not in live_edge_keys)
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        self.edge_slot_map = ()
        return RemoveEdgeResult(
            selected_edges=selected,
            removed_edges=removed_edge_indices,
            removed_faces=tuple(sorted(set(removed_faces))),
        )

    def weld_vertices(
            self, selected_vertex_indices: Sequence[int], *,
            threshold: float,
            verified_pairs: Sequence[Sequence[int]] | None = None,
            preferred_survivors: Mapping[tuple[int, int], int] | None = None,
            ) -> WeldVertexResult:
        """Weld selected MAX vertex pairs and compact component arrays.

        Candidate collapses must preserve a directed manifold: two boundary
        edges may stitch only when their face-loop directions oppose.  MAX
        then removes degenerate/duplicate faces and rebuilds the committed
        edge table by first face-loop occurrence.  Pair-only interior welds
        use the lower slot; callers may pass structurally verified batch pairs
        and survivor slots for MAX boundary matching whose survivor direction
        cannot be inferred from the unordered serialized BitArray alone.
        """
        try:
            distance_limit = float(threshold)
        except (TypeError, ValueError) as exc:
            raise ValueError("Weld Vertex threshold must be numeric") from exc
        if not math.isfinite(distance_limit) or distance_limit < 0.0:
            raise ValueError(
                "Weld Vertex threshold must be finite and non-negative")
        selected = tuple(sorted(int(index)
                                for index in selected_vertex_indices))
        if len(selected) < 2 or len(set(selected)) != len(selected):
            raise ValueError(
                "Weld Vertex requires at least two distinct vertices")
        if any(index < 0 or index >= len(self.vertices) for index in selected):
            raise ValueError("Weld Vertex index is out of range")

        distance_pairs = []
        for position, first in enumerate(selected):
            for second in selected[position + 1:]:
                if math.dist(self.vertices[first], self.vertices[second]) <= (
                        distance_limit + 1.0e-7):
                    distance_pairs.append((first, second))

        def prepared_faces(replacement: Mapping[int, int]):
            result = []
            face_keys: set[frozenset[int]] = set()
            for face_index, face in enumerate(self.faces):
                face_vertices = set(face)
                loop = _clean_face_loop(
                    replacement.get(index, index) for index in face
                    if not (index in replacement and
                            replacement[index] in face_vertices))
                key = frozenset(loop)
                if len(loop) < 3 or len(key) < 3 or key in face_keys:
                    continue
                face_keys.add(key)
                result.append((face_index, loop))
            return result

        def directed_manifold(replacement: Mapping[int, int]) -> bool:
            uses: dict[EdgeKey, list[Edge]] = {}
            for _face_index, face in prepared_faces(replacement):
                for start, end in zip(face, face[1:] + face[:1]):
                    uses.setdefault(_edge_key(start, end), []).append(
                        (start, end))
            for records in uses.values():
                if len(records) > 2:
                    return False
                if len(records) == 2 and records[0] == records[1]:
                    return False
            return True

        if verified_pairs is not None:
            if any(len(pair) != 2 for pair in verified_pairs):
                raise ValueError("verified Weld Vertex pairs are invalid")
            pairs = [tuple(sorted((int(pair[0]), int(pair[1]))))
                     for pair in verified_pairs]
            if (len(set(pairs)) != len(pairs) or
                    any(first not in selected or second not in selected
                        for first, second in pairs) or
                    any(pair not in distance_pairs for pair in pairs) or
                    len({value for pair in pairs for value in pair}) !=
                    len(pairs) * 2):
                raise ValueError("verified Weld Vertex pairs are invalid")
        else:
            # The fixture families contain at most four geometric candidates.
            # Exhaustive matching keeps the rule deterministic and rejects a
            # tempting adjacent boundary pair when it creates same-direction
            # duplicate edges.  Fall back to a bounded greedy scan for large
            # arbitrary selections rather than risking exponential work.
            pair_sets: list[tuple[tuple[int, int], ...]] = []
            original_edge_keys = {
                _edge_key(first, second) for first, second in self.edges or ()
            }

            def matchings(offset: int, used: set[int],
                          chosen: list[tuple[int, int]]) -> None:
                if offset >= len(distance_pairs):
                    replacement = {second: first
                                   for first, second in chosen}
                    if directed_manifold(replacement):
                        pair_sets.append(tuple(chosen))
                    return
                matchings(offset + 1, used, chosen)
                first, second = distance_pairs[offset]
                if first in used or second in used:
                    return
                # MNMesh evaluates one boundary stitch per neighbouring pair
                # during a Weld Selected pass.  A second candidate whose
                # endpoint is edge-adjacent to an already accepted endpoint is
                # deferred to a later Weld operation; a four-corner loop thus
                # welds the alternating pair set used by Edit Poly.
                if any(
                        _edge_key(vertex, neighbour) in original_edge_keys
                        for vertex in (first, second)
                        for neighbour in used):
                    return
                used.update((first, second))
                chosen.append((first, second))
                matchings(offset + 1, used, chosen)
                chosen.pop()
                used.remove(first)
                used.remove(second)

            if len(distance_pairs) <= 20:
                matchings(0, set(), [])
                maximum = max((len(item) for item in pair_sets), default=0)
                pairs = list(min(
                    (item for item in pair_sets if len(item) == maximum),
                    default=(),
                ))
            else:
                pairs = []
                used: set[int] = set()
                for first, second in distance_pairs:
                    if first in used or second in used:
                        continue
                    candidate = pairs + [(first, second)]
                    replacement = {right: left for left, right in candidate}
                    if directed_manifold(replacement):
                        pairs.append((first, second))
                        used.update((first, second))

        if not pairs:
            return WeldVertexResult(
                selected_vertices=selected,
                surviving_vertex=None,
                removed_vertices=(),
                removed_faces=(),
                welded_pairs=(),
            )

        survivor_preferences = {
            tuple(sorted((int(pair[0]), int(pair[1])))): int(value)
            for pair, value in (preferred_survivors or {}).items()
        }
        replacement = {}
        resolved_pairs = []
        for first, second in pairs:
            pair = (first, second)
            keep = survivor_preferences.get(pair, first)
            if keep not in pair:
                raise ValueError(
                    "preferred Weld Vertex survivor is outside its pair")
            remove = second if keep == first else first
            replacement[remove] = keep
            resolved_pairs.append((pair, keep, remove))
        if not directed_manifold(replacement):
            if verified_pairs is not None:
                raise ValueError(
                    "verified Weld Vertex pairs are not manifold")
            return WeldVertexResult(
                selected_vertices=selected,
                surviving_vertex=None,
                removed_vertices=(),
                removed_faces=(),
                welded_pairs=(),
            )

        vertices = list(self.vertices)
        removed = set(replacement)
        for (_first, _second), keep, remove in resolved_pairs:
            first, second = self.vertices[keep], self.vertices[remove]
            vertices[keep] = tuple(
                struct.unpack("<f", struct.pack(
                    "<f", (first[axis] + second[axis]) * 0.5))[0]
                for axis in range(3))  # type: ignore[assignment]
        survivors = [index for index in range(len(vertices))
                     if index not in removed]
        old_to_new = {old: new for new, old in enumerate(survivors)}
        for remove, keep in replacement.items():
            old_to_new[remove] = old_to_new[keep]
        vertices = [vertices[index] for index in survivors]

        faces: list[Face] = []
        materials: list[int] = []
        smoothing: list[int] = []
        removed_faces: list[int] = []
        face_keys: set[frozenset[int]] = set()
        live_face_indices = []
        for face_index, loop in prepared_faces(replacement):
            loop = tuple(old_to_new[index] for index in loop)
            key = frozenset(loop)
            if len(loop) < 3 or len(key) < 3 or key in face_keys:
                removed_faces.append(face_index)
                continue
            face_keys.add(key)
            faces.append(loop)
            materials.append(self.material_ids[face_index])
            smoothing.append(self.smoothing_groups[face_index])
            live_face_indices.append(face_index)
        removed_faces.extend(
            index for index in range(len(self.faces))
            if index not in live_face_indices and index not in removed_faces)

        candidate = MNMeshState(
            vertices=vertices,
            faces=faces,
            edges=_first_seen_edges(faces),
            material_ids=materials,
            smoothing_groups=smoothing,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return WeldVertexResult(
            selected_vertices=selected,
            surviving_vertex=old_to_new[resolved_pairs[0][1]],
            removed_vertices=tuple(sorted(removed)),
            removed_faces=tuple(removed_faces),
            welded_pairs=tuple(pairs),
        )

    def flip_elements(
            self, selected_face_indices: Sequence[int]) -> FlipElementResult:
        """Reverse complete edge-connected elements containing selected faces."""
        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Flip Element selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Flip Element selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Flip Element face index is out of range")

        owners: dict[EdgeKey, list[int]] = {}
        for face_index, face in enumerate(self.faces):
            for start, end in zip(face, face[1:] + face[:1]):
                owners.setdefault(_edge_key(start, end), []).append(face_index)
        adjacency = [set() for _face in self.faces]
        for face_owners in owners.values():
            for face_index in face_owners:
                adjacency[face_index].update(face_owners)
        pending = list(selected)
        flipped: set[int] = set()
        while pending:
            face_index = pending.pop()
            if face_index in flipped:
                continue
            flipped.add(face_index)
            pending.extend(adjacency[face_index] - flipped)

        faces = list(self.faces)
        for face_index in flipped:
            face = faces[face_index]
            faces[face_index] = (face[0],) + tuple(reversed(face[1:]))
        flipped_edge_keys = {
            _edge_key(start, end)
            for face_index in flipped
            for start, end in zip(
                self.faces[face_index],
                self.faces[face_index][1:] + self.faces[face_index][:1])
        }
        edges = [
            (end, start) if _edge_key(start, end) in flipped_edge_keys
            else (start, end)
            for start, end in self.edges or ()
        ]
        candidate = MNMeshState(
            vertices=self.vertices,
            faces=faces,
            edges=edges,
            material_ids=self.material_ids,
            smoothing_groups=self.smoothing_groups,
        )
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return FlipElementResult(
            selected_faces=selected,
            flipped_faces=tuple(sorted(flipped)),
        )

    def extrude_faces(
            self, selected_face_indices: Sequence[int], *, height: float,
            mode: str = "GROUP") -> ExtrudeFaceResult:
        """Extrude individual or edge-disconnected polygon faces.

        Selected cap face slots survive.  Clone allocation starts at the face
        edge with the lowest explicit MNMesh edge index and then follows the
        face winding; authoritative 3ds Max Box002 and Box003 stage goldens
        both use this order.  Cap edges append first, then vertical edges, and
        side faces append in the same rotated boundary order.  Multiple
        selected faces are processed in ascending face order.  In ``GROUP``
        mode every edge-disconnected face is its own MAX face cluster, which
        exactly covers disconnected quads.

        Connected Group and Local Normal regions remain welded: existing
        internal edge slots move to the cloned cap, while cap-boundary and
        vertical edges append in MAX boundary-loop order.  ``INDIVIDUAL``
        gives every selected face an independent clone.
        """
        try:
            amount = float(height)
        except (TypeError, ValueError) as exc:
            raise ValueError("Extrude Face height must be numeric") from exc
        if not math.isfinite(amount):
            raise ValueError("Extrude Face height must be finite")
        normalized_mode = str(mode).strip().upper()
        if normalized_mode not in {"GROUP", "LOCAL_NORMAL", "INDIVIDUAL"}:
            raise ValueError(
                "Extrude Face mode must be GROUP, LOCAL_NORMAL or "
                "INDIVIDUAL")

        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Extrude Face selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Extrude Face selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Extrude Face index is out of range")

        old_vertices = list(self.vertices)
        old_faces = list(self.faces)
        old_edges = list(self.edges or ())
        edge_index_by_key = {
            _edge_key(*edge): index for index, edge in enumerate(old_edges)
        }
        has_connected_group = False
        if normalized_mode == "GROUP":
            selected_edge_counts: dict[EdgeKey, int] = {}
            for face_index in selected:
                face = old_faces[face_index]
                for start, end in zip(face, face[1:] + face[:1]):
                    key = _edge_key(start, end)
                    selected_edge_counts[key] = (
                        selected_edge_counts.get(key, 0) + 1)
            if any(count > 2 for count in selected_edge_counts.values()):
                raise ValueError(
                    "GROUP Extrude Face selection is non-manifold")
            has_connected_group = any(
                count == 2 for count in selected_edge_counts.values())

        if normalized_mode == "LOCAL_NORMAL" or has_connected_group:
            # MAX keeps a connected Group/Local-Normal region welded.
            # Existing internal MNEdge slots become cap edges; boundary slots
            # remain on the source surface.  Clone, side-face, cap-edge and
            # vertical-edge allocation follows each oriented boundary loop,
            # seeded by its lowest existing edge slot.
            face_normals = {
                face_index: _face_normal(old_vertices,
                                         old_faces[face_index])
                for face_index in selected
            }
            edge_selected_owners: dict[EdgeKey, list[int]] = {}
            selected_vertices: set[int] = set()
            for face_index in selected:
                face = old_faces[face_index]
                selected_vertices.update(face)
                for start, end in zip(face, face[1:] + face[:1]):
                    edge_selected_owners.setdefault(
                        _edge_key(start, end), []).append(face_index)
            boundary_keys = {
                key for key, owners in edge_selected_owners.items()
                if len(owners) == 1
            }
            if not boundary_keys:
                raise ValueError(
                    "LOCAL_NORMAL Extrude Face has no region boundary")
            if any(len(owners) > 2
                   for owners in edge_selected_owners.values()):
                raise ValueError(
                    "connected Extrude Face selection is non-manifold")

            boundary_entries = []
            for face_index in selected:
                face = old_faces[face_index]
                for start, end in zip(face, face[1:] + face[:1]):
                    key = _edge_key(start, end)
                    if len(edge_selected_owners[key]) == 1:
                        boundary_entries.append((
                            edge_index_by_key[key], start, end, face_index))
            by_start: dict[int, list[tuple[int, int, int, int]]] = {}
            for entry in boundary_entries:
                by_start.setdefault(entry[1], []).append(entry)
            if any(len(entries) != 1 for entries in by_start.values()):
                raise ValueError(
                    "connected Extrude Face boundary has a branching vertex")
            unused = set(range(len(boundary_entries)))
            boundary_loops = []
            while unused:
                seed_index = min(
                    unused, key=lambda index: boundary_entries[index][0])
                seed = boundary_entries[seed_index]
                loop = []
                current = seed
                while True:
                    current_index = boundary_entries.index(current)
                    if current_index not in unused:
                        if current == seed:
                            break
                        raise ValueError(
                            "connected Extrude Face boundary self-intersects")
                    unused.remove(current_index)
                    loop.append(current)
                    following = by_start.get(current[2], ())
                    if not following:
                        raise ValueError(
                            "connected Extrude Face boundary is open")
                    current = following[0]
                    if current == seed:
                        break
                boundary_loops.append(tuple(loop))
            boundary_order = [
                entry[1] for loop in boundary_loops for entry in loop
            ]
            if len(set(boundary_order)) != len(boundary_order):
                raise ValueError(
                    "connected Extrude Face boundary loops touch")
            clone_order = boundary_order + sorted(
                selected_vertices - set(boundary_order))

            incident_normals: dict[int, list[Vector3]] = {
                vertex: [] for vertex in selected_vertices
            }
            for face_index in selected:
                normal = face_normals[face_index]
                for vertex in old_faces[face_index]:
                    values = incident_normals[vertex]
                    if not any(sum(normal[axis] * current[axis]
                                   for axis in range(3)) > 1.0 - 1.0e-8
                               for current in values):
                        values.append(normal)

            def local_normal_delta(normals: Sequence[Vector3]) -> Vector3:
                if len(normals) == 1:
                    return tuple(amount * value for value in normals[0])
                if len(normals) == 2:
                    first, second = normals
                    cosine = sum(first[axis] * second[axis]
                                 for axis in range(3))
                    denominator = 1.0 + cosine
                    if denominator <= 1.0e-8:
                        raise ValueError(
                            "LOCAL_NORMAL Extrude Face meets opposing faces")
                    return tuple(
                        amount * (first[axis] + second[axis]) / denominator
                        for axis in range(3))
                raise ValueError(
                    "LOCAL_NORMAL Extrude Face junction is not verified")

            group_delta = None
            if normalized_mode == "GROUP":
                group_normal = _normalize(tuple(
                    sum(normal[axis] for normal in face_normals.values())
                    for axis in range(3)))
                group_delta = tuple(
                    amount * value for value in group_normal)

            new_vertices = list(old_vertices)
            clones: dict[int, int] = {}
            for source_index in clone_order:
                source = old_vertices[source_index]
                delta = (group_delta if group_delta is not None else
                         local_normal_delta(incident_normals[source_index]))
                clones[source_index] = len(new_vertices)
                new_vertices.append(tuple(
                    source[axis] + delta[axis] for axis in range(3)))

            new_faces = list(old_faces)
            for face_index in selected:
                new_faces[face_index] = tuple(
                    clones[index] for index in old_faces[face_index])

            side_start = len(new_faces)
            new_material_ids = list(self.material_ids)
            new_smoothing_groups = list(self.smoothing_groups)
            for loop in boundary_loops:
                for _edge_index, first, second, owner in loop:
                    new_faces.append((
                        first, second, clones[second], clones[first]))
                    new_material_ids.append(self.material_ids[owner])
                    new_smoothing_groups.append(
                        self.smoothing_groups[owner])

            new_edges = list(old_edges)
            for edge_index, (start, end) in enumerate(old_edges):
                key = _edge_key(start, end)
                owners = edge_selected_owners.get(key)
                if owners and len(owners) == 2:
                    new_edges[edge_index] = (
                        clones[start], clones[end])
            new_edges.extend(
                (clones[entry[1]], clones[entry[2]])
                for loop in boundary_loops for entry in loop
            )
            new_edges.extend(
                (source, clones[source]) for source in boundary_order)

            maps: dict[int, MNMapChannel] = {}
            for channel, mapping in self.map_channels.items():
                if len(mapping.faces) != len(old_faces):
                    raise ValueError(
                        "Extrude Face MNMap face count differs from geometry")
                map_vertices = list(mapping.vertices)
                map_faces = list(mapping.faces)
                map_clones: dict[tuple[int, int], int] = {}
                for source_index in clone_order:
                    for face_index in selected:
                        geometry_face = old_faces[face_index]
                        source_map_face = mapping.faces[face_index]
                        if len(source_map_face) != len(geometry_face):
                            raise ValueError(
                                "Extrude Face MNMap degree differs from "
                                "geometry")
                        for geometry_index, map_index in zip(
                                geometry_face, source_map_face):
                            if geometry_index != source_index:
                                continue
                            key = (geometry_index, map_index)
                            if key not in map_clones:
                                map_clones[key] = len(map_vertices)
                                map_vertices.append(
                                    mapping.vertices[map_index])
                for face_index in selected:
                    geometry_face = old_faces[face_index]
                    source_map_face = mapping.faces[face_index]
                    map_faces[face_index] = tuple(
                        map_clones[(geometry_index, map_index)]
                        for geometry_index, map_index in zip(
                            geometry_face, source_map_face))
                for loop in boundary_loops:
                    for _edge_index, start, end, owner in loop:
                        geometry_face = old_faces[owner]
                        source_map_face = mapping.faces[owner]
                        position = next((
                            index for index, value in enumerate(geometry_face)
                            if value == start and geometry_face[
                                (index + 1) % len(geometry_face)] == end
                        ), None)
                        if position is None:
                            raise ValueError(
                                "Extrude Face MNMap boundary is invalid")
                        start_map = source_map_face[position]
                        end_map = source_map_face[
                            (position + 1) % len(source_map_face)]
                        map_faces.append((
                            start_map, end_map,
                            map_clones[(end, end_map)],
                            map_clones[(start, start_map)],
                        ))
                maps[channel] = MNMapChannel(
                    vertices=tuple(map_vertices), faces=tuple(map_faces))

            candidate = MNMeshState(
                vertices=new_vertices,
                faces=new_faces,
                edges=new_edges,
                material_ids=new_material_ids,
                smoothing_groups=new_smoothing_groups,
                map_channels=maps,
            )
            self.vertices = candidate.vertices
            self.vertex_slot_map = candidate.vertex_slot_map
            self.faces = candidate.faces
            self.edges = candidate.edges
            self.edge_slot_map = candidate.edge_slot_map
            self.material_ids = candidate.material_ids
            self.smoothing_groups = candidate.smoothing_groups
            self.map_channels = candidate.map_channels
            self.face_diagonals = candidate.face_diagonals
            self.face_slot_map = candidate.face_slot_map
            return ExtrudeFaceResult(
                selected_faces=selected,
                mode=normalized_mode,
                clusters=(ExtrudeFaceClusterResult(
                    source_faces=selected,
                    new_vertices_by_source=dict(clones),
                    appended_side_faces=tuple(range(
                        side_start, len(new_faces))),
                ),),
                appended_edge_indices=tuple(range(
                    len(old_edges), len(new_edges))),
            )

        new_vertices = list(old_vertices)
        new_faces = list(old_faces)
        new_material_ids = list(self.material_ids)
        new_smoothing_groups = list(self.smoothing_groups)
        new_edges = list(old_edges)
        map_vertices = {
            channel: list(mapping.vertices)
            for channel, mapping in self.map_channels.items()
        }
        map_faces = {
            channel: list(mapping.faces)
            for channel, mapping in self.map_channels.items()
        }
        cluster_results = []

        # Disconnected GROUP clusters and INDIVIDUAL faces share the exact
        # single-face allocation rule.  Keeping one code path makes their
        # equivalence independently testable.
        for face_index in selected:
            face = old_faces[face_index]
            normal = _face_normal(old_vertices, face)
            boundary_edge_indices = [
                edge_index_by_key[_edge_key(
                    face[position], face[(position + 1) % len(face)])]
                for position in range(len(face))
            ]
            first_position = min(
                range(len(face)), key=boundary_edge_indices.__getitem__)
            boundary_order = face[first_position:] + face[:first_position]
            clones = {}
            for source_index in boundary_order:
                source = old_vertices[source_index]
                clone_index = len(new_vertices)
                new_vertices.append((
                    source[0] + normal[0] * amount,
                    source[1] + normal[1] * amount,
                    source[2] + normal[2] * amount,
                ))
                clones[source_index] = clone_index

            new_faces[face_index] = tuple(clones[index] for index in face)
            side_start = len(new_faces)
            for position, start in enumerate(boundary_order):
                end = boundary_order[
                    (position + 1) % len(boundary_order)]
                new_faces.append((
                    start, end, clones[end], clones[start]))
                new_material_ids.append(self.material_ids[face_index])
                new_smoothing_groups.append(
                    self.smoothing_groups[face_index])

            clone_loop = tuple(clones[index] for index in boundary_order)
            new_edges.extend(zip(
                clone_loop, clone_loop[1:] + clone_loop[:1]))
            new_edges.extend(
                (source, clones[source]) for source in boundary_order)
            for channel, mapping in self.map_channels.items():
                source_map_face = mapping.faces[face_index]
                if len(source_map_face) != len(face):
                    raise ValueError(
                        "Extrude Face map degree differs from mesh")
                geometry_to_map = dict(zip(face, source_map_face))
                clone_map = {}
                for source_index in boundary_order:
                    source_map_index = geometry_to_map[source_index]
                    clone_map[source_index] = len(map_vertices[channel])
                    map_vertices[channel].append(
                        mapping.vertices[source_map_index])
                map_faces[channel][face_index] = tuple(
                    clone_map[index] for index in face)
                for position, start in enumerate(boundary_order):
                    end = boundary_order[(position + 1) % len(boundary_order)]
                    map_faces[channel].append((
                        geometry_to_map[start], geometry_to_map[end],
                        clone_map[end], clone_map[start]))
            cluster_results.append(ExtrudeFaceClusterResult(
                source_faces=(face_index,),
                new_vertices_by_source=dict(clones),
                appended_side_faces=tuple(range(
                    side_start, side_start + len(face))),
            ))

        maps = {
            channel: MNMapChannel(
                vertices=tuple(map_vertices[channel]),
                faces=tuple(map_faces[channel]))
            for channel in self.map_channels
        }
        candidate = MNMeshState(
            vertices=new_vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return ExtrudeFaceResult(
            selected_faces=selected,
            mode=normalized_mode,
            clusters=tuple(cluster_results),
            appended_edge_indices=tuple(range(
                len(old_edges), len(new_edges))),
        )

    def inset_faces(
            self, selected_face_indices: Sequence[int], *, amount: float,
            mode: str = "GROUP") -> None:
        """Inset face regions while retaining MAX component slots.

        MAX keeps every selected cap in its original face slot.  In Group
        mode it clones each connected region boundary, redirects existing
        internal cap edges to the clone bank, then appends cap-boundary and
        vertical edges.  By Polygon treats every face as a separate region
        and appends its vertical edges before its cap loop.  Those two edge
        orders were captured from 3ds Max 2024 and are intentionally kept
        distinct because later Edit Poly BitArrays address them directly.

        A connected Group region may bend across face boundaries.  Each
        boundary corner is solved from the two incident, face-local inward
        offset planes; this reduces to MAX's planar miter formula when both
        faces are coplanar.  Regions with interior vertices still require
        MAX's full MNMesh offset solver and are rejected.
        """
        try:
            distance = float(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("Inset Face amount must be numeric") from exc
        if not math.isfinite(distance):
            raise ValueError("Inset Face amount must be finite")
        normalized_mode = str(mode).strip().upper()
        if normalized_mode not in {"GROUP", "INDIVIDUAL"}:
            raise ValueError("Inset Face mode must be GROUP or INDIVIDUAL")

        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Inset Face selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Inset Face selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Inset Face index is out of range")

        old_vertices = list(self.vertices)
        old_faces = list(self.faces)
        old_edges = list(self.edges or ())
        old_material_ids = list(self.material_ids)
        old_smoothing_groups = list(self.smoothing_groups)
        edge_index_by_key = {
            _edge_key(*edge): index for index, edge in enumerate(old_edges)
        }
        selected_set = set(selected)

        selected_edge_owners: dict[EdgeKey, list[int]] = {}
        for face_index in selected:
            face = old_faces[face_index]
            for start, end in zip(face, face[1:] + face[:1]):
                selected_edge_owners.setdefault(
                    _edge_key(start, end), []).append(face_index)
        if any(len(owners) > 2
               for owners in selected_edge_owners.values()):
            raise ValueError("Inset Face selection is non-manifold")

        if normalized_mode == "INDIVIDUAL":
            clusters = [(face_index,) for face_index in selected]
        else:
            adjacency = {face_index: set() for face_index in selected}
            for owners in selected_edge_owners.values():
                if len(owners) == 2:
                    first, second = owners
                    adjacency[first].add(second)
                    adjacency[second].add(first)
            clusters = []
            remaining = set(selected)
            while remaining:
                seed = min(remaining)
                pending = [seed]
                cluster = set()
                while pending:
                    face_index = pending.pop()
                    if face_index in cluster:
                        continue
                    cluster.add(face_index)
                    pending.extend(adjacency[face_index] - cluster)
                remaining.difference_update(cluster)
                clusters.append(tuple(sorted(cluster)))

        # Each record contains ordered boundary loops plus the clone mapping.
        records = []
        new_vertices = list(old_vertices)
        claimed_vertices: set[int] = set()
        for cluster in clusters:
            cluster_set = set(cluster)
            boundary_entries = []
            for face_index in cluster:
                face = old_faces[face_index]
                for start, end in zip(face, face[1:] + face[:1]):
                    key = _edge_key(start, end)
                    owners = selected_edge_owners[key]
                    if (normalized_mode == "INDIVIDUAL" or
                            len([owner for owner in owners
                                 if owner in cluster_set]) == 1):
                        boundary_entries.append((
                            edge_index_by_key[key], start, end, face_index))
            if not boundary_entries:
                raise ValueError("Inset Face region has no boundary")

            by_start: dict[int, list[tuple[int, int, int, int]]] = {}
            for entry in boundary_entries:
                by_start.setdefault(entry[1], []).append(entry)
            if any(len(values) != 1 for values in by_start.values()):
                raise ValueError(
                    "Inset Face boundary has a branching vertex")

            unused = set(range(len(boundary_entries)))
            loops = []
            while unused:
                seed_index = min(
                    unused, key=lambda index: boundary_entries[index][0])
                seed = boundary_entries[seed_index]
                loop = []
                current = seed
                while True:
                    current_index = boundary_entries.index(current)
                    if current_index not in unused:
                        if current == seed:
                            break
                        raise ValueError("Inset Face boundary self-intersects")
                    unused.remove(current_index)
                    loop.append(current)
                    following = by_start.get(current[2], ())
                    if not following:
                        raise ValueError("Inset Face boundary is open")
                    current = following[0]
                    if current == seed:
                        break
                if loop[-1][2] != loop[0][1]:
                    raise ValueError("Inset Face boundary is not closed")
                loops.append(tuple(loop))

            cluster_vertices = {
                vertex for face_index in cluster
                for vertex in old_faces[face_index]
            }
            boundary_vertices = {
                entry[1] for loop in loops for entry in loop
            }
            if cluster_vertices != boundary_vertices:
                raise ValueError(
                    "Inset Face region contains an unverified interior vertex")
            if (normalized_mode == "GROUP" and
                    claimed_vertices & cluster_vertices):
                raise ValueError(
                    "Inset Face regions touch at a vertex")
            if normalized_mode == "GROUP":
                claimed_vertices.update(cluster_vertices)

            face_normals = {
                face_index: _face_normal(
                    old_vertices, old_faces[face_index])
                for face_index in cluster
            }

            clones: dict[int, int] = {}
            for loop in loops:
                for position, outgoing_entry in enumerate(loop):
                    incoming_entry = loop[position - 1]
                    source_index = outgoing_entry[1]
                    if source_index in clones:
                        continue
                    source = old_vertices[source_index]
                    previous = old_vertices[incoming_entry[1]]
                    following = old_vertices[outgoing_entry[2]]
                    incoming_delta = tuple(
                        source[axis] - previous[axis]
                        for axis in range(3))
                    outgoing_delta = tuple(
                        following[axis] - source[axis]
                        for axis in range(3))
                    incoming_length = math.sqrt(sum(
                        value * value for value in incoming_delta))
                    outgoing_length = math.sqrt(sum(
                        value * value for value in outgoing_delta))
                    first_inward = None
                    second_inward = None
                    if incoming_length > 1.0e-12:
                        incoming = tuple(
                            value / incoming_length
                            for value in incoming_delta)
                        first_inward = _normalize(_cross(
                            face_normals[incoming_entry[3]], incoming))
                    if outgoing_length > 1.0e-12:
                        outgoing = tuple(
                            value / outgoing_length
                            for value in outgoing_delta)
                        second_inward = _normalize(_cross(
                            face_normals[outgoing_entry[3]], outgoing))
                    if first_inward is None and second_inward is None:
                        raise ValueError(
                            "Inset Face corner has two zero-length edges")
                    if first_inward is None:
                        delta = tuple(
                            distance * value for value in second_inward)
                    elif second_inward is None:
                        delta = tuple(
                            distance * value for value in first_inward)
                    else:
                        cosine = sum(
                            first_inward[axis] * second_inward[axis]
                            for axis in range(3))
                        denominator = 1.0 + cosine
                        if denominator <= 1.0e-8:
                            raise ValueError(
                                "Inset Face boundary has an opposing corner")
                        delta = tuple(
                            distance * (first_inward[axis] +
                                        second_inward[axis]) / denominator
                            for axis in range(3))
                    clones[source_index] = len(new_vertices)
                    new_vertices.append(tuple(
                        source[axis] + delta[axis]
                        for axis in range(3)))
            records.append({
                "cluster": cluster,
                "cluster_set": cluster_set,
                "loops": loops,
                "clones": clones,
            })

        new_faces = list(old_faces)
        new_material_ids = list(old_material_ids)
        new_smoothing_groups = list(old_smoothing_groups)
        for record in records:
            clones = record["clones"]
            for face_index in record["cluster"]:
                new_faces[face_index] = tuple(
                    clones[index] for index in old_faces[face_index])
            for loop in record["loops"]:
                for _edge_index, start, end, owner in loop:
                    new_faces.append((
                        start, end, clones[end], clones[start]))
                    new_material_ids.append(old_material_ids[owner])
                    new_smoothing_groups.append(
                        old_smoothing_groups[owner])

        new_edges = list(old_edges)
        if normalized_mode == "GROUP":
            clone_by_source = {
                source: clone
                for record in records
                for source, clone in record["clones"].items()
            }
            for edge_index, (start, end) in enumerate(old_edges):
                owners = selected_edge_owners.get(_edge_key(start, end), ())
                if len(owners) == 2 and all(
                        owner in selected_set for owner in owners):
                    new_edges[edge_index] = (
                        clone_by_source[start], clone_by_source[end])
            for record in records:
                clones = record["clones"]
                for loop in record["loops"]:
                    new_edges.extend(
                        (clones[entry[1]], clones[entry[2]])
                        for entry in loop)
                for loop in record["loops"]:
                    new_edges.extend(
                        (entry[1], clones[entry[1]])
                        for entry in loop)
        else:
            for record in records:
                clones = record["clones"]
                for loop in record["loops"]:
                    new_edges.extend(
                        (entry[1], clones[entry[1]])
                        for entry in loop)
                    new_edges.extend(
                        (clones[entry[1]], clones[entry[2]])
                        for entry in loop)

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            map_vertices = list(mapping.vertices)
            map_faces = list(mapping.faces)
            corner_clones: dict[tuple[int, int], int] = {}
            for record in records:
                for face_index in record["cluster"]:
                    geometry_face = old_faces[face_index]
                    map_face = mapping.faces[face_index]
                    if len(map_face) != len(geometry_face):
                        raise ValueError(
                            "Inset Face MNMap degree differs from geometry")
                    cloned_map_face = []
                    for geometry_index, map_index in zip(
                            geometry_face, map_face):
                        key = (geometry_index, map_index)
                        clone_index = corner_clones.get(key)
                        if clone_index is None:
                            clone_index = len(map_vertices)
                            map_vertices.append(mapping.vertices[map_index])
                            corner_clones[key] = clone_index
                        cloned_map_face.append(clone_index)
                    map_faces[face_index] = tuple(cloned_map_face)

                for loop in record["loops"]:
                    for _edge_index, start, end, owner in loop:
                        geometry_face = old_faces[owner]
                        map_face = mapping.faces[owner]
                        position = next((
                            index for index, value in enumerate(geometry_face)
                            if value == start and geometry_face[
                                (index + 1) % len(geometry_face)] == end
                        ), None)
                        if position is None:
                            raise ValueError(
                                "Inset Face MNMap boundary is invalid")
                        start_map = map_face[position]
                        end_map = map_face[
                            (position + 1) % len(map_face)]
                        map_faces.append((
                            start_map, end_map,
                            corner_clones[(end, end_map)],
                            corner_clones[(start, start_map)],
                        ))
            maps[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))

        candidate = MNMeshState(
            vertices=new_vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map

    def bevel_faces(
            self, selected_face_indices: Sequence[int], *, height: float,
            outline: float, mode: str = "GROUP") -> None:
        """Replay MAX Edit Poly face Bevel with stable MNMesh slots.

        A committed face Bevel is an extrusion whose cloned cap is moved by
        ``height`` and offset in its own plane by ``outline``.  MAX preserves
        the selected face slots, appends the cap vertices in lowest-boundary-
        edge order, then appends cap and vertical edges.  Keeping that order is
        required because later saved Edit Poly BitArrays address the resulting
        component table directly.

        The verified histories use disconnected caps or Individual polygons.
        A connected GROUP region is rejected instead of inventing an ordering
        for MAX's internal dead edges.
        """
        try:
            height_value = float(height)
            outline_value = float(outline)
        except (TypeError, ValueError) as exc:
            raise ValueError("Bevel values must be numeric") from exc
        if not math.isfinite(height_value) or not math.isfinite(outline_value):
            raise ValueError("Bevel values must be finite")
        normalized_mode = str(mode).strip().upper()
        if normalized_mode not in {"GROUP", "LOCAL_NORMAL", "INDIVIDUAL"}:
            raise ValueError("Bevel mode is unsupported")

        selected = tuple(sorted(int(index)
                                for index in selected_face_indices))
        if not selected:
            raise ValueError("Bevel face selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Bevel face selection contains duplicates")
        if any(index < 0 or index >= len(self.faces) for index in selected):
            raise ValueError("Bevel face index is out of range")

        old_vertices = list(self.vertices)
        old_faces = list(self.faces)
        old_edges = list(self.edges or ())
        edge_index_by_key = {
            _edge_key(*edge): index for index, edge in enumerate(old_edges)
        }
        if normalized_mode != "INDIVIDUAL":
            owners: dict[EdgeKey, int] = {}
            for face_index in selected:
                face = old_faces[face_index]
                for start, end in zip(face, face[1:] + face[:1]):
                    key = _edge_key(start, end)
                    if key in owners:
                        raise ValueError(
                            "connected GROUP Bevel requires stable MN_DEAD "
                            "internal-edge support")
                    owners[key] = face_index

        new_vertices = list(old_vertices)
        new_faces = list(old_faces)
        new_material_ids = list(self.material_ids)
        new_smoothing_groups = list(self.smoothing_groups)
        new_edges = list(old_edges)
        map_vertices = {
            channel: list(mapping.vertices)
            for channel, mapping in self.map_channels.items()
        }
        map_faces = {
            channel: list(mapping.faces)
            for channel, mapping in self.map_channels.items()
        }

        for face_index in selected:
            face = old_faces[face_index]
            if len(face) < 3:
                raise ValueError("Bevel face is degenerate")
            normal = _face_normal(old_vertices, face)
            centroid = tuple(
                sum(old_vertices[index][axis] for index in face) / len(face)
                for axis in range(3))
            boundary_edge_indices = [
                edge_index_by_key[_edge_key(
                    face[position], face[(position + 1) % len(face)])]
                for position in range(len(face))
            ]
            first_position = min(
                range(len(face)), key=boundary_edge_indices.__getitem__)
            boundary_order = face[first_position:] + face[:first_position]

            clones = {}
            for position, source_index in enumerate(boundary_order):
                previous_index = boundary_order[position - 1]
                next_index = boundary_order[(position + 1) % len(boundary_order)]
                source = old_vertices[source_index]
                previous = old_vertices[previous_index]
                following = old_vertices[next_index]

                incoming = _normalize(tuple(
                    source[axis] - previous[axis] for axis in range(3)))
                outgoing = _normalize(tuple(
                    following[axis] - source[axis] for axis in range(3)))
                previous_inward = _normalize(_cross(normal, incoming))
                next_inward = _normalize(_cross(normal, outgoing))
                to_centroid = tuple(
                    centroid[axis] - source[axis] for axis in range(3))
                if sum(previous_inward[axis] * to_centroid[axis]
                       for axis in range(3)) < 0.0:
                    previous_inward = tuple(-value
                                            for value in previous_inward)
                if sum(next_inward[axis] * to_centroid[axis]
                       for axis in range(3)) < 0.0:
                    next_inward = tuple(-value for value in next_inward)
                cosine = sum(previous_inward[axis] * next_inward[axis]
                             for axis in range(3))
                denominator = 1.0 + cosine
                if denominator <= 1.0e-8:
                    raise ValueError("Bevel face has an opposing corner")
                # MAX's negative outline value moves the cap inward.
                inset = -outline_value
                delta = tuple(
                    (previous_inward[axis] + next_inward[axis]) *
                    inset / denominator + normal[axis] * height_value
                    for axis in range(3))
                clone_index = len(new_vertices)
                new_vertices.append(tuple(
                    source[axis] + delta[axis] for axis in range(3)))
                clones[source_index] = clone_index

            new_faces[face_index] = tuple(clones[index] for index in face)
            side_start = len(new_faces)
            for position, start in enumerate(boundary_order):
                end = boundary_order[(position + 1) % len(boundary_order)]
                new_faces.append((start, end, clones[end], clones[start]))
                new_material_ids.append(self.material_ids[face_index])
                new_smoothing_groups.append(
                    self.smoothing_groups[face_index])

            clone_loop = tuple(clones[index] for index in boundary_order)
            new_edges.extend(zip(
                clone_loop, clone_loop[1:] + clone_loop[:1]))
            new_edges.extend(
                (source, clones[source]) for source in boundary_order)

            for channel, mapping in self.map_channels.items():
                source_map_face = mapping.faces[face_index]
                if len(source_map_face) != len(face):
                    raise ValueError("Bevel map face degree differs from mesh")
                geometry_to_map = dict(zip(face, source_map_face))
                clone_map = {}
                for source_index in boundary_order:
                    source_map_index = geometry_to_map[source_index]
                    clone_map[source_index] = len(map_vertices[channel])
                    map_vertices[channel].append(
                        mapping.vertices[source_map_index])
                map_faces[channel][face_index] = tuple(
                    clone_map[index] for index in face)
                for position, start in enumerate(boundary_order):
                    end = boundary_order[(position + 1) % len(boundary_order)]
                    map_faces[channel].append((
                        geometry_to_map[start], geometry_to_map[end],
                        clone_map[end], clone_map[start]))

        maps = {
            channel: MNMapChannel(
                vertices=tuple(map_vertices[channel]),
                faces=tuple(map_faces[channel]))
            for channel in self.map_channels
        }
        candidate = MNMeshState(
            vertices=new_vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map

    def append_operand(self, operand: MNMeshOperand) -> AttachResult:
        """Append one disconnected Attach operand without renumbering target.

        The ``0x0E00`` mesh is serialized in operation-local coordinates and
        owns an explicit edge table, so all component arrays only need the
        target's current offsets.  UV/map channels are returned in
        :class:`AttachResult`; the future importer integration can merge them
        with its target channels without coupling this pure module to Blender.
        """
        if not isinstance(operand, MNMeshOperand):
            raise TypeError("Attach requires an MNMeshOperand")
        operand.validate()
        vertex_offset = len(self.vertices)
        edge_offset = len(self.edges or ())
        face_offset = len(self.faces)
        vertices = list(self.vertices) + list(operand.vertices)
        faces = list(self.faces) + [
            tuple(vertex_offset + index for index in face)
            for face in operand.faces
        ]
        edges = list(self.edges or ()) + [
            (vertex_offset + start, vertex_offset + end)
            for start, end in operand.edges
        ]
        material_ids = list(self.material_ids) + list(
            operand.material_ids or (0,) * len(operand.faces))
        smoothing_groups = list(self.smoothing_groups) + list(
            operand.smoothing_groups or (0,) * len(operand.faces))
        face_diagonals = list(
            self.face_diagonals or [()] * len(self.faces))
        face_diagonals.extend(
            operand.face_diagonals or ((),) * len(operand.faces))
        # MAX Attach keeps the union of the target and operand map-channel
        # domains.  For positive channels MAX synthesizes a missing side from
        # that side's geometry vertices; channel zero uses a default colour
        # vertex.  Silently dropping the channel (or leaving its face array
        # shorter than geometry) makes the completed MNMesh invalid and used
        # to stop Edit Poly replay here.
        map_channels: dict[int, MNMapChannel] = {}
        for channel in sorted(set(self.map_channels) |
                              set(operand.map_channels)):
            target_map = self.map_channels.get(channel)
            operand_map = operand.map_channels.get(channel)
            map_vertices: list[Vector3] = []
            map_faces: list[Face] = []

            if target_map is None:
                if channel > 0:
                    # Native MNMesh Attach synthesizes an absent positive map
                    # channel from that side's geometry vertices.  The
                    # Locitane operand has no 0x0124/0x0128/0x012B leaves,
                    # yet 3ds Max emits exactly its 2602 object-local points
                    # as channel-1 map vertices.  A single (0,0,0) sentinel
                    # collapses every UV corner and visibly breaks the cap.
                    map_vertices.extend(self.vertices)
                    map_faces.extend(tuple(face) for face in self.faces)
                else:
                    map_vertices.append((0.0, 0.0, 0.0))
                    map_faces.extend(
                        tuple(0 for _index in face) for face in self.faces)
            else:
                map_vertices.extend(target_map.vertices)
                map_faces.extend(target_map.faces)

            if operand_map is None:
                if channel > 0:
                    map_offset = len(map_vertices)
                    map_vertices.extend(operand.vertices)
                    map_faces.extend(
                        tuple(map_offset + index for index in face)
                        for face in operand.faces)
                else:
                    default_index = len(map_vertices)
                    map_vertices.append((0.0, 0.0, 0.0))
                    map_faces.extend(
                        tuple(default_index for _index in face)
                        for face in operand.faces)
            else:
                map_offset = len(map_vertices)
                map_vertices.extend(operand_map.vertices)
                map_faces.extend(
                    tuple(map_offset + index for index in face)
                    for face in operand_map.faces)

            map_channels[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))

        candidate = MNMeshState(
            vertices=vertices,
            faces=faces,
            edges=edges,
            material_ids=material_ids,
            smoothing_groups=smoothing_groups,
            map_channels=map_channels,
            face_diagonals=face_diagonals,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return AttachResult(
            vertex_offset=vertex_offset,
            edge_offset=edge_offset,
            face_offset=face_offset,
            appended_vertices=tuple(range(
                vertex_offset, len(self.vertices))),
            appended_edges=tuple(range(edge_offset, len(self.edges or ()))),
            appended_faces=tuple(range(face_offset, len(self.faces))),
            map_channels=dict(operand.map_channels),
        )

    def chamfer_vertices(
            self, selected_vertex_indices: Sequence[int], *, amount: float,
            open_chamfer: bool = False) -> None:
        """Replay MAX's legacy (zero-segment) vertex chamfer.

        Each selected vertex is replaced by one incidence vertex per attached
        edge.  Its original slot is retained for the incoming edge of the
        lowest-index incident face; the remaining incidence vertices append
        while walking the closed face fan.  Original edge and face slots stay
        stable, cap edges and one cap face per selected vertex append last.
        """
        try:
            distance = float(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("Chamfer Vertex amount must be numeric") from exc
        if not math.isfinite(distance) or distance < 0.0:
            raise ValueError(
                "Chamfer Vertex amount must be a finite nonnegative value")
        if open_chamfer:
            raise ValueError("open Chamfer Vertex is not yet supported")

        selected = tuple(sorted(int(index)
                                for index in selected_vertex_indices))
        if not selected:
            raise ValueError("Chamfer Vertex selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Chamfer Vertex selection contains duplicates")
        if any(index < 0 or index >= len(self.vertices)
               for index in selected):
            raise ValueError("Chamfer Vertex index is out of range")

        old_vertices = list(self.vertices)
        old_faces = list(self.faces)
        old_edges = list(self.edges or ())
        edge_index_by_key = {
            _edge_key(*edge): index for index, edge in enumerate(old_edges)
        }
        if len(edge_index_by_key) != len(old_edges):
            raise ValueError("Chamfer Vertex explicit edge array aliases edges")

        edge_faces: dict[EdgeKey, list[int]] = {}
        for face_index, face in enumerate(old_faces):
            for start, end in zip(face, face[1:] + face[:1]):
                edge_faces.setdefault(
                    _edge_key(start, end), []).append(face_index)

        def face_vertex_edges(
                face_index: int, vertex_index: int) -> tuple[EdgeKey, EdgeKey]:
            face = old_faces[face_index]
            positions = [
                position for position, value in enumerate(face)
                if value == vertex_index
            ]
            if len(positions) != 1:
                raise ValueError(
                    "Chamfer Vertex face does not contain one vertex corner")
            position = positions[0]
            return (
                _edge_key(face[position - 1], vertex_index),
                _edge_key(vertex_index,
                          face[(position + 1) % len(face)]),
            )

        selected_set = set(selected)
        rings: dict[int, tuple[EdgeKey, ...]] = {}
        for vertex_index in selected:
            incident_faces = sorted(
                face_index for face_index, face in enumerate(old_faces)
                if vertex_index in face
            )
            if len(incident_faces) < 2:
                raise ValueError(
                    "Chamfer Vertex requires a closed manifold vertex fan")
            incident_edges = {
                _edge_key(*edge) for edge in old_edges
                if vertex_index in edge
            }
            if not incident_edges:
                raise ValueError("Chamfer Vertex has no incident edges")
            if any(len(edge_faces.get(key, ())) != 2
                   for key in incident_edges):
                raise ValueError(
                    "Chamfer Vertex requires a closed manifold vertex fan")

            seed_face = incident_faces[0]
            seed_incoming, _seed_outgoing = face_vertex_edges(
                seed_face, vertex_index)
            external_edges = []
            for key in incident_edges:
                start, end = old_edges[edge_index_by_key[key]]
                other_index = end if start == vertex_index else start
                if other_index not in selected_set:
                    external_edges.append(key)
            # When the selection is a previously chamfered cap, each selected
            # vertex normally has one edge leading back to untouched mesh.
            # MAX preserves the old MNVert slot on that external incidence;
            # using the lowest-face corner instead shifts every later vertex
            # BitArray around the cap.
            start_edge = (
                external_edges[0] if len(external_edges) == 1
                else seed_incoming)
            outgoing_owners = [
                face_index for face_index in edge_faces[start_edge]
                if face_vertex_edges(face_index, vertex_index)[1] ==
                start_edge
            ]
            if len(outgoing_owners) != 1:
                raise ValueError(
                    "Chamfer Vertex fan has inconsistent face winding")
            current_face = outgoing_owners[0]
            current_edge = start_edge
            ring = [start_edge]
            visited_faces = set()
            while True:
                if current_face in visited_faces:
                    raise ValueError(
                        "Chamfer Vertex incident face fan is not a cycle")
                visited_faces.add(current_face)
                first_edge, second_edge = face_vertex_edges(
                    current_face, vertex_index)
                if current_edge == first_edge:
                    next_edge = second_edge
                elif current_edge == second_edge:
                    next_edge = first_edge
                else:
                    raise ValueError(
                        "Chamfer Vertex face fan lost its incident edge")
                if next_edge == start_edge:
                    break
                ring.append(next_edge)
                next_owners = edge_faces[next_edge]
                current_face = (
                    next_owners[1] if next_owners[0] == current_face
                    else next_owners[0])
                current_edge = next_edge
            if set(ring) != incident_edges:
                raise ValueError(
                    "Chamfer Vertex face fan omits incident edges")
            rings[vertex_index] = tuple(ring)

        new_vertices = list(old_vertices)
        incidence: dict[tuple[int, EdgeKey], int] = {}
        edge_factors: dict[tuple[int, EdgeKey], float] = {}
        for vertex_index in selected:
            source = old_vertices[vertex_index]
            for position, key in enumerate(rings[vertex_index]):
                start, end = old_edges[edge_index_by_key[key]]
                other_index = end if start == vertex_index else start
                other = old_vertices[other_index]
                delta = tuple(
                    other[axis] - source[axis] for axis in range(3))
                edge_length = math.sqrt(sum(value * value for value in delta))
                if edge_length <= 1.0e-12:
                    # MAX retains coincident cap edges created by an earlier
                    # zero-amount vertex chamfer.  A following chamfer can
                    # select those vertices again; its cut on a zero-length
                    # incidence stays at the source point while the other
                    # incidences move normally.
                    factor = 0.0
                else:
                    factor = min(distance / edge_length, 1.0)
                edge_factors[(vertex_index, key)] = factor
                incidence_index = (
                    vertex_index if position == 0 else len(new_vertices))
                if position:
                    new_vertices.append((0.0, 0.0, 0.0))
                new_vertices[incidence_index] = tuple(
                    source[axis] + delta[axis] * factor
                    for axis in range(3))
                incidence[(vertex_index, key)] = incidence_index

        new_faces: list[Face] = []
        for face in old_faces:
            expanded = []
            for position, vertex_index in enumerate(face):
                if vertex_index not in selected_set:
                    expanded.append(vertex_index)
                    continue
                incoming = _edge_key(face[position - 1], vertex_index)
                outgoing = _edge_key(
                    vertex_index, face[(position + 1) % len(face)])
                expanded.extend((
                    incidence[(vertex_index, incoming)],
                    incidence[(vertex_index, outgoing)],
                ))
            new_faces.append(tuple(expanded))

        new_material_ids = list(self.material_ids)
        new_smoothing_groups = list(self.smoothing_groups)
        for vertex_index in selected:
            new_faces.append(tuple(
                incidence[(vertex_index, key)]
                for key in rings[vertex_index]))
            incident_faces = [
                face_index for face_index, face in enumerate(old_faces)
                if vertex_index in face
            ]
            new_material_ids.append(
                self.material_ids[min(incident_faces)])
            smoothing = 0xFFFFFFFF
            for face_index in incident_faces:
                smoothing &= self.smoothing_groups[face_index]
            new_smoothing_groups.append(smoothing)

        new_edges = list(old_edges)
        for edge_index, (start, end) in enumerate(old_edges):
            key = _edge_key(start, end)
            replacement_start = (
                incidence[(start, key)] if start in selected_set else start)
            replacement_end = (
                incidence[(end, key)] if end in selected_set else end)
            new_edges[edge_index] = (replacement_start, replacement_end)
        for vertex_index in selected:
            cap_loop = tuple(
                incidence[(vertex_index, key)]
                for key in rings[vertex_index])
            new_edges.extend(zip(
                cap_loop, cap_loop[1:] + cap_loop[:1]))

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            if len(mapping.faces) != len(old_faces):
                raise ValueError(
                    "Chamfer Vertex MNMap face count differs from geometry")
            map_vertices = list(mapping.vertices)
            map_faces: list[Face] = []
            map_incidence: dict[
                tuple[int, EdgeKey, int, int], int
            ] = {}

            def map_cut(
                    vertex_index: int, neighbor_index: int,
                    source_map_index: int, neighbor_map_index: int) -> int:
                key = _edge_key(vertex_index, neighbor_index)
                cache_key = (
                    vertex_index, key, source_map_index, neighbor_map_index)
                cached = map_incidence.get(cache_key)
                if cached is not None:
                    return cached
                factor = edge_factors[(vertex_index, key)]
                source_map = mapping.vertices[source_map_index]
                neighbor_map = mapping.vertices[neighbor_map_index]
                result = len(map_vertices)
                map_vertices.append(tuple(
                    source_map[axis] +
                    (neighbor_map[axis] - source_map[axis]) * factor
                    for axis in range(3)))
                map_incidence[cache_key] = result
                return result

            for face_index, face in enumerate(old_faces):
                source_map_face = mapping.faces[face_index]
                if len(source_map_face) != len(face):
                    raise ValueError(
                        "Chamfer Vertex MNMap degree differs from geometry")
                expanded_map = []
                for position, vertex_index in enumerate(face):
                    source_map_index = source_map_face[position]
                    if vertex_index not in selected_set:
                        expanded_map.append(source_map_index)
                        continue
                    previous_position = (position - 1) % len(face)
                    next_position = (position + 1) % len(face)
                    expanded_map.extend((
                        map_cut(
                            vertex_index, face[previous_position],
                            source_map_index,
                            source_map_face[previous_position]),
                        map_cut(
                            vertex_index, face[next_position],
                            source_map_index,
                            source_map_face[next_position]),
                    ))
                map_faces.append(tuple(expanded_map))

            for vertex_index in selected:
                cap_map = []
                for edge_key in rings[vertex_index]:
                    candidates = [
                        map_index
                        for cache_key, map_index in map_incidence.items()
                        if cache_key[0] == vertex_index and
                        cache_key[1] == edge_key
                    ]
                    if not candidates:
                        raise ValueError(
                            "Chamfer Vertex MNMap cap is incomplete")
                    cap_map.append(min(candidates))
                map_faces.append(tuple(cap_map))
            maps[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))

        candidate = MNMeshState(
            vertices=new_vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map


    def connect_quad_edges(
            self, selected_edge_indices: Sequence[int], *, segments: int = 1,
            pinch: int = 0, slide: int = 0) -> ConnectResult:
        """Connect selected edges across open or closed polygon strips.

        Existing component indices are retained.  Every selected edge keeps
        its original array slot for the first split piece; remaining pieces
        are appended in selection order, followed by face-interior connection
        edges in original face order.  This explicit provenance is the basis
        for decoding later MAX BitArray selections without consulting Blender
        edge order.

        For one segment, MAX orients nonzero Slide from the first serialized
        selected edge.  Its stored-edge interpolation factor is
        ``(100 + slide) / 200``.  Across each affected face the factors of the
        two selected edges, measured in face-loop direction, are complements;
        propagating that constraint around each closed edge ring reproduces
        the alternating stored-edge factors independently of endpoint order.

        The one-segment path supports arbitrary polygon degree with exactly
        two selected boundary edges per affected face.  Multi-segment paths
        use the same verified opposing-quad strip allocation and require zero
        Slide.
        Boundary faces may contain only one selected edge; MAX still splits
        that edge and inserts its cut vertices into the retained polygon.
        Pinch must be zero.
        """
        if not isinstance(segments, int) or segments < 1:
            raise ValueError("Connect Edge requires one or more segments")
        if pinch != 0:
            raise ValueError("Connect Edge pinch is not implemented")
        if not isinstance(slide, int) or not -100 <= slide <= 100:
            raise ValueError(
                "Connect Edge slide must be an integer from -100 to 100")
        if segments != 1 and slide != 0:
            raise ValueError(
                "Connect Edge nonzero slide requires one segment")
        assert self.edges is not None
        selected = tuple(int(index) for index in selected_edge_indices)
        if not selected:
            raise ValueError("Connect Edge selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Connect Edge selection contains duplicates")
        if any(index < 0 or index >= len(self.edges) for index in selected):
            raise ValueError("Connect Edge index is out of range")

        old_vertices = list(self.vertices)
        old_faces = list(self.faces)
        old_edges = list(self.edges)
        old_map_channels = dict(self.map_channels)
        selected_keys = {
            _edge_key(*old_edges[index]): index for index in selected
        }
        if len(selected_keys) != len(selected):
            raise ValueError("Connect Edge selection aliases an edge")
        expected_edge_use_count = {key: 0 for key in selected_keys}
        for face in old_faces:
            for position, face_start in enumerate(face):
                key = _edge_key(
                    face_start, face[(position + 1) % len(face)])
                if key in expected_edge_use_count:
                    expected_edge_use_count[key] += 1
        if any(count == 0 for count in expected_edge_use_count.values()):
            raise ValueError(
                "Connect Edge selection contains an edge without a face")

        # Resolve one-segment Slide before allocating any geometry.  A graph
        # node is a selected explicit edge; every affected face constrains its
        # two nodes to complementary factors in that face's loop direction.
        # Disconnected closed rings are seeded independently in serialized
        # selection order, as MAX does for a BitArray selection.
        slide_factors: dict[int, float] = {}
        if segments == 1 and slide != 0:
            adjacency: dict[int, list[tuple[int, bool, bool]]] = {
                edge_index: [] for edge_index in selected
            }
            slide_edge_use_count = {
                edge_index: 0 for edge_index in selected
            }
            for face in old_faces:
                face_selected: list[tuple[int, bool]] = []
                for position, face_start in enumerate(face):
                    face_end = face[(position + 1) % len(face)]
                    edge_index = selected_keys.get(
                        _edge_key(face_start, face_end))
                    if edge_index is None:
                        continue
                    stored_start, stored_end = old_edges[edge_index]
                    if (stored_start, stored_end) == (face_start, face_end):
                        stored_matches_face = True
                    elif ((stored_start, stored_end) ==
                          (face_end, face_start)):
                        stored_matches_face = False
                    else:  # Defensive: selected_keys already proves equality.
                        raise ValueError(
                            "face edge does not match explicit edge array")
                    face_selected.append(
                        (edge_index, stored_matches_face))
                if not face_selected:
                    continue
                if len(face_selected) != 2:
                    raise ValueError(
                        "Connect Edge requires two selected edges per face")
                (first_edge, first_same), (second_edge, second_same) = (
                    face_selected)
                adjacency[first_edge].append(
                    (second_edge, first_same, second_same))
                adjacency[second_edge].append(
                    (first_edge, second_same, first_same))
                slide_edge_use_count[first_edge] += 1
                slide_edge_use_count[second_edge] += 1
            if any(count != 2
                   for count in slide_edge_use_count.values()):
                raise ValueError(
                    "Connect Edge selection does not form a closed polygon "
                    "ring")

            seed_factor = (100.0 + float(slide)) / 200.0
            for seed_edge in selected:
                if seed_edge in slide_factors:
                    continue
                slide_factors[seed_edge] = seed_factor
                pending = [seed_edge]
                while pending:
                    current_edge = pending.pop()
                    current_stored_factor = slide_factors[current_edge]
                    for (other_edge, current_same,
                         other_same) in adjacency[current_edge]:
                        current_face_factor = (
                            current_stored_factor if current_same
                            else 1.0 - current_stored_factor)
                        other_face_factor = 1.0 - current_face_factor
                        other_stored_factor = (
                            other_face_factor if other_same
                            else 1.0 - other_face_factor)
                        previous = slide_factors.get(other_edge)
                        if previous is not None:
                            if abs(previous - other_stored_factor) > 1.0e-7:
                                raise ValueError(
                                    "Connect Edge ring has inconsistent "
                                    "orientation")
                            continue
                        slide_factors[other_edge] = other_stored_factor
                        pending.append(other_edge)

        # Build all output arrays off to the side.  Validation failure therefore
        # cannot leave the live state partially modified.
        new_vertices = list(old_vertices)
        cuts_by_key: dict[
            EdgeKey, tuple[int, int, tuple[int, ...]]
        ] = {}
        new_vertices_by_edge: dict[int, tuple[int, ...]] = {}
        for edge_index in selected:
            start, end = old_edges[edge_index]
            point_a = old_vertices[start]
            point_b = old_vertices[end]
            cuts = []
            for cut_index in range(1, segments + 1):
                if segments == 1 and slide != 0:
                    factor = slide_factors[edge_index]
                else:
                    factor = cut_index / float(segments + 1)
                cuts.append(len(new_vertices))
                new_vertices.append((
                    point_a[0] + (point_b[0] - point_a[0]) * factor,
                    point_a[1] + (point_b[1] - point_a[1]) * factor,
                    point_a[2] + (point_b[2] - point_a[2]) * factor,
                ))
            cut_tuple = tuple(cuts)
            cuts_by_key[_edge_key(start, end)] = (start, end, cut_tuple)
            new_vertices_by_edge[edge_index] = cut_tuple

        def directed_cuts(key: EdgeKey,
                          start: int, end: int) -> list[int]:
            stored_start, stored_end, cuts = cuts_by_key[key]
            if (start, end) == (stored_start, stored_end):
                return list(cuts)
            if (start, end) == (stored_end, stored_start):
                return list(reversed(cuts))
            raise ValueError("face edge does not match explicit edge array")

        # MAX retains one strip in every original face slot and appends the
        # remaining strips after the complete original face array.  Replacing
        # each face with all strips inline changes later face selections.
        new_faces: list[Face] = list(old_faces)
        new_material_ids: list[int] = list(self.material_ids)
        new_smoothing_groups: list[int] = list(self.smoothing_groups)
        appended_faces: list[Face] = []
        appended_material_ids: list[int] = []
        appended_smoothing_groups: list[int] = []
        affected_faces: list[int] = []
        connection_edges: list[Edge] = []
        edge_use_count = {key: 0 for key in cuts_by_key}
        # Per-face split provenance is also used to replay every MNMap face.
        # Geometry edges can be shared while UV edges are seamed, so map cuts
        # are intentionally allocated per face instead of assuming that their
        # vertex sharing matches MNMesh geometry sharing.
        split_records: list[tuple[int, tuple[int, int], int, int]] = []
        single_edge_records: list[tuple[int, int]] = []

        for face_index, face in enumerate(old_faces):
            selected_positions: list[tuple[int, EdgeKey]] = []
            for position, start in enumerate(face):
                end = face[(position + 1) % len(face)]
                key = _edge_key(start, end)
                if key in cuts_by_key:
                    selected_positions.append((position, key))

            if not selected_positions:
                continue
            if len(selected_positions) > 2:
                raise ValueError(
                    "Connect Edge supports at most two selected edges per "
                    "face")

            affected_faces.append(face_index)
            if len(selected_positions) == 1:
                position, key = selected_positions[0]
                expanded: list[int] = []
                for loop_position, start in enumerate(face):
                    end = face[(loop_position + 1) % len(face)]
                    expanded.append(start)
                    loop_key = _edge_key(start, end)
                    if loop_key == key:
                        expanded.extend(directed_cuts(
                            loop_key, start, end))
                new_faces[face_index] = tuple(expanded)
                single_edge_records.append((face_index, position))
                edge_use_count[key] += 1
                continue

            if segments == 1:
                expanded: list[int] = []
                cut_positions: list[int] = []
                selected_face_keys: list[EdgeKey] = []
                for position, start in enumerate(face):
                    end = face[(position + 1) % len(face)]
                    key = _edge_key(start, end)
                    expanded.append(start)
                    if key in cuts_by_key:
                        cut_positions.append(len(expanded))
                        expanded.extend(directed_cuts(key, start, end))
                        selected_face_keys.append(key)
                first, second = cut_positions
                first_cut = expanded[first]
                second_cut = expanded[second]
                appended_faces.append(tuple(expanded[first:second + 1]))
                retained = expanded[second:] + expanded[:first + 1]
                if face[0] not in retained:
                    raise ValueError(
                        "Connect Edge retained face lost its circular start")
                start = retained.index(face[0])
                new_faces[face_index] = tuple(
                    retained[start:] + retained[:start])
                split_records.append((
                    face_index,
                    (selected_positions[0][0], selected_positions[1][0]),
                    start,
                    0,
                ))
                appended_material_ids.append(
                    self.material_ids[face_index])
                appended_smoothing_groups.append(
                    self.smoothing_groups[face_index])
                connection_edges.append((first_cut, second_cut))
                for key in selected_face_keys:
                    edge_use_count[key] += 1
                continue

            if (len(face) != 4 or
                    (selected_positions[1][0] -
                     selected_positions[0][0]) != 2):
                raise ValueError(
                    "Connect Edge requires opposite selected edges on quads")

            first_position, first_key = selected_positions[0]
            second_position, second_key = selected_positions[1]
            first_start = face[first_position]
            first_end = face[(first_position + 1) % 4]
            second_start = face[second_position]
            second_end = face[(second_position + 1) % 4]
            first_path = [first_start]
            first_path.extend(directed_cuts(
                first_key, first_start, first_end))
            first_path.append(first_end)
            second_path = [second_start]
            second_path.extend(directed_cuts(
                second_key, second_start, second_end))
            second_path.append(second_end)
            second_path.reverse()

            strips = []
            for strip in range(segments + 1):
                strips.append((
                    first_path[strip], first_path[strip + 1],
                    second_path[strip + 1], second_path[strip],
                ))
            retained_index = segments // 2
            retained = strips[retained_index]
            retained_rotation = 0
            if face[0] in retained:
                retained_rotation = retained.index(face[0])
                retained = (
                    retained[retained_rotation:] +
                    retained[:retained_rotation])
            new_faces[face_index] = retained
            split_records.append((
                face_index,
                (first_position, second_position),
                retained_rotation,
                retained_index,
            ))
            append_order = (
                list(range(retained_index + 1, segments + 1)) +
                list(range(retained_index))
            )
            for strip_index in append_order:
                appended = strips[strip_index]
                # When the retained slot is an interior strip, MAX rotates
                # lower-side strips across the opposite corners.
                if strip_index < retained_index:
                    appended = appended[2:] + appended[:2]
                appended_faces.append(appended)
            appended_material_ids.extend(
                [self.material_ids[face_index]] * segments)
            appended_smoothing_groups.extend(
                [self.smoothing_groups[face_index]] * segments)
            for order, cut_index in enumerate(
                    range(segments, 0, -1)):
                if order % 2:
                    connection_edges.append((
                        second_path[cut_index], first_path[cut_index]))
                else:
                    connection_edges.append((
                        first_path[cut_index], second_path[cut_index]))
            edge_use_count[first_key] += 1
            edge_use_count[second_key] += 1

        new_faces.extend(appended_faces)
        new_material_ids.extend(appended_material_ids)
        new_smoothing_groups.extend(appended_smoothing_groups)

        if any(edge_use_count[key] != expected_edge_use_count[key]
               for key in edge_use_count):
            raise ValueError(
                "Connect Edge selection could not be replayed across every "
                "owning face")

        # Preserve every old edge index.  A selected edge's original slot is
        # its first piece; the other pieces and then the across-face edges are
        # appended deterministically.
        new_edges = list(old_edges)
        split_tail_edges: list[Edge] = []
        for edge_index in selected:
            start, end = old_edges[edge_index]
            cuts = new_vertices_by_edge[edge_index]
            path = (start,) + cuts + (end,)
            new_edges[edge_index] = (path[0], path[1])
            split_tail_edges.extend(zip(path[1:-1], path[2:]))
        appended_start = len(new_edges)
        new_edges.extend(split_tail_edges)
        new_edges.extend(connection_edges)

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in old_map_channels.items():
            if len(mapping.faces) != len(old_faces):
                raise ValueError(
                    "Connect Edge MNMap face count differs from geometry")
            map_vertices = list(mapping.vertices)
            map_faces = list(mapping.faces)
            appended_map_faces: list[Face] = []

            for face_index, position in single_edge_records:
                geometry_face = old_faces[face_index]
                map_face = mapping.faces[face_index]
                if len(map_face) != len(geometry_face):
                    raise ValueError(
                        "Connect Edge MNMap face degree differs from geometry")
                geometry_start = geometry_face[position]
                geometry_end = geometry_face[
                    (position + 1) % len(geometry_face)]
                edge_index = selected_keys[
                    _edge_key(geometry_start, geometry_end)]
                stored_start, stored_end = old_edges[edge_index]
                map_start_index = map_face[position]
                map_end_index = map_face[(position + 1) % len(map_face)]
                map_start = mapping.vertices[map_start_index]
                map_end = mapping.vertices[map_end_index]
                map_cuts = []
                for cut_index in range(1, segments + 1):
                    if segments == 1 and slide != 0:
                        factor = slide_factors[edge_index]
                        if ((stored_start, stored_end) ==
                                (geometry_end, geometry_start)):
                            factor = 1.0 - factor
                    else:
                        factor = cut_index / float(segments + 1)
                    map_cuts.append(len(map_vertices))
                    map_vertices.append(tuple(
                        map_start[axis] +
                        (map_end[axis] - map_start[axis]) * factor
                        for axis in range(3)))
                expanded_map: list[int] = []
                for loop_position, map_index in enumerate(map_face):
                    expanded_map.append(map_index)
                    if loop_position == position:
                        expanded_map.extend(map_cuts)
                map_faces[face_index] = tuple(expanded_map)

            for (face_index, positions, retained_rotation,
                 retained_index) in split_records:
                geometry_face = old_faces[face_index]
                map_face = mapping.faces[face_index]
                if len(map_face) != len(geometry_face):
                    raise ValueError(
                        "Connect Edge MNMap face degree differs from geometry")

                cut_indices_by_position: dict[int, tuple[int, ...]] = {}
                for position in positions:
                    geometry_start = geometry_face[position]
                    geometry_end = geometry_face[
                        (position + 1) % len(geometry_face)]
                    edge_index = selected_keys[
                        _edge_key(geometry_start, geometry_end)]
                    stored_start, stored_end = old_edges[edge_index]
                    map_start_index = map_face[position]
                    map_end_index = map_face[(position + 1) % len(map_face)]
                    map_start = mapping.vertices[map_start_index]
                    map_end = mapping.vertices[map_end_index]
                    cuts = []
                    for cut_index in range(1, segments + 1):
                        if segments == 1 and slide != 0:
                            factor = slide_factors[edge_index]
                            if ((stored_start, stored_end) ==
                                    (geometry_end, geometry_start)):
                                factor = 1.0 - factor
                        else:
                            factor = cut_index / float(segments + 1)
                        cuts.append(len(map_vertices))
                        map_vertices.append(tuple(
                            map_start[axis] +
                            (map_end[axis] - map_start[axis]) * factor
                            for axis in range(3)))
                    cut_indices_by_position[position] = tuple(cuts)

                if segments == 1:
                    expanded_map: list[int] = []
                    cut_positions = []
                    for position, map_index in enumerate(map_face):
                        expanded_map.append(map_index)
                        cuts = cut_indices_by_position.get(position)
                        if cuts is not None:
                            cut_positions.append(len(expanded_map))
                            expanded_map.extend(cuts)
                    first, second = cut_positions
                    appended_map_faces.append(tuple(
                        expanded_map[first:second + 1]))
                    retained_map = (
                        expanded_map[second:] + expanded_map[:first + 1])
                    retained_map = (
                        retained_map[retained_rotation:] +
                        retained_map[:retained_rotation])
                    map_faces[face_index] = tuple(retained_map)
                    continue

                first_position, second_position = positions
                first_path = [map_face[first_position]]
                first_path.extend(cut_indices_by_position[first_position])
                first_path.append(map_face[(first_position + 1) % 4])
                second_path = [map_face[second_position]]
                second_path.extend(cut_indices_by_position[second_position])
                second_path.append(map_face[(second_position + 1) % 4])
                second_path.reverse()
                strips = [
                    (first_path[strip], first_path[strip + 1],
                     second_path[strip + 1], second_path[strip])
                    for strip in range(segments + 1)
                ]
                retained_map = strips[retained_index]
                retained_map = (
                    retained_map[retained_rotation:] +
                    retained_map[:retained_rotation])
                map_faces[face_index] = retained_map
                append_order = (
                    list(range(retained_index + 1, segments + 1)) +
                    list(range(retained_index)))
                for strip_index in append_order:
                    appended_map = strips[strip_index]
                    if strip_index < retained_index:
                        appended_map = appended_map[2:] + appended_map[:2]
                    appended_map_faces.append(appended_map)

            map_faces.extend(appended_map_faces)
            maps[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))

        candidate = MNMeshState(
            vertices=new_vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return ConnectResult(
            selected_edges=selected,
            new_vertices_by_edge=new_vertices_by_edge,
            affected_faces=tuple(affected_faces),
            appended_edge_indices=tuple(range(
                appended_start, len(new_edges))),
        )

    def connect_vertices(
            self, selected_vertex_indices: Sequence[int]) -> None:
        """Split polygons between selected non-adjacent MAX vertices.

        The original MNFace slot retains the polygon containing its original
        first corner; the opposite polygon is appended after the complete old
        face array.  New diagonal MNEdges append in old face order.  This is
        the ordering produced by Edit Poly ``Connect Vertices`` and keeps
        later face/edge BitArrays stable.
        """
        selected = tuple(sorted(int(index)
                                for index in selected_vertex_indices))
        if not selected:
            raise ValueError("Connect Vertex selection is empty")
        if len(set(selected)) != len(selected):
            raise ValueError("Connect Vertex selection contains duplicates")
        if any(index < 0 or index >= len(self.vertices)
               for index in selected):
            raise ValueError("Connect Vertex index is out of range")

        selected_set = set(selected)
        old_faces = list(self.faces)
        old_edges = list(self.edges or ())
        old_edge_keys = {_edge_key(*edge) for edge in old_edges}
        new_faces = list(old_faces)
        new_material_ids = list(self.material_ids)
        new_smoothing_groups = list(self.smoothing_groups)
        appended_faces: list[Face] = []
        appended_material_ids: list[int] = []
        appended_smoothing_groups: list[int] = []
        diagonals: list[Edge] = []
        split_records: list[tuple[int, int, int, bool]] = []

        for face_index, face in enumerate(old_faces):
            positions = [
                position for position, vertex in enumerate(face)
                if vertex in selected_set
            ]
            if len(positions) < 2:
                continue
            if len(positions) > 2:
                raise ValueError(
                    "Connect Vertex has more than two selected corners in "
                    "one polygon")
            first_position, second_position = positions
            degree = len(face)
            if ((second_position - first_position) % degree in {1, degree - 1}):
                # An existing boundary edge makes Connect Vertices a no-op.
                continue
            first_vertex = face[first_position]
            second_vertex = face[second_position]
            diagonal_key = _edge_key(first_vertex, second_vertex)
            if diagonal_key in old_edge_keys or any(
                    _edge_key(*edge) == diagonal_key for edge in diagonals):
                continue

            forward = tuple(face[first_position:second_position + 1])
            backward = tuple(
                face[second_position:] + face[:first_position + 1])
            # Exactly one path contains the old circular start in its
            # interior, except when first_position is zero.  In that case the
            # forward path already starts at the preserved corner.
            if first_position == 0:
                retained = forward
                appended = backward
                retained_is_forward = True
            else:
                rotation = backward.index(face[0])
                retained = (
                    backward[rotation:] + backward[:rotation])
                appended = forward
                retained_is_forward = False
            if len(retained) < 3 or len(appended) < 3:
                raise ValueError("Connect Vertex produced a degenerate face")
            new_faces[face_index] = retained
            appended_faces.append(appended)
            appended_material_ids.append(self.material_ids[face_index])
            appended_smoothing_groups.append(
                self.smoothing_groups[face_index])
            diagonals.append((first_vertex, second_vertex))
            split_records.append((
                face_index, first_position, second_position,
                retained_is_forward))

        new_faces.extend(appended_faces)
        new_material_ids.extend(appended_material_ids)
        new_smoothing_groups.extend(appended_smoothing_groups)
        new_edges = old_edges + diagonals

        maps: dict[int, MNMapChannel] = {}
        for channel, mapping in self.map_channels.items():
            map_faces = list(mapping.faces)
            appended_map_faces: list[Face] = []
            for (face_index, first_position, second_position,
                 retained_is_forward) in split_records:
                geometry_face = old_faces[face_index]
                map_face = mapping.faces[face_index]
                if len(map_face) != len(geometry_face):
                    raise ValueError(
                        "Connect Vertex MNMap degree differs from geometry")
                forward = tuple(
                    map_face[first_position:second_position + 1])
                backward = tuple(
                    map_face[second_position:] +
                    map_face[:first_position + 1])
                if retained_is_forward:
                    map_faces[face_index] = forward
                    appended_map_faces.append(backward)
                else:
                    geometry_backward = tuple(
                        geometry_face[second_position:] +
                        geometry_face[:first_position + 1])
                    rotation = geometry_backward.index(geometry_face[0])
                    map_faces[face_index] = (
                        backward[rotation:] + backward[:rotation])
                    appended_map_faces.append(forward)
            map_faces.extend(appended_map_faces)
            maps[channel] = MNMapChannel(
                vertices=tuple(mapping.vertices), faces=tuple(map_faces))

        candidate = MNMeshState(
            vertices=self.vertices,
            faces=new_faces,
            edges=new_edges,
            material_ids=new_material_ids,
            smoothing_groups=new_smoothing_groups,
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map

    def chamfer_closed_quad_ring(
            self, selected_edge_indices: Sequence[int], *,
            amount: float) -> bool:
        """Chamfer one closed interior edge ring in MAX component order.

        The supported structural case is the ring produced by a one-segment
        Connect across a quad tube.  Each ring vertex has two selected-ring
        neighbours and exactly two non-ring neighbours, one on either side.
        MAX retains the lower-side vertex slots, appends one upper-side bank,
        keeps every old face slot, then appends the chamfer strip faces.
        """

        selected = tuple(int(index) for index in selected_edge_indices)
        if not selected or len(set(selected)) != len(selected):
            return False
        old_edges = list(self.edges or ())
        if any(index < 0 or index >= len(old_edges) for index in selected):
            return False
        try:
            distance = float(amount)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(distance) or distance <= 0.0:
            return False

        selected_pairs = [old_edges[index] for index in selected]
        ring_vertices = {value for edge in selected_pairs for value in edge}
        if len(ring_vertices) != len(selected_pairs):
            return False
        ring_degree = {value: 0 for value in ring_vertices}
        for start, end in selected_pairs:
            if start == end:
                return False
            ring_degree[start] += 1
            ring_degree[end] += 1
        if any(value != 2 for value in ring_degree.values()):
            return False

        outside: dict[int, tuple[int, int]] = {}
        for vertex in ring_vertices:
            neighbours = sorted({
                other
                for edge in old_edges if vertex in edge
                for other in edge
                if other != vertex and other not in ring_vertices
            })
            if len(neighbours) != 2:
                return False
            outside[vertex] = (neighbours[0], neighbours[1])

        # Verify that every selected edge owns one quad on either side and
        # that the two outside banks do not cross within a face.
        face_side: dict[int, int] = {}
        for face_index, face in enumerate(self.faces):
            selected_on_face = [value for value in face
                                if value in ring_vertices]
            if not selected_on_face:
                continue
            if len(selected_on_face) != 2 or len(face) != 4:
                return False
            side_values = set()
            for ring_vertex in selected_on_face:
                low, high = outside[ring_vertex]
                if low in face:
                    side_values.add(0)
                if high in face:
                    side_values.add(1)
            if len(side_values) != 1:
                return False
            face_side[face_index] = next(iter(side_values))
        if len(face_side) != len(selected_pairs) * 2:
            return False

        vertices = list(self.vertices)
        clone_by_vertex: dict[int, int] = {}
        for vertex in sorted(ring_vertices):
            point = self.vertices[vertex]
            low_index, high_index = outside[vertex]
            low = self.vertices[low_index]
            high = self.vertices[high_index]
            # Use the ordered adjacent-bank chord as the longitudinal
            # tangent.  A Connect ring may subsequently be transformed past
            # both neighbouring banks; moving "towards" each neighbour then
            # points in the same direction and collapses the chamfer.  MAX
            # still splits around the ring parameter, i.e. one point on each
            # signed side of this tangent.
            tangent = tuple(high[axis] - low[axis] for axis in range(3))
            length = math.sqrt(sum(value * value for value in tangent))
            if length <= 2.0 * distance + 1.0e-12:
                return False
            direction = tuple(value / length for value in tangent)
            vertices[vertex] = tuple(
                point[axis] - direction[axis] * distance
                for axis in range(3))
            clone_by_vertex[vertex] = len(vertices)
            vertices.append(tuple(
                point[axis] + direction[axis] * distance
                for axis in range(3)))

        faces = list(self.faces)
        for face_index, side in face_side.items():
            if side == 1:
                faces[face_index] = tuple(
                    clone_by_vertex.get(value, value)
                    for value in faces[face_index])

        appended_faces: list[Face] = []
        appended_materials: list[int] = []
        appended_smoothing: list[int] = []
        for start, end in selected_pairs:
            lower_owner = next((
                face_index for face_index, side in face_side.items()
                if side == 0 and start in self.faces[face_index]
                and end in self.faces[face_index]
            ), None)
            if lower_owner is None:
                return False
            lower_face = self.faces[lower_owner]
            direction = next((
                (lower_face[index], lower_face[(index + 1) % len(lower_face)])
                for index in range(len(lower_face))
                if {lower_face[index],
                    lower_face[(index + 1) % len(lower_face)]} ==
                {start, end}
            ), None)
            if direction is None:
                return False
            first, second = direction
            appended_faces.append((
                second, first, clone_by_vertex[first],
                clone_by_vertex[second]))
            appended_materials.append(self.material_ids[lower_owner])
            appended_smoothing.append(self.smoothing_groups[lower_owner])
        faces.extend(appended_faces)

        maps = {}
        for channel, mapping in self.map_channels.items():
            map_vertices = list(mapping.vertices)
            map_faces = list(mapping.faces)
            appended_map_faces = []
            for start, end in selected_pairs:
                lower_owner = next((
                    face_index for face_index, side in face_side.items()
                    if side == 0 and start in self.faces[face_index]
                    and end in self.faces[face_index]
                ), None)
                upper_owner = next((
                    face_index for face_index, side in face_side.items()
                    if side == 1 and start in self.faces[face_index]
                    and end in self.faces[face_index]
                ), None)
                if lower_owner is None or upper_owner is None:
                    return False
                lower_face = self.faces[lower_owner]
                direction = next((
                    (lower_face[index],
                     lower_face[(index + 1) % len(lower_face)])
                    for index in range(len(lower_face))
                    if {lower_face[index],
                        lower_face[(index + 1) % len(lower_face)]} ==
                    {start, end}
                ), None)
                if direction is None:
                    return False
                first, second = direction
                lower_indices = {
                    value: mapping.faces[lower_owner][corner]
                    for corner, value in enumerate(lower_face)
                }
                upper_face = self.faces[upper_owner]
                upper_indices = {
                    value: mapping.faces[upper_owner][corner]
                    for corner, value in enumerate(upper_face)
                }
                if (first not in lower_indices or second not in lower_indices or
                        first not in upper_indices or second not in upper_indices):
                    return False
                values = (
                    mapping.vertices[lower_indices[second]],
                    mapping.vertices[lower_indices[first]],
                    mapping.vertices[upper_indices[first]],
                    mapping.vertices[upper_indices[second]],
                )
                start_index = len(map_vertices)
                map_vertices.extend(values)
                appended_map_faces.append(tuple(
                    range(start_index, start_index + 4)))
            map_faces.extend(appended_map_faces)
            maps[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))

        selected_keys = {_edge_key(*edge) for edge in selected_pairs}
        edges: list[Edge] = []
        for start, end in old_edges:
            if _edge_key(start, end) in selected_keys:
                edges.append((start, end))
                continue
            replaced = []
            for value, other in ((start, end), (end, start)):
                if (value in ring_vertices and
                        outside[value][1] == other):
                    replaced.append(clone_by_vertex[value])
                else:
                    replaced.append(value)
            edges.append((replaced[0], replaced[1]))
        edges.extend((clone_by_vertex[start], clone_by_vertex[end])
                     for start, end in selected_pairs)
        edges.extend((vertex, clone_by_vertex[vertex])
                     for vertex in sorted(ring_vertices))

        candidate = MNMeshState(
            vertices=vertices,
            faces=faces,
            edges=edges,
            material_ids=list(self.material_ids) + appended_materials,
            smoothing_groups=(list(self.smoothing_groups) +
                              appended_smoothing),
            map_channels=maps,
        )
        self.vertices = candidate.vertices
        self.vertex_slot_map = candidate.vertex_slot_map
        self.faces = candidate.faces
        self.edges = candidate.edges
        self.edge_slot_map = candidate.edge_slot_map
        self.material_ids = candidate.material_ids
        self.smoothing_groups = candidate.smoothing_groups
        self.map_channels = candidate.map_channels
        self.face_diagonals = candidate.face_diagonals
        self.face_slot_map = candidate.face_slot_map
        return True
