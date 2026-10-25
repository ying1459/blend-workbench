# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, explicit main-thread scene context (not a complete .blend checksum)."""
import math
import bpy
from mathutils import Vector


def clean(value):
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else str(value)
    if isinstance(value, (str, bool, int)) or value is None:
        return value
    try:
        return [clean(v) for v in value]
    except TypeError:
        return str(value)


def material_summary(material):
    if not material:
        return None
    entry = {"name": material.name, "diffuse_color": clean(material.diffuse_color), "use_nodes": material.use_nodes}
    if material.use_nodes and material.node_tree:
        nodes = list(material.node_tree.nodes)
        entry["node_count"] = len(nodes)
        entry["nodes"] = [{"name": n.name, "type": n.bl_idname,
                           "inputs": {s.name: clean(s.default_value) for s in list(n.inputs)[:20]
                                      if hasattr(s, "default_value") and s.type in {"VALUE", "INT", "BOOLEAN", "RGBA", "VECTOR"} and not s.is_linked}}
                          for n in nodes[:24]]
        entry["links"] = [[l.from_node.name, l.from_socket.name, l.to_node.name, l.to_socket.name]
                          for l in list(material.node_tree.links)[:40]]
    return entry


def object_summary(obj, selected):
    bounds = [obj.matrix_world @ Vector(v) for v in obj.bound_box]
    entry = {"name": obj.name, "type": obj.type, "parent": obj.parent.name if obj.parent else None,
             "matrix_world": clean([list(row) for row in obj.matrix_world]),
             "location_world": clean(obj.matrix_world.translation), "dimensions": clean(obj.dimensions),
             "bounds_world": {"min": [clean(min(v[i] for v in bounds)) for i in range(3)],
                              "max": [clean(max(v[i] for v in bounds)) for i in range(3)]},
             "selected": obj.name in selected, "hidden_render": obj.hide_render,
             "collections": sorted(c.name for c in obj.users_collection),
             "materials": [m.name if m else None for m in getattr(obj.data, "materials", [])][:16],
             "modifiers": []}
    for modifier in list(obj.modifiers)[:24]:
        values = {"name": modifier.name, "type": modifier.type, "show_viewport": modifier.show_viewport, "show_render": modifier.show_render}
        for prop in ("levels", "render_levels", "width", "segments", "thickness", "ratio", "count", "operation", "deform_method"):
            if hasattr(modifier, prop):
                values[prop] = clean(getattr(modifier, prop))
        entry["modifiers"].append(values)
    if obj.type == "MESH":
        entry.update(vertices=len(obj.data.vertices), edges=len(obj.data.edges), polygons=len(obj.data.polygons),
                     uv_layers=list(obj.data.uv_layers.keys()), shape_keys=bool(obj.data.shape_keys))
    elif obj.type == "LIGHT":
        entry["light"] = {"type": obj.data.type, "energy": obj.data.energy, "color": clean(obj.data.color)}
    elif obj.type == "CAMERA":
        entry["camera"] = {"type": obj.data.type, "lens": obj.data.lens, "clip_start": obj.data.clip_start, "clip_end": obj.data.clip_end}
    return entry


def snapshot(context, scope="ALL", limit=100):
    context.view_layer.update()
    scene = context.scene
    selected = {obj.name for obj in context.selected_objects}
    if scope == "SELECTED":
        pool = {obj.name: obj for obj in context.selected_objects}
        for obj in list(pool.values()):
            pool.update({o.name: o for o in obj.children_recursive if o.name in scene.objects})
        objects = list(pool.values())
    elif scope == "COLLECTION":
        objects = list(context.view_layer.active_layer_collection.collection.all_objects)
    else:
        objects = list(scene.objects)
    objects.sort(key=lambda obj: (obj.name not in selected, obj.parent is not None, obj.name))
    included = objects[:max(1, min(int(limit), 500))]
    for obj in included:
        if obj.type == 'MESH' and obj.mode == 'EDIT':
            obj.update_from_editmode()
    materials = {}
    for obj in included:
        for material in list(getattr(obj.data, "materials", []))[:16]:
            if material and len(materials) < 32:
                materials[material.name] = material_summary(material)
    return {"blender": bpy.app.version_string, "scene": scene.name, "mode": context.mode, "scope": scope,
            "active_object": context.active_object.name if context.active_object else None,
            "active_collection": context.view_layer.active_layer_collection.collection.name,
            "selected_objects": sorted(selected), "object_count": len(scene.objects), "scope_count": len(objects),
            "included": len(included), "truncated": len(objects) > len(included), "limit": limit,
            "frame": scene.frame_current, "frame_range": [scene.frame_start, scene.frame_end],
            "camera": scene.camera.name if scene.camera else None, "render_engine": scene.render.engine,
            "resolution": [scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage],
            "units": {"system": scene.unit_settings.system, "scale_length": scene.unit_settings.scale_length},
            "objects": [object_summary(obj, selected) for obj in included], "materials": list(materials.values()),
            "limits": "Bounded structural summary. No mesh coordinates, image pixels, private paths, or complete node graphs. A matching fingerprint is not proof of identical geometry."}
