# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Safe Blender command-line bridge for the Windows Explorer shell verb."""

from __future__ import annotations

from pathlib import Path
import importlib
import sys

import bpy


def _shell_paths() -> list[str]:
    if "--" not in sys.argv:
        return []
    return [value for value in sys.argv[sys.argv.index("--") + 1:] if value]


def _load_addon():
    package_name = Path(__file__).resolve().parent.name
    package_parent = str(Path(__file__).resolve().parent.parent)
    if package_parent not in sys.path:
        sys.path.insert(0, package_parent)

    if package_name not in bpy.context.preferences.addons:
        try:
            bpy.ops.preferences.addon_enable(module=package_name)
        except Exception:
            # The shell verb belongs to an installed copy of MaxAsset, so a
            # direct registration fallback can still serve this one launch if
            # the user disabled the add-on after installing the verb.
            module = importlib.import_module(package_name)
            module.register()
    module = importlib.import_module(package_name)
    if not hasattr(bpy.types.WindowManager, "max_zip_entries"):
        module.register()
    return module


def main() -> None:
    paths = _shell_paths()
    if not paths:
        return
    try:
        addon = _load_addon()
        queued = addon.shell_open.queue_paths(paths)
        print(f"\tMaxAsset Windows shell: queued {queued} file(s)")
    except Exception as exc:
        print(f"\tMaxAsset Windows shell could not start: {exc}")


main()
