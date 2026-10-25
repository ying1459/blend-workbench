# SPDX-License-Identifier: GPL-3.0-or-later
"""Reference / task / result board using Blender's native node editor.

Links describe context only. A link, file load, redraw or node movement NEVER
starts a model request; only the explicit task Send operator does that.
"""
import bpy
from bpy.props import StringProperty, PointerProperty
from . import vision
from .core import WorkbenchError

VIEWS = {}
PENDING = {}
MAX_NODES = 150


def free_position(tree,position,width=330,height=380,ignore=()):
    """Place new cards without covering the user's existing arranged cards."""
    ignored={n.as_pointer() for n in ignore}
    x,y=position
    for index in range(MAX_NODES+1):
        px=x+(index//6)*(width+90);py=y-(index%6)*(height+60)
        occupied=False
        for n in tree.nodes:
            if n.as_pointer() in ignored:continue
            nw=max(n.width,n.dimensions.x);nh=max(240,n.dimensions.y)
            if px<n.location.x+nw+32 and px+width+32>n.location.x and py>n.location.y-nh-32 and py-height-32<n.location.y:
                occupied=True;break
        if not occupied:return px,py
    return x+MAX_NODES*(width+90),y


def app():
    from . import addon
    return addon


class BWCanvasTree(bpy.types.NodeTree):
    bl_idname='BWCanvasTree';bl_label='Workbench 生成画布';bl_icon='NODETREE'
    session_id:StringProperty();scene_id:StringProperty()


class BWCanvasSocket(bpy.types.NodeSocket):
    bl_idname='BWCanvasSocket';bl_label='参考 / 结果'
    def draw(self, context, layout, node, text):layout.label(text=text)
    def draw_color(self, context, node):return (.42,.60,.83,1)
    @classmethod
    def draw_color_simple(cls):return (.42,.60,.83,1)


class CanvasNode:
    @classmethod
    def poll(cls, tree):return tree.bl_idname == 'BWCanvasTree'


class BWCanvasImage(CanvasNode, bpy.types.Node):
    bl_idname='BWCanvasImage';bl_label='参考图';bl_icon='IMAGE_DATA'
    image_id:StringProperty();caption:StringProperty(name='标题')
    image_kind:StringProperty(default='reference')
    image:PointerProperty(type=bpy.types.Image)
    result_id:StringProperty();run_id:StringProperty();step_id:StringProperty()
    def init(self, context):
        self.width=240;self.use_custom_color=True;self.color=(.18,.23,.31)
        self.inputs.new('BWCanvasSocket','来源');self.outputs.new('BWCanvasSocket','图片')
    def draw_buttons(self, context, layout):
        from .attachments import icon
        if self.image_id and vision.find_image(self.image_id):
            layout.template_icon(icon_value=icon(self.image_id),scale=10)
            layout.prop(self,'caption',text='')
            row=layout.row(align=True)
            row.operator('bw.preview_image',text='预览',icon='VIEWZOOM').ident=self.image_id
            op=row.operator('bw.canvas_use',text='用于对话',icon='ADD');op.node_name=self.name;op.tree_name=self.id_data.name
            if self.result_id and self.run_id and self.step_id:
                op=layout.operator('bw.agent_undo',text='撤销到此步前',icon='LOOP_BACK');op.run_id=self.run_id;op.step_id=self.step_id
        else:layout.label(text='图片缺失，请重新添加',icon='ERROR')


class BWCanvasNote(CanvasNode, bpy.types.Node):
    bl_idname='BWCanvasNote';bl_label='修改说明';bl_icon='TEXT'
    body:StringProperty(name='说明',default='在这里写造型、比例或材质要求')
    def init(self, context):
        self.width=270;self.use_custom_color=True;self.color=(.24,.22,.30)
        self.inputs.new('BWCanvasSocket','参考');self.outputs.new('BWCanvasSocket','要求')
    def draw_buttons(self, context, layout):
        if hasattr(layout,'textbox'):layout.textbox(self,'body',initial_visible_lines=3)
        else:layout.prop(self,'body',text='')


class BWCanvasTask(CanvasNode, bpy.types.Node):
    bl_idname='BWCanvasTask';bl_label='Agent 建模任务';bl_icon='OUTLINER_OB_MESH'
    prompt:StringProperty(name='建模要求',default='根据连接的参考和说明制作白模，保留现有物体。')
    run_id:StringProperty();status:StringProperty(default='连接参考图，填写要求，再点发送')
    def init(self, context):
        self.width=300;self.use_custom_color=True;self.color=(.20,.29,.43)
        for label in ('参考 1','参考 2','参考 3','补充说明'):self.inputs.new('BWCanvasSocket',label)
        self.outputs.new('BWCanvasSocket','实际截图结果')
    def draw_buttons(self, context, layout):
        if hasattr(layout,'textbox'):layout.textbox(self,'prompt',initial_visible_lines=4)
        else:layout.prop(self,'prompt',text='')
        layout.label(text=self.status[:35],icon='INFO')
        row=layout.row(align=True)
        send=row.row();send.enabled=not app().R.busy
        op=send.operator('bw.canvas_run',text='发送并建模',icon='PLAY');op.node_name=self.name;op.tree_name=self.id_data.name
        if app().R.busy:row.operator('bw.cancel',text='停止',icon='CANCEL')


def metadata(node):
    im=vision.find_image(node.image_id)
    if not im:raise WorkbenchError('画布图片数据缺失，请重新添加。')
    return {'id':node.image_id,'label':node.caption or node.label or '画布参考图',
            'kind':node.image_kind,'width':im.size[0],'height':im.size[1]}


def add_image(tree, item, position=None, result_id=''):
    if len(tree.nodes)>=MAX_NODES:raise WorkbenchError('此画布已到 150 个节点；请新建会话整理。')
    if result_id:
        old=next((n for n in tree.nodes if n.bl_idname=='BWCanvasImage' and n.result_id==result_id),None)
        if old:return old
    node=tree.nodes.new('BWCanvasImage')
    node.image_id=item['id'];node.image=vision.find_image(item['id']);node.image_kind=item['kind']
    node.caption=item['label'];node.label=item['label'][:48];node.result_id=result_id
    index=len([n for n in tree.nodes if n.bl_idname=='BWCanvasImage'])-1
    node.location=position if position is not None else (-500+(index%3)*275,150-(index//3)*380)
    for old in tree.nodes:old.select=False
    node.select=True;tree.nodes.active=node
    return node


def new_tree(context):
    a=app();rec=a.current_session(context,create=True)
    tree=next((t for t in bpy.data.node_groups if t.bl_idname=='BWCanvasTree' and t.session_id==rec['id']),None)
    if tree:return tree
    tree=bpy.data.node_groups.new('BW 生成画布 · '+rec['title'][:32],'BWCanvasTree')
    tree.use_fake_user=True;tree.session_id=rec['id'];tree.scene_id=a.scene_uid(context.scene)
    for item in rec.get('images',[]):add_image(tree,item)
    tree['_bw_seen_attachments']=[item['id'] for item in rec.get('images',[])]
    task=tree.nodes.new('BWCanvasGenerator');task.kind='IMAGE';task.provider='CODEX';task.label='图片生成';task.location=(420,150)
    for index,node in enumerate([n for n in tree.nodes if n.bl_idname=='BWCanvasImage'][:3]):
        tree.links.new(node.outputs[0],task.inputs[index+1])
    tree.nodes.active=task;task.select=True
    return tree


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type=='NODE_EDITOR':area.tag_redraw()


def current(context):
    tree=getattr(context.space_data,'edit_tree',None)
    return tree if tree and tree.bl_idname=='BWCanvasTree' else None


def configure(window, area, tree, source):
    area.type='NODE_EDITOR';area.ui_type='BWCanvasTree'
    area.spaces.active.tree_type='BWCanvasTree';area.spaces.active.pin=True
    area.spaces.active.node_tree=tree;area.spaces.active.show_region_ui=False
    VIEWS[area.as_pointer()]=dict(source)
    def frame():
        try:
            with bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
                bpy.ops.node.view_all()
        except (ReferenceError,RuntimeError):pass
    bpy.app.timers.register(frame,first_interval=.25)


class BW_OT_canvas_open(bpy.types.Operator):
    bl_idname='bw.canvas_open';bl_label='无限生成画布'
    bl_description='在 Blender 内生成文本、图片、视频和 3D；可缩放、拖拽、连线，结果随项目保存'
    def execute(self, context):
        from . import composer
        try:
            source=composer.origin(context)
            with composer.target(source) as ctx:tree=new_tree(ctx)
            window=context.window
            existing=next((ar for ar in window.screen.areas if ar.type=='NODE_EDITOR' and ar.ui_type=='BWCanvasTree'),None)
            if existing:configure(window,existing,tree,source);return {'FINISHED'}
            if window.as_pointer() in PENDING:return {'FINISHED'}
            area=next(ar for ar in window.screen.areas if ar.as_pointer()==source['source_area'])
            before={ar.as_pointer() for ar in window.screen.areas}
            with context.temp_override(window=window,area=area):bpy.ops.screen.area_split(direction='VERTICAL',factor=.42)
            ids={ar.as_pointer() for ar in window.screen.areas if ar.as_pointer() not in before or ar==area}
            def finish():
                try:
                    parts=sorted([ar for ar in window.screen.areas if ar.as_pointer() in ids],key=lambda ar:ar.x)
                    if len(parts)!=2:raise WorkbenchError('请扩大视口后再打开画布。')
                    left,right=parts;source['source_area']=left.as_pointer()
                    left.spaces.active.show_region_ui=False
                    configure(window,right,tree,source)
                except Exception as exc:
                    app().R.status='打开参考画布：'+str(exc)
                    print('[Blend Workbench]',app().R.status)
                finally:PENDING.pop(window.as_pointer(),None)
            PENDING[window.as_pointer()]=finish;bpy.app.timers.register(finish,first_interval=.2)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_canvas_add(bpy.types.Operator):
    bl_idname='bw.canvas_add';bl_label='添加画布节点';bl_options={'UNDO'}
    kind:StringProperty(default='BWCanvasTask')
    def execute(self, context):
        tree=current(context)
        if not tree or self.kind not in {'BWCanvasTask','BWCanvasNote'} or len(tree.nodes)>=MAX_NODES:return {'CANCELLED'}
        node=tree.nodes.new(self.kind)
        region=next((r for r in context.area.regions if r.type=='WINDOW'),None)
        node.location=region.view2d.region_to_view(region.width*.4,region.height*.6) if region else (0,0)
        for old in tree.nodes:old.select=False
        node.select=True;tree.nodes.active=node
        return {'FINISHED'}


class BW_OT_canvas_use(bpy.types.Operator):
    bl_idname='bw.canvas_use';bl_label='用选中图片对话'
    bl_description='用选中的最多 3 张参考图替换本次附件；画布中的其他图片不上传'
    node_name:StringProperty();tree_name:StringProperty()
    def execute(self, context):
        from . import composer
        try:
            tree=bpy.data.node_groups.get(self.tree_name) if self.tree_name else current(context)
            if not tree or tree.bl_idname!='BWCanvasTree':return {'CANCELLED'}
            nodes=[tree.nodes.get(self.node_name)] if self.node_name else [n for n in tree.nodes if n.select]
            items=[metadata(n) for n in nodes if n and n.bl_idname=='BWCanvasImage']
            items=list({i['id']:i for i in items}.values())
            if not 1<=len(items)<=3:raise WorkbenchError('请选择 1 至 3 张参考图；其余图片保留在画布，不会上传。')
            with composer.target(composer.origin(context)) as ctx:
                a=app()
                if a.R.busy:raise WorkbenchError('请先停止任务，再更改图片。')
                rec=a.current_session(ctx,create=True)
                if rec['id']!=tree.session_id:raise WorkbenchError('画布属于其他会话，请先打开该会话。')
                rec['images']=items;ctx.window_manager.bw_state.share_images=True;a.persist_store()
                a.R.status=f'已选 {len(items)} 张画布参考图；点击聊天输入发出要求。'
            bpy.ops.bw.compose('INVOKE_DEFAULT')
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


def inputs_for(task):
    images={};notes=[];seen=set();visiting=set()
    def visit(node):
        if node.as_pointer() in visiting:raise WorkbenchError('参考连线形成循环，请断开循环后发送。')
        if node.as_pointer() in seen:return
        visiting.add(node.as_pointer())
        if node!=task:
            if node.bl_idname=='BWCanvasImage':images[node.image_id]=metadata(node)
            elif node.bl_idname in {'BWCanvasNote','BWCanvasText'}:notes.append(node.body)
            else:raise WorkbenchError('任务输入请连接图片或说明；任务之间请使用已生成的截图结果。')
        # A result image is a concrete snapshot; its provenance link is not a
        # request to rerun/traverse the previous modeling task.
        if node.bl_idname not in {'BWCanvasImage','BWCanvasText'}:
            for socket in node.inputs:
                for link in socket.links:visit(link.from_node)
        visiting.remove(node.as_pointer());seen.add(node.as_pointer())
    visit(task)
    if len(images)>3:raise WorkbenchError('此任务连接了超过 3 张图；请减少连接，给自动截图留出位置。')
    return list(images.values()),notes


class BW_OT_canvas_run(bpy.types.Operator):
    bl_idname='bw.canvas_run';bl_label='发送画布建模任务'
    tree_name:StringProperty();node_name:StringProperty()
    def execute(self, context):
        from . import composer, agent
        try:
            tree=bpy.data.node_groups.get(self.tree_name);task=tree.nodes.get(self.node_name) if tree else None
            if not task or task.bl_idname!='BWCanvasTask':return {'CANCELLED'}
            if app().R.busy:raise WorkbenchError('请等当前任务完成或先停止。')
            images,notes=inputs_for(task)
            prompt=task.prompt.strip()
            if not prompt:raise WorkbenchError('请先填写建模要求。')
            if notes:prompt+='\n\n画布上的补充说明：\n'+'\n'.join(notes)
            with composer.target(composer.origin(context)) as ctx:
                a=app();rec=a.current_session(ctx,create=True)
                if rec['id']!=tree.session_id:raise WorkbenchError('画布属于其他会话，请先切回该会话。')
                old=rec.get('images',[]);sharing=ctx.window_manager.bw_state.share_images
                rec['images']=images;ctx.window_manager.bw_state.share_images=True
                try:agent.start(ctx,prompt)
                except Exception:
                    rec['images']=old;ctx.window_manager.bw_state.share_images=sharing;raise
                task.run_id=a.R.agent['run'] if a.R.agent else ''
                task.status='已发送 · 正在观察场景';a.persist_store()
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


def pump():
    a=app()
    for tree in bpy.data.node_groups:
        if tree.bl_idname!='BWCanvasTree':continue
        rec=a.R.store.sessions.get(tree.session_id)
        if not rec:continue
        attached=set(tree.get('_bw_seen_attachments',[]))
        existing={n.image_id for n in tree.nodes if n.bl_idname=='BWCanvasImage'}
        for item in rec.get('images',[]):
            if item['id'] not in attached and item['id'] not in existing and len(tree.nodes)<MAX_NODES:
                selected=[n.name for n in tree.nodes if n.select];active=tree.nodes.active
                add_image(tree,item)
                for n in tree.nodes:n.select=n.name in selected
                tree.nodes.active=active
            attached.add(item['id'])
        if set(tree.get('_bw_seen_attachments',[]))!=attached:tree['_bw_seen_attachments']=list(attached)
        runs={r['id']:r for r in rec.get('agent_runs',[])}
        seen=set(tree.get('_bw_seen_results',[]))
        for task in list(tree.nodes):
            if task.bl_idname!='BWCanvasTask' or task.run_id not in runs:continue
            run=runs[task.run_id]
            status=run['events'][-1]['text'] if run.get('events') else run.get('phase','')
            if task.status!=status:task.status=status
            for index,step in enumerate(run.get('steps',[])):
                for attempt in step.get('attempts',[]):
                    captures=attempt.get('captures',[])
                    if not captures or attempt['id'] in seen or len(tree.nodes)>=MAX_NODES:continue
                    if not captures[-1].get('images'):continue
                    item=dict(captures[-1]['images'][0]);item['label']=step['title']+' · 实际截图'
                    # Keep user's selection intact during background result delivery.
                    selected=[n.name for n in tree.nodes if n.select];active=tree.nodes.active
                    node=add_image(tree,item,(task.location.x+370,task.location.y-index*370),attempt['id'])
                    node.run_id=run['id'];node.step_id=step['id']
                    tree.links.new(task.outputs[0],node.inputs[0]);seen.add(attempt['id'])
                    for n in tree.nodes:n.select=n.name in selected
                    tree.nodes.active=active
        if set(tree.get('_bw_seen_results',[]))!=seen:tree['_bw_seen_results']=list(seen)
    redraw()


class BW_FH_canvas_images(bpy.types.FileHandler):
    bl_idname='BW_FH_canvas_images';bl_label='画布参考图片'
    bl_import_operator='bw.add_images'
    bl_file_extensions='.png;.jpg;.jpeg;.webp;.bmp'
    @classmethod
    def poll_drop(cls, context):return current(context) is not None


def header(self, context):
    if not current(context):return
    row=self.layout.row(align=True);row.alignment='LEFT';row.operator_context='INVOKE_DEFAULT'
    row.menu('BW_MT_generation',text='生成',icon='ADD')
    row.operator('bw.canvas_accounts',text='账号',icon='USER')
    row.operator('bw.add_images',text='参考',icon='IMAGE_DATA')
    row.operator('bw.paste_image',text='',icon='PASTEDOWN')
    row.operator('bw.compose',text='聊天',icon='OUTLINER_OB_FONT')


class BW_PT_canvas_help(bpy.types.Panel):
    bl_label='生成画布';bl_space_type='NODE_EDITOR';bl_region_type='UI';bl_category='Agent'
    @classmethod
    def poll(cls, context):return current(context) is not None
    def draw(self, context):
        layout=self.layout
        layout.label(text='中键平移 · 滚轮缩放 · Home 看全部')
        layout.label(text='拖动卡片；从圆点拉线连接任务')
        layout.label(text='生成 → 文本 / 图片 / 视频 / 3D')
        layout.label(text='连接实际结果卡片，复用到下一步')
        layout.label(text='连线与打开项目不触发生成')
        layout.operator('bw.canvas_accounts',text='账号 / 网页连接',icon='USER')
        layout.operator('bw.composer_action',text='在 3D 视口画草稿',icon='GREASEPENCIL').action='SKETCH'
        layout.operator('bw.canvas_sync',text='把当前附件加入画布',icon='FILE_REFRESH')


class BW_OT_canvas_sync(bpy.types.Operator):
    bl_idname='bw.canvas_sync';bl_label='把当前附件加入画布'
    def execute(self, context):
        from . import composer
        tree=current(context)
        if not tree:return {'CANCELLED'}
        try:
            with composer.target(composer.origin(context)) as ctx:rec=app().current_session(ctx,create=True)
            existing={n.image_id for n in tree.nodes if n.bl_idname=='BWCanvasImage'}
            for item in rec.get('images',[]):
                if item['id'] not in existing:add_image(tree,item);existing.add(item['id'])
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


def register_ui():bpy.types.NODE_HT_header.prepend(header)


def clear():
    VIEWS.clear()
    for callback in PENDING.values():
        if bpy.app.timers.is_registered(callback):bpy.app.timers.unregister(callback)
    PENDING.clear()


def unregister_ui():
    # Registered tree RNA is about to disappear; leave only our editor areas in
    # a valid built-in state. Other node editors are untouched.
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type=='NODE_EDITOR' and area.ui_type=='BWCanvasTree':area.type='VIEW_3D'
    clear();bpy.types.NODE_HT_header.remove(header)


CLASSES=(BWCanvasTree,BWCanvasSocket,BWCanvasImage,BWCanvasNote,BWCanvasTask,BW_OT_canvas_open,
         BW_OT_canvas_add,BW_OT_canvas_use,BW_OT_canvas_run,BW_FH_canvas_images,BW_PT_canvas_help,BW_OT_canvas_sync)
