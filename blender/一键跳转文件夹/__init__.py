# SPDX-License-Identifier: MIT

bl_info = {
    "name": "Explorer Path File Browser Sync",
    "author": "Codex",
    "version": (1, 0, 0),
    "blender": (3, 6, 0),
    "location": "File Browser Header",
    "description": "Sync Blender's file browser to the front-most Windows Explorer folder.",
    "category": "System",
}

import ctypes
import json
import os
import platform
import shutil
import struct
import subprocess
import tempfile
import zlib

import bpy
import bpy.utils.previews
from bpy.props import BoolProperty, FloatProperty


_SYNCED_FILE_BROWSERS = set()
_HEADER_DRAW_REGISTERED = False
_DIRECTORY_PATH_DRAW_PATCHED = False
_ORIGINAL_DIRECTORY_PATH_DRAW = None
_PREVIEW_COLLECTION = None


_EXPLORER_WINDOWS_SCRIPT = r"""
$ErrorActionPreference = "SilentlyContinue"
try {
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = $utf8
    $OutputEncoding = $utf8
} catch {}

$result = @()
$shell = New-Object -ComObject Shell.Application
foreach ($window in @($shell.Windows())) {
    try {
        $fullName = [string]$window.FullName
        if (-not $fullName) { continue }
        if ([System.IO.Path]::GetFileName($fullName).ToLowerInvariant() -ne "explorer.exe") { continue }

        $url = [string]$window.LocationURL
        if (-not $url) { continue }
        if (-not $url.StartsWith("file:", [System.StringComparison]::OrdinalIgnoreCase)) { continue }

        $uri = [System.Uri]$url
        $path = [System.Uri]::UnescapeDataString($uri.LocalPath)
        if ([System.IO.Directory]::Exists($path)) {
            $result += [pscustomobject]@{
                hwnd = [int64]$window.HWND
                path = $path
            }
        }
    } catch {}
}

if ($result.Count -eq 0) {
    "[]"
} else {
    $result | ConvertTo-Json -Compress
}
"""


def _is_windows():
    return platform.system().lower() == "windows"


def _addon_preferences():
    addon = bpy.context.preferences.addons.get(__name__)
    return addon.preferences if addon else None


def _powershell_executable():
    for executable in ("powershell.exe", "pwsh.exe"):
        found = shutil.which(executable)
        if found:
            return found
    return None


def _get_visible_window_order():
    if not _is_windows():
        return []

    user32 = ctypes.windll.user32
    window_order = []

    enum_windows_proc = ctypes.WINFUNCTYPE(
        ctypes.c_bool,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )

    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            window_order.append(int(hwnd))
        return True

    user32.EnumWindows(enum_windows_proc(callback), 0)
    return window_order


def _query_explorer_windows(timeout):
    if not _is_windows():
        return []

    executable = _powershell_executable()
    if not executable:
        return []

    startupinfo = None
    creationflags = 0
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        completed = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _EXPLORER_WINDOWS_SCRIPT,
            ],
            check=False,
            capture_output=True,
            creationflags=creationflags,
            encoding="utf-8",
            errors="replace",
            startupinfo=startupinfo,
            timeout=max(0.5, timeout),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []

    output = completed.stdout.strip().lstrip("\ufeff")
    if not output:
        return []

    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return []

    if isinstance(data, dict):
        data = [data]

    windows = []
    for item in data:
        try:
            hwnd = int(item.get("hwnd", 0))
            path = str(item.get("path", "")).strip()
        except (AttributeError, TypeError, ValueError):
            continue
        if hwnd and path and os.path.isdir(path):
            windows.append({"hwnd": hwnd, "path": path})
    return windows


def _current_explorer_path(preferences):
    windows = _query_explorer_windows(preferences.powershell_timeout)
    if not windows:
        return None

    if preferences.prefer_frontmost_explorer:
        paths_by_hwnd = {item["hwnd"]: item["path"] for item in windows}
        for hwnd in _get_visible_window_order():
            path = paths_by_hwnd.get(hwnd)
            if path:
                return path

    return windows[0]["path"]


def _path_for_blender(path):
    directory = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
    return os.path.join(directory, "")


def _set_file_browser_directory(space, path):
    params = getattr(space, "params", None)
    if params is None:
        return False

    directory = _path_for_blender(path)
    current_value = getattr(params, "directory", "")

    try:
        if isinstance(current_value, bytes):
            params.directory = directory.encode("utf-8")
        else:
            params.directory = directory
    except TypeError:
        params.directory = directory.encode("utf-8")

    return True


def _point_in_polygon(x, y, polygon):
    inside = False
    last_x, last_y = polygon[-1]

    for next_x, next_y in polygon:
        crosses = (next_y > y) != (last_y > y)
        if crosses:
            slope = (last_x - next_x) / ((last_y - next_y) or 1e-6)
            edge_x = (y - next_y) * slope + next_x
            if x < edge_x:
                inside = not inside
        last_x, last_y = next_x, next_y

    return inside


def _make_png_bytes(width, height, pixels):
    def chunk(kind, data):
        payload = kind + data
        return (
            struct.pack(">I", len(data))
            + payload
            + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)
        )

    scanlines = bytearray()
    stride = width * 4
    for y in range(height):
        scanlines.append(0)
        start = y * stride
        scanlines.extend(pixels[start : start + stride])

    return b"".join(
        (
            b"\x89PNG\r\n\x1a\n",
            chunk(
                b"IHDR",
                struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0),
            ),
            chunk(b"IDAT", zlib.compress(bytes(scanlines), 9)),
            chunk(b"IEND", b""),
        )
    )


def _write_jump_icon_png(filepath, size=64):
    # A compact raster version of the user's curved jump-arrow SVG.
    polygon = (
        (7.0, 50.0),
        (10.0, 41.0),
        (15.5, 33.0),
        (23.5, 27.5),
        (33.5, 24.5),
        (42.0, 24.5),
        (42.0, 14.0),
        (59.5, 32.0),
        (42.0, 50.0),
        (42.0, 39.5),
        (33.0, 39.5),
        (25.0, 41.0),
        (18.5, 44.5),
        (12.0, 51.0),
        (8.5, 56.0),
    )
    samples = ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75))
    color = (232, 232, 232)
    pixels = bytearray(size * size * 4)

    for y in range(size):
        for x in range(size):
            coverage = sum(
                1
                for offset_x, offset_y in samples
                if _point_in_polygon(x + offset_x, y + offset_y, polygon)
            )
            if not coverage:
                continue

            index = (y * size + x) * 4
            alpha = int(255 * coverage / len(samples))
            pixels[index : index + 4] = bytes((*color, alpha))

    with open(filepath, "wb") as icon_file:
        icon_file.write(_make_png_bytes(size, size, pixels))


def _jump_icon_path():
    return os.path.join(tempfile.gettempdir(), "explorer_path_file_browser_sync_jump.png")


def _load_jump_icon():
    global _PREVIEW_COLLECTION

    if _PREVIEW_COLLECTION is not None:
        return

    try:
        icon_path = _jump_icon_path()
        _write_jump_icon_png(icon_path)
        previews = bpy.utils.previews.new()
        previews.load("jump_to_explorer_path", icon_path, "IMAGE")
        _PREVIEW_COLLECTION = previews
    except Exception:
        _PREVIEW_COLLECTION = None


def _unload_jump_icon():
    global _PREVIEW_COLLECTION

    if _PREVIEW_COLLECTION is not None:
        bpy.utils.previews.remove(_PREVIEW_COLLECTION)
        _PREVIEW_COLLECTION = None


def _jump_icon_value():
    if _PREVIEW_COLLECTION is None:
        return 0

    icon = _PREVIEW_COLLECTION.get("jump_to_explorer_path")
    return icon.icon_id if icon else 0


def _refresh_file_browser(window, screen, area, space):
    region = next((item for item in area.regions if item.type == "WINDOW"), None)
    if region is None:
        region = next((item for item in area.regions if item.type == "HEADER"), None)

    try:
        with bpy.context.temp_override(
            window=window,
            screen=screen,
            area=area,
            region=region,
            space_data=space,
        ):
            bpy.ops.file.refresh()
    except Exception:
        pass

    area.tag_redraw()


def _file_browser_entries():
    window_manager = bpy.context.window_manager
    if window_manager is None:
        return

    for window in window_manager.windows:
        screen = window.screen
        if screen is None:
            continue

        for area in screen.areas:
            if area.type != "FILE_BROWSER":
                continue

            space = area.spaces.active
            if getattr(space, "params", None) is None:
                continue

            key = (
                window.as_pointer(),
                screen.as_pointer(),
                area.as_pointer(),
                space.as_pointer(),
            )
            yield key, window, screen, area, space


def _sync_new_file_browsers(preferences):
    entries = list(_file_browser_entries())
    current_keys = {entry[0] for entry in entries}
    _SYNCED_FILE_BROWSERS.intersection_update(current_keys)

    new_entries = [entry for entry in entries if entry[0] not in _SYNCED_FILE_BROWSERS]
    if not new_entries:
        return

    path = _current_explorer_path(preferences)
    for key, window, screen, area, space in new_entries:
        if path and _set_file_browser_directory(space, path):
            _refresh_file_browser(window, screen, area, space)
        _SYNCED_FILE_BROWSERS.add(key)


def _timer():
    preferences = _addon_preferences()
    if preferences and preferences.auto_sync_on_open:
        _sync_new_file_browsers(preferences)
        return preferences.timer_interval
    return 0.75


class EXPLORERPATHSYNC_OT_go_to_explorer_path(bpy.types.Operator):
    bl_idname = "file.go_to_explorer_path"
    bl_label = "跳到资源管理器路径"
    bl_description = "跳转到最前面的 Windows 资源管理器窗口所在文件夹"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return bool(context.area and context.area.type == "FILE_BROWSER")

    def execute(self, context):
        preferences = _addon_preferences()
        if preferences is None:
            self.report({"ERROR"}, "找不到插件偏好设置")
            return {"CANCELLED"}

        path = _current_explorer_path(preferences)
        if not path:
            self.report({"WARNING"}, "没有找到可用的 Windows 资源管理器文件夹")
            return {"CANCELLED"}

        space = context.space_data
        if not _set_file_browser_directory(space, path):
            self.report({"ERROR"}, "当前区域不是可跳转的文件浏览器")
            return {"CANCELLED"}

        window = context.window
        screen = context.screen
        area = context.area
        _refresh_file_browser(window, screen, area, space)
        self.report({"INFO"}, f"已跳转到: {path}")
        return {"FINISHED"}


class EXPLORERPATHSYNC_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    auto_sync_on_open: BoolProperty(
        name="打开文件浏览器时自动跳转",
        description="每次出现新的 Blender 文件浏览器时，自动跳到当前资源管理器路径",
        default=True,
    )
    show_header_button: BoolProperty(
        name="显示文件浏览器按钮",
        description="在文件浏览器顶部工具栏显示手动跳转按钮",
        default=True,
    )
    prefer_frontmost_explorer: BoolProperty(
        name="优先使用最前面的资源管理器窗口",
        description="打开多个资源管理器窗口时，选择 Windows 窗口层级最靠前的那个",
        default=True,
    )
    timer_interval: FloatProperty(
        name="检测间隔",
        description="检测新文件浏览器窗口的间隔，单位为秒",
        default=0.5,
        min=0.2,
        max=5.0,
        subtype="TIME",
    )
    powershell_timeout: FloatProperty(
        name="资源管理器查询超时",
        description="查询 Windows 资源管理器路径的最长等待时间，单位为秒",
        default=3.0,
        min=0.5,
        max=15.0,
        subtype="TIME",
    )

    def draw(self, _context):
        layout = self.layout
        layout.prop(self, "auto_sync_on_open")
        layout.prop(self, "show_header_button")
        layout.prop(self, "prefer_frontmost_explorer")
        layout.prop(self, "timer_interval")
        layout.prop(self, "powershell_timeout")


def _draw_file_browser_header_button(self, context):
    preferences = _addon_preferences()
    if preferences and not preferences.show_header_button:
        return
    if not context.area or context.area.type != "FILE_BROWSER":
        return

    row = self.layout.row(align=True)
    _draw_go_to_explorer_path_button(row)


def _draw_go_to_explorer_path_button(layout):
    icon_value = _jump_icon_value()
    if icon_value:
        layout.operator(
            EXPLORERPATHSYNC_OT_go_to_explorer_path.bl_idname,
            text="",
            icon_value=icon_value,
        )
    else:
        layout.operator(
            EXPLORERPATHSYNC_OT_go_to_explorer_path.bl_idname,
            text="",
            icon="FORWARD",
        )


def _is_option_region_visible(context, space):
    try:
        from bl_ui.space_filebrowser import is_option_region_visible

        return is_option_region_visible(context, space)
    except Exception:
        pass

    if not space.active_operator:
        return False

    for region in context.area.regions:
        if region.type == "TOOL_PROPS" and region.width <= 1:
            return False
    return True


def _directory_path_panel_type():
    panel_type = getattr(bpy.types, "FILEBROWSER_PT_directory_path", None)
    if panel_type is not None:
        return panel_type

    try:
        from bl_ui import space_filebrowser

        return getattr(space_filebrowser, "FILEBROWSER_PT_directory_path", None)
    except Exception:
        return None


def _draw_directory_path_with_explorer_button(self, context):
    layout = self.layout
    space = context.space_data
    params = space.params

    layout.scale_x = 1.3
    layout.scale_y = 1.3

    row = layout.row()
    flow = row.grid_flow(
        row_major=True,
        columns=0,
        even_columns=False,
        even_rows=False,
        align=False,
    )

    subrow = flow.row()

    nav_row = subrow.row(align=True)
    nav_row.operator("file.previous", text="", icon="BACK")
    nav_row.operator("file.next", text="", icon="FORWARD")
    nav_row.operator("file.parent", text="", icon="FILE_PARENT")
    nav_row.operator("file.refresh", text="", icon="FILE_REFRESH")

    new_folder_row = subrow.row()
    new_folder_row.operator_context = "EXEC_DEFAULT"
    new_folder_row.operator("file.directory_new", icon="NEWFOLDER", text="").confirm = False

    preferences = _addon_preferences()
    if preferences is None or preferences.show_header_button:
        sync_row = subrow.row()
        sync_row.operator_context = "EXEC_DEFAULT"
        _draw_go_to_explorer_path_button(sync_row)

    subrow.template_file_select_path(params)

    subrow = flow.row()
    search_row = subrow.row()
    search_row.scale_x = 0.6
    search_row.prop(params, "filter_search", text="", icon="VIEWZOOM")

    display_row = subrow.row(align=True)
    display_row.prop(params, "display_type", expand=True, icon_only=True)
    display_row.popover("FILEBROWSER_PT_display", text="")

    filter_row = subrow.row(align=True)
    filter_row.prop(
        params,
        "use_filter",
        toggle=True,
        icon=("FILTER_FILLED" if params.use_filter else "FILTER"),
        icon_only=True,
    )
    filter_row.popover("FILEBROWSER_PT_filter", text="")

    if space.active_operator:
        subrow.operator(
            "screen.region_toggle",
            text="",
            icon="PREFERENCES",
            depress=_is_option_region_visible(context, space),
        ).region_type = "TOOL_PROPS"


def _patch_directory_path_panel():
    global _DIRECTORY_PATH_DRAW_PATCHED
    global _ORIGINAL_DIRECTORY_PATH_DRAW

    panel_type = _directory_path_panel_type()
    if panel_type is None or _DIRECTORY_PATH_DRAW_PATCHED:
        return False

    _ORIGINAL_DIRECTORY_PATH_DRAW = panel_type.draw
    panel_type.draw = _draw_directory_path_with_explorer_button
    _DIRECTORY_PATH_DRAW_PATCHED = True
    return True


def _restore_directory_path_panel():
    global _DIRECTORY_PATH_DRAW_PATCHED
    global _ORIGINAL_DIRECTORY_PATH_DRAW

    panel_type = _directory_path_panel_type()
    if panel_type is not None and _DIRECTORY_PATH_DRAW_PATCHED and _ORIGINAL_DIRECTORY_PATH_DRAW:
        panel_type.draw = _ORIGINAL_DIRECTORY_PATH_DRAW

    _ORIGINAL_DIRECTORY_PATH_DRAW = None
    _DIRECTORY_PATH_DRAW_PATCHED = False


_CLASSES = (
    EXPLORERPATHSYNC_OT_go_to_explorer_path,
    EXPLORERPATHSYNC_AddonPreferences,
)


def register():
    global _HEADER_DRAW_REGISTERED

    for cls in _CLASSES:
        bpy.utils.register_class(cls)

    _load_jump_icon()

    if not _patch_directory_path_panel():
        header_type = getattr(bpy.types, "FILEBROWSER_HT_header", None)
    else:
        header_type = None

    if header_type is not None:
        header_type.prepend(_draw_file_browser_header_button)
        _HEADER_DRAW_REGISTERED = True

    if not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=0.5, persistent=True)


def unregister():
    global _HEADER_DRAW_REGISTERED

    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)

    _restore_directory_path_panel()
    _unload_jump_icon()

    if _HEADER_DRAW_REGISTERED:
        header_type = getattr(bpy.types, "FILEBROWSER_HT_header", None)
        if header_type is not None:
            try:
                header_type.remove(_draw_file_browser_header_button)
            except (ReferenceError, ValueError):
                pass
        _HEADER_DRAW_REGISTERED = False

    _SYNCED_FILE_BROWSERS.clear()

    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
