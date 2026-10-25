# SPDX-License-Identifier: GPL-3.0-or-later
"""Small, explicit local SKILL.md loader. It never executes a skill's scripts."""
from pathlib import Path
import re

from .core import WorkbenchError


def scan_skills(extra=""):
    roots = [Path(__file__).parent / "skills"]
    if extra:
        roots.append(Path(extra).expanduser().resolve())
    entries = []
    for root in roots:
        if not root.is_dir():
            continue
        paths = ([root / "SKILL.md"] if (root / "SKILL.md").is_file() else sorted(root.glob("*/SKILL.md")))
        for path in paths[:100]:
            if not path.resolve().is_relative_to(root.resolve()) or path.stat().st_size > 64_000:
                continue
            text = path.read_text(encoding="utf-8-sig")
            def field(key, fallback=""):
                m = re.search(rf"^{key}:\s*(.+)$", text, re.M)
                return m.group(1).strip().strip('"\'') if m else fallback
            entries.append({"id": str(path.resolve()), "name": field("name", path.parent.name),
                            "description": field("description"), "keywords": field("keywords"), "text": text})
    return entries


def choose_skill(prompt, selected="AUTO", extra=""):
    skills = scan_skills(extra)
    if selected == "NONE":
        return "", []
    if selected != "AUTO":
        found = next((s for s in skills if s["id"] == selected), None)
        if not found:
            raise WorkbenchError("所选技能已移动；请重新选择。")
        return found["text"], [found["name"]]
    scored = []
    for skill in skills:
        keys = [s.strip() for s in skill["keywords"].split(",") if s.strip()]
        score = sum(1 for key in keys if key.lower() in prompt.lower())
        if score:
            scored.append((score, skill))
    selected_skills = [s for _, s in sorted(scored, key=lambda item: item[0], reverse=True)[:2]]
    return "\n\n".join(s["text"] for s in selected_skills), [s["name"] for s in selected_skills]
