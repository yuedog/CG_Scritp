bl_info = {
    "name": "文件名设置",
    "author": "OpenAI",
    "version": (2, 1, 0),
    "blender": (5, 0, 0),
    "location": "合成器 > N 面板 > 名 > 文件名设置",
    "description": "统一 File Output 路径、文件名变量、视图层名称和渲染计数",
    "category": "Compositing",
}

import bpy
from bpy.app.handlers import persistent


class OUTPUTNAME_PG_template_token(bpy.types.PropertyGroup):
    value: bpy.props.StringProperty(name="内容", default="")


def get_compositor_tree(scene):
    tree = getattr(scene, "compositing_node_group", None)
    return tree if tree is not None else getattr(scene, "node_tree", None)


def iter_file_output_nodes(tree, visited=None):
    if tree is None:
        return
    if visited is None:
        visited = set()
    try:
        pointer = tree.as_pointer()
    except Exception:
        return
    if pointer in visited:
        return
    visited.add(pointer)
    for node in tree.nodes:
        if node.bl_idname == "CompositorNodeOutputFile":
            yield node
        node_tree = getattr(node, "node_tree", None)
        if node_tree is not None and getattr(node_tree, "bl_idname", "") == "CompositorNodeTree":
            yield from iter_file_output_nodes(node_tree, visited)


def get_active_file_output(context):
    space = context.space_data
    tree = getattr(space, "edit_tree", None) if space else None
    node = tree.nodes.active if tree else None
    return node if node and node.bl_idname == "CompositorNodeOutputFile" else None


def get_first_file_output(scene):
    return next(iter(iter_file_output_nodes(get_compositor_tree(scene))), None)


def find_connected_render_layer(file_output_node):
    if file_output_node is None:
        return None
    queue = [link.from_node for socket in file_output_node.inputs if socket.is_linked for link in socket.links]
    visited = set()
    while queue:
        node = queue.pop(0)
        try:
            pointer = node.as_pointer()
        except Exception:
            pointer = id(node)
        if pointer in visited:
            continue
        visited.add(pointer)
        if node.bl_idname == "CompositorNodeRLayers":
            return node
        queue.extend(
            link.from_node
            for socket in node.inputs
            if socket.is_linked
            for link in socket.links
            if link.from_node
        )
    return None


def get_connected_view_layer_name(file_output_node):
    node = find_connected_render_layer(file_output_node)
    if node is None:
        return ""
    try:
        layer = node.layer
        return "" if not layer or layer == "PLACEHOLDER" else layer
    except Exception:
        return ""


DEFAULT_TOKENS = (
    "{scene_name}", "_", "{view_layer_name}", "_",
    "R", "{render_count}", "_", "####",
)


def ensure_default_template(scene):
    """保留为兼容入口；模板现在直接存储在文字框属性中。"""
    return


def get_template_string(scene):
    return scene.output_filename_template


def format_render_count(scene, count):
    return f"{count:0{max(1, scene.output_render_count_digits)}d}"


def make_filename(scene, file_output_node=None, count=None):
    if count is None:
        count = scene.output_render_count
    result = get_template_string(scene)
    result = result.replace("{render_count}", format_render_count(scene, count))
    layer_name = get_connected_view_layer_name(file_output_node) if file_output_node else ""
    return result.replace("{view_layer_name}", layer_name)


def update_file_outputs(scene, count=None):
    changed = 0
    for node in iter_file_output_nodes(get_compositor_tree(scene)):
        if hasattr(node, "file_name"):
            node.file_name = make_filename(scene, node, count)
            changed += 1
    return changed


def get_file_output_format_label(node):
    """生成简短、稳定的 File Output 格式摘要。"""
    settings = getattr(node, "format", None)
    if settings is None:
        return "输出格式未知"

    format_names = {
        "OPEN_EXR": "OpenEXR",
        "OPEN_EXR_MULTILAYER": "OpenEXR 多层",
        "PNG": "PNG",
        "JPEG": "JPEG",
        "TIFF": "TIFF",
        "TARGA": "TGA",
        "TARGA_RAW": "TGA Raw",
        "BMP": "BMP",
        "HDR": "Radiance HDR",
        "CINEON": "Cineon",
        "DPX": "DPX",
        "WEBP": "WebP",
        "FFMPEG": "FFmpeg",
    }
    file_format = getattr(settings, "file_format", "")
    parts = [format_names.get(file_format, file_format or "未知格式")]

    color_mode = getattr(settings, "color_mode", "")
    if color_mode:
        parts.append(color_mode)

    color_depth = getattr(settings, "color_depth", "")
    if color_depth:
        parts.append(f"{color_depth}-bit")

    if file_format in {"OPEN_EXR", "OPEN_EXR_MULTILAYER"}:
        codec = getattr(settings, "exr_codec", "")
        if codec:
            parts.append(codec.replace("_", " "))
    elif file_format == "TIFF":
        compression = getattr(settings, "tiff_codec", "")
        if compression:
            parts.append(compression.replace("_", " "))

    return " · ".join(parts)


def update_file_output_labels(scene):
    """更新格式标签；关闭功能时恢复启用前的标签。"""
    enabled = getattr(scene, "output_show_format_in_label", True)
    changed = 0
    key = "_output_name_original_label"

    for node in iter_file_output_nodes(get_compositor_tree(scene)):
        if enabled:
            if key not in node:
                node[key] = node.label
            label = get_file_output_format_label(node)
            if node.label != label:
                node.label = label
                changed += 1
        elif key in node:
            node.label = node[key]
            del node[key]
            changed += 1

    return changed


def format_label_setting_updated(scene, context):
    try:
        update_file_output_labels(scene)
    except Exception as exc:
        print(f"[文件名设置] 节点格式标签更新失败: {exc}")


def apply_common_directory(scene):
    changed = 0
    for node in iter_file_output_nodes(get_compositor_tree(scene)):
        if hasattr(node, "directory"):
            node.directory = scene.output_common_directory
            changed += 1
    return changed


def common_directory_updated(scene, context):
    try:
        apply_common_directory(scene)
    except Exception as exc:
        print(f"[输出名称设置] 统一路径同步失败: {exc}")


def filename_settings_updated(scene, context):
    try:
        update_file_outputs(scene)
    except Exception as exc:
        print(f"[输出名称设置] 文件名更新失败: {exc}")


@persistent
def output_render_init_handler(scene, *args):
    apply_common_directory(scene)
    if scene.output_render_count_enabled:
        scene.output_render_count += 1
    update_file_outputs(scene, scene.output_render_count)
    update_file_output_labels(scene)
    print(f"[输出名称设置] 渲染次数：{format_render_count(scene, scene.output_render_count)}")


class COMPOSITOR_OT_output_token_add(bpy.types.Operator):
    bl_idname = "compositor.output_token_add"
    bl_label = "添加变量"
    bl_description = "添加到文件名模板末尾"
    token: bpy.props.StringProperty()

    def execute(self, context):
        context.scene.output_filename_template += self.token
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_token_remove(bpy.types.Operator):
    bl_idname = "compositor.output_token_remove"
    bl_label = "删除"
    bl_description = "从文件名模板删除这一项"
    index: bpy.props.IntProperty()

    def execute(self, context):
        tokens = context.scene.output_template_tokens
        if not 0 <= self.index < len(tokens):
            return {'CANCELLED'}
        tokens.remove(self.index)
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_token_edit(bpy.types.Operator):
    bl_idname = "compositor.output_token_edit"
    bl_label = "编辑模板内容"
    bl_description = "点击编辑这一段文件名"
    index: bpy.props.IntProperty()
    value: bpy.props.StringProperty(name="内容")

    def invoke(self, context, event):
        tokens = context.scene.output_template_tokens
        if not 0 <= self.index < len(tokens):
            return {'CANCELLED'}
        self.value = tokens[self.index].value
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        tokens = context.scene.output_template_tokens
        if not 0 <= self.index < len(tokens):
            return {'CANCELLED'}
        tokens[self.index].value = self.value
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_add_text(bpy.types.Operator):
    bl_idname = "compositor.output_add_text"
    bl_label = "添加文字"
    bl_description = "添加自定义文字到文件名模板"
    text: bpy.props.StringProperty(name="文字", default="R")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        if not self.text:
            return {'CANCELLED'}
        context.scene.output_filename_template += self.text
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_template_clear(bpy.types.Operator):
    bl_idname = "compositor.output_template_clear"
    bl_label = "清空模板"

    def execute(self, context):
        context.scene.output_filename_template = ""
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_template_reset(bpy.types.Operator):
    bl_idname = "compositor.output_template_reset"
    bl_label = "恢复默认"

    def execute(self, context):
        context.scene.output_filename_template = "{scene_name}_{view_layer_name}_R{render_count}_####"
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_name_apply(bpy.types.Operator):
    bl_idname = "compositor.output_name_apply"
    bl_label = "刷新全部输出名称"

    def execute(self, context):
        changed = update_file_outputs(context.scene)
        update_file_output_labels(context.scene)
        self.report({'INFO'}, f"已更新 {changed} 个 File Output")
        return {'FINISHED'}


class COMPOSITOR_OT_output_path_apply(bpy.types.Operator):
    bl_idname = "compositor.output_path_apply"
    bl_label = "同步到全部"

    def execute(self, context):
        changed = apply_common_directory(context.scene)
        self.report({'INFO'}, f"已同步 {changed} 个 File Output")
        return {'FINISHED'}


class COMPOSITOR_OT_output_path_get_selected(bpy.types.Operator):
    bl_idname = "compositor.output_path_get_selected"
    bl_label = "读取当前节点"

    def execute(self, context):
        node = get_active_file_output(context)
        if node is None:
            self.report({'WARNING'}, "请先选中一个 File Output")
            return {'CANCELLED'}
        context.scene.output_common_directory = node.directory
        return {'FINISHED'}


class COMPOSITOR_OT_output_path_convert(bpy.types.Operator):
    bl_idname = "compositor.output_path_convert"
    bl_label = "路径转换"
    mode: bpy.props.EnumProperty(items=[
        ('RELATIVE', "相对路径", ""),
        ('ABSOLUTE', "绝对路径", ""),
    ])

    def execute(self, context):
        scene = context.scene
        path = scene.output_common_directory
        if not path:
            return {'CANCELLED'}
        if "{blend_dir}" in path or "{blend_dir_lib}" in path:
            self.report({'WARNING'}, "动态路径变量不进行静态路径转换")
            return {'CANCELLED'}
        if not bpy.data.filepath:
            self.report({'ERROR'}, "请先保存 .blend 文件")
            return {'CANCELLED'}
        try:
            if self.mode == 'ABSOLUTE':
                scene.output_common_directory = bpy.path.abspath(path)
            else:
                scene.output_common_directory = bpy.path.relpath(bpy.path.abspath(path))
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class COMPOSITOR_OT_output_count_minus(bpy.types.Operator):
    bl_idname = "compositor.output_count_minus"
    bl_label = "-1"

    def execute(self, context):
        context.scene.output_render_count = max(0, context.scene.output_render_count - 1)
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_count_plus(bpy.types.Operator):
    bl_idname = "compositor.output_count_plus"
    bl_label = "+1"

    def execute(self, context):
        context.scene.output_render_count += 1
        update_file_outputs(context.scene)
        return {'FINISHED'}


class COMPOSITOR_OT_output_count_reset(bpy.types.Operator):
    bl_idname = "compositor.output_count_reset"
    bl_label = "重置为 0"

    def execute(self, context):
        context.scene.output_render_count = 0
        update_file_outputs(context.scene)
        return {'FINISHED'}


VARIABLES = (
    ("场景名", "{scene_name}"),
    ("视图层名", "{view_layer_name}"),
    ("渲染次数", "{render_count}"),
    ("相机名", "{camera_name}"),
    ("Blend 文件名", "{blend_name}"),
    ("Blend 目录", "{blend_dir}"),
    ("库文件名", "{blend_name_lib}"),
    ("库文件目录", "{blend_dir_lib}"),
    ("节点名", "{node_name}"),
    ("帧率", "{fps}"),
    ("横向分辨率", "{resolution_x}"),
    ("纵向分辨率", "{resolution_y}"),
    ("帧号", "####"),
)


class COMPOSITOR_PT_output_name_settings(bpy.types.Panel):
    bl_label = "文件名设置"
    bl_idname = "COMPOSITOR_PT_output_name_settings"
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "输出"

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return bool(space and getattr(space, "tree_type", "") == "CompositorNodeTree")

    def draw(self, context):
        try:
            layout = self.layout
            scene = context.scene

            # 1. 文件名预览
            preview_node = get_active_file_output(context) or get_first_file_output(scene)
            next_count = scene.output_render_count + (1 if scene.output_render_count_enabled else 0)
            preview = make_filename(scene, preview_node, next_count)
            preview_box = layout.box()
            preview_box.label(text="下一次渲染文件名")
            preview_row = preview_box.row()
            preview_row.scale_y = 1.35
            preview_row.operator(
                "compositor.output_name_apply",
                text=preview or "（空文件名）",
            )

            # 6. 渲染计数
            box = layout.box()
            box.label(text="渲染计数")
            box.prop(scene, "output_render_count_enabled", text="渲染开始时自动 +1")
            row = box.row(align=True)
            row.scale_y = 1.25
            row.prop(scene, "output_render_count_digits", text="计数位数")
            row.prop(scene, "output_render_count", text="当前")
            row.operator("compositor.output_count_reset", text="重置为 0")

            # 2. 保存路径
            box = layout.box()
            box.label(text="保存路径")
            box.prop(scene, "output_common_directory", text="")
            box.prop(scene, "output_show_format_in_label", text="节点标签显示输出格式")
            row = box.row(align=True)
            row.operator("compositor.output_path_get_selected", text="读取当前节点")
            row.operator("compositor.output_path_apply", text="同步到全部")
            row = box.row(align=True)
            op = row.operator("compositor.output_path_convert", text="转相对路径")
            op.mode = 'RELATIVE'
            op = row.operator("compositor.output_path_convert", text="转绝对路径")
            op.mode = 'ABSOLUTE'

            # 3. 文件名文字框
            box = layout.box()
            box.label(text="文件名模板")
            box.prop(scene, "output_filename_template", text="")
            row = box.row(align=True)
            row.operator("compositor.output_add_text", text="添加文字")
            row.operator("compositor.output_template_reset", text="恢复默认")
            row.operator("compositor.output_template_clear", text="清空")

            # 4. 快速添加分隔符
            box.label(text="快速添加分隔符")
            row = box.row(align=True)
            for label, token in (
                ("下划线 _", "_"), ("连字符 -", "-"),
                ("点 .", "."), ("空格", " "),
            ):
                op = row.operator("compositor.output_token_add", text=label)
                op.token = token

            # 5. 可用变量
            box.label(text="可用变量（点击追加）")
            grid = box.grid_flow(
                row_major=True, columns=2,
                even_columns=True, even_rows=True, align=True,
            )
            for label, token in VARIABLES:
                op = grid.operator("compositor.output_token_add", text=label)
                op.token = token
            refresh_row = box.row()
            refresh_row.scale_y = 1.55
            refresh_row.operator("compositor.output_name_apply", text="刷新全部输出名称")
        except Exception as exc:
            box = self.layout.box()
            box.label(text="面板加载失败")
            box.label(text=str(exc)[:180])
            print(f"[文件名设置] 面板绘制失败: {exc}")

classes = (
    OUTPUTNAME_PG_template_token,
    COMPOSITOR_OT_output_token_add,
    COMPOSITOR_OT_output_token_remove,
    COMPOSITOR_OT_output_token_edit,
    COMPOSITOR_OT_output_add_text,
    COMPOSITOR_OT_output_template_clear,
    COMPOSITOR_OT_output_template_reset,
    COMPOSITOR_OT_output_name_apply,
    COMPOSITOR_OT_output_path_apply,
    COMPOSITOR_OT_output_path_get_selected,
    COMPOSITOR_OT_output_path_convert,
    COMPOSITOR_OT_output_count_minus,
    COMPOSITOR_OT_output_count_plus,
    COMPOSITOR_OT_output_count_reset,
    COMPOSITOR_PT_output_name_settings,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.output_filename_template = bpy.props.StringProperty(
        name="文件名模板",
        default="{scene_name}_{view_layer_name}_R{render_count}_####",
        update=filename_settings_updated,
    )
    bpy.types.Scene.output_template_tokens = bpy.props.CollectionProperty(type=OUTPUTNAME_PG_template_token)
    bpy.types.Scene.output_template_initialized = bpy.props.BoolProperty(default=False, options={'HIDDEN'})
    bpy.types.Scene.output_show_format_in_label = bpy.props.BoolProperty(
        name="节点标签显示输出格式",
        default=True,
        update=format_label_setting_updated,
    )
    bpy.types.Scene.output_common_directory = bpy.props.StringProperty(
        name="统一保存路径", default="//", update=common_directory_updated
    )
    bpy.types.Scene.output_render_count = bpy.props.IntProperty(
        name="渲染次数", default=0, min=0, update=filename_settings_updated
    )
    bpy.types.Scene.output_render_count_enabled = bpy.props.BoolProperty(name="自动计数", default=True)
    bpy.types.Scene.output_render_count_digits = bpy.props.IntProperty(
        name="计数位数", default=2, min=1, max=9, update=filename_settings_updated
    )
    for handler in list(bpy.app.handlers.render_init):
        if getattr(handler, "__name__", "") == "output_render_init_handler":
            bpy.app.handlers.render_init.remove(handler)
    bpy.app.handlers.render_init.append(output_render_init_handler)


def unregister():
    if output_render_init_handler in bpy.app.handlers.render_init:
        bpy.app.handlers.render_init.remove(output_render_init_handler)
    for name in (
        "output_render_count_digits", "output_render_count_enabled", "output_render_count",
        "output_common_directory", "output_show_format_in_label", "output_filename_template", "output_template_initialized", "output_template_tokens",
    ):
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
