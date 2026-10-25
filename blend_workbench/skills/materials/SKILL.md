---
name: materials
description: 标准 Blender PBR 材质与贴图连接；本插件原创技能，并非 Mixar 原版。
keywords: 材质,纹理,贴图,金属,玻璃,material,texture,pbr
---
# Materials
使用当前 Blender 版本。节点按 `.type == 'BSDF_PRINCIPLED'` 查找，输入按当前 sockets 核实后赋值。创建前检查对象原材质槽；共享材质只有在用户要求共享修改时才直接变更，否则 copy。
颜色写入 shader 输入；diffuse_color 只是视口显示。Base Color 通常为 sRGB；Normal、Roughness、Metallic 数据贴图使用 Non-Color。切勿把普通法线贴图直接接到 BSDF Normal，应通过 Normal Map 节点。ORM 打包图分别读取通道。
区分“有 PBR shader”与“已生成独立 PBR 贴图”。只有现有贴图文件/节点证据才能声称 Normal、Roughness、Metallic 地图齐全。不把随机程序色块描述成参考图纹理。
本地缺图时返回说明或提出程序材质，不从其他目录猜取用户文件。
