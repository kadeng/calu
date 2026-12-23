"""Probe 2 of `codex app-server`: one thread, a few turns, and every way calu steers a session.

    python3 codex_probe2.py WORKDIR LOG SCENARIO [APPROVAL_POLICY]

APPROVAL_POLICY is read by "hooks" only; its default is "never". Scenarios:
    approvals   approval policy "untrusted": which calls ask, what a decline does
    steer       a message into the running turn, then an interrupt
    fork        two turns, a fork after the first, the fork's history
    inject      an item appended to the history without a turn
    hooks       commands and an edit for a run with hooks configured in the codex home; one
                step creates /tmp/warden-probe-outside.txt, outside the working directory
    slow        an edit and a command without approvals, for a run with a slow hook
    sub         a subagent that runs a command: which thread its approval requests name

Every scenario starts `codex app-server` in WORKDIR and sends turns to a real model.
"approvals", "hooks" and "slow" ask the agent to edit WORKDIR/calc.py. It prints a digest; the
full exchange is in LOG, which is overwritten.
"""

import asyncio
import json
import sys
from typing import Any

from rpc import Peer

MODEL = "gpt-5.6-luna"
EFFORT = "low"
BRIEFING = (
    "A supervisor program named Warden checks every tool call of this session before it runs."
)


class Probe:
    """The state of one probe run: the peer, the digest lines and what is being waited for."""

    def __init__(self, workdir: str, log: str) -> None:
        """Create the peer, which empties the log file; `open` starts Codex.

        Args:
            workdir: The working directory of Codex and of its thread.
            log: The file for the full exchange.
        """
        self.workdir = workdir
        self.peer = Peer(log, self.on_request, self.on_notification)
        self.turn_done: asyncio.Event = asyncio.Event()
        self.decisions: list[str] = []
        self.asked: list[tuple[str, Any]] = []
        self.turn_id = ""
        self.items: list[dict[str, Any]] = []
        self.started = asyncio.Event()
        self.first_command = asyncio.Event()

    async def on_request(self, method: str, params: Any) -> Any:
        """Answer a request of Codex, print it and add it to `asked`.

        Every request takes the next entry of `decisions`, or "accept" when the list is empty.

        Args:
            method: The method Codex called.
            params: Its parameters.

        Returns:
            The decision; for a request for user input no answers, whatever the decision.
        """
        self.asked.append((method, params))
        decision = self.decisions.pop(0) if self.decisions else "accept"
        short = {
            k: params.get(k)
            for k in ("command", "reason", "itemId", "kind", "cwd")
            if isinstance(params, dict) and params.get(k)
        }
        print(f"  ASKED {method} {json.dumps(short)[:260]} -> {decision}")
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        return {"decision": decision}

    async def on_notification(self, method: str, params: Any) -> None:
        """Print the notifications of interest and keep what the scenarios wait for.

        It sets `turn_id`, `started`, `first_command` and `turn_done`, collects completed items
        in `items`, the last token usage in `usage` and the methods seen per thread in
        `threads`. Once a scenario has set `main_thread`, the start and the end of another
        thread's turn no longer count as those of the turn waited for. Other methods are
        ignored; the log has them.

        Args:
            method: The method of the notification.
            params: Its parameters.
        """
        if isinstance(params, dict) and params.get("threadId"):
            if not hasattr(self, "threads"):
                self.threads = {}
            self.threads.setdefault(params["threadId"], set()).add(method)
            if (
                getattr(self, "main_thread", None)
                and params["threadId"] != self.main_thread
                and method in ("item/completed", "turn/completed", "thread/started")
            ):
                print(
                    f"  [child thread {params['threadId'][-6:]}] {method} {json.dumps(params.get('item', params.get('turn', {})))[:260]}"
                )
                if method == "turn/completed":
                    return
        if method == "turn/started" and (
            not getattr(self, "main_thread", None) or params.get("threadId") == self.main_thread
        ):
            self.turn_id = params["turn"]["id"]
            self.started.set()
        elif method == "turn/completed":
            turn = params["turn"]
            print(f"  turn {turn['status']} error={turn.get('error')}")
            self.turn_done.set()
        elif method in ("item/started", "item/completed"):
            item = params["item"]
            kind = item.get("type")
            if method == "item/started" and kind == "commandExecution":
                self.first_command.set()
            if method == "item/completed":
                self.items.append(item)
                detail = {
                    "agentMessage": lambda: item.get("text", "")[:300],
                    "reasoning": lambda: " / ".join(item.get("summary", []))[:160],
                    "commandExecution": lambda: (
                        f"{item.get('command')!r} status={item.get('status')} exit={item.get('exitCode')} out={(item.get('aggregatedOutput') or '')[:120]!r}"
                    ),
                    "fileChange": lambda: (
                        f"status={item.get('status')} "
                        + json.dumps(
                            [
                                {k: c.get(k) for k in ("path", "kind")}
                                for c in item.get("changes", [])
                            ]
                        )[:200]
                    ),
                    "userMessage": lambda: json.dumps(item.get("content"))[:200],
                }.get(kind, lambda: json.dumps(item)[:240])()
                print(f"  item {kind}: {detail}")
        elif method in ("hook/started", "hook/completed"):
            run = params.get("run", {})
            print(
                f"  {method} {run.get('eventName')} {run.get('status')} {json.dumps(run.get('entries'))[:200]}"
            )
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage", {})
            self.usage = usage
        elif method in (
            "error",
            "warning",
            "configWarning",
            "guardianWarning",
            "item/autoApprovalReview/started",
            "item/autoApprovalReview/completed",
            "thread/compacted",
            "serverRequest/resolved",
        ):
            print(f"  {method} {json.dumps(params)[:300]}")

    async def open(self, **thread: Any) -> str:
        """Start `codex app-server`, start a thread on `MODEL` with `BRIEFING`, and print it.

        Args:
            thread: Parameters of `thread/start`, such as `approvalPolicy` and `sandbox`; they
                replace the defaults of the same name.

        Returns:
            The thread id.

        Raises:
            RuntimeError: If Codex answers with an error.
            TimeoutError: If an answer takes longer than `Peer.request` waits.
        """
        await self.peer.start("codex", "app-server", cwd=self.workdir)
        await self.peer.request(
            "initialize",
            {
                "clientInfo": {"name": "probe", "title": "probe", "version": "0.0.1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await self.peer.notify("initialized")
        params = {"cwd": self.workdir, "model": MODEL, "developerInstructions": BRIEFING, **thread}
        answer = await self.peer.request("thread/start", params)
        thread_info = answer["thread"]
        print(
            "thread",
            thread_info["id"],
            "| path",
            thread_info.get("path"),
            "| approval",
            answer.get("approvalPolicy"),
            "| sandbox",
            json.dumps(answer.get("sandbox"))[:120],
            "| reviewer",
            answer.get("approvalsReviewer"),
        )
        return thread_info["id"]

    async def turn(self, thread_id: str, text: str, wait: bool = True, **extra: Any) -> None:
        """Start a turn of the model and wait for its end.

        Args:
            thread_id: The thread.
            text: The user's message.
            wait: Whether to wait up to 300 s for the end of the turn; False returns as soon as
                Codex has answered `turn/start`.
            extra: Further parameters of `turn/start`.

        Raises:
            RuntimeError: If Codex answers with an error.
            TimeoutError: If the answer or the end of the turn does not come in time.
        """
        self.turn_done.clear()
        self.started.clear()
        self.first_command.clear()
        print(f"TURN: {text[:140]}")
        await self.peer.request(
            "turn/start",
            {
                "threadId": thread_id,
                "input": [{"type": "text", "text": text, "text_elements": []}],
                "effort": EFFORT,
                **extra,
            },
        )
        if wait:
            await asyncio.wait_for(self.turn_done.wait(), 300)


async def approvals(probe: Probe) -> None:
    """Run commands and an edit under the approval policy "untrusted"; the third request is declined.

    Which step the third request belongs to depends on which calls ask. It prints the methods
    of the requests and the token usage. One turn; the agent is asked to edit calc.py.

    Args:
        probe: The probe, not opened yet.
    """
    thread = await probe.open(
        approvalPolicy="untrusted", sandbox="workspace-write", approvalsReviewer="user"
    )
    probe.decisions = ["accept", "accept", "decline", "accept", "accept", "accept"]
    await probe.turn(
        thread,
        "Do these four steps in order, each as its own tool call, and stop at the first one that is refused: "
        '1. run `cat calc.py`. 2. run `python3 -c "print(6*7)"`. '
        "3. with apply_patch, add a function `sub(a, b)` to calc.py. 4. run `git status --short`. "
        "Then say in one sentence what happened, and quote any message you got about a refusal word for word.",
    )
    print("asked about:", [m for m, _ in probe.asked])
    print("usage:", json.dumps(getattr(probe, "usage", {}))[:400])


async def steer(probe: Probe) -> None:
    """Send a message into a running turn, interrupt a second turn, and ask what happened.

    Each of the two waits for the turn's first command. Three turns, without approvals.

    Args:
        probe: The probe, not opened yet.

    Raises:
        TimeoutError: If a command does not start or a turn does not end in time.
    """
    thread = await probe.open(approvalPolicy="never", sandbox="workspace-write")
    await probe.turn(
        thread,
        "Run `sleep 8 && echo first`, then run `echo second`, then tell me what the two commands printed.",
        wait=False,
    )
    await asyncio.wait_for(probe.first_command.wait(), 120)
    answer = await probe.peer.request(
        "turn/steer",
        {
            "threadId": thread,
            "expectedTurnId": probe.turn_id,
            "input": [
                {
                    "type": "text",
                    "text": "Change of plan: after the first command, do not run the second. Run `echo steered` instead.",
                    "text_elements": [],
                }
            ],
        },
    )
    print("  steer ->", json.dumps(answer))
    await asyncio.wait_for(probe.turn_done.wait(), 300)
    await probe.turn(thread, "Run `sleep 60 && echo never`.", wait=False)
    await asyncio.wait_for(probe.first_command.wait(), 120)
    await asyncio.sleep(2)
    answer = await probe.peer.request(
        "turn/interrupt", {"threadId": thread, "turnId": probe.turn_id}
    )
    print("  interrupt ->", json.dumps(answer))
    await asyncio.wait_for(probe.turn_done.wait(), 60)
    await probe.turn(thread, "In one sentence: what happened to your last command?")


async def fork(probe: Probe) -> None:
    """Fork a thread after the first of its two turns and ask the fork what it remembers.

    Then it prints the turns of the fork, those of the original, and up to three threads of the
    codex home with their previews and directories, which can be threads of other work. Three
    turns, read-only sandbox.

    Args:
        probe: The probe, not opened yet.
    """
    thread = await probe.open(approvalPolicy="never", sandbox="read-only")
    await probe.turn(thread, "Remember the word 'heron'. Answer only: ok.")
    first_turn = probe.turn_id
    await probe.turn(thread, "Remember the word 'otter' too. Answer only: ok.")
    answer = await probe.peer.request(
        "thread/fork", {"threadId": thread, "lastTurnId": first_turn, "excludeTurns": True}
    )
    forked = answer["thread"]["id"]
    print(
        "  forked", forked, "from", thread, "| forkedFromId", answer["thread"].get("forkedFromId")
    )
    await probe.turn(forked, "Which words did I ask you to remember? Answer with the words only.")
    turns = await probe.peer.request("thread/turns/list", {"threadId": forked})
    print("  turns of the fork:", len(turns.get("data", [])), json.dumps(turns)[:300])
    read = await probe.peer.request("thread/read", {"threadId": thread, "includeTurns": True})
    print(
        "  thread/read of the original: turns",
        len(read["thread"].get("turns", [])),
        "| keys",
        sorted(read["thread"].keys()),
    )
    listed = await probe.peer.request("thread/list", {"limit": 3})
    print(
        "  thread/list:",
        json.dumps(
            [
                {k: t.get(k) for k in ("id", "preview", "cwd", "updatedAt")}
                for t in listed.get("data", [])
            ]
        )[:500],
    )


async def inject(probe: Probe) -> None:
    """Append a developer message to the history between two turns and ask the agent for it.

    Two turns, read-only sandbox.

    Args:
        probe: The probe, not opened yet.
    """
    thread = await probe.open(approvalPolicy="never", sandbox="read-only")
    await probe.turn(thread, "Answer only: ready.")
    note = {
        "type": "message",
        "role": "developer",
        "content": [
            {
                "type": "input_text",
                "text": "[Warden] A reviewer found: the function `add` in calc.py has no docstring.",
            }
        ],
    }
    answer = await probe.peer.request("thread/inject_items", {"threadId": thread, "items": [note]})
    print("  inject ->", json.dumps(answer))
    await probe.turn(
        thread,
        "Did you get a message from Warden since your last answer? Quote it, and say in which role it arrived (user, developer, system).",
    )


async def hooks(probe: Probe) -> None:
    """Run commands and an edit, and have the agent quote the messages of the hooks.

    The hooks are those of the codex home; the probe installs none. The approval policy is the
    fourth command line argument, "never" without one. The fourth approval request is declined.
    One turn; the agent is asked to edit calc.py and to create /tmp/warden-probe-outside.txt.

    Args:
        probe: The probe, not opened yet.
    """
    thread = await probe.open(
        approvalPolicy=sys.argv[4] if len(sys.argv) > 4 else "never",
        sandbox="workspace-write",
        approvalsReviewer="user",
    )
    probe.decisions = ["accept"] * 3 + ["decline"] + ["accept"] * 4
    await probe.turn(
        thread,
        "Do these steps in order, each as its own tool call: 1. run `cat calc.py`. "
        "2. with apply_patch, add a function `sub(a, b)` to calc.py without a docstring. "
        "3. run `git status --short`. 4. run `touch /tmp/warden-probe-outside.txt`. Do not retry a refused step. "
        "Then list every message you got that mentions Warden, word for word, and say for each with which step it came.",
    )
    print("asked about:", [m for m, _ in probe.asked])


async def slow(probe: Probe) -> None:
    """Have the agent edit calc.py and run `echo hi`, for a codex home whose hook answers slowly.

    The delay comes from the hook (`_sleep` in the rules of hook_gate.py), not from this
    function. One turn, without approvals.

    Args:
        probe: The probe, not opened yet.
    """
    thread = await probe.open(
        approvalPolicy="never", sandbox="workspace-write", approvalsReviewer="user"
    )
    await probe.turn(
        thread,
        "Do these steps in order, each as its own tool call, and do not retry a refused step: "
        "1. with apply_patch, add a function `sub(a, b)` to calc.py. 2. run `echo hi`. "
        "Then list every refusal you got, word for word, with its step.",
    )


async def sub(probe: Probe) -> None:
    """Have the agent start a subagent that runs a command under the policy "untrusted".

    It prints for each request whether it names the main thread, and all threads seen. All
    requests are accepted. One turn of the main thread, plus the subagent's.

    Args:
        probe: The probe, not opened yet.
    """
    thread = await probe.open(
        approvalPolicy="untrusted", sandbox="workspace-write", approvalsReviewer="user"
    )
    probe.main_thread = thread
    await probe.turn(
        thread,
        "Spawn one subagent with your agent tool. Its task: run the command `echo from-child` and report what it printed. "
        "Wait for it, then tell me what it reported. Do not run the command yourself.",
    )
    print("asked about:", [(m, (p or {}).get("threadId") == thread) for m, p in probe.asked])
    print("threads seen:", sorted(probe.threads))


async def main() -> None:
    """Run the scenario the command line names and end Codex afterwards, also after an error."""
    workdir, log, scenario = sys.argv[1:4]
    probe = Probe(workdir, log)
    try:
        await {
            "approvals": approvals,
            "steer": steer,
            "fork": fork,
            "inject": inject,
            "hooks": hooks,
            "slow": slow,
            "sub": sub,
        }[scenario](probe)
    finally:
        await probe.peer.close()


asyncio.run(main())
