# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, read-only Windows clipboard image import. Never polls the clipboard."""
import struct
import sys

from .core import WorkbenchError

LIMIT = 32 * 1024 * 1024


def dib_to_bmp(data):
    if len(data) < 40 or len(data) > LIMIT:
        raise WorkbenchError('剪贴板位图为空或超过 32 MB。')
    size, width, height, planes, bits, compression = struct.unpack_from('<IiiHHI', data)
    if size not in (40, 52, 56, 108, 124) or len(data) < size:
        raise WorkbenchError('此剪贴板位图格式暂未支持；请保存为 PNG 后添加。')
    if width <= 0 or not height or width * abs(height) > 32_000_000 or planes != 1 or bits not in (1, 4, 8, 16, 24, 32):
        raise WorkbenchError('剪贴板位图尺寸或色深异常。')
    if compression not in (0, 3, 6):
        raise WorkbenchError('请将剪贴板图片另存为 PNG 后添加。')
    colors = struct.unpack_from('<I', data, 32)[0]
    palette = (colors or (1 << bits)) * 4 if bits <= 8 else colors * 4
    masks = (16 if compression == 6 else 12) if size == 40 and compression in (3, 6) else 0
    offset = size + masks + palette
    stride = ((width * bits + 31) // 32) * 4
    if offset + stride * abs(height) > len(data):
        raise WorkbenchError('剪贴板位图数据不完整。')
    return struct.pack('<2sIHHI', b'BM', len(data)+14, 0, 0, offset+14) + data


def read():
    """Return (extension, bytes) or ('files', paths) after an explicit paste action."""
    if sys.platform != 'win32':
        raise WorkbenchError('当前系统请用添加图片或拖放文件。')
    import ctypes as c
    from ctypes import wintypes as w
    user, kernel = c.windll.user32, c.windll.kernel32
    user.OpenClipboard.argtypes = [w.HWND]
    user.GetClipboardData.argtypes = [w.UINT]
    user.GetClipboardData.restype = w.HANDLE
    user.RegisterClipboardFormatW.argtypes = [w.LPCWSTR]
    kernel.GlobalSize.argtypes = [w.HANDLE]; kernel.GlobalSize.restype = c.c_size_t
    kernel.GlobalLock.argtypes = [w.HANDLE]; kernel.GlobalLock.restype = c.c_void_p
    kernel.GlobalUnlock.argtypes = [w.HANDLE]
    if not user.OpenClipboard(None):
        raise WorkbenchError('剪贴板正在被其他程序使用，请再点一次粘贴图片。')
    try:
        for fmt, ext in ((user.RegisterClipboardFormatW('PNG'), '.png'), (17, '.bmp'), (8, '.bmp')):
            if not user.IsClipboardFormatAvailable(fmt):
                continue
            handle = user.GetClipboardData(fmt)
            size = kernel.GlobalSize(handle) if handle else 0
            if not 0 < size <= LIMIT:
                raise WorkbenchError('剪贴板图片为空或超过 32 MB。')
            pointer = kernel.GlobalLock(handle)
            if not pointer:
                raise WorkbenchError('读取剪贴板图片失败，请重新复制。')
            try: data = c.string_at(pointer, size)
            finally: kernel.GlobalUnlock(handle)
            return ext, dib_to_bmp(data) if ext == '.bmp' else data
        if user.IsClipboardFormatAvailable(15):
            handle = user.GetClipboardData(15)
            query = c.windll.shell32.DragQueryFileW
            query.argtypes = [w.HANDLE, w.UINT, w.LPWSTR, w.UINT]
            paths = []
            for index in range(min(64, query(handle, 0xFFFFFFFF, None, 0))):
                buffer = c.create_unicode_buffer(query(handle, index, None, 0)+1)
                query(handle, index, buffer, len(buffer)); paths.append(buffer.value)
            return 'files', paths
    finally:
        user.CloseClipboard()
    raise WorkbenchError('剪贴板里没有图片；可复制截图、图片或本地图片文件后再粘贴。')
