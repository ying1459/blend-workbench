---
name: mesh-cleanup
description: 检查拓扑、法线与非破坏式网格修整；本插件原创技能。
keywords: 拓扑,网格,修复,法线,减面,mesh,topology,normal,remesh
---
# Mesh cleanup
先报告对象类型、顶点/面数、修改器、形态键、骨架关系和非流形边。未经需求确认，不重建绑定拓扑或丢弃 UV、颜色和形态键。
优先新增可撤销的修改器；应用/删除修改器须与用户请求一致。不要用全场景 select_all 后删除作为初始化。BMesh 仅针对选中的 mesh 副本或明确目标，并在 finally 中 free。
合并距离依据世界尺寸和缩放计算，避免固定阈值吞掉小零件。减面后核实真实 polygons 和 silhouettes；布线“看上去四边形”不等于全四边面。
