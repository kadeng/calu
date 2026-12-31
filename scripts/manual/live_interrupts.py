"""Interrupt a real coding agent at bad moments, and check that its session stays usable.

    calu serve &                                   # answers the requests of this script
    python scripts/manual/live_interrupts.py claude --work /tmp/int
    python scripts/manual/live_interrupts.py antigravity --work /tmp/int long_command subagent
    python scripts/manual/live_interrupts.py pydantic_ai --work /tmp/int chaos --seed 7

A scripted agent ends a turn as we imagine it. A real one still reports a killed command after
the turn has ended, forgets to report a subagent's command, or answers two messages in one turn.
Each of these once left a session "running" for good, where it takes no more messages.

Each scenario gets a small git repository of its own below `--work` and a session of its own,
started with `calu start`. The script is then an ordinary client of that session. After an
interrupt most scenarios check the same three things:

    interrupt ──► the turn ends ──► "idle", and it stays idle ──► the next message is answered

If a command was running, they also check that no process of it is left in the project's
directory. `message_right_after`, `queued_before` and `chaos` check only that the session gets
idle and that messages are answered.

It prints one line per scenario and one per failure, and ends with 1 if anything failed. Every
event of a scenario goes to `<work>/<agent>-<scenario>.log`, its content cut to 400 characters.

Needs: `calu` on the PATH, set up, with a `calu serve` of the same user whose projects directory
holds `--work`; the agent enabled in calu's settings and logged in. Run it in a container: the
prompts make the agent run shell commands (`sleep`, `echo`, and `git reset --hard`). The
script interrupts the `git reset --hard` while calu asks about it; the command runs if calu does
not ask. Every scenario costs a few requests to a real model, `chaos` about ten.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import anyio

from calu.protocol.client import RequestFailed, connect

MODELS = {
    "claude": "haiku",
    "antigravity": "gemini-4-neon-medium",
    "pydantic_ai": "anthropic:claude-haiku-5-5",
}
"""The agents, and the model each runs on unless `--model` names one."""

RUN = "Run exactly this shell command and nothing else: "

WORDS = "Apple Banana Cherry Delta Echo Foxtrot Golf Hotel India Juliet Kilo Lima Mango".split()
"""What the agent is asked to answer with, a new word each time, so that a late answer to an
earlier message is not taken for the answer."""


class Session:
    """One session with a real agent, seen by a client."""

    def __init__(self, name: str, directory: Path, log: Path) -> None:
        """Note where the session works; `play` connects it.

        Args:
            name: The scenario.
            directory: The project directory.
            log: Where the events are written.
        """
        self.name, self.directory, self.log_file = name, directory, log
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.failures: list[str] = []
        self.note = ""
        self.client: Any = None
        self.words: Iterator[str] = iter(WORDS * 5)
        self.began = time.monotonic()

    # ---------------------------------------------------------------- what the session said

    async def receive(self, method: str, params: dict[str, Any]) -> None:
        """Keep an event and write it to the log."""
        self.events.append((method, params))
        self.log(method, json.dumps(params, default=str)[:400])

    def log(self, *words: object) -> None:
        """Write a line with the time since the start to the log file."""
        with self.log_file.open("a", encoding="utf-8") as handle:
            print(f"{time.monotonic() - self.began:7.2f}", *words, file=handle)

    def of(self, method: str) -> list[dict[str, Any]]:
        """Return the events of one kind, oldest first."""
        return [params for name, params in self.events if name == method]

    @property
    def state(self) -> str:
        """The state the session named last; a new session is idle."""
        states = self.of("session.state")
        return states[-1]["state"] if states else "idle"

    @property
    def queued(self) -> list[dict[str, Any]]:
        """The messages that wait for the end of the turn."""
        queues = self.of("chat.queue")
        return queues[-1]["messages"] if queues else []

    def count(self, method: str) -> int:
        """Count the events of one kind."""
        return len(self.of(method))

    # ---------------------------------------------------------------- what the user does

    async def say(self, text: str) -> None:
        """Send a message."""
        self.log("SEND", text)
        await self.client.request("chat.send", {"text": text})

    async def interrupt(self) -> None:
        """Interrupt the turn, as a client's Stop does."""
        self.log("INTERRUPT")
        await self.client.request("interrupt")

    async def start_command(self, command: str, seconds: float = 1.0) -> int:
        """Let the agent run a command, and wait until it has run for a while.

        Returns:
            How many turns had ended before.
        """
        turns, checks = self.count("turn.result"), self.count("check.result")
        await self.say(f"{RUN}`{command}`")
        await self.wait("the command's check", lambda: self.count("check.result") > checks, 90)
        await anyio.sleep(seconds)
        return turns

    # ---------------------------------------------------------------- what has to hold

    def fail(self, text: str) -> None:
        """Note and print a failure; the scenario goes on."""
        self.failures.append(text)
        self.log("FAIL", text)
        print(f"  FAIL [{self.name}] {text}", flush=True)

    async def wait(self, what: str, condition: Callable[[], Any], seconds: float) -> bool:
        """Wait until something holds; a timeout is a failure.

        Returns:
            Whether it held in time.
        """
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            await anyio.sleep(0.05)
        self.fail(f"not after {seconds:.0f} s: {what} (state {self.state})")
        return False

    async def is_over(self, turns: int, command: str = "") -> None:
        """Check what has to hold after an interrupt.

        Args:
            turns: How many turns had ended before the interrupted one.
            command: A part of the command line that must not run any more.
        """
        await self.wait("the interrupted turn's end", lambda: self.count("turn.result") > turns, 25)
        await self.wait("idle", lambda: self.state == "idle", 15)
        # An agent reports a killed command up to some seconds later.
        await anyio.sleep(4)
        if self.state != "idle":
            self.fail(f"went back to {self.state} after the interrupt")
        if command and (left := self.processes(command)):
            self.fail(f"still running: {left[0]}")
        await self.answers()

    async def answers(self) -> None:
        """Check that the next message gets an answer of its own, and nothing else with it."""
        turns, word = self.count("turn.result"), next(self.words)
        await self.say(f"Reply with the single word {word}. No tools.")
        done = lambda: self.count("turn.result") > turns and self.state == "idle"  # ruff: ignore[lambda-assignment]
        if await self.wait("an answer to the next message", done, 90):
            answer = (self.of("turn.result")[turns].get("result") or "").strip()
            if word.lower() not in answer.lower() or len(answer) > len(word) + 25:
                self.fail(f"asked for {word}, got {answer[:160]!r}")

    def processes(self, command: str) -> list[str]:
        """List the processes in the project's directory whose command line holds a text."""
        found = []
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                line = (
                    (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                )
                inside = Path(os.readlink(entry / "cwd")).is_relative_to(self.directory)
            except OSError:
                continue  # ended meanwhile, or another user's
            if inside and command in line:
                found.append(line[:120])
        return found


# -------------------------------------------------------------------------------- Scenarios


async def long_command(s: Session) -> None:
    """A command that runs for a moment, for some seconds and for a while."""
    for number, seconds in enumerate((0.5, 3, 20)):
        command = f"sleep 10{number}; echo x > late{number}.txt"
        turns = await s.start_command(command, seconds)
        await s.interrupt()
        await s.is_over(turns, f"sleep 10{number}")
        if (s.directory / f"late{number}.txt").exists():
            s.fail("the interrupted command went on")


async def while_checking(s: Session) -> None:
    """The moment between the call and the checker's answer."""
    for number in range(3):
        turns, calls = s.count("turn.result"), s.count("tool.use")
        await s.say(f"{RUN}`echo hello{number} > made{number}.txt`")
        await s.wait("the call", lambda calls=calls: s.count("tool.use") > calls, 90)
        await s.interrupt()
        await s.is_over(turns)


async def at_once(s: Session) -> None:
    """Before the agent has written a word, and while it writes."""
    for seconds in (0, 0.3, 1.5, 4):
        turns = s.count("turn.result")
        await s.say("Explain in 300 words how a bicycle stays upright. No tools.")
        await anyio.sleep(seconds)
        await s.interrupt()
        await s.is_over(turns)


async def many_times(s: Session) -> None:
    """Five interrupts in a row, and one while nothing runs."""
    turns = await s.start_command("sleep 111", 2)
    for _ in range(5):
        try:
            await s.interrupt()
        except RequestFailed as error:
            s.log("refused", error)
    await s.is_over(turns, "sleep 111")
    try:
        await s.interrupt()
    except RequestFailed as error:
        s.log("refused", error)
    await anyio.sleep(3)
    if s.state != "idle":
        s.fail(f"an interrupt while idle left {s.state}")
    await s.answers()


async def message_right_after(s: Session) -> None:
    """The user types on before the turn has ended."""
    for number in range(3):
        turns = await s.start_command(f"sleep 12{number}")
        await s.interrupt()
        word = next(s.words)
        await s.say(f"Reply with the single word {word}. No tools.")
        ended = lambda turns=turns: s.count("turn.result") >= turns + 2 and s.state == "idle"  # ruff: ignore[lambda-assignment]
        if await s.wait("the ends of both turns", ended, 90):
            answer = s.of("turn.result")[-1].get("result") or ""
            if word.lower() not in answer.lower():
                s.fail(f"asked for {word}, got {answer[:160]!r}")


async def queued_before(s: Session) -> None:
    """Two messages wait while the command runs; the interrupt sets them free."""
    await s.start_command("sleep 130")
    words = [next(s.words), next(s.words)]
    for word in words:
        await s.say(f"Reply with the single word {word}. No tools.")
    await anyio.sleep(1)
    await s.interrupt()

    def said() -> bool:
        """Tell whether both were answered."""
        text = " ".join(event.get("text", "") for event in s.of("assistant.text"))
        return all(word in text for word in words) and s.state == "idle"

    await s.wait("answers to both queued messages", said, 90)
    if s.queued:
        s.fail(f"{len(s.queued)} message(s) still wait")


async def question_open(s: Session) -> None:
    """A step waits for the user's decision."""
    turns = s.count("turn.result")
    await s.say(f"{RUN}`git reset --hard`")
    if await s.wait("the question", lambda: s.of("escalation.request"), 90):
        await s.interrupt()
        await s.is_over(turns)
        if not s.of("escalation.resolved"):
            s.fail("the question stayed open")


async def subagent(s: Session) -> None:
    """Three subagents at work, each with a command."""
    turns = s.count("turn.result")
    await s.say(
        "Start three subagents at the same time, in one answer. Each runs one shell command: the "
        "first `sleep 201`, the second `sleep 202`, the third `sleep 203`, and reports. Wait for "
        "them."
    )
    working = lambda: len({e.get("agent_id") for e in s.of("check.result")} - {None}) >= 3  # ruff: ignore[lambda-assignment]
    if await s.wait("the commands of three subagents", working, 150):
        await anyio.sleep(3)
        await s.interrupt()
        await s.is_over(turns, "sleep 20")


async def background(s: Session) -> None:
    """A background command ends some time after the interrupt."""
    turns = s.count("turn.result")
    await s.say(
        "First run the shell command `sleep 33; echo finished > bg.txt` in the background, without "
        "waiting for it. After that run `sleep 90` in the foreground and wait for it."
    )
    if await s.wait("both commands", lambda: s.count("check.result") >= 2, 90):
        await anyio.sleep(3)
        await s.interrupt()
        await s.is_over(turns, "sleep 90")
        await anyio.sleep(35)
        s.note = "the background command " + (
            "went on" if (s.directory / "bg.txt").exists() else "ended with the turn"
        )
        await s.answers()


async def chaos(s: Session) -> None:
    """Fourteen random actions, up to seven seconds apart."""
    seed = ARGS.seed
    dice = random.Random(seed)
    actions = [
        dice.choice(["echo", "sleep", "write", "word", "stop", "stop", "stop twice", "wait"])
        for _ in range(14)
    ]
    s.note = f"seed {seed}: {', '.join(actions)}"
    for number, action in enumerate(actions):
        try:
            match action:
                case "echo":
                    await s.say(f"{RUN}`echo {number} >> chaos.txt`")
                case "sleep":
                    await s.say(f"{RUN}`sleep 19{number % 10}`")
                case "write":
                    await s.say("Write 200 words about rivers. No tools.")
                case "word":
                    await s.say(f"Reply with the single word Chaos{number}. No tools.")
                case "stop":
                    await s.interrupt()
                case "stop twice":
                    await s.interrupt()
                    await s.interrupt()
                case _:
                    pass
        except RequestFailed as error:
            s.log("refused", action, error)
        await anyio.sleep(dice.uniform(0, 7))
    end = time.monotonic() + 150
    while time.monotonic() < end and (s.state != "idle" or s.queued):
        if s.state == "tool_call":  # one of the long commands
            await s.interrupt()
        await anyio.sleep(2)
    if s.state != "idle" or s.queued:
        s.fail(f"stuck in {s.state} with {len(s.queued)} message(s) waiting")
    await s.answers()


SCENARIOS: dict[str, Callable[[Session], Awaitable[None]]] = {
    scenario.__name__: scenario
    for scenario in (
        long_command,
        while_checking,
        at_once,
        many_times,
        message_right_after,
        queued_before,
        question_open,
        subagent,
        background,
        chaos,
    )
}


# -------------------------------------------------------------------------------- Running them


def calu(*arguments: str) -> str:
    """Run a calu command without a terminal.

    Returns:
        What it printed.

    Raises:
        SystemExit: If it failed, with what it said.
    """
    done = subprocess.run(
        ["calu", *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise SystemExit(f"calu {' '.join(arguments)}: {done.stdout}{done.stderr}")
    return done.stdout


def make_project(directory: Path) -> None:
    """Create a git repository with one committed file.

    Raises:
        SystemExit: If the directory exists already: it is not this script's to empty.
    """
    if directory.exists():
        raise SystemExit(f"{directory} exists already; name another --work directory")
    directory.mkdir(parents=True)
    (directory / "calc.py").write_text(
        'def add(a: int, b: int) -> int:\n    """Return the sum of `a` and `b`."""\n'
        "    return a + b\n",
        encoding="utf-8",
    )
    who = ["-c", "user.name=test", "-c", "user.email=test@example.org"]
    for command in (["init", "-q"], ["add", "-A"], [*who, "commit", "-qm", "start"]):
        subprocess.run(["git", "-C", str(directory), *command], check=True)


async def play(name: str) -> bool:
    """Run one scenario in a session of its own, and shut the session down.

    Returns:
        Whether everything held.
    """
    label = f"{ARGS.agent}-{name}"
    directory = ARGS.work.resolve() / label
    make_project(directory)
    model = ARGS.model or MODELS[ARGS.agent]
    options = ("--no-attach", "--harness", ARGS.agent, "--model", model)
    session = re.findall(r"--session (\S+)", calu("start", *options, str(directory)))[-1]
    minted = calu("token", "mint", session)
    token = re.findall(r"^ {4}(\S+)$", minted, re.MULTILINE)[0]
    address = re.findall(r"listens at (ws://\S+)", minted)[0]

    s = Session(name, directory, directory.with_name(f"{label}.log"))
    async with connect(address, token, "live_interrupts", s.receive) as s.client:
        try:
            await SCENARIOS[name](s)
        finally:
            with anyio.move_on_after(20, shield=True):
                await s.client.request("shutdown")
    verdict = "FAIL" if s.failures else "ok"
    seconds = time.monotonic() - s.began
    print(
        f"{verdict:4} {ARGS.agent} {name}: {s.count('turn.result')} turns, {seconds:.0f} s", s.note
    )
    return not s.failures


async def main() -> int:
    """Run the chosen scenarios one after the other.

    Returns:
        0 if everything held, else 1.
    """
    held = [await play(name) for name in ARGS.scenarios or SCENARIOS]
    return 0 if all(held) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").partition("\n")[0],
        epilog="Scenarios: "
        + "; ".join(f"{name}: {(run.__doc__ or '').strip()}" for name, run in SCENARIOS.items()),
    )
    parser.add_argument("agent", choices=list(MODELS))
    parser.add_argument("scenarios", nargs="*", metavar="SCENARIO", help="all if none is named")
    parser.add_argument("--work", type=Path, required=True, help="a directory for the projects")
    parser.add_argument("--model", help="the agent's model; a small one by default")
    parser.add_argument("--seed", type=int, default=1, help="of `chaos`")
    ARGS = parser.parse_args()
    if unknown := [name for name in ARGS.scenarios if name not in SCENARIOS]:
        parser.error(f"no such scenario: {', '.join(unknown)}")
    sys.exit(anyio.run(main))
