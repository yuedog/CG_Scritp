import re
import nuke

# Blender MultiLayer EXR -> Nuke lighting rebuild
# Usage: select the Read node, then run this script in Nuke's Script Editor.

try:
    source = nuke.selectedNode()
except ValueError:
    nuke.message("请先选择 Blender 多层 EXR 的 Read 节点。")
    raise

layers = sorted(nuke.layers(source))
if not layers:
    nuke.message("没有读取到 Layer，请确认文件为 OpenEXR MultiLayer。")
    raise RuntimeError("No EXR layers found")


def norm(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


ALIASES = {
    "combined": {"combined", "beauty"},
    "diffuse_direct": {"diffdir", "diffusedirect"},
    "diffuse_indirect": {"diffind", "diffuseindirect"},
    "diffuse_color": {"diffcol", "diffusecolor"},
    "glossy_direct": {"glossdir", "glossydirect", "specdir", "speculardirect"},
    "glossy_indirect": {"glossind", "glossyindirect", "specind", "specularindirect"},
    "glossy_color": {"glosscol", "glossycolor", "speccol", "specularcolor"},
    "transmission_direct": {
        "transdir", "transmissiondirect", "refractdir", "refractiondirect"
    },
    "transmission_indirect": {
        "transind", "transmissionindirect", "refractind", "refractionindirect"
    },
    "transmission_color": {
        "transcol", "transmissioncolor", "refractcol", "refractioncolor"
    },
    "volume_direct": {"voldir", "volumedirect"},
    "volume_indirect": {"volind", "volumeindirect"},
    "emission": {"emit", "emission"},
    "environment": {"env", "environment"},
}


def find_layer(key):
    aliases = ALIASES[key]

    for layer in layers:
        if norm(layer.split(".")[-1]) in aliases:
            return layer

    for layer in layers:
        full_name = norm(layer)
        if any(full_name.endswith(alias) for alias in aliases):
            return layer

    return None


found = {key: find_layer(key) for key in ALIASES}


def set_knob(node, knob, value):
    if knob in node.knobs():
        node[knob].setValue(value)


def shuffle(layer, label, x, y):
    try:
        node = nuke.nodes.Shuffle2()
        node.setInput(0, source)
        set_knob(node, "in1", layer)
        set_knob(node, "out1", "rgba")
    except Exception:
        node = nuke.nodes.Shuffle()
        node.setInput(0, source)
        set_knob(node, "in", layer)
        set_knob(node, "out", "rgba")

    node["label"].setValue("{}\n{}".format(label, layer))
    node.setXpos(x)
    node.setYpos(y)
    return node


def merge(a, b, operation, label, x, y):
    node = nuke.nodes.Merge2()
    node.setInput(0, b)  # B
    node.setInput(1, a)  # A
    node["operation"].setValue(operation)
    set_knob(node, "output", "rgb")
    node["label"].setValue(label)
    node.setXpos(x)
    node.setYpos(y)
    return node


def grade(input_node, label, x, y):
    node = nuke.nodes.Grade()
    node.setInput(0, input_node)
    node["label"].setValue(label + "\n调 multiply 控制强度")
    node.setXpos(x)
    node.setYpos(y)
    return node


def add_nodes(nodes, label, x, y):
    nodes = [node for node in nodes if node]
    if not nodes:
        return None, y

    result = nodes[0]
    for index, node in enumerate(nodes[1:], 1):
        y += 90
        result = merge(result, node, "plus", label, x, y)

    return result, y


base_x = source.xpos()
base_y = source.ypos() + 160
spacing = 310
components = []
created = []


def build_colored_component(title, prefix, column):
    x = base_x + column * spacing
    y = base_y

    direct_layer = found.get(prefix + "_direct")
    indirect_layer = found.get(prefix + "_indirect")
    color_layer = found.get(prefix + "_color")

    direct = shuffle(direct_layer, title + " Direct", x - 100, y) if direct_layer else None
    indirect = shuffle(indirect_layer, title + " Indirect", x + 80, y) if indirect_layer else None
    color = shuffle(color_layer, title + " Color", x + 260, y) if color_layer else None

    created.extend(node for node in (direct, indirect, color) if node)

    light, last_y = add_nodes(
        [direct, indirect],
        title + " Direct + Indirect",
        x,
        y + 90,
    )

    if not light:
        return None

    if color:
        last_y += 110
        light = merge(
            light,
            color,
            "multiply",
            "{} = (Direct + Indirect) × Color".format(title),
            x,
            last_y,
        )
        created.append(light)

    last_y += 110
    output = grade(light, title, x, last_y)
    created.append(output)
    return output


# Diffuse / Glossy / Transmission
for title, prefix, column in (
    ("DIFFUSE", "diffuse", -2),
    ("GLOSSY", "glossy", -1),
    ("TRANSMISSION", "transmission", 0),
):
    output = build_colored_component(title, prefix, column)
    if output:
        components.append(output)


# Volume: Direct + Indirect，不乘 Color
volume_x = base_x + spacing
volume_direct = (
    shuffle(found["volume_direct"], "VOLUME Direct", volume_x - 100, base_y)
    if found["volume_direct"] else None
)
volume_indirect = (
    shuffle(found["volume_indirect"], "VOLUME Indirect", volume_x + 80, base_y)
    if found["volume_indirect"] else None
)

created.extend(node for node in (volume_direct, volume_indirect) if node)

volume, volume_y = add_nodes(
    [volume_direct, volume_indirect],
    "VOLUME Direct + Indirect",
    volume_x,
    base_y + 90,
)

if volume:
    volume = grade(volume, "VOLUME", volume_x, volume_y + 110)
    created.append(volume)
    components.append(volume)


# Emission / Environment
for key, title, column in (
    ("emission", "EMISSION", 2),
    ("environment", "ENVIRONMENT", 3),
):
    layer = found.get(key)
    if layer:
        x = base_x + column * spacing
        pass_node = shuffle(layer, title, x, base_y)
        pass_node = grade(pass_node, title, x, base_y + 130)
        created.append(pass_node)
        components.append(pass_node)


if not components:
    nuke.message(
        "没有识别到支持的光照 Pass。\n\nEXR 中现有 Layer：\n{}".format(
            "\n".join(layers)
        )
    )
    raise RuntimeError("No supported Blender lighting passes found")


# 所有分量相加
result = components[0]
final_x = base_x
final_y = base_y + 680

for index, component in enumerate(components[1:], 1):
    result = merge(
        result,
        component,
        "plus",
        "BEAUTY ADD {:02d}".format(index),
        final_x,
        final_y,
    )
    created.append(result)
    final_y += 100


# 从原始 Combined 复制 Alpha，并创建 Difference 检查
combined_layer = found.get("combined")
beauty_reference = None

if combined_layer:
    beauty_reference = shuffle(
        combined_layer,
        "ORIGINAL COMBINED",
        base_x + 4 * spacing,
        base_y + 420,
    )
    created.append(beauty_reference)

    copy_alpha = nuke.nodes.Copy()
    copy_alpha.setInput(0, result)
    copy_alpha.setInput(1, beauty_reference)
    set_knob(copy_alpha, "from0", "rgba.alpha")
    set_knob(copy_alpha, "to0", "rgba.alpha")
    copy_alpha["label"].setValue("COPY ORIGINAL ALPHA")
    copy_alpha.setXpos(final_x)
    copy_alpha.setYpos(final_y)
    result = copy_alpha
    created.append(result)
    final_y += 110


final_node = nuke.nodes.NoOp()
final_node.setInput(0, result)
final_node["label"].setValue(
    "BLENDER BEAUTY REBUILD\n"
    "AO / Shadow / ID / Z / Normal 未参与"
)
final_node.setXpos(final_x)
final_node.setYpos(final_y)
created.append(final_node)


if beauty_reference:
    difference = merge(
        final_node,
        beauty_reference,
        "difference",
        "DIFFERENCE\n越黑越接近 Combined",
        base_x + 4 * spacing,
        final_y,
    )
    created.append(difference)


for node in nuke.allNodes():
    node.setSelected(False)

final_node.setSelected(True)

detected = "\n".join(
    "{}: {}".format(key, layer)
    for key, layer in found.items()
    if layer
)

nuke.message("光照重组完成。\n\n识别到：\n{}".format(detected))
