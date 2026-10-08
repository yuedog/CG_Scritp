bl_info = {
    "name": "视图层渲染管理",
    "author": "OpenAI",
    "version": (1, 0, 1),
    "blender": (4, 0, 0),
    "location": "Compositor > N Panel > 输出",
    "description": "在合成器 N 面板中快速控制哪些 View Layer 参与渲染",
    "category": "Render",
}

import bpy


# =========================================================
# Operators
# =========================================================

class VIEWLAYER_OT_enable_all(bpy.types.Operator):
    bl_idname = "viewlayer_render.enable_all"
    bl_label = "全选"
    bl_description = "让所有视图层参与渲染"

    def execute(self, context):
        for layer in context.scene.view_layers:
            layer.use = True
        return {'FINISHED'}


class VIEWLAYER_OT_disable_all(bpy.types.Operator):
    bl_idname = "viewlayer_render.disable_all"
    bl_label = "全不选"
    bl_description = "让所有视图层都不参与渲染"

    def execute(self, context):
        for layer in context.scene.view_layers:
            layer.use = False
        return {'FINISHED'}


class VIEWLAYER_OT_invert(bpy.types.Operator):
    bl_idname = "viewlayer_render.invert"
    bl_label = "反选"
    bl_description = "反转所有视图层的渲染状态"

    def execute(self, context):
        for layer in context.scene.view_layers:
            layer.use = not layer.use
        return {'FINISHED'}


class VIEWLAYER_OT_only_current(bpy.types.Operator):
    bl_idname = "viewlayer_render.only_current"
    bl_label = "仅当前"
    bl_description = "只渲染当前正在使用的视图层"

    def execute(self, context):
        current_layer = context.view_layer
        for layer in context.scene.view_layers:
            layer.use = (layer == current_layer)
        return {'FINISHED'}


# =========================================================
# UI
# =========================================================

class VIEWLAYER_PT_render_manager(bpy.types.Panel):
    bl_label = "视图层渲染管理"
    bl_idname = "VIEWLAYER_PT_render_manager"

    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "输出"

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return (
            space is not None
            and space.type == 'NODE_EDITOR'
            and space.tree_type == 'CompositorNodeTree'
            and context.scene is not None
        )

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        box = layout.box()

        for layer in scene.view_layers:
            row = box.row(align=True)

            if layer == context.view_layer:
                icon = 'RADIOBUT_ON'
            else:
                icon = 'RADIOBUT_OFF'

            row.prop(layer, "use", text=layer.name, icon=icon)

        layout.separator()

        row = layout.row(align=True)
        row.operator("viewlayer_render.enable_all", text="全选", icon='CHECKBOX_HLT')
        row.operator("viewlayer_render.disable_all", text="全不选", icon='CHECKBOX_DEHLT')
        row.operator("viewlayer_render.invert", text="反选", icon='ARROW_LEFTRIGHT')

        layout.separator()

        layout.operator(
            "viewlayer_render.only_current",
            text="仅渲染当前视图层",
            icon='RESTRICT_RENDER_OFF'
        )

        enabled = sum(1 for x in scene.view_layers if x.use)
        total = len(scene.view_layers)

        row = layout.row()
        row.alignment = 'CENTER'
        row.label(text=f"参与渲染：{enabled} / {total}")


# =========================================================
# Register
# =========================================================

classes = (
    VIEWLAYER_OT_enable_all,
    VIEWLAYER_OT_disable_all,
    VIEWLAYER_OT_invert,
    VIEWLAYER_OT_only_current,
    VIEWLAYER_PT_render_manager,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()