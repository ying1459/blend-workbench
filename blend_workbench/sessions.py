# SPDX-License-Identifier: GPL-3.0-or-later
"""Data-only conversation store. Loading a project never revives executable code."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import uuid

from .core import WorkbenchError, redact
from .media import metadata
from .workflow_data import restore as restore_workflow
from .agent_data import restore as restore_agent, MAX_RUNS

MAX_BYTES = 16 * 1024 * 1024
MAX_SESSIONS = 200
MAX_MESSAGES = 120
MAX_CONTENT = 64_000


def uid():
    return uuid.uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def scrub(value, secrets):
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    return value


def scene_diff(before, after):
    """Names identify objects, so a rename is intentionally reported as remove/add."""
    a = {o["name"]: o for o in before.get("objects", [])}
    b = {o["name"]: o for o in after.get("objects", [])}
    return {"added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()),
            "changed": sorted(k for k in a.keys() & b.keys() if digest(a[k]) != digest(b[k])),
            "object_count_before": before.get("object_count", 0), "object_count_after": after.get("object_count", 0),
            "bounded_summary": bool(before.get("truncated") or after.get("truncated"))}


class SessionStore:
    def __init__(self):
        self.document = uid()
        self.sessions = {}
        self.active = {}

    def current(self, scene):
        record = self.sessions.get(self.active.get(scene))
        return record if record and record["scene"] == scene else None

    def new(self, scene, title="新对话"):
        if len(self.sessions) >= MAX_SESSIONS:
            raise WorkbenchError("此项目已有 200 个会话。请另存项目后整理会话记录。")
        sid = uid()
        self.sessions[sid] = {"id": sid, "scene": scene, "title": title[:80], "created": now(),
                              "updated": now(), "number": max((s.get('number', 0) for s in self.sessions.values()), default=0) + 1,
                              "messages": [], "receipts": [], "images": []}
        self.active[scene] = sid
        return self.sessions[sid]

    def select(self, scene, sid):
        if sid not in self.sessions or self.sessions[sid]["scene"] != scene:
            raise WorkbenchError("该会话不属于当前场景。")
        self.active[scene] = sid

    def append(self, sid, role, content, secrets=(), images=()):
        if role not in {"user", "assistant", "system"}:
            raise WorkbenchError("未知会话消息类型。")
        record = self.sessions[sid]
        text = redact(str(content), secrets)[:MAX_CONTENT]
        if role == "user" and not record["messages"]:
            record["title"] = text.strip().replace("\n", " ")[:36] or "新对话"
        record["messages"].append({"role": role, "content": text, "at": now(),
                                   "images": scrub(metadata(list(images)), secrets)})
        record["messages"] = record["messages"][-MAX_MESSAGES:]
        record["updated"] = now()

    def receipt(self, sid, receipt, secrets=()):
        # Only an explicit whitelist is stored; provider configs and keys never enter it.
        fields = ("id", "state", "at", "duration", "code_hash", "output", "error", "diff", "backup", "provider", "model")
        clean = {k: receipt[k] for k in fields if k in receipt}
        if not isinstance(clean.get("id"), str) or not 1 <= len(clean["id"]) <= 80:
            raise ValueError("invalid receipt id")
        for key in ("state", "at", "code_hash", "output", "error", "backup", "provider", "model"):
            if key in clean:
                if not isinstance(clean[key], str):
                    raise ValueError("invalid receipt string")
                clean[key] = clean[key][:16000]
        if clean.get("state") not in {"prepared", "running", "applied", "failed", "failed_no_effect", "unknown"}:
            clean["state"] = "unknown"
        if "duration" in clean and (not isinstance(clean["duration"], (int, float)) or not math.isfinite(clean["duration"]) or clean["duration"] < 0):
            raise ValueError("invalid receipt duration")
        if "diff" in clean:
            diff = clean["diff"]
            if not isinstance(diff, dict):
                raise ValueError("invalid diff")
            for key in ("added", "removed", "changed"):
                if key in diff and (not isinstance(diff[key], list) or not all(isinstance(v, str) for v in diff[key])):
                    raise ValueError("invalid diff names")
            clean["diff"] = {k: v for k, v in diff.items() if k in {"added", "removed", "changed", "object_count_before", "object_count_after", "bounded_summary", "summary_error"}}
        clean = scrub(clean, secrets)
        record = self.sessions[sid]
        receipts = record["receipts"]
        receipts[:] = [r for r in receipts if r["id"] != clean["id"]] + [clean]
        record["receipts"] = receipts[-40:]
        record["updated"] = now()

    def dumps(self):
        raw = json.dumps({"version": 1, "document": self.document, "active": self.active,
                          "sessions": self.sessions}, ensure_ascii=False, separators=(",", ":"))
        if len(raw.encode("utf-8")) > MAX_BYTES:
            raise WorkbenchError("会话记录超过 16 MB；请另存项目并整理记录。")
        return raw

    @classmethod
    def loads(cls, raw):
        if len(raw.encode("utf-8")) > MAX_BYTES:
            raise WorkbenchError("会话记录超过 16 MB。")
        try:
            data = json.loads(raw)
            if data["version"] != 1 or not isinstance(data["sessions"], dict) or len(data["sessions"]) > MAX_SESSIONS:
                raise ValueError("unsupported session store")
            store = cls()
            if not isinstance(data["document"], str) or len(data["document"]) > 80:
                raise ValueError("invalid document")
            store.document = data["document"]
            used_numbers = set()
            for sid, s in data["sessions"].items():
                if not isinstance(sid, str) or len(sid) != 32 or any(c not in "0123456789abcdef" for c in sid):
                    raise ValueError("invalid session id")
                if any(not isinstance(s.get(k), str) for k in ("scene", "title", "created", "updated")):
                    raise ValueError("invalid metadata")
                store.sessions[sid] = {"id": sid, "scene": s["scene"][:80], "title": s["title"][:80],
                                       "created": s["created"][:80], "updated": s["updated"][:80], "messages": [], "receipts": [],
                                       "images": metadata(s.get("images", []))}
                number = s.get('number', 0)
                if not isinstance(number, int) or not 1 <= number < 2**30 or number in used_numbers:
                    number = max(used_numbers, default=0) + 1
                used_numbers.add(number)
                store.sessions[sid]['number'] = number
                if s.get("workflow") is not None:
                    store.sessions[sid]["workflow"] = restore_workflow(s["workflow"])
                if s.get('agent_runs') is not None:
                    if not isinstance(s['agent_runs'], list) or len(s['agent_runs']) > MAX_RUNS:
                        raise ValueError('invalid agent runs')
                    store.sessions[sid]['agent_runs'] = [restore_agent(r) for r in s['agent_runs']]
                if not isinstance(s.get("messages"), list) or not isinstance(s.get("receipts"), list):
                    raise ValueError("invalid history")
                for m in s["messages"][-MAX_MESSAGES:]:
                    if m.get("role") not in {"user", "assistant", "system"} or not isinstance(m.get("content"), str):
                        raise ValueError("invalid message")
                    store.sessions[sid]["messages"].append({"role": m["role"], "content": m["content"][:MAX_CONTENT], "at": str(m.get("at", ""))[:80],
                                                          "images": metadata(m.get("images", []))})
                for r in s["receipts"][-40:]:
                    if not isinstance(r, dict) or not isinstance(r.get("id"), str):
                        raise ValueError("invalid receipt")
                    clean = dict(r)
                    if clean.get("state") == "running":
                        clean.update(state="unknown", error="记录在执行过程中保存；请先检查场景与副本，不自动重放。")
                    store.receipt(sid, clean)
            if not isinstance(data["active"], dict):
                raise ValueError("invalid active map")
            for scene, sid in data["active"].items():
                if isinstance(sid, str) and sid in store.sessions and store.sessions[sid]["scene"] == scene:
                    store.active[scene] = sid
            return store
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise WorkbenchError("会话数据格式错误；原始文本将保留为恢复副本。") from exc


def transcript(record):
    if not record:
        return "此场景还没有会话。"
    parts = []
    for message in record["messages"]:
        text = f"[{message.get('at', '')}] {message['role']}\n{message['content']}"
        for item in message.get("images", []):
            text += f"\n[图片] {item['label']} · {item['width']}×{item['height']} · {item['id'][:12]}"
        parts.append(text)
    return "\n\n".join(parts)
