"""Antigravity CLI (`agy`) tool vocabulary: decodes `agy` tool calls into neutral `ToolCall`s."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from calu.harness.adapters.antigravity import tool_docs
from calu.harness.api.tools import (
    AgentCall,
    Command,
    FileChange,
    FileRead,
    Flag,
    PathUse,
    Question,
    QuestionOption,
    Replacement,
    ToolCall,
    ToolKind,
)

if TYPE_CHECKING:
    from calu.config import Config

CALL_MCP_TOOL = "call_mcp_tool"
"""The one tool through which `agy` calls the tools of MCP servers."""

AGY_DEFAULT_READ_LINES = 800
"""Default line window returned by `agy`'s `read_file` tool when no range is given."""

AGY_KNOWN_TOOLS: frozenset[str] = frozenset(
    {
        "run_command",
        "manage_task",
        "send_command_input",
        "read_file",
        "write_file",
        "edit_file",
        "grep_search",
        "find_by_name",
        "list_dir",
        "ask_question",
        "update_steps",
        "define_subagent",
        "invoke_subagent",
        "manage_subagents",
        "send_message",
        "schedule",
        "search_web",
        "read_url_content",
        "run_workflow",
        "swarm",
    }
)
"""Tools declared by `agy acp` 1.6.1 (plus optional search/web tools) with deliberate routing."""

_PATH_FIELDS = ("Path", "SearchPath", "SearchDirectory", "DirectoryPath", "ScriptPath", "Cwd")

_READ_FLAGS = frozenset(
    {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
)
_PASSIVE_FLAGS = frozenset({Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE})
_AGENT_FLAGS = frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE})
"""Starting a subagent and writing to one: the subagent checker reads the task, not the command
checker (`calu.gate.StepGate`), and every call the subagent makes is checked itself."""


def _str(value: Any) -> str:
    """Return `value` if it is a `str`, else `""`.

    Args:
        value: Raw JSON value.

    Returns:
        String value or empty string.
    """
    return value if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    """Return `value` if it is a non-bool `int`, else None.

    Args:
        value: Raw JSON value.

    Returns:
        Integer value or None.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _rel_path(raw: str, workspace: Path) -> str:
    """Convert an absolute path inside `workspace` to a POSIX relative path.

    Args:
        raw: Path string as sent by the agent.
        workspace: Project workspace root.

    Returns:
        POSIX relative path when inside `workspace`, else `raw` unchanged.
    """
    if not raw:
        return raw
    try:
        rel = Path(raw).relative_to(workspace)
    except ValueError:
        return raw
    return rel.as_posix() or "."


def _decode_edit_file(raw: Mapping[str, Any]) -> FileChange:
    """Build a `FileChange` for `agy`'s `edit_file` tool.

    A0 probe verified that a single `Target`/`Replacement` replaces every occurrence in the
    file (`every=True`). Multi-entry `Edits` lists match simultaneously against the original
    file (non-overlapping), which differs from sequential replacement, so only a 1-entry
    `Edits` list is described; larger or malformed lists stay undescribed (`replacements=None`)
    and are reviewed after the write per design §4.2.

    Args:
        raw: Raw `edit_file` arguments.

    Returns:
        `FileChange` for `edit_file`.
    """
    path = _str(raw.get("Path"))
    edits = raw.get("Edits")
    if edits is not None:
        if (
            isinstance(edits, list)
            and len(edits) == 1
            and isinstance(edits[0], Mapping)
            and isinstance(edits[0].get("Target"), str)
            and isinstance(edits[0].get("Replacement"), str)
        ):
            return FileChange(
                path=path,
                replacements=(
                    Replacement(
                        old=edits[0]["Target"],
                        new=edits[0]["Replacement"],
                        every=True,
                    ),
                ),
                text_edit=True,
            )
        return FileChange(path=path, replacements=None, text_edit=True)
    target = raw.get("Target")
    replacement = raw.get("Replacement")
    if isinstance(target, str) and isinstance(replacement, str):
        return FileChange(
            path=path,
            replacements=(Replacement(old=target, new=replacement, every=True),),
            text_edit=True,
        )
    return FileChange(path=path, replacements=None, text_edit=True)


def _decode_write_file(raw: Mapping[str, Any]) -> FileChange:
    """Build a `FileChange` for `agy`'s `write_file` tool.

    Whole-file creation/overwrite maps to `FileChange.whole`. `Append=True` cannot be
    expressed as a whole-file replacement and is left undescribed (checked after write).

    Args:
        raw: Raw `write_file` arguments.

    Returns:
        `FileChange` for `write_file`.
    """
    path = _str(raw.get("Path"))
    if raw.get("Append") is True:
        return FileChange(path=path, whole=None, replacements=None, text_edit=True)
    content = raw.get("Content")
    if isinstance(content, str):
        return FileChange(path=path, whole=content, text_edit=True)
    return FileChange(path=path, whole=None, replacements=None, text_edit=True)


def _decode_questions(raw: Mapping[str, Any]) -> tuple[Question, ...]:
    """Decode `agy`'s `ask_question` input into calu's neutral `Question` tuple.

    Args:
        raw: Raw `ask_question` arguments (`questions: [{question, options, is_multi_select}]`).

    Returns:
        Tuple of `Question` objects.
    """
    items = raw.get("questions")
    if not isinstance(items, list):
        return ()
    out: list[Question] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        q_text = _str(item.get("question"))
        if not q_text:
            continue
        opts_raw = item.get("options")
        options: list[QuestionOption] = []
        if isinstance(opts_raw, list):
            for opt in opts_raw:
                if isinstance(opt, str) and opt:
                    options.append(QuestionOption(label=opt))
                elif isinstance(opt, Mapping) and isinstance(opt.get("label"), str):
                    options.append(
                        QuestionOption(
                            label=opt["label"],
                            description=_str(opt.get("description")),
                        )
                    )
        out.append(
            Question(
                question=q_text,
                header=_str(item.get("header")),
                options=tuple(options),
                multi_select=bool(item.get("is_multi_select")),
            )
        )
    return tuple(out)


class AntigravityVocabulary:
    """`ToolVocabulary` implementation for Antigravity CLI (`agy`)."""

    def call(self, name: str, raw: Mapping[str, Any], cwd: Path | None = None) -> ToolCall:
        """Decode one raw `agy` tool call into a neutral `ToolCall`.

        Args:
            name: Tool name reported by `agy`.
            raw: Raw tool arguments mapping.
            cwd: Working directory (unused for static decoding).

        Returns:
            Decoded `ToolCall`.
        """
        _ = cwd
        if name == "run_command":
            line = _str(raw.get("CommandLine"))
            return ToolCall(
                kind=ToolKind.COMMAND,
                name=name,
                raw=raw,
                subject=line,
                command=Command(
                    line=line,
                    description=_str(raw.get("toolSummary")),
                    background=bool(raw.get("IsDaemon")),
                    asks_outside_sandbox=bool(raw.get("BypassSandbox")),
                ),
            )

        if name == "manage_task":
            action = _str(raw.get("Action"))
            if action == "send_input":
                text = _str(raw.get("Input"))
                task_id = _str(raw.get("TaskId"))
                return ToolCall(
                    kind=ToolKind.COMMAND,
                    name=name,
                    raw=raw,
                    subject=text or f"send_input {task_id}".strip(),
                    command=Command(
                        line=text,
                        description=f"stdin to background task {task_id}".strip(),
                    ),
                )
            flags = _READ_FLAGS if action in ("list", "status") else _PASSIVE_FLAGS
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=f"{action} {_str(raw.get('TaskId'))}".strip(),
                flags=flags,
            )

        if name == "send_command_input":
            text = _str(raw.get("Input")) or _str(raw.get("CommandLine"))
            return ToolCall(
                kind=ToolKind.COMMAND,
                name=name,
                raw=raw,
                subject=text,
                command=Command(line=text, description="stdin to running command"),
            )

        if name == "edit_file":
            change = _decode_edit_file(raw)
            paths = (PathUse(change.path, write=True),) if change.path else ()
            return ToolCall(
                kind=ToolKind.EDIT,
                name=name,
                raw=raw,
                subject=change.path,
                change=change,
                paths=paths,
            )

        if name == "write_file":
            change = _decode_write_file(raw)
            paths = (PathUse(change.path, write=True),) if change.path else ()
            return ToolCall(
                kind=ToolKind.EDIT,
                name=name,
                raw=raw,
                subject=change.path,
                change=change,
                paths=paths,
            )

        if name == "read_file":
            path = _str(raw.get("Path"))
            start = _int(raw.get("StartLine")) or 1
            end = _int(raw.get("EndLine"))
            count = (
                (end - start + 1) if (end is not None and end >= start) else AGY_DEFAULT_READ_LINES
            )
            paths = (PathUse(path, write=False),) if path else ()
            return ToolCall(
                kind=ToolKind.READ,
                name=name,
                raw=raw,
                subject=path,
                read=FileRead(
                    paths=(path,) if path else (),
                    first_line=start,
                    line_count=count,
                    reads_contents=True,
                ),
                paths=paths,
                flags=_READ_FLAGS,
            )

        if name == "grep_search":
            path = _str(raw.get("SearchPath")) or "."
            query = _str(raw.get("Query"))
            return ToolCall(
                kind=ToolKind.SEARCH,
                name=name,
                raw=raw,
                subject=f"{query} in {path}".strip(),
                read=FileRead(paths=(path,), pattern=query, reads_contents=True),
                paths=(PathUse(path, write=False, recursive=True),),
                flags=_READ_FLAGS,
            )

        if name == "find_by_name":
            path = _str(raw.get("SearchDirectory")) or "."
            pattern = _str(raw.get("Pattern"))
            return ToolCall(
                kind=ToolKind.SEARCH,
                name=name,
                raw=raw,
                subject=f"{pattern} in {path}".strip(),
                read=FileRead(
                    paths=(path,),
                    pattern=pattern,
                    pattern_is_glob=True,
                    reads_contents=False,
                ),
                paths=(PathUse(path, write=False, recursive=True),),
                flags=_READ_FLAGS,
            )

        if name == "list_dir":
            path = _str(raw.get("DirectoryPath")) or "."
            return ToolCall(
                kind=ToolKind.SEARCH,
                name=name,
                raw=raw,
                subject=path,
                read=FileRead(paths=(path,), reads_contents=False),
                paths=(PathUse(path, write=False, recursive=False),),
                flags=_READ_FLAGS,
            )

        if name == "invoke_subagent":
            role = _str(raw.get("Role"))
            prompt = _str(raw.get("Prompt"))
            type_name = _str(raw.get("TypeName"))
            ws = _str(raw.get("Workspace"))
            isolation: Literal["worktree", "remote"] | None = (
                "worktree" if ws in ("branch", "share") else None
            )
            return ToolCall(
                kind=ToolKind.AGENT_START,
                name=name,
                raw=raw,
                subject=role or type_name,
                agent=AgentCall(
                    description=role,
                    prompt=prompt,
                    type=type_name,
                    background=True,
                    isolation=isolation,
                ),
                flags=_AGENT_FLAGS,
            )

        if name == "send_message":
            recipient = _str(raw.get("Recipient"))
            message = _str(raw.get("Message"))
            return ToolCall(
                kind=ToolKind.AGENT_MESSAGE,
                name=name,
                raw=raw,
                subject=recipient,
                agent=AgentCall(to=recipient, prompt=message, report=message),
                flags=_AGENT_FLAGS,
            )

        if name == "ask_question":
            questions = _decode_questions(raw)
            subject = questions[0].question if questions else ""
            return ToolCall(
                kind=ToolKind.QUESTION,
                name=name,
                raw=raw,
                subject=subject,
                questions=questions,
                flags=_PASSIVE_FLAGS,
            )

        if name in ("search_web", "read_url_content"):
            subject = _str(raw.get("query")) or _str(raw.get("Url"))
            return ToolCall(
                kind=ToolKind.WEB,
                name=name,
                raw=raw,
                subject=subject,
                flags=_PASSIVE_FLAGS,
            )

        if name == "schedule":
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_str(raw.get("CronExpression")) or _str(raw.get("Prompt")),
                flags=frozenset({Flag.ASKS_PERSON, Flag.WRITES_NO_PROJECT_FILE}),
            )

        if name in ("run_workflow", "swarm"):
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_str(raw.get("Description")) or _str(raw.get("brief")) or name,
                flags=frozenset({Flag.ASKS_PERSON}),
            )

        if name == "update_steps":
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject="update_steps",
                flags=_READ_FLAGS,
            )

        # `mcp_tools.decode` gives the tools of MCP servers names of their own.
        group = CALL_MCP_TOOL if name.startswith("mcp_") else ""
        return ToolCall(kind=ToolKind.OTHER, name=name, raw=raw, subject=name, group=group)

    def whole_file(self, path: str, content: str) -> tuple[str, dict[str, Any]]:
        """Build a synthetic Antigravity `write_file` call for `path` and `content`.

        Args:
            path: Target file path.
            content: Full UTF-8 file text.

        Returns:
            `("write_file", {"Path": path, "Content": content, "Overwrite": True})`.
        """
        return ("write_file", {"Path": path, "Content": content, "Overwrite": True})

    def ask_person(self, question: Question) -> tuple[str, dict[str, Any]]:
        """Build a synthetic `ask_question` call with one question of calu's own.

        Args:
            question: The question.

        Returns:
            `("ask_question", {"questions": [...]})`.
        """
        return "ask_question", {"questions": [question.for_clients()]}

    def describe(self, name: str) -> list[str]:
        """Return checker prompt lines describing `name`.

        Args:
            name: Tool name reported by `agy`.

        Returns:
            List of descriptive lines.
        """
        return tool_docs.describe(name)

    def describes(self, name: str) -> bool:
        """Say whether calu describes a tool itself.

        Args:
            name: Tool name.

        Returns:
            Whether `TOOL_DOCS` has it, or it is a browser tool.
        """
        return name in tool_docs.TOOL_DOCS or name.startswith("browser_")

    def known_tools(self) -> frozenset[str]:
        """Return the set of `agy` tool names whose routing was chosen deliberately.

        Returns:
            `AGY_KNOWN_TOOLS`.
        """
        return AGY_KNOWN_TOOLS

    def unknown_tools(
        self, offered: Sequence[str], configured: Mapping[str, Any] | None = None
    ) -> list[str]:
        """Return `agy` tools that have neither a known route nor a configured override.

        Args:
            offered: Tool names announced by `agy`.
            configured: Configured per-tool route overrides.

        Returns:
            Sorted list of unknown tool names.
        """
        extra = set(configured or ())
        return sorted(
            {name for name in offered if name not in AGY_KNOWN_TOOLS and name not in extra}
        )

    def workspace_relative_input(
        self, tool_input: Mapping[str, Any], workspace: Path
    ) -> dict[str, Any]:
        """Return a copy of `tool_input` with workspace file paths made relative to `workspace`.

        Args:
            tool_input: Raw `agy` tool arguments.
            workspace: Project workspace root.

        Returns:
            Shallow copy with in-workspace path fields normalized to POSIX relative paths.
        """
        out = dict(tool_input)
        for key in _PATH_FIELDS:
            value = out.get(key)
            if isinstance(value, str):
                out[key] = _rel_path(value, workspace)
        return out

    def relay_instruction(self, name: str, to: str, text: str) -> str:
        """Format the main-agent instruction to relay a user's message to a background subagent.

        Args:
            name: Human-readable subagent label.
            to: Target subagent conversation ID.
            text: Exact message text from the user.

        Returns:
            Prompt instructing the main agent to call `send_message`.
        """
        return (
            f"The user sent a message to the running background subagent {name!r} "
            f"(conversation {to}). Forward it right away with `send_message` "
            f"(Recipient={to!r}) using the exact text below, without altering it:\n\n{text}"
        )

    def isolation_note(self, call: ToolCall, config: Config) -> str:
        """Say for the checker that a command runs without Antigravity's sandbox.

        Args:
            call: Decoded `ToolCall`.
            config: Active session configuration.

        Returns:
            The sentence for the "Sandbox:" line of a command while `antigravity.sandbox` is
            off, or that asks for `BypassSandbox`; else "".
        """
        if call.kind is not ToolKind.COMMAND or call.command is None:
            return ""
        if not config.antigravity.sandbox:
            return "there is none; this command runs with the session user's full rights."
        if call.command.asks_outside_sandbox:
            return (
                "this command runs OUTSIDE Antigravity's sandbox, with the session user's full "
                "file and network access: it sets `BypassSandbox`."
            )
        return ""


ANTIGRAVITY_VOCABULARY = AntigravityVocabulary()
"""Singleton `ToolVocabulary` instance for Antigravity CLI (`agy`)."""
