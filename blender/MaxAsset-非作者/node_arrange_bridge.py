"""Optional foreground bridge to Blender's official Node Arrange extension.

The importer always creates a deterministic fallback layout itself.  When the
Node Arrange extension is enabled, this module replaces that fallback with the
extension's public operator after the import operator has returned to Blender's
UI event loop.  Background workers only tag materials for the foreground
Blender process to arrange after their transfer library is appended.
"""

from __future__ import annotations

import bpy


# importlib.reload() keeps the old module dictionary.  Remove an earlier timer
# callback before replacing the function object below, otherwise Blender could
# call stale Add-on code after a development reload.
_previous_process_pending = globals().get("_process_pending")
_previous_resume_pending = globals().get("_resume_saved_pending")
for _previous_timer in (_previous_process_pending, _previous_resume_pending):
    if _previous_timer is None:
        continue
    try:
        if bpy.app.timers.is_registered(_previous_timer):
            bpy.app.timers.unregister(_previous_timer)
    except (ReferenceError, RuntimeError, ValueError):
        pass


ARRANGED_KEY = "io_scene_max_node_arranged"
STATUS_KEY = "io_scene_max_node_arrange_status"
PENDING_KEY = "io_scene_max_node_arrange_pending"
ERROR_KEY = "io_scene_max_node_arrange_error"

STATUS_PENDING = "PENDING"
STATUS_ARRANGED = "ARRANGED"
STATUS_FALLBACK = "FALLBACK"

_BATCH_SIZE = 4
_pending_materials = []
_pending_pointers = set()
_registered = False


def _set_status(material, status, *, arranged=False, pending=False):
    try:
        material[ARRANGED_KEY] = bool(arranged)
        material[STATUS_KEY] = status
        material[PENDING_KEY] = bool(pending)
        if status in {STATUS_PENDING, STATUS_ARRANGED}:
            material[ERROR_KEY] = ""
    except (ReferenceError, RuntimeError, TypeError):
        pass


def _material_pointer(material):
    try:
        return material.as_pointer()
    except (AttributeError, ReferenceError, RuntimeError):
        return 0


def _is_eligible(material):
    try:
        return bool(
            material is not None
            and material.use_nodes
            and material.node_tree is not None
            and len(material.node_tree.nodes) > 1
        )
    except (AttributeError, ReferenceError, RuntimeError):
        return False


def _operator_available():
    try:
        # bpy.ops creates a dynamic proxy even for an unknown idname, so
        # hasattr() alone incorrectly reports a disabled extension as present.
        bpy.ops.node.na_arrange_selected.get_rna_type()
        return True
    except (AttributeError, KeyError, RuntimeError):
        return False


def _ensure_timer():
    if bpy.app.background or not _registered or not _pending_materials:
        return
    try:
        if not bpy.app.timers.is_registered(_process_pending):
            bpy.app.timers.register(_process_pending, first_interval=0.1)
    except (ReferenceError, RuntimeError, ValueError):
        pass


def queue_materials(materials):
    """Queue imported materials for optional Node Arrange processing.

    This function is deliberately safe to call from Blender background mode.
    Custom properties survive the transfer ``.blend`` and let the foreground
    process continue the hand-off after appending it.
    """

    queued = 0
    candidates = []
    for material in materials or ():
        if not _is_eligible(material):
            continue
        _set_status(
            material, STATUS_PENDING, arranged=False, pending=True)
        candidates.append(material)
        queued += 1

    if bpy.app.background:
        return queued

    if not _operator_available():
        for material in candidates:
            _set_status(
                material, STATUS_FALLBACK, arranged=False, pending=False)
        return queued

    for material in candidates:
        pointer = _material_pointer(material)
        if not pointer or pointer in _pending_pointers:
            continue
        _pending_pointers.add(pointer)
        _pending_materials.append(material)
    _ensure_timer()
    return queued


def _find_node_editor_context():
    try:
        windows = tuple(bpy.context.window_manager.windows)
    except (AttributeError, ReferenceError, RuntimeError):
        return None

    # Prefer an editor whose internal navigation state is trivial to restore.
    # In particular, do not eject the user from a nested node-group path.
    for wanted_type in (
            "VIEW_3D", "PROPERTIES", "OUTLINER", "TEXT_EDITOR",
            "IMAGE_EDITOR", "NODE_EDITOR"):
        candidates = []
        for window in windows:
            screen = window.screen
            if screen is None:
                continue
            for area in screen.areas:
                if area.type != wanted_type:
                    continue
                if wanted_type == "NODE_EDITOR":
                    try:
                        space = area.spaces.active
                        if (area.ui_type != "ShaderNodeTree"
                                or len(space.path) > 1):
                            continue
                    except (AttributeError, ReferenceError):
                        continue
                region = next(
                    (item for item in area.regions if item.type == "WINDOW"),
                    None,
                )
                if region is not None:
                    candidates.append((area.width * area.height,
                                       window, area, region))
        if candidates:
            _size, window, area, region = max(
                candidates, key=lambda item: item[0])
            return window, area, region
    return None


def _remember_editor(area):
    state = {
        "type": area.type,
        "ui_type": getattr(area, "ui_type", ""),
    }
    if area.type == "NODE_EDITOR":
        space = area.spaces.active
        state.update({
            "tree_type": getattr(space, "tree_type", ""),
            "shader_type": getattr(space, "shader_type", ""),
            "pin": getattr(space, "pin", False),
            "node_tree": getattr(space, "node_tree", None),
        })
    return state


def _restore_editor(area, state):
    try:
        if state["type"] != "NODE_EDITOR":
            area.type = state["type"]
            if state.get("ui_type"):
                try:
                    area.ui_type = state["ui_type"]
                except (AttributeError, TypeError, ValueError):
                    pass
            return

        area.type = "NODE_EDITOR"
        area.ui_type = state.get("ui_type") or "ShaderNodeTree"
        space = area.spaces.active
        if state.get("tree_type"):
            space.tree_type = state["tree_type"]
        if state.get("shader_type") and hasattr(space, "shader_type"):
            space.shader_type = state["shader_type"]
        # node_tree is writable while the editor is pinned.
        space.pin = True
        space.node_tree = state.get("node_tree")
        space.pin = bool(state.get("pin", False))
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass


def _show_material(area, material):
    area.type = "NODE_EDITOR"
    area.ui_type = "ShaderNodeTree"
    space = area.spaces.active
    space.tree_type = "ShaderNodeTree"
    if hasattr(space, "shader_type"):
        space.shader_type = "OBJECT"
    space.pin = True
    space.node_tree = material.node_tree
    return space


def _arrange_material(window, area, region, material):
    tree = material.node_tree
    nodes = tuple(tree.nodes)
    selected = {node: bool(node.select) for node in nodes}
    active = tree.nodes.active
    result = None
    try:
        _show_material(area, material)
        # Changing an area's editor type rebuilds its regions.  The VIEW_3D
        # WINDOW region discovered earlier is therefore stale; obtain the new
        # Shader Editor region before constructing the override.
        region = next(
            (item for item in area.regions if item.type == "WINDOW"), None)
        if region is None:
            material[ERROR_KEY] = "Temporary Shader Editor has no WINDOW region"
            return False
        for node in nodes:
            node.select = True
        tree.nodes.active = active or (nodes[0] if nodes else None)

        with bpy.context.temp_override(
                window=window, screen=window.screen,
                area=area, region=region):
            area.tag_redraw()
            # Node dimensions and socket positions only become valid after a
            # real UI draw; Node Arrange relies on both.
            bpy.ops.wm.redraw_timer(type="DRAW", iterations=1)
            if not bpy.ops.node.na_arrange_selected.poll():
                return False
            # The import/apply operator already owns the user's undo step.
            # Suppress one extra undo entry per material arranged by this
            # deferred callback.
            result = bpy.ops.node.na_arrange_selected("EXEC_DEFAULT", False)
        if hasattr(tree, "update_tag"):
            tree.update_tag()
        return bool(result and "FINISHED" in result)
    except (AttributeError, ReferenceError, RuntimeError,
            TypeError, ValueError) as exc:
        try:
            material[ERROR_KEY] = "%s: %s" % (type(exc).__name__, exc)
        except (ReferenceError, RuntimeError, TypeError):
            pass
        return False
    finally:
        try:
            for node, was_selected in selected.items():
                node.select = was_selected
            tree.nodes.active = active
        except (AttributeError, ReferenceError, RuntimeError):
            pass


def _arrange_batch(context_info, materials):
    window, area, region = context_info
    state = _remember_editor(area)
    settings = getattr(window.scene, "na_settings", None)
    reroutes = None
    if settings is not None and hasattr(settings, "add_reroutes"):
        reroutes = bool(settings.add_reroutes)
        settings.add_reroutes = False
    try:
        return [
            _arrange_material(window, area, region, material)
            for material in materials
        ]
    finally:
        if reroutes is not None:
            try:
                settings.add_reroutes = reroutes
            except (AttributeError, ReferenceError, RuntimeError):
                pass
        _restore_editor(area, state)


def _pop_batch():
    batch = []
    while _pending_materials and len(batch) < _BATCH_SIZE:
        material = _pending_materials.pop(0)
        _pending_pointers.discard(_material_pointer(material))
        if _is_eligible(material):
            batch.append(material)
    return batch


def _process_pending():
    if not _registered or bpy.app.background:
        return None
    if not _pending_materials:
        return None
    if not _operator_available():
        for material in _pop_batch():
            _set_status(
                material, STATUS_FALLBACK, arranged=False, pending=False)
        return 0.05 if _pending_materials else None

    context_info = _find_node_editor_context()
    if context_info is None:
        # The UI may be switching workspaces or closing a temporary window.
        return 0.5

    batch = _pop_batch()
    try:
        results = _arrange_batch(context_info, batch)
    except Exception as exc:
        # A UI workspace can change between context discovery and execution.
        # Never let one invalid area terminate the timer with materials stuck
        # indefinitely in PENDING.
        results = [False] * len(batch)
        for material in batch:
            try:
                material[ERROR_KEY] = "%s: %s" % (type(exc).__name__, exc)
            except (ReferenceError, RuntimeError, TypeError):
                pass
    for index, material in enumerate(batch):
        succeeded = bool(results[index]) if index < len(results) else False
        _set_status(
            material,
            STATUS_ARRANGED if succeeded else STATUS_FALLBACK,
            arranged=succeeded,
            pending=False,
        )
    return 0.05 if _pending_materials else None


def register():
    global _registered
    _registered = True
    if bpy.app.background:
        return
    # Add-on registration runs while bpy.data is deliberately restricted.
    # Resume saved/background work on the first unrestricted UI timer instead.
    try:
        if not bpy.app.timers.is_registered(_resume_saved_pending):
            bpy.app.timers.register(_resume_saved_pending, first_interval=0.1)
    except (ReferenceError, RuntimeError, ValueError):
        pass


def _resume_saved_pending():
    if not _registered or bpy.app.background:
        return None
    try:
        materials = tuple(bpy.data.materials)
    except (AttributeError, ReferenceError, RuntimeError):
        return 0.1
    # Continue pending work saved by a background importer or a previous file.
    queue_materials(
        material for material in materials
        if bool(material.get(PENDING_KEY, False))
    )
    return None


def unregister():
    global _registered
    _registered = False
    _pending_materials.clear()
    _pending_pointers.clear()
    try:
        for timer in (_process_pending, _resume_saved_pending):
            if bpy.app.timers.is_registered(timer):
                bpy.app.timers.unregister(timer)
    except (ReferenceError, RuntimeError, ValueError):
        pass
