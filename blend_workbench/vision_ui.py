# SPDX-License-Identifier: GPL-3.0-or-later
"""Reference-image and viewport UI. All operators are explicit, local actions."""
import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import media, vision
from .core import WorkbenchError


def attach(context, item):
    from . import addon as a
    record = a.current_session(context, create=True)
    images = list(record.get("images", []))
    if item["kind"] == "viewport":
        images = [im for im in images if im["kind"] != "viewport"]
    images = [im for im in images if im["id"] != item["id"]]
    if len(images) >= media.MAX_IMAGES:
        raise WorkbenchError("最多保留 4 张发送图片，请先移除一张。")
    record["images"] = images + [item]
    context.window_manager.bw_state.share_images = True
    a.persist_store()
    a.R.status = "已添加 " + item["label"] + "；发送时才会上传到所选模型。"
    return record


class BW_OT_reference(bpy.types.Operator, ImportHelper):
    bl_idname = "bw.reference"
    bl_label = "添加参考图"
    filename_ext = ""
    filter_glob: StringProperty(default="*.png;*.jpg;*.jpeg", options={"HIDDEN"})
    scene_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    session_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        from . import addon as a
        record = a.current_session(context, create=True)
        self.scene_id, self.session_id = a.scene_uid(context.scene), record["id"]
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        from . import addon as a
        try:
            record = a.current_session(context, create=True)
            if self.session_id and (record["id"] != self.session_id or a.scene_uid(context.scene) != self.scene_id):
                raise WorkbenchError("选择文件时会话发生变化，请在目标会话重新添加。")
            if len(record.get("images", [])) >= media.MAX_IMAGES:
                raise WorkbenchError("最多 4 张图片，请先移除一张。")
            item = vision.add_file(bpy.path.abspath(self.filepath))
            attach(context, item)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class BW_OT_capture(bpy.types.Operator):
    bl_idname = "bw.capture"
    bl_label = "截取当前视口"
    bl_description = "只截当前场景的 3D 视口；截图并分析会把图片发送给所选模型"
    analyze: BoolProperty(default=False, options={"SKIP_SAVE"})
    def execute(self, context):
        from . import addon as a
        try:
            if a.R.busy:
                raise WorkbenchError("请先等待当前请求完成。")
            record = a.current_session(context, create=True)
            if len([im for im in record.get("images", []) if im["kind"] != "viewport"]) >= media.MAX_IMAGES:
                raise WorkbenchError("请先为视口截图留出一个图片位置。")
            attach(context, vision.capture(context))
            if self.analyze:
                state = context.window_manager.bw_state
                state.share_images = True
                text = bpy.data.texts.get("BW · 多行输入")
                prompt = (text.as_string() if state.use_text and text else "" if state.use_text else state.prompt).strip()
                a.start_request(context, prompt or "分析刚截取的视口，说明可见造型、比例、材质和构图问题；如附有参考图，请逐项对照，先给出下一步建议，不生成代码。")
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class BW_OT_image(bpy.types.Operator):
    bl_idname = "bw.image"
    bl_label = "查看或移除图片"
    ident: StringProperty(options={"HIDDEN"})
    action: EnumProperty(items=[("VIEW", "预览", ""), ("REMOVE", "不再发送", "")], default="VIEW")
    def execute(self, context):
        from . import addon as a
        record = a.current_session(context)
        if not record:
            return {"CANCELLED"}
        all_images = record.get("images", []) + [im for msg in record["messages"] for im in msg.get("images", [])]
        for step in record.get("workflow", {}).get("steps", []):
            for attempt in step["attempts"]:
                all_images += attempt["before"] + [im for cap in attempt["captures"] for im in cap["images"]]
        for run in record.get('agent_runs', []):
            for step in run['steps']:
                for attempt in step['attempts']:
                    all_images += attempt['before'] + [im for cap in attempt['captures'] for im in cap['images']]
        if not any(im["id"] == self.ident for im in all_images):
            return {"CANCELLED"}
        if self.action == "REMOVE":
            record["images"] = [im for im in record.get("images", []) if im["id"] != self.ident]
            a.persist_store()
            a.R.status = "已从后续发送中移除；历史对话的已打包图片仍保留。"
            return {"FINISHED"}
        image = vision.find_image(self.ident)
        if not image:
            self.report({"ERROR"}, "图片数据缺失，请重新添加。")
            return {"CANCELLED"}
        if context.area and not bpy.app.background:
            try:
                before = set(context.window_manager.windows)
                bpy.ops.screen.area_dupli("EXEC_DEFAULT")
                window = next(w for w in context.window_manager.windows if w not in before)
                area = window.screen.areas[0]
            except (RuntimeError, StopIteration):
                area = context.area
            area.type = "IMAGE_EDITOR"
            area.spaces.active.image = image
        return {"FINISHED"}


def draw_image(layout, item, thumbnail=False, removable=False, thumbnail_scale=4):
    box = layout.box() if thumbnail else layout
    im = vision.find_image(item["id"])
    if thumbnail and im:
        try:
            im.preview_ensure()
            if im.preview and im.preview.icon_id:
                box.template_icon(icon_value=im.preview.icon_id, scale=thumbnail_scale)
        except RuntimeError:
            pass
    row = box.row(align=True)
    op = row.operator("bw.image", text=item["label"][:32], icon="IMAGE_DATA" if im else "ERROR")
    op.ident, op.action = item["id"], "VIEW"
    if removable:
        op = row.operator("bw.image", text="", icon="X")
        op.ident, op.action = item["id"], "REMOVE"
    if thumbnail:
        box.label(text=f'{item["width"]} × {item["height"]} · ' + ("视口截图" if item["kind"] == "viewport" else "参考图"))


def draw_images(layout, context, record):
    from . import addon as a
    box, state = layout.box(), context.window_manager.bw_state
    items = record.get("images", []) if record else []
    box.label(text=f"视觉上下文 · {len(items)} / 4", icon="IMAGE_DATA")
    row = box.row(align=True)
    row.enabled = not a.R.busy
    row.operator("bw.reference", text="参考图", icon="ADD")
    row.operator("bw.capture", text="视口截图", icon="RESTRICT_VIEW_OFF")
    box.operator("bw.viewport_sketch", text="草稿 · 在视口标注", icon="GREASEPENCIL")
    for item in items:
        draw_image(box, item, thumbnail=True, removable=True)
    if items:
        box.prop(state, "share_images")
        box.label(text="已选图片每轮重发；移除后停止发送", icon="INFO")
        a.wrap(box, "仅在发送时上传到当前引擎；图片随 .blend 保存。截图只包含 3D 视口，不包含整个桌面。", context, 3)
    row = box.row()
    row.enabled = not a.R.busy
    row.operator("bw.capture", text="截图并分析", icon="VIEWZOOM").analyze = True


def draw_stream(layout, context, record):
    from . import addon as a
    live = a.R.streams.get(record["id"]) if record else None
    if not live:
        return
    box = layout.box()
    box.label(text=live.get("state", "接收中"), icon="TIME")
    a.wrap(box, live.get("provider", "") + " · " + (live.get("model") or "默认模型"), context, 2)
    reply = live.get("reply") or "正在连接 / 等待文字…"
    a.wrap(box, ("… " + reply[-800:]) if len(reply) > 800 else reply, context, 12)
    if live.get("code_chars"):
        box.label(text=f'脚本生成中 · {live["code_chars"]} 字符', icon="TEXT")
    box.label(text=f'已接收 {live.get("received", 0)} 字符 · {live.get("events", 0)} 次更新')
    box.operator("bw.text", text="完整流式草稿", icon="TEXT").name = "BW · 流式草稿 · " + record["id"][:8]


CLASSES = (BW_OT_reference, BW_OT_capture, BW_OT_image)

