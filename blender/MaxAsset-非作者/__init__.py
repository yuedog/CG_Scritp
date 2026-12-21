# SPDX-FileCopyrightText: 2023-2026 Sebastian Schrand
# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later


__author__ = "Interior Blender"
__version__ = "2.0.8"
__date__ = "09 Sep 2026"

bl_info = {
    "name": "MaxAsset",
    "author": "Interior Blender",
    "version": (2, 0, 8),
    "blender": (4, 2, 0),
    "location": "File > Import > 3DsMax (.max)",
    "description": (
        "Import MAX scenes, MAT libraries and archives with Max Asset Browser"
    ),
    "category": "Import-Export",
}


from pathlib import Path
import math

import bpy
from bpy_extras.io_utils import (
    ImportHelper,
    orientation_helper,
    axis_conversion,
    poll_file_object_drop,
)
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
    CollectionProperty,
)

if "bpy" in locals():
    import importlib
    if "i18n" in locals():
        importlib.reload(i18n)
    if "max_smoothing" in locals():
        importlib.reload(max_smoothing)
    if "import_max" in locals():
        importlib.reload(import_max)
    if "conversion_backend" in locals():
        importlib.reload(conversion_backend)
    if "asset_index" in locals():
        importlib.reload(asset_index)
    if "max_thumbnail" in locals():
        importlib.reload(max_thumbnail)
    if "material_preview" in locals():
        importlib.reload(material_preview)
    if "thumbnail_cache" in locals():
        importlib.reload(thumbnail_cache)
    if "asset_preview_queue" in locals():
        importlib.reload(asset_preview_queue)
    if "asset_browser" in locals():
        importlib.reload(asset_browser)
    if "archive_textures" in locals():
        importlib.reload(archive_textures)
    if "background_import" in locals():
        importlib.reload(background_import)
    if "blend_cache" in locals():
        importlib.reload(blend_cache)
    if "node_arrange_bridge" in locals():
        importlib.reload(node_arrange_bridge)
    if "procedural_library" in locals():
        importlib.reload(procedural_library)
    if "temp_storage" in locals():
        importlib.reload(temp_storage)
    if "zip_import" in locals():
        importlib.reload(zip_import)
    if "shell_open" in locals():
        importlib.reload(shell_open)
    if "vray_native_import" in locals():
        importlib.reload(vray_native_import)

from . import (
    archive_textures,
    asset_preview_queue,
    asset_browser,
    background_import,
    blend_cache,
    i18n,
    max_smoothing,
    max_thumbnail,
    material_preview,
    thumbnail_cache,
    node_arrange_bridge,
    procedural_library,
    shell_open,
    temp_storage,
    vray_native_import,
    zip_import,
)
from .i18n import _


def _import_cursor_location(operator, context):
    """Resolve an optional placement override from current or legacy RNA."""

    try:
        use_override = bool(getattr(
            operator, "use_placement_location", False))
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        use_override = False
    if use_override:
        try:
            location = tuple(float(value) for value in getattr(
                operator, "placement_location", ()))
            if len(location) == 3:
                return location
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            pass
    return tuple(float(value) for value in context.scene.cursor.location)


def _import_smooth_angle(operator, fallback=math.radians(30.0)):
    """Resolve Smooth by Angle for current and hot-reloaded operator RNA."""

    try:
        value = float(getattr(
            operator, "smooth_angle", fallback))
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        value = fallback
    if not math.isfinite(value):
        value = fallback
    return max(0.0, min(math.pi, value))


def _import_sources(operator):
    """Resolve selected MAX paths across current and legacy operator RNA."""

    try:
        files = tuple(getattr(operator, "files", ()) or ())
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        files = ()
    try:
        directory = Path(str(getattr(operator, "directory", "") or ""))
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        directory = Path()
    if files:
        sources = []
        for item in files:
            try:
                name = str(getattr(item, "name", "") or "")
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                name = ""
            if name:
                sources.append(directory / name)
        if sources:
            return sources
    try:
        filepath = str(getattr(operator, "filepath", "") or "")
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        filepath = ""
    return [Path(filepath)] if filepath else []


def _import_option(operator, defaults, name, fallback):
    """Read one option while tolerating stale or removed Blender RNA."""

    try:
        return getattr(operator, name)
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return defaults.get(name, fallback)


def _import_options(operator, defaults):
    """Snapshot every importer option with preferences-backed fallbacks."""

    fallbacks = {
        "scale_objects": 1.0,
        "use_auto_unit": True,
        "use_collection": False,
        "rename_shader_nodes": True,
        "use_image_search": True,
        "use_apply_matrix": True,
        "preserve_original_quad_topology": False,
        "preserve_original_gamma_2_2": False,
        "smooth_angle": math.radians(30.0),
        "object_filter": {
            'MATERIAL', 'UV', 'PRIMITIVE', 'EMPTY', 'ARMATURE', 'LIGHT',
            'CAMERA',
        },
        "axis_forward": 'Y',
        "axis_up": 'Z',
        "place_at_cursor": False,
    }
    return {
        name: _import_option(operator, defaults, name, fallback)
        for name, fallback in fallbacks.items()
    }


@orientation_helper(axis_forward='Y', axis_up='Z')
class ImportMax(bpy.types.Operator, ImportHelper):
    """Import 3DsMax files"""
    bl_idname = "import_scene.max"
    bl_label = "Import 3DsMax (.max)"
    bl_options = {'PRESET', 'UNDO'}

    filename_ext = ".max"
    filepath: StringProperty(
        subtype='FILE_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    filter_glob: StringProperty(default="*.max", options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH')
    open_file_selector: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    scale_objects: FloatProperty(
        name="Scale",
        description="Additional scale applied after automatic MAX unit conversion",
        min=0.0, max=10000.0,
        soft_min=0.0, soft_max=10000.0,
        default=1.0,
    )
    use_auto_unit: BoolProperty(
        name="Auto Unit",
        description="Read the MAX system unit and convert dimensions to Blender meters",
        default=True,
    )
    use_image_search: BoolProperty(
        name="Image Search",
        description="Search subdirectories for any associated images "
        "(Warning, may be slow)",
        default=True,
    )
    image_search_root: StringProperty(
        name="Additional Image Search Root",
        description="Optional archive root used to locate extracted textures",
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    archive_cache_directory: StringProperty(
        name="Archive Temporary Directory",
        description="Verified extracted archive directory for post-import cleanup",
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    object_filter: EnumProperty(
        name="Object Filter", options={'ENUM_FLAG'},
        items=(('MATERIAL', "Material".rjust(12), "", 'MATERIAL_DATA', 0x1),
               ('UV', "UV Maps".rjust(11), "", 'UV_DATA', 0x2),
               ('PRIMITIVE', "Primitive".rjust(13), "", 'CUBE', 0x4),
               ('EMPTY', "Empty".rjust(11), "", 'EMPTY_AXIS', 0x8),
               ('ARMATURE', "Armature".rjust(11), "", 'ARMATURE_DATA', 0x10),
               ('LIGHT', "Lights".rjust(11), "", 'LIGHT_DATA', 0x20),
               ('CAMERA', "Cameras".rjust(12), "", 'CAMERA_DATA', 0x40),
               ),
        description="Object types to import",
        default={
            'MATERIAL', 'UV', 'EMPTY', 'PRIMITIVE', 'ARMATURE', 'LIGHT',
            'CAMERA',
        },
    )
    use_collection: BoolProperty(
        name="Collection",
        description="Create a new collection",
        default=False,
    )
    rename_shader_nodes: BoolProperty(
        name="Rename Shader Nodes",
        description=(
            "Replace Blender's native Shader Node names with MAX material "
            "and map names"
        ),
        default=True,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    use_apply_matrix: BoolProperty(
        name="Apply Matrix",
        description="Use matrix to transform the objects",
        default=True,
    )
    preserve_original_quad_topology: BoolProperty(
        name="Preserve Original Quad Topology",
        description=(
            "Keep the original 3ds Max polygon and quad boundaries whenever "
            "the source mesh stores them"
        ),
        default=False,
    )
    preserve_original_gamma_2_2: BoolProperty(
        name="Preserve Original Gamma 2.2",
        description=(
            "Keep an explicitly authored MAX Bitmap Input Gamma 2.2 in "
            "Cycles and Eevee shader graphs; when disabled, Blender uses "
            "its normal sRGB image decoding"
        ),
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    smooth_angle: FloatProperty(
        name="Smooth by Angle",
        description=(
            "Add Blender's native Smooth by Angle modifier to every imported "
            "mesh using this angle"
        ),
        subtype='ANGLE',
        min=0.0,
        max=math.pi,
        default=math.radians(30.0),
    )
    place_at_cursor: BoolProperty(
        name="Place at 3D Cursor",
        description=(
            "Offset imported top-level objects so the MAX scene origin is "
            "placed at the 3D Cursor"
        ),
        default=False,
    )
    use_placement_location: BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    placement_location: FloatVectorProperty(
        subtype='TRANSLATION',
        size=3,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        import_include(layout, self)
        import_transform(layout, self)

    def execute(self, context):
        # File handlers and third-party callers may dispatch EXEC_DEFAULT
        # without visiting invoke().  Fill only properties that were not
        # explicitly supplied so every entry point still uses the shared
        # Add-on Preferences preset.
        defaults = asset_browser.apply_import_defaults(self, context)
        import_options = _import_options(self, defaults)
        cursor_location = _import_cursor_location(self, context)
        smooth_angle = _import_smooth_angle(
            self, import_options["smooth_angle"])
        import_options["smooth_angle"] = smooth_angle
        sources = _import_sources(self)
        cleanup_requested = temp_storage.cleanup_enabled(
            context, bpy_module=bpy)
        try:
            archive_cache = str(getattr(
                self, "archive_cache_directory", "") or "")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            archive_cache = ""
        image_search_root = str(_import_option(
            self, {}, "image_search_root", "") or "")
        if asset_browser.background_import_enabled(context):
            options = dict(import_options)
            options.update({
                "object_filter": sorted(import_options["object_filter"]),
                "cursor_location": [
                    float(value) for value in cursor_location
                ],
                "_pack_image_search_root": bool(
                    archive_cache and cleanup_requested),
            })
            try:
                count = background_import.start_background_imports([
                    {
                        "filepath": source,
                        "image_search_root": (
                            image_search_root or source.parent),
                        "options": options,
                        "cleanup_temporary_files": cleanup_requested,
                        "archive_cache_directory": archive_cache,
                    }
                    for source in sources
                ])
            except (OSError, RuntimeError, ValueError) as exc:
                if archive_cache:
                    cleanup_report = zip_import.finalize_archive_cache(
                        archive_cache,
                        context=context,
                        require_all_imported=False,
                        cleanup_requested=cleanup_requested,
                    )
                    if cleanup_report.errors:
                        self.report(
                            {'WARNING'},
                            _("Background import could not start; temporary "
                              "archive files were kept: %s")
                            % cleanup_report.errors[0],
                        )
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            self.report(
                {'INFO'},
                _("Queued %d MAX file(s) for background import") % count,
            )
            return {'FINISHED'}

        from . import import_max
        place_at_cursor = bool(import_options["place_at_cursor"])
        objects_before = set(bpy.data.objects) if place_at_cursor else ()
        try:
            keywords = self.as_keywords(ignore=(
                "axis_forward", "axis_up", "filter_glob", "place_at_cursor",
                "use_placement_location", "placement_location",
                "archive_cache_directory", "open_file_selector",
            ))
        except (AttributeError, ReferenceError, RuntimeError, TypeError,
                ValueError):
            keywords = {}
        keywords.update({
            name: value for name, value in import_options.items()
            if name not in {"axis_forward", "axis_up", "place_at_cursor"}
        })
        keywords["image_search_root"] = image_search_root
        if sources and not keywords.get("files") and not keywords.get("filepath"):
            keywords["filepath"] = str(sources[0])
        global_matrix = axis_conversion(
            from_forward=import_options["axis_forward"],
            from_up=import_options["axis_up"],
        ).to_4x4()
        keywords["global_matrix"] = global_matrix

        cleanup_report = None
        try:
            result = import_max.load(self, context, **keywords)
        finally:
            if archive_cache:
                cleanup_report = zip_import.finalize_archive_cache(
                    archive_cache, context=context,
                    require_all_imported=False,
                    cleanup_requested=cleanup_requested)
        if place_at_cursor and 'FINISHED' in result:
            asset_browser.place_new_objects_at_location(
                objects_before, cursor_location)
        if cleanup_report is not None and cleanup_report.errors:
            self.report(
                {'WARNING'},
                _("Import ended, but temporary archive files were kept: %s")
                % cleanup_report.errors[0],
            )
        if 'FINISHED' in result:
            for source in sources:
                asset_browser.record_import_history(source, context)
        return result

    def invoke(self, context, event):
        del event
        asset_browser.apply_import_defaults(self, context)
        if bool(_import_option(
                self, {}, "open_file_selector", False)):
            # File > Import must always start a fresh selection.  Blender can
            # restore the previous operator filepath, which used to make a
            # second menu invocation import that file immediately.
            try:
                self.files.clear()
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
            self.filepath = ""
            self.open_file_selector = False
            context.window_manager.fileselect_add(self)
            return {'RUNNING_MODAL'}
        known_path = bool(_import_sources(self))
        if not known_path:
            context.window_manager.fileselect_add(self)
            return {'RUNNING_MODAL'}
        if not asset_browser.import_options_popup_enabled(context):
            return self.execute(context)
        return self.invoke_popup(context)

    def cancel(self, context):
        archive_cache = str(_import_option(
            self, {}, "archive_cache_directory", "") or "")
        if (archive_cache and
                temp_storage.cleanup_enabled(context, bpy_module=bpy)):
            cleanup_report = zip_import.finalize_archive_cache(
                archive_cache,
                context=context,
                require_all_imported=False,
                cleanup_requested=True,
            )
            if cleanup_report.errors:
                self.report(
                    {'WARNING'},
                    _("Import cancelled; temporary archive files were kept: %s")
                    % cleanup_report.errors[0],
                )


def _draw_import_property(layout, operator, name):
    """Draw one option only when it exists on the live Blender RNA."""

    try:
        getattr(operator, name)
        layout.prop(operator, name)
    except (AttributeError, ReferenceError, RuntimeError, TypeError,
            ValueError):
        return False
    return True


def import_include(layout, operator):
    box = layout.box()
    box.label(text=_("Include"), icon='OUTLINER_OB_GROUP_INSTANCE')
    column = box.column(align=True)
    layrow = column.row(align=True)
    if _draw_import_property(layrow, operator, "use_image_search"):
        layrow.label(
            text="",
            icon='OUTLINER_OB_IMAGE'
            if _import_option(operator, {}, "use_image_search", True)
            else 'IMAGE_DATA',
        )
    _draw_import_property(column, operator, "object_filter")
    layrow = column.row(align=True)
    if _draw_import_property(layrow, operator, "use_collection"):
        layrow.label(
            text="",
            icon='OUTLINER_COLLECTION'
            if _import_option(operator, {}, "use_collection", False)
            else 'GROUP',
        )


def import_transform(layout, operator):
    box = layout.box()
    box.label(text=_("Transform"), icon='ORIENTATION_GLOBAL')
    column = box.column(align=True)
    _draw_import_property(column, operator, "use_auto_unit")
    _draw_import_property(column, operator, "scale_objects")
    layrow = column.row(align=True)
    if _draw_import_property(layrow, operator, "use_apply_matrix"):
        layrow.label(
            text="",
            icon='VIEW_ORTHO'
            if _import_option(operator, {}, "use_apply_matrix", True)
            else 'MESH_GRID',
        )
    _draw_import_property(column, operator, "smooth_angle")
    _draw_import_property(column, operator, "preserve_original_quad_topology")
    _draw_import_property(column, operator, "axis_forward")
    _draw_import_property(column, operator, "axis_up")
    _draw_import_property(column, operator, "place_at_cursor")


def assign_material_asset(obj, material):
    """Assign one imported MAT material to an object's active slot."""

    if obj is None or material is None:
        return False
    data = getattr(obj, "data", None)
    slots = getattr(data, "materials", None)
    if slots is None:
        return False
    try:
        if len(slots):
            index = min(max(0, int(obj.active_material_index)), len(slots) - 1)
            slots[index] = material
            obj.active_material_index = index
        else:
            slots.append(material)
            obj.active_material_index = 0
    except (AttributeError, IndexError, ReferenceError, RuntimeError,
            TypeError, ValueError):
        return False
    # A standalone MAT asset has no owning object while it is decoded.  Once it
    # is assigned, finish the Cycles-only displacement setup on that target.
    try:
        from . import import_max
        import_max.configure_cycles_adaptive_displacement(
            getattr(bpy.context, "scene", None), (obj,))
    except (AttributeError, ImportError, ReferenceError, RuntimeError,
            TypeError, ValueError) as exc:
        print("MaxAsset: Cycles material displacement setup skipped: %s" % exc)
    return True


class ImportMaxMaterial(bpy.types.Operator, ImportHelper):
    """Import a standalone 3ds Max material library without 3ds Max."""

    bl_idname = "import_scene.max_material"
    bl_label = "Import 3DsMax Material Library (.mat)"
    bl_description = (
        "Import materials and texture graphs from a 3ds Max MAT library")
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".mat"
    filter_glob: StringProperty(default="*.mat", options={'HIDDEN'})
    files: CollectionProperty(
        type=bpy.types.OperatorFileListElement,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    directory: StringProperty(subtype='DIR_PATH')
    image_search_root: StringProperty(
        name="Image Search Root",
        subtype='DIR_PATH',
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    use_image_search: BoolProperty(
        name="Search for Textures",
        default=True,
    )
    rename_shader_nodes: BoolProperty(
        name="Use 3ds Max Node Names",
        default=True,
    )
    preserve_original_gamma_2_2: BoolProperty(
        name="Preserve Original Gamma 2.2",
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_import_mode: EnumProperty(
        name="Repeated Material Import",
        description=(
            "Reuse the same MAT entry or create a separate material each time"
        ),
        items=(
            ('REUSE', "Reuse Same Material",
             "Reuse a compatible material from the same MAT file and entry"),
            ('NEW', "Create New Material",
             "Always create a separate Blender material datablock"),
        ),
        default='REUSE',
    )
    assign_to_active: BoolProperty(
        name="Assign to Active Object",
        description=(
            "Assign the first library material to the target or active object"),
        default=False,
    )
    target_object_name: StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    material_index: IntProperty(
        name="Material Index",
        description="Import only this entry from a multi-material MAT library",
        default=-1,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def draw(self, context):
        del context
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(self, "use_image_search")
        layout.prop(self, "rename_shader_nodes")
        layout.prop(self, "material_import_mode")
        layout.prop(self, "assign_to_active")

    def execute(self, context):
        from . import asset_browser, import_max

        if not self.properties.is_property_set(
                "preserve_original_gamma_2_2"):
            self.preserve_original_gamma_2_2 = bool(
                asset_browser.import_defaults(context).get(
                    "preserve_original_gamma_2_2", False))
        if not self.properties.is_property_set("material_import_mode"):
            self.material_import_mode = str(
                asset_browser.import_defaults(context).get(
                    "material_import_mode", 'REUSE'))

        sources = _import_sources(self)
        if not sources:
            self.report({'ERROR'}, _("No MAT library was selected"))
            return {'CANCELLED'}
        imported = []
        failures = []
        explicit_root = str(self.image_search_root or "")
        for source in sources:
            source = Path(source)
            try:
                materials = import_max.import_mat_library(
                    source,
                    image_search_root=(explicit_root or str(source.parent)),
                    use_image_search=bool(self.use_image_search),
                    rename_shader_nodes=bool(self.rename_shader_nodes),
                    preserve_original_gamma_2_2=bool(
                        self.preserve_original_gamma_2_2),
                    reuse_existing_materials=(
                        self.material_import_mode != 'NEW'),
                    material_indices=(
                        (int(self.material_index),)
                        if int(self.material_index) >= 0 else None),
                )
                imported.extend(materials)
            except Exception as exc:
                failures.append(f"{source.name}: {exc}")

        assigned = False
        if imported and self.assign_to_active:
            target = (
                bpy.data.objects.get(str(self.target_object_name))
                if self.target_object_name else context.view_layer.objects.active
            )
            assigned = assign_material_asset(target, imported[0])
            if not assigned:
                failures.append("the drop target cannot receive materials")

        if not imported:
            self.report(
                {'ERROR'},
                failures[0] if failures else _("No supported materials found"),
            )
            return {'CANCELLED'}
        message = _("Imported %d material(s)") % len(imported)
        if assigned:
            message += _(" and assigned the first material")
        if failures:
            self.report({'WARNING'}, message + "; " + failures[0])
        else:
            self.report({'INFO'}, message)
        return {'FINISHED'}


class IO_FH_max_material(bpy.types.FileHandler):
    bl_idname = "IO_FH_max_material"
    bl_label = "3DsMax Material Library"
    bl_import_operator = ImportMaxMaterial.bl_idname
    bl_file_extensions = ".mat"

    @classmethod
    def poll_drop(cls, context):
        return poll_file_object_drop(context)


class IO_FH_max(bpy.types.FileHandler):
    bl_idname = "IO_FH_max"
    bl_label = "3DsMax"
    bl_import_operator = "import_scene.max"
    bl_export_operator = "export_scene.max"
    bl_file_extensions = ".max"

    @classmethod
    def poll_drop(cls, context):
        return poll_file_object_drop(context)


def menu_func(self, context):
    del context
    operator = self.layout.operator(
        ImportMax.bl_idname, text=_("3DsMax (.max)"))
    operator.open_file_selector = True
    self.layout.operator(
        ImportMaxMaterial.bl_idname,
        text=_("3DsMax Material Library (.mat)"),
    )


def register():
    i18n.register()
    bpy.utils.register_class(ImportMax)
    bpy.utils.register_class(ImportMaxMaterial)
    bpy.utils.register_class(IO_FH_max)
    bpy.utils.register_class(IO_FH_max_material)
    bpy.types.TOPBAR_MT_file_import.append(menu_func)
    node_arrange_bridge.register()
    background_import.register()
    zip_import.register()
    asset_browser.register()
    archive_textures.register()
    shell_open.register()
    vray_native_import.register()


def unregister():
    vray_native_import.unregister()
    shell_open.unregister()
    archive_textures.unregister()
    asset_browser.unregister()
    zip_import.unregister()
    background_import.unregister()
    node_arrange_bridge.unregister()
    bpy.types.TOPBAR_MT_file_import.remove(menu_func)
    bpy.utils.unregister_class(IO_FH_max_material)
    bpy.utils.unregister_class(IO_FH_max)
    bpy.utils.unregister_class(ImportMaxMaterial)
    bpy.utils.unregister_class(ImportMax)
    i18n.unregister()


if __name__ == "__main__":
    register()
