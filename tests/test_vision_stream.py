import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_workbench import media, providers, provider_stream, sessions, streaming
from blend_workbench.core import WorkbenchError


def png_fixture(w=32, h=32):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress((b"\0" + bytes([230, 60, 30]) * w) * h)) + chunk(b"IEND", b"")


def image_fixture():
    data = png_fixture()
    return {"id": hashlib.sha256(data).hexdigest(), "kind": "reference", "label": "红色图",
            "width": 32, "height": 32, "mime": "image/png", "data": data}


def frames(values):
    return [("", json.dumps(v, ensure_ascii=False)) if isinstance(v, dict) else ("", v) for v in values]


class ImageTests(unittest.TestCase):
    def test_detect_dimensions(self):
        self.assertEqual(media.dimensions(png_fixture(800, 400)), ("image/png", 800, 400))

    def test_reject_unsupported_and_oversized(self):
        for data in [b"<svg/>", b"GIF89a", png_fixture(1, 1)[:16] + struct.pack(">II", 40000, 50000)]:
            with self.assertRaises(WorkbenchError):
                media.dimensions(data)

    def test_provider_image_blocks(self):
        image = image_fixture()
        for mode, kind in [("RESPONSES", "input_image"), ("CHAT", "image_url"), ("ANTHROPIC", "image")]:
            result = media.content("prompt", [image], mode)
            self.assertEqual(result[-1]["type"], kind)
            self.assertIn("base64", json.dumps(result))
            self.assertIn("红色图", result[-2]["text"])

    def test_image_hash_and_count(self):
        with self.assertRaises(WorkbenchError):
            media.validate([image_fixture()] * 5)
        image = image_fixture()
        image["data"] += b"changed"
        with self.assertRaises(WorkbenchError):
            media.validate([image])

    def test_metadata_does_not_keep_bytes_or_paths(self):
        image = {**image_fixture(), "path": "private-file"}
        meta = media.metadata([image])[0]
        self.assertNotIn("data", meta)
        self.assertNotIn("path", meta)

    def test_images_roundtrip_and_v02_migration(self):
        store = sessions.SessionStore()
        record = store.new("scene")
        record["images"] = media.metadata([image_fixture()])
        store.append(record["id"], "user", "compare", images=[image_fixture()])
        raw = store.dumps()
        self.assertNotIn("base64", raw)
        loaded = sessions.SessionStore.loads(raw).current("scene")
        self.assertEqual(loaded["images"], record["images"])
        self.assertEqual(loaded["messages"][0]["images"], record["images"])
        legacy = json.loads(raw)
        del legacy["sessions"][record["id"]]["images"]
        del legacy["sessions"][record["id"]]["messages"][0]["images"]
        self.assertEqual(sessions.SessionStore.loads(json.dumps(legacy)).current("scene")["images"], [])

    def test_malformed_image_metadata_rejected(self):
        store = sessions.SessionStore()
        record = store.new("scene")
        record["images"] = [{**image_fixture(), "id": "../file"}]
        record["images"][0].pop("data")
        with self.assertRaises(WorkbenchError):
            sessions.SessionStore.loads(store.dumps())

    def test_history_labels_are_not_claimed_pixels(self):
        history = [{"role": "user", "content": "hello", "images": media.metadata([image_fixture()])}]
        prompt = providers.prompt_text("next", {}, history)
        self.assertIn("image_labels_only", prompt)
        self.assertNotIn("base64", prompt)


class StreamTests(unittest.TestCase):
    def test_sse_comments_crlf_multiline_unicode(self):
        raw = ': ping\r\nevent: delta\r\ndata: 第一行\r\ndata: 第二行\r\n\r\n'.encode()
        self.assertEqual(list(streaming.sse_events(io.BytesIO(raw))), [("delta", "第一行\n第二行")])

    def test_incomplete_sse_frame_discarded(self):
        self.assertEqual(list(streaming.sse_events(io.BytesIO(b'data: unfinished'))), [])

    def test_invalid_utf8_and_event_limit(self):
        for raw in [b'data: \xff\n\n', b'data: ' + b'x' * 1_000_001 + b'\n\n']:
            with self.assertRaises(WorkbenchError):
                list(streaming.sse_events(io.BytesIO(raw)))

    def test_partial_json_escapes_and_surrogates(self):
        self.assertEqual(streaming.partial_string('{"reply":"hello\\n世界\\', "reply"), "hello\n世界")
        self.assertEqual(streaming.partial_string('{"reply":"\\u4f60\\u59', "reply"), "你")
        self.assertEqual(streaming.partial_string('{"reply":"\\ud83d\\ude00', "reply"), "😀")
        self.assertEqual(streaming.partial_string('{"code":"print(1)', "code"), "print(1)")

    def test_preview_redacts_split_secret(self):
        got = []
        preview = streaming.Preview(got.append, ["SECRET-TOKEN"])
        preview.feed('{"reply":"SECRET-', force=True)
        preview.feed('TOKEN ok","code":""}', force=True)
        self.assertNotIn("SECRET", str(got))
        self.assertIn("REDACTED", str(got))

    def test_preview_is_not_executable(self):
        got = []
        preview = streaming.Preview(got.append)
        preview.feed('{"reply":"hello","code":"print(1)', force=True)
        self.assertEqual(got[-1]["code_chars"], 8)
        self.assertNotIn("code", got[-1])

    @patch("blend_workbench.provider_stream.http_events")
    def test_responses_actual_deltas_and_terminal(self, http):
        http.return_value = frames([{"type": "response.output_text.delta", "delta": '{"reply":"Hi'},
                                    {"type": "response.output_text.delta", "delta": '","code":""}'},
                                    {"type": "response.completed", "response": {"status": "completed"}}])
        got = []
        result = provider_stream.api_stream({"provider": "RESPONSES", "model": "test", "base_url": "https://example.test/v1"},
                                            "p", [image_fixture()], on_event=got.append)
        self.assertEqual(result["reply"], "Hi")
        self.assertGreaterEqual(len(got), 2)
        self.assertTrue(http.call_args.kwargs["body"]["stream"])
        self.assertFalse(http.call_args.kwargs["body"]["store"])
        self.assertEqual(http.call_args.kwargs["body"]["input"][0]["content"][-1]["type"], "input_image")

    @patch("blend_workbench.provider_stream.http_events")
    def test_chat_terminal_contract(self, http):
        http.return_value = frames([{"choices": [{"delta": {"content": '{"reply":"ok","code":""}'}, "finish_reason": "stop"}]}, "[DONE]"])
        result = provider_stream.api_stream({"provider": "CHAT", "model": "test", "base_url": "https://example.test/v1"}, "p")
        self.assertEqual(result["reply"], "ok")

    @patch("blend_workbench.provider_stream.http_events")
    def test_anthropic_terminal_contract(self, http):
        http.return_value = frames([{"type": "content_block_delta", "delta": {"type": "text_delta", "text": '{"reply":"ok","code":""}'}},
                                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"}])
        result = provider_stream.api_stream({"provider": "ANTHROPIC", "model": "test", "base_url": "https://example.test/v1", "key": "secret"}, "p")
        self.assertEqual(result["reply"], "ok")
        self.assertEqual(http.call_args.kwargs["key"], "")
        self.assertEqual(http.call_args.kwargs["headers"]["x-api-key"], "secret")

    @patch("blend_workbench.provider_stream.http_events")
    def test_truncated_and_failed_streams_never_produce_proposals(self, http):
        for mode, events in [
            ("RESPONSES", [{"type": "response.output_text.delta", "delta": '{"reply":"hi","code":""}'}]),
            ("RESPONSES", [{"type": "response.incomplete"}]),
            ("CHAT", [{"choices": [{"delta": {"content": "Hi"}, "finish_reason": "length"}]}, "[DONE]"]),
            ("CHAT", ["[DONE]"]),
            ("ANTHROPIC", [{"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}, {"type": "message_stop"}]),
        ]:
            http.return_value = frames(events)
            with self.assertRaises(WorkbenchError):
                provider_stream.api_stream({"provider": mode, "model": "test", "base_url": "https://example.test/v1"}, "p")

    def test_process_line_before_exit_and_utf8_input(self):
        got, start = [], time.monotonic()
        code = "import sys,time; print(sys.stdin.read(),flush=True); time.sleep(.6); print('last',flush=True)"
        rc, _ = streaming.process_lines([sys.executable, "-X", "utf8", "-u", "-c", code], stdin="中文\n", on_line=lambda l: got.append((time.monotonic()-start, l)))
        self.assertEqual(rc, 0)
        self.assertIn("中文", got[0][1])
        self.assertLess(got[0][0], got[-1][0] - .4)

    def test_process_cancel(self):
        cancel = threading.Event()
        timer = threading.Timer(.2, cancel.set)
        timer.start()
        start = time.monotonic()
        with self.assertRaises(WorkbenchError):
            streaming.process_lines([sys.executable, "-c", "import time; time.sleep(20)"], cancel=cancel)
        timer.join()
        self.assertLess(time.monotonic()-start, 4)

    @patch("blend_workbench.provider_stream.cli_prefix", return_value=["claude-fixture"])
    @patch("blend_workbench.provider_stream.process_lines")
    def test_claude_image_input_and_partial_events(self, run, prefix):
        def fake(argv, **kw):
            self.assertIn("--include-partial-messages", argv)
            self.assertEqual(argv[argv.index("--tools")+1], "")
            self.assertIn("--safe-mode", argv)
            inp = json.loads(kw["stdin"])
            self.assertEqual(inp["message"]["content"][-1]["type"], "image")
            cb = kw["on_line"]
            cb(json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "StructuredOutput"}}}))
            cb(json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"reply":"hello","code":""}'}}}))
            cb(json.dumps({"type": "result", "subtype": "success", "structured_output": {"reply": "hello", "code": ""}}))
            return 0, ""
        run.side_effect = fake
        got = []
        self.assertEqual(provider_stream.claude_stream({}, "p", [image_fixture()], on_event=got.append)["reply"], "hello")
        self.assertEqual(got[-1]["reply"], "hello")

    @patch("blend_workbench.provider_stream.cli_prefix", return_value=["codex-fixture"])
    def test_codex_protocol_isolation_and_stream(self, prefix):
        class RPC:
            closed = False
            def __init__(self, argv, **kw):
                self.notify_cb = kw["on_notification"]
            def notify(self, *args): pass
            def close(self): self.closed = True
            def call(self, method, args, **kw):
                if method == "config/read":
                    return {"config": {"mcp_servers": {"fixture": {}}, "apps": None, "plugins": None}}
                if method == "thread/start":
                    assert args["ephemeral"] and args["sandbox"] == "read-only"
                    assert args["config"]["mcp_servers"]["fixture"]["enabled"] is False
                    assert args["config"]["features"]["hooks"] is False
                    assert args["environments"] == []
                    return {"thread": {"id": "t"}}
                if method == "turn/start":
                    assert args["input"][-1]["type"] == "localImage"
                    assert Path(args["input"][-1]["path"]).is_file()
                    for method, params in [
                        ("item/agentMessage/delta", {"itemId": "i", "delta": '{"reply":"hi","code":""}'}),
                        ("item/completed", {"item": {"type": "agentMessage", "text": '{"reply":"hi","code":""}'}}),
                        ("turn/completed", {"turn": {"id": "v", "status": "completed"}}),
                    ]:
                        self.notify_cb({"method": method, "params": {"threadId": "t", "turnId": "v", **params}})
                    return {"turn": {"id": "v"}}
                return {}
        with patch("blend_workbench.provider_stream.JsonRpcProcess", RPC):
            got = []
            result = provider_stream.codex_stream({}, "p", [image_fixture()], on_event=got.append)
            self.assertEqual(result["reply"], "hi")
            self.assertGreater(len(got), 1)


class HTTPStreamingTests(unittest.TestCase):
    def setUp(self):
        self.delay = .6
        outer = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                outer.body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                try:
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n')
                    self.wfile.flush()
                    time.sleep(outer.delay)
                    self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.config = {"provider": "CHAT", "model": "fixture", "base_url": f"http://127.0.0.1:{self.server.server_port}/v1"}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_real_http_incremental_delivery(self):
        events, start = [], time.monotonic()
        result = provider_stream.api_stream(self.config, "p", on_event=lambda e: events.append(time.monotonic()-start))
        duration = time.monotonic()-start
        self.assertEqual(result["reply"], "Hello")
        self.assertLess(events[0], duration - .3)
        self.assertTrue(self.body["stream"])

    def test_real_http_cancel_stalled_socket(self):
        self.delay = 3
        cancel = threading.Event()
        start = time.monotonic()
        timer = threading.Timer(.2, cancel.set)
        with self.assertRaises(WorkbenchError):
            provider_stream.api_stream(self.config, "p", cancel=cancel, on_event=lambda e: timer.start())
        timer.join()
        self.assertLess(time.monotonic()-start, 1.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)

