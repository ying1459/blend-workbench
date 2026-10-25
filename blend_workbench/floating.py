# SPDX-License-Identifier: GPL-3.0-or-later
"""Bottom-centred chat island with passive drawing and scoped one-shot input."""
import math
import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader

PANELS={}
HANDLER=None
KEYMAPS=[]
TOOL_KEYMAPS=set()


def rect(x,y,w,h,color):
    shader=gpu.shader.from_builtin('UNIFORM_COLOR')
    batch=batch_for_shader(shader,'TRI_FAN',{'pos':[(x,y),(x+w,y),(x+w,y+h),(x,y+h)]})
    shader.bind();shader.uniform_float('color',color);batch.draw(shader)


def rounded(x,y,w,h,color,r=12):
    r=min(r,w/2,h/2);points=[]
    for cx,cy,start in ((x+r,y+r,180),(x+w-r,y+r,270),(x+w-r,y+h-r,0),(x+r,y+h-r,90)):
        points += [(cx+r*math.cos(math.radians(start+a)),cy+r*math.sin(math.radians(start+a))) for a in range(0,91,15)]
    shader=gpu.shader.from_builtin('UNIFORM_COLOR');batch=batch_for_shader(shader,'TRI_FAN',{'pos':points})
    shader.bind();shader.uniform_float('color',color);batch.draw(shader)


def text(value,x,y,size=13,color=(.87,.89,.92,1)):
    blf.size(0,size);blf.color(0,*color);blf.position(0,x,y,0);blf.draw(0,str(value))


def lines(value,width,size=13,limit=6):
    blf.size(0,size);output=[];line=''
    for c in str(value):
        if c=='\n' or blf.dimensions(0,line+c)[0]>width:
            output.append(line);line='' if c=='\n' else c
            if len(output)>=limit:return output[:-1]+[output[-1]+'…']
        else:line+=c
    if line:output.append(line)
    return output[:limit]


def panel_for(context):
    if context.window and context.area:return PANELS.get((context.window.as_pointer(),context.area.as_pointer()))


def close_all(sync_data=True):
    global HANDLER
    from . import inline_input
    inline_input.close_all(sync_data=sync_data)
    PANELS.clear()
    if HANDLER:
        bpy.types.SpaceView3D.draw_handler_remove(HANDLER,'WINDOW');HANDLER=None


def draw_overlay():
    from . import addon as a, native_chat, vision, viewport_sketch, inline_input, chat_layout
    context=bpy.context;panel=panel_for(context)
    if not panel or panel.get('editing') or viewport_sketch.ACTIVE:return
    try:
        region=context.region;rec=a.current_session(context,create=True)
        left=max(16,next((r.width for r in context.area.regions if r.type=='TOOLS'),0)+12)
        side=next((r.width for r in context.area.regions if r.type=='UI' and context.space_data.show_region_ui),0)
        items=rec.get('images',[])
        geo=chat_layout.geometry(region.width,region.height,left,side,panel,len(items))
        x,y,w,h=(geo[k] for k in ('x','y','w','h'))
        panel['hit']=(x,y,w,h);panel['buttons']=[]
        panel.pop('input_rect',None)
        gpu.state.blend_set('ALPHA')
        rounded(x-1,y-1,w+2,h+2,(.28,.30,.35,.9),18)
        rounded(x,y,w,h,(.065,.070,.085,.97),17)
        def button(label,bx,by,bw,action,payload=None,accent=False):
            rounded(bx,by,bw,28,(.19,.27,.42,1) if accent else (.115,.13,.16,1),9)
            text(label,bx+10,by+9,12,(.78,.87,1,1) if accent else (.83,.85,.90,1))
            panel['buttons'].append((bx,by,bw,28,action,payload))
        if geo['tiny']:
            if w<90:panel['hit']=(x,y,0,0);return
            button('聊天',x+8,y+10,max(42,min(70,w-48)),'history',accent=True)
            if w>200:button('生成画布',x+88,y+10,90,'canvas')
            if w>110:button('×',x+w-36,y+10,28,'close')
            panel['drag_hit']=(x,y,0,0)
            return
        button('Agent',x+14,y+h-40,64,'expand',accent=True)
        button('生成画布',x+94,y+h-40,90,'canvas')
        if w>540:button('对话记录',x+192,y+h-40,90,'history')
        if w>360:button('新对话',x+w-122,y+h-40,73,'new')
        button('×',x+w-40,y+h-40,28,'close')
        panel['drag_hit']=(x+290,y+h-42,max(0,w-424),34)
        if panel['expanded']:
            live=a.R.streams.get(rec['id'])
            messages=[m for m in rec['messages'] if m['role']!='system']
            if live:messages.append({'role':'assistant','content':live.get('reply') or '正在读取场景并准备操作…'})
            offset=min(panel['scroll'],max(0,len(messages)-1))
            selected=messages[max(0,len(messages)-2-offset):len(messages)-offset]
            yy=y+h-69
            if not selected:
                text('把想法变成模型。',x+22,yy,17,(.89,.91,.96,1));yy-=27
                for line in lines('发出要求，Agent 会执行、截图检查，再继续修改。',w-48,13,2):
                    text(line,x+22,yy,13,(.58,.64,.74,1));yy-=21
            for m in selected:
                if yy<geo['history_bottom']+18:break
                text('你' if m['role']=='user' else 'AGENT',x+22,yy,10,(.54,.70,.91,1));yy-=21
                for line in lines(m['content'].split(chr(96)*3+'python')[0],w-48,13,3 if m['role']=='assistant' else 1):
                    if yy<geo['history_bottom']:break
                    text(line,x+22,yy,13);yy-=20
                yy-=8
        status=a.R.task.get('kind','工作中') if a.R.busy else a.R.status
        text(lines(status,w-48,11,1)[0] if status else '就绪',x+22,geo['status_y'],11,(.55,.63,.76,1))
        draft=native_chat.draft_for(rec).as_string()
        rounded(*geo['body'],(.09,.10,.125,1),12)
        for index,item in enumerate(items[:3]):
            im=vision.find_image(item['id']);bx=x+22+index*66;by=geo['thumb_y']
            if im:
                iw,ih=im.size;factor=min(54/max(1,iw),45/max(1,ih))
                native_chat.draw_image(im,bx+(54-iw*factor)/2,by+(45-ih*factor)/2,iw*factor,ih*factor)
                panel['buttons'].append((bx,by,54,45,'preview',item['id']))
                button('×',bx+36,by-22,22,'remove',item['id'])
        panel['input_rect']=geo['input']
        textx,texty,textw,texth=geo['input']
        if not inline_input.active((context.window.as_pointer(),context.area.as_pointer())):
            for index,line in enumerate(lines(draft or '输入建模要求…',textw,14,3)):
                text(line,textx,texty+52-index*22,14,(.87,.90,.96,1) if draft else (.54,.60,.72,1))
        panel['buttons'].insert(0,(*geo['input'],'input',None))
        p=a.prefs(context);model=getattr(p,a.model_field(p.provider)) or '选择模型'
        if not geo['compact']:
            button('附图',x+14,y+14,55,'attach')
            button('粘贴',x+75,y+14,55,'paste')
            button('草稿',x+136,y+14,55,'sketch')
            mw=max(68,min(215,w-370))
            button(lines(model,mw-20,11,1)[0],x+199,y+14,mw,'models')
            button('停止' if a.R.busy else '撤销',x+w-151,y+14,60,'stop' if a.R.busy else 'undo')
            button('追加' if a.R.agent else '发送 ↑',x+w-83,y+14,69,'send',accent=True)
        else:
            bw=(w-44)/5
            for index,(label,action) in enumerate((('附图','attach'),('粘贴','paste'),('草稿','sketch'),('截图','capture'),('模型','models'))):
                button(label,x+14+index*(bw+4),y+59,bw,action)
            button('停止' if a.R.busy else '撤销',x+14,y+14,60,'stop' if a.R.busy else 'undo')
            if w>320:text('Ctrl+Enter 发送',x+84,y+23,10,(.55,.63,.76,1))
            button('追加' if a.R.agent else '发送 ↑',x+w-94,y+14,80,'send',accent=True)
    except Exception as exc:panel['notice']=str(exc)
    finally:gpu.state.blend_set('NONE')


def dispatch(context,panel,action,payload):
    from . import composer, inline_input
    inline_input.flush()
    if action=='close':
        key=(context.window.as_pointer(),context.area.as_pointer())
        inline_input.destroy(key);PANELS.pop(key,None)
    elif action=='expand':panel['expanded']=not panel['expanded']
    elif action=='input':bpy.ops.bw.compose('INVOKE_DEFAULT')
    elif action=='attach':bpy.ops.bw.add_images('INVOKE_DEFAULT')
    elif action=='paste':bpy.ops.bw.paste_image()
    elif action=='models':bpy.ops.wm.call_menu(name='BW_MT_native_models')
    elif action=='preview':bpy.ops.bw.preview_image('INVOKE_DEFAULT',ident=payload)
    elif action=='send':composer.send(context)
    else:bpy.ops.bw.composer_action(action=action.upper(),ident=payload or '')


class BW_OT_floating(bpy.types.Operator):
    bl_idname='bw.floating';bl_label='悬浮聊天';bl_description='在当前 3D 视口底部打开聊天框；不占用全局键盘和鼠标'
    def execute(self,context):
        global HANDLER
        from . import inline_input
        if not context.area or context.area.type!='VIEW_3D':return {'CANCELLED'}
        key=(context.window.as_pointer(),context.area.as_pointer())
        if key in PANELS:inline_input.destroy(key);PANELS.pop(key)
        else:PANELS[key]={'x':None,'y':38,'expanded':True,'scroll':0,'buttons':[]}
        if HANDLER is None:HANDLER=bpy.types.SpaceView3D.draw_handler_add(draw_overlay,(),'WINDOW','POST_PIXEL')
        ensure_tool_bindings();context.area.tag_redraw()
        return {'FINISHED'}
    def invoke(self,context,event):return self.execute(context)


class BW_OT_floating_events(bpy.types.Operator):
    bl_idname='bw.floating_events';bl_label='悬浮聊天点击';bl_options={'INTERNAL'}
    @classmethod
    def poll(cls,context):return bool(context.area and context.area.type=='VIEW_3D' and context.region and context.region.type=='WINDOW' and panel_for(context))
    def invoke(self,context,event):
        from .input_scope import pointer_in_region
        from . import viewport_sketch
        if viewport_sketch.ACTIVE:return {'PASS_THROUGH'}
        panel=panel_for(context);point=pointer_in_region(context.window,context.area,event)
        if not panel or not point or 'hit' not in panel:return {'PASS_THROUGH'}
        mx,my=point;x,y,w,h=panel['hit']
        if not (x<=mx<=x+w and y<=my<=y+h):return {'PASS_THROUGH'}
        if event.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:panel['scroll']=max(0,panel['scroll']+(1 if event.type=='WHEELUPMOUSE' else -1))
        elif event.type=='V' and event.ctrl:bpy.ops.bw.paste_image()
        elif event.type=='LEFTMOUSE':
            for bx,by,bw,bh,action,payload in reversed(panel['buttons']):
                if bx<=mx<=bx+bw and by<=my<=by+bh:
                    try:dispatch(context,panel,action,payload)
                    except Exception as exc:
                        from . import addon as a
                        a.R.status=str(exc);self.report({'WARNING'},str(exc))
                    context.area.tag_redraw();return {'FINISHED'}
            bx,by,bw,bh=panel['drag_hit']
            if bx<=mx<=bx+bw and by<=my<=by+bh:return bpy.ops.bw.floating_drag('INVOKE_DEFAULT')
        context.area.tag_redraw();return {'FINISHED'}


class BW_OT_floating_drag(bpy.types.Operator):
    bl_idname='bw.floating_drag';bl_label='移动悬浮聊天';bl_options={'INTERNAL'}
    def invoke(self,context,event):
        self.panel=panel_for(context);self.area=context.area
        if not self.panel:return {'CANCELLED'}
        self.start=(event.mouse_x,event.mouse_y);self.position=self.panel['hit'][:2]
        context.window_manager.modal_handler_add(self);return {'RUNNING_MODAL'}
    def modal(self,context,event):
        if event.type in {'ESC','RIGHTMOUSE'}:return {'CANCELLED'}
        if event.type=='LEFTMOUSE' and event.value=='RELEASE':return {'FINISHED'}
        if event.type=='MOUSEMOVE':
            self.panel['x']=self.position[0]+event.mouse_x-self.start[0]
            self.panel['y']=self.position[1]+event.mouse_y-self.start[1]
            self.area.tag_redraw();return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}


def ensure_tool_bindings():
    if not PANELS:return
    config=bpy.context.window_manager.keyconfigs.default
    if not config:return
    for km in config.keymaps:
        if not km.name.startswith('3D View Tool:') or km.name in TOOL_KEYMAPS:continue
        if not any(k.type=='LEFTMOUSE' for k in km.keymap_items):continue
        key=km.keymap_items.new('bw.floating_events','LEFTMOUSE','PRESS',head=True)
        KEYMAPS.append((km,key));TOOL_KEYMAPS.add(km.name)


def pump():
    from . import inline_input
    inline_input.pump()
    if not PANELS:return
    valid={(w.as_pointer(),ar.as_pointer()):ar for w in bpy.context.window_manager.windows for ar in w.screen.areas if ar.type=='VIEW_3D'}
    for key in list(PANELS):
        if key not in valid:PANELS.pop(key)
        else:valid[key].tag_redraw()
    ensure_tool_bindings()


def register_ui():
    config=bpy.context.window_manager.keyconfigs.addon
    if not config:return
    km=config.keymaps.new(name='3D View',space_type='VIEW_3D',region_type='WINDOW')
    for event in ('LEFTMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE'):
        key=km.keymap_items.new('bw.floating_events',event,'PRESS',head=True);KEYMAPS.append((km,key))
    key=km.keymap_items.new('bw.floating_events','V','PRESS',ctrl=True,head=True);KEYMAPS.append((km,key))


def unregister_ui():
    close_all()
    for km,key in KEYMAPS:km.keymap_items.remove(key)
    KEYMAPS.clear();TOOL_KEYMAPS.clear()


CLASSES=(BW_OT_floating,BW_OT_floating_events,BW_OT_floating_drag)
