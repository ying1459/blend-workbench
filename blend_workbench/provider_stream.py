# SPDX-License-Identifier: GPL-3.0-or-later
"""Real provider deltas. A terminal success is required before producing a proposal."""
import json
import queue
from pathlib import Path
import tempfile
import time

from . import media
from .core import JsonRpcProcess, WorkbenchError, cli_prefix, parse_reply, redact
from .streaming import Preview, check_cancel, http_events, process_lines


def api_stream(config, prompt, images=(), cancel=None, on_event=None):
    from .providers import response_schema, decode_reply, api_key
    model, mode = config.get("model", "").strip(), config["provider"]
    if not model:
        raise WorkbenchError("请填写或选择 API 模型 ID。")
    key, base = api_key(config), config["base_url"].rstrip("/")
    blocks = media.content(prompt, images, mode)
    headers, bearer = None, key
    if mode == "RESPONSES":
        route = "/responses"
        body = {"model": model, "stream": True, "store": False, "input": [{"role": "user", "content": blocks}],
                "text": {"format": {"type": "json_schema", "name": "blender_proposal", "strict": True, "schema": response_schema(config)}}}
    elif mode == "ANTHROPIC":
        route, bearer = "/messages", ""
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        body = {"model": model, "stream": True, "max_tokens": 8192, "messages": [{"role": "user", "content": blocks}]}
    else:
        route = "/chat/completions"
        body = {"model": model, "stream": True, "messages": [{"role": "user", "content": blocks}]}
    preview, terminal, reason = Preview(on_event, [key]), False, None
    for event, raw in http_events(base + route, key=bearer, headers=headers, body=body,
                                  timeout=config.get("timeout", 300), cancel=cancel):
        check_cancel(cancel)
        if raw == "[DONE]":
            if mode == "CHAT" and reason == "stop":
                terminal = True
                break
            raise WorkbenchError("流式输出缺少成功完成状态。")
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError()
        except ValueError as exc:
            raise WorkbenchError("流式事件不是有效 JSON。") from exc
        kind = data.get("type", event)
        if "error" in data or kind in {"error", "response.failed", "response.incomplete"}:
            raise WorkbenchError(redact("模型流式输出失败：" + json.dumps(data, ensure_ascii=False)[:1500], [key]))
        if mode == "RESPONSES":
            if kind == "response.output_text.delta":
                preview.feed(data.get("delta", ""))
            elif kind == "response.completed":
                response = data.get("response", {})
                if response.get("status") != "completed":
                    raise WorkbenchError("Responses 未成功完成。")
                final = "\n".join(c["text"] for item in response.get("output", [])
                                  for c in item.get("content", []) if c.get("type") == "output_text")
                if final:
                    preview.feed(final, replace=True, force=True)
                terminal = True
                break
        elif mode == "ANTHROPIC":
            if kind == "content_block_delta" and data.get("delta", {}).get("type") == "text_delta":
                preview.feed(data["delta"]["text"])
            elif kind == "message_delta":
                reason = data.get("delta", {}).get("stop_reason", reason)
            elif kind == "message_stop":
                if reason not in {"end_turn", "stop_sequence"}:
                    raise WorkbenchError("Anthropic 输出未完整结束：" + str(reason))
                terminal = True
                break
        else:
            choices = data.get("choices", [])
            if choices:
                choice = choices[0]
                delta = choice.get("delta", {}).get("content")
                if delta:
                    preview.feed(delta)
                if choice.get("finish_reason") is not None:
                    reason = choice["finish_reason"]
                    if reason != "stop":
                        raise WorkbenchError("模型输出未完整结束：" + str(reason))
    check_cancel(cancel)
    if not terminal or not preview.raw.strip():
        raise WorkbenchError("流式连接提前结束；草稿保留为预览，不生成可执行提案。")
    preview.feed("", force=True)
    return decode_reply(config, preview.raw)


def codex_stream(config, prompt, images=(), cancel=None, on_event=None):
    from .providers import response_schema, decode_reply, SYSTEM, api_key
    media.validate(images)
    events = queue.Queue(maxsize=4096)
    overflow = False
    def notification(message):
        nonlocal overflow
        if message.get("method") not in {"item/agentMessage/delta", "item/completed", "turn/completed", "error"}:
            return
        try:
            events.put_nowait(message)
        except queue.Full:
            overflow = True
    with tempfile.TemporaryDirectory(prefix="bw-codex-stream-") as temp:
        rpc = JsonRpcProcess(cli_prefix("codex", config.get("codex_path", "")) + ["app-server"],
                             cwd=temp, on_notification=notification)
        try:
            rpc.call("initialize", {"clientInfo": {"name": "blend_workbench", "version": "0.5.0"},
                                    "capabilities": {"experimentalApi": True}}, timeout=30)
            rpc.notify("initialized")
            check_cancel(cancel)
            effective = rpc.call("config/read", {"includeLayers": False, "cwd": temp}, timeout=30).get("config", {})
            # Per-thread overrides only. Never edit the user's config, credentials or integrations.
            disabled = {name: {"enabled": False} for name in (effective.get("mcp_servers") or {})}
            plugins = {name: {"enabled": False} for name in (effective.get("plugins") or {})}
            plugins["_default"] = {"enabled": False}
            apps = {name: {"enabled": False} for name in (effective.get("apps") or {})}
            apps["_default"] = {"enabled": False}
            features = {name: False for name in (
                "shell_tool", "unified_exec", "apply_patch_freeform", "apps", "connectors", "plugins",
                "codex_hooks", "hooks", "plugin_hooks", "multi_agent", "multi_agent_v2",
                "collab", "computer_use", "browser_use", "image_generation", "imagegenext",
                "memory_tool", "code_mode", "code_mode_host", "code_mode_only",
                "skill_mcp_dependency_install", "skill_search", "view_image")}
            overrides = {"mcp_servers": disabled, "plugins": plugins, "apps": apps, "features": features,
                         "web_search": "disabled", "skills": {"include_instructions": False},
                         "agents": {"enabled": False}, "notify": []}
            if config.get('reasoning_effort') in {'low','medium','high'}:
                overrides['model_reasoning_effort'] = config['reasoning_effort']
            started = rpc.call("thread/start", {"cwd": temp, "ephemeral": True, "sandbox": "read-only",
                "approvalPolicy": "never", "baseInstructions": config.get("_system", SYSTEM), "developerInstructions": "",
                "config": overrides, "environments": [], "dynamicTools": [],
                **({"model": config["model"]} if config.get("model") else {})}, timeout=45)
            tid = started["thread"]["id"]
            check_cancel(cancel)
            inputs = [{"type": "text", "text": prompt}]
            for i, im in enumerate(images):
                path = Path(temp) / ("image-" + str(i) + ".png")
                path.write_bytes(im["data"])
                inputs.extend([{"type": "text", "text": "Image: " + im["label"]}, {"type": "localImage", "path": str(path)}])
            turn = rpc.call("turn/start", {"threadId": tid, "input": inputs, "outputSchema": response_schema(config),
                                          "environments": []}, timeout=45)
            turn_id = turn["turn"]["id"]
            preview, current, final = Preview(on_event, [api_key(config)]), None, None
            start = time.monotonic()
            while True:
                check_cancel(cancel)
                if overflow:
                    raise WorkbenchError("Codex 事件队列溢出；已终止本次请求。")
                if time.monotonic() - start > config.get("timeout", 300):
                    raise WorkbenchError("Codex 流式请求超时。")
                try:
                    msg = events.get(timeout=.1)
                except queue.Empty:
                    if rpc.closed:
                        raise WorkbenchError("Codex 进程提前结束。")
                    continue
                method, params = msg["method"], msg.get("params", {})
                if params.get("threadId") != tid or params.get("turnId", turn_id) != turn_id:
                    continue
                if method == "item/agentMessage/delta":
                    ident = params.get("itemId")
                    preview.feed(params.get("delta", ""), replace=ident != current)
                    current = ident
                elif method == "item/completed":
                    item = params.get("item", {})
                    if item.get("type") == "agentMessage":
                        final = item.get("text", "")
                        preview.feed(final, replace=True, force=True)
                elif method == "error" and not params.get("willRetry", False):
                    raise WorkbenchError(redact(str(params.get("error", "Codex 请求失败"))))
                elif method == "turn/completed":
                    result = params.get("turn", {})
                    if result.get("status") != "completed" or not final:
                        raise WorkbenchError(redact("Codex 未完成：" + str(result.get("error") or result.get("status"))))
                    check_cancel(cancel)
                    return decode_reply(config, final)
        finally:
            # Closing only this owned ephemeral server interrupts its active turn.
            rpc.close()


def claude_stream(config, prompt, images=(), cancel=None, on_event=None):
    from .providers import response_schema, decode_reply, api_key
    media.validate(images)
    with tempfile.TemporaryDirectory(prefix="bw-claude-stream-") as temp:
        mcp = Path(temp) / "mcp.json"
        mcp.write_text('{"mcpServers":{}}', encoding="utf-8")
        argv = cli_prefix("claude", config.get("claude_path", "")) + [
            "--safe-mode", "--print", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages", "--tools", "", "--disallowedTools", "mcp__*",
            "--strict-mcp-config", "--mcp-config", str(mcp), "--no-session-persistence",
            "--json-schema", json.dumps(response_schema(config))]
        if config.get("model"):
            argv += ["--model", config["model"]]
        stdin = json.dumps({"type": "user", "message": {"role": "user", "content": media.content(prompt, images, "ANTHROPIC")},
                            "parent_tool_use_id": None, "session_id": ""}, ensure_ascii=False) + "\n"
        preview, final, structured = Preview(on_event, [api_key(config)]), None, False
        def line(value):
            nonlocal final, structured
            try:
                obj = json.loads(value)
            except ValueError as exc:
                raise WorkbenchError("Claude Code 输出不是有效 JSON Lines。") from exc
            if obj.get("type") == "result":
                if obj.get("is_error") or obj.get("subtype") not in {None, "success"}:
                    raise WorkbenchError(redact(str(obj.get("result") or obj.get("errors") or "Claude 请求失败")))
                final = obj.get("structured_output") or obj.get("result")
            elif obj.get("type") == "stream_event":
                event = obj.get("event", {})
                if event.get("type") == "content_block_start":
                    block = event.get("content_block", {})
                    if block.get("type") == "tool_use" and block.get("name") == "StructuredOutput":
                        structured = True
                        preview.feed("", replace=True)
                elif event.get("type") == "content_block_delta":
                    delta = event.get("delta", {})
                    if delta.get("type") == "input_json_delta" and structured:
                        preview.feed(delta.get("partial_json", ""))
                    elif delta.get("type") == "text_delta" and not structured:
                        preview.feed(delta.get("text", ""))
        rc, stderr = process_lines(argv, stdin=stdin, cwd=temp, timeout=config.get("timeout", 300), cancel=cancel, on_line=line)
        check_cancel(cancel)
        if rc or not final:
            raise WorkbenchError(redact(f"Claude Code 未完整结束 ({rc})：" + stderr[-2000:]))
        preview.feed(json.dumps(final, ensure_ascii=False) if isinstance(final, dict) else final, replace=True, force=True)
        return decode_reply(config, final)

