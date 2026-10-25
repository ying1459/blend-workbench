# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread-only Blender image packing and real viewport capture."""
import hashlib
from pathlib import Path
import tempfile

import bpy

from . import media
from .core import WorkbenchError

IMAGE_TAG = "_bw_image_sha256"
MAX_PACKED = 64 * 1024 * 1024


def find_image(ident):
    return next((im for im in bpy.data.images if im.get(IMAGE_TAG) == ident and im.packed_file), None)


def add_file(path, kind="reference", label=None):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > media.MAX_SOURCE:
        raise WorkbenchError("参考图不存在或超过 32 MB。")
    media.dimensions(path.read_bytes())
    im = bpy.data.images.load(str(path), check_existing=False)
    keep = False
    try:
        w, h = im.size
        if not w or not h or w * h > 32_000_000:
            raise WorkbenchError("图片解码失败或尺寸过大。")
        scale = min(1, media.MAX_EDGE / max(w, h))
        if scale < 1:
            im.scale(max(1, round(w * scale)), max(1, round(h * scale)))
        with tempfile.TemporaryDirectory(prefix="bw-image-") as temp:
            output = Path(temp) / "image.png"
            im.filepath_raw = str(output)
            im.file_format = "PNG"
            im.save()
            data = output.read_bytes()
            if len(data) > media.MAX_IMAGE:
                raise WorkbenchError("标准化图片超过 4 MB，请缩小尺寸。")
            ident = hashlib.sha256(data).hexdigest()
            existing = find_image(ident)
            if existing:
                return {"id": ident, "label": (label or path.name)[:100], "kind": kind,
                        "width": existing.size[0], "height": existing.size[1]}
            total = sum(x.packed_file.size for x in bpy.data.images if x.get(IMAGE_TAG) and x.packed_file)
            if total + len(data) > MAX_PACKED:
                raise WorkbenchError("此项目的对话图片已超过 64 MB；请另存项目并整理图片数据。")
            im.pack(data=data, data_len=len(data))
        im[IMAGE_TAG] = ident
        im.name = "BW Image · " + ident[:16]
        im.filepath_raw = "//bw-images/" + ident + ".png"
        im.use_fake_user = True
        keep = True
        return {"id": ident, "label": (label or path.name)[:100], "kind": kind,
                "width": im.size[0], "height": im.size[1]}
    finally:
        if not keep:
            bpy.data.images.remove(im)


def wire_images(items):
    result = []
    for item in media.metadata(items):
        im = find_image(item["id"])
        if not im:
            raise WorkbenchError("图片数据缺失：" + item["label"] + "；请移除或重新添加。")
        data = bytes(im.packed_file.data)
        result.append({**item, "mime": "image/png", "data": data})
    return media.validate(result)


def _render_viewport():
    return bpy.ops.render.opengl(write_still=True, view_context=True)


def capture(context):
    if bpy.app.background:
        raise WorkbenchError("视口截图需要 Blender 图形窗口。")
    window = context.window
    if not window or window.scene != context.scene:
        raise WorkbenchError("请在目标场景的 3D 视口内截图。")
    areas = list(window.screen.areas)
    area = context.area if context.area and context.area.type == "VIEW_3D" else next((a for a in areas if a.type == "VIEW_3D"), None)
    region = next((r for r in area.regions if r.type == "WINDOW"), None) if area else None
    if not region or not region.width or not region.height:
        raise WorkbenchError("当前窗口没有可截图的 3D 视口。")
    scene, render = context.scene, context.scene.render
    settings = render.image_settings
    saved = {k: getattr(render, k) for k in ("filepath", "resolution_x", "resolution_y", "resolution_percentage", "use_file_extension")}
    image_saved = {k: getattr(settings, k) for k in ("file_format", "color_mode", "color_depth")}
    media_type = getattr(settings, "media_type", None)
    try:
        with tempfile.TemporaryDirectory(prefix="bw-viewport-") as temp:
            path = Path(temp) / "viewport.png"
            ratio = min(1, media.MAX_EDGE / max(region.width, region.height))
            render.filepath = str(path)
            render.resolution_x, render.resolution_y = max(4, round(region.width * ratio)), max(4, round(region.height * ratio))
            render.resolution_percentage = 100
            render.use_file_extension = True
            if media_type is not None:
                settings.media_type = "IMAGE"
            settings.file_format, settings.color_mode, settings.color_depth = "PNG", "RGBA", "8"
            with context.temp_override(window=window, area=area, region=region):
                result = _render_viewport()
            if "FINISHED" not in result or not path.is_file():
                raise WorkbenchError("视口截图未完成。")
            return add_file(path, "viewport", "视口 · " + scene.name)
    finally:
        for key, value in saved.items():
            setattr(render, key, value)
        if media_type is not None:
            settings.media_type = media_type
        for key, value in image_saved.items():
            setattr(settings, key, value)

