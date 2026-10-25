# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapter to an installed Tripo Studio MCP connector, not to the paid API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading

from .core import JsonRpcProcess, WorkbenchError, executable


def discover_config(explicit=""):
    if explicit:
        paths = [Path(explicit).expanduser()]
    else:
        home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        paths = sorted(home.glob("plugins/cache/*/tripo-studio-plugin/*/.mcp.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths:
        if not path.is_file():
            continue
        try:
            servers = json.loads(path.read_text(encoding="utf-8-sig"))["mcpServers"]
            config = next(v for k, v in servers.items() if "tripo" in k.lower())
            return path, config
        except (ValueError, KeyError, StopIteration):
            continue
    raise WorkbenchError("未找到 Tripo Studio 连接器。请在设置中选择它的 .mcp.json 文件。")


def launch_spec(path, config):
    root = path.parent
    args = config.get("args", [])
    if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
        raise WorkbenchError("Tripo MCP 配置的 args 必须是字符串数组。")
    def expand(s):
        for macro in ("${CLAUDE_PLUGIN_ROOT}", "${CODEX_PLUGIN_ROOT}", "${PLUGIN_ROOT}"):
            s = s.replace(macro, str(root))
        return os.path.expandvars(s)
    command = expand(config.get("command", "node"))
    # Deliberately avoid generic shells and npx (which could install on connection).
    if Path(command).name.lower() not in {"node", "node.exe"}:
        raise WorkbenchError("Tripo 适配器要求本机 Node 可执行文件和已安装的 bootstrap.mjs。")
    command = executable("node", command if Path(command).is_absolute() else "")
    args = [expand(s) for s in args]
    env = os.environ.copy()
    env.update({k: expand(str(v)) for k, v in config.get("env", {}).items()})
    cwd = expand(config.get("cwd", str(root)))
    return [command, *args], cwd, env


class TripoConnection:
    def __init__(self, config_path="", blender_path=""):
        path, config = discover_config(config_path)
        argv, cwd, env = launch_spec(path, config)
        if blender_path:
            env["TRIPO_BLENDER_EXECUTABLE"] = blender_path
        self.rpc = JsonRpcProcess(argv, cwd=cwd, env=env)
        self.config_path = str(path)
        self.downloads = []
        self.download_lock = threading.Lock()
        try:
            self.rpc.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "blend-workbench", "version": "0.1.0"}}, timeout=180)
            self.rpc.notify("notifications/initialized")
            self.tools = self.rpc.call("tools/list", {}, timeout=45).get("tools", [])
            self.tool_map = {tool["name"]: tool for tool in self.tools}
        except Exception:
            self.rpc.close()
            raise

    def call(self, name, arguments=None, timeout=90, from_ui=False):
        tool = self.tool_map.get(name)
        if tool is None:
            raise WorkbenchError(f"连接器未公开 {name}；请更新 Tripo Studio 连接器。")
        visibility = tool.get("_meta", {}).get("ui", {}).get("visibility", ["model", "app"])
        if from_ui and "app" not in visibility:
            raise WorkbenchError("该工具未向工作台公开。")
        if not from_ui and "model" not in visibility:
            raise WorkbenchError("该工具仅由用户工作台调用。")
        result = self.rpc.call("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        if name == "tripo_download" and not result.get("isError"):
            self._remember_downloads(result.get("structuredContent", {}))
        return result

    def _remember_downloads(self, value):
        if isinstance(value, dict):
            # Prefer the connector's decoded Blender copy over the original GLB.
            candidate = value.get("blender_path") or value.get("path")
            if isinstance(candidate, str):
                p = Path(candidate)
                if p.is_file() and p.suffix.lower() in {".glb", ".gltf", ".fbx", ".obj", ".stl"}:
                    with self.download_lock:
                        resolved = str(p.resolve())
                        if resolved not in self.downloads:
                            self.downloads.append(resolved)
            for child in value.values():
                self._remember_downloads(child)
        elif isinstance(value, list):
            for child in value:
                self._remember_downloads(child)

    def workbench_html(self):
        tool = self.tool_map.get("tripo_open_workbench", {})
        meta = tool.get("_meta", {})
        uri = meta.get("ui", {}).get("resourceUri") or meta.get("ui/resourceUri")
        if not uri:
            raise WorkbenchError("连接器没有工作台资源，请安装带工作台的 Tripo Studio 版本。")
        result = self.rpc.call("resources/read", {"uri": uri}, timeout=45)
        for entry in result.get("contents", []):
            if "text/html" in entry.get("mimeType", "") and entry.get("text"):
                return entry["text"]
        raise WorkbenchError("Tripo 工作台资源为空。")

    def close(self):
        self.rpc.close()
