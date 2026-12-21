# SPDX-License-Identifier: GPL-3.0-or-later
"""Dedicated native V-Ray for Blender importer for MaxAsset.

The module deliberately has no registration side effects and never enables
V-Ray itself.  MaxAsset selects this backend only when the target scene's
active render engine is V-Ray; every other engine keeps the normal Blender
material/light/camera/world conversion path.
"""

from __future__ import annotations

import atexit
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
from typing import Iterable

import bpy
from bpy.app.handlers import persistent


VRAY_ENGINE_IDS = frozenset({
    "VRAY_RENDER",
    "VRAY_RENDER_PREVIEW",
    "VRAY_RENDER_RT",
    "VRAY_RENDERER",
})
# This value is part of the persistent background-transfer cache signature.
# Bump it whenever native V-Ray node topology, socket names or link-repair
# ordering changes.  A transfer .blend made by an older graph builder can be
# technically valid yet contain disconnected dynamic V-Ray sockets, so using
# it again after a converter upgrade would preserve the defect.
# Schema 2 added serialized, append-time dynamic-socket repair. Schema 3 marks
# newly generated native graphs with the current V-Ray scene-upgrade version
# and finalizes all dynamic inputs before linking. Older transfers can be
# destructively processed by V-Ray's legacy node migration scripts.
# Schema 4 targets ColorCorrection's public COLOR_TEXTURE meta socket rather
# than its suppressed raw texture_map property socket. Schema 5 adds direct
# native wrapper/Corona Physical graphs and omits redundant identity UVW
# generators, so older V-Ray transfer caches must rebuild once. Schema 6
# removes duplicate Gradient Ramp helpers. Schema 7 replaces MultiMap/UVW
# Randomizer fallbacks with native dynamic V-Ray graph topology. Schema 8
# builds V-Ray/Corona light materials with BRDFLight instead of generic
# VRayMtl self-illumination. Schema 9 adds direct native nodes for MAX RGB
# Tint, Vertex Color and Wire/CoronaWire. Schema 10 synchronizes V-Ray Color
# Ramp point sockets before linking mapped gradient stops and records every
# dynamic target by its stable ``Point N`` name. Schema 11 routes MAX Color,
# VRayColor and colour arithmetic through TexAColorOp's permanent ``Result``
# socket. V-Ray removes links from optional outputs such as ``Result A`` when
# it rebuilds their visibility, so older native graph caches must rebuild.
# Schema 12 converts MAX/Corona Bitmap Input Gamma to BitmapBuffer's inverse
# correction exponent. MAX stores 2.2 for a gamma-encoded bitmap, whereas
# V-Ray BitmapBuffer expects 1 / 2.2 to remove that encoding. Schema 13 keeps
# linked V-Ray inputs enabled and visible. V-Ray can retain a valid RNA link
# while disabling its target socket (notably TexNoiseMax Color 1/2), which
# makes Blender hide the noodle and presents a false disconnect. Schema 15
# maps Corona Physical volumetric absorption directly to V-Ray's Fog Color
# meta socket and converts Corona attenuation distance to V-Ray Depth (cm).
# Schema 16 applies the established Corona volume-density calibration to
# native V-Ray Fog Depth and folds constant absorption maps into Fog Color;
# V-Ray GPU does not support the separate fog_color_tex plug-in path. Schema
# 17 preserves MAX Color Correction's resolved Channels/Rewire selectors.
# Schema 18 restores Corona/standard Bitmap crop and placement through the
# native V-Ray TexBitmap controls instead of silently discarding the saved
# U/V/W/H rectangle. Schema 19 materializes packed native V-Ray archive
# images to a disposable session path, because V-Ray's Asset Lister treats a
# packed image with a deleted archive filepath as missing. Schema 20 restores
# VRayBlendMtl's reference-10 first coat mask; older native transfer caches
# skipped that mask and shifted all later coat masks by one slot. Schema 21
# preserves opaque alpha on constant MAX/Corona colours, honours
# CoronaNormal's Add Gamma To Input switch for direct bitmap normal maps and
# keeps roughness/glossiness control maps in their authored data domain.
# Schema 22 fixes AColorOp swatches (V-Ray expects an ACOLOR/RGBA value),
# rebuilds MAX Advanced Color Correction as explicit native math, and applies
# raw decoding only to authored normal/bump data instead of glossiness maps.
# Schema 23 preserves Corona Legacy's separate Fresnel/Refraction IOR maps
# and supplies its parent IOR to the separate native Falloff graph.
# Schema 24 corrects native TexColorCorrect's Advanced Gamma divisor and
# bypasses TexMix for fully mapped MAX Falloff sides.  Both alter an existing
# graph's evaluated colour, so cached background-transfer .blend files must
# be rebuilt instead of being appended unchanged. Schema 25 converts the MAX
# material bump multiplier to BRDFVRayMtl's distance domain and keeps that
# multiplier out of the native TexNormalBump leaf, removing a 100x distance
# error and a second application of the same material amount. Schema 26 reads
# VRay2SidedMtl's authored translucency colour instead of mistaking its front
# material reference for a scalar 50% translucency value. Schema 27 decodes
# direct Standard/VRayMtl colour-picker swatches from saved sRGB into the
# scene-linear values required by Blender and native V-Ray colour sockets.
# Schema 28 keeps VRayNormalMap's unitless 1000-point Strength conversion
# separate from the height-bump percentage and physical Distance conversion.
# Schema 29 restores Corona Legacy material swatches in scene-linear space,
# keeps its black Diffuse lobe independent from Refraction, and maps its
# Absorption Color/Distance to native V-Ray fog instead of dropping the tint;
# paired VRayMtl files also retain their saved Fog Color and multiplier.
# Schema 30 exposes V-Ray's shipped TexCompMax descriptor as a private native
# node and maps Source A/Source B/operator/mix amount one-to-one, replacing the
# former TexAColorOp + TexMix approximation in cached native graphs.
VRAY_GRAPH_CACHE_SCHEMA = 36
VRAY_INTEGRATION_VERSION = 28
CORONA_FOG_DENSITY_CALIBRATION = 0.01
VRAY_NATIVE_BRDF_BUMP_DISTANCE = 0.01
_VRAY_LINK_BINDINGS_KEY = "maxasset_vray_link_bindings"
_VRAY_LINK_REPAIR_TIMERS = set()
_PREVIOUS_VRAY_LINK_WATCHDOG = globals().get("_vray_link_watchdog")
_VRAY_SESSION_IMAGE_DIRECTORY = None
_VRAY_SESSION_ATEXIT_REGISTERED = globals().get(
    "_VRAY_SESSION_ATEXIT_REGISTERED", False)
_TEX_COMP_MAX_NODE_TYPE = "MaxAssetVRayNodeTexCompMax"
_TEX_COMP_MAX_NODE_CLASS = globals().get("_TEX_COMP_MAX_NODE_CLASS")


def _resolve_input(node, attr="", input_name=""):
    """Resolve a V-Ray input after a dynamic node-layout refresh."""

    socket = _input_by_attr(node, attr) if attr else None
    if socket is None and input_name:
        try:
            socket = node.inputs.get(input_name)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            socket = None
    return socket


def _resolve_output(node, socket_name="", semantic="color"):
    # TexAColorOp always owns one permanent ``Result`` output whose value is
    # selected by ``mode``.  Its named operation outputs are optional UI
    # sockets; V-Ray explicitly removes their links when those sockets are
    # hidden.  Redirect bindings written by older MaxAsset versions to the
    # permanent output so opening an old .blend also migrates them safely.
    if getattr(node, "bl_idname", "") == "VRayNodeTexAColorOp" and str(
            socket_name or "").casefold() in {
                "result a", "result b", "product", "sum", "difference",
                "absolute difference", "division", "power", "minimum",
                "maximum", "average", "lower intensity color",
                "greater intensity color", "sin", "cos", "tan", "asin",
                "acos", "atan", "atan2", "abs", "ceil", "exp", "floor",
                "log", "log10", "sqrt", "fmod",
            }:
        try:
            permanent = node.outputs.get("Result")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            permanent = None
        if permanent is not None:
            return permanent
    try:
        socket = node.outputs.get(socket_name) if socket_name else None
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        socket = None
    if socket is not None:
        return socket
    return _node_output(
        node,
        "Float" if semantic == "value" else "Color",
        "Result", "Result A")


def _ensure_dynamic_input(node, socket_name):
    """Recreate a persisted V-Ray dynamic input removed from an old file."""

    if node is None or not socket_name:
        return None
    try:
        current = node.inputs.get(socket_name)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return None
    if current is not None:
        return current
    try:
        if node.bl_idname == "VRayNodeBRDFLayered":
            prefixes = ("Coat Material ", "Blend Amount ", "Opacity ")
            prefix = next((value for value in prefixes
                           if socket_name.startswith(value)), "")
            if not prefix:
                return None
            wanted = int(socket_name[len(prefix):])
            if wanted < 1 or wanted > 64:
                return None
            from vray_blender.plugins.BRDF.BRDFLayered import addCoatLayer
            while node.inputs.get("Coat Material %d" % wanted) is None:
                before = len(tuple(node.inputs))
                addCoatLayer(node)
                if len(tuple(node.inputs)) <= before:
                    break
        elif node.bl_idname == "VRayNodeTexLayeredMax":
            prefixes = ("Texture ", "Mask ", "Opacity ", "Blend Mode ")
            prefix = next((value for value in prefixes
                           if socket_name.startswith(value)), "")
            if not prefix:
                return None
            wanted = int(socket_name[len(prefix):])
            if wanted < 1 or wanted > 64:
                return None
            from vray_blender.nodes.specials.texture import VRayNodeTexLayeredMax
            while node.inputs.get("Texture %d" % wanted) is None:
                before = len(tuple(node.inputs))
                VRayNodeTexLayeredMax.addLayer(node, node.layers + 1)
                if len(tuple(node.inputs)) <= before:
                    break
        elif node.bl_idname == "VRayNodeTexMulti":
            prefix = "Texture "
            if not socket_name.startswith(prefix):
                return None
            wanted = int(socket_name[len(prefix):])
            if wanted < 1 or wanted > 4096:
                return None
            from vray_blender.nodes.sockets import addInput, moveExtendSocketToBottom
            tex_sockets = [
                item for item in node.inputs
                if item.bl_idname == "VRaySocketTexMulti"]
            while len(tex_sockets) < wanted:
                addInput(
                    node, "VRaySocketTexMulti",
                    "Texture %d" % (len(tex_sockets) + 1))
                moveExtendSocketToBottom(node)
                tex_sockets = [
                    item for item in node.inputs
                    if item.bl_idname == "VRaySocketTexMulti"]
        return node.inputs.get(socket_name)
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return None


def _mark_scene_current_vray(scene) -> bool:
    """Prevent legacy V-Ray migrations from rewriting newly built nodes."""

    if scene is None:
        return False
    try:
        from vray_blender import version as vray_version
        exporter = scene.vray.Exporter
        exporter.vrayAddonVersion = vray_version.getAddonVersion()
        exporter.vrayAddonUpgradeNumber = int(
            vray_version.getAddonUpgradeNumber())
        scene["maxasset_vray_scene_version_initialized"] = True
        return True
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return False


def _normalize_color_correction_inputs(material, bindings, nodes) -> int:
    """Move legacy raw ColorCorrection links to its public meta socket.

    V-Ray exposes ``source_color_colortex`` as the user-facing
    ``COLOR_TEXTURE`` input.  Its raw ``texture_map`` plug-in property also
    exists in RNA, but is suppressed by the V-Ray node definition and is not
    the socket shown or consumed as the composite color/texture control.
    Earlier MaxAsset builds linked that raw socket directly, making the graph
    look disconnected and bypassing the intended V-Ray export path.
    """

    tree = getattr(material, "node_tree", None)
    if tree is None:
        return 0
    changed = 0
    normalized_nodes = set()
    for node in nodes.values():
        try:
            if node.bl_idname != "VRayNodeColorCorrection":
                continue
            public = _input_by_attr(node, "source_color_colortex")
            raw = _input_by_attr(node, "texture_map")
            if public is None or raw is None:
                continue
            raw_links = tuple(raw.links)
            if raw_links and not bool(getattr(public, "is_linked", False)):
                source = raw_links[0].from_socket
                if _link(tree, source, public):
                    changed += 1
            for link in raw_links:
                try:
                    tree.links.remove(link)
                    changed += 1
                except (ReferenceError, RuntimeError, TypeError, ValueError):
                    pass
            normalized_nodes.add(node.name)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue

    bindings_changed = False
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        if str(binding.get("target_node", "")) not in normalized_nodes:
            continue
        if (str(binding.get("target_attr", "")) != "texture_map" and
                str(binding.get("target_socket", "")) != "Texture Map"):
            continue
        binding["target_attr"] = "source_color_colortex"
        binding["target_socket"] = "Source Color"
        bindings_changed = True
    if bindings_changed:
        try:
            material[_VRAY_LINK_BINDINGS_KEY] = json.dumps(
                bindings, ensure_ascii=False, separators=(",", ":"))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return changed


def _normalize_color_ramp_bindings(material, bindings, nodes) -> int:
    """Give legacy mapped gradient stops a stable ``Point N`` target.

    Older native graphs could add a third (or later) ramp element before
    V-Ray's depsgraph callback had created its matching input socket.  The
    intended edge was therefore persisted with an empty target name.  The
    source map remained present, but Blender could not reconnect it until a
    user manually selected the new ramp socket.  Assign blank bindings to the
    first unclaimed point socket in their original order so old saved files
    recover as well as newly imported scenes.
    """

    changed = 0
    grouped = {}
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        target_name = str(binding.get("target_node", ""))
        node = nodes.get(target_name)
        if getattr(node, "bl_idname", "") != "VRayNodeColorRamp":
            continue
        grouped.setdefault(target_name, []).append(binding)
    for target_name, target_bindings in grouped.items():
        node = nodes.get(target_name)
        try:
            point_names = [
                str(socket.name) for socket in node.inputs
                if getattr(socket, "bl_idname", "") ==
                "VRaySocketColorRampTexture"
            ]
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
        claimed = {
            str(binding.get("target_socket", ""))
            for binding in target_bindings
            if str(binding.get("target_socket", ""))
        }
        available = [name for name in point_names if name not in claimed]
        for binding in target_bindings:
            if str(binding.get("target_socket", "")) or not available:
                continue
            binding["target_socket"] = available.pop(0)
            changed += 1
    if changed:
        try:
            material[_VRAY_LINK_BINDINGS_KEY] = json.dumps(
                bindings, ensure_ascii=False, separators=(",", ":"))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return changed


def _repair_serialized_links(material, *, preserve_existing=True):
    """Restore persisted MaxAsset V-Ray edges after V-Ray socket refreshes.

    V-Ray creates some inputs lazily when the node type/mode changes.  Blender
    stores the node tree, but V-Ray can discard links to those regenerated
    sockets during a delayed update or when a file is opened.  The compact
    binding list is written on the material itself so this repair remains
    available after saving the .blend.  Existing user links are never replaced
    by the deferred/load-time repair.
    """

    if material is None or getattr(material, "node_tree", None) is None:
        return 0, ()
    try:
        raw = material.get(_VRAY_LINK_BINDINGS_KEY, "")
        bindings = json.loads(raw) if raw else []
    except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
        return 0, ()
    if not isinstance(bindings, list):
        return 0, ()
    try:
        nodes = {node.name: node for node in material.node_tree.nodes}
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return 0, ()
    repaired = _normalize_color_correction_inputs(material, bindings, nodes)
    _normalize_color_ramp_bindings(material, bindings, nodes)
    failures = []
    for binding in bindings:
        if not isinstance(binding, Mapping):
            continue
        source_node = nodes.get(str(binding.get("source_node", "")))
        target_node = nodes.get(str(binding.get("target_node", "")))
        source = _resolve_output(
            source_node,
            str(binding.get("source_socket", "")),
            str(binding.get("semantic", "color"))) if source_node else None
        target_name = str(binding.get("target_socket", ""))
        target = _resolve_input(
            target_node,
            str(binding.get("target_attr", "")),
            target_name) if target_node else None
        if target is None and target_node is not None:
            target = _ensure_dynamic_input(target_node, target_name)
        if source is None or target is None:
            failures.append("%s.%s" % (
                str(binding.get("target_node", "V-Ray node")),
                str(binding.get("target_attr") or
                    binding.get("target_socket", "input"))))
            continue
        _expose_linked_input(target)
        try:
            exact = any(
                link.from_socket.as_pointer() == source.as_pointer()
                and link.to_socket.as_pointer() == target.as_pointer()
                for link in material.node_tree.links)
            if exact:
                continue
            if preserve_existing and bool(getattr(target, "is_linked", False)):
                continue
            if _link(material.node_tree, source, target):
                repaired += 1
            else:
                failures.append("%s.%s" % (target_node.name, target.name))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            failures.append("%s.%s" % (
                getattr(target_node, "name", "V-Ray node"),
                getattr(target, "name", "input")))
    return repaired, tuple(dict.fromkeys(failures))


def _schedule_serialized_link_repair(material, *, attempts=4):
    """Repair after V-Ray's deferred update callbacks without a global poll."""

    try:
        material_name = str(material.name)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return
    if not material_name or material_name in _VRAY_LINK_REPAIR_TIMERS:
        return
    _VRAY_LINK_REPAIR_TIMERS.add(material_name)
    remaining = max(1, int(attempts))

    def callback():
        nonlocal remaining
        try:
            materials = getattr(bpy.data, "materials", None)
            current = materials.get(material_name) if materials is not None else None
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            # Add-on installation temporarily exposes ``_RestrictData``.
            # Do not consume a retry until Blender's normal data API exists.
            return 0.20
        if current is None:
            _VRAY_LINK_REPAIR_TIMERS.discard(material_name)
            return None
        # When V-Ray itself is not registered node classes are intentionally
        # unavailable.  Keep retrying briefly; a normal V-Ray startup enables
        # it before this timer first runs.
        if vray_runtime_available():
            _repair_serialized_links(current, preserve_existing=True)
        remaining -= 1
        if remaining <= 0:
            _VRAY_LINK_REPAIR_TIMERS.discard(material_name)
            return None
        return 0.20

    try:
        bpy.app.timers.register(callback, first_interval=0.05)
    except (AttributeError, RuntimeError, TypeError):
        _VRAY_LINK_REPAIR_TIMERS.discard(material_name)


def schedule_imported_native_link_repair(materials: Iterable, *, attempts=8) -> int:
    """Repair and defer-repair native V-Ray materials after an append/import.

    Background imports append a completed node tree into the interactive
    Blender process.  V-Ray can then rebuild its dynamic sockets *after* the
    append has finished, which is later than the builder's normal repair pass.
    Use this public hand-off helper at that boundary: it restores only recorded
    missing edges now, then retries briefly for V-Ray's deferred callbacks.
    Existing links are always preserved, so this cannot replace a user's
    manual connection.
    """

    scheduled = 0
    seen = set()
    for material in materials or ():
        try:
            marker = material.as_pointer()
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            marker = id(material)
        if marker in seen:
            continue
        seen.add(marker)
        try:
            if (not material.get("maxasset_vray_native", False) or
                    not material.get(_VRAY_LINK_BINDINGS_KEY, "")):
                continue
            # The append may already have detached an edge before the first
            # V-Ray evaluation. Repair it immediately, then let the timer
            # handle socket recreation triggered by that evaluation.
            if vray_runtime_available():
                _repair_serialized_links(material, preserve_existing=True)
            _schedule_serialized_link_repair(material, attempts=attempts)
            scheduled += 1
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue
    return scheduled


def _all_materials_safe():
    """Snapshot materials without touching restricted install-time data."""

    try:
        materials = getattr(bpy.data, "materials", None)
        return tuple(materials) if materials is not None else ()
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return ()


def _visible_native_materials():
    """Return native V-Ray materials currently displayed in Shader Editors.

    V-Ray creates a few sockets lazily when their nodes are first drawn.  A
    background transfer can therefore be completely connected, then lose an
    edge much later when the user opens that material in a Shader Editor.  A
    lightweight UI watchdog only checks the one/few materials that are
    actually visible; it never walks every material on ordinary viewport
    updates.
    """

    window_manager = getattr(bpy.context, "window_manager", None)
    if window_manager is None:
        return ()
    result = []
    seen = set()

    def append(material):
        if material is None:
            return
        try:
            pointer = material.as_pointer()
            native = bool(material.get("maxasset_vray_native", False))
            bindings = bool(material.get(_VRAY_LINK_BINDINGS_KEY, ""))
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return
        if not native or not bindings or pointer in seen:
            return
        seen.add(pointer)
        result.append(material)

    for window in tuple(window_manager.windows):
        screen = getattr(window, "screen", None)
        if screen is None:
            continue
        has_shader_editor = False
        for area in tuple(screen.areas):
            if area.type != 'NODE_EDITOR':
                continue
            space = getattr(area.spaces, "active", None)
            if space is None or getattr(space, "tree_type", "") != 'ShaderNodeTree':
                continue
            has_shader_editor = True
            try:
                append(space.id)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
        if not has_shader_editor:
            continue
        # Unpinned Shader Editors follow the active object's material.  Some
        # V-Ray builds expose no ``SpaceNodeEditor.id`` until the first draw,
        # so this fallback covers that short interval too.
        try:
            active = window.view_layer.objects.active
            append(active.active_material if active is not None else None)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
    return tuple(result)


def _vray_link_watchdog():
    """Repair only V-Ray materials visible in Shader Editors.

    The scan is deliberately bounded to visible materials and backs off when
    no Shader Editor is open, keeping the normal Viewport cost negligible.
    Render/save/undo and background-append boundaries separately repair every
    imported material synchronously.
    """

    if not vray_runtime_available():
        return 2.0
    visible = _visible_native_materials()
    repaired = 0
    for material in visible:
        try:
            count, _failures = _repair_serialized_links(
                material, preserve_existing=True)
            repaired += int(count)
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            continue
    if repaired:
        # V-Ray may perform one more layout callback after the restored edge.
        # The next watchdog pass is intentionally soon, without turning this
        # into a busy global poll.
        return 0.20
    return 0.50 if visible else 2.0


@persistent
def _repair_all_serialized_links_on_critical_event(*_args):
    """Synchronously protect imported V-Ray links before critical actions."""

    if not vray_runtime_available():
        return
    existing_materials = _all_materials_safe()
    schedule_imported_native_link_repair(existing_materials, attempts=8)
    try:
        if any(material.get("maxasset_vray_native", False)
               for material in existing_materials):
            _mark_scene_current_vray(getattr(bpy.context, "scene", None))
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass


@persistent
def _restore_serialized_links_after_load(_dummy=None):
    """Queue a short, non-blocking repair after a saved V-Ray scene opens."""

    # Packed archive maps remain embedded in the .blend, but V-Ray's asset
    # browser only tests their previous filesystem path. Recreate a temporary
    # session path before V-Ray scans the material tree; this does not unpack
    # or persist any user asset.
    try:
        bridge = materialize_packed_native_vray_images()
        if bridge.get("errors"):
            print("MaxAsset: V-Ray session bitmap restore: " +
                  str(bridge["errors"][0]))
    except (AttributeError, OSError, ReferenceError, RuntimeError,
            TypeError, ValueError) as exc:
        print("MaxAsset: V-Ray session bitmap restore skipped: %s" % exc)

    native_found = False
    for material in _all_materials_safe():
        try:
            if material.get("maxasset_vray_native", False):
                native_found = True
                _schedule_serialized_link_repair(material, attempts=8)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    # MaxAsset-native node trees were authored against the installed V-Ray
    # API, not an old V-Ray scene schema.  Mark only those scenes current so a
    # repaired legacy MaxAsset .blend is not destructively migrated again on
    # its next save/open cycle.  Unrelated genuine legacy V-Ray scenes retain
    # V-Ray's normal upgrade path.
    if native_found:
        _mark_scene_current_vray(getattr(bpy.context, "scene", None))


def register():
    """Register durable, low-overhead V-Ray link lifecycle protection."""

    # A saved material tree may contain the private, descriptor-backed
    # TexCompMax node.  Register its RNA type while Blender is enabling
    # MaxAsset (before the startup .blend is read), rather than waiting until
    # the next MAX import.  The helper is intentionally optional so MaxAsset
    # still registers normally when V-Ray is not installed or not enabled.
    try:
        # Do not gate this on ``Material.vray``: during Blender startup V-Ray
        # has registered its node classes before that convenience property is
        # attached.  The helper's own imports are the authoritative probe.
        _ensure_tex_comp_max_node()
    except (AttributeError, ImportError, KeyError, ReferenceError,
            RuntimeError, TypeError, ValueError):
        pass

    handler_specs = (
        (bpy.app.handlers.load_post, _restore_serialized_links_after_load),
        (bpy.app.handlers.save_pre,
         _repair_all_serialized_links_on_critical_event),
        (bpy.app.handlers.render_pre,
         _repair_all_serialized_links_on_critical_event),
        (bpy.app.handlers.undo_post,
         _repair_all_serialized_links_on_critical_event),
        (bpy.app.handlers.redo_post,
         _repair_all_serialized_links_on_critical_event),
    )
    for handlers, wanted in handler_specs:
        for handler in tuple(handlers):
            if (getattr(handler, "__module__", "") == __name__ and
                    getattr(handler, "__name__", "") == wanted.__name__):
                handlers.remove(handler)
        handlers.append(wanted)

    previous = _PREVIOUS_VRAY_LINK_WATCHDOG
    try:
        if (previous is not None and previous is not _vray_link_watchdog
                and bpy.app.timers.is_registered(previous)):
            bpy.app.timers.unregister(previous)
    except (ReferenceError, RuntimeError, ValueError):
        pass
    if not bpy.app.timers.is_registered(_vray_link_watchdog):
        bpy.app.timers.register(
            _vray_link_watchdog, first_interval=0.50, persistent=True)

    # Registering/reloading the Add-on inside an existing file should be as
    # safe as opening that file with the Add-on already enabled.
    existing_materials = _all_materials_safe()
    schedule_imported_native_link_repair(existing_materials, attempts=8)
    try:
        if any(material.get("maxasset_vray_native", False)
               for material in existing_materials):
            _mark_scene_current_vray(getattr(bpy.context, "scene", None))
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass


def unregister():
    for handlers in (
            bpy.app.handlers.load_post, bpy.app.handlers.save_pre,
            bpy.app.handlers.render_pre, bpy.app.handlers.undo_post,
            bpy.app.handlers.redo_post):
        for handler in tuple(handlers):
            if getattr(handler, "__module__", "") == __name__ and (
                    getattr(handler, "__name__", "") in {
                        "_restore_serialized_links_after_load",
                        "_repair_all_serialized_links_on_critical_event",
                    }):
                handlers.remove(handler)
    try:
        if bpy.app.timers.is_registered(_vray_link_watchdog):
            bpy.app.timers.unregister(_vray_link_watchdog)
    except (ReferenceError, RuntimeError, ValueError):
        pass
    _VRAY_LINK_REPAIR_TIMERS.clear()
    cleanup_vray_session_images()


def is_vray_engine(scene=None) -> bool:
    """Return whether *scene* is currently configured to render with V-Ray."""

    scene = scene or getattr(bpy.context, "scene", None)
    try:
        engine = str(scene.render.engine)
    except (AttributeError, ReferenceError, TypeError):
        return False
    return engine in VRAY_ENGINE_IDS or engine.startswith("VRAY_")


def vray_runtime_available() -> bool:
    """Return whether V-Ray is registered in the current Blender process."""

    if not hasattr(bpy.types.Material, "vray"):
        return False
    if not hasattr(bpy.types.ShaderNodeTree, "vray"):
        return False
    try:
        import vray_blender  # noqa: F401
    except (ImportError, ModuleNotFoundError, RuntimeError):
        return False
    return True


def should_use_vray(scene=None) -> bool:
    return is_vray_engine(scene) and vray_runtime_available()


def _scene_override(scene):
    if scene is None or scene is getattr(bpy.context, "scene", None):
        return nullcontext()
    try:
        return bpy.context.temp_override(scene=scene)
    except (AttributeError, RuntimeError, TypeError):
        return nullcontext()


def _safe_set(owner, name: str, value) -> bool:
    if owner is None or not hasattr(owner, name):
        return False
    try:
        prop = owner.bl_rna.properties.get(name)
        if prop is not None and prop.type == "ENUM" and not isinstance(value, str):
            value = str(int(value))
        setattr(owner, name, value)
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, OverflowError):
        return False


def _safe_id_set(owner, name: str, value) -> None:
    try:
        owner[name] = value
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass


def _vray_session_image_directory() -> Path:
    """Return this Blender process' disposable V-Ray bitmap directory.

    V-Ray's Asset Lister deliberately evaluates a bitmap through
    ``Image.filepath`` even when Blender has packed that image.  Archive
    cleanup removes the extracted path after packing, which makes the Lister
    (and some V-Ray export paths) report a false missing bitmap.  Keep a
    materialized copy only under Blender's own per-session temp directory;
    nothing is written to the user's asset library or persistent cache.
    """

    global _VRAY_SESSION_IMAGE_DIRECTORY
    existing = _VRAY_SESSION_IMAGE_DIRECTORY
    if existing is not None:
        try:
            existing.mkdir(parents=True, exist_ok=True)
            return existing
        except OSError:
            _VRAY_SESSION_IMAGE_DIRECTORY = None
    try:
        # Match the add-on's configured Temporary Files volume.  An archive
        # cache on that same volume can be preserved as an NTFS hard-link,
        # avoiding a second physical copy while archive cleanup deletes only
        # the old directory entry.
        from . import temp_storage
        root = temp_storage.storage_root(
            "vray_session", bpy_module=bpy, create=True)
    except (AttributeError, ImportError, OSError, ReferenceError,
            RuntimeError, TypeError, ValueError):
        try:
            base = str(getattr(bpy.app, "tempdir", "") or "")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            base = ""
        root = Path(base or tempfile.gettempdir()) / "MaxAsset" / "vray-session"
    # A process-specific namespace prevents two Blender instances from
    # changing each other's image path while still allowing duplicate map
    # references inside this session to reuse one exact byte copy.
    directory = root / str(os.getpid())
    directory.mkdir(parents=True, exist_ok=True)
    _VRAY_SESSION_IMAGE_DIRECTORY = directory
    return directory


def cleanup_vray_session_images() -> None:
    """Remove only this process' disposable V-Ray materialization directory."""

    global _VRAY_SESSION_IMAGE_DIRECTORY
    directory = _VRAY_SESSION_IMAGE_DIRECTORY
    if directory is None:
        return
    try:
        shutil.rmtree(directory)
    except OSError:
        # Blender's OS temp cleanup will collect a locked image later.  Never
        # risk touching the configured Temporary Files parent on shutdown.
        pass
    _VRAY_SESSION_IMAGE_DIRECTORY = None


def _native_vray_bitmap_image_ids() -> set[int]:
    """Collect native V-Ray bitmap image IDs in one material-tree pass."""

    result = set()
    try:
        materials = tuple(bpy.data.materials)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return result
    for material in materials:
        try:
            if not bool(material.get("maxasset_vray_native", False)):
                continue
            tree = material.node_tree
            if tree is None:
                continue
            for node in tree.nodes:
                if getattr(node, "bl_idname", "") != "VRayNodeMetaImageTexture":
                    continue
                texture = getattr(node, "texture", None)
                image = getattr(texture, "image", None) if texture else None
                if image is not None:
                    result.add(id(image))
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    return result


def _packed_image(image) -> bool:
    try:
        packed = tuple(getattr(image, "packed_files", ()) or ())
        if packed:
            # Blender 5.2 stores UDIM/file entries as ImagePackedFile whose
            # byte-size lives one level deeper on ``packed_file``.
            return all(int(getattr(
                getattr(item, "packed_file", item), "size", 0) or 0) > 0
                       for item in packed)
        return int(getattr(getattr(image, "packed_file", None), "size", 0) or 0) > 0
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return False


def _image_path(image, property_name: str) -> Path | None:
    try:
        raw = str(getattr(image, property_name, "") or "")
        return _image_path_from_string(raw)
    except (AttributeError, OSError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return None


def _image_path_from_string(raw: str) -> Path | None:
    """Resolve a Blender/MAX path string without changing image state."""

    try:
        raw = str(bpy.path.abspath(str(raw or "")) or raw)
        return Path(raw).expanduser().resolve(strict=False) if raw else None
    except (AttributeError, OSError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return None


def materialize_packed_native_vray_images(images: Iterable = ()) -> dict:
    """Give packed MaxAsset V-Ray bitmaps a real per-session file path.

    Prefer copying the still-present archive bytes verbatim.  When a saved
    blend is reopened after its archive was already removed, regenerate just
    that one packed bitmap from Blender's embedded image data.  The packed
    data remains intact either way, so this is a V-Ray runtime bridge rather
    than a new asset cache.
    """

    report = {"candidates": 0, "materialized": 0, "errors": []}
    if not vray_runtime_available():
        return report
    try:
        candidates = tuple(images) if images else tuple(bpy.data.images)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return report
    native_image_ids = _native_vray_bitmap_image_ids()
    if not native_image_ids:
        return report
    root = None
    for image in candidates:
        if id(image) not in native_image_ids or not _packed_image(image):
            continue
        report["candidates"] += 1
        try:
            # Use the immutable MAX source key rather than Image.name, which
            # Blender may suffix when several role variants are loaded.
            source_key = str(image.get("io_scene_max_source_path", "") or "")
            if not source_key:
                source_key = str(getattr(image, "filepath", "") or image.name)
            suffix = Path(str(getattr(image, "filepath", "") or image.name)).suffix
            suffix = suffix if suffix else ".png"
            digest = hashlib.sha256(
                source_key.encode("utf-8", errors="surrogatepass")).hexdigest()[:24]
            if root is None:
                root = _vray_session_image_directory()
            destination = root / (digest + suffix.casefold())
            if not destination.is_file() or destination.stat().st_size <= 0:
                source = _image_path(image, "filepath")
                # A background-import worker may already have materialized
                # this image to its own soon-to-be-removed session folder.
                # The immutable importer provenance still points to the live
                # archive extraction and is the preferred byte-preserving
                # source for the foreground session.
                if source is None or not source.is_file():
                    source = _image_path_from_string(source_key)
                if source is not None and source.is_file():
                    try:
                        # On the normal archive path this is an instant,
                        # zero-extra-space NTFS/APFS hard-link. Deleting the
                        # archive cache then leaves the V-Ray session entry
                        # valid. Cross-volume/network roots transparently use
                        # the exact-byte copy fallback.
                        os.link(source, destination)
                    except OSError:
                        shutil.copy2(source, destination)
                else:
                    # Blender writes from its packed pixels when the original
                    # archive no longer exists (for example after reopening a
                    # saved .blend).  This is the only fallback path; it never
                    # becomes a persistent user-visible texture copy.
                    old_path = str(getattr(image, "filepath", "") or "")
                    old_raw = str(getattr(image, "filepath_raw", "") or "")
                    try:
                        image.filepath = str(destination)
                        try:
                            image.filepath_raw = str(destination)
                        except (AttributeError, ReferenceError, RuntimeError,
                                TypeError, ValueError):
                            pass
                        image.save()
                    except Exception:
                        image.filepath = old_path
                        try:
                            image.filepath_raw = old_raw
                        except (AttributeError, ReferenceError, RuntimeError,
                                TypeError, ValueError):
                            pass
                        raise
            if not destination.is_file() or destination.stat().st_size <= 0:
                raise RuntimeError("V-Ray session bitmap was not written")
            image.filepath = str(destination)
            try:
                image.filepath_raw = str(destination)
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
            _safe_id_set(image, "maxasset_vray_session_bitmap", str(destination))
            _safe_id_set(image, "maxasset_vray_session_source", source_key)
            report["materialized"] += 1
        except (AttributeError, OSError, ReferenceError, RuntimeError,
                TypeError, ValueError) as exc:
            report["errors"].append(
                "%s: %s" % (getattr(image, "name", "<image>"), exc))
    return report


if not _VRAY_SESSION_ATEXIT_REGISTERED:
    atexit.register(cleanup_vray_session_images)
    _VRAY_SESSION_ATEXIT_REGISTERED = True


def _first(mapping, names, default=None):
    if not isinstance(mapping, Mapping):
        return default
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return default


def _source_get(source, name, default=None):
    try:
        return source.get(name, default)
    except (AttributeError, ReferenceError, TypeError):
        return default


def _finite(value, default=0.0):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    return result if math.isfinite(result) else float(default)


def max_input_gamma_to_vray_gamma(value):
    """Convert saved MAX Bitmap Input Gamma to V-Ray's decode exponent."""

    gamma = max(1.0e-6, min(1.0e6, _finite(value, 1.0)))
    return max(1.0e-6, min(1.0e6, 1.0 / gamma))


def _rgba(value, default=(0.0, 0.0, 0.0, 1.0)):
    if isinstance(value, Sequence) and not isinstance(
            value, (str, bytes, bytearray)):
        result = tuple(_finite(item, 0.0) for item in value[:4])
    else:
        scalar = _finite(value, default[0])
        result = (scalar, scalar, scalar, 1.0)
    while len(result) < 4:
        result += (1.0,)
    return result[:4]


def _standard_vray_reflection_color(color, specular_level):
    """Combine a decoded scene-linear Standard tint and scalar level."""

    level = max(0.0, min(1.0, _finite(specular_level, 0.0)))
    return tuple(component * level for component in _rgba(color)[:3])


def max_uv_to_vray_place2d(scale, offset, rotation=0.0, *, centered=False):
    """Convert MAX Standard UV coordinates to V-Ray Maya Place2D values.

    MAX stores bitmap rotation in radians and applies Standard UV tiling about
    the texture centre.  V-Ray's Maya Place2D node stores rotation in turns
    and represents the centred transform through an adjusted offset.
    """

    scale_value = _rgba(scale, (1.0, 1.0, 1.0, 1.0))
    offset_value = _rgba(offset, (0.0, 0.0, 0.0, 1.0))
    repeat_u = _finite(scale_value[0], 1.0)
    repeat_v = _finite(scale_value[1], 1.0)
    offset_u = _finite(offset_value[0], 0.0)
    offset_v = _finite(offset_value[1], 0.0)
    if centered:
        offset_u = 0.5 - repeat_u * 0.5 - offset_u
        offset_v = 0.5 - repeat_v * 0.5 - offset_v
    rotate_uv = _finite(rotation, 0.0) / (2.0 * math.pi)
    return repeat_u, repeat_v, offset_u, offset_v, rotate_uv


def _vray_bitmap_tiling(ir):
    """Return MAX bitmap axis flags and V-Ray's native tiling enum.

    3ds Max's legacy Bitmap/StandardUVGen parser stores the flags as
    ``tile_u``/``tile_v`` while VRayBitmap stores them as
    ``tiling_u``/``tiling_v``.  V-Ray's TexBitmap uses one enum for its
    ordinary boundary mode (0 none, 1 UV, 2 U, 3 V), so preserve both source
    forms instead of relying only on the Place-mode ``tile_u``/``tile_v``
    booleans.
    """

    if not isinstance(ir, Mapping):
        return True, True, "1"
    tile_u = bool(_first(ir, ("tiling_u", "wrap_u", "tile_u"), True))
    tile_v = bool(_first(ir, ("tiling_v", "wrap_v", "tile_v"), True))
    # MAX's Mirror checkbox replaces ordinary Tile, but still repeats the
    # image. Leaving native wrap disabled clips the mirrored copies away.
    tile_u = tile_u or bool(ir.get("mirror_u", False))
    tile_v = tile_v or bool(ir.get("mirror_v", False))
    if tile_u and tile_v:
        mode = "1"
    elif tile_u:
        mode = "2"
    elif tile_v:
        mode = "3"
    else:
        mode = "0"
    return tile_u, tile_v, mode


def vray_requires_explicit_uvw(ir, *, procedural=False) -> bool:
    """Return whether a MAX map needs an explicit V-Ray UVW generator.

    V-Ray's native texture nodes already export ``UVWGenChannel`` for the
    usual first mesh UV channel.  Creating a ``VRayNodeUVWMapping`` for every
    map used to override that inexpensive/default path and, more importantly,
    added a second mapping layer to maps which had no authored placement at
    all.  Keep the native default for the exact identity case; construct a
    mapping node only when MAX actually authored a coordinate change.

    This helper intentionally treats unknown/non-UV coordinate modes and
    crop/randomizer data as non-default.  Silently dropping those controls is
    worse than retaining a visible explicit V-Ray UVW node.
    """

    if not isinstance(ir, Mapping):
        return False

    def vector(value, fallback):
        rgba = _rgba(value, fallback)
        return rgba[:3]

    scale = vector(_first(
        ir, ("uv_scale", "xyz_tiling"), (1.0, 1.0, 1.0)),
        (1.0, 1.0, 1.0, 1.0))
    offset = vector(_first(
        ir, ("uv_offset", "xyz_offset"), (0.0, 0.0, 0.0)),
        (0.0, 0.0, 0.0, 1.0))
    rotation_value = _first(
        ir, ("rotation", "w_angle", "xyz_rotation"), 0.0)
    if isinstance(rotation_value, Sequence) and not isinstance(
            rotation_value, (str, bytes, bytearray)):
        rotation = max((abs(_finite(value, 0.0))
                        for value in rotation_value[:3]), default=0.0)
    else:
        rotation = _finite(rotation_value, 0.0)
    if (any(abs(component - 1.0) > 1.0e-8 for component in scale[:2]) or
            any(abs(component) > 1.0e-8 for component in offset[:2]) or
            abs(rotation) > 1.0e-8):
        return True

    # Max channel 1 maps directly to Blender's ordinary UVMap.  Channel 0
    # represents a non-UV/default-coordinate source in several MAX classes,
    # so retain an explicit generator for it instead of silently coercing it
    # to UVMap.
    channel_value = _first(ir, ("map_channel", "uv_channel"), 1)
    try:
        channel = int(_finite(channel_value, 1))
    except (TypeError, ValueError, OverflowError):
        return True
    if channel != 1:
        return True

    coordinate_mode = str(_first(
        ir, ("coordinate_mode", "mapping_mode", "projection"), "UV")
        or "UV").upper()
    if coordinate_mode not in {"", "UV", "MAP_CHANNEL", "CHANNEL"}:
        return True

    # Bitmap crop/place is represented directly by native TexBitmap U/V/W/H
    # controls and therefore does not need a redundant UVW generator by
    # itself.  Mirror/randomizer data still requires an explicit generator.
    special_keys = (
        "uvw_randomizer", "randomizer_source_type", "randomizer",
        "mirror_u", "mirror_v", "flip_u", "flip_v", "stagger",
        "clamp_u", "clamp_v", "noise_u", "noise_v",
    )
    if any(key in ir and bool(ir.get(key)) for key in special_keys):
        return True
    tile_u, tile_v, _tile_mode = _vray_bitmap_tiling(ir)
    if not tile_u or not tile_v:
        return True
    return False


def _socket_value(socket, value) -> bool:
    """Write an unlinked native V-Ray socket without assuming its vector size."""

    if socket is None or not hasattr(socket, "value"):
        return False
    try:
        current = socket.value
        if (isinstance(value, Sequence) and not isinstance(
                value, (str, bytes, bytearray)) and
                hasattr(current, "__len__")):
            values = tuple(value)
            size = len(current)
            if size == 3:
                values = _rgba(values)[:3]
            elif size == 4:
                values = _rgba(values)
            socket.value = values
        else:
            socket.value = value
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError, OverflowError):
        return False


def _node_group(node):
    plugin = str(getattr(node, "vray_plugin", "") or "")
    return getattr(node, plugin, None) if plugin else None


def _input_by_attr(node, attr):
    from vray_blender.exporting.tools import getInputSocketByAttr
    return getInputSocketByAttr(node, attr)


def _output_by_attr(node, attr, *, enable=True):
    """Resolve a V-Ray output by plug-in attribute.

    TexAColorOp hides Red/Green/Blue/Alpha until requested from its UI.  MAX
    RGB Tint needs those exact scalar outputs, so enable them through V-Ray's
    public socket helper before creating a persistent graph link.
    """

    try:
        from vray_blender.exporting.tools import getOutputSocketByAttr
        socket = getOutputSocketByAttr(node, attr)
        if socket is not None and enable:
            socket.enabled = True
            socket.hide = False
        return socket
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return None


def _input_by_name(node, name):
    """Return visible or hidden custom V-Ray input by display name."""

    try:
        socket = node.inputs.get(str(name))
        if socket is not None:
            return socket
        return next((item for item in node.inputs
                     if item.name == str(name)), None)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return None


def _layered_input(node, name):
    """Resolve TexLayeredMax sockets, including V-Ray's hidden layer fields."""

    socket = _input_by_name(node, name)
    if socket is not None:
        return socket
    try:
        from vray_blender.nodes.sockets import getHiddenInput
        return getHiddenInput(node, str(name))
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return None


def _set_node_attr(node, attr, value) -> bool:
    """Synchronize the visible socket and its V-Ray property group value."""

    socket = _input_by_attr(node, attr)
    wrote = _socket_value(socket, value)
    group = _node_group(node)
    wrote = _safe_set(group, attr, value) or wrote
    return wrote


def _node_output(node, *names):
    for name in names:
        socket = node.outputs.get(name)
        if socket is not None:
            return socket
    return node.outputs[0] if node.outputs else None


def _ensure_tex_comp_max_node():
    """Make V-Ray's exact TexCompMax plug-in available to this session.

    V-Ray for Blender 7.40 ships the TexCompMax plug-in descriptor, including
    its 3ds Max ``sourceA``, ``sourceB``, operator and alpha semantics, but
    deliberately keeps its generic node class in ``SKIPPED_PLUGINS``.  Using
    a Color Arithmetic/Add fallback changes a CompTex from a single native
    texture evaluator into an ordinary Blender-style operation; that is
    particularly unsafe for mixed normal/bump graphs.  Register a private,
    V-Ray-compatible node class from the supplied descriptor instead.  It is
    still exported by V-Ray as ``TexCompMax`` and exposes the real Color,
    Alpha and Intensity outputs.

    Registration is lazy because MaxAsset itself must remain loadable on
    installations without V-Ray.  The name is stable so a saved V-Ray scene
    can restore this node after MaxAsset is enabled again.
    """

    global _TEX_COMP_MAX_NODE_CLASS
    if _TEX_COMP_MAX_NODE_CLASS is not None:
        return _TEX_COMP_MAX_NODE_TYPE
    try:
        registered = getattr(bpy.types, _TEX_COMP_MAX_NODE_TYPE, None)
    except (AttributeError, ReferenceError, RuntimeError):
        registered = None
    if registered is not None:
        _TEX_COMP_MAX_NODE_CLASS = registered
        return _TEX_COMP_MAX_NODE_TYPE

    from vray_blender.nodes import nodes as vray_nodes
    from vray_blender.plugins import PLUGINS
    from vray_blender.lib import class_utils

    plugin = PLUGINS["TEXTURE"].get("TexCompMax")
    if plugin is None:
        raise RuntimeError("V-Ray TexCompMax plug-in descriptor is unavailable")
    node_class = vray_nodes.createDynamicNodeClass(
        "TexCompMax", "TEXTURE", _TEX_COMP_MAX_NODE_TYPE, plugin)
    class_utils.registerPluginPropertyGroup(node_class, plugin)
    try:
        bpy.utils.register_class(node_class)
    except (RuntimeError, ValueError):
        # A script reload may have registered the same stable class name
        # before this module was reloaded.  Resolve that surviving RNA class.
        node_class = getattr(bpy.types, _TEX_COMP_MAX_NODE_TYPE, None)
        if node_class is None:
            raise
    _TEX_COMP_MAX_NODE_CLASS = node_class
    return _TEX_COMP_MAX_NODE_TYPE


def _expose_linked_input(socket) -> bool:
    """Keep a connected V-Ray input visible in Blender's node editor."""

    if socket is None:
        return False
    changed = False
    try:
        if not bool(socket.enabled):
            socket.enabled = True
            changed = True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    try:
        if bool(socket.hide):
            socket.hide = False
            changed = True
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        pass
    return changed


def _link(tree, output, input_socket) -> bool:
    if output is None or input_socket is None:
        return False
    _expose_linked_input(input_socket)
    try:
        tree.links.new(output, input_socket)
        return True
    except (ReferenceError, RuntimeError, TypeError, ValueError):
        return False


@dataclass
class _GraphResult:
    socket: object
    node: object
    semantic: str = "color"


class _VRayGraphBuilder:
    """Build native V-Ray texture nodes directly from MaxAsset's MAX IR.

    This is deliberately independent from ``vray_blender.nodes.importing``.
    That module converts an already-created Blender/Cycles graph and loses
    renderer-specific controls.  Here the source MAX values are connected to
    equivalent V-Ray nodes before any Principled conversion is involved.
    """

    _SCALAR_ROLES = frozenset({
        "alpha", "opacity", "mask", "factor", "amount", "data",
        "roughness", "roughnessgloss", "glossiness", "metallic",
        "metalness", "height", "bump", "displacement", "weight",
        "transmission", "transmissionweight", "coatweight",
        "anisotropy", "ior",
    })
    _RAW_GLOSS_ROLES = frozenset({
        "roughness", "roughnessgloss", "glossiness",
    })

    def __init__(self, material, *, search_roots=(), recursive=True):
        from .material_graph import ImageLocator

        self.material = material
        self.tree = material.node_tree
        self.images = ImageLocator(search_roots, recursive=recursive)
        self.image_cache = {}
        self.memo = {}
        self.visiting = set()
        self.warnings = []
        self.created_nodes = []
        # V-Ray nodes may rebuild their RNA sockets when a mode/type property
        # changes.  Keep the intended bindings and re-apply them after the
        # complete graph has been configured, including after dynamic socket
        # updates triggered by V-Ray itself.
        self.bindings = {}

    def _new(self, node_type, label=""):
        node = self.tree.nodes.new(node_type)
        if label:
            node.label = str(label)
        self.created_nodes.append(node)
        return node

    def _remember_link(self, source_node, source_socket, target_node,
                       target_socket=None, *, attr="", socket_name="",
                       semantic="color"):
        """Record one intended edge for immediate and persistent repair."""

        try:
            resolved_name = str(
                getattr(target_socket, "name", "") or socket_name or "")
            key = (target_node.as_pointer(), str(attr or resolved_name))
            self.bindings[key] = {
                "target_node": target_node,
                "target_attr": str(attr or ""),
                "target_socket": resolved_name,
                "source_node": source_node,
                "source_socket": str(source_socket.name or ""),
                "semantic": str(semantic or "color"),
            }
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass

    def _link_socket(self, source_socket, source_node, target_node,
                     *, attr="", target_socket=None, target_socket_name="",
                     semantic="color"):
        """Queue an edge until all V-Ray dynamic sockets are finalized.

        V-Ray nodes can replace input sockets while layer counts and mode
        properties are configured.  Connecting during that phase attaches a
        link to the soon-to-be-replaced RNA socket.  Record the intended edge
        now and create it only in :meth:`finalize_links`, after the complete
        graph has been configured.
        """

        target_socket = (target_socket if target_socket is not None else
                         _resolve_input(target_node, attr))
        if source_socket is not None and target_node is not None:
            self._remember_link(
                source_node, source_socket, target_node, target_socket,
                attr=attr, socket_name=target_socket_name,
                semantic=semantic)
            return True
        return False

    def _set_or_link(self, node, attr, value):
        if isinstance(value, _GraphResult):
            return self._link_socket(
                value.socket, value.node, node, attr=str(attr),
                semantic=value.semantic)
        return _set_node_attr(node, attr, value)

    def _set_or_link_socket(self, node, socket_name, value):
        """Set or link a custom V-Ray socket addressed by its UI name.

        A few native V-Ray nodes, notably TexLayeredMax, create numbered
        sockets dynamically and do not expose a stable plug-in attribute for
        them.  Store these links in the same repair table as normal plug-in
        attributes so a later V-Ray node update cannot silently detach them.
        """

        target = _input_by_name(node, socket_name)
        if isinstance(value, _GraphResult):
            return self._link_socket(
                value.socket, value.node, node, target_socket=target,
                target_socket_name=str(socket_name), semantic=value.semantic)
        return _socket_value(target, value)

    def _as_color_result(self, value, label="MAX Float To Color"):
        """Return a V-Ray colour texture, adapting scalar maps explicitly.

        V-Ray can display a link between some FLOAT_TEXTURE and colour inputs
        temporarily, then remove it when the node's public meta sockets are
        regenerated.  An explicit TexFloatToColor keeps the renderer-facing
        types identical and prevents ColorCorrection's Source Color link from
        disappearing after the graph is drawn or saved.
        """

        if not isinstance(value, _GraphResult) or value.semantic != "value":
            return value
        converter = self._new("VRayNodeTexFloatToColor", label)
        self._set_or_link(converter, "input", value)
        return _GraphResult(
            _node_output(converter, "Color"), converter, "color")

    def _as_value_result(self, value, label="MAX Color To Float"):
        """Return a scalar through V-Ray's permanent ColorToFloat output.

        TexAColorOp's optional ``Intensity`` output is subject to the same
        visibility callbacks as ``Result A``.  An explicit native converter
        keeps scalar VRayColor/vertex-colour roles linked after save/reload.
        """

        if not isinstance(value, _GraphResult) or value.semantic == "value":
            return value
        converter = self._new("VRayNodeTexColorToFloat", label)
        self._set_or_link(converter, "input", value)
        return _GraphResult(
            _node_output(converter, "Float"), converter, "value")

    def finalize_links(self):
        """Create all graph edges after node properties/sockets are stable."""

        try:
            self.tree.update_tag()
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
        return self.repair_links()

    def repair_links(self):
        """Restore links removed by dynamic V-Ray socket regeneration."""

        failures = []
        for _key, binding in tuple(self.bindings.items()):
            try:
                target_node = binding["target_node"]
                source_node = binding["source_node"]
                attr = binding["target_attr"]
                target = _resolve_input(
                    target_node, attr, binding["target_socket"])
                source = _resolve_output(
                    source_node, binding["source_socket"],
                    binding["semantic"])
                if target is None or source is None:
                    failures.append("%s.%s" % (target_node.name, attr))
                    continue
                _expose_linked_input(target)
                source_pointer = source.as_pointer()
                target_pointer = target.as_pointer()
                linked = any(
                    link.from_socket.as_pointer() == source_pointer
                    and link.to_socket.as_pointer() == target_pointer
                    for link in self.tree.links)
                if not linked and not _link(self.tree, source, target):
                    failures.append("%s.%s" % (target_node.name, attr))
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                failures.append("%s.%s" % (
                    getattr(target_node, "name", "V-Ray node"), attr))
        if failures:
            self.warnings.append(
                "V-Ray dynamic sockets could not restore: " +
                ", ".join(list(dict.fromkeys(failures))[:32]))
        return not failures

    def persist_links(self):
        """Store intended edges in the material for post-save V-Ray repair."""

        # A Corona Layered wrapper creates several child BRDF graphs in the
        # same material tree.  Each child owns a separate builder, so replacing
        # the stored list here would silently discard bindings from all earlier
        # children and leave only the wrapper/mask edges repairable.
        serialized = []
        try:
            existing = json.loads(self.material.get(_VRAY_LINK_BINDINGS_KEY, ""))
            if isinstance(existing, list):
                serialized.extend(item for item in existing
                                  if isinstance(item, Mapping))
        except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
            pass
        positions = {
            (str(item.get("target_node", "")),
             str(item.get("target_attr", "")),
             str(item.get("target_socket", ""))): index
            for index, item in enumerate(serialized)
        }
        for binding in self.bindings.values():
            try:
                entry = {
                    "target_node": str(binding["target_node"].name),
                    "target_attr": str(binding["target_attr"]),
                    "target_socket": str(binding["target_socket"]),
                    "source_node": str(binding["source_node"].name),
                    "source_socket": str(binding["source_socket"]),
                    "semantic": str(binding["semantic"]),
                }
                key = (entry["target_node"], entry["target_attr"],
                       entry["target_socket"])
                if key in positions:
                    serialized[positions[key]] = entry
                else:
                    positions[key] = len(serialized)
                    serialized.append(entry)
            except (KeyError, AttributeError, ReferenceError, RuntimeError,
                    TypeError):
                continue
        _safe_id_set(self.material, _VRAY_LINK_BINDINGS_KEY,
                     json.dumps(serialized, ensure_ascii=False,
                                separators=(",", ":")))
        return len(serialized)

    @staticmethod
    def _role(ir):
        value = str(_first(
            ir, ("role", "semantic", "usage"), "color") or "color")
        return "".join(character for character in value.casefold()
                       if character.isalnum())

    @staticmethod
    def _uv_layer_name(channel):
        """Return the Blender UV layer created for a MAX map channel.

        MaxAsset writes channel 1 as ``UVMap`` and subsequent channels as
        ``UVMap_N``.  V-Ray's ``uv_set_name`` resolves an ordinary Blender
        mesh by that literal layer name.  The ``vray_channel_id_N`` token is
        an exporter-side channel convention and does not name the UV layer
        present on imported meshes.
        """

        channel = max(1, int(_finite(channel, 1)))
        return "UVMap" if channel == 1 else "UVMap_%d" % channel

    def _constant(self, value, *, semantic="color", label="MAX Color"):
        if semantic == "value" or isinstance(value, (int, float, bool)):
            node = self._new("VRayNodeTexFloat", label)
            _set_node_attr(node, "input", _finite(value, 0.0))
            return _GraphResult(_node_output(node, "Float"), node, "value")
        rgba = _rgba(value)
        node = self._new("VRayNodeTexAColorOp", label)
        # ``color_a`` is an ACOLOR/TEXTURE property.  Passing an RGB triple
        # looks accepted by RNA but V-Ray keeps its default black alpha value
        # when the graph is evaluated.  Preserve the complete MAX swatch.
        _set_node_attr(node, "color_a", rgba)
        _set_node_attr(node, "mult_a", 1.0)
        _set_node_attr(node, "mult_b", 0.0)
        # TexAColorOp's default result alpha is zero.  MAX colour swatches and
        # CoronaColor are opaque unless their saved alpha says otherwise;
        # leaving the default made correct RGB values evaluate transparent or
        # black in TexMix, Falloff and Composite.
        _set_node_attr(node, "result_alpha", rgba[3])
        _set_node_attr(node, "mode", "0")
        return _GraphResult(_node_output(node, "Result"), node, "color")

    def build(self, graph):
        from .material_graph import normalize_ir

        return self._build(normalize_ir(graph))

    def _build(self, ir):
        if ir is None:
            return self._constant(0.0, semantic="value", label="MAX Empty")
        if isinstance(ir, (int, float, bool)):
            return self._constant(ir, semantic="value", label="MAX Value")
        if isinstance(ir, Sequence) and not isinstance(
                ir, (str, bytes, bytearray)):
            return self._constant(ir, label="MAX Color")
        if not isinstance(ir, Mapping):
            return self._constant(0.0, semantic="value", label="MAX Unknown")
        key = ir.get("id") if ir.get("id") is not None else id(ir)
        try:
            if key in self.memo:
                return self.memo[key]
            if key in self.visiting:
                self.warnings.append("Cyclic MAX texture reference was skipped")
                return self._constant(0.0, semantic="value", label="MAX Cycle")
        except TypeError:
            key = id(ir)
        self.visiting.add(key)
        kind = str(ir.get("type", "unknown"))
        handler = getattr(self, "_" + kind, None)
        try:
            if handler is None:
                result = self._unknown(ir)
            else:
                result = handler(ir)
            if kind != "output":
                result = self._texture_output(ir, result)
        except Exception as exc:
            self.warnings.append(
                "%s: %s: %s" % (kind, type(exc).__name__, exc))
            result = self._unknown(ir)
        self.visiting.discard(key)
        self.memo[key] = result
        if result.node is not None:
            try:
                result.node.name = str(ir.get("name") or result.node.name)
                result.node["maxasset_source_map_type"] = str(
                    ir.get("source_type") or kind)
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
        return result

    @staticmethod
    def _curve_is_identity(points):
        if len(points) != 2:
            return False
        return (abs(points[0][0]) <= 1.0e-8 and
                abs(points[0][1]) <= 1.0e-8 and
                abs(points[1][0] - 1.0) <= 1.0e-8 and
                abs(points[1][1] - 1.0) <= 1.0e-8)

    def _remap_curves(self, source, curves, *, combined, label):
        """Apply MAX Texture Output curves with a native V-Ray TexRemap."""

        from .material_graph import (
            sampled_max_curve_points, texture_output_curve_points)

        normalized = [texture_output_curve_points(curve) for curve in curves]
        normalized = [curve for curve in normalized if len(curve) >= 2]
        if not normalized:
            return source
        if combined and self._curve_is_identity(normalized[0]):
            return source
        if (not combined and len(normalized) >= 3 and all(
                self._curve_is_identity(curve)
                for curve in normalized[:3])):
            return source

        node = self._new("VRayNodeTexRemap", label)
        self._set_or_link(node, "input_color", source)
        _safe_set(node.TexRemap, "type", "1")
        _safe_set(node.TexRemap, "color_spline_type",
                  "0" if combined else "1")
        try:
            from vray_blender.nodes.curves_node import (
                createCurvesNode, encodeMapping, getCurvesNode, hasCurvesNode)

            curves_node = (getCurvesNode(node) if hasCurvesNode(node)
                           else createCurvesNode(node))
            mapping = curves_node.mapping
            mapping.use_clip = False
            mapping.extend = "EXTRAPOLATED"
            targets = (3,) if combined else tuple(range(min(3, len(normalized))))
            sources = (normalized[0],) if combined else tuple(normalized[:3])
            for curve_index, raw_curve in zip(targets, sources):
                sampled = sampled_max_curve_points(raw_curve)
                target = mapping.curves[curve_index]
                while len(target.points) > 2:
                    target.points.remove(target.points[-2])
                target.points[0].location = sampled[0]
                target.points[-1].location = sampled[-1]
                target.points[0].handle_type = "VECTOR"
                target.points[-1].handle_type = "VECTOR"
                for x, y in sampled[1:-1]:
                    point = target.points.new(x, y)
                    point.handle_type = "VECTOR"
            mapping.update()
            _safe_set(node.TexRemap, "curves_data", encodeMapping(mapping))
            _safe_id_set(node, "maxasset_texture_output_curves", True)
        except Exception as exc:
            self.warnings.append("Cannot encode MAX Texture Output curve: %s" % exc)
            try:
                self.tree.nodes.remove(node)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
            return source
        return _GraphResult(
            _node_output(node, "Out Color", "Color"), node, source.semantic)

    def _texture_output(self, ir, result):
        """Reproduce StandardTextureOutput in MAX evaluation order.

        These controls belong to the output of every MAX texture, not only a
        Bitmap.  Applying them centrally also restores curves authored on
        Falloff, Composite and procedural maps without introducing Blender
        shader nodes that V-Ray would skip during export.
        """

        if not isinstance(result, _GraphResult):
            return result
        processed = result
        if bool(ir.get("enable_color_map", False)):
            if bool(ir.get("use_rgb_color_map", False)):
                processed = self._remap_curves(
                    processed, ir.get("output_rgb_curve_points", ()),
                    combined=False, label="MAX Output RGB Curve")
            else:
                processed = self._remap_curves(
                    processed, (ir.get("output_mono_curve_points", ()),),
                    combined=True, label="MAX Output Mono Curve")

        rgb_level = _finite(ir.get("rgb_level", 1.0), 1.0)
        rgb_offset = _finite(ir.get("rgb_offset", 0.0), 0.0)
        output_clamp = bool(ir.get("output_clamp", False))
        if (abs(rgb_level - 1.0) > 1.0e-8 or
                abs(rgb_offset) > 1.0e-8 or output_clamp):
            correct = self._new("VRayNodeTexColorCorrect", "MAX Texture Output")
            self._set_or_link(correct, "in_color", processed)
            _set_node_attr(correct, "col_gain", (
                rgb_level, rgb_level, rgb_level))
            _set_node_attr(correct, "col_offset", (
                rgb_offset, rgb_offset, rgb_offset))
            if output_clamp:
                _set_node_attr(correct, "col_clamp", 1.0)
                _set_node_attr(correct, "col_clamp_min", (0.0, 0.0, 0.0))
                _set_node_attr(correct, "col_clamp_max", (1.0, 1.0, 1.0))
            processed = _GraphResult(
                _node_output(correct, "Color"), correct, processed.semantic)

        if bool(ir.get("output_invert", False)):
            invert = self._new("VRayNodeTexInvert", "MAX Texture Output Invert")
            self._set_or_link(invert, "texture", processed)
            processed = _GraphResult(
                _node_output(invert, "Color"), invert, processed.semantic)

        amount_key = (
            "bump_amount" if self._role(ir) in {
                "bump", "height", "normal", "normalmap"}
            else "output_amount")
        amount = _finite(ir.get(amount_key, 1.0), 1.0)
        if abs(amount - 1.0) > 1.0e-8:
            gain = self._new("VRayNodeTexColorCorrect", "MAX Texture Output Amount")
            self._set_or_link(gain, "in_color", processed)
            _set_node_attr(gain, "col_gain", (amount, amount, amount))
            processed = _GraphResult(
                _node_output(gain, "Color"), gain, processed.semantic)
        return processed

    def _child(self, ir, names, default):
        return self._build(_first(ir, names, default))

    def _color(self, ir):
        return self._constant(_first(
            ir, ("value", "color", "rgba", "rgb"), (0.0, 0.0, 0.0, 1.0)),
            label=str(ir.get("name") or "MAX Color"))

    def _blackbody(self, ir):
        """Expose CoronaColor temperature through V-Ray's TexTemperature."""

        role = self._role(ir)
        alpha = max(0.0, min(1.0, _finite(ir.get("alpha", 1.0), 1.0)))
        if role in {"alpha", "opacity"}:
            return self._constant(
                alpha, semantic="value", label="CoronaColor Alpha")

        temperature = max(800.0, min(
            40000.0, _finite(ir.get("temperature", 6500.0), 6500.0)))
        multiplier = _finite(ir.get("multiplier", 1.0), 1.0)
        blackbody = self._new(
            "ShaderNodeBlackbody", "CoronaColor Temperature")
        temperature_socket = _input_by_name(blackbody, "Temperature")
        if not _socket_value(temperature_socket, temperature):
            try:
                temperature_socket.default_value = temperature
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
        for key, value in (
                ("maxasset_corona_temperature", temperature),
                ("maxasset_corona_color_multiplier", multiplier),
                ("maxasset_corona_color_alpha", alpha)):
            _safe_id_set(blackbody, key, value)
        result = _GraphResult(
            _node_output(blackbody, "Color"), blackbody, "color")
        if abs(multiplier - 1.0) > 1.0e-8:
            correct = self._new(
                "VRayNodeTexColorCorrect", "CoronaColor Multiplier")
            self._set_or_link(correct, "in_color", result)
            _set_node_attr(
                correct, "col_gain", (multiplier, multiplier, multiplier))
            _safe_id_set(correct, "maxasset_corona_temperature", temperature)
            result = _GraphResult(
                _node_output(correct, "Color"), correct, "color")
        return (self._as_value_result(
            result, "CoronaColor Temperature Intensity")
            if role in self._SCALAR_ROLES else result)

    def _vray_color(self, ir):
        rgba = _rgba(_first(
            ir, ("value", "color", "rgba", "rgb"), (0.0, 0.0, 0.0, 1.0)))
        role = self._role(ir)
        if role in {"alpha", "opacity", "mask", "factor", "amount"}:
            return self._constant(rgba[3], semantic="value", label="VRayColor")
        node = self._new("VRayNodeTexAColorOp", "VRayColor")
        _set_node_attr(node, "color_a", rgba)
        _set_node_attr(node, "mult_a", _finite(
            ir.get("rgb_multiplier", 1.0), 1.0))
        _set_node_attr(node, "mult_b", 0.0)
        _set_node_attr(node, "result_alpha", rgba[3])
        _set_node_attr(node, "mode", "0")
        semantic = "value" if role in self._SCALAR_ROLES else "color"
        color = _GraphResult(_node_output(node, "Result"), node, "color")
        return (self._as_value_result(color, "VRayColor Intensity")
                if semantic == "value" else color)

    def _color_map(self, ir):
        source = self._child(
            ir, ("input", "map", "source", "texture"),
            _first(ir, ("solid_color", "value", "color"), (0.5, 0.5, 0.5)))
        correct = self._new("VRayNodeTexColorCorrect", "ColorMap")
        self._set_or_link(correct, "in_color", source)
        gain = max(1.0e-8, _finite(ir.get("gain", 1.0), 1.0))
        gamma = max(1.0e-8, _finite(ir.get("gamma", 1.0), 1.0))
        if bool(ir.get("reverse_gamma", False)):
            gain = 1.0 / gain
            gamma = 1.0 / gamma
        _set_node_attr(correct, "col_gain", (gain, gain, gain))
        _set_node_attr(correct, "col_gamma", (gamma, gamma, gamma))
        role = self._role(ir)
        return _GraphResult(
            _node_output(correct, "Color"), correct,
            "value" if role in self._SCALAR_ROLES else "color")

    def _image(self, ir):
        from .material_graph import MaterialGraphBuilder, _load_role_image

        requested = str(ir.get("path", "") or "")
        role = self._role(ir)
        corona_normal_raw = bool(ir.get("corona_normal_add_gamma", False))
        source_non_color = (
            corona_normal_raw or bool(ir.get("non_color")) or
            role in self._SCALAR_ROLES)
        resolved = self.images.find(requested) or ""
        contextual = False
        if not resolved:
            resolved = self.images.find_contextual(
                requested, str(self.material.name), role) or ""
            contextual = bool(resolved)
        bitmap = self._new(
            "VRayNodeMetaImageTexture",
            str(ir.get("name") or Path(requested.replace("\\", "/")).name
                or "Bitmap"))
        image = None
        if resolved:
            try:
                # A native V-Ray BitmapBuffer evaluates the file transfer
                # function itself.  Loading a separate Blender Non-Color
                # variant merely because the destination is Roughness/Bump
                # changes the file before V-Ray sees it and makes one MAX
                # Bitmap produce different pixels in different material
                # slots.  Keep the Blender image as a colour source and copy
                # the saved MAX input-gamma controls to BitmapBuffer below.
                image = _load_role_image(
                    bpy, resolved, False, self.image_cache)
                if getattr(bitmap, "texture", None) is not None:
                    bitmap.texture.image = image
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                self.warnings.append("Cannot load image %s: %s" % (
                    resolved, exc))
        for key, value in (
                ("io_scene_max_bitmap_path", requested or resolved),
                ("io_scene_max_bitmap_key", requested or resolved),
                ("io_scene_max_resolved_path", resolved),
                ("io_scene_max_non_color", source_non_color),
                ("io_scene_max_bitmap_semantic", role),
                ("io_scene_max_bitmap_material", self.material.name)):
            _safe_id_set(bitmap, key, value)
        if image is None:
            _safe_id_set(bitmap, "io_scene_max_missing_bitmap", True)
            _safe_id_set(bitmap, "io_scene_max_missing_path", requested)
            _safe_id_set(bitmap, "io_scene_max_missing_key", requested)
            bitmap.label = (bitmap.label or "Bitmap") + " | Missing Source"
            self.warnings.append("Image not found: " + (requested or "<blank>"))
        elif contextual:
            self.warnings.append(
                "Recovered packaged image: %s -> %s" % (requested, resolved))
        buffer = getattr(bitmap, "BitmapBuffer", None)
        gamma = _finite(ir.get("gamma", -1.0), -1.0)
        override = bool(_first(ir, (
            "input_gamma_override", "gamma_override",
            "custom_gamma_override"), False)) and gamma > 0.0
        # Do not run MAX textures through Blender/Cycles role-based colour
        # conversion when the active renderer is V-Ray.  BitmapBuffer owns
        # the transfer function.  Do not categorically mark every scalar map
        # as Raw: a regular 3ds Max Bitmap used for glossiness or height bump
        # is ordinarily decoded through its MAX input-gamma setting. Tangent
        # normal vectors are the exception: their stored 0.5 neutral
        # components are data and must arrive at V-Ray unchanged.
        _safe_set(buffer, "rgb_color_space", "lin_srgb")
        if corona_normal_raw:
            # CoronaNormal's ``Add gamma to input`` cancels the ordinary
            # display-gamma removal performed while loading an 8-bit normal
            # bitmap.  Reading direct bitmap pixels as raw preserves the
            # authored 0.5 neutral normal instead of decoding it to ~0.218.
            _safe_set(buffer, "transfer_function", "0")
            _safe_set(buffer, "rgb_color_space", "raw")
            _safe_set(buffer, "gamma", 1.0)
            _safe_id_set(bitmap, "maxasset_corona_normal_add_gamma", True)
        elif override:
            vray_gamma = max_input_gamma_to_vray_gamma(gamma)
            _safe_set(buffer, "transfer_function", "1")
            _safe_set(buffer, "gamma", vray_gamma)
            _safe_id_set(bitmap, "io_scene_max_input_gamma", gamma)
            _safe_id_set(bitmap, "io_scene_max_vray_gamma", vray_gamma)
        elif role in {"normal", "normalmap"}:
            _safe_set(buffer, "transfer_function", "0")
            _safe_set(buffer, "rgb_color_space", "raw")
            _safe_set(buffer, "gamma", 1.0)
            _safe_id_set(bitmap, "maxasset_vray_tangent_normal_raw", True)
        else:
            _safe_set(buffer, "transfer_function", "3")
        tex_bitmap = getattr(bitmap, "TexBitmap", None)
        wrap_u, wrap_v, tile_mode = _vray_bitmap_tiling(ir)
        _safe_set(tex_bitmap, "tile", tile_mode)
        _safe_set(tex_bitmap, "tile_u", wrap_u)
        _safe_set(tex_bitmap, "tile_v", wrap_v)
        _safe_id_set(bitmap, "maxasset_vray_bitmap_tile_mode", tile_mode)

        # CoronaBitmap and MAX Bitmap both store the crop/place rectangle in
        # the same top-origin U/V/W/H convention used by V-Ray TexBitmap.
        # Preserve those values on the native plug-in rather than baking them
        # into UV coordinates (which inverted V and double-transformed maps
        # that already requested a non-default mesh channel).
        placement_enabled = False
        placement_mode = 0
        placement_u = placement_v = 0.0
        placement_w = placement_h = 1.0
        placement_jitter = 0.0
        if bool(ir.get("clipping_on", False)):
            placement_enabled = True
            placement_mode = int(_finite(ir.get("clipping_mode", 0), 0))
            placement_u = _finite(ir.get("clipping_u", 0.0), 0.0)
            placement_v = _finite(ir.get("clipping_v", 0.0), 0.0)
            placement_w = max(
                1.0e-8, _finite(ir.get("clipping_width", 1.0), 1.0))
            placement_h = max(
                1.0e-8, _finite(ir.get("clipping_height", 1.0), 1.0))
        elif bool(ir.get("bitmap_crop_apply", False)):
            placement_enabled = True
            placement_mode = int(_finite(
                ir.get("bitmap_crop_mode", 0), 0))
            placement_u = _finite(ir.get("bitmap_crop_u", 0.0), 0.0)
            placement_v = _finite(ir.get("bitmap_crop_v", 0.0), 0.0)
            placement_w = max(1.0e-8, _finite(
                ir.get("bitmap_crop_width", 1.0), 1.0))
            placement_h = max(1.0e-8, _finite(
                ir.get("bitmap_crop_height", 1.0), 1.0))
            placement_jitter = _finite(
                ir.get("bitmap_crop_jitter", 0.0), 0.0)
        if placement_enabled:
            # MAX mode 0 is Crop and mode 1 is Place; V-Ray uses 1 and 2.
            native_placement = "1" if placement_mode == 0 else "2"
            _safe_set(tex_bitmap, "placement_type", native_placement)
            _safe_set(tex_bitmap, "u", placement_u)
            _safe_set(tex_bitmap, "v", placement_v)
            _safe_set(tex_bitmap, "w", placement_w)
            _safe_set(tex_bitmap, "h", placement_h)
            _safe_set(tex_bitmap, "jitter", placement_jitter)
            for key, value in (
                    ("maxasset_bitmap_placement_type", native_placement),
                    ("maxasset_bitmap_placement_u", placement_u),
                    ("maxasset_bitmap_placement_v", placement_v),
                    ("maxasset_bitmap_placement_w", placement_w),
                    ("maxasset_bitmap_placement_h", placement_h)):
                _safe_id_set(bitmap, key, value)

        if vray_requires_explicit_uvw(ir):
            uvw = self._new("VRayNodeUVWMapping", "MAX UV Mapping")
            _safe_set(uvw, "mapping_node_type", "UV")
            scale = _first(ir, ("uv_scale",), (1.0, 1.0, 1.0))
            offset = _first(ir, ("uv_offset",), (0.0, 0.0, 0.0))
            mapping = max_uv_to_vray_place2d(
                scale,
                offset,
                ir.get("rotation", 0.0),
                centered=bool(ir.get("center_tiling", False)),
            )
            channel = max(1, int(_finite(ir.get("uv_channel", 1), 1)))
            # Resolve the literal Blender UV layer created by MaxAsset.  Keeping
            # ``uvw_channel`` as metadata is useful, but it cannot replace the
            # actual UV layer name for ordinary Blender meshes.
            uv_group = getattr(uvw, "UVWGenMayaPlace2dTexture", None)
            uv_layer = self._uv_layer_name(channel)
            _safe_set(uv_group, "uv_set_name", uv_layer)
            _safe_set(uv_group, "uvw_channel", channel)
            _set_node_attr(uvw, "uvw_channel", channel)
            _set_node_attr(uvw, "repeat_u", mapping[0])
            _set_node_attr(uvw, "repeat_v", mapping[1])
            _set_node_attr(uvw, "offset_u", mapping[2])
            _set_node_attr(uvw, "offset_v", mapping[3])
            _set_node_attr(uvw, "rotate_uv", mapping[4])
            _set_node_attr(uvw, "wrap_u", wrap_u)
            _set_node_attr(uvw, "wrap_v", wrap_v)
            _set_node_attr(uvw, "mirror_u", bool(ir.get("mirror_u", False)))
            _set_node_attr(uvw, "mirror_v", bool(ir.get("mirror_v", False)))
            _safe_id_set(uvw, "maxasset_source_uv_channel", channel)
            _safe_id_set(uvw, "maxasset_source_uv_set", uv_layer)
            self._link_socket(
                _node_output(uvw, "Mapping"), uvw, bitmap, attr="uvwgen")

        # StandardTextureOutput is applied centrally after this source node so
        # Bitmap, Falloff and procedural maps share the same MAX order.
        output_mode = MaterialGraphBuilder._image_output_mode(ir)
        if output_mode == "alpha":
            return _GraphResult(
                _node_output(bitmap, "Out Alpha"), bitmap, "value")
        if output_mode in {"value", "red", "green", "blue"}:
            if output_mode in {"red", "green", "blue"}:
                self.warnings.append(
                    "Bitmap %s channel uses V-Ray intensity output" %
                    output_mode.title())
            return _GraphResult(
                _node_output(bitmap, "Out Intensity"), bitmap, "value")
        return _GraphResult(_node_output(bitmap, "Color"), bitmap, "color")

    def _operation(self, first, second, operation, label="MAX Color Math"):
        token = str(operation or "MIX").upper().replace(" ", "_")
        modes = {
            "MULTIPLY": "2", "ADD": "3", "SUBTRACT": "4",
            "DIFFERENCE": "5", "DIVIDE": "6", "MINIMUM": "7",
            "MIN": "7", "MAXIMUM": "8", "MAX": "8",
        }
        if token not in modes:
            # The native fallback is a full replacement.  Route through the
            # shared TexMix helper rather than writing legacy ``mix_amount``:
            # V-Ray evaluates ``mix_map`` and otherwise falls back to a half
            # mix.  The endpoint shortcut returns ``second`` exactly.
            return self._mix_results(first, second, 1.0, label)
        node = self._new("VRayNodeTexAColorOp", label)
        self._set_or_link(node, "color_a", first)
        self._set_or_link(node, "color_b", second)
        _set_node_attr(node, "mode", modes[token])
        # ``mode`` selects the value exported by the permanent Result socket.
        # Named outputs (Product/Sum/Result A/...) are optional UI sockets and
        # V-Ray deletes their links when their visibility is regenerated.
        return _GraphResult(_node_output(node, "Result"), node, "color")

    def _mix_results(self, first, second, factor, label="MAX Mix"):
        """Blend two native textures using the TexMix ``mix_map`` contract.

        V-Ray's ``mix_amount`` is not the 3ds Max/Blender colour-mix factor:
        the renderer consumes the colour-valued ``mix_map`` input.  Leaving
        it at its default silently evaluates a half mix, even when a MAX map
        requested 0 %, 25 % or 100 %.  This is also the contract used by
        V-Ray for Blender's Cycles exporter.
        """
        if not isinstance(factor, _GraphResult):
            amount = max(0.0, min(1.0, _finite(factor, 0.5)))
            # Avoid an unnecessary dynamic node and keep exact MAX endpoint
            # behaviour: 0 selects Color 1, 1 selects Color 2.
            if amount <= 1.0e-8:
                return first
            if amount >= 1.0 - 1.0e-8:
                return second
        node = self._new("VRayNodeTexMix", label)
        self._set_or_link(node, "color1", first)
        self._set_or_link(node, "color2", second)
        if isinstance(factor, _GraphResult):
            self._set_or_link(node, "mix_map", factor)
        else:
            self._set_or_link(node, "mix_map", (amount, amount, amount, 1.0))
        # ``mix_map`` completely carries the factor.  Keep the legacy scalar
        # multiplier neutral; setting it to 1 caused V-Ray to ignore a
        # constant colour map on some 7.x graph refreshes.
        _safe_set(node.TexMix, "mix_amount", 0.0)
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _mix(self, ir):
        first = self._child(
            ir, ("a", "color1", "map1", "background"), (0.0, 0.0, 0.0, 1.0))
        second = self._child(
            ir, ("b", "color2", "map2", "foreground"), (1.0, 1.0, 1.0, 1.0))
        raw_factor = _first(ir, ("factor", "mask", "amount"), 0.5)
        factor = (self._build(raw_factor) if isinstance(raw_factor, Mapping)
                  else raw_factor)
        blend = str(ir.get("blend", "MIX") or "MIX").upper()
        if blend == "MIX":
            return self._mix_results(first, second, factor, "Mix")
        operation = self._operation(first, second, blend, "Mix " + blend.title())
        return self._mix_results(first, operation, factor, "Mix Amount")

    def _vray_comp(self, ir):
        first = self._child(
            ir, ("a", "color1", "map1", "background"), (0.0, 0.0, 0.0, 0.0))
        second = self._child(
            ir, ("b", "color2", "map2", "foreground"), (0.0, 0.0, 0.0, 0.0))
        operator = int(_finite(ir.get("operator", 0), 0))
        operator = max(0, min(10, operator))
        amount = max(0.0, min(1.0, _finite(ir.get("mix_amount", 1.0), 1.0)))
        try:
            # Do not approximate TexCompMax with TexAColorOp/Add plus a
            # TexMix.  That loses TexCompMax's own alpha modes and alters
            # mixed normal/height graphs (such as archive 17237), even for
            # the apparently simple Add operator.  V-Ray for Blender ships
            # the real renderer plug-in but hides its generated node class;
            # _ensure_tex_comp_max_node exposes it privately and preserves
            # the one-to-one MAX evaluator.
            node = self._new(_ensure_tex_comp_max_node(), "VRayCompTex")
            self._set_or_link(node, "sourceA", first)
            self._set_or_link(node, "sourceB", second)
            _set_node_attr(node, "operator", str(operator))
            _set_node_attr(node, "mix_amount", amount)
            _safe_id_set(node, "maxasset_vray_comp_operator", operator)
            _safe_id_set(node, "maxasset_vray_comp_mix_amount", amount)
            _safe_id_set(node, "maxasset_vray_comp_exact", True)
            return _GraphResult(_node_output(node, "Color"), node, "color")
        except (AttributeError, ImportError, KeyError, ReferenceError,
                RuntimeError, TypeError, ValueError) as exc:
            # Keep a native, exportable fallback for older V-Ray builds that
            # lack the descriptor.  This is intentionally diagnostic: on
            # V-Ray 7.40+ the direct TexCompMax branch above must be used.
            operations = {
                0: "ADD", 1: "SUBTRACT", 2: "DIFFERENCE", 3: "MULTIPLY",
                4: "DIVIDE", 5: "MINIMUM", 6: "MAXIMUM",
            }
            if operator in operations:
                result = self._operation(
                    first, second, operations[operator], "VRayCompTex Fallback")
            else:
                result = self._mix_results(first, second, 1.0,
                                           "VRayCompTex Fallback")
            self.warnings.append(
                "VRayCompTex exact node unavailable (%s); used fallback" % exc)
            _safe_id_set(result.node, "maxasset_vray_comp_operator", operator)
            _safe_id_set(result.node, "maxasset_vray_comp_fallback", True)
            return self._mix_results(first, result, amount,
                                     "VRayCompTex Mix Amount")

    def _color_correct(self, ir):
        from .material_graph import color_correct_values

        source = self._child(
            ir, ("input", "source", "map", "texture"),
            (0.5, 0.5, 0.5, 1.0))
        source = self._as_color_result(
            source, "Color Correction Float To Color")
        values = color_correct_values(ir)

        def acolo_op(input_result, amount, mode, label):
            """Apply one stable native ACOLOR operation.

            ``VRayNodeColorCorrection`` labels its Advanced fields similarly
            to MAX, but its Gain/Gamma/Base/Offset evaluation is not MAX's
            Advanced Color Correction formula.  TexAColorOp is a direct V-Ray
            texture evaluator and lets us preserve MAX's explicit order:
            Gain -> Gamma about Pivot -> Lift.  Use full ACOLOR constants;
            RGB triples silently evaluate as a default black swatch in V-Ray.
            """

            rgba = _rgba(amount)
            # TexAColorOp's Power operation uses ``mult_b`` (a scalar) as
            # its exponent, not ``color_b``.  TexColorCorrect exposes the
            # required ACOLOR gamma operand, so it preserves independent RGB
            # Advanced Gamma values as well as the common scalar case.
            if int(mode) == 5:
                node = self._new("VRayNodeTexColorCorrect", label)
                self._set_or_link(node, "in_color", input_result)
                # Both MAX Color Correction's Advanced Gamma and V-Ray
                # TexColorCorrect use the same divisor form:
                # ``color ** (1 / gamma)``.  Passing a reciprocal here
                # inverted the authored correction (0.6 became a brightening
                # 0.6 exponent rather than MAX's 1 / 0.6 darkening).
                _set_node_attr(node, "col_gamma", tuple(
                    max(1.0e-8, component)
                    for component in rgba[:3]) + (rgba[3],))
                return _GraphResult(
                    _node_output(node, "Color", "Result"), node, "color")

            node = self._new("VRayNodeTexAColorOp", label)
            self._set_or_link(node, "color_a", input_result)
            _set_node_attr(node, "color_b", rgba)
            _set_node_attr(node, "mult_a", 1.0)
            _set_node_attr(node, "mult_b", 1.0)
            _set_node_attr(node, "result_alpha", rgba[3])
            _set_node_attr(node, "mode", str(mode))
            return _GraphResult(_node_output(node, "Result"), node, "color")

        def advanced_chain(input_result, gain, gamma, pivot, lift, label):
            """Rebuild a MAX Advanced Color Correction vector operation."""

            def vec(value, default):
                if isinstance(value, Sequence) and not isinstance(
                        value, (str, bytes, bytearray)):
                    values_ = tuple(_finite(
                        value[index] if index < len(value) else default,
                        default) for index in range(3))
                else:
                    number = _finite(value, default)
                    values_ = (number, number, number)
                return values_ + (1.0,)

            gain = vec(gain, 1.0)
            gamma = tuple(max(1.0e-8, component)
                          for component in vec(gamma, 1.0)[:3]) + (1.0,)
            pivot = tuple(max(1.0e-8, component)
                          for component in vec(pivot, 1.0)[:3]) + (1.0,)
            lift = vec(lift, 0.0)
            result = input_result
            if any(abs(component - 1.0) > 1.0e-8 for component in gain[:3]):
                result = acolo_op(result, gain, 2, label + ": Gain")
            if any(abs(component - 1.0) > 1.0e-8 for component in gamma[:3]):
                if any(abs(component - 1.0) > 1.0e-8 for component in pivot[:3]):
                    result = acolo_op(
                        result,
                        tuple(1.0 / component for component in pivot[:3]) + (1.0,),
                        2, label + ": Gamma Pivot Divide")
                # MAX's Advanced Gamma is an exponent (not V-Ray
                # ColorCorrection's contrast control).  Clamp negatives before
                # Power, matching MAX's colour-correction evaluation domain.
                result = acolo_op(result, (0.0, 0.0, 0.0, 1.0), 8,
                                  label + ": Gamma Clamp")
                result = acolo_op(result, gamma, 5, label + ": Gamma")
                if any(abs(component - 1.0) > 1.0e-8 for component in pivot[:3]):
                    result = acolo_op(result, pivot, 2,
                                      label + ": Gamma Pivot Restore")
            if any(abs(component) > 1.0e-8 for component in lift[:3]):
                result = acolo_op(result, lift, 3, label + ": Lift")
            return result

        # 3ds Max's standard Color Correction map has a direct native V-Ray
        # equivalent.  Using TexColorCorrect here changes the meaning of its
        # zero-neutral Saturation and its Standard/Advanced lightness modes.
        # Max2Blender for V-Ray also emits this ColorCorrection plug-in.
        if str(ir.get("correction_order", "")).casefold() == "max_standard":
            node = self._new("VRayNodeColorCorrection", "Color Correction")
            # ColorCorrection defines a public COLOR_TEXTURE meta socket that
            # switches between source_color and texture_map at export time.
            # Linking the suppressed raw texture_map socket bypasses that UI
            # contract and appears disconnected in V-Ray's node editor.
            self._set_or_link(node, "source_color_colortex", source)
            rewire = ir.get("channel_rewire", (0, 1, 2))
            if (not isinstance(rewire, Sequence) or
                    isinstance(rewire, (str, bytes, bytearray))):
                rewire = (0, 1, 2)
            resolved = []
            for index in range(3):
                try:
                    value = int(rewire[index])
                except (IndexError, TypeError, ValueError, OverflowError):
                    value = index
                resolved.append(value if 0 <= value <= 10 else index)
            try:
                alpha_rewire = int(ir.get("alpha_rewire", 3))
            except (TypeError, ValueError, OverflowError):
                alpha_rewire = 3
            if not 0 <= alpha_rewire <= 10:
                alpha_rewire = 3
            for attr, value in zip(
                    ("rewire_red", "rewire_green", "rewire_blue"),
                    resolved):
                _set_node_attr(node, attr, str(value))
            _set_node_attr(node, "rewire_alpha", str(alpha_rewire))
            hue_degrees = (_finite(ir.get("hue_degrees"), 0.0)
                           if "hue_degrees" in ir
                           else (values["hue"] - 0.5) * 360.0)
            _set_node_attr(node, "hue_shift", hue_degrees)
            _set_node_attr(node, "saturation", values["saturation"] - 1.0)

            try:
                advanced = int(ir.get("lightness_mode", 0)) != 0
            except (TypeError, ValueError, OverflowError):
                advanced = False
            # Keep this native node for MAX channel rewire and Hue/Saturation,
            # but leave its Lightness controls neutral.  Its Advanced fields
            # are *not* the MAX Gain/Gamma/Pivot/Lift operator.
            _set_node_attr(node, "lightness_mode", "0")
            if advanced:
                global_gain = max(0.0, _finite(
                    ir.get("global_gain", 1.0), 1.0))
                global_gamma = max(1.0e-8, _finite(
                    ir.get("global_gamma", ir.get("gamma", 1.0)), 1.0))
                global_pivot = max(1.0e-8, _finite(
                    ir.get("global_pivot", 1.0), 1.0))
                global_lift = _finite(ir.get("global_lift", 0.0), 0.0)
                def vector_values(name, default):
                    raw = ir.get(name, (default, default, default))
                    if not isinstance(raw, Sequence) or isinstance(
                            raw, (str, bytes, bytearray)):
                        raw = (raw, raw, raw)
                    result = tuple(_finite(
                        raw[index] if index < len(raw) else default,
                        default) for index in range(3))
                    return result

                enabled = ir.get("channel_enabled", (False, False, False))
                if not isinstance(enabled, Sequence) or isinstance(
                        enabled, (str, bytes, bytearray)):
                    enabled = (enabled, enabled, enabled)
                enabled = tuple(bool(
                    enabled[index] if index < len(enabled) else False)
                    for index in range(3))
                result = _GraphResult(
                    _node_output(node, "Color", "Result"), node, "color")
                result = advanced_chain(
                    result, global_gain, global_gamma, global_pivot,
                    global_lift, "Color Correction: Global")
                channel_gain = list(vector_values("channel_gain", 1.0))
                channel_gamma = list(vector_values("channel_gamma", 1.0))
                channel_pivot = list(vector_values("channel_pivot", 1.0))
                channel_lift = list(vector_values("channel_lift", 0.0))
                for index, active in enumerate(enabled):
                    if not active:
                        channel_gain[index] = 1.0
                        channel_gamma[index] = 1.0
                        channel_pivot[index] = 1.0
                        channel_lift[index] = 0.0
                result = advanced_chain(
                    result, channel_gain, channel_gamma, channel_pivot,
                    channel_lift, "Color Correction: RGB")
            else:
                _set_node_attr(node, "brightness", values["brightness"])
                _set_node_attr(node, "contrast", 1.0 + values["contrast"])

            for key, value in (
                    ("maxasset_source_gamma", _finite(
                        ir.get("global_gamma", ir.get("gamma", 1.0)), 1.0)),
                    ("maxasset_source_gain", _finite(
                        ir.get("global_gain", ir.get("gain", 1.0)), 1.0)),
                    ("maxasset_source_brightness", values["brightness"]),
                    ("maxasset_source_contrast", values["contrast"])):
                _safe_id_set(node, key, value)
            if not advanced:
                result = _GraphResult(
                    _node_output(node, "Color", "Result"), node, "color")
            if bool(ir.get("invert", False)):
                invert = self._new(
                    "VRayNodeTexInvert", "Color Correction Invert")
                self._set_or_link(invert, "texture", result)
                result = _GraphResult(
                    _node_output(invert, "Color"), invert, "color")
            return result

        node = self._new("VRayNodeTexColorCorrect", "Color Correction")
        self._set_or_link(node, "in_color", source)
        hue_degrees = (_finite(ir.get("hue_degrees"), 0.0)
                       if "hue_degrees" in ir
                       else (values["hue"] - 0.5) * 360.0)
        _set_node_attr(node, "hue_shift", hue_degrees)
        _set_node_attr(node, "sat_gain", values["saturation"])
        _set_node_attr(node, "val_gain", values["value"])
        brightness = values["brightness"] / 100.0
        contrast = values["contrast"] / 100.0
        gain = max(0.0, 1.0 + contrast)
        offset = brightness - 0.5 * contrast
        tint = _rgba(ir.get("tint", (1.0, 1.0, 1.0, 1.0)))
        extra_gain = _finite(
            ir.get("global_gain", ir.get("gain", 1.0)), 1.0)
        _set_node_attr(node, "col_gain", tuple(
            component * gain * extra_gain for component in tint[:3]))
        _set_node_attr(node, "col_offset", (offset, offset, offset))
        gamma = max(1.0e-8, _finite(
            ir.get("global_gamma", ir.get("gamma", 1.0)), 1.0))
        # max_gamma_to_blender() is required only for Blender's Gamma node.
        # A native V-Ray TexColorCorrect consumes the saved renderer exponent,
        # so copying 1/gamma here reverses the authored correction.
        _set_node_attr(node, "col_gamma", (gamma, gamma, gamma))
        for key, value in (
                ("maxasset_source_gamma", gamma),
                ("maxasset_source_gain", extra_gain),
                ("maxasset_source_brightness", values["brightness"]),
                ("maxasset_source_contrast", values["contrast"])):
            _safe_id_set(node, key, value)
        result = _GraphResult(_node_output(node, "Color"), node, "color")
        if bool(ir.get("invert", False)):
            invert = self._new("VRayNodeTexInvert", "Color Correction Invert")
            self._set_or_link(invert, "texture", result)
            result = _GraphResult(_node_output(invert, "Color"), invert, "color")
        return result

    def _rgb_tint(self, ir):
        """Rebuild MAX RGB Tint with V-Ray's scalar AColorOp outputs.

        V-Ray for Blender deliberately does not expose the 3ds Max-only
        ``TexRGBTintMax`` node.  Its public ``TexAColorOp`` node does expose
        the required Red/Green/Blue scalar outputs, however.  The MAX formula
        is exactly ``R*red_tint + G*green_tint + B*blue_tint``; multiplying
        each scalar by its swatch and summing them is therefore native and
        lossless, without a Blender Separate/Combine Color node.
        """

        source = self._as_color_result(self._child(
            ir, ("input", "source", "map", "texture"),
            (1.0, 1.0, 1.0, 1.0)), "RGB Tint Source")
        separate = self._new("VRayNodeTexAColorOp", "RGB Tint Channels")
        self._set_or_link(separate, "color_a", source)
        _set_node_attr(separate, "mode", "0")
        channel_names = ("red", "green", "blue")
        swatches = (
            _rgba(ir.get("red", (1.0, 0.0, 0.0, 1.0)))[:3],
            _rgba(ir.get("green", (0.0, 1.0, 0.0, 1.0)))[:3],
            _rgba(ir.get("blue", (0.0, 0.0, 1.0, 1.0)))[:3],
        )
        tinted = []
        for index, (channel, swatch) in enumerate(zip(channel_names, swatches), 1):
            scalar = _output_by_attr(separate, channel)
            if scalar is None:
                self.warnings.append(
                    "V-Ray RGB Tint channel %s is unavailable" % channel)
                return source
            multiply = self._new("VRayNodeTexAColorOp", "RGB Tint %d" % index)
            _set_node_attr(multiply, "color_a", swatch)
            self._link_socket(
                scalar, separate, multiply, attr="mult_a", semantic="value")
            _set_node_attr(multiply, "mode", "0")
            tinted.append(_GraphResult(
                _node_output(multiply, "Result"), multiply,
                "color"))
        first_sum = self._operation(
            tinted[0], tinted[1], "ADD", "RGB Tint Red + Green")
        result = self._operation(
            first_sum, tinted[2], "ADD", "RGB Tint")
        alpha = _output_by_attr(separate, "alpha")
        if alpha is not None:
            self._link_socket(alpha, separate, result.node,
                              attr="result_alpha", semantic="value")
        _safe_id_set(result.node, "maxasset_rgb_tint_native", True)
        return result

    def _vertex_color(self, ir):
        """Read MaxAsset's per-corner ``Col`` attribute through TexUserColor.

        ``TexMeshVertexColorChannel`` is intentionally skipped by V-Ray 7.40,
        while the supported TexUserColor node explicitly accepts a map/color
        attribute name.  Imported MAX vertex colors are stored as Blender's
        ``Col`` colour attribute, so this is the direct V-Ray node counterpart
        rather than a Cycles Attribute node.
        """

        layer = str(_first(
            ir, ("layer_name", "attribute_name", "layer"), "Col") or "Col")
        node = self._new("VRayNodeTexUserColor", str(
            ir.get("name") or "Vertex Color"))
        _set_node_attr(node, "attribute_priority", "0")
        _set_node_attr(node, "user_attribute", layer)
        _set_node_attr(node, "default_color", _rgba(
            ir.get("default", (0.5, 0.5, 0.5, 1.0))))
        _safe_id_set(node, "maxasset_vertex_color_layer", layer)
        role = self._role(ir)
        if role in self._SCALAR_ROLES:
            return self._as_value_result(_GraphResult(
                _node_output(node, "Color"), node, "color"),
                "Vertex Color Intensity")
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _wire(self, ir):
        """Map MAX Wire/CoronaWire to V-Ray's dedicated TexEdges node."""

        node = self._new("VRayNodeTexEdges", str(
            ir.get("name") or ir.get("source_type") or "Wire"))
        edges = self._child(
            ir, ("foreground", "edges", "color2", "b"),
            (1.0, 1.0, 1.0, 1.0))
        background = self._child(
            ir, ("background", "color1", "a"),
            (0.0, 0.0, 0.0, 1.0))
        self._set_or_link(node, "edges_tex", edges)
        self._set_or_link(node, "bg_tex", background)
        pixel_size = bool(ir.get("pixel_size", ir.get("use_pixel_size", False)))
        _set_node_attr(node, "width_type", "1" if pixel_size else "0")
        width = max(0.0, _finite(
            ir.get("size", ir.get("width", 0.01)), 0.01))
        _set_node_attr(node, "pixel_width" if pixel_size else "world_width", width)
        _set_node_attr(node, "show_hidden_edges", bool(
            ir.get("show_hidden_edges", False)))
        _set_node_attr(node, "show_subtriangles", bool(
            ir.get("show_subtriangles", False)))
        _set_node_attr(node, "raytraced", bool(ir.get("raytraced", False)))
        _set_node_attr(node, "raytraced_consider_same_object_only", bool(
            ir.get("same_object_only", True)))
        _set_node_attr(node, "raytraced_mode", str(max(0, min(2, int(
            _finite(ir.get("raytraced_mode", 0), 0))))))
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _normal(self, ir):
        source_ir = _first(ir, ("input", "source", "map", "texture"), 0.0)
        if (bool(ir.get("add_gamma_to_input", False)) and
                isinstance(source_ir, Mapping) and
                str(source_ir.get("type", "")).casefold() == "image"):
            # The same Bitmap may also feed a colour role, so the transfer
            # override must stay local to this CoronaNormal connection.
            source_ir = dict(source_ir)
            source_ir["corona_normal_add_gamma"] = True
            source_ir["id"] = "%s:corona-normal-raw" % (
                source_ir.get("id", id(source_ir)))
        source = self._build(source_ir)
        node = self._new("VRayNodeTexNormalBump", str(
            ir.get("name") or "VRayNormalMap"))
        self._set_or_link(node, "bump_tex_color", source)
        mode = str(ir.get("mode", "normal") or "normal").casefold()
        if mode == "bump":
            _set_node_attr(node, "map_type", "0")
            multiplier = _finite(ir.get(
                "source_bump_multiplier", ir.get("strength", 1.0)), 1.0)
            _set_node_attr(node, "bump_tex_mult", abs(multiplier))
            _set_node_attr(node, "bump_object_space", True)
            _safe_id_set(node, "maxasset_source_bump_multiplier", multiplier)
        else:
            _set_node_attr(node, "map_type", "1")
            multiplier = _finite(ir.get(
                "source_normal_multiplier", ir.get("strength", 1.0)), 1.0)
            _set_node_attr(node, "normal_map_mult", abs(multiplier))
            _set_node_attr(node, "bump_object_space", False)
            _set_node_attr(node, "flip_red", bool(ir.get("flip_red", False)))
            _set_node_attr(node, "flip_green", bool(ir.get("flip_green", False)))
            _set_node_attr(node, "swap_red_green", bool(
                ir.get("swap_red_green", False)))
            _safe_id_set(node, "maxasset_source_normal_multiplier", multiplier)
        if bool(ir.get("additional_bump_enabled")) and ir.get(
                "additional_bump") is not None:
            additional = self._build(ir.get("additional_bump"))
            self._set_or_link(node, "additional_bump", additional)
            _set_node_attr(node, "bump_map_mult", abs(_finite(ir.get(
                "source_additional_bump_multiplier",
                ir.get("additional_bump_strength", 1.0)), 1.0)))
        return _GraphResult(_node_output(node, "Color"), node, "normal")

    def _checker(self, ir):
        first = self._child(ir, ("a", "color1", "map1"), (0.0, 0.0, 0.0, 1.0))
        second = self._child(ir, ("b", "color2", "map2"), (1.0, 1.0, 1.0, 1.0))
        node = self._new("VRayNodeTexChecker", "Checker")
        self._set_or_link(node, "black_color", first)
        self._set_or_link(node, "white_color", second)
        _set_node_attr(node, "contrast", 1.0 - max(
            0.0, min(1.0, _finite(ir.get("soften", 0.0), 0.0))))
        self._add_procedural_uvw(node, ir)
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _tiles(self, ir):
        tile = self._child(
            ir, ("tile", "brick", "color1", "map1"),
            (0.65, 0.3, 0.2, 1.0))
        mortar = self._child(
            ir, ("mortar", "grout", "color2", "map2"),
            (0.83, 0.77, 0.72, 1.0))
        node = self._new("VRayNodeTexTiles", "Tiles")
        self._set_or_link(node, "color_tiles", tile)
        self._set_or_link(node, "color_mortar", mortar)
        values = {
            "pattern_type": int(_finite(ir.get("brick_type", 1), 1)),
            "horizontal_count": max(1.0e-6, _finite(
                ir.get("horizontal_count", 3.0), 3.0)),
            "vertical_count": max(1.0e-6, _finite(
                ir.get("vertical_count", 8.0), 8.0)),
            "color_variance": _finite(ir.get("color_variance", 0.0), 0.0),
            "fade_variance": _finite(ir.get("fade_variance", 0.05), 0.05),
            "horizontal_gap": _finite(ir.get("horizontal_gap", 1.0), 1.0),
            "vertical_gap": _finite(ir.get("vertical_gap", 1.0), 1.0),
            "edge_roughness": _finite(ir.get("edge_roughness", 0.0), 0.0),
            "random_seed": int(_finite(ir.get("random_seed", 0), 0)),
            "line_shift": _finite(ir.get("line_shift", 0.0), 0.0),
            "random_shift": _finite(ir.get("random_shift", 0.0), 0.0),
            "row_modify": bool(ir.get("use_row_edit", False)),
            "row_change": _finite(ir.get("change_row", 1.0), 1.0),
            "per_row": max(1, int(_finite(ir.get("per_row", 2), 2))),
            "column_modify": bool(ir.get("use_column_edit", False)),
            "column_change": _finite(ir.get("change_column", 1.0), 1.0),
            "per_column": max(1, int(_finite(ir.get("per_column", 1), 1))),
        }
        for attr, value in values.items():
            _set_node_attr(node, attr, value)
        self._add_procedural_uvw(node, ir)
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _cellular(self, ir):
        node = self._new("VRayNodeTexCellular", "Cellular")
        for attr, names, default in (
                ("center_color", ("cell", "cell_map", "cell_color"), (1, 1, 1, 1)),
                ("edge_color", ("division1", "division_map1"), (0.5, 0.5, 0.5, 1)),
                ("bg_color", ("division2", "division_map2"), (0, 0, 0, 1))):
            self._set_or_link(node, attr, self._child(ir, names, default))
        # TexCellular's Size has the same parameter domain as the MAX map.
        # Copy the saved value directly: scene-unit conversion and reciprocal
        # Voronoi scale belong only to the renderer-neutral Blender fallback.
        source_size = _finite(ir.get("size", 1.0), 1.0)
        _set_node_attr(node, "size", source_size)
        _safe_id_set(node, "maxasset_source_cellular_size", source_size)
        # V-Ray's TexCellular needs ten times the saved density to reproduce
        # the authored MAX Cellular pattern at the same Size. Keep Size
        # untouched and calibrate only Density; this is separate from the
        # renderer-neutral Voronoi Scale conversion.
        source_density = _finite(ir.get("density", 1.0), 1.0)
        vray_density = source_density * 10.0
        _set_node_attr(node, "density", vray_density)
        _safe_id_set(node, "maxasset_source_cellular_density", source_density)
        _safe_id_set(node, "maxasset_vray_cellular_density", vray_density)
        for attr, key, default in (
                ("spread", "spread", 0.5),
                ("low", "low_threshold", 0.0),
                ("middle", "mid_threshold", 0.5),
                ("high", "high_threshold", 1.0),
                ("fractal_iterations", "iterations", 3.0),
                ("fractal_roughness", "roughness", 0.0)):
            _set_node_attr(node, attr, _finite(ir.get(key, default), default))
        _set_node_attr(node, "type", str(int(_finite(
            ir.get("cell_type", 0), 0))))
        _set_node_attr(node, "fractal", bool(ir.get("fractal", False)))
        self._add_procedural_uvw(node, ir)
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _noise(self, ir):
        node = self._new("VRayNodeTexNoiseMax", "Noise")
        self._set_or_link(node, "color1", self._child(
            ir, ("color1", "a", "map1"), (0.0, 0.0, 0.0, 1.0)))
        self._set_or_link(node, "color2", self._child(
            ir, ("color2", "b", "map2"), (1.0, 1.0, 1.0, 1.0)))
        for attr, key, default in (
                ("size", "size", 25.0), ("phase", "phase", 0.0),
                ("iterations", "levels", 3.0),
                ("low", "low_threshold", 0.0),
                ("high", "high_threshold", 1.0)):
            _set_node_attr(node, attr, _finite(ir.get(key, default), default))
        _set_node_attr(node, "type", str(int(_finite(
            ir.get("noise_type", 0), 0))))
        self._add_procedural_uvw(node, ir)
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _add_procedural_uvw(self, node, ir):
        if (_input_by_attr(node, "uvwgen") is None or
                not vray_requires_explicit_uvw(ir, procedural=True)):
            return
        uvw = self._new("VRayNodeUVWMapping", "MAX UV Mapping")
        _safe_set(uvw, "mapping_node_type", "UV")
        scale = _first(
            ir, ("uv_scale", "xyz_tiling"), (1.0, 1.0, 1.0))
        offset = _first(
            ir, ("uv_offset", "xyz_offset"), (0.0, 0.0, 0.0))
        mapping = max_uv_to_vray_place2d(
            scale,
            offset,
            _first(ir, ("rotation", "w_angle"), 0.0),
            centered=bool(ir.get("center_tiling", False)),
        )
        channel = max(1, int(_finite(
            ir.get("map_channel", ir.get("uv_channel", 1)), 1)))
        uv_group = getattr(uvw, "UVWGenMayaPlace2dTexture", None)
        uv_layer = self._uv_layer_name(channel)
        _safe_set(uv_group, "uv_set_name", uv_layer)
        _safe_set(uv_group, "uvw_channel", channel)
        _set_node_attr(uvw, "uvw_channel", channel)
        _set_node_attr(uvw, "repeat_u", mapping[0])
        _set_node_attr(uvw, "repeat_v", mapping[1])
        _set_node_attr(uvw, "offset_u", mapping[2])
        _set_node_attr(uvw, "offset_v", mapping[3])
        _set_node_attr(uvw, "rotate_uv", mapping[4])
        _set_node_attr(uvw, "wrap_u", True)
        _set_node_attr(uvw, "wrap_v", True)
        _safe_id_set(uvw, "maxasset_source_uv_channel", channel)
        _safe_id_set(uvw, "maxasset_source_uv_set", uv_layer)
        self._link_socket(
            _node_output(uvw, "Mapping"), uvw, node, attr="uvwgen")

    def _falloff_side(self, ir, index):
        color = self._build(ir.get("color%d" % index, (0, 0, 0, 1)))
        map_ir = ir.get("map%d" % index)
        if not ir.get("map%d_on" % index, map_ir is not None) or map_ir is None:
            return color
        # MAX persists map amounts as either a 0..1 factor or a 0..100
        # percentage.  More importantly, a fully enabled map is *not* a
        # TexMix operation: it replaces the swatch exactly.  Routing that
        # common case through V-Ray TexMix made the V-Ray node evaluate the
        # stored Color 1/2 defaults before its deferred map link, visibly
        # darkening Corona Falloff sides (notably the cream fabric graph).
        amount = max(0.0, min(1.0, _finite(
            ir.get("map%d_amount" % index,
                   ir.get("amount_%s" % (
                       "a" if index == 1 else "b"), 1.0)), 1.0)))
        mapped = self._build(map_ir)
        if amount <= 1.0e-8:
            return color
        if amount >= 1.0 - 1.0e-8:
            return mapped
        return self._mix_results(
            color, mapped, amount, "Falloff Map %d Amount" % index)

    def _curve(self, input_result, points, label="MAX Curve"):
        # Use the same tangent-aware sampler as StandardTextureOutput.  The
        # V-Ray Remap node exports its Combined curve once; recreating all four
        # auxiliary Blender curves used to lose MAX tangents and could also
        # edit a duplicate hidden curve node instead of the one V-Ray exports.
        return self._remap_curves(
            input_result, (points,), combined=True, label=label)

    def _falloff(self, ir):
        first = self._falloff_side(ir, 1)
        second = self._falloff_side(ir, 2)
        falloff = self._new("VRayNodeTexFalloff", "Falloff")
        falloff_type = int(_finite(ir.get("falloff_type", 2), 2))
        _set_node_attr(falloff, "type", str(
            falloff_type if falloff_type in {0, 1, 2, 4} else 0))
        _set_node_attr(falloff, "direction_type", str(max(
            0, min(9, int(_finite(ir.get("falloff_direction", 0), 0))))))
        # MAX Falloff can explicitly override the parent material IOR.  The
        # previous lookup always preferred ``material_ior`` once the parser
        # annotated the graph, even when Override Material IOR was enabled.
        # In common Corona fabric graphs this turned an authored 1.6 into the
        # material's 999 sentinel (clamped to V-Ray/Blender's maximum 20),
        # producing a much brighter, flatter angular colour response.
        falloff_ior = (
            ir.get("ior", 1.6)
            if bool(ir.get("ior_override", False))
            else ir.get("material_ior", ir.get("ior", 1.6))
        )
        _set_node_attr(falloff, "fresnel_ior", max(
            1.0, _finite(falloff_ior, 1.6)))
        _set_node_attr(falloff, "dist_extrapolate", bool(
            ir.get("extrapolate", False)))
        _set_node_attr(falloff, "dist_near", _finite(
            ir.get("near_distance", 0.0), 0.0))
        _set_node_attr(falloff, "dist_far", _finite(
            ir.get("far_distance", 100.0), 100.0))
        # TexFalloff dynamically rebuilds its sockets when Type or Direction
        # changes.  Configure those properties before creating links;
        # otherwise V-Ray silently removes the already-connected colour maps
        # for types whose socket layout differs from the node default.
        self._set_or_link(falloff, "color1", first)
        self._set_or_link(falloff, "color2", second)
        points = ir.get("mix_curve_points") or ()
        if points:
            _safe_set(falloff.TexFalloff, "use_blend_curve", True)
            _safe_id_set(falloff, "maxasset_falloff_use_curve", True)
            _safe_id_set(falloff, "maxasset_falloff_curve_points", len(points))
            blend = _GraphResult(
                _node_output(falloff, "Blend Output"), falloff, "value")
            # TexFalloff exposes ``use_blend_curve`` only as a derived,
            # non-exported UI property in V-Ray for Blender.  Keep the MAX
            # curve as an explicit TexRemap so it is exported correctly, and
            # name it clearly enough that users can see that Use Curve is
            # active in the node graph.
            remapped = self._curve(blend, points, "Falloff Use Curve")
            # V-Ray TexFalloff's Blend Output follows TexMix convention:
            # zero selects Front/Color 1 and one selects Side/Color 2.  Apply
            # the authored MAX curve directly, without X mirroring, inversion
            # or swapping the two source colours.
            return self._mix_results(first, second, remapped, "Falloff Mix")
        _safe_set(falloff.TexFalloff, "use_blend_curve", False)
        _safe_id_set(falloff, "maxasset_falloff_use_curve", False)
        return _GraphResult(_node_output(falloff, "Color"), falloff, "color")

    def _mask(self, ir):
        source = self._child(
            ir, ("input", "source", "map", "texture"), (0.8, 0.8, 0.8, 1.0))
        mask = self._child(ir, ("mask", "factor"), 1.0)
        if bool(ir.get("invert", ir.get("mask_inverted", False))):
            inv = self._new("VRayNodeTexInvert", "Mask Invert")
            self._set_or_link(inv, "texture", mask)
            mask = _GraphResult(_node_output(inv, "Color"), inv, "color")
        return self._operation(source, mask, "MULTIPLY", "Mask")

    def _composite(self, ir):
        # Keep the original layer indices, including disabled/empty slots.
        # TexLayeredMax's numbered Texture/Mask/Blend sockets are the native
        # serialized MAX layer order; compacting the list would make later
        # layers no longer correspond to their saved blend/opacity entries.
        layers = [layer for layer in (ir.get("layers") or ())
                  if isinstance(layer, Mapping)]
        if not layers:
            return self._constant(
                (0.0, 0.0, 0.0, 0.0), label="Composite Base")

        # V-Ray exposes the native 3ds Max Composite evaluator directly as
        # TexLayeredMax.  It supports the complete MAX blend-mode enum
        # (including Color Dodge, Overlay, Soft Light, Hue, etc.), masks and
        # independent per-layer opacity.  The previous chain of TexMix and
        # TexAColorOp nodes could express only seven arithmetic modes; every
        # other mode silently collapsed to a normal full-strength mix.
        node = self._new("VRayNodeTexLayeredMax", "Composite")
        try:
            from vray_blender.nodes.specials.texture import (
                VRayNodeTexLayeredMax)
            while int(getattr(node, "layers", 0)) < len(layers):
                VRayNodeTexLayeredMax.addLayer(
                    node, int(node.layers) + 1)
        except (AttributeError, ImportError, RuntimeError, TypeError) as exc:
            self.warnings.append(
                "Cannot allocate V-Ray Composite layers: %s" % exc)

        mode_codes = {
            "MIX": 0, "AVERAGE": 1, "ADD": 2, "SUBTRACT": 3,
            "DARKEN": 4, "MULTIPLY": 5, "COLOR_BURN": 6,
            "LINEAR_BURN": 7, "LIGHTEN": 8, "SCREEN": 9,
            "COLOR_DODGE": 10, "LINEAR_DODGE": 11,
            "SPOTLIGHT": 12, "SPOTLIGHT_BLEND": 13,
            "OVERLAY": 14, "SOFT_LIGHT": 15, "HARD_LIGHT": 16,
            "PIN_LIGHT": 17, "HARD_MIX": 18, "DIFFERENCE": 19,
            "EXCLUSION": 20, "HUE": 21, "SATURATION": 22,
            "COLOR": 23, "VALUE": 24,
        }
        for index, layer in enumerate(layers, 1):
            source_ir = _first(
                layer, ("input", "map", "texture"), None)
            enabled = bool(layer.get("enabled", True)) and source_ir is not None
            # A disabled MAX Composite layer is not evaluated by Max at all.
            # Apart from being semantically wrong, eagerly building it leaves
            # ColorCorrection/Falloff subgraphs as visible, misleading
            # orphans in the V-Ray editor.  Keep its numbered slot and blend
            # mode, but deliberately leave Texture/Mask unlinked and make the
            # layer inert through zero opacity.
            if enabled:
                self._set_or_link_socket(
                    node, "Texture %d" % index, self._build(source_ir))
            mask = layer.get("mask")
            if enabled and mask is not None:
                self._set_or_link_socket(
                    node, "Mask %d" % index, self._build(mask))
            opacity = (max(0.0, min(1.0, _finite(
                layer.get("opacity", 1.0), 1.0))) if enabled else 0.0)
            _socket_value(_layered_input(node, "Opacity %d" % index), opacity)
            try:
                blend_code = int(layer.get("blend_code"))
            except (TypeError, ValueError, OverflowError):
                blend_code = mode_codes.get(str(
                    layer.get("blend", "MIX") or "MIX").upper(), 0)
            _socket_value(
                _layered_input(node, "Blend Mode %d" % index),
                str(max(0, min(24, blend_code))))

        # The V-Ray node is born with two layers.  A one-layer MAX Composite
        # keeps that spare layer inert rather than allowing its default white
        # texture to overwrite the authored base layer.
        for index in range(len(layers) + 1, int(getattr(node, "layers", 0)) + 1):
            _socket_value(_layered_input(node, "Opacity %d" % index), 0.0)

        _safe_id_set(node, "maxasset_composite_layer_count", len(layers))
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _renderer_ao(self, ir):
        node = self._new("VRayNodeTexDirt", str(
            ir.get("source_type") or "VRayDirt"))
        self._set_or_link(node, "white_color", self._child(
            ir, ("unoccluded", "color1", "a"), (1, 1, 1, 1)))
        self._set_or_link(node, "black_color", self._child(
            ir, ("occluded", "color2", "b"), (0, 0, 0, 1)))
        for attr, key, default in (
                ("radius", "distance", 1.0),
                ("distribution", "distribution", 1.0),
                ("falloff", "falloff", 0.0),
                ("glossiness", "glossiness", 1.0)):
            _set_node_attr(node, attr, _finite(ir.get(key, default), default))
        _set_node_attr(node, "subdivs", max(1, int(_finite(
            ir.get("samples", 16), 16))))
        _set_node_attr(node, "invert_normal", bool(
            ir.get("inside", ir.get("invert_normal", True))))
        _set_node_attr(node, "consider_same_object_only", bool(
            ir.get("only_local", False)))
        return _GraphResult(_node_output(node, "Color"), node, "color")

    _ao = _renderer_ao

    def _triplanar(self, ir):
        node = self._new("VRayNodeTexTriPlanar", str(
            ir.get("source_type") or "Triplanar"))
        source = self._child(
            ir, ("input", "source", "map", "texture"), (0.5, 0.5, 0.5, 1.0))
        for attr, names in (
                ("texture_x", ("x", "front", "input")),
                ("texture_y", ("y", "side", "input")),
                ("texture_z", ("z", "input")),
                ("texture_negx", ("x", "front", "input")),
                ("texture_negy", ("y", "side", "input")),
                ("texture_negz", ("z", "input"))):
            child_ir = _first(ir, names, None)
            self._set_or_link(
                node, attr, self._build(child_ir) if child_ir is not None else source)
        _set_node_attr(node, "size", max(1.0e-8, _finite(
            ir.get("size", 1.0), 1.0)))
        _set_node_attr(node, "blend", max(0.0, _finite(
            ir.get("blend", ir.get("blending", 0.1)), 0.1)))
        return _GraphResult(_node_output(node, "Color"), node, "color")

    def _gradient(self, ir):
        node = self._new("VRayNodeTexGradRamp", "Gradient Ramp")
        self._add_procedural_uvw(node, ir)
        _set_node_attr(node, "gradient_type", str(int(_finite(
            ir.get("gradient_type", 4), 4))))
        try:
            # Creating TexGradRamp already creates and connects its native
            # VRayNodeColorRamp helper.  Reuse that helper instead of adding a
            # second ramp and leaving V-Ray's automatically-created one as an
            # isolated node in the material graph.
            ramp = None
            ramp_input = _input_by_attr(node, "color_ramp")
            if ramp_input is None:
                ramp_input = _input_by_name(node, "Color Ramp")
            if ramp_input is not None:
                for link in tuple(ramp_input.links):
                    candidate = getattr(link, "from_node", None)
                    if getattr(candidate, "bl_idname", "") == \
                            "VRayNodeColorRamp":
                        ramp = candidate
                        break
            if ramp is None:
                ramp = self._new("VRayNodeColorRamp", "MAX Gradient")
            else:
                ramp.label = "MAX Gradient"
            color_ramp = ramp.texture.color_ramp
            stops = (ir.get("stops") or ir.get("ramp_points") or
                     ir.get("points") or ())
            normalized = []
            for item in stops:
                if isinstance(item, Mapping):
                    normalized.append((
                        _finite(_first(item, ("position", "pos", "x"), 0.0), 0.0),
                        _rgba(_first(item, ("color", "value"), (0, 0, 0, 1))),
                        _first(item, ("input", "map", "texture"), None),
                        _finite(item.get("map_amount", 1.0), 1.0)))
                elif isinstance(item, Sequence) and len(item) >= 2:
                    normalized.append((
                        _finite(item[0], 0.0), _rgba(item[1]), None, 1.0))
            if not normalized:
                colors = list(ir.get("colors") or ())
                if colors:
                    positions = ([0.0, _finite(ir.get("position", 0.5), 0.5), 1.0]
                                 if len(colors) == 3 else
                                 [index / max(1, len(colors) - 1)
                                  for index in range(len(colors))])
                    normalized = [
                        (positions[index], _rgba(color),
                         color if isinstance(color, Mapping) else None, 1.0)
                        for index, color in enumerate(colors)
                    ]
            if len(normalized) >= 2:
                normalized.sort(key=lambda item: item[0])
                while len(color_ramp.elements) > 2:
                    color_ramp.elements.remove(color_ramp.elements[-1])
                color_ramp.elements[0].position = normalized[0][0]
                color_ramp.elements[0].color = normalized[0][1]
                color_ramp.elements[1].position = normalized[-1][0]
                color_ramp.elements[1].color = normalized[-1][1]
                for position, color, _map_ir, _amount in normalized[1:-1]:
                    element = color_ramp.elements.new(position)
                    element.color = color
                # V-Ray mirrors ColorRamp elements as dynamic ``Point N``
                # inputs from a depsgraph callback.  Invoke the same socket
                # synchronizer now so mapped stops can be connected during
                # this import instead of appearing missing until the user
                # reconnects or touches the ramp.
                try:
                    from vray_blender.nodes.specials.gradient_ramp import \
                        _manageRampSockets
                    _manageRampSockets(ramp, color_ramp)
                except (AttributeError, ImportError, ReferenceError,
                        RuntimeError, TypeError, ValueError):
                    pass
                # V-Ray Color Ramp exposes one native input per stop.  Link
                # authored MAX maps to those sockets and preserve the saved
                # per-stop map amount with a native Mix node when necessary.
                for index, (_position, color, map_ir, amount) in enumerate(
                        normalized, 1):
                    if map_ir is None:
                        continue
                    mapped = self._build(map_ir)
                    if amount < 1.0 - 1.0e-8:
                        mapped = self._mix_results(
                            self._constant(color), mapped, amount,
                            "Gradient Stop %d Amount" % index)
                    target_name = "Point %d" % index
                    target = ramp.inputs.get(target_name)
                    self._link_socket(
                        mapped.socket, mapped.node, ramp,
                        target_socket=target,
                        target_socket_name=target_name,
                        semantic=mapped.semantic)
            interpolation = str(ir.get("interpolation", "LINEAR")).upper()
            color_ramp.interpolation = {
                "CONSTANT": "CONSTANT", "EASE": "EASE",
                "CARDINAL": "CARDINAL", "B_SPLINE": "B_SPLINE",
            }.get(interpolation, "LINEAR")
            self._link_socket(
                _node_output(ramp, "Ramp"), ramp, node, attr="color_ramp")
        except Exception as exc:
            self.warnings.append("Gradient ramp colors: %s" % exc)
        source_map = _first(
            ir, ("source_map", "input", "source", "map", "texture"), None)
        if source_map is not None and bool(ir.get("source_map_on", True)):
            self._set_or_link(node, "texture_map", self._build(source_map))
        for attr, key, default in (
                ("noise_amount", "noise_amount", 0.0),
                ("noise_size", "noise_size", 1.0),
                ("noise_phase", "noise_phase", 0.0),
                ("noise_levels", "noise_levels", 4.0),
                ("noise_treshold_low", "low_threshold", 0.0),
                ("noise_treshold_high", "high_threshold", 1.0),
                ("noise_smooth", "threshold_smoothing", 0.0)):
            _set_node_attr(node, attr, _finite(ir.get(key, default), default))
        _set_node_attr(node, "noise_type", str(int(_finite(
            ir.get("noise_type", 0), 0))))
        return _GraphResult(_node_output(node, "Color"), node, "color")

    _gradient_ramp = _gradient

    def _output(self, ir):
        source = self._child(
            ir, ("input", "source", "map", "texture"), (1, 1, 1, 1))
        node = self._new("VRayNodeTexOutput", "Output")
        self._set_or_link(node, "texmap", source)
        multiplier = _finite(ir.get(
            "output_amount", ir.get("output_mult", 1.0)), 1.0)
        _set_node_attr(node, "output_mult", (
            multiplier, multiplier, multiplier))
        _set_node_attr(node, "bump_amount", _finite(
            ir.get("bump_amount", 1.0), 1.0))
        _set_node_attr(node, "invert", bool(ir.get("invert", False)))
        _set_node_attr(node, "output_clamp", bool(ir.get(
            "output_clamp", ir.get("clamp", False))))
        return _GraphResult(_node_output(node, "Color"), node, source.semantic)

    def _multi_map(self, ir):
        raw_items = _first(ir, ("items", "maps", "inputs"), ())
        if not isinstance(raw_items, Sequence) or isinstance(
                raw_items, (str, bytes, bytearray)):
            raw_items = (raw_items,) if raw_items is not None else ()
        if not raw_items:
            return self._unknown(ir)

        # TexMulti is the native V-Ray equivalent of both VRayMultiSubTex and
        # CoronaMultiMap.  Its texture list is represented by custom dynamic
        # sockets rather than the static ``textures_list`` descriptor input.
        # Use the public V-Ray socket API so the regular V-Ray exporter writes
        # textures_list and ids_list exactly as an authored TexMulti node.
        node = None
        try:
            node = self._new("VRayNodeTexMulti", str(
                ir.get("source_type") or "Multi Map"))
            from vray_blender.nodes.sockets import (
                addInput, moveExtendSocketToBottom)
        except (AttributeError, ImportError, RuntimeError, TypeError) as exc:
            # Do not leave an inert native node in the material when an older
            # V-Ray runtime registers the node class but not its dynamic
            # socket API.  The returned first-enabled fallback remains the
            # only graph branch in that case.
            try:
                if node is not None:
                    self.created_nodes.remove(node)
                    self.tree.nodes.remove(node)
            except (ReferenceError, RuntimeError, ValueError):
                pass
            enabled = []
            for item in raw_items:
                if isinstance(item, Mapping) and any(
                        key in item for key in
                        ("input", "map", "texture", "source")):
                    if not bool(item.get("enabled", True)):
                        continue
                    child = _first(
                        item, ("input", "map", "texture", "source"), None)
                else:
                    child = item
                if child is not None:
                    enabled.append(child)
            self.warnings.append(
                "Native TexMulti is unavailable; using first enabled map: %s"
                % exc)
            return (self._build(enabled[0]) if enabled
                    else self._constant(
                        _first(ir, ("default", "fallback"),
                               (0.5, 0.5, 0.5, 1.0)),
                        label="Multi Map Default"))

        tex_sockets = [socket for socket in node.inputs
                       if socket.bl_idname == "VRaySocketTexMulti"]
        while len(tex_sockets) < len(raw_items):
            addInput(node, "VRaySocketTexMulti",
                     "Texture %d" % (len(tex_sockets) + 1))
            moveExtendSocketToBottom(node)
            tex_sockets = [socket for socket in node.inputs
                           if socket.bl_idname == "VRaySocketTexMulti"]

        # V-Ray 7.40 creates five enabled TexMulti slots by default.  Source
        # MAX maps may contain fewer slots, so leaving the unused sockets at
        # their defaults would export additional grey textures and change the
        # random distribution.  Keep the sockets for V-Ray UI stability but
        # exclude every slot not authored by the source graph.
        for socket in tex_sockets[len(raw_items):]:
            try:
                socket.use = False
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass

        weights = []
        enabled_count = 0
        for index, raw_item in enumerate(raw_items):
            socket = tex_sockets[index]
            if isinstance(raw_item, Mapping) and any(
                    key in raw_item for key in
                    ("input", "map", "texture", "source")):
                child_ir = _first(
                    raw_item, ("input", "map", "texture", "source"), None)
                enabled = bool(raw_item.get("enabled", True))
                source_id = int(_finite(
                    raw_item.get("source_id", index + 1), index + 1))
                weight = max(0.0, _finite(
                    raw_item.get("weight", raw_item.get("frequency", 1.0)),
                    1.0))
            else:
                child_ir = raw_item
                enabled = child_ir is not None
                source_id = index + 1
                weight = 1.0
            enabled = enabled and child_ir is not None and weight > 0.0
            try:
                socket.id = max(0, source_id)
                socket.use = enabled
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass
            weights.append(weight)
            if enabled:
                enabled_count += 1
                child = self._build(child_ir)
                self._link_socket(
                    child.socket, child.node, node, target_socket=socket,
                    target_socket_name=socket.name,
                    semantic=child.semantic)

        # The parser currently exposes object-random selection.  V-Ray's
        # composite-key scene-name seed is stable per imported object and does
        # not depend on users assigning Object IDs manually.
        mode = str(ir.get("mode", "object_random") or "object_random")
        if mode.casefold() in {"object_random", "random", "composite"}:
            _set_node_attr(node, "mode", "12")
            for attr in (
                    "random_mode_node_handle", "random_mode_render_id",
                    "random_mode_node_name", "random_mode_particle_id",
                    "random_mode_instance_id",
                    "random_mode_polygon_selection", "random_mode_object_id",
                    "random_mode_mesh_element", "random_mode_user_attribute"):
                _set_node_attr(node, attr, False)
            _set_node_attr(node, "random_mode_scene_name", True)
        elif mode.casefold() in {"face", "face_id", "material_id"}:
            _set_node_attr(node, "mode", "0")
        elif mode.casefold() in {"object", "object_id"}:
            _set_node_attr(node, "mode", "1")
        _set_node_attr(node, "seed", int(_finite(ir.get("seed", 0), 0)))
        _set_node_attr(node, "default_texture", _rgba(_first(
            ir, ("default", "fallback"), (0.5, 0.5, 0.5, 1.0))))
        _safe_id_set(node, "maxasset_multi_map_renderer", str(
            ir.get("renderer") or ""))
        _safe_id_set(node, "maxasset_multi_map_mode", mode)
        _safe_id_set(node, "maxasset_multi_map_weights", json.dumps(weights))
        _safe_id_set(node, "maxasset_multi_map_enabled_count", enabled_count)
        if len({round(value, 9) for value in weights if value > 0.0}) > 1:
            # V-Ray for Blender 7.40's TexMulti exporter exposes IDs and
            # enable flags through its custom sockets, but not the plug-in's
            # random_weights list. Keep the values losslessly as metadata.
            self.warnings.append(
                "MultiMap frequency weights are retained as metadata; "
                "V-Ray for Blender 7.40 does not export random_weights")
        role = self._role(ir)
        return _GraphResult(
            _node_output(node, "Color"), node,
            "value" if role in self._SCALAR_ROLES else "color")

    def _uvw_randomizer(self, ir):
        before = len(self.created_nodes)
        result = self._child(
            ir, ("input", "source", "map", "texture"),
            (0.5, 0.5, 0.5, 1.0))
        candidates = [
            node for node in reversed(self.created_nodes[before:])
            if _input_by_attr(node, "uvwgen") is not None]
        target = (result.node if result.node is not None and
                  _input_by_attr(result.node, "uvwgen") is not None
                  else (candidates[0] if candidates else None))
        if target is None:
            self.warnings.append(
                "UVW Randomizer input has no native V-Ray uvwgen socket; "
                "the source map was kept unchanged")
            _safe_id_set(result.node, "maxasset_uvw_randomizer", repr(dict(ir)))
            return result

        randomizer = None
        try:
            randomizer = self._new(
                "VRayNodeUVWGenRandomizer",
                str(ir.get("source_type") or "UVW Randomizer"))
            randomizer_input = _input_by_attr(randomizer, "input")
            randomizer_output = _node_output(randomizer, "Mapping")
            target_input = _input_by_attr(target, "uvwgen")
            if (randomizer_input is None or randomizer_output is None or
                    target_input is None):
                raise RuntimeError("required UVW Randomizer sockets are missing")
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.warnings.append(
                "Native UVWGenRandomizer is unavailable; source mapping was "
                "kept unchanged: %s" % exc)
            try:
                if randomizer is not None:
                    self.created_nodes.remove(randomizer)
                    self.tree.nodes.remove(randomizer)
            except (ReferenceError, RuntimeError, ValueError):
                pass
            _safe_id_set(result.node, "maxasset_uvw_randomizer", repr(dict(ir)))
            return result

        # If the source map already had an authored non-identity placement,
        # move that intended edge to the randomizer's Input. Otherwise leave
        # Input empty and V-Ray exports its shared default UVWGenChannel.
        binding_key = (target.as_pointer(), "uvwgen")
        previous = self.bindings.pop(binding_key, None)
        if previous is not None:
            previous_output = _resolve_output(
                previous["source_node"], previous["source_socket"],
                previous["semantic"])
            self._link_socket(
                previous_output, previous["source_node"],
                randomizer, attr="input", semantic=previous["semantic"])
        else:
            for link in tuple(target_input.links):
                try:
                    self.tree.links.remove(link)
                    self._link_socket(
                        link.from_socket, link.from_node, randomizer,
                        attr="input", semantic="color")
                except (AttributeError, ReferenceError, RuntimeError,
                        TypeError, ValueError):
                    continue
        self._link_socket(
            randomizer_output, randomizer, target, attr="uvwgen",
            semantic="color")

        def vector(name, default):
            return _rgba(ir.get(name, default), (*default, 1.0))[:3]

        offset_min = vector("offset_min", (0.0, 0.0, 0.0))
        offset_max = vector("offset_max", (0.0, 0.0, 0.0))
        offset_step = vector("offset_step", (0.0, 0.0, 0.0))
        rotation_min = vector("rotation_min", (0.0, 0.0, 0.0))
        rotation_max = vector("rotation_max", (0.0, 0.0, 0.0))
        rotation_step = vector("rotation_step", (0.0, 0.0, 0.0))
        scale_min = vector("scale_min", (1.0, 1.0, 1.0))
        scale_max = vector("scale_max", (1.0, 1.0, 1.0))
        scale_step = vector("scale_step", (0.0, 0.0, 0.0))
        for attr, value in (
                ("seed", int(_finite(ir.get("seed", 0), 0))),
                ("variance_u_min", offset_min[0]),
                ("variance_u_max", offset_max[0]),
                ("variance_u_steps", offset_step[0]),
                ("variance_v_min", offset_min[1]),
                ("variance_v_max", offset_max[1]),
                ("variance_v_steps", offset_step[1]),
                ("variance_rot_min", rotation_min[2]),
                ("variance_rot_max", rotation_max[2]),
                ("variance_rot_steps", rotation_step[2]),
                ("variance_uscale_min", scale_min[0] * 100.0),
                ("variance_uscale_max", scale_max[0] * 100.0),
                ("variance_uscale_steps", scale_step[0] * 100.0),
                ("variance_vscale_min", scale_min[1] * 100.0),
                ("variance_vscale_max", scale_max[1] * 100.0),
                ("variance_vscale_steps", scale_step[1] * 100.0),
                ("variance_vscale_unlocked", not bool(
                    ir.get("lock_scale", True))),
                ("variance_u_flip", bool(ir.get("flip_u", False))),
                ("variance_v_flip", bool(ir.get("flip_v", False)))):
            _set_node_attr(randomizer, attr, value)
        _safe_id_set(randomizer, "maxasset_uvw_randomizer_renderer", str(
            ir.get("renderer") or ""))
        _safe_id_set(randomizer, "maxasset_uvw_randomizer_ir", repr(dict(ir)))
        if (any(abs(value) > 1.0e-8 for value in rotation_min[:2]) or
                any(abs(value) > 1.0e-8 for value in rotation_max[:2])):
            self.warnings.append(
                "UVWGenRandomizer is 2D; MAX X/Y rotation ranges are retained "
                "as metadata while V-Ray uses the authored Z range")
        return result

    def _unknown(self, ir):
        nested = _first(
            ir, ("input", "source", "map", "texture", "color"), None)
        if nested is not None and nested is not ir:
            self.warnings.append(
                "Unsupported V-Ray map %s passed through its input" %
                str(ir.get("source_type") or ir.get("type") or "Unknown"))
            return self._build(nested)
        self.warnings.append(
            "Unsupported V-Ray map: %s" %
            str(ir.get("source_type") or ir.get("type") or "Unknown"))
        return self._constant(
            _first(ir, ("value", "color"), (0.5, 0.5, 0.5, 1.0)),
            label=str(ir.get("source_type") or "Unsupported MAX Map"))


def _set_material_input(builder, brdf, attr, graph, fallback):
    if graph is not None:
        return builder._set_or_link(brdf, attr, builder.build(graph))
    return _set_node_attr(brdf, attr, fallback)


def arrange_native_material(material) -> bool:
    """Lay out a native V-Ray material graph without a Shader Editor context.

    The bundled Node Arrange extension operates on Blender Shader Editor
    trees.  Native V-Ray graphs are intentionally excluded from that queue,
    so they previously retained the creation order and piled up around the
    origin.  This small DAG layout keeps the V-Ray output on the right and
    orders each upstream branch by its destination socket.  It is safe in
    background imports and does not modify a graph's nodes or links.
    """

    try:
        tree = material.node_tree
        nodes = tuple(tree.nodes)
        links = tuple(tree.links)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return False
    if len(nodes) < 2 or not any(
            node.bl_idname == "VRayNodeOutputMaterial" for node in nodes):
        return False

    node_index = {node: index for index, node in enumerate(nodes)}
    outgoing = {node: [] for node in nodes}
    for link in links:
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
        value = 1 + max(
            (node_depth(link.to_node, visiting) for link in targets),
            default=-1,
        )
        visiting.discard(node)
        depth[node] = value
        return value

    def socket_index(collection, socket):
        try:
            return tuple(collection).index(socket)
        except (AttributeError, ValueError):
            return 999

    paths = {}

    def branch_path(node, visiting=None):
        if node in paths:
            return paths[node]
        visiting = set() if visiting is None else visiting
        if node in visiting:
            return ((999, node_index[node]),)
        visiting.add(node)
        candidates = []
        for link in outgoing.get(node, ()):
            candidates.append(branch_path(link.to_node, visiting) + ((
                socket_index(link.to_node.inputs, link.to_socket),
                socket_index(link.from_node.outputs, link.from_socket),
            ),))
        visiting.discard(node)
        value = min(candidates) if candidates else ((
            0 if node.bl_idname == "VRayNodeOutputMaterial" else 999,
            node_index[node],
        ),)
        paths[node] = value
        return value

    def node_height(node):
        try:
            measured = float(node.dimensions.y)
        except (AttributeError, TypeError, ValueError):
            measured = 0.0
        sockets = max(len(tuple(node.inputs)), len(tuple(node.outputs)), 3)
        return max(120.0, measured, 42.0 + 19.0 * sockets)

    for node in nodes:
        node_depth(node)
    columns = {}
    for node, level in depth.items():
        columns.setdefault(level, []).append(node)

    x_by_level = {0: 760.0}
    for level in range(1, max(columns, default=0) + 1):
        width = max(
            (float(getattr(node, "width", 160.0) or 160.0)
             for node in columns.get(level, ())),
            default=160.0,
        )
        x_by_level[level] = x_by_level[level - 1] - width - 140.0
    for level, column in columns.items():
        column.sort(key=lambda node: (branch_path(node), node_index[node]))
        y = 0.0
        for node in column:
            node.location = (x_by_level.get(level, 760.0), y)
            y -= node_height(node) + 80.0
    try:
        tree.update_tag()
        material["io_scene_max_node_arranged"] = True
        material["io_scene_max_node_arrange_status"] = "NATIVE_VRAY"
        material["io_scene_max_node_arrange_pending"] = False
        material["maxasset_vray_node_layout"] = "DAG_V1"
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    return True


def build_native_material(material, source, *, scene=None, search_roots=(),
                          recursive_image_search=True, _clear_tree=True,
                          _add_output=True, _return_brdf=False):
    """Create a native, one-to-one V-Ray tree from parsed MAX material data."""

    if material is None or source is None or not should_use_vray(scene):
        return False
    _mark_scene_current_vray(scene or getattr(bpy.context, "scene", None))
    material_type = str(_source_get(
        source, "max_material_type", "") or "").upper()
    is_light_material = material_type in {"VRAY_LIGHT", "CORONA_LIGHT"}
    try:
        from vray_blender.nodes import tree_defaults

        with _scene_override(scene):
            tree_defaults.addMaterialNodeTree(material, addDefaultTree=False)
            if _clear_tree:
                material.node_tree.nodes.clear()
                try:
                    del material[_VRAY_LINK_BINDINGS_KEY]
                except (KeyError, AttributeError, ReferenceError, TypeError):
                    pass
            output = (material.node_tree.nodes.new("VRayNodeOutputMaterial")
                      if _add_output else None)
            brdf = material.node_tree.nodes.new(
                "VRayNodeBRDFLight" if is_light_material
                else "VRayNodeBRDFVRayMtl")
            if output is not None:
                _link(material.node_tree, _node_output(brdf, "BRDF"),
                      output.inputs.get("Material"))
                output.location = (520.0, 0.0)
            brdf.location = (180.0, 0.0)

            builder = _VRayGraphBuilder(
                material, search_roots=search_roots,
                recursive=recursive_image_search)
            generic_graphs = dict(_source_get(source, "graphs", {}) or {})
            native_graphs = dict(_source_get(
                source, "vray_graphs", {}) or {})
            if is_light_material:
                # VRayLightMtl and CoronaLightMtl are emissive BRDFs, not
                # ordinary VRayMtl self-illumination.  Feed their original
                # MAX graph and switches directly into V-Ray's BRDFLight so
                # exposure compensation, opacity and back-side emission stay
                # renderer-native.
                emission = _source_get(
                    source, "emissive", (1.0, 1.0, 1.0))
                emission_graph = generic_graphs.get("emission")
                _set_material_input(
                    builder, brdf, "color", emission_graph, emission)
                _set_node_attr(
                    brdf, "colorMultiplier", max(0.0, _finite(
                        _source_get(source, "emission_strength", 1.0), 1.0)))
                alpha_graph = generic_graphs.get("alpha")
                opacity_value = max(0.0, min(1.0, _finite(
                    _source_get(source, "opacity", 1.0), 1.0)))
                _set_material_input(
                    builder, brdf, "transparency", alpha_graph,
                    (opacity_value, opacity_value, opacity_value, 1.0))
                _set_node_attr(brdf, "transparency_invert", False)
                _set_node_attr(brdf, "emitOnBackSide", bool(_source_get(
                    source, "emission_two_sided", False)))
                _set_node_attr(brdf, "compensateExposure", bool(_source_get(
                    source, "emission_compensate_exposure", False)))
                _set_node_attr(brdf, "multiplyByOpacity", bool(_source_get(
                    source, "emission_multiply_by_opacity", False)))
                # Corona exposes an explicit Emit Light switch. V-Ray's
                # direct-illumination switch has no BRDFLight socket; it is
                # retained below as metadata while Affect GI stays enabled.
                affect_gi = (bool(_source_get(
                    source, "emission_cast_light", True))
                    if material_type == "CORONA_LIGHT" else True)
                _set_node_attr(brdf, "affect_gi", affect_gi)
                _safe_id_set(brdf, "maxasset_emission_direct_illumination",
                             bool(_source_get(
                                 source, "emission_direct_illumination", False)))
                _safe_id_set(brdf, "maxasset_emission_directionality",
                             _finite(_source_get(
                                 source, "emission_directionality", 0.0), 0.0))

                builder.finalize_links()
                builder.persist_links()
                material.diffuse_color = _rgba(emission)
                _safe_id_set(material, "maxasset_vray_native", True)
                _safe_id_set(
                    material, "maxasset_vray_backend",
                    "MaxAsset one-to-one V-Ray nodes")
                _safe_id_set(material, "maxasset_vray_integration_version",
                             VRAY_INTEGRATION_VERSION)
                _safe_id_set(material, "maxasset_vray_source_material_type",
                             material_type)
                _safe_id_set(material, "maxasset_vray_graph_warnings",
                             "\n".join(builder.warnings[:64]))
                try:
                    if "maxasset_vray_conversion_error" in material:
                        del material["maxasset_vray_conversion_error"]
                except (KeyError, ReferenceError, TypeError):
                    pass
                if _add_output:
                    arrange_native_material(material)
                else:
                    material.node_tree.update_tag()
                _schedule_serialized_link_repair(material)
                return brdf if _return_brdf else True
            if material_type == "VRAY":
                graph_roles = native_graphs
                diffuse = _source_get(
                    source, "vray_source_diffuse", (0.8, 0.8, 0.8))
                reflect = _source_get(
                    source, "vray_reflection_color", (1.0, 1.0, 1.0))
                refract = _source_get(
                    source, "vray_refraction_color", (0.0, 0.0, 0.0))
                opacity = _source_get(
                    source, "vray_opacity_color", (1.0, 1.0, 1.0))
                reflect_gloss = _finite(_source_get(
                    source, "vray_reflection_glossiness", 0.6), 0.6)
                refract_gloss = _finite(_source_get(
                    source, "vray_refraction_glossiness", 1.0), 1.0)
                reflect_ior = max(1.0, _finite(_source_get(
                    source, "vray_reflection_ior", 1.6), 1.6))
                refract_ior = max(1.0, _finite(_source_get(
                    source, "vray_refraction_ior", 1.52), 1.52))
                use_roughness = bool(_source_get(
                    source, "vray_use_roughness", False))
            elif material_type == "CORONA_LEGACY":
                # Corona Legacy and VRayMtl both expose colour, glossiness and
                # IOR controls.  Use the saved Corona values directly here;
                # the generic fields below are Principled-ready approximations
                # (for example glossiness has already been inverted there).
                graph_roles = dict(_source_get(
                    source, "corona_vray_graphs", {}) or generic_graphs)
                diffuse = _source_get(
                    source, "corona_diffuse_color",
                    _source_get(source, "diffuse", (0.8, 0.8, 0.8)))
                reflect = _source_get(
                    source, "corona_reflection_color",
                    _source_get(source, "specular", (1.0, 1.0, 1.0)))
                refract = _source_get(
                    source, "corona_refraction_color", (0.0, 0.0, 0.0))
                opacity = _source_get(
                    source, "corona_opacity_color", (1.0, 1.0, 1.0))
                reflect_gloss = _finite(_source_get(
                    source, "corona_reflection_glossiness", 0.6), 0.6)
                refract_gloss = _finite(_source_get(
                    source, "corona_refraction_glossiness", 1.0), 1.0)
                reflect_ior = max(1.0, _finite(_source_get(
                    source, "corona_fresnel_ior", 1.52), 1.52))
                refract_ior = max(1.0, _finite(_source_get(
                    source, "corona_refraction_ior", 1.52), 1.52))
                use_roughness = False
            elif material_type == "CORONA_PHYSICAL":
                # Do not reuse the generic values below: those are built for
                # Principled BSDF and contain already-converted domains (most
                # notably inverted gloss/roughness).  Corona Physical is
                # instead expressed directly with V-Ray's BRDFVRayMtl using
                # the raw Corona scalars and texture IR preserved by
                # get_corophysical_material().
                graph_roles = dict(_source_get(
                    source, "corona_physical_graphs", {}) or {})
                diffuse = _source_get(
                    source, "corona_physical_base_color", (0.8, 0.8, 0.8))
                reflect = _source_get(
                    source, "corona_physical_edge_color", (1.0, 1.0, 1.0))
                transmission = max(0.0, min(1.0, _finite(_source_get(
                    source, "corona_physical_transmission", 0.0), 0.0)))
                refract = (transmission, transmission, transmission)
                opacity = _source_get(
                    source, "corona_physical_opacity_color", (1, 1, 1))
                roughness_mode = int(_finite(_source_get(
                    source, "corona_physical_roughness_mode", 0), 0))
                raw_roughness = max(0.0, min(1.0, _finite(_source_get(
                    source, "corona_physical_raw_roughness", 0.5), 0.5)))
                # Corona's alternate Glossiness UI stores the raw value as
                # glossiness. V-Ray can consume it untouched with Use
                # Roughness disabled. The ordinary Corona Physical UI is
                # roughness and therefore enables V-Ray's matching mode.
                use_roughness = roughness_mode != 1
                reflect_gloss = (
                    max(0.0, min(1.0, _finite(_source_get(
                        source, "corona_physical_roughness", raw_roughness),
                        raw_roughness)))
                    if use_roughness else raw_roughness)
                refract_gloss = reflect_gloss
                reflect_ior = refract_ior = max(1.0, _finite(_source_get(
                    source, "corona_physical_ior", 1.5), 1.5))
            else:
                graph_roles = generic_graphs
                diffuse = _source_get(source, "diffuse", (0.8, 0.8, 0.8))
                reflect = _source_get(source, "specular", (1.0, 1.0, 1.0))
                if material_type == "STANDARD":
                    # Standard/Blinn's Specular Color is a tint and its
                    # separate Specular Level controls the actual lobe
                    # intensity.  V-Ray's BRDFVRayMtl exposes one Reflection
                    # Color socket, so preserve both authored controls by
                    # multiplying them in scene-linear space. The MAX parser
                    # has already decoded the saved colour-picker sRGB swatch;
                    # doing another conversion here would make it too dark.
                    standard_level = _source_get(
                        source, "standard_specular_level",
                        _source_get(source, "glossines", 0.0))
                    reflect = _standard_vray_reflection_color(
                        reflect, standard_level)
                transmission = max(0.0, min(1.0, _finite(
                    _source_get(source, "transmission", 0.0), 0.0)))
                refract = (transmission, transmission, transmission)
                opacity_value = max(0.0, min(1.0, _finite(
                    _source_get(source, "opacity", 1.0), 1.0)))
                opacity = (opacity_value, opacity_value, opacity_value)
                saved_glossiness = max(0.0, min(1.0, _finite(
                    _source_get(source, "shinines", 0.6), 0.6)))
                use_roughness = material_type == "CORONA_PHYSICAL"
                reflect_gloss = (
                    1.0 - saved_glossiness
                    if use_roughness else saved_glossiness)
                refract_gloss = (
                    1.0 if material_type == "STANDARD" else
                    reflect_gloss if use_roughness else max(
                        0.0, min(1.0, _finite(
                            _source_get(source, "glossines", 1.0), 1.0))))
                reflect_ior = refract_ior = max(1.0, _finite(
                    _source_get(source, "refraction", 1.5), 1.5))

            roles = {
                "diffuse": graph_roles.get("diffuse", graph_roles.get("base_color")),
                "reflect": graph_roles.get("reflect", graph_roles.get("specular_color")),
                "reflect_glossiness": graph_roles.get(
                    "reflect_glossiness",
                    graph_roles.get("roughness" if use_roughness else "roughness_gloss")),
                "refract": graph_roles.get("refract", graph_roles.get("transmission")),
                "refract_glossiness": graph_roles.get(
                    "refract_glossiness",
                    graph_roles.get("transmission_roughness_gloss")),
                "opacity_color": graph_roles.get("opacity_color", graph_roles.get("alpha")),
                "bump_map": graph_roles.get("bump_map", graph_roles.get("normal")),
                "metalness": graph_roles.get("metalness", graph_roles.get("metallic")),
                "fresnel_ior": graph_roles.get(
                    "fresnel_ior", graph_roles.get("ior")),
                "refract_ior": graph_roles.get(
                    "refract_ior", graph_roles.get("ior")),
                "anisotropy": graph_roles.get("anisotropy"),
                "anisotropy_rotation": graph_roles.get(
                    "anisotropy_rotation"),
                "fog_color": graph_roles.get("volume_absorption"),
            }
            # V-Ray's update callback converts the existing glossiness socket
            # values when this mode changes.  Select the saved MAX domain
            # first, then write/link the authored values; doing it in the
            # opposite order silently changes a Corona roughness of 0.27 to
            # 0.73 before export.
            _set_node_attr(brdf, "option_use_roughness", use_roughness)
            # Corona Legacy has separate Fresnel and refraction IOR controls.
            # Disable V-Ray's coupling before assigning either socket, or the
            # second assignment overwrites the authored reflection response.
            fresnel_ior_locked = bool(_source_get(
                source, "vray_reflection_ior_locked",
                material_type != "CORONA_LEGACY"))
            _set_node_attr(brdf, "fresnel_ior_lock", fresnel_ior_locked)
            _set_material_input(builder, brdf, "diffuse", roles["diffuse"], diffuse)
            _set_material_input(builder, brdf, "reflect", roles["reflect"], reflect)
            _set_material_input(
                builder, brdf, "reflect_glossiness",
                roles["reflect_glossiness"], reflect_gloss)
            if material_type == "VRAY":
                _set_node_attr(
                    brdf, "hilight_glossiness",
                    max(0.0, min(1.0, _finite(_source_get(
                        source, "vray_hilight_glossiness", reflect_gloss),
                        reflect_gloss))))
                _set_node_attr(
                    brdf, "hilight_glossiness_lock", bool(_source_get(
                        source, "vray_hilight_glossiness_locked", True)))
            _set_material_input(builder, brdf, "refract", roles["refract"], refract)
            _set_material_input(
                builder, brdf, "refract_glossiness",
                roles["refract_glossiness"], refract_gloss)
            _set_material_input(
                builder, brdf, "opacity_color", roles["opacity_color"], opacity)
            _set_material_input(builder, brdf, "fresnel_ior", roles["fresnel_ior"],
                                reflect_ior)
            _set_material_input(builder, brdf, "refract_ior", roles["refract_ior"],
                                refract_ior)
            metallic_key = (
                "vray_source_metalness" if material_type == "VRAY" else
                "corona_physical_metallic"
                if material_type == "CORONA_PHYSICAL" else
                "metallic")
            _set_material_input(
                builder, brdf, "metalness", roles["metalness"],
                max(0.0, min(1.0, _finite(
                    _source_get(source, metallic_key, 0.0), 0.0))))
            anisotropy_key = ("corona_physical_anisotropy"
                              if material_type == "CORONA_PHYSICAL"
                              else "anisotropy")
            anisotropy_rotation_key = (
                "corona_physical_anisotropy_rotation"
                if material_type == "CORONA_PHYSICAL"
                else "anisotropy_rotation")
            _set_material_input(
                builder, brdf, "anisotropy", roles["anisotropy"],
                _finite(_source_get(source, anisotropy_key, 0.0), 0.0))
            _set_material_input(
                builder, brdf, "anisotropy_rotation",
                roles["anisotropy_rotation"],
                _finite(_source_get(source, anisotropy_rotation_key, 0.0), 0.0))
            if material_type == "VRAY":
                fog_multiplier = max(0.0, _finite(_source_get(
                    source, "vray_fog_multiplier", 0.0), 0.0))
                has_refraction = (
                    roles["refract"] is not None
                    or max(_rgba(refract)[:3]) > 1.0e-6)
                if fog_multiplier > 1.0e-9 and has_refraction:
                    fog_color = _source_get(
                        source, "vray_fog_color", (1.0, 1.0, 1.0))
                    _set_material_input(
                        builder, brdf, "fog_color_colortex", None, fog_color)
                    fog_depth = 1.0 / fog_multiplier
                    _set_node_attr(brdf, "fog_mult", fog_depth)
                    _set_node_attr(brdf, "fog_unit_scale_on", True)
                    _safe_id_set(
                        material, "maxasset_vray_fog_multiplier",
                        fog_multiplier)
                    _safe_id_set(
                        material, "maxasset_vray_fog_depth", fog_depth)
                else:
                    _set_node_attr(brdf, "fog_mult", 0.0)
            elif material_type in {"CORONA_PHYSICAL", "CORONA_LEGACY"}:
                # Corona's Volumetric Absorption Color is the transmitted
                # colour after travelling the authored attenuation distance.
                # BRDFVRayMtl's visible ``fog_mult`` property is intentionally
                # a *Depth (cm)* value; V-Ray's exporter converts it to the
                # reciprocal plug-in multiplier.
                #
                # MaxAsset's Blender volume path deliberately uses a 0.01
                # Corona density calibration. Apply the same calibration to
                # V-Ray by increasing Depth rather than feeding an unbounded
                # multiplier, otherwise the native V-Ray result is 100 times
                # denser and thick glass becomes effectively opaque.
                absorption_color = _source_get(
                    source, "volume_absorption_color", (0.5, 0.5, 0.5))
                attenuation_m = max(0.0, _finite(_source_get(
                    source, "volume_attenuation_distance", 0.0), 0.0))
                if attenuation_m > 1.0e-9:
                    fog_graph = roles["fog_color"]
                    static_fog = None
                    if fog_graph is not None:
                        try:
                            from .material_graph import evaluate_static_color
                            static_fog = evaluate_static_color(fog_graph)
                        except (ImportError, RuntimeError, TypeError,
                                ValueError):
                            static_fog = None
                    # V-Ray GPU cannot export fog_color_tex. Constant
                    # CoronaColor/VRayColor graphs can be represented exactly
                    # by the native Fog Color value, so do not create a dead
                    # or renderer-unsupported texture branch for them.
                    _set_material_input(
                        builder, brdf, "fog_color_colortex",
                        None if static_fog is not None else fog_graph,
                        static_fog or absorption_color)
                    fog_depth_cm = (
                        attenuation_m * 100.0
                        / CORONA_FOG_DENSITY_CALIBRATION)
                    _set_node_attr(brdf, "fog_mult", fog_depth_cm)
                    _set_node_attr(brdf, "fog_unit_scale_on", True)
                    _safe_id_set(
                        material, "maxasset_corona_absorption_depth_cm",
                        fog_depth_cm)
                    _safe_id_set(
                        material,
                        "maxasset_corona_absorption_source_depth_cm",
                        attenuation_m * 100.0)
                    _safe_id_set(
                        material,
                        "maxasset_corona_absorption_density_calibration",
                        CORONA_FOG_DENSITY_CALIBRATION)
                else:
                    # Corona treats Distance 0 as disabled. V-Ray's default
                    # Fog multiplier is active, so write zero explicitly.
                    _set_node_attr(brdf, "fog_mult", 0.0)
            _set_node_attr(brdf, "brdf_type", str(int(_finite(
                _source_get(source, "vray_brdf_type", 4), 4))))
            _set_node_attr(brdf, "reflect_trace", bool(_source_get(
                source, "vray_trace_reflections", True)))
            _set_node_attr(brdf, "option_glossy_fresnel", bool(_source_get(
                source, "vray_glossy_fresnel", True)))
            _set_node_attr(brdf, "fresnel", bool(_source_get(
                source, "vray_reflection_fresnel", True)))
            _set_node_attr(brdf, "fresnel_ior_lock", fresnel_ior_locked)
            source_opacity_mode = max(0, min(2, int(_finite(
                _source_get(source, "vray_opacity_mode", 2), 2))))
            # V-Ray for Blender 7.40 intentionally exposes only Clip (1) and
            # Stochastic (2), although the core descriptor still documents
            # legacy MAX Normal mode (0). Stochastic preserves fractional
            # opacity most closely; retain the exact MAX value as metadata.
            native_opacity_mode = (
                source_opacity_mode if source_opacity_mode in {1, 2} else 2)
            _set_node_attr(brdf, "opacity_mode", str(native_opacity_mode))
            _safe_id_set(
                brdf, "maxasset_vray_source_opacity_mode",
                source_opacity_mode)
            if native_opacity_mode != source_opacity_mode:
                _safe_id_set(
                    brdf, "maxasset_vray_opacity_mode_fallback",
                    native_opacity_mode)
            _set_node_attr(brdf, "self_illumination_gi", bool(_source_get(
                source, "vray_self_illumination_gi", True)))
            _set_node_attr(brdf, "compensate_camera_exposure", bool(
                _source_get(
                    source, "vray_compensate_camera_exposure", False)))
            emission_key = ("corona_physical_emission_color"
                            if material_type == "CORONA_PHYSICAL"
                            else "emissive")
            emission_strength_key = (
                "corona_physical_emission_strength"
                if material_type == "CORONA_PHYSICAL"
                else "emission_strength")
            emission = _source_get(source, emission_key, (0.0, 0.0, 0.0))
            emission_strength = max(0.0, _finite(_source_get(
                source, emission_strength_key, 1.0), 1.0))
            emission_graph = graph_roles.get("emission")
            if emission_graph is not None:
                emission_result = builder.build(emission_graph)
                if abs(emission_strength - 1.0) > 1.0e-6:
                    multiplier = builder._constant(
                        (emission_strength,) * 3 + (1.0,),
                        label="Self Illumination Multiplier")
                    emission_result = builder._operation(
                        emission_result, multiplier, "MULTIPLY",
                        "Self Illumination Multiplier")
                builder._set_or_link(
                    brdf, "self_illumination", emission_result)
            else:
                _set_node_attr(brdf, "self_illumination", tuple(
                    component * emission_strength for component in _rgba(emission)[:3]))

            if roles["bump_map"] is not None:
                bump = builder.build(roles["bump_map"])
                builder._set_or_link(brdf, "bump_map", bump)
                tangent_normal = (
                    material_type == "VRAY"
                    and bool(_source_get(
                        source, "vray_bump_is_tangent_normal", False)))
                bump_amount_key = {
                    "VRAY": "vray_bump_multiplier",
                    "CORONA_LEGACY": "corona_legacy_bump_multiplier",
                    "CORONA_PHYSICAL": "corona_physical_bump_multiplier",
                }.get(material_type, "")
                # A TexNormalBump tangent normal is unitless: its authored
                # amount has already been written to normal_map_mult by the
                # graph builder. BRDFVRayMtl.bump_amount is a physical
                # distance and must remain at V-Ray's one-times 0.01 base.
                # Height bump keeps the material multiplier on that distance.
                source_multiplier = (1.0 if tangent_normal else abs(_finite(
                    _source_get(source, bump_amount_key, 1.0)
                    if bump_amount_key else 1.0, 1.0)))
                bump_amount = (
                    source_multiplier * VRAY_NATIVE_BRDF_BUMP_DISTANCE)
                _set_node_attr(brdf, "bump_amount", bump_amount)
                _set_node_attr(brdf, "bump_type", "0")
                _safe_id_set(
                    brdf, "maxasset_source_bump_multiplier",
                    source_multiplier)
                _safe_id_set(
                    brdf, "maxasset_vray_bump_base_distance",
                    VRAY_NATIVE_BRDF_BUMP_DISTANCE)
                _safe_id_set(
                    brdf, "maxasset_vray_tangent_normal",
                    tangent_normal)
            corona_prefix = ("corona_physical_"
                             if material_type == "CORONA_PHYSICAL" else "")
            for attr, graph_key, fallback_key, fallback in (
                    ("coat_amount", "coat_weight", "coat_weight", 0.0),
                    ("coat_color", "coat_tint", "coat_tint", (1, 1, 1)),
                    ("coat_ior", "coat_ior", "coat_ior", 1.5),
                    ("sheen_amount", "sheen_weight", "sheen_weight", 0.0),
                    ("sheen_color", "sheen_tint", "sheen_tint", (1, 1, 1))):
                _set_material_input(
                    builder, brdf, attr, graph_roles.get(graph_key),
                    _source_get(source, corona_prefix + fallback_key,
                                _source_get(source, fallback_key, fallback)))
            coat_rough = _source_get(
                source, corona_prefix + "coat_roughness",
                _source_get(source, "coat_roughness", 0.1))
            sheen_rough = _source_get(
                source, corona_prefix + "sheen_roughness",
                _source_get(source, "sheen_roughness", 0.5))
            coat_rough_graph = graph_roles.get(
                "coat_roughness" if use_roughness
                else "coat_roughness_gloss")
            sheen_rough_graph = graph_roles.get(
                "sheen_roughness" if use_roughness
                else "sheen_roughness_gloss")
            _set_material_input(
                builder, brdf, "coat_glossiness",
                coat_rough_graph,
                _finite(coat_rough, 0.1) if use_roughness
                else 1.0 - _finite(coat_rough, 0.1))
            _set_material_input(
                builder, brdf, "sheen_glossiness",
                sheen_rough_graph,
                _finite(sheen_rough, 0.5) if use_roughness
                else 1.0 - _finite(sheen_rough, 0.5))

            builder.finalize_links()
            builder.persist_links()

            display = _rgba(diffuse)
            material.diffuse_color = display
            _safe_id_set(material, "maxasset_vray_native", True)
            _safe_id_set(
                material, "maxasset_vray_backend",
                "MaxAsset one-to-one V-Ray nodes")
            _safe_id_set(material, "maxasset_vray_integration_version",
                         VRAY_INTEGRATION_VERSION)
            _safe_id_set(material, "maxasset_vray_source_material_type",
                         material_type)
            _safe_id_set(material, "maxasset_vray_graph_warnings",
                         "\n".join(builder.warnings[:64]))
            try:
                if "maxasset_vray_conversion_error" in material:
                    del material["maxasset_vray_conversion_error"]
            except (KeyError, ReferenceError, TypeError):
                pass
            if _add_output:
                arrange_native_material(material)
            else:
                material.node_tree.update_tag()
            _schedule_serialized_link_repair(material)
            return brdf if _return_brdf else True
    except Exception as exc:
        _safe_id_set(material, "maxasset_vray_conversion_error",
                     f"{type(exc).__name__}: {exc}")
        return False


def build_native_wrapper_material(
        material, source_chunk, parser_api, *, scene=None, search_roots=(),
        recursive_image_search=True) -> bool:
    """Build MAX material wrappers exclusively from native V-Ray nodes.

    Wrapper materials used to be decoded by :mod:`import_max` into a Cycles
    graph and then left there.  That is especially destructive for
    ``VRayBlendMtl``: every one of its children is a V-Ray BRDF already, but
    the parent became a chain of Blender Mix Shader nodes.  Decode the MAX
    chunks here while their original parameter blocks are still available.

    The function deliberately returns ``False`` only for a non-wrapper.  A
    supported wrapper with a missing child receives a native default BRDF and
    records a warning, never a Cycles fallback graph.  This keeps V-Ray mode
    one-to-one all the way to the material output.
    """

    if (material is None or source_chunk is None or parser_api is None
            or not should_use_vray(scene)):
        return False
    _mark_scene_current_vray(scene or getattr(bpy.context, "scene", None))
    wrapper_guids = {
        parser_api.LAYER_MTL,
        parser_api.VRAY_BLEND_MTL,
        parser_api.VTWO_MTL,
        parser_api.DOUBLE_SIDED_MTL,
        parser_api.BLEND_MTL,
        parser_api.VRAY_OVERRIDE_MTL,
        parser_api.CORO_RAYSWITCH_MTL,
        parser_api.CORO_SELECT_MTL,
    }
    source_guid = parser_api.get_guid(source_chunk)
    if source_guid not in wrapper_guids:
        return False
    warnings = []
    visiting = set()
    try:
        from vray_blender.nodes import tree_defaults
        from vray_blender.plugins.BRDF.BRDFLayered import (
            addCoatLayer, getLayerSocketNames)

        with _scene_override(scene):
            tree_defaults.addMaterialNodeTree(material, addDefaultTree=False)
            tree = material.node_tree
            tree.nodes.clear()
            try:
                del material[_VRAY_LINK_BINDINGS_KEY]
            except (KeyError, AttributeError, ReferenceError, TypeError):
                pass
            output = tree.nodes.new("VRayNodeOutputMaterial")
            output.location = (760.0, 0.0)
            graph_builder = _VRayGraphBuilder(
                material, search_roots=search_roots,
                recursive=recursive_image_search)

            def normalize_amount(value):
                amount = _finite(value, 1.0)
                if amount > 1.0:
                    amount /= 100.0
                return max(0.0, min(1.0, amount))

            def display_name(chunk, fallback):
                try:
                    return (parser_api.get_chunk_display_name(chunk)
                            or parser_api.get_cls_name(chunk).strip("'")
                            or fallback)
                except (AttributeError, ReferenceError, TypeError):
                    return fallback

            def safe_refs(chunk):
                try:
                    return parser_api.get_references(chunk) or []
                except (AttributeError, ReferenceError, TypeError):
                    return []

            def safe_keyed(chunk):
                try:
                    return parser_api.get_reference(chunk) or {}
                except (AttributeError, ReferenceError, TypeError):
                    return {}

            def safe_array(block, index, default, length):
                try:
                    return parser_api.get_param_array(
                        block, index, "float", default, length)
                except (AttributeError, ReferenceError, TypeError, ValueError):
                    return [default] * length

            def safe_bool(block, index, default=True):
                try:
                    return bool(parser_api.get_param_bool(block, index, default))
                except (AttributeError, ReferenceError, TypeError, ValueError):
                    return bool(default)

            def safe_vector(block, index, default=(0.0, 0.0, 0.0)):
                try:
                    values = parser_api.get_param_vector(
                        block, index, default)
                    return tuple(float(value) for value in values[:3])
                except (AttributeError, ReferenceError, TypeError, ValueError):
                    return tuple(default[:3])

            def native_default(label, depth):
                """Native safety net for damaged/unsupported child chunks."""
                node = tree.nodes.new("VRayNodeBRDFVRayMtl")
                node.name = node.label = label
                node.location = (-520.0 - depth * 180.0, -depth * 210.0)
                return node

            def link_material(source, target, target_socket):
                if source is None or target_socket is None:
                    return False
                return graph_builder._link_socket(
                    _node_output(source, "BRDF", "Material"), source, target,
                    target_socket=target_socket)

            def set_layer_weight(layered, index, amount, mask_chunk=None):
                """Connect a MAX blend map or set the exact constant weight."""
                _brdf_name, weight_name, _opacity_name = getLayerSocketNames(index)
                target = layered.inputs.get(weight_name)
                factor = normalize_amount(amount)
                if mask_chunk is None:
                    _socket_value(target, (factor, factor, factor))
                    return
                mask = graph_builder.build(
                    parser_api.parse_texture_node(mask_chunk, "mask"))
                if factor < 0.999999:
                    mask = graph_builder._operation(
                        mask,
                        graph_builder._constant(
                            factor, semantic="value", label="MAX Blend Amount"),
                        "MULTIPLY", "MAX Blend Mask")
                graph_builder._link_socket(
                    mask.socket, mask.node, layered, target_socket=target,
                    semantic=mask.semantic)

            def build_brdf(chunk, depth=0):
                if chunk is None or id(chunk) in visiting:
                    return None
                visiting.add(id(chunk))
                try:
                    uid = parser_api.get_guid(chunk)
                    if uid == parser_api.VRAY_MTL_WRAPPER:
                        wrapped = next((item for item in reversed(safe_refs(chunk))
                                        if item is not None and
                                        parser_api.get_guid(item) == parser_api.VRAY_MTL),
                                       None)
                        return build_brdf(wrapped, depth + 1)

                    if uid not in wrapper_guids:
                        source = parser_api._decode_leaf_material(chunk)
                        if source is None:
                            warnings.append(
                                "Unsupported native child material: %s" %
                                display_name(chunk, "Material"))
                            return native_default(display_name(
                                chunk, "Unsupported MAX Material"), depth)
                        brdf = build_native_material(
                            material, source, scene=scene,
                            search_roots=search_roots,
                            recursive_image_search=recursive_image_search,
                            _clear_tree=False, _add_output=False,
                            _return_brdf=True)
                        if not brdf or isinstance(brdf, bool):
                            warnings.append(
                                "Could not build native child: %s" %
                                display_name(chunk, "Material"))
                            return native_default(display_name(
                                chunk, "Failed MAX Material"), depth)
                        child_warnings = str(material.get(
                            "maxasset_vray_graph_warnings", ""))
                        if child_warnings:
                            warnings.extend(child_warnings.splitlines())
                        brdf.location = (-300.0 - depth * 220.0,
                                         -depth * 260.0)
                        return brdf

                    refs = safe_refs(chunk)
                    parameter = refs[0] if refs else None

                    if uid == parser_api.CORO_SELECT_MTL:
                        selected_chunk, selected_index, _declared_count = (
                            parser_api.get_corona_select_material_child(chunk))
                        selected = build_brdf(selected_chunk, depth + 1)
                        if selected is None:
                            warnings.append(
                                "%s has no valid selected material" %
                                display_name(chunk, "CoronaSelectMtl"))
                            return native_default(
                                "CoronaSelectMtl Missing Selection", depth)
                        _safe_id_set(
                            selected, "maxasset_corona_select_index",
                            int(selected_index))
                        return selected

                    if uid in {parser_api.LAYER_MTL, parser_api.VRAY_BLEND_MTL}:
                        keyed = safe_keyed(parameter)
                        # CoronaLayered has 10 coats. VRayBlendMtl has 9. Both
                        # use the same V-Ray BRDFLayered representation.
                        max_coats = 10 if uid == parser_api.LAYER_MTL else 9
                        base = build_brdf(keyed.get(0), depth + 1)
                        if base is None:
                            base = native_default("MAX Wrapper Missing Base", depth)
                            warnings.append("%s has no base material" %
                                            display_name(chunk, "Layered"))
                        layered = tree.nodes.new("VRayNodeBRDFLayered")
                        layered.name = layered.label = display_name(
                            chunk, "Corona Layered" if uid == parser_api.LAYER_MTL
                            else "VRayBlendMtl")
                        layered.location = (260.0 - depth * 180.0,
                                            -depth * 220.0)
                        link_material(base, layered,
                                      layered.inputs.get("Base Material"))
                        if uid == parser_api.LAYER_MTL:
                            amounts = safe_array(parameter, 0x3EA, 100.0, 10)
                            layers_on = safe_array(parameter, 0x3EC, 1, 10)
                            masks_on = safe_array(parameter, 0x3ED, 1, 10)
                            mask_amounts = safe_array(parameter, 0x3EE, 100.0, 10)
                        else:
                            amounts = safe_array(parameter, 0x04, 100.0, 9)
                            layers_on = [1] * 9
                            masks_on = [1] * 9
                            mask_amounts = [100.0] * 9
                            _set_node_attr(layered, "additive_mode", "1" if
                                           safe_bool(parameter, 0x05, False) else "0")
                        coat_index = 0
                        for index in range(max_coats):
                            layer_chunk = keyed.get(index + 1)
                            if layer_chunk is None or not layers_on[index]:
                                continue
                            coat = build_brdf(layer_chunk, depth + coat_index + 2)
                            if coat is None:
                                continue
                            coat_index += 1
                            if coat_index > 1:
                                addCoatLayer(layered)
                            brdf_name, _weight_name, _opacity_name = (
                                getLayerSocketNames(coat_index))
                            link_material(coat, layered,
                                          layered.inputs.get(brdf_name))
                            # VRayBlendMtl stores coats in references 1..9 and
                            # their masks in 10..18. CoronaLayered has ten coat
                            # slots, so its masks begin at 11. Using +11 for
                            # both formats skipped VRayBlend mask 10 and shifted
                            # every later coat onto the next mask.
                            mask_reference = index + (
                                11 if uid == parser_api.LAYER_MTL else 10)
                            mask_chunk = (keyed.get(mask_reference)
                                          if masks_on[index] else None)
                            factor = normalize_amount(amounts[index]) * (
                                normalize_amount(mask_amounts[index])
                                if uid == parser_api.LAYER_MTL else 1.0)
                            set_layer_weight(layered, coat_index, factor,
                                             mask_chunk)
                        return layered

                    if uid in {parser_api.VTWO_MTL, parser_api.DOUBLE_SIDED_MTL}:
                        front_chunk = refs[1] if len(refs) > 1 else None
                        back_chunk = refs[2] if len(refs) > 2 else front_chunk
                        front = build_brdf(front_chunk, depth + 1)
                        back = build_brdf(back_chunk, depth + 2)
                        if front is None and back is None:
                            return native_default("MAX 2-Sided Missing Material", depth)
                        if front is None:
                            front = back
                        if back is None:
                            back = front
                        two_sided = tree.nodes.new("VRayNodeMtl2Sided")
                        two_sided.name = two_sided.label = display_name(
                            chunk, "DoubleSided" if
                            uid == parser_api.DOUBLE_SIDED_MTL else "VRay2SidedMtl")
                        two_sided.location = (240.0 - depth * 180.0,
                                              -depth * 220.0)
                        link_material(front, two_sided,
                                      two_sided.inputs.get("Front"))
                        link_material(back, two_sided, two_sided.inputs.get("Back"))
                        # VRay2Sided stores Front/Back references in PB2 ids
                        # 0/1. Its actual Translucency colour is Point3 id 7;
                        # id 2 is a legacy scalar/control value. Reading id 0
                        # as a float therefore fell back to 0.5 and made every
                        # opaque black-translucency leaf look half transparent.
                        if uid == parser_api.VTWO_MTL:
                            sentinel = (-999.0, -999.0, -999.0)
                            translucency = safe_vector(
                                parameter, 0x07, sentinel)
                            if translucency == sentinel:
                                try:
                                    legacy = parser_api.get_param_float(
                                        parameter, 0x02, 0.5)
                                except (AttributeError, ReferenceError,
                                        TypeError, ValueError):
                                    legacy = 0.5
                                translucency = (legacy, legacy, legacy)
                            _set_node_attr(
                                two_sided, "translucency", translucency)
                        return two_sided

                    if uid == parser_api.BLEND_MTL:
                        first = refs[1] if len(refs) > 1 else None
                        second = refs[2] if len(refs) > 2 else None
                        mask_chunk = refs[3] if len(refs) > 3 else None
                        base = build_brdf(first, depth + 1)
                        coat = build_brdf(second, depth + 2)
                        if base is None:
                            return coat
                        if coat is None:
                            return base
                        layered = tree.nodes.new("VRayNodeBRDFLayered")
                        layered.name = layered.label = display_name(chunk, "Blend")
                        layered.location = (260.0 - depth * 180.0,
                                            -depth * 220.0)
                        link_material(base, layered,
                                      layered.inputs.get("Base Material"))
                        link_material(coat, layered,
                                      layered.inputs.get("Coat Material 1"))
                        try:
                            amount = parser_api.get_param_float(parameter, 0x00, 0.0)
                        except (AttributeError, ReferenceError, TypeError, ValueError):
                            amount = 0.0
                        use_mask = safe_bool(parameter, 0x0A, True)
                        set_layer_weight(layered, 1, amount,
                                         mask_chunk if use_mask else None)
                        return layered

                    if uid in {parser_api.VRAY_OVERRIDE_MTL,
                               parser_api.CORO_RAYSWITCH_MTL}:
                        # Both wrappers select an alternate material per ray.
                        # MtlOverride is the native V-Ray equivalent.  The
                        # root/Base material remains the direct camera result.
                        if uid == parser_api.CORO_RAYSWITCH_MTL:
                            switches = safe_refs(parameter)
                            base_chunk = (switches[3] if len(switches) > 3 and
                                          switches[3] is not None else
                                          next((item for item in switches
                                                if item is not None), None))
                            override_chunks = [
                                switches[index] if index < len(switches) else None
                                for index in (0, 1, 2, 4)]
                            enabled = [chunk is not None for chunk in override_chunks]
                        else:
                            override_parameter, material_slots = (
                                parser_api.get_vray_override_material_slots(
                                    chunk))
                            base_chunk = material_slots[0]
                            override_chunks = list(material_slots[1:])
                            enabled = [safe_bool(
                                override_parameter, param_id, True)
                                       for param_id in (0x03, 0x05, 0x07, 0x09)]
                        base = build_brdf(base_chunk, depth + 1)
                        if base is None:
                            base = native_default("MAX Override Missing Base", depth)
                            warnings.append("%s has no base material" %
                                            display_name(chunk, "Override"))
                        override = tree.nodes.new("VRayNodeMtlOverride")
                        override.name = override.label = display_name(
                            chunk, "VRayOverrideMtl" if
                            uid == parser_api.VRAY_OVERRIDE_MTL else
                            "CoronaRaySwitchMtl")
                        override.location = (260.0 - depth * 180.0,
                                             -depth * 220.0)
                        link_material(base, override,
                                      override.inputs.get("Base Material"))
                        labels = ("GI Material", "Reflect Material",
                                  "Refract Material", "Shadow Material")
                        for index, (child_chunk, is_enabled, socket_name) in enumerate(
                                zip(override_chunks, enabled, labels)):
                            child = build_brdf(child_chunk, depth + index + 2)
                            socket = override.inputs.get(socket_name)
                            if child is not None and is_enabled:
                                link_material(child, override, socket)
                        return override

                    warnings.append("Unhandled native wrapper: %s" %
                                    display_name(chunk, "MAX Wrapper"))
                    return native_default(display_name(chunk, "MAX Wrapper"), depth)
                finally:
                    visiting.discard(id(chunk))

            root = build_brdf(source_chunk)
            if root is None:
                raise RuntimeError("MAX wrapper material has no native base")
            graph_builder._link_socket(
                _node_output(root, "BRDF"), root, output,
                target_socket=output.inputs.get("Material"))
            graph_builder.finalize_links()
            graph_builder.persist_links()
            warnings.extend(graph_builder.warnings)
            _safe_id_set(material, "maxasset_vray_native", True)
            _safe_id_set(material, "maxasset_vray_backend",
                         "MaxAsset one-to-one V-Ray wrapper nodes")
            _safe_id_set(material, "maxasset_vray_integration_version",
                         VRAY_INTEGRATION_VERSION)
            _safe_id_set(material, "maxasset_vray_source_material_type",
                         display_name(source_chunk, "MAX_WRAPPER"))
            _safe_id_set(material, "maxasset_vray_graph_warnings",
                         "\n".join(dict.fromkeys(warnings))[:8192])
            try:
                if "maxasset_vray_conversion_error" in material:
                    del material["maxasset_vray_conversion_error"]
            except (KeyError, ReferenceError, TypeError):
                pass
            arrange_native_material(material)
            _schedule_serialized_link_repair(material)
            return True
    except Exception as exc:
        _safe_id_set(material, "maxasset_vray_conversion_error",
                     f"{type(exc).__name__}: {exc}")
        return False


def convert_material(material, scene=None) -> bool:
    """Recognize a native material; never translate a Blender shader graph.

    Native V-Ray materials are created while the MAX/MAT source IR is still
    available in :func:`build_native_material`.  Reconstructing them later
    from Principled would be the official converter workflow explicitly not
    used by MaxAsset.
    """

    if material is None or not should_use_vray(scene):
        return False
    try:
        native = bool(material.get("maxasset_vray_native", False))
        output = any(node.bl_idname == "VRayNodeOutputMaterial"
                     for node in material.node_tree.nodes)
        return native and output
    except (AttributeError, ReferenceError, TypeError):
        return False


def _light_source_type(obj, light) -> str:
    try:
        renderer = str(obj.get("max_light_renderer", ""))
        shape = str(obj.get("max_light_shape", "")).casefold()
    except (AttributeError, ReferenceError, TypeError):
        renderer = ""
        shape = ""

    if renderer in {"V-Ray", "Corona"}:
        if "ies" in shape:
            return "IES"
        if "dome" in shape:
            return "DOME"
        if "sun" in shape:
            return "SUN"
        if "sphere" in shape or "cylinder" in shape:
            return "SPHERE"
        if any(token in shape for token in ("plane", "rect", "disc", "disk")):
            return "RECT"
    return {
        "AREA": "RECT",
        "POINT": "OMNI",
        "SPOT": "SPOT",
        "SUN": "SUN",
    }.get(getattr(light, "type", ""), "")


def _set_light_color(group, color) -> None:
    rgb = tuple(max(0.0, float(v)) for v in color[:3])
    if not _safe_set(group, "color_colortex", rgb):
        if not _safe_set(group, "color", (*rgb, 1.0)):
            _safe_set(group, "color", rgb)


def _configure_vray_light_node(obj, light, light_type: str) -> bool:
    from vray_blender.lib import lib_utils

    plugin_type = lib_utils.LightTypeToPlugin.get(light_type)
    if not plugin_type:
        return False
    try:
        group = lib_utils.getLightPropGroup(light, plugin_type)
    except (AttributeError, KeyError, RuntimeError, TypeError):
        return False

    try:
        source_enabled = bool(obj.get("max_light_enabled", True))
    except (AttributeError, ReferenceError, TypeError):
        source_enabled = True
    enabled = source_enabled and not bool(getattr(obj, "hide_render", False))
    _safe_set(group, "enabled", enabled)
    _safe_set(group, "shadows", bool(getattr(light, "use_shadow", True)))
    _set_light_color(group, getattr(light, "color", (1.0, 1.0, 1.0)))

    try:
        source_intensity = float(obj.get("max_light_intensity", light.energy))
    except (AttributeError, TypeError, ValueError, OverflowError):
        source_intensity = float(getattr(light, "energy", 1.0))
    energy = max(0.0, float(getattr(light, "energy", source_intensity)))
    if light_type == "SUN":
        # Match the official Blender-light conversion calibration.
        _safe_set(group, "intensity_multiplier", energy / 90.0)
        _safe_set(group, "size_multiplier", max(
            0.001, float(getattr(light, "angle", math.radians(0.526))) /
            math.radians(0.526)))
        _safe_set(group, "filter_color", tuple(light.color[:3]))
    elif light_type == "IES":
        _safe_set(group, "new_max_intensity", source_intensity)
        try:
            ies_path = str(obj.get("max_light_ies_resolved", "") or
                           obj.get("max_light_ies_path", ""))
        except (AttributeError, ReferenceError, TypeError):
            ies_path = ""
        if ies_path:
            _safe_set(group, "ies_file", ies_path)
        for key, prop in (
                ("height", "ies_light_height"),
                ("width", "ies_light_width"),
                ("length", "ies_light_length"),
                ("diameter", "ies_light_diameter")):
            try:
                value = float(obj.get("max_light_" + key, 0.0))
            except (AttributeError, TypeError, ValueError, OverflowError):
                value = 0.0
            _safe_set(group, prop, value)
    else:
        # MAX V-Ray and V-Ray for Blender expose the same five light-unit
        # modes.  Preserve the saved source value and unit instead of first
        # converting through Blender Watts and then estimating it back.
        try:
            source_unit = str(obj.get(
                "max_light_energy_unit", "multiplier")).casefold()
        except (AttributeError, ReferenceError, TypeError):
            source_unit = "multiplier"
        unit_code = {
            "raw": "0",
            "multiplier": "0",
            "luminous_power": "1",
            "luminance": "2",
            "illuminance": "2",
            "luminous_intensity": "2",
            "radiant_power": "3",
            "radiance": "4",
        }.get(source_unit, "0")
        _safe_set(group, "units", unit_code)
        _safe_set(group, "intensity", max(0.0, source_intensity))
        _safe_id_set(obj, "maxasset_vray_light_units", unit_code)

    if light_type == "RECT":
        size_y = (light.size if light.shape in {"SQUARE", "DISK"}
                  else getattr(light, "size_y", light.size))
        _safe_set(group, "u_size", max(1.0e-9, float(light.size) * 0.5))
        _safe_set(group, "v_size", max(1.0e-9, float(size_y) * 0.5))
        _safe_set(group, "is_disc", light.shape in {"DISK", "ELLIPSE"})
        try:
            _safe_set(group, "doubleSided", bool(obj.get(
                "max_light_two_sided", False)))
            _safe_set(group, "directional", float(obj.get(
                "max_light_directionality", 0.0)))
            _safe_set(group, "directional_strength", float(obj.get(
                "max_light_directionality_strength", 1.0)))
        except (AttributeError, TypeError, ValueError, OverflowError):
            pass
    elif light_type == "SPHERE":
        _safe_set(group, "radius", max(
            0.0, float(getattr(light, "shadow_soft_size", 0.0))))
    elif light_type == "OMNI":
        _safe_set(group, "shadowRadius", max(
            0.0, float(getattr(light, "shadow_soft_size", 0.0))))
    elif light_type == "SPOT":
        _safe_set(group, "shadowRadius", max(
            0.0, float(getattr(light, "shadow_soft_size", 0.0))))
        _safe_set(group, "coneAngle", float(getattr(
            light, "spot_size", math.radians(45.0))))
        _safe_set(group, "penumbraAngle", -float(getattr(
            light, "spot_size", math.radians(45.0))) * float(getattr(
                light, "spot_blend", 0.0)))
    try:
        _safe_set(group, "invisible", bool(obj.get(
            "max_light_invisible", False)))
    except (AttributeError, TypeError):
        pass
    return True


def convert_light_object(obj, scene=None) -> bool:
    """Convert one imported Blender light into a native V-Ray light tree."""

    if (obj is None or getattr(obj, "type", None) != "LIGHT" or
            not should_use_vray(scene)):
        return False
    light = getattr(obj, "data", None)
    if light is None:
        return False

    try:
        from vray_blender.lib import lib_utils
        from vray_blender.nodes import tree_defaults
        with _scene_override(scene):
            # Build the native V-Ray light directly.  Do not call Chaos'
            # Blender-light converter: MaxAsset still owns the original MAX
            # renderer type, units, shape and directional parameters here.
            desired = _light_source_type(obj, light)
            if desired:
                light.vray.light_type = desired
            light.vray.is_vray_class = True
            plugin_type = lib_utils.LightTypeToPlugin.get(
                desired or str(light.vray.light_type))
            expected_node_type = (
                "VRayNode" + plugin_type if plugin_type else "")
            existing = list(getattr(light, "node_tree", ()).nodes) \
                if getattr(light, "node_tree", None) else []
            if (bool(obj.get("maxasset_vray_light", False))
                    and expected_node_type
                    and len(existing) == 1
                    and existing[0].bl_idname == expected_node_type):
                return True
            tree_defaults.addLightNodeTree(light, isNewLight=True)
            # Changing a Blender POINT/AREA light to a V-Ray subtype can make
            # V-Ray create the requested node through its update callback,
            # after which addLightNodeTree used to append the Blender-derived
            # default as well (for example both LightSphere and LightOmni).
            # Keep exactly one source-matching native light node.
            tree = light.node_tree
            matching = [node for node in tree.nodes
                        if node.bl_idname == expected_node_type]
            if matching:
                keep = matching[0]
            elif expected_node_type:
                keep = tree.nodes.new(expected_node_type)
            else:
                raise RuntimeError("Unsupported V-Ray light type: " + desired)
            for node in list(tree.nodes):
                if node.as_pointer() != keep.as_pointer():
                    tree.nodes.remove(node)
            configured = _configure_vray_light_node(
                obj, light, desired or str(light.vray.light_type))
        if not configured:
            raise RuntimeError("V-Ray light properties were not created")
        _safe_id_set(obj, "maxasset_vray_light", True)
        _safe_id_set(obj, "maxasset_vray_light_type",
                     str(light.vray.light_type))
        _safe_id_set(obj, "maxasset_vray_backend", "V-Ray 7 native light")
        return True
    except Exception as exc:
        _safe_id_set(obj, "maxasset_vray_conversion_error",
                     f"{type(exc).__name__}: {exc}")
        return False


def configure_camera_object(obj, scene=None) -> bool:
    """Map an imported MAX camera to V-Ray's CameraPhysical settings."""

    if (obj is None or getattr(obj, "type", None) != "CAMERA" or
            not should_use_vray(scene)):
        return False
    camera = getattr(obj, "data", None)
    vray = getattr(camera, "vray", None)
    physical = getattr(vray, "CameraPhysical", None)
    if physical is None:
        return False
    try:
        source_class = str(obj.get("max_camera_class", ""))
    except (AttributeError, ReferenceError, TypeError):
        source_class = ""
    is_physical = source_class in {
        "Physical Camera", "V-Ray Physical Camera", "VRay Physical Camera",
        "Corona Camera",
    }
    _safe_set(physical, "use", is_physical)
    _safe_set(physical, "film_width", float(camera.sensor_width))
    _safe_set(physical, "focal_length", float(camera.lens))
    _safe_set(physical, "specify_fov", False)
    _safe_set(physical, "horizontal_offset", float(camera.shift_x))
    _safe_set(physical, "vertical_offset", float(camera.shift_y))
    _safe_set(physical, "f_number", float(camera.dof.aperture_fstop))
    _safe_set(physical, "specify_focus", True)
    _safe_set(physical, "focus_distance", float(camera.dof.focus_distance))
    _safe_set(physical, "use_dof", bool(camera.dof.use_dof))
    corona_camera = source_class == "Corona Camera"
    if corona_camera:
        # Corona Camera persists the physical exposure controls on the object
        # during MAX parsing.  V-Ray's shutter speed uses the same 1/N-second
        # denominator convention, so no reciprocal conversion is required.
        try:
            iso = float(obj.get("max_corona_camera_iso", 200.0))
            shutter_speed = float(obj.get(
                "max_corona_camera_shutter_speed", 300.0))
        except (AttributeError, ReferenceError, TypeError, ValueError):
            iso, shutter_speed = 200.0, 300.0
        if not math.isfinite(iso) or iso <= 0.0:
            iso = 200.0
        if not math.isfinite(shutter_speed) or shutter_speed <= 0.0:
            shutter_speed = 300.0
        _safe_set(physical, "ISO", iso)
        _safe_set(physical, "shutter_speed", shutter_speed)
        _safe_set(physical, "exposure", "1" if bool(obj.get(
            "max_corona_camera_exposure_enabled", True)) else "0")
    else:
        # Non-Corona MAX cameras do not yet expose a compatible source tuple;
        # do not apply V-Ray's ISO 200 / 1/300 s defaults implicitly.
        _safe_set(physical, "exposure", "0")
    _safe_id_set(obj, "maxasset_vray_camera", True)
    _safe_id_set(obj, "maxasset_vray_camera_physical", is_physical)
    _safe_id_set(obj, "maxasset_vray_backend", "V-Ray 7 camera")
    return True


def convert_imported_data(scene, *, objects: Iterable = (),
                          materials: Iterable = ()) -> dict:
    """Convert a completed foreground/background import for a V-Ray scene."""

    report = {
        "active": should_use_vray(scene),
        "materials": 0,
        "lights": 0,
        "cameras": 0,
        "material_fallbacks": 0,
    }
    if not report["active"]:
        return report
    _mark_scene_current_vray(scene)
    seen_materials = set()
    for material in materials:
        if material is None or id(material) in seen_materials:
            continue
        seen_materials.add(id(material))
        if convert_material(material, scene):
            report["materials"] += 1
        else:
            report["material_fallbacks"] += 1
    for obj in objects:
        if getattr(obj, "type", None) == "LIGHT":
            report["lights"] += int(convert_light_object(obj, scene))
        elif getattr(obj, "type", None) == "CAMERA":
            report["cameras"] += int(configure_camera_object(obj, scene))
    try:
        scene["maxasset_vray_last_conversion"] = (
            "materials=%d;lights=%d;cameras=%d;fallbacks=%d" % (
                report["materials"], report["lights"], report["cameras"],
                report["material_fallbacks"]))
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    return report


def _find_node(tree, bl_idname):
    return next((node for node in tree.nodes
                 if node.bl_idname == bl_idname), None)


def restore_world(scene, descriptor, *, image=None) -> object | None:
    """Create a native V-Ray World from a staged MAX environment descriptor."""

    if not should_use_vray(scene):
        return None
    try:
        from vray_blender.nodes import tree_defaults
        from vray_blender.exporting.tools import getInputSocketByAttr

        source_stem = Path(str(
            descriptor.get("source_name") or "MAX Environment")).stem
        world = bpy.data.worlds.new(source_stem + " - MAX V-Ray World")
        tree_defaults.addWorldNodeTree(world)
        tree = world.node_tree
        environment = _find_node(tree, "VRayNodeEnvironment")
        if environment is None:
            raise RuntimeError("V-Ray Environment node was not created")
        background = environment.inputs.get("Background")
        color = descriptor.get("background_color") or (0.0, 0.0, 0.0)
        color = tuple(max(0.0, float(value)) for value in color[:3])
        vray_dome = descriptor.get("vray_dome")
        try:
            background_multiplier = max(
                0.0, float(vray_dome.get("strength", 1.0))) if isinstance(
                    vray_dome, dict) else 1.0
        except (TypeError, ValueError, OverflowError):
            background_multiplier = 1.0
        if background is not None:
            _safe_set(background, "value", color)
            _safe_set(background, "use", True)
            _safe_set(background, "multiplier", background_multiplier)

        requested = str(descriptor.get("map_requested") or "")
        corona_sky = descriptor.get("corona_sky")
        if isinstance(corona_sky, dict):
            sky = tree.nodes.new("VRayNodeTexSky")
            sky.name = "MAX Corona Sky (Approximate)"
            sky.label = str(corona_sky.get("source_name") or "CoronaSky")
            sky.location = (-260.0, 0.0)
            sky["maxasset_corona_sky"] = True
            sky["maxasset_corona_sky_selection"] = str(
                corona_sky.get("selection") or "")
            sky["maxasset_corona_sky_approximate"] = bool(
                corona_sky.get("approximate", True))
            color_output = sky.outputs.get("Color") or (
                sky.outputs[0] if sky.outputs else None)
            if background is not None and color_output is not None:
                tree.links.new(color_output, background)
                _safe_set(background, "use", True)
        if not isinstance(corona_sky, dict) and (image is not None or requested):
            bitmap = tree.nodes.new("VRayNodeMetaImageTexture")
            bitmap.name = "MAX Environment"
            bitmap.label = Path(requested.replace("\\", "/")).name or (
                getattr(image, "name", "MAX Environment"))
            if getattr(bitmap, "texture", None) is not None and image is not None:
                bitmap.texture.image = image
            bitmap["io_scene_max_bitmap_path"] = requested
            bitmap["io_scene_max_missing_path"] = (
                requested if image is None else "")
            uvw = tree.nodes.new("VRayNodeUVWMapping")
            uvw.name = "MAX Environment Mapping"
            uvw.mapping_node_type = "ENVIRONMENT"
            uvw_input = getInputSocketByAttr(bitmap, "uvwgen")
            mapping_output = uvw.outputs.get("Mapping")
            if uvw_input is not None and mapping_output is not None:
                tree.links.new(mapping_output, uvw_input)
            color_output = bitmap.outputs.get("Color") or (
                bitmap.outputs[0] if bitmap.outputs else None)
            if background is not None and color_output is not None:
                tree.links.new(color_output, background)
                _safe_set(background, "use", True)
            uvw.location = (-520.0, 0.0)
            bitmap.location = (-260.0, 0.0)

        ambient = descriptor.get("ambient_color") or (0.0, 0.0, 0.0)
        world.color = tuple(max(0.0, float(value)) for value in ambient[:3])
        world["maxasset_source_path"] = str(
            descriptor.get("source_path") or "")
        world["maxasset_environment_map"] = str(
            descriptor.get("map_requested") or "")
        world["maxasset_environment_map_class"] = str(
            descriptor.get("map_class") or "")
        world["maxasset_environment_map_source"] = str(
            descriptor.get("map_source") or "")
        if isinstance(corona_sky, dict):
            world["maxasset_corona_sky"] = True
            world["maxasset_corona_sky_selection"] = str(
                corona_sky.get("selection") or "")
            world["maxasset_corona_sky_approximate"] = bool(
                corona_sky.get("approximate", True))
            world["maxasset_corona_sky_warning"] = str(
                corona_sky.get("warning") or "")
        if isinstance(vray_dome, dict):
            world["maxasset_vray_dome_light"] = True
            world["maxasset_vray_dome_source"] = str(
                vray_dome.get("source_name") or "")
            world["maxasset_vray_dome_strength"] = background_multiplier
            world["maxasset_vray_dome_invisible"] = bool(
                vray_dome.get("invisible", False))
            world["maxasset_vray_dome_rotation_euler"] = tuple(
                float(value) for value in (
                    vray_dome.get("rotation_euler") or (0.0, 0.0, 0.0))[:3])
        world["maxasset_vray_world"] = True
        world["maxasset_vray_backend"] = "V-Ray 7 native world"
        scene.world = world
        tree.update_tag()
        return world
    except Exception as exc:
        try:
            scene["maxasset_vray_world_error"] = (
                f"{type(exc).__name__}: {exc}")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
        return None
