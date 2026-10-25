# SPDX-License-Identifier: GPL-3.0-or-later
"""Provider-neutral image validation and wire blocks. Raw pixels are never put in history JSON."""
import base64
import hashlib
import struct

from .core import WorkbenchError

MAX_IMAGES = 4
MAX_SOURCE = 32 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024
MAX_EDGE = 1536


def dimensions(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        mime = "image/png"
    elif data.startswith(b"\xff\xd8"):
        i, w, h = 2, 0, 0
        while i + 4 <= len(data):
            if data[i] != 255:
                raise WorkbenchError("JPEG 标记损坏。")
            while i < len(data) and data[i] == 255:
                i += 1
            if i >= len(data):
                break
            marker = data[i]
            i += 1
            if marker in {0xd8, 0xd9} or 0xd0 <= marker <= 0xd7:
                continue
            if marker == 0xda or i + 2 > len(data):
                break
            length = int.from_bytes(data[i:i+2], "big")
            if length < 2 or i + length > len(data):
                raise WorkbenchError("JPEG 长度损坏。")
            if marker in {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf} and length >= 8:
                h, w = struct.unpack(">HH", data[i+3:i+7])
                break
            i += length
        mime = "image/jpeg"
    else:
        raise WorkbenchError("请使用 PNG 或 JPEG 参考图。")
    if not w or not h or w * h > 32_000_000 or max(w, h) > 32768:
        raise WorkbenchError("图片尺寸无效或超过 3200 万像素。")
    return mime, w, h


def validate(items):
    if len(items) > MAX_IMAGES:
        raise WorkbenchError("每次最多发送 4 张图片。")
    for item in items:
        data = item.get("data")
        if not isinstance(data, bytes) or len(data) > MAX_IMAGE:
            raise WorkbenchError("单张发送图片超过 4 MB 或内容缺失。")
        mime, w, h = dimensions(data)
        if item.get("mime") != mime or max(w, h) > MAX_EDGE:
            raise WorkbenchError("发送图片未经标准化。")
        if item.get("id") != hashlib.sha256(data).hexdigest():
            raise WorkbenchError("参考图已变更，请重新添加。")
    return items


def data_url(item):
    return "data:" + item["mime"] + ";base64," + base64.b64encode(item["data"]).decode("ascii")


def content(prompt, items, mode):
    validate(items)
    if mode == "RESPONSES":
        result = [{"type": "input_text", "text": prompt}]
        for item in items:
            result += [{"type": "input_text", "text": "Image: " + item["label"]},
                       {"type": "input_image", "image_url": data_url(item), "detail": "auto"}]
    elif mode == "CHAT":
        result = [{"type": "text", "text": prompt}]
        for item in items:
            result += [{"type": "text", "text": "Image: " + item["label"]},
                       {"type": "image_url", "image_url": {"url": data_url(item)}}]
    else:
        result = [{"type": "text", "text": prompt}]
        for item in items:
            result += [{"type": "text", "text": "Image: " + item["label"]},
                       {"type": "image", "source": {"type": "base64", "media_type": item["mime"],
                         "data": base64.b64encode(item["data"]).decode("ascii")}}]
    return result


def metadata(items):
    if not isinstance(items, list) or len(items) > MAX_IMAGES:
        raise ValueError("invalid image list")
    clean = []
    for item in items:
        ident = item["id"]
        if not isinstance(ident, str) or len(ident) != 64 or any(c not in "0123456789abcdef" for c in ident):
            raise ValueError("invalid image id")
        if not isinstance(item["label"], str) or item["kind"] not in {"reference", "viewport"}:
            raise ValueError("invalid image label or kind")
        if any(type(item.get(k)) is not int or not 1 <= item[k] <= MAX_EDGE for k in ("width", "height")):
            raise ValueError("invalid image dimensions")
        clean.append({"id": ident, "label": item["label"][:100], "kind": item["kind"],
                      "width": item["width"], "height": item["height"]})
    return clean

