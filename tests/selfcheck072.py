"""Native save/session boundaries, invoked inside an isolated GUI fixture only."""
import bpy
from blend_workbench import addon as a,inline_input,native_chat


def input_checks(ck,context,editor,rec,out):
    value='保存前最后一秒的文字：布丁🍮'
    inline_input.api()[2].SetWindowTextW(editor['hwnd'],value)
    # No timer/flush between the last typed characters and saving.
    path=out/'native-draft-save.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(path),check_existing=False)
    ck('save_handler_flushes_last_native_characters',native_chat.draft_for(rec).as_string()==value)
    inline_input.api()[2].SetWindowTextW(editor['hwnd'],'切换前没有丢失的草稿')
    bpy.ops.bw.session(action='NEW')
    ck('session_switch_flushes_original_draft',native_chat.draft_for(rec).as_string()=='切换前没有丢失的草稿')
    new=a.current_session(context,create=True)
    ck('new_session_has_no_previous_draft',new['id']!=rec['id'] and native_chat.draft_for(new).as_string()=='')
    # Restore the fixture's original session for the shared component checks.
    a.R.store.select(a.scene_uid(context.scene),rec['id'])
    native_chat.draft_for(rec).clear();inline_input.api()[2].SetWindowTextW(editor['hwnd'],'');inline_input.flush()
