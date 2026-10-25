# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded incremental transports and display-only partial JSON. No bpy imports."""
from __future__ import annotations

import json
import queue
import re
import subprocess
import threading
import time
from urllib import error, parse, request

from .core import WorkbenchError, kill_process, process_options, redact

MAX_OUTPUT = 1_000_000


def check_cancel(cancel):
    if cancel and cancel.is_set():
        raise WorkbenchError("请求已取消；已提交的远端调用仍可能计费。")


def sse_events(response, cancel=None):
    """Read UTF-8 SSE lines, including CRLF, comments and multi-line data."""
    data, event, total, size = [], "", 0, 0
    while True:
        check_cancel(cancel)
        raw = response.readline(MAX_OUTPUT + 1)
        check_cancel(cancel)
        if not raw:
            break
        total += len(raw)
        if len(raw) > MAX_OUTPUT or total > 8_000_000:
            raise WorkbenchError("流式响应超过长度限制。")
        try:
            line = raw.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError as exc:
            raise WorkbenchError("流式响应不是有效 UTF-8。") from exc
        if not line:
            if data:
                yield event, "\n".join(data)
            data, event, size = [], "", 0
        elif line.startswith("data:"):
            value = line[5:].removeprefix(" ")
            size += len(value)
            if size > MAX_OUTPUT:
                raise WorkbenchError("单个流式事件过大。")
            data.append(value)
        elif line.startswith("event:"):
            event = line[6:].strip()
    # A non-terminated frame is intentionally dropped. Providers require terminal events.


def http_events(url, *, key="", headers=None, body=None, timeout=300, cancel=None):
    parsed = parse.urlparse(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise WorkbenchError("API 地址请勿包含账号、查询参数或片段。")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}):
        raise WorkbenchError("远程 API 使用 HTTPS；本地服务可使用 loopback HTTP。")
    hs = {"Accept": "text/event-stream", "Content-Type": "application/json"}
    if key:
        hs["Authorization"] = "Bearer " + key
    hs.update(headers or {})
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    response, stopped, reader = None, threading.Event(), None
    start = time.monotonic()
    try:
        check_cancel(cancel)
        req = request.Request(url, data=json.dumps(body, ensure_ascii=False).encode(), headers=hs)
        response = request.build_opener(NoRedirect).open(req, timeout=min(timeout, 30))
        if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
            raise WorkbenchError("此端点未返回 SSE；请关闭“流式输出”再手动发送，不自动重复计费请求。")
        # Windows socket shutdown can leave a blocking read pending. Keep socket I/O
        # on an owned reader and cancel this iterator without waiting for that read.
        events = queue.Queue(maxsize=32)
        def put(value):
            while not stopped.is_set():
                try:
                    events.put(value, timeout=.1)
                    return
                except queue.Full:
                    continue
        def receive():
            try:
                for item in sse_events(response, stopped):
                    put(("event", item))
                put(("eof", None))
            except Exception as exc:
                put(("error", exc))
            finally:
                response.close()
        reader = threading.Thread(target=receive, name="BW-SSE-reader", daemon=True)
        reader.start()
        while True:
            check_cancel(cancel)
            if time.monotonic() - start > timeout:
                raise WorkbenchError("流式请求超时。")
            try:
                kind, value = events.get(timeout=.1)
            except queue.Empty:
                continue
            if kind == "error":
                raise value
            if kind == "eof":
                break
            yield value
        check_cancel(cancel)
        if time.monotonic() - start > timeout:
            raise WorkbenchError("流式请求超时。")
    except error.HTTPError as exc:
        message = exc.read(3000).decode("utf-8", "replace")
        raise WorkbenchError(redact(f"API HTTP {exc.code}: {message}", [key, *hs.values()])) from exc
    except (error.URLError, OSError, ValueError) as exc:
        check_cancel(cancel)
        raise WorkbenchError(redact(f"流式连接中断：{exc}", [key, *hs.values()])) from exc
    finally:
        stopped.set()
        if response:
            if reader and reader.is_alive():
                try:
                    import socket
                    response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
                except (AttributeError, OSError):
                    pass
                # The reader owns close(); closing here can block on its buffer lock.
            else:
                response.close()


def process_lines(argv, *, stdin="", cwd=None, timeout=300, cancel=None, on_line=None):
    """Read stdout while the child is running; drain stderr concurrently with a bound."""
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", cwd=cwd, **process_options())
    events, stop, stderr = queue.Queue(maxsize=128), threading.Event(), []
    def put(value):
        while not stop.is_set():
            try:
                events.put(value, timeout=.1)
                return
            except queue.Full:
                continue
    def reader():
        total = 0
        try:
            while not stop.is_set():
                line = proc.stdout.readline(MAX_OUTPUT + 1)
                if not line:
                    break
                total += len(line)
                if len(line) > MAX_OUTPUT or total > 8_000_000:
                    put(("error", "CLI 流式输出超过限制。"))
                    return
                put(("line", line))
        except (OSError, ValueError) as exc:
            put(("error", str(exc)))
        finally:
            put(("eof", None))
    def errors():
        try:
            while True:
                chunk = proc.stderr.read(1024)
                if not chunk:
                    break
                stderr.append(chunk)
                if len(stderr) > 8:
                    del stderr[0]
        except (OSError, ValueError):
            pass
    def writer():
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
    workers = [threading.Thread(target=fn, daemon=True) for fn in (reader, errors, writer)]
    for worker in workers:
        worker.start()
    start = time.monotonic()
    try:
        while True:
            check_cancel(cancel)
            if time.monotonic() - start > timeout:
                raise WorkbenchError("CLI 请求超时。")
            try:
                kind, value = events.get(timeout=.1)
            except queue.Empty:
                continue
            if kind == "error":
                raise WorkbenchError(value)
            if kind == "eof":
                break
            if on_line:
                on_line(value)
        while proc.poll() is None:
            check_cancel(cancel)
            if time.monotonic() - start > timeout:
                raise WorkbenchError("CLI 请求超时。")
            time.sleep(.05)
        workers[1].join(timeout=.2)
        return proc.returncode, "".join(stderr)[-8000:]
    finally:
        stop.set()
        kill_process(proc)
        for worker in workers:
            worker.join(timeout=1)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass


def partial_string(raw, key):
    """Decode only complete JSON string escapes; partial output is NEVER executable."""
    match = re.search(r'"' + re.escape(key) + r'"\s*:\s*"', raw)
    if not match:
        return ""
    start, end = match.end(), match.end()
    while end < len(raw):
        if raw[end] == '"':
            break
        if raw[end] == "\\":
            if end + 1 >= len(raw):
                break
            if raw[end + 1] == "u":
                if end + 6 > len(raw):
                    break
                end += 6
            else:
                end += 2
        else:
            end += 1
    try:
        decoded = json.loads('"' + raw[start:end] + '"')
        # Don't send a half-surrogate to Blender's UTF-8 RNA layer.
        return decoded.encode("utf-8", "replace").decode("utf-8")
    except (ValueError, UnicodeError):
        return ""


class Preview:
    """Throttle snapshots, not tokens; complete accumulated text is redacted each time."""
    def __init__(self, callback=None, secrets=()):
        self.callback, self.secrets = callback, secrets
        self.raw, self.last, self.count = "", 0.0, 0

    def feed(self, delta, replace=False, force=False):
        if not isinstance(delta, str):
            raise WorkbenchError("流式文本事件格式错误。")
        self.raw = delta if replace else self.raw + delta
        if len(self.raw) > MAX_OUTPUT:
            raise WorkbenchError("模型输出超过 1 MB。")
        self.count += 1
        now = time.monotonic()
        if not self.callback or (not force and now - self.last < .08):
            return
        self.last = now
        raw = self.raw
        # Hold a trailing prefix of a known key, so split chunks cannot leak it.
        for secret in filter(None, self.secrets):
            for n in range(min(len(secret) - 1, len(raw)), 0, -1):
                if raw.endswith(secret[:n]):
                    raw = raw[:-n]
                    break
        raw = redact(raw, self.secrets)
        structured = raw.lstrip().startswith(("{", "```json"))
        reply = partial_string(raw, "reply") if structured else raw
        code = partial_string(raw, "code") if structured else ""
        self.callback({"reply": reply, "code_chars": len(code), "received": len(self.raw),
                       "preview": code[-1600:], "events": self.count, "at": now})

