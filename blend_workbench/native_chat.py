# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender-owned chat areas, native text input, image drops and viewport annotations.

Uses supported Image/Text Editor spaces, not an external browser or a C++ SpaceType.
All layout, input, images and scene actions stay in Blender's main thread.
"""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import time

import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from bpy.props import StringProperty, EnumProperty

from . import agent, vision, viewport_sketch, workflow_data as wd
from .core import WorkbenchError
from .floating import rect, text

VIEWS = {}
PENDING = {}
HANDLER = None
KEYMAPS = []
TOOL_KEYMAPS = set()
RESTORE_PENDING = False
TAG = '_bw_chat_canvas'
DRAFT = '_bw_native_draft'
SKETCH = '_bw_sketch'
IMAGE_SHADER = None


def app():
    from . import addon
    return addon


def view_for(context):
    if not context.area or not context.window:
        return None
    key = context.area.as_pointer()
    return next((v for v in VIEWS.values() if v['window'] == context.window.as_pointer()
                 and key in (v['area'], v.get('draft_area'))), None)


@contextmanager
def target(view):
    a = app()
    window = next((w for w in bpy.context.window_manager.windows if w.as_pointer() == view['source_window']), None)
    area = next((ar for ar in window.screen.areas if ar.as_pointer() == view['source_area'] and ar.type == 'VIEW_3D'), None) if window else None
    if not window or not area:
        raise WorkbenchError('建模视口已关闭，请从目标 3D 视口重新打开 Agent。')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    with bpy.context.temp_override(window=window, area=area, region=region):
        yield bpy.context


def draft_for(rec):
    draft = next((t for t in bpy.data.texts if t.get(DRAFT) == rec['id']), None)
    if not draft:
        draft = bpy.data.texts.new('BW 输入 · ' + rec['id'][:8])
        draft[DRAFT] = rec['id']
        draft.use_fake_user = True
        draft.use_module = False
    return draft


def marker():
    im = next((i for i in bpy.data.images if i.get(TAG)), None)
    if not im:
        im = bpy.data.images.new('BW · Agent 聊天画布', width=1, height=1)
        im[TAG] = True
        im.use_fake_user = True
    return im


def image_reference(im, label=None):
    """Copy current pixels, including unsaved painted strokes, without editing the source."""
    import array
    with tempfile.TemporaryDirectory(prefix='bw-canvas-') as folder:
        path = Path(folder) / 'canvas.png'
        width, height = im.size
        if not width or not height or width*height > 32_000_000:
            raise WorkbenchError('图像为空或超过 3200 万像素。')
        pixels = array.array('f', [0]) * (width*height*4)
        im.pixels.foreach_get(pixels)
        duplicate = bpy.data.images.new('BW Reference Copy', width=width, height=height, alpha=True)
        try:
            duplicate.colorspace_settings.name = im.colorspace_settings.name
            duplicate.pixels.foreach_set(pixels)
            duplicate.update()
            duplicate.filepath_raw = str(path)
            duplicate.file_format = 'PNG'
            duplicate.save()
            return vision.add_file(path, label=label or im.name)
        finally:
            bpy.data.images.remove(duplicate)


def attach(view, item):
    from .vision_ui import attach as attach_image
    with target(view) as context:
        if app().R.busy:
            raise WorkbenchError('请先停止当前运行，再调整参考图。')
        attach_image(context, item)
    view['notice'] = '参考图已加入；发送时使用图片像素。'


def ensure_handler():
    global HANDLER
    if HANDLER is None:
        HANDLER = bpy.types.SpaceImageEditor.draw_handler_add(draw, (), 'WINDOW', 'POST_PIXEL')


def setup(window, area, source_window, source_area, view=None):
    ensure_handler()
    # A separate native Text Editor provides real IME, multiline editing and text undo.
    before = {ar.as_pointer() for ar in window.screen.areas}
    with bpy.context.temp_override(window=window, area=area):
        bpy.ops.screen.area_split(direction='HORIZONTAL', factor=.24)
    parts = [ar for ar in window.screen.areas if ar.as_pointer() not in before or ar.as_pointer() == area.as_pointer()]
    draft_area, chat_area = sorted(parts, key=lambda ar: ar.y)
    chat_area.type = 'IMAGE_EDITOR'
    chat_area.spaces.active.image = marker()
    chat_area.spaces.active.mode = 'VIEW'
    # Opaque chat replaces the image navigation UI; hidden navigation gizmos
    # must not retain hit targets over the chat's model/session buttons.
    chat_area.spaces.active.show_gizmo = False
    chat_area.spaces.active.show_region_ui = False
    chat_area.spaces.active.show_region_toolbar = False
    draft_area.type = 'TEXT_EDITOR'
    draft_area.spaces.active.show_line_numbers = False
    draft_area.spaces.active.show_syntax_highlight = False
    draft_area.spaces.active.show_word_wrap = True
    draft_area.spaces.active.show_region_ui = False
    draft_area.spaces.active.show_region_footer = False
    draft_area.spaces.active.show_margin = False
    draft_area.spaces.active.font_size = 15
    state = {'window': window.as_pointer(), 'area': chat_area.as_pointer(), 'draft_area': draft_area.as_pointer(),
            'source_window': source_window.as_pointer(), 'source_area': source_area.as_pointer(),
            'scroll': 0., 'total': 0., 'max_scroll': 0., 'buttons': [], 'expanded': set(), 'notice': '', 'alive': True}
    if view is None:view=state
    else:view.update(state)
    VIEWS[chat_area.as_pointer()] = view
    with target(view) as context:
        rec = app().current_session(context, create=True)
        draft_area.spaces.active.text = draft_for(rec)
    chat_area.tag_redraw()
    return view


def open_chat(context, mode='DOCK'):
    # Full chat replaces the lightweight floating entry. Retire its legacy
    # modal handler before using normal editor shortcuts/undo in the full UI.
    from . import floating
    floating.close_all()
    source_window = context.window
    source_area = context.area if context.area and context.area.type == 'VIEW_3D' else next((ar for ar in source_window.screen.areas if ar.type == 'VIEW_3D'), None)
    if not source_area:
        raise WorkbenchError('请从需要建模的 3D 视口打开 Agent。')
    if mode == 'DOCK':
        if source_window.as_pointer() in PENDING:
            return PENDING[source_window.as_pointer()][0]
        existing = next((v for v in VIEWS.values() if v['window'] == source_window.as_pointer()), None)
        if existing:
            existing['notice'] = '聊天区已打开；在下方输入区输入，点击发送或 Ctrl+Enter。'
            return existing
        areas_before = {ar.as_pointer() for ar in source_window.screen.areas}
        with context.temp_override(window=source_window, area=source_area):
            bpy.ops.screen.area_split(direction='VERTICAL', factor=.60)
        parts = [ar for ar in source_window.screen.areas if ar.as_pointer() not in areas_before or ar.as_pointer() == source_area.as_pointer()]
        # Blender 4.5 resolves the new area's rectangle on the following UI cycle.
        # Splitting again before that can silently cancel the second split.
        pending={'window':source_window.as_pointer(),'source_window':source_window.as_pointer(),
                 'source_area':source_area.as_pointer(),'creating':True,'notice':'正在建立 Blender 原生聊天区…'}
        ids={ar.as_pointer() for ar in parts}
        def finish_layout():
            try:
                if app().R.closed:return None
                left,right=sorted([ar for ar in source_window.screen.areas if ar.as_pointer() in ids],key=lambda ar:ar.x)
                left.spaces.active.show_region_ui=False
                setup(source_window,right,source_window,left,view=pending)
                pending['creating']=False
            except Exception as exc:
                pending.update(creating=False,notice='聊天布局创建失败：'+str(exc))
                app().R.status=pending['notice']
            finally:
                PENDING.pop(pending['window'],None)
            return None
        PENDING[pending['window']]=(pending,finish_layout)
        bpy.app.timers.register(finish_layout,first_interval=.2)
        return pending
    previous = {w.as_pointer() for w in context.window_manager.windows}
    with context.temp_override(window=source_window, area=source_area):
        bpy.ops.screen.area_dupli('INVOKE_DEFAULT')
    window = next((w for w in context.window_manager.windows if w.as_pointer() not in previous), None)
    if not window:
        raise WorkbenchError('Blender 没有创建新窗口。')
    return setup(window, max(window.screen.areas, key=lambda ar: ar.width*ar.height), source_window, source_area)


def pump():
    global RESTORE_PENDING
    if RESTORE_PENDING:
        RESTORE_PENDING = False
        restore_views()
    if VIEWS:
        ensure_tool_bindings()
    # Native Image Editor already handles OS image drops. Consume its newly opened image
    # as a reference, then restore the chat canvas. No competing global drop handler.
    for key, view in list(VIEWS.items()):
        try:
            window = next((w for w in bpy.context.window_manager.windows if w.as_pointer() == view['window']), None)
            area = next((ar for ar in window.screen.areas if ar.as_pointer() == key and ar.type == 'IMAGE_EDITOR'), None) if window else None
            if not area:
                view['alive'] = False
                VIEWS.pop(key, None)
                continue
            with target(view) as context:
                rec = app().current_session(context, create=True)
                if window != context.window and window.scene != context.scene:
                    window.scene = context.scene
                draft_area = next((ar for ar in window.screen.areas if ar.as_pointer() == view['draft_area'] and ar.type == 'TEXT_EDITOR'), None)
                if draft_area:
                    draft = draft_for(rec)
                    if draft_area.spaces.active.text != draft:
                        draft_area.spaces.active.text = draft
                im = area.spaces.active.image
                if im and not im.get(TAG):
                    try:
                        if not im.get(SKETCH):
                            attach(view, image_reference(im))
                    finally:
                        area.spaces.active.image = marker()
            area.tag_redraw()
        except Exception as exc:
            view['notice'] = str(exc)[:250]


def restore_views():
    """Restore UI only. Saved layouts and drafts never resume an agent request."""
    windows=list(bpy.context.window_manager.windows)
    for window in windows:
        for area in window.screen.areas:
            if area.type!='IMAGE_EDITOR' or not area.spaces.active.image or not area.spaces.active.image.get(TAG):continue
            candidates=[(w,ar) for w in windows for ar in w.screen.areas if ar.type=='VIEW_3D' and w.scene==window.scene]
            if not candidates:continue
            source_window,source_area=next(((w,ar) for w,ar in candidates if w==window),candidates[0])
            drafts=[ar for ar in window.screen.areas if ar.type=='TEXT_EDITOR' and ar.spaces.active.text and ar.spaces.active.text.get(DRAFT)]
            if not drafts:continue
            draft=min(drafts,key=lambda ar:abs(ar.x-area.x)+abs(ar.y+ar.height-area.y))
            view={'window':window.as_pointer(),'area':area.as_pointer(),'draft_area':draft.as_pointer(),
                  'source_window':source_window.as_pointer(),'source_area':source_area.as_pointer(),
                  'scroll':0.,'total':0.,'max_scroll':0.,'buttons':[],'expanded':set(),
                  'notice':'已恢复聊天和草稿；历史任务未自动执行。','alive':True}
            VIEWS[area.as_pointer()]=view
            area.spaces.active.show_gizmo=False
            ensure_handler()


def wrap(value, width, size=13):
    blf.size(0, size)
    result, line = [], ''
    for char in str(value):
        if char == '\n' or blf.dimensions(0, line+char)[0] > width:
            result.append(line)
            line = '' if char == '\n' else char
        else:
            line += char
    if line or not result:
        result.append(line)
    return result


def draw_image(im, x, y, w, h):
    global IMAGE_SHADER
    if IMAGE_SHADER is None:
        interface=gpu.types.GPUStageInterfaceInfo('bw_image_uv')
        interface.smooth('VEC2','uv')
        info=gpu.types.GPUShaderCreateInfo()
        info.vertex_in(0,'VEC2','pos');info.vertex_in(1,'VEC2','texCoord')
        info.vertex_out(interface);info.push_constant('MAT4','ModelViewProjectionMatrix')
        info.sampler(0,'FLOAT_2D','image');info.fragment_out(0,'VEC4','FragColor')
        info.vertex_source('void main(){uv=texCoord;gl_Position=ModelViewProjectionMatrix*vec4(pos,0.0,1.0);}')
        # Packed references are sRGB PNGs. Blender image textures expose linear
        # pixels; the UI framebuffer expects display RGB, not a second darkening.
        info.fragment_source('void main(){vec4 c=texture(image,uv);vec3 v=max(c.rgb,vec3(0.0));vec3 low=12.92*v;vec3 high=1.055*pow(v,vec3(1.0/2.4))-0.055;FragColor=vec4(mix(high,low,lessThanEqual(v,vec3(0.0031308))),c.a);}')
        IMAGE_SHADER=gpu.shader.create_from_info(info)
    shader=IMAGE_SHADER
    texture = gpu.texture.from_image(im)
    batch = batch_for_shader(shader, 'TRI_FAN', {'pos': [(x,y),(x+w,y),(x+w,y+h),(x,y+h)],
                                              'texCoord': [(0,0),(1,0),(1,1),(0,1)]})
    shader.bind()
    shader.uniform_float('ModelViewProjectionMatrix',gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix())
    shader.uniform_sampler('image', texture)
    batch.draw(shader)


def timeline(rec, view, width):
    entries = []
    for m in rec['messages'][-40:]:
        if m['role'] != 'system':
            entries.append((m['at'], 'message', m['content'].split('```python')[0], m['role'], m.get('images', [])))
    for run in rec.get('agent_runs', [])[-3:]:
        for ev in run['events']:
            if ev['kind'] != 'assistant' and view.get('show_events', False):
                entries.append((ev['at'], 'event', ev['text'], ev['kind'], None))
        for step in run['steps']:
            for at in step['attempts']:
                label = '已撤销' if at['undone'] else '已执行' if at['receipt'].get('state') == 'applied' else '执行异常'
                detail = (at['code'] + '\n\n' + str(at['receipt'])) if at['id'] in view['expanded'] else ''
                entries.append((at['at'], 'action', step['title']+' · '+label, detail, (run,step,at)))
    entries.sort(key=lambda e:e[0])
    live = app().R.streams.get(rec['id'])
    if live:
        entries.append(('z', 'message', live.get('reply') or '模型正在准备回复…', 'assistant', None))
        entries.append(('z', 'event', '真实流式接收 · '+str(live.get('code_chars',0))+' 个脚本字符', 'stream', None))
    result = []
    for stamp, kind, value, extra, payload in entries:
        size = 13 if kind == 'message' else 11
        rows = wrap(value, width-44, size)
        height = len(rows)*(size+7) + (36 if kind=='message' else 14)
        image = None
        images = payload if kind == 'message' and isinstance(payload, list) else []
        if images:height += 72
        if kind == 'action':
            at=payload[2]
            rows += wrap(extra, width-44, 11)[:70] if extra else []
            height = len(rows)*18 + 46
            if at['captures']:
                item=at['captures'][-1]['images'][0]
                image=vision.find_image(item['id'])
                if image:
                    height += min(230, (width-36)*image.size[1]/max(1,image.size[0])) + 10
        result.append({'kind':kind,'rows':rows,'size':size,'extra':extra,'payload':payload,'height':height,'image':image,'images':images})
    return result


def draw():
    context = bpy.context
    view = VIEWS.get(context.area.as_pointer()) if context.area else None
    if not view:
        return
    try:
        with target(view) as ctx:
            a=app();rec=a.current_session(ctx,create=True);p=a.prefs(ctx)
        region=context.region;w,h=region.width,region.height
        gpu.state.blend_set('ALPHA')
        rect(0,0,w,h,(.055,.064,.079,1))
        view['buttons']=[]
        def button(label,x,y,bw,action,payload=None,accent=False):
            rect(x,y,bw,28,(.19,.27,.42,1) if accent else (.12,.145,.18,1))
            text(label,x+8,y+9,11,(.78,.87,1,1) if accent else (.84,.87,.91,1))
            view['buttons'].append((x,y,bw,28,action,payload))
        rect(0,h-90,w,90,(.08,.095,.12,1))
        text('WORKBENCH   /   建模 Agent',18,h-26,15,(.65,.79,.97,1))
        title=wrap(rec['title'],max(80,w-180),11)[0]
        text(title,18,h-49,11,(.63,.69,.77,1))
        button('会话',w-133,h-51,54,'sessions');button('＋',w-70,h-51,40,'new')
        model=getattr(p,a.model_field(p.provider)) or '默认模型'
        button((p.provider+' · '+model)[:40],18,h-83,min(w-140,320),'models')
        button('收起过程' if view.get('show_events') else '操作过程',w-112,h-83,94,'events')
        top,bottom=h-102,112
        rows=timeline(rec,view,w)
        if not rows:
            text('在 Blender 里，把想法变成模型。',22,top-40,16)
            for i,line in enumerate(wrap('下方输入需求并发送。图片可直接拖入这里；点击草稿，在左侧 3D 视口标注修改位置。',w-46,13)):
                text(line,22,top-78-i*22,13,(.58,.66,.75,1))
        total=sum(r['height']+10 for r in rows)
        if view['scroll']>0:view['scroll']+=max(0,total-view['total'])
        view['total']=total
        view['max_scroll']=max(0,total-max(1,top-bottom))
        view['scroll']=min(view['max_scroll'],max(0,view['scroll']))
        y=top+view['max_scroll']-view['scroll']
        # Clip against this exact region in window coordinates, not a different editor.
        gpu.state.scissor_test_set(True)
        vx,vy,_,_=gpu.state.viewport_get()
        gpu.state.scissor_set(vx,vy+bottom,w,max(1,top-bottom))
        for item in rows:
            hh=item['height'];by=y-hh
            if by<top and y>bottom:
                kind=item['kind'];xx=18
                if kind in {'message','action'}:
                    rect(12,by,w-24,hh,(.12,.145,.185,1) if item['extra']=='user' else (.085,.103,.131,1))
                yy=y-20
                if kind=='message':
                    text('你' if item['extra']=='user' else 'AGENT',xx,yy,10,(.54,.70,.91,1));yy-=23
                for line in item['rows']:
                    text(line,xx,yy,item['size'],(.62,.70,.78,1) if kind=='event' else (.86,.89,.93,1))
                    yy-=item['size']+7 if kind!='action' else 18
                for index, meta in enumerate(item['images'][:3]):
                    im=vision.find_image(meta['id'])
                    if im:
                        scale=min(76/max(1,im.size[0]),55/max(1,im.size[1]))
                        draw_image(im,xx+index*92,by+10,im.size[0]*scale,im.size[1]*scale)
                        view['buttons'].append((xx+index*92,by+10,76,55,'history_preview',meta['id']))
                if kind=='action':
                    run,step,at=item['payload'];yy-=13
                    button('代码 / 回执',xx,yy,96,'details',at['id'])
                    if at.get('checkpoint') and not at['undone']:
                        button('撤销到此前',xx+108,yy,100,'undo',(run['id'],step['id']))
                    if item['image']:
                        im=item['image'];ih=min(230,(w-36)*im.size[1]/max(1,im.size[0]));iw=ih*im.size[0]/max(1,im.size[1])
                        draw_image(im,(w-iw)/2,by+6,iw,ih)
            y=by-10
        gpu.state.scissor_test_set(False)
        rect(0,0,w,108,(.075,.09,.115,1))
        # Reference thumbnails are actual packed image pixels.
        for i,imeta in enumerate(rec.get('images',[])[:4]):
            im=vision.find_image(imeta['id']);x=18+i*66
            if im:
                scale=min(48/max(1,im.size[0]),38/max(1,im.size[1]))
                draw_image(im,x+(48-im.size[0]*scale)/2,58+(38-im.size[1]*scale)/2,im.size[0]*scale,im.size[1]*scale)
                view['buttons'].append((x,58,48,38,'preview',imeta['id']))
            button('×',x+43,66,20,'remove',imeta['id'])
        if not rec.get('images'):
            text('拖入图片 · 草稿标注 3D 视口',18,79,11,(.5,.61,.72,1))
        button('粘贴图',w-92,67,76,'paste')
        notice=view.get('notice') or a.R.status
        if a.R.busy:notice=a.R.task.get('kind','工作中')+' · '+str(round(time.monotonic()-a.R.task.get('started',time.monotonic())))+' 秒'
        text(wrap(notice,max(100,w-36),10)[0],18,49,10,(.55,.64,.74,1))
        button('图片',16,10,54,'reference');button('草稿',76,10,54,'sketch');button('截图',136,10,54,'capture')
        if a.R.busy:button('停止',w-167,10,61,'stop')
        else:button('撤销',w-167,10,61,'undo')
        button('追加' if a.R.agent else '发送 ↑',w-96,10,80,'send',accent=True)
    except Exception as exc:
        view['notice']='聊天绘制：'+str(exc)[:200]
    finally:
        gpu.state.scissor_test_set(False)
        gpu.state.blend_set('NONE')


def dispatch(view, action, payload=None):
    a=app()
    if action=='events':view['show_events']=not view.get('show_events',False);return
    if action in {'preview','history_preview'}:bpy.ops.bw.preview_image('INVOKE_DEFAULT',ident=payload);return
    if action=='paste':bpy.ops.bw.paste_image();return
    if action=='details':
        if payload in view['expanded']:view['expanded'].remove(payload)
        else:view['expanded'].add(payload)
        return
    if action=='models':bpy.ops.wm.call_menu(name='BW_MT_native_models');return
    if action=='sessions':bpy.ops.wm.call_menu(name='BW_MT_native_sessions');return
    if action=='reference':bpy.ops.bw.add_images('INVOKE_DEFAULT');return
    if action=='sketch':bpy.ops.bw.native_sketch();return
    if action=='undo':
        bpy.ops.bw.agent_undo('INVOKE_DEFAULT',run_id=payload[0] if payload else '',step_id=payload[1] if payload else '')
        return
    with target(view) as context:
        rec=a.current_session(context,create=True)
        if action=='send':
            if viewport_sketch.ACTIVE:
                if viewport_sketch.ACTIVE['area'] != view['source_area']:
                    raise WorkbenchError('请先完成另一个视口的标注。')
                viewport_sketch.finish()
            draft=draft_for(rec);prompt=draft.as_string().strip()
            if not prompt:raise WorkbenchError('请先在下方输入区输入建模需求。')
            if a.R.agent:agent.interject(prompt)
            else:agent.start(context,prompt)
            draft.clear();view['scroll']=0;view['notice']=''
        elif action=='stop':bpy.ops.bw.cancel()
        elif a.R.busy:raise WorkbenchError('请先停止当前运行。')
        elif action=='new':bpy.ops.bw.session(action='NEW');view['scroll']=0;view['notice']=''
        elif action=='capture':
            from .vision_ui import attach as attach_image
            attach_image(context,vision.capture(context))
        elif action=='remove':
            rec['images']=[im for im in rec.get('images',[]) if im['id']!=payload];a.persist_store()


class BW_OT_native_chat(bpy.types.Operator):
    bl_idname='bw.native_chat';bl_label='打开 Blender Agent 聊天区'
    mode: EnumProperty(items=[('DOCK','并排聊天区','在当前 Blender 窗口内并排建模和对话'),('WINDOW','Blender 新窗口','创建由 Blender 自己管理的聊天窗口')],default='DOCK')
    def execute(self,context):
        try:open_chat(context,self.mode)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


def hit_button(view, x, y, height):
    for index in reversed(range(len(view['buttons']))):
        bx,by,w,h,action,payload=view['buttons'][index]
        if bx<=x<=bx+w and by<=y<=by+h:
            if (action in {'details','history_preview'} or action=='undo' and payload) and not 112<=y<height-102:continue
            return index
    return -1


class BW_OT_native_events(bpy.types.Operator):
    bl_idname='bw.native_events';bl_label='Agent 聊天输入';bl_options={'INTERNAL'}
    @classmethod
    def poll(cls,context):
        return bool(context.window and context.area and context.region and context.region.type=='WINDOW'
                    and context.area.type=='IMAGE_EDITOR' and context.area.as_pointer() in VIEWS
                    and VIEWS[context.area.as_pointer()]['window']==context.window.as_pointer())
    def invoke(self,context,event):
        # One-shot editor key binding; no permanent modal handler.
        # Scope by the actual pointer, not a modal operator's pinned context.
        from .input_scope import pointer_in_region
        window=context.window
        view=area=point=None
        for candidate in window.screen.areas:
            item=VIEWS.get(candidate.as_pointer())
            if not item or not item['alive'] or item['window']!=window.as_pointer() or candidate.type!='IMAGE_EDITOR':continue
            im=candidate.spaces.active.image
            if not im or not im.get(TAG):continue
            pos=pointer_in_region(window,candidate,event)
            if pos is not None:
                view,area,point=item,candidate,pos
                break
        if view is None:return {'PASS_THROUGH'}
        region=next(r for r in area.regions if r.type=='WINDOW')
        if event.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:
            view['scroll']+=90 if event.type=='WHEELUPMOUSE' else -90
            area.tag_redraw();return {'FINISHED'}
        if event.type=='V' and event.ctrl:
            bpy.ops.bw.paste_image();return {'FINISHED'}
        if event.type=='LEFTMOUSE' and event.value=='PRESS':
            mx,my=point
            index=hit_button(view,mx,my,region.height)
            if index>=0:
                action,payload=view['buttons'][index][4:]
                try:
                    with context.temp_override(window=window,area=area,region=region):
                        dispatch(view,action,payload)
                except Exception as exc:view['notice']=str(exc)
                area.tag_redraw()
                return {'FINISHED'}
            # Empty canvas, editor edges, headers, panels and shortcuts keep
            # Blender's normal input, including image drops and area resizing.
        return {'PASS_THROUGH'}


class BW_OT_native_send(bpy.types.Operator):
    bl_idname='bw.native_send';bl_label='发送并建模';bl_description='使用下方草稿直接建模；Ctrl+Enter 发送'
    @classmethod
    def poll(cls,context):return view_for(context) is not None
    def execute(self,context):
        try:dispatch(view_for(context),'send')
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_native_choice(bpy.types.Operator):
    bl_idname='bw.native_choice';bl_label='切换 Agent 配置'
    kind: StringProperty();value:StringProperty()
    def execute(self,context):
        if app().R.busy:return {'CANCELLED'}
        if self.kind=='model':
            a=app();p=a.prefs(context);setattr(p,a.model_field(p.provider),self.value)
            return {'FINISHED'}
        view=view_for(context)
        if not view:
            from .composer import origin
            view=origin(context)
        with target(view) as ctx:
            a=app();p=a.prefs(ctx)
            if self.kind=='model':setattr(p,a.model_field(p.provider),self.value)
            elif self.kind=='session':a.R.store.select(a.scene_uid(ctx.scene),self.value);a.persist_store();view['scroll']=0
        return {'FINISHED'}


class BW_MT_native_models(bpy.types.Menu):
    bl_idname='BW_MT_native_models';bl_label='Agent 模型与引擎'
    def draw(self,context):
        a=app();layout=self.layout;layout.enabled=not a.R.busy;p=a.prefs(context)
        layout.prop(p,'provider',text='引擎')
        layout.prop(p,a.model_field(p.provider),text='模型 ID')
        if p.provider=='CODEX':layout.prop(p,'codex_effort',text='推理强度')
        layout.operator('bw.models',text='刷新真实模型列表',icon='FILE_REFRESH')
        for model in a.R.models:
            op=layout.operator('bw.native_choice',text=model['name']);op.kind='model';op.value=model['id']


class BW_MT_native_sessions(bpy.types.Menu):
    bl_idname='BW_MT_native_sessions';bl_label='当前场景的对话'
    def draw(self,context):
        layout=self.layout;layout.enabled=not app().R.busy
        view=view_for(context)
        if not view:return
        with target(view) as ctx:
            for rec in app().R.store.sessions.values():
                if rec['scene']==app().scene_uid(ctx.scene):
                    op=layout.operator('bw.native_choice',text=rec['title']);op.kind='session';op.value=rec['id']


class BW_OT_native_reference(bpy.types.Operator):
    bl_idname='bw.native_reference';bl_label='加入参考图'
    filepath:StringProperty(subtype='FILE_PATH',options={'SKIP_SAVE'})
    filter_glob:StringProperty(default='*.png;*.jpg;*.jpeg',options={'HIDDEN'})
    def invoke(self,context,event):
        view=view_for(context)
        if not view:return {'CANCELLED'}
        self.key=view['area'];context.window_manager.fileselect_add(self);return {'RUNNING_MODAL'}
    def execute(self,context):
        try:attach(VIEWS[self.key],vision.add_file(self.filepath))
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_native_sketch(bpy.types.Operator):
    bl_idname='bw.native_sketch';bl_label='在 3D 视口画草稿标注'
    bl_description='在建模视口直接标注；完成后把带标注的截图交给 Agent'
    def execute(self,context):
        view=view_for(context)
        if not view:return {'CANCELLED'}
        try:
            with target(view):
                result=bpy.ops.bw.viewport_sketch('INVOKE_DEFAULT')
            if 'RUNNING_MODAL' not in result:return {'CANCELLED'}
            view['notice']='请在建模视口画标注，点完成标注；发送时 Agent 会读取带标注的截图。'
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_sketch_attach(bpy.types.Operator):
    bl_idname='bw.sketch_attach';bl_label='加入 Agent 参考图'
    def execute(self,context):
        im=context.space_data.image
        view=VIEWS.get(int(im.get(SKETCH,'0'))) if im else None
        if not view:
            view=next(iter(VIEWS.values()),None)
        if not view:self.report({'ERROR'},'请先打开 Agent 聊天区。');return {'CANCELLED'}
        try:
            im.pack()
            attach(view,image_reference(im,label='手绘草图 · '+im.name))
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_PT_sketch(bpy.types.Panel):
    bl_label='Agent 草图';bl_space_type='IMAGE_EDITOR';bl_region_type='UI';bl_category='Agent'
    @classmethod
    def poll(cls,context):return context.space_data.image and context.space_data.image.get(SKETCH)
    def draw(self,context):
        self.layout.label(text='画好后加入对话；发送时才上传。')
        self.layout.operator('bw.sketch_attach',icon='IMAGE_DATA')


def draft_header(self,context):
    if view_for(context):
        row=self.layout.row(align=True)
        row.label(text='输入消息 · Ctrl+Enter 发送')
        row.operator('bw.native_send',text='发送并建模',icon='PLAY')


def sketch_header(self,context):
    im=context.space_data.image
    if im and im.get(SKETCH):
        self.layout.operator('bw.sketch_attach',text='加入 Agent 参考图',icon='IMAGE_DATA')


def pack_sketches():
    for im in bpy.data.images:
        if im.get(SKETCH) and (im.is_dirty or not im.packed_file):im.pack()


def register_ui():
    global RESTORE_PENDING
    RESTORE_PENDING=True
    bpy.types.TEXT_HT_header.prepend(draft_header)
    bpy.types.IMAGE_HT_header.prepend(sketch_header)
    config=bpy.context.window_manager.keyconfigs.addon
    if config:
        km=config.keymaps.new(name='Text',space_type='TEXT_EDITOR')
        ki=km.keymap_items.new('bw.native_send','RET','PRESS',ctrl=True)
        KEYMAPS.append((km,ki))
        km=config.keymaps.new(name='Image Generic',space_type='IMAGE_EDITOR',region_type='WINDOW')
        for event_type in ('LEFTMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE'):
            ki=km.keymap_items.new('bw.native_events',event_type,'PRESS',head=True)
            KEYMAPS.append((km,ki))
        ki=km.keymap_items.new('bw.native_events','V','PRESS',ctrl=True,head=True)
        KEYMAPS.append((km,ki))


def ensure_tool_bindings():
    """Tool handlers precede editor keymaps; keep their existing bindings intact.

    Blender creates built-in tool keymaps lazily in the default configuration,
    and addon keymaps are not merged into these runtime tool maps. Insert only
    our polled item, remove that exact item on unregister, never disable/rewrite
    the existing sample/annotation tool or change a workspace's active tool.
    """
    config=bpy.context.window_manager.keyconfigs.default
    if not config:return
    for km in config.keymaps:
        if not km.name.startswith('Image Editor Tool:') or km.name in TOOL_KEYMAPS:continue
        if not any(k.type=='LEFTMOUSE' for k in km.keymap_items):continue
        ki=km.keymap_items.new('bw.native_events','LEFTMOUSE','PRESS',head=True)
        KEYMAPS.append((km,ki));TOOL_KEYMAPS.add(km.name)


def close_all():
    global HANDLER
    viewport_sketch.close()
    for view in VIEWS.values():view['alive']=False
    VIEWS.clear()
    for _,callback in list(PENDING.values()):
        if bpy.app.timers.is_registered(callback):bpy.app.timers.unregister(callback)
    PENDING.clear()
    if HANDLER:
        bpy.types.SpaceImageEditor.draw_handler_remove(HANDLER,'WINDOW');HANDLER=None


def on_load():
    global RESTORE_PENDING
    close_all()
    RESTORE_PENDING=True


def unregister_ui():
    close_all()
    bpy.types.TEXT_HT_header.remove(draft_header)
    bpy.types.IMAGE_HT_header.remove(sketch_header)
    for km,ki in KEYMAPS:km.keymap_items.remove(ki)
    KEYMAPS.clear()
    TOOL_KEYMAPS.clear()


CLASSES=(BW_OT_native_chat,BW_OT_native_events,BW_OT_native_send,BW_OT_native_choice,BW_MT_native_models,
         BW_MT_native_sessions,BW_OT_native_reference,BW_OT_native_sketch,BW_OT_sketch_attach,BW_PT_sketch,*viewport_sketch.CLASSES)
