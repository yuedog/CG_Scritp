# -*- coding: utf-8 -*-
"""
Blender Transform for Cinema 4D 2026

G / R / S start modal move, rotate and scale operations.
X / V / Z constrain transform axes. The user can optionally swap the Y/Z
axis key mapping, so V/Z map to Z/Y instead of Y/Z. Shift+X/V/Z excludes
the mapped axis.
Numeric input sets distance, angle (degrees), or scale factor.
D toggles shared/individual pivots for the current modal operation.
Ctrl enables increment snapping. Shift enables precision movement.

This is a Python ToolData implementation intended for local use/testing.
For public distribution, replace the development plugin IDs with IDs obtained
from Maxon's Plugin ID generator.
"""

import math
import os
import time
import c4d
from c4d import gui, plugins


# -----------------------------------------------------------------------------
# Development plugin IDs. Replace with official IDs before public distribution.
# -----------------------------------------------------------------------------
PLUGIN_ID_TOOL = 1069971
PLUGIN_ID_MOVE = 1069972
PLUGIN_ID_ROTATE = 1069973
PLUGIN_ID_SCALE = 1069974
PLUGIN_ID_INSTALL_SHORTCUTS = 1069975
PLUGIN_ID_RESTORE_SHORTCUTS = 1069976
PLUGIN_ID_PREFS = 1069977
PLUGIN_ID_TOGGLE_YZ = 1069978
PLUGIN_ID_TOGGLE_PIVOT = 1069979

PLUGIN_NAME = "Blender Transform"
PLUGIN_VERSION = "0.1.9 beta"

# WorldPluginData keys. This custom build defaults to swapped Y/Z keys to
# preserve the user's latest requested layout: V -> Z axis, Z -> Y axis.
PREF_SWAP_YZ = 200
PREF_INDIVIDUAL_PIVOT = 201
PREF_VIEWPORT_MANAGER_ID = 202
DEFAULT_SWAP_YZ = True
DEFAULT_INDIVIDUAL_PIVOT = False

# Modal increments. Cinema 4D internal distance is normally centimeters.
TRANSLATE_SNAP = 10.0
ROTATE_SNAP_DEGREES = 5.0
SCALE_SNAP = 0.1
PRECISION_FACTOR = 0.1

_EPS = 1.0e-8


# -----------------------------------------------------------------------------
# Math helpers
# -----------------------------------------------------------------------------
def _vec_copy(v):
    return c4d.Vector(v.x, v.y, v.z)


def _matrix_copy(m):
    return c4d.Matrix(
        _vec_copy(m.off),
        _vec_copy(m.v1),
        _vec_copy(m.v2),
        _vec_copy(m.v3),
    )


def _dot(a, b):
    return a.x * b.x + a.y * b.y + a.z * b.z


def _cross(a, b):
    return c4d.Vector(
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    )


def _length(v):
    return math.sqrt(max(0.0, _dot(v, v)))


def _normalized(v, fallback=None):
    length = _length(v)
    if length <= _EPS:
        return _vec_copy(fallback or c4d.Vector(1.0, 0.0, 0.0))
    return v * (1.0 / length)


def _rotate_vector(v, axis, angle):
    axis = _normalized(axis, c4d.Vector(0.0, 0.0, 1.0))
    cs = math.cos(angle)
    sn = math.sin(angle)
    return v * cs + _cross(axis, v) * sn + axis * (_dot(axis, v) * (1.0 - cs))


def _scale_vector_world(v, scale):
    return c4d.Vector(v.x * scale.x, v.y * scale.y, v.z * scale.z)


def _round_step(value, step):
    if abs(step) <= _EPS:
        return value
    return round(value / step) * step


def _wrap_angle(value):
    while value > math.pi:
        value -= math.tau
    while value < -math.pi:
        value += math.tau
    return value


def _object_depth(obj):
    depth = 0
    parent = obj.GetUp()
    while parent is not None:
        depth += 1
        parent = parent.GetUp()
    return depth


_AXIS = {
    "X": c4d.Vector(1.0, 0.0, 0.0),
    "Y": c4d.Vector(0.0, 1.0, 0.0),
    "Z": c4d.Vector(0.0, 0.0, 1.0),
}

_PLANE_AXES = {
    "NOT_X": (c4d.Vector(0.0, 1.0, 0.0), c4d.Vector(0.0, 0.0, 1.0)),
    "NOT_Y": (c4d.Vector(1.0, 0.0, 0.0), c4d.Vector(0.0, 0.0, 1.0)),
    "NOT_Z": (c4d.Vector(1.0, 0.0, 0.0), c4d.Vector(0.0, 1.0, 0.0)),
}


# -----------------------------------------------------------------------------
# Shortcut management
# -----------------------------------------------------------------------------
def _bc_int(bc, key, default=0):
    try:
        value = bc[key]
        return default if value is None else int(value)
    except Exception:
        try:
            return bc.GetInt32(key, default)
        except Exception:
            return default


def _is_our_command(plugin_id):
    return plugin_id in (PLUGIN_ID_MOVE, PLUGIN_ID_ROTATE, PLUGIN_ID_SCALE)


def _shortcut_key_matches(bc, key_code):
    qualifier = _bc_int(bc, 0, 0)
    key = _bc_int(bc, 1, 0)
    return qualifier == 0 and key == key_code


def _get_preferences():
    prefs = plugins.GetWorldPluginData(PLUGIN_ID_PREFS)
    return prefs if prefs is not None else c4d.BaseContainer()


def is_yz_swap_enabled():
    prefs = _get_preferences()
    try:
        value = prefs[PREF_SWAP_YZ]
    except Exception:
        value = None
    if value is None:
        return DEFAULT_SWAP_YZ
    return bool(value)


def set_yz_swap_enabled(enabled):
    prefs = _get_preferences()
    prefs[PREF_SWAP_YZ] = bool(enabled)
    plugins.SetWorldPluginData(PLUGIN_ID_PREFS, prefs, False)


def is_individual_pivot_default():
    prefs = _get_preferences()
    try:
        value = prefs[PREF_INDIVIDUAL_PIVOT]
    except Exception:
        value = None
    if value is None:
        return DEFAULT_INDIVIDUAL_PIVOT
    return bool(value)


def set_individual_pivot_default(enabled):
    prefs = _get_preferences()
    prefs[PREF_INDIVIDUAL_PIVOT] = bool(enabled)
    plugins.SetWorldPluginData(PLUGIN_ID_PREFS, prefs, False)


def _axis_key_map():
    # V replaces the physical Y key for easier left-hand operation.
    if is_yz_swap_enabled():
        return {"X": "X", "V": "Z", "Z": "Y"}
    return {"X": "X", "V": "Y", "Z": "Z"}


def _save_shortcut_backup(entries):
    prefs = plugins.GetWorldPluginData(PLUGIN_ID_PREFS)
    if prefs is None:
        prefs = c4d.BaseContainer()

    # Do not overwrite an existing backup on every launch.
    if bool(_bc_int(prefs, 100, 0)):
        return

    if not entries:
        return

    prefs[100] = True
    prefs[101] = len(entries)

    for index, shortcut in enumerate(entries):
        base = 1000 + index * 20
        prefs[base + 0] = _bc_int(shortcut, c4d.SHORTCUT_PLUGINID, 0)
        prefs[base + 1] = _bc_int(shortcut, c4d.SHORTCUT_ADDRESS, 0)
        # Preserve up to four key strokes in a shortcut sequence.
        for stroke in range(4):
            prefs[base + 2 + stroke * 2] = _bc_int(shortcut, stroke * 10, 0)
            prefs[base + 3 + stroke * 2] = _bc_int(shortcut, stroke * 10 + 1, 0)

    plugins.SetWorldPluginData(PLUGIN_ID_PREFS, prefs, False)


def _load_shortcut_backup():
    prefs = plugins.GetWorldPluginData(PLUGIN_ID_PREFS)
    if prefs is None or not bool(_bc_int(prefs, 100, 0)):
        return []

    count = _bc_int(prefs, 101, 0)
    result = []
    for index in range(count):
        base = 1000 + index * 20
        bc = c4d.BaseContainer()
        bc[c4d.SHORTCUT_PLUGINID] = _bc_int(prefs, base + 0, 0)
        bc[c4d.SHORTCUT_ADDRESS] = _bc_int(prefs, base + 1, 0)
        for stroke in range(4):
            qualifier = _bc_int(prefs, base + 2 + stroke * 2, 0)
            key = _bc_int(prefs, base + 3 + stroke * 2, 0)
            if key:
                bc[stroke * 10] = qualifier
                bc[stroke * 10 + 1] = key
        result.append(bc)
    return result


def _get_saved_viewport_manager_id():
    prefs = _get_preferences()
    return _bc_int(prefs, PREF_VIEWPORT_MANAGER_ID, 0)


def _set_saved_viewport_manager_id(manager_id):
    if manager_id <= 0:
        return
    prefs = _get_preferences()
    prefs[PREF_VIEWPORT_MANAGER_ID] = int(manager_id)
    plugins.SetWorldPluginData(PLUGIN_ID_PREFS, prefs, False)


def _clear_shortcut_backup():
    # Preserve unrelated preferences when clearing only the shortcut backup.
    swap_enabled = is_yz_swap_enabled()
    individual_pivot = is_individual_pivot_default()
    viewport_manager_id = _get_saved_viewport_manager_id()
    prefs = c4d.BaseContainer()
    prefs[PREF_SWAP_YZ] = bool(swap_enabled)
    prefs[PREF_INDIVIDUAL_PIVOT] = bool(individual_pivot)
    if viewport_manager_id > 0:
        prefs[PREF_VIEWPORT_MANAGER_ID] = int(viewport_manager_id)
    plugins.SetWorldPluginData(PLUGIN_ID_PREFS, prefs, False)


def _shortcut_signature(bc):
    values = [
        _bc_int(bc, c4d.SHORTCUT_PLUGINID, 0),
        _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0),
    ]
    for stroke in range(4):
        values.append(_bc_int(bc, stroke * 10, 0))
        values.append(_bc_int(bc, stroke * 10 + 1, 0))
    return tuple(values)


def _shortcut_exists(target):
    signature = _shortcut_signature(target)
    for index in range(gui.GetShortcutCount()):
        if _shortcut_signature(gui.GetShortcut(index)) == signature:
            return True
    return False


def _owner_name(manager_id):
    if manager_id <= 0:
        return ""
    try:
        owner = plugins.FindPlugin(manager_id)
        return "" if owner is None else str(owner.GetName() or "")
    except Exception:
        return ""


def _find_viewport_manager_id():
    """Resolve the shortcut manager ID which owns the regular 3D viewport."""
    saved = _get_saved_viewport_manager_id()
    if saved > 0:
        return saved

    # Toggle Active View is a viewport-owned command in Cinema 4D. Additional
    # symbolic command IDs are used when exposed by a particular C4D build.
    probe_ids = {13640}
    for symbol in (
        "ID_VIEW_FRAME_ALL",
        "ID_VIEW_FRAME_SELECTED",
        "ID_VIEW_CENTER",
        "ID_VIEW_TOGGLE_ACTIVE",
    ):
        value = getattr(c4d, symbol, 0)
        if isinstance(value, int) and value > 0:
            probe_ids.add(value)

    shortcut_sets = []
    for index in range(gui.GetShortcutCount()):
        shortcut_sets.append(gui.GetShortcut(index))
    shortcut_sets.extend(_load_shortcut_backup())

    for bc in shortcut_sets:
        plugin_id = _bc_int(bc, c4d.SHORTCUT_PLUGINID, 0)
        manager_id = _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0)
        if plugin_id in probe_ids and manager_id > 0:
            _set_saved_viewport_manager_id(manager_id)
            return manager_id

    # Fallback for unusual shortcut sets: inspect manager plugin names. Keep
    # the matching strict so Texture View, Picture Viewer and Timeline are not
    # mistaken for the 3D viewport.
    addresses = {
        _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0)
        for bc in shortcut_sets
        if _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0) > 0
    }
    exact_names = {
        "viewport", "3d viewport", "editor viewport", "editor view",
        "视口", "3d视口", "三维视口", "编辑器视图",
    }
    for manager_id in addresses:
        name = _owner_name(manager_id).strip().lower().replace(" ", " ")
        if name in exact_names:
            _set_saved_viewport_manager_id(manager_id)
            return manager_id

    return 0


def _make_shortcut(plugin_id, character, manager_id):
    bc = c4d.BaseContainer()
    bc[c4d.SHORTCUT_PLUGINID] = plugin_id
    bc[c4d.SHORTCUT_ADDRESS] = int(manager_id)
    # Explicitly mark this as the command itself, not its option dialog.
    if hasattr(c4d, "SHORTCUT_OPTIONMODE"):
        bc[c4d.SHORTCUT_OPTIONMODE] = 0
    bc[0] = 0
    bc[1] = ord(character.upper())
    return bc


def _find_our_shortcut(plugin_id, character, manager_id):
    """Return True when a viewport-scoped shortcut is bound to plugin_id."""
    key_code = ord(character.upper())
    for index in range(gui.GetShortcutCount()):
        bc = gui.GetShortcut(index)
        if (_bc_int(bc, c4d.SHORTCUT_PLUGINID, 0) == plugin_id and
                _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0) == manager_id and
                _bc_int(bc, 0, 0) == 0 and
                _bc_int(bc, 1, 0) == key_code):
            return True
    return False


def _restore_backup_outside_viewport(viewport_manager_id):
    """Migrate backups made by pre-0.1.9 global shortcut installation."""
    restored = 0
    for bc in _load_shortcut_backup():
        manager_id = _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0)
        if manager_id == viewport_manager_id:
            continue
        if not _shortcut_exists(bc) and gui.AddShortcut(bc):
            restored += 1
    return restored


def install_shortcuts(silent=False):
    """Assign G/R/S only to the 3D viewport and preserve other editors."""
    target_keys = {ord("G"), ord("R"), ord("S")}
    conflicts = []
    remove_indices = []

    try:
        viewport_manager_id = _find_viewport_manager_id()
        if viewport_manager_id <= 0:
            message = (
                "无法识别 Cinema 4D 的 3D 视图快捷键管理器。\n\n"
                "为避免再次覆盖 UV、曲线和时间线快捷键，本次没有写入全局 G/R/S。\n"
                "请把 Python 控制台中 Blender Transform 的输出发给开发者。"
            )
            if not silent:
                gui.MessageDialog(message)
            print("[Blender Transform] Viewport manager could not be resolved; shortcuts unchanged.")
            return False

        # Older versions removed G/R/S from every manager. Restore saved entries
        # for UV, Timeline, Curve Editor, Node Editor, etc. before installing the
        # new viewport-only bindings.
        restored_count = _restore_backup_outside_viewport(viewport_manager_id)

        count = gui.GetShortcutCount()
        for index in range(count):
            bc = gui.GetShortcut(index)
            key = _bc_int(bc, 1, 0)
            qualifier = _bc_int(bc, 0, 0)
            plugin_id = _bc_int(bc, c4d.SHORTCUT_PLUGINID, 0)
            manager_id = _bc_int(bc, c4d.SHORTCUT_ADDRESS, 0)

            # Remove global bindings left behind by v0.1.8 and older, plus any
            # duplicate bindings of our own command.
            if _is_our_command(plugin_id):
                remove_indices.append(index)
                continue

            # Only replace plain G/R/S that belong to the normal 3D viewport.
            if (manager_id == viewport_manager_id and qualifier == 0 and
                    key in target_keys):
                remove_indices.append(index)
                conflicts.append(bc)

        _save_shortcut_backup(conflicts)

        for index in reversed(remove_indices):
            gui.RemoveShortcut(index)

        added = [
            gui.AddShortcut(_make_shortcut(PLUGIN_ID_MOVE, "G", viewport_manager_id)),
            gui.AddShortcut(_make_shortcut(PLUGIN_ID_ROTATE, "R", viewport_manager_id)),
            gui.AddShortcut(_make_shortcut(PLUGIN_ID_SCALE, "S", viewport_manager_id)),
        ]

        try:
            gui.UpdateMenus()
            gui.GeUpdateUI()
        except Exception:
            pass

        verified = [
            _find_our_shortcut(PLUGIN_ID_MOVE, "G", viewport_manager_id),
            _find_our_shortcut(PLUGIN_ID_ROTATE, "R", viewport_manager_id),
            _find_our_shortcut(PLUGIN_ID_SCALE, "S", viewport_manager_id),
        ]
        ok = all(bool(item) for item in added) and all(verified)
        owner = _owner_name(viewport_manager_id) or str(viewport_manager_id)

        print(
            "[Blender Transform] Viewport-only shortcuts: manager={} ({!r}), "
            "restored_other_editor_entries={}.".format(
                viewport_manager_id, owner, restored_count
            )
        )

        if not silent:
            if ok:
                gui.MessageDialog(
                    "Blender Transform 快捷键已限制到 3D 视图。\n\n"
                    "3D 视图：G / R / S 使用 Blender 模态变换。\n"
                    "UV、曲线、时间线、节点等编辑器：保留原快捷键。\n\n"
                    "已恢复其他编辑器快捷键：{} 条。".format(restored_count)
                )
            else:
                gui.MessageDialog(
                    "3D 视图快捷键写入后校验失败。\n\n"
                    "请打开 Python 控制台并复制 Blender Transform 的输出。"
                )
        return ok
    except Exception as exc:
        if not silent:
            gui.MessageDialog("安装快捷键失败：\n{}".format(exc))
        print("[Blender Transform] Shortcut installation failed:", exc)
        return False


def restore_shortcuts(silent=False):
    """Remove plugin shortcuts and restore the first saved conflict set."""
    try:
        remove_indices = []
        count = gui.GetShortcutCount()
        for index in range(count):
            bc = gui.GetShortcut(index)
            plugin_id = _bc_int(bc, c4d.SHORTCUT_PLUGINID, 0)
            if _is_our_command(plugin_id):
                remove_indices.append(index)

        for index in reversed(remove_indices):
            gui.RemoveShortcut(index)

        backup = _load_shortcut_backup()
        for bc in backup:
            if not _shortcut_exists(bc):
                gui.AddShortcut(bc)

        _clear_shortcut_backup()

        try:
            gui.UpdateMenus()
            gui.GeUpdateUI()
        except Exception:
            pass

        if not silent:
            gui.MessageDialog("Blender Transform 的 G/R/S 快捷键已移除，原快捷键已恢复。")
        return True
    except Exception as exc:
        if not silent:
            gui.MessageDialog("恢复快捷键失败：\n{}".format(exc))
        print("[Blender Transform] Shortcut restoration failed:", exc)
        return False


# -----------------------------------------------------------------------------
# Selection capture
# -----------------------------------------------------------------------------
def _selected_indices(base_select, count):
    if base_select is None:
        return []
    return [index for index in range(count) if base_select.IsSelected(index)]


def _component_indices(obj, mode):
    if mode == getattr(c4d, "Mpoints", -1) and isinstance(obj, c4d.PointObject):
        return _selected_indices(obj.GetPointS(), obj.GetPointCount())

    if mode == getattr(c4d, "Mpolygons", -1) and isinstance(obj, c4d.PolygonObject):
        selected_polys = _selected_indices(obj.GetPolygonS(), obj.GetPolygonCount())
        points = set()
        polygons = obj.GetAllPolygons()
        for poly_index in selected_polys:
            poly = polygons[poly_index]
            points.update((poly.a, poly.b, poly.c, poly.d))
        return sorted(points)

    if mode == getattr(c4d, "Medges", -1) and isinstance(obj, c4d.PolygonObject):
        edge_selection = obj.GetEdgeS()
        polygons = obj.GetAllPolygons()
        points = set()
        for poly_index, poly in enumerate(polygons):
            edges = (
                (poly.a, poly.b),
                (poly.b, poly.c),
                (poly.c, poly.d),
                (poly.d, poly.a),
            )
            for edge_index, (a, b) in enumerate(edges):
                if a == b:
                    continue
                if edge_selection.IsSelected(poly_index * 4 + edge_index):
                    points.add(a)
                    points.add(b)
        return sorted(points)

    return []


def _active_objects(doc):
    try:
        result = doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_NONE)
    except Exception:
        result = []
    if not result:
        active = doc.GetActiveObject()
        result = [active] if active is not None else []
    return result


def _capture_entries(doc):
    mode = doc.GetMode()
    component_mode = mode in (
        getattr(c4d, "Mpoints", -1001),
        getattr(c4d, "Medges", -1002),
        getattr(c4d, "Mpolygons", -1003),
    )

    objects = _active_objects(doc)
    entries = []
    pivot_sum = c4d.Vector(0.0, 0.0, 0.0)
    pivot_count = 0

    if component_mode:
        for obj in objects:
            indices = _component_indices(obj, mode)
            if not indices or not isinstance(obj, c4d.PointObject):
                continue

            matrix = _matrix_copy(obj.GetMg())
            points = [_vec_copy(p) for p in obj.GetAllPoints()]
            entry_pivot_sum = c4d.Vector(0.0, 0.0, 0.0)
            for index in indices:
                world_point = matrix * points[index]
                entry_pivot_sum += world_point
                pivot_sum += world_point
                pivot_count += 1
            entry_pivot = entry_pivot_sum * (1.0 / float(len(indices)))
            entries.append({
                "kind": "points",
                "obj": obj,
                "matrix": matrix,
                "inverse": ~matrix,
                "pivot": entry_pivot,
                "points": points,
                # Reuse one working array instead of cloning every point of the
                # mesh on every mouse event. Only selected entries are changed.
                "working_points": [_vec_copy(p) for p in points],
                "indices": indices,
            })
    else:
        for obj in objects:
            if obj is None:
                continue
            matrix = _matrix_copy(obj.GetMg())
            entries.append({
                "kind": "object",
                "obj": obj,
                "matrix": matrix,
                "pivot": _vec_copy(matrix.off),
                "depth": _object_depth(obj),
            })
            pivot_sum += matrix.off
            pivot_count += 1

    if pivot_count <= 0:
        return [], c4d.Vector(0.0, 0.0, 0.0)

    return entries, pivot_sum * (1.0 / float(pivot_count))


# -----------------------------------------------------------------------------
# Modal transform session
# -----------------------------------------------------------------------------
class TransformSession(object):
    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.mode = None
        self.constraint = None
        self.numeric = ""
        self.individual_pivots = False
        self.doc = None
        self.entries = []
        self.pivot = c4d.Vector(0.0, 0.0, 0.0)
        self.previous_action = None
        self.start_mouse = None
        self.current_mouse = None
        self.start_pointer_angle = None
        self.last_pointer_angle = None
        self.accumulated_angle = 0.0
        self.undo_open = False
        self._updating = False
        # GetCursorInfo can be called again by a redraw without any actual
        # mouse/input change. Reapplying the transform and enqueueing another
        # redraw in that case causes an expensive feedback loop.
        self._last_update_signature = None
        self._last_status_text = None
        # Viewport HUD hint for the current pivot mode. The hint is always
        # visible during a modal transform; pressing D briefly changes it to
        # an explicit confirmation message.
        self._pivot_notice_text = ""
        self._pivot_notice_until = 0.0
        self.object_entries = []
        # Projection data is stable for the duration of a modal operation as
        # long as the user does not navigate the camera. Caching it removes
        # several WS()/SW() bridge calls from every mouse packet.
        self._projection = None

    def begin(self, doc, mode):
        if doc is None:
            return False

        if self.active:
            self.cancel(doc, restore_tool=False)

        entries, pivot = _capture_entries(doc)
        if not entries:
            try:
                c4d.StatusSetText("Blender Transform：没有可变换的选择")
            except Exception:
                pass
            return False

        self.reset()
        self.active = True
        self.mode = mode
        self.individual_pivots = is_individual_pivot_default()
        self.doc = doc
        self.entries = entries
        self.object_entries = sorted(
            (entry for entry in entries if entry["kind"] == "object"),
            key=lambda item: item.get("depth", 0),
        )
        self.pivot = pivot
        self.previous_action = doc.GetAction()

        doc.StartUndo()
        self.undo_open = True
        for entry in entries:
            doc.AddUndo(c4d.UNDOTYPE_CHANGE, entry["obj"])
        return True

    def _finish_undo(self):
        if self.undo_open and self.doc is not None:
            self.doc.EndUndo()
        self.undo_open = False

    def confirm(self, doc, restore_tool=True):
        if not self.active:
            return
        previous_action = self.previous_action
        self._finish_undo()
        self.active = False
        self.entries = []
        c4d.EventAdd()
        if restore_tool and previous_action not in (None, PLUGIN_ID_TOOL):
            try:
                doc.SetAction(previous_action)
            except Exception:
                pass
        self.reset()

    def cancel(self, doc, restore_tool=True):
        if not self.active:
            return
        previous_action = self.previous_action
        self._restore_originals()
        self._finish_undo()
        self.active = False
        c4d.EventAdd()
        if restore_tool and previous_action not in (None, PLUGIN_ID_TOOL):
            try:
                doc.SetAction(previous_action)
            except Exception:
                pass
        self.reset()

    def _restore_originals(self):
        for entry in self.object_entries:
            obj = entry["obj"]
            if obj is not None:
                obj.SetMg(_matrix_copy(entry["matrix"]))

        for entry in self.entries:
            if entry["kind"] != "points":
                continue
            obj = entry["obj"]
            if obj is None:
                continue
            obj.SetAllPoints([_vec_copy(p) for p in entry["points"]])
            obj.Message(c4d.MSG_UPDATE)

    def _build_projection_cache(self, bd):
        """Cache screen/world projection values used throughout the modal run."""
        pivot_screen = bd.WS(self.pivot)
        sample_size = 100.0
        axis_screen = {}
        for name, axis in _AXIS.items():
            projected = bd.WS(self.pivot + axis * sample_size)
            axis_screen[name] = (
                projected.x - pivot_screen.x,
                projected.y - pivot_screen.y,
            )

        try:
            start_world = bd.SW(c4d.Vector(
                self.start_mouse[0], self.start_mouse[1], pivot_screen.z))
            world_x = bd.SW(c4d.Vector(
                self.start_mouse[0] + 1.0, self.start_mouse[1], pivot_screen.z)) - start_world
            world_y = bd.SW(c4d.Vector(
                self.start_mouse[0], self.start_mouse[1] + 1.0, pivot_screen.z)) - start_world
        except Exception:
            world_x = c4d.Vector(1.0, 0.0, 0.0)
            world_y = c4d.Vector(0.0, -1.0, 0.0)

        try:
            p0 = bd.SW(c4d.Vector(pivot_screen.x, pivot_screen.y, pivot_screen.z))
            p1 = bd.SW(c4d.Vector(pivot_screen.x, pivot_screen.y, pivot_screen.z + 100.0))
            view_axis = _normalized(p1 - p0, c4d.Vector(0.0, 0.0, 1.0))
        except Exception:
            view_axis = c4d.Vector(0.0, 0.0, 1.0)

        sx = self.start_mouse[0] - pivot_screen.x
        sy = self.start_mouse[1] - pivot_screen.y
        self._projection = {
            "pivot_screen": pivot_screen,
            "sample_size": sample_size,
            "axis_screen": axis_screen,
            "world_x": world_x,
            "world_y": world_y,
            "view_axis": view_axis,
            "scale_sx": sx,
            "scale_sy": sy,
            "scale_denominator": sx * sx + sy * sy,
        }

    def initialize_mouse(self, bd, x, y):
        self.start_mouse = (float(x), float(y))
        self.current_mouse = self.start_mouse
        self.accumulated_angle = 0.0
        self._build_projection_cache(bd)
        pivot_screen = self._projection["pivot_screen"]
        pointer_angle = math.atan2(y - pivot_screen.y, x - pivot_screen.x)
        self.start_pointer_angle = pointer_angle
        self.last_pointer_angle = pointer_angle

    def update_pointer_angle(self, bd, x, y):
        pivot_screen = self._projection["pivot_screen"] if self._projection else bd.WS(self.pivot)
        angle = math.atan2(y - pivot_screen.y, x - pivot_screen.x)
        if self.last_pointer_angle is None:
            self.last_pointer_angle = angle
        else:
            self.accumulated_angle += _wrap_angle(angle - self.last_pointer_angle)
            self.last_pointer_angle = angle

    def set_constraint(self, axis, exclude=False):
        self.constraint = ("NOT_" + axis) if exclude else axis

    def toggle_individual_pivots(self):
        self.individual_pivots = not self.individual_pivots
        pivot_mode = "独立轴心" if self.individual_pivots else "共同轴心"
        self._pivot_notice_text = "已切换：{}".format(pivot_mode)
        self._pivot_notice_until = time.monotonic() + 1.25
        self._last_update_signature = None
        self._last_status_text = None

    def pivot_hint_text(self):
        if self._pivot_notice_text and time.monotonic() < self._pivot_notice_until:
            return self._pivot_notice_text
        pivot_mode = "独立轴心" if self.individual_pivots else "共同轴心"
        return "轴心：{}  |  D 切换".format(pivot_mode)

    def append_numeric(self, char):
        if char == ",":
            char = "."
        if char == "-":
            if self.numeric.startswith("-"):
                self.numeric = self.numeric[1:]
            else:
                self.numeric = "-" + self.numeric
            return
        if char == "." and "." in self.numeric:
            return
        self.numeric += char

    def backspace_numeric(self):
        self.numeric = self.numeric[:-1]

    def numeric_value(self):
        if self.numeric in ("", "-", ".", "-."):
            return None
        try:
            return float(self.numeric)
        except ValueError:
            return None

    def _poll_modifier(self, key_name):
        key = getattr(c4d, key_name, None)
        if key is None:
            return False
        state = c4d.BaseContainer()
        try:
            if gui.GetInputState(c4d.BFM_INPUT_KEYBOARD, key, state):
                return bool(_bc_int(state, c4d.BFM_INPUT_VALUE, 0))
        except Exception:
            return False
        return False

    def _view_axis(self, bd):
        if self._projection is not None:
            return self._projection["view_axis"]
        return c4d.Vector(0.0, 0.0, 1.0)

    def _camera_plane_delta(self, bd, x, y):
        dx = x - self.start_mouse[0]
        dy = y - self.start_mouse[1]
        if self._projection is not None:
            return self._projection["world_x"] * dx + self._projection["world_y"] * dy
        return c4d.Vector(dx, -dy, 0.0)

    def _axis_delta(self, bd, x, y, axis):
        sample_size = 100.0
        if abs(axis.x) > 0.5:
            name = "X"
        elif abs(axis.y) > 0.5:
            name = "Y"
        else:
            name = "Z"
        if self._projection is not None:
            sx, sy = self._projection["axis_screen"][name]
            sample_size = self._projection["sample_size"]
        else:
            sx, sy = 1.0, 0.0
        length_sq = sx * sx + sy * sy
        dx = x - self.start_mouse[0]
        dy = y - self.start_mouse[1]
        if length_sq <= _EPS:
            return axis * ((dx - dy) * 0.5)
        amount = ((dx * sx + dy * sy) / length_sq) * sample_size
        return axis * amount

    def _plane_delta(self, bd, x, y, axis_a, axis_b):
        sample_size = 100.0
        def axis_name(axis):
            if abs(axis.x) > 0.5:
                return "X"
            if abs(axis.y) > 0.5:
                return "Y"
            return "Z"

        if self._projection is not None:
            ax, ay = self._projection["axis_screen"][axis_name(axis_a)]
            bx, by = self._projection["axis_screen"][axis_name(axis_b)]
            sample_size = self._projection["sample_size"]
        else:
            ax, ay = 1.0, 0.0
            bx, by = 0.0, 1.0

        dx = x - self.start_mouse[0]
        dy = y - self.start_mouse[1]
        determinant = ax * by - ay * bx
        if abs(determinant) <= _EPS:
            raw = self._camera_plane_delta(bd, x, y)
            normal = _normalized(_cross(axis_a, axis_b), c4d.Vector(1.0, 0.0, 0.0))
            return raw - normal * _dot(raw, normal)

        amount_a = ((dx * by - dy * bx) / determinant) * sample_size
        amount_b = ((ax * dy - ay * dx) / determinant) * sample_size
        return axis_a * amount_a + axis_b * amount_b

    def _raw_translation(self, bd, x, y):
        if self.constraint in _AXIS:
            return self._axis_delta(bd, x, y, _AXIS[self.constraint])
        if self.constraint in _PLANE_AXES:
            axis_a, axis_b = _PLANE_AXES[self.constraint]
            return self._plane_delta(bd, x, y, axis_a, axis_b)
        return self._camera_plane_delta(bd, x, y)

    def _translation(self, bd, x, y, precision, snap):
        delta = self._raw_translation(bd, x, y)
        number = self.numeric_value()
        if number is not None:
            direction = _normalized(delta, None)
            if _length(delta) <= _EPS:
                if self.constraint in _AXIS:
                    direction = _AXIS[self.constraint]
                elif self.constraint in _PLANE_AXES:
                    direction = _PLANE_AXES[self.constraint][0]
                else:
                    direction = c4d.Vector(1.0, 0.0, 0.0)
            delta = direction * number
        else:
            if precision:
                delta *= PRECISION_FACTOR
            if snap:
                delta = c4d.Vector(
                    _round_step(delta.x, TRANSLATE_SNAP),
                    _round_step(delta.y, TRANSLATE_SNAP),
                    _round_step(delta.z, TRANSLATE_SNAP),
                )
        return delta

    def _scale(self, bd, x, y, precision, snap):
        number = self.numeric_value()
        if number is not None:
            factor = number
        else:
            pivot_screen = self._projection["pivot_screen"] if self._projection else bd.WS(self.pivot)
            if self._projection is not None:
                sx = self._projection["scale_sx"]
                sy = self._projection["scale_sy"]
                denominator = self._projection["scale_denominator"]
            else:
                sx = self.start_mouse[0] - pivot_screen.x
                sy = self.start_mouse[1] - pivot_screen.y
                denominator = sx * sx + sy * sy
            cx = x - pivot_screen.x
            cy = y - pivot_screen.y
            if denominator <= 16.0:
                factor = 1.0 + ((x - self.start_mouse[0]) - (y - self.start_mouse[1])) * 0.01
            else:
                factor = (cx * sx + cy * sy) / denominator

            if precision:
                factor = 1.0 + (factor - 1.0) * PRECISION_FACTOR
            if snap:
                factor = _round_step(factor, SCALE_SNAP)

        if self.constraint == "X":
            return c4d.Vector(factor, 1.0, 1.0)
        if self.constraint == "Y":
            return c4d.Vector(1.0, factor, 1.0)
        if self.constraint == "Z":
            return c4d.Vector(1.0, 1.0, factor)
        if self.constraint == "NOT_X":
            return c4d.Vector(1.0, factor, factor)
        if self.constraint == "NOT_Y":
            return c4d.Vector(factor, 1.0, factor)
        if self.constraint == "NOT_Z":
            return c4d.Vector(factor, factor, 1.0)
        return c4d.Vector(factor, factor, factor)

    def _rotation(self, bd, precision, snap):
        number = self.numeric_value()
        if number is not None:
            angle = math.radians(number)
        else:
            angle = self.accumulated_angle
            if precision:
                angle *= PRECISION_FACTOR
            if snap:
                angle = math.radians(_round_step(math.degrees(angle), ROTATE_SNAP_DEGREES))

        if self.constraint in _AXIS:
            axis = _AXIS[self.constraint]
        else:
            axis = self._view_axis(bd)
        return axis, angle

    def _build_operation_matrix(self, transform):
        """Build the uncentered native C4D operation matrix."""
        kind = transform[0]
        if kind == "G":
            return c4d.utils.MatrixMove(transform[1])
        if kind == "S":
            return c4d.utils.MatrixScale(transform[1])
        return c4d.utils.RotAxisToMatrix(transform[1], transform[2])

    def _matrix_around_pivot(self, operation, pivot):
        """Center a zero-offset rotation/scale matrix around a world pivot."""
        result = _matrix_copy(operation)
        result.off = pivot - operation * pivot
        return result

    def _apply_transform(self, transform):
        # Matrix construction and multiplication are implemented inside C4D and
        # are substantially cheaper than doing Rodrigues/vector math in Python.
        kind = transform[0]
        operation = self._build_operation_matrix(transform)
        use_individual = self.individual_pivots and kind in ("R", "S")
        shared_world_transform = (
            None if use_individual
            else operation if kind == "G"
            else self._matrix_around_pivot(operation, self.pivot)
        )

        for entry in self.object_entries:
            obj = entry["obj"]
            if obj is None:
                continue
            world_transform = (
                self._matrix_around_pivot(operation, entry["pivot"])
                if use_individual else shared_world_transform
            )
            obj.SetMg(world_transform * entry["matrix"])

        for entry in self.entries:
            if entry["kind"] != "points":
                continue
            obj = entry["obj"]
            if obj is None:
                continue
            world_transform = (
                self._matrix_around_pivot(operation, entry["pivot"])
                if use_individual else shared_world_transform
            )
            original = entry["points"]
            working = entry["working_points"]
            local_transform = entry["inverse"] * world_transform * entry["matrix"]
            for index in entry["indices"]:
                working[index] = local_transform * original[index]
            obj.SetAllPoints(working)
            obj.Message(c4d.MSG_UPDATE)

    def _redraw_preview(self, bd):
        """Redraw only the current viewport without broadcasting a UI event."""
        flags = 0
        for name in (
            "DRAWFLAGS_ONLY_BASEDRAW",
            "DRAWFLAGS_NO_ANIMATION",
            "DRAWFLAGS_NO_EXPRESSIONS",
            "DRAWFLAGS_INMOVE",
        ):
            flags |= getattr(c4d, name, 0)
        try:
            if flags and c4d.DrawViews(flags, bd):
                return
        except Exception:
            pass

        # Fallback for builds where a direct BaseDraw refresh is unavailable.
        event_flags = getattr(c4d, "EVENT_ENQUEUE_REDRAW", 0)
        event_flags |= getattr(c4d, "EVENT_NOEXPRESSION", 0)
        c4d.EventAdd(event_flags)

    def update(self, bd, x, y):
        if not self.active or self._updating:
            return False
        if self.start_mouse is None:
            self.initialize_mouse(bd, x, y)
            self._last_update_signature = None
            return False

        x = float(x)
        y = float(y)
        precision = self._poll_modifier("KEY_SHIFT")
        snap = self._poll_modifier("KEY_CTRL")
        signature = (
            round(x, 3), round(y, 3), precision, snap,
            self.mode, self.constraint, self.numeric, self.individual_pivots,
        )

        # A redraw commonly invokes GetCursorInfo again at the exact same
        # coordinates. Do nothing until mouse/modifier/numeric state changes.
        if signature == self._last_update_signature:
            return False

        self._last_update_signature = signature
        self.current_mouse = (x, y)
        if self.mode == "R":
            self.update_pointer_angle(bd, x, y)

        try:
            self._updating = True
            if self.mode == "G":
                transform = ("G", self._translation(bd, x, y, precision, snap))
            elif self.mode == "S":
                transform = ("S", self._scale(bd, x, y, precision, snap))
            else:
                axis, angle = self._rotation(bd, precision, snap)
                transform = ("R", axis, angle)
            self._apply_transform(transform)

            # Keep the preview local to the current viewport. EventAdd() emits
            # a core message and refreshes unrelated managers, which adds visible
            # latency to a high-frequency modal operation.
            self._redraw_preview(bd)
            return True
        finally:
            self._updating = False

    def status_text(self):
        labels = {"G": "移动", "R": "旋转", "S": "缩放"}
        constraint = self.constraint or "自由"
        if constraint.startswith("NOT_"):
            constraint = "排除 " + constraint[-1] + " 轴"
        elif constraint in ("X", "Y", "Z"):
            constraint += " 轴"

        value = self.numeric if self.numeric else "鼠标"
        if self.mode == "R" and self.numeric:
            value += "°"
        elif self.mode == "S" and self.numeric:
            value += "×"

        pivot_mode = "独立轴心" if self.individual_pivots else "共同轴心"
        return "{} | {} | {} | {} (D 切换) | Ctrl 吸附  Shift 精细 | 左键/Enter 确认  右键/Esc 取消".format(
            labels.get(self.mode, self.mode), constraint, value, pivot_mode
        )


SESSION = TransformSession()


# -----------------------------------------------------------------------------
# Tool and commands
# -----------------------------------------------------------------------------
class BlenderTransformTool(plugins.ToolData):
    def InitTool(self, doc, data, bt):
        return True

    def FreeTool(self, doc, data):
        if SESSION.active and SESSION.doc == doc:
            SESSION.cancel(doc, restore_tool=False)

    def GetState(self, doc):
        return c4d.CMD_ENABLED

    def Draw(self, doc, data, bd, bh, bt, flags):
        """Draw a lightweight pivot-mode hint next to the mouse cursor."""
        if not SESSION.active or SESSION.doc != doc:
            return getattr(c4d, "TOOLDRAW_NONE", 0)

        point = SESSION.current_mouse or SESSION.start_mouse
        if point is None:
            x, y = 24, 24
        else:
            x = int(point[0]) + 20
            y = int(point[1]) + 28

        try:
            bd.DrawHUDText(x, y, SESSION.pivot_hint_text())
        except Exception:
            # Some custom viewport backends may not expose HUD drawing. The
            # existing bubble help and status-bar text remain as fallbacks.
            pass
        return getattr(c4d, "TOOLDRAW_NONE", 0)

    def GetCursorInfo(self, doc, data, bd, x, y, bc):
        if not SESSION.active or SESSION.doc != doc:
            bc[c4d.RESULT_BUBBLEHELP_TITLE] = PLUGIN_NAME
            bc[c4d.RESULT_BUBBLEHELP] = "按 G / R / S 开始模态变换"
            return True

        SESSION.update(bd, x, y)
        text = SESSION.status_text()
        bc[c4d.RESULT_BUBBLEHELP_TITLE] = PLUGIN_NAME
        bc[c4d.RESULT_BUBBLEHELP] = text
        try:
            bc[c4d.RESULT_CURSOR] = c4d.MOUSE_NORMAL
        except Exception:
            pass
        # StatusSetText itself can become measurable when invoked repeatedly
        # by redraw callbacks, so only update it when the text has changed.
        if text != SESSION._last_status_text:
            try:
                bd.GetEditorWindow().StatusSetText(text)
                SESSION._last_status_text = text
            except Exception:
                pass
        return True

    def MouseInput(self, doc, data, bd, win, msg):
        if not SESSION.active or SESSION.doc != doc:
            return True

        channel = _bc_int(msg, c4d.BFM_INPUT_CHANNEL, 0)
        value = _bc_int(msg, c4d.BFM_INPUT_VALUE, 1)
        if not value:
            return True

        if channel == c4d.BFM_INPUT_MOUSELEFT:
            SESSION.confirm(doc)
            return True
        if channel == c4d.BFM_INPUT_MOUSERIGHT:
            SESSION.cancel(doc)
            return True
        return True

    def KeyboardInput(self, doc, data, bd, win, msg):
        if not SESSION.active or SESSION.doc != doc:
            return False

        value = _bc_int(msg, c4d.BFM_INPUT_VALUE, 1)
        if not value:
            return True

        channel = _bc_int(msg, c4d.BFM_INPUT_CHANNEL, 0)
        qualifier = _bc_int(msg, c4d.BFM_INPUT_QUALIFIER, 0)
        try:
            asc = msg.GetString(c4d.BFM_INPUT_ASC)
        except Exception:
            asc = msg[c4d.BFM_INPUT_ASC] if msg[c4d.BFM_INPUT_ASC] else ""
        asc = str(asc or "")
        upper = asc.upper()

        enter_keys = {
            getattr(c4d, "KEY_ENTER", -10001),
            getattr(c4d, "KEY_RETURN", -10002),
        }
        backspace_keys = {
            getattr(c4d, "KEY_BACKSPACE", -10003),
            getattr(c4d, "KEY_DELETE", -10004),
        }

        if channel == getattr(c4d, "KEY_ESC", -1):
            SESSION.cancel(doc)
            return True
        if channel in enter_keys:
            SESSION.confirm(doc)
            return True
        if channel in backspace_keys:
            SESSION.backspace_numeric()
            SESSION._last_update_signature = None
            if SESSION.current_mouse is not None:
                SESSION.update(bd, SESSION.current_mouse[0], SESSION.current_mouse[1])
            return True

        if upper == "D":
            SESSION.toggle_individual_pivots()
            if SESSION.current_mouse is not None:
                SESSION.update(bd, SESSION.current_mouse[0], SESSION.current_mouse[1])
            return True

        # Left-hand layout uses V instead of the physical Y key. The user can
        # optionally swap the Y/Z axis mapping from the Extensions menu.
        axis_key_map = _axis_key_map()
        if upper in axis_key_map:
            axis = axis_key_map[upper]
            exclude = (SESSION.mode in ("G", "S")) and bool(qualifier & getattr(c4d, "QUALIFIER_SHIFT", 0))
            SESSION.set_constraint(axis, exclude)
            SESSION._last_update_signature = None
            if SESSION.current_mouse is not None:
                SESSION.update(bd, SESSION.current_mouse[0], SESSION.current_mouse[1])
            return True

        if asc and (asc.isdigit() or asc in (".", ",", "-")):
            SESSION.append_numeric(asc)
            SESSION._last_update_signature = None
            if SESSION.current_mouse is None:
                mouse_state = c4d.BaseContainer()
                try:
                    if win.BfGetInputState(c4d.BFM_INPUT_MOUSE, c4d.BFM_INPUT_MOUSEMOVE, mouse_state):
                        mx = _bc_int(mouse_state, c4d.BFM_INPUT_X, 0)
                        my = _bc_int(mouse_state, c4d.BFM_INPUT_Y, 0)
                        SESSION.initialize_mouse(bd, mx, my)
                except Exception:
                    pass
            if SESSION.current_mouse is not None:
                SESSION.update(bd, SESSION.current_mouse[0], SESSION.current_mouse[1])
            return True

        return True


class TransformCommand(plugins.CommandData):
    def __init__(self, mode):
        self.mode = mode

    def Execute(self, doc):
        if not SESSION.begin(doc, self.mode):
            return False
        try:
            doc.SetAction(PLUGIN_ID_TOOL)
        except Exception:
            c4d.CallCommand(PLUGIN_ID_TOOL)
        c4d.EventAdd()
        return True

    def GetState(self, doc):
        return c4d.CMD_ENABLED if doc is not None else 0


class InstallShortcutsCommand(plugins.CommandData):
    def Execute(self, doc):
        return install_shortcuts(silent=False)


class RestoreShortcutsCommand(plugins.CommandData):
    def Execute(self, doc):
        return restore_shortcuts(silent=False)


class ToggleYZAxisKeysCommand(plugins.CommandData):
    def Execute(self, doc):
        enabled = not is_yz_swap_enabled()
        set_yz_swap_enabled(enabled)
        try:
            gui.UpdateMenus()
            gui.GeUpdateUI()
        except Exception:
            pass

        if enabled:
            gui.MessageDialog(
                "已开启 Y/Z 轴向按键交换。\n\n"
                "V：Z 轴\n"
                "Z：Y 轴\n"
                "Shift+V：排除 Z 轴\n"
                "Shift+Z：排除 Y 轴"
            )
        else:
            gui.MessageDialog(
                "已关闭 Y/Z 轴向按键交换。\n\n"
                "V：Y 轴\n"
                "Z：Z 轴\n"
                "Shift+V：排除 Y 轴\n"
                "Shift+Z：排除 Z 轴"
            )
        return True

    def GetState(self, doc):
        state = c4d.CMD_ENABLED
        if is_yz_swap_enabled():
            state |= getattr(c4d, "CMD_VALUE", 0)
        return state


class ToggleDefaultPivotCommand(plugins.CommandData):
    def Execute(self, doc):
        enabled = not is_individual_pivot_default()
        set_individual_pivot_default(enabled)
        try:
            gui.UpdateMenus()
            gui.GeUpdateUI()
        except Exception:
            pass

        if enabled:
            gui.MessageDialog(
                "默认轴心模式已设为：独立轴心。\n\n"
                "多个对象旋转或缩放时，各自围绕自己的轴心变换。\n"
                "模态操作中按 D 可以临时切换，不改变此默认设置。"
            )
        else:
            gui.MessageDialog(
                "默认轴心模式已设为：共同轴心。\n\n"
                "多个对象旋转或缩放时，围绕选择的共同中心变换。\n"
                "模态操作中按 D 可以临时切换，不改变此默认设置。"
            )
        return True

    def GetState(self, doc):
        state = c4d.CMD_ENABLED
        if is_individual_pivot_default():
            state |= getattr(c4d, "CMD_VALUE", 0)
        return state


# -----------------------------------------------------------------------------
# Registration
# -----------------------------------------------------------------------------
def PluginMessage(message_id, data):
    if message_id in (
        getattr(c4d, "C4DPL_PROGRAM_STARTED", -1),
        getattr(c4d, "C4DPL_STARTACTIVITY", -2),
    ):
        install_shortcuts(silent=True)
    return True


def main():
    # RegisterToolPlugin initializes the plugin's global resource. Even a tool
    # without a resource-based UI requires the minimal res/c4d_symbols.h layout.
    plugin_dir = os.path.dirname(os.path.abspath(__file__))
    symbols_path = os.path.join(plugin_dir, "res", "c4d_symbols.h")
    strings_path = os.path.join(plugin_dir, "res", "strings_us", "c4d_strings.str")
    if not os.path.isfile(symbols_path) or not os.path.isfile(strings_path):
        raise RuntimeError(
            "Blender Transform resource files are missing. Reinstall the full plugin folder, "
            "including res/c4d_symbols.h and res/strings_us/c4d_strings.str."
        )

    tool_flags = getattr(c4d, "PLUGINFLAG_TOOL_NO_TOPOLOGY_EDIT", 0)

    registrations = [
        plugins.RegisterToolPlugin(
            PLUGIN_ID_TOOL,
            PLUGIN_NAME,
            tool_flags,
            None,
            "Blender 风格的 G/R/S 模态变换工具",
            BlenderTransformTool(),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_MOVE,
            "Blender Transform：移动 (G)",
            0,
            None,
            "进入 Blender 风格移动模态",
            TransformCommand("G"),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_ROTATE,
            "Blender Transform：旋转 (R)",
            0,
            None,
            "进入 Blender 风格旋转模态",
            TransformCommand("R"),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_SCALE,
            "Blender Transform：缩放 (S)",
            0,
            None,
            "进入 Blender 风格缩放模态",
            TransformCommand("S"),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_INSTALL_SHORTCUTS,
            "Blender Transform：安装/修复 GRS 快捷键",
            0,
            None,
            "仅在 3D 视图中指派 G/R/S，并恢复其他编辑器原快捷键",
            InstallShortcutsCommand(),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_RESTORE_SHORTCUTS,
            "Blender Transform：恢复原 GRS 快捷键",
            0,
            None,
            "移除插件快捷键并恢复首次安装时备份的 G/R/S",
            RestoreShortcutsCommand(),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_TOGGLE_YZ,
            "Blender Transform：交换 Y/Z 轴向按键",
            0,
            None,
            "切换 V/Z 对应 Y/Z 轴或 Z/Y 轴；勾选表示已交换",
            ToggleYZAxisKeysCommand(),
        ),
        plugins.RegisterCommandPlugin(
            PLUGIN_ID_TOGGLE_PIVOT,
            "Blender Transform：默认使用独立轴心",
            0,
            None,
            "设置 G/R/S 进入时的默认轴心模式；模态中按 D 可临时切换",
            ToggleDefaultPivotCommand(),
        ),
    ]

    if not all(registrations):
        print("[Blender Transform] One or more plugin registrations failed.")
        return

    # Shortcut installation is deferred to C4DPL_STARTACTIVITY / PROGRAM_STARTED
    # so the user's existing shortcut table is fully available for backup.
    print(f"[Blender Transform] {PLUGIN_VERSION} loaded for Cinema 4D 2026.")


if __name__ == "__main__":
    main()
