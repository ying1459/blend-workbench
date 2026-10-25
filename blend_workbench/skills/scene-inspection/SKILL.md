---
name: scene-inspection
description: 场景层级、对象定位和分组变换；改编自 Mixar 公开 Scene Graph 工具说明，适配标准 bpy。
keywords: 场景,层级,检查,选择,移动,摆放,scene,inspect,move
---
<!-- Derived guidance: Copyright 2026 Adeveda Enterprises Private Limited. -->
<!-- Adaptation 2026 Blend Workbench contributors. SPDX-License-Identifier: GPL-3.0-or-later -->

# Scene inspection · Blender adaptation

先读当前 scene 摘要和选中对象，用对象名称作为句柄。先定位少量根节点，再展开相关 children；只在需要整个分组时读 descendants。大场景不输出完整顶点和全图数据。

标准 Blender 映射：
- roots → `[o for o in bpy.context.scene.objects if o.parent is None]`
- children → `bpy.data.objects[name].children`
- descendants → `bpy.data.objects[name].children_recursive`
- ancestors → 沿 `.parent` 回溯；用集合记录已访问节点。
- describe_object → 名称、类型、父级、users_collection、dimensions、matrix_world。

整体搬动一个装配体时，仅变换其根节点；同时移动子对象会产生双重位移。世界空间包围盒用 `matrix_world @ Vector(corner)` 计算，不把本地尺寸当世界坐标。
提交脚本前确认名称存在且对象属于当前 scene。完成后打印实际变换与对象数，供下一轮验证。

这里只提供 bpy 实现，不存在 Mixar 的 run_tool、scene.mixar_scene_graph 或服务器工具。
原始规范完整副本见插件 `references/mixar-scene-graph.md`；来源版本见 THIRD_PARTY_NOTICES.md。
