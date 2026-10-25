# SPDX-License-Identifier: GPL-3.0-or-later
"""Draw screen-space instructions directly over the modelling viewport.

The current view is frozen while annotating. Finish bakes the actual viewport
pixels and strokes into one reference image; no geometry or material is edited.
"""
import array
import math

import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from . import vision
from .core import WorkbenchError
from .floating import rect, text

ACTIVE = None
LABEL = '视口草稿标注'
COLORS = [(1., .08, .06, 1.), (1., .72, .03, 1.), (.06, .62, 1., 1.)]


def app():
    from . import addon
    return addon


def source(state):
    window = next((w for w in bpy.context.window_manager.windows if w.as_pointer() == state['window']), None)
    area = next((a for a in window.screen.areas if a.as_pointer() == state['area'] and a.type == 'VIEW_3D'), None) if window else None
    region = next((r for r in area.regions if r.type == 'WINDOW'), None) if area else None
    if not region:
        raise WorkbenchError('标注视口已关闭。')
    return window, area, region


def box(state, region):
    iw, ih = state['image'].size
    scale = min(region.width / iw, region.height / ih)
    w, h = iw * scale, ih * scale
    return (region.width-w)/2, (region.height-h)/2, w, h


def point(state, region, x, y):
    bx, by, w, h = box(state, region)
    return max(0., min(1., (x-bx)/w)), max(0., min(1., (y-by)/h))


def stroke_paths(stroke, width, height):
    pts = [(x*width, y*height) for x, y in stroke['points']]
    if not pts:
        return []
    paths = [pts]
    if stroke['mode'] == 'ARROW' and len(pts) > 1:
        start, end = pts[0], pts[-1]
        paths = [[start, end]]
        dx, dy = end[0]-start[0], end[1]-start[1]
        length = math.hypot(dx, dy)
        if length > 2:
            dx, dy = dx/length, dy/length
            size = min(length*.4, max(12., width*.025))
            paths += [[(end[0]-dx*size-dy*size*.5, end[1]-dy*size+dx*size*.5), end,
                       (end[0]-dx*size+dy*size*.5, end[1]-dy*size-dx*size*.5)]]
    return paths


def draw_stroke(stroke, width, height, x=0, y=0):
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float('viewportSize', gpu.state.viewport_get()[2:])
    shader.uniform_float('lineWidth', max(2., stroke['width']*width))
    shader.uniform_float('color', stroke['color'])
    for path in stroke_paths(stroke, width, height):
        if len(path) == 1:
            path = [path[0], (path[0][0]+.1, path[0][1]+.1)]
        batch_for_shader(shader, 'LINE_STRIP', {'pos': [(x+px, y+py, 0) for px, py in path]}).draw(shader)


def draw():
    state = ACTIVE
    context = bpy.context
    if not state or not context.area or context.area.as_pointer() != state['area'] or context.window.as_pointer() != state['window']:
        return
    try:
        from .native_chat import draw_image
        region = context.region
        x, y, w, h = box(state, region)
        gpu.state.blend_set('ALPHA')
        rect(0, 0, region.width, region.height, (.04, .04, .04, 1))
        draw_image(state['image'], x, y, w, h)
        for stroke in state['strokes']:
            draw_stroke(stroke, w, h, x, y)
        if state['current']:
            draw_stroke(state['current'], w, h, x, y)
        # Kept inside the viewport. This toolbar is not included in the sent image.
        # VIEW_3D can draw its header/tool header over the WINDOW region.
        # Leave those native controls and the left tool shelf unobstructed.
        top = region.height-112
        left = 72 if region.width > 340 else 12
        state['buttons'] = []
        xx, yy = left, top
        buttons = []
        for label, action, bw in [('画笔','PEN',48),('箭头','ARROW',48),('颜色','COLOR',48),
                                   ('撤一笔','UNDO',60),('清空','CLEAR',48),('完成标注','DONE',78),('取消','CANCEL',48)]:
            if xx+bw > region.width-12 and xx != left:
                xx, yy = left, yy-32
            buttons.append((label, action, xx, yy, bw))
            xx += bw+5
        rect(left-8, yy-34, min(region.width-left, 520), top-yy+68, (.05, .065, .085, .96))
        for label, action, xx, by, bw in buttons:
            active = action == state['mode']
            rect(xx, by, bw, 27, (.22,.34,.13,1) if active or action == 'DONE' else (.13,.17,.21,1))
            text(label, xx+7, by+9, 11, state['color'] if action == 'COLOR' else (.89,.92,.95,1))
            state['buttons'].append((xx, by, bw, 27, action))
        text(state.get('notice') or '视口草稿 · 固定视角 · Enter 完成 / Esc 取消', left+1, yy-22, 11, (.79,.86,.93,1))
    finally:
        gpu.state.blend_set('NONE')


def bake(state):
    """Rasterize the exact visible strokes into the captured viewport pixels."""
    from .native_chat import image_reference
    base = state['image']
    w, h = base.size
    pixels = array.array('f', [0]) * (w*h*4)
    base.pixels.foreach_get(pixels)
    for stroke in state['strokes']:
        radius = max(1., stroke['width']*w*.5)
        # Blender image pixels are scene-linear; save() encodes sRGB again.
        color = [c/12.92 if c <= .04045 else ((c+.055)/1.055)**2.4 for c in stroke['color'][:3]]
        for path in stroke_paths(stroke, w, h):
            pairs = list(zip(path, path[1:])) or [(path[0], path[0])]
            for (ax, ay), (bx, by) in pairs:
                dx, dy = bx-ax, by-ay
                length2 = dx*dx+dy*dy
                for yy in range(max(0, math.floor(min(ay,by)-radius-1)), min(h, math.ceil(max(ay,by)+radius+1))):
                    for xx in range(max(0, math.floor(min(ax,bx)-radius-1)), min(w, math.ceil(max(ax,bx)+radius+1))):
                        t = max(0., min(1., ((xx+.5-ax)*dx+(yy+.5-ay)*dy)/length2)) if length2 else 0.
                        distance = math.hypot(xx+.5-ax-t*dx, yy+.5-ay-t*dy)
                        alpha = max(0., min(1., radius+.5-distance))
                        if alpha:
                            pos = (yy*w+xx)*4
                            for c in range(3):
                                pixels[pos+c] = pixels[pos+c]*(1-alpha)+color[c]*alpha
                            pixels[pos+3] = 1.
    image = bpy.data.images.new('BW Viewport Annotation Copy', width=w, height=h, alpha=True)
    try:
        image.colorspace_settings.name = base.colorspace_settings.name
        image.pixels.foreach_set(pixels)
        image.update()
        return image_reference(image, label=LABEL+' · 彩色线条是修改指示，不是模型几何')
    finally:
        bpy.data.images.remove(image)


def finish():
    state = ACTIVE
    if not state:
        return None
    if state['current']:
        state['strokes'].append(state['current']);state['current'] = None
    if not state['strokes']:
        raise WorkbenchError('请先在 3D 视口画标注；Esc 可取消。')
    window, area, region = source(state)
    a = app()
    with bpy.context.temp_override(window=window, area=area, region=region):
        rec = a.current_session(bpy.context, create=True)
        if a.R.busy or rec['id'] != state['session'] or a.scene_uid(bpy.context.scene) != state['scene']:
            raise WorkbenchError('会话或运行状态已变化，请重新标注。')
        images = [im for im in rec.get('images', []) if not im['label'].startswith(LABEL)]
        if len(images) >= 4:
            raise WorkbenchError('请先从聊天区移除一张参考图，再完成标注。')
        item = bake(state)
        # Put the annotation first: the agent reserves two image slots for live observations.
        rec['images'] = [item] + images
        bpy.context.window_manager.bw_state.share_images = True
        a.persist_store()
        a.R.status = '视口标注已加入对话；输入修改要求后发送，Agent 会读取带标注的图片。'
        from . import native_chat
        for view in native_chat.VIEWS.values():
            if view['source_area'] == state['area']:
                view['notice'] = a.R.status
    close()
    return item


def close():
    global ACTIVE
    state, ACTIVE = ACTIVE, None
    if not state:
        return
    if state.get('handler'):
        bpy.types.SpaceView3D.draw_handler_remove(state['handler'], 'WINDOW')
    try:
        window, area, _ = source(state)
        area.header_text_set(None)
        window.cursor_modal_restore()
        area.tag_redraw()
    except (ReferenceError, WorkbenchError):
        pass
    if state.get('timer'):
        bpy.context.window_manager.event_timer_remove(state['timer'])
    if state.get('created_base'):
        try:bpy.data.images.remove(state['image'])
        except ReferenceError:pass


def begin(context):
    global ACTIVE
    if ACTIVE:
        raise WorkbenchError('当前视口正在标注，完成或取消后再新建。')
    a = app()
    if a.R.busy:
        raise WorkbenchError('请先停止当前 Agent，再标注修改位置。')
    if not context.area or context.area.type != 'VIEW_3D':
        raise WorkbenchError('请在建模 3D 视口或其 Agent 聊天区点击草稿。')
    rec = a.current_session(context, create=True)
    existing = {im.get(vision.IMAGE_TAG) for im in bpy.data.images}
    item = vision.capture(context)
    image = vision.find_image(item['id'])
    ACTIVE = {'window':context.window.as_pointer(), 'area':context.area.as_pointer(),
              'scene':a.scene_uid(context.scene), 'session':rec['id'], 'image':image,
              'created_base':item['id'] not in existing, 'strokes':[], 'current':None,
              'mode':'PEN', 'color':COLORS[0], 'color_index':0, 'buttons':[], 'notice':''}
    try:
        ACTIVE['handler'] = bpy.types.SpaceView3D.draw_handler_add(draw, (), 'WINDOW', 'POST_PIXEL')
        ACTIVE['timer'] = context.window_manager.event_timer_add(.3, window=context.window)
        context.window.cursor_modal_set('PAINT_CROSS')
        context.area.tag_redraw()
    except Exception:
        close();raise
    return ACTIVE


class BW_OT_viewport_sketch(bpy.types.Operator):
    bl_idname = 'bw.viewport_sketch'
    bl_label = '视口草稿标注'
    bl_description = '直接在当前 3D 视口画标注；完成后把场景与标注合成图片交给 Agent'

    def invoke(self, context, event):
        try:self.state = begin(context)
        except Exception as exc:self.report({'ERROR'}, str(exc));return {'CANCELLED'}
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        state = ACTIVE
        if not state or state is not self.state:
            return {'CANCELLED'}
        try:
            window, area, region = source(state)
        except WorkbenchError:
            close();return {'CANCELLED'}
        try:
            with context.temp_override(window=window, area=area, region=region):
                rec = app().current_session(bpy.context)
                if app().R.busy or not rec or rec['id'] != state['session'] or app().scene_uid(window.scene) != state['scene']:
                    close();return {'CANCELLED'}
            if event.type == 'TIMER':
                area.tag_redraw();return {'PASS_THROUGH'}
            # Events outside this viewport remain available to chat/send/stop controls.
            x, y = event.mouse_x-region.x, event.mouse_y-region.y
            from .input_scope import pointer_in_region
            inside = context.window == window and pointer_in_region(window,area,event) is not None
            if not inside and not state['current']:
                return {'PASS_THROUGH'}
            if event.value == 'PRESS' and event.type == 'ESC':
                close();return {'CANCELLED'}
            if event.value == 'PRESS' and event.type in {'RET','NUMPAD_ENTER'}:
                finish();return {'FINISHED'}
            if event.value == 'PRESS' and event.type == 'Z' and event.ctrl:
                if state['strokes']:state['strokes'].pop()
            elif event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                for bx, by, w, h, action in state['buttons']:
                    if bx <= x <= bx+w and by <= y <= by+h:
                        if action == 'DONE':finish();return {'FINISHED'}
                        if action == 'CANCEL':close();return {'CANCELLED'}
                        if action == 'UNDO' and state['strokes']:state['strokes'].pop()
                        elif action == 'CLEAR':state['strokes'].clear()
                        elif action == 'COLOR':
                            state['color_index'] = (state['color_index']+1)%len(COLORS)
                            state['color'] = COLORS[state['color_index']]
                        elif action in {'PEN','ARROW'}:state['mode'] = action
                        area.tag_redraw();return {'RUNNING_MODAL'}
                state['notice'] = ''
                state['current'] = {'points':[point(state,region,x,y)], 'color':state['color'],
                                    'width':4/max(1,box(state,region)[2]), 'mode':state['mode']}
            elif event.type == 'MOUSEMOVE' and state['current']:
                pos = point(state,region,x,y)
                current = state['current']
                if current['mode'] == 'ARROW':current['points'] = [current['points'][0],pos]
                elif len(current['points']) < 6000 and math.dist(current['points'][-1],pos) > .001:
                    current['points'].append(pos)
            elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE' and state['current']:
                state['strokes'].append(state['current']);state['current'] = None
            area.tag_redraw()
            return {'RUNNING_MODAL'}
        except Exception as exc:
            if ACTIVE:ACTIVE['notice'] = str(exc)
            self.report({'WARNING'}, str(exc))
            return {'RUNNING_MODAL'}

    def cancel(self, context):
        if ACTIVE is getattr(self, 'state', None):close()


CLASSES = (BW_OT_viewport_sketch,)
