import nuke

# Blender / MultiLayer EXR automatic layer splitter for Nuke
# Usage:
# 1. Select a Read node containing a multilayer EXR.
# 2. Run this script in Nuke's Script Editor.
#
# The script creates one Shuffle2 node per EXR layer and arranges them in a grid.

try:
    source = nuke.selectedNode()
except ValueError:
    nuke.message("请先选择一个包含多层 EXR 的 Read 节点。")
    raise

layers = sorted(nuke.layers(source))

if not layers:
    nuke.message("没有读取到 EXR Layer，请确认文件是 OpenEXR MultiLayer。")
    raise RuntimeError("No EXR layers found")

# Nuke 默认层，一般不需要单独拆分。
# 如需保留，删除对应名称即可。
skip_layers = {
    "rgb",
    "rgba",
    "alpha",
}

layers = [layer for layer in layers if layer not in skip_layers]

if not layers:
    nuke.message("除默认 rgb / rgba / alpha 外，没有可拆分的 Layer。")
    raise RuntimeError("No usable EXR layers found")

# 布局设置
columns = 5
spacing_x = 220
spacing_y = 150

start_x = source.xpos() - ((columns - 1) * spacing_x) // 2
start_y = source.ypos() + 180

created_nodes = []

for index, layer in enumerate(layers):
    column = index % columns
    row = index // columns

    try:
        shuffle = nuke.nodes.Shuffle2()
        shuffle.setInput(0, source)

        if "in1" in shuffle.knobs():
            shuffle["in1"].setValue(layer)

        if "out1" in shuffle.knobs():
            shuffle["out1"].setValue("rgba")

    except Exception:
        # 兼容较旧版本 Nuke
        shuffle = nuke.nodes.Shuffle()
        shuffle.setInput(0, source)

        if "in" in shuffle.knobs():
            shuffle["in"].setValue(layer)

        if "out" in shuffle.knobs():
            shuffle["out"].setValue("rgba")

    shuffle["label"].setValue(layer)

    if "postage_stamp" in shuffle.knobs():
        shuffle["postage_stamp"].setValue(True)

    shuffle.setXpos(start_x + column * spacing_x)
    shuffle.setYpos(start_y + row * spacing_y)

    created_nodes.append(shuffle)

# 取消所有节点选择，只选中新建节点
for node in nuke.allNodes():
    node.setSelected(False)

for node in created_nodes:
    node.setSelected(True)

nuke.message(
    "多层 EXR 拆分完成。\n"
    "共创建 {} 个 Shuffle 节点。".format(len(created_nodes))
)
