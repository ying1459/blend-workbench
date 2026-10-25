# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared draft/send actions; Windows writes directly into the chat island."""
from contextlib import contextmanager
import bpy
from bpy.props import StringProperty
from .core import WorkbenchError

LOADING = False


def app():
    from . import addon
    return addon


def origin(context):
    from . import native_chat, canvas
    view = native_chat.view_for(context)
    if view:return {key:view[key] for key in ('source_window', 'source_area')}
    if context.area and context.area.as_pointer() in canvas.VIEWS:
        return dict(canvas.VIEWS[context.area.as_pointer()])
    window = context.window
    area = context.area if context.area and context.area.type == 'VIEW_3D' else next((ar for ar in window.screen.areas if ar.type == 'VIEW_3D'), None) if window else None
    if not area:raise WorkbenchError('请在同一 Blender 窗口保留一个建模视口。')
    return {'source_window':window.as_pointer(), 'source_area':area.as_pointer()}


@contextmanager
def target(view):
    from .native_chat import target as source_target
    with source_target(view) as context:yield context


def changed(self, context):
    if LOADING or not self.session_id:return
    from .native_chat import draft_for
    rec = app().R.store.sessions.get(self.session_id)
    if rec:
        draft = draft_for(rec)
        if draft.as_string() != self.text:
            draft.clear();draft.write(self.text)


class BWComposerState(bpy.types.PropertyGroup):
    text: StringProperty(name='消息', options={'TEXTEDIT_UPDATE'}, update=changed)
    session_id: StringProperty(options={'HIDDEN'})
    source_window: StringProperty(options={'HIDDEN'})
    source_area: StringProperty(options={'HIDDEN'})


def load(context):
    global LOADING
    from .native_chat import draft_for
    view = origin(context)
    with target(view) as ctx:rec = app().current_session(ctx, create=True)
    state = context.window_manager.bw_composer
    LOADING = True
    try:
        state.session_id = rec['id']
        state.source_window = str(view['source_window']);state.source_area = str(view['source_area'])
        state.text = draft_for(rec).as_string()
    finally:LOADING = False
    return view


def send(context, prompt=None):
    from . import agent, native_chat, inline_input
    inline_input.flush()
    view = origin(context)
    with target(view) as ctx:
        a = app();rec = a.current_session(ctx, create=True)
        draft = native_chat.draft_for(rec)
        message = (draft.as_string() if prompt is None else prompt).strip()
        if not message:raise WorkbenchError('写下要创建的模型或修改要求，再点发送。')
        if a.R.agent:agent.interject(message)
        else:agent.start(ctx, message)
        draft.clear()
        state = ctx.window_manager.bw_composer
        if state.session_id == rec['id']:state.text = ''
        inline_input.flush()
        return rec


class BW_OT_compose(bpy.types.Operator):
    bl_idname = 'bw.compose'; bl_label = '聊天输入'; bl_description = '在 Blender 内输入需求，发送后直接建模'
    def invoke(self, context, event):
        from . import floating, inline_input
        try:
            view=load(context)
            self.key=(view['source_window'],view['source_area'])
            if inline_input.api() is not None:
                with target(view) as ctx:
                    if self.key not in floating.PANELS:bpy.ops.bw.floating()
                    panel=floating.PANELS[self.key]
                    if inline_input.focus(ctx,panel):return {'FINISHED'}
                def start_input():
                    try:
                        with target(view) as ctx:
                            panel=floating.PANELS.get(self.key)
                            if panel:inline_input.focus(ctx,panel)
                    except Exception as exc:app().R.status=str(exc)
                bpy.app.timers.register(start_input,first_interval=.15)
                return {'FINISHED'}
            panel=floating.PANELS.get(self.key)
            if panel:panel['editing']=True
            return context.window_manager.invoke_popup(self,width=640)
        except Exception as exc:self.report({'ERROR'}, str(exc));return {'CANCELLED'}
    def draw(self,context):BW_PT_composer.draw(self,context)
    def finish(self):
        from . import floating
        panel=floating.PANELS.get(getattr(self,'key',None))
        if panel:panel['editing']=False
    def cancel(self,context):self.finish()
    def execute(self,context):self.finish();return {'FINISHED'}


class BW_OT_composer_action(bpy.types.Operator):
    bl_idname = 'bw.composer_action'; bl_label = 'Agent 操作'
    action: StringProperty(); ident: StringProperty()
    def execute(self, context):
        from . import vision, vision_ui, native_chat
        try:
            if self.action == 'SEND':send(context);return {'FINISHED'}
            view = origin(context)
            with target(view) as ctx:
                a = app();rec = a.current_session(ctx, create=True)
                if self.action == 'STOP':bpy.ops.bw.cancel();return {'FINISHED'}
                if self.action == 'UNDO':bpy.ops.bw.agent_undo('INVOKE_DEFAULT');return {'FINISHED'}
                if self.action == 'HISTORY':native_chat.open_chat(ctx);return {'FINISHED'}
                if self.action == 'CANVAS':bpy.ops.bw.canvas_open();return {'FINISHED'}
                if a.R.busy:raise WorkbenchError('任务进行中；可追加文字要求，调整参考图前请先停止。')
                if self.action == 'SKETCH':bpy.ops.bw.viewport_sketch('INVOKE_DEFAULT')
                elif self.action == 'CAPTURE':
                    vision_ui.attach(ctx, vision.capture(ctx));ctx.window_manager.bw_state.share_images=True
                elif self.action == 'NEW':bpy.ops.bw.session(action='NEW');load(ctx)
                elif self.action == 'REMOVE':
                    rec['images']=[im for im in rec.get('images',[]) if im['id'] != self.ident];a.persist_store()
                else:raise WorkbenchError('未知聊天操作。')
        except Exception as exc:self.report({'ERROR'}, str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_PT_composer(bpy.types.Panel):
    bl_idname = 'BW_PT_composer'; bl_label = 'WORKBENCH · Agent'
    bl_space_type = 'VIEW_3D'; bl_region_type = 'WINDOW'
    bl_ui_units_x = 34
    def draw(self, context):
        from . import attachments, native_chat
        layout = self.layout;layout.operator_context='INVOKE_DEFAULT'
        a = app();state = context.window_manager.bw_composer
        rec = a.R.store.sessions.get(state.session_id)
        if not rec:layout.label(text='请重新打开聊天输入。');return
        row = layout.row(align=True)
        row.label(text='AGENT  ·  '+rec['title'][:26], icon='OUTLINER_OB_LIGHT')
        row.operator('bw.composer_action', text='', icon='ADD').action='NEW'
        row.operator('bw.composer_action', text='生成画布', icon='NODETREE').action='CANVAS'
        if rec.get('images'):
            thumbs = layout.row(align=True).row(align=True)
            thumbs.alignment='LEFT'
            for item in rec['images']:
                box=thumbs.box();box.template_icon(icon_value=attachments.icon(item['id']), scale=3)
                row=box.row(align=True)
                row.operator('bw.preview_image', text='', icon='VIEWZOOM').ident=item['id']
                op=row.operator('bw.composer_action', text='', icon='X');op.action='REMOVE';op.ident=item['id']
        layout.separator(factor=.4)
        if hasattr(layout, 'textbox'):
            layout.textbox(state, 'text', initial_visible_lines=5, placeholder='描述模型，或告诉 Agent 怎么修改…')
        else:
            layout.activate_init=True
            layout.prop(state, 'text', text='')
            row=layout.row();row.label(text='中文快速输入 · 长文 / 多行请展开输入', icon='INFO')
            row.operator('bw.composer_action', text='展开输入', icon='TEXT').action='HISTORY'
        layout.separator(factor=.5)
        row=layout.row(align=True)
        controls=row.row(align=True);controls.enabled=not a.R.busy
        controls.operator('bw.add_images', text='附图', icon='ADD')
        controls.operator('bw.paste_image', text='粘贴', icon='PASTEDOWN')
        controls.operator('bw.composer_action', text='草稿', icon='GREASEPENCIL').action='SKETCH'
        controls.operator('bw.composer_action', text='截图', icon='RESTRICT_VIEW_OFF').action='CAPTURE'
        p=a.prefs(context)
        row.menu('BW_MT_native_models', text=(getattr(p,a.model_field(p.provider)) or '选择模型')[:26])
        row=layout.row(align=True)
        row.label(text='自动执行 · 截图检查 · 可停止 / 撤销', icon='CHECKMARK')
        row.operator('bw.composer_action', text='停止' if a.R.busy else '撤销', icon='CANCEL' if a.R.busy else 'LOOP_BACK').action='STOP' if a.R.busy else 'UNDO'
        row.operator('bw.composer_action', text='追加要求' if a.R.agent else '发送 ↑', icon='PLAY').action='SEND'
        layout.label(text=a.R.task.get('kind','工作中') if a.R.busy else a.R.status[:66])


CLASSES = (BWComposerState, BW_OT_compose, BW_OT_composer_action, BW_PT_composer)
