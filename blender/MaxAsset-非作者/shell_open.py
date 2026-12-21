# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Import MAX assets passed to Blender by Windows ``Open with``."""

from __future__ import annotations

from pathlib import Path
import os
import sys

import bpy

from .i18n import _


SUPPORTED_SHELL_EXTENSIONS = frozenset({
    ".max", ".zip", ".maxzip", ".7z", ".rar",
})
_DRIVER_NAMESPACE_KEY = "MaxAsset.shell_open.processed_paths"
_WINDOWS_PROG_ID = "MaxAsset.Blender"
_WINDOWS_REGISTRY_ROOT = r"Software\Classes"
_WINDOWS_SHELL_VERB = "MaxAsset.Import"
_pending_paths: list[Path] = []
_startup_retry_count = 0


def startup_argument_paths(argv=None, *, platform=None) -> list[Path]:
    """Return existing supported paths passed before Blender's ``--``.

    Windows ``Open with`` launches ``blender.exe <selected-file>``.  Arguments
    after ``--`` belong to user scripts and must never trigger an accidental
    import, even when a test or automation passes a MAX path there.
    """

    platform = str(platform or sys.platform).casefold()
    if not platform.startswith("win"):
        return []
    values = list(sys.argv if argv is None else argv)
    if "--" in values:
        values = values[:values.index("--")]
    unique = {}
    for value in values[1:]:
        text = str(value or "").strip().strip('"')
        if not text or text.startswith("-"):
            continue
        path = Path(text).expanduser()
        if path.suffix.casefold() not in SUPPORTED_SHELL_EXTENSIONS:
            continue
        try:
            if not path.is_file():
                continue
            path = path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        unique.setdefault(os.path.normcase(str(path)), path)
    return list(unique.values())


def _processed_paths() -> set[str]:
    namespace = bpy.app.driver_namespace
    processed = namespace.get(_DRIVER_NAMESPACE_KEY)
    if not isinstance(processed, set):
        processed = set()
        namespace[_DRIVER_NAMESPACE_KEY] = processed
    return processed


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve(strict=False)))


def _windows_shell_command(binary_path=None) -> str:
    binary = Path(binary_path or bpy.app.binary_path).resolve(strict=False)
    bootstrap = Path(__file__).with_name("shell_bootstrap.py").resolve(
        strict=False)
    return f'"{binary}" --python "{bootstrap}" -- "%1"'


def _windows_registry_paths(extension: str) -> tuple[str, str]:
    extension = str(extension).casefold()
    return (
        rf"{_WINDOWS_REGISTRY_ROOT}\{extension}\OpenWithProgids",
        rf"{_WINDOWS_REGISTRY_ROOT}\SystemFileAssociations\{extension}"
        rf"\shell\{_WINDOWS_SHELL_VERB}",
    )


def _notify_windows_shell() -> None:
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except (AttributeError, OSError):
        pass


def windows_shell_integration_installed() -> bool:
    if not sys.platform.casefold().startswith("win"):
        return False
    try:
        import winreg
        command_key = (
            rf"{_WINDOWS_REGISTRY_ROOT}\{_WINDOWS_PROG_ID}"
            r"\shell\open\command"
        )
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, command_key) as key:
            command, _value_type = winreg.QueryValueEx(key, "")
        return str(command) == _windows_shell_command()
    except (ImportError, OSError):
        return False


def install_windows_shell_integration(binary_path=None) -> None:
    """Add a per-user Explorer verb without changing file defaults."""

    if not sys.platform.casefold().startswith("win"):
        raise OSError("Windows Explorer integration is only available on Windows")
    import winreg

    binary = Path(binary_path or bpy.app.binary_path).resolve(strict=False)
    bootstrap = Path(__file__).with_name("shell_bootstrap.py").resolve(
        strict=False)
    if not binary.is_file():
        raise OSError(f"Blender executable does not exist: {binary}")
    if not bootstrap.is_file():
        raise OSError(f"MaxAsset shell bootstrap does not exist: {bootstrap}")

    prog_id_key = rf"{_WINDOWS_REGISTRY_ROOT}\{_WINDOWS_PROG_ID}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, prog_id_key) as key:
        winreg.SetValueEx(
            key, "", 0, winreg.REG_SZ, "Blender (MaxAsset)")
        winreg.SetValueEx(
            key, "FriendlyTypeName", 0, winreg.REG_SZ,
            "Blender (MaxAsset)")
    with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER,
            rf"{prog_id_key}\DefaultIcon") as key:
        winreg.SetValueEx(
            key, "", 0, winreg.REG_SZ, f'"{binary}",0')
    command_key = rf"{prog_id_key}\shell\open\command"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, command_key) as key:
        winreg.SetValueEx(
            key, "", 0, winreg.REG_SZ,
            _windows_shell_command(binary))

    for extension in sorted(SUPPORTED_SHELL_EXTENSIONS):
        open_with_key, verb_key = _windows_registry_paths(extension)
        with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER, open_with_key) as key:
            winreg.SetValueEx(
                key, _WINDOWS_PROG_ID, 0, winreg.REG_NONE, b"")
        with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER, verb_key) as key:
            winreg.SetValueEx(
                key, "", 0, winreg.REG_SZ,
                "Import with Blender (MaxAsset)")
            winreg.SetValueEx(
                key, "Icon", 0, winreg.REG_SZ, f'"{binary}",0')
        with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER,
                rf"{verb_key}\command") as key:
            winreg.SetValueEx(
                key, "", 0, winreg.REG_SZ,
                _windows_shell_command(binary))
    _notify_windows_shell()


def _delete_windows_registry_tree(winreg, root, path: str) -> None:
    try:
        with winreg.OpenKey(
                root, path, 0,
                winreg.KEY_READ | winreg.KEY_WRITE) as key:
            children = []
            index = 0
            while True:
                try:
                    children.append(winreg.EnumKey(key, index))
                    index += 1
                except OSError:
                    break
        for child in children:
            _delete_windows_registry_tree(
                winreg, root, rf"{path}\{child}")
        winreg.DeleteKey(root, path)
    except OSError:
        pass


def remove_windows_shell_integration() -> None:
    """Remove only registry entries owned by MaxAsset."""

    if not sys.platform.casefold().startswith("win"):
        raise OSError("Windows Explorer integration is only available on Windows")
    import winreg

    for extension in sorted(SUPPORTED_SHELL_EXTENSIONS):
        open_with_key, verb_key = _windows_registry_paths(extension)
        try:
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, open_with_key, 0,
                    winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _WINDOWS_PROG_ID)
        except OSError:
            pass
        _delete_windows_registry_tree(
            winreg, winreg.HKEY_CURRENT_USER, verb_key)
    _delete_windows_registry_tree(
        winreg,
        winreg.HKEY_CURRENT_USER,
        rf"{_WINDOWS_REGISTRY_ROOT}\{_WINDOWS_PROG_ID}",
    )
    _notify_windows_shell()


def queue_paths(values) -> int:
    """Queue launcher-provided paths after Blender's ``--`` separator."""

    global _startup_retry_count
    if not sys.platform.casefold().startswith("win") or bpy.app.background:
        return 0
    processed = _processed_paths()
    queued = 0
    for path in startup_argument_paths(
            ["blender.exe", *(str(value) for value in values)],
            platform="win32"):
        key = _path_key(path)
        if key in processed or any(_path_key(item) == key
                                   for item in _pending_paths):
            continue
        _pending_paths.append(path)
        queued += 1
    _startup_retry_count = 0
    if (_pending_paths
            and not bpy.app.timers.is_registered(_startup_import_timer)):
        bpy.app.timers.register(_startup_import_timer, first_interval=0.2)
    return queued


def _dispatch(path: Path):
    from . import zip_import

    suffix = path.suffix.casefold()
    if suffix == ".zip":
        kind = zip_import._classify_zip_drop(path)
        if kind == "BLENDER_EXTENSION":
            print(
                "\tMaxAsset Open With: skipped Blender Extension ZIP "
                f"'{path.name}'")
            return {'CANCELLED'}
    if suffix == ".max":
        return bpy.ops.import_scene.max(
            'EXEC_DEFAULT',
            filepath=str(path),
            image_search_root=str(path.parent),
        )
    return bpy.ops.import_scene.max_zip(
        'EXEC_DEFAULT', filepath=str(path))


def _startup_import_timer():
    """Wait for Blender's first Window, then dispatch one shell path."""

    global _startup_retry_count
    if not _pending_paths:
        return None
    context = bpy.context
    if (getattr(context, "window_manager", None) is None
            or getattr(context, "window", None) is None):
        _startup_retry_count += 1
        return 0.25 if _startup_retry_count < 120 else None

    from . import background_import, zip_import
    if (background_import.background_import_busy()
            or zip_import.archive_extraction_busy()):
        return 0.5

    path = _pending_paths.pop(0)
    key = _path_key(path)
    try:
        result = _dispatch(path)
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"\tMaxAsset Open With could not import '{path}': {exc}")
        result = {'CANCELLED'}
    # A path is consumed once per Blender process even when it is invalid or
    # is a Blender Extension ZIP.  This prevents add-on reloads from creating
    # an endless startup-import loop.
    _processed_paths().add(key)
    print(
        "\tMaxAsset Open With: %s '%s'" % (
            "queued" if 'FINISHED' in result else "skipped", path))
    _startup_retry_count = 0
    return 0.2 if _pending_paths else None


class MAX_OT_windows_shell_install(bpy.types.Operator):
    bl_idname = "max.windows_shell_install"
    bl_label = "Install Windows Right-click Menu"
    bl_description = (
        "Add Import with Blender (MaxAsset) for MAX and archive files without "
        "changing their default applications"
    )
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        del context
        return sys.platform.casefold().startswith("win")

    def execute(self, context):
        del context
        try:
            install_windows_shell_integration()
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report(
            {'INFO'}, _("Windows MaxAsset right-click menu installed"))
        return {'FINISHED'}


class MAX_OT_windows_shell_remove(bpy.types.Operator):
    bl_idname = "max.windows_shell_remove"
    bl_label = "Remove Windows Right-click Menu"
    bl_description = "Remove the Windows Explorer entries created by MaxAsset"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        del context
        return sys.platform.casefold().startswith("win")

    def execute(self, context):
        del context
        try:
            remove_windows_shell_integration()
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report(
            {'INFO'}, _("Windows MaxAsset right-click menu removed"))
        return {'FINISHED'}


_CLASSES = (
    MAX_OT_windows_shell_install,
    MAX_OT_windows_shell_remove,
)


def register() -> None:
    """Schedule Windows shell paths after every importer is registered."""

    global _pending_paths
    global _startup_retry_count
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    if not sys.platform.casefold().startswith("win") or bpy.app.background:
        return
    processed = _processed_paths()
    _pending_paths = [
        path for path in startup_argument_paths()
        if _path_key(path) not in processed
    ]
    _startup_retry_count = 0
    if (_pending_paths
            and not bpy.app.timers.is_registered(_startup_import_timer)):
        bpy.app.timers.register(
            _startup_import_timer, first_interval=0.35)


def unregister() -> None:
    global _pending_paths
    _pending_paths = []
    if bpy.app.timers.is_registered(_startup_import_timer):
        bpy.app.timers.unregister(_startup_import_timer)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
