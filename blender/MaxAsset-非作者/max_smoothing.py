# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Translate 3ds Max face smoothing groups into Blender shading data.

3ds Max stores a 32-bit smoothing mask on every face.  Imported meshes retain
those masks, use Blender's averaged smooth normals on non-zero faces, and mark
disjoint group boundaries flat through a lightweight Geometry Nodes modifier.
Meshes without MAX smoothing data use Blender's native Smooth by Angle asset.

This module intentionally has no :mod:`bpy` dependency so its normal builder
can be covered by the regular Python unit suite.
"""

from __future__ import annotations

import math
MAX_SMOOTHING_ATTRIBUTE = "MAX Smoothing Group"
MAX_SMOOTHING_BOUNDARY_ATTRIBUTE = "MAX Smoothing Boundary"
MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE = "MAX Corner Normal"
MAX_SMOOTHING_APPLIED = "max_smoothing_groups_applied"
MAX_SMOOTHING_FACE_COUNT = "max_smoothing_group_face_count"
MAX_SMOOTHING_NONZERO_COUNT = "max_smoothing_group_nonzero_faces"
MAX_SMOOTHING_BOUNDARY_COUNT = "max_smoothing_group_boundary_edges"
MAX_SMOOTHING_EXACT_NORMALS = "max_smoothing_exact_corner_normals"
SMOOTHING_GROUPS_MISSING = "MISSING"
SMOOTHING_GROUPS_INVALID = "INVALID"
SMOOTHING_GROUPS_ZERO_MASK = "ZERO_MASK"
SMOOTHING_GROUPS_PRESENT = "MAX_GROUPS"
UINT32_MASK = 0xFFFFFFFF
_EPSILON_SQUARED = 1.0e-30


def fully_split_groups_use_angle_fallback(
        face_count, edge_count, nonzero_face_count, boundary_edge_count):
    """Return whether closed MAX groups split every adjacent face.

    This pattern carries no useful smooth fan: every polygon is smooth in
    isolation but every edge is hard. Blender's Shade Smooth followed by
    Smooth by Angle preserves hard corners at the configured angle while
    repairing nearly coplanar seams. Open meshes do not match because their
    perimeter edges are not smoothing-group boundaries.
    """

    try:
        faces = int(face_count)
        edges = int(edge_count)
        nonzero = int(nonzero_face_count)
        boundaries = int(boundary_edge_count)
    except (TypeError, ValueError, OverflowError):
        return False
    return (
        faces > 0
        and edges > 0
        and nonzero == faces
        and boundaries == edges
    )


def normalize_group(value):
    """Return one MAX smoothing-group value as an unsigned 32-bit mask."""

    return int(value) & UINT32_MASK


def signed_group(value):
    """Encode a MAX mask in Blender's signed 32-bit integer attribute."""

    value = normalize_group(value)
    return value - 0x100000000 if value >= 0x80000000 else value


def classify_max_smoothing_groups(smoothing_groups, face_count=None):
    """Classify source masks before choosing MAX groups or angle smoothing.

    A list containing only group zero is treated as no effective smoothing
    group.  This is deliberately different from a mixed list: zero-mask faces
    beside non-zero groups remain explicitly flat, matching 3ds Max.
    """

    if smoothing_groups is None:
        return SMOOTHING_GROUPS_MISSING
    try:
        values = list(smoothing_groups)
    except (TypeError, ValueError):
        return SMOOTHING_GROUPS_INVALID
    if not values:
        return SMOOTHING_GROUPS_MISSING
    if face_count is not None and len(values) != int(face_count):
        return SMOOTHING_GROUPS_INVALID
    try:
        masks = [normalize_group(value) for value in values]
    except (TypeError, ValueError, OverflowError):
        return SMOOTHING_GROUPS_INVALID
    return (
        SMOOTHING_GROUPS_PRESENT
        if any(masks) else SMOOTHING_GROUPS_ZERO_MASK)


def requires_corner_normals(smoothing_groups):
    """Return whether distinct MAX masks overlap on at least one bit.

    Identical or pairwise-disjoint groups map exactly to Blender smooth fans
    separated by flat boundaries. Distinct overlapping masks can merge
    transitively at a vertex and therefore require MAX's exact corner-normal
    calculation.
    """

    bit_owners = [None] * 32
    for mask in set(normalize_group(value) for value in smoothing_groups):
        if not mask:
            continue
        remaining = mask
        while remaining:
            least_bit = remaining & -remaining
            bit = least_bit.bit_length() - 1
            owner = bit_owners[bit]
            if owner is not None and owner != mask:
                return True
            bit_owners[bit] = mask
            remaining ^= least_bit
    return False


def _sub(first, second):
    return (
        float(first[0]) - float(second[0]),
        float(first[1]) - float(second[1]),
        float(first[2]) - float(second[2]),
    )


def _cross(first, second):
    return (
        first[1] * second[2] - first[2] * second[1],
        first[2] * second[0] - first[0] * second[2],
        first[0] * second[1] - first[1] * second[0],
    )


def _add(first, second):
    return (
        first[0] + second[0],
        first[1] + second[1],
        first[2] + second[2],
    )


def _normalize(vector, fallback=(0.0, 0.0, 1.0)):
    length_squared = sum(component * component for component in vector)
    if not math.isfinite(length_squared) or length_squared <= _EPSILON_SQUARED:
        return tuple(float(component) for component in fallback)
    inverse = 1.0 / math.sqrt(length_squared)
    return tuple(component * inverse for component in vector)


def polygon_surface_normal(vertices, face):
    """Return an unnormalized surface normal for a MAX polygon.

    A triangle uses the same cross product shown in Autodesk's SDK example.
    Fan summation extends that area-weighted result to planar MNMesh polygons.
    """

    if len(face) < 3:
        return (0.0, 0.0, 0.0)
    origin = vertices[int(face[0])]
    normal = (0.0, 0.0, 0.0)
    for index in range(1, len(face) - 1):
        first = _sub(vertices[int(face[index])], origin)
        second = _sub(vertices[int(face[index + 1])], origin)
        normal = _add(normal, _cross(first, second))
    return normal


def _vertex_components(incidents):
    """Return DSU roots for incident corners with overlapping MAX masks."""

    count = len(incidents)
    parent = list(range(count))
    rank = [0] * count

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first, second):
        first = find(first)
        second = find(second)
        if first == second:
            return
        if rank[first] < rank[second]:
            first, second = second, first
        parent[second] = first
        if rank[first] == rank[second]:
            rank[first] += 1

    # There are only 32 possible groups.  Joining through the first incident
    # corner seen for each bit gives the same transitive overlap merge as MAX's
    # RNormal/VNormal list without an O(valence^2) pair scan.
    bit_owner = [-1] * 32
    for incident_index, (_loop, _face, mask) in enumerate(incidents):
        if not mask:
            continue
        remaining = mask
        while remaining:
            least_bit = remaining & -remaining
            bit = least_bit.bit_length() - 1
            owner = bit_owner[bit]
            if owner < 0:
                bit_owner[bit] = incident_index
            else:
                union(incident_index, owner)
            remaining ^= least_bit
    return [find(index) for index in range(count)]


def build_corner_normals(vertices, faces, smoothing_groups):
    """Build one Blender loop normal for each MAX face corner.

    Surface normals remain unnormalized while they are accumulated, matching
    the area-weighted algorithm documented for 3ds Max.  Group zero is always
    flat and therefore receives its own face normal.
    """

    if len(faces) != len(smoothing_groups):
        raise ValueError("smoothing-group count does not match face count")

    vertex_count = len(vertices)
    masks = [normalize_group(value) for value in smoothing_groups]
    face_surface_normals = []
    face_unit_normals = []
    incidents = [[] for _ in range(vertex_count)]
    loop_count = 0

    for face_index, face in enumerate(faces):
        if len(face) < 3:
            raise ValueError("MAX smoothing face has fewer than three corners")
        for vertex_index in face:
            if int(vertex_index) < 0 or int(vertex_index) >= vertex_count:
                raise ValueError("MAX smoothing face references an invalid vertex")
        surface = polygon_surface_normal(vertices, face)
        unit = _normalize(surface)
        face_surface_normals.append(surface)
        face_unit_normals.append(unit)
        mask = masks[face_index]
        for vertex_index in face:
            incidents[int(vertex_index)].append(
                (loop_count, face_index, mask))
            loop_count += 1

    result = [(0.0, 0.0, 1.0)] * loop_count
    for vertex_incidents in incidents:
        if not vertex_incidents:
            continue
        roots = _vertex_components(vertex_incidents)
        sums = {}
        for root, (_loop, face_index, mask) in zip(roots, vertex_incidents):
            # Smoothing group zero represents a flat face.  Give every one its
            # own root even if the DSU root indices happen to match locally.
            key = root if mask else ("flat", face_index)
            sums[key] = _add(
                sums.get(key, (0.0, 0.0, 0.0)),
                face_surface_normals[face_index])
        normals = {}
        for key, vector in sums.items():
            fallback = (
                face_unit_normals[key[1]]
                if isinstance(key, tuple) else (0.0, 0.0, 1.0))
            normals[key] = _normalize(vector, fallback)
        for root, (loop_index, face_index, mask) in zip(
                roots, vertex_incidents):
            key = root if mask else ("flat", face_index)
            result[loop_index] = normals[key]
    return result


def _write_group_attribute(mesh, masks):
    attributes = getattr(mesh, "attributes", None)
    if attributes is None:
        return False
    attribute = attributes.get(MAX_SMOOTHING_ATTRIBUTE)
    if attribute is not None and (
            getattr(attribute, "domain", None) != "FACE"
            or getattr(attribute, "data_type", None) != "INT"):
        attributes.remove(attribute)
        attribute = None
    if attribute is None:
        attribute = attributes.new(
            name=MAX_SMOOTHING_ATTRIBUTE, type="INT", domain="FACE")
    attribute.data.foreach_set(
        "value", [signed_group(value) for value in masks])
    return True


def smoothing_boundary_edges(faces, smoothing_groups, edges):
    """Return hard-boundary flags without changing Blender Sharp Edge data."""

    masks = [normalize_group(value) for value in smoothing_groups]
    if len(faces) != len(masks):
        raise ValueError("smoothing-group count does not match face count")
    # Zero-mask faces are already flat through polygon.use_smooth. With zero
    # or one non-zero mask there are no boundaries to discover, which avoids
    # building a large Python edge dictionary for the most common case.
    if len({mask for mask in masks if mask}) <= 1:
        return [False] * len(edges)
    # Packing a sorted vertex pair into one integer avoids allocating two
    # tuples per polygon edge.  On high-poly imported scenes this boundary
    # pass can touch millions of edges; the key remains lossless for Blender's
    # non-negative vertex indices.
    def edge_key(first, second):
        first = int(first)
        second = int(second)
        if first > second:
            first, second = second, first
        return (first << 32) | second

    incidents = {}
    for face_index, face in enumerate(faces):
        for corner, first in enumerate(face):
            second = face[(corner + 1) % len(face)]
            key = edge_key(first, second)
            incidents.setdefault(key, []).append(face_index)

    result = []
    for edge in edges:
        key = edge_key(edge[0], edge[1])
        face_indices = incidents.get(key, ())
        boundary = False
        if len(face_indices) >= 2:
            for position, first in enumerate(face_indices):
                for second in face_indices[position + 1:]:
                    if not (masks[first] & masks[second]):
                        boundary = True
                        break
                if boundary:
                    break
        result.append(boundary)
    return result


def _mesh_smoothing_boundary_edges(mesh, masks):
    """Return MAX hard-edge flags using Blender's loop-to-edge indices.

    ``MeshLoop.edge_index`` already contains the face/edge incidence table.
    Reading it in bulk avoids rebuilding the same table from vertex pairs in
    Python.  The public :func:`smoothing_boundary_edges` remains available for
    Blender-free verification; this is the import-time fast path.
    """

    polygons = mesh.polygons
    loops = mesh.loops
    starts = [0] * len(polygons)
    totals = [0] * len(polygons)
    loop_edges = [0] * len(loops)
    polygons.foreach_get("loop_start", starts)
    polygons.foreach_get("loop_total", totals)
    loops.foreach_get("edge_index", loop_edges)

    # Most source assets are manifold.  Retain two masks per edge without
    # allocating a list for each one; only the exceptional third incidence
    # needs to preserve an expandable mask sequence.
    first_masks = [-1] * len(mesh.edges)
    second_masks = [-1] * len(mesh.edges)
    boundaries = bytearray(len(mesh.edges))
    non_manifold_masks = {}
    for face_index, (start, total) in enumerate(zip(starts, totals)):
        mask = masks[face_index]
        for loop_index in range(start, start + total):
            edge_index = loop_edges[loop_index]
            first = first_masks[edge_index]
            if first < 0:
                first_masks[edge_index] = mask
                continue
            if boundaries[edge_index]:
                continue
            second = second_masks[edge_index]
            if second < 0:
                second_masks[edge_index] = mask
                if not (first & mask):
                    boundaries[edge_index] = 1
                continue
            prior = non_manifold_masks.get(edge_index)
            if prior is None:
                prior = (first, second)
            if any(not (previous & mask) for previous in prior):
                boundaries[edge_index] = 1
            else:
                non_manifold_masks[edge_index] = prior + (mask,)
    return list(boundaries)


def _write_boundary_attribute(mesh, masks):
    attributes = getattr(mesh, "attributes", None)
    if attributes is None:
        return []
    attribute = attributes.get(MAX_SMOOTHING_BOUNDARY_ATTRIBUTE)
    # One effective group (including mixed group-0 faces) needs no explicit
    # edge boundaries: non-zero faces are smooth and group-0 faces are already
    # flat. Avoid allocating and filling one Boolean per edge on the common
    # case, which is noticeable on large imported scenes.
    if len({mask for mask in masks if mask}) <= 1:
        if attribute is not None:
            attributes.remove(attribute)
        return []
    if attribute is not None and (
            getattr(attribute, "domain", None) != "EDGE"
            or getattr(attribute, "data_type", None) != "BOOLEAN"):
        attributes.remove(attribute)
        attribute = None
    if attribute is None:
        attribute = attributes.new(
            name=MAX_SMOOTHING_BOUNDARY_ATTRIBUTE,
            type="BOOLEAN", domain="EDGE")
    try:
        boundaries = _mesh_smoothing_boundary_edges(mesh, masks)
    except (AttributeError, TypeError, RuntimeError):
        # Minimal Mesh-like test doubles and old Blender APIs may not expose
        # the bulk loop API.  Preserve the exact, slower reference route.
        faces = [tuple(polygon.vertices) for polygon in mesh.polygons]
        edges = [tuple(edge.vertices) for edge in mesh.edges]
        boundaries = smoothing_boundary_edges(faces, masks, edges)
    attribute.data.foreach_set("value", boundaries)
    return boundaries


def _write_corner_normal_attribute(mesh, normals):
    """Persist exact MAX render normals for a Geometry Nodes modifier.

    Blender 4.5's Set Mesh Normal node can read this CORNER vector attribute
    after the imported modifier stack has evaluated.  Older Blender versions
    still use the edge-boundary attribute written above.
    """

    attributes = getattr(mesh, "attributes", None)
    if attributes is None:
        return False
    attribute = attributes.get(MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE)
    if attribute is not None and (
            getattr(attribute, "domain", None) != "CORNER"
            or getattr(attribute, "data_type", None) != "FLOAT_VECTOR"):
        attributes.remove(attribute)
        attribute = None
    if attribute is None:
        attribute = attributes.new(
            name=MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE,
            type="FLOAT_VECTOR", domain="CORNER")
    attribute.data.foreach_set(
        "vector", [component for normal in normals for component in normal])
    return True


def _remove_corner_normal_attribute(mesh):
    attributes = getattr(mesh, "attributes", None)
    attribute = (
        attributes.get(MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE)
        if attributes is not None else None)
    if attribute is not None:
        attributes.remove(attribute)


def _clear_max_smoothing_data(mesh, make_flat=False):
    """Remove stale MAX-group data so Smooth by Angle can own the result."""

    attributes = getattr(mesh, "attributes", None)
    if attributes is not None:
        for name in (
                MAX_SMOOTHING_ATTRIBUTE,
                MAX_SMOOTHING_BOUNDARY_ATTRIBUTE,
                MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE):
            attribute = attributes.get(name)
            if attribute is not None:
                attributes.remove(attribute)
    for name in (
            MAX_SMOOTHING_APPLIED,
            MAX_SMOOTHING_FACE_COUNT,
            MAX_SMOOTHING_NONZERO_COUNT,
            MAX_SMOOTHING_BOUNDARY_COUNT,
            MAX_SMOOTHING_EXACT_NORMALS):
        try:
            if name in mesh:
                del mesh[name]
        except (AttributeError, KeyError, TypeError):
            pass
    if make_flat:
        polygons = getattr(mesh, "polygons", ())
        # ``MeshPolygon.use_smooth`` is an RNA property.  Assigning it once
        # per polygon is disproportionately expensive on architectural meshes
        # with hundreds of thousands of faces.  Blender's bulk RNA path does
        # the exact same assignment in one transfer.
        try:
            polygons.foreach_set("use_smooth", [False] * len(polygons))
        except (AttributeError, TypeError, RuntimeError):
            for polygon in polygons:
                polygon.use_smooth = False


def apply_max_smoothing_groups(mesh, smoothing_groups):
    """Apply MAX smoothing masks to one Blender Mesh-like datablock."""

    face_count = len(mesh.polygons)
    classification = classify_max_smoothing_groups(
        smoothing_groups, face_count)
    if classification != SMOOTHING_GROUPS_PRESENT:
        _clear_max_smoothing_data(
            mesh, make_flat=classification == SMOOTHING_GROUPS_ZERO_MASK)
        try:
            mesh.update()
        except AttributeError:
            pass
        return False
    polygons = mesh.polygons
    masks = [normalize_group(value) for value in smoothing_groups]
    # Avoid an RNA setter call for every imported face.  This is one of the
    # hottest paths in scenes containing dense furniture or vegetation.
    try:
        polygons.foreach_set("use_smooth", [bool(mask) for mask in masks])
    except (AttributeError, TypeError, RuntimeError):
        for polygon, mask in zip(polygons, masks):
            polygon.use_smooth = bool(mask)
    _write_group_attribute(mesh, masks)
    # Boundary discovery is skipped for a single non-zero group.  Otherwise
    # ``_write_boundary_attribute`` reads Blender's existing loop/edge table
    # in bulk instead of duplicating every polygon into Python face tuples.
    boundaries = _write_boundary_attribute(mesh, masks)
    # Do not install custom corner normals. Blender can average every smooth
    # fan natively, while the stored edge attribute separates incompatible MAX
    # groups. Removing a legacy attribute also prevents an older add-on build's
    # Set Mesh Normal data from surviving a re-import into a reused mesh.
    _remove_corner_normal_attribute(mesh)
    mesh[MAX_SMOOTHING_APPLIED] = True
    mesh[MAX_SMOOTHING_FACE_COUNT] = len(masks)
    mesh[MAX_SMOOTHING_NONZERO_COUNT] = sum(bool(mask) for mask in masks)
    mesh[MAX_SMOOTHING_BOUNDARY_COUNT] = sum(boundaries)
    mesh[MAX_SMOOTHING_EXACT_NORMALS] = False
    mesh.update()
    return True


def stored_smoothing_groups(mesh):
    """Read persisted MAX masks from a Blender FACE integer attribute."""

    attributes = getattr(mesh, "attributes", None)
    attribute = attributes.get(MAX_SMOOTHING_ATTRIBUTE) if attributes else None
    if attribute is None or len(attribute.data) != len(mesh.polygons):
        return None
    return [normalize_group(item.value) for item in attribute.data]


def restore_max_smoothing_groups(mesh):
    """Rebuild custom normals from the stored source masks when available."""

    masks = stored_smoothing_groups(mesh)
    if masks is None:
        return False
    return apply_max_smoothing_groups(mesh, masks)
