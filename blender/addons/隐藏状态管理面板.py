# SPDX-License-Identifier: GPL-3.0-or-later
"""Install this file as a legacy add-on in Blender 4.x / 5.x."""
bl_info = {
    'name': 'H隐藏物体管理', 'author': 'Codex', 'version': (1, 5, 2),
    'blender': (4, 0, 0), 'location': '3D视图 > N面板 > H隐藏',
    'description': '管理当前视图层的H隐藏物体，支持撤销', 'category': 'Object',
}
import bpy
from bpy.props import StringProperty, BoolProperty, EnumProperty, CollectionProperty, PointerProperty


def hidden(context):
    layer = context.view_layer
    return sorted([o for o in layer.objects if o.hide_get(view_layer=layer)],
                  key=lambda o: o.name_full.casefold())


def filtered(context):
    wm = context.window_manager
    layer = context.view_layer
    return sorted([o for o in layer.objects if
                   (wm.hhm_filter_h and o.hide_get(view_layer=layer)) or
                   (wm.hhm_filter_view and o.hide_viewport) or
                   (wm.hhm_filter_render and o.hide_render)],
                  key=lambda o: o.name_full.casefold())


class HHM_OT_hide_three(bpy.types.Operator):
    bl_idname = 'hhm.hide_three'
    bl_label = '三个状态全部隐藏'
    bl_description = '将3D视图选中物体的H隐藏、视图禁用和渲染禁用全部开启；Ctrl+Z撤销'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(context.selected_objects)

    def execute(self, context):
        targets = list(context.selected_objects)
        done = skipped = 0
        attempted = False
        for obj in targets:
            if not writable(obj):
                skipped += 1
                continue
            try:
                attempted = True
                obj.hide_set(True, view_layer=context.view_layer)
                obj.hide_render = True
                obj.hide_viewport = True
                done += 1
            except (RuntimeError, TypeError, ReferenceError):
                skipped += 1
        redraw(context)
        self.report({'WARNING'} if skipped else {'INFO'},
                    f'三状态隐藏：{done} 个；跳过或未完成：{skipped} 个')
        return {'FINISHED'} if attempted else {'CANCELLED'}


def redraw(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {'VIEW_3D', 'OUTLINER'}:
                area.tag_redraw()


def writable(obj):
    return (obj.is_editable and not obj.is_property_readonly('hide_viewport')
            and not obj.is_property_readonly('hide_render'))


def selection_updated(self, context):
    if self.obj is not None:
        context.window_manager.hhm_anchor = self.obj
    redraw(context)


class HHM_Selection(bpy.types.PropertyGroup):
    obj: PointerProperty(type=bpy.types.Object)
    selected: BoolProperty(name='勾选', default=False, update=selection_updated)


def selection_entry(context, obj):
    return next((item for item in context.window_manager.hhm_selection if item.obj == obj), None)


def checked(context, obj):
    item = selection_entry(context, obj)
    return bool(item and item.selected)


def sync_selection(context):
    entries = context.window_manager.hhm_selection
    existing = {item.obj for item in entries if item.obj is not None}
    for obj in context.view_layer.objects:
        if obj not in existing:
            entries.add().obj = obj
    for i in reversed(range(len(entries))):
        if entries[i].obj is None:
            entries.remove(i)


def selection_timer():
    if not hasattr(bpy.types.WindowManager, 'hhm_selection'):
        return None
    context = bpy.context
    if getattr(context, 'view_layer', None) is not None:
        sync_selection(context)
        redraw(context)
    return 0.5


def set_checked(context, obj, value):
    item = selection_entry(context, obj)
    if item is None:
        item = context.window_manager.hhm_selection.add()
        item.obj = obj
    item.selected = value


def select_range(context, obj):
    targets = filtered(context)
    if obj not in targets:
        return
    anchor = context.window_manager.hhm_anchor
    start = targets.index(anchor) if anchor in targets else targets.index(obj)
    end = targets.index(obj)
    for item in targets[min(start, end):max(start, end) + 1]:
        set_checked(context, item, True)
    context.window_manager.hhm_anchor = anchor if anchor in targets else obj


class HHM_OT_row_select(bpy.types.Operator):
    bl_idname = 'hhm.row_select'
    bl_label = '选择列表物体'
    bl_description = '点击名称切换勾选；Shift点击名称，选中与上次点击之间的整段'
    object_name: StringProperty(options={'HIDDEN'})
    extend_range: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        self.extend_range = event.shift
        return self.execute(context)

    def execute(self, context):
        obj = next((o for o in filtered(context) if o.name_full == self.object_name), None)
        if obj is None:
            return {'CANCELLED'}
        if self.extend_range:
            select_range(context, obj)
        else:
            set_checked(context, obj, not checked(context, obj))
            context.window_manager.hhm_anchor = obj
        redraw(context)
        return {'FINISHED'}


class HHM_OT_select(bpy.types.Operator):
    bl_idname = 'hhm.select'
    bl_label = '勾选物体'
    bl_description = '仅勾选本面板中的物体，不改变物体隐藏状态'
    object_name: StringProperty(options={'HIDDEN'})
    mode: EnumProperty(items=[('TOGGLE', '勾选', ''), ('ALL', '全选', ''),
                             ('NONE', '取消全选', ''), ('INVERT', '反选', '')])

    def execute(self, context):
        targets = filtered(context)
        if self.mode == 'TOGGLE':
            targets = [o for o in targets if o.name_full == self.object_name]
        for obj in targets:
            want = self.mode == 'ALL' or (self.mode in {'TOGGLE', 'INVERT'} and not checked(context, obj))
            set_checked(context, obj, want)
        context.window_manager.hhm_anchor = None
        redraw(context)
        return {'FINISHED'}


class HHM_OT_locate(bpy.types.Operator):
    bl_idname = 'hhm.locate'
    bl_label = '在大纲中定位'
    bl_description = '展开大纲并定位此物体，不解除H隐藏；会清空大纲搜索条件'
    object_name: StringProperty(options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        obj = next((o for o in context.view_layer.objects
                    if o.name_full == self.object_name), None)
        if obj is None:
            self.report({'WARNING'}, '物体已不在当前视图层')
            return {'CANCELLED'}
        area = next((a for a in context.screen.areas if a.type == 'OUTLINER'), None)
        if area is None:
            self.report({'WARNING'}, '当前工作区没有大纲视图，请先打开一个大纲视图')
            return {'CANCELLED'}
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is None:
            return {'CANCELLED'}
        space = area.spaces.active
        space.display_mode = 'VIEW_LAYER'
        space.filter_text = ''
        space.filter_state = 'ALL'
        space.use_filter_object = True
        for prop in ('use_filter_object_mesh', 'use_filter_object_armature',
                     'use_filter_object_light', 'use_filter_object_camera',
                     'use_filter_object_empty', 'use_filter_object_others'):
            if hasattr(space, prop):
                setattr(space, prop, True)
        context.view_layer.objects.active = obj
        with context.temp_override(area=area, region=region):
            result = bpy.ops.outliner.show_active()
        redraw(context)
        if result != {'FINISHED'}:
            if bpy.app.background:
                self.report({'WARNING'}, '后台模式没有可定位的大纲显示树')
                return {'CANCELLED'}
            # Filters may rebuild the tree only on the next UI redraw.
            window = context.window
            layer = context.view_layer
            attempts = [0]
            def retry():
                try:
                    if window.view_layer != layer or layer.objects.active != obj:
                        return None
                    with bpy.context.temp_override(window=window, area=area, region=region):
                        outcome = bpy.ops.outliner.show_active()
                    attempts[0] += 1
                    return 0.1 if outcome != {'FINISHED'} and attempts[0] < 3 else None
                except (ReferenceError, RuntimeError):
                    return None
            bpy.app.timers.register(retry, first_interval=0.1)
        return {'FINISHED'}


class HHM_OT_refresh(bpy.types.Operator):
    bl_idname = 'hhm.refresh'
    bl_label = '刷新列表'
    bl_description = '重新扫描当前视图层，列表也会随面板重绘自动更新'

    def execute(self, context):
        redraw(context)
        return {'FINISHED'}


class HHM_OT_apply(bpy.types.Operator):
    bl_idname = 'hhm.apply'
    bl_label = '处理H隐藏物体'
    bl_options = {'REGISTER', 'UNDO'}
    object_name: StringProperty(name='对象名称', options={'HIDDEN'})
    selected_only: BoolProperty(name='仅处理勾选物体', default=False)
    all_hidden: BoolProperty(name='处理全部H隐藏物体', default=False)
    action: EnumProperty(name='操作', items=[
        ('RESTORE', '恢复H隐藏', '清除H标记，不改变其他隐藏开关'),
        ('DISABLE', '三个状态全部隐藏', '开启H隐藏，同时禁用视图与渲染'),
        ('SHOW_ALL', '恢复三状态', '清除H隐藏、视图禁用和渲染禁用'),
        ('TOGGLE_H', '切换H隐藏', '仅切换H隐藏'),
        ('TOGGLE_VIEW', '切换视图禁用', '仅切换视图禁用'),
        ('TOGGLE_RENDER', '切换渲染禁用', '仅切换渲染禁用'),
    ])

    @classmethod
    def description(cls, context, properties):
        tips = {'SHOW_ALL': '恢复三个隐藏开关；Ctrl+Z撤销',
                'TOGGLE_H': '仅切换H隐藏；Ctrl+Z撤销',
                'TOGGLE_VIEW': '仅切换视图禁用；Ctrl+Z撤销',
                'TOGGLE_RENDER': '仅切换渲染禁用；Ctrl+Z撤销'}
        if properties.action in tips:
            return tips[properties.action]
        if properties.action == 'DISABLE':
            return '开启H隐藏，同时禁用视图与渲染；Ctrl+Z撤销'
        return '清除H隐藏标记；不修改显示器或渲染开关；Ctrl+Z撤销'

    @classmethod
    def poll(cls, context):
        return context.view_layer is not None and context.mode == 'OBJECT'

    def execute(self, context):
        layer = context.view_layer
        targets = filtered(context)  # Snapshot before changing visibility.
        if self.selected_only:
            targets = [o for o in targets if checked(context, o)]
        elif not self.all_hidden:
            targets = [o for o in targets if o.name_full == self.object_name]
        if not targets:
            self.report({'WARNING'}, '当前筛选中没有可处理的物体')
            return {'CANCELLED'}
        done = skipped = 0
        attempted = False
        for obj in targets:
            if self.action not in {'RESTORE', 'TOGGLE_H'} and not writable(obj):
                skipped += 1
                continue
            try:
                attempted = True
                if self.action == 'TOGGLE_H':
                    obj.hide_set(not obj.hide_get(view_layer=layer), view_layer=layer)
                elif self.action == 'TOGGLE_VIEW':
                    obj.hide_viewport = not obj.hide_viewport
                elif self.action == 'TOGGLE_RENDER':
                    obj.hide_render = not obj.hide_render
                else:
                    obj.hide_set(self.action == 'DISABLE', view_layer=layer)
                    if self.action in {'DISABLE', 'SHOW_ALL'}:
                        obj.hide_render = self.action == 'DISABLE'
                        obj.hide_viewport = self.action == 'DISABLE'
                done += 1
            except (RuntimeError, TypeError, ReferenceError) as exc:
                skipped += 1
                print('[H隐藏物体管理] 操作未完成:', exc)
        redraw(context)
        label = dict(RESTORE='恢复H隐藏', DISABLE='三个状态全部隐藏', SHOW_ALL='恢复三状态', TOGGLE_H='切换H隐藏', TOGGLE_VIEW='切换视图禁用', TOGGLE_RENDER='切换渲染禁用')[self.action]
        message = f'{label}：{done} 个'
        if skipped:
            message += f'；跳过或未完成 {skipped} 个（只读或不可修改）'
        self.report({'WARNING'} if skipped else {'INFO'}, message)
        # Keep an undo step even when an exception follows a partial write.
        return {'FINISHED'} if attempted else {'CANCELLED'}


def button(layout, text, action, obj=None, icon=None, selected_only=False):
    if icon is None:
        icon = 'HIDE_OFF' if action == 'RESTORE' else 'RESTRICT_RENDER_ON'
    op = layout.operator('hhm.apply', text=text, icon=icon, emboss=bool(text))
    op.action = action
    op.selected_only = selected_only
    op.all_hidden = obj is None
    if obj is not None:
        op.object_name = obj.name_full


class HHM_PT_panel(bpy.types.Panel):
    bl_label = 'H隐藏物体管理 1.5.2'
    bl_idname = 'HHM_PT_panel'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'H隐藏'

    def draw(self, context):
        layout = self.layout
        targets = filtered(context)
        layout.label(text=f'视图层：{context.view_layer.name}')
        layout.operator('hhm.hide_three', text='Ctrl+H · 三状态隐藏', icon='HIDE_ON')
        filters = layout.row(align=True)
        wm = context.window_manager
        filters.prop(wm, 'hhm_filter_h', text='H隐藏', icon='HIDE_ON', toggle=True)
        filters.prop(wm, 'hhm_filter_view', text='视图', icon='RESTRICT_VIEW_ON', toggle=True)
        filters.prop(wm, 'hhm_filter_render', text='渲染', icon='RESTRICT_RENDER_ON', toggle=True)
        row = layout.row(align=True)
        count = sum(checked(context, o) for o in targets)
        row.label(text=f'筛选：{len(targets)}  勾选：{count}', icon='HIDE_ON')
        row.operator('hhm.refresh', text='', icon='FILE_REFRESH')
        if context.mode != 'OBJECT':
            layout.label(text='请切换到物体模式进行操作', icon='INFO')
        controls = layout.column()
        controls.enabled = context.mode == 'OBJECT'
        selection = controls.row(align=True)
        for mode, label in [('ALL', '全选'), ('NONE', '取消'), ('INVERT', '反选')]:
            op = selection.operator('hhm.select', text=label)
            op.mode = mode
        chosen = controls.row(align=True)
        chosen.enabled = count > 0
        button(chosen, '勾选禁用', 'DISABLE', selected_only=True)
        button(chosen, '勾选恢复全部', 'SHOW_ALL', selected_only=True)
        batch = controls.row(align=True)
        batch.enabled = bool(targets)
        button(batch, '列表全部禁用', 'DISABLE')
        button(batch, '列表全部恢复', 'SHOW_ALL')
        if not targets:
            layout.label(text='没有符合筛选的物体', icon='CHECKMARK')
        listing = controls.column(align=True)
        for obj in targets:
            row = listing.row(align=True)
            # Native RNA checkbox supports Blender's built-in click-drag painting.
            item = selection_entry(context, obj)
            if item is not None:
                row.prop(item, 'selected', text='')
            else:
                row.label(text='', icon='CHECKBOX_DEHLT')
            row.operator_context = 'INVOKE_DEFAULT'
            op = row.operator('hhm.row_select', text=obj.name_full, icon='OBJECT_DATA',
                              emboss=False, depress=checked(context, obj))
            op.object_name = obj.name_full
            op = row.operator('hhm.locate', text='', icon='VIEWZOOM', emboss=False)
            op.object_name = obj.name_full
            button(row, '', 'TOGGLE_H', obj, icon='HIDE_ON' if obj.hide_get(view_layer=context.view_layer) else 'HIDE_OFF')
            sub = row.row(align=True)
            sub.enabled = writable(obj)
            button(sub, '', 'TOGGLE_VIEW', obj,
                   icon='RESTRICT_VIEW_ON' if obj.hide_viewport else 'RESTRICT_VIEW_OFF')
            button(sub, '', 'TOGGLE_RENDER', obj,
                   icon='RESTRICT_RENDER_ON' if obj.hide_render else 'RESTRICT_RENDER_OFF')



CLASSES = (HHM_Selection, HHM_OT_row_select, HHM_OT_select, HHM_OT_locate, HHM_OT_refresh, HHM_OT_hide_three, HHM_OT_apply, HHM_PT_panel)


KEYMAPS = []

def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.hhm_selection = CollectionProperty(type=HHM_Selection)
    bpy.types.WindowManager.hhm_anchor = PointerProperty(type=bpy.types.Object)
    for prop, label in [('hhm_filter_h', 'H隐藏'), ('hhm_filter_view', '视图禁用'), ('hhm_filter_render', '渲染禁用')]:
        setattr(bpy.types.WindowManager, prop, BoolProperty(
            name=label, default=True, description='显示此状态的物体；多个筛选按任意匹配合并',
            update=lambda self, context: redraw(context)))
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        km = kc.keymaps.new(name='Object Mode', space_type='EMPTY')
        kmi = km.keymap_items.new('hhm.hide_three', type='H', value='PRESS', ctrl=True)
        KEYMAPS.append((km, kmi))
    # Add-on registration runs under RestrictBlend: no scene/view_layer access here.
    bpy.app.timers.register(selection_timer, first_interval=0.5, persistent=True)


def unregister():
    for km, kmi in KEYMAPS:
        km.keymap_items.remove(kmi)
    KEYMAPS.clear()
    for prop in ('hhm_filter_h', 'hhm_filter_view', 'hhm_filter_render'):
        delattr(bpy.types.WindowManager, prop)
    if bpy.app.timers.is_registered(selection_timer):
        bpy.app.timers.unregister(selection_timer)
    del bpy.types.WindowManager.hhm_anchor
    del bpy.types.WindowManager.hhm_selection
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    register()
