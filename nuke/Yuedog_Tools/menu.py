# -*- coding: utf-8 -*-
"""Drop tools into scripts; restart Nuke or click the refresh command."""
import os
import sys
import types
import hashlib
import traceback
import nuke

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
MENU_NAME = "Yuedog_Tools"
# Existing filenames stay unchanged so other scripts can still import them.
TOOL_NAMES = {
    "batch_crypto.py": "批量创建彩色遮罩输出",
    "batch_write_png.py": "批量创建PNG输出",
    "blender_exr_light_rebuild_nuke.py": "Blender灯光重建",
    "crypt_export.py": "导出材质与物体遮罩",
    "nuke_blender_autoaov.py": "Blender灯光组拆分与合成",
    "nuke_multilayer_exr_splitter.py": "多层EXR通道拆分",
}


def tool_label(path):
    relative = os.path.relpath(path, SCRIPTS_DIR).replace(os.sep, "/")
    if relative in TOOL_NAMES:
        return TOOL_NAMES[relative]
    name = os.path.basename(path)
    if os.path.isfile(path):
        name = os.path.splitext(name)[0]
    return name.replace("_", " ")


def run_python_script(file_path):
    module_name = "yuedog_tool_" + hashlib.sha256(file_path.encode("utf-8")).hexdigest()
    old_path = list(sys.path)
    previous = sys.modules.get(module_name)
    try:
        sys.path.insert(0, os.path.dirname(file_path))
        module = types.ModuleType(module_name)
        module.__file__ = file_path
        sys.modules[module_name] = module
        # Read source on each click, avoiding stale bytecode after editing a tool.
        with open(file_path, "rb") as handle:
            code = compile(handle.read(), file_path, "exec")
        exec(code, module.__dict__)
        for entry in ("main", "run"):
            callback = getattr(module, entry, None)
            if callable(callback):
                callback()
                break
    except Exception:
        if previous is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous
        traceback.print_exc()
        nuke.message("工具运行失败：\n{}\n\n详细错误请查看脚本编辑器。".format(file_path))
    finally:
        sys.path[:] = old_path


def add_folder_to_menu(menu, folder, visited):
    real = os.path.normcase(os.path.realpath(folder))
    if real in visited:
        return
    visited.add(real)
    for name in sorted(os.listdir(folder), key=str.lower):
        if name.startswith(("_", ".")):
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path) and name.lower().endswith(".py"):
            if name.lower() in ("menu.py", "init.py"):
                continue
            menu.addCommand(tool_label(path), lambda p=path: run_python_script(p))
        elif os.path.isdir(path):
            add_folder_to_menu(menu.addMenu(tool_label(path)), path, visited)


def refresh_tools_menu():
    main_menu = nuke.menu("Nuke")
    menu = main_menu.findItem(MENU_NAME)
    if menu is None:
        menu = main_menu.addMenu(MENU_NAME)
    else:
        menu.clearMenu()
    menu.addCommand("刷新工具菜单", refresh_tools_menu)
    menu.addSeparator()
    if os.path.isdir(SCRIPTS_DIR):
        add_folder_to_menu(menu, SCRIPTS_DIR, set())


refresh_tools_menu()