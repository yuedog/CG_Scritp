# SPDX-FileCopyrightText: 2023-2026 Sebastian Schrand
#                         2017-2022 Jens M. Plonka
#                         2005-2018 Philippe Lagadec
# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

# Import is based on using information from `olefile` IO source-code
# and the FreeCAD Autodesk 3DS Max importer ImportMAX.
#
# `olefile` (formerly OleFileIO_PL) is copyright Philippe Lagadec.
# (https://www.decalage.info)
#
# ImportMAX is copyright Jens M. Plonka.
# (https://www.github.com/jmplonka/Importer3D)

import io
import json
import mmap
import ntpath
import os
import re
import shutil
import sys
import tempfile
import bpy
import bmesh
import math
import zlib
import array
import struct
import mathutils
from collections import Counter
from pathlib import Path
from bpy_extras.node_shader_utils import PrincipledBSDFWrapper
from .material_graph import (
    canonical_height_bump,
    canonical_tangent_normal,
    evaluate_static_color,
    graph_has_height_normal,
    graph_has_tangent_normal,
    normalize_kind,
    normalize_renderer_bump_strength,
    scale_tangent_normal_graph,
    vray_tangent_normal_multiplier_divisor,
    vray_principled_base_color,
    vray_principled_infer_legacy_conductor,
    vray_principled_metal_base_color,
    vray_principled_metal_uses_reflection,
)
from .max_smoothing import (
    MAX_SMOOTHING_APPLIED,
    apply_max_smoothing_groups,
    fully_split_groups_use_angle_fallback,
)


###################
# DATA STRUCTURES #
###################

MAGIC = b'\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1'

MIN_FILE_SIZE = 1536
UNKNOWN_SIZE = 0x7FFFFFFF
MAXFILE_SIZE = 0x7FFFFFFFFFFFFFFF
MAXREGSECT = 0xFFFFFFFA  # (-6) maximum SECT
DIFSECT = 0xFFFFFFFC  # (-4) denotes a DIFAT sector in a FAT
FATSECT = 0xFFFFFFFD  # (-3) denotes a FAT sector in a FAT
ENDOFCHAIN = 0xFFFFFFFE  # (-2) end of a virtual stream chain
FREESECT = 0xFFFFFFFF  # (-1) unallocated sector
MAX_STREAM = 2  # element is a stream object
ROOT_STORE = 5  # element is a root storage
MN_DEAD = 0x02  # deleted MNMesh component slot retained as a tombstone

# This is intentionally an internal object-filter marker instead of a new
# settings tuple member.  ``settings`` is passed through a large amount of
# legacy geometry code and consists of ``(filename, object_filter, search)``.
# Keeping the opt-in flag on the existing filter makes foreground, archive and
# background imports share exactly the same topology contract without an API
# breaking tuple expansion.
PRESERVE_ORIGINAL_QUAD_TOPOLOGY_TOKEN = (
    '__MAXASSET_PRESERVE_ORIGINAL_QUAD_TOPOLOGY__')

# INode flags saved in the second DWORD of the 0x0960 parent record.  MAX
# also writes an empty 0x0975 marker for explicitly hidden nodes; keeping both
# forms makes the decoder work across old and current scene serializers.
MAX_NODE_GROUP_HEAD_FLAG = 0x00000040
MAX_NODE_GROUP_MEMBER_FLAG = 0x00000100
MAX_NODE_HIDDEN_FLAG = 0x00100000
MAX_LAYER_HIDDEN_FLAG = 0x00100000

# Small compressed MAX streams are cheaper to decode in memory. Large Scene
# streams are decoded straight into the user-selected Temporary Files folder,
# then memory-mapped for zero-copy chunk parsing. The disk ceiling matches the
# add-on's 128 GiB archive/cache policy while the ratio cap still rejects a
# maliciously small compressed stream expanding without bound.
MAX_IN_MEMORY_COMPRESSED_STREAM_SIZE = 256 * 1024 ** 2
MAX_IN_MEMORY_DECOMPRESSED_STREAM_SIZE = 4 * 1024 ** 3
MAX_DISK_DECOMPRESSED_STREAM_SIZE = 128 * 1024 ** 3
MAX_DECOMPRESSED_STREAM_RATIO = 256
MIN_TEMPORARY_DISK_RESERVE = 1024 ** 3

TYP_REFS = {0x9, 0x1040, 0x2034, 0x2035}
TYP_SHORT = {0x103, 0x105, 0x99C, 0x2500, 0x3005}
TYP_LINK = {0x1020, 0x1030, 0x1050, 0x1080, 0x3002, 0x4003}
TYP_NAME = {0x340, 0x456, 0x962, 0x10A0, 0x1010, 0x1230, 0x4001}
TYP_ARRAY = {0x102, 0x96A, 0x96B, 0x96C, 0x9ED, 0x2501, 0x2503, 0x2504, 0x2505, 0x2511}
BULK_NUMERIC_TYPES = TYP_REFS | TYP_SHORT | TYP_ARRAY
# These legacy mesh-cache acceleration tables serialize one tiny nested chunk
# per point/flag.  The importer never consumes either table (authoritative
# geometry comes from the packed 0x0100/0x010A/0x011A/0x0128/0x012B chunks),
# while materialising them can create tens of millions of Python objects in a
# large architectural scene.  Keep their container record for diagnostics but
# leave the payload on the mmap-backed temporary file.
IGNORED_HEAVY_SCENE_CONTAINERS = {0x0300, 0x23A0}
# NodeMonitor is a ReferenceMaker used by MAX plug-ins to watch another scene
# node.  Some production files retain hundreds of thousands of these transient
# helpers (one supplied scene contains 235,257), even though they are not
# renderable and the importer never consumes their monitored references.
# Keep each top-level placeholder so every serialized reference index remains
# stable, but do not expand its four tiny children into nearly a million Python
# chunk objects.
NODE_MONITOR_GUID = 0x19033FD218F81903
IGNORED_HEAVY_SCENE_CLASS_GUIDS = {NODE_MONITOR_GUID}
UNPACK_BOX_DATA = struct.Struct('<HIHHBff').unpack_from  # Index, int, 2short, byte, 2float
UNPACK_U8 = struct.Struct('<B').unpack_from
UNPACK_U16 = struct.Struct('<H').unpack_from
UNPACK_2U16 = struct.Struct('<2H').unpack_from
UNPACK_U32 = struct.Struct('<I').unpack_from
UNPACK_2U32 = struct.Struct('<2I').unpack_from
UNPACK_3U32 = struct.Struct('<3I').unpack_from
UNPACK_F32 = struct.Struct('<f').unpack_from
UNPACK_2F32 = struct.Struct('<2f').unpack_from
UNPACK_3F32 = struct.Struct('<3f').unpack_from
UNPACK_CHUNK_HEADER = struct.Struct('<Hi').unpack_from
UNPACK_I64 = struct.Struct('<q').unpack_from
INVALID_NAME = re.compile('^[0-9].*')

FLOAT_POINT = 0x71F11549498702E7  # Float Wire
MATRIX_POS = 0xFFEE238A118F7E02  # Position XYZ
MATRIX_ROT = 0x3A90416731381913  # Rotation Wire
MATRIX_SCL = 0xFEEE238B118F7C01  # Scale XYZ
POSITION_LIST = 0x4B4B1002
ROTATION_LIST = 0x4B4B1003
SCALE_LIST = 0x4B4B1004
BIPED_OBJ = 0x0000000000009125  # Biped Object
BIPED_ANIM = 0x78C6B2A6B147369  # Biped SubAnim
EDIT_MESH = 0x00000000E44F10B3  # Editable Mesh
EDIT_POLY = 0x192F60981BF8338D  # Editable Poly
TUBE = 0x0000000000007B21  # Tube (language-independent built-in Class_ID)
POLY_MESH = 0x000000005D21369A  # PolyMeshObject
SUBSTITUTE_MOD = 0x502F1BF676234998  # Substitute modifier
LAYER_MTL = 0x8425554E65486584  # CoronaLayeredMtl
CORO_SELECT_MTL = 0xC319F213C74E9F94  # CoronaSelectMtl
COPHY_MTL = 0x871517206912AB89  # CoronaPhysicalMtl
SURF_MTL = 0x62F74B4C7E73161F  # Standard Surface
SKIN_MTL = 0x44CFDE95bEC41C73  # CoronaSkinMtl
HAIR_MTL = 0xCA41F54622C05DD6  # CoronaHairMtl
RAYT_MTL = 0x329B106E27190FF4  # RaytraceMtl
PHYS_MTL = 0xDEADC0013D6B1CEC  # PhysicalMtl
CORO_MTL = 0x448931DD70BE6506  # CoronaMtl
CORO_BITMAP = 0x65484244ABBA5784  # CoronaBitmap
BITMAP_TEX = 0x0000000000000240  # 3ds Max Bitmap / Bitmaptexture
CORO_NORMAL = 0xCC18437C2870CEAA  # CoronaNormal
CORO_COLOR_CORRECT = 0x3784390081426DC9  # CoronaColorCorrect
CORO_COLOR = 0x372362D468426DCA  # CoronaColor
CORO_WIRE = 0x321045B46520786F  # CoronaWire
CORO_AO = 0x404B4B5926EA4249  # CoronaAO
VRAY_DIRT = 0x090D5EA42F567899  # VRayDirt
VRAY_COLOR = 0x73B75D7F58F82B74  # VRayColor
VRAY_COMP_TEX = 0x2AF82B3C20D9613E  # VRayCompTex / TexCompMax
COLOR_MAP = 0x13F6A914139F22C6  # native 3ds Max ColorMap
VRAY_NORMAL_MAP = 0x72057C2F71FA6E51  # VRayNormalMap
VRAY_HDRI = 0x02C1017D6769144B  # legacy VRayHDRI
CORO_TRIPLANAR = 0x030C4BDEFF299530  # CoronaTriplanar
CORO_MIX = 0x3FFFAAB46847286F  # CoronaMix
CORO_LIGHT_MTL = 0x500D509353B7717A  # CoronaLightMtl
CORO_RAYSWITCH_MTL = 0xABE651DE6816116A  # CoronaRaySwitchMtl
COLOR_CORRECTION = 0x00000000000002D0  # 3ds Max Color Correction
MIX_TEX = 0x0000000000000230  # 3ds Max Mix map
VERTEX_COLOR = 0x0000000000934851  # 3ds Max Vertex Color map
FALLOFF_TEX = 0x000000006EC3730C  # 3ds Max Falloff map
COMPOSITE_TEX = 0x0000000000000280  # 3ds Max Composite map
RGB_MULTIPLY_TEX = 0x0000000000000290  # 3ds Max RGB Multiply map
OUTPUT_TEX = 0x00000000000002B0  # 3ds Max Output map
GRADIENT_TEX = 0x0000000000000270  # 3ds Max Gradient map
# Native Gradient Ramp uses a plug-in Class_ID rather than the legacy
# Gradient map's built-in id.  Localised MAX installations may save only a
# translated class name (for example ``渐变坡度``), so class-name matching is
# not sufficient for this map.
GRADIENT_RAMP_TEX = 0x43383A511DEC5B86  # 3ds Max Gradient Ramp map
CELLULAR_TEX = 0x111940BBC90017A5  # 3ds Max Cellular map
NOISE_TEX = 0x0000000000000234  # 3ds Max Noise map
TILES_TEX = 0x69664CDC64035FB9  # 3ds Max Tiles / Bricks map
DOUBLE_SIDED_MTL = 0x0000000000000210  # 3ds Max Double Sided material
BLEND_MTL = 0x0000000000000250  # 3ds Max Blend material
ARCH_MTL = 0x4A16365470B05735  # ArchMtl
VRAY_MTL = 0x7034695C37BF3F2F  # VRayMtl
VRAY_LIGHT_MTL = 0x3F5B39B97CCF263E  # VRayLightMtl
VRAY_MTL_WRAPPER = 0x3A5F44B6409517DF  # VRayMtlWrapper
VRAY_OVERRIDE_MTL = 0x54E217EB15D20E6B  # VRayOverrideMtl
VRAY_BLEND_MTL = 0x0F436E313DA0041B  # VRayBlendMtl
VTWO_MTL = 0x11731B4B6066686A  # VRay2SidedMtl
SHEL_MTL = 0x0000000046EE536A  # Shellac
BOOLEAN = 0x1BBAC5F7BC209AF  # Boolean3 / current Boolean compound object
LEGACY_BOOLEAN = 0x1C596B1A51DB4F2F  # legacy Boolean compound object
DUMMY = 0x0000000000876234  # Dummy
PLANE = 0x77566F65081F1DFC  # Plane
CONE = 0x00000000A86C23DD  # Cone
CHAMFER_BOX = 0x48EA0F971AD73F40  # ChamferBox extended primitive
CHAMFER_CYLINDER = 0x21A446A17B9A546E  # ChamferCyl extended primitive
CAPSULE = 0x79C939A96D3D77AC  # Capsule extended primitive
C_SCATTER = 0x325E522063B20069  # Chaos Scatter
CORONA_LIGHT = 0x294C5879423045E5
CORONA_SUN = 0x09CF576F7C3A3C80
CORONA_SKY = 0x4CAB7AC159577962
VRAY_LIGHT = 0x5FD602DF3C5575A1
VRAY_SUN = 0x7D993776732C0383
FREE_CAMERA = 0x0000000000001001
TARGET_CAMERA = 0x0000000000001002
PHYSICAL_CAMERA = 0x28E8008D46697218
# V-Ray's legacy Max Physical Camera plug-in is a separate Camera super-class
# (rather than 3ds Max's built-in Physical Camera class above).  Treating it
# as generic geometry left it out of the scene completely.
VRAY_PHYSICAL_CAMERA = 0x4F6513BE405E3FEE
# Corona Camera is a plug-in Camera super-class, rather than a Physical Camera
# wrapper.  It must be dispatched before generic geometry handling so its
# transform and target controller are retained.
CORONA_CAMERA = 0x654834CCA5843284
CAMERA_TARGET = 0x0000000000001020
LOOK_AT_CONTROLLER = 0x0000000000002006
PATH_CONSTRAINT = 0x0000000000002011
LOOK_AT_CONSTRAINT = 0x0000000000002021
CAMERA_CLASSES = frozenset({
    FREE_CAMERA, TARGET_CAMERA, PHYSICAL_CAMERA, VRAY_PHYSICAL_CAMERA,
    CORONA_CAMERA,
})
OMNI_LIGHT = 0x0000000000001011
TARGET_SPOT_LIGHT = 0x0000000000001012
FREE_DIRECT_LIGHT = 0x0000000000001013
FREE_SPOT_LIGHT = 0x0000000000001014
TARGET_DIRECT_LIGHT = 0x0000000000001015
STANDARD_LIGHTS = frozenset({
    OMNI_LIGHT, TARGET_SPOT_LIGHT, FREE_DIRECT_LIGHT,
    FREE_SPOT_LIGHT, TARGET_DIRECT_LIGHT,
})


def _max_path_name(value):
    """Return a serialized MAX path basename on every host platform."""

    if value is None:
        return ""
    try:
        value = os.fsdecode(os.fspath(value))
    except TypeError:
        value = str(value)
    return ntpath.basename(value)


def _max_path_stem(value):
    """Return a serialized MAX path stem using Windows path semantics."""

    return Path(_max_path_name(value)).stem
VRAY_IES = 0x7EC44F312EAF2F07
RENDERER_LIGHTS = frozenset({
    CORONA_LIGHT, CORONA_SUN, VRAY_LIGHT, VRAY_SUN, VRAY_IES,
})

SKIPPABLE = {
    0x0000000000001040: 'Line',
    0x0000000000001065: 'Rectangle',
    0x0000000000001097: 'Ellipse',
    0x0000000000001999: 'Circle',
    0x0000000000002013: 'Point',
    0x05622B0D69011E82: 'Compass',
    0x12A822FB76A11646: 'CV Surface',
    0x1EB3430074F93B07: 'Particle View',
    0x2ECCA84028BF6E8D: 'Bone',
    0x3BDB0E0C628140F6: 'VRayPlane',
    0x4E9B599047DB14EF: 'Slider',
    0x522E47057BF61478: 'Sky',
}

CONFIG = []
CLS_DATA = []
DLL_DIR_LIST = []
CLS_DIR3_LIST = []
VID_PST_QUE = []
SCENE_LIST = []

object_list = []
parent_dict = {}
matrix_dict = {}
texture_graph_cache = {}
texture_graph_stats = {}
material_cache = {}
deferred_boolean_modifiers = []
deferred_modifier_stacks = []
deferred_camera_targets = []
deferred_path_deform_modifiers = []
deferred_morpher_channels = []
deferred_scene_constraints = []
geometry_instance_cache = {}
geometry_reference_cache = {}

PENDING_WORLD_ENVIRONMENT_KEY = 'maxasset_pending_world_environment'
WORLD_ENVIRONMENT_SCHEMA = 1
RENDER_ENVIRONMENT = 0x00000000EE448B23

SMART_BOOLEAN_MIN_VERSION = (4, 5, 0)
SMART_BOOLEAN_GROUP_SOURCE_NAME = "Smarter Boolean"
SMART_BOOLEAN_RESOURCE = os.path.join(
    os.path.dirname(__file__), "resources", "smart_boolean.blend")
SMART_BOOLEAN_TAG = "maxasset_resource_id"
SMART_BOOLEAN_RESOURCE_ID = "smart_boolean_v3"

CURVE_TO_MESH_MIN_VERSION = (4, 5, 0)
CURVE_TO_MESH_GROUP_SOURCE_NAME = "Curve to Mesh"
CURVE_TO_MESH_RESOURCE = os.path.join(
    os.path.dirname(__file__), "resources", "curve_to_mesh.blend")
CURVE_TO_MESH_RESOURCE_ID = "curve_to_mesh_v1"


def _use_smart_boolean_modifier():
    """Use the bundled Geometry Nodes Boolean on supported Blender builds."""

    return tuple(bpy.app.version[:3]) >= SMART_BOOLEAN_MIN_VERSION


def _smart_boolean_group_is_compatible(group):
    """Return whether a node group exposes the bundled Boolean interface."""

    if (group is None or
            getattr(group, 'bl_idname', '') != 'GeometryNodeTree' or
            not bool(getattr(group, 'is_modifier', False))):
        return False
    try:
        inputs = {
            item.identifier: item.socket_type
            for item in group.interface.items_tree
            if getattr(item, 'item_type', '') == 'SOCKET' and
            getattr(item, 'in_out', '') == 'INPUT'
        }
    except (AttributeError, ReferenceError, RuntimeError):
        return False
    return (
        inputs.get('Socket_0') == 'NodeSocketGeometry' and
        inputs.get('Socket_4') == 'NodeSocketMenu' and
        inputs.get('Socket_6') == 'NodeSocketMenu' and
        inputs.get('Socket_3') == 'NodeSocketObject' and
        inputs.get('Socket_5') == 'NodeSocketCollection'
    )


def _load_smart_boolean_group():
    """Load the bundled 4.5+ Smarter Boolean group once per Blender file."""

    if not _use_smart_boolean_modifier():
        return None

    # Do not retain a module-global RNA pointer: read_factory_settings() and
    # opening another .blend remove data-blocks without reloading the add-on.
    for group in bpy.data.node_groups:
        try:
            if (group.get(SMART_BOOLEAN_TAG) == SMART_BOOLEAN_RESOURCE_ID and
                    _smart_boolean_group_is_compatible(group)):
                if getattr(group, 'asset_data', None) is not None:
                    group.asset_clear()
                group.use_fake_user = True
                return group
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue

    if not os.path.isfile(SMART_BOOLEAN_RESOURCE):
        return None
    loaded_groups = []
    try:
        with bpy.data.libraries.load(
                SMART_BOOLEAN_RESOURCE, link=False) as (source, target):
            if SMART_BOOLEAN_GROUP_SOURCE_NAME not in source.node_groups:
                return None
            target.node_groups = [SMART_BOOLEAN_GROUP_SOURCE_NAME]
            loaded_groups = target.node_groups
    except (OSError, RuntimeError, ValueError):
        return None

    group = loaded_groups[0] if loaded_groups else None
    if not _smart_boolean_group_is_compatible(group):
        if group is not None:
            try:
                bpy.data.node_groups.remove(group)
            except (ReferenceError, RuntimeError, TypeError):
                pass
        return None
    try:
        group[SMART_BOOLEAN_TAG] = SMART_BOOLEAN_RESOURCE_ID
        if getattr(group, 'asset_data', None) is not None:
            group.asset_clear()
        group.use_fake_user = True
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    return group


def _curve_to_mesh_group_is_compatible(group):
    if (group is None or
            getattr(group, 'bl_idname', '') != 'GeometryNodeTree' or
            not bool(getattr(group, 'is_modifier', False))):
        return False
    try:
        inputs = {
            item.identifier: item.socket_type
            for item in group.interface.items_tree
            if getattr(item, 'item_type', '') == 'SOCKET' and
            getattr(item, 'in_out', '') == 'INPUT'
        }
    except (AttributeError, ReferenceError, RuntimeError):
        return False
    return (
        inputs.get('Socket_0') == 'NodeSocketGeometry' and
        inputs.get('Socket_8') == 'NodeSocketMenu' and
        inputs.get('Socket_5') == 'NodeSocketObject' and
        inputs.get('Socket_3') == 'NodeSocketBool' and
        inputs.get('Socket_2') == 'NodeSocketBool' and
        inputs.get('Socket_6') == 'NodeSocketInt' and
        inputs.get('Socket_7') == 'NodeSocketFloat'
    )


def _load_curve_to_mesh_group():
    """Load the user-authored renderable-spline node group once."""

    if tuple(bpy.app.version[:3]) < CURVE_TO_MESH_MIN_VERSION:
        return None
    for group in bpy.data.node_groups:
        try:
            if (group.get(SMART_BOOLEAN_TAG) == CURVE_TO_MESH_RESOURCE_ID and
                    _curve_to_mesh_group_is_compatible(group)):
                if getattr(group, 'asset_data', None) is not None:
                    group.asset_clear()
                group.use_fake_user = True
                return group
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    if not os.path.isfile(CURVE_TO_MESH_RESOURCE):
        return None
    loaded = []
    try:
        with bpy.data.libraries.load(
                CURVE_TO_MESH_RESOURCE, link=False) as (source, target):
            if CURVE_TO_MESH_GROUP_SOURCE_NAME not in source.node_groups:
                return None
            target.node_groups = [CURVE_TO_MESH_GROUP_SOURCE_NAME]
            loaded = target.node_groups
    except (OSError, RuntimeError, ValueError):
        return None
    group = loaded[0] if loaded else None
    if not _curve_to_mesh_group_is_compatible(group):
        if group is not None:
            try:
                bpy.data.node_groups.remove(group)
            except (ReferenceError, RuntimeError, TypeError):
                pass
        return None
    try:
        group[SMART_BOOLEAN_TAG] = CURVE_TO_MESH_RESOURCE_ID
        if getattr(group, 'asset_data', None) is not None:
            group.asset_clear()
        group.use_fake_user = True
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    return group


def _set_geometry_nodes_input(modifier, identifier, value):
    """Set one Geometry Nodes modifier input on Blender 4.5 through 5.2+."""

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
        return True
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False


def create_curve_to_mesh_modifier(owner_object, descriptor):
    """Recreate MAX Spline Rendering with the bundled node group."""

    if getattr(owner_object, 'type', None) != 'CURVE':
        return None
    group = _load_curve_to_mesh_group()
    if group is None:
        return None

    descriptor = dict(descriptor or {})
    modifier = owner_object.modifiers.new(
        str(descriptor.get('name') or 'MAX Curve to Mesh'), 'NODES')
    modifier.node_group = group
    modifier.show_viewport = bool(descriptor.get('show_viewport', True))
    modifier.show_render = bool(descriptor.get('show_render', True))
    try:
        modifier.show_in_editmode = modifier.show_viewport
    except (AttributeError, TypeError, ValueError):
        pass

    values = {
        'Socket_3': bool(descriptor.get('even_curve', False)),
        'Socket_2': bool(descriptor.get('fill_caps', True)),
        'Socket_6': max(3, min(512, int(descriptor.get('resolution', 12)))),
        'Socket_7': max(0.0, float(descriptor.get('radius', 0.0))),
    }
    if not all(
            _set_geometry_nodes_input(modifier, identifier, value)
            for identifier, value in values.items()):
        try:
            owner_object.modifiers.remove(modifier)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
        return None

    for key in ('radius', 'resolution', 'fill_caps', 'even_curve',
                'show_viewport', 'show_render', 'profile_angle'):
        try:
            modifier['max_' + key] = descriptor.get(key)
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return modifier


MAX_PATH_DEFORM_GROUP_TAG = 'maxasset_path_deform_group'
MAX_PATH_DEFORM_GROUP_VERSION = 2
MAX_SHARED_INSTANCE_GROUP_TAG = 'maxasset_shared_instance_group'
MAX_SHARED_INSTANCE_GROUP_VERSION = 1


def _max_path_deform_group(axis, flip):
    """Create a reusable Geometry Nodes equivalent of MAX Path Deform."""

    axis = axis if axis in {0, 1, 2} else 2
    axis_name = 'XYZ'[axis]
    group_name = 'MAX Path Deform %s%s' % (
        '-' if flip else '+', axis_name)
    existing = bpy.data.node_groups.get(group_name)
    if (existing is not None and
            existing.get(MAX_PATH_DEFORM_GROUP_TAG) ==
            '%d:%d:%d' % (
                MAX_PATH_DEFORM_GROUP_VERSION, axis, int(flip))):
        return existing
    try:
        group = bpy.data.node_groups.new(group_name, 'GeometryNodeTree')
        interface = group.interface
        interface.new_socket(
            name='Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
        interface.new_socket(
            name='Curve', in_out='INPUT', socket_type='NodeSocketObject')
        for name, subtype, default in (
                ('Percent', 'FACTOR', 0.0),
                ('Stretch', 'FACTOR', 1.0),
                ('Auto Amount', 'FACTOR', 1.0),
                ('Rotation', 'ANGLE', 0.0),
                ('Twist', 'ANGLE', 0.0),
                ('X Offset', 'DISTANCE', 0.0),
                ('Y Offset', 'DISTANCE', 0.0),
                ('Z Offset', 'DISTANCE', 0.0)):
            socket = interface.new_socket(
                name=name, in_out='INPUT', socket_type='NodeSocketFloat')
            socket.default_value = default
            socket.subtype = subtype
        auto_stretch_socket = interface.new_socket(
            name='Auto Stretch', in_out='INPUT',
            socket_type='NodeSocketBool')
        auto_stretch_socket.default_value = False
        interface.new_socket(
            name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')

        nodes = group.nodes
        links = group.links
        group_input = nodes.new('NodeGroupInput')
        group_output = nodes.new('NodeGroupOutput')
        group_input.location = (-1100.0, 0.0)
        group_output.location = (900.0, 0.0)
        position = nodes.new('GeometryNodeInputPosition')
        separate_position = nodes.new('ShaderNodeSeparateXYZ')
        links.new(position.outputs['Position'], separate_position.inputs['Vector'])
        bounds = nodes.new('GeometryNodeBoundBox')
        links.new(group_input.outputs['Geometry'], bounds.inputs['Geometry'])
        separate_min = nodes.new('ShaderNodeSeparateXYZ')
        separate_max = nodes.new('ShaderNodeSeparateXYZ')
        links.new(bounds.outputs['Min'], separate_min.inputs['Vector'])
        links.new(bounds.outputs['Max'], separate_max.inputs['Vector'])

        component_names = ('X', 'Y', 'Z')
        transverse = [index for index in range(3) if index != axis]
        axis_component = component_names[axis]
        axis_offset_socket = group_input.outputs[
            component_names[axis] + ' Offset']
        add_axis_offset = nodes.new('ShaderNodeMath')
        add_axis_offset.operation = 'ADD'
        links.new(separate_position.outputs[axis_component],
                  add_axis_offset.inputs[0])
        links.new(axis_offset_socket, add_axis_offset.inputs[1])
        extent = nodes.new('ShaderNodeMath')
        extent.operation = 'SUBTRACT'
        links.new(separate_max.outputs[axis_component], extent.inputs[0])
        links.new(separate_min.outputs[axis_component], extent.inputs[1])
        curve_info = nodes.new('GeometryNodeObjectInfo')
        curve_info.transform_space = 'RELATIVE'
        links.new(group_input.outputs['Curve'], curve_info.inputs['Object'])
        curve_length = nodes.new('GeometryNodeCurveLength')
        links.new(curve_info.outputs['Geometry'], curve_length.inputs['Curve'])

        manual_factor = nodes.new('ShaderNodeMath')
        manual_factor.operation = 'DIVIDE'
        links.new(add_axis_offset.outputs[0], manual_factor.inputs[0])
        links.new(curve_length.outputs['Length'], manual_factor.inputs[1])
        manual_stretch = nodes.new('ShaderNodeMath')
        manual_stretch.operation = 'MULTIPLY'
        links.new(manual_factor.outputs[0], manual_stretch.inputs[0])
        links.new(group_input.outputs['Stretch'], manual_stretch.inputs[1])
        auto_factor = nodes.new('ShaderNodeMath')
        auto_factor.operation = 'DIVIDE'
        links.new(add_axis_offset.outputs[0], auto_factor.inputs[0])
        links.new(extent.outputs[0], auto_factor.inputs[1])
        inverse_auto = nodes.new('ShaderNodeMath')
        inverse_auto.operation = 'SUBTRACT'
        inverse_auto.inputs[0].default_value = 1.0
        links.new(group_input.outputs['Auto Amount'], inverse_auto.inputs[1])
        manual_mix = nodes.new('ShaderNodeMath')
        manual_mix.operation = 'MULTIPLY'
        links.new(manual_stretch.outputs[0], manual_mix.inputs[0])
        links.new(inverse_auto.outputs[0], manual_mix.inputs[1])
        auto_mix = nodes.new('ShaderNodeMath')
        auto_mix.operation = 'MULTIPLY'
        links.new(auto_factor.outputs[0], auto_mix.inputs[0])
        links.new(group_input.outputs['Auto Amount'], auto_mix.inputs[1])
        auto_blend = nodes.new('ShaderNodeMath')
        auto_blend.operation = 'ADD'
        links.new(manual_mix.outputs[0], auto_blend.inputs[0])
        links.new(auto_mix.outputs[0], auto_blend.inputs[1])
        auto_switch = nodes.new('GeometryNodeSwitch')
        auto_switch.input_type = 'FLOAT'
        links.new(group_input.outputs['Auto Stretch'], auto_switch.inputs['Switch'])
        links.new(manual_stretch.outputs[0], auto_switch.inputs['False'])
        links.new(auto_blend.outputs[0], auto_switch.inputs['True'])

        # MAX Percent offsets the result along the curve.  In ordinary mode
        # local axis distance is converted by the real curve length; only
        # Auto Stretch normalizes it by the object's axis extent.
        shifted = nodes.new('ShaderNodeMath')
        shifted.operation = 'ADD'
        links.new(auto_switch.outputs['Output'], shifted.inputs[0])
        links.new(group_input.outputs['Percent'], shifted.inputs[1])
        factor_socket = shifted.outputs[0]
        if flip:
            reverse = nodes.new('ShaderNodeMath')
            reverse.operation = 'SUBTRACT'
            reverse.inputs[0].default_value = 1.0
            links.new(factor_socket, reverse.inputs[1])
            factor_socket = reverse.outputs[0]

        sample = nodes.new('GeometryNodeSampleCurve')
        sample.mode = 'FACTOR'
        links.new(curve_info.outputs['Geometry'], sample.inputs['Curves'])
        links.new(factor_socket, sample.inputs['Factor'])
        binormal = nodes.new('ShaderNodeVectorMath')
        binormal.operation = 'CROSS_PRODUCT'
        links.new(sample.outputs['Tangent'], binormal.inputs[0])
        links.new(sample.outputs['Normal'], binormal.inputs[1])

        cross_vectors = []
        for vector_socket, component_index in (
                (sample.outputs['Normal'], transverse[0]),
                (binormal.outputs['Vector'], transverse[1])):
            add_offset = nodes.new('ShaderNodeMath')
            add_offset.operation = 'ADD'
            links.new(separate_position.outputs[component_names[component_index]],
                      add_offset.inputs[0])
            links.new(group_input.outputs[
                component_names[component_index] + ' Offset'],
                add_offset.inputs[1])
            scale = nodes.new('ShaderNodeVectorMath')
            scale.operation = 'SCALE'
            links.new(vector_socket, scale.inputs[0])
            links.new(add_offset.outputs[0], scale.inputs['Scale'])
            cross_vectors.append(scale.outputs['Vector'])
        cross_offset = nodes.new('ShaderNodeVectorMath')
        cross_offset.operation = 'ADD'
        links.new(cross_vectors[0], cross_offset.inputs[0])
        links.new(cross_vectors[1], cross_offset.inputs[1])

        twist_amount = nodes.new('ShaderNodeMath')
        twist_amount.operation = 'MULTIPLY'
        links.new(group_input.outputs['Twist'], twist_amount.inputs[0])
        links.new(factor_socket, twist_amount.inputs[1])
        total_rotation = nodes.new('ShaderNodeMath')
        total_rotation.operation = 'ADD'
        links.new(group_input.outputs['Rotation'], total_rotation.inputs[0])
        links.new(twist_amount.outputs[0], total_rotation.inputs[1])
        rotate = nodes.new('ShaderNodeVectorRotate')
        rotate.rotation_type = 'AXIS_ANGLE'
        links.new(cross_offset.outputs['Vector'], rotate.inputs['Vector'])
        links.new(sample.outputs['Tangent'], rotate.inputs['Axis'])
        links.new(total_rotation.outputs[0], rotate.inputs['Angle'])
        deformed_position = nodes.new('ShaderNodeVectorMath')
        deformed_position.operation = 'ADD'
        links.new(sample.outputs['Position'], deformed_position.inputs[0])
        links.new(rotate.outputs['Vector'], deformed_position.inputs[1])
        set_position = nodes.new('GeometryNodeSetPosition')
        links.new(group_input.outputs['Geometry'], set_position.inputs['Geometry'])
        links.new(deformed_position.outputs['Vector'],
                  set_position.inputs['Position'])
        links.new(set_position.outputs['Geometry'], group_output.inputs['Geometry'])
        group[MAX_PATH_DEFORM_GROUP_TAG] = '%d:%d:%d' % (
            MAX_PATH_DEFORM_GROUP_VERSION, axis, int(flip))
        group.use_fake_user = True
        return group
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        try:
            if 'group' in locals():
                bpy.data.node_groups.remove(group, do_unlink=True)
        except (ReferenceError, RuntimeError):
            pass
        return None


def _path_deform_input_identifier(group, name):
    try:
        return next(
            item.identifier for item in group.interface.items_tree
            if getattr(item, 'in_out', None) == 'INPUT' and item.name == name)
    except (AttributeError, StopIteration):
        return None


def _max_shared_instance_group():
    """Return the live proxy used for one shared MAX object pipeline.

    MAX instances share the complete object pipeline (base object and object-
    space modifiers); their individual node PRS is applied only afterwards.
    Blender mesh data can be linked, but Blender modifier stacks are owned by
    Objects and are otherwise evaluated independently.  Object Info in
    ORIGINAL space gives a proxy the source object's evaluated *local*
    geometry, so every instance keeps its own PRS without rerunning the source
    Array/Path Deform/FFD/Subdivision stack or making world placement affect
    an object-space modifier.
    """

    group_name = 'MAX Shared Instance Stack'
    tag = str(MAX_SHARED_INSTANCE_GROUP_VERSION)
    existing = bpy.data.node_groups.get(group_name)
    if (existing is not None and
            existing.get(MAX_SHARED_INSTANCE_GROUP_TAG) == tag):
        return existing
    try:
        group = bpy.data.node_groups.new(group_name, 'GeometryNodeTree')
        source_socket = group.interface.new_socket(
            name='Source', in_out='INPUT', socket_type='NodeSocketObject')
        group.interface.new_socket(
            name='Geometry', in_out='OUTPUT',
            socket_type='NodeSocketGeometry')
        group_input = group.nodes.new('NodeGroupInput')
        group_input.location = (-360.0, 0.0)
        object_info = group.nodes.new('GeometryNodeObjectInfo')
        object_info.transform_space = 'ORIGINAL'
        object_info.location = (-100.0, 0.0)
        if object_info.inputs.get('As Instance') is not None:
            object_info.inputs['As Instance'].default_value = False
        group_output = group.nodes.new('NodeGroupOutput')
        group_output.location = (200.0, 0.0)
        group.links.new(
            group_input.outputs[source_socket.name],
            object_info.inputs['Object'])
        group.links.new(
            object_info.outputs['Geometry'], group_output.inputs['Geometry'])
        group[MAX_SHARED_INSTANCE_GROUP_TAG] = tag
        group.use_fake_user = True
        return group
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        try:
            if 'group' in locals():
                bpy.data.node_groups.remove(group, do_unlink=True)
        except (ReferenceError, RuntimeError):
            pass
        return None


def _source_has_shared_object_stack(source):
    """Whether a linked duplicate must read one shared evaluated pipeline."""

    try:
        if len(source.modifiers):
            return True
    except (AttributeError, ReferenceError, TypeError):
        return False
    for record in deferred_modifier_stacks:
        if source in record.get('objects', ()):
            return True
    for records in (deferred_boolean_modifiers,
                    deferred_path_deform_modifiers):
        if any(record.get('owner_object') is source for record in records):
            return True
    return False


def _create_shared_instance_proxy(target, source):
    """Replace a copied Blender stack by a live reference to its MAX source."""

    group = _max_shared_instance_group()
    if group is None:
        return None
    try:
        modifier = target.modifiers.new('MAX Shared Instance Stack', 'NODES')
        modifier.node_group = group
        source_identifier = _path_deform_input_identifier(group, 'Source')
        if (not source_identifier or
                not _set_geometry_nodes_input(
                    modifier, source_identifier, source)):
            target.modifiers.remove(modifier)
            return None
        # Removing one modifier invalidates all RNA wrappers returned by a
        # previous collection iteration. The proxy is appended last, so
        # repeatedly remove the freshly resolved first item and then reacquire
        # the surviving proxy by name.
        modifier_name = modifier.name
        while len(target.modifiers) > 1:
            target.modifiers.remove(target.modifiers[0])
        modifier = target.modifiers.get(modifier_name)
        if modifier is None:
            return None
        target['max_shared_instance_proxy'] = True
        target['max_shared_instance_source'] = source.name
        target['max_shared_instance_stack'] = 'LINKED_EVALUATED_SOURCE'
        source['max_shared_instance_source_object'] = True
        return modifier
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        try:
            if 'modifier' in locals():
                target.modifiers.remove(modifier)
        except (ReferenceError, RuntimeError):
            pass
        return None


def create_path_deform_modifier(owner_object, descriptor):
    """Map MAX Path Deform to a dedicated live Geometry Nodes modifier."""

    descriptor = dict(descriptor or {})
    axis = int(descriptor.get('axis', 2))
    flip = bool(descriptor.get('flip', False))
    group = _max_path_deform_group(axis, flip)
    if group is not None:
        modifier = owner_object.modifiers.new('MAX Path Deform', 'NODES')
        modifier.node_group = group
        values = {
            'Percent': float(descriptor.get('percent', 0.0)),
            'Stretch': float(descriptor.get('stretch', 1.0)),
            'Auto Amount': float(descriptor.get('auto_amount', 1.0)),
            'Rotation': float(descriptor.get('rotation', 0.0)),
            'Twist': float(descriptor.get('twist', 0.0)),
            'X Offset': float(descriptor.get('x_offset', 0.0)),
            'Y Offset': float(descriptor.get('y_offset', 0.0)),
            'Z Offset': float(descriptor.get('z_offset', 0.0)),
            'Auto Stretch': bool(descriptor.get('auto_stretch', False)),
        }
        complete = True
        for name, value in values.items():
            identifier = _path_deform_input_identifier(group, name)
            complete = bool(identifier) and _set_geometry_nodes_input(
                modifier, identifier, value) and complete
        target_identifier = _path_deform_input_identifier(group, 'Curve')
        if not complete or not target_identifier:
            owner_object.modifiers.remove(modifier)
            modifier = None
    else:
        modifier = None
    if modifier is None:
        modifier = owner_object.modifiers.new('MAX Path Deform', 'CURVE')
        axis_name = {0: 'X', 1: 'Y', 2: 'Z'}.get(axis, 'Z')
        modifier.deform_axis = (('NEG_' if flip else 'POS_') + axis_name)

    for key in ('percent', 'stretch', 'rotation', 'twist', 'axis', 'flip',
                'auto_stretch', 'auto_amount',
                'x_offset', 'y_offset', 'z_offset'):
        try:
            modifier['max_' + key] = descriptor.get(key)
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return modifier


def set_path_deform_target(modifier, target):
    if getattr(modifier, 'type', None) == 'NODES':
        identifier = _path_deform_input_identifier(
            getattr(modifier, 'node_group', None), 'Curve')
        if identifier:
            return _set_geometry_nodes_input(modifier, identifier, target)
        return False
    try:
        modifier.object = target
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False


def _path_deform_local_target(owner, target):
    """Freeze a Path Deform target in the owner's object-space pipeline.

    MAX applies node PRS after its shared object pipeline. Blender's Curve
    modifier and a RELATIVE Object Info node instead recompute their target
    from the two Objects' current world transforms. Parent a hidden copy of
    the authored path to the owner at the saved relative matrix: curve-data
    edits remain shared, while moving/rotating/scaling an instance no longer
    feeds back into its object-space deformation.
    """

    if owner is None or target is None:
        return target
    try:
        relative = owner.matrix_world.inverted_safe() @ target.matrix_world
        helper = target.copy()
        helper.data = target.data
        helper.name = '%s_MAX_Path_Deform' % owner.name
        collections = tuple(owner.users_collection)
        if collections:
            collections[0].objects.link(helper)
        else:
            bpy.context.scene.collection.objects.link(helper)
        helper.parent = owner
        helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
        helper.matrix_basis = relative
        helper.hide_render = True
        helper.hide_select = True
        helper.hide_set(True)
        helper['max_helper_type'] = 'Path Deform'
        helper['max_path_deform_source'] = target.name
        return helper
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, ZeroDivisionError):
        try:
            if 'helper' in locals():
                bpy.data.objects.remove(helper, do_unlink=True)
        except (ReferenceError, RuntimeError):
            pass
        return target


def defer_path_deform_modifier(owner_node, owner_object, blender_modifier,
                               target_node, descriptor=None):
    deferred_path_deform_modifiers.append({
        'owner_node': owner_node,
        'owner_object': owner_object,
        'modifier': blender_modifier,
        'target_node': target_node,
        'descriptor': dict(descriptor or {}),
        'resolved': False,
    })


def defer_morpher_channel(owner_node, owner_object, target_node, channel,
                          weight, channel_name=""):
    """Resolve a MAX Morpher target after every referenced node exists."""

    deferred_morpher_channels.append({
        'owner_node': owner_node,
        'owner_object': owner_object,
        'target_node': target_node,
        'channel': int(channel),
        'weight': float(weight),
        'channel_name': str(channel_name or ''),
        'resolved': False,
    })


def _set_smart_boolean_inputs(modifier, operation=None, target=None,
                              *, set_operation=True, set_target=True):
    """Set Smarter Boolean inputs across Blender 4.5-5.1 and 5.2+."""

    operation = str(operation or 'DIFFERENCE').upper()
    operation_index = {
        'INTERSECT': 0,
        'UNION': 1,
        'DIFFERENCE': 2,
    }.get(operation)
    operation_name = {
        'INTERSECT': 'Intersect',
        'UNION': 'Union',
        'DIFFERENCE': 'Difference',
    }.get(operation)
    if set_operation and operation_index is None:
        return False

    # Blender 5.2 introduced typed Geometry Nodes modifier properties.
    properties = getattr(modifier, 'properties', None)
    inputs = getattr(properties, 'inputs', None)
    if inputs is not None:
        try:
            if set_operation:
                inputs.Socket_4.value = operation_name
                inputs.Socket_6.value = 'Object'
            if set_target:
                inputs.Socket_3.value = target
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            return False

    # Blender 4.5 through 5.1 stores group input values as modifier ID props.
    try:
        if set_operation:
            modifier['Socket_4'] = operation_index
            modifier['Socket_6'] = 0
        if set_target:
            modifier['Socket_3'] = target
        return True
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False


def _hide_boolean_operand(target, operation='UNION'):
    """Keep a consumed MAX Boolean operand out of viewport and rendering.

    ``hide_render`` is the renderer-independent guard.  ``visible_camera`` is
    also disabled because Cycles can otherwise expose an operand again when a
    visibility override is copied or appended from a background import.
    Neither flag prevents an Object Info/Boolean modifier from reading the
    operand geometry.
    """

    if target is None:
        return False
    try:
        target.display_type = 'WIRE'
        target.hide_render = True
        if hasattr(target, 'visible_camera'):
            target.visible_camera = False
        target['max_boolean_operand_hidden'] = True
        target['max_boolean_operation'] = str(operation or 'UNION').upper()
        try:
            target.hide_set(True)
            target.select_set(False)
        except (AttributeError, ReferenceError, RuntimeError):
            pass
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False


def create_boolean_modifier(owner_object, *, operation='UNION', target=None):
    """Create the preferred Blender representation of one MAX Boolean op."""

    title = str(operation or 'UNION').title()
    if target is not None and target is not owner_object:
        _hide_boolean_operand(target, operation)
    group = _load_smart_boolean_group()
    if group is not None:
        modifier = owner_object.modifiers.new(
            "MAX Boolean %s" % title, "NODES")
        try:
            modifier.node_group = group
            if _set_smart_boolean_inputs(
                    modifier, operation, target,
                    set_operation=True, set_target=True):
                return modifier
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
        try:
            owner_object.modifiers.remove(modifier)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass

    # Missing/incompatible resources and Blender < 4.5 retain the reliable
    # native Exact Boolean path instead of dropping the modifier.
    modifier = owner_object.modifiers.new(
        "MAX Boolean %s" % title, "BOOLEAN")
    modifier.operation = str(operation or 'UNION').upper()
    modifier.object = target
    try:
        modifier.solver = 'EXACT'
        modifier.use_self = False
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    return modifier


def set_boolean_modifier_operand(modifier, target, operation='UNION'):
    """Bind a live operand to either the GN or native Boolean backend."""

    _hide_boolean_operand(target, operation)
    if getattr(modifier, 'type', None) == 'NODES':
        return _set_smart_boolean_inputs(
            modifier, target=target,
            set_operation=False, set_target=True)
    try:
        modifier.object = target
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False


def consolidate_smart_boolean_groups(objects=None):
    """Reuse one bundled node group after appending background import data."""

    if not _use_smart_boolean_modifier():
        return None
    groups = []
    for group in bpy.data.node_groups:
        try:
            if (group.get(SMART_BOOLEAN_TAG) == SMART_BOOLEAN_RESOURCE_ID and
                    _smart_boolean_group_is_compatible(group)):
                groups.append(group)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    if not groups:
        return None
    canonical = next((
        group for group in groups
        if group.name == SMART_BOOLEAN_GROUP_SOURCE_NAME
    ), groups[0])
    try:
        if getattr(canonical, 'asset_data', None) is not None:
            canonical.asset_clear()
        canonical.use_fake_user = True
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass

    duplicate_pointers = {
        group.as_pointer() for group in groups if group is not canonical
    }
    candidates = objects if objects is not None else bpy.data.objects
    for obj in list(candidates):
        for modifier in getattr(obj, 'modifiers', ()):
            try:
                group = getattr(modifier, 'node_group', None)
                if (group is not None and
                        group.as_pointer() in duplicate_pointers):
                    modifier.node_group = canonical
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                continue
    for group in groups:
        if group is canonical:
            continue
        try:
            if group.users <= int(bool(group.use_fake_user)):
                bpy.data.node_groups.remove(group, do_unlink=True)
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return canonical


def consolidate_curve_to_mesh_groups(objects=None):
    """Reuse one bundled Curve to Mesh group after background appends."""

    groups = []
    for group in bpy.data.node_groups:
        try:
            if (group.get(SMART_BOOLEAN_TAG) == CURVE_TO_MESH_RESOURCE_ID and
                    _curve_to_mesh_group_is_compatible(group)):
                groups.append(group)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    if not groups:
        return None
    canonical = next((
        group for group in groups
        if group.name == CURVE_TO_MESH_GROUP_SOURCE_NAME
    ), groups[0])
    try:
        canonical.use_fake_user = True
        if getattr(canonical, 'asset_data', None) is not None:
            canonical.asset_clear()
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    duplicate_pointers = {
        group.as_pointer() for group in groups if group is not canonical
    }
    for obj in list(objects if objects is not None else bpy.data.objects):
        for modifier in getattr(obj, 'modifiers', ()):
            try:
                group = getattr(modifier, 'node_group', None)
                if (group is not None and
                        group.as_pointer() in duplicate_pointers):
                    modifier.node_group = canonical
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                continue
    for group in groups:
        if group is canonical:
            continue
        try:
            if group.users <= int(bool(group.use_fake_user)):
                bpy.data.node_groups.remove(group, do_unlink=True)
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return canonical


def defer_boolean_modifier(owner_node, owner_object, blender_modifier,
                           target_node, operation='UNION'):
    """Register a Boolean operand for the post-node-creation resolve pass."""

    deferred_boolean_modifiers.append({
        'owner_node': owner_node,
        'owner_object': owner_object,
        'modifier': blender_modifier,
        'target_node': target_node,
        'operation': operation,
        'resolved': False,
    })


def defer_modifier_stack(owner_node, objects, modifiers, *, wrapper=None,
                         base_uid=None, source_dir='', image_search=False,
                         bake_live_modifiers=False):
    """Keep a Boolean-dependent outer stack in its serialized order."""

    deferred_modifier_stacks.append({
        'owner_node': owner_node,
        'objects': list(objects),
        'modifiers': list(modifiers),
        'wrapper': wrapper,
        'base_uid': base_uid,
        'source_dir': source_dir,
        'image_search': bool(image_search),
        'bake_live_modifiers': bool(bake_live_modifiers),
    })


def create_captured_boolean_operand(
        context, owner_node, owner_object, geometry, transform, *, name="",
        source_dir="", image_search=False):
    """Rebuild one BooleanMod captured operand as a hidden Blender mesh.

    Captured operands are stored relative to the modified object and have no
    scene INode of their own.  Blender needs an Object datablock for its
    Boolean modifier, so recreate the embedded object stack, bake MAX units
    into its mesh, and parent it to the imported owner at the saved relative
    transform.
    """

    if geometry is None or owner_object is None:
        return None
    filename = os.path.join(source_dir or os.getcwd(), "captured_boolean.max")
    settings = (
        filename,
        {'PRIMITIVE', 'UV', 'EMPTY', 'ARMATURE'},
        bool(image_search),
    )
    created, _uid = create_mesh(
        context, settings, owner_node, geometry, None, transform)
    meshes = [obj for obj in created if getattr(obj, 'type', None) == 'MESH']
    if not meshes:
        for obj in created:
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError, TypeError):
                pass
        return None

    helper = meshes[0]
    for extra in created:
        if extra is helper:
            continue
        try:
            bpy.data.objects.remove(extra, do_unlink=True)
        except (ReferenceError, RuntimeError, TypeError):
            pass

    try:
        unit_scale = float(context.scene.get(
            'io_scene_max_effective_scale', 1.0))
    except (AttributeError, TypeError, ValueError, OverflowError):
        unit_scale = 1.0
    if not math.isfinite(unit_scale) or unit_scale <= 0.0:
        unit_scale = 1.0

    already_scaled = _baked_local_unit_scale(helper)
    if (abs(unit_scale - 1.0) > 1.0e-12 and
            not math.isclose(
                already_scaled, unit_scale,
                rel_tol=0.0, abs_tol=1.0e-12)):
        helper.data.transform(mathutils.Matrix.Scale(unit_scale, 4))
        helper.data.update()
        helper['io_scene_max_local_unit_scale'] = unit_scale

    relative = helper.matrix_world.copy()
    relative.translation = relative.translation * unit_scale
    helper.parent = owner_object
    helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
    helper.matrix_basis = relative

    source_name = str(name or get_cls_name(geometry).strip("'") or "Operand")
    helper.name = "%s_Boolean_%s" % (owner_object.name, source_name)
    _hide_boolean_operand(helper, 'CAPTURED')
    helper['max_conversion_backend'] = 'captured-boolean-operand'
    helper['max_boolean_owner'] = owner_object.name
    helper['max_boolean_operand_name'] = source_name
    try:
        helper.hide_set(True)
        helper.select_set(False)
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    return helper


def _compact_pb2_bool_array(block, index):
    """Decode the one-byte PB2 Boolean arrays used by Boolean3."""

    prop = get_property(block, index) if block is not None else None
    raw = getattr(prop, 'data', None)
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 19:
        return []
    try:
        count = i32(raw, 15)
    except (IndexError, struct.error, ValueError):
        return []
    if count < 0 or len(raw) != 19 + count:
        return []
    return [bool(value) for value in raw[19:]]


def _boolean3_operand_descriptors(boolean):
    """Return Boolean3 geometry, relative PRS and operation records.

    Boolean3 stores its geometry references first, then a parallel PRS array.
    PB2 parameter 5 is the operation array (0 union, 1 intersection,
    2 subtraction, followed by MAX-only merge/attach/insert values), while
    parameter 4 stores the enabled flags.
    """

    roots = [
        reference for reference in get_references(boolean)
        if reference is not None and get_guid(reference) in {0x8, 0x82}
    ]
    if not roots:
        return [], "Boolean3 has no ParamBlock2"
    block = roots[0]
    operations = get_param_array(block, 5, value_type='int')
    if not operations:
        return [], "Boolean3 has no operand operation array"
    references = [reference for reference in get_references(block)
                  if reference is not None]
    geometries = [reference for reference in references
                  if get_guid(reference) not in {0x8, 0x82, 0x2005}]
    transforms = [reference for reference in references
                  if get_guid(reference) == 0x2005]
    if len(geometries) != len(operations):
        return [], (
            "Boolean3 operand geometry count %d differs from operation "
            "count %d" % (len(geometries), len(operations)))
    if transforms and len(transforms) != len(geometries):
        return [], (
            "Boolean3 operand transform count %d differs from geometry "
            "count %d" % (len(transforms), len(geometries)))
    if not transforms:
        transforms = [None] * len(geometries)
    enabled = _compact_pb2_bool_array(block, 4)
    if len(enabled) != len(geometries):
        enabled = [True] * len(geometries)
    return [
        {
            'geometry': geometry,
            'transform': transform,
            'operation': int(operation),
            'enabled': bool(is_enabled),
        }
        for geometry, transform, operation, is_enabled in zip(
            geometries, transforms, operations, enabled)
    ], None


def _legacy_boolean_operand_descriptors(boolean):
    """Return the two operands stored by MAX's pre-Boolean3 object.

    The legacy compound object stores geometry A/B directly, followed by a
    matching pair of relative PRS controllers and a ParamBlock whose index 0
    is the operation (0 union, 1 intersection, 2 A-B, 3 B-A).
    """

    references = [reference for reference in get_references(boolean)
                  if reference is not None]
    transforms = [reference for reference in references
                  if get_guid(reference) == 0x2005]
    blocks = [reference for reference in references
              if get_guid(reference) in {0x8, 0x82}]
    geometries = [reference for reference in references
                  if get_guid(reference) not in {0x8, 0x82, 0x2005}]
    if len(geometries) != 2:
        return [], (
            "legacy Boolean geometry count %d is not two" %
            len(geometries))
    if transforms and len(transforms) != 2:
        return [], (
            "legacy Boolean transform count %d is not two" %
            len(transforms))
    if not transforms:
        transforms = [None, None]

    operation = 0
    if blocks:
        try:
            from .conversion_backend import NativeGeometryBackend
            params = NativeGeometryBackend._decode_param_block(blocks[0])
            value = params.get(0)
            if value is not None:
                operation = int(value.as_int(0))
        except (AttributeError, ImportError, TypeError, ValueError):
            operation = 0
    if operation not in {0, 1, 2, 3}:
        return [], "legacy Boolean operation %d is unsupported" % operation

    # The common A-B/B-A variants differ only in which mesh is the owner.
    # Normalise both to the current Boolean3 descriptor convention, where the
    # second enabled record contains the operation applied to the first.
    if operation == 3:
        geometries.reverse()
        transforms.reverse()
        operation = 2
    return [
        {
            'geometry': geometries[0],
            'transform': transforms[0],
            'operation': 0,
            'enabled': True,
        },
        {
            'geometry': geometries[1],
            'transform': transforms[1],
            'operation': operation,
            'enabled': True,
        },
    ], None


def _boolean3_unit_scale(context):
    try:
        value = float(context.scene.get(
            'io_scene_max_effective_scale', 1.0))
    except (AttributeError, TypeError, ValueError, OverflowError):
        value = 1.0
    if not math.isfinite(value) or value <= 0.0:
        return 1.0
    return abs(value)


def _transform_boolean3_children(owner, matrix):
    """Keep nested captured Boolean operands aligned with transformed data."""

    for helper in tuple(getattr(owner, 'children', ())):
        try:
            if helper.get('max_conversion_backend') not in {
                    'boolean3-operand', 'captured-boolean-operand'}:
                continue
            helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
            helper.matrix_basis = matrix @ helper.matrix_basis
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue


def _restore_boolean_operand_polygons(obj):
    """Remove importer triangulation edges before evaluating a MAX Boolean.

    MAX Boolean/Boolean3 operates on the source MNMesh polygons.  Feeding its
    triangulated display mesh to Blender creates a second intersection point
    wherever the Boolean plane crosses an otherwise-coplanar quad diagonal.
    Limited dissolve restores those polygon boundaries while preserving real
    creases, material borders, seams and UV discontinuities.
    """

    if obj is None or getattr(obj, 'type', None) != 'MESH':
        return False
    mesh = getattr(obj, 'data', None)
    if mesh is None or not mesh.polygons:
        return False
    before = len(mesh.polygons)
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.normal_update()
        bmesh.ops.dissolve_limit(
            bm,
            angle_limit=1.0e-5,
            use_dissolve_boundaries=False,
            verts=list(bm.verts),
            edges=list(bm.edges),
            delimit={'MATERIAL', 'SEAM', 'SHARP', 'UV'},
        )
        bm.to_mesh(mesh)
    except (RuntimeError, TypeError, ValueError):
        return False
    finally:
        bm.free()
    mesh.update()
    after = len(mesh.polygons)
    if after < before:
        obj['max_boolean_restored_polygons'] = before - after
        return True
    return False


def _prepare_boolean3_base_object(obj, transform, unit_scale):
    """Bake one first operand into Boolean3-local, metre-scaled mesh data."""

    if obj is None or getattr(obj, 'type', None) != 'MESH':
        return False
    data = getattr(obj, 'data', None)
    if data is None or not callable(getattr(data, 'transform', None)):
        return False

    creation_basis = obj.matrix_world.copy()
    if not creation_basis.is_identity:
        data.transform(creation_basis)
        _transform_boolean3_children(obj, creation_basis)
        obj.matrix_world = mathutils.Matrix.Identity(4)

    already_scaled = _baked_local_unit_scale(obj)
    if (abs(unit_scale - 1.0) > 1.0e-12 and
            not math.isclose(already_scaled, unit_scale,
                             rel_tol=0.0, abs_tol=1.0e-12)):
        scale_matrix = mathutils.Matrix.Scale(unit_scale, 4)
        data.transform(scale_matrix)
        # Existing nested Boolean helpers were already normalized by their
        # own recursive conversion, so only raw children would need scaling.
        obj['io_scene_max_local_unit_scale'] = unit_scale
    elif already_scaled > 0.0:
        obj['io_scene_max_local_unit_scale'] = already_scaled

    relative = create_matrix(transform)
    relative.translation = relative.translation * unit_scale
    if not relative.is_identity:
        data.transform(relative)
        _transform_boolean3_children(obj, relative)
    _restore_boolean_operand_polygons(obj)
    data.update()
    obj['max_boolean3_base_transform'] = True
    return True


def _create_boolean3_operand(
        context, settings, node, descriptor, owner, unit_scale, index):
    """Create one hidden, object-local Boolean3 operand."""

    geometry = descriptor.get('geometry')
    created, _uid = _create_boolean3_source_mesh(
        context, settings, node, geometry, None)
    meshes = [obj for obj in created
              if getattr(obj, 'type', None) == 'MESH']
    if not meshes:
        return None
    helper = meshes[0]
    for extra in created:
        if extra is helper:
            continue
        try:
            bpy.data.objects.remove(extra, do_unlink=True)
        except (ReferenceError, RuntimeError, TypeError):
            pass

    already_scaled = _baked_local_unit_scale(helper)
    if (abs(unit_scale - 1.0) > 1.0e-12 and
            not math.isclose(already_scaled, unit_scale,
                             rel_tol=0.0, abs_tol=1.0e-12)):
        helper.data.transform(mathutils.Matrix.Scale(unit_scale, 4))
        helper.data.update()
        helper['io_scene_max_local_unit_scale'] = unit_scale

    creation_basis = helper.matrix_world.copy()
    creation_basis.translation = creation_basis.translation * unit_scale
    relative = create_matrix(descriptor.get('transform'))
    relative.translation = relative.translation * unit_scale
    helper.parent = owner
    helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
    helper.matrix_basis = relative @ creation_basis
    helper.name = "%s_Boolean3_%03d" % (owner.name, index)
    operation_names = {0: 'UNION', 1: 'INTERSECT', 2: 'DIFFERENCE'}
    _hide_boolean_operand(
        helper,
        operation_names.get(int(descriptor.get('operation', 0)), 'UNION'))
    helper['max_conversion_backend'] = 'boolean3-operand'
    helper['max_boolean_owner'] = owner.name
    helper['max_boolean3_operand_index'] = index
    helper['max_boolean3_operation'] = int(descriptor.get('operation', 0))
    _restore_boolean_operand_polygons(helper)
    try:
        helper.hide_set(True)
        helper.select_set(False)
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    return helper


_boolean3_creation_stack = set()
_boolean3_polygon_source_depth = 0


def _create_boolean3_source_mesh(context, settings, node, geometry, mat):
    """Create an operand while retaining its pre-triangulation MNMesh."""

    global _boolean3_polygon_source_depth
    _boolean3_polygon_source_depth += 1
    try:
        return create_mesh(context, settings, node, geometry, mat, None)
    finally:
        _boolean3_polygon_source_depth -= 1


def create_boolean3(context, settings, node, boolean, mat, *,
                    descriptors=None, warning=None,
                    source_label='Boolean3'):
    """Recreate a MAX Boolean compound object as an editable Blender stack."""

    identity = id(boolean)
    if identity in _boolean3_creation_stack:
        return []
    if descriptors is None:
        descriptors, warning = _boolean3_operand_descriptors(boolean)
    enabled = [record for record in descriptors if record.get('enabled')]
    if warning or not enabled:
        print('\t%sWarning: %s' %
              (source_label, warning or 'no enabled operands'))
        return []

    _boolean3_creation_stack.add(identity)
    try:
        first = enabled[0]
        created, _uid = _create_boolean3_source_mesh(
            context, settings, node, first['geometry'], mat)
        meshes = [obj for obj in created
                  if getattr(obj, 'type', None) == 'MESH']
        if not meshes:
            print('\t%sWarning: first operand 0x%016X did not create a mesh' %
                  (source_label, get_guid(first['geometry'])))
            return []
        owner = meshes[0]
        for extra in created:
            if extra is owner:
                continue
            try:
                bpy.data.objects.remove(extra, do_unlink=True)
            except (ReferenceError, RuntimeError, TypeError):
                pass
        unit_scale = _boolean3_unit_scale(context)
        if not _prepare_boolean3_base_object(
                owner, first.get('transform'), unit_scale):
            print('\t%sWarning: first operand mesh could not be normalized' %
                  source_label)
            return []

        operation_names = {
            0: 'UNION',
            1: 'INTERSECT',
            2: 'DIFFERENCE',
        }
        applied = []
        unsupported = []
        source_dir = os.path.dirname(settings[0])
        operand_settings = (
            os.path.join(source_dir, 'boolean3_operand.max'),
            {'PRIMITIVE', 'UV', 'EMPTY', 'ARMATURE'},
            bool(settings[2]),
        )
        for index, descriptor in enumerate(enabled[1:], 1):
            operation_id = int(descriptor.get('operation', 0))
            operation = operation_names.get(operation_id)
            if operation is None:
                unsupported.append(operation_id)
                continue
            helper = _create_boolean3_operand(
                context, operand_settings, node, descriptor,
                owner, unit_scale, index)
            if helper is None:
                unsupported.append(operation_id)
                continue
            create_boolean_modifier(
                owner, operation=operation, target=helper)
            applied.append(operation)

        owner['max_conversion_backend'] = 'boolean3-base'
        owner['max_source_shape'] = source_label
        owner['max_boolean3_operand_count'] = len(enabled)
        if applied:
            owner['max_applied_modifiers'] = (
                source_label + ' ' + ', '.join(applied))
            # Boolean creates new topology whose faces do not carry the first
            # operand's MAX smoothing-mask attribute.  Run Smooth by Angle
            # after the live Smart Boolean instead of applying stale base
            # boundaries to the result.
            try:
                if MAX_SMOOTHING_APPLIED in owner.data:
                    del owner.data[MAX_SMOOTHING_APPLIED]
            except (AttributeError, KeyError, ReferenceError, TypeError):
                pass
            owner['max_boolean_smoothing'] = 'ANGLE_FALLBACK'
        if unsupported:
            owner['max_ignored_modifiers'] = (
                source_label + ' operation(s): ' +
                ', '.join(str(value) for value in unsupported))
            owner['max_conversion_warnings'] = (
                source_label + ' contains operation types without a direct Blender '
                'equivalent')
            owner['max_partial_geometry'] = True
        return [owner]
    finally:
        _boolean3_creation_stack.discard(identity)

# 3ds Max stores the system-unit enum and scale in the Scene settings object.
# Values mirror Autodesk's UnitType enum from units.h.
MAX_UNIT_TO_METERS = {
    0: ('inches', 0.0254),
    1: ('feet', 0.3048),
    2: ('miles', 1609.344),
    3: ('millimeters', 0.001),
    4: ('centimeters', 0.01),
    5: ('meters', 1.0),
    6: ('kilometers', 1000.0),
}
CURRENT_SOURCE_UNIT_TO_METERS = 0.001
CURRENT_TEXTURE_UNIT_TO_BLENDER = 0.001
CURRENT_BUMP_DISTANCE = 0.001
CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER = 0.001
CURRENT_VRAY_DISTANCE_TO_BLENDER = 0.001
# Corona Legacy and Corona Physical serialize their bump rollouts on different
# domains.  Legacy uses its percentage-like 99-point scale, while Physical
# stores the direct multiplier.  Keep those renderer domains independent.
CORONA_LEGACY_BUMP_AMOUNT_DIVISOR = 99.0
CORONA_PHYSICAL_BUMP_AMOUNT_DIVISOR = 1.0
CORONA_VOLUME_DENSITY_CALIBRATION = 0.01
VRAY_BUMP_MULTIPLIER_DIVISOR = 100.0
VRAY_TANGENT_NORMAL_MULTIPLIER_DIVISOR = 100.0
VRAY_LEGACY_TANGENT_NORMAL_MULTIPLIER_DIVISOR = 1000.0
# Height bump and tangent-space normal maps use different domains. Renderer
# bump multipliers use a stable millimetre Cycles/Eevee reference distance;
# they are not lengths in the MAX scene's system-unit domain.
#
# tangent normal multipliers remain unitless and use Normal Map Strength. MAX
# normally serializes the VRayMtl tangent-normal amount as a percentage. Very
# old vrender90 scenes use a ten-times serialized domain instead; that file
# provenance is resolved below so AI28_05's 750 still means Strength 0.75,
# while later files such as Nordic's -50 mean Strength -0.5. Height bump keeps
# its independent percentage/distance path and must not inherit this choice.
VRAY_MAP_AMOUNTS_REFERENCE_KEY = 4
VRAY_BUMP_MULTIPLIER_PARAMETER_ID = 203
VRAY_USE_ROUGHNESS_PARAMETER_ID = 93

# Cycles 5.x can dice a linear (``Simple``) Subdivision Surface at render time.
# A dedicated final modifier lets MAX height/displacement maps create actual
# silhouette detail without Catmull-Clark smoothing the imported shape.  Keep
# the marker separate from the display name so repeated material assignment or
# a background-cache hand-off never adds duplicate modifiers.
CYCLES_ADAPTIVE_DISPLACEMENT_MODIFIER_NAME = 'MAX Adaptive Displacement'
CYCLES_ADAPTIVE_DISPLACEMENT_MARKER = (
    'io_scene_max_cycles_adaptive_displacement')
CYCLES_ADAPTIVE_DISPLACEMENT_PIXEL_SIZE = 1.0


def _max_source_dll_names():
    """Yield renderer DLL names saved in the currently parsed MAX file."""

    for directory in DLL_DIR_LIST:
        for child in getattr(directory, 'children', ()):
            data = getattr(child, 'data', None)
            if isinstance(data, str) and data:
                yield data
VRAY_REFLECTION_FRESNEL_PARAMETER_ID = 8
VRAY_REFLECTION_IOR_PARAMETER_ID = 63
VRAY_REFLECTION_IOR_LOCK_PARAMETER_ID = 65
VRAY_HILIGHT_GLOSSINESS_PARAMETER_ID = 62
VRAY_HILIGHT_GLOSSINESS_LOCK_PARAMETER_ID = 64
VRAY_BRDF_TYPE_PARAMETER_ID = 10
VRAY_TRACE_REFLECTIONS_PARAMETER_ID = 11
VRAY_GLOSSY_FRESNEL_PARAMETER_ID = 88
VRAY_METALNESS_PARAMETER_ID = 0x5B
VRAY_LEGACY_METALNESS_PARAMETER_ID = 0x19
VRAY_DIFFUSE_MAP_AMOUNT_PARAMETER_ID = 200
VRAY_REFLECTION_MAP_AMOUNT_PARAMETER_ID = 201
VRAY_REFLECTION_GLOSS_MAP_AMOUNT_PARAMETER_ID = 204
VRAY_DISPLACEMENT_MAP_AMOUNT_PARAMETER_ID = 206
VRAY_OPACITY_MAP_AMOUNT_PARAMETER_ID = 212
VRAY_SELF_ILLUMINATION_MAP_AMOUNT_PARAMETER_ID = 217
VRAY_SELF_ILLUMINATION_REFERENCE_KEY = 24
VRAY_OPACITY_MODE_PARAMETER_ID = 0x54
VRAY_SELF_ILLUMINATION_COLOR_PARAMETER_ID = 0x51
VRAY_SELF_ILLUMINATION_GI_PARAMETER_ID = 0x52
VRAY_SELF_ILLUMINATION_MULTIPLIER_PARAMETER_ID = 0x53
VRAY_COMPENSATE_CAMERA_EXPOSURE_PARAMETER_ID = 0x55
CURRENT_IMAGE_SEARCH_ROOTS = ()
CURRENT_GENERATED_PROCEDURAL_MAPS = {}
CURRENT_PROCEDURAL_RESOLUTION = 2048
CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2 = False

# 3ds Max Composite follows the documented blend-mode order.  Keeping the
# complete table prevents higher numbered modes (notably Soft Light at 15)
# from silently becoming a normal Mix.
COMPOSITE_BLEND_MODES = {
    0: 'MIX',
    1: 'AVERAGE',
    2: 'ADD',
    3: 'SUBTRACT',
    4: 'DARKEN',
    5: 'MULTIPLY',
    6: 'COLOR_BURN',
    7: 'LINEAR_BURN',
    8: 'LIGHTEN',
    9: 'SCREEN',
    10: 'COLOR_DODGE',
    11: 'LINEAR_DODGE',
    12: 'SPOTLIGHT',
    13: 'SPOTLIGHT_BLEND',
    14: 'OVERLAY',
    15: 'SOFT_LIGHT',
    16: 'HARD_LIGHT',
    17: 'PIN_LIGHT',
    18: 'HARD_MIX',
    19: 'DIFFERENCE',
    20: 'EXCLUSION',
    21: 'HUE',
    22: 'SATURATION',
    23: 'COLOR',
    24: 'VALUE',
}

# CoronaMix uses a different enum from the native Composite map.  These ids
# are also used by Corona's viewport shader (CoronaMixTex.fraglib).
CORONA_MIX_BLEND_MODES = {
    0: 'ADD',
    1: 'SUBTRACT',
    2: 'MULTIPLY',
    3: 'DIVIDE',
    4: 'DARKEN',
    5: 'LIGHTEN',
    6: 'MIX',
    7: 'GAMMA',
    8: 'DIFFERENCE',
    9: 'SCREEN',
    10: 'OVERLAY',
    11: 'COLOR_DODGE',
    12: 'COLOR_BURN',
    13: 'LINEAR_BURN',
    14: 'LINEAR_LIGHT',
    15: 'SOFT_LIGHT',
    16: 'HARD_LIGHT',
    17: 'VIVID_LIGHT',
    18: 'PIN_LIGHT',
    19: 'HARD_MIX',
    20: 'EXCLUSION',
}
LAST_IMPORT_REPORT = {
    'status': 'IDLE',
    'files': [],
    'source_nodes': 0,
    'created_nodes': 0,
    'created_objects': 0,
    'missing_nodes': [],
    'partial_nodes': [],
    'errors': [],
}

SUPPORTED_NATIVE_TEXTURE_IDS = frozenset({
    BITMAP_TEX,
    CORO_BITMAP,
    CORO_NORMAL,
    CORO_COLOR_CORRECT,
    CORO_COLOR,
    CORO_WIRE,
    CORO_AO,
    VRAY_DIRT,
    VRAY_COLOR,
    VRAY_COMP_TEX,
    COLOR_MAP,
    VRAY_NORMAL_MAP,
    VRAY_HDRI,
    CORO_TRIPLANAR,
    CORO_MIX,
    COLOR_CORRECTION,
    MIX_TEX,
    VERTEX_COLOR,
    FALLOFF_TEX,
    COMPOSITE_TEX,
    RGB_MULTIPLY_TEX,
    OUTPUT_TEX,
    GRADIENT_TEX,
    GRADIENT_RAMP_TEX,
    CELLULAR_TEX,
    NOISE_TEX,
    TILES_TEX,
})

SUPPORTED_NATIVE_TEXTURE_NAMES = frozenset({
    'bitmap',
    'bitmaptexture',
    'coronabitmap',
    'coronanormal',
    'coronacolorcorrect',
    'coronacolor',
    'coronawire',
    'coronaao',
    'vraydirt',
    'vraycolor',
    'vraycomptex',
    'colormap',
    'vraynormalmap',
    'vrayhdri',
    'vraybitmap',
    'coronatriplanar',
    'vraytriplanartex',
    'coronamappingrandomizer',
    'coronauvwrandomizer',
    'vrayuvwrandomizer',
    'vrayuvwrandomizeruvgen',
    'coronamultimap',
    'vraymultisubtex',
    'coronamix',
    'colorcorrection',
    'mix',
    'vertexcolor',
    'falloff',
    'composite',
    'rgbmultiply',
    'output',
    'gradient',
    'gradientramp',
    'checker',
    'mask',
    'rgbtint',
    'normalbump',
    'cellular',
    'noise',
    'tiles',
    'bricks',
})

# Some renderer components are registered under 3ds Max's TextureMap
# superclass even though they are not material texmaps. Keep them out of the
# program-generated procedural-map request list.
NON_MATERIAL_TEXTURE_NAMES = frozenset({
    'imagerdenoiseroidn',
})


def get_valid_name(name):
    if (INVALID_NAME.match(name)):
        return "_%s" % (name.encode('utf8'))
    return "%s" % (name.encode('utf8'))


def i8(data):
    return data if data.__class__ is int else data[0]


def i16(data, offset=0):
    return UNPACK_U16(data, offset)[0]


def i32(data, offset=0):
    return UNPACK_U32(data, offset)[0]


def get_byte(data, offset=0):
    size = offset + 1
    value = UNPACK_U8(data, offset)[0]
    return value, size


def get_short(data, offset=0):
    size = offset + 2
    value = UNPACK_U16(data, offset)[0]
    return value, size


def get_long(data, offset=0):
    size = offset + 4
    value = UNPACK_U32(data, offset)[0]
    return value, size


def get_float(data, offset=0):
    size = offset + 4
    value = UNPACK_F32(data, offset)[0]
    return value, size


def get_bytes(data, offset=0, count=1):
    size = offset + count
    values = (
        UNPACK_U8(data, offset) if count == 1 else
        struct.unpack_from('<%dB' % count, data, offset))
    return values, size


def get_shorts(data, offset=0, count=1):
    size = offset + count * 2
    values = (
        UNPACK_U16(data, offset) if count == 1 else
        UNPACK_2U16(data, offset) if count == 2 else
        struct.unpack_from('<%dH' % count, data, offset))
    return values, size


def get_longs(data, offset=0, count=1):
    size = offset + count * 4
    values = (
        UNPACK_U32(data, offset) if count == 1 else
        UNPACK_2U32(data, offset) if count == 2 else
        UNPACK_3U32(data, offset) if count == 3 else
        struct.unpack_from('<%dI' % count, data, offset))
    return values, size


def get_floats(data, offset=0, count=1):
    size = offset + count * 4
    values = (
        UNPACK_F32(data, offset) if count == 1 else
        UNPACK_2F32(data, offset) if count == 2 else
        UNPACK_3F32(data, offset) if count == 3 else
        struct.unpack_from('<%df' % count, data, offset))
    return values, size


def _little_endian_array(typecode, data):
    """Decode a packed numeric payload without Python-object-per-value cost."""

    result = array.array(typecode)
    try:
        result.frombytes(data)
        if sys.byteorder != 'little':
            result.byteswap()
        return result
    except (BufferError, TypeError, ValueError):
        # Never let a primitive retain an exported memoryview after parsing;
        # otherwise the mmap-backed TemporaryFile cannot be closed on Windows.
        return bytes(data)


def _clsid(clsid):
    """Converts a CLSID to a readable string."""
    assert len(clsid) == 16
    if not clsid.strip(b"\0"):
        return ""
    return (("%08X-%04X-%04X-%02X%02X-" + "%02X" * 6) %
            ((i32(clsid, 0), i16(clsid, 4), i16(clsid, 6)) +
            tuple(map(i8, clsid[8:16]))))


###############
# DATA IMPORT #
###############

def is_maxfile(filename):
    """Test if file is a MAX OLE2 container."""
    if hasattr(filename, 'read'):
        header = filename.read(len(MAGIC))
        filename.seek(0)
    elif isinstance(filename, bytes) and len(filename) >= MIN_FILE_SIZE:
        header = filename[:len(MAGIC)]
    else:
        with open(filename, 'rb') as fp:
            header = fp.read(len(MAGIC))
    if header == MAGIC:
        return True
    else:
        return False


class MaxStream(io.BytesIO):
    """Returns an instance of the BytesIO class as read-only file object."""
    def __init__(self, fp, sect, size, offset, sectorsize, fat, filesize):
        if size == UNKNOWN_SIZE:
            size = len(fat) * sectorsize
        nb_sectors = (size + (sectorsize - 1)) // sectorsize

        data = []
        for i in range(nb_sectors):
            try:
                fp.seek(offset + sectorsize * sect)
            except:
                break
            sector_data = fp.read(sectorsize)
            data.append(sector_data)
            try:
                sect = fat[sect] & FREESECT
            except IndexError:
                break
        data = b"".join(data)
        if len(data) >= size:
            data = data[:size]
            self.size = size
        else:
            self.size = len(data)
        io.BytesIO.__init__(self, data)


class MaxSectorChainReader(io.RawIOBase):
    """Read one Compound File stream without materialising all its sectors."""

    def __init__(self, maxfile, entry):
        super().__init__()
        self._fp = maxfile.fp
        self._fat = (
            maxfile.minifat if entry.is_minifat else maxfile.fat)
        self._sector_size = (
            maxfile.minisectorsize if entry.is_minifat
            else maxfile.sectorsize)
        self._offset = 0 if entry.is_minifat else maxfile.sectorsize
        self._sector = int(entry.isectStart)
        self._remaining = max(0, int(entry.size))
        self._pending = memoryview(b'')
        self._sector_count = 0
        self._maximum_sectors = (
            (self._remaining + self._sector_size - 1)
            // self._sector_size)

    def readable(self):
        return True

    def _next_sector(self):
        if self._remaining <= 0:
            return False
        if (
                self._sector in (ENDOFCHAIN, FREESECT)
                or self._sector < 0
                or self._sector >= len(self._fat)
                or self._sector_count >= self._maximum_sectors):
            raise ValueError("compressed MAX stream sector chain is truncated")
        self._fp.seek(self._offset + self._sector_size * self._sector)
        data = self._fp.read(min(self._sector_size, self._remaining))
        if not data:
            raise ValueError("compressed MAX stream sector could not be read")
        current = self._sector
        self._sector = int(self._fat[current] & FREESECT)
        self._remaining -= len(data)
        self._sector_count += 1
        self._pending = memoryview(data)
        return True

    def readinto(self, buffer):
        if self.closed:
            raise ValueError("I/O operation on closed MAX sector stream")
        view = memoryview(buffer).cast('B')
        written = 0
        while written < len(view):
            if not self._pending and not self._next_sector():
                break
            count = min(len(view) - written, len(self._pending))
            view[written:written + count] = self._pending[:count]
            self._pending = self._pending[count:]
            written += count
        return written


class DiskBackedMaxStream:
    """Temporary decompressed MAX stream deleted when parsing finishes."""

    maxasset_disk_backed = True

    def __init__(self, stream, directory, size):
        self._stream = stream
        self.temporary_directory = str(directory)
        self.size = int(size)

    @property
    def closed(self):
        return self._stream.closed

    def close(self):
        self._stream.close()

    def fileno(self):
        return self._stream.fileno()

    def read(self, *args):
        return self._stream.read(*args)

    def seek(self, *args):
        return self._stream.seek(*args)

    def tell(self):
        return self._stream.tell()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class MaxStreamMemoryLimitExceeded(ValueError):
    """Signal that a compressed stream must switch to disk-backed parsing."""


class MaxFileDirEntry:
    """Directory Entry for a stream or storage."""
    STRUCT_DIRENTRY = '<64sHBBIII16sIQQIII'
    DIRENTRY_SIZE = 128
    assert struct.calcsize(STRUCT_DIRENTRY) == DIRENTRY_SIZE

    def __init__(self, entry, sid, maxfile):
        self.sid = sid
        self.maxfile = maxfile
        self.kids = []
        self.kids_dict = {}
        self.used = False
        (
            self.name_raw,
            self.namelength,
            self.entry_type,
            self.color,
            self.sid_left,
            self.sid_right,
            self.sid_child,
            clsid,
            self.dwUserFlags,
            self.createTime,
            self.modifyTime,
            self.isectStart,
            self.sizeLow,
            self.sizeHigh
        ) = struct.unpack(MaxFileDirEntry.STRUCT_DIRENTRY, entry)

        if self.namelength > 64:
            self.namelength = 64
        self.name_utf16 = self.name_raw[:(self.namelength - 2)]
        self.name = maxfile._decode_utf16_str(self.name_utf16)
        # print('DirEntry SID=%d: %s' % (self.sid, repr(self.name)))
        if maxfile.sectorsize == 512:
            self.size = self.sizeLow
        else:
            self.size = self.sizeLow + (int(self.sizeHigh) << 32)
        self.clsid = _clsid(clsid)
        self.is_minifat = False
        if self.entry_type in (ROOT_STORE, MAX_STREAM) and self.size > 0:
            if self.size < maxfile.minisectorcutoff \
                    and self.entry_type == MAX_STREAM:  # only streams can be in MiniFAT
                self.is_minifat = True
            else:
                self.is_minifat = False
            maxfile._check_duplicate_stream(self.isectStart, self.is_minifat)
        self.sect_chain = None

    def build_sect_chain(self, maxfile):
        if self.sect_chain:
            return
        if self.entry_type not in (ROOT_STORE, MAX_STREAM) or self.size == 0:
            return
        self.sect_chain = list()
        if self.is_minifat and not maxfile.minifat:
            maxfile.loadminifat()
        next_sect = self.isectStart
        while next_sect != ENDOFCHAIN:
            self.sect_chain.append(next_sect)
            if self.is_minifat:
                next_sect = maxfile.minifat[next_sect]
            else:
                next_sect = maxfile.fat[next_sect]

    def build_storage_tree(self):
        if self.sid_child != FREESECT:
            self.append_kids(self.sid_child)
            self.kids.sort()

    def append_kids(self, child_sid):
        if child_sid == FREESECT:
            return
        else:
            child = self.maxfile._load_direntry(child_sid)
            if child.used:
                return
            child.used = True
            self.append_kids(child.sid_left)
            name_lower = child.name.lower()
            self.kids.append(child)
            self.kids_dict[name_lower] = child
            self.append_kids(child.sid_right)
            child.build_storage_tree()

    def __eq__(self, other):
        return self.name == other.name

    def __lt__(self, other):
        return self.name < other.name

    def __ne__(self, other):
        return not self.__eq__(other)

    def __le__(self, other):
        return self.__eq__(other) or self.__lt__(other)


class ImportMaxFile:
    """Representing an interface for importing .max files."""
    def __init__(self, filename=None):
        self._filesize = None
        self.byte_order = None
        self.directory_fp = None
        self.direntries = None
        self.dll_version = None
        self.fat = None
        self.first_difat_sector = None
        self.first_dir_sector = None
        self.first_mini_fat_sector = None
        self.fp = None
        self.header_clsid = None
        self.header_signature = None
        self.mini_sector_shift = None
        self.mini_sector_size = None
        self.mini_stream_cutoff_size = None
        self.minifat = None
        self.minifatsect = None
        self.minisectorcutoff = None
        self.minisectorsize = None
        self.ministream = None
        self.minor_version = None
        self.nb_sect = None
        self.num_difat_sectors = None
        self.num_dir_sectors = None
        self.num_fat_sectors = None
        self.num_mini_fat_sectors = None
        self.reserved1 = None
        self.reserved2 = None
        self.root = None
        self.sector_shift = None
        self.sector_size = None
        self.transaction_signature_number = None
        if filename:
            try:
                self.open(filename)
            except BaseException:
                # ``with ImportMaxFile(filename)`` cannot call __exit__ when
                # construction itself fails.  Close here so a corrupt MAX
                # file never leaves a Windows handle locking archive cleanup.
                try:
                    self.close()
                except (AttributeError, OSError, ValueError):
                    pass
                raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _decode_utf16_str(self, utf16_str, errors='replace'):
        unicode_str = utf16_str.decode('UTF-16LE', errors)
        return unicode_str

    def open(self, filename):
        if hasattr(filename, 'read'):
            self.fp = filename
        elif isinstance(filename, bytes) and len(filename) >= MIN_FILE_SIZE:
            self.fp = io.BytesIO(filename)
        else:
            self.fp = open(filename, 'rb')
        filesize = 0
        self.fp.seek(0, os.SEEK_END)
        try:
            filesize = self.fp.tell()
        finally:
            self.fp.seek(0)
        self._filesize = filesize
        self._used_streams_fat = []
        self._used_streams_minifat = []
        header = self.fp.read(512)
        fmt_header = '<8s16sHHHHHHLLLLLLLLLL'
        header_size = struct.calcsize(fmt_header)
        header1 = header[:header_size]
        (
            self.header_signature,
            self.header_clsid,
            self.minor_version,
            self.dll_version,
            self.byte_order,
            self.sector_shift,
            self.mini_sector_shift,
            self.reserved1,
            self.reserved2,
            self.num_dir_sectors,
            self.num_fat_sectors,
            self.first_dir_sector,
            self.transaction_signature_number,
            self.mini_stream_cutoff_size,
            self.first_mini_fat_sector,
            self.num_mini_fat_sectors,
            self.first_difat_sector,
            self.num_difat_sectors
        ) = struct.unpack(fmt_header, header1)

        self.sector_size = 2**self.sector_shift
        self.mini_sector_size = 2**self.mini_sector_shift
        if self.mini_stream_cutoff_size != 0x1000:
            self.mini_stream_cutoff_size = 0x1000
        self.nb_sect = ((filesize + self.sector_size - 1) // self.sector_size) - 1

        # file clsid
        self.header_clsid = _clsid(header[8:24])
        self.sectorsize = self.sector_size  # i16(header, 30)
        self.minisectorsize = self.mini_sector_size   # i16(header, 32)
        self.minisectorcutoff = self.mini_stream_cutoff_size  # i32(header, 56)
        self._check_duplicate_stream(self.first_dir_sector)
        if self.num_mini_fat_sectors:
            self._check_duplicate_stream(self.first_mini_fat_sector)
        if self.num_difat_sectors:
            self._check_duplicate_stream(self.first_difat_sector)

        # Load file allocation tables
        self.loadfat(header)
        self.loaddirectory(self.first_dir_sector)
        self.minifatsect = self.first_mini_fat_sector

    def close(self):
        fp, self.fp = self.fp, None
        if fp is not None:
            fp.close()

    def _check_duplicate_stream(self, first_sect, minifat=False):
        if minifat:
            used_streams = self._used_streams_minifat
        else:
            if first_sect in (DIFSECT, FATSECT, ENDOFCHAIN, FREESECT):
                return
            used_streams = self._used_streams_fat
        if first_sect in used_streams:
            pass
        else:
            used_streams.append(first_sect)

    def sector_array(self, sect):
        ary = array.array('I', sect)
        if sys.byteorder == 'big':
            ary.byteswap()
        return ary

    def loadfat_sect(self, sect):
        if isinstance(sect, array.array):
            fat1 = sect
        else:
            fat1 = self.sector_array(sect)
        isect = None
        for isect in fat1:
            isect = isect & FREESECT
            if isect == ENDOFCHAIN or isect == FREESECT:
                break
            sector = self.getsect(isect)
            nextfat = self.sector_array(sector)
            self.fat = self.fat + nextfat
        return isect

    def loadfat(self, header):
        sect = header[76:512]
        self.fat = array.array('I')
        self.loadfat_sect(sect)
        if self.num_difat_sectors != 0:
            nb_difat_sectors = (self.sectorsize // 4) - 1
            nb_difat = (self.num_fat_sectors - 109 + nb_difat_sectors - 1) // nb_difat_sectors
            isect_difat = self.first_difat_sector
            for i in range(nb_difat):
                sector_difat = self.getsect(isect_difat)
                difat = self.sector_array(sector_difat)
                self.loadfat_sect(difat[:nb_difat_sectors])
                isect_difat = difat[nb_difat_sectors]
        if len(self.fat) > self.nb_sect:
            self.fat = self.fat[:self.nb_sect]

    def loadminifat(self):
        stream_size = self.num_mini_fat_sectors * self.sector_size
        nb_minisectors = (self.root.size + self.mini_sector_size - 1) // self.mini_sector_size
        used_size = nb_minisectors * 4
        sect = self._open(self.minifatsect, stream_size, force_FAT=True).read()
        self.minifat = self.sector_array(sect)
        self.minifat = self.minifat[:nb_minisectors]

    def getsect(self, sect):
        try:
            self.fp.seek(self.sectorsize * (sect + 1))
        except:
            print('IndexError: Sector index out of range')
        sector = self.fp.read(self.sectorsize)
        return sector

    def loaddirectory(self, sect):
        self.directory_fp = self._open(sect, force_FAT=True)
        max_entries = self.directory_fp.size // 128
        self.direntries = [None] * max_entries
        root_entry = self._load_direntry(0)
        self.root = self.direntries[0]
        self.root.build_storage_tree()

    def _load_direntry(self, sid):
        if self.direntries[sid] is not None:
            return self.direntries[sid]
        self.directory_fp.seek(sid * 128)
        entry = self.directory_fp.read(128)
        self.direntries[sid] = MaxFileDirEntry(entry, sid, self)
        return self.direntries[sid]

    def _open(self, start, size=UNKNOWN_SIZE, force_FAT=False):
        if size < self.minisectorcutoff and not force_FAT:
            if not self.ministream:
                self.loadminifat()
                size_ministream = self.root.size
                self.ministream = self._open(self.root.isectStart,
                                             size_ministream, force_FAT=True)
            return MaxStream(fp=self.ministream, sect=start, size=size,
                             offset=0, sectorsize=self.minisectorsize,
                             fat=self.minifat, filesize=self.ministream.size)
        else:
            return MaxStream(fp=self.fp, sect=start, size=size,
                             offset=self.sectorsize, sectorsize=self.sectorsize,
                             fat=self.fat, filesize=self._filesize)

    def _find(self, filename):
        if isinstance(filename, str):
            filename = filename.split('/')
        node = self.root
        for name in filename:
            match = None
            for kid in node.kids:
                if kid.name.lower() == name.lower():
                    match = kid
                    break
            if match is None:
                raise KeyError('/'.join(filename))
            node = match
        return node.sid

    def _decompress_stream(self, data, name):
        """Decode MAX 2025+ ``*_Compressed`` Zstandard streams safely."""

        raw = bytes(data or b'')
        magic = b'\x28\xB5\x2F\xFD'
        if raw.startswith(b'\xFF\xFF' + magic):
            raw = raw[2:]
        if not raw.startswith(magic):
            raise ValueError(
                "unsupported compressed MAX stream header: %s" % name)
        try:
            import zstandard
        except ImportError as exc:
            raise RuntimeError(
                "Zstandard support is required for compressed MAX streams"
            ) from exc

        # Frames written by current MAX versions omit the decompressed size,
        # so use streaming decode. The ratio/absolute cap prevents a corrupt
        # stream from exhausting Blender's memory; callers transparently
        # retry with the disk-backed path when this ceiling is crossed.
        source_size = max(1, len(raw))
        maximum = min(
            MAX_IN_MEMORY_DECOMPRESSED_STREAM_SIZE,
            max(64 * 1024 * 1024,
                source_size * MAX_DECOMPRESSED_STREAM_RATIO),
        )
        chunks = []
        total = 0
        with zstandard.ZstdDecompressor().stream_reader(
                io.BytesIO(raw)) as reader:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > maximum:
                    raise MaxStreamMemoryLimitExceeded(
                        "compressed MAX stream exceeds the memory limit: %s"
                        % name)
                chunks.append(chunk)
        return b''.join(chunks)

    def _decompress_stream_to_disk(self, entry):
        """Decode one large Zstandard CFB stream into Temporary Files."""

        try:
            import zstandard
        except ImportError as exc:
            raise RuntimeError(
                "Zstandard support is required for compressed MAX streams"
            ) from exc
        from . import temp_storage

        directory = temp_storage.storage_root(
            'large_streams', bpy_module=bpy)
        compressed_size = max(1, int(entry.size))
        maximum = min(
            MAX_DISK_DECOMPRESSED_STREAM_SIZE,
            max(64 * 1024 * 1024,
                compressed_size * MAX_DECOMPRESSED_STREAM_RATIO),
        )
        free_space = int(shutil.disk_usage(directory).free)
        available = max(0, free_space - MIN_TEMPORARY_DISK_RESERVE)
        if available <= 0:
            raise OSError(
                "Temporary Files does not have enough free space for the "
                "compressed MAX scene")
        maximum = min(maximum, available)

        temporary = tempfile.TemporaryFile(
            mode='w+b', prefix='maxasset-stream-', suffix='.bin',
            dir=directory)
        total = 0
        try:
            raw = MaxSectorChainReader(self, entry)
            with io.BufferedReader(raw, buffer_size=4 * 1024 * 1024) as source:
                magic = b'\x28\xB5\x2F\xFD'
                header = bytes(source.peek(6)[:6])
                if header.startswith(b'\xFF\xFF' + magic):
                    source.read(2)
                elif not header.startswith(magic):
                    raise ValueError(
                        "unsupported compressed MAX stream header: %s"
                        % entry.name)
                with zstandard.ZstdDecompressor().stream_reader(
                        source) as reader:
                    while True:
                        chunk = reader.read(4 * 1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > maximum:
                            if maximum == available:
                                raise OSError(
                                    "Temporary Files does not have enough "
                                    "free space for decompressed MAX stream: %s"
                                    % entry.name)
                            raise ValueError(
                                "decompressed MAX stream exceeds the 128 GiB "
                                "disk safety limit: %s" % entry.name)
                        temporary.write(chunk)
            temporary.flush()
            temporary.seek(0)
            print(
                "  disk-backed '%s'... %d bytes in %s" % (
                    entry.name, total, directory))
            return DiskBackedMaxStream(temporary, directory, total)
        except BaseException:
            temporary.close()
            raise

    def openstream(self, filename):
        try:
            sid = self._find(filename)
        except KeyError:
            # MAX 2025+ stores the same logical stream under a compressed
            # sibling name.  Keep callers version-agnostic.
            if (
                    isinstance(filename, str)
                    and '/' not in filename
                    and not filename.casefold().endswith('_compressed')):
                sid = self._find(filename + '_Compressed')
            else:
                raise
        entry = self.direntries[sid]
        if str(entry.name).casefold().endswith('_compressed'):
            if entry.size >= MAX_IN_MEMORY_COMPRESSED_STREAM_SIZE:
                return self._decompress_stream_to_disk(entry)
            stream = self._open(entry.isectStart, entry.size)
            try:
                data = stream.read()
            finally:
                stream.close()
            try:
                return io.BytesIO(
                    self._decompress_stream(data, entry.name))
            except MaxStreamMemoryLimitExceeded:
                return self._decompress_stream_to_disk(entry)
        stream = self._open(entry.isectStart, entry.size)
        return stream


###################
# DATA PROCESSING #
###################

class MaxChunk(object):
    """Representing a chunk of a .max file."""
    __slots__ = "superid", "types", "level", "number", "size", "data"

    def __init__(self, superid, types, level, number, size, data=None):
        self.superid = superid
        self.types = types
        self.data = data
        # Retain the parser coordinates supplied by ChunkReader.  Apart from
        # making diagnostics truthful, the nesting level lets SceneChunk
        # distinguish file-local top-level class records from identically
        # numbered nested data fields before deciding whether a non-renderable
        # heavy helper can be left lazy.
        self.number = int(number)
        self.level = int(level)
        self.size = int(size)
        
    def __str__(self):
        return "%s[%4x]%04X:%s" % ("" * self.level, self.number, self.types, self.data)


def _decode_metadata_text(data):
    """Decode one FileAssetMetaData text field without losing Unicode.

    MAX stores these values as UTF-16LE.  The stream delimiter consumes the
    high zero byte of a trailing ASCII character, so split fields can contain
    an odd number of bytes; restoring that byte before decoding preserves both
    ASCII and non-ASCII texture paths.
    """

    raw = bytes(data or b'')
    if len(raw) % 2:
        raw += b'\x00'
    try:
        return raw.decode('UTF-16LE').rstrip('\x00')
    except UnicodeDecodeError:
        # Retain compatibility with malformed legacy streams while making the
        # replacement visible instead of silently dropping filename bytes.
        return raw.decode('UTF-16LE', 'replace').rstrip('\x00')


class ByteArrayChunk(MaxChunk):
    """A byte array of a .max chunk."""
    __slots__ = ("children",)

    def __init__(self, superid, types, level, number, size, data):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.superid = superid
        # Primitive chunks never acquire children.  A shared immutable empty
        # tuple avoids one list allocation for every primitive; large scenes
        # can contain millions of them.
        self.children = ()

    def get_first(self, types):
        return None

    def set(self, data, fmt, start, end):
        try:
            self.data = struct.unpack_from(fmt, data, start)
        except Exception as exc:
            self.data = data
            # print('\tStructError: %s' % exc)

    def set_string(self, data):
        try:
            self.data = data.decode('UTF-16LE')
        except:
            self.data = data.decode('UTF-8', 'replace')
        finally:
            self.data = data.decode('UTF-16LE', 'ignore')

    def set_meta_data(self, data):
        metadict = {}
        try:
            mdatazip = list(zip(*[iter(data.split(b'\x00\x00\x00'))]*2))
            metadata = list(filter(lambda tpl: b'' not in tpl, mdatazip))
            for mdata in metadata:
                header = mdata[0]
                imgkey = header[-1]
                mtitle = _decode_metadata_text(mdata[1])
                if (len(header) > ROOT_STORE):
                    size = len(header[:-ROOT_STORE])
                    head = struct.unpack('<' + 'IH' * int(size / 6), header[:size])
                    meta = get_longs(header, size, len(header[size:]) // 4)[0]
                    print("  metadata: %s '%s'...%s" % (hex(head[-1]), imgkey, mtitle))
                    metakey = meta[0]
                    metadict[metakey] = [(head[0], head[1])]
                elif metadict and metakey:
                    metadict[metakey].insert(-imgkey, (imgkey, mtitle))
                    print("  imgpath: %s -> '%s: %s'" % (hex(metakey), imgkey, mtitle))
        except:
            self.data = data
            # print('\tStructError: %s' % exc)
        finally:
            self.data = metadict

    def set_data(self, data):
        if (self.types in TYP_NAME):
            self.set_string(data)
        elif (self.types in TYP_LINK):
            self.set(data, '<I', 0, len(data))
        elif (self.types in TYP_REFS):
            self.data = _little_endian_array('I', data)
        elif (self.types in TYP_SHORT):
            self.data = _little_endian_array('H', data)
        elif (self.types in TYP_ARRAY):
            self.data = _little_endian_array('f', data)
        elif (self.types == 0x2510):
            self.set(data, '<' + 'f' * int(len(data) / 4 - 1) + 'I', 0, len(data))
        else:
            self.data = data


class ClassIDChunk(ByteArrayChunk):
    """The class ID subchunk of a .max chunk."""
    __slots__ = ("dll",)

    def __init__(self, superid, types, level, number, size, data):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.superid = 0x5
        self.dll = None

    def set_data(self, data):
        if (self.types == 0x2042):
            self.set_string(data)  # ClsName
        elif (self.types == 0x2060):
            self.set(data, '<IQI', 0, 16)  # DllIndex, ID, SuperID
        else:
            self.data = ":".join("%02x" % (c) for c in data)


class DirectoryChunk(ByteArrayChunk):
    """The directory chunk of a .max file."""
    __slots__ = ()

    def __init__(self, superid, types, level, number, size, data):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.superid = 0x4

    def set_data(self, data):
        if (self.types in (0x2037, 0x2039)):
            self.set_string(data)


class ContainerChunk(MaxChunk):
    """A container chunk in a .max file wich includes byte arrays."""
    __slots__ = ("children", "primReader", "dll")

    def __init__(self, superid, types, level, number, size, data, primReader=ByteArrayChunk):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.primReader = primReader
        self.superid = superid
        self.dll = None

    def __str__(self):
        return "%s[%4x]%04X" % ("" * self.level, self.number, self.types)

    def get_first(self, types):
        for child in self.children:
            if (child.types == types):
                return child
        return None

    def set_data(self, data):
        reader = ChunkReader()
        try:
            self.children = tuple(reader.get_chunks(
                self.superid, data, self.level + 1,
                ContainerChunk, self.primReader))
        finally:
            # Container payloads are only traversal views. Releasing them is
            # essential when a multi-gigabyte Scene is backed by an mmap;
            # primitive children retain their own concrete decoded bytes.
            self.data = None


class SceneChunk(ContainerChunk):
    """The scene chunk of a .max file wich includes the relevant data for blender."""
    __slots__ = ()

    def __init__(self, superid, types, data, number, level, size, primReader=ByteArrayChunk):
        MaxChunk.__init__(self, superid, types, data, number, level, size)
        self.primReader = primReader
        self.superid = 0x2

    def __str__(self):
        return "%s[%4x]%s" % ("" * self.level, self.number, get_cls_name(self))

    def set_data(self, data):
        # print('Scene', "%s %s" % (hex(self.types), self))
        # Class-directory indices are file-local, so never hard-code the
        # observed NodeMonitor chunk type (0x007B in one failing file).  Only
        # level-one Scene entries are class instances; nested chunks reuse the
        # same numeric range for unrelated payload fields.
        ignored_class = (
            self.level == 1
            and get_guid(self) in IGNORED_HEAVY_SCENE_CLASS_GUIDS
        )
        if self.types in IGNORED_HEAVY_SCENE_CONTAINERS or ignored_class:
            self.children = ()
            self.data = None
            return
        reader = ChunkReader()
        try:
            self.children = tuple(reader.get_chunks(
                self.superid, data, self.level + 1,
                SceneChunk, ByteArrayChunk))
        finally:
            self.data = None


class ChunkReader(object):
    """The chunk reader class for decoding the byte arrays."""
    def __init__(self, name=None):
        self.name = name

    def get_chunks(self, superid, data, level, conReader, primReader):
        chunks = []
        offset = 0
        if (len(data) > ROOT_STORE and level == 0):
            root, step = get_short(data, 0)
            long, step = get_long(data, step)
            print("  reading '%s'..." % self.name, len(data))
            if (root == 0x8B1F):
                long, step = get_long(data, step)
                if (long in (0xB000000, 0xA040000, 0x8000001E)):
                    data = zlib.decompress(data, zlib.MAX_WBITS | 32)
            elif (superid in (0xA, 0xB)):
                # Metadata readers use ``bytes.split``.  Container payloads
                # are normally memoryviews now, so retain the old bytes API
                # at this special root-only call site.
                if isinstance(data, memoryview):
                    data = data.tobytes()
                chunk = primReader(superid, root, level, 1, len(data), data)
                chunk.set_meta_data(data)
                return [chunk]
        while offset < len(data):
            # A few valid legacy scenes terminate their root Scene container
            # with ``type=0, signed_size=0x80000000`` before unrelated tail
            # records.  Its masked size is zero.  Treating it as a normal
            # container returns the same offset forever and grows Blender's
            # memory until the process is killed.
            if offset + 6 <= len(data):
                marker_type, marker_size = UNPACK_CHUNK_HEADER(data, offset)
                if marker_type == 0 and marker_size == -0x80000000:
                    break
            next_offset, chunk = self.get_next_chunk(
                superid, data, offset, level,
                len(chunks), conReader, primReader)
            if next_offset <= offset:
                raise ValueError(
                    "MAX chunk parser made no forward progress at byte %d"
                    % offset)
            offset = next_offset
            chunks.append(chunk)
            # Scene is one self-sized root container. Some MAX writers leave
            # old allocation-tail records after that root (25891846 has ~7 MB
            # of them). They are not additional scene instances. Parsing them
            # can reach a truncated stale record and discard an otherwise
            # completely decoded scene. Other streams and nested containers
            # still consume every child; never hide errors inside the root.
            if (self.name == 'Scene' and level == 0 and
                    len(chunks) == 1 and isinstance(chunk, conReader)):
                break
        return chunks

    def get_next_chunk(self, superid, data, offset, level, number, conReader, primReader):
        header = 6
        if offset < 0 or offset + header > len(data):
            raise ValueError('Truncated MAX chunk header at byte %d' % offset)
        typ, siz = UNPACK_CHUNK_HEADER(data, offset)
        chunksize = siz & UNKNOWN_SIZE
        # Classic MAX writes 0 before an extended signed 64-bit chunk size.
        # Very large compressed Scene streams use 1 instead.  A literal chunk
        # size of either value is impossible (both are shorter than the six
        # byte header), so both values are unambiguous extension sentinels.
        if siz in (0, 1):
            if offset + header + 8 > len(data):
                raise ValueError('Truncated MAX extended chunk size at byte %d' % offset)
            siz, = UNPACK_I64(data, offset + header)
            header += 8
            chunksize = siz & MAXFILE_SIZE
        is_container = siz < 0
        if chunksize < header:
            raise ValueError('Invalid MAX chunk size %d at byte %d' % (chunksize, offset))
        # -1 is the explicitly indefinite container used by compressed MAX
        # streams; finite declarations must not read beyond their parent.
        if offset + chunksize > len(data) and not (is_container and siz == -1):
            raise ValueError('Truncated MAX chunk payload at byte %d' % offset)
        if is_container:
            chunk = conReader(superid, typ, level, number, chunksize, data, primReader)
        else:
            chunk = primReader(superid, typ, level, number, chunksize, data)
        payload_start = offset + header
        owned_view = None
        if is_container:
            # Container chunks immediately recurse into their payload.  A
            # bytes slice here used to duplicate every nested container (the
            # Scene stream alone can be hundreds of MB) before it was split
            # into children.  A memoryview retains the original buffer and
            # gives recursive ChunkReaders the same buffer-protocol access
            # required by struct.unpack_from, without copying its payload.
            if isinstance(data, memoryview):
                view = data
            else:
                owned_view = memoryview(data)
                view = owned_view
            chunkdata = view[payload_start:offset + chunksize]
        else:
            # General primitive chunks deliberately remain concrete ``bytes``
            # for legacy decoders using split/decode/exact type checks. Packed
            # numeric arrays are the exception: ByteArrayChunk immediately
            # converts their zero-copy view into compact array.array storage.
            if typ in BULK_NUMERIC_TYPES:
                if isinstance(data, memoryview):
                    view = data
                else:
                    owned_view = memoryview(data)
                    view = owned_view
                chunkdata = view[payload_start:offset + chunksize]
            else:
                chunkdata = bytes(data[payload_start:offset + chunksize])
        try:
            chunk.set_data(chunkdata)
        finally:
            if isinstance(chunkdata, memoryview):
                chunkdata.release()
            if owned_view is not None:
                owned_view.release()
        return offset + chunksize, chunk


def _mnface_triangle_corners(degree, diagonals):
    """Return MAX's explicit MNFace triangulation as local corner triples.

    An MNFace may describe several contours by repeating mesh vertices in its
    corner loop.  Blender rejects such a loop as one polygon.  When bit 0x20
    is set, MAX serializes ``degree - 3`` diagonals as pairs of *local corner
    indices*.  Together with the boundary those diagonals form the exact
    triangulation used by MNMesh, including repeated-vertex compound faces.
    """

    degree = int(degree)
    # Almost every production MNMesh face is already a triangle.  Do not
    # materialize its (usually empty) diagonal payload millions of times.
    if degree < 4:
        return None
    # Quads dominate architectural MAX scenes.  Their one saved diagonal has
    # only two valid possibilities, so avoid constructing frozensets,
    # adjacency sets and a triangle graph millions of times.  The returned
    # tuples exactly match the general graph path's sorted ordering.
    if degree == 4:
        try:
            if len(diagonals) != 2:
                return None
            start, end = int(diagonals[0]), int(diagonals[1])
        except (IndexError, TypeError, ValueError, OverflowError):
            return None
        if start > end:
            start, end = end, start
        if start == 0 and end == 2:
            return ((0, 1, 2), (0, 2, 3))
        if start == 1 and end == 3:
            return ((0, 1, 3), (1, 2, 3))
        return None
    diagonal_values = tuple(int(value) for value in (diagonals or ()))
    if len(diagonal_values) != 2 * (degree - 3):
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
    adjacency = [set() for _ in range(degree)]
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
        for first, second in (
                (triangle[0], triangle[1]),
                (triangle[1], triangle[2]),
                (triangle[2], triangle[0])):
            edge = frozenset((first, second))
            if edge not in uses:
                return None
            uses[edge] += 1
    if (any(uses[edge] != 1 for edge in boundary) or
            any(uses[edge] != 2 for edge in diagonal_edges)):
        return None
    return tuple(sorted(triangles))


def _mnface_triobject_corners(degree, diagonals):
    """Preserve the saved diagonal direction when converting quads to Mesh.

    Geometrically equivalent triangle sorting is NOT index-equivalent to
    MAX's TriObject.  Edit Mesh face masks refer to these exact ordinals.
    Other polygon degrees remain unverified rather than inventing face IDs.
    """
    if degree == 3:
        return ((0, 1, 2),)
    if degree != 4:
        return None
    try:
        if len(diagonals) != 2:
            return None
        start, end = int(diagonals[0]), int(diagonals[1])
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if not (0 <= start < 4 and 0 <= end < 4 and abs(start - end) == 2):
        return None
    return ((start, (start + 1) % 4, end), (end, (end + 1) % 4, start))


def _settings_preserve_original_quad_topology(settings):
    """Return whether this import must retain MAX polygon boundaries.

    MAX Editable Poly/MNMesh faces carry their original corner loop, including
    a quad's display diagonal in ``fbits``.  That diagonal is useful to MAX's
    renderer but is not a reason to split an otherwise valid Blender polygon.
    The marker is private to the importer and never exposed as an object type.
    """

    try:
        return PRESERVE_ORIGINAL_QUAD_TOPOLOGY_TOKEN in settings[1]
    except (IndexError, TypeError):
        return False


class Mesh3d(object):
    """Class representing a editable poly mesh object."""
    def __init__(self):
        self.verts = []
        self.faces = []
        self.polys = []
        self.cords = []
        self.uvids = []
        self.maps = []
        self.mats = []
        self.smoothing_groups = []
        self.points = None
        self.tris = None
        self.raw_face_count = 0
        self.face_source_indices = []
        self.face_corner_indices = []
        self.raw_vertex_count = 0
        self.vertex_slot_map = None
        self.raw_edge_count = 0
        self.map_faces_identity = False
        self.face_records = []
        self.needs_blender_validation = False
        # Diagnostics only.  The data itself remains in ``faces`` and its
        # aligned map/material/smoothing columns.
        self.original_polygon_faces = 0
        self.forced_triangle_faces = 0
        self.triobject_order_exact = True

    def __str__(self):
        coordsize = [len(crds) // 3 for crds in self.cords]
        return "[%d-%s][%d][%d-%s]" % (len(self.verts) // 3,
                                       '/'.join("%d" % c for c in coordsize),
                                       len(self.polys) // 2, len(self.faces),
                                       '/'.join("%d" % len(u) for u in self.uvids))

    def set(self, indices, *, preserve_original_polygons=False,
            max_triobject_order=False):
        """Decode packed MNFace records into Blender polygon loops.

        With ``preserve_original_polygons`` an ordinary MNFace is emitted as
        the exact MAX loop (quad/n-gon included).  MAX's ``fbits`` diagonal is
        deliberately ignored in that case: it only describes a render/display
        tessellation of the same polygon.  Compound faces that repeat a vertex
        cannot be represented by Blender as one polygon, so their serialized
        MAX diagonal triangulation remains the authoritative safe fallback.
        """
        self.original_polygon_faces = 0
        self.forced_triangle_faces = 0
        self.triobject_order_exact = True
        faces = []
        mats = []
        smoothing_groups = []
        source_indices = []
        corner_indices = []
        identity_alignment = True
        for source_index, point in enumerate(indices):
            smoothing_group = int(getattr(point, 'flag3', 0))
            # MNMesh retains zero-corner tombstones for deleted faces.  They
            # must not become Blender polygons, but their original ordinals
            # are needed to align TVFace/map-channel tables.
            if not point.points or (point.flags & MN_DEAD):
                if identity_alignment:
                    source_indices.extend(range(len(faces)))
                    corner_indices.extend(
                        tuple(range(len(existing))) for existing in faces)
                    identity_alignment = False
                continue
            face = self.remap_face(point.points)
            if face is None:
                if identity_alignment:
                    source_indices.extend(range(len(faces)))
                    corner_indices.extend(
                        tuple(range(len(existing))) for existing in faces)
                    identity_alignment = False
                continue
            # A regular Editable Poly/MNMesh quad or n-gon has a complete,
            # non-repeating vertex loop.  Preserve it exactly rather than
            # trying to infer a quad later from display triangles.  This keeps
            # UV loop order, material IDs and smoothing groups one-to-one.
            if (preserve_original_polygons and not max_triobject_order and len(face) >= 3 and
                    len(set(face)) == len(face)):
                faces.append(face)
                mats.append(point.group)
                smoothing_groups.append(smoothing_group)
                self.original_polygon_faces += 1
                if not identity_alignment:
                    source_indices.append(source_index)
                    corner_indices.append(tuple(range(len(face))))
                continue
            triangles = None
            if max_triobject_order and len(face) != 3:
                triangles = _mnface_triobject_corners(len(face), point.fbits)
                if triangles is None:
                    self.triobject_order_exact = False
            if triangles is None:
                triangles = (
                    _mnface_triangle_corners(len(face), point.fbits)
                    if len(face) >= 4 and point.fbits else None)
            if triangles is not None:
                mapped = [
                    [face[corner] for corner in triangle]
                    for triangle in triangles
                ]
                # Repeated boundary vertices are valid in MAX's compound
                # MNFace, but each explicit triangle must still contain three
                # distinct mesh vertices before Blender can represent it.
                if all(
                        triangle[0] != triangle[1] and
                        triangle[1] != triangle[2] and
                        triangle[0] != triangle[2]
                        for triangle in mapped):
                    if identity_alignment:
                        source_indices.extend(range(len(faces)))
                        corner_indices.extend(
                            tuple(range(len(existing))) for existing in faces)
                        identity_alignment = False
                    faces.extend(mapped)
                    mats.extend([point.group] * len(mapped))
                    smoothing_groups.extend([smoothing_group] * len(mapped))
                    source_indices.extend([source_index] * len(mapped))
                    corner_indices.extend(triangles)
                    self.forced_triangle_faces += len(mapped)
                    continue
            faces.append(face)
            mats.append(point.group)
            smoothing_groups.append(smoothing_group)
            if not identity_alignment:
                source_indices.append(source_index)
                corner_indices.append(tuple(range(len(face))))
        # The packed 0x011A table is authoritative when present.  Some MAX
        # files also retain legacy 0x0118 face chunks; appending the packed
        # table to those records duplicates geometry and loses UV provenance.
        self.faces = faces
        self.mats = mats
        self.smoothing_groups = smoothing_groups
        self.raw_face_count = len(indices)
        self.map_faces_identity = (
            identity_alignment and len(faces) == len(indices))
        self.face_source_indices = (
            [] if self.map_faces_identity else source_indices)
        self.face_corner_indices = (
            [] if self.map_faces_identity else corner_indices)

    def remap_face(self, face):
        """Map sparse MNVert source slots to compact Blender indices."""

        if self.vertex_slot_map is None:
            # Keep ordinary, dense MNMesh face lists by reference.  They are
            # immutable for the remainder of decoding, and copying every face
            # accounted for millions of allocations on large scenes.
            return face if isinstance(face, list) else list(face)
        remapped = []
        for source_slot in face:
            if source_slot < 0 or source_slot >= len(self.vertex_slot_map):
                return None
            compact_index = self.vertex_slot_map[source_slot]
            if compact_index < 0:
                return None
            remapped.append(compact_index)
        return remapped

    def remap_existing_faces(self):
        """Remap legacy per-face records while retaining source ordinals."""

        raw_faces = list(self.faces)
        raw_mats = list(self.mats)
        raw_smoothing_groups = list(self.smoothing_groups)
        faces = []
        mats = []
        smoothing_groups = []
        source_indices = []
        corner_indices = []
        identity_alignment = True
        for source_index, face in enumerate(raw_faces):
            remapped = self.remap_face(face)
            if remapped is None:
                if identity_alignment:
                    source_indices.extend(range(len(faces)))
                    corner_indices.extend(
                        tuple(range(len(existing))) for existing in faces)
                    identity_alignment = False
                continue
            faces.append(remapped)
            mats.append(
                raw_mats[source_index]
                if source_index < len(raw_mats) else 0)
            smoothing_groups.append(
                raw_smoothing_groups[source_index]
                if source_index < len(raw_smoothing_groups) else 0)
            if not identity_alignment:
                source_indices.append(source_index)
                corner_indices.append(tuple(range(len(remapped))))
        self.faces = faces
        self.mats = mats
        self.smoothing_groups = smoothing_groups
        self.raw_face_count = len(raw_faces)
        self.map_faces_identity = (
            identity_alignment and len(faces) == len(raw_faces))
        self.face_source_indices = (
            [] if self.map_faces_identity else source_indices)
        self.face_corner_indices = (
            [] if self.map_faces_identity else corner_indices)

    def aligned_map_faces(self, map_faces):
        """Align an MNMesh map channel with its live geometry face ordinals."""

        if map_faces is None:
            return []
        if (self.map_faces_identity and self.raw_face_count > 0
                and len(map_faces) == self.raw_face_count):
            return map_faces
        faces = (
            map_faces if isinstance(map_faces, list) else list(map_faces))
        if (
                self.raw_face_count > 0
                and len(faces) == self.raw_face_count
                and len(self.face_source_indices) == len(self.faces)):
            aligned = []
            for output_index, source_index in enumerate(
                    self.face_source_indices):
                source_face = faces[source_index]
                corners = (
                    self.face_corner_indices[output_index]
                    if output_index < len(self.face_corner_indices)
                    else tuple(range(len(source_face)))
                )
                try:
                    aligned.append([source_face[index] for index in corners])
                except (IndexError, TypeError):
                    # ``draw_map`` will neutralize this one malformed face
                    # without discarding the valid geometry around it.
                    aligned.append([])
            return aligned
        return faces


class Point3d(object):
    """Class representing a three dimensional vector plus pointflag."""
    __slots__ = ('points', 'flags', 'group', 'flag1', 'flag2', 'flag3', 'fbits')

    def __init__(self):
        self.points = None
        self.flags = 0
        self.group = 0
        self.flag1 = 0
        self.flag2 = 0
        self.flag3 = 0
        self.fbits = []

    def __str__(self):
        return "[%s]:'%X'%x,%x,%x[%s]" % ('/'.join("%d" % p for p in self.points),
                                         self.group, self.flag1, self.flag2, self.flag3,
                                         ','.join("%x" % f for f in self.fbits))


class Material(object):
    """Representing a material chunk of a scene chunk."""
    def __init__(self):
        self.data = {}

    def set(self, name, value):
        self.data[name] = value

    def get(self, name, default=None):
        value = None
        if (name in self.data):
            value = self.data[name]
        if (value is None):
            return default
        return value


def get_node(index):
    if isinstance(index, tuple):
        index = index[0]
    global SCENE_LIST
    if (index < len(SCENE_LIST[0].children)):
        return SCENE_LIST[0].children[index]
    return None


def get_node_parent(node):
    parent = None
    if (node):
        chunk = node.get_first(0x0960)
        if (chunk and len(chunk.data) > 3):
            idx, offset = get_long(chunk.data, 0)
            parent = get_node(idx)
    return parent


def get_node_flags(node):
    """Return the serialized 3ds Max INode flags without losing its parent."""

    if node is None:
        return 0
    chunk = node.get_first(0x0960)
    data = getattr(chunk, 'data', None)
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 8:
        return 0
    try:
        flags, _offset = get_long(data, 4)
        return int(flags)
    except (IndexError, struct.error, TypeError, ValueError):
        return 0


def is_group_head_node(node):
    return bool(get_node_flags(node) & MAX_NODE_GROUP_HEAD_FLAG)


def is_group_member_node(node):
    return bool(get_node_flags(node) & MAX_NODE_GROUP_MEMBER_FLAG)


def is_hidden_node(node):
    """Return whether MAX saved this scene node as explicitly hidden."""

    return bool(
        node is not None and (
            node.get_first(0x0975) is not None or
            get_node_flags(node) & MAX_NODE_HIDDEN_FLAG))


def is_hidden_layer(layer):
    """Return whether the MAX layer referenced by a node is hidden."""

    if layer is None:
        return False
    chunk = layer.get_first(0x1020)
    data = getattr(chunk, 'data', None)
    try:
        if isinstance(data, (bytes, bytearray, memoryview)):
            flags, _offset = get_long(data, 0)
        else:
            flags = int(data[0])
    except (IndexError, struct.error, TypeError, ValueError):
        return False
    return bool(int(flags) & MAX_LAYER_HIDDEN_FLAG)


def apply_node_visibility(node, layer, created):
    """Preserve MAX node/layer hiding on all Blender objects it produced."""

    node_hidden = is_hidden_node(node)
    layer_hidden = is_hidden_layer(layer)
    if not node_hidden and not layer_hidden:
        return 0
    count = 0
    for obj in created:
        try:
            obj.hide_render = True
            obj.hide_viewport = True
            obj.hide_set(True)
            obj['max_source_hidden'] = bool(node_hidden)
            obj['max_layer_hidden'] = bool(layer_hidden)
            count += 1
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    return count


def get_node_name(node):
    if (node):
        name = node.get_first(0x0962)
        if (name):
            return name.data
    return node.__class__.__name__


def get_class(chunk):
    global CLS_DIR3_LIST
    if chunk and (chunk.types < len(CLS_DIR3_LIST)):
        return CLS_DIR3_LIST[chunk.types]
    return None


def get_dll(chunk):
    global DLL_DIR_LIST
    dll = chunk.get_first(0x2060)
    if (dll):
        idx = dll.data[0]
        if (idx < len(DLL_DIR_LIST)):
            return DLL_DIR_LIST[idx]
    return None


def get_metadata(index):
    global META_DATA
    pathdata = META_DATA[0].data if META_DATA else None
    if not isinstance(pathdata, dict):
        return None

    def record_path(record):
        if (isinstance(record, (tuple, list)) and record
                and isinstance(record[0], (tuple, list)) and len(record[0]) > 1):
            value = record[0][1]
            return value if isinstance(value, str) and value else None
        return None

    pathname = record_path(pathdata.get(index))
    if pathname:
        return pathname
    for uid in pathdata.values():
        if (isinstance(uid, (tuple, list)) and len(uid) > 2
                and isinstance(uid[2], (tuple, list)) and index in uid[2]):
            pathname = record_path(uid)
            if pathname:
                return pathname
    # An unresolved asset ID is not a filename. Returning the entire metadata
    # dictionary used to contaminate bitmap paths and generated material names.
    return None


def get_guid(chunk):
    clid = get_class(chunk)
    if (clid):
        guid = clid.get_first(0x2060)
        if guid is not None:
            return guid.data[1]
    return chunk.types if chunk else 0


def get_super_id(chunk):
    clid = get_class(chunk)
    if (clid):
        suid = clid.get_first(0x2060)
        if suid is not None:
            return suid.data[2]
    return 0x0


def get_cls_name(chunk):
    clid = get_class(chunk)
    if (clid and clid.get_first(0x2042)):
        cls_name = clid.get_first(0x2042).data
        try:
            return "'%s'" % (cls_name)
        except:
            return "'%r'" % (cls_name)
    return u"%04X" % (chunk.types)


def get_references(chunk):
    references = []
    if chunk is None:
        return references
    refs = chunk.get_first(0x2034)
    if (refs):
        references = [get_node(idx) for idx in refs.data]
    return references


def get_reference(chunk):
    references = {}
    refs = chunk.get_first(0x2035)
    if (refs):
        offset = 1
        while offset < len(refs.data):
            key = refs.data[offset]
            offset += 1
            idx = refs.data[offset]
            offset += 1
            references[key] = get_node(idx)
    return references


def get_vray_override_material_slots(chunk):
    """Return VRayOverrideMtl's PB2 and five material slots.

    Different V-Ray generations serialize the same wrapper in either the
    ordered 0x2034 reference table or the keyed 0x2035 table.  Some files even
    contain a sparse mixture of both.  Normalize those layouts here so Cycles
    and native Blender V-Ray consume exactly the same children.
    """

    ordered = get_references(chunk)
    keyed = get_reference(chunk)

    def is_parameter_block(reference):
        return reference is not None and get_guid(reference) in {0x8, 0x82}

    parameter = ordered[0] if ordered and is_parameter_block(ordered[0]) else None
    if parameter is None and is_parameter_block(keyed.get(0)):
        parameter = keyed.get(0)
    if parameter is None:
        parameter = next((
            reference for reference in tuple(ordered) + tuple(keyed.values())
            if is_parameter_block(reference)
        ), None)

    slots = []
    for index in range(1, 6):
        reference = ordered[index] if index < len(ordered) else None
        if reference is None:
            reference = keyed.get(index)
        slots.append(reference)

    # Retain the tolerant legacy fallback for damaged files whose Base child
    # exists but has lost its table key.
    if slots[0] is None:
        slots[0] = next((
            reference for reference in tuple(ordered) + tuple(keyed.values())
            if reference is not None and not is_parameter_block(reference)
        ), None)
    return parameter, tuple(slots)


def _detach_mmap_chunk_views(chunks):
    """Detach exceptional primitive views before their mmap is closed."""

    pending = list(chunks or ())
    detached = 0
    while pending:
        chunk = pending.pop()
        data = getattr(chunk, 'data', None)
        if isinstance(data, memoryview):
            chunk.data = data.tobytes()
            data.release()
            detached += 1
        pending.extend(getattr(chunk, 'children', ()))
    return detached


def read_chunks(maxfile, name, conReader=ContainerChunk, primReader=ByteArrayChunk, superId=None):
    with maxfile.openstream(name) as file:
        if getattr(file, 'maxasset_disk_backed', False):
            if file.size <= 0:
                return []
            scene = mmap.mmap(
                file.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                reader = ChunkReader(name)
                result = reader.get_chunks(
                    superId, scene, 0, conReader, primReader)
                _detach_mmap_chunk_views(result)
                # No container retains its traversal memoryview, so the mmap
                # can be closed before the TemporaryFile context deletes it.
                return result
            finally:
                scene.close()
        scene = file.read()
        reader = ChunkReader(name)
        return reader.get_chunks(superId, scene, 0, conReader, primReader)


def read_class_data(maxfile, filename):
    global CLS_DATA
    CLS_DATA = read_chunks(maxfile, 'ClassData', superId=6)


def _unwrap_compressed_auxiliary_root(chunks, expected_type):
    """Remove the indefinite-size wrapper used by compressed directories."""

    if (
            len(chunks) == 1
            and getattr(chunks[0], 'types', None) == expected_type
            and hasattr(chunks[0], 'children')):
        return list(chunks[0].children)
    return chunks


def read_class_directory(maxfile, filename):
    global CLS_DIR3_LIST
    try:
        CLS_DIR3_LIST = read_chunks(maxfile, 'ClassDirectory3', ContainerChunk, ClassIDChunk)
    except:
        CLS_DIR3_LIST = read_chunks(maxfile, 'ClassDirectory', ContainerChunk, ClassIDChunk)
    CLS_DIR3_LIST = _unwrap_compressed_auxiliary_root(
        CLS_DIR3_LIST, 0x2204)
    for clsdir in CLS_DIR3_LIST:
        clsdir.dll = get_dll(clsdir)


def read_config(maxfile, filename):
    global CONFIG
    CONFIG = read_chunks(maxfile, 'Config', superId=7)
    CONFIG = _unwrap_compressed_auxiliary_root(CONFIG, 0x2206)


def read_directory(maxfile, filename):
    global DLL_DIR_LIST
    DLL_DIR_LIST = read_chunks(maxfile, 'DllDirectory', ContainerChunk, DirectoryChunk)
    DLL_DIR_LIST = _unwrap_compressed_auxiliary_root(
        DLL_DIR_LIST, 0x2203)


def read_video_postqueue(maxfile, filename):
    global VID_PST_QUE
    VID_PST_QUE = read_chunks(maxfile, 'VideoPostQueue', superId=8)


def calc_mnvert_slots(data):
    """Decode a sparse MNVert array and retain its source-slot mapping.

    MAX serializes an ``MN_DEAD`` vertex as its four-byte flags only; a live
    slot stores flags followed by ``Point3``.  Faces continue to reference the
    original sparse slot domain, so returning only compact coordinates is not
    sufficient.
    """

    points = []
    count, offset = get_long(data, 0)
    if count > max(0, (len(data) - offset) // 4):
        raise ValueError("MNVert slot count exceeds its payload")
    slot_map = [-1] * count
    for source_slot in range(count):
        flags, offset = get_long(data, offset)
        if flags & MN_DEAD:
            continue
        flt, offset = get_floats(data, offset, 3)
        slot_map[source_slot] = len(points) // 3
        points.extend(flt)
    trailing = data[offset:]
    if trailing and any(trailing):
        raise ValueError("MNVert stream contains unexpected trailing data")
    return points, slot_map


def calc_point(data):
    """Compatibility wrapper returning compact MNVert coordinates only."""

    return calc_mnvert_slots(data)[0]


def calc_point_float(data):
    points = []
    long, offset = get_long(data, 0)
    while (offset < len(data)):
        flt, offset = get_floats(data, offset, 3)
        points.extend(flt)
    return points


def calc_point_3d(chunk):
    data = chunk.data
    count, offset = get_long(data, 0)
    pointlist = []
    # The leading count is the authoritative number of MNFace slots.  Do not
    # interpret trailing alignment/padding bytes as additional faces because
    # raw face ordinals are also used to align every map channel.
    for _ in range(count):
        try:
            pt = Point3d()
            degree, offset = get_long(data, offset)
            if degree > max(0, (len(data) - offset - 2) // 4):
                break
            pt.points, offset = get_longs(data, offset, degree)
            pt.flags, offset = get_short(data, offset)
            if ((pt.flags & 0x01) != 0):
                (pt.flag1, pt.flag2), offset = get_shorts(data, offset, 2)
            if ((pt.flags & 0x08) != 0):
                pt.group, offset = get_short(data, offset)
            if ((pt.flags & 0x10) != 0):
                pt.flag3, offset = get_long(data, offset)
            if ((pt.flags & 0x20) != 0):
                fbit_count = 2 * (degree - 3)
                if fbit_count < 0:
                    break
                pt.fbits, offset = get_longs(data, offset, fbit_count)
        except (struct.error, ValueError):
            break
        # Preserve empty/dead MNMesh face records here.  Mesh3d.set() filters
        # them from geometry while retaining their source ordinals so every
        # map channel can discard the matching TVFace records.
        pointlist.append(pt)
    return pointlist


def get_point(floatval, default=0.0):
    uid = get_guid(floatval)
    if (uid == 0x2007):  # Bezier-Float
        flv = floatval.get_first(0x7127)
        if (flv):
            try:
                return flv.get_first(0x2501).data[0]
            except:
                print("SyntaxError: %s - assuming 0.0!\n" % (floatval))
        return default
    if (uid == FLOAT_POINT):  # Float Wire
        flv = get_references(floatval)[0]
        return get_point(flv)
    else:
        return default


def get_point_3d(chunk, default=0.0):
    floats = []
    if (chunk):
        refs = get_references(chunk)
        for fl in refs:
            flt = get_point(fl, default)
            if (fl is not None):
                floats.append(flt)
    return floats


def get_point_array(values):
    verts = []
    if len(values) >= 4:
        count, offset = get_long(values, 0)
        while (count > 0):
            floats, offset = get_floats(values, offset, 3)
            verts.extend(floats)
            count -= 1
    return verts


def get_mesh_face_records(data):
    count, offset = get_long(data, 0)
    records = []
    while count > 0:
        poly, offset = get_longs(data, offset, 3)
        smoothing, offset = get_long(data, offset)
        (edge_visibility, material), offset = get_shorts(data, offset, 2)
        records.append((
            tuple(int(index) for index in poly),
            int(smoothing), int(edge_visibility), int(material)))
        count -= 1
    return records


def get_mesh_polys(data):
    records = get_mesh_face_records(data)
    polygons = [list(record[0]) for record in records]
    mats = [record[3] for record in records]
    return polygons, mats


def get_face_chunks(chunk):
    faceflags = get_long(chunk.data)
    facechunk = chunk.get_first(0x0110)
    matlchunk = chunk.get_first(0x0130)
    size, step = get_long(facechunk.data)
    face, step = get_longs(facechunk.data, step, size)
    matid = get_short(matlchunk.data)[0] if matlchunk else 0
    return face, matid


def get_poly_data(chunk):
    offset = 0
    polylist = []
    data = chunk.data
    while (offset < len(data)):
        count, offset = get_long(data, offset)
        points, offset = get_longs(data, offset, count)
        polylist.append(points)
    return polylist


def get_poly_loops(chunk):
    looplist = []
    data = chunk.data
    counts, offset = get_long(data)
    while (offset < len(data)):
        count, offset = get_long(data, offset)
        point, offset = get_longs(data, offset, 2)
        (lp, sp), offset = get_longs(data, offset, 2)
        flags, offset = get_long(data, offset)
        loops = (*point, lp) if sp == FREESECT else point + (lp, sp)
        looplist.append(loops)
    return looplist


def get_uvw_coords(chunk):
    offset = 0
    uvindex = []
    data = chunk.data
    while (offset < len(data)):
        idx, offset = get_long(data, offset)
        uvindex.append(idx)
    cnt = uvindex.pop(0)
    facelist = list(zip(*[iter(uvindex)]*3))
    uvindex.clear()
    return facelist


def get_tri_data(chunk):
    vindex = []
    data = chunk.data
    head, offset = get_long(data)
    while (offset < head):
        idx, offset = get_long(data, offset)
        vindex.append(idx)
    triangles = list(zip(*[iter(vindex)]*3))
    return triangles


def calc_mnedge_slot_map(
        vertex_adjacency, raw_edge_count, compact_vertex_count,
        compact_edges):
    """Map sparse MAX MNEdge slots onto the emitted compact edge domain.

    The 0x0310 table stores two arrays for every live MNVert.  The first is
    the list of incident *raw* MNEdge slots; deleted edge slots remain in the
    0x010A domain and therefore cannot be addressed by Blender's compact edge
    indices directly.  Compound MNFace triangulation can also add Blender-only
    diagonals, so the mapping intentionally covers a subset of compact edges.
    """

    try:
        raw_count = int(raw_edge_count)
    except (TypeError, ValueError):
        return ()
    try:
        vertex_count = int(compact_vertex_count)
    except (TypeError, ValueError):
        return ()
    if (raw_count <= 0 or vertex_count <= 0 or
            len(vertex_adjacency or ()) < vertex_count * 2):
        return ()

    incident = {}
    for vertex_index in range(vertex_count):
        try:
            raw_slots = vertex_adjacency[2 * vertex_index]
        except (IndexError, TypeError):
            return ()
        for value in raw_slots:
            try:
                source_slot = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= source_slot < raw_count:
                endpoints = incident.setdefault(source_slot, [])
                if vertex_index not in endpoints:
                    endpoints.append(vertex_index)

    compact_by_key = {
        (min(int(start), int(end)), max(int(start), int(end))): index
        for index, (start, end) in enumerate(compact_edges)
        if int(start) != int(end)
    }
    slot_map = [-1] * raw_count
    used_compact = set()
    for source_slot, endpoints in incident.items():
        if len(endpoints) != 2:
            continue
        key = (min(endpoints), max(endpoints))
        compact_index = compact_by_key.get(key)
        if compact_index is None or compact_index in used_compact:
            continue
        slot_map[source_slot] = compact_index
        used_compact.add(compact_index)
    return tuple(slot_map) if used_compact else ()


def calc_mnsubdivision_topology(
        vertex_adjacency, raw_edge_count, compact_vertex_count, faces):
    """Recover MAX's raw MNEdge multigraph for exact subdivision.

    Blender cannot store two mesh edges with the same endpoint pair.  MAX's
    MNMesh can, and TurboSmooth evaluates such slots independently.  The
    first array for each vertex in 0x0310 lists its incident raw MNEdge
    indices, which is sufficient to recover the multigraph without relying
    on undocumented flag words in 0x010A.

    Return empty tables for ordinary topology.  For a parallel-edge cage,
    return the raw edge slot array plus the slot used by every face corner.
    Any ambiguous/incomplete domain is rejected so normal Blender
    subdivision remains the safe fallback.
    """

    try:
        raw_count = int(raw_edge_count)
        vertex_count = int(compact_vertex_count)
    except (TypeError, ValueError):
        return (), ()
    if (raw_count <= 0 or vertex_count <= 0 or
            len(vertex_adjacency or ()) < vertex_count * 2):
        return (), ()

    incident = [[] for _index in range(raw_count)]
    for vertex_index in range(vertex_count):
        try:
            raw_slots = vertex_adjacency[2 * vertex_index]
        except (IndexError, TypeError):
            return (), ()
        for value in raw_slots:
            try:
                source_slot = int(value)
            except (TypeError, ValueError):
                continue
            if (0 <= source_slot < raw_count and
                    vertex_index not in incident[source_slot]):
                incident[source_slot].append(vertex_index)

    raw_edges = [None] * raw_count
    slots_by_key = {}
    for source_slot, endpoints in enumerate(incident):
        if len(endpoints) != 2 or endpoints[0] == endpoints[1]:
            continue
        edge = (int(endpoints[0]), int(endpoints[1]))
        raw_edges[source_slot] = edge
        key = (min(edge), max(edge))
        slots_by_key.setdefault(key, []).append(source_slot)

    if not any(len(slots) > 1 for slots in slots_by_key.values()):
        return (), ()

    occurrences = {}
    for face_index, face in enumerate(faces):
        for corner, (start, end) in enumerate(
                zip(face, face[1:] + face[:1])):
            key = (min(int(start), int(end)), max(int(start), int(end)))
            occurrences.setdefault(key, []).append((face_index, corner))

    face_edges = [[-1] * len(face) for face in faces]
    used_slots = set()
    for key, edge_occurrences in occurrences.items():
        source_slots = slots_by_key.get(key, ())
        if len(source_slots) == 1:
            assignments = [source_slots[0]] * len(edge_occurrences)
        elif len(source_slots) == len(edge_occurrences):
            # Parallel raw edges with identical endpoints are separate MAX
            # boundaries. Their saved slot order and MNFace order are both
            # stable, making the one-to-one pairing deterministic.
            assignments = list(source_slots)
        else:
            return (), ()
        for (face_index, corner), source_slot in zip(
                edge_occurrences, assignments):
            face_edges[face_index][corner] = int(source_slot)
            used_slots.add(int(source_slot))

    live_slots = {
        index for index, edge in enumerate(raw_edges) if edge is not None}
    if (used_slots != live_slots or
            any(index < 0 for row in face_edges for index in row)):
        return (), ()
    return tuple(raw_edges), tuple(tuple(row) for row in face_edges)


def get_property(properties, idx):
    for child in properties.children:
        data = getattr(child, 'data', None)
        if (data is not None and len(data) > 5
                and not isinstance(data, (tuple, array.array))):
            if (get_short(data, 0)[0] == idx):
                return child
    return None


def get_asset_metadata_path(chunk):
    """Resolve a FileAssetMetaData3 reference stored inside a ParamBlock.

    Modern renderer plug-ins (including CoronaBitmap) do not necessarily store
    a filename string in the map object.  Instead they store a 16-byte asset
    identifier in a child ``0xF/0x2`` chunk.  The final little-endian dword is
    the key used by the MAX file's FileAssetMetaData3 stream.
    """
    if chunk is None:
        return None

    def find_asset_id(container):
        for child in getattr(container, 'children', ()):
            if child.types == 0xF:
                for asset in getattr(child, 'children', ()):
                    data = getattr(asset, 'data', None)
                    if asset.types == 0x2 and isinstance(data, (bytes, bytearray)) and len(data) >= 16:
                        yield struct.unpack_from('<I', data, len(data) - 4)[0]
            yield from find_asset_id(child)

    for parameter in get_references(chunk):
        for asset_id in find_asset_id(parameter):
            path = get_metadata(asset_id)
            if path:
                return path
    return None


def _get_bitmap_paramblock_path(chunk):
    """Read the filename owned by a native Bitmap's PB_BITMAP block.

    A MAX file can retain an older Asset Tracker identifier alongside the
    current Bitmap filename.  The PB_BITMAP reference is the value displayed
    by 3ds Max and exported by FBX, so it is authoritative for native Bitmap
    maps.  Renderer maps which only store an asset identifier continue to use
    :func:`get_asset_metadata_path`.
    """

    if chunk is None:
        return None
    pathstring = None
    matlib = None
    parameters = get_references(chunk)
    if (len(parameters) >= 2) and parameters[1]:
        custom = parameters[1].get_first(0x3)
        if (custom is not None):
            pathchunk = custom.get_first(0x1230)
            pathlink = custom.get_first(0x1260)
            if (pathchunk and pathchunk.data):
                pathstring = pathchunk.data
            elif (pathlink and pathlink.children):
                matlib = pathlink.children[0]
        else:
            references = get_references(parameters[1])
            for reference in references:
                if reference is not None:
                    for ref in reference.children:
                        imglink = ref.get_first(0x1260)
                        if imglink and imglink.children:
                            matlib = imglink.children[0]
            if matlib is None:
                for block in parameters[1].children:
                    if (block.children and get_guid(block) == 0x3333):
                        matlib = block.children[0]
    if (matlib and matlib.data):
        idsize = len(matlib.data[:-4])
        metaidx = get_longs(
            matlib.data, idsize, len(matlib.data[idsize:]) // 4)[0]
        pathstring = get_metadata(metaidx[0])
    return pathstring


def get_bitmap(chunk):
    if chunk is None:
        return None
    asset_path = get_asset_metadata_path(chunk)
    uid = get_guid(chunk)
    class_name = get_cls_name(chunk).strip("'").casefold()
    native_bitmap = (
        uid == BITMAP_TEX or class_name in {'bitmap', 'bitmaptexture'})
    if not native_bitmap and asset_path:
        return asset_path
    paramblock_path = _get_bitmap_paramblock_path(chunk)
    if native_bitmap:
        return paramblock_path or asset_path
    return paramblock_path


def get_texmap(chunk):
    texpath = None
    parameters = get_references(chunk)
    attributes = get_references(parameters[0])
    properties = get_references(attributes[1])
    for prop in properties:
        propname = next(
            (pc.data.decode("UTF-16", "ignore") for pc in prop.children if pc.types == 1), None)
        if propname == "filename":
            view = next(
                (ck.children[3] for ck in prop.children if ck.types == 3), None)
            if view:
                uid = get_long(view.children[0].data, 0)[0] 
                texpath = get_metadata(uid)
    return texpath


def get_chunk_display_name(chunk):
    """Return the saved MAX object name without flattening its graph."""
    if chunk is None:
        return ""
    named = chunk.get_first(0x0FA0)
    if named is not None:
        label = named.get_first(0x4001)
        if label is not None and label.data:
            return str(label.data)
    # Native Bitmap and several legacy maps store their Slate/Compact editor
    # instance name under a material header rather than 0x0FA0.  Keeping this
    # value lets per-map settings remain distinguishable (for example
    # ``Map #9839`` and ``Map #9838`` using the same source image).
    header = chunk.get_first(0x4000)
    if header is not None:
        label = header.get_first(0x4001)
        if label is not None and label.data:
            return str(label.data)
    try:
        label = get_material_name(chunk)
        if label:
            return label
    except Exception:
        pass
    return get_cls_name(chunk).strip("'")


def get_wrapper_material_name(chunk):
    """Recover wrapper labels saved inside legacy material-header chunks."""

    name = get_chunk_display_name(chunk)
    cls_name = get_cls_name(chunk).strip("'").lstrip('\r')
    if name and name != cls_name:
        return name
    for chunk_type in (0x4000, 0x21B0):
        header = chunk.get_first(chunk_type) if chunk is not None else None
        data = getattr(header, 'data', None)
        if not isinstance(data, (bytes, bytearray)):
            continue
        candidates = []
        for match in re.finditer(rb'(?:[\x20-\x7E]\x00){3,}', bytes(data)):
            try:
                candidate = match.group(0).decode('utf-16-le').strip()
            except UnicodeDecodeError:
                continue
            if candidate:
                candidates.append(candidate)
        if candidates:
            return max(candidates, key=len)
    return name or cls_name


def _get_param_scalar_data(block, idx):
    """Return scalar bytes from current PB2 or legacy nested ParamBlock."""

    if block is None:
        return None
    # Legacy ParamBlock containers have a composite ``data`` payload whose
    # first bytes can resemble a PB2 property id.  Decode their explicit
    # child id/value records first so that index 1 does not accidentally read
    # the container's trailing zero instead of the animated scalar.
    for child in getattr(block, 'children', ()):
        if child.types != 0x0002 or not getattr(child, 'children', None):
            continue
        index_chunk = child.get_first(0x0003)
        raw_index = getattr(index_chunk, 'data', None)
        if not isinstance(raw_index, (bytes, bytearray)) or len(raw_index) < 4:
            continue
        try:
            parameter_index = struct.unpack_from('<I', raw_index, 0)[0]
        except struct.error:
            continue
        if parameter_index != idx:
            continue
        for value_type in (0x0100, 0x0101, 0x0102, 0x0103):
            value = child.get_first(value_type)
            raw_value = getattr(value, 'data', None)
            if isinstance(raw_value, (bytes, bytearray)) and len(raw_value) >= 4:
                return raw_value
    prop = get_property(block, idx)
    data = getattr(prop, 'data', None)
    payload = _saved_param_payload(data, 4)
    if payload is not None:
        return payload
    return None


def _saved_param_payload(data, size):
    """Return a saved PB2 value without decoding its absent-value marker.

    Modern ParamBlock2 records have a 15-byte property header.  When a value
    equals the plug-in default MAX stores only that header and terminates it
    with ``0x80000000``; the previous decoder read those header bytes as the
    actual int/float/Point3.  CoronaBitmap defaults consequently became
    channel 2147483648, near-zero texture sizes and real-world mapping.

    Legacy direct records shorter than the PB2 header remain supported.
    """

    if not isinstance(data, (bytes, bytearray, memoryview)):
        return None
    length = len(data)
    required = max(1, int(size))
    if length >= 15:
        if length < 15 + required:
            return None
        return data[length - required:length]
    if length >= required:
        return data[length - required:length]
    return None


def get_param_float(block, idx, default=0.0):
    data = _get_param_scalar_data(block, idx)
    if data is None:
        return default
    try:
        return get_float(data, len(data) - 4)[0]
    except Exception:
        return default


def get_param_int(block, idx, default=0):
    data = _get_param_scalar_data(block, idx)
    if data is None:
        return default
    try:
        return i32(data, len(data) - 4)
    except Exception:
        return default


def get_param_bool(block, idx, default=False):
    return bool(get_param_int(block, idx, int(default)))


def get_param_vector(block, idx, default=(0.0, 0.0, 0.0)):
    if block is None:
        return default
    for entry in getattr(block, 'children', ()):
        if entry.types != 0x0002 or not getattr(entry, 'children', None):
            continue
        index_chunk = entry.get_first(0x0003)
        raw_index = getattr(index_chunk, 'data', None)
        if not isinstance(raw_index, (bytes, bytearray)) or len(raw_index) < 4:
            continue
        try:
            if struct.unpack_from('<I', raw_index, 0)[0] != idx:
                continue
        except struct.error:
            continue
        for vector_type in (0x0102, 0x0103):
            vector = entry.get_first(vector_type)
            data = getattr(vector, 'data', None)
            if (vector_type == 0x0103 and
                    isinstance(data, (tuple, list, array.array))
                    and len(data) >= 6):
                # Legacy Point3 values use chunk 0x0103.  ByteArrayChunk
                # historically classifies that id as a short array, so
                # reconstruct its original 12 bytes before reading 3 floats.
                try:
                    raw = struct.pack('<6H', *(
                        int(value) & 0xFFFF for value in data[:6]))
                    return tuple(struct.unpack('<3f', raw))
                except (struct.error, TypeError, ValueError, OverflowError):
                    return default
            if isinstance(data, (tuple, list, array.array)) and len(data) >= 3:
                try:
                    return tuple(float(value) for value in data[:3])
                except (TypeError, ValueError, OverflowError):
                    return default
            if isinstance(data, (bytes, bytearray)) and len(data) >= 12:
                try:
                    return tuple(get_floats(data, len(data) - 12, 3)[0])
                except Exception:
                    return default
    prop = get_property(block, idx)
    data = getattr(prop, 'data', None)
    if isinstance(data, (tuple, list, array.array)) and len(data) >= 3:
        try:
            return tuple(float(value) for value in data[:3])
        except (TypeError, ValueError, OverflowError):
            return default
    payload = _saved_param_payload(data, 12)
    if payload is None:
        return default
    try:
        return tuple(get_floats(payload, 0, 3)[0])
    except Exception:
        return default


def get_param_rgba(block, idx, default=(0.0, 0.0, 0.0, 1.0)):
    """Decode a four-float PB2 colour without dropping its red channel."""

    prop = get_property(block, idx) if block is not None else None
    data = getattr(prop, 'data', None)
    if isinstance(data, (tuple, list, array.array)) and len(data) >= 4:
        try:
            values = tuple(float(value) for value in data[-4:])
            return values if all(math.isfinite(value) for value in values) else default
        except (TypeError, ValueError, OverflowError):
            return default
    payload = _saved_param_payload(data, 16)
    if payload is not None:
        try:
            values = tuple(struct.unpack_from('<4f', payload, 0))
            return values if all(math.isfinite(value) for value in values) else default
        except (struct.error, TypeError, ValueError, OverflowError):
            return default
    return default


def get_legacy_param_value(block, idx, default=0.0):
    """Decode one animated value from a legacy ParamBlock controller.

    Standard Bitmap's StandardUVGen does not use the PB2 property records
    consumed by :func:`get_param_float`.  It stores one child container per
    parameter, with the parameter id in child ``0x3`` and its current value in
    child ``0x100`` (float) or ``0x101`` (integer).
    """

    if block is None:
        return default
    for entry in getattr(block, 'children', ()):
        if entry.types != 0x2:
            continue
        key = entry.get_first(0x3)
        key_data = getattr(key, 'data', None)
        if not isinstance(key_data, (bytes, bytearray)) or len(key_data) < 4:
            continue
        try:
            if i32(key_data, 0) != idx:
                continue
            value = entry.get_first(0x100)
            value_data = getattr(value, 'data', None)
            if isinstance(value_data, (bytes, bytearray)) and len(value_data) >= 4:
                return get_float(value_data, 0)[0]
            value = entry.get_first(0x101)
            value_data = getattr(value, 'data', None)
            if isinstance(value_data, (bytes, bytearray)) and len(value_data) >= 4:
                return i32(value_data, 0)
        except (IndexError, TypeError, ValueError, struct.error):
            return default
    return default


def get_standard_bitmap_mapping(placement):
    """Return StandardUVGen placement values used by a Standard Bitmap."""

    controllers = get_references(placement)
    controller = controllers[0] if controllers else None
    # StdUVGen stores its texture-symmetry flags in chunk 0x9002.  The low
    # bits follow Autodesk's U_WRAP/V_WRAP/U_MIRROR/V_MIRROR constants; the
    # upper bits are unrelated UVGen state.  Tiling is enabled by default in
    # MAX, including when an old file omits this chunk.
    symmetry_flags = _direct_chunk_int(placement, 0x9002, 0x03)

    def finite_value(index, default):
        try:
            value = float(get_legacy_param_value(controller, index, default))
        except (TypeError, ValueError, OverflowError):
            return float(default)
        return value if math.isfinite(value) else float(default)

    return {
        # StandardUVGen legacy parameter order: U/V offset, U/V tiling and
        # angle.  Angle is parameter 6; parameters 4/5 are not UV rotation.
        'uv_offset': (
            finite_value(0, 0.0), finite_value(1, 0.0), 0.0),
        'uv_scale': (
            finite_value(2, 1.0), finite_value(3, 1.0), 1.0),
        'rotation': finite_value(6, 0.0),
        'uv_symmetry_flags': symmetry_flags,
        'tile_u': bool(symmetry_flags & 0x01),
        'tile_v': bool(symmetry_flags & 0x02),
        'mirror_u': bool(symmetry_flags & 0x04),
        'mirror_v': bool(symmetry_flags & 0x08),
        # StandardUVGen rotates and tiles around the centre of UV space and
        # stores offsets with MAX's opposite placement sign.
        'standard_uvgen': True,
        'center_tiling': True,
    }


def get_legacy_param_vector(controller, index, default=(0.0, 0.0, 0.0)):
    """Decode a legacy ParamBlock Point3 value used by StandardXYZGen."""

    fallback = tuple(float(value) for value in default[:3])
    if controller is None:
        return fallback
    for entry in getattr(controller, 'children', ()):
        if entry.types != 0x2:
            continue
        key = entry.get_first(0x3)
        key_data = getattr(key, 'data', None)
        if not isinstance(key_data, (bytes, bytearray)) or len(key_data) < 4:
            continue
        try:
            if i32(key_data, 0) != index:
                continue
            value = entry.get_first(0x103)
            raw = getattr(value, 'data', None)
            if isinstance(raw, (bytes, bytearray)) and len(raw) >= 12:
                result = struct.unpack_from('<3f', raw, 0)
            elif (isinstance(raw, (tuple, list, array.array)) and len(raw) >= 6
                  and all(isinstance(item, int) for item in raw[:6])):
                packed = struct.pack(
                    '<6H', *(int(item) & 0xFFFF for item in raw[:6]))
                result = struct.unpack('<3f', packed)
            elif isinstance(raw, (tuple, list, array.array)) and len(raw) >= 3:
                result = tuple(float(item) for item in raw[:3])
            else:
                return fallback
            if all(math.isfinite(item) for item in result):
                return tuple(float(item) for item in result)
        except (IndexError, TypeError, ValueError, OverflowError, struct.error):
            return fallback
    return fallback


def _direct_chunk_int(owner, chunk_type, default=0):
    chunk = owner.get_first(chunk_type) if owner is not None else None
    data = getattr(chunk, 'data', None)
    try:
        if isinstance(data, int):
            return int(data)
        if isinstance(data, (tuple, list, array.array)) and data:
            return int(data[0])
        if isinstance(data, (bytes, bytearray)) and len(data) >= 4:
            return i32(data, 0)
    except (IndexError, TypeError, ValueError, OverflowError, struct.error):
        pass
    return int(default)


def get_standard_xyz_mapping(placement):
    """Return the StandardXYZGen coordinates used by 3D procedural maps.

    MAX stores the coordinate source as an internal enum in direct chunk 0x2:
    0 Object XYZ, 3 World XYZ, 1 Explicit Map Channel, 2 Vertex Color.
    Offset, tiling and angle are Point3 values in the referenced legacy
    ParamBlock. Angles are already stored in radians in the MAX stream.
    """

    references = get_references(placement)
    controller = references[0] if references else None
    stored_mode = _direct_chunk_int(placement, 0x2, 0)
    coordinate_mode = {
        0: 'OBJECT',
        3: 'WORLD',
        1: 'UV',
        2: 'VERTEX_COLOR',
    }.get(stored_mode, 'OBJECT')
    tiling = get_legacy_param_vector(controller, 1, (1.0, 1.0, 1.0))
    tiling = tuple(
        value if math.isfinite(value) and abs(value) > 1.0e-12 else 1.0
        for value in tiling)
    def finite_scalar(index, default):
        try:
            value = float(get_legacy_param_value(controller, index, default))
        except (TypeError, ValueError, OverflowError):
            return float(default)
        return value if math.isfinite(value) else float(default)

    return {
        'coordinate_mode': coordinate_mode,
        'coordinate_mode_raw': stored_mode,
        'map_channel': max(0, _direct_chunk_int(placement, 0x4, 1)),
        'xyz_offset': get_legacy_param_vector(
            controller, 0, (0.0, 0.0, 0.0)),
        'xyz_tiling': tiling,
        'xyz_rotation': get_legacy_param_vector(
            controller, 2, (0.0, 0.0, 0.0)),
        'xyz_blur': finite_scalar(3, 1.0),
        'xyz_blur_offset': finite_scalar(4, 0.0),
    }


def get_standard_bitmap_info(parameter):
    """Decode native Bitmap crop/placement and input-gamma settings.

    Native Bitmap maps keep the image-load settings in PB2 parameter 0x0D
    (PB_BITMAP).  The visible gamma difference belongs to each Bitmap
    instance, not to the image file or its TextureOutput controller.  Automatic
    or inferred file gamma must remain under Blender colour management; only a
    saved ``BMM_CUSTOM_GAMMA`` flag is an explicit override.

    Bitmap Crop/Place is stored separately in the same ParamBlock2.  Its V
    position is measured down from the image top, whereas Blender image vectors
    use a bottom-left origin; the graph builder performs that coordinate
    conversion after StandardUVGen has been evaluated.
    """

    result = {
        'input_gamma_override': False,
        'bitmap_custom_flags': 0,
        'bitmap_crop_apply': False,
        'bitmap_crop_mode': 0,
        'bitmap_crop_u': 0.0,
        'bitmap_crop_v': 0.0,
        'bitmap_crop_width': 1.0,
        'bitmap_crop_height': 1.0,
        'bitmap_crop_jitter': 1.0,
    }
    if parameter is None:
        return result
    result.update({
        # Native Bitmap ParamBlock2 ids, matching BitmapTexture.clip* and
        # BitmapTexture.cropPlace/apply in MAXScript.
        'bitmap_crop_u': get_param_float(parameter, 0x00, 0.0),
        'bitmap_crop_v': get_param_float(parameter, 0x01, 0.0),
        'bitmap_crop_width': get_param_float(parameter, 0x02, 1.0),
        'bitmap_crop_height': get_param_float(parameter, 0x03, 1.0),
        'bitmap_crop_jitter': get_param_float(parameter, 0x04, 1.0),
        'bitmap_crop_mode': get_param_int(parameter, 0x05, 0),
        'bitmap_crop_apply': get_param_bool(parameter, 0x06, False),
    })
    prop = get_property(parameter, 0x0D)
    prop_data = getattr(prop, 'data', None)
    if not isinstance(prop_data, (bytes, bytearray)) or len(prop_data) < 6:
        return result
    try:
        # ParamBlock2 type 0x10 is PB_BITMAP / BitmapInfo.
        if i32(prop_data, 2) != 0x10:
            return result
    except (IndexError, TypeError, ValueError, struct.error):
        return result

    saved = parameter.get_first(0x3)
    bitmap_info = saved.get_first(0x1201) if saved is not None else None
    raw = getattr(bitmap_info, 'data', None)
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 64:
        return result
    try:
        width, height = struct.unpack_from('<HH', raw, 0)
        aspect, file_gamma = struct.unpack_from('<ff', raw, 4)
        custom_gamma = struct.unpack_from('<f', raw, 56)[0]
        custom_flags = struct.unpack_from('<I', raw, 60)[0]
    except (IndexError, TypeError, ValueError, struct.error):
        return result
    result.update({
        'bitmap_width': int(width),
        'bitmap_height': int(height),
        'bitmap_file_gamma': (
            float(file_gamma) if math.isfinite(file_gamma) else -1.0),
        'bitmap_custom_flags': int(custom_flags),
    })
    if math.isfinite(aspect) and aspect > 0.0:
        result['bitmap_aspect'] = float(aspect)
    # BMM_CUSTOM_GAMMA = 0x1.  Flags such as 0x114 represent automatic or
    # inferred file gamma and must not resurrect the stale customGamma field.
    if (custom_flags & 0x1 and math.isfinite(custom_gamma)
            and 0.01 <= custom_gamma <= 100.0):
        result['input_gamma_override'] = True
        result['gamma'] = float(custom_gamma)
    return result


_CORONA_BITMAP_LINEAR_EXTENSIONS = {
    '.cin', '.dpx', '.exr', '.hdr', '.tx',
}


def corona_bitmap_input_settings(path, gamma):
    """Return Blender colour-role and explicit-gamma flags for CoronaBitmap.

    CoronaBitmap's negative gamma means automatic file gamma; it does not
    mean raw/non-colour data.  MAX therefore decodes ordinary JPG/PNG files
    even when the map is connected to Glossiness, Roughness or a mask.  Using
    the destination socket to force those files to Non-Color makes legacy
    glossy maps much too bright and their converted Blender roughness too low.

    A positive value is an explicit Corona input gamma.  In that case the
    encoded channels must be loaded raw and the saved exponent is applied by
    the graph builder.  Floating-point/HDR formats remain raw when automatic
    gamma is selected.
    """

    try:
        gamma_value = float(gamma)
    except (TypeError, ValueError, OverflowError):
        gamma_value = -1.0
    explicit = math.isfinite(gamma_value) and gamma_value > 0.0
    if explicit:
        return True, True
    extension = os.path.splitext(str(path or ''))[1].casefold()
    return extension in _CORONA_BITMAP_LINEAR_EXTENSIONS, False


def get_curve_control_points(control):
    """Return MAX CurveControl points as plain serialisable tuples.

    CurveControl is shared by StandardTextureOutput and the standard Falloff
    map's Mix Curve.  Each Curve reference owns one or more 0x1030 point
    containers whose 0x1000 payload is ``<6fI>``: position, in tangent, out
    tangent and point flags.
    """

    if control is None:
        return ()
    curves = get_references(control)
    if not curves and any(
            getattr(child, 'types', None) == 0x1030
            for child in getattr(control, 'children', ())):
        curves = [control]
    decoded_curves = []
    for curve in curves:
        if curve is None:
            continue
        points = []
        for point_container in getattr(curve, 'children', ()):
            if getattr(point_container, 'types', None) != 0x1030:
                continue
            candidates = [
                child for child in getattr(point_container, 'children', ())
                if getattr(child, 'types', None) == 0x1000
            ]
            # A few old serializers store the point as a primitive 0x1030
            # chunk rather than wrapping it in 0x1000.
            if not candidates:
                candidates = [point_container]
            for point in candidates:
                raw = getattr(point, 'data', None)
                if not isinstance(raw, (bytes, bytearray)) or len(raw) < 28:
                    continue
                try:
                    values = struct.unpack_from('<6fI', raw, 0)
                except (IndexError, TypeError, ValueError, struct.error):
                    continue
                if not all(math.isfinite(value) for value in values[:6]):
                    continue
                points.append(tuple(float(value) for value in values[:6]) +
                              (int(values[6]),))
        if points:
            # Curve points are expected in X order, but sorting protects
            # against reference-order differences between MAX releases.
            decoded_curves.append(tuple(sorted(points, key=lambda item: item[0])))
    return tuple(decoded_curves)


def get_standard_texture_output(output):
    """Decode the per-map StandardTextureOutput controller.

    A native Bitmap keeps these values in its third ordered reference.  They
    belong to the map instance, so two Bitmap maps may share one image while
    producing different colours (for example RGB Level 1.0 versus 0.7).
    """

    result = {
        'rgb_level': 1.0,
        'rgb_offset': 0.0,
        'output_amount': 1.0,
        'bump_amount': 1.0,
        'output_invert': False,
        'output_clamp': False,
        'alpha_from_rgb': False,
        'enable_color_map': False,
        'use_rgb_color_map': False,
        'output_mono_curve_points': (),
        'output_rgb_curve_points': (),
        'texture_output_flags': 0,
    }
    if output is None:
        return result

    references = get_references(output)
    controller = references[0] if references else None

    def finite_value(index, default):
        try:
            value = float(get_legacy_param_value(
                controller, index, default))
        except (TypeError, ValueError, OverflowError):
            return float(default)
        return value if math.isfinite(value) else float(default)

    result.update({
        'rgb_level': finite_value(0, 1.0),
        'rgb_offset': finite_value(1, 0.0),
        # Legacy StdTexout ParamBlock order is RGB Level, RGB Offset,
        # Output Amount, Bump Amount.  The two amount slots are independent:
        # Output Amount affects colour/map evaluation, while Bump Amount only
        # affects a scalar bump/height use.  This order is verified against
        # live 3ds Max ``StandardTextureOutput`` values (for example the
        # Freeman diffuse maps have Output Amount 1.31 and Bump Amount 1.0).
        'output_amount': finite_value(2, 1.0),
        'bump_amount': finite_value(3, 1.0),
    })

    flags = 0
    flag_chunk = output.get_first(0x2)
    flag_data = getattr(flag_chunk, 'data', None)
    try:
        if isinstance(flag_data, int):
            flags = int(flag_data)
        elif isinstance(flag_data, (tuple, list, array.array)) and flag_data:
            flags = int(flag_data[0])
        elif isinstance(flag_data, (bytes, bytearray)) and len(flag_data) >= 4:
            flags = i32(flag_data, 0)
    except (IndexError, TypeError, ValueError, OverflowError, struct.error):
        flags = 0
    result.update({
        'texture_output_flags': flags,
        # Autodesk stdmat.h: bit 0 is reserved (TEXOUT_XXXXX).
        'output_invert': bool(flags & 0x02),
        'output_clamp': bool(flags & 0x04),
        'alpha_from_rgb': bool(flags & 0x08),
        'enable_color_map': bool(flags & 0x10),
        'use_rgb_color_map': bool(flags & 0x20),
    })

    rgb_curves = get_curve_control_points(
        references[1] if len(references) > 1 else None)
    mono_curves = get_curve_control_points(
        references[2] if len(references) > 2 else None)
    result['output_rgb_curve_points'] = rgb_curves
    result['output_mono_curve_points'] = (
        mono_curves[0] if mono_curves else ())
    return result


def get_mtlbase_texture_output(chunk):
    """Decode legacy plug-in Texmap output flags stored by ``MtlBase``.

    Current CoronaBitmap files keep their StandardTextureOutput as the first
    reference owned by the bitmap ParamBlock2.  Some older plug-in builds omit
    that object and store compatible low-bit toggles in MtlBase chunk
    ``0xFA0/0x4003`` instead, so retain this decoder strictly as a fallback.
    The upper MtlBase bits are unrelated object state.
    """

    result = get_standard_texture_output(None)
    mtlbase = chunk.get_first(0xFA0) if chunk is not None else None
    flag_chunk = mtlbase.get_first(0x4003) if mtlbase is not None else None
    data = getattr(flag_chunk, 'data', None)
    try:
        if isinstance(data, int):
            mtlbase_flags = int(data)
        elif isinstance(data, (tuple, list, array.array)) and data:
            mtlbase_flags = int(data[0])
        elif isinstance(data, (bytes, bytearray)) and len(data) >= 4:
            mtlbase_flags = i32(data, 0)
        else:
            mtlbase_flags = 0
    except (IndexError, TypeError, ValueError, OverflowError, struct.error):
        mtlbase_flags = 0
    flags = mtlbase_flags & 0x3E
    result.update({
        'texture_output_flags': flags,
        'mtlbase_texture_flags': mtlbase_flags,
        'output_invert': bool(flags & 0x02),
        'output_clamp': bool(flags & 0x04),
        'alpha_from_rgb': bool(flags & 0x08),
        'enable_color_map': bool(flags & 0x10),
        'use_rgb_color_map': bool(flags & 0x20),
    })
    return result


def get_corona_bitmap_texture_output(parameter):
    """Return CoronaBitmap's locale-independent Output reference.

    Corona stores this controller as reference zero of the bitmap ParamBlock2.
    Its class display name is localized (for example ``Output`` or ``输出``),
    so selecting it by class-name text loses authored settings on non-English
    MAX files.
    """

    references = get_references(parameter)
    return references[0] if references and references[0] is not None else None


def _renderer_light_param_block(light):
    """Return the renderer light's ParamBlock2 reference."""

    for reference in get_references(light):
        if reference is None:
            continue
        if (get_guid(reference) == 0x82 or
                'paramblock' in get_cls_name(reference).casefold()):
            return reference
    return None


def _normalise_light_color(value, default=(1.0, 1.0, 1.0)):
    try:
        color = [float(value[index]) for index in range(3)]
    except (IndexError, TypeError, ValueError, OverflowError):
        color = list(default)
    if any(not math.isfinite(component) for component in color):
        color = list(default)
    if max(color, default=0.0) > 1.0001:
        color = [component / 255.0 for component in color]
    return tuple(max(0.0, min(1.0, component)) for component in color)


def _kelvin_light_color(temperature):
    """Return an sRGB approximation of a black-body temperature."""

    try:
        kelvin = float(temperature)
    except (TypeError, ValueError, OverflowError):
        kelvin = 6500.0
    if not math.isfinite(kelvin):
        kelvin = 6500.0
    value = max(1000.0, min(40000.0, kelvin)) / 100.0
    if value <= 66.0:
        red = 255.0
        green = 99.4708025861 * math.log(value) - 161.1195681661
        blue = (0.0 if value <= 19.0 else
                138.5177312231 * math.log(value - 10.0) - 305.0447927307)
    else:
        red = 329.698727446 * ((value - 60.0) ** -0.1332047592)
        green = 288.1221695283 * ((value - 60.0) ** -0.0755148492)
        blue = 255.0
    return tuple(max(0.0, min(255.0, component)) / 255.0
                 for component in (red, green, blue))


def _corona_color_value(method, solid_color, hdr_color, temperature,
                        multiplier=1.0, alpha=1.0):
    """Resolve a CoronaColor map without confusing temperature with HDR mode.

    Corona stores all three source controls at once.  ``method`` selects the
    evaluated one: regular colour (0), HDR colour (1), or colour temperature
    (2).  In particular, a temperature-authored map commonly leaves both
    stored colour swatches white; using either swatch would therefore discard
    the intended warm/cool tint.
    """

    try:
        mode = int(method)
    except (TypeError, ValueError, OverflowError):
        mode = 0
    if mode == 2:
        source = _kelvin_light_color(temperature)
    elif mode == 1:
        source = hdr_color
    else:
        source = solid_color
    try:
        color = tuple(float(source[index]) for index in range(3))
    except (IndexError, TypeError, ValueError, OverflowError):
        color = (1.0, 1.0, 1.0)
    if any(not math.isfinite(component) for component in color):
        color = (1.0, 1.0, 1.0)
    try:
        scale = float(multiplier)
    except (TypeError, ValueError, OverflowError):
        scale = 1.0
    if not math.isfinite(scale):
        scale = 1.0
    try:
        opacity = float(alpha)
    except (TypeError, ValueError, OverflowError):
        opacity = 1.0
    if not math.isfinite(opacity):
        opacity = 1.0
    return tuple(component * scale for component in color) + (
        max(0.0, min(1.0, opacity)),)


def _renderer_light_size(value, minimum=0.001):
    try:
        result = abs(float(value)) * CURRENT_TEXTURE_UNIT_TO_BLENDER
    except (TypeError, ValueError, OverflowError):
        result = minimum
    if not math.isfinite(result):
        result = minimum
    return max(minimum, result)


def _mark_baked_data_unit_scale(obj, scale, metadata_key):
    """Keep physical datablock dimensions while removing duplicate Object scale.

    Camera, Empty and Light datablocks already store their display/physical
    dimensions in Blender units.  The common scene matrix still needs to scale
    their translation, but its uniform unit factor must not remain in Object
    scale or the datablock dimensions are scaled a second time.
    """

    try:
        value = abs(float(scale))
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(value) or value <= 0.0:
        return 0.0
    try:
        obj['io_scene_max_local_unit_scale'] = value
        obj[metadata_key] = value
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return 0.0
    return value


def _renderer_light_directionality(value):
    """Return a finite Corona/V-Ray area-light directionality in 0..1."""

    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        result = 0.0
    if not math.isfinite(result):
        result = 0.0
    return max(0.0, min(1.0, result))


def _renderer_area_spread(directionality):
    """Approximate renderer directionality with Blender Area Light spread.

    Corona and V-Ray use 0 for the normal broad emitter and 1 for a focused
    90-degree cone. Blender uses a full spread angle, where 180 degrees is the
    broad emitter. Their lobe functions are not identical, but matching those
    documented endpoints preserves the useful authored range.
    """

    directional = _renderer_light_directionality(directionality)
    return math.radians(180.0 - 90.0 * directional)


def _apply_renderer_area_directionality(data, directionality):
    if getattr(data, 'type', None) != 'AREA':
        return None
    spread = _renderer_area_spread(directionality)
    try:
        data.spread = spread
        return float(data.spread)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return None


PBR_WATTS_TO_LUMENS = 683.0
CORONA_LIGHT_UNIT_KINDS = {
    0: 'radiance',           # W / (sr * m^2), Corona's Default/Image unit
    1: 'luminous_power',     # lm
    2: 'luminous_intensity', # cd
    3: 'illuminance',        # lx (treated as cd at one metre)
}
VRAY_LIGHT_UNIT_KINDS = {
    0: 'radiance',           # Default/Image surface radiance
    1: 'luminous_power',     # lm
    2: 'luminance',          # lm / (m^2 * sr)
    3: 'radiant_power',      # W
    4: 'radiance',           # W / (m^2 * sr)
}


def _renderer_light_hue(color):
    """Normalise a physical light colour without changing its hue."""

    peak = max(color, default=0.0)
    if not math.isfinite(peak) or peak <= 1.0e-12:
        return color
    return tuple(component / peak for component in color)


def _renderer_light_energy(
        value, enabled=True, default=1.0, *, unit_kind='raw',
        emitter_area=0.0, solid_angle=4.0 * math.pi):
    """Convert renderer light units to Blender radiant power in Watts.

    Blender stores Point, Spot and Area light energy as total radiant power.
    MAX renderer lights may instead store lumens, candela, luminance or
    radiance, so copying the numeric value directly can over-light a scene by
    hundreds of times.
    """

    try:
        source = float(value)
    except (TypeError, ValueError, OverflowError):
        source = float(default)
    if not math.isfinite(source):
        source = float(default)
    if not enabled:
        return 0.0

    try:
        area = max(0.0, float(emitter_area))
    except (TypeError, ValueError, OverflowError):
        area = 0.0
    if not math.isfinite(area):
        area = 0.0
    try:
        omega = max(0.0, float(solid_angle))
    except (TypeError, ValueError, OverflowError):
        omega = 4.0 * math.pi
    if not math.isfinite(omega):
        omega = 4.0 * math.pi

    kind = str(unit_kind or 'raw').casefold()
    if kind == 'luminous_power':
        energy = source / PBR_WATTS_TO_LUMENS
    elif kind in {'luminous_intensity', 'illuminance'}:
        energy = source * omega / PBR_WATTS_TO_LUMENS
    elif kind == 'luminance':
        energy = source * math.pi * area / PBR_WATTS_TO_LUMENS
    elif kind == 'radiant_power':
        energy = source
    elif kind == 'radiance':
        energy = source * math.pi * area if area > 0.0 else source
    else:
        energy = source
    return min(max(0.0, energy), 1.0e9) if enabled else 0.0


def _renderer_light_energy_mapping(unit_kind):
    return {
        'luminous_power': 'lumens / 683 -> radiant watts',
        'luminous_intensity': 'candela * solid angle / 683 -> radiant watts',
        'illuminance': 'lux at 1 m * solid angle / 683 -> radiant watts',
        'luminance': 'luminance * pi * emitter area / 683 -> radiant watts',
        'radiant_power': 'radiant watts',
        'radiance': 'radiance * pi * emitter area -> radiant watts',
        'multiplier': 'renderer multiplier approximation',
    }.get(str(unit_kind or '').casefold(), 'source-value approximation')


def _update_renderer_light_energy_for_transform(obj):
    """Preserve surface radiance after the MAX object transform is applied.

    Blender stores an Area light's energy as total radiant power, while
    Corona/V-Ray Default units describe radiance per square metre.  A MAX
    node can carry additional non-uniform scale without changing its Width /
    Height fields.  Account for that evaluated emitter area after the common
    matrix pass; otherwise scaled copies have the wrong brightness.
    """

    if getattr(obj, 'type', None) != 'LIGHT':
        return
    data = getattr(obj, 'data', None)
    if data is None or getattr(data, 'type', None) != 'AREA':
        return
    try:
        unit_kind = str(obj.get('max_light_energy_unit', '')).casefold()
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return
    if unit_kind not in {'radiance', 'luminance'}:
        return
    try:
        base_area = max(0.0, float(obj.get(
            'max_light_emitter_area_m2', 0.0)))
        world_scale = obj.matrix_world.to_scale()
        area_scale = abs(float(world_scale.x) * float(world_scale.y))
        intensity = float(obj.get('max_light_intensity', 0.0))
        enabled = bool(obj.get('max_light_enabled', True))
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, OverflowError):
        return
    if (not math.isfinite(base_area) or not math.isfinite(area_scale) or
            area_scale <= 0.0):
        return
    effective_area = base_area * area_scale
    energy = _renderer_light_energy(
        intensity, enabled, unit_kind=unit_kind,
        emitter_area=effective_area, solid_angle=math.pi)
    data.energy = energy
    obj['max_light_area_scale'] = float(area_scale)
    obj['max_light_emitter_world_area_m2'] = float(effective_area)
    obj['max_light_blender_energy'] = float(energy)


def _new_renderer_light(context, node, light_type):
    name = get_node_name(node)
    data = bpy.data.lights.new(name=name, type=light_type)
    obj = bpy.data.objects.new(name, data)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    return obj, data


def _scene_uses_native_vray(scene):
    """Return whether renderer data should remain native V-Ray objects."""

    try:
        engine = str(scene.render.engine or '').upper()
    except (AttributeError, ReferenceError, TypeError):
        return False
    return engine.startswith('VRAY')


def _new_vray_dome_world_helper(context, node, source, *, intensity,
                                enabled, color, color_mode, temperature,
                                intensity_units, invisible):
    """Preserve a MAX Dome transform without creating a fake local light."""

    name = get_node_name(node)
    obj = bpy.data.objects.new(name, None)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    obj.empty_display_type = 'SPHERE'
    obj.empty_display_size = 1.0
    obj.hide_render = True
    obj['max_conversion_backend'] = 'cycles-world-environment'
    obj['max_light_renderer'] = 'V-Ray'
    obj['max_source_class'] = get_cls_name(source).strip("'")
    obj['max_source_guid'] = '0x%016X' % get_guid(source)
    obj['max_light_shape'] = 'Dome'
    obj['max_light_intensity'] = float(intensity)
    obj['max_light_enabled'] = bool(enabled)
    obj['max_light_color'] = tuple(float(value) for value in color[:3])
    obj['max_light_color_mode'] = int(color_mode)
    obj['max_light_temperature'] = float(temperature)
    obj['max_light_intensity_units'] = int(intensity_units)
    obj['max_light_invisible'] = bool(invisible)
    obj['max_light_world_environment'] = True
    obj['max_light_energy_mapping'] = (
        'V-Ray Dome multiplier -> Blender World Background Strength')
    _mark_baked_data_unit_scale(
        obj, CURRENT_TEXTURE_UNIT_TO_BLENDER, 'max_light_size_unit_scale')
    return obj


def _set_renderer_light_metadata(obj, source, renderer, source_shape,
                                 intensity, enabled, color_mode,
                                 temperature, warnings=(), **values):
    obj['max_conversion_backend'] = 'native-blender-light'
    obj['max_light_renderer'] = renderer
    obj['max_source_class'] = get_cls_name(source).strip("'")
    obj['max_source_guid'] = '0x%016X' % get_guid(source)
    obj['max_light_shape'] = str(source_shape)
    obj['max_light_intensity'] = float(intensity)
    obj['max_light_enabled'] = bool(enabled)
    obj['max_light_color_mode'] = int(color_mode)
    obj['max_light_temperature'] = float(temperature)
    obj['max_light_blender_energy'] = float(obj.data.energy)
    obj['max_light_energy_mapping'] = str(values.pop(
        'energy_mapping', 'source-value approximation'))
    # Renderer-light Width/Height/Radius fields are already converted from
    # MAX scene units into Blender metres before they are stored in Light
    # Data.  The common scene pass also carries that unit conversion in the
    # object matrix for geometry and positions. Mark the baked physical scale
    # so the matrix pass removes only its duplicate scale component while
    # retaining the converted world-space translation and source node scale.
    _mark_baked_data_unit_scale(
        obj, CURRENT_TEXTURE_UNIT_TO_BLENDER, 'max_light_size_unit_scale')
    for key, value in values.items():
        if value is not None:
            obj['max_light_' + key] = value
    warning_text = ' | '.join(dict.fromkeys(filter(None, warnings)))
    if warning_text:
        obj['max_conversion_warnings'] = warning_text


def _resolve_renderer_light_asset(settings, requested):
    if not requested:
        return ''
    from .material_graph import find_image_path

    dirname = os.path.dirname(os.fspath(settings[0]))
    return find_image_path(
        requested,
        roots=get_image_search_roots(dirname),
        recursive=bool(settings[2]),
    ) or ''


def _attach_ies_profile(data, resolved_path, color):
    """Attach an external IES distribution to a Blender light node tree."""

    if not resolved_path:
        return False
    try:
        data.use_nodes = True
        tree = data.node_tree
        emission = next(
            (node for node in tree.nodes
             if node.bl_idname == 'ShaderNodeEmission'), None)
        if emission is None:
            return False
        emission.inputs['Color'].default_value = (*color, 1.0)
        ies = tree.nodes.new('ShaderNodeTexIES')
        ies.name = 'MAX IES Profile'
        ies.label = Path(resolved_path).name
        ies.mode = 'EXTERNAL'
        ies.filepath = resolved_path
        ies.location = (emission.location.x - 240.0, emission.location.y)
        tree.links.new(ies.outputs['Factor'], emission.inputs['Strength'])
        return True
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return False


def _standard_light_param_block(light):
    """Return the legacy ParamBlock used by MAX Standard lights."""

    for reference in get_references(light):
        if reference is not None and get_guid(reference) in {0x8, 0x82}:
            return reference
    return None


def create_standard_light(context, node, light):
    """Convert MAX Omni, Spot and Direct lights to Blender lights."""

    uid = get_guid(light)
    params = _standard_light_param_block(light)
    if uid == OMNI_LIGHT:
        blender_type = 'POINT'
        source_type = 'Omni'
    elif uid in {TARGET_SPOT_LIGHT, FREE_SPOT_LIGHT}:
        blender_type = 'SPOT'
        source_type = (
            'Target Spot' if uid == TARGET_SPOT_LIGHT else 'Free Spot')
    elif uid in {TARGET_DIRECT_LIGHT, FREE_DIRECT_LIGHT}:
        blender_type = 'SUN'
        source_type = (
            'Target Direct' if uid == TARGET_DIRECT_LIGHT else 'Free Direct')
    else:
        return None

    obj, data = _new_renderer_light(context, node, blender_type)
    multiplier = max(0.0, get_param_float(params, 1, 1.0))
    color = _normalise_light_color(
        get_param_vector(params, 0, (1.0, 1.0, 1.0)))
    data.color = color
    # MAX Standard lights use an artistic multiplier rather than a physical
    # power unit.  Blender's defaults are 1000 W for local lights and 1 for a
    # Sun; retaining those baselines preserves the source multiplier without
    # producing the extreme values used by renderer-specific emitters.
    data.energy = multiplier if blender_type == 'SUN' else multiplier * 1000.0
    try:
        data.use_shadow = True
    except (AttributeError, TypeError, ValueError):
        pass

    scale = _effective_scene_scale(context)
    if blender_type == 'POINT':
        data.shadow_soft_size = max(
            0.0, abs(get_param_float(params, 8, 0.0)) * scale)
        far_end = abs(get_param_float(params, 7, 0.0)) * scale
        use_far = get_param_bool(params, 10, False)
    elif blender_type == 'SPOT':
        hotspot = max(0.0, get_param_float(params, 4, 43.0))
        falloff = max(hotspot, get_param_float(params, 5, 45.0))
        data.spot_size = math.radians(max(0.1, min(179.0, falloff)))
        data.spot_blend = max(
            0.0, min(1.0, 1.0 - hotspot / max(falloff, 1.0e-6)))
        data.show_cone = True
        data.shadow_soft_size = max(
            0.0, abs(get_param_float(params, 11, 0.0)) * scale)
        far_end = abs(get_param_float(params, 10, 0.0)) * scale
        use_far = get_param_bool(params, 13, False)
    else:
        data.angle = 0.0
        far_end = 0.0
        use_far = False
    if far_end > 0.0 and use_far and blender_type != 'SUN':
        try:
            data.use_custom_distance = True
            data.cutoff_distance = far_end
        except (AttributeError, TypeError, ValueError):
            pass

    obj['max_conversion_backend'] = 'native-blender-light'
    obj['max_light_renderer'] = '3ds Max Standard'
    obj['max_source_class'] = get_cls_name(light).strip("'")
    obj['max_source_guid'] = '0x%016X' % uid
    obj['max_light_shape'] = source_type
    obj['max_light_intensity'] = float(multiplier)
    obj['max_light_blender_energy'] = float(data.energy)
    obj['max_light_energy_mapping'] = (
        'MAX multiplier x Blender default local-light power'
        if blender_type != 'SUN' else 'MAX multiplier')
    _mark_baked_data_unit_scale(
        obj, CURRENT_TEXTURE_UNIT_TO_BLENDER, 'max_light_size_unit_scale')
    return obj


def create_renderer_light(context, settings, node, light):
    """Convert supported Corona and V-Ray lights to Blender light objects."""

    uid = get_guid(light)
    parameter = _renderer_light_param_block(light)
    warnings = []

    if uid == CORONA_LIGHT:
        renderer = 'Corona'
        enabled = get_param_bool(parameter, 0x78, True)
        source_shape = get_param_int(parameter, 0x79, 0)
        intensity = max(0.0, get_param_float(parameter, 0x83, 50.0))
        intensity_units = get_param_int(parameter, 0x88, 0)
        unit_kind = CORONA_LIGHT_UNIT_KINDS.get(intensity_units, 'raw')
        color_mode = get_param_int(parameter, 0x84, 0)
        temperature = get_param_float(parameter, 0x85, 6500.0)
        color = _normalise_light_color(
            get_param_vector(parameter, 0x82, (1.0, 1.0, 1.0)))
        if color_mode == 1:
            color = _kelvin_light_color(temperature)
        if intensity_units != 0:
            color = _renderer_light_hue(color)
        width = get_param_float(parameter, 0xA0, 10.0)
        height = get_param_float(parameter, 0xA1, width)
        width_m = _renderer_light_size(width)
        height_m = _renderer_light_size(height)
        directionality = _renderer_light_directionality(
            get_param_float(parameter, 0xA2, 0.0))
        emitter_area = 0.0
        solid_angle = 4.0 * math.pi

        # Corona's native shape enum is 0=Sphere, 1=Rectangle, 2=Disk,
        # 3=Cylinder.  Keep this mapping separate from V-Ray's enum: using
        # the V-Ray-style order here turns rectangular strip lights into
        # enormous disks and also inflates radiance-based energy by the
        # incorrectly calculated emitter area.
        if source_shape == 1:
            obj, data = _new_renderer_light(context, node, 'AREA')
            data.shape = 'RECTANGLE'
            data.size = width_m
            data.size_y = height_m
            emitter_area = width_m * height_m
            solid_angle = math.pi
            shape_name = 'Rectangle'
        elif source_shape == 2:
            obj, data = _new_renderer_light(context, node, 'AREA')
            data.shape = 'DISK'
            # Corona stores Disk Width as its radius.  Height is a Rectangle /
            # Cylinder-only field and may retain an unrelated stale value.
            radius_m = width_m
            data.size = 2.0 * radius_m
            emitter_area = math.pi * radius_m * radius_m
            solid_angle = math.pi
            shape_name = 'Disk'
        elif source_shape == 0:
            obj, data = _new_renderer_light(context, node, 'POINT')
            radius_m = width_m
            data.shadow_soft_size = radius_m
            emitter_area = 4.0 * math.pi * radius_m * radius_m
            shape_name = 'Sphere'
        elif source_shape == 3:
            obj, data = _new_renderer_light(context, node, 'POINT')
            radius_m = width_m
            cylinder_height_m = height_m
            data.shadow_soft_size = max(radius_m, cylinder_height_m * 0.5)
            emitter_area = (
                2.0 * math.pi * radius_m *
                (cylinder_height_m + radius_m))
            shape_name = 'Cylinder'
            warnings.append(
                'Corona Cylinder light approximated as a Blender Point light')
        else:
            obj, data = _new_renderer_light(context, node, 'POINT')
            radius_m = max(width_m, height_m) * 0.5
            data.shadow_soft_size = radius_m
            emitter_area = 4.0 * math.pi * radius_m * radius_m
            shape_name = 'Shape %d' % source_shape
            warnings.append(
                'Corona %s light approximated as a Blender Point light' %
                shape_name)

        blender_spread = _apply_renderer_area_directionality(
            data, directionality)
        data.color = color
        data.energy = _renderer_light_energy(
            intensity, enabled, unit_kind=unit_kind,
            emitter_area=emitter_area, solid_angle=solid_angle)
        obj.hide_render = not enabled
        ies_requested = get_asset_metadata_path(light) or ''
        ies_resolved = _resolve_renderer_light_asset(settings, ies_requested)
        ies_enabled = get_param_bool(parameter, 0x7C, False)
        if ies_enabled and ies_requested:
            if not _attach_ies_profile(data, ies_resolved, color):
                warnings.append('Corona IES profile is missing or unreadable')
        _set_renderer_light_metadata(
            obj, light, renderer, shape_name, intensity, enabled,
            color_mode, temperature, warnings,
            intensity_units=intensity_units, energy_unit=unit_kind,
            energy_mapping=_renderer_light_energy_mapping(unit_kind),
            emitter_area_m2=float(emitter_area),
            width=float(width), height=float(height),
            directionality=float(directionality),
            blender_spread_radians=blender_spread,
            directionality_mapping=(
                'Corona Directionality 0..1 -> Blender Area spread 180..90 deg'
                if blender_spread is not None else 'not applicable'),
            two_sided=get_param_bool(parameter, 0x8D, False),
            visible_directly=get_param_bool(parameter, 0x7A, True),
            ies_path=ies_requested, ies_resolved=ies_resolved,
        )
        return obj

    if uid == CORONA_SUN:
        renderer = 'Corona'
        enabled = get_param_bool(parameter, 0x64, True)
        intensity = max(0.0, get_param_float(parameter, 0x65, 1.0))
        color_mode = get_param_int(parameter, 0x6B, 2)
        temperature = get_param_float(parameter, 0x6D, 6500.0)
        color = _normalise_light_color(
            get_param_vector(parameter, 0x6C, (1.0, 0.95, 0.9)))
        if color_mode == 1:
            color = _kelvin_light_color(temperature)
        size_multiplier = max(0.001, get_param_float(parameter, 0x68, 1.0))
        obj, data = _new_renderer_light(context, node, 'SUN')
        data.color = color
        data.energy = _renderer_light_energy(intensity, enabled)
        data.angle = math.radians(min(180.0, 0.53 * size_multiplier))
        obj.hide_render = not enabled
        _set_renderer_light_metadata(
            obj, light, renderer, 'Sun', intensity, enabled,
            color_mode, temperature, warnings,
            energy_unit='multiplier',
            energy_mapping=_renderer_light_energy_mapping('multiplier'),
            size_multiplier=float(size_multiplier),
        )
        return obj

    if uid == VRAY_LIGHT:
        renderer = 'V-Ray'
        enabled = get_param_bool(parameter, 0x00, True)
        source_shape = get_param_int(parameter, 0x01, 0)
        intensity_units = get_param_int(parameter, 0x0C, 0)
        unit_kind = VRAY_LIGHT_UNIT_KINDS.get(intensity_units, 'raw')
        color_mode = get_param_int(parameter, 0x27, 0)
        temperature = get_param_float(parameter, 0x26, 6500.0)
        color = _normalise_light_color(
            get_param_vector(parameter, 0x07, (1.0, 1.0, 1.0)))
        if color_mode == 1 and color == (1.0, 1.0, 1.0):
            color = _kelvin_light_color(temperature)
        if intensity_units != 0:
            color = _renderer_light_hue(color)
        intensity = max(0.0, get_param_float(parameter, 0x08, 30.0))
        size0 = get_param_float(parameter, 0x02, 10.0)
        size1 = get_param_float(parameter, 0x03, size0)
        size0_m = _renderer_light_size(size0)
        size1_m = _renderer_light_size(size1)
        directionality = _renderer_light_directionality(
            get_param_float(parameter, 0x24, 0.0))
        directionality_strength = max(
            0.0, get_param_float(parameter, 0x49, 1.0))
        emitter_area = 0.0
        solid_angle = 4.0 * math.pi
        effective_unit_kind = unit_kind

        # A Dome is an infinitely distant environment emitter, not a local
        # Point light.  Always retain only its transform/parameters as a helper
        # Empty during import—even under Blender V-Ray.  Creating an active
        # native DOME light here changes the rendered environment before the
        # user confirms Restore World Environment, despite scene.world itself
        # remaining unchanged.
        if source_shape == 1:
            return _new_vray_dome_world_helper(
                context, node, light,
                intensity=intensity,
                enabled=enabled,
                color=color,
                color_mode=color_mode,
                temperature=temperature,
                intensity_units=intensity_units,
                invisible=get_param_bool(parameter, 0x0A, False),
            )

        if source_shape == 0:
            obj, data = _new_renderer_light(context, node, 'AREA')
            data.shape = 'RECTANGLE'
            data.size = 2.0 * size0_m
            data.size_y = 2.0 * size1_m
            emitter_area = data.size * data.size_y
            solid_angle = math.pi
            shape_name = 'Plane'
        elif source_shape == 4:
            obj, data = _new_renderer_light(context, node, 'AREA')
            data.shape = 'DISK'
            data.size = 2.0 * size0_m
            emitter_area = math.pi * size0_m * size0_m
            solid_angle = math.pi
            shape_name = 'Disc'
        elif source_shape == 2:
            obj, data = _new_renderer_light(context, node, 'POINT')
            data.shadow_soft_size = size0_m
            emitter_area = 4.0 * math.pi * size0_m * size0_m
            shape_name = 'Sphere'
        elif source_shape == 1:
            obj, data = _new_renderer_light(context, node, 'POINT')
            data.shadow_soft_size = size0_m
            shape_name = 'Dome'
            warnings.append(
                'V-Ray Dome light approximated as a Blender Point light')
            if unit_kind in {'luminance', 'radiance'}:
                effective_unit_kind = 'raw'
                warnings.append(
                    'V-Ray Dome surface units kept as a scalar because a '
                    'Point light has no environment-emitter area')
        else:
            obj, data = _new_renderer_light(context, node, 'POINT')
            data.shadow_soft_size = size0_m
            emitter_area = 4.0 * math.pi * size0_m * size0_m
            shape_name = 'Shape %d' % source_shape
            warnings.append(
                'V-Ray %s light approximated as a Blender Point light' %
                shape_name)

        blender_spread = _apply_renderer_area_directionality(
            data, directionality)
        data.color = color
        data.energy = _renderer_light_energy(
            intensity, enabled, unit_kind=effective_unit_kind,
            emitter_area=emitter_area, solid_angle=solid_angle)
        try:
            data.use_shadow = get_param_bool(parameter, 0x20, True)
        except AttributeError:
            pass
        obj.hide_render = not enabled
        _set_renderer_light_metadata(
            obj, light, renderer, shape_name, intensity, enabled,
            color_mode, temperature, warnings,
            size_0=float(size0), size_1=float(size1),
            intensity_units=intensity_units, energy_unit=effective_unit_kind,
            energy_mapping=_renderer_light_energy_mapping(
                effective_unit_kind),
            emitter_area_m2=float(emitter_area),
            directionality=float(directionality),
            directionality_strength=float(directionality_strength),
            blender_spread_radians=blender_spread,
            directionality_mapping=(
                'V-Ray Directional 0..1 -> Blender Area spread 180..90 deg'
                if blender_spread is not None else 'not applicable'),
            two_sided=get_param_bool(parameter, 0x09, False),
            invisible=get_param_bool(parameter, 0x0A, False),
        )
        return obj

    if uid == VRAY_SUN:
        renderer = 'V-Ray'
        enabled = get_param_bool(parameter, 0x00, True)
        intensity = max(0.0, get_param_float(parameter, 0x02, 1.0))
        size_multiplier = max(0.001, get_param_float(parameter, 0x03, 1.0))
        color_mode = get_param_int(parameter, 0x12, 0)
        temperature = 6500.0
        color = _normalise_light_color(
            get_param_vector(parameter, 0x11, (1.0, 1.0, 1.0)))
        obj, data = _new_renderer_light(context, node, 'SUN')
        data.color = color
        data.energy = _renderer_light_energy(intensity, enabled)
        data.angle = math.radians(min(180.0, 0.53 * size_multiplier))
        obj.hide_render = not enabled
        _set_renderer_light_metadata(
            obj, light, renderer, 'Sun', intensity, enabled,
            color_mode, temperature, warnings,
            energy_unit='multiplier',
            energy_mapping=_renderer_light_energy_mapping('multiplier'),
            size_multiplier=float(size_multiplier),
            sky_model=get_param_int(parameter, 0x0C, 0),
            turbidity=get_param_float(parameter, 0x01, 3.0),
            ozone=get_param_float(parameter, 0x05, 0.35),
            water_vapour=get_param_float(parameter, 0x08, 2.0),
            indirect_horizontal_illuminance=get_param_float(
                parameter, 0x0D, 25000.0),
            blend_angle=get_param_float(parameter, 0x16, 0.5),
            horizon_offset=get_param_float(parameter, 0x17, 0.0),
            invisible=get_param_bool(parameter, 0x09, False),
        )
        return obj

    if uid == VRAY_IES:
        renderer = 'V-Ray'
        enabled = get_param_bool(parameter, 0x00, True)
        intensity = max(0.0, get_param_float(parameter, 0x0A, 1700.0))
        intensity_type = get_param_int(parameter, 0x20, 0)
        unit_kind = (
            'luminous_intensity' if intensity_type in {1, 2}
            else 'luminous_power')
        color_mode = get_param_int(parameter, 0x09, 0)
        temperature = get_param_float(parameter, 0x07, 6500.0)
        color = _normalise_light_color(
            get_param_vector(parameter, 0x08, (1.0, 1.0, 1.0)))
        if color_mode == 1 and color == (1.0, 1.0, 1.0):
            color = _kelvin_light_color(temperature)
        color = _renderer_light_hue(color)
        requested = get_asset_metadata_path(light) or ''
        resolved = _resolve_renderer_light_asset(settings, requested)

        obj, data = _new_renderer_light(context, node, 'SPOT')
        data.color = color
        data.energy = _renderer_light_energy(
            intensity, enabled, unit_kind=unit_kind,
            solid_angle=4.0 * math.pi)
        data.spot_size = math.radians(90.0)
        diameter = get_param_float(parameter, 0x1A, 0.0)
        if diameter > 0.0:
            data.shadow_soft_size = _renderer_light_size(diameter) * 0.5
        if requested and not _attach_ies_profile(data, resolved, color):
            warnings.append('V-Ray IES profile is missing or unreadable')
        elif not requested:
            warnings.append('V-Ray IES light has no profile path')
        obj.hide_render = not enabled
        _set_renderer_light_metadata(
            obj, light, renderer, 'IES', intensity, enabled,
            color_mode, temperature, warnings,
            intensity_units=intensity_type, energy_unit=unit_kind,
            energy_mapping=_renderer_light_energy_mapping(unit_kind),
            ies_path=requested, ies_resolved=resolved,
            targeted=get_param_bool(parameter, 0x0B, True),
            override_shape=get_param_bool(parameter, 0x15, False),
            shape_id=get_param_int(parameter, 0x16, 0),
            height=get_param_float(parameter, 0x17, 0.0),
            width=get_param_float(parameter, 0x18, 0.0),
            length=get_param_float(parameter, 0x19, 0.0),
            diameter=float(diameter),
        )
        return obj

    return None


def corona_brightness_contrast_values(brightness, contrast):
    """Convert Corona's decimal controls to Blender's zero-neutral values."""

    try:
        brightness_value = float(brightness)
    except (TypeError, ValueError, OverflowError):
        brightness_value = 0.0
    try:
        contrast_value = float(contrast) - 1.0
    except (TypeError, ValueError, OverflowError):
        contrast_value = 0.0
    if not math.isfinite(brightness_value):
        brightness_value = 0.0
    if not math.isfinite(contrast_value):
        contrast_value = 0.0
    return brightness_value, contrast_value


def standard_brightness_contrast_values(brightness, contrast):
    """Convert MAX Color Correction percentages to Blender decimal values."""

    converted = []
    for value in (brightness, contrast):
        try:
            number = float(value) / 100.0
        except (TypeError, ValueError, OverflowError):
            number = 0.0
        converted.append(number if math.isfinite(number) else 0.0)
    return tuple(converted)


def standard_color_correction_lightness_values(
        lightness_mode, brightness, contrast, gain, gamma):
    """Select the active 3ds Max Color Correction lightness controls.

    Mode 0 uses Brightness/Contrast.  Other modes use Gain/Gamma; MAX keeps
    stale values for the inactive pair, so applying both pairs changes the
    material even though the disabled controls are hidden in its editor.
    """

    brightness_value, contrast_value = (
        standard_brightness_contrast_values(brightness, contrast))
    try:
        mode = int(lightness_mode)
    except (TypeError, ValueError, OverflowError):
        mode = 0
    try:
        gain_value = float(gain) / 100.0
    except (TypeError, ValueError, OverflowError):
        gain_value = 1.0
    try:
        gamma_value = float(gamma)
    except (TypeError, ValueError, OverflowError):
        gamma_value = 1.0
    if not math.isfinite(gain_value):
        gain_value = 1.0
    if not math.isfinite(gamma_value) or gamma_value <= 0.0:
        gamma_value = 1.0
    if mode == 0:
        return brightness_value, contrast_value, 1.0, 1.0
    return 0.0, 0.0, gain_value, gamma_value


def standard_color_correction_source_graph(parameter, source_graph):
    """Return MAX Color Correction's map or its authored fallback colour.

    The standard Color Correction map owns a colour swatch in PB2 slot 0.
    MAX evaluates that swatch whenever its Map reference is empty.  Passing a
    null input to the graph builders instead made Cycles use 0.8 grey and the
    native V-Ray backend use 0.5 grey, washing out dark materials even though
    the saved source swatch was nearly black.
    """

    if source_graph is not None:
        return source_graph
    color = get_param_rgba(
        parameter, 0x00, (0.8, 0.8, 0.8, 1.0))
    return {
        'type': 'color',
        'value': tuple(color[:3]) + (
            float(color[3]) if len(color) > 3 else 1.0,),
    }


def get_param_array(block, idx, value_type='float', default=0, length=0):
    """Decode the compact PB2 array payload used by MAX material plug-ins."""
    prop = get_property(block, idx) if block is not None else None
    values = []
    data = getattr(prop, 'data', None)
    if isinstance(data, (bytes, bytearray)) and len(data) >= 19:
        try:
            count = i32(data, 15)
            offset = 19
            if count <= (len(data) - offset) // 5:
                fmt = '<f' if value_type == 'float' else '<I'
                for _index in range(count):
                    offset += 1  # per-value PB2 marker
                    values.append(struct.unpack_from(fmt, data, offset)[0])
                    offset += 4
        except (IndexError, struct.error, ValueError):
            values = []
    if length:
        values = values[:length]
        values.extend([default] * (length - len(values)))
    return values


def get_corona_select_material_child(material):
    """Return CoronaSelectMtl's authored active child and selection metadata.

    Corona stores its material references as a keyed PB2 tab. Parameter
    ``0x137`` is the authored material count and ``0x139`` is the zero-based
    active index.  Keep a deterministic first-valid fallback for old or
    damaged files whose saved index no longer addresses a populated slot.
    """

    references = get_references(material) if material is not None else []
    parameter = references[0] if references else None
    keyed = get_reference(parameter) if parameter is not None else {}
    declared_count = max(0, get_param_int(parameter, 0x137, len(keyed)))
    selected_index = max(0, get_param_int(parameter, 0x139, 0))
    selected = keyed.get(selected_index)
    if selected is None:
        valid = []
        for key, child in keyed.items():
            try:
                index = int(key)
            except (TypeError, ValueError, OverflowError):
                continue
            if child is not None and (declared_count <= 0 or index < declared_count):
                valid.append((index, child))
        if valid:
            selected_index, selected = min(valid, key=lambda item: item[0])
    return selected, selected_index, declared_count


def get_param_vector_array(block, idx, default=(0.0, 0.0, 0.0), length=0):
    """Decode a PB2 Point3/Color array used by renderer multi maps."""

    prop = get_property(block, idx) if block is not None else None
    values = []
    data = getattr(prop, 'data', None)
    if isinstance(data, (bytes, bytearray)) and len(data) >= 19:
        try:
            count = i32(data, 15)
            offset = 19
            for _index in range(max(0, count)):
                offset += 1
                if offset + 12 > len(data):
                    values = []
                    break
                values.append(struct.unpack_from('<3f', data, offset))
                offset += 12
        except (IndexError, struct.error, ValueError):
            values = []
    if length:
        values = values[:length]
        values.extend([tuple(default)] * (length - len(values)))
    return values


def get_safe_child_parameter(children, idx, fmt, default):
    try:
        return get_parameter(children[idx], fmt)
    except Exception:
        return default


def _texture_role(role):
    return 'color' if role in {'color', 'base_color', 'emission', 'specular_color'} else 'data'


def _texture_cache_role(role):
    """Return the exact output semantic used by the texture graph cache.

    Color roles are interchangeable because they all consume the RGB output.
    Scalar roles are deliberately kept distinct: one MAX texmap may feed both
    RGB intensity (roughness, bump, etc.) and alpha-sensitive inputs (alpha,
    opacity, masks).  Collapsing every scalar role to ``data`` makes the first
    parsed use decide the output socket for all subsequent uses.
    """

    token = re.sub(r'[^a-z0-9]+', '', str(role or 'color').casefold())
    if token in {'color', 'basecolor', 'emission', 'specularcolor'}:
        return 'color'
    return token or 'color'


def _texture_class_token(value):
    name = str(value or '').strip().casefold()
    # Native/renderer class display names are localized in Chinese MAX saves.
    # These are class labels, not user-assigned map names.
    localized = {
        '棋盘格': 'checker', '棋盤格': 'checker',
        '烟雾': 'smoke', '煙霧': 'smoke',
        'vray uvw 随机': 'vrayuvwrandomizeruvgen',
        'vray uvw 隨機': 'vrayuvwrandomizeruvgen',
        'vray 三平面纹理': 'vraytriplanartex',
        'vray 三平面紋理': 'vraytriplanartex',
    }
    return localized.get(name, re.sub(r'[^a-z0-9]+', '', name))


def get_unsupported_texture_requests(scene_root):
    """Return scene texmaps which need the optional 3ds Max bake backend."""

    requests = []
    seen = set()
    for chunk in getattr(scene_root, 'children', ()):
        if get_super_id(chunk) != 0xC10:
            continue
        uid = get_guid(chunk)
        cls_name = get_cls_name(chunk).strip("'").lstrip('\r').strip()
        cls_token = _texture_class_token(cls_name)
        if (
                uid in SUPPORTED_NATIVE_TEXTURE_IDS
                or cls_token in SUPPORTED_NATIVE_TEXTURE_NAMES
                or cls_token in NON_MATERIAL_TEXTURE_NAMES):
            continue
        name = get_chunk_display_name(chunk).strip()
        key = (
            cls_name.casefold(),
            name.casefold(),
        )
        if not all(key) or key in seen:
            continue
        seen.add(key)
        requests.append({
            'class': cls_name,
            'name': name,
        })
    requests.sort(key=lambda item: (
        item['class'].casefold(),
        item['name'].casefold(),
    ))
    return requests


def prepare_generated_procedural_textures(context, scene_root):
    """Generate deterministic fallback images for unsupported MAX maps."""

    global CURRENT_GENERATED_PROCEDURAL_MAPS, CURRENT_PROCEDURAL_RESOLUTION
    CURRENT_GENERATED_PROCEDURAL_MAPS = {}
    CURRENT_PROCEDURAL_RESOLUTION = 2048
    requests = get_unsupported_texture_requests(scene_root)
    scene = context.scene
    scene['io_scene_max_unsupported_procedural_count'] = len(requests)
    scene['io_scene_max_generated_procedural_count'] = 0
    for key in (
            'io_scene_max_procedural_library_warnings',
            'io_scene_max_procedural_library_directory',
            'io_scene_max_bundled_procedural_count'):
        if key in scene:
            del scene[key]
    if not requests:
        scene['io_scene_max_procedural_library_status'] = 'unused'
        return

    from . import procedural_library

    from . import temp_storage
    CURRENT_PROCEDURAL_RESOLUTION = procedural_library.PROGRAMMATIC_RESOLUTION[0]
    cache_directory = temp_storage.storage_root(
        'procedural_bakes', context=context, bpy_module=bpy)
    result = procedural_library.resolve_programmatic_textures(
        requests, cache_directory, resolution=CURRENT_PROCEDURAL_RESOLUTION)
    CURRENT_GENERATED_PROCEDURAL_MAPS = dict(result.images)
    scene['io_scene_max_generated_procedural_count'] = len(result.images)
    label = 'Program-generated Procedural Bake'
    scene['io_scene_max_procedural_method'] = 'PROGRAMMATIC'
    scene['io_scene_max_procedural_resolution'] = CURRENT_PROCEDURAL_RESOLUTION
    scene['io_scene_max_procedural_library_directory'] = str(
        result.directory)
    scene['io_scene_max_procedural_library_status'] = (
        'resolved' if len(result.images) == len(requests)
        else ('partial' if result.images else 'missing')
    )
    if result.warnings:
        scene['io_scene_max_procedural_library_warnings'] = '\n'.join(
            result.warnings[:32])
        for warning in result.warnings:
            print('\t%s: %s' % (label, warning))
    print(
        '\t%s: %d/%d unsupported map(s), %s' % (
            label,
            len(result.images),
            len(requests),
            scene['io_scene_max_procedural_library_status'],
        ))


def _texture_reference_candidates(chunk):
    """Return referenced texmaps while skipping ParamBlocks and placement data."""
    result = []
    seen = set()

    def append(candidate):
        if candidate is None or id(candidate) in seen:
            return
        seen.add(id(candidate))
        uid = get_guid(candidate)
        cls = get_cls_name(candidate).strip("'").casefold()
        if (get_super_id(candidate) == 0xC10 or uid in {
                BITMAP_TEX, CORO_BITMAP, CORO_NORMAL, CORO_COLOR_CORRECT, CORO_COLOR,
                CORO_WIRE, CORO_AO, VRAY_DIRT, VRAY_COLOR, VRAY_COMP_TEX,
                COLOR_MAP,
                VRAY_NORMAL_MAP, VRAY_HDRI,
                CORO_TRIPLANAR, CORO_MIX,
                COLOR_CORRECTION, MIX_TEX, VERTEX_COLOR, FALLOFF_TEX,
                COMPOSITE_TEX, RGB_MULTIPLY_TEX, OUTPUT_TEX,
                GRADIENT_TEX, GRADIENT_RAMP_TEX, CELLULAR_TEX,
                NOISE_TEX, TILES_TEX}):
            result.append(candidate)
        elif uid in {0x8, 0x82, 0x100} or cls in {'paramblock', 'paramblock2', 'placement'}:
            for nested in get_references(candidate):
                append(nested)
            for nested in get_reference(candidate).values():
                append(nested)

    for reference in get_references(chunk):
        append(reference)
    for reference in get_reference(chunk).values():
        append(reference)
    return result


def _texture_reference_slots(chunk):
    """Return serialized texmap slots without collapsing duplicate maps.

    Renderer maps commonly keep repeated texmaps in PB2 keyed references.  A
    normal candidate scan deliberately de-duplicates these objects, which is
    useful for discovery but wrong for axis/variant slots (for example a
    Triplanar map using the same Bitmap on X and Z).  Traverse only reference
    containers while retaining every texmap occurrence and its saved order.
    """

    result = []
    visited_containers = set()

    def walk(container):
        if container is None:
            return
        marker = id(container)
        if marker in visited_containers:
            return
        visited_containers.add(marker)
        candidates = list(get_references(container))
        candidates.extend(get_reference(container).values())
        for candidate in candidates:
            if candidate is None:
                continue
            uid = get_guid(candidate)
            cls = _texture_class_token(
                get_cls_name(candidate).strip("'"))
            if get_super_id(candidate) == 0xC10 or uid in {
                    BITMAP_TEX, CORO_BITMAP, CORO_NORMAL,
                    CORO_COLOR_CORRECT, CORO_COLOR, CORO_WIRE, CORO_AO,
                    VRAY_DIRT, VRAY_COLOR, VRAY_COMP_TEX, COLOR_MAP,
                    VRAY_NORMAL_MAP, VRAY_HDRI,
                    CORO_TRIPLANAR, CORO_MIX, COLOR_CORRECTION, MIX_TEX,
                    VERTEX_COLOR, FALLOFF_TEX, COMPOSITE_TEX,
                    RGB_MULTIPLY_TEX, OUTPUT_TEX, GRADIENT_TEX,
                    GRADIENT_RAMP_TEX,
                    CELLULAR_TEX, NOISE_TEX, TILES_TEX}:
                result.append(candidate)
            elif uid in {0x8, 0x82, 0x100} or cls in {
                    'paramblock', 'paramblock2', 'placement'}:
                walk(candidate)

    walk(chunk)
    return result


def _find_reference_class(chunk, class_tokens, max_depth=4):
    """Find the first referenced object whose normalized class is requested."""

    wanted = {_texture_class_token(value) for value in class_tokens}
    queue = [(chunk, 0)]
    seen = set()
    while queue:
        current, depth = queue.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if current is not chunk and _texture_class_token(
                get_cls_name(current).strip("'")) in wanted:
            return current
        if depth >= max_depth:
            continue
        queue.extend((item, depth + 1) for item in get_references(current))
        queue.extend((item, depth + 1)
                     for item in get_reference(current).values())
    return None


def get_gradient_ramp_flags(chunk):
    """Decode native Gradient Ramp flag colours, positions and submaps."""

    this_data = _find_reference_class(chunk, {'thisdata'}, 2)
    control = _find_reference_class(this_data, {'gradientgradctldata'}, 2)
    flag_set = _find_reference_class(control, {'jflagsetdata'}, 2)
    result = []
    for index, flag in enumerate(get_references(flag_set)):
        if _texture_class_token(get_cls_name(flag).strip("'")) != 'jflagctldata':
            continue
        values = get_references(flag)
        color_data = values[0] if values else None
        position_data = values[1] if len(values) > 1 else None
        amount_data = values[2] if len(values) > 2 else None
        subtex_data = values[5] if len(values) > 5 else None
        color_refs = get_references(color_data)
        position_refs = get_references(position_data)
        amount_refs = get_references(amount_data)
        texture_refs = get_references(subtex_data)
        color = _static_controller_components(
            color_refs[0] if color_refs else None,
            3, (0.0, 0.0, 0.0))
        endpoint = 0.0 if index == 0 else (1.0 if index == 1 else 0.5)
        position = _static_controller_components(
            position_refs[0] if position_refs else None,
            1, (endpoint,))[0]
        amount = _static_controller_components(
            amount_refs[0] if amount_refs else None,
            1, (1.0,))[0]
        texture = next(
            (item for item in texture_refs
             if item is not None and get_super_id(item) == 0xC10), None)
        if not all(math.isfinite(value) for value in color):
            color = (0.0, 0.0, 0.0)
        if not math.isfinite(position):
            position = endpoint
        if not math.isfinite(amount):
            amount = 1.0
        result.append({
            'position': max(0.0, min(1.0, float(position))),
            'color': tuple(float(value) for value in color),
            'texture': texture,
            'map_amount': max(0.0, min(1.0, float(amount))),
        })
    result.sort(key=lambda item: item['position'])
    return result


def get_uvw_randomizer_settings(owner, class_token=''):
    """Decode Corona/V-Ray UVW Randomizer values from a map or UVGen."""

    token = _texture_class_token(
        class_token or get_cls_name(owner).strip("'"))
    refs = get_references(owner)
    parameter = next((
        item for item in refs
        if _texture_class_token(get_cls_name(item).strip("'"))
        in {'paramblock', 'paramblock2'}), None)
    if parameter is None:
        parameter = _find_reference_class(
            owner, {'paramblock', 'paramblock2'}, 4)
    if parameter is None:
        parameter = owner
    is_corona = not token.startswith('vray')
    if is_corona:
        settings = {
            'seed': get_param_int(parameter, 0x65, 0),
            'offset_min': (
                get_param_float(parameter, 0x66, 0.0),
                get_param_float(parameter, 0x69, 0.0),
                get_param_float(parameter, 0xD2, 0.0)),
            'offset_max': (
                get_param_float(parameter, 0x67, 0.0),
                get_param_float(parameter, 0x6A, 0.0),
                get_param_float(parameter, 0xD3, 0.0)),
            'rotation_min': tuple(math.degrees(value) for value in (
                get_param_float(parameter, 0xD5, 0.0),
                get_param_float(parameter, 0xD8, 0.0),
                get_param_float(parameter, 0x6C, 0.0))),
            'rotation_max': tuple(math.degrees(value) for value in (
                get_param_float(parameter, 0xD6, 0.0),
                get_param_float(parameter, 0xD9, 0.0),
                get_param_float(parameter, 0x6D, 0.0))),
            'scale_min': (
                get_param_float(parameter, 0x6F, 1.0),
                get_param_float(parameter, 0x72, 1.0),
                get_param_float(parameter, 0xDB, 1.0)),
            'scale_max': (
                get_param_float(parameter, 0x70, 1.0),
                get_param_float(parameter, 0x73, 1.0),
                get_param_float(parameter, 0xDC, 1.0)),
            'offset_step': (
                get_param_float(parameter, 0x68, 0.0),
                get_param_float(parameter, 0x6B, 0.0),
                get_param_float(parameter, 0xD4, 0.0)),
            'rotation_step': tuple(math.degrees(value) for value in (
                get_param_float(parameter, 0xD7, 0.0),
                get_param_float(parameter, 0xDA, 0.0),
                get_param_float(parameter, 0x6E, 0.0))),
            'scale_step': (
                get_param_float(parameter, 0x71, 0.0),
                get_param_float(parameter, 0x74, 0.0),
                get_param_float(parameter, 0xDD, 0.0)),
            'lock_scale': get_param_bool(parameter, 0x76, True),
            'flip_u': False,
            'flip_v': False,
            'renderer': 'Corona',
        }
    else:
        settings = {
            'seed': get_param_int(parameter, 0x02, 0),
            'offset_min': (
                get_param_float(parameter, 0x09, 0.0),
                get_param_float(parameter, 0x0C, 0.0), 0.0),
            'offset_max': (
                get_param_float(parameter, 0x0A, 1.0),
                get_param_float(parameter, 0x0D, 1.0), 0.0),
            'rotation_min': (
                0.0, 0.0, get_param_float(parameter, 0x0F, 0.0)),
            'rotation_max': (
                0.0, 0.0, get_param_float(parameter, 0x10, 360.0)),
            'scale_min': (
                get_param_float(parameter, 0x12, 100.0) / 100.0,
                get_param_float(parameter, 0x15, 100.0) / 100.0, 1.0),
            'scale_max': (
                get_param_float(parameter, 0x13, 100.0) / 100.0,
                get_param_float(parameter, 0x16, 100.0) / 100.0, 1.0),
            'offset_step': (
                get_param_float(parameter, 0x0B, 0.0),
                get_param_float(parameter, 0x0E, 0.0), 0.0),
            'rotation_step': (
                0.0, 0.0, get_param_float(parameter, 0x11, 0.0)),
            'scale_step': (
                get_param_float(parameter, 0x14, 0.0) / 100.0,
                get_param_float(parameter, 0x17, 0.0) / 100.0, 0.0),
            'lock_scale': not get_param_bool(parameter, 0x18, False),
            'flip_u': get_param_bool(parameter, 0x1D, False),
            'flip_v': get_param_bool(parameter, 0x1E, False),
            'renderer': 'V-Ray',
        }
    settings['randomizer_source_type'] = (
        get_cls_name(owner).strip("'") or
        ('CoronaMappingRandomizer' if is_corona else 'VRayUVWRandomizer'))
    return settings


def parse_texture_node(chunk, role='color', cache=None, visiting=None):
    """Build a renderer-independent IR by following MAX references directly."""
    if chunk is None:
        return None
    if cache is None:
        cache = texture_graph_cache
    if visiting is None:
        visiting = set()
    cache_role = _texture_cache_role(role)
    key = (id(chunk), cache_role)
    if key in cache:
        return cache[key]
    if key in visiting:
        return {
            'type': 'unknown',
            'name': get_chunk_display_name(chunk),
            'source_type': get_cls_name(chunk).strip("'"),
            'reason': 'cyclic MAX texmap reference',
        }

    visiting.add(key)
    uid = get_guid(chunk)
    cls_name = get_cls_name(chunk).strip("'").lstrip('\r')
    cls_token = _texture_class_token(cls_name)
    texture_graph_stats[cls_name] = texture_graph_stats.get(cls_name, 0) + 1
    graph = {
        # MaterialGraphBuilder memoizes by this id, so it must carry the same
        # precise output semantic as the parser cache key.
        'id': '%X:%s' % (id(chunk), cache_role),
        'name': get_chunk_display_name(chunk),
        'source_type': cls_name,
    }
    cache[key] = graph

    try:
        refs = get_references(chunk)
        parameter = refs[0] if refs else None

        if uid == BITMAP_TEX or cls_name.casefold() in {'bitmap', 'bitmaptexture'}:
            uv_channel = 1
            placement = refs[0] if refs else None
            bitmap_parameter = refs[1] if len(refs) > 1 else None
            texture_output = refs[2] if len(refs) > 2 else None
            mapping = get_standard_bitmap_mapping(placement)
            bitmap_info = get_standard_bitmap_info(bitmap_parameter)
            output_info = get_standard_texture_output(texture_output)
            channel_chunk = placement.get_first(0x900B) if placement is not None else None
            channel_data = getattr(channel_chunk, 'data', None)
            try:
                if isinstance(channel_data, int):
                    uv_channel = channel_data
                elif isinstance(
                        channel_data, (tuple, list, array.array)) and channel_data:
                    uv_channel = int(channel_data[0])
                elif isinstance(channel_data, (bytes, bytearray)) and len(channel_data) >= 4:
                    uv_channel = i32(channel_data, 0)
            except (IndexError, TypeError, ValueError, struct.error):
                uv_channel = 1
            if not 1 <= uv_channel <= 99:
                uv_channel = 1
            image_payload = {
                'type': 'image',
                'path': get_bitmap(chunk) or '',
                'role': role,
                'non_color': _texture_role(role) == 'data',
                # Standard Bitmap stores its map channel directly in the
                # StandardUVGen Placement chunk (0x900B).
                'uv_channel': uv_channel,
                **mapping,
                **bitmap_info,
                **output_info,
            }
            placement_token = _texture_class_token(
                get_cls_name(placement).strip("'")) if placement is not None else ''
            randomizer_owner = (
                placement if placement_token in {
                    'vrayuvwrandomizer', 'vrayuvwrandomizeruvgen'}
                else _find_reference_class(
                    placement,
                    {'vrayuvwrandomizer', 'vrayuvwrandomizeruvgen'}, 4))
            if randomizer_owner is None:
                graph.update(image_payload)
            else:
                # VRayUVWRandomizer is an UVGen assigned to Bitmap.coords, not
                # a texmap with its own input.  Preserve the Bitmap as a child
                # IR and apply the UVGen around it in Blender.
                image_graph = dict(graph)
                image_graph['id'] = graph['id'] + ':bitmap'
                image_graph.update(image_payload)
                image_graph.update({
                    'uv_offset': (0.0, 0.0, 0.0),
                    'uv_scale': (1.0, 1.0, 1.0),
                    'rotation': 0.0,
                    'standard_uvgen': False,
                })
                original_id = graph['id']
                original_name = graph['name']
                graph.clear()
                graph.update({
                    'id': original_id,
                    'name': original_name,
                    'source_type': get_cls_name(
                        randomizer_owner).strip("'") or 'VRayUVWRandomizer',
                    'type': 'uvw_randomizer',
                    'input': image_graph,
                    **get_uvw_randomizer_settings(
                        randomizer_owner, _texture_class_token(
                            get_cls_name(randomizer_owner).strip("'"))),
                })

        elif uid == CORO_BITMAP:
            path = get_bitmap(chunk)
            interpolation_id = get_param_int(parameter, 0x6E, 0)
            gamma = get_param_float(parameter, 0x7D, -1.0)
            non_color, gamma_override = corona_bitmap_input_settings(
                path, gamma)
            # CoronaBitmap owns a real StandardTextureOutput, but unlike the
            # standard Bitmap it is referenced by the bitmap ParamBlock2 rather
            # than directly by the texmap.  Reading only MtlBase silently lost
            # Output/Invert (notably on roughness maps placed in a legacy
            # glossiness slot) and produced the exact opposite roughness.
            texture_output = get_corona_bitmap_texture_output(parameter)
            fallback_output = get_mtlbase_texture_output(chunk)
            if texture_output is not None:
                output_info = get_standard_texture_output(texture_output)
                output_info['mtlbase_texture_flags'] = fallback_output.get(
                    'mtlbase_texture_flags', 0)
            else:
                output_info = fallback_output
            graph.update({
                'type': 'image',
                'source_type': 'CoronaBitmap',
                'path': path or '',
                'role': role,
                'non_color': non_color,
                'input_gamma_override': gamma_override,
                'uv_channel': get_param_int(parameter, 0x67, 1),
                'uv_scale': get_param_vector(parameter, 0x69, (1.0, 1.0, 1.0)),
                'uv_offset': get_param_vector(parameter, 0x6A, (0.0, 0.0, 0.0)),
                'tiling_u': get_param_int(parameter, 0x6C, 1),
                'tiling_v': get_param_int(parameter, 0x6D, 1),
                'interpolation_id': interpolation_id,
                'interpolation': {0: 'Linear', 1: 'Cubic', 2: 'Closest'}.get(
                    interpolation_id, 'Linear'),
                'alpha_source': get_param_int(parameter, 0x73, 2),
                'mono_channel_output': get_param_int(parameter, 0x75, 0),
                'use_alpha': (
                    role in {'opacity', 'alpha', 'mask', 'factor'} and
                    get_param_int(parameter, 0x75, 0) == 1),
                'rgb_channel_output': get_param_int(parameter, 0x76, 0),
                'clipping_u': get_param_float(parameter, 0x79, 0.0),
                'clipping_v': get_param_float(parameter, 0x7A, 0.0),
                'clipping_width': get_param_float(parameter, 0x7B, 1.0),
                'clipping_height': get_param_float(parameter, 0x7C, 1.0),
                'clipping_on': get_param_bool(parameter, 0x77, False),
                'clipping_mode': get_param_int(parameter, 0x78, 0),
                'gamma': gamma,
                'rotation': get_param_float(parameter, 0x81, 0.0),
                'real_world_scale': get_param_bool(parameter, 0x72, False),
                'scene_unit_scale': CURRENT_TEXTURE_UNIT_TO_BLENDER,
                'texture_output_present': bool(
                    texture_output is not None or
                    output_info.get('texture_output_flags', 0)),
                **output_info,
            })

        elif uid == CORO_COLOR_CORRECT:
            inputs = get_references(parameter)
            source = inputs[0] if inputs else None
            raw_brightness = get_param_float(parameter, 0x6D, 0.0)
            raw_contrast = get_param_float(parameter, 0x68, 1.0)
            brightness, contrast = corona_brightness_contrast_values(
                raw_brightness, raw_contrast)
            raw_saturation = get_param_float(parameter, 0x67, 0.0)
            raw_exposure = get_param_float(parameter, 0x6F, 0.0)
            raw_gamma = get_param_float(parameter, 0x71, 1.0)
            graph.update({
                'type': 'color_correct',
                'source_type': 'CoronaColorCorrect',
                'correction_order': 'corona_color_correct',
                'input': parse_texture_node(source, role, cache, visiting),
                # Keep the legacy normalized fields for compatibility with
                # older consumers, but also retain Corona's authored values.
                # Corona's Brightness, Contrast and Saturation are nonlinear
                # operators and cannot be represented by Blender's
                # Bright/Contrast and Hue/Saturation multiplier sockets.
                'brightness': brightness,
                'contrast': contrast,
                'saturation': max(0.0, 1.0 + raw_saturation),
                'hue_degrees': get_param_float(parameter, 0x7C, 0.0),
                'value': max(0.0, 2.0 ** raw_exposure),
                'gamma': raw_gamma,
                'invert': get_param_bool(parameter, 0x6E, False),
                'tint': get_param_vector(parameter, 0x70, (1.0, 1.0, 1.0)),
                'corona_brightness': raw_brightness,
                'corona_contrast': raw_contrast,
                'corona_saturation_offset': raw_saturation,
                'corona_exposure': raw_exposure,
                'corona_gamma': raw_gamma,
                'corona_hue_degrees': get_param_float(parameter, 0x7C, 0.0),
                'corona_temperature': get_param_float(parameter, 0x7D, 6500.0),
                'corona_green_magenta_tint': get_param_float(
                    parameter, 0x7E, 0.0),
            })

        elif uid == COLOR_CORRECTION:
            source = refs[1] if len(refs) > 1 else None
            source_graph = parse_texture_node(
                source, role, cache, visiting)
            rewire_mode = get_param_int(parameter, 0x02, 0)
            channel_rewire = [
                get_param_int(parameter, 0x03 + index, index)
                for index in range(3)]
            alpha_rewire = get_param_int(parameter, 0x06, 3)
            saturation = get_param_float(parameter, 0x08, 0.0)
            lightness_mode = get_param_int(parameter, 0x0B, 0)
            brightness, contrast, gain, gamma = (
                standard_color_correction_lightness_values(
                    lightness_mode,
                    get_param_float(parameter, 0x0C, 0.0),
                    get_param_float(parameter, 0x0D, 0.0),
                    get_param_float(parameter, 0x12, 100.0),
                    get_param_float(parameter, 0x16, 1.0),
                ))
            channel_enabled = [
                get_param_bool(parameter, 0x0F + index, False)
                for index in range(3)]
            if lightness_mode == 0:
                channel_enabled = [False, False, False]
            graph.update({
                'type': 'color_correct',
                'role': role,
                'correction_order': 'max_standard',
                'input': standard_color_correction_source_graph(
                    parameter, source_graph),
                # MAX stores the Channels preset as both a convenience mode
                # and four resolved selectors. Values match V-Ray's native
                # ColorCorrection enum: 0..3 RGBA, 4..7 inverse RGBA,
                # 8 monochrome, 9 one and 10 zero.
                'rewire_mode': rewire_mode,
                'channel_rewire': channel_rewire,
                'alpha_rewire': alpha_rewire,
                # Standard Color Correction stores Brightness/Contrast as
                # percentages.  lightnessMode selects either that pair or the
                # advanced Gain/Gamma controls; inactive values remain saved
                # in MAX and must not be evaluated.
                'lightness_mode': lightness_mode,
                'brightness': brightness,
                'contrast': contrast,
                'saturation': max(0.0, 1.0 + saturation / 100.0),
                'hue_degrees': get_param_float(parameter, 0x07, 0.0),
                # Advanced Lightness is evaluated as global RGB
                # Gain -> Gamma about Pivot -> Lift, followed by enabled
                # per-channel controls.  Keep it separate from HSV Value so
                # Gain is not incorrectly applied after Gamma.
                'value': 1.0,
                'gain': 1.0,
                'gamma': gamma,
                'global_gain': gain,
                'global_gamma': gamma,
                'global_pivot': get_param_float(parameter, 0x1A, 1.0),
                'global_lift': get_param_float(parameter, 0x1E, 0.0),
                'channel_enabled': channel_enabled,
                'channel_gain': [
                    get_param_float(parameter, 0x13 + index, 100.0) / 100.0
                    for index in range(3)],
                'channel_gamma': [
                    get_param_float(parameter, 0x17 + index, 1.0)
                    for index in range(3)],
                'channel_pivot': [
                    get_param_float(parameter, 0x1B + index, 1.0)
                    for index in range(3)],
                'channel_lift': [
                    get_param_float(parameter, 0x1F + index, 0.0)
                    for index in range(3)],
            })

        elif cls_token == 'mask':
            mask_parameter = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            maps = _texture_reference_candidates(chunk)
            source = maps[0] if maps else None
            mask = maps[1] if len(maps) > 1 else None
            graph.update({
                'type': 'mask',
                'input': (
                    parse_texture_node(source, role, cache, visiting)
                    if source is not None
                    and get_param_bool(mask_parameter, 0x02, True)
                    else {'type': 'color', 'value': (0.8, 0.8, 0.8)}),
                'mask': (
                    parse_texture_node(mask, 'mask', cache, visiting)
                    if mask is not None
                    and get_param_bool(mask_parameter, 0x03, True)
                    else 1.0),
                'invert': get_param_bool(mask_parameter, 0x04, False),
            })

        elif cls_token == 'rgbtint':
            tint_parameter = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            maps = _texture_reference_candidates(chunk)
            source = maps[0] if maps else None
            source_enabled = get_param_bool(tint_parameter, 0x04, True)
            graph.update({
                'type': 'rgb_tint',
                'input': (
                    parse_texture_node(source, role, cache, visiting)
                    if source is not None and source_enabled else {
                        'type': 'color', 'value': (1.0, 1.0, 1.0)}),
                'red': get_param_vector(
                    tint_parameter, 0x00, (1.0, 0.0, 0.0)),
                'green': get_param_vector(
                    tint_parameter, 0x01, (0.0, 1.0, 0.0)),
                'blue': get_param_vector(
                    tint_parameter, 0x02, (0.0, 0.0, 1.0)),
            })

        elif cls_token == 'checker':
            checker_parameter = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            placement = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                == 'placement'), None)
            maps = _texture_reference_candidates(chunk)
            map1 = maps[0] if maps else None
            map2 = maps[1] if len(maps) > 1 else None
            mapping = get_standard_bitmap_mapping(placement)
            graph.update({
                'type': 'checker',
                'color1': (
                    parse_texture_node(map1, role, cache, visiting)
                    if map1 is not None
                    and get_param_bool(checker_parameter, 0x05, True)
                    else {'type': 'color', 'value': get_param_vector(
                        checker_parameter, 0x01, (0.0, 0.0, 0.0))}),
                'color2': (
                    parse_texture_node(map2, role, cache, visiting)
                    if map2 is not None
                    and get_param_bool(checker_parameter, 0x06, True)
                    else {'type': 'color', 'value': get_param_vector(
                        checker_parameter, 0x02, (1.0, 1.0, 1.0))}),
                'soften': get_param_float(checker_parameter, 0x00, 0.0),
                **mapping,
            })

        elif uid == GRADIENT_RAMP_TEX or cls_token == 'gradientramp':
            ramp_parameter = next((
                item for item in refs
                if item is not None
                and _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            placement = next((
                item for item in refs
                if item is not None
                and _texture_class_token(get_cls_name(item).strip("'"))
                == 'placement'), None)
            # Placement is localised in non-English MAX installations.  The
            # Gradient Ramp reference layout always stores its UVGen first;
            # use that stable layout when the translated class name cannot be
            # tokenised (for example ``放置``).
            if (placement is None and refs and refs[0] is not None
                    and get_guid(refs[0]) == 0x100):
                placement = refs[0]
            flags = get_gradient_ramp_flags(chunk)
            ramp_points = []
            for flag in flags:
                point = {
                    'position': flag['position'],
                    'color': flag['color'],
                }
                if flag['texture'] is not None:
                    point['input'] = parse_texture_node(
                        flag['texture'], role, cache, visiting)
                    point['map_amount'] = (
                        flag['map_amount'] if flag['map_amount'] > 0.0 else 1.0)
                ramp_points.append(point)
            gradient_type = int(get_legacy_param_value(
                ramp_parameter, 0x00, 4))
            source_enabled = bool(get_legacy_param_value(
                ramp_parameter, 0x0A, 1))
            flag_texture_ids = {
                id(flag['texture']) for flag in flags
                if flag.get('texture') is not None}
            source_map = next((
                candidate for candidate in _texture_reference_candidates(chunk)
                if id(candidate) not in flag_texture_ids), None)
            interpolation_code = int(get_legacy_param_value(
                ramp_parameter, 0x09, 4))
            graph.update({
                'type': 'gradient',
                'gradient_type': gradient_type,
                'ramp_points': ramp_points,
                'interpolation': {
                    0: 'LINEAR', 1: 'EASE', 2: 'EASE', 3: 'EASE',
                    4: 'LINEAR', 5: 'CONSTANT',
                }.get(interpolation_code, 'LINEAR'),
                'source_map': (
                    parse_texture_node(source_map, 'mask', cache, visiting)
                    if source_map is not None and source_enabled else None),
                'source_map_on': source_enabled,
                'noise_amount': get_legacy_param_value(
                    ramp_parameter, 0x01, 0.0),
                'noise_size': get_legacy_param_value(
                    ramp_parameter, 0x02, 1.0),
                'noise_phase': get_legacy_param_value(
                    ramp_parameter, 0x03, 0.0),
                'noise_type': get_legacy_param_value(
                    ramp_parameter, 0x04, 0),
                'noise_levels': get_legacy_param_value(
                    ramp_parameter, 0x05, 4.0),
                'low_threshold': get_legacy_param_value(
                    ramp_parameter, 0x06, 0.0),
                'high_threshold': get_legacy_param_value(
                    ramp_parameter, 0x07, 1.0),
                'threshold_smoothing': get_legacy_param_value(
                    ramp_parameter, 0x08, 0.0),
                **get_standard_bitmap_mapping(placement),
            })

        elif cls_token == 'normalbump':
            normal_parameter = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            maps = _texture_reference_slots(chunk)
            normal_map = maps[0] if maps else None
            bump_map = maps[1] if len(maps) > 1 else None
            normal_enabled = (
                normal_map is not None
                and get_param_bool(normal_parameter, 0x04, True))
            graph.update({
                'type': 'normal',
                'mode': 'normal',
                'input': (
                    parse_texture_node(
                        normal_map, 'normal', cache, visiting)
                    if normal_enabled else {
                        'type': 'color', 'value': (0.5, 0.5, 1.0)}),
                'strength': (
                    get_param_float(normal_parameter, 0x00, 1.0)
                    if normal_enabled else 0.0),
                'additional_bump': parse_texture_node(
                    bump_map, 'bump', cache, visiting),
                'additional_bump_enabled': (
                    bump_map is not None
                    and get_param_bool(normal_parameter, 0x05, True)),
                'additional_bump_strength': get_param_float(
                    normal_parameter, 0x01, 1.0),
                'additional_bump_distance': (
                    CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER),
                'flip_red': get_param_bool(normal_parameter, 0x07, False),
                'flip_green': get_param_bool(normal_parameter, 0x08, False),
                'swap_red_green': get_param_bool(
                    normal_parameter, 0x09, False),
            })

        elif uid == CORO_NORMAL:
            inputs = get_references(parameter)
            source = inputs[0] if inputs else None
            extra = inputs[1] if len(inputs) > 1 else None
            additional_bump_strength = get_param_float(parameter, 0x1FC, 1.0)
            graph.update({
                'type': 'normal',
                'mode': 'normal',
                'input': parse_texture_node(source, 'normal', cache, visiting),
                'strength': get_param_float(parameter, 0x1F5, 1.0),
                # CoronaNormal.addGamma.  Corona uses this switch to cancel
                # the input bitmap's ordinary display-gamma correction so an
                # 8-bit RGB normal map is evaluated in its authored space.
                'add_gamma_to_input': get_param_bool(
                    parameter, 0x1F6, False),
                'flip_red': get_param_bool(parameter, 0x1F7, False),
                'flip_green': get_param_bool(parameter, 0x1F8, False),
                'swap_red_green': get_param_bool(parameter, 0x1F9, False),
                'additional_bump': parse_texture_node(extra, 'bump', cache, visiting),
                'additional_bump_enabled': get_param_bool(parameter, 0x1FD, True),
                'additional_bump_strength': abs(additional_bump_strength),
                'additional_bump_distance': (
                    CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER),
                'additional_bump_invert': additional_bump_strength < 0.0,
            })

        elif uid == COLOR_MAP or cls_token == 'colormap':
            # Native 3ds Max ColorMap is a texmap, not the material's diffuse
            # swatch.  Its PB2 layout is: solid RGBA, optional map reference,
            # map enabled, gamma, gain, reverse gamma.  MAX evaluates the map
            # as opaque even when the saved swatch contains alpha.
            solid = get_param_rgba(
                parameter, 0x00, (0.8, 0.8, 0.8, 1.0))
            map_enabled = get_param_bool(parameter, 0x02, False)
            source = refs[1] if len(refs) > 1 else None
            graph.update({
                'type': 'color_map',
                'source_type': 'ColorMap',
                'input': (
                    parse_texture_node(source, role, cache, visiting)
                    if map_enabled and source is not None else None),
                'solid_color': tuple(solid[:3]) + (1.0,),
                'solid_alpha': solid[3],
                'map_enabled': map_enabled,
                'gamma': get_param_float(parameter, 0x03, 1.0),
                'gain': get_param_float(parameter, 0x04, 1.0),
                'reverse_gamma': get_param_bool(parameter, 0x05, False),
                'role': role,
            })

        elif uid == CORO_COLOR:
            method = get_param_int(parameter, 0x32, 0)
            temperature = get_param_float(parameter, 0x33, 6500.0)
            solid_color = get_param_vector(
                parameter, 0x34, (1.0, 1.0, 1.0))
            hdr_color = get_param_vector(
                parameter, 0x3A, (1.0, 1.0, 1.0))
            multiplier = get_param_float(parameter, 0x39, 1.0)
            alpha = get_param_float(parameter, 0x38, 1.0)
            color = _corona_color_value(
                method, solid_color, hdr_color, temperature,
                multiplier, alpha,
            )
            graph.update({
                'type': ('blackbody' if method == 2 else 'color'),
                'source_type': 'CoronaColor',
                'value': color,
                'role': role,
                'temperature': temperature,
                'multiplier': multiplier,
                'alpha': alpha,
                'corona_color_method': method,
                'corona_temperature': temperature,
            })

        elif uid == CORO_MIX:
            inputs = get_references(parameter)
            top = inputs[0] if inputs else None
            bottom = inputs[1] if len(inputs) > 1 else None
            mask = inputs[2] if len(inputs) > 2 else None
            operation = get_param_int(parameter, 0xC8, 6)
            top_enabled = get_param_bool(parameter, 0xD4, True)
            bottom_enabled = get_param_bool(parameter, 0xD5, True)
            mask_enabled = get_param_bool(parameter, 0xD3, True)
            factor = (
                parse_texture_node(mask, 'mask', cache, visiting)
                if mask is not None and mask_enabled
                else get_param_float(parameter, 0xC9, 0.5))
            graph.update({
                'type': 'mix',
                'a': (
                    parse_texture_node(bottom, role, cache, visiting)
                    if bottom is not None and bottom_enabled else None) or {
                    'type': 'color', 'value': get_param_vector(parameter, 0xD1, (0.0, 0.0, 0.0))},
                'b': (
                    parse_texture_node(top, role, cache, visiting)
                    if top is not None and top_enabled else None) or {
                    'type': 'color', 'value': get_param_vector(parameter, 0xD0, (1.0, 1.0, 1.0))},
                'factor': factor,
                'blend': CORONA_MIX_BLEND_MODES.get(operation, 'MIX'),
                'corona_operation': operation,
                # Corona prepares each input before the blend operation as
                # input * multiplier - offset / 10.
                'a_multiplier': get_param_float(parameter, 0xCB, 1.0),
                'a_offset': get_param_float(parameter, 0xCD, 0.0),
                'b_multiplier': get_param_float(parameter, 0xCA, 1.0),
                'b_offset': get_param_float(parameter, 0xCC, 0.0),
                # When enabled, Corona performs the blend in an approximate
                # gamma-2.2 space and converts the operation result back.
                'mix_in_srgb': get_param_bool(parameter, 0xD6, True),
            })

        elif uid == MIX_TEX:
            # Standard Mix stores positional slots as
            # [ParamBlock2, Map1, Map2, Mask, Output].  Filtering/deduplicating
            # these references shifts a Mask into Map2 whenever Map2 is empty,
            # and also destroys valid cases where Map1 and Map2 are identical.
            map1 = refs[1] if len(refs) > 1 else None
            map2 = refs[2] if len(refs) > 2 else None
            mask = refs[3] if len(refs) > 3 else None
            amount = get_param_float(parameter, 0x00, 50.0)
            if amount > 1.0:
                amount /= 100.0
            map1_enabled = get_param_bool(parameter, 0x09, True)
            map2_enabled = get_param_bool(parameter, 0x0A, True)
            mask_enabled = get_param_bool(parameter, 0x0B, True)
            texture_output = refs[4] if len(refs) > 4 else None
            output_info = get_standard_texture_output(texture_output)
            graph.update({
                'type': 'mix',
                'a': (parse_texture_node(map1, role, cache, visiting)
                      if map1 is not None and map1_enabled else {
                          'type': 'color',
                          'value': get_param_vector(parameter, 0x04, (0.0, 0.0, 0.0))}),
                'b': (parse_texture_node(map2, role, cache, visiting)
                      if map2 is not None and map2_enabled else {
                          'type': 'color',
                          'value': get_param_vector(parameter, 0x05, (1.0, 1.0, 1.0))}),
                'factor': (parse_texture_node(mask, 'mask', cache, visiting)
                           if mask is not None and mask_enabled else amount),
                'blend': 'MIX',
                # Use Curve is a cubic smoothstep of the final mask/Mix Amount
                # between Lower and Upper.  It changes only the blend factor;
                # applying it to either colour input produces a darker result.
                'mix_curve_enabled': get_param_bool(parameter, 0x03, False),
                'mix_curve_lower': get_param_float(parameter, 0x01, 0.3),
                'mix_curve_upper': get_param_float(parameter, 0x02, 0.7),
                # Standard Mix owns its own output controller at refs[4].
                # This is independent of the controllers on Map1/Map2/Mask.
                'texture_output_present': texture_output is not None,
                **output_info,
            })

        elif uid == RGB_MULTIPLY_TEX or cls_name.casefold() in {
                'rgb multiply', 'rgbmultiply'}:
            # RGB Multiply stores [ParamBlock2, Map1, Map2].  Its first six
            # PB2 fields are Color1, Color2, Map1, Map2, and their enable
            # flags. Blender's Multiply blend is a direct native equivalent.
            map1 = refs[1] if len(refs) > 1 else None
            map2 = refs[2] if len(refs) > 2 else None
            graph.update({
                'type': 'mix',
                'a': (
                    parse_texture_node(map1, role, cache, visiting)
                    if map1 is not None
                    and get_param_bool(parameter, 0x04, True)
                    else {
                        'type': 'color',
                        'value': get_param_vector(
                            parameter, 0x00, (1.0, 1.0, 1.0)),
                    }
                ),
                'b': (
                    parse_texture_node(map2, role, cache, visiting)
                    if map2 is not None
                    and get_param_bool(parameter, 0x05, True)
                    else {
                        'type': 'color',
                        'value': get_param_vector(
                            parameter, 0x01, (1.0, 1.0, 1.0)),
                    }
                ),
                'factor': 1.0,
                'blend': 'MULTIPLY',
            })

        elif uid == VERTEX_COLOR:
            graph.update({
                'type': 'vertex_color',
                'layer_name': 'Col',
                'map_channel': get_param_int(parameter, 0x00, 0),
                'sub_id': get_param_int(parameter, 0x01, 0),
            })

        elif uid == OUTPUT_TEX:
            # A standard Output map stores its source map at refs[0] in older
            # MAX files.  Scanning refs[1:] skipped that map entirely and made
            # textured materials fall back to a constant RGB node.
            candidates = _texture_reference_candidates(chunk)
            source = candidates[0] if candidates else None
            # The Output map owns a separate StandardTextureOutput controller
            # (normally refs[1]).  It is not the controller stored by a child
            # Bitmap.  Treating Output as a unity passthrough drops its Color
            # Map, RGB Level/Offset, Invert and Clamp operations.
            texture_output = refs[1] if len(refs) > 1 else None
            output_info = get_standard_texture_output(texture_output)
            graph.update({
                'type': 'output',
                'input': parse_texture_node(source, role, cache, visiting),
                **output_info,
            })

        elif uid == GRADIENT_TEX:
            gradient_maps = refs[3:6] if len(refs) >= 6 else []
            colors = []
            for index in range(3):
                child = gradient_maps[index] if index < len(gradient_maps) else None
                enabled = get_param_bool(parameter, 0x06 + index, True)
                colors.append(
                    parse_texture_node(child, role, cache, visiting)
                    if child is not None and enabled else {
                        'type': 'color',
                        'value': get_param_vector(parameter, index, (
                            (1.0, 1.0, 1.0),
                            (0.08, 0.08, 0.08),
                            (1.0, 1.0, 1.0),
                        )[index])})
            graph.update({
                'type': 'gradient',
                'colors': colors,
                'position': get_param_float(parameter, 0x09, 0.5),
                'gradient_type': get_param_int(parameter, 0x0A, 0),
            })

        elif uid == TILES_TEX or cls_token in {'tiles', 'bricks'}:
            # Native Tiles/Bricks serializes
            # [StandardUVGen, legacy ParamBlock, optional TextureOutput,
            # Grout Map, Tile Map]. The submap reference list retains empty
            # slots, so refs[3] is the Tile map in the files seen here. The
            # legacy colour ParamBlock is counter-intuitive: id 0 is Mortar
            # and id 1 is Tile, the reverse of the public MAXScript property
            # listing. A native MAX red-Tile/green-Mortar save/read round-trip
            # proves that order. Ids 5/6 are the horizontal/vertical grout
            # gaps and id 7 is the alternating-row line shift.
            placement = refs[0] if refs else None
            tiles_parameter = refs[1] if len(refs) > 1 else None
            tile_map = refs[3] if len(refs) > 3 else None
            mortar_map = refs[2] if len(refs) > 2 else None
            tile_map_enabled = (
                tile_map is not None
                and get_param_int(tiles_parameter, 0x13, 1) == 1)
            mortar_map_enabled = (
                mortar_map is not None
                and get_param_int(tiles_parameter, 0x14, 1) == 1)
            graph.update({
                'type': 'tiles',
                'role': role,
                'tile': (
                    parse_texture_node(
                        tile_map, role, cache, visiting)
                    if tile_map_enabled else {
                        'type': 'color',
                        'value': tuple(get_param_vector(
                            tiles_parameter, 0x01,
                            (0.65, 0.3, 0.2))) + (1.0,),
                    }),
                'mortar': (
                    parse_texture_node(
                        mortar_map, role, cache, visiting)
                    if mortar_map_enabled else {
                        'type': 'color',
                        'value': tuple(get_param_vector(
                            tiles_parameter, 0x00,
                            (0.83, 0.77, 0.72))) + (1.0,),
                    }),
                'horizontal_count': get_param_float(
                    tiles_parameter, 0x02, 3.0),
                'vertical_count': get_param_float(
                    tiles_parameter, 0x03, 8.0),
                'color_variance': get_param_float(
                    tiles_parameter, 0x04, 0.0),
                'horizontal_gap': get_param_float(
                    tiles_parameter, 0x05, 1.0),
                'vertical_gap': get_param_float(
                    tiles_parameter, 0x06, 1.0),
                'line_shift': get_param_float(
                    tiles_parameter, 0x07, 0.0),
                'random_shift': get_param_float(
                    tiles_parameter, 0x08, 0.0),
                'edge_roughness': get_param_float(
                    tiles_parameter, 0x09, 0.0),
                'random_seed': get_param_int(
                    tiles_parameter, 0x0A, 16870),
                'lock_gap': get_param_bool(
                    tiles_parameter, 0x0B, True),
                'fade_variance': get_param_float(
                    tiles_parameter, 0x0C, 0.05),
                'use_row_edit': get_param_bool(
                    tiles_parameter, 0x0D, False),
                'change_row': get_param_float(
                    tiles_parameter, 0x0E, 1.0),
                'per_row': get_param_int(
                    tiles_parameter, 0x0F, 2),
                'use_column_edit': get_param_bool(
                    tiles_parameter, 0x10, False),
                'change_column': get_param_float(
                    tiles_parameter, 0x11, 1.0),
                'per_column': get_param_int(
                    tiles_parameter, 0x12, 1),
                'tile_map_enabled': tile_map_enabled,
                'mortar_map_enabled': mortar_map_enabled,
                'brick_type': get_param_int(
                    tiles_parameter, 0x15, 1),
                **get_standard_bitmap_mapping(placement),
            })

        elif uid == CELLULAR_TEX or cls_name.casefold() == 'cellular':
            placement = refs[1] if len(refs) > 1 else None
            cell_map = refs[3] if len(refs) > 3 else None
            division_map1 = refs[4] if len(refs) > 4 else None
            division_map2 = refs[5] if len(refs) > 5 else None
            graph.update({
                'type': 'cellular',
                'role': role,
                'cell': (parse_texture_node(cell_map, role, cache, visiting)
                         if cell_map is not None and get_param_bool(parameter, 0x06, True)
                         else {'type': 'color', 'value': get_param_vector(
                             parameter, 0x00, (1.0, 1.0, 1.0))}),
                'division1': (parse_texture_node(division_map1, role, cache, visiting)
                              if division_map1 is not None and get_param_bool(parameter, 0x07, True)
                              else {'type': 'color', 'value': get_param_vector(
                                  parameter, 0x01, (0.5, 0.5, 0.5))}),
                'division2': (parse_texture_node(division_map2, role, cache, visiting)
                              if division_map2 is not None and get_param_bool(parameter, 0x08, True)
                              else {'type': 'color', 'value': get_param_vector(
                                  parameter, 0x02, (0.0, 0.0, 0.0))}),
                'variation': get_param_float(parameter, 0x09, 0.0),
                'size': get_param_float(parameter, 0x0A, 1.0),
                'spread': get_param_float(parameter, 0x0B, 0.5),
                'low_threshold': get_param_float(parameter, 0x0C, 0.0),
                'mid_threshold': get_param_float(parameter, 0x0D, 0.5),
                'high_threshold': get_param_float(parameter, 0x0E, 1.0),
                'cell_type': get_param_int(parameter, 0x0F, 0),
                'fractal': get_param_bool(parameter, 0x10, False),
                'iterations': get_param_float(parameter, 0x11, 3.0),
                'roughness': get_param_float(parameter, 0x12, 0.0),
                'smooth': get_param_float(parameter, 0x13, 0.1),
                'adaptive': get_param_bool(parameter, 0x14, True),
                'scene_unit_scale': CURRENT_TEXTURE_UNIT_TO_BLENDER,
                **get_standard_xyz_mapping(placement),
            })

        elif uid == NOISE_TEX or cls_name.casefold() in {
                'noise', 'noise map', 'noisetexture'}:
            # Standard Noise stores [Placement, ParamBlock2, Map1, Map2,
            # Output].  Its ParamBlock indices match the public MAX properties
            # color1/color2, size, phase, levels, thresholds, and type.
            noise_parameter = refs[1] if len(refs) > 1 else None
            map1 = refs[2] if len(refs) > 2 else None
            map2 = refs[3] if len(refs) > 3 else None
            map1_enabled = get_param_bool(noise_parameter, 0x04, True)
            map2_enabled = get_param_bool(noise_parameter, 0x05, True)
            graph.update({
                'type': 'noise',
                'role': role,
                'color1': (
                    parse_texture_node(map1, role, cache, visiting)
                    if map1 is not None and map1_enabled else {
                        'type': 'color',
                        'value': get_param_vector(
                            noise_parameter, 0x00, (0.0, 0.0, 0.0)),
                    }),
                'color2': (
                    parse_texture_node(map2, role, cache, visiting)
                    if map2 is not None and map2_enabled else {
                        'type': 'color',
                        'value': get_param_vector(
                            noise_parameter, 0x01, (1.0, 1.0, 1.0)),
                    }),
                'size': get_param_float(noise_parameter, 0x06, 25.0),
                'phase': get_param_float(noise_parameter, 0x07, 0.0),
                'levels': get_param_float(noise_parameter, 0x08, 3.0),
                'low_threshold': get_param_float(
                    noise_parameter, 0x09, 0.0),
                'high_threshold': get_param_float(
                    noise_parameter, 0x0A, 1.0),
                # 0 Regular, 1 Fractal, 2 Turbulence.
                'noise_type': get_param_int(noise_parameter, 0x0B, 0),
                'scene_unit_scale': CURRENT_TEXTURE_UNIT_TO_BLENDER,
            })

        elif uid == COMPOSITE_TEX:
            ordered = get_references(parameter)
            keyed = get_reference(parameter)
            # Composite maps saved by newer MAX/renderer combinations may
            # leave the ordered 0x2034 reference list empty and keep the
            # texmaps only in keyed 0x2035 slots.  PB2 arrays remain the most
            # reliable source for the layer count in both layouts.
            map_enabled_raw = get_param_array(parameter, 0x01, 'int', 1)
            mask_enabled_raw = get_param_array(parameter, 0x03, 'int', 1)
            # Composite stores its per-layer blend modes in PB2 array id 5.
            # Id 4 is not the blend array; reading it made every layer MIX.
            blend_codes_raw = get_param_array(parameter, 0x05, 'int', 0)
            opacities_raw = get_param_array(parameter, 0x08, 'float', 100.0)
            layer_count = max(
                len(ordered) // 2,
                len(map_enabled_raw),
                len(mask_enabled_raw),
                len(blend_codes_raw),
                len(opacities_raw),
            )
            slots = [None] * (layer_count * 2)
            for index, reference in enumerate(ordered[:len(slots)]):
                slots[index] = reference
            for index, reference in keyed.items():
                if isinstance(index, int) and 0 <= index < len(slots):
                    slots[index] = reference
            maps = slots[:layer_count]
            masks = slots[layer_count:]

            def padded(values, default):
                result = list(values[:layer_count])
                result.extend([default] * (layer_count - len(result)))
                return result

            map_enabled = padded(map_enabled_raw, 1)
            mask_enabled = padded(mask_enabled_raw, 1)
            blend_codes = padded(blend_codes_raw, 0)
            opacities = padded(opacities_raw, 100.0)
            graph.update({
                'type': 'composite',
                'layers': [{
                    'input': parse_texture_node(maps[index], role, cache, visiting),
                    'mask': (parse_texture_node(masks[index], 'mask', cache, visiting)
                             if masks[index] is not None and mask_enabled[index] else None),
                    'opacity': max(0.0, min(1.0, float(opacities[index]) / 100.0)),
                    'blend_code': int(blend_codes[index]),
                    'blend': COMPOSITE_BLEND_MODES.get(
                        int(blend_codes[index]), 'MIX'),
                    'enabled': bool(map_enabled[index]) and maps[index] is not None,
                } for index in range(layer_count)],
            })

        elif uid == FALLOFF_TEX:
            # Saved standard Falloff layout is
            # [values PB2, coords PB2, Output, node, Map1, Map2, Curve].
            map1 = refs[4] if len(refs) > 4 else None
            map2 = refs[5] if len(refs) > 5 else None
            map1_on = get_param_bool(parameter, 0x03, True)
            map2_on = get_param_bool(parameter, 0x07, True)
            color1_graph = {
                'type': 'color',
                'value': get_param_vector(
                    parameter, 0x00, (0.0, 0.0, 0.0)),
            }
            color2_graph = {
                'type': 'color',
                'value': get_param_vector(
                    parameter, 0x04, (1.0, 1.0, 1.0)),
            }
            map1_graph = (
                parse_texture_node(map1, role, cache, visiting)
                if map1 is not None and map1_on else None
            )
            map2_graph = (
                parse_texture_node(map2, role, cache, visiting)
                if map2 is not None and map2_on else None
            )
            map1_amount = get_param_float(parameter, 0x01, 100.0) / 100.0
            map2_amount = get_param_float(parameter, 0x05, 100.0) / 100.0
            mix_curves = get_curve_control_points(
                refs[6] if len(refs) > 6 else None)
            texture_output = refs[2] if len(refs) > 2 else None
            output_info = get_standard_texture_output(texture_output)
            graph.update({
                'type': 'falloff',
                # Keep the colors and maps as independent inputs.  MAX first
                # blends each map over its color by Map Amount, then applies
                # the angular Falloff between those two side results.
                'color1': color1_graph,
                'map1': map1_graph,
                'map1_amount': map1_amount,
                'map1_on': bool(map1_on and map1 is not None),
                'color2': color2_graph,
                'map2': map2_graph,
                'map2_amount': map2_amount,
                'map2_on': bool(map2_on and map2 is not None),
                'map_amounts_normalized': True,
                # Legacy aliases keep older graph consumers compatible.
                'a': map1_graph if map1_graph is not None else color1_graph,
                'b': map2_graph if map2_graph is not None else color2_graph,
                'amount_a': map1_amount,
                'amount_b': map2_amount,
                'ior': get_param_float(parameter, 0x0C, 1.6),
                'falloff_type': get_param_int(parameter, 0x08, 2),
                'falloff_direction': get_param_int(parameter, 0x09, 0),
                'ior_override': get_param_bool(parameter, 0x0B, True),
                'extrapolate': get_param_bool(parameter, 0x0D, False),
                'near_distance': get_param_float(parameter, 0x0E, 0.0),
                'far_distance': get_param_float(parameter, 0x0F, 100.0),
                'mix_curve_points': mix_curves[0] if mix_curves else (),
                # Falloff applies its StandardTextureOutput after the angular
                # blend, not separately to either side map.
                'texture_output_present': texture_output is not None,
                **output_info,
            })

        elif uid == VRAY_NORMAL_MAP or cls_name.casefold() == 'vraynormalmap':
            # VRayNormalMap PB2 stores the normal map and optional additional
            # bump map as its first two references. Its channel toggles and
            # strengths map directly to the existing native normal IR.
            inputs = get_references(parameter)
            normal_map = inputs[0] if inputs else None
            bump_map = inputs[1] if len(inputs) > 1 else None
            graph.update({
                'type': 'normal',
                'mode': 'normal',
                'input': parse_texture_node(
                    normal_map, 'normal', cache, visiting),
                'strength': get_param_float(parameter, 0x03, 1.0),
                'flip_red': get_param_bool(parameter, 0x07, False),
                'flip_green': get_param_bool(parameter, 0x08, False),
                'swap_red_green': get_param_bool(parameter, 0x09, False),
                'additional_bump': parse_texture_node(
                    bump_map, 'bump', cache, visiting),
                'additional_bump_enabled': (
                    bump_map is not None
                    and get_param_bool(parameter, 0x05, True)),
                'additional_bump_strength': get_param_float(
                    parameter, 0x06, 1.0),
                'additional_bump_distance': (
                    CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER),
                'vray_normal_map': True,
            })

        elif uid == VRAY_HDRI or cls_name.casefold() in {
                'vrayhdri', 'vraybitmap'}:
            # The legacy VRayHDRI and its VRayBitmap successor save their file
            # as asset metadata. get_bitmap() resolves that metadata without
            # requiring the renderer plug-in. Keep an empty, tagged Blender
            # Image Texture when the asset itself is unavailable.
            image_payload = {
                'type': 'image',
                'path': get_bitmap(chunk) or '',
                'role': role,
                'non_color': _texture_role(role) == 'data',
                'uv_channel': 1,
                'vray_bitmap': True,
            }
            randomizer_owner = _find_reference_class(
                chunk, {'vrayuvwrandomizer', 'vrayuvwrandomizeruvgen'}, 5)
            if randomizer_owner is None:
                graph.update(image_payload)
            else:
                image_graph = dict(graph)
                image_graph['id'] = graph['id'] + ':bitmap'
                image_graph.update(image_payload)
                original_id = graph['id']
                original_name = graph['name']
                graph.clear()
                graph.update({
                    'id': original_id,
                    'name': original_name,
                    'source_type': get_cls_name(
                        randomizer_owner).strip("'") or 'VRayUVWRandomizer',
                    'type': 'uvw_randomizer',
                    'input': image_graph,
                    **get_uvw_randomizer_settings(randomizer_owner),
                })

        elif uid == VRAY_COMP_TEX or cls_token == 'vraycomptex':
            # TexCompMax stores Source A/Source B as PB2 references 0/1 and
            # the comparison operator as integer id 2.  Do not use the
            # generic first-reference fallback here: doing so discarded
            # Source B, including its Bitmap alpha, and made textured
            # VRayLightMtl graphs collapse to a constant colour.
            inputs = get_references(parameter)
            keyed_inputs = get_reference(parameter)
            source_a = keyed_inputs.get(0)
            source_b = keyed_inputs.get(1)
            if source_a is None and inputs:
                source_a = inputs[0]
            if source_b is None and len(inputs) > 1:
                source_b = inputs[1]
            mix_amount = get_param_float(parameter, 0x03, 1.0)
            if not math.isfinite(mix_amount):
                mix_amount = 1.0
            if 1.0 < mix_amount <= 100.0:
                mix_amount /= 100.0
            graph.update({
                'type': 'vray_comp',
                'role': role,
                'a': (
                    parse_texture_node(source_a, role, cache, visiting)
                    if source_a is not None else {
                        'type': 'color',
                        'value': (0.0, 0.0, 0.0, 0.0),
                    }),
                'b': (
                    parse_texture_node(source_b, role, cache, visiting)
                    if source_b is not None else {
                        'type': 'color',
                        'value': (0.0, 0.0, 0.0, 0.0),
                    }),
                # Straight and premultiplied alpha operations use Source B's
                # alpha independently from its corrected RGB result.
                'b_alpha': (
                    parse_texture_node(source_b, 'alpha', cache, visiting)
                    if source_b is not None else 0.0),
                'operator': get_param_int(parameter, 0x02, 0),
                'mix_amount': max(0.0, min(1.0, mix_amount)),
            })

        elif uid == VRAY_COLOR or cls_name.casefold() == 'vraycolor':
            # VRayColor persists both its display-space swatch (PB2 id 5)
            # and the evaluated linear RGB channels (ids 0/1/2). Blender's
            # shader sockets are scene-linear, so using the evaluated channels
            # avoids applying the saved gamma a second time. ID 3 is V-Ray's
            # RGB multiplier and id 4 is the output alpha.
            linear = tuple(
                get_param_float(parameter, channel, 0.5)
                for channel in range(3)
            )
            multiplier = get_param_float(parameter, 0x03, 1.0)
            alpha = get_param_float(parameter, 0x04, 1.0)
            if not math.isfinite(multiplier):
                multiplier = 1.0
            if not math.isfinite(alpha):
                alpha = 1.0
            graph.update({
                'type': 'vray_color',
                'value': tuple(
                    component if math.isfinite(component) else 0.5
                    for component in linear
                ) + (max(0.0, min(1.0, alpha)),),
                'role': role,
                'rgb_multiplier': multiplier,
                'source_gamma': (
                    get_param_float(refs[1], 0x07, 1.0)
                    if len(refs) > 1 else 1.0),
            })

        elif uid == VRAY_DIRT or cls_name.casefold() == 'vraydirt':
            # V-Ray 6 saves the four texmap references at keys 0..3, while
            # older V-Ray scenes (including the 2019 plug-in) save the same
            # Radius/Occluded/Unoccluded/Glossiness slots at keys 4..7.  Read
            # both layouts without compacting the sparse keyed references.
            # The last slot used to be mistaken for a distribution map.
            inputs = get_references(parameter)
            keyed_inputs = get_reference(parameter)

            def dirt_map(modern_key, legacy_key):
                candidate = keyed_inputs.get(modern_key)
                if candidate is None:
                    candidate = keyed_inputs.get(legacy_key)
                return candidate

            radius_map = dirt_map(0, 4)
            occluded_map = dirt_map(1, 5)
            unoccluded_map = dirt_map(2, 6)
            if radius_map is None and inputs:
                radius_map = inputs[0]
            if occluded_map is None and len(inputs) > 1:
                occluded_map = inputs[1]
            if unoccluded_map is None and len(inputs) > 2:
                unoccluded_map = inputs[2]
            radius = max(0.0, get_param_float(parameter, 0x00, 10.0))
            radius_on = get_param_bool(parameter, 0x0A, True)
            occluded_on = get_param_bool(parameter, 0x0F, True)
            unoccluded_on = get_param_bool(parameter, 0x12, True)
            graph.update({
                'type': 'renderer_ao',
                'renderer': 'V-Ray',
                'name': get_chunk_display_name(chunk),
                'occluded': (
                    parse_texture_node(
                        occluded_map, role, cache, visiting)
                    if occluded_map is not None and occluded_on else {
                        'type': 'color',
                        'value': get_param_vector(
                            parameter, 0x0C, (0.0, 0.0, 0.0)),
                    }
                ),
                'unoccluded': (
                    parse_texture_node(
                        unoccluded_map, role, cache, visiting)
                    if unoccluded_map is not None and unoccluded_on else {
                        'type': 'color',
                        'value': get_param_vector(
                            parameter, 0x0D, (1.0, 1.0, 1.0)),
                    }
                ),
                # V-Ray persists Dirt radius in millimetres, independent of
                # MAX's displayed system-unit choice.
                'distance': radius * CURRENT_VRAY_DISTANCE_TO_BLENDER,
                'distance_map': (
                    parse_texture_node(
                        radius_map, 'data', cache, visiting)
                    if radius_map is not None and radius_on else None),
                'distance_map_multiplier': (
                    get_param_float(parameter, 0x14, 100.0) / 100.0),
                'occluded_multiplier': (
                    get_param_float(parameter, 0x10, 100.0) / 100.0
                    if occluded_map is not None and occluded_on else 1.0),
                'unoccluded_multiplier': (
                    get_param_float(parameter, 0x13, 100.0) / 100.0
                    if unoccluded_map is not None and unoccluded_on else 1.0),
                'samples': max(1, get_param_int(parameter, 0x02, 3)),
                'distribution': get_param_float(parameter, 0x01, 1.0),
                'falloff': get_param_float(parameter, 0x08, 0.0),
                'bias': get_param_vector(parameter, 0x15, (0.0, 0.0, 0.0)),
                'only_local': get_param_bool(parameter, 0x07, False),
                'double_sided': get_param_bool(parameter, 0x1F, False),
                # V-Ray 5 hid this control but older files still serialize it.
                'inside': get_param_bool(parameter, 0x0B, False),
                'ignore_self_occlusion': get_param_bool(
                    parameter, 0x2E, False),
                'affect_alpha': get_param_bool(
                    parameter, 0x16,
                    get_param_bool(parameter, 0x03, False)),
                'ignore_for_gi': get_param_bool(parameter, 0x06, True),
                'ignore_bump': get_param_bool(
                    parameter, 0x29,
                    get_param_bool(parameter, 0x05, False)),
                'ignore_invisible_objects': get_param_bool(
                    parameter, 0x17, False),
                'environment_occlusion': get_param_bool(
                    parameter, 0x19, False),
                'thin_mode': get_param_bool(parameter, 0x2A, False),
                'occlusion_mode': get_param_int(parameter, 0x18, 0),
                'screen_space_radius': get_param_bool(
                    parameter, 0x25, False),
                'vray_dirt': True,
            })

        elif uid == CORO_AO:
            inputs = get_references(parameter)
            keyed_inputs = get_reference(parameter)

            def corona_ao_reference(index):
                reference = keyed_inputs.get(index)
                if reference is None and index < len(inputs):
                    reference = inputs[index]
                return reference

            # CoronaAO's stable PB2 layout begins with Occluded Color,
            # Unoccluded Color, Quality/Samples and Max Distance.  The three
            # reference slots use the same Occluded, Unoccluded, Distance
            # order.  PB2 id 13 is the exclusion mode (despite its historical
            # MAXScript name ``occlusionFrom``); id 20 is Calculate From.
            occluded_map = corona_ao_reference(0)
            unoccluded_map = corona_ao_reference(1)
            distance_map = corona_ao_reference(2)
            occluded_on = get_param_bool(parameter, 0x10, True)
            unoccluded_on = get_param_bool(parameter, 0x11, True)
            distance_on = get_param_bool(parameter, 0x12, True)
            exclude_mode = get_param_int(parameter, 0x0D, 0)
            normal_mode = get_param_int(parameter, 0x14, 0)
            graph.update({
                'type': 'renderer_ao',
                'renderer': 'Corona',
                'name': get_chunk_display_name(chunk),
                'occluded': (
                    parse_texture_node(
                        occluded_map, role, cache, visiting)
                    if occluded_map is not None and occluded_on else {
                        'type': 'color',
                        'value': get_param_vector(
                            parameter, 0x00, (0.0, 0.0, 0.0)),
                    }),
                'unoccluded': (
                    parse_texture_node(
                        unoccluded_map, role, cache, visiting)
                    if unoccluded_map is not None and unoccluded_on else {
                        'type': 'color',
                        'value': get_param_vector(
                            parameter, 0x01, (1.0, 1.0, 1.0)),
                    }),
                'distance': max(
                    0.0, get_param_float(parameter, 0x03, 100.0)
                    * CURRENT_SOURCE_UNIT_TO_METERS),
                'distance_map': (
                    parse_texture_node(
                        distance_map, 'data', cache, visiting)
                    if distance_map is not None and distance_on else None),
                'samples': max(1, get_param_int(parameter, 0x02, 16)),
                # 0 Outside, 1 Inside, 2 Outside + Inside.  A value of 3 is
                # retained as a legacy Both value by older Corona scenes.
                'calculate_from': normal_mode,
                'exclude_mode': exclude_mode,
                'only_local': exclude_mode == 2,
                'ignore_self_occlusion': exclude_mode == 3,
                'include_mode': get_param_bool(parameter, 0x0F, False),
                'color_spread': get_param_float(parameter, 0x04, 0.0),
                'ray_directionality': get_param_float(
                    parameter, 0x05, 0.0),
                'direction_offset': get_param_vector(
                    parameter, 0x13, (0.0, 0.0, 0.0)),
                'legacy_color_spread': get_param_bool(
                    parameter, 0x15, False),
                'corona_ao': True,
            })

        elif cls_token in {'coronamultimap', 'vraymultisubtex'}:
            multi_parameter = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            maps = _texture_reference_slots(chunk)
            is_corona_multi = cls_token == 'coronamultimap'
            if is_corona_multi:
                requested_count = max(
                    len(maps), get_param_int(multi_parameter, 0x2BD, 0))
                colors = get_param_vector_array(
                    multi_parameter, 0x2BF, (0.5, 0.5, 0.5),
                    requested_count)
                frequencies = get_param_array(
                    multi_parameter, 0x2C3, 'float', 1.0,
                    requested_count)
                enabled = get_param_array(
                    multi_parameter, 0x2BB, 'int', 1,
                    requested_count)
                seed = get_param_int(multi_parameter, 0x2C1, 0)
                source_ids = list(range(1, requested_count + 1))
            else:
                # Current V-Ray stores dynamic MultiSubTex slots in PB2 TAB
                # parameters 105..110.  References omit constant/null slots,
                # while these arrays retain their original count and IDs.
                source_ids = get_param_array(
                    multi_parameter, 0x6A, 'int', 0)
                colors = get_param_vector_array(
                    multi_parameter, 0x6B, (0.5, 0.5, 0.5))
                enabled = get_param_array(
                    multi_parameter, 0x6D, 'int', 1)
                frequencies = get_param_array(
                    multi_parameter, 0x6E, 'float', 1.0)
                requested_count = max(
                    len(maps), len(source_ids), len(colors),
                    len(enabled), len(frequencies))
                if not colors and requested_count:
                    colors = [(0.5, 0.5, 0.5)] * requested_count
                if not enabled and requested_count:
                    enabled = [1] * requested_count
                if not frequencies and requested_count:
                    frequencies = [1.0] * requested_count
                if not source_ids and requested_count:
                    source_ids = list(range(1, requested_count + 1))
                seed = get_param_int(multi_parameter, 0x71, 12345)
            # Reference arrays omit null slots.  Retain every saved texture;
            # constant Corona entries are appended from the colour array.
            items = []
            for index, texture in enumerate(maps):
                items.append({
                    'input': parse_texture_node(
                        texture, role, cache, visiting),
                    'weight': (
                        frequencies[index]
                        if index < len(frequencies) else 1.0),
                    'enabled': bool(
                        enabled[index] if index < len(enabled) else True),
                    'source_id': (
                        source_ids[index]
                        if index < len(source_ids) else index + 1),
                })
            for index in range(len(maps), requested_count):
                items.append({
                    'input': {
                        'type': 'color',
                        'value': colors[index]
                        if index < len(colors)
                        else (0.5, 0.5, 0.5),
                    },
                    'weight': frequencies[index]
                    if index < len(frequencies) else 1.0,
                    'enabled': bool(
                        enabled[index] if index < len(enabled) else True),
                    'source_id': (
                        source_ids[index]
                        if index < len(source_ids) else index + 1),
                })
            graph.update({
                'type': 'multi_map',
                'items': items,
                'seed': seed,
                'mode': 'object_random',
                'renderer': 'Corona' if is_corona_multi else 'V-Ray',
            })

        elif cls_token in {
                'coronamappingrandomizer', 'coronauvwrandomizer',
                'vrayuvwrandomizer', 'vrayuvwrandomizeruvgen'}:
            maps = _texture_reference_candidates(chunk)
            source = maps[0] if maps else None
            graph.update({
                'type': 'uvw_randomizer',
                'input': parse_texture_node(
                    source, role, cache, visiting),
                **get_uvw_randomizer_settings(chunk, cls_token),
            })

        elif uid == CORO_TRIPLANAR or cls_token in {
                'coronatriplanar', 'vraytriplanartex'}:
            tri_parameter = next((
                item for item in refs
                if _texture_class_token(get_cls_name(item).strip("'"))
                in {'paramblock', 'paramblock2'}), parameter)
            maps = _texture_reference_slots(chunk)
            is_corona_tri = cls_token != 'vraytriplanartex'
            x_map = maps[0] if maps else None
            y_map = maps[1] if len(maps) > 1 else None
            z_map = maps[2] if len(maps) > 2 else None
            if is_corona_tri:
                only_x = get_param_bool(tri_parameter, 0x65, True)
                blend = get_param_float(tri_parameter, 0x69, 0.5)
                size = get_param_float(
                    tri_parameter, 0x6D, 100.0)
                offset = get_param_vector(
                    tri_parameter, 0x6E, (0.0, 0.0, 0.0))
                rotation = tuple(math.degrees(value) for value in
                    get_param_vector(
                        tri_parameter, 0x6F, (0.0, 0.0, 0.0)))
                space = get_param_int(tri_parameter, 0x6C, 0)
                colors = (
                    get_param_vector(tri_parameter, 0x71, (1.0, 0.0, 0.0)),
                    get_param_vector(tri_parameter, 0x72, (0.0, 1.0, 0.0)),
                    get_param_vector(tri_parameter, 0x73, (0.0, 0.0, 1.0)),
                )
                enabled = (
                    get_param_bool(tri_parameter, 0x74, True),
                    get_param_bool(tri_parameter, 0x75, True),
                    get_param_bool(tri_parameter, 0x76, True),
                )
            else:
                only_x = get_param_int(tri_parameter, 0x0A, 0) == 0
                blend = get_param_float(tri_parameter, 0x02, 0.1)
                size = get_param_float(tri_parameter, 0x0F, 1.0)
                offset = get_param_vector(
                    tri_parameter, 0x03, (0.0, 0.0, 0.0))
                rotation = get_param_vector(
                    tri_parameter, 0x04, (0.0, 0.0, 0.0))
                space = get_param_int(tri_parameter, 0x05, 0)
                colors = ((0.5, 0.5, 0.5),) * 3
                enabled = (True, True, True)
            axis_maps = (x_map, y_map, z_map)
            axis_graphs = []
            for index, axis_map in enumerate(axis_maps):
                axis_graphs.append(
                    parse_texture_node(
                        axis_map, role, cache, visiting)
                    if axis_map is not None and enabled[index]
                    else {'type': 'color', 'value': colors[index]})
            texture_size = max(
                abs(float(size)) * CURRENT_TEXTURE_UNIT_TO_BLENDER,
                1.0e-9)
            offset_scaled = tuple(
                float(value) * CURRENT_TEXTURE_UNIT_TO_BLENDER
                for value in offset)
            graph.update({
                'type': 'triplanar',
                'input': axis_graphs[0],
                'x': axis_graphs[0],
                'y': axis_graphs[1] if not only_x else axis_graphs[0],
                'z': axis_graphs[2] if not only_x else axis_graphs[0],
                'only_x': only_x,
                'blend': blend,
                'texture_size': texture_size,
                'offset': offset_scaled,
                'rotation': rotation,
                'coordinates': 'World' if space == 1 else 'Object',
                'renderer': 'Corona' if is_corona_tri else 'V-Ray',
            })

        elif uid == CORO_WIRE:
            graph.update({'type': 'wire'})

        else:
            generated_path = CURRENT_GENERATED_PROCEDURAL_MAPS.get((
                cls_name.strip().casefold(),
                str(graph.get('name', '')).strip().casefold(),
            ))
            if generated_path is not None:
                graph.update({
                    'type': 'image',
                    'path': str(generated_path),
                    'role': role,
                    'non_color': _texture_role(role) == 'data',
                    'uv_channel': 1,
                    'program_generated': True,
                    'source_resolution': CURRENT_PROCEDURAL_RESOLUTION,
                })
            else:
                candidates = _texture_reference_candidates(chunk)
                source = candidates[0] if candidates else None
                graph.update({
                    'type': 'unknown',
                    'input': parse_texture_node(
                        source, role, cache, visiting),
                    'fallback': (0.8, 0.8, 0.8, 1.0),
                })
    except Exception as exc:
        graph.update({
            'type': 'unknown',
            'reason': str(exc),
            'fallback': (1.0, 0.0, 1.0, 1.0),
        })
        print("\tTextureGraph '%s' Error: %s" % (cls_name, exc))
    finally:
        visiting.discard(key)
    return graph


def get_material_name(reference):
    mtlname = ""
    name_chunk = reference.get_first(0x100)
    if name_chunk:
        name_data = getattr(name_chunk, 'data', b'')
        if isinstance(name_data, memoryview):
            name_data = name_data.tobytes()
        if not isinstance(name_data, (bytes, bytearray)):
            return mtlname
        split_data = name_data.split(b'@')
        if len(split_data) >= 2:
            splitname = b''.join(split_data[1].split(b'\x00'))
            mtlname = splitname.decode("UTF-8", "ignore")
    return mtlname


def get_rgb(colors, idx):
    prop = get_property(colors, idx)
    if (prop is not None):
        siz = len(prop.data) - 16
        rgb, offset = get_floats(prop.data, siz, 3)
        return (rgb[0], rgb[1], rgb[2])
    return None


def get_color(colors, idx):
    prop = get_property(colors, idx)
    if (prop is not None):
        siz = len(prop.data) - 12
        col, offset = get_floats(prop.data, siz, 3)
        return (col[0], col[1], col[2])
    return None


def _max_swatch_to_scene_linear(color):
    """Decode a legacy Standard material swatch for Blender colour sockets.

    StandardMtl persists its colour-picker RGB numbers in the display/sRGB
    domain. Blender stores node and material colours in scene-linear space and
    applies sRGB only when drawing the picker. Passing the saved numbers
    through unchanged therefore performs the display transform twice (for
    example MAX ``C2D8BA`` appeared as Blender ``E2EDDE``).

    Renderer materials and texmaps use a different contract and deliberately
    do not call this helper.
    """

    if color is None:
        return None

    def decode(component):
        value = float(component)
        if value <= 0.04045:
            return value / 12.92
        return ((value + 0.055) / 1.055) ** 2.4

    return tuple(decode(component) for component in tuple(color)[:3])


def _renderer_material_swatch_scene_color(color):
    """Return a V-Ray/Corona material picker's saved *Scene* RGB values.

    MAX's renderer material pickers expose separate Scene and Display values.
    Their ParamBlocks persist the normalized Scene/rendering-space values;
    the hexadecimal field shown by the picker is the display transform of
    those values. Blender shader sockets also consume scene-linear values, so
    applying the StandardMtl sRGB decoder here would darken the colour twice.
    """

    if color is None:
        return None
    return tuple(float(component) for component in tuple(color)[:3])


def get_value(value, idx):
    prop = get_property(value, idx)
    if (prop is not None):
        siz = len(prop.data) - 4
        val, offset = get_float(prop.data, siz)
        return val
    return None


def get_parameter(values, fmt):
    if (fmt == 0x1):
        siz = len(values.data) - 12
        para, offset = get_floats(values.data, siz, 3)
    else:
        siz = len(values.data) - 4
        para, offset = get_float(values.data, siz)
    return para


def _native_color_map_graph(source, role='base_color'):
    """Return direct IR for a native ColorMap, leaving other legacy maps alone."""

    if source is None:
        return None
    if (get_guid(source) != COLOR_MAP
            and _texture_class_token(
                get_cls_name(source).strip("'")) != 'colormap'):
        return None
    return parse_texture_node(source, role)


def _material_static_base_color(material, default=None):
    """Evaluate a constant base graph for Blender's display-colour swatch."""

    if material is None:
        return default
    graph = material.get('graphs', {}).get('base_color')
    color = evaluate_static_color(graph)
    return tuple(color[:3]) if color is not None else default


def get_standard_material(refs):
    material = None
    try:
        if (len(refs) > 2):
            texmap = refs[1]
            colors = refs[2]
            material = Material()
            parameter = get_references(colors)[0]
            texture_refs = get_reference(texmap)
            base_source = texture_refs.get(3)
            bitmap = get_bitmap(base_source)
            glossmap = get_bitmap(texture_refs.get(7))
            transmap = get_bitmap(texture_refs.get(13))
            normalmap = get_bitmap(texture_refs.get(17))
            # MAX Standard/Blinn stores these three neighbouring scalars in
            # the animated colour ParameterBlock, not in refs[4]:
            #   0x09 = Specular Level, 0x0A = Glossiness, 0x0B = Soften.
            # ``adjust_material`` expects ``glossines`` to be the Principled
            # specular level and ``shinines`` to be MAX glossiness.  Reading
            # 0x0B as glossiness made every Standard material use Soften for
            # roughness, while refs[4]/0x02 supplied an unrelated 0.5 value as
            # the reflection level.
            specular_level = get_value(parameter, 0x09)
            glossiness = get_value(parameter, 0x0A)
            soften = get_value(parameter, 0x0B)
            if specular_level is None:
                specular_level = 0.0
            if glossiness is None:
                glossiness = 0.1
            if soften is None:
                soften = 0.0
            material.set('max_material_type', 'STANDARD')
            material.set(
                'ambient',
                _max_swatch_to_scene_linear(get_color(parameter, 0x00)))
            material.set(
                'diffuse',
                _max_swatch_to_scene_linear(get_color(parameter, 0x01)))
            material.set(
                'specular',
                _max_swatch_to_scene_linear(get_color(parameter, 0x02)))
            material.set('shinines', glossiness)
            material.set('glossines', specular_level)
            material.set('standard_specular_level', specular_level)
            material.set('standard_glossiness', glossiness)
            material.set('standard_soften', soften)
            # Standard's default shader in this file family is Blinn.
            material.set('vray_brdf_type', 1)
            # A MAX Standard material has a direct Blinn highlight but does
            # not trace reflection rays unless a dedicated reflection map is
            # authored.  These flags keep the native V-Ray approximation in
            # that non-Fresnel, highlight-only domain.
            material.set('vray_reflection_fresnel', False)
            material.set('vray_glossy_fresnel', False)
            material.set('vray_trace_reflections', False)
            material.set(
                'emissive',
                _max_swatch_to_scene_linear(get_color(parameter, 0x08)))
            parablock = refs[4]  # ParameterBlock2
            material.set('metallic', get_value(parablock, 0x05))
            material.set('refraction', get_value(parablock, 0x06))
            material.set('opacity', get_value(parablock, 0x01))
            base_graph = _native_color_map_graph(base_source, 'base_color')
            if base_graph is not None:
                material.set('graphs', {'base_color': base_graph})
            if (bitmap is not None):
                material.set('bitmap', _max_path_name(bitmap))
            if (glossmap is not None):
                material.set('glossmap', _max_path_name(glossmap))
            if (transmap is not None):
                material.set('transmap', _max_path_name(transmap))
            if (normalmap is not None):
                material.set('normalmap', _max_path_name(normalmap))
    except Exception as exc:
        print("\t'StandardMtl' Error:", exc)
    return material


def get_standard_surface(arnold):
    material = None
    try:
        if (len(arnold) >= 2):
            shader = arnold[1]
            material = Material()
            shadertree = get_references(shader)
            for shade in shadertree:
                socket_name = next(
                    (sk.data.decode("UTF-16", "ignore") for sk in shade.children if sk.types == 1), None)
                if socket_name == "base_color":
                    socket_color = next(
                        (get_parameter(sk, 1) for sk in shade.children if sk.types == 3), (0.0, 0.0, 0.0))
                    material.set('diffuse', socket_color)
                elif socket_name == "specular_color":
                    socket_color = next(
                        (get_parameter(sk, 1) for sk in shade.children if sk.types == 3), (0.0, 0.0, 0.0))
                    material.set("specular", socket_color)
                elif socket_name == "emission_color":
                    socket_color = next(
                        (get_parameter(sk, 1) for sk in shade.children if sk.types == 3), (0.0, 0.0, 0.0))
                    material.set("emissive", socket_color)
                elif socket_name == "diffuse_roughness":
                    socket_value = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("shinines", socket_value)
                elif socket_name == "specular":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("glossines", socket_color)
                elif socket_name == "metalness":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("metallic", socket_color)
                elif socket_name == "opacity":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("opacity", socket_color)
                elif socket_name == "specular_IOR":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 1.45)
                    material.set("refraction", socket_color)
                elif socket_name == "base_color.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        bitmap = get_texmap(mtldata[0])
                        if bitmap:
                            material.set('bitmap', _max_path_name(bitmap))
                elif socket_name == "specular_color.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        specmap = get_texmap(mtldata[0])
                        if specmap:
                            material.set('glossmap', _max_path_name(specmap))
                elif socket_name == "diffuse_roughness.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        shinmap = get_texmap(mtldata[0])
                        if shinmap:
                            material.set('shinmap', _max_path_name(shinmap))
                elif socket_name == "opacity.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        opacmap = get_texmap(mtldata[0])
                        if opacmap:
                            material.set('transmap', _max_path_name(opacmap))
                elif socket_name == "normal.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        normalmap = get_texmap(mtldata[0])
                        if normalmap:
                            material.set('normalmap', _max_path_name(normalmap))
    except Exception as exc:
        print("\t'StandardSurface' Error:", exc)
    return material


def get_physical_material(phys):
    material = None
    try:
        colors = phys[0]
        material = Material()
        textures = get_reference(colors)
        base_source = textures.get(1)
        bitmap = get_bitmap(base_source)
        glossmap = get_bitmap(textures.get(2))
        shinmap = get_bitmap(textures.get(4))
        normalmap = get_bitmap(textures.get(21))
        transmap = get_bitmap(textures.get(24))
        material.set('diffuse', get_rgb(colors, 0x02))
        material.set('metallic', get_value(colors, 0x05))
        material.set('shinines', 1.0 - get_value(colors, 0x03))
        material.set('glossines', 1.0 - get_value(colors, 0x04))
        material.set('opacity', 1.0 - get_value(colors, 0x06))
        material.set('specular', get_rgb(colors, 0x0A))
        material.set('emissive', get_rgb(colors, 0x1F))
        base_graph = _native_color_map_graph(base_source, 'base_color')
        if base_graph is not None:
            material.set('graphs', {'base_color': base_graph})
        if (bitmap is not None):
            material.set('bitmap', _max_path_name(bitmap))
        if (glossmap is not None):
            material.set('glossmap', _max_path_name(glossmap))
        if (shinmap is not None):
            material.set('shinmap', _max_path_name(shinmap))
        if (transmap is not None):
            material.set('transmap', _max_path_name(transmap))
        if (normalmap is not None):
            material.set('normalmap', _max_path_name(normalmap))
    except Exception as exc:
        print("\t'PhysicalMtl' Error:", exc)
    return material


def get_raytrace_material(rays):
    material = None
    try:
        if (len(rays) >= 2):
            colors = rays[0]
            texmap = rays[2]
            values = rays[5]
            material = Material()
            parameter = get_references(texmap)[0]
            attributes = get_references(parameter)[0]
            properties = get_references(attributes)
            for color in colors.children:
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 0:
                    material.set('ambient', color.get_first(0x102).data)
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 3:
                    material.set('diffuse', color.get_first(0x102).data)
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 7:
                    material.set('emissive', color.get_first(0x102).data)
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 14:
                    material.set('specular', color.get_first(0x102).data)
            material.set('shinines', get_value(values, 0x01))
            material.set('metallic', get_value(values, 0x02))
            material.set('glossines', get_value(values, 0x03))
            material.set('opacity', 1.0 - get_value(values, 0x04))
    except Exception as exc:
        print("\t'RaytraceMtl' Error:", exc)
    return material


def _vray_material_controls(vray):
    """Decode VRayMtl controls from their separate saved ParamBlock2 blocks."""

    parameter = vray.get(1)
    brdf = vray.get(2)
    options = vray.get(3)
    return {
        'reflection_fresnel': get_param_bool(
            parameter, VRAY_REFLECTION_FRESNEL_PARAMETER_ID, True),
        'reflection_ior_locked': get_param_bool(
            parameter, VRAY_REFLECTION_IOR_LOCK_PARAMETER_ID, True),
        'hilight_glossiness': _renderer_unit_value(
            get_param_float(
                parameter,
                VRAY_HILIGHT_GLOSSINESS_PARAMETER_ID,
                get_param_float(parameter, 0x03, 0.6)),
            0.6),
        'hilight_glossiness_locked': get_param_bool(
            parameter, VRAY_HILIGHT_GLOSSINESS_LOCK_PARAMETER_ID, True),
        'brdf_type': get_param_int(
            brdf, VRAY_BRDF_TYPE_PARAMETER_ID, 4),
        'trace_reflections': get_param_bool(
            options, VRAY_TRACE_REFLECTIONS_PARAMETER_ID, True),
        'glossy_fresnel': get_param_bool(
            options, VRAY_GLOSSY_FRESNEL_PARAMETER_ID, True),
        'opacity_mode': get_param_int(
            options, VRAY_OPACITY_MODE_PARAMETER_ID, 2),
    }


def _vray_blender_roughness(value, use_roughness, brdf_type):
    """Convert a saved V-Ray lobe width to Blender's GGX roughness."""

    source = _renderer_unit_value(value, 0.6)
    roughness = source if use_roughness else 1.0 - source
    # Principled exposes GGX only.  V-Ray's older Phong, Blinn and Ward lobes
    # have a much tighter highlight than GGX at the same numeric control.  A
    # perceptual square-root remap avoids the overly mirror-like result while
    # preserving both endpoints.  Native V-Ray GGX remains a direct inverse.
    if int(brdf_type) in {0, 1, 2}:
        roughness = math.sqrt(roughness)
    return max(0.0, min(1.0, roughness))


def _vray_material_metalness(parameter):
    """Read VRayMtl metalness without confusing legacy translucency data."""

    # Current VRayMtl files serialize ``reflection_metalness`` as float PB2
    # parameter 0x5B.  Parameter 0x19 is a translucency-era integer in older
    # files, although some intermediate V-Ray builds used a floating-point
    # value there.  Prefer the authoritative modern slot and retain the old
    # float-only fallback for compatibility.
    for parameter_id in (
            VRAY_METALNESS_PARAMETER_ID,
            VRAY_LEGACY_METALNESS_PARAMETER_ID):
        prop = get_property(parameter, parameter_id)
        data = getattr(prop, 'data', b'')
        if (not isinstance(data, (bytes, bytearray))
                or len(data) < 6
                or i32(data, 2) != 0):
            continue
        return _renderer_unit_value(
            get_param_float(parameter, parameter_id, 0.0), 0.0)
    return 0.0


def get_vray_material(vray):
    material = Material()
    try:
        material.set('max_material_type', 'VRAY')
        parameter = vray.get(1)
        controls = _vray_material_controls(vray)
        map_amounts = vray.get(VRAY_MAP_AMOUNTS_REFERENCE_KEY)
        base_map = vray.get(7)
        reflection_map = vray.get(8)
        refraction_map = vray.get(9)
        bump_map = vray.get(10)
        gloss_map = vray.get(11)
        refraction_gloss_map = vray.get(12)
        displacement_map = vray.get(13)
        opacity_map = vray.get(19)
        self_illumination_map = vray.get(
            VRAY_SELF_ILLUMINATION_REFERENCE_KEY)
        bitmap = get_bitmap(base_map)
        shinmap = get_bitmap(reflection_map)
        glossmap = get_bitmap(gloss_map)
        transmap = get_bitmap(opacity_map)
        normal = get_references(bump_map)
        diffuse = _renderer_material_swatch_scene_color(
            get_color(parameter, 0x01)) or (0.8, 0.8, 0.8)
        reflection = _renderer_material_swatch_scene_color(
            get_color(parameter, 0x02)) or (1.0, 1.0, 1.0)
        refraction = _renderer_material_swatch_scene_color(
            get_color(parameter, 0x05)) or (0.0, 0.0, 0.0)
        fog_color = _renderer_material_swatch_scene_color(
            get_color(parameter, 0x17)) or (1.0, 1.0, 1.0)
        fog_multiplier = max(
            0.0, get_param_float(parameter, 0x18, 0.0))
        # VRayMtl exposes opacity as a texture slot; it has no independent
        # constant opacity colour.  PB2 0x25 is the *translucency colour* and
        # PB2 0x1D is the translucency enable flag.  Treating those as opacity
        # made ordinary opaque materials with black translucency import with
        # Alpha 0.  The untextured opacity base is white; an authored opacity
        # map below supplies the actual varying value.
        opacity_color = (1.0, 1.0, 1.0)
        # Current VRayMtl stores Self-Illumination in PB2 0x51.  Older files
        # used the legacy 0x33 colour slot, so retain that only as a fallback.
        # The texture itself is a separate reference (slot 24) and may be
        # active even when the constant swatch is black.
        emissive = _renderer_material_swatch_scene_color(get_color(
            parameter, VRAY_SELF_ILLUMINATION_COLOR_PARAMETER_ID))
        if emissive is None:
            emissive = _renderer_material_swatch_scene_color(
                get_color(parameter, 0x33))
        if emissive is None:
            emissive = (0.0, 0.0, 0.0)
        emission_strength = max(0.0, get_param_float(
            parameter, VRAY_SELF_ILLUMINATION_MULTIPLIER_PARAMETER_ID, 1.0))
        self_illumination_gi = get_param_bool(
            parameter, VRAY_SELF_ILLUMINATION_GI_PARAMETER_ID, True)
        compensate_camera_exposure = get_param_bool(
            parameter, VRAY_COMPENSATE_CAMERA_EXPOSURE_PARAMETER_ID, False)
        source_diffuse = tuple(diffuse[:3])
        reflection_glossiness = _renderer_unit_value(
            get_value(parameter, 0x03), 0.6)
        refraction_glossiness = _renderer_unit_value(
            get_value(parameter, 0x06), 1.0)
        use_roughness = get_param_bool(
            parameter, VRAY_USE_ROUGHNESS_PARAMETER_ID, False)
        transmission = _renderer_color_level(refraction, 1.0)
        is_refractive = transmission > 1.0e-6 or refraction_map is not None
        refraction_ior = max(
            1.0, get_param_float(parameter, 0x09, 1.52))
        saved_reflection_ior = max(
            1.0, get_param_float(
                parameter, VRAY_REFLECTION_IOR_PARAMETER_ID,
                refraction_ior))
        reflection_ior = (
            refraction_ior if controls['reflection_ior_locked']
            else saved_reflection_ior)
        source_metallic = _vray_material_metalness(parameter)
        metallic = source_metallic
        reflection_fresnel = controls['reflection_fresnel']
        trace_reflections = controls['trace_reflections']
        brdf_type = controls['brdf_type']
        # VRayMtl stores its texture-map multipliers in a separate ParamBlock2.
        # Entry 203 is texmap_bump_multiplier.  PB1 entry 0x1A is a renderer
        # limit/default (commonly the constant 1000), so reading it made almost
        # every imported V-Ray material use Strength 1.0 regardless of the
        # value saved in MAX.  Retain PB1 only as a compatibility fallback for
        # very old files which do not contain the map-amount block.
        if _get_param_scalar_data(
                map_amounts, VRAY_BUMP_MULTIPLIER_PARAMETER_ID) is not None:
            raw_bump_strength = get_param_float(
                map_amounts, VRAY_BUMP_MULTIPLIER_PARAMETER_ID, 30.0)
        else:
            raw_bump_strength = get_param_float(parameter, 0x1A, 30.0)
        # This map-rollout value is percentage-like: 100 is full strength,
        # while V-Ray merely allows the UI value to be overdriven up to 1000.
        # Treating that upper limit as the divisor made ordinary values such
        # as 7.35 ten times too faint in Blender.
        height_bump_strength = normalize_renderer_bump_strength(
            raw_bump_strength,
            VRAY_BUMP_MULTIPLIER_DIVISOR,
            default=30.0,
        )

        bump_graph = parse_texture_node(bump_map, 'bump')
        bump_contains_vray_comp = _texture_graph_contains_kind(
            bump_graph, 'vray_comp')
        # A TexCompMax remains an ordinary texture evaluator in V-Ray's bump
        # socket even when one of its children happens to be TexNormalBump.
        # Treating that complete graph as a pure tangent normal both replaced
        # TexCompMax with the Cycles lowering in the native graph and used the
        # /1000 normal domain for BRDF bump distance.  Only a graph whose
        # *result* is a tangent normal may take that path; CompTex output stays
        # in V-Ray's height/bump domain and is preserved verbatim below.
        tangent_normal_only = (
            graph_has_tangent_normal(bump_graph)
            and not graph_has_height_normal(bump_graph)
            and not bump_contains_vray_comp)
        tangent_normal_divisor = (
            vray_tangent_normal_multiplier_divisor(
                _max_source_dll_names())
            if tangent_normal_only else
            VRAY_LEGACY_TANGENT_NORMAL_MULTIPLIER_DIVISOR)
        tangent_bump_strength = normalize_renderer_bump_strength(
            raw_bump_strength,
            tangent_normal_divisor,
            default=30.0)
        bump_strength = (
            tangent_bump_strength
            if tangent_normal_only else height_bump_strength)
        # VRayMtl's Bump multiplier is a renderer percentage, not a length in
        # the MAX scene's system units.  Calibrate its Cycles/Eevee height to
        # V-Ray's millimetre distance domain.  Using CURRENT_BUMP_DISTANCE
        # made centimetre scenes ten times too strong (for example Freeman
        # 0.55 became 0.0055 m instead of 0.00055 m).
        converted_bump_graph = _as_bump_graph(
            bump_graph,
            height_bump_strength,
            distance=CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER,
            tangent_strength=tangent_bump_strength)
        displacement_graph = parse_texture_node(
            displacement_map, 'displacement')
        displacement_amount = 1.0
        displacement_enabled = displacement_graph is not None
        if map_amounts is not None:
            displacement_enabled = get_param_bool(
                map_amounts,
                VRAY_DISPLACEMENT_MAP_AMOUNT_PARAMETER_ID - 50,
                displacement_enabled)
            displacement_amount = get_param_float(
                map_amounts,
                VRAY_DISPLACEMENT_MAP_AMOUNT_PARAMETER_ID,
                100.0) / 100.0
        if not displacement_enabled or abs(displacement_amount) <= 1.0e-9:
            displacement_graph = None
        material.set(
            'displacement_scale',
            float(displacement_amount) * CURRENT_BUMP_DISTANCE)
        material.set('displacement_midlevel', 0.5)

        # Keep the native V-Ray values independently from the Principled
        # compatibility values below.  When Blender's active engine is V-Ray,
        # vray_integration builds BRDFVRayMtl directly from these fields and
        # must not inherit GGX/perceptual conversions intended for Eevee and
        # Cycles.
        material.set('vray_source_diffuse', source_diffuse)
        material.set('vray_source_metalness', source_metallic)
        material.set('vray_reflection_color', tuple(reflection[:3]))
        material.set('vray_refraction_color', tuple(refraction[:3]))
        material.set('vray_fog_color', tuple(fog_color[:3]))
        material.set('vray_fog_multiplier', fog_multiplier)
        material.set(
            'vray_fog_depth',
            1.0 / fog_multiplier if fog_multiplier > 1.0e-9 else 0.0)
        material.set('vray_opacity_color', tuple(opacity_color[:3]))
        material.set(
            'vray_reflection_glossiness', reflection_glossiness)
        material.set(
            'vray_hilight_glossiness', controls['hilight_glossiness'])
        material.set(
            'vray_hilight_glossiness_locked',
            controls['hilight_glossiness_locked'])
        material.set(
            'vray_refraction_glossiness', refraction_glossiness)
        material.set('vray_reflection_ior', reflection_ior)
        material.set('vray_refraction_ior', refraction_ior)
        material.set('vray_raw_bump_multiplier', raw_bump_strength)
        material.set('vray_bump_multiplier', bump_strength)
        material.set('vray_bump_is_tangent_normal', tangent_normal_only)
        material.set(
            'vray_tangent_normal_multiplier_divisor',
            tangent_normal_divisor)
        material.set('vray_bump_contains_comptex', bump_contains_vray_comp)
        material.set('vray_is_refractive', is_refractive)
        material.set('vray_opacity_mode', controls['opacity_mode'])
        material.set('vray_self_illumination_gi', self_illumination_gi)
        material.set(
            'vray_compensate_camera_exposure', compensate_camera_exposure)

        emission_graph = _vray_map_amount_graph(
            map_amounts,
            parse_texture_node(self_illumination_map, 'emission'),
            emissive,
            VRAY_SELF_ILLUMINATION_MAP_AMOUNT_PARAMETER_ID,
            'VRayMtl Self Illumination Map Influence')

        native_graphs = {
            'diffuse': _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(base_map, 'base_color'),
                source_diffuse,
                VRAY_DIFFUSE_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Diffuse Map Influence'),
            'reflect': _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(reflection_map, 'specular_color'),
                reflection,
                VRAY_REFLECTION_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Reflection Map Influence'),
            'reflect_glossiness': _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(gloss_map, 'roughness'),
                reflection_glossiness,
                VRAY_REFLECTION_GLOSS_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Reflection Glossiness Map Influence'),
            'refract': parse_texture_node(
                refraction_map, 'transmission'),
            'refract_glossiness': parse_texture_node(
                refraction_gloss_map, 'roughness'),
            'opacity_color': _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(opacity_map, 'opacity'),
                opacity_color,
                VRAY_OPACITY_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Opacity Map Influence'),
            'emission': emission_graph,
            # A tangent-space VRayNormalMap carries its unitless material
            # amount on TexNormalBump.normal_map_mult. Height maps retain the
            # raw graph because their amount belongs to BRDF bump Distance.
            'bump_map': (
                converted_bump_graph if tangent_normal_only else bump_graph),
        }
        material.set(
            'vray_graphs',
            {name: graph for name, graph in native_graphs.items()
             if graph is not None},
        )

        # Older VRayMtl versions do not expose a dedicated metalness value.
        # Infer their conductor preset only from maps which are actually
        # enabled after the Maps-rollout switches and percentages are applied.
        # A diffuse-mapped wood/fabric material with Fresnel disabled and a
        # subtle reflection map is still a dielectric, not a metal.
        diffuse_map_active = native_graphs.get('diffuse') is not None
        reflection_map_active = native_graphs.get('reflect') is not None
        inferred_conductor = vray_principled_infer_legacy_conductor(
            reflection,
            has_reflection_map=reflection_map_active,
            has_diffuse_map=diffuse_map_active,
            is_refractive=is_refractive,
            trace_reflections=trace_reflections,
            metalness=metallic,
            reflection_fresnel=reflection_fresnel,
            reflection_ior=reflection_ior,
        )
        if inferred_conductor:
            metallic = 1.0
            # With an active mapped reflection lobe there is no representative
            # static colour to copy.  Otherwise its constant is the legacy
            # conductor tint.
            if not reflection_map_active:
                diffuse = reflection

        # V-Ray's diffuse and refraction lobes are independent.  Preserve the
        # authored diffuse colour whenever refraction is partial or mapped;
        # only a constant, fully refractive material needs a neutral
        # Principled transmission tint.
        diffuse = vray_principled_base_color(
            diffuse, transmission, refraction_map is not None)
        diffuse_graph = _vray_map_amount_graph(
            map_amounts,
            parse_texture_node(base_map, 'base_color'),
            diffuse,
            VRAY_DIFFUSE_MAP_AMOUNT_PARAMETER_ID,
            'VRayMtl Diffuse Map Influence')
        reflection_graph = _vray_map_amount_graph(
            map_amounts,
            parse_texture_node(reflection_map, 'base_color'),
            reflection,
            VRAY_REFLECTION_MAP_AMOUNT_PARAMETER_ID,
            'VRayMtl Reflection Map Influence')
        use_legacy_reflection_tint = (
            (inferred_conductor and reflection_graph is not None)
            or vray_principled_metal_uses_reflection(
                diffuse,
                reflection,
                has_diffuse_map=diffuse_graph is not None,
            )
        )
        principled_base_color = vray_principled_metal_base_color(
            diffuse,
            reflection,
            metallic,
            has_diffuse_map=diffuse_graph is not None,
        )
        material.set('diffuse', principled_base_color)
        # V-Ray's ``Trace reflections`` switch disables traced reflection rays
        # but deliberately keeps direct specular highlights.  Principled has no
        # equivalent per-material split between direct highlights and traced
        # reflections, so clearing Specular made the source visibly too dark.
        # Preserve the reflection colour/map as the closest visual match and
        # retain the exact switch below as metadata for future render backends.
        material.set('specular', reflection)
        reflection_roughness = _vray_blender_roughness(
            reflection_glossiness, use_roughness, brdf_type)
        refraction_roughness = _vray_blender_roughness(
            refraction_glossiness, use_roughness, 4)
        # Principled has one shared roughness input for reflection and
        # transmission. For a refractive VRayMtl, its refraction glossiness is
        # the visible width of the transmitted glass lobe and must take
        # priority. Previously both 0.6 and 1.0 refraction-glossiness glass
        # were forced to reflection roughness 0 and looked identical.
        blender_roughness = (
            refraction_roughness if is_refractive
            else reflection_roughness)
        # ``adjust_material`` consumes this legacy field as glossiness.
        material.set('shinines', 1.0 - blender_roughness)
        material.set('emissive', emissive)
        material.set('emission_strength', emission_strength)
        material.set('emission_cast_light', self_illumination_gi)
        material.set('glossines', refraction_glossiness)
        material.set('metallic', metallic)
        # Reflection IOR controls opaque VRayMtl highlights.  Refraction IOR
        # only becomes the Principled IOR when the material actually transmits.
        material.set(
            'refraction', refraction_ior if is_refractive else reflection_ior)
        material.set('transmission', transmission)
        material.set('opacity', 1.0)
        metalness_control = None
        if metallic > 1.0e-6:
            metalness_control = {
                'type': 'value',
                'id': 'vray_principled_metalness',
                'name': 'Metalness',
                'value': metallic,
                'semantic': 'value',
            }
        if metallic <= 1.0e-6:
            base_color_graph = diffuse_graph
        else:
            conductor_graph = (
                reflection_graph if use_legacy_reflection_tint
                else diffuse_graph
            )
            conductor_color = (
                reflection if use_legacy_reflection_tint else diffuse
            )
            base_color_graph = {
                'type': 'mix',
                'name': 'VRayMtl Metal Reflection Tint',
                'blend': 'MIX',
                'a': diffuse_graph if diffuse_graph is not None else diffuse,
                'b': (conductor_graph if conductor_graph is not None
                      else conductor_color),
                'factor': metalness_control,
                'blender_principled_metal_mix': True,
            }
        roughness_role = (
            'roughness' if use_roughness else 'roughness_gloss')
        graphs = {
            'base_color': base_color_graph,
            'specular_color': _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(reflection_map, 'specular_color'),
                reflection,
                VRAY_REFLECTION_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Reflection Map Influence'),
            roughness_role: _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(gloss_map, 'roughness'),
                reflection_glossiness,
                VRAY_REFLECTION_GLOSS_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Reflection Glossiness Map Influence'),
            'transmission': parse_texture_node(
                refraction_map, 'transmission'),
            'transmission_roughness_gloss': parse_texture_node(
                refraction_gloss_map, 'roughness'),
            'alpha': _vray_map_amount_graph(
                map_amounts,
                parse_texture_node(opacity_map, 'opacity'),
                opacity_color,
                VRAY_OPACITY_MAP_AMOUNT_PARAMETER_ID,
                'VRayMtl Opacity Map Influence'),
            'emission': emission_graph,
            'normal': converted_bump_graph,
            'displacement': displacement_graph,
            'metallic': metalness_control,
        }
        material.set(
            'graphs',
            {name: graph for name, graph in graphs.items()
             if graph is not None},
        )
        material.set('vray_use_roughness', use_roughness)
        material.set('vray_brdf_type', brdf_type)
        material.set('vray_reflection_roughness', reflection_roughness)
        material.set('vray_refraction_roughness', refraction_roughness)
        material.set('vray_prefer_refraction_roughness', is_refractive)
        material.set('vray_trace_reflections', trace_reflections)
        material.set('vray_glossy_fresnel', controls['glossy_fresnel'])
        material.set('vray_reflection_fresnel', reflection_fresnel)
        material.set(
            'vray_reflection_ior_locked',
            controls['reflection_ior_locked'])
        if (bitmap is not None):
            material.set('bitmap', _max_path_name(bitmap))
        if (shinmap is not None):
            material.set('shinmap', _max_path_name(shinmap))
        if (glossmap is not None):
            material.set('glossmap', _max_path_name(glossmap))
        if (transmap is not None):
            material.set('transmap', _max_path_name(transmap))
        if (normal and len(normal) > 0):
            material.set('strength', abs(bump_strength))
            refs = get_references(normal[0])
            if refs:
                normalmap = get_bitmap(refs[0])
                if (normalmap is not None):
                    material.set('normalmap', _max_path_name(normalmap))
    except Exception as exc:
        print("\t'VrayMtl' Error:", exc)
    return material


def _procedural_bump_filter_width(graph, seen=None):
    """Return the strongest nested procedural bump anti-alias width."""

    if seen is None:
        seen = set()
    if isinstance(graph, dict):
        identity = id(graph)
        if identity in seen:
            return None
        seen.add(identity)
        values = []
        if str(graph.get('type', '')).casefold() == 'cellular':
            try:
                smoothing = float(graph.get('smooth', 0.1))
            except (TypeError, ValueError, OverflowError):
                smoothing = 0.1
            if math.isfinite(smoothing):
                values.append(max(0.0, smoothing))
        for value in graph.values():
            nested = _procedural_bump_filter_width(value, seen)
            if nested is not None:
                values.append(nested)
        return max(values) if values else None
    if isinstance(graph, (tuple, list)):
        values = [
            value for item in graph
            for value in [_procedural_bump_filter_width(item, seen)]
            if value is not None
        ]
        return max(values) if values else None
    return None


def _texture_graph_contains_kind(graph, expected_kind, seen=None):
    """Return whether a decoded texture graph contains *expected_kind*.

    This deliberately follows every decoded child instead of inferring the
    graph's output semantic. Native V-Ray needs to know that TexCompMax is
    present anywhere below the material bump socket so the exact raw evaluator
    is not replaced by the renderer-neutral Normal/Bump lowering.
    """

    if seen is None:
        seen = set()
    if isinstance(graph, dict):
        identity = id(graph)
        if identity in seen:
            return False
        seen.add(identity)
        try:
            if normalize_kind(graph.get('type', '')) == expected_kind:
                return True
            return any(
                _texture_graph_contains_kind(value, expected_kind, seen)
                for value in graph.values())
        finally:
            seen.remove(identity)
    if isinstance(graph, (tuple, list)):
        return any(
            _texture_graph_contains_kind(value, expected_kind, seen)
            for value in graph)
    return False


def _as_bump_graph(
        graph, strength=1.0, distance=None, *, tangent_strength=None):
    if graph is None:
        return graph
    try:
        amount = float(strength)
    except (TypeError, ValueError):
        amount = 1.0
    if not math.isfinite(amount):
        amount = 1.0
    if tangent_strength is None:
        tangent_amount = amount
    else:
        try:
            tangent_amount = float(tangent_strength)
        except (TypeError, ValueError, OverflowError):
            tangent_amount = amount
        if not math.isfinite(tangent_amount):
            tangent_amount = amount
    filter_width = _procedural_bump_filter_width(graph)
    if distance is None:
        distance = CURRENT_BUMP_DISTANCE
    try:
        base_distance = abs(float(distance))
    except (TypeError, ValueError, OverflowError):
        base_distance = CURRENT_BUMP_DISTANCE
    if not math.isfinite(base_distance):
        base_distance = CURRENT_BUMP_DISTANCE
    graph_kind = normalize_kind(graph.get('type', ''))

    # TexCompMax is often used in a V-Ray bump slot to add a grayscale height
    # texture to a tangent-space Normal Bump map.  Its raw colour arithmetic
    # must *not* be linked to Principled Normal: Blender then converts the
    # arithmetic result to one scalar and loses the normal vector entirely.
    # Split the two authored domains instead: the tangent branch remains the
    # incoming Normal for a Blender Bump node, while the grayscale branch feeds
    # that node's Height input.  This is the same surface contract V-Ray uses
    # for a normal map with an additional bump map.
    if graph_kind == 'vray_comp':
        try:
            operator = int(graph.get('operator', 0))
        except (TypeError, ValueError, OverflowError):
            operator = 0
        first = next((graph.get(key) for key in (
            'a', 'color1', 'map1', 'background') if key in graph), None)
        second = next((graph.get(key) for key in (
            'b', 'color2', 'map2', 'foreground') if key in graph), None)
        first_normal = graph_has_tangent_normal(first)
        second_normal = graph_has_tangent_normal(second)
        # Only ADD has an unambiguous normal-plus-height interpretation.
        # Other arithmetic modes remain ordinary texture math; guessing a
        # normal-vector formula for them would be less faithful than keeping
        # their editable graph.
        if operator == 0 and first_normal != second_normal:
            normal_branch = first if first_normal else second
            height_branch = second if first_normal else first
            try:
                source_mix_amount = float(graph.get('mix_amount', 1.0))
            except (TypeError, ValueError, OverflowError):
                source_mix_amount = 1.0
            if not math.isfinite(source_mix_amount):
                source_mix_amount = 1.0
            source_mix_amount = max(0.0, min(1.0, source_mix_amount))
            # TexCompMax with A=normal, B=height evaluates A + mix*B.  When
            # the normal is Source B the complementary form is height +
            # mix*normal.  Apply Mix Amount to the *contributing* branch, not
            # merely as node metadata.
            normal_factor = (
                1.0 if first_normal else source_mix_amount)
            normal_amount = tangent_amount * normal_factor
            normal_height_amount = amount * normal_factor
            height_amount = amount * (
                source_mix_amount if first_normal else 1.0)
            normal_graph = _as_bump_graph(
                normal_branch,
                normal_height_amount,
                base_distance,
                tangent_strength=normal_amount)
            height_strength, height_distance, height_invert = (
                canonical_height_bump(
                    height_amount, base_distance, False))

            # A frequent VRayCompTex bump topology is A=Mask(NormalBump,
            # mask-map), B=height-map.  MAX evaluates this as a masked normal
            # composition, not as one scalar height added after the decoded
            # normal.  Preserve its editable Blender equivalent exactly:
            # B height -> vector Mask Factor, the original Mask map -> A, and
            # decoded NormalBump (including Additional Bump) -> B.  The outer
            # Bump remains a normal-domain wrapper with no Height connection.
            normal_kind = normalize_kind(
                normal_branch.get('type', '')) if isinstance(
                    normal_branch, dict) else ''
            if (normal_kind == 'mask'
                    and not bool(normal_branch.get(
                        'invert', normal_branch.get('mask_inverted', False)))):
                masked_input = next((normal_branch.get(key) for key in (
                    'input', 'source', 'map', 'texture')
                    if key in normal_branch), None)
                original_mask = next((normal_branch.get(key) for key in (
                    'mask', 'factor') if key in normal_branch), None)
                if masked_input is not None and original_mask is not None:
                    decoded_normal = _as_bump_graph(
                        masked_input,
                        normal_height_amount,
                        base_distance,
                        tangent_strength=normal_amount)
                    normal_graph = {
                        'type': 'mask',
                        'source_type': 'VRayCompTex Normal Mask',
                        'name': normal_branch.get(
                            'name', 'VRayCompTex Normal Mask'),
                        'input': decoded_normal,
                        'mask': height_branch,
                        'normal_flat_input': original_mask,
                        'invert': False,
                        'semantic': 'normal',
                    }
                    return {
                        'type': 'normal',
                        'source_type': 'VRayCompTex Masked Normal',
                        'name': graph.get(
                            'name', 'VRayCompTex Masked Normal'),
                        'mode': 'bump',
                        'height_connected': False,
                        'normal_input': normal_graph,
                        'strength': height_strength,
                        'distance': height_distance,
                        'invert': height_invert,
                        'source_bump_multiplier': height_amount,
                        'source_normal_multiplier': normal_amount,
                        'source_bump_unit_distance': base_distance,
                        'vray_comp_operator': operator,
                        'vray_comp_mix_amount': source_mix_amount,
                        'semantic': 'normal',
                    }
            return {
                'type': 'normal',
                'source_type': 'VRayCompTex Normal + Height',
                'name': graph.get('name', 'VRayCompTex Normal + Height'),
                'mode': 'bump',
                'input': height_branch,
                # MaterialGraphBuilder wires this output to Bump.Normal,
                # preserving the decoded tangent vector before applying height.
                'normal_input': normal_graph,
                'strength': height_strength,
                'distance': height_distance,
                'invert': height_invert,
                'source_bump_multiplier': height_amount,
                'source_normal_multiplier': normal_amount,
                'source_bump_unit_distance': base_distance,
                'vray_comp_operator': operator,
                'vray_comp_mix_amount': source_mix_amount,
                'semantic': 'normal',
            }

    # MAX permits one bump-slot Composite/Mix to combine height texmaps with
    # VRayNormalMap outputs.  Those branches have different meanings in
    # Blender: greyscale/color branches must first become Bump normals, while
    # tangent branches must remain Normal Map vectors.  Classifying the whole
    # wrapper from the mere presence of one VRayNormalMap wired raw Color
    # outputs directly into Principled Normal (notably Flou SOFTWING cloth).
    # Coerce only the contributing surface branches and leave masks/factors as
    # scalar/color controls.
    mixed_tangent = (
        graph_has_tangent_normal(graph)
        and not graph_has_height_normal(graph))
    if mixed_tangent and graph_kind in {'mix', 'composite'}:
        result = dict(graph)
        if graph_kind == 'mix':
            branch_keys = (
                ('a', 'color1', 'background'),
                ('b', 'color2', 'foreground'),
            )
            for names in branch_keys:
                key = next((name for name in names if name in graph), None)
                if key is not None and graph.get(key) is not None:
                    result[key] = _as_bump_graph(
                        graph.get(key), amount, base_distance,
                        tangent_strength=tangent_amount)
        else:
            layers = []
            for layer in graph.get('layers', ()):
                if not isinstance(layer, dict):
                    layers.append(layer)
                    continue
                converted = dict(layer)
                if (bool(layer.get('enabled', True)) and
                        abs(float(layer.get('opacity', 1.0))) > 1.0e-12 and
                        layer.get('input') is not None):
                    converted['input'] = _as_bump_graph(
                        layer.get('input'), amount, base_distance,
                        tangent_strength=tangent_amount)
                layers.append(converted)
            result['layers'] = layers
        result['semantic'] = 'normal'
        return result

    # A Falloff/Mix/Output wrapper around VRayNormalMap nodes still produces
    # tangent-space normal vectors.  Wrapping that RGB/vector result in a
    # height Bump converts the material amount to physical scene distance and
    # creates extreme relief (the AI28_05 pillows became 0.075 m bumps). Scale
    # the actual Normal Map leaves and preserve a normal semantic instead.
    if (graph_has_tangent_normal(graph)
            and not graph_has_height_normal(graph)):
        return scale_tangent_normal_graph(
            graph, tangent_amount, unit_distance=base_distance,
            height_multiplier=amount)

    if graph.get('type') == 'normal':
        result = dict(graph)
        try:
            normal_strength = float(result.get('strength', 1.0))
        except (TypeError, ValueError):
            normal_strength = 1.0
        if not math.isfinite(normal_strength):
            normal_strength = 1.0
        if result.get('mode') == 'bump':
            try:
                nested_distance = abs(float(result.get(
                    'distance', base_distance)))
            except (TypeError, ValueError, OverflowError):
                nested_distance = base_distance
            if not math.isfinite(nested_distance):
                nested_distance = base_distance
            signed_amount = normal_strength * amount
            (result['strength'], result['distance'], result['invert']) = (
                canonical_height_bump(
                    signed_amount, nested_distance,
                    result.get('invert', False)))
            result['source_bump_multiplier'] = signed_amount
            result['source_bump_unit_distance'] = nested_distance
        else:
            # A tangent-space normal contains direction rather than physical
            # height. Its saved multiplier therefore belongs on Strength.
            signed_normal = normal_strength * tangent_amount
            (
                result['strength'], result['flip_red'],
                result['flip_green'],
            ) = canonical_tangent_normal(
                signed_normal, result.get('flip_red', False),
                result.get('flip_green', False))
            result['source_normal_multiplier'] = signed_normal
        # The material-level bump amount scales the complete CoronaNormal /
        # VRayNormalMap result, including its optional height component.  The
        # old importer scaled only the normal-map branch, leaving Additional
        # Bump at raw values such as 3.5 and producing an excessively strong
        # result in Blender.
        if result.get('additional_bump') is not None:
            try:
                additional_strength = float(
                    result.get('additional_bump_strength', 1.0))
            except (TypeError, ValueError):
                additional_strength = 1.0
            try:
                additional_distance = abs(float(result.get(
                    'additional_bump_distance', base_distance)))
            except (TypeError, ValueError, OverflowError):
                additional_distance = base_distance
            if not math.isfinite(additional_distance):
                additional_distance = base_distance
            signed_additional = additional_strength * amount
            (
                result['additional_bump_strength'],
                result['additional_bump_distance'],
                result['additional_bump_invert'],
            ) = canonical_height_bump(
                signed_additional, additional_distance,
                result.get('additional_bump_invert', False))
            result['source_additional_bump_multiplier'] = signed_additional
            result['source_additional_bump_unit_distance'] = (
                additional_distance)
            additional_filter = _procedural_bump_filter_width(
                result.get('additional_bump'))
            if additional_filter is not None:
                result['additional_bump_filter_width'] = additional_filter
        if result.get('mode') == 'bump' and filter_width is not None:
            result['filter_width'] = filter_width
        return result
    canonical_strength, effective_distance, invert = canonical_height_bump(
        amount, base_distance)
    result = {
        'type': 'normal',
        'source_type': 'Bump',
        'name': 'MAX Bump',
        'mode': 'bump',
        'input': graph,
        # Blender Strength is a 0..1 interpolation to the full bump result;
        # Distance is its physical height multiplier. Keep Strength canonical
        # and convert the signed MAX amount into scene-scaled Distance once.
        'strength': canonical_strength,
        'distance': effective_distance,
        'invert': invert,
        'source_bump_multiplier': amount,
        'source_bump_unit_distance': base_distance,
    }
    if filter_width is not None:
        result['filter_width'] = filter_width
    return result


def _renderer_unit_value(value, default=0.0):
    """Return a finite renderer level in Blender's normalized range."""

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = float(default)
    if not math.isfinite(number):
        number = float(default)
    return max(0.0, min(1.0, number))


def _renderer_color_level(color, level=1.0):
    """Combine a renderer RGB control and its scalar level as one weight."""

    try:
        red, green, blue = (float(color[index]) for index in range(3))
    except (IndexError, TypeError, ValueError, OverflowError):
        red = green = blue = 1.0
    components = tuple(
        value if math.isfinite(value) else 0.0
        for value in (red, green, blue)
    )
    luminance = (
        components[0] * 0.2126
        + components[1] * 0.7152
        + components[2] * 0.0722
    )
    return _renderer_unit_value(luminance * _renderer_unit_value(level, 1.0))


def _renderer_amount_graph(graph, constant, amount, label):
    """Blend a renderer texmap with its scalar swatch using MAX map amount."""

    if graph is None:
        return None
    factor = _renderer_unit_value(amount, 1.0)
    if factor <= 1.0e-6:
        return None
    if factor >= 1.0 - 1.0e-6:
        return graph
    return {
        'type': 'mix',
        'name': label,
        'blend': 'MIX',
        'a': constant,
        'b': graph,
        'factor': factor,
    }


def _vray_map_amount_graph(
        map_amounts, graph, constant, amount_id, label):
    """Apply a VRayMtl Maps-rollout influence to one texture graph.

    V-Ray persists these spinners as percentages (0..100), while Corona's
    equivalent controls are normalized floats.  Treating a 5% reflection
    glossiness map as a full-strength map creates roughness values across the
    complete 0..1 range instead of a subtle variation around the material's
    scalar glossiness.
    """

    if graph is None:
        return None
    if map_amounts is None:
        return graph
    enabled_id = int(amount_id) - 50
    if not get_param_bool(map_amounts, enabled_id, True):
        return None
    influence = get_param_float(map_amounts, amount_id, 100.0) / 100.0
    return _renderer_amount_graph(graph, constant, influence, label)


def _corona_legacy_shading_model(
        *, diffuse_level, reflection_weight, fresnel_ior,
        reflection_graph=None, diffuse_weight=None):
    """Return Corona Legacy conductor state and the effective Blender IOR.

    A high saved Fresnel IOR is not, by itself, a metalness flag.  A common
    Corona Legacy fabric/leather setup sets the material IOR to 999 and places
    a Falloff map (with its own IOR override) in Reflection Color.  MAX then
    uses the Falloff map for the angular response while keeping the diffuse
    lobe.  Treating that sentinel as Principled metalness removes the diffuse
    lobe and makes pale upholstery render almost black.

    Legacy conductors are identifiable by the combination used by Corona's
    metal presets: no diffuse contribution, bright reflection and high IOR.
    When a reflection Falloff owns the Fresnel response, expose its override
    IOR to Principled instead of the material's high sentinel value.
    """

    diffuse_level = _renderer_unit_value(diffuse_level, 1.0)
    if diffuse_weight is None:
        diffuse_weight = diffuse_level
    else:
        diffuse_weight = _renderer_unit_value(diffuse_weight, diffuse_level)
    reflection_weight = _renderer_unit_value(reflection_weight, 0.0)
    try:
        source_ior = max(1.0, float(fresnel_ior))
    except (TypeError, ValueError, OverflowError):
        source_ior = 1.52
    if not math.isfinite(source_ior):
        source_ior = 1.52

    falloff_ior = None
    if (isinstance(reflection_graph, dict)
            and str(reflection_graph.get('type', '')).casefold() == 'falloff'
            and bool(reflection_graph.get('ior_override', False))):
        try:
            falloff_type = int(reflection_graph.get('falloff_type', 1))
        except (TypeError, ValueError, OverflowError):
            falloff_type = 1
        try:
            candidate = float(reflection_graph.get('ior', 1.52))
        except (TypeError, ValueError, OverflowError):
            candidate = 1.52
        # Falloff's IOR control is active only in its Fresnel mode (type 2).
        # Legacy materials also commonly use IOR 999 plus a Perpendicular /
        # Parallel Falloff as a hand-built Fresnel response; retain the old
        # finite replacement only for that high-IOR sentinel workflow.
        if (math.isfinite(candidate) and candidate >= 1.0
                and (falloff_type == 2 or source_ior > 20.0)):
            falloff_ior = candidate

    conductor = (
        diffuse_weight <= 1.0e-6
        and reflection_weight > 1.0e-6
        and source_ior > 3.0
        and falloff_ior is None
    )
    effective_ior = falloff_ior if falloff_ior is not None else source_ior
    return conductor, effective_ior


def _annotate_falloff_material_ior(value, material_ior, seen=None):
    """Supply MAX material IOR to nested Fresnel Falloff map graphs."""

    if seen is None:
        seen = set()
    if isinstance(value, dict):
        identity = id(value)
        if identity in seen:
            return
        seen.add(identity)
        if str(value.get('type', '')).casefold() == 'falloff':
            value.setdefault('material_ior', material_ior)
        for child in value.values():
            _annotate_falloff_material_ior(child, material_ior, seen)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _annotate_falloff_material_ior(child, material_ior, seen)


def get_corona_material(mtl):
    """Read Corona Legacy scalars and preserve every supported texmap edge."""
    material = Material()
    try:
        values = mtl[0]
        parameter = get_reference(values)

        # Corona Legacy serializes stable parameter ids in every child record.
        # Reading by child position worked for one plug-in generation only and
        # made old scenes interpret Refraction Level as Alpha and an unrelated
        # value as IOR.  The ids below are shared by the 2015 and 2018 scene
        # variants (and by later files saved with the Legacy material).
        def corona_material_swatch(parameter_id, default):
            # CoronaLegacyMtl stores the Scene value shown on the left side of
            # MAX's colour picker.  Its display hex is only a view transform;
            # Blender shader sockets need the saved Scene value unchanged.
            return (_renderer_material_swatch_scene_color(
                get_param_vector(values, parameter_id, default))
                    or tuple(default))

        source_diffuse = corona_material_swatch(
            0x65, (0.8, 0.8, 0.8))
        reflection = corona_material_swatch(
            0x66, (1.0, 1.0, 1.0))
        refraction_color = corona_material_swatch(
            0x67, (1.0, 1.0, 1.0))
        opacity_color = corona_material_swatch(
            0x69, (1.0, 1.0, 1.0))
        emission = corona_material_swatch(
            0x6B, (0.0, 0.0, 0.0))
        diffuse_level = _renderer_unit_value(
            get_param_float(values, 0x79, 1.0), 1.0)
        reflection_level = _renderer_unit_value(
            get_param_float(values, 0x7A, 1.0), 1.0)
        refraction_level = _renderer_unit_value(
            get_param_float(values, 0x7B, 0.0), 0.0)
        opacity_level = _renderer_unit_value(
            get_param_float(values, 0x7F, 1.0), 1.0)
        emission_level = max(0.0, get_param_float(values, 0x80, 0.0))
        reflection_glossiness = _renderer_unit_value(
            get_param_float(values, 0xB4, 0.6), 0.6)
        refraction_glossiness = _renderer_unit_value(
            get_param_float(values, 0xB5, 1.0), 1.0)
        fresnel_ior = max(1.0, get_param_float(values, 0xB6, 1.52))
        refraction_ior = max(1.0, get_param_float(values, 0xB7, 1.52))
        attenuation_distance_source = max(
            0.0, get_param_float(values, 0xBC, 0.0))
        attenuation_distance = (
            attenuation_distance_source * CURRENT_SOURCE_UNIT_TO_METERS)
        volume_absorption_color = corona_material_swatch(
            0xBE, (0.5, 0.5, 0.5))
        volume_scattering_color = corona_material_swatch(
            0xC2, (0.0, 0.0, 0.0))

        corona_diffuse_color = tuple(
            _renderer_unit_value(component, 0.8) * diffuse_level
            for component in source_diffuse[:3])
        diffuse_source = parameter.get(0)
        diffuse_map_contributes = (
            diffuse_source is not None
            and get_param_bool(values, 0xA1, True)
            and get_param_float(values, 0x122, 1.0) > 1.0e-6
        )
        diffuse_weight = (
            1.0 if diffuse_map_contributes
            else _renderer_color_level(source_diffuse, diffuse_level)
        )
        reflection_weight = _renderer_color_level(
            reflection, reflection_level)
        transmission = _renderer_color_level(
            refraction_color, refraction_level)
        reflection_source = parameter.get(1)
        reflection_graph = parse_texture_node(
            reflection_source, 'specular_color')
        inferred_conductor, effective_fresnel_ior = (
            _corona_legacy_shading_model(
                diffuse_level=diffuse_level,
                reflection_weight=reflection_weight,
                fresnel_ior=fresnel_ior,
                reflection_graph=reflection_graph,
                diffuse_weight=diffuse_weight,
            ))
        if transmission > 1.0e-6:
            # Corona keeps Diffuse and Refraction as independent lobes. Do
            # not replace a black authored Diffuse swatch with neutral grey;
            # the Blender fallback below builds a separate transmission lobe
            # and the volume shader carries the brown/green absorption tint.
            diffuse = corona_diffuse_color
        elif inferred_conductor:
            # Corona Legacy has no explicit metalness control.  Its old metal
            # preset is a black Diffuse lobe plus a coloured Reflection lobe,
            # high Fresnel IOR and a Reflection Level.  Preserve that authored
            # split as the same editable Mix used by the Principled fallback.
            diffuse = vray_principled_metal_base_color(
                corona_diffuse_color, reflection, reflection_level)
        else:
            diffuse = corona_diffuse_color

        specular = tuple(
            float(component) * reflection_level
            for component in reflection[:3])
        opacity = _renderer_color_level(opacity_color, opacity_level)
        corona_reflection_color = tuple(
            float(component) * reflection_level
            for component in reflection[:3])
        corona_refraction_color = tuple(
            float(component) * refraction_level
            for component in refraction_color[:3])
        corona_opacity_color = tuple(
            float(component) * opacity_level
            for component in opacity_color[:3])

        def amount_graph(ref_key, role, on_id, amount_id, constant, label):
            if not get_param_bool(values, on_id, True):
                return None
            return _renderer_amount_graph(
                parse_texture_node(parameter.get(ref_key), role),
                constant,
                get_param_float(values, amount_id, 1.0),
                label,
            )

        bump_map = parameter.get(6)
        bump_role = (
            'normal' if get_guid(bump_map) == CORO_NORMAL else 'bump')
        raw_bump_amount = get_param_float(values, 0x128, 1.0)
        source_bump_graph = parse_texture_node(bump_map, bump_role)
        bump_amount = normalize_renderer_bump_strength(
            raw_bump_amount, CORONA_LEGACY_BUMP_AMOUNT_DIVISOR)
        bump_graph = None
        if (get_param_bool(values, 0xA7, True)
                and abs(raw_bump_amount) > 1.0e-6):
            bump_graph = _as_bump_graph(
                source_bump_graph, bump_amount,
                distance=CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER,
                # Normal vectors use the authored unitless multiplier.
                # Keep the legacy height-bump calibration on height only.
                tangent_strength=raw_bump_amount)

        # Corona Legacy's displacement texture follows the two IOR map
        # slots in the keyed reference table.  Older importer revisions read
        # key 12, which is an unused/reserved slot in current Corona files;
        # the authored Bitmap is key 13.  Keep key 12 only as a compatibility
        # fallback for older plug-in generations whose reference layout has
        # already been observed in the wild.
        displacement_source = parameter.get(13)
        if displacement_source is None:
            displacement_source = parameter.get(12)
        displacement_graph = (
            parse_texture_node(displacement_source, 'displacement')
            if get_param_bool(values, 0xAE, True) else None)

        use_refraction_ior = transmission > 1.0e-6
        ior_ref_key = 10 if use_refraction_ior else 11
        ior_on_id = 0xAC if use_refraction_ior else 0xAD
        ior_amount_id = 0x12D if use_refraction_ior else 0x12E
        ior_constant = refraction_ior if use_refraction_ior else fresnel_ior
        corona_metalness_control = None
        if inferred_conductor:
            # Corona Legacy predates a dedicated Metalness socket.  Its metal
            # preset uses Reflection Level as the visible conductor amount.
            # Keep that scalar as one editable Value driving both the colour
            # transition and Principled's compatibility Metalness input.
            corona_metalness_control = {
                'type': 'value',
                'id': 'corona_legacy_reflection_metalness',
                'name': 'Reflection Level',
                'value': reflection_level,
                'semantic': 'value',
            }
            diffuse_color_graph = amount_graph(
                0, 'base_color', 0xA1, 0x122, corona_diffuse_color,
                'Corona Diffuse Amount')
            reflection_tint_graph = amount_graph(
                1, 'base_color', 0xA2, 0x123, reflection,
                'Corona Reflection Tint Amount')
            base_color_graph = {
                'type': 'mix',
                'name': 'Corona Legacy Metal Reflection Tint',
                'blend': 'MIX',
                'a': (diffuse_color_graph if diffuse_color_graph is not None
                      else corona_diffuse_color),
                'b': (reflection_tint_graph
                      if reflection_tint_graph is not None else reflection),
                'factor': corona_metalness_control,
                'blender_principled_metal_mix': True,
            }
        else:
            base_color_graph = amount_graph(
                0, 'base_color', 0xA1, 0x122, diffuse,
                'Corona Diffuse Amount')
        graphs = {
            'base_color': base_color_graph,
            'specular_color': amount_graph(
                1, 'specular_color', 0xA2, 0x123, specular,
                'Corona Reflection Amount'),
            'roughness_gloss': amount_graph(
                2, 'roughness', 0xA4, 0x124, reflection_glossiness,
                'Corona Reflection Glossiness Amount'),
            'transmission': amount_graph(
                3, 'transmission', 0xA3, 0x125, transmission,
                'Corona Refraction Amount'),
            'transmission_roughness_gloss': amount_graph(
                4, 'roughness', 0xA5, 0x126, refraction_glossiness,
                'Corona Refraction Glossiness Amount'),
            'alpha': amount_graph(
                5, 'opacity', 0xA6, 0x127, opacity,
                'Corona Opacity Amount'),
            'normal': bump_graph,
            'translucency': amount_graph(
                7, 'color', 0xA8, 0x129, 0.0,
                'Corona Translucency Amount'),
            'anisotropy': amount_graph(
                8, 'data', 0xAA, 0x12B, 0.0,
                'Corona Anisotropy Amount'),
            'anisotropy_rotation': amount_graph(
                9, 'data', 0xAB, 0x12C, 0.0,
                'Corona Anisotropy Rotation Amount'),
            'ior': amount_graph(
                ior_ref_key, 'data', ior_on_id, ior_amount_id,
                ior_constant, 'Corona IOR Amount'),
            'displacement': displacement_graph,
            'emission': amount_graph(
                15, 'emission', 0xB2, 0x12F, emission,
                'Corona Self Illumination Amount'),
            'subsurface_weight': parse_texture_node(
                parameter.get(19), 'data'),
            'subsurface_radius': parse_texture_node(
                parameter.get(20), 'data'),
            'subsurface_color': parse_texture_node(
                parameter.get(21), 'color'),
            'metallic': corona_metalness_control,
        }
        # Keep a renderer-native graph set beside the Principled-ready one.
        # In particular Refraction remains RGB (not luminance), and the
        # constant swatches used by partial map amounts remain the exact
        # Corona controls when the destination engine is V-Ray.
        corona_vray_graphs = {
            'diffuse': amount_graph(
                0, 'base_color', 0xA1, 0x122, corona_diffuse_color,
                'Corona Diffuse Amount'),
            'reflect': amount_graph(
                1, 'specular_color', 0xA2, 0x123,
                corona_reflection_color, 'Corona Reflection Amount'),
            'reflect_glossiness': amount_graph(
                2, 'roughness', 0xA4, 0x124, reflection_glossiness,
                'Corona Reflection Glossiness Amount'),
            'refract': amount_graph(
                3, 'transmission', 0xA3, 0x125,
                corona_refraction_color, 'Corona Refraction Amount'),
            'refract_glossiness': amount_graph(
                4, 'roughness', 0xA5, 0x126, refraction_glossiness,
                'Corona Refraction Glossiness Amount'),
            'opacity_color': amount_graph(
                5, 'opacity', 0xA6, 0x127, corona_opacity_color,
                'Corona Opacity Amount'),
            # Corona Legacy exposes independent Fresnel and refraction IOR
            # controls (and map amounts).  Keep both edges for the native
            # V-Ray backend instead of selecting one based on whether this
            # material happens to refract at its default value.
            'fresnel_ior': amount_graph(
                11, 'data', 0xAD, 0x12E, fresnel_ior,
                'Corona Fresnel IOR Amount'),
            'refract_ior': amount_graph(
                10, 'data', 0xAC, 0x12D, refraction_ior,
                'Corona Refraction IOR Amount'),
            'bump_map': bump_graph,
        }
        _annotate_falloff_material_ior(graphs, fresnel_ior)
        # ``corona_vray_graphs`` is built separately from the Principled
        # graph collection.  Give native V-Ray Falloff maps the same parent
        # material IOR, otherwise a non-overridden Falloff silently falls
        # back to 1.6 even when its Corona material specifies another value.
        _annotate_falloff_material_ior(corona_vray_graphs, fresnel_ior)
        material.set(
            'graphs',
            {name: graph for name, graph in graphs.items()
             if graph is not None},
        )

        material.set('max_material_type', 'CORONA_LEGACY')
        material.set(
            'corona_vray_graphs',
            {name: graph for name, graph in corona_vray_graphs.items()
             if graph is not None},
        )
        material.set('corona_diffuse_color', corona_diffuse_color)
        material.set('corona_reflection_color', corona_reflection_color)
        material.set('corona_refraction_color', corona_refraction_color)
        material.set('corona_opacity_color', corona_opacity_color)
        material.set(
            'corona_reflection_glossiness', reflection_glossiness)
        material.set(
            'corona_refraction_glossiness', refraction_glossiness)
        material.set('corona_fresnel_ior', fresnel_ior)
        material.set('corona_refraction_ior', refraction_ior)
        material.set(
            'volume_absorption_color', volume_absorption_color)
        material.set(
            'volume_scattering_color', volume_scattering_color)
        material.set(
            'volume_attenuation_distance_source',
            attenuation_distance_source)
        material.set(
            'volume_attenuation_distance', attenuation_distance)
        material.set('corona_legacy_bump_multiplier', bump_amount)
        material.set('corona_legacy_raw_bump_amount', raw_bump_amount)
        material.set('displacement_scale', CURRENT_BUMP_DISTANCE)
        material.set('displacement_midlevel', 0.5)
        material.set('corona_diffuse_level', diffuse_level)
        material.set('corona_reflection_level', reflection_level)
        material.set('corona_refraction_level', refraction_level)
        material.set('corona_opacity_level', opacity_level)
        material.set('diffuse', diffuse)
        material.set('specular', specular)
        material.set('shinines', reflection_glossiness)
        material.set(
            'emissive',
            emission if emission_level > 1.0e-6
            else (1.0, 1.0, 1.0),
        )
        material.set('emission_strength', emission_level)
        material.set('glossines', reflection_weight)
        material.set(
            'metallic',
            reflection_level if inferred_conductor else 0.0,
        )
        material.set('refraction', effective_fresnel_ior)
        material.set('transmission', transmission)
        material.set('opacity', opacity)
    except Exception as exc:
        print("\t'CoronaMtl' Error:", exc)
    return material


def get_skinhair_material(mtl):
    material = Material()
    try:
        corona = mtl[0].children
        parameter = get_reference(mtl[0])
        bitmap = get_bitmap(parameter.get(0))
        shinmap = get_bitmap(parameter.get(1))
        glossmap = get_bitmap(parameter.get(5))
        transmap = get_bitmap(parameter.get(2))
        normal = get_references(parameter.get(6))
        material.set('diffuse', get_parameter(corona[0x03], 1))
        material.set('specular', get_parameter(corona[0x0A], 1))
        material.set('shinines', get_parameter(corona[0x0C], 2))
        material.set('glossines', get_parameter(corona[0x08], 2))
        material.set('refraction', get_parameter(corona[0x0B], 2))
        material.set('opacity', 1.0 - get_parameter(corona[0x15], 2))
        if (bitmap is not None):
            material.set('bitmap', _max_path_name(bitmap))
        if (shinmap is not None):
            material.set('shinmap', _max_path_name(shinmap))
        if (glossmap is not None):
            material.set('glossmap', _max_path_name(glossmap))
        if (transmap is not None):
            material.set('transmap', _max_path_name(transmap))
        if (normal and len(normal) > 0):
            values = normal[0].children
            refs = get_references(normal[0])
            if refs:
                normalmap = get_bitmap(refs[0])
                material.set('strength', get_parameter(values[0x03], 2))
                if (normalmap is not None):
                    material.set('normalmap', _max_path_name(normalmap))
    except Exception as exc:
        print("\t'CoronaSkinMtl' Error:", exc)
    return material


def get_corophysical_material(mtl):
    """Read Corona Physical scalars and maps from stable ParamBlock2 ids."""
    material = Material()
    try:
        values = mtl[0]
        parameter = get_reference(values)

        base_color = get_param_vector(values, 0x65, (0.5, 0.5, 0.5))
        base_level = _renderer_unit_value(
            get_param_float(values, 0x66, 1.0), 1.0)
        source_base = tuple(
            _renderer_unit_value(component, 0.5) * base_level
            for component in base_color[:3]
        )
        opacity_color = get_param_vector(values, 0x79, (1.0, 1.0, 1.0))
        opacity_level = _renderer_unit_value(
            get_param_float(values, 0x7A, 1.0), 1.0)
        opacity = _renderer_color_level(opacity_color, opacity_level)
        raw_roughness = _renderer_unit_value(
            get_param_float(values, 0x83, 0.5), 0.5)
        roughness_mode = get_param_int(values, 0x1A5, 0)
        roughness = (1.0 - raw_roughness
                     if roughness_mode == 1 else raw_roughness)
        base_tail = _renderer_unit_value(
            get_param_float(values, 0x1D7, 0.0), 0.0)
        normal_filtering_mode = get_param_int(values, 0x1E0, 0)
        anisotropy = _renderer_unit_value(abs(
            get_param_float(values, 0x8D, 0.0)), 0.0)
        anisotropy_rotation = (
            get_param_float(values, 0x97, 0.0) / 360.0)
        edge_color = get_param_vector(values, 0xA1, (1.0, 1.0, 1.0))
        base_ior = max(1.0, get_param_float(values, 0xAB, 1.5))
        transmission = _renderer_unit_value(
            get_param_float(values, 0xBF, 0.0), 0.0)
        coat_weight = _renderer_unit_value(
            get_param_float(values, 0xD3, 0.0), 0.0)
        coat_ior = max(1.0, get_param_float(values, 0xDD, 1.5))
        raw_coat_roughness = _renderer_unit_value(
            get_param_float(values, 0xE7, 0.1), 0.1)
        coat_roughness = (1.0 - raw_coat_roughness
                          if roughness_mode == 1 else raw_coat_roughness)
        sheen_weight = _renderer_unit_value(
            get_param_float(values, 0xF1, 0.0), 0.0)
        sheen_tint = get_param_vector(values, 0xF5, (1.0, 1.0, 1.0))
        raw_sheen_roughness = _renderer_unit_value(
            get_param_float(values, 0xFB, 0.5), 0.5)
        sheen_roughness = (1.0 - raw_sheen_roughness
                           if roughness_mode == 1 else raw_sheen_roughness)
        volume_absorption_color = get_param_vector(
            values, 0x105, (0.5, 0.5, 0.5))
        volume_scattering_color = get_param_vector(
            values, 0x10F, (0.0, 0.0, 0.0))
        attenuation_distance_source = max(
            0.0, get_param_float(values, 0x119, 0.0))
        attenuation_distance = (
            attenuation_distance_source * CURRENT_SOURCE_UNIT_TO_METERS)
        scatter_directionality = max(-1.0, min(
            1.0, get_param_float(values, 0x11A, 0.0)))
        subsurface_weight = _renderer_unit_value(
            get_param_float(values, 0x123, 0.0), 0.0)
        subsurface_radius = max(
            0.0, get_param_float(values, 0x12D, 0.001))
        subsurface_color = get_param_vector(
            values, 0x137, (1.0, 0.35, 0.2))
        emissive = get_param_vector(values, 0x14B, (1.0, 1.0, 1.0))
        emission_strength = max(
            0.0, get_param_float(values, 0x14C, 0.0))
        coat_tint = get_param_vector(values, 0x187, (1.0, 1.0, 1.0))
        metallic = 1.0 if get_param_int(values, 0x6F, 0) == 1 else 0.0

        def amount_graph(key, role, on_id, amount_id, constant, label):
            if not get_param_bool(values, on_id, True):
                return None
            return _renderer_amount_graph(
                parse_texture_node(parameter.get(key), role),
                constant,
                get_param_float(values, amount_id, 1.0),
                label,
            )

        # Corona's keyed references follow ParamBlock2 declaration order, not
        # the material editor's displayed texture-slot order.
        base_graph = amount_graph(
            0, 'base_color', 0x68, 0x69, source_base,
            'Corona Physical Base Amount')
        alpha_graph = amount_graph(
            1, 'opacity', 0x7C, 0x7D, opacity,
            'Corona Physical Opacity Amount')
        roughness_graph = amount_graph(
            2, 'roughness', 0x85, 0x86, raw_roughness,
            'Corona Physical Roughness Amount')
        anisotropy_graph = amount_graph(
            3, 'data', 0x8F, 0x90, anisotropy,
            'Corona Physical Anisotropy Amount')
        anisotropy_rotation_graph = amount_graph(
            4, 'data', 0x99, 0x9A, anisotropy_rotation,
            'Corona Physical Anisotropy Rotation Amount')
        ior_graph = amount_graph(
            5, 'data', 0xAD, 0xAE, base_ior,
            'Corona Physical IOR Amount')
        transmission_graph = amount_graph(
            6, 'data', 0xC1, 0xC2, transmission,
            'Corona Physical Refraction Amount')
        coat_weight_graph = amount_graph(
            7, 'data', 0xD5, 0xD6, coat_weight,
            'Corona Physical Coat Amount')
        coat_ior_graph = amount_graph(
            8, 'data', 0xDF, 0xE0, coat_ior,
            'Corona Physical Coat IOR Amount')
        coat_roughness_graph = amount_graph(
            9, 'roughness', 0xE9, 0xEA, raw_coat_roughness,
            'Corona Physical Coat Roughness Amount')
        sheen_weight_graph = amount_graph(
            10, 'data', 0xF3, 0xF4, sheen_weight,
            'Corona Physical Sheen Amount')
        sheen_tint_graph = amount_graph(
            11, 'color', 0xF7, 0xF8, sheen_tint,
            'Corona Physical Sheen Color Amount')
        sheen_roughness_graph = amount_graph(
            12, 'roughness', 0xFD, 0xFE, raw_sheen_roughness,
            'Corona Physical Sheen Roughness Amount')
        volume_absorption_graph = amount_graph(
            13, 'color', 0x107, 0x108, volume_absorption_color,
            'Corona Physical Absorption Amount')
        volume_scattering_graph = amount_graph(
            14, 'color', 0x111, 0x112, volume_scattering_color,
            'Corona Physical Scattering Amount')
        subsurface_weight_graph = amount_graph(
            15, 'data', 0x125, 0x126, subsurface_weight,
            'Corona Physical SSS Amount')
        subsurface_radius_graph = amount_graph(
            16, 'data', 0x12F, 0x130, subsurface_radius,
            'Corona Physical SSS Radius Amount')
        subsurface_color_graph = amount_graph(
            17, 'color', 0x139, 0x13A, subsurface_color,
            'Corona Physical SSS Color Amount')
        emission_graph = amount_graph(
            19, 'emission', 0x14E, 0x14F, emissive,
            'Corona Physical Emission Amount')
        coat_tint_graph = amount_graph(
            25, 'color', 0x189, 0x18A, coat_tint,
            'Corona Physical Coat Tint Amount')
        edge_color_graph = amount_graph(
            28, 'specular_color', 0xA3, 0xA4, edge_color,
            'Corona Physical Edge Color Amount')

        normal_map = parameter.get(20)
        normal_role = 'normal' if get_guid(normal_map) == CORO_NORMAL else 'bump'
        normal_enabled = get_param_bool(values, 0x160, True)
        normal_graph = (
            parse_texture_node(normal_map, normal_role)
            if normal_enabled else None)
        normal_multiplier = normalize_renderer_bump_strength(
            get_param_float(values, 0x161, 1.0),
            CORONA_PHYSICAL_BUMP_AMOUNT_DIVISOR)
        coat_normal_map = parameter.get(26)
        coat_normal_role = ('normal' if get_guid(coat_normal_map) == CORO_NORMAL
                            else 'bump')
        coat_normal_enabled = get_param_bool(values, 0x192, True)
        coat_normal_graph = (
            parse_texture_node(coat_normal_map, coat_normal_role)
            if coat_normal_enabled else None)
        coat_normal_multiplier = normalize_renderer_bump_strength(
            get_param_float(values, 0x193, 1.0),
            CORONA_PHYSICAL_BUMP_AMOUNT_DIVISOR)
        graphs = {
            'base_color': base_graph,
            'alpha': alpha_graph,
            ('roughness_gloss' if roughness_mode == 1
             else 'roughness'): roughness_graph,
            'anisotropy': anisotropy_graph,
            'anisotropy_rotation': anisotropy_rotation_graph,
            'ior': ior_graph,
            'transmission': transmission_graph,
            'coat_weight': coat_weight_graph,
            'coat_ior': coat_ior_graph,
            ('coat_roughness_gloss' if roughness_mode == 1
             else 'coat_roughness'): coat_roughness_graph,
            'coat_tint': coat_tint_graph,
            'sheen_weight': sheen_weight_graph,
            'sheen_tint': sheen_tint_graph,
            ('sheen_roughness_gloss' if roughness_mode == 1
             else 'sheen_roughness'): sheen_roughness_graph,
            'volume_absorption': volume_absorption_graph,
            'volume_scattering': volume_scattering_graph,
            'subsurface_weight': subsurface_weight_graph,
            'subsurface_radius': subsurface_radius_graph,
            'subsurface_color': subsurface_color_graph,
            'displacement': (
                parse_texture_node(parameter.get(18), 'displacement')
                if get_param_bool(values, 0x146, True) else None),
            'emission': emission_graph,
            'normal': (
                _as_bump_graph(
                    normal_graph, normal_multiplier,
                    distance=CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER)
                if normal_enabled else None),
            'coat_normal': (
                _as_bump_graph(
                    coat_normal_graph, coat_normal_multiplier,
                    distance=CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER)
                if coat_normal_enabled else None),
            'metallic': (
                parse_texture_node(parameter.get(27), 'metallic')
                if get_param_bool(values, 0x19C, True) else None),
            'specular_color': edge_color_graph,
        }
        material.set('graphs', {name: graph for name, graph in graphs.items() if graph is not None})
        material.set('max_material_type', 'CORONA_PHYSICAL')
        # Preserve Corona Physical's authored parameter domain for the
        # renderer-specific V-Ray backend.  The generic fields below are
        # intentionally Blender/Principled-ready (for example ``shinines``
        # stores an inverted roughness value), so consuming them in V-Ray
        # mode would apply the Cycles conversion a second time.  Native V-Ray
        # construction reads these values and graphs directly instead.
        corona_physical_graphs = dict(graphs)
        # Cycles needs the material multiplier folded into its Bump/Normal
        # node.  Native V-Ray has a separate BRDF distance control, so retain
        # the unscaled CoronaNormal/height graph there and apply the material
        # amount exactly once on BRDFVRayMtl.bump_amount.
        corona_physical_graphs['normal'] = normal_graph
        corona_physical_graphs['coat_normal'] = coat_normal_graph
        material.set('corona_physical_graphs', {
            name: graph for name, graph in corona_physical_graphs.items()
            if graph is not None
        })
        material.set(
            'corona_physical_bump_multiplier', normal_multiplier)
        material.set(
            'corona_physical_coat_bump_multiplier', coat_normal_multiplier)
        material.set('corona_physical_base_color', source_base)
        material.set('corona_physical_base_level', base_level)
        material.set('corona_physical_opacity_color', opacity)
        material.set('corona_physical_roughness', roughness)
        material.set('corona_physical_raw_roughness', raw_roughness)
        material.set('corona_physical_roughness_mode', roughness_mode)
        material.set('corona_physical_edge_color', edge_color)
        material.set('corona_physical_ior', base_ior)
        material.set('corona_physical_transmission', transmission)
        material.set('corona_physical_metallic', metallic)
        material.set('corona_physical_anisotropy', anisotropy)
        material.set(
            'corona_physical_anisotropy_rotation', anisotropy_rotation)
        material.set('corona_physical_coat_weight', coat_weight)
        material.set('corona_physical_coat_ior', coat_ior)
        material.set('corona_physical_coat_roughness', coat_roughness)
        material.set('corona_physical_coat_tint', coat_tint)
        material.set('corona_physical_sheen_weight', sheen_weight)
        material.set('corona_physical_sheen_tint', sheen_tint)
        material.set(
            'corona_physical_sheen_roughness', sheen_roughness)
        material.set('corona_physical_emission_color', emissive)
        material.set(
            'corona_physical_emission_strength', emission_strength)
        material.set(
            'diffuse',
            (0.85, 0.85, 0.85)
            if transmission > 1.0e-6 or transmission_graph is not None
            else source_base,
        )
        material.set('specular', edge_color)
        material.set('specular_tint', edge_color)
        material.set('shinines', 1.0 - roughness)
        material.set('glossines', 0.5)
        material.set('metallic', metallic)
        material.set('refraction', base_ior)
        material.set('opacity', opacity)
        material.set('transmission', transmission)
        material.set('anisotropy', anisotropy)
        material.set('anisotropy_rotation', anisotropy_rotation)
        material.set('coat_weight', coat_weight)
        material.set('coat_ior', coat_ior)
        material.set('coat_roughness', coat_roughness)
        material.set('coat_tint', coat_tint)
        material.set('sheen_weight', sheen_weight)
        material.set('sheen_tint', sheen_tint)
        material.set('sheen_roughness', sheen_roughness)
        material.set('volume_absorption_color', volume_absorption_color)
        material.set('volume_scattering_color', volume_scattering_color)
        material.set(
            'volume_attenuation_distance_source',
            attenuation_distance_source)
        material.set(
            'volume_attenuation_distance', attenuation_distance)
        material.set('volume_scatter_directionality', scatter_directionality)
        material.set('subsurface_weight', subsurface_weight)
        material.set('subsurface_radius', subsurface_radius)
        material.set('subsurface_color', subsurface_color)
        material.set('emissive', emissive)
        material.set('emission_strength', emission_strength)
        material.set('thin_wall', get_param_bool(values, 0xCB, False))
        material.set('opacity_cutout', get_param_bool(values, 0x7E, False))
        material.set('base_tail', base_tail)
        material.set('normal_filtering_mode', normal_filtering_mode)
    except Exception as exc:
        print("\t'CoronaPhysicalMtl' Error:", exc)
    return material


def get_legacy_material(mtl):
    material = None
    try:
        if (len(mtl) > 1):
            colors = mtl[0]
            texmap = mtl[1]
            material = Material()
            color = colors.children
            parameter = get_reference(texmap)
            bitmap = parameter.get(3)
            material.set('ambient', color[2].get_first(0x102).data)
            material.set('diffuse', color[3].get_first(0x102).data)
            material.set('specular', color[4].get_first(0x102).data)
            material.set('glossines', get_float(color[5].get_first(0x100).data)[0])
            material.set('shinines', 1.0 - get_float(color[6].get_first(0x100).data)[0])
            material.set('opacity', 1.0 - get_float(color[7].get_first(0x100).data)[0])
            if (bitmap is not None):
                texchunk = bitmap.get_first(0x5010)
                if texchunk:
                    namechunk = texchunk.get_first(0x1230)
                    if namechunk:
                        material.set('bitmap', _max_path_name(namechunk.data))
    except:
        pass
    return material


def get_arch_material(ad):
    material = Material()
    try:
        material.set('diffuse', get_rgb(ad, 0x1A))
        material.set('specular', get_color(ad, 0x05))
        material.set('shinines', get_value(ad, 0x0B))
    except:
        pass
    return material


def _find_shader_input(node, *names):
    for name in names:
        socket = node.inputs.get(name)
        if socket is not None:
            return socket
        # Blender 5.2 can expose newly-added sockets (notably Volume Weight)
        # in iteration while ``bpy_prop_collection.get()`` still returns
        # None.  Fall back to the visible name/identifier so those inputs do
        # not silently retain their zero default.
        for candidate in node.inputs:
            if (candidate.name == name
                    or getattr(candidate, 'identifier', '') == name):
                return candidate
    return None


def _layout_shader_nodes(material):
    """Create a readable, cycle-safe shader layout without a UI context.

    Branches follow their destination socket order (Base Color, Roughness,
    Normal, Displacement, and so on) instead of being alphabetically mixed in
    every column.  Estimated node heights keep large Principled, Image and
    Curve nodes from overlapping even in background imports where Blender has
    not calculated ``node.dimensions`` yet.
    """
    tree = material.node_tree
    all_nodes = tuple(tree.nodes)
    all_links = tuple(tree.links)
    node_index = {node: index for index, node in enumerate(all_nodes)}
    outgoing = {node: [] for node in all_nodes}
    for link in all_links:
        outgoing.setdefault(link.from_node, []).append(link)

    depth = {}

    def node_depth(node, visiting=None):
        if node in depth:
            return depth[node]
        visiting = set() if visiting is None else visiting
        if node in visiting:
            return 0
        visiting.add(node)
        targets = outgoing.get(node, ())
        value = (1 + max(
            node_depth(link.to_node, visiting) for link in targets)
                 if targets else 0)
        visiting.discard(node)
        depth[node] = value
        return value

    for node in all_nodes:
        node_depth(node)

    path_cache = {}

    def socket_index(collection, socket):
        try:
            return tuple(collection).index(socket)
        except (AttributeError, ValueError):
            return 999

    def branch_path(node, visiting=None):
        if node in path_cache:
            return path_cache[node]
        visiting = set() if visiting is None else visiting
        if node in visiting:
            return ((999, node_index.get(node, 0)),)
        visiting.add(node)
        candidates = []
        for link in outgoing.get(node, ()):
            target_path = branch_path(link.to_node, visiting)
            candidates.append(target_path + ((
                socket_index(link.to_node.inputs, link.to_socket),
                socket_index(link.from_node.outputs, link.from_socket),
            ),))
        visiting.discard(node)
        value = min(candidates) if candidates else ((
            0 if node.bl_idname == 'ShaderNodeOutputMaterial' else 999,
            node_index.get(node, 0),
        ),)
        path_cache[node] = value
        return value

    def estimated_height(node):
        try:
            measured = float(node.dimensions.y)
        except (AttributeError, TypeError, ValueError):
            measured = 0.0
        special = {
            'ShaderNodeBsdfPrincipled': 720.0,
            'ShaderNodeTexImage': 260.0,
            'ShaderNodeTexEnvironment': 250.0,
            'ShaderNodeRGBCurve': 260.0,
            'ShaderNodeValToRGB': 235.0,
            'ShaderNodeMapping': 180.0,
            'ShaderNodeTexCoord': 210.0,
        }.get(node.bl_idname, 0.0)
        socket_height = 46.0 + 18.0 * max(
            len(tuple(node.inputs)), len(tuple(node.outputs)), 3)
        return max(100.0, measured, special, socket_height)

    columns = {}
    for node, level in depth.items():
        columns.setdefault(level, []).append(node)
    x_by_level = {0: 720.0}
    for level in range(1, max(columns, default=0) + 1):
        nodes = columns.get(level, ())
        width = max((float(getattr(node, 'width', 140.0) or 140.0)
                     for node in nodes), default=140.0)
        x_by_level[level] = x_by_level[level - 1] - width - 100.0
    for level, nodes in columns.items():
        nodes.sort(key=lambda item: (branch_path(item), node_index[item]))
        cursor_y = 0.0
        for node in nodes:
            node.location = (x_by_level.get(level, 720.0), cursor_y)
            cursor_y -= estimated_height(node) + 70.0
    material['io_scene_max_node_arranged'] = False
    material['io_scene_max_node_arrange_status'] = 'FALLBACK'
    material['io_scene_max_node_arrange_pending'] = False


def get_image_search_roots(dirname):
    """Return safe local texture roots for a MAX file.

    A common 3ds Max package layout stores the scene in ``max/`` and its
    bitmaps in the sibling ``maps/`` or ``textures/`` directory.  The saved
    MAX path is normally an absolute path from the author's workstation, so
    searching only the MAX directory leaves valid local package textures
    falsely marked missing.  Add only conventional sibling directories; do
    not recursively search an arbitrary parent library drive.
    """
    roots = []
    seen = set()
    dirname = os.path.abspath(os.fspath(dirname)) if dirname else ""
    parent = os.path.dirname(dirname) if dirname else ""
    local_texture_roots = []
    for container in (dirname, parent):
        for name in ("maps", "map", "textures", "texture", "tex", "images"):
            candidate = os.path.join(container, name)
            if os.path.isdir(candidate):
                local_texture_roots.append(candidate)
    for root in (dirname, *local_texture_roots, *CURRENT_IMAGE_SEARCH_ROOTS):
        if not root:
            continue
        absolute = os.path.abspath(os.fspath(root))
        key = os.path.normcase(absolute)
        if key in seen:
            continue
        seen.add(key)
        roots.append(absolute)
    return tuple(roots)


def load_material_image(filename, dirname, search):
    """Load an image from the MAX folder or an archive-level search root."""
    from .material_graph import find_image_path

    resolved = find_image_path(
        filename,
        roots=get_image_search_roots(dirname),
        recursive=search,
    )
    if resolved:
        try:
            image = bpy.data.images.load(resolved, check_existing=True)
        except (OSError, RuntimeError, ValueError):
            image = None
        if image is not None:
            try:
                image["io_scene_max_source_path"] = os.path.normcase(
                    os.path.abspath(resolved))
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
            return image
    return None


def assign_legacy_material_image(shader, wrapper_name, filename, dirname,
                                 search, label, non_color=False,
                                 output_mode="color"):
    """Assign a legacy bitmap while keeping a recoverable node when missing."""

    from .material_graph import (
        BITMAP_COLOR_ROLE,
        BITMAP_KEY,
        BITMAP_NON_COLOR,
        BITMAP_PATH,
        _tag_missing_image_node,
    )

    wrapper = getattr(shader, wrapper_name)
    image = load_material_image(filename, dirname, search)
    node = wrapper.node_image
    requested = str(filename or "")
    if image is None:
        _tag_missing_image_node(
            node, requested, requested or label, non_color, output_mode)
        node.label = f"{label} | Missing Source"
        return None, node

    wrapper.image = image
    node[BITMAP_PATH] = requested
    node[BITMAP_KEY] = requested
    node[BITMAP_NON_COLOR] = bool(non_color)
    node[BITMAP_COLOR_ROLE] = "NON_COLOR" if non_color else "COLOR"
    node.label = label
    return image, node


def _vray_specular_level(color):
    """Convert a V-Ray reflection colour to Principled specular strength."""

    try:
        rgb = tuple(float(color[index]) for index in range(3))
    except (IndexError, TypeError, ValueError, OverflowError):
        rgb = (1.0, 1.0, 1.0)
    rgb = tuple(value if math.isfinite(value) else 0.0 for value in rgb)
    # Blender's Principled scalar uses 0.5 as the neutral reflection level.
    # Preserve V-Ray colour energy as Rec.709 luminance and keep Tint neutral.
    luminance = rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722
    return max(0.0, min(1.0, luminance * 0.5))


def _set_vray_principled_specular(principled, color):
    _set_node_input(principled, ('Specular IOR Level', 'Specular'),
                    _vray_specular_level(color))
    _set_node_input(principled, ('Specular Tint',), (1.0, 1.0, 1.0, 1.0))


def _vray_specular_graph_result(
        tree, result, build_result_type, renderer_name='V-Ray'):
    """Convert a renderer reflection map's colour energy into one scalar."""

    socket = result.socket
    node = result.node
    if result.semantic != 'value':
        rgb_to_bw = tree.nodes.new('ShaderNodeRGBToBW')
        rgb_to_bw['io_scene_max_operation'] = (
            '%s Reflection Luminance' % renderer_name)
        tree.links.new(socket, rgb_to_bw.inputs['Color'])
        socket = rgb_to_bw.outputs[0]
        node = rgb_to_bw
    scale = tree.nodes.new('ShaderNodeMath')
    scale['io_scene_max_operation'] = (
        '%s Reflection Level x 0.5' % renderer_name)
    scale.operation = 'MULTIPLY'
    tree.links.new(socket, scale.inputs[0])
    scale.inputs[1].default_value = 0.5
    return build_result_type(scale.outputs[0], scale, 'value')


_GLOSS_ROLE_TARGETS = {
    'roughness_gloss': 'roughness',
    'transmission_roughness_gloss': 'roughness',
    'coat_roughness_gloss': 'coat_roughness',
    'sheen_roughness_gloss': 'sheen_roughness',
}


def _gloss_result_to_roughness(tree, result, build_result_type, label):
    invert = tree.nodes.new('ShaderNodeMath')
    invert['io_scene_max_operation'] = label
    invert.operation = 'SUBTRACT'
    invert.inputs[0].default_value = 1.0
    tree.links.new(result.socket, invert.inputs[1])
    return build_result_type(invert.outputs[0], invert, 'value')


def _vray_legacy_brdf_roughness_result(
        tree, result, build_result_type, brdf_type):
    """Remap old V-Ray highlight widths to Blender's GGX control."""

    if int(brdf_type) not in {0, 1, 2}:
        return result
    remap = tree.nodes.new('ShaderNodeMath')
    remap.name = 'V-Ray Legacy BRDF Roughness'
    remap.label = 'V-Ray BRDF to GGX'
    remap['io_scene_max_operation'] = (
        'V-Ray Phong/Blinn/Ward Roughness to Blender GGX')
    remap.operation = 'SQRT'
    tree.links.new(result.socket, remap.inputs[0])
    return build_result_type(remap.outputs[0], remap, 'value')


def _legacy_renderer_brdf_roughness_result(
        tree, result, build_result_type, material):
    """Map old V-Ray highlight widths to Cycles' GGX lobe."""

    material_type = material.get('max_material_type')
    if material_type != 'VRAY':
        return result
    return _vray_legacy_brdf_roughness_result(
        tree, result, build_result_type,
        material.get('vray_brdf_type', 4))


def _corona_physical_roughness_result(
        tree, result, build_result_type, material):
    """Approximate Corona's Roughness Modulation normal filtering.

    Corona transfers unresolved normal-map variance into surface roughness.
    Blender filters the bitmap but has no equivalent shader control for that
    variance transfer.  Combining a conservative 0.18 variance floor in
    squared-roughness space prevents distant normal detail from turning into
    mirror-like highlights, while retaining every authored roughness value
    and leaving Corona's None/Linear filtering modes untouched.
    """

    if (material.get('max_material_type') != 'CORONA_PHYSICAL'
            or int(material.get('normal_filtering_mode', 0)) != 2
            or material.get('graphs', {}).get('normal') is None):
        return result
    try:
        if float(material.get('transmission', 0.0)) > 1.0e-6:
            return result
    except (TypeError, ValueError, OverflowError):
        return result

    square = tree.nodes.new('ShaderNodeMath')
    square.operation = 'MULTIPLY'
    square.label = 'Corona Roughness Modulation'
    square['io_scene_max_operation'] = 'Corona Roughness Modulation'
    tree.links.new(result.socket, square.inputs[0])
    tree.links.new(result.socket, square.inputs[1])

    variance = tree.nodes.new('ShaderNodeMath')
    variance.operation = 'ADD'
    variance.label = 'Corona Normal Variance'
    variance['io_scene_max_operation'] = 'Corona Normal Variance'
    tree.links.new(square.outputs[0], variance.inputs[0])
    variance.inputs[1].default_value = 0.18 * 0.18

    root = tree.nodes.new('ShaderNodeMath')
    root.operation = 'SQRT'
    root.label = 'Corona Roughness Modulation'
    root['io_scene_max_operation'] = 'Corona Roughness Modulation'
    tree.links.new(variance.outputs[0], root.inputs[0])

    clamp = tree.nodes.new('ShaderNodeMath')
    clamp.operation = 'MINIMUM'
    clamp.label = 'Corona Roughness Modulation'
    clamp['io_scene_max_operation'] = 'Corona Roughness Modulation'
    tree.links.new(root.outputs[0], clamp.inputs[0])
    clamp.inputs[1].default_value = 1.0
    return build_result_type(clamp.outputs[0], clamp, 'value')


def _link_corona_diffuse_roughness(tree, principled, result, material):
    """Share Corona Physical base roughness with its Oren-Nayar diffuse lobe."""

    if material.get('max_material_type') != 'CORONA_PHYSICAL':
        return
    target = _find_shader_input(principled, 'Diffuse Roughness')
    if target is not None:
        for link in tuple(target.links):
            tree.links.remove(link)
        tree.links.new(result.socket, target)


def _renderer_light_emission_result(tree, result, build_result_type, material):
    """Mask the back face of one-sided V-Ray/Corona light materials."""

    material_type = material.get('max_material_type')
    if (material_type not in {'VRAY_LIGHT', 'CORONA_LIGHT'} or
            material.get('emission_two_sided', False)):
        return result
    renderer_name = (
        'VRayLightMtl' if material_type == 'VRAY_LIGHT'
        else 'CoronaLightMtl')
    geometry = tree.nodes.new('ShaderNodeNewGeometry')
    geometry['io_scene_max_operation'] = renderer_name + ' Backfacing'
    mix = tree.nodes.new('ShaderNodeMixRGB')
    mix.blend_type = 'MIX'
    mix['io_scene_max_operation'] = renderer_name + ' One-Sided Emission'
    tree.links.new(geometry.outputs['Backfacing'], mix.inputs[0])
    tree.links.new(result.socket, mix.inputs[1])
    mix.inputs[2].default_value = (0.0, 0.0, 0.0, 1.0)
    return build_result_type(mix.outputs[0], mix, 'color')


def apply_material_graphs(obj_material, material, dirname, search, shader):
    """Connect direct-MAX texmap IR to the material's Principled shader."""
    graphs = material.get('graphs', {})
    if not graphs or obj_material.get('max_direct_graph_built'):
        return

    from .material_graph import MaterialGraphBuilder, BuildResult

    builder = MaterialGraphBuilder(
        obj_material,
        search_roots=get_image_search_roots(dirname),
        recursive_image_search=search,
        clear=False,
        preserve_original_gamma_2_2=(
            CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2),
    )
    principled = shader.node_principled_bsdf
    socket_names = {
        'base_color': ('Base Color',),
        'specular_color': ('Specular Tint', 'Specular IOR Level'),
        'specular_level': ('Specular IOR Level', 'Specular'),
        'roughness': ('Roughness',),
        'transmission': ('Transmission Weight', 'Transmission'),
        'alpha': ('Alpha',),
        'normal': ('Normal',),
        'anisotropy': ('Anisotropic IOR Level', 'Anisotropic'),
        'anisotropy_rotation': ('Anisotropic Rotation',),
        'ior': ('IOR',),
        'emission': ('Emission Color', 'Emission'),
        'subsurface_weight': ('Subsurface Weight',),
        'subsurface_radius': ('Subsurface Scale', 'Subsurface Radius'),
        'coat_weight': ('Coat Weight',),
        'coat_ior': ('Coat IOR',),
        'coat_roughness': ('Coat Roughness',),
        'coat_tint': ('Coat Tint',),
        'coat_normal': ('Coat Normal',),
        'sheen_weight': ('Sheen Weight',),
        'sheen_tint': ('Sheen Tint',),
        'sheen_roughness': ('Sheen Roughness',),
        'metallic': ('Metallic',),
    }

    built = {}
    for role, graph in graphs.items():
        if graph is None:
            continue
        if role in {'volume_absorption', 'volume_scattering'}:
            continue
        result = builder.build(graph, normalize=False)
        built[role] = result
        target_role = role
        if role == 'emission':
            result = _renderer_light_emission_result(
                obj_material.node_tree, result, BuildResult, material)
        if (role == 'specular_color' and
                material.get('max_material_type') in {'VRAY', 'CORONA_LEGACY'}):
            _set_node_input(principled, ('Specular Tint',),
                            (1.0, 1.0, 1.0, 1.0))
            result = _vray_specular_graph_result(
                obj_material.node_tree, result, BuildResult,
                ('Corona' if material.get('max_material_type') == 'CORONA_LEGACY'
                 else 'V-Ray'))
            target_role = 'specular_level'
        if role in _GLOSS_ROLE_TARGETS:
            # Principled has one shared roughness input. Prefer the source
            # lobe that drives the visible surface: refraction for glass,
            # reflection for opaque materials.
            if (role == 'transmission_roughness_gloss' and
                    'roughness_gloss' in graphs and
                    not material.get(
                        'vray_prefer_refraction_roughness', False)):
                continue
            if (role == 'roughness_gloss' and
                    'transmission_roughness_gloss' in graphs and
                    material.get(
                        'vray_prefer_refraction_roughness', False)):
                continue
            result = _gloss_result_to_roughness(
                obj_material.node_tree, result, BuildResult,
                '1 - MAX Glossiness')
            target_role = _GLOSS_ROLE_TARGETS[role]

        if target_role == 'roughness':
            result = _legacy_renderer_brdf_roughness_result(
                obj_material.node_tree, result, BuildResult, material)
            result = _corona_physical_roughness_result(
                obj_material.node_tree, result, BuildResult, material)

        if role == 'displacement':
            output = next((node for node in obj_material.node_tree.nodes
                           if node.bl_idname == 'ShaderNodeOutputMaterial'), None)
            if output is None:
                output = obj_material.node_tree.nodes.new('ShaderNodeOutputMaterial')
            displacement = obj_material.node_tree.nodes.new('ShaderNodeDisplacement')
            displacement.label = 'MAX Displacement'
            _set_node_input(
                displacement, ('Midlevel',),
                material.get('displacement_midlevel', 0.5))
            _set_node_input(
                displacement, ('Scale',),
                material.get('displacement_scale', CURRENT_BUMP_DISTANCE))
            obj_material.node_tree.links.new(result.socket, displacement.inputs['Height'])
            obj_material.node_tree.links.new(displacement.outputs['Displacement'], output.inputs['Displacement'])
            obj_material['io_scene_max_displacement'] = True
            _set_cycles_material_displacement_mode(
                obj_material, getattr(bpy.context, 'scene', None))
            continue

        names = socket_names.get(target_role)
        if names:
            target = _find_shader_input(principled, *names)
            if target is not None:
                obj_material.node_tree.links.new(result.socket, target)
                if target_role == 'roughness':
                    _link_corona_diffuse_roughness(
                        obj_material.node_tree, principled, result, material)

    if 'alpha' in built:
        try:
            obj_material.surface_render_method = 'DITHERED'
        except Exception:
            try:
                obj_material.blend_method = 'HASHED'
            except Exception:
                pass

    obj_material['max_direct_graph_built'] = True
    obj_material['max_direct_graph_roles'] = ','.join(sorted(built))
    obj_material['max_direct_graph_warnings'] = '\n'.join(builder.warnings[:32])
    obj_material['max_direct_graph_node_count'] = len(builder.created_nodes)
    print("\tdirect MAX material graph '%s': %d nodes, roles=%s" % (
        obj_material.name, len(builder.created_nodes), ','.join(sorted(built))))


def _is_cycles_scene(scene):
    """Return whether *scene* currently uses Blender's Cycles renderer."""

    try:
        return str(scene.render.engine).upper() == 'CYCLES'
    except (AttributeError, ReferenceError, TypeError, ValueError):
        return False


def _set_cycles_material_displacement_mode(material, scene, mode='BOTH'):
    """Set the imported displacement interpretation only for Cycles.

    V-Ray's 2D displacement supplements generated geometry with a normal map
    for detail below its tessellation resolution.  Cycles' ``BOTH`` mode is the
    closest renderer-native equivalent.  Other render engines retain their own
    material interpretation and are deliberately not changed here.
    """

    if material is None or not _is_cycles_scene(scene):
        return False
    mode = str(mode or 'BOTH').upper()
    if mode not in {'BUMP', 'DISPLACEMENT', 'BOTH'}:
        mode = 'BOTH'
    try:
        material.displacement_method = mode
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        try:
            material.cycles.displacement_method = mode
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            return False
    try:
        material['io_scene_max_cycles_displacement_method'] = mode
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    return True


def _cycles_45_displacement_bump_workaround_required(material):
    """Return whether Blender 4.5 needs its displacement/normal workaround.

    Blender issue #144727 produces corrupt normals when Cycles adaptive
    subdivision evaluates true displacement and a Bump node together.  The
    core fix landed in Blender 5.0 but was not backported to the 4.5 LTS line.
    Preserve full adaptive displacement everywhere else; on 4.5, only graphs
    that actually use a linked Bump node fall back to Cycles' bump-only mode.
    """

    try:
        if tuple(bpy.app.version[:2]) != (4, 5):
            return False
    except (AttributeError, TypeError, ValueError):
        return False
    try:
        if material is None or not material.use_nodes:
            return False
        tree = material.node_tree
        if tree is None:
            return False
        for node in tree.nodes:
            if node.bl_idname != 'ShaderNodeBump':
                continue
            normal = node.outputs.get('Normal')
            if normal is not None and normal.is_linked:
                return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False
    return False


def _disable_cycles_adaptive_displacement(obj):
    """Remove only MaxAsset's dedicated adaptive modifier from *obj*."""

    removed = False
    try:
        modifier = _cycles_adaptive_displacement_modifier(obj)
        if modifier is not None:
            obj.modifiers.remove(modifier)
            removed = True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    try:
        cycles_object = getattr(obj, 'cycles', None)
        if (cycles_object is not None and
                hasattr(cycles_object, 'use_adaptive_subdivision')):
            cycles_object.use_adaptive_subdivision = False
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    try:
        if CYCLES_ADAPTIVE_DISPLACEMENT_MARKER in obj:
            del obj[CYCLES_ADAPTIVE_DISPLACEMENT_MARKER]
        for key in (
                'io_scene_max_cycles_adaptive_space',
                'io_scene_max_cycles_displacement_materials'):
            if key in obj:
                del obj[key]
    except (AttributeError, KeyError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        pass
    return removed


def _material_has_max_displacement(material):
    """Return whether an imported MAX material owns a displacement output."""

    if material is None:
        return False
    try:
        if bool(material.get('io_scene_max_displacement', False)):
            return True
    except (AttributeError, ReferenceError, TypeError, ValueError):
        return False

    # Compatibility with a transfer/cache produced by an older MaxAsset build:
    # only accept a linked output on a material carrying MAX source metadata,
    # so an unrelated user-authored displacement material is never modified.
    try:
        if not (material.get('max_source_guid') or
                material.get('maxasset_material_asset')):
            return False
        if not material.use_nodes or material.node_tree is None:
            return False
        for node in material.node_tree.nodes:
            if node.bl_idname != 'ShaderNodeOutputMaterial':
                continue
            socket = node.inputs.get('Displacement')
            if socket is not None and socket.is_linked:
                return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False
    return False


def _object_max_displacement_materials(obj):
    """Return unique imported displacement materials assigned to *obj*."""

    if obj is None or getattr(obj, 'type', None) != 'MESH':
        return ()
    try:
        slots = getattr(obj.data, 'materials', ())
    except (AttributeError, ReferenceError):
        return ()
    result = []
    seen = set()
    for material in slots:
        try:
            identity = material.as_pointer()
        except (AttributeError, ReferenceError):
            identity = id(material)
        if (identity in seen or
                not _material_has_max_displacement(material)):
            continue
        seen.add(identity)
        result.append(material)
    return tuple(result)


def _cycles_adaptive_displacement_modifier(obj):
    """Find the dedicated MaxAsset adaptive modifier on one object."""

    try:
        marker = obj.get(CYCLES_ADAPTIVE_DISPLACEMENT_MARKER, '')
        if isinstance(marker, str) and marker:
            modifier = obj.modifiers.get(marker)
            if modifier is not None and modifier.type == 'SUBSURF':
                return modifier
        # Compatibility for an object imported before the object-level marker
        # was introduced.  The dedicated name is intentionally more specific
        # than Blender's default "Subdivision" modifier name.
        modifier = obj.modifiers.get(
            CYCLES_ADAPTIVE_DISPLACEMENT_MODIFIER_NAME)
        return (
            modifier if modifier is not None and modifier.type == 'SUBSURF'
            else None)
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return None


def _move_modifier_to_end(obj, modifier):
    """Keep displacement dicing after the complete imported modifier stack."""

    try:
        index = obj.modifiers.find(modifier.name)
        last = len(obj.modifiers) - 1
        if 0 <= index < last:
            obj.modifiers.move(index, last)
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass


def configure_cycles_adaptive_displacement(scene, objects):
    """Enable render-time linear micropolygon dicing on imported MAX meshes.

    The operation is deliberately renderer-gated and idempotent.  It neither
    changes Eevee objects nor V-Ray for Blender graphs.  Pixel-space dicing is
    used for ordinary objects; shared mesh instances use Blender 5.x's object-
    space mode because Cycles otherwise dices all instances from the source
    object's camera distance.  Existing scene dicing rates and subdivision
    limits remain untouched so this import step cannot silently raise a user's
    global memory budget.
    """

    report = {
        'renderer': (
            str(getattr(getattr(scene, 'render', None), 'engine', '') or '')),
        'objects': 0,
        'materials': 0,
        'created_modifiers': 0,
        'reused_modifiers': 0,
        'removed_modifiers': 0,
        'compatibility_fallback_objects': 0,
        'compatibility_fallback_materials': 0,
        'compatibility_warnings': [],
        'errors': [],
    }
    if not _is_cycles_scene(scene):
        return report

    unique_objects = []
    seen_objects = set()
    for obj in objects or ():
        try:
            identity = obj.as_pointer()
        except (AttributeError, ReferenceError):
            identity = id(obj)
        if identity in seen_objects:
            continue
        seen_objects.add(identity)
        unique_objects.append(obj)

    seen_materials = set()
    for obj in unique_objects:
        materials = _object_max_displacement_materials(obj)
        if not materials:
            continue
        adaptive_materials = []
        fallback_materials = []
        for material in materials:
            fallback = _cycles_45_displacement_bump_workaround_required(
                material)
            if fallback:
                fallback_materials.append(material)
            else:
                adaptive_materials.append(material)
            try:
                identity = material.as_pointer()
            except (AttributeError, ReferenceError):
                identity = id(material)
            if identity not in seen_materials:
                seen_materials.add(identity)
                mode = 'BUMP' if fallback else 'BOTH'
                if _set_cycles_material_displacement_mode(
                        material, scene, mode):
                    report['materials'] += 1
                if fallback:
                    report['compatibility_fallback_materials'] += 1
                    try:
                        material[
                            'io_scene_max_cycles_45_displacement_bump_workaround'
                        ] = 'BUMP_ONLY'
                    except (AttributeError, ReferenceError, RuntimeError,
                            TypeError, ValueError):
                        pass
                else:
                    try:
                        key = (
                            'io_scene_max_cycles_45_'
                            'displacement_bump_workaround')
                        if key in material:
                            del material[key]
                    except (AttributeError, KeyError, ReferenceError,
                            RuntimeError, TypeError, ValueError):
                        pass

        if fallback_materials:
            names = ','.join(material.name for material in fallback_materials)
            try:
                obj[
                    'io_scene_max_cycles_45_displacement_bump_workaround'
                ] = names
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
            if not adaptive_materials:
                if _disable_cycles_adaptive_displacement(obj):
                    report['removed_modifiers'] += 1
                report['compatibility_fallback_objects'] += 1
                report['compatibility_warnings'].append(
                    '%s: Blender 4.5 Cycles uses bump-only displacement for '
                    '%s to avoid core issue #144727' % (obj.name, names))
                continue
        else:
            try:
                key = 'io_scene_max_cycles_45_displacement_bump_workaround'
                if key in obj:
                    del obj[key]
            except (AttributeError, KeyError, ReferenceError, RuntimeError,
                    TypeError, ValueError):
                pass

        try:
            modifier = _cycles_adaptive_displacement_modifier(obj)
            created = modifier is None
            if created:
                modifier = obj.modifiers.new(
                    CYCLES_ADAPTIVE_DISPLACEMENT_MODIFIER_NAME, 'SUBSURF')
                modifier.subdivision_type = 'SIMPLE'
                modifier.levels = 0
                modifier.render_levels = 0
                try:
                    modifier.uv_smooth = 'NONE'
                except (AttributeError, TypeError, ValueError):
                    pass

            # Blender 5.0 moved adaptive settings from Object.cycles onto the
            # Subdivision modifier.  Keep the fallback for the add-on's 4.2
            # minimum version without making non-Cycles scenes experimental.
            if hasattr(modifier, 'use_adaptive_subdivision'):
                modifier.use_adaptive_subdivision = True
                shared_mesh = bool(getattr(obj.data, 'users', 1) > 1)
                if shared_mesh and hasattr(modifier, 'adaptive_space'):
                    modifier.adaptive_space = 'OBJECT'
                    obj['io_scene_max_cycles_adaptive_space'] = 'OBJECT'
                else:
                    if hasattr(modifier, 'adaptive_space'):
                        modifier.adaptive_space = 'PIXEL'
                    if hasattr(modifier, 'adaptive_pixel_size'):
                        modifier.adaptive_pixel_size = (
                            CYCLES_ADAPTIVE_DISPLACEMENT_PIXEL_SIZE)
                    obj['io_scene_max_cycles_adaptive_space'] = 'PIXEL'
            else:
                cycles_object = getattr(obj, 'cycles', None)
                if cycles_object is None:
                    raise RuntimeError(
                        'Cycles adaptive subdivision is unavailable')
                cycles_object.use_adaptive_subdivision = True
                cycles_scene = getattr(scene, 'cycles', None)
                if (cycles_scene is not None and
                        hasattr(cycles_scene, 'feature_set')):
                    cycles_scene.feature_set = 'EXPERIMENTAL'
                obj['io_scene_max_cycles_adaptive_space'] = 'LEGACY_PIXEL'

            modifier.show_render = True
            modifier.show_viewport = True
            _move_modifier_to_end(obj, modifier)
            obj[CYCLES_ADAPTIVE_DISPLACEMENT_MARKER] = modifier.name
            obj['io_scene_max_cycles_displacement_materials'] = ','.join(
                material.name for material in adaptive_materials)
            if fallback_materials:
                report['compatibility_fallback_objects'] += 1
                report['compatibility_warnings'].append(
                    '%s: Blender 4.5 Cycles uses bump-only displacement for '
                    '%s to avoid core issue #144727' % (
                        obj.name, ','.join(
                            material.name for material in fallback_materials)))
            report['objects'] += 1
            report[
                'created_modifiers' if created else 'reused_modifiers'] += 1
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError) as exc:
            message = "%s: %s" % (getattr(obj, 'name', '<mesh>'), exc)
            report['errors'].append(message)
            try:
                obj['max_conversion_warnings'] = (
                    str(obj.get('max_conversion_warnings', '')) +
                    (' | ' if obj.get('max_conversion_warnings') else '') +
                    'Cycles adaptive displacement: ' + str(exc))
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass

    try:
        scene['io_scene_max_cycles_adaptive_displacement_objects'] = int(
            report['objects'])
        scene['io_scene_max_cycles_45_displacement_bump_fallback_objects'] = (
            int(report['compatibility_fallback_objects']))
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    return report


def _set_node_input(node, names, value):
    socket = _find_shader_input(node, *names)
    if socket is not None:
        try:
            socket.default_value = value
        except (TypeError, ValueError):
            pass
    return socket


def _principled_color(value, default=(1.0, 1.0, 1.0)):
    try:
        rgb = tuple(float(value[index]) for index in range(3))
    except (IndexError, TypeError, ValueError, OverflowError):
        rgb = tuple(default[:3])
    return rgb + (1.0,)


def _apply_renderer_principled_defaults(principled, material):
    """Apply renderer controls which PrincipledBSDFWrapper does not expose."""

    scalar_inputs = {
        'anisotropy': ('Anisotropic IOR Level', 'Anisotropic'),
        'anisotropy_rotation': ('Anisotropic Rotation',),
        'coat_weight': ('Coat Weight',),
        'coat_ior': ('Coat IOR',),
        'coat_roughness': ('Coat Roughness',),
        'sheen_weight': ('Sheen Weight',),
        'sheen_roughness': ('Sheen Roughness',),
        'subsurface_weight': ('Subsurface Weight',),
        'subsurface_radius': ('Subsurface Scale', 'Subsurface Radius'),
    }
    color_inputs = {
        'specular_tint': ('Specular Tint',),
        'coat_tint': ('Coat Tint',),
        'sheen_tint': ('Sheen Tint',),
    }
    for key, names in scalar_inputs.items():
        value = material.get(key, None)
        if value is not None:
            _set_node_input(principled, names, value)
    for key, names in color_inputs.items():
        value = material.get(key, None)
        if value is not None:
            _set_node_input(principled, names, _principled_color(value))


def _apply_corona_physical_volume(
        owner, material, *, builder=None, dirname='', search=True):
    """Translate Corona absorption/scattering into a Blender volume.

    Corona stores attenuation distance in the material/scene unit. The IR
    converts that distance to metres before this function is called. Blender
    and Corona do not have the same numeric volume response, so retain the
    authored distance as metadata and apply the measured density calibration
    separately.
    """

    if material.get('max_material_type') not in {
            'CORONA_PHYSICAL', 'CORONA_LEGACY'}:
        return None
    try:
        transmission = float(material.get('transmission', 0.0))
        distance = float(material.get(
            'volume_attenuation_distance', 0.0))
    except (TypeError, ValueError, OverflowError):
        return None
    if (not math.isfinite(distance) or distance <= 1.0e-9
            or transmission <= 1.0e-6):
        return None

    tree = getattr(owner, 'node_tree', None)
    if tree is None:
        return None
    output = next((
        node for node in tree.nodes
        if node.bl_idname == 'ShaderNodeOutputMaterial'), None)
    if output is None:
        output = tree.nodes.new('ShaderNodeOutputMaterial')
    volume_socket = output.inputs.get('Volume')
    if volume_socket is None:
        return None

    # Rebuilding one wrapper must not stack duplicate volume shaders.
    for link in tuple(volume_socket.links):
        tree.links.remove(link)
    for node in tuple(tree.nodes):
        if node.get('io_scene_max_corona_volume_node'):
            tree.nodes.remove(node)

    density = min(
        1.0e6, CORONA_VOLUME_DENSITY_CALIBRATION / distance)
    absorption_color = _principled_color(
        material.get('volume_absorption_color', (0.5, 0.5, 0.5)))
    scattering_color = _principled_color(
        material.get('volume_scattering_color', (0.0, 0.0, 0.0)),
        (0.0, 0.0, 0.0))

    absorption = tree.nodes.new('ShaderNodeVolumeAbsorption')
    absorption['io_scene_max_corona_volume_node'] = True
    absorption['io_scene_max_attenuation_distance_m'] = distance
    absorption['io_scene_max_density_calibration'] = (
        CORONA_VOLUME_DENSITY_CALIBRATION)
    absorption.inputs['Color'].default_value = absorption_color
    absorption.inputs['Density'].default_value = density
    absorption_weight = _find_shader_input(absorption, 'Weight')
    if absorption_weight is not None:
        absorption_weight.default_value = 1.0
    volume_output = absorption.outputs.get('Volume')

    graphs = material.get('graphs', {})
    absorption_graph = graphs.get('volume_absorption')
    scattering_graph = graphs.get('volume_scattering')
    if absorption_graph is not None or scattering_graph is not None:
        if builder is None:
            from .material_graph import MaterialGraphBuilder
            builder = MaterialGraphBuilder(
                owner,
                search_roots=get_image_search_roots(dirname),
                recursive_image_search=search,
                clear=False,
                preserve_original_gamma_2_2=(
                    CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2),
            )
        if absorption_graph is not None:
            result = builder.build(absorption_graph, normalize=False)
            tree.links.new(result.socket, absorption.inputs['Color'])

    if (max(scattering_color[:3]) > 1.0e-6
            or scattering_graph is not None):
        scattering = tree.nodes.new('ShaderNodeVolumeScatter')
        scattering['io_scene_max_corona_volume_node'] = True
        scattering.inputs['Color'].default_value = scattering_color
        scattering.inputs['Density'].default_value = density
        scattering_weight = _find_shader_input(scattering, 'Weight')
        if scattering_weight is not None:
            scattering_weight.default_value = 1.0
        anisotropy = scattering.inputs.get('Anisotropy')
        if anisotropy is not None:
            anisotropy.default_value = float(material.get(
                'volume_scatter_directionality', 0.0))
        if scattering_graph is not None:
            result = builder.build(scattering_graph, normalize=False)
            tree.links.new(result.socket, scattering.inputs['Color'])
        add_shader = tree.nodes.new('ShaderNodeAddShader')
        add_shader['io_scene_max_corona_volume_node'] = True
        tree.links.new(volume_output, add_shader.inputs[0])
        tree.links.new(scattering.outputs['Volume'], add_shader.inputs[1])
        volume_output = add_shader.outputs[0]

    if volume_output is not None:
        tree.links.new(volume_output, volume_socket)
    try:
        owner['max_corona_volume_enabled'] = True
        owner['max_corona_attenuation_distance_m'] = distance
        owner['max_corona_absorption_color'] = tuple(absorption_color[:3])
        owner['max_corona_scattering_color'] = tuple(scattering_color[:3])
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    return absorption


def _vray_separate_refraction_shader(tree, principled, material):
    """Rebuild renderer-independent diffuse/refraction lobes.

    Principled uses Base Color to tint both lobes.  A dark V-Ray diffuse swatch
    therefore makes otherwise clear/grey refraction almost black in Blender.
    For an unmapped refraction amount, keep the authored diffuse on an opaque
    Principled shader and mix it with a second Principled transmission lobe.
    This keeps both lobes in Blender's native Principled model instead of
    mixing a Glass BSDF with a Principled BSDF.
    """

    material_type = material.get('max_material_type')
    if material_type not in {'VRAY', 'CORONA_LEGACY'}:
        return principled.outputs.get('BSDF')
    graphs = material.get('graphs', {})
    if graphs.get('transmission') is not None:
        return principled.outputs.get('BSDF')
    try:
        transmission = max(0.0, min(
            1.0, float(material.get('transmission', 0.0))))
    except (TypeError, ValueError, OverflowError):
        transmission = 0.0
    if transmission <= 1.0e-6:
        return principled.outputs.get('BSDF')

    if material_type == 'CORONA_LEGACY':
        renderer_label = 'Corona'
        diffuse = material.get(
            'corona_diffuse_color',
            material.get('diffuse', (0.8, 0.8, 0.8)))
        refraction = material.get(
            'corona_refraction_color', (1.0, 1.0, 1.0))
    else:
        renderer_label = 'V-Ray'
        diffuse = material.get(
            'vray_source_diffuse',
            material.get('diffuse', (0.8, 0.8, 0.8)))
        refraction = material.get(
            'vray_refraction_color', (1.0, 1.0, 1.0))
    try:
        diffuse = tuple(max(0.0, min(1.0, float(value)))
                        for value in diffuse[:3])
        refraction = tuple(max(0.0, min(1.0, float(value)))
                           for value in refraction[:3])
    except (TypeError, ValueError, OverflowError):
        return principled.outputs.get('BSDF')
    if len(diffuse) < 3 or len(refraction) < 3:
        return principled.outputs.get('BSDF')
    refraction_level = max(refraction)
    tint = (
        tuple(value / refraction_level for value in refraction)
        if refraction_level > 1.0e-8 else (1.0, 1.0, 1.0))

    _set_node_input(principled, ('Base Color',), diffuse + (1.0,))
    _set_node_input(
        principled, ('Transmission Weight', 'Transmission'), 0.0)
    refraction_shader = tree.nodes.new('ShaderNodeBsdfPrincipled')
    refraction_shader.name = refraction_shader.label = (
        f'{renderer_label} Refraction')
    _set_node_input(refraction_shader, ('Base Color',), tint + (1.0,))
    _set_node_input(
        refraction_shader, ('Transmission Weight', 'Transmission'), 1.0)
    _set_node_input(
        refraction_shader, ('Roughness',),
        1.0 - material.get('shinines', 1.0))
    _set_node_input(
        refraction_shader, ('IOR',), material.get('refraction', 1.45))
    principled_normal = _find_shader_input(principled, 'Normal')
    refraction_normal = _find_shader_input(refraction_shader, 'Normal')
    if (principled_normal is not None and principled_normal.is_linked and
            refraction_normal is not None):
        tree.links.new(
            principled_normal.links[0].from_socket, refraction_normal)

    # A single saved glossiness map drives both MAX lobes in this constant
    # refraction path.  Preserve the existing roughness graph rather than
    # replacing it with only the static fallback value above.
    principled_roughness = _find_shader_input(principled, 'Roughness')
    refraction_roughness = _find_shader_input(
        refraction_shader, 'Roughness')
    if (principled_roughness is not None and principled_roughness.is_linked
            and refraction_roughness is not None):
        tree.links.new(
            principled_roughness.links[0].from_socket,
            refraction_roughness)

    mix = tree.nodes.new('ShaderNodeMixShader')
    mix.name = mix.label = f'{renderer_label} Diffuse / Refraction'
    mix.inputs[0].default_value = transmission
    tree.links.new(principled.outputs['BSDF'], mix.inputs[1])
    tree.links.new(refraction_shader.outputs['BSDF'], mix.inputs[2])
    material.set('vray_separate_refraction_lobe', True)
    material.set('renderer_separate_refraction_lobe', True)
    material.set(
        'vray_refraction_lobe_type', 'PRINCIPLED_TRANSMISSION')
    material.set('vray_refraction_display_color', tuple(
        diffuse[index] * (1.0 - transmission) + tint[index] * transmission
        for index in range(3)))
    owner = getattr(tree, 'id_data', None)
    display_color = material.get('vray_refraction_display_color')
    if owner is not None and display_color is not None:
        try:
            owner.diffuse_color[:3] = display_color
            owner['max_vray_separate_refraction_lobe'] = True
            owner['max_vray_source_diffuse'] = diffuse
            owner['max_vray_refraction_tint'] = tint
            owner['max_vray_refraction_lobe_type'] = (
                'PRINCIPLED_TRANSMISSION')
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return mix.outputs[0]


def _enable_material_alpha(material):
    try:
        material.surface_render_method = 'DITHERED'
    except Exception:
        try:
            material.blend_method = 'HASHED'
        except Exception:
            pass


def _decode_leaf_material(mat):
    """Decode one non-wrapper MAX material without assigning it to an object."""
    uid = get_guid(mat)
    refs = get_references(mat)
    if uid == CORO_MTL:
        return get_corona_material(refs)
    if uid == VRAY_MTL:
        return get_vray_material(get_reference(mat))
    if uid == VRAY_LIGHT_MTL:
        result = Material()
        parameter = refs[0] if refs else None
        color = get_param_vector(parameter, 0x00, (1.0, 1.0, 1.0))
        multiplier = max(0.0, get_param_float(parameter, 0x01, 1.0))
        # VRayLightMtl's enabled texture replaces the colour swatch. Keep a
        # constant graph when it is absent so one-sided emission and optional
        # opacity multiplication use the same path in Blender.
        emission_graph = {
            'type': 'color',
            'name': 'VRayLightMtl',
            'value': tuple(color[:3]) + (1.0,),
        }
        color_map = refs[1] if len(refs) > 1 else None
        if color_map is not None and get_param_bool(parameter, 0x03, True):
            emission_graph = parse_texture_node(color_map, 'emission')
        opacity_map = refs[2] if len(refs) > 2 else None
        opacity_graph = None
        if opacity_map is not None and get_param_bool(parameter, 0x06, True):
            opacity_graph = parse_texture_node(opacity_map, 'opacity')
        multiply_by_opacity = get_param_bool(parameter, 0x07, False)
        if multiply_by_opacity and opacity_graph is not None:
            emission_graph = {
                'type': 'mix',
                'name': 'VRayLightMtl',
                'a': (0.0, 0.0, 0.0, 1.0),
                'b': emission_graph,
                'factor': opacity_graph,
                'blend': 'MIX',
            }
        graphs = {'emission': emission_graph}
        if opacity_graph is not None:
            graphs['alpha'] = opacity_graph
        result.set('graphs', graphs)
        result.set('max_material_type', 'VRAY_LIGHT')
        result.set('diffuse', (0.0, 0.0, 0.0))
        result.set('specular', (0.0, 0.0, 0.0))
        result.set('glossines', 0.0)
        result.set('shinines', 0.0)
        result.set('refraction', 1.45)
        result.set('metallic', 0.0)
        result.set('emissive', color)
        result.set('emission_strength', multiplier)
        result.set('opacity', 1.0)
        result.set(
            'emission_multiply_by_opacity',
            multiply_by_opacity)
        result.set(
            'emission_compensate_exposure',
            get_param_bool(parameter, 0x04, False))
        result.set(
            'emission_direct_illumination',
            get_param_bool(parameter, 0x0C, False))
        result.set(
            'emission_two_sided',
            get_param_bool(parameter, 0x0E, False))
        return result
    if uid == COPHY_MTL:
        return get_corophysical_material(refs)
    if uid == 0x0002:
        return get_standard_material(refs)
    if uid == 0x0006:
        return get_legacy_material(refs)
    if uid == PHYS_MTL:
        return get_physical_material(refs)
    if uid == RAYT_MTL:
        return get_raytrace_material(refs)
    if uid == SURF_MTL and refs:
        return get_standard_surface(get_references(refs[0]))
    if uid in {HAIR_MTL, SKIN_MTL}:
        return get_skinhair_material(refs)
    if uid == CORO_LIGHT_MTL:
        result = Material()
        parameter = refs[0] if refs else None
        maps = get_references(parameter)
        color = get_param_vector(parameter, 0x71, (1.0, 1.0, 1.0))
        intensity = max(0.0, get_param_float(parameter, 0x6E, 1.0))
        # Corona's Emit Light switch controls whether the material illuminates
        # other objects.  Even when it is disabled, the light material remains
        # visible to the camera/reflections with its map, colour and intensity.
        # Do not drop the surface emission graph when that switch is off.
        emit_light = get_param_bool(parameter, 0xA2, True)
        emission_graph = {
            'type': 'color',
            'name': 'CoronaLightMtl',
            'value': tuple(color[:3]) + (1.0,),
        }
        if maps and maps[0] is not None and get_param_bool(parameter, 0x70, True):
            emission_graph = parse_texture_node(maps[0], 'emission')
        graphs = {'emission': emission_graph}
        if len(maps) > 1 and maps[1] is not None and get_param_bool(parameter, 0x97, True):
            graphs['alpha'] = parse_texture_node(maps[1], 'opacity')
        result.set('graphs', graphs)
        result.set('max_material_type', 'CORONA_LIGHT')
        result.set('diffuse', (0.0, 0.0, 0.0))
        result.set('specular', (1.0, 1.0, 1.0))
        result.set('glossines', 0.0)
        result.set('shinines', 0.5)
        result.set('refraction', 1.5)
        result.set('metallic', 0.0)
        result.set('emissive', color)
        result.set('emission_strength', intensity)
        result.set('emission_cast_light', emit_light)
        result.set(
            'emission_two_sided',
            get_param_bool(parameter, 0xA8, False))
        result.set(
            'emission_directionality',
            max(0.0, min(1.0, get_param_float(parameter, 0xA3, 0.0))))
        result.set('opacity', 1.0)
        return result
    return None


def _build_principled_leaf(owner, material, dirname, search, label,
                           builder=None):
    """Build a decoded leaf material inside an owning wrapper node tree."""
    from .material_graph import MaterialGraphBuilder, BuildResult

    tree = owner.node_tree
    principled = tree.nodes.new('ShaderNodeBsdfPrincipled')
    principled.label = label
    diffuse = _material_static_base_color(
        material, material.get('diffuse', (0.8, 0.8, 0.8)))
    try:
        owner.diffuse_color[:3] = diffuse[:3]
    except (AttributeError, TypeError, ValueError):
        pass
    _set_node_input(principled, ('Base Color',), tuple(diffuse[:3]) + (1.0,))
    _set_node_input(principled, ('Metallic',), material.get('metallic', 0.0))
    _set_node_input(principled, ('Roughness',), 1.0 - material.get('shinines', 0.6))
    _set_node_input(principled, ('IOR',), material.get('refraction', 1.45))
    _set_node_input(principled, ('Alpha',), material.get('opacity', 1.0))
    _set_node_input(
        principled, ('Transmission Weight', 'Transmission'),
        material.get('transmission', 0.0))
    if material.get('max_material_type') in {'VRAY', 'CORONA_LEGACY'}:
        _set_vray_principled_specular(
            principled, material.get('specular', (1.0, 1.0, 1.0)))
    emission = material.get('emissive', (0.0, 0.0, 0.0))
    _set_node_input(principled, ('Emission Color', 'Emission'), tuple(emission[:3]) + (1.0,))
    _set_node_input(principled, ('Emission Strength',), material.get('emission_strength', 0.0))
    _apply_renderer_principled_defaults(principled, material)
    if material.get('opacity', 1.0) < 1.0 - 1.0e-6:
        _enable_material_alpha(owner)

    if builder is None:
        builder = MaterialGraphBuilder(
            owner,
            search_roots=get_image_search_roots(dirname),
            recursive_image_search=search,
            clear=False,
            preserve_original_gamma_2_2=(
                CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2),
        )
    socket_names = {
        'base_color': ('Base Color',),
        'specular_color': ('Specular Tint', 'Specular IOR Level'),
        'specular_level': ('Specular IOR Level', 'Specular'),
        'roughness': ('Roughness',),
        'transmission': ('Transmission Weight', 'Transmission'),
        'alpha': ('Alpha',),
        'normal': ('Normal',),
        'anisotropy': ('Anisotropic IOR Level', 'Anisotropic'),
        'anisotropy_rotation': ('Anisotropic Rotation',),
        'ior': ('IOR',),
        'emission': ('Emission Color', 'Emission'),
        'subsurface_weight': ('Subsurface Weight',),
        'subsurface_radius': ('Subsurface Scale', 'Subsurface Radius'),
        'coat_weight': ('Coat Weight',),
        'coat_ior': ('Coat IOR',),
        'coat_roughness': ('Coat Roughness',),
        'coat_tint': ('Coat Tint',),
        'coat_normal': ('Coat Normal',),
        'sheen_weight': ('Sheen Weight',),
        'sheen_tint': ('Sheen Tint',),
        'sheen_roughness': ('Sheen Roughness',),
        'metallic': ('Metallic',),
    }
    for role, graph in material.get('graphs', {}).items():
        if (graph is None or role == 'displacement'
                or role in {'volume_absorption', 'volume_scattering'}):
            continue
        result = builder.build(graph, normalize=False)
        target_role = role
        if role == 'emission':
            result = _renderer_light_emission_result(
                tree, result, BuildResult, material)
        if (role == 'specular_color' and
                material.get('max_material_type') in {'VRAY', 'CORONA_LEGACY'}):
            _set_node_input(principled, ('Specular Tint',),
                            (1.0, 1.0, 1.0, 1.0))
            result = _vray_specular_graph_result(
                tree, result, BuildResult,
                ('Corona' if material.get('max_material_type') == 'CORONA_LEGACY'
                 else 'V-Ray'))
            target_role = 'specular_level'
        if role in _GLOSS_ROLE_TARGETS:
            graphs = material.get('graphs', {})
            if (role == 'transmission_roughness_gloss' and
                    'roughness_gloss' in graphs and
                    not material.get(
                        'vray_prefer_refraction_roughness', False)):
                continue
            if (role == 'roughness_gloss' and
                    'transmission_roughness_gloss' in graphs and
                    material.get(
                        'vray_prefer_refraction_roughness', False)):
                continue
            result = _gloss_result_to_roughness(
                tree, result, BuildResult, '1 - MAX Glossiness')
            target_role = _GLOSS_ROLE_TARGETS[role]
        if target_role == 'roughness':
            result = _legacy_renderer_brdf_roughness_result(
                tree, result, BuildResult, material)
            result = _corona_physical_roughness_result(
                tree, result, BuildResult, material)
        names = socket_names.get(target_role)
        target = _find_shader_input(principled, *names) if names else None
        if target is not None:
            tree.links.new(result.socket, target)
            if target_role == 'roughness':
                _link_corona_diffuse_roughness(
                    tree, principled, result, material)
    _apply_corona_physical_volume(
        owner, material, builder=builder, dirname=dirname, search=search)
    return _vray_separate_refraction_shader(
        tree, principled, material), builder


def _build_max_shader(owner, mat, dirname, search, visiting=None,
                      graph_builder=None):
    """Recursively convert a MAX material wrapper to one Blender shader socket."""
    if graph_builder is None:
        from .material_graph import MaterialGraphBuilder
        graph_builder = MaterialGraphBuilder(
            owner,
            search_roots=get_image_search_roots(dirname),
            recursive_image_search=search,
            clear=False,
            preserve_original_gamma_2_2=(
                CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2),
        )
    if visiting is None:
        visiting = set()
    if mat is None:
        return None, []
    if id(mat) in visiting:
        return None, [
            'Cyclic MAX material reference: %s' %
            get_chunk_display_name(mat)
        ]
    visiting.add(id(mat))
    uid = get_guid(mat)
    tree = owner.node_tree
    warnings = []
    try:
        if uid == VRAY_OVERRIDE_MTL:
            # VRayOverrideMtl serializes [ParamBlock2, Base, GI, Reflection,
            # Refraction, Shadow].  Blender's Light Path node exposes the same
            # broad ray categories, so retain the visible Base shader and
            # switch to each enabled override for the corresponding ray type.
            parameter, material_slots = get_vray_override_material_slots(mat)
            base = material_slots[0]
            if base is None:
                return None, ['VRayOverrideMtl has no Base material']
            labels = ('base', 'gi', 'reflection', 'refraction', 'shadow')
            for index, label in enumerate(labels):
                reference = material_slots[index]
                enabled = get_param_bool(
                    parameter, index * 2 + 1, reference is not None)
                owner['max_vray_override_' + label + '_enabled'] = enabled
                if reference is not None:
                    owner['max_vray_override_' + label] = (
                        get_chunk_display_name(reference))
            owner['max_source_material_type'] = 'VRAY_OVERRIDE'
            shader, child_warnings = _build_max_shader(
                owner, base, dirname, search, visiting, graph_builder)
            warnings.extend(child_warnings)
            if shader is None:
                return None, warnings

            # Use Reflection Ray instead of Glossy Ray: Blender considers some
            # glossy transmission paths glossy as well, while V-Ray has a
            # separate Refraction override.  Later branches intentionally win
            # if a renderer reports overlapping ray flags; Shadow is last.
            ray_slots = (
                ('gi', 1, 0x03, ('Is Diffuse Ray',)),
                ('reflection', 2, 0x05,
                 ('Is Reflection Ray', 'Is Glossy Ray')),
                ('refraction', 3, 0x07, ('Is Transmission Ray',)),
                ('shadow', 4, 0x09, ('Is Shadow Ray',)),
            )
            light_path = None
            built_overrides = []
            for label, ref_index, enabled_id, output_names in ray_slots:
                reference = material_slots[ref_index]
                if (reference is None
                        or not get_param_bool(parameter, enabled_id, True)
                        or reference is base):
                    continue
                override_shader, override_warnings = _build_max_shader(
                    owner, reference, dirname, search, visiting, graph_builder)
                warnings.extend(override_warnings)
                if override_shader is None:
                    continue
                if light_path is None:
                    light_path = tree.nodes.new('ShaderNodeLightPath')
                    light_path.label = 'VRayOverrideMtl'
                factor = next((
                    light_path.outputs.get(name) for name in output_names
                    if light_path.outputs.get(name) is not None
                ), None)
                if factor is None:
                    warnings.append(
                        'VRayOverrideMtl %s ray is unsupported by this Blender '
                        'version' % label)
                    continue
                mix = tree.nodes.new('ShaderNodeMixShader')
                mix.label = 'VRayOverrideMtl ' + label.title()
                tree.links.new(factor, mix.inputs[0])
                tree.links.new(shader, mix.inputs[1])
                tree.links.new(override_shader, mix.inputs[2])
                shader = mix.outputs[0]
                built_overrides.append(label)

            if built_overrides:
                owner['max_vray_override_ray_switch'] = ','.join(
                    built_overrides)
                warnings.insert(
                    0,
                    'VRayOverrideMtl ray-specific materials use Blender Light '
                    'Path equivalents')
            return shader, warnings

        if uid == VRAY_MTL_WRAPPER:
            wrapped = next((
                reference for reference in reversed(get_references(mat))
                if reference is not None and get_guid(reference) == VRAY_MTL
            ), None)
            if wrapped is None:
                return None, ['VRayMtlWrapper has no VRayMtl source']
            shader, child_warnings = _build_max_shader(
                owner, wrapped, dirname, search, visiting, graph_builder)
            return shader, [
                'VRayMtlWrapper render-only overrides were omitted'
            ] + child_warnings

        if uid == BLEND_MTL:
            # Standard MAX Blend stores [ParamBlock2, Material 1,
            # Material 2, Mask].  Treating it as unsupported used to remove
            # the whole sub-material from Multi/Sub, shifting every following
            # face material ID onto the wrong Blender slot.
            source_label = (
                get_chunk_display_name(mat)
                or get_cls_name(mat).strip("'") or 'Blend')
            refs = get_references(mat)
            parameter = refs[0] if refs else None
            first = refs[1] if len(refs) > 1 else None
            second = refs[2] if len(refs) > 2 else None
            mask = refs[3] if len(refs) > 3 else None
            first_socket, first_warnings = _build_max_shader(
                owner, first, dirname, search, visiting, graph_builder)
            second_socket, second_warnings = _build_max_shader(
                owner, second, dirname, search, visiting, graph_builder)
            warnings.extend(first_warnings + second_warnings)
            if first_socket is None:
                return second_socket, warnings
            if second_socket is None:
                return first_socket, warnings

            mix = tree.nodes.new('ShaderNodeMixShader')
            mix.name = source_label
            mix.label = 'Blend'
            mix['io_scene_max_operation'] = 'MAX Blend Material'
            factor_socket = None
            if mask is not None and get_param_bool(parameter, 0x0A, True):
                warning_start = len(graph_builder.warnings)
                mask_result = graph_builder.build(
                    parse_texture_node(mask, 'mask'), normalize=False)
                factor_socket = mask_result.socket
                warnings.extend(graph_builder.warnings[warning_start:])
                if get_param_bool(parameter, 0x03, False):
                    lower = max(0.0, min(1.0, get_param_float(
                        parameter, 0x01, 0.25)))
                    upper = max(lower + 1.0e-6, min(1.0, get_param_float(
                        parameter, 0x02, 0.75)))
                    curve = tree.nodes.new('ShaderNodeMapRange')
                    curve.name = source_label + ' Mix Curve'
                    curve.label = 'Blend Curve'
                    curve.interpolation_type = 'SMOOTHERSTEP'
                    curve.inputs['From Min'].default_value = lower
                    curve.inputs['From Max'].default_value = upper
                    curve.inputs['To Min'].default_value = 0.0
                    curve.inputs['To Max'].default_value = 1.0
                    tree.links.new(factor_socket, curve.inputs['Value'])
                    factor_socket = curve.outputs['Result']
            if factor_socket is not None:
                tree.links.new(factor_socket, mix.inputs[0])
            else:
                amount = get_param_float(parameter, 0x00, 0.0)
                if abs(amount) > 1.0:
                    amount *= 0.01
                mix.inputs[0].default_value = max(0.0, min(1.0, amount))
            tree.links.new(first_socket, mix.inputs[1])
            tree.links.new(second_socket, mix.inputs[2])
            return mix.outputs[0], warnings

        if uid == VRAY_BLEND_MTL:
            source_label = get_cls_name(mat).strip("'") or 'VRayBlendMtl'
            refs = get_references(mat)
            parameter = refs[0] if refs else None
            keyed = get_reference(parameter)
            current, child_warnings = _build_max_shader(
                owner, keyed.get(0), dirname, search, visiting,
                graph_builder)
            warnings.extend(child_warnings)
            if current is None:
                transparent = tree.nodes.new('ShaderNodeBsdfTransparent')
                transparent.name = 'VRay Blend Missing Base'
                transparent['io_scene_max_operation'] = (
                    'VRay Blend: Missing Base (Transparent)')
                current = transparent.outputs[0]
                warnings.append(
                    'VRayBlendMtl base material could not be decoded; '
                    'using a Transparent fallback')
            amounts = get_param_array(
                parameter, 0x04, 'float', 100.0, 9)
            additive = get_param_bool(parameter, 0x05, False)

            # Saved VRayBlendMtl PB2 reference keys are:
            #   0       base material
            #   1..9    coat materials
            #   10..18  coat blend masks
            # Empty array entries are omitted from get_reference(), therefore
            # use the native keys instead of compacting the reference list.
            for index in range(9):
                coat = keyed.get(index + 1)
                if coat is None:
                    continue
                coat_socket, coat_warnings = _build_max_shader(
                    owner, coat, dirname, search, visiting, graph_builder)
                warnings.extend(coat_warnings)
                if coat_socket is None:
                    continue

                amount = amounts[index] if index < len(amounts) else 100.0
                factor = max(0.0, min(1.0, float(amount) / 100.0))
                factor_socket = None
                mask = keyed.get(index + 10)
                if mask is not None:
                    warning_start = len(graph_builder.warnings)
                    mask_result = graph_builder.build(
                        parse_texture_node(mask, 'mask'), normalize=False)
                    factor_socket = mask_result.socket
                    warnings.extend(graph_builder.warnings[warning_start:])
                    if factor < 0.999999:
                        multiply = tree.nodes.new('ShaderNodeMath')
                        multiply.name = 'VRay Blend Mask Amount %d' % (index + 1)
                        multiply['io_scene_max_operation'] = (
                            'VRay Blend Mask x %.3f' % factor)
                        multiply.operation = 'MULTIPLY'
                        multiply.inputs[1].default_value = factor
                        tree.links.new(factor_socket, multiply.inputs[0])
                        factor_socket = multiply.outputs[0]

                if additive:
                    # Weight an additive coat by interpolating between the
                    # original shader and original+coat. Adding a
                    # Transparent BSDF as the unused portion of the coat
                    # changes the material alpha in Blender, even though
                    # VRayBlendMtl's additive mode is still an opaque surface.
                    add = tree.nodes.new('ShaderNodeAddShader')
                    add.name = 'VRay Blend Add %d' % (index + 1)
                    add['io_scene_max_operation'] = 'VRay Blend Additive'
                    tree.links.new(current, add.inputs[0])
                    tree.links.new(coat_socket, add.inputs[1])
                    weighted = tree.nodes.new('ShaderNodeMixShader')
                    weighted.name = 'VRay Blend Additive Weight %d' % (
                        index + 1)
                    weighted['io_scene_max_operation'] = (
                        'VRay Blend Additive Weight %d' % (index + 1))
                    if factor_socket is not None:
                        tree.links.new(factor_socket, weighted.inputs[0])
                    else:
                        weighted.inputs[0].default_value = factor
                    tree.links.new(current, weighted.inputs[1])
                    tree.links.new(add.outputs[0], weighted.inputs[2])
                    current = weighted.outputs[0]
                else:
                    mix = tree.nodes.new('ShaderNodeMixShader')
                    mix.name = 'VRay Blend Coat %d' % (index + 1)
                    mix['io_scene_max_operation'] = (
                        'VRay Blend Coat %d' % (index + 1))
                    if factor_socket is not None:
                        tree.links.new(factor_socket, mix.inputs[0])
                    else:
                        mix.inputs[0].default_value = factor
                    tree.links.new(current, mix.inputs[1])
                    tree.links.new(coat_socket, mix.inputs[2])
                    current = mix.outputs[0]
            if current is not None:
                current.node.label = source_label
            return current, warnings

        if uid in {DOUBLE_SIDED_MTL, VTWO_MTL}:
            refs = get_references(mat)
            facing = refs[1] if len(refs) > 1 else None
            back = refs[2] if len(refs) > 2 and refs[2] is not None else facing
            front_socket, front_warnings = _build_max_shader(
                owner, facing, dirname, search, visiting, graph_builder)
            back_socket, back_warnings = _build_max_shader(
                owner, back, dirname, search, visiting, graph_builder
            ) if back is not facing else (front_socket, [])
            warnings.extend(front_warnings + back_warnings)
            if front_socket is None:
                return back_socket, warnings
            if back_socket is None or back_socket == front_socket:
                return front_socket, warnings
            geometry = tree.nodes.new('ShaderNodeNewGeometry')
            geometry['io_scene_max_operation'] = (
                'MAX Double Sided: Backfacing'
                if uid == DOUBLE_SIDED_MTL
                else 'VRay2SidedMtl: Backfacing')
            mix = tree.nodes.new('ShaderNodeMixShader')
            mix['io_scene_max_operation'] = (
                'MAX Double Sided: Facing / Back'
                if uid == DOUBLE_SIDED_MTL
                else 'VRay2SidedMtl: Front / Back')
            mix.label = get_cls_name(mat).strip("'") or (
                'DoubleSided' if uid == DOUBLE_SIDED_MTL else 'VRay2SidedMtl')
            tree.links.new(geometry.outputs['Backfacing'], mix.inputs[0])
            tree.links.new(front_socket, mix.inputs[1])
            tree.links.new(back_socket, mix.inputs[2])
            return mix.outputs[0], warnings

        if uid == LAYER_MTL:
            source_label = get_cls_name(mat).strip("'") or 'CoronaLayeredMtl'
            refs = get_references(mat)
            parameter = refs[0] if refs else None
            keyed = get_reference(parameter)
            current, child_warnings = _build_max_shader(
                owner, keyed.get(0), dirname, search, visiting,
                graph_builder)
            warnings.extend(child_warnings)
            amounts = get_param_array(parameter, 0x3EA, 'float', 100.0, 10)
            layers_on = get_param_array(parameter, 0x3EC, 'int', 1, 10)
            masks_on = get_param_array(parameter, 0x3ED, 'int', 1, 10)
            mask_amounts = get_param_array(parameter, 0x3EE, 'float', 100.0, 10)

            def corona_layer_amount(value):
                """Normalize both modern 0..1 and legacy 0..100 payloads."""
                try:
                    number = float(value)
                except (TypeError, ValueError, OverflowError):
                    number = 1.0
                if not math.isfinite(number):
                    number = 1.0
                if number > 1.0:
                    number /= 100.0
                return max(0.0, min(1.0, number))

            for index in range(10):
                layer = keyed.get(index + 1)
                if layer is None or not layers_on[index]:
                    continue
                layer_socket, layer_warnings = _build_max_shader(
                    owner, layer, dirname, search, visiting, graph_builder)
                warnings.extend(layer_warnings)
                if layer_socket is None:
                    continue
                factor = corona_layer_amount(amounts[index])
                factor_socket = None
                mask = keyed.get(index + 11)
                if mask is not None and masks_on[index]:
                    warning_start = len(graph_builder.warnings)
                    mask_result = graph_builder.build(
                        parse_texture_node(mask, 'mask'), normalize=False)
                    factor_socket = mask_result.socket
                    warnings.extend(graph_builder.warnings[warning_start:])
                    mask_amount = corona_layer_amount(mask_amounts[index])
                    if factor * mask_amount < 0.999999:
                        multiply = tree.nodes.new('ShaderNodeMath')
                        multiply.name = (
                            'Corona Layer Mask Amount %d' % (index + 1))
                        multiply['io_scene_max_operation'] = (
                            'Corona Layer Mask x %.3f'
                            % (factor * mask_amount))
                        multiply.operation = 'MULTIPLY'
                        multiply.inputs[1].default_value = factor * mask_amount
                        tree.links.new(factor_socket, multiply.inputs[0])
                        factor_socket = multiply.outputs[0]
                mix = tree.nodes.new('ShaderNodeMixShader')
                mix['io_scene_max_operation'] = (
                    'Corona Layer %d' % (index + 1))
                if factor_socket is not None:
                    tree.links.new(factor_socket, mix.inputs[0])
                else:
                    mix.inputs[0].default_value = factor
                if current is not None:
                    tree.links.new(current, mix.inputs[1])
                tree.links.new(layer_socket, mix.inputs[2])
                current = mix.outputs[0]
            if current is not None:
                current.node.label = source_label
            return current, warnings

        if uid == CORO_RAYSWITCH_MTL:
            refs = get_references(mat)
            parameter = refs[0] if refs else None
            switches = get_references(parameter)
            viewport_source = get_param_int(parameter, 0x645, 3)
            selected = (switches[viewport_source]
                        if 0 <= viewport_source < len(switches) else None)
            if selected is None:
                selected = next((item for item in switches if item is not None), None)
            return _build_max_shader(
                owner, selected, dirname, search, visiting, graph_builder)

        if uid == CORO_SELECT_MTL:
            selected, selected_index, _declared_count = (
                get_corona_select_material_child(mat))
            socket, child_warnings = _build_max_shader(
                owner, selected, dirname, search, visiting, graph_builder)
            warnings.extend(child_warnings)
            if socket is None:
                warnings.append(
                    'CoronaSelectMtl has no valid selected material')
            else:
                socket.node['maxasset_corona_select_index'] = selected_index
                socket.node.label = '%s [%d]' % (
                    get_wrapper_material_name(mat) or 'CoronaSelectMtl',
                    selected_index)
            return socket, warnings

        material = _decode_leaf_material(mat)
        if material is None:
            warnings.append('Unsupported MAX material: %s' % get_cls_name(mat).strip("'"))
            return None, warnings
        warning_start = len(graph_builder.warnings)
        socket, builder = _build_principled_leaf(
            owner, material, dirname, search,
            get_cls_name(mat).strip("'") or 'Material',
            graph_builder)
        warnings.extend(builder.warnings[warning_start:])
        return socket, warnings
    finally:
        visiting.discard(id(mat))


def build_wrapper_material(filename, search, mat):
    """Create one Blender material for a MAX material-wrapper assignment."""
    owner = bpy.data.materials.new(get_wrapper_material_name(mat))
    owner.use_nodes = True
    owner.node_tree.nodes.clear()
    output = owner.node_tree.nodes.new('ShaderNodeOutputMaterial')
    shader, warnings = _build_max_shader(
        owner, mat, os.path.dirname(filename), search)
    if shader is not None:
        owner.node_tree.links.new(shader, output.inputs['Surface'])
    owner['max_direct_wrapper_built'] = True
    owner['max_source_guid'] = '0x%016X' % get_guid(mat)
    owner['max_source_name'] = str(get_wrapper_material_name(mat))
    owner['max_source_material_type'] = str(
        get_cls_name(mat).strip("'\"") or 'MAX_WRAPPER')
    owner['max_direct_graph_warnings'] = '\n'.join(warnings[:32])
    _layout_shader_nodes(owner)
    return owner


def adjust_material(filename, search, obj, mat):
    material = mtl_id = mtl_name = None
    dirname = os.path.dirname(filename)
    if (mat is not None):
        cached = material_cache.get(id(mat))
        if cached is not None:
            cached_materials = cached if isinstance(cached, tuple) else (cached,)
            if obj is not None:
                for cached_material in cached_materials:
                    obj.data.materials.append(cached_material)
            return cached_materials[-1] if cached_materials else None
        uid = get_guid(mat)
        if uid == VRAY_MTL_WRAPPER:
            wrapped = next((
                reference for reference in reversed(get_references(mat))
                if reference is not None and get_guid(reference) == VRAY_MTL
            ), None)
            if wrapped is not None:
                material = adjust_material(filename, search, obj, wrapped)
                material_cache[id(mat)] = material
                return material
        if uid in {
                DOUBLE_SIDED_MTL, VTWO_MTL, LAYER_MTL, CORO_RAYSWITCH_MTL,
                CORO_SELECT_MTL,
                VRAY_BLEND_MTL, VRAY_OVERRIDE_MTL, BLEND_MTL}:
            # In V-Ray mode every material wrapper must be decoded while its
            # MAX parameter block is available.  Do not first construct a
            # Cycles Mix Shader tree and try to translate it afterwards: V-Ray
            # wrappers (Blend/2-Sided/Override/RaySwitch) have native nodes.
            native_wrapper = None
            try:
                from .vray_native_import import (
                    build_native_wrapper_material, should_use_vray)
                if should_use_vray(getattr(bpy.context, 'scene', None)):
                    native_wrapper = bpy.data.materials.new(
                        get_wrapper_material_name(mat))
                    if build_native_wrapper_material(
                            native_wrapper, mat, sys.modules[__name__],
                            scene=getattr(bpy.context, 'scene', None),
                            search_roots=get_image_search_roots(dirname),
                            recursive_image_search=bool(search)):
                        native_wrapper['max_source_guid'] = (
                            '0x%016X' % get_guid(mat))
                        native_wrapper['max_direct_wrapper_built'] = True
                        material_cache[id(mat)] = native_wrapper
                        if obj is not None:
                            obj.data.materials.append(native_wrapper)
                        return native_wrapper
            except (AttributeError, ImportError, ReferenceError,
                    RuntimeError, TypeError, ValueError) as exc:
                if native_wrapper is not None:
                    native_wrapper['maxasset_vray_native_build_error'] = (
                        f'{type(exc).__name__}: {exc}')
            if native_wrapper is not None:
                try:
                    bpy.data.materials.remove(native_wrapper)
                except (ReferenceError, RuntimeError):
                    pass
            obj_material = build_wrapper_material(filename, search, mat)
            material_cache[id(mat)] = obj_material
            if obj is not None:
                obj.data.materials.append(obj_material)
            return obj_material
        if (uid == 0x0002):  # Standard
            mtl_id = mat.get_first(0x4000)
            refs = get_references(mat)
            material = get_standard_material(refs)
        elif (uid == 0x0006):  # Legacy
            mtl_id = mat.get_first(0x4000)
            refs = get_references(mat)
            material = get_legacy_material(refs)
        elif (uid == VRAY_MTL):  # VRayMtl
            mtl_id = mat.get_first(0x5431)
            refs = get_reference(mat)
            if refs:
                material = get_vray_material(refs)
        elif (uid == CORO_MTL):  # CoronaMtl
            mtl_id = mat.get_first(0x0FA0)
            refs = get_references(mat)
            material = get_corona_material(refs)
        elif (uid == PHYS_MTL):  # PhysicalMtl
            id_chunk = mat.get_first(0x100)
            mtl_name = id_chunk.get_first(0x4001).data
            refs = get_references(mat)
            material = get_physical_material(refs)
        elif (uid == RAYT_MTL):  # RaytraceMtl
            mtl_name = get_material_name(mat)
            refs = get_references(mat)
            material = get_raytrace_material(refs)
        elif (uid == SURF_MTL):  # StandardSurface
            mtl_name = get_material_name(mat)
            refs = get_references(mat)
            shaders = get_references(refs[0])
            material = get_standard_surface(shaders)
        elif (uid in {HAIR_MTL, SKIN_MTL}):  # CoronaSkinMtl
            mtl_id = mat.get_first(0x0FA0)
            refs = get_references(mat)
            material = get_skinhair_material(refs)
        elif (uid == COPHY_MTL):  # CoronaPhysicalMtl
            refs = get_references(mat)
            mtl_id = mat.get_first(0x0FA0)
            material = get_corophysical_material(refs)
        elif (uid == CORO_LIGHT_MTL):  # CoronaLightMtl
            mtl_name = get_chunk_display_name(mat)
            material = _decode_leaf_material(mat)
        elif (uid == VRAY_LIGHT_MTL):  # VRayLightMtl
            mtl_id = mat.get_first(0x5431)
            if mtl_id is None:
                mtl_name = get_chunk_display_name(mat)
            material = _decode_leaf_material(mat)
        elif (uid == CORO_RAYSWITCH_MTL):  # CoronaRaySwitchMtl
            refs = get_references(mat)
            switches = get_references(refs[0]) if refs else []
            # This scene stores viewportSource=3 (Direct). Blender has one
            # viewport material, so prefer Direct and fall back to GI.
            selected = switches[3] if len(switches) > 3 and switches[3] else (
                switches[0] if switches else None)
            if selected is not None:
                return adjust_material(filename, search, obj, selected)
        elif (uid == LAYER_MTL):  # CoronaLayeredMtl
            refs = get_references(mat)
            layers = get_reference(refs[0])
            mtl_id = mat.get_first(0x0FA0)
            for layer in layers.values():
                material = adjust_material(filename, search, obj, layer)
        elif (uid == SHEL_MTL):  # Shellac
            sides = get_references(mat)
            for side in sides:
                material = adjust_material(filename, search, obj, side)
        elif (uid == ARCH_MTL):  # Arch
            mtl_name = get_material_name(mat)
            refs = get_references(mat)
            material = get_arch_material(refs[0])
        elif (uid == 0x0200):  # Multi/Sub-Object
            refs = get_references(mat)
            if not refs:
                rf = get_reference(mat)
                refs = list(rf.values())
            first_slot = len(obj.data.materials) if obj is not None else 0
            parameter = None
            if refs:
                try:
                    if (get_guid(refs[0]) == 0x0082 or
                            get_cls_name(refs[0]).strip("'") == 'ParamBlock2'):
                        parameter = refs[0]
                except (AttributeError, IndexError, TypeError, ValueError):
                    pass
            submaterials = refs[1:] if parameter is not None else refs
            # Multi/Sub's materialList is compact, while materialIDList owns
            # the actual (possibly sparse) face-ID domain.  MAX stores the
            # latter as zero-based PB2 array 3.  Flattening only materialList
            # shifts every slot after a gap: e.g. IDs 1,2,3,4,6 become five
            # consecutive Blender slots although polygon material indices
            # correctly remain 0,1,2,3,5.
            declared_ids = get_param_array(
                parameter, 3, value_type='int') if parameter is not None else []
            valid_sparse_domain = (
                obj is not None and len(declared_ids) == len(submaterials)
                and bool(declared_ids)
                and all(isinstance(value, int) and value >= 0
                        for value in declared_ids)
                and len(set(declared_ids)) == len(declared_ids)
                # Guard malformed files from allocating an unbounded material
                # domain while retaining generous real-world MAX IDs.
                and max(declared_ids) < max(4096, len(declared_ids) * 32)
            )
            if valid_sparse_domain:
                built_by_id = {}
                for declared_id, ref in zip(declared_ids, submaterials):
                    if ref is None:
                        continue
                    built = adjust_material(filename, search, obj, ref)
                    if built is not None:
                        built_by_id[int(declared_id)] = built
                # Remove the compact construction slots and recreate the
                # authoritative ID domain.  Empty MAX IDs stay empty Blender
                # slots; bpy supports None entries in IDMaterials.
                while len(obj.data.materials) > first_slot:
                    obj.data.materials.pop(index=first_slot)
                for slot_id in range(max(declared_ids) + 1):
                    obj.data.materials.append(built_by_id.get(slot_id))
            else:
                for ref in submaterials:
                    if (ref is not None):
                        adjust_material(filename, search, obj, ref)
            # A Multi/Sub material is a slot collection, not a renderable
            # material of its own.  Cache and replay the child slots for every
            # object that shares it; never create an empty parent material.
            assigned = tuple(obj.data.materials[first_slot:]) if obj is not None else ()
            material_cache[id(mat)] = assigned
            return assigned[-1] if assigned else None
        if (obj is not None) and (material is not None):
            if mtl_name is None:
                matname = mtl_id.children[0].data if mtl_id else get_cls_name(mat)
            else:
                matname = mtl_name
            # Make material name unique by appending bitmap name if available
            # This prevents multiple different materials with the same name from being treated as one
            texname = material.get('bitmap', None)
            if texname is not None:
                matname = f"{matname}_{_max_path_stem(texname)}"
            # MAX object identity, not display name, determines material reuse.
            # Blender will add a numeric suffix when distinct MAX materials have
            # the same saved label.
            objMaterial = bpy.data.materials.new(matname)
            material_cache[id(mat)] = objMaterial
            objMaterial['max_source_name'] = str(matname)
            objMaterial['max_source_guid'] = '0x%016X' % uid
            objMaterial['max_source_material_type'] = str(
                material.get('max_material_type', ''))
            for source_key, property_name in (
                    ('emission_cast_light', 'max_emission_cast_light'),
                    ('emission_two_sided', 'max_emission_two_sided'),
                    ('emission_directionality',
                     'max_emission_directionality'),
                    ('vray_brdf_type', 'max_vray_brdf_type'),
                    ('vray_trace_reflections',
                     'max_vray_trace_reflections'),
                    ('vray_glossy_fresnel', 'max_vray_glossy_fresnel'),
                    ('vray_reflection_fresnel',
                     'max_vray_reflection_fresnel'),
                     ('vray_reflection_ior_locked',
                      'max_vray_reflection_ior_locked'),
                     ('vray_source_use_roughness',
                      'max_vray_source_use_roughness')):
                if material.get(source_key, None) is not None:
                    objMaterial[property_name] = material.get(source_key)
            obj.data.materials.append(objMaterial)
            # When the active render engine is V-Ray, consume the original
            # MAX material IR now, before it is reduced to a Principled graph.
            # This is a direct one-to-one native-node build and deliberately
            # does not invoke V-Ray for Blender's material converter.
            try:
                from .vray_native_import import build_native_material
                if build_native_material(
                        objMaterial, material,
                        scene=getattr(bpy.context, 'scene', None),
                        search_roots=get_image_search_roots(dirname),
                        recursive_image_search=bool(search)):
                    diffuse = material.get('diffuse', (0.8, 0.8, 0.8))
                    display_color = _material_static_base_color(
                        material, diffuse)
                    opacity = max(0.0, min(
                        1.0, float(material.get('opacity', 1.0))))
                    objMaterial.diffuse_color = (
                        *tuple(display_color[:3]), opacity)
                    objMaterial.roughness = max(0.0, min(
                        1.0, 1.0 - float(material.get(
                            'shinines', 0.6))))
                    return objMaterial
            except (AttributeError, ImportError, ReferenceError,
                    RuntimeError, TypeError, ValueError) as exc:
                # Keep the established Blender material path as a safe
                # fallback if a particular V-Ray build lacks a native node.
                objMaterial['maxasset_vray_native_build_error'] = (
                    f'{type(exc).__name__}: {exc}')
            shader = PrincipledBSDFWrapper(objMaterial, is_readonly=False)
            graphs = material.get('graphs', {})
            diffuse = material.get('diffuse', (0.8, 0.8, 0.8))
            display_color = _material_static_base_color(material, diffuse)
            shader.base_color = objMaterial.diffuse_color[:3] = display_color
            if material.get('max_material_type') in {
                    'VRAY', 'CORONA_LEGACY'}:
                specular_level = _vray_specular_level(
                    material.get('specular', (1.0, 1.0, 1.0)))
                shader.specular_tint = objMaterial.specular_color[:3] = (
                    1.0, 1.0, 1.0)
                shader.specular = objMaterial.specular_intensity = specular_level
            else:
                shader.specular_tint = objMaterial.specular_color[:3] = material.get('specular', (1, 1, 1))
                shader.specular = objMaterial.specular_intensity = material.get('glossines', 0.5)
            shader.roughness = objMaterial.roughness = 1.0 - material.get('shinines', 0.6)
            shader.alpha = objMaterial.diffuse_color[3] = material.get('opacity', 1.0)
            shader.metallic = objMaterial.metallic = material.get('metallic', 0.0)
            shader.emission_color = material.get('emissive', (0.0, 0.0, 0.0))
            shader.ior = material.get('refraction', 1.45)
            _set_node_input(
                shader.node_principled_bsdf,
                ('Transmission Weight', 'Transmission'),
                material.get('transmission', 0.0),
            )
            _set_node_input(
                shader.node_principled_bsdf,
                ('Emission Strength',),
                material.get('emission_strength', 0.0),
            )
            _apply_renderer_principled_defaults(
                shader.node_principled_bsdf, material)
            if material.get('opacity', 1.0) < 1.0 - 1.0e-6:
                _enable_material_alpha(objMaterial)
            if graphs:
                apply_material_graphs(objMaterial, material, dirname, search, shader)
            _apply_corona_physical_volume(
                objMaterial, material, dirname=dirname, search=search)
            surface_shader = _vray_separate_refraction_shader(
                objMaterial.node_tree, shader.node_principled_bsdf, material)
            refraction_display = material.get(
                'vray_refraction_display_color')
            if refraction_display is not None:
                try:
                    objMaterial.diffuse_color[:3] = refraction_display
                    objMaterial['max_vray_separate_refraction_lobe'] = True
                    objMaterial['max_vray_source_diffuse'] = material.get(
                        'vray_source_diffuse')
                    objMaterial['max_vray_refraction_color'] = material.get(
                        'vray_refraction_color')
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    pass
            if (surface_shader is not None and
                    surface_shader.node is not shader.node_principled_bsdf):
                output = next((
                    node for node in objMaterial.node_tree.nodes
                    if node.bl_idname == 'ShaderNodeOutputMaterial'
                ), None)
                if output is not None:
                    surface = output.inputs.get('Surface')
                    if surface is not None:
                        for link in list(surface.links):
                            objMaterial.node_tree.links.remove(link)
                        objMaterial.node_tree.links.new(surface_shader, surface)
            # A legacy Standard/Physical material can combine a native
            # ColorMap in Base Color with ordinary Bitmap maps in other slots.
            # Build only the legacy roles which were not already represented
            # by direct graph IR instead of dropping every remaining bitmap.
            texname = material.get('bitmap', None)
            shinmap = material.get('shinmap', None)
            glossmap = material.get('glossmap', None)
            transmap = material.get('transmap', None)
            normalmap = material.get('normalmap', None)
            if texname is not None and 'base_color' not in graphs:
                image, _node = assign_legacy_material_image(
                    shader, 'base_color_texture', texname, dirname, search,
                    'MAX Base Color', non_color=False, output_mode='color')
                if image is not None and image.depth in {32, 16}:
                    image.alpha_mode = 'CHANNEL_PACKED'
            if (shinmap is not None and not any(
                    role in graphs for role in (
                        'roughness', 'roughness_gloss'))):
                assign_legacy_material_image(
                    shader, 'roughness_texture', shinmap, dirname, search,
                    'MAX Roughness', non_color=True, output_mode='value')
            if (glossmap is not None and not any(
                    role in graphs for role in (
                        'specular_color', 'specular_level', 'roughness',
                        'roughness_gloss'))):
                assign_legacy_material_image(
                    shader, 'specular_tint_texture', glossmap, dirname,
                    search, 'MAX Specular', non_color=False,
                    output_mode='color')
            if normalmap is not None and 'normal' not in graphs:
                shader.normalmap_strength = material.get('strength', 0.8)
                assign_legacy_material_image(
                    shader, 'normalmap_texture', normalmap, dirname,
                    search, 'MAX Normal', non_color=True,
                    output_mode='color')
            if transmap is not None and 'alpha' not in graphs:
                if (transmap == texname
                        and shader.node_principled_bsdf.inputs[0].is_linked):
                    imgwrap = shader.base_color_texture.node_image
                    shader.material.node_tree.links.new(
                        imgwrap.outputs[1],
                        shader.node_principled_bsdf.inputs[4])
                else:
                    assign_legacy_material_image(
                        shader, 'alpha_texture', transmap, dirname, search,
                        'MAX Opacity', non_color=True,
                        output_mode='alpha')
            if (transmap or 'alpha' in graphs
                    or shader.node_principled_bsdf.inputs[4].default_value < 1.0):
                try:
                    shader.material.surface_render_method = 'DITHERED'
                except Exception:
                    shader.material.blend_method = 'HASHED'
            _layout_shader_nodes(objMaterial)
            return objMaterial
    return None


def get_bezier_floats(pos):
    refs = get_references(pos)
    floats = get_point_3d(pos)
    if refs and all(ref and ref.get_first(0x2501) for ref in refs):
        floats = [ref.get_first(0x2501).data[0] for ref in refs]
    return floats


def get_max_quaternion(values):
    """Convert a left-handed 3ds Max quaternion to Blender's right-handed form."""
    if values is not None and len(values) >= 4:
        quaternion = mathutils.Quaternion((values[3], -values[0], -values[1], -values[2]))
        if sum(component * component for component in quaternion) > 0.0:
            quaternion.normalize()
            return quaternion
    return mathutils.Quaternion()


def get_scale_value_data(data):
    """Read a 3ds Max ScaleValue: Point3 scale followed by its axis quaternion."""
    scale = mathutils.Vector((1.0, 1.0, 1.0))
    axis = mathutils.Quaternion()
    if data is not None and len(data) >= 3:
        scale = mathutils.Vector(data[:3])
        if len(data) >= 7:
            axis = get_max_quaternion(data[3:7])
    return scale, axis


def get_oriented_scale_matrix(scale, axis):
    axis_matrix = axis.to_matrix().to_4x4()
    scale_matrix = mathutils.Matrix.Diagonal((scale[0], scale[1], scale[2], 1.0))
    return axis_matrix @ scale_matrix @ axis_matrix.inverted()


def compose_transform(position, rotation, scale, scale_axis=None):
    if scale_axis is None:
        scale_axis = mathutils.Quaternion()
    return (mathutils.Matrix.Translation(position) @ rotation.to_matrix().to_4x4() @
            get_oriented_scale_matrix(scale, scale_axis))


def _decode_controller_list_weights(data, layer_count, active_index=0):
    """Decode one serialized List Controller PB2 weight-array payload."""

    if layer_count <= 0:
        return []
    if isinstance(data, memoryview):
        data = data.tobytes()
    if not isinstance(data, (bytes, bytearray)) or len(data) < 19:
        return None
    try:
        parameter_id = struct.unpack_from('<H', data, 0)[0]
        count = struct.unpack_from('<I', data, 15)[0]
    except struct.error:
        return None
    if parameter_id != 0 or count != layer_count:
        return None
    cursor = 19
    weights = []
    try:
        for _index in range(count):
            marker = data[cursor]
            cursor += 1
            if marker == 0x80:
                weights.append(0.0)
            elif marker == 0xC0:
                weights.append(struct.unpack_from('<f', data, cursor)[0])
                cursor += 4
            else:
                return None
    except (IndexError, struct.error):
        return None
    if not all(math.isfinite(weight) for weight in weights):
        return None
    if not any(abs(weight) > 1.0e-8 for weight in weights):
        if 0 <= active_index < layer_count:
            weights[active_index] = 1.0
    return weights


def _controller_list_layer_weights(controller, layer_count):
    """Decode normalized MAX List Controller weights for its layer refs.

    List Controller PB2 arrays use a compact value stream: ``0x80`` stores a
    zero/default entry and ``0xC0`` precedes an explicit float.  Older files
    may omit the active layer's default 100% value entirely; in that case MAX
    evaluates the active slot at full weight.  If no compatible array exists,
    retain the historical all-layers-at-100% fallback.
    """

    if layer_count <= 0:
        return []
    active = controller.get_first(0x1020)
    active_data = getattr(active, 'data', ())
    try:
        active_index = int(active_data[0])
    except (IndexError, TypeError, ValueError):
        active_index = 0
    for reference in get_references(controller):
        if reference is None or get_guid(reference) != 0x82:
            continue
        for child in getattr(reference, 'children', ()):
            data = getattr(child, 'data', None)
            if isinstance(data, memoryview):
                data = data.tobytes()
            # ParamBlock2 array values are serialized as 0x100E in current
            # MAX files.  Some older directory decoders expose the same
            # payload as the low 0x000E type, so accept both spellings.  If
            # this record is skipped a two-layer Position/Rotation List falls
            # back to [1, 1] and incorrectly applies disabled offset layers.
            if (getattr(child, 'types', None) not in {0x000E, 0x100E} or
                    not isinstance(data, (bytes, bytearray)) or
                    len(data) < 19):
                continue
            weights = _decode_controller_list_weights(
                data, layer_count, active_index)
            if weights is not None:
                return weights
    return [1.0] * layer_count


def get_position(pos):
    position = mathutils.Vector()
    if (pos):
        uid = get_guid(pos)
        if (uid == MATRIX_POS):  # Position XYZ
            position = mathutils.Vector(get_bezier_floats(pos))
        elif (uid == 0x2008):  # Bezier Position
            value = pos.get_first(0x2503)
            if value is not None:
                position = mathutils.Vector(value.data[:3])
        elif (uid == 0x442312):  # TCB Position
            value = pos.get_first(0x2503)
            if value is not None:
                position = mathutils.Vector(value.data[:3])
        elif (uid == POSITION_LIST):  # Position List
            # A MAX Position List is layered/additive.  0x1020 only records
            # which layer is active in the UI; selecting that controller (or
            # the first one) loses the remaining offsets.  Ignore trailing
            # ParamBlock/helper references and sum every position controller.
            refs = [
                ref for ref in get_references(pos)
                if get_guid(ref) in {
                    MATRIX_POS, 0x2008, 0x442312, POSITION_LIST,
                }
            ]
            if refs:
                weights = _controller_list_layer_weights(pos, len(refs))
                position = mathutils.Vector((0.0, 0.0, 0.0))
                for ref, weight in zip(refs, weights):
                    if abs(weight) > 1.0e-8:
                        position += get_position(ref) * weight
    return position


def get_rotation(pos):
    rotation = mathutils.Quaternion()
    if (pos):
        uid = get_guid(pos)
        if (uid == 0x2012):  # Euler XYZ
            rot = get_bezier_floats(pos)
            if len(rot) >= 3:
                rotation = mathutils.Euler((rot[0], rot[1], rot[2])).to_quaternion()
        elif (uid == 0x442313):  # TCB Rotation
            value = pos.get_first(0x2504)
            if value is not None:
                rotation = get_max_quaternion(value.data)
        elif (uid == MATRIX_ROT):  # Rotation Wire
            refs = get_references(pos)
            if refs:
                return get_rotation(refs[0])
        elif (uid == ROTATION_LIST):  # Rotation List
            # Rotation List layers are composed in their serialized order.
            # Its active-controller index is an editing/UI state, not the
            # evaluated output selector.
            refs = [
                ref for ref in get_references(pos)
                if get_guid(ref) in {
                    0x2012, 0x442313, MATRIX_ROT, ROTATION_LIST,
                }
            ]
            if refs:
                weights = _controller_list_layer_weights(pos, len(refs))
                rotation = mathutils.Quaternion()
                for ref, weight in zip(refs, weights):
                    if abs(weight) <= 1.0e-8:
                        continue
                    layer = get_rotation(ref)
                    if abs(weight - 1.0) > 1.0e-8:
                        layer = mathutils.Quaternion().slerp(
                            layer, max(0.0, min(1.0, weight)))
                    rotation = rotation @ layer
                rotation.normalize()
    return rotation


def get_scale_value(pos):
    data = None
    if (pos):
        uid = get_guid(pos)
        if (uid == MATRIX_SCL):  # ScaleXYZ
            data = get_bezier_floats(pos)
        elif (uid in {0x2010, 0x442315}):  # Bezier Scale / TCB Zoom
            scl = pos.get_first(0x2501)
            if (scl is None):
                scl = pos.get_first(0x2505)
            if scl is not None:
                data = scl.data
        elif (uid == SCALE_LIST):  # Scale List
            refs = get_references(pos)
            if refs:
                return get_scale_value(refs[0])
    return get_scale_value_data(data)


def get_scale(pos):
    return get_scale_value(pos)[0]


def create_matrix(prc):
    uid = get_guid(prc)
    mtx = mathutils.Matrix.Identity(4)
    if (uid == 0x2005):  # Position/Rotation/Scale
        refs = get_references(prc)
        if len(refs) >= 3:
            pos = get_position(refs[0])
            rot = get_rotation(refs[1])
            scl, scl_axis = get_scale_value(refs[2])
            mtx = compose_transform(pos, rot, scl, scl_axis)
    elif (uid == LOOK_AT_CONTROLLER):
        # Target Cameras store orientation in a Look At controller rather
        # than a conventional PRS controller.  Its first reference is the
        # target Scene Node, followed by position, roll, and scale controls.
        # Preserve translation/scale here; the post-creation target resolver
        # supplies Blender's Track To orientation after both objects exist.
        refs = get_references(prc)
        pos = get_position(refs[1]) if len(refs) > 1 else mathutils.Vector()
        if len(refs) > 3:
            scl, scl_axis = get_scale_value(refs[3])
        else:
            scl, scl_axis = mathutils.Vector((1.0, 1.0, 1.0)), mathutils.Quaternion()
        mtx = compose_transform(pos, mathutils.Quaternion(), scl, scl_axis)
    elif (uid == 0x9154):  # BipSlave Control
        refs = get_references(prc)
        biped = refs[-1] if refs else None
        if biped and (get_guid(biped) == BIPED_ANIM):
            ref = get_references(biped)
            if len(ref) >= 4:
                scl_ref = get_references(ref[1])
                rot_ref = get_references(ref[2])
                pos_ref = get_references(ref[3])
                if scl_ref and rot_ref and pos_ref:
                    scl, scl_axis = get_scale_value(scl_ref[0])
                    rot = get_rotation(rot_ref[0])
                    pos = get_position(pos_ref[0])
                    mtx = compose_transform(pos, rot, scl, scl_axis)
    return mtx


def get_matrix_mesh_material(node):
    refs = get_reference(node)
    if (refs):
        prs = refs.get(0, None)
        msh = refs.get(1, None)
        mat = refs.get(3, None)
        lyr = refs.get(6, None)
    else:
        refs = get_references(node)
        prs = refs[0] if len(refs) else None
        msh = refs[1] if len(refs) > 1 else None
        mat = refs[3] if len(refs) > 3 else None
        lyr = refs[6] if len(refs) > 6 else None
    return prs, msh, mat, lyr


def adjust_matrix(obj, node):
    mtx = create_matrix(node)
    obj.matrix_world = mtx @ obj.matrix_world.copy()
    return mtx


def draw_shape(name, mesh, faces):
    data = []
    loopstart = []
    append_loopstart = loopstart.append
    extend_indices = data.extend
    loop = 0
    nb_faces = len(faces)
    # Build both buffers in one traversal.  Large MAX scenes commonly carry
    # millions of polygons, so a second Python pass just to sum loop counts is
    # measurable during every import.
    for polyface in faces:
        append_loopstart(loop)
        extend_indices(polyface)
        loop += len(polyface)
    shape = bpy.data.meshes.new(name)
    shape.vertices.add(len(mesh.verts) // 3)
    shape.loops.add(loop)
    shape.polygons.add(nb_faces)
    shape.vertices.foreach_set("co", mesh.verts)
    shape.polygons.foreach_set("loop_start", loopstart)
    shape.loops.foreach_set("vertex_index", data)
    return shape


def _map_corner_values(face_degrees, map_faces, values, neutral):
    """Expand per-face map indices while isolating malformed face records."""

    if len(map_faces) != len(face_degrees):
        raise ValueError(
            'map face count %d does not match mesh face count %d' %
            (len(map_faces), len(face_degrees)))
    corners = []
    repaired_faces = 0
    for degree, face_ids in zip(face_degrees, map_faces):
        if len(face_ids) != degree:
            corners.extend((neutral,) * degree)
            repaired_faces += 1
            continue
        invalid = False
        face_values = []
        for value_id in face_ids:
            try:
                value_id = int(value_id)
            except (TypeError, ValueError, OverflowError):
                invalid = True
                face_values.append(neutral)
                continue
            if 0 <= value_id < len(values):
                face_values.append(values[value_id])
            else:
                invalid = True
                face_values.append(neutral)
        corners.extend(face_values)
        repaired_faces += int(invalid)
    return corners, repaired_faces


def _map_corner_components(face_degrees, map_faces, values, neutral):
    """Expand map indices straight into a flat ``foreach_set`` buffer.

    The former path first allocated one tuple per loop and then flattened the
    complete result into a second multi-million-value tuple.  This single-pass
    form preserves malformed-face isolation while avoiding that duplicate
    memory and traversal cost.
    """

    if len(map_faces) != len(face_degrees):
        raise ValueError(
            'map face count %d does not match mesh face count %d' %
            (len(map_faces), len(face_degrees)))
    components = []
    extend = components.extend
    value_count = len(values)
    repaired_faces = 0
    for degree, face_ids in zip(face_degrees, map_faces):
        if len(face_ids) != degree:
            extend(neutral * degree)
            repaired_faces += 1
            continue
        invalid = False
        for value_id in face_ids:
            try:
                if 0 <= value_id < value_count:
                    extend(values[value_id])
                else:
                    invalid = True
                    extend(neutral)
            except (TypeError, ValueError, OverflowError):
                invalid = True
                extend(neutral)
        repaired_faces += int(invalid)
    return components, repaired_faces


def draw_map(
        shape, uvmap, uvcoords, uvwids, mesh_faces=None,
        face_degrees=None):
    layer_name = 'UVMap' if uvmap == 1 else 'UVMap_%d' % uvmap
    uvlayer = None
    if face_degrees is None:
        face_degrees = [
            len(face) for face in (
                mesh_faces if mesh_faces is not None else
                [range(polygon.loop_total) for polygon in shape.polygons])]
    try:
        if len(uvcoords) % 3:
            raise ValueError(
                'UV coordinate component count is not divisible by 3')
        uvcord = list(zip(uvcoords[0::3], uvcoords[1::3]))
        uvloops, repaired_faces = _map_corner_components(
            face_degrees, uvwids, uvcord, (0.0, 0.0))
        if len(uvloops) != len(shape.loops) * 2:
            raise ValueError(
                'UV loop count %d does not match mesh loop count %d' %
                (len(uvloops) // 2, len(shape.loops)))
        uvlayer = shape.uv_layers.new(name=layer_name, do_init=False)
        if uvlayer is None:
            return shape
        # Write to the layer just created.  ``uv_layers.active`` remains the
        # first layer in Blender, so using it swapped channel 1/2 on meshes
        # with more than one MAX map channel.
        uvlayer.data.foreach_set("uv", uvloops)
        if repaired_faces:
            print(
                '\tUVRepairWarning: neutralized %d malformed map face(s)' %
                repaired_faces)
        if uvmap == 1:
            shape.uv_layers.active = uvlayer
            try:
                uvlayer.active_render = True
            except AttributeError:
                pass
    except Exception as exc:
        if uvlayer is not None:
            try:
                shape.uv_layers.remove(uvlayer)
            except (ReferenceError, RuntimeError):
                pass
        print('\tArrayLengthMismatchError: %s' % exc)
    return shape


def draw_vertex_color_map(
        shape, colorcoords, colorids, mesh_faces=None,
        face_degrees=None):
    """Convert MAX map channel 0 to Blender's per-corner color attribute."""
    attribute = None
    try:
        if len(colorcoords) % 3:
            raise ValueError(
                'vertex-color component count is not divisible by 3')
        colors = list(zip(colorcoords[0::3], colorcoords[1::3], colorcoords[2::3]))
        rgba = [(*color, 1.0) for color in colors]
        if face_degrees is None:
            face_degrees = [
                len(face) for face in (
                    mesh_faces if mesh_faces is not None else
                    [range(polygon.loop_total) for polygon in shape.polygons])]
        loop_colors, repaired_faces = _map_corner_components(
            face_degrees, colorids, rgba, (0.0, 0.0, 0.0, 1.0))
        if len(loop_colors) != len(shape.loops) * 4:
            raise ValueError(
                'vertex-color loop count %d does not match mesh loop count %d'
                % (len(loop_colors) // 4, len(shape.loops)))
        attribute = shape.color_attributes.new(
            name='Col', type='FLOAT_COLOR', domain='CORNER')
        attribute.data.foreach_set('color', loop_colors)
        if repaired_faces:
            print(
                '\tVertexColorRepairWarning: neutralized %d malformed map '
                'face(s)' % repaired_faces)
    except Exception as exc:
        if attribute is not None:
            try:
                shape.color_attributes.remove(attribute)
            except (ReferenceError, RuntimeError):
                pass
        print('\tVertexColorError: %s' % exc)
    return shape


def create_shape(context, settings, node, mesh, mat):
    meshname = ""
    filename, obtypes, search = settings
    name = node.get_first(0x0962)
    if name is not None:
        meshname = name.data
    meshobject = draw_shape(meshname, mesh, mesh.faces)
    if ('UV' in obtypes and mesh.maps):
        channel_count = min(
            len(mesh.maps), len(mesh.cords), len(mesh.uvids))
        face_degrees = [len(face) for face in mesh.faces]
        for idx, uvm in enumerate(mesh.maps[:channel_count]):
            map_faces = mesh.aligned_map_faces(mesh.uvids[idx])
            if uvm == 0:
                meshobject = draw_vertex_color_map(
                    meshobject, mesh.cords[idx], map_faces, mesh.faces,
                    face_degrees)
            else:
                meshobject = draw_map(
                    meshobject, uvm, mesh.cords[idx],
                    map_faces, mesh.faces, face_degrees)
    # Editable Poly faces are range-checked while sparse MAX slots are remapped,
    # so repeating Blender's full topology validator on every such object is
    # unnecessary.  Legacy Editable Mesh records do not carry that guarantee;
    # retain validation for those records to repair malformed third-party data.
    if mesh.needs_blender_validation:
        meshobject.validate(clean_customdata=False)
    meshobject.update(calc_edges=True, calc_edges_loose=False)
    if mesh.smoothing_groups:
        try:
            apply_max_smoothing_groups(
                meshobject, mesh.smoothing_groups)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            print('\tSmoothingGroupWarning: %s' % exc)
    obj = bpy.data.objects.new(meshname, meshobject)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    if _settings_preserve_original_quad_topology(settings):
        # Keep this provenance on the object rather than deriving it from a
        # tessellated evaluated mesh later.  It is useful when diagnosing a
        # model that legitimately had only triangular legacy Mesh faces.
        obj['max_preserve_original_quad_topology'] = True
        obj['max_original_quad_faces'] = int(
            getattr(mesh, 'original_polygon_faces', 0))
        obj['max_original_topology'] = (
            'MNMesh polygon loops'
            if getattr(mesh, 'original_polygon_faces', 0) else
            'serialized Mesh faces')
    if ('MATERIAL' in obtypes):
        adjust_material(filename, search, obj, mat)
        if (len(mesh.mats) > 0):
            try:
                slot_count = len(obj.data.materials)
                if slot_count <= 1:
                    material_indices = [0] * len(mesh.mats)
                else:
                    # Never leave polygons pointing past the material slots.
                    material_indices = [
                        index if 0 <= index < slot_count else 0
                        for index in mesh.mats
                    ]
                obj.data.polygons.foreach_set("material_index", material_indices)
            except Exception as exc:
                print('\tArrayLengthMismatchError: %s' % exc)
    object_list.append(obj)
    return object_list


def create_dummy_object(context, node, uid):
    dummy = bpy.data.objects.new(get_node_name(node), None)
    dummy.empty_display_type = 'SINGLE_ARROW' if uid == BIPED_OBJ else 'PLAIN_AXES'
    context.view_layer.active_layer_collection.collection.objects.link(dummy)
    return dummy


def _camera_target_node(prs):
    """Return the Scene Node referenced by a MAX Look At controller."""

    if prs is None or get_guid(prs) != LOOK_AT_CONTROLLER:
        return None
    for candidate in get_references(prs):
        if candidate is None or get_guid(candidate) != 0x1:
            continue
        try:
            _target_prs, target_geometry, _material, _layer = (
                get_matrix_mesh_material(candidate))
        except (AttributeError, IndexError, TypeError, ValueError):
            continue
        if get_guid(target_geometry) == CAMERA_TARGET:
            return candidate
    return None


def _controller_target_node(controller, depth=0, seen=None):
    """Return the first INode referenced by a MAX target controller."""

    if controller is None or depth > 4:
        return None
    if seen is None:
        seen = set()
    identity = id(controller)
    if identity in seen:
        return None
    seen.add(identity)
    if get_guid(controller) == 0x1:
        return controller
    for reference in get_references(controller):
        found = _controller_target_node(reference, depth + 1, seen)
        if found is not None:
            return found
    for reference in get_reference(controller).values():
        found = _controller_target_node(reference, depth + 1, seen)
        if found is not None:
            return found
    return None


def _controller_param_block(controller):
    """Find a controller ParamBlock without mistaking target nodes for it."""

    for reference in get_references(controller):
        if reference is not None and get_guid(reference) in {0x8, 0x82}:
            return reference
    for reference in get_reference(controller).values():
        if reference is not None and get_guid(reference) in {0x8, 0x82}:
            return reference
    return None


def _controller_scalar(controller, default=0.0):
    """Read the static value of a serialized MAX float controller."""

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
        if isinstance(data, (tuple, list, array.array)) and data:
            result = float(data[0])
        elif isinstance(data, (bytes, bytearray)) and len(data) >= 4:
            result = get_float(data, 0)[0]
        else:
            return float(default)
    except (IndexError, TypeError, ValueError, OverflowError, struct.error):
        return float(default)
    return result if math.isfinite(result) else float(default)


def _register_scene_constraints(node, prs, created):
    """Capture Path/Look At relationships for the post-scene resolve pass."""

    if prs is None or not created:
        return
    prs_uid = get_guid(prs)
    if prs_uid == LOOK_AT_CONTROLLER:
        target_node = _controller_target_node(prs)
        for obj in created:
            # Target Cameras already register their DOF-aware binding in
            # create_camera.  Standard target lights use this common path.
            if getattr(obj, 'type', None) == 'CAMERA':
                continue
            deferred_scene_constraints.append({
                'kind': 'LOOK_AT',
                'owner_node': node,
                'owner_object': obj,
                'target_node': target_node,
                'track_axis': 'TRACK_NEGATIVE_Z',
                'up_axis': 'UP_Y',
            })
        return

    if prs_uid != 0x2005:
        return
    references = get_references(prs)
    position = references[0] if references else None
    rotation = references[1] if len(references) > 1 else None
    if position is not None and get_guid(position) == PATH_CONSTRAINT:
        params = _controller_param_block(position)
        param_refs = get_references(params) if params is not None else []
        percent_controller = next((
            reference for reference in param_refs
            if reference is not None and get_guid(reference) in {
                0x2001, 0x2007}), None)
        percent = max(0.0, min(1.0, _controller_scalar(
            percent_controller, 0.0)))
        target_node = _controller_target_node(params)
        # MAX stores its user-facing X/Y/Z enum as 2/0/1 internally in this
        # controller.  Keep the common X default deterministic.
        axis_value = get_param_int(params, 11, 2)
        forward_axis = {
            2: 'FORWARD_X', 0: 'FORWARD_Y', 1: 'FORWARD_Z',
        }.get(axis_value, 'FORWARD_X')
        for obj in created:
            deferred_scene_constraints.append({
                'kind': 'FOLLOW_PATH',
                'owner_node': node,
                'owner_object': obj,
                'target_node': target_node,
                'offset_factor': percent,
                'follow_curve': get_param_bool(params, 2, False),
                'forward_axis': forward_axis,
                'up_axis': 'UP_Z',
                'use_fixed_location': True,
                'loop': bool(
                    get_param_bool(params, 8, False) or
                    get_param_bool(params, 12, False)),
            })
    if rotation is not None and get_guid(rotation) == LOOK_AT_CONSTRAINT:
        params = _controller_param_block(rotation)
        target_node = _controller_target_node(params)
        axis_value = get_param_int(params, 5, 2)
        flip = get_param_bool(params, 6, False)
        axis_name = {0: 'X', 1: 'Y', 2: 'Z'}.get(axis_value, 'Z')
        track_axis = 'TRACK_%s%s' % (
            'NEGATIVE_' if flip else '', axis_name)
        for obj in created:
            deferred_scene_constraints.append({
                'kind': 'LOOK_AT',
                'owner_node': node,
                'owner_object': obj,
                'target_node': target_node,
                'track_axis': track_axis,
                'up_axis': 'UP_Y' if axis_name != 'Y' else 'UP_Z',
            })


def _effective_scene_scale(context):
    try:
        scale = float(context.scene.get(
            'io_scene_max_effective_scale', 1.0))
    except (AttributeError, TypeError, ValueError, OverflowError):
        scale = 1.0
    return scale if math.isfinite(scale) and scale > 0.0 else 1.0


def create_camera(context, node, camera, prs):
    """Create a Blender Camera from MAX, Physical, V-Ray or Corona cameras."""

    name = get_node_name(node)
    data = bpy.data.cameras.new(name)
    obj = bpy.data.objects.new(name, data)
    context.view_layer.active_layer_collection.collection.objects.link(obj)

    references = get_references(camera)
    parameters = next((
        reference for reference in references
        if reference is not None and get_guid(reference) in {0x8, 0x82}
    ), None)
    data.type = 'PERSP'
    data.sensor_fit = 'HORIZONTAL'
    scale = _effective_scene_scale(context)
    uid = get_guid(camera)
    if uid in {PHYSICAL_CAMERA, VRAY_PHYSICAL_CAMERA, CORONA_CAMERA}:
        # Each plug-in camera owns a distinct ParamBlock2 layout; do not reuse
        # the built-in Physical Camera offsets for V-Ray or Corona values.
        vray_physical = uid == VRAY_PHYSICAL_CAMERA
        corona_camera = uid == CORONA_CAMERA
        # Corona Camera's persisted ParamBlock2 slots are not compatible with
        # either 3ds Max Physical Camera or VRayPhysicalCamera.  These are its
        # established physical-camera controls: target/focus distance, ISO,
        # sensor width, f-number, shutter speed and focal length.
        sensor_width = get_param_float(
            parameters, 0xD if corona_camera else
            (0 if vray_physical else 4), 36.0)
        focal_length = get_param_float(
            parameters, 0x12 if corona_camera else
            (1 if vray_physical else 5), 40.0)
        if not math.isfinite(sensor_width) or sensor_width <= 1.0e-6:
            sensor_width = 36.0
        if not math.isfinite(focal_length) or focal_length <= 1.0e-6:
            focal_length = 40.0
        data.sensor_width = float(sensor_width)
        data.lens = float(focal_length)
        target_distance_raw = abs(get_param_float(
            parameters, 0x4 if corona_camera else
            (5 if vray_physical else 8), 5000.0))
        target_distance = target_distance_raw * scale
        focus_distance = abs(get_param_float(
            parameters, 0x4 if corona_camera else
            (5 if vray_physical else 9), target_distance_raw)) * scale
        data.dof.use_dof = get_param_bool(
            parameters, 0x1 if corona_camera else
            (4 if vray_physical else 10), False)
        data.dof.focus_distance = max(1.0e-6, focus_distance)
        data.dof.aperture_fstop = max(
            0.01, get_param_float(
                parameters, 0xE if corona_camera else
                (2 if vray_physical else 6), 8.0))
        if vray_physical or corona_camera:
            # The legacy V-Ray Camera stores no MAX-compatible lens-shift /
            # clipping slots at the built-in camera offsets.  Keep Blender's
            # safe defaults rather than interpreting unrelated exposure data
            # as a massive shift or clip range.
            clip_enabled = False
            near_clip = scale
            far_clip = 1000000.0 * scale
        else:
            data.shift_x = get_param_float(parameters, 39, 0.0)
            data.shift_y = get_param_float(parameters, 40, 0.0)
            clip_enabled = get_param_bool(parameters, 47, False)
            near_clip = abs(get_param_float(parameters, 48, 1.0)) * scale
            far_clip = abs(get_param_float(parameters, 49, 1000000.0)) * scale
        if not clip_enabled:
            near_clip = max(0.001, scale)
            far_clip = max(1000.0, 1000000.0 * scale)
        fov = float(data.angle)
        obj['max_camera_class'] = (
            'Corona Camera' if corona_camera else
            ('V-Ray Physical Camera' if vray_physical else 'Physical Camera'))
        obj['max_camera_sensor_width_mm'] = float(sensor_width)
        obj['max_camera_focal_length_mm'] = float(focal_length)
        obj['max_camera_f_number'] = float(data.dof.aperture_fstop)
        obj['max_camera_focus_distance'] = float(focus_distance)
        if corona_camera:
            # Keep the raw physical exposure tuple on the imported object so
            # the native V-Ray backend never has to infer it from a Blender
            # Camera.  Corona stores shutter as its denominator (1/N second).
            iso = get_param_float(parameters, 0xC, 200.0)
            shutter_speed = get_param_float(parameters, 0xF, 300.0)
            white_balance_kelvin = get_param_float(parameters, 0x51, 6500.0)
            if not math.isfinite(iso) or iso <= 0.0:
                iso = 200.0
            if not math.isfinite(shutter_speed) or shutter_speed <= 0.0:
                shutter_speed = 300.0
            if not math.isfinite(white_balance_kelvin) or white_balance_kelvin <= 0.0:
                white_balance_kelvin = 6500.0
            obj['max_corona_camera_focus_distance_mm'] = float(
                target_distance_raw)
            obj['max_corona_camera_iso'] = float(iso)
            obj['max_corona_camera_shutter_speed'] = float(shutter_speed)
            obj['max_corona_camera_exposure_enabled'] = bool(
                get_param_bool(parameters, 0xA, True))
            obj['max_corona_camera_white_balance_kelvin'] = float(
                white_balance_kelvin)
        if vray_physical:
            # Preserve raw, unit-converted values for V-Ray's direct camera
            # backend and for a lossless audit without guessing unrelated
            # legacy exposure/white-balance parameter slots.
            obj['max_vray_camera_film_width_mm'] = float(sensor_width)
            obj['max_vray_camera_focal_length_mm'] = float(focal_length)
            obj['max_vray_camera_f_number'] = float(data.dof.aperture_fstop)
            obj['max_vray_camera_focus_distance'] = float(focus_distance)
            obj['max_vray_camera_dof_enabled'] = bool(data.dof.use_dof)
    else:
        fov = get_param_float(parameters, 0, math.radians(45.0))
        if not math.isfinite(fov) or fov <= 1.0e-6:
            fov = math.radians(45.0)
        data.angle = max(
            math.radians(1.0), min(float(fov), math.radians(179.0)))
        near_clip = abs(get_param_float(parameters, 2, 1.0)) * scale
        far_clip = abs(get_param_float(parameters, 3, 1000.0)) * scale
        target_distance = abs(
            get_param_float(parameters, 1, 160.0)) * scale
        obj['max_camera_class'] = (
            'Target Camera' if uid == TARGET_CAMERA else 'Free Camera')

    data.clip_start = max(1.0e-6, near_clip)
    data.clip_end = max(data.clip_start * 1.001, far_clip)
    data.display_size = max(0.01, target_distance * 0.05)

    obj['max_camera_fov_radians'] = float(fov)
    obj['max_camera_near_clip'] = float(near_clip)
    obj['max_camera_far_clip'] = float(far_clip)
    target_node = _camera_target_node(prs)
    if target_node is not None:
        deferred_camera_targets.append({
            'camera_node': node,
            'camera_object': obj,
            'target_node': target_node,
        })
    _mark_baked_data_unit_scale(
        obj, scale, 'max_camera_display_unit_scale')
    return obj


def create_camera_target(context, node):
    target = bpy.data.objects.new(get_node_name(node), None)
    target.empty_display_type = 'PLAIN_AXES'
    target.empty_display_size = 0.25
    target['max_camera_target'] = True
    target['max_target_object'] = True
    _mark_baked_data_unit_scale(
        target, _effective_scene_scale(context),
        'max_target_display_unit_scale')
    context.view_layer.active_layer_collection.collection.objects.link(target)
    return target


def create_constraint_target(context, node):
    target = bpy.data.objects.new(get_node_name(node), None)
    target.empty_display_type = 'SPHERE'
    target.empty_display_size = 0.25
    target['max_constraint_target'] = True
    context.view_layer.active_layer_collection.collection.objects.link(target)
    return target


def create_unsupported_geometry(context, node, msh):
    """Keep plugin geometry visible in the Outliner when it cannot be evaluated."""
    name = get_node_name(node)
    obj = bpy.data.objects.new(name, None)
    obj.empty_display_type = 'CUBE'
    obj.empty_display_size = 1.0
    obj['max_conversion_backend'] = 'unsupported-placeholder'
    obj['max_source_class'] = get_cls_name(msh).strip("'")
    obj['max_conversion_warnings'] = 'Third-party geometry requires a dedicated evaluator'
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    print("\tnative geometry placeholder '%s': unsupported %s" % (name, get_cls_name(msh)))
    return obj


def _mnmesh_state_from_editable_poly(mesh):
    """Preserve the pre-triangulation MNMesh component domains for replay."""
    if not mesh.points or not mesh.verts:
        return None
    try:
        from .mnmesh_replay import MNMapChannel, MNMeshState

        vertices = [
            tuple(float(value) for value in mesh.verts[index:index + 3])
            for index in range(0, len(mesh.verts), 3)
        ]
        faces = []
        materials = []
        smoothing = []
        source_indices = []
        requires_saved_triangulation = False
        for source_index, point in enumerate(mesh.points):
            if not point.points or (point.flags & MN_DEAD):
                continue
            face = mesh.remap_face(point.points)
            if face is None or len(face) < 3:
                return None
            if len(set(face)) != len(face):
                # MAX permits a compound MNFace boundary to revisit vertices.
                # Blender cannot store that n-gon directly, but 0x011A keeps
                # its authoritative triangle-corner table in ``fbits``.
                requires_saved_triangulation = True
                break
            faces.append(tuple(face))
            materials.append(int(point.group))
            smoothing.append(int(point.flag3))
            source_indices.append(source_index)
        if requires_saved_triangulation:
            faces = []
            materials = []
            smoothing = []
            source_indices = []
            corner_indices = []
            for source_index, point in enumerate(mesh.points):
                if not point.points or (point.flags & MN_DEAD):
                    continue
                face = mesh.remap_face(point.points)
                if face is None or len(face) < 3:
                    return None
                triangles = (
                    _mnface_triangle_corners(len(face), point.fbits)
                    if len(face) >= 4 and point.fbits else None)
                if triangles is not None:
                    mapped = [
                        tuple(face[corner] for corner in triangle)
                        for triangle in triangles
                    ]
                    if not all(len(set(triangle)) == 3 for triangle in mapped):
                        return None
                    for triangle, corners in zip(mapped, triangles):
                        faces.append(triangle)
                        materials.append(int(point.group))
                        smoothing.append(int(point.flag3))
                        source_indices.append(source_index)
                        corner_indices.append(tuple(corners))
                    continue
                if len(set(face)) != len(face):
                    return None
                faces.append(tuple(face))
                materials.append(int(point.group))
                smoothing.append(int(point.flag3))
                source_indices.append(source_index)
                corner_indices.append(tuple(range(len(face))))
        else:
            corner_indices = [tuple(range(len(face))) for face in faces]
        if not faces:
            return None

        maps = {}
        channel_count = min(
            len(mesh.maps), len(mesh.cords), len(mesh.uvids))
        for index in range(channel_count):
            channel = int(mesh.maps[index])
            if channel in maps:
                continue
            coordinates = mesh.cords[index]
            map_faces = mesh.uvids[index]
            if (len(coordinates) % 3 or
                    len(map_faces) != len(mesh.points)):
                continue
            map_vertices = tuple(
                tuple(float(value) for value in coordinates[offset:offset + 3])
                for offset in range(0, len(coordinates), 3)
            )
            aligned = []
            valid = True
            for source_index, geometry_face, corners in zip(
                    source_indices, faces, corner_indices):
                try:
                    source_map_face = map_faces[source_index]
                    map_face = tuple(
                        int(source_map_face[corner]) for corner in corners)
                except (IndexError, TypeError, ValueError):
                    valid = False
                    break
                if (len(map_face) != len(geometry_face) or
                        any(value < 0 or value >= len(map_vertices)
                            for value in map_face)):
                    valid = False
                    break
                aligned.append(map_face)
            if valid:
                maps[channel] = MNMapChannel(
                    vertices=map_vertices, faces=tuple(aligned))
        ordered_edges = []
        seen_edges = set()
        for face in faces:
            for start, end in zip(face, face[1:] + face[:1]):
                key = (min(start, end), max(start, end))
                if key in seen_edges:
                    continue
                seen_edges.add(key)
                ordered_edges.append((start, end))
        edge_slot_map = calc_mnedge_slot_map(
            mesh.polys, mesh.raw_edge_count, len(vertices), ordered_edges)
        subdivision_edges, subdivision_face_edges = (
            calc_mnsubdivision_topology(
                mesh.polys, mesh.raw_edge_count, len(vertices), faces)
            if not requires_saved_triangulation else ((), ()))
        return MNMeshState(
            vertices=vertices,
            faces=faces,
            edges=ordered_edges,
            material_ids=materials,
            smoothing_groups=smoothing,
            map_channels=maps,
            vertex_slot_map=(
                tuple(mesh.vertex_slot_map)
                if mesh.vertex_slot_map and
                any(index < 0 for index in mesh.vertex_slot_map)
                else ()),
            edge_slot_map=edge_slot_map,
            subdivision_edges=subdivision_edges,
            subdivision_face_edges=subdivision_face_edges,
        )
    except (IndexError, TypeError, ValueError):
        return None


def _mnmesh_state_from_editable_mesh(
        mesh, *, merge_hidden_components=False):
    """Restore legacy Mesh polygons using MAX's authoritative hidden edges.

    A legacy Editable Mesh serializes triangles, but a non-visible shared edge
    is MAX's explicit record that the two triangles are one polygonal face.
    This is source topology metadata, not geometric quad guessing.  The
    reconstructed state also carries the corresponding UV loop, material and
    smoothing-group domains.
    """

    records = list(getattr(mesh, 'face_records', ()))
    if not mesh.verts or not records:
        return None
    try:
        from .mnmesh_replay import MNMapChannel, MNMeshState

        vertices = [
            tuple(float(value) for value in mesh.verts[index:index + 3])
            for index in range(0, len(mesh.verts), 3)
        ]
        parent = list(range(len(records)))

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(first, second):
            first_root = find(first)
            second_root = find(second)
            if first_root != second_root:
                parent[second_root] = first_root

        hidden_edges = {}
        for face_index, (face, _smoothing, visibility, _material) in enumerate(
                records):
            if len(face) != 3 or len(set(face)) != 3:
                return None
            for edge_index, start in enumerate(face):
                end = face[(edge_index + 1) % 3]
                if not (visibility & (1 << edge_index)):
                    hidden_edges.setdefault(
                        frozenset((start, end)), []).append(face_index)
        for incidents in hidden_edges.values():
            if len(incidents) == 2:
                union(incidents[0], incidents[1])

        components = {}
        for face_index in range(len(records)):
            components.setdefault(find(face_index), []).append(face_index)
        component_faces = []
        for values in sorted(
                components.values(), key=lambda items: min(items)):
            # MeshSmooth/TurboSmooth first converts the TriMesh into its
            # polygon cage by joining the complete connected component of
            # hidden display edges.  That may produce ordinary n-gons larger
            # than a quad and is required for MAX-compatible subdivision
            # counts.  Other modifier stacks keep the conservative historic
            # two-triangle merge because deforming a large n-gon before it is
            # tessellated can change an authored TriMesh surface.
            if merge_hidden_components or len(values) <= 2:
                component_faces.append(values)
            else:
                component_faces.extend((index,) for index in sorted(values))

        faces = []
        materials = []
        smoothing_groups = []
        boundary_sources = []
        for triangle_indices in component_faces:
            edge_counts = {}
            directed_edges = []
            for triangle_index in sorted(triangle_indices):
                triangle = records[triangle_index][0]
                for edge_index, start in enumerate(triangle):
                    end = triangle[(edge_index + 1) % 3]
                    key = frozenset((start, end))
                    edge_counts[key] = edge_counts.get(key, 0) + 1
                    directed_edges.append((
                        triangle_index, edge_index, start, end, key))
            boundary = [
                value for value in directed_edges
                if edge_counts[value[4]] == 1
            ]
            if len(boundary) < 3:
                return None
            outgoing = {}
            for value in boundary:
                outgoing.setdefault(value[2], []).append(value)
            if any(len(values) != 1 for values in outgoing.values()):
                return None
            ordered = []
            current = boundary[0]
            start_vertex = current[2]
            for _step in range(len(boundary)):
                ordered.append(current)
                next_vertex = current[3]
                if next_vertex == start_vertex:
                    break
                candidates = outgoing.get(next_vertex, ())
                if len(candidates) != 1:
                    return None
                current = candidates[0]
            if (len(ordered) != len(boundary) or
                    ordered[-1][3] != start_vertex):
                return None
            face = tuple(value[2] for value in ordered)
            if len(set(face)) != len(face):
                return None
            faces.append(face)
            component_materials = {
                records[index][3] for index in triangle_indices
            }
            if len(component_materials) != 1:
                return None
            materials.append(component_materials.pop())
            smoothing = 0
            for index in triangle_indices:
                smoothing |= int(records[index][1])
            smoothing_groups.append(smoothing)
            boundary_sources.append(tuple(ordered))

        # This state is used to replace a fully populated legacy triangle
        # mesh.  It must therefore be all-or-nothing for every serialized map
        # channel: returning a partial state would make a successful quad
        # reconstruction silently discard UVs or vertex colours.
        if (len(mesh.maps) != len(mesh.cords) or
                len(mesh.maps) != len(mesh.uvids)):
            return None
        maps = {}
        for channel_index in range(len(mesh.maps)):
            channel = int(mesh.maps[channel_index])
            if channel in maps:
                continue
            coordinates = mesh.cords[channel_index]
            source_map_faces = mesh.uvids[channel_index]
            if (len(coordinates) % 3 or
                    len(source_map_faces) != len(records)):
                return None
            map_vertices = tuple(
                tuple(float(value) for value in
                      coordinates[index:index + 3])
                for index in range(0, len(coordinates), 3)
            )
            map_faces = []
            valid = True
            for ordered in boundary_sources:
                map_face = []
                for triangle_index, edge_index, _start, _end, _key in ordered:
                    source_map_face = source_map_faces[triangle_index]
                    if len(source_map_face) != 3:
                        valid = False
                        break
                    map_index = int(source_map_face[edge_index])
                    if map_index < 0 or map_index >= len(map_vertices):
                        valid = False
                        break
                    map_face.append(map_index)
                if not valid:
                    break
                map_faces.append(tuple(map_face))
            if not valid:
                return None
            maps[channel] = MNMapChannel(
                vertices=map_vertices, faces=tuple(map_faces))

        # Edit Poly BitArray selections address the MNMesh edge array that
        # results from converting the legacy triangle Mesh.  MAX retains the
        # first-seen order of surviving source triangle edges while removing
        # hidden diagonals; rebuilding from the merged polygon order changes
        # those indices even when the edge count is identical.  Preserve the
        # source provenance so later Cap/Chamfer/Connect selections point at
        # the same borders as they do in MAX.
        live_edge_keys = {
            frozenset((start, end))
            for face in faces
            for start, end in zip(face, face[1:] + face[:1])
        }
        ordered_edges = []
        seen_edge_keys = set()
        for face, _smoothing, _visibility, _material in records:
            for edge_index, start in enumerate(face):
                end = face[(edge_index + 1) % len(face)]
                key = frozenset((start, end))
                if key not in live_edge_keys or key in seen_edge_keys:
                    continue
                seen_edge_keys.add(key)
                ordered_edges.append((start, end))
        if seen_edge_keys != live_edge_keys:
            return None

        # MAX converts a legacy TriMesh to MNMesh before MeshSmooth and
        # TurboSmooth evaluation.  That conversion removes dead geometry
        # vertex slots which are not referenced by any reconstructed polygon.
        # Blender's Subdivision Surface geometry node preserves loose
        # vertices, so retaining those serialized cache slots produces the
        # same surface/triangle count but too many evaluated vertices.  Only
        # compact the full hidden-edge cage requested by subdivision stacks;
        # the ordinary Editable Mesh path keeps the original slot domain for
        # later legacy component selections.  Do this after reconstructing
        # MAX's source edge order, then remap both domains together.
        if merge_hidden_components:
            used_vertices = sorted({index for face in faces for index in face})
            if len(used_vertices) != len(vertices):
                vertex_remap = {
                    old_index: new_index
                    for new_index, old_index in enumerate(used_vertices)
                }
                vertices = [vertices[index] for index in used_vertices]
                faces = [
                    tuple(vertex_remap[index] for index in face)
                    for face in faces
                ]
                ordered_edges = [
                    (vertex_remap[start], vertex_remap[end])
                    for start, end in ordered_edges
                ]

        return MNMeshState(
            vertices=vertices,
            faces=faces,
            edges=ordered_edges,
            material_ids=materials,
            smoothing_groups=smoothing_groups,
            map_channels=maps,
        )
    except (IndexError, TypeError, ValueError):
        return None


def _emit_preserved_original_topology(obj, state, *, source):
    """Swap a validated polygon state onto ``obj`` for the opt-in feature."""

    if obj is None or state is None:
        return False
    try:
        from .conversion_backend import NativeGeometryBackend
        NativeGeometryBackend._emit_mnmesh_state(obj, state)
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        print('\tOriginalQuadTopologyWarning: %s' % exc)
        return False
    obj['max_preserve_original_quad_topology'] = True
    obj['max_original_topology'] = str(source)
    obj['max_original_quad_faces'] = sum(
        1 for face in state.faces if len(face) == 4)
    obj['max_original_ngon_faces'] = sum(
        1 for face in state.faces if len(face) > 4)
    return True


def create_editable_poly(context, settings, node, msh, mat, *,
                         return_mnmesh_state=False,
                         max_triobject_order=False):
    polychunk = msh.get_first(0x08FE)
    created = []
    mnmesh_state = None
    preserve_original_polygons = _settings_preserve_original_quad_topology(
        settings)
    if (polychunk):
        mesh = Mesh3d()
        for child in polychunk.children:
            if isinstance(child.data, (tuple, array.array)):
                created = create_shape(context, settings, node, mesh, mat)
            elif (child.types == 0x0100):
                mesh.verts, mesh.vertex_slot_map = calc_mnvert_slots(
                    child.data)
                mesh.raw_vertex_count = len(mesh.vertex_slot_map)
            elif (child.types == 0x0108):
                mesh.polys = get_poly_loops(child)
            elif (child.types == 0x010A):
                mesh.tris = get_tri_data(child)
                mesh.raw_edge_count = get_long(child.data, 0)[0]
            elif (child.types == 0x011A):
                mesh.points = calc_point_3d(child)
            elif (child.types == 0x0118):
                face, matid = get_face_chunks(child) 
                mesh.faces.append(face)
                mesh.mats.append(matid)
            elif (child.types == 0x0124):
                mesh.maps.append(get_long(child.data, 0)[0])
            elif (child.types == 0x0128):
                mesh.cords.append(calc_point_float(child.data))
            elif (child.types == 0x012B):
                mesh.uvids.append(get_poly_data(child))
            elif (child.types == 0x0310):
                mesh.polys = get_poly_data(child)
        if (mesh.points is not None):
            if return_mnmesh_state and not max_triobject_order:
                mnmesh_state = _mnmesh_state_from_editable_poly(mesh)
            mesh.set(
                mesh.points,
                preserve_original_polygons=preserve_original_polygons,
                max_triobject_order=max_triobject_order)
            created += create_shape(context, settings, node, mesh, mat)
            if max_triobject_order:
                for obj in created:
                    obj["max_triobject_order_exact"] = mesh.triobject_order_exact
        elif (mesh.faces is not None):
            mesh.remap_existing_faces()
            created += create_shape(context, settings, node, mesh, mat)
        elif (mesh.tris is not None) and 'UV' not in obtypes:
            created += create_shape(context, settings, node, mesh, mat)
    if return_mnmesh_state:
        return created, mnmesh_state
    return created


def create_editable_mesh(context, settings, node, msh, mat, *,
                         return_mnmesh_state=False,
                         merge_hidden_components=False,
                         force_triangles=False):
    meshchunk = msh.get_first(0x08FE)
    created = []
    mnmesh_state = None
    preserve_original_polygons = (not force_triangles and
        _settings_preserve_original_quad_topology(settings))
    if (meshchunk):
        editmesh = Mesh3d()
        legacy_mesh = get_guid(msh) == 0x019
        cnt = 0x0916 if legacy_mesh else 0x2394
        uvm = 0x0918 if legacy_mesh else 0x2396
        # 0x0924 is the old Editable Mesh map-channel marker.  Current
        # EPoly/Editable Mesh caches store the actual channel id in 0x0959;
        # their 0x0924 payload is a support/flag mask and may be zero.  Pairing
        # that mask with 0x2394/0x2396 made channel 1 become vertex colors and
        # left otherwise valid meshes (notably 007_Pillow2) without UVs.
        map_channel_chunk = 0x0924 if legacy_mesh else 0x0959
        vertex_chunk = meshchunk.get_first(0x0914)
        faceid_chunk = meshchunk.get_first(0x0912)
        if (vertex_chunk and faceid_chunk):
            editmesh.verts = get_point_array(vertex_chunk.data)
            editmesh.face_records = get_mesh_face_records(faceid_chunk.data)
            editmesh.faces = [list(record[0])
                              for record in editmesh.face_records]
            editmesh.mats = [record[3]
                             for record in editmesh.face_records]
            editmesh.smoothing_groups = [record[1]
                                         for record in editmesh.face_records]
            # ``Mesh.validate`` is destructive for legal MAX meshes that use
            # coincident vertices/faces (two-sided fabric shells are common):
            # Blender removes those records even though MAX MeshSmooth keeps
            # them in its control cage.  The serialized TriMesh records are
            # cheap to range-check here, so invoke Blender's repair pass only
            # for genuinely malformed face indices.
            vertex_count = len(editmesh.verts) // 3
            editmesh.needs_blender_validation = any(
                len(face) != 3
                or len(set(face)) != len(face)
                or any(index < 0 or index >= vertex_count for index in face)
                for face in editmesh.faces
            )
            for chunk in meshchunk.children:
                if (chunk.types == map_channel_chunk):
                    editmesh.maps.append(get_long(chunk.data, 0)[0])
                elif (chunk.types == cnt):
                    editmesh.cords.append(get_point_array(chunk.data))
                elif (chunk.types == uvm):
                    editmesh.uvids.append(get_uvw_coords(chunk))
            # Legacy Mesh itself contains triangles.  When a MAX hidden edge
            # proves a polygon boundary, rebuild only in the explicit opt-in
            # mode; otherwise preserve the serialized triangle topology.
            if (return_mnmesh_state or preserve_original_polygons) and not force_triangles:
                mnmesh_state = _mnmesh_state_from_editable_mesh(
                    editmesh,
                    merge_hidden_components=merge_hidden_components)
            created += create_shape(context, settings, node, editmesh, mat)
            if (preserve_original_polygons and mnmesh_state is not None and
                    len(created) == 1):
                _emit_preserved_original_topology(
                    created[0], mnmesh_state,
                    source='legacy Mesh hidden-diagonal polygons')
    if return_mnmesh_state:
        return created, mnmesh_state
    return created


def flatten_derived_object(wrapper):
    """Return an outer-to-inner modifier list and the real base object."""
    modifiers = []
    current = wrapper
    seen = set()
    while current is not None and get_guid(current) in {0x2032, 0x2033} and id(current) not in seen:
        seen.add(id(current))
        refs = get_references(current)
        if not refs:
            return modifiers, None
        modifiers.extend(refs[:-1])
        current = refs[-1]
    return modifiers, current


def resolve_substitute_mesh_base(modifiers, base):
    """Replace the lower stack with a Substitute modifier's embedded mesh.

    MAX serializes the chosen replacement object as a direct modifier
    reference.  Continuing down to the original spline imports only an empty
    path; the referenced Editable Mesh is the actual evaluation base for every
    modifier above Substitute.
    """

    for index in range(len(modifiers) - 1, -1, -1):
        modifier = modifiers[index]
        if get_guid(modifier) != SUBSTITUTE_MOD:
            continue
        replacement = next((
            reference for reference in reversed(get_references(modifier))
            if (reference is not None and reference.get_first(0x08FE) and
                get_guid(reference) in {EDIT_MESH, EDIT_POLY, POLY_MESH})
        ), None)
        if replacement is None:
            continue
        # Keep the Substitute record itself so the conversion report can
        # distinguish a verified replacement from an unsupported omission.
        # Modifiers below it belong to the discarded original base.
        return modifiers[:index + 1], replacement, modifier
    return modifiers, base, None


def create_shell(context, settings, node, shell, mat, mtx):
    from .conversion_backend import (
        EDIT_MESH_MOD,
        EDIT_POLY_MOD,
        MESHSMOOTH,
        SYMMETRY,
        TURBOSMOOTH,
        apply_mesh_modifier_stack,
        bake_pending_mesh_modifiers,
        convert_modifier_stack,
    )

    modifiers, base = flatten_derived_object(shell)
    modifiers, base, substitute = resolve_substitute_mesh_base(
        modifiers, base)
    bottom_modifier = next((modifier for modifier in reversed(modifiers)
                            if get_guid(modifier) != SUBSTITUTE_MOD), None)
    edit_mesh_input = (bottom_modifier is not None and
                       get_guid(bottom_modifier) == EDIT_MESH_MOD)
    if substitute is None:
        created, report = convert_modifier_stack(
            context, sys.modules[__name__], node, shell)
    else:
        created, report = [], None
    filename, obtypes, search = settings
    preserve_original_quad_topology = _settings_preserve_original_quad_topology(
        settings)
    native_created = bool(created)
    if not created:
        base_uid = get_guid(base)
        object_list.clear()
        explicit_mnmesh_states = None
        if base_uid in {POLY_MESH, EDIT_POLY}:
            preserve_mnmesh = (preserve_original_quad_topology or
                _boolean3_polygon_source_depth > 0 or any(
                get_guid(modifier) in {
                    EDIT_POLY_MOD, SYMMETRY, TURBOSMOOTH, MESHSMOOTH,
                }
                for modifier in modifiers))
            if preserve_mnmesh:
                created, mnmesh_state = create_editable_poly(
                    context, settings, node, base, mat,
                    return_mnmesh_state=True,
                    max_triobject_order=edit_mesh_input)
            else:
                created = create_editable_poly(
                    context, settings, node, base, mat,
                    max_triobject_order=edit_mesh_input)
                mnmesh_state = None
            if mnmesh_state is not None and len(created) == 1:
                explicit_mnmesh_states = {
                    id(created[0]): mnmesh_state,
                }
        elif (base is not None and base.get_first(0x08FE) and
              base_uid in {0x10, 0x11, 0x12, 0x16, 0x19, EDIT_MESH}):
            preserve_mnmesh = (preserve_original_quad_topology or
                _boolean3_polygon_source_depth > 0 or any(
                get_guid(modifier) in {
                    EDIT_POLY_MOD, SYMMETRY, TURBOSMOOTH, MESHSMOOTH,
                }
                for modifier in modifiers))
            if preserve_mnmesh:
                merge_hidden_components = any(
                    get_guid(modifier) in {TURBOSMOOTH, MESHSMOOTH}
                    for modifier in modifiers)
                created, mnmesh_state = create_editable_mesh(
                    context, settings, node, base, mat,
                    return_mnmesh_state=True,
                    merge_hidden_components=merge_hidden_components,
                    force_triangles=edit_mesh_input)
            else:
                created = create_editable_mesh(
                    context, settings, node, base, mat,
                    force_triangles=edit_mesh_input)
                mnmesh_state = None
            if mnmesh_state is not None and len(created) == 1:
                explicit_mnmesh_states = {
                    id(created[0]): mnmesh_state,
                }
        elif base_uid in {BOOLEAN, LEGACY_BOOLEAN}:
            # Boolean3 objects are commonly wrapped in a DerivedObject even
            # when no conventional modifiers are present.  Recurse into the
            # compound base instead of treating that wrapper as an empty
            # unsupported primitive.
            if base_uid == LEGACY_BOOLEAN:
                descriptors, warning = (
                    _legacy_boolean_operand_descriptors(base))
                created = create_boolean3(
                    context, settings, node, base, mat,
                    descriptors=descriptors, warning=warning,
                    source_label='Boolean')
            else:
                created = create_boolean3(
                    context, settings, node, base, mat)
        elif base_uid in {0x10, 0x14, 0x19} and 'PRIMITIVE' in obtypes:
            # A current MAX DerivedObject commonly stores Edit Poly and
            # TurboSmooth above a parametric Box.  The modifier data may not
            # expose an evaluated mesh, but dropping the complete node is
            # worse than preserving its base primitive and the safe part of
            # the stack.
            created = create_box(context, settings, node, base, mat, mtx)
        elif base_uid == CHAMFER_BOX and 'PRIMITIVE' in obtypes:
            created = create_chamfer_box(
                context, settings, node, base, mat, mtx)
        elif base_uid == CHAMFER_CYLINDER and 'PRIMITIVE' in obtypes:
            created = create_chamfer_cylinder(
                context, settings, node, base, mat, mtx)
        elif base_uid == CAPSULE and 'PRIMITIVE' in obtypes:
            created = create_capsule(
                context, settings, node, base, mat, mtx)
        elif base_uid == 0x011 and 'PRIMITIVE' in obtypes:
            created = create_sphere(context, settings, node, base, mat, mtx)
        elif base_uid == 0x012 and 'PRIMITIVE' in obtypes:
            created = create_cylinder(
                context, settings, node, base, mat, mtx,
                preserve_edit_poly_order=any(
                    get_guid(modifier) == EDIT_POLY_MOD
                    for modifier in modifiers))
        elif base_uid == 0x020 and 'PRIMITIVE' in obtypes:
            created = create_torus(context, settings, node, base, mat, mtx)
        elif base_uid == TUBE and 'PRIMITIVE' in obtypes:
            created = create_tube(context, settings, node, base, mat, mtx)
        elif base_uid == CONE and 'PRIMITIVE' in obtypes:
            created = create_cone(context, settings, node, base, mat, mtx)
        elif base_uid == PLANE and 'PRIMITIVE' in obtypes:
            created = create_plane(context, settings, node, base, mat, mtx)
        if created:
            # MAX Symmetry and Catmull-Clark modifiers evaluate the original
            # MNMesh polygon domain.  The cached display Mesh stores those
            # polygons as triangles with hidden diagonals; using that fallback
            # both changes a Symmetry slice and subdivides every hidden
            # diagonal.  Restore the decoded polygon loops before either
            # topology-dependent stage evaluates them.
            polygon_domain_modifiers = {
                SYMMETRY, TURBOSMOOTH, MESHSMOOTH,
            }
            needs_polygon_domain = any(
                get_guid(modifier) in polygon_domain_modifiers
                for modifier in modifiers)
            if (explicit_mnmesh_states and
                    (needs_polygon_domain or
                     _boolean3_polygon_source_depth > 0)):
                from .conversion_backend import NativeGeometryBackend
                for source_obj in created:
                    source_state = explicit_mnmesh_states.get(id(source_obj))
                    if source_state is None:
                        continue
                    try:
                        NativeGeometryBackend._emit_mnmesh_state(
                            source_obj, source_state)
                    except (RuntimeError, TypeError, ValueError) as exc:
                        label = (
                            'ModifierPolygonWarning'
                            if needs_polygon_domain else
                            'Boolean3PolygonWarning')
                        print('\t%s: %s' % (label, exc))
            boolean_ready = True
            if base_uid in {BOOLEAN, LEGACY_BOOLEAN} and modifiers:
                boolean_ready, bake_report = bake_pending_mesh_modifiers(
                    context, sys.modules[__name__], created,
                    purpose='MAX Boolean3')
                if boolean_ready:
                    for obj in created:
                        _append_modifier_diagnostic(
                            obj, 'max_applied_modifiers',
                            'Boolean3 result (baked before outer modifiers)')
                else:
                    report = bake_report
                    report.ignored.extend(
                        get_cls_name(modifier).strip("'")
                        for modifier in modifiers)
                    report.warnings.append(
                        'Boolean3 could not be baked before its outer '
                        'modifier stack')
                    for obj in created:
                        obj['max_partial_geometry'] = True
            if boolean_ready:
                report = apply_mesh_modifier_stack(
                    context, sys.modules[__name__], created, modifiers,
                    wrapper=shell, base_uid=base_uid, owner_node=node,
                    source_dir=os.path.dirname(filename), image_search=search,
                    explicit_mnmesh_states=explicit_mnmesh_states)

    if created and 'MATERIAL' in obtypes:
        for obj in created:
            if native_created:
                adjust_material(filename, search, obj, mat)
            polygons = getattr(getattr(obj, 'data', None), 'polygons', ())
            slot_count = len(getattr(obj.data, 'materials', ()))
            if polygons:
                material_indices = [0] * len(polygons)
                try:
                    polygons.foreach_get('material_index', material_indices)
                    normalized = (
                        [0] * len(material_indices) if slot_count <= 1 else
                        [index if 0 <= index < slot_count else 0
                         for index in material_indices]
                    )
                    if normalized != material_indices:
                        polygons.foreach_set('material_index', normalized)
                except (AttributeError, RuntimeError, TypeError):
                    for polygon in polygons:
                        if (slot_count <= 1 or polygon.material_index < 0
                                or polygon.material_index >= slot_count):
                            polygon.material_index = 0
    if created and (report.approximated or report.ignored or report.warnings):
        details = []
        if report.applied:
            details.append("applied=" + ",".join(dict.fromkeys(report.applied)))
        if report.approximated:
            details.append("approximated=" + ",".join(dict.fromkeys(report.approximated)))
        if report.ignored:
            details.append("ignored=" + ",".join(dict.fromkeys(report.ignored)))
        if report.warnings:
            details.append("warnings=" + " | ".join(dict.fromkeys(report.warnings)))
        print("\tnative geometry '%s': %s" % (get_node_name(node), "; ".join(details)))
    return created


def create_plane(context, settings, node, plane, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search = settings
    parablock = get_references(plane)[0]
    # Current MAX Plane objects store Length/Width as PB2 indices 0/1.  The
    # older positional decoder accidentally read unrelated child records in
    # current files.  Keep that decoder only as a compatibility fallback.
    length = get_param_float(parablock, 0, float('nan'))
    width = get_param_float(parablock, 1, float('nan'))
    if (not math.isfinite(length) or not math.isfinite(width) or
            abs(length) <= 1.0e-12 or abs(width) <= 1.0e-12):
        if len(parablock.children[1].data) > 11:
            values = parablock.children
            length = get_float(values[1].data, len(values[1].data)-4)[0]
            width = get_float(values[2].data, len(values[2].data)-4)[0]
        else:
            try:
                length = get_float(
                    parablock.children[2].get_first(0x100).data)[0]
                width = get_float(
                    parablock.children[3].get_first(0x100).data)[0]
            except Exception:
                length = UNPACK_BOX_DATA(parablock.children[1].data)[6]
                width = UNPACK_BOX_DATA(parablock.children[2].data)[6]

    # MAX Plane PB2 indices 2/3 are the two segment counts.  Preserve the
    # complete component order because committed Edit Poly selections and
    # point-delta arrays address these exact MNVert/MNEdge slots.
    x_segments = max(1, get_param_int(parablock, 2, 1))
    y_segments = max(1, get_param_int(parablock, 3, 1))
    width = float(width)
    length = float(length)
    vertices = []
    for y_index in range(y_segments + 1):
        y = -length * 0.5 + length * y_index / y_segments
        for x_index in range(x_segments + 1):
            x = -width * 0.5 + width * x_index / x_segments
            vertices.append((x, y, 0.0))
    row = x_segments + 1
    faces = []
    for y_index in range(y_segments):
        for x_index in range(x_segments):
            lower = y_index * row + x_index
            # This winding reproduces MAX Plane's first-seen MNEdge order.
            faces.append((lower, lower + row,
                          lower + row + 1, lower + 1))
    mesh = bpy.data.meshes.new((name.data if name is not None else "Plane") +
                               " Mesh")
    mesh.from_pydata(vertices, (), faces)
    uv_layer = mesh.uv_layers.new(name="UVMap", do_init=False)
    uv_values = []
    for polygon in mesh.polygons:
        for vertex_index in polygon.vertices:
            x_index = vertex_index % row
            y_index = vertex_index // row
            uv_values.extend((
                x_index / x_segments,
                y_index / y_segments,
            ))
    uv_layer.data.foreach_set("uv", uv_values)
    mesh.update()
    obj = bpy.data.objects.new(
        name.data if name is not None else "Plane", mesh)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    obj["max_parametric_plane_order"] = True
    obj["max_plane_width_segments"] = int(x_segments)
    obj["max_plane_length_segments"] = int(y_segments)
    if ('MATERIAL' in obtypes):
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def _max_order_box_geometry(
        width, length, depth, width_segments=1, length_segments=1,
        height_segments=1):
    """Build a parametric MAX Box in its saved MNVert/MNFace order.

    MAX stores the complete bottom grid first, then the complete top grid.
    Intermediate height levels contain perimeter vertices only, starting at
    the lower-left front corner and walking front, right, back and left.  Face
    slots are caps first followed by those same four sides.  Edit Poly delta
    arrays and BitArrays address this order directly, so a six-face Blender
    cube is not a valid substitute when any segment count exceeds one.
    """

    width = abs(float(width))
    length = abs(float(length))
    depth = float(depth)
    width_segments = max(1, int(width_segments))
    length_segments = max(1, int(length_segments))
    height_segments = max(1, int(height_segments))

    row = width_segments + 1
    grid_size = row * (length_segments + 1)
    vertices = []
    for z in (0.0, depth):
        for y_index in range(length_segments + 1):
            y = -length * 0.5 + length * y_index / length_segments
            for x_index in range(width_segments + 1):
                x = -width * 0.5 + width * x_index / width_segments
                vertices.append((x, y, z))

    boundary_coordinates = (
        [(x_index, 0) for x_index in range(width_segments + 1)] +
        [(width_segments, y_index)
         for y_index in range(1, length_segments + 1)] +
        [(x_index, length_segments)
         for x_index in range(width_segments - 1, -1, -1)] +
        [(0, y_index)
         for y_index in range(length_segments - 1, 0, -1)]
    )
    layer_boundaries = []
    bottom = {
        (x_index, y_index): y_index * row + x_index
        for x_index, y_index in boundary_coordinates
    }
    layer_boundaries.append(bottom)
    for z_index in range(1, height_segments):
        z = depth * z_index / height_segments
        boundary = {}
        for x_index, y_index in boundary_coordinates:
            x = -width * 0.5 + width * x_index / width_segments
            y = -length * 0.5 + length * y_index / length_segments
            boundary[(x_index, y_index)] = len(vertices)
            vertices.append((x, y, z))
        layer_boundaries.append(boundary)
    top = {
        (x_index, y_index): grid_size + y_index * row + x_index
        for x_index, y_index in boundary_coordinates
    }
    layer_boundaries.append(top)

    faces = []
    for y_index in range(length_segments):
        for x_index in range(width_segments):
            lower = y_index * row + x_index
            faces.append((lower, lower + row,
                          lower + row + 1, lower + 1))
    for y_index in range(length_segments):
        for x_index in range(width_segments):
            lower = grid_size + y_index * row + x_index
            faces.append((lower, lower + 1,
                          lower + row + 1, lower + row))

    sides = (
        [(x_index, 0) for x_index in range(width_segments + 1)],
        [(width_segments, y_index)
         for y_index in range(length_segments + 1)],
        [(x_index, length_segments)
         for x_index in range(width_segments, -1, -1)],
        [(0, y_index)
         for y_index in range(length_segments, -1, -1)],
    )
    for side in sides:
        for z_index in range(height_segments):
            lower = layer_boundaries[z_index]
            upper = layer_boundaries[z_index + 1]
            for start, end in zip(side, side[1:]):
                faces.append((lower[start], lower[end],
                              upper[end], upper[start]))

    if depth < 0.0:
        faces = [tuple(reversed(face)) for face in faces]
    return vertices, faces


def create_box(context, settings, node, box, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search = settings
    references = get_references(box)
    if references:
        parablock = references[0]
        values = parablock.children
        length = get_param_float(parablock, 0, float('nan'))
        width = get_param_float(parablock, 1, float('nan'))
        depth = get_param_float(parablock, 2, float('nan'))
        if (not all(math.isfinite(value) for value in
                    (length, width, depth)) or
                abs(length) <= 1.0e-12 or abs(width) <= 1.0e-12 or
                abs(depth) <= 1.0e-12):
            length = width = depth = float('nan')
        if (not math.isfinite(length) and len(values) > 3 and
                len(values[1].data) > 11):
            length = get_float(values[1].data, len(values[1].data)-4)[0]
            width = get_float(values[2].data, len(values[2].data)-4)[0]
            depth = get_float(values[3].data, len(values[3].data)-4)[0]
        elif not math.isfinite(length):
            try:
                length = get_float(values[2].get_first(0x100).data)[0]
                width = get_float(values[3].get_first(0x100).data)[0]
                depth = get_float(values[4].get_first(0x100).data)[0]
            except Exception:
                length = UNPACK_BOX_DATA(values[1].data)[6]
                width  = UNPACK_BOX_DATA(values[2].data)[6]
                depth = UNPACK_BOX_DATA(values[3].data)[6]
        width_segments = max(1, get_param_int(parablock, 3, 1))
        length_segments = max(1, get_param_int(parablock, 4, 1))
        height_segments = max(1, get_param_int(parablock, 5, 1))
        vertices, faces = _max_order_box_geometry(
            width, length, depth,
            width_segments, length_segments, height_segments)
        object_name = name.data if name is not None else "Box"
        mesh = bpy.data.meshes.new(object_name + " Mesh")
        mesh.from_pydata(vertices, (), faces)
        uv_layer = mesh.uv_layers.new(name="UVMap", do_init=False)
        uv_values = []
        width_value = abs(float(width))
        length_value = abs(float(length))
        depth_value = float(depth)
        for polygon in mesh.polygons:
            coordinates = [mesh.vertices[index].co
                           for index in polygon.vertices]
            constant_z = max(point.z for point in coordinates) - min(
                point.z for point in coordinates) <= 1.0e-8
            constant_y = max(point.y for point in coordinates) - min(
                point.y for point in coordinates) <= 1.0e-8
            for point in coordinates:
                if constant_z:
                    uv_values.extend((
                        point.x / width_value + 0.5,
                        point.y / length_value + 0.5))
                elif constant_y:
                    uv_values.extend((
                        point.x / width_value + 0.5,
                        point.z / depth_value))
                else:
                    uv_values.extend((
                        point.y / length_value + 0.5,
                        point.z / depth_value))
        uv_layer.data.foreach_set("uv", uv_values)
        mesh.update()
        obj = bpy.data.objects.new(object_name, mesh)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
        obj["max_parametric_box_order"] = True
        obj["max_box_width_segments"] = int(width_segments)
        obj["max_box_length_segments"] = int(length_segments)
        obj["max_box_height_segments"] = int(height_segments)
        if ('MATERIAL' in obtypes):
            adjust_material(filename, search, obj, mat)
    else:
        obj = bpy.data.objects.new(name.data, None)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
        obj.empty_display_type = 'CUBE'
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def _max_chamfer_box_geometry(width, length, height, fillet, segments):
    """Return MAX-compatible ChamferBox vertices and triangle faces.

    MAX builds each rounded corner as a spherical grid rather than BMesh's
    miter patch.  With one flat segment on each axis this produces
    ``8 * (segments ** 2 + segments + 1)`` vertices and ``2V - 4``
    triangles.  Keeping that layout matters to outer FFD/UVW modifiers and
    restores the component counts saved by the MAX primitive.
    """

    width = abs(float(width))
    length = abs(float(length))
    height = abs(float(height))
    # MAX keeps a 0.01-system-unit centre strip when the authored fillet is
    # at or above half the smallest dimension (for a 20-unit carpet this is
    # 9.995 on each side, not two coincident 10.0 rings).  Preserving that
    # guard also preserves the otherwise coincident patch vertex slots.
    fillet_limit = max(
        0.0, min(width, length, height) * 0.5 - 0.005)
    fillet = max(0.0, min(abs(float(fillet)), fillet_limit))
    segments = max(1, int(segments))
    if fillet <= 1.0e-12:
        x = width * 0.5
        y = length * 0.5
        vertices = [
            (-x, -y, 0.0), (x, -y, 0.0),
            (x, y, 0.0), (-x, y, 0.0),
            (-x, -y, height), (x, -y, height),
            (x, y, height), (-x, y, height),
        ]
        faces = [
            (0, 2, 1), (0, 3, 2),
            (4, 5, 6), (4, 6, 7),
            (0, 1, 5), (0, 5, 4),
            (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6),
            (3, 0, 4), (3, 4, 7),
        ]
        return vertices, faces, 4

    inner_x = width * 0.5 - fillet
    inner_y = length * 0.5 - fillet
    vertices = []

    # MAX stores four cap corners plus a sequence of equally-sized rounded
    # perimeter rings.  Ring order is counter-clockwise when viewed from +Z.
    top_corners = [
        (-inner_x, inner_y, height),
        (-inner_x, -inner_y, height),
        (inner_x, -inner_y, height),
        (inner_x, inner_y, height),
    ]
    vertices.extend(top_corners)

    def append_ring(radius, z_value):
        start = len(vertices)
        for corner in range(4):
            for step in range(segments + 1):
                angle = (math.pi * 0.5) * (step / segments)
                sine = math.sin(angle)
                cosine = math.cos(angle)
                if corner == 0:       # north-west: north -> west
                    point = (-inner_x - radius * sine,
                             inner_y + radius * cosine, z_value)
                elif corner == 1:     # south-west: west -> south
                    point = (-inner_x - radius * cosine,
                             -inner_y - radius * sine, z_value)
                elif corner == 2:     # south-east: south -> east
                    point = (inner_x + radius * sine,
                             -inner_y - radius * cosine, z_value)
                else:                 # north-east: east -> north
                    point = (inner_x + radius * cosine,
                             inner_y + radius * sine, z_value)
                vertices.append(point)
        return start

    ring_starts = []
    for index in range(1, segments + 1):
        angle = (math.pi * 0.5) * (index / segments)
        radius = fillet * math.sin(angle)
        z_value = height - fillet * (1.0 - math.cos(angle))
        ring_starts.append(append_ring(radius, z_value))
    ring_starts.append(append_ring(fillet, fillet))
    for index in range(segments - 1, 0, -1):
        angle = (math.pi * 0.5) * (index / segments)
        radius = fillet * math.sin(angle)
        z_value = fillet * (1.0 - math.cos(angle))
        ring_starts.append(append_ring(radius, z_value))

    bottom_start = len(vertices)
    vertices.extend((x, y, 0.0) for x, y, _z in top_corners)
    ring_size = 4 * (segments + 1)

    def cap_faces(corner_start, ring_start, reverse=False):
        result = []
        # Central rectangle.
        result.extend(((corner_start, corner_start + 1, corner_start + 2),
                       (corner_start, corner_start + 2, corner_start + 3)))
        for corner in range(4):
            next_corner = (corner + 1) % 4
            group = ring_start + corner * (segments + 1)
            next_group = ring_start + next_corner * (segments + 1)
            centre = corner_start + corner
            centre_next = corner_start + next_corner
            # Rounded corner fan.
            for step in range(segments):
                result.append((centre, group + step, group + step + 1))
            # Straight section between neighbouring corner arcs.
            result.append((centre, group + segments, next_group))
            result.append((centre, next_group, centre_next))
        if reverse:
            return [tuple(reversed(face)) for face in result]
        return result

    top_faces = cap_faces(0, ring_starts[0])
    faces = list(top_faces)
    side_face_start = len(faces)
    for upper, lower in zip(ring_starts, ring_starts[1:]):
        for index in range(ring_size):
            next_index = (index + 1) % ring_size
            a = upper + index
            b = lower + index
            c = lower + next_index
            d = upper + next_index
            faces.append((a, b, c))
            faces.append((a, c, d))
    faces.extend(cap_faces(bottom_start, ring_starts[-1], reverse=True))
    return vertices, faces, side_face_start


def _max_segmented_chamfer_box_geometry(
        width, length, height, fillet, width_segments, length_segments,
        height_segments, fillet_segments):
    """Return MAX's complete segmented ChamferBox surface.

    The primitive is six segmented planar patches, twelve quarter-cylinder
    edge patches and eight spherical corner patches.  MAX shares vertices at
    every patch boundary; generating the same patch domain restores both its
    component counts and the authored planar subdivisions (the old fallback
    bevelled an unsubdivided cube and silently ignored all three axis segment
    values).
    """

    width = abs(float(width))
    length = abs(float(length))
    height = abs(float(height))
    fillet_limit = max(
        0.0, min(width, length, height) * 0.5 - 0.005)
    fillet = max(0.0, min(abs(float(fillet)), fillet_limit))
    width_segments = max(1, int(width_segments))
    length_segments = max(1, int(length_segments))
    height_segments = max(1, int(height_segments))
    fillet_segments = max(1, int(fillet_segments))
    if ((width_segments, length_segments, height_segments) == (1, 1, 1)):
        vertices, faces, _side_start = _max_chamfer_box_geometry(
            width, length, height, fillet, fillet_segments)
        return vertices, faces
    if fillet <= 1.0e-12:
        inner_x = width * 0.5
        inner_y = length * 0.5
        lower_z = 0.0
        upper_z = height
    else:
        inner_x = width * 0.5 - fillet
        inner_y = length * 0.5 - fillet
        lower_z = fillet
        upper_z = height - fillet

    vertices = []
    vertex_lookup = {}
    faces = []

    def vertex(point):
        point = tuple(float(value) for value in point)
        key = tuple(round(value, 12) for value in point)
        index = vertex_lookup.get(key)
        if index is None:
            index = len(vertices)
            vertex_lookup[key] = index
            vertices.append(point)
        return index

    def samples(first, last, segments):
        return [first + (last - first) * step / segments
                for step in range(segments + 1)]

    def add_grid(rows):
        for row in range(len(rows) - 1):
            for column in range(len(rows[row]) - 1):
                a = rows[row][column]
                b = rows[row][column + 1]
                c = rows[row + 1][column + 1]
                d = rows[row + 1][column]
                faces.extend(((a, b, c), (a, c, d)))

    x_values = samples(-inner_x, inner_x, width_segments)
    y_values = samples(-inner_y, inner_y, length_segments)
    z_values = samples(lower_z, upper_z, height_segments)

    # Six flat face patches.  Patch winding is normalized at the end, so the
    # same deterministic row/column order can be used on every side.
    add_grid([[vertex((x, y, height)) for x in x_values]
              for y in y_values])
    add_grid([[vertex((x, y, 0.0)) for x in x_values]
              for y in y_values])
    for sign in (-1.0, 1.0):
        add_grid([[vertex((sign * width * 0.5, y, z))
                   for y in y_values] for z in z_values])
        add_grid([[vertex((x, sign * length * 0.5, z))
                   for x in x_values] for z in z_values])

    if fillet > 1.0e-12:
        angles = [math.pi * 0.5 * step / fillet_segments
                  for step in range(fillet_segments + 1)]

        # Four edges parallel to X and four parallel to Y, split into top and
        # bottom quarter cylinders.
        for side_sign in (-1.0, 1.0):
            for top in (False, True):
                rows = []
                for angle in angles:
                    radial = fillet * math.sin(angle)
                    z_offset = fillet * (1.0 - math.cos(angle))
                    z = height - z_offset if top else z_offset
                    y = side_sign * (inner_y + radial)
                    rows.append([vertex((x, y, z)) for x in x_values])
                add_grid(rows)
            for top in (False, True):
                rows = []
                for angle in angles:
                    radial = fillet * math.sin(angle)
                    z_offset = fillet * (1.0 - math.cos(angle))
                    z = height - z_offset if top else z_offset
                    x = side_sign * (inner_x + radial)
                    rows.append([vertex((x, y, z)) for y in y_values])
                add_grid(rows)

        # Four vertical quarter cylinders.
        for x_sign in (-1.0, 1.0):
            for y_sign in (-1.0, 1.0):
                rows = []
                for z in z_values:
                    rows.append([
                        vertex((
                            x_sign * (inner_x + fillet * math.cos(angle)),
                            y_sign * (inner_y + fillet * math.sin(angle)),
                            z,
                        ))
                        for angle in angles
                    ])
                add_grid(rows)

        # Eight spherical corner patches.  The first latitude is a single
        # pole on the planar cap; subsequent rows form the MAX fan/quad grid.
        for x_sign in (-1.0, 1.0):
            for y_sign in (-1.0, 1.0):
                for top in (False, True):
                    pole = vertex((x_sign * inner_x, y_sign * inner_y,
                                   height if top else 0.0))
                    rows = []
                    for latitude in angles[1:]:
                        radial = fillet * math.sin(latitude)
                        z_offset = fillet * (1.0 - math.cos(latitude))
                        z = height - z_offset if top else z_offset
                        rows.append([
                            vertex((
                                x_sign * (inner_x +
                                          radial * math.cos(longitude)),
                                y_sign * (inner_y +
                                          radial * math.sin(longitude)),
                                z,
                            ))
                            for longitude in angles
                        ])
                    first = rows[0]
                    for column in range(fillet_segments):
                        faces.append((pole, first[column], first[column + 1]))
                    add_grid(rows)

    # All patches form one convex shell.  Normalize triangle winding against
    # the primitive centre instead of carrying twelve separate sign tables.
    centre = (0.0, 0.0, height * 0.5)
    oriented = []
    for face in faces:
        a, b, c = (vertices[index] for index in face)
        ab = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        ac = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        normal = (
            ab[1] * ac[2] - ab[2] * ac[1],
            ab[2] * ac[0] - ab[0] * ac[2],
            ab[0] * ac[1] - ab[1] * ac[0],
        )
        centroid = ((a[0] + b[0] + c[0]) / 3.0,
                    (a[1] + b[1] + c[1]) / 3.0,
                    (a[2] + b[2] + c[2]) / 3.0)
        outward = sum(normal[index] * (centroid[index] - centre[index])
                      for index in range(3))
        oriented.append(face if outward >= 0.0 else tuple(reversed(face)))
    return vertices, oriented


def _assign_chamfer_box_uv(mesh, width, length, height):
    """Assign a stable box projection to a native ChamferBox mesh."""

    width = max(abs(float(width)), 1.0e-12)
    length = max(abs(float(length)), 1.0e-12)
    height = max(abs(float(height)), 1.0e-12)
    z_min = min((vertex.co.z for vertex in mesh.vertices), default=0.0)
    values = []
    for polygon in mesh.polygons:
        normal = polygon.normal
        axis = max(range(3), key=lambda index: abs(normal[index]))
        for vertex_index in polygon.vertices:
            point = mesh.vertices[vertex_index].co
            if axis == 2:
                uv = (point.x / width + 0.5,
                      point.y / length + 0.5)
            elif axis == 1:
                uv = (point.x / width + 0.5,
                      (point.z - z_min) / height)
            else:
                uv = (point.y / length + 0.5,
                      (point.z - z_min) / height)
            values.extend(uv)
    if len(values) != len(mesh.loops) * 2:
        return
    layer = mesh.uv_layers.new(name="UVMap", do_init=False)
    layer.data.foreach_set("uv", values)
    mesh.uv_layers.active = layer
    try:
        layer.active_render = True
    except AttributeError:
        pass


def _assign_max_radial_primitive_uv(mesh, radius, height):
    """Assign MAX-style cap/side UVs to a closed radial primitive."""

    radius = max(abs(float(radius)), 1.0e-12)
    z_values = [float(vertex.co.z) for vertex in mesh.vertices]
    z_min = min(z_values, default=0.0)
    z_max = max(z_values, default=float(height))
    z_span = max(z_max - z_min, 1.0e-12)
    values = []
    for polygon in mesh.polygons:
        planar_cap = abs(float(polygon.normal.z)) > 0.9999
        face_uv = []
        for vertex_index in polygon.vertices:
            point = mesh.vertices[vertex_index].co
            if planar_cap:
                uv = (
                    float(point.x) / (2.0 * radius) + 0.5,
                    float(point.y) / (2.0 * radius) + 0.5,
                )
            else:
                angle = math.atan2(float(point.y), float(point.x))
                uv = (
                    (angle / (2.0 * math.pi)) % 1.0,
                    (float(point.z) - z_min) / z_span,
                )
            face_uv.append(uv)
        # Keep a triangle crossing the cylindrical seam locally continuous.
        if (not planar_cap and face_uv and
                max(value[0] for value in face_uv) -
                min(value[0] for value in face_uv) > 0.5):
            face_uv = [
                (u + 1.0 if u < 0.5 else u, v)
                for u, v in face_uv
            ]
        for uv in face_uv:
            values.extend(uv)
    if len(values) != len(mesh.loops) * 2:
        return
    layer = mesh.uv_layers.new(name="UVMap", do_init=False)
    layer.data.foreach_set("uv", values)
    mesh.uv_layers.active = layer
    try:
        layer.active_render = True
    except AttributeError:
        pass


def _max_capsule_geometry(radius, height, sides, height_segments,
                          height_type):
    """Return MAX Capsule vertices/triangles without tessellation guessing.

    Capsule uses ``floor(sides / 2)`` latitude rings on each hemispherical
    end and ``height_segments`` intervals between the two sphere centres.
    When Height Type is *Centers* the saved height is the straight centre
    distance; *Overall* includes both radii.
    """

    radius = max(abs(float(radius)), 1.0e-12)
    sides = max(3, int(sides))
    height_segments = max(1, int(height_segments))
    cap_segments = max(1, sides // 2)
    saved_height = max(0.0, abs(float(height)))
    centre_height = (
        saved_height if int(height_type) != 0
        else max(0.0, saved_height - 2.0 * radius)
    )
    vertices = [(0.0, 0.0, 0.0)]
    rings = []

    def append_ring(ring_radius, z_value):
        ring = []
        for side in range(sides):
            angle = 2.0 * math.pi * side / sides
            ring.append(len(vertices))
            vertices.append((
                ring_radius * math.cos(angle),
                ring_radius * math.sin(angle),
                z_value,
            ))
        rings.append(ring)

    for step in range(1, cap_segments + 1):
        angle = (math.pi * 0.5) * step / cap_segments
        append_ring(
            radius * math.sin(angle),
            radius * (1.0 - math.cos(angle)))
    for step in range(1, height_segments):
        append_ring(
            radius,
            radius + centre_height * step / height_segments)
    for step in range(cap_segments):
        angle = (math.pi * 0.5) * step / cap_segments
        append_ring(
            radius * math.cos(angle),
            radius + centre_height + radius * math.sin(angle))

    top_index = len(vertices)
    vertices.append((0.0, 0.0, centre_height + 2.0 * radius))
    faces = []
    first_ring = rings[0]
    for side in range(sides):
        next_side = (side + 1) % sides
        faces.append((0, first_ring[next_side], first_ring[side]))
    for lower, upper in zip(rings, rings[1:]):
        for side in range(sides):
            next_side = (side + 1) % sides
            faces.append((
                lower[side], lower[next_side], upper[next_side]))
            faces.append((
                lower[side], upper[next_side], upper[side]))
    last_ring = rings[-1]
    for side in range(sides):
        next_side = (side + 1) % sides
        faces.append((top_index, last_ring[side], last_ring[next_side]))
    return vertices, faces, centre_height + 2.0 * radius


def create_capsule(context, settings, node, capsule, mat, mtx):
    """Create MAX's Capsule extended primitive as an exact baked mesh."""

    name_chunk = node.get_first(0x0962)
    name = name_chunk.data if name_chunk is not None else "Capsule"
    filename, obtypes, search = settings
    references = get_references(capsule)
    parameters = references[0] if references else None
    if parameters is None:
        return []
    radius = get_param_float(parameters, 0, 0.0)
    height = get_param_float(parameters, 1, 0.0)
    smooth = get_param_bool(parameters, 2, True)
    sides = max(3, min(get_param_int(parameters, 3, 12), 512))
    height_segments = max(
        1, min(get_param_int(parameters, 4, 1), 512))
    generate_uv = get_param_bool(parameters, 5, True)
    slice_on = get_param_bool(parameters, 6, False)
    height_type = get_param_int(parameters, 9, 0)
    if (not math.isfinite(radius) or not math.isfinite(height) or
            abs(radius) <= 1.0e-12):
        return []
    vertices, faces, total_height = _max_capsule_geometry(
        radius, height, sides, height_segments, height_type)
    mesh = bpy.data.meshes.new(name + "_MAX_CAPSULE")
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    for polygon in mesh.polygons:
        polygon.use_smooth = bool(smooth)
    if generate_uv:
        _assign_max_radial_primitive_uv(mesh, radius, total_height)
    obj = bpy.data.objects.new(name, mesh)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    obj['max_conversion_backend'] = 'native-capsule-exact'
    obj['max_capsule_radius'] = float(radius)
    obj['max_capsule_height'] = float(height)
    obj['max_capsule_height_type'] = int(height_type)
    obj['max_capsule_sides'] = int(sides)
    obj['max_capsule_height_segments'] = int(height_segments)
    if slice_on:
        obj['max_partial_geometry'] = True
        obj['max_conversion_warnings'] = (
            'Capsule Slice On is not represented by the closed primitive')
    if 'MATERIAL' in obtypes:
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    return [obj]


def _max_chamfer_cylinder_geometry(radius, height, fillet, sides,
                                    height_segments, fillet_segments,
                                    cap_segments):
    """Return MAX ChamferCyl's ring topology and triangle faces."""

    radius = max(abs(float(radius)), 1.0e-12)
    height = max(abs(float(height)), 1.0e-12)
    fillet = max(0.0, min(abs(float(fillet)), radius, height * 0.5))
    sides = max(3, int(sides))
    height_segments = max(1, int(height_segments))
    fillet_segments = max(1, int(fillet_segments))
    cap_segments = max(1, int(cap_segments))
    inner_radius = max(0.0, radius - fillet)
    vertices = [(0.0, 0.0, 0.0)]
    rings = []

    def append_ring(ring_radius, z_value):
        ring = []
        for side in range(sides):
            angle = 2.0 * math.pi * side / sides
            ring.append(len(vertices))
            vertices.append((
                ring_radius * math.cos(angle),
                ring_radius * math.sin(angle),
                z_value,
            ))
        rings.append(ring)

    for step in range(1, cap_segments):
        append_ring(inner_radius * step / cap_segments, 0.0)
    for step in range(fillet_segments + 1):
        angle = (math.pi * 0.5) * step / fillet_segments
        append_ring(
            inner_radius + fillet * math.sin(angle),
            fillet * (1.0 - math.cos(angle)))
    for step in range(1, height_segments):
        append_ring(
            radius,
            fillet + (height - 2.0 * fillet) * step / height_segments)
    for step in range(fillet_segments, -1, -1):
        angle = (math.pi * 0.5) * step / fillet_segments
        append_ring(
            inner_radius + fillet * math.sin(angle),
            height - fillet + fillet * math.cos(angle))
    for step in range(cap_segments - 1, 0, -1):
        append_ring(inner_radius * step / cap_segments, height)

    top_index = len(vertices)
    vertices.append((0.0, 0.0, height))
    faces = []
    first_ring = rings[0]
    for side in range(sides):
        next_side = (side + 1) % sides
        faces.append((0, first_ring[next_side], first_ring[side]))
    for lower, upper in zip(rings, rings[1:]):
        for side in range(sides):
            next_side = (side + 1) % sides
            faces.append((
                lower[side], lower[next_side], upper[next_side]))
            faces.append((
                lower[side], upper[next_side], upper[side]))
    last_ring = rings[-1]
    for side in range(sides):
        next_side = (side + 1) % sides
        faces.append((top_index, last_ring[side], last_ring[next_side]))
    return vertices, faces


def create_chamfer_cylinder(context, settings, node, chamfer_cylinder,
                            mat, mtx):
    """Create MAX's ChamferCyl extended primitive as an exact baked mesh."""

    name_chunk = node.get_first(0x0962)
    name = name_chunk.data if name_chunk is not None else "ChamferCyl"
    filename, obtypes, search = settings
    references = get_references(chamfer_cylinder)
    parameters = references[0] if references else None
    if parameters is None:
        return []
    radius = get_param_float(parameters, 0, 0.0)
    height = get_param_float(parameters, 1, 0.0)
    fillet = get_param_float(parameters, 2, 0.0)
    height_segments = max(
        1, min(get_param_int(parameters, 3, 1), 512))
    fillet_segments = max(
        1, min(get_param_int(parameters, 4, 1), 512))
    sides = max(3, min(get_param_int(parameters, 5, 12), 1024))
    cap_segments = max(
        1, min(get_param_int(parameters, 6, 1), 512))
    smooth = get_param_bool(parameters, 7, True)
    slice_on = get_param_bool(parameters, 8, False)
    generate_uv = get_param_bool(parameters, 11, True)
    if (not math.isfinite(radius) or not math.isfinite(height) or
            abs(radius) <= 1.0e-12 or abs(height) <= 1.0e-12):
        return []
    vertices, faces = _max_chamfer_cylinder_geometry(
        radius, height, fillet, sides, height_segments,
        fillet_segments, cap_segments)
    mesh = bpy.data.meshes.new(name + "_MAX_CHAMFERCYL")
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    for polygon in mesh.polygons:
        polygon.use_smooth = bool(
            smooth and abs(float(polygon.normal.z)) < 0.9999)
    if generate_uv:
        _assign_max_radial_primitive_uv(mesh, radius, height)
    obj = bpy.data.objects.new(name, mesh)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    obj['max_conversion_backend'] = 'native-chamfer-cylinder-exact'
    obj['max_chamfer_cylinder_radius'] = float(radius)
    obj['max_chamfer_cylinder_height'] = float(height)
    obj['max_chamfer_cylinder_fillet'] = float(fillet)
    obj['max_chamfer_cylinder_sides'] = int(sides)
    if slice_on:
        obj['max_partial_geometry'] = True
        obj['max_conversion_warnings'] = (
            'ChamferCyl Slice On is not represented by the closed primitive')
    if 'MATERIAL' in obtypes:
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    return [obj]


def create_chamfer_box(context, settings, node, chamfer_box, mat, mtx):
    """Create MAX's ChamferBox extended primitive as a baked mesh.

    ChamferBox has no serialized display-mesh cache in many older files.  Its
    ParamBlock is nevertheless complete: length, width, height, fillet,
    length/width/height segments, fillet segments, smooth and map-coordinates
    live at indices 0..9.  Building the rounded box before applying the outer
    stack keeps UVW Map and FFD modifiers on the geometry they were authored
    against instead of dropping the whole scene node.
    """

    name_chunk = node.get_first(0x0962)
    name = name_chunk.data if name_chunk is not None else "ChamferBox"
    filename, obtypes, search = settings
    references = get_references(chamfer_box)
    parameters = references[0] if references else None
    if parameters is None:
        return []
    length = get_param_float(parameters, 0, 0.0)
    width = get_param_float(parameters, 1, 0.0)
    height = get_param_float(parameters, 2, 0.0)
    fillet = abs(get_param_float(parameters, 3, 0.0))
    length_segments = max(1, get_param_int(parameters, 4, 1))
    width_segments = max(1, get_param_int(parameters, 5, 1))
    height_segments = max(1, get_param_int(parameters, 6, 1))
    fillet_segments = max(1, min(get_param_int(parameters, 7, 1), 128))
    smooth = get_param_bool(parameters, 8, True)
    generate_uv = get_param_bool(parameters, 9, True)
    dimensions = (abs(float(width)), abs(float(length)), abs(float(height)))
    if (not all(math.isfinite(value) and value > 1.0e-12
                for value in dimensions)):
        return []
    fillet = min(
        fillet if math.isfinite(fillet) else 0.0,
        max(0.0, min(dimensions) * 0.5 - 0.005))

    mesh = bpy.data.meshes.new(name + "_MAX_CHAMFERBOX")
    try:
        if (length_segments, width_segments, height_segments) == (1, 1, 1):
            vertices, faces, side_face_start = _max_chamfer_box_geometry(
                width, length, height, fillet, fillet_segments)
            mesh.from_pydata(vertices, [], faces)
            side_face_end = len(faces) - side_face_start
            for polygon in mesh.polygons:
                polygon.use_smooth = bool(
                    smooth and side_face_start <= polygon.index < side_face_end)
        else:
            vertices, faces = _max_segmented_chamfer_box_geometry(
                width, length, height, fillet, width_segments,
                length_segments, height_segments, fillet_segments)
            mesh.from_pydata(vertices, [], faces)
            for polygon in mesh.polygons:
                polygon.use_smooth = bool(smooth and not any(
                    abs(float(polygon.normal[index])) > 0.9999
                    for index in range(3)))
    except (RuntimeError, TypeError, ValueError):
        bpy.data.meshes.remove(mesh)
        return []
    mesh.update(calc_edges=True, calc_edges_loose=False)
    if 'UV' in obtypes and generate_uv:
        _assign_chamfer_box_uv(mesh, width, length, height)
    obj = bpy.data.objects.new(name, mesh)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    obj['max_conversion_backend'] = 'native-chamfer-box'
    obj['max_chamfer_box_length'] = float(length)
    obj['max_chamfer_box_width'] = float(width)
    obj['max_chamfer_box_height'] = float(height)
    obj['max_chamfer_box_fillet'] = float(fillet)
    obj['max_chamfer_box_fillet_segments'] = int(fillet_segments)
    obj['max_chamfer_box_flat_segments'] = (
        int(length_segments), int(width_segments), int(height_segments))
    if 'MATERIAL' in obtypes:
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    return [obj]


def _max_order_sphere_geometry(radius, segments):
    """Return a full MAX Sphere in its stable TriObject component order.

    MAX uses ``segments`` longitude slots and ``segments / 2`` latitude
    intervals, with a single north pole, complete intermediate rings, then a
    single south pole.  Blender's primitive happens to have the same vertex
    count at its defaults, but its pole/ring order differs and therefore
    cannot receive serialized Edit Poly component selections.
    """

    radius = abs(float(radius))
    segments = max(4, int(segments))
    latitude_intervals = max(2, segments // 2)
    vertices = [(0.0, 0.0, radius)]
    for latitude in range(1, latitude_intervals):
        polar = math.pi * latitude / float(latitude_intervals)
        ring_radius = radius * math.sin(polar)
        z = radius * math.cos(polar)
        for longitude in range(segments):
            angle = math.pi * 0.5 + math.tau * longitude / float(segments)
            vertices.append((
                ring_radius * math.cos(angle),
                ring_radius * math.sin(angle),
                z,
            ))
    south = len(vertices)
    vertices.append((0.0, 0.0, -radius))

    faces = []
    first_ring = 1
    for longitude in range(segments):
        following = (longitude + 1) % segments
        faces.append((0, first_ring + longitude, first_ring + following))
    ring_count = latitude_intervals - 1
    for ring in range(ring_count - 1):
        current = 1 + ring * segments
        following_ring = current + segments
        for longitude in range(segments):
            following = (longitude + 1) % segments
            faces.append((
                current + longitude,
                following_ring + longitude,
                following_ring + following,
            ))
            faces.append((
                current + longitude,
                following_ring + following,
                current + following,
            ))
    last_ring = 1 + (ring_count - 1) * segments
    for longitude in range(segments):
        following = (longitude + 1) % segments
        faces.append((south, last_ring + following, last_ring + longitude))
    return vertices, faces, latitude_intervals


def _assign_max_sphere_uv(mesh, segments, latitude_intervals):
    """Assign a seam-safe latitude/longitude map to a MAX-order Sphere."""

    segments = int(segments)
    latitude_intervals = int(latitude_intervals)
    if segments < 4 or latitude_intervals < 2:
        return
    values = []
    # North-pole fan.
    v_ring = 1.0 - 1.0 / latitude_intervals
    for longitude in range(segments):
        left = longitude / float(segments)
        right = (longitude + 1) / float(segments)
        values.extend((
            (left + right) * 0.5, 1.0,
            left, v_ring,
            right, v_ring,
        ))
    # Two triangles for every intermediate ring cell.
    for latitude in range(1, latitude_intervals - 1):
        upper_v = 1.0 - latitude / float(latitude_intervals)
        lower_v = 1.0 - (latitude + 1) / float(latitude_intervals)
        for longitude in range(segments):
            left = longitude / float(segments)
            right = (longitude + 1) / float(segments)
            values.extend((
                left, upper_v, left, lower_v, right, lower_v,
                left, upper_v, right, lower_v, right, upper_v,
            ))
    # South-pole fan.
    v_ring = 1.0 / latitude_intervals
    for longitude in range(segments):
        left = longitude / float(segments)
        right = (longitude + 1) / float(segments)
        values.extend((
            (left + right) * 0.5, 0.0,
            right, v_ring,
            left, v_ring,
        ))
    layer = mesh.uv_layers.new(name="UVMap", do_init=False)
    if layer is not None and len(values) == len(mesh.loops) * 2:
        layer.data.foreach_set("uv", values)
        mesh.uv_layers.active = layer
        try:
            layer.active_render = True
        except AttributeError:
            pass


def create_sphere(context, settings, node, sphere, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    object_name = name.data if name is not None else "Sphere"
    filename, obtypes, search = settings
    references = get_references(sphere)
    if not references:
        obj = bpy.data.objects.new(object_name, None)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
        adjust_matrix(obj, mtx)
        return [obj]
    parablock = references[0]
    radius = get_param_float(parablock, 0, float("nan"))
    segments = max(4, min(get_param_int(parablock, 1, 32), 4096))
    smooth = get_param_bool(parablock, 2, True)
    hemisphere = get_param_float(parablock, 3, 0.0)
    generate_uv = get_param_bool(parablock, 6, True)
    if not math.isfinite(radius) or abs(radius) <= 1.0e-12:
        try:
            values = parablock.children
            if len(values) > 1 and len(values[1].data) > 11:
                radius = get_float(values[1].data, len(values[1].data) - 4)[0]
            else:
                value = values[2].get_first(0x100)
                if value is None:
                    value = values[3].get_first(0x100)
                radius = get_float(value.data)[0]
        except Exception:
            radius = UNPACK_BOX_DATA(parablock.children[1].data)[6]
    radius = abs(float(radius))

    # The complete sphere is deterministic and covers the common MAX base
    # consumed by Edit Poly.  Hemisphere Chop/Squash has a different cap
    # domain and remains on Blender's parametric fallback until decoded.
    if abs(float(hemisphere)) <= 1.0e-7:
        vertices, faces, latitude_intervals = (
            _max_order_sphere_geometry(radius, segments))
        mesh = bpy.data.meshes.new(object_name + "_MAX_NATIVE")
        mesh.from_pydata(vertices, (), faces)
        mesh.update(calc_edges=True, calc_edges_loose=False)
        if smooth:
            for polygon in mesh.polygons:
                polygon.use_smooth = True
        if "UV" in obtypes and generate_uv:
            _assign_max_sphere_uv(mesh, segments, latitude_intervals)
        obj = bpy.data.objects.new(object_name, mesh)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
        obj["max_parametric_sphere_order"] = 1
        obj["max_sphere_radius"] = radius
        obj["max_sphere_segments"] = segments
    else:
        bpy.ops.mesh.primitive_uv_sphere_add(
            segments=segments,
            ring_count=max(3, segments // 2),
            radius=radius)
        obj = context.selected_objects[0]
        obj.name = object_name
        obj["max_sphere_hemisphere_approximation"] = float(hemisphere)
    if "MATERIAL" in obtypes:
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_torus(context, settings, node, torus, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search = settings
    parablock = get_references(torus)[0]
    if len(parablock.children[1].data) > 11:
        values = parablock.children
        rd1 = get_float(values[1].data, len(values[1].data)-4)[0]
        rd2 = get_float(values[2].data, len(values[2].data)-4)[0]
    else:
        try:
            rd1 = get_float(parablock.children[2].get_first(0x100).data)[0]
            rd2 = get_float(parablock.children[3].get_first(0x100).data)[0]
        except:
            rd1 = UNPACK_BOX_DATA(parablock.children[1].data)[6]
            rd2 = UNPACK_BOX_DATA(parablock.children[2].data)[6]
    bpy.ops.mesh.primitive_torus_add(major_radius=rd1, minor_radius=rd2)
    obj = context.selected_objects[0]
    if name is not None:
        obj.name = name.data
    if ('MATERIAL' in obtypes):
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def _max_order_cylinder_geometry(radius, height, height_segments, sides,
                                 cap_ends=True, triangulate_caps=False,
                                 cap_segments=1):
    """Return MAX's stable Cylinder vertex and polygon component order.

    Blender's primitive operator interleaves the lower and upper rings.  MAX
    stores every complete Z ring contiguously and committed Edit Poly point
    tables address those exact slots.  Keeping this small builder independent
    of Blender operators also preserves intermediate height rings.
    """

    radius = abs(float(radius))
    height = float(height)
    height_segments = max(1, int(height_segments))
    sides = max(3, int(sides))
    cap_segments = max(1, int(cap_segments)) if cap_ends else 0

    # MAX stores a multi-segment cap as a centre followed by concentric
    # rings.  The lower rings run inside-out, the height rings continue from
    # the lower outer ring through the upper outer ring, and the upper cap
    # then runs outside-in before its centre.  Keeping that component order
    # is essential for Bend/Edit Poly stacks whose saved data addresses the
    # original Cylinder vertices.
    if cap_ends and cap_segments > 1:
        vertices = [(0.0, 0.0, 0.0)]
        ring_offsets = []

        def append_ring(ring_radius, z):
            ring_offsets.append(len(vertices))
            vertices.extend((
                ring_radius * math.cos(math.tau * side / sides),
                ring_radius * math.sin(math.tau * side / sides),
                z,
            ) for side in range(sides))

        for cap_ring in range(1, cap_segments + 1):
            append_ring(radius * cap_ring / cap_segments, 0.0)
        for height_ring in range(1, height_segments + 1):
            append_ring(
                radius, height * height_ring / height_segments)
        for cap_ring in range(cap_segments - 1, 0, -1):
            append_ring(
                radius * cap_ring / cap_segments, height)
        top_center = len(vertices)
        vertices.append((0.0, 0.0, height))

        faces = []
        first_ring = ring_offsets[0]
        for side in range(sides):
            following = (side + 1) % sides
            faces.append((0, first_ring + following, first_ring + side))
        for first, second in zip(ring_offsets, ring_offsets[1:]):
            for side in range(sides):
                following = (side + 1) % sides
                faces.append((
                    first + side,
                    first + following,
                    second + following,
                    second + side,
                ))
        last_ring = ring_offsets[-1]
        for side in range(sides):
            following = (side + 1) % sides
            faces.append((
                top_center, last_ring + side, last_ring + following))
        if height < 0.0:
            faces = [tuple(reversed(face)) for face in faces]
        return vertices, faces

    vertices = [
        (
            radius * math.cos(math.tau * side / sides),
            radius * math.sin(math.tau * side / sides),
            height * ring / height_segments,
        )
        for ring in range(height_segments + 1)
        for side in range(sides)
    ]
    faces = []
    polygon_cap_order = bool(cap_ends and not triangulate_caps)
    if polygon_cap_order:
        # Converted Editable Poly Cylinders retain MAX's face slots with the
        # lower cap first, followed by the side bank and the upper cap.  Saved
        # Edit Poly histories address caps as face 0 / last face.
        faces.append(tuple(reversed(range(sides))))
    for ring in range(height_segments):
        lower = ring * sides
        upper = lower + sides
        for side in range(sides):
            following = (side + 1) % sides
            faces.append((
                lower + side,
                lower + following,
                upper + following,
                upper + side,
            ))
    if cap_ends:
        top = height_segments * sides
        if triangulate_caps:
            # A raw MAX Cylinder is a TriMesh: each cap owns one centre
            # vertex and ``sides`` fan triangles.  Editable Poly histories
            # use the polygon-cap form below because their saved component
            # selections address the converted MNMesh domain instead.
            bottom_center = len(vertices)
            vertices.append((0.0, 0.0, 0.0))
            top_center = len(vertices)
            vertices.append((0.0, 0.0, height))
            for side in range(sides):
                following = (side + 1) % sides
                faces.append((bottom_center, following, side))
                faces.append((top_center, top + side, top + following))
        else:
            if not polygon_cap_order:
                faces.append(tuple(reversed(range(sides))))
            faces.append(tuple(top + side for side in range(sides)))
    if height < 0.0:
        faces = [tuple(reversed(face)) for face in faces]
    return vertices, faces


def _assign_max_cylinder_uv(mesh, radius, height, height_segments, sides,
                            cap_ends=True, cap_segments=1):
    """Create a seam-safe standard MAX Cylinder UV channel."""

    radius = max(abs(float(radius)), 1.0e-12)
    height_segments = max(1, int(height_segments))
    sides = max(3, int(sides))
    cap_segments = max(1, int(cap_segments)) if cap_ends else 0
    side_face_count = height_segments * sides
    multi_cap_prefix = cap_segments * sides if cap_segments > 1 else 0
    values = []
    for polygon in mesh.polygons:
        polygon_caps_first = (
            cap_segments <= 1 and cap_ends and
            len(mesh.polygons) == side_face_count + 2)
        is_side = (
            ((1 <= polygon.index <= side_face_count)
             if polygon_caps_first else polygon.index < side_face_count)
            if cap_segments <= 1 else
            multi_cap_prefix <= polygon.index <
            multi_cap_prefix + side_face_count
        )
        if is_side:
            side_index = (
                (polygon.index - 1 if polygon_caps_first else polygon.index)
                if cap_segments <= 1 else
                polygon.index - multi_cap_prefix)
            ring, side = divmod(side_index, sides)
            following_u = (side + 1) / float(sides)
            side_u = side / float(sides)
            lower_v = ring / float(height_segments)
            upper_v = (ring + 1) / float(height_segments)
            face_uvs = (
                (side_u, lower_v),
                (following_u, lower_v),
                (following_u, upper_v),
                (side_u, upper_v),
            )
        else:
            face_uvs = tuple(
                (
                    0.5 + mesh.vertices[index].co.x / (2.0 * radius),
                    0.5 + mesh.vertices[index].co.y / (2.0 * radius),
                )
                for index in polygon.vertices
            )
        values.extend(component for uv in face_uvs for component in uv)
    layer = mesh.uv_layers.new(name="UVMap", do_init=False)
    if layer is not None and len(values) == len(mesh.loops) * 2:
        layer.data.foreach_set("uv", values)
        mesh.uv_layers.active = layer
        try:
            layer.active_render = True
        except AttributeError:
            pass


def create_cylinder(context, settings, node, cylinder, mat, mtx, *,
                    preserve_edit_poly_order=False):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search = settings
    parablock = get_references(cylinder)
    sides = 32
    smooth = True
    cap_ends = True
    height_segments = 1
    cap_segments = 1
    slice_on = False
    generate_uv = True
    if parablock:
        parameters = parablock[0]
        # Current Cylinder PB2 indices: radius, height, height segments, cap
        # segments, sides, smooth, slice-on, slice-from, slice-to, gen-UV.
        # Reading only radius/height and accepting Blender's 32-side default
        # changes captured Boolean cutters (the user case is an 18-gon).
        rd = get_param_float(parameters, 0, float('nan'))
        hg = get_param_float(parameters, 1, float('nan'))
        if math.isfinite(rd) and math.isfinite(hg):
            sides = max(3, min(get_param_int(parameters, 4, 32), 4096))
            height_segments = max(
                1, min(get_param_int(parameters, 2, 1), 4096))
            cap_segments = max(
                0, min(get_param_int(parameters, 3, 1), 4096))
            smooth = get_param_bool(parameters, 5, True)
            slice_on = get_param_bool(parameters, 6, False)
            generate_uv = get_param_bool(parameters, 9, True)
            cap_ends = cap_segments > 0
        else:
            values = parameters.children
            if len(values) > 2 and len(values[1].data) > 11:
                rd = get_float(values[1].data, len(values[1].data)-4)[0]
                hg = get_float(values[2].data, len(values[2].data)-4)[0]
            else:
                try:
                    rd = get_float(values[2].get_first(0x100).data)[0]
                    hg = get_float(values[3].get_first(0x100).data)[0]
                except Exception:
                    rd = UNPACK_BOX_DATA(values[1].data)[6]
                    hg = UNPACK_BOX_DATA(values[2].data)[6]
        rad = abs(rd)
        height = float(hg)
        # Sliced cylinders still require a separate boundary builder.  Full
        # unsliced multi-ring caps use MAX's native centre/ring component
        # order in ``_max_order_cylinder_geometry``.
        exact_component_order = (
            not slice_on and
            math.isfinite(rad) and rad > 1.0e-12 and
            math.isfinite(height) and abs(height) > 1.0e-12)
        if exact_component_order:
            vertices, faces = _max_order_cylinder_geometry(
                rad, height, height_segments, sides, cap_ends=cap_ends,
                triangulate_caps=(
                    cap_ends and not preserve_edit_poly_order),
                cap_segments=cap_segments)
            mesh = bpy.data.meshes.new(
                (name.data if name is not None else "Cylinder") +
                "_MAX_NATIVE")
            mesh.from_pydata(vertices, (), faces)
            mesh.update(calc_edges=True, calc_edges_loose=False)
            if 'UV' in obtypes and generate_uv:
                _assign_max_cylinder_uv(
                    mesh, rad, height, height_segments, sides,
                    cap_ends=cap_ends, cap_segments=cap_segments)
            obj = bpy.data.objects.new(
                name.data if name is not None else "Cylinder", mesh)
            context.view_layer.active_layer_collection.collection.objects.link(
                obj)
            if preserve_edit_poly_order:
                obj['max_parametric_cylinder_order'] = 1
            obj['max_cylinder_radius'] = float(rad)
            obj['max_cylinder_height'] = float(height)
            obj['max_cylinder_height_segments'] = int(height_segments)
            obj['max_cylinder_sides'] = int(sides)
            obj['max_cylinder_cap_ends'] = bool(cap_ends)
            obj['max_cylinder_cap_segments'] = int(cap_segments)
        else:
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=sides,
                radius=rad,
                depth=abs(height),
                end_fill_type='NGON' if cap_ends else 'NOTHING')
            obj = context.selected_objects[0]
            obj.data.transform(mathutils.Matrix.Translation(
                (0.0, 0.0, height * 0.5)))
            obj.data.update()
        if smooth:
            side_face_count = height_segments * sides
            side_face_start = (
                cap_segments * sides
                if (exact_component_order and cap_ends and cap_segments > 1)
                else 0)
            for polygon in obj.data.polygons:
                # Keep planar caps flat while matching MAX's smooth side wall.
                polygon.use_smooth = (
                    side_face_start <= polygon.index <
                    side_face_start + side_face_count)
        if name is not None:
            obj.name = name.data
        if ('MATERIAL' in obtypes):
            adjust_material(filename, search, obj, mat)
    else:
        obj = bpy.data.objects.new(name.data, None)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def _max_tube_geometry(radius1, radius2, height, sides, height_segments,
                       cap_segments, *, slice_on=False, slice_from=0.0,
                       slice_to=0.0):
    """Build Tube in MAX's angle-major, cross-section-minor vertex order.

    Unlike Cylinder, Tube starts at +Y and winds clockwise. Keeping this
    component domain is essential for Edit Poly point/edge selections.
    """
    outer, inner = max(abs(radius1), abs(radius2)), min(abs(radius1), abs(radius2))
    sides, hs, cs = max(3, int(sides)), max(1, int(height_segments)), max(1, int(cap_segments))
    cross = ([(outer, height * i / hs, 2) for i in range(hs)] +
             [(outer + (inner - outer) * i / cs, height, 0) for i in range(cs)] +
             [(inner, height * (1 - i / hs), 3) for i in range(hs)] +
             [(inner + (outer - inner) * i / cs, 0.0, 1) for i in range(cs)])
    span = (slice_from - slice_to) % math.tau if slice_on else math.tau
    if span <= 1e-9:
        span = math.tau
    sliced = slice_on and span < math.tau - 1e-9
    start = slice_from if sliced else math.pi / 2
    count = sides + 1 if sliced else sides
    vertices = []
    for side in range(count):
        angle = start - span * side / sides
        vertices.extend((r * math.cos(angle), r * math.sin(angle), z)
                        for r, z, _material in cross)
    faces, materials, uv_faces = [], [], []
    width = len(cross)
    for side in range(sides):
        next_side = (side + 1) % count
        for edge, (_r, _z, material) in enumerate(cross):
            nxt = (edge + 1) % width
            face = (side * width + edge, side * width + nxt,
                    next_side * width + nxt, next_side * width + edge)
            if height < 0:
                face = tuple(reversed(face))
            faces.append(face)
            materials.append(material)
            uv = []
            for index in face:
                x, y, z = vertices[index]
                if material in {0, 1}:
                    uv.append((0.5 + x / (2 * outer) if outer else 0.5,
                               0.5 + y / (2 * outer) if outer else 0.5))
                else:
                    u = side / sides if index // width == side else (side + 1) / sides
                    uv.append((u, z / height if height else 0.0))
            uv_faces.append(uv)
    if sliced:
        # Close the radial cut surfaces using the same rectangular grid.
        for side, reverse in ((0, True), (sides, False)):
            ring = tuple(side * width + i for i in range(width))
            if reverse != (height < 0):
                ring = tuple(reversed(ring))
            faces.append(ring)
            materials.append(4)
            uv_faces.append([(vertices[i][0] / outer if outer else 0.0,
                              vertices[i][2] / height if height else 0.0) for i in ring])
    return vertices, faces, materials, uv_faces


def create_tube(context, settings, node, tube, mat, mtx):
    references = get_references(tube)
    if not references:
        return []
    # Shared decoder handles both old ParamBlock and current ParamBlock2.
    from .conversion_backend import NativeGeometryBackend
    params = NativeGeometryBackend._decode_param_block(references[0])
    pf, pi = NativeGeometryBackend._float, NativeGeometryBackend._int
    radius1, radius2, height = (pf(params, i, 0.0) for i in range(3))
    if not all(math.isfinite(v) for v in (radius1, radius2, height)):
        raise ValueError('Tube contains non-finite dimensions')
    sides = max(3, min(pi(params, 3, 18), 4096))
    hs, cs = (max(1, min(pi(params, i, 1), 4096)) for i in (4, 5))
    if sides * (hs + cs) > 2000000:
        raise ValueError('Tube tessellation exceeds the safe vertex limit')
    vertices, faces, materials, uvs = _max_tube_geometry(
        radius1, radius2, height, sides, hs, cs,
        slice_on=bool(pi(params, 7, 0)),
        slice_from=pf(params, 8, 0.0), slice_to=pf(params, 9, 0.0))
    name = get_node_name(node)
    mesh = bpy.data.meshes.new(name + '_MAX_TUBE')
    mesh.from_pydata(vertices, (), faces)
    mesh.update()
    for polygon, material in zip(mesh.polygons, materials):
        polygon.material_index = material
        polygon.use_smooth = bool(pi(params, 6, 1)) and material in {2, 3}
    if 'UV' in settings[1] and pi(params, 10, 1):
        layer = mesh.uv_layers.new(name='UVMap')
        for polygon, coords in zip(mesh.polygons, uvs):
            for loop, uv in zip(polygon.loop_indices, coords):
                layer.data[loop].uv = uv
    obj = bpy.data.objects.new(name, mesh)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    obj['max_parametric_tube_order'] = 1
    if 'MATERIAL' in settings[1]:
        adjust_material(settings[0], settings[2], obj, mat)
    adjust_matrix(obj, mtx)
    return [obj]


def create_cone(context, settings, node, cone, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search = settings
    parablock = get_references(cone)[0]
    if len(parablock.children[1].data) > 11:
        values = parablock.children
        rd1 = get_float(values[1].data, len(values[1].data)-4)[0]
        rd2 = get_float(values[2].data, len(values[2].data)-4)[0]
        hgt = get_float(values[3].data, len(values[3].data)-4)[0]
    else:
        try:
            rd1 = get_float(parablock.children[2].get_first(0x100).data)[0]
            rd2 = get_float(parablock.children[3].get_first(0x100).data)[0]
            hgt = get_float(parablock.children[4].get_first(0x100).data)[0] 
        except:
            rd1 = UNPACK_BOX_DATA(parablock.children[1].data)[6]
            rd2 = UNPACK_BOX_DATA(parablock.children[2].data)[6]
            hgt = UNPACK_BOX_DATA(parablock.children[3].data)[6]
    height = -hgt if (hgt < 0) else hgt
    bpy.ops.mesh.primitive_cone_add(radius1=rd1, radius2=rd2, depth=height)
    obj = context.selected_objects[0]
    if name is not None:
        obj.name = name.data
    if ('MATERIAL' in obtypes):
        adjust_material(filename, search, obj, mat)
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_skipable(context, node, skip):
    name = node.get_first(0x0962)
    if name is not None:
        name = name.data
        print("\tskipping %s '%s'... " % (skip, name))
    return []


def create_mesh(context, settings, node, msh, mat, mtx):
    created = []
    uid = get_guid(msh)
    if msh is not None:
        object_list.clear()
        # Target/Physical cameras may be saved inside a DerivedObject wrapper
        # even though that wrapper has no geometric modifier result.  Testing
        # the wrapper class directly sent those cameras through ``create_shell``
        # and silently dropped them.  Only unwrap non-geometry scene objects
        # here; derived meshes must keep the complete modifier-stack path.
        scene_object = msh
        scene_uid = uid
        if uid in {0x2032, 0x2033}:
            _modifiers, derived_base = flatten_derived_object(msh)
            derived_uid = get_guid(derived_base)
            if derived_uid in CAMERA_CLASSES or derived_uid == CAMERA_TARGET:
                scene_object = derived_base
                scene_uid = derived_uid
        if (scene_uid in CAMERA_CLASSES and 'CAMERA' in settings[1]):
            created = [create_camera(context, node, scene_object, mtx)]
        elif (scene_uid == CAMERA_TARGET and
              ({'CAMERA', 'LIGHT', 'EMPTY'} & set(settings[1]))):
            created = [create_camera_target(context, node)]
        elif (uid == 0x2013 and 'EMPTY' in settings[1]):
            created = [create_constraint_target(context, node)]
        elif (uid in STANDARD_LIGHTS and 'LIGHT' in settings[1]):
            light_object = create_standard_light(context, node, msh)
            created = [light_object] if light_object is not None else []
        elif (uid in RENDERER_LIGHTS and 'LIGHT' in settings[1]):
            light_object = create_renderer_light(
                context, settings, node, msh)
            created = [light_object] if light_object is not None else []
        elif (uid in {POLY_MESH, EDIT_POLY}):
            created = create_editable_poly(context, settings, node, msh, mat)
        elif msh.get_first(0x08FE) and (uid in {0x10, 0x11, 0x12, 0x16, 0x19, EDIT_MESH}):
            created = create_editable_mesh(context, settings, node, msh, mat)
        elif (uid in {0x10, 0x14, 0x19} and 'PRIMITIVE' in settings[1]):
            created = create_box(context, settings, node, msh, mat, mtx)
        elif (uid == CHAMFER_BOX and 'PRIMITIVE' in settings[1]):
            created = create_chamfer_box(
                context, settings, node, msh, mat, mtx)
        elif (uid == CHAMFER_CYLINDER and 'PRIMITIVE' in settings[1]):
            created = create_chamfer_cylinder(
                context, settings, node, msh, mat, mtx)
        elif (uid == CAPSULE and 'PRIMITIVE' in settings[1]):
            created = create_capsule(
                context, settings, node, msh, mat, mtx)
        elif (uid == 0x011 and 'PRIMITIVE' in settings[1]):
            created = create_sphere(context, settings, node, msh, mat, mtx)
        elif (uid == 0x012 and 'PRIMITIVE' in settings[1]):
            created = create_cylinder(context, settings, node, msh, mat, mtx)
        elif (uid == 0x020 and 'PRIMITIVE' in settings[1]):
            created = create_torus(context, settings, node, msh, mat, mtx)
        elif (uid == TUBE and 'PRIMITIVE' in settings[1]):
            created = create_tube(context, settings, node, msh, mat, mtx)
        elif (uid == CONE and 'PRIMITIVE' in settings[1]):
            created = create_cone(context, settings, node, msh, mat, mtx)
        elif (uid == PLANE and 'PRIMITIVE' in settings[1]):
            created = create_plane(context, settings, node, msh, mat, mtx)
        elif (uid in {0x2032, 0x2033}):
            created = create_shell(context, settings, node, msh, mat, mtx)
        elif (uid in {
                0x1040, 0x1065, 0x1097, 0x1999, 0x1996, 0x1993,
                0x10B0, 0x0A}):
            from .conversion_backend import convert_shape
            created, report = convert_shape(context, sys.modules[__name__], node, msh)
            filename, obtypes, search = settings
            for obj in created:
                if 'MATERIAL' in obtypes:
                    adjust_material(filename, search, obj, mat)
        elif (uid == C_SCATTER):
            created = [create_unsupported_geometry(context, node, msh)]
        elif (uid == DUMMY and
              ('EMPTY' in settings[1] or 'group' in get_node_name(node).casefold())):
            created = [create_dummy_object(context, node, uid)]
        elif (uid == BIPED_OBJ and 'ARMATURE' in settings[1]):
            created = [create_dummy_object(context, node, uid)]
        elif uid in {BOOLEAN, LEGACY_BOOLEAN}:
            if uid == LEGACY_BOOLEAN:
                descriptors, warning = _legacy_boolean_operand_descriptors(msh)
                created = create_boolean3(
                    context, settings, node, msh, mat,
                    descriptors=descriptors, warning=warning,
                    source_label='Boolean')
            else:
                created = create_boolean3(context, settings, node, msh, mat)
        else:
            skip = SKIPPABLE.get(uid)
            if (skip is not None):
                created = create_skipable(context, node, skip)
    return created, uid


def _is_ffd3_modifier(modifier):
    try:
        node_group = modifier.node_group
        return (
            modifier.type == 'NODES' and node_group is not None
            and bool(node_group.get('max_ffd_3x3x3', False)))
    except (AttributeError, ReferenceError, TypeError, ValueError):
        return False


def _ffd3_modifier_helper(modifier):
    """Return the generated control cage for one live Bernstein modifier."""

    try:
        if not _is_ffd3_modifier(modifier):
            return None
        owner = modifier.id_data
        modifier_name = str(modifier.name)
    except (AttributeError, ReferenceError, TypeError, ValueError):
        return None
    for helper in getattr(owner, 'children', ()):
        try:
            if (helper.get('max_helper_type') == 'FFD 3x3x3'
                    and helper.get('max_ffd_modifier_name') == modifier_name):
                return helper
        except (AttributeError, ReferenceError, TypeError, ValueError):
            continue
    return None


def _ffd3_socket_identifier(modifier, socket_name):
    try:
        items = modifier.node_group.interface.items_tree
    except (AttributeError, ReferenceError):
        return ''
    for item in items:
        try:
            if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                    and item.name == socket_name):
                return str(item.identifier or '')
        except (AttributeError, ReferenceError, TypeError, ValueError):
            continue
    return ''


def _set_ffd3_modifier_basis(modifier, basis):
    """Update the position-to-parameter mapping of a live MAX FFD 3x3x3."""

    try:
        inverse = basis.inverted()
    except (AttributeError, ValueError):
        return False
    complete = True
    for axis_index, axis in enumerate('xyz'):
        vector_identifier = _ffd3_socket_identifier(
            modifier, 'Parameter ' + axis.upper())
        offset_identifier = _ffd3_socket_identifier(
            modifier, 'Offset ' + axis.upper())
        complete = (
            bool(vector_identifier)
            and _set_geometry_nodes_input(
                modifier, vector_identifier,
                tuple(inverse[axis_index][:3]))
            and bool(offset_identifier)
            and _set_geometry_nodes_input(
                modifier, offset_identifier,
                float(inverse[axis_index][3] + 0.5))
            and complete)
    return complete


def _bake_object_offset_into_modifier_helpers(obj, matrix):
    """Keep object-space modifier helpers aligned with baked mesh data.

    MAX stores an Object Offset/Pivot separately from the node transform. The
    importer bakes that affine matrix into Mesh data after rebuilding the
    modifier stack. Helpers created by that stack must receive the identical
    matrix or a Lattice/FFD continues to act at the pre-pivot position and
    scale.
    """

    for modifier in getattr(obj, 'modifiers', ()):
        modifier_type = getattr(modifier, 'type', '')
        if modifier_type == 'LATTICE':
            helper = getattr(modifier, 'object', None)
        elif (modifier_type == 'MIRROR' and
              getattr(modifier, 'name', '') == 'MAX Symmetry'):
            helper = getattr(modifier, 'mirror_object', None)
        else:
            helper = _ffd3_modifier_helper(modifier)
        if helper is None or getattr(helper, 'parent', None) is not obj:
            continue
        try:
            helper_type = str(helper.get('max_helper_type', ''))
            already_baked = bool(helper.get(
                'io_scene_max_object_offset_baked', False))
        except (AttributeError, ReferenceError, TypeError, ValueError):
            continue
        if (not (helper_type.startswith('FFD ') or
                 helper_type == 'Symmetry') or already_baked):
            continue
        try:
            helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
            helper.matrix_basis = matrix @ helper.matrix_basis
            if modifier_type == 'NODES' and not _set_ffd3_modifier_basis(
                    modifier, helper.matrix_basis):
                print('\tFFD3ObjectOffsetWarning: mapping inputs were not set')
            helper['io_scene_max_object_offset_baked'] = True
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass

    # Boolean3/captured Boolean helpers are object-local operands just like an
    # FFD cage.  If MAX's Object Offset is baked into the owner mesh, apply it
    # to those hidden operands as well or the cut/union happens at the old
    # pivot position.
    for helper in tuple(getattr(obj, 'children', ())):
        try:
            if helper.get('max_conversion_backend') not in {
                    'boolean3-operand', 'captured-boolean-operand'}:
                continue
            if bool(helper.get('io_scene_max_object_offset_baked', False)):
                continue
            helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
            helper.matrix_basis = matrix @ helper.matrix_basis
            helper['io_scene_max_object_offset_baked'] = True
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue


def _object_offset_matrix_for_baked_units(obj, matrix):
    """Express a MAX Object Offset in the mesh's current unit domain.

    Modifier reconstruction can bake the scene-unit factor into mesh data
    before :func:`create_object` applies the node's Object Offset/Pivot.  The
    offset is still serialized in the original MAX local units, so applying
    it directly to already-normalized data leaves its translation unscaled.
    The later Object-scale compensation then magnifies that translation by
    ``1 / unit_scale`` (100x in a centimetre scene).

    Conjugating by the uniform unit scale preserves the offset's rotation and
    scale while converting its translation into the normalized mesh domain.
    """

    unit_scale = _baked_local_unit_scale(obj)
    if (unit_scale <= 0.0 or abs(unit_scale - 1.0) <= 1.0e-12):
        return matrix
    try:
        to_blender_units = mathutils.Matrix.Scale(unit_scale, 4)
        to_max_units = mathutils.Matrix.Scale(1.0 / unit_scale, 4)
        return to_blender_units @ matrix @ to_max_units
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, ZeroDivisionError):
        return matrix


def _clone_object_space_modifier_helpers(source, target):
    """Give a reused MAX instance its own positioned FFD helper object.

    Blender copies a Lattice modifier but keeps its Object pointer. Sharing
    that pointer makes every imported instance deform against the first
    instance's world-space cage. Share the lattice data, as the MAX instance
    does, while cloning the transformable helper Object for each owner.
    """

    for source_modifier, target_modifier in zip(
            getattr(source, 'modifiers', ()),
            getattr(target, 'modifiers', ())):
        source_type = getattr(source_modifier, 'type', '')
        target_type = getattr(target_modifier, 'type', '')
        is_lattice = source_type == target_type == 'LATTICE'
        is_ffd3 = (
            source_type == target_type == 'NODES'
            and _is_ffd3_modifier(source_modifier)
            and _is_ffd3_modifier(target_modifier))
        is_symmetry = (
            source_type == target_type == 'MIRROR' and
            getattr(source_modifier, 'name', '') == 'MAX Symmetry' and
            getattr(target_modifier, 'name', '') == 'MAX Symmetry')
        if not is_lattice and not is_ffd3 and not is_symmetry:
            continue
        if is_lattice:
            source_helper = getattr(source_modifier, 'object', None)
        elif is_symmetry:
            source_helper = getattr(source_modifier, 'mirror_object', None)
        else:
            source_helper = _ffd3_modifier_helper(source_modifier)
        if (source_helper is None or
                getattr(source_helper, 'parent', None) is not source):
            continue
        try:
            helper_type = str(source_helper.get('max_helper_type', ''))
        except (AttributeError, ReferenceError, TypeError, ValueError):
            continue
        if not (helper_type.startswith('FFD ') or
                helper_type == 'Symmetry'):
            continue
        try:
            relative_basis = source_helper.matrix_basis.copy()
            helper = source_helper.copy()
            helper.data = source_helper.data
            helper.name = '%s_%s' % (target.name, helper_type.replace(' ', '_'))
            collections = tuple(source_helper.users_collection)
            if collections:
                for collection in collections:
                    collection.objects.link(helper)
            else:
                bpy.context.scene.collection.objects.link(helper)
            helper.parent = target
            helper.matrix_parent_inverse = mathutils.Matrix.Identity(4)
            helper.matrix_basis = relative_basis
            if is_lattice:
                target_modifier.object = helper
            elif is_symmetry:
                target_modifier.mirror_object = helper
            else:
                helper['max_ffd_modifier_name'] = target_modifier.name
                target['max_ffd_helper'] = helper.name
                cage_identifier = _ffd3_socket_identifier(
                    target_modifier, 'Cage')
                if not cage_identifier or not _set_geometry_nodes_input(
                        target_modifier, cage_identifier, helper):
                    raise RuntimeError('could not bind cloned FFD 3x3x3 cage')
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue


def create_object(context, settings, node, transform):
    parent = get_node_parent(node)
    prs, msh, mat, lyr = get_matrix_mesh_material(node)
    instance_record = geometry_instance_cache.get(id(msh))
    pivot_chunks = tuple(
        getattr(node.get_first(chunk_type), 'data', None)
        for chunk_type in (0x96A, 0x96B, 0x96C))
    pivot_signature = repr(pivot_chunks)
    reused_instance = bool(
        instance_record and
        instance_record.get('pivot_signature') == pivot_signature and
        instance_record.get('material_identity') == id(mat) and
        instance_record.get('objects') and
        all(getattr(obj, 'type', None) in {'MESH', 'CURVE'}
            for obj in instance_record['objects']))
    if reused_instance:
        created = []
        for index, source in enumerate(instance_record['objects']):
            obj = source.copy()
            obj.data = source.data
            obj.name = (
                get_node_name(node) if len(instance_record['objects']) == 1
                else '%s.%03d' % (get_node_name(node), index + 1))
            context.view_layer.active_layer_collection.collection.objects.link(
                obj)
            proxy = None
            if _source_has_shared_object_stack(source):
                proxy = _create_shared_instance_proxy(obj, source)
            if proxy is None:
                _clone_object_space_modifier_helpers(source, obj)
            else:
                instance_record.setdefault('proxies', []).append({
                    'source': source,
                    'target': obj,
                })
            obj['max_clone_type'] = 'INSTANCE'
            obj['max_clone_source'] = instance_record['node_name']
            created.append(obj)
        uid = get_guid(msh)
    else:
        created, uid = create_mesh(context, settings, node, msh, mat, prs)
    created = [idx for ob, idx in enumerate(created) if idx not in created[:ob]]
    for obj in created:
        if (transform and not reused_instance and
                obj.type in {'MESH', 'CURVE'}):
            nodeloca = node.get_first(0x96A)
            noderota = node.get_first(0x96B)
            nodesize = node.get_first(0x96C)
            pivot = mathutils.Vector(nodeloca.data[:3] if nodeloca else (0.0, 0.0, 0.0))
            angle = get_max_quaternion(noderota.data if noderota else None)
            scale, scale_axis = get_scale_value_data(nodesize.data if nodesize else None)
            p_mtx = compose_transform(pivot, angle, scale, scale_axis)
            p_mtx = _object_offset_matrix_for_baked_units(obj, p_mtx)
            obj.data.transform(p_mtx)
            _bake_object_offset_into_modifier_helpers(obj, p_mtx)
    if (not reused_instance and created and
            all(getattr(obj, 'type', None) in {'MESH', 'CURVE'}
                for obj in created)):
        geometry_instance_cache[id(msh)] = {
            'objects': list(created),
            'node_name': get_node_name(node),
            'pivot_signature': pivot_signature,
            'material_identity': id(mat),
            'proxies': [],
        }

    if msh is not None and created:
        modifiers, base = flatten_derived_object(msh)
        base_key = id(base) if base is not None else id(msh)
        source = geometry_reference_cache.get(base_key)
        if source is None:
            geometry_reference_cache[base_key] = {
                'geometry_identity': id(msh),
                'node_name': get_node_name(node),
            }
            for obj in created:
                if obj.type in {'MESH', 'CURVE'}:
                    obj['max_clone_type'] = obj.get(
                        'max_clone_type', 'SOURCE')
        else:
            clone_type = (
                'INSTANCE' if source['geometry_identity'] == id(msh)
                else 'REFERENCE')
            for obj in created:
                if obj.type in {'MESH', 'CURVE'}:
                    obj['max_clone_type'] = clone_type
                    obj['max_clone_source'] = source['node_name']
    apply_node_visibility(node, lyr, created)
    _register_scene_constraints(node, prs, created)
    # MAX permits duplicate display names.  SceneChunk identity is stable for
    # the lifetime of this import, unlike ``nodename`` which caused later
    # duplicates to overwrite earlier objects and leave them without the
    # scene-unit/world transform pass.
    matrix_dict[node] = create_matrix(prs)
    parent_dict[node] = parent
    return node, created


def _synchronize_shared_instance_metadata():
    """Mirror completed stack diagnostics onto lightweight instance proxies."""

    protected = {
        'max_clone_type', 'max_clone_source',
        'max_shared_instance_proxy', 'max_shared_instance_source',
        'max_shared_instance_stack',
    }
    for record in geometry_instance_cache.values():
        proxies = tuple(record.get('proxies', ()))
        if not proxies:
            continue
        source_counts = Counter(
            id(binding.get('source')) for binding in proxies
            if binding.get('source') is not None)
        for binding in proxies:
            source = binding.get('source')
            target = binding.get('target')
            if source is None or target is None:
                continue
            try:
                for key in source.keys():
                    if not str(key).startswith('max_') or key in protected:
                        continue
                    target[key] = source[key]
                target['max_clone_type'] = 'INSTANCE'
                target['max_clone_source'] = record.get('node_name', source.name)
                target['max_shared_instance_proxy'] = True
                target['max_shared_instance_source'] = source.name
                target['max_shared_instance_stack'] = 'LINKED_EVALUATED_SOURCE'
                target['max_smoothing_source'] = 'SHARED_INSTANCE_SOURCE'
                source['max_shared_instance_source_object'] = True
                source['max_shared_instance_users'] = int(
                    source_counts.get(id(source), 0) + 1)
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                continue


def _evaluated_topology_signature(obj):
    """Return a small evaluated-mesh signature without owning a temp mesh."""

    try:
        evaluated = obj.evaluated_get(
            bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.data
        return (
            len(mesh.vertices),
            sum(max(0, len(polygon.vertices) - 2)
                for polygon in mesh.polygons),
        )
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return None


def _reconcile_shared_path_boolean_bind_space(context):
    """Recover the bind-owner space of an instanced PathDeform/Boolean stack.

    MAX instances share one object pipeline.  PathDeform2 keeps the node
    transform that was active when its external spline was bound, while the
    scene nodes remain peers rather than exposing a persistent "source"
    object.  Choosing the first serialized peer as Blender's evaluated source
    is normally harmless, but it can shift a captured Boolean operand away
    from the deformed mesh when another peer supplied that bind space.

    Only handle the unambiguous failure: the current peer makes every captured
    Difference/Intersect Boolean a topology no-op, while exactly one other
    shared peer makes it effective.  This avoids guessing for ordinary Path
    Deform stacks, intentional no-op cutters, unions, or already valid scenes.
    """

    for record in geometry_instance_cache.values():
        proxies = tuple(record.get('proxies', ()))
        if not proxies:
            continue
        sources = []
        for binding in proxies:
            source = binding.get('source')
            if source is not None and source not in sources:
                sources.append(source)
        for source in sources:
            candidates = [source]
            for binding in proxies:
                if binding.get('source') is not source:
                    continue
                target = binding.get('target')
                if target is not None and target not in candidates:
                    candidates.append(target)
            if len(candidates) < 2:
                continue

            path_helpers = [
                obj for obj in bpy.data.objects
                if (getattr(obj, 'parent', None) is source and
                    obj.get('max_helper_type') == 'Path Deform')
            ]
            captured = [
                obj for obj in bpy.data.objects
                if (getattr(obj, 'parent', None) is source and
                    obj.get('max_conversion_backend') ==
                    'captured-boolean-operand' and
                    str(obj.get('max_boolean_operation', '')).upper() in
                    {'DIFFERENCE', 'INTERSECT'})
            ]
            if len(path_helpers) != 1 or not captured:
                continue
            helper = path_helpers[0]
            spline = bpy.data.objects.get(str(
                helper.get('max_path_deform_source', '')))
            if spline is None:
                continue

            modifiers = list(getattr(source, 'modifiers', ()))
            boolean_indices = [
                index for index, modifier in enumerate(modifiers)
                if (getattr(modifier, 'type', '') == 'BOOLEAN' or
                    str(getattr(modifier, 'name', '')).startswith(
                        'MAX Boolean '))
            ]
            if not boolean_indices:
                continue
            first_boolean = min(boolean_indices)
            original_states = [
                bool(getattr(modifier, 'show_viewport', True))
                for modifier in modifiers]
            original_basis = helper.matrix_basis.copy()
            results = []
            try:
                for candidate in candidates:
                    helper.matrix_basis = (
                        candidate.matrix_world.inverted_safe() @
                        spline.matrix_world)
                    for index, modifier in enumerate(modifiers):
                        modifier.show_viewport = (
                            original_states[index]
                            if index < first_boolean else False)
                    context.view_layer.update()
                    before = _evaluated_topology_signature(source)
                    for index in boolean_indices:
                        modifiers[index].show_viewport = original_states[index]
                    context.view_layer.update()
                    after = _evaluated_topology_signature(source)
                    if before is None or after is None:
                        results = []
                        break
                    effect = sum(abs(left - right)
                                 for left, right in zip(before, after))
                    results.append((effect, candidate, helper.matrix_basis.copy()))
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError, ZeroDivisionError):
                results = []
            finally:
                for modifier, state in zip(modifiers, original_states):
                    try:
                        modifier.show_viewport = state
                    except (AttributeError, ReferenceError, RuntimeError):
                        pass

            chosen = None
            if results and results[0][0] == 0:
                effective = [result for result in results[1:]
                             if result[0] > 0]
                if effective:
                    best_effect = max(result[0] for result in effective)
                    best = [result for result in effective
                            if result[0] == best_effect]
                    if len(best) == 1:
                        chosen = best[0]
            if chosen is None:
                helper.matrix_basis = original_basis
            else:
                _effect, candidate, basis = chosen
                helper.matrix_basis = basis
                helper['max_path_deform_bind_owner'] = candidate.name
                source['max_path_deform_bind_owner'] = candidate.name
                source['max_path_deform_bind_space_recovered'] = True
            try:
                context.view_layer.update()
            except (AttributeError, ReferenceError, RuntimeError):
                pass


def get_world_matrix(node, world_matrices, resolving=None):
    """Resolve a node's local PRS matrix through its complete Max hierarchy."""
    if node in world_matrices:
        return world_matrices[node]

    if resolving is None:
        resolving = set()
    local_matrix = matrix_dict.get(node, mathutils.Matrix.Identity(4))
    parent_node = parent_dict.get(node)
    if (parent_node is not None and parent_node is not node and
            parent_node in matrix_dict and parent_node not in resolving):
        parent_matrix = get_world_matrix(
            parent_node, world_matrices, resolving | {node})
        local_matrix = parent_matrix @ local_matrix

    world_matrices[node] = local_matrix
    return local_matrix


def create_group_collections(context, objects):
    """Expose MAX Group dummy hierarchies as Blender Outliner collections."""
    group_nodes = {
        node for node, created in objects.items()
        if (created and created[0].type == 'EMPTY' and
            is_group_head_node(node))
    }
    if not group_nodes:
        return

    root = context.view_layer.active_layer_collection.collection
    collections = {
        node: bpy.data.collections.new(get_node_name(node))
        for node in group_nodes
    }
    for node, collection in collections.items():
        parent_node = parent_dict.get(node)
        parent_collection = collections.get(parent_node, root)
        parent_collection.children.link(collection)

        # A Blender object should have one structural collection owner.  The
        # previous root + group links made one MAX node appear two or three
        # times in the Outliner.  Nested group heads live in their own child
        # collection, while ordinary direct members live in this collection.
        members = list(objects.get(node, []))
        for child_node, created in objects.items():
            if (parent_dict.get(child_node) is node and
                    child_node not in group_nodes and
                    is_group_member_node(child_node)):
                members.extend(created)
        seen = set()
        for obj in members:
            if obj is None or id(obj) in seen:
                continue
            seen.add(id(obj))
            if collection.objects.get(obj.name) is None:
                collection.objects.link(obj)
            if (root is not collection and
                    root.objects.get(obj.name) is obj):
                root.objects.unlink(obj)


def _scene_node_source(chunk):
    """Return compact source geometry metadata for import diagnostics."""
    try:
        _, mesh, _, _ = get_matrix_mesh_material(chunk)
    except Exception:
        return None
    if mesh is None:
        return None
    result = {
        'class': get_cls_name(mesh).strip("'"),
        'guid': '0x%016X' % get_guid(mesh),
    }
    if get_guid(mesh) in {0x2032, 0x2033}:
        _, base = flatten_derived_object(mesh)
        if base is not None:
            result['base_class'] = get_cls_name(base).strip("'")
            result['base_guid'] = '0x%016X' % get_guid(base)
    return result


def _object_conversion_diagnostics(objects):
    ignored = []
    approximated = []
    warnings = []
    for obj in objects:
        ignored.extend(filter(None, str(obj.get(
            'max_ignored_modifiers', '')).split(', ')))
        approximated.extend(filter(None, str(obj.get(
            'max_approximated_modifiers', '')).split(', ')))
        warning = obj.get('max_conversion_warnings')
        if warning:
            warnings.extend(filter(None, str(warning).split(' | ')))
    return {
        'ignored': list(dict.fromkeys(ignored)),
        'approximated': list(dict.fromkeys(approximated)),
        'warnings': list(dict.fromkeys(warnings)),
    }


def _append_modifier_diagnostic(obj, key, value, separator=', '):
    try:
        previous = [
            item for item in str(obj.get(key, '')).split(separator) if item
        ]
        obj[key] = separator.join(dict.fromkeys(previous + [str(value)]))
    except (AttributeError, ReferenceError, TypeError, ValueError):
        pass


def _baked_local_unit_scale(obj):
    """Return the source-unit scale already baked into an object's mesh."""

    try:
        scale = float(obj.get('io_scene_max_local_unit_scale', 0.0))
    except (AttributeError, ReferenceError, TypeError, ValueError,
            OverflowError):
        return 0.0
    if not math.isfinite(scale) or scale <= 0.0:
        return 0.0
    return scale


def _compensate_baked_local_unit_scale(obj, previous_scale=0.0):
    """Remove a newly baked mesh-unit scale from the object matrix once.

    Most modifier stacks are normalized before :func:`make_scene` assigns the
    final world matrix.  A live Boolean can defer its outer stack until every
    operand exists, however, and that resume happens after the matrix pass.
    If an outer Array, Displace, Chamfer, Shell, Push, or Symmetry stage then
    bakes MAX units into mesh data, compensate the object matrix immediately
    so geometry and metric modifier values remain in Blender metres.
    """

    scale = _baked_local_unit_scale(obj)
    if (scale <= 0.0 or abs(scale - 1.0) <= 1.0e-12 or
            (previous_scale > 0.0 and math.isclose(
                scale, previous_scale, rel_tol=0.0, abs_tol=1.0e-12))):
        return False
    try:
        obj.matrix_world = (
            obj.matrix_world @ mathutils.Matrix.Scale(1.0 / scale, 4))
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, ZeroDivisionError):
        return False
    return True


def _mesh_modifiers_commute_with_affine(obj):
    """Return whether a local affine bake preserves the evaluated surface.

    Subdivision and the two importer-owned shading node groups operate only
    on mesh-local topology/positions, so applying MAX's missing affine basis
    to the cage before them is mathematically equivalent to applying it to
    their result.  Deformers, Booleans and arbitrary user node groups are not
    assumed safe.
    """

    try:
        modifiers = tuple(obj.modifiers)
    except (AttributeError, ReferenceError, TypeError):
        return False
    for modifier in modifiers:
        try:
            if not modifier.show_viewport:
                continue
            if modifier.type == 'SUBSURF':
                continue
            if modifier.type != 'NODES':
                return False
            group = modifier.node_group
            if group is None:
                return False
            if bool(group.get('maxasset_turbosmooth', False)):
                continue
            if bool(group.get('io_scene_max_smoothing_groups', False)):
                continue
            if (_is_smooth_by_angle_group(group) and
                    str(getattr(group, 'name', '')).split('.')[0] ==
                    'Smooth by Angle'):
                continue
            return False
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            return False
    return True


def _bake_unrepresentable_mesh_affine(obj, desired_world):
    """Bake MAX shear discarded by Blender's Object transform channels.

    MAX node matrices can contain a full affine 3x3 basis.  Blender Objects
    expose location/rotation/scale only, so assigning a sheared matrix silently
    decomposes it and changes the result.  For an unmodified mesh, retain the
    representable Object transform and bake the exact residual into a private
    mesh datablock.  World-space vertices then match MAX without flattening
    ordinary rotations/scales or changing the hierarchy.
    """

    if (getattr(obj, 'type', None) != 'MESH' or
            not _mesh_modifiers_commute_with_affine(obj) or
            bool(getattr(obj, 'constraints', ()))):
        return False
    try:
        actual_world = obj.matrix_world.copy()
        linear_error = max(
            abs(float(desired_world[row][column]) -
                float(actual_world[row][column]))
            for row in range(3) for column in range(3))
        if linear_error <= 1.0e-8:
            return False
        residual = actual_world.inverted() @ desired_world
        if not all(math.isfinite(float(value))
                   for row in residual for value in row):
            return False
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        try:
            obj.data.transform(residual, shape_keys=True)
        except TypeError:
            obj.data.transform(residual)
        obj.data.update()
        obj['max_affine_residual_baked'] = True
        obj['max_affine_linear_error'] = float(linear_error)
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, ZeroDivisionError):
        return False


def _modifier_target_object(target_node, objects):
    candidates = objects.get(target_node, ())
    return next((
        candidate for candidate in candidates
        if getattr(candidate, 'type', None) == 'MESH'
    ), None)


def _path_deform_target_object(target_node, objects):
    candidates = objects.get(target_node, ())
    return next((
        candidate for candidate in candidates
        if getattr(candidate, 'type', None) == 'CURVE'
    ), next((
        candidate for candidate in candidates
        if candidate is not None
    ), None))


def _resolve_deferred_camera_targets(objects):
    """Bind imported Target Cameras to their referenced target empties."""

    for binding in deferred_camera_targets:
        camera = binding.get('camera_object')
        targets = objects.get(binding.get('target_node'), ())
        target = next((
            candidate for candidate in targets
            if candidate is not None
        ), None)
        if camera is None or target is None:
            if camera is not None:
                _append_modifier_diagnostic(
                    camera, 'max_conversion_warnings',
                    'Target Camera target node could not be imported',
                    separator=' | ')
            continue
        try:
            constraint = camera.constraints.new('TRACK_TO')
            constraint.name = 'MAX Camera Target'
            constraint.target = target
            constraint.track_axis = 'TRACK_NEGATIVE_Z'
            constraint.up_axis = 'UP_Y'
            camera.data.dof.focus_object = target
            camera['max_camera_target'] = target.name
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError) as error:
            _append_modifier_diagnostic(
                camera, 'max_conversion_warnings',
                'Target Camera constraint failed: %s' % error,
                separator=' | ')
    deferred_camera_targets.clear()


def set_scene_camera_if_empty(scene, objects):
    """Activate the first imported Camera without replacing a user Camera."""

    if scene is None or getattr(scene, 'camera', None) is not None:
        return None
    try:
        candidates = [
            obj for obj in objects
            if obj is not None and getattr(obj, 'type', None) == 'CAMERA'
        ]
    except (ReferenceError, TypeError):
        return None
    if not candidates:
        return None
    camera = next((
        obj for obj in candidates
        if bool(obj.get('max_camera_auto_activated', False))
    ), candidates[0])
    try:
        scene.camera = camera
        camera['max_camera_auto_activated'] = True
        scene['io_scene_max_active_camera'] = camera.name
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return None
    return camera


def _resolve_deferred_scene_constraints(objects):
    """Bind imported Path Constraint and Look At targets."""

    for binding in deferred_scene_constraints:
        owner = binding.get('owner_object')
        candidates = objects.get(binding.get('target_node'), ())
        if binding.get('kind') == 'FOLLOW_PATH':
            target = next((
                candidate for candidate in candidates
                if getattr(candidate, 'type', None) == 'CURVE'
            ), None)
        else:
            target = next((
                candidate for candidate in candidates
                if candidate is not None), None)
        if owner is None or target is None:
            if owner is not None:
                _append_modifier_diagnostic(
                    owner, 'max_conversion_warnings',
                    '%s target node could not be imported' %
                    binding.get('kind', 'Constraint'), separator=' | ')
            continue
        try:
            if binding.get('kind') == 'FOLLOW_PATH':
                constraint = owner.constraints.new('FOLLOW_PATH')
                constraint.name = 'MAX Path Constraint'
                constraint.target = target
                constraint.offset_factor = float(
                    binding.get('offset_factor', 0.0))
                constraint.use_curve_follow = bool(
                    binding.get('follow_curve', False))
                constraint.forward_axis = binding.get(
                    'forward_axis', 'FORWARD_X')
                constraint.up_axis = binding.get('up_axis', 'UP_Z')
                constraint.use_fixed_location = bool(
                    binding.get('use_fixed_location', True))
                owner['max_path_constraint_percent'] = float(
                    binding.get('offset_factor', 0.0)) * 100.0
                owner['max_path_constraint_loop'] = bool(
                    binding.get('loop', False))
            else:
                constraint = owner.constraints.new('TRACK_TO')
                constraint.name = 'MAX Look At'
                constraint.target = target
                constraint.track_axis = binding.get(
                    'track_axis', 'TRACK_NEGATIVE_Z')
                constraint.up_axis = binding.get('up_axis', 'UP_Y')
                owner['max_look_at_target'] = target.name
            owner['max_constraint_source'] = binding.get('kind', '')
        except (AttributeError, KeyError, ReferenceError, RuntimeError,
                TypeError, ValueError) as error:
            _append_modifier_diagnostic(
                owner, 'max_conversion_warnings',
                '%s conversion failed: %s' % (
                    binding.get('kind', 'Constraint'), error),
                separator=' | ')
    deferred_scene_constraints.clear()


def _resolve_deferred_morphers(objects):
    """Turn MAX Morpher channels into Blender Shape Keys."""

    for binding in deferred_morpher_channels:
        owner = binding.get('owner_object')
        targets = objects.get(binding.get('target_node'), ())
        target = next((
            candidate for candidate in targets
            if getattr(candidate, 'type', None) == 'MESH'
        ), None)
        if (owner is None or getattr(owner, 'type', None) != 'MESH' or
                target is None):
            if owner is not None:
                _append_modifier_diagnostic(
                    owner, 'max_conversion_warnings',
                    'Morpher channel %d target could not be imported' %
                    binding.get('channel', 0), separator=' | ')
            continue
        source_vertices = getattr(owner.data, 'vertices', ())
        target_vertices = getattr(target.data, 'vertices', ())
        if len(source_vertices) != len(target_vertices):
            _append_modifier_diagnostic(
                owner, 'max_conversion_warnings',
                'Morpher channel %d topology mismatch (%d versus %d '
                'vertices)' % (
                    binding.get('channel', 0), len(source_vertices),
                    len(target_vertices)), separator=' | ')
            continue
        try:
            if owner.data.shape_keys is None:
                owner.shape_key_add(name='Basis', from_mix=False)
            name = (binding.get('channel_name') or target.name or
                    'Morph %03d' % binding.get('channel', 0))
            shape = owner.shape_key_add(name=name, from_mix=False)
            for point, vertex in zip(shape.data, target_vertices):
                # Morpher captures the target's object-space cage.  Its scene
                # placement is only for artist convenience and must not be
                # included in the Shape Key coordinates.
                point.co = vertex.co
            shape.value = max(
                0.0, min(1.0, float(binding.get('weight', 0.0)) / 100.0))
            shape.slider_min = 0.0
            shape.slider_max = 1.0
            owner['max_morpher_channel_%03d' % binding.get(
                'channel', 0)] = shape.name
            binding['resolved'] = True
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError) as error:
            _append_modifier_diagnostic(
                owner, 'max_conversion_warnings',
                'Morpher channel %d conversion failed: %s' % (
                    binding.get('channel', 0), error), separator=' | ')
    deferred_morpher_channels.clear()


def _resolve_deferred_modifiers(context, objects):
    """Resolve live Boolean operands, then resume dependent outer stacks."""

    from .conversion_backend import (
        apply_mesh_modifier_stack,
        bake_pending_mesh_modifiers,
    )

    # A resumed suffix can contain another Boolean and register another suffix,
    # so process bounded waves until no work remains.  Scene node creation is
    # already complete, therefore target lookup itself is deterministic.
    for _wave in range(64):
        unresolved_before = 0
        for binding in deferred_path_deform_modifiers:
            if binding.get('resolved'):
                continue
            target = _path_deform_target_object(
                binding.get('target_node'), objects)
            if target is None:
                unresolved_before += 1
                continue
            try:
                owner = binding.get('owner_object')
                local_target = _path_deform_local_target(owner, target)
                assigned = set_path_deform_target(
                    binding.get('modifier'), local_target)
                if not assigned:
                    raise RuntimeError(
                        'Path Deform target assignment failed')
                binding['target_object'] = local_target
                binding['resolved'] = True
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                try:
                    if (local_target is not None and
                            local_target is not target and
                            local_target.name in bpy.data.objects):
                        bpy.data.objects.remove(local_target, do_unlink=True)
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError):
                    pass
                unresolved_before += 1

        for binding in deferred_boolean_modifiers:
            if binding.get('resolved'):
                continue
            owner = binding.get('owner_object')
            modifier = binding.get('modifier')
            target = _modifier_target_object(
                binding.get('target_node'), objects)
            if target is None:
                unresolved_before += 1
                continue
            try:
                assigned = set_boolean_modifier_operand(
                    modifier, target, binding.get('operation', 'UNION'))
                if not assigned:
                    raise RuntimeError("Boolean operand assignment failed")
                binding['resolved'] = True
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                unresolved_before += 1

        if not deferred_modifier_stacks:
            break
        stacks = list(deferred_modifier_stacks)
        deferred_modifier_stacks.clear()
        for record in stacks:
            record_objects = [
                obj for obj in record['objects']
                if obj is not None and getattr(obj, 'type', None) == 'MESH'
            ]
            blocked = any(
                not binding.get('resolved') and
                binding.get('owner_object') in record_objects
                for binding in deferred_boolean_modifiers
            ) or any(
                not binding.get('resolved') and
                binding.get('owner_object') in record_objects
                for binding in deferred_path_deform_modifiers
            )
            if blocked:
                names = [
                    get_cls_name(modifier).strip("'")
                    for modifier in reversed(record['modifiers'])
                ]
                for obj in record_objects:
                    for name in names:
                        _append_modifier_diagnostic(
                            obj, 'max_ignored_modifiers', name)
                    _append_modifier_diagnostic(
                        obj, 'max_conversion_warnings',
                        'Outer modifiers were not evaluated because a live '
                        'Boolean or Path Deform operand could not be resolved',
                        separator=' | ')
                    obj['max_partial_geometry'] = True
                continue
            previous_unit_scales = {
                id(obj): _baked_local_unit_scale(obj)
                for obj in record_objects
            }
            if record.get('bake_live_modifiers'):
                baked, bake_report = bake_pending_mesh_modifiers(
                    context, sys.modules[__name__], record_objects,
                    purpose='MAX Boolean')
                if not baked:
                    warning = (
                        'Boolean could not be baked before its outer '
                        'modifier stack')
                    if getattr(bake_report, 'warnings', None):
                        warning += ': ' + '; '.join(bake_report.warnings)
                    for obj in record_objects:
                        _append_modifier_diagnostic(
                            obj, 'max_conversion_warnings', warning,
                            separator=' | ')
                        obj['max_partial_geometry'] = True
                    continue
                for obj in record_objects:
                    _append_modifier_diagnostic(
                        obj, 'max_applied_modifiers',
                        'Boolean result (baked before outer modifiers)')
            apply_mesh_modifier_stack(
                context, sys.modules[__name__], record_objects,
                record['modifiers'], wrapper=record['wrapper'],
                base_uid=record['base_uid'],
                owner_node=record['owner_node'],
                source_dir=record['source_dir'],
                image_search=record['image_search'],
            )
            for obj in record_objects:
                _compensate_baked_local_unit_scale(
                    obj, previous_unit_scales.get(id(obj), 0.0))
    else:
        for record in deferred_modifier_stacks:
            for obj in record.get('objects', ()):
                _append_modifier_diagnostic(
                    obj, 'max_conversion_warnings',
                    'Deferred modifier dependency limit was reached',
                    separator=' | ')
                obj['max_partial_geometry'] = True

    for binding in deferred_boolean_modifiers:
        if binding.get('resolved'):
            continue
        owner = binding.get('owner_object')
        if owner is None:
            continue
        target_node = binding.get('target_node')
        target_name = (
            get_node_name(target_node) if target_node is not None
            else '<captured operand>')
        _append_modifier_diagnostic(
            owner, 'max_ignored_modifiers',
            'Boolean %s operand' % binding.get('operation', ''))
        _append_modifier_diagnostic(
            owner, 'max_conversion_warnings',
            "Boolean operand '%s' was not imported as a mesh" % target_name,
            separator=' | ')
        owner['max_partial_geometry'] = True

    for binding in deferred_path_deform_modifiers:
        if binding.get('resolved'):
            continue
        owner = binding.get('owner_object')
        if owner is None:
            continue
        target_node = binding.get('target_node')
        target_name = (
            get_node_name(target_node) if target_node is not None
            else '<path>')
        _append_modifier_diagnostic(
            owner, 'max_ignored_modifiers', 'Path Deform target')
        _append_modifier_diagnostic(
            owner, 'max_conversion_warnings',
            "Path Deform spline '%s' was not imported as a Curve" %
            target_name, separator=' | ')
        owner['max_partial_geometry'] = True

    deferred_boolean_modifiers.clear()
    deferred_path_deform_modifiers.clear()
    deferred_modifier_stacks.clear()


def make_scene(context, settings, mscale, transform, parent):
    imported = []
    report = {
        'status': 'FINISHED',
        'source': os.path.abspath(os.fspath(settings[0])),
        'source_nodes': 0,
        'created_nodes': 0,
        'created_objects': 0,
        'cycles_adaptive_displacement_objects': 0,
        'missing_nodes': [],
        'partial_nodes': [],
        'errors': [],
    }
    for chunk in parent.children:
        is_scene_node = (isinstance(chunk, SceneChunk) and get_guid(chunk) == 0x1 and
                         get_super_id(chunk) == 0x1)
        if is_scene_node or get_node_parent(chunk):
            name = get_node_name(chunk)
            source = _scene_node_source(chunk)
            if source is not None:
                report['source_nodes'] += 1
            try:
                result = create_object(context, settings, chunk, transform)
                imported.append(result)
                created = result[1]
                if created:
                    if source is not None:
                        report['created_nodes'] += 1
                    report['created_objects'] += len(created)
                elif source is not None:
                    report['missing_nodes'].append({
                        'name': name,
                        **source,
                        'reason': 'geometry conversion produced no object',
                    })
            except Exception as exc:
                print("\tImportError: %s %s" % (exc, chunk), get_node_name(chunk))
                report['errors'].append({
                    'name': name,
                    **(source or {}),
                    'error': '%s: %s' % (type(exc).__name__, exc),
                })

    # Apply matrix and assign parents to objects
    objects = dict(imported)
    world_matrices = {}
    desired_mesh_worlds = []
    for node, objs in objects.items():
        parent_node = parent_dict.get(node)
        parents = objects.get(parent_node)
        obj_mtx = matrix_dict.get(node, mathutils.Matrix.Identity(4))
        for obj in objs:
            if parents:
                try:
                    obj.parent = parents[0]
                except TypeError as te:
                    print("\tTypeError: %s '%s'" %
                          (te, get_node_name(parent_node)))
            if transform:
                if obj.parent and obj.parent.empty_display_type == 'SINGLE_ARROW':
                    parent_matrix = matrix_dict.get(
                        parent_node, mathutils.Matrix.Identity(4))
                    trans_mtx = parent_matrix @ obj_mtx
                else:
                    trans_mtx = get_world_matrix(node, world_matrices)
                obj.matrix_world = trans_mtx
            obj.matrix_world = mscale @ obj.matrix_world
            # Decoded modifier stacks and renderer lights may already have
            # scene units baked into mesh/light data and physical fields.
            # Remove that same uniform factor from the local side of the
            # world matrix so the evaluated result is unchanged, positions
            # stay converted, and Object scale remains stable.
            _compensate_baked_local_unit_scale(obj)
            if transform:
                desired_world = mscale @ trans_mtx
                baked_scale = _baked_local_unit_scale(obj)
                if (baked_scale > 0.0 and
                        abs(baked_scale - 1.0) > 1.0e-12):
                    desired_world = desired_world @ mathutils.Matrix.Scale(
                        1.0 / baked_scale, 4)
                desired_mesh_worlds.append((obj, desired_world.copy()))
            _update_renderer_light_energy_for_transform(obj)
    _resolve_deferred_camera_targets(objects)
    set_scene_camera_if_empty(
        context.scene,
        (obj for created in objects.values() for obj in created),
    )
    _resolve_deferred_scene_constraints(objects)
    _resolve_deferred_modifiers(context, objects)
    _resolve_deferred_morphers(objects)
    _reconcile_shared_path_boolean_bind_space(context)
    _synchronize_shared_instance_metadata()
    adaptive_report = configure_cycles_adaptive_displacement(
        context.scene,
        (obj for created in objects.values() for obj in created),
    )
    report['cycles_adaptive_displacement_objects'] = int(
        adaptive_report.get('objects', 0))
    if adaptive_report.get('errors'):
        print(
            '\tCycles adaptive displacement warning(s): %s' %
            ' | '.join(adaptive_report['errors'][:8]))
    # Assignment to matrix_world initially echoes the full MAX affine matrix,
    # including shear.  Blender only exposes location/rotation/scale channels;
    # the dependency-graph update below is the point at which that shear is
    # actually discarded.  Compare against the stable matrix afterwards and
    # bake only the otherwise unrepresentable residual into plain meshes.
    try:
        context.view_layer.update()
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    for obj, desired_world in desired_mesh_worlds:
        _bake_unrepresentable_mesh_affine(obj, desired_world)
    # Deferred Boolean bindings and their outer suffixes can add diagnostics
    # after the initial object-creation pass, so collect partial-node details
    # only once the complete modifier dependency graph has settled.
    report['partial_nodes'] = []
    for node, created in objects.items():
        diagnostics = _object_conversion_diagnostics(created)
        if any(diagnostics.values()):
            report['partial_nodes'].append({
                'name': get_node_name(node),
                **(_scene_node_source(node) or {}),
                **diagnostics,
            })
    create_group_collections(context, objects)
    if report['missing_nodes'] or report['partial_nodes'] or report['errors']:
        report['status'] = 'PARTIAL'
    return report


def get_scene_unit_info(scene_root):
    """Return the system unit saved in a MAX Scene settings object."""
    default = {
        'detected': False,
        'unit_type': None,
        'unit_name': 'generic units',
        'system_scale': 1.0,
        'meters_per_unit': 1.0,
    }
    if scene_root is None:
        return default
    for chunk in scene_root.children:
        if get_guid(chunk) != 0x2222 or get_super_id(chunk) != 0x0100:
            continue
        unit_chunk = chunk.get_first(0x8520)
        raw = getattr(unit_chunk, 'data', None)
        if not isinstance(raw, (bytes, bytearray)) or len(raw) < 8:
            continue
        try:
            unit_type, system_scale = struct.unpack_from('<If', raw, 0)
        except struct.error:
            continue
        unit = MAX_UNIT_TO_METERS.get(unit_type)
        if unit is None or not math.isfinite(system_scale) or system_scale <= 0.0:
            continue
        unit_name, base_scale = unit
        return {
            'detected': True,
            'unit_type': unit_type,
            'unit_name': unit_name,
            'system_scale': system_scale,
            'meters_per_unit': system_scale * base_scale,
        }
    return default


def _static_controller_components(controller, count, default):
    """Read the current value stored by a MAX Bezier value controller."""

    if controller is None:
        return tuple(default)
    queue = [controller]
    seen = set()
    while queue:
        current = queue.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if getattr(current, 'types', None) == 0x2501:
            data = getattr(current, 'data', None)
            if (isinstance(data, (tuple, list, array.array))
                    and len(data) >= count):
                try:
                    values = tuple(float(value) for value in data[:count])
                except (TypeError, ValueError, OverflowError):
                    return tuple(default)
                if all(math.isfinite(value) for value in values):
                    return values
        queue.extend(getattr(current, 'children', ()))
    return tuple(default)


def _environment_texture_map(environment):
    """Return the texture map referenced by MAX RenderEnvironment."""

    references = get_references(environment)
    # Current MAX stores the active environment texmap before its three
    # colour controllers.  Renderer versions have added preceding references,
    # so identify it by the TextureMap super class instead of a fixed index.
    for reference in references:
        if reference is not None and get_super_id(reference) == 0x0C10:
            return reference
    return None


def _iter_reference_graph(roots, max_depth=5):
    """Yield unique MAX reference nodes without walking raw chunk children."""

    queue = [(root, 0) for root in roots if root is not None]
    seen = set()
    while queue:
        current, depth = queue.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current, depth
        if depth >= max_depth:
            continue
        children = list(get_references(current))
        children.extend(get_reference(current).values())
        queue.extend((child, depth + 1) for child in children
                     if child is not None)


def _renderer_environment_texture_map(scene_root, environment):
    """Find a V-Ray/Corona environment override when MAX's slot is empty.

    Renderer overrides are serialized below the active renderer rather than in
    ``RenderEnvironment``.  Prefer HDR/EXR and renderer bitmap classes so an
    unrelated renderer texmap cannot displace a real environment source.
    """

    renderers = []
    for reference in get_references(environment):
        if reference is not None and get_super_id(reference) == 0x0F00:
            renderers.append(reference)
    if scene_root is not None:
        for chunk in getattr(scene_root, 'children', ()):
            token = _texture_class_token(get_cls_name(chunk).strip("'"))
            if (get_super_id(chunk) == 0x0F00 and
                    ('vray' in token or 'corona' in token)):
                renderers.append(chunk)

    candidates = []
    for current, depth in _iter_reference_graph(renderers, max_depth=5):
        if get_super_id(current) != 0x0C10:
            continue
        cls_name = get_cls_name(current).strip("'")
        token = _texture_class_token(cls_name)
        try:
            requested = str(get_bitmap(current) or '')
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            requested = ''
        extension = ntpath.splitext(requested)[1].casefold()
        score = 0
        if extension in {'.hdr', '.exr', '.hdri'}:
            score += 1000
        if token in {'vrayhdri', 'vraybitmap', 'coronabitmap'}:
            score += 500
        if any(word in token for word in ('environment', 'hdri', 'sky')):
            score += 250
        if requested:
            score += 100
        if score <= 0:
            continue
        candidates.append((score - depth, -depth, cls_name.casefold(), current))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[:3], reverse=True)
    return candidates[0][3]


def _corona_sky_from_graph(roots):
    """Return the first CoronaSky reached from an already-selected source."""

    return next((
        current for current, _depth in _iter_reference_graph(roots, max_depth=6)
        if get_guid(current) == CORONA_SKY
    ), None)


def _corona_sky_environment_source(scene_root, environment):
    """Select the active CoronaSky source without guessing among scene maps.

    Prefer MAX's actual RenderEnvironment map, then its active renderer
    reference.  Some Corona saves omit the renderer's PB2 texmap reference;
    this cream-room source does that but retains exactly one named root map,
    ``CR天空``, wrapping a CoronaSky.  That explicit root-environment label is
    a deterministic fallback; anonymous CoronaSky maps used by materials are
    never promoted to the World.
    """

    candidates = [
        chunk for chunk in getattr(scene_root, 'children', ())
        if get_guid(chunk) == CORONA_SKY
    ] if scene_root is not None else []
    candidate_names = [get_chunk_display_name(chunk) for chunk in candidates]

    direct = _environment_texture_map(environment)
    sky = _corona_sky_from_graph((direct,))
    if sky is not None:
        return {
            'map': direct,
            'sky': sky,
            'selection': 'RenderEnvironment active texmap',
            'candidates': candidate_names,
            'approximate': False,
        }

    active_renderer = next((
        reference for reference in get_references(environment)
        if reference is not None and get_super_id(reference) == 0x0F00
    ), None)
    sky = _corona_sky_from_graph((active_renderer,))
    if sky is not None:
        return {
            'map': sky,
            'sky': sky,
            'selection': 'Active Corona renderer environment override',
            'candidates': candidate_names,
            'approximate': False,
        }

    named = []
    for chunk in getattr(scene_root, 'children', ()) if scene_root else ():
        name = get_chunk_display_name(chunk)
        cls_name = get_cls_name(chunk).strip("'")
        if ('天空' not in name and 'sky' not in name.casefold()):
            continue
        if 'corona' not in cls_name.casefold():
            continue
        sky = _corona_sky_from_graph((chunk,))
        if sky is not None:
            named.append((chunk, sky))
    if len(named) == 1:
        source, sky = named[0]
        return {
            'map': source,
            'sky': sky,
            'selection': 'Named Corona root environment fallback',
            'candidates': candidate_names,
            'approximate': True,
        }
    return None


def _environment_bitmap_request(texmap):
    """Find the first bitmap path below an environment map graph."""

    queue = [texmap]
    seen = set()
    while queue:
        current = queue.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        try:
            requested = get_bitmap(current)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            requested = None
        if requested:
            return str(requested), current
        queue.extend(
            reference for reference in get_references(current)
            if reference is not None)
        queue.extend(
            reference for reference in get_reference(current).values()
            if reference is not None)
    return '', texmap


def _environment_graph_image_requests(graph):
    """Return every distinct bitmap request in a staged texture graph."""

    requests = []
    seen_objects = set()
    seen_paths = set()
    queue = [graph]
    while queue:
        value = queue.pop(0)
        if isinstance(value, dict):
            if id(value) in seen_objects:
                continue
            seen_objects.add(id(value))
            if str(value.get('type') or '').casefold() == 'image':
                requested = str(value.get('path') or '')
                key = os.path.normcase(requested.replace('\\', '/'))
                if requested and key not in seen_paths:
                    seen_paths.add(key)
                    requests.append(requested)
            queue.extend(value.values())
        elif isinstance(value, (tuple, list)):
            queue.extend(value)
    return requests


def _find_render_environment(scene_root):
    if scene_root is None:
        return None
    return next((
        chunk for chunk in scene_root.children
        if (get_guid(chunk) == RENDER_ENVIRONMENT or
            get_cls_name(chunk).strip("'") == 'RenderEnvironment')
    ), None)


def _renderer_light_texture_map(light):
    """Return the renderer texmap referenced by a light, if any."""

    references = get_references(light)
    for reference in references[1:]:
        if reference is None:
            continue
        try:
            if get_super_id(reference) == 0x0C10:
                return reference
        except (AttributeError, TypeError, ValueError):
            continue
    return None


def _vray_dome_environment_source(scene_root):
    """Choose the deterministic enabled V-Ray Dome staged for restore."""

    if scene_root is None:
        return None
    candidates = []
    for chunk in scene_root.children:
        try:
            prs, light, _material, _layer = get_matrix_mesh_material(chunk)
        except (AttributeError, IndexError, TypeError, ValueError):
            continue
        if light is None or get_guid(light) != VRAY_LIGHT:
            continue
        parameter = _renderer_light_param_block(light)
        if (parameter is None or
                get_param_int(parameter, 0x01, 0) != 1 or
                not get_param_bool(parameter, 0x00, True)):
            continue
        color_mode = get_param_int(parameter, 0x27, 0)
        temperature = get_param_float(parameter, 0x26, 6500.0)
        color = _normalise_light_color(
            get_param_vector(parameter, 0x07, (1.0, 1.0, 1.0)))
        if color_mode == 1 and color == (1.0, 1.0, 1.0):
            color = _kelvin_light_color(temperature)
        intensity_units = get_param_int(parameter, 0x0C, 0)
        if intensity_units != 0:
            color = _renderer_light_hue(color)
        texmap = _renderer_light_texture_map(light)
        texture_enabled = get_param_bool(
            parameter, 0x0B, texmap is not None)
        if not texture_enabled:
            texmap = None
        candidates.append({
            'node': chunk,
            'prs': prs,
            'light': light,
            'map': texmap,
            'name': get_node_name(chunk),
            'color': tuple(color),
            'color_mode': int(color_mode),
            'temperature': float(temperature),
            'intensity': max(
                0.0, get_param_float(parameter, 0x08, 30.0)),
            'intensity_units': int(intensity_units),
            'invisible': get_param_bool(parameter, 0x0A, False),
            'texture_enabled': bool(texture_enabled),
        })
    if not candidates:
        return None
    selected = next(
        (candidate for candidate in candidates
         if candidate.get('map') is not None),
        candidates[0],
    )
    selected = dict(selected)
    selected['candidate_names'] = [
        str(candidate.get('name') or '') for candidate in candidates]
    selected['warning'] = (
        'Multiple enabled V-Ray Dome lights were found; the first textured '
        'Dome (or first enabled Dome) was staged for World restoration.'
        if len(candidates) > 1 else '')
    return selected


def pending_world_environment(scene):
    """Return the staged MAX environment descriptor for one Blender Scene."""

    try:
        raw = scene.get(PENDING_WORLD_ENVIRONMENT_KEY, '')
    except (AttributeError, ReferenceError, TypeError):
        return None
    if not raw:
        return None
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if (not isinstance(value, dict) or
            int(value.get('schema', 0)) != WORLD_ENVIRONMENT_SCHEMA):
        return None
    return value


def _load_staged_environment_image(descriptor):
    """Load a staged environment image without assigning it to a World."""

    images = _load_staged_environment_images(descriptor)
    if not images:
        return None
    requested = str(descriptor.get('map_requested') or '')
    image = images.get(requested)
    if image is None:
        image = next(iter(images.values()), None)
    if image is not None:
        descriptor['image_name'] = image.name
    return image


def _load_staged_environment_images(descriptor):
    """Load all staged World images and return them by requested path."""

    if not isinstance(descriptor, dict):
        return {}
    records = descriptor.get('images')
    if not isinstance(records, list):
        records = [{
            'requested': str(descriptor.get('map_requested') or ''),
            'resolved': str(descriptor.get('map_resolved') or ''),
            'image_name': str(descriptor.get('image_name') or ''),
        }]
    loaded = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        requested = str(record.get('requested') or '')
        resolved = str(record.get('resolved') or '')
        image_name = str(record.get('image_name') or '')
        image = bpy.data.images.get(image_name) if image_name else None
        if image is None and resolved and os.path.isfile(resolved):
            try:
                image = bpy.data.images.load(resolved, check_existing=True)
            except (OSError, RuntimeError, ValueError):
                image = None
        if image is None:
            continue
        try:
            if resolved:
                image['io_scene_max_source_path'] = os.path.normcase(
                    os.path.abspath(resolved))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
        record['image_name'] = image.name
        if requested:
            loaded[requested] = image
        if resolved:
            loaded[resolved] = image
    descriptor['images'] = records
    return loaded


def stage_world_environment(context, settings, scene_root):
    """Record MAX world data for an explicit later N-panel restore.

    This function intentionally does not create, modify, or assign a Blender
    World.  Loading an image data-block is safe and lets archive cleanup pack
    the source before deleting extracted temporary files.
    """

    try:
        del context.scene[PENDING_WORLD_ENVIRONMENT_KEY]
    except (AttributeError, KeyError, ReferenceError, TypeError):
        pass
    filename, obtypes, search = settings
    dome = None
    if 'LIGHT' in set(obtypes or ()):
        dome = _vray_dome_environment_source(scene_root)
    environment = _find_render_environment(scene_root)
    if environment is None and dome is None:
        return None

    if environment is not None:
        references = get_references(environment)
        # RenderEnvironment's stable colour-controller slots are Ambient,
        # Background, then Tint.  The fixture and current MAX SDK serialize
        # these at direct-reference indices 6, 7 and 8 respectively.
        ambient_controller = references[6] if len(references) > 6 else None
        background_controller = references[7] if len(references) > 7 else None
        ambient = _static_controller_components(
            ambient_controller, 3, (0.0, 0.0, 0.0))
        background = _static_controller_components(
            background_controller, 3, (0.0, 0.0, 0.0))
    else:
        ambient = (0.0, 0.0, 0.0)
        background = (0.0, 0.0, 0.0)

    corona_sky = None
    if dome is not None:
        texmap = dome.get('map')
        background = tuple(dome.get('color') or background)
        map_source = 'V-Ray Dome Light'
    else:
        texmap = _environment_texture_map(environment)
        map_source = 'RenderEnvironment'
        if texmap is None:
            texmap = _renderer_environment_texture_map(
                scene_root, environment)
            map_source = 'Renderer Override' if texmap is not None else ''
        if texmap is None:
            corona_sky = _corona_sky_environment_source(
                scene_root, environment)
            if corona_sky is not None:
                texmap = corona_sky['map']
                map_source = corona_sky['selection']
    # RenderEnvironment exists in nearly every MAX scene, including scenes
    # that simply retain MAX's default black background.  Do not advertise a
    # restorable World for that empty/default state; doing so made the N-panel
    # appear to have found an HDRI when the source contained none.
    if (dome is None and texmap is None
            and max((abs(float(value)) for value in ambient), default=0.0)
                <= 1.0e-8
            and max((abs(float(value)) for value in background), default=0.0)
                <= 1.0e-8):
        return None
    requested, bitmap = _environment_bitmap_request(texmap)
    texture_graph = parse_texture_node(texmap, 'color') if texmap else None
    image_requests = _environment_graph_image_requests(texture_graph)
    if requested and requested not in image_requests:
        image_requests.insert(0, requested)
    image_records = []
    primary_image = None
    primary_resolved = ''
    for image_request in image_requests:
        image = load_material_image(
            image_request, os.path.dirname(filename), search)
        resolved = ''
        if image is not None:
            try:
                resolved = os.path.abspath(bpy.path.abspath(image.filepath))
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                resolved = ''
        image_records.append({
            'requested': image_request,
            'resolved': resolved,
            'image_name': image.name if image is not None else '',
        })
        if primary_image is None and (
                image_request == requested or not requested):
            primary_image = image
            primary_resolved = resolved

    descriptor = {
        'schema': WORLD_ENVIRONMENT_SCHEMA,
        'source_path': os.path.abspath(os.fspath(filename)),
        'source_name': os.path.basename(os.fspath(filename)),
        'ambient_color': [float(value) for value in ambient],
        'background_color': [float(value) for value in background],
        'map_class': (
            get_cls_name(texmap).strip("'") if texmap is not None else ''),
        'bitmap_class': (
            get_cls_name(bitmap).strip("'") if bitmap is not None else ''),
        'map_requested': requested,
        'map_resolved': primary_resolved,
        'image_name': primary_image.name if primary_image is not None else '',
        'map_source': map_source,
        'texture_graph': texture_graph,
        'images': image_records,
        'corona_sky': ({
            'source_name': get_chunk_display_name(corona_sky['map']),
            'source_class': get_cls_name(corona_sky['map']).strip("'"),
            'sky_name': get_chunk_display_name(corona_sky['sky']),
            'sky_class': get_cls_name(corona_sky['sky']).strip("'"),
            'selection': corona_sky['selection'],
            'candidate_names': list(corona_sky['candidates']),
            # MAX's active Corona renderer has no serialised sun-object link
            # in this scene.  Restore a procedural sky, but never invent a
            # one-to-one solar direction.
            'sun_direction': None,
            'approximate': bool(corona_sky['approximate']),
            'warning': (
                'CoronaSky restored as an approximate procedural sky; '
                'the source did not expose an active CoronaSun direction.'),
        } if corona_sky is not None else None),
        'vray_dome': ({
            'source_name': str(dome.get('name') or ''),
            'source_class': get_cls_name(dome.get('light')).strip("'"),
            'source_guid': '0x%016X' % get_guid(dome.get('light')),
            'candidate_names': list(dome.get('candidate_names') or ()),
            'color': [float(value) for value in dome.get('color', ())[:3]],
            'color_mode': int(dome.get('color_mode', 0)),
            'temperature': float(dome.get('temperature', 6500.0)),
            'strength': float(dome.get('intensity', 0.0)),
            'intensity_units': int(dome.get('intensity_units', 0)),
            'invisible': bool(dome.get('invisible', False)),
            'texture_enabled': bool(dome.get('texture_enabled', False)),
            'rotation_euler': [0.0, 0.0, 0.0],
            'warning': str(dome.get('warning') or ''),
        } if dome is not None else None),
        # Importing never replaces the user's current World.  A Dome is
        # staged with the other MAX environment data and is applied only by
        # the explicit Restore World Environment operator.
        'auto_restore': False,
    }
    context.scene[PENDING_WORLD_ENVIRONMENT_KEY] = json.dumps(
        descriptor, ensure_ascii=False)
    return descriptor


def transfer_pending_world_environment(source, target_scene):
    """Copy a background-worker descriptor and retain its temporary image."""

    try:
        raw = source.get(PENDING_WORLD_ENVIRONMENT_KEY, '')
    except (AttributeError, ReferenceError, TypeError):
        raw = ''
    if not raw:
        try:
            del target_scene[PENDING_WORLD_ENVIRONMENT_KEY]
        except (AttributeError, KeyError, ReferenceError, TypeError):
            pass
        return None
    try:
        descriptor = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(descriptor, dict):
        return None
    _load_staged_environment_images(descriptor)
    image = _load_staged_environment_image(descriptor)
    if image is not None:
        descriptor['image_name'] = image.name
    target_scene[PENDING_WORLD_ENVIRONMENT_KEY] = json.dumps(
        descriptor, ensure_ascii=False)
    return descriptor


def restore_pending_world_environment(scene):
    """Create and assign a new Blender World from staged MAX data."""

    descriptor = pending_world_environment(scene)
    if descriptor is None:
        raise RuntimeError('No imported MAX world environment is available')
    source_stem = Path(str(
        descriptor.get('source_name') or 'MAX Environment')).stem
    # Every environment, including a V-Ray Dome, is restored only through the
    # explicit Restore World Environment action.  This function supports both
    # native V-Ray and renderer-neutral Blender World graphs.
    try:
        vray_image = _load_staged_environment_image(descriptor)
        from .vray_native_import import restore_world as restore_vray_world
        vray_world = restore_vray_world(
            scene, descriptor, image=vray_image)
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        print('\tV-Ray World conversion skipped: %s' % exc)
        vray_world = None
    if vray_world is not None:
        descriptor['image_name'] = (
            vray_image.name if vray_image is not None else '')
        descriptor['restored_world'] = vray_world.name
        descriptor['vray_native'] = True
        scene[PENDING_WORLD_ENVIRONMENT_KEY] = json.dumps(
            descriptor, ensure_ascii=False)
        return vray_world

    world = bpy.data.worlds.new('%s - MAX World' % source_stem)
    world.use_nodes = True
    tree = world.node_tree
    tree.nodes.clear()
    output = tree.nodes.new('ShaderNodeOutputWorld')
    output.name = 'World Output'
    output.location = (380.0, 0.0)
    background = tree.nodes.new('ShaderNodeBackground')
    background.name = 'MAX Background'
    background.label = 'MAX Background'
    background.location = (80.0, 0.0)
    vray_dome = descriptor.get('vray_dome')
    color = descriptor.get('background_color') or (0.0, 0.0, 0.0)
    try:
        color = tuple(max(0.0, float(value)) for value in color[:3])
    except (TypeError, ValueError, OverflowError):
        color = (0.0, 0.0, 0.0)
    background.inputs['Color'].default_value = (*color, 1.0)
    world_strength = 1.0
    if isinstance(vray_dome, dict):
        try:
            world_strength = max(
                0.0, float(vray_dome.get('strength', 1.0)))
        except (TypeError, ValueError, OverflowError):
            world_strength = 1.0
    background.inputs['Strength'].default_value = world_strength
    tree.links.new(background.outputs['Background'], output.inputs['Surface'])

    image_overrides = _load_staged_environment_images(descriptor)
    image = _load_staged_environment_image(descriptor)
    requested = str(descriptor.get('map_requested') or '')
    texture_graph = descriptor.get('texture_graph')
    graph_built = False
    graph_warnings = []
    corona_sky = descriptor.get('corona_sky')
    if isinstance(corona_sky, dict):
        sky = tree.nodes.new('ShaderNodeTexSky')
        sky.name = 'MAX Corona Sky (Approximate)'
        sky.label = str(corona_sky.get('source_name') or 'CoronaSky')
        sky.location = (-260.0, 0.0)
        try:
            sky.sky_type = 'NISHITA'
        except (AttributeError, TypeError, ValueError):
            pass
        sky['maxasset_corona_sky'] = True
        sky['maxasset_corona_sky_selection'] = str(
            corona_sky.get('selection') or '')
        sky['maxasset_corona_sky_approximate'] = bool(
            corona_sky.get('approximate', True))
        tree.links.new(sky.outputs['Color'], background.inputs['Color'])
        graph_built = True
        graph_warnings.append(str(corona_sky.get('warning') or ''))
    if not graph_built and isinstance(texture_graph, dict):
        try:
            from .material_graph import MaterialGraphBuilder
            search_roots = [
                os.path.dirname(str(descriptor.get('source_path') or ''))]
            search_roots.extend(
                os.path.dirname(str(record.get('resolved') or ''))
                for record in descriptor.get('images', ())
                if isinstance(record, dict) and record.get('resolved'))
            builder = MaterialGraphBuilder(
                world,
                search_roots=tuple(filter(None, search_roots)),
                recursive_image_search=True,
                clear=False,
                environment_mode=True,
                image_overrides=image_overrides,
                preserve_original_gamma_2_2=(
                    CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2),
            )
            result = builder.build(texture_graph, normalize=False)
            tree.links.new(result.socket, background.inputs['Color'])
            graph_built = True
            graph_warnings = list(builder.warnings)
            for node in builder.created_nodes:
                if node.bl_idname == 'ShaderNodeTexEnvironment':
                    node.name = 'MAX Environment'
                    node['io_scene_max_world_environment'] = True
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError,
                ValueError) as exc:
            graph_warnings = [str(exc)]
    if not graph_built and (image is not None or requested):
        environment = tree.nodes.new('ShaderNodeTexEnvironment')
        environment.name = 'MAX Environment'
        environment.label = (
            Path(requested.replace('\\', '/')).name
            if requested else 'MAX Environment')
        environment.location = (-260.0, 0.0)
        environment.image = image
        environment['io_scene_max_bitmap_path'] = requested
        environment['io_scene_max_missing_path'] = (
            requested if image is None else '')
        if image is None:
            environment.label += ' | Missing Source'
        tree.links.new(environment.outputs['Color'], background.inputs['Color'])

    if isinstance(vray_dome, dict):
        # Dome rotation controls an infinitely distant texture. Insert the
        # rotation after any mapping already reconstructed from the Bitmap so
        # neither the map's UV controls nor the light transform is discarded.
        rotation = vray_dome.get('rotation_euler') or (0.0, 0.0, 0.0)
        try:
            rotation = tuple(float(value) for value in rotation[:3])
        except (TypeError, ValueError, OverflowError):
            rotation = (0.0, 0.0, 0.0)
        for environment in tuple(
                node for node in tree.nodes
                if node.bl_idname == 'ShaderNodeTexEnvironment'):
            vector_input = environment.inputs.get('Vector')
            if vector_input is None:
                continue
            incoming = next(
                (link for link in tree.links if link.to_socket == vector_input),
                None)
            coordinates = None
            if incoming is not None:
                coordinates = incoming.from_socket
                tree.links.remove(incoming)
            else:
                texture_coordinate = tree.nodes.new('ShaderNodeTexCoord')
                texture_coordinate.name = 'V-Ray Dome Coordinates'
                texture_coordinate.location = (
                    environment.location.x - 420.0,
                    environment.location.y,
                )
                coordinates = texture_coordinate.outputs.get('Generated')
            vector_rotate = tree.nodes.new('ShaderNodeVectorRotate')
            vector_rotate.name = 'V-Ray Dome Orientation'
            vector_rotate.label = 'V-Ray Dome Orientation'
            vector_rotate.rotation_type = 'EULER_XYZ'
            vector_rotate.invert = True
            vector_rotate.location = (
                environment.location.x - 210.0,
                environment.location.y,
            )
            rotation_input = vector_rotate.inputs.get('Rotation')
            if rotation_input is not None:
                rotation_input.default_value = rotation
            if coordinates is not None:
                tree.links.new(
                    coordinates, vector_rotate.inputs['Vector'])
            tree.links.new(
                vector_rotate.outputs['Vector'], vector_input)

        # V-Ray Dome Color multiplies its texture. Preserve that control as a
        # visible node rather than baking it into image pixels.
        color_input = background.inputs.get('Color')
        incoming = next(
            (link for link in tree.links if link.to_socket == color_input),
            None) if color_input is not None else None
        if incoming is not None:
            texture_socket = incoming.from_socket
            tree.links.remove(incoming)
            tint = tree.nodes.new('ShaderNodeMixRGB')
            tint.name = 'V-Ray Dome Color'
            tint.label = 'V-Ray Dome Color'
            tint.blend_type = 'MULTIPLY'
            tint.inputs['Fac'].default_value = 1.0
            tint.inputs['Color1'].default_value = (*color, 1.0)
            tint.location = (-20.0, -120.0)
            tree.links.new(texture_socket, tint.inputs['Color2'])
            tree.links.new(tint.outputs['Color'], color_input)

        # Invisible means hidden from camera while still lighting/reflection
        # rays. A Light Path mix reproduces that distinction in Cycles.
        if bool(vray_dome.get('invisible', False)):
            surface = output.inputs.get('Surface')
            direct = next(
                (link for link in tree.links if link.to_socket == surface),
                None) if surface is not None else None
            if direct is not None:
                tree.links.remove(direct)
            light_path = tree.nodes.new('ShaderNodeLightPath')
            light_path.name = 'V-Ray Dome Visibility'
            transparent = tree.nodes.new('ShaderNodeBsdfTransparent')
            transparent.name = 'V-Ray Dome Camera Transparent'
            mix = tree.nodes.new('ShaderNodeMixShader')
            mix.name = 'V-Ray Dome Camera Visibility'
            light_path.location = (80.0, -260.0)
            transparent.location = (300.0, -180.0)
            mix.location = (580.0, 0.0)
            tree.links.new(
                light_path.outputs['Is Camera Ray'], mix.inputs[0])
            tree.links.new(background.outputs['Background'], mix.inputs[1])
            tree.links.new(transparent.outputs['BSDF'], mix.inputs[2])
            tree.links.new(mix.outputs['Shader'], output.inputs['Surface'])

    ambient = descriptor.get('ambient_color') or (0.0, 0.0, 0.0)
    try:
        world.color = tuple(max(0.0, float(value)) for value in ambient[:3])
    except (TypeError, ValueError, OverflowError):
        world.color = (0.0, 0.0, 0.0)
    world['maxasset_source_path'] = str(descriptor.get('source_path') or '')
    world['maxasset_ambient_color'] = tuple(world.color)
    world['maxasset_background_color'] = tuple(color)
    world['maxasset_environment_map'] = requested
    world['maxasset_environment_map_class'] = str(
        descriptor.get('map_class') or '')
    world['maxasset_environment_map_source'] = str(
        descriptor.get('map_source') or '')
    world['maxasset_environment_graph_built'] = graph_built
    world['maxasset_environment_warnings'] = '\n'.join(graph_warnings[:32])
    if isinstance(corona_sky, dict):
        world['maxasset_corona_sky'] = True
        world['maxasset_corona_sky_selection'] = str(
            corona_sky.get('selection') or '')
        world['maxasset_corona_sky_approximate'] = bool(
            corona_sky.get('approximate', True))
        world['maxasset_corona_sky_warning'] = str(
            corona_sky.get('warning') or '')
    if isinstance(vray_dome, dict):
        world['maxasset_vray_dome_light'] = True
        world['maxasset_vray_dome_source'] = str(
            vray_dome.get('source_name') or '')
        world['maxasset_vray_dome_strength'] = float(world_strength)
        world['maxasset_vray_dome_invisible'] = bool(
            vray_dome.get('invisible', False))
        world['maxasset_vray_dome_intensity_units'] = int(
            vray_dome.get('intensity_units', 0))
        world['maxasset_vray_dome_warning'] = str(
            vray_dome.get('warning') or '')
    scene.world = world
    descriptor['image_name'] = image.name if image is not None else ''
    descriptor['restored_world'] = world.name
    scene[PENDING_WORLD_ENVIRONMENT_KEY] = json.dumps(
        descriptor, ensure_ascii=False)
    return world


def read_scene(context, maxfile, settings, mscale, transform,
               use_auto_unit=True, manual_scale=1.0):
    global SCENE_LIST, META_DATA
    global CURRENT_SOURCE_UNIT_TO_METERS, CURRENT_TEXTURE_UNIT_TO_BLENDER
    global CURRENT_BUMP_DISTANCE, CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER
    global CURRENT_VRAY_DISTANCE_TO_BLENDER
    SCENE_LIST = read_chunks(maxfile, 'Scene', SceneChunk)
    # OLE directory order is file-specific. A valid scene can store asset
    # metadata at SID 3 and SummaryInformation at SID 10. Use the same named
    # stream lookup as MAT libraries, never the last directory entry's SID.
    META_DATA = _read_matlib_metadata(maxfile, _matlib_stream_names(maxfile))
    unit_info = get_scene_unit_info(SCENE_LIST[0])
    CURRENT_SOURCE_UNIT_TO_METERS = unit_info['meters_per_unit']
    unit_scale = CURRENT_SOURCE_UNIT_TO_METERS if (
        use_auto_unit and unit_info['detected']) else 1.0
    effective_scale = abs(float(manual_scale) * unit_scale)
    CURRENT_TEXTURE_UNIT_TO_BLENDER = (
        effective_scale if effective_scale > 0.0 else 1.0)
    CURRENT_BUMP_DISTANCE = (
        effective_scale if effective_scale > 0.0
        else (0.001 if use_auto_unit else 0.0))
    CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER = max(
        0.0, abs(float(manual_scale)) * 0.001)
    # V-Ray persists these physical-distance fields in millimetres,
    # independent of MAX's displayed scene unit.
    CURRENT_VRAY_DISTANCE_TO_BLENDER = max(
        0.0, abs(float(manual_scale)) * 0.001)
    file_mscale = mscale @ mathutils.Matrix.Scale(unit_scale, 4)
    scene = context.scene
    scene['io_scene_max_unit_detected'] = bool(unit_info['detected'])
    scene['io_scene_max_source_unit'] = unit_info['unit_name']
    scene['io_scene_max_system_unit_scale'] = unit_info['system_scale']
    scene['io_scene_max_meters_per_unit'] = CURRENT_SOURCE_UNIT_TO_METERS
    scene['io_scene_max_auto_unit_applied'] = bool(
        use_auto_unit and unit_info['detected'])
    scene['io_scene_max_effective_scale'] = effective_scale
    print(
        "\tMAX Units: 1 unit = %.9g %s base unit(s) = %.9g m; "
        "auto conversion %s" % (
            unit_info['system_scale'], unit_info['unit_name'],
            CURRENT_SOURCE_UNIT_TO_METERS,
            'applied' if scene['io_scene_max_auto_unit_applied'] else 'not applied'))
    prepare_generated_procedural_textures(context, SCENE_LIST[0])
    world_descriptor = stage_world_environment(
        context, settings, SCENE_LIST[0])
    report = make_scene(
        context, settings, file_mscale, transform, SCENE_LIST[0])
    if isinstance(world_descriptor, dict):
        dome = world_descriptor.get('vray_dome')
        if isinstance(dome, dict):
            source_name = str(dome.get('source_name') or '')
            helper = next((
                obj for obj in context.scene.objects
                if bool(obj.get('max_light_world_environment', False))
                and (not source_name or obj.name == source_name)
            ), None)
            if helper is not None:
                try:
                    dome['rotation_euler'] = [
                        float(value) for value in
                        helper.matrix_world.to_euler('XYZ')]
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    pass
            context.scene[PENDING_WORLD_ENVIRONMENT_KEY] = json.dumps(
                world_descriptor, ensure_ascii=False)
    return report
    # For debug: Print directory
    # print('Directory', maxfile.direntries[0].kids_dict.keys())


def read(context, filename, mscale, obtypes, search, transform,
         use_auto_unit=True, manual_scale=1.0,
         preserve_original_quad_topology=False):
    if (is_maxfile(filename)):
        # Direct callers do not necessarily pass through ``load``.  Carry the
        # same private marker without modifying their original filter object.
        if preserve_original_quad_topology:
            obtypes = set(obtypes or ())
            obtypes.add(PRESERVE_ORIGINAL_QUAD_TOPOLOGY_TOKEN)
        settings = filename, obtypes, search
        # Always release the Compound File handle before returning.  Windows
        # otherwise keeps an extracted archive's .max file locked and blocks
        # safe post-import temporary-directory cleanup.
        with ImportMaxFile(filename) as maxfile:
            read_class_data(maxfile, filename)
            read_config(maxfile, filename)
            read_directory(maxfile, filename)
            read_class_directory(maxfile, filename)
            read_video_postqueue(maxfile, filename)
            return read_scene(
                context, maxfile, settings, mscale, transform,
                use_auto_unit=use_auto_unit, manual_scale=manual_scale)
    else:
        print("File seems to be no 3D Studio Max file!")
        return {
            'status': 'FAILED',
            'source': os.path.abspath(os.fspath(filename)),
            'source_nodes': 0,
            'created_nodes': 0,
            'created_objects': 0,
            'missing_nodes': [],
            'partial_nodes': [],
            'errors': [{'name': '', 'error': 'not a 3D Studio Max file'}],
        }


_MATLIB_MATERIAL_GUIDS = frozenset({
    0x0002, 0x0006, 0x0200,
    DOUBLE_SIDED_MTL, VTWO_MTL, LAYER_MTL, CORO_RAYSWITCH_MTL,
    CORO_SELECT_MTL,
    VRAY_BLEND_MTL, VRAY_OVERRIDE_MTL, BLEND_MTL, VRAY_MTL_WRAPPER,
    VRAY_MTL, CORO_MTL, PHYS_MTL, RAYT_MTL, SURF_MTL, HAIR_MTL,
    SKIN_MTL, COPHY_MTL, CORO_LIGHT_MTL, VRAY_LIGHT_MTL, SHEL_MTL,
    ARCH_MTL,
})


def _matlib_stream_names(maxfile):
    """Return stream names keyed case-insensitively for a material library."""

    streams = {}
    for entry in getattr(maxfile, 'direntries', ()):
        name = getattr(entry, 'name', '') if entry is not None else ''
        if name:
            folded = str(name).casefold()
            streams.setdefault(folded, str(name))
            if folded.endswith('_compressed'):
                streams.setdefault(
                    folded[:-len('_compressed')], str(name))
    return streams


def _read_matlib_metadata(maxfile, streams):
    """Read named FileAssetMetaData streams shared by MAX scenes and MAT libraries."""

    for key, name in streams.items():
        if not key.startswith('fileassetmetadata'):
            continue
        # FileAssetMetaData2 and FileAssetMetaData3 use MAX's two metadata
        # super-IDs.  Prefer the stream name over its physical OLE SID: a
        # saved .mat may place the stream at a different directory index.
        super_id = 0xB if key.endswith('2') else 0xA
        try:
            return read_chunks(maxfile, name, superId=super_id)
        except (KeyError, OSError, RuntimeError, ValueError, struct.error):
            continue
    return []


def _matlib_material_roots(matlib):
    """Find the material-library entries, keeping their saved order.

    ``MatLib`` contains every map and helper used by the library, not only
    renderable materials.  A MtlBaseLib reference is the authoritative list
    when present.  Older files omit that wrapper, so the fallback keeps only
    supported material nodes which are not children of another material.
    """

    nodes = list(getattr(matlib, 'children', ()))
    candidates = [
        node for node in nodes
        if node is not None and get_guid(node) in _MATLIB_MATERIAL_GUIDS
    ]
    if not candidates:
        return ()

    candidate_ids = {id(node) for node in candidates}
    library_roots = []
    for node in nodes:
        try:
            class_name = get_cls_name(node).strip("'").casefold()
        except (AttributeError, TypeError, ValueError):
            class_name = ''
        # MtlBaseLib uses class 0x3333 in the supplied libraries, but use its
        # readable class name too because plug-in versions can change IDs.
        if get_guid(node) != 0x3333 and 'mtlbaselib' not in class_name:
            continue
        references = [
            *get_references(node),
            *get_reference(node).values(),
        ]
        library_roots.extend(
            reference for reference in references
            if reference is not None and id(reference) in candidate_ids)
    if library_roots:
        seen = set()
        return tuple(
            node for node in library_roots
            if not (id(node) in seen or seen.add(id(node))))

    nested_materials = set()
    for node in candidates:
        nested_materials.update(
            id(reference) for reference in (
                *get_references(node), *get_reference(node).values())
            if reference is not None and id(reference) in candidate_ids)
    roots = [node for node in candidates if id(node) not in nested_materials]
    return tuple(roots or candidates)


def _matlib_entry_name(material, index=0):
    """Return a stable user-facing name for one top-level MAT entry."""

    if material is None:
        return "Material %03d" % (int(index) + 1)
    candidates = []
    for chunk_type in (0x0FA0, 0x5431, 0x4000, 0x100):
        try:
            block = material.get_first(chunk_type)
        except (AttributeError, TypeError, ValueError):
            block = None
        if block is None:
            continue
        try:
            label = block.get_first(0x4001)
            if label is not None:
                candidates.append(getattr(label, 'data', ''))
        except (AttributeError, TypeError, ValueError):
            pass
        try:
            if block.children:
                candidates.append(getattr(block.children[0], 'data', ''))
        except (AttributeError, IndexError, TypeError, ValueError):
            pass
    try:
        candidates.extend((
            get_wrapper_material_name(material),
            get_chunk_display_name(material),
        ))
    except Exception:
        pass
    class_name = str(get_cls_name(material) or '').strip("'\r\n\t ")
    for value in candidates:
        if isinstance(value, bytes):
            value = value.decode('utf-8', 'ignore')
        name = ''.join(
            character for character in str(value or '')
            if character >= ' ' and character != '\x7f').strip()
        if name and name.casefold() != class_name.casefold():
            return _english_material_display_name(name, index)
    return _english_material_display_name(
        class_name, index) if class_name else "Material %03d" % (int(index) + 1)


_MAT_DISPLAY_REPLACEMENTS = (
    ('洋洋彡丶【官网：www.manfanshe123.com】', ''),
    ('【官网：www.manfanshe123.com】', ''),
    ('【新】', ''),
    ('做旧', 'Aged'),
    ('艺术', 'Artistic'),
    ('乳胶漆', 'Latex Paint'),
    ('可改色', 'Recolorable'),
    ('木材', 'Wood'),
    ('地毯', 'Carpet'),
    ('亚麻', 'Linen'),
    ('金属', 'Metal'),
    ('石材', 'Stone'),
    ('墙纸', 'Wallpaper'),
    ('布料', 'Fabric'),
    ('皮革', 'Leather'),
    ('玻璃', 'Glass'),
    ('水泥', 'Concrete'),
    ('瓷砖', 'Tile'),
    ('大理石', 'Marble'),
    ('黑色', 'Black'),
    ('白色', 'White'),
    ('红色', 'Red'),
    ('蓝色', 'Blue'),
    ('绿色', 'Green'),
    ('蓝', 'Blue '),
    ('绿', 'Green '),
)


def _english_material_display_name(value, index=0):
    """Make imported MAT labels concise English without changing file paths."""
    text = str(value or '')
    for source, replacement in _MAT_DISPLAY_REPLACEMENTS:
        text = text.replace(source, replacement)
    # Remove remaining CJK characters and advertisement punctuation.
    text = re.sub(r'[\u3400-\u9fff\uf900-\ufaff]', ' ', text)
    text = re.sub(r'[【】「」『』（）()、，；：:]+', ' ', text)
    text = re.sub(r'[_\-\s]+', ' ', text).strip(' .')
    return text or 'Material %03d' % (int(index) + 1)


def inspect_mat_library(filename):
    """Return top-level MAT entry metadata without creating Blender data."""

    global DLL_DIR_LIST, CLS_DIR3_LIST, SCENE_LIST, META_DATA
    source = os.path.abspath(os.fspath(filename))
    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    if not is_maxfile(source):
        raise ValueError('not a 3ds Max material library: %s' % source)
    previous = (
        DLL_DIR_LIST, CLS_DIR3_LIST, SCENE_LIST,
        globals().get('META_DATA', []),
    )
    try:
        DLL_DIR_LIST = []
        CLS_DIR3_LIST = []
        SCENE_LIST = []
        META_DATA = []
        with ImportMaxFile(source) as maxfile:
            streams = _matlib_stream_names(maxfile)
            matlib_name = streams.get('matlib')
            if not matlib_name:
                raise ValueError('the file does not contain a MatLib stream')
            if 'dlldirectory' in streams:
                read_directory(maxfile, source)
            if ('classdirectory3' in streams or
                    'classdirectory' in streams):
                read_class_directory(maxfile, source)
            SCENE_LIST = read_chunks(maxfile, matlib_name, SceneChunk)
        if not SCENE_LIST:
            return ()
        entries = []
        for index, material in enumerate(
                _matlib_material_roots(SCENE_LIST[0])):
            guid = int(get_guid(material))
            entries.append({
                'index': index,
                'name': _matlib_entry_name(material, index),
                'guid': '0x%016X' % guid,
                'class_name': str(get_cls_name(material) or '').strip(
                    "'\r\n\t "),
            })
        return tuple(entries)
    finally:
        DLL_DIR_LIST, CLS_DIR3_LIST, SCENE_LIST, META_DATA = previous


def _canonical_mat_source_path(value):
    try:
        return os.path.normcase(os.path.abspath(os.fspath(value)))
    except (OSError, TypeError, ValueError):
        return ''


def _mat_import_backend():
    """Return the conversion backend that owns a reusable MAT material."""

    try:
        from .vray_native_import import should_use_vray
        if should_use_vray(getattr(bpy.context, 'scene', None)):
            return 'VRAY'
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        pass
    return 'BLENDER'


def _reusable_mat_material(
        source, library_index, *, backend, preserve_original_gamma_2_2):
    """Find the exact previously imported MAT entry, if it is compatible."""

    source_key = _canonical_mat_source_path(source)
    if not source_key:
        return None
    for material in bpy.data.materials:
        try:
            if not bool(material.get('maxasset_material_asset', False)):
                continue
            candidate = _canonical_mat_source_path(
                material.get('maxasset_source_mat_path', ''))
            if candidate != source_key:
                continue
            if int(material.get('maxasset_material_index', -1)) \
                    != int(library_index):
                continue
            stored_backend = str(material.get(
                'maxasset_material_backend', '') or '').upper()
            if not stored_backend:
                stored_backend = (
                    'VRAY'
                    if bool(material.get('maxasset_vray_native', False))
                    else 'BLENDER')
            if stored_backend != backend:
                continue
            stored_gamma = material.get(
                'maxasset_preserve_original_gamma_2_2', None)
            if stored_gamma is None:
                # Materials imported before this signature existed used the
                # default disabled gamma option.
                stored_gamma = False
            if bool(stored_gamma) != bool(preserve_original_gamma_2_2):
                continue
            return material
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue
    return None


def import_mat_library(filename, *, image_search_root='',
                       use_image_search=True, rename_shader_nodes=True,
                       material_indices=None,
                       preserve_original_gamma_2_2=False,
                       reuse_existing_materials=True):
    """Create Blender materials from a standalone 3ds Max ``.mat`` library.

    This uses the same renderer/material graph decoder as a MAX scene import;
    no installed copy of 3ds Max is involved.  The returned tuple is in the
    library's saved order and remains valid after this function returns.  It
    may be empty for a valid library with no renderable material entries.

    ``image_search_root`` is normally an extracted archive folder.  It is
    searched recursively when ``use_image_search`` is enabled, so bitmap
    dependencies can be restored from ZIP/RAR/7Z material packages.
    """

    global CONFIG, CLS_DATA, DLL_DIR_LIST, CLS_DIR3_LIST, VID_PST_QUE
    global SCENE_LIST, META_DATA, CURRENT_IMAGE_SEARCH_ROOTS
    global CURRENT_GENERATED_PROCEDURAL_MAPS, CURRENT_PROCEDURAL_RESOLUTION
    global CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2
    global CURRENT_SOURCE_UNIT_TO_METERS, CURRENT_TEXTURE_UNIT_TO_BLENDER
    global CURRENT_BUMP_DISTANCE, CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER
    global CURRENT_VRAY_DISTANCE_TO_BLENDER
    global texture_graph_cache, texture_graph_stats, material_cache

    source = os.path.abspath(os.fspath(filename))
    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    if not is_maxfile(source):
        raise ValueError('not a 3ds Max material library: %s' % source)
    import_backend = _mat_import_backend()
    if material_indices is not None:
        material_indices = tuple(material_indices)
    if reuse_existing_materials and material_indices:
        requested_indices = []
        for value in material_indices:
            try:
                index = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if index >= 0 and index not in requested_indices:
                requested_indices.append(index)
        reusable = tuple(
            _reusable_mat_material(
                source,
                index,
                backend=import_backend,
                preserve_original_gamma_2_2=preserve_original_gamma_2_2,
            )
            for index in requested_indices
        )
        if requested_indices and all(reusable):
            # Asset-browser cards always provide their MAT entry index.  This
            # fast path avoids reparsing the library and immediately returns
            # the already built graph during a repeated drag.
            return tuple(dict.fromkeys(reusable))

    # Material decoding relies on module-level scene data.  Keep a complete
    # snapshot so a material import cannot corrupt an active/queued MAX scene
    # import, and use fresh caches so matching Python object IDs never reuse a
    # material from a previous library.
    previous_state = {
        'CONFIG': CONFIG,
        'CLS_DATA': CLS_DATA,
        'DLL_DIR_LIST': DLL_DIR_LIST,
        'CLS_DIR3_LIST': CLS_DIR3_LIST,
        'VID_PST_QUE': VID_PST_QUE,
        'SCENE_LIST': SCENE_LIST,
        'META_DATA': globals().get('META_DATA', []),
        'CURRENT_IMAGE_SEARCH_ROOTS': CURRENT_IMAGE_SEARCH_ROOTS,
        'CURRENT_GENERATED_PROCEDURAL_MAPS': CURRENT_GENERATED_PROCEDURAL_MAPS,
        'CURRENT_PROCEDURAL_RESOLUTION': CURRENT_PROCEDURAL_RESOLUTION,
        'CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2': (
            CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2),
        'CURRENT_SOURCE_UNIT_TO_METERS': CURRENT_SOURCE_UNIT_TO_METERS,
        'CURRENT_TEXTURE_UNIT_TO_BLENDER': CURRENT_TEXTURE_UNIT_TO_BLENDER,
        'CURRENT_BUMP_DISTANCE': CURRENT_BUMP_DISTANCE,
        'CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER': (
            CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER),
        'CURRENT_VRAY_DISTANCE_TO_BLENDER': CURRENT_VRAY_DISTANCE_TO_BLENDER,
        'texture_graph_cache': texture_graph_cache,
        'texture_graph_stats': texture_graph_stats,
        'material_cache': material_cache,
    }
    materials_before = set(bpy.data.materials)
    temp_mesh = bpy.data.meshes.new('__MaxAsset_MatLib_TemporaryMesh__')
    temp_object = bpy.data.objects.new(
        '__MaxAsset_MatLib_TemporaryObject__', temp_mesh)
    imported = []
    success = False

    try:
        CONFIG = []
        CLS_DATA = []
        DLL_DIR_LIST = []
        CLS_DIR3_LIST = []
        VID_PST_QUE = []
        SCENE_LIST = []
        META_DATA = []
        texture_graph_cache = {}
        texture_graph_stats = {}
        material_cache = {}
        CURRENT_GENERATED_PROCEDURAL_MAPS = {}
        CURRENT_PROCEDURAL_RESOLUTION = 2048
        CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2 = bool(
            preserve_original_gamma_2_2)
        # Material libraries do not contain scene-unit settings.  Use the
        # importer defaults, which correspond to MAX's common millimetre
        # system units and keep procedural/bump scaling deterministic.
        CURRENT_SOURCE_UNIT_TO_METERS = 0.001
        CURRENT_TEXTURE_UNIT_TO_BLENDER = 0.001
        CURRENT_BUMP_DISTANCE = 0.001
        CURRENT_RENDERER_BUMP_DISTANCE_TO_BLENDER = 0.001
        CURRENT_VRAY_DISTANCE_TO_BLENDER = 0.001
        CURRENT_IMAGE_SEARCH_ROOTS = (
            (os.path.abspath(os.fspath(image_search_root)),)
            if image_search_root else ())
        from .material_graph import clear_image_locator_cache
        clear_image_locator_cache()

        with ImportMaxFile(source) as maxfile:
            streams = _matlib_stream_names(maxfile)
            matlib_name = streams.get('matlib')
            if not matlib_name:
                raise ValueError('the file does not contain a MatLib stream')
            if 'classdata' in streams:
                read_class_data(maxfile, source)
            if 'dlldirectory' in streams:
                read_directory(maxfile, source)
            if ('classdirectory3' in streams or
                    'classdirectory' in streams):
                read_class_directory(maxfile, source)
            META_DATA = _read_matlib_metadata(maxfile, streams)
            SCENE_LIST = read_chunks(maxfile, matlib_name, SceneChunk)

        if not SCENE_LIST:
            return ()
        roots = tuple(_matlib_material_roots(SCENE_LIST[0]))
        indexed_roots = tuple(enumerate(roots))
        if material_indices is not None:
            requested = []
            seen_indices = set()
            for value in material_indices:
                try:
                    index = int(value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if (0 <= index < len(roots) and
                        index not in seen_indices):
                    requested.append((index, roots[index]))
                    seen_indices.add(index)
            indexed_roots = tuple(requested)

        for library_index, root in indexed_roots:
            if reuse_existing_materials:
                reusable = _reusable_mat_material(
                    source,
                    library_index,
                    backend=import_backend,
                    preserve_original_gamma_2_2=(
                        preserve_original_gamma_2_2),
                )
                if reusable is not None:
                    if reusable not in imported:
                        imported.append(reusable)
                    continue
            first_slot = len(temp_mesh.materials)
            result = adjust_material(
                source, bool(use_image_search), temp_object, root)
            slots = list(temp_mesh.materials[first_slot:])
            for material in slots:
                if material is not None and material not in imported:
                    imported.append(material)
            if result is not None and result not in imported:
                imported.append(result)
            if result is not None:
                try:
                    display_name = _english_material_display_name(
                        _matlib_entry_name(root, library_index), library_index)
                    result.name = display_name
                    result['maxasset_material_index'] = int(library_index)
                    result['maxasset_material_name'] = display_name
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    pass

        # Some renderer wrapper graphs create an auxiliary material without a
        # slot.  Keep it rather than leaking it as an inaccessible datablock.
        for material in bpy.data.materials:
            if material not in materials_before and material not in imported:
                imported.append(material)

        for material in imported:
            try:
                material.use_fake_user = True
                material['maxasset_material_asset'] = True
                material['maxasset_source_mat_path'] = source
                material['maxasset_source_format'] = '3DSMAX_MAT'
                material['maxasset_material_backend'] = import_backend
                material['maxasset_preserve_original_gamma_2_2'] = bool(
                    preserve_original_gamma_2_2)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
        created_materials = tuple(
            material for material in imported
            if material not in materials_before)
        if not rename_shader_nodes:
            _restore_blender_shader_node_names(created_materials)
        # MAT libraries bypass the scene-import finalizer. Convert their new
        # materials here only when the active Render Engine is V-Ray.
        try:
            from .vray_native_import import convert_imported_data
            convert_imported_data(
                bpy.context.scene, materials=created_materials)
        except (ImportError, RuntimeError, TypeError, ValueError) as exc:
            print('\tV-Ray material-library conversion skipped: %s' % exc)
        success = True
        return tuple(imported)
    finally:
        # The temporary object is deliberately never linked to a collection;
        # remove both datablocks so importing a material never changes the
        # scene or leaves hidden meshes behind.
        try:
            bpy.data.objects.remove(temp_object, do_unlink=True)
        except (ReferenceError, RuntimeError, TypeError):
            pass
        try:
            if temp_mesh.users == 0:
                bpy.data.meshes.remove(temp_mesh)
        except (ReferenceError, RuntimeError, TypeError):
            pass
        if not success:
            # Failure must not leave newly-created, unassigned materials in
            # the file.  Images are retained only when a surviving material
            # references them, which mirrors Blender's normal cleanup rules.
            for material in tuple(bpy.data.materials):
                if material not in materials_before and material.users == 0:
                    try:
                        bpy.data.materials.remove(material)
                    except (ReferenceError, RuntimeError, TypeError):
                        pass
        # MAT libraries never create the scene-import evaluation collection.
        # Releasing it here can destroy a MAX import's shared evaluation scene
        # while Blender is rebuilding the dependency graph (notably when a
        # material is dropped from the browser).  Scene imports release their
        # own evaluation resources in read()/the import operator instead.
        for key, value in previous_state.items():
            globals()[key] = value


def _aggregate_import_reports(file_reports):
    missing_nodes = [
        item for report in file_reports if report
        for item in report.get('missing_nodes', [])]
    partial_nodes = [
        item for report in file_reports if report
        for item in report.get('partial_nodes', [])]
    errors = [
        item for report in file_reports if report
        for item in report.get('errors', [])]
    failed = any(
        report and report.get('status') == 'FAILED' for report in file_reports)
    partial = any(
        report and report.get('status') == 'PARTIAL' for report in file_reports)
    return {
        'status': 'FAILED' if failed else ('PARTIAL' if partial else 'FINISHED'),
        'files': file_reports,
        'source_nodes': sum(
            report.get('source_nodes', 0) for report in file_reports if report),
        'created_nodes': sum(
            report.get('created_nodes', 0) for report in file_reports if report),
        'created_objects': sum(
            report.get('created_objects', 0) for report in file_reports if report),
        'missing_nodes': missing_nodes,
        'partial_nodes': partial_nodes,
        'errors': errors,
    }


def _restore_blender_shader_node_names(data_blocks):
    """Restore Blender's native titles in newly imported shader node trees.

    MAX material and map names remain available in the imported data and node
    custom properties.  This only removes the importer-facing labels/names
    from node instances when the user asks for Blender's standard node names.
    """

    restored = 0
    for data_block in data_blocks:
        tree = getattr(data_block, 'node_tree', None)
        if tree is None:
            continue
        nodes = list(tree.nodes)
        native_names = []
        for node in nodes:
            rna = getattr(node, 'bl_rna', None)
            native_name = str(getattr(rna, 'name', '') or '')
            if not native_name:
                native_name = str(getattr(node, 'bl_label', '') or '')
            native_names.append(native_name)
            try:
                node.label = ''
            except (AttributeError, RuntimeError, TypeError):
                pass

        # Free every importer-defined name before assigning native names so
        # Blender can generate its normal .001/.002 suffixes deterministically.
        for index, node in enumerate(nodes):
            try:
                node.name = '__MAX_TMP_%06d' % index
            except (AttributeError, RuntimeError, TypeError):
                pass
        for node, native_name in zip(nodes, native_names):
            if not native_name:
                continue
            try:
                node.name = native_name
                restored += 1
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
    return restored


DEFAULT_SMOOTH_ANGLE = math.radians(30.0)
MAX_SMOOTHING_NODE_GROUP = 'Set Shade Normal'
MAX_SMOOTHING_NODE_GROUP_VERSION = 5
MAX_SMOOTHING_NODE_GROUP_RESOURCE = os.path.join(
    os.path.dirname(__file__), 'resources', 'set_shade_normal.blend')
MAX_SMOOTHING_NODE_GROUP_RESOURCE_ID = 'set_shade_normal_v1'


def _is_max_smoothing_group(node_group, method=None):
    if node_group is None:
        return False
    try:
        valid = (
            node_group.bl_idname == 'GeometryNodeTree'
            and bool(node_group.get('io_scene_max_smoothing_groups', False))
            and int(node_group.get(
                'io_scene_max_smoothing_groups_version', 0))
            >= MAX_SMOOTHING_NODE_GROUP_VERSION
            and node_group.get('maxasset_resource_id')
            == MAX_SMOOTHING_NODE_GROUP_RESOURCE_ID)
        return valid and (
            method is None
            or node_group.get('io_scene_max_smoothing_method') == method)
    except (AttributeError, ReferenceError, TypeError):
        return False


def _load_max_smoothing_group():
    """Load the bundled smooth/flat MAX smoothing-group modifier."""

    desired_method = 'EDGE_BOUNDARY'
    existing = next((
        candidate for candidate in bpy.data.node_groups
        if _is_max_smoothing_group(candidate, desired_method)
    ), None)
    if existing is not None:
        return existing
    if not os.path.isfile(MAX_SMOOTHING_NODE_GROUP_RESOURCE):
        print(
            '\tSetShadeNormalResourceWarning: bundled resource not found: '
            + MAX_SMOOTHING_NODE_GROUP_RESOURCE)
        return None
    loaded_groups = []
    try:
        with bpy.data.libraries.load(
                MAX_SMOOTHING_NODE_GROUP_RESOURCE,
                link=False) as (source, target):
            if MAX_SMOOTHING_NODE_GROUP not in source.node_groups:
                print(
                    '\tSetShadeNormalResourceWarning: node group not found '
                    'in bundled resource')
                return None
            target.node_groups = [MAX_SMOOTHING_NODE_GROUP]
            loaded_groups = target.node_groups
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print('\tSetShadeNormalResourceWarning: %s' % exc)
        return None

    group = loaded_groups[0] if loaded_groups else None
    if not _is_max_smoothing_group(group, desired_method):
        try:
            if group is not None and group.users == 0:
                bpy.data.node_groups.remove(group)
        except (AttributeError, ReferenceError, RuntimeError):
            pass
        return None
    try:
        if getattr(group, 'asset_data', None) is not None:
            group.asset_clear()
        group.use_fake_user = True
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    return group


def _apply_max_smoothing_group_modifier(obj):
    node_group = _load_max_smoothing_group()
    if node_group is None:
        return False
    try:
        modifier = next((
            candidate for candidate in obj.modifiers
            if candidate.type == 'NODES' and _is_max_smoothing_group(
                getattr(candidate, 'node_group', None))
        ), None)
        if modifier is None:
            modifier = obj.modifiers.new(
                name=MAX_SMOOTHING_NODE_GROUP, type='NODES')
        else:
            modifier.name = MAX_SMOOTHING_NODE_GROUP
        modifier.node_group = node_group
        obj['max_smoothing_group_modifier'] = True
        obj['max_smoothing_method'] = node_group.get(
            'io_scene_max_smoothing_method', 'EDGE_BOUNDARY')
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return False


def _smooth_by_angle_interface_socket(node_group, socket_name):
    """Return one named input from a Geometry Nodes group interface."""

    try:
        items = node_group.interface.items_tree
    except (AttributeError, ReferenceError):
        return None
    for item in items:
        try:
            if (
                    item.item_type == 'SOCKET'
                    and item.in_out == 'INPUT'
                    and item.name == socket_name):
                return item
        except (AttributeError, ReferenceError):
            continue
    return None


def _is_smooth_by_angle_group(node_group):
    if node_group is None:
        return False
    try:
        if node_group.bl_idname != 'GeometryNodeTree':
            return False
    except (AttributeError, ReferenceError):
        return False
    return (
        _smooth_by_angle_interface_socket(node_group, 'Angle') is not None
        and _smooth_by_angle_interface_socket(
            node_group, 'Ignore Sharpness') is not None
    )


def _load_smooth_by_angle_group():
    """Load Blender's bundled Smooth by Angle modifier node group once."""

    existing = bpy.data.node_groups.get('Smooth by Angle')
    if _is_smooth_by_angle_group(existing):
        return existing

    candidates = []
    for resource_kind in ('LOCAL', 'SYSTEM'):
        try:
            resource_root = bpy.utils.resource_path(resource_kind)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            continue
        if not resource_root:
            continue
        assets_root = Path(resource_root) / 'datafiles' / 'assets'
        for relative_path in (
                Path('nodes') / 'geometry_nodes_essentials.blend',
                Path('geometry_nodes') / 'smooth_by_angle.blend'):
            candidate = assets_root / relative_path
            if candidate not in candidates:
                candidates.append(candidate)

    for library_path in candidates:
        if not library_path.is_file():
            continue
        try:
            with bpy.data.libraries.load(
                    str(library_path), link=False,
                    assets_only=True) as (source, target):
                if 'Smooth by Angle' not in source.node_groups:
                    continue
                target.node_groups = ['Smooth by Angle']
            loaded = target.node_groups[0] if target.node_groups else None
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            print('\tSmoothByAngleAssetWarning: %s' % exc)
            continue
        if _is_smooth_by_angle_group(loaded):
            return loaded
    return None


def _set_geometry_nodes_modifier_input(
        modifier, node_group, socket_name, value):
    """Set a Geometry Nodes input in both Blender 4.x and 5.x APIs."""

    socket = _smooth_by_angle_interface_socket(node_group, socket_name)
    if socket is None:
        return False
    identifier = str(getattr(socket, 'identifier', '') or '')
    if not identifier:
        return False

    # Blender 5.2 exposes modifier inputs through a typed RNA interface.
    try:
        inputs = modifier.properties.inputs
        setting = getattr(inputs, identifier)
        setting.value = value
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass

    # Blender 4.5-5.1 stores the same sockets as modifier ID properties.
    try:
        modifier[identifier] = value
        use_attribute = identifier + '_use_attribute'
        if use_attribute in modifier:
            modifier[use_attribute] = False
        return True
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False


def _remove_import_smoothing_modifiers(obj, max_groups=False, angle=False):
    """Remove a stale smoothing mode before installing the other one."""

    removed = 0
    try:
        modifiers = list(obj.modifiers)
    except (AttributeError, ReferenceError):
        return removed
    for modifier in modifiers:
        try:
            if modifier.type != 'NODES':
                continue
            node_group = getattr(modifier, 'node_group', None)
            matches = (
                (max_groups and _is_max_smoothing_group(node_group))
                or (angle and _is_smooth_by_angle_group(node_group)
                    and getattr(node_group, 'name', '').split('.')[0]
                    == 'Smooth by Angle'))
            if matches:
                obj.modifiers.remove(modifier)
                removed += 1
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    return removed


def _set_mesh_faces_smooth(mesh):
    """Prepare base face shading for Blender's Smooth by Angle asset."""

    try:
        polygons = mesh.polygons
        count = len(polygons)
    except (AttributeError, ReferenceError, TypeError):
        return False
    if count:
        try:
            polygons.foreach_set(
                'use_smooth', array.array('b', [1]) * count)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            try:
                for polygon in polygons:
                    polygon.use_smooth = True
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                return False
    try:
        mesh.update()
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    return True


def apply_smooth_by_angle(
        context, objects, angle=DEFAULT_SMOOTH_ANGLE):
    """Add Blender's non-destructive Smooth by Angle modifier to meshes.

    The bundled Geometry Nodes asset keeps the requested angle live and does
    not write new Sharp Edge marks into imported mesh data.  Blender's asset
    operates on smooth-shaded faces, so angle-fallback meshes are marked Shade
    Smooth once before the modifier is evaluated.  One shared native node
    group is reused by every imported object.
    """

    del context

    targets = []
    seen = set()
    for obj in objects:
        try:
            if (
                    id(obj) in seen
                    or obj.type != 'MESH'
                    or obj.data is None
                    or bool(obj.get('max_shared_instance_proxy', False))):
                continue
        except (AttributeError, ReferenceError):
            continue
        seen.add(id(obj))
        try:
            if bool(obj.data.get(MAX_SMOOTHING_APPLIED, False)):
                use_angle_fallback = fully_split_groups_use_angle_fallback(
                    len(obj.data.polygons),
                    len(obj.data.edges),
                    obj.data.get(
                        'max_smoothing_group_nonzero_faces', 0),
                    obj.data.get(
                        'max_smoothing_group_boundary_edges', 0),
                )
                if use_angle_fallback:
                    # Fully split groups are equivalent to flat shading and
                    # cannot smooth near-coplanar seams. Keep the source
                    # attributes for inspection, but let an editable native
                    # Shade Smooth + Smooth by Angle stack own the result.
                    _remove_import_smoothing_modifiers(
                        obj, max_groups=True)
                    obj['max_smoothing_source'] = (
                        'ANGLE_FALLBACK_FULLY_SPLIT')
                    obj['max_smoothing_angle_fallback'] = True
                    targets.append(obj)
                    continue
                # The face masks and flat boundaries were already prepared
                # when the mesh was created or replayed.
                # Rebuilding them here doubled smoothing time on every import.
                _remove_import_smoothing_modifiers(obj, angle=True)
                if _apply_max_smoothing_group_modifier(obj):
                    obj['max_smoothing_source'] = 'SMOOTHING_GROUPS'
                    obj['max_smoothing_angle_fallback'] = False
                    continue
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError) as exc:
            print('\tSmoothingGroupRestoreWarning: %s' % exc)
        # All-zero masks mean that the object has no effective MAX smoothing
        # group. Remove a modifier left by an earlier topology stage and let
        # the user's configured angle determine smooth versus flat faces.
        _remove_import_smoothing_modifiers(obj, max_groups=True)
        obj['max_smoothing_source'] = 'ANGLE_FALLBACK'
        obj['max_smoothing_angle_fallback'] = True
        targets.append(obj)
    if not targets:
        return 0

    node_group = _load_smooth_by_angle_group()
    if node_group is None:
        print(
            '\tSmoothByAngleAssetWarning: Blender bundled asset not found; '
            'no modifier was added')
        return 0

    processed = 0
    smoothed_meshes = set()
    for obj in targets:
        try:
            modifier = next((
                candidate for candidate in obj.modifiers
                if (
                    candidate.type == 'NODES'
                    and _is_smooth_by_angle_group(
                        getattr(candidate, 'node_group', None))
                    and getattr(candidate.node_group, 'name', '').split('.')[0]
                        == 'Smooth by Angle'
                )
            ), None)
            if modifier is None:
                modifier = obj.modifiers.new(
                    name='Smooth by Angle', type='NODES')
                modifier.node_group = node_group
            angle_set = _set_geometry_nodes_modifier_input(
                modifier, modifier.node_group, 'Angle', float(angle))
            sharpness_set = _set_geometry_nodes_modifier_input(
                modifier, modifier.node_group, 'Ignore Sharpness', False)
            if not angle_set or not sharpness_set:
                print(
                    '\tSmoothByAngleInputWarning: could not set all inputs '
                    'on %s' % obj.name)
            mesh_key = id(obj.data)
            if mesh_key not in smoothed_meshes:
                if not _set_mesh_faces_smooth(obj.data):
                    print(
                        '\tSmoothByAngleShadeWarning: could not set Shade '
                        'Smooth on %s' % obj.name)
                else:
                    smoothed_meshes.add(mesh_key)
            processed += 1
        except (AttributeError, ReferenceError, RuntimeError, TypeError) as exc:
            print('\tSmoothByAngleWarning: %s' % exc)
    return processed


def load(operator, context, files=[], directory="", filepath="", scale_objects=1.0,
         use_auto_unit=True, use_collection=False, rename_shader_nodes=True,
         use_image_search=True, image_search_root="",
         object_filter=None, use_apply_matrix=True, global_matrix=None,
         smooth_angle=DEFAULT_SMOOTH_ANGLE,
         preserve_original_quad_topology=False,
         preserve_original_gamma_2_2=False):
    global CURRENT_IMAGE_SEARCH_ROOTS, CURRENT_GENERATED_PROCEDURAL_MAPS
    global CURRENT_PROCEDURAL_RESOLUTION
    global CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2
    global LAST_IMPORT_REPORT
    global deferred_boolean_modifiers, deferred_modifier_stacks
    global deferred_camera_targets, deferred_path_deform_modifiers
    global deferred_morpher_channels, deferred_scene_constraints
    global geometry_instance_cache, geometry_reference_cache

    previous_search_roots = CURRENT_IMAGE_SEARCH_ROOTS
    previous_preserve_original_gamma_2_2 = (
        CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2)
    objects_before = set(bpy.data.objects)
    materials_before = set(bpy.data.materials)
    lights_before = set(bpy.data.lights)
    CURRENT_IMAGE_SEARCH_ROOTS = (
        (os.path.abspath(os.fspath(image_search_root)),)
        if image_search_root else ()
    )
    CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2 = bool(
        preserve_original_gamma_2_2)

    parent_dict.clear()
    matrix_dict.clear()
    texture_graph_cache.clear()
    texture_graph_stats.clear()
    material_cache.clear()
    deferred_boolean_modifiers.clear()
    deferred_modifier_stacks.clear()
    deferred_camera_targets.clear()
    deferred_path_deform_modifiers.clear()
    deferred_morpher_channels.clear()
    deferred_scene_constraints.clear()
    geometry_instance_cache.clear()
    geometry_reference_cache.clear()
    from .material_graph import clear_image_locator_cache
    clear_image_locator_cache()
    from .conversion_backend import release_native_evaluation_scene
    release_native_evaluation_scene()

    if context.window is not None:
        context.window.cursor_set('WAIT')
    mscale = mathutils.Matrix.Scale(scale_objects, 4)
    if global_matrix is not None:
        mscale = global_matrix @ mscale

    if not object_filter:
        object_filter = {
            'MATERIAL', 'UV', 'PRIMITIVE', 'EMPTY', 'ARMATURE', 'LIGHT',
            'CAMERA',
        }
    # The existing Editable Poly decoder recognises this internal filter token
    # and emits MAX's original polygon loops instead of their display
    # triangulation.  Keep it here at the public loader boundary so direct,
    # archive, worker and cached imports all obey the same user option without
    # widening the long-lived ``settings`` tuple used by geometry code.
    object_filter = set(object_filter)
    if preserve_original_quad_topology:
        object_filter.add(PRESERVE_ORIGINAL_QUAD_TOPOLOGY_TOKEN)
    else:
        object_filter.discard(PRESERVE_ORIGINAL_QUAD_TOPOLOGY_TOKEN)

    default_layer = context.view_layer.active_layer_collection.collection

    if not len(files):
        files = [Path(filepath)]
        directory = Path(filepath).parent

    file_reports = []
    try:
        for fl in files:
            source_path = os.path.join(directory, fl.name)
            if use_collection:
                collection = bpy.data.collections.new(Path(fl.name).stem)
                context.scene.collection.children.link(collection)
                context.view_layer.active_layer_collection = (
                    context.view_layer.layer_collection.children[collection.name])
            try:
                geometry_instance_cache.clear()
                geometry_reference_cache.clear()
                file_reports.append(read(
                    context, source_path, mscale,
                    obtypes=object_filter, search=use_image_search,
                    transform=use_apply_matrix, use_auto_unit=use_auto_unit,
                    manual_scale=scale_objects))
            except Exception as exc:
                file_reports.append({
                    'status': 'FAILED',
                    'source': os.path.abspath(os.fspath(source_path)),
                    'source_nodes': 0,
                    'created_nodes': 0,
                    'created_objects': 0,
                    'missing_nodes': [],
                    'partial_nodes': [],
                    'errors': [{
                        'name': '',
                        'error': '%s: %s' % (type(exc).__name__, exc),
                    }],
                })
                LAST_IMPORT_REPORT = _aggregate_import_reports(file_reports)
                context.scene['io_scene_max_last_import_report'] = json.dumps(
                    LAST_IMPORT_REPORT, ensure_ascii=False)
                raise
    finally:
        release_native_evaluation_scene()
        parent_dict.clear()
        matrix_dict.clear()
        deferred_boolean_modifiers.clear()
        deferred_modifier_stacks.clear()
        deferred_camera_targets.clear()
        deferred_path_deform_modifiers.clear()
        deferred_morpher_channels.clear()
        deferred_scene_constraints.clear()
        geometry_instance_cache.clear()
        geometry_reference_cache.clear()
        CURRENT_IMAGE_SEARCH_ROOTS = previous_search_roots
        CURRENT_PRESERVE_ORIGINAL_GAMMA_2_2 = (
            previous_preserve_original_gamma_2_2)
        CURRENT_GENERATED_PROCEDURAL_MAPS = {}
        CURRENT_PROCEDURAL_RESOLUTION = 2048

        active = context.view_layer.layer_collection.children.get(
            default_layer.name)
        if active is not None:
            context.view_layer.active_layer_collection = active

        if context.window is not None:
            context.window.cursor_set('DEFAULT')

        new_materials = [
            material for material in bpy.data.materials
            if material not in materials_before
        ]
        new_objects = [
            obj for obj in bpy.data.objects
            if obj not in objects_before
        ]
        if not rename_shader_nodes:
            _restore_blender_shader_node_names([
                *new_materials,
                *(light for light in bpy.data.lights
                  if light not in lights_before),
            ])

        # The current Scene Render Engine is the only backend switch. V-Ray
        # scenes receive native V-Ray material/light/camera data; every other
        # engine retains the existing Blender conversion unchanged.
        try:
            from .vray_native_import import convert_imported_data
            vray_report = convert_imported_data(
                context.scene,
                objects=new_objects,
                materials=new_materials,
            )
            if vray_report.get('active'):
                print(
                    '\tV-Ray native conversion: %d material(s), %d light(s), '
                    '%d camera(s), %d material fallback(s)' % (
                        vray_report['materials'], vray_report['lights'],
                        vray_report['cameras'],
                        vray_report['material_fallbacks']))
        except (ImportError, RuntimeError, TypeError, ValueError) as exc:
            print('\tV-Ray native conversion skipped: %s' % exc)

        apply_smooth_by_angle(
            context,
            new_objects,
            smooth_angle,
        )

        # The public Node Arrange operator needs a foreground Node Editor and a
        # real redraw.  Queueing here lets the UI timer run after this importer
        # returns; background workers persist a pending marker for append-time.
        from .node_arrange_bridge import queue_materials
        queue_materials(
            material for material in new_materials
            if not bool(material.get('maxasset_vray_native', False))
        )

    LAST_IMPORT_REPORT = _aggregate_import_reports(file_reports)
    context.scene['io_scene_max_last_import_report'] = json.dumps(
        LAST_IMPORT_REPORT, ensure_ascii=False)

    if LAST_IMPORT_REPORT.get('status') == 'PARTIAL':
        missing_count = len(LAST_IMPORT_REPORT.get('missing_nodes', ()))
        partial_count = len(LAST_IMPORT_REPORT.get('partial_nodes', ()))
        error_count = len(LAST_IMPORT_REPORT.get('errors', ()))
        details = []
        if missing_count:
            details.append('%d missing' % missing_count)
        if partial_count:
            details.append('%d partial object conversion(s)' % partial_count)
        if error_count:
            details.append('%d error(s)' % error_count)
        try:
            operator.report(
                {'WARNING'},
                'MAX import completed with ' + ', '.join(details),
            )
        except (AttributeError, RuntimeError, TypeError):
            pass

    return {'FINISHED'}


def get_last_import_report():
    """Return a copy-friendly structured result for background/UI callers."""
    return json.loads(json.dumps(LAST_IMPORT_REPORT, ensure_ascii=False))
