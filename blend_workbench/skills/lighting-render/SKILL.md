---
name: lighting-render
description: 相机、灯光与预览渲染的标准 Blender 流程；本插件原创技能。
keywords: 灯光,照明,相机,渲染,light,camera,render
---
# Lighting and render
保留用户已有相机，除非要求替换。用场景包围盒确定取景、焦点与裁剪平面。相机 -Z 指向主体、Y 为上；用方向四元数而不是凭猜旋转。
renderer、color management 和节点枚举依 Blender 实际版本核实。已有渲染设置默认保留；先低分辨率预览再提高采样。只准备脚本，不擅自启动长时间最终渲染或覆盖用户输出路径。
区分“设置完成”与“渲染图已检查”。模型返回脚本并不构成渲染成功。
