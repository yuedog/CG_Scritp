import nuke
import os
import re

def batch_write_png():
    selected_nodes = nuke.selectedNodes()
    if not selected_nodes:
        nuke.message("请先选择至少一个 Read 节点！")
        return

    nuke.Undo().begin("Batch Write PNG 16bit sRGB")

    try:
        for node in selected_nodes:
            # 获取节点文件路径
            file_knob = node.knob("file")
            if not file_knob:
                continue

            file_path = file_knob.value()
            if not file_path:
                continue

            # 解析路径与文件名
            dir_name = os.path.dirname(file_path)
            file_name = os.path.basename(file_path)
            base_name = os.path.splitext(file_name)[0]
            # 去除帧编号占位符 (.####, .%04d 等)
            base_name = re.sub(r'(\.|\_)(%0\d+d|#+|[0-9]+)$', '', base_name)

            node_x = node.xpos()
            node_y = node.ypos()

            # 创建 Write 节点并连接
            write_node = nuke.nodes.Write()
            write_node.setInput(0, node)
            write_node.setXYpos(node_x, node_y + 120)

            # 设置输出路径与类型
            out_path = os.path.join(dir_name, f"{base_name}.####.png").replace("\\", "/")
            write_node["file"].setValue(out_path)
            write_node["file_type"].setValue("png")

            # 安全设置 16 bit 位深
            if write_node.knob("datatype"):
                try:
                    write_node["datatype"].setValue("16 bit")
                except:
                    pass

            # 安全设置颜色空间 (自适应 Nuke 默认色彩与 OCIO / ACES 配置)
            if write_node.knob("colorspace"):
                # 尝试常见的 sRGB 命名预设
                candidate_spaces = [
                    "sRGB", 
                    "sRGB - Texture", 
                    "Output - sRGB", 
                    "sRGB (ACES)", 
                    "Utility - sRGB - Texture"
                ]
                for cs in candidate_spaces:
                    try:
                        write_node["colorspace"].setValue(cs)
                        break
                    except:
                        continue

    except Exception as e:
        nuke.message(f"运行出错: {str(e)}")
    finally:
        nuke.Undo().end()

# 顶格执行
batch_write_png()