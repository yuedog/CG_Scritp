import nuke
import importlib
import sys

import nuke_blender_autoaov


# 创建 EXR工具 菜单
utilitiesMenu = nuke.menu("Nuke").addMenu("EXR工具")


# 灯光分层
utilitiesMenu.addCommand(
    "nuke_blender_autoaov",
    "nuke_blender_autoaov.shuffle_and_combine_light_groups()"
)


def run_script_module(module_name):
    """
    首次使用时导入脚本；
    再次使用时重新加载，确保脚本可以重复执行。
    """
    if module_name in sys.modules:
        importlib.reload(sys.modules[module_name])
    else:
        importlib.import_module(module_name)



# 拆分多层 EXR
utilitiesMenu.addCommand(
    "拆分多层 EXR",
    lambda: run_script_module("nuke_multilayer_exr_splitter")
)


# 光照通道合成
utilitiesMenu.addCommand(
    "光照通道合成",
    lambda: run_script_module("blender_exr_light_rebuild_nuke")
)


# Cryptomatte 输出
utilitiesMenu.addCommand(
    "输出 Cryptomatte 材质+物体",
    lambda: run_script_module("crypt_export").create_crypto_export()
)


# 批量 Cryptomatte 输出
utilitiesMenu.addCommand(
    "批量cryp",
    lambda: run_script_module("batch_crypto")
)


# 批量生成 16-bit sRGB PNG Write
utilitiesMenu.addCommand(
    "批量输出PNG (16位 sRGB)",
    lambda: run_script_module("batch_write_png")
)