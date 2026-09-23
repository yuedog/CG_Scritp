import nuke
import os
import sys
import importlib.util
import traceback


ROOT_DIR = os.path.dirname(__file__)
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")

MENU_NAME = "My Tools"


def prettify_name(name):
    """
    Tool_Name.py
    -> Tool Name
    """
    name = os.path.splitext(name)[0]
    return name.replace("_", " ")


def run_python_script(file_path):
    """
    动态加载并运行指定 Python 文件。
    优先执行 main() 或 run()。
    如果都没有，则仅执行脚本本身。
    """

    try:
        module_name = (
            "nuke_user_tool_"
            + str(abs(hash(os.path.abspath(file_path))))
        )

        spec = importlib.util.spec_from_file_location(
            module_name,
            file_path
        )

        module = importlib.util.module_from_spec(spec)

        sys.modules[module_name] = module

        spec.loader.exec_module(module)

        if hasattr(module, "main"):
            module.main()

        elif hasattr(module, "run"):
            module.run()

    except Exception:
        print(
            "\nERROR loading tool:\n{}\n".format(file_path)
        )
        traceback.print_exc()


def add_folder_to_menu(menu, folder_path):
    """
    递归扫描目录。
    文件夹 -> 子菜单
    py 文件 -> 菜单命令
    """

    try:
        items = sorted(
            os.listdir(folder_path),
            key=lambda x: x.lower()
        )
    except Exception:
        return

    # ---------- Python 文件 ----------

    for item in items:

        full_path = os.path.join(folder_path, item)

        if not os.path.isfile(full_path):
            continue

        if not item.lower().endswith(".py"):
            continue

        if item.startswith("_"):
            continue

        menu_label = prettify_name(item)

        # 用默认参数固定当前路径
        menu.addCommand(
            menu_label,
            lambda p=full_path: run_python_script(p)
        )

    # ---------- 子文件夹 ----------

    for item in items:

        full_path = os.path.join(folder_path, item)

        if not os.path.isdir(full_path):
            continue

        if item.startswith("_"):
            continue

        submenu = menu.addMenu(
            prettify_name(item)
        )

        add_folder_to_menu(
            submenu,
            full_path
        )


# =========================================================
# 创建顶部菜单
# =========================================================

main_menu = nuke.menu("Nuke")

tools_menu = main_menu.addMenu(
    MENU_NAME
)

if os.path.isdir(SCRIPTS_DIR):
    add_folder_to_menu(
        tools_menu,
        SCRIPTS_DIR
    )