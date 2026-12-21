# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build Blender shader nodes from a renderer-independent material graph IR.

The parser deliberately lives outside this module.  It only needs to produce
plain dictionaries such as::

    {
        "type": "color_correct",
        "input": {"type": "image", "path": "wood.jpg"},
        "brightness": 0.05,
        "contrast": 0.10,
        "hue_degrees": 15.0,
        "saturation": 1.1,
        "value": 1.0,
    }

No conversion application or interchange format is used.  ``bpy`` is imported
only when :class:`MaterialGraphBuilder` is instantiated, so the normalization
and path helpers remain testable with ordinary Python.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
import re
from typing import Any, Iterable, Mapping, MutableMapping, Optional, Sequence


SUPPORTED_TYPES = frozenset({
    "value",
    "image",
    "color",
    "blackbody",
    "color_map",
    "vray_color",
    "vray_comp",
    "color_correct",
    "normal",
    "mask",
    "rgb_tint",
    "checker",
    "mix",
    "multi_map",
    "vertex_color",
    "composite",
    "falloff",
    "gradient",
    "gradient_ramp",
    "tiles",
    "cellular",
    "noise",
    "output",
    "ao",
    "renderer_ao",
    "triplanar",
    "uvw_randomizer",
    "wire",
    "unknown",
})

_TYPE_ALIASES = {
    "value": "value",
    "bitmap": "image",
    "bitmaptexture": "image",
    "coronabitmap": "image",
    "coronacolorcorrect": "color_correct",
    "coronacolorcorrection": "color_correct",
    "colorcorrect": "color_correct",
    "colorcorrection": "color_correct",
    "rgb": "color",
    "rgba": "color",
    "constantcolor": "color",
    "blackbody": "blackbody",
    "coronacolortemperature": "blackbody",
    "colormap": "color_map",
    "vraycolor": "vray_color",
    "vraycomp": "vray_comp",
    "vraycomptex": "vray_comp",
    "texcompmax": "vray_comp",
    "normalmap": "normal",
    "bump": "normal",
    "maskmap": "mask",
    "mask": "mask",
    "rgbtint": "rgb_tint",
    "checker": "checker",
    "checkermap": "checker",
    "mixmap": "mix",
    "coronamix": "mix",
    "coronamultimap": "multi_map",
    "vraymultisubtex": "multi_map",
    "multimap": "multi_map",
    "vertexcolor": "vertex_color",
    "vertexcolormap": "vertex_color",
    "colorattribute": "vertex_color",
    "compositemap": "composite",
    "composite": "composite",
    "falloffmap": "falloff",
    "falloff": "falloff",
    "gradientmap": "gradient",
    "gradientramp": "gradient",
    "gradient": "gradient",
    "tilesmap": "tiles",
    "brick": "tiles",
    "bricks": "tiles",
    "bricksmap": "tiles",
    "cellularmap": "cellular",
    "cellulartexture": "cellular",
    "noisemap": "noise",
    "noisetexture": "noise",
    "outputmap": "output",
    "maxoutput": "output",
    "ambientocclusion": "ao",
    "rendererao": "renderer_ao",
    "coronaao": "renderer_ao",
    "vraydirt": "renderer_ao",
    "coronatriplanar": "triplanar",
    "triplanarmap": "triplanar",
    "vraytriplanartex": "triplanar",
    "coronamappingrandomizer": "uvw_randomizer",
    "coronauvwrandomizer": "uvw_randomizer",
    "vrayuvwrandomizer": "uvw_randomizer",
    "vrayuvwrandomizeruvgen": "uvw_randomizer",
    "uvwrandomizer": "uvw_randomizer",
    "wireframe": "wire",
    "coronawire": "wire",
}

# Visible node labels describe the original 3ds Max map, not the Blender
# helper operation used to reproduce it.  Keep this table deliberately small
# and canonical: instance names such as "Map #4" and implementation labels
# such as "Mix3: Final Blend" are not source node types.
_MAX_NODE_TYPE_NAMES = {
    "bitmap": "Bitmap",
    "bitmaptexture": "Bitmap",
    "image": "Bitmap",
    "coronabitmap": "CoronaBitmap",
    "coronacolor": "CoronaColor",
    "blackbody": "CoronaColor",
    "colorcorrect": "Color Correction",
    "colorcorrection": "Color Correction",
    "colorcorrectmap": "Color Correction",
    "coronacolorcorrect": "CoronaColorCorrect",
    "coronacolorcorrection": "CoronaColorCorrect",
    "colormap": "ColorMap",
    "vraycolor": "VRayColor",
    "vraycomptex": "VRayCompTex",
    "texcompmax": "VRayCompTex",
    "normal": "Normal",
    "normalmap": "Normal Map",
    "bump": "Bump",
    "coronanormal": "CoronaNormal",
    "vraynormalmap": "VRayNormalMap",
    "mask": "Mask",
    "maskmap": "Mask",
    "rgbtint": "RGB Tint",
    "checker": "Checker",
    "checkermap": "Checker",
    "mix": "Mix",
    "mixmap": "Mix",
    "coronamix": "CoronaMix",
    "coronamultimap": "CoronaMultiMap",
    "vraymultisubtex": "VRayMultiSubTex",
    "vertexcolor": "Vertex Color",
    "vertexcolormap": "Vertex Color",
    "colorattribute": "Vertex Color",
    "composite": "Composite",
    "compositemap": "Composite",
    "falloff": "Falloff",
    "falloffmap": "Falloff",
    "gradient": "Gradient",
    "gradientmap": "Gradient",
    "gradientramp": "Gradient",
    "tiles": "Tiles",
    "tilesmap": "Tiles",
    "brick": "Tiles",
    "bricks": "Tiles",
    "cellular": "Cellular",
    "cellularmap": "Cellular",
    "cellulartexture": "Cellular",
    "noise": "Noise",
    "noisemap": "Noise",
    "noisetexture": "Noise",
    "output": "Output",
    "outputmap": "Output",
    "maxoutput": "Output",
    "ambientocclusion": "Ambient Occlusion",
    "ao": "Ambient Occlusion",
    "renderer_ao": "Renderer AO",
    "coronaao": "CoronaAO",
    "vraydirt": "VRayDirt",
    "triplanar": "Triplanar",
    "triplanarmap": "Triplanar",
    "coronatriplanar": "CoronaTriplanar",
    "vraytriplanartex": "VRayTriplanarTex",
    "coronamappingrandomizer": "CoronaMappingRandomizer",
    "coronauvwrandomizer": "CoronaUVWRandomizer",
    "vrayuvwrandomizer": "VRayUVWRandomizer",
    "wire": "Wire",
    "wireframe": "Wire",
    "coronawire": "CoronaWire",
}

_MAX_NODE_TYPE_NAMES_BY_KIND = {
    "image": "Bitmap",
    "blackbody": "CoronaColor",
    "color_map": "ColorMap",
    "vray_color": "VRayColor",
    "vray_comp": "VRayCompTex",
    "color_correct": "Color Correction",
    "normal": "Normal Map",
    "mask": "Mask",
    "rgb_tint": "RGB Tint",
    "checker": "Checker",
    "mix": "Mix",
    "multi_map": "Multi Map",
    "vertex_color": "Vertex Color",
    "composite": "Composite",
    "falloff": "Falloff",
    "gradient": "Gradient",
    "tiles": "Tiles",
    "cellular": "Cellular",
    "noise": "Noise",
    "output": "Output",
    "ao": "Ambient Occlusion",
    "triplanar": "Triplanar",
    "uvw_randomizer": "UVW Randomizer",
    "wire": "Wire",
}

_CHILD_KEYS = (
    "input", "source", "map", "texture", "a", "b", "color1", "color2", "color3",
    "map1", "map2", "b_alpha",
    "foreground", "background", "factor", "mask", "color", "wire_color",
    "occluded", "unoccluded", "distance_map", "distribution_map",
    "front", "side", "perpendicular", "parallel", "x", "y", "z",
    "inputs", "items", "layers", "maps",
    "factors", "tile", "brick", "mortar", "grout",
    "cell", "cell_map", "cell_color", "division1", "division2",
    "division_map1", "division_map2",
)


def _token(value: Any) -> str:
    """Return a case-insensitive identifier without punctuation."""

    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def normalize_kind(value: Any) -> str:
    """Normalize renderer-specific graph node names to a supported IR type."""

    token = _token(value)
    if token in SUPPORTED_TYPES:
        return token
    return _TYPE_ALIASES.get(token, "unknown")


def max_node_type_name(ir: Mapping[str, Any], kind: str = "") -> str:
    """Return the canonical 3ds Max map type used as the visible node label.

    The saved class name wins when it identifies a renderer-specific map such
    as CoronaBitmap.  Object/instance names are intentionally ignored.
    """

    source = _first(
        ir, ("source_type", "class", "class_name", "type", "kind"), "")
    source_token = _token(source)
    if source_token in _MAX_NODE_TYPE_NAMES:
        return _MAX_NODE_TYPE_NAMES[source_token]
    normalized = kind or normalize_kind(source)
    return _MAX_NODE_TYPE_NAMES_BY_KIND.get(normalized, "")


def clamp(value: Any, low: float, high: float, default: float = 0.0) -> float:
    """Convert *value* to float and clamp it, returning *default* on failure."""

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = float(default)
    if not math.isfinite(number):
        number = float(default)
    return max(low, min(high, number))


def max_bitmap_crop_to_blender(
        u: Any, v: Any, width: Any, height: Any
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Convert a MAX top-origin crop rectangle to Blender UV mapping.

    MAX/Corona bitmap crop ``V`` is measured down from the image top.
    Blender image UV coordinates are measured up from the bottom, so the
    lower-left corner becomes ``1 - V - Height``.  The returned tuple is
    ``(location, scale)`` for a Blender Mapping node.
    """

    crop_u = clamp(u, -1.0e9, 1.0e9, 0.0)
    crop_v = clamp(v, -1.0e9, 1.0e9, 0.0)
    crop_width = clamp(width, 1.0e-8, 1.0e9, 1.0)
    crop_height = clamp(height, 1.0e-8, 1.0e9, 1.0)
    return (
        (crop_u, 1.0 - crop_v - crop_height, 0.0),
        (crop_width, crop_height, 1.0),
    )


def max_bitmap_image_extension(ir: Mapping[str, Any]) -> str:
    """Return Blender's closest Image Texture boundary mode for a MAX bitmap.

    A native Bitmap with both Tile and Mirror disabled clips outside the
    image. Mirror is a repeating mode even though MAX clears the Tile flags.
    Dual-axis mirror maps to MIRROR; single-axis mirror is folded explicitly
    in the coordinate graph. Ordinary mixed Tile/Clip retains legacy REPEAT.
    """

    if bool(ir.get("standard_uvgen", False)):
        mirror_u = bool(ir.get("mirror_u", False))
        mirror_v = bool(ir.get("mirror_v", False))
        if mirror_u and mirror_v:
            return "MIRROR"
        if mirror_u or mirror_v:
            # The mirrored axis is folded explicitly below. The remaining
            # axis still determines whether out-of-range pixels are clipped.
            other_tiles = bool(ir.get("tile_v" if mirror_u else "tile_u", True))
            return "REPEAT" if other_tiles else "CLIP"
        tile_u = bool(ir.get("tile_u", True))
        tile_v = bool(ir.get("tile_v", True))
        if not tile_u and not tile_v:
            return "CLIP"
    return "REPEAT"


def max_gamma_to_blender(value: Any) -> float:
    """Convert a MAX exponent denominator to Blender's Gamma exponent."""

    gamma = clamp(value, 1.0e-6, 1.0e6, 1.0)
    return clamp(1.0 / gamma, 1.0e-6, 1.0e6, 1.0)


def max_bitmap_input_gamma_to_blender(value: Any) -> float:
    """Return the exponent used to decode an encoded MAX Bitmap channel.

    A saved Bitmap ``Input Gamma`` is not the denominator-style gamma used by
    MAX Color Correction.  MAX evaluates the encoded file channel as
    ``channel ** input_gamma``.  Explicit overrides are loaded as Non-Color so
    Blender sees those encoded channels unchanged; its Gamma node therefore
    receives the saved exponent directly.
    """

    return clamp(value, 1.0e-6, 1.0e6, 1.0)


def max_cellular_voronoi_scale(value: Any) -> float:
    """Return the calibrated Blender Voronoi scale for a MAX Cellular size.

    Blender's Voronoi cells are ten times broader than the corresponding MAX
    Cellular pattern at the current coordinate conversion.  Keep the raw MAX
    ``size`` as metadata and apply the correction only to the Blender node.
    """

    size = max(1.0e-12, abs(clamp(value, -1.0e12, 1.0e12, 1.0)))
    return 10.0 / size


def texture_output_curve_points(value: Any) -> tuple[tuple[float, ...], ...]:
    """Return finite, X-sorted StandardTextureOutput curve points."""

    if not isinstance(value, Sequence) or isinstance(
            value, (str, bytes, bytearray)):
        return ()
    points = []
    for item in value:
        if not isinstance(item, Sequence) or isinstance(
                item, (str, bytes, bytearray)) or len(item) < 2:
            continue
        try:
            coordinates = tuple(float(component) for component in item[:6])
        except (TypeError, ValueError, OverflowError):
            continue
        if len(coordinates) < 2 or not all(
                math.isfinite(component) for component in coordinates):
            continue
        while len(coordinates) < 6:
            coordinates += (coordinates[len(coordinates) % 2],)
        flags = 0
        if len(item) > 6:
            try:
                flags = int(item[6])
            except (TypeError, ValueError, OverflowError):
                flags = 0
        points.append(coordinates[:6] + (flags,))
    return tuple(sorted(points, key=lambda point: point[0]))


def linear_texture_output_curve(value: Any) -> Optional[tuple[float, float]]:
    """Return ``(slope, offset)`` for a two-point MAX output curve."""

    points = texture_output_curve_points(value)
    if len(points) != 2:
        return None
    # Autodesk icurvctl.h: CURVEP_BEZIER=0x1 and CURVEP_CORNER=0x2.
    # Only use the exact affine shortcut for corner/linear endpoints.  A zero
    # flag is also accepted for renderer-neutral IR and legacy fixtures.
    for point in points:
        # CurveControl serializes selection/tangent state in the upper bits
        # (for example 0x100).  Only the low BEZIER/CORNER bits describe the
        # interpolation.  Treating 0x100 as a curve mode incorrectly turns a
        # straight 0.8..1.0 Output curve into an RGB Curves approximation.
        curve_flags = int(point[6]) & 0x3
        if curve_flags and (
                (curve_flags & 0x1) or not (curve_flags & 0x2)):
            return None
    x0, y0 = points[0][:2]
    x1, y1 = points[1][:2]
    delta = x1 - x0
    if abs(delta) <= 1.0e-12:
        return None
    slope = (y1 - y0) / delta
    offset = y0 - slope * x0
    if not math.isfinite(slope) or not math.isfinite(offset):
        return None
    return slope, offset


def sampled_max_curve_points(
        value: Any, samples_per_segment: int = 32
) -> tuple[tuple[float, float], ...]:
    """Sample a MAX CurveControl, including its saved Bezier tangents.

    Blender's CurveMap Python API exposes point positions and a generic handle
    type, but not MAX's explicit in/out tangent coordinates.  Sampling each
    cubic segment into VECTOR points preserves the saved Mix Curve far more
    closely than replacing every tangent with Blender AUTO handles.
    """

    points = texture_output_curve_points(value)
    if len(points) < 2:
        return ((0.0, 0.0), (1.0, 1.0))
    try:
        subdivisions = max(2, min(int(samples_per_segment), 128))
    except (TypeError, ValueError, OverflowError):
        subdivisions = 32

    sampled = []
    for start, end in zip(points, points[1:]):
        x0, y0 = start[:2]
        x3, y3 = end[:2]
        use_bezier = bool((int(start[6]) | int(end[6])) & 0x1)
        if use_bezier:
            x1, y1 = start[4:6]
            x2, y2 = end[2:4]
            steps = subdivisions
        else:
            x1, y1 = x0, y0
            x2, y2 = x3, y3
            steps = 1
        for step in range(steps):
            t = float(step) / float(steps)
            inverse = 1.0 - t
            if use_bezier:
                x = (inverse ** 3 * x0 +
                     3.0 * inverse * inverse * t * x1 +
                     3.0 * inverse * t * t * x2 + t ** 3 * x3)
                y = (inverse ** 3 * y0 +
                     3.0 * inverse * inverse * t * y1 +
                     3.0 * inverse * t * t * y2 + t ** 3 * y3)
            else:
                x, y = x0, y0
            if math.isfinite(x) and math.isfinite(y):
                sampled.append((clamp(x, 0.0, 1.0, 0.0),
                                clamp(y, 0.0, 1.0, 0.0)))
    sampled.append((clamp(points[-1][0], 0.0, 1.0, 1.0),
                    clamp(points[-1][1], 0.0, 1.0, 1.0)))

    # CurveMap requires strictly increasing X coordinates. MAX constrains X
    # for normal Mix Curves, but sorting and coalescing also handles legacy
    # files saved with CURVEP_NO_X_CONSTRAINT.
    ordered = []
    for x, y in sorted(sampled, key=lambda point: point[0]):
        if ordered and abs(x - ordered[-1][0]) <= 1.0e-7:
            ordered[-1] = (x, y)
        else:
            ordered.append((x, y))
    if len(ordered) < 2:
        return ((0.0, ordered[0][1] if ordered else 0.0), (1.0, 1.0))
    return tuple(ordered)


def falloff_mix_curve_points(value: Any) -> tuple[tuple[float, float], ...]:
    """Return the sampled MAX Falloff Mix Curve without axis inversion."""

    return sampled_max_curve_points(value)


def vray_principled_base_color(
        diffuse: Any, transmission: Any,
        has_refraction_map: bool = False) -> tuple[float, float, float]:
    """Preserve V-Ray diffuse colour unless the surface is fully refractive.

    V-Ray keeps diffuse and refraction colours as independent lobes, whereas
    Blender's Principled Base Color also tints transmission.  A neutral colour
    remains the closest single-BSDF approximation for a *constant*, fully
    refractive material.  Partial or texture-driven refraction still exposes
    the diffuse lobe, so replacing its authored colour with neutral grey makes
    dark appliance glass and tinted plastics incorrectly bright.
    """

    try:
        source = tuple(float(component) for component in diffuse[:3])
    except (TypeError, ValueError, OverflowError):
        source = (0.8, 0.8, 0.8)
    if len(source) < 3 or not all(math.isfinite(value) for value in source):
        source = (0.8, 0.8, 0.8)
    try:
        weight = float(transmission)
    except (TypeError, ValueError, OverflowError):
        weight = 0.0
    if not math.isfinite(weight):
        weight = 0.0
    if not has_refraction_map and weight >= 1.0 - 1.0e-6:
        return (0.85, 0.85, 0.85)
    return source


def vray_principled_metal_uses_reflection(
        diffuse: Any, reflection: Any, has_diffuse_map: bool = False,
) -> bool:
    """Return whether a legacy V-Ray metal needs Reflection as its tint.

    In V-Ray's metalness workflow the Diffuse/Base colour remains the primary
    conductor colour; Reflection is a separate reflectivity/edge-tint input.
    A Principled BSDF therefore normally keeps Diffuse as Base Color.  Some
    older asset libraries authored the inverse convention, however: Diffuse
    is exactly black and the only visible metal tint is stored in Reflection.
    Preserve that deliberate legacy setup without making a non-black Diffuse
    disappear merely because Metalness is one.
    """

    def _finite_rgb(value: Any, fallback: tuple[float, float, float]):
        try:
            result = tuple(float(component) for component in value[:3])
        except (TypeError, ValueError, OverflowError):
            result = fallback
        if len(result) < 3 or not all(math.isfinite(item) for item in result):
            return fallback
        return tuple(clamp(item, 0.0, 1.0, fallback[index])
                     for index, item in enumerate(result))

    if bool(has_diffuse_map):
        return False
    diffuse_rgb = _finite_rgb(diffuse, (0.8, 0.8, 0.8))
    reflection_rgb = _finite_rgb(reflection, (1.0, 1.0, 1.0))
    return max(diffuse_rgb) <= 1.0e-6 and max(reflection_rgb) > 1.0e-6


def vray_principled_infer_legacy_conductor(
        reflection: Any, *, has_reflection_map: bool,
        has_diffuse_map: bool = False,
        is_refractive: bool, trace_reflections: bool, metalness: Any,
        reflection_fresnel: bool, reflection_ior: Any) -> bool:
    """Recognize legacy V-Ray metals authored before a Metalness control.

    Such materials commonly use a high Fresnel IOR and put their visible
    conductor colour in Reflection.  The Reflection constant can be black when
    a map drives that slot, so map presence must participate in the test.  An
    active Diffuse map is authoritative, however: ordinary legacy VRayMtl wood
    and fabric materials often disable Fresnel and add a low-amount Reflection
    map.  Treating that combination as metal replaces their diffuse texture
    with a nearly black conductor tint.
    """

    try:
        source_metalness = float(metalness)
    except (TypeError, ValueError, OverflowError):
        source_metalness = 0.0
    if not math.isfinite(source_metalness):
        source_metalness = 0.0
    try:
        ior = float(reflection_ior)
    except (TypeError, ValueError, OverflowError):
        ior = 1.0
    if not math.isfinite(ior):
        ior = 1.0
    try:
        rgb = tuple(float(component) for component in reflection[:3])
    except (TypeError, ValueError, OverflowError):
        rgb = (0.0, 0.0, 0.0)
    if len(rgb) < 3 or not all(math.isfinite(value) for value in rgb):
        rgb = (0.0, 0.0, 0.0)
    bright_constant = max(rgb) > 0.35
    high_reflection = (not bool(reflection_fresnel) or ior >= 5.0 - 1.0e-6)
    return bool(
        not is_refractive
        and trace_reflections
        and source_metalness <= 1.0e-6
        and not bool(has_diffuse_map)
        and (bright_constant or has_reflection_map)
        and high_reflection
    )


def vray_principled_metal_base_color(
        diffuse: Any, reflection: Any, metalness: Any,
        has_diffuse_map: bool = False,
) -> tuple[float, float, float]:
    """Approximate V-Ray's two-colour conductor with Principled Base Color.

    Principled has one conductor colour, while VRayMtl stores Diffuse/Base and
    Reflection/edge tint independently.  Use Diffuse for ordinary PBR metals.
    Only the legacy black-Diffuse/non-black-Reflection convention falls back
    to Reflection, then Metalness interpolates from the dielectric endpoint.
    """

    def _finite_rgb(value: Any, fallback: tuple[float, float, float]):
        try:
            result = tuple(float(component) for component in value[:3])
        except (TypeError, ValueError, OverflowError):
            result = fallback
        if len(result) < 3 or not all(math.isfinite(item) for item in result):
            return fallback
        return tuple(clamp(item, 0.0, 1.0, fallback[index])
                     for index, item in enumerate(result))

    diffuse_rgb = _finite_rgb(diffuse, (0.8, 0.8, 0.8))
    reflection_rgb = _finite_rgb(reflection, (1.0, 1.0, 1.0))
    conductor_rgb = (
        reflection_rgb
        if vray_principled_metal_uses_reflection(
            diffuse_rgb, reflection_rgb, has_diffuse_map)
        else diffuse_rgb
    )
    weight = clamp(metalness, 0.0, 1.0, 0.0)
    return tuple(
        diffuse_rgb[index] * (1.0 - weight)
        + conductor_rgb[index] * weight
        for index in range(3)
    )


def normalize_renderer_bump_strength(
        value: Any, divisor: Any, default: float = 1.0) -> float:
    """Convert a renderer-specific bump amount to Blender's strength scale.

    Renderer integrations use different serialized spinner domains. Corona
    Legacy height bump uses 99 points, Corona Physical stores a direct 0..1
    multiplier, V-Ray height bump uses a percentage-like 100 points, and
    legacy V-Ray tangent normal amounts use 1000 points. The caller supplies
    the appropriate divisor. Preserve the sign because negative source values
    control Blender's invert state.
    """

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = float(default)
    if not math.isfinite(number):
        number = float(default)
    try:
        scale = abs(float(divisor))
    except (TypeError, ValueError, OverflowError):
        scale = 1.0
    if not math.isfinite(scale) or scale <= 1.0e-12:
        scale = 1.0
    return number / scale


def vray_tangent_normal_multiplier_divisor(
        dll_names: Iterable[Any]) -> float:
    """Return the saved VRayMtl normal-amount domain for one MAX file.

    Chaos changed this rollout's serialized scale.  Very old V-Ray builds
    identified by ``vrender90.dlr`` store ten points for each displayed
    percent (750 means 75%), while the later year-suffixed renderer DLLs store
    the displayed percentage directly (-50 means -50%).  The distinction is
    file provenance, not whether the texture happens to be a height or normal
    bitmap, so do not infer it from the numeric magnitude.
    """

    renderer_suffixes = []
    for item in dll_names:
        match = re.search(
            r"(?i)(?:^|[\\/])?vrender(\d+)\.dlr(?:$|[^a-z0-9])",
            str(item).strip(),
        )
        if match is None:
            continue
        try:
            renderer_suffixes.append(int(match.group(1)))
        except (TypeError, ValueError, OverflowError):
            continue
    if renderer_suffixes and max(renderer_suffixes) < 1000:
        return 1000.0
    return 100.0


def canonical_height_bump(
        multiplier: Any, unit_distance: Any,
        invert: bool = False) -> tuple[float, float, bool]:
    """Return Blender settings for one signed MAX height-bump amount.

    Blender's Bump Strength blends between no bump and the full displaced
    normal, while Distance is the physical height multiplier.  MAX renderer
    amounts are therefore folded into Distance exactly once instead of using
    Strength values above one. Distance is the exact signed amount magnitude
    multiplied by the converted MAX system-unit size; do not impose a Blender
    minimum because small authored values are common fabric-scale relief.
    """

    try:
        amount = float(multiplier)
    except (TypeError, ValueError, OverflowError):
        amount = 1.0
    if not math.isfinite(amount):
        amount = 1.0
    try:
        distance = abs(float(unit_distance))
    except (TypeError, ValueError, OverflowError):
        distance = 0.001
    if not math.isfinite(distance):
        distance = 0.001
    effective_distance = abs(amount) * distance
    # Preserve a genuinely disabled/zero MAX bump. Active height bumps keep
    # canonical Strength 1 and carry their complete magnitude in Distance.
    strength = 0.0 if abs(amount) <= 1.0e-12 else 1.0
    return (
        strength,
        effective_distance,
        bool(invert) != (amount < 0.0),
    )


def canonical_tangent_normal(
        multiplier: Any, flip_red: bool = False,
        flip_green: bool = False) -> tuple[float, bool, bool]:
    """Return magnitude and channel directions for a signed normal amount.

    A tangent-space normal has no physical Distance.  A negative MAX amount
    reverses its tangent X/Y perturbation around neutral, represented in
    Blender by flipping both red and green before the Normal Map node.
    """

    try:
        amount = float(multiplier)
    except (TypeError, ValueError, OverflowError):
        amount = 1.0
    if not math.isfinite(amount):
        amount = 1.0
    reverse = amount < 0.0
    return (
        abs(amount),
        bool(flip_red) != reverse,
        bool(flip_green) != reverse,
    )


def graph_has_tangent_normal(graph: Any, _visiting: Optional[set[int]] = None) -> bool:
    """Return whether *graph* produces tangent normals rather than heights.

    Renderer materials commonly place two VRayNormalMap nodes below a Falloff
    or Mix map.  That wrapper is still a normal-vector result; treating it as a
    greyscale height map creates a second Bump node with scene-unit Distance and
    greatly exaggerates the surface relief.
    """

    if not isinstance(graph, Mapping):
        if isinstance(graph, Sequence) and not isinstance(
                graph, (str, bytes, bytearray)):
            return any(graph_has_tangent_normal(item, _visiting)
                       for item in graph)
        return False
    visiting = set() if _visiting is None else _visiting
    identity = id(graph)
    if identity in visiting:
        return False
    visiting.add(identity)
    try:
        kind = normalize_kind(_first(
            graph, ("type", "kind", "class", "class_name"), "unknown"))
        if kind == "normal":
            return _token(graph.get("mode", "normal")) != "bump"
        # A constant MAX Mix amount makes one branch completely inactive.
        # Do not let a dormant VRayNormalMap classify the material's whole
        # bump slot as a tangent-normal graph.  Otherwise a live greyscale
        # branch is relabelled as a normal vector and its yellow Color socket
        # is wired straight into Principled Normal without a Bump node.
        if kind == "mix":
            factor = _first(graph, ("factor", "mask"), 0.5)
            if isinstance(factor, (int, float)) and math.isfinite(float(factor)):
                branch_names = (
                    ("a", "color1", "background")
                    if float(factor) <= 1.0e-9 else
                    ("b", "color2", "foreground")
                    if float(factor) >= 1.0 - 1.0e-9 else ())
                if branch_names:
                    return graph_has_tangent_normal(
                        _first(graph, branch_names), visiting)
        return any(
            graph_has_tangent_normal(value, visiting)
            for key, value in graph.items()
            if key in _CHILD_KEYS or key == "additional_bump"
        )
    finally:
        visiting.remove(identity)


def graph_has_height_normal(graph: Any, _visiting: Optional[set[int]] = None) -> bool:
    """Return whether a graph contains an explicit height-bump normal node."""

    if not isinstance(graph, Mapping):
        if isinstance(graph, Sequence) and not isinstance(
                graph, (str, bytes, bytearray)):
            return any(graph_has_height_normal(item, _visiting)
                       for item in graph)
        return False
    visiting = set() if _visiting is None else _visiting
    identity = id(graph)
    if identity in visiting:
        return False
    visiting.add(identity)
    try:
        kind = normalize_kind(_first(
            graph, ("type", "kind", "class", "class_name"), "unknown"))
        if kind == "normal":
            return _token(graph.get("mode", "normal")) == "bump"
        if kind == "mix":
            factor = _first(graph, ("factor", "mask"), 0.5)
            if isinstance(factor, (int, float)) and math.isfinite(float(factor)):
                branch_names = (
                    ("a", "color1", "background")
                    if float(factor) <= 1.0e-9 else
                    ("b", "color2", "foreground")
                    if float(factor) >= 1.0 - 1.0e-9 else ())
                if branch_names:
                    return graph_has_height_normal(
                        _first(graph, branch_names), visiting)
        return any(
            graph_has_height_normal(value, visiting)
            for key, value in graph.items()
            if key in _CHILD_KEYS or key == "additional_bump"
        )
    finally:
        visiting.remove(identity)


def scale_tangent_normal_graph(
        graph: Any, multiplier: Any, unit_distance: Any = 0.001,
        _memo: Optional[MutableMapping[int, Any]] = None, *,
        height_multiplier: Any = None) -> Any:
    """Scale every tangent-normal leaf while preserving wrapper topology.

    ``Falloff(VRayNormalMap, VRayNormalMap)`` must remain a normal-vector graph.
    The material bump amount belongs on each Normal Map strength; it must not be
    converted into a physical Bump Distance after the Falloff blend.
    """

    try:
        amount = float(multiplier)
    except (TypeError, ValueError, OverflowError):
        amount = 1.0
    if not math.isfinite(amount):
        amount = 1.0
    height_amount = amount if height_multiplier is None else clamp(
        height_multiplier, -1.0e9, 1.0e9, amount)
    if isinstance(graph, Sequence) and not isinstance(
            graph, (str, bytes, bytearray)):
        return [scale_tangent_normal_graph(
            item, amount, unit_distance, _memo,
            height_multiplier=height_amount) for item in graph]
    if not isinstance(graph, Mapping):
        return graph
    memo = {} if _memo is None else _memo
    identity = id(graph)
    if identity in memo:
        return memo[identity]
    result = dict(graph)
    memo[identity] = result
    kind = normalize_kind(_first(
        graph, ("type", "kind", "class", "class_name"), "unknown"))
    if kind == "normal" and _token(graph.get("mode", "normal")) != "bump":
        local = clamp(graph.get("strength", 1.0), -1.0e9, 1.0e9, 1.0)
        signed = local * amount
        strength, flip_red, flip_green = canonical_tangent_normal(
            signed, graph.get("flip_red", False), graph.get("flip_green", False))
        result["strength"] = strength
        result["flip_red"] = flip_red
        result["flip_green"] = flip_green
        result["source_normal_multiplier"] = signed
        if graph.get("additional_bump") is not None:
            additional = clamp(
                graph.get("additional_bump_strength", 1.0),
                -1.0e9, 1.0e9, 1.0) * height_amount
            distance = clamp(
                graph.get("additional_bump_distance", unit_distance),
                0.0, 1.0e9, 0.001)
            strength, distance, invert = canonical_height_bump(
                additional, distance,
                bool(graph.get("additional_bump_invert", False)))
            result["additional_bump_strength"] = strength
            result["additional_bump_distance"] = distance
            result["additional_bump_invert"] = invert
            result["source_additional_bump_multiplier"] = additional
            result["source_additional_bump_unit_distance"] = clamp(
                graph.get("additional_bump_distance", unit_distance),
                0.0, 1.0e9, 0.001)
    for key, value in graph.items():
        if key in _CHILD_KEYS or key == "additional_bump":
            if isinstance(value, (Mapping, list, tuple)):
                result[key] = scale_tangent_normal_graph(
                    value, amount, unit_distance, memo,
                    height_multiplier=height_amount)
    result["semantic"] = "normal"
    return result


def normalize_color(value: Any, default: Sequence[float] = (0.8, 0.8, 0.8, 1.0)) -> tuple[float, float, float, float]:
    """Convert RGB/RGBA values in either 0..1 or 0..255 form to RGBA."""

    if isinstance(value, Mapping):
        values = [value.get(channel) for channel in ("r", "g", "b", "a")]
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        values = list(value[:4])
    else:
        values = []

    fallback = list(default[:4])
    while len(fallback) < 4:
        fallback.append(1.0)
    while len(values) < 4:
        values.append(fallback[len(values)])
    converted = []
    for index, item in enumerate(values[:4]):
        try:
            converted.append(float(item))
        except (TypeError, ValueError, OverflowError):
            converted.append(float(fallback[index]))
    if max((abs(item) for item in converted[:3]), default=0.0) > 1.0:
        converted[:3] = [item / 255.0 for item in converted[:3]]
    return tuple(clamp(item, 0.0, 1.0, fallback[index]) for index, item in enumerate(converted))


def normalize_linear_rgba(
        value: Any,
        default: Sequence[float] = (0.8, 0.8, 0.8, 1.0),
) -> tuple[float, float, float, float]:
    """Normalize scene-linear RGBA without treating HDR RGB as 0..255.

    VRayColor stores evaluated linear channels, which may legitimately exceed
    one or be negative.  Only alpha is a normalized coverage value.
    """

    if isinstance(value, Mapping):
        values = [value.get(channel) for channel in ("r", "g", "b", "a")]
    elif isinstance(value, Sequence) and not isinstance(
            value, (str, bytes, bytearray)):
        values = list(value[:4])
    else:
        values = []
    fallback = list(default[:4])
    while len(fallback) < 4:
        fallback.append(1.0)
    while len(values) < 4:
        values.append(fallback[len(values)])
    rgb = tuple(
        clamp(values[index], -1.0e9, 1.0e9, fallback[index])
        for index in range(3)
    )
    alpha = clamp(values[3], 0.0, 1.0, fallback[3])
    return rgb + (alpha,)


def hue_degrees_to_blender(value: Any) -> float:
    """Convert a signed hue rotation in degrees to Blender's 0.5-neutral Hue."""

    degrees = clamp(value, -1.0e9, 1.0e9, 0.0)
    # Blender's Hue input is periodic and 0.5 means no rotation.
    return (0.5 + degrees / 360.0) % 1.0


def percent_offset_to_factor(value: Any) -> float:
    """Convert a renderer's zero-neutral percentage to a one-neutral factor."""

    return max(0.0, 1.0 + clamp(value, -1.0e9, 1.0e9, 0.0) / 100.0)


def color_correct_values(ir: Mapping[str, Any]) -> dict[str, float]:
    """Return Blender-ready values for a normalized color-correction IR node.

    Plain ``hue``/``saturation``/``value`` fields use Blender semantics.  Corona
    and similar zero-neutral values can be represented without ambiguity using
    ``hue_degrees``, ``saturation_percent`` and ``value_percent``.
    """

    if "hue_degrees" in ir:
        hue = hue_degrees_to_blender(ir.get("hue_degrees"))
    elif str(ir.get("hue_unit", "")).lower() in {"degree", "degrees", "deg"}:
        hue = hue_degrees_to_blender(ir.get("hue", 0.0))
    else:
        hue = clamp(ir.get("hue", 0.5), 0.0, 1.0, 0.5)

    if "saturation_percent" in ir:
        saturation = percent_offset_to_factor(ir.get("saturation_percent"))
    else:
        saturation = max(0.0, clamp(ir.get("saturation", 1.0), -1.0e9, 1.0e9, 1.0))

    if "value_percent" in ir:
        value = percent_offset_to_factor(ir.get("value_percent"))
    else:
        value = max(0.0, clamp(ir.get("value", 1.0), -1.0e9, 1.0e9, 1.0))

    return {
        "brightness": clamp(ir.get("brightness", 0.0), -100.0, 100.0, 0.0),
        "contrast": clamp(ir.get("contrast", 0.0), -100.0, 100.0, 0.0),
        "hue": hue,
        "saturation": saturation,
        "value": value,
    }


def corona_color_correct_brightness(value: Any, brightness: Any) -> float:
    """Evaluate CoronaColorCorrect's authored brightness curve for one value.

    This is a direct scalar port of ``CoronaColorCorrectTex::applyBrightness``.
    Corona's decimal Brightness control is not Blender's additive Brightness
    socket, so retaining this transfer curve is required for matching renders.
    """

    x = clamp(value, -1.0e9, 1.0e9, 0.0)
    amount = clamp(brightness, -1.0e6, 1.0e6, 0.0)
    if abs(amount) <= 1.0e-12 or not (-1.0e7 < x < 1.0):
        return x
    maximum = 5.0
    normalized = abs(amount) * maximum
    exponent = normalized + 1.0 if amount >= 0.0 else 1.0 / (normalized + 1.0)
    coefficient_parameter = normalized / maximum
    root = math.sqrt(max(0.0, x))
    coefficient = (
        (1.0 - coefficient_parameter) * (1.0 - (1.0 - root) ** 2.0)
        + coefficient_parameter
    )
    power_function = 1.0 - (1.0 - root) ** exponent
    result = power_function * coefficient + (1.0 - coefficient) * root
    return result * result


_CORONA_CONTRAST_FORWARD_NUMERATOR = (
    0.00817682218578339, 1.7777296169055488,
    17.44413409637164, 13.855737238447462)
_CORONA_CONTRAST_FORWARD_DENOMINATOR = (
    0.009335503744496092, 1.7220031988517122,
    11.960345541177771, 3.950055909812628)
_CORONA_CONTRAST_BACKWARD_NUMERATOR = (
    0.18229988359387864, 0.5121879652644278,
    0.6340533915667733, 3.8048322907095837)
_CORONA_CONTRAST_BACKWARD_DENOMINATOR = (
    1.2790123467761418, 3.6338648144881467,
    -0.5241435949005835, 0.10437664096152967)


def _corona_color_correct_rational(
        value: float, numerator: Sequence[float], denominator: Sequence[float],
        constant: float) -> float:
    square = value * value
    cube = value * square
    top = numerator[0] + numerator[1] * value + numerator[2] * square + numerator[3] * cube
    bottom = (
        denominator[0] + denominator[1] * value
        + denominator[2] * square + denominator[3] * cube)
    if abs(bottom) < 1.0e-20:
        bottom = math.copysign(1.0e-20, bottom if bottom else 1.0)
    return constant + top / bottom


def corona_color_correct_contrast(value: Any, contrast: Any) -> float:
    """Evaluate CoronaColorCorrect's contrast operator for one scalar value."""

    x = clamp(value, -1.0e9, 1.0e9, 0.0)
    amount = clamp(contrast, -1.0e6, 1.0e6, 1.0)
    if abs(amount - 1.0) <= 1.0e-12 or not (0.0 < x < 1.0):
        return x
    positive = amount >= 1.0
    exponent_factor = -amount if positive else (amount - 1.0) * 10.0
    if abs(exponent_factor) <= 1.0e-20:
        return x

    def safe_exp(number: float) -> float:
        return math.exp(max(-700.0, min(700.0, number)))

    value_zero = 1.0 / (1.0 + safe_exp(-0.5 * exponent_factor))
    denominator = 0.5 - value_zero
    if abs(denominator) <= 1.0e-20:
        return x
    correction_multiply = 0.5 / denominator
    correction_add = -0.5 * correction_multiply + 0.5
    negative_min = safe_exp(0.5 * exponent_factor)
    negative_max = 1.0 / max(negative_min, 1.0e-300)
    shifted = _corona_color_correct_rational(
        x, _CORONA_CONTRAST_FORWARD_NUMERATOR,
        _CORONA_CONTRAST_FORWARD_DENOMINATOR, -0.8757956215575504)
    if positive:
        logistic = 1.0 / (1.0 + safe_exp((shifted - 0.5) * exponent_factor))
        transformed = logistic * correction_multiply + correction_add
    else:
        divisor = shifted - correction_add
        if abs(divisor) <= 1.0e-20:
            divisor = math.copysign(1.0e-20, divisor if divisor else 1.0)
        exponential = correction_multiply / divisor - 1.0
        low = min(negative_min, negative_max)
        high = max(negative_min, negative_max)
        exponential = max(low, min(high, exponential))
        transformed = math.log(max(exponential, 1.0e-300)) / exponent_factor + 0.5
    return _corona_color_correct_rational(
        transformed, _CORONA_CONTRAST_BACKWARD_NUMERATOR,
        _CORONA_CONTRAST_BACKWARD_DENOMINATOR, -0.1425081277525129)


def _first(mapping: Mapping[str, Any], names: Sequence[str], default: Any = None) -> Any:
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return default


def normalize_ir(graph: Any, _memo: Optional[MutableMapping[int, Any]] = None,
                 _visiting: Optional[set[int]] = None) -> Any:
    """Normalize a graph made of dictionaries without requiring Blender.

    Shared dictionary objects remain shared in the normalized result.  Cyclic
    edges are replaced by an ``unknown`` node so malformed MAX references cannot
    recurse forever.
    """

    if graph is None or isinstance(graph, (int, float, bool)):
        return graph
    if isinstance(graph, Sequence) and not isinstance(graph, (str, bytes, bytearray)):
        return [normalize_ir(item, _memo, _visiting) for item in graph]
    if not isinstance(graph, Mapping):
        return {"type": "unknown", "value": graph, "reason": "not-a-mapping"}

    memo = {} if _memo is None else _memo
    visiting = set() if _visiting is None else _visiting
    identity = id(graph)
    if identity in visiting:
        return {
            "type": "unknown",
            "name": str(graph.get("name", graph.get("class", "Cyclic reference"))),
            "reason": "cycle",
        }
    if identity in memo:
        return memo[identity]

    visiting.add(identity)
    raw_kind = _first(graph, ("type", "kind", "class", "class_name"), "unknown")
    result = dict(graph)
    memo[identity] = result
    result["type"] = normalize_kind(raw_kind)
    if result["type"] == "unknown":
        result.setdefault("source_type", str(raw_kind or "unknown"))

    if result["type"] == "image":
        result["path"] = str(_first(result, ("path", "filename", "file", "bitmap"), "") or "")
        color_space = str(_first(result, ("colorspace", "color_space"), "") or "")
        role = _token(result.get("role", ""))
        result["non_color"] = bool(result.get("non_color", False)) or _token(color_space) in {
            "noncolor", "raw", "data",
        } or role in {
            "normal", "bump", "roughness", "glossiness", "metallic", "opacity", "alpha", "displacement",
        }
    elif result["type"] == "color":
        result["value"] = normalize_color(_first(result, ("value", "color", "rgba", "rgb")))
    elif result["type"] == "blackbody":
        result["temperature"] = clamp(
            result.get("temperature", 6500.0), 800.0, 40000.0, 6500.0)
        result["multiplier"] = clamp(
            result.get("multiplier", 1.0), -1.0e9, 1.0e9, 1.0)
        result["alpha"] = clamp(
            result.get("alpha", 1.0), 0.0, 1.0, 1.0)
        result["value"] = normalize_color(_first(
            result, ("value", "color", "rgba", "rgb"),
            (1.0, 1.0, 1.0, result["alpha"])))
    elif result["type"] == "color_map":
        result["solid_color"] = normalize_color(_first(
            result, ("solid_color", "value", "color", "rgba", "rgb")))
        result["gamma"] = clamp(
            result.get("gamma", 1.0), 1.0e-6, 1.0e6, 1.0)
        result["gain"] = clamp(
            result.get("gain", 1.0), 1.0e-6, 1.0e6, 1.0)
        result["reverse_gamma"] = bool(result.get("reverse_gamma", False))
        result["map_enabled"] = bool(result.get("map_enabled", False))
    elif result["type"] == "vray_color":
        result["value"] = normalize_linear_rgba(
            _first(result, ("value", "color", "rgba", "rgb")))
        result["rgb_multiplier"] = clamp(
            result.get("rgb_multiplier", 1.0), -1.0e9, 1.0e9, 1.0)
    elif result["type"] == "vray_comp":
        try:
            operator = int(result.get("operator", 0))
        except (TypeError, ValueError, OverflowError):
            operator = 0
        result["operator"] = max(0, min(10, operator))
        result["mix_amount"] = clamp(
            result.get("mix_amount", 1.0), 0.0, 1.0, 1.0)
    elif result["type"] == "normal":
        original = _token(raw_kind)
        result.setdefault("mode", "bump" if original == "bump" else "normal")

    for key in _CHILD_KEYS:
        if key in result and isinstance(result[key], (Mapping, list, tuple)):
            result[key] = normalize_ir(result[key], memo, visiting)

    visiting.remove(identity)
    return result


def color_map_values(
        value: Any, gamma: Any = 1.0, gain: Any = 1.0,
        reverse_gamma: bool = False) -> tuple[float, float, float, float]:
    """Evaluate the native 3ds Max ``ColorMap`` numeric controls.

    Autodesk defines the normal direction as Gain followed by gamma
    correction.  A deterministic 3ds Max render-map fixture confirms the
    exact channel formulas used by saved files::

        normal:  max(channel * gain, 0) ** (1 / gamma)
        reverse: max(channel, 0) ** gamma / gain

    ColorMap's evaluated alpha is opaque even when the saved swatch contains
    an alpha component, so this helper returns ``1.0`` for alpha.
    """

    rgba = normalize_linear_rgba(value)
    exponent = clamp(gamma, 1.0e-6, 1.0e6, 1.0)
    scale = clamp(gain, 1.0e-6, 1.0e6, 1.0)
    if reverse_gamma:
        rgb = tuple(max(component, 0.0) ** exponent / scale
                    for component in rgba[:3])
    else:
        inverse = 1.0 / exponent
        rgb = tuple(max(component * scale, 0.0) ** inverse
                    for component in rgba[:3])
    return tuple(clamp(component, 0.0, 1.0, 0.0)
                 for component in rgb) + (1.0,)


def evaluate_static_color(
        graph: Any, _visiting: Optional[set[int]] = None,
) -> Optional[tuple[float, float, float, float]]:
    """Return a constant graph's evaluated RGBA, or ``None`` if dynamic.

    This is intentionally conservative.  It is used for Blender's Viewport
    Display Color, which cannot evaluate a shader tree.  Constant CoronaColor,
    VRayColor, native ColorMap, and their simple map-amount Mix wrappers can be
    represented exactly; image/procedural graphs keep the material swatch.
    """

    if isinstance(graph, Sequence) and not isinstance(
            graph, (str, bytes, bytearray)):
        return normalize_linear_rgba(graph)
    if not isinstance(graph, Mapping):
        return None
    visiting = set() if _visiting is None else _visiting
    identity = id(graph)
    if identity in visiting:
        return None
    visiting.add(identity)
    try:
        kind = normalize_kind(_first(
            graph, ("type", "kind", "class", "class_name"), "unknown"))
        if kind == "color":
            return normalize_color(_first(
                graph, ("value", "color", "rgba", "rgb")))
        if kind == "blackbody":
            return normalize_color(_first(
                graph, ("value", "color", "rgba", "rgb"),
                (1.0, 1.0, 1.0, graph.get("alpha", 1.0))))
        if kind == "vray_color":
            rgba = normalize_linear_rgba(_first(
                graph, ("value", "color", "rgba", "rgb")))
            multiplier = clamp(
                graph.get("rgb_multiplier", 1.0), -1.0e9, 1.0e9, 1.0)
            return tuple(clamp(component * multiplier, 0.0, 1.0, 0.0)
                         for component in rgba[:3]) + (rgba[3],)
        if kind == "color_map":
            solid = normalize_color(_first(
                graph, ("solid_color", "value", "color", "rgba", "rgb")))
            source = None
            if bool(graph.get("map_enabled", False)):
                source = evaluate_static_color(_first(
                    graph, ("input", "map", "source", "texture")), visiting)
            return color_map_values(
                source or solid,
                graph.get("gamma", 1.0),
                graph.get("gain", 1.0),
                bool(graph.get("reverse_gamma", False)),
            )
        if kind == "vray_comp":
            first = evaluate_static_color(_first(
                graph, ("a", "color1", "map1", "background")), visiting)
            second = evaluate_static_color(_first(
                graph, ("b", "color2", "map2", "foreground")), visiting)
            if first is None or second is None:
                return None
            try:
                operator = int(graph.get("operator", 0))
            except (TypeError, ValueError, OverflowError):
                operator = 0
            amount = clamp(graph.get("mix_amount", 1.0), 0.0, 1.0, 1.0)
            if operator == 0:
                operation = tuple(a + b for a, b in zip(first, second))
            elif operator == 1:
                operation = tuple(a - b for a, b in zip(first, second))
            elif operator == 2:
                operation = tuple(abs(a - b) for a, b in zip(first, second))
            elif operator == 3:
                operation = tuple(a * b for a, b in zip(first, second))
            elif operator == 4:
                operation = tuple(
                    a / b if abs(b) > 1.0e-12 else 0.0
                    for a, b in zip(first, second))
            elif operator == 5:
                operation = tuple(min(a, b) for a, b in zip(first, second))
            elif operator == 6:
                operation = tuple(max(a, b) for a, b in zip(first, second))
            elif operator == 9:
                alpha = clamp(second[3], 0.0, 1.0, 1.0)
                operation = tuple(
                    a * (1.0 - alpha) + b * alpha
                    for a, b in zip(first, second))
            elif operator == 10:
                alpha = clamp(second[3], 0.0, 1.0, 1.0)
                operation = tuple(
                    a * (1.0 - alpha) + b
                    for a, b in zip(first, second))
            else:
                # Color Shift/Tint do not have a faithful static RGB formula
                # here.  Keep the viewport swatch instead of inventing one.
                return None
            return tuple(
                first[index] * (1.0 - amount) + operation[index] * amount
                for index in range(4))
        if kind == "mix" and _token(graph.get("blend", "MIX")) == "mix":
            first = evaluate_static_color(_first(
                graph, ("a", "color1", "map1", "background")), visiting)
            second = evaluate_static_color(_first(
                graph, ("b", "color2", "map2", "foreground")), visiting)
            factor_value = _first(graph, ("factor", "mask", "amount"), 0.5)
            if isinstance(factor_value, (int, float)):
                factor = clamp(factor_value, 0.0, 1.0, 0.5)
            else:
                factor_color = evaluate_static_color(factor_value, visiting)
                if factor_color is None:
                    return None
                factor = clamp(
                    factor_color[0] * 0.2126
                    + factor_color[1] * 0.7152
                    + factor_color[2] * 0.0722,
                    0.0, 1.0, 0.5)
            if first is None or second is None:
                return None
            return tuple(
                first[index] * (1.0 - factor) + second[index] * factor
                for index in range(4))
        return None
    finally:
        visiting.discard(identity)


_IMAGE_BASENAME_INDEX_CACHE: dict[
    tuple[tuple[str, ...], bool], dict[str, tuple[str, ...]]
] = {}
# Image search used to share only the directory walk.  On a large extracted
# archive a material can still make hundreds of failed extension/stem and
# contextual lookups; each one then scanned every indexed filename again.  The
# following caches deliberately live for one import/relink operation and are
# cleared by ``clear_image_locator_cache``.  They turn those repeated searches
# into dictionary lookups without retaining filesystem state across imports.
_IMAGE_STEM_INDEX_CACHE: dict[
    tuple[tuple[str, ...], bool], dict[str, tuple[str, ...]]
] = {}
_IMAGE_NORMALIZED_STEM_INDEX_CACHE: dict[
    tuple[tuple[str, ...], bool], dict[tuple[str, ...], tuple[str, ...]]
] = {}
_IMAGE_CONTEXTUAL_CANDIDATE_CACHE: dict[
    tuple[tuple[str, ...], bool],
    tuple[tuple[tuple[str, ...], str, str], ...],
] = {}
_IMAGE_LOOKUP_CACHE: dict[
    tuple[tuple[tuple[str, ...], bool], str], Optional[str]
] = {}
_IMAGE_CONTEXTUAL_LOOKUP_CACHE: dict[
    tuple[tuple[tuple[str, ...], bool], str, str, str], Optional[str]
] = {}

# ``bpy.data.images`` is global to a Blender process, while a material builder
# is intentionally short lived.  Re-scanning that collection for every image
# node becomes quadratic on scenes with many material maps.  Cache importer-
# owned role variants globally and validate entries before reuse; callers clear
# it at every import/relink boundary.
_ROLE_IMAGE_DATABLOCK_CACHE: dict[
    tuple[int, str, bool], Any
] = {}
_ROLE_IMAGE_DATABLOCK_CACHE_READY: set[int] = set()

_IMAGE_FILE_EXTENSIONS = frozenset({
    ".bmp", ".cin", ".dds", ".dpx", ".exr", ".gif", ".hdr",
    ".jpeg", ".jpg", ".png", ".psd", ".tga", ".tif", ".tiff",
    ".webp",
})

_IMAGE_ROLE_WORDS = {
    "basecolor": frozenset({
        "albedo", "basecolor", "color", "colour", "diff", "diffuse",
    }),
    "normal": frozenset({"bump", "height", "normal", "norm", "nrm"}),
    "roughness": frozenset({
        "gloss", "glossiness", "rough", "roughness",
    }),
    "specular": frozenset({
        "reflect", "reflection", "refl", "spec", "specular",
    }),
    "opacity": frozenset({
        "alpha", "cutout", "mask", "opacity", "transparent", "transparency",
    }),
    "displacement": frozenset({"disp", "displace", "displacement", "height"}),
    "metallic": frozenset({"metal", "metallic", "metalness"}),
}


def _image_name_tokens(value: os.PathLike[str] | str | None) -> tuple[str, ...]:
    """Return stable filename/material tokens for conservative image matching."""

    if not value:
        return ()
    name = os.path.basename(os.fspath(value).replace("\\", "/"))
    stem = os.path.splitext(name)[0]
    # Blender's generated duplicate suffix is not part of the MAX material
    # identity (for example ``Fabric.001``).
    stem = re.sub(r"\.\d{3}$", "", stem.casefold())
    return tuple(re.findall(r"[a-z]+|\d+", stem))


def _image_role_family(role: Any) -> str:
    token = re.sub(r"[^a-z0-9]+", "", str(role or "").casefold())
    if token in {"base", "basecolor", "color", "colour", "diffuse"}:
        return "basecolor"
    if token in {"normal", "normalmap", "bump", "height"}:
        return "normal"
    if token in {"roughness", "roughnessgloss", "gloss", "glossiness"}:
        return "roughness"
    if token in {"spec", "specular", "specularcolor", "reflection", "refl"}:
        return "specular"
    if token in {"alpha", "cutout", "mask", "opacity", "transparency"}:
        return "opacity"
    if token in {"disp", "displace", "displacement"}:
        return "displacement"
    if token in {"metal", "metallic", "metalness"}:
        return "metallic"
    return ""


def _is_packaging_revision_suffix(tokens: Sequence[str]) -> bool:
    """Return whether extra filename tokens are an explicit revision label.

    Asset vendors often keep the filename stored in MAX but append a revision
    such as ``vol2`` to the files shipped beside it.  This is intentionally
    narrower than fuzzy matching: a plain number is not accepted, and the
    caller must still prove that exactly one compatible file exists.
    """

    suffix = tuple(str(token).casefold() for token in tokens if token)
    if not suffix or len(suffix) > 4:
        return False
    if suffix[0] in {
            "vol", "volume", "ver", "version", "rev", "revision"}:
        return any(token.isdigit() for token in suffix[1:])
    return suffix in {
        ("final",), ("new",), ("updated",), ("update",), ("copy",),
    }


def clear_image_locator_cache() -> None:
    """Discard shared recursive image indexes.

    A MAX scene can construct many material builders with the same texture
    roots.  Sharing the basename index prevents walking a large extracted
    archive once per material, while clearing it at import/relink boundaries
    keeps newly added files discoverable.
    """

    _IMAGE_BASENAME_INDEX_CACHE.clear()
    _IMAGE_STEM_INDEX_CACHE.clear()
    _IMAGE_NORMALIZED_STEM_INDEX_CACHE.clear()
    _IMAGE_CONTEXTUAL_CANDIDATE_CACHE.clear()
    _IMAGE_LOOKUP_CACHE.clear()
    _IMAGE_CONTEXTUAL_LOOKUP_CACHE.clear()
    _ROLE_IMAGE_DATABLOCK_CACHE.clear()
    _ROLE_IMAGE_DATABLOCK_CACHE_READY.clear()


class ImageLocator:
    """Resolve image paths, optionally indexing search roots recursively."""

    def __init__(self, roots: Iterable[os.PathLike[str] | str] = (), recursive: bool = True):
        self.roots = tuple(os.path.abspath(os.fspath(root)) for root in roots if root)
        self.recursive = bool(recursive)
        self._basename_index: Optional[dict[str, tuple[str, ...]]] = None

    @property
    def _cache_key(self) -> tuple[tuple[str, ...], bool]:
        return (
            tuple(os.path.normcase(root) for root in self.roots),
            self.recursive,
        )

    def _build_index(self) -> dict[str, tuple[str, ...]]:
        cache_key = self._cache_key
        cached = _IMAGE_BASENAME_INDEX_CACHE.get(cache_key)
        if cached is not None:
            return cached
        grouped: dict[str, dict[str, str]] = {}

        def add(filename: str, path: str) -> None:
            absolute = os.path.abspath(path)
            grouped.setdefault(filename.casefold(), {}).setdefault(
                os.path.normcase(absolute), absolute)

        for root in self.roots:
            if not os.path.isdir(root):
                continue
            if self.recursive:
                for directory, directories, files in os.walk(root):
                    directories.sort(key=str.lower)
                    for filename in sorted(files, key=str.lower):
                        add(filename, os.path.join(directory, filename))
            else:
                try:
                    files = os.listdir(root)
                except OSError:
                    continue
                for filename in sorted(files, key=str.lower):
                    candidate = os.path.join(root, filename)
                    if os.path.isfile(candidate):
                        add(filename, candidate)
        index = {
            filename: tuple(sorted(paths.values(), key=str.casefold))
            for filename, paths in grouped.items()
        }
        _IMAGE_BASENAME_INDEX_CACHE[cache_key] = index
        return index

    def _stem_index(self) -> dict[str, tuple[str, ...]]:
        """Return compatible image paths grouped by filename stem once."""

        cache_key = self._cache_key
        cached = _IMAGE_STEM_INDEX_CACHE.get(cache_key)
        if cached is not None:
            return cached
        index = self._basename_index or self._build_index()
        grouped: dict[str, list[str]] = {}
        for indexed_name, indexed_paths in index.items():
            extension = os.path.splitext(indexed_name)[1]
            if extension not in _IMAGE_FILE_EXTENSIONS:
                continue
            stem = os.path.splitext(indexed_name)[0]
            grouped.setdefault(stem, []).extend(indexed_paths)
        result = {
            stem: tuple(sorted(paths, key=str.casefold))
            for stem, paths in grouped.items()
        }
        _IMAGE_STEM_INDEX_CACHE[cache_key] = result
        return result

    def _normalized_stem_index(
            self) -> dict[tuple[str, ...], tuple[str, ...]]:
        """Group image paths by an exact alphanumeric filename identity.

        Some commercial archives replace one saved separator with several
        separators (``alu-refl`` -> ``alu----refl`` or ``cap_normal`` ->
        ``cap__normal``).  The ordered alphanumeric tokens remain identical,
        which is much safer than fuzzy or material-name matching.
        """

        cache_key = self._cache_key
        cached = _IMAGE_NORMALIZED_STEM_INDEX_CACHE.get(cache_key)
        if cached is not None:
            return cached
        index = self._basename_index or self._build_index()
        grouped: dict[tuple[str, ...], list[str]] = {}
        for indexed_name, indexed_paths in index.items():
            if os.path.splitext(indexed_name)[1] not in _IMAGE_FILE_EXTENSIONS:
                continue
            identity = _image_name_tokens(indexed_name)
            if identity:
                grouped.setdefault(identity, []).extend(indexed_paths)
        result = {
            identity: tuple(sorted(paths, key=str.casefold))
            for identity, paths in grouped.items()
        }
        _IMAGE_NORMALIZED_STEM_INDEX_CACHE[cache_key] = result
        return result

    def _contextual_candidates(self) -> tuple[tuple[tuple[str, ...], str, str], ...]:
        """Tokenize indexed image names once for contextual recovery."""

        cache_key = self._cache_key
        cached = _IMAGE_CONTEXTUAL_CANDIDATE_CACHE.get(cache_key)
        if cached is not None:
            return cached
        index = self._basename_index or self._build_index()
        candidates = []
        for indexed_name, indexed_paths in index.items():
            if os.path.splitext(indexed_name)[1] not in _IMAGE_FILE_EXTENSIONS:
                continue
            tokens = tuple(_image_name_tokens(indexed_name))
            if tokens:
                candidates.extend(
                    (tokens, "".join(tokens), path)
                    for path in indexed_paths)
        # The index is already deterministic, but preserve that guarantee for
        # contextual ties independently of file-system enumeration order.
        result = tuple(sorted(candidates, key=lambda item: item[2].casefold()))
        _IMAGE_CONTEXTUAL_CANDIDATE_CACHE[cache_key] = result
        return result

    def find(self, requested: os.PathLike[str] | str | None) -> Optional[str]:
        if not requested:
            return None
        value = os.path.expandvars(os.path.expanduser(os.fspath(requested)))
        lookup_key = (self._cache_key, os.path.normcase(os.path.normpath(value)))
        if lookup_key in _IMAGE_LOOKUP_CACHE:
            return _IMAGE_LOOKUP_CACHE[lookup_key]
        if os.path.isfile(value):
            result = os.path.abspath(value)
            _IMAGE_LOOKUP_CACHE[lookup_key] = result
            return result
        normalized = value.replace("\\", os.sep).replace("/", os.sep)
        for root in self.roots:
            candidate = os.path.join(root, normalized)
            if os.path.isfile(candidate):
                result = os.path.abspath(candidate)
                _IMAGE_LOOKUP_CACHE[lookup_key] = result
                return result

        # Preserve the saved directory tail before falling back to a bare
        # basename.  Material libraries commonly contain hundreds of generic
        # names such as ``001.jpg`` in sibling material folders.  The author's
        # absolute drive is unavailable, but its final ``material/file`` tail
        # is still authoritative inside the packaged library.
        path_parts = [
            part for part in re.split(r"[\\/]+", value)
            if part not in {"", ".", ".."}
            and not re.fullmatch(r"[A-Za-z]:", part)
        ]
        for root in self.roots:
            for count in range(min(len(path_parts), 8), 1, -1):
                candidate = os.path.join(root, *path_parts[-count:])
                if os.path.isfile(candidate):
                    result = os.path.abspath(candidate)
                    _IMAGE_LOOKUP_CACHE[lookup_key] = result
                    return result

        # An explicitly supplied root may itself be the intended material or
        # maps directory.  Prefer its direct child over any recursive match.
        basename = os.path.basename(normalized)
        for root in self.roots:
            candidate = os.path.join(root, basename)
            if os.path.isfile(candidate):
                result = os.path.abspath(candidate)
                _IMAGE_LOOKUP_CACHE[lookup_key] = result
                return result
        if self._basename_index is None:
            self._basename_index = self._build_index()
        basename = basename.casefold()
        exact = self._basename_index.get(basename, ())
        if len(exact) == 1:
            _IMAGE_LOOKUP_CACHE[lookup_key] = exact[0]
            return exact[0]

        # Asset packs commonly contain a corrected JPG while the MAX scene
        # still asks for the earlier PNG/TIF filename.  A unique identical
        # stem is safe; unlike general fuzzy matching it cannot silently swap
        # one numbered texture for another.
        stem = os.path.splitext(basename)[0]
        compatible = self._stem_index().get(stem, ())
        result = compatible[0] if len(compatible) == 1 else None
        if result is None:
            normalized_identity = _image_name_tokens(basename)
            normalized = self._normalized_stem_index().get(
                normalized_identity, ()) if normalized_identity else ()
            result = normalized[0] if len(normalized) == 1 else None
        if result is None:
            # A packaged revision suffix is safe only when the complete saved
            # stem remains a token-for-token prefix, the extension is the
            # same, and one unique candidate exists.  This recovers, for
            # example, ``Wood...bed.jpg`` -> ``Wood...bed vol2.jpg`` without
            # ever treating ``wood 1.jpg`` as a replacement for ``wood.jpg``.
            requested_tokens = _image_name_tokens(basename)
            requested_compact = "".join(requested_tokens)
            extension = os.path.splitext(basename)[1]
            if len(requested_tokens) >= 4 and len(requested_compact) >= 16:
                revision_matches = {
                    os.path.normcase(path): path
                    for candidate_tokens, _candidate_compact, path
                    in self._contextual_candidates()
                    if os.path.splitext(path)[1].casefold() == extension
                    and len(candidate_tokens) > len(requested_tokens)
                    and candidate_tokens[:len(requested_tokens)] == requested_tokens
                    and _is_packaging_revision_suffix(
                        candidate_tokens[len(requested_tokens):])
                }
                if len(revision_matches) == 1:
                    result = next(iter(revision_matches.values()))
        _IMAGE_LOOKUP_CACHE[lookup_key] = result
        return result

    def find_contextual(self, requested: os.PathLike[str] | str | None,
                        material_name: str = "", role: Any = "") -> Optional[str]:
        """Recover renamed packaged textures using material and socket roles.

        This intentionally requires both a material-family match and a
        compatible semantic role.  It therefore recovers names such as
        ``bathrobe diffuse.jpg`` or ``succulent bump.jpg`` without guessing
        that an unrelated generic ``wood.jpg`` belongs to a shelf material.
        """

        requested_value = str(requested or "")
        cache_key = (
            self._cache_key,
            os.path.normcase(os.path.normpath(requested_value)),
            str(material_name or "").casefold(),
            _token(role),
        )
        if cache_key in _IMAGE_CONTEXTUAL_LOOKUP_CACHE:
            return _IMAGE_CONTEXTUAL_LOOKUP_CACHE[cache_key]

        if self._basename_index is None:
            self._basename_index = self._build_index()

        material_tokens = _image_name_tokens(material_name)
        requested_tokens = _image_name_tokens(requested)
        # Some V-Ray fallback material names include the unresolved bitmap
        # stem (``succulent 1_dcmap_...``).  Remove that provenance suffix
        # before comparing the actual material identity with packaged files.
        if (requested_tokens and len(material_tokens) > len(requested_tokens)
                and material_tokens[-len(requested_tokens):] == requested_tokens):
            material_tokens = material_tokens[:-len(requested_tokens)]
        if "dcmap" in material_tokens[1:]:
            material_tokens = material_tokens[:material_tokens.index("dcmap")]
        if not material_tokens:
            _IMAGE_CONTEXTUAL_LOOKUP_CACHE[cache_key] = None
            return None
        material_compact = "".join(material_tokens)
        if not material_compact or material_compact.startswith("material"):
            _IMAGE_CONTEXTUAL_LOOKUP_CACHE[cache_key] = None
            return None
        family_tokens = material_tokens[:-1] if material_tokens[-1].isdigit() else material_tokens
        family_compact = "".join(family_tokens)
        role_family = _image_role_family(role)
        role_words = _IMAGE_ROLE_WORDS.get(role_family, frozenset())

        matches: list[tuple[int, str]] = []
        for candidate_tokens, candidate_compact, path in self._contextual_candidates():
            exact_material = candidate_tokens == material_tokens
            material_match = (
                len(material_compact) >= 4 and material_compact in candidate_compact)
            family_match = (
                len(family_compact) >= 4 and family_compact in candidate_compact)
            role_match = bool(role_words.intersection(candidate_tokens))

            if role_family == "basecolor":
                if exact_material:
                    score = 200
                elif material_match and role_match:
                    score = 180
                else:
                    continue
            elif role_family:
                if not role_match or not (material_match or family_match):
                    continue
                score = 160 if material_match else 140
            else:
                # With no semantic information, only an exact material-name
                # image is sufficiently unambiguous.
                if not exact_material:
                    continue
                score = 120

            # Prefer the more specific material-number match when both a
            # family texture and a numbered texture satisfy the same role.
            if exact_material:
                score += 20
            matches.append((score, path))

        if not matches:
            _IMAGE_CONTEXTUAL_LOOKUP_CACHE[cache_key] = None
            return None
        matches.sort(key=lambda item: (-item[0], item[1].casefold()))
        best_score = matches[0][0]
        best_paths = {
            os.path.normcase(path): path
            for score, path in matches
            if score == best_score
        }
        if len(best_paths) != 1:
            _IMAGE_CONTEXTUAL_LOOKUP_CACHE[cache_key] = None
            return None
        result = next(iter(best_paths.values()))
        _IMAGE_CONTEXTUAL_LOOKUP_CACHE[cache_key] = result
        return result


def find_image_path(requested: os.PathLike[str] | str | None,
                    roots: Iterable[os.PathLike[str] | str] = (),
                    recursive: bool = True) -> Optional[str]:
    """Convenience wrapper for one-off image lookup."""

    return ImageLocator(roots, recursive=recursive).find(requested)


MISSING_BITMAP_TAG = "io_scene_max_missing_bitmap"
MISSING_BITMAP_PATH = "io_scene_max_missing_path"
MISSING_BITMAP_KEY = "io_scene_max_missing_key"
# A missing Image Texture must stay genuinely empty so users can relink it,
# but an empty Blender Image Texture evaluates to black.  These tags join a
# temporary fallback node to its empty source node.  Once an image is assigned
# through Max Asset, the fallback is replaced automatically.
MISSING_BITMAP_FALLBACK_SOURCE = "io_scene_max_missing_fallback_source"
MISSING_BITMAP_FALLBACK_MODE = "io_scene_max_missing_fallback_mode"
BITMAP_PATH = "io_scene_max_bitmap_path"
BITMAP_KEY = "io_scene_max_bitmap_key"
BITMAP_NON_COLOR = "io_scene_max_non_color"
BITMAP_COLOR_ROLE = "io_scene_max_color_role"
BITMAP_STATIC_GIF = "io_scene_max_static_gif"
BITMAP_ORIGINAL_LABEL = "io_scene_max_original_label"
BITMAP_SEMANTIC = "io_scene_max_bitmap_semantic"
BITMAP_MATERIAL_HINT = "io_scene_max_bitmap_material"
BITMAP_RESOLVED_PATH = "io_scene_max_resolved_path"
BITMAP_EXTENSION = "io_scene_max_bitmap_extension"
# Compatibility marker for images produced by pre-2.0.0 rollback builds.
# Those derived images must never be adopted as a raw role image on a later
# import: current imports always use Blender's normal texture filtering and a
# downstream Gamma node.
BITMAP_PREFILTERED_INPUT_GAMMA = "io_scene_max_prefiltered_input_gamma"


def _property_get(owner: Any, key: str, default: Any = None) -> Any:
    try:
        return owner.get(key, default)
    except (AttributeError, TypeError, RuntimeError):
        return default


def _property_set(owner: Any, key: str, value: Any) -> None:
    try:
        owner[key] = value
    except (AttributeError, KeyError, TypeError, RuntimeError, ValueError):
        pass


def _property_delete(owner: Any, key: str) -> None:
    try:
        del owner[key]
    except (AttributeError, KeyError, TypeError, RuntimeError):
        pass


def _role_image_cache_key(bpy_module: Any, canonical: str,
                          non_color: bool) -> tuple[int, str, bool]:
    return (id(bpy_module), canonical, bool(non_color))


def _valid_image_datablock(image: Any) -> bool:
    """Return false for a Blender RNA object removed since it was cached."""

    if image is None:
        return False
    try:
        # Accessing an RNA attribute is enough to raise ReferenceError after
        # ``bpy.data.images.remove``.  Plain test doubles intentionally work
        # here as well.
        getattr(image, "filepath", None)
        return True
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return False


def _prime_role_image_datablock_cache(bpy_module: Any) -> None:
    """Index importer-owned images once instead of once per requested map."""

    module_key = id(bpy_module)
    if module_key in _ROLE_IMAGE_DATABLOCK_CACHE_READY:
        return
    try:
        images = tuple(bpy_module.data.images)
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        images = ()
    for image in images:
        try:
            # Legacy generated input-gamma variants have the same source path
            # as their raw source.  Never reuse one: current imports apply the
            # authored gamma after Blender's normal image filtering.
            if bool(_property_get(image, BITMAP_PREFILTERED_INPUT_GAMMA, False)):
                continue
            source = os.path.normcase(str(
                _property_get(image, "io_scene_max_source_path", "") or ""))
            if not source:
                continue
            non_color = bool(_property_get(image, BITMAP_NON_COLOR, False))
            if _valid_image_datablock(image):
                _ROLE_IMAGE_DATABLOCK_CACHE[
                    _role_image_cache_key(bpy_module, source, non_color)] = image
        except (ReferenceError, RuntimeError, TypeError, ValueError):
            continue
    _ROLE_IMAGE_DATABLOCK_CACHE_READY.add(module_key)


def _load_role_image(bpy_module: Any, resolved: str, non_color: bool,
                      cache: Optional[MutableMapping[tuple[str, bool], Any]] = None) -> Any:
    """Load an importer-owned image datablock for one color-space role.

    Blender stores the color space on the image datablock.  Loading the same
    file independently for color and data use prevents a normal/roughness map
    from silently changing an albedo texture (or vice versa).
    """

    canonical = os.path.normcase(os.path.abspath(resolved))
    key = (canonical, bool(non_color))
    if cache is not None:
        cached = cache.get(key)
        if cached is not None:
            return cached

    datablock_key = _role_image_cache_key(bpy_module, canonical, non_color)
    cached_datablock = _ROLE_IMAGE_DATABLOCK_CACHE.get(datablock_key)
    if cached_datablock is not None:
        if _valid_image_datablock(cached_datablock):
            if cache is not None:
                cache[key] = cached_datablock
            return cached_datablock
        _ROLE_IMAGE_DATABLOCK_CACHE.pop(datablock_key, None)

    # This one scan also adopts importer-owned images from an earlier import
    # in the same Blender file.  Every subsequent distinct file goes straight
    # to ``images.load`` and is inserted below.
    _prime_role_image_datablock_cache(bpy_module)
    cached_datablock = _ROLE_IMAGE_DATABLOCK_CACHE.get(datablock_key)
    if cached_datablock is not None and _valid_image_datablock(cached_datablock):
        if cache is not None:
            cache[key] = cached_datablock
        return cached_datablock

    is_gif = os.path.splitext(canonical)[1].casefold() == ".gif"

    if is_gif:
        movie = bpy_module.data.images.load(resolved, check_existing=False)
        image = None
        try:
            width, height = (int(movie.size[0]), int(movie.size[1]))
            if width <= 0 or height <= 0:
                raise RuntimeError(
                    f"Blender could not decode the GIF first frame: {resolved}")
            # Generated pixels are packed by Blender as PNG data.  This keeps
            # the exact first-frame colours, works on every supported OS, and
            # remains valid after the extracted archive is deleted.
            pixels = list(movie.pixels)
            image = bpy_module.data.images.new(
                os.path.basename(resolved), width=width, height=height,
                alpha=True)
            try:
                image.colorspace_settings.name = (
                    "Non-Color" if non_color
                    else movie.colorspace_settings.name)
            except (AttributeError, TypeError, RuntimeError, ValueError):
                pass
            image.pixels[:] = pixels
            image.pack()
            _property_set(image, BITMAP_STATIC_GIF, True)
        except Exception:
            if image is not None:
                try:
                    bpy_module.data.images.remove(image)
                except (ReferenceError, RuntimeError, TypeError):
                    pass
            raise
        finally:
            try:
                bpy_module.data.images.remove(movie)
            except (ReferenceError, RuntimeError, TypeError):
                pass
    else:
        image = bpy_module.data.images.load(resolved, check_existing=False)
    _property_set(image, "io_scene_max_source_path", canonical)
    _property_set(image, BITMAP_NON_COLOR, bool(non_color))
    _property_set(
        image, BITMAP_COLOR_ROLE, "NON_COLOR" if non_color else "COLOR")
    try:
        image.colorspace_settings.name = "Non-Color" if non_color else "sRGB"
    except (AttributeError, TypeError, RuntimeError, ValueError):
        pass
    if cache is not None:
        cache[key] = image
    _ROLE_IMAGE_DATABLOCK_CACHE[datablock_key] = image
    return image


def _tag_missing_image_node(node: Any, requested: str, key: str,
                            non_color: bool, output_mode: str = "color",
                            resolved_hint: str = "", semantic: str = "",
                            material_hint: str = "") -> None:
    """Turn *node* into a recoverable, genuinely empty Image Texture node."""

    original_label = str(getattr(node, "label", "") or "")
    if original_label.endswith(" | Missing Source"):
        original_label = original_label[:-len(" | Missing Source")]
    if not _property_get(node, BITMAP_ORIGINAL_LABEL, ""):
        _property_set(node, BITMAP_ORIGINAL_LABEL, original_label)
    _property_set(node, MISSING_BITMAP_TAG, True)
    _property_set(node, MISSING_BITMAP_PATH, requested)
    _property_set(node, MISSING_BITMAP_KEY, key)
    _property_set(node, BITMAP_PATH, requested)
    _property_set(node, BITMAP_KEY, key)
    _property_set(node, BITMAP_NON_COLOR, bool(non_color))
    _property_set(
        node, BITMAP_COLOR_ROLE, "NON_COLOR" if non_color else "COLOR")
    _property_set(node, "io_scene_max_output_mode", str(output_mode or "color"))
    _property_set(node, BITMAP_SEMANTIC, str(semantic or ""))
    _property_set(node, BITMAP_MATERIAL_HINT, str(material_hint or ""))
    if resolved_hint:
        _property_set(node, "io_scene_max_missing_resolved_path", resolved_hint)
    try:
        node.image = None
    except (AttributeError, TypeError, RuntimeError):
        pass


_UNSET_IMAGE_ROLE = object()


def _image_node_non_color_role(node: Any) -> bool:
    """Preserve the data/color role when replacing any Image Texture image."""

    explicit = _property_get(node, BITMAP_NON_COLOR, _UNSET_IMAGE_ROLE)
    if explicit is not _UNSET_IMAGE_ROLE:
        return bool(explicit)
    role = str(_property_get(node, BITMAP_COLOR_ROLE, "") or "")
    role_token = "".join(character for character in role.casefold()
                         if character.isalnum())
    if role_token in {"noncolor", "raw", "data"}:
        return True
    if role_token in {"color", "srgb"}:
        return False

    current = getattr(node, "image", None)
    if current is None:
        return False
    explicit = _property_get(
        current, BITMAP_NON_COLOR, _UNSET_IMAGE_ROLE)
    if explicit is not _UNSET_IMAGE_ROLE:
        return bool(explicit)
    role = str(_property_get(current, BITMAP_COLOR_ROLE, "") or "")
    role_token = "".join(character for character in role.casefold()
                         if character.isalnum())
    if role_token in {"noncolor", "raw", "data"}:
        return True
    if role_token in {"color", "srgb"}:
        return False
    try:
        color_space = current.colorspace_settings
        if bool(getattr(color_space, "is_data", False)):
            return True
        name_token = "".join(
            character for character in str(color_space.name).casefold()
            if character.isalnum())
        return name_token in {"noncolor", "raw", "data"}
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        return False


def assign_recovered_image_node(
        node: Any, resolved: os.PathLike[str] | str, *,
        bpy_module: Any = None,
        cache: Optional[MutableMapping[tuple[str, bool], Any]] = None) -> Any:
    """Assign a recovered bitmap to an Image Texture node.

    The node's saved MAX request is retained for provenance, while temporary
    missing-source metadata is cleared when present.  A role-specific image
    datablock is used so replacing a bump/roughness image cannot change the
    colour space of the same file used as albedo elsewhere.
    """

    if bpy_module is None:
        try:
            import bpy as bpy_module  # type: ignore
        except ImportError as exc:  # pragma: no cover - Blender-only branch
            raise RuntimeError("Assigning a texture requires Blender's bpy module") from exc
    filepath = os.path.abspath(os.fspath(resolved))
    non_color = _image_node_non_color_role(node)
    image = _load_role_image(
        bpy_module, filepath, non_color, cache=cache)
    assigned = _complete_image_node_assignment(
        node, image, filepath, non_color)
    # Recovered images intentionally remain raw Image Texture sources.  The
    # existing tagged MAX Bitmap Input Gamma node stays downstream, retaining
    # Blender's ordinary filtering-then-gamma evaluation order.
    _property_delete(node, "io_scene_max_input_gamma_prefiltered")
    return assigned


def _complete_image_node_assignment(
        node: Any, image: Any, filepath: str, non_color: bool) -> Any:
    """Apply common metadata after assigning an external or packed image."""

    node.image = image
    _restore_missing_bitmap_fallbacks(node)
    extension = str(
        _property_get(node, BITMAP_EXTENSION, "REPEAT") or "REPEAT"
    ).upper()
    if extension not in {"REPEAT", "CLIP", "EXTEND", "MIRROR"}:
        extension = "REPEAT"
    try:
        node.extension = extension
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
    _property_set(node, BITMAP_NON_COLOR, bool(non_color))
    _property_set(
        node, BITMAP_COLOR_ROLE,
        "NON_COLOR" if non_color else "COLOR")

    original_label = str(
        _property_get(node, BITMAP_ORIGINAL_LABEL, "") or "")
    if original_label:
        try:
            node.label = original_label
        except (AttributeError, TypeError, RuntimeError):
            pass
    _property_set(node, MISSING_BITMAP_TAG, False)
    _property_set(node, BITMAP_RESOLVED_PATH, filepath)
    if not _property_get(node, BITMAP_PATH, ""):
        _property_set(node, BITMAP_PATH, filepath)
    if not _property_get(node, BITMAP_KEY, ""):
        _property_set(node, BITMAP_KEY, filepath)
    for property_name in (
            MISSING_BITMAP_PATH, MISSING_BITMAP_KEY,
            BITMAP_ORIGINAL_LABEL, "io_scene_max_missing_resolved_path"):
        _property_delete(node, property_name)
    return image


def _node_output(node: Any, names: Sequence[str], index: int = 0) -> Any:
    """Look up a node output without requiring a graph-builder instance."""

    outputs = getattr(node, "outputs", None)
    if outputs is None:
        return None
    for name in names:
        try:
            socket = outputs.get(name)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            socket = None
        if socket is not None:
            return socket
    try:
        return outputs[index]
    except (IndexError, KeyError, ReferenceError, RuntimeError, TypeError):
        return None


def _restore_missing_bitmap_fallbacks(node: Any) -> None:
    """Reconnect fallback proxy links after a missing bitmap is supplied.

    The proxy is deliberately a regular RGB/Value node rather than a fake
    image: it preserves the original MAX material colour while the source is
    unavailable.  Replacing only its outgoing links means all intermediate
    Color Correction, Output and Bump nodes remain exactly as imported.
    """

    tree = getattr(node, "id_data", None)
    nodes = getattr(tree, "nodes", None)
    links = getattr(tree, "links", None)
    source_name = str(getattr(node, "name", "") or "")
    if not source_name or nodes is None or links is None:
        return

    for fallback in tuple(nodes):
        if str(_property_get(
                fallback, MISSING_BITMAP_FALLBACK_SOURCE, "") or "") != source_name:
            continue
        mode = str(_property_get(
            fallback, MISSING_BITMAP_FALLBACK_MODE, "color") or "color").casefold()
        replacement = _node_output(
            node, ("Alpha",), 1) if mode == "alpha" else _node_output(
                node, ("Color",), 0)
        if replacement is None:
            continue
        for output in tuple(getattr(fallback, "outputs", ())):
            for link in tuple(getattr(output, "links", ())):
                try:
                    links.new(replacement, link.to_socket)
                except (AttributeError, ReferenceError, RuntimeError, TypeError,
                        ValueError):
                    continue
                # Shader inputs are single-link by default.  ``links.new``
                # replaces the fallback link atomically; asking Blender to
                # remove the stale RNA link afterwards can instead remove the
                # freshly created replacement on newer Blender versions.
        try:
            nodes.remove(fallback)
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass


def assign_existing_image_node(node: Any, source_image: Any) -> Any:
    """Assign an existing, possibly packed, image using the node's role.

    A copy is made only when the source datablock has the opposite color/data
    role.  This retains packed bytes while preventing a roughness or normal
    target from changing the color space of a catalog image used elsewhere.
    """

    if source_image is None:
        raise ValueError("No image was supplied")
    non_color = _image_node_non_color_role(node)
    source_non_color = bool(_property_get(
        source_image, BITMAP_NON_COLOR, False))
    image = source_image
    if source_non_color != bool(non_color):
        try:
            image = source_image.copy()
        except (AttributeError, ReferenceError, RuntimeError) as exc:
            raise RuntimeError("Could not copy the packed image") from exc
    _property_set(image, BITMAP_NON_COLOR, bool(non_color))
    _property_set(
        image, BITMAP_COLOR_ROLE,
        "NON_COLOR" if non_color else "COLOR")
    try:
        image.colorspace_settings.name = (
            "Non-Color" if non_color else "sRGB")
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
    filepath = str(_property_get(
        source_image, "io_scene_max_source_path", "") or "")
    if not filepath:
        try:
            filepath = str(source_image.filepath or "")
        except (AttributeError, ReferenceError, RuntimeError):
            filepath = ""
    assigned = _complete_image_node_assignment(
        node, image, filepath, non_color)
    _property_delete(node, "io_scene_max_input_gamma_prefiltered")
    return assigned


@dataclass
class MissingTextureRelinkReport:
    """Summary returned by :func:`relink_missing_textures`."""

    directory: str
    image_nodes_scanned: int = 0
    missing_nodes: int = 0
    relinked: int = 0
    unresolved: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.missing_nodes > 0 and self.unresolved == 0 and not self.errors


def _iter_shader_node_trees(bpy_module: Any) -> Iterable[Any]:
    """Yield each available shader/compositor node tree once."""

    seen: set[int] = set()
    data = getattr(bpy_module, "data", None)
    if data is None:
        return
    for collection_name in ("materials", "worlds", "node_groups", "scenes"):
        collection = getattr(data, collection_name, ())
        for datablock in collection:
            tree = getattr(datablock, "node_tree", None)
            if tree is None or id(tree) in seen:
                continue
            seen.add(id(tree))
            yield tree


def relink_missing_textures(directory: os.PathLike[str] | str,
                            recursive: bool = True,
                            bpy_module: Any = None) -> MissingTextureRelinkReport:
    """Resolve missing MAX bitmap nodes against *directory*.

    Newly imported missing bitmaps are identified by node metadata and keep
    ``node.image`` unset.  Placeholders produced by earlier add-on versions are
    also recognised through metadata on their 1x1 image datablock and are
    converted to empty nodes when the source still cannot be found.
    """

    if bpy_module is None:
        try:
            import bpy as bpy_module  # type: ignore
        except ImportError as exc:  # pragma: no cover - Blender-only branch
            raise RuntimeError("Texture relinking requires Blender's bpy module") from exc

    root = os.path.abspath(os.fspath(directory))
    report = MissingTextureRelinkReport(directory=root)
    clear_image_locator_cache()
    locator = ImageLocator((root,), recursive=recursive)
    image_cache: dict[tuple[str, bool], Any] = {}

    for tree in _iter_shader_node_trees(bpy_module):
        for node in getattr(tree, "nodes", ()):
            if getattr(node, "bl_idname", "") != "ShaderNodeTexImage":
                continue
            report.image_nodes_scanned += 1
            legacy_image = getattr(node, "image", None)
            tagged_node = bool(_property_get(node, MISSING_BITMAP_TAG, False))
            tagged_image = bool(
                legacy_image is not None and
                _property_get(legacy_image, MISSING_BITMAP_TAG, False))
            if not tagged_node and not tagged_image:
                continue
            report.missing_nodes += 1

            requested = str(
                _property_get(node, MISSING_BITMAP_PATH, "") or
                _property_get(node, BITMAP_PATH, "") or
                _property_get(legacy_image, MISSING_BITMAP_PATH, "") or
                _property_get(legacy_image, MISSING_BITMAP_KEY, "") or "")
            key = str(
                _property_get(node, MISSING_BITMAP_KEY, "") or
                _property_get(node, BITMAP_KEY, "") or
                _property_get(legacy_image, MISSING_BITMAP_KEY, "") or
                requested)
            non_color = bool(
                _property_get(
                    node, BITMAP_NON_COLOR,
                    _property_get(legacy_image, BITMAP_NON_COLOR, False)))
            semantic = str(_property_get(node, BITMAP_SEMANTIC, "") or "")
            material_hint = str(
                _property_get(node, BITMAP_MATERIAL_HINT, "") or "")

            # A user may have manually selected a real image on a node that
            # was previously tagged as missing.  Keep that datablock exactly
            # as-is and only clear the importer's stale recovery metadata.
            # Image-level missing metadata identifies placeholders created by
            # older add-on versions, so those still enter the relink path.
            if legacy_image is not None and not tagged_image:
                original_label = str(
                    _property_get(node, BITMAP_ORIGINAL_LABEL, "") or "")
                if original_label:
                    try:
                        node.label = original_label
                    except (AttributeError, TypeError, RuntimeError):
                        pass
                _property_set(node, MISSING_BITMAP_TAG, False)
                for property_name in (
                        MISSING_BITMAP_PATH, MISSING_BITMAP_KEY,
                        BITMAP_ORIGINAL_LABEL,
                        "io_scene_max_missing_resolved_path"):
                    _property_delete(node, property_name)
                report.relinked += 1
                continue

            # Migrate legacy image-level metadata before detaching its 1x1
            # placeholder.  This keeps a later relink attempt possible.
            _tag_missing_image_node(
                node, requested, key, non_color,
                str(_property_get(node, "io_scene_max_output_mode", "color")),
                semantic=semantic, material_hint=material_hint)
            resolved = locator.find(requested or key)
            if not resolved:
                resolved = locator.find_contextual(
                    requested or key, material_hint, semantic)
            if not resolved:
                report.unresolved += 1
                continue
            try:
                assign_recovered_image_node(
                    node, resolved, bpy_module=bpy_module,
                    cache=image_cache)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                report.unresolved += 1
                report.errors.append(f"{requested or key}: {exc}")
                continue

            _property_set(node, BITMAP_PATH, requested)
            _property_set(node, BITMAP_KEY, key)
            report.relinked += 1

    return report


@dataclass
class BuildResult:
    """A generated Blender socket plus the node that owns it."""

    socket: Any
    node: Any
    semantic: str = "color"


class MaterialGraphBuilder:
    """Translate normalized IR dictionaries to Blender Shader Editor nodes."""

    def __init__(self, material: Any, search_roots: Iterable[os.PathLike[str] | str] = (),
                 recursive_image_search: bool = True, clear: bool = False,
                 bpy_module: Any = None, environment_mode: bool = False,
                 image_overrides: Optional[Mapping[str, Any]] = None,
                 preserve_original_gamma_2_2: bool = False):
        if bpy_module is None:
            try:
                import bpy as bpy_module  # type: ignore
            except ImportError as exc:  # pragma: no cover - Blender-only branch
                raise RuntimeError("MaterialGraphBuilder requires Blender's bpy module") from exc
        self.bpy = bpy_module
        self.material = material
        self.material.use_nodes = True
        self.tree = material.node_tree
        self.nodes = self.tree.nodes
        self.links = self.tree.links
        self.images = ImageLocator(search_roots, recursive=recursive_image_search)
        # World environments use the same renderer-neutral texture graph as
        # materials, but their bitmap source must be an Environment Texture and
        # their coordinates are directions rather than mesh UVs.
        self.environment_mode = bool(environment_mode)
        # An explicit MAX Bitmap Input Gamma of 2.2 is optional in Blender.
        # Disabled means the colour image follows Blender's ordinary sRGB
        # decoding; enabled retains MAX's exact encoded-channel correction.
        # Other authored gamma overrides remain losslessly preserved.
        self.preserve_original_gamma_2_2 = bool(
            preserve_original_gamma_2_2)
        self.image_overrides: dict[str, Any] = {}
        for requested, image in (image_overrides or {}).items():
            value = str(requested or "")
            if not value or image is None:
                continue
            self.image_overrides[value] = image
            self.image_overrides[os.path.normcase(os.path.normpath(value))] = image
        if clear:
            self.nodes.clear()
        # Blender stores the color space on the Image datablock, not on an
        # individual Image Texture node.  A single file used for both albedo
        # and data therefore needs two independent datablocks.  The cache key
        # deliberately includes the effective data/color role.
        self.image_cache: dict[tuple[str, bool], Any] = {}
        self.memo: dict[Any, BuildResult] = {}
        # _key() uses object identity for anonymous IR dictionaries. Retain
        # every build root for this builder's lifetime so Python cannot reuse
        # a collected dictionary's id and return an unrelated cached node.
        self.graph_roots: list[Any] = []
        self.visiting: set[Any] = set()
        self.warnings: list[str] = []
        self.created_nodes: list[Any] = []
        # Track which source-map build created a Blender node.  This lets us
        # remove descriptive implementation labels only from that map's own
        # helper nodes without erasing labels from nested source maps.
        self._build_owner_stack: list[Any] = []
        self._node_owners: dict[int, Any] = {}
        # Keep the direct children for each MAX source map.  Looking them up
        # directly avoids walking every descendant node each time a nested map
        # receives its final source-name label.
        self._nodes_by_owner: dict[Any, list[Any]] = {}
        self.coordinate_cache: dict[str, Any] = {}
        self.mapping_cache: dict[str, tuple[Any, Any]] = {}
        # Texture wrappers such as Corona/V-Ray Triplanar and UVW
        # Randomizer alter the coordinates of every nested bitmap.  Keeping
        # this as a stack makes nested wrappers composable and prevents a
        # shared bitmap used outside the wrapper from reusing the wrong node.
        self.coordinate_overrides: list[dict[str, Any]] = []
        # A material can contain thousands of serialized map records.  Keep
        # the handler table for this builder instead of allocating it again for
        # every recursive ``_build`` call.
        self._handlers = {
            "value": lambda value: self._value(
                _first(value, ("value", "amount", "factor"), 0.0),
                str(value.get("name", "Value"))),
            "image": self._image,
            "color": lambda value: self._constant_color(
                _first(value, ("value", "color", "rgba", "rgb"))),
            "blackbody": self._blackbody,
            "color_map": self._color_map,
            "vray_color": self._vray_color,
            "vray_comp": self._vray_comp,
            "color_correct": self._color_correct,
            "normal": self._normal,
            "mask": self._mask,
            "rgb_tint": self._rgb_tint,
            "checker": self._checker,
            "mix": self._mix,
            "multi_map": self._multi_map,
            "vertex_color": self._vertex_color,
            "composite": self._composite,
            "falloff": self._falloff,
            "gradient": self._gradient,
            "tiles": self._tiles,
            "cellular": self._cellular,
            "noise": self._noise,
            "output": self._output_map,
            "ao": self._ao,
            "renderer_ao": self._renderer_ao,
            "triplanar": self._triplanar,
            "uvw_randomizer": self._uvw_randomizer,
            "wire": self._wire,
            "unknown": self._unknown,
        }
        # Builders can be created more than once for the same material (for
        # example, layered-material masks). Reuse tagged mapping nodes already
        # present in the node tree as well as nodes made by this instance.
        for existing in self.nodes:
            coordinate_key = existing.get("io_scene_max_coordinate_key")
            if coordinate_key and existing.bl_idname == "ShaderNodeTexCoord":
                self.coordinate_cache["SHARED"] = existing
            mapping_key = existing.get("io_scene_max_mapping_key")
            if mapping_key and existing.bl_idname == "ShaderNodeMapping":
                self.mapping_cache[str(mapping_key)] = (
                    existing,
                    self._output(existing, ("Vector",), 0),
                )

    def _image_override(self, requested: str) -> Any:
        """Return a staged image even after its archive file was deleted."""

        if not requested:
            return None
        return (
            self.image_overrides.get(requested) or
            self.image_overrides.get(
                os.path.normcase(os.path.normpath(requested))))

    def _key(self, ir: Any) -> Any:
        base = None
        if isinstance(ir, Mapping) and ir.get("id") is not None:
            try:
                hash(ir["id"])
                base = ("id", ir["id"])
            except TypeError:
                pass
        if base is None:
            base = ("object", id(ir))
        if self.coordinate_overrides:
            context = tuple(
                str(item.get("key", index))
                for index, item in enumerate(self.coordinate_overrides))
            return base + ("coordinates", context)
        return base

    def _new(self, node_type: str, label: str = "") -> Any:
        node = self.nodes.new(node_type)
        if label:
            node.label = label
            try:
                node["io_scene_max_operation"] = label
            except (AttributeError, ReferenceError, TypeError):
                pass
        if self._build_owner_stack:
            owner = self._build_owner_stack[-1]
            self._node_owners[id(node)] = owner
            self._nodes_by_owner.setdefault(owner, []).append(node)
        self.created_nodes.append(node)
        return node

    def _apply_source_node_name(
            self, ir: Mapping[str, Any], kind: str, key: Any,
            created_from: int, result: BuildResult) -> None:
        """Expose only the MAX map type on this source map's own nodes."""

        # ``created_from`` remains an argument for compatibility with callers,
        # but ownership is now indexed at node creation.  In a deeply nested
        # Composite/Falloff graph this turns label cleanup from quadratic work
        # into proportional work.
        del created_from
        owned = self._nodes_by_owner.get(key, ())
        for node in owned:
            # Keep a genuinely empty Image Texture clearly identifiable in
            # the Shader Editor.  It is a user-actionable relink target, not
            # an implementation helper whose label should be hidden.
            if bool(_property_get(node, MISSING_BITMAP_TAG, False)):
                continue
            try:
                node.label = ""
            except (AttributeError, ReferenceError, TypeError):
                pass
        if result.node not in owned:
            # Pass-through wrappers must not rename a nested source node.
            return
        label = max_node_type_name(ir, kind)
        if (kind == "image" and bool(_first(ir, (
                "input_gamma_override", "gamma_override",
                "custom_gamma_override"), False))):
            gamma = ir.get("gamma", -1.0)
            try:
                gamma = float(gamma)
            except (TypeError, ValueError, OverflowError):
                gamma = -1.0
            if math.isfinite(gamma) and gamma > 0.0:
                source_name = str(ir.get("name", "") or "").strip()
                if _token(source_name) in {"", "bitmap", "bitmaptexture"}:
                    source_name = label or "Bitmap"
                label = "%s · Input Gamma %.3g" % (
                    source_name, gamma)
                for node in owned:
                    if node is result.node or node.bl_idname != "ShaderNodeTexImage":
                        continue
                    try:
                        node.label = label
                    except (AttributeError, ReferenceError, TypeError):
                        pass
                _property_set(
                    result.node, "io_scene_max_input_gamma_override", True)
                _property_set(
                    result.node, "io_scene_max_input_gamma", gamma)
                _property_set(
                    result.node, "io_scene_max_source_name", source_name)
        if label:
            try:
                result.node.label = label
            except (AttributeError, ReferenceError, TypeError):
                pass

    @staticmethod
    def _socket(collection: Any, names: Sequence[str], index: Optional[int] = None) -> Any:
        for name in names:
            try:
                socket = collection.get(name)
            except AttributeError:
                socket = None
            if socket is not None:
                return socket
        if index is not None:
            try:
                return collection[index]
            except (IndexError, KeyError, TypeError):
                return None
        return None

    def _set(self, node: Any, names: Sequence[str], value: Any, index: Optional[int] = None) -> Any:
        socket = self._socket(node.inputs, names, index)
        if socket is not None:
            try:
                socket.default_value = value
            except (AttributeError, TypeError, ValueError):
                pass
        return socket

    def _link(self, output: Any, input_socket: Any) -> None:
        if output is not None and input_socket is not None:
            self.links.new(output, input_socket)

    def _output(self, node: Any, names: Sequence[str], index: int = 0) -> Any:
        return self._socket(node.outputs, names, index)

    def _coordinate_source(
            self, preferred: str = "UV", *,
            allow_override: bool = True,
            uv_channel: int = 1) -> tuple[Any, str, Mapping[str, Any]]:
        """Return the active wrapper vector or the shared Texture Coordinate."""

        if allow_override and self.coordinate_overrides:
            override = self.coordinate_overrides[-1]
            return (
                override.get("vector"),
                str(override.get("key", "OVERRIDE")),
                override,
            )
        token = _token(preferred)
        try:
            channel = max(1, int(uv_channel))
        except (TypeError, ValueError, OverflowError):
            channel = 1
        # Texture Coordinate > UV correctly represents MAX map channel 1.
        # Blender has no Texture Coordinate output for a second UV layer, so
        # an explicitly authored MAX channel must use the named UV layer.  Do
        # this only for channel > 1; ordinary bitmaps retain the shared native
        # Texture Coordinate node requested by the user.
        if token == "uv" and channel > 1:
            coordinate_key = "UV:%d" % channel
            uv_map = self.coordinate_cache.get(coordinate_key)
            if uv_map is None:
                uv_map = self._new(
                    "ShaderNodeUVMap", "MAX Map Channel %d" % channel)
                uv_map.uv_map = "UVMap_%d" % channel
                uv_map["io_scene_max_coordinate_key"] = coordinate_key
                uv_map["io_scene_max_map_channel"] = channel
                self.coordinate_cache[coordinate_key] = uv_map
            return (
                self._output(uv_map, ("UV",), 0),
                coordinate_key,
                {},
            )

        coordinates = self.coordinate_cache.get("SHARED")
        if coordinates is None:
            coordinates = self._new(
                "ShaderNodeTexCoord", "MAX Texture Coordinates")
            coordinates["io_scene_max_coordinate_key"] = "SHARED"
            self.coordinate_cache["SHARED"] = coordinates
        if token in {"object", "generated", "normal", "camera", "window"}:
            socket_name = token.title()
            socket_index = {
                "generated": 0, "normal": 1, "uv": 2, "object": 3,
                "camera": 4, "window": 5,
            }.get(token, 2)
        else:
            socket_name = "UV"
            socket_index = 2
        return (
            self._output(coordinates, (socket_name,), socket_index),
            socket_name.upper(),
            {},
        )

    def _value(self, value: Any, label: str = "Value") -> BuildResult:
        node = self._new("ShaderNodeValue", label)
        socket = self._output(node, ("Value",), 0)
        try:
            socket.default_value = float(value)
        except (TypeError, ValueError, AttributeError):
            socket.default_value = 0.0
        return BuildResult(socket, node, "value")

    def _constant_color(self, value: Any, label: str = "Color") -> BuildResult:
        node = self._new("ShaderNodeRGB", label)
        socket = self._output(node, ("Color",), 0)
        socket.default_value = normalize_color(value)
        return BuildResult(socket, node, "color")

    def _blackbody(self, ir: Mapping[str, Any]) -> BuildResult:
        """Keep CoronaColor temperature editable as a native Blackbody node."""

        role = _token(_first(ir, ("role", "semantic", "usage"), "color"))
        alpha = clamp(ir.get("alpha", 1.0), 0.0, 1.0, 1.0)
        if role in {"alpha", "opacity"}:
            return self._value(alpha, "CoronaColor Alpha")

        temperature = clamp(
            ir.get("temperature", 6500.0), 800.0, 40000.0, 6500.0)
        multiplier = clamp(
            ir.get("multiplier", 1.0), -1.0e9, 1.0e9, 1.0)
        blackbody = self._new(
            "ShaderNodeBlackbody", "CoronaColor Temperature")
        self._set(blackbody, ("Temperature",), temperature, 0)
        current = self._output(blackbody, ("Color",), 0)
        final_node = blackbody
        if abs(multiplier - 1.0) > 1.0e-8:
            scale = self._new(
                "ShaderNodeVectorMath", "CoronaColor Multiplier")
            scale.operation = "SCALE"
            self._link(current, self._socket(scale.inputs, ("Vector",), 0))
            self._set(scale, ("Scale",), multiplier, 3)
            current = self._output(scale, ("Vector",), 0)
            final_node = scale
        for key, value in (
                ("io_scene_max_corona_temperature", temperature),
                ("io_scene_max_corona_color_multiplier", multiplier),
                ("io_scene_max_corona_color_alpha", alpha)):
            _property_set(final_node, key, value)

        if role in {
                "data", "roughness", "roughnessgloss", "glossiness",
                "metallic", "metalness", "height", "bump", "displacement",
                "mask", "factor", "amount", "weight", "transmission",
                "transmissionweight", "coatweight", "anisotropy"}:
            rgb_to_bw = self._new(
                "ShaderNodeRGBToBW", "CoronaColor Temperature Intensity")
            self._link(current, self._socket(rgb_to_bw.inputs, ("Color",), 0))
            return BuildResult(
                self._output(rgb_to_bw, ("Val", "Value"), 0),
                rgb_to_bw,
                "value",
            )
        return BuildResult(current, final_node, "color")

    def _color_map(self, ir: Mapping[str, Any]) -> BuildResult:
        """Rebuild the native 3ds Max ColorMap in its saved operation order."""

        solid = normalize_color(_first(
            ir, ("solid_color", "value", "color", "rgba", "rgb")))
        source = self._child(
            ir, ("input", "map", "source", "texture"), solid)
        gamma_value = clamp(
            ir.get("gamma", 1.0), 1.0e-6, 1.0e6, 1.0)
        gain = clamp(ir.get("gain", 1.0), 1.0e-6, 1.0e6, 1.0)
        reverse = bool(ir.get("reverse_gamma", False))

        current = source.socket
        final_node = source.node
        if reverse:
            gamma = self._new("ShaderNodeGamma", "ColorMap Reverse Gamma")
            self._link(current, self._socket(gamma.inputs, ("Color",), 0))
            self._set(gamma, ("Gamma",), gamma_value, 1)
            current = self._output(gamma, ("Color",), 0)
            final_node = gamma

            scale = self._new("ShaderNodeVectorMath", "ColorMap Divide Gain")
            scale.operation = "SCALE"
            self._link(current, self._socket(scale.inputs, ("Vector",), 0))
            self._set(scale, ("Scale",), 1.0 / gain, 3)
            current = self._output(scale, ("Vector",), 0)
            final_node = scale
        else:
            scale = self._new("ShaderNodeVectorMath", "ColorMap Gain")
            scale.operation = "SCALE"
            self._link(current, self._socket(scale.inputs, ("Vector",), 0))
            self._set(scale, ("Scale",), gain, 3)
            current = self._output(scale, ("Vector",), 0)
            final_node = scale

            gamma = self._new("ShaderNodeGamma", "ColorMap Gamma")
            self._link(current, self._socket(gamma.inputs, ("Color",), 0))
            self._set(gamma, ("Gamma",), 1.0 / gamma_value, 1)
            current = self._output(gamma, ("Color",), 0)
            final_node = gamma

        lower = self._new("ShaderNodeVectorMath", "ColorMap Clamp Minimum")
        lower.operation = "MAXIMUM"
        self._link(current, self._socket(lower.inputs, ("Vector",), 0))
        self._set(lower, (), (0.0, 0.0, 0.0), 1)
        upper = self._new("ShaderNodeVectorMath", "ColorMap Clamp Maximum")
        upper.operation = "MINIMUM"
        self._link(self._output(lower, ("Vector",), 0),
                   self._socket(upper.inputs, ("Vector",), 0))
        self._set(upper, (), (1.0, 1.0, 1.0), 1)
        current = self._output(upper, ("Vector",), 0)
        final_node = upper
        for key, value in (
                ("io_scene_max_colormap_gamma", gamma_value),
                ("io_scene_max_colormap_gain", gain),
                ("io_scene_max_colormap_reverse_gamma", reverse),
                ("io_scene_max_colormap_map_enabled",
                 bool(ir.get("map_enabled", False)))):
            _property_set(final_node, key, value)

        role = _token(_first(ir, ("role", "semantic", "usage"), "color"))
        if role not in {"", "color", "basecolor", "emission", "specularcolor"}:
            rgb_to_bw = self._new(
                "ShaderNodeRGBToBW", "ColorMap RGB Intensity")
            self._link(current, self._socket(rgb_to_bw.inputs, ("Color",), 0))
            return BuildResult(
                self._output(rgb_to_bw, ("Val", "Value"), 0),
                rgb_to_bw,
                "value",
            )
        return BuildResult(current, final_node, "color")

    def _vray_color(self, ir: Mapping[str, Any]) -> BuildResult:
        """Build VRayColor without clipping HDR RGB multipliers."""

        rgba = normalize_linear_rgba(
            _first(ir, ("value", "color", "rgba", "rgb")))
        role = _token(_first(ir, ("role", "semantic", "usage"), "color"))
        if role in {"alpha", "opacity", "mask", "factor", "amount"}:
            return self._value(rgba[3], "VRayColor Alpha")

        multiplier = clamp(
            ir.get("rgb_multiplier", 1.0), -1.0e9, 1.0e9, 1.0)
        needs_unbounded_rgb = any(
            component < 0.0 or component > 1.0 for component in rgba[:3])
        if needs_unbounded_rgb or abs(multiplier - 1.0) > 1.0e-8:
            label = (
                "VRayColor RGB Multiplier"
                if abs(multiplier - 1.0) > 1.0e-8
                else "VRayColor Linear HDR RGB")
            scale = self._new("ShaderNodeVectorMath", label)
            scale.operation = "SCALE"
            # ShaderNodeRGB clamps its color socket to display-color bounds.
            # An unlinked vector input retains scene-linear HDR/negative RGB.
            self._set(scale, ("Vector",), rgba[:3], 0)
            self._set(scale, ("Scale",), multiplier, 3)
            result = BuildResult(
                self._output(scale, ("Vector",), 0), scale, "color")
        else:
            result = self._constant_color(rgba, "VRayColor Linear RGB")

        if role in {
                "data", "roughness", "roughnessgloss", "glossiness",
                "metallic", "metalness", "height", "bump", "displacement",
                "weight", "transmission", "transmissionweight",
                "coatweight", "anisotropy"}:
            rgb_to_bw = self._new("ShaderNodeRGBToBW", "VRayColor RGB Intensity")
            self._link(result.socket, self._socket(rgb_to_bw.inputs, ("Color",), 0))
            return BuildResult(
                self._output(rgb_to_bw, ("Val", "Value"), 0),
                rgb_to_bw,
                "value",
            )
        return result

    def _vray_comp(self, ir: Mapping[str, Any]) -> BuildResult:
        """Rebuild V-Ray TexCompMax/VRayCompTex without dropping Source B.

        Operators 0..6 are direct arithmetic operations.  Operators 9 and 10
        are V-Ray's straight and premultiplied Source-B alpha formulas.  Color
        Shift/Tint (7/8) have no exact native Blender equivalent and use the
        closest editable MixRGB operation while retaining a warning.
        """

        first = self._child(
            ir, ("a", "color1", "map1", "background"),
            (0.0, 0.0, 0.0, 0.0))
        second = self._child(
            ir, ("b", "color2", "map2", "foreground"),
            (0.0, 0.0, 0.0, 0.0))
        try:
            operator = int(ir.get("operator", 0))
        except (TypeError, ValueError, OverflowError):
            operator = 0
        operator = max(0, min(10, operator))
        amount = clamp(ir.get("mix_amount", 1.0), 0.0, 1.0, 1.0)
        role = _token(_first(ir, ("role", "semantic", "usage"), "color"))
        scalar_roles = {
            "alpha", "opacity", "mask", "factor", "amount", "data",
            "roughness", "roughnessgloss", "glossiness", "metallic",
            "metalness", "height", "bump", "displacement", "weight",
            "transmission", "transmissionweight", "coatweight",
            "anisotropy",
        }
        scalar = role in scalar_roles or (
            first.semantic == "value" and second.semantic == "value")

        if operator in {9, 10}:
            alpha = self._child(ir, ("b_alpha",), 1.0)
            if scalar:
                inverse = self._new(
                    "ShaderNodeMath", "VRayCompTex: One Minus B Alpha")
                inverse.operation = "SUBTRACT"
                self._set(inverse, (), 1.0, 0)
                self._link(alpha.socket, self._socket(
                    inverse.inputs, (), 1))
                first_term = self._new(
                    "ShaderNodeMath", "VRayCompTex: A by Inverse Alpha")
                first_term.operation = "MULTIPLY"
                self._link(first.socket, self._socket(
                    first_term.inputs, (), 0))
                self._link(self._output(inverse, ("Value",), 0), self._socket(
                    first_term.inputs, (), 1))
                if operator == 9:
                    second_term = self._new(
                        "ShaderNodeMath", "VRayCompTex: B by Alpha")
                    second_term.operation = "MULTIPLY"
                    self._link(second.socket, self._socket(
                        second_term.inputs, (), 0))
                    self._link(alpha.socket, self._socket(
                        second_term.inputs, (), 1))
                    second_socket = self._output(
                        second_term, ("Value",), 0)
                else:
                    second_socket = second.socket
                operation_node = self._new(
                    "ShaderNodeMath", "VRayCompTex: Alpha Composite")
                operation_node.operation = "ADD"
                self._link(self._output(first_term, ("Value",), 0), self._socket(
                    operation_node.inputs, (), 0))
                self._link(second_socket, self._socket(
                    operation_node.inputs, (), 1))
                operation = BuildResult(
                    self._output(operation_node, ("Value",), 0),
                    operation_node, "value")
            elif operator == 9:
                operation_node = self._new(
                    "ShaderNodeMixRGB", "VRayCompTex: Alpha Blend Straight")
                operation_node.blend_type = "MIX"
                self._link(alpha.socket, self._socket(
                    operation_node.inputs, ("Fac", "Factor"), 0))
                self._link(first.socket, self._socket(
                    operation_node.inputs, ("Color1", "A"), 1))
                self._link(second.socket, self._socket(
                    operation_node.inputs, ("Color2", "B"), 2))
                operation = BuildResult(
                    self._output(operation_node, ("Color", "Result"), 0),
                    operation_node, "color")
            else:
                inverse = self._new(
                    "ShaderNodeMath", "VRayCompTex: One Minus B Alpha")
                inverse.operation = "SUBTRACT"
                self._set(inverse, (), 1.0, 0)
                self._link(alpha.socket, self._socket(
                    inverse.inputs, (), 1))
                first_term = self._new(
                    "ShaderNodeVectorMath",
                    "VRayCompTex: A by Inverse Alpha")
                first_term.operation = "SCALE"
                self._link(first.socket, self._socket(
                    first_term.inputs, ("Vector",), 0))
                self._link(self._output(inverse, ("Value",), 0), self._socket(
                    first_term.inputs, ("Scale",), 3))
                operation_node = self._new(
                    "ShaderNodeVectorMath",
                    "VRayCompTex: Alpha Blend Premultiplied")
                operation_node.operation = "ADD"
                self._link(self._output(first_term, ("Vector",), 0), self._socket(
                    operation_node.inputs, (), 0))
                self._link(second.socket, self._socket(
                    operation_node.inputs, (), 1))
                operation = BuildResult(
                    self._output(operation_node, ("Vector",), 0),
                    operation_node, "color")
        elif operator in {7, 8} and not scalar:
            operation_node = self._new(
                "ShaderNodeMixRGB", "VRayCompTex: Color Operation")
            operation_node.blend_type = "HUE" if operator == 7 else "COLOR"
            self._set(operation_node, ("Fac", "Factor"), 1.0, 0)
            self._link(first.socket, self._socket(
                operation_node.inputs, ("Color1", "A"), 1))
            self._link(second.socket, self._socket(
                operation_node.inputs, ("Color2", "B"), 2))
            operation = BuildResult(
                self._output(operation_node, ("Color", "Result"), 0),
                operation_node, "color")
            self.warnings.append(
                "VRayCompTex Color Shift/Tint uses the closest Blender "
                "Hue/Color operation")
        else:
            math_operations = {
                0: "ADD", 1: "SUBTRACT", 2: "SUBTRACT",
                3: "MULTIPLY", 4: "DIVIDE",
                5: "MINIMUM", 6: "MAXIMUM",
            }
            operation_name = math_operations.get(operator, "ADD")
            node_type = "ShaderNodeMath" if scalar else "ShaderNodeVectorMath"
            operation_node = self._new(
                node_type, "VRayCompTex: Arithmetic")
            operation_node.operation = operation_name
            input_names = ("Value",) if scalar else ("Vector",)
            self._link(first.socket, self._socket(
                operation_node.inputs, (), 0))
            self._link(second.socket, self._socket(
                operation_node.inputs, (), 1))
            operation_socket = self._output(
                operation_node, input_names, 0)
            if operator == 2:
                absolute = self._new(
                    node_type, "VRayCompTex: Difference")
                absolute.operation = "ABSOLUTE"
                self._link(operation_socket, self._socket(
                    absolute.inputs, input_names, 0))
                operation_node = absolute
                operation_socket = self._output(absolute, input_names, 0)
            operation = BuildResult(
                operation_socket, operation_node,
                "value" if scalar else "color")

        result = operation
        if amount < 1.0 - 1.0e-8:
            if scalar:
                inverse_amount = self._new(
                    "ShaderNodeMath", "VRayCompTex: Inverse Mix Amount")
                inverse_amount.operation = "SUBTRACT"
                self._set(inverse_amount, (), 1.0, 0)
                self._set(inverse_amount, (), amount, 1)
                first_term = self._new(
                    "ShaderNodeMath", "VRayCompTex: Original Contribution")
                first_term.operation = "MULTIPLY"
                self._link(first.socket, self._socket(
                    first_term.inputs, (), 0))
                self._link(self._output(inverse_amount, ("Value",), 0),
                           self._socket(first_term.inputs, (), 1))
                operation_term = self._new(
                    "ShaderNodeMath", "VRayCompTex: Operation Contribution")
                operation_term.operation = "MULTIPLY"
                self._link(operation.socket, self._socket(
                    operation_term.inputs, (), 0))
                self._set(operation_term, (), amount, 1)
                blend = self._new(
                    "ShaderNodeMath", "VRayCompTex: Mix Amount")
                blend.operation = "ADD"
                self._link(self._output(first_term, ("Value",), 0),
                           self._socket(blend.inputs, (), 0))
                self._link(self._output(operation_term, ("Value",), 0),
                           self._socket(blend.inputs, (), 1))
                result = BuildResult(
                    self._output(blend, ("Value",), 0), blend, "value")
            else:
                blend = self._new(
                    "ShaderNodeMixRGB", "VRayCompTex: Mix Amount")
                blend.blend_type = "MIX"
                self._set(blend, ("Fac", "Factor"), amount, 0)
                self._link(first.socket, self._socket(
                    blend.inputs, ("Color1", "A"), 1))
                self._link(operation.socket, self._socket(
                    blend.inputs, ("Color2", "B"), 2))
                result = BuildResult(
                    self._output(blend, ("Color", "Result"), 0),
                    blend, "color")

        _property_set(result.node, "io_scene_max_vray_comp_operator", operator)
        _property_set(result.node, "io_scene_max_vray_comp_mix_amount", amount)
        return result

    def _child(self, ir: Mapping[str, Any], names: Sequence[str], default: Any = None) -> BuildResult:
        return self._build(_first(ir, names, default))

    @staticmethod
    def _image_output_mode(ir: Mapping[str, Any]) -> str:
        """Choose the bitmap output without changing legacy color graphs.

        Explicit MAX/IR channel fields win.  Scalar material roles use a
        luminance value by default, while ``alpha`` (or an explicit alpha
        request) uses the image's Alpha output.  Normal maps remain RGB data.
        """

        if bool(_first(ir, ("use_alpha", "alpha_output", "output_alpha"), False)):
            return "alpha"

        if "mono_channel" in ir:
            mono = ir.get("mono_channel")
            if isinstance(mono, bool):
                return "alpha" if mono else "value"
            if isinstance(mono, (int, float)):
                # 3ds Max Bitmap: 0 = RGB intensity, 1 = alpha.
                return "alpha" if int(mono) == 1 else "value"

        explicit = _first(ir, (
            "output_channel", "channel", "output_mode", "output", "data_channel",
            "alpha_source",
        ), None)
        channel = _token(explicit)
        if channel in {"alpha", "a", "imagealpha", "filealpha"}:
            return "alpha"
        if channel in {"red", "r"}:
            return "red"
        if channel in {"green", "g"}:
            return "green"
        if channel in {"blue", "b"}:
            return "blue"
        if channel in {
                "value", "luminance", "luminosity", "luma", "intensity", "mono",
                "monochrome", "gray", "grey", "grayscale", "greyscale", "rgbintensity"}:
            return "value"
        if channel in {"color", "colour", "rgb", "rgba"}:
            return "color"

        role = _token(_first(ir, ("role", "semantic", "usage"), ""))
        if role == "alpha":
            return "alpha"
        if role in {
                "opacity", "mask", "data", "roughness", "roughnessgloss",
                "transmissionroughnessgloss", "glossiness", "metallic", "metalness",
                "height", "bump", "displacement", "weight", "amount", "factor",
                "transmission", "transmissionweight", "coatweight", "anisotropy"}:
            return "value"
        return "color"

    def _image_fallback(self, ir: Mapping[str, Any], mode: str) -> BuildResult:
        """Return a visible, non-black fallback for an unavailable bitmap."""

        role = _token(_first(ir, ("role", "semantic", "usage"), ""))
        if mode in {"alpha", "value", "red", "green", "blue"}:
            default = 1.0 if role in {"alpha", "opacity", "mask", "factor", "amount"} else 0.5
            fallback = _first(ir, ("fallback_value", "default_value", "fallback"), default)
            if isinstance(fallback, Sequence) and not isinstance(fallback, (str, bytes, bytearray)):
                rgba = normalize_color(fallback)
                fallback = 0.2126 * rgba[0] + 0.7152 * rgba[1] + 0.0722 * rgba[2]
            return self._value(clamp(fallback, -1.0e9, 1.0e9, default), "Missing Bitmap Fallback")

        if role in {"normal", "normalmap"}:
            default_color = (0.5, 0.5, 1.0, 1.0)
        elif role in {"bump", "height", "roughness", "gloss", "glossiness",
                      "metallic", "metalness", "ior", "factor", "mask"}:
            default_color = (0.5, 0.5, 0.5, 1.0)
        elif role in {"basecolor", "color", "diffuse", "albedo"}:
            default_color = getattr(
                self.material, "diffuse_color", (0.8, 0.8, 0.8, 1.0))
        elif role in {"specularcolor", "reflection"}:
            default_color = getattr(
                self.material, "specular_color", (1.0, 1.0, 1.0, 1.0))
        else:
            default_color = (0.8, 0.8, 0.8, 1.0)
        fallback = _first(ir, ("fallback_color", "default_color", "fallback"), default_color)
        return self._constant_color(fallback, "Missing Bitmap Fallback")

    @staticmethod
    def _tag_missing_image_fallback(
            source_node: Any, fallback: BuildResult, mode: str) -> None:
        """Remember how a relinked Image Texture replaces *fallback*."""

        if fallback is None or getattr(fallback, "node", None) is None:
            return
        _property_set(
            fallback.node, MISSING_BITMAP_FALLBACK_SOURCE,
            str(getattr(source_node, "name", "") or ""))
        _property_set(
            fallback.node, MISSING_BITMAP_FALLBACK_MODE,
            str(mode or "color").casefold())

    def _load_image_variant(self, resolved: str, non_color: bool) -> Any:
        """Load a role-specific Image datablock without mutating shared images."""
        try:
            return _load_role_image(
                self.bpy, resolved, non_color, cache=self.image_cache)
        except (AttributeError, TypeError, RuntimeError, ValueError):
            if non_color:
                self.warnings.append(f"Cannot set Non-Color on image: {resolved}")
            raise

    def _image(self, ir: Mapping[str, Any]) -> BuildResult:
        requested = str(ir.get("path", "") or "")
        staged_image = self._image_override(requested)
        resolved = ""
        if staged_image is not None:
            try:
                resolved = str(staged_image.filepath or requested)
            except (AttributeError, ReferenceError, TypeError):
                resolved = requested
        else:
            resolved = self.images.find(requested) or ""
        semantic = str(_first(ir, ("role", "semantic", "usage"), "") or "")
        material_hint = str(getattr(self.material, "name", "") or "")
        contextual_match = False
        if not resolved:
            resolved = self.images.find_contextual(
                requested, material_hint, semantic)
            contextual_match = bool(resolved)
        output_mode = self._image_output_mode(ir)
        gamma = ir.get("gamma", -1.0)
        gamma_override = bool(_first(ir, (
            "input_gamma_override", "gamma_override", "custom_gamma_override",
        ), False))
        gamma_value = -1.0
        if isinstance(gamma, (int, float)):
            try:
                gamma_value = float(gamma)
            except (TypeError, ValueError, OverflowError):
                gamma_value = -1.0
        gamma_override = bool(
            gamma_override and math.isfinite(gamma_value) and gamma_value > 0.0)
        role_token = _token(_first(
            ir, ("role", "semantic", "usage"), ""))
        normal_data_role = role_token in {
            "normal", "normalmap", "bump", "height"}
        scalar_output = output_mode in {
            "alpha", "value", "red", "green", "blue"}
        # A saved Bitmap Input Gamma remains part of the bitmap even when the
        # destination is a scalar material socket.  Previously an authored
        # gamma of 2.2 was skipped whenever the user-facing preserve option
        # was off, while the same roughness/gloss/mask image was loaded as
        # Non-Color.  That returned the encoded channel unchanged (0.5)
        # instead of MAX's decoded value (0.5 ** 2.2 ~= 0.218).
        #
        # Keep the existing colour-map preference: ordinary colour at 2.2
        # may rely on Blender's sRGB decode.  Scalar maps cannot rely on that
        # path because their Image datablock is deliberately Non-Color, so
        # apply the authored exponent explicitly.  Tangent-normal and height
        # data retain their established raw path.
        scalar_gamma_override = bool(
            gamma_override and scalar_output and not normal_data_role)
        preserve_gamma_override = bool(
            gamma_override and (
                abs(gamma_value - 2.2) > 0.05
                or self.preserve_original_gamma_2_2
                or scalar_gamma_override))
        semantic_non_color = bool(ir.get("non_color")) or (
            gamma_value > 0.0 and abs(gamma_value - 1.0) < 1.0e-4)
        # CoronaBitmap serializes an explicit 2.2 override as a raw source.
        # In the default (non-preserved) colour workflow Blender's sRGB image
        # transform is the equivalent decode, so do not leave that source as
        # Non-Color.  Preserve mode still builds Raw + Gamma 2.2 exactly.
        automatic_color_srgb = bool(
            gamma_override
            and abs(gamma_value - 2.2) <= 0.05
            and not self.preserve_original_gamma_2_2
            and not scalar_output
            and not normal_data_role)
        if automatic_color_srgb:
            semantic_non_color = False
        # MAX still performs its automatic input-gamma decode for ordinary
        # LDR scalar bitmaps.  The saved BitmapInfo file gamma is the stable
        # evidence for that decision.  Use Blender's sRGB transform for the
        # common automatic 2.2 case instead of forcing the image to raw.
        file_gamma = ir.get("bitmap_file_gamma", -1.0)
        try:
            file_gamma = float(file_gamma)
        except (TypeError, ValueError, OverflowError):
            file_gamma = -1.0
        automatic_scalar_srgb = bool(
            not gamma_override
            and scalar_output
            and not normal_data_role
            and math.isfinite(file_gamma)
            and abs(file_gamma - 2.2) <= 0.05)
        if automatic_scalar_srgb:
            semantic_non_color = False
        # An explicit MAX Bitmap Input Gamma is applied to the encoded file
        # channels.  Loading that image as sRGB first would decode it once in
        # Blender and then a Gamma node would decode it a second time.
        non_color = semantic_non_color or preserve_gamma_override
        interpolation = str(ir.get("interpolation", "Linear")).capitalize()
        if interpolation not in {"Linear", "Closest", "Cubic", "Smart"}:
            interpolation = "Linear"
        node_type = (
            "ShaderNodeTexEnvironment"
            if self.environment_mode else "ShaderNodeTexImage")
        node = self._new(node_type, str(ir.get("name", "Bitmap")))
        image_extension = (
            "REPEAT" if self.environment_mode
            else max_bitmap_image_extension(ir))
        _property_set(node, BITMAP_EXTENSION, image_extension)
        if self.environment_mode:
            try:
                node.projection = "EQUIRECTANGULAR"
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
        try:
            node.extension = image_extension
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            pass
        active_override = (
            self.coordinate_overrides[-1]
            if self.coordinate_overrides else {})
        if not self.environment_mode:
            try:
                # Shader bitmaps always follow the mesh UV map.  Projection
                # wrappers remain available to procedural nodes, but must not
                # silently turn an Image Texture into Object/BOX mapping.
                node.projection = "FLAT"
            except (AttributeError, ReferenceError, RuntimeError, TypeError,
                    ValueError):
                pass
        if gamma_override:
            _property_set(node, "io_scene_max_input_gamma_override", True)
            _property_set(node, "io_scene_max_input_gamma", gamma_value)
            _property_set(
                node, "io_scene_max_preserve_original_gamma_2_2",
                bool(self.preserve_original_gamma_2_2))
            _property_set(
                node, "io_scene_max_input_gamma_applied",
                bool(preserve_gamma_override))
            _property_set(
                node, "io_scene_max_bitmap_custom_flags",
                int(ir.get("bitmap_custom_flags", 0) or 0))
        for property_name, default in (
                ("rgb_level", 1.0),
                ("rgb_offset", 0.0),
                ("output_amount", 1.0),
                ("bump_amount", 1.0)):
            _property_set(
                node, "io_scene_max_" + property_name,
                clamp(ir.get(property_name, default),
                      -1.0e9, 1.0e9, default))
        _property_set(
            node, "io_scene_max_texture_output_flags",
            int(ir.get("texture_output_flags", 0) or 0))
        image = staged_image
        if image is None and not resolved:
            if requested:
                self.warnings.append(f"Image not found: {requested}")
            else:
                self.warnings.append(f"Image path is blank: {ir.get('name', 'bitmap')}")
            key = requested or str(ir.get("name", ir.get("id", "bitmap")))
            _tag_missing_image_node(
                node, requested, key, non_color, output_mode,
                semantic=semantic, material_hint=material_hint)
            node.label = "%s | Missing Source" % str(ir.get("name", "Bitmap"))
        elif image is None:
            try:
                image = self._load_image_variant(resolved, non_color)
            except (OSError, RuntimeError) as exc:
                self.warnings.append(f"Cannot load image {resolved}: {exc}")
                key = requested or str(ir.get("name", ir.get("id", "bitmap")))
                _tag_missing_image_node(
                    node, requested, key, non_color, output_mode,
                    resolved_hint=resolved, semantic=semantic,
                    material_hint=material_hint)
                node.label = "%s | Missing Source" % str(ir.get("name", "Bitmap"))
        if image is not None:
            node.image = image
            _property_set(node, BITMAP_PATH, requested or resolved)
            _property_set(node, BITMAP_KEY, requested or resolved)
            _property_set(node, BITMAP_NON_COLOR, bool(non_color))
            _property_set(node, BITMAP_SEMANTIC, semantic)
            _property_set(node, BITMAP_MATERIAL_HINT, material_hint)
            _property_set(node, BITMAP_RESOLVED_PATH, resolved)
            _property_set(
                node, BITMAP_COLOR_ROLE,
                "NON_COLOR" if non_color else "COLOR")
            if contextual_match:
                self.warnings.append(
                    "Recovered packaged image for %s (%s): %s -> %s" % (
                        material_hint or "material", semantic or "unspecified",
                        requested or "<blank>", resolved))
            if bool(ir.get("program_generated", False)):
                # Generated procedural bakes live in a cache.  Embed them in
                # the .blend immediately so deleting or moving that cache can
                # never break an imported material later.
                try:
                    image.pack()
                    _property_set(
                        image, "io_scene_max_program_generated", True)
                    _property_set(
                        image, "io_scene_max_source_resolution",
                        int(ir.get("source_resolution", 2048) or 2048))
                    _property_set(
                        node, "io_scene_max_program_generated", True)
                except (OSError, ReferenceError, RuntimeError, TypeError,
                        ValueError) as exc:
                    self.warnings.append(
                        f"Cannot embed generated procedural texture "
                        f"{resolved}: {exc}")

        # Keep every bitmap as the source image.  Explicit Input Gamma is
        # represented by the normal downstream ShaderNodeGamma below, so
        # Blender filters first and then applies the exponent.
        _property_delete(node, "io_scene_max_input_gamma_prefiltered")
        try:
            node.interpolation = interpolation
        except (AttributeError, TypeError):
            pass
        scale = ir.get("uv_scale", (1.0, 1.0, 1.0))
        offset = ir.get("uv_offset", (0.0, 0.0, 0.0))
        rotation = float(ir.get("rotation", 0.0) or 0.0)
        real_world_scale = bool(ir.get("real_world_scale"))
        standard_uvgen = bool(ir.get("standard_uvgen", False))
        try:
            scale3 = tuple(float(value) for value in scale[:3])
            offset3 = tuple(float(value) for value in offset[:3])
        except (TypeError, ValueError):
            scale3 = (1.0, 1.0, 1.0)
            offset3 = (0.0, 0.0, 0.0)
        while len(scale3) < 3:
            scale3 += (1.0,)
        while len(offset3) < 3:
            offset3 += (0.0,)

        if bool(ir.get("center_tiling", True)) and not standard_uvgen:
            # 3ds Max/Corona bitmap tiling scales around the centre of texture
            # space, while Blender Mapping scales around the origin.
            offset3 = tuple(
                offset3[index] + 0.5 * (1.0 - scale3[index])
                for index in range(3)
            )
        if ir.get("clipping_on"):
            clip_u = clamp(ir.get("clipping_u", 0.0), -1.0e9, 1.0e9, 0.0)
            clip_v = clamp(ir.get("clipping_v", 0.0), -1.0e9, 1.0e9, 0.0)
            clip_w = clamp(ir.get("clipping_width", 1.0), 1.0e-8, 1.0e9, 1.0)
            clip_h = clamp(ir.get("clipping_height", 1.0), 1.0e-8, 1.0e9, 1.0)
            # CoronaBitmap stores its V crop origin from the image top,
            # whereas Blender Image Texture coordinates start at the bottom.
            # Convert the authored top-left crop rectangle to Blender's
            # bottom-left origin before folding it into the Mapping node.
            clip_location, _clip_scale = max_bitmap_crop_to_blender(
                clip_u, clip_v, clip_w, clip_h)
            offset3 = (
                offset3[0] + clip_location[0],
                offset3[1] + clip_location[1],
                offset3[2],
            )
            scale3 = (scale3[0] * clip_w, scale3[1] * clip_h, scale3[2])

        coordinate_preference = (
            "Generated" if self.environment_mode else "UV")
        try:
            uv_channel = max(1, int(ir.get(
                "uv_channel", ir.get("map_channel", 1)) or 1))
        except (TypeError, ValueError, OverflowError):
            uv_channel = 1
        _property_set(node, "io_scene_max_uv_channel", uv_channel)
        coordinate_vector, coordinate_key, _coordinate_override = (
            self._coordinate_source(
                coordinate_preference,
                allow_override=self.environment_mode,
                uv_channel=uv_channel,
            ))

        mapping_signature = (
            coordinate_key,
            tuple(str(item.get("key", ""))
                  for item in self.coordinate_overrides),
            standard_uvgen,
            tuple(round(value, 12) for value in offset3),
            (0.0, 0.0, round(rotation, 12)),
            tuple(round(value, 12) for value in scale3),
        )
        mapping_key = repr(mapping_signature)
        mapping_entry = self.mapping_cache.get(mapping_key)
        if mapping_entry is None:
            mapping_input = coordinate_vector
            mapping_location = offset3
            mapping_rotation = (0.0, 0.0, rotation)
            if standard_uvgen:
                centre = self._new(
                    "ShaderNodeVectorMath", "MAX Standard UV Centre")
                centre.operation = "SUBTRACT"
                centre.inputs[1].default_value = (0.5, 0.5, 0.0)
                self._link(coordinate_vector, centre.inputs[0])

                rotate = self._new(
                    "ShaderNodeVectorRotate", "MAX Standard UV Rotation")
                try:
                    rotate.rotation_type = "Z_AXIS"
                    rotate.invert = False
                except (AttributeError, TypeError, ValueError):
                    pass
                rotate.inputs[3].default_value = rotation
                self._link(self._output(centre, ("Vector",), 0),
                           rotate.inputs[0])
                mapping_input = self._output(rotate, ("Vector",), 0)
                mapping_location = (
                    0.5 - offset3[0],
                    0.5 - offset3[1],
                    -offset3[2],
                )
                mapping_rotation = (0.0, 0.0, 0.0)

            mapping = self._new("ShaderNodeMapping", "MAX Bitmap Mapping")
            mapping["io_scene_max_mapping_key"] = mapping_key
            self._link(
                mapping_input,
                self._socket(mapping.inputs, ("Vector",), 0),
            )
            self._set(mapping, ("Location",), mapping_location, 1)
            self._set(mapping, ("Rotation",), mapping_rotation, 2)
            self._set(mapping, ("Scale",), scale3, 3)
            if standard_uvgen:
                mapping.label = "MAX Standard Bitmap Mapping"
            elif ir.get("clipping_on"):
                mapping.label = "MAX Bitmap Clipping"
                mapping["io_scene_max_bitmap_clipping_on"] = True
                mapping["io_scene_max_bitmap_clipping_mode"] = int(clamp(
                    ir.get("clipping_mode", 0),
                    -2147483648, 2147483647, 0))
                mapping["io_scene_max_bitmap_clipping_u"] = clamp(
                    ir.get("clipping_u", 0.0), -1.0e9, 1.0e9, 0.0)
                mapping["io_scene_max_bitmap_clipping_v"] = clamp(
                    ir.get("clipping_v", 0.0), -1.0e9, 1.0e9, 0.0)
                mapping["io_scene_max_bitmap_clipping_width"] = clamp(
                    ir.get("clipping_width", 1.0),
                    1.0e-8, 1.0e9, 1.0)
                mapping["io_scene_max_bitmap_clipping_height"] = clamp(
                    ir.get("clipping_height", 1.0),
                    1.0e-8, 1.0e9, 1.0)
            mapping_entry = (
                mapping,
                self._output(mapping, ("Vector",), 0),
            )
            self.mapping_cache[mapping_key] = mapping_entry
        image_vector = mapping_entry[1]
        mirror_u = standard_uvgen and bool(ir.get("mirror_u", False))
        mirror_v = standard_uvgen and bool(ir.get("mirror_v", False))
        if mirror_u != mirror_v:
            # Image Texture's MIRROR mode affects both axes. MAX permits a
            # single mirrored axis, independently of Repeat/Clip on the other.
            separate = self._new("ShaderNodeSeparateXYZ", "MAX Bitmap Mirror Axes")
            self._link(image_vector, separate.inputs[0])
            combine = self._new("ShaderNodeCombineXYZ", "MAX Bitmap Mirror Mapping")
            for index in range(3):
                source = separate.outputs[index]
                if (index == 0 and mirror_u) or (index == 1 and mirror_v):
                    fold = self._new("ShaderNodeMath", "MAX Bitmap Mirror " + "UV"[index])
                    fold.operation = "PINGPONG"
                    fold.inputs[1].default_value = 1.0
                    self._link(source, fold.inputs[0])
                    source = fold.outputs[0]
                self._link(source, combine.inputs[index])
            image_vector = combine.outputs[0]
        crop_apply = bool(ir.get("bitmap_crop_apply", False))
        crop_mode = int(clamp(
            ir.get("bitmap_crop_mode", 0), -2147483648, 2147483647, 0))
        if crop_apply and crop_mode == 0:
            crop_u = clamp(
                ir.get("bitmap_crop_u", 0.0), -1.0e9, 1.0e9, 0.0)
            crop_v = clamp(
                ir.get("bitmap_crop_v", 0.0), -1.0e9, 1.0e9, 0.0)
            crop_width = clamp(
                ir.get("bitmap_crop_width", 1.0), 1.0e-8, 1.0e9, 1.0)
            crop_height = clamp(
                ir.get("bitmap_crop_height", 1.0), 1.0e-8, 1.0e9, 1.0)
            # MAX's clipV is measured from the image top.  Crop is evaluated
            # after StandardUVGen, so keep it as a distinct Mapping node.
            crop_location, crop_scale = max_bitmap_crop_to_blender(
                crop_u, crop_v, crop_width, crop_height)
            crop_signature = (
                "MAX_BITMAP_CROP",
                mapping_key,
                tuple(round(value, 12) for value in crop_location),
                tuple(round(value, 12) for value in crop_scale),
            )
            crop_key = repr(crop_signature)
            crop_entry = self.mapping_cache.get(crop_key)
            if crop_entry is None:
                crop = self._new("ShaderNodeMapping", "MAX Bitmap Crop")
                crop.label = "MAX Bitmap Crop"
                crop["io_scene_max_mapping_key"] = crop_key
                crop["io_scene_max_bitmap_crop_apply"] = True
                crop["io_scene_max_bitmap_crop_mode"] = "CROP"
                crop["io_scene_max_bitmap_crop_u"] = crop_u
                crop["io_scene_max_bitmap_crop_v"] = crop_v
                crop["io_scene_max_bitmap_crop_width"] = crop_width
                crop["io_scene_max_bitmap_crop_height"] = crop_height
                self._link(
                    image_vector,
                    self._socket(crop.inputs, ("Vector",), 0),
                )
                self._set(crop, ("Location",), crop_location, 1)
                self._set(crop, ("Rotation",), (0.0, 0.0, 0.0), 2)
                self._set(crop, ("Scale",), crop_scale, 3)
                crop_entry = (
                    crop,
                    self._output(crop, ("Vector",), 0),
                )
                self.mapping_cache[crop_key] = crop_entry
            image_vector = crop_entry[1]
        self._link(
            image_vector,
            self._socket(node.inputs, ("Vector",), 0),
        )

        missing_image = image is None
        color_output = self._output(node, ("Color",), 0)
        processed_color = color_output
        result_node = node
        # Blender evaluates an unassigned Image Texture as black.  Preserve
        # the imported material's swatch through a tagged fallback while
        # keeping the Image Texture empty and ready for Max Asset relinking.
        # Once an image is assigned, _complete_image_node_assignment rewires
        # this source in place and removes the temporary fallback node.
        if (missing_image and (output_mode != "alpha" or
                               bool(ir.get("alpha_from_rgb", False)))):
            fallback_result = self._image_fallback(ir, "color")
            self._tag_missing_image_fallback(node, fallback_result, "color")
            processed_color = color_output = fallback_result.socket
            result_node = fallback_result.node
        if (preserve_gamma_override and
                abs(gamma_value - 1.0) > 1.0e-4):
            gamma_node = self._new(
                "ShaderNodeGamma", f"MAX Bitmap Input Gamma {gamma_value:.3g}")
            try:
                gamma_node.location = (
                    node.location.x + max(float(node.width), 140.0) + 40.0,
                    node.location.y,
                )
            except (AttributeError, TypeError, ValueError):
                pass
            self._link(
                processed_color,
                self._socket(gamma_node.inputs, ("Color",), 0))
            self._set(
                gamma_node, ("Gamma",),
                max_bitmap_input_gamma_to_blender(gamma_value), 1)
            processed_color = self._output(gamma_node, ("Color",), 0)
            result_node = gamma_node
        elif (not gamma_override and not semantic_non_color and
                gamma_value > 0.0 and
                abs(gamma_value - 1.0) > 1.0e-4 and
                abs(gamma_value - 2.2) > 0.05):
            # Preserve the existing renderer-bitmap behaviour for non-explicit
            # gamma values, where Blender already performs the sRGB decode.
            gamma_node = self._new(
                "ShaderNodeGamma", f"MAX Bitmap Gamma {gamma_value:.3g}")
            self._link(
                processed_color,
                self._socket(gamma_node.inputs, ("Color",), 0))
            self._set(
                gamma_node, ("Gamma",),
                max_gamma_to_blender(gamma_value), 1)
            processed_color = self._output(gamma_node, ("Color",), 0)
            result_node = gamma_node

        # StandardTextureOutput is stored per Bitmap instance.  Apply its RGB
        # controls after input gamma so shared image datablocks can still
        # produce distinct MAX map colours.
        def apply_linear_color_map(
                source_socket: Any,
                transforms: Sequence[tuple[float, float]],
                label: str,
        ) -> tuple[Any, Any]:
            """Apply one mono or three RGB two-point curve transforms."""

            if len(transforms) == 1:
                slopes = (transforms[0][0],) * 3
                offsets = (transforms[0][1],) * 3
            else:
                slopes = tuple(item[0] for item in transforms[:3])
                offsets = tuple(item[1] for item in transforms[:3])
                if len(slopes) < 3:
                    return source_socket, result_node

            current = source_socket
            current_node = result_node
            if any(abs(value - 1.0) > 1.0e-8 for value in slopes):
                scale_node = self._new("ShaderNodeVectorMath", label)
                if len(transforms) == 1:
                    scale_node.operation = "SCALE"
                    self._link(
                        current,
                        self._socket(scale_node.inputs, ("Vector",), 0))
                    self._set(scale_node, ("Scale",), slopes[0], 3)
                else:
                    scale_node.operation = "MULTIPLY"
                    self._link(
                        current,
                        self._socket(scale_node.inputs, ("Vector",), 0))
                    self._set(scale_node, (), slopes, 1)
                _property_set(
                    scale_node, "io_scene_max_curve_scale", list(slopes))
                current = self._output(scale_node, ("Vector",), 0)
                current_node = scale_node
            if any(abs(value) > 1.0e-8 for value in offsets):
                add_node = self._new("ShaderNodeVectorMath", label + " Offset")
                add_node.operation = "ADD"
                self._link(
                    current,
                    self._socket(add_node.inputs, ("Vector",), 0))
                self._set(add_node, (), offsets, 1)
                _property_set(
                    add_node, "io_scene_max_curve_offset", list(offsets))
                current = self._output(add_node, ("Vector",), 0)
                current_node = add_node
            return current, current_node

        def apply_piecewise_color_map(
                source_socket: Any,
                curves: Sequence[Sequence[Any]],
                label: str,
                mono: bool,
        ) -> tuple[Any, Any]:
            """Approximate non-linear MAX curves with Blender RGB Curves."""

            curve_node = self._new("ShaderNodeRGBCurve", label)
            self._link(
                source_socket,
                self._socket(curve_node.inputs, ("Color",), 1))
            mapping = curve_node.mapping
            normalised = [texture_output_curve_points(curve) for curve in curves]
            normalised = [curve for curve in normalised if len(curve) >= 2]
            if not normalised:
                try:
                    self.nodes.remove(curve_node)
                except (AttributeError, ReferenceError, RuntimeError, TypeError):
                    pass
                return source_socket, result_node
            try:
                mapping.use_clip = False
                mapping.extend = "EXTRAPOLATED"
                all_points = [point for curve in normalised for point in curve]
                mapping.clip_min_x = min(0.0, min(point[0] for point in all_points))
                mapping.clip_max_x = max(1.0, max(point[0] for point in all_points))
                mapping.clip_min_y = min(0.0, min(point[1] for point in all_points))
                mapping.clip_max_y = max(1.0, max(point[1] for point in all_points))
                indices = (3,) if mono else tuple(range(min(3, len(normalised))))
                source_curves = (normalised[0],) if mono else normalised
                for index, points in zip(indices, source_curves):
                    target = mapping.curves[index]
                    while len(target.points) > 2:
                        target.points.remove(target.points[-2])
                    target.points[0].location = points[0][:2]
                    target.points[-1].location = points[-1][:2]
                    target.points[0].handle_type = (
                        "AUTO" if int(points[0][6]) & 0x1 else "VECTOR")
                    target.points[-1].handle_type = (
                        "AUTO" if int(points[-1][6]) & 0x1 else "VECTOR")
                    for point in points[1:-1]:
                        created = target.points.new(point[0], point[1])
                        created.handle_type = (
                            "AUTO" if int(point[6]) & 0x1 else "VECTOR")
                mapping.update()
                _property_set(
                    curve_node, "io_scene_max_curve_points",
                    repr(tuple(normalised)))
            except (AttributeError, IndexError, ReferenceError, RuntimeError,
                    TypeError, ValueError) as exc:
                self.warnings.append(
                    "Cannot reproduce MAX Bitmap output curve: %s" % exc)
                try:
                    self.nodes.remove(curve_node)
                except (AttributeError, ReferenceError, RuntimeError, TypeError):
                    pass
                return source_socket, result_node
            return self._output(curve_node, ("Color",), 0), curve_node

        if bool(ir.get("enable_color_map", False)):
            use_rgb_curve = bool(ir.get("use_rgb_color_map", False))
            if use_rgb_curve:
                raw_curves = ir.get("output_rgb_curve_points", ())
                curves = [
                    texture_output_curve_points(curve)
                    for curve in raw_curves
                ] if isinstance(raw_curves, Sequence) else []
                curves = [curve for curve in curves if curve]
                transforms = [linear_texture_output_curve(curve)
                              for curve in curves[:3]]
                if len(transforms) == 3 and all(
                        transform is not None for transform in transforms):
                    processed_color, result_node = apply_linear_color_map(
                        processed_color, transforms,
                        "Bitmap Output: RGB Color Map")
                elif curves:
                    processed_color, result_node = apply_piecewise_color_map(
                        processed_color, curves,
                        "Bitmap Output: RGB Color Map", False)
            else:
                mono_curve = texture_output_curve_points(
                    ir.get("output_mono_curve_points", ()))
                transform = linear_texture_output_curve(mono_curve)
                if transform is not None:
                    processed_color, result_node = apply_linear_color_map(
                        processed_color, (transform,),
                        "Bitmap Output: Mono Color Map")
                elif mono_curve:
                    processed_color, result_node = apply_piecewise_color_map(
                        processed_color, (mono_curve,),
                        "Bitmap Output: Mono Color Map", True)

        rgb_level = clamp(
            ir.get("rgb_level", 1.0), -1.0e6, 1.0e6, 1.0)
        if abs(rgb_level - 1.0) > 1.0e-8:
            level = self._new(
                "ShaderNodeVectorMath", "Bitmap Output: RGB Level")
            level.operation = "SCALE"
            self._link(
                processed_color,
                self._socket(level.inputs, ("Vector",), 0))
            self._set(level, ("Scale",), rgb_level, 3)
            processed_color = self._output(level, ("Vector",), 0)
            result_node = level

        rgb_offset = clamp(
            ir.get("rgb_offset", 0.0), -1.0e6, 1.0e6, 0.0)
        if abs(rgb_offset) > 1.0e-8:
            offset_node = self._new(
                "ShaderNodeVectorMath", "Bitmap Output: RGB Offset")
            offset_node.operation = "ADD"
            self._link(
                processed_color,
                self._socket(offset_node.inputs, ("Vector",), 0))
            self._set(
                offset_node, ("Vector",),
                (rgb_offset, rgb_offset, rgb_offset), 1)
            processed_color = self._output(offset_node, ("Vector",), 0)
            result_node = offset_node

        # Native 3ds Max renderMap probes establish this complete order:
        # Color Map -> RGB Level -> RGB Offset -> Invert -> Clamp.
        if bool(ir.get("output_invert", False)):
            invert = self._new("ShaderNodeInvert", "Bitmap Output: Invert")
            self._set(invert, ("Fac", "Factor"), 1.0, 0)
            self._link(
                processed_color,
                self._socket(invert.inputs, ("Color",), 1))
            processed_color = self._output(invert, ("Color",), 0)
            result_node = invert

        if bool(ir.get("output_clamp", False)):
            lower = self._new(
                "ShaderNodeVectorMath", "Bitmap Output: Clamp Minimum")
            lower.operation = "MAXIMUM"
            self._link(
                processed_color,
                self._socket(lower.inputs, ("Vector",), 0))
            self._set(lower, (), (0.0, 0.0, 0.0), 1)
            upper = self._new(
                "ShaderNodeVectorMath", "Bitmap Output: Clamp Maximum")
            upper.operation = "MINIMUM"
            self._link(
                self._output(lower, ("Vector",), 0),
                self._socket(upper.inputs, ("Vector",), 0))
            self._set(upper, (), (1.0, 1.0, 1.0), 1)
            processed_color = self._output(upper, ("Vector",), 0)
            result_node = upper

        # StandardTextureOutput applies Output Amount to the final colour map
        # result as well as to generic scalar outputs.  It is separate from
        # Bump Amount: a Bitmap used as Diffuse must therefore never inherit
        # its Bump Amount, while a scalar bump/height use is handled below.
        color_output_amount = clamp(
            ir.get("output_amount", 1.0), -1.0e6, 1.0e6, 1.0)

        def scalar_amount_result(socket: Any, source_node: Any) -> BuildResult:
            role = _token(_first(ir, ("role", "semantic", "usage"), ""))
            amount_key = (
                "bump_amount"
                if role in {"bump", "height", "normal", "normalmap"}
                else "output_amount")
            amount = clamp(
                ir.get(amount_key, 1.0), -1.0e6, 1.0e6, 1.0)
            if abs(amount - 1.0) <= 1.0e-8:
                return BuildResult(socket, source_node, "value")
            multiply = self._new(
                "ShaderNodeMath",
                "Bitmap Output: %s" % (
                    "Bump Amount" if amount_key == "bump_amount"
                    else "Output Amount"))
            multiply.operation = "MULTIPLY"
            self._link(socket, self._socket(
                multiply.inputs, ("Value",), 0))
            multiply.inputs[1].default_value = amount
            return BuildResult(
                self._output(multiply, ("Value",), 0), multiply, "value")

        if output_mode == "alpha":
            # Input gamma and RGB Level do not modify the file alpha unless
            # MAX explicitly requests Alpha From RGB.
            if bool(ir.get("alpha_from_rgb", False)):
                rgb_to_bw = self._new(
                    "ShaderNodeRGBToBW", "Bitmap Alpha From RGB")
                self._link(
                    processed_color,
                    self._socket(rgb_to_bw.inputs, ("Color",), 0))
                return scalar_amount_result(
                    self._output(rgb_to_bw, ("Val", "Value"), 0),
                    rgb_to_bw)
            if missing_image:
                fallback_result = self._image_fallback(ir, "alpha")
                self._tag_missing_image_fallback(
                    node, fallback_result, "alpha")
                return scalar_amount_result(
                    fallback_result.socket, fallback_result.node)
            return scalar_amount_result(
                self._output(node, ("Alpha",), 1), node)

        if output_mode == "value":
            rgb_to_bw = self._new("ShaderNodeRGBToBW", "Bitmap RGB Intensity")
            self._link(processed_color, self._socket(rgb_to_bw.inputs, ("Color",), 0))
            return scalar_amount_result(
                self._output(rgb_to_bw, ("Val", "Value"), 0), rgb_to_bw)
        if output_mode in {"red", "green", "blue"}:
            separate = self._new("ShaderNodeSeparateColor", f"Bitmap {output_mode.title()} Channel")
            try:
                separate.mode = "RGB"
            except AttributeError:
                pass
            self._link(processed_color, self._socket(separate.inputs, ("Color",), 0))
            names = {
                "red": (("Red", "R"), 0),
                "green": (("Green", "G"), 1),
                "blue": (("Blue", "B"), 2),
            }
            channel_names, channel_index = names[output_mode]
            return scalar_amount_result(
                self._output(separate, channel_names, channel_index),
                separate)

        if abs(color_output_amount - 1.0) > 1.0e-8:
            amount_node = self._new(
                "ShaderNodeVectorMath", "Bitmap Output: Output Amount")
            amount_node.operation = "SCALE"
            self._link(
                processed_color,
                self._socket(amount_node.inputs, ("Vector",), 0))
            self._set(amount_node, ("Scale",), color_output_amount, 3)
            processed_color = self._output(amount_node, ("Vector",), 0)
            result_node = amount_node

        return BuildResult(processed_color, result_node, "color")

    @staticmethod
    def _channel_values(value: Any, default: Any) -> tuple[Any, Any, Any]:
        if isinstance(value, Mapping):
            return tuple(value.get(name, default) for name in ("r", "g", "b"))
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            values = list(value[:3])
            values.extend([default] * (3 - len(values)))
            return tuple(values)
        if value is None:
            return (default, default, default)
        return (value, value, value)

    def _channel_color_correct(self, source_socket: Any, ir: Mapping[str, Any]) -> Any:
        enabled = tuple(bool(value) for value in self._channel_values(
            ir.get("channel_enabled"), False))
        if not any(enabled):
            return source_socket

        gains = self._channel_values(ir.get("channel_gain"), 1.0)
        gammas = self._channel_values(ir.get("channel_gamma"), 1.0)
        pivots = self._channel_values(ir.get("channel_pivot"), 1.0)
        lifts = self._channel_values(ir.get("channel_lift"), 0.0)

        separate = self._new("ShaderNodeSeparateColor", "Color Correction: RGB Channels")
        try:
            separate.mode = "RGB"
        except AttributeError:
            pass
        self._link(source_socket, self._socket(separate.inputs, ("Color",), 0))
        channels = [
            self._output(separate, ("Red", "R"), 0),
            self._output(separate, ("Green", "G"), 1),
            self._output(separate, ("Blue", "B"), 2),
        ]

        channel_names = ("Red", "Green", "Blue")
        for index in range(3):
            if not enabled[index]:
                continue
            gain = clamp(gains[index], -1.0e6, 1.0e6, 1.0)
            gamma = clamp(gammas[index], 1.0e-6, 100.0, 1.0)
            pivot = max(0.0, clamp(pivots[index], -1.0e6, 1.0e6, 1.0))
            lift = clamp(lifts[index], -1.0e6, 1.0e6, 0.0)
            channel = channels[index]

            # MAX evaluates the Advanced controls in this exact order:
            # Gain -> Gamma about Pivot -> Lift.  Pivot affects Gamma only;
            # applying it to Gain creates the incorrect (x - p) * gain + p
            # graph that visibly darkens channels whose gain is above 100%.
            if abs(gain - 1.0) > 1.0e-8:
                multiply = self._new("ShaderNodeMath", f"{channel_names[index]}: Gain")
                multiply.operation = "MULTIPLY"
                self._link(channel, self._socket(multiply.inputs, ("Value",), 0))
                multiply.inputs[1].default_value = gain
                channel = self._output(multiply, ("Value",), 0)
            if abs(gamma - 1.0) > 1.0e-8:
                if pivot > 1.0e-8 and abs(pivot - 1.0) > 1.0e-8:
                    divide = self._new(
                        "ShaderNodeMath",
                        f"{channel_names[index]}: Gamma Pivot Divide")
                    divide.operation = "DIVIDE"
                    self._link(channel, self._socket(divide.inputs, ("Value",), 0))
                    divide.inputs[1].default_value = pivot
                    channel = self._output(divide, ("Value",), 0)
                maximum = self._new("ShaderNodeMath", f"{channel_names[index]}: Gamma Clamp")
                maximum.operation = "MAXIMUM"
                self._link(channel, self._socket(maximum.inputs, ("Value",), 0))
                maximum.inputs[1].default_value = 0.0
                power = self._new("ShaderNodeMath", f"{channel_names[index]}: Gamma (1 / Gamma)")
                power.operation = "POWER"
                self._link(self._output(maximum, ("Value",), 0),
                           self._socket(power.inputs, ("Value",), 0))
                power.inputs[1].default_value = clamp(
                    1.0 / gamma, 1.0e-6, 1.0e6, 1.0)
                channel = self._output(power, ("Value",), 0)
                if pivot > 1.0e-8 and abs(pivot - 1.0) > 1.0e-8:
                    restore = self._new(
                        "ShaderNodeMath",
                        f"{channel_names[index]}: Gamma Pivot Restore")
                    restore.operation = "MULTIPLY"
                    self._link(channel, self._socket(restore.inputs, ("Value",), 0))
                    restore.inputs[1].default_value = pivot
                    channel = self._output(restore, ("Value",), 0)
            if abs(lift) > 1.0e-8:
                add = self._new("ShaderNodeMath", f"{channel_names[index]}: Lift")
                add.operation = "ADD"
                self._link(channel, self._socket(add.inputs, ("Value",), 0))
                add.inputs[1].default_value = lift
                channel = self._output(add, ("Value",), 0)
            channels[index] = channel

        combine = self._new("ShaderNodeCombineColor", "Color Correction: RGB Channels")
        try:
            combine.mode = "RGB"
        except AttributeError:
            pass
        for channel, names, index in zip(
                channels, (("Red", "R"), ("Green", "G"), ("Blue", "B")), range(3)):
            self._link(channel, self._socket(combine.inputs, names, index))
        return self._output(combine, ("Color",), 0)

    def _global_color_correct(
            self, source_socket: Any, *, gain: Any, gamma: Any,
            pivot: Any, lift: Any) -> tuple[Any, Any]:
        """Build MAX Advanced RGB Gain/Gamma/Pivot/Lift in native order."""

        gain = max(0.0, clamp(gain, -1.0e6, 1.0e6, 1.0))
        gamma = clamp(gamma, 1.0e-6, 100.0, 1.0)
        pivot = max(0.0, clamp(pivot, -1.0e6, 1.0e6, 1.0))
        lift = clamp(lift, -1.0e6, 1.0e6, 0.0)
        final_node = getattr(source_socket, "node", None)

        def multiply_color(input_socket: Any, amount: float, label: str) -> tuple[Any, Any]:
            node = self._new("ShaderNodeMixRGB", label)
            node.blend_type = "MULTIPLY"
            self._set(node, ("Fac", "Factor"), 1.0, 0)
            self._link(input_socket, self._socket(node.inputs, ("Color1", "A"), 1))
            self._set(node, ("Color2", "B"), (amount, amount, amount, 1.0), 2)
            return self._output(node, ("Color", "Result"), 0), node

        if abs(gain - 1.0) > 1.0e-8:
            source_socket, final_node = multiply_color(
                source_socket, gain, "Color Correction: Global Gain")
        if abs(gamma - 1.0) > 1.0e-8:
            if pivot > 1.0e-8 and abs(pivot - 1.0) > 1.0e-8:
                source_socket, final_node = multiply_color(
                    source_socket, 1.0 / pivot,
                    "Color Correction: Global Gamma Pivot Divide")
            gamma_node = self._new(
                "ShaderNodeGamma", "Color Correction: Global Gamma (1 / Gamma)")
            self._link(source_socket, self._socket(gamma_node.inputs, ("Color",), 0))
            self._set(gamma_node, ("Gamma",), max_gamma_to_blender(gamma), 1)
            source_socket = self._output(gamma_node, ("Color",), 0)
            final_node = gamma_node
            if pivot > 1.0e-8 and abs(pivot - 1.0) > 1.0e-8:
                source_socket, final_node = multiply_color(
                    source_socket, pivot,
                    "Color Correction: Global Gamma Pivot Restore")
        if abs(lift) > 1.0e-8:
            add = self._new("ShaderNodeMixRGB", "Color Correction: Global Lift")
            add.blend_type = "ADD"
            self._set(add, ("Fac", "Factor"), 1.0, 0)
            self._link(source_socket, self._socket(add.inputs, ("Color1", "A"), 1))
            self._set(add, ("Color2", "B"), (lift, lift, lift, 1.0), 2)
            source_socket = self._output(add, ("Color", "Result"), 0)
            final_node = add
        return source_socket, final_node

    def _max_color_correct_rewire(
            self, source: BuildResult,
            ir: Mapping[str, Any]) -> tuple[Any, Optional[Any]]:
        """Rebuild MAX Color Correction's resolved Channels selectors."""

        raw_selectors = ir.get("channel_rewire", (0, 1, 2))
        if (not isinstance(raw_selectors, Sequence) or
                isinstance(raw_selectors, (str, bytes, bytearray))):
            raw_selectors = (0, 1, 2)
        selectors = []
        for index in range(3):
            try:
                value = int(raw_selectors[index])
            except (IndexError, TypeError, ValueError, OverflowError):
                value = index
            selectors.append(value if 0 <= value <= 10 else index)
        selectors = tuple(selectors)
        if selectors == (0, 1, 2):
            return source.socket, None
        if selectors == (4, 5, 6):
            node = self._new(
                "ShaderNodeInvert", "Color Correction: Channels Invert")
            self._set(node, ("Fac", "Factor"), 1.0, 0)
            self._link(source.socket, self._socket(
                node.inputs, ("Color",), 1))
            return self._output(node, ("Color",), 0), node

        separate = self._new(
            "ShaderNodeSeparateColor", "Color Correction: Channels")
        try:
            separate.mode = "RGB"
        except AttributeError:
            pass
        self._link(source.socket, self._socket(
            separate.inputs, ("Color",), 0))
        channels = [
            self._output(separate, ("Red", "R"), 0),
            self._output(separate, ("Green", "G"), 1),
            self._output(separate, ("Blue", "B"), 2),
        ]
        alpha = self._socket(
            getattr(source.node, "outputs", ()), ("Alpha", "Out Alpha"))
        monochrome = None
        constants = {}

        def constant(value):
            node = constants.get(value)
            if node is None:
                node = self._new(
                    "ShaderNodeValue",
                    "Color Correction: %s" % ("One" if value else "Zero"))
                node.outputs[0].default_value = float(value)
                constants[value] = node
            return node.outputs[0]

        def selected_socket(selector):
            nonlocal monochrome
            inverse = 4 <= selector <= 7
            base = selector - 4 if inverse else selector
            if base <= 2:
                socket = channels[base]
            elif base == 3:
                socket = alpha if alpha is not None else constant(1)
            elif selector == 8:
                if monochrome is None:
                    monochrome = self._new(
                        "ShaderNodeRGBToBW",
                        "Color Correction: Monochrome")
                    self._link(source.socket, self._socket(
                        monochrome.inputs, ("Color",), 0))
                socket = monochrome.outputs[0]
            elif selector == 9:
                return constant(1)
            else:
                return constant(0)
            if not inverse:
                return socket
            invert = self._new(
                "ShaderNodeMath", "Color Correction: Channel Invert")
            invert.operation = "SUBTRACT"
            invert.inputs[0].default_value = 1.0
            self._link(socket, invert.inputs[1])
            return invert.outputs[0]

        combine = self._new(
            "ShaderNodeCombineColor", "Color Correction: Channels")
        try:
            combine.mode = "RGB"
        except AttributeError:
            pass
        for selector, names, index in zip(
                selectors,
                (("Red", "R"), ("Green", "G"), ("Blue", "B")),
                range(3)):
            self._link(selected_socket(selector), self._socket(
                combine.inputs, names, index))
        return self._output(combine, ("Color",), 0), combine

    def _corona_color_correct(
            self, source: BuildResult, ir: Mapping[str, Any]) -> BuildResult:
        """Rebuild CoronaColorCorrect with Corona's actual evaluation order.

        Corona's Brightness and Contrast controls are renderer-specific transfer
        functions.  Blender's similarly named Bright/Contrast node is not an
        equivalent, and Corona Saturation is an additive HSV offset rather than
        Blender's multiplier.  Static RGB curves keep those authored transfer
        functions editable while matching Corona's shipped shader formula.
        """

        current = source.socket
        final_node = source.node

        def scalar_curve(input_socket, evaluator, amount, label):
            node = self._new("ShaderNodeRGBCurve", label)
            self._link(input_socket, self._socket(node.inputs, ("Color",), 1))
            try:
                mapping = node.mapping
                mapping.use_clip = False
                mapping.extend = "EXTRAPOLATED"
                mapping.clip_min_x = -16.0
                mapping.clip_max_x = 16.0
                mapping.clip_min_y = -16.0
                mapping.clip_max_y = 16.0
                target = mapping.curves[3]
                while len(target.points) > 2:
                    target.points.remove(target.points[-2])
                samples = [(-16.0, evaluator(-16.0, amount))]
                # Blender evaluates RGB Curves through a 256-entry table whose
                # inclusive domain is indexed at n/255. Sampling at n/256
                # shifts every table lookup and measurably changes strong
                # Corona contrast curves.
                samples.extend(
                    (index / 255.0, evaluator(index / 255.0, amount))
                    for index in range(256))
                samples.append((16.0, evaluator(16.0, amount)))
                target.points[0].location = samples[0]
                target.points[-1].location = samples[-1]
                target.points[0].handle_type = "VECTOR"
                target.points[-1].handle_type = "VECTOR"
                for x, y in samples[1:-1]:
                    point = target.points.new(x, y)
                    point.handle_type = "VECTOR"
                mapping.update()
                _property_set(node, "io_scene_max_corona_control", label)
                _property_set(node, "io_scene_max_corona_value", float(amount))
                _property_set(node, "io_scene_max_curve_samples", 256)
            except (AttributeError, IndexError, ReferenceError, RuntimeError,
                    TypeError, ValueError) as exc:
                self.warnings.append(
                    "Cannot reproduce CoronaColorCorrect %s: %s" % (label, exc))
                try:
                    self.nodes.remove(node)
                except (AttributeError, ReferenceError, RuntimeError, TypeError):
                    pass
                return input_socket, final_node
            return self._output(node, ("Color",), 0), node

        exposure = clamp(ir.get("corona_exposure", 0.0), -100.0, 100.0, 0.0)
        tint = normalize_color(ir.get("tint", (1.0, 1.0, 1.0, 1.0)))
        exposure_gain = 2.0 ** exposure
        exposure_tint = tuple(component * exposure_gain for component in tint[:3])
        if (any(abs(component - 1.0) > 1.0e-8 for component in exposure_tint)):
            multiply = self._new(
                "ShaderNodeMixRGB", "Corona Color Correct: Exposure / Tint")
            multiply.blend_type = "MULTIPLY"
            self._set(multiply, ("Fac", "Factor"), 1.0, 0)
            self._link(current, self._socket(multiply.inputs, ("Color1", "A"), 1))
            self._set(
                multiply, ("Color2", "B"), exposure_tint + (1.0,), 2)
            current = self._output(multiply, ("Color", "Result"), 0)
            final_node = multiply

        if bool(ir.get("invert", False)):
            decode = self._new("ShaderNodeGamma", "Corona Color Correct: Invert Decode")
            self._link(current, self._socket(decode.inputs, ("Color",), 0))
            self._set(decode, ("Gamma",), 1.0 / 2.2, 1)
            invert = self._new("ShaderNodeInvert", "Corona Color Correct: Invert")
            self._set(invert, ("Fac", "Factor"), 1.0, 0)
            self._link(
                self._output(decode, ("Color",), 0),
                self._socket(invert.inputs, ("Color",), 1))
            encode = self._new("ShaderNodeGamma", "Corona Color Correct: Invert Encode")
            self._link(
                self._output(invert, ("Color",), 0),
                self._socket(encode.inputs, ("Color",), 0))
            self._set(encode, ("Gamma",), 2.2, 1)
            current = self._output(encode, ("Color",), 0)
            final_node = encode

        brightness = clamp(
            ir.get("corona_brightness", ir.get("brightness", 0.0)),
            -1.0e6, 1.0e6, 0.0)
        if abs(brightness) > 1.0e-10:
            current, final_node = scalar_curve(
                current, corona_color_correct_brightness, brightness,
                "Corona Color Correct: Brightness")

        hue_degrees = clamp(
            ir.get("corona_hue_degrees", ir.get("hue_degrees", 0.0)),
            -1.0e9, 1.0e9, 0.0)
        saturation_offset = clamp(
            ir.get("corona_saturation_offset", 0.0),
            -1.0e9, 1.0e9, 0.0)
        if abs(hue_degrees) > 1.0e-10 or abs(saturation_offset) > 1.0e-10:
            clip = self._new("ShaderNodeVectorMath", "Corona Color Correct: Clip for HSV")
            clip.operation = "MAXIMUM"
            self._link(current, self._socket(clip.inputs, ("Vector",), 0))
            self._set(clip, (), (0.0, 0.0, 0.0), 1)
            separate = self._new("ShaderNodeSeparateColor", "Corona Color Correct: HSV")
            try:
                separate.mode = "HSV"
            except AttributeError:
                pass
            self._link(
                self._output(clip, ("Vector",), 0),
                self._socket(separate.inputs, ("Color",), 0))
            hue_socket = self._output(separate, ("Hue", "H", "Red", "R"), 0)
            saturation_socket = self._output(
                separate, ("Saturation", "S", "Green", "G"), 1)
            value_socket = self._output(separate, ("Value", "V", "Blue", "B"), 2)

            if abs(hue_degrees) > 1.0e-10:
                hue_add = self._new("ShaderNodeMath", "Corona Color Correct: Hue")
                hue_add.operation = "ADD"
                self._link(hue_socket, hue_add.inputs[0])
                hue_add.inputs[1].default_value = hue_degrees / 360.0
                hue_wrap = self._new("ShaderNodeMath", "Corona Color Correct: Hue Wrap")
                hue_wrap.operation = "FRACT"
                self._link(hue_add.outputs[0], hue_wrap.inputs[0])
                hue_socket = hue_wrap.outputs[0]
                final_node = hue_wrap

            if abs(saturation_offset) > 1.0e-10:
                chromatic = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Chromatic")
                chromatic.operation = "GREATER_THAN"
                self._link(saturation_socket, chromatic.inputs[0])
                chromatic.inputs[1].default_value = 1.0e-4
                offset = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Saturation Offset")
                offset.operation = "MULTIPLY"
                self._link(chromatic.outputs[0], offset.inputs[0])
                offset.inputs[1].default_value = saturation_offset
                add = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Saturation")
                add.operation = "ADD"
                self._link(saturation_socket, add.inputs[0])
                self._link(offset.outputs[0], add.inputs[1])
                maximum = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Saturation Clamp")
                maximum.operation = "MAXIMUM"
                self._link(add.outputs[0], maximum.inputs[0])
                maximum.inputs[1].default_value = 0.0
                saturation_socket = maximum.outputs[0]
                final_node = maximum

            combine = self._new("ShaderNodeCombineColor", "Corona Color Correct: HSV")
            try:
                combine.mode = "HSV"
            except AttributeError:
                pass
            self._link(hue_socket, self._socket(
                combine.inputs, ("Hue", "H", "Red", "R"), 0))
            self._link(saturation_socket, self._socket(
                combine.inputs, ("Saturation", "S", "Green", "G"), 1))
            self._link(value_socket, self._socket(
                combine.inputs, ("Value", "V", "Blue", "B"), 2))
            current = self._output(combine, ("Color",), 0)
            final_node = combine

        green_magenta = clamp(
            ir.get("corona_green_magenta_tint", 0.0),
            -1.0, 1.0, 0.0)
        if abs(green_magenta) >= 1.0e-4:
            root_two = math.sqrt(2.0)
            exponent_rb = (
                (root_two / 2.0) * max(0.0, -green_magenta)
                + root_two * max(0.0, green_magenta)
                + 1.0 - abs(green_magenta))
            exponent_g = (
                root_two * max(0.0, -green_magenta)
                + (root_two / 2.0) * max(0.0, green_magenta)
                + 1.0 - abs(green_magenta))
            separate = self._new(
                "ShaderNodeSeparateColor", "Corona Color Correct: Green / Magenta")
            try:
                separate.mode = "RGB"
            except AttributeError:
                pass
            self._link(current, self._socket(separate.inputs, ("Color",), 0))
            corrected = []
            for index, (names, exponent_value) in enumerate(zip(
                    (("Red", "R"), ("Green", "G"), ("Blue", "B")),
                    (exponent_rb, exponent_g, exponent_rb))):
                channel = self._output(separate, names, index)
                sign = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Signed Power Sign")
                sign.operation = "SIGN"
                self._link(channel, sign.inputs[0])
                absolute = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Signed Power Absolute")
                absolute.operation = "ABSOLUTE"
                self._link(channel, absolute.inputs[0])
                power = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Green / Magenta Power")
                power.operation = "POWER"
                self._link(absolute.outputs[0], power.inputs[0])
                power.inputs[1].default_value = exponent_value
                signed = self._new(
                    "ShaderNodeMath", "Corona Color Correct: Signed Power")
                signed.operation = "MULTIPLY"
                self._link(sign.outputs[0], signed.inputs[0])
                self._link(power.outputs[0], signed.inputs[1])
                corrected.append(signed.outputs[0])
            combine = self._new(
                "ShaderNodeCombineColor", "Corona Color Correct: Green / Magenta")
            try:
                combine.mode = "RGB"
            except AttributeError:
                pass
            for index, (socket, names) in enumerate(zip(
                    corrected, (("Red", "R"), ("Green", "G"), ("Blue", "B")))):
                self._link(socket, self._socket(combine.inputs, names, index))
            current = self._output(combine, ("Color",), 0)
            final_node = combine

        # 6500 K is CoronaColorCorrect's neutral white-balance setting.  Keep
        # non-neutral values visible as metadata until an exact Corona spectral
        # white-balance evaluator is available; do not silently apply Blender's
        # physically different Blackbody node.
        temperature = clamp(
            ir.get("corona_temperature", 6500.0), 1000.0, 40000.0, 6500.0)
        if abs(temperature - 6500.0) > 1.0e-6:
            self.warnings.append(
                "CoronaColorCorrect temperature %.3g K is preserved as metadata" %
                temperature)

        contrast = clamp(
            ir.get("corona_contrast", 1.0), -1.0e6, 1.0e6, 1.0)
        if abs(contrast - 1.0) > 1.0e-10:
            current, final_node = scalar_curve(
                current, corona_color_correct_contrast, contrast,
                "Corona Color Correct: Contrast")

        gamma = clamp(
            ir.get("corona_gamma", ir.get("gamma", 1.0)),
            1.0e-8, 1.0e6, 1.0)
        if abs(gamma - 1.0) > 1.0e-10:
            gamma_node = self._new("ShaderNodeGamma", "Corona Color Correct: Gamma")
            self._link(current, self._socket(gamma_node.inputs, ("Color",), 0))
            # Corona evaluates color ** (1 / authored gamma); Blender's Gamma
            # socket is the direct exponent.
            self._set(gamma_node, ("Gamma",), 1.0 / gamma, 1)
            current = self._output(gamma_node, ("Color",), 0)
            final_node = gamma_node

        for key, value in (
                ("io_scene_max_corona_brightness", brightness),
                ("io_scene_max_corona_contrast", contrast),
                ("io_scene_max_corona_saturation", saturation_offset),
                ("io_scene_max_corona_exposure", exposure),
                ("io_scene_max_corona_gamma", gamma),
                ("io_scene_max_corona_hue", hue_degrees),
                ("io_scene_max_corona_temperature", temperature),
                ("io_scene_max_corona_green_magenta", green_magenta)):
            _property_set(final_node, key, value)
        return BuildResult(current, final_node, "color")

    def _color_correct(self, ir: Mapping[str, Any]) -> BuildResult:
        source_ir = _first(
            ir, ("input", "source", "map", "texture"),
            (0.8, 0.8, 0.8, 1.0))
        source = self._build(source_ir)
        role = _token(_first(ir, ("role", "semantic", "usage"), "color"))
        explicit_source_alpha = bool(
            isinstance(source_ir, Mapping)
            and normalize_kind(_first(
                source_ir, ("type", "kind", "class", "class_name"),
                "unknown")) == "image"
            and self._image_output_mode(source_ir) == "alpha")
        if source.semantic == "value" and explicit_source_alpha:
            # MAX Color Correction changes RGB but preserves the bitmap's
            # alpha.  TexCompMax alpha operators therefore need the raw alpha
            # socket, not a grayscale value run through RGB correction nodes.
            # A normal mask/factor using RGB intensity is different: its
            # authored Gamma/Gain/Channels corrections must still be applied.
            return source
        values = color_correct_values(ir)

        if (_token(ir.get("correction_order")) == "coronacolorcorrect"
                or _token(ir.get("source_type")) == "coronacolorcorrect"):
            return self._corona_color_correct(source, ir)

        source_socket = source.socket
        if _token(ir.get("correction_order")) in {
                "maxstandard", "gammahsvbright",
                "gammahsvbrightnesscontrast"}:
            source_socket, rewire_node = self._max_color_correct_rewire(
                source, ir)
        else:
            rewire_node = None
        tint = normalize_color(ir.get("tint", (1.0, 1.0, 1.0, 1.0)))
        gain = max(0.0, clamp(ir.get("gain", 1.0), -1.0e9, 1.0e9, 1.0))
        if tint[:3] != (1.0, 1.0, 1.0) or abs(gain - 1.0) > 1.0e-6:
            multiply = self._new("ShaderNodeMixRGB", "Color Correction: Tint / Gain")
            multiply.blend_type = "MULTIPLY"
            self._set(multiply, ("Fac", "Factor"), 1.0, 0)
            self._link(source_socket, self._socket(multiply.inputs, ("Color1", "A"), 1))
            self._set(multiply, ("Color2", "B"),
                      (tint[0] * gain, tint[1] * gain, tint[2] * gain, tint[3]), 2)
            source_socket = self._output(multiply, ("Color", "Result"), 0)
        if ir.get("invert"):
            invert = self._new("ShaderNodeInvert", "Color Correction: Invert")
            self._set(invert, ("Fac", "Factor"), 1.0, 0)
            self._link(source_socket, self._socket(invert.inputs, ("Color",), 1))
            source_socket = self._output(invert, ("Color",), 0)

        gamma = clamp(ir.get("gamma", 1.0), 1.0e-6, 100.0, 1.0)
        standard_order = _token(ir.get("correction_order")) in {
            "maxstandard", "gammahsvbright", "gammahsvbrightnesscontrast"}
        blender_gamma = (
            max_gamma_to_blender(gamma)
            if standard_order else gamma)

        def add_gamma(input_socket: Any) -> tuple[Any, Any]:
            gamma_node = self._new("ShaderNodeGamma", "Color Correction: Gamma")
            self._link(input_socket, self._socket(gamma_node.inputs, ("Color",), 0))
            # 3ds Max Color Correction evaluates x^(1/gamma), while Blender's
            # Gamma node evaluates x^Gamma.  Preserve the source value in the
            # label but feed its reciprocal to Blender.
            self._set(gamma_node, ("Gamma",), blender_gamma, 1)
            return self._output(gamma_node, ("Color",), 0), gamma_node

        def add_hsv(input_socket: Any, value: Optional[float] = None) -> tuple[Any, Any]:
            hsv_node = self._new(
                "ShaderNodeHueSaturation", "Color Correction: Hue / Saturation / Value")
            self._link(input_socket, self._socket(hsv_node.inputs, ("Color",), 4))
            self._set(hsv_node, ("Hue",), values["hue"], 0)
            self._set(hsv_node, ("Saturation",), values["saturation"], 1)
            self._set(
                hsv_node, ("Value",),
                values["value"] if value is None else value, 2)
            self._set(hsv_node, ("Fac", "Factor"),
                      clamp(ir.get("factor", 1.0), 0.0, 1.0, 1.0), 3)
            return self._output(hsv_node, ("Color",), 0), hsv_node

        def add_bright(input_socket: Any) -> tuple[Any, Any]:
            bright_node = self._new(
                "ShaderNodeBrightContrast", "Color Correction: Brightness / Contrast")
            self._link(input_socket, self._socket(bright_node.inputs, ("Color",), 0))
            self._set(bright_node, ("Bright", "Brightness"), values["brightness"], 1)
            self._set(bright_node, ("Contrast",), values["contrast"], 2)
            return self._output(bright_node, ("Color",), 0), bright_node

        final_node = rewire_node or source.node
        if standard_order:
            # MAX evaluates Color (Hue/Saturation) before Lightness. Standard
            # mode then uses Brightness/Contrast; Advanced mode instead uses
            # global RGB Gain/Gamma/Pivot/Lift followed by enabled R/G/B
            # controls.  Global Gain belongs before Gamma, not in HSV Value.
            source_socket, final_node = add_hsv(source_socket, value=1.0)
            lightness_mode = ir.get("lightness_mode")
            if lightness_mode is None:
                advanced = (
                    "global_gain" in ir
                    or "global_pivot" in ir
                    or "global_lift" in ir
                    or abs(gamma - 1.0) > 1.0e-8
                    or abs(values["value"] - 1.0) > 1.0e-8
                    or any(bool(value) for value in self._channel_values(
                        ir.get("channel_enabled"), False)))
            else:
                try:
                    advanced = int(lightness_mode) != 0
                except (TypeError, ValueError, OverflowError):
                    advanced = False
            if advanced:
                global_gain = ir.get("global_gain", values["value"])
                global_gamma = ir.get("global_gamma", gamma)
                source_socket, advanced_node = self._global_color_correct(
                    source_socket,
                    gain=global_gain,
                    gamma=global_gamma,
                    pivot=ir.get("global_pivot", 1.0),
                    lift=ir.get("global_lift", 0.0),
                )
                if advanced_node is not None:
                    final_node = advanced_node
                channel_socket = self._channel_color_correct(source_socket, ir)
                if channel_socket is not source_socket:
                    source_socket = channel_socket
                    final_node = getattr(source_socket, "node", final_node)
            else:
                source_socket, final_node = add_bright(source_socket)
        else:
            # Corona ColorCorrect uses Brightness/Contrast -> HSV -> Gamma.
            source_socket = self._channel_color_correct(source_socket, ir)
            source_socket, final_node = add_bright(source_socket)
            source_socket, final_node = add_hsv(source_socket)
            if abs(gamma - 1.0) > 1.0e-5:
                source_socket, final_node = add_gamma(source_socket)
        return BuildResult(source_socket, final_node, "color")

    def _normal(self, ir: Mapping[str, Any]) -> BuildResult:
        height_connected = bool(ir.get("height_connected", True))
        source = (self._child(
            ir, ("input", "source", "map", "texture"), 0.0)
            if height_connected else None)
        raw_strength = clamp(ir.get("strength", 1.0), -1.0e9, 1.0e9, 1.0)
        strength, normal_flip_red, normal_flip_green = (
            canonical_tangent_normal(
                raw_strength, ir.get("flip_red", False),
                ir.get("flip_green", False)))
        if _token(ir.get("mode", "normal")) == "bump":
            node = self._new("ShaderNodeBump", str(ir.get("name", "Bump")))
            if source is not None:
                self._link(
                    source.socket, self._socket(node.inputs, ("Height",), 2))
            # A V-Ray TexCompMax may combine an RGB tangent normal with a
            # grayscale bump.  The importer represents that explicitly with
            # ``normal_input`` so the normal vector is decoded first and then
            # chained into Bump.Normal.  Never feed TexCompMax arithmetic
            # directly into a shader Normal socket: Blender reduces it to a
            # scalar and the tangent-space information is lost.
            normal_ir = ir.get("normal_input")
            if normal_ir is not None:
                normal_source = self._build(normal_ir)
                self._link(
                    normal_source.socket,
                    self._socket(node.inputs, ("Normal",), 3))
            self._set(node, ("Strength",), strength, 0)
            bump_distance = abs(clamp(
                ir.get("distance", 0.001),
                -1.0e9, 1.0e9, 0.001))
            self._set(node, ("Distance",), bump_distance, 1)
            self._set(node, ("Filter Width",), max(
                0.0, clamp(ir.get("filter_width", 0.1), 0.0, 1.0e9, 0.1)), 2)
            node.invert = bool(ir.get("invert", False)) != (raw_strength < 0.0)
            _property_set(
                node, "io_scene_max_bump_multiplier",
                clamp(ir.get("source_bump_multiplier", raw_strength),
                      -1.0e9, 1.0e9, raw_strength))
            _property_set(
                node, "io_scene_max_bump_unit_distance",
                max(0.0, clamp(
                    ir.get("source_bump_unit_distance", 0.001),
                    -1.0e9, 1.0e9, 0.001)))
            _property_set(
                node, "io_scene_max_bump_effective_distance",
                bump_distance)
        else:
            source_socket = source.socket
            if normal_flip_red or normal_flip_green or ir.get("swap_red_green"):
                separate = self._new("ShaderNodeSeparateColor", "Corona Normal Channels")
                try:
                    separate.mode = "RGB"
                except AttributeError:
                    pass
                self._link(source_socket, self._socket(separate.inputs, ("Color",), 0))
                channels = [
                    self._output(separate, ("Red", "R"), 0),
                    self._output(separate, ("Green", "G"), 1),
                    self._output(separate, ("Blue", "B"), 2),
                ]
                if ir.get("swap_red_green"):
                    channels[0], channels[1] = channels[1], channels[0]
                for index, flag in enumerate(
                        (normal_flip_red, normal_flip_green, False)):
                    if flag:
                        invert = self._new("ShaderNodeMath", "Invert Normal Channel")
                        invert.operation = "SUBTRACT"
                        invert.inputs[0].default_value = 1.0
                        self._link(channels[index], invert.inputs[1])
                        channels[index] = invert.outputs[0]
                combine = self._new("ShaderNodeCombineColor", "Corona Normal Channels")
                try:
                    combine.mode = "RGB"
                except AttributeError:
                    pass
                for channel, names, index in zip(
                        channels, (("Red", "R"), ("Green", "G"), ("Blue", "B")), range(3)):
                    self._link(channel, self._socket(combine.inputs, names, index))
                source_socket = self._output(combine, ("Color",), 0)
            node = self._new("ShaderNodeNormalMap", str(ir.get("name", "Normal Map")))
            self._link(source_socket, self._socket(node.inputs, ("Color",), 1))
            self._set(node, ("Strength",), strength, 0)
            _property_set(
                node, "io_scene_max_normal_multiplier",
                clamp(ir.get("source_normal_multiplier", raw_strength),
                      -1.0e9, 1.0e9, raw_strength))
            space = str(ir.get("space", "TANGENT")).upper()
            if space in {"TANGENT", "OBJECT", "WORLD", "BLENDER_OBJECT", "BLENDER_WORLD"}:
                node.space = space
        normal_output = self._output(node, ("Normal",), 0)
        if ir.get("additional_bump_enabled") and ir.get("additional_bump") is not None:
            additional = self._build(ir.get("additional_bump"))
            bump = self._new("ShaderNodeBump", "Corona Additional Bump")
            self._link(additional.socket, self._socket(bump.inputs, ("Height",), 2))
            self._link(normal_output, self._socket(bump.inputs, ("Normal",), 3))
            additional_strength = clamp(
                ir.get("additional_bump_strength", 1.0), -1.0e9, 1.0e9, 1.0)
            self._set(bump, ("Strength",), abs(additional_strength), 0)
            additional_distance = abs(clamp(
                ir.get("additional_bump_distance", 0.001),
                -1.0e9, 1.0e9, 0.001))
            self._set(bump, ("Distance",), additional_distance, 1)
            self._set(bump, ("Filter Width",), max(0.0, clamp(
                ir.get("additional_bump_filter_width", 0.1),
                0.0, 1.0e9, 0.1)), 2)
            bump.invert = bool(ir.get(
                "additional_bump_invert", False)) != (additional_strength < 0.0)
            _property_set(
                bump, "io_scene_max_bump_multiplier",
                clamp(ir.get(
                    "source_additional_bump_multiplier",
                    additional_strength), -1.0e9, 1.0e9,
                    additional_strength))
            _property_set(
                bump, "io_scene_max_bump_unit_distance",
                max(0.0, clamp(ir.get(
                    "source_additional_bump_unit_distance", 0.001),
                    -1.0e9, 1.0e9, 0.001)))
            _property_set(
                bump, "io_scene_max_bump_effective_distance",
                additional_distance)
            return BuildResult(self._output(bump, ("Normal",), 0), bump, "normal")
        return BuildResult(normal_output, node, "normal")

    def _mask(self, ir: Mapping[str, Any]) -> BuildResult:
        """Reproduce the native MAX Mask map as colour times mask."""

        source = self._child(
            ir, ("input", "source", "map", "texture"),
            (0.8, 0.8, 0.8, 1.0))
        mask = self._child(ir, ("mask", "factor"), 1.0)
        mask_socket = mask.socket
        if bool(ir.get("invert", ir.get("mask_inverted", False))):
            invert = self._new("ShaderNodeInvert", "MAX Mask Invert")
            self._set(invert, ("Fac", "Factor"), 1.0, 0)
            self._link(mask_socket, self._socket(invert.inputs, ("Color",), 1))
            mask_socket = self._output(invert, ("Color",), 0)
        if source.semantic == "normal":
            # A raw RGB multiply would turn a decoded normal vector into a
            # colour and later make Blender coerce it to a scalar.  In the
            # normal domain, MAX's Mask map gates the authored perturbation:
            # interpolate between the flat surface normal and the decoded
            # Normal Map/Bump result using the same mask instead.
            normal_mix = self._new("ShaderNodeMix", "MAX Normal Mask")
            try:
                normal_mix.data_type = "VECTOR"
                normal_mix.clamp_factor = True
            except (AttributeError, TypeError, ValueError):
                pass
            def socket_by_identifier(identifier: str, fallback: int):
                return next((item for item in normal_mix.inputs
                             if getattr(item, "identifier", "") == identifier),
                            normal_mix.inputs[fallback])
            factor_input = socket_by_identifier("Factor_Float", 0)
            first_input = socket_by_identifier("A_Vector", 4)
            second_input = socket_by_identifier("B_Vector", 5)
            result_output = next((item for item in normal_mix.outputs
                                  if getattr(item, "identifier", "") == "Result_Vector"),
                                 normal_mix.outputs[1])
            self._link(mask_socket, factor_input)
            flat_ir = ir.get("normal_flat_input")
            if flat_ir is None:
                first_input.default_value = (0.0, 0.0, 1.0)
            else:
                flat_source = self._build(flat_ir)
                self._link(flat_source.socket, first_input)
            self._link(source.socket, second_input)
            return BuildResult(result_output, normal_mix, "normal")
        multiply = self._new("ShaderNodeMixRGB", "MAX Mask")
        multiply.blend_type = "MULTIPLY"
        self._set(multiply, ("Fac", "Factor"), 1.0, 0)
        self._link(source.socket,
                   self._socket(multiply.inputs, ("Color1", "A"), 1))
        self._link(mask_socket,
                   self._socket(multiply.inputs, ("Color2", "B"), 2))
        return BuildResult(
            self._output(multiply, ("Color", "Result"), 0),
            multiply, "color")

    def _rgb_tint(self, ir: Mapping[str, Any]) -> BuildResult:
        """Tint each source RGB channel with MAX's three colour swatches."""

        source = self._child(
            ir, ("input", "source", "map", "texture"),
            (1.0, 1.0, 1.0, 1.0))
        separate = self._new("ShaderNodeSeparateColor", "MAX RGB Tint Channels")
        try:
            separate.mode = "RGB"
        except AttributeError:
            pass
        self._link(source.socket, self._socket(separate.inputs, ("Color",), 0))
        tint_values = (
            normalize_color(ir.get("red", (1.0, 0.0, 0.0, 1.0)))[:3],
            normalize_color(ir.get("green", (0.0, 1.0, 0.0, 1.0)))[:3],
            normalize_color(ir.get("blue", (0.0, 0.0, 1.0, 1.0)))[:3],
        )
        scaled = []
        for index, (names, tint) in enumerate(zip(
                (("Red", "R"), ("Green", "G"), ("Blue", "B")),
                tint_values)):
            node = self._new("ShaderNodeVectorMath", "MAX RGB Tint")
            node.operation = "SCALE"
            self._set(node, ("Vector",), tint, 0)
            self._link(
                self._output(separate, names, index),
                self._socket(node.inputs, ("Scale",), 3))
            scaled.append(self._output(node, ("Vector",), 0))
        first_add = self._new("ShaderNodeVectorMath", "MAX RGB Tint Add")
        first_add.operation = "ADD"
        self._link(scaled[0], self._socket(first_add.inputs, ("Vector",), 0))
        self._link(scaled[1], self._socket(first_add.inputs, ("Vector",), 1))
        final_add = self._new("ShaderNodeVectorMath", "MAX RGB Tint Add")
        final_add.operation = "ADD"
        self._link(self._output(first_add, ("Vector",), 0),
                   self._socket(final_add.inputs, ("Vector",), 0))
        self._link(scaled[2], self._socket(final_add.inputs, ("Vector",), 1))
        return BuildResult(
            self._output(final_add, ("Vector",), 0), final_add, "color")

    def _checker(self, ir: Mapping[str, Any]) -> BuildResult:
        first = self._child(
            ir, ("a", "color1", "map1"), (0.0, 0.0, 0.0, 1.0))
        second = self._child(
            ir, ("b", "color2", "map2"), (1.0, 1.0, 1.0, 1.0))
        checker = self._new("ShaderNodeTexChecker", "MAX Checker")
        coordinate, coordinate_key, _override = self._coordinate_source("UV")
        scale = ir.get("uv_scale", ir.get("scale", (1.0, 1.0, 1.0)))
        offset = ir.get("uv_offset", (0.0, 0.0, 0.0))
        rotation = clamp(ir.get("rotation", 0.0), -1.0e9, 1.0e9, 0.0)
        try:
            scale3 = tuple(float(item) for item in scale[:3])
            offset3 = tuple(float(item) for item in offset[:3])
        except (TypeError, ValueError):
            value = clamp(scale, 1.0e-6, 1.0e6, 1.0)
            scale3 = (value, value, value)
            offset3 = (0.0, 0.0, 0.0)
        while len(scale3) < 3:
            scale3 += (1.0,)
        while len(offset3) < 3:
            offset3 += (0.0,)
        mapping_input = coordinate
        mapping_location = offset3
        mapping_rotation = (0.0, 0.0, rotation)
        if bool(ir.get("standard_uvgen", False)):
            centre = self._new("ShaderNodeVectorMath", "MAX Checker UV Centre")
            centre.operation = "SUBTRACT"
            centre.inputs[1].default_value = (0.5, 0.5, 0.0)
            self._link(coordinate, centre.inputs[0])
            rotate = self._new("ShaderNodeVectorRotate", "MAX Checker UV Rotation")
            try:
                rotate.rotation_type = "Z_AXIS"
                rotate.invert = False
            except (AttributeError, TypeError, ValueError):
                pass
            rotate.inputs[3].default_value = rotation
            self._link(self._output(centre, ("Vector",), 0), rotate.inputs[0])
            mapping_input = self._output(rotate, ("Vector",), 0)
            mapping_location = (
                0.5 - offset3[0], 0.5 - offset3[1], -offset3[2])
            mapping_rotation = (0.0, 0.0, 0.0)
        mapping = self._new("ShaderNodeMapping", "MAX Checker Mapping")
        mapping["io_scene_max_mapping_key"] = repr((
            "CHECKER", coordinate_key, offset3, rotation, scale3))
        self._link(mapping_input, self._socket(mapping.inputs, ("Vector",), 0))
        self._set(mapping, ("Location",), mapping_location, 1)
        self._set(mapping, ("Rotation",), mapping_rotation, 2)
        self._set(mapping, ("Scale",), scale3, 3)
        self._link(self._output(mapping, ("Vector",), 0),
                   self._socket(checker.inputs, ("Vector",), 0))
        self._link(first.socket, self._socket(checker.inputs, ("Color1",), 1))
        self._link(second.socket, self._socket(checker.inputs, ("Color2",), 2))
        self._set(checker, ("Scale",), 2.0, 3)
        soften = clamp(ir.get("soften", 0.0), 0.0, 1.0, 0.0)
        result_socket = self._output(checker, ("Color",), 0)
        result_node = checker
        if soften > 1.0e-8:
            average = self._new("ShaderNodeMixRGB", "MAX Checker Average")
            self._set(average, ("Fac", "Factor"), 0.5, 0)
            self._link(first.socket, self._socket(
                average.inputs, ("Color1", "A"), 1))
            self._link(second.socket, self._socket(
                average.inputs, ("Color2", "B"), 2))
            softened = self._new("ShaderNodeMixRGB", "MAX Checker Soften")
            self._set(softened, ("Fac", "Factor"), soften, 0)
            self._link(result_socket, self._socket(
                softened.inputs, ("Color1", "A"), 1))
            self._link(self._output(average, ("Color", "Result"), 0),
                       self._socket(softened.inputs, ("Color2", "B"), 2))
            result_socket = self._output(softened, ("Color", "Result"), 0)
            result_node = softened
        result_node["io_scene_max_checker_soften"] = soften
        return BuildResult(result_socket, result_node, "color")

    def _tiles(self, ir: Mapping[str, Any]) -> BuildResult:
        """Expand native 3ds Max Tiles/Bricks as a Blender Brick graph."""

        tile = self._child(
            ir, ("tile", "brick", "color1", "map1"),
            (0.65, 0.3, 0.2, 1.0))
        mortar = self._child(
            ir, ("mortar", "grout", "color2", "map2"),
            (0.83, 0.77, 0.72, 1.0))

        # MAX's Fade Variance desaturates a randomized subset of tiles. The
        # Brick node already makes a stable per-cell choice between Color1 and
        # Color2, so a desaturated copy of the authored tile input preserves
        # that behaviour without baking the procedural texture.
        fade = clamp(ir.get("fade_variance", 0.05), 0.0, 1.0, 0.05)
        faded = tile.socket
        if fade > 1.0e-8:
            desaturate = self._new("ShaderNodeHueSaturation", "MAX Tiles Fade")
            self._set(desaturate, ("Hue",), 0.5, 0)
            self._set(desaturate, ("Saturation",), 1.0 - fade, 1)
            self._set(desaturate, ("Value",), 1.0, 2)
            self._set(desaturate, ("Fac", "Factor"), 1.0, 3)
            self._link(tile.socket, self._socket(
                desaturate.inputs, ("Color",), 4))
            faded = self._output(desaturate, ("Color",), 0)

        brick = self._new("ShaderNodeTexBrick", "MAX Tiles")
        self._link(tile.socket, self._socket(
            brick.inputs, ("Color1", "Color 1"), 1))
        self._link(faded, self._socket(
            brick.inputs, ("Color2", "Color 2"), 2))
        self._link(mortar.socket, self._socket(
            brick.inputs, ("Mortar",), 3))

        horizontal = max(1.0e-6, abs(clamp(
            ir.get("horizontal_count", 3.0),
            -1.0e6, 1.0e6, 3.0)))
        vertical = max(1.0e-6, abs(clamp(
            ir.get("vertical_count", 8.0),
            -1.0e6, 1.0e6, 8.0)))
        # Blender's Brick texture exposes one overall Scale plus relative
        # Brick Width / Row Height.  MAX exposes the number of tiles per UV
        # row and column.  Use the horizontal count as the visible overall
        # scale and encode the independent vertical count in Row Height:
        #
        #     horizontal / 1                 == horizontal_count
        #     horizontal / (horizontal / v) == vertical_count
        #
        # The old Scale=1, Width=1/h form was mathematically fragile inside
        # nested Tile Maps and left the user-facing Scale socket unrelated to
        # the authored MAX value (3.3 and 66 in AI28_05).
        texture_scale = horizontal
        brick_width = 1.0
        row_height = horizontal / vertical
        horizontal_gap = max(0.0, clamp(
            ir.get("horizontal_gap", 1.0), 0.0, 100.0, 1.0))
        vertical_gap = max(0.0, clamp(
            ir.get("vertical_gap", 1.0), 0.0, 100.0, 1.0))
        # MAX gap controls are percentages of the complete mapped texture,
        # not percentages of each tile. Blender evaluates Mortar Size after
        # its Scale input, so convert each UV-space gap into that scaled local
        # domain. Brick has only one mortar socket; averaging preserves equal
        # H/V gaps exactly and is the closest representation when unlocked
        # MAX gaps differ.
        mortar_size = texture_scale * 0.5 * (
            horizontal_gap / 100.0 + vertical_gap / 100.0)
        roughness = max(0.0, clamp(
            ir.get("edge_roughness", 0.0), 0.0, 100.0, 0.0))
        self._set(brick, ("Scale",), texture_scale)
        self._set(brick, ("Mortar Size",), mortar_size)
        self._set(brick, ("Mortar Smooth",),
                  mortar_size * roughness / 100.0)
        self._set(brick, ("Bias",), 0.0)
        self._set(brick, ("Brick Width",), brick_width)
        self._set(brick, ("Row Height",), row_height)

        brick_type = int(clamp(
            ir.get("brick_type", 1), 0.0, 7.0, 1.0))
        line_shift = clamp(
            ir.get("line_shift", 0.0), -100.0, 100.0, 0.0)
        # MAX Custom Tiles (type 0) stores Line Shift as a separate pattern
        # control; it is not Blender Brick's alternating-row Offset. Mapping
        # it directly produced a false half-brick stagger in materials such
        # as AI28_05_pillow_white. Stack presets likewise have no stagger.
        # Only the authored running-bond presets use Blender's row offset.
        if brick_type in {0, 5, 7}:
            offset = 0.0
        elif brick_type in {1, 2, 3, 4, 6}:
            offset = 0.5
        else:
            offset = line_shift
        try:
            brick.offset = float(offset)
            brick.offset_frequency = 2
            brick.squash = 1.0
            brick.squash_frequency = 2
        except (AttributeError, TypeError, ValueError):
            pass

        coordinate, coordinate_key, _override = self._coordinate_source("UV")
        scale = ir.get("uv_scale", (1.0, 1.0, 1.0))
        offset3 = ir.get("uv_offset", (0.0, 0.0, 0.0))
        rotation = clamp(ir.get("rotation", 0.0), -1.0e9, 1.0e9, 0.0)
        try:
            scale3 = tuple(float(scale[index]) for index in range(3))
            location3 = tuple(float(offset3[index]) for index in range(3))
        except (IndexError, TypeError, ValueError, OverflowError):
            scale3 = (1.0, 1.0, 1.0)
            location3 = (0.0, 0.0, 0.0)
        mapping_input = coordinate
        mapping_location = location3
        if bool(ir.get("standard_uvgen", False)):
            centre = self._new("ShaderNodeVectorMath", "MAX Tiles UV Centre")
            centre.operation = "SUBTRACT"
            centre.inputs[1].default_value = (0.5, 0.5, 0.0)
            self._link(coordinate, centre.inputs[0])
            rotate = self._new("ShaderNodeVectorRotate", "MAX Tiles UV Rotation")
            try:
                rotate.rotation_type = "Z_AXIS"
                rotate.invert = False
            except (AttributeError, TypeError, ValueError):
                pass
            rotate.inputs[3].default_value = rotation
            self._link(self._output(centre, ("Vector",), 0), rotate.inputs[0])
            mapping_input = self._output(rotate, ("Vector",), 0)
            mapping_location = (
                0.5 - location3[0], 0.5 - location3[1], -location3[2])
        mapping = self._new("ShaderNodeMapping", "MAX Tiles Mapping")
        mapping["io_scene_max_mapping_key"] = repr((
            "TILES", coordinate_key, location3, rotation, scale3))
        self._link(mapping_input, self._socket(mapping.inputs, ("Vector",), 0))
        self._set(mapping, ("Location",), mapping_location, 1)
        self._set(mapping, ("Rotation",), (0.0, 0.0, 0.0), 2)
        self._set(mapping, ("Scale",), scale3, 3)
        self._link(self._output(mapping, ("Vector",), 0),
                   self._socket(brick.inputs, ("Vector",), 0))

        metadata = {
            "horizontal_count": horizontal,
            "vertical_count": vertical,
            "texture_scale": texture_scale,
            "horizontal_gap": horizontal_gap,
            "vertical_gap": vertical_gap,
            "line_shift": line_shift,
            "random_shift": clamp(
                ir.get("random_shift", 0.0), 0.0, 100.0, 0.0),
            "color_variance": clamp(
                ir.get("color_variance", 0.0), 0.0, 100.0, 0.0),
            "fade_variance": fade,
            "edge_roughness": roughness,
            "random_seed": int(clamp(
                ir.get("random_seed", 16870), -2147483648.0,
                2147483647.0, 16870.0)),
            "brick_type": brick_type,
            "blender_offset": offset,
            "tile_map_enabled": bool(ir.get("tile_map_enabled", False)),
            "mortar_map_enabled": bool(ir.get("mortar_map_enabled", False)),
        }
        for key, value in metadata.items():
            _property_set(brick, "io_scene_max_tiles_" + key, value)
        return BuildResult(
            self._output(brick, ("Color",), 0), brick, "color")

    def _mix(self, ir: Mapping[str, Any]) -> BuildResult:
        if bool(ir.get("blender_principled_metal_mix", False)):
            factor = self._build(_first(ir, ("factor", "mask"), 0.0))
            first_value = _first(
                ir, ("a", "color1", "background"),
                (0.0, 0.0, 0.0, 1.0))
            second_value = _first(
                ir, ("b", "color2", "foreground"),
                (1.0, 1.0, 1.0, 1.0))
            try:
                node = self._new(
                    "ShaderNodeMix", str(ir.get("name", "Mix")))
                node.data_type = "RGBA"
                node.blend_type = "MIX"
                node.clamp_factor = True
                node.clamp_result = False
                factor_input = node.inputs[0]
                first_input = node.inputs[6]
                second_input = node.inputs[7]
                result_output = node.outputs[2]
            except (AttributeError, IndexError, RuntimeError, TypeError):
                # Blender versions without the typed Mix node retain the same
                # graph semantics through the legacy colour Mix node.
                node = self._new(
                    "ShaderNodeMixRGB", str(ir.get("name", "Mix")))
                node.blend_type = "MIX"
                factor_input = self._socket(
                    node.inputs, ("Fac", "Factor"), 0)
                first_input = self._socket(
                    node.inputs, ("Color1", "A"), 1)
                second_input = self._socket(
                    node.inputs, ("Color2", "B"), 2)
                result_output = self._output(
                    node, ("Color", "Result"), 0)
            self._link(factor.socket, factor_input)
            if (isinstance(first_value, Sequence) and not isinstance(
                    first_value, (str, bytes, bytearray))):
                first_input.default_value = normalize_color(first_value)
            else:
                self._link(self._build(first_value).socket, first_input)
            if (isinstance(second_value, Sequence) and not isinstance(
                    second_value, (str, bytes, bytearray))):
                second_input.default_value = normalize_color(second_value)
            else:
                self._link(self._build(second_value).socket, second_input)
            node["io_scene_max_vray_metal_color_mix"] = True
            return BuildResult(result_output, node, "color")

        first = self._child(ir, ("a", "color1", "background"), (0.0, 0.0, 0.0, 1.0))
        second = self._child(ir, ("b", "color2", "foreground"), (1.0, 1.0, 1.0, 1.0))

        def corona_prepared(result: BuildResult, prefix: str) -> BuildResult:
            """Apply CoronaMix's per-input multiplier and offset."""

            multiplier = clamp(
                ir.get(f"{prefix}_multiplier", 1.0),
                -1.0e6, 1.0e6, 1.0)
            offset = clamp(
                ir.get(f"{prefix}_offset", 0.0),
                -1.0e6, 1.0e6, 0.0) / 10.0
            current = result
            if abs(multiplier - 1.0) > 1.0e-7:
                scale = self._new(
                    "ShaderNodeVectorMath", "CoronaMix: Input Multiplier")
                scale.operation = "SCALE"
                self._link(current.socket, scale.inputs[0])
                self._set(scale, ("Scale",), multiplier, 3)
                current = BuildResult(
                    self._output(scale, ("Vector",), 0), scale, "color")
            if abs(offset) > 1.0e-7:
                subtract = self._new(
                    "ShaderNodeVectorMath", "CoronaMix: Input Offset")
                subtract.operation = "SUBTRACT"
                self._link(current.socket, subtract.inputs[0])
                subtract.inputs[1].default_value = (offset, offset, offset)
                current = BuildResult(
                    self._output(subtract, ("Vector",), 0), subtract,
                    "color")
            return current

        is_corona_mix = "corona_operation" in ir
        if is_corona_mix:
            # Corona calls these originalBottom/top after this preparation;
            # the final Mix Amount interpolates from the prepared bottom.
            first = corona_prepared(first, "a")
            second = corona_prepared(second, "b")
        factor_value = _first(ir, ("factor", "mask"), 0.5)
        factor = self._build(factor_value)
        factor_socket = factor.socket
        if bool(ir.get("mix_curve_enabled", ir.get("use_curve", False))):
            lower = clamp(
                ir.get("mix_curve_lower", ir.get("lower", 0.3)),
                -1.0e6, 1.0e6, 0.3)
            upper = clamp(
                ir.get("mix_curve_upper", ir.get("upper", 0.7)),
                -1.0e6, 1.0e6, 0.7)
            # Native MAX Standard Mix uses exactly the cubic smoothstep
            # t*t*(3-2*t) between its Lower and Upper transition limits.
            # Blender's Map Range SMOOTHSTEP is the same operation and keeps
            # the factor scalar instead of colour-correcting the two maps.
            curve = self._new("ShaderNodeMapRange", "Mix: Curve")
            try:
                curve.interpolation_type = "SMOOTHSTEP"
                curve.clamp = True
            except (AttributeError, TypeError, ValueError):
                pass
            self._link(factor_socket, self._socket(curve.inputs, ("Value",), 0))
            self._set(curve, ("From Min",), lower, 1)
            self._set(curve, ("From Max",), upper, 2)
            self._set(curve, ("To Min",), 0.0, 3)
            self._set(curve, ("To Max",), 1.0, 4)
            curve["io_scene_max_mix_curve"] = True
            curve["io_scene_max_mix_curve_lower"] = lower
            curve["io_scene_max_mix_curve_upper"] = upper
            factor_socket = self._output(curve, ("Result", "Value"), 0)
        blend_type = self._blend_type(
            ir.get("blend", ir.get("blend_type", "MIX")))

        # CoronaMix optionally performs the blend operation in an approximate
        # gamma-2.2 space, converts only the operation result back to linear,
        # and then applies Mix Amount against the original prepared Bottom.
        # A single Blender Soft Light/Mix node blends in the wrong space and
        # made velvet composites much too pale.
        if (is_corona_mix and bool(ir.get("mix_in_srgb", False))
                and blend_type != "MIX"):
            operation_inputs = []
            for source, label in (
                    (first, "CoronaMix: Bottom to sRGB"),
                    (second, "CoronaMix: Top to sRGB")):
                gamma = self._new("ShaderNodeGamma", label)
                self._link(source.socket, self._socket(
                    gamma.inputs, ("Color",), 0))
                self._set(gamma, ("Gamma",), 1.0 / 2.2, 1)
                operation_inputs.append(BuildResult(
                    self._output(gamma, ("Color",), 0), gamma, "color"))

            operation = self._new(
                "ShaderNodeMixRGB", "CoronaMix: Blend Operation")
            try:
                operation.blend_type = blend_type
            except (AttributeError, TypeError):
                operation.blend_type = "MIX"
                self.warnings.append(
                    f"Unsupported CoronaMix blend type: {blend_type}")
            operation.inputs[0].default_value = 1.0
            self._link(operation_inputs[0].socket,
                       self._socket(operation.inputs, ("Color1", "A"), 1))
            self._link(operation_inputs[1].socket,
                       self._socket(operation.inputs, ("Color2", "B"), 2))

            linear = self._new(
                "ShaderNodeGamma", "CoronaMix: Result to Linear")
            self._link(self._output(operation, ("Color", "Result"), 0),
                       self._socket(linear.inputs, ("Color",), 0))
            self._set(linear, ("Gamma",), 2.2, 1)

            node = self._new(
                "ShaderNodeMixRGB", str(ir.get("name", "CoronaMix")))
            node.blend_type = "MIX"
            self._link(factor_socket,
                       self._socket(node.inputs, ("Fac", "Factor"), 0))
            self._link(first.socket,
                       self._socket(node.inputs, ("Color1", "A"), 1))
            self._link(self._output(linear, ("Color",), 0),
                       self._socket(node.inputs, ("Color2", "B"), 2))
            result = BuildResult(
                self._output(node, ("Color", "Result"), 0), node, "color")
            if bool(ir.get("texture_output_present", False)):
                result = self._apply_texture_output(result, ir)
            return result

        node = self._new("ShaderNodeMixRGB", str(ir.get("name", "Mix")))
        try:
            node.blend_type = blend_type
        except (AttributeError, TypeError):
            self.warnings.append(f"Unsupported blend type: {blend_type}")
        self._link(factor_socket, self._socket(node.inputs, ("Fac", "Factor"), 0))
        self._link(first.socket, self._socket(node.inputs, ("Color1", "A"), 1))
        self._link(second.socket, self._socket(node.inputs, ("Color2", "B"), 2))
        result = BuildResult(
            self._output(node, ("Color", "Result"), 0), node, "color")
        if bool(ir.get("texture_output_present", False)):
            result = self._apply_texture_output(result, ir)
        return result

    def _multi_map(self, ir: Mapping[str, Any]) -> BuildResult:
        """Select CoronaMultiMap/VRayMultiSubTex entries per object.

        Blender has no shader input for MAX face/object G-Buffer IDs.  Object
        Info Random is the closest stable native value for the random modes;
        all entries and their saved frequencies remain represented instead of
        silently passing through only the first map.
        """

        raw_items = _first(ir, ("items", "maps", "inputs"), ())
        if not isinstance(raw_items, Sequence) or isinstance(
                raw_items, (str, bytes, bytearray)):
            raw_items = (raw_items,) if raw_items is not None else ()
        entries = []
        for index, raw_item in enumerate(raw_items):
            if isinstance(raw_item, Mapping) and any(
                    name in raw_item for name in
                    ("input", "map", "texture", "source")):
                enabled = bool(raw_item.get("enabled", True))
                child = _first(
                    raw_item, ("input", "map", "texture", "source"), None)
                weight = clamp(
                    raw_item.get("weight", raw_item.get("frequency", 1.0)),
                    0.0, 1.0e9, 1.0)
            else:
                enabled = True
                child = raw_item
                weight = 1.0
            if enabled and child is not None and weight > 0.0:
                entries.append((self._build(child), weight, index))
        if not entries:
            fallback = _first(ir, ("default", "fallback"),
                              (0.5, 0.5, 0.5, 1.0))
            self.warnings.append(
                "%s has no enabled entries" %
                str(ir.get("source_type", "Multi Map")))
            return self._build(fallback)
        if len(entries) == 1:
            return entries[0][0]

        object_info = self._new("ShaderNodeObjectInfo", "MAX Multi Map Selector")
        selector = self._output(object_info, ("Random",), 5)
        seed = clamp(ir.get("seed", 0), -1.0e9, 1.0e9, 0.0)
        if abs(seed) > 1.0e-8:
            add = self._new("ShaderNodeMath", "MAX Multi Map Seed")
            add.operation = "ADD"
            self._link(selector, self._socket(add.inputs, ("Value",), 0))
            self._set(add, ("Value",), seed * 0.61803398875, 1)
            fract = self._new("ShaderNodeMath", "MAX Multi Map Seed")
            fract.operation = "FRACT"
            self._link(self._output(add, ("Value",), 0),
                       self._socket(fract.inputs, ("Value",), 0))
            selector = self._output(fract, ("Value",), 0)

        total = sum(item[1] for item in entries)
        current = entries[0][0]
        cumulative = entries[0][1]
        final_node = current.node
        for built, weight, original_index in entries[1:]:
            threshold = cumulative / total
            compare = self._new("ShaderNodeMath", "MAX Multi Map Slot")
            compare.operation = "GREATER_THAN"
            self._link(selector, self._socket(compare.inputs, ("Value",), 0))
            self._set(compare, ("Value",), threshold, 1)
            mix = self._new("ShaderNodeMixRGB", "MAX Multi Map")
            self._link(self._output(compare, ("Value",), 0),
                       self._socket(mix.inputs, ("Fac", "Factor"), 0))
            self._link(current.socket,
                       self._socket(mix.inputs, ("Color1", "A"), 1))
            self._link(built.socket,
                       self._socket(mix.inputs, ("Color2", "B"), 2))
            mix["io_scene_max_multi_map_slot"] = int(original_index)
            current = BuildResult(
                self._output(mix, ("Color", "Result"), 0), mix, "color")
            final_node = mix
            cumulative += weight
        final_node["io_scene_max_multi_map"] = True
        final_node["io_scene_max_multi_map_count"] = len(entries)
        final_node["io_scene_max_multi_map_mode"] = str(
            ir.get("mode", "object_random"))
        return current

    def _vertex_color(self, ir: Mapping[str, Any]) -> BuildResult:
        layer_name = str(_first(ir, ("layer_name", "attribute_name", "layer"), "Col") or "Col")
        try:
            node = self._new("ShaderNodeVertexColor", str(ir.get("name", "Vertex Color")))
            node.layer_name = layer_name
        except (RuntimeError, TypeError):
            # ShaderNodeVertexColor is preferred in Blender 5.2, but Attribute
            # provides equivalent Color Attribute lookup on older/newer builds.
            node = self._new("ShaderNodeAttribute", str(ir.get("name", "Color Attribute")))
            try:
                node.attribute_name = layer_name
                node.attribute_type = "GEOMETRY"
            except (AttributeError, TypeError):
                pass

        mode = self._image_output_mode(ir)
        if mode == "alpha":
            return BuildResult(self._output(node, ("Alpha",), 1), node, "value")
        color = self._output(node, ("Color",), 0)
        if mode == "value":
            rgb_to_bw = self._new("ShaderNodeRGBToBW", "Vertex Color Intensity")
            self._link(color, self._socket(rgb_to_bw.inputs, ("Color",), 0))
            return BuildResult(self._output(rgb_to_bw, ("Val", "Value"), 0), rgb_to_bw, "value")
        return BuildResult(color, node, "color")

    @staticmethod
    def _blend_type(value: Any) -> str:
        blend = str(value or "MIX").upper().replace(" ", "_")
        aliases = {
            "NORMAL": "MIX",
            "AVERAGE": "MIX",
            "COLOR_BURN": "BURN",
            "COLOR_DODGE": "DODGE",
            "LINEAR_DODGE": "ADD",
        }
        return aliases.get(blend, blend)

    def _composite_factor(self, mask_ir: Any, opacity: Any, label: str) -> BuildResult:
        try:
            opacity_value = float(opacity)
        except (TypeError, ValueError, OverflowError):
            opacity_value = 1.0
        if opacity_value > 1.0 and opacity_value <= 100.0:
            opacity_value /= 100.0
        opacity_value = clamp(opacity_value, 0.0, 1.0, 1.0)
        if mask_ir is None:
            return self._value(opacity_value, f"{label}: Opacity")

        mask = self._build(mask_ir)
        if abs(opacity_value - 1.0) <= 1.0e-6:
            return mask
        multiply = self._new("ShaderNodeMath", f"{label}: Mask x Opacity")
        multiply.operation = "MULTIPLY"
        # Both Math inputs are named "Value".  Address them by index so the
        # opacity does not accidentally become the unused default of the
        # linked mask socket (which left Blender's 0.5 default active).
        multiply.inputs[0].default_value = opacity_value
        self._link(mask.socket, multiply.inputs[1])
        return BuildResult(self._output(multiply, ("Value",), 0), multiply, "value")

    def _composite(self, ir: Mapping[str, Any]) -> BuildResult:
        raw_layers = _first(ir, ("layers", "inputs", "maps"), ())
        if not isinstance(raw_layers, Sequence) or isinstance(raw_layers, (str, bytes, bytearray)):
            raw_layers = (raw_layers,) if raw_layers is not None else ()
        factors = ir.get("factors", ())
        blends = ir.get("blends", ())
        enabled_values = ir.get("enabled", ir.get("enableds", ()))
        if not isinstance(factors, Sequence) or isinstance(factors, (str, bytes, bytearray)):
            factors = ()
        if not isinstance(blends, Sequence) or isinstance(blends, (str, bytes, bytearray)):
            blends = ()
        if not isinstance(enabled_values, Sequence) or isinstance(enabled_values, (str, bytes, bytearray)):
            enabled_values = ()

        current: Optional[BuildResult] = None
        for index, raw_layer in enumerate(raw_layers):
            if isinstance(raw_layer, Mapping) and any(
                    key in raw_layer for key in ("input", "map", "texture", "source")):
                child_ir = _first(raw_layer, ("input", "map", "texture", "source"), None)
                mask_ir = raw_layer.get("mask")
                opacity = raw_layer.get("opacity", raw_layer.get("factor", 1.0))
                blend_value = raw_layer.get("blend", raw_layer.get("blend_type", "MIX"))
                enabled = bool(raw_layer.get("enabled", True))
            else:
                child_ir = raw_layer
                mask_ir = None
                opacity = factors[index] if index < len(factors) else 1.0
                blend_value = blends[index] if index < len(blends) else "MIX"
                enabled = bool(enabled_values[index]) if index < len(enabled_values) else True
            if not enabled or child_ir is None:
                continue

            layer = self._build(child_ir)
            if current is None:
                current = layer
                continue

            label = f"Composite Layer {index + 1}"
            factor = self._composite_factor(mask_ir, opacity, label)
            blend = self._blend_type(blend_value)
            vector_normal_mix = (
                current.semantic == "normal"
                and layer.semantic == "normal"
                and blend == "MIX")
            if vector_normal_mix:
                mix = self._new("ShaderNodeMix", label)
                mix.data_type = "VECTOR"
                self._link(factor.socket, mix.inputs[0])
                self._link(current.socket, mix.inputs[4])
                self._link(layer.socket, mix.inputs[5])
                current = BuildResult(mix.outputs[1], mix, "normal")
                continue
            mix = self._new("ShaderNodeMixRGB", label)
            try:
                mix.blend_type = blend
            except (AttributeError, TypeError):
                mix.blend_type = "MIX"
                self.warnings.append(f"Unsupported composite blend type: {blend}")
            self._link(factor.socket, self._socket(mix.inputs, ("Fac", "Factor"), 0))
            self._link(current.socket, self._socket(mix.inputs, ("Color1", "A"), 1))
            self._link(layer.socket, self._socket(mix.inputs, ("Color2", "B"), 2))
            current = BuildResult(self._output(mix, ("Color", "Result"), 0), mix, "color")

        if current is None:
            self.warnings.append("Composite map has no enabled input layers")
            return self._constant_color(ir.get("fallback", (0.8, 0.8, 0.8, 1.0)), "Empty Composite")
        return current

    def _falloff(self, ir: Mapping[str, Any]) -> BuildResult:
        explicit_map_schema = any(
            key in ir for key in (
                "map1", "map2", "map1_amount", "map2_amount",
                "map1_on", "map2_on",
            )
        )

        def side_result(index: int, default: Any) -> BuildResult:
            if not explicit_map_schema:
                legacy_names = (
                    ("a", "color1", "front", "perpendicular")
                    if index == 1 else
                    ("b", "color2", "side", "parallel")
                )
                return self._child(ir, legacy_names, default)

            color_names = (
                ("color1", "front", "perpendicular")
                if index == 1 else
                ("color2", "side", "parallel")
            )
            map_names = (
                ("map1", "map_a", "texture1")
                if index == 1 else
                ("map2", "map_b", "texture2")
            )
            amount_names = (
                ("map1_amount", "amount_a", "map1Amount")
                if index == 1 else
                ("map2_amount", "amount_b", "map2Amount")
            )
            enabled_names = (
                ("map1_on", "map1_enabled", "map1On")
                if index == 1 else
                ("map2_on", "map2_enabled", "map2On")
            )

            base = self._child(ir, color_names, default)
            map_ir = _first(ir, map_names)
            enabled = bool(_first(ir, enabled_names, map_ir is not None))
            if map_ir is None or not enabled:
                return base

            mapped = self._build(map_ir)
            raw_amount = _first(ir, amount_names, 1.0)
            try:
                amount = float(raw_amount)
            except (TypeError, ValueError):
                amount = 1.0
            # Direct MAX-style IR may expose percentages while the native
            # parser stores normalized factors.
            if (not bool(ir.get("map_amounts_normalized"))
                    and abs(amount) > 1.000001):
                amount /= 100.0
            amount = clamp(amount, 0.0, 1.0, 1.0)

            mix = self._new(
                "ShaderNodeMixRGB",
                f"Mix{index}: Map{index} with Color{index}",
            )
            self._set(mix, ("Fac", "Factor"), amount, 0)
            self._link(base.socket, self._socket(mix.inputs, ("Color1", "A"), 1))
            self._link(mapped.socket, self._socket(mix.inputs, ("Color2", "B"), 2))
            mix["io_scene_max_falloff_side"] = index
            mix["io_scene_max_map_amount"] = amount
            return BuildResult(
                self._output(mix, ("Color", "Result"), 0), mix, "color")

        first = side_result(1, (0.0, 0.0, 0.0, 1.0))
        second = side_result(2, (1.0, 1.0, 1.0, 1.0))
        if ir.get("invert"):
            first, second = second, first

        try:
            falloff_type = int(ir.get("falloff_type", ir.get("mode", 1)))
        except (TypeError, ValueError, OverflowError):
            falloff_type = 1
        if falloff_type == 2:
            # MAX type 2 is a physical Fresnel falloff.  Blender's dedicated
            # Fresnel node accepts the same IOR directly; Layer Weight's Blend
            # is an artist-friendly 0..1 bias and cannot reproduce that IOR.
            factor_node = self._new(
                "ShaderNodeFresnel", str(ir.get("name", "Falloff / Fresnel")))
            fresnel_ior = (
                ir.get("ior", 1.6)
                if bool(ir.get("ior_override", False))
                else ir.get("material_ior", 1.52))
            self._set(factor_node, ("IOR",), clamp(
                fresnel_ior, 1.0, 1000.0, 1.52), 0)
            angular_factor = self._output(factor_node, ("Fac", "Factor"), 0)
            factor_source = "Fresnel"
        else:
            # MAX type 1 is Perpendicular / Parallel.  Layer Weight Facing
            # supplies its view-angle ramp; the saved MAX Mix Curve below
            # restores the exact shaping.  Other unsupported directional
            # modes retain this closest view-dependent fallback.
            factor_node = self._new(
                "ShaderNodeLayerWeight",
                str(ir.get("name", "Falloff / Fresnel")))
            self._set(factor_node, ("Blend",), clamp(
                ir.get("blend", 0.5), 0.0, 1.0, 0.5), 0)
            angular_factor = self._output(factor_node, ("Facing",), 1)
            factor_source = "Facing"

        mix_curve = self._new("ShaderNodeRGBCurve", "Falloff: Mix Curve")
        self._set(mix_curve, ("Fac", "Factor"), 1.0, 0)
        self._link(
            angular_factor, self._socket(mix_curve.inputs, ("Color",), 1))
        sampled_curve = falloff_mix_curve_points(
            ir.get("mix_curve_points", ()))
        try:
            mapping = mix_curve.mapping
            target = mapping.curves[min(3, len(mapping.curves) - 1)]
            target.points[0].location = sampled_curve[0]
            target.points[-1].location = sampled_curve[-1]
            for point in sampled_curve[1:-1]:
                created = target.points.new(*point)
                created.handle_type = "VECTOR"
            for point in target.points:
                point.handle_type = "VECTOR"
            mapping.update()
        except (AttributeError, IndexError, RuntimeError, TypeError, ValueError) as exc:
            self.warnings.append(
                "Cannot reproduce MAX Falloff Mix Curve: %s" % exc)
        mix_curve["io_scene_max_falloff_mix_curve"] = True
        mix_curve["io_scene_max_curve_sample_count"] = len(sampled_curve)
        mix_curve["io_scene_max_falloff_type"] = str(falloff_type)
        mix_curve["io_scene_max_falloff_factor_source"] = factor_source
        factor = self._output(mix_curve, ("Color",), 0)

        mix = self._new("ShaderNodeMixRGB", "Mix3: Final Blend")
        self._link(factor, self._socket(mix.inputs, ("Fac", "Factor"), 0))
        self._link(first.socket, self._socket(mix.inputs, ("Color1", "A"), 1))
        self._link(second.socket, self._socket(mix.inputs, ("Color2", "B"), 2))
        mix["io_scene_max_map_type"] = "Falloff"
        result = BuildResult(
            self._output(mix, ("Color", "Result"), 0), mix, "color")
        if bool(ir.get("texture_output_present", False)):
            result = self._apply_texture_output(result, ir)
        return result

    @staticmethod
    def _gradient_color(value: Any, default: Sequence[float]) -> tuple[float, float, float, float]:
        if isinstance(value, Mapping):
            kind = normalize_kind(_first(value, ("type", "kind", "class", "class_name"), "unknown"))
            if kind == "color":
                value = _first(value, ("value", "color", "rgba", "rgb"), default)
            else:
                value = _first(value, ("fallback_color", "fallback", "value"), default)
        return normalize_color(value, default)

    def _gradient(self, ir: Mapping[str, Any]) -> BuildResult:
        """Rebuild native Gradient Ramp coordinates, flags and flag maps."""

        coordinate, coordinate_key, _override = self._coordinate_source("UV")
        scale = ir.get("uv_scale", (1.0, 1.0, 1.0))
        offset = ir.get("uv_offset", (0.0, 0.0, 0.0))
        rotation = clamp(ir.get("rotation", 0.0), -1.0e9, 1.0e9, 0.0)
        try:
            scale3 = tuple(float(item) for item in scale[:3])
            offset3 = tuple(float(item) for item in offset[:3])
        except (TypeError, ValueError):
            scale3, offset3 = (1.0, 1.0, 1.0), (0.0, 0.0, 0.0)
        while len(scale3) < 3:
            scale3 += (1.0,)
        while len(offset3) < 3:
            offset3 += (0.0,)

        mapping_input = coordinate
        mapping_location = offset3
        mapping_rotation = (0.0, 0.0, rotation)
        if bool(ir.get("standard_uvgen", False)):
            centre = self._new("ShaderNodeVectorMath", "Gradient UV Centre")
            centre.operation = "SUBTRACT"
            centre.inputs[1].default_value = (0.5, 0.5, 0.0)
            self._link(coordinate, centre.inputs[0])
            rotate = self._new("ShaderNodeVectorRotate", "Gradient UV Rotation")
            try:
                rotate.rotation_type = "Z_AXIS"
                rotate.invert = False
            except (AttributeError, TypeError, ValueError):
                pass
            rotate.inputs[3].default_value = rotation
            self._link(self._output(centre, ("Vector",), 0), rotate.inputs[0])
            mapping_input = self._output(rotate, ("Vector",), 0)
            mapping_location = (
                0.5 - offset3[0], 0.5 - offset3[1], -offset3[2])
            mapping_rotation = (0.0, 0.0, 0.0)
        mapping = self._new("ShaderNodeMapping", "Gradient Ramp Mapping")
        mapping["io_scene_max_mapping_key"] = repr((
            "GRADIENT_RAMP", coordinate_key, offset3, rotation, scale3))
        self._link(mapping_input, self._socket(mapping.inputs, ("Vector",), 0))
        self._set(mapping, ("Location",), mapping_location, 1)
        self._set(mapping, ("Rotation",), mapping_rotation, 2)
        self._set(mapping, ("Scale",), scale3, 3)
        mapped = self._output(mapping, ("Vector",), 0)
        separate = self._new("ShaderNodeSeparateXYZ", "Gradient Ramp Axes")
        self._link(mapped, self._socket(separate.inputs, ("Vector",), 0))
        x_socket = self._output(separate, ("X",), 0)
        y_socket = self._output(separate, ("Y",), 1)
        z_socket = self._output(separate, ("Z",), 2)

        def scalar_math(operation: str, label: str, first_socket: Any,
                        second: Any = None) -> Any:
            node = self._new("ShaderNodeMath", label)
            node.operation = operation
            self._link(first_socket, self._socket(node.inputs, ("Value",), 0))
            if second is not None:
                if hasattr(second, "is_output"):
                    self._link(second, self._socket(node.inputs, ("Value",), 1))
                else:
                    self._set(node, ("Value",), second, 1)
            return self._output(node, ("Value",), 0)

        gradient_type = int(clamp(
            ir.get("gradient_type", ir.get("axis", 4)), 0, 11, 4))
        # MAX Gradient_Type: 0 4-Corner, 1 Box, 2 Diagonal, 3 Lighting,
        # 4 Linear, 5 Mapped, 6 Normal, 7 Pong, 8 Radial, 9 Spiral,
        # 10 Sweep, 11 Tartan.
        if gradient_type == 5 and ir.get("source_map") is not None:
            factor = self._build(ir.get("source_map")).socket
        elif gradient_type == 6:
            layer_weight = self._new("ShaderNodeLayerWeight", "Gradient Ramp Normal")
            factor = self._output(layer_weight, ("Facing",), 1)
        elif gradient_type == 3:
            geometry = self._new("ShaderNodeNewGeometry", "Gradient Ramp Lighting")
            dot = self._new("ShaderNodeVectorMath", "Gradient Ramp Lighting")
            dot.operation = "DOT_PRODUCT"
            self._link(self._output(geometry, ("Normal",), 1), dot.inputs[0])
            self._link(self._output(geometry, ("Incoming",), 4), dot.inputs[1])
            factor = scalar_math(
                "ABSOLUTE", "Gradient Ramp Lighting", self._output(dot, ("Value",), 1))
        elif gradient_type in {8, 9}:
            distance = self._new("ShaderNodeVectorMath", "Gradient Ramp Radius")
            distance.operation = "DISTANCE"
            self._link(mapped, distance.inputs[0])
            distance.inputs[1].default_value = (0.5, 0.5, 0.0)
            radius = scalar_math(
                "MULTIPLY", "Gradient Ramp Radius", self._output(
                    distance, ("Value",), 1), 2.0)
            if gradient_type == 8:
                factor = radius
            else:
                x_centered = scalar_math(
                    "SUBTRACT", "Gradient Ramp Sweep X", x_socket, 0.5)
                y_centered = scalar_math(
                    "SUBTRACT", "Gradient Ramp Sweep Y", y_socket, 0.5)
                angle = scalar_math(
                    "ARCTAN2", "Gradient Ramp Sweep", y_centered, x_centered)
                normalized = scalar_math(
                    "DIVIDE", "Gradient Ramp Sweep", angle, 2.0 * math.pi)
                shifted = scalar_math(
                    "ADD", "Gradient Ramp Sweep", normalized, 0.5)
                spiral = scalar_math(
                    "ADD", "Gradient Ramp Spiral", shifted, radius)
                factor = scalar_math(
                    "FRACT", "Gradient Ramp Spiral", spiral)
        elif gradient_type == 10:
            x_centered = scalar_math(
                "SUBTRACT", "Gradient Ramp Sweep X", x_socket, 0.5)
            y_centered = scalar_math(
                "SUBTRACT", "Gradient Ramp Sweep Y", y_socket, 0.5)
            angle = scalar_math(
                "ARCTAN2", "Gradient Ramp Sweep", y_centered, x_centered)
            normalized = scalar_math(
                "DIVIDE", "Gradient Ramp Sweep", angle, 2.0 * math.pi)
            factor = scalar_math(
                "FRACT", "Gradient Ramp Sweep", scalar_math(
                    "ADD", "Gradient Ramp Sweep", normalized, 0.5))
        elif gradient_type == 1:
            x_abs = scalar_math("ABSOLUTE", "Gradient Ramp Box X",
                                scalar_math("SUBTRACT", "Gradient Ramp Box X",
                                            x_socket, 0.5))
            y_abs = scalar_math("ABSOLUTE", "Gradient Ramp Box Y",
                                scalar_math("SUBTRACT", "Gradient Ramp Box Y",
                                            y_socket, 0.5))
            factor = scalar_math("MULTIPLY", "Gradient Ramp Box",
                                 scalar_math("MAXIMUM", "Gradient Ramp Box",
                                             x_abs, y_abs), 2.0)
        elif gradient_type in {0, 2, 7, 11}:
            diagonal = scalar_math(
                "MULTIPLY", "Gradient Ramp Diagonal",
                scalar_math("ADD", "Gradient Ramp Diagonal", x_socket, y_socket),
                0.5)
            if gradient_type == 7:
                factor = scalar_math(
                    "PINGPONG", "Gradient Ramp Pong",
                    scalar_math("MULTIPLY", "Gradient Ramp Pong", diagonal, 2.0),
                    1.0)
            elif gradient_type == 11:
                u_stripe = scalar_math(
                    "PINGPONG", "Gradient Ramp Tartan U",
                    scalar_math("MULTIPLY", "Gradient Ramp Tartan U", x_socket, 8.0),
                    1.0)
                v_stripe = scalar_math(
                    "PINGPONG", "Gradient Ramp Tartan V",
                    scalar_math("MULTIPLY", "Gradient Ramp Tartan V", y_socket, 8.0),
                    1.0)
                factor = scalar_math(
                    "MAXIMUM", "Gradient Ramp Tartan", u_stripe, v_stripe)
            else:
                factor = diagonal
        else:
            # Native Gradient Ramp's Linear mode evaluates U.  StdUVGen
            # performs wrap/mirror after placement, so a U tiling of 50 is
            # still one smooth ramp evaluated over 50 periods rather than a
            # collection of generated stripe shapes.
            factor = x_socket if gradient_type == 4 else z_socket
            if gradient_type == 4:
                if bool(ir.get("mirror_u", False)):
                    factor = scalar_math(
                        "PINGPONG", "Gradient Ramp U Mirror", factor, 1.0)
                elif bool(ir.get("tile_u", True)):
                    factor = scalar_math(
                        "FRACT", "Gradient Ramp U Repeat", factor)

        noise_amount = clamp(ir.get("noise_amount", 0.0), 0.0, 1.0e6, 0.0)
        if noise_amount > 1.0e-8:
            noise = self._new("ShaderNodeTexNoise", "Gradient Ramp Noise")
            self._link(mapped, self._socket(noise.inputs, ("Vector",), 0))
            noise_size = max(1.0e-6, abs(clamp(
                ir.get("noise_size", 1.0), -1.0e9, 1.0e9, 1.0)))
            self._set(noise, ("Scale",), 1.0 / noise_size, 2)
            self._set(noise, ("Detail",), clamp(
                ir.get("noise_levels", 4.0), 0.0, 15.0, 4.0), 3)
            phase = clamp(ir.get("noise_phase", 0.0), -1.0e9, 1.0e9, 0.0)
            self._set(noise, ("Distortion",), abs(phase), 8)
            centered = scalar_math(
                "SUBTRACT", "Gradient Ramp Noise", self._output(
                    noise, ("Fac",), 1), 0.5)
            perturb = scalar_math(
                "MULTIPLY", "Gradient Ramp Noise", centered, noise_amount)
            factor = scalar_math(
                "ADD", "Gradient Ramp Noise", factor, perturb)

        low = clamp(ir.get("low_threshold", 0.0), -1.0e6, 1.0e6, 0.0)
        high = clamp(ir.get("high_threshold", 1.0), -1.0e6, 1.0e6, 1.0)
        if abs(low) > 1.0e-8 or abs(high - 1.0) > 1.0e-8:
            threshold = self._new("ShaderNodeMapRange", "Gradient Ramp Threshold")
            try:
                threshold.clamp = True
                threshold.interpolation_type = (
                    "SMOOTHERSTEP" if clamp(
                        ir.get("threshold_smoothing", 0.0), 0.0, 1.0, 0.0)
                    > 0.0 else "LINEAR")
            except (AttributeError, TypeError, ValueError):
                pass
            self._link(factor, self._socket(threshold.inputs, ("Value",), 0))
            self._set(threshold, ("From Min",), low, 1)
            self._set(threshold, ("From Max",), max(low + 1.0e-8, high), 2)
            self._set(threshold, ("To Min",), 0.0, 3)
            self._set(threshold, ("To Max",), 1.0, 4)
            factor = self._output(threshold, ("Result", "Value"), 0)

        position = clamp(ir.get("position", 0.5), 0.0, 1.0, 0.5)
        saved_colors = ir.get("colors", ())
        if not isinstance(saved_colors, Sequence) or isinstance(
                saved_colors, (str, bytes, bytearray)):
            saved_colors = ()
        colors = (
            self._gradient_color(
                saved_colors[0] if len(saved_colors) > 0 else ir.get("color1"),
                (0.0, 0.0, 0.0, 1.0)),
            self._gradient_color(
                saved_colors[1] if len(saved_colors) > 1 else ir.get("color2"),
                (0.5, 0.5, 0.5, 1.0)),
            self._gradient_color(
                saved_colors[2] if len(saved_colors) > 2 else ir.get("color3"),
                (1.0, 1.0, 1.0, 1.0)),
        )
        points = ir.get("ramp_points", ())
        parsed = []
        if isinstance(points, Sequence) and not isinstance(
                points, (str, bytes, bytearray)):
            for item in points:
                if isinstance(item, Mapping):
                    parsed.append({
                        "position": clamp(
                            item.get("position", item.get("pos", 0.0)),
                            0.0, 1.0, 0.0),
                        "color": self._gradient_color(
                            item.get("color", item.get("value")),
                            (0.5, 0.5, 0.5, 1.0)),
                        "input": item.get("input"),
                        "map_amount": clamp(
                            item.get("map_amount", 1.0), 0.0, 1.0, 1.0),
                    })
                elif isinstance(item, Sequence) and len(item) >= 2:
                    parsed.append({
                        "position": clamp(item[0], 0.0, 1.0, 0.0),
                        "color": self._gradient_color(
                            item[1], (0.5, 0.5, 0.5, 1.0)),
                        "input": None, "map_amount": 0.0,
                    })
        if len(parsed) < 2:
            parsed = [
                {"position": 0.0, "color": colors[0], "input": None,
                 "map_amount": 0.0},
                {"position": position, "color": colors[1], "input": None,
                 "map_amount": 0.0},
                {"position": 1.0, "color": colors[2], "input": None,
                 "map_amount": 0.0},
            ]
        parsed.sort(key=lambda item: item["position"])
        interpolation = str(ir.get("interpolation", "LINEAR")).upper()
        dynamic = any(item.get("input") is not None for item in parsed)
        if not dynamic:
            ramp = self._new(
                "ShaderNodeValToRGB", str(ir.get("name", "Gradient Ramp")))
            self._link(factor, self._socket(ramp.inputs, ("Fac", "Factor"), 0))
            color_ramp = ramp.color_ramp
            first, last = color_ramp.elements[0], color_ramp.elements[-1]
            first.position, first.color = parsed[0]["position"], parsed[0]["color"]
            last.position, last.color = parsed[-1]["position"], parsed[-1]["color"]
            for item in parsed[1:-1]:
                element = color_ramp.elements.new(item["position"])
                element.color = item["color"]
            if interpolation in {
                    "CONSTANT", "LINEAR", "EASE", "CARDINAL", "B_SPLINE"}:
                try:
                    color_ramp.interpolation = interpolation
                except (AttributeError, TypeError, ValueError):
                    pass
            final_socket = self._output(ramp, ("Color",), 0)
            final_node = ramp
        else:
            built_points = []
            for index, item in enumerate(parsed):
                base = self._constant_color(
                    item["color"], "Gradient Ramp Flag %d" % (index + 1))
                if item.get("input") is None:
                    built_points.append(base)
                    continue
                texture = self._build(item["input"])
                amount = item["map_amount"]
                if amount >= 0.999999:
                    built_points.append(texture)
                    continue
                mix = self._new(
                    "ShaderNodeMixRGB", "Gradient Ramp Flag Map %d" % (index + 1))
                self._set(mix, ("Fac", "Factor"), amount, 0)
                self._link(base.socket, self._socket(mix.inputs, ("Color1", "A"), 1))
                self._link(texture.socket, self._socket(mix.inputs, ("Color2", "B"), 2))
                built_points.append(BuildResult(
                    self._output(mix, ("Color", "Result"), 0), mix, "color"))
            current = built_points[0]
            final_node = current.node
            for index in range(1, len(parsed)):
                start = parsed[index - 1]["position"]
                end = max(start + 1.0e-8, parsed[index]["position"])
                if interpolation == "CONSTANT":
                    transition = self._new(
                        "ShaderNodeMath", "Gradient Ramp Flag Transition")
                    transition.operation = "GREATER_THAN"
                    self._link(factor, transition.inputs[0])
                    transition.inputs[1].default_value = end
                    transition_socket = self._output(transition, ("Value",), 0)
                else:
                    transition = self._new(
                        "ShaderNodeMapRange", "Gradient Ramp Flag Transition")
                    try:
                        transition.clamp = True
                        transition.interpolation_type = (
                            "SMOOTHERSTEP" if interpolation == "EASE" else "LINEAR")
                    except (AttributeError, TypeError, ValueError):
                        pass
                    self._link(factor, transition.inputs[0])
                    transition.inputs[1].default_value = start
                    transition.inputs[2].default_value = end
                    transition.inputs[3].default_value = 0.0
                    transition.inputs[4].default_value = 1.0
                    transition_socket = self._output(
                        transition, ("Result", "Value"), 0)
                mix = self._new("ShaderNodeMixRGB", "Gradient Ramp Flags")
                self._link(transition_socket, mix.inputs[0])
                self._link(current.socket, mix.inputs[1])
                self._link(built_points[index].socket, mix.inputs[2])
                current = BuildResult(
                    self._output(mix, ("Color", "Result"), 0), mix, "color")
                final_node = mix
            final_socket = current.socket

        final_node["io_scene_max_gradient_type"] = gradient_type
        final_node["io_scene_max_gradient_flag_count"] = len(parsed)
        final_node["io_scene_max_gradient_dynamic_flags"] = dynamic
        return BuildResult(final_socket, final_node, "color")

    def _cellular(self, ir: Mapping[str, Any]) -> BuildResult:
        """Expand a 3ds Max Cellular map as ordinary Blender shader nodes."""

        mapping = self._new("ShaderNodeMapping", "MAX Cellular Mapping")
        voronoi = self._new("ShaderNodeTexVoronoi", "MAX Cellular")

        source_coordinate_mode = str(
            ir.get("coordinate_mode", "OBJECT")).upper()
        # The importer keeps MAX's saved StandardXYZ mode as metadata, but the
        # Blender Cellular/Voronoi graph intentionally evaluates from UV.  This
        # avoids object-space scale/transform differences and follows the
        # user-facing mapping expected by imported MAX assets.
        coordinate_mode = "UV"
        map_channel = max(0, int(clamp(
            ir.get("map_channel", 1), 0.0, 9999.0, 1.0)))
        if self.coordinate_overrides:
            coordinate, coordinate_key, _override = self._coordinate_source(
                "UV")
        elif map_channel > 1:
            uv_map = self._new("ShaderNodeUVMap", "MAX Cellular Map Channel")
            try:
                uv_map.uv_map = "UVMap_%d" % map_channel
            except (AttributeError, TypeError, ValueError):
                pass
            coordinate = self._output(uv_map, ("UV",), 0)
            coordinate_key = "UV:%d" % map_channel
        else:
            coordinate, coordinate_key, _override = self._coordinate_source(
                "UV")

        self._link(coordinate,
                   self._socket(mapping.inputs, ("Vector",), 0))
        self._link(self._output(mapping, ("Vector",), 0),
                   self._socket(voronoi.inputs, ("Vector",), 0))

        def vector3(key: str, default: Sequence[float]) -> tuple[float, float, float]:
            raw = ir.get(key, default)
            try:
                result = tuple(float(raw[index]) for index in range(3))
            except (IndexError, TypeError, ValueError, OverflowError):
                result = tuple(float(value) for value in default[:3])
            return tuple(
                value if math.isfinite(value) else float(default[index])
                for index, value in enumerate(result))

        size = max(
            1.0e-12,
            abs(clamp(ir.get("size", 1.0), -1.0e12, 1.0e12, 1.0)))
        coordinate_size = size
        offset = vector3("xyz_offset", (0.0, 0.0, 0.0))
        tiling = vector3("xyz_tiling", (1.0, 1.0, 1.0))
        rotation = vector3("xyz_rotation", (0.0, 0.0, 0.0))
        self._set(mapping, ("Location",), tuple(
            -offset[index] * coordinate_size for index in range(3)), 1)
        self._set(mapping, ("Rotation",), rotation, 2)
        self._set(mapping, ("Scale",), tiling, 3)

        cell_type = int(clamp(ir.get("cell_type", 0), 0.0, 1.0, 0.0))
        try:
            voronoi.voronoi_dimensions = "3D"
            voronoi.feature = "F1"
            # Circular cells use radial Euclidean distance. MAX Chips has no
            # exact Blender equivalent; Chebychev keeps its harder/angular
            # boundaries without changing the threshold graph semantics.
            voronoi.distance = (
                "EUCLIDEAN" if cell_type == 0 else "CHEBYCHEV")
        except (AttributeError, TypeError, ValueError):
            pass

        # Blender Voronoi needs a 10x frequency calibration to match the
        # current MAX Cellular conversion.  ``size`` itself remains untouched
        # in the importer metadata above for diagnostics and round-tripping.
        voronoi_scale = max_cellular_voronoi_scale(coordinate_size)
        self._set(voronoi, ("Scale",), voronoi_scale)
        fractal = bool(ir.get("fractal", False))
        iterations = clamp(ir.get("iterations", 3.0), 1.0, 15.0, 3.0)
        source_roughness = clamp(
            ir.get("roughness", 0.0), 0.0, 1.0, 0.0)
        self._set(voronoi, ("Detail",), clamp(
            iterations - 1.0, 0.0, 14.0, 2.0) if fractal else 0.0)
        # MAX roughness 0 halves amplitude per octave; Blender's matching
        # octave persistence is 0.5. MAX 1 retains full strength.
        self._set(voronoi, ("Roughness",), (
            0.5 + 0.5 * source_roughness if fractal else 0.5))
        # Cellular Spread controls per-cell size variation, not Voronoi site
        # randomness. Keep Blender's fully random sites and preserve Spread
        # separately instead of assigning it to the wrong socket.
        self._set(voronoi, ("Randomness",), 1.0)

        metadata = {
            "coordinate_mode": coordinate_mode,
            "source_coordinate_mode": source_coordinate_mode,
            "coordinate_key": coordinate_key,
            "coordinate_mode_raw": int(clamp(
                ir.get("coordinate_mode_raw", 0), -9999.0, 9999.0, 0.0)),
            "map_channel": map_channel,
            "size": size,
            "effective_size": coordinate_size,
            "blender_voronoi_scale": voronoi_scale,
            "spread": clamp(ir.get("spread", 0.5), 0.0, 1.0, 0.5),
            "bump_smoothing": max(0.0, clamp(
                ir.get("smooth", 0.1), 0.0, 1.0e9, 0.1)),
            "cell_type": cell_type,
            "fractal": fractal,
            "iterations": iterations,
            "roughness": source_roughness,
            "adaptive": bool(ir.get("adaptive", True)),
            "variation": clamp(ir.get("variation", 0.0), 0.0, 100.0, 0.0),
            "xyz_blur": max(0.0, clamp(
                ir.get("xyz_blur", 1.0), 0.0, 1.0e9, 1.0)),
            "xyz_blur_offset": max(0.0, clamp(
                ir.get("xyz_blur_offset", 0.0), 0.0, 1.0e9, 0.0)),
        }
        for key, value in metadata.items():
            _property_set(voronoi, "io_scene_max_cellular_" + key, value)
        _property_set(
            mapping, "io_scene_max_coordinate_mode", coordinate_mode)
        _property_set(mapping, "io_scene_max_map_channel", map_channel)
        distance = self._output(voronoi, ("Distance",), 0)
        # MAX Cellular evaluates a squared radial profile rather than
        # Blender Voronoi's linear F1 distance. A small distance calibration
        # accounts for the different native site distributions. These values
        # are fixed by a linear-EXR renderMap regression (MAX 0.5239/0.2728
        # mean/std versus Blender 0.5257/0.2722 over the same 0.1-unit range).
        distance_calibration = 1.06
        profile_power = 2.0
        calibrated = self._new(
            "ShaderNodeMath", "MAX Cellular Distance Calibration")
        calibrated.operation = "MULTIPLY"
        self._link(distance, calibrated.inputs[0])
        calibrated.inputs[1].default_value = distance_calibration
        profiled_distance = self._output(calibrated, ("Value",), 0)
        metadata["distance_calibration"] = distance_calibration
        metadata["profile_power"] = profile_power
        _property_set(
            voronoi, "io_scene_max_cellular_distance_calibration",
            distance_calibration)
        _property_set(
            voronoi, "io_scene_max_cellular_profile_power", profile_power)

        low = clamp(ir.get("low_threshold", 0.0), 0.0, 1.0, 0.0)
        middle = clamp(ir.get("mid_threshold", 0.5), low, 1.0, 0.5)
        high = clamp(ir.get("high_threshold", 1.0), middle, 1.0, 1.0)

        def threshold_ramp(label: str, middle_color: Sequence[float],
                           high_color: Sequence[float]) -> Any:
            ramp = self._new("ShaderNodeValToRGB", label)
            self._link(profiled_distance,
                       self._socket(ramp.inputs, ("Fac", "Factor"), 0))
            color_ramp = ramp.color_ramp
            mid = color_ramp.elements.new(middle)
            first = color_ramp.elements[0]
            last = color_ramp.elements[-1]
            first.position = low
            first.color = (0.0, 0.0, 0.0, 1.0)
            mid.color = normalize_color(middle_color)
            last.position = high
            last.color = normalize_color(high_color)
            color_ramp.interpolation = "LINEAR"
            return ramp

        cell_ramp = threshold_ramp(
            "Cell Threshold", (1.0, 1.0, 1.0, 1.0), (1.0, 1.0, 1.0, 1.0))
        division_ramp = threshold_ramp(
            "Division Threshold", (0.0, 0.0, 0.0, 1.0), (1.0, 1.0, 1.0, 1.0))

        cell_profile = self._new(
            "ShaderNodeMath", "MAX Cellular Cell Profile")
        cell_profile.operation = "POWER"
        self._link(self._output(cell_ramp, ("Color",), 0),
                   cell_profile.inputs[0])
        cell_profile.inputs[1].default_value = profile_power

        division_inverse = self._new(
            "ShaderNodeMath", "MAX Cellular Division Inverse")
        division_inverse.operation = "SUBTRACT"
        division_inverse.inputs[0].default_value = 1.0
        self._link(self._output(division_ramp, ("Color",), 0),
                   division_inverse.inputs[1])
        division_profile = self._new(
            "ShaderNodeMath", "MAX Cellular Division Profile")
        division_profile.operation = "POWER"
        self._link(self._output(division_inverse, ("Value",), 0),
                   division_profile.inputs[0])
        division_profile.inputs[1].default_value = profile_power
        division_factor = self._new(
            "ShaderNodeMath", "MAX Cellular Division Factor")
        division_factor.operation = "SUBTRACT"
        division_factor.inputs[0].default_value = 1.0
        self._link(self._output(division_profile, ("Value",), 0),
                   division_factor.inputs[1])

        cell = self._child(
            ir, ("cell", "cell_map", "cell_color"), (1.0, 1.0, 1.0, 1.0))
        division1 = self._child(
            ir, ("division1", "division_map1"), (0.5, 0.5, 0.5, 1.0))
        division2 = self._child(
            ir, ("division2", "division_map2"), (0.0, 0.0, 0.0, 1.0))

        division_mix = self._new("ShaderNodeMixRGB", "Cellular Division Colors")
        self._link(self._output(division_factor, ("Value",), 0),
                   self._socket(division_mix.inputs, ("Fac", "Factor"), 0))
        self._link(division1.socket, self._socket(division_mix.inputs, ("Color1", "A"), 1))
        self._link(division2.socket, self._socket(division_mix.inputs, ("Color2", "B"), 2))

        cell_mix = self._new("ShaderNodeMixRGB", "Cellular Cell / Division")
        self._link(self._output(cell_profile, ("Value",), 0),
                   self._socket(cell_mix.inputs, ("Fac", "Factor"), 0))
        self._link(cell.socket, self._socket(cell_mix.inputs, ("Color1", "A"), 1))
        self._link(self._output(division_mix, ("Color", "Result"), 0),
                   self._socket(cell_mix.inputs, ("Color2", "B"), 2))
        for key, value in metadata.items():
            _property_set(cell_mix, "io_scene_max_cellular_" + key, value)
        return BuildResult(self._output(cell_mix, ("Color", "Result"), 0), cell_mix, "color")

    def _noise(self, ir: Mapping[str, Any]) -> BuildResult:
        """Expand a standard 3ds Max Noise map with Blender's Noise node."""

        size = max(
            1.0e-12,
            abs(clamp(ir.get("size", 25.0), -1.0e12, 1.0e12, 25.0)),
        )
        unit_scale = clamp(
            ir.get("scene_unit_scale", 1.0),
            1.0e-12,
            1.0e12,
            1.0,
        )
        frequency = 1.0 / max(size * unit_scale, 1.0e-12)

        # MAX Noise is evaluated through the model's mapping channel.  Object
        # coordinates make the pattern move/scale with Blender transforms and
        # produce a different result on otherwise identical instances.
        coordinate_vector, coordinate_key, _override = (
            self._coordinate_source("UV"))

        scale3 = (frequency, frequency, frequency)
        mapping_signature = (
            coordinate_key,
            tuple(str(item.get("key", ""))
                  for item in self.coordinate_overrides),
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            tuple(round(value, 12) for value in scale3),
        )
        mapping_key = repr(mapping_signature)
        mapping_entry = self.mapping_cache.get(mapping_key)
        if mapping_entry is None:
            mapping = self._new("ShaderNodeMapping", "MAX Noise Mapping")
            mapping["io_scene_max_mapping_key"] = mapping_key
            self._link(
                coordinate_vector,
                self._socket(mapping.inputs, ("Vector",), 0),
            )
            self._set(mapping, ("Scale",), scale3, 3)
            mapping_entry = (
                mapping,
                self._output(mapping, ("Vector",), 0),
            )
            self.mapping_cache[mapping_key] = mapping_entry

        noise = self._new(
            "ShaderNodeTexNoise", str(ir.get("name", "MAX Noise")))
        try:
            noise.noise_dimensions = "4D"
            noise.normalize = True
        except (AttributeError, TypeError, ValueError):
            pass
        self._link(
            mapping_entry[1],
            self._socket(noise.inputs, ("Vector",), 0),
        )
        self._set(noise, ("W",), clamp(
            ir.get("phase", 0.0), -1.0e9, 1.0e9, 0.0))
        self._set(noise, ("Scale",), 1.0)

        noise_type = int(clamp(
            ir.get("noise_type", 0), 0.0, 2.0, 0.0))
        levels = clamp(ir.get("levels", 3.0), 1.0, 15.0, 3.0)
        self._set(
            noise,
            ("Detail",),
            0.0 if noise_type == 0 else max(0.0, levels - 1.0),
        )
        self._set(noise, ("Roughness",), 0.5)
        factor = self._output(noise, ("Fac", "Factor"), 1)

        if noise_type == 2:
            subtract = self._new(
                "ShaderNodeMath", "MAX Noise Turbulence Centre")
            subtract.operation = "SUBTRACT"
            self._link(
                factor,
                self._socket(subtract.inputs, ("Value",), 0),
            )
            subtract.inputs[1].default_value = 0.5
            absolute = self._new(
                "ShaderNodeMath", "MAX Noise Turbulence")
            absolute.operation = "ABSOLUTE"
            self._link(
                self._output(subtract, ("Value",), 0),
                self._socket(absolute.inputs, ("Value",), 0),
            )
            multiply = self._new(
                "ShaderNodeMath", "MAX Noise Turbulence Range")
            multiply.operation = "MULTIPLY"
            self._link(
                self._output(absolute, ("Value",), 0),
                self._socket(multiply.inputs, ("Value",), 0),
            )
            multiply.inputs[1].default_value = 2.0
            factor = self._output(multiply, ("Value",), 0)

        low = clamp(ir.get("low_threshold", 0.0), 0.0, 1.0, 0.0)
        high = clamp(ir.get("high_threshold", 1.0), 0.0, 1.0, 1.0)
        if high <= low:
            if low >= 1.0:
                low = 1.0 - 1.0e-6
                high = 1.0
            else:
                high = min(1.0, low + 1.0e-6)
        threshold = self._new(
            "ShaderNodeMapRange", "MAX Noise Threshold")
        self._link(
            factor,
            self._socket(threshold.inputs, ("Value",), 0),
        )
        self._set(threshold, ("From Min",), low, 1)
        self._set(threshold, ("From Max",), high, 2)
        self._set(threshold, ("To Min",), 0.0, 3)
        self._set(threshold, ("To Max",), 1.0, 4)
        try:
            threshold.clamp = True
        except AttributeError:
            pass

        first = self._child(
            ir, ("color1", "a"), (0.0, 0.0, 0.0, 1.0))
        second = self._child(
            ir, ("color2", "b"), (1.0, 1.0, 1.0, 1.0))
        mix = self._new("ShaderNodeMixRGB", "MAX Noise Colors")
        self._link(
            self._output(threshold, ("Result", "Value"), 0),
            self._socket(mix.inputs, ("Fac", "Factor"), 0),
        )
        self._link(
            first.socket,
            self._socket(mix.inputs, ("Color1", "A"), 1),
        )
        self._link(
            second.socket,
            self._socket(mix.inputs, ("Color2", "B"), 2),
        )
        return BuildResult(
            self._output(mix, ("Color", "Result"), 0),
            mix,
            "color",
        )

    def _ao(self, ir: Mapping[str, Any]) -> BuildResult:
        node = self._new("ShaderNodeAmbientOcclusion", str(ir.get("name", "Ambient Occlusion")))
        split_colors = "occluded" in ir or "unoccluded" in ir
        if not split_colors:
            color = self._child(
                ir, ("color", "input", "source"),
                (1.0, 1.0, 1.0, 1.0))
            self._link(color.socket, self._socket(node.inputs, ("Color",), 0))
        else:
            # Keep the AO Color socket at its native white default.  Blender's
            # shader compiler does not always fold a linked RGB-white node in
            # exactly the same way as an unlinked white socket, and the MAX
            # reference conversion uses the unlinked form for VRayDirt.
            self._set(node, ("Color",), (1.0, 1.0, 1.0, 1.0), 0)
        self._set(node, ("Distance",), max(0.0, clamp(ir.get("distance", 1.0), -1.0e9, 1.0e9, 1.0)), 1)
        try:
            node.samples = max(1, int(ir.get("samples", 16)))
            node.inside = bool(ir.get("inside", False))
            node.only_local = bool(ir.get("only_local", False))
        except (AttributeError, TypeError, ValueError):
            pass
        if split_colors:
            # VRayDirt exposes independent colors/maps for occluded and
            # unoccluded areas.  Ambient Occlusion's AO output is 0 in
            # crevices and 1 in open areas, so it is the direct mix factor.
            occluded = self._child(
                ir, ("occluded",), (0.0, 0.0, 0.0, 1.0))
            unoccluded = self._child(
                ir, ("unoccluded",), (1.0, 1.0, 1.0, 1.0))
            mix = self._new("ShaderNodeMixRGB", "VRayDirt Colors")
            self._link(
                self._output(node, ("Color", "AO"), 0),
                self._socket(mix.inputs, ("Fac", "Factor"), 0),
            )
            self._link(
                occluded.socket,
                self._socket(mix.inputs, ("Color1", "A"), 1),
            )
            self._link(
                unoccluded.socket,
                self._socket(mix.inputs, ("Color2", "B"), 2),
            )
            return BuildResult(
                self._output(mix, ("Color", "Result"), 0), mix, "color")
        return BuildResult(self._output(node, ("Color",), 0), node, "color")

    def _renderer_ao(self, ir: Mapping[str, Any]) -> BuildResult:
        """Recreate the supported CoronaAO/VRayDirt ray semantics.

        Blender's AO node exposes the same core outside/inside ray test and a
        same-object switch.  Renderer-only controls without a Blender
        equivalent remain tagged on the resulting Mix node instead of being
        silently reinterpreted as unrelated shader operations.
        """

        source_type = str(
            ir.get("source_type", ir.get("renderer", "Renderer AO"))
            or "Renderer AO")
        renderer = str(ir.get("renderer", "") or "")
        distance = max(0.0, clamp(
            ir.get("distance", 1.0), -1.0e9, 1.0e9, 1.0))
        samples = max(1, int(clamp(
            ir.get("samples", 16), 1.0, 4096.0, 16.0)))
        only_local = bool(ir.get("only_local", False))
        ignore_self = bool(ir.get("ignore_self_occlusion", False))

        def scaled_branch(
                result: BuildResult, amount_value: Any,
                label: str) -> BuildResult:
            amount = clamp(amount_value, -1.0e6, 1.0e6, 1.0)
            if abs(amount - 1.0) <= 1.0e-8:
                return result
            if result.semantic == "value":
                scale = self._new("ShaderNodeMath", label)
                scale.operation = "MULTIPLY"
                self._link(
                    result.socket,
                    self._socket(scale.inputs, (), 0))
                self._set(scale, (), amount, 1)
                return BuildResult(
                    self._output(scale, ("Value",), 0), scale, "value")
            scale = self._new("ShaderNodeVectorMath", label)
            scale.operation = "SCALE"
            self._link(
                result.socket,
                self._socket(scale.inputs, ("Vector",), 0))
            self._set(scale, ("Scale",), amount, 3)
            return BuildResult(
                self._output(scale, ("Vector",), 0), scale, "color")

        occluded = scaled_branch(
            self._child(ir, ("occluded",), (0.0, 0.0, 0.0, 1.0)),
            ir.get("occluded_multiplier", 1.0),
            "%s Occluded Map Multiplier" % source_type,
        )
        unoccluded = scaled_branch(
            self._child(ir, ("unoccluded",), (1.0, 1.0, 1.0, 1.0)),
            ir.get("unoccluded_multiplier", 1.0),
            "%s Unoccluded Map Multiplier" % source_type,
        )

        distance_socket = None
        distance_map = ir.get("distance_map")
        if distance_map is not None:
            mapped_distance = self._build(distance_map)
            mapped_socket = mapped_distance.socket
            if mapped_distance.semantic != "value":
                to_value = self._new(
                    "ShaderNodeRGBToBW", "%s Distance Map" % source_type)
                self._link(
                    mapped_socket,
                    self._socket(to_value.inputs, ("Color",), 0))
                mapped_socket = self._output(
                    to_value, ("Val", "Value"), 0)
            distance_scale = self._new(
                "ShaderNodeMath", "%s Distance" % source_type)
            distance_scale.operation = "MULTIPLY"
            self._link(
                mapped_socket,
                self._socket(distance_scale.inputs, (), 0))
            self._set(
                distance_scale, (),
                distance * clamp(
                    ir.get("distance_map_multiplier", 1.0),
                    -1.0e6, 1.0e6, 1.0),
                1,
            )
            distance_socket = self._output(
                distance_scale, ("Value",), 0)

        ao_nodes = []

        def ambient_node(inside_value: bool, local_value: bool, label: str):
            ao = self._new("ShaderNodeAmbientOcclusion", label)
            self._set(ao, ("Color",), (1.0, 1.0, 1.0, 1.0), 0)
            distance_input = self._set(
                ao, ("Distance",), distance, 1)
            if distance_socket is not None:
                self._link(distance_socket, distance_input)
            try:
                ao.samples = samples
            except (AttributeError, TypeError, ValueError):
                pass
            try:
                ao.inside = bool(inside_value)
            except (AttributeError, TypeError, ValueError):
                pass
            try:
                ao.only_local = bool(local_value)
            except (AttributeError, TypeError, ValueError):
                pass
            _property_set(ao, "io_scene_max_renderer_ao_source_node", True)
            _property_set(ao, "io_scene_max_renderer_ao_source", source_type)
            _property_set(ao, "io_scene_max_renderer_ao_inside", bool(inside_value))
            _property_set(ao, "io_scene_max_renderer_ao_only_local", bool(local_value))
            ao_nodes.append(ao)
            return self._output(ao, ("Color",), 0)

        def directional_factor(inside_value: bool):
            direction = "Inside" if inside_value else "Outside"
            if not ignore_self:
                return ambient_node(
                    inside_value, only_local,
                    "%s %s" % (source_type, direction))

            # Neither renderer's "only other objects" switch has a direct
            # Blender socket.  Subtract local occlusion from scene occlusion:
            # F_other = clamp(1 + F_scene - F_local).  This retains contact AO
            # from neighbouring geometry while removing self-occlusion.
            scene_factor = ambient_node(
                inside_value, False,
                "%s %s Scene" % (source_type, direction))
            local_factor = ambient_node(
                inside_value, True,
                "%s %s Local" % (source_type, direction))
            subtract = self._new(
                "ShaderNodeMath", "%s Remove Self Occlusion" % source_type)
            subtract.operation = "SUBTRACT"
            self._link(
                scene_factor,
                self._socket(subtract.inputs, (), 0))
            self._link(
                local_factor,
                self._socket(subtract.inputs, (), 1))
            add_one = self._new(
                "ShaderNodeMath", "%s Other Objects Only" % source_type)
            add_one.operation = "ADD"
            self._link(
                self._output(subtract, ("Value",), 0),
                self._socket(add_one.inputs, (), 0))
            self._set(add_one, (), 1.0, 1)
            try:
                add_one.use_clamp = True
            except AttributeError:
                pass
            return self._output(add_one, ("Value",), 0)

        renderer_token = _token(renderer or source_type)
        calculate_from = int(clamp(
            ir.get("calculate_from", 0), 0.0, 3.0, 0.0))
        if renderer_token == "corona":
            if calculate_from == 1:
                ray_mode = "INSIDE"
            elif calculate_from in {2, 3}:
                ray_mode = "BOTH"
            else:
                ray_mode = "OUTSIDE"
        elif bool(ir.get("double_sided", False)):
            ray_mode = "BOTH"
        else:
            ray_mode = "INSIDE" if bool(ir.get("inside", False)) else "OUTSIDE"

        if ray_mode == "BOTH":
            outside_factor = directional_factor(False)
            inside_factor = directional_factor(True)
            combine = self._new(
                "ShaderNodeMath", "%s Outside + Inside" % source_type)
            # Multiplication is the union of the two occlusion probabilities:
            # either direction can move the result toward Occluded Color.
            combine.operation = "MULTIPLY"
            self._link(
                outside_factor,
                self._socket(combine.inputs, (), 0))
            self._link(
                inside_factor,
                self._socket(combine.inputs, (), 1))
            factor = self._output(combine, ("Value",), 0)
        else:
            factor = directional_factor(ray_mode == "INSIDE")

        mix = self._new("ShaderNodeMixRGB", source_type)
        mix.blend_type = "MIX"
        self._link(
            factor,
            self._socket(mix.inputs, ("Fac", "Factor"), 0),
        )
        self._link(
            occluded.socket,
            self._socket(mix.inputs, ("Color1", "A"), 1),
        )
        self._link(
            unoccluded.socket,
            self._socket(mix.inputs, ("Color2", "B"), 2),
        )
        _property_set(mix, "io_scene_max_renderer_ao", True)
        _property_set(mix, "io_scene_max_renderer_ao_source", source_type)
        _property_set(mix, "io_scene_max_renderer_ao_distance", distance)
        _property_set(mix, "io_scene_max_renderer_ao_samples", samples)
        _property_set(mix, "io_scene_max_renderer_ao_ray_mode", ray_mode)
        _property_set(mix, "io_scene_max_renderer_ao_only_local", only_local)
        _property_set(mix, "io_scene_max_renderer_ao_ignore_self", ignore_self)
        _property_set(mix, "io_scene_max_renderer_ao_node_count", len(ao_nodes))
        for property_name in (
                "calculate_from", "exclude_mode", "color_spread",
                "ray_directionality", "distribution", "falloff",
                "occlusion_mode", "screen_space_radius"):
            if property_name in ir:
                _property_set(
                    mix, "io_scene_max_renderer_ao_%s" % property_name,
                    ir[property_name])
        for property_name in ("direction_offset", "bias"):
            if property_name in ir:
                try:
                    value = [float(item) for item in ir[property_name]][:3]
                except (TypeError, ValueError, OverflowError):
                    continue
                _property_set(
                    mix, "io_scene_max_renderer_ao_%s" % property_name,
                    value)

        if renderer_token == "corona" and int(ir.get("exclude_mode", 0)) == 1:
            self.warnings.append(
                "CoronaAO object exclusion list has no Blender shader-node equivalent")
        if renderer_token in {"vray", "vraydirt"} and int(
                ir.get("occlusion_mode", 0)) != 0:
            self.warnings.append(
                "VRayDirt reflection-occlusion mode has no Blender AO equivalent")
        return BuildResult(
            self._output(mix, ("Color", "Result"), 0), mix, "color")

    def _triplanar(self, ir: Mapping[str, Any]) -> BuildResult:
        source_ir = _first(
            ir, ("input", "source", "map", "texture"), None)
        axis_sources = [ir.get(axis) for axis in ("x", "y", "z")]
        if source_ir is None:
            source_ir = next((item for item in axis_sources if item is not None), None)
        if source_ir is None:
            self.warnings.append("CoronaTriplanar has no source")
            return self._constant_color(
                ir.get("color_x", (1.0, 0.0, 0.0, 1.0)),
                "CoronaTriplanar Missing Source")

        space = _token(ir.get("coordinates", ir.get("space", "object")))
        if space in {"world", "worldspace"}:
            geometry = self._new("ShaderNodeNewGeometry", "MAX Triplanar World Position")
            coordinate = self._output(geometry, ("Position",), 0)
            coordinate_space = "world"
        else:
            coordinate, _key, _override = self._coordinate_source("Object")
            coordinate_space = "object"

        size = max(1.0e-9, abs(clamp(
            ir.get("texture_size", ir.get("size", ir.get("scale", 1.0))),
            -1.0e12, 1.0e12, 1.0)))
        offset = ir.get("offset", ir.get("frame_offset", (0.0, 0.0, 0.0)))
        rotation = ir.get("rotation", ir.get("texture_rotation", (0.0, 0.0, 0.0)))
        try:
            offset3 = tuple(float(item) for item in offset[:3])
        except (TypeError, ValueError):
            offset3 = (0.0, 0.0, 0.0)
        try:
            rotation3 = tuple(math.radians(float(item)) for item in rotation[:3])
        except (TypeError, ValueError):
            rotation3 = (0.0, 0.0, 0.0)
        while len(offset3) < 3:
            offset3 += (0.0,)
        while len(rotation3) < 3:
            rotation3 += (0.0,)

        mapping = self._new("ShaderNodeMapping", "MAX Triplanar Mapping")
        wrapper_key = str(ir.get("id", id(ir)))
        mapping["io_scene_max_map_type"] = str(
            ir.get("source_type", "Triplanar"))
        mapping["io_scene_max_triplanar_size"] = size
        mapping["io_scene_max_triplanar_space"] = coordinate_space
        self._link(coordinate, self._socket(mapping.inputs, ("Vector",), 0))
        self._set(mapping, ("Location",), tuple(
            -value / size for value in offset3), 1)
        self._set(mapping, ("Rotation",), rotation3, 2)
        self._set(mapping, ("Scale",), (1.0 / size,) * 3, 3)
        mapped = self._output(mapping, ("Vector",), 0)
        blend = clamp(ir.get("blend", 0.1), 0.0, 1.0, 0.1)

        explicit_axes = (
            not bool(ir.get("only_x", ir.get("onlyTexmapX", True)))
            and sum(item is not None for item in axis_sources) > 1)
        if not explicit_axes:
            override = {
                "key": wrapper_key + ":box",
                "vector": mapped,
                "projection": "BOX",
                "projection_blend": blend,
            }
            self.coordinate_overrides.append(override)
            try:
                built = self._build(source_ir)
            finally:
                self.coordinate_overrides.pop()
            return BuildResult(built.socket, mapping, built.semantic)

        separate = self._new("ShaderNodeSeparateXYZ", "MAX Triplanar Axes")
        self._link(mapped, self._socket(separate.inputs, ("Vector",), 0))
        components = [
            self._output(separate, ("X",), 0),
            self._output(separate, ("Y",), 1),
            self._output(separate, ("Z",), 2),
        ]
        axis_pairs = ((1, 2), (0, 2), (0, 1))
        built_axes = []
        for index, (first_index, second_index) in enumerate(axis_pairs):
            combine = self._new("ShaderNodeCombineXYZ", "MAX Triplanar Axis")
            self._link(components[first_index],
                       self._socket(combine.inputs, ("X",), 0))
            self._link(components[second_index],
                       self._socket(combine.inputs, ("Y",), 1))
            axis_vector = self._output(combine, ("Vector",), 0)
            override = {
                "key": "%s:axis:%d" % (wrapper_key, index),
                "vector": axis_vector,
                "projection": "FLAT",
            }
            self.coordinate_overrides.append(override)
            try:
                built_axes.append(self._build(
                    axis_sources[index] if axis_sources[index] is not None
                    else source_ir))
            finally:
                self.coordinate_overrides.pop()

        geometry = self._new("ShaderNodeNewGeometry", "MAX Triplanar Normal")
        normal_separate = self._new("ShaderNodeSeparateXYZ", "MAX Triplanar Weights")
        self._link(self._output(geometry, ("Normal",), 1),
                   self._socket(normal_separate.inputs, ("Vector",), 0))
        exponent = max(1.0, 1.0 / max(blend, 0.01))
        weights = []
        for index, names in enumerate((("X",), ("Y",), ("Z",))):
            absolute = self._new("ShaderNodeMath", "MAX Triplanar Weight")
            absolute.operation = "ABSOLUTE"
            self._link(self._output(normal_separate, names, index),
                       self._socket(absolute.inputs, ("Value",), 0))
            power = self._new("ShaderNodeMath", "MAX Triplanar Blend")
            power.operation = "POWER"
            self._link(self._output(absolute, ("Value",), 0),
                       self._socket(power.inputs, ("Value",), 0))
            self._set(power, ("Value",), exponent, 1)
            weights.append(self._output(power, ("Value",), 0))

        def fraction(numerator: Any, denominator_parts: Sequence[Any], label: str) -> Any:
            total = self._new("ShaderNodeMath", label + " Sum")
            total.operation = "ADD"
            self._link(denominator_parts[0], total.inputs[0])
            self._link(denominator_parts[1], total.inputs[1])
            safe = self._new("ShaderNodeMath", label + " Safe")
            safe.operation = "MAXIMUM"
            self._link(self._output(total, ("Value",), 0), safe.inputs[0])
            safe.inputs[1].default_value = 1.0e-8
            divide = self._new("ShaderNodeMath", label)
            divide.operation = "DIVIDE"
            self._link(numerator, divide.inputs[0])
            self._link(self._output(safe, ("Value",), 0), divide.inputs[1])
            return self._output(divide, ("Value",), 0), self._output(total, ("Value",), 0)

        xy_factor, xy_weight = fraction(
            weights[1], (weights[0], weights[1]), "MAX Triplanar XY")
        mix_xy = self._new("ShaderNodeMixRGB", "MAX Triplanar XY")
        self._link(xy_factor, self._socket(mix_xy.inputs, ("Fac", "Factor"), 0))
        self._link(built_axes[0].socket,
                   self._socket(mix_xy.inputs, ("Color1", "A"), 1))
        self._link(built_axes[1].socket,
                   self._socket(mix_xy.inputs, ("Color2", "B"), 2))
        z_factor, _total_weight = fraction(
            weights[2], (xy_weight, weights[2]), "MAX Triplanar Z")
        final = self._new("ShaderNodeMixRGB", "MAX Triplanar")
        self._link(z_factor, self._socket(final.inputs, ("Fac", "Factor"), 0))
        self._link(self._output(mix_xy, ("Color", "Result"), 0),
                   self._socket(final.inputs, ("Color1", "A"), 1))
        self._link(built_axes[2].socket,
                   self._socket(final.inputs, ("Color2", "B"), 2))
        final["io_scene_max_map_type"] = str(
            ir.get("source_type", "Triplanar"))
        return BuildResult(
            self._output(final, ("Color", "Result"), 0), final, "color")

    def _uvw_randomizer(self, ir: Mapping[str, Any]) -> BuildResult:
        source_ir = _first(ir, ("input", "source", "map", "texture"), None)
        if source_ir is None:
            self.warnings.append("MAX UVW Randomizer has no source")
            return self._constant_color(
                ir.get("fallback", (0.8, 0.8, 0.8, 1.0)),
                "UVW Randomizer Missing Source")
        coordinate, parent_key, parent_override = self._coordinate_source("UV")
        object_info = self._new("ShaderNodeObjectInfo", "MAX UVW Randomizer")
        random_socket = self._output(object_info, ("Random",), 5)
        seed = clamp(ir.get("seed", 0), -1.0e9, 1.0e9, 0.0)

        def random_value(salt: float) -> Any:
            multiply = self._new("ShaderNodeMath", "MAX UVW Random")
            multiply.operation = "MULTIPLY"
            self._link(random_socket, multiply.inputs[0])
            multiply.inputs[1].default_value = 17.0 + salt * 13.0
            add = self._new("ShaderNodeMath", "MAX UVW Seed")
            add.operation = "ADD"
            self._link(self._output(multiply, ("Value",), 0), add.inputs[0])
            add.inputs[1].default_value = seed * 0.61803398875 + salt
            fract = self._new("ShaderNodeMath", "MAX UVW Random")
            fract.operation = "FRACT"
            self._link(self._output(add, ("Value",), 0), fract.inputs[0])
            return self._output(fract, ("Value",), 0)

        def map_range(value_socket: Any, low: float, high: float, label: str) -> Any:
            node = self._new("ShaderNodeMapRange", label)
            try:
                node.clamp = False
            except AttributeError:
                pass
            self._link(value_socket, self._socket(node.inputs, ("Value",), 0))
            self._set(node, ("From Min",), 0.0, 1)
            self._set(node, ("From Max",), 1.0, 2)
            self._set(node, ("To Min",), low, 3)
            self._set(node, ("To Max",), high, 4)
            return self._output(node, ("Result", "Value"), 0)

        offset_min = ir.get("offset_min", (-0.0, -0.0, 0.0))
        offset_max = ir.get("offset_max", (0.0, 0.0, 0.0))
        rotation_min = ir.get("rotation_min", (0.0, 0.0, 0.0))
        rotation_max = ir.get("rotation_max", (0.0, 0.0, 0.0))
        scale_min = ir.get("scale_min", (1.0, 1.0, 1.0))
        scale_max = ir.get("scale_max", (1.0, 1.0, 1.0))

        def vector_values(minimum: Any, maximum: Any, steps: Any, label: str,
                          radians: bool = False, shared: bool = False,
                          flips: Sequence[bool] = (False, False, False)) -> Any:
            try:
                low = tuple(float(item) for item in minimum[:3])
                high = tuple(float(item) for item in maximum[:3])
                step = tuple(float(item) for item in steps[:3])
            except (TypeError, ValueError):
                low, high, step = (
                    (0.0, 0.0, 0.0), (0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0))
            while len(low) < 3:
                low += (0.0,)
            while len(high) < 3:
                high += (0.0,)
            while len(step) < 3:
                step += (0.0,)
            if radians:
                low = tuple(math.radians(item) for item in low)
                high = tuple(math.radians(item) for item in high)
                step = tuple(math.radians(item) for item in step)
            combine = self._new("ShaderNodeCombineXYZ", label)
            common = random_value(31.0) if shared else None
            for index, names in enumerate((("X",), ("Y",), ("Z",))):
                value = map_range(
                    common if common is not None else random_value(index + len(label)),
                    low[index], high[index], label)
                if abs(step[index]) > 1.0e-9:
                    divide = self._new("ShaderNodeMath", label + " Step")
                    divide.operation = "DIVIDE"
                    self._link(value, divide.inputs[0])
                    divide.inputs[1].default_value = abs(step[index])
                    rounded = self._new("ShaderNodeMath", label + " Step")
                    rounded.operation = "ROUND"
                    self._link(self._output(divide, ("Value",), 0),
                               rounded.inputs[0])
                    multiply = self._new("ShaderNodeMath", label + " Step")
                    multiply.operation = "MULTIPLY"
                    self._link(self._output(rounded, ("Value",), 0),
                               multiply.inputs[0])
                    multiply.inputs[1].default_value = abs(step[index])
                    value = self._output(multiply, ("Value",), 0)
                if index < len(flips) and bool(flips[index]):
                    choose = self._new("ShaderNodeMath", label + " Flip")
                    choose.operation = "GREATER_THAN"
                    self._link(random_value(71.0 + index), choose.inputs[0])
                    choose.inputs[1].default_value = 0.5
                    sign_scale = self._new("ShaderNodeMath", label + " Flip")
                    sign_scale.operation = "MULTIPLY_ADD"
                    self._link(self._output(choose, ("Value",), 0),
                               sign_scale.inputs[0])
                    sign_scale.inputs[1].default_value = -2.0
                    sign_scale.inputs[2].default_value = 1.0
                    signed = self._new("ShaderNodeMath", label + " Flip")
                    signed.operation = "MULTIPLY"
                    self._link(value, signed.inputs[0])
                    self._link(self._output(sign_scale, ("Value",), 0),
                               signed.inputs[1])
                    value = self._output(signed, ("Value",), 0)
                self._link(value, self._socket(combine.inputs, names, index))
            return self._output(combine, ("Vector",), 0)

        location = vector_values(
            offset_min, offset_max, ir.get("offset_step", (0.0, 0.0, 0.0)),
            "MAX UVW Offset")
        rotation = vector_values(
            rotation_min, rotation_max,
            ir.get("rotation_step", (0.0, 0.0, 0.0)),
            "MAX UVW Rotation", radians=True)
        scale = vector_values(
            scale_min, scale_max, ir.get("scale_step", (0.0, 0.0, 0.0)),
            "MAX UVW Scale", shared=bool(ir.get("lock_scale", False)),
            flips=(bool(ir.get("flip_u", False)),
                   bool(ir.get("flip_v", False)), False))
        mapping = self._new("ShaderNodeMapping", "MAX UVW Randomizer")
        wrapper_key = str(ir.get("id", id(ir)))
        mapping["io_scene_max_map_type"] = str(
            ir.get("source_type", "UVW Randomizer"))
        mapping["io_scene_max_uvw_randomizer_seed"] = seed
        self._link(coordinate, self._socket(mapping.inputs, ("Vector",), 0))
        self._link(location, self._socket(mapping.inputs, ("Location",), 1))
        self._link(rotation, self._socket(mapping.inputs, ("Rotation",), 2))
        self._link(scale, self._socket(mapping.inputs, ("Scale",), 3))
        override = {
            "key": wrapper_key + ":randomized:" + parent_key,
            "vector": self._output(mapping, ("Vector",), 0),
            "projection": parent_override.get("projection", ""),
            "projection_blend": parent_override.get("projection_blend", 0.1),
        }
        self.coordinate_overrides.append(override)
        try:
            built = self._build(source_ir)
        finally:
            self.coordinate_overrides.pop()
        return BuildResult(built.socket, mapping, built.semantic)

    def _wire(self, ir: Mapping[str, Any]) -> BuildResult:
        wire = self._new("ShaderNodeWireframe", str(ir.get("name", "Wire")))
        try:
            wire.use_pixel_size = bool(ir.get("pixel_size", False))
        except AttributeError:
            pass
        self._set(wire, ("Size",), max(0.0, clamp(ir.get("size", 0.01), -1.0e9, 1.0e9, 0.01)), 0)
        fac = self._output(wire, ("Fac",), 0)
        if not any(key in ir for key in ("wire_color", "color", "background", "input")):
            return BuildResult(fac, wire, "value")
        foreground = self._child(ir, ("wire_color", "color"), (1.0, 1.0, 1.0, 1.0))
        background = self._child(ir, ("background", "input"), (0.0, 0.0, 0.0, 1.0))
        mix = self._new("ShaderNodeMixRGB", "Wire Color")
        self._link(fac, self._socket(mix.inputs, ("Fac", "Factor"), 0))
        self._link(background.socket, self._socket(mix.inputs, ("Color1", "A"), 1))
        self._link(foreground.socket, self._socket(mix.inputs, ("Color2", "B"), 2))
        return BuildResult(self._output(mix, ("Color", "Result"), 0), mix, "color")

    def _unknown(self, ir: Mapping[str, Any]) -> BuildResult:
        source = _first(ir, ("input", "source", "map", "texture", "color"), None)
        if source is not None:
            result = self._build(source)
            try:
                result.node.label = f"{result.node.label} | Unsupported: {ir.get('source_type', ir.get('name', 'map'))}"
            except AttributeError:
                pass
            self.warnings.append(f"Unsupported map passed through: {ir.get('source_type', ir.get('name', 'unknown'))}")
            return result
        name = str(ir.get("source_type", ir.get("name", "Unknown map")))
        self.warnings.append(f"Unsupported map: {name}")
        return self._constant_color(ir.get("fallback", (1.0, 0.0, 1.0, 1.0)), f"Unsupported: {name}")

    def _output_map(self, ir: Mapping[str, Any]) -> BuildResult:
        """Reproduce the Output map's own StandardTextureOutput controls."""

        source = _first(ir, ("input", "source", "map", "texture"), None)
        if source is None:
            self.warnings.append("MAX Output map has no source texture")
            return self._constant_color(
                ir.get("fallback", (0.8, 0.8, 0.8, 1.0)),
                "MAX Output: Missing Source",
            )
        return self._apply_texture_output(self._build(source), ir)

    def _apply_texture_output(
            self, built: BuildResult, ir: Mapping[str, Any]) -> BuildResult:
        """Apply a map instance's saved StandardTextureOutput controller.

        Bitmap, Mix and Falloff each own a separate controller in a MAX file.
        Keeping this stage after the map's native calculation is important:
        two maps may share every child texture while producing different final
        colours through RGB Level, Offset, curves, Invert or Output Amount.
        """

        source_socket = built.socket
        final_node = built.node

        def affine(
                input_socket: Any, transforms: Sequence[tuple[float, float]],
                label: str) -> tuple[Any, Any]:
            if len(transforms) == 1:
                slopes = (transforms[0][0],) * 3
                offsets = (transforms[0][1],) * 3
            else:
                slopes = tuple(item[0] for item in transforms[:3])
                offsets = tuple(item[1] for item in transforms[:3])
                if len(slopes) < 3:
                    return input_socket, final_node
            current = input_socket
            current_node = final_node
            if any(abs(value - 1.0) > 1.0e-8 for value in slopes):
                scale = self._new("ShaderNodeVectorMath", label)
                if len(transforms) == 1:
                    scale.operation = "SCALE"
                    self._link(current, self._socket(scale.inputs, ("Vector",), 0))
                    self._set(scale, ("Scale",), slopes[0], 3)
                else:
                    scale.operation = "MULTIPLY"
                    self._link(current, self._socket(scale.inputs, ("Vector",), 0))
                    self._set(scale, (), slopes, 1)
                _property_set(scale, "io_scene_max_curve_scale", list(slopes))
                current = self._output(scale, ("Vector",), 0)
                current_node = scale
            if any(abs(value) > 1.0e-8 for value in offsets):
                offset = self._new("ShaderNodeVectorMath", label + " Offset")
                offset.operation = "ADD"
                self._link(current, self._socket(offset.inputs, ("Vector",), 0))
                self._set(offset, (), offsets, 1)
                _property_set(offset, "io_scene_max_curve_offset", list(offsets))
                current = self._output(offset, ("Vector",), 0)
                current_node = offset
            return current, current_node

        def curve_map(
                input_socket: Any, curves: Sequence[Sequence[Any]],
                label: str, mono: bool) -> tuple[Any, Any]:
            normalised = [
                texture_output_curve_points(curve) for curve in curves]
            normalised = [curve for curve in normalised if len(curve) >= 2]
            if not normalised:
                return input_socket, final_node
            node = self._new("ShaderNodeRGBCurve", label)
            self._link(input_socket, self._socket(node.inputs, ("Color",), 1))
            try:
                mapping = node.mapping
                mapping.use_clip = False
                mapping.extend = "EXTRAPOLATED"
                source_curves = (normalised[0],) if mono else normalised[:3]
                indices = (3,) if mono else tuple(range(len(source_curves)))
                all_points = [
                    point for curve in source_curves
                    for point in sampled_max_curve_points(curve)]
                mapping.clip_min_x = min(0.0, min(point[0] for point in all_points))
                mapping.clip_max_x = max(1.0, max(point[0] for point in all_points))
                mapping.clip_min_y = min(0.0, min(point[1] for point in all_points))
                mapping.clip_max_y = max(1.0, max(point[1] for point in all_points))
                for curve_index, source_curve in zip(indices, source_curves):
                    points = sampled_max_curve_points(source_curve)
                    target = mapping.curves[curve_index]
                    while len(target.points) > 2:
                        target.points.remove(target.points[-2])
                    target.points[0].location = points[0]
                    target.points[-1].location = points[-1]
                    target.points[0].handle_type = "VECTOR"
                    target.points[-1].handle_type = "VECTOR"
                    for point in points[1:-1]:
                        created = target.points.new(*point)
                        created.handle_type = "VECTOR"
                mapping.update()
                _property_set(node, "io_scene_max_curve_points", repr(tuple(normalised)))
            except (AttributeError, IndexError, ReferenceError, RuntimeError,
                    TypeError, ValueError) as exc:
                self.warnings.append(
                    "Cannot reproduce MAX Output map curve: %s" % exc)
                try:
                    self.nodes.remove(node)
                except (AttributeError, ReferenceError, RuntimeError, TypeError):
                    pass
                return input_socket, final_node
            return self._output(node, ("Color",), 0), node

        if bool(ir.get("enable_color_map", False)):
            if bool(ir.get("use_rgb_color_map", False)):
                curves = [
                    texture_output_curve_points(curve)
                    for curve in ir.get("output_rgb_curve_points", ())
                ]
                curves = [curve for curve in curves if curve]
                transforms = [linear_texture_output_curve(curve)
                              for curve in curves[:3]]
                if len(transforms) == 3 and all(
                        transform is not None for transform in transforms):
                    source_socket, final_node = affine(
                        source_socket, transforms,
                        "MAX Output: RGB Color Map")
                elif curves:
                    source_socket, final_node = curve_map(
                        source_socket, curves,
                        "MAX Output: RGB Color Map", False)
            else:
                curve = texture_output_curve_points(
                    ir.get("output_mono_curve_points", ()))
                transform = linear_texture_output_curve(curve)
                if transform is not None:
                    source_socket, final_node = affine(
                        source_socket, (transform,),
                        "MAX Output: Mono Color Map")
                elif curve:
                    source_socket, final_node = curve_map(
                        source_socket, (curve,),
                        "MAX Output: Mono Color Map", True)

        rgb_level = clamp(
            ir.get("rgb_level", 1.0), -1.0e6, 1.0e6, 1.0)
        if abs(rgb_level - 1.0) > 1.0e-8:
            level = self._new("ShaderNodeVectorMath", "MAX Output: RGB Level")
            level.operation = "SCALE"
            self._link(source_socket, self._socket(level.inputs, ("Vector",), 0))
            self._set(level, ("Scale",), rgb_level, 3)
            source_socket = self._output(level, ("Vector",), 0)
            final_node = level

        rgb_offset = clamp(
            ir.get("rgb_offset", 0.0), -1.0e6, 1.0e6, 0.0)
        if abs(rgb_offset) > 1.0e-8:
            offset = self._new("ShaderNodeVectorMath", "MAX Output: RGB Offset")
            offset.operation = "ADD"
            self._link(source_socket, self._socket(offset.inputs, ("Vector",), 0))
            self._set(offset, (),
                      (rgb_offset, rgb_offset, rgb_offset), 1)
            source_socket = self._output(offset, ("Vector",), 0)
            final_node = offset

        if bool(ir.get("output_invert", False)):
            invert = self._new("ShaderNodeInvert", "MAX Output: Invert")
            self._set(invert, ("Fac", "Factor"), 1.0, 0)
            self._link(source_socket, self._socket(invert.inputs, ("Color",), 1))
            source_socket = self._output(invert, ("Color",), 0)
            final_node = invert

        if bool(ir.get("output_clamp", False)):
            lower = self._new("ShaderNodeVectorMath", "MAX Output: Clamp Minimum")
            lower.operation = "MAXIMUM"
            self._link(source_socket, self._socket(lower.inputs, ("Vector",), 0))
            self._set(lower, (), (0.0, 0.0, 0.0), 1)
            upper = self._new("ShaderNodeVectorMath", "MAX Output: Clamp Maximum")
            upper.operation = "MINIMUM"
            self._link(self._output(lower, ("Vector",), 0),
                       self._socket(upper.inputs, ("Vector",), 0))
            self._set(upper, (), (1.0, 1.0, 1.0), 1)
            source_socket = self._output(upper, ("Vector",), 0)
            final_node = upper

        amount = clamp(
            ir.get("output_amount", ir.get("amount", 1.0)),
            -1.0e6, 1.0e6, 1.0)
        if abs(amount - 1.0) > 1.0e-8:
            if built.semantic == "value":
                amount_node = self._new("ShaderNodeMath", "MAX Output: Amount")
                amount_node.operation = "MULTIPLY"
                self._link(source_socket,
                           self._socket(amount_node.inputs, ("Value",), 0))
                amount_node.inputs[1].default_value = amount
                source_socket = self._output(amount_node, ("Value",), 0)
            else:
                amount_node = self._new(
                    "ShaderNodeVectorMath", "MAX Output: Amount")
                amount_node.operation = "SCALE"
                self._link(source_socket,
                           self._socket(amount_node.inputs, ("Vector",), 0))
                self._set(amount_node, ("Scale",), amount, 3)
                source_socket = self._output(amount_node, ("Vector",), 0)
            final_node = amount_node

        return BuildResult(source_socket, final_node, built.semantic)

    def _build(self, ir: Any) -> BuildResult:
        if isinstance(ir, bool):
            return self._value(float(ir))
        if isinstance(ir, (int, float)):
            return self._value(ir)
        if isinstance(ir, Sequence) and not isinstance(ir, (str, bytes, bytearray)):
            return self._constant_color(ir)
        if not isinstance(ir, Mapping):
            return self._unknown({"type": "unknown", "value": ir, "reason": "not-a-mapping"})

        key = self._key(ir)
        if key in self.memo:
            return self.memo[key]
        if key in self.visiting:
            self.warnings.append(f"Cyclic material reference: {ir.get('name', ir.get('id', 'unknown'))}")
            return self._constant_color((1.0, 0.0, 1.0, 1.0), "Cyclic material reference")
        self.visiting.add(key)
        kind = normalize_kind(_first(ir, ("type", "kind", "class", "class_name"), "unknown"))
        created_from = len(self.created_nodes)
        self._build_owner_stack.append(key)
        try:
            result = self._handlers[kind](ir)
            if (_token(ir.get("semantic", "")) == "normal"
                    and result.semantic != "shader"):
                result = BuildResult(result.socket, result.node, "normal")
            self._apply_source_node_name(
                ir, kind, key, created_from, result)
            self.memo[key] = result
            return result
        finally:
            self._build_owner_stack.pop()
            self.visiting.discard(key)

    def build(self, graph: Any, normalize: bool = True) -> BuildResult:
        """Build *graph* and return its output socket and final node."""

        normalized = normalize_ir(graph) if normalize else graph
        self.graph_roots.append(normalized)
        return self._build(normalized)

    def connect(self, result: BuildResult, target: str = "Base Color") -> Any:
        """Connect a result to a material output or to a Principled input.

        Shader results connect directly to Material Output.  Color/value/normal
        results connect through a Principled BSDF, using *target* unless the
        semantic is ``normal``.
        """

        output = next((node for node in self.nodes if getattr(node, "bl_idname", "") == "ShaderNodeOutputMaterial"), None)
        if output is None:
            output = self._new("ShaderNodeOutputMaterial", "Material Output")
        surface = self._socket(output.inputs, ("Surface",), 0)
        if result.semantic == "shader":
            self._link(result.socket, surface)
            return output

        principled = next((node for node in self.nodes if getattr(node, "bl_idname", "") == "ShaderNodeBsdfPrincipled"), None)
        if principled is None:
            principled = self._new("ShaderNodeBsdfPrincipled", "Principled BSDF")
        input_name = "Normal" if result.semantic == "normal" else target
        destination = self._socket(principled.inputs, (input_name,), 0 if input_name == "Base Color" else None)
        self._link(result.socket, destination)
        self._link(self._output(principled, ("BSDF",), 0), surface)
        return output


def build_material_graph(material: Any, graph: Any,
                         search_roots: Iterable[os.PathLike[str] | str] = (),
                         recursive_image_search: bool = True, clear: bool = False,
                         connect: bool = False, target: str = "Base Color",
                         bpy_module: Any = None) -> tuple[BuildResult, MaterialGraphBuilder]:
    """One-call public API for building a graph into a Blender material.

    Returns ``(result, builder)``.  The builder exposes ``warnings`` and
    ``created_nodes`` for import reports and regression tests.
    """

    builder = MaterialGraphBuilder(
        material,
        search_roots=search_roots,
        recursive_image_search=recursive_image_search,
        clear=clear,
        bpy_module=bpy_module,
    )
    result = builder.build(graph)
    if connect:
        builder.connect(result, target=target)
    return result, builder


__all__ = (
    "BITMAP_COLOR_ROLE",
    "BITMAP_EXTENSION",
    "BITMAP_KEY",
    "BITMAP_NON_COLOR",
    "BITMAP_PATH",
    "MISSING_BITMAP_FALLBACK_MODE",
    "MISSING_BITMAP_FALLBACK_SOURCE",
    "MISSING_BITMAP_KEY",
    "MISSING_BITMAP_PATH",
    "MISSING_BITMAP_TAG",
    "MissingTextureRelinkReport",
    "SUPPORTED_TYPES",
    "BuildResult",
    "ImageLocator",
    "MaterialGraphBuilder",
    "build_material_graph",
    "clamp",
    "clear_image_locator_cache",
    "color_map_values",
    "color_correct_values",
    "evaluate_static_color",
    "falloff_mix_curve_points",
    "find_image_path",
    "hue_degrees_to_blender",
    "max_node_type_name",
    "max_bitmap_image_extension",
    "max_bitmap_input_gamma_to_blender",
    "max_cellular_voronoi_scale",
    "max_gamma_to_blender",
    "normalize_color",
    "normalize_linear_rgba",
    "normalize_ir",
    "normalize_kind",
    "percent_offset_to_factor",
    "relink_missing_textures",
)
