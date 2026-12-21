"""Scripted ACP server for Antigravity runner unit and contract tests (T4).

Reads a JSON script path from argv[1], speaks ACP JSON-RPC 2.0 over stdin/stdout, and invokes
the real `calu.harness.adapters.antigravity.hook` command (via the `CALU_AGY_HOOK_SOCKET` and
`CALU_AGY_HOOK_TOKEN` environment variables) for `PreInvocation`, `PreToolUse`, and
`PostToolUse` events, followed by `session/request_permission` (mirroring `agy acp` with
`"toolPermission": "strict"`).

Script JSON format:
    {
        "session_id": "agy-sess-1",
        "version": "1.6.1",
        "models": ["gemini-4-hydrogen-low"],
        "turns": [
            [
                {"text": "Hello"},
                {
                    "tool": "run_command",
                    "input": {"CommandLine": "echo hi"},
                    "writes": {"out.txt": "hi"},
                    "result": "ok",
                    "child_cid": "",        # optional: simulate a subagent call
                    "skip_hook": false,     # optional: simulate a failed/bypassed hook
                    "ask_permission": true  # default true; set false for hook-only tools
                }
            ]
        ]
    }
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


class ScriptedAcpServer:
    """Minimal synchronous ACP server driven by a JSON turn script."""

    def __init__(self, script: dict[str, Any]) -> None:
        self.script = script
        self.session_id = str(script.get("session_id") or "agy-scripted-1")
        self.version = str(script.get("version") or "1.6.1")
        self.models = list(script.get("models") or ["gemini-4-hydrogen-low"])
        self.turns: list[list[dict[str, Any]]] = list(script.get("turns") or [])
        self.turn_idx = 0
        self.call_seq = 0
        self.cwd = os.getcwd()
        self.cancelled = threading.Event()
        self.write_lock = threading.Lock()
        self.next_req_id = 1000
        self.pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self.injected_messages: list[str] = []
        self.model = self.models[0] if self.models else ""

    def send(self, msg: dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False)
        with self.write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def request_client(self, method: str, params: dict[str, Any]) -> Any:
        rid = self.next_req_id
        self.next_req_id += 1
        ev = threading.Event()
        box: list[dict[str, Any]] = []
        self.pending[rid] = (ev, box)
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        ev.wait(timeout=30.0)
        self.pending.pop(rid, None)
        if not box:
            raise RuntimeError(f"client did not answer {method}")
        return box[0].get("result")

    def run_hook(self, payload: dict[str, Any]) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, "-m", "calu.harness.adapters.antigravity.hook"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=os.environ,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        try:
            data = json.loads(proc.stdout)
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def _run_pre_invocation(self, cid: str, inv_num: int) -> None:
        ans = self.run_hook(
            {
                "hookEventName": "PreInvocation",
                "conversationId": cid,
                "rootConversationId": self.session_id,
                "cwd": self.cwd,
                "invocationNum": inv_num,
            }
        )
        for step in ans.get("injectSteps") or []:
            if isinstance(step, dict) and isinstance(step.get("systemMessage"), dict):
                text = step["systemMessage"].get("systemMessage")
                if isinstance(text, str):
                    self.injected_messages.append(text)

    def _run_prompt(self, req_id: Any, params: dict[str, Any]) -> None:
        _ = params
        self.cancelled.clear()
        actions = self.turns[self.turn_idx] if self.turn_idx < len(self.turns) else []
        self.turn_idx += 1

        self._run_pre_invocation(self.session_id, 0)
        inv = 1
        for action in actions:
            if self.cancelled.is_set():
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"stopReason": "cancelled"},
                    }
                )
                return
            if "sleep" in action:
                deadline = time.monotonic() + float(action["sleep"])
                while time.monotonic() < deadline and not self.cancelled.is_set():
                    time.sleep(0.02)
                continue
            if "usage" in action:
                self.notify(
                    "session/update",
                    {
                        "sessionId": self.session_id,
                        "update": {"sessionUpdate": "usage_update", **action["usage"]},
                    },
                )
                continue
            if "thinking" in action:
                self.notify(
                    "session/update",
                    {
                        "sessionId": self.session_id,
                        "update": {
                            "sessionUpdate": "agent_thought_chunk",
                            "content": {"type": "text", "text": action["thinking"]},
                        },
                    },
                )
                continue
            if "text" in action:
                text = str(action["text"])
                if text == "$INJECTED":
                    text = "|".join(self.injected_messages)
                self.notify(
                    "session/update",
                    {
                        "sessionId": self.session_id,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": text},
                        },
                    },
                )
                continue
            if "tool" in action:
                self._run_tool(action)
                self._run_pre_invocation(self.session_id, inv)
                inv += 1

        stop_reason = "cancelled" if self.cancelled.is_set() else "end_turn"
        self.send(
            {"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": stop_reason}}
        )

    def _run_tool(self, action: dict[str, Any]) -> None:
        self.call_seq += 1
        raw_call_id = str(action.get("call_id") or f"call_{self.call_seq}")
        child_cid = str(action.get("child_cid") or "")
        cid = child_cid or self.session_id
        acp_id = f"{child_cid}:{raw_call_id}" if child_cid else raw_call_id
        tool_name = str(action["tool"])
        tool_input = dict(action.get("input") or {})
        skip_hook = bool(action.get("skip_hook", False))
        ask_permission = bool(action.get("ask_permission", True))

        self.notify(
            "session/update",
            {
                "sessionId": self.session_id,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": acp_id,
                    "name": tool_name,
                    "title": tool_name,
                    "rawInput": tool_input,
                    "status": "pending",
                },
            },
        )

        # 1. PreToolUse hook (unless skipped to test fail-closed ACP second gate).
        if not skip_hook:
            hook_ans = self.run_hook(
                {
                    "hookEventName": "PreToolUse",
                    "conversationId": cid,
                    "rootConversationId": self.session_id,
                    "cwd": self.cwd,
                    "toolCall": {
                        "id": raw_call_id,
                        "name": tool_name,
                        "args": tool_input,
                    },
                }
            )
            if hook_ans.get("decision") == "deny":
                reason = str(hook_ans.get("reason") or "denied by hook")
                self.notify(
                    "session/update",
                    {
                        "sessionId": self.session_id,
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": acp_id,
                            "status": "failed",
                            "rawOutput": f"tool call denied by pre-tool hook: {reason}",
                        },
                    },
                )
                return

        # 2. ACP session/request_permission (strict mode second gate).
        if ask_permission:
            perm = self.request_client(
                "session/request_permission",
                {
                    "sessionId": self.session_id,
                    "toolCall": {
                        "toolCallId": acp_id,
                        "name": tool_name,
                        "title": tool_name,
                        "args": tool_input,
                        "rawInput": tool_input,
                    },
                    "options": [
                        {
                            "optionId": "allow_once",
                            "kind": "allow_once",
                            "name": "Allow once",
                        },
                        {
                            "optionId": "reject_once",
                            "kind": "reject_once",
                            "name": "Reject once",
                        },
                    ],
                },
            )
            selected = ((perm or {}).get("outcome") or {}).get("optionId")
            if selected != "allow_once":
                self.notify(
                    "session/update",
                    {
                        "sessionId": self.session_id,
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": acp_id,
                            "status": "failed",
                            "rawOutput": "tool call rejected by ACP permission gate",
                        },
                    },
                )
                return

        # 3. Execute scripted writes and emit completion + PostToolUse.
        for rel, content in (action.get("writes") or {}).items():
            target = Path(self.cwd) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")

        result = str(action.get("result", "ok"))
        is_error = bool(action.get("is_error", False))
        self.notify(
            "session/update",
            {
                "sessionId": self.session_id,
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": acp_id,
                    "status": "failed" if is_error else "completed",
                    "rawOutput": result,
                },
            },
        )
        post_payload: dict[str, Any] = {
            "hookEventName": "PostToolUse",
            "conversationId": cid,
            "rootConversationId": self.session_id,
            "cwd": self.cwd,
            "toolCall": {"id": raw_call_id, "name": tool_name, "args": tool_input},
            "result": result,
        }
        if is_error:
            post_payload["error"] = result
        self.run_hook(post_payload)

    def serve(self) -> None:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            msg = json.loads(line)
            if "method" not in msg and "id" in msg:
                rid = int(msg["id"])
                entry = self.pending.get(rid)
                if entry is not None:
                    ev, box = entry
                    box.append(msg)
                    ev.set()
                continue
            method = msg.get("method")
            req_id = msg.get("id")
            params = msg.get("params") or {}
            if method == "initialize":
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": 1,
                            "agentInfo": {
                                "name": "agy-scripted",
                                "version": self.version,
                            },
                            "agentCapabilities": {},
                        },
                    }
                )
            elif method in ("session/new", "session/load", "session/fork"):
                if params.get("cwd"):
                    self.cwd = str(params["cwd"])
                sid = (
                    self.session_id
                    if method != "session/fork"
                    else f"{self.session_id}-fork"
                )
                self.session_id = sid
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "sessionId": sid,
                            "models": {
                                "availableModels": [
                                    {"modelId": m} for m in self.models
                                ],
                            },
                        },
                    }
                )
            elif method == "session/set_model":
                model_id = str(params.get("modelId") or "")
                if self.models and model_id not in self.models:
                    self.send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32602,
                                "message": f"unknown model {model_id}",
                            },
                        }
                    )
                else:
                    self.model = model_id
                    self.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/cancel":
                self.cancelled.set()
            elif method == "session/prompt":
                threading.Thread(
                    target=self._run_prompt, args=(req_id, params), daemon=True
                ).start()
            elif req_id is not None:
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {}})


def main() -> None:
    script = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    ScriptedAcpServer(script).serve()


if __name__ == "__main__":
    main()
