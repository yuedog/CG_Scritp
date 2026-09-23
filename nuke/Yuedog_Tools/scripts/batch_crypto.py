import nuke
import os
import re

def batch_crypto():
    selected_nodes = nuke.selectedNodes()
    if not selected_nodes:
        nuke.message("请先选择至少一个 Read 节点！")
        return

    nuke.Undo().begin("Batch Cryptomatte & Write")

    try:
        for node in selected_nodes:
            if not node.knob("file"):
                continue

            file_path = node["file"].value()
            if not file_path:
                continue

            dir_name = os.path.dirname(file_path)
            file_name = os.path.basename(file_path)
            base_name = os.path.splitext(file_name)[0]
            base_name = re.sub(r'(\.|\_)(%0\d+d|#+|[0-9]+)$', '', base_name)

            node_x = node.xpos()
            node_y = node.ypos()

            # 1. 创建 Cryptomatte 节点
            crypto = nuke.nodes.Cryptomatte()
            crypto.setInput(0, node)
            crypto.setXYpos(node_x + 180, node_y + 80)

            # 适配 UE5 ActorHitProxyMask 层
            if crypto.knob("layerSelection"):
                crypto["layerSelection"].setValue("ActorHitProxyMask")

            # 开启彩色预览模式
            if crypto.knob("previewMode"):
                crypto["previewMode"].setValue("Colors")

            # 2. 创建 Write 节点输出 ID
            write_crypto = nuke.nodes.Write()
            write_crypto.setInput(0, crypto)
            write_crypto.setXYpos(node_x + 180, node_y + 160)

            crypto_path = os.path.join(dir_name, f"{base_name}_id.####.png").replace("\\", "/")
            write_crypto["file"].setValue(crypto_path)
            write_crypto["file_type"].setValue("png")

            if write_crypto.knob("channels"):
                write_crypto["channels"].setValue("rgb")

    finally:
        nuke.Undo().end()

# 顶格直接执行，确保无论导入还是重载都能触发
batch_crypto()