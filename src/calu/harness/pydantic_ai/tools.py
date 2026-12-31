"""The nine tools of calu's own coding agent, each behind the session's gate.

`shell`, `read_file`, `edit_file`, `write_file`, `glob_files`, `grep_files`, `ask_user`,
`write_todos`, `start_subagent`. The docstrings of the functions in `register_tools` are what the
model reads about its tools, so they are written for it and don't name calu (requirement 82).

The file tools run in the agent's process, not in the sandbox. That is calu's own process, or a
separate one as the user while calu runs as root
(`calu.harness.adapters.pydantic_ai.process`). So each of them checks that the file lies in the
project, links followed (`confine_path`). A search lists its files the way the rules do when they
check it (`calu.checkers.search.searched_files`): what git ignores, such as a `.env`, is in
neither list, unless the search is pointed at the ignored file or directory itself.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import anyio
from pydantic import BaseModel
from pydantic_ai import Agent, RunContext

from calu import asuser
from calu.checkers.model import Step, SubagentResult
from calu.checkers.search import SearchedFiles, searched_files
from calu.harness.api.runner import NOT_FROM_USER, ToolGate, Verdict
from calu.harness.api.tools import FileChange, Replacement, ToolDefinition
from calu.harness.pydantic_ai import grep_child
from calu.harness.pydantic_ai.claude_rules import ClaudeRules
from calu.harness.pydantic_ai.sandbox import run_shell_command, sandbox_prefix
from calu.harness.pydantic_ai.todos import Todo, render
from calu.paths import calu_private_dir_of
from calu.protocol.messages import Event, ToolResult, ToolUse, UserInput

MAX_READ_CHARS = 256_000
"""The most characters one `read_file` returns."""

MAX_FOUND_FILES = 500
"""The most files one `glob_files` returns."""

MAX_FOUND_LINES = 200
"""The most lines one `grep_files` returns."""

GREP_TIMEOUT_S = 10.0
"""How long `grep_files` may take."""

NOTE_HEAD = "---\nSupervisor note (not part of the tool's output):\n"
"""What stands between a tool's output and calu's remarks on the call; the briefing names it."""

Outcome = tuple[bool, str]
"""Whether a tool worked, and its output or what went wrong."""

type Caller = str | None
"""Who makes a call: the id of a subagent, which is the id of the call that started it, or None
for the main agent. It is the `deps` of a run, so every tool has it in its context."""

NESTED = (
    "You are a subagent yourself and cannot start another one. Do the work, or say in your report "
    "what is left."
)
"""What a subagent is told that wants to start one."""


@dataclass
class ToolRuntime:
    """What every tool of one agent shares."""

    workspace: Path
    gate: ToolGate
    emit: Callable[[Event], Awaitable[None]]
    note: Callable[[str], Awaitable[None]]
    """Sends the agent a message of calu's own (`Runner.send_note`)."""
    shell_env: Mapping[str, str]
    sandbox: bool
    """Whether commands run in bubblewrap."""
    sandbox_problem: str
    """Why they cannot, if they should; every command is refused then."""
    network: bool
    rules: ClaudeRules
    """Claude Code's `deny` and `ask` rules; none unless the user wants them here."""
    subagent: Callable[[str, str, str], Awaitable[Outcome]]
    """Runs a subagent to its end (`CodingAgent.run_subagent`): the id of the call that starts it,
    its description and its task."""
    changing: anyio.Lock = field(default_factory=anyio.Lock)
    """Held while a file is read, changed and written: subagents that work side by side may
    change the same one."""


class UserQuestion(BaseModel):
    """One question to the user."""

    question: str
    header: str = ""
    options: list[str] = []
    multi_select: bool = False


# ---------------------------------------------------------------- What the tools do


def confine_path(workspace: Path, raw: str) -> Path:
    """Resolve a path of the model and make sure it lies in the project.

    Args:
        workspace: The project directory.
        raw: A path, relative to the project or absolute; the file need not exist.

    Returns:
        The absolute path with every link followed.

    Raises:
        ValueError: If it is empty, lies outside the project, or in one of calu's own
            directories.
    """
    if not raw.strip():
        raise ValueError("the path is empty")
    root = workspace.resolve()
    path = (root / raw).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"{raw} is outside the project directory")
    if calu_private_dir_of(path) is not None:
        raise ValueError(f"{raw} is in a protected directory")
    return path


def _numbered(handle: TextIO) -> Iterator[tuple[int, str]]:
    """Read a text file line by line, a very long line in pieces.

    So a file of one huge line does not have to fit into the memory.

    Args:
        handle: The open file.

    Yields:
        The number of a line, from 1, and the line, or a piece of it with at most
        `MAX_READ_CHARS` + 1 characters. All pieces of a line have its number.
    """
    number = 1
    while piece := handle.readline(MAX_READ_CHARS + 1):
        yield number, piece
        number += piece.endswith("\n")


def read_lines(workspace: Path, path: str, offset: int, limit: int) -> Outcome:
    """Read lines of a text file.

    Args:
        workspace: The project directory.
        path: The file.
        offset: Number of the first line, from 1.
        limit: The most lines to read.

    Returns:
        The lines with their numbers, cut at `MAX_READ_CHARS`; or why there are none.

    Raises:
        ValueError: If the path is refused (`confine_path`) or the file is not UTF-8.
        OSError: If the file cannot be read.
    """
    target = confine_path(workspace, path)
    if not target.is_file():
        return False, f"there is no file {path}"
    taken: list[str] = []
    size = 0
    with target.open(encoding="utf-8") as handle:
        for number, line in _numbered(handle):
            if number < offset:
                continue
            if number >= offset + limit:
                break
            if "\0" in line:
                return False, f"{path} is a binary file"
            size += len(line)
            if size > MAX_READ_CHARS:
                rest = f"read on from line {number}" if taken else f"line {number} is too long"
                taken.append(f"... [cut here; {rest}]")
                break
            taken.append(f"{number}: {line.rstrip('\n')}")
    return True, "\n".join(taken) or "(no lines there)"


def change_file(workspace: Path, change: FileChange) -> Outcome:
    """Carry out an edit or a write.

    The new text comes from `FileChange.result`, which the checkers' diff and the honesty
    check are computed with as well, so all three see the same file.

    Args:
        workspace: The project directory.
        change: The change, with the path as the model gave it.

    Returns:
        Whether the file was written, and a sentence about it.

    Raises:
        ValueError: If the path is refused (`confine_path`) or the file is not UTF-8.
        OSError: If the file cannot be read or written.
    """
    target = confine_path(workspace, change.path)
    # newline="" keeps the file's own line ends.
    before = target.read_text(encoding="utf-8", newline="") if target.exists() else None
    after = change.result(before)
    if after is None:
        return False, f"nothing was changed: old_string does not occur in {change.path}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(after, encoding="utf-8", newline="")
    return True, f"{change.path} was written"


Hides = Callable[[Path], bool]
"""Says whether a search has to leave a file out (`ClaudeRules.hides`)."""


def project_files(
    workspace: Path, directory: str, glob: str, hides: Hides | None = None
) -> tuple[dict[str, Path], list[str]]:
    """List the files a search looks at.

    Args:
        workspace: The project directory.
        directory: Where to search, or a single file.
        glob: Which files, as `searched_files` takes it; "" for all.
        hides: Which files to leave out.

    Returns:
        The files by their name relative to the project, without symbolic links and without
        those that git ignores; and a remark if the listing is incomplete and one if `hides`
        left files out. If `directory` is itself a file or directory that git ignores, it is
        searched all the same.

    Raises:
        ValueError: If the path is refused (`confine_path`).
        FileNotFoundError: If there is nothing at the path.
    """
    root = workspace.resolve()
    base = confine_path(workspace, directory)
    if not base.exists():
        raise FileNotFoundError(f"there is no {directory}")
    if base.is_file():
        listed = SearchedFiles([str(base)])
    else:
        listed = searched_files(base, [glob] if glob else [], root=root)
    paths = [Path(text) for text in listed.files]
    files = {p.relative_to(root).as_posix(): p for p in paths if not p.is_symlink()}
    remarks = []
    if not listed.complete:
        remarks.append("[not every file was looked at: the directory is too large]")
    hidden = [name for name, path in files.items() if hides is not None and hides(path)]
    if hidden:
        remarks.append(f"[{len(hidden)} files were left out: a permission rule covers them]")
    return {name: path for name, path in files.items() if name not in hidden}, remarks


def findings(lines: list[str], limit: int, remarks: list[str]) -> Outcome:
    """Word the result of a search.

    Args:
        lines: What was found.
        limit: The most lines to show.
        remarks: Why files are missing.

    Returns:
        True and the lines, with a remark if some are left out or some files were.
    """
    shown = lines[:limit]
    if len(lines) > limit:
        shown.append(f"... [cut after {limit}; narrow the search down]")
    return True, "\n".join([*shown, *remarks]) or "(nothing found)"


def find_files(workspace: Path, directory: str, glob: str, hides: Hides | None = None) -> Outcome:
    """List files by name.

    Args:
        workspace: The project directory.
        directory: Where to look.
        glob: Which files.
        hides: Which files to leave out.

    Returns:
        Their names in order, at most `MAX_FOUND_FILES`.

    Raises:
        ValueError: If the path is refused (`confine_path`).
        OSError: If there is nothing at the path.
    """
    files, remarks = project_files(workspace, directory, glob, hides)
    return findings(sorted(files), MAX_FOUND_FILES, remarks)


def find_lines(
    workspace: Path, directory: str, glob: str, pattern: str, hides: Hides | None = None
) -> Outcome:
    """Search files for a regular expression, in a process that can be stopped.

    The process gets no variable of this process's environment, because the agent's commands
    can read the environment of a process of their user. It runs as the user calu works for
    (`calu.asuser.child`).

    Args:
        workspace: The project directory.
        directory: Where to search, or a single file.
        glob: Which files; "" for all.
        pattern: The regular expression.
        hides: Which files to leave out.

    Returns:
        The matching lines (`calu.harness.pydantic_ai.grep_child`), at most
        `MAX_FOUND_LINES`, and a remark if files were too large to be searched; or why there
        are none.

    Raises:
        ValueError: If the path is refused (`confine_path`).
        OSError: If there is nothing at the path, or the process cannot be started.
    """
    files, remarks = project_files(workspace, directory, glob, hides)
    asked = {
        "pattern": pattern,
        "files": [[name, str(path)] for name, path in files.items()],
        "limit": MAX_FOUND_LINES + 1,
    }
    try:
        done = subprocess.run(
            [sys.executable, "-I", grep_child.__file__],
            input=json.dumps(asked),
            capture_output=True,
            text=True,
            timeout=GREP_TIMEOUT_S,
            check=False,
            **asuser.child({}),
        )
    except subprocess.TimeoutExpired:
        return False, f"the search took longer than {GREP_TIMEOUT_S:g} s; narrow it down"
    if done.returncode:
        return False, done.stderr.strip()
    answer = json.loads(done.stdout)
    if answer["too_large"]:
        largest = f"{grep_child.MAX_FILE_BYTES // 1024**2} MiB"
        remarks.append(f"[{answer['too_large']} files larger than {largest} were not searched]")
    return findings(answer["lines"], MAX_FOUND_LINES, remarks)


# ---------------------------------------------------------------- The gate around them


async def gated(
    rt: ToolRuntime,
    ctx: RunContext[Caller],
    name: str,
    given: dict[str, Any],
    act: Callable[[], Awaitable[Outcome]],
    remarks: list[str] | None = None,
    definition: ToolDefinition | None = None,
) -> str:
    """Ask the gate about a call, carry it out if it may run, and report both.

    The order matters to the session: it takes back the call's locks and compares the files
    with their state before when it hears of the result. So a command's writes are reviewed,
    and an edit is reported as done, before `ToolResult` is emitted.

    Args:
        rt: The agent's tool runtime.
        ctx: Pydantic AI's context of the call; its id names the call.
        name: The tool.
        given: Its input, as the gate and the clients see it.
        act: Does the work.
        remarks: What calu says about the call besides the gate; `act` may add to the list.
        definition: What the tool says about itself, for the tool of an MCP server.

    Returns:
        The text the model gets: the output or why there is none, and calu's remarks below
        `NOTE_HEAD`.
    """
    call_id, agent_id = ctx.tool_call_id or "", ctx.deps
    denied = rt.rules.denied(name, given)
    step = Step(
        tool_name=name,
        tool_input=given,
        cwd=str(rt.workspace),
        tool_use_id=call_id,
        agent_id=agent_id,
        harness="pydantic_ai",
        definition=definition,
        forbidden=f"The rule `{denied.text}` in {denied.source} forbids this call."
        if denied
        else "",
    )
    await rt.emit(ToolUse(tool_use_id=call_id, name=name, input=given, agent_id=agent_id))
    remarks = [] if remarks is None else remarks

    async def carry_out() -> Outcome:
        """Take the gate's decision and act on it.

        Returns:
            The tool's outcome, or the refusal.
        """
        decision = await rt.gate.pre_tool_use(step)
        if decision.main_note:
            await rt.note(decision.main_note)
        remarks.append(decision.context)
        # A forbidden call never runs, also when the gate failed and wants to ask a person.
        if step.forbidden or decision.verdict is Verdict.DENY:
            return False, f"The call was refused: {step.forbidden or decision.reason}"
        rule = rt.rules.asked(name, given)
        if decision.verdict is Verdict.ASK or rule:
            why = f"The rule `{rule.text}` in {rule.source} asks about this call." if rule else ""
            answer = await rt.gate.ask(step.model_copy(update={"asked_about": why}))
            if name == "ask_user" and answer.answer:
                return True, answer.answer
            if answer.cancelled:
                return False, answer.message or "The call was cancelled."
            if not answer.allow:
                return False, f"The user refused the call: {answer.message or answer.note}"
            remarks.append(answer.note)
        try:
            done, output = await act()
        except (OSError, ValueError) as exc:
            done, output = False, str(exc)
        if name == "shell":
            note = await rt.gate.review_write_set(step)
            if note:
                remarks.append(note)
                await rt.emit(UserInput(text=note, source=NOT_FROM_USER, to=agent_id or "main"))
        elif done:
            await rt.gate.tool_succeeded(step)
        return done, output

    try:
        done, output = await carry_out()
    except anyio.get_cancelled_exc_class():
        # The session waits for a result to every call: it holds the call's locks until then.
        with anyio.CancelScope(shield=True):
            ended = ToolResult(
                tool_use_id=call_id, content="Interrupted.", is_error=True, agent_id=agent_id
            )
            await rt.emit(ended)
        raise
    await rt.emit(
        ToolResult(tool_use_id=call_id, content=output, is_error=not done, agent_id=agent_id)
    )
    said = "\n\n".join(remark for remark in remarks if remark)
    return f"{output}\n\n{NOTE_HEAD}{said}" if said else output


def register_tools(agent: Agent[Caller, str], rt: ToolRuntime) -> None:
    """Give the agent its tools.

    A tool that writes runs alone among the calls of its agent (`sequential`): a command's
    changes could not be told from an edit's. Subagents work side by side, as in Claude Code; the
    session finds out whose a change was, and `ToolRuntime.changing` keeps two edits of one file
    apart.

    Args:
        agent: The agent.
        rt: What the tools share.
    """

    def in_thread(work: Callable[..., Outcome], *args: Any) -> Callable[[], Awaitable[Outcome]]:
        """Make a tool's work out of a function that reads or writes files.

        Args:
            work: The function.
            *args: Its arguments.

        Returns:
            A coroutine function that runs it in a worker thread.
        """
        return lambda: anyio.to_thread.run_sync(work, *args)

    def changing(change: FileChange) -> Callable[[], Awaitable[Outcome]]:
        """Make the work of a tool that changes a file.

        Args:
            change: The change.

        Returns:
            A coroutine function that carries it out while no other agent changes a file.
        """

        async def act() -> Outcome:
            """Carry the change out.

            Returns:
                Whether the file was written, and a sentence about it.
            """
            async with rt.changing:
                return await anyio.to_thread.run_sync(change_file, rt.workspace, change)

        return act

    @agent.tool(sequential=True)
    async def shell(
        ctx: RunContext[Caller], command: str, description: str = "", timeout_s: int = 120
    ) -> str:
        """Run a bash command in the project directory.

        Args:
            ctx: The call.
            command: The command line.
            description: What the command is for, in a few words.
            timeout_s: The longest it may take in seconds, at most 600.

        Returns:
            What it wrote to stdout and stderr, after its exit status if that is not 0. The
            middle of a very long output is left out.
        """
        limit = min(max(timeout_s, 1), 600)

        async def run() -> Outcome:
            """Run the command, in the sandbox if that is on.

            Returns:
                Whether it ended with status 0, and its output.
            """
            if rt.sandbox and rt.sandbox_problem:
                return False, f"No command can run: {rt.sandbox_problem}. Tell the user."
            prefix = sandbox_prefix(rt.workspace, network=rt.network) if rt.sandbox else []
            status, output = await run_shell_command(
                command, rt.workspace, env=rt.shell_env, prefix=prefix, timeout_s=limit
            )
            return status == 0, output if status == 0 else f"Exit status {status}\n{output}"

        given = {"command": command, "description": description, "timeout_s": limit}
        return await gated(rt, ctx, "shell", given, run)

    @agent.tool
    async def read_file(
        ctx: RunContext[Caller], path: str, offset: int = 1, limit: int = 500
    ) -> str:
        """Read lines of a text file of the project.

        Args:
            ctx: The call.
            path: The file, relative to the project directory.
            offset: Number of the first line to read, starting at 1.
            limit: The most lines to read, at most 2000.

        Returns:
            The lines, each after its number and a colon.
        """
        offset, limit = max(offset, 1), min(max(limit, 1), 2000)
        given = {"path": path, "offset": offset, "limit": limit}
        work = in_thread(read_lines, rt.workspace, path, offset, limit)
        return await gated(rt, ctx, "read_file", given, work)

    @agent.tool(sequential=True)
    async def edit_file(
        ctx: RunContext[Caller],
        path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> str:
        """Replace text in a file of the project.

        Args:
            ctx: The call.
            path: The file, relative to the project directory.
            old_string: The text to replace, exactly as it is in the file.
            new_string: The text to put in its place.
            replace_all: Replace every occurrence and not only the first.

        Returns:
            Whether the file was changed.
        """
        given = {
            "path": path,
            "old_string": old_string,
            "new_string": new_string,
            "replace_all": replace_all,
        }
        change = FileChange(path, replacements=(Replacement(old_string, new_string, replace_all),))
        return await gated(rt, ctx, "edit_file", given, changing(change))

    @agent.tool(sequential=True)
    async def write_file(ctx: RunContext[Caller], path: str, content: str) -> str:
        """Create a file of the project, or replace all of its content.

        Args:
            ctx: The call.
            path: The file, relative to the project directory.
            content: The whole new content.

        Returns:
            Whether the file was written.
        """
        work = changing(FileChange(path, whole=content))
        return await gated(rt, ctx, "write_file", {"path": path, "content": content}, work)

    @agent.tool
    async def glob_files(ctx: RunContext[Caller], pattern: str, path: str = ".") -> str:
        """List files of the project by name. Files that git ignores are left out.

        Args:
            ctx: The call.
            pattern: A glob for the file name (`*.py`), or for the path if it contains a
                slash (`src/**/*.py`).
            path: The directory to look in.

        Returns:
            Their paths, one per line.
        """
        work = in_thread(find_files, rt.workspace, path, pattern, rt.rules.hides)
        return await gated(rt, ctx, "glob_files", {"pattern": pattern, "path": path}, work)

    @agent.tool
    async def grep_files(
        ctx: RunContext[Caller], pattern: str, path: str = ".", glob: str = ""
    ) -> str:
        """Search the text files of the project. Files that git ignores are left out.

        Args:
            ctx: The call.
            pattern: A regular expression in Python's syntax, matched line by line.
            path: The directory or the file to search.
            glob: Which files to search, for example `*.py`.

        Returns:
            Each matching line after its file and line number.
        """
        given = {"pattern": pattern, "path": path, "glob": glob}
        work = in_thread(find_lines, rt.workspace, path, glob, pattern, rt.rules.hides)
        return await gated(rt, ctx, "grep_files", given, work)

    @agent.tool(sequential=True)
    async def write_todos(ctx: RunContext[Caller], todos: list[Todo]) -> str:
        """Write your todo list; it replaces the one you wrote before.

        Use it for work with three or more steps, and not for a small task. Write the list before
        you start. Have one step in progress at a time, and write the list again as soon as a
        step is completed or you find another one. The user sees the list.

        Args:
            ctx: The call.
            todos: All steps in order, also those that are completed.

        Returns:
            The list.
        """

        async def write() -> Outcome:
            """Show the list; the conversation is where it is kept.

            Returns:
                The list.
            """
            return True, render(todos)

        given = {"todos": [todo.model_dump() for todo in todos]}
        return await gated(rt, ctx, "write_todos", given, write)

    @agent.tool
    async def start_subagent(ctx: RunContext[Caller], description: str, task: str) -> str:
        """Give a task to a subagent and wait for its report.

        A subagent is a copy of you with the same tools and an empty conversation. It is worth it
        for work that fills your conversation with things you will not need again, such as a
        search through many files, and for parts that do not depend on each other: several calls
        in one answer run at the same time. Do not use it for what a few calls of your own do.
        Two subagents must not change the same files.

        Args:
            ctx: The call.
            description: What it is to do, in three to five words; the user sees it.
            task: The task. The subagent knows nothing of your conversation, so write everything
                it needs: the goal, the files, what you know already, and what to report.

        Returns:
            Its report. The user does not see it, so tell them what matters.
        """
        if ctx.deps is not None:
            return NESTED
        call_id = ctx.tool_call_id or ""
        remarks: list[str] = []

        async def work() -> Outcome:
            """Let the subagent work, and have its report reviewed.

            Returns:
                Whether it came to an end, and its report. A refused report stays out.
            """
            done, report = await rt.subagent(call_id, description, task)
            review = await rt.gate.review_subagent_result(
                SubagentResult(call_id, description, prompt=task, result=report)
            )
            if review.main_note:
                await rt.emit(UserInput(text=review.main_note, source=NOT_FROM_USER))
            if review.verdict is Verdict.DENY:
                return False, review.main_note
            remarks.append(review.main_note)
            return done, report

        given = {"description": description, "task": task}
        return await gated(rt, ctx, "start_subagent", given, work, remarks)

    @agent.tool
    async def ask_user(ctx: RunContext[Caller], questions: list[UserQuestion]) -> str:
        """Ask the user one or more questions and wait for the answer.

        Args:
            ctx: The call.
            questions: The questions, each with the choices to offer, if there are any.

        Returns:
            The user's answer.
        """

        async def nobody() -> Outcome:
            """Answer for a user who was not asked, because the call needed no decision.

            Returns:
                That there is no answer.
            """
            return False, "Nobody answered."

        given = {"questions": [question.model_dump() for question in questions]}
        return await gated(rt, ctx, "ask_user", given, nobody)
