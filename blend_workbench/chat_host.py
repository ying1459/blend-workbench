# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback capability host. HTTP threads only exchange data; they never import bpy."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import secrets
import threading
from urllib.parse import urlparse


class ChatHost:
    def __init__(self, cancel):
        self.token = secrets.token_urlsafe(32)
        self.cancel = cancel
        self.commands = queue.Queue(maxsize=32)
        self.lock = threading.Lock()
        self.snapshot = {'status': '正在连接 Blender…', 'ready': False}
        self.images = {}
        self.receipts = {}
        self.closed = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def reply(self, status, body, content_type='application/json; charset=utf-8'):
                raw = body if isinstance(body, bytes) else (body.encode('utf-8') if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode('utf-8'))
                self.send_response(status)
                for k, v in {'Content-Type': content_type, 'Content-Length': str(len(raw)), 'Cache-Control': 'no-store',
                             'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
                             'Content-Security-Policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"}.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def valid_host(self):
                return self.headers.get('Host') == f'127.0.0.1:{owner.server.server_port}'
            def do_GET(self):
                if not self.valid_host():
                    return self.reply(403, {'error': 'Host rejected'})
                if urlparse(self.path).path != '/':
                    return self.reply(404, {'error': 'Not found'})
                self.reply(200, (Path(__file__).parent / 'chat.html').read_bytes(), 'text/html; charset=utf-8')
            def do_POST(self):
                origin = f'http://127.0.0.1:{owner.server.server_port}'
                if not self.valid_host() or self.headers.get('Origin') not in {None, origin} or not secrets.compare_digest(self.headers.get('X-BW-Token', ''), owner.token):
                    return self.reply(403, {'error': 'Invalid local capability'})
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 7_000_000:
                        return self.reply(413, {'error': 'Request too large'})
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError('Expected object')
                    path = urlparse(self.path).path
                    if path == '/state':
                        with owner.lock:
                            body = {**owner.snapshot, 'commands': list(owner.receipts.values())[-32:]}
                        return self.reply(200, body)
                    if path == '/image':
                        with owner.lock:
                            image = owner.images.get(str(data.get('id', '')))
                        return self.reply(200, image, 'image/png') if image else self.reply(404, {'error': 'Image unavailable'})
                    if path != '/command':
                        return self.reply(404, {'error': 'Not found'})
                    ident, action = data.get('id'), data.get('action')
                    if not isinstance(ident, str) or len(ident) != 32 or any(c not in '0123456789abcdef' for c in ident):
                        raise ValueError('Invalid command ID')
                    if action not in {'send', 'stop', 'undo', 'new', 'switch', 'model', 'models', 'capture', 'reference', 'remove_image', 'tripo'}:
                        raise ValueError('Unknown action')
                    with owner.lock:
                        if ident in owner.receipts:
                            return self.reply(200, owner.receipts[ident])
                        if len(owner.receipts) >= 2000:
                            raise ValueError('本聊天窗口已达命令上限，请重新打开窗口。')
                        receipt = {'id': ident, 'action': action, 'state': 'queued'}
                        owner.receipts[ident] = receipt
                    try:
                        owner.commands.put_nowait(data)
                        if action == 'stop' and data.get('binding') == owner.snapshot.get('binding'):
                            # A threading.Event only; permits cooperative stop during Python execution.
                            owner.cancel()
                    except queue.Full:
                        owner.finish(ident, 'failed', 'Blender 命令队列已满，请稍后重试。')
                    return self.reply(200, receipt)
                except (ValueError, TypeError, KeyError) as exc:
                    return self.reply(400, {'error': str(exc)[:1000]})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name='BW-Chat-HTTP', daemon=True).start()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server.server_port}/#token={self.token}'

    def publish(self, snapshot, images=None):
        with self.lock:
            self.snapshot = snapshot
            if images:
                self.images.update(images)
            if len(self.images) > 100:
                for key in list(self.images)[:-100]:
                    self.images.pop(key, None)

    def finish(self, ident, state, message=''):
        with self.lock:
            if ident in self.receipts:
                self.receipts[ident] = {**self.receipts[ident], 'state': state, 'message': message[:2000]}

    def close(self):
        self.closed = True
        self.server.shutdown()
        self.server.server_close()
