import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from blend_workbench import workflow_data as wd, sessions, providers, provider_stream
from blend_workbench.checkpoints import Checkpoints
from blend_workbench.core import WorkbenchError

PLAN = {"reply": "分两步建模", "title": "两步测试", "steps": [
    {"title": "形体", "instruction": "建立形体", "acceptance": "轮廓完整"},
    {"title": "材质", "instruction": "增加材质", "acceptance": "材质可见"}]}
REVIEW = {"reply": "已对比截图", "verdict": "pass", "observations": ["形体可见"], "next_changes": "无"}

def task_fixture():
    task = wd.new("任务")
    wd.set_plan(task, PLAN)
    wd.approve(task)
    return task

def attempt_fixture(task, step, code="print('fixture')"):
    task["sequence"] += 1
    attempt = {"id": wd.uid(), "sequence": task["sequence"], "code": code, "at": sessions.now(),
               "before": [], "checkpoint": None, "receipt": {"state": "applied"}, "capture_error": "", "undone": False,
               "captures": [{"id": wd.uid(), "at": sessions.now(), "images": [], "fingerprint": "a"*64,
                             "review": copy.deepcopy(REVIEW), "stale": False, "error": "", "human_accepted": False, "human_override": False}]}
    step["attempts"].append(attempt)
    step["state"] = "review"
    return attempt

class TaskStateTests(unittest.TestCase):
    def test_plan_validation(self):
        for steps in ([], PLAN["steps"]*5, [{}], "steps"):
            with self.assertRaises(WorkbenchError):
                wd.plan_result({**PLAN, "steps": steps})
        self.assertEqual(wd.plan_result(PLAN), PLAN)

    def test_review_validation(self):
        for change in ({"verdict": "automatic"}, {"observations": ["x"]*13}, {"next_changes": 1}):
            with self.assertRaises(WorkbenchError):
                wd.review_result({**REVIEW, **change})

    def test_confirmation_required_before_progress(self):
        task = wd.new("goal")
        with self.assertRaises(WorkbenchError): wd.approve(task)
        wd.set_plan(task, PLAN)
        self.assertEqual(task["state"], "draft")
        wd.approve(task)
        first, second = task["steps"]
        attempt_fixture(task, second)
        with self.assertRaises(WorkbenchError): wd.accept(task, second, "a"*64)
        attempt_fixture(task, first)
        self.assertEqual(task["state"], "active")
        wd.accept(task, first, "a"*64)
        wd.accept(task, second, "a"*64)
        self.assertEqual(task["state"], "complete")

    def test_failed_stale_missing_or_changed_never_pass(self):
        for change in ("failure", "stale", "missing", "changed", "review_error"):
            task = task_fixture()
            step = wd.current(task)
            at = attempt_fixture(task, step)
            if change == "failure": at["receipt"]["state"] = "failed"
            if change == "stale": at["captures"][0]["stale"] = True
            if change == "review_error": at["captures"][0]["error"] = "interrupted rereview"
            if change == "missing": at["captures"] = []
            with self.assertRaises(WorkbenchError):
                wd.accept(task, step, "b"*64 if change == "changed" else "a"*64, override=True)

    def test_uncertain_needs_human_override(self):
        task = task_fixture()
        step = wd.current(task)
        cap = attempt_fixture(task, step)["captures"][0]
        cap["review"]["verdict"] = "uncertain"
        with self.assertRaises(WorkbenchError): wd.accept(task, step, "a"*64)
        wd.accept(task, step, "a"*64, True)
        self.assertTrue(cap["human_override"])

    def test_rewind_excludes_undone_results_and_later_steps(self):
        task = task_fixture()
        first, second = task["steps"]
        at1 = attempt_fixture(task, first, "keep_code")
        at2 = attempt_fixture(task, first, "UNDONE_SECRET_FACT")
        wd.accept(task, first, "a"*64)
        at3 = attempt_fixture(task, second, "ALSO_UNDONE_FACT")
        wd.rewind(task, first["id"], at2["id"])
        text = json.dumps(wd.model_context(task))
        self.assertIn("keep_code", text)
        self.assertNotIn("UNDONE", text)
        self.assertTrue(at2["undone"] and at3["undone"])
        self.assertEqual(first["state"], "review")
        self.assertEqual(second["state"], "pending")
        self.assertTrue(at1["captures"][0]["stale"])
        with self.assertRaises(WorkbenchError): wd.rewind(task, first["id"], at2["id"])

    def test_load_preserves_audit_never_ready_authorization(self):
        task = task_fixture()
        step = wd.current(task)
        at = attempt_fixture(task, step)
        step["state"] = "ready"
        restored = wd.restore(task)
        self.assertEqual(restored["state"], "paused")
        self.assertEqual(restored["steps"][0]["state"], "review")
        self.assertTrue(restored["steps"][0]["attempts"][0]["captures"][0]["stale"])
        self.assertEqual(restored["steps"][0]["attempts"][0]["code"], at["code"])
        self.assertFalse(wd.restore(task, live=True)["steps"][0]["attempts"][0]["captures"][0]["stale"])

    def test_task_session_roundtrip_and_corruption(self):
        store = sessions.SessionStore()
        rec = store.new("scene")
        rec["workflow"] = task_fixture()
        result = sessions.SessionStore.loads(store.dumps())
        self.assertEqual(result.sessions[rec["id"]]["workflow"]["state"], "paused")
        rec["workflow"]["id"] = "../../escape"
        with self.assertRaises(WorkbenchError): sessions.SessionStore.loads(store.dumps())

    def test_cancel_undo_invalidation(self):
        task = task_fixture()
        attempt_fixture(task, task["steps"][0])
        task["steps"][0]["state"] = "accepted"
        task["steps"][1]["state"] = "ready"
        wd.invalidate(task, "undo")
        self.assertEqual(task["state"], "paused")
        self.assertEqual([s["state"] for s in task["steps"]], ["review", "pending"])

class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = Checkpoints(self.temp.name, wd.uid(), 1024)
        self.owner = {"task": wd.uid()}
        self.save = lambda path: path.write_bytes(b"BLENDER" + bytes(100))

    def test_create_validate_and_copy(self):
        ref = self.cache.create(self.save, self.owner)
        path = self.cache.resolve(ref, self.owner)
        working = self.cache.working_copy(ref, self.owner)
        self.assertNotEqual(path, working)
        self.assertEqual(path.read_bytes(), working.read_bytes())

    def test_mismatch_tampering_and_missing(self):
        ref = self.cache.create(self.save, self.owner)
        with self.assertRaises(WorkbenchError): self.cache.resolve(ref, {})
        path = self.cache.resolve(ref, self.owner)
        path.write_bytes(b"changed")
        with self.assertRaises(WorkbenchError): self.cache.resolve(ref, self.owner)
        path.unlink()
        with self.assertRaises(WorkbenchError): self.cache.resolve(ref, self.owner)

    def test_opaque_paths_and_symlink(self):
        for ident in ("../x", "e:/project", "g"*32):
            with self.assertRaises(ValueError): self.cache.path(ident, ".blend")
        ident = wd.uid()
        path = self.cache.path(ident, ".blend")
        outside = Path(self.temp.name) / "external.blend"
        outside.write_bytes(b"test")
        try: path.symlink_to(outside)
        except OSError: self.skipTest("symlink privilege absent")
        with self.assertRaises(WorkbenchError): self.cache.path(ident, ".blend")

    def test_budget_and_save_failure_abort(self):
        self.cache.budget = 10
        with self.assertRaises(WorkbenchError): self.cache.create(self.save, self.owner)
        self.assertFalse(list(self.cache.folder.glob("*.blend")))
        self.cache.budget = 1000
        with self.assertRaises(WorkbenchError): self.cache.create(lambda path: None, self.owner)
        with self.assertRaises(RuntimeError): self.cache.create(lambda path: (_ for _ in ()).throw(RuntimeError("failed")), self.owner)

class DynamicSchemaTests(unittest.TestCase):
    def test_codex_exec_uses_task_schema_file(self):
        def run(argv, **kw):
            schema = json.loads(Path(argv[argv.index("--output-schema")+1]).read_text(encoding="utf-8"))
            self.assertEqual(schema, wd.PLAN_SCHEMA)
            self.assertIn("read-only", argv)
            Path(argv[argv.index("--output-last-message")+1]).write_text(json.dumps(PLAN), encoding="utf-8")
            return 0, "", ""
        with patch("blend_workbench.providers.cli_prefix", return_value=["fixture"]), patch("blend_workbench.providers.run_process", side_effect=run):
            self.assertEqual(providers.generate({"provider": "CODEX", "_schema": wd.PLAN_SCHEMA}, "p"), PLAN)

    def test_claude_task_schema_and_structured_results(self):
        config = {"provider": "CLAUDE", "_schema": wd.REVIEW_SCHEMA}
        with patch("blend_workbench.providers.cli_prefix", return_value=["fixture"]), patch("blend_workbench.providers.run_process", return_value=(0, json.dumps({"structured_output": REVIEW}), "")) as run:
            self.assertEqual(providers.generate(config, "p"), REVIEW)
            argv = run.call_args.args[0]
            self.assertEqual(json.loads(argv[argv.index("--json-schema")+1]), wd.REVIEW_SCHEMA)
        def lines(argv, **kw):
            self.assertEqual(json.loads(argv[argv.index("--json-schema")+1]), wd.REVIEW_SCHEMA)
            kw["on_line"](json.dumps({"type": "result", "subtype": "success", "structured_output": REVIEW}))
            return 0, ""
        with patch("blend_workbench.provider_stream.cli_prefix", return_value=["fixture"]), patch("blend_workbench.provider_stream.process_lines", side_effect=lines):
            self.assertEqual(provider_stream.claude_stream(config, "p"), REVIEW)

    def test_strict_task_decoder_and_ordinary_reply(self):
        config = {"_schema": wd.PLAN_SCHEMA}
        self.assertEqual(providers.decode_reply(config, json.dumps(PLAN)), PLAN)
        for raw in ("bad", "[]", "partial{"):
            with self.assertRaises(WorkbenchError): providers.decode_reply(config, raw)
        self.assertEqual(providers.decode_reply({}, "hello")["code"], "")

    def test_all_api_nonstream_task_objects(self):
        raw = json.dumps(REVIEW)
        for mode, response in (("RESPONSES", {"output": [{"content": [{"type": "output_text", "text": raw}]}]}),
                               ("CHAT", {"choices": [{"message": {"content": raw}}]}),
                               ("ANTHROPIC", {"content": [{"type": "text", "text": raw}]})):
            config = {"provider": mode, "base_url": "https://fixture.invalid/v1", "model": "fixture", "_schema": wd.REVIEW_SCHEMA}
            with patch("blend_workbench.providers.http_json", return_value=response) as http:
                self.assertEqual(providers.api_generate(config, "p"), REVIEW)
                if mode == "RESPONSES": self.assertEqual(http.call_args.kwargs["body"]["text"]["format"]["schema"], wd.REVIEW_SCHEMA)

    def test_all_api_stream_task_objects(self):
        raw = json.dumps(PLAN)
        for mode, events in (("RESPONSES", [{"type": "response.output_text.delta", "delta": raw}, {"type": "response.completed", "response": {"status": "completed"}}]),
                             ("CHAT", [{"choices": [{"delta": {"content": raw}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]}]),
                             ("ANTHROPIC", [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": raw}}, {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"}])):
            frames = [("", json.dumps(e)) for e in events]
            if mode == "CHAT": frames.append(("", "[DONE]"))
            with patch("blend_workbench.provider_stream.http_events", return_value=iter(frames)):
                self.assertEqual(provider_stream.api_stream({"provider": mode, "model": "f", "base_url": "https://fixture.invalid", "_schema": wd.PLAN_SCHEMA}, "p"), PLAN)

if __name__ == "__main__": unittest.main()
