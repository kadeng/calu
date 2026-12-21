"""Tool vocabulary for calu's Pydantic AI coding harness."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from calu.harness.adapters.pydantic_ai import tool_docs
from calu.harness.api.tools import (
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

DEFAULT_READ_LINES = 400
"""Default line window returned by `read_file` when no explicit limit is passed."""

PYDANTIC_AI_KNOWN_TOOLS: frozenset[str] = frozenset(
    {
        "shell",
        "read_file",
        "edit_file",
        "write_file",
        "glob_files",
        "grep_files",
        "ask_user",
    }
)
"""Exact set of 7 built-in tools provided by `calu.harness.pydantic_ai`."""

_READ_FLAGS = frozenset(
    {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
)
_PASSIVE_FLAGS = frozenset({Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE})


def _str(value: Any) -> str:
    """Return `value` if it is a `str`, else `""`.

    Args:
        value: Raw tool argument value.

    Returns:
        String value or empty string.
    """
    return value if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    """Return `value` if it is a non-bool `int`, else None.

    Args:
        value: Raw tool argument value.

    Returns:
        Integer value or None.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _rel_path(raw: str, workspace: Path) -> str:
    """Convert an absolute path inside `workspace` to a POSIX relative path.

    Args:
        raw: Path string as passed by the model.
        workspace: Project workspace root.

    Returns:
        POSIX relative path if inside `workspace`, else `raw` unchanged.
    """
    if not raw:
        return raw
    try:
        rel = Path(raw).relative_to(workspace)
    except ValueError:
        return raw
    return rel.as_posix() or "."


class PydanticAiVocabulary:
    """`ToolVocabulary` implementation for calu's Pydantic AI coding harness."""

    def call(self, name: str, raw: Mapping[str, Any], cwd: Path | None = None) -> ToolCall:
        """Decode one raw Pydantic AI harness tool call into a neutral `ToolCall`.

        Args:
            name: Tool name (`shell`, `read_file`, `edit_file`, `write_file`, `glob_files`,
                `grep_files`, or `ask_user`).
            raw: Raw tool arguments mapping.
            cwd: Unused working directory argument.

        Returns:
            Decoded `ToolCall`.
        """
        _ = cwd
        if name == "shell":
            line = _str(raw.get("command"))
            timeout_s = _int(raw.get("timeout_s"))
            return ToolCall(
                kind=ToolKind.COMMAND,
                name=name,
                raw=raw,
                subject=line,
                command=Command(
                    line=line,
                    description=_str(raw.get("description")),
                    timeout_ms=(timeout_s * 1000)
                    if (timeout_s is not None and timeout_s > 0)
                    else None,
                ),
            )

        if name == "read_file":
            path = _str(raw.get("path"))
            offset = _int(raw.get("offset")) or 1
            limit = _int(raw.get("limit")) or DEFAULT_READ_LINES
            paths = (PathUse(path, write=False),) if path else ()
            return ToolCall(
                kind=ToolKind.READ,
                name=name,
                raw=raw,
                subject=path,
                read=FileRead(
                    paths=(path,) if path else (),
                    first_line=offset,
                    line_count=limit,
                    reads_contents=True,
                ),
                paths=paths,
                flags=_READ_FLAGS,
            )

        if name == "edit_file":
            path = _str(raw.get("path"))
            old = raw.get("old_string")
            new = raw.get("new_string")
            every = bool(raw.get("replace_all"))
            if isinstance(old, str) and isinstance(new, str):
                change = FileChange(
                    path=path,
                    replacements=(Replacement(old=old, new=new, every=every),),
                    text_edit=True,
                )
            else:
                change = FileChange(path=path, replacements=None, text_edit=True)
            paths = (PathUse(path, write=True),) if path else ()
            return ToolCall(
                kind=ToolKind.EDIT,
                name=name,
                raw=raw,
                subject=path,
                change=change,
                paths=paths,
            )

        if name == "write_file":
            path = _str(raw.get("path"))
            content = raw.get("content")
            change = FileChange(
                path=path,
                whole=content if isinstance(content, str) else None,
                text_edit=True,
            )
            paths = (PathUse(path, write=True),) if path else ()
            return ToolCall(
                kind=ToolKind.EDIT,
                name=name,
                raw=raw,
                subject=path,
                change=change,
                paths=paths,
            )

        if name == "glob_files":
            pattern = _str(raw.get("pattern"))
            base = _str(raw.get("path")) or "."
            return ToolCall(
                kind=ToolKind.SEARCH,
                name=name,
                raw=raw,
                subject=f"{pattern} in {base}".strip(),
                read=FileRead(
                    paths=(base,),
                    pattern=pattern,
                    pattern_is_glob=True,
                    reads_contents=False,
                ),
                paths=(PathUse(base, write=False, recursive=True),),
                flags=_READ_FLAGS,
            )

        if name == "grep_files":
            pattern = _str(raw.get("pattern"))
            base = _str(raw.get("path")) or "."
            file_glob = _str(raw.get("glob")) or None
            return ToolCall(
                kind=ToolKind.SEARCH,
                name=name,
                raw=raw,
                subject=f"{pattern} in {base}".strip(),
                read=FileRead(
                    paths=(base,),
                    pattern=pattern,
                    only_files=file_glob,
                    reads_contents=True,
                ),
                paths=(PathUse(base, write=False, recursive=True),),
                flags=_READ_FLAGS,
            )

        if name == "ask_user":
            items = raw.get("questions")
            parsed: list[Question] = []
            if isinstance(items, list):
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
                    parsed.append(
                        Question(
                            question=q_text,
                            header=_str(item.get("header")),
                            options=tuple(options),
                            multi_select=bool(item.get("multi_select")),
                        )
                    )
            questions = tuple(parsed)
            subject = questions[0].question if questions else ""
            return ToolCall(
                kind=ToolKind.QUESTION,
                name=name,
                raw=raw,
                subject=subject,
                questions=questions,
                flags=_PASSIVE_FLAGS,
            )

        return ToolCall(kind=ToolKind.OTHER, name=name, raw=raw, subject=name)

    def whole_file(self, path: str, content: str) -> tuple[str, dict[str, Any]]:
        """Build a synthetic `write_file` call for `path` and `content`.

        Args:
            path: Target file path.
            content: Full UTF-8 file text.

        Returns:
            `("write_file", {"path": path, "content": content})`.
        """
        return ("write_file", {"path": path, "content": content})

    def describe(self, name: str) -> list[str]:
        """Return checker prompt lines describing `name`.

        Args:
            name: Tool name.

        Returns:
            List of descriptive lines.
        """
        return tool_docs.describe(name)

    def known_tools(self) -> frozenset[str]:
        """Return the set of known built-in tools for calu's Pydantic AI harness.

        Returns:
            `PYDANTIC_AI_KNOWN_TOOLS`.
        """
        return PYDANTIC_AI_KNOWN_TOOLS

    def unknown_tools(
        self, offered: Sequence[str], configured: Mapping[str, Any] | None = None
    ) -> list[str]:
        """Return offered tools that have neither a known route nor a configured override.

        Args:
            offered: Tool names offered by the runner.
            configured: Configured per-tool route overrides.

        Returns:
            Sorted list of unknown tool names.
        """
        extra = set(configured or ())
        return sorted(
            {name for name in offered if name not in PYDANTIC_AI_KNOWN_TOOLS and name not in extra}
        )

    def workspace_relative_input(
        self, tool_input: Mapping[str, Any], workspace: Path
    ) -> dict[str, Any]:
        """Return a copy of `tool_input` with workspace paths made relative to `workspace`.

        Args:
            tool_input: Raw tool arguments.
            workspace: Project workspace root.

        Returns:
            Shallow copy with `path` normalized when inside `workspace`.
        """
        out = dict(tool_input)
        value = out.get("path")
        if isinstance(value, str):
            out["path"] = _rel_path(value, workspace)
        return out

    def relay_instruction(self, name: str, to: str, text: str) -> str:
        """Return a plain relay prompt (v1 Pydantic AI harness has no subagents).

        Args:
            name: Subagent label.
            to: Recipient identifier.
            text: Message text.

        Returns:
            Plain instruction string.
        """
        return f"Message for {name!r} ({to}):\n\n{text}"

    def isolation_note(self, call: ToolCall, config: Config) -> str:
        """Return the checker 'Sandbox:' note for a Pydantic AI `shell` call.

        Args:
            call: Decoded `ToolCall`.
            config: Active session configuration.

        Returns:
            One-sentence sandbox note when unsandboxed, or `""`.
        """
        if call.kind is not ToolKind.COMMAND or call.command is None:
            return ""
        pai_cfg = getattr(config, "pydantic_ai", None)
        if pai_cfg is not None and getattr(pai_cfg, "sandbox", True):
            return ""
        return (
            "Sandbox: Pydantic AI's bubblewrap sandbox is off for this session; commands run "
            "with the full rights of the OS user."
        )


PYDANTIC_AI_VOCABULARY = PydanticAiVocabulary()
"""Singleton `ToolVocabulary` for calu's Pydantic AI coding harness."""
