"""Optional existing-account smoke test: two model requests, no tools/scene writes. Not run by unittest."""
from pathlib import Path
import argparse
import hashlib
import json
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blend_workbench import providers, workflow_data as wd, media

parser = argparse.ArgumentParser()
parser.add_argument("--run-existing-account", action="store_true", required=True)
parser.add_argument("--codex-path", default="")
parser.add_argument("--model", default="")
args = parser.parse_args()
results = {}
for phase, schema in (("plan", wd.PLAN_SCHEMA), ("review", wd.REVIEW_SCHEMA)):
    instructions = "Use Simplified Chinese. Return only JSON matching the supplied output schema. Do not use tools or execute any code."
    config = {"provider": "CODEX", "codex_path": args.codex_path, "model": args.model,
              "timeout": 120, "_schema": schema, "_system": instructions}
    images = []
    if phase == "plan":
        prompt = "将 Blender 中调整主体造型和添加底座的目标分为两个简短步骤，给出可见验收标准。不返回代码。"
    else:
        for kind in ("before", "after"):
            data = (ROOT / "test-results" / f"modeling-{kind}-v0.4.0.png").read_bytes()
            mime, w, h = media.dimensions(data)
            images.append({"id": hashlib.sha256(data).hexdigest(), "kind": "viewport", "label": kind,
                           "width": w, "height": h, "mime": mime, "data": data})
        prompt = ("两张图分别是实际执行前和执行后的 Blender 视口截图。验收目标：蓝色主体改成橙色、竖向比例更高；执行回执为 applied。"
                  "只描述可见变化，未展示的拓扑保持不确定，给出 pass/revise/uncertain、简短观察及后续建议，不返回代码。")
    events, start = [], time.monotonic()
    raw = providers.generate(config, instructions + "\n" + prompt, images=images,
                             on_event=lambda e: events.append({"elapsed": round(time.monotonic()-start, 3), "reply": e.get("reply", ""), "events": e.get("events")}))
    result = wd.plan_result(raw) if phase == "plan" else wd.review_result(raw)
    results[phase] = {"result": result, "events": events, "seconds": round(time.monotonic()-start, 3), "images": len(images)}
    print(phase, json.dumps(result, ensure_ascii=False), flush=True)
results["version"] = "0.4.0"
results["scope"] = "Existing Codex account; dynamic plan/review schema, real isolated GUI before/after images. No modeling code executed by CLI."
(ROOT / "test-results" / "codex-modeling-v0.4.0.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
