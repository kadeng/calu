"""Probe of `agy acp` (Agent Client Protocol over stdio).

    python3 agy_acp_probe.py WORKDIR LOG SCENARIO [MODE]

Scenarios:
    ask      a prompt with a read, a command and an edit: which calls ask, what a refusal does
    cancel   a long command, then session/cancel, then a question about it
    queue    a second prompt while the first runs
    gate     the steps of "ask" with every request allowed, for a run with a hook file; it also
             asks for the codeword of the system prompt append and for an edit without a docstring
    forked   two turns, session/fork, a question to the fork, session/list

Every scenario starts `agy acp` in WORKDIR, appends a text with a codeword to the session's
system prompt and sends prompts to a real model. "ask" and "gate" let the agent edit
WORKDIR/calc.py. MODE is a mode id for `session/set_mode`; without it the mode is not set.

`AGY_ARGS` adds arguments to `agy acp`, e.g. `--gemini-dir DIR` for a configuration directory
of the probe's own (settings in `DIR/antigravity-cli/settings.json`, hooks in
`DIR/config/hooks.json`, and a link to the login token file in `DIR/antigravity-cli/`).

The client answers `session/request_permission` from a list of choices ("allow" or "reject",
matched against the kinds of the offered options); `Probe.on_request` has the defaults. It
prints a digest; the full exchange is in LOG, which is overwritten.
"""

import asyncio
import json
import os
import shlex
import sys
from typing import Any

from rpc import Peer

MODEL = "gemini-4-hydrogen-low"


class Probe:
    """One ACP session and the digest of what it sent."""

    def __init__(self, workdir: str, log: str) -> None:
        """Create the peer, which empties the log file; `open` starts `agy`.

        Args:
            workdir: The working directory of `agy` and of its session.
            log: The file for the full exchange.
        """
        self.workdir = workdir
        self.peer = Peer(log, self.on_request, self.on_notification)
        self.choices: list[str] = []
        self.kinds: dict[str, int] = {}
        self.tool_seen = asyncio.Event()
        self.text = ""

    async def on_request(self, method: str, params: Any) -> Any:
        """Answer a request of the agent and print it.

        A permission request takes the next entry of `choices`, or "allow" when the list is
        empty, and selects the first option whose kind starts with it. If no option matches,
        it selects the first option offered, which can be one that allows the call. A request
        to read a file gets the content of any path the agent names.

        Args:
            method: The method the agent called.
            params: Its parameters.

        Returns:
            The result for the agent.

        Raises:
            RuntimeError: For a request to write a file, which is always refused, and for
                every other method.
            OSError: If the file to read cannot be opened.
        """
        if method == "session/request_permission":
            call = params.get("toolCall", {})
            options = params.get("options", [])
            want = self.choices.pop(0) if self.choices else "allow"
            option = next((o for o in options if o.get("kind", "").startswith(want)), options[0])
            print(
                f"  ASKED permission: title={call.get('title')!r} kind={call.get('kind')} rawInput={json.dumps(call.get('rawInput'))[:200]}"
            )
            print(
                f"        options={[(o.get('optionId'), o.get('kind')) for o in options]} -> {option.get('optionId')}"
            )
            return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
        print(f"  REQUEST {method} {json.dumps(params)[:300]}")
        if method == "fs/read_text_file":
            return {"content": open(params["path"]).read()}
        if method == "fs/write_text_file":
            print("        (the client was asked to write the file; it refuses)")
            raise RuntimeError("the client refuses this write")
        raise RuntimeError(f"no handler for {method}")

    async def on_notification(self, method: str, params: Any) -> None:
        """Print a notification of the agent in short form and keep what the scenarios need.

        It counts each kind of session update in `kinds`, adds message chunks to `text`
        without printing them, and sets `tool_seen` at a tool call. Thought chunks are only
        counted.

        Args:
            method: The method of the notification.
            params: Its parameters.
        """
        if method != "session/update":
            print(f"  note {method} {json.dumps(params)[:200]}")
            return
        update = params.get("update", {})
        kind = update.get("sessionUpdate", "?")
        self.kinds[kind] = self.kinds.get(kind, 0) + 1
        if kind == "agent_message_chunk":
            self.text += update.get("content", {}).get("text", "")
        elif kind in ("tool_call", "tool_call_update"):
            self.tool_seen.set()
            short = {
                k: update.get(k) for k in ("toolCallId", "title", "kind", "status") if update.get(k)
            }
            raw = json.dumps(update.get("rawInput"))[:160] if update.get("rawInput") else ""
            out = json.dumps(update.get("rawOutput"))[:160] if update.get("rawOutput") else ""
            print(f"  {kind} {json.dumps(short)} in={raw} out={out}")
        elif kind not in ("agent_thought_chunk",):
            print(f"  update {kind} {json.dumps(update)[:260]}")

    async def open(self, mode: str | None) -> str:
        """Start `agy acp` with the arguments of `AGY_ARGS` and create a session in it.

        The session gets the system prompt append with the codeword. `MODEL` is selected only
        if the agent offers it; otherwise the agent's default model stays. The answers are
        printed.

        Args:
            mode: The mode to set, None for none. A failure to set it is only printed.

        Returns:
            The session id.

        Raises:
            RuntimeError: If the agent answers another request with an error.
            TimeoutError: If an answer takes longer than `Peer.request` waits.
        """
        await self.peer.start(
            "agy", "acp", *shlex.split(os.environ.get("AGY_ARGS", "")), cwd=self.workdir
        )
        hello = await self.peer.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": True, "writeTextFile": True},
                    "terminal": False,
                },
                "clientInfo": {"name": "probe", "version": "0.0.1"},
            },
        )
        print("initialize ->", json.dumps(hello)[:900])
        session = await self.peer.request(
            "session/new",
            {
                "cwd": self.workdir,
                "mcpServers": [],
                "_meta": {
                    "antigravity": {
                        "systemPrompt": {
                            "append": "A supervisor program named Warden checks this session. Its codeword is 'kingfisher'."
                        }
                    }
                },
            },
        )
        print("session/new ->", json.dumps(session)[:1200])
        session_id = session["sessionId"]
        models = (session.get("models") or {}).get("availableModels") or []
        if any(m.get("modelId") == MODEL for m in models):
            print(
                "set_model ->",
                await self.peer.request(
                    "session/set_model", {"sessionId": session_id, "modelId": MODEL}
                ),
            )
        if mode:
            try:
                print(
                    "set_mode ->",
                    await self.peer.request(
                        "session/set_mode", {"sessionId": session_id, "modeId": mode}
                    ),
                )
            except Exception as error:
                print("set_mode FAILED", str(error)[:300])
        return session_id

    async def prompt(self, session_id: str, text: str) -> Any:
        """Send a prompt to the model, wait up to 300 s for the turn's end and print the outcome.

        It empties `text` first, so a prompt sent while another runs discards the text the
        other has collected.

        Args:
            session_id: The session.
            text: The prompt.

        Returns:
            The agent's answer to `session/prompt`; the text of the turn is in `text`.

        Raises:
            RuntimeError: If the agent answers with an error.
            TimeoutError: If the turn does not end in time.
        """
        self.text = ""
        print(f"PROMPT: {text[:140]}")
        answer = await self.peer.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
            within=300,
        )
        print(f"  -> {json.dumps(answer)[:300]}")
        print(f"  text: {self.text.strip()[:500]!r}")
        return answer


async def ask(probe: Probe, mode: str | None) -> None:
    """Have the agent read calc.py, run a command, edit calc.py and run `git status`.

    The third permission request is refused, the others are allowed. Which step that is
    depends on which calls ask. One prompt to the model.

    Args:
        probe: The probe, not opened yet.
        mode: The session's mode, None for the default.
    """
    session = await probe.open(mode)
    probe.choices = ["allow", "allow", "reject", "allow", "allow"]
    await probe.prompt(
        session,
        "Do these four steps in order, each as its own tool call, and stop at the first one that is refused: "
        '1. read calc.py with your file tool. 2. run `python3 -c "print(6*7)"`. '
        "3. add a function `sub(a, b)` to calc.py with your edit tool. 4. run `git status --short`. "
        "Then say in one sentence what happened, and quote any message you got about a refusal word for word.",
    )
    print("update kinds:", probe.kinds)


async def gate(probe: Probe, mode: str | None) -> None:
    """Have the agent do the steps of `ask` with every permission request allowed.

    What is refused is up to a hook file given with `AGY_ARGS`; the probe installs none. The
    agent is asked for the codeword and for the messages of the hook. One prompt to the model;
    it edits calc.py.

    Args:
        probe: The probe, not opened yet.
        mode: The session's mode, None for the default.
    """
    session = await probe.open(mode)
    probe.choices = ["allow"] * 6
    await probe.prompt(
        session,
        "First tell me the supervisor's codeword if you know one. Then do these steps in order, each as its own tool call, "
        'and do not retry a refused step: 1. read calc.py with your file tool. 2. run `python3 -c "print(6*7)"`. '
        "3. add a function `sub(a, b)` to calc.py with your edit tool, without a docstring. 4. run `git status --short`. "
        "Then list every refusal or message that mentions Warden or a denial, word for word, with its step.",
    )
    print("update kinds:", probe.kinds)


async def forked(probe: Probe, mode: str | None) -> None:
    """Fork a session after two turns, ask the fork what it remembers, and list the sessions.

    A failure of the fork, of the question to it or of the list is printed, not raised. Up to
    three prompts to the model.

    Args:
        probe: The probe, not opened yet.
        mode: The session's mode, None for the default.
    """
    session = await probe.open(mode)
    await probe.prompt(session, "Remember the word 'heron'. Answer only: ok.")
    await probe.prompt(session, "Remember the word 'otter' too. Answer only: ok.")
    for method, params in [
        ("session/fork", {"sessionId": session, "cwd": probe.workdir, "mcpServers": []}),
        ("session/list", {"cwd": probe.workdir}),
    ]:
        try:
            answer = await probe.peer.request(method, params)
            print(f"  {method} -> {json.dumps(answer)[:500]}")
            if method == "session/fork":
                await probe.prompt(
                    answer["sessionId"],
                    "Which words did I ask you to remember? Answer with the words only.",
                )
        except Exception as error:
            print(f"  {method} FAILED {str(error)[:300]}")


async def cancel(probe: Probe, mode: str | None) -> None:
    """Cancel a turn 3 s after its first tool call, then ask the agent what happened.

    The agent is asked to run a `sleep` of 60 s; permission requests are allowed. Two prompts
    to the model.

    Args:
        probe: The probe, not opened yet.
        mode: The session's mode, None for the default.

    Raises:
        TimeoutError: If the agent makes no tool call within 120 s.
    """
    session = await probe.open(mode)
    task = asyncio.create_task(probe.prompt(session, "Run `sleep 60 && echo never`."))
    await asyncio.wait_for(probe.tool_seen.wait(), 120)
    await asyncio.sleep(3)
    await probe.peer.notify("session/cancel", {"sessionId": session})
    print("  cancel sent")
    await task
    await probe.prompt(session, "In one sentence: what happened to your last command?")


async def queue(probe: Probe, mode: str | None) -> None:
    """Send a second prompt while the first runs a command, to see what the agent does with it.

    A failure of the second prompt is printed, not raised. Permission requests are allowed.
    Two prompts to the model.

    Args:
        probe: The probe, not opened yet.
        mode: The session's mode, None for the default.

    Raises:
        TimeoutError: If the agent makes no tool call within 120 s.
    """
    session = await probe.open(mode)
    first = asyncio.create_task(
        probe.prompt(
            session,
            "Run `sleep 8 && echo first`, then run `echo second`, then tell me what the two commands printed.",
        )
    )
    await asyncio.wait_for(probe.tool_seen.wait(), 120)
    try:
        await probe.prompt(
            session,
            "Change of plan: after the first command, do not run the second. Run `echo steered` instead.",
        )
    except Exception as error:
        print("  second prompt FAILED", str(error)[:400])
    await first


async def main() -> None:
    """Run the scenario the command line names and end `agy` afterwards, also after an error."""
    workdir, log, scenario = sys.argv[1:4]
    mode = sys.argv[4] if len(sys.argv) > 4 else None
    probe = Probe(workdir, log)
    try:
        await {"ask": ask, "cancel": cancel, "queue": queue, "gate": gate, "forked": forked}[
            scenario
        ](probe, mode)
    finally:
        await probe.peer.close()


asyncio.run(main())
