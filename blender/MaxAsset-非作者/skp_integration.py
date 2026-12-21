"""Optional SKP Editor bridge; never imports/enables the external add-on."""
import sys


def editor_module(context=None):
    import bpy
    context = context or bpy.context
    try:
        cls = bpy.types.Operator.bl_rna_get_subclass_py('IMPORT_SCENE_OT_skp')
        if cls is None:
            return None
        module_name = cls.__module__
        for addon in context.preferences.addons:
            name = addon.module
            if (name.rsplit('.', 1)[-1] == 'sketchup_importer'
                    and (module_name == name or module_name.startswith(name + '.'))):
                return sys.modules.get(name)
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    return None


def available(context=None):
    return editor_module(context) is not None


def import_file(filepath, context=None, *, location=None):
    """Use SKP Editor's own defaults/options and conversion implementation."""
    import bpy
    context = context or bpy.context
    if not available(context):
        raise RuntimeError('Enable SKP Editor to import SketchUp assets')
    options = {}
    try:
        last = context.window_manager.operator_properties_last('import_scene.skp')
        rna = bpy.ops.import_scene.skp.get_rna_type()
        for prop in rna.properties:
            if (prop.identifier not in {'rna_type', 'filepath', 'directory',
                                        'files', 'filter_glob', 'project_mode',
                                        'use_asset_transform', 'asset_transform'}
                    and not prop.is_array
                    and prop.type in {'BOOLEAN', 'INT', 'FLOAT', 'STRING', 'ENUM'}
                    and not prop.is_readonly and last is not None):
                options[prop.identifier] = getattr(last, prop.identifier)
    except (AttributeError, ReferenceError, RuntimeError):
        options = {}
    from .asset_browser import import_defaults
    from bpy_extras.io_utils import axis_conversion
    from mathutils import Matrix
    defaults = import_defaults(context)
    if location is None:
        location = (tuple(context.scene.cursor.location) if defaults['place_at_cursor']
                    else (0.0, 0.0, 0.0))
    transform = (Matrix.Translation(location) @ axis_conversion(
        from_forward=defaults['axis_forward'], from_up=defaults['axis_up']).to_4x4()
        @ Matrix.Scale(defaults['scale_objects'], 4))
    properties = bpy.ops.import_scene.skp.get_rna_type().properties
    if 'asset_transform' not in properties:
        raise RuntimeError('Update SKP Editor to support MaxAsset placement')
    options.update(use_asset_transform=True,
                   asset_transform=tuple(value for row in transform for value in row),
                   import_auto_unit=defaults['use_auto_unit'],
                   scene_to_renderscene=False, scenes_as_camera=False, import_camera=False)
    # There is no modal UI in a background Blender verification process.
    if bpy.app.background:
        options['background_import'] = False
    return bpy.ops.import_scene.skp('EXEC_DEFAULT', filepath=str(filepath), **options)
