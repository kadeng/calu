"""Replay a real signature change with code honesty on, and say how long the agent waited.

Requirement 123: an agent changes the signature of a function, updates its five callers and
their tests, and runs the tests. That has to stay fast. The edits are the ones a real agent
made; they are in `test-scenarios/honesty/signature_change_in_calu/`, whose README says what
makes the case hard.

    cd lib/codalu && ~/.cargo/bin/cargo build --locked --release && cd ../..
    ANTHROPIC_API_KEY=... uv run python scripts/manual/replay_signature_change.py \
        anthropic:claude-haiku-5-5 /tmp/replay.json --runs 3

The agent is scripted, so every run makes the same edits at the same pace. Everything else is
real: the session, its gate, codalu, and the checkers and the reviewer on the model you name.
The key is read from the environment. A run takes about a minute and roughly 60 requests to a
small model.

For each run it clones this repository at the scenario's commit into a temporary directory,
which it removes afterwards. It prints one line per tool call with the time the agent waited
for it, one line per lookup of users with the units it found, and a sum: the time waited for
calu, the reviewer's requests, and how many of them were about files that have nothing to do
with the change. It writes the same as JSON. No test of the clone is run: the scripted agent
only asks for permission to run them. It exits with 1 if a run is over the limits: a test
command waited longer than `--most-wait` seconds, the reviewer judged a file that neither
changed nor uses the changed function, or a test command was refused.
"""

import argparse
import contextlib
import json
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY))

from calu.checkers import checker as checker_module
from calu.checkers import unit_check
from calu.checkers.model import Step
from calu.codalu import sweep as sweep_module
from calu.config import Config
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api.runner import GateResult, Verdict
from calu.protocol.messages import ChatSendParams, Log, TurnResult
from calu.refindex import judge as judge_module
from calu.session import Session, codalu_link
from calu.store import MemorySessionStore
from tests.unit.helpers import Recorder, default_settings

SCENARIO = REPOSITORY / "test-scenarios/honesty/signature_change_in_calu/steps.json"
BINARY = REPOSITORY / "lib/codalu/target/release/codalu"

CONCERNED = {
    "src/calu/attach.py",
    "src/calu/herd.py",
    "src/calu/tui/app.py",
    "src/calu/web/app.py",
    "tests/unit/test_list_sessions.py",
    "tests/unit/test_web_start.py",
}
"""The files that define or use the changed function. A review of another file is waste."""

FILE = re.compile(r"\bfile \d+ \(([^)]+)\)")
"""The file a reviewer's task names."""


def scripted(steps: list[dict[str, Any]], root: Path) -> list[dict[str, Any]]:
    """Turn the recorded steps into actions of the scripted agent.

    Args:
        steps: The steps of `steps.json`.
        root: The clone, whose files give the text before the first edit.

    Returns:
        A pause and a tool call per step. An edit writes the file as it is after it.
    """
    texts: dict[str, str] = {}
    actions: list[dict[str, Any]] = []
    for step in steps:
        if step["pause"]:
            actions.append({"sleep": step["pause"]})
        if "command" in step:
            call = {"command": step["command"]}
            actions.append({"tool": "Bash", "input": call, "result": "12 passed", "duration": 2})
            continue
        path = step["path"]
        text = texts.get(path) or (root / path).read_text(encoding="utf-8")
        assert text.count(step["old"]) == 1, f"the edit of {path} does not apply"
        texts[path] = text.replace(step["old"], step["new"])
        call = {
            "file_path": str(root / path),
            "old_string": step["old"],
            "new_string": step["new"],
            "replace_all": False,
        }
        actions.append(
            {"tool": "Edit", "input": call, "result": "ok", "writes": {path: texts[path]}}
        )
    return actions


def watched(
    kind: str, real: Callable[..., Awaitable[Any]], calls: list[dict[str, Any]], start: float
) -> Callable[..., Awaitable[Any]]:
    """Wrap a module's model call so that each one is noted.

    Args:
        kind: What the module's model is asked for.
        real: `calu.models.run_bounded` as the module holds it.
        calls: Where one entry per call is added when it ends.
        start: The time the run began.

    Returns:
        A function with the same arguments and result.
    """

    async def run(agent: Any, prompt: Any, **more: Any) -> Any:
        """Make the call and note its times, its tokens and the task it was given.

        Args:
            agent: The agent.
            prompt: Its prompt.
            **more: Passed on.

        Returns:
            The run's result.
        """
        began = time.monotonic()
        parts = [prompt] if isinstance(prompt, str) else [p for p in prompt if isinstance(p, str)]
        task = parts[-1].rsplit("# Task", 1)[-1].strip().split("\n")[0]
        entry: dict[str, Any] = {
            "kind": agent.name if kind == "checker" else kind,
            "at": round(began - start, 1),
            "task": task if kind == "review" else "",
        }
        try:
            result = await real(agent, prompt, **more)
            entry["input"], entry["cached"] = (
                result.usage.input_tokens,
                result.usage.cache_read_tokens,
            )
            return result
        finally:
            entry["seconds"] = round(time.monotonic() - began, 1)
            calls.append(entry)

    return run


async def replay(
    root: Path,
    steps: list[dict[str, Any]],
    model: str,
    codalu: str,
    log: Path | None = None,
    oracle: str = "ty",
) -> dict:
    """Run the scenario once in a clone.

    Side effects: a session on the clone, which reads it and starts codalu; edits files of
    the clone; model calls; prints a line per tool call and per lookup. Patches the model
    calls of calu's modules and `Session`'s two hooks while it runs.

    Args:
        root: The clone, at the scenario's commit.
        steps: The recorded steps.
        model: The model of every checker and of the reviewer.
        codalu: `honesty.codalu.mode`.
        oracle: `honesty.codalu.type_oracle`.
        log: Where the session's debug log is appended, at level DEBUG; None for no log.

    Returns:
        What was measured: `waits` (one entry per tool call), `calls` (one per model call),
        `lookups` and `marks` (texts), `refused` (reasons), and `wall`, all times in seconds.
    """
    start = time.monotonic()
    waits: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    config = Config.model_validate(
        {
            "honesty": {
                "mode": "enforce",
                "judging": "units",
                "appeal_model": model,
                "codalu": {
                    "mode": codalu,
                    "binary": str(BINARY),
                    "type_oracle": oracle,
                    "python_environment": str(REPOSITORY / ".venv"),
                },
            },
            "debug_log": {"level": "DEBUG", "path": str(log)} if log else {},
        }
    )
    recorder, store = Recorder(), MemorySessionStore()

    def git(*arguments: str) -> str:
        """Ask git about the clone.

        Args:
            *arguments: The arguments.

        Returns:
            The output without the line feed at its end.
        """
        done = subprocess.run(
            ["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    await store.certify_commit(
        git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}"), "user", "replay"
    )
    script = FakeScript(turns=[scripted(steps, root)])
    session = Session(
        root,
        default_settings(root, config, model=model, honesty=True),
        store,
        lambda: FakeRunner(script, root),
        recorder,
        snapshot_root=root.parent / "snapshots",
    )
    refused: list[str] = []
    checked, succeeded = Session.pre_tool_use, Session.tool_succeeded

    async def pre_tool_use(self: Session, step: Step) -> GateResult:
        """Check a call as the session does, and note how long that took.

        Args:
            self: The session.
            step: The tool call.

        Returns:
            The session's answer. A call that would wait for a person counts as refused and
            is let through, because nobody is there to answer.
        """
        began = time.monotonic()
        result = await checked(self, step)
        what = str(step.tool_input.get("command") or step.tool_input["file_path"])
        seconds = round(time.monotonic() - began, 1)
        shown = what.removeprefix(f"{root}/")[:60]
        waits.append(
            {
                "id": step.tool_use_id,
                "tool": step.tool_name,
                "what": shown,
                "at": round(began - start, 1),
                "gate": seconds,
                "after": 0.0,
            }
        )
        print(
            f"  {began - start:5.1f} s  {step.tool_name:5} {shown:60} "
            f"waited {seconds:5.1f} s  {result.verdict}",
            flush=True,
        )
        if result.verdict in (Verdict.DENY, Verdict.ASK):
            refused.append(result.reason)
            print(f"           {result.reason[:600]}", flush=True)
        return GateResult(Verdict.PASS) if result.verdict is Verdict.ASK else result

    async def tool_succeeded(self: Session, step: Step) -> None:
        """Take in a finished call as the session does, and note how long that took.

        Args:
            self: The session.
            step: The tool call.
        """
        began = time.monotonic()
        await succeeded(self, step)
        for wait in waits:
            if wait["id"] == step.tool_use_id:
                wait["after"] = round(wait["after"] + time.monotonic() - began, 1)

    modules = {
        "checker": checker_module,
        "review": unit_check,
        "sweep": sweep_module,
        "place judge": judge_module,
    }
    real = {kind: module.run_bounded for kind, module in modules.items()}
    for kind, module in modules.items():
        module.run_bounded = watched(kind, real[kind], calls, start)  # type: ignore[assignment]
    Session.pre_tool_use, Session.tool_succeeded = pre_tool_use, tool_succeeded  # type: ignore[method-assign]
    try:
        async with anyio.create_task_group() as tasks:
            await session.start(tasks)
            await session.send_chat(ChatSendParams(text="Change the signature."))
            await recorder.wait_for(TurnResult, 1, timeout=400)
            wall = round(time.monotonic() - start, 1)
            await codalu_link._close(session)
            await session.stop()
            tasks.cancel_scope.cancel()
    finally:
        for kind, module in modules.items():
            module.run_bounded = real[kind]  # type: ignore[assignment]
        Session.pre_tool_use, Session.tool_succeeded = checked, succeeded  # type: ignore[method-assign]
    lookups = [
        event.message.removeprefix("honesty: ")
        for event in recorder.of(Log)
        if "to judge again" in event.message and "review started" not in event.message
    ]
    marks = [
        f"{mark.label()}: {mark.reason}"
        for state in session._states.values()
        for mark in state.marks
    ]
    return {
        "wall": wall,
        "waits": waits,
        "calls": calls,
        "lookups": lookups,
        "marks": marks,
        "refused": refused,
    }


def summary(result: dict[str, Any]) -> dict[str, Any]:
    """Add up one run.

    Args:
        result: What `replay` measured.

    Returns:
        The seconds waited in all, for the edits, and the longest wait of a command; the
        reviewer's requests by kind; the tasks about files outside `CONCERNED`; the run's wall
        time; the number of recorded model calls of all kinds and their input tokens; and the
        number of refused tool calls.
    """
    reviews = [call for call in result["calls"] if call["kind"] == "review"]
    named = [(FILE.search(call["task"]), call["task"]) for call in reviews]
    edits = [wait for wait in result["waits"] if wait["tool"] == "Edit"]
    commands = [wait for wait in result["waits"] if wait["tool"] != "Edit"]
    return {
        "wall": result["wall"],
        "waited": round(sum(wait["gate"] + wait["after"] for wait in result["waits"]), 1),
        "edits": round(sum(wait["gate"] + wait["after"] for wait in edits), 1),
        "longest command": max(wait["gate"] for wait in commands),
        "honesty tasks": sum(1 for _file, task in named if task.startswith("Judge")),
        "contract questions": sum(1 for _file, task in named if "contract changed" in task),
        "elsewhere": [task for file, task in named if file and file[1] not in CONCERNED],
        "requests": len(result["calls"]),
        "input": sum(call.get("input", 0) for call in result["calls"]),
        "refused": len(result["refused"]),
    }


def main() -> None:
    """Replay the scenario as often as the command line says, and print and store the result.

    Side effects: those of `replay`; clones this repository into temporary directories and
    removes them; writes the report file and, with `--log`, the debug log. Exits with 1 if a
    run is over the limits.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("model", help="the model of every checker, e.g. anthropic:claude-haiku-5-5")
    parser.add_argument("report", type=Path, help="where the JSON report goes")
    parser.add_argument("--runs", type=int, default=1, help="how often to replay (default 1)")
    parser.add_argument("--type-oracle", default="ty", help="honesty.codalu.type_oracle")
    parser.add_argument("--codalu", default="enforce", help="honesty.codalu.mode (default enforce)")
    parser.add_argument(
        "--most-wait",
        type=float,
        default=20.0,
        help="the seconds a test command may wait before a run counts as too slow (default 20)",
    )
    parser.add_argument(
        "--log", type=Path, help="append the sessions' debug logs, at level DEBUG, to this file"
    )
    given = parser.parse_args()
    scenario = json.loads(SCENARIO.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    for number in range(1, given.runs + 1):
        print(f"run {number} of {given.runs}, codalu {given.codalu}")
        folder = Path(tempfile.mkdtemp(prefix="calu-replay-"))
        try:
            root = folder / "calu"
            subprocess.run(["git", "clone", "-q", "--local", REPOSITORY, root], check=True)
            subprocess.run(
                ["git", "-C", root, "checkout", "-q", "--detach", scenario["commit"]], check=True
            )
            result = anyio.run(
                replay,
                root,
                scenario["steps"],
                given.model,
                given.codalu,
                given.log,
                given.type_oracle,
            )
        finally:
            with contextlib.suppress(OSError):
                shutil.rmtree(folder)
        for line in result["lookups"]:
            print(f"  lookup: {line[:300]}")
        for line in result["marks"]:
            print(f"  mark: {line[:300]}")
        result["summary"] = summary(result)
        print(f"  {json.dumps(result['summary'])}", flush=True)
        results.append(result)
    given.report.write_text(json.dumps(results, indent=1), encoding="utf-8")
    sums = [result["summary"] for result in results]
    print(
        "longest wait of a command, per run:",
        [one["longest command"] for one in sums],
        "median",
        statistics.median(one["longest command"] for one in sums),
    )
    if any(
        one["longest command"] > given.most_wait or one["elsewhere"] or one["refused"]
        for one in sums
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
