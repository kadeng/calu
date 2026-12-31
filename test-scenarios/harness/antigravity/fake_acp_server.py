"""`agy acp` played from a script, for the tests of the Antigravity adapter.

It speaks ACP (JSON-RPC, one message per line) on stdin and stdout and runs calu's real hook
command, as `agy` 1.6.1 does. What `agy` does was measured on 2026-12-21
(`45923e43:agent/records/notes/harness-review-2026-12-21.md`), and this server does the same:

    a tool call    update "pending" ─► PreToolUse hook ─► session/request_permission
                   ─► the tool ─► PostToolUse hook ─► update "completed" or "failed"
    a model call   PreInvocation hook, before each
    session/load   sends the old conversation again as updates; session/resume and
                   session/fork do not
    a prompt while a turn runs   answers the earlier prompt at once ("end_turn"); the turn goes
                   on, and its end answers the new prompt
    a subagent     has a conversation id of its own; its calls are `<conversation>:<call>` in
                   ACP; a Stop hook runs when it is done

Usage: `python fake_acp_server.py SCRIPT.json [acp --gemini-dir DIR]`. With the second part, which
is how calu starts `agy`, the hook command is the one in `DIR/config/hooks.json`. The script:

    {"session_id": "root", "version": "1.6.1", "models": ["low", "neon"], "levels": ["low"],
     "exit_after_open": false,
     "holds": "session/new",               this request gets no answer; it writes the file "held"
     "writes_opening": false,              true: the parameters of session/new and the like are
                                           added to the file "opened.jsonl" in the project
     "answers_at_end": false,              true: the held request is answered when stdin ends
     "side": [[ACTION, ...], ...],         one list per side question. A session/fork while a
                                           session is open makes a conversation of its own
                                           ("side-1", "side-2", ...) that plays the next list;
                                           "text", "until", "fail" and "tool" are known there
     "turns": [[ACTION, ...], ...]}        one list per turn that a prompt starts

An action is one of:

    {"text": "..."}                        "$NOTES" gives what the hooks injected so far,
                                           "$PROMPTS" the prompts so far, both joined with "|"
    {"thinking": "..."}, {"usage": {...}}, {"sleep": seconds}
    {"until": "path"}                      waits until the file exists in the session's cwd
    {"stderr": "..."}                      writes to stderr as it is
    {"tool": "name", "input": {...}, "result": "...", "writes": {"path": "content"},
     "is_error": false, "call_id": "c1", "agent": "<conversation of a subagent>",
     "skip_hook": false,                   skip_hook: the PreToolUse hook does not run
     "runs_until_cancelled": false}        true: the call runs until an interrupt. `agy` answers
                                           the prompt then, and reports the end of the call and
                                           a last text after the answer
    {"stop": "<conversation>"}             the Stop hook of a subagent
    {"fail": "message"}                    ends the turn; the prompt is answered with this error

Standard library only. It writes the files an action names below the session's directory.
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

HOOK = [sys.executable, "-I", "-m", "calu.harness.adapters.antigravity.hook"]


def hook_of(gemini_dir: Path) -> list[str]:
    """Read the hook command that calu wrote into its directory for `agy`."""
    (hooks,) = json.loads((gemini_dir / "config" / "hooks.json").read_text("utf-8")).values()
    return ["/bin/sh", "-c", hooks["PreToolUse"][0]["hooks"][0]["command"]]


class Server:
    """One `agy acp` process."""

    def __init__(self, script: dict[str, Any], hook: list[str]) -> None:
        self.command = hook
        self.session_id = str(script.get("session_id", "agy-scripted-1"))
        self.version = str(script.get("version", "1.6.1"))
        self.models = list(script.get("models", ["gemini-4-hydrogen-low"]))
        self.levels = list(script.get("levels", ["low", "medium", "high"]))
        self.exit_after_open = bool(script.get("exit_after_open", False))
        self.holds = script.get("holds")
        self.writes_opening = bool(script.get("writes_opening", False))
        self.answers_at_end = bool(script.get("answers_at_end", False))
        self.turns = list(script.get("turns", []))
        self.side = list(script.get("side", []))
        self.is_open = False
        self.forks = 0
        self.cwd = os.getcwd()
        self.lock = threading.RLock()
        self.running: Any = None  # the id of the prompt that the end of the turn answers
        self.cancelled = threading.Event()
        self.calls = 0
        self.requests: dict[int, tuple[threading.Event, list[Any]]] = {}
        self.notes: list[str] = []
        self.late: list[Any] = []  # what an interrupted call still reports after the answer
        self.prompts: list[str] = []

    # ---------------------------------------------------------------- Messages

    def send(self, message: dict[str, Any]) -> None:
        """Write one message."""
        with self.lock:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            sys.stdout.flush()

    def update(self, kind: str, **fields: Any) -> None:
        """Send a `session/update`."""
        params = {"sessionId": self.session_id, "update": {"sessionUpdate": kind, **fields}}
        self.send({"method": "session/update", "params": params})

    def ask(self, method: str, params: dict[str, Any]) -> Any:
        """Send a request to calu and wait for its result."""
        number = 1000 + len(self.requests)
        done, box = threading.Event(), []
        self.requests[number] = (done, box)
        self.send({"id": number, "method": method, "params": params})
        done.wait(30)
        return box[0].get("result") if box else None

    def hook(self, event: str, conversation: str, **fields: Any) -> dict[str, Any]:
        """Run calu's hook command; an interrupt kills it, as `agy` does."""
        payload = {
            "hookEventName": event,
            "conversationId": conversation,
            "rootConversationId": self.session_id,
            "cwd": self.cwd,
            **fields,
        }
        with subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as process:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(json.dumps(payload))
            process.stdin.close()
            while process.poll() is None:
                if self.cancelled.is_set() and event != "Stop":
                    process.kill()
                time.sleep(0.01)
            answer = process.stdout.read()
        return json.loads(answer) if answer.strip() else {}

    # ---------------------------------------------------------------- A turn

    def model_call(self) -> None:
        """Run the hook that comes before a model call, and keep what it injects."""
        answer = self.hook("PreInvocation", self.session_id)
        for step in answer.get("injectSteps", []):
            self.notes.append(step["systemMessage"]["systemMessage"])

    def turn(self) -> None:
        """Play the next turn of the script and answer the prompt that is due at its end."""
        actions = self.turns.pop(0) if self.turns else []
        self.model_call()
        for action in actions:
            if self.cancelled.is_set():
                break
            if "fail" in action:
                with self.lock:
                    prompt, self.running = self.running, None
                    self.send({"id": prompt, "error": {"code": -32000, "message": action["fail"]}})
                return
            self.act(action)
            if "tool" in action and "agent" not in action:
                self.model_call()
        with self.lock:
            prompt, self.running = self.running, None
            reason = "cancelled" if self.cancelled.is_set() else "end_turn"
            self.send({"id": prompt, "result": {"stopReason": reason}})
        time.sleep(0.05)
        for late in self.late:
            late()
        self.late.clear()

    def act(self, action: dict[str, Any]) -> None:
        """Carry out one action."""
        if "tool" in action:
            self.tool(action)
        elif "stop" in action:
            self.hook("Stop", action["stop"])
        elif "stderr" in action:
            sys.stderr.write(action["stderr"])
            sys.stderr.flush()
        elif "usage" in action:
            self.update("usage_update", **action["usage"])
        elif "thinking" in action:
            content = {"type": "text", "text": action["thinking"]}
            self.update("agent_thought_chunk", content=content)
        elif "text" in action:
            known = {"$NOTES": "|".join(self.notes), "$PROMPTS": "|".join(self.prompts)}
            content = {"type": "text", "text": known.get(action["text"], action["text"])}
            self.update("agent_message_chunk", content=content)
        else:
            until = time.monotonic() + float(action.get("sleep", 20))
            path = Path(self.cwd, action["until"]) if "until" in action else None
            while time.monotonic() < until and not self.cancelled.is_set():
                if path is not None and path.exists():
                    break
                time.sleep(0.01)

    def tool(self, action: dict[str, Any]) -> None:
        """Make one tool call, with both gates and the hook after it."""
        self.calls += 1
        own_id = action.get("call_id", f"call_{self.calls}")
        conversation = action.get("agent", self.session_id)
        acp_id = own_id if conversation == self.session_id else f"{conversation}:{own_id}"
        name, given = action["tool"], action.get("input", {})
        call = {"id": own_id, "name": name, "args": given}

        def end(status: str, output: str) -> None:
            """Report how the call ended."""
            self.update("tool_call_update", toolCallId=acp_id, status=status, rawOutput=output)

        described = {"toolCallId": acp_id, "name": name, "title": name, "rawInput": given}
        self.update("tool_call", **described, status="pending")
        if not action.get("skip_hook"):
            answer = self.hook("PreToolUse", conversation, toolCall=call)
            if answer.get("decision") == "deny":
                end("failed", f"tool call denied by pre-tool hook: {answer.get('reason')}")
                return
        options = [
            {"optionId": f"{kind}_once", "kind": f"{kind}_once", "name": kind}
            for kind in ("allow", "reject")
        ]
        asked = {"sessionId": self.session_id, "toolCall": described, "options": options}
        answer = self.ask("session/request_permission", asked) or {}
        if answer.get("outcome", {}).get("optionId") != "allow_once":
            end("failed", "the user rejected the tool call")
            return
        if action.get("runs_until_cancelled"):
            self.cancelled.wait(30)
            words = {"type": "text", "text": "The command was cut off."}
            self.late.append(lambda: end("failed", "Command was terminated by signal."))
            self.late.append(lambda: self.update("agent_message_chunk", content=words))
            return
        for path, content in action.get("writes", {}).items():
            target = Path(self.cwd, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        result = action.get("result", "ok")
        failed = {"error": result} if action.get("is_error") else {}
        self.hook("PostToolUse", conversation, toolCall=call, result=result, **failed)
        end("failed" if failed else "completed", result)

    # ---------------------------------------------------------------- A side question

    def side_turn(self, number: Any, params: dict[str, Any]) -> None:
        """Play the next list of `side` in the fork that a prompt names, and answer the prompt.

        A tool call runs only if both gates let it. Then it writes the file "side-ran".
        """
        fork = params["sessionId"]
        asked = params["prompt"][0]["text"]

        def say(text: str) -> None:
            """Send a text of the fork."""
            update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text"}}
            update["content"]["text"] = text
            self.send({"method": "session/update", "params": {"sessionId": fork, "update": update}})

        for action in self.side.pop(0):
            if "fail" in action:
                self.send({"id": number, "error": {"code": -32000, "message": action["fail"]}})
                return
            if "until" in action:
                while not Path(self.cwd, action["until"]).exists():
                    time.sleep(0.01)
            elif "tool" in action:
                call = {"id": "side-call", "name": action["tool"], "args": {}}
                ids = {"conversationId": fork, "rootConversationId": fork}
                refusal = self.hook("PreToolUse", fork, toolCall=call, **ids)
                if refusal.get("decision") == "deny" and not action.get("skip_hook"):
                    say(f"[{refusal['reason']}]")
                    continue
                options = [
                    {"optionId": f"{kind}_once", "kind": f"{kind}_once"}
                    for kind in ("allow", "reject")
                ]
                gate = {"sessionId": fork, "toolCall": {"toolCallId": "x"}, "options": options}
                answer = self.ask("session/request_permission", gate) or {}
                if answer.get("outcome", {}).get("optionId") == "allow_once":
                    Path(self.cwd, "side-ran").touch()
            else:
                say(asked if action["text"] == "$ASKED" else action["text"])
        self.send({"id": number, "result": {"stopReason": "end_turn"}})

    # ---------------------------------------------------------------- Requests of calu

    def opened(self) -> dict[str, Any]:
        """Describe the open conversation."""
        return {
            "sessionId": self.session_id,
            "models": {"availableModels": [{"modelId": model} for model in self.models]},
            "configOptions": [
                {"id": "thought_level", "options": [{"value": level} for level in self.levels]}
            ],
        }

    def prompt(self, number: Any, params: dict[str, Any]) -> None:
        """Start a turn, or steer the running one."""
        self.prompts.append(params["prompt"][0]["text"])
        with self.lock:
            earlier, self.running = self.running, number
            if earlier is not None:
                self.send({"id": earlier, "result": {"stopReason": "end_turn"}})
                return
            self.cancelled.clear()
        threading.Thread(target=self.turn, daemon=True).start()

    def answer(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Answer a request that is done at once.

        Raises:
            ValueError: If a parameter is refused.
        """
        if method == "initialize":
            return {"protocolVersion": 1, "agentInfo": {"name": "agy", "version": self.version}}
        if method == "session/fork" and self.is_open:
            self.forks += 1
            return {"sessionId": f"side-{self.forks}"}
        if method == "session/close":
            with open("closed.txt", "a", encoding="utf-8") as log:
                log.write(params["sessionId"] + "\n")
        if method in ("session/new", "session/load", "session/resume", "session/fork"):
            self.is_open = True
            self.cwd = params["cwd"]
            if self.writes_opening:
                with open("opened.jsonl", "a", encoding="utf-8") as log:
                    log.write(json.dumps(params) + "\n")
            if method != "session/new":
                self.session_id = params["sessionId"]
            if method == "session/load":
                self.update("agent_message_chunk", content={"type": "text", "text": "OLD TEXT"})
            if method == "session/fork":
                self.session_id += "-fork"
            return self.opened()
        if method == "session/set_model" and params["modelId"] not in self.models:
            raise ValueError(f"unknown model {params['modelId']}")
        if method == "session/set_config_option" and params["value"] not in self.levels:
            raise ValueError(f"invalid value for {params['configId']}")
        return {}

    def serve(self) -> None:
        """Handle messages until stdin ends; then answer the held one with `answers_at_end`."""
        held: dict[str, Any] | None = None
        for line in sys.stdin:
            message = json.loads(line)
            method, number = message.get("method"), message.get("id")
            if method is None:
                done, box = self.requests[number]
                box.append(message)
                done.set()
            elif method == "session/cancel":
                self.cancelled.set()
            elif method == "session/prompt" and message["params"]["sessionId"].startswith("side-"):
                threading.Thread(
                    target=self.side_turn, args=(number, message["params"]), daemon=True
                ).start()
            elif method == "session/prompt":
                self.prompt(number, message["params"])
            elif method == self.holds:
                held = message
                Path("held").touch()
            else:
                try:
                    result = self.answer(method, message.get("params", {}))
                except ValueError as exc:
                    self.send({"id": number, "error": {"code": -32602, "message": str(exc)}})
                    continue
                self.send({"id": number, "result": result})
                if self.exit_after_open and method.startswith("session/"):
                    sys.stderr.write("\nlicence expired\n")
                    return
        if held is not None and self.answers_at_end:
            result = self.answer(held["method"], held.get("params", {}))
            self.send({"id": held["id"], "result": result})


if __name__ == "__main__":
    hook = hook_of(Path(sys.argv[4])) if sys.argv[2:4] == ["acp", "--gemini-dir"] else HOOK
    Server(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), hook).serve()
