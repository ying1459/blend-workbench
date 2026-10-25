---
name: tripo-studio-workflow
description: 引导用户在本地 Tripo 工作台使用会员账号生成和导入模型；本插件原创桥接说明。
keywords: tripo,生成模型,图生3d,文生3d,smart mesh,绑骨
---
# Tripo Studio workflow
本插件的 Tripo 功能来自已安装的 Studio MCP 连接器和原工作台。AI 提案通道没有直接付费生成工具。让用户点击插件的“打开 Tripo 工作台”，在表单确认参数与额度后生成，不输出访问私有会话或提交付费请求的 Python。
Smart Mesh 工作流按所需阶段进行：白模 → 彩色纹理 → 独立 PBR 地图。接续已有项目时复用 project_id，不为增加贴图重新生成几何。会员点数仍遵守 Studio 计费，未知报价不是免费。
在工作台下载自包含 GLB，使用“导入 Blender”。已有下载可用插件文件选择器导入 GLB/GLTF/FBX/OBJ/STL。渲染外观与真实网格/贴图完整性分别验收。
