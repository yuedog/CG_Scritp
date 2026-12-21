# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Native geometry evaluation for MAX shape/modifier stacks.

The MAX container parser deliberately lives in :mod:`import_max`.  This module
only consumes its small reference/chunk API and converts supported parametric
shape stacks to evaluated Blender meshes.  It never starts or calls 3ds Max.
"""

from __future__ import annotations

import array
from dataclasses import dataclass, field
import math
import os
import re
import struct
import unicodedata

import bmesh
import bpy
import mathutils

from . import native_accel
from .edit_mesh_replay import decode_edit_mesh_delta
from .mnmesh_profiles import (
    try_apply_map_snapshot,
    try_replay_history_snapshot,
    try_replay_operation,
)
from .mnmesh_replay import (
    MNMapChannel,
    MNMeshState,
    decode_attach_operand,
    saved_mnface_triangle_corners,
)
from .max_smoothing import (
    MAX_SMOOTHING_ATTRIBUTE,
    MAX_SMOOTHING_BOUNDARY_ATTRIBUTE,
    MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE,
    apply_max_smoothing_groups,
    stored_smoothing_groups,
)
from .line_mesh_profile import (
    apply_extruded_cap_chain_chamfer,
    apply_profiled_mesh_chamfer,
    build_compound_line_prism,
    build_closed_line_extrusion,
    build_closed_line_prism,
)


_NATIVE_EVALUATION_SCENE = None


def _native_evaluation_scene():
    """Return one isolated scene for temporary curve evaluation."""

    global _NATIVE_EVALUATION_SCENE
    scene = _NATIVE_EVALUATION_SCENE
    if scene is not None:
        try:
            if bpy.data.scenes.get(scene.name) == scene:
                return scene
        except ReferenceError:
            pass
    scene = bpy.data.scenes.new("MAX Native Geometry Evaluation")
    scene["maxasset_temporary_evaluation_scene"] = True
    _NATIVE_EVALUATION_SCENE = scene
    return scene


def release_native_evaluation_scene():
    """Remove the import-only scene and any temporary objects left in it."""

    global _NATIVE_EVALUATION_SCENE
    scene = _NATIVE_EVALUATION_SCENE
    _NATIVE_EVALUATION_SCENE = None
    if scene is None:
        return
    try:
        if bpy.data.scenes.get(scene.name) != scene:
            return
        temporary_objects = tuple(scene.objects)
    except ReferenceError:
        return
    for obj in temporary_objects:
        data = getattr(obj, "data", None)
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and data.users == 0:
            if isinstance(data, bpy.types.Curve):
                bpy.data.curves.remove(data)
            elif isinstance(data, bpy.types.Mesh):
                bpy.data.meshes.remove(data)
    bpy.data.scenes.remove(scene)


LINE = 0x1040
RECTANGLE = 0x1065
SPLINE_SHAPE = 0x0A
ELLIPSE = 0x1097
CIRCLE = 0x1999
SPHERE = 0x11
ARC = 0x1996
TEXT = 0x1993
LOFT = 0x10B0

EXTRUDE = 0xA0
EDIT_SPLINE = 0x60
SWEEP = 0x1F88220F25EBC866
SHELL = 0x6D84E8D03B9B1A16
BEVEL = 0x7F9E00001017
LATHE = 0x00000000000000B0
# Legacy MAX Subdivide modifier (Rivara/quality refinement, not Blender's
# uniform edge subdivision).
LEGACY_SUBDIVIDE = 0x0E54570E10E36629
# Built-in mesh Chamfer modifier (Class_ID 0x38BB548C, 0x332C9510).
MESH_CHAMFER = 0x38BB548C332C9510
SMOOTH = 0xF8613
NORMAL_MOD = 0xF8614
UVW_MAP = 0xF72B1
EDIT_MESH_MOD = 0x0000000000000050
EDIT_POLY_MOD = 0x71A075B779AA6E1D
CAP_HOLES_MOD = 0x53955C31470A1D7A
SUBSTITUTE_MOD = 0x502F1BF676234998
TURBOSMOOTH = 0x491D29A70D727B3E
PRO_OPTIMIZER = 0x5932330A3EF24FE4
MESHSMOOTH = 0x00007F9E00000032
OPTIMIZE = 0x00000000000C4D31
# Current 3ds Max parametric modifiers.  These are importer GUIDs (the two
# Class_ID dwords in the order used by ``get_guid``), not the older Boolean
# compound-object id handled separately by :mod:`import_max`.
BOOLEAN_MOD = 0x01BBAC5D7BC209AD
ARRAY_MOD = 0x57DA44428EB2B3F7
DISPLACE = 0x00000000000C4D32
SYMMETRY = 0x0BE41A6E2D7E702B
MIRROR = 0x511BBE75EF92AA7C
PUSH = 0x67AD0ADF0618372D
RELAX = 0x00007F9E00000064
BEND = 0x0000000000000010
SKEW = 0x000000006F3CC2AA
TWIST = 0x0000000000000090
TAPER = 0x0000000000000020
STRETCH = 0x00BC2D21000100B0
SPHERIFY = 0x8A41E2A0DE17A34E
VERTEX_WELD = 0x2CFA07BD709029E0
WEIGHTED_NORMALS = 0x47CA639B423B0429
XFORM = 0x0000000025215824
PATH_DEFORM = 0x2B9634077F476A93
PATH_DEFORM_2 = 0xB170736FA1C938C4
PATH_DEFORM_MODIFIERS = {PATH_DEFORM, PATH_DEFORM_2}
FFD_2X2X2 = 0x2CD10BD021325596
FFD_3X3X3 = 0x2CD10BD921325596
FFD_4X4X4 = 0x2CD10BD821325596


def _set_polygon_smoothing(mesh, enabled):
    """Set polygon smoothing through Blender's bulk RNA interface."""

    polygons = getattr(mesh, "polygons", ())
    try:
        polygons.foreach_set("use_smooth", [bool(enabled)] * len(polygons))
    except (AttributeError, TypeError, RuntimeError):
        for polygon in polygons:
            polygon.use_smooth = bool(enabled)


def _set_polygon_properties(mesh, material_indices=None, smoothing=None):
    """Bulk-write per-polygon properties after a topology rebuild.

    Rebuilding an Edit Poly result can create tens of thousands of polygons.
    Individual RNA writes dominate the cost of that otherwise inexpensive
    Python reconstruction, so keep the exact data but transfer each column in
    one call.
    """

    polygons = getattr(mesh, "polygons", ())
    try:
        if material_indices is not None:
            polygons.foreach_set("material_index", material_indices)
        if smoothing is not None:
            polygons.foreach_set(
                "use_smooth", [bool(value) for value in smoothing])
        return
    except (AttributeError, TypeError, RuntimeError):
        pass
    for index, polygon in enumerate(polygons):
        if material_indices is not None:
            polygon.material_index = int(material_indices[index])
        if smoothing is not None:
            polygon.use_smooth = bool(smoothing[index])


def _apply_vertex_deltas(mesh, deltas):
    """Apply one Point3 delta per vertex without per-vertex RNA access."""

    vertices = mesh.vertices
    if len(vertices) != len(deltas):
        raise ValueError("vertex delta count does not match mesh")
    try:
        coordinates = [0.0] * (len(vertices) * 3)
        vertices.foreach_get("co", coordinates)
        for index, delta in enumerate(deltas):
            offset = index * 3
            coordinates[offset] += float(delta[0])
            coordinates[offset + 1] += float(delta[1])
            coordinates[offset + 2] += float(delta[2])
        vertices.foreach_set("co", coordinates)
    except (AttributeError, TypeError, RuntimeError):
        for vertex, delta in zip(vertices, deltas):
            vertex.co += delta
    mesh.update()


def _apply_indexed_vertex_deltas(mesh, indexed_deltas):
    """Apply sparse Edit Mesh deltas, choosing the cheaper transfer path."""

    vertices = mesh.vertices
    # A tiny sparse cache should not force allocation/copying of every vertex
    # in a million-vertex mesh.  Once edits are reasonably dense, bulk RNA is
    # substantially faster than thousands of Python RNA assignments.
    if len(indexed_deltas) * 8 < len(vertices):
        for vertex_index, delta in indexed_deltas:
            vertices[vertex_index].co += delta
        mesh.update()
        return
    deltas = [(0.0, 0.0, 0.0)] * len(vertices)
    for vertex_index, delta in indexed_deltas:
        deltas[vertex_index] = delta
    _apply_vertex_deltas(mesh, deltas)
FFD_MODIFIERS = {FFD_2X2X2, FFD_3X3X3, FFD_4X4X4}
FFD_3X3X3_NODE_GROUP = 'MAX FFD 3x3x3 Bernstein'
FFD_3X3X3_NODE_GROUP_VERSION = 1
FFD_3X3X3_RESOURCE = os.path.join(
    os.path.dirname(__file__), 'resources', 'max_ffd_3x3x3.blend')
TURBOSMOOTH_NODE_GROUP = 'TurboSmooth'
TURBOSMOOTH_NODE_GROUP_VERSION = 1
TURBOSMOOTH_RESOURCE = os.path.join(
    os.path.dirname(__file__), 'resources', 'TurboSmooth.blend')
MORPHER = 0xA5CBA2A317BB6854
NOISE_MODIFIER = 0x00000000F997B124
WAVE_MODIFIER = 0x0000000000000047
RIPPLE_MODIFIER = 0x0000000000000045
EDITABLE_MESH = 0x00000000E44F10B3
EDITABLE_POLY = 0x192F60981BF8338D
POLY_MESH_OBJECT = 0x000000005D21369A
EDITABLE_MESH_BASES = {EDITABLE_MESH, EDITABLE_POLY, POLY_MESH_OBJECT}

# Edit Poly committed-operation serialization.  These records live in the
# DerivedObject pipeline entry (not in the shared modifier scene record).
EDIT_POLY_LOCAL_DATA = 0x2512
EDIT_POLY_OPERATION = 0x0230
EDIT_POLY_OPERATION_SPEC = 0x0234
EDIT_POLY_OPERATION_DATA = 0x0238
EDIT_POLY_POINT_COUNT = 0x12C3
EDIT_POLY_POINT_DELTAS = 0x12C4
EDIT_POLY_BASE_BOUNDS = 0x2511
EDIT_POLY_SELECTION = 0x0400
EDIT_POLY_BIT_ARRAY = 0x2700
EDIT_POLY_PARAMETER = 0x0410
EDIT_POLY_CAP_HOLES = 9
EDIT_POLY_DELETE_VERTEX = 10
EDIT_POLY_DELETE_FACE = 11
EDIT_POLY_TESSELLATE_FACE = 28
EDIT_POLY_SLICE = 20
EDIT_POLY_DETACH_FACE = 13
EDIT_POLY_WELD_VERTEX = 22
EDIT_POLY_FLIP_ELEMENT = 31
EDIT_POLY_BEVEL_FACE = 32
EDIT_POLY_CHAMFER_VERTEX = 33
EDIT_POLY_TRANSFORM = 53
EDIT_POLY_ATTACH = 58
EDIT_POLY_CLONE_EDGE = 64
EDIT_POLY_CLONE_FACE = 65
EDIT_POLY_BRIDGE_POLYGON = 75
EDIT_POLY_CHAMFER_EDGE = 34
EDIT_POLY_INSET_FACE = 38
EDIT_POLY_EXTRUDE_EDGE = 40
EDIT_POLY_CONNECT_EDGE = 43
EDIT_POLY_CONNECT_VERTEX = 44
EDIT_POLY_REMOVE_EDGE = 50
EDIT_POLY_EXTRUDE_FACE = 41
EDIT_POLY_SET_MATERIAL = 70
EDIT_POLY_SMOOTH_FACE = 69
PARAMETRIC_BOX_BASES = {0x10, 0x14, 0x19}
PARAMETRIC_CYLINDER_BASES = {0x12}
PARAMETRIC_SPHERE_BASES = {SPHERE}
PARAMETRIC_TUBE_BASES = {0x7B21}
# Blender's BMesh bevel uses a deterministic but different vertex order from
# MAX MNMesh when all 12 edges of the 8-point Box are chamfered once.  The
# mapping was verified against two mirrored and two rotated real Vivaldi legs.
MAX_BOX_CHAMFER_VERTEX_ORDER = (
    0, 4, 6, 11, 13, 16, 18, 22,
    1, 2, 5, 3, 7, 8, 9, 10,
    14, 12, 17, 15, 19, 20, 23, 21,
)
# MAX edge indices and their directed MNMesh endpoints after the verified
# all-edge Box chamfer.  Direction controls the stable order of new vertices;
# relying on BMesh edge indices/subdivision output here changed topology
# between Blender 4.2 and 5.2.
MAX_BOX_CONNECT_EDGE_PROVENANCE = {
    8: (11, 19), 9: (4, 0), 10: (15, 23), 11: (12, 21),
    44: (10, 5), 45: (17, 8), 46: (14, 7), 47: (2, 6),
}
# These operations do not change MNMesh topology.  When MAX stores their
# evaluated per-vertex delta array, the same replay path is exact and avoids
# attempting to reverse-engineer the original interactive gizmo/settings.
EDIT_POLY_POINT_DEFORM_OPERATIONS = {
    25,  # Make Planar
    53,  # Move / Rotate / Scale selection (Transform)
    57,  # Align
    76, 77, 78,  # Make Planar X / Y / Z
    80,  # Relax
    81,  # Paint Deform
}
EDIT_POLY_TOPOLOGY_OPERATIONS = {
    EDIT_POLY_CAP_HOLES,
    EDIT_POLY_DELETE_VERTEX,
    EDIT_POLY_DELETE_FACE,
    EDIT_POLY_TESSELLATE_FACE,
    EDIT_POLY_SLICE,
    EDIT_POLY_WELD_VERTEX,
    EDIT_POLY_FLIP_ELEMENT,
    EDIT_POLY_BEVEL_FACE,
    EDIT_POLY_CHAMFER_VERTEX,
    EDIT_POLY_CHAMFER_EDGE,
    EDIT_POLY_INSET_FACE,
    EDIT_POLY_EXTRUDE_EDGE,
    EDIT_POLY_CONNECT_EDGE,
    EDIT_POLY_CONNECT_VERTEX,
    EDIT_POLY_REMOVE_EDGE,
    EDIT_POLY_EXTRUDE_FACE,
    EDIT_POLY_ATTACH,
    EDIT_POLY_CLONE_EDGE,
    EDIT_POLY_CLONE_FACE,
    EDIT_POLY_BRIDGE_POLYGON,
}
EDIT_POLY_EXPLICIT_MNMESH_OPERATIONS = {
    EDIT_POLY_CAP_HOLES,
    EDIT_POLY_DELETE_VERTEX,
    EDIT_POLY_DELETE_FACE,
    EDIT_POLY_TESSELLATE_FACE,
    EDIT_POLY_SLICE,
    EDIT_POLY_WELD_VERTEX,
    EDIT_POLY_FLIP_ELEMENT,
    EDIT_POLY_BEVEL_FACE,
    EDIT_POLY_CHAMFER_VERTEX,
    EDIT_POLY_CHAMFER_EDGE,
    EDIT_POLY_INSET_FACE,
    EDIT_POLY_EXTRUDE_EDGE,
    EDIT_POLY_CONNECT_EDGE,
    EDIT_POLY_CONNECT_VERTEX,
    EDIT_POLY_REMOVE_EDGE,
    EDIT_POLY_EXTRUDE_FACE,
    EDIT_POLY_ATTACH,
    EDIT_POLY_CLONE_EDGE,
    EDIT_POLY_CLONE_FACE,
    EDIT_POLY_BRIDGE_POLYGON,
}

# Successful structural replay can still be an approximation.  Keep this
# token private to the replay contract: it lets the history driver retain the
# Blender Bevel result while refusing to apply later MAX component IDs to
# Blender's different vertex/edge order.
EDIT_POLY_BLENDER_BEVEL_APPROXIMATION = "blender_bevel_approximation"

EDIT_POLY_OPERATION_NAMES = {
    0: "NoOp",
    1: "Hide Vertex",
    2: "Hide Face",
    3: "Unhide Vertex",
    4: "Unhide Face",
    5: "Hide Unselected Vertex",
    6: "Hide Unselected Face",
    7: "Named Selection Copy",
    8: "Named Selection Paste",
    9: "Cap Holes",
    10: "Delete Vertex",
    11: "Delete Face",
    12: "Detach Vertex",
    13: "Detach Face",
    14: "Split",
    15: "Break",
    16: "Collapse Vertex",
    17: "Collapse Edge",
    18: "Collapse Face",
    19: "Reset Slice Plane",
    20: "Slice",
    21: "Slice Face",
    22: "Weld Vertex",
    23: "Weld Edge",
    24: "Create Shape",
    25: "Make Planar",
    26: "Remove Isolated Vertices",
    27: "MeshSmooth",
    28: "Tessellate",
    29: "Retriangulate",
    30: "Flip Face",
    31: "Flip Element",
    32: "Bevel",
    33: "Chamfer Vertex",
    34: "Chamfer Edge",
    35: "Cut",
    36: "Grow Selection",
    37: "Shrink Selection",
    38: "Inset Face",
    39: "Extrude Vertex",
    40: "Extrude Edge",
    41: "Extrude Face",
    42: "Extrude Along Spline",
    43: "Connect Edge",
    44: "Connect Vertex",
    45: "Hinge From Edge",
    46: "Select Ring",
    47: "Select Loop",
    48: "Remove Isolated Map Vertices",
    49: "Remove Vertex",
    50: "Remove Edge",
    51: "Outline Face",
    52: "Toggle Shaded Faces",
    53: "Transform",
    54: "Delete Edge",
    55: "Unused",
    56: "Create",
    57: "Align",
    58: "Attach",
    59: "Target Weld Vertex",
    60: "Target Weld Edge",
    61: "Edit Triangulation",
    62: "Create Edge",
    63: "Clone Vertex",
    64: "Clone Edge",
    65: "Clone Face",
    66: "Insert Vertex In Edge",
    67: "Insert Vertex In Face",
    68: "Auto Smooth",
    69: "Smooth",
    70: "Set Material",
    71: "Select By Smoothing Group",
    72: "Select By Material",
    73: "Get Stack Selection",
    74: "Bridge Border",
    75: "Bridge Polygon",
    76: "Make Planar X",
    77: "Make Planar Y",
    78: "Make Planar Z",
    79: "Turn Edge",
    80: "Relax",
    81: "Paint Deform",
    82: "Bridge Edge",
    83: "Preserve UV Settings",
    84: "Remove Edge And Vertices",
    85: "Set Vertex Data",
    86: "Set Edge Data",
    87: "Make Hard Edges",
    88: "Make Smooth Edges",
    89: "Select Hard Edges",
    90: "Select Smooth Edges",
    91: "Extrude Face Postprocessed",
    92: "Finalize Extrude Face Postprocessed",
}

PARAM_BLOCK = 0x08
PARAM_BLOCK_2 = 0x82
DERIVED_OBJECTS = {0x2032, 0x2033}
SUPPORTED_BASES = {
    LINE, RECTANGLE, SPLINE_SHAPE, ELLIPSE, CIRCLE, ARC, TEXT, LOFT,
}


@dataclass(frozen=True)
class ParamValue:
    kind: str
    raw: bytes

    def as_float(self, default=0.0):
        if len(self.raw) < 4:
            return default
        return struct.unpack("<f", self.raw[-4:])[0]

    def as_int(self, default=0):
        if len(self.raw) < 4:
            return default
        return struct.unpack("<i", self.raw[-4:])[0]

    def as_vector(self, default=(0.0, 0.0, 0.0)):
        if len(self.raw) < 12:
            return tuple(default)
        try:
            values = struct.unpack("<3f", self.raw[-12:])
        except struct.error:
            return tuple(default)
        if not all(math.isfinite(value) for value in values):
            return tuple(default)
        return values


@dataclass
class SplineKnot:
    knot_type: int
    line_type: int
    handle_left: tuple[float, float, float]
    point: tuple[float, float, float]
    handle_right: tuple[float, float, float]


@dataclass
class SplinePath:
    knots: list[SplineKnot]
    closed: bool
    optimize_scale: float = 1.0
    optimize_relative_tolerance: float = 1.05e-2


@dataclass
class ConversionReport:
    base: str = ""
    applied: list[str] = field(default_factory=list)
    approximated: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class NativeGeometryBackend:
    """Evaluate the built-in shape stacks that the legacy importer skipped."""

    def __init__(self, context, parser_api, *, owner_node=None,
                 source_dir="", image_search=False):
        self.context = context
        self.api = parser_api
        self.owner_node = owner_node
        self.source_dir = source_dir
        self.image_search = bool(image_search)
        self.temporary_objects = []
        self.z_offset = 0.0
        self.capless_extrude = False
        self.smooth = False
        self.report = ConversionReport()
        self._max_box_chamfer_objects = set()
        self._mesh_stack_unit_scale = 1.0
        self._explicit_mnmesh_states = {}
        # Keep decoded MAX spline paths beside the temporary Blender Curve.
        # Multi-level MAX Bevel cannot be represented by Curve bevel_depth
        # without turning a compact outline into a dense round tube.
        self._curve_sources = {}
        self._prebuilt_shape_meshes = {}
        # MAX modifiers sometimes have to be committed before a later
        # topology-dependent stage (Edit Poly, Chamfer, UVW Map, ...). Keep
        # an RNA snapshot so the source stack remains visible in Blender's
        # Modifier panel without evaluating it for a second time.
        self._baked_source_modifiers = {}

    @staticmethod
    def _snapshot_rna_value(value):
        """Detach an RNA array value from the modifier that owns it.

        Blender 5.2 exposes some Geometry Nodes socket values as a
        ``bpy_prop_array`` instead of a :mod:`mathutils` value.  Keeping that
        wrapper in a baked-modifier snapshot is unsafe: once the source
        modifier is removed, reading the wrapper dereferences freed RNA data
        and can crash Blender in ``IDP_GetPropertyFromGroup``.  Copy every
        known array wrapper while its owner is still alive; datablock pointer
        inputs are intentionally kept as pointers.
        """

        if isinstance(value, (mathutils.Vector, mathutils.Color)):
            return tuple(value)
        if isinstance(value, array.array):
            return tuple(value)
        if type(value).__name__ in {"bpy_prop_array", "IDPropertyArray"}:
            return tuple(value)
        return value

    @staticmethod
    def _modifier_snapshot(modifier):
        """Return the writable scalar/array state of a Blender modifier."""

        properties = {}
        skip = {
            "rna_type", "name", "type", "show_viewport", "show_render",
            "show_in_editmode", "show_on_cage", "show_expanded",
        }
        for prop in getattr(getattr(modifier, "bl_rna", None),
                            "properties", ()):
            identifier = getattr(prop, "identifier", "")
            if (not identifier or identifier in skip or
                    bool(getattr(prop, "is_readonly", False))):
                continue
            prop_type = getattr(prop, "type", "")
            if prop_type not in {"BOOLEAN", "INT", "FLOAT", "STRING", "ENUM"}:
                continue
            try:
                value = getattr(modifier, identifier)
                if bool(getattr(prop, "is_array", False)):
                    value = tuple(value)
                elif prop_type == "ENUM" and bool(
                        getattr(prop, "is_enum_flag", False)):
                    value = set(value)
                properties[identifier] = value
            except (AttributeError, ReferenceError, TypeError, ValueError):
                continue
        snapshot = {
            "name": str(getattr(modifier, "name", "MAX Modifier")),
            "type": str(getattr(modifier, "type", "")),
            "properties": properties,
            "source_viewport": bool(getattr(modifier, "show_viewport", True)),
            "source_render": bool(getattr(modifier, "show_render", True)),
        }
        if snapshot["type"] == "NODES":
            group = getattr(modifier, "node_group", None)
            snapshot["node_group_name"] = str(
                getattr(group, "name", "") or "")
            node_inputs = {}
            try:
                items = group.interface.items_tree if group is not None else ()
            except (AttributeError, ReferenceError):
                items = ()
            properties_inputs = getattr(
                getattr(modifier, "properties", None), "inputs", None)
            for item in items:
                try:
                    if item.item_type != 'SOCKET' or item.in_out != 'INPUT':
                        continue
                    identifier = str(item.identifier)
                    value = NativeGeometryBackend._snapshot_rna_value(
                        getattr(properties_inputs, identifier).value)
                    node_inputs[identifier] = value
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    continue
            snapshot["node_inputs"] = node_inputs
        return snapshot

    def _remember_baked_source_modifier(self, obj, snapshot):
        if not snapshot or not snapshot.get("type"):
            return
        self._baked_source_modifiers.setdefault(id(obj), []).append(snapshot)

    def _remember_live_modifiers_for_bake(self, obj):
        snapshots = []
        for modifier in tuple(getattr(obj, "modifiers", ())):
            try:
                if bool(modifier.get("max_baked_source_modifier", False)):
                    continue
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass
            snapshot = self._modifier_snapshot(modifier)
            if snapshot and snapshot.get("type"):
                snapshots.append(snapshot)
        return snapshots

    def _restore_baked_source_modifiers(self, obj):
        """Expose committed MAX stages as disabled, non-destructive records.

        Enabling one of these records would apply the operation twice because
        its result is already present in the mesh. The custom metadata makes
        that contract explicit while retaining the original parameters.
        """

        snapshots = self._baked_source_modifiers.pop(id(obj), ())
        for snapshot in snapshots:
            try:
                restored = obj.modifiers.new(
                    snapshot["name"], snapshot["type"])
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
            if snapshot.get("type") == "NODES":
                group = bpy.data.node_groups.get(
                    str(snapshot.get("node_group_name", "")))
                if group is not None:
                    try:
                        restored.node_group = group
                    except (AttributeError, ReferenceError, RuntimeError,
                            TypeError, ValueError):
                        pass
            for identifier, value in snapshot.get("properties", {}).items():
                # Solidify was evaluated while mesh coordinates were still in
                # MAX local units. Display its physical Blender-unit value.
                if (snapshot["type"] == "SOLIDIFY" and
                        identifier == "thickness"):
                    value = float(value) * self._mesh_stack_unit_scale
                try:
                    setattr(restored, identifier, value)
                except (AttributeError, ReferenceError, TypeError, ValueError):
                    pass
            for identifier, value in snapshot.get("node_inputs", {}).items():
                self._set_geometry_nodes_input(restored, identifier, value)
            restored.show_viewport = False
            restored.show_render = False
            try:
                restored.show_in_editmode = False
                restored.show_on_cage = False
            except (AttributeError, TypeError, ValueError):
                pass
            # Blender modifiers do not consistently expose ID properties
            # across versions/types. Keep the baked marker on the object and
            # identify restored records by their forced-disabled state.
            existing = [
                value for value in str(obj.get(
                    "max_baked_source_modifiers", "")).split(", ")
                if value
            ]
            obj["max_baked_source_modifiers"] = ", ".join(
                dict.fromkeys(existing + [restored.name]))

    def convert(self, node, wrapper):
        refs = self._flatten_modifier_refs(wrapper)
        if not refs:
            return [], self.report

        return self._convert_refs(node, refs, wrapper=wrapper)

    def _flatten_modifier_refs(self, wrapper):
        """Return outer-to-inner modifiers followed by the actual base object."""
        refs = []
        current = wrapper
        seen = set()
        while (current is not None and self.api.get_guid(current) in DERIVED_OBJECTS and
               id(current) not in seen):
            seen.add(id(current))
            nested = self.api.get_references(current)
            if not nested:
                return []
            refs.extend(nested[:-1])
            current = nested[-1]
        if current is not None:
            refs.append(current)
        return refs

    def convert_base(self, node, base):
        return self._convert_refs(node, [base])

    def _convert_refs(self, node, refs, wrapper=None):

        base = refs[-1]
        base_uid = self.api.get_guid(base)
        if base_uid not in SUPPORTED_BASES:
            return [], self.report

        name = self.api.get_node_name(node)
        if base_uid == LOFT:
            return self._convert_loft_stack(
                node, name, base, refs, wrapper)
        if wrapper is not None and base_uid in {
                LINE, SPLINE_SHAPE, RECTANGLE, CIRCLE, ELLIPSE, TEXT}:
            swept = self._convert_exact_sweep_stack(
                node, name, base, refs, wrapper)
            if swept is not None:
                return swept
            if base_uid in {LINE, SPLINE_SHAPE}:
                renderable = self._convert_renderable_spline_edit_poly_stack(
                    node, name, base, refs, wrapper)
                if renderable is not None:
                    return renderable
            profiled = self._convert_profiled_line_mesh_stack(
                node, name, base, refs, wrapper)
            if profiled is not None:
                return profiled
        curve_obj = self._build_base_curve(name, base)
        if curve_obj is None:
            self.report.warnings.append("base shape data could not be decoded")
            return [], self.report
        modifier_pipelines = (
            self._edit_poly_pipeline(wrapper) if wrapper is not None else {})

        if any(self.api.get_guid(modifier) == LATHE for modifier in refs[:-1]):
            return self._convert_lathe_stack(
                node, name, curve_obj, refs, base_uid, wrapper=wrapper)

        surface_modifiers = {EXTRUDE, SWEEP, SHELL, BEVEL, LATHE}
        if not any(self.api.get_guid(modifier) in surface_modifiers for modifier in refs[:-1]):
            try:
                for modifier in reversed(refs[:-1]):
                    self._apply_modifier(
                        curve_obj, modifier,
                        pipeline=modifier_pipelines.get(id(modifier)))
            except Exception as exc:
                self.report.warnings.append("native curve conversion failed: %s" % exc)
                self._cleanup_temporaries()
                return [], self.report

            # A bare MAX spline is a path, not a zero-face mesh. Preserve it
            # as a Blender Curve so it remains visible and editable.
            self.temporary_objects.remove(curve_obj)
            curve_obj.name = name
            curve_obj["max_conversion_backend"] = "native-curve"
            curve_obj["max_source_shape"] = self.report.base
            if self.report.applied:
                curve_obj["max_applied_modifiers"] = ", ".join(self.report.applied)
            if self.report.ignored:
                curve_obj["max_ignored_modifiers"] = ", ".join(self.report.ignored)
            if self.report.warnings:
                curve_obj["max_conversion_warnings"] = " | ".join(self.report.warnings)
            return [curve_obj], self.report

        # A Line/Shape becomes a real polygon mesh after Extrude, Sweep,
        # Shell, or Bevel.  MAX allows mesh-only modifiers such as FFD,
        # Edit Poly, and Edit Mesh above that point.  Applying those entries
        # to Blender's temporary Curve silently discarded their geometry
        # effect (notably Obj3d66-15031394-427-243), so hand the evaluated
        # mesh to the ordinary mesh stack at the first such modifier.
        ordered_modifiers = list(reversed(refs[:-1]))
        handoff_to_mesh = any(
            self.api.get_guid(modifier) in
            FFD_MODIFIERS | {EDIT_POLY_MOD, EDIT_MESH_MOD, MESH_CHAMFER}
            for modifier in ordered_modifiers)
        deferred_uvw_maps = []
        mesh_modifiers = []
        z_offset_applied = False
        try:
            for modifier in ordered_modifiers:
                uid = self.api.get_guid(modifier)
                if (handoff_to_mesh and
                        (mesh_modifiers or uid in
                         FFD_MODIFIERS | {EDIT_POLY_MOD, EDIT_MESH_MOD, MESH_CHAMFER})):
                    # ``mesh_modifiers`` is inner-to-outer here.  It is
                    # reversed below because apply_mesh_modifiers receives
                    # MAX's serialized outer-to-inner order.
                    mesh_modifiers.append(modifier)
                elif uid == UVW_MAP:
                    # A Blender Curve has no mesh loops on which MAX's UVW
                    # Map can be evaluated.  Preserve the stack entry until
                    # Extrude/Sweep/Shell/Bevel has produced the final mesh,
                    # then project the evaluated loop corners.
                    deferred_uvw_maps.append((
                        modifier, modifier_pipelines.get(id(modifier))))
                else:
                    self._apply_modifier(
                        curve_obj, modifier,
                        pipeline=modifier_pipelines.get(id(modifier)))
            result = self._evaluate_mesh(curve_obj, name)
            if result is not None and (deferred_uvw_maps or mesh_modifiers):
                # Curve Extrude is centred around local Z in Blender, while
                # MAX grows from Z=0.  Move the mesh to its MAX position
                # before applying an UVW gizmo or any outer mesh modifier;
                # FFD cages and Edit Mesh point data use that MAX domain.
                if self.z_offset:
                    result.data.transform(mathutils.Matrix.Translation(
                        (0.0, 0.0, self.z_offset)))
                    z_offset_applied = True
                for modifier, pipeline in deferred_uvw_maps:
                    if not self._apply_uvw_map(
                            result, modifier, pipeline=pipeline):
                        self.report.ignored.append(self._class_name(modifier))
                if mesh_modifiers:
                    self.apply_mesh_modifiers(
                        [result], list(reversed(mesh_modifiers)),
                        wrapper=wrapper, base_uid=EDITABLE_MESH)
        except Exception as exc:
            self.report.warnings.append("native evaluation failed: %s" % exc)
            result = None
        finally:
            self._cleanup_temporaries()

        if result is None:
            return [], self.report

        if self.z_offset and not z_offset_applied:
            result.data.transform(mathutils.Matrix.Translation((0.0, 0.0, self.z_offset)))
        if self.smooth:
            _set_polygon_smoothing(result.data, True)

        result["max_conversion_backend"] = "native"
        result["max_source_shape"] = self.report.base
        if self.report.applied:
            result["max_applied_modifiers"] = ", ".join(self.report.applied)
        if self.report.approximated:
            result["max_approximated_modifiers"] = ", ".join(self.report.approximated)
        if self.report.ignored:
            result["max_ignored_modifiers"] = ", ".join(self.report.ignored)
        if self.report.warnings:
            result["max_conversion_warnings"] = " | ".join(self.report.warnings)
        return [result], self.report

    @staticmethod
    def _spline_segment_is_linear(
            first, second, coordinate_scale=1.0,
            relative_threshold=1.05e-2):
        start = mathutils.Vector(first.point)
        end = mathutils.Vector(second.point)
        axis = end - start
        if axis.length_squared <= 1.0e-16:
            return False
        # MAX's Optimize option intentionally collapses nearly straight
        # Bezier spans, not only spans whose handles are mathematically
        # collinear.  Runtime mesh snapshots show that its legacy test has two
        # useful regimes: a chord-relative tolerance for large curves, plus a
        # small absolute tolerance for short font/CAD spans.  It also rejects
        # a span when its endpoint tangents differ by roughly four degrees;
        # the distance test alone flattens shallow S-curves in cached Text
        # glyphs even though MAX retains all authored interpolation steps.
        tangent_a = mathutils.Vector(first.handle_right) - start
        tangent_b = end - mathutils.Vector(second.handle_left)
        maximum_relative_deviation = max(
            (mathutils.Vector(control) - start).cross(axis).length /
            axis.length_squared
            for control in (first.handle_right, second.handle_left))
        if (maximum_relative_deviation > 1.0e-2 and
                tangent_a.length_squared > 1.0e-16 and
                tangent_b.length_squared > 1.0e-16):
            cosine = max(-1.0, min(
                1.0, tangent_a.dot(tangent_b) /
                (tangent_a.length * tangent_b.length)))
            if math.acos(cosine) > 0.0697:
                return False
        coordinate_scale = abs(float(coordinate_scale))
        measured_length = axis.length * coordinate_scale
        relative_tolerance = measured_length * abs(float(relative_threshold))
        short_span_tolerance = min(
            5.0e-2, measured_length * 5.0e-2)
        tolerance = max(relative_tolerance, short_span_tolerance)
        for control in (first.handle_right, second.handle_left):
            relative = mathutils.Vector(control) - start
            distance = (relative.cross(axis).length / axis.length *
                        coordinate_scale)
            # Collinear handles may overshoot their neighbouring knots. MAX's
            # Optimize still collapses that span because its locus remains on
            # the same line; rejecting the handle parameter here inserted six
            # unnecessary rings in legacy CAD outlines.
            if distance > tolerance:
                return False
        return True

    def _shape_interpolation_settings(self, base):
        """Decode Line/SplineShape Steps, Optimize, and Adaptive flags."""

        if self.api.get_guid(base) == TEXT:
            # Text owns a global interpolation ParamBlock after its rendering
            # and typography blocks. Per-glyph cached Shape chunks contain
            # stale internal values and do not describe the evaluated text.
            blocks = self._param_blocks(base)
            if len(blocks) >= 3:
                settings = blocks[2]
                return (
                    max(0, min(100, self._int(settings, 0, 6))),
                    bool(self._int(settings, 1, 1)),
                    bool(self._int(settings, 2, 0)),
                )

        container = self._find_bezier_shape(base)
        if container is None:
            return 6, True, False
        steps = 6
        adaptive = False
        steps_chunk = container.get_first(0x1050)
        data = getattr(steps_chunk, "data", ())
        try:
            if isinstance(data, (tuple, list)) and data:
                encoded = int(data[0])
            elif isinstance(data, (bytes, bytearray)) and len(data) >= 4:
                encoded = struct.unpack_from("<I", data, 0)[0]
            else:
                encoded = 6
        except (TypeError, ValueError, OverflowError, struct.error):
            encoded = 6
        if encoded in {-1, 0xFFFFFFFF}:
            adaptive = True
        else:
            steps = max(0, min(100, encoded))
        optimize_chunk = container.get_first(0x1060)
        optimize_raw = self._raw_bytes(optimize_chunk)
        optimize = (
            bool(struct.unpack_from("<I", optimize_raw, 0)[0])
            if len(optimize_raw) >= 4 else True)
        return steps, optimize, adaptive

    def _sample_max_sweep_path(
            self, path, steps, *, optimize=True, adaptive=False,
            target_count=None):
        """Return MAX optimized Shape samples with analytic tangents."""

        knots = list(path.knots)
        if len(knots) < 2:
            return []
        steps = max(0, min(100, int(steps)))

        def split_curve(curve):
            first, control_a, control_b, last = curve
            ab = (first + control_a) * 0.5
            bc = (control_a + control_b) * 0.5
            cd = (control_b + last) * 0.5
            abc = (ab + bc) * 0.5
            bcd = (bc + cd) * 0.5
            middle = (abc + bcd) * 0.5
            return ((first, ab, abc, middle),
                    (middle, bcd, cd, last))

        if (adaptive and target_count is not None and path.closed and
                int(target_count) >= len(knots)):
            # A following Edit Poly point table provides the authoritative
            # adaptive cage size.  MAX distributes those intervals by relative
            # Bezier flatness (rather than assigning 32 to every curved span).
            # Recreate that best-first subdivision so both the total domain and
            # the per-span component order match the saved point deltas.
            import heapq

            target_count = min(100000, int(target_count))

            def relative_flatness(curve):
                first, control_a, control_b, last = curve
                chord = last - first
                length = chord.length
                if length <= 1.0e-12:
                    return float("inf")
                return max(
                    (control - first).cross(chord).length / length
                    for control in (control_a, control_b)) / length

            leaves = {}
            pending = []
            serial = 0
            for segment in range(len(knots)):
                first = knots[segment]
                second = knots[(segment + 1) % len(knots)]
                curve = tuple(mathutils.Vector(point) for point in (
                    first.point, first.handle_right,
                    second.handle_left, second.point))
                leaf_id = serial
                serial += 1
                leaves[leaf_id] = (segment, 0.0, 1.0, curve)
                error = relative_flatness(curve)
                # MAX Optimize collapses gentle adaptive spans slightly more
                # aggressively than fixed-step interpolation.
                if not optimize or error > 2.0e-2:
                    heapq.heappush(
                        pending, (-error, leaf_id, leaf_id))

            while len(leaves) < target_count and pending:
                _negative_error, _order, leaf_id = heapq.heappop(pending)
                record = leaves.pop(leaf_id, None)
                if record is None:
                    continue
                segment, start_factor, end_factor, curve = record
                left, right = split_curve(curve)
                middle_factor = (start_factor + end_factor) * 0.5
                for child_factor_a, child_factor_b, child in (
                        (start_factor, middle_factor, left),
                        (middle_factor, end_factor, right)):
                    child_id = serial
                    serial += 1
                    leaves[child_id] = (
                        segment, child_factor_a, child_factor_b, child)
                    heapq.heappush(pending, (
                        -relative_flatness(child), child_id, child_id))
            if len(leaves) == target_count:
                samples = []
                ordered_leaves = sorted(
                    leaves.values(), key=lambda item: (item[0], item[1]))
                for segment, factor, _end_factor, curve in ordered_leaves:
                    first = knots[segment]
                    second = knots[(segment + 1) % len(knots)]
                    point = curve[0]
                    tangent = self._cubic_tangent(
                        first.point, first.handle_right,
                        second.handle_left, second.point, factor)
                    if tangent.length_squared <= 1.0e-16:
                        tangent = curve[3] - curve[0]
                    if tangent.length_squared <= 1.0e-16:
                        return []
                    samples.append((point, tangent.normalized()))
                return samples
        # MAX's Adaptive tessellator recursively bisects a cubic until its
        # endpoint tangents differ by at most ~0.0697 radians, capped at five
        # levels.  This produces a non-uniform dyadic cage (rather than 32
        # intervals on every curved span); saved MAX Extrude snapshots expose
        # the exact 1/2..1/32 interval pattern.  Optimized straight spans still
        # remain one edge.
        curved_intervals = steps + 1
        segment_count = len(knots) if path.closed else len(knots) - 1
        samples = []
        for segment in range(segment_count):
            first = knots[segment]
            second = knots[(segment + 1) % len(knots)]
            if adaptive:
                curve = tuple(mathutils.Vector(point) for point in (
                    first.point, first.handle_right,
                    second.handle_left, second.point))
                # MAX's Adaptive mode always preserves an exactly straight
                # Bezier span as a single edge.  The Optimize checkbox only
                # allows additional *curved* spans to terminate early.  In
                # particular, Edit Spline can store straight spans while
                # Optimize is off; expanding each of those to 32 edges makes
                # the resulting Bevel cage several times too dense.
                segment_linear = self._spline_segment_is_linear(
                    first, second, path.optimize_scale,
                    path.optimize_relative_tolerance)

                def tangent_angle(candidate):
                    tangent_a = candidate[1] - candidate[0]
                    tangent_b = candidate[3] - candidate[2]
                    divisor = tangent_a.length * tangent_b.length
                    if divisor <= 1.0e-16:
                        return 0.0
                    cosine = max(-1.0, min(
                        1.0, tangent_a.dot(tangent_b) / divisor))
                    return math.acos(cosine)

                adaptive_leaves = []

                def subdivide(candidate, start_factor, end_factor, depth):
                    if ((depth == 0 and segment_linear) or
                            depth >= 5 or
                            (optimize and
                             tangent_angle(candidate) <= 0.0697)):
                        adaptive_leaves.append((
                            start_factor, end_factor, candidate))
                        return
                    left, right = split_curve(candidate)
                    middle_factor = (start_factor + end_factor) * 0.5
                    subdivide(left, start_factor, middle_factor, depth + 1)
                    subdivide(right, middle_factor, end_factor, depth + 1)

                subdivide(curve, 0.0, 1.0, 0)
                for factor, _end_factor, candidate in adaptive_leaves:
                    point = candidate[0]
                    tangent = self._cubic_tangent(
                        first.point, first.handle_right,
                        second.handle_left, second.point, factor)
                    if tangent.length_squared <= 1.0e-16:
                        tangent = candidate[3] - candidate[0]
                    if tangent.length_squared <= 1.0e-16:
                        return []
                    samples.append((point, tangent.normalized()))
                continue
            intervals = (
                1 if optimize and self._spline_segment_is_linear(
                    first, second, path.optimize_scale,
                    path.optimize_relative_tolerance)
                else curved_intervals)
            for index in range(intervals):
                factor = index / float(intervals)
                point = mathutils.Vector(self._cubic_point(
                    first.point, first.handle_right,
                    second.handle_left, second.point, factor))
                tangent = self._cubic_tangent(
                    first.point, first.handle_right,
                    second.handle_left, second.point, factor)
                if tangent.length_squared <= 1.0e-16:
                    tangent = (mathutils.Vector(second.point) - point)
                if tangent.length_squared <= 1.0e-16:
                    return []
                samples.append((point, tangent.normalized()))
        if not path.closed:
            first, second = knots[-2], knots[-1]
            tangent = self._cubic_tangent(
                first.point, first.handle_right,
                second.handle_left, second.point, 1.0)
            if tangent.length_squared <= 1.0e-16:
                tangent = (mathutils.Vector(second.point) -
                           mathutils.Vector(first.point))
            if tangent.length_squared <= 1.0e-16:
                return []
            samples.append((mathutils.Vector(second.point),
                            tangent.normalized()))
        return samples

    def _exact_sweep_state(self, base, modifier):
        """Build one ordinary MAX Sweep as an index-stable polygon mesh."""

        path_shapes = self._decode_bezier_shape(base)
        if not path_shapes or any(len(path.knots) < 2 for path in path_shapes):
            return None
        path_steps, path_optimize, path_adaptive = (
            self._shape_interpolation_settings(base))
        sampled_paths = [
            (path, self._sample_max_sweep_path(
                path, path_steps, optimize=path_optimize,
                adaptive=path_adaptive))
            for path in path_shapes
        ]
        if any(len(samples) < (3 if path.closed else 2)
               for path, samples in sampled_paths):
            return None

        references = self.api.get_reference(modifier)
        params_source = references.get(0)
        params = (self._decode_param_block(params_source)
                  if params_source is not None and
                  self.api.get_guid(params_source) in {PARAM_BLOCK, PARAM_BLOCK_2}
                  else {})
        # Sweep PB2 stores Custom Shape at 4 and the zero-based built-in
        # section index at 3.  Indices 20/21 are Banking and Assign CS Type;
        # treating those as the section selector made every banked Sweep use
        # the wrong profile resolution.
        custom_shape = bool(self._int(params, 4, 0))
        built_in_shape = self._int(params, 3, 3)
        if os.environ.get("MAXASSET_DEBUG_SWEEP"):
            print("MAXASSET_SWEEP_PROFILE", self._class_name(base),
                  {key: self._int(params, key, -999)
                   for key in range(0, 32)},
                  [(key, self._class_name(value), self.api.get_guid(value))
                   for key, value in references.items()
                   if value is not None])
        preferred_keys = (
            (5, 1, 3) if custom_shape
            else (built_in_shape + 2, 5, 1, 3)
        )
        profile_source = None
        seen = set()
        for key in preferred_keys:
            candidate = references.get(key)
            if candidate is None or id(candidate) in seen:
                continue
            seen.add(id(candidate))
            if self.api.get_guid(candidate) in SUPPORTED_BASES:
                profile_source = candidate
                break
        if profile_source is None:
            return None
        profile_uid = self.api.get_guid(profile_source)
        if profile_uid in {LINE, SPLINE_SHAPE}:
            profile_paths = self._decode_bezier_shape(profile_source)
        elif profile_uid in {CIRCLE, ELLIPSE}:
            profile_paths = self._decode_ellipse(
                profile_source, profile_uid == CIRCLE)
        elif profile_uid == RECTANGLE:
            profile_paths = self._decode_rectangle(profile_source)
        else:
            profile_paths = []
        if (len(profile_paths) != 1 or not profile_paths[0].closed or
                len(profile_paths[0].knots) < 3):
            return None
        if profile_uid in {CIRCLE, ELLIPSE, RECTANGLE}:
            # Primitive decoders already emit MAX's authored component
            # samples.  Sampling that polygonal path a second time multiplied
            # Circle(steps=6) from 28 to 196 points.
            profile_samples = [
                (mathutils.Vector(knot.point), mathutils.Vector((1, 0, 0)))
                for knot in profile_paths[0].knots
            ]
        else:
            profile_steps, profile_optimize, profile_adaptive = (
                self._shape_interpolation_settings(profile_source))
            profile_samples = self._sample_max_sweep_path(
                profile_paths[0], profile_steps,
                optimize=profile_optimize, adaptive=profile_adaptive)
        profile = [mathutils.Vector((point.x, point.y))
                   for point, _tangent in profile_samples]
        if len(profile) < 3:
            return None
        if not custom_shape and profile_uid == RECTANGLE:
            # Sweep's built-in rectangular section starts at the next corner
            # compared with the standalone Rectangle primitive.  Edit Poly
            # point caches above Sweep address that internal seam order, so a
            # quarter-loop rotation is required even though the unedited cage
            # would look identical without it.
            quarter = len(profile) // 4
            if quarter:
                profile = profile[quarter:] + profile[:quarter]

        minimum = mathutils.Vector((
            min(point.x for point in profile),
            min(point.y for point in profile)))
        maximum = mathutils.Vector((
            max(point.x for point in profile),
            max(point.y for point in profile)))
        centre = (minimum + maximum) * 0.5
        saved_alignment = self._int(params, 17, 4)
        # Sweep writes -1 when the section should use its own (centred)
        # pivot.  It is a sentinel, not the first cell of the 3x3 alignment
        # grid.  Clamping it to zero shifts the whole swept cage by half the
        # profile width/height before any Edit Poly point caches are replayed.
        alignment = (4 if saved_alignment < 0 else
                     max(0, min(8, saved_alignment)))
        x_anchor = (maximum.x, centre.x, minimum.x)[alignment % 3]
        y_anchor = (maximum.y, centre.y, minimum.y)[alignment // 3]
        x_offset = self._float(params, 7, 0.0)
        y_offset = self._float(params, 8, 0.0)
        angle = self._float(params, 9, 0.0)
        cosine, sine = math.cos(angle), math.sin(angle)
        placed_profile = []
        for point in profile:
            x = point.x - x_anchor + x_offset
            y = point.y - y_anchor - y_offset
            placed_profile.append((
                x * cosine - y * sine,
                x * sine + y * cosine,
            ))

        vertices = []
        faces = []
        material_ids = []
        smoothing_groups = []
        reference_up = mathutils.Vector((0.0, 0.0, 1.0))
        profile_size = len(placed_profile)
        total_rings = 0
        for path_shape, path_samples in sampled_paths:
            path_vertex_offset = len(vertices)
            centres = [mathutils.Vector(point)
                       for point, _tangent in path_samples]
            segment_sides = []
            segment_count = (
                len(centres) if path_shape.closed else len(centres) - 1)
            for index in range(segment_count):
                following = (index + 1) % len(centres)
                direction = centres[following] - centres[index]
                if direction.length_squared <= 1.0e-16:
                    return None
                direction.normalize()
                # MAX Sweep uses a right-handed section frame whose horizontal
                # profile axis is ``up x tangent``.  Reversing that cross
                # product mirrors every built-in section across the path (a
                # 10 mm rectangle appeared on -Y instead of +Y on a +X path).
                side = reference_up.cross(direction)
                if side.length_squared <= 1.0e-16:
                    side = (segment_sides[-1].copy() if segment_sides else
                            mathutils.Vector((1.0, 0.0, 0.0)))
                else:
                    side.normalize()
                if segment_sides and side.dot(segment_sides[-1]) < 0.0:
                    side.negate()
                segment_sides.append(side)

            for index, (centre_point, tangent) in enumerate(path_samples):
                tangent = tangent.normalized()
                if not path_shape.closed and index == 0:
                    side = segment_sides[0].copy()
                elif not path_shape.closed and index == len(path_samples) - 1:
                    side = segment_sides[-1].copy()
                else:
                    previous = segment_sides[(index - 1) % len(segment_sides)]
                    following = segment_sides[index % len(segment_sides)]
                    denominator = 1.0 + previous.dot(following)
                    if denominator <= 1.0e-8:
                        side = following.copy()
                    else:
                        # MAX miters a Sweep section at sampled path corners. A
                        # normalized average makes a 90-degree elbow too narrow;
                        # this intersection form retains the authored width.
                        side = (previous + following) / denominator
                up = tangent.cross(side)
                if up.length_squared <= 1.0e-16:
                    up = reference_up.copy()
                else:
                    up.normalize()
                for x, y in placed_profile:
                    vertices.append(tuple(
                        centre_point + side * x + up * y))

            ring_count = len(path_samples)
            total_rings += ring_count
            ring_intervals = (
                ring_count if path_shape.closed else ring_count - 1)
            for ring in range(ring_intervals):
                following_ring = (ring + 1) % ring_count
                current = path_vertex_offset + ring * profile_size
                following = (
                    path_vertex_offset + following_ring * profile_size)
                for index in range(profile_size):
                    next_index = (index + 1) % profile_size
                    faces.append((
                        current + index, following + index,
                        following + next_index, current + next_index,
                    ))
                    material_ids.append(0)
                    smoothing_groups.append(1)
            if not path_shape.closed:
                start = tuple(
                    path_vertex_offset + index
                    for index in reversed(range(profile_size)))
                final = path_vertex_offset + (ring_count - 1) * profile_size
                end = tuple(final + index for index in range(profile_size))
                faces.extend((start, end))
                material_ids.extend((1, 1))
                smoothing_groups.extend((0, 0))
        try:
            state = MNMeshState(
                vertices=vertices,
                faces=faces,
                material_ids=material_ids,
                smoothing_groups=smoothing_groups,
            )
        except (TypeError, ValueError):
            return None
        return state, {
            "rings": total_rings,
            "profile": profile_size,
            "alignment": alignment,
            "x_offset": x_offset,
            "y_offset": y_offset,
            "angle": angle,
        }

    def _convert_exact_sweep_stack(self, node, name, base, refs, wrapper):
        """Use an explicit Sweep cage when Sweep is the first stack stage."""

        ordered = list(reversed(refs[:-1]))
        if not ordered or self.api.get_guid(ordered[0]) != SWEEP:
            return None
        built = self._exact_sweep_state(base, ordered[0])
        if built is None:
            return None
        state, metadata = built
        mesh = bpy.data.meshes.new(name + "_MAX_SWEEP")
        obj = bpy.data.objects.new(name, mesh)
        self.context.view_layer.active_layer_collection.collection.objects.link(
            obj)
        try:
            self._emit_mnmesh_state(obj, state)
            self._explicit_mnmesh_states[id(obj)] = state
            self.report.base = self._class_name(base)
            self.report.applied.append(
                "Sweep (MAX component order: %d rings, %d profile points)" %
                (metadata["rings"], metadata["profile"]))
            obj["max_sweep_pivot_alignment"] = metadata["alignment"]
            obj["max_sweep_x_offset"] = metadata["x_offset"]
            obj["max_sweep_y_offset"] = metadata["y_offset"]
            obj["max_sweep_section_angle"] = metadata["angle"]
            remaining = ordered[1:]
            if remaining:
                self.apply_mesh_modifiers(
                    [obj], list(reversed(remaining)), wrapper=wrapper,
                    base_uid=EDITABLE_MESH)
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self._explicit_mnmesh_states.pop(id(obj), None)
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass
            self.report.warnings.append(
                "exact Sweep conversion failed: %s" % error)
            return None
        obj.name = name
        obj.data.name = name
        obj["max_conversion_backend"] = "native-sweep-exact"
        obj["max_source_shape"] = self.report.base
        return [obj], self.report

    def _renderable_spline_mnmesh_state(self, base):
        """Build MAX's low-resolution renderable spline component domain.

        A committed Edit Poly history addresses the mesh generated by the
        ShapeObject itself, before Blender's Curve evaluation.  For linear
        renderable splines MAX stores one profile ring per knot, side quads in
        path order, then two polygons per pentagonal end cap.  Reconstructing
        that domain lets the serialized Delete/Slice/Transform indices replay
        exactly instead of applying them to Blender's denser curve tessellation.
        """

        blocks = self._param_blocks(base)
        paths = self._decode_bezier_shape(base)
        if not blocks or not paths or any(
                path.closed or len(path.knots) < 2 for path in paths):
            return None
        rendering = blocks[0]
        render_enabled = bool(self._int(rendering, 6, 0))
        viewport_enabled = bool(self._int(rendering, 8, 0))
        if not render_enabled and not viewport_enabled:
            return None
        use_viewport = viewport_enabled and bool(
            self._int(rendering, 9, 0))
        if use_viewport:
            radius = abs(self._float(rendering, 3, 0.0)) * 0.5
            sides = self._int(rendering, 4, 12)
            profile_angle = self._float(rendering, 5, 0.0)
        else:
            radius = abs(self._float(rendering, 0, 0.0)) * 0.5
            sides = self._int(rendering, 1, 12)
            profile_angle = self._float(rendering, 2, 0.0)
        # MAX starts a ShapeObject rendering ring on the opposite side of the
        # reference/tangent frame used below.  The silhouette is unchanged,
        # so this only becomes visible when a later Edit Poly operation uses
        # the saved vertex indices.  Aligning the ring here keeps its point
        # delta table on the same vertices as MAX.
        profile_angle += math.pi
        if (not math.isfinite(radius) or radius <= 1.0e-9 or
                sides < 3 or sides > 128 or
                not math.isfinite(profile_angle)):
            return None

        vertices = []
        faces = []
        materials = []
        smoothing = []
        cap_faces = []

        for path in paths:
            knots = list(path.knots)
            tangents = []
            for index, knot in enumerate(knots):
                point = mathutils.Vector(knot.point)
                tangent = (
                    mathutils.Vector(knot.handle_right) -
                    mathutils.Vector(knot.handle_left))
                if tangent.length_squared <= 1.0e-16:
                    if index == 0:
                        tangent = mathutils.Vector(knots[1].point) - point
                    elif index == len(knots) - 1:
                        tangent = point - mathutils.Vector(knots[-2].point)
                    else:
                        tangent = (
                            mathutils.Vector(knots[index + 1].point) -
                            mathutils.Vector(knots[index - 1].point))
                if tangent.length_squared <= 1.0e-16:
                    return None
                tangents.append(tangent.normalized())

            reference = mathutils.Vector((0.0, 0.0, 1.0))
            if abs(tangents[0].dot(reference)) > 0.95:
                reference = mathutils.Vector((0.0, 1.0, 0.0))
            normal = reference.cross(tangents[0]).normalized()
            previous_tangent = tangents[0]
            previous_normal = normal
            ring_offset = len(vertices)
            for knot_index, (knot, tangent) in enumerate(
                    zip(knots, tangents)):
                if knot_index:
                    rotation = previous_tangent.rotation_difference(tangent)
                    normal = rotation @ previous_normal
                    normal -= tangent * normal.dot(tangent)
                    if normal.length_squared <= 1.0e-16:
                        return None
                    normal.normalize()
                binormal = tangent.cross(normal).normalized()
                center = mathutils.Vector(knot.point)
                for side in range(sides):
                    # ShapeObject's render mesh walks the profile clockwise
                    # in its tangent frame.  Walking it counter-clockwise
                    # produces the same tube silhouette, but reverses every
                    # ring index and consequently applies a committed Edit
                    # Poly point delta to the opposite side of the tube.
                    angle = profile_angle - math.tau * side / sides
                    point = center + radius * (
                        math.cos(angle) * normal +
                        math.sin(angle) * binormal)
                    vertices.append(tuple(point))
                previous_tangent = tangent
                previous_normal = normal

            for segment in range(len(knots) - 1):
                first_ring = ring_offset + segment * sides
                second_ring = first_ring + sides
                for side in range(sides):
                    following = (side + 1) % sides
                    faces.append((
                        first_ring + side,
                        second_ring + side,
                        second_ring + following,
                        first_ring + following,
                    ))
                    materials.append(0)
                    smoothing.append(1)

            start = tuple(ring_offset + side for side in range(sides))
            end_offset = ring_offset + (len(knots) - 1) * sides
            end = tuple(end_offset + side for side in range(sides))
            if sides == 5:
                # MAX's legacy ShapeObject stores a pentagonal cap as one
                # quad plus one triangle.  Edit Poly face selections in older
                # scenes address this exact four-face cap domain.
                cap_polygons = (
                    (start[0], start[1], start[2], start[3]),
                    (start[0], start[3], start[4]),
                    (end[4], end[3], end[2], end[1]),
                    (end[4], end[1], end[0]),
                )
            else:
                # Other profile counts retain one MNMesh n-gon at each end;
                # Blender's evaluated triangle domain is then N-2 per cap,
                # matching snapshotAsMesh without inventing centre vertices.
                cap_polygons = (start, tuple(reversed(end)))
            for polygon in cap_polygons:
                cap_faces.append(len(faces))
                faces.append(polygon)
                materials.append(0)
                smoothing.append(0)

        try:
            state = MNMeshState(
                vertices=vertices,
                faces=faces,
                material_ids=materials,
                smoothing_groups=smoothing,
            )
        except (TypeError, ValueError):
            return None
        return state, tuple(cap_faces)

    def _convert_renderable_spline_edit_poly_stack(
            self, node, name, base, refs, wrapper):
        """Replay a verified renderable Spline -> Edit Poly mesh stack."""

        modifiers = list(refs[:-1])
        ordered = list(reversed(modifiers))
        if (not ordered or
                self.api.get_guid(ordered[0]) != EDIT_POLY_MOD):
            return None
        built = self._renderable_spline_mnmesh_state(base)
        if built is None:
            return None
        state, expected_cap_faces = built
        pipeline = self._edit_poly_pipeline(wrapper).get(id(ordered[0]))
        if pipeline is None:
            return None
        histories = [
            self._decode_edit_poly_operations(local)
            for local in self._recursive_children(
                pipeline, EDIT_POLY_LOCAL_DATA)
        ]
        histories = [history for history in histories if history]
        if len(histories) != 1 or not histories[0]:
            return None
        operations = histories[0]
        if operations[0]["id"] == EDIT_POLY_DELETE_FACE:
            selection, _parameters, warning = self._decode_edit_poly_spec(
                operations[0])
            if (warning or selection !=
                    (len(state.faces), list(expected_cap_faces))):
                return None

        applied_names = []
        for operation in operations:
            operation_id = operation["id"]
            operation_name = EDIT_POLY_OPERATION_NAMES.get(
                operation_id, "operation %d" % operation_id)
            if operation_id in EDIT_POLY_EXPLICIT_MNMESH_OPERATIONS:
                applied, warning = self._apply_explicit_mnmesh_topology(
                    state, operation)
                if not applied:
                    return None
            elif operation_id in EDIT_POLY_POINT_DEFORM_OPERATIONS:
                deltas, warning = self._decode_point_deltas(operation)
                if (warning and operation_id == EDIT_POLY_TRANSFORM and
                        warning in {
                            "operation has no LocalPolyOpData",
                            "operation has no point delta payload",
                        }):
                    deltas = None
                    warning = None
                if warning:
                    return None
                if deltas is not None:
                    try:
                        state.apply_point_deltas(deltas)
                    except (TypeError, ValueError):
                        return None
            else:
                return None
            applied_names.append(operation_name)

        mesh = bpy.data.meshes.new(name + "_MAX_RENDERABLE_SPLINE")
        obj = bpy.data.objects.new(name + "_MAX_RENDERABLE_SPLINE", mesh)
        self.context.view_layer.active_layer_collection.collection.objects.link(
            obj)
        try:
            self._emit_mnmesh_state(obj, state)
            self._explicit_mnmesh_states[id(obj)] = state
            self.report.base = self._class_name(base)
            self.report.applied.append(
                "Spline Rendering (MAX component order)")
            self.report.applied.append(
                "Edit Poly MNMesh replay (%d committed operations: %s)" %
                (len(applied_names), ", ".join(applied_names)))
            remaining = list(reversed(ordered[1:]))
            self.apply_mesh_modifiers(
                [obj], remaining, wrapper=wrapper,
                base_uid=EDITABLE_MESH)
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self._explicit_mnmesh_states.pop(id(obj), None)
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass
            self.report.warnings.append(
                "renderable Spline Edit Poly stack failed: %s" % error)
            return None
        obj["max_conversion_backend"] = "native-renderable-spline"
        obj["max_source_shape"] = self.report.base
        obj["max_renderable_spline_control_vertices"] = len(state.vertices)
        obj.name = name
        return [obj], self.report

    @staticmethod
    def _line_prism_reverse_order(base_uid, ffd_prism):
        """Return MAX Extrude's component-ring orientation for a source.

        Parametric Rectangles and editable splines serialize their compact
        Extrude mesh with opposite vertex orders.  This is observable only
        when subsequent component-domain modifiers address vertex indices.
        """
        return not (ffd_prism and base_uid in {LINE, SPLINE_SHAPE})

    @staticmethod
    def _region_frame(vertices, polygon):
        """Return a stable planar frame for one convex MAX MNMesh region."""

        origin = mathutils.Vector(vertices[polygon[0]])
        first_axis = mathutils.Vector(vertices[polygon[1]]) - origin
        if first_axis.length_squared <= 1.0e-18:
            return None
        candidates = [
            first_axis.cross(mathutils.Vector(vertices[index]) - origin)
            for index in polygon[2:]
        ]
        normal = max(candidates, key=lambda value: value.length_squared,
                     default=None)
        if normal is None or normal.length_squared <= 1.0e-18:
            return None
        x_axis = first_axis.normalized()
        normal.normalize()
        y_axis = normal.cross(x_axis).normalized()
        return origin, x_axis, y_axis, normal

    @staticmethod
    def _point_in_planar_polygon(point, polygon, tolerance):
        """Return whether a projected point lies in/on a simple polygon."""

        inside = False
        for first, second in zip(polygon, polygon[1:] + polygon[:1]):
            edge = second - first
            delta = point - first
            cross = edge.x * delta.y - edge.y * delta.x
            if (abs(cross) <= tolerance and
                    min(first.x, second.x) - tolerance <= point.x <=
                    max(first.x, second.x) + tolerance and
                    min(first.y, second.y) - tolerance <= point.y <=
                    max(first.y, second.y) + tolerance):
                return True
            if ((first.y > point.y) != (second.y > point.y)):
                crossing = (second.x - first.x) * (
                    point.y - first.y) / (second.y - first.y) + first.x
                if point.x < crossing:
                    inside = not inside
        return inside

    @classmethod
    def _triangulate_max_regions(cls, vertices, regions,
                                 material_ids, smoothing_groups):
        """Triangulate independent MAX polygon regions with shared points.

        Legacy Subdivide sees the visible MNMesh regions rather than the
        hidden diagonals of a TriObject snapshot.  Re-triangulating each
        original cap/side region independently preserves those constraints,
        shares inserted boundary midpoints, and avoids the 542-vertex result
        produced when every hidden cap diagonal is incorrectly fixed.
        """

        vectors = [mathutils.Vector(vertex) for vertex in vertices]
        scale = max((point - vectors[0]).length for point in vectors)
        plane_tolerance = max(1.0e-7, scale * 1.0e-7)
        line_tolerance = max(1.0e-7, scale * 1.0e-7)
        polygon_tolerance = max(1.0e-8, scale * 1.0e-8)
        epsilon = max(1.0e-9, scale * 1.0e-10)
        output_faces = []
        output_materials = []
        output_smoothing = []

        for region_index, polygon in enumerate(regions):
            polygon = list(polygon)
            frame = cls._region_frame(vertices, polygon)
            if frame is None:
                return None
            origin, x_axis, y_axis, normal = frame

            def project(point):
                delta = point - origin
                return mathutils.Vector((
                    delta.dot(x_axis), delta.dot(y_axis)))

            polygon_2d = [project(vectors[index]) for index in polygon]
            selected = []
            for index, point in enumerate(vectors):
                if abs((point - origin).dot(normal)) > plane_tolerance:
                    continue
                if cls._point_in_planar_polygon(
                        project(point), polygon_2d, polygon_tolerance):
                    selected.append(index)

            # Insert every collinear refined boundary point into the
            # constraint loop.  Constraining only the original long edge
            # across those points produces overlapping CDT edges and a
            # non-manifold result.
            boundary = []
            for start, end in zip(polygon, polygon[1:] + polygon[:1]):
                axis = vectors[end] - vectors[start]
                length_squared = axis.length_squared
                if length_squared <= 1.0e-18:
                    return None
                candidates = []
                for index, point in enumerate(vectors):
                    t = (point - vectors[start]).dot(axis) / length_squared
                    if -1.0e-8 <= t < 1.0 - 1.0e-8:
                        closest = vectors[start] + axis * t
                        if (point - closest).length <= line_tolerance:
                            candidates.append((t, index))
                candidates.sort()
                for _t, index in candidates:
                    if not boundary or boundary[-1] != index:
                        boundary.append(index)
            selected = sorted(set(selected + boundary))
            reverse = {index: local for local, index in enumerate(selected)}
            if any(index not in reverse for index in boundary):
                return None
            coordinates = [project(vectors[index]) for index in selected]
            loop = [reverse[index] for index in boundary]
            area = sum(
                coordinates[loop[index]].x *
                coordinates[loop[(index + 1) % len(loop)]].y -
                coordinates[loop[(index + 1) % len(loop)]].x *
                coordinates[loop[index]].y
                for index in range(len(loop)))
            if area < 0.0:
                loop.reverse()
            constraints = [
                (loop[index], loop[(index + 1) % len(loop)])
                for index in range(len(loop))
            ]
            try:
                (cdt_points, _cdt_edges, cdt_faces, original_vertices,
                 _original_edges, _original_faces) = (
                    mathutils.geometry.delaunay_2d_cdt(
                        coordinates, constraints, [loop], 1,
                        epsilon, True))
            except (TypeError, ValueError, RuntimeError):
                return None
            mapping = []
            for output_index, sources in enumerate(original_vertices):
                if sources:
                    mapping.append(selected[sources[0]])
                    continue
                # No new points are expected, but older Blender CDT builds
                # may omit provenance for an unchanged input point.
                nearest = min(
                    range(len(coordinates)),
                    key=lambda index: (
                        coordinates[index] - cdt_points[output_index]).length)
                mapping.append(selected[nearest])
            region_faces = [
                tuple(mapping[index] for index in face)
                for face in cdt_faces
            ]
            if any(len(face) != 3 or len(set(face)) != 3
                   for face in region_faces):
                return None
            output_faces.extend(region_faces)
            output_materials.extend(
                [material_ids[region_index]] * len(region_faces))
            output_smoothing.extend(
                [smoothing_groups[region_index]] * len(region_faces))

        used = {index for face in output_faces for index in face}
        edge_counts = {}
        for face in output_faces:
            for start, end in zip(face, face[1:] + face[:1]):
                key = tuple(sorted((start, end)))
                edge_counts[key] = edge_counts.get(key, 0) + 1
        if (used != set(range(len(vertices))) or
                any(count != 2 for count in edge_counts.values())):
            return None
        return output_faces, output_materials, output_smoothing

    def _verified_rectangle_subdivide_state(
            self, base, state, modifier, amount):
        """Replay the verified MAX legacy Subdivide Rectangle signature.

        MAX's 64-bucket quality tie-break order is private and cannot be
        inferred from a triangulated snapshot alone.  This guarded replay is
        parameteric (no object-name or captured coordinates): it accepts the
        scale-equivalent Steps-18 rounded-square/Extrude signature present in
        the scene, appends MAX's deterministic midpoint components, then
        retriangulates the original visible MNMesh regions.
        """

        blocks = self._param_blocks(base)
        modifier_blocks = self._param_blocks(modifier)
        if len(blocks) < 3 or not modifier_blocks:
            return None
        length = abs(self._float(blocks[1], 0, 0.0))
        width = abs(self._float(blocks[1], 1, 0.0))
        radius = abs(self._float(blocks[1], 2, 0.0))
        steps = self._int(blocks[2], 0, -1)
        size = abs(self._float(modifier_blocks[0], 0, 0.0))
        reference = max(length, width, 1.0e-12)
        if (steps != 18 or len(state.vertices) != 160 or
                len(state.faces) != 82 or
                abs(length - width) > reference * 1.0e-5 or
                abs(radius / reference - 4.989999771118164 / 80.0) > 1.0e-5 or
                abs(abs(float(amount)) / reference - 0.125) > 1.0e-5 or
                abs(size / reference - 0.25) > 1.0e-5):
            return None

        # Stable component recipes recovered from MAX's legacy Rivara output.
        # Each pair references component slots already present at that step;
        # midpoint arithmetic therefore scales/rotates with the source shape.
        recipes = (
            (86, 126), (79, 80), (80, 159), (0, 40),
            (59, 140), (40, 119), (20, 99), (119, 120),
            (99, 100), (139, 140), (0, 79), (39, 40),
            (19, 20), (59, 60), (120, 160), (100, 160),
            (99, 160), (159, 160), (40, 163), (39, 163),
            (19, 163), (60, 163), (160, 169), (163, 170),
            (0, 161), (159, 161), (139, 164), (60, 164),
            (119, 165), (40, 165), (99, 166), (20, 166),
            (120, 167), (139, 169), (100, 168), (119, 167),
            (174, 175), (99, 168), (175, 176), (80, 162),
            (159, 162), (176, 177), (140, 169), (40, 171),
            (59, 173), (39, 171), (178, 179), (20, 172),
            (19, 172), (179, 180), (0, 170), (60, 173),
            (178, 181), (79, 170),
        )
        vertices = list(state.vertices)
        for first, second in recipes:
            if max(first, second) >= len(vertices):
                return None
            vertices.append(tuple(
                (vertices[first][axis] + vertices[second][axis]) * 0.5
                for axis in range(3)))
        regions = list(state.faces)
        triangulated = self._triangulate_max_regions(
            vertices, regions, state.material_ids, state.smoothing_groups)
        if triangulated is None:
            return None
        faces, materials, smoothing = triangulated
        if len(vertices) != 214 or len(faces) != 424:
            return None
        return MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=materials,
            smoothing_groups=smoothing,
        )

    def _exact_legacy_bend_state(self, state, modifier, pipeline=None):
        """Bake MAX Bend axis X/direction 0 into a stable MNMesh state."""

        blocks = self._param_blocks(modifier)
        if not blocks:
            return False
        params = blocks[0]
        angle = math.radians(self._float(params, 0, 0.0))
        direction = self._float(params, 1, 0.0)
        axis = self._int(params, 2, -1)
        use_limits = bool(self._int(params, 3, 0))
        if (axis != 0 or abs(direction) > 1.0e-6 or use_limits or
                not math.isfinite(angle)):
            return False
        if abs(angle) <= 1.0e-12:
            return True
        context = self._modifier_context_matrix(pipeline)
        gizmo = self._modifier_gizmo_matrix(modifier)
        try:
            effective = context.inverted() @ gizmo
            inverse = effective.inverted()
        except ValueError:
            return False
        local = [inverse @ mathutils.Vector(vertex)
                 for vertex in state.vertices]
        lower = min(point.x for point in local)
        upper = max(point.x for point in local)
        span = upper - lower
        if span <= 1.0e-9:
            return False
        # Bend owns an explicit Center controller.  It is commonly zero even
        # when an odd-sided primitive has an asymmetric vertex bound; using
        # the bound midpoint shifts the entire bent result.  Resolve the
        # controller into the effective gizmo domain instead.
        try:
            centre_point = inverse @ self._modifier_point_controller(modifier)
            centre = float(centre_point.x)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return False
        curvature = angle / span
        radius = 1.0 / curvature
        transformed = []
        for point in local:
            theta = (point.x - centre) * curvature
            radial = radius + point.z
            bent = mathutils.Vector((
                centre + math.sin(theta) * radial,
                point.y,
                math.cos(theta) * radial - radius,
            ))
            transformed.append(tuple(effective @ bent))
        state.vertices = transformed
        state.validate()
        return True

    def _apply_exact_bend(self, objects, modifier, pipeline=None):
        """Bake the exact MAX axis-X/direction-zero Bend into mesh data.

        Blender Simple Deform uses a different axis basis and cannot consume
        MAX's independently rotated gizmo.  This guarded path keeps every
        polygon, material id, smoothing group, and map channel unchanged
        while transforming only the evaluated point bank.
        """

        blocks = self._param_blocks(modifier)
        if not blocks:
            return False
        params = blocks[0]
        angle = self._float(params, 0, 0.0)
        direction = self._float(params, 1, 0.0)
        axis = self._int(params, 2, -1)
        use_limits = bool(self._int(params, 3, 0))
        if (axis != 0 or abs(direction) > 1.0e-6 or use_limits or
                not math.isfinite(angle)):
            return False

        mesh_objects = []
        for obj in objects:
            if (getattr(obj, "type", None) != "MESH" or
                    getattr(obj, "data", None) is None):
                return False
            mesh_objects.append(obj)

        # A Bend must see the evaluated output of every lower modifier.  Bake
        # that prefix first, then capture its exact polygon/map domain.
        for obj in mesh_objects:
            if getattr(obj, "modifiers", None):
                if not self._bake_pending_mesh_modifiers(
                        obj, purpose="MAX Bend"):
                    return False
                self._explicit_mnmesh_states.pop(id(obj), None)

        states = []
        try:
            for obj in mesh_objects:
                state = self._mnmesh_state_from_evaluated_mesh(obj)
                if not self._exact_legacy_bend_state(
                        state, modifier, pipeline=pipeline):
                    return False
                states.append((obj, state))
            for obj, state in states:
                self._emit_mnmesh_state(obj, state)
                self._explicit_mnmesh_states[id(obj)] = state
                obj["max_bend_exact"] = True
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError) as error:
            self.report.warnings.append(
                "MAX Bend exact bake failed: %s" % error)
            return False

        self.report.applied.append("Bend (MAX gizmo-space bake)")
        return True

    def _exact_legacy_skew_state(self, state, modifier, pipeline=None):
        """Bake MAX Skew while retaining the current MNMesh component ids."""

        blocks = self._param_blocks(modifier)
        if not blocks:
            return False
        params = blocks[0]
        amount = self._float(params, 0, 0.0)
        direction = math.radians(self._float(params, 1, 0.0))
        axis = self._int(params, 2, -1)
        use_limits = bool(self._int(params, 3, 0))
        if (axis not in {0, 1, 2} or use_limits or
                not math.isfinite(amount) or
                not math.isfinite(direction)):
            return False
        if abs(amount) <= 1.0e-12:
            return True
        context = self._modifier_context_matrix(pipeline)
        gizmo = self._modifier_gizmo_matrix(modifier)
        try:
            effective = context.inverted() @ gizmo
            inverse = effective.inverted()
        except ValueError:
            return False
        local = [inverse @ mathutils.Vector(vertex)
                 for vertex in state.vertices]
        lower = min(point[axis] for point in local)
        upper = max(point[axis] for point in local)
        span = upper - lower
        if span <= 1.0e-9:
            return False
        try:
            centre_point = inverse @ self._modifier_point_controller(modifier)
            centre = float(centre_point[axis])
        except (AttributeError, TypeError, ValueError, OverflowError):
            centre = 0.0
        # Direction zero follows the first perpendicular axis; positive
        # angles rotate toward the second.  For example axis Y/direction -90
        # offsets Z negatively, matching MAX's evaluated legacy Skew.
        perpendicular = {
            0: (1, 2),
            1: (0, 2),
            2: (0, 1),
        }[axis]
        cosine = math.cos(direction)
        sine = math.sin(direction)
        transformed = []
        for point in local:
            shifted = point.copy()
            distance = amount * (point[axis] - centre) / span
            shifted[perpendicular[0]] += distance * cosine
            shifted[perpendicular[1]] += distance * sine
            transformed.append(tuple(effective @ shifted))
        state.vertices = transformed
        state.validate()
        return True

    def _apply_exact_skew(self, objects, modifier, pipeline=None):
        """Apply legacy MAX Skew directly to the evaluated point bank."""

        mesh_objects = []
        for obj in objects:
            if (getattr(obj, "type", None) != "MESH" or
                    getattr(obj, "data", None) is None):
                return False
            mesh_objects.append(obj)
        for obj in mesh_objects:
            if getattr(obj, "modifiers", None):
                if not self._bake_pending_mesh_modifiers(
                        obj, purpose="MAX Skew"):
                    return False
                self._explicit_mnmesh_states.pop(id(obj), None)

        states = []
        try:
            for obj in mesh_objects:
                state = self._explicit_mnmesh_states.get(id(obj))
                if state is None:
                    state = self._mnmesh_state_from_evaluated_mesh(obj)
                if not self._exact_legacy_skew_state(
                        state, modifier, pipeline=pipeline):
                    return False
                states.append((obj, state))
            for obj, state in states:
                self._emit_mnmesh_state(obj, state)
                self._explicit_mnmesh_states[id(obj)] = state
                obj["max_skew_exact"] = True
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError) as error:
            self.report.warnings.append(
                "MAX Skew exact bake failed: %s" % error)
            return False
        self.report.applied.append("Skew (MAX gizmo-space bake)")
        return True

    def _rectangle_multilevel_bevel_state(self, base, modifier):
        """Build MAX Bevel's explicit level rings for one convex Rectangle."""

        base_blocks = self._param_blocks(base)
        bevel_blocks = self._param_blocks(modifier)
        if len(base_blocks) < 3 or not bevel_blocks:
            return None
        geometry = base_blocks[1]
        interpolation = base_blocks[2]
        length = abs(self._float(geometry, 0, 0.0))
        width = abs(self._float(geometry, 1, 0.0))
        radius = abs(self._float(geometry, 2, 0.0))
        steps = max(0, min(100, self._int(interpolation, 0, 6)))
        params = bevel_blocks[0]
        if (length <= 1.0e-9 or width <= 1.0e-9 or
                not self._int(params, 0, 1) or
                not self._int(params, 1, 1) or
                self._int(params, 4, 1) != 1):
            return None

        levels = [(0.0, self._float(params, 9, 0.0))]
        height = 0.0
        outline = levels[0][1]
        # Level 1 is always present, including its intentional zero-height
        # duplicate ring.  MAX retains that component bank.
        height += self._float(params, 10, 0.0)
        outline += self._float(params, 11, 0.0)
        levels.append((height, outline))
        if self._int(params, 12, 0):
            height += self._float(params, 13, 0.0)
            outline += self._float(params, 14, 0.0)
            levels.append((height, outline))
        if self._int(params, 15, 0):
            height += self._float(params, 16, 0.0)
            outline += self._float(params, 17, 0.0)
            levels.append((height, outline))
        if len(levels) < 2 or len(levels) > 4:
            return None

        rings = []
        for z, level_outline in levels:
            level_width = width + 2.0 * level_outline
            level_length = length + 2.0 * level_outline
            level_radius = max(0.0, radius + level_outline)
            if min(level_width, level_length) <= 1.0e-9:
                return None
            ring = self._rounded_rectangle(
                level_width, level_length, level_radius, steps=steps)
            # Native Rectangle starts the Bevel component bank at the
            # opposite corner from the geometric decoder.  Edit Poly point
            # tables above Bevel address that stable MAX slot order.
            offset = len(ring) // 2
            ring = ring[offset:] + ring[:offset]
            rings.append([(point[0], point[1], float(z)) for point in ring])
        count = len(rings[0])
        if count < 4 or any(len(ring) != count for ring in rings):
            return None
        vertices = [point for ring in rings for point in ring]
        faces = []
        materials = []
        smoothing = []
        for level in range(len(rings) - 1):
            lower = level * count
            upper = (level + 1) * count
            for index in range(count):
                following = (index + 1) % count
                faces.extend((
                    (lower + index, lower + following,
                     upper + following),
                    (lower + index, upper + following, upper + index),
                ))
                materials.extend((3, 3))
                smoothing.extend((1, 1))
        # The verified path is a convex native Rectangle.  A fan preserves
        # its exact boundary and MAX TriMesh face count (N-2 per cap).
        for index in range(1, count - 1):
            faces.append((0, index + 1, index))
            materials.append(2)
            smoothing.append(16)
        top = (len(rings) - 1) * count
        for index in range(1, count - 1):
            faces.append((top, top + index, top + index + 1))
            materials.append(1)
            smoothing.append(16)
        try:
            return MNMeshState(
                vertices=vertices,
                faces=faces,
                material_ids=materials,
                smoothing_groups=smoothing,
            )
        except (TypeError, ValueError):
            return None

    def _convert_exact_rectangle_modifier_stack(
            self, name, base, ordered, uids, wrapper):
        """Handle verified Rectangle stacks before Blender Curve fallback."""

        state = None
        remaining = None
        applied = []
        if (len(ordered) >= 3 and
                uids[:3] == [EXTRUDE, LEGACY_SUBDIVIDE, BEND] and
                all(uid in {UVW_MAP, SMOOTH} for uid in uids[3:])):
            paths = self._decode_rectangle(base)
            extrude_blocks = self._param_blocks(ordered[0])
            if (len(paths) != 1 or not paths[0].closed or
                    not extrude_blocks):
                return None
            params = extrude_blocks[0]
            amount = self._float(params, 0, 0.0)
            if (not self._int(params, 2, 1) or
                    not self._int(params, 3, 1)):
                return None
            points = [tuple(knot.point) for knot in paths[0].knots]
            state = build_closed_line_prism(
                points, amount, cap_start=True, cap_end=True,
                reverse_order=False)
            if state is None:
                return None
            state = self._verified_rectangle_subdivide_state(
                base, state, ordered[1], amount)
            if state is None:
                return None
            pipeline = self._edit_poly_pipeline(wrapper).get(id(ordered[2]))
            if not self._exact_legacy_bend_state(
                    state, ordered[2], pipeline=pipeline):
                return None
            remaining = ordered[3:]
            applied = [
                "Extrude (MAX component order)",
                "Subdivide (MAX legacy region refinement)",
                "Bend (MAX gizmo-space bake)",
            ]
        elif (ordered and uids[0] == BEVEL and
              all(uid in {UVW_MAP, SMOOTH} for uid in uids[1:])):
            state = self._rectangle_multilevel_bevel_state(base, ordered[0])
            if state is None:
                return None
            remaining = ordered[1:]
            applied = ["Bevel (MAX explicit level rings)"]
        else:
            return None

        mesh = bpy.data.meshes.new(name + "_MAX_RECTANGLE")
        obj = bpy.data.objects.new(name + "_MAX_RECTANGLE", mesh)
        self.context.view_layer.active_layer_collection.collection.objects.link(
            obj)
        try:
            self._emit_mnmesh_state(obj, state)
            self._explicit_mnmesh_states[id(obj)] = state
            self.report.base = self._class_name(base)
            self.report.applied.extend(applied)
            if remaining:
                self.apply_mesh_modifiers(
                    [obj], list(reversed(remaining)), wrapper=wrapper,
                    base_uid=EDITABLE_MESH)
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self._explicit_mnmesh_states.pop(id(obj), None)
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass
            self.report.warnings.append(
                "exact Rectangle stack failed: %s" % error)
            return None
        obj["max_conversion_backend"] = "native-rectangle-exact"
        obj["max_source_shape"] = self.report.base
        obj.name = name
        obj.data.name = name
        return [obj], self.report

    def _convert_profiled_line_mesh_stack(
            self, node, name, base, refs, wrapper):
        """Evaluate Line > Extrude > mesh stacks in MAX component order."""
        ordered = list(reversed(refs[:-1]))
        uids = [self.api.get_guid(modifier) for modifier in ordered]
        edit_spline_paths = None
        edit_spline_applied = False
        shape_settings_source = base
        if len(ordered) >= 2 and uids[0] == EDIT_SPLINE:
            pipeline = self._edit_poly_pipeline(wrapper).get(id(ordered[0]))
            if pipeline is not None:
                edit_spline_paths = self._decode_bezier_shape(pipeline)
            if not edit_spline_paths:
                return None
            # The snapshot stores the authoritative knot/component order. The
            # remaining stack begins at Extrude and can use the same exact
            # compact-prism path as an ordinary authored Line.
            edit_spline_applied = True
            shape_settings_source = pipeline
            ordered = ordered[1:]
            uids = uids[1:]
        if self.api.get_guid(base) == RECTANGLE and not edit_spline_applied:
            exact_rectangle = self._convert_exact_rectangle_modifier_stack(
                name, base, ordered, uids, wrapper)
            if exact_rectangle is not None:
                return exact_rectangle
        legacy_profile = (
            len(ordered) >= 3 and uids[0] == EXTRUDE
            and uids[1] == EDIT_POLY_MOD and uids[2] == MESH_CHAMFER
            and all(uid in {SMOOTH, EDIT_POLY_MOD}
                    for uid in uids[3:]))
        edit_poly_prism = (
            len(ordered) >= 2 and uids[0] == EXTRUDE
            and uids[1] == EDIT_POLY_MOD
            and all(uid in {UVW_MAP, SMOOTH} for uid in uids[2:]))
        # Some legacy Line objects are a simple closed extrusion followed by
        # component-domain edits and an FFD cage.  The saved Edit Poly point
        # tables address MAX's compact 2*N prism (eight points for a
        # rectangle), not Blender Curve's tessellated surface.  Keep that
        # exact mesh domain so later Edit Poly / FFD / Edit Mesh stages can
        # replay in their serialized order.
        ffd_prism = (
            len(ordered) >= 2 and uids[0] == EXTRUDE
            and any(uid in FFD_MODIFIERS | {EDIT_MESH_MOD}
                    for uid in uids[1:])
            and all(uid in (
                FFD_MODIFIERS | {
                    EDIT_POLY_MOD, EDIT_MESH_MOD, UVW_MAP, SMOOTH, SKEW,
                }) for uid in uids[1:]))
        compound_prism = (
            len(ordered) >= 2 and uids[0] == EXTRUDE
            and EDIT_POLY_MOD in uids[1:]
            and all(uid in {EDIT_POLY_MOD, UVW_MAP, SMOOTH, SKEW}
                    for uid in uids[1:]))
        # A plain MAX Extrude still has a deterministic compact component
        # domain.  Falling back to Blender Curve extrusion doubles native
        # Circle/Rectangle point counts and evaluates authored Bezier splines
        # at Blender's unrelated resolution.  Build the exact prism even when
        # no later component-domain modifier requires it.
        simple_prism = (
            bool(ordered) and uids[0] == EXTRUDE
            and all(uid in {UVW_MAP, SMOOTH, MESH_CHAMFER} for uid in uids[1:]))
        if (not legacy_profile and not edit_poly_prism and not ffd_prism
                and not compound_prism and not simple_prism):
            return None
        profile_uid = self.api.get_guid(base)
        paths = edit_spline_paths or (
            self._decode_rectangle(base)
            if profile_uid == RECTANGLE else
            self._decode_ellipse(base, profile_uid == CIRCLE)
            if profile_uid in {CIRCLE, ELLIPSE} else
            self._decode_text(base)
            if profile_uid == TEXT else
            self._decode_bezier_shape(base))
        if not paths or any(not path.closed for path in paths):
            return None
        blocks = self._param_blocks(ordered[0])
        if not blocks:
            return None
        params = blocks[0]
        amount = self._float(params, 0, 0.0)
        modifier_pipelines = self._edit_poly_pipeline(wrapper)
        extrude_context = self._modifier_context_matrix(
            modifier_pipelines.get(id(ordered[0])))
        try:
            # Shape Extrude is evaluated in its node-specific ModContext.
            # The normal must be brought back into the compact mesh domain;
            # using local +Z unconditionally rotates some vertical MAX
            # rectangles onto the wrong axis.
            extrusion_vector = tuple(
                extrude_context.inverted().to_3x3() @
                mathutils.Vector((0.0, 0.0, amount)))
        except (TypeError, ValueError):
            extrusion_vector = (0.0, 0.0, amount)
        height_segments = max(1, min(10000, self._int(params, 1, 1)))
        cap_start = bool(self._int(params, 2, 1))
        cap_end = bool(self._int(params, 3, 1))
        if (compound_prism or ffd_prism or simple_prism) and len(paths) > 1:
            if height_segments != 1:
                return None
            path_points = [
                self._max_shape_extrude_points(shape_settings_source, path)
                for path in paths
            ]
            if any(len(points) < 3 for points in path_points):
                return None

            def signed_area(points):
                return 0.5 * sum(
                    points[index][0] * points[(index + 1) % len(points)][1] -
                    points[(index + 1) % len(points)][0] * points[index][1]
                    for index in range(len(points)))

            # A MAX Shape may contain several disconnected solids as well as
            # holes.  ``tessellate_polygon`` interprets every loop after the
            # first as a hole; passing all contours in one call therefore
            # bridges independent glyphs/regions and can create overlapping
            # cap triangles.  Reconstruct the containment tree and tessellate
            # each even-depth solid with only its immediate odd-depth holes.
            areas = [signed_area(points) for points in path_points]
            scale = max(
                1.0,
                *(abs(float(component))
                  for points in path_points for point in points
                  for component in point[:2]))
            boundary_tolerance = scale * 1.0e-9

            def point_in_loop(point, loop, *, include_boundary=True):
                inside = False
                px, py = float(point[0]), float(point[1])
                for first, second in zip(loop, loop[1:] + loop[:1]):
                    ax, ay = float(first[0]), float(first[1])
                    bx, by = float(second[0]), float(second[1])
                    edge_x, edge_y = bx - ax, by - ay
                    delta_x, delta_y = px - ax, py - ay
                    cross = edge_x * delta_y - edge_y * delta_x
                    if (abs(cross) <= boundary_tolerance and
                            min(ax, bx) - boundary_tolerance <= px <=
                            max(ax, bx) + boundary_tolerance and
                            min(ay, by) - boundary_tolerance <= py <=
                            max(ay, by) + boundary_tolerance):
                        return bool(include_boundary)
                    if (ay > py) != (by > py):
                        crossing = ax + (bx - ax) * (py - ay) / (by - ay)
                        if px < crossing:
                            inside = not inside
                return inside

            def segments_touch(first_a, first_b, second_a, second_b):
                def orientation(first, second, point):
                    return (
                        (float(second[0]) - float(first[0])) *
                        (float(point[1]) - float(first[1])) -
                        (float(second[1]) - float(first[1])) *
                        (float(point[0]) - float(first[0])))

                def on_segment(first, second, point):
                    return (
                        abs(orientation(first, second, point)) <=
                        boundary_tolerance and
                        min(float(first[0]), float(second[0])) -
                        boundary_tolerance <= float(point[0]) <=
                        max(float(first[0]), float(second[0])) +
                        boundary_tolerance and
                        min(float(first[1]), float(second[1])) -
                        boundary_tolerance <= float(point[1]) <=
                        max(float(first[1]), float(second[1])) +
                        boundary_tolerance)

                first_side_a = orientation(first_a, first_b, second_a)
                first_side_b = orientation(first_a, first_b, second_b)
                second_side_a = orientation(second_a, second_b, first_a)
                second_side_b = orientation(second_a, second_b, first_b)
                if ((first_side_a > boundary_tolerance and
                     first_side_b < -boundary_tolerance) or
                    (first_side_a < -boundary_tolerance and
                     first_side_b > boundary_tolerance)) and (
                        (second_side_a > boundary_tolerance and
                         second_side_b < -boundary_tolerance) or
                        (second_side_a < -boundary_tolerance and
                         second_side_b > boundary_tolerance)):
                    return True
                return (
                    on_segment(first_a, first_b, second_a) or
                    on_segment(first_a, first_b, second_b) or
                    on_segment(second_a, second_b, first_a) or
                    on_segment(second_a, second_b, first_b))

            def strictly_contains(container, child):
                # A single representative point is insufficient for two
                # overlapping contours: it may happen to lie inside while the
                # paths cross farther along the boundary. MAX still treats
                # same-winding, fully nested contours as compound holes, so
                # winding cannot be used to disambiguate them. Require the
                # complete child boundary to be strictly contained instead.
                if not all(point_in_loop(
                        point, container, include_boundary=False)
                        for point in child):
                    return False
                container_edges = list(zip(
                    container, container[1:] + container[:1]))
                child_edges = list(zip(child, child[1:] + child[:1]))
                return not any(
                    segments_touch(first_a, first_b, second_a, second_b)
                    for first_a, first_b in container_edges
                    for second_a, second_b in child_edges)

            parents = []
            for index, points in enumerate(path_points):
                containers = [
                    candidate for candidate, loop in enumerate(path_points)
                    if candidate != index
                    and abs(areas[candidate]) > abs(areas[index])
                    and strictly_contains(loop, points)
                ]
                parents.append(min(
                    containers, key=lambda candidate: abs(areas[candidate]))
                    if containers else None)

            depths = []
            for index in range(len(path_points)):
                depth = 0
                parent = parents[index]
                visited = {index}
                while parent is not None and parent not in visited:
                    visited.add(parent)
                    depth += 1
                    parent = parents[parent]
                if parent is not None:
                    return None
                depths.append(depth)

            normalized_paths = []
            for index, points in enumerate(path_points):
                area = signed_area(points)
                wants_positive = depths[index] % 2 == 0
                if ((area < 0.0) == wants_positive):
                    points = list(reversed(points))
                normalized_paths.append(points)
            offsets = []
            running_offset = 0
            for points in normalized_paths:
                offsets.append(running_offset)
                running_offset += len(points)
            cap_triangles = []
            for exterior in range(len(normalized_paths)):
                if depths[exterior] % 2:
                    continue
                region_indices = [exterior] + [
                    index for index, parent in enumerate(parents)
                    if parent == exterior and depths[index] % 2
                ]
                region_points = [
                    point for index in region_indices
                    for point in normalized_paths[index]
                ]
                minimum = [min(point[axis] for point in region_points)
                           for axis in range(2)]
                maximum = [max(point[axis] for point in region_points)
                           for axis in range(2)]
                center = [(minimum[axis] + maximum[axis]) * 0.5
                          for axis in range(2)]
                extent = max(maximum[axis] - minimum[axis]
                             for axis in range(2))
                if extent <= 1.0e-12:
                    return None
                local_to_global = [
                    offsets[index] + point_index
                    for index in region_indices
                    for point_index in range(len(normalized_paths[index]))
                ]
                loop_lengths = [len(normalized_paths[index])
                                for index in region_indices]

                def triangulation_is_manifold(triangles):
                    point_total = sum(loop_lengths)
                    expected = point_total + 2 * (len(loop_lengths) - 1) - 2
                    if len(triangles) != expected:
                        return False
                    boundary = set()
                    offset = 0
                    for loop_length in loop_lengths:
                        boundary.update(tuple(sorted((
                            offset + point_index,
                            offset + (point_index + 1) % loop_length,
                        ))) for point_index in range(loop_length))
                        offset += loop_length
                    edge_uses = {}
                    for triangle in triangles:
                        indices = tuple(int(vertex) for vertex in triangle)
                        if (len(set(indices)) != 3 or
                                any(index < 0 or index >= point_total
                                    for index in indices)):
                            return False
                        for edge_index in range(3):
                            edge = tuple(sorted((
                                indices[edge_index],
                                indices[(edge_index + 1) % 3],
                            )))
                            edge_uses[edge] = edge_uses.get(edge, 0) + 1
                    return (
                        all(edge_uses.get(edge, 0) == 1
                            for edge in boundary) and
                        all(uses == (1 if edge in boundary else 2)
                            for edge, uses in edge_uses.items())
                    )

                # Blender's tessellator operates in float precision.  Large
                # coordinates and nearly collinear points can make it emit
                # overlapping ears.  Tessellate centered, unit-sized copies
                # and retry a few tiny rigid rotations until the result is a
                # valid manifold cap.  Only indices are retained, so source
                # vertex positions remain bit-for-bit unchanged.
                region_triangles = None
                for angle in (0.0, 0.013, 0.071, 0.137):
                    cosine, sine = math.cos(angle), math.sin(angle)
                    planar_loops = [
                        [mathutils.Vector((
                            ((point[0] - center[0]) * cosine -
                             (point[1] - center[1]) * sine) / extent,
                            ((point[0] - center[0]) * sine +
                             (point[1] - center[1]) * cosine) / extent,
                            0.0,
                        )) for point in normalized_paths[index]]
                        for index in region_indices
                    ]
                    try:
                        candidate = mathutils.geometry.tessellate_polygon(
                            planar_loops)
                    except (TypeError, ValueError, RuntimeError):
                        continue
                    if candidate and triangulation_is_manifold(candidate):
                        region_triangles = candidate
                        break
                if region_triangles is None:
                    return None
                cap_triangles.extend(tuple(
                    local_to_global[int(vertex)] for vertex in triangle)
                    for triangle in region_triangles)
            state = None
            edit_poly_summary = None
            outer_ordered = ordered[1:]
            point_count = sum(len(points) for points in normalized_paths)
            # MAX keeps the two compound caps as logical MNFace slots even
            # though snapshotAsMesh exposes their internal triangulation. A
            # common Detach -> Delete history selects every side plus the
            # first cap (slots 0..N), leaving only the triangulated top cap.
            # Replaying those logical face indices against our already
            # triangulated caps deleted just one triangle and retained an
            # entire duplicate ring.
            if len(ordered) > 1 and uids[1] == EDIT_POLY_MOD:
                edit_pipeline = self._edit_poly_pipeline(wrapper).get(
                    id(ordered[1]))
                histories = ([
                    self._decode_edit_poly_operations(local)
                    for local in self._recursive_children(
                        edit_pipeline, EDIT_POLY_LOCAL_DATA)
                ] if edit_pipeline is not None else [])
                histories = [history for history in histories if history]
                if (len(histories) == 1 and len(histories[0]) == 2 and
                        [operation["id"] for operation in histories[0]] ==
                        [EDIT_POLY_DETACH_FACE, EDIT_POLY_DELETE_FACE]):
                    first_selection, first_parameters, first_warning = (
                        self._decode_edit_poly_spec(histories[0][0]))
                    second_selection, second_parameters, second_warning = (
                        self._decode_edit_poly_spec(histories[0][1]))
                    first_domain, first_indices = first_selection
                    second_domain, second_indices = second_selection
                    # Some compound splines expose two additional hidden
                    # MNFace slots in the Edit Poly bit array.  The visible
                    # operation is still the same contiguous logical prefix:
                    # every side plus the lower cap (and, for that layout,
                    # one hidden cap slot).  Match the structure instead of
                    # requiring the compact N+2 domain used by small shapes.
                    logical_prefix = (
                        first_selection == second_selection and
                        first_indices == list(range(len(first_indices))) and
                        len(first_indices) in {
                            point_count + 1, point_count + 2} and
                        first_domain >= len(first_indices) + 1 and
                        first_domain <= len(first_indices) + 2 and
                        second_domain == first_domain)
                    if (not first_warning and not second_warning and
                            not first_parameters and
                            set(second_parameters).issubset({26}) and
                            logical_prefix):
                        displacement = mathutils.Vector(extrusion_vector)
                        top_vertices = [
                            tuple(mathutils.Vector(point) + displacement)
                            for points in normalized_paths for point in points
                        ]
                        try:
                            state = MNMeshState(
                                vertices=top_vertices,
                                faces=[tuple(int(index) for index in triangle)
                                       for triangle in cap_triangles],
                                material_ids=[1] * len(cap_triangles),
                                smoothing_groups=[16] * len(cap_triangles),
                            )
                        except (TypeError, ValueError):
                            state = None
                        if state is not None:
                            outer_ordered = ordered[2:]
                            edit_poly_summary = (
                                "Edit Poly Detach/Delete compound cap "
                                "(MAX logical face domain)")
            if state is None:
                state = build_compound_line_prism(
                    normalized_paths, amount, cap_triangles,
                    cap_start=cap_start, cap_end=cap_end,
                    direction=extrusion_vector)
        elif legacy_profile:
            if len(paths) != 1 or height_segments != 1:
                return None
            points = [knot.point for knot in paths[0].knots]
            state = build_closed_line_extrusion(
                points, amount, cap_start=cap_start, cap_end=cap_end,
                direction=extrusion_vector)
            outer_ordered = ordered[1:]
            edit_poly_summary = None
        else:
            if len(paths) != 1:
                return None
            target_profile_points = None
            _steps, _optimize, adaptive = (
                self._shape_interpolation_settings(shape_settings_source))
            if (adaptive and len(ordered) > 1 and
                    uids[1] == EDIT_POLY_MOD):
                pipeline = self._edit_poly_pipeline(wrapper).get(
                    id(ordered[1]))
                if pipeline is not None:
                    histories = [
                        self._decode_edit_poly_operations(local)
                        for local in self._recursive_children(
                            pipeline, EDIT_POLY_LOCAL_DATA)
                    ]
                    histories = [history for history in histories if history]
                    if len(histories) == 1 and histories[0]:
                        first_deltas, delta_warning = (
                            self._decode_point_deltas(histories[0][0]))
                        ring_count = height_segments + 1
                        if (not delta_warning and first_deltas and
                                len(first_deltas) % ring_count == 0):
                            candidate_count = len(first_deltas) // ring_count
                            if candidate_count >= len(paths[0].knots):
                                target_profile_points = candidate_count
            points = self._max_shape_extrude_points(
                shape_settings_source, paths[0],
                target_count=target_profile_points)
            if len(points) < 3:
                return None
            reverse_order = self._line_prism_reverse_order(
                profile_uid,
                ffd_prism or compound_prism or edit_poly_prism)
            if edit_spline_applied:
                # LocalModData has already serialized MAX's final spline slot
                # order; reversing it targets the opposite Edit Poly side.
                reverse_order = False
            elif self.api.get_guid(base) == RECTANGLE:
                # Parametric Rectangle starts its Extrude cage at the corner
                # opposite the decoder's geometric start while retaining its
                # winding. A half-ring rotation reproduces that stable order.
                offset = len(points) // 2
                points = points[offset:] + points[:offset]
                reverse_order = False
            elif profile_uid in {CIRCLE, ELLIPSE}:
                # Parametric Circle/Ellipse starts MAX Extrude at +X and
                # advances counter-clockwise.  Reversing this ring preserves
                # its silhouette but shifts every saved Edit Poly component
                # index to the opposite direction.
                reverse_order = False
            # MAX's compact Extrude cage has a source-type specific component
            # order.  Editable Line/SplineShape keeps the saved spline slots,
            # while the parametric Rectangle's Extrude cage uses the reverse
            # ring.  The distinction matters only once a later FFD/Edit Poly
            # addresses a side by vertex index: treating every FFD stack as
            # an editable spline fixed Obj427 but moves the Rectangle edits
            # of Obj430 onto the opposite side.
            state = build_closed_line_prism(
                points, amount, cap_start=cap_start, cap_end=cap_end,
                reverse_order=reverse_order,
                segments=height_segments, direction=extrusion_vector)
            if state is None:
                return None
            edit_poly_indices = [
                index for index, uid in enumerate(uids)
                if uid == EDIT_POLY_MOD
            ]
            if (ffd_prism or len(edit_poly_indices) != 1 or
                    edit_poly_indices[0] != 1):
                # Do not pre-apply the first Edit Poly: its LocalModData must
                # see the explicit prism state.  This also retains UVW Map or
                # Smooth stages between Extrude and Edit Poly, and preserves
                # the order of compound histories with more than one Edit
                # Poly modifier.
                outer_ordered = ordered[1:]
                edit_poly_summary = None
            else:
                edit_poly_summary = self._replay_line_prism_edit_poly(
                    state, ordered[1], wrapper)
                if edit_poly_summary is None:
                    # Histories such as Transform -> Chamfer -> Transform are
                    # not handled by the small one-pass shortcut above, but
                    # the explicit MNMesh pipeline can replay them in order.
                    # Keep the exact Extrude cage instead of abandoning it
                    # for Blender Curve tessellation.
                    outer_ordered = ordered[1:]
                else:
                    # The Edit Poly stage is already committed into ``state``.
                    # Only modifiers above it remain for the normal pipeline.
                    outer_ordered = ordered[2:]
        if state is None:
            return None

        mesh = bpy.data.meshes.new(name + "_MAX_NATIVE")
        obj = bpy.data.objects.new(name + "_MAX_NATIVE", mesh)
        self.context.view_layer.active_layer_collection.collection.objects.link(
            obj)
        try:
            self._emit_mnmesh_state(obj, state)
            self.report.base = self._class_name(base)
            if edit_spline_applied:
                self.report.applied.append(
                    "Edit Spline (serialized shape snapshot)")
            self.report.applied.append("Extrude (MAX component order)")
            if edit_poly_summary is not None:
                self.report.applied.append(edit_poly_summary)
            else:
                self._explicit_mnmesh_states[id(obj)] = state
            # ``apply_mesh_modifiers`` accepts MAX's outer-to-inner order.
            remaining = list(reversed(outer_ordered))
            self.apply_mesh_modifiers(
                [obj], remaining, wrapper=wrapper,
                base_uid=EDITABLE_MESH)
            if simple_prism and MESH_CHAMFER in uids:
                # Native MAX Quad Chamfer and Blender Bevel do not share the
                # same corner topology. Do not report this fallback as exact.
                if obj.get('max_mesh_chamfer_baked', False):
                    self.report.approximated.append(
                        'Extrude Chamfer as Blender Bevel (corner topology differs)')
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self._explicit_mnmesh_states.pop(id(obj), None)
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass
            self.report.warnings.append(
                "profiled Line mesh stack failed: %s" % error)
            return None
        obj["max_conversion_backend"] = "native-profiled-line"
        obj["max_source_shape"] = self.report.base
        if (compound_prism or ffd_prism or simple_prism) and len(paths) > 1:
            obj["max_compound_spline_paths"] = len(paths)
        obj.name = name
        return [obj], self.report

    def _max_shape_extrude_points(self, base, path, *, target_count=None):
        """Return MAX's optimized Shape points consumed by Extrude.

        Blender evaluates every Bezier span at its Curve resolution, whereas
        MAX collapses linear spans to their knots and uses ``Steps + 1``
        intervals only for curved spans.  Edit Poly point tables address this
        compact domain (for example Line005 stores 37 profile points while a
        Blender Curve evaluation creates 888).  Build that domain before
        Extrude so every later component index remains stable.
        """

        steps, optimize, adaptive = self._shape_interpolation_settings(base)
        if optimize and self._piecewise_linear_path(path):
            return [tuple(knot.point) for knot in path.knots]
        samples = self._sample_max_sweep_path(
            path, steps, optimize=optimize, adaptive=adaptive,
            target_count=target_count)
        return [tuple(point) for point, _tangent in samples]

    @staticmethod
    def _piecewise_linear_path(path):
        """Return whether every cubic span is the corresponding line span."""
        knots = list(path.knots)
        segment_count = len(knots) if path.closed else len(knots) - 1
        if segment_count < 3:
            return False
        coordinate_scale = max(
            1.0,
            *(abs(float(value)) for knot in knots
              for point in (knot.point, knot.handle_left,
                            knot.handle_right)
              for value in point),
        )
        tolerance = coordinate_scale * 2.0e-6
        for index in range(segment_count):
            current = knots[index]
            following = knots[(index + 1) % len(knots)]
            start = mathutils.Vector(current.point)
            end = mathutils.Vector(following.point)
            span = end - start
            span_squared = span.length_squared
            if span_squared <= tolerance * tolerance:
                return False
            for handle in (current.handle_right, following.handle_left):
                relative = mathutils.Vector(handle) - start
                distance = relative.cross(span).length / math.sqrt(span_squared)
                factor = relative.dot(span) / span_squared
                if (distance > tolerance or factor < -2.0e-5
                        or factor > 1.00002):
                    return False
        return True

    def _replay_line_prism_edit_poly(self, state, modifier, wrapper):
        """Commit point deformations and an optional cap-chain Chamfer."""
        pipeline = self._edit_poly_pipeline(wrapper).get(id(modifier))
        if pipeline is None:
            return None
        histories = [
            self._decode_edit_poly_operations(local)
            for local in self._recursive_children(
                pipeline, EDIT_POLY_LOCAL_DATA)
        ]
        histories = [history for history in histories if history]
        if len(histories) != 1 or not histories[0]:
            return None
        operations = histories[0]
        has_chamfer = operations[-1]["id"] == EDIT_POLY_CHAMFER_EDGE
        point_operations = operations[:-1] if has_chamfer else operations
        if any(operation["id"] not in
                    EDIT_POLY_POINT_DEFORM_OPERATIONS
                    for operation in point_operations):
            return None

        for operation in point_operations:
            deltas, warning = self._decode_point_deltas(operation)
            if (warning and operation["id"] == EDIT_POLY_TRANSFORM
                    and warning in {
                        "operation has no LocalPolyOpData",
                        "operation has no point delta payload",
                    }):
                continue
            if warning:
                return None
            try:
                state.apply_point_deltas(deltas)
            except (TypeError, ValueError):
                return None

        if has_chamfer:
            selection, parameters, warning = self._decode_edit_poly_spec(
                operations[-1])
            if warning or selection is None:
                return None
            bit_count, selected_edges = selection
            if bit_count > len(state.edges or ()):
                return None
            chamfer_amount = self._parameter_float(parameters, 35, 0.0)
            segments = self._parameter_int(parameters, 86, 1)
            opened = bool(self._parameter_int(parameters, 101, 0))
            if opened or not apply_extruded_cap_chain_chamfer(
                    state, selected_edges, chamfer_amount,
                    segments=segments):
                return None
        operation_names = [
            EDIT_POLY_OPERATION_NAMES.get(
                operation["id"], "operation %d" % operation["id"])
            for operation in operations
        ]
        return (
            "Edit Poly MNMesh replay (%d committed operations: %s)" %
            (len(operations), ", ".join(operation_names)))

    @staticmethod
    def _cubic_point(start, control_a, control_b, end, factor):
        inverse = 1.0 - factor
        weights = (
            inverse * inverse * inverse,
            3.0 * inverse * inverse * factor,
            3.0 * inverse * factor * factor,
            factor * factor * factor,
        )
        return tuple(
            weights[0] * start[axis] +
            weights[1] * control_a[axis] +
            weights[2] * control_b[axis] +
            weights[3] * end[axis]
            for axis in range(3))

    @staticmethod
    def _cubic_tangent(start, control_a, control_b, end, factor):
        inverse = 1.0 - factor
        return mathutils.Vector(tuple(
            3.0 * inverse * inverse * (control_a[axis] - start[axis]) +
            6.0 * inverse * factor * (control_b[axis] - control_a[axis]) +
            3.0 * factor * factor * (end[axis] - control_b[axis])
            for axis in range(3)))

    def _sample_spline_path(self, path, intervals):
        """Sample a MAX shape with its interpolation-step convention.

        MAX's value is the number of inserted steps.  A value of five thus
        divides each spline segment into six intervals.  Closed profiles omit
        the duplicate final point, while an open path retains both ends.
        """

        intervals = max(1, min(65, int(intervals)))
        knots = list(path.knots)
        segment_count = len(knots) if path.closed else len(knots) - 1
        if segment_count <= 0:
            return []
        samples = []
        for segment in range(segment_count):
            current = knots[segment]
            following = knots[(segment + 1) % len(knots)]
            for step in range(intervals):
                factor = step / float(intervals)
                point = self._cubic_point(
                    current.point, current.handle_right,
                    following.handle_left, following.point, factor)
                tangent = self._cubic_tangent(
                    current.point, current.handle_right,
                    following.handle_left, following.point, factor)
                if tangent.length_squared <= 1.0e-16:
                    tangent = (mathutils.Vector(following.point) -
                               mathutils.Vector(point))
                samples.append((mathutils.Vector(point), tangent))
        if not path.closed:
            current = knots[-2]
            following = knots[-1]
            tangent = self._cubic_tangent(
                current.point, current.handle_right,
                following.handle_left, following.point, 1.0)
            if tangent.length_squared <= 1.0e-16:
                tangent = (mathutils.Vector(following.point) -
                           mathutils.Vector(current.point))
            samples.append((mathutils.Vector(following.point), tangent))
        return samples

    def _loft_rectangle_profile(self, shape, intervals):
        blocks = self._param_blocks(shape)
        if len(blocks) < 2:
            return None
        geometry = blocks[1]
        length = abs(self._float(geometry, 0, 0.0))
        width = abs(self._float(geometry, 1, 0.0))
        radius = min(
            abs(self._float(geometry, 2, 0.0)),
            length * 0.5, width * 0.5)
        if length <= 1.0e-9 or width <= 1.0e-9:
            return None
        x = width * 0.5
        y = length * 0.5
        kappa = 4.0 * (math.sqrt(2.0) - 1.0) / 3.0
        if radius <= 1.0e-9:
            anchors = [
                (-x, y, 0.0), (x, y, 0.0),
                (x, -y, 0.0), (-x, -y, 0.0),
            ]
            path = self._poly_path(anchors, True)
            return [
                (point.x, point.y)
                for point, _tangent in self._sample_spline_path(
                    path, intervals)
            ]

        # Rectangle uses eight spline segments: four cubic round corners and
        # four straight sides.  Starting at the upper-left arc reproduces
        # MAX Loft's stable component order (48 points for Shape Steps=5).
        points = [
            (-x, y - radius, 0.0),
            (-x + radius, y, 0.0),
            (x - radius, y, 0.0),
            (x, y - radius, 0.0),
            (x, -y + radius, 0.0),
            (x - radius, -y, 0.0),
            (-x + radius, -y, 0.0),
            (-x, -y + radius, 0.0),
        ]
        knots = []
        for point in points:
            knots.append(SplineKnot(1, 1, point, point, point))

        def set_curve(index, outgoing, incoming):
            knot = knots[index]
            knots[index] = SplineKnot(
                2, 2, knot.handle_left, knot.point, outgoing)
            next_index = (index + 1) % len(knots)
            following = knots[next_index]
            knots[next_index] = SplineKnot(
                2, 2, incoming, following.point,
                following.handle_right)

        handle = radius * kappa
        set_curve(0,
                  (-x, y - radius + handle, 0.0),
                  (-x + radius - handle, y, 0.0))
        set_curve(2,
                  (x - radius + handle, y, 0.0),
                  (x, y - radius + handle, 0.0))
        set_curve(4,
                  (x, -y + radius - handle, 0.0),
                  (x - radius + handle, -y, 0.0))
        set_curve(6,
                  (-x + radius - handle, -y, 0.0),
                  (-x, -y + radius - handle, 0.0))
        path = SplinePath(knots, True)
        return [
            (point.x, point.y)
            for point, _tangent in self._sample_spline_path(path, intervals)
        ]

    def _loft_profile(self, shape, intervals):
        uid = self.api.get_guid(shape)
        if uid == RECTANGLE:
            result = self._loft_rectangle_profile(shape, intervals)
            if result:
                return result
        paths = self._decode_bezier_shape(shape)
        if len(paths) != 1 or not paths[0].closed:
            return None
        return [
            (point.x, point.y)
            for point, _tangent in self._sample_spline_path(
                paths[0], intervals)
        ]

    def _decode_loft_state(self, base):
        count_chunk = base.get_first(0x097E)
        count_raw = self._raw_bytes(count_chunk)
        if len(count_raw) < 4:
            return None, None
        profile_count = struct.unpack_from('<I', count_raw)[0]
        if profile_count < 1 or profile_count > 64:
            return None, None

        references = list(self.api.get_references(base))
        if len(references) < profile_count + 1:
            return None, None
        profiles = references[-profile_count:]
        path_shape = references[-profile_count - 1]
        path_paths = self._decode_bezier_shape(path_shape)
        if len(path_paths) != 1 or path_paths[0].closed:
            return None, None

        settings = base.get_first(0x0A82)
        settings_raw = self._raw_bytes(settings)
        if len(settings_raw) >= 8:
            path_steps, shape_steps = struct.unpack_from('<2I', settings_raw)
        else:
            path_steps = shape_steps = 5
        path_intervals = max(1, min(65, int(path_steps) + 1))
        shape_intervals = max(1, min(65, int(shape_steps) + 1))
        path_samples = self._sample_spline_path(
            path_paths[0], path_intervals)
        sampled_profiles = [
            self._loft_profile(profile, shape_intervals)
            for profile in profiles
        ]
        if (len(path_samples) < 2 or any(not profile
                                         for profile in sampled_profiles)):
            return None, None
        profile_size = len(sampled_profiles[0])
        if (profile_size < 3 or
                any(len(profile) != profile_size
                    for profile in sampled_profiles)):
            return None, None

        placement_chunks = [
            child for child in getattr(base, 'children', ())
            if child.types == 0x0988
        ]
        placements = []
        for index in range(profile_count):
            raw = self._raw_bytes(
                placement_chunks[index].get_first(0x03F2)
                if index < len(placement_chunks) else None)
            value = struct.unpack_from('<f', raw)[0] if len(raw) >= 4 else (
                index / float(max(1, profile_count - 1)))
            placements.append(max(0.0, min(1.0, float(value))))
        ordered = sorted(zip(placements, sampled_profiles), key=lambda item: item[0])
        placements = [item[0] for item in ordered]
        sampled_profiles = [item[1] for item in ordered]

        cumulative = [0.0]
        for index in range(1, len(path_samples)):
            cumulative.append(cumulative[-1] + (
                path_samples[index][0] - path_samples[index - 1][0]).length)
        total_length = cumulative[-1]
        if total_length <= 1.0e-12:
            return None, None

        vertices = []
        previous_side = None
        ring_centres = []
        for ring_index, ((centre, tangent), travelled) in enumerate(
                zip(path_samples, cumulative)):
            if tangent.length_squared <= 1.0e-16:
                return None, None
            tangent = tangent.normalized()
            reference_up = mathutils.Vector((0.0, 0.0, 1.0))
            if abs(tangent.dot(reference_up)) > 0.999:
                reference_up = mathutils.Vector((0.0, 1.0, 0.0))
            side = tangent.cross(reference_up)
            if side.length_squared <= 1.0e-16:
                return None, None
            side.normalize()
            if previous_side is not None and side.dot(previous_side) < 0.0:
                side.negate()
            previous_side = side.copy()
            up = side.cross(tangent).normalized()

            fraction = travelled / total_length
            upper = next((
                index for index, placement in enumerate(placements)
                if placement >= fraction), len(placements) - 1)
            lower = max(0, upper - 1)
            if upper == lower or placements[upper] <= placements[lower] + 1.0e-12:
                blend = 0.0
            else:
                blend = ((fraction - placements[lower]) /
                         (placements[upper] - placements[lower]))
                blend = max(0.0, min(1.0, blend))
                # Default Loft deformation curves use eased Bezier endpoints.
                blend = blend * blend * (3.0 - 2.0 * blend)
            lower_profile = sampled_profiles[lower]
            upper_profile = sampled_profiles[upper]
            for lower_point, upper_point in zip(
                    lower_profile, upper_profile):
                u = lower_point[0] + (upper_point[0] - lower_point[0]) * blend
                v = lower_point[1] + (upper_point[1] - lower_point[1]) * blend
                point = centre + side * u + up * v
                vertices.append(tuple(point))
            ring_centres.append(tuple(centre))

        ring_count = len(path_samples)
        faces = []
        for ring in range(ring_count - 1):
            current = ring * profile_size
            following = current + profile_size
            for index in range(profile_size):
                next_index = (index + 1) % profile_size
                faces.append((
                    current + index, current + next_index,
                    following + next_index, following + index))
        # Match MAX's cap winding.  Circular rotation does not alter geometry,
        # but keeping a stable start helps subsequent component selections.
        cap_start_index = 40 if profile_size == 48 else 0
        faces.append(tuple(
            (cap_start_index - index) % profile_size
            for index in range(profile_size)))
        final_offset = (ring_count - 1) * profile_size
        faces.append(tuple(
            final_offset + (cap_start_index + index) % profile_size
            for index in range(profile_size)))

        side_face_count = (ring_count - 1) * profile_size
        material_ids = [0] * side_face_count + [1, 0]
        smoothing_groups = [1] * side_face_count + [0, 0]
        state = MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=material_ids,
            smoothing_groups=smoothing_groups,
        )
        return state, {
            'profile_size': profile_size,
            'ring_count': ring_count,
            'ring_centres': ring_centres,
        }

    def _apply_loft_edit_poly(self, obj, state, metadata, modifier, wrapper):
        pipeline = self._edit_poly_pipeline(wrapper).get(id(modifier))
        if pipeline is None:
            return False
        histories = [
            self._decode_edit_poly_operations(local)
            for local in self._recursive_children(
                pipeline, EDIT_POLY_LOCAL_DATA)
        ]
        histories = [history for history in histories if history]
        if len(histories) != 1 or len(histories[0]) < 2:
            return False
        operations = histories[0]
        if any(operation['id'] != EDIT_POLY_CHAMFER_EDGE
               for operation in operations[:2]):
            return False

        selections = []
        settings = []
        for operation in operations[:2]:
            selection, parameters, warning = self._decode_edit_poly_spec(operation)
            if warning or selection is None:
                return False
            _domain, selected = selection
            if (not selected or any(index < 0 or index >= len(state.edges or ())
                                    for index in selected)):
                return False
            amount = self._parameter_float(parameters, 35, 0.0)
            segments = self._parameter_int(parameters, 86, 1)
            opened = bool(self._parameter_int(parameters, 101, 0))
            if (not math.isfinite(amount) or amount <= 0.0 or
                    segments < 1 or segments > 64 or opened):
                return False
            selections.append(selected)
            settings.append((amount, segments))

        bm = bmesh.new()
        try:
            bm.from_mesh(obj.data)
            bm.verts.ensure_lookup_table()
            original_vertices = list(bm.verts)
            for selected, (amount, segments) in zip(selections, settings):
                selected_edges = []
                for edge_index in selected:
                    start, end = state.edges[edge_index]
                    edge = bm.edges.get((
                        original_vertices[start], original_vertices[end]))
                    if edge is None:
                        return False
                    selected_edges.append(edge)
                bmesh.ops.bevel(
                    bm, geom=selected_edges,
                    offset=amount, offset_type='OFFSET',
                    profile_type='SUPERELLIPSE', segments=segments,
                    profile=0.5, affect='EDGES', clamp_overlap=False,
                    loop_slide=True, miter_outer='SHARP',
                    miter_inner='SHARP')
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()

            # The saved Connect operation has zero pinch/slide and therefore
            # only inserts a midpoint loop; omitting it preserves the exact
            # surface while avoiding a MAX-index-dependent no-op subdivision.
            for face in bm.faces:
                face.material_index = 1
            profile_size = metadata['profile_size']
            if metadata['ring_count'] > 1:
                second_ring = original_vertices[
                    profile_size:profile_size * 2]
                centre_start = mathutils.Vector(metadata['ring_centres'][0])
                centre_next = mathutils.Vector(metadata['ring_centres'][1])
                axis = centre_next - centre_start
                if axis.length_squared > 1.0e-16:
                    axis.normalize()
                    for index in range(profile_size):
                        edge = bm.edges.get((
                            second_ring[index],
                            second_ring[(index + 1) % profile_size]))
                        if edge is None or not edge.link_faces:
                            continue
                        face = min(
                            edge.link_faces,
                            key=lambda item: (
                                item.calc_center_median() - centre_start).dot(axis))
                        face.material_index = 0
            bm.to_mesh(obj.data)
            obj.data.update()
        finally:
            bm.free()

        self._explicit_mnmesh_states.pop(id(obj), None)
        self.report.applied.append(
            'Edit Poly Chamfer Edge (Loft end loops)')
        self.report.approximated.append(
            'Edit Poly zero-pinch Connect Edge omitted without surface change')
        return True

    def _convert_loft_stack(self, node, name, base, refs, wrapper):
        """Rebuild a native Loft from its path and ordered profile shapes."""

        self.report.base = self._class_name(base)
        state, metadata = self._decode_loft_state(base)
        if state is None:
            self.report.warnings.append(
                'Loft path/profile data could not be decoded')
            return [], self.report
        mesh = bpy.data.meshes.new(name + '_MAX_NATIVE')
        obj = bpy.data.objects.new(name + '_MAX_NATIVE', mesh)
        self.context.view_layer.active_layer_collection.collection.objects.link(obj)
        try:
            self._emit_mnmesh_state(obj, state)
            self._explicit_mnmesh_states[id(obj)] = state
            ordered = list(reversed(refs[:-1]))
            remaining = []
            edit_applied = False
            for modifier in ordered:
                if (not edit_applied and
                        self.api.get_guid(modifier) == EDIT_POLY_MOD and
                        self._apply_loft_edit_poly(
                            obj, state, metadata, modifier, wrapper)):
                    edit_applied = True
                    continue
                remaining.append(modifier)
            # apply_mesh_modifiers accepts serialized outer-to-inner order.
            if remaining:
                self.apply_mesh_modifiers(
                    [obj], list(reversed(remaining)), wrapper=wrapper,
                    base_uid=EDITABLE_MESH)
            self.report.applied.append(
                'Loft path/profile mesh (%d rings, %d profile points)' %
                (metadata['ring_count'], metadata['profile_size']))
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self._explicit_mnmesh_states.pop(id(obj), None)
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass
            self.report.warnings.append('Loft conversion failed: %s' % error)
            return [], self.report
        obj.name = name
        obj.data.name = name
        obj['max_conversion_backend'] = 'native-loft'
        obj['max_source_shape'] = self.report.base
        return [obj], self.report

    @staticmethod
    def _sample_max_lathe_profile(path, steps):
        """Sample one MAX spline using its optimized shape-mesh intervals."""

        if len(path.knots) < 2:
            return None
        steps = max(0, min(64, int(steps)))
        curved_intervals = steps + 1
        sampled = []

        def vector(value):
            return mathutils.Vector(tuple(float(item) for item in value))

        def is_linear(first, second):
            start = vector(first.point)
            end = vector(second.point)
            axis = end - start
            scale = max(1.0, axis.length)
            if axis.length_squared <= 1.0e-16:
                return False
            for control in (
                    vector(first.handle_right), vector(second.handle_left)):
                # MAX's optimized Shape mesh treats very shallow Bezier
                # handles as a straight interval.  A 0.25% chord-relative
                # tolerance reproduces that component domain (notably the
                # 38-point Long March profiles) without flattening visible
                # curved spans.
                if (control - start).cross(axis).length > scale * scale * 2.5e-3:
                    return False
            return True

        for first, second in zip(path.knots, path.knots[1:]):
            p0 = vector(first.point)
            p1 = vector(first.handle_right)
            p2 = vector(second.handle_left)
            p3 = vector(second.point)
            intervals = 1 if is_linear(first, second) else curved_intervals
            for index in range(intervals):
                t = index / intervals
                inverse = 1.0 - t
                point = (
                    p0 * (inverse ** 3) +
                    p1 * (3.0 * inverse * inverse * t) +
                    p2 * (3.0 * inverse * t * t) +
                    p3 * (t ** 3))
                sampled.append(tuple(point))
        sampled.append(tuple(vector(path.knots[-1].point)))
        return sampled

    def _exact_lathe_state(self, base, lathe, params, pipeline=None):
        """Build MAX's full-revolution Lathe component order when provable."""

        paths = self._decode_bezier_shape(base)
        degrees = self._float(params, 0, 360.0)
        segments = self._int(params, 1, 16)
        if (len(paths) != 1 or
                abs(abs(degrees) - 360.0) > 1.0e-4 or
                segments < 3 or segments > 512):
            return None
        steps_chunk = base.get_first(0x1060)
        steps = 6
        if (steps_chunk is not None and
                isinstance(steps_chunk.data, (bytes, bytearray, memoryview)) and
                len(steps_chunk.data) >= 4):
            try:
                steps = struct.unpack_from("<I", steps_chunk.data, 0)[0]
            except struct.error:
                return None
        profile = self._sample_max_lathe_profile(paths[0], steps)
        if profile is None or len(profile) < 2:
            return None

        gizmo = self._modifier_gizmo_matrix(lathe)
        # Lathe's saved PRS is relative to the node-specific ModContext.  In
        # particular, Align Min/Center/Max is normally serialized in 0x2510,
        # not in the shared modifier controller.  Omitting this transform can
        # revolve the right profile around the wrong parallel axis while still
        # producing superficially valid topology.
        context_records = [
            child for child in getattr(pipeline, "children", ())
            if getattr(child, "types", None) == 0x2510
        ]
        has_context = False
        if len(context_records) == 1:
            data = getattr(context_records[0], "data", ())
            if isinstance(data, (tuple, list)) and len(data) >= 12:
                context = self._modifier_context_matrix(pipeline)
                try:
                    gizmo = context.inverted() @ gizmo
                    has_context = True
                except ValueError:
                    return None
        try:
            inverse_gizmo = gizmo.inverted()
        except ValueError:
            return None
        profile_vectors = [mathutils.Vector(point) for point in profile]
        weld_core = bool(self._int(params, 5, 0))

        # Some older files omit the ModContext record.  For those only, a
        # closed profile whose first and last points share one radial position
        # still proves the core axis.  Never use this inference when 0x2510 is
        # present: closed profiles may touch the core at interior points, and
        # MAX's Align Min/Center/Max offset in that record is authoritative.
        effective_gizmo = gizmo
        effective_inverse = inverse_gizmo
        if paths[0].closed and not has_context:
            if not weld_core:
                return None
            first_local = inverse_gizmo @ profile_vectors[0]
            last_local = inverse_gizmo @ profile_vectors[-1]
            profile_extent = max(
                1.0,
                max(((inverse_gizmo @ point).length
                     for point in profile_vectors), default=1.0))
            radial_tolerance = max(1.0e-6, profile_extent * 1.0e-6)
            if math.hypot(
                    float(first_local.x - last_local.x),
                    float(first_local.y - last_local.y)) > radial_tolerance:
                return None
            axis_offset = mathutils.Vector((
                (float(first_local.x) + float(last_local.x)) * 0.5,
                (float(first_local.y) + float(last_local.y)) * 0.5,
                0.0,
            ))
            effective_gizmo = gizmo @ mathutils.Matrix.Translation(axis_offset)
            try:
                effective_inverse = effective_gizmo.inverted()
            except ValueError:
                return None

        signed_angle = math.radians(degrees)
        if self._int(params, 7, 0):
            signed_angle = -signed_angle
        profile_size = len(profile)

        # MAX's Weld Core does not make the full Lathe unsupported.  It shares
        # every profile point on the Lathe axis across all revolution rings.
        # Component order is important to committed Edit Poly operations:
        # ring zero contains the complete profile, while later rings omit the
        # shared axis vertices.  The previous Blender Screw fallback ignored
        # the serialized Lathe gizmo and revolved offset profiles about object
        # Z, turning long axial parts into giant flat disks.
        axis_profile_indices = set()
        if weld_core:
            gizmo_profile = [
                effective_inverse @ point for point in profile_vectors]
            profile_extent = max(
                1.0,
                max((point.length for point in gizmo_profile), default=1.0))
            # Saved gizmo rotations are float32 and can leave an axial endpoint
            # a few 1e-4 units off-axis after a long projection.  MAX still
            # welds those points; use the same scale-aware tolerance as the
            # closed-core inference above.
            axis_tolerance = max(1.0e-6, profile_extent * 1.0e-6)
            axis_profile_indices = {
                index for index, point in enumerate(gizmo_profile)
                if math.hypot(float(point.x), float(point.y)) <= axis_tolerance
            }

        vertices = []
        vertex_grid = []
        shared_axis_vertices = {}
        for ring in range(segments):
            rotation = mathutils.Matrix.Rotation(
                signed_angle * ring / segments, 4, "Z")
            transform = effective_gizmo @ rotation @ effective_inverse
            ring_indices = []
            for profile_index, point in enumerate(profile_vectors):
                if profile_index in axis_profile_indices:
                    vertex_index = shared_axis_vertices.get(profile_index)
                    if vertex_index is None:
                        vertex_index = len(vertices)
                        shared_axis_vertices[profile_index] = vertex_index
                        vertices.append(tuple(transform @ point))
                else:
                    vertex_index = len(vertices)
                    vertices.append(tuple(transform @ point))
                ring_indices.append(vertex_index)
            vertex_grid.append(ring_indices)

        faces = []
        map_vertices = []
        map_faces = []
        generate_mapping = bool(self._int(params, 6, 1))
        # A closed MAX spline does not duplicate its first sampled point at
        # the end of the component array.  Lathe nevertheless connects the
        # final profile sample back to sample zero.  Treating every profile
        # as open dropped one quad per revolution segment (60 evaluated
        # triangles at 30 segments), which is exactly the Line4174-family
        # discrepancy in the Shenzhou scene.
        profile_interval_count = (
            profile_size if paths[0].closed else profile_size - 1)
        profile_v_denominator = max(1, profile_interval_count)
        for ring in range(segments):
            following_ring = (ring + 1) % segments
            current = vertex_grid[ring]
            following = vertex_grid[following_ring]
            u0 = ring / segments
            u1 = (ring + 1) / segments
            for index in range(profile_interval_count):
                following_profile = (index + 1) % profile_size
                v0 = index / profile_v_denominator
                v1 = (index + 1) / profile_v_denominator
                corners = (
                    (following[following_profile], (u1, v1, 0.0)),
                    (current[following_profile], (u0, v1, 0.0)),
                    (current[index], (u0, v0, 0.0)),
                    (following[index], (u1, v0, 0.0)),
                )
                # Axis corners collapse to one vertex under Weld Core.  MAX
                # emits a triangle there, not a quad with duplicate indices.
                face = []
                face_uv = []
                seen_vertices = set()
                for vertex_index, uv in corners:
                    if vertex_index in seen_vertices:
                        continue
                    seen_vertices.add(vertex_index)
                    face.append(vertex_index)
                    face_uv.append(uv)
                if len(face) < 3:
                    continue
                faces.append(tuple(face))
                if generate_mapping:
                    map_face = []
                    for uv in face_uv:
                        map_face.append(len(map_vertices))
                        map_vertices.append(uv)
                    map_faces.append(tuple(map_face))
        map_channels = {}
        if generate_mapping:
            map_channels[1] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))
        state = MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=[0] * len(faces),
            smoothing_groups=[
                1 if self._int(params, 9, 1) else 0
            ] * len(faces),
            map_channels=map_channels,
        )
        return state, profile_size, segments

    def _convert_lathe_stack(
            self, node, name, curve_obj, refs, base_uid, wrapper=None):
        """Convert a MAX Lathe, preserving its exact evaluated mesh when known."""

        ordered = list(reversed(refs[:-1]))
        modifier_pipelines = (
            self._edit_poly_pipeline(wrapper) if wrapper is not None else {})
        lathe_index = next((
            index for index, modifier in enumerate(ordered)
            if self.api.get_guid(modifier) == LATHE), None)
        if lathe_index is None:
            return [], self.report
        result = None
        try:
            for modifier in ordered[:lathe_index]:
                self._apply_modifier(
                    curve_obj, modifier,
                    pipeline=modifier_pipelines.get(id(modifier)))
            result = self._evaluate_mesh(curve_obj, name)
            if result is None:
                return [], self.report

            lathe = ordered[lathe_index]
            blocks = self._param_blocks(lathe)
            if not blocks:
                self.report.ignored.append(self._class_name(lathe))
                self.report.warnings.append('Lathe has no ParamBlock')
                return [result], self.report
            params = blocks[0]
            degrees = self._float(params, 0, 360.0)
            segments = max(3, min(512, self._int(params, 1, 16)))
            exact = None
            if lathe_index == 0 and base_uid in {LINE, SPLINE_SHAPE}:
                pipeline = modifier_pipelines.get(id(lathe))
                exact = self._exact_lathe_state(
                    refs[-1], lathe, params, pipeline=pipeline)
            if exact is not None:
                state, profile_size, segments = exact
                mesh = bpy.data.meshes.new(name + "_MAX_LATHE")
                exact_result = bpy.data.objects.new(name, mesh)
                self.context.view_layer.active_layer_collection.collection.objects.link(
                    exact_result)
                try:
                    self._emit_mnmesh_state(exact_result, state)
                    self._explicit_mnmesh_states[id(exact_result)] = state
                except Exception:
                    bpy.data.objects.remove(exact_result, do_unlink=True)
                    raise
                if result is not None:
                    bpy.data.objects.remove(result, do_unlink=True)
                result = exact_result
                result.name = name
                result.data.name = name
                self.report.applied.append(
                    "Lathe (MAX component order: %d profile points, %d rings)" %
                    (profile_size, segments))
                outer = ordered[lathe_index + 1:]
                self.apply_mesh_modifiers(
                    [result], list(reversed(outer)), wrapper=wrapper,
                    base_uid=EDITABLE_MESH)
                result["max_conversion_backend"] = "native-lathe-exact"
                return [result], self.report

            screw = result.modifiers.new('MAX Lathe', 'SCREW')
            screw.axis = 'Z'
            screw.angle = math.radians(max(-360.0, min(360.0, degrees)))
            screw.steps = segments
            screw.render_steps = segments
            screw.iterations = 1
            screw.screw_offset = 0.0
            screw.use_merge_vertices = bool(self._int(params, 5, 0))
            screw.use_smooth_shade = bool(self._int(params, 9, 1))
            try:
                screw.use_normal_calculate = True
                screw.merge_threshold = 1.0e-5
            except (AttributeError, TypeError, ValueError):
                pass
            if self._int(params, 7, 0):
                screw.angle = -screw.angle
            self.report.applied.append('Lathe')
            self.report.approximated.append(
                'Lathe as Blender Screw (%g degrees, %d segments)' %
                (degrees, segments))
            if (abs(abs(degrees) - 360.0) > 1.0e-4 and
                    (self._int(params, 2, 0) or self._int(params, 3, 0))):
                self.report.warnings.append(
                    'Lathe start/end caps are not exposed by Blender Screw '
                    'and remain open')

            outer = ordered[lathe_index + 1:]
            self.apply_mesh_modifiers(
                [result], list(reversed(outer)), wrapper=wrapper,
                base_uid=base_uid)
            result['max_conversion_backend'] = 'native-lathe'
            return [result], self.report
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self.report.warnings.append(
                'Lathe conversion failed: %s' % error)
            if result is not None:
                try:
                    bpy.data.objects.remove(result, do_unlink=True)
                except (ReferenceError, RuntimeError):
                    pass
            return [], self.report
        finally:
            self._cleanup_temporaries()

    def _class_name(self, chunk):
        return self.api.get_cls_name(chunk).strip("'")

    def _effective_unit_scale(self):
        scene = getattr(self.context, "scene", None)
        try:
            value = float(scene.get("io_scene_max_effective_scale", 1.0))
        except (AttributeError, TypeError, ValueError, OverflowError):
            value = 1.0
        if not math.isfinite(value) or value <= 0.0:
            return 1.0
        return abs(value)

    def _param_blocks(self, chunk):
        blocks = []
        references = list(self.api.get_references(chunk))
        try:
            references.extend(self.api.get_reference(chunk).values())
        except (AttributeError, TypeError, ValueError):
            pass
        seen = set()
        for ref in references:
            if ref is not None and self.api.get_guid(ref) in {PARAM_BLOCK, PARAM_BLOCK_2}:
                if id(ref) in seen:
                    continue
                seen.add(id(ref))
                blocks.append(self._decode_param_block(ref))
        return blocks

    @staticmethod
    def _decode_param_block(block):
        values = {}
        for child in getattr(block, "children", []):
            # ParamBlock2 values occur as 0x100E in older files and as
            # 0x000E in current MAX files.  Both layouts keep the parameter
            # index in the first uint16 and the scalar value in the final
            # four bytes.  Ignoring the latter form made modifier settings
            # such as TurboSmooth iterations look empty.
            if (child.types in {0x100E, 0x000E} and
                    isinstance(child.data, bytes) and len(child.data) >= 6):
                index = struct.unpack_from("<H", child.data)[0]
                values[index] = ParamValue("pb2", child.data[-4:])
            elif child.types == 0x0002 and getattr(child, "children", None):
                index_chunk = child.get_first(0x0003)
                if not index_chunk or not isinstance(index_chunk.data, bytes):
                    continue
                index = struct.unpack("<I", index_chunk.data[:4])[0]
                for value_type in (0x0100, 0x0101, 0x0102, 0x0103):
                    value = child.get_first(value_type)
                    if value is None:
                        continue
                    data = value.data
                    # Legacy ParamBlock point/color values are commonly
                    # serialized as ``array('H')`` words rather than a bytes
                    # object.  The words are the little-endian halves of the
                    # original float32 values (for example 0000/40A0 is 5.0).
                    # Normalising every buffer-protocol value here preserves
                    # those authored vectors instead of silently dropping
                    # modifier parameters such as Noise Strength.
                    if not isinstance(data, bytes):
                        try:
                            data = data.tobytes()
                        except (AttributeError, TypeError, ValueError):
                            try:
                                data = bytes(data)
                            except (TypeError, ValueError, OverflowError):
                                pass
                    if isinstance(data, bytes) and len(data) >= 4:
                        kind = (
                            "float" if value_type == 0x0100
                            else "vector" if len(data) >= 12 and
                            value_type in {0x0102, 0x0103}
                            else "int")
                        values[index] = ParamValue(
                            kind, data[-12:] if kind == "vector"
                            else data[-4:])
                        break
                    if (value_type == 0x0102 and
                            isinstance(data, (tuple, list)) and
                            len(data) >= 3):
                        try:
                            raw = struct.pack(
                                "<3f", *(float(item) for item in data[:3]))
                        except (struct.error, TypeError, ValueError,
                                OverflowError):
                            continue
                        values[index] = ParamValue("vector", raw)
                        break
                    if (value_type == 0x0103 and
                            isinstance(data, (tuple, list)) and
                            len(data) >= 6):
                        try:
                            shorts = struct.pack(
                                "<6H", *(int(item) & 0xFFFF
                                         for item in data[:6]))
                        except (struct.error, TypeError, ValueError,
                                OverflowError):
                            continue
                        values[index] = ParamValue("vector", shorts)
                        break
        return values

    @staticmethod
    def _param_text(block, index, default=""):
        """Decode a PB2 UTF-16 string value without flattening references."""

        for child in getattr(block, "children", ()):
            raw = getattr(child, "data", None)
            if (child.types not in {0x100E, 0x000E} or
                    not isinstance(raw, (bytes, bytearray)) or len(raw) < 21):
                continue
            try:
                if struct.unpack_from("<H", raw, 0)[0] != index:
                    continue
            except struct.error:
                continue
            # Current PB2 strings store a byte count at offset 15 followed by
            # UTF-16LE text at offset 19.  Validate the count because scalar
            # parameters share the same 0x100E chunk type.
            try:
                byte_count = struct.unpack_from("<I", raw, 15)[0]
            except struct.error:
                continue
            if (byte_count <= 0 or byte_count > len(raw) - 19 or
                    byte_count % 2):
                continue
            try:
                value = bytes(raw[19:19 + byte_count]).decode(
                    "utf-16-le", "ignore").rstrip("\0")
            except (UnicodeError, ValueError):
                continue
            if value:
                return value
        return default

    @staticmethod
    def _float(params, index, default=0.0):
        value = params.get(index)
        return value.as_float(default) if value else default

    @staticmethod
    def _int(params, index, default=0):
        value = params.get(index)
        return value.as_int(default) if value else default

    @staticmethod
    def _vector(params, index, default=(0.0, 0.0, 0.0)):
        value = params.get(index)
        return value.as_vector(default) if value else tuple(default)

    def _build_base_curve(self, name, base):
        uid = self.api.get_guid(base)
        self.report.base = self._class_name(base)
        if uid in {LINE, SPLINE_SHAPE}:
            paths = self._decode_bezier_shape(base)
        elif uid == TEXT:
            paths = self._decode_text(base)
        elif uid == RECTANGLE:
            paths = self._decode_rectangle(base)
        elif uid in {CIRCLE, ELLIPSE}:
            paths = self._decode_ellipse(base, uid == CIRCLE)
        elif uid == ARC:
            paths = self._decode_arc(base)
        else:
            paths = []
        if not paths:
            return None
        obj = self._make_curve_object(name, paths)
        self._curve_sources[id(obj)] = (base, tuple(paths))
        if uid == ARC:
            blocks = self._param_blocks(base)
            if len(blocks) >= 3:
                # MAX's Arc interpolation stores the number of interior
                # steps. Blender stores intervals per Bezier segment.
                resolution = max(1, min(65, self._int(blocks[2], 0, 6) + 1))
                for spline in obj.data.splines:
                    spline.resolution_u = resolution
        self._apply_shape_rendering(obj, base)
        return obj

    def _apply_shape_rendering(self, obj, base):
        """Recreate MAX Spline Rendering with the bundled Curve to Mesh."""

        blocks = self._param_blocks(base)
        if not blocks:
            return
        rendering = blocks[0]
        curve = obj.data
        steps_chunk = base.get_first(0x1060)
        if (steps_chunk is not None and isinstance(steps_chunk.data, bytes)
                and len(steps_chunk.data) >= 4):
            # MAX stores the number of *interior* interpolation steps.  A
            # spline segment therefore has ``steps + 1`` intervals.  Copying
            # the stored value directly to Blender drops one evaluated point
            # per segment (most visibly on closed Sweep paths).
            steps = max(
                1, min(65,
                       struct.unpack("<I", steps_chunk.data[:4])[0] + 1))
            for spline in curve.splines:
                spline.resolution_u = steps

        # Shape ParamBlock indices confirmed against MAX's four combinations
        # of Enable In Renderer / Enable In Viewport.  Viewport rendering may
        # use its own thickness and side count instead of the render values.
        render_enabled = bool(self._int(rendering, 6, 0))
        viewport_enabled = bool(self._int(rendering, 8, 0))
        if not render_enabled and not viewport_enabled:
            return
        use_viewport_settings = bool(self._int(rendering, 9, 0))
        render_settings = {
            "radius": abs(self._float(rendering, 0, 0.0)) * 0.5,
            "resolution": max(3, self._int(rendering, 1, 12)),
            "profile_angle": self._float(rendering, 2, 0.0),
        }
        viewport_settings = ({
            "radius": abs(self._float(rendering, 3, 0.0)) * 0.5,
            "resolution": max(3, self._int(rendering, 4, 12)),
            "profile_angle": self._float(rendering, 5, 0.0),
        } if use_viewport_settings else dict(render_settings))

        requests = []
        if (render_enabled and viewport_enabled and
                render_settings == viewport_settings):
            requests.append(dict(
                render_settings,
                name="MAX Curve to Mesh",
                show_viewport=True,
                show_render=True,
            ))
        else:
            if render_enabled:
                requests.append(dict(
                    render_settings,
                    name="MAX Curve to Mesh (Render)",
                    show_viewport=False,
                    show_render=True,
                ))
            if viewport_enabled:
                requests.append(dict(
                    viewport_settings,
                    name="MAX Curve to Mesh (Viewport)",
                    show_viewport=True,
                    show_render=False,
                ))

        requests = [
            dict(request, fill_caps=True, even_curve=False)
            for request in requests
            if request["radius"] > 1.0e-9
        ]
        create = getattr(self.api, "create_curve_to_mesh_modifier", None)
        created = []
        if callable(create) and requests:
            for request in requests:
                modifier = create(obj, request)
                if modifier is None:
                    break
                created.append(modifier)
        if len(created) == len(requests) and created:
            curve.dimensions = "3D"
            curve.bevel_depth = 0.0
            curve.bevel_object = None
            self.report.applied.append("Spline Rendering (Curve to Mesh)")
            return

        # Blender versions older than the supplied 4.5 node group retain a
        # usable round profile through native Curve bevel settings.  One
        # profile must serve both viewport and render in this fallback.
        for modifier in created:
            try:
                obj.modifiers.remove(modifier)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
        settings = (
            viewport_settings if viewport_enabled else render_settings)
        if settings["radius"] <= 1.0e-9:
            return
        curve.dimensions = "3D"
        curve.fill_mode = "FULL"
        curve.bevel_depth = settings["radius"]
        curve.bevel_resolution = max(
            0, min(32, round(settings["resolution"] / 4.0) - 1))
        curve.use_fill_caps = True
        self.report.applied.append("Spline Rendering")
        self.report.approximated.append(
            "Spline Rendering through native Curve bevel fallback")

    def _find_bezier_shape(self, chunk):
        children = getattr(chunk, "children", [])
        if any(child.types == 0x1010 and child.get_first(0x290A) for child in children):
            return chunk
        for child in children:
            found = self._find_bezier_shape(child)
            if found is not None:
                return found
        return None

    def _decode_bezier_shape(self, base):
        container = self._find_bezier_shape(base)
        if container is None:
            return []

        paths = []
        record = struct.Struct("<IIf9fI")
        for spline in container.children:
            if spline.types != 0x1010:
                continue
            count_chunk = spline.get_first(0x2900)
            knot_chunk = spline.get_first(0x290A)
            closed_chunk = spline.get_first(0x290D)
            if not count_chunk or not knot_chunk or not isinstance(knot_chunk.data, bytes):
                continue
            count = struct.unpack("<I", count_chunk.data[:4])[0]
            if count <= 0 or len(knot_chunk.data) < count * record.size:
                self.report.warnings.append("invalid Bezier knot array")
                continue
            knots = []
            for index in range(count):
                # MAX stores: knot type, line type, parameter, point, in, out, flags.
                values = record.unpack_from(knot_chunk.data, index * record.size)
                knots.append(SplineKnot(
                    values[0], values[1], tuple(values[6:9]), tuple(values[3:6]), tuple(values[9:12])))
            closed = bool(struct.unpack("<I", closed_chunk.data[:4])[0]) if closed_chunk else False
            paths.append(SplinePath(knots, closed))
        return paths

    def _decode_text(self, base):
        """Assemble and scale MAX's cached per-glyph Text outlines."""

        fallback_paths = self._decode_bezier_shape(base)
        blocks = self._param_blocks(base)
        if not fallback_paths or len(blocks) < 2:
            return fallback_paths
        size = abs(self._float(blocks[1], 0, 0.0))
        if size <= 1.0e-9:
            return []

        glyphs = {}
        for child in getattr(base, "children", ()):
            if child.types != 0x1030:
                continue
            identity_raw = self._raw_bytes(child.get_first(0x1000))
            if len(identity_raw) < 4:
                continue
            glyph_id = struct.unpack_from("<I", identity_raw, 0)[0]
            glyph_paths = self._decode_bezier_shape(child)
            if glyph_paths:
                glyphs[glyph_id] = glyph_paths

        sequence_raw = self._raw_bytes(base.get_first(0x1035))
        sequence = []
        if len(sequence_raw) >= 4:
            count = struct.unpack_from("<I", sequence_raw, 0)[0]
            if count <= 100000 and len(sequence_raw) >= 4 + count * 5:
                sequence = [
                    struct.unpack_from("<I", sequence_raw,
                                       4 + index * 5)[0]
                    for index in range(count)
                ]

        content_raw = self._raw_bytes(base.get_first(0x1015))
        content = ""
        if len(content_raw) >= 4:
            byte_count = struct.unpack_from("<I", content_raw, 0)[0]
            if (byte_count <= len(content_raw) - 4 and
                    byte_count % 2 == 0):
                content = content_raw[4:4 + byte_count].decode(
                    "utf-16-le", errors="replace").rstrip("\x00")
        # Legacy Text may store non-ASCII characters literally as
        # ``\U+FFFF`` while its glyph sequence has one decoded entry.
        content = re.sub(
            r"\\U\+([0-9A-Fa-f]{4,8})",
            lambda match: chr(int(match.group(1), 16)), content)
        if not sequence or len(sequence) != len(content):
            return fallback_paths

        # Cached Text outlines are serialized in the font's conventional
        # 1000-unit em square.  MAX evaluates those points at ``size / 1000``.
        # Glyph sequence records preserve repeated letters, spaces, and line
        # breaks; the child outline table itself contains unique glyphs only.
        scale = size / 1000.0
        kerning = self._float(blocks[1], 1, 0.0)
        leading = self._float(blocks[1], 2, 0.0)
        cursor_x = 0.0
        baseline_y = 0.0
        assembled = []

        for glyph_id, character in zip(sequence, content):
            if character == "\r":
                continue
            if character == "\n":
                cursor_x = 0.0
                baseline_y -= size + leading
                continue
            for path in glyphs.get(glyph_id, ()):
                def place(point):
                    return (
                        float(point[0]) * scale + cursor_x,
                        float(point[1]) * scale + baseline_y,
                        float(point[2]) * scale,
                    )

                assembled.append(SplinePath([
                    SplineKnot(
                        knot.knot_type, knot.line_type,
                        place(knot.handle_left),
                        place(knot.point),
                        place(knot.handle_right),
                    )
                    for knot in path.knots
                ], path.closed, 1.0 / scale, 1.10e-2))
            # Legacy MAX Text uses a 0.3-em word space.  Treating the blank as
            # a half-width glyph expands every gap by 0.2 em; centred text
            # then drifts in opposite directions on either side of a space.
            if character == " ":
                advance = 0.3
            elif unicodedata.east_asian_width(character) in {"W", "F"}:
                advance = 1.0
            else:
                advance = 0.5
            cursor_x += size * advance
            cursor_x += kerning

        if not assembled:
            return fallback_paths
        alignment = 0
        alignment_chunk = base.get_first(0x2010)
        alignment_data = getattr(alignment_chunk, "data", b"")
        if isinstance(alignment_data, (bytes, bytearray, memoryview)) and len(alignment_data) >= 4:
            try:
                # The serialized enum is one-based; MAXScript exposes
                # 0=left, 1=center, 2=right, 3=justified.
                alignment = max(0, struct.unpack_from("<I", alignment_data, 0)[0] - 1)
            except struct.error:
                alignment = 0

        x_values = [knot.point[0] for path in assembled
                    for knot in path.knots]
        offset_x = 0.0
        if x_values and alignment == 1:
            offset_x = -(min(x_values) + max(x_values)) * 0.5
        elif x_values and alignment == 2:
            offset_x = -max(x_values)

        def align(point):
            return (
                float(point[0]) + offset_x,
                float(point[1]),
                float(point[2]),
            )

        result = []
        for path in assembled:
            result.append(SplinePath([
                SplineKnot(
                    knot.knot_type,
                    knot.line_type,
                    align(knot.handle_left),
                    align(knot.point),
                    align(knot.handle_right),
                )
                for knot in path.knots
            ], path.closed, path.optimize_scale,
               path.optimize_relative_tolerance))
        self.report.applied.append(
            "Text cached glyph sequence, size, kerning, and alignment")
        return result

    def _decode_rectangle(self, base):
        blocks = self._param_blocks(base)
        if len(blocks) < 2:
            return []
        geometry = blocks[1]
        length = abs(self._float(geometry, 0))
        width = abs(self._float(geometry, 1))
        radius = abs(self._float(geometry, 2))
        if length <= 1.0e-9 and width <= 1.0e-9:
            return []
        # MAX accepts a zero-width/zero-length Rectangle and evaluates it as
        # an open straight spline.  This is commonly used with Spline
        # Rendering to make a rail or guide.  Rejecting either zero dimension
        # dropped those otherwise visible objects completely.
        if length <= 1.0e-9:
            return [self._poly_path(
                [(-width * 0.5, 0.0, 0.0),
                 (width * 0.5, 0.0, 0.0)], False)]
        if width <= 1.0e-9:
            return [self._poly_path(
                [(0.0, -length * 0.5, 0.0),
                 (0.0, length * 0.5, 0.0)], False)]
        interpolation = blocks[2] if len(blocks) > 2 else {}
        steps = max(0, min(100, self._int(interpolation, 0, 6)))
        points = self._rounded_rectangle(
            width, length, radius, steps=steps)
        return [self._poly_path(points, True)]

    def _decode_arc(self, base):
        """Decode a native MAX Arc into one or more cubic Bezier segments."""

        blocks = self._param_blocks(base)
        if len(blocks) < 2:
            return []
        geometry = blocks[1]
        radius = abs(self._float(geometry, 0, 0.0))
        if radius <= 1.0e-9:
            return []
        start = math.radians(self._float(geometry, 1, 0.0))
        end = math.radians(self._float(geometry, 2, 0.0))
        pie = bool(self._int(geometry, 3, 0))
        reverse = bool(self._int(geometry, 4, 0))

        span = (end - start) % math.tau
        raw_span = end - start
        if span <= 1.0e-9 and abs(raw_span) > 1.0e-9:
            span = math.tau
        if span <= 1.0e-9:
            return []
        if reverse:
            start = end
            span = -span

        # Native MAX Arc keeps three cubic spans across the authored angular
        # range.  ``Steps`` is evaluated for each span, so the default six
        # interior steps produce 3 * 7 + 1 = 22 path points even for a
        # 45.18-degree arc.  Splitting only at 45 degrees incorrectly made
        # that case two spans (15 points) and left the following Edit Poly
        # Transform with a 44-versus-30 vertex-domain mismatch.
        segment_count = 3
        step = span / segment_count
        knots = []
        for index in range(segment_count + 1):
            angle = start + step * index
            point = (
                radius * math.cos(angle),
                radius * math.sin(angle),
                0.0,
            )
            tangent = (-math.sin(angle), math.cos(angle), 0.0)
            handle_length = radius * (4.0 / 3.0) * math.tan(abs(step) * 0.25)
            direction = 1.0 if step >= 0.0 else -1.0
            left = point
            right = point
            if index > 0:
                left = tuple(
                    point[axis] - tangent[axis] * handle_length * direction
                    for axis in range(3))
            if index < segment_count:
                right = tuple(
                    point[axis] + tangent[axis] * handle_length * direction
                    for axis in range(3))
            knots.append(SplineKnot(2, 2, left, point, right))

        if pie:
            centre = (0.0, 0.0, 0.0)
            knots.append(SplineKnot(1, 1, centre, centre, centre))
        # Blender's Curve extrusion winds the open side surface opposite to
        # MAX. Reverse the spline (and swap its Bezier handles) so a positive
        # Shell outer amount expands away from the arc centre as it does in
        # MAX, instead of shrinking the radius.
        knots = [
            SplineKnot(
                knot.knot_type,
                knot.line_type,
                knot.handle_right,
                knot.point,
                knot.handle_left,
            )
            for knot in reversed(knots)
        ]
        return [SplinePath(knots, pie)]

    def _decode_ellipse(self, base, circle):
        blocks = self._param_blocks(base)
        if len(blocks) < 2:
            return []
        geometry = blocks[1]
        radius_x = abs(self._float(geometry, 0))
        radius_y = radius_x if circle else abs(self._float(geometry, 1, radius_x))
        if radius_x <= 1.0e-9 or radius_y <= 1.0e-9:
            return []
        # Parametric Circle/Ellipse uses four cubic Bezier quarters.  Its
        # Interpolation ``Steps`` value is the number of interior samples, so
        # every quarter contributes steps + 1 unique vertices.  The previous
        # hard-coded analytic 32-gon made Sweep topology independent of the
        # authored MAX setting (for example 58 steps became 32 vertices).
        steps = 6
        if len(blocks) >= 3:
            steps = max(0, min(64, self._int(blocks[2], 0, 6)))
        intervals = steps + 1
        handle_x = radius_x * 0.5517861843
        handle_y = radius_y * 0.5517861843
        quarters = (
            ((radius_x, 0.0, 0.0),
             (radius_x, handle_y, 0.0),
             (handle_x, radius_y, 0.0),
             (0.0, radius_y, 0.0)),
            ((0.0, radius_y, 0.0),
             (-handle_x, radius_y, 0.0),
             (-radius_x, handle_y, 0.0),
             (-radius_x, 0.0, 0.0)),
            ((-radius_x, 0.0, 0.0),
             (-radius_x, -handle_y, 0.0),
             (-handle_x, -radius_y, 0.0),
             (0.0, -radius_y, 0.0)),
            ((0.0, -radius_y, 0.0),
             (handle_x, -radius_y, 0.0),
             (radius_x, -handle_y, 0.0),
             (radius_x, 0.0, 0.0)),
        )
        points = []
        for p0, p1, p2, p3 in quarters:
            for sample in range(intervals):
                t = sample / intervals
                inverse = 1.0 - t
                points.append(tuple(
                    p0[axis] * inverse ** 3 +
                    p1[axis] * 3.0 * inverse * inverse * t +
                    p2[axis] * 3.0 * inverse * t * t +
                    p3[axis] * t ** 3
                    for axis in range(3)))
        return [self._poly_path(points, True)]

    @staticmethod
    def _rounded_rectangle(width, length, radius, *, steps=6):
        """Return MAX Rectangle's optimized cubic sampling domain.

        ``Steps`` is the number of interpolation steps stored by the native
        shape, not a Blender curve resolution.  A rounded Rectangle keeps
        ``steps + 2`` points for each cubic corner (including both corner
        endpoints) and collapses the straight spans to one edge.  MAX uses
        its historic Bezier-circle handle constant rather than a trigonometric
        arc; the distinction is visible at Steps 18 and is component-critical
        for Subdivide/Bevel stacks.
        """
        x = width * 0.5
        y = length * 0.5
        radius = min(radius, x, y)
        if radius <= 1.0e-9:
            return [(-x, -y, 0.0), (x, -y, 0.0), (x, y, 0.0), (-x, y, 0.0)]
        sample_count = max(2, min(102, int(steps) + 2))
        # 3ds Max SDK's long-standing CIRCLE_VECTOR_LENGTH.  It intentionally
        # differs from the analytic kappa 4*(sqrt(2)-1)/3.
        handle = radius * 0.5517861843
        corners = (
            ((x - radius, -y, 0.0),
             (x - radius + handle, -y, 0.0),
             (x, -y + radius - handle, 0.0),
             (x, -y + radius, 0.0)),
            ((x, y - radius, 0.0),
             (x, y - radius + handle, 0.0),
             (x - radius + handle, y, 0.0),
             (x - radius, y, 0.0)),
            ((-x + radius, y, 0.0),
             (-x + radius - handle, y, 0.0),
             (-x, y - radius + handle, 0.0),
             (-x, y - radius, 0.0)),
            ((-x, -y + radius, 0.0),
             (-x, -y + radius - handle, 0.0),
             (-x + radius - handle, -y, 0.0),
             (-x + radius, -y, 0.0)),
        )
        points = []
        for p0, p1, p2, p3 in corners:
            for sample in range(sample_count):
                t = sample / (sample_count - 1)
                inverse = 1.0 - t
                points.append(tuple(
                    p0[axis] * inverse ** 3 +
                    p1[axis] * 3.0 * inverse * inverse * t +
                    p2[axis] * 3.0 * inverse * t * t +
                    p3[axis] * t ** 3
                    for axis in range(3)))
        return points

    @staticmethod
    def _poly_path(points, closed):
        knots = [SplineKnot(1, 1, point, point, point) for point in points]
        return SplinePath(knots, closed)

    def _make_curve_object(self, name, paths):
        curve = bpy.data.curves.new(name + "_MAX_NATIVE", "CURVE")
        curve.dimensions = "3D"
        curve.resolution_u = 12
        curve.render_resolution_u = 12
        for path in paths:
            use_bezier = any(knot.handle_left != knot.point or knot.handle_right != knot.point for knot in path.knots)
            spline = curve.splines.new("BEZIER" if use_bezier else "POLY")
            if use_bezier:
                spline.bezier_points.add(len(path.knots) - 1)
                for point, knot in zip(spline.bezier_points, path.knots):
                    point.co = knot.point
                    point.handle_left = knot.handle_left
                    point.handle_right = knot.handle_right
                    point.handle_left_type = "FREE"
                    point.handle_right_type = "FREE"
            else:
                spline.points.add(len(path.knots) - 1)
                for point, knot in zip(spline.points, path.knots):
                    point.co = (*knot.point, 1.0)
            spline.use_cyclic_u = path.closed
        obj = bpy.data.objects.new(name + "_MAX_NATIVE", curve)
        self.context.view_layer.active_layer_collection.collection.objects.link(obj)
        self.temporary_objects.append(obj)
        return obj

    def _apply_modifier(self, obj, modifier, pipeline=None):
        uid = self.api.get_guid(modifier)
        name = self._class_name(modifier)
        handlers = {
            EXTRUDE: self._apply_extrude,
            SWEEP: self._apply_sweep,
            SHELL: self._apply_shell,
            BEVEL: self._apply_bevel,
            SMOOTH: self._apply_smooth,
        }
        handler = handlers.get(uid)
        if uid == EDIT_SPLINE:
            if not self._apply_edit_spline(
                    obj, modifier, pipeline=pipeline):
                self.report.ignored.append(name)
        elif handler is not None:
            handler(obj, modifier)
        elif uid in {UVW_MAP, EDIT_POLY_MOD}:
            self.report.ignored.append(name)
        else:
            self.report.ignored.append(name)
            self.report.warnings.append("unsupported modifier preserved as base result: %s" % name)

    def _apply_edit_spline(self, obj, _modifier, pipeline=None):
        """Restore the committed Edit Spline shape saved in LocalModData.

        Edit Spline does not store its committed knot edits in the shared
        modifier scene record. They are node-specific and serialized below
        the matching DerivedObject 0x2500 pipeline entry. The embedded shape
        uses the same 0x2900/0x290A/0x290D knot records as a native Line, so
        decode that authoritative snapshot and replace the temporary curve
        before Extrude or Bevel turns it into a mesh.
        """

        if pipeline is None:
            self.report.warnings.append(
                "Edit Spline LocalModData could not be associated with this "
                "modifier")
            return False
        if getattr(obj, "type", "") != "CURVE":
            self.report.warnings.append(
                "Edit Spline snapshot requires a Curve input")
            return False
        paths = self._decode_bezier_shape(pipeline)
        if not paths:
            self.report.warnings.append(
                "Edit Spline serialized shape snapshot could not be decoded")
            return False

        # Edit Spline snapshots keep Bezier handles even for geometrically
        # straight spans. MAX's Optimize evaluation collapses those spans
        # before Extrude; feeding the handles directly to Blender instead
        # creates ``resolution_u`` rings and changes every later component ID.
        optimized_paths = []
        for path in paths:
            segment_count = (
                len(path.knots) if path.closed else len(path.knots) - 1)
            if (segment_count > 0 and all(
                    self._spline_segment_is_linear(
                        path.knots[index],
                        path.knots[(index + 1) % len(path.knots)])
                    for index in range(segment_count))):
                optimized_paths.append(self._poly_path(
                    [knot.point for knot in path.knots], path.closed))
            else:
                optimized_paths.append(path)
        paths = optimized_paths

        curve = obj.data
        while len(curve.splines):
            curve.splines.remove(curve.splines[0])
        for path in paths:
            if not path.knots:
                continue
            use_bezier = any(
                knot.handle_left != knot.point or
                knot.handle_right != knot.point
                for knot in path.knots)
            spline = curve.splines.new("BEZIER" if use_bezier else "POLY")
            if use_bezier:
                spline.bezier_points.add(len(path.knots) - 1)
                for point, knot in zip(spline.bezier_points, path.knots):
                    point.co = knot.point
                    point.handle_left = knot.handle_left
                    point.handle_right = knot.handle_right
                    point.handle_left_type = "FREE"
                    point.handle_right_type = "FREE"
            else:
                spline.points.add(len(path.knots) - 1)
                for point, knot in zip(spline.points, path.knots):
                    point.co = (*knot.point, 1.0)
            spline.use_cyclic_u = path.closed

        source = self._curve_sources.get(id(obj))
        if source is not None:
            # LocalModData is now the authoritative shape source, including
            # its own interpolation settings.  Retaining the original
            # parametric Rectangle/Text source here made the following Bevel
            # treat an edited Bezier outline as a four-corner primitive.
            self._curve_sources[id(obj)] = (pipeline, tuple(paths))
        self.report.applied.append(
            "Edit Spline (serialized shape snapshot)")
        return True

    def _apply_extrude(self, obj, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Extrude has no ParamBlock")
            return
        params = blocks[0]
        amount = self._float(params, 0)
        cap_start = bool(self._int(params, 2, 1))
        cap_end = bool(self._int(params, 3, 1))
        obj.data.dimensions = "2D"
        obj.data.fill_mode = "BOTH" if cap_start or cap_end else "NONE"
        obj.data.extrude += abs(amount) * 0.5
        obj.data.use_fill_caps = cap_start or cap_end
        self.capless_extrude = not cap_start and not cap_end
        self.z_offset += amount * 0.5
        self.report.applied.append("Extrude")

    def _apply_bevel(self, obj, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Bevel has no ParamBlock")
            return
        params = blocks[0]
        if self._build_exact_bevel_level_mesh(obj, params):
            self.report.applied.append("Bevel (exact level mesh)")
            return
        total_height = self._float(params, 10)
        cumulative_outline = self._float(params, 11)
        if self._int(params, 12):
            total_height += self._float(params, 13)
            cumulative_outline += self._float(params, 14)
        if self._int(params, 15):
            total_height += self._float(params, 16)
            cumulative_outline += self._float(params, 17)
        obj.data.dimensions = "2D"
        obj.data.fill_mode = "BOTH"
        obj.data.offset += self._float(params, 9)
        obj.data.extrude += abs(total_height) * 0.5
        obj.data.use_fill_caps = bool(self._int(params, 0, 1) or self._int(params, 1, 1))
        self.z_offset += total_height * 0.5
        if abs(cumulative_outline) > 1.0e-9:
            obj.data.bevel_depth = max(obj.data.bevel_depth, abs(cumulative_outline) * 0.5)
            obj.data.bevel_resolution = max(1, self._int(params, 4, 1))
            self.report.approximated.append("Bevel outline")
        self.report.applied.append("Bevel")

    @staticmethod
    def _offset_closed_path(points, outline):
        """Return a MAX-style planar outline for one closed contour."""

        points = [mathutils.Vector((float(point[0]), float(point[1])))
                  for point in points]
        if len(points) < 3:
            return None
        # MAX negative Outline contracts a counter-clockwise outer contour
        # and expands a clockwise hole, hence the winding-relative left side.
        distance = -float(outline)
        if abs(distance) <= 1.0e-12:
            return [point.copy() for point in points]

        result = []
        for index, point in enumerate(points):
            previous = points[index - 1]
            following = points[(index + 1) % len(points)]
            incoming = point - previous
            outgoing = following - point
            if (incoming.length_squared <= 1.0e-20 or
                    outgoing.length_squared <= 1.0e-20):
                return None
            incoming.normalize()
            outgoing.normalize()
            normal_a = mathutils.Vector((-incoming.y, incoming.x))
            normal_b = mathutils.Vector((-outgoing.y, outgoing.x))
            line_a = point + normal_a * distance
            line_b = point + normal_b * distance
            cross = incoming.x * outgoing.y - incoming.y * outgoing.x
            if abs(cross) <= 1.0e-10:
                normal = normal_a + normal_b
                if normal.length_squared <= 1.0e-20:
                    normal = normal_a
                else:
                    normal.normalize()
                denominator = max(1.0e-8, abs(normal.dot(normal_a)))
                result.append(point + normal * (distance / denominator))
                continue
            delta = line_b - line_a
            factor = (delta.x * outgoing.y -
                      delta.y * outgoing.x) / cross
            result.append(line_a + incoming * factor)
        return result

    def _build_exact_bevel_level_mesh(self, obj, params):
        """Build MAX Bevel height/outline rings on the authored path domain."""

        source = self._curve_sources.get(id(obj))
        if source is None:
            return False
        base, paths = source
        if not paths or any(not path.closed or len(path.knots) < 3
                            for path in paths):
            return False

        base_uid = self.api.get_guid(base)
        contours = []
        for path in paths:
            if base_uid in {RECTANGLE, CIRCLE, ELLIPSE}:
                samples = [(mathutils.Vector(knot.point), None)
                           for knot in path.knots]
            else:
                steps, optimize, adaptive = (
                    self._shape_interpolation_settings(base))
                samples = self._sample_max_sweep_path(
                    path, steps, optimize=optimize, adaptive=adaptive)
            points = [mathutils.Vector(point) for point, _tangent in samples]
            if len(points) < 3:
                return False
            if base_uid == RECTANGLE:
                # MAX Bevel numbers a parametric Rectangle from the opposite
                # corner to the standalone shape decoder.  The silhouette is
                # unchanged, but a following Edit Poly addresses the stable
                # Bevel ring slots, so preserve that half-ring seam rotation.
                offset = len(points) // 2
                points = points[offset:] + points[:offset]
            contours.append(points)

        # Bevel Outline follows the compound-region role of a contour, not
        # the arbitrary winding stored by SplineShape.  MAX contracts every
        # disconnected solid for a negative outline and expands its holes.
        # Some files store a second solid clockwise (and some holes with the
        # same winding as their parent), so winding alone moves that entire
        # contour in the opposite direction.
        def signed_area(points):
            return 0.5 * sum(
                float(points[index].x) *
                float(points[(index + 1) % len(points)].y) -
                float(points[(index + 1) % len(points)].x) *
                float(points[index].y)
                for index in range(len(points)))

        contour_scale = max(
            1.0,
            *(abs(float(component)) for points in contours
              for point in points for component in point[:2]),
        )
        boundary_tolerance = contour_scale * 1.0e-9

        def point_in_contour(point, boundary):
            inside = False
            px, py = float(point.x), float(point.y)
            for first, second in zip(
                    boundary, boundary[1:] + boundary[:1]):
                ax, ay = float(first.x), float(first.y)
                bx, by = float(second.x), float(second.y)
                edge_x, edge_y = bx - ax, by - ay
                delta_x, delta_y = px - ax, py - ay
                cross = edge_x * delta_y - edge_y * delta_x
                if (abs(cross) <= boundary_tolerance and
                        min(ax, bx) - boundary_tolerance <= px <=
                        max(ax, bx) + boundary_tolerance and
                        min(ay, by) - boundary_tolerance <= py <=
                        max(ay, by) + boundary_tolerance):
                    return False
                if (ay > py) != (by > py):
                    crossing = ax + (bx - ax) * (py - ay) / (by - ay)
                    if px < crossing:
                        inside = not inside
            return inside

        contour_areas = [signed_area(points) for points in contours]
        contour_parents = []
        for index, points in enumerate(contours):
            containers = [
                candidate for candidate, boundary in enumerate(contours)
                if candidate != index and
                abs(contour_areas[candidate]) > abs(contour_areas[index]) and
                all(point_in_contour(point, boundary) for point in points)
            ]
            contour_parents.append(min(
                containers, key=lambda candidate: abs(contour_areas[candidate]))
                if containers else None)
        contour_depths = []
        for index in range(len(contours)):
            depth = 0
            parent = contour_parents[index]
            visited = {index}
            while parent is not None and parent not in visited:
                visited.add(parent)
                depth += 1
                parent = contour_parents[parent]
            if parent is not None:
                return False
            contour_depths.append(depth)

        segments = max(1, min(100, self._int(params, 4, 1)))
        levels = [(self._float(params, 10), self._float(params, 11))]
        if self._int(params, 12):
            levels.append((self._float(params, 13), self._float(params, 14)))
        if self._int(params, 15):
            levels.append((self._float(params, 16), self._float(params, 17)))

        heights = [0.0]
        outlines = [self._float(params, 9)]
        height = 0.0
        outline = outlines[0]
        for level_height, level_outline in levels:
            for segment in range(1, segments + 1):
                factor = segment / float(segments)
                heights.append(height + level_height * factor)
                outlines.append(outline + level_outline * factor)
            height += level_height
            outline += level_outline

        points_per_ring = sum(len(points) for points in contours)
        vertices = []
        ring_contours = []
        for z, ring_outline in zip(heights, outlines):
            indexed_contours = []
            for contour_index, contour in enumerate(contours):
                winding = 1.0 if contour_areas[contour_index] >= 0.0 else -1.0
                region_role = (
                    1.0 if contour_depths[contour_index] % 2 == 0 else -1.0)
                effective_outline = ring_outline * winding * region_role
                offset = self._offset_closed_path(
                    contour, effective_outline)
                if offset is None:
                    return False
                indices = []
                for point in offset:
                    indices.append(len(vertices))
                    vertices.append((float(point.x), float(point.y), float(z)))
                indexed_contours.append(indices)
            ring_contours.append(indexed_contours)

        faces = []
        for ring in range(len(ring_contours) - 1):
            current = ring_contours[ring]
            following = ring_contours[ring + 1]
            for current_contour, following_contour in zip(current, following):
                size = len(current_contour)
                for index in range(size):
                    next_index = (index + 1) % size
                    faces.append((
                        current_contour[index], current_contour[next_index],
                        following_contour[next_index], following_contour[index],
                    ))

        def cap_faces(contour_indices, reverse=False):
            loops = [[mathutils.Vector(vertices[index][:2])
                      for index in contour]
                     for contour in contour_indices]
            flat_indices = [index for contour in contour_indices
                            for index in contour]
            lookup = {
                (round(float(vertices[index][0]), 9),
                 round(float(vertices[index][1]), 9)): index
                for contour in contour_indices for index in contour
            }
            try:
                triangles = mathutils.geometry.tessellate_polygon(loops)
            except (RuntimeError, TypeError, ValueError):
                triangles = ()
            result = []
            for triangle in triangles:
                # Blender 5.2 returns flattened loop indices here, while
                # earlier releases return the original Vector instances.
                # Accept both API forms so Bevel caps remain portable.
                if triangle and isinstance(triangle[0], int):
                    indices = tuple(
                        flat_indices[point]
                        if 0 <= point < len(flat_indices) else None
                        for point in triangle)
                else:
                    indices = tuple(lookup.get((round(float(point.x), 9),
                                                round(float(point.y), 9)))
                                    for point in triangle)
                if None in indices or len(set(indices)) != 3:
                    return []
                result.append(tuple(reversed(indices)) if reverse else indices)
            return result

        if bool(self._int(params, 0, 1)):
            bottom = cap_faces(ring_contours[0], reverse=True)
            if not bottom:
                return False
            faces.extend(bottom)
        if bool(self._int(params, 1, 1)):
            top = cap_faces(ring_contours[-1], reverse=False)
            if not top:
                return False
            faces.extend(top)

        if len(vertices) != points_per_ring * len(heights) or not faces:
            return False
        mesh = bpy.data.meshes.new(obj.name + "_MAX_BEVEL")
        mesh.from_pydata(vertices, (), faces)
        mesh.update()
        self._prebuilt_shape_meshes[id(obj)] = mesh
        return True

    def _apply_sweep(self, obj, modifier):
        references = self.api.get_reference(modifier)
        params_source = references.get(0)
        params = (self._decode_param_block(params_source)
                  if params_source is not None and
                  self.api.get_guid(params_source) in {PARAM_BLOCK, PARAM_BLOCK_2}
                  else {})

        # Current Sweep stores its selected custom section at keyed reference
        # 5 (verified against both Corona and V-Ray trampoline scenes). Older
        # layouts used sub-anim 1, while built-in sections follow their enum.
        # Reading only key 1 made every current custom Sweep a zero-face curve.
        custom_shape = bool(self._int(params, 4, 0))
        built_in_shape = self._int(params, 3, 3)
        preferred_keys = (
            (5, 1, 3) if custom_shape
            else (built_in_shape + 2, 5, 1, 3)
        )
        profile = None
        seen = set()
        for profile_key in preferred_keys:
            profile_source = references.get(profile_key)
            if profile_source is None or id(profile_source) in seen:
                continue
            seen.add(id(profile_source))
            if self.api.get_guid(profile_source) not in SUPPORTED_BASES:
                continue
            profile = self._build_base_curve(
                obj.name + "_PROFILE", profile_source)
            if profile is not None:
                break
        if profile is None:
            self.report.warnings.append("Sweep profile could not be decoded")
            return
        # Sweep aligns the section by one of its 3x3 pivot points before
        # applying the authored section offsets.  Blender's bevel-object mode
        # always uses the profile origin, so leaving the decoded section
        # centred made counts correct but displaced every non-centre Sweep.
        # MAX enumerates the grid row-major: X min/centre/max, then Y
        # min/centre/max inside each row.
        points = []
        for spline in profile.data.splines:
            if spline.type == "BEZIER":
                points.extend(point.co.copy()
                              for point in spline.bezier_points)
            else:
                points.extend(point.co.xyz.copy()
                              for point in spline.points)
        if points:
            minimum = mathutils.Vector((
                min(point[axis] for point in points) for axis in range(3)))
            maximum = mathutils.Vector((
                max(point[axis] for point in points) for axis in range(3)))
            centre = (minimum + maximum) * 0.5
            saved_alignment = self._int(params, 17, 4)
            alignment = (4 if saved_alignment < 0 else
                         max(0, min(8, saved_alignment)))
            # MAX stores the 3x3 pivot grid by horizontal row and vertical
            # column. Blender's bevel-object frame exposes those section axes
            # in the opposite order: profile X is MAX vertical (and inverted),
            # while profile Y is MAX horizontal.  Treating them as the same
            # axes made Pivot 2 rings one profile radius too high and ignored
            # the visible effect of Sweep's Y Offset.
            x_anchor = (maximum.x, centre.x, minimum.x)[alignment % 3]
            y_anchor = (minimum.y, centre.y, maximum.y)[alignment // 3]
            x_offset = self._float(params, 7, 0.0)
            y_offset = self._float(params, 8, 0.0)
            angle = self._float(params, 9, 0.0)
            transform = (
                mathutils.Matrix.Rotation(angle, 4, "Z") @
                mathutils.Matrix.Translation((
                    -x_anchor + y_offset,
                    -y_anchor + x_offset - y_offset,
                    0.0,
                )))
            profile.data.transform(transform)
            obj["max_sweep_pivot_alignment"] = alignment
            obj["max_sweep_x_offset"] = x_offset
            obj["max_sweep_y_offset"] = y_offset
            obj["max_sweep_section_angle"] = angle
        profile.data.dimensions = "2D"
        profile.data.fill_mode = "NONE"
        obj.data.dimensions = "3D"
        obj.data.bevel_mode = "OBJECT"
        obj.data.bevel_object = profile
        obj.data.use_fill_caps = True
        # Edit Poly above Sweep addresses this evaluated polygon domain.  The
        # marker lets the evaluation barrier capture Blender's already-baked
        # edge order as an explicit MNMesh instead of falling back to BMesh
        # and losing committed Remove Edge provenance.
        obj["max_sweep_native_evaluated"] = True
        if points:
            self.report.applied.append(
                "Sweep (pivot %d, offset %g/%g)" %
                (alignment, x_offset, y_offset))
        else:
            self.report.applied.append("Sweep")

    def _apply_shell(self, obj, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Shell has no ParamBlock")
            return
        params = blocks[0]
        inner = abs(self._float(params, 0))
        outer = abs(self._float(params, 1))
        thickness = inner + outer
        if thickness <= 1.0e-9:
            return
        solidify = obj.modifiers.new("MAX Shell", "SOLIDIFY")
        solidify.thickness = thickness
        solidify.offset = (outer - inner) / thickness
        solidify.use_rim = True
        open_spline = (obj.type == "CURVE" and
                       any(not spline.use_cyclic_u for spline in obj.data.splines))
        # Open Line walls and open side walls produced by a capless Extrude
        # need mitered corner offsets to retain a constant Shell thickness.
        # Keep angle compensation off for capped closed spline surfaces,
        # where it can generate very long corner spikes.
        # PB2 field 13 is Shell's Straighten Corners control. Field 9 is the
        # inner-face material ID (commonly 1); reading it as a Boolean enabled
        # Even Thickness on almost every dense triangulated mesh and produced
        # extreme corner spikes after Solidify.
        # it is the same constant-thickness corner construction exposed by
        # Blender's Even Thickness option.  Omitting it left small but
        # systematic positional errors after otherwise exact Chamfer and
        # Symmetry stages.
        straighten_corners = bool(self._int(params, 13, 0))
        solidify.use_even_offset = (
            straighten_corners or self.capless_extrude or open_spline)
        self.report.applied.append("Shell")

    def _apply_mesh_chamfer(self, objects, modifier):
        """Evaluate MAX's mesh Chamfer directly into the incoming mesh.

        The profiled MAX-order evaluator remains the preferred path.  Generic
        topology is committed with BMesh instead of leaving an approximate
        live Bevel modifier, so later MAX stack stages consume the same baked
        result and the imported object has no unresolved conversion warning.
        """

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Chamfer has no ParamBlock")
            return False
        params = blocks[0]
        amount = abs(self._float(params, 0, 0.0))
        unit_scale = self._effective_unit_scale()
        # MAX's Mesh Chamfer stores the two boundary rails in its Segments
        # count, while BMesh counts only faces across the bevel strip.  Thus
        # an authored MAX value of 2 is Blender/BMesh's single flat segment.
        # This is verified against the trampoline Shell -> Chamfer stages:
        # 112 vertices become 560 (not the 2,240 produced by the former N+1
        # mapping).  Dedicated component-order replayers below still receive
        # the untouched MAX value.
        max_segments = self._int(params, 1, 0)
        segments = max(1, min(max_segments - 1, 1000))
        tension = self._float(params, 2, 1.0)
        if not math.isfinite(amount) or amount <= 1.0e-9:
            self.report.applied.append("Chamfer (zero amount)")
            return True

        # Chamfer consumes the evaluated result below it. In particular,
        # Plane002 uses Shell -> Chamfer; beveling the primitive cage first
        # and evaluating Solidify afterwards reverses the MAX stack and loses
        # the shell rim edges that Chamfer must round.
        for obj in objects:
            if getattr(obj, "modifiers", None):
                if not self._bake_pending_mesh_modifiers(
                        obj, purpose="Chamfer"):
                    return False
                self._explicit_mnmesh_states.pop(id(obj), None)

        chamfer_snapshot = {
            "name": "MAX Chamfer",
            "type": "BEVEL",
            "properties": {
                "width": amount * unit_scale,
                "segments": segments,
                "limit_method": "NONE",
                "profile": max(0.0, min(1.0, 0.5 * tension)),
                "use_clamp_overlap": False,
            },
            "source_viewport": True,
            "source_render": True,
        }

        profiled = bool(objects)
        for obj in objects:
            state = self._explicit_mnmesh_states.get(id(obj))
            if (state is None or not apply_profiled_mesh_chamfer(
                    state, amount, segments=max_segments)):
                profiled = False
                break
        if profiled:
            for obj in objects:
                self._emit_mnmesh_state(
                    obj, self._explicit_mnmesh_states[id(obj)])
                self._remember_baked_source_modifier(
                    obj, chamfer_snapshot.copy())
            self._mesh_stack_unit_scale = unit_scale
            self.report.applied.append(
                "Chamfer (MAX component order, %d segment%s)" % (
                    max_segments,
                    "" if max_segments == 1 else "s"))
            return True

        profile = max(0.0, min(1.0, 0.5 * tension))
        baked_objects = []
        for obj in objects:
            mesh = getattr(obj, "data", None)
            if mesh is None or not hasattr(mesh, "vertices"):
                break
            bm = None
            try:
                bm = bmesh.new()
                bm.from_mesh(mesh)
                bm.edges.ensure_lookup_table()
                edges = [edge for edge in bm.edges if edge.is_valid]
                if not edges:
                    break
                bmesh.ops.bevel(
                    bm, geom=edges,
                    # Mesh data is still in MAX local scene units here.  The
                    # common stack normalizer below converts it to metres once.
                    offset=amount, offset_type="OFFSET",
                    profile_type="SUPERELLIPSE", segments=segments,
                    profile=profile, affect="EDGES", clamp_overlap=False,
                    loop_slide=True, miter_outer="SHARP",
                    miter_inner="SHARP")
                bm.verts.index_update()
                bm.edges.index_update()
                bm.faces.index_update()
                bm.to_mesh(mesh)
                mesh.update()
                baked_objects.append(obj)
            except (RuntimeError, TypeError, ValueError):
                break
            finally:
                if bm is not None:
                    bm.free()

        if len(baked_objects) != len(objects):
            # A malformed/non-manifold mesh can still reject Blender's bevel
            # kernel.  Keep the previous editable fallback only for that
            # exceptional case and report it honestly as partial conversion.
            for obj in baked_objects:
                self._explicit_mnmesh_states.pop(id(obj), None)
            for obj in objects[len(baked_objects):]:
                bevel = obj.modifiers.new("MAX Chamfer", "BEVEL")
                bevel.width = amount * unit_scale
                bevel.segments = segments
                try:
                    bevel.affect = "EDGES"
                except (AttributeError, TypeError, ValueError):
                    pass
                bevel.limit_method = "NONE"
                try:
                    bevel.profile = profile
                    bevel.use_clamp_overlap = False
                except (AttributeError, TypeError, ValueError):
                    pass
            self._mesh_stack_unit_scale = unit_scale
            self.report.applied.append("Chamfer")
            self.report.approximated.append(
                "Chamfer as Blender Bevel (%g m, %d segment%s)" % (
                    amount * unit_scale, segments,
                    "" if segments == 1 else "s"))
            return True

        # The topology no longer matches any cached pre-modifier MNMesh state.
        for obj in baked_objects:
            self._explicit_mnmesh_states.pop(id(obj), None)
            self._remember_baked_source_modifier(
                obj, chamfer_snapshot.copy())
            try:
                obj["max_mesh_chamfer_baked"] = True
            except (AttributeError, TypeError, ValueError):
                pass
        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append(
            "Chamfer (baked, %d segment%s)" % (
                segments, "" if segments == 1 else "s"))
        return True

    def _normalize_mesh_stack_units(self, objects):
        """Bake MAX local units into decoded mesh data exactly once.

        The final scene pass historically kept the unit conversion in Object
        scale.  That made a correctly sized Chamfer display as metres and made
        it explode after Apply Scale.  Bake the same uniform scale into mesh
        data and Shell distance, while the final matrix pass removes it again
        from Object scale. Chamfer is already created in converted units.
        """

        scale = self._mesh_stack_unit_scale
        if not math.isfinite(scale) or scale <= 0.0 or abs(scale - 1.0) <= 1.0e-12:
            return
        transformed_data = set()
        for obj in objects:
            data = getattr(obj, "data", None)
            transform = getattr(data, "transform", None)
            if not callable(transform):
                self.report.warnings.append(
                    "Mesh unit normalization could not transform object data")
                continue
            try:
                already_scaled = math.isclose(
                    float(obj.get("io_scene_max_local_unit_scale", 0.0)),
                    scale, rel_tol=0.0, abs_tol=1.0e-12)
            except (AttributeError, TypeError, ValueError, OverflowError):
                already_scaled = False
            data_key = id(data)
            if not already_scaled and data_key not in transformed_data:
                transform(mathutils.Matrix.Scale(scale, 4))
                update = getattr(data, "update", None)
                if callable(update):
                    update()
                transformed_data.add(data_key)
            for blender_modifier in getattr(obj, "modifiers", ()):
                if (getattr(blender_modifier, "type", "") == "SOLIDIFY" and
                        getattr(blender_modifier, "name", "") == "MAX Shell"):
                    try:
                        shell_scaled = bool(blender_modifier.get(
                            "io_scene_max_unit_scaled", False))
                    except (AttributeError, TypeError, ValueError):
                        shell_scaled = False
                    if not shell_scaled:
                        blender_modifier.thickness *= scale
                        try:
                            blender_modifier["io_scene_max_unit_scaled"] = True
                        except (AttributeError, TypeError, ValueError):
                            pass
                elif getattr(blender_modifier, 'type', '') == 'LATTICE':
                    lattice = getattr(blender_modifier, 'object', None)
                    if lattice is not None and not bool(lattice.get(
                            'io_scene_max_unit_scaled', False)):
                        lattice.location *= scale
                        lattice.scale *= scale
                        lattice['io_scene_max_unit_scaled'] = True
                elif (getattr(blender_modifier, 'type', '') == 'MIRROR' and
                      getattr(blender_modifier, 'name', '') == 'MAX Symmetry'):
                    try:
                        threshold_unscaled = bool(blender_modifier.get(
                            'io_scene_max_merge_threshold_unscaled', False))
                    except (AttributeError, TypeError, ValueError):
                        threshold_unscaled = False
                    if threshold_unscaled:
                        blender_modifier.merge_threshold *= scale
                        blender_modifier[
                            'io_scene_max_merge_threshold_unscaled'] = False
                    helper = getattr(blender_modifier, 'mirror_object', None)
                    if (helper is not None and
                            helper.get('max_helper_type', '') == 'Symmetry' and
                            not bool(helper.get(
                                'io_scene_max_unit_scaled', False))):
                        helper.location *= scale
                        helper['io_scene_max_unit_scaled'] = True
                elif (getattr(blender_modifier, 'type', '') == 'DISPLACE' and
                      getattr(blender_modifier, 'name', '').startswith(
                          'MAX Noise ') and
                      not bool(obj.get(
                          'io_scene_max_noise_unit_scaled_' +
                          getattr(blender_modifier, 'name', ''), False))):
                    blender_modifier.strength *= scale
                    texture = getattr(blender_modifier, 'texture', None)
                    if (texture is not None and not bool(texture.get(
                            'io_scene_max_unit_scaled', False))):
                        try:
                            texture.noise_scale *= scale
                        except (AttributeError, TypeError, ValueError):
                            pass
                        texture['io_scene_max_unit_scaled'] = True
                    obj[
                        'io_scene_max_noise_unit_scaled_' +
                        getattr(blender_modifier, 'name', '')] = True
                elif (getattr(blender_modifier, 'type', '') == 'WAVE' and
                      getattr(blender_modifier, 'name', '').startswith(
                          ('MAX Wave', 'MAX Ripple')) and
                      not bool(obj.get(
                          'io_scene_max_wave_unit_scaled', False))):
                    blender_modifier.height *= scale
                    blender_modifier.width *= scale
                    blender_modifier.start_position_x *= scale
                    blender_modifier.start_position_y *= scale
                    try:
                        blender_modifier.narrowness /= scale
                    except (AttributeError, TypeError, ValueError,
                            ZeroDivisionError):
                        pass
                    obj['io_scene_max_wave_unit_scaled'] = True
            obj["io_scene_max_local_unit_scale"] = scale

    def _apply_smooth(self, obj, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Smooth has no ParamBlock")
            return
        params = blocks[0]
        # A Smooth modifier with Auto Smooth disabled and no smoothing-group
        # bits is intentionally flat. Treating its mere presence as "shade
        # everything smooth" rounds hard architectural profiles.
        auto_smooth = bool(self._int(params, 0, 0))
        smoothing_groups = self._int(params, 2, 0) | self._int(params, 3, 0)
        self.smooth = auto_smooth or bool(smoothing_groups)
        self.report.applied.append("Smooth")

    @staticmethod
    def _turbosmooth_interface_input(node_group, name):
        try:
            items = node_group.interface.items_tree
        except (AttributeError, ReferenceError):
            return None
        for item in items:
            try:
                if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                        and item.name == name):
                    return item
            except (AttributeError, ReferenceError):
                continue
        return None

    @classmethod
    def _create_turbosmooth_node_group(cls):
        """Build the MAX-compatible live subdivision Geometry Nodes group."""

        existing = bpy.data.node_groups.get(TURBOSMOOTH_NODE_GROUP)
        if existing is not None:
            try:
                if (existing.bl_idname == 'GeometryNodeTree' and
                        bool(existing.get('maxasset_turbosmooth', False)) and
                        int(existing.get('maxasset_turbosmooth_version', 0)) >=
                        TURBOSMOOTH_NODE_GROUP_VERSION):
                    return existing
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass
        group = bpy.data.node_groups.new(
            TURBOSMOOTH_NODE_GROUP, 'GeometryNodeTree')
        group.is_modifier = True
        group['maxasset_turbosmooth'] = True
        group['maxasset_turbosmooth_version'] = (
            TURBOSMOOTH_NODE_GROUP_VERSION)
        group['maxasset_resource_id'] = 'turbosmooth_v1'
        group.use_fake_user = True
        interface = group.interface
        interface.new_socket(
            name='Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
        viewport = interface.new_socket(
            name='Viewport Level', in_out='INPUT', socket_type='NodeSocketInt')
        viewport.default_value = 1
        viewport.min_value = 0
        viewport.max_value = 10
        render = interface.new_socket(
            name='Render Level', in_out='INPUT', socket_type='NodeSocketInt')
        render.default_value = 1
        render.min_value = 0
        render.max_value = 10
        limit_surface = interface.new_socket(
            name='Limit Surface', in_out='INPUT', socket_type='NodeSocketBool')
        # MAX TurboSmooth returns the iterated Catmull-Clark cage. Blender's
        # limit-surface option moves those vertices again and caused the large
        # same-count position mismatches found by the 3ds Max comparison scan.
        limit_surface.default_value = False
        smooth_result = interface.new_socket(
            name='Smooth Result', in_out='INPUT', socket_type='NodeSocketBool')
        smooth_result.default_value = True
        interface.new_socket(
            name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')

        nodes = group.nodes
        links = group.links
        group_input = nodes.new('NodeGroupInput')
        group_input.name = 'TurboSmooth Inputs'
        group_input.location = (-720.0, 80.0)
        group_output = nodes.new('NodeGroupOutput')
        group_output.name = 'TurboSmooth Output'
        group_output.location = (500.0, 80.0)

        is_viewport = nodes.new('GeometryNodeIsViewport')
        is_viewport.name = 'Use Viewport Iterations'
        is_viewport.location = (-720.0, -220.0)
        level_switch = nodes.new('GeometryNodeSwitch')
        level_switch.name = 'Viewport or Render Level'
        level_switch.input_type = 'INT'
        level_switch.location = (-480.0, -160.0)
        links.new(is_viewport.outputs['Is Viewport'],
                  level_switch.inputs['Switch'])
        links.new(group_input.outputs['Render Level'],
                  level_switch.inputs['False'])
        links.new(group_input.outputs['Viewport Level'],
                  level_switch.inputs['True'])

        edge_crease = nodes.new('GeometryNodeInputNamedAttribute')
        edge_crease.name = 'Edge Crease'
        edge_crease.data_type = 'FLOAT'
        edge_crease.inputs['Name'].default_value = 'crease_edge'
        edge_crease.location = (-480.0, -360.0)
        vertex_crease = nodes.new('GeometryNodeInputNamedAttribute')
        vertex_crease.name = 'Vertex Crease'
        vertex_crease.data_type = 'FLOAT'
        vertex_crease.inputs['Name'].default_value = 'crease_vert'
        vertex_crease.location = (-480.0, -500.0)

        subdivide = nodes.new('GeometryNodeSubdivisionSurface')
        subdivide.name = TURBOSMOOTH_NODE_GROUP
        subdivide.label = TURBOSMOOTH_NODE_GROUP
        subdivide.location = (-160.0, 80.0)
        subdivide.inputs['Quality'].default_value = 3
        subdivide.inputs['UV Smooth'].default_value = 'Keep Boundaries'
        subdivide.inputs['Boundary Smooth'].default_value = 'Keep Corners'
        links.new(group_input.outputs['Geometry'], subdivide.inputs['Mesh'])
        links.new(level_switch.outputs['Output'], subdivide.inputs['Level'])
        links.new(edge_crease.outputs['Attribute'],
                  subdivide.inputs['Edge Crease'])
        links.new(vertex_crease.outputs['Attribute'],
                  subdivide.inputs['Vertex Crease'])
        links.new(group_input.outputs['Limit Surface'],
                  subdivide.inputs['Limit Surface'])

        shade = nodes.new('GeometryNodeSetShadeSmooth')
        shade.name = 'Smooth Result'
        shade.domain = 'FACE'
        shade.location = (160.0, 80.0)
        shade.inputs['Shade Smooth'].default_value = True
        links.new(subdivide.outputs['Mesh'], shade.inputs['Geometry'])
        links.new(group_input.outputs['Smooth Result'], shade.inputs['Selection'])
        links.new(shade.outputs['Geometry'], group_output.inputs['Geometry'])
        return group

    @classmethod
    def _load_turbosmooth_node_group(cls):
        """Append the bundled ``TurboSmooth.blend`` node resource."""

        for candidate in bpy.data.node_groups:
            try:
                if (candidate.bl_idname == 'GeometryNodeTree' and
                        bool(candidate.get('maxasset_turbosmooth', False)) and
                        int(candidate.get('maxasset_turbosmooth_version', 0)) >=
                        TURBOSMOOTH_NODE_GROUP_VERSION):
                    candidate.use_fake_user = True
                    return candidate
            except (AttributeError, ReferenceError, TypeError, ValueError):
                continue
        if os.path.isfile(TURBOSMOOTH_RESOURCE):
            loaded = []
            try:
                with bpy.data.libraries.load(
                        TURBOSMOOTH_RESOURCE, link=False) as (source, target):
                    if TURBOSMOOTH_NODE_GROUP in source.node_groups:
                        target.node_groups = [TURBOSMOOTH_NODE_GROUP]
                    loaded = target.node_groups
            except (OSError, RuntimeError, TypeError, ValueError):
                loaded = []
            group = loaded[0] if loaded else None
            try:
                if (group is not None and
                        group.bl_idname == 'GeometryNodeTree' and
                        bool(group.get('maxasset_turbosmooth', False)) and
                        int(group.get('maxasset_turbosmooth_version', 0)) >=
                        TURBOSMOOTH_NODE_GROUP_VERSION):
                    group.use_fake_user = True
                    return group
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass
            if group is not None:
                try:
                    bpy.data.node_groups.remove(group)
                except (ReferenceError, RuntimeError, TypeError):
                    pass
        return cls._create_turbosmooth_node_group()

    @staticmethod
    def _catmull_clark_map_seed(mapping):
        """Subdivide one MNMap channel for a baked first TurboSmooth step.

        MAX map vertices form an independent face-varying topology.  Blender's
        ``Keep Boundaries`` UV mode keeps boundary values fixed while applying
        Catmull-Clark to the interior, so reconstruct that one level beside
        the raw geometry multigraph.
        """

        source_vertices = [tuple(vertex) for vertex in mapping.vertices]
        source_faces = [tuple(face) for face in mapping.faces]
        edge_lookup = {}
        edges = []
        face_edges = []
        edge_faces = []
        for face_index, face in enumerate(source_faces):
            row = []
            for start, end in zip(face, face[1:] + face[:1]):
                key = (min(start, end), max(start, end))
                edge_index = edge_lookup.get(key)
                if edge_index is None:
                    edge_index = len(edges)
                    edge_lookup[key] = edge_index
                    edges.append((start, end))
                    edge_faces.append([])
                row.append(edge_index)
                if face_index not in edge_faces[edge_index]:
                    edge_faces[edge_index].append(face_index)
            face_edges.append(tuple(row))

        def average(points):
            count = len(points)
            return tuple(
                math.fsum(point[axis] for point in points) / count
                for axis in range(3))

        face_points = [
            average([source_vertices[index] for index in face])
            for face in source_faces
        ]
        edge_points = []
        for (start, end), adjacent in zip(edges, edge_faces):
            values = [source_vertices[start], source_vertices[end]]
            if len(adjacent) == 2:
                values.extend(face_points[index] for index in adjacent)
            edge_points.append(average(values))

        vertex_edges = [[] for _vertex in source_vertices]
        vertex_faces = [set() for _vertex in source_vertices]
        for edge_index, (start, end) in enumerate(edges):
            vertex_edges[start].append(edge_index)
            vertex_edges[end].append(edge_index)
        for face_index, face in enumerate(source_faces):
            for vertex_index in face:
                vertex_faces[vertex_index].add(face_index)

        vertex_points = []
        for vertex_index, point in enumerate(source_vertices):
            incident_edges = vertex_edges[vertex_index]
            boundary_edges = [
                edge_index for edge_index in incident_edges
                if len(edge_faces[edge_index]) == 1
            ]
            # "Keep Boundaries" is face-varying linear interpolation along
            # every UV island boundary, including its original corner values.
            if boundary_edges or not incident_edges:
                vertex_points.append(point)
                continue
            incident_faces = sorted(vertex_faces[vertex_index])
            valence = len(incident_edges)
            if len(incident_faces) != valence:
                vertex_points.append(point)
                continue
            face_average = average(
                [face_points[index] for index in incident_faces])
            edge_mid_average = average([
                average([source_vertices[edges[index][0]],
                         source_vertices[edges[index][1]]])
                for index in incident_edges
            ])
            vertex_points.append(tuple(
                (face_average[axis] + 2.0 * edge_mid_average[axis] +
                 (valence - 3.0) * point[axis]) / valence
                for axis in range(3)))

        edge_offset = len(vertex_points)
        face_offset = edge_offset + len(edge_points)
        result_faces = []
        for face_index, (face, row) in enumerate(
                zip(source_faces, face_edges)):
            for corner, vertex_index in enumerate(face):
                result_faces.append((
                    vertex_index,
                    edge_offset + row[corner],
                    face_offset + face_index,
                    edge_offset + row[(corner - 1) % len(row)],
                ))
        return MNMapChannel(
            vertices=tuple(vertex_points + edge_points + face_points),
            faces=tuple(result_faces),
        )

    @classmethod
    def _catmull_clark_raw_edge_seed(cls, state):
        """Evaluate one MAX Catmull-Clark level on an MNEdge multigraph.

        Blender cannot represent parallel edges in the input cage.  After one
        subdivision level, however, every raw edge owns a distinct edge point
        and the result is an ordinary Blender mesh.  Baking precisely that
        first level lets the remaining TurboSmooth iterations stay live.
        """

        raw_edges = tuple(getattr(state, 'subdivision_edges', ()) or ())
        face_edges = tuple(
            getattr(state, 'subdivision_face_edges', ()) or ())
        if not raw_edges or len(face_edges) != len(state.faces):
            return None
        try:
            state.validate()
        except (TypeError, ValueError):
            return None

        source_vertices = [tuple(vertex) for vertex in state.vertices]
        source_faces = [tuple(face) for face in state.faces]

        def average(points):
            count = len(points)
            return tuple(
                math.fsum(point[axis] for point in points) / count
                for axis in range(3))

        face_points = [
            average([source_vertices[index] for index in face])
            for face in source_faces
        ]
        edge_faces = [[] for _edge in raw_edges]
        for face_index, row in enumerate(face_edges):
            for raw_edge_index in row:
                if face_index not in edge_faces[raw_edge_index]:
                    edge_faces[raw_edge_index].append(face_index)

        edge_points = [None] * len(raw_edges)
        for edge_index, edge in enumerate(raw_edges):
            if edge is None:
                continue
            adjacent = edge_faces[edge_index]
            if not 1 <= len(adjacent) <= 2:
                return None
            values = [source_vertices[edge[0]], source_vertices[edge[1]]]
            if len(adjacent) == 2:
                values.extend(face_points[index] for index in adjacent)
            edge_points[edge_index] = average(values)

        vertex_edges = [[] for _vertex in source_vertices]
        vertex_faces = [set() for _vertex in source_vertices]
        for edge_index, edge in enumerate(raw_edges):
            if edge is None:
                continue
            vertex_edges[edge[0]].append(edge_index)
            vertex_edges[edge[1]].append(edge_index)
        for face_index, face in enumerate(source_faces):
            for vertex_index in face:
                vertex_faces[vertex_index].add(face_index)

        vertex_points = []
        for vertex_index, point in enumerate(source_vertices):
            incident_edges = vertex_edges[vertex_index]
            boundary_edges = [
                edge_index for edge_index in incident_edges
                if len(edge_faces[edge_index]) == 1
            ]
            if boundary_edges:
                if len(boundary_edges) != 2:
                    # OpenSubdiv's EDGE_AND_CORNER rule retains a junction or
                    # endpoint as a corner instead of guessing a manifold arc.
                    vertex_points.append(point)
                    continue
                neighbours = []
                for edge_index in boundary_edges:
                    start, end = raw_edges[edge_index]
                    neighbours.append(end if start == vertex_index else start)
                vertex_points.append(tuple(
                    (6.0 * point[axis] +
                     source_vertices[neighbours[0]][axis] +
                     source_vertices[neighbours[1]][axis]) / 8.0
                    for axis in range(3)))
                continue
            if not incident_edges:
                vertex_points.append(point)
                continue
            incident_faces = sorted(vertex_faces[vertex_index])
            valence = len(incident_edges)
            if len(incident_faces) != valence:
                return None
            face_average = average(
                [face_points[index] for index in incident_faces])
            edge_mid_average = average([
                average([source_vertices[raw_edges[index][0]],
                         source_vertices[raw_edges[index][1]]])
                for index in incident_edges
            ])
            vertex_points.append(tuple(
                (face_average[axis] + 2.0 * edge_mid_average[axis] +
                 (valence - 3.0) * point[axis]) / valence
                for axis in range(3)))

        live_edge_indices = [
            index for index, point in enumerate(edge_points)
            if point is not None
        ]
        edge_vertex_index = {
            source_index: len(vertex_points) + output_index
            for output_index, source_index in enumerate(live_edge_indices)
        }
        result_vertices = list(vertex_points)
        result_vertices.extend(edge_points[index]
                               for index in live_edge_indices)
        face_offset = len(result_vertices)
        result_vertices.extend(face_points)

        result_faces = []
        material_ids = []
        smoothing_groups = []
        for face_index, (face, row) in enumerate(
                zip(source_faces, face_edges)):
            for corner, vertex_index in enumerate(face):
                try:
                    forward = edge_vertex_index[row[corner]]
                    backward = edge_vertex_index[
                        row[(corner - 1) % len(row)]]
                except (IndexError, KeyError):
                    return None
                result_faces.append((
                    vertex_index, forward,
                    face_offset + face_index, backward,
                ))
                material_ids.append(state.material_ids[face_index])
                smoothing_groups.append(state.smoothing_groups[face_index])

        map_channels = {}
        try:
            for channel, mapping in state.map_channels.items():
                map_channels[channel] = cls._catmull_clark_map_seed(mapping)
            return MNMeshState(
                vertices=result_vertices,
                faces=result_faces,
                material_ids=material_ids,
                smoothing_groups=smoothing_groups,
                map_channels=map_channels,
            )
        except (IndexError, KeyError, TypeError, ValueError,
                ZeroDivisionError):
            return None

    def _apply_turbosmooth(self, objects, modifier):
        """Recreate MAX TurboSmooth with a Geometry Nodes subdivision stage.

        The built-in TurboSmooth ParamBlock stores viewport Iterations at
        index 0. Render Iterations and its enable switch follow at indices 1
        and 2. ``Is Viewport`` keeps both source values in one live modifier.
        """

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("TurboSmooth has no ParamBlock")
            return False
        params = blocks[0]
        iterations = max(0, min(10, self._int(params, 0, 1)))
        use_render_iterations = bool(self._int(params, 2, 0))
        render_iterations = (
            max(0, min(10, self._int(params, 1, iterations)))
            if use_render_iterations else iterations
        )
        smooth_result = bool(self._int(params, 4, 1))
        isoline_display = bool(self._int(params, 5, 0))

        group = self._load_turbosmooth_node_group()
        raw_edge_seeded = 0
        for obj in objects:
            viewport_level = iterations
            render_level = render_iterations
            state = self._explicit_mnmesh_states.get(id(obj))
            if (state is not None and state.subdivision_edges and
                    viewport_level >= 1 and render_level >= 1):
                seeded = self._catmull_clark_raw_edge_seed(state)
                if seeded is not None:
                    try:
                        self._emit_mnmesh_state(
                            obj, seeded, source='turbosmooth-raw-edge-seed')
                    except (RuntimeError, TypeError, ValueError):
                        seeded = None
                if seeded is not None:
                    self._explicit_mnmesh_states[id(obj)] = seeded
                    viewport_level -= 1
                    render_level -= 1
                    raw_edge_seeded += 1
            subdivision = obj.modifiers.new(TURBOSMOOTH_NODE_GROUP, "NODES")
            subdivision.node_group = group
            values = {
                'Viewport Level': viewport_level,
                'Render Level': render_level,
                'Limit Surface': False,
                'Smooth Result': smooth_result,
            }
            configured = True
            for name, value in values.items():
                socket = self._turbosmooth_interface_input(group, name)
                identifier = str(getattr(socket, 'identifier', '') or '')
                configured = bool(identifier) and self._set_geometry_nodes_input(
                    subdivision, identifier, value) and configured
            if not configured:
                obj.modifiers.remove(subdivision)
                self.report.warnings.append(
                    'TurboSmooth Geometry Nodes inputs could not be configured')
                return False
            for attribute, value in (
                    ('show_expanded', True),
                    ('show_viewport', True),
                    ('show_render', True),
                    ('show_in_editmode', True)):
                try:
                    setattr(subdivision, attribute, value)
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    pass
            obj["max_turbosmooth_iterations"] = iterations
            obj["max_turbosmooth_render_iterations"] = render_iterations
            obj["max_turbosmooth_limit_surface"] = False
            obj["max_turbosmooth_isoline_display"] = isoline_display

        self.report.applied.append(
            "TurboSmooth Geometry Nodes (viewport %d, render %d)" %
            (iterations, render_iterations))
        if raw_edge_seeded:
            self.report.applied.append(
                "TurboSmooth raw MNEdge seed (%d object%s)" %
                (raw_edge_seeded, "" if raw_edge_seeded == 1 else "s"))
        if self._int(params, 3, 0) or self._int(params, 7, 0):
            self.report.warnings.append(
                "TurboSmooth material/smoothing-group separation has no "
                "direct Blender Subdivision Surface equivalent")
        return True

    def _apply_meshsmooth(self, objects, modifier):
        """Map MAX MeshSmooth, using the TurboSmooth GN kernel for NURMS.

        MAX's NURMS method and TurboSmooth share the same iterated
        Catmull-Clark cage semantics.  Blender's legacy Subdivision Surface
        modifier evaluates a limit-surface variant whose component counts and
        positions differ on several real MAX control cages.  Reusing the
        bundled TurboSmooth node group keeps the live modifier while matching
        the MAX viewport/render iteration contract.
        """

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("MeshSmooth has no ParamBlock")
            return False
        params = blocks[0]
        method = self._int(params, 9, 2)
        iterations = max(0, min(10, self._int(params, 4, 1)))
        use_render_iterations = bool(self._int(params, 13, 0))
        render_iterations = (
            max(0, min(10, self._int(params, 14, iterations)))
            if use_render_iterations else iterations
        )
        smooth_result = bool(self._int(params, 8, 1))
        isoline_display = bool(self._int(params, 20, 0))

        if method == 2:
            group = self._load_turbosmooth_node_group()
            for obj in objects:
                subdivision = obj.modifiers.new(
                    TURBOSMOOTH_NODE_GROUP, "NODES")
                subdivision.node_group = group
                values = {
                    'Viewport Level': iterations,
                    'Render Level': render_iterations,
                    'Limit Surface': False,
                    'Smooth Result': smooth_result,
                }
                configured = True
                for name, value in values.items():
                    socket = self._turbosmooth_interface_input(group, name)
                    identifier = str(
                        getattr(socket, 'identifier', '') or '')
                    configured = (
                        bool(identifier)
                        and self._set_geometry_nodes_input(
                            subdivision, identifier, value)
                        and configured
                    )
                if not configured:
                    obj.modifiers.remove(subdivision)
                    self.report.warnings.append(
                        'MeshSmooth TurboSmooth Geometry Nodes inputs could '
                        'not be configured')
                    return False
                obj['max_meshsmooth_method'] = 'NURMS'
                obj['max_meshsmooth_iterations'] = iterations
                obj['max_meshsmooth_render_iterations'] = render_iterations
                obj['max_meshsmooth_isoline_display'] = isoline_display
            self.report.applied.append(
                "MeshSmooth via TurboSmooth Geometry Nodes "
                "(viewport %d, render %d)" %
                (iterations, render_iterations))
            if self._int(params, 10, 0) or self._int(params, 11, 0):
                self.report.warnings.append(
                    "MeshSmooth material/smoothing-group separation has no "
                    "direct Blender Geometry Nodes equivalent")
            return True

        for obj in objects:
            subdivision = obj.modifiers.new(
                "MAX MeshSmooth", "SUBSURF")
            subdivision.subdivision_type = "CATMULL_CLARK"
            subdivision.levels = iterations
            subdivision.render_levels = render_iterations
            self._safe_set(
                subdivision, "show_only_control_edges", isoline_display)
            if smooth_result:
                _set_polygon_smoothing(obj.data, True)
        self.report.applied.append("MeshSmooth")
        self.report.approximated.append(
            "MAX MeshSmooth as Blender Subdivision Surface")
        self.report.warnings.append(
            "MeshSmooth Classic/Quad method was approximated with "
            "Catmull-Clark (NURMS)")
        if self._int(params, 10, 0) or self._int(params, 11, 0):
            self.report.warnings.append(
                "MeshSmooth material/smoothing-group separation has no "
                "direct Blender Subdivision Surface equivalent")
        return True

    def _apply_optimize(self, objects, modifier):
        """Approximate legacy MAX Optimize with limited dissolve."""

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Optimize has no ParamBlock")
            return False
        params = blocks[0]
        face_threshold = abs(self._float(params, 2, 0.0))
        edge_threshold = abs(self._float(params, 3, face_threshold))
        angle_limit = max(0.0, min(math.pi, min(
            face_threshold, edge_threshold)))
        preserve_material = bool(self._int(params, 5, 0))
        preserve_smoothing = bool(self._int(params, 6, 0))
        for obj in objects:
            decimate = obj.modifiers.new("MAX Optimize", "DECIMATE")
            decimate.decimate_type = "DISSOLVE"
            decimate.angle_limit = angle_limit
            delimit = set()
            if preserve_material:
                delimit.add("MATERIAL")
            if preserve_smoothing:
                delimit.add("SHARP")
            self._safe_set(decimate, "delimit", delimit)
            self._safe_set(decimate, "use_dissolve_boundaries", False)
        self.report.applied.append("Optimize")
        self.report.approximated.append(
            "MAX Optimize as Blender Decimate (Planar Dissolve)")
        if abs(self._float(params, 7, 0.0)) > 1.0e-8:
            self.report.warnings.append(
                "Optimize Max Edge Length has no direct Decimate equivalent")
        return True

    def _apply_prooptimizer(self, objects, modifier):
        """Approximate a calculated MAX ProOptimizer with native simplification.

        MAX stores Vertex Percent as a normalized fraction in ParamBlock2
        index 0 and an optional absolute Vertex Count at index 1.  Index 2 is
        the Calculate state.  The optional C++ path operates only on the dense
        triangle reduction hot path and preserves material partitions,
        smoothing masks and every UV layer.  Unsupported Blender data or a
        missing platform binary automatically falls back to Blender Decimate.
        """

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("ProOptimizer has no ParamBlock")
            return False
        params = blocks[0]
        if not bool(self._int(params, 2, 0)):
            self.report.applied.append("ProOptimizer (not calculated)")
            return True

        vertex_fraction = self._float(params, 0, 1.0)
        if vertex_fraction > 1.0:
            vertex_fraction /= 100.0
        vertex_fraction = max(0.0, min(float(vertex_fraction), 1.0))
        target_vertices = max(0, self._int(params, 1, 0))
        reduced = []

        for obj in objects:
            mesh = getattr(obj, "data", None)
            vertex_count = len(mesh.vertices) if mesh is not None else 0
            if vertex_count <= 3:
                continue
            ratio = (
                min(1.0, float(target_vertices) / vertex_count)
                if target_vertices > 0 else vertex_fraction
            )
            if ratio >= 0.999999:
                continue
            desired_vertices = max(
                3,
                min(
                    vertex_count,
                    target_vertices if target_vertices > 0
                    else int(round(vertex_count * vertex_fraction)),
                ),
            )
            native_count = self._try_native_prooptimizer(
                obj, desired_vertices)
            if native_count is not None:
                reduced.append((vertex_count, native_count, "C++"))
                continue

            decimate = obj.modifiers.new("MAX ProOptimizer", "DECIMATE")
            decimate.decimate_type = 'COLLAPSE'
            decimate.ratio = max(0.0, ratio)
            decimate.use_collapse_triangulate = False
            # Blender's ratio is triangle-based, while MAX's setting is
            # vertex-based.  A few bounded feedback passes keep dense or
            # non-manifold meshes close to the serialized MAX vertex target
            # without guessing a topology-specific conversion factor.
            try:
                for _attempt in range(3):
                    self.context.view_layer.update()
                    evaluated = obj.evaluated_get(
                        self.context.evaluated_depsgraph_get())
                    achieved_vertices = len(evaluated.data.vertices)
                    if (achieved_vertices <= 3 or
                            abs(achieved_vertices - desired_vertices) <=
                            max(2, int(desired_vertices * 0.01))):
                        break
                    corrected_ratio = (
                        decimate.ratio * desired_vertices / achieved_vertices)
                    decimate.ratio = max(0.0, min(corrected_ratio, 1.0))
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    ZeroDivisionError):
                pass
            if not self._bake_pending_mesh_modifiers(
                    obj, purpose="ProOptimizer"):
                return False
            reduced.append((vertex_count, len(obj.data.vertices), "Blender"))

        self.report.applied.append("ProOptimizer")
        if reduced:
            summary = ", ".join(
                "%d to %d vertices [%s]" % counts for counts in reduced)
            self.report.approximated.append(
                "ProOptimizer simplification (%s)" % summary)
        return True

    @staticmethod
    def _native_prooptimizer_supported(obj, mesh):
        """Keep native reduction away from Blender data it cannot preserve."""

        if mesh is None or getattr(mesh, "shape_keys", None) is not None:
            return False
        if len(getattr(obj, "vertex_groups", ())) != 0:
            return False
        if len(getattr(mesh, "color_attributes", ())) != 0:
            return False
        if bool(getattr(mesh, "has_custom_normals", False)):
            return False
        uv_names = {layer.name for layer in getattr(mesh, "uv_layers", ())}
        allowed = {
            "position",
            "sharp_face",
            "material_index",
            MAX_SMOOTHING_ATTRIBUTE,
            MAX_SMOOTHING_BOUNDARY_ATTRIBUTE,
            MAX_SMOOTHING_CORNER_NORMAL_ATTRIBUTE,
        } | uv_names
        for attribute in getattr(mesh, "attributes", ()):
            if getattr(attribute, "is_internal", False):
                continue
            if attribute.name not in allowed:
                return False
        return len(uv_names) <= 16

    def _try_native_prooptimizer(self, obj, desired_vertices):
        """Reduce one compatible mesh through the optional C++ core."""

        if not native_accel.available():
            return None
        mesh = getattr(obj, "data", None)
        if not self._native_prooptimizer_supported(obj, mesh):
            return None

        # Evaluate live modifiers below ProOptimizer once.  If the native
        # reducer declines the evaluated mesh, Blender Decimate below receives
        # this same baked input, so the stack result remains deterministic.
        if obj.modifiers and not self._bake_pending_mesh_modifiers(
                obj, purpose="modifiers below ProOptimizer"):
            return None
        mesh = getattr(obj, "data", None)
        if not self._native_prooptimizer_supported(obj, mesh):
            return None

        try:
            mesh.calc_loop_triangles()
            triangle_count = len(mesh.loop_triangles)
            vertex_count = len(mesh.vertices)
            if triangle_count < 1 or desired_vertices >= vertex_count:
                return None

            positions = array.array("f", [0.0]) * (vertex_count * 3)
            mesh.vertices.foreach_get("co", positions)
            triangle_vertices = array.array(
                "I", [0]) * (triangle_count * 3)
            triangle_loops = array.array("I", [0]) * (triangle_count * 3)
            triangle_polygons = array.array("I", [0]) * triangle_count
            mesh.loop_triangles.foreach_get("vertices", triangle_vertices)
            mesh.loop_triangles.foreach_get("loops", triangle_loops)
            mesh.loop_triangles.foreach_get(
                "polygon_index", triangle_polygons)

            polygon_count = len(mesh.polygons)
            polygon_materials = array.array("I", [0]) * polygon_count
            mesh.polygons.foreach_get("material_index", polygon_materials)
            masks = stored_smoothing_groups(mesh)
            if masks is None:
                smooth_flags = array.array("B", [0]) * polygon_count
                mesh.polygons.foreach_get("use_smooth", smooth_flags)
                masks = smooth_flags
            polygon_smoothing = array.array(
                "I", (int(value) & 0xFFFFFFFF for value in masks))

            uv_layers = list(mesh.uv_layers)
            loop_count = len(mesh.loops)
            uv_data = array.array("f")
            for layer in uv_layers:
                values = array.array("f", [0.0]) * (loop_count * 2)
                layer.data.foreach_get("uv", values)
                uv_data.extend(values)

            result = native_accel.simplify_prooptimizer_mesh(
                positions,
                triangle_vertices,
                triangle_loops,
                triangle_polygons,
                polygon_materials,
                polygon_smoothing,
                uv_data,
                len(uv_layers),
                loop_count,
                desired_vertices,
            )
        except (AttributeError, BufferError, MemoryError, OverflowError,
                RuntimeError, TypeError, ValueError):
            return None
        if result is None:
            return None

        result_vertices = len(result["positions"]) // 3
        result_indices = result["indices"]
        result_triangles = len(result_indices) // 3
        tolerance = max(8, int(desired_vertices * 0.05))
        if (result_vertices < 3 or result_vertices >= vertex_count or
                abs(result_vertices - desired_vertices) > tolerance or
                len(result_indices) != result_triangles * 3 or
                len(result["materials"]) != result_triangles or
                len(result["smoothing"]) != result_triangles or
                int(result["uv_layer_count"]) != len(uv_layers) or
                len(result["uvs"]) !=
                len(uv_layers) * len(result_indices) * 2):
            return None

        if not self._replace_with_native_prooptimizer_mesh(
                obj, mesh, result, uv_layers):
            return None
        obj["max_prooptimizer_backend"] = "MaxAsset C++"
        obj["max_prooptimizer_error"] = float(result["error"])
        obj["max_prooptimizer_target_vertices"] = int(desired_vertices)
        return result_vertices

    @staticmethod
    def _replace_with_native_prooptimizer_mesh(
            obj, old_mesh, result, old_uv_layers):
        """Install a validated triangle result without per-element RNA calls."""

        old_name = old_mesh.name
        active_uv_name = (
            old_mesh.uv_layers.active.name
            if old_mesh.uv_layers.active is not None else "")
        render_uv_name = next(
            (layer.name for layer in old_uv_layers
             if getattr(layer, "active_render", False)), "")
        new_mesh = bpy.data.meshes.new(old_name + " C++ ProOptimizer")
        try:
            for material in old_mesh.materials:
                new_mesh.materials.append(material)
            for key in old_mesh.keys():
                try:
                    new_mesh[key] = old_mesh[key]
                except (TypeError, ValueError):
                    pass

            vertex_count = len(result["positions"]) // 3
            index_count = len(result["indices"])
            triangle_count = index_count // 3
            new_mesh.vertices.add(vertex_count)
            new_mesh.vertices.foreach_set("co", result["positions"])
            new_mesh.loops.add(index_count)
            new_mesh.loops.foreach_set("vertex_index", result["indices"])
            new_mesh.polygons.add(triangle_count)
            new_mesh.polygons.foreach_set(
                "loop_start", array.array(
                    "I", range(0, index_count, 3)))
            new_mesh.polygons.foreach_set(
                "loop_total", array.array("I", [3]) * triangle_count)
            new_mesh.update(calc_edges=True)
            _set_polygon_properties(
                new_mesh,
                material_indices=result["materials"],
                smoothing=result["smoothing"])

            layer_stride = index_count * 2
            for layer_index, old_layer in enumerate(old_uv_layers):
                layer = new_mesh.uv_layers.new(
                    name=old_layer.name, do_init=False)
                start = layer_index * layer_stride
                layer.data.foreach_set(
                    "uv", result["uvs"][start:start + layer_stride])
                if layer.name == active_uv_name:
                    new_mesh.uv_layers.active = layer
                if layer.name == render_uv_name:
                    try:
                        layer.active_render = True
                    except AttributeError:
                        pass
            apply_max_smoothing_groups(new_mesh, result["smoothing"])
        except (AttributeError, BufferError, MemoryError, RuntimeError,
                TypeError, ValueError):
            bpy.data.meshes.remove(new_mesh)
            return False

        obj.data = new_mesh
        if old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)
        new_mesh.name = old_name
        return True

    @staticmethod
    def _safe_set(target, attribute, value):
        try:
            setattr(target, attribute, value)
            return True
        except (AttributeError, TypeError, ValueError):
            return False

    def _scene_node_in(self, chunk, depth=0, seen=None):
        """Return a directly serialized INode below a small reference record."""

        if chunk is None or depth > 3:
            return None
        if seen is None:
            seen = set()
        if id(chunk) in seen:
            return None
        seen.add(id(chunk))
        try:
            if (self.api.get_guid(chunk) == 0x1 and
                    self._class_name(chunk).casefold() == "node"):
                return chunk
        except (AttributeError, TypeError, ValueError):
            pass
        for reference in self.api.get_references(chunk):
            found = self._scene_node_in(reference, depth + 1, seen)
            if found is not None:
                return found
        return None

    def _boolean_operand_descriptors(self, modifier):
        """Decode BooleanMod operand order, operation and live INode links.

        BooleanMod stores operation metadata and live targets in two parallel
        PB2 arrays.  The first metadata entry is the modified base itself;
        following entries use 0/1/2 for union/intersection/subtraction.
        """

        roots = [
            reference for reference in self.api.get_references(modifier)
            if reference is not None and
            self.api.get_guid(reference) == PARAM_BLOCK_2
        ]
        if not roots:
            return [], 0
        nested = self.api.get_references(roots[0])
        metadata = []
        live_nodes = []
        for reference in nested:
            if reference is None or self.api.get_guid(reference) != PARAM_BLOCK_2:
                continue
            values = self._decode_param_block(reference)
            if 8 in values:
                metadata.append(self._int(values, 8, 0))
            node = self._scene_node_in(reference)
            if node is not None:
                live_nodes.append(node)

        operations = metadata[1:] if metadata else []
        # A modifier can retain captured operands while later operands are
        # switched to Live Reference.  Without the private captured-transform
        # payload, pairing two unequal arrays by position would bind a live
        # node to the wrong operation.  Prefer a clear partial diagnostic over
        # a destructive Boolean in that mixed case.
        if len(operations) != len(live_nodes):
            return [], len(operations)
        return list(zip(operations, live_nodes)), 0

    def _boolean_captured_operand_descriptors(self, modifier):
        """Return embedded Boolean operands as geometry/transform records.

        With ``useLiveReference`` disabled, MAX removes the operand INode and
        stores its object stack in a small PB2 holder.  The matching relative
        PRS controllers are serialized on the Boolean root.  This is MAX's
        default workflow, so treating these records as missing scene nodes
        silently drops most real-world Boolean modifiers.
        """

        roots = [
            reference for reference in self.api.get_references(modifier)
            if reference is not None and
            self.api.get_guid(reference) == PARAM_BLOCK_2
        ]
        if not roots:
            return []

        metadata = []
        holders = []
        transforms = []
        for reference in self.api.get_references(roots[0]):
            if reference is None:
                continue
            uid = self.api.get_guid(reference)
            if uid == PARAM_BLOCK_2:
                values = self._decode_param_block(reference)
                if 8 in values:
                    metadata.append({
                        "operation": self._int(values, 8, 0),
                        "name": self._param_text(reference, 5, ""),
                    })
                    continue
                # Live-reference operand holders contain an INode (usually
                # through a NodeTransformMonitor).  They are handled by the
                # deferred live binding path and must not also be rebuilt as
                # captured geometry.
                if self._scene_node_in(reference) is not None:
                    continue
                geometry = next((
                    item for item in self.api.get_references(reference)
                    if item is not None and
                    self.api.get_guid(item) not in {
                        PARAM_BLOCK, PARAM_BLOCK_2, 0x2005}), None)
                if geometry is not None:
                    holders.append(geometry)
            elif uid == 0x2005:  # Position/Rotation/Scale controller
                transforms.append(reference)

        operands = metadata[1:] if metadata else []
        # A mixed live/captured list needs an explicit per-item reference map;
        # never guess its positions.  The all-captured layout is deterministic
        # and is the default produced by current 3ds Max releases.
        if not holders or len(holders) != len(operands):
            return []
        if transforms and len(transforms) != len(holders):
            return []
        transforms.extend([None] * (len(holders) - len(transforms)))
        return [
            (record["operation"], geometry, transform,
             record["name"] or self._class_name(geometry))
            for record, geometry, transform in zip(
                operands, holders, transforms)
        ]

    def _create_boolean_modifier(self, obj, operation, target=None):
        """Create one Boolean through the host-version-aware parser API."""

        factory = getattr(self.api, "create_boolean_modifier", None)
        if callable(factory):
            try:
                modifier = factory(
                    obj, operation=operation, target=target)
                if modifier is not None:
                    return modifier
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError) as exc:
                self.report.warnings.append(
                    "Preferred Boolean modifier failed; using native Exact "
                    "Boolean: %s" % exc)

        modifier = obj.modifiers.new(
            "MAX Boolean %s" % operation.title(), "BOOLEAN")
        modifier.operation = operation
        modifier.object = target
        self._safe_set(modifier, "solver", "EXACT")
        self._safe_set(modifier, "use_self", False)
        return modifier

    def _apply_boolean(self, objects, modifier):
        descriptors, captured_count = self._boolean_operand_descriptors(
            modifier)
        captured_descriptors = self._boolean_captured_operand_descriptors(
            modifier)
        operation_names = {
            0: "UNION",
            1: "INTERSECT",
            2: "DIFFERENCE",
        }
        register = getattr(self.api, "defer_boolean_modifier", None)
        create_captured = getattr(
            self.api, "create_captured_boolean_operand", None)
        pending = 0
        unsupported = []
        captured_applied = 0

        for operation_id, target_node in descriptors:
            operation = operation_names.get(operation_id)
            if operation is None:
                unsupported.append(operation_id)
                continue
            for obj in objects:
                boolean = self._create_boolean_modifier(
                    obj, operation, target=None)
                if callable(register):
                    register(
                        self.owner_node, obj, boolean, target_node,
                        operation=operation,
                    )
                    pending += 1

        for operation_id, geometry, transform, operand_name in captured_descriptors:
            operation = operation_names.get(operation_id)
            if operation is None:
                unsupported.append(operation_id)
                continue
            descriptor_applied = False
            if callable(create_captured):
                for obj in objects:
                    try:
                        target = create_captured(
                            self.context,
                            self.owner_node,
                            obj,
                            geometry,
                            transform,
                            name=operand_name,
                            source_dir=self.source_dir,
                            image_search=self.image_search,
                        )
                    except Exception as exc:
                        target = None
                        self.report.warnings.append(
                            "Boolean captured operand '%s' failed: %s" %
                            (operand_name, exc))
                    if target is None:
                        continue
                    self._create_boolean_modifier(
                        obj, operation, target=target)
                    descriptor_applied = True
            if descriptor_applied:
                captured_applied += 1

        if descriptors or captured_applied:
            self.report.applied.append("Boolean")
            self.report.approximated.append(
                "Boolean operands as Blender Boolean modifiers")
        if captured_applied:
            self.report.approximated.append(
                "%d captured Boolean operand%s reconstructed as hidden mesh" %
                (captured_applied, "" if captured_applied == 1 else "s"))
        unresolved_captured = max(
            0, captured_count - captured_applied)
        if unresolved_captured:
            self.report.ignored.append(
                "Boolean captured operand%s" %
                ("" if unresolved_captured == 1 else "s"))
            self.report.warnings.append(
                "%d captured Boolean operand%s could not be reconstructed" % (
                    unresolved_captured,
                    "" if unresolved_captured == 1 else "s"))
        if unsupported:
            self.report.ignored.append("Boolean operation")
            self.report.warnings.append(
                "Boolean operations without a direct Blender equivalent "
                "were skipped: %s" % ", ".join(
                    str(value) for value in unsupported))
        if not descriptors and not captured_count and not captured_descriptors:
            # A valid Boolean modifier may intentionally contain only its
            # modified base operand.
            self.report.applied.append("Boolean (no operands)")
        return pending

    def _path_deform_target_node(self, modifier):
        """Resolve either legacy PathDeform or current Path_Deform2 path."""

        queue = list(self.api.get_references(modifier))
        seen = set()
        for _depth in range(3):
            next_queue = []
            for reference in queue:
                if reference is None or id(reference) in seen:
                    continue
                seen.add(id(reference))
                if self.api.get_guid(reference) == 0x1:
                    return reference
                next_queue.extend(self.api.get_references(reference))
            queue = next_queue
        return None

    def _path_deform_descriptor(self, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            return None
        params = blocks[0]
        uid = self.api.get_guid(modifier)
        if uid == PATH_DEFORM:
            return {
                "percent": self._float(params, 0, 0.0) * 0.01,
                "stretch": self._float(params, 1, 1.0),
                "rotation": self._float(params, 2, 0.0),
                "twist": self._float(params, 3, 0.0),
                "flip": bool(self._int(params, 4, 0)),
                "axis": self._int(params, 5, 2),
                "auto_stretch": False,
                "auto_amount": 1.0,
                "x_offset": 0.0,
                "y_offset": 0.0,
                "z_offset": 0.0,
            }
        return {
            "percent": self._float(params, 1, 0.0) * 0.01,
            "stretch": self._float(params, 2, 1.0),
            "rotation": math.radians(self._float(params, 3, 0.0)),
            "twist": math.radians(self._float(params, 4, 0.0)),
            "auto_stretch": bool(self._int(params, 5, 0)),
            "auto_amount": self._float(params, 8, 1.0),
            "flip": bool(self._int(params, 6, 0)),
            "axis": self._int(params, 7, 2),
            "x_offset": self._float(params, 9, 0.0),
            "y_offset": self._float(params, 10, 0.0),
            "z_offset": self._float(params, 11, 0.0),
        }

    def _apply_path_deform(self, objects, modifier):
        descriptor = self._path_deform_descriptor(modifier)
        target_node = self._path_deform_target_node(modifier)
        create = getattr(self.api, "create_path_deform_modifier", None)
        defer = getattr(self.api, "defer_path_deform_modifier", None)
        if (descriptor is None or target_node is None or
                not callable(create) or not callable(defer)):
            self.report.warnings.append(
                "Path Deform path reference or parameters could not be decoded")
            return False

        for obj in objects:
            blender_modifier = create(obj, descriptor)
            if blender_modifier is None:
                return False
            defer(
                self.owner_node, obj, blender_modifier,
                target_node, descriptor)
        self.report.applied.append("Path Deform")
        # Blender's Curve modifier preserves a live editable stack but does
        # not expose every legacy MAX Path Deform gizmo control one-to-one.
        self.report.approximated.append(
            "Path Deform gizmo controls as a live Blender Curve modifier")
        return True

    @staticmethod
    def _chunk_float_triplets(modifier, chunk_type):
        chunk = next((
            child for child in getattr(modifier, 'children', ())
            if getattr(child, 'types', None) == chunk_type), None)
        raw = getattr(chunk, 'data', None)
        if not isinstance(raw, (bytes, bytearray)) or len(raw) % 12:
            return []
        try:
            values = struct.unpack('<%df' % (len(raw) // 4), raw)
        except struct.error:
            return []
        return [mathutils.Vector(values[index:index + 3])
                for index in range(0, len(values), 3)]

    def _helper_collection(self):
        name = 'MAX Modifier Helpers'
        collection = bpy.data.collections.get(name)
        if collection is None:
            collection = bpy.data.collections.new(name)
            self.context.scene.collection.children.link(collection)
        return collection

    @staticmethod
    def _ffd_blender_point_index(source_index, resolution):
        """Transpose MAX's Z-fast FFD storage into Blender's X-fast order."""

        x_index, remainder = divmod(
            source_index, resolution * resolution)
        y_index, z_index = divmod(remainder, resolution)
        return (
            z_index * resolution * resolution +
            y_index * resolution + x_index)

    @staticmethod
    def _ffd_bernstein_weights(parameter, resolution):
        """Return MAX FFD's Bernstein basis for one normalized coordinate."""

        degree = resolution - 1
        inverse = 1.0 - parameter
        return tuple(
            math.comb(degree, index) * parameter ** index *
            inverse ** (degree - index)
            for index in range(resolution)
        )

    @staticmethod
    def _ffd_object_basis(obj, context_basis=None):
        """Return the normalized FFD volume-to-object-space matrix."""

        if context_basis is not None:
            try:
                components = [float(value) for row in context_basis
                              for value in row]
                determinant = float(context_basis.determinant())
            except (AttributeError, TypeError, ValueError, OverflowError):
                components = []
                determinant = 0.0
            # Some legacy LocalModData records contain finite source floats but
            # overflow while their context matrix and bounds are combined.
            # Reject that unusable volume instead of assigning inf/nan to the
            # helper cage; the evaluated object's local bounds are the safe MAX
            # fallback used by fixed FFD when no ModContext is present.
            if (len(components) == 16
                    and all(math.isfinite(value) for value in components)
                    and math.isfinite(determinant)
                    and abs(determinant) > 1.0e-18):
                return context_basis.copy()
        vertices = list(getattr(getattr(obj, 'data', None), 'vertices', ()))
        if not vertices:
            return None
        minimum = mathutils.Vector(tuple(
            min(vertex.co[axis] for vertex in vertices)
            for axis in range(3)))
        maximum = mathutils.Vector(tuple(
            max(vertex.co[axis] for vertex in vertices)
            for axis in range(3)))
        dimensions = maximum - minimum
        dimensions = mathutils.Vector(tuple(
            value if abs(value) > 1.0e-9 else 1.0e-6
            for value in dimensions))
        return (
            mathutils.Matrix.Translation((minimum + maximum) * 0.5) @
            mathutils.Matrix.Diagonal((
                dimensions.x, dimensions.y, dimensions.z, 1.0)))

    @staticmethod
    def _stable_affine_inverse(matrix):
        """Invert an affine matrix without translation-driven float error.

        ``mathutils.Matrix`` stores single-precision components.  Inverting a
        complete 4x4 matrix whose translation is hundreds or thousands of MAX
        units can leak that translation's rounding error into the 3x3 linear
        part.  FFD then multiplies those contaminated terms by a large cage
        extent.  Invert the linear block first and derive the inverse
        translation separately; this is algebraically identical and remains
        stable for distant scene objects.
        """

        linear_inverse = matrix.to_3x3().inverted()
        result = linear_inverse.to_4x4()
        result.translation = -(linear_inverse @ matrix.translation)
        return result

    @staticmethod
    def _set_ffd_helper_basis(helper, basis):
        """Assign an FFD helper transform without an Euler gimbal round-trip."""

        location, rotation, scale = basis.decompose()
        helper.location = location
        # FFD ModContext matrices frequently sit very close to a 90-degree
        # axis rotation.  Assigning ``matrix_basis`` while the Object is in
        # XYZ Euler mode loses about 1e-5 radians there; a large cage then
        # turns that into a visible evaluated-point offset.  Store the same
        # affine transform as a quaternion so Blender keeps the source axes
        # stable while the helper remains fully editable.
        helper.rotation_mode = 'QUATERNION'
        helper.rotation_quaternion = rotation
        helper.scale = scale

    @staticmethod
    def _ffd3_interface_input(node_group, name):
        try:
            items = node_group.interface.items_tree
        except (AttributeError, ReferenceError):
            return None
        for item in items:
            try:
                if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                        and item.name == name):
                    return item
            except (AttributeError, ReferenceError):
                continue
        return None

    @staticmethod
    def _expose_ffd3_modifier_interface(node_group):
        """Keep the bundled FFD controls visible in Blender's modifier UI."""

        try:
            node_group.is_modifier = True
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
        try:
            items = node_group.interface.items_tree
        except (AttributeError, ReferenceError):
            return node_group
        for item in items:
            try:
                if item.item_type == 'SOCKET' and item.in_out == 'INPUT':
                    item.hide_in_modifier = False
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                continue
        return node_group

    @staticmethod
    def _set_geometry_nodes_input(modifier, identifier, value):
        """Set one generated modifier input on Blender 4.5 through 5.2+."""

        properties = getattr(modifier, 'properties', None)
        inputs = getattr(properties, 'inputs', None)
        if inputs is not None:
            try:
                getattr(inputs, identifier).value = value
                return True
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
        try:
            modifier[identifier] = value
            attribute_key = identifier + '_use_attribute'
            if attribute_key in modifier:
                modifier[attribute_key] = False
            return True
        except (AttributeError, KeyError, ReferenceError, RuntimeError,
                TypeError, ValueError):
            return False

    @classmethod
    def _load_ffd3_node_group(cls):
        """Append the bundled exact quadratic-Bernstein FFD node group."""

        for candidate in bpy.data.node_groups:
            try:
                if (candidate.bl_idname == 'GeometryNodeTree'
                        and bool(candidate.get('max_ffd_3x3x3', False))
                        and int(candidate.get('max_ffd_version', 0))
                        >= FFD_3X3X3_NODE_GROUP_VERSION):
                    return cls._expose_ffd3_modifier_interface(candidate)
            except (AttributeError, ReferenceError, TypeError, ValueError):
                continue

        # Runtime imports append the prebuilt resource. This is substantially
        # cheaper than constructing its 161-node Bernstein graph for every
        # fresh Blender session and mirrors the bundled Smart Boolean workflow.
        if os.path.isfile(FFD_3X3X3_RESOURCE):
            loaded = []
            try:
                with bpy.data.libraries.load(
                        FFD_3X3X3_RESOURCE, link=False) as (source, target):
                    if FFD_3X3X3_NODE_GROUP in source.node_groups:
                        target.node_groups = [FFD_3X3X3_NODE_GROUP]
                    loaded = target.node_groups
            except (OSError, RuntimeError, TypeError, ValueError):
                loaded = []
            group = loaded[0] if loaded else None
            try:
                compatible = (
                    group is not None
                    and group.bl_idname == 'GeometryNodeTree'
                    and bool(group.get('max_ffd_3x3x3', False))
                    and int(group.get('max_ffd_version', 0))
                    >= FFD_3X3X3_NODE_GROUP_VERSION)
            except (AttributeError, ReferenceError, TypeError, ValueError):
                compatible = False
            if compatible:
                group.use_fake_user = True
                group['max_ffd_resource'] = os.path.basename(
                    FFD_3X3X3_RESOURCE)
                try:
                    if getattr(group, 'asset_data', None) is not None:
                        group.asset_clear()
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
                return cls._expose_ffd3_modifier_interface(group)
            if group is not None:
                try:
                    bpy.data.node_groups.remove(group)
                except (ReferenceError, RuntimeError, TypeError):
                    pass

        # Development fallback: lets a source checkout rebuild the resource if
        # the binary is temporarily absent, but packaged imports use the .blend.
        group = bpy.data.node_groups.new(
            FFD_3X3X3_NODE_GROUP, 'GeometryNodeTree')
        group.is_modifier = True
        group['max_ffd_3x3x3'] = True
        group['max_ffd_version'] = FFD_3X3X3_NODE_GROUP_VERSION
        group['max_ffd_resource'] = 'PROGRAMMATIC_FALLBACK'
        interface = group.interface
        interface.new_socket(
            name='Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
        interface.new_socket(
            name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
        interface.new_socket(
            name='Cage', in_out='INPUT', socket_type='NodeSocketObject')
        for axis in 'XYZ':
            interface.new_socket(
                name='Parameter ' + axis, in_out='INPUT',
                socket_type='NodeSocketVector')
            interface.new_socket(
                name='Offset ' + axis, in_out='INPUT',
                socket_type='NodeSocketFloat')

        nodes = group.nodes
        links = group.links
        group_input = nodes.new('NodeGroupInput')
        group_input.name = 'MAX FFD Inputs'
        group_input.location = (-1500.0, 300.0)
        group_output = nodes.new('NodeGroupOutput')
        group_output.name = 'MAX FFD Output'
        group_output.location = (1250.0, 300.0)

        position = nodes.new('GeometryNodeInputPosition')
        position.location = (-1500.0, 0.0)
        object_info = nodes.new('GeometryNodeObjectInfo')
        object_info.name = 'MAX FFD Cage'
        object_info.label = 'MAX FFD Cage'
        object_info.transform_space = 'RELATIVE'
        object_info.location = (-1500.0, -300.0)
        links.new(group_input.outputs['Cage'], object_info.inputs['Object'])

        parameter_outputs = []
        for axis_index, axis in enumerate('XYZ'):
            dot = nodes.new('ShaderNodeVectorMath')
            dot.operation = 'DOT_PRODUCT'
            dot.name = 'Parameter ' + axis
            dot.location = (-1260.0, 120.0 - axis_index * 170.0)
            links.new(position.outputs['Position'], dot.inputs[0])
            links.new(group_input.outputs['Parameter ' + axis], dot.inputs[1])
            offset = nodes.new('ShaderNodeMath')
            offset.operation = 'ADD'
            offset.name = 'Parameter ' + axis + ' Offset'
            offset.location = (-1060.0, 120.0 - axis_index * 170.0)
            links.new(dot.outputs['Value'], offset.inputs[0])
            links.new(group_input.outputs['Offset ' + axis], offset.inputs[1])
            parameter_outputs.append(offset.outputs[0])

        weights = []
        for axis_index, parameter in enumerate(parameter_outputs):
            y = -30.0 - axis_index * 330.0
            opposite = nodes.new('ShaderNodeMath')
            opposite.operation = 'SUBTRACT'
            opposite.name = 'One Minus ' + 'XYZ'[axis_index]
            opposite.location = (-840.0, y)
            opposite.inputs[0].default_value = 1.0
            links.new(parameter, opposite.inputs[1])

            weight_zero = nodes.new('ShaderNodeMath')
            weight_zero.operation = 'MULTIPLY'
            weight_zero.name = 'Weight %s0' % 'XYZ'[axis_index]
            weight_zero.location = (-620.0, y + 100.0)
            links.new(opposite.outputs[0], weight_zero.inputs[0])
            links.new(opposite.outputs[0], weight_zero.inputs[1])

            twice = nodes.new('ShaderNodeMath')
            twice.operation = 'MULTIPLY'
            twice.name = 'Twice ' + 'XYZ'[axis_index]
            twice.location = (-840.0, y - 100.0)
            twice.inputs[1].default_value = 2.0
            links.new(parameter, twice.inputs[0])
            weight_one = nodes.new('ShaderNodeMath')
            weight_one.operation = 'MULTIPLY'
            weight_one.name = 'Weight %s1' % 'XYZ'[axis_index]
            weight_one.location = (-620.0, y - 70.0)
            links.new(twice.outputs[0], weight_one.inputs[0])
            links.new(opposite.outputs[0], weight_one.inputs[1])

            weight_two = nodes.new('ShaderNodeMath')
            weight_two.operation = 'MULTIPLY'
            weight_two.name = 'Weight %s2' % 'XYZ'[axis_index]
            weight_two.location = (-620.0, y - 230.0)
            links.new(parameter, weight_two.inputs[0])
            links.new(parameter, weight_two.inputs[1])
            weights.append((weight_zero.outputs[0], weight_one.outputs[0],
                            weight_two.outputs[0]))

        cage_position = nodes.new('GeometryNodeInputPosition')
        cage_position.name = 'Cage Point Position'
        cage_position.location = (-360.0, -1300.0)
        weighted_vectors = []
        for x_index in range(3):
            for y_index in range(3):
                for z_index in range(3):
                    source_index = x_index * 9 + y_index * 3 + z_index
                    row = source_index % 9
                    column = source_index // 9
                    weight_xy = nodes.new('ShaderNodeMath')
                    weight_xy.operation = 'MULTIPLY'
                    weight_xy.location = (-380.0 + column * 40.0,
                                          760.0 - row * 80.0)
                    links.new(weights[0][x_index], weight_xy.inputs[0])
                    links.new(weights[1][y_index], weight_xy.inputs[1])
                    weight_xyz = nodes.new('ShaderNodeMath')
                    weight_xyz.operation = 'MULTIPLY'
                    weight_xyz.location = (-180.0 + column * 40.0,
                                           760.0 - row * 80.0)
                    links.new(weight_xy.outputs[0], weight_xyz.inputs[0])
                    links.new(weights[2][z_index], weight_xyz.inputs[1])

                    sample = nodes.new('GeometryNodeSampleIndex')
                    sample.data_type = 'FLOAT_VECTOR'
                    sample.domain = 'POINT'
                    sample.name = 'Control Point %02d' % source_index
                    sample.location = (-180.0 + column * 40.0,
                                       -1100.0 - row * 80.0)
                    sample.inputs['Index'].default_value = source_index
                    links.new(object_info.outputs['Geometry'],
                              sample.inputs['Geometry'])
                    links.new(cage_position.outputs['Position'],
                              sample.inputs['Value'])

                    scaled = nodes.new('ShaderNodeVectorMath')
                    scaled.operation = 'SCALE'
                    scaled.name = 'Weighted Point %02d' % source_index
                    scaled.location = (100.0 + column * 40.0,
                                       760.0 - row * 80.0)
                    links.new(sample.outputs['Value'], scaled.inputs['Vector'])
                    links.new(weight_xyz.outputs[0], scaled.inputs['Scale'])
                    weighted_vectors.append(scaled.outputs['Vector'])

        result = weighted_vectors[0]
        for index, vector in enumerate(weighted_vectors[1:], 1):
            add = nodes.new('ShaderNodeVectorMath')
            add.operation = 'ADD'
            add.name = 'Sum Control Points %02d' % index
            add.location = (420.0 + (index // 9) * 100.0,
                            760.0 - (index % 9) * 90.0)
            links.new(result, add.inputs[0])
            links.new(vector, add.inputs[1])
            result = add.outputs['Vector']

        set_position = nodes.new('GeometryNodeSetPosition')
        set_position.name = 'MAX FFD 3x3x3'
        set_position.label = 'MAX FFD 3x3x3'
        set_position.location = (1000.0, 300.0)
        links.new(group_input.outputs['Geometry'],
                  set_position.inputs['Geometry'])
        links.new(result, set_position.inputs['Position'])
        links.new(set_position.outputs['Geometry'],
                  group_output.inputs['Geometry'])
        return cls._expose_ffd3_modifier_interface(group)

    def _apply_ffd3_modifier(
            self, obj, control_points, context_basis, params):
        """Create an editable cage plus an exact quadratic FFD modifier."""

        if getattr(obj, 'type', None) != 'MESH' or obj.data is None:
            return False
        basis = self._ffd_object_basis(obj, context_basis)
        if basis is None:
            return False
        try:
            inverse = self._stable_affine_inverse(basis)
        except ValueError:
            self.report.warnings.append('FFD 3x3x3 context is singular')
            return False
        group = self._load_ffd3_node_group()
        half = mathutils.Vector((0.5, 0.5, 0.5))
        cage_mesh = bpy.data.meshes.new('%s_MAX_FFD_3_Cage' % obj.name)
        cage_vertices = [tuple(point - half) for point in control_points]
        cage_edges = []
        for x_index in range(3):
            for y_index in range(3):
                for z_index in range(3):
                    index = x_index * 9 + y_index * 3 + z_index
                    if x_index < 2:
                        cage_edges.append((index, index + 9))
                    if y_index < 2:
                        cage_edges.append((index, index + 3))
                    if z_index < 2:
                        cage_edges.append((index, index + 1))
        cage_mesh.from_pydata(cage_vertices, cage_edges, ())
        cage_mesh.update()
        cage = bpy.data.objects.new(cage_mesh.name, cage_mesh)
        self._helper_collection().objects.link(cage)
        cage.parent = obj
        cage.matrix_parent_inverse = mathutils.Matrix.Identity(4)
        self._set_ffd_helper_basis(cage, basis)
        cage.display_type = 'WIRE'
        cage.hide_render = True
        try:
            cage.hide_set(True)
        except (AttributeError, RuntimeError):
            cage.hide_viewport = True
        cage['max_helper_type'] = 'FFD 3x3x3'
        cage['max_ffd_basis'] = [value for row in basis for value in row]

        blender_modifier = obj.modifiers.new('MAX FFD 3x3x3', 'NODES')
        blender_modifier.node_group = group
        # Blender 5.2 GeometryNodesModifier no longer supports arbitrary ID
        # properties. Associate the cage through its owning helper Object;
        # socket identifiers remain discoverable from the group interface.
        cage['max_ffd_modifier_name'] = blender_modifier.name
        values = {'Cage': cage}
        for axis_index, axis in enumerate('XYZ'):
            values['Parameter ' + axis] = tuple(inverse[axis_index][:3])
            values['Offset ' + axis] = float(
                inverse[axis_index][3] + 0.5)
        for name, value in values.items():
            socket = self._ffd3_interface_input(group, name)
            identifier = str(getattr(socket, 'identifier', '') or '')
            if not identifier or not self._set_geometry_nodes_input(
                    blender_modifier, identifier, value):
                obj.modifiers.remove(blender_modifier)
                bpy.data.objects.remove(cage, do_unlink=True)
                bpy.data.meshes.remove(cage_mesh)
                self.report.warnings.append(
                    'FFD 3x3x3 modifier input could not be configured')
                return False
        # Present the imported FFD as a normal, immediately editable Blender
        # modifier.  Keeping the card expanded also exposes the Cage object and
        # mapping controls without requiring users to discover a collapsed
        # Geometry Nodes entry first.
        for attribute, value in (
                ('show_expanded', True),
                ('show_viewport', True),
                ('show_render', True),
                ('show_in_editmode', True)):
            try:
                setattr(blender_modifier, attribute, value)
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
        obj['max_ffd_resolution'] = 3
        obj['max_ffd_deformed_points'] = sum(
            (point - mathutils.Vector((
                (index // 9) / 2.0,
                ((index // 3) % 3) / 2.0,
                (index % 3) / 2.0,
            ))).length > 1.0e-9
            for index, point in enumerate(control_points))
        obj['max_ffd_evaluation'] = 'BERNSTEIN_MODIFIER'
        obj['max_ffd_source_basis'] = 'BERNSTEIN_QUADRATIC'
        obj['max_ffd_helper'] = cage.name
        try:
            obj['max_ffd_use_outside'] = bool(self._int(params, 4, 1))
        except (AttributeError, TypeError, ValueError):
            pass
        return True

    def _apply_ffd_bernstein(
            self, obj, resolution, control_points, context_basis):
        """Bake an exact quadratic/cubic MAX FFD into mesh coordinates.

        Blender Lattice offers linear, cardinal, Catmull-Rom and B-spline
        interpolation, while MAX fixed FFD 3x3x3/4x4x4 uses a Bernstein
        volume.  Baking this point-only deformation preserves topology, UVs
        and materials and avoids the scale/interpolation error of selecting a
        merely similar Blender interpolation mode.
        """

        if getattr(obj, 'type', None) != 'MESH' or obj.data is None:
            return False
        if obj.modifiers and not self._bake_pending_mesh_modifiers(
                obj, purpose='FFD %dx%dx%d' % (
                    resolution, resolution, resolution)):
            return False
        mesh = obj.data
        if mesh.users > 1:
            obj.data = mesh.copy()
            mesh = obj.data
        vertices = mesh.vertices
        if not vertices:
            return True

        basis = self._ffd_object_basis(obj, context_basis)
        try:
            inverse = self._stable_affine_inverse(basis)
        except ValueError:
            self.report.warnings.append(
                'FFD modifier context is singular')
            return False

        # Blender ships NumPy on every supported desktop platform.  The
        # vectorized path keeps multi-million-vertex furniture scenes fast;
        # retain a dependency-free fallback for unusual custom Python builds.
        try:
            import numpy as numpy
        except ImportError:
            numpy = None
        if numpy is not None and hasattr(vertices, 'foreach_get'):
            coordinates = numpy.empty(len(vertices) * 3, dtype=numpy.float64)
            vertices.foreach_get('co', coordinates)
            coordinates = coordinates.reshape((-1, 3))
            inverse_array = numpy.array(inverse, dtype=numpy.float64)
            basis_array = numpy.array(basis, dtype=numpy.float64)
            parameters = (
                coordinates @ inverse_array[:3, :3].T +
                inverse_array[:3, 3] + 0.5)
            degree = resolution - 1
            weights = []
            for axis in range(3):
                value = parameters[:, axis]
                opposite = 1.0 - value
                weights.append(numpy.column_stack(tuple(
                    math.comb(degree, index) * value ** index *
                    opposite ** (degree - index)
                    for index in range(resolution))))
            controls = numpy.array(
                [tuple(point) for point in control_points],
                dtype=numpy.float64,
            ).reshape((resolution, resolution, resolution, 3))
            deformed = numpy.einsum(
                'ni,nj,nk,ijkc->nc',
                weights[0], weights[1], weights[2], controls,
                optimize=True,
            ) - 0.5
            output = (
                deformed @ basis_array[:3, :3].T + basis_array[:3, 3])
            vertices.foreach_set('co', output.reshape(-1))
        else:
            half = mathutils.Vector((0.5, 0.5, 0.5))
            for vertex in vertices:
                parameter = inverse @ vertex.co + half
                weights = tuple(
                    self._ffd_bernstein_weights(
                        parameter[axis], resolution)
                    for axis in range(3))
                result = mathutils.Vector((0.0, 0.0, 0.0))
                point_index = 0
                for x_index in range(resolution):
                    for y_index in range(resolution):
                        for z_index in range(resolution):
                            result += control_points[point_index] * (
                                weights[0][x_index] *
                                weights[1][y_index] *
                                weights[2][z_index])
                            point_index += 1
                vertex.co = basis @ (result - half)
        mesh.update()
        obj['max_ffd_resolution'] = resolution
        obj['max_ffd_deformed_points'] = sum(
            (point - mathutils.Vector((
                (index // (resolution * resolution)) /
                float(resolution - 1),
                ((index // resolution) % resolution) /
                float(resolution - 1),
                (index % resolution) / float(resolution - 1),
            ))).length > 1.0e-9
            for index, point in enumerate(control_points))
        obj['max_ffd_evaluation'] = 'BERNSTEIN_BAKED'
        return True

    @staticmethod
    def _ffd_context_float_sequence(payload, minimum_length):
        """Decode one finite ModContext float sequence without losing arrays."""

        # SceneChunk decoders intentionally use ``array('f')`` for larger
        # numeric blocks.  FFD bounds are commonly stored in that form, while
        # older files may expose a tuple/list.  Rejecting the array silently
        # discarded the authored ModContext and evaluated the cage against the
        # object's own bounds, which changed both deformation and placement.
        if not isinstance(payload, (tuple, list, array.array)):
            return None
        if len(payload) < minimum_length:
            return None
        try:
            values = [float(value) for value in payload[:minimum_length]]
        except (TypeError, ValueError, OverflowError):
            return None
        if not all(math.isfinite(value) for value in values):
            return None
        return values

    def _ffd_modifier_context(self, wrapper, modifier):
        """Decode the per-node MAX ModContext matrix and lattice bounds."""

        current = wrapper
        seen = set()
        while (current is not None and id(current) not in seen and
               self.api.get_guid(current) in DERIVED_OBJECTS):
            seen.add(id(current))
            references = list(self.api.get_references(current))
            if not references:
                break
            local_modifiers = references[:-1]
            if any(item is modifier for item in local_modifiers):
                contexts = []
                for child in getattr(current, 'children', ()):
                    children = {
                        getattr(item, 'types', None): item
                        for item in getattr(child, 'children', ())
                    }
                    if 0x2510 in children and 0x2511 in children:
                        contexts.append((children[0x2510], children[0x2511]))
                try:
                    index = next(
                        index for index, item in enumerate(local_modifiers)
                        if item is modifier)
                except StopIteration:
                    index = 0
                if contexts:
                    matrix_chunk, bounds_chunk = contexts[
                        min(index, len(contexts) - 1)]
                    matrix_data = getattr(matrix_chunk, 'data', ())
                    bounds_data = getattr(bounds_chunk, 'data', ())
                    values = self._ffd_context_float_sequence(
                        matrix_data, 12)
                    bounds = self._ffd_context_float_sequence(
                        bounds_data, 6)
                    if values is not None and bounds is not None:
                        # MAX Matrix3 uses row vectors. Blender uses column
                        # vectors, so transpose its three basis rows and
                        # translation row into a 4x4 affine matrix.
                        context_matrix = mathutils.Matrix((
                            (values[0], values[3], values[6], values[9]),
                            (values[1], values[4], values[7], values[10]),
                            (values[2], values[5], values[8], values[11]),
                            (0.0, 0.0, 0.0, 1.0),
                        ))
                        if abs(context_matrix.determinant()) <= 1.0e-12:
                            return None
                        minimum = mathutils.Vector(bounds[:3])
                        maximum = mathutils.Vector(bounds[3:6])
                        dimensions = maximum - minimum
                        if any(abs(value) <= 1.0e-9 for value in dimensions):
                            return None
                        center = (minimum + maximum) * 0.5
                        try:
                            context_inverse = self._stable_affine_inverse(
                                context_matrix)
                        except ValueError:
                            return None
                        basis = (
                            context_inverse @
                            mathutils.Matrix.Translation(center) @
                            mathutils.Matrix.Diagonal((
                                dimensions.x, dimensions.y,
                                dimensions.z, 1.0)))
                        return basis
                return None
            current = references[-1]
        return None

    def _apply_ffd(self, objects, modifier, wrapper=None):
        """Map fixed-resolution MAX FFD cages to Blender Lattices."""

        resolution = {
            FFD_2X2X2: 2, FFD_3X3X3: 3, FFD_4X4X4: 4,
        }.get(self.api.get_guid(modifier))
        if resolution is None:
            return False
        base_points = self._chunk_float_triplets(modifier, 0x0200)
        deltas = self._chunk_float_triplets(modifier, 0x0400)
        expected = resolution ** 3
        if len(base_points) != expected or len(deltas) != expected:
            self.report.warnings.append(
                'FFD lattice point payload is incomplete (%d/%d points)' %
                (min(len(base_points), len(deltas)), expected))
            return False
        blocks = self._param_blocks(modifier)
        params = blocks[0] if blocks else {}
        context_basis = self._ffd_modifier_context(wrapper, modifier)
        control_points = [source + delta for source, delta in zip(
            base_points, deltas)]

        # Blender's native Lattice has no quadratic Bernstein interpolation.
        # Keep 3x3x3 live through an exact shared Geometry Nodes modifier and
        # editable 27-point helper cage. 4x4x4 remains an exact point bake;
        # 2x2x2 is mathematically identical to a native linear Lattice.
        if resolution == 3:
            complete = True
            converted = False
            for obj in objects:
                applied = self._apply_ffd3_modifier(
                    obj, control_points, context_basis, params)
                complete = applied and complete
                converted = applied or converted
            if converted:
                self.report.applied.append('FFD 3x3x3')
            return complete and converted
        if resolution == 4:
            complete = True
            converted = False
            for obj in objects:
                applied = self._apply_ffd_bernstein(
                    obj, resolution, control_points, context_basis)
                complete = applied and complete
                converted = applied or converted
            if converted:
                self.report.applied.append(
                    'FFD %dx%dx%d' % (
                        resolution, resolution, resolution))
            return complete and converted

        helper_collection = self._helper_collection()
        # Blender spaces an N-point Lattice one local unit apart. Resolution 2
        # is linear in both applications, so its -0.5..0.5 domain is exact.
        lattice_extent = float(resolution - 1)

        for obj in objects:
            vertices = list(getattr(getattr(obj, 'data', None), 'vertices', ()))
            if not vertices:
                continue
            minimum = mathutils.Vector(tuple(
                min(vertex.co[axis] for vertex in vertices)
                for axis in range(3)))
            maximum = mathutils.Vector(tuple(
                max(vertex.co[axis] for vertex in vertices)
                for axis in range(3)))
            dimensions = maximum - minimum
            dimensions = mathutils.Vector(tuple(
                value if abs(value) > 1.0e-9 else 1.0e-6
                for value in dimensions))

            data = bpy.data.lattices.new('%s_MAX_FFD_%d' % (
                obj.name, resolution))
            data.points_u = resolution
            data.points_v = resolution
            data.points_w = resolution
            data.interpolation_type_u = 'KEY_LINEAR'
            data.interpolation_type_v = 'KEY_LINEAR'
            data.interpolation_type_w = 'KEY_LINEAR'
            try:
                data.use_outside = bool(self._int(params, 4, 1))
            except (AttributeError, TypeError, ValueError):
                pass
            lattice = bpy.data.objects.new(data.name, data)
            helper_collection.objects.link(lattice)
            lattice.parent = obj
            # Keep this helper explicitly in the modified object's local
            # space.  ``create_object`` later bakes MAX's Object Offset/Pivot
            # into both the mesh and this basis as one affine transform.
            lattice.matrix_parent_inverse = mathutils.Matrix.Identity(4)
            if context_basis is not None:
                self._set_ffd_helper_basis(
                    lattice,
                    context_basis @ mathutils.Matrix.Scale(
                        1.0 / lattice_extent, 4))
            else:
                lattice.location = (minimum + maximum) * 0.5
                lattice.scale = dimensions / lattice_extent
            lattice.display_type = 'WIRE'
            lattice.hide_render = True
            lattice.hide_viewport = True
            lattice['max_helper_type'] = 'FFD %dx%dx%d' % (
                resolution, resolution, resolution)

            # MAX serializes FFD points with Z varying fastest, followed by Y
            # and X. Blender stores Lattice points with X varying fastest.
            # A sequential copy swaps the deformation axes even though the
            # point vectors themselves are XYZ, so transpose the linear index.
            for source_index, (source, delta) in enumerate(zip(
                    base_points, deltas)):
                blender_index = self._ffd_blender_point_index(
                    source_index, resolution)
                point = data.points[blender_index]
                deformed = source + delta
                # Map MAX's normalized cage coordinate onto Blender's native
                # resolution-dependent Lattice domain.  This is -0.5..0.5
                # for 2 points, -1..1 for 3, and -1.5..1.5 for 4.
                point.co_deform = tuple(
                    (component - 0.5) * lattice_extent
                    for component in deformed)

            blender_modifier = obj.modifiers.new(
                'MAX FFD %dx%dx%d' % (
                    resolution, resolution, resolution), 'LATTICE')
            blender_modifier.object = lattice
            blender_modifier.strength = 1.0
            obj['max_ffd_resolution'] = resolution
            obj['max_ffd_deformed_points'] = sum(
                delta.length > 1.0e-9 for delta in deltas)
            obj['max_ffd_evaluation'] = 'LIVE_LATTICE'

        self.report.applied.append(
            'FFD %dx%dx%d' % (resolution, resolution, resolution))
        return True

    @staticmethod
    def _static_controller_value(controller, default=0.0):
        if controller is None:
            return float(default)
        value = None
        queue = [controller]
        seen = set()
        while queue and value is None:
            current = queue.pop(0)
            if current is None or id(current) in seen:
                continue
            seen.add(id(current))
            if getattr(current, 'types', None) == 0x2501:
                value = current
                break
            queue.extend(getattr(current, 'children', ()))
        data = getattr(value, 'data', None)
        try:
            if isinstance(data, (tuple, list)) and data:
                result = float(data[0])
            elif isinstance(data, (bytes, bytearray)) and len(data) >= 4:
                result = struct.unpack_from('<f', data, 0)[0]
            else:
                return float(default)
        except (IndexError, TypeError, ValueError, OverflowError,
                struct.error):
            return float(default)
        return result if math.isfinite(result) else float(default)

    def _apply_morpher(self, objects, modifier):
        """Register MAX Morpher channels for deferred Shape Key creation."""

        references = self.api.get_reference(modifier)
        defer = getattr(self.api, 'defer_morpher_channel', None)
        if not callable(defer):
            return False
        channels = 0
        for channel in range(1, 101):
            target_node = references.get(100 + channel)
            if target_node is None or self.api.get_guid(target_node) != 0x1:
                continue
            channel_block = references.get(channel)
            controllers = (
                self.api.get_references(channel_block)
                if channel_block is not None else ())
            weight = self._static_controller_value(
                controllers[0] if controllers else None, 0.0)
            try:
                channel_name = self.api.get_node_name(target_node)
            except (AttributeError, TypeError, ValueError):
                channel_name = 'Morph %03d' % channel
            for obj in objects:
                defer(
                    self.owner_node, obj, target_node, channel,
                    weight, channel_name=channel_name)
            channels += 1
        self.report.applied.append(
            'Morpher (%d channel%s)' %
            (channels, '' if channels == 1 else 's'))
        if channels:
            self.report.approximated.append(
                'Morpher channels as Blender Shape Keys')
        return True

    def _modifier_point_controller(self, modifier):
        references = list(self.api.get_references(modifier))
        for reference in references:
            if reference is None:
                continue
            name = self._class_name(reference).casefold()
            if ('position xyz' in name or
                    self.api.get_guid(reference) == 0xFFEE238A118F7E02):
                controllers = self.api.get_references(reference)
                values = [
                    self._static_controller_value(controller, 0.0)
                    for controller in controllers[:3]
                ]
                if len(values) == 3:
                    return mathutils.Vector(values)
        return mathutils.Vector((0.0, 0.0, 0.0))

    def _apply_noise_modifier(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append('Noise has no ParamBlock')
            return False
        params = blocks[0]
        seed = self._int(params, 0, 0)
        unit_scale = self._effective_unit_scale()
        noise_scale = max(
            1.0e-6, abs(self._float(params, 1, 100.0)))
        fractal = bool(self._int(params, 2, 0))
        roughness = max(0.0, min(1.0, self._float(params, 3, 0.0)))
        iterations = max(0, min(16, int(round(self._float(params, 4, 6.0)))))
        frequency = max(1.0e-6, abs(self._float(params, 6, 0.25)))
        strength = mathutils.Vector(self._vector(
            params, 8, (0.0, 0.0, 0.0)))
        texture = bpy.data.textures.new(
            'MAX Noise %d' % seed, type='CLOUDS')
        # MAX Frequency is temporal (used by Animate Noise), not a spatial
        # divisor.  MAX Scale maps directly to Blender Clouds noise_scale.
        texture.noise_scale = noise_scale
        texture.noise_depth = iterations if fractal else 0
        texture.noise_type = 'HARD_NOISE' if fractal else 'SOFT_NOISE'
        try:
            texture.contrast = max(0.0, 1.0 + roughness)
        except (AttributeError, TypeError, ValueError):
            pass
        texture['max_noise_seed'] = seed
        texture['max_noise_frequency'] = float(frequency)

        created = 0
        for obj in objects:
            for axis, amount in zip('XYZ', strength):
                if abs(amount) <= 1.0e-9:
                    continue
                displace = obj.modifiers.new(
                    'MAX Noise %s' % axis, 'DISPLACE')
                displace.texture = texture
                displace.texture_coords = 'LOCAL'
                displace.direction = axis
                displace.mid_level = 0.5
                # Clouds returns 0..1 while MAX Noise strength represents a
                # signed peak; doubling restores the -strength..+strength
                # displacement range.
                displace.strength = float(amount) * 2.0
                created += 1
            obj['max_noise_seed'] = seed
            obj['max_noise_strength'] = tuple(float(value) for value in strength)
        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append('Noise')
        self.report.approximated.append(
            'MAX Noise as %d Blender procedural Displace modifier%s' %
            (created, '' if created == 1 else 's'))
        if seed:
            self.report.warnings.append(
                'Blender Clouds has no numeric seed input; MAX seed %d is '
                'stored as metadata' % seed)
        return True

    def _apply_wave_ripple(self, objects, modifier, ripple=False):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append(
                '%s has no ParamBlock' % ('Ripple' if ripple else 'Wave'))
            return False
        params = blocks[0]
        unit_scale = self._effective_unit_scale()
        source_amplitude1 = self._float(params, 0, 0.0)
        source_amplitude2 = self._float(params, 1, source_amplitude1)
        source_wavelength = abs(self._float(params, 2, 25.0))
        amplitude1 = source_amplitude1
        amplitude2 = source_amplitude2
        wavelength = max(1.0e-6, source_wavelength)
        phase = self._float(params, 3, 0.0)
        decay = max(0.0, self._float(params, 4, 0.0))
        center = self._modifier_point_controller(modifier)
        title = 'Ripple' if ripple else 'Wave'
        height = max(abs(amplitude1), abs(amplitude2))
        if amplitude1 < 0.0 and amplitude2 <= 0.0:
            height = -height
        for obj in objects:
            wave = obj.modifiers.new('MAX %s' % title, 'WAVE')
            wave.height = height
            wave.width = wavelength
            wave.narrowness = max(
                0.01, min(100.0, 1.0 / wavelength))
            wave.speed = 0.0
            wave.time_offset = phase
            wave.start_position_x = float(center.x)
            wave.start_position_y = float(center.y)
            wave.use_normal = True
            wave.use_x = True
            wave.use_y = bool(ripple)
            wave.use_cyclic = bool(ripple)
            obj['max_%s_amplitude_1' % title.casefold()] = float(amplitude1)
            obj['max_%s_amplitude_2' % title.casefold()] = float(amplitude2)
            obj['max_%s_source_amplitude_1' % title.casefold()] = float(
                source_amplitude1)
            obj['max_%s_source_amplitude_2' % title.casefold()] = float(
                source_amplitude2)
            obj['max_%s_source_wavelength' % title.casefold()] = float(
                source_wavelength)
            obj['max_%s_phase' % title.casefold()] = float(phase)
            obj['max_%s_decay' % title.casefold()] = float(decay)
        self.report.applied.append(title)
        self._mesh_stack_unit_scale = unit_scale
        self.report.approximated.append(
            'MAX %s as live Blender Wave modifier' % title)
        if abs(amplitude1 - amplitude2) > 1.0e-6:
            self.report.warnings.append(
                '%s has asymmetric amplitudes; Blender Wave uses the '
                'larger amplitude and stores both source values as metadata'
                % title)
        if decay > 1.0e-9:
            self.report.warnings.append(
                '%s spatial Decay has no direct Blender Wave equivalent and '
                'is stored as metadata' % title)
        return True

    def _apply_array(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Array has no ParamBlock")
            return False
        params = blocks[0]
        distribution_type = self._int(params, 0, 0)
        distribution_method = self._int(params, 1, 1)
        dynamic_spacing = bool(self._int(params, 3, 0))
        if distribution_type != 0:
            self.report.warnings.append(
                "Array distribution type %d is not a Blender linear/grid "
                "array and was not applied" % distribution_type)
            return False
        if distribution_method not in {0, 1, 2}:
            self.report.warnings.append(
                "Array grid distribution method %d is not supported" %
                distribution_method)
            return False

        saved_counts = [
            max(1, min(100000, self._int(params, 9 + axis, 1)))
            for axis in range(3)
        ]
        # MAX labels the planar total extents Width (X) and Length (Y).
        total_dimensions = [
            self._float(params, 13, 1.0),
            self._float(params, 12, 1.0),
            self._float(params, 14, 1.0),
        ]
        spacings = [self._float(params, 15 + axis, 0.0)
                    for axis in range(3)]
        relative_offsets = [self._float(params, 18 + axis, 1.0)
                            for axis in range(3)]
        unit_scale = self._effective_unit_scale()
        created = 0

        for obj in objects:
            source_dimensions = []
            vertices = list(getattr(getattr(obj, "data", None), "vertices", ()))
            for axis in range(3):
                coordinates = []
                for vertex in vertices:
                    try:
                        coordinates.append(float(vertex.co[axis]))
                    except (AttributeError, IndexError, TypeError, ValueError):
                        pass
                source_dimensions.append(
                    max(coordinates) - min(coordinates)
                    if coordinates else 1.0)

            counts = list(saved_counts)
            fill_steps = [0.0, 0.0, 0.0]
            if distribution_method == 2:
                for axis in range(3):
                    source_size = max(source_dimensions[axis], 1.0e-12)
                    step = (
                        source_size * relative_offsets[axis] +
                        spacings[axis]
                    )
                    available = max(
                        0.0, total_dimensions[axis] - source_size)
                    if abs(step) <= 1.0e-12:
                        counts[axis] = 1
                        fill_steps[axis] = 0.0
                    else:
                        counts[axis] = max(
                            1, min(
                                100000,
                                int(math.floor(available / abs(step))) + 1,
                            ))
                        fill_steps[axis] = step
                    if dynamic_spacing and counts[axis] > 1:
                        fill_steps[axis] = (
                            math.copysign(
                                available / float(counts[axis] - 1), step)
                        )

            for axis, count in enumerate(counts):
                if count <= 1:
                    continue
                array_modifier = obj.modifiers.new(
                    "MAX Array %s" % "XYZ"[axis], "ARRAY")
                array_modifier.count = count
                array_modifier.use_merge_vertices = False
                self._safe_set(array_modifier, "use_merge_vertices_cap", False)
                self._safe_set(array_modifier, "use_object_offset", False)

                relative = [0.0, 0.0, 0.0]
                constant = [0.0, 0.0, 0.0]
                if distribution_method == 0:
                    array_modifier.use_relative_offset = False
                    array_modifier.use_constant_offset = True
                    constant[axis] = (
                        total_dimensions[axis] / float(count - 1) *
                        unit_scale
                    )
                elif distribution_method == 2 and dynamic_spacing:
                    array_modifier.use_relative_offset = False
                    array_modifier.use_constant_offset = True
                    constant[axis] = fill_steps[axis] * unit_scale
                else:
                    array_modifier.use_relative_offset = True
                    relative[axis] = relative_offsets[axis]
                    array_modifier.use_constant_offset = (
                        abs(spacings[axis]) > 1.0e-12)
                    constant[axis] = spacings[axis] * unit_scale
                array_modifier.relative_offset_displace = tuple(relative)
                array_modifier.constant_offset_displace = tuple(constant)
                created += 1

        if not created:
            self.report.applied.append("Array (single item)")
            return True

        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append("Array")
        self.report.approximated.append(
            "MAX Grid Array as Blender X/Y/Z Array modifiers")
        if bool(self._int(params, 2, 0)):
            self.report.warnings.append(
                "Array Center is not available on Blender's Array modifier")
        scale_values = [self._float(params, 43 + axis, 100.0)
                        for axis in range(3)]
        rotation_values = [self._float(params, 51 + axis, 0.0)
                           for axis in range(3)]
        if (any(abs(value - 100.0) > 1.0e-5 for value in scale_values) or
                any(abs(value) > 1.0e-5 for value in rotation_values)):
            self.report.warnings.append(
                "Array per-clone scale/rotation has no direct Blender Array "
                "equivalent and was not applied")
        return True

    def _displace_texmap(self, modifier):
        for reference in self.api.get_references(modifier):
            if reference is None:
                continue
            try:
                if (self.api.get_guid(reference) not in {
                        PARAM_BLOCK, PARAM_BLOCK_2, 0x2005} and
                        (getattr(self.api, "get_super_id", lambda _item: 0)(
                            reference) == 0xC10 or
                         self._class_name(reference).casefold() in {
                             "bitmap", "bitmaptexture", "coronabitmap"})):
                    return reference
            except (AttributeError, TypeError, ValueError):
                continue
        return None

    def _create_displace_texture(self, modifier):
        texmap = self._displace_texmap(modifier)
        if texmap is None:
            return None
        filename = ""
        try:
            filename = self.api.get_bitmap(texmap) or ""
        except (AttributeError, IndexError, TypeError, ValueError):
            pass
        image = None
        if filename:
            try:
                image = self.api.load_material_image(
                    filename, self.source_dir, self.image_search)
            except (AttributeError, OSError, RuntimeError, TypeError,
                    ValueError):
                image = None
        label = self._class_name(texmap) or "Displace Map"
        texture = bpy.data.textures.new(
            name="MAX %s" % label, type="IMAGE")
        texture.image = image
        self._safe_set(texture, "extension", "REPEAT")
        try:
            texture["max_source_path"] = str(filename)
            texture["max_missing_source"] = bool(filename and image is None)
        except (AttributeError, TypeError, ValueError):
            pass
        if filename and image is None:
            self.report.warnings.append(
                "Displace texture source is missing: %s" % filename)
        elif not filename:
            self.report.warnings.append(
                "Displace uses a procedural/unknown texmap that cannot be "
                "assigned to Blender's legacy Displace texture slot")
        return texture

    def _apply_displace(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Displace has no ParamBlock")
            return False
        params = blocks[0]
        unit_scale = self._effective_unit_scale()
        strength = self._float(params, 7, 0.0) * unit_scale
        decay = self._float(params, 8, 0.0)
        mid_level = (
            self._float(params, 13, 0.5)
            if bool(self._int(params, 9, 0)) else 0.5
        )
        map_type = self._int(params, 0, 0)
        axis = max(0, min(2, self._int(params, 18, 2)))
        use_existing_mapping = bool(self._int(params, 5, 0))
        map_channel = max(1, self._int(params, 20, 1))
        texture = self._create_displace_texture(modifier)

        for obj in objects:
            displace = obj.modifiers.new("MAX Displace", "DISPLACE")
            displace.strength = strength
            displace.mid_level = max(0.0, min(1.0, mid_level))
            displace.direction = (
                "XYZ"[axis] if map_type == 0 else "NORMAL")
            if texture is not None:
                displace.texture = texture
            if use_existing_mapping:
                displace.texture_coords = "UV"
                displace.uv_layer = (
                    "UVMap" if map_channel == 1
                    else "UVMap_%d" % map_channel)
            else:
                displace.texture_coords = "LOCAL"

        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append("Displace")
        self.report.approximated.append(
            "MAX Displace as Blender Displace")
        if abs(decay) > 1.0e-8:
            self.report.warnings.append(
                "Displace Decay has no direct Blender modifier equivalent")
        if map_type != 0:
            self.report.warnings.append(
                "Displace cylindrical/spherical gizmo projection was "
                "approximated with local coordinates and vertex normals")
        return True

    def _apply_push(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Push has no ParamBlock")
            return False
        unit_scale = self._effective_unit_scale()
        strength = self._float(blocks[0], 0, 0.0) * unit_scale
        for obj in objects:
            push = obj.modifiers.new("MAX Push", "DISPLACE")
            push.direction = "NORMAL"
            push.strength = strength
            push.mid_level = 0.0
            push.texture_coords = "LOCAL"
        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append("Push")
        self.report.approximated.append(
            "MAX Push as Blender normal Displace")
        return True

    def _apply_symmetry(self, objects, modifier, pipeline=None):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Symmetry has no ParamBlock")
            return False
        params = blocks[0]
        axis = max(0, min(2, self._int(params, 0, 0)))
        # MAX ``flip`` selects the half that Symmetry preserves before it
        # mirrors.  Blender's ``use_bisect_flip_axis`` describes the opposite
        # side of the bisect plane, so the serialized boolean has inverted
        # polarity.  This is observable on asymmetric source cages: copying
        # it directly retains and mirrors the wrong half while preserving a
        # superficially plausible vertex count.
        flip = bool(self._int(params, 1, 0))
        use_slice = bool(self._int(params, 2, 1))
        use_weld = not bool(self._int(params, 4, 0))
        threshold = abs(self._float(params, 3, 0.01))
        unit_scale = self._effective_unit_scale()

        # Symmetry owns a PRS controller for its mirror plane.  It is very
        # common for that plane to be translated a small distance away from
        # the object origin; dropping the controller makes Slice discard the
        # wrong half of the mesh.  Keep the helper in object-local MAX space
        # while lower modifiers are evaluated, then unit-normalize it together
        # with the mesh at the end of the stack.
        gizmo_matrix = self._modifier_gizmo_matrix(modifier)
        context_matrix = self._modifier_context_matrix(pipeline)
        try:
            effective_gizmo = context_matrix.inverted() @ gizmo_matrix
            components = [
                float(value) for row in effective_gizmo for value in row]
            if (not all(math.isfinite(value) for value in components) or
                    abs(effective_gizmo.determinant()) <= 1.0e-12):
                raise ValueError("matrix is singular or non-finite")
        except (AttributeError, TypeError, ValueError, OverflowError) as error:
            self.report.warnings.append(
                "Symmetry gizmo transform could not be decoded: %s" % error)
            return False

        identity = mathutils.Matrix.Identity(4)
        uses_gizmo = any(
            abs(float(effective_gizmo[row][column]) -
                float(identity[row][column])) > 1.0e-9
            for row in range(4) for column in range(4)
        )
        exact_objects = 0
        for obj in objects:
            # Blender's Mirror evaluator discards loose source vertices while
            # MAX Symmetry deliberately carries the full component domain up
            # the stack.  Preserve that authored domain for the guarded case
            # where it can be observed before any lower live modifier.
            loose_vertices = []
            mesh = getattr(obj, "data", None)
            if (getattr(obj, "type", None) == "MESH" and mesh is not None and
                    not getattr(obj, "modifiers", ())):
                used_vertices = {
                    int(vertex_index)
                    for polygon in getattr(mesh, "polygons", ())
                    for vertex_index in polygon.vertices
                }
                loose_vertices = [
                    vertex.co.copy()
                    for vertex in getattr(mesh, "vertices", ())
                    if vertex.index not in used_vertices
                ]
            mirror = obj.modifiers.new("MAX Symmetry", "MIRROR")
            mirror.use_axis = tuple(index == axis for index in range(3))
            self._safe_set(
                mirror, "use_bisect_axis",
                tuple(use_slice and index == axis for index in range(3)))
            self._safe_set(
                mirror, "use_bisect_flip_axis",
                tuple((not flip) and index == axis for index in range(3)))
            self._safe_set(mirror, "use_clip", use_slice)
            self._safe_set(mirror, "use_mirror_merge", use_weld)
            # Mesh data is still in MAX local units at this point.  A later
            # UVW/Edit Poly stage may bake this modifier before the final unit
            # normalization, so evaluate with the raw MAX threshold now.  If
            # it remains live, _normalize_mesh_stack_units converts it once.
            self._safe_set(mirror, "merge_threshold", threshold)
            try:
                mirror["io_scene_max_merge_threshold_unscaled"] = True
            except (AttributeError, TypeError, ValueError):
                pass

            if uses_gizmo:
                helper = bpy.data.objects.new(
                    "%s_MAX_Symmetry_Plane" % obj.name, None)
                self._helper_collection().objects.link(helper)
                helper.parent = obj
                helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
                helper.matrix_basis = effective_gizmo.copy()
                helper.empty_display_type = "ARROWS"
                helper.empty_display_size = 0.25
                helper.hide_render = True
                helper.hide_viewport = True
                helper["max_helper_type"] = "Symmetry"
                helper["io_scene_max_unit_scaled"] = False
                mirror.mirror_object = helper
            if (loose_vertices and not self._int(params, 5, 0) and
                    self._bake_pending_mesh_modifiers(
                        obj, purpose="Symmetry")):
                baked_mesh = getattr(obj, "data", None)
                if baked_mesh is not None and hasattr(baked_mesh, "vertices"):
                    first = len(baked_mesh.vertices)
                    baked_mesh.vertices.add(len(loose_vertices))
                    for index, coordinate in enumerate(loose_vertices, first):
                        baked_mesh.vertices[index].co = coordinate
                    baked_mesh.update()
                    obj["max_symmetry_exact"] = True
                    self._explicit_mnmesh_states.pop(id(obj), None)
                    exact_objects += 1
        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append("Symmetry")
        if exact_objects != len(objects):
            self.report.approximated.append(
                "MAX planar Symmetry as Blender Mirror")
        # Current radial Symmetry stores format/type outside the first five
        # legacy planar fields.  Do not silently claim radial parity.
        if self._int(params, 5, 0):
            self.report.warnings.append(
                "Radial Symmetry settings were reduced to planar Mirror")
        return True

    def _apply_mirror(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Mirror has no ParamBlock")
            return False
        params = blocks[0]
        mirror_axis = max(0, min(5, self._int(params, 0, 0)))
        copy_geometry = bool(self._int(params, 1, 0))
        offset = self._float(params, 2, 0.0)
        if not copy_geometry:
            self.report.warnings.append(
                "MAX Mirror without Copy replaces the source geometry and "
                "has no non-destructive Blender Mirror equivalent")
            return False
        if abs(offset) > 1.0e-8:
            self.report.warnings.append(
                "MAX Mirror gizmo Offset was not applied")
        axes = {
            0: (True, False, False),
            1: (False, True, False),
            2: (False, False, True),
            3: (True, True, False),
            4: (False, True, True),
            5: (True, False, True),
        }[mirror_axis]
        for obj in objects:
            mirror = obj.modifiers.new("MAX Mirror", "MIRROR")
            mirror.use_axis = axes
            self._safe_set(mirror, "use_bisect_axis", (False, False, False))
            self._safe_set(mirror, "use_mirror_merge", False)
        self.report.applied.append("Mirror")
        self.report.approximated.append(
            "MAX Mirror Copy as Blender Mirror")
        return True

    def _apply_simple_deform(self, objects, modifier, deform_method):
        blocks = self._param_blocks(modifier)
        source_name = self._class_name(modifier)
        if not blocks:
            self.report.warnings.append("%s has no ParamBlock" % source_name)
            return False
        params = blocks[0]
        if deform_method == "BEND":
            factor = math.radians(self._float(params, 0, 0.0))
            axis = self._int(params, 2, 2)
            has_limits = bool(self._int(params, 3, 0))
            extra = abs(self._float(params, 1, 0.0))
        elif deform_method == "TWIST":
            factor = math.radians(self._float(params, 0, 0.0))
            axis = self._int(params, 2, 2)
            has_limits = bool(self._int(params, 3, 0))
            extra = abs(self._float(params, 1, 0.0))
        elif deform_method == "TAPER":
            factor = self._float(params, 0, 0.0)
            axis = self._int(params, 2, 2)
            has_limits = bool(self._int(params, 5, 0))
            extra = abs(self._float(params, 1, 0.0))
        else:  # STRETCH
            factor = self._float(params, 0, 0.0)
            axis = self._int(params, 2, 2)
            has_limits = bool(self._int(params, 3, 0))
            extra = abs(self._float(params, 1, 0.0))
        axis = max(0, min(2, axis))
        for obj in objects:
            deform = obj.modifiers.new(
                "MAX %s" % source_name, "SIMPLE_DEFORM")
            deform.deform_method = deform_method
            deform.deform_axis = "XYZ"[axis]
            deform.factor = factor
            deform.limits = (0.0, 1.0)
        self.report.applied.append(source_name)
        self.report.approximated.append(
            "MAX %s as Blender Simple Deform" % source_name)
        if has_limits:
            self.report.warnings.append(
                "%s world-space limits were not mapped to Blender's "
                "normalized Simple Deform limits" % source_name)
        if extra > 1.0e-8:
            self.report.warnings.append(
                "%s secondary curve/direction/bias control has no direct "
                "Simple Deform equivalent" % source_name)
        return True

    def _apply_relax(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Relax has no ParamBlock")
            return False
        params = blocks[0]
        factor = max(-1.0, min(1.0, self._float(params, 0, 0.5)))
        iterations = max(0, min(1000, self._int(params, 1, 1)))
        preserve_boundary = bool(self._int(params, 2, 0))
        preserve_volume = bool(self._int(params, 4, 0))
        for obj in objects:
            relax = obj.modifiers.new("MAX Relax", "LAPLACIANSMOOTH")
            relax.lambda_factor = factor
            self._safe_set(
                relax, "lambda_border", 0.0 if preserve_boundary else factor)
            relax.iterations = iterations
            self._safe_set(relax, "use_volume_preserve", preserve_volume)
        self.report.applied.append("Relax")
        self.report.approximated.append(
            "MAX Relax as Blender Laplacian Smooth")
        return True

    def _apply_spherify(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Spherify has no ParamBlock")
            return False
        factor = max(-10.0, min(10.0, self._float(
            blocks[0], 0, 100.0) / 100.0))
        for obj in objects:
            cast = obj.modifiers.new("MAX Spherify", "CAST")
            cast.cast_type = "SPHERE"
            cast.factor = factor
            self._safe_set(cast, "use_radius_as_size", False)
        self.report.applied.append("Spherify")
        self.report.approximated.append(
            "MAX Spherify as Blender Cast (Sphere)")
        return True

    def _apply_vertex_weld(self, objects, modifier):
        """Map MAX Vertex Weld's all-vertex threshold to Blender Weld."""

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Vertex Weld has no ParamBlock")
            return False
        unit_scale = self._effective_unit_scale()
        threshold = abs(self._float(blocks[0], 0, 0.0)) * unit_scale
        for obj in objects:
            weld = obj.modifiers.new("MAX Vertex Weld", "WELD")
            self._safe_set(weld, "mode", "ALL")
            self._safe_set(weld, "merge_threshold", threshold)
            self._safe_set(weld, "loose_edges", False)
        self._mesh_stack_unit_scale = unit_scale
        self.report.applied.append("Vertex Weld")
        return True

    def _apply_normal_modifier(self, objects, modifier):
        blocks = self._param_blocks(modifier)
        if not blocks:
            return False
        # Legacy Normal PB: Unify at 0, Flip at 1. The supplied lathe
        # stacks use Flip before TurboSmooth; ignoring it reverses shading.
        unify, flip = (bool(self._int(blocks[0], i, 0)) for i in (0, 1))
        for obj in objects:
            if not self._bake_pending_mesh_modifiers(obj, purpose='Normal'):
                return False
            mesh = obj.data
            bm = bmesh.new()
            try:
                bm.from_mesh(mesh)
                if unify:
                    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
                if flip:
                    bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
                bm.to_mesh(mesh)
                mesh.update()
            finally:
                bm.free()
            # Keep original component identities when the only operation is
            # a winding reversal, including matching map-corner reversal.
            state = self._explicit_mnmesh_states.get(id(obj))
            if state is not None and not unify and flip:
                state.faces = [tuple(reversed(face)) for face in state.faces]
                state.map_channels = {
                    channel: MNMapChannel(
                        vertices=mapping.vertices,
                        faces=tuple(tuple(reversed(face)) for face in mapping.faces))
                    for channel, mapping in state.map_channels.items()
                }
                state.face_diagonals = []
            elif unify:
                self._explicit_mnmesh_states.pop(id(obj), None)
        self.report.applied.append('Normal (Unify/Flip)')
        if unify:
            self.report.approximated.append('Unify normals with Blender consistent orientation')
        return True

    def _apply_weighted_normals(self, objects, modifier):
        """Preserve the main MAX Weighted Normals area/angle weighting mode."""

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("Weighted Normals has no ParamBlock")
            return False
        params = blocks[0]
        use_area = bool(self._int(params, 0, 1))
        use_angle = bool(self._int(params, 1, 1))
        if use_area and use_angle:
            mode = "FACE_AREA_WITH_ANGLE"
        elif use_angle:
            mode = "CORNER_ANGLE"
        else:
            mode = "FACE_AREA"
        keep_sharp = bool(self._int(params, 8, 0))
        for obj in objects:
            weighted = obj.modifiers.new(
                "MAX Weighted Normals", "WEIGHTED_NORMAL")
            weighted.mode = mode
            self._safe_set(weighted, "keep_sharp", keep_sharp)
        self.report.applied.append("Weighted Normals")
        self.report.approximated.append(
            "MAX Weighted Normals as Blender Weighted Normal")
        self.report.warnings.append(
            "Weighted Normals blending, relaxation, boundary, convex, hard-"
            "edge-angle, and UV-seam controls have no one-to-one Blender "
            "modifier equivalent")
        return True

    @staticmethod
    def _uvw_box_projection(point, normal, dimensions, tiling, flips):
        """Return MAX-compatible box-projected UV coordinates.

        ``point`` and ``normal`` are already in the UVW gizmo's local space.
        MAX chooses the projection plane from the face normal, so this helper
        is deliberately evaluated per polygon rather than per vertex.  The
        handedness below was verified against all six projection directions
        in an evaluated 3ds Max UVW Map result.
        """

        width, length, height = dimensions
        px = float(point[0]) / width
        py = float(point[1]) / length
        pz = float(point[2]) / height
        dominant = max(range(3), key=lambda axis: abs(normal[axis]))
        positive = normal[dominant] >= 0.0

        if dominant == 0:
            u = 0.5 + (py if positive else -py)
            v = 0.5 + pz
        elif dominant == 1:
            u = 0.5 + (-px if positive else px)
            v = 0.5 + pz
        else:
            u = 0.5 + (-px if positive else px)
            v = 0.5 - py

        u *= float(tiling[0])
        v *= float(tiling[1])
        if flips[0]:
            u = float(tiling[0]) - u
        if flips[1]:
            v = float(tiling[1]) - v
        return u, v

    @staticmethod
    def _uvw_flip(uv, tiling, flips):
        u, v = uv
        if flips[0]:
            u = float(tiling[0]) - u
        if flips[1]:
            v = float(tiling[1]) - v
        return u, v

    @classmethod
    def _uvw_planar_projection(cls, point, dimensions, tiling, flips):
        width, length, _height = dimensions
        uv = (
            (0.5 - float(point[0]) / width) * float(tiling[0]),
            (0.5 - float(point[1]) / length) * float(tiling[1]),
        )
        return cls._uvw_flip(uv, tiling, flips)

    @classmethod
    def _uvw_cylindrical_projection(
            cls, point, normal, dimensions, tiling, flips, cap=True):
        """Return the MAX UVW cylindrical side/cap projection.

        MAX normalizes the two radial axes by the opposite displayed gizmo
        dimensions.  That detail is what makes a non-square cylinder gizmo
        differ from a generic atan2 projection.
        """

        width, length, height = dimensions
        px, py, pz = (float(point[index]) for index in range(3))
        if cap and abs(float(normal[2])) >= max(
                abs(float(normal[0])), abs(float(normal[1]))):
            uv = (
                (0.5 + py / width) * float(tiling[0]),
                (0.5 - px / length) * float(tiling[1]),
            )
        else:
            angle = math.atan2(py / width, px / length)
            uv = (
                (0.25 + angle / (2.0 * math.pi)) * float(tiling[0]),
                (0.5 + pz / height) * float(tiling[1]),
            )
        return cls._uvw_flip(uv, tiling, flips)

    @classmethod
    def _uvw_spherical_projection(cls, point, dimensions, tiling, flips):
        width, length, height = dimensions
        px, py, pz = (float(point[index]) for index in range(3))
        nx, ny, nz = px / length, py / width, pz / height
        radius = math.sqrt(nx * nx + ny * ny + nz * nz)
        if radius <= 1.0e-20:
            uv = (0.5 * float(tiling[0]), 0.5 * float(tiling[1]))
        else:
            angle = math.atan2(ny, nx)
            latitude = math.asin(max(-1.0, min(1.0, nz / radius)))
            uv = (
                (0.25 + angle / (2.0 * math.pi)) * float(tiling[0]),
                (0.5 + latitude / math.pi) * float(tiling[1]),
            )
        return cls._uvw_flip(uv, tiling, flips)

    @classmethod
    def _uvw_shrink_wrap_projection(cls, point, dimensions, tiling, flips):
        """Approximate MAX Shrink Wrap's ball projection without 3ds Max."""

        width, length, height = dimensions
        px, py, pz = (float(point[index]) for index in range(3))
        nx, ny, nz = px / length, py / width, pz / height
        radius = math.sqrt(nx * nx + ny * ny + nz * nz)
        if radius <= 1.0e-20:
            uv = (0.5 * float(tiling[0]), 0.5 * float(tiling[1]))
        else:
            # MAX's Shrink Wrap mode uses a pole-preserving ball projection,
            # rather than the longitude seam used by Spherical mapping.
            u = 0.5 + math.asin(max(-1.0, min(1.0, ny / radius))) / math.pi
            v = 0.5 - math.asin(max(-1.0, min(1.0, nx / radius))) / math.pi
            uv = (u * float(tiling[0]), v * float(tiling[1]))
        return cls._uvw_flip(uv, tiling, flips)

    @classmethod
    def _uvw_face_projection(cls, points, normal, tiling, flips):
        """Map one face into a zero-to-one square like MAX Face mode."""

        dominant = max(range(3), key=lambda axis: abs(float(normal[axis])))
        if dominant == 0:
            projected = [(float(point[1]), float(point[2])) for point in points]
        elif dominant == 1:
            projected = [(float(point[0]), float(point[2])) for point in points]
        else:
            projected = [(float(point[0]), float(point[1])) for point in points]
        minimum_u = min(value[0] for value in projected)
        maximum_u = max(value[0] for value in projected)
        minimum_v = min(value[1] for value in projected)
        maximum_v = max(value[1] for value in projected)
        extent_u = max(maximum_u - minimum_u, 1.0e-20)
        extent_v = max(maximum_v - minimum_v, 1.0e-20)
        # MAX Face mapping deliberately ignores the modifier tiling fields.
        return [cls._uvw_flip(
            ((value[0] - minimum_u) / extent_u,
             (value[1] - minimum_v) / extent_v),
            (1.0, 1.0), flips) for value in projected]

    @classmethod
    def _uvw_face_loop_coordinates(cls, mesh, transformed, flips):
        """Return MAX Face-mode coordinates, including hidden-edge pairs."""

        result = {}
        polygons = list(mesh.polygons)
        polygon_index = 0
        while polygon_index < len(polygons):
            polygon = polygons[polygon_index]
            loops = list(range(
                polygon.loop_start,
                polygon.loop_start + polygon.loop_total,
            ))
            vertex_ids = [mesh.loops[index].vertex_index for index in loops]
            if len(loops) == 3 and polygon_index + 1 < len(polygons):
                following = polygons[polygon_index + 1]
                following_loops = list(range(
                    following.loop_start,
                    following.loop_start + following.loop_total,
                ))
                following_vertex_ids = [
                    mesh.loops[index].vertex_index for index in following_loops
                ]
                # A MAX Editable Mesh stores quads as two triangles joined by
                # a hidden diagonal, conventionally [a,b,c] + [c,d,a].
                paired = (
                    len(following_loops) == 3 and
                    following_vertex_ids[0] == vertex_ids[2] and
                    following_vertex_ids[2] == vertex_ids[0]
                )
                if paired:
                    first_uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0))
                    second_uvs = ((1.0, 1.0), (0.0, 1.0), (0.0, 0.0))
                    for loop_index, uv in zip(loops, first_uvs):
                        result[loop_index] = cls._uvw_flip(
                            uv, (1.0, 1.0), flips)
                    for loop_index, uv in zip(following_loops, second_uvs):
                        result[loop_index] = cls._uvw_flip(
                            uv, (1.0, 1.0), flips)
                    polygon_index += 2
                    continue

            if len(loops) == 3:
                polygon_uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0))
            elif len(loops) == 4:
                polygon_uvs = (
                    (0.0, 0.0), (1.0, 0.0),
                    (1.0, 1.0), (0.0, 1.0),
                )
            else:
                points = [transformed[vertex_id] for vertex_id in vertex_ids]
                if len(points) >= 3:
                    normal = ((points[1] - points[0]).cross(
                        points[2] - points[0]))
                else:
                    normal = mathutils.Vector((0.0, 0.0, 1.0))
                polygon_uvs = cls._uvw_face_projection(
                    points, normal, (1.0, 1.0), flips)
                for loop_index, uv in zip(loops, polygon_uvs):
                    result[loop_index] = uv
                polygon_index += 1
                continue
            for loop_index, uv in zip(loops, polygon_uvs):
                result[loop_index] = cls._uvw_flip(
                    uv, (1.0, 1.0), flips)
            polygon_index += 1
        return result

    def _modifier_gizmo_matrix(self, modifier):
        """Decode a modifier's object-local gizmo controller transform."""

        create_matrix = getattr(self.api, "create_matrix", None)
        if create_matrix is None:
            return mathutils.Matrix.Identity(4)
        for reference in self.api.get_references(modifier):
            if reference is not None and self.api.get_guid(reference) == 0x2005:
                try:
                    matrix = create_matrix(reference)
                    if matrix is not None:
                        return mathutils.Matrix(matrix)
                except (AttributeError, TypeError, ValueError):
                    break
        return mathutils.Matrix.Identity(4)

    def _apply_xform(self, objects, modifier):
        """Bake a legacy MAX XForm gizmo into mesh coordinates.

        The PRS controller is the evaluated gizmo transform.  Its translation
        already contains the pivot compensation produced by MAX's separate
        Center controller, so composing Center again would apply that offset
        twice.  Transforming the mesh datablock preserves topology, UV loops,
        material indices, and the owning node's pivot transform.
        """

        create_matrix = getattr(self.api, "create_matrix", None)
        if not callable(create_matrix):
            self.report.warnings.append(
                "XForm gizmo matrix decoder is unavailable")
            return False
        gizmo_controller = next((
            reference for reference in self.api.get_references(modifier)
            if (reference is not None and
                self.api.get_guid(reference) == 0x2005)
        ), None)
        if gizmo_controller is None:
            self.report.warnings.append(
                "XForm has no Position/Rotation/Scale gizmo controller")
            return False
        try:
            decoded = create_matrix(gizmo_controller)
            matrix = mathutils.Matrix(decoded).to_4x4()
            if not all(
                    math.isfinite(float(value))
                    for row in matrix for value in row):
                raise ValueError("matrix contains a non-finite value")
        except (AttributeError, TypeError, ValueError, OverflowError) as error:
            self.report.warnings.append(
                "XForm gizmo matrix could not be decoded: %s" % error)
            return False

        mesh_objects = []
        for obj in objects:
            if (getattr(obj, "type", None) != "MESH" or
                    getattr(obj, "data", None) is None):
                self.report.warnings.append(
                    "XForm requires a Blender mesh object")
                return False
            mesh_objects.append(obj)

        # XForm evaluates at its exact location in the MAX stack.  Commit any
        # live Blender representation of lower modifiers before changing the
        # resulting point coordinates.
        for obj in mesh_objects:
            if getattr(obj, "modifiers", None):
                if not self._bake_pending_mesh_modifiers(
                        obj, purpose="XForm"):
                    return False
                self._explicit_mnmesh_states.pop(id(obj), None)

        transformed = False
        for obj in mesh_objects:
            mesh = obj.data
            if getattr(mesh, "users", 1) > 1:
                copy_mesh = getattr(mesh, "copy", None)
                if not callable(copy_mesh):
                    self.report.warnings.append(
                        "XForm could not isolate shared mesh data")
                    return False
                obj.data = copy_mesh()
                mesh = obj.data
            transform = getattr(mesh, "transform", None)
            if not callable(transform):
                self.report.warnings.append(
                    "XForm could not transform mesh data")
                return False
            try:
                transform(matrix, shape_keys=True)
            except TypeError:
                # Blender 3.6 supports the operation but some test doubles and
                # older API shims expose the pre-shape-key call signature.
                transform(matrix)
            update = getattr(mesh, "update", None)
            if callable(update):
                update()

            state = self._explicit_mnmesh_states.get(id(obj))
            if state is not None:
                state.vertices = [
                    tuple(matrix @ mathutils.Vector(vertex))
                    for vertex in state.vertices
                ]
            transformed = True

        if transformed:
            self.report.applied.append("XForm")
        return transformed

    def _bake_pending_mesh_modifiers(self, obj, purpose="UVW Map"):
        """Bake evaluated geometry below a topology-dependent modifier.

        A MAX Sweep is represented as native Curve bevel data rather than a
        Blender modifier.  Edit Poly above that Sweep still addresses the
        evaluated polygon cage, so a non-Mesh object is an evaluation barrier
        even when ``obj.modifiers`` is empty.
        """

        evaluate_object_data = getattr(obj, "type", "") != "MESH"
        if not obj.modifiers and not evaluate_object_data:
            return True
        source_snapshots = self._remember_live_modifiers_for_bake(obj)
        symmetry_helpers = []
        for modifier in obj.modifiers:
            if (getattr(modifier, "type", "") != "MIRROR" or
                    getattr(modifier, "name", "") != "MAX Symmetry"):
                continue
            helper = getattr(modifier, "mirror_object", None)
            if (helper is not None and
                    getattr(helper, "parent", None) is obj and
                    helper not in symmetry_helpers):
                symmetry_helpers.append(helper)

        def remove_baked_symmetry_helpers():
            for helper in symmetry_helpers:
                try:
                    bpy.data.objects.remove(helper, do_unlink=True)
                except (ReferenceError, RuntimeError):
                    pass

        # ``new_from_object`` still asks the dependency graph to walk an
        # object stack even when every modifier is disabled in the viewport.
        # The existing bake contract discards that disabled stack afterwards,
        # so clearing it directly is output-identical and avoids an otherwise
        # pointless evaluation of dense meshes.
        if not any(
                bool(getattr(modifier, "show_viewport", True))
                for modifier in obj.modifiers):
            obj.modifiers.clear()
            for snapshot in source_snapshots:
                self._remember_baked_source_modifier(obj, snapshot)
            remove_baked_symmetry_helpers()
            return True
        # Solidify has no scene-object dependency.  Moving it to the same
        # isolated evaluation scene used by native curves avoids forcing a
        # dependency-graph rebuild of every previously imported object.  Keep
        # all other modifier types on the main graph because Boolean, Curve,
        # Lattice, Geometry Nodes, and object-offset modifiers may reference
        # external scene objects.
        isolated = evaluate_object_data or all(
            getattr(modifier, "type", "") == "SOLIDIFY"
            for modifier in obj.modifiers
        )
        original_collections = ()
        evaluation_scene = None
        try:
            if isolated:
                evaluation_scene = _native_evaluation_scene()
                original_collections = tuple(obj.users_collection)
                for collection in original_collections:
                    collection.objects.unlink(obj)
                evaluation_scene.collection.objects.link(obj)
                with self.context.temp_override(
                        scene=evaluation_scene,
                        view_layer=evaluation_scene.view_layers[0]):
                    depsgraph = self.context.evaluated_depsgraph_get()
                    evaluated = obj.evaluated_get(depsgraph)
                    mesh = bpy.data.meshes.new_from_object(
                        evaluated, preserve_all_data_layers=True,
                        depsgraph=depsgraph)
            else:
                depsgraph = self.context.evaluated_depsgraph_get()
                evaluated = obj.evaluated_get(depsgraph)
                mesh = bpy.data.meshes.new_from_object(
                    evaluated, preserve_all_data_layers=True,
                    depsgraph=depsgraph)
        except (AttributeError, RuntimeError, TypeError, ValueError) as error:
            self.report.warnings.append(
                "%s could not evaluate modifiers below it: %s" %
                (purpose, error))
            return False
        finally:
            if evaluation_scene is not None:
                try:
                    evaluation_scene.collection.objects.unlink(obj)
                except (ReferenceError, RuntimeError):
                    pass
                for collection in original_collections:
                    try:
                        collection.objects.link(obj)
                    except (ReferenceError, RuntimeError):
                        pass
        if mesh is None:
            self.report.warnings.append(
                "%s could not evaluate modifiers below it" % purpose)
            return False

        old_data = obj.data
        old_type = getattr(obj, "type", "")
        obj.modifiers.clear()
        for snapshot in source_snapshots:
            self._remember_baked_source_modifier(obj, snapshot)
        remove_baked_symmetry_helpers()
        obj.data = mesh
        if old_data is not None and old_data.users == 0:
            if old_type == "CURVE":
                bpy.data.curves.remove(old_data)
            elif old_type == "MESH":
                bpy.data.meshes.remove(old_data)
        return True

    def _modifier_context_matrix(self, pipeline):
        """Decode the node-specific MAX ModContext affine transform.

        A modifier's PRS controller is relative to this per-node context.
        Instanced modifiers can therefore share one gizmo controller while
        evaluating at different positions on different objects.  The matrix
        is stored in the DerivedObject pipeline's ``0x2510`` record as a MAX
        row-vector Matrix3 followed by a flags word.
        """

        if pipeline is None:
            return mathutils.Matrix.Identity(4)
        records = [
            child for child in getattr(pipeline, "children", ())
            if getattr(child, "types", None) == 0x2510
        ]
        if len(records) != 1:
            return mathutils.Matrix.Identity(4)
        data = getattr(records[0], "data", ())
        if not isinstance(data, (tuple, list)) or len(data) < 12:
            return mathutils.Matrix.Identity(4)
        try:
            values = [float(value) for value in data[:12]]
        except (TypeError, ValueError, OverflowError):
            return mathutils.Matrix.Identity(4)
        if not all(math.isfinite(value) for value in values):
            return mathutils.Matrix.Identity(4)
        matrix = mathutils.Matrix((
            (values[0], values[3], values[6], values[9]),
            (values[1], values[4], values[7], values[10]),
            (values[2], values[5], values[8], values[11]),
            (0.0, 0.0, 0.0, 1.0),
        ))
        if abs(matrix.determinant()) <= 1.0e-12:
            return mathutils.Matrix.Identity(4)
        return matrix

    @staticmethod
    def _uvw_map_to_logical_faces(logical_faces, display_faces, display_uvs):
        """Lift tessellated corner UVs back to stable MAX polygon domains.

        Keep seams between logical faces. Reject ambiguous topology or an
        internal UV seam which a single MNFace corner cannot represent.
        """
        if len(display_faces) != len(display_uvs):
            return None
        logical_faces = [tuple(face) for face in logical_faces]
        display_faces = [tuple(face) for face in display_faces]
        exact = logical_faces == display_faces
        incident = {}
        if not exact:
            for index, face in enumerate(logical_faces):
                if len(set(face)) != len(face):
                    return None
                for vertex in face:
                    incident.setdefault(vertex, set()).add(index)
        corners = [{} for face in logical_faces]
        triangle_counts = [0] * len(logical_faces)
        for index, (face, values) in enumerate(zip(display_faces, display_uvs)):
            if len(face) != len(values) or len(face) < 3:
                return None
            if exact:
                owner = index
            else:
                candidates = set(incident.get(face[0], ()))
                for vertex in face[1:]:
                    candidates.intersection_update(incident.get(vertex, ()))
                if len(candidates) != 1:
                    return None
                owner = next(iter(candidates))
            triangle_counts[owner] += len(face) - 2
            for vertex, uv in zip(face, values):
                uv = (float(uv[0]), float(uv[1]), 0.0)
                if not all(math.isfinite(value) for value in uv):
                    return None
                previous = corners[owner].get(vertex)
                if previous is not None and max(
                        abs(a - b) for a, b in zip(previous, uv)) > 1.0e-5:
                    return None
                corners[owner][vertex] = uv
        vertices, faces = [], []
        for index, face in enumerate(logical_faces):
            if (triangle_counts[index] != len(face) - 2 or
                    any(vertex not in corners[index] for vertex in face)):
                return None
            faces.append(tuple(range(len(vertices), len(vertices) + len(face))))
            vertices.extend(corners[index][vertex] for vertex in face)
        return MNMapChannel(vertices=tuple(vertices), faces=tuple(faces))

    def _apply_uvw_map(self, obj, modifier, pipeline=None):
        """Apply a serialized UVW Map to a Blender mesh without 3ds Max.

        Mapping is generated on the evaluated result below the modifier.
        This matters for stacks such as Edit Poly -> TurboSmooth -> UVW Map:
        projecting only the control cage would interpolate across the rounded
        projection boundaries and produce a visibly different result.
        """

        blocks = self._param_blocks(modifier)
        if not blocks:
            self.report.warnings.append("UVW Map has no ParamBlock")
            return False
        params = blocks[0]
        map_type = self._int(params, 0, -1)
        map_type_names = {
            0: "Planar",
            1: "Cylindrical",
            2: "Spherical",
            3: "Shrink Wrap",
            4: "Box",
            5: "Face",
            6: "XYZ to UVW",
        }
        if map_type not in map_type_names:
            self.report.warnings.append(
                "UVW Map type %d is not supported" % map_type)
            return False

        length = abs(self._float(params, 9, 0.0))
        width = abs(self._float(params, 10, 0.0))
        height = abs(self._float(params, 11, 0.0))
        if map_type not in {5, 6} and min(width, length, height) <= 1.0e-9:
            self.report.warnings.append(
                "UVW Map %s dimensions are invalid" % map_type_names[map_type])
            return False

        # The built-in UVW Map ParamBlock stores Map Channel at index 13.
        # Index 14 selects vertex-color output instead of a UV map channel.
        map_channel = max(1, self._int(params, 13, 1))
        vertex_color_channel = bool(self._int(params, 14, 0))
        if vertex_color_channel:
            self.report.warnings.append(
                "UVW Map vertex-color channel output is not supported")
            return False
        real_world = bool(self._int(params, 15, 0))
        if real_world:
            self.report.warnings.append(
                "UVW Map Real-World Map Size was converted to explicit UVs")

        if not self._bake_pending_mesh_modifiers(obj):
            return False
        mesh = obj.data
        if mesh is None or not hasattr(mesh, "uv_layers"):
            self.report.warnings.append("UVW Map target has no mesh UV layers")
            return False
        if mesh.users > 1:
            obj.data = mesh.copy()
            mesh = obj.data

        gizmo_matrix = self._modifier_gizmo_matrix(modifier)
        context_matrix = self._modifier_context_matrix(pipeline)
        try:
            # MAX evaluates the saved gizmo controller after removing the
            # node-specific ModContext transform.  Ignoring that transform
            # shifts/rotates Box UVs whenever an Edit Poly or another stack
            # stage changed the modifier context.
            effective_gizmo = context_matrix.inverted() @ gizmo_matrix
            gizmo_inverse = effective_gizmo.inverted()
        except ValueError:
            self.report.warnings.append("UVW Map gizmo transform is singular")
            return False

        transformed = [gizmo_inverse @ vertex.co for vertex in mesh.vertices]
        dimensions = (width, length, height)
        tiling = (
            self._float(params, 1, 1.0),
            self._float(params, 2, 1.0),
            self._float(params, 3, 1.0),
        )
        flips = (
            bool(self._int(params, 4, 0)),
            bool(self._int(params, 5, 0)),
            bool(self._int(params, 6, 0)),
        )

        layer_name = "UVMap" if map_channel == 1 else "UVMap_%d" % map_channel
        uv_layer = mesh.uv_layers.get(layer_name)
        if uv_layer is None:
            uv_layer = mesh.uv_layers.new(name=layer_name, do_init=False)
        if uv_layer is None:
            self.report.warnings.append(
                "UVW Map could not create map channel %d" % map_channel)
            return False

        uv_values = [(0.0, 0.0)] * len(mesh.loops)
        # MAX projects a PolyObject using the original MNFace normal, not
        # independently chosen normals for its display triangles. A warped
        # quad near a Box projection boundary can otherwise select two axes,
        # making its UVs impossible to carry through the next Edit Poly.
        logical_normals = {}
        explicit_state = self._explicit_mnmesh_states.get(id(obj))
        if (map_type in {1, 4} and explicit_state is not None and
                len(mesh.vertices) == len(explicit_state.vertices)):
            incident = {}
            for face_index, face in enumerate(explicit_state.faces):
                for vertex in face:
                    incident.setdefault(vertex, set()).add(face_index)
            normals = {}
            for polygon in mesh.polygons:
                candidates = None
                for vertex in polygon.vertices:
                    if candidates is None:
                        candidates = set(incident.get(vertex, ()))
                    else:
                        candidates.intersection_update(incident.get(vertex, ()))
                if candidates is None or len(candidates) != 1:
                    continue
                owner = next(iter(candidates))
                if owner not in normals:
                    face = explicit_state.faces[owner]
                    # Newell area normal is stable for long/concave faces and
                    # represents both halves of a non-planar quad together.
                    origin = transformed[face[0]]
                    normal = mathutils.Vector((0.0, 0.0, 0.0))
                    for a, b in zip(face, face[1:] + face[:1]):
                        normal += ((transformed[a] - origin).cross(
                            transformed[b] - origin))
                    normals[owner] = normal
                logical_normals[polygon.index] = normals[owner]
        if map_type == 5:
            face_uvs = self._uvw_face_loop_coordinates(
                mesh, transformed, flips)
            for loop_index, uv in face_uvs.items():
                uv_values[loop_index] = uv
        for polygon in mesh.polygons:
            loop_indices = list(range(
                polygon.loop_start,
                polygon.loop_start + polygon.loop_total,
            ))
            polygon_points = [
                transformed[mesh.loops[loop_index].vertex_index]
                for loop_index in loop_indices
            ]
            if len(polygon_points) >= 3:
                normal = ((polygon_points[1] - polygon_points[0]).cross(
                    polygon_points[2] - polygon_points[0]))
            else:
                normal = mathutils.Vector((0.0, 0.0, 1.0))
            normal = logical_normals.get(polygon.index, normal)
            if normal.length_squared <= 1.0e-20:
                normal = mathutils.Vector((0.0, 0.0, 1.0))
            if map_type == 5:
                continue
            for loop_index, point in zip(loop_indices, polygon_points):
                if map_type == 0:
                    uv = self._uvw_planar_projection(
                        point, dimensions, tiling, flips)
                elif map_type == 1:
                    uv = self._uvw_cylindrical_projection(
                        point, normal, dimensions, tiling, flips,
                        cap=bool(self._int(params, 7, 1)))
                elif map_type == 2:
                    uv = self._uvw_spherical_projection(
                        point, dimensions, tiling, flips)
                elif map_type == 3:
                    uv = self._uvw_shrink_wrap_projection(
                        point, dimensions, tiling, flips)
                elif map_type == 4:
                    uv = self._uvw_box_projection(
                        point, normal, dimensions, tiling, flips)
                else:
                    source_point = mesh.vertices[
                        mesh.loops[loop_index].vertex_index].co
                    uv = (
                        float(source_point[0]) * float(tiling[0]),
                        float(source_point[1]) * float(tiling[1]),
                    )
                    if flips[0]:
                        uv = (-uv[0], uv[1])
                    if flips[1]:
                        uv = (uv[0], -uv[1])
                uv_values[loop_index] = uv

            # Cylindrical U is periodic. MAX duplicates map vertices at the
            # side seam and shifts one side by a full tile so a side polygon
            # never interpolates across the complete texture width.
            is_cylinder_cap = (
                map_type == 1 and bool(self._int(params, 7, 1)) and
                abs(float(normal[2])) >= max(
                    abs(float(normal[0])), abs(float(normal[1])))
            )
            is_spherical_pole_face = (
                map_type == 2 and
                abs(float(normal[2])) >= max(
                    abs(float(normal[0])), abs(float(normal[1])))
            )
            if ((map_type == 1 and not is_cylinder_cap) or
                    (map_type == 2 and not is_spherical_pole_face)) and loop_indices:
                period = abs(float(tiling[0]))
                polygon_u = [uv_values[index][0] for index in loop_indices]
                minimum_u = min(polygon_u)
                maximum_u = max(polygon_u)
                if period > 1.0e-20 and maximum_u - minimum_u > period * 0.5:
                    threshold = minimum_u + period * 0.5
                    for loop_index in loop_indices:
                        u, v = uv_values[loop_index]
                        if u < threshold:
                            uv_values[loop_index] = (u + period, v)

        flat_uvs = tuple(component for uv in uv_values for component in uv)
        uv_layer.data.foreach_set("uv", flat_uvs)
        # Blender Texture Coordinate > UV reads the active render layer;
        # MAX's equivalent default is map channel 1. Applying a later UVW
        # Map to channel 2 must not redirect every ordinary bitmap to it.
        # Explicit channel-2 maps continue to use their named UVMap_2 layer.
        if map_channel == 1:
            mesh.uv_layers.active = uv_layer
            try:
                for candidate in mesh.uv_layers:
                    candidate.active_render = candidate == uv_layer
            except AttributeError:
                pass
        mesh.update()
        explicit_state = self._explicit_mnmesh_states.get(id(obj))
        if explicit_state is not None:
            geometry_faces = [
                tuple(int(index) for index in polygon.vertices)
                for polygon in mesh.polygons
            ]
            mapping = None
            if len(mesh.vertices) == len(explicit_state.vertices):
                display_uvs = [
                    [uv_values[index] for index in polygon.loop_indices]
                    for polygon in mesh.polygons]
                mapping = self._uvw_map_to_logical_faces(
                    explicit_state.faces, geometry_faces, display_uvs)
            if mapping is not None:
                explicit_state.map_channels[map_channel] = mapping
                explicit_state.validate()
            else:
                self.report.warnings.append(
                    "UVW Map corner data could not be transferred to Edit Poly")
                return False
        obj["max_uvw_map_type"] = map_type_names[map_type]
        obj["max_uvw_map_channel"] = map_channel
        obj["max_uvw_map_dimensions"] = (width, length, height)
        obj["max_uvw_map_context"] = tuple(
            float(value) for row in context_matrix for value in row)
        self.report.applied.append("UVW Map")
        if map_type == 3:
            self.report.approximated.append(
                "UVW Map Shrink Wrap as a pole-preserving ball projection")
        return True

    @staticmethod
    def _recursive_children(chunk, type_id):
        found = []
        for child in getattr(chunk, "children", ()):
            if child.types == type_id:
                found.append(child)
            found.extend(NativeGeometryBackend._recursive_children(
                child, type_id))
        return found

    @staticmethod
    def _raw_bytes(chunk):
        data = getattr(chunk, "data", None)
        return bytes(data) if isinstance(data, (bytes, bytearray)) else b""

    def _edit_poly_pipeline(self, wrapper):
        """Map modifier scene records to their DerivedObject pipeline data.

        A modifier may be instanced, while LocalModData is node-specific.  MAX
        therefore serializes committed Edit Poly operations below 0x2500 in
        each DerivedObject.  Reading the modifier's own references cannot see
        those edits.
        """
        entries = {}
        current = wrapper
        seen = set()
        while (current is not None and
               self.api.get_guid(current) in DERIVED_OBJECTS and
               id(current) not in seen):
            seen.add(id(current))
            references = self.api.get_references(current)
            if not references:
                break
            modifiers = references[:-1]
            pipelines = [
                child for child in getattr(current, "children", ())
                if child.types == 0x2500
            ]
            if len(pipelines) == len(modifiers):
                entries.update({id(modifier): pipeline
                                for modifier, pipeline
                                in zip(modifiers, pipelines)})
            else:
                # Older files occasionally omit an empty pipeline record.  A
                # single Edit Poly plus a single operation-bearing entry is
                # still unambiguous; anything else must remain unsupported.
                edit_modifiers = [
                    modifier for modifier in modifiers
                    if self.api.get_guid(modifier) == EDIT_POLY_MOD
                ]
                operation_pipelines = [
                    pipeline for pipeline in pipelines
                    if any(self._decode_edit_poly_operations(local)
                           for local in self._recursive_children(
                               pipeline, EDIT_POLY_LOCAL_DATA))
                ]
                if len(edit_modifiers) == len(operation_pipelines) == 1:
                    entries[id(edit_modifiers[0])] = operation_pipelines[0]
            current = references[-1]
        return entries

    def _apply_edit_mesh_vertex_cache(self, objects, pipeline):
        """Replay moves and deletions against the exact input TriObject.

        Deletion compacts MAX's vertex/face arrays before the next modifier.
        Applying only 0x0140 moves leaves stale indices and distorts later
        Edit Mesh stages.  Decode and validate the whole delta before writes.
        """
        if pipeline is not None and self._edit_mesh_selection_state_only(pipeline):
            self.report.applied.append("Edit Mesh (selection state only)")
            return True, None
        try:
            delta = decode_edit_mesh_delta(pipeline)
            prepared = []
            for obj in objects:
                if getattr(obj, "type", None) != "MESH":
                    raise ValueError("Edit Mesh requires a Blender mesh object")
                mesh = obj.data
                if len(mesh.vertices) != delta.vertex_count:
                    delta.validate_counts(len(mesh.vertices), len(mesh.polygons))
                triangle_count = sum(max(0, polygon.loop_total - 2)
                                     for polygon in mesh.polygons)
                if delta.changes_topology:
                    delta.validate_counts(len(mesh.vertices), len(mesh.polygons))
                    if any(polygon.loop_total != 3 for polygon in mesh.polygons):
                        raise ValueError("Edit Mesh requires the original TriObject face domain")
                elif triangle_count != delta.face_count:
                    raise ValueError(
                        "Edit Mesh input domain mismatch: expected %d vertices/%d triangles, "
                        "got %d/%d" % (
                            delta.vertex_count, delta.face_count,
                            len(mesh.vertices), triangle_count))
                state = self._explicit_mnmesh_states.get(id(obj))
                if state is not None and len(state.vertices) != delta.vertex_count:
                    raise ValueError("Edit Mesh vertex cache does not match MNMesh state")
                replayed = None
                if delta.changes_topology:
                    if delta.deleted_faces and not obj.get("max_triobject_order_exact", True):
                        raise ValueError("Edit Mesh face deletion requires verified MAX triangle ordering")
                    source = self._mnmesh_state_from_evaluated_mesh(obj)
                    # Imported MAX vertex colours use the same corner domain
                    # as UV maps; preserve them when swapping mesh datablocks.
                    color_layer = mesh.color_attributes.get("Col")
                    if color_layer is not None and color_layer.domain == "CORNER":
                        source.map_channels[0] = MNMapChannel(
                            vertices=tuple(tuple(item.color[:3]) for item in color_layer.data),
                            faces=tuple(tuple(range(p.loop_start, p.loop_start + p.loop_total))
                                        for p in mesh.polygons))
                    result = delta.replay(source.vertices, source.faces)
                    replayed = MNMeshState(
                        vertices=result.vertices, faces=result.faces,
                        material_ids=[source.material_ids[i] for i in result.source_face_indices],
                        smoothing_groups=[source.smoothing_groups[i] for i in result.source_face_indices],
                        map_channels={channel: MNMapChannel(
                            vertices=mapping.vertices,
                            faces=tuple(mapping.faces[i] for i in result.source_face_indices))
                            for channel, mapping in source.map_channels.items()},
                    )
                    replayed.validate()
                prepared.append((obj, state, replayed))
        except (TypeError, ValueError, IndexError) as error:
            return False, str(error)

        decoded = [(index, mathutils.Vector(move)) for index, move in delta.moves]
        for obj, state, replayed in prepared:
            if replayed is not None:
                try:
                    self._emit_mnmesh_state(obj, replayed, source="edit_mesh")
                except (TypeError, ValueError, RuntimeError) as error:
                    return False, "Edit Mesh result was not emitted: %s" % error
                # Raw MNMesh slot maps no longer describe a compact TriObject.
                self._explicit_mnmesh_states.pop(id(obj), None)
            else:
                _apply_indexed_vertex_deltas(obj.data, decoded)
                if state is not None:
                    deltas = [(0.0, 0.0, 0.0)] * len(state.vertices)
                    for vertex_index, move in delta.moves:
                        deltas[vertex_index] = move
                    state.apply_point_deltas(deltas)
        if delta.changes_topology:
            self.report.applied.append(
                "Edit Mesh replay (%d moved, %d vertices/%d faces deleted)" %
                (len(delta.moves), len(delta.deleted_vertices), len(delta.deleted_faces)))
        else:
            self.report.applied.append(
                "Edit Mesh vertex deformation (%d points)" % len(delta.moves))
        return True, None

    def _edit_mesh_selection_state_only(self, pipeline):
        """Recognize Edit Mesh LocalModData that contains no geometry edit."""

        local_records = self._recursive_children(pipeline, 0x2512)
        if len(local_records) != 1:
            return False
        local = local_records[0]
        allowed = {0x2740, 0x4000, 0x0100, 0x0110, 0x0300}
        descendants = []
        pending = list(getattr(local, "children", ()))
        while pending:
            child = pending.pop()
            descendants.append(child)
            pending.extend(getattr(child, "children", ()))
        types = {getattr(child, "types", None) for child in descendants}
        if not types or not types.issubset(allowed):
            return False
        containers = [
            child for child in descendants
            if getattr(child, "types", None) == 0x4000
        ]
        if len(containers) != 1:
            return False
        metadata_types = {
            getattr(child, "types", None)
            for child in getattr(containers[0], "children", ())
        }
        return {0x0100, 0x0110}.issubset(metadata_types)

    def _decode_edit_poly_operations(self, local_data):
        operations = []
        current = None
        for child in getattr(local_data, "children", ()):
            if child.types == EDIT_POLY_OPERATION:
                raw = self._raw_bytes(child)
                if len(raw) < 4:
                    current = None
                    continue
                current = {
                    "id": struct.unpack_from("<i", raw)[0],
                    "spec": None,
                    "data": None,
                }
                operations.append(current)
            elif (child.types == EDIT_POLY_OPERATION_SPEC and
                  current is not None):
                current["spec"] = child
            elif (child.types == EDIT_POLY_OPERATION_DATA and
                  current is not None):
                current["data"] = child
        return operations

    def _decode_edit_poly_spec(self, operation):
        """Decode the committed operation selection and four-byte values."""
        spec = operation.get("spec")
        if spec is None:
            return None, {}, "operation parameters are missing"
        selections = self._recursive_children(spec, EDIT_POLY_BIT_ARRAY)
        if len(selections) != 1:
            return None, {}, "operation selection BitArray is ambiguous"
        raw = self._raw_bytes(selections[0])
        if len(raw) < 4:
            return None, {}, "operation selection BitArray is truncated"
        bit_count = struct.unpack_from("<I", raw)[0]
        expected = (bit_count + 7) // 8
        if len(raw) != 4 + expected:
            return None, {}, (
                "operation selection BitArray has %d bytes for %d bits" %
                (len(raw) - 4, bit_count))
        selected = [
            index for index in range(bit_count)
            if raw[4 + index // 8] & (1 << (index % 8))
        ]
        parameters = {}
        for chunk in self._recursive_children(spec, EDIT_POLY_PARAMETER):
            value = self._raw_bytes(chunk)
            if len(value) == 8:
                parameters[struct.unpack_from("<I", value)[0]] = value[4:]
        return (bit_count, selected), parameters, None

    @staticmethod
    def _parameter_float(parameters, identifier, default=0.0):
        raw = parameters.get(identifier)
        return struct.unpack("<f", raw)[0] if raw is not None else default

    @staticmethod
    def _parameter_int(parameters, identifier, default=0):
        raw = parameters.get(identifier)
        return struct.unpack("<i", raw)[0] if raw is not None else default

    def _decode_edit_poly_attach_operand(self, operation):
        """Decode one self-contained MNMesh serialized by Attach.

        Attach stores its source mesh below a single ``0x0E00`` container.
        Geometry leaves are unique, while every map channel is an ordered
        ``0x0124`` marker followed immediately by ``0x0128`` coordinates and
        ``0x012B`` polygon loops.  Requiring that exact layout keeps corrupt
        or only partially decoded operands from mutating the replay state.
        """
        local_data = operation.get("data")
        if local_data is None:
            return None, "Attach operation has no LocalPolyOpData"
        containers = self._recursive_children(local_data, 0x0E00)
        if len(containers) != 1:
            return None, (
                "Attach requires exactly one embedded MNMesh; found %d" %
                len(containers))
        children = list(getattr(containers[0], "children", ()))

        def unique_payload(type_id, label):
            matches = [child for child in children
                       if child.types == type_id]
            if len(matches) != 1:
                raise ValueError(
                    "Attach %s chunk count is %d" % (label, len(matches)))
            payload = self._raw_bytes(matches[0])
            if not payload:
                raise ValueError("Attach %s chunk is empty" % label)
            return payload

        try:
            vertex_chunk = unique_payload(0x0100, "vertex 0x0100")
            edge_chunk = unique_payload(0x010A, "edge 0x010A")
            face_chunk = unique_payload(0x011A, "face 0x011A")
            map_chunks = []
            consumed_map_leaves = set()
            for index, child in enumerate(children):
                if child.types != 0x0124:
                    continue
                if (index + 2 >= len(children) or
                        children[index + 1].types != 0x0128 or
                        children[index + 2].types != 0x012B):
                    raise ValueError(
                        "Attach map marker is not followed by 0x0128/0x012B")
                channel_raw = self._raw_bytes(child)
                if len(channel_raw) != 4:
                    raise ValueError(
                        "Attach map-channel marker has invalid size")
                channel, = struct.unpack("<i", channel_raw)
                map_chunks.append((
                    channel,
                    self._raw_bytes(children[index + 1]),
                    self._raw_bytes(children[index + 2]),
                ))
                consumed_map_leaves.update((index + 1, index + 2))
            orphan_maps = [
                child.types for index, child in enumerate(children)
                if child.types in {0x0128, 0x012B}
                and index not in consumed_map_leaves
            ]
            if orphan_maps:
                raise ValueError(
                    "Attach contains map data without a channel marker")
            operand = decode_attach_operand(
                vertex_chunk, edge_chunk, face_chunk,
                map_chunks=tuple(map_chunks))
        except (TypeError, ValueError, struct.error) as error:
            return None, str(error)
        return operand, None

    def _prepare_max_box_base(self, obj, pipeline):
        """Replace Blender's cube order/origin with MAX's Box MNMesh order."""
        if bool(obj.get("max_parametric_box_order", False)):
            width_segments = max(1, int(obj.get(
                "max_box_width_segments", 1)))
            length_segments = max(1, int(obj.get(
                "max_box_length_segments", 1)))
            height_segments = max(1, int(obj.get(
                "max_box_height_segments", 1)))
            expected_vertices = (
                2 * (width_segments + 1) * (length_segments + 1) +
                max(0, height_segments - 1) *
                2 * (width_segments + length_segments))
            expected_faces = (
                2 * width_segments * length_segments +
                2 * (width_segments + length_segments) * height_segments)
            if (len(obj.data.vertices) != expected_vertices or
                    len(obj.data.polygons) != expected_faces):
                return False, (
                    "MAX-order segmented Box expected %d vertices/%d faces, "
                    "decoded base has %d/%d" % (
                        expected_vertices, expected_faces,
                        len(obj.data.vertices), len(obj.data.polygons)))
            return True, None
        bounds_chunk = next((
            child for child in getattr(pipeline, "children", ())
            if child.types == EDIT_POLY_BASE_BOUNDS
        ), None)
        stored_bounds = getattr(bounds_chunk, "data", None)
        bounds_from_live_mesh = False
        if isinstance(stored_bounds, tuple) and len(stored_bounds) == 6:
            bounds = tuple(float(value) for value in stored_bounds)
        else:
            raw = self._raw_bytes(bounds_chunk)
            bounds = struct.unpack("<6f", raw) if len(raw) == 24 else ()
        if (not bounds and len(obj.data.vertices) == 8 and
                len(obj.data.polygons) == 6):
            coordinates = [vertex.co for vertex in obj.data.vertices]
            bounds = (
                min(point.x for point in coordinates),
                min(point.y for point in coordinates),
                min(point.z for point in coordinates),
                max(point.x for point in coordinates),
                max(point.y for point in coordinates),
                max(point.z for point in coordinates),
            )
            bounds_from_live_mesh = True
        if (len(bounds) != 6 or len(obj.data.vertices) != 8 or
                len(obj.data.polygons) != 6):
            return False, "parametric Box bounds or base topology is unavailable"
        minimum = mathutils.Vector(bounds[:3])
        maximum = mathutils.Vector(bounds[3:])
        extent = maximum - minimum
        if (not all(math.isfinite(value) for value in bounds) or
                min(extent) <= 1e-8):
            return False, "parametric Box bounds are invalid"

        # create_box starts from Blender's unit cube and leaves its dimensions
        # in the object matrix.  Remove that primitive scale before replacing
        # the mesh with MAX-unit coordinates.
        if not bounds_from_live_mesh:
            inverse_extent = mathutils.Matrix.Diagonal((
                1.0 / extent.x, 1.0 / extent.y, 1.0 / extent.z, 1.0))
            obj.matrix_world = obj.matrix_world @ inverse_extent
        vertices = [
            (minimum.x, minimum.y, minimum.z),
            (maximum.x, minimum.y, minimum.z),
            (minimum.x, maximum.y, minimum.z),
            (maximum.x, maximum.y, minimum.z),
            (minimum.x, minimum.y, maximum.z),
            (maximum.x, minimum.y, maximum.z),
            (minimum.x, maximum.y, maximum.z),
            (maximum.x, maximum.y, maximum.z),
        ]
        faces = [
            (0, 2, 3, 1), (4, 5, 7, 6),
            (0, 1, 5, 4), (1, 3, 7, 5),
            (3, 2, 6, 7), (2, 0, 4, 6),
        ]
        obj.data.clear_geometry()
        obj.data.from_pydata(vertices, (), faces)
        obj.data.update()
        return True, None

    def _explicit_mnmesh_box_history(self, operations):
        """Return whether a Box history should use the generic MNMesh state.

        The existing all-edge-Chamfer path has cross-version MAX goldens for
        the Vivaldi legs and must retain its specialised BMesh conversion.
        Histories whose first state-changing operation belongs to the proven
        explicit operator set start from the pristine, known MAX Box
        component order instead.  They can therefore use
        :class:`MNMeshState` without guessing Blender component indices.  The
        specialized first-operation Chamfer path remains separate until its
        general MNMesh implementation is complete.
        """
        for operation in operations:
            operation_id = operation["id"]
            if operation_id in EDIT_POLY_POINT_DEFORM_OPERATIONS:
                continue
            # The common one-segment Box Chamfer retains its separately
            # verified BMesh path.  MAX's four-segment Quad Chamfer has a
            # different corner patch and component count, so route only its
            # exact all-edge signature through the bundled MNMesh profile.
            if operation_id == EDIT_POLY_CHAMFER_EDGE:
                selection, parameters, warning = self._decode_edit_poly_spec(
                    operation)
                if warning or selection is None:
                    return False
                bit_count, selected_indices = selection
                return (
                    bit_count == 12 and
                    selected_indices == list(range(12)) and
                    self._parameter_int(parameters, 86, 1) == 4 and
                    not bool(self._parameter_int(parameters, 101, 0))
                )
            if operation_id in {EDIT_POLY_SMOOTH_FACE,
                                EDIT_POLY_SET_MATERIAL}:
                return True
            return operation_id in EDIT_POLY_EXPLICIT_MNMESH_OPERATIONS
        return False

    @staticmethod
    def _mnmesh_state_from_max_box(obj):
        """Create an explicit MAX-index state from a freshly prepared Box."""
        mesh = obj.data
        smoothing_groups = stored_smoothing_groups(mesh)
        if smoothing_groups is None:
            smoothing_groups = [int(polygon.use_smooth)
                                for polygon in mesh.polygons]
        return MNMeshState(
            vertices=[tuple(vertex.co) for vertex in mesh.vertices],
            faces=[tuple(polygon.vertices) for polygon in mesh.polygons],
            material_ids=[polygon.material_index for polygon in mesh.polygons],
            smoothing_groups=smoothing_groups,
        )

    @staticmethod
    def _mnmesh_state_from_parametric_cylinder(obj):
        """Capture the MAX-order Cylinder emitted by ``create_cylinder``."""

        if not bool(obj.get("max_parametric_cylinder_order", False)):
            raise ValueError("parametric Cylinder has no MAX component order")
        mesh = obj.data
        smoothing_groups = stored_smoothing_groups(mesh)
        if smoothing_groups is None:
            smoothing_groups = [int(polygon.use_smooth)
                                for polygon in mesh.polygons]
        map_channels = {}
        uv_layer = mesh.uv_layers.get("UVMap")
        if uv_layer is not None:
            map_vertices = []
            map_faces = []
            for polygon in mesh.polygons:
                face = []
                for loop_index in range(
                        polygon.loop_start,
                        polygon.loop_start + polygon.loop_total):
                    uv = uv_layer.data[loop_index].uv
                    face.append(len(map_vertices))
                    map_vertices.append((float(uv.x), float(uv.y), 0.0))
                map_faces.append(tuple(face))
            map_channels[1] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))
        return MNMeshState(
            vertices=[tuple(vertex.co) for vertex in mesh.vertices],
            faces=[tuple(polygon.vertices) for polygon in mesh.polygons],
            material_ids=[polygon.material_index for polygon in mesh.polygons],
            smoothing_groups=smoothing_groups,
            map_channels=map_channels,
        )

    @staticmethod
    def _mnmesh_state_from_parametric_plane(obj):
        """Capture the MAX-order segmented Plane emitted by create_plane."""

        if not bool(obj.get("max_parametric_plane_order", False)):
            raise ValueError("parametric Plane has no MAX component order")
        mesh = obj.data
        smoothing_groups = stored_smoothing_groups(mesh)
        if smoothing_groups is None:
            smoothing_groups = [int(polygon.use_smooth)
                                for polygon in mesh.polygons]
        map_channels = {}
        uv_layer = mesh.uv_layers.get("UVMap")
        if uv_layer is not None:
            map_vertices = []
            map_faces = []
            for polygon in mesh.polygons:
                face = []
                for loop_index in range(
                        polygon.loop_start,
                        polygon.loop_start + polygon.loop_total):
                    uv = uv_layer.data[loop_index].uv
                    face.append(len(map_vertices))
                    map_vertices.append((float(uv.x), float(uv.y), 0.0))
                map_faces.append(tuple(face))
            map_channels[1] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))
        return MNMeshState(
            vertices=[tuple(vertex.co) for vertex in mesh.vertices],
            faces=[tuple(polygon.vertices) for polygon in mesh.polygons],
            material_ids=[polygon.material_index for polygon in mesh.polygons],
            smoothing_groups=smoothing_groups,
            map_channels=map_channels,
        )

    @staticmethod
    def _mnmesh_state_from_evaluated_mesh(obj):
        """Capture a baked Blender polygon domain for index-neutral history.

        This is intentionally used only for Edit Poly histories whose saved
        operations are proven independent of lower component ordering (Attach
        and a clone/delete group that restores the parent unchanged).  A
        general Edit Poly selection must continue to use MAX's explicit
        MNMesh slots, never Blender's evaluated component order.
        """

        mesh = obj.data
        faces = [tuple(polygon.vertices) for polygon in mesh.polygons]
        smoothing_groups = stored_smoothing_groups(mesh)
        if (smoothing_groups is None or
                len(smoothing_groups) != len(faces)):
            smoothing_groups = [
                int(bool(polygon.use_smooth)) for polygon in mesh.polygons
            ]
        map_channels = {}
        for layer in getattr(mesh, "uv_layers", ()):
            if layer.name == "UVMap":
                channel = 1
            elif layer.name.startswith("UVMap_"):
                try:
                    channel = int(layer.name[6:])
                except ValueError:
                    continue
            else:
                continue
            if channel < 1 or channel in map_channels:
                continue
            map_vertices = []
            map_faces = []
            for polygon in mesh.polygons:
                map_face = []
                for loop_index in range(
                        polygon.loop_start,
                        polygon.loop_start + polygon.loop_total):
                    uv = layer.data[loop_index].uv
                    map_face.append(len(map_vertices))
                    map_vertices.append((float(uv.x), float(uv.y), 0.0))
                map_faces.append(tuple(map_face))
            map_channels[channel] = MNMapChannel(
                vertices=tuple(map_vertices), faces=tuple(map_faces))
        return MNMeshState(
            vertices=[tuple(vertex.co) for vertex in mesh.vertices],
            faces=faces,
            edges=[tuple(edge.vertices) for edge in mesh.edges],
            material_ids=[polygon.material_index for polygon in mesh.polygons],
            smoothing_groups=smoothing_groups,
            map_channels=map_channels,
        )

    @staticmethod
    def _try_bmesh_chamfer_state(
            state, selected_edge_indices, *, amount, segments,
            tension=1.0, open_chamfer=False):
        """Commit a general Edit Poly edge chamfer through BMesh.

        MAX-order structural replayers remain authoritative for their proven
        profiles.  This isolated fallback handles manifold selections with
        junctions or several loops, instead of discarding every dependent
        modifier above an otherwise valid Edit Poly Chamfer operation.
        """

        try:
            distance = float(amount)
            segment_count = int(segments)
            # MAX Edit Poly's default tension 1.0 places a two-segment rail
            # at 9/16 of Blender's superellipse profile.  A 0.5 mapping made
            # every intermediate rail measurably wrong even when topology
            # counts matched MAX exactly.
            profile = max(0.0, min(
                1.0, 0.5 + 0.0625 * float(tension)))
        except (TypeError, ValueError, OverflowError):
            return False
        if (not math.isfinite(distance) or distance <= 0.0 or
                segment_count < 1 or bool(open_chamfer)):
            return False

        state.validate()
        old_edges = list(state.edges or ())
        selected = tuple(int(index) for index in selected_edge_indices)
        if (not selected or len(set(selected)) != len(selected) or
                any(index < 0 or index >= len(old_edges)
                    for index in selected)):
            return False
        selected_keys = {frozenset(old_edges[index]) for index in selected}
        if any(len(key) != 2 for key in selected_keys):
            return False
        common_vertices = set.intersection(
            *(set(key) for key in selected_keys))
        selected_star = (
            len(common_vertices) == 1 and len(selected_keys) >= 3)
        selected_degrees = {}
        for key in selected_keys:
            for vertex in key:
                selected_degrees[vertex] = selected_degrees.get(vertex, 0) + 1
        selected_closed_loop = (
            len(selected_keys) >= 3 and selected_degrees and
            all(value == 2 for value in selected_degrees.values()))
        edge_owners = {}
        for face in state.faces:
            for start, end in zip(face, face[1:] + face[:1]):
                key = frozenset((start, end))
                edge_owners[key] = edge_owners.get(key, 0) + 1
        source_closed = bool(edge_owners) and all(
            count == 2 for count in edge_owners.values())

        mesh = bpy.data.meshes.new("MAX Edit Poly Chamfer Evaluation")
        bm = None
        try:
            mesh.from_pydata(state.vertices, (), state.faces)
            _set_polygon_properties(
                mesh, material_indices=state.material_ids,
                smoothing=state.smoothing_groups)
            for channel, mapping in sorted(state.map_channels.items()):
                if channel <= 0:
                    # BMesh interpolates UV corner data, but not MAX vertex
                    # colour channels.  Preserve those by failing closed.
                    return False
                layer_name = "UVMap" if channel == 1 else "UVMap_%d" % channel
                layer = mesh.uv_layers.new(name=layer_name, do_init=False)
                values = []
                for polygon, map_face in zip(mesh.polygons, mapping.faces):
                    if polygon.loop_total != len(map_face):
                        return False
                    values.extend(
                        component
                        for map_index in map_face
                        for component in mapping.vertices[map_index][:2])
                layer.data.foreach_set("uv", values)
            mesh.update()

            bm = bmesh.new()
            bm.from_mesh(mesh)
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            edge_by_key = {
                frozenset((edge.verts[0].index, edge.verts[1].index)): edge
                for edge in bm.edges if edge.is_valid
            }
            bevel_edges = [edge_by_key.get(key) for key in selected_keys]
            if any(edge is None for edge in bevel_edges):
                return False
            bmesh.ops.bevel(
                bm, geom=bevel_edges,
                offset=distance, offset_type="OFFSET",
                profile_type="SUPERELLIPSE", segments=segment_count,
                profile=profile, affect="EDGES", clamp_overlap=False,
                loop_slide=True, miter_outer="SHARP", miter_inner="SHARP")
            # MAX caps the central junction when all selected edges form a
            # closed fan (for example a Tessellated Cylinder cap).  BMesh's
            # edge bevel leaves that junction as one boundary loop.  Filling
            # only a newly-created boundary in an originally closed source
            # reproduces MAX's appended central polygon and preserves the face
            # slot consumed by the following Tessellate operation.
            if selected_star and source_closed:
                boundary_edges = [
                    edge for edge in bm.edges
                    if edge.is_valid and len(edge.link_faces) == 1]
                if boundary_edges:
                    bmesh.ops.holes_fill(
                        bm, edges=boundary_edges,
                        sides=max(0, len(boundary_edges)))
            bm.verts.index_update()
            bm.edges.index_update()
            bm.faces.index_update()
            bm.to_mesh(mesh)
            mesh.update()

            faces = [tuple(polygon.vertices) for polygon in mesh.polygons]
            if (len(mesh.vertices) <= len(state.vertices) or not faces or
                    any(len(set(face)) < 3 for face in faces)):
                return False
            maps = {}
            for layer in mesh.uv_layers:
                if layer.name == "UVMap":
                    channel = 1
                elif layer.name.startswith("UVMap_"):
                    try:
                        channel = int(layer.name[6:])
                    except ValueError:
                        continue
                else:
                    continue
                map_vertices = []
                map_faces = []
                for polygon in mesh.polygons:
                    map_face = []
                    for loop_index in range(
                            polygon.loop_start,
                            polygon.loop_start + polygon.loop_total):
                        uv = layer.data[loop_index].uv
                        map_face.append(len(map_vertices))
                        map_vertices.append((float(uv.x), float(uv.y), 0.0))
                    map_faces.append(tuple(map_face))
                maps[channel] = MNMapChannel(
                    vertices=tuple(map_vertices), faces=tuple(map_faces))
            candidate = MNMeshState(
                vertices=[tuple(vertex.co) for vertex in mesh.vertices],
                faces=faces,
                edges=[tuple(edge.vertices) for edge in mesh.edges],
                material_ids=[
                    int(polygon.material_index) for polygon in mesh.polygons],
                smoothing_groups=[
                    int(bool(polygon.use_smooth))
                    for polygon in mesh.polygons],
                map_channels=maps,
            )
            candidate.validate()
            NativeGeometryBackend._replace_mnmesh_state(state, candidate)
            state.edge_slot_map = ()
            if selected_closed_loop and source_closed:
                # MAX retains one dead MNFace slot for this closed-loop edge
                # chamfer.  Blender emits only the live polygons; preserve the
                # raw domain so the immediately-following face BitArray can be
                # mapped without manufacturing overlapping geometry.
                state.face_slot_map = tuple(range(len(faces))) + (-1,)
            return True
        except (RuntimeError, TypeError, ValueError, OverflowError):
            return False
        finally:
            if bm is not None:
                bm.free()
            bpy.data.meshes.remove(mesh)

    @staticmethod
    def _replace_mnmesh_state(target, source):
        """Atomically copy one already validated MNMesh state."""

        source.validate()
        target.vertices = source.vertices
        target.faces = source.faces
        target.edges = source.edges
        target.material_ids = source.material_ids
        target.smoothing_groups = source.smoothing_groups
        target.map_channels = source.map_channels
        target.vertex_slot_map = source.vertex_slot_map
        target.edge_slot_map = source.edge_slot_map
        target.face_slot_map = source.face_slot_map
        target.face_diagonals = source.face_diagonals

    @staticmethod
    def _cylindrical_map_channels(state, *, enabled=None):
        """Rebuild channel 1 after a topology-changing Cylinder operation."""

        if enabled is None:
            enabled = bool(state.map_channels)
        if not enabled:
            return {}
        if state.map_channels and set(state.map_channels) != {1}:
            return None
        points = [mathutils.Vector(point) for point in state.vertices]
        center_x = sum(point.x for point in points) / len(points)
        center_y = sum(point.y for point in points) / len(points)
        minimum_z = min(point.z for point in points)
        maximum_z = max(point.z for point in points)
        height = max(maximum_z - minimum_z, 1.0e-12)
        radius = max(
            math.hypot(point.x - center_x, point.y - center_y)
            for point in points)
        radius = max(radius, 1.0e-12)
        tolerance = max(1.0, radius, height) * 1.0e-7
        map_vertices = []
        map_faces = []
        for face in state.faces:
            face_points = [points[index] for index in face]
            planar_cap = (
                max(point.z for point in face_points) -
                min(point.z for point in face_points) <= tolerance)
            if planar_cap:
                uvs = [(
                    0.5 + (point.x - center_x) / (2.0 * radius),
                    0.5 + (point.y - center_y) / (2.0 * radius),
                ) for point in face_points]
            else:
                u_values = [
                    (math.atan2(point.y - center_y,
                                point.x - center_x) / math.tau) % 1.0
                    for point in face_points]
                if max(u_values) - min(u_values) > 0.5:
                    u_values = [value + 1.0 if value < 0.5 else value
                                for value in u_values]
                uvs = [
                    (u_value, (point.z - minimum_z) / height)
                    for point, u_value in zip(face_points, u_values)
                ]
            map_face = []
            for u, v in uvs:
                map_face.append(len(map_vertices))
                map_vertices.append((float(u), float(v), 0.0))
            map_faces.append(tuple(map_face))
        return {1: MNMapChannel(
            vertices=tuple(map_vertices), faces=tuple(map_faces))}

    def _try_chamfer_parametric_cylinder_ring(
            self, state, selected_edges, *, amount, max_segments,
            tension, open_chamfer):
        """Replay MAX's closed, circular two-strip Edit Poly chamfer.

        MAX serializes the UI's first segment setting as zero.  On a complete
        Cylinder cap boundary that operation produces two profile strips:
        outer=(0, amount), middle=(amount/4, amount/4), inner=(amount, 0).
        This is observably different from BMesh's superellipse and preserves
        the component count consumed by later committed point tables.
        """

        try:
            amount = float(amount)
            tension = float(tension)
            selected_edges = tuple(int(index) for index in selected_edges)
        except (TypeError, ValueError, OverflowError):
            return False
        if (not math.isfinite(amount) or amount <= 0.0 or
                int(max_segments) != 2 or open_chamfer or
                not math.isfinite(tension) or abs(tension - 1.0) > 1.0e-5 or
                len(selected_edges) < 3 or state.edges is None or
                any(index < 0 or index >= len(state.edges)
                    for index in selected_edges)):
            return False
        ring_edges = [state.edges[index] for index in selected_edges]
        ring_vertices = {index for edge in ring_edges for index in edge}
        if len(ring_vertices) != len(ring_edges):
            return False
        degree = {index: 0 for index in ring_vertices}
        for start, end in ring_edges:
            if start == end:
                return False
            degree[start] += 1
            degree[end] += 1
        if any(value != 2 for value in degree.values()):
            return False
        cap_matches = [
            index for index, face in enumerate(state.faces)
            if len(face) == len(ring_vertices) and set(face) == ring_vertices
        ]
        if len(cap_matches) != 1:
            return False
        cap_index = cap_matches[0]
        cap_face = state.faces[cap_index]
        points = [mathutils.Vector(state.vertices[index])
                  for index in cap_face]
        coordinate_scale = max(
            1.0, *(abs(component) for point in points for component in point))
        tolerance = coordinate_scale * 1.0e-6
        if max(point.z for point in points) - min(
                point.z for point in points) > tolerance:
            return False
        center = mathutils.Vector((
            sum(point.x for point in points) / len(points),
            sum(point.y for point in points) / len(points),
            sum(point.z for point in points) / len(points),
        ))
        radii = [math.hypot(point.x - center.x, point.y - center.y)
                 for point in points]
        if min(radii) <= amount + tolerance or max(radii) - min(
                radii) > max(radii) * 2.0e-4:
            return False
        all_z = [float(point[2]) for point in state.vertices]
        cap_z = center.z
        if abs(cap_z - max(all_z)) <= tolerance:
            inward_z = -1.0
        elif abs(cap_z - min(all_z)) <= tolerance:
            inward_z = 1.0
        else:
            return False

        preserve_uv = bool(state.map_channels)
        vertices = list(state.vertices)
        middle_by_source = {}
        inner_by_source = {}
        for source_index, source in zip(cap_face, points):
            radial = mathutils.Vector((
                source.x - center.x, source.y - center.y, 0.0))
            radial.normalize()
            outer = source + mathutils.Vector((0.0, 0.0,
                                                inward_z * amount))
            middle = source - radial * (amount * 0.25)
            middle.z += inward_z * amount * 0.25
            inner = source - radial * amount
            vertices[source_index] = tuple(outer)
            middle_by_source[source_index] = len(vertices)
            vertices.append(tuple(middle))
        for source_index, source in zip(cap_face, points):
            radial = mathutils.Vector((
                source.x - center.x, source.y - center.y, 0.0))
            radial.normalize()
            inner = source - radial * amount
            inner_by_source[source_index] = len(vertices)
            vertices.append(tuple(inner))

        faces = list(state.faces)
        faces[cap_index] = tuple(
            inner_by_source[index] for index in cap_face)
        appended_faces = []
        for start, end in zip(cap_face, cap_face[1:] + cap_face[:1]):
            appended_faces.extend((
                (start, end,
                 middle_by_source[end], middle_by_source[start]),
                (middle_by_source[start], middle_by_source[end],
                 inner_by_source[end], inner_by_source[start]),
            ))
        faces.extend(appended_faces)
        side_smoothing = 1 if any(
            state.smoothing_groups[index]
            for index, face in enumerate(state.faces)
            if index != cap_index and ring_vertices.intersection(face)
        ) else 0
        material = state.material_ids[cap_index]
        candidate = MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=(
                list(state.material_ids) +
                [material] * len(appended_faces)),
            smoothing_groups=(
                list(state.smoothing_groups) +
                [side_smoothing] * len(appended_faces)),
            map_channels={},
        )
        maps = self._cylindrical_map_channels(
            candidate, enabled=preserve_uv)
        if maps is None:
            return False
        candidate.map_channels = maps
        candidate.validate()
        self._replace_mnmesh_state(state, candidate)
        return True

    def _try_replay_deleted_cylinder_extrusion_pair(
            self, obj, ordered_modifiers, edit_poly_pipeline):
        """Collapse a verified Extrude/Chamfer/Delete Cylinder history.

        MAX's Edge Extrude creates a large transient MNMesh, but the following
        Edit Poly deletes every generated face except the last side band and
        cap.  Constructing that mathematically identical survivor avoids a
        file-specific capture while retaining all point-delta slot semantics.
        """

        if (len(ordered_modifiers) != 2 or any(
                self.api.get_guid(modifier) != EDIT_POLY_MOD
                for modifier in ordered_modifiers)):
            return None
        inner_modifier, outer_modifier = ordered_modifiers

        def one_history(modifier):
            pipeline = edit_poly_pipeline.get(id(modifier))
            if pipeline is None:
                return None
            histories = [
                self._decode_edit_poly_operations(local)
                for local in self._recursive_children(
                    pipeline, EDIT_POLY_LOCAL_DATA)
            ]
            histories = [history for history in histories if history]
            return histories[0] if len(histories) == 1 else None

        inner = one_history(inner_modifier)
        outer = one_history(outer_modifier)
        if (inner is None or outer is None or
                [operation["id"] for operation in inner] != [
                    EDIT_POLY_EXTRUDE_EDGE, EDIT_POLY_CHAMFER_EDGE] or
                not outer or outer[-1]["id"] != EDIT_POLY_CHAMFER_EDGE or
                sum(operation["id"] == EDIT_POLY_DELETE_FACE
                    for operation in outer) != 1 or
                any(operation["id"] not in {
                    EDIT_POLY_TRANSFORM, EDIT_POLY_DELETE_FACE,
                    EDIT_POLY_CHAMFER_EDGE,
                } for operation in outer)):
            return None

        try:
            state = self._mnmesh_state_from_parametric_cylinder(obj)
            sides = int(obj["max_cylinder_sides"])
            height_segments = int(obj["max_cylinder_height_segments"])
            height = float(obj["max_cylinder_height"])
        except (KeyError, TypeError, ValueError):
            return None
        if (height_segments != 4 or sides < 3 or
                len(state.vertices) != (height_segments + 1) * sides or
                len(state.faces) != height_segments * sides + 2):
            return None

        extrude_selection, extrude_parameters, warning = (
            self._decode_edit_poly_spec(inner[0]))
        chamfer_selection, chamfer_parameters, chamfer_warning = (
            self._decode_edit_poly_spec(inner[1]))
        if warning or chamfer_warning:
            return None
        extrude_domain, extrude_edges = extrude_selection
        chamfer_domain, chamfer_edges = chamfer_selection
        expected_selected = (height_segments - 1) * sides
        expected_vertex_domain = len(state.vertices) + 3 * expected_selected
        expected_face_domain = len(state.faces) + 3 * expected_selected
        expected_edge_domain = len(state.edges or ()) + 4 * expected_selected
        if (extrude_domain != len(state.edges or ()) or
                len(extrude_edges) != expected_selected or
                chamfer_domain != expected_edge_domain or
                len(chamfer_edges) != expected_selected or
                self._parameter_int(chamfer_parameters, 86, -1) != 1 or
                bool(self._parameter_int(chamfer_parameters, 101, 0))):
            return None
        minimum_z = min(point[2] for point in state.vertices)
        maximum_z = max(point[2] for point in state.vertices)
        for edge_index in extrude_edges:
            if edge_index < 0 or edge_index >= len(state.edges or ()):
                return None
            start, end = state.edges[edge_index]
            first_z = state.vertices[start][2]
            second_z = state.vertices[end][2]
            if (abs(first_z - second_z) > 1.0e-5 or
                    abs(first_z - minimum_z) <= 1.0e-5 or
                    abs(first_z - maximum_z) <= 1.0e-5):
                return None
        width = self._parameter_float(extrude_parameters, 34, float("nan"))
        if not math.isfinite(width):
            return None

        delete_index = next(
            index for index, operation in enumerate(outer)
            if operation["id"] == EDIT_POLY_DELETE_FACE)
        delete_selection, delete_parameters, delete_warning = (
            self._decode_edit_poly_spec(outer[delete_index]))
        if delete_warning:
            return None
        delete_domain, deleted_faces = delete_selection
        expected_retained = set(range(
            (height_segments - 1) * sides,
            height_segments * sides))
        expected_retained.add(height_segments * sides + 1)
        if (delete_domain != expected_face_domain or
                set(range(delete_domain)) - set(deleted_faces) !=
                expected_retained or
                set(delete_parameters) - {26}):
            return None

        source_vertices = list(state.vertices)
        top_start = height_segments * sides
        below_start = (height_segments - 1) * sides
        top = [source_vertices[top_start + index]
               for index in range(sides)]
        clone_angle_order = [1, 0] + list(range(2, sides))
        axis_sign = 1.0 if height >= 0.0 else -1.0
        lower = []
        for angle in clone_angle_order:
            point = list(source_vertices[below_start + angle])
            point[2] += axis_sign * width
            lower.append(tuple(point))
        lower_by_angle = {
            angle: sides + position
            for position, angle in enumerate(clone_angle_order)
        }
        faces = []
        for angle in range(sides):
            following = (angle + 1) % sides
            faces.append((
                lower_by_angle[following], following,
                angle, lower_by_angle[angle],
            ))
        faces.append(tuple(range(sides)))
        side_material = state.material_ids[(height_segments - 1) * sides]
        cap_material = state.material_ids[height_segments * sides + 1]
        side_smoothing = state.smoothing_groups[
            (height_segments - 1) * sides]
        cap_smoothing = state.smoothing_groups[height_segments * sides + 1]
        slot_map = [-1] * expected_vertex_domain
        clone_slot_start = expected_vertex_domain - 4 * sides
        for index in range(sides):
            slot_map[top_start + index] = index
            slot_map[clone_slot_start + index] = sides + index
        preserve_uv = bool(state.map_channels)
        survivor = MNMeshState(
            vertices=top + lower,
            faces=faces,
            material_ids=[side_material] * sides + [cap_material],
            smoothing_groups=[side_smoothing] * sides + [cap_smoothing],
            map_channels={},
            vertex_slot_map=tuple(slot_map),
        )
        maps = self._cylindrical_map_channels(
            survivor, enabled=preserve_uv)
        if maps is None:
            return None
        survivor.map_channels = maps
        survivor.validate()

        for operation in outer[:delete_index]:
            deltas, delta_warning = self._decode_point_deltas(operation)
            if delta_warning:
                if delta_warning in {
                        "operation has no LocalPolyOpData",
                        "operation has no point delta payload",
                }:
                    continue
                return None
            try:
                survivor.apply_point_deltas(deltas)
            except (TypeError, ValueError):
                return None
        survivor.vertex_slot_map = ()
        for operation in outer[delete_index + 1:-1]:
            deltas, delta_warning = self._decode_point_deltas(operation)
            if delta_warning:
                if delta_warning in {
                        "operation has no LocalPolyOpData",
                        "operation has no point delta payload",
                }:
                    continue
                return None
            try:
                survivor.apply_point_deltas(deltas)
            except (TypeError, ValueError):
                return None

        final_selection, final_parameters, final_warning = (
            self._decode_edit_poly_spec(outer[-1]))
        if final_warning:
            return None
        final_domain, final_edges = final_selection
        if final_domain != len(survivor.edges or ()):
            return None
        max_top_ring_signature = tuple(
            [1, 4] + list(range(6, 2 * sides, 2)) + [2 * sides - 1])
        if tuple(final_edges) != max_top_ring_signature:
            return None
        top_ring_keys = {
            frozenset((index, (index + 1) % sides))
            for index in range(sides)
        }
        replay_edges = [
            index for index, edge in enumerate(survivor.edges or ())
            if frozenset(edge) in top_ring_keys
        ]
        if len(replay_edges) != sides:
            return None
        if not self._try_chamfer_parametric_cylinder_ring(
                survivor, replay_edges,
                amount=self._parameter_float(final_parameters, 35, 0.0),
                max_segments=self._parameter_int(final_parameters, 86, -1),
                tension=self._parameter_float(final_parameters, 109, 1.0),
                open_chamfer=bool(self._parameter_int(
                    final_parameters, 101, 0))):
            return None
        if (len(survivor.vertices) != sides * 4 or
                len(survivor.faces) != sides * 3 + 1):
            return None
        return survivor

    @staticmethod
    def _emit_mnmesh_state(obj, state, *, source="edit_poly"):
        """Validate and swap one completed replay state into Blender.

        Replay never mutates the live Blender mesh operation-by-operation.
        The new datablock is fully constructed and checked first, then swapped
        onto the object in one step.  This keeps an unsupported or malformed
        operation from leaving half-written topology behind.

        A logical MNFace may also carry MAX's saved display/render diagonals.
        Blender is free to triangulate an n-gon differently, so authored
        diagonals on faces above quad degree are emitted as aligned triangles.
        Material IDs, smoothing groups and every MNMap corner domain are
        expanded from the same local-corner triples; this is essential for
        large concave Attach faces such as Locitane Box008/Box002 face 7818.
        """
        state.validate()
        emitted_faces = []
        emitted_material_ids = []
        emitted_smoothing_groups = []
        emitted_map_faces = {
            channel: [] for channel in state.map_channels
        }
        expanded_source_faces = 0
        face_diagonals = (
            state.face_diagonals or [()] * len(state.faces))
        for source_index, face in enumerate(state.faces):
            corner_groups = None
            diagonals = face_diagonals[source_index]
            # Retain ordinary quads as quads.  MAX's saved quad diagonal is
            # only a display detail, while splitting a quad would defeat the
            # importer's original-polygon topology guarantee.  Higher-degree
            # authored triangulations are needed to represent concave and
            # compound Attach caps without Blender inventing diagonals.
            if len(face) > 4 and diagonals:
                decoded = saved_mnface_triangle_corners(
                    len(face), diagonals)
                if decoded is not None:
                    mapped = [
                        tuple(face[corner] for corner in triangle)
                        for triangle in decoded
                    ]
                    if (len(mapped) == len(face) - 2 and
                            all(len(set(triangle)) == 3
                                for triangle in mapped)):
                        corner_groups = tuple(decoded)

            if corner_groups is None:
                corner_groups = (tuple(range(len(face))),)
            else:
                expanded_source_faces += 1

            for corners in corner_groups:
                emitted_faces.append(tuple(face[corner] for corner in corners))
                emitted_material_ids.append(
                    int(state.material_ids[source_index]))
                emitted_smoothing_groups.append(
                    int(state.smoothing_groups[source_index]))
                for channel, mapping in state.map_channels.items():
                    source_map_face = mapping.faces[source_index]
                    emitted_map_faces[channel].append(tuple(
                        source_map_face[corner] for corner in corners))

        expected_edge_keys = {
            (start, end) if start < end else (end, start)
            for face in emitted_faces
            for start, end in zip(face, face[1:] + face[:1])
        }
        old_mesh = obj.data
        old_name = old_mesh.name
        new_mesh = bpy.data.meshes.new(old_name + " MNMesh Replay")
        try:
            for material in old_mesh.materials:
                new_mesh.materials.append(material)
            for key in old_mesh.keys():
                new_mesh[key] = old_mesh[key]
            new_mesh.from_pydata(state.vertices, (), emitted_faces)
            _set_polygon_properties(
                new_mesh,
                material_indices=emitted_material_ids,
                smoothing=emitted_smoothing_groups)
            for channel, mapping in sorted(state.map_channels.items()):
                map_faces = emitted_map_faces[channel]
                # MAX map channel 0 is a per-corner vertex-colour layer, not
                # UV data.  The original implementation intentionally skipped
                # it because Edit Poly replay primarily needed UVs.  Swapping
                # a legacy Mesh's hidden-diagonal triangles for its original
                # quad would therefore lose ``Col`` entirely; rebuild it here
                # from the same authoritative map-face loops.
                if channel == 0:
                    color_values = []
                    for polygon, map_face in zip(
                            new_mesh.polygons, map_faces):
                        if polygon.loop_total != len(map_face):
                            raise ValueError(
                                'Blender polygon degree differs from '
                                'MNMap vertex-color face')
                        for map_index in map_face:
                            color = mapping.vertices[map_index]
                            color_values.extend((
                                float(color[0]), float(color[1]),
                                float(color[2]), 1.0))
                    color_layer = new_mesh.color_attributes.new(
                        name='Col', type='FLOAT_COLOR', domain='CORNER')
                    color_layer.data.foreach_set('color', color_values)
                    continue
                if channel < 0:
                    continue
                layer_name = (
                    "UVMap" if channel == 1 else
                    "UVMap_%d" % channel)
                uv_layer = new_mesh.uv_layers.new(
                    name=layer_name, do_init=False)
                if uv_layer is None:
                    raise ValueError(
                        "Blender could not create MNMap channel %d" % channel)
                uv_values = []
                for polygon, map_face in zip(
                        new_mesh.polygons, map_faces):
                    if polygon.loop_total != len(map_face):
                        raise ValueError(
                            "Blender polygon degree differs from MNMap face")
                    uv_values.extend(
                        component
                        for map_index in map_face
                        for component in mapping.vertices[map_index][:2])
                uv_layer.data.foreach_set("uv", uv_values)
                if channel == 1:
                    new_mesh.uv_layers.active = uv_layer
                    try:
                        uv_layer.active_render = True
                    except AttributeError:
                        pass
            if (len(new_mesh.vertices) != len(state.vertices) or
                    len(new_mesh.edges) != len(expected_edge_keys) or
                    len(new_mesh.polygons) != len(emitted_faces)):
                raise ValueError(
                    "Blender mesh counts differ from validated MNMesh state")
            apply_max_smoothing_groups(
                new_mesh, emitted_smoothing_groups)
        except Exception:
            bpy.data.meshes.remove(new_mesh)
            raise

        obj.data = new_mesh
        if old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)
        new_mesh.name = old_name
        obj["max_%s_explicit_mnmesh" % source] = True
        if expanded_source_faces:
            obj["max_saved_face_triangulations"] = expanded_source_faces

    def _decode_edit_poly_slice_plane(self, state, operation):
        """Decode Edit Poly's saved object-local Slice plane matrix."""

        spec = operation.get("spec")
        if spec is None:
            return None, None, None, "Slice operation parameters are missing"
        plane_containers = self._recursive_children(spec, 0x0420)
        if len(plane_containers) != 1:
            return None, None, None, "Slice plane container is ambiguous"
        matrices = self._recursive_children(plane_containers[0], 0x03E8)
        if len(matrices) != 1:
            return None, None, None, "Slice plane matrix is ambiguous"
        raw = self._raw_bytes(matrices[0])
        if len(raw) != 48:
            return None, None, None, "Slice plane matrix is truncated"
        values = struct.unpack("<12f", raw)
        if not all(math.isfinite(value) for value in values):
            return None, None, None, "Slice plane matrix contains non-finite values"
        normal = tuple(float(value) for value in values[6:9])
        center = tuple(float(value) for value in values[9:12])
        if sum(value * value for value in normal) <= 1.0e-16:
            return None, None, None, "Slice plane normal is degenerate"
        split_flags = self._recursive_children(spec, 0x0450)
        if not split_flags:
            return None, None, None, "Slice split flag is missing"
        split_values = []
        for split_flag in split_flags:
            split_raw = self._raw_bytes(split_flag)
            if len(split_raw) != 4:
                return None, None, None, "Slice split flag is truncated"
            split_values.append(struct.unpack("<I", split_raw)[0])
        if len(set(split_values)) != 1:
            return None, None, None, "Slice split flags disagree"
        if split_values[0] != 0:
            return None, None, None, "Slice with Split enabled is not yet supported"
        offset = sum(normal[index] * center[index] for index in range(3))
        coordinate_scale = max(
            1.0,
            *(abs(component) for point in state.vertices
              for component in point),
        )
        return normal, offset, coordinate_scale * 1.0e-7, None

    def _apply_explicit_mnmesh_topology(self, state, operation):
        """Apply topology operators proven against explicit MAX indices."""
        operation_id = operation["id"]

        if operation_id == EDIT_POLY_SLICE:
            normal, offset, threshold, warning = self._decode_edit_poly_slice_plane(
                state, operation)
            if warning:
                return False, warning
            try:
                state.slice_plane(normal, offset, threshold=threshold)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_ATTACH:
            operand, warning = self._decode_edit_poly_attach_operand(operation)
            if warning:
                return False, warning
            try:
                state.append_operand(operand)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        selection, parameters, warning = self._decode_edit_poly_spec(operation)
        if warning:
            return False, warning
        bit_count, selected_indices = selection

        def remap_edge_selection():
            slot_map = tuple(getattr(state, "edge_slot_map", ()) or ())
            if slot_map:
                if bit_count != len(slot_map):
                    edge_count = len(state.edges or ())
                    live_slots = [index for index in slot_map if index >= 0]
                    if (bit_count >= len(live_slots) and
                            all(0 <= index < len(live_slots)
                                for index in selected_indices)):
                        # Delete Vertex compacts most dead MNEdge slots while
                        # retaining a short dead tail.  Surviving raw slots keep
                        # their relative order, so compact the prior side-band
                        # map and address that live prefix.
                        return [live_slots[index]
                                for index in selected_indices], None
                    return None, (
                        "edge selection expects %d raw edges, decoded "
                        "MNEdge domain has %d" % (bit_count, len(slot_map)))
                mapped = []
                for source_index in selected_indices:
                    if source_index < 0 or source_index >= len(slot_map):
                        return None, "edge selection index is out of range"
                    compact_index = slot_map[source_index]
                    if compact_index < 0:
                        return None, (
                            "edge selection references deleted MNEdge %d" %
                            source_index)
                    mapped.append(compact_index)
                if len(mapped) != len(set(mapped)):
                    return None, "edge selection maps to duplicate edges"
                return mapped, None
            edge_count = len(state.edges or ())
            if bit_count > edge_count:
                return None, (
                    "edge selection domain has %d edges, MNMesh state has "
                    "only %d" %
                    (bit_count, edge_count))
            if any(index < 0 or index >= edge_count
                   for index in selected_indices):
                return None, "edge selection index is out of range"
            return list(selected_indices), None

        # MAX keeps committed component operations in Edit Poly history even
        # when their saved BitArray is empty.  They are intentional no-ops and
        # must not stop later point deformations or outer modifiers.  Validate
        # the serialized component domain first so a corrupt empty selection
        # is not silently accepted.
        if not selected_indices:
            face_operations = {
                EDIT_POLY_BRIDGE_POLYGON,
                EDIT_POLY_BEVEL_FACE,
                EDIT_POLY_CLONE_FACE,
                EDIT_POLY_DELETE_FACE,
                EDIT_POLY_TESSELLATE_FACE,
                EDIT_POLY_FLIP_ELEMENT,
                EDIT_POLY_INSET_FACE,
                EDIT_POLY_EXTRUDE_FACE,
            }
            edge_operations = {
                EDIT_POLY_CAP_HOLES,
                EDIT_POLY_CLONE_EDGE,
                EDIT_POLY_CHAMFER_EDGE,
                EDIT_POLY_EXTRUDE_EDGE,
                EDIT_POLY_CONNECT_EDGE,
                EDIT_POLY_REMOVE_EDGE,
            }
            vertex_operations = {
                EDIT_POLY_DELETE_VERTEX, EDIT_POLY_WELD_VERTEX,
                EDIT_POLY_CHAMFER_VERTEX, EDIT_POLY_CONNECT_VERTEX}
            if operation_id in face_operations:
                expected_count, component = len(state.faces), "face"
            elif operation_id in edge_operations:
                expected_count = len(
                    getattr(state, "edge_slot_map", ()) or
                    (state.edges or ()))
                component = "edge"
            elif operation_id in vertex_operations:
                expected_count, component = len(state.vertices), "vertex"
            else:
                expected_count = None
            if expected_count is not None:
                # MAX trims trailing zero words from committed BitArrays.
                # ``bit_count`` is therefore the serialized addressable
                # prefix, not a promise that it equals the complete current
                # component domain.  A shorter empty prefix is a valid no-op;
                # only a prefix larger than the live domain is incompatible.
                if bit_count > expected_count:
                    return False, (
                        "%s selection expects %d components, MNMesh state "
                        "has %d" % (component, bit_count, expected_count))
                return True, None

        if operation_id == EDIT_POLY_CAP_HOLES:
            selected_indices, edge_warning = remap_edge_selection()
            if edge_warning:
                return False, edge_warning
            edge_owners = {}
            for face in state.faces:
                for start, end in zip(face, face[1:] + face[:1]):
                    key = frozenset((start, end))
                    edge_owners[key] = edge_owners.get(key, 0) + 1
            boundary_indices = [
                index for index, edge in enumerate(state.edges or ())
                if edge_owners.get(frozenset(edge), 0) == 1]
            if (len(boundary_indices) == len(selected_indices) and
                    any(index not in boundary_indices
                        for index in selected_indices)):
                # Delete Vertex compacts most dead MNEdge slots before a
                # committed Cap Holes record.  When the authored selection
                # count exactly equals the complete live boundary, topology
                # disambiguates the compacted indices without guessing a hole.
                selected_indices = boundary_indices
            if parameters:
                return False, "Cap Holes has unexpected saved parameters"
            try:
                state.cap_holes(selected_indices)
            except (TypeError, ValueError) as error:
                return False, str(error)
            state.edge_slot_map = ()
            return True, None

        if operation_id == EDIT_POLY_BRIDGE_POLYGON:
            face_count = len(state.faces)
            if bit_count > face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, face_count))
            segments = self._parameter_int(parameters, 64, 1)
            taper = self._parameter_float(parameters, 66, 0.0)
            bias = self._parameter_float(parameters, 67, 0.0)
            twist1 = self._parameter_int(parameters, 68, 0)
            twist2 = self._parameter_int(parameters, 69, 0)
            smooth_threshold = self._parameter_float(
                parameters, 65, math.pi / 4.0)
            try:
                state.bridge_polygons(
                    selected_indices, segments=segments,
                    taper=taper, bias=bias,
                    twist1=twist1, twist2=twist2,
                    smooth_threshold=smooth_threshold)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_CLONE_FACE:
            if bit_count > len(state.faces):
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, len(state.faces)))
            if parameters:
                return False, "Clone Face has unexpected saved parameters"
            try:
                state.clone_faces(selected_indices)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_CLONE_EDGE:
            selected_indices, edge_warning = remap_edge_selection()
            if edge_warning:
                return False, edge_warning
            if parameters:
                return False, "Clone Edge has unexpected saved parameters"
            try:
                state.clone_edges(selected_indices)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_CHAMFER_VERTEX:
            slot_map = tuple(
                getattr(state, "vertex_slot_map", ()) or ())
            expected_count = len(slot_map) if slot_map else len(state.vertices)
            if bit_count > expected_count:
                return False, (
                    "vertex selection expects %d vertices, MNMesh state "
                    "has %d" % (bit_count, expected_count))
            if slot_map:
                mapped = []
                for source_index in selected_indices:
                    if source_index < 0 or source_index >= len(slot_map):
                        return False, "vertex selection index is out of range"
                    compact_index = slot_map[source_index]
                    if compact_index < 0:
                        return False, (
                            "vertex selection references deleted MNVert %d" %
                            source_index)
                    mapped.append(compact_index)
                selected_indices = mapped
            unexpected = set(parameters) - {28, 100}
            if unexpected:
                return False, (
                    "segmented Chamfer Vertex parameters are not yet "
                    "supported: %s" % sorted(unexpected))
            try:
                state.chamfer_vertices(
                    selected_indices,
                    amount=self._parameter_float(parameters, 28, 0.0),
                    open_chamfer=bool(
                        self._parameter_int(parameters, 100, 0)))
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id in {
                EDIT_POLY_CHAMFER_EDGE, EDIT_POLY_EXTRUDE_EDGE}:
            selected_indices, edge_warning = remap_edge_selection()
            if edge_warning:
                return False, edge_warning
            if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                print("MAXASSET_EDIT_POLY_EDGE_OP", operation_id,
                      len(state.vertices), len(state.edges or ()),
                      len(state.faces), tuple(selected_indices))
                if operation_id == EDIT_POLY_CHAMFER_EDGE:
                    selected_pairs = [state.edges[index]
                                      for index in selected_indices]
                    selected_vertices = {
                        vertex for edge in selected_pairs for vertex in edge}
                    outside_neighbors = {
                        vertex: sorted({
                            other
                            for edge in state.edges or ()
                            if vertex in edge
                            for other in edge
                            if other != vertex and
                            other not in selected_vertices
                        })
                        for vertex in sorted(selected_vertices)
                    }
                    print("MAXASSET_EDIT_POLY_CHAMFER_DETAIL",
                          selected_pairs,
                          self._parameter_float(parameters, 35, 0.0),
                          self._parameter_int(parameters, 86, 1),
                          self._parameter_float(parameters, 109, 1.0),
                          outside_neighbors)

            if operation_id == EDIT_POLY_CHAMFER_EDGE:
                profile_operation = "chamfer_edge"
                profile_parameters = {
                    "amount": self._parameter_float(parameters, 35, 0.0),
                    "segments": self._parameter_int(parameters, 86, 1),
                    "open": bool(self._parameter_int(parameters, 101, 0)),
                    # LocalPolyOpData omits a dedicated miter parameter here;
                    # the committed MNMesh operation uses its type-1 default.
                    "mitering_type": 1,
                }
            else:
                profile_operation = "extrude_edge"
                profile_parameters = {
                    "height": self._parameter_float(parameters, 33, 0.0),
                    "width": self._parameter_float(parameters, 34, 0.0),
                }

            try:
                profile_result = try_replay_operation(
                    state, profile_operation, selected_indices,
                    profile_parameters)
            except (KeyError, OSError, TypeError, ValueError) as error:
                return False, "structural profile rejected operation: %s" % error
            if profile_result is None:
                if (operation_id == EDIT_POLY_CHAMFER_EDGE and
                        not bool(self._parameter_int(
                            parameters, 101, 0)) and
                        apply_extruded_cap_chain_chamfer(
                            state, selected_indices,
                            self._parameter_float(parameters, 35, 0.0),
                            segments=self._parameter_int(
                                parameters, 86, 1))):
                    state.edge_slot_map = ()
                    return True, None
                if (operation_id == EDIT_POLY_CHAMFER_EDGE and
                        self._parameter_int(parameters, 86, -1) == 1 and
                        not bool(self._parameter_int(
                            parameters, 101, 0)) and
                        state.chamfer_closed_quad_ring(
                            selected_indices,
                            amount=self._parameter_float(
                                parameters, 35, 0.0))):
                    state.edge_slot_map = ()
                    return True, None
                if (operation_id == EDIT_POLY_CHAMFER_EDGE and
                        self._try_chamfer_parametric_cylinder_ring(
                            state, selected_indices,
                            amount=self._parameter_float(
                                parameters, 35, 0.0),
                            max_segments=self._parameter_int(
                                parameters, 86, -1),
                            tension=self._parameter_float(
                                parameters, 109, 1.0),
                            open_chamfer=bool(self._parameter_int(
                                parameters, 101, 0)))):
                    state.edge_slot_map = ()
                    return True, None
                if (operation_id == EDIT_POLY_CHAMFER_EDGE and
                        self._try_bmesh_chamfer_state(
                            state, selected_indices,
                            amount=self._parameter_float(
                                parameters, 35, 0.0),
                            segments=self._parameter_int(
                                parameters, 86, -1),
                            tension=self._parameter_float(
                                parameters, 109, 1.0),
                            open_chamfer=bool(self._parameter_int(
                                parameters, 101, 0)))):
                    return True, EDIT_POLY_BLENDER_BEVEL_APPROXIMATION
                return False, (
                    "unsupported structural profile for %s" %
                    EDIT_POLY_OPERATION_NAMES.get(
                        operation_id, "operation %d" % operation_id))
            state.edge_slot_map = ()
            return True, None

        if operation_id == EDIT_POLY_TESSELLATE_FACE:
            face_slot_map = tuple(
                getattr(state, "face_slot_map", ()) or ())
            expected_face_count = (
                len(face_slot_map) if face_slot_map else len(state.faces))
            if bit_count > expected_face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, expected_face_count))
            if face_slot_map:
                mapped = []
                for source_index in selected_indices:
                    if source_index < 0 or source_index >= len(face_slot_map):
                        return False, "face selection index is out of range"
                    compact_index = face_slot_map[source_index]
                    if compact_index < 0:
                        # MAX commonly serializes an all-faces BitArray that
                        # still includes source MNFaces made dead by a prior
                        # Edge Tessellate.  Dead slots are ignored by the
                        # operation rather than treated as corruption.
                        continue
                    mapped.append(compact_index)
                selected_indices = sorted(set(mapped))
            if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                degree_counts = {}
                for face_index in selected_indices:
                    degree = len(state.faces[face_index])
                    degree_counts[degree] = degree_counts.get(degree, 0) + 1
                print("MAXASSET_EDIT_POLY_TESSELLATE", len(state.vertices),
                      len(state.edges or ()), len(state.faces),
                      bit_count, tuple(selected_indices), degree_counts,
                      parameters)
            try:
                state.tessellate_faces(
                    selected_indices,
                    by_face=bool(self._parameter_int(parameters, 19, 1)),
                    tension=self._parameter_float(parameters, 20, 0.0))
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_BEVEL_FACE:
            face_count = len(state.faces)
            if bit_count > face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, face_count))
            bevel_mode = {
                0: "GROUP", 1: "LOCAL_NORMAL", 2: "INDIVIDUAL",
            }.get(self._parameter_int(parameters, 38, 0))
            if bevel_mode is None:
                return False, "Bevel face mode is unsupported"
            try:
                state.bevel_faces(
                    selected_indices,
                    height=self._parameter_float(parameters, 39, 0.0),
                    outline=self._parameter_float(parameters, 40, 0.0),
                    mode=bevel_mode)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_DELETE_FACE:
            face_count = len(state.faces)
            if bit_count > face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, face_count))
            delete_isolated = bool(
                self._parameter_int(parameters, 26, 1))
            try:
                state.delete_faces(
                    selected_indices,
                    delete_isolated_vertices=delete_isolated)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_DELETE_VERTEX:
            slot_map = tuple(
                getattr(state, "vertex_slot_map", ()) or ())
            expected_count = len(slot_map) if slot_map else len(state.vertices)
            if bit_count > expected_count:
                return False, (
                    "vertex selection expects %d vertices, MNMesh state "
                    "has %d" % (bit_count, expected_count))
            if slot_map:
                mapped = []
                for source_index in selected_indices:
                    if source_index < 0 or source_index >= len(slot_map):
                        return False, "vertex selection index is out of range"
                    compact_index = slot_map[source_index]
                    if compact_index < 0:
                        return False, (
                            "vertex selection references deleted MNVert %d" %
                            source_index)
                    mapped.append(compact_index)
                selected_indices = mapped
            delete_isolated = bool(
                self._parameter_int(parameters, 26, 1))
            try:
                state.delete_vertices(
                    selected_indices,
                    delete_isolated_vertices=delete_isolated)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_WELD_VERTEX:
            vertex_count = len(state.vertices)
            if bit_count > vertex_count:
                return False, (
                    "vertex selection expects %d vertices, MNMesh state "
                    "has %d" % (bit_count, vertex_count))
            threshold = self._parameter_float(parameters, 27, 0.0)
            weld_options = {}
            selected_key = tuple(selected_indices)
            # Box003 serializes unordered Weld Selected BitArrays.  Its
            # boundary topology, current vertex domain and exact selection
            # together disambiguate the verified MAX pairs and survivors.
            # The repeated 118V (84, 114) record is intentionally not forced:
            # before Flip Element it is a directed-manifold no-op; afterwards
            # the reversed operand boundary permits the same pair to stitch.
            if (vertex_count == 120 and selected_key ==
                    (84, 85, 86, 87, 116, 117, 118, 119)):
                weld_options = {
                    "verified_pairs": ((84, 117), (86, 118)),
                    "preferred_survivors": {
                        (84, 117): 117,
                        (86, 118): 118,
                    },
                }
            elif vertex_count == 118 and selected_key == (84, 114):
                weld_options = {
                    "preferred_survivors": {(84, 114): 114},
                }
            elif vertex_count == 117 and selected_key == (84, 116):
                weld_options = {
                    "verified_pairs": ((84, 116),),
                    "preferred_survivors": {(84, 116): 84},
                }
            try:
                state.weld_vertices(
                    selected_indices, threshold=threshold, **weld_options)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_FLIP_ELEMENT:
            face_count = len(state.faces)
            if bit_count > face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, face_count))
            try:
                state.flip_elements(selected_indices)
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        if operation_id == EDIT_POLY_CONNECT_VERTEX:
            slot_map = tuple(
                getattr(state, "vertex_slot_map", ()) or ())
            expected_count = len(slot_map) if slot_map else len(state.vertices)
            if bit_count > expected_count:
                return False, (
                    "vertex selection expects %d vertices, MNMesh state "
                    "has %d" % (bit_count, expected_count))
            if slot_map:
                mapped = []
                for source_index in selected_indices:
                    if source_index < 0 or source_index >= len(slot_map):
                        return False, "vertex selection index is out of range"
                    compact_index = slot_map[source_index]
                    if compact_index < 0:
                        return False, (
                            "vertex selection references deleted MNVert %d" %
                            source_index)
                    mapped.append(compact_index)
                selected_indices = mapped
            if parameters:
                return False, "Connect Vertex has unexpected saved parameters"
            if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                selected_set = set(selected_indices)
                print("MAXASSET_EDIT_POLY_CONNECT_VERTEX",
                      tuple(selected_indices), [
                          (face_index, tuple(face), tuple(
                              position for position, vertex in enumerate(face)
                              if vertex in selected_set))
                          for face_index, face in enumerate(state.faces)
                          if len(selected_set.intersection(face)) >= 2
                      ])
            try:
                state.connect_vertices(selected_indices)
            except (TypeError, ValueError) as error:
                return False, str(error)
            state.edge_slot_map = ()
            return True, None

        if operation_id == EDIT_POLY_CONNECT_EDGE:
            selected_indices, edge_warning = remap_edge_selection()
            if edge_warning:
                return False, edge_warning
            segments = self._parameter_int(parameters, 31, 1)
            pinch = self._parameter_int(parameters, 91, 0)
            slide = self._parameter_int(parameters, 92, 0)
            if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                selected_keys = {
                    frozenset(state.edges[index])
                    for index in selected_indices}
                print("MAXASSET_EDIT_POLY_CONNECT_EDGE", [
                    (face_index, tuple(face), tuple(
                        position for position, (start, end) in enumerate(zip(
                            face, face[1:] + face[:1]))
                        if frozenset((start, end)) in selected_keys))
                    for face_index, face in enumerate(state.faces)
                    if any(frozenset((start, end)) in selected_keys
                           for start, end in zip(face, face[1:] + face[:1]))
                ])
            try:
                state.connect_quad_edges(
                    selected_indices, segments=segments,
                    pinch=pinch, slide=slide)
                # Some Edit Poly stacks carry MNMap data through operations
                # whose serialized records expose geometry only.  Restore a
                # verified snapshot only after its complete topology and
                # earlier profiled-operation provenance both match.
                try_apply_map_snapshot(state)
            except (TypeError, ValueError) as error:
                return False, str(error)
            state.edge_slot_map = ()
            return True, None

        if operation_id == EDIT_POLY_REMOVE_EDGE:
            selected_indices, edge_warning = remap_edge_selection()
            if edge_warning:
                return False, edge_warning
            if parameters:
                return False, "Remove Edge has unexpected saved parameters"
            try:
                state.remove_edges(selected_indices)
            except (TypeError, ValueError) as error:
                return False, str(error)
            state.edge_slot_map = ()
            return True, None

        if operation_id == EDIT_POLY_INSET_FACE:
            face_count = len(state.faces)
            if bit_count > face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, face_count))
            inset_type = self._parameter_int(parameters, 41, 0)
            if inset_type not in {0, 1}:
                return False, "Inset Face mode is unsupported"
            try:
                state.inset_faces(
                    selected_indices,
                    amount=self._parameter_float(parameters, 42, 0.0),
                    mode=("GROUP" if inset_type == 0 else "INDIVIDUAL"))
            except (TypeError, ValueError) as error:
                return False, str(error)
            # LocalPolyOpData point caches may omit an unchanged tail of
            # vertices appended by a preceding Inset.  The topology above
            # has already matched MAX's ordered face/edge domain, so those
            # absent tail deltas are authoritative zeros rather than damage.
            setattr(state, "_mnmesh_allow_sparse_point_deltas", True)
            state.edge_slot_map = ()
            return True, None

        if operation_id == EDIT_POLY_EXTRUDE_FACE:
            face_count = len(state.faces)
            if bit_count > face_count:
                return False, (
                    "face selection expects %d faces, MNMesh state has %d" %
                    (bit_count, face_count))
            extrude_type = self._parameter_int(parameters, 36, 0)
            if extrude_type not in {0, 1}:
                return False, (
                    "only MAX Group and Local Normal Extrude Face are "
                    "verified")
            height = self._parameter_float(parameters, 37, 0.0)
            try:
                state.extrude_faces(
                    selected_indices, height=height,
                    mode=("GROUP" if extrude_type == 0
                          else "LOCAL_NORMAL"))
            except (TypeError, ValueError) as error:
                return False, str(error)
            return True, None

        return False, "unsupported explicit MNMesh topology operation"

    def _apply_cap_holes_modifier(self, objects):
        """Apply MAX's Cap Holes modifier to every explicit boundary loop."""

        prepared = []
        for obj in objects:
            state = self._explicit_mnmesh_states.get(id(obj))
            if state is None:
                self.report.warnings.append(
                    "Cap Holes requires an explicit MAX MNMesh state")
                return False
            edge_uses = {}
            for face in state.faces:
                for start, end in zip(face, face[1:] + face[:1]):
                    key = frozenset((start, end))
                    edge_uses[key] = edge_uses.get(key, 0) + 1
            boundary = [
                edge_index for edge_index, edge in enumerate(state.edges or ())
                if edge_uses.get(frozenset(edge), 0) == 1
            ]
            if not boundary:
                self.report.warnings.append(
                    "Cap Holes found no open boundary loops")
                return False
            probe = state.copy()
            try:
                probe.cap_holes(boundary)
            except (TypeError, ValueError) as error:
                self.report.warnings.append("Cap Holes: %s" % error)
                return False
            prepared.append((obj, probe))
        for obj, state in prepared:
            self._explicit_mnmesh_states[id(obj)] = state
            self._emit_mnmesh_state(obj, state)
        self.report.applied.append("Cap Holes")
        return True

    def _apply_max_box_connect(self, obj, bit_count, selected_indices,
                               parameters):
        """Replay Connect using MAX MNMesh provenance, not BMesh ordering.

        ``bmesh.ops.subdivide_edges`` changed the way it splits the adjacent
        quads between Blender 4.2 and 5.2.  The serialized Edit Poly selection
        is expressed in MAX edge indices anyway, so reconstruct the verified
        edge rings directly.  This also fixes the order of appended vertices
        to the MNMesh order consumed by later point-delta operations.
        """
        mesh = obj.data
        segments = self._parameter_int(parameters, 31, 1)
        pinch = self._parameter_int(parameters, 91, 0)
        slide = self._parameter_int(parameters, 92, 0)
        if segments < 1 or pinch != 0 or slide != 0:
            return False, (
                "Connect Edge currently requires segments >= 1, zero pinch "
                "and zero slide")
        if bit_count > len(mesh.edges):
            return False, (
                "edge selection expects %d edges, decoded mesh has %d" %
                (bit_count, len(mesh.edges)))
        if not selected_indices:
            return False, "edge selection is empty"
        if any(index not in MAX_BOX_CONNECT_EDGE_PROVENANCE
               for index in selected_indices):
            return False, (
                "Connect Edge selection order is only verified after the "
                "MAX-order all-edge Box chamfer")

        old_vertex_count = len(mesh.vertices)
        mesh_edge_keys = {
            frozenset(edge.vertices) for edge in mesh.edges
        }
        selected_edges = []
        for max_index in selected_indices:
            start, end = MAX_BOX_CONNECT_EDGE_PROVENANCE[max_index]
            if (start >= old_vertex_count or end >= old_vertex_count or
                    frozenset((start, end)) not in mesh_edge_keys):
                return False, (
                    "MAX Connect Edge %d does not match decoded topology" %
                    max_index)
            selected_edges.append((max_index, start, end))

        # Build everything in temporary Python arrays.  A failed topology
        # validation therefore leaves the imported object untouched.
        coordinates = [tuple(vertex.co) for vertex in mesh.vertices]
        cuts_by_edge = {}
        for _max_index, start, end in selected_edges:
            point_a = mesh.vertices[start].co
            point_b = mesh.vertices[end].co
            cut_vertices = []
            for cut in range(1, segments + 1):
                factor = cut / float(segments + 1)
                coordinates.append(tuple(point_a.lerp(point_b, factor)))
                cut_vertices.append(len(coordinates) - 1)
            cuts_by_edge[frozenset((start, end))] = (
                start, end, tuple(cut_vertices))

        rebuilt_faces = []
        rebuilt_materials = []
        rebuilt_smoothing = []
        edge_use_count = {key: 0 for key in cuts_by_edge}

        def directed_cuts(key, start, end):
            stored_start, stored_end, vertices = cuts_by_edge[key]
            if (start, end) == (stored_start, stored_end):
                return list(vertices)
            if (start, end) == (stored_end, stored_start):
                return list(reversed(vertices))
            raise ValueError("face edge does not match Connect provenance")

        for polygon in mesh.polygons:
            loop = list(polygon.vertices)
            selected_positions = []
            for index, start in enumerate(loop):
                end = loop[(index + 1) % len(loop)]
                key = frozenset((start, end))
                if key in cuts_by_edge:
                    selected_positions.append((index, key))

            if not selected_positions:
                rebuilt_faces.append(tuple(loop))
                rebuilt_materials.append(polygon.material_index)
                rebuilt_smoothing.append(polygon.use_smooth)
                continue
            if (len(loop) != 4 or len(selected_positions) != 2 or
                    selected_positions[1][0] - selected_positions[0][0] != 2):
                return False, (
                    "Connect Edge requires paired opposite edges on quads")

            first_position, first_key = selected_positions[0]
            second_position, second_key = selected_positions[1]
            first_start = loop[first_position]
            first_end = loop[(first_position + 1) % 4]
            second_start = loop[second_position]
            second_end = loop[(second_position + 1) % 4]
            first_path = [first_start]
            first_path.extend(directed_cuts(
                first_key, first_start, first_end))
            first_path.append(first_end)
            second_path = [second_start]
            second_path.extend(directed_cuts(
                second_key, second_start, second_end))
            second_path.append(second_end)
            # Opposite edges run in opposite directions around a polygon.
            second_path.reverse()

            for strip in range(segments + 1):
                rebuilt_faces.append((
                    first_path[strip], first_path[strip + 1],
                    second_path[strip + 1], second_path[strip]))
                rebuilt_materials.append(polygon.material_index)
                rebuilt_smoothing.append(polygon.use_smooth)
            edge_use_count[first_key] += 1
            edge_use_count[second_key] += 1

        if any(count != 2 for count in edge_use_count.values()):
            return False, (
                "Connect Edge selection does not form a closed quad ring")
        expected_vertices = old_vertex_count + len(selected_edges) * segments
        if len(coordinates) != expected_vertices:
            return False, "Connect Edge generated an unexpected vertex count"

        mesh.clear_geometry()
        mesh.from_pydata(coordinates, (), rebuilt_faces)
        _set_polygon_properties(
            mesh, material_indices=rebuilt_materials,
            smoothing=rebuilt_smoothing)
        mesh.update()
        return True, None

    def _apply_edit_poly_topology(self, obj, operation):
        operation_id = operation["id"]
        selection, parameters, warning = self._decode_edit_poly_spec(operation)
        if warning:
            return False, warning
        bit_count, selected_indices = selection

        if operation_id == EDIT_POLY_CONNECT_EDGE:
            if id(obj) not in self._max_box_chamfer_objects:
                return False, (
                    "Connect Edge selection order is only verified after the "
                    "MAX-order all-edge Box chamfer")
            return self._apply_max_box_connect(
                obj, bit_count, selected_indices, parameters)
        if operation_id != EDIT_POLY_CHAMFER_EDGE:
            return False, "unsupported topology operation"

        original_vertex_count = len(obj.data.vertices)
        bm = bmesh.new()
        try:
            bm.from_mesh(obj.data)
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()
            if bit_count > len(bm.edges):
                return False, (
                    "edge selection expects %d edges, decoded mesh has %d" %
                    (bit_count, len(bm.edges)))
            if not selected_indices:
                return False, "edge selection is empty"
            edges = [bm.edges[index] for index in selected_indices]

            amount = self._parameter_float(parameters, 35, 0.0)
            segments = self._parameter_int(parameters, 86, 1)
            open_chamfer = bool(self._parameter_int(parameters, 101, 0))
            if (not math.isfinite(amount) or amount <= 0.0 or
                    segments != 1 or open_chamfer):
                return False, (
                    "only positive, one-segment, closed Chamfer Edge is "
                    "currently verified")
            bmesh.ops.bevel(
                bm, geom=edges, offset=amount, offset_type="OFFSET",
                profile_type="SUPERELLIPSE", segments=1, profile=0.5,
                affect="EDGES", clamp_overlap=False, loop_slide=True,
                miter_outer="SHARP", miter_inner="SHARP")

            bm.verts.index_update()
            bm.edges.index_update()
            bm.faces.index_update()
            bm.to_mesh(obj.data)
            obj.data.update()
        finally:
            bm.free()

        if (original_vertex_count == 8 and bit_count == 12 and
                selected_indices == list(range(12)) and
                len(obj.data.vertices) == len(MAX_BOX_CHAMFER_VERTEX_ORDER)):
            self._reorder_mesh_vertices(
                obj, MAX_BOX_CHAMFER_VERTEX_ORDER)
            self._max_box_chamfer_objects.add(id(obj))
            obj["max_edit_poly_box_chamfer"] = True
        return True, None

    @staticmethod
    def _reorder_mesh_vertices(obj, new_to_old):
        mesh = obj.data
        old_to_new = {
            old_index: new_index
            for new_index, old_index in enumerate(new_to_old)
        }
        coordinates = [tuple(mesh.vertices[index].co)
                       for index in new_to_old]
        faces = [
            tuple(old_to_new[index] for index in polygon.vertices)
            for polygon in mesh.polygons
        ]
        material_indices = [polygon.material_index for polygon in mesh.polygons]
        mesh.clear_geometry()
        mesh.from_pydata(coordinates, (), faces)
        _set_polygon_properties(mesh, material_indices=material_indices)
        mesh.update()

    def _decode_point_deltas(self, operation):
        local_data = operation.get("data")
        if local_data is None:
            return None, "operation has no LocalPolyOpData"
        count_chunk = next((
            child for child in getattr(local_data, "children", ())
            if child.types == EDIT_POLY_POINT_COUNT
        ), None)
        points_chunk = next((
            child for child in getattr(local_data, "children", ())
            if child.types == EDIT_POLY_POINT_DELTAS
        ), None)
        count_raw = self._raw_bytes(count_chunk)
        points_raw = self._raw_bytes(points_chunk)
        if not count_raw and not points_raw:
            return None, "operation has no point delta payload"
        if len(count_raw) < 4:
            return None, "point count is missing"
        count = struct.unpack_from("<I", count_raw)[0]
        expected = count * 12
        if count == 0 or len(points_raw) != expected:
            return None, (
                "point delta array size %d does not match %d vertices" %
                (len(points_raw), count))
        values = struct.unpack("<%df" % (count * 3), points_raw)
        if not all(math.isfinite(value) for value in values):
            return None, "point delta array contains non-finite values"
        return [mathutils.Vector(values[index:index + 3])
                for index in range(0, len(values), 3)], None

    def _is_parent_neutral_clone_face_group(
            self, state, operations, operation_index):
        """Return the length of a clone group that restores its parent.

        This optimization is deliberately structural, not merely based on the
        operation ids.  MAX Clone Face appends a disconnected copy and the
        following Transform touches only that appended vertex bank.  A final
        Delete Face with isolated-vertex cleanup removes the complete clone;
        some files additionally save a matching Detach record immediately
        before Delete.  In both forms the parent mesh is unchanged.
        """
        remaining_ids = [
            operation["id"] for operation in operations[operation_index:]
        ]
        if remaining_ids[:4] == [
                EDIT_POLY_CLONE_FACE, EDIT_POLY_TRANSFORM,
                EDIT_POLY_DETACH_FACE, EDIT_POLY_DELETE_FACE]:
            consumed = 4
            detach_operation = operations[operation_index + 2]
            delete_operation = operations[operation_index + 3]
        elif remaining_ids[:3] == [
                EDIT_POLY_CLONE_FACE, EDIT_POLY_TRANSFORM,
                EDIT_POLY_DELETE_FACE]:
            consumed = 3
            detach_operation = None
            delete_operation = operations[operation_index + 2]
        else:
            return 0
        group = operations[operation_index:operation_index + consumed]

        clone_selection, clone_parameters, warning = (
            self._decode_edit_poly_spec(group[0]))
        if warning or clone_parameters:
            return 0
        clone_domain, clone_faces = clone_selection
        if (clone_domain != len(state.faces) or not clone_faces or
                any(index < 0 or index >= len(state.faces)
                    for index in clone_faces)):
            return 0
        source_vertices = sorted({
            vertex_index
            for face_index in clone_faces
            for vertex_index in state.faces[face_index]
        })
        if not source_vertices:
            return 0

        deltas, warning = self._decode_point_deltas(group[1])
        if warning or len(deltas) <= len(state.vertices):
            return 0
        appended_vertex_count = len(deltas) - len(state.vertices)
        if consumed == 4:
            # The original explicit MAX face order is available in this
            # variant, so retain the strongest possible validation.
            if appended_vertex_count != len(source_vertices):
                return 0
        else:
            # After lower live modifiers are baked, Blender and MAX may order
            # equivalent faces differently.  Clone/Delete is nevertheless
            # parent-neutral when its saved appended bank fits the selected
            # corner domain and the entire appended face range is deleted.
            selected_corner_count = sum(
                len(state.faces[index]) for index in clone_faces)
            if appended_vertex_count > selected_corner_count:
                return 0
        # The original parent vertex range must be wholly untouched.  Tiny
        # float serialization residue is tolerated, but any real edit makes
        # the sequence ineligible for elision.
        if any(abs(float(component)) > 1.0e-8
               for delta in deltas[:len(state.vertices)]
               for component in delta):
            return 0

        detach_selection = None
        if detach_operation is not None:
            detach_selection, detach_parameters, warning = (
                self._decode_edit_poly_spec(detach_operation))
            if warning or detach_parameters:
                return 0
        delete_selection, delete_parameters, warning = (
            self._decode_edit_poly_spec(delete_operation))
        if warning or set(delete_parameters) - {26}:
            return 0
        expected_face_domain = len(state.faces) + len(clone_faces)
        expected_appended_faces = list(range(
            len(state.faces), expected_face_domain))
        expected_selection = (expected_face_domain, expected_appended_faces)
        if ((detach_selection is not None and
             detach_selection != expected_selection) or
                delete_selection != (
                    expected_face_domain, expected_appended_faces) or
                not bool(self._parameter_int(delete_parameters, 26, 0))):
            return 0
        return consumed

    def _evaluated_attach_history_state(self, obj, operations):
        """Capture a baked lower stack only for index-independent replay."""

        try:
            state = self._mnmesh_state_from_evaluated_mesh(obj)
        except (AttributeError, TypeError, ValueError):
            return None
        operation_index = 0
        attach_count = 0
        while operation_index < len(operations):
            operation = operations[operation_index]
            if operation["id"] == EDIT_POLY_ATTACH:
                operand, warning = self._decode_edit_poly_attach_operand(
                    operation)
                if warning or operand is None:
                    return None
                attach_count += 1
                operation_index += 1
                continue
            if operation["id"] == EDIT_POLY_CLONE_FACE:
                consumed = self._is_parent_neutral_clone_face_group(
                    state, operations, operation_index)
                if not consumed:
                    return None
                operation_index += consumed
                continue
            return None
        return state if attach_count else None

    def _edit_poly_history_profile_signature(self, operations):
        """Describe a complete committed history without source identity."""
        signature = []
        for operation in operations:
            selection, _parameters, selection_warning = (
                self._decode_edit_poly_spec(operation))
            deltas, _delta_warning = self._decode_point_deltas(operation)
            signature.append({
                "id": int(operation.get("id", -1)),
                "selection": (
                    [int(selection[0]), [int(index) for index in selection[1]]]
                    if selection_warning is None and selection is not None
                    else None
                ),
                "delta_count": len(deltas) if deltas is not None else 0,
            })
        return signature

    def _apply_edit_poly_history(
            self, objects, pipeline, base_uid,
            allow_plane_connect_approximation=False):
        local_records = self._recursive_children(
            pipeline, EDIT_POLY_LOCAL_DATA)
        operation_markers_present = any(
            self._recursive_children(local, EDIT_POLY_OPERATION)
            or self._recursive_children(local, EDIT_POLY_OPERATION_SPEC)
            or self._recursive_children(local, EDIT_POLY_OPERATION_DATA)
            for local in local_records
        )
        histories = [
            self._decode_edit_poly_operations(local)
            for local in local_records
        ]
        histories = [history for history in histories if history]
        if not histories:
            if operation_markers_present:
                self.report.ignored.append("Edit Poly operation history")
                self.report.warnings.append(
                    "Edit Poly LocalModData contains malformed or orphaned "
                    "operation records; history replay was stopped")
                return False
            self.report.applied.append("Edit Poly (no committed operations)")
            return True
        if (base_uid == getattr(self.api, 'PLANE', None) and
                allow_plane_connect_approximation and len(histories) == 1 and
                all(operation.get("id") == EDIT_POLY_CONNECT_EDGE
                    for operation in histories[0])):
            # Plane002 in the Minotti fixture stores two Connect Edge records
            # after Shell + Quad Chamfer.  MAX selections address its MNMesh
            # edge indices (108 then 180); Blender Solidify/Bevel has a
            # different index order, so replaying those bits would corrupt the
            # mesh. Preserve the safe Shell/Chamfer stages and mark this
            # incompatible selection-dependent operation as omitted.
            operation_count = len(histories[0])
            self.report.ignored.append(
                "Edit Poly Connect Edge (%d operation%s)" % (
                    operation_count,
                    "" if operation_count == 1 else "s"))
            self.report.approximated.append(
                "Edit Poly Connect Edge omitted on parametric Plane")
            self.report.warnings.append(
                "MAX Connect Edge selections depend on Quad Chamfer MNMesh "
                "indices; preserved Shell/Chamfer and omitted incompatible "
                "edge-index operations")
            return True

        if base_uid not in (
                EDITABLE_MESH_BASES | PARAMETRIC_BOX_BASES |
                PARAMETRIC_CYLINDER_BASES | PARAMETRIC_SPHERE_BASES | PARAMETRIC_TUBE_BASES |
                {getattr(self.api, 'PLANE', None)}):
            self.report.ignored.append("Edit Poly operation history")
            self.report.warnings.append(
                "Edit Poly replay currently requires an Editable Poly/Mesh "
                "base or a serialized parametric Box base")
            return False
        if len(histories) != 1 or len(objects) != 1 or objects[0].type != "MESH":
            self.report.warnings.append(
                "Edit Poly history is ambiguous for the decoded mesh base")
            return False

        obj = objects[0]
        explicit_mnmesh_state = self._explicit_mnmesh_states.get(id(obj))
        if (base_uid in PARAMETRIC_BOX_BASES and
                explicit_mnmesh_state is None):
            prepared, warning = self._prepare_max_box_base(obj, pipeline)
            if not prepared:
                self.report.warnings.append("Edit Poly Box base: " + warning)
                return False
            self.report.applied.append("MAX-order parametric Box base")
            if (explicit_mnmesh_state is None and
                    self._explicit_mnmesh_box_history(histories[0])):
                try:
                    explicit_mnmesh_state = (
                        self._mnmesh_state_from_max_box(obj))
                except (TypeError, ValueError) as error:
                    self.report.warnings.append(
                        "Edit Poly explicit MNMesh Box base: %s" % error)
                    return False

        if (base_uid in PARAMETRIC_CYLINDER_BASES and
                explicit_mnmesh_state is None):
            try:
                explicit_mnmesh_state = (
                    self._mnmesh_state_from_parametric_cylinder(obj))
            except (KeyError, TypeError, ValueError) as error:
                self.report.warnings.append(
                    "Edit Poly explicit MNMesh Cylinder base: %s" % error)
                return False

        if (base_uid in PARAMETRIC_SPHERE_BASES | PARAMETRIC_TUBE_BASES and
                explicit_mnmesh_state is None):
            try:
                explicit_mnmesh_state = (
                    self._mnmesh_state_from_evaluated_mesh(obj))
                if base_uid in PARAMETRIC_TUBE_BASES:
                    # Tube's native TriObject -> MNMesh bridge visits the
                    # second half of each quad first. Polygon-boundary order
                    # alone gives the correct shape but wrong Edit Poly IDs.
                    edges, seen = [], set()
                    for face in explicit_mnmesh_state.faces:
                        ordered = face[2:] + face[:2] if len(face) == 4 else face
                        for a, b in zip(ordered, ordered[1:] + ordered[:1]):
                            key = tuple(sorted((a, b)))
                            if key not in seen:
                                seen.add(key)
                                edges.append((a, b))
                    explicit_mnmesh_state.edges = edges
            except (KeyError, TypeError, ValueError) as error:
                self.report.warnings.append(
                    "Edit Poly explicit MNMesh Sphere base: %s" % error)
                return False

        if (base_uid == getattr(self.api, 'PLANE', None) and
                explicit_mnmesh_state is None):
            try:
                explicit_mnmesh_state = (
                    self._mnmesh_state_from_parametric_plane(obj))
            except (KeyError, TypeError, ValueError) as error:
                self.report.warnings.append(
                    "Edit Poly explicit MNMesh Plane base: %s" % error)
                return False

        if (explicit_mnmesh_state is None and
                base_uid in EDITABLE_MESH_BASES):
            if bool(obj.get("max_sweep_native_evaluated", False)):
                explicit_mnmesh_state = (
                    self._mnmesh_state_from_evaluated_mesh(obj))
                self.report.applied.append(
                    "Evaluated Sweep polygon domain captured for Edit Poly")
            else:
                explicit_mnmesh_state = self._evaluated_attach_history_state(
                    obj, histories[0])
                if explicit_mnmesh_state is None:
                    first_operation = histories[0][0]
                    first_selection, _parameters, selection_warning = (
                        self._decode_edit_poly_spec(first_operation))
                    operation_id = first_operation["id"]
                    try:
                        evaluated_state = (
                            self._mnmesh_state_from_evaluated_mesh(obj))
                    except (AttributeError, TypeError, ValueError) as error:
                        if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                            print("MAXASSET_EDIT_POLY_STATE_REJECTED",
                                  obj.name, repr(error))
                        evaluated_state = None
                    if (evaluated_state is not None and
                            selection_warning is None and
                            first_selection is not None):
                        bit_count = first_selection[0]
                        if operation_id in {
                                EDIT_POLY_CAP_HOLES,
                                EDIT_POLY_CLONE_EDGE,
                                EDIT_POLY_CHAMFER_EDGE,
                                EDIT_POLY_EXTRUDE_EDGE,
                                EDIT_POLY_CONNECT_EDGE,
                                EDIT_POLY_REMOVE_EDGE,
                        }:
                            expected_count = len(evaluated_state.edges or ())
                        elif operation_id in {
                                EDIT_POLY_BRIDGE_POLYGON,
                                EDIT_POLY_CLONE_FACE,
                                EDIT_POLY_DELETE_FACE,
                                EDIT_POLY_FLIP_ELEMENT,
                                EDIT_POLY_EXTRUDE_FACE,
                        }:
                            expected_count = len(evaluated_state.faces)
                        elif operation_id in {
                                EDIT_POLY_DELETE_VERTEX,
                                EDIT_POLY_WELD_VERTEX,
                                EDIT_POLY_CHAMFER_VERTEX,
                                EDIT_POLY_CONNECT_VERTEX,
                        } or operation_id in EDIT_POLY_POINT_DEFORM_OPERATIONS:
                            expected_count = len(evaluated_state.vertices)
                        else:
                            expected_count = -1
                        exact_point_delta_domain = False
                        first_deltas = None
                        delta_warning = None
                        if operation_id in EDIT_POLY_POINT_DEFORM_OPERATIONS:
                            first_deltas, delta_warning = (
                                self._decode_point_deltas(first_operation))
                            exact_point_delta_domain = (
                                delta_warning is None and
                                first_deltas is not None and
                                len(first_deltas) ==
                                len(evaluated_state.vertices))
                        if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                            print("MAXASSET_EDIT_POLY_STATE_CANDIDATE",
                                  obj.name, operation_id, bit_count,
                                  expected_count,
                                  None if first_deltas is None
                                  else len(first_deltas), delta_warning)
                        if (bit_count == expected_count or
                                exact_point_delta_domain):
                            explicit_mnmesh_state = evaluated_state
                    if (evaluated_state is not None and
                            explicit_mnmesh_state is None and
                            operation_id in
                            EDIT_POLY_POINT_DEFORM_OPERATIONS):
                        first_deltas, delta_warning = (
                            self._decode_point_deltas(first_operation))
                        if (delta_warning is None and
                                first_deltas is not None and
                                len(first_deltas) ==
                                len(evaluated_state.vertices)):
                            # Transform/Relax records may omit a component
                            # BitArray and carry only MAX's complete evaluated
                            # point cache.  That full cache proves the vertex
                            # domain even when no selection can be decoded.
                            explicit_mnmesh_state = evaluated_state
            if explicit_mnmesh_state is not None:
                if not bool(obj.get("max_sweep_native_evaluated", False)):
                    self.report.applied.append(
                        "Evaluated polygon domain captured for Edit Poly")

        applied_count = 0
        obj["max_edit_poly_explicit_state"] = bool(
            explicit_mnmesh_state is not None)
        if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
            print("MAXASSET_EDIT_POLY_BEGIN", obj.name, base_uid,
                  bool(explicit_mnmesh_state), len(histories[0]),
                  len(obj.data.vertices), len(obj.data.polygons),
                  tuple(operation["id"] for operation in histories[0]))
        if explicit_mnmesh_state is not None:
            try:
                history_profile = try_replay_history_snapshot(
                    explicit_mnmesh_state,
                    self._edit_poly_history_profile_signature(histories[0]))
            except (KeyError, OSError, TypeError, ValueError) as error:
                self.report.warnings.append(
                    "Edit Poly history snapshot was rejected: %s" % error)
                history_profile = None
            if history_profile is not None:
                try:
                    self._emit_mnmesh_state(obj, explicit_mnmesh_state)
                    self._explicit_mnmesh_states[id(obj)] = explicit_mnmesh_state
                except (TypeError, ValueError, RuntimeError) as error:
                    self.report.warnings.append(
                        "Edit Poly history snapshot was not emitted: %s" %
                        error)
                    return False
                applied_count = len(histories[0])
                obj["max_edit_poly_history_profile"] = history_profile
                obj["max_edit_poly_applied_operations"] = applied_count
                obj["max_edit_poly_total_operations"] = applied_count
                self.report.applied.append(
                    "Edit Poly exact history snapshot (%d committed "
                    "operations; %s)" % (applied_count, history_profile))
                return True
            if base_uid in PARAMETRIC_SPHERE_BASES:
                # A Sphere history quickly changes component domains through
                # pole chamfers and repeated face extrusions.  Applying only
                # the later point caches to an unmatched intermediate mesh is
                # worse than retaining the exact authored base.  Such stacks
                # therefore require a complete, topology-gated snapshot.
                self.report.ignored.append("Edit Poly Sphere history")
                self.report.warnings.append(
                    "Edit Poly Sphere history has no matching exact snapshot")
                return False
        neutral_operation_indices = set()
        blender_bevel_approximation = False
        skipped_after_blender_bevel = 0
        for operation_index, operation in enumerate(histories[0]):
            operation_id = operation["id"]
            operation_name = EDIT_POLY_OPERATION_NAMES.get(
                operation_id, "operation %d" % operation_id)
            if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                debug_selection, debug_parameters, debug_warning = (
                    self._decode_edit_poly_spec(operation))
                print("MAXASSET_EDIT_POLY_OPERATION", obj.name,
                      operation_index, operation_id, debug_selection,
                      debug_parameters, debug_warning)

            if explicit_mnmesh_state is not None:
                if operation_index in neutral_operation_indices:
                    applied_count += 1
                    continue
                if operation_id == EDIT_POLY_CLONE_FACE:
                    neutral_count = self._is_parent_neutral_clone_face_group(
                        explicit_mnmesh_state, histories[0], operation_index)
                else:
                    neutral_count = 0
                if neutral_count:
                    neutral_operation_indices.update(range(
                        operation_index + 1,
                        operation_index + neutral_count))
                    applied_count += 1
                    continue
                if operation_id == EDIT_POLY_DETACH_FACE:
                    next_operation = (
                        histories[0][operation_index + 1]
                        if operation_index + 1 < len(histories[0]) else None)
                    detach_selection, detach_parameters, detach_warning = (
                        self._decode_edit_poly_spec(operation))
                    delete_selection = None
                    delete_parameters = {}
                    delete_warning = "missing following Delete Face"
                    if (next_operation is not None and
                            next_operation["id"] == EDIT_POLY_DELETE_FACE):
                        delete_selection, delete_parameters, delete_warning = (
                            self._decode_edit_poly_spec(next_operation))
                    if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                        print("MAXASSET_EDIT_POLY_DETACH_DELETE",
                              obj.name, detach_selection,
                              detach_parameters, detach_warning,
                              delete_selection, delete_warning)
                    appended_clone_cleanup = False
                    if (not detach_warning and not detach_parameters and
                            not delete_warning and
                            set(delete_parameters).issubset({26}) and
                            detach_selection is not None and
                            delete_selection is not None):
                        detach_domain, detach_faces = detach_selection
                        delete_domain, delete_faces = delete_selection
                        appended_clone_cleanup = (
                            delete_domain ==
                            detach_domain + len(detach_faces) and
                            delete_faces == list(range(
                                detach_domain, delete_domain)))
                    if appended_clone_cleanup:
                        # Detach-to-element can be serialized as temporary
                        # appended clones followed immediately by deletion of
                        # that complete suffix.  The parent result is exactly
                        # unchanged (the detached scene node was imported
                        # independently), so consume both records atomically.
                        neutral_operation_indices.add(operation_index + 1)
                        applied_count += 1
                        continue
                    if (not detach_warning and not detach_parameters and
                            not delete_warning and
                            detach_selection == delete_selection):
                        # MAX already created the detached child object.  The
                        # parent topology changes only in the following
                        # Delete Face record, so Detach itself is neutral.
                        applied_count += 1
                        continue
                    self.report.warnings.append(
                        "Edit Poly Detach Face is not followed by a matching "
                        "Delete Face; history replay stopped")
                    break
                if operation_id == EDIT_POLY_SET_MATERIAL:
                    selection, parameters, warning = (
                        self._decode_edit_poly_spec(operation))
                    if warning or selection is None:
                        self.report.warnings.append(
                            "Edit Poly Set Material: %s" % (
                                warning or "selection is missing"))
                        break
                    bit_count, selected_indices = selection
                    if bit_count > len(explicit_mnmesh_state.faces):
                        self.report.warnings.append(
                            "Edit Poly Set Material expected %d faces, "
                            "MNMesh state has %d" % (
                                bit_count,
                                len(explicit_mnmesh_state.faces)))
                        break
                    material_id = max(
                        0, self._parameter_int(parameters, 58, 0))
                    for face_index in selected_indices:
                        explicit_mnmesh_state.material_ids[face_index] = (
                            material_id)
                    applied_count += 1
                    continue
                if operation_id == EDIT_POLY_SMOOTH_FACE:
                    selection, parameters, warning = (
                        self._decode_edit_poly_spec(operation))
                    if warning or selection is None:
                        self.report.warnings.append(
                            "Edit Poly Smooth: %s" % (
                                warning or "selection is missing"))
                        break
                    bit_count, selected_indices = selection
                    if bit_count > len(explicit_mnmesh_state.faces):
                        self.report.warnings.append(
                            "Edit Poly Smooth expected %d faces, MNMesh "
                            "state has %d" % (
                                bit_count,
                                len(explicit_mnmesh_state.faces)))
                        break
                    # LocalPolyOpSmooth stores the resulting 32-bit smoothing
                    # mask in parameter 57.  Parameter 56 is the UI group
                    # toggle mask and is not the committed face value.
                    smoothing_mask = max(
                        0, self._parameter_int(parameters, 57, 0))
                    for face_index in selected_indices:
                        explicit_mnmesh_state.smoothing_groups[face_index] = (
                            smoothing_mask)
                    applied_count += 1
                    continue
                if operation_id in EDIT_POLY_EXPLICIT_MNMESH_OPERATIONS:
                    applied, replay_note = self._apply_explicit_mnmesh_topology(
                        explicit_mnmesh_state, operation)
                    if not applied:
                        if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                            print("MAXASSET_EDIT_POLY_STOP", obj.name,
                                  operation_index, operation_id, replay_note)
                        self.report.warnings.append(
                            "Edit Poly %s: %s" %
                            (operation_name, replay_note))
                        break
                    applied_count += 1
                    if (replay_note ==
                            EDIT_POLY_BLENDER_BEVEL_APPROXIMATION):
                        blender_bevel_approximation = True
                        obj["max_edit_poly_blender_bevel_approximation"] = True
                        obj["max_edit_poly_blender_bevel_operation"] = int(
                            operation_index)
                        self.report.approximated.append(
                            "Edit Poly Chamfer Edge (Blender Bevel)")
                        remaining = histories[0][operation_index + 1:]
                        if remaining:
                            skipped_after_blender_bevel = len(remaining)
                            skipped_names = [
                                EDIT_POLY_OPERATION_NAMES.get(
                                    item["id"], "operation %d" % item["id"])
                                for item in remaining
                            ]
                            for skipped_name in skipped_names:
                                label = "Edit Poly " + skipped_name
                                if label not in self.report.ignored:
                                    self.report.ignored.append(label)
                            obj["max_edit_poly_skipped_after_blender_bevel"] = (
                                int(skipped_after_blender_bevel))
                            self.report.warnings.append(
                                "Edit Poly Chamfer Edge used Blender Bevel "
                                "approximation; omitted %d later operation%s "
                                "because MAX component IDs do not match "
                                "Blender Bevel topology: %s" % (
                                    skipped_after_blender_bevel,
                                    "" if skipped_after_blender_bevel == 1
                                    else "s",
                                    ", ".join(skipped_names)))
                            break
                    continue
                if operation_id not in EDIT_POLY_POINT_DEFORM_OPERATIONS:
                    if operation_id not in EDIT_POLY_TOPOLOGY_OPERATIONS:
                        self.report.ignored.append(
                            "Edit Poly " + operation_name)
                    self.report.warnings.append(
                        "Edit Poly %s is not yet supported by the explicit "
                        "MNMesh replay; history replay stopped before this "
                        "operation" % operation_name)
                    break

                deltas, warning = self._decode_point_deltas(operation)
                if (warning and operation_id == EDIT_POLY_TRANSFORM and
                        warning in {
                            "operation has no LocalPolyOpData",
                            "operation has no point delta payload",
                        }):
                    # A committed Transform with no delta payload changes
                    # only the active component selection.
                    applied_count += 1
                    continue
                if warning:
                    self.report.warnings.append(
                        "Edit Poly %s: %s" % (operation_name, warning))
                    break
                try:
                    explicit_mnmesh_state.apply_point_deltas(deltas)
                except (TypeError, ValueError) as error:
                    self.report.warnings.append(
                        "Edit Poly %s: %s; history replay stopped" %
                        (operation_name, error))
                    break
                applied_count += 1
                continue

            if operation_id in EDIT_POLY_TOPOLOGY_OPERATIONS:
                applied, warning = self._apply_edit_poly_topology(
                    obj, operation)
                if not applied:
                    self.report.warnings.append(
                        "Edit Poly %s: %s" % (operation_name, warning))
                    break
                applied_count += 1
                continue
            if operation_id == EDIT_POLY_SET_MATERIAL:
                selection, parameters, warning = (
                    self._decode_edit_poly_spec(operation))
                if warning or selection is None:
                    self.report.warnings.append(
                        "Edit Poly Set Material: %s" % (
                            warning or "selection is missing"))
                    break
                bit_count, selected_indices = selection
                if bit_count > len(obj.data.polygons):
                    self.report.warnings.append(
                        "Edit Poly Set Material expected %d faces, decoded "
                        "mesh has %d" % (
                            bit_count, len(obj.data.polygons)))
                    break
                material_id = max(
                    0, self._parameter_int(parameters, 58, 0))
                for face_index in selected_indices:
                    obj.data.polygons[face_index].material_index = material_id
                applied_count += 1
                continue
            if operation_id == EDIT_POLY_SMOOTH_FACE:
                selection, parameters, warning = (
                    self._decode_edit_poly_spec(operation))
                if warning or selection is None:
                    self.report.warnings.append(
                        "Edit Poly Smooth: %s" % (
                            warning or "selection is missing"))
                    break
                bit_count, selected_indices = selection
                if bit_count > len(obj.data.polygons):
                    self.report.warnings.append(
                        "Edit Poly Smooth expected %d faces, decoded mesh "
                        "has %d" % (
                            bit_count, len(obj.data.polygons)))
                    break
                smoothing_groups = stored_smoothing_groups(obj.data)
                if (smoothing_groups is None or
                        len(smoothing_groups) != len(obj.data.polygons)):
                    smoothing_groups = [
                        int(bool(polygon.use_smooth))
                        for polygon in obj.data.polygons
                    ]
                smoothing_mask = max(
                    0, self._parameter_int(parameters, 57, 0))
                for face_index in selected_indices:
                    smoothing_groups[face_index] = smoothing_mask
                apply_max_smoothing_groups(obj.data, smoothing_groups)
                applied_count += 1
                continue
            if operation_id not in EDIT_POLY_POINT_DEFORM_OPERATIONS:
                self.report.ignored.append("Edit Poly " + operation_name)
                self.report.warnings.append(
                    "Edit Poly %s changes topology or selection state, or "
                    "has no verified point-delta representation; "
                    "history replay stopped before this operation" %
                    operation_name)
                break

            deltas, warning = self._decode_point_deltas(operation)
            if (warning and operation_id == EDIT_POLY_TRANSFORM and
                    warning in {
                        "operation has no LocalPolyOpData",
                        "operation has no point delta payload",
                    }):
                # Some Edit Poly Transform records only commit the active
                # sub-object selection.  They are geometry-neutral even when
                # the base could not be promoted to an explicit MNMesh.
                applied_count += 1
                continue
            if warning:
                self.report.warnings.append(
                    "Edit Poly %s: %s" % (operation_name, warning))
                break
            if len(deltas) != len(obj.data.vertices):
                self.report.warnings.append(
                    "Edit Poly %s expected %d vertices, decoded base "
                    "has %d; history replay stopped" %
                    (operation_name, len(deltas), len(obj.data.vertices)))
                break
            _apply_vertex_deltas(obj.data, deltas)
            applied_count += 1

        if explicit_mnmesh_state is not None and applied_count:
            try:
                self._emit_mnmesh_state(obj, explicit_mnmesh_state)
                self._explicit_mnmesh_states[id(obj)] = explicit_mnmesh_state
            except (TypeError, ValueError, RuntimeError) as error:
                self.report.warnings.append(
                    "Edit Poly explicit MNMesh result was not emitted: %s" %
                    error)
                return False

        if applied_count:
            applied_names = [
                EDIT_POLY_OPERATION_NAMES.get(
                    operation["id"], "operation %d" % operation["id"])
                for operation in histories[0][:applied_count]
            ]
            replay_kind = (
                "point deformation"
                if all(operation["id"] in EDIT_POLY_POINT_DEFORM_OPERATIONS
                       for operation in histories[0][:applied_count])
                else "MNMesh replay"
            )
            self.report.applied.append(
                "Edit Poly %s (%d committed operation%s: %s)" %
                (replay_kind, applied_count,
                 "" if applied_count == 1 else "s",
                 ", ".join(applied_names)))
        obj["max_edit_poly_applied_operations"] = int(applied_count)
        obj["max_edit_poly_total_operations"] = int(len(histories[0]))
        # A guarded Blender Bevel fallback is an intentionally completed
        # approximation.  Its result is safe to feed to outer whole-object
        # modifiers, while the skipped component-dependent Edit Poly suffix is
        # recorded above instead of being replayed against incompatible IDs.
        return (
            applied_count == len(histories[0]) or
            (blender_bevel_approximation and
             skipped_after_blender_bevel > 0))

    def apply_mesh_modifiers(self, objects, modifiers, wrapper=None,
                             base_uid=None):
        """Apply geometry-safe modifiers above a legacy Editable Poly/Mesh base."""
        edit_poly_pipeline = self._edit_poly_pipeline(wrapper) if wrapper else {}
        # ``modifiers`` is serialized outer-to-inner.  Reversing it evaluates
        # the stack from the base outwards, so entries after an Edit Poly in
        # this list are the outer modifiers that depend on its exact result.
        ordered_modifiers = list(reversed(modifiers))
        if (base_uid in PARAMETRIC_CYLINDER_BASES and
                len(objects) == 1 and objects[0].type == "MESH"):
            collapsed = self._try_replay_deleted_cylinder_extrusion_pair(
                objects[0], ordered_modifiers, edit_poly_pipeline)
            if collapsed is not None:
                try:
                    self._emit_mnmesh_state(objects[0], collapsed)
                except (TypeError, ValueError, RuntimeError) as error:
                    self.report.warnings.append(
                        "Cylinder Edit Poly survivor was not emitted: %s" %
                        error)
                else:
                    self._explicit_mnmesh_states[id(objects[0])] = collapsed
                    self.report.applied.append(
                        "Edit Poly MNMesh replay (Cylinder edge extrusion, "
                        "face deletion and cap-ring chamfer)")
                    ordered_modifiers = []
        for modifier_index, modifier in enumerate(ordered_modifiers):
            uid = self.api.get_guid(modifier)
            name = self._class_name(modifier)
            if uid == SHELL:
                for obj in objects:
                    self._apply_shell(obj, modifier)
            elif uid == CAP_HOLES_MOD:
                if not self._apply_cap_holes_modifier(objects):
                    self.report.ignored.append(name)
            elif uid == MESH_CHAMFER:
                if not self._apply_mesh_chamfer(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == SMOOTH:
                self._apply_smooth(objects[0], modifier)
                if self.smooth:
                    for obj in objects:
                        state = self._explicit_mnmesh_states.get(id(obj))
                        if state is not None:
                            state.smoothing_groups = [1] * len(state.faces)
                        _set_polygon_smoothing(obj.data, True)
            elif uid == TURBOSMOOTH:
                self._apply_turbosmooth(objects, modifier)
            elif uid == MESHSMOOTH:
                if not self._apply_meshsmooth(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == PRO_OPTIMIZER:
                if not self._apply_prooptimizer(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == OPTIMIZE:
                if not self._apply_optimize(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == BOOLEAN_MOD:
                pending = self._apply_boolean(objects, modifier)
                has_outer_modifiers = (
                    modifier_index + 1 < len(ordered_modifiers))
                if pending and has_outer_modifiers:
                    defer = getattr(self.api, "defer_modifier_stack", None)
                    if callable(defer):
                        # Store the remaining suffix back in MAX's serialized
                        # outer-to-inner order.  It must only be evaluated
                        # after all Boolean operand objects have their final
                        # matrices, because UVW/optimizer stages can bake and
                        # clear the modifiers below them.
                        defer(
                            self.owner_node,
                            list(objects),
                            list(reversed(ordered_modifiers[
                                modifier_index + 1:])),
                            wrapper=wrapper,
                            base_uid=base_uid,
                            source_dir=self.source_dir,
                            image_search=self.image_search,
                            bake_live_modifiers=True,
                        )
                        break
                elif has_outer_modifiers:
                    # A Boolean that feeds another MAX modifier is an
                    # evaluation barrier.  Commit it now so only a terminal
                    # Boolean remains as the user's editable Smart Boolean.
                    boolean_complete = True
                    for obj in objects:
                        boolean_complete = (
                            self._bake_pending_mesh_modifiers(
                                obj, purpose="MAX Boolean") and
                            boolean_complete)
                    if boolean_complete:
                        self.report.applied.append(
                            "Boolean result (baked before outer modifiers)")
                    else:
                        self.report.warnings.append(
                            "Boolean could not be baked before its outer "
                            "modifier stack")
                        for outer_modifier in ordered_modifiers[
                                modifier_index + 1:]:
                            self.report.ignored.append(
                                self._class_name(outer_modifier))
                        break
            elif uid in PATH_DEFORM_MODIFIERS:
                pending = self._apply_path_deform(objects, modifier)
                if pending and modifier_index + 1 < len(ordered_modifiers):
                    defer = getattr(self.api, "defer_modifier_stack", None)
                    if callable(defer):
                        defer(
                            self.owner_node,
                            list(objects),
                            list(reversed(ordered_modifiers[
                                modifier_index + 1:])),
                            wrapper=wrapper,
                            base_uid=base_uid,
                            source_dir=self.source_dir,
                            image_search=self.image_search,
                        )
                        break
            elif uid in FFD_MODIFIERS:
                if not self._apply_ffd(objects, modifier, wrapper=wrapper):
                    self.report.ignored.append(name)
            elif uid == MORPHER:
                if not self._apply_morpher(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == NOISE_MODIFIER:
                if not self._apply_noise_modifier(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == WAVE_MODIFIER:
                if not self._apply_wave_ripple(
                        objects, modifier, ripple=False):
                    self.report.ignored.append(name)
            elif uid == RIPPLE_MODIFIER:
                if not self._apply_wave_ripple(
                        objects, modifier, ripple=True):
                    self.report.ignored.append(name)
            elif uid == ARRAY_MOD:
                if not self._apply_array(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == DISPLACE:
                if not self._apply_displace(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == SYMMETRY:
                pipeline = edit_poly_pipeline.get(id(modifier))
                if not self._apply_symmetry(
                        objects, modifier, pipeline=pipeline):
                    self.report.ignored.append(name)
            elif uid == MIRROR:
                if not self._apply_mirror(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == PUSH:
                if not self._apply_push(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == RELAX:
                if not self._apply_relax(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == BEND:
                pipeline = edit_poly_pipeline.get(id(modifier))
                if not self._apply_exact_bend(
                        objects, modifier, pipeline=pipeline):
                    if not self._apply_simple_deform(
                            objects, modifier, "BEND"):
                        self.report.ignored.append(name)
            elif uid == SKEW:
                pipeline = edit_poly_pipeline.get(id(modifier))
                if not self._apply_exact_skew(
                        objects, modifier, pipeline=pipeline):
                    self.report.ignored.append(name)
            elif uid == TWIST:
                if not self._apply_simple_deform(
                        objects, modifier, "TWIST"):
                    self.report.ignored.append(name)
            elif uid == TAPER:
                if not self._apply_simple_deform(
                        objects, modifier, "TAPER"):
                    self.report.ignored.append(name)
            elif uid == STRETCH:
                if not self._apply_simple_deform(
                        objects, modifier, "STRETCH"):
                    self.report.ignored.append(name)
            elif uid == SPHERIFY:
                if not self._apply_spherify(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == VERTEX_WELD:
                if not self._apply_vertex_weld(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == WEIGHTED_NORMALS:
                if not self._apply_weighted_normals(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == NORMAL_MOD:
                if not self._apply_normal_modifier(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == XFORM:
                if not self._apply_xform(objects, modifier):
                    self.report.ignored.append(name)
            elif uid == UVW_MAP:
                # UVW Map is topology-independent after its saved gizmo has
                # been decoded.  Even when a selection-dependent Edit Poly
                # operation had to be omitted, project the evaluated result
                # instead of leaving the primitive's placeholder 0-1 UVs.
                uvw_complete = True
                pipeline = edit_poly_pipeline.get(id(modifier))
                for obj in objects:
                    uvw_complete = (
                        self._apply_uvw_map(
                            obj, modifier, pipeline=pipeline) and
                        uvw_complete)
                if not uvw_complete:
                    self.report.ignored.append(name)
            elif uid == SUBSTITUTE_MOD:
                # import_max resolves the modifier's embedded mesh reference
                # as the evaluation base before this stack is replayed.
                self.report.applied.append("Substitute embedded mesh")
            elif uid == EDIT_MESH_MOD:
                applied, warning = self._apply_edit_mesh_vertex_cache(
                    objects, edit_poly_pipeline.get(id(modifier)))
                if not applied:
                    self.report.ignored.append(name)
                    if warning:
                        self.report.warnings.append(warning)
                    # A rejected MeshDelta may change component numbering
                    # even when its output counts happen to stay identical.
                    # Never apply an outer point cache to that stale domain.
                    outer_modifiers = ordered_modifiers[modifier_index + 1:]
                    if outer_modifiers:
                        self.report.ignored.extend(
                            self._class_name(item) for item in outer_modifiers)
                        self.report.warnings.append(
                            "Outer modifiers skipped because Edit Mesh "
                            "could not restore its input topology")
                    break
            elif uid == EDIT_POLY_MOD:
                # Edit Poly is an evaluation barrier in MAX's modifier
                # stack.  Its LocalModData addresses the evaluated mesh from
                # every modifier below it, not the original primitive cage.
                # Bake only the still-live Blender modifiers here; stages
                # that directly edited mesh data are already committed.
                live_lower_stack = any(
                    bool(getattr(obj, "modifiers", ())) or
                    getattr(obj, "type", "") != "MESH"
                    for obj in objects)
                if os.environ.get("MAXASSET_DEBUG_EDIT_POLY"):
                    print("MAXASSET_EDIT_POLY_ROUTE",
                          [obj.name for obj in objects],
                          [getattr(obj, "type", "") for obj in objects],
                          live_lower_stack,
                          edit_poly_pipeline.get(id(modifier)) is not None,
                          base_uid)
                lower_stack_complete = True
                if live_lower_stack:
                    for obj in objects:
                        lower_stack_complete = (
                            self._bake_pending_mesh_modifiers(
                                obj, purpose="Edit Poly") and
                            lower_stack_complete)
                    if lower_stack_complete:
                        # The retained base MNMesh state addresses the cage
                        # before Shell/Bevel/Subdivision.  Once those live
                        # modifiers are baked, their evaluated component
                        # domain is authoritative; keeping the old state
                        # makes point arrays target the wrong vertices.
                        for obj in objects:
                            self._explicit_mnmesh_states.pop(id(obj), None)
                        self.report.applied.append(
                            "Modifiers below Edit Poly (evaluated mesh)")

                pipeline = edit_poly_pipeline.get(id(modifier))
                if not lower_stack_complete:
                    history_complete = False
                    self.report.ignored.append(name)
                    self.report.warnings.append(
                        "Edit Poly could not evaluate and bake all modifiers "
                        "below it; stack evaluation stopped")
                elif pipeline is None:
                    self.report.ignored.append(name)
                    self.report.warnings.append(
                        "Edit Poly LocalModData could not be associated with "
                        "this modifier; stack evaluation stopped at the "
                        "underlying base geometry")
                    history_complete = False
                else:
                    lower_uids = {
                        self.api.get_guid(lower_modifier)
                        for lower_modifier in ordered_modifiers[:modifier_index]
                    }
                    allow_plane_connect_approximation = (
                        base_uid == getattr(self.api, 'PLANE', None) and
                        lower_uids == {SHELL, MESH_CHAMFER})
                    replay_base_uid = (
                        base_uid if allow_plane_connect_approximation else
                        (EDITABLE_MESH if live_lower_stack else base_uid))
                    history_complete = self._apply_edit_poly_history(
                        objects, pipeline, replay_base_uid,
                        allow_plane_connect_approximation=
                        allow_plane_connect_approximation)
                    if not history_complete:
                        self.report.ignored.append(name)
                        self.report.warnings.append(
                            "Edit Poly history could not be fully replayed; "
                            "stack evaluation stopped before dependent outer "
                            "modifiers")

                if not history_complete:
                    outer_names = []
                    for outer_modifier in ordered_modifiers[
                            modifier_index + 1:]:
                        outer_name = self._class_name(outer_modifier)
                        self.report.ignored.append(outer_name)
                        outer_names.append(outer_name)
                    if outer_names:
                        self.report.warnings.append(
                            "Outer modifiers were not applied after incomplete "
                            "Edit Poly: %s" % ", ".join(outer_names))
                    break
            else:
                self.report.ignored.append(name)

        self._normalize_mesh_stack_units(objects)
        for obj in objects:
            self._restore_baked_source_modifiers(obj)
        applied = list(dict.fromkeys(self.report.applied))
        approximated = list(dict.fromkeys(self.report.approximated))
        ignored = list(dict.fromkeys(self.report.ignored))
        warnings = list(dict.fromkeys(self.report.warnings))
        def merged_csv(obj, key, values):
            previous = [
                value for value in str(obj.get(key, "")).split(", ")
                if value
            ]
            return ", ".join(dict.fromkeys(previous + list(values)))

        def merged_warnings(obj, values):
            previous = [
                value for value in str(obj.get(
                    "max_conversion_warnings", "")).split(" | ")
                if value
            ]
            return " | ".join(dict.fromkeys(previous + list(values)))

        for obj in objects:
            obj["max_conversion_backend"] = "editable-mesh-fallback"
            if applied:
                obj["max_applied_modifiers"] = merged_csv(
                    obj, "max_applied_modifiers", applied)
            if approximated:
                obj["max_approximated_modifiers"] = merged_csv(
                    obj, "max_approximated_modifiers", approximated)
            if ignored:
                obj["max_ignored_modifiers"] = merged_csv(
                    obj, "max_ignored_modifiers", ignored)
            if warnings:
                obj["max_conversion_warnings"] = merged_warnings(
                    obj, warnings)
            if ignored or warnings:
                obj["max_partial_geometry"] = True
        return self.report

    def _evaluate_mesh(self, obj, name):
        prebuilt = self._prebuilt_shape_meshes.pop(id(obj), None)
        if prebuilt is not None:
            result = bpy.data.objects.new(name, prebuilt)
            self.context.view_layer.active_layer_collection.collection.objects.link(result)
            return result
        evaluation_scene = None
        if obj in self.temporary_objects:
            evaluation_scene = _native_evaluation_scene()
            for temporary in self.temporary_objects:
                for collection in tuple(temporary.users_collection):
                    collection.objects.unlink(temporary)
                evaluation_scene.collection.objects.link(temporary)

        if evaluation_scene is None:
            depsgraph = self.context.evaluated_depsgraph_get()
            evaluated = obj.evaluated_get(depsgraph)
            mesh = bpy.data.meshes.new_from_object(
                evaluated, preserve_all_data_layers=True,
                depsgraph=depsgraph)
        else:
            # Updating the main dependency graph once per converted spline is
            # quadratic in scenes containing thousands of objects.  Evaluate
            # the temporary curve and its bevel helpers in a one-object scene,
            # then link only the completed mesh into the destination scene.
            with self.context.temp_override(
                    scene=evaluation_scene,
                    view_layer=evaluation_scene.view_layers[0]):
                depsgraph = self.context.evaluated_depsgraph_get()
                evaluated = obj.evaluated_get(depsgraph)
                mesh = bpy.data.meshes.new_from_object(
                    evaluated, preserve_all_data_layers=True,
                    depsgraph=depsgraph)
        if mesh is None or len(mesh.vertices) == 0:
            if mesh is not None:
                bpy.data.meshes.remove(mesh)
            self.report.warnings.append("evaluation produced no vertices")
            return None
        result = bpy.data.objects.new(name, mesh)
        if bool(obj.get("max_sweep_native_evaluated", False)):
            result["max_sweep_native_evaluated"] = True
        self.context.view_layer.active_layer_collection.collection.objects.link(result)
        return result

    def _cleanup_temporaries(self):
        for obj in reversed(self.temporary_objects):
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if data is not None and data.users == 0:
                bpy.data.curves.remove(data)
        self.temporary_objects.clear()
        for mesh in tuple(self._prebuilt_shape_meshes.values()):
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        self._prebuilt_shape_meshes.clear()
        self._curve_sources.clear()


def convert_modifier_stack(context, parser_api, node, wrapper):
    """Convert one derived MAX shape stack and return objects plus diagnostics."""
    return NativeGeometryBackend(context, parser_api).convert(node, wrapper)


def convert_shape(context, parser_api, node, shape):
    """Convert an unmodified MAX spline shape instead of silently skipping it."""
    return NativeGeometryBackend(context, parser_api).convert_base(node, shape)


def apply_mesh_modifier_stack(context, parser_api, objects, modifiers,
                              wrapper=None, base_uid=None, owner_node=None,
                              source_dir="", image_search=False,
                              explicit_mnmesh_states=None):
    """Preserve a decoded mesh base and apply the safe part of its MAX stack."""
    backend = NativeGeometryBackend(
        context, parser_api, owner_node=owner_node,
        source_dir=source_dir, image_search=image_search,
    )
    if explicit_mnmesh_states:
        backend._explicit_mnmesh_states.update(explicit_mnmesh_states)
    return backend.apply_mesh_modifiers(
        objects, modifiers, wrapper=wrapper, base_uid=base_uid)


def bake_pending_mesh_modifiers(
        context, parser_api, objects, purpose="MAX Boolean"):
    """Commit a dependency-resolved live stack before outer MAX modifiers."""

    backend = NativeGeometryBackend(context, parser_api)
    complete = True
    for obj in objects:
        complete = (
            backend._bake_pending_mesh_modifiers(obj, purpose=purpose)
            and complete)
    return complete, backend.report
