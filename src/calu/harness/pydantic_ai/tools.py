"""In-process workspace tools for `calu.harness.pydantic_ai`, gated directly through `ToolGate`.

Design (`agent/records/notes/pydantic-ai-harness-design.md` §3):
- Seven tools: `shell`, `read_file`, `edit_file`, `write_file`, `glob_files`, `grep_files`,
  `ask_user`.
- Every tool runs `ToolGate.pre_tool_use` (and `ToolGate.ask` on `ASK`) in-process before
  acting. `ask_user` handles `EscalationDesk`'s `HumanAnswer(allow=False, answer=...)` as a
  successful human reply rather than a denial.
- Post-tool hooks (`review_write_set` for `shell`, `tool_succeeded` for successful edits) run
  **before** emitting `ToolResult`, preserving lock and write-set snapshot ordering.
- Silent per-call context (`decision.context`, `answer.note`) is appended to the tool return
  without emitting `UserInput(NOT_FROM_USER)`; write-set notes and `main_note` emit
  `UserInput(NOT_FROM_USER)`.
- All five file tools confine paths to `workspace.resolve()` with symlink checks and reject
  paths inside `calu_private_dirs()`. `grep_files` runs regex matching in a short-timeout
  subprocess for ReDoS isolation.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio

from calu.checkers.model import Step
from calu.harness.api.runner import NOT_FROM_USER, EventSink, ToolGate, Verdict
from calu.harness.api.tools import FileChange, Replacement
from calu.harness.pydantic_ai.sandbox import run_shell_command
from calu.paths import calu_private_dir_of
from calu.protocol.messages import Event, ToolResult, ToolUse, UserInput

MAX_READ_BYTES = 256 * 1024
"""Maximum bytes read from disk by `read_file`."""

MAX_GLOB_RESULTS = 500
"""Maximum file paths returned by `glob_files`."""

MAX_GREP_HITS = 200
"""Maximum matching lines returned by `grep_files`."""

GREP_TIMEOUT_S = 10.0
"""Subprocess timeout for `grep_files` regex search (ReDoS safety)."""

_GREP_CHILD = (
    "import fnmatch, json, os, re, sys\n"
    "from pathlib import Path\n"
    "root, pattern, file_glob, limit = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])\n"
    "rx = re.compile(pattern)\n"
    "base = Path(root)\n"
    "hits = []\n"
    "files = [base] if base.is_file() else sorted(p for p in base.rglob('*') if p.is_file())\n"
    "for p in files:\n"
    "    if '.git' in p.parts:\n"
    "        continue\n"
    "    rel = p.name if base.is_file() else p.relative_to(base).as_posix()\n"
    "    if file_glob and not (\n"
    "        fnmatch.fnmatch(rel, file_glob) or fnmatch.fnmatch(p.name, file_glob)\n"
    "    ):\n"
    "        continue\n"
    "    try:\n"
    "        if p.stat().st_size > 512 * 1024:\n"
    "            continue\n"
    "        raw = p.read_bytes()\n"
    "        if b'\\x00' in raw:\n"
    "            continue\n"
    "        text = raw.decode('utf-8')\n"
    "    except (OSError, UnicodeDecodeError):\n"
    "        continue\n"
    "    for lineno, line in enumerate(text.splitlines(), 1):\n"
    "        if rx.search(line):\n"
    "            hits.append(f'{rel}:{lineno}:{line[:300]}')\n"
    "            if len(hits) >= limit:\n"
    "                print(json.dumps(hits))\n"
    "                sys.exit(0)\n"
    "print(json.dumps(hits))\n"
)


class PathConfinementError(ValueError):
    """Raised when an in-process file tool targets a path outside `workspace` or in calu state."""


def confine_path(workspace: Path, raw_path: str, *, for_write: bool = False) -> Path:
    """Resolve `raw_path` relative to `workspace` and verify it stays inside `workspace`.

    Follows symlinks on existing paths (and on the deepest existing ancestor for new files)
    so a symlink inside the workspace cannot read or write host secrets outside `workspace`
    or inside `calu_private_dirs()`.

    Args:
        workspace: Project workspace root.
        raw_path: Relative or absolute path supplied by the model.
        for_write: True when checking a write/edit target.

    Returns:
        Resolved absolute path inside `workspace`.

    Raises:
        PathConfinementError: If the path is empty, escapes `workspace`, or enters calu's
            private configuration/state directories.
    """
    _ = for_write
    if not raw_path or not raw_path.strip():
        raise PathConfinementError("path must not be empty")
    root = workspace.resolve()
    candidate = Path(raw_path)
    joined = candidate if candidate.is_absolute() else root / candidate

    # Walk up until we find an existing ancestor so symlinks in parent directories are resolved.
    tail: list[str] = []
    probe = joined
    while not probe.exists() and not probe.is_symlink():
        if probe == probe.parent:
            break
        tail.append(probe.name)
        probe = probe.parent

    try:
        resolved_base = probe.resolve()
    except OSError as exc:
        raise PathConfinementError(f"cannot resolve path {raw_path!r}: {exc}") from exc

    resolved = resolved_base
    for part in reversed(tail):
        if part in ("", "."):
            continue
        if part == "..":
            raise PathConfinementError(f"path {raw_path!r} must not traverse above workspace")
        resolved = resolved / part

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PathConfinementError(
            f"path {raw_path!r} resolves outside workspace ({root})"
        ) from exc

    if calu_private_dir_of(resolved) is not None:
        raise PathConfinementError(f"path {raw_path!r} is inside calu's private directory")
    return resolved


@dataclass
class ToolRuntime:
    """Shared execution context passed to every in-process tool of one `CodingAgent`."""

    workspace: Path
    gate: ToolGate
    emit: Callable[[Event], Awaitable[None]]
    shell_env: Mapping[str, str]
    sandbox_available: bool
    sandbox_requested: bool
    sandbox_fail_if_unavailable: bool
    sandbox_reason: str = ""
    sandbox_network: bool = False
    on_main_note: Callable[[str], None] | None = None
    _call_seq: int = 0
    _notes_pending: list[str] = field(default_factory=list)

    def next_call_id(self) -> str:
        """Allocate a deterministic per-runner tool call identifier.

        Returns:
            Unique `tool_use_id` string.
        """
        self._call_seq += 1
        return f"pai-tool-{self._call_seq}"


async def _gated_call(
    rt: ToolRuntime,
    tool_name: str,
    tool_input: dict[str, Any],
    execute: Callable[[], Awaitable[tuple[bool, str]]],
    *,
    is_shell: bool = False,
    is_edit: bool = False,
    is_question: bool = False,
) -> str:
    """Run calu's full in-process gate lifecycle around one tool execution.

    Order of operations:
    1. Emit `ToolUse`.
    2. `gate.pre_tool_use(step)` (queue `main_note` if any).
    3. On `DENY`: emit error `ToolResult` and return refusal.
    4. On `ASK`: await `gate.ask(step)`. For `ask_user`, treat `answer.answer` as a successful
       answer; for other tools, deny unless `answer.allow and not answer.cancelled`.
    5. Run `execute() -> (ok, output)`.
    6. BEFORE emitting `ToolResult`: run `gate.review_write_set(step)` for `shell` or
       `gate.tool_succeeded(step)` for successful edits.
    7. Emit `ToolResult`.
    8. Append silent per-call notes (`decision.context`, `answer.note`) to the model return
       string without emitting `UserInput`.

    Args:
        rt: Shared tool runtime context.
        tool_name: Tool name in `PydanticAiVocabulary`.
        tool_input: Raw tool arguments mapping.
        execute: Async callable executing the tool and returning `(succeeded, output_text)`.
        is_shell: True for `shell` (triggers `review_write_set`).
        is_edit: True for `edit_file` / `write_file` (triggers `tool_succeeded` on success).
        is_question: True for `ask_user` (`HumanAnswer(allow=False, answer=...)` semantics).

    Returns:
        Text returned to the Pydantic AI model as the tool result.
    """
    call_id = rt.next_call_id()
    step = Step(
        tool_name=tool_name,
        tool_input=tool_input,
        cwd=str(rt.workspace),
        tool_use_id=call_id,
        harness="pydantic_ai",
    )
    await rt.emit(ToolUse(tool_use_id=call_id, name=tool_name, input=tool_input))

    decision = await rt.gate.pre_tool_use(step)
    if decision.main_note and rt.on_main_note is not None:
        rt.on_main_note(decision.main_note)

    silent_notes: list[str] = []
    if decision.context:
        silent_notes.append(decision.context)

    if decision.verdict is Verdict.DENY:
        reason = decision.reason or "Denied by calu."
        await rt.emit(ToolResult(tool_use_id=call_id, content=reason, is_error=True))
        return f"Tool call denied: {reason}"

    if decision.verdict is Verdict.ASK:
        answer = await rt.gate.ask(step)
        if is_question:
            if not answer.cancelled and answer.answer:
                await rt.emit(
                    ToolResult(tool_use_id=call_id, content=answer.answer, is_error=False)
                )
                return answer.answer
            reason = (
                "Question cancelled."
                if answer.cancelled
                else (answer.message or answer.note or "User declined to answer.")
            )
            await rt.emit(ToolResult(tool_use_id=call_id, content=reason, is_error=True))
            return f"Question unanswered: {reason}"

        if answer.cancelled or not answer.allow:
            reason = (
                "Cancelled."
                if answer.cancelled
                else (answer.message or answer.note or "Denied by user.")
            )
            await rt.emit(ToolResult(tool_use_id=call_id, content=reason, is_error=True))
            return f"Tool call denied: {reason}"
        if answer.note:
            silent_notes.append(answer.note)

    ok, output = await execute()

    write_set_note = ""
    if is_shell:
        write_set_note = await rt.gate.review_write_set(step)
        if write_set_note:
            await rt.emit(UserInput(text=write_set_note, source=NOT_FROM_USER))
    elif is_edit and ok:
        await rt.gate.tool_succeeded(step)

    await rt.emit(ToolResult(tool_use_id=call_id, content=output, is_error=not ok))

    parts = [output] if output else []
    notes = [n for n in (write_set_note, *silent_notes) if n]
    if notes:
        parts.append(
            "---\nSupervisor note (from the harness, not part of the tool output):\n"
            + "\n\n".join(notes)
        )
    return "\n\n".join(parts) if parts else "(no output)"


def register_tools(agent: Any, rt: ToolRuntime) -> None:
    """Register all 7 gated workspace tools onto a `pydantic_ai.Agent`.

    Args:
        agent: `pydantic_ai.Agent` instance.
        rt: Shared `ToolRuntime` holding the workspace, `ToolGate`, and sandbox state.
    """

    @agent.tool_plain
    async def shell(command: str, description: str = "", timeout_s: int = 120) -> str:
        """Run a bash command inside the workspace (sandboxed when enabled).

        Args:
            command: Shell command line to execute via bash.
            description: Short human-readable summary of why this command is run.
            timeout_s: Timeout in seconds (clamped between 1 and 600).

        Returns:
            Command exit status and combined stdout/stderr output.
        """
        clamped = max(1, min(600, int(timeout_s)))

        async def _run() -> tuple[bool, str]:
            """Execute the command via `run_shell_command`.

            Returns:
                `(exit_code == 0, formatted_output)`.
            """
            code, out = await run_shell_command(
                command,
                rt.workspace,
                sandbox_available=rt.sandbox_available,
                sandbox_requested=rt.sandbox_requested,
                sandbox_fail_if_unavailable=rt.sandbox_fail_if_unavailable,
                sandbox_reason=rt.sandbox_reason,
                network=rt.sandbox_network,
                env=rt.shell_env,
                timeout_s=float(clamped),
            )
            if code == 0:
                return True, out or "(exit status 0)"
            return False, f"Exit status {code}\n{out}".strip()

        return await _gated_call(
            rt,
            "shell",
            {"command": command, "description": description, "timeout_s": clamped},
            _run,
            is_shell=True,
        )

    @agent.tool_plain
    async def read_file(path: str, offset: int = 1, limit: int = 500) -> str:
        """Read a UTF-8 text file inside the workspace with 1-based line range.

        Args:
            path: File path relative to the workspace or absolute inside the workspace.
            offset: 1-based first line to read.
            limit: Maximum number of lines to return.

        Returns:
            Numbered lines of the file, or an error message.
        """
        start = max(1, int(offset))
        count = max(1, min(2000, int(limit)))

        async def _run() -> tuple[bool, str]:
            """Confine `path` and read bounded UTF-8 lines on a worker thread.

            Returns:
                `(ok, numbered_lines_or_error)`.
            """

            def _read() -> tuple[bool, str]:
                """Perform bounded synchronous read.

                Returns:
                    `(ok, text)`.
                """
                try:
                    target = confine_path(rt.workspace, path)
                except PathConfinementError as exc:
                    return False, str(exc)
                if not target.is_file():
                    return False, f"file not found: {path}"
                try:
                    raw = target.read_bytes()
                except OSError as exc:
                    return False, f"cannot read {path}: {exc}"
                if b"\x00" in raw[:8192]:
                    return False, f"cannot read binary file: {path}"
                truncated = len(raw) > MAX_READ_BYTES
                try:
                    text = raw[:MAX_READ_BYTES].decode("utf-8")
                except UnicodeDecodeError:
                    return False, f"cannot decode {path} as UTF-8"
                lines = text.splitlines()
                sliced = lines[start - 1 : start - 1 + count]
                body = "\n".join(f"{start + i}: {ln}" for i, ln in enumerate(sliced))
                if truncated:
                    body += "\n... [file truncated at 256 KiB]"
                return True, body or "(empty file)"

            return await anyio.to_thread.run_sync(_read)

        return await _gated_call(
            rt,
            "read_file",
            {"path": path, "offset": start, "limit": count},
            _run,
        )

    @agent.tool_plain
    async def edit_file(
        path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> str:
        """Replace exact text in an existing UTF-8 file inside the workspace.

        Uses `FileChange.result` directly so disk writes match calu's pre-check diff and
        honesty verification byte for byte.

        Args:
            path: Target file path inside the workspace.
            old_string: Exact substring to replace.
            new_string: Replacement text.
            replace_all: Replace every occurrence when True, else only the first occurrence.

        Returns:
            Confirmation or error message.
        """

        async def _run() -> tuple[bool, str]:
            """Apply exact replacement via `FileChange.result` on a worker thread.

            Returns:
                `(ok, summary_or_error)`.
            """

            def _edit() -> tuple[bool, str]:
                """Perform confined read, strict replace, and write.

                Returns:
                    `(ok, message)`.
                """
                try:
                    target = confine_path(rt.workspace, path, for_write=True)
                except PathConfinementError as exc:
                    return False, str(exc)
                before: str | None = None
                if target.exists():
                    if not target.is_file():
                        return False, f"not a regular file: {path}"
                    try:
                        before = target.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        return False, f"cannot read {path}: {exc}"
                change = FileChange(
                    path=str(target),
                    replacements=(Replacement(old=old_string, new=new_string, every=replace_all),),
                    text_edit=True,
                )
                after = change.result(before)
                if after is None:
                    return False, f"old_string not found or edit cannot apply to {path}"
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(after, encoding="utf-8")
                except OSError as exc:
                    return False, f"cannot write {path}: {exc}"
                return True, f"Edited {path}."

            return await anyio.to_thread.run_sync(_edit)

        return await _gated_call(
            rt,
            "edit_file",
            {
                "path": path,
                "old_string": old_string,
                "new_string": new_string,
                "replace_all": bool(replace_all),
            },
            _run,
            is_edit=True,
        )

    @agent.tool_plain
    async def write_file(path: str, content: str) -> str:
        """Create or overwrite a UTF-8 file inside the workspace.

        Args:
            path: Target file path inside the workspace.
            content: Full UTF-8 text to write.

        Returns:
            Confirmation or error message.
        """

        async def _run() -> tuple[bool, str]:
            """Write `content` to confined `path` on a worker thread.

            Returns:
                `(ok, message)`.
            """

            def _write() -> tuple[bool, str]:
                """Perform confined write.

                Returns:
                    `(ok, message)`.
                """
                try:
                    target = confine_path(rt.workspace, path, for_write=True)
                except PathConfinementError as exc:
                    return False, str(exc)
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                except OSError as exc:
                    return False, f"cannot write {path}: {exc}"
                return True, f"Wrote {path} ({len(content)} chars)."

            return await anyio.to_thread.run_sync(_write)

        return await _gated_call(
            rt,
            "write_file",
            {"path": path, "content": content},
            _run,
            is_edit=True,
        )

    @agent.tool_plain
    async def glob_files(pattern: str, path: str = ".") -> str:
        """Find files matching `pattern` under `path` inside the workspace.

        Args:
            pattern: Glob pattern (e.g. `**/*.py`).
            path: Subdirectory relative to the workspace; defaults to `"."`.

        Returns:
            Newline-separated matching relative paths (bounded to `MAX_GLOB_RESULTS`).
        """

        async def _run() -> tuple[bool, str]:
            """Run confined glob search on a worker thread.

            Returns:
                `(ok, matches_or_error)`.
            """

            def _glob() -> tuple[bool, str]:
                """Enumerate files matching `pattern` under `path`.

                Returns:
                    `(ok, text)`.
                """
                try:
                    base = confine_path(rt.workspace, path)
                except PathConfinementError as exc:
                    return False, str(exc)
                if not base.is_dir():
                    return False, f"directory not found: {path}"
                root = rt.workspace.resolve()
                matches: list[str] = []
                for p in sorted(base.rglob("*")):
                    if ".git" in p.parts or not p.is_file():
                        continue
                    try:
                        rel = p.resolve().relative_to(root).as_posix()
                    except OSError, ValueError:
                        continue
                    if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(p.name, pattern):
                        matches.append(rel)
                        if len(matches) >= MAX_GLOB_RESULTS:
                            break
                return True, "\n".join(matches) if matches else "(no matches)"

            return await anyio.to_thread.run_sync(_glob)

        return await _gated_call(
            rt,
            "glob_files",
            {"pattern": pattern, "path": path},
            _run,
        )

    @agent.tool_plain
    async def grep_files(pattern: str, path: str = ".", glob: str = "") -> str:
        """Search UTF-8 files under `path` for regex `pattern` in an isolated subprocess.

        Args:
            pattern: Regular expression pattern.
            path: File or directory inside the workspace; defaults to `"."`.
            glob: Optional filename glob filter (e.g. `*.py`).

        Returns:
            Matching `path:line:text` rows (bounded), or an error message.
        """

        async def _run() -> tuple[bool, str]:
            """Run regex search in a short-timeout child Python process for ReDoS safety.

            Returns:
                `(ok, output_or_error)`.
            """
            try:
                base = confine_path(rt.workspace, path)
            except PathConfinementError as exc:
                return False, str(exc)
            if not base.exists():
                return False, f"path not found: {path}"

            def _sub() -> tuple[bool, str]:
                """Invoke `_GREP_CHILD` with `GREP_TIMEOUT_S`.

                Returns:
                    `(ok, matches_text)`.
                """
                try:
                    proc = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            _GREP_CHILD,
                            str(base),
                            pattern,
                            glob,
                            str(MAX_GREP_HITS),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=GREP_TIMEOUT_S,
                        check=False,
                        env={
                            k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL")
                        },
                    )
                except subprocess.TimeoutExpired:
                    return False, f"grep_files timed out after {GREP_TIMEOUT_S:g}s"
                except OSError as exc:
                    return False, str(exc)
                if proc.returncode != 0:
                    return False, (proc.stderr or proc.stdout).strip() or "grep failed"
                try:
                    hits = json.loads(proc.stdout)
                except ValueError:
                    return False, "grep returned invalid output"
                return True, "\n".join(hits) if hits else "(no matches)"

            return await anyio.to_thread.run_sync(_sub)

        return await _gated_call(
            rt,
            "grep_files",
            {"pattern": pattern, "path": path, "glob": glob},
            _run,
        )

    @agent.tool_plain
    async def ask_user(questions: list[dict[str, Any]]) -> str:
        """Ask the human user one or more clarifying questions via calu's escalation UI.

        Args:
            questions: List of question objects `{question, header?, options?, multi_select?}`.

        Returns:
            The user's answer text.
        """

        async def _noop() -> tuple[bool, str]:
            """Fallback when `ToolGate` auto-allows `ask_user` without human interaction.

            Returns:
                `(True, "(no answer provided)")`.
            """
            return True, "(no answer provided)"

        return await _gated_call(
            rt,
            "ask_user",
            {"questions": questions},
            _noop,
            is_question=True,
        )


__all__ = [
    "EventSink",
    "PathConfinementError",
    "ToolRuntime",
    "confine_path",
    "register_tools",
]
