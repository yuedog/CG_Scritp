bl_info = {
    "name": "集合便捷开关",
    "author": "Yuedog",
    "version": (1, 5, 0),
    "blender": (4, 3, 0),
    "location": "Outliner > 集合右键菜单",
    "description": "快速管理集合在不同视图层中的启用和禁用状态",
    "category": "Outliner",
}

import bpy

from bpy.props import (
    StringProperty,
    BoolProperty,
    CollectionProperty,
)


# =========================================================
# 工具函数
# =========================================================

def get_selected_collections(context):
    """
    获取 Outliner 当前选中的 Collection。
    使用 selected_ids，因此被 Exclude 的集合也可以正常操作。
    """

    if context.area is None:
        return []

    if context.area.type != 'OUTLINER':
        return []

    try:
        selected_ids = context.selected_ids
    except Exception:
        return []

    return [
        item
        for item in selected_ids
        if isinstance(item, bpy.types.Collection)
    ]


def find_layer_collection(
        layer_collection,
        target_collection
):
    """
    在指定 View Layer 中递归查找
    Collection 对应的 LayerCollection。
    """

    if layer_collection.collection == target_collection:
        return layer_collection

    for child in layer_collection.children:

        result = find_layer_collection(
            child,
            target_collection
        )

        if result is not None:
            return result

    return None


def get_layer_collection(
        view_layer,
        collection
):
    return find_layer_collection(
        view_layer.layer_collection,
        collection
    )


def collection_enabled(
        view_layer,
        collection
):
    """
    获取集合自身在指定 View Layer 中的 Exclude 状态。
    """

    layer_collection = get_layer_collection(
        view_layer,
        collection
    )

    if layer_collection is None:
        return False

    return not layer_collection.exclude


def set_collection_enabled(
        view_layer,
        collection,
        enabled
):
    """
    只修改目标集合自身。
    不影响父级、子级、兄弟集合。
    """

    layer_collection = get_layer_collection(
        view_layer,
        collection
    )

    if layer_collection is None:
        return False

    layer_collection.exclude = not enabled

    return True


def redraw_outliners(context):
    """
    刷新当前窗口中的 Outliner。
    """

    window = context.window

    if window is None:
        return

    screen = window.screen

    if screen is None:
        return

    for area in screen.areas:

        if area.type == 'OUTLINER':
            area.tag_redraw()


# =========================================================
# View Layer 状态数据
# =========================================================

class COLLECTION_PG_view_layer_state(
        bpy.types.PropertyGroup
):

    view_layer_name: StringProperty(
        name="视图层"
    )

    enabled: BoolProperty(
        name="启用",
        default=True
    )


# =========================================================
# 快速操作：
# 仅当前视图层
# =========================================================

class OUTLINER_OT_vl_only_current(
        bpy.types.Operator
):

    bl_idname = "outliner.vl_only_current"
    bl_label = "仅当前视图层启用"

    def execute(self, context):

        wm = context.window_manager
        current_name = context.view_layer.name

        for item in wm.collection_switch_states:

            item.enabled = (
                item.view_layer_name == current_name
            )

        return {'FINISHED'}


# =========================================================
# 快速操作：
# 全部启用
# =========================================================

class OUTLINER_OT_vl_enable_all(
        bpy.types.Operator
):

    bl_idname = "outliner.vl_enable_all"
    bl_label = "全部启用"

    def execute(self, context):

        states = (
            context.window_manager
            .collection_switch_states
        )

        for item in states:
            item.enabled = True

        return {'FINISHED'}


# =========================================================
# 快速操作：
# 全部禁用
# =========================================================

class OUTLINER_OT_vl_disable_all(
        bpy.types.Operator
):

    bl_idname = "outliner.vl_disable_all"
    bl_label = "全部禁用"

    def execute(self, context):

        states = (
            context.window_manager
            .collection_switch_states
        )

        for item in states:
            item.enabled = False

        return {'FINISHED'}


# =========================================================
# 主弹窗
# =========================================================

class OUTLINER_OT_collection_quick_switch(
        bpy.types.Operator
):

    bl_idname = (
        "outliner.collection_quick_switch"
    )

    bl_label = "集合便捷开关"

    bl_description = (
        "设置所选集合在哪些视图层中启用"
    )

    bl_options = {
        'REGISTER',
        'UNDO',
    }

    collection_names: StringProperty(
        default=""
    )

    @classmethod
    def poll(cls, context):

        return bool(
            get_selected_collections(context)
        )

    # -----------------------------------------------------
    # 打开
    # -----------------------------------------------------

    def invoke(self, context, event):

        collections = get_selected_collections(
            context
        )

        if not collections:
            return {'CANCELLED'}

        # 保存集合名称
        self.collection_names = "\n".join(
            collection.name
            for collection in collections
        )

        wm = context.window_manager

        states = wm.collection_switch_states

        states.clear()

        # -------------------------------------------------
        # 读取当前 View Layer 状态
        # -------------------------------------------------

        for view_layer in context.scene.view_layers:

            item = states.add()

            item.view_layer_name = (
                view_layer.name
            )

            collection_states = [

                collection_enabled(
                    view_layer,
                    collection
                )

                for collection in collections
            ]

            # 多选 Collection 时：
            # 如果全部启用，则打勾。
            #
            # 如果部分启用、部分禁用，
            # 当前先按未勾选处理。
            item.enabled = all(
                collection_states
            )

        return context.window_manager.invoke_props_dialog(
            self,
            width=380
        )

    # -----------------------------------------------------
    # UI
    # -----------------------------------------------------

    def draw(self, context):

        layout = self.layout

        wm = context.window_manager

        states = wm.collection_switch_states

        names = [
            name
            for name in self.collection_names.split("\n")
            if name
        ]

        # =================================================
        # 集合名称
        # =================================================

        row = layout.row()

        if len(names) == 1:

            row.label(
                text=names[0],
                icon='OUTLINER_COLLECTION'
            )

        else:

            row.label(
                text=f"已选择 {len(names)} 个集合",
                icon='OUTLINER_COLLECTION'
            )

        layout.separator()

        # =================================================
        # 快速操作
        # =================================================

        layout.label(
            text="快速操作"
        )

        # -------------------------------------------------
        # 仅当前层
        # -------------------------------------------------

        row = layout.row()

        row.scale_y = 1.25

        row.operator(
            "outliner.vl_only_current",
            text="仅在当前视图层启用",
            icon='RENDERLAYERS'
        )

        # -------------------------------------------------
        # 全开 / 全关
        # -------------------------------------------------

        row = layout.row(
            align=True
        )

        row.scale_y = 1.15

        row.operator(
            "outliner.vl_enable_all",
            text="全部启用",
            icon='CHECKBOX_HLT'
        )

        row.operator(
            "outliner.vl_disable_all",
            text="全部禁用",
            icon='CHECKBOX_DEHLT'
        )

        layout.separator()

        # =================================================
        # View Layer 列表
        # =================================================

        layout.label(
            text="选择启用的视图层"
        )

        box = layout.box()

        current_view_layer = (
            context.view_layer.name
        )

        for item in states:

            row = box.row()

            # 当前 View Layer 加图标提示
            if (
                item.view_layer_name
                == current_view_layer
            ):

                row.prop(
                    item,
                    "enabled",
                    text=item.view_layer_name,
                    icon='RENDERLAYERS'
                )

            else:

                row.prop(
                    item,
                    "enabled",
                    text=item.view_layer_name
                )

    # -----------------------------------------------------
    # 确定
    # -----------------------------------------------------

    def execute(self, context):

        names = [
            name
            for name in self.collection_names.split("\n")
            if name
        ]

        collections = []

        for name in names:

            collection = (
                bpy.data.collections.get(name)
            )

            if collection is not None:
                collections.append(collection)

        if not collections:
            return {'CANCELLED'}

        states = (
            context.window_manager
            .collection_switch_states
        )

        # =================================================
        # 一次性应用所有状态
        # =================================================

        for item in states:

            view_layer = (
                context.scene.view_layers.get(
                    item.view_layer_name
                )
            )

            if view_layer is None:
                continue

            for collection in collections:

                set_collection_enabled(
                    view_layer,
                    collection,
                    item.enabled
                )

        redraw_outliners(context)

        return {'FINISHED'}


# =========================================================
# Outliner 右键菜单
# =========================================================

def draw_collection_context_menu(
        self,
        context
):

    collections = get_selected_collections(
        context
    )

    if not collections:
        return

    layout = self.layout

    layout.separator()

    row = layout.row()

    row.operator_context = (
        'INVOKE_DEFAULT'
    )

    row.operator(
        "outliner.collection_quick_switch",
        text="集合便捷开关...",
        icon='PREFERENCES'
    )


# =========================================================
# 注册
# =========================================================

classes = (

    COLLECTION_PG_view_layer_state,

    OUTLINER_OT_vl_only_current,

    OUTLINER_OT_vl_enable_all,

    OUTLINER_OT_vl_disable_all,

    OUTLINER_OT_collection_quick_switch,
)


def register():

    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.WindowManager.collection_switch_states = (
        CollectionProperty(
            type=COLLECTION_PG_view_layer_state
        )
    )

    bpy.types.OUTLINER_MT_collection.append(
        draw_collection_context_menu
    )


def unregister():

    try:

        bpy.types.OUTLINER_MT_collection.remove(
            draw_collection_context_menu
        )

    except Exception:
        pass

    if hasattr(
        bpy.types.WindowManager,
        "collection_switch_states"
    ):

        del (
            bpy.types.WindowManager
            .collection_switch_states
        )

    for cls in reversed(classes):

        try:
            bpy.utils.unregister_class(cls)

        except Exception:
            pass


if __name__ == "__main__":
    register()