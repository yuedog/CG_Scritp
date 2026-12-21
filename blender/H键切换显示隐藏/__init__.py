bl_info = {
    "name": "H键切换显示隐藏",
    "author": "Yuedog",
    "version": (1, 0, 0),
    "blender": (4, 0, 0),
    "location": "3D View",
    "description": "H隐藏选中物体，再按H恢复上一次隐藏的物体",
    "category": "3D View",
}

import bpy
import json


# 用于保存注册的快捷键
addon_keymaps = []

# 场景自定义属性名称
HISTORY_KEY = "H切换_最后隐藏物体"


class VIEW3D_OT_h_toggle_hide(bpy.types.Operator):
    """H隐藏选中物体；无选中时恢复上一次隐藏物体"""
    bl_idname = "view3d.h_toggle_hide"
    bl_label = "H切换显示隐藏"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):

        # 只允许物体模式
        if context.mode != 'OBJECT':
            return {'PASS_THROUGH'}

        scene = context.scene

        # 当前选中的物体
        selected = list(context.selected_objects)

        # --------------------------------------------------
        # 有选中物体：隐藏
        # --------------------------------------------------

        if selected:

            names = [obj.name for obj in selected]

            # 保存物体名称
            scene[HISTORY_KEY] = json.dumps(
                names,
                ensure_ascii=False
            )

            # 隐藏
            for obj in selected:
                obj.hide_set(True)

            return {'FINISHED'}

        # --------------------------------------------------
        # 没有选中物体：恢复上一次隐藏
        # --------------------------------------------------

        if HISTORY_KEY not in scene:
            return {'CANCELLED'}

        try:
            names = json.loads(scene[HISTORY_KEY])
        except Exception:
            return {'CANCELLED'}

        restored_objects = []

        for name in names:

            obj = bpy.data.objects.get(name)

            if obj is None:
                continue

            # 必须存在于当前 View Layer
            if obj.name not in context.view_layer.objects:
                continue

            obj.hide_set(False)

            restored_objects.append(obj)

        if not restored_objects:
            return {'CANCELLED'}

        # 清除当前选择
        for obj in context.view_layer.objects:
            if not obj.hide_get():
                obj.select_set(False)

        # 重新选中恢复的物体
        for obj in restored_objects:
            obj.select_set(True)

        # 最后一个作为活动物体
        context.view_layer.objects.active = restored_objects[-1]

        return {'FINISHED'}


def register():

    bpy.utils.register_class(VIEW3D_OT_h_toggle_hide)

    wm = bpy.context.window_manager

    if wm.keyconfigs.addon:

        km = wm.keyconfigs.addon.keymaps.new(
            name='Object Mode',
            space_type='EMPTY'
        )

        kmi = km.keymap_items.new(
            VIEW3D_OT_h_toggle_hide.bl_idname,
            type='H',
            value='PRESS',
        )

        addon_keymaps.append((km, kmi))


def unregister():

    wm = bpy.context.window_manager

    for km, kmi in addon_keymaps:
        km.keymap_items.remove(kmi)

    addon_keymaps.clear()

    bpy.utils.unregister_class(VIEW3D_OT_h_toggle_hide)


if __name__ == "__main__":
    register()