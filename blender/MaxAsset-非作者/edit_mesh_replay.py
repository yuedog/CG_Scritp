# SPDX-License-Identifier: GPL-2.0-or-later
"""Validated replay of legacy Edit Mesh move/delete MeshDelta records.

Indices address the input TriObject, not an MNMesh's original polygon slots.
MAX moves the input vertices before deleting/compacting vertices and faces.
Never replay just the moves from a delta that also contains unknown edits.
"""

from dataclasses import dataclass
import math
import struct


def _raw(chunk):
    value = getattr(chunk, "data", b"")
    return bytes(value) if isinstance(value, (bytes, bytearray, memoryview)) else b""


def _descendants(chunk, kind):
    result = []
    pending = list(getattr(chunk, "children", ()))
    while pending:
        child = pending.pop()
        if getattr(child, "types", None) == kind:
            result.append(child)
        pending.extend(getattr(child, "children", ()))
    return result


def _uint(chunk):
    raw = _raw(chunk)
    if len(raw) != 4:
        raise ValueError("Edit Mesh count header is truncated")
    return struct.unpack("<I", raw)[0]


def _delete_mask(chunk, expected_count):
    children = list(getattr(chunk, "children", ()))
    if len(children) != 1 or children[0].types != 0x2700:
        raise ValueError("Edit Mesh deletion mask layout is unsupported")
    raw = _raw(children[0])
    if len(raw) < 4:
        raise ValueError("Edit Mesh deletion mask is truncated")
    count = struct.unpack_from("<I", raw)[0]
    if count != expected_count or len(raw) != 4 + (count + 7) // 8:
        raise ValueError("Edit Mesh deletion mask does not match its input domain")
    return tuple(index for index in range(count)
                 if raw[4 + index // 8] & (1 << (index % 8)))


@dataclass(frozen=True)
class EditMeshResult:
    vertices: list
    faces: list
    source_vertex_indices: list
    source_face_indices: list


@dataclass(frozen=True)
class EditMeshDelta:
    vertex_count: int
    face_count: int
    moves: tuple
    deleted_vertices: tuple
    deleted_faces: tuple

    @property
    def changes_topology(self):
        return bool(self.deleted_vertices or self.deleted_faces)

    def validate_counts(self, vertex_count, face_count):
        if (vertex_count, face_count) != (self.vertex_count, self.face_count):
            raise ValueError(
                "Edit Mesh input domain mismatch: expected %d vertices/%d triangles, "
                "got %d/%d" % (self.vertex_count, self.face_count,
                               vertex_count, face_count))

    def replay(self, vertices, faces):
        """Return a new compact domain; never mutate the caller's mesh."""
        self.validate_counts(len(vertices), len(faces))
        if any(len(face) != 3 for face in faces):
            raise ValueError("Edit Mesh requires the original TriObject face domain")
        removed_vertices = set(self.deleted_vertices)
        removed_faces = set(self.deleted_faces)
        face_indices = [i for i in range(len(faces)) if i not in removed_faces]
        if any(index in removed_vertices for i in face_indices for index in faces[i]):
            raise ValueError("Edit Mesh deletes a vertex still used by a surviving face")
        if any(index < 0 or index >= len(vertices)
               for i in face_indices for index in faces[i]):
            raise ValueError("Edit Mesh input contains invalid vertex indices")
        vertex_indices = [i for i in range(len(vertices)) if i not in removed_vertices]
        remap = {old: new for new, old in enumerate(vertex_indices)}
        moves = dict(self.moves)
        output_vertices = []
        for old in vertex_indices:
            point = vertices[old]
            delta = moves.get(old, (0.0, 0.0, 0.0))
            output_vertices.append(tuple(float(point[k]) + delta[k] for k in range(3)))
        return EditMeshResult(
            vertices=output_vertices,
            faces=[tuple(remap[index] for index in faces[i]) for i in face_indices],
            source_vertex_indices=vertex_indices,
            source_face_indices=face_indices,
        )


def decode_edit_mesh_delta(pipeline):
    if pipeline is None:
        raise ValueError("Edit Mesh LocalModData is unavailable")
    locals_ = _descendants(pipeline, 0x2512)
    if len(locals_) != 1:
        raise ValueError("Edit Mesh LocalModData is missing or ambiguous")
    local = locals_[0]
    if any(child.types not in {0x2740, 0x4000} for child in local.children):
        raise ValueError("Edit Mesh LocalModData contains unsupported records")
    containers = [child for child in local.children if child.types == 0x4000]
    if len(containers) != 1:
        raise ValueError("Edit Mesh MeshDelta is missing or ambiguous")
    fields = {}
    # 0x0300/0320/0324/0328 are map support/channel/input-count metadata.
    # 0x0400..0430 are output selection/hide state, NOT deletion masks.
    metadata = {0x0300, 0x0320, 0x0324, 0x0328}
    selection = {0x0400, 0x0410, 0x0420, 0x0430}
    supported = {0x0100, 0x0110, 0x0140, 0x0170, 0x0270} | metadata | selection
    for child in containers[0].children:
        kind = child.types
        if kind not in supported:
            raise ValueError("Edit Mesh contains unsupported MeshDelta record 0x%04X" % kind)
        if kind in metadata:
            _uint(child)
            continue
        if kind in selection:
            continue
        if kind in fields:
            raise ValueError("Edit Mesh MeshDelta contains duplicate records")
        fields[kind] = child
    if not {0x0100, 0x0110}.issubset(fields):
        raise ValueError("Edit Mesh input domain headers are missing")
    vertex_count, face_count = _uint(fields[0x0100]), _uint(fields[0x0110])
    moves = []
    if 0x0140 in fields:
        raw = _raw(fields[0x0140])
        if len(raw) < 4:
            raise ValueError("Edit Mesh vertex cache header is truncated")
        count = struct.unpack_from("<I", raw)[0]
        if len(raw) != 4 + count * 16:
            raise ValueError("Edit Mesh vertex cache size does not match its record count")
        used = set()
        for i in range(count):
            index, x, y, z = struct.unpack_from("<I3f", raw, 4 + i * 16)
            if index in used or index >= vertex_count:
                raise ValueError("Edit Mesh vertex cache contains invalid or duplicate indices")
            if not all(math.isfinite(value) for value in (x, y, z)):
                raise ValueError("Edit Mesh vertex cache contains non-finite deltas")
            used.add(index)
            moves.append((index, (x, y, z)))
    return EditMeshDelta(
        vertex_count, face_count, tuple(moves),
        _delete_mask(fields[0x0170], vertex_count) if 0x0170 in fields else (),
        _delete_mask(fields[0x0270], face_count) if 0x0270 in fields else (),
    )
