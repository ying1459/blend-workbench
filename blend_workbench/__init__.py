# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {
    "name": "Blend Workbench · AI 工作台",
    "author": "Blend Workbench contributors",
    "version": (0, 7, 2),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar > AI 工作台",
    "description": "本地建模 Agent、Codex / Claude Code、网页账号生成画布与本地技能",
    "category": "3D View",
}


def register():
    from . import addon
    addon.register()


def unregister():
    from . import addon
    addon.unregister()
