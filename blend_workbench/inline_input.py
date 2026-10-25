# SPDX-License-Identifier: GPL-3.0-or-later
"""An IME-aware multiline *child* of Blender's own Windows window.

Only our EDIT control is subclassed for input. No keyboard hook, global modal,
clipboard polling, foreign-window embedding or replacement of Blender's WndProc.
Callbacks enqueue actions; bpy is touched exclusively by the main-thread pump.
"""
import os
from collections import deque

EDITORS = {}
PARENTS = {}
ACTIONS = deque()
API = None
DROP_API = None


def drop_api():
    global DROP_API
    if DROP_API is None:
        c,w,*_=api();dll=c.WinDLL('shell32',use_last_error=True)
        dll.DragAcceptFiles.argtypes=[w.HWND,w.BOOL];dll.DragAcceptFiles.restype=None
        dll.DragQueryFileW.argtypes=[w.HANDLE,w.UINT,w.LPWSTR,w.UINT];dll.DragQueryFileW.restype=w.UINT
        dll.DragFinish.argtypes=[w.HANDLE];dll.DragFinish.restype=None
        DROP_API=dll
    return DROP_API


def api():
    global API
    if API is not None:
        return API
    if os.name != 'nt':
        return None
    import ctypes as c
    from ctypes import wintypes as w
    u=c.WinDLL('user32',use_last_error=True)
    g=c.WinDLL('gdi32',use_last_error=True)
    cc=c.WinDLL('comctl32',use_last_error=True)
    k=c.WinDLL('kernel32',use_last_error=True)
    result=c.c_ssize_t; param=c.c_size_t
    callback=c.WINFUNCTYPE(result,w.HWND,w.UINT,param,result,param,param)
    def sig(dll,name,restype,args):
        f=getattr(dll,name);f.restype=restype;f.argtypes=args;return f
    sig(u,'CreateWindowExW',w.HWND,[w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,c.c_void_p])
    sig(u,'DestroyWindow',w.BOOL,[w.HWND])
    sig(u,'GetActiveWindow',w.HWND,[])
    sig(u,'GetFocus',w.HWND,[])
    sig(u,'SetFocus',w.HWND,[w.HWND])
    sig(u,'GetWindowThreadProcessId',w.DWORD,[w.HWND,c.POINTER(w.DWORD)])
    sig(u,'GetClientRect',w.BOOL,[w.HWND,c.POINTER(w.RECT)])
    sig(u,'SetWindowPos',w.BOOL,[w.HWND,w.HWND,c.c_int,c.c_int,c.c_int,c.c_int,w.UINT])
    sig(u,'ShowWindow',w.BOOL,[w.HWND,c.c_int])
    sig(u,'IsWindow',w.BOOL,[w.HWND])
    sig(u,'IsWindowVisible',w.BOOL,[w.HWND])
    sig(u,'GetWindowTextLengthW',c.c_int,[w.HWND])
    sig(u,'GetWindowTextW',c.c_int,[w.HWND,w.LPWSTR,c.c_int])
    sig(u,'SetWindowTextW',w.BOOL,[w.HWND,w.LPCWSTR])
    sig(u,'SendMessageW',result,[w.HWND,w.UINT,param,result])
    sig(u,'GetKeyState',c.c_short,[c.c_int])
    sig(u,'GetWindowLongPtrW',result,[w.HWND,c.c_int])
    sig(u,'SetWindowLongPtrW',result,[w.HWND,c.c_int,result])
    sig(u,'IsClipboardFormatAvailable',w.BOOL,[w.UINT])
    sig(cc,'SetWindowSubclass',w.BOOL,[w.HWND,callback,param,param])
    sig(cc,'RemoveWindowSubclass',w.BOOL,[w.HWND,callback,param])
    sig(cc,'DefSubclassProc',result,[w.HWND,w.UINT,param,result])
    sig(g,'CreateSolidBrush',w.HBRUSH,[w.DWORD])
    sig(g,'SetBkColor',w.DWORD,[w.HDC,w.DWORD])
    sig(g,'SetTextColor',w.DWORD,[w.HDC,w.DWORD])
    sig(g,'DeleteObject',w.BOOL,[w.HGDIOBJ])
    sig(g,'CreateFontW',w.HFONT,[c.c_int,c.c_int,c.c_int,c.c_int,c.c_int,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.LPCWSTR])
    sig(k,'GetCurrentThreadId',w.DWORD,[])
    API=(c,w,u,g,cc,k,callback)
    return API


def get_text(editor):
    c,w,u,*_=api()
    n=min(65536,u.GetWindowTextLengthW(editor['hwnd']))
    buf=c.create_unicode_buffer(n+1)
    u.GetWindowTextW(editor['hwnd'],buf,n+1)
    return buf.value.replace('\r\n','\n')


def sync(editor):
    from . import addon as a, native_chat
    rec=a.R.store.sessions.get(editor['session'])
    if not rec:return
    value=get_text(editor)
    draft=native_chat.draft_for(rec)
    if value!=editor['last']:
        draft.clear();draft.write(value);editor['last']=value
    elif draft.as_string()!=value:
        value=draft.as_string()
        api()[2].SetWindowTextW(editor['hwnd'],value.replace('\n','\r\n'))
        editor['last']=value


def flush():
    for editor in list(EDITORS.values()):
        if api()[2].IsWindow(editor['hwnd']):sync(editor)


def destroy(key,sync_data=True):
    editor=EDITORS.pop(key,None)
    if not editor:return
    c,w,u,g,cc,k,callback=api()
    hwnd,parent=editor['hwnd'],editor['parent']
    if u.IsWindow(hwnd):
        if sync_data:sync(editor)
        if u.GetFocus()==hwnd:u.SetFocus(parent)
        cc.RemoveWindowSubclass(hwnd,editor['child_cb'],editor['id'])
        u.DestroyWindow(hwnd)
    if u.IsWindow(parent):
        cc.RemoveWindowSubclass(parent,editor['parent_cb'],editor['id'])
        # Do not discard style changes made by Blender or another add-on.
        if not any(e['parent']==parent for e in EDITORS.values()):
            if not PARENTS.pop(parent,True):u.SetWindowLongPtrW(parent,-16,u.GetWindowLongPtrW(parent,-16)&~0x02000000)
    g.DeleteObject(editor['font']);g.DeleteObject(editor['brush'])


def close_all(sync_data=True):
    for key in list(EDITORS):destroy(key,sync_data=sync_data)
    ACTIONS.clear()


def hide_all():
    if not EDITORS:return
    u=api()[2]
    for editor in EDITORS.values():
        sync(editor)
        if u.GetFocus()==editor['hwnd']:u.SetFocus(editor['parent'])
        u.ShowWindow(editor['hwnd'],0)


def active(key):
    e=EDITORS.get(key)
    return bool(e and api()[2].IsWindowVisible(e['hwnd']))


def focus(context,panel):
    """Called only by an explicit click in this Blender viewport's composer."""
    from . import addon as a, native_chat
    from .core import WorkbenchError
    if api() is None:return False
    c,w,u,g,cc,k,callback=api()
    key=(context.window.as_pointer(),context.area.as_pointer())
    rec=a.current_session(context,create=True)
    old=EDITORS.get(key)
    if old and old['session']!=rec['id']:destroy(key)
    if key not in EDITORS:
        parent=u.GetActiveWindow();pid=w.DWORD()
        thread=u.GetWindowThreadProcessId(parent,c.byref(pid)) if parent else 0
        if pid.value!=os.getpid() or thread!=k.GetCurrentThreadId():
            raise WorkbenchError('请先点一下当前 Blender 窗口，再点击聊天输入。')
        if 'input_rect' not in panel:return False
        style=u.GetWindowLongPtrW(parent,-16)
        PARENTS.setdefault(parent,bool(style&0x02000000))
        u.SetWindowLongPtrW(parent,-16,style|0x02000000)  # WS_CLIPCHILDREN
        value=native_chat.draft_for(rec).as_string()
        hwnd=u.CreateWindowExW(0,'EDIT',value.replace('\n','\r\n'),
            0x40000000|0x10000000|0x0004|0x0040|0x1000,0,0,1,1,parent,None,None,None)
        if not hwnd:
            if not style&0x02000000:u.SetWindowLongPtrW(parent,-16,style)
            if not any(e['parent']==parent for e in EDITORS.values()):PARENTS.pop(parent,None)
            raise WorkbenchError('内嵌输入框创建失败：'+str(c.get_last_error()))
        font=g.CreateFontW(-17,0,0,0,400,0,0,0,1,0,0,5,0,'Microsoft YaHei UI')
        brush=g.CreateSolidBrush(0x201A17)
        editor={'hwnd':hwnd,'parent':parent,'session':rec['id'],'last':value,
                'key':key,'id':id(panel),'font':font,'brush':brush,'ime':False,
                'had_clip':bool(style&0x02000000),'position':None}
        @callback
        def child_proc(h,msg,wp,lp,ident,ref):
            try:
                if msg==0x0233:  # Explicit file drop on this EDIT, not a global listener.
                    dll=drop_api();paths=[]
                    try:
                        count=dll.DragQueryFileW(wp,0xffffffff,None,0)
                        if count<=16:
                            for index in range(count):
                                size=dll.DragQueryFileW(wp,index,None,0)
                                if size>32767:continue
                                value=c.create_unicode_buffer(size+1);dll.DragQueryFileW(wp,index,value,size+1);paths.append(value.value)
                    finally:dll.DragFinish(wp)
                    ACTIONS.append((key,('drop',paths)));return 0
                elif msg==0x010D:editor['ime']=True
                elif msg==0x010E:editor['ime']=False
                elif msg==0x0008:
                    # GPU popovers and menus belong to the parent. A native child
                    # must not cover them after the user clicks out of the editor.
                    u.ShowWindow(h,0)
                elif msg==0x0100 and not editor['ime']:
                    ctrl=bool(u.GetKeyState(0x11)&0x8000)
                    if ctrl and wp in (0x0D,0x53) and not (u.GetKeyState(0x12)&0x8000):
                        if not lp&(1<<30):
                            action='send' if wp==0x0D else 'save_as' if u.GetKeyState(0x10)&0x8000 else 'save'
                            ACTIONS.append((key,action))
                        return 0
                    if wp==0x1B:u.SetFocus(parent);return 0
                    if wp==0x41 and ctrl:u.SendMessageW(h,0x00B1,0,-1);return 0
                    if wp==0x56 and ctrl and not u.IsClipboardFormatAvailable(13) and (
                        u.IsClipboardFormatAvailable(8) or u.IsClipboardFormatAvailable(17) or u.IsClipboardFormatAvailable(15)):
                        ACTIONS.append((key,'paste'));return 0
                elif msg==0x0102 and wp in (10,19,27):return 0
            except Exception:pass
            return cc.DefSubclassProc(h,msg,wp,lp)
        @callback
        def parent_proc(h,msg,wp,lp,ident,ref):
            try:
                if msg==0x0133 and lp==hwnd:  # WM_CTLCOLOREDIT, our child only
                    g.SetBkColor(wp,0x201A17);g.SetTextColor(wp,0xF5E8DD);return brush
                if msg in (0x0201,0x0204,0x0207) and u.GetFocus()==hwnd:u.SetFocus(parent)
            except Exception:pass
            return cc.DefSubclassProc(h,msg,wp,lp)
        editor['child_cb']=child_proc;editor['parent_cb']=parent_proc
        EDITORS[key]=editor
        if not (cc.SetWindowSubclass(hwnd,child_proc,editor['id'],0) and cc.SetWindowSubclass(parent,parent_proc,editor['id'],0)):
            destroy(key);raise WorkbenchError('内嵌输入初始化失败，请重开悬浮聊天。')
        u.SendMessageW(hwnd,0x0030,font,1)  # WM_SETFONT
        u.SendMessageW(hwnd,0x00C5,65536,0)  # EM_SETLIMITTEXT
        u.SendMessageW(hwnd,0x00D3,3,(7<<16)|7)  # EM_SETMARGINS
        drop_api().DragAcceptFiles(hwnd,True)
    position(context,panel,EDITORS[key])
    u.ShowWindow(EDITORS[key]['hwnd'],5)
    u.SetFocus(EDITORS[key]['hwnd'])
    return True


def position(context,panel,editor):
    c,w,u,*_=api();rc=w.RECT()
    u.GetClientRect(editor['parent'],c.byref(rc))
    sx=rc.right/max(1,context.window.width);sy=rc.bottom/max(1,context.window.height)
    region=next(r for r in context.area.regions if r.type=='WINDOW')
    x,y,width,height=panel['input_rect']
    pos=(int((region.x+x)*sx),int(rc.bottom-(region.y+y+height)*sy),max(30,int(width*sx)),max(24,int(height*sy)))
    if pos!=editor['position']:
        u.SetWindowPos(editor['hwnd'],0,*pos,0x0010);editor['position']=pos


def pump():
    if not EDITORS and not ACTIONS:return
    import bpy
    from . import floating, viewport_sketch, composer, addon as a
    u=api()[2]
    valid={(w.as_pointer(),ar.as_pointer()):(w,ar) for w in bpy.context.window_manager.windows
           for ar in w.screen.areas if ar.type=='VIEW_3D'}
    for key,e in list(EDITORS.items()):
        panel=floating.PANELS.get(key)
        if key not in valid or not panel or not u.IsWindow(e['hwnd']):destroy(key);continue
        window,area=valid[key]
        with bpy.context.temp_override(window=window,area=area):
            rec=a.current_session(bpy.context,create=True)
            if rec['id']!=e['session']:destroy(key);continue
            sync(e)
            if viewport_sketch.ACTIVE or panel.get('editing') or not panel.get('input_rect'):
                if u.GetFocus()==e['hwnd']:u.SetFocus(e['parent'])
                u.ShowWindow(e['hwnd'],0)
            elif panel.get('input_rect'):
                position(bpy.context,panel,e)
    while ACTIONS:
        key,action=ACTIONS.popleft()
        if key not in EDITORS or key not in valid:continue
        window,area=valid[key]
        try:
            with bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
                if action=='send':composer.send(bpy.context)
                elif action in {'save','save_as'}:
                    flush();hide_all()
                    op=bpy.ops.wm.save_as_mainfile if action=='save_as' else bpy.ops.wm.save_mainfile
                    op('INVOKE_DEFAULT')
                elif action=='paste':bpy.ops.bw.paste_image()
                elif isinstance(action,tuple) and action[0]=='drop':
                    from . import attachments
                    from types import SimpleNamespace
                    target=SimpleNamespace(tree_name='');attachments.bind(target,bpy.context)
                    attachments.receive(target,bpy.context,action[1])
        except Exception as exc:a.R.status=str(exc)
