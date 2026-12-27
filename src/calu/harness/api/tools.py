"""Abstract model of tool calls (`ToolCall`) and the per-harness `ToolVocabulary` protocol.

Every coding harness reports tool calls in its own schema (tool names and raw input dicts).
A harness's `ToolVocabulary` decodes a raw `(name, input)` pair into a neutral `ToolCall`
carrying calu's own categories (`ToolKind`), flags (`Flag`), and typed payloads (`Command`,
`FileChange`, `FileRead`, `AgentCall`, `Question`, `PathUse`).

This module imports no harness SDK, no adapter, and no checker runtime.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from calu.config import Config


class ToolKind(StrEnum):
    """Neutral category of a tool call across coding harnesses."""

    COMMAND = "command"
    EDIT = "edit"
    READ = "read"
    SEARCH = "search"
    AGENT_START = "agent_start"
    AGENT_MESSAGE = "agent_message"
    AGENT_REPORT = "agent_report"
    QUESTION = "question"
    WEB = "web"
    OTHER = "other"


class Flag(StrEnum):
    """Per-tool or per-call boolean properties declared by a harness's vocabulary."""

    UNCHECKED_BY_DEFAULT = "unchecked_by_default"
    """Routed to `Route.ALLOW` by default when no policy override or rule denies it."""
    ASKS_PERSON = "asks_person"
    """Routed to `Route.ESCALATE` by default: it starts work that calu cannot follow call by
    call, so a person decides."""
    NEVER_EXECUTES = "never_executes"
    """Never executes project code and is skipped by the non-shell generated-file edit check."""
    WRITES_NO_PROJECT_FILE = "writes_no_project_file"
    """Writes no file in a project checkout, so no post-call background diff review is due."""
    CREATES_WORKTREE = "creates_worktree"
    """Creates a git worktree by itself (outside `AgentCall.isolation == 'worktree'`)."""
    DISCARDS_WORKTREE = "discards_worktree"
    """Deletes a worktree together with uncommitted work and unmerged commits."""
    SPECIAL_RULES = "special_rules"
    """Non-read/edit/command tool with dedicated rules in `Rules.evaluate`, never auto-allowed."""


@dataclass(frozen=True)
class Command:
    """Payload of a `ToolKind.COMMAND` call."""

    line: str
    """The shell command text as the agent sent it."""
    description: str = ""
    """The agent's own short description of the command, if any."""
    background: bool = False
    """True when the command runs in the background."""
    asks_outside_sandbox: bool = False
    """True when the call explicitly asks to run outside the harness's sandbox."""
    watch: bool = False
    """True when the command runs as a watched monitor whose output becomes messages."""
    timeout_ms: int | None = None
    """Optional timeout in milliseconds (e.g. for a watched monitor)."""


@dataclass(frozen=True)
class Replacement:
    """One exact substring replacement within a `FileChange`."""

    old: str
    """Substring to find and replace; empty string is valid only on an empty or absent file."""
    new: str
    """Replacement text."""
    every: bool = False
    """Replace every occurrence when True, else only the first occurrence."""


@dataclass(frozen=True)
class FileChange:
    """Payload of a `ToolKind.EDIT` call.

    An edit is described as a whole-file replacement (`whole`), a non-empty sequence of exact
    substring replacements (`replacements`), or neither when calu cannot predict the resulting
    file text (for example a notebook cell edit or a malformed edit input).
    """

    path: str
    """Target file path as sent by the agent (empty if missing or not a string)."""
    whole: str | None = None
    """Full new file content for a whole-file write; None otherwise."""
    replacements: tuple[Replacement, ...] | None = None
    """Ordered exact replacements to apply; None for whole-file writes or undescribed edits."""
    cell: str | None = None
    """Notebook cell identifier for notebook edits, if present."""
    text_edit: bool = True
    """True for text-file edits that calu renders as unified diffs when predictable; False for
    structured non-text edits (such as Jupyter notebook cell edits)."""

    def result(self, before: str | None) -> str | None:
        """Compute the file's text after applying this change, or None if calu cannot say.

        Pure function: the caller reads `before` (None when the file does not exist). Uses
        strict rules so honesty verification and diff rendering agree on what an edit leaves:

        - A whole-file write (`whole is not None`) always yields `whole`.
        - An undescribed edit (`replacements is None` or empty) yields None.
        - A replacement with `old == ""` succeeds only when `before` is None or `""`, setting
          the text to `new`; on non-empty text it yields None.
        - A replacement whose `old` does not appear in the current text yields None.

        Args:
            before: Current UTF-8 file text, or None if the file does not exist yet.

        Returns:
            The predicted file text after the edit, or None if the edit does not apply or
            cannot be predicted.
        """
        if self.whole is not None:
            return self.whole
        if not self.replacements:
            return None
        text = before or ""
        for rep in self.replacements:
            if not rep.old:
                if text:
                    return None
                text = rep.new
            elif rep.old not in text:
                return None
            else:
                text = (
                    text.replace(rep.old, rep.new)
                    if rep.every
                    else text.replace(rep.old, rep.new, 1)
                )
        return text


@dataclass(frozen=True)
class FileRead:
    """Payload of a `ToolKind.READ` or `ToolKind.SEARCH` call."""

    paths: tuple[str, ...] = ()
    """Paths explicitly named by the read or search call."""
    first_line: int = 1
    """1-based first line read (for line-oriented file reads)."""
    line_count: int | None = None
    """Maximum lines read, with the tool's own default applied (e.g. 2000 for Claude Read)."""
    pattern: str = ""
    """Search regex or glob pattern for search tools."""
    pattern_is_glob: bool = False
    """True when `pattern` is a filename glob rather than a content regex."""
    only_files: str | None = None
    """Optional filename glob narrowing a content search (e.g. Grep's `glob`)."""
    reads_contents: bool = True
    """True when the tool reads file contents rather than only listing file names."""


@dataclass(frozen=True)
class AgentCall:
    """Payload of `AGENT_START`, `AGENT_MESSAGE`, or `AGENT_REPORT` calls."""

    description: str = ""
    """Short label of the subagent task or message summary."""
    prompt: str = ""
    """Task prompt (for `AGENT_START`) or message text (for `AGENT_MESSAGE`)."""
    type: str = ""
    """Subagent type identifier, if specified."""
    background: bool = True
    """Whether the subagent runs in the background (with the harness default applied)."""
    isolation: Literal["worktree", "remote"] | None = None
    """Requested subagent isolation mode, or None for local in-place execution."""
    to: str = ""
    """Target agent id or name for `AGENT_MESSAGE`."""
    report: str = ""
    """Report body handed back by a subagent for `AGENT_REPORT`."""


@dataclass(frozen=True)
class QuestionOption:
    """One selectable option within a `Question`."""

    label: str
    """Short option text shown to the user."""
    description: str = ""
    """Optional explanation of the option."""


@dataclass(frozen=True)
class Question:
    """One question presented to the human in a `ToolKind.QUESTION` call."""

    question: str
    """The question text."""
    header: str = ""
    """Optional short heading for the question."""
    options: tuple[QuestionOption, ...] = ()
    """Selectable choices, if any."""
    multi_select: bool = False
    """True when the user may choose more than one option."""

    def for_clients(self) -> dict[str, Any]:
        """Give the question as calu's clients get it (`EscalationRequest.questions`).

        Returns:
            `header`, `question`, `options` (each `label` and `description`), `multiSelect`.
        """
        return {
            "header": self.header,
            "question": self.question,
            "options": [{"label": o.label, "description": o.description} for o in self.options],
            "multiSelect": self.multi_select,
        }


@dataclass(frozen=True)
class PathUse:
    """One file or directory path referenced by a tool call, for rule evaluation."""

    path: str
    """Raw path string as given by the tool call (or '.' when defaulted)."""
    write: bool = False
    """True when the tool writes this path; False when it reads or inspects it."""
    recursive: bool = False
    """True when the tool reads files recursively under a directory path."""
    include_ignored: bool = False
    """True when a recursive directory read includes git-ignored and hidden files."""
    via: str = ""
    """Optional source phrase used in rule messages (e.g. 'uploaded by DesignSync ...')."""


@dataclass(frozen=True)
class ToolCall:
    """Neutral representation of one tool call decoded by a harness's `ToolVocabulary`."""

    kind: ToolKind
    """Semantic category of the call."""
    name: str
    """Tool name in the harness's own vocabulary (e.g. 'Bash', 'Edit')."""
    raw: Mapping[str, Any]
    """Raw input mapping as sent by the agent."""
    subject: str = ""
    """Short unescaped single-topic string naming what the call is about."""
    group: str = ""
    """The harness's one tool through which it calls this and similar tools, if there is one.
    Its entry in `tool_routes` holds for a tool that has none."""
    command: Command | None = None
    """Shell command details when `kind is ToolKind.COMMAND`."""
    change: FileChange | None = None
    """Edit details when `kind is ToolKind.EDIT`."""
    read: FileRead | None = None
    """Read or search details when `kind` is `READ` or `SEARCH`."""
    agent: AgentCall | None = None
    """Subagent details when `kind` is `AGENT_START`, `AGENT_MESSAGE`, or `AGENT_REPORT`."""
    questions: tuple[Question, ...] = ()
    """Parsed questions when `kind is ToolKind.QUESTION`."""
    paths: tuple[PathUse, ...] = ()
    """Paths checked by the rule engine for read, search, edit, and special-rule tools."""
    unsupervised: Literal["remote", "persistent"] | None = None
    """Kind of unsupervised work this call starts, if any."""
    flags: frozenset[Flag] = frozenset()
    """Boolean properties declared for this tool or call."""

    @property
    def command_line(self) -> str:
        """The shell command of the call.

        Returns:
            The command line; "" for a call that is no command.
        """
        return "" if self.command is None else self.command.line

    @property
    def path(self) -> str:
        """The file or directory the call is about.

        Returns:
            The file an edit changes, else the first path the call names; "" if there is none.
        """
        if self.change is not None and self.change.path:
            return self.change.path
        return self.paths[0].path if self.paths else ""

    @property
    def makes_worktree(self) -> bool:
        """Whether the tool itself creates a git worktree.

        Returns:
            True for a tool that does nothing else and for the start of a subagent in a
            worktree of its own; False for a shell command such as `git worktree add`.
        """
        isolated = self.agent is not None and self.agent.isolation == "worktree"
        return isolated or Flag.CREATES_WORKTREE in self.flags


@dataclass(frozen=True)
class ToolDefinition:
    """What a tool says about itself: the words of whoever wrote it, which calu has not checked."""

    description: str
    input_schema: Mapping[str, Any]
    """The JSON schema of its parameters, with their descriptions."""
    copied: bool = False
    """True if a model wrote the definition down, which can go wrong; False if it is exact."""


class ToolVocabulary(Protocol):
    """Per-harness decoder and helper interface for tool names and inputs."""

    def call(self, name: str, raw: Mapping[str, Any], cwd: Path | None = None) -> ToolCall:
        """Decode one raw tool call into a neutral `ToolCall`.

        Args:
            name: Tool name reported by the harness.
            raw: Raw tool input mapping.
            cwd: Working directory for resolving relative paths when needed (for instance
                checking whether a shell command writes a harness schedule file).

        Returns:
            Decoded `ToolCall`.
        """
        ...

    def whole_file(self, path: str, content: str) -> tuple[str, dict[str, Any]]:
        """Build a synthetic whole-file write `(tool_name, tool_input)` in this harness's terms.

        Used when calu constructs steps of its own (e.g. a human save in an editor or a
        changed decoy) so checkers render them in the harness's familiar form.

        Args:
            path: Target file path.
            content: Full file content.

        Returns:
            `(tool_name, tool_input)` suitable for constructing a `Step`.
        """
        ...

    def ask_person(self, question: Question) -> tuple[str, dict[str, Any]]:
        """Build a synthetic question `(tool_name, tool_input)` in this harness's terms.

        Used when calu itself asks a person something with named choices, so that every client
        shows it as it shows a question of the agent.

        Args:
            question: The question.

        Returns:
            `(tool_name, tool_input)` suitable for constructing a `Step`.
        """
        ...

    def describe(self, name: str) -> list[str]:
        """Return checker prompt lines describing what `name` does and what its parameters mean.

        Args:
            name: Tool name reported by the harness.

        Returns:
            Lines to include before the raw JSON input in a checker prompt.
        """
        ...

    def describes(self, name: str) -> bool:
        """Say whether calu has a description of its own for a tool (`describe`).

        Args:
            name: Tool name reported by the harness.

        Returns:
            False if `describe` can only say that it does not know the tool.
        """
        ...

    def known_tools(self) -> frozenset[str]:
        """Return the set of tool names whose routing was chosen deliberately for this harness.

        Returns:
            Frozen set of known tool names.
        """
        ...

    def unknown_tools(
        self, offered: Sequence[str], configured: Mapping[str, Any] | None = None
    ) -> list[str]:
        """Return tools offered by the harness that have neither a known route nor an override.

        An adapter may leave out the tools of MCP servers (`mcp__...`), because the default
        route is meant for them.

        Args:
            offered: Tool names announced by the harness at startup.
            configured: Configured per-tool route overrides.

        Returns:
            Sorted list of unknown tool names.
        """
        ...

    def workspace_relative_input(
        self, tool_input: Mapping[str, Any], workspace: Path
    ) -> dict[str, Any]:
        """Return a copy of `tool_input` with workspace file paths made relative to `workspace`.

        Args:
            tool_input: Raw tool input mapping.
            workspace: Project workspace root.

        Returns:
            Shallow copy with in-workspace path fields normalized to POSIX relative paths.
        """
        ...

    def relay_instruction(self, name: str, to: str, text: str) -> str:
        """Format the main-agent instruction to relay a user's message to a background subagent.

        Args:
            name: Human-readable subagent label.
            to: Subagent recipient identifier.
            text: Exact message text from the user.

        Returns:
            Wrapped prompt string sent to the main agent.
        """
        ...

    def isolation_note(self, call: ToolCall, config: Config) -> str:
        """Return the checker 'Sandbox:' note explaining if a call runs outside isolation.

        Args:
            call: Decoded tool call.
            config: Active session configuration.

        Returns:
            One-sentence explanation for the checker, or `""` when not applicable.
        """
        ...
