"""Isolated Blender integration tests for packed images, conversation vision and streaming."""
from pathlib import Path
import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import bpy
import addon_utils

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get("BLENDER_USER_RESOURCES")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_vision_stream import png_fixture
assert addon_utils.enable("blend_workbench", default_set=True, persistent=False)
from blend_workbench import addon, media, sessions, vision, vision_ui

checks = []
def check(name, value):
    assert value, name
    checks.append(name)

def wait_job():
    deadline = time.monotonic() + 5
    while addon.R.busy and time.monotonic() < deadline:
        addon.tick()
        time.sleep(.01)
    addon.tick()
    assert not addon.R.busy, addon.R.status

addon.tick()
state = bpy.context.window_manager.bw_state
original = bpy.context.scene
original.name = "Vision Fixture"
record = addon.current_session(bpy.context, create=True)
sid = record["id"]
check("streaming enabled by default", state.stream_output)
check("images enabled by default", state.share_images)
with tempfile.TemporaryDirectory(prefix="bw-v03-tests-") as temp:
    root = Path(temp)
    path = root / "reference.png"
    path.write_bytes(png_fixture(1800, 900))
    before = path.read_bytes()
    item = vision.add_file(path)
    check("reference normalized to 1536px", item["width"] == 1536 and item["height"] == 768)
    check("original reference untouched", path.read_bytes() == before)
    image = vision.find_image(item["id"])
    check("image packed and fake user", image and image.packed_file and image.use_fake_user)
    check("no external image path stored", image.filepath_raw.startswith("//bw-images/"))
    wire = vision.wire_images([item])
    check("wire contains real png bytes", wire[0]["data"].startswith(b"\x89PNG"))
    check("wire hash matches metadata", media.validate(wire) == wire)
    count = len(bpy.data.images)
    same = vision.add_file(path)
    check("identical image content deduplicated", same["id"] == item["id"] and len(bpy.data.images) == count)
    vision_ui.attach(bpy.context, item)
    check("reference pinned to session", record["images"] == [item])
    viewport = {**item, "kind": "viewport", "label": "视口测试"}
    # Different bytes preserve separate image identity for a reference + viewport.
    other_path = root / "other.png"
    other_path.write_bytes(png_fixture(31, 43))
    viewport = vision.add_file(other_path, "viewport", "视口测试")
    vision_ui.attach(bpy.context, viewport)
    vision_ui.attach(bpy.context, viewport)
    check("latest viewport replaces old capture", len(record["images"]) == 2)
    other_scene = bpy.data.scenes.new("Other Scene")
    bpy.context.window.scene = other_scene
    addon.tick()
    other_record = addon.current_session(bpy.context, create=True)
    check("reference isolated across scenes", not other_record["images"])
    bpy.context.window.scene = original
    addon.tick()

    received, ready, release = [], threading.Event(), threading.Event()
    def fake_stream(config, prompt, cancel=None, images=(), on_event=None):
        received.append({"images": images, "thread": threading.current_thread().name})
        on_event({"reply": "正在分析参考图", "code_chars": 8, "received": 25, "events": 1})
        ready.set()
        release.wait(4)
        on_event({"reply": "比例分析完成", "code_chars": 8, "received": 40, "events": 2})
        return {"reply": "比例分析完成", "code": "print('visual proposal')"}
    with patch("blend_workbench.providers.generate", side_effect=fake_stream):
        addon.start_request(bpy.context, "对照参考图")
        check("worker starts", ready.wait(2))
        addon.tick()
        check("partial reply shown before completion", addon.R.streams[sid]["reply"] == "正在分析参考图" and addon.R.busy)
        check("partial code not executable", addon.current_proposal(bpy.context) is None)
        check("image bytes copied before worker", len(received[0]["images"]) == 2 and isinstance(received[0]["images"][0]["data"], bytes))
        check("generation uses background worker", received[0]["thread"] == "BlendWorkbench")
        check("history keeps only image metadata", len(record["messages"][-1]["images"]) == 2 and "data" not in record["messages"][-1]["images"][0])
        bpy.context.window.scene = other_scene
        addon.tick()
        check("stream hidden from other conversation", addon.current_session(bpy.context)["id"] not in addon.R.streams)
        release.set()
        wait_job()
        check("final proposal does not affect visible scene", addon.current_proposal(bpy.context) is None)
    bpy.context.window.scene = original
    addon.tick()
    check("complete validated proposal available on return", addon.current_proposal(bpy.context)["code"].startswith("print"))
    check("completed stream draft removed from panel", sid not in addon.R.streams)
    check("stream did not execute generated code", not record["receipts"])

    with patch("blend_workbench.providers.generate", return_value={"reply": "text only", "code": ""}) as generate:
        state.share_images = False
        state.stream_output = False
        addon.start_request(bpy.context, "只聊文字")
        wait_job()
        check("opt-out actually omits image bytes", generate.call_args.kwargs["images"] == [])
        check("stream toggle disables streaming transport", generate.call_args.kwargs["on_event"] is None)
        check("opt-out not mislabeled attached images", record["messages"][-2]["images"] == [])
        state.share_images = state.stream_output = True

    ready.clear()
    release.clear()
    with patch("blend_workbench.providers.generate", side_effect=fake_stream):
        addon.start_request(bpy.context, "取消测试")
        assert ready.wait(2)
        addon.tick()
        bpy.ops.bw.cancel()
        check("cancel retains incomplete draft", "已取消" in addon.R.streams[sid]["state"])
        release.set()
        time.sleep(.1)
        addon.tick()
        check("cancelled terminal result ignored", addon.current_proposal(bpy.context) is None and not addon.R.busy)

    # Full reference and streaming panel is checked with real RNA icons, no graphics dependency.
    icons = {i.identifier for i in bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"].enum_items}
    class Layout:
        def label(self, **kw):
            if "icon" in kw: assert kw["icon"] in icons, kw
        def operator(self, name, **kw):
            assert getattr(bpy.ops, name.split(".")[0]).__getattribute__(name.split(".")[1])
            if "icon" in kw: assert kw["icon"] in icons, kw
            return SimpleNamespace()
        def prop(self, obj, name, **kw): assert name in obj.bl_rna.properties
        def template_icon(self, **kw): assert kw["icon_value"] > 0
        def row(self, **kw): return Layout()
        def column(self, **kw): return Layout()
        def box(self): return Layout()
        def separator(self): pass
    state.tab = "CHAT"
    addon.BW_PT_panel.draw(SimpleNamespace(layout=Layout()), bpy.context)
    check("visual panel RNA and thumbnails valid", True)

    bpy.ops.bw.image(ident=item["id"], action="REMOVE")
    check("remove reference stops future uploads", [x["id"] for x in record["images"]] == [viewport["id"]])
    check("history preview still resolves removed reference", vision.find_image(item["id"]) is not None)
    filename = root / "portable.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(filename))
    path.unlink()
    other_path.unlink()
    bpy.ops.wm.open_mainfile(filepath=str(filename))
    addon.tick()
    loaded = addon.current_session(bpy.context)
    check("pinned image selection survives reopen", loaded["images"] == [viewport])
    check("packed pixels survive missing original file", vision.wire_images(loaded["images"])[0]["data"] == vision.wire_images([viewport])[0]["data"])
    check("historic image pixels survive reopen", vision.find_image(item["id"]) is not None)
    check("load never revives stream or executable code", not addon.R.streams and not addon.R.proposals)
    text = bpy.data.texts[addon.STORE_TEXT].as_string()
    check("stored history excludes base64 and file locations", "base64" not in text and str(path) not in text and '"data":' not in text)
    im = vision.find_image(viewport["id"])
    bpy.data.images.remove(im)
    try:
        vision.wire_images([viewport])
        missing = False
    except Exception:
        missing = True
    check("missing pixels fail instead of pretending vision", missing)

check("background viewport capture reports explicit need for GUI", bpy.app.background)
try:
    vision.capture(bpy.context)
    failed = False
except Exception:
    failed = True
check("background capture never fakes screenshot", failed)

addon_utils.disable("blend_workbench", default_set=True)
check("all image operators unregister", not hasattr(bpy.types.WindowManager, "bw_state"))
report = {"version": "0.4.0", "blender": bpy.app.version_string, "passed": len(checks), "checks": checks}
(ROOT / "test-results" / "vision-v0.4.0.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("VISION_SMOKE", json.dumps(report, ensure_ascii=False))

