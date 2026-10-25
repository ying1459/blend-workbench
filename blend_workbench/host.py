# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback-only MCP Apps host. Paid actions are initiated in the existing UI."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlparse

from .core import WorkbenchError, redact


class WorkbenchHost:
    def __init__(self, connection, on_import, target_label="Blender"):
        self.connection = connection
        self.on_import = on_import
        self.target_label = target_label
        self.import_lock = threading.Lock()
        self.imports = {}
        self.path_receipts = {}
        self.token = secrets.token_urlsafe(32)
        self.html = connection.workbench_html()
        self.initial = connection.call("tripo_open_workbench", {"view": "assets"})
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, code, body, content_type="application/json; charset=utf-8"):
                raw = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; frame-src blob:; connect-src 'self' data: blob:; img-src 'self' data: blob:; worker-src blob:; media-src data: blob:; font-src data:; frame-ancestors 'none'")
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def valid_host(self):
                return self.headers.get("Host") == f"127.0.0.1:{owner.server.server_port}"

            def do_GET(self):
                if not self.valid_host():
                    return self.respond(403, {"error": "Host rejected"})
                if urlparse(self.path).path != "/":
                    return self.respond(404, {"error": "Not found"})
                self.respond(200, (Path(__file__).parent / "host.html").read_text(encoding="utf-8"), "text/html; charset=utf-8")

            def do_POST(self):
                origin = f"http://127.0.0.1:{owner.server.server_port}"
                if not self.valid_host() or self.headers.get("Origin") not in {None, origin} or not secrets.compare_digest(self.headers.get("X-Workbench-Token", ""), owner.token):
                    return self.respond(403, {"error": "Invalid local capability"})
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 30 * 1024 * 1024:
                        return self.respond(413, {"error": "Request too large"})
                    data = json.loads(self.rfile.read(size))
                    route = urlparse(self.path).path
                    if route == "/bootstrap":
                        return self.respond(200, {"html": owner.html, "initial": owner.initial, "target": owner.target_label})
                    if route == "/downloads":
                        with owner.connection.download_lock:
                            entries = list(owner.connection.downloads)
                        return self.respond(200, {"paths": entries})
                    if route == "/import":
                        index = data.get("index")
                        with owner.connection.download_lock:
                            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(owner.connection.downloads):
                                raise WorkbenchError("请选择本次工作台下载的模型。")
                            path = owner.connection.downloads[index]
                        return self.respond(200, owner.request_import(path))
                    if route == "/imports":
                        with owner.import_lock:
                            receipts = [dict(r) for r in owner.imports.values()]
                        return self.respond(200, {"receipts": receipts, "target": owner.target_label})
                    if route == "/rpc":
                        method, params = data.get("method"), data.get("params", {})
                        if not isinstance(params, dict):
                            raise WorkbenchError("参数必须是对象。")
                        if method == "tools/call":
                            result = owner.connection.call(params["name"], params.get("arguments", {}), timeout=3700, from_ui=True)
                        elif method in {"resources/read", "resources/list", "resources/templates/list", "tools/list"}:
                            if method == "resources/read" and not str(params.get("uri", "")).startswith("ui://tripo-studio/"):
                                raise WorkbenchError("只读取 Tripo UI 资源。")
                            result = owner.connection.rpc.call(method, params, timeout=90)
                        else:
                            raise WorkbenchError("不支持的工作台请求。")
                        return self.respond(200, result)
                    return self.respond(404, {"error": "Not found"})
                except Exception as exc:
                    self.respond(400, {"error": redact(str(exc))})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}/#token={self.token}"

    def request_import(self, path):
        # Atomic idempotency for the same downloaded file within this host session.
        key = str(Path(path).resolve())
        with self.import_lock:
            previous = self.imports.get(self.path_receipts.get(key))
            if previous and previous['state'] != 'blocked':
                return dict(previous)
            if len(self.imports) >= 500:
                raise WorkbenchError('此工作台已有 500 个导入回执，请重新打开工作台。')
            rid = secrets.token_hex(16)
            receipt = {'id': rid, 'file': Path(path).name, 'target': self.target_label,
                       'state': 'queued', 'message': '等待 Blender 主线程导入…', 'updated': time.time()}
            self.imports[rid] = receipt
            self.path_receipts[key] = rid
        try:
            self.on_import(path, rid)
        except Exception as exc:
            self.finish_import(rid, 'blocked', redact(str(exc)))
        with self.import_lock:
            return dict(self.imports[rid])

    def finish_import(self, rid, state, message):
        if state not in {'running', 'succeeded', 'failed', 'blocked'}:
            raise WorkbenchError('Invalid import state')
        with self.import_lock:
            if rid not in self.imports:
                raise WorkbenchError('Unknown import receipt')
            receipt = self.imports[rid]
            if receipt['state'] in {'succeeded', 'failed', 'blocked'}:
                return
            receipt.update(state=state, message=redact(str(message)), updated=time.time())

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
