bl_info = {
    "name": "一键渲染工作台",
    "author": "OpenAI Codex",
    "version": (1, 2, 0),
    "blender": (3, 6, 0),
    "location": "属性编辑器 > 输出属性 > 一键渲染工作台 / 合成器侧边栏 > ID 渲染",
    "description": "Render Material ID and Random ID images using Workbench",
    "category": "Render",
}

import os
import struct
import tempfile
import zlib

import bpy


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
ID_JOBS = (
    ("MATERIAL", "材质ID"),
    ("RANDOM", "随机ID"),
)


def _first_file_output_path(scene):
    """Return the first compositor File Output node path, or the blend directory."""
    # Blender 5.0 moved the compositor to a separate node-group datablock.
    node_tree = getattr(scene, "compositing_node_group", None)
    if node_tree is None:
        node_tree = getattr(scene, "node_tree", None)
    if node_tree:
        for node in node_tree.nodes:
            if node.type == "OUTPUT_FILE":
                # Blender 5.0 renamed base_path to directory.
                base_path = (getattr(node, "directory", None)
                             if hasattr(node, "directory")
                             else getattr(node, "base_path", ""))
                base_path = (base_path or "").strip()
                if base_path:
                    return bpy.path.abspath(base_path)
                # Only the first output node supplies the destination.
                break

    if bpy.data.filepath:
        return os.path.dirname(bpy.data.filepath)

    raise ValueError("请先保存工程，或在合成器首个文件输出节点中设置输出目录")


def _output_jobs(output_dir, save_mode):
    suffix = ""
    if save_mode == "NUMBERED":
        index = 1
        while True:
            suffix = f"_{index:03d}"
            paths = [os.path.join(output_dir, name + suffix + ".png")
                     for _, name in ID_JOBS]
            if not any(os.path.lexists(path) or os.path.lexists(path + ".dpi_tmp")
                       for path in paths):
                break
            index += 1
    return [(color, os.path.join(output_dir, name + suffix + ".png"))
            for color, name in ID_JOBS]


def _png_chunk(chunk_type, data):
    payload = chunk_type + data
    return (
        struct.pack(">I", len(data))
        + payload
        + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)
    )


def _set_png_dpi(filepath, dpi=72):
    """Insert/replace the PNG pHYs chunk without requiring Pillow."""
    pixels_per_meter = round(dpi / 0.0254)
    phys = _png_chunk(
        b"pHYs",
        struct.pack(">IIB", pixels_per_meter, pixels_per_meter, 1),
    )

    with open(filepath, "rb") as handle:
        source = handle.read()
    if not source.startswith(PNG_SIGNATURE):
        raise ValueError("Rendered file is not a valid PNG")

    chunks = []
    offset = len(PNG_SIGNATURE)
    inserted = False
    while offset + 12 <= len(source):
        length = struct.unpack(">I", source[offset : offset + 4])[0]
        end = offset + 12 + length
        if end > len(source):
            raise ValueError("Rendered PNG is truncated")
        chunk_type = source[offset + 4 : offset + 8]
        chunk = source[offset:end]

        if chunk_type == b"pHYs":
            if not inserted:
                chunks.append(phys)
                inserted = True
        else:
            chunks.append(chunk)
            if chunk_type == b"IHDR" and not inserted:
                chunks.append(phys)
                inserted = True

        offset = end
        if chunk_type == b"IEND":
            break

    temp_path = filepath + ".dpi_tmp"
    try:
        with open(temp_path, "wb") as handle:
            handle.write(PNG_SIGNATURE)
            handle.write(b"".join(chunks))
        os.replace(temp_path, filepath)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


class RENDER_OT_workbench_ids(bpy.types.Operator):
    bl_idname = "render.workbench_ids"
    bl_label = "一键渲染工作台"
    bl_description = "使用平面光照、当前分辨率和面板中的 PNG 设置渲染两张 ID 图"
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        try:
            output_dir = os.path.normpath(_first_file_output_path(scene))
            os.makedirs(output_dir, exist_ok=True)
            jobs = _output_jobs(output_dir, scene.workbench_id_save_mode)
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, f"无法创建输出目录：{exc}")
            return {"CANCELLED"}

        render = scene.render
        image = render.image_settings
        shading = scene.display.shading
        saved = {
            "engine": render.engine,
            "filepath": render.filepath,
            "media_type": getattr(image, "media_type", None),
            "save_output": getattr(render, "save_output", None),
            "file_format": image.file_format,
            "color_mode": render.image_settings.color_mode,
            "color_depth": render.image_settings.color_depth,
            "compression": render.image_settings.compression,
            "color_type": shading.color_type,
            "light": shading.light,
            "use_file_extension": render.use_file_extension,
            "use_compositing": render.use_compositing,
        }

        rendered = []
        try:
            render.engine = "BLENDER_WORKBENCH"
            shading.light = "FLAT"
            # Blender filters file_format according to the current media type.
            if saved["media_type"] not in (None, "IMAGE"):
                image.media_type = "IMAGE"
            image.file_format = "PNG"
            if saved["save_output"] is False:
                render.save_output = True
            color_mode = scene.workbench_id_png_color
            if color_mode == "AUTO":
                color_mode = "RGBA" if render.film_transparent else "RGB"
            render.image_settings.color_mode = color_mode
            render.image_settings.color_depth = scene.workbench_id_png_depth
            render.image_settings.compression = scene.workbench_id_png_compression
            render.use_file_extension = True
            # The compositor path is used as the destination only. Disabling
            # compositing keeps ID colors untouched by the node graph.
            render.use_compositing = False

            for color_type, filepath in jobs:
                shading.color_type = color_type
                render.filepath = filepath
                bpy.ops.render.render(write_still=True)
                _set_png_dpi(filepath, scene.workbench_id_png_dpi)
                rendered.append(filepath)

        except Exception as exc:
            self.report({"ERROR"}, f"ID 渲染失败：{exc}")
            return {"CANCELLED"}
        finally:
            # Restore the media type before its format and dependent settings.
            for target, keys in (
                (render, ("engine", "filepath", "save_output", "use_file_extension", "use_compositing")),
                (image, ("media_type", "file_format", "color_mode", "color_depth", "compression")),
                (shading, ("color_type", "light")),
            ):
                for key in keys:
                    try:
                        if saved[key] is not None and getattr(target, key) != saved[key]:
                            setattr(target, key, saved[key])
                    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
                        self.report({"WARNING"}, f"未能恢复 {key}，{exc}")

        self.report({"INFO"}, f"已输出 2 张 ID 图：{output_dir}")
        return {"FINISHED"}


class RENDER_OT_workbench_open_output(bpy.types.Operator):
    bl_idname = "render.workbench_open_output"
    bl_label = "一键打开输出目录"
    bl_description = "打开 ID 图输出目录；目录尚不存在时自动创建"

    def execute(self, context):
        try:
            output_dir = os.path.abspath(_first_file_output_path(context.scene))
            os.makedirs(output_dir, exist_ok=True)
            result = bpy.ops.wm.path_open(filepath=output_dir)
            if "FINISHED" not in result:
                self.report({"ERROR"}, f"无法打开输出目录：{output_dir}")
                return {"CANCELLED"}
        except (OSError, ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, f"无法打开输出目录：{exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


def _draw_id_settings(layout, scene):
    layout.prop(scene, "workbench_id_save_mode", expand=True)
    box = layout.box()
    box.label(text="PNG 参数")
    box.prop(scene, "workbench_id_png_color")
    box.prop(scene, "workbench_id_png_depth", expand=True)
    box.prop(scene, "workbench_id_png_compression", slider=True)
    box.prop(scene, "workbench_id_png_dpi")


class NODE_PT_workbench_ids(bpy.types.Panel):
    bl_label = "一键渲染工作台"
    bl_space_type = "NODE_EDITOR"
    bl_region_type = "UI"
    bl_category = "ID 渲染"

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return bool(space and space.tree_type == "CompositorNodeTree")

    def draw(self, context):
        layout = self.layout
        _draw_id_settings(layout, context.scene)
        layout.operator(RENDER_OT_workbench_ids.bl_idname, icon="RENDER_STILL")
        layout.operator(RENDER_OT_workbench_open_output.bl_idname, icon="FILE_FOLDER")
        layout.label(text="输出：首个文件输出节点路径")
        layout.label(text="平面光照 · 当前分辨率")


class RENDER_PT_workbench_ids(bpy.types.Panel):
    bl_label = "一键渲染工作台"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "output"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.row(align=True).prop(scene, "workbench_id_save_mode", expand=True)
        col.prop(scene, "workbench_id_png_color", text="PNG 颜色模式")
        col.row(align=True).prop(scene, "workbench_id_png_depth", expand=True)
        col.prop(scene, "workbench_id_png_compression", slider=True)
        col.prop(scene, "workbench_id_png_dpi")
        layout.separator()
        layout.operator(RENDER_OT_workbench_ids.bl_idname, icon="RENDER_STILL")
        layout.operator(RENDER_OT_workbench_open_output.bl_idname, icon="FILE_FOLDER")


CLASSES = (
    RENDER_OT_workbench_ids,
    RENDER_OT_workbench_open_output,
    NODE_PT_workbench_ids,
    RENDER_PT_workbench_ids,
)


def register():
    bpy.types.Scene.workbench_id_save_mode = bpy.props.EnumProperty(
        name="保存方式",
        items=[("OVERWRITE", "覆盖", "覆盖同名 ID 图"),
               ("NUMBERED", "增加序号", "从 001 起选取两张图均未占用的序号")],
        default="OVERWRITE",
    )
    bpy.types.Scene.workbench_id_png_color = bpy.props.EnumProperty(
        name="颜色模式",
        items=[("AUTO", "自动", "根据当前透明背景设置选择 RGB 或 RGBA"),
               ("BW", "黑白", "输出灰度图，无法保留彩色 ID"),
               ("RGB", "RGB", "彩色，不含透明通道"),
               ("RGBA", "RGBA", "彩色，包含透明通道；背景透明度沿用场景设置")],
        default="AUTO",
    )
    bpy.types.Scene.workbench_id_png_depth = bpy.props.EnumProperty(
        name="位深", items=[("8", "8 位", "每通道 8 位"),
                             ("16", "16 位", "每通道 16 位")], default="8",
    )
    bpy.types.Scene.workbench_id_png_compression = bpy.props.IntProperty(
        name="压缩率", description="PNG 无损压缩级别", default=0, min=0, max=100,
        subtype="PERCENTAGE",
    )
    bpy.types.Scene.workbench_id_png_dpi = bpy.props.IntProperty(
        name="像素密度 (DPI)", description="仅写入密度元数据，不改变图像像素尺寸",
        default=72, min=1, max=10000,
    )
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    for name in ("workbench_id_save_mode", "workbench_id_png_color",
                 "workbench_id_png_depth", "workbench_id_png_compression",
                 "workbench_id_png_dpi"):
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)


if __name__ == "__main__":
    register()
