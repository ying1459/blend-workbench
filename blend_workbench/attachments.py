# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared image picker, clipboard import and previews for all native UI surfaces."""
from pathlib import Path
import tempfile

import bpy
import bpy.utils.previews
from bpy.props import StringProperty, CollectionProperty
from bpy_extras.io_utils import ImportHelper

from . import vision
from .core import WorkbenchError

PREVIEWS = None
CACHE = None
EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.bmp'}


def icon(ident):
    global PREVIEWS, CACHE
    if PREVIEWS is None:
        PREVIEWS = bpy.utils.previews.new()
        CACHE = tempfile.TemporaryDirectory(prefix='bw-thumbs-')
    if ident not in PREVIEWS:
        im = vision.find_image(ident)
        if not im:return 0
        path = Path(CACHE.name) / (ident + '.png')
        path.write_bytes(bytes(im.packed_file.data))
        PREVIEWS.load(ident, str(path), 'IMAGE')
    return PREVIEWS[ident].icon_id


def close():
    global PREVIEWS, CACHE
    if PREVIEWS is not None:bpy.utils.previews.remove(PREVIEWS)
    PREVIEWS = None
    if CACHE:CACHE.cleanup()
    CACHE = None


def load(path, label=None):
    path = Path(path)
    if path.suffix.lower() not in EXTENSIONS:
        raise WorkbenchError('请选择 PNG、JPEG、WebP 或 BMP 图片。')
    if not path.is_file() or path.stat().st_size > 32*1024*1024:
        raise WorkbenchError('图片不存在或超过 32 MB。')
    if path.suffix.lower() in {'.png', '.jpg', '.jpeg'}:
        return vision.add_file(path, label=label)
    from .native_chat import image_reference
    im = bpy.data.images.load(str(path), check_existing=False)
    try:return image_reference(im, label or path.name)
    finally:bpy.data.images.remove(im)


def bind(operator, context):
    from . import composer, addon as a
    operator.origin = composer.origin(context)
    with composer.target(operator.origin) as ctx:
        operator.sid = a.current_session(ctx, create=True)['id']
    tree = getattr(context.space_data, 'edit_tree', None)
    if tree and tree.bl_idname == 'BWCanvasTree':operator.tree_name = tree.name


def receive(operator, context, paths):
    from . import composer, canvas, addon as a
    from .vision_ui import attach
    paths = [Path(p) for p in paths if Path(p).suffix.lower() in EXTENSIONS]
    if not paths:raise WorkbenchError('没有可添加的图片。')
    with composer.target(operator.origin) as ctx:
        rec = a.current_session(ctx, create=True)
        if rec['id'] != operator.sid:raise WorkbenchError('会话已经切换，请在目标会话重新添加。')
        if a.R.busy:raise WorkbenchError('请先停止当前任务，再调整参考图。')
        tree = bpy.data.node_groups.get(operator.tree_name) if operator.tree_name else None
        if operator.tree_name and (not tree or tree.bl_idname != 'BWCanvasTree'):
            raise WorkbenchError('原参考画布已关闭，请重新添加。')
        if tree is None and len(rec.get('images', [])) + len(paths) > 3:
            raise WorkbenchError('Agent 最多发送 3 张参考图，另留 1 张给自动视口截图；更多图片可放在参考画布。')
        # Validate all images before changing the sending list / canvas.
        items = [load(path) for path in paths]
        for item in items:
            icon(item['id'])
            if tree:canvas.add_image(tree, item)
            else:attach(ctx, item)
        if tree:canvas.redraw()
        else:ctx.window_manager.bw_state.share_images = True
        a.R.status = f'已加入 {len(items)} 张图片' + ('到参考画布；选中图片再加入对话。' if tree else '；发送时才上传。')
        return items


class BW_OT_add_images(bpy.types.Operator, ImportHelper):
    bl_idname = 'bw.add_images'; bl_label = '添加图片（可多选）'
    filename_ext = ''
    filepath: StringProperty(subtype='FILE_PATH',options={'SKIP_SAVE'})
    filter_glob: StringProperty(default='*.png;*.jpg;*.jpeg;*.webp;*.bmp', options={'HIDDEN'})
    directory: StringProperty(subtype='DIR_PATH', options={'SKIP_SAVE'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'SKIP_SAVE'})
    tree_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        try:bind(self, context)
        except Exception as exc:self.report({'ERROR'}, str(exc));return {'CANCELLED'}
        if self.files or self.filepath:return self.execute(context)
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            if not hasattr(self, 'origin'):bind(self, context)
            paths = [str(Path(self.directory)/f.name) for f in self.files] if self.files else [self.filepath]
            receive(self, context, paths)
        except Exception as exc:self.report({'ERROR'}, str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_paste_image(bpy.types.Operator):
    bl_idname = 'bw.paste_image'; bl_label = '粘贴图片'; bl_description = '读取剪贴板中的截图、图片或本地图片文件'
    tree_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    def execute(self, context):
        from . import clipboard_image
        try:
            bind(self, context)
            ext, data = clipboard_image.read()
            if ext == 'files':receive(self, context, data)
            else:
                with tempfile.TemporaryDirectory(prefix='bw-paste-') as folder:
                    path = Path(folder)/('剪贴板图片'+ext);path.write_bytes(data)
                    receive(self, context, [path])
        except Exception as exc:self.report({'ERROR'}, str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_preview_image(bpy.types.Operator):
    bl_idname = 'bw.preview_image'; bl_label = '图片预览'; bl_options = {'INTERNAL'}
    ident: StringProperty()
    def invoke(self, context, event):
        if not vision.find_image(self.ident):return {'CANCELLED'}
        icon(self.ident)
        return context.window_manager.invoke_popup(self, width=500)
    def draw(self, context):
        im = vision.find_image(self.ident)
        if im:
            self.layout.template_icon(icon_value=icon(self.ident), scale=22)
            self.layout.label(text=f'{im.size[0]} × {im.size[1]}  ·  原比例预览')
    def execute(self, context):return {'FINISHED'}


CLASSES = (BW_OT_add_images, BW_OT_paste_image, BW_OT_preview_image)
