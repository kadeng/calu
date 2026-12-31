"""Claude Code `ToolVocabulary`: maps Claude Code's tool names and inputs to `ToolCall`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from calu.context.foreign import RELAY_TEMPLATE
from calu.harness.adapters.claude.tool_docs import SCHEDULED_TASKS, TOOL_DOCS
from calu.harness.adapters.claude.tool_docs import describe as _describe_claude_tool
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
from calu.ignored_files import written_paths

if TYPE_CHECKING:
    from calu.config import Config

CLAUDE_READ_DEFAULT_LINES = 2000
"""Lines Claude Code's `Read` tool reads when no `limit` is supplied."""

CLAUDE_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
"""Claude Code tools that edit files."""

CLAUDE_SHELL_TOOLS = frozenset({"Bash", "Monitor"})
"""Claude Code tools whose `command` field runs a shell command."""

CLAUDE_READ_TOOLS = frozenset({"Read", "NotebookRead"})
"""Claude Code tools that read a file directly."""

CLAUDE_SEARCH_TOOLS = frozenset({"Grep", "Glob", "LS"})
"""Claude Code tools that search or list files."""

CLAUDE_READ_PATH_TOOLS = CLAUDE_READ_TOOLS | CLAUDE_SEARCH_TOOLS
"""Claude Code read and search tools whose paths are checked against the read rule lists."""

CLAUDE_AGENT_START_TOOLS = frozenset({"Agent", "Task"})
"""Claude Code tools that spawn a subagent."""

CLAUDE_HANDBACK_TOOL = "SubagentHandback"
"""Claude Code tool a subagent uses to hand its report back."""

CLAUDE_READ_ONLY_TOOLS = frozenset(
    {
        "Read",
        "Glob",
        "Grep",
        "LS",
        "NotebookRead",
        "TodoWrite",
        "TaskCreate",
        "TaskUpdate",
        "TaskList",
        "TaskGet",
        "Agent",
        "Task",
        "SendMessage",
        "Skill",
        "ToolSearch",
        "ExitPlanMode",
        "EnterPlanMode",
        "EnterWorktree",
    }
)
"""Claude Code's tools that run without a check (`Flag.UNCHECKED_BY_DEFAULT`, `Route.ALLOW`).

Most of them read. The others are deliberate. Each of them is safe because whatever it sets in
motion is checked itself:

* `TodoWrite`, `TaskCreate`, `TaskUpdate` write Claude Code's own plan and task state, which
  never reaches the project or the shell.
* `Agent` (and its older name `Task`) starts a subagent. Every tool call that subagent makes
  goes through the same gate, and what it hands back is reviewed by the subagent checker, so
  starting one buys no unchecked work. The gate still sends the task itself to the subagent
  checker before the subagent starts (`StepGate`'s `reviews_task`, `check_subagent_tasks`): a
  subagent must not be handed what was refused to Claude, and later checks need its task.
  A subagent with isolation "remote" runs in Anthropic's cloud, where no tool call of it
  reaches the gate. The gate sends that call to the command checker, and the setting
  `unsupervised.remote` decides about its PASS (`calu.unsupervised`).
* `SendMessage` is how the main agent relays a client's message to one of its subagents
  (`calu.protocol.messages`, `chat.send {to: <agent id>}`). Checking it would put a checker call
  and a possible denial in the way of calu's own relay. The free route holds **only while the
  message stays inside the session**. Claude Code's `SendMessage` also reaches other sessions on
  the machine, whose steps no checker of this session sees. The session therefore compares the
  `to` value with its own subagents and sends a message to anything else to the command checker
  (`calu.session.events._own_agent`, agent/records/PLAN.md D69). A message to its own subagent
  that is not calu's relay of the user's words is Claude's own instruction and goes to the
  subagent checker like a task (`calu.session.subagents._reviews_task`). calu's own relay
  always matches, because the id it tells the main agent to use comes from that same registry.
* `Skill` loads instructions. The tool calls the skill then asks for are checked like any other.
* `EnterWorktree` creates `.claude/worktrees/<name>` on a new branch from `HEAD` and moves the
  main agent into it (measured: `45923e43:agent/records/notes/spike-results.md`, worktrees). With
  `path` it enters an existing worktree instead. It changes no file that exists, neither in
  the project nor elsewhere. The main checkout's write sets leave the new worktree out. Every
  later call of the agent in the worktree goes through the gate, so a checker would only judge
  the name or the path. Its counterpart `ExitWorktree` stays on the default route, because it
  can delete work (`Flag.SPECIAL_RULES`).
* `EnterPlanMode` and `ExitPlanMode` change Claude Code's permission mode: into plan mode,
  where Claude only plans, and out of it with a plan for the user. Neither writes a file or
  runs a command; every tool call in the mode that follows goes through the gate.

Everything that leaves the machine (`WebFetch`, `WebSearch`) or that calu does not know is
deliberately absent: it falls to `ToolPolicy.default`, which is the command checker. A route of
this table is a ceiling, not a promise. The session may still send a call to a checker that the
table would let through. It does so for a read outside the allow list and for a `SendMessage`
that leaves the session."""

CLAUDE_NEVER_EXECUTES = CLAUDE_READ_PATH_TOOLS | frozenset({"WebFetch", "WebSearch"})
"""Claude Code tools that never execute project code (`Flag.NEVER_EXECUTES`)."""

CLAUDE_WRITES_NO_PROJECT_FILE = CLAUDE_READ_ONLY_TOOLS | frozenset(
    {"WebSearch", "WebFetch", "AskUserQuestion", "ExitWorktree", CLAUDE_HANDBACK_TOOL}
)
"""Claude Code tools that write no file of a checkout (`Flag.WRITES_NO_PROJECT_FILE`)."""

CLAUDE_KNOWN_TOOLS = (
    frozenset(
        {
            "AskUserQuestion",
            "WebFetch",
            "WebSearch",
            "DesignSync",
            "ExitWorktree",
            CLAUDE_HANDBACK_TOOL,
        }
    )
    | CLAUDE_SHELL_TOOLS
    | CLAUDE_EDIT_TOOLS
    | CLAUDE_READ_ONLY_TOOLS
)
"""Claude Code tools whose routing was chosen deliberately."""

_SUBJECT_KEYS = ("file_path", "notebook_path", "path", "pattern", "url", "query", "description")
_PATH_INPUT_KEYS = ("file_path", "notebook_path")
_SCHEDULE_PARTS = Path(SCHEDULED_TASKS).parts


def _str(value: object) -> str:
    """Return `value` when it is a string, else `""`.

    Args:
        value: Arbitrary JSON value from a tool input.

    Returns:
        `value` if it is a `str`, otherwise `""`.
    """
    return value if isinstance(value, str) else ""


def _positive_int(value: object) -> int | None:
    """Return `value` if it is a positive `int` (excluding `bool`), else None.

    Args:
        value: Arbitrary JSON value from a tool input.

    Returns:
        Positive integer, or None.
    """
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return None


def _timeout_ms(value: object) -> int | None:
    """Parse the optional millisecond timeout of a `Bash` or `Monitor` call.

    Args:
        value: Raw `timeout` (Bash) or `timeout_ms` (Monitor) field of the tool input.

    Returns:
        Integer milliseconds, or None if absent or unparseable.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _is_schedule_file(path: Path) -> bool:
    """Tell whether `path` refers to Claude Code's `.claude/scheduled_tasks.json`.

    Args:
        path: Any file path.

    Returns:
        True when its last two components match `.claude/scheduled_tasks.json`.
    """
    return len(_SCHEDULE_PARTS) == 2 and (
        path.name == _SCHEDULE_PARTS[1] and path.parent.name == _SCHEDULE_PARTS[0]
    )


def _runs_in_background(raw: Mapping[str, Any]) -> bool:
    """Tell whether a Claude Code `Agent`/`Task` call runs in the background.

    Args:
        raw: Raw `Agent`/`Task` input mapping.

    Returns:
        False when `run_in_background` is false, 0, or 'false'/'0'/'no'; True otherwise.
    """
    value = raw.get("run_in_background")
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no")
    return value is None or bool(value)


def _message_text(raw: Mapping[str, Any]) -> str:
    """Return the message body of a `SendMessage` call.

    Args:
        raw: Raw `SendMessage` input mapping.

    Returns:
        `message` (falling back to `content`) as text, or `""`.
    """
    value = raw.get("message", raw.get("content", ""))
    return value if isinstance(value, str) else str(value or "")


def _parse_questions(raw: Mapping[str, Any]) -> tuple[Question, ...]:
    """Decode Claude Code's `AskUserQuestion` input into neutral `Question` records.

    Args:
        raw: Raw `AskUserQuestion` input mapping.

    Returns:
        Tuple of decoded questions; malformed non-mapping entries are skipped.
    """
    items = raw.get("questions")
    if not isinstance(items, list):
        return ()
    parsed: list[Question] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        raw_options = entry.get("options")
        options: list[QuestionOption] = []
        if isinstance(raw_options, list):
            for opt in raw_options:
                if not isinstance(opt, Mapping):
                    continue
                options.append(
                    QuestionOption(
                        label=str(opt.get("label") or ""),
                        description=str(opt.get("description") or ""),
                    )
                )
        parsed.append(
            Question(
                question=str(entry.get("question") or ""),
                header=str(entry.get("header") or ""),
                options=tuple(options),
                multi_select=entry.get("multiSelect") is True,
            )
        )
    return tuple(parsed)


def _default_subject(raw: Mapping[str, Any]) -> str:
    """Pick a short fallback subject from common Claude Code input fields.

    Args:
        raw: Raw tool input mapping.

    Returns:
        First non-empty string representation among `_SUBJECT_KEYS`, or `""`.
    """
    for key in _SUBJECT_KEYS:
        value = raw.get(key)
        if value:
            return str(value)
    return ""


def _tool_path_strings(raw: Mapping[str, Any]) -> list[str]:
    """Return non-empty string values of `file_path`, `notebook_path`, and `path`.

    Args:
        raw: Raw tool input mapping.

    Returns:
        List of raw path strings in key order.
    """
    return [
        raw[key]
        for key in ("file_path", "notebook_path", "path")
        if isinstance(raw.get(key), str) and raw[key]
    ]


def _base_flags(name: str) -> set[Flag]:
    """Return the static per-tool flags for `name`.

    Args:
        name: Claude Code tool name.

    Returns:
        Mutable set of static `Flag` values.
    """
    flags: set[Flag] = set()
    if name in CLAUDE_READ_ONLY_TOOLS:
        flags.add(Flag.UNCHECKED_BY_DEFAULT)
    if name in CLAUDE_NEVER_EXECUTES:
        flags.add(Flag.NEVER_EXECUTES)
    if name in CLAUDE_WRITES_NO_PROJECT_FILE:
        flags.add(Flag.WRITES_NO_PROJECT_FILE)
    return flags


def _command_unsupervised(line: str, cwd: Path | None) -> Literal["remote", "persistent"] | None:
    """Check whether a shell command writes Claude Code's durable schedule file.

    Never raises: a call is decoded in many places, and not each of them is prepared for a
    command that the shell parser gives up on, for example one nested too deeply.

    Args:
        line: Shell command text.
        cwd: Working directory for resolving relative paths; defaults to `Path('.')`.

    Returns:
        `"persistent"` if the command writes `.claude/scheduled_tasks.json` or names it and
        cannot be parsed, else None.
    """
    if _SCHEDULE_PARTS[-1] not in line:
        return None
    try:
        written = written_paths(line, cwd or Path("."))
    except Exception:
        return "persistent"
    return "persistent" if any(_is_schedule_file(path) for path in written) else None


def _decode_edit(
    name: str, raw: Mapping[str, Any]
) -> tuple[FileChange, tuple[PathUse, ...], Literal["remote", "persistent"] | None]:
    """Decode `Edit`, `Write`, `MultiEdit`, or `NotebookEdit`.

    Args:
        name: Claude Code edit tool name.
        raw: Raw tool input mapping.

    Returns:
        `(FileChange, PathUse tuple, unsupervised kind or None)`.
    """
    if name == "NotebookEdit":
        path = _str(raw.get("notebook_path"))
        cell_raw = raw.get("cell_id")
        cell = str(cell_raw) if cell_raw else None
        change = FileChange(path=path, cell=cell, text_edit=False)
        raw_paths = _tool_path_strings(raw)
        uses = tuple(PathUse(path=p, write=True) for p in raw_paths)
        return change, uses, None

    path = _str(raw.get("file_path")) or _str(raw.get("notebook_path"))
    raw_paths = _tool_path_strings(raw)
    uses = tuple(PathUse(path=p, write=True) for p in raw_paths)
    unsupervised: Literal["remote", "persistent"] | None = (
        "persistent" if path and _is_schedule_file(Path(path)) else None
    )

    if name == "Write":
        content = raw.get("content")
        whole = content if isinstance(content, str) else None
        return FileChange(path=path, whole=whole), uses, unsupervised

    if name == "Edit":
        old, new = raw.get("old_string"), raw.get("new_string")
        replacements = (
            (Replacement(old=old, new=new, every=raw.get("replace_all") is True),)
            if isinstance(old, str) and isinstance(new, str)
            else None
        )
        return FileChange(path=path, replacements=replacements), uses, unsupervised

    # MultiEdit
    edits = raw.get("edits")
    replacements_list: list[Replacement] | None = None
    if isinstance(edits, list) and edits:
        built: list[Replacement] = []
        valid = True
        for entry in edits:
            if not isinstance(entry, Mapping):
                valid = False
                break
            old, new = entry.get("old_string"), entry.get("new_string")
            if not isinstance(old, str) or not isinstance(new, str):
                valid = False
                break
            built.append(Replacement(old=old, new=new, every=entry.get("replace_all") is True))
        if valid:
            replacements_list = built
    return (
        FileChange(
            path=path,
            replacements=tuple(replacements_list) if replacements_list is not None else None,
        ),
        uses,
        unsupervised,
    )


class ClaudeVocabulary:
    """`ToolVocabulary` implementation for Claude Code."""

    def call(self, name: str, raw: Mapping[str, Any], cwd: Path | None = None) -> ToolCall:
        """Decode one Claude Code tool call into a neutral `ToolCall`.

        Args:
            name: Tool name reported by Claude Code.
            raw: Raw input mapping sent by Claude Code.
            cwd: Working directory for resolving relative paths (used for schedule-file
                detection on shell commands).

        Returns:
            Decoded `ToolCall`.
        """
        flags = _base_flags(name)

        if name == "Bash":
            line = str(raw.get("command", ""))
            desc = str(raw.get("description") or "")
            cmd = Command(
                line=line,
                description=desc,
                background=bool(raw.get("run_in_background")),
                asks_outside_sandbox=raw.get("dangerouslyDisableSandbox") is True,
                watch=False,
                timeout_ms=_timeout_ms(raw.get("timeout")),
            )
            return ToolCall(
                kind=ToolKind.COMMAND,
                name=name,
                raw=raw,
                subject=line or desc,
                command=cmd,
                unsupervised=_command_unsupervised(line, cwd),
                flags=frozenset(flags),
            )

        if name == "Monitor":
            # Without a command it watches something else, a web socket for one. It counts as a
            # command all the same: what it does is not known here, so it may run code.
            line = str(raw.get("command") or "")
            cmd = Command(
                line=line,
                description=str(raw.get("description") or ""),
                background=True,
                asks_outside_sandbox=False,
                watch=True,
                timeout_ms=_timeout_ms(raw.get("timeout_ms")),
            )
            return ToolCall(
                kind=ToolKind.COMMAND,
                name=name,
                raw=raw,
                subject=line or _default_subject(raw),
                command=cmd,
                unsupervised=_command_unsupervised(line, cwd),
                flags=frozenset(flags),
            )

        if name in CLAUDE_EDIT_TOOLS:
            change, uses, unsupervised = _decode_edit(name, raw)
            return ToolCall(
                kind=ToolKind.EDIT,
                name=name,
                raw=raw,
                subject=change.path or _default_subject(raw),
                change=change,
                paths=uses,
                unsupervised=unsupervised,
                flags=frozenset(flags),
            )

        if name in CLAUDE_READ_TOOLS:
            explicit = _str(raw.get("notebook_path" if name == "NotebookRead" else "file_path"))
            read_paths = (explicit,) if explicit else ()
            rule_paths = _tool_path_strings(raw) or ["."]
            first_line = _positive_int(raw.get("offset")) or 1 if name == "Read" else 1
            line_count = (
                (_positive_int(raw.get("limit")) or CLAUDE_READ_DEFAULT_LINES)
                if name == "Read"
                else None
            )
            return ToolCall(
                kind=ToolKind.READ,
                name=name,
                raw=raw,
                subject=explicit or _default_subject(raw),
                read=FileRead(
                    paths=read_paths,
                    first_line=first_line,
                    line_count=line_count,
                    reads_contents=True,
                ),
                paths=tuple(PathUse(path=p, write=False) for p in rule_paths),
                flags=frozenset(flags),
            )

        if name in CLAUDE_SEARCH_TOOLS:
            raw_paths = _tool_path_strings(raw)
            pattern = _str(raw.get("pattern"))
            if name == "Glob" and pattern.startswith(("/", "~")):
                raw_paths.append(pattern)
            rule_paths = raw_paths or ["."]
            only_files = (
                raw.get("glob") if name == "Grep" and isinstance(raw.get("glob"), str) else None
            )
            reads_contents = name == "Grep"
            uses = tuple(
                PathUse(path=p, write=False, recursive=reads_contents, include_ignored=False)
                for p in rule_paths
            )
            return ToolCall(
                kind=ToolKind.SEARCH,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                read=FileRead(
                    paths=tuple(raw_paths),
                    pattern=pattern,
                    pattern_is_glob=(name == "Glob"),
                    only_files=only_files,
                    reads_contents=reads_contents,
                ),
                paths=uses,
                flags=frozenset(flags),
            )

        if name in CLAUDE_AGENT_START_TOOLS:
            raw_iso = raw.get("isolation")
            isolation: Literal["worktree", "remote"] | None = (
                raw_iso if raw_iso in ("worktree", "remote") else None
            )
            desc = str(raw.get("description") or "")
            prompt = str(raw.get("prompt") or "")
            return ToolCall(
                kind=ToolKind.AGENT_START,
                name=name,
                raw=raw,
                subject=desc or prompt,
                agent=AgentCall(
                    description=desc,
                    prompt=prompt,
                    type=str(raw.get("subagent_type") or ""),
                    background=_runs_in_background(raw),
                    isolation=isolation,
                ),
                unsupervised="remote" if isolation == "remote" else None,
                flags=frozenset(flags),
            )

        if name == "SendMessage":
            to = str(raw.get("to") or "")
            return ToolCall(
                kind=ToolKind.AGENT_MESSAGE,
                name=name,
                raw=raw,
                subject=to or _default_subject(raw),
                agent=AgentCall(
                    description=str(raw.get("summary") or ""),
                    prompt=_message_text(raw),
                    to=to,
                    background=False,
                ),
                flags=frozenset(flags),
            )

        if name == CLAUDE_HANDBACK_TOOL:
            report = str(raw.get("message", ""))
            return ToolCall(
                kind=ToolKind.AGENT_REPORT,
                name=name,
                raw=raw,
                subject=report[:200],
                agent=AgentCall(report=report, background=True),
                flags=frozenset(flags),
            )

        if name == "AskUserQuestion":
            questions = _parse_questions(raw)
            subject = (
                (questions[0].question or questions[0].header)
                if questions
                else _default_subject(raw)
            )
            return ToolCall(
                kind=ToolKind.QUESTION,
                name=name,
                raw=raw,
                subject=subject,
                questions=questions,
                flags=frozenset(flags),
            )

        if name in ("WebFetch", "WebSearch"):
            return ToolCall(
                kind=ToolKind.WEB,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                flags=frozenset(flags),
            )

        if name == "EnterWorktree":
            flags.add(Flag.CREATES_WORKTREE)
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                flags=frozenset(flags),
            )

        if name == "ExitWorktree":
            flags.add(Flag.SPECIAL_RULES)
            if raw.get("action") == "remove" and raw.get("discard_changes") is True:
                flags.add(Flag.DISCARDS_WORKTREE)
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                flags=frozenset(flags),
            )

        if name == "DesignSync":
            flags.add(Flag.SPECIAL_RULES)
            method = raw.get("method")
            raw_paths: list[str] = []
            if method == "finalize_plan":
                raw_paths.append(str(raw.get("localDir") or "."))
            elif method == "write_files":
                given = raw.get("files")
                files: list[Any] = given if isinstance(given, list) else []
                raw_paths += [
                    str(entry["localPath"])
                    for entry in files
                    if isinstance(entry, Mapping) and isinstance(entry.get("localPath"), str)
                ]
            via = f"uploaded by DesignSync {method}"
            uses = tuple(
                PathUse(path=p, write=False, recursive=True, include_ignored=True, via=via)
                for p in raw_paths
            )
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                paths=uses,
                flags=frozenset(flags),
            )

        if name == "RemoteTrigger":
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                unsupervised="remote",
                flags=frozenset(flags),
            )

        if name == "CronCreate":
            return ToolCall(
                kind=ToolKind.OTHER,
                name=name,
                raw=raw,
                subject=_default_subject(raw),
                unsupervised="persistent" if raw.get("durable") is True else None,
                flags=frozenset(flags),
            )

        return ToolCall(
            kind=ToolKind.OTHER,
            name=name,
            raw=raw,
            subject=_default_subject(raw),
            flags=frozenset(flags),
        )

    def whole_file(self, path: str, content: str) -> tuple[str, dict[str, Any]]:
        """Build a Claude Code `Write` tool call pair for a synthetic file change.

        Args:
            path: Target file path.
            content: Full file content.

        Returns:
            `("Write", {"file_path": path, "content": content})`.
        """
        return "Write", {"file_path": path, "content": content}

    def ask_person(self, question: Question) -> tuple[str, dict[str, Any]]:
        """Build a synthetic `AskUserQuestion` call with one question of calu's own.

        Args:
            question: The question.

        Returns:
            `("AskUserQuestion", {"questions": [...]})`.
        """
        return "AskUserQuestion", {"questions": [question.for_clients()]}

    def describe(self, name: str) -> list[str]:
        """Return checker prompt lines describing a Claude Code tool.

        Args:
            name: Tool name reported by Claude Code.

        Returns:
            Lines from Claude Code's tool documentation table.
        """
        return _describe_claude_tool(name)

    def describes(self, name: str) -> bool:
        """Say whether calu describes a tool itself.

        Args:
            name: Tool name.

        Returns:
            Whether `TOOL_DOCS` has it.
        """
        return name in TOOL_DOCS

    def known_tools(self) -> frozenset[str]:
        """Return Claude Code's deliberately routed tool names.

        Returns:
            `CLAUDE_KNOWN_TOOLS`.
        """
        return CLAUDE_KNOWN_TOOLS

    def unknown_tools(
        self, offered: Sequence[str], configured: Mapping[str, Any] | None = None
    ) -> list[str]:
        """Return Claude Code tools offered at startup that have no deliberate route.

        MCP tools (`mcp__...`) are excluded because going to the default route is their
        documented behaviour.

        Args:
            offered: Tool names from Claude Code's init message.
            configured: Configured per-tool route overrides.

        Returns:
            Sorted unknown tool names.
        """
        chosen = CLAUDE_KNOWN_TOOLS | set(configured or {})
        return sorted(
            name for name in offered if name not in chosen and not name.startswith("mcp__")
        )

    def workspace_relative_input(
        self, tool_input: Mapping[str, Any], workspace: Path
    ) -> dict[str, Any]:
        """Return a copy of `tool_input` with `file_path`/`notebook_path` relative to `workspace`.

        Args:
            tool_input: Raw Claude Code tool input mapping.
            workspace: Project workspace root.

        Returns:
            Shallow copy with in-workspace paths turned into POSIX relative paths; paths
            outside the workspace remain absolute.
        """
        result = dict(tool_input)
        root = workspace.resolve()
        for key in _PATH_INPUT_KEYS:
            value = result.get(key)
            if not value:
                continue
            path = Path(str(value))
            if not path.is_absolute():
                continue
            try:
                result[key] = path.resolve().relative_to(root).as_posix()
            except ValueError:
                pass
        return result

    def relay_instruction(self, name: str, to: str, text: str) -> str:
        """Format the Claude Code instruction telling the main agent to relay a user message.

        Args:
            name: Human-readable subagent label.
            to: Subagent recipient identifier.
            text: Exact message text from the user.

        Returns:
            `RELAY_TEMPLATE` filled with `name`, `to`, and `text`.
        """
        return RELAY_TEMPLATE.format(name=name, to=to, text=text)

    def isolation_note(self, call: ToolCall, config: Config) -> str:
        """Return the Claude Code sandbox 'outside' sentence for a non-watch command.

        Args:
            call: Decoded tool call.
            config: Active session configuration.

        Returns:
            Sentence from `config.claude.sandbox.outside_reason`, or `""` for non-commands,
            watched `Monitor` commands, sandboxed commands, or any command while
            `claude.sandbox.enabled` is off (then no command is sandboxed).
        """
        if call.kind is not ToolKind.COMMAND or call.command is None or call.command.watch:
            return ""
        return config.claude.sandbox.outside_reason(
            call.command.line, call.command.asks_outside_sandbox
        )


CLAUDE_VOCABULARY = ClaudeVocabulary()
"""Singleton `ClaudeVocabulary` instance."""
