bl_info = {
    'name': 'Phong 断开选择',
    'author': 'Codex', 'version': (2, 0, 0), 'blender': (4, 1, 0),
    'location': 'Edit Mode > Sidebar > Phong',
    'description': 'Expand face selection through adjacent faces by angle',
    'category': 'Mesh',
}

import math
import bpy
import bmesh
from bpy.props import FloatProperty, BoolProperty, PointerProperty


def grow_region(bm, seeds, angle, use_sharp=False):
    bm.normal_update()
    found = {f for f in seeds if not f.hide}
    stack = list(found)
    while stack:
        face = stack.pop()
        for edge in face.edges:
            if edge.hide or not edge.is_manifold or not edge.is_contiguous:
                continue
            if use_sharp and not edge.smooth:
                continue
            if edge.calc_face_angle(math.pi) > angle + 1e-6:
                continue
            other = next(f for f in edge.link_faces if f != face)
            if other.hide or other in found:
                continue
            found.add(other)
            stack.append(other)
    return found


class PHONGSELECT_PG_settings(bpy.types.PropertyGroup):
    angle: FloatProperty(name='选择角度', subtype='ANGLE', default=math.radians(30),
                         min=0, max=math.pi,
                         description='相邻面夹角不超过此值时扩展选择')
    use_sharp: BoolProperty(name='遇到已有锐边停止', default=False,
                            description='将已标记的锐边作为选择边界；不修改锐边')


class MESH_OT_phong_angle_select(bpy.types.Operator):
    bl_idname = 'mesh.phong_angle_select'
    bl_label = 'Phong 断开选择'
    bl_description = '从已选面扩展，遇到超过角度的边停止；不修改着色'
    bl_options = {'REGISTER', 'UNDO'}
    angle: FloatProperty(name='选择角度', subtype='ANGLE', default=math.radians(30),
                         min=0, max=math.pi)
    use_sharp: BoolProperty(name='遇到已有锐边停止', default=False)

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH' and context.tool_settings.mesh_select_mode[2]

    def execute(self, context):
        jobs = []
        for obj in context.objects_in_mode_unique_data:
            if obj.type == 'MESH':
                bm = bmesh.from_edit_mesh(obj.data)
                seeds = {f for f in bm.faces if f.select and not f.hide}
                if seeds:
                    jobs.append((obj, bm, seeds))
        if not jobs:
            self.report({'WARNING'}, '请先选择一个或多个面作为起点')
            return {'CANCELLED'}
        count = 0
        for obj, bm, seeds in jobs:
            region = grow_region(bm, seeds, self.angle, self.use_sharp)
            for face in region:
                face.select_set(True)
            bm.select_flush_mode()
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
            count += len(region)
        self.report({'INFO'}, '已选择 %d 个面' % count)
        return {'FINISHED'}


class VIEW3D_PT_phong_angle_select(bpy.types.Panel):
    bl_label = 'Phong 断开选择'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Phong'

    def draw(self, context):
        layout = self.layout
        settings = context.scene.phong_angle_select_settings
        layout.prop(settings, 'angle')
        layout.prop(settings, 'use_sharp')
        layout.operator_context = 'EXEC_DEFAULT'
        op = layout.operator('mesh.phong_angle_select', icon='FACESEL')
        op.angle = settings.angle
        op.use_sharp = settings.use_sharp
        layout.label(text='编辑模式 → 面选择 → 先选起始面')
        layout.label(text='F9 调整角度；Ctrl+Z 撤销')


classes = (PHONGSELECT_PG_settings, MESH_OT_phong_angle_select,
           VIEW3D_PT_phong_angle_select)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.phong_angle_select_settings = PointerProperty(type=PHONGSELECT_PG_settings)


def unregister():
    del bpy.types.Scene.phong_angle_select_settings
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    register()
