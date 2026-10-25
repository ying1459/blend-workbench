# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender-independent utilities. No provider credentials are persisted here."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time


class WorkbenchError(RuntimeError):
    pass


def process_options():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}


def executable(name, explicit=""):
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise WorkbenchError(f"程序路径不存在：{p}")
        return str(p)
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    patterns = {
        "codex": ["AppData/Local/OpenAI/Codex/bin/*/codex.exe", ".local/bin/codex", ".npm-global/bin/codex"],
        "claude": [".local/bin/claude.exe", ".local/bin/claude", "AppData/Roaming/npm/claude.cmd"],
        "node": ["AppData/Local/Programs/nodejs/node.exe"],
    }
    hits = [p for pattern in patterns.get(name, []) for p in home.glob(pattern) if p.is_file()]
    if name == "node" and Path("C:/Program Files/nodejs/node.exe").is_file():
        hits.append(Path("C:/Program Files/nodejs/node.exe"))
    if hits:
        return str(max(hits, key=lambda p: p.stat().st_mtime))
    raise WorkbenchError(f"未找到 {name}，请先安装或填写可执行文件路径。")


def cli_prefix(name, explicit=""):
    path = Path(executable(name, explicit))
    if path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
        # Invoke the actual npm JS entry without shell expansion or cmd interpolation.
        entry = {"codex": "node_modules/@openai/codex/bin/codex.js",
                 "claude": "node_modules/@anthropic-ai/claude-code/cli.js"}.get(name)
        js = path.parent / entry if entry else None
        if js and js.is_file():
            return [executable("node"), str(js)]
        raise WorkbenchError("请选择原生 exe 或标准 npm 安装；不执行自定义 shell 包装脚本。")
    return [str(path)]


def kill_process(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **process_options())
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_process(argv, *, stdin="", cwd=None, timeout=240, cancel=None, env=None):
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", cwd=cwd, env=env, **process_options())
    start = time.monotonic()
    first = True
    try:
        while True:
            if cancel and cancel.is_set():
                raise WorkbenchError("请求已取消。")
            if time.monotonic() - start > timeout:
                raise WorkbenchError("请求超时；请检查连接状态。")
            try:
                out, err = proc.communicate(input=stdin if first else None, timeout=0.25)
                return proc.returncode, out, err
            except subprocess.TimeoutExpired:
                first = False
    finally:
        kill_process(proc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe:
                pipe.close()


def redact(text, secrets=()):
    value = str(text)
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)(bearer\s+)[^\s\"']+", r"\1[REDACTED]", value)
    value = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[REDACTED]", value)
    return value


def parse_reply(raw):
    """Strict structured response, with explicit fenced-code interoperability."""
    if isinstance(raw, dict):
        data = raw
    else:
        value = str(raw).strip()
        fence = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", value, re.S)
        if fence:
            value = fence.group(1).strip()
        try:
            data = json.loads(value)
        except json.JSONDecodeError:
            blocks = re.findall(r"```(?:python|py)\s*\n(.*?)```", str(raw), re.S)
            data = {"reply": re.sub(r"```(?:python|py)\s*\n.*?```", "", str(raw), flags=re.S).strip(),
                    "code": "\n\n".join(blocks)}
    if not isinstance(data, dict) or not isinstance(data.get("reply"), str) or not isinstance(data.get("code", ""), str):
        raise WorkbenchError("模型返回格式不正确：需要 reply 和 code 字符串。")
    code = data.get("code", "").strip()
    if len(code) > 250_000:
        raise WorkbenchError("生成脚本超过 250 KB 限制。")
    if code:
        try:
            compile(code, "<Workbench proposal>", "exec")
        except SyntaxError as exc:
            raise WorkbenchError(f"生成脚本语法错误（第 {exc.lineno} 行）：{exc.msg}") from exc
    return {"reply": data["reply"], "code": code}


class JsonRpcProcess:
    """Concurrent newline JSON-RPC client with bounded waits and exit propagation."""
    def __init__(self, argv, *, cwd=None, env=None, on_notification=None):
        self.on_notification = on_notification
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                     bufsize=1, cwd=cwd, env=env, **process_options())
        self.lock = threading.Lock()
        self.pending = {}
        self.sequence = 0
        self.closed = False
        self.last_error = ""
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()

    def _stderr(self):
        try:
            for line in self.proc.stderr:
                self.last_error = redact(line.strip())[:1500]
        except (ValueError, OSError):
            pass

    def _reader(self):
        try:
            for line in self.proc.stdout:
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                with self.lock:
                    target = self.pending.get(message.get("id"))
                if target and ("result" in message or "error" in message):
                    target.put(message)
                elif "id" in message and "method" in message:
                    self._send({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "Client method unsupported"}})
                elif "method" in message and self.on_notification:
                    self.on_notification(message)
        finally:
            with self.lock:
                self.closed = True
                waiting = list(self.pending.values())
            for target in waiting:
                target.put({"error": {"message": "连接进程已退出。"}})

    def _send(self, message):
        with self.lock:
            if self.closed or self.proc.poll() is not None:
                raise WorkbenchError("连接进程已退出。")
            try:
                self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise WorkbenchError("连接进程写入失败。") from exc

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def call(self, method, params=None, timeout=45):
        with self.lock:
            self.sequence += 1
            key = self.sequence
            target = queue.Queue()
            self.pending[key] = target
        try:
            self._send({"jsonrpc": "2.0", "id": key, "method": method, "params": params or {}})
            try:
                message = target.get(timeout=timeout)
            except queue.Empty as exc:
                self.notify("notifications/cancelled", {"requestId": key, "reason": "Client timeout"})
                raise WorkbenchError(f"{method} 响应超时；写入结果可能待确认，请勿重复提交。") from exc
            if "error" in message:
                raise WorkbenchError(redact(message["error"].get("message", "RPC 错误")))
            return message["result"]
        finally:
            with self.lock:
                self.pending.pop(key, None)

    def close(self):
        kill_process(self.proc)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
